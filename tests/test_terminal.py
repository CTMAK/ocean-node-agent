"""Real host PTY tests; Docker/FUSE behavior is checked separately on the VM."""
import base64
import sys
import time
import unittest

from ocean_node_agent.terminal import Terminal


class TerminalTest(unittest.TestCase):
    def test_process_and_output_survive_reads_and_idle(self):
        terminal = Terminal([sys.executable, '-u', '-c',
                             'import os,time; print("READY",flush=True); s=input(); print("REPLY:"+s,flush=True); time.sleep(20)'])
        try:
            end = time.monotonic() + 5
            while time.monotonic() < end and b'READY' not in base64.b64decode(terminal.read(0)['output']):
                time.sleep(0.01)
            first = terminal.read(0)
            self.assertIn(b'READY', base64.b64decode(first['output']))
            process = terminal.process.pid
            # No browser object owns this PTY; releasing a read leaves the same process running.
            time.sleep(0.05)
            terminal.resize(90, 28)
            terminal.write(b'after-detach\n')
            end = time.monotonic() + 5
            while time.monotonic() < end and b'REPLY:after-detach' not in base64.b64decode(terminal.read(0)['output']):
                time.sleep(0.01)
            self.assertEqual(terminal.process.pid, process)
            result = terminal.read(0)
            self.assertIn(b'REPLY:after-detach', base64.b64decode(result['output']))
            self.assertTrue(result['alive'])
            self.assertGreater(result['next_offset'], first['next_offset'])
        finally:
            terminal.close()
        self.assertIsNotNone(terminal.process.poll())

    def test_output_ring_reports_truncation(self):
        from unittest.mock import patch
        with patch('ocean_node_agent.terminal.LIMIT', 32):
            terminal = Terminal([sys.executable, '-c', 'print("x"*200)'])
            try:
                terminal.reader.join(timeout=5)
                result = terminal.read(0)
                self.assertTrue(result['truncated'])
                self.assertLessEqual(len(base64.b64decode(result['output'])), 32)
                self.assertFalse(result['alive'])
            finally:
                terminal.close()


