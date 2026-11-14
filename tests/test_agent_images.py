"""Verify archive boundaries for the pinned CLI image installer without downloads."""
import importlib.util
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('image_installer',
    Path(__file__).resolve().parents[1] / 'containers/agents/install.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class AgentImageArchiveTests(unittest.TestCase):
    def archive(self, root, name, *, link=False):
        archive = root / 'package.tgz'
        with tarfile.open(archive, 'w:gz') as bundle:
            member = tarfile.TarInfo(name)
            if link:
                member.type = tarfile.SYMTYPE
                member.linkname = '/etc/passwd'
                bundle.addfile(member)
            else:
                member.size = 3
                member.mode = 0o4755
                bundle.addfile(member, io.BytesIO(b'cli'))
        return archive

    def test_regular_executable_without_setuid(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / 'output'
            destination.mkdir()
            installer.extract(self.archive(root, 'package/bin/agent'), destination)
            executable = destination / 'bin/agent'
            self.assertEqual(executable.read_bytes(), b'cli')
            self.assertEqual(executable.stat().st_mode & 0o7777, 0o755)

    def test_reject_paths_and_links(self):
        for name, link in [('package/../escape', False), ('/etc/passwd', False),
                           ('other/file', False), ('package/bin/agent', True)]:
            with self.subTest(name=name, link=link), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                destination = root / 'output'
                destination.mkdir()
                with self.assertRaises(ValueError):
                    installer.extract(self.archive(root, name, link=link), destination)
                self.assertEqual(list(destination.iterdir()), [])

    def test_unpacked_limit(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / 'output'
            destination.mkdir()
            with patch.object(installer, 'LIMIT', 2), self.assertRaises(ValueError):
                installer.extract(self.archive(root, 'package/large'), destination)
