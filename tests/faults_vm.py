"""Реальные отказные тесты двух VM через SSH и Node API.

Запускать на доверенной машине с SSH deploy/sudo к обеим VM. Storage
credentials остаются на Storage VM; stdout bridge поглощается в памяти.
Создаются только собственные fixtures. Registry/staging не удаляются.
Временное firewall правило ограничивает worker→Storage API и снимается finally.
"""

import json
from pathlib import Path
import shlex
import subprocess
import time
import uuid

SSH = ["ssh", "-F", "/dev/null", "-o", "BatchMode=yes", "-o",
       "ConnectTimeout=8", "-i", str(Path.home() / ".ssh/id_ed25519")]
BRIDGE = ("cd /opt/ocean-node-agent-admin && sudo env "
          "PYTHONPATH=/opt/ocean-node-agent-admin:/opt/ocean-zfs "
          "python3 -m tests.rpc_bridge")


def ssh(host, command, payload=None):
    """Не выводить приватный RPC stdout и не включать payload в argv."""
    result = subprocess.run(
        [*SSH, "deploy@" + host, command],
        input=json.dumps(payload) if payload is not None else None,
        text=True, capture_output=True, timeout=45,
    )
    if result.returncode:
        raise RuntimeError("Remote command failed on " + host)
    return result.stdout


def storage(operation, **data):
    """Административная операция исполняется только на Storage VM."""
    return json.loads(ssh("192.168.1.90", BRIDGE, {
        "target": "storage", "operation": operation, "data": data,
    }))


def node(request=None, path="/v1/rpc"):
    """Вызвать настоящий Node mTLS API через административный клиент."""
    return json.loads(ssh("192.168.1.90", BRIDGE, {
        "target": "node", "request": request, "path": path,
    }))


def worker_python(source):
    """Выполнять только код самого теста, без API-controlled host paths."""
    return ssh("192.168.1.92", "sudo python3 -c " + shlex.quote(source))


class Fixture:
    """Одна новая disposable session; не переиспользовать старые проекты."""

    def __init__(self, ttl=120, state_quota=64 * 1024**2, node_client=None,
                 state_root="/var/lib/ocean-node-agent"):
        self.node = node_client or node
        self.project = "node-fault-" + uuid.uuid4().hex[:12]
        self.session = str(uuid.uuid4())
        storage("project.create", project_id=self.project, owner_id="node-test",
                quotas={"live": 64 * 1024**2, "total": 128 * 1024**2,
                        "state": state_quota})
        storage("file.mkdir", project_id=self.project, path="Backend/API")
        self.grant = storage(
            "grant.create", project_id=self.project, directory="Backend/API",
            session_id=self.session, node_cn="ocean-node-test",
            native_session_id="fault-native", agent_type="ocean-test",
            harness_version="test-v1", ttl_seconds=ttl,
        )
        self.name = "ocean-" + self.session + "-1"
        self.root = state_root + "/" + self.session + "/1"
        self.call("session.prepare", {
            "grant": self.grant, "restore": False,
            "native_session_id": "fault-native",
        })
        self.call("session.start")
        storage("grant.phase", grant_id=self.grant["grant_id"], phase="agent")
        self.call("session.turn", {"text": "durable-before-fault"})

    def request(self, operation, data=None):
        """Сохранить строгую привязку всех команд к fixture UUID/grant."""
        return {"version": 1, "operation_id": str(uuid.uuid4()),
                "operation": operation, "node_id": "ocean-node-test",
                "session_id": self.session, "grant_id": self.grant["grant_id"],
                "epoch": self.grant["epoch"], "data": data or {}}

    def call(self, operation, data=None):
        """Не превращать ошибку API в успешный тест."""
        result = self.node(self.request(operation, data))
        if "error" in result:
            raise RuntimeError(result["error"]["code"])
        return result["result"]

    def check_stopped_and_retained(self, expected="RecoveryRequired"):
        """Проверить API, Docker PID/cgroup и сохранённый native state."""
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            try:
                status = self.call("session.status")
                if status["state"] == expected:
                    break
            except (RuntimeError, subprocess.TimeoutExpired):
                pass
            time.sleep(0.4)
        else:
            raise RuntimeError("Recovery state timeout")
        assert status["writers_stopped"]
        info = json.loads(ssh("192.168.1.92",
                              "sudo docker inspect " + self.name))[0]
        assert not info["State"]["Running"] and info["State"]["Pid"] == 0
        assert not info["State"]["Restarting"]
        source = (
            "from pathlib import Path; import sqlite3; "
            f"p=Path({self.root!r})/'native'; "
            "assert (p/'history.jsonl').stat().st_size>0; "
            "c=sqlite3.connect(p/'state.db'); "
            "assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; "
            "assert c.execute('SELECT count(*) FROM turns').fetchone()[0]==1; "
            "c.close()"
        )
        worker_python(source)
        denied = self.node(self.request("session.turn", {"text": "must-not-write"}))
        assert "error" in denied
        print("PASS", expected, self.session, flush=True)

    def revoke(self):
        """Server fence независимо от локального stop/mount состояния."""
        assert storage("grant.revoke", grant_id=self.grant["grant_id"])["fenced"]