class TerminalProtocolTest(unittest.TestCase):
    from tests.test_lifecycle import LifecycleTest as Base
    setUp = Base.setUp
    request = Base.request
    call = Base.call

    def launch(self):
        from tests.test_lifecycle import uid
        import time
        self.runtime.terminal_images = {'codex': {'image': 'sha256:'+'a'*64, 'version': '0.169.0'}}
        self.writes = []
        self.runtime.terminal_write = lambda record, data: self.writes.append(data)
        self.runtime.terminal_resize = lambda record, cols, rows: None
        self.runtime.terminal_read = lambda record, offset: {'output': '', 'start_offset': offset,
            'next_offset': offset, 'truncated': False, 'alive': True}
        result = self.call('session.prepare', {'grant': {'grant_id': self.grant_id, 'epoch': self.epoch,
            'token': 'secret-token-for-unit-test-only', 'expires_at': time.time()+300, 'generation': None},
            'restore': False, 'native_session_id': 'terminal-native', 'terminal_agent': 'codex'})
        self.assertIn('result', result)
        self.assertIn('result', self.call('session.start'))

    def test_terminal_input_is_deduplicated_and_stop_preserves_state(self):
        self.launch()
        request = self.request('terminal.input', {'content': base64.b64encode(b'help\n').decode()})
        first = self.service.handle(request)
        self.assertEqual(first, self.service.handle(request))
        self.assertEqual(self.writes, [b'help\n'])
        for _ in range(3):
            self.assertIn('result', self.call('terminal.read', {'offset': 0}))
        self.assertTrue(self.runtime.running(self.registry.get(self.session)))
        self.assertEqual(self.call('session.quiesce')['error']['code'], 'TerminalStopRequired')
        stopped = self.call('session.terminal_stop')['result']
        self.assertEqual(stopped['state'], 'Stopped')
        self.assertTrue(stopped['writers_stopped'])
        self.assertTrue(self.service.root(self.registry.get(self.session)).exists())
        self.service.reconcile()
        self.assertEqual(self.registry.get(self.session)['state'], 'Stopped')

    def test_terminal_read_rejects_wrong_binding_and_expired_lease(self):
        from ocean_node_agent.errors import AgentError
        self.launch()
        request = self.request('terminal.read', {'offset': 0})
        request['epoch'] = 2
        with self.assertRaises(AgentError):
            self.service.handle(request)
        self.service.deadlines[self.session] = time.monotonic()-1
        with self.assertRaises(AgentError):
            self.call('terminal.read', {'offset': 0})

    def test_terminal_input_validation(self):
        from ocean_node_agent.errors import AgentError
        self.launch()
        for operation, data in [('terminal.input', {'content': '!'}),
                                ('terminal.read', {'offset': -1}),
                                ('terminal.resize', {'cols': 0, 'rows': 24})]:
            with self.subTest(operation=operation), self.assertRaises(AgentError):
                self.call(operation, data)
        self.assertEqual(self.writes, [])

    def test_stopped_terminal_releases_node_capacity(self):
        from tests.test_lifecycle import uid
        self.launch()
        self.assertIn('result', self.call('session.terminal_stop'))
        self.session = uid()
        self.launch()
        self.assertEqual(self.registry.get(self.session)['state'], 'Running')

    def test_refused_prepare_can_confirm_no_runtime_but_not_unknown_staging(self):
        from tests.test_lifecycle import uid
        self.assertTrue(self.call('session.terminal_stop')['result']['no_runtime_created'])
        self.session = uid()
        (self.registry.root / self.session).mkdir()
        self.assertEqual(self.call('session.terminal_stop')['error']['code'], 'LocalRecoveryRequired')

    def test_terminal_exit_uses_one_runtime_observation_per_tick(self):
        from unittest.mock import Mock
        self.launch()
        self.runtime.running = Mock(side_effect=[True, False])
        self.service.tick()
        self.assertEqual(self.registry.get(self.session)['state'], 'Running')
        self.assertEqual(self.runtime.running.call_count, 1)
        self.service.tick()
        self.assertEqual(self.registry.get(self.session)['state'], 'Exited')


class RuntimeRemovalConcurrencyTest(unittest.TestCase):
    def test_watchdog_inventory_cannot_race_container_removal(self):
        import json
        import threading
        from unittest.mock import Mock
        from ocean_node_agent.runtime import Runtime
        from ocean_node_agent.errors import AgentError
        runtime = Runtime({'node_id': 'ocean-node-test', 'image': 'python@sha256:'+'a'*64})
        record = {'session_id': '11111111-1111-4111-8111-111111111111', 'grant_id': 'a'*32, 'epoch': 1}
        other = {**record, 'session_id': '22222222-2222-4222-8222-222222222222'}
        removing, scanned, removed = threading.Event(), threading.Event(), threading.Event()
        exists = [True]
        failures = []
        item = {'Name': '/'+runtime.name(record), 'Config': {'Labels': runtime.labels(record)},
                'State': {'Running': False, 'Restarting': False}}

        def run(argv, **kwargs):
            if argv[1] == 'ps':
                snapshot = exists[0]
                if threading.current_thread().name == 'watchdog-test' and removing.is_set() and not removed.is_set():
                    scanned.set()
                    removed.wait(2)
                return 'container' if snapshot else ''
            if argv[1] == 'inspect':
                if not exists[0]:
                    raise AgentError('RuntimeCommandFailed')
                return json.dumps([item])
            if argv[1] == 'rm':
                removing.set()
                scanned.wait(0.1)
                exists[0] = False
                removed.set()
                return ''
            raise AssertionError(argv)

        runtime.run = run
        def watchdog():
            removing.wait(2)
            try:
                runtime.stop(other)
            except Exception as error:
                failures.append(error)
        thread = threading.Thread(target=watchdog, name='watchdog-test')
        thread.start()
        runtime.remove(record)
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(failures, [])
        self.assertFalse(exists[0])
