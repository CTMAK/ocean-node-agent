"""Native config snapshots and per-user credentials; never mount the cache in a CLI."""
import hashlib
import json
import os
import stat
import tempfile
import tomllib
from pathlib import Path

from .errors import require

CONFIG_PATHS = {'codex': '.codex/config.toml', 'claude': '.claude/settings.json',
                'opencode': '.config/opencode/opencode.json'}
AUTH_PATHS = {'codex': ('.codex/auth.json',),
              'claude': ('.claude/.credentials.json', '.claude.json'),
              'opencode': ('.local/share/opencode/auth.json',)}
MAX_AUTH = 1024 * 1024


def validate(agent, content):
    require(isinstance(content, str) and '\x00' not in content, 'InvalidAgentConfig', 400)
    try:
        require(len(content.encode()) <= 65536, 'InvalidAgentConfig', 400)
        parsed = tomllib.loads(content) if agent == 'codex' else json.loads(content)
        require(isinstance(parsed, dict), 'InvalidAgentConfig', 400)
        if agent != 'codex':
            json.dumps(parsed, allow_nan=False)
    except (ValueError, UnicodeError):
        require(False, 'InvalidAgentConfig', 400)


def cache(root, record):
    return root.parents[1] / 'agent-credentials' / record['terminal_owner_id'] / record['terminal_agent']


def atomic_write(path, content, *, uid=None):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.ocean-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content)
            if uid is not None:
                os.fchown(stream.fileno(), uid, uid)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_native(home, relative):
    """Traverse each untrusted path component with openat + O_NOFOLLOW."""
    descriptors = []
    try:
        directory = os.open(home, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        descriptors.append(directory)
        parts = relative.split('/')
        for part in parts[:-1]:
            directory = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
            descriptors.append(directory)
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        descriptors.append(fd)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_AUTH:
            return None
        with os.fdopen(os.dup(fd), 'rb') as stream:
            content = stream.read(MAX_AUTH + 1)
        if len(content) > MAX_AUTH or not isinstance(json.loads(content), dict):
            return None
        return content
    except (OSError, ValueError, UnicodeError):
        return None
    finally:
        for fd in reversed(descriptors):
            os.close(fd)


def capture(root, record):
    if not record.get('terminal_owner_id'):
        return
    destination = cache(root, record)
    for relative in AUTH_PATHS[record['terminal_agent']]:
        content = read_native(root / 'native/home', relative)
        if content is None:
            continue
        path = destination / relative
        if path.exists() and hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(content).digest():
            continue
        atomic_write(path, content)


def initialize(root, record, content):
    home = root / 'native/home'
    home.mkdir(mode=0o700, parents=True)
    if record.get('terminal_owner_id'):
        source = cache(root, record)
        for relative in AUTH_PATHS[record['terminal_agent']]:
            credentials = read_native(source, relative)
            if credentials is not None:
                atomic_write(home / relative, credentials)
    if content is not None:
        validate(record['terminal_agent'], content)
        atomic_write(home / CONFIG_PATHS[record['terminal_agent']], content.encode())


def profiles(staging):
    """Only account-presence metadata for the controller; never return credentials."""
    from uuid import UUID
    found=[]
    root=Path(staging)/'agent-credentials'
    if not root.is_dir():
        return found
    for owner in list(root.iterdir())[:1000]:
        try:
            if str(UUID(owner.name))!=owner.name or owner.is_symlink():continue
        except ValueError:
            continue
        for agent,paths in AUTH_PATHS.items():
            raw=read_native(owner/agent,paths[0])
            value=json.loads(raw) if raw else {}
            present=bool(value.get('tokens') or value.get('OPENAI_API_KEY')) if agent=='codex' else bool(value)
            if present:
                found.append({'user_id':owner.name,'agent_type':agent})
    return found
