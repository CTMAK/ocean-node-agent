"""Security contract tests argv, credentials и native consistency."""

import errno
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ocean_node_agent import native
from ocean_node_agent.errors import AgentError
from ocean_node_agent.harness import assert_hidden
from ocean_node_agent.runtime import Runtime
from ocean_node_agent.server import common_name, load_config
from ocean_node_agent.validation import relative


class SecurityTest(unittest.TestCase):
    def test_paths_reject_aliases_and_traversal(self):
        for value in ("../outside", "/absolute", "a//b", "a/./b", "a/../b",
                      "a\\b", "a\x00b", "a/.zfs/snapshot"):
            with self.subTest(value=value), self.assertRaises(AgentError):
                relative(value)

    def test_only_pinned_admin_image_is_allowed(self):
        with self.assertRaisesRegex(AgentError, "PinnedImageRequired"):
            Runtime({"node_id": "ocean-node-test", "image": "python:latest"})

    def test_docker_security_flags_and_fixed_command(self):
        runtime = Runtime({"node_id": "ocean-node-test",
                           "image": "python@sha256:" + "a" * 64})
        record = {"session_id": "example", "epoch": 1, "grant_id": "b" * 32,
                  "expires_at": 9999999999}
        commands = []
        with patch.object(runtime, "inspect", return_value=None), \
                patch.object(runtime, "running", return_value=True), \
                patch.object(runtime, "run",
                    side_effect=lambda argv: commands.append(argv)):
            runtime.start(record, Path("/var/lib/ocean-node-agent/example/1"))
        create = commands[0]
        self.assertEqual(create[create.index("--network") + 1], "none")
        self.assertEqual(create[create.index("--cap-drop") + 1], "ALL")
        for flag in ("--memory", "--pids-limit", "--cpus", "--read-only"):
            self.assertIn(flag, create)
        for flag in ("--privileged", "--pid", "--device", "--cap-add"):
            self.assertNotIn(flag, create)
        self.assertIn("/opt/ocean-test.py", create)
        mounts = [create[i + 1] for i,
            value in enumerate(create) if value == "--mount"]
        self.assertEqual(len(mounts), 5)
        self.assertTrue(all("rprivate" in mount for mount in mounts))
        self.assertTrue(any(
            "dst=/agent-config,bind-propagation=rprivate,readonly" in x
                            for x in mounts))
        self.assertFalse(any("docker.sock" in x for x in create))

    def test_foreign_container_labels_cannot_be_stopped(self):
        runtime = Runtime({"node_id": "ocean-node-test",
                           "image": "python@sha256:" + "a" * 64})
        record = {"session_id": "example", "epoch": 1, "grant_id": "b" * 32}
        foreign = {"Name": "/" + runtime.name(record),
            "Config": {"Labels": {}}}
        with patch.object(runtime, "inventory", return_value=[foreign]), \
                patch.object(runtime, "run") as run:
            with self.assertRaisesRegex(AgentError,
                "ContainerOwnershipMismatch"):
                runtime.stop(record)
            run.assert_not_called()

    def test_backend_certificate_rejected_as_storage_node(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "config.json"
            config = {
                "node_id": "ocean-node-test", "listen": "127.0.0.1",
                    "port": 9443,
                "state_root": temporary, "image": "unused", "tls": {},
                "backend_cn": "controller", "storage": {
                    "url": "https://storage", "ca": "ca", "cert": "backend",
                    "key": "key",
                },
            }
            path.write_text(json.dumps(config))
            cert = {"subject": ((("commonName", "ocean-backend"),),)}
            with patch("ssl._ssl._test_decode_cert", return_value=cert):
                with self.assertRaisesRegex(AgentError,
                    "StorageNodeCertificateRequired"):
                    load_config(path)

    def test_ambiguous_certificate_identity_rejected(self):
        cert = {"subject": ((("commonName", "controller"),),
                            (("commonName", "other"),))}
        self.assertIsNone(common_name(cert))

    def test_partial_jsonl_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "native"
            native.initialize(root, "native")
            (root / "history.jsonl").write_bytes(b'{"id":"partial"}')
            with self.assertRaisesRegex(AgentError, "IncompleteJSONL"):
                native.validate(root, "native")

    def test_open_wal_database_backup_includes_committed_rows(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "native"
            native.initialize(root, "native")
            db = sqlite3.connect(root / "state.db")
            try:
                with db:
                    db.execute("INSERT INTO turns VALUES('one','committed')")
                (root / "history.jsonl").write_text(
                    '{"id":"one","text":"committed"}\n')
                self.assertTrue((root / "state.db-wal").exists())
                # Соединение открыто, writers quiesced: Backup API учитывает WAL.
                files = native.snapshot(root, Path(temporary) / "snapshot",
                    "native")
                self.assertEqual(set(files), native.FILES)
                native.validate(Path(temporary) / "snapshot", "native")
            finally:
                db.close()


class ScopeProbeTest(unittest.TestCase):
    def test_missing_and_forbidden_paths_are_hidden(self):
        for code in (errno.ENOENT, errno.EACCES, errno.EPERM):
            with self.subTest(code=code), patch(
                    "os.stat", side_effect=OSError(code, "probe")):
                assert_hidden("/workspace/.agents")

    def test_visible_path_is_rejected(self):
        with patch("os.stat", return_value=object()):
            with self.assertRaises(RuntimeError):
                assert_hidden("/workspace/.agents")

    def test_unexpected_filesystem_error_is_not_success(self):
        with patch("os.stat", side_effect=OSError(errno.EIO, "probe")):
            with self.assertRaises(OSError):
                assert_hidden("/workspace/.agents")
