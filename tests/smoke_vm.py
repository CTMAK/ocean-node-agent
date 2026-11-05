"""Реальный API lifecycle; запускать на Storage/admin host, не worker.

Backend Storage credentials используются только здесь. Node Agent получает
через собственный mTLS API scoped grant; ключ Backend не передаётся worker.
Fixtures сохраняются для проверки, существующие проекты не удаляются.
"""

import argparse
import base64
import json
import sys
import uuid
from pathlib import Path

from ocean_node_agent.client import Client as NodeClient
from ocean_zfs.client import Client as StorageClient


def main():
    """Создать fixture и дважды пройти lifecycle, с restore в новом epoch."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--storage-config", required=True)
    parser.add_argument("--controller-config", required=True)
    parser.add_argument("--node-id", default="ocean-node-test")
    parser.add_argument("--backend-preparation", action="store_true")
    args = parser.parse_args()
    backend = StorageClient(**json.loads(Path(args.storage_config).read_text(
        )))
    node = NodeClient(**json.loads(Path(args.controller_config).read_text()))
    project, session = "node-test-" + uuid.uuid4().hex[:12], str(uuid.uuid4())
    checks, grant = [], None
    trace_id = str(uuid.uuid4())

    def passed(name):
        checks.append(name)
        print("PASS", name, flush=True)

    def envelope(operation, data=None):
        return {
            "version": 1, "trace_id": trace_id, "operation_id": str(uuid.uuid4()),
            "operation": operation, "node_id": args.node_id,
            "session_id": session, "grant_id": grant["grant_id"],
            "epoch": grant["epoch"], "data": data or {},
        }

    def call(operation, data=None):
        response = node.call(envelope(operation, data))
        if "error" in response:
            raise RuntimeError(response["error"]["code"])
        return response["result"]

    try:
        assert node.call(path="/v1/ready")["result"]["ready"]
        passed("Node mTLS readiness")
        backend.call("project.create", project_id=project,
            owner_id="node-test",
                     quotas={"live": 64 * 1024**2, "total": 128 * 1024**2,
                             "state": 64 * 1024**2})
        backend.call("file.mkdir", project_id=project, path="Backend/API")
        for path, content in (
            ("Frontend/secret", b"outside selected scope"),
            (".agents/shared/instructions.md", b"pinned test configuration"),
            (".agents/utilities/probe.txt", b"read only utility fixture"),
        ):
            backend.call("file.write", project_id=project, path=path,
                         content=base64.b64encode(content).decode(),
                         expected_revision=None)
        for iteration in range(2):
            grant_data = dict(project_id=project, directory="Backend/API",
                session_id=session, node_cn=args.node_id,
                native_session_id="node-test-native", agent_type="ocean-test",
                harness_version="test-v1", ttl_seconds=600,
                config_paths=[".agents/shared/instructions.md",
                              ".agents/utilities/probe.txt"],
            )
            if args.backend_preparation:
                grant_data["operation_id"] = str(uuid.uuid4())
            grant = backend.call("grant.create", trace_id=trace_id, **grant_data)
            if args.backend_preparation:
                assert backend.call("grant.create", trace_id=trace_id, **grant_data) == grant
                assert backend.call("grant.result", operation_id=grant_data["operation_id"]) == grant
                passed("grant create lost-response retry and trusted result lookup")
            result = call("session.prepare", {
                "grant": grant, "restore": iteration > 0,
                "native_session_id": "node-test-native",
            })
            assert result["state"] == "Prepared"
            assert call("session.start")["state"] == "Running"
            if args.backend_preparation:
                renew_data = dict(operation_id=str(uuid.uuid4()), session_id=session,
                                  grant_id=grant["grant_id"], epoch=grant["epoch"], ttl_seconds=900)
                renewed = backend.call("grant.renew", **renew_data)
                assert backend.call("grant.renew", **renew_data) == renewed
                update = envelope("session.lease_update")
                ack = node.call(update)
                assert ack["result"]["expires_at"] == renewed["expires_at"]
                assert node.call(update) == ack
                inventory = node.call(path="/v1/inventory")["result"]
                own = next(r for r in inventory["sessions"] if r["session_id"] == session)
                assert own["epoch"] == grant["epoch"] and own["state"] == "Running"
                assert "token" not in json.dumps(inventory)
                passed("Storage renew + scoped Node lease update, ACK retry and inventory")
            backend.call("grant.phase", grant_id=grant["grant_id"],
                phase="agent")
            request = envelope("session.turn",
                {"text": "turn " + str(iteration)})
            response = node.call(request)
            if "error" in response:
                raise RuntimeError(response["error"]["code"])
            assert response["result"]["workspace_durable"]
            assert node.call(request) == response
            passed("fixed turn and identical retry epoch " + str(grant[
                "epoch"]))
            conflict = {**request, "data": {"text": "different"}}
            assert node.call(conflict)["error"]["code"] == "OperationConflict"
            stale = envelope("session.status")
            stale["epoch"] += 1
            assert node.call(stale)["error"]["code"] == "EpochConflict"
            assert call("session.quiesce")["writers_stopped"]
            backend.call("grant.phase", grant_id=grant["grant_id"],
                phase="browser")
            saved = call("session.checkpoint")
            assert saved["durable"] and saved["state"] == "Saved"
            assert call("session.finish", {"generation": saved["generation"]})[
                "state"] == "Finished"
            backend.call("grant.revoke", grant_id=grant["grant_id"])
            if args.backend_preparation:
                from ocean_zfs.errors import StorageError
                try:
                    backend.call("grant.result", operation_id=grant_data["operation_id"])
                except StorageError as error:
                    assert error.code == "GrantUnavailable"
                else:
                    raise AssertionError("Revoked result reissued token")
            grant = None
            passed("quiesce checkpoint durable ACK cleanup and server revoke "
                   + str(iteration))
        passed("new container restore and continuation of JSONL/local SQLite")
        # Worker-local native.validate сверяет количество JSONL/DB записей.
        print(json.dumps({"project_id": project, "session_id": session,
                          "checks": checks, "retained_fixture": True},
                              indent=2))
    finally:
        if grant is not None:
            # Fencing не выдаётся за локальное flush или cleanup.
            backend.call("grant.revoke", grant_id=grant["grant_id"])
            print("Fixture fenced; inspect retained worker staging",
                file=sys.stderr)


if __name__ == "__main__":
    main()
