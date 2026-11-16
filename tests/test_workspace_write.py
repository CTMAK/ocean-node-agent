import base64
import hashlib
import unittest

from ocean_node_agent.errors import AgentError
from tests import test_terminal


class WorkspaceWriteTest(unittest.TestCase):
    setUp = test_terminal.TerminalProtocolTest.setUp
    request = test_terminal.TerminalProtocolTest.request
    call = test_terminal.TerminalProtocolTest.call
    launch = test_terminal.TerminalProtocolTest.launch

    def start_writer(self):
        self.launch()
        self.content, self.writes = b'original', []
        def write(record, root, data):
            if data['expected_revision'] != hashlib.sha256(self.content).hexdigest():
                raise AgentError('RevisionConflict')
            self.content = base64.b64decode(data['content'])
            self.writes.append(data['path'])
            return {'revision': hashlib.sha256(self.content).hexdigest()}
        self.storage.write_workspace = write

    def body(self):
        return {'path': 'folder/file.txt', 'content': base64.b64encode(b'browser edit').decode(),
                'expected_revision': hashlib.sha256(self.content).hexdigest()}

    def test_cas_and_lost_ack_replay_do_not_repeat_write(self):
        self.start_writer()
        request = self.request('workspace.write', self.body())
        first = self.service.handle(request)
        self.assertIn('revision', first['result'])
        self.assertEqual(first, self.service.handle(request))
        self.assertEqual(self.writes, ['folder/file.txt'])
        self.assertEqual(self.call('workspace.write', request['data'])['error']['code'], 'RevisionConflict')
        self.assertEqual(self.registry.get(self.session)['state'], 'Running')

    def test_rejects_escaping_paths_before_storage(self):
        self.start_writer()
        for path in ('../file', '/file', 'a//b', '.agents/config', 'a/.zfs', '.ocean-tmp-x', 'a\\b', 'C:/x'):
            with self.subTest(path=path), self.assertRaises(AgentError):
                self.call('workspace.write', {**self.body(), 'path': path})
        for extra in ({'content': '!!'}, {'expected_revision': 'unsafe'}, {'token': 'not-allowed'}):
            with self.subTest(extra=extra), self.assertRaises(AgentError):
                self.call('workspace.write', {**self.body(), **extra})
        self.assertEqual(self.writes, [])

    def test_wrong_binding_and_stopped_writer_are_rejected(self):
        self.start_writer()
        request = self.request('workspace.write', self.body())
        request['epoch'] += 1
        self.assertEqual(self.service.handle(request)['error']['code'], 'EpochConflict')
        self.call('session.terminal_stop')
        self.assertEqual(self.call('workspace.write', self.body())['error']['code'], 'InvalidState')
        self.assertEqual(self.writes, [])

    def test_expiry_is_checked_before_mutation(self):
        import time
        self.start_writer()
        self.service.deadlines[self.session] = time.monotonic() - 1
        self.assertEqual(self.call('workspace.write', self.body())['error']['code'], 'GrantExpired')
        self.assertEqual(self.writes, [])


if __name__ == '__main__':
    unittest.main()
