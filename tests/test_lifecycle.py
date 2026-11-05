"""Проверять state machine с fake Docker/Storage и настоящей local SQLite."""

import base64
import copy
import hashlib
import json
import sqlite3
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from ocean_node_agent import native
from ocean_node_agent.errors import AgentError
from ocean_node_agent.registry import Registry
from ocean_node_agent.service import Service


def uid():
    return str(uuid.uuid4())


class FakeProcess:
    def poll(self):
        return None


class FakeRuntime:
    """Не является доказательством Docker/FUSE isolation."""

    def __init__(self):
        self.processes = {}
        self.containers = {}
        self.mount_ok = True
        self.turns = 0
        self.stop_error = False

    def prepare_access(self, record, root):
        pass

    @staticmethod
    def name(record):
        return record["session_id"] + "-" + str(record["epoch"])

    def inventory(self):
        return []

    def ready(self):
        return True

    def start(self, record, root):
        self.containers[self.name(record)] = root

    def running(self, record):
        return self.name(record) in self.containers

    def stop(self, record):
        if self.stop_error:
            raise AgentError("StopFailed")
        self.containers.pop(self.name(record), None)

    def remove(self, record):
        self.stop(record)

    def mount_alive(self, root):
        return self.mount_ok

    def mounted(self, root):
        return False

    def unmount(self, root):
        pass

    def turn(self, record, operation_id, text):
        self.turns += 1
        root = self.containers[self.name(record)]
        with (root / "native/history.jsonl").open("ab") as stream:
            stream.write(json.dumps({"id": operation_id,
                "text": text}).encode()
                         + b"\n")
        db = sqlite3.connect(root / "native/state.db")
        try:
            with db:
                db.execute("INSERT INTO turns VALUES(?,?)", (operation_id,
                    text))
        finally:
            db.close()


