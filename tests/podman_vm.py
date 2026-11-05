"""Настоящий rootless Podman trial: UID, secrets, cgroups и lifecycle.

Запускается с доверенной машины через SSH. Нет fake Storage/Podman;
административные credentials остаются на Storage VM. Docker не перезапускается.
"""

import json
import shlex
import time

from .faults_vm import BRIDGE, Fixture, ssh, worker_python

STATE_ROOT = "/var/lib/ocean-node-agent-podman-trial"


def node(request=None, path="/v1/rpc"):
    """Отправить команду именно trial API, используя отдельный client config."""
    return json.loads(ssh("192.168.1.90", BRIDGE, {
        "target": "node-trial", "request": request, "path": path,
    }))


def podman(*args):
    """Не выполнять Podman rootful даже в диагностических командах."""
    uid = int(ssh("192.168.1.92", "id -u ocean-runtime").strip())
    command = ["sudo", "runuser", "-u", "ocean-runtime", "--", "env",
               "HOME=/var/lib/ocean-runtime", f"XDG_RUNTIME_DIR=/run/user/{uid}",
               f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
               "podman", *args]
    return ssh("192.168.1.92", "cd / && " + shlex.join(command))


def fixture(ttl=300):
    """Подготовить независимую сессию, не трогая existing Docker sessions."""
    return Fixture(ttl=ttl, node_client=node, state_root=STATE_ROOT)


def inspect(f):
    """Читать реальное состояние rootless контейнера."""
    return json.loads(podman("inspect", f.name))[0]


def wait_recovery(f):
    """Не считать перезапуск завершённым до API ACK и физического stop."""
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        try:
            status = f.call("session.status")
            if status["state"] == "RecoveryRequired":
                break
        except (RuntimeError, KeyError):
            pass
        time.sleep(0.5)
    else:
        raise AssertionError("Recovery timeout")
    state = inspect(f)["State"]
    assert status["writers_stopped"] and not state["Running"]
    assert state["Pid"] == 0
    worker_python(
        "import sqlite3; from pathlib import Path; "
        f"p=Path({f.root!r})/'native'; "
        "assert (p/'history.jsonl').stat().st_size>0; "
        "c=sqlite3.connect(p/'state.db'); "
        "assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'; "
        "assert c.execute('SELECT count(*) FROM turns').fetchone()[0]==1; "
        "c.close()"
    )
    assert "error" in node(f.request("session.turn", {"text": "blocked"}))
    f.revoke()
    # Последний turn уже прошёл fsync/read-back до инъекции. Удаляется только
    # mount; native/registry/container сохранены как recovery evidence.
    worker_python(
        "from pathlib import Path; import subprocess; "
        f"p={f.root!r}+'/workspace'; "
        "mounted=any(line.split()[4]==p for line in "
        "Path('/proc/self/mountinfo').read_text().splitlines()); "
        "subprocess.run(['fusermount3','-u',p],check=True) "
        "if mounted else None"
    )


def main():
    """Проверить новый runtime на настоящем стенде и сохранить fixture IDs."""
    retained = []
    active = None
    try:
        active = fixture()
        retained.append(active)
        info = inspect(active)
        pid = info["State"]["Pid"]
        worker_python(
            "import os,pwd; from pathlib import Path; "
            "uid=pwd.getpwnam('ocean-runtime').pw_uid; "
            f"assert os.stat('/proc/{pid}').st_uid==uid and uid!=0; "
            f"mapping=Path('/proc/{pid}/uid_map').read_text(); "
            "rows=[list(map(int,line.split())) for line in mapping.splitlines()]; "
            "assert any(c==0 and h==uid for c,h,n in rows); "
            "assert all(h!=0 for c,h,n in rows); "
            "print('host uid',uid,'mapping',rows)"
        )
        command = (
            "import os; from pathlib import Path; assert os.getuid()==0; "
            "s=Path('/proc/self/status').read_text(); "
            "assert 'CapEff:\\t0000000000000000' in s; "
            "assert 'NoNewPrivs:\\t1' in s and 'Seccomp:\\t2' in s; "
            "assert not Path('/var/run/docker.sock').exists(); "
            "assert not Path('/run/dbus/system_bus_socket').exists(); "
            "print('container uid',os.getuid())"
        )
        print(podman("exec", active.name, "python3", "-c", command).strip())
        print("PASS actual container root maps to non-root host UID", flush=True)

        worker_python(
            "import subprocess; from pathlib import Path; "
            f"root=Path({active.root!r}); "
            "paths=[root/'mount.json',root/'turn-intent.json',"
            "Path('/var/lib/ocean-node-agent-podman-trial/registry.db'),"
            "Path('/etc/ocean-zfs/clients/node.key'),"
            "Path('/etc/ocean-node-agent/pki/server.key'),"
            "Path('/etc/ocean-node-agent-podman-trial/agent.json')]; "
            "exec(\"for p in paths:\\n r=subprocess.run(['runuser','-u',"
            "'ocean-runtime','--','test','-r',str(p)]);\\n assert r.returncode!=0\"); "
            "import pwd; assert (root/'native/state.db').stat().st_uid=="
            "pwd.getpwnam('ocean-runtime').pw_uid"
        )
        print("PASS runtime UID cannot read grant, registry or private keys", flush=True)

        worker_python(
            "from pathlib import Path; "
            f"group=Path('/proc/{pid}/cgroup').read_text().split('0::')[1].strip(); "
            "p=Path('/sys/fs/cgroup')/group.lstrip('/'); "
            "assert (p/'memory.max').read_text().strip()=='268435456'; "
            "assert (p/'pids.max').read_text().strip()=='64'; "
            "q,period=map(int,(p/'cpu.max').read_text().split()); "
            "assert q==period; print('cgroup',group)"
        )
        print("PASS real rootless CPU/RAM/PID cgroup limits", flush=True)
        active.call("session.quiesce")
        saved = active.call("session.checkpoint")
        assert saved["durable"]
        active.call("session.finish", {"generation": saved["generation"]})
        active.revoke()
        print("PASS rootless quiesce checkpoint durable ACK cleanup", flush=True)

        active = fixture()
        retained.append(active)
        ssh("192.168.1.92", "sudo systemctl kill --kill-whom=main "
            "--signal=SIGKILL ocean-node-agent-podman-trial")
        wait_recovery(active)
        print("PASS trial SIGKILL reconciliation stops rootless writers", flush=True)

        active = fixture()
        retained.append(active)
        worker_python(
            "from pathlib import Path; import os,signal; matches=[]; "
            "exec(\"for p in Path('/proc').glob('[0-9]*/cmdline'):\\n"
            " try:\\n  args=p.read_bytes().split(bytes([0]));"
            f" matches.extend([int(p.parent.name)] if {active.root!r}.encode()"
            "+b'/workspace' in args and b'ocean_node_agent.fuse_identity' in args"
            " else [])\\n except OSError: pass\"); "
            "assert len(matches)==1; os.kill(matches[0],signal.SIGKILL)"
        )
        wait_recovery(active)
        print("PASS rootless FUSE crash preserves native and stops container", flush=True)

        active = fixture(ttl=12)
        retained.append(active)
        wait_recovery(active)
        print("PASS rootless expiry stops writers and preserves staging", flush=True)
    finally:
        for item in retained:
            item.revoke()
        print(json.dumps({"fixtures": [
            {"project_id": f.project, "session_id": f.session} for f in retained
        ]}))


if __name__ == "__main__":
    main()
