"""Install one pinned native CLI package, verifying npm SHA-512 before extraction."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request

LIMIT = 1024 * 1024 * 1024


def extract(archive, destination):
    total = 0
    with tarfile.open(archive, 'r:gz') as bundle:
        for member in bundle:
            parts = PurePosixPath(member.name).parts
            if not parts or parts[0] != 'package' or '..' in parts:
                raise ValueError('Unsafe archive path')
            if len(parts) == 1:
                if member.isdir():
                    continue
                raise ValueError('Invalid package root')
            target = destination.joinpath(*parts[1:])
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                raise ValueError('Links and special archive files are unsupported')
            total += member.size
            if total > LIMIT:
                raise ValueError('Package exceeds extraction limit')
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.extractfile(member) as source, target.open('xb') as output:
                shutil.copyfileobj(source, output)
            target.chmod(0o755 if member.mode & 0o111 else 0o644)


def install(agent):
    if platform.machine() != 'x86_64':
        raise ValueError('These package pins support linux/amd64 only')
    lock = json.loads(Path('/opt/ocean-images/versions.json').read_text())['agents'][agent]
    if not lock['tarball'].startswith('https://registry.npmjs.org/'):
        raise ValueError('Expected official npm registry URL')
    algorithm, encoded = lock['integrity'].split('-', 1)
    if algorithm != 'sha512':
        raise ValueError('Expected SHA-512 package integrity')
    with tempfile.TemporaryDirectory() as temporary:
        archive = Path(temporary) / 'package.tgz'
        digest = hashlib.sha512()
        size = 0
        with urllib.request.urlopen(lock['tarball'], timeout=180) as response, archive.open('wb') as output:
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > LIMIT:
                    raise ValueError('Download exceeds limit')
                digest.update(chunk)
                output.write(chunk)
        if not hmac.compare_digest(digest.digest(), base64.b64decode(encoded, validate=True)):
            raise ValueError('Package integrity mismatch')
        destination = Path('/opt/ocean-cli') / agent
        destination.mkdir(parents=True)
        extract(archive, destination)
    binary = destination / lock['binary']
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError('Pinned executable is missing')
    (Path('/usr/local/bin') / agent).symlink_to(binary)
    print('Installed', agent, lock['version'])


if __name__ == '__main__':
    install(sys.argv[1])
