"""Проверять API envelope; host paths и Docker options клиент не задаёт."""

import math
import base64
import binascii
import re
import uuid
from pathlib import PurePosixPath

from .errors import require


FIELDS = {
    "session.prepare": {"grant", "restore", "native_session_id"},
    "session.start": set(),
    "session.turn": {"text"},
    "session.quiesce": set(),
    "session.checkpoint": set(),
    "session.finish": {"generation"},
    "session.status": set(),
    "session.lease_update": set(),
    "session.terminal_stop": set(),
    "terminal.read": {"offset"},
    "terminal.input": {"content"},
    "terminal.resize": {"cols", "rows"},
}


def uuid_text(value):
    """Принимать только канонический UUID без альтернативных путей."""
    require(isinstance(value, str), "InvalidUUID", 400)
    try:
        require(str(uuid.UUID(value)) == value, "InvalidUUID", 400)
    except ValueError:
        require(False, "InvalidUUID", 400)
    return value


def relative(value):
    """Запретить aliases, traversal и специальные имена до записи."""
    require(isinstance(value, str) and 0 < len(value) <= 1024,
            "InvalidPath", 400)
    path = PurePosixPath(value)
    require(not path.is_absolute() and str(path) == value
            and all(x not in {".", "..", ".zfs"} for x in path.parts)
            and "\\" not in value and "\x00" not in value,
            "InvalidPath", 400)
    return path


def envelope(request, node_id):
    """Связать каждую команду с узлом, сессией, grant и epoch."""
    require(isinstance(request, dict), "InvalidRequest", 400)
    require(set(request) - {"trace_id"} == {
        "version", "operation_id", "operation", "node_id", "session_id",
        "grant_id", "epoch", "data",
    }, "InvalidEnvelope", 400)
    require(type(request["version"]) is int and request["version"] == 1,
            "UnsupportedVersion", 400)
    require(request["node_id"] == node_id, "WrongNode", 403)
    if "trace_id" in request:
        uuid_text(request["trace_id"])
    uuid_text(request["operation_id"])
    uuid_text(request["session_id"])
    require(isinstance(request["epoch"], int)
            and not isinstance(request["epoch"], bool)
            and request["epoch"] > 0, "InvalidEpoch", 400)
    require(isinstance(request["grant_id"], str)
            and re.fullmatch(r"[0-9a-f]{32}", request["grant_id"]),
            "InvalidGrant", 400)
    operation = request["operation"]
    require(operation in FIELDS, "UnknownOperation", 404)
    data = request["data"]
    expected = FIELDS[operation]
    if operation == 'session.prepare' and isinstance(data, dict) and 'terminal_agent' in data:
        expected = expected | {'terminal_agent'}
        require(data['terminal_agent'] in {'codex', 'claude', 'opencode'}, 'InvalidAgent', 400)
        if 'terminal_owner_id' in data or 'agent_config' in data:
            expected = expected | {'terminal_owner_id', 'agent_config'}
            uuid_text(data.get('terminal_owner_id'))
            content = data.get('agent_config')
            if content is not None:
                from .agent_settings import validate
                validate(data['terminal_agent'], content)
    require(isinstance(data, dict) and set(data) == expected,
            "InvalidFields", 400)
    if operation == "session.prepare":
        grant = data["grant"]
        require(isinstance(grant, dict) and set(grant) == {
            "grant_id", "token", "epoch", "expires_at", "generation",
        }, "InvalidGrant", 400)
        require(grant["grant_id"] == request["grant_id"]
                and grant["epoch"] == request["epoch"],
                "GrantBindingMismatch", 400)
        require(isinstance(grant["token"], str)
                and 20 <= len(grant["token"]) <= 512,
                "InvalidGrant", 400)
        require(isinstance(grant["expires_at"], (float, int))
                and math.isfinite(grant["expires_at"]),
                "InvalidExpiry", 400)
        require(type(data["restore"]) is bool, "InvalidRestore", 400)
        require(isinstance(data["native_session_id"], str)
                and 0 < len(data["native_session_id"]) <= 512,
                "InvalidNativeID", 400)
        if grant["generation"] is not None:
            uuid_text(grant["generation"])
    if operation == "session.turn":
        require(isinstance(data["text"], str)
                and 0 < len(data["text"].encode()) <= 4096,
                "InvalidTurn", 400)
    if operation == "session.finish":
        uuid_text(data["generation"])

    if operation == 'terminal.read':
        require(type(data['offset']) is int and 0 <= data['offset'] <= 2**63-1, 'InvalidTerminalOffset', 400)
    if operation == 'terminal.input':
        require(isinstance(data['content'], str) and len(data['content']) <= 10924, 'InvalidTerminalInput', 400)
        try:
            decoded = base64.b64decode(data['content'], validate=True)
        except (ValueError, binascii.Error):
            require(False, 'InvalidTerminalInput', 400)
        require(0 < len(decoded) <= 8192, 'InvalidTerminalInput', 400)
    if operation == 'terminal.resize':
        require(all(type(data[k]) is int and 2 <= data[k] <= 500 for k in ('cols', 'rows')),
                'InvalidTerminalSize', 400)
