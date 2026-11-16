"""Сериализованный lifecycle facade: порядок важнее оптимизации concurrency."""

import json
import base64
import shutil
import threading
import time
import uuid
from urllib.parse import urlsplit

from .diagnostics import context, emit
from . import native
from .errors import AgentError, require
from .registry import atomic_json
from .validation import envelope


class Service:
    """Координировать registry, Storage и Docker без storage authority."""

    def __init__(self, config, registry, storage, runtime):
        self.config, self.registry = config, registry
        self.storage, self.runtime = storage, runtime
        self.lock = threading.RLock()
        self.deadlines = {}
        self.leases = {}
        self.unsafe = {}
        self.orphans = []
        self.reconciled = False
        self.accepting = True

    def root(self, record):
        """Пути строятся только из валидированного UUID и integer epoch."""
        return (self.registry.root / record["session_id"]
                / str(record["epoch"]))

    @staticmethod
    def public(record):
        """Исключить credentials, текст turn и host paths из статуса."""
        return {k: record.get(k) for k in (
            "session_id", "node_id", "grant_id", "epoch", "state",
            "generation", "durable", "writers_stopped", "reason", "terminal_agent",
        )}

    def reconcile(self):
        """Не возобновлять прежние grants; остановить только свои resources.

        Неизвестные labelled контейнеры останавливаются, но не удаляются.
        Старые staging/FUSE не очищаются: restart не доказывает flush.
        """
        with self.lock:
            records = self.registry.all()
            known = {self.runtime.name(r): r for r in records}
            self.orphans = []
            for item in self.runtime.inventory():
                name = item["Name"].lstrip("/")
                if name in known:
                    self.runtime.stop(known[name])
                else:
                    # inventory уже ограничен устойчивыми owner/node labels.
                    self.runtime.run([
                        "docker", "stop", "--time", "5", item["Id"],
                    ])
                    self.orphans.append(item["Id"])
            for record in records:
                self.runtime.stop(record)
                if record["state"] not in {"Finished", "Stopped"}:
                    self.unsafe[record["session_id"]] = dict(record)
                    record.update(state="RecoveryRequired", durable=False,
                                  writers_stopped=True,
                                  reason="RestartRequiresReauthorization")
                    self.registry.save(record)
            self.reconciled = True
            emit("recovery.reconciled", staging_preserved=True)

    def ready(self):
        """Readiness локальной службы не утверждает доступность Storage."""
        with self.lock:
            require(self.accepting and self.reconciled and not self.orphans,
                    "ReconciliationRequired", 503)
            self.runtime.ready()
            return {"ready": True, "node_id": self.config["node_id"],
                    "adapter": native.VERSION}

    def fault(self, record, reason):
        """Закрыть admission, остановить writers, сохранить native и FUSE."""
        emit("session.fault", code=reason, session_id=record["session_id"],
             outcome_known=False, staging_preserved=self.root(record).exists())
        self.unsafe[record["session_id"]] = dict(record)
        record.update(state="RecoveryRequired", durable=False,
                      writers_stopped=False, reason=reason)
        self.registry.save(record)
        try:
            self.runtime.stop(record)
            record["writers_stopped"] = True
            emit("writers.stopped", session_id=record["session_id"], writers_stopped=True)
        finally:
            self.registry.save(record)

    def guard(self, record):
        """Проверять TTL монотонными часами и Storage перед новой работой."""
        deadline = self.deadlines.get(record["session_id"], 0)
        require(time.monotonic() < deadline
                and time.time() < record["expires_at"], "GrantExpired")
        self.storage.probe(record, self.root(record))

    def expire_writers(self):
        """Останавливать writers по TTL, даже пока RPC ждёт Storage.

        Запись RecoveryRequired выполнит tick после освобождения lock.
        Runtime stop не удаляет ресурсы и проверяет устойчивые labels.
        """
        for record in list(self.unsafe.values()):
            self.runtime.stop(record)
        for session, (record, deadline) in list(self.leases.items()):
            expired = time.time() >= record["expires_at"]
            if time.monotonic() >= deadline or expired:
                emit("watchdog.expired", repeat="watchdog.expired", session_id=session,
                     grant_id=record["grant_id"], epoch=record["epoch"],
                     code="GrantExpired", staging_preserved=True, outcome_known=False)
                self.runtime.stop(record)

    def tick(self):
        """Закрыть admission при потере grant, Storage или FUSE."""
        with self.lock:
            for record in self.registry.all():
                if record["state"] not in {"Prepared", "Running", "Quiesced"}:
                    continue
                try:
                    self.guard(record)
                    require(self.runtime.mount_alive(self.root(record)),
                            "FuseLost")
                    if record["state"] == "Running":
                        running = self.runtime.running(record)
                        if record.get('terminal_agent') and not running:
                            record.update(state='Exited', writers_stopped=True)
                            self.registry.save(record)
                            continue
                        require(running, "ContainerExited")
                except Exception as error:
                    code = getattr(error, 'code', '')
                    safe = {'GrantExpired', 'FuseLost', 'ContainerExited', 'StaleGrant', 'GrantUnavailable',
                            'InvalidGrant', 'Forbidden', 'NotFound', 'RuntimeCommandFailed', 'ContainerOwnershipMismatch'}
                    emit('resource.unconfirmed', level='ERROR', code=code if code in safe else type(error).__name__,
                         session_id=record['session_id'], outcome_known=False)
                    self.fault(record, "LeaseOrResourceLost")

    def handle(self, request):
        # The shared SQLite connection and diagnostic record lookup must be
        # serialized together, including reads after _handle returns.
        with self.lock:
            return self._handle_logged(request)

    def _handle_logged(self, request):
        started = time.monotonic()
        envelope(request, self.config["node_id"])
        token = context.set({k: request.get(k) for k in ("trace_id", "operation_id", "session_id", "grant_id", "epoch")})
        try:
            result = self._handle(request)
            failed = "error" in result
            current = self.registry.get(request["session_id"])
            fields = {k: v for k, v in result.get("result", {}).items()
                      if k in {"generation", "durable", "writers_stopped", "state"}}
            if request["operation"] not in {"terminal.read", 'chat.read'} or failed:
                emit(request["operation"], level="ERROR" if failed else "INFO",
                     duration=time.monotonic()-started,
                     code=result.get("error", {}).get("code", "OK"),
                     result="error" if failed else "success",
                     outcome_known=not failed,
                     staging_preserved=self.root(current).exists() if failed and current else None, **fields)
            return result
        except Exception as error:
            emit(request["operation"], level="ERROR", duration=time.monotonic()-started,
                 code=error.code if isinstance(error, AgentError) else "OperationFailed",
                 outcome_known=False, staging_preserved=None)
            raise
        finally:
            context.reset(token)

    def _handle(self, request):
        """Связать ID с payload; не повторять неизвестный исход."""
        envelope(request, self.config["node_id"])
        with self.lock:
            require(self.accepting and self.reconciled and not self.orphans,
                    "ReconciliationRequired", 503)
            if request['operation'] == 'terminal.read':
                record = self.bound(request)
                self.terminal_guard(record)
                return {'result': self.runtime.terminal_read(record, request['data']['offset'])}
            if request['operation'] == 'chat.read':
                record = self.bound(request)
                self.chat_guard(record, read=True)
                return {'result': self.runtime.chat_read(record, request['data']['after'], request['data']['limit'], self.root(record))}
            if request["operation"] == "session.status":
                record = self.bound(request)
                return {"result": self.public(record)}
            cached = self.registry.begin(request)
            if cached is not None:
                emit("operation.retry")
                return cached
            try:
                result = self.dispatch(request)
                response = {"result": result}
            except AgentError as error:
                response = {"error": {"code": error.code}}
            except Exception:
                # Не возвращать сообщения сторонних библиотек с payloads.
                response = {"error": {"code": "OperationFailed"}}
            self.registry.done(request["operation_id"], response)
            return response

    def bound(self, request):
        """Не допустить replay прежнего grant/epoch другой сессией."""
        record = self.registry.get(request["session_id"])
        require(record is not None, "SessionNotFound", 404)
        require(record["epoch"] == request["epoch"]
                and record["grant_id"] == request["grant_id"], "EpochConflict")
        return record

    def dispatch(self, request):
        """Делегировать небольшим методам с явными переходами состояния."""
        operation = request["operation"]
        if operation == "session.prepare":
            return self.prepare(request)
        if operation == 'session.terminal_stop' and self.registry.get(request['session_id']) is None:
            return self.terminal_stop_absent(request)
        record = self.bound(request)
        handlers = {
            "session.lease_update": self.lease_update,
            "session.start": self.start,
            "session.turn": self.turn,
            "session.quiesce": self.quiesce,
            "session.checkpoint": self.checkpoint,
            "session.finish": self.finish,
            "session.terminal_stop": self.terminal_stop,
            "terminal.input": self.terminal_input,
            "terminal.resize": self.terminal_resize,
            'chat.send': self.chat_send,
            'chat.control': self.chat_control,
            'chat.upload': self.chat_upload,
            'workspace.write': self.workspace_write,
        }
        return handlers[operation](record, request)

    def inventory(self):
        """Authenticated reconciliation snapshot, never a lock release ACK."""
        with self.lock:
            from .agent_settings import profiles
            endpoint = urlsplit(self.config.get("storage", {}).get("url", ""))
            storage_endpoint = (endpoint.scheme + "://" + endpoint.netloc.split("@")[-1]) if endpoint.hostname else None
            return {"version": 1, "node_id": self.config["node_id"],
                    "reconciled": self.reconciled, "accepting": self.accepting,
                    "orphan_count": len(self.orphans),
                    "sessions": [{**self.public(r), "recovery_required":
                        r["state"] in {"RecoveryRequired", "SaveFailed"}}
                        for r in self.registry.all()],
                    "capabilities": {"runtime": type(self.runtime).__name__,
                        "engine": "podman-rootless" if type(self.runtime).__name__ == "PodmanRuntime" else "docker",
                        "harnesses": [{"agent": native.AGENT, "version": native.VERSION}],
                        "terminal_agents": {key: value['version'] for key, value in
                            getattr(self.runtime, 'terminal_images', {}).items()},
                        "terminal_reconnect": True,
                        "workspace_write": "cas-v1",
                        'chat_agents': {key: value['version'] for key, value in getattr(self.runtime, 'terminal_images', {}).items()},
                        'credential_profiles': profiles(self.registry.root),
                        "same_container_resume": False, "lease_update": True,
                        "storage_protocol": "ocean-zfs-rpc-v1",
                        "storage_endpoint": storage_endpoint,
                        "storage_identity": self.config["node_id"],
                        "storage_compatibility": "configured_not_probed",
                        "limits_per_session": {"cpus": 1, "memory_bytes": 268435456,
                                               "pids": 64},
                        "capacity": {"source": "administrative", "max_sessions":
                                     self.config.get("max_sessions", 1)}}}

    def lease_update(self, record, request):
        require(record["state"] in {"Prepared", "Running", "Quiesced", "Exited"}, "InvalidState")
        # Both before and after network I/O: expired access cannot be revived.
        old = self.deadlines.get(record["session_id"], 0)
        started = time.monotonic()
        require(started < old and time.time() < record["expires_at"], "GrantExpired")
        try:
            lease = self.storage.lease(record, self.root(record))
            require(lease["session_id"] == record["session_id"] and
                    lease["grant_id"] == record["grant_id"] and
                    lease["epoch"] == record["epoch"], "LeaseBindingMismatch")
            remaining = lease["remaining_seconds"]
            require(type(remaining) in (float, int) and 0 < remaining <= 3600,
                    "InvalidLease")
            deadline = started + remaining
            require(time.monotonic() < min(old, deadline) and
                    time.time() < min(record["expires_at"], lease["expires_at"]),
                    "GrantExpired")
            context.set({**context.get(), "project_id": lease.get("project_id")})
            record["expires_at"] = lease["expires_at"]
            self.registry.save(record)
            require(time.monotonic() < old, "GrantExpired")
            self.deadlines[record["session_id"]] = deadline
            self.leases[record["session_id"]] = (dict(record), deadline)
        except Exception:
            self.fault(record, "LeaseUpdateUnconfirmed")
            raise
        return {**self.public(record), "expires_at": record["expires_at"]}

    def prepare(self, request):
        """Сохранить intent до mount; не перезаписывать recovery staging."""
        previous = self.registry.get(request["session_id"])
        resume=request['data'].get('from_epoch')
        if resume is not None:
            require(previous is not None and previous['state']=='Stopped' and previous.get('session_mode')=='chat'
                    and previous['epoch']==resume and request['epoch']==resume+1
                    and previous.get('terminal_owner_id')==request['data'].get('terminal_owner_id')
                    and previous.get('terminal_agent')==request['data'].get('terminal_agent')
                    and previous['native_session_id']==request['data']['native_session_id'], 'NativeResumeUnavailable')
        if previous:
            require(previous["state"] == "Finished" or resume is not None, "LocalRecoveryRequired")
            require(request["epoch"] > previous["epoch"], "EpochConflict")
        require(sum(r["state"] not in {"Finished", "Stopped", "RecoveryRequired"} for r in self.registry.all()) <
                self.config.get("max_sessions", 1), "CapacityExceeded")
        data, session = request["data"], request["session_id"]
        grant = data["grant"]
        terminal_agent = data.get('terminal_agent')
        if terminal_agent:
            require(terminal_agent in getattr(self.runtime, 'terminal_images', {}), 'AgentUnavailable')
            require(not data['restore'], 'TerminalRestoreUnsupported')
        require(time.time() < grant["expires_at"] <= time.time() + 3605,
                "GrantExpired")
        require(data["restore"] == (grant["generation"] is not None),
                "RestoreRequired")
        record = {
            "session_id": session, "node_id": self.config["node_id"],
            "epoch": request["epoch"], "grant_id": request["grant_id"],
            "expires_at": grant["expires_at"], "state": "Preparing",
            "native_session_id": data["native_session_id"],
            "generation": grant["generation"], "durable": False,
            "writers_stopped": True, "reason": None,
        }
        if terminal_agent:
            record['terminal_agent'] = terminal_agent
            if data.get('session_mode') == 'chat':
                record['session_mode'] = 'chat'
            if 'terminal_owner_id' in data:
                record['terminal_owner_id'] = data['terminal_owner_id']
            if resume is not None:
                record['native_resumed']=True
                record['resume_source_epoch']=resume
        self.registry.save(record)
        root = self.root(record)
        try:
            root.mkdir(mode=0o700, parents=True)
            for name in ("config", "utilities", "workspace"):
                (root / name).mkdir(mode=0o700)
            if record.get('session_mode') == 'chat':
                (root / 'attachments').mkdir(mode=0o755)
                # systemd UMask=0077 must not prevent container UID 1000 from reading.
                # The session root remains private; only this RO mount is traversable.
                (root / 'attachments').chmod(0o755)
            self.storage.authorize(record, root, grant)
            self.storage.projection(record, root)
            restored = self.storage.restore(record, root)
            require(restored["generation"] == grant["generation"],
                    "GenerationChanged")
            if resume is not None:
                from .native_resume import move_state
                move_state(self.root(previous),root)
            elif data["restore"]:
                native.restore(root / "native", restored, session,
                               data["native_session_id"], record["epoch"])
            elif terminal_agent:
                (root / 'native').mkdir(mode=0o700)
                from .agent_settings import initialize
                initialize(root, record, data.get('agent_config'))
            else:
                native.initialize(root / "native", data["native_session_id"])
            self.runtime.prepare_access(record, root)
            process = self.storage.mount(record, root, self.runtime)
            self.runtime.processes[str(root)] = process
            self.deadlines[session] = time.monotonic() + max(
                0, grant["expires_at"] - time.time())
            self.leases[session] = (dict(record), self.deadlines[session])
            record["state"] = "Prepared"
            self.registry.save(record)
        except Exception:
            self.fault(record, "PrepareFailed")
            raise
        return self.public(record)

    def start(self, record, request):
        """Не стартовать на обычном каталоге после потери FUSE."""
        require(record["state"] == "Prepared", "InvalidState")
        try:
            self.guard(record)
            require(self.runtime.mount_alive(self.root(record)), "FuseLost")
            record.update(state="Starting", writers_stopped=False)
            self.registry.save(record)
            self.runtime.start(record, self.root(record))
            record["state"] = "Running"
            self.registry.save(record)
        except Exception:
            self.fault(record, "StartFailed")
            raise
        return self.public(record)

    def turn(self, record, request):
        """Сохранить local intent; подтвердить FS запись отдельным RPC."""
        require(record["state"] == "Running", "InvalidState")
        try:
            self.guard(record)
            require(self.runtime.mount_alive(self.root(record)), "FuseLost")
            record.update(state="Turning", durable=False)
            self.registry.save(record)
            atomic_json(self.root(record) / "turn-intent.json", {
                "operation_id": request["operation_id"],
                "text": request["data"]["text"],
            })
            self.runtime.turn(record, request["operation_id"],
                              request["data"]["text"])
            self.guard(record)
            self.storage.verify_turn(record, self.root(record),
                                     request["operation_id"],
                                     request["data"]["text"])
            native.validate(self.root(record) / "native",
                            record["native_session_id"])
            record["state"] = "Running"
            self.registry.save(record)
        except Exception:
            self.fault(record, "TurnOutcomeUncertain")
            raise
        return {**self.public(record), "turn_id": request["operation_id"],
                "workspace_durable": True}

    def quiesce(self, record, request):
        """Stop всех writers предшествует подтверждению quiesce.

        Только успешно завершённые fixed turns дают доказательство flush.
        RecoveryRequired нельзя объявить чистым после одного docker stop.
        """
        require(not record.get('terminal_agent'), 'TerminalStopRequired')
        require(record["state"] in {"Running", "Prepared", "Quiesced"},
                "InvalidState")
        try:
            self.runtime.stop(record)
            self.guard(record)
            require(self.runtime.mount_alive(self.root(record)), "FuseLost")
            native.validate(self.root(record) / "native",
                            record["native_session_id"])
            record.update(state="Quiesced", writers_stopped=True)
            self.registry.save(record)
        except Exception:
            self.fault(record, "QuiesceUnconfirmed")
            raise
        return self.public(record)

    def checkpoint(self, record, request):
        """Сохранить стабильный checkpoint payload до первого upload."""
        require(record["state"] in {"Quiesced", "SaveFailed"}, "InvalidState")
        root = self.root(record)
        try:
            self.runtime.stop(record)
            self.guard(record)
            payload_path = root / "checkpoint.json"
            if payload_path.exists():
                payload = json.loads(payload_path.read_text())
            else:
                generation = str(uuid.uuid4())
                files = native.snapshot(root / "native", root / "snapshot",
                                        record["native_session_id"])
                payload = {"generation": generation, "files": files}
                atomic_json(payload_path, payload)
            record.update(state="Saving", writers_stopped=True, durable=False)
            self.registry.save(record)
            result = self.storage.commit(record, root, payload["generation"],
                                         payload["files"])
            require(result.get("durable") is True
                    and result.get("generation") == payload["generation"],
                    "DurableAckMissing")
            record.update(state="Saved", generation=result["generation"],
                          durable=True, reason=None)
            self.registry.save(record)
            emit("checkpoint.durable_ack", generation=result["generation"], durable=True)
        except Exception:
            record.update(state="SaveFailed", durable=False,
                          reason="CheckpointUnconfirmed")
            self.registry.save(record)
            raise
        return self.public(record)

    def finish(self, record, request):
        """Удалять runtime/native только после проверенного durable ACK.

        Это локальный cleanup ACK, не освобождение Directory Lock.
        Backend обязан отдельно получить grant.revoke ACK от Storage.
        """
        require(record["state"] in {"Saved", "Cleaning"}
                and record["durable"] is True
                and request["data"]["generation"] == record["generation"],
                "DurableAckRequired")
        record["state"] = "Cleaning"
        self.registry.save(record)
        self.runtime.remove(record)
        root = self.root(record)
        self.runtime.unmount(root)
        require(not self.runtime.mounted(root), "MountStillPresent")
        if root.exists():
            shutil.rmtree(root)
        self.leases.pop(record["session_id"], None)
        self.unsafe.pop(record["session_id"], None)
        record.update(state="Finished", writers_stopped=True)
        self.registry.save(record)
        return self.public(record)

    def terminal_guard(self, record):
        require(record.get('session_mode') != 'chat', 'UseChat')
        require(record.get('terminal_agent') and record['state'] in {'Running', 'Exited'}, 'TerminalUnavailable')
        require(time.monotonic() < self.deadlines.get(record['session_id'], 0)
                and time.time() < record['expires_at'], 'GrantExpired')

    def workspace_write(self, record, request):
        require(record.get('terminal_agent') and record['state'] == 'Running', 'InvalidState')
        self.guard(record)
        require(self.runtime.mount_alive(self.root(record)), 'FuseLost')
        result = self.storage.write_workspace(record, self.root(record), request['data'])
        import re
        require(isinstance(result.get('revision'), str)
                and re.fullmatch('[a-f0-9]{64}', result['revision']), 'WorkspaceWriteUnconfirmed')
        return {'revision': result['revision']}

    def terminal_input(self, record, request):
        self.terminal_guard(record)
        self.guard(record)
        require(record['state'] == 'Running', 'TerminalExited')
        self.runtime.terminal_write(record, base64.b64decode(request['data']['content'], validate=True))
        return {'accepted': True}

    def terminal_resize(self, record, request):
        self.terminal_guard(record)
        self.runtime.terminal_resize(record, request['data']['cols'], request['data']['rows'])
        return {'resized': True}

    def terminal_stop(self, record, request):
        require(record.get('terminal_agent'), 'NotTerminalSession')
        require(record['state'] in {'Running', 'Exited', 'Stopped', 'RecoveryRequired'}, 'InvalidState')
        if record['state'] != 'Stopped':
            self.runtime.remove(record)
            root = self.root(record)
            self.runtime.unmount(root)
            require(not self.runtime.mounted(root), 'MountStillPresent')
            record.update(state='Stopped', writers_stopped=True)
            self.registry.save(record)
            self.leases.pop(record['session_id'], None)
            self.unsafe.pop(record['session_id'], None)
        return {**self.public(record), 'staging_preserved': True}

    def chat_guard(self, record, read=False):
        if read and record.get('session_mode')=='chat' and record['state']=='Stopped':
            return  # Private event spool only; no Storage access or process start.
        require(record.get('session_mode') == 'chat' and record['state'] in {'Running','Exited'}, 'ChatUnavailable')
        require(time.monotonic() < self.deadlines.get(record['session_id'],0)
                and time.time() < record['expires_at'], 'GrantExpired')

    def chat_send(self, record, request):
        self.chat_guard(record)
        self.guard(record)
        require(record['state'] == 'Running', 'ChatUnavailable')
        root = self.root(record) / 'attachments'
        require(all((root / attachment['id']).is_file() for attachment in request['data']['attachments']), 'AttachmentNotFound')
        return self.runtime.chat_write(record, request['operation_id'], {'op':'send', **request['data']})

    def chat_control(self, record, request):
        self.chat_guard(record)
        self.guard(record)
        return self.runtime.chat_write(record, request['operation_id'], {'op':'control', 'action':request['data']['action'], **request['data']['data']})

    def chat_upload(self, record, request):
        self.chat_guard(record)
        self.guard(record)
        return self.runtime.chat_upload(record, request['data'])

    def terminal_stop_absent(self, request):
        # prepare persists a session record before creating any runtime resources.
        # A refused prepare can therefore be fenced after an explicit absence check.
        root = self.registry.root / request['session_id']
        require(not root.exists(), 'LocalRecoveryRequired')
        require(not any(item['Config'].get('Labels', {}).get('io.ocean.session') == request['session_id']
                        for item in self.runtime.inventory()), 'LocalRecoveryRequired')
        record = {'session_id': request['session_id'], 'node_id': self.config['node_id'],
                  'grant_id': request['grant_id'], 'epoch': request['epoch'], 'state': 'Stopped',
                  'native_session_id': request['session_id'], 'expires_at': 0, 'terminal_agent': 'unstarted',
                  'generation': None, 'durable': False, 'writers_stopped': True, 'reason': None}
        self.registry.save(record)
        return {**self.public(record), 'no_runtime_created': True}
