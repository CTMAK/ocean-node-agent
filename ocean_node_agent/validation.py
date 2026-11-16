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
    'chat.read': {'after', 'limit'},
    'chat.send': {'turn_id', 'text', 'attachments'},
    'chat.control': {'action', 'data'},
    'chat.upload': {'id', 'filename', 'media_type', 'content'},
    'workspace.write': {'path', 'content', 'expected_revision'},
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
    if operation == 'chat.send' and isinstance(data,dict) and 'model' in data:
        expected=expected|{'model'}
        require(isinstance(data['model'],str) and 0<len(data['model'])<=512
                and all(ord(c)>=32 and not 0xD800<=ord(c)<=0xDFFF for c in data['model']), 'InvalidModel',400)
    if operation == 'session.prepare' and isinstance(data, dict) and 'terminal_agent' in data:
        expected = expected | {'terminal_agent'}
        require(data['terminal_agent'] in {'codex', 'claude', 'opencode'}, 'InvalidAgent', 400)
        if 'session_mode' in data:
            expected = expected | {'session_mode'}
            require(data['session_mode'] == 'chat' and 'terminal_owner_id' in data, 'InvalidChatMode', 400)
        if 'from_epoch' in data:
            expected=expected|{'from_epoch'}
            require(data.get('session_mode')=='chat' and not data['restore'] and type(data['from_epoch']) is int
                    and 0<data['from_epoch']<request['epoch'], 'InvalidNativeResume',400)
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

    if operation == 'workspace.write':
        path = data['path']
        require(isinstance(path, str) and 0 < len(path) <= 4096
                and not any(c in path for c in '\x00\\:')
                and not any(0xD800 <= ord(c) <= 0xDFFF for c in path)
                and all(p not in {'', '.', '..', '.agents', '.zfs'}
                        and not p.startswith('.ocean-tmp-') for p in path.split('/')),
                'InvalidPath', 400)
        revision = data['expected_revision']
        require(revision is None or isinstance(revision, str)
                and re.fullmatch('[a-f0-9]{64}', revision) is not None, 'InvalidRevision', 400)
        require(isinstance(data['content'], str) and len(data['content']) <= 22369624,
                'FileTooLarge', 400)
        try:
            content = base64.b64decode(data['content'], validate=True)
        except (ValueError, binascii.Error):
            require(False, 'InvalidContent', 400)
        require(len(content) <= 16 * 1024 * 1024, 'FileTooLarge', 400)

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
    if operation == 'chat.read':
        require(type(data['after']) is int and 0 <= data['after'] < 2**63 and
                type(data['limit']) is int and 1 <= data['limit'] <= 100, 'InvalidChatCursor', 400)
    if operation == 'chat.send':
        uuid_text(data['turn_id'])
        require(isinstance(data['text'], str) and len(data['text'].encode()) <= 65536, 'InvalidChatMessage', 400)
        require(isinstance(data['attachments'], list) and len(data['attachments']) <= 8, 'InvalidAttachment', 400)
        require(data['text'].strip() or data['attachments'], 'InvalidChatMessage', 400)
        for attachment in data['attachments']:
            require(isinstance(attachment, dict) and set(attachment) == {'id','filename','media_type'}, 'InvalidAttachment', 400)
            attachment_fields(attachment)
    if operation == 'chat.upload':
        attachment_fields(data)
        require(isinstance(data['content'], str) and len(data['content']) <= 11184812, 'InvalidAttachment', 400)
        try:
            content = base64.b64decode(data['content'], validate=True)
        except (ValueError, binascii.Error):
            require(False, 'InvalidAttachment', 400)
        require(0 < len(content) <= 8*1024*1024, 'InvalidAttachment', 400)
    if operation == 'chat.control':
        require(data['action'] in {'cancel','auth_start','auth_cancel','auth_code','answer'}, 'InvalidChatControl', 400)
        require(isinstance(data['data'], dict), 'InvalidChatControl', 400)
        fields={'cancel':{'turn_id'},'auth_start':set(),'auth_cancel':set(),'auth_code':{'code'},'answer':{'request_id','answers'}}
        require(set(data['data'])==fields[data['action']], 'InvalidChatControl', 400)
        if data['action']=='cancel':
            uuid_text(data['data'].get('turn_id'))
        if data['action']=='auth_code':
            code=data['data']['code']
            require(isinstance(code,str) and 0<len(code)<=2048 and all(32<=ord(c)<=126 for c in code), 'InvalidChatControl', 400)
        import json
        require(len(json.dumps(data['data']).encode()) <= 16384, 'InvalidChatControl', 400)
        if data['action'] == 'answer':
            uuid_text(data['data'].get('request_id'))
            answers = data['data'].get('answers')
            require(isinstance(answers, dict) and len(answers) <= 20 and
                    all(isinstance(k,str) and isinstance(v,list) and len(v)<=20 and
                        all(isinstance(s,str) and len(s)<=4096 for s in v) for k,v in answers.items()), 'InvalidChatControl', 400)


def attachment_fields(value):
    uuid_text(value.get('id'))
    name = value.get('filename')
    require(isinstance(name,str) and 0 < len(name) <= 255 and
            not any(ord(c)<32 or c in '/\\' for c in name), 'InvalidAttachment', 400)
    require(value.get('media_type') in {'image/png','image/jpeg','image/webp','image/gif',
            'application/pdf','text/plain','text/markdown','application/octet-stream'}, 'InvalidAttachment', 400)
