"""Адаптер существующего ocean_zfs.client; административных методов нет."""

import base64
import hashlib
import os
import time
from pathlib import Path

from .diagnostics import context
from .errors import require
from .registry import atomic_json
from .validation import relative


class Storage:
    """Создавать только Node scoped client с фиксированными TLS paths."""

    def __init__(self, config):
        from ocean_zfs.client import Client
        self.client_type = Client
        self.config = config

    def client(self, record, root):
        """Token брать из приватного staging, не из client API ответа."""
        import json
        secret = json.loads((root / "mount.json").read_text())
        require(secret["grant_id"] == record["grant_id"], "GrantMismatch")
        client = self.client_type(**{k: v for k, v in secret.items()
                                   if k != "grant_id"})
        client.trace_id = context.get().get("trace_id")
        client.rpc_operation_id = context.get().get("operation_id")
        return client

    def authorize(self, record, root, grant):
        """Сохранить только Node credentials и проверить scoped grant."""
        atomic_json(root / "mount.json", {
            **self.config, "token": grant["token"],
            "grant_id": record["grant_id"],
        })
        self.probe(record, root)

    def probe(self, record, root):
        """Проверять доступ на Storage перед допуском новых writers."""
        return self.client(record, root).call(
            "workspace.stat", grant_id=record["grant_id"], path="")

    def lease(self, record, root):
        """Read Storage-authoritative lease with scoped Node credentials."""
        return self.client(record, root).call("grant.lease", grant_id=record["grant_id"])

    def projection(self, record, root):
        """Разделить pinned .agents config и utilities, проверить hashes."""
        files = self.client(record, root).call(
            "grant.config", grant_id=record["grant_id"])["files"]
        total = 0
        for name, value in files.items():
            path = relative(name)
            require(len(path.parts) >= 3 and path.parts[0] == ".agents"
                    and path.parts[1] in {
                        "shared", "codex", "claude", "deepseek", "utilities",
                    }, "InvalidProjection")
            content = base64.b64decode(value["content"], validate=True)
            total += len(content)
            require(total <= 16 * 1024 * 1024, "ProjectionTooLarge")
            require(hashlib.sha256(content).hexdigest() == value["revision"],
                    "ProjectionHashMismatch")
            if path.parts[1] == "utilities":
                target = root / "utilities" / Path(*path.parts[2:])
            else:
                target = root / "config" / Path(*path.parts[1:])
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            target.write_bytes(content)
            target.chmod(0o444)

    def restore(self, record, root):
        """Получить immutable native generation текущей сессии."""
        return self.client(record, root).call(
            "checkpoint.restore", grant_id=record["grant_id"])

    def commit(self, record, root, generation, files):
        """CAS и generation UUID сохраняются при повторе после timeout."""
        return self.client(record, root).call(
            "checkpoint.commit", grant_id=record["grant_id"],
            generation_id=generation, expected_generation=record["generation"],
            consistency="quiesced", files=files)

    def verify_turn(self, record, root, operation_id, text):
        """Проверить запись отдельным RPC, вне FUSE cache."""
        value = self.client(record, root).call(
            "workspace.read", grant_id=record["grant_id"],
            path="turn-" + operation_id + ".txt")
        require(base64.b64decode(value["content"], validate=True)
                == (text + "\n").encode(), "WorkspaceSaveUnconfirmed")

    def write_workspace(self, record, root, data):
        """CAS through the existing Node grant, without Backend storage authority."""
        from .errors import AgentError
        try:
            return self.client(record, root).call('workspace.write',
                grant_id=record['grant_id'], **data)
        except Exception as error:
            known = {'RevisionConflict', 'NotFound', 'NotDirectory', 'NotFile', 'InvalidPath',
                     'Forbidden', 'QuotaExceeded', 'TooLarge', 'WriterPhase', 'GrantExpired',
                     'StaleGrant', 'GrantUnavailable'}
            code = getattr(error, 'code', '')
            raise AgentError(code if code in known else 'WorkspaceWriteUnconfirmed') from None

    def mount(self, record, root, runtime):
        """Запустить существующий FUSE в cgroup службы и её namespace."""
        log = open(root / "fuse.log", "ab", buffering=0)
        try:
            process = runtime.spawn(runtime.fuse_command(root), log)
        finally:
            log.close()
        for _ in range(100):
            if os.path.ismount(root / "workspace"):
                return process
            require(process.poll() is None, "FuseExited")
            time.sleep(0.1)
        raise RuntimeError("FuseMountTimeout")
