"""Реальный отказ Storage checkpoint по ZFS quota, без mocks."""

import json
import uuid

from .faults_vm import Fixture, node, storage, worker_python


def main():
    """Сохранить локальную SQLite при ENOSPC/EDQUOT во время upload."""
    fixture = Fixture(state_quota=1024**2)
    retry_grant = None
    try:
        fixture.call("session.quiesce")
        # Native test state расширяется только после остановки всех writers.
        # Несжимаемый blob гарантированно превышает state dataset quota.
        worker_python(
            "import sqlite3,os; from pathlib import Path; "
            f"p=Path({fixture.root!r})/'native/state.db'; "
            "c=sqlite3.connect(p); c.execute('PRAGMA synchronous=FULL'); "
            "c.execute('CREATE TABLE quota_probe (value BLOB)'); "
            "c.execute('INSERT INTO quota_probe VALUES(?)',(os.urandom(2*1024**2),)); "
            "c.commit(); c.close()"
        )
        request = fixture.request("session.checkpoint")
        response = node(request)
        assert "error" in response
        assert node(request) == response
        fixture.check_stopped_and_retained("SaveFailed")
        worker_python(
            "import json; from pathlib import Path; "
            f"p=Path({fixture.root!r}); "
            "assert (p/'native/state.db').stat().st_size>2*1024**2; "
            "assert json.loads((p/'checkpoint.json').read_text())['generation']"
        )
        assert "error" in node(fixture.request("session.finish", {
            "generation": str(uuid.uuid4()),
        }))
        fixture.revoke()
        retry_grant = storage(
            "grant.create", project_id=fixture.project, directory="Backend/API",
            session_id=fixture.session, node_cn="ocean-node-test", ttl_seconds=30,
        )
        assert retry_grant["generation"] is None
        print("PASS real ZFS quota refuses checkpoint; no generation published; staging retained")
        print(json.dumps({"project_id": fixture.project,
                          "session_id": fixture.session}))
    finally:
        fixture.revoke()
        if retry_grant:
            storage("grant.revoke", grant_id=retry_grant["grant_id"])


if __name__ == "__main__":
    main()
