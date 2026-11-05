"""Изолированный rootless Podman trial, не замена рабочего Docker runtime."""

import json
import os
import pwd
import stat
import sys
from pathlib import Path

from .errors import require
from .runtime import Runtime


class PodmanRuntime(Runtime):
    """Запускать container CLI только от выделенного пользователя worker."""

    def __init__(self, config, username):
        super().__init__(config)
        account = pwd.getpwnam(username)
        require(account.pw_uid > 0 and account.pw_gid > 0,
                "RootlessUserRequired", 400)
        require(account.pw_name != "deploy", "DedicatedRuntimeUserRequired", 400)
        self.uid, self.gid = account.pw_uid, account.pw_gid
        self.prefix = [
            "/usr/sbin/runuser", "--user", account.pw_name, "--",
            "/usr/bin/env", "-i", "HOME=" + account.pw_dir,
            "USER=" + account.pw_name, "LOGNAME=" + account.pw_name,
            "PATH=/usr/bin:/bin", f"XDG_RUNTIME_DIR=/run/user/{self.uid}",
            f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{self.uid}/bus",
            "/usr/bin/podman",
        ]
        self.state_root = Path(config["state_root"])

    def run(self, argv, *, input_text=None, timeout=30):
        """Не давать API выбирать пользователя, socket или аргументы launcher."""
        if argv[0] == "docker":
            argv = [*self.prefix, *argv[1:]]
        return super().run(argv, input_text=input_text, timeout=timeout)

    def ready(self):
        """Не допускать тихий fallback в rootful Podman."""
        info = json.loads(self.run(["docker", "info", "--format", "json"]))
        require(info["host"]["security"]["rootless"] is True,
                "RootlessRuntimeRequired", 503)
        self.run(["docker", "image", "inspect", self.image])
        require(Path("/dev/fuse").exists(), "FuseUnavailable", 503)
        return True

    def prepare_access(self, record, root):
        """Открыть только проход к public mounts; private файлы остаются 0600.

        У runtime UID нет права читать/list session root и registry. Native
        принадлежит runtime UID; projection читается по ACL. Нельзя применять
        рекурсивный chown ко всему staging: там mount.json с grant token.
        """
        require(root.parent.parent == self.state_root, "UnexpectedStagingRoot")
        for directory in (self.state_root, root.parent, root):
            Runtime.run(["setfacl", "-m", f"u:{self.uid}:--x", str(directory)])
        for name in ("config", "utilities"):
            for directory, _, filenames in os.walk(root / name):
                Runtime.run(["setfacl", "-m", f"u:{self.uid}:r-x", directory])
                for filename in filenames:
                    path = os.path.join(directory, filename)
                    require(stat.S_ISREG(os.lstat(path).st_mode),
                            "UnsafeProjection")
                    Runtime.run(["setfacl", "-m", f"u:{self.uid}:r--", path])
        for directory, subdirectories, filenames in os.walk(root / "native"):
            for path in [directory, *[os.path.join(directory, n)
                                     for n in subdirectories + filenames]]:
                info = os.lstat(path)
                require(not stat.S_ISLNK(info.st_mode)
                        and (stat.S_ISDIR(info.st_mode)
                             or stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
                        "UnsafeNativePath")
                os.chown(path, self.uid, self.gid, follow_symlinks=False)

    def fuse_command(self, root):
        """FUSE остаётся root и выдаёт runtime UID только filesystem metadata."""
        return [sys.executable, "-m", "ocean_node_agent.fuse_identity",
                "--uid", str(self.uid), "--gid", str(self.gid),
                "--config", str(root / "mount.json"), "--allow-other",
                str(root / "workspace")]
