"""Реальные Docker policy/mount/foreign-resource проверки на fixture."""

import json
import time
import uuid

from .faults_vm import Fixture, node, ssh, worker_python


def main():
    """Проверить фактический sandbox и сохранность чужого container label."""
    fixture = Fixture()
    sentinel = "ocean-test-sentinel-" + uuid.uuid4().hex[:12]
    image = ("python@sha256:"
             "b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30")
    try:
        info = json.loads(ssh("192.168.1.92",
                              "sudo docker inspect " + fixture.name))[0]
        host = info["HostConfig"]
        assert not host["Privileged"] and host["NetworkMode"] == "none"
        assert not host["PidMode"] and host["ReadonlyRootfs"]
        assert host["CapDrop"] == ["ALL"] and not host["CapAdd"]
        assert "no-new-privileges:true" in host["SecurityOpt"]
        assert host["NanoCpus"] == 1_000_000_000
        assert host["Memory"] == host["MemorySwap"] == 256 * 1024**2
        assert host["PidsLimit"] == 64
        assert "size=67108864" in host["Tmpfs"]["/tmp"]
        mounts = {m["Destination"]: m for m in info["Mounts"]}
        assert set(mounts) == {"/workspace", "/agent-config", "/utilities",
                               "/agent-state", "/opt/ocean-test.py"}
        for destination in ("/agent-config", "/utilities", "/opt/ocean-test.py"):
            assert not mounts[destination]["RW"]
        assert mounts["/workspace"]["RW"] and mounts["/agent-state"]["RW"]
        assert all(m["Propagation"] == "rprivate" for m in mounts.values())
        worker_python(
            "from pathlib import Path; import subprocess,os; "
            "pid=subprocess.check_output(['systemctl','show','-p','MainPID',"
            "'--value','ocean-node-agent'],text=True).strip(); "
            "assert os.readlink('/proc/'+pid+'/ns/mnt')=="
            "os.readlink('/proc/1/ns/mnt')"
        )
        print("PASS actual Docker limits, RO binds, private propagation and host namespace",
              flush=True)
        fixture.call("session.quiesce")
        stopped = json.loads(ssh("192.168.1.92",
                                 "sudo docker inspect " + fixture.name))[0]
        assert stopped["State"]["Pid"] == 0 and not stopped["State"]["Running"]
        saved = fixture.call("session.checkpoint")
        assert saved["durable"]
        fixture.call("session.finish", {"generation": saved["generation"]})
        worker_python(f"from pathlib import Path; assert not Path({fixture.root!r}).exists()")
        assert not ssh("192.168.1.92", "sudo docker ps -aq --filter name="
                       + fixture.name).strip()
        print("PASS stopped writers PID=0 and durable cleanup removes own resources",
              flush=True)
        fixture.revoke()

        ssh("192.168.1.92", "sudo docker run -d --name " + sentinel
            + " --network none --cap-drop ALL --read-only --pids-limit 16 "
            + "--memory 64m --restart no " + image + " sleep 180")
        ssh("192.168.1.92", "sudo systemctl restart ocean-node-agent")
        info = json.loads(ssh("192.168.1.92", "sudo docker inspect " + sentinel))[0]
        assert info["State"]["Running"]
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if node(path="/v1/ready")["result"]["ready"]:
                    break
            except RuntimeError:
                pass
            time.sleep(0.5)
        else:
            raise RuntimeError("Readiness timeout after restart")
        print("PASS reconciliation leaves unrelated container running", flush=True)
    finally:
        fixture.revoke()
        # Это собственный test sentinel без Ocean owner label, не чужой ресурс.
        ssh("192.168.1.92", "sudo docker rm -f " + sentinel + " >/dev/null 2>&1 || true")
    print(json.dumps({"project_id": fixture.project, "session_id": fixture.session}))


if __name__ == "__main__":
    main()
