"""Детерминированный test-v1; не адаптер настоящих Codex/Claude/DeepSeek."""

import argparse
import errno
import json
import os
import sqlite3
import time
from pathlib import Path


def assert_hidden(path):
    """Принимать как ENOENT, так и явный Storage deny для скрытой области."""
    try:
        os.stat(path)
    except OSError as error:
        if error.errno not in (errno.ENOENT, errno.EACCES, errno.EPERM):
            raise
    else:
        raise RuntimeError("Scope isolation probe failed")


def turn(operation_id, text):
    """Записать одну JSONL запись и локальную транзакцию, закрыть writers.

    Порядок не является атомарной транзакцией между workspace/JSONL/DB.
    Сбой между ними требует RecoveryRequired; повтор вслепую запрещён.
    """
    for root in ("/agent-config", "/utilities"):
        try:
            with open(root + "/write-probe", "wb") as probe:
                probe.write(b"must not succeed")
        except OSError as error:
            if error.errno not in (errno.EROFS, errno.EACCES, errno.EPERM):
                raise
        else:
            raise RuntimeError("RO mount failed")
    assert not Path("/var/run/docker.sock").exists()
    assert_hidden("/workspace/.agents")
    assert_hidden("/workspace/Frontend/secret")
    content = (text + "\n").encode()
    with open("/workspace/turn-" + operation_id + ".txt", "xb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    record = {"id": operation_id, "text": text}
    with open("/agent-state/history.jsonl", "ab") as stream:
        stream.write(json.dumps(record, ensure_ascii=False).encode() + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    with sqlite3.connect("/agent-state/state.db") as database:
        database.execute("PRAGMA journal_mode=WAL")
        database.execute("PRAGMA synchronous=FULL")
        database.execute("INSERT INTO turns VALUES (?,?)", (operation_id,
            text))
    # context manager завершает транзакцию, но close нужен отдельно.
    database.close()
    directory = os.open("/agent-state", os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    print(json.dumps({"turn_id": operation_id, "writers_closed": True}))


def main():
    """Поддерживать idle PID 1 или выполнить только фиксированный turn."""
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("idle", "turn"))
    parser.add_argument("--id")
    args = parser.parse_args()
    if args.action == "idle":
        while True:
            time.sleep(3600)
    else:
        turn(args.id, json.loads(input())["text"])


if __name__ == "__main__":
    main()
