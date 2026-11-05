"""Управлять только собственными Docker resources через фиксированные argv."""

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from .errors import AgentError, require

OWNER = "ocean-node-agent-v1"


class Runtime:
    """Не принимать image, host paths, команды или Docker options из API."""

    def __init__(self, config):
        self.node = config["node_id"]
        self.image = config["image"]
        require(re.fullmatch(r"[\w./:-]+@sha256:[0-9a-f]{64}", self.image),
                "PinnedImageRequired", 400)
        self.harness = Path(__file__).with_name("harness.py").resolve()
        self.processes = {}
        self.control_lock = threading.RLock()

    @staticmethod
    def run(argv, *, input_text=None, timeout=30):
        """Не исполнять shell; не включать stderr/секреты в API ошибки."""
        try:
            value = subprocess.run(
                argv, input=input_text, text=True, capture_output=True,
                timeout=timeout, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise AgentError("RuntimeUnavailable", 503) from None
        require(value.returncode == 0, "RuntimeCommandFailed", 503)
        return value.stdout.strip()

    def labels(self, record):
        """Стабильно связать контейнер с node/session/grant/epoch."""
        return {
            "io.ocean.owner": OWNER,
            "io.ocean.node": self.node,
            "io.ocean.session": record["session_id"],
            "io.ocean.grant": record["grant_id"],
            "io.ocean.epoch": str(record["epoch"]),
        }

    @staticmethod
    def name(record):
        """Детерминированное имя позволяет найти interrupted create."""
        return "ocean-" + record["session_id"] + "-" + str(record["epoch"])

    def inventory(self):
        """Перечислять только контейнеры нашего owner и Node identity."""
        ids = self.run([
            "docker", "ps", "-aq", "--filter", "label=io.ocean.owner=" + OWNER,
            "--filter", "label=io.ocean.node=" + self.node,
        ]).split()
        if not ids:
            return []
        return json.loads(self.run(["docker", "inspect", *ids]))

    def inspect(self, record):
        """Проверить все labels перед stop/remove контейнера."""
        found = [item for item in self.inventory()
                 if item["Name"].lstrip("/") == self.name(record)]
        if not found:
            return None
        item = found[0]
        require(all(item["Config"]["Labels"].get(k) == v
                    for k, v in self.labels(record).items()),
                "ContainerOwnershipMismatch")
        return item

    def ready(self):
        """Не скачивать образы автоматически; требовать локальный digest."""
        self.run(["docker", "info", "--format", "{{.ServerVersion}}"])
        self.run(["docker", "image", "inspect", self.image])
        require(Path("/dev/fuse").exists(), "FuseUnavailable", 503)
        return True

    @staticmethod
    def spawn(argv, log):
        """FUSE остаётся дочерним процессом systemd cgroup службы."""
        return subprocess.Popen(argv, stdout=log, stderr=log)

    def prepare_access(self, record, root):
        """Docker v0.1 использует root-owned staging без смены владельцев."""

    def fuse_command(self, root):
        """Запускать существующий клиент без изменения файлового транспорта."""
        return [sys.executable, "-m", "ocean_zfs.mount", "--config",
                str(root / "mount.json"), "--allow-other",
                str(root / "workspace")]

    def start(self, record, root):
        """Сериализовать create/start с остановкой watchdog."""
        with self.control_lock:
            return self._start(record, root)

    def _start(self, record, root):
        """Создать один контейнер с закрытой сетью и ресурсными лимитами."""
        require(self.inspect(record) is None, "ContainerAlreadyExists")
        argv = [
            "docker", "create", "--name", self.name(record),
            "--pull", "never", "--restart", "no", "--network", "none",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true",
            "--read-only", "--cpus", "1", "--memory", "256m",
            "--memory-swap", "256m", "--pids-limit", "64",
            "--ulimit", "nofile=256:256", "--log-driver", "none",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=67108864,mode=1777",
            "--workdir", "/workspace", "--env", "PYTHONDONTWRITEBYTECODE=1",
        ]
        for key, value in self.labels(record).items():
            argv += ["--label", key + "=" + value]
        for source, target, readonly in (
            (root / "workspace", "/workspace", False),
            (root / "config", "/agent-config", True),
            (root / "utilities", "/utilities", True),
            (root / "native", "/agent-state", False),
            (self.harness, "/opt/ocean-test.py", True),
        ):
            mount = (f"type=bind,src={source},dst={target},"
                     "bind-propagation=rprivate")
            if readonly:
                mount += ",readonly"
            argv += ["--mount", mount]
        argv += ["--entrypoint", "python3", self.image,
                 "/opt/ocean-test.py", "idle"]
        self.run(argv)
        require(time.time() < record["expires_at"], "GrantExpired")
        self.run(["docker", "start", self.name(record)])
        require(self.running(record), "ContainerNotRunning")

    def running(self, record):
        """Убедиться, что найден именно наш работающий контейнер."""
        item = self.inspect(record)
        return bool(item and item["State"]["Running"])

    def turn(self, record, operation_id, text):
        """Единственная команда exec фиксирована; текст идёт через stdin."""
        require(self.running(record), "ContainerNotRunning")
        output = self.run([
            "docker", "exec", "-i", self.name(record), "python3",
            "/opt/ocean-test.py", "turn", "--id", operation_id,
        ], input_text=json.dumps({"text": text}) + "\n", timeout=30)
        require(json.loads(output) == {
            "turn_id": operation_id, "writers_closed": True,
        }, "InvalidTurnReceipt")

    def stop(self, record):
        """Не пересекать watchdog stop с create/start."""
        with self.control_lock:
            return self._stop(record)

    def _stop(self, record):
        """Остановить весь container cgroup, затем проверить Docker state."""
        item = self.inspect(record)
        if item and (item["State"]["Running"] or item["State"]["Restarting"]):
            self.run(["docker", "stop", "--time", "5", self.name(record)])
        item = self.inspect(record)
        require(not item or not (item["State"]["Running"]
                                or item["State"]["Restarting"]),
                "WritersStillRunning")

    def remove(self, record):
        """Без force: удалять только остановленный собственный контейнер."""
        self.stop(record)
        if self.inspect(record):
            self.run(["docker", "rm", self.name(record)])

    def mounted(self, root):
        """Не использовать обычный каталог как fallback вместо FUSE."""
        return os.path.ismount(root / "workspace")

    def unmount(self, root):
        """Обычный unmount без lazy/force; ошибка сохраняет staging."""
        if self.mounted(root):
            self.run(["fusermount3", "-u", str(root / "workspace")])
        process = self.processes.pop(str(root), None)
        if process:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                raise AgentError("FuseStillRunning") from None

    def mount_alive(self, root):
        """Сверять FUSE process и mount, не только наличие пути."""
        process = self.processes.get(str(root))
        return bool(process and process.poll() is None and self.mounted(root))
