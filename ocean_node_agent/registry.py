"""Локальная SQLite registry и durable журнал идемпотентных операций."""

import fcntl
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from .errors import require


def canonical(value):
    """Получить стабильное представление без хранения исходного token."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def atomic_json(path, value):
    """Сохранить приватный JSON через fsync и atomic rename."""
    path = Path(path)
    temporary = path.with_suffix(".new")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class Registry:
    """Не допускать второй процесс authority на том же staging root."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock_file = open(self.root / "authority.lock", "a+")
        try:
            fcntl.flock(self.lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock_file.close()
            raise
        self.db = sqlite3.connect(self.root / "registry.db",
                                 check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, record TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS operations (
                id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                session TEXT NOT NULL, state TEXT NOT NULL,
                response TEXT);
        """)

    def all(self):
        """Читать собственные durable записи; не сканировать чужие пути."""
        return [json.loads(row[0]) for row in
                self.db.execute("SELECT record FROM sessions")]

    def get(self, session):
        """Загрузить метаданные сессии без grant token."""
        row = self.db.execute("SELECT record FROM sessions WHERE id=?",
                             (session,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, record):
        """Фиксировать состояние до запуска внешних побочных эффектов."""
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO sessions VALUES(?,?)",
                            (record["session_id"], canonical(record)))

    def begin(self, request):
        """Обнаружить конфликт payload и вернуть прежний durable ответ."""
        fingerprint = hashlib.sha256(canonical({k: v for k, v in request.items() if k != "trace_id"}).encode()).hexdigest()
        row = self.db.execute(
            "SELECT fingerprint,state,response FROM operations WHERE id=?",
            (request["operation_id"],),
        ).fetchone()
        if row:
            require(row[0] == fingerprint, "OperationConflict")
            require(row[1] == "Done", "OutcomeUnknown")
            return json.loads(row[2])
        with self.db:
            self.db.execute(
                "INSERT INTO operations VALUES(?,?,?,'Pending',NULL)",
                (request["operation_id"], fingerprint, request["session_id"]),
            )
        return None

    def done(self, operation_id, response):
        """Закрыть retry journal только после durable session record."""
        with self.db:
            self.db.execute(
                "UPDATE operations SET state='Done',response=? WHERE id=?",
                (canonical(response), operation_id),
            )

    def close(self):
        """Освободить локальную authority после остановки службы."""
        self.db.close()
        self.lock_file.close()
