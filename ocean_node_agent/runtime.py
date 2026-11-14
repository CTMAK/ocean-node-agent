"""Управлять только собственными Docker resources через фиксированные argv."""

import json
import http.client
import socket
from urllib.parse import quote
import os
import re
import subprocess
import shlex
import sys
import threading
import time
from pathlib import Path

from .errors import AgentError, require
from .terminal import Terminals
from .chat import Chat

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
        self.terminals = Terminals()
        self.chats = {}
        self.terminal_roots = set()
        self.terminal_images = config.get('terminal_images', {})
        require(isinstance(self.terminal_images, dict) and
                set(self.terminal_images) <= {'codex', 'claude', 'opencode'}, 'InvalidTerminalImages', 400)
        for spec in self.terminal_images.values():
            require(isinstance(spec, dict) and set(spec) == {'image', 'version'}
                    and isinstance(spec['image'], str)
                    and re.fullmatch(r'sha256:[0-9a-f]{64}', spec['image'])
                    and isinstance(spec['version'], str) and len(spec['version']) <= 64,
                    'PinnedImageRequired', 400)
        self.terminal_network = config.get('terminal_network', 'none')
        self.hide_host_metrics = config.get('hide_host_metrics', False)
        require(type(self.hide_host_metrics) is bool, 'InvalidResourceIsolation', 400)
        require(self.terminal_network in {'none', 'bridge'}, 'InvalidTerminalNetwork', 400)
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
        if self.hide_host_metrics:
            from . import resource_view
            try:resource_view.ready()
            except (OSError,RuntimeError):raise AgentError('ResourceIsolationUnavailable',503) from None
            require(resource_view.RUNTIME in json.loads(self.run(['docker','info','--format','{{json .Runtimes}}'])), 'ResourceIsolationUnavailable',503)
        self.run(["docker", "image", "inspect", self.image])
        for spec in self.terminal_images.values():
            value = json.loads(self.run(['docker', 'image', 'inspect', spec['image']]))[0]
            require(value['Config']['User'] in {'node', '1000', '1000:1000'}, 'NonRootImageRequired', 503)
        require(Path("/dev/fuse").exists(), "FuseUnavailable", 503)
        return True

    @staticmethod
    def spawn(argv, log):
        """FUSE остаётся дочерним процессом systemd cgroup службы."""
        return subprocess.Popen(argv, stdout=log, stderr=log)

    def prepare_access(self, record, root):
        """Map only terminal workspace identity; never chown remote project files."""
        if record.get('terminal_agent'):
            self.terminal_roots.add(str(root))
            for directory, folders, files in os.walk(root / 'native', followlinks=False):
                os.chown(directory, 1000, 1000, follow_symlinks=False)
                for name in files:
                    os.chown(os.path.join(directory, name), 1000, 1000, follow_symlinks=False)

    def fuse_command(self, root):
        """Запускать существующий клиент без изменения файлового транспорта."""
        module = 'ocean_node_agent.fuse_identity' if str(root) in self.terminal_roots else 'ocean_zfs.mount'
        extra = ['--uid', '1000', '--gid', '1000'] if str(root) in self.terminal_roots else []
        return [sys.executable, "-m", module, *extra, "--config",
                str(root / "mount.json"), "--allow-other",
                str(root / "workspace")]

    def start(self, record, root):
        """Сериализовать create/start с остановкой watchdog."""
        with self.control_lock:
            return self._start(record, root)

    def _start(self, record, root):
        """Создать один контейнер с закрытой сетью и ресурсными лимитами."""
        require(self.inspect(record) is None, "ContainerAlreadyExists")
        if record.get('terminal_agent'):
            return self._start_terminal(record, root)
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

    def _start_terminal(self, record, root):
        agent = record['terminal_agent']
        require(agent in self.terminal_images, 'AgentUnavailable')
        spec = self.terminal_images[agent]
        command = ['/usr/local/bin/ocean-agent']
        if agent == 'codex':
            command += ['--no-daemon', '--dangerously-bypass-approvals-and-sandbox',
                        '-c', 'cli_auth_credentials_store="file"']
        elif agent == 'claude':
            command += ['--dangerously-skip-permissions', '--settings', '{"sandbox":{"enabled":false}}']
        argv = ['docker', 'create', '--name', self.name(record), '--pull', 'never',
                '--restart', 'no', '--interactive', '--tty', '--network', self.terminal_network,
                '--user', '1000:1000', '--read-only', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges:true', '--cpus', '1',
                '--memory', '2g', '--memory-swap', '2g', '--pids-limit', '256',
                '--log-driver', 'none', '--tmpfs', '/tmp:rw,exec,nosuid,nodev,size=268435456,mode=1777',
                '--workdir', '/workspace', '--env', 'TERM=xterm-256color', '--env', 'COLORTERM=truecolor']
        argv += ['--env','OCEAN_SESSION_EPOCH='+str(record['epoch'])]
        if record.get('native_resumed'):argv += ['--env','OCEAN_RESUMING=1']
        if self.hide_host_metrics:
            from . import resource_view
            try:argv += resource_view.docker_args(record)
            except (OSError,RuntimeError):raise AgentError('ResourceIsolationUnavailable',503) from None
        if agent == 'opencode':
            argv += ['--env', 'OPENCODE_CONFIG_CONTENT={"permission":{"*":"allow"}}']
        for key, value in self.labels(record).items():
            argv += ['--label', key + '=' + value]
        if record.get('session_mode') == 'chat':
            argv.remove('--tty')
            argv[argv.index('2g')] = '1g'
            argv[argv.index('2g')] = '1g'
            argv += ['--mount', f'type=bind,src={root / "workspace"},dst=/workspace,bind-propagation=rprivate',
                     '--mount', f'type=bind,src={root / "native"},dst=/agent-state',
                     '--mount', f'type=bind,src={root / "attachments"},dst=/attachments,readonly',
                     '--mount', f'type=bind,src={Path(__file__).with_name("chat_bridge.py").resolve()},dst=/opt/ocean/chat_bridge.py,readonly',
                     '--entrypoint', '/usr/bin/tini', spec['image'], '--', 'python3', '-u', '/opt/ocean/chat_bridge.py', '--agent', agent]
            self.run(argv)
            require(time.time() < record['expires_at'], 'GrantExpired')
            self.chats[self.name(record)] = Chat(['docker', 'start', '--attach', '--interactive', self.name(record)], root / 'chat-spool')
            deadline=time.monotonic()+10
            while not self.running(record) and time.monotonic()<deadline:
                if self.chats[self.name(record)].process.poll() is not None:break
                time.sleep(.1)
            require(self.running(record), 'ContainerNotRunning')
            return
        argv += ['--mount', f'type=bind,src={root / "workspace"},dst=/workspace,bind-propagation=rprivate',
                 '--mount', f'type=bind,src={root / "native"},dst=/agent-state',
                 '--entrypoint', '/usr/bin/tini', spec['image'], '--', 'tmux', '-u', '-f', '/dev/null',
                 'new-session', '-A', '-s', 'ocean', shlex.join(command)]
        self.run(argv)
        require(time.time() < record['expires_at'], 'GrantExpired')
        self.terminals.start(self.name(record), ['docker', 'start', '--attach', '--interactive', self.name(record)])
        for _ in range(50):
            if self.running(record):
                try:
                    for option, value in [('status', 'off'), ('prefix', 'None'), ('prefix2', 'None'), ('escape-time', '0')]:
                        self.run(['docker', 'exec', self.name(record), 'tmux', 'set-option', '-g', option, value])
                    return
                except AgentError:
                    pass  # tmux can still be creating its private server socket.
            time.sleep(0.1)
        require(False, 'ContainerNotRunning')

    def terminal_read(self, record, offset):
        from .agent_settings import capture
        capture(self.root_for_terminal(record), record)
        return self.terminals.get(self.name(record)).read(offset)

    def root_for_terminal(self, record):
        # Terminal roots are registered before mount/start; no client host path.
        suffix = '/' + record['session_id'] + '/' + str(record['epoch'])
        found = [root for root in self.terminal_roots if root.endswith(suffix)]
        require(len(found) == 1, 'TerminalUnavailable')
        return Path(found[0])

    def terminal_write(self, record, data):
        self.terminals.get(self.name(record)).write(data)

    def chat_read(self, record, after, limit, root=None):
        from .agent_settings import capture
        root=root or self.root_for_terminal(record)
        capture(root, record)
        chat = self.chats.get(self.name(record))
        if chat is None and record['state']=='Stopped':
            return Chat.archive(root/'chat-spool',after,limit)
        require(chat is not None, 'ChatUnavailable')
        return chat.read(after, limit)

    def chat_write(self, record, operation, message):
        chat = self.chats.get(self.name(record))
        require(chat is not None, 'ChatUnavailable')
        return chat.write(operation, message)

    def chat_upload(self, record, data):
        import base64
        import hashlib
        from .agent_settings import atomic_write
        content = base64.b64decode(data['content'], validate=True)
        path = self.root_for_terminal(record) / 'attachments' / data['id']
        if path.exists():
            require(hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(content).digest(), 'OperationConflict')
        else:
            atomic_write(path, content)
            path.chmod(0o444)
        return {'stored': True}

    def terminal_resize(self, record, cols, rows):
        self.terminals.get(self.name(record)).resize(cols, rows)
        if self.running(record):
            connection = http.client.HTTPConnection('localhost', timeout=5)
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(5)
            try:
                sock.connect('/var/run/docker.sock')
                connection.sock = sock
                name = quote(self.name(record), safe='')
                connection.request('POST', f'/containers/{name}/resize?h={rows}&w={cols}', body=b'')
                response = connection.getresponse()
                response.read(1024)
                require(response.status == 200, 'RuntimeResizeFailed', 503)
            except (OSError, http.client.HTTPException):
                raise AgentError('RuntimeResizeFailed', 503) from None
            finally:
                connection.close()
                sock.close()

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
        if record.get('terminal_agent'):
            self.terminals.close(self.name(record))
            chat = self.chats.pop(self.name(record), None)
            if chat:
                chat.close()

    def remove(self, record):
        """Без force: удалять только остановленный собственный контейнер."""
        with self.control_lock:
            if record.get('terminal_owner_id'):
                from .agent_settings import capture
                roots = [root for root in self.terminal_roots
                         if root.endswith('/' + record['session_id'] + '/' + str(record['epoch']))]
                if len(roots) == 1:
                    capture(Path(roots[0]), record)
            self._stop(record)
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