class FakeStorage:
    """Моделировать scoped RPC и неизвестный commit ACK, не durability ZFS."""

    def __init__(self):
        self.generation = None
        self.payload = None
        self.fail = False
        self.lose_ack = False
        self.commits = []

    def probe(self, record, root):
        if self.fail:
            raise AgentError("StaleGrant")

    def authorize(self, record, root, grant):
        self.probe(record, root)

    def projection(self, record, root):
        pass

    def mount(self, record, root, runtime):
        return FakeProcess()

    def verify_turn(self, *args):
        if self.fail:
            raise AgentError("SaveFailed")

    def restore(self, record, root):
        return self.payload or {"generation": None, "files": {}}

    def commit(self, record, root, generation, files):
        if self.fail:
            raise AgentError("StorageDown")
        self.commits.append(generation)
        self.generation = generation
        self.payload = {
            "generation": generation, "files": files,
            "manifest": {
                "session_id": record["session_id"], "epoch": record["epoch"],
                "generation": generation, "native_session_id": "test-native",
                "agent_type": native.AGENT, "harness_version": native.VERSION,
                "consistency": "quiesced", "files": {
                    k: hashlib.sha256(base64.b64decode(v)).hexdigest()
                    for k, v in files.items()
                },
            },
        }
        if self.lose_ack:
            self.lose_ack = False
            raise TimeoutError()
        return {"generation": generation, "durable": True}


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.registry = Registry(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.registry.close)
        self.runtime, self.storage = FakeRuntime(), FakeStorage()
        self.service = Service({"node_id": "ocean-node-test"}, self.registry,
                               self.storage, self.runtime)
        self.service.reconcile()
        self.session, self.grant_id, self.epoch = uid(), uuid.uuid4().hex, 1

    def request(self, operation, data=None):
        return {
            "version": 1, "operation_id": uid(), "operation": operation,
            "node_id": "ocean-node-test", "session_id": self.session,
            "grant_id": self.grant_id, "epoch": self.epoch, "data": data or {},
        }

    def call(self, operation, data=None):
        return self.service.handle(self.request(operation, data))

    def prepare(self):
        return self.call("session.prepare", {
            "grant": {"grant_id": self.grant_id, "epoch": self.epoch,
                      "token": "secret-token-for-unit-test-only",
                      "expires_at": time.time() + 300,
                      "generation": self.storage.generation},
            "restore": self.storage.generation is not None,
            "native_session_id": "test-native",
        })

    def running(self):
        self.assertIn("result", self.prepare())
        self.assertIn("result", self.call("session.start"))

    def saved(self):
        self.running()
        self.assertIn("result", self.call("session.turn", {"text": "Привет"}))
        self.assertIn("result", self.call("session.quiesce"))
        response = self.call("session.checkpoint")
        self.assertTrue(response["result"]["durable"])
        return response["result"]["generation"]

    def test_full_lifecycle_and_new_container_restore(self):
        generation = self.saved()
        self.assertIn("result", self.call("session.finish",
            {"generation": generation}))
        self.epoch += 1
        self.grant_id = uuid.uuid4().hex
        self.running()
        self.assertIn("result", self.call("session.turn",
            {"text": "Продолжение"}))
        native.validate(self.service.root(self.registry.get(
            self.session)) / "native",
                        "test-native")
        self.assertEqual(self.runtime.turns, 2)

    def test_retry_turn_is_exactly_once(self):
        self.running()
        request = self.request("session.turn", {"text": "one"})
        first = self.service.handle(request)
        self.assertEqual(first, self.service.handle(request))
        self.assertEqual(self.runtime.turns, 1)
        request["data"]["text"] = "different"
        with self.assertRaisesRegex(AgentError, "OperationConflict"):
            self.service.handle(request)

    def test_pending_operation_never_blindly_replays(self):
        self.running()
        request = self.request("session.turn", {"text": "one"})
        self.registry.begin(request)
        with self.assertRaisesRegex(AgentError, "OutcomeUnknown"):
            self.service.handle(request)
        self.assertEqual(self.runtime.turns, 0)

    def test_epoch_conflict_and_no_second_container(self):
        self.running()
        self.assertEqual(self.prepare()["error"]["code"],
            "LocalRecoveryRequired")
        self.epoch += 1
        self.assertEqual(self.call("session.start")["error"]["code"],
            "EpochConflict")
        self.assertEqual(len(self.runtime.containers), 1)

    def test_no_cleanup_without_durable_ack(self):
        self.running()
        root = self.service.root(self.registry.get(self.session))
        response = self.call("session.finish", {"generation": uid()})
        self.assertEqual(response["error"]["code"], "DurableAckRequired")
        self.assertTrue((root / "native/state.db").exists())

    def test_checkpoint_denied_while_running(self):
        self.running()
        self.assertEqual(self.call("session.checkpoint")["error"]["code"],
            "InvalidState")

    def test_checkpoint_failure_keeps_staging_and_reuses_generation(self):
        self.running()
        self.call("session.turn", {"text": "one"})
        self.call("session.quiesce")
        self.storage.lose_ack = True
        self.assertIn("error", self.call("session.checkpoint"))
        record = self.registry.get(self.session)
        self.assertEqual(record["state"], "SaveFailed")
        self.assertTrue((self.service.root(
            record) / "native/state.db").exists())
        self.assertIn("result", self.call("session.checkpoint"))
        self.assertEqual(self.storage.commits[0], self.storage.commits[1])

    def test_restart_stops_writers_and_requires_reauthorization(self):
        self.running()
        self.service.reconcile()
        self.assertEqual(self.registry.get(self.session)["state"],
            "RecoveryRequired")
        self.assertIn("error", self.call("session.turn",
            {"text": "forbidden"}))
        self.assertIn("error", self.prepare())

    def test_storage_loss_stops_and_preserves_state(self):
        self.running()
        self.storage.fail = True
        self.service.tick()
        record = self.registry.get(self.session)
        self.assertEqual(record["state"], "RecoveryRequired")
        self.assertFalse(self.runtime.running(record))
        self.assertTrue((self.service.root(
            record) / "native/state.db").exists())

    def test_expiry_watchdog_stops_without_service_lock(self):
        self.running()
        record = self.registry.get(self.session)
        self.service.leases[self.session] = (record, time.monotonic() - 1)
        self.service.expire_writers()
        self.assertFalse(self.runtime.running(record))

    def test_expired_turn_no_write(self):
        self.running()
        self.service.deadlines[self.session] = 0
        self.assertIn("error", self.call("session.turn", {"text": "late"}))
        self.assertEqual(self.runtime.turns, 0)
        self.assertEqual(self.registry.get(self.session)["state"],
            "RecoveryRequired")

    def test_fuse_crash_blocks_start_and_keeps_staging(self):
        self.prepare()
        self.runtime.mount_ok = False
        self.assertIn("error", self.call("session.start"))
        self.assertEqual(len(self.runtime.containers), 0)

    def test_container_crash_detected(self):
        self.running()
        self.runtime.containers.clear()
        self.service.tick()
        self.assertEqual(self.registry.get(self.session)["state"],
            "RecoveryRequired")

    def test_stop_failure_never_reports_quiesced(self):
        self.running()
        self.runtime.stop_error = True
        self.assertIn("error", self.call("session.quiesce"))
        record = self.registry.get(self.session)
        self.assertFalse(record["writers_stopped"])
        self.assertEqual(record["state"], "RecoveryRequired")

    def test_restore_hash_tamper_is_rejected(self):
        generation = self.saved()
        self.call("session.finish", {"generation": generation})
        self.storage.payload["files"]["history.jsonl"] = base64.b64encode(
            b"bad\n").decode()
        self.epoch += 1
        self.grant_id = uuid.uuid4().hex
        self.assertEqual(self.prepare()["error"]["code"],
            "CheckpointHashMismatch")

    def test_restore_incompatible_version_rejected(self):
        generation = self.saved()
        self.call("session.finish", {"generation": generation})
        self.storage.payload["manifest"]["harness_version"] = "unknown"
        self.epoch += 1
        self.grant_id = uuid.uuid4().hex
        self.assertEqual(self.prepare()["error"]["code"],
            "IncompatibleManifest")

    def test_single_registry_authority(self):
        with self.assertRaises(BlockingIOError):
            Registry(self.temp.name)

    def test_arbitrary_options_rejected_before_journal(self):
        request = self.request("session.start", {"image": "attacker"})
        with self.assertRaisesRegex(AgentError, "InvalidFields"):
            self.service.handle(request)

    def test_uuid_traversal_rejected(self):
        request = self.request("session.start")
        request["session_id"] = "../../host"
        with self.assertRaisesRegex(AgentError, "InvalidUUID"):
            self.service.handle(request)
