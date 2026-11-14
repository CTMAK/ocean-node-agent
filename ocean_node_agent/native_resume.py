"""Move stopped same-node state without following agent-controlled filesystem entries."""
import os
import stat
from .errors import require


def move_state(old, new):
    require(stat.S_ISDIR((old/'native').lstat().st_mode), 'NativeResumeUnavailable')
    require((old/'chat-spool/events.db').is_file(), 'NativeResumeUnavailable')
    require(not (new/'native').exists() and not (new/'chat-spool').exists(), 'NativeResumeUnavailable')
    os.rename(old/'native',new/'native')
    if (old/'attachments').exists():
        (new/'attachments').rmdir()
        os.rename(old/'attachments',new/'attachments')
    os.rename(old/'chat-spool',new/'chat-spool')
    for directory in (old,new):
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
