"""Unit проверки rootless launcher и узкой проекции FUSE UID/GID."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ocean_node_agent.errors import AgentError
from ocean_node_agent.fuse_identity import mapped_workspace
from ocean_node_agent.podman_runtime import PodmanRuntime
from ocean_node_agent.runtime import Runtime


class MappingTest(unittest.TestCase):
    def test_metadata_projection_preserves_storage_permissions(self):
        class Base:
            def getattr(self, path, fh=None):
                return {"st_uid": 0, "st_gid": 0, "st_mode": 0o100600,
                        "st_size": 40}
        value = mapped_workspace(Base, 1001, 1001)().getattr("/file")
        self.assertEqual(value, {"st_uid": 1001, "st_gid": 1001,
                                 "st_mode": 0o100600, "st_size": 40})

    def runtime(self, uid=1001):
        account = SimpleNamespace(pw_uid=uid, pw_gid=uid,
                                  pw_name="ocean-runtime",
                                  pw_dir="/var/lib/ocean-runtime")
        with patch("pwd.getpwnam", return_value=account):
            return PodmanRuntime({"node_id": "ocean-node-test",
                                  "state_root": "/trial",
                                  "image": "python@sha256:" + "a" * 64},
                                 "ocean-runtime")

    def test_root_account_rejected(self):
        with self.assertRaisesRegex(AgentError, "RootlessUserRequired"):
            self.runtime(0)

    def test_launcher_drops_environment_and_selects_fixed_user(self):
        runtime = self.runtime()
        with patch.object(Runtime, "run", return_value="ok") as run:
            self.assertEqual(runtime.run(["docker", "ps", "-aq"]), "ok")
            argv = run.call_args.args[0]
            self.assertEqual(argv[:4], ["/usr/sbin/runuser", "--user",
                                       "ocean-runtime", "--"])
            self.assertIn("-i", argv)
            self.assertEqual(argv[-3:], ["/usr/bin/podman", "ps", "-aq"])

    def test_private_grant_config_not_passed_to_runtime(self):
        runtime = self.runtime()
        self.assertFalse(any("mount.json" in arg for arg in runtime.prefix))
        argv = runtime.fuse_command(Path("/trial/session/1"))
        self.assertIn("ocean_node_agent.fuse_identity", argv)
        self.assertIn("1001", argv)

    def test_ready_rejects_rootful_fallback(self):
        runtime = self.runtime()
        with patch.object(runtime, "run", return_value=(
                '{"host":{"security":{"rootless":false}}}')):
            with self.assertRaisesRegex(AgentError, "RootlessRuntimeRequired"):
                runtime.ready()