def main():
    """Сбои реального runtime, leases, сети и checkpoint без mocks."""
    fixtures = []
    try:
        fixture = Fixture()
        fixtures.append(fixture)
        ssh("192.168.1.92", "sudo docker kill " + fixture.name)
        fixture.check_stopped_and_retained()
        fixture.revoke()
        print("PASS container crash", flush=True)

        fixture = Fixture()
        fixtures.append(fixture)
        worker_python(
            "from pathlib import Path; import os,signal; matches=[]; "
            "exec(\"for p in Path('/proc').glob('[0-9]*/cmdline'):\\n"
            " try:\\n  args=p.read_bytes().split(bytes([0]));"
            f" matches.extend([int(p.parent.name)] if {fixture.root!r}.encode()"
            "+b'/workspace' in args and b'ocean_zfs.mount' in args else [])"
            "\\n except OSError: pass\"); "
            "assert len(matches)==1; os.kill(matches[0],signal.SIGKILL)"
        )
        fixture.check_stopped_and_retained()
        fixture.revoke()
        print("PASS FUSE process crash", flush=True)

        fixture = Fixture(ttl=10)
        fixtures.append(fixture)
        fixture.check_stopped_and_retained()
        fixture.revoke()
        print("PASS grant expiry", flush=True)

        fixture = Fixture()
        fixtures.append(fixture)
        fixture.revoke()
        fixture.check_stopped_and_retained()
        print("PASS server revoke", flush=True)

        fixture = Fixture()
        fixtures.append(fixture)
        rule = ("OUTPUT -d 192.168.1.90 -p tcp --dport 8443 -m comment "
                "--comment ocean-node-fault-test -j REJECT")
        ssh("192.168.1.92", "sudo iptables -I " + rule)
        try:
            fixture.check_stopped_and_retained()
        finally:
            ssh("192.168.1.92", "sudo iptables -D " + rule)
        fixture.revoke()
        print("PASS Storage network loss", flush=True)

        fixture = Fixture()
        fixtures.append(fixture)
        fixture.call("session.quiesce")
        # Writer остановлен, но grant недействителен: checkpoint не ACKed.
        fixture.revoke()
        assert "error" in node(fixture.request("session.checkpoint"))
        fixture.check_stopped_and_retained("SaveFailed")
        assert "error" in node(fixture.request("session.finish", {
            "generation": str(uuid.uuid4()),
        }))
        print("PASS checkpoint refusal retains native staging", flush=True)

        fixture = Fixture()
        fixtures.append(fixture)
        ssh("192.168.1.92", "sudo systemctl kill --kill-whom=main "
            "--signal=SIGKILL ocean-node-agent")
        fixture.check_stopped_and_retained()
        fixture.revoke()
        print("PASS Node SIGKILL and reconciliation without blind resume", flush=True)
    finally:
        for fixture in fixtures:
            fixture.revoke()
        print(json.dumps({"retained_fixtures": [
            {"project_id": f.project, "session_id": f.session} for f in fixtures
        ]}))


if __name__ == "__main__":
    main()
