"""Проекция UID/GID для rootless trial поверх существующего FUSE-клиента.

Меняются только st_uid/st_gid. RPC, buffers, paths и writer phases остаются
в ocean_zfs.mount. Процесс по-прежнему root, credentials не получает runtime UID.
"""

import argparse
import sys


def mapped_workspace(base, uid, gid):
    """Создать узкий адаптер владельца без смены прав/владельцев на Storage."""
    class MappedWorkspace(base):
        """Показывать файлы владельцу rootless runtime в namespace worker."""

        def getattr(self, path, fh=None):
            value = dict(super().getattr(path, fh))
            value.update(st_uid=uid, st_gid=gid)
            return value

    return MappedWorkspace


def main():
    """Передать оставшиеся аргументы неизменённому CLI Storage mount."""
    from ocean_zfs import mount
    parser = argparse.ArgumentParser()
    parser.add_argument("--uid", type=int, required=True)
    parser.add_argument("--gid", type=int, required=True)
    args, remaining = parser.parse_known_args()
    if args.uid <= 0 or args.gid <= 0:
        parser.error("Expected non-root worker UID/GID")
    mount.Workspace = mapped_workspace(mount.Workspace, args.uid, args.gid)
    sys.argv = [sys.argv[0], *remaining]
    mount.main()


if __name__ == "__main__":
    main()
