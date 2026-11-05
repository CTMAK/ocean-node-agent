"""Сохранять нативные JSONL/SQLite test-v1 без сетевой live SQLite."""

import base64
import hashlib
import json
import os
import sqlite3
from contextlib import closing

from .errors import require
from .registry import atomic_json

AGENT = "ocean-test"
VERSION = "test-v1"
FILES = {"adapter.json", "history.jsonl", "state.db"}
MAX_BYTES = 16 * 1024 * 1024


def initialize(root, native_id):
    """Создать локальную историю и SQLite с одним writer test harness."""
    root.mkdir(mode=0o700)
    atomic_json(root / "adapter.json", {
        "agent_type": AGENT, "harness_version": VERSION,
        "native_session_id": native_id,
    })
    (root / "history.jsonl").write_bytes(b"")
    with closing(sqlite3.connect(root / "state.db")) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(
            "CREATE TABLE turns (id TEXT PRIMARY KEY, body TEXT NOT NULL)")
        db.commit()


def validate(root, native_id):
    """Проверить compatibility, целые JSONL записи и integrity SQLite."""
    metadata = json.loads((root / "adapter.json").read_text())
    require(metadata == {"agent_type": AGENT, "harness_version": VERSION,
                         "native_session_id": native_id},
            "IncompatibleNativeState")
    history = (root / "history.jsonl").read_bytes()
    require(not history or history.endswith(b"\n"), "IncompleteJSONL")
    entries = [json.loads(line) for line in history.splitlines()]
    with closing(sqlite3.connect(
            f"file:{root / 'state.db'}?mode=ro", uri=True)) as db:
        require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                "CorruptSQLite")
        rows = dict(db.execute("SELECT id,body FROM turns"))
    require(len(entries) == len(rows)
            and len({x["id"] for x in entries}) == len(entries)
            and all(rows.get(x["id"]) == x["text"] for x in entries),
            "NativeStateMismatch")


def snapshot(root, destination, native_id):
    """После stop всех writers сделать SQLite Backup API и fsync JSONL.

    WAL/shm не копируются. Backup API формирует самостоятельную БД;
    закрытие соединений и fsync предшествуют отправке checkpoint.
    """
    validate(root, native_id)
    destination.mkdir(mode=0o700, exist_ok=True)
    for name in ("adapter.json", "history.jsonl"):
        (destination / name).write_bytes((root / name).read_bytes())
    with closing(sqlite3.connect(root / "state.db")) as source:
        with closing(sqlite3.connect(destination / "state.db")) as target:
            source.backup(target)
    validate(destination, native_id)
    files = {}
    for name in sorted(FILES):
        path = destination / name
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
        files[name] = base64.b64encode(path.read_bytes()).decode()
    require(sum(len(base64.b64decode(x)) for x in files.values()) <= MAX_BYTES,
            "CheckpointTooLarge")
    return files


def restore(root, payload, session, native_id, epoch):
    """Проверить manifest и hashes до установки новой локальной копии."""
    manifest = payload.get("manifest", {})
    require(payload.get("generation") is not None
            and manifest.get("session_id") == session
            and manifest.get("generation") == payload["generation"]
            and manifest.get("agent_type") == AGENT
            and manifest.get("harness_version") == VERSION
            and manifest.get("native_session_id") == native_id
            and manifest.get("consistency") == "quiesced"
            and type(manifest.get("epoch")) is int
            and 0 < manifest["epoch"] < epoch,
            "IncompatibleManifest")
    require(set(payload["files"]) == FILES
            and set(manifest["files"]) == FILES, "InvalidNativeFiles")
    decoded = {name: base64.b64decode(value, validate=True)
               for name, value in payload["files"].items()}
    require(sum(map(len, decoded.values())) <= MAX_BYTES, "CheckpointTooLarge")
    require(all(hashlib.sha256(value).hexdigest() == manifest["files"][name]
                for name, value in decoded.items()), "CheckpointHashMismatch")
    root.mkdir(mode=0o700)
    for name, value in decoded.items():
        with (root / name).open("xb") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
    validate(root, native_id)
