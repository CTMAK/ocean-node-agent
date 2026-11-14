"""Real native config files and credential transfer, without provider calls."""
import json
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4

from ocean_node_agent import agent_settings as configs
from ocean_node_agent.validation import envelope
from ocean_node_agent.errors import AgentError


class AgentSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base=Path(self.temporary.name)
        self.owner=str(uuid4())

    def session(self,agent='codex',owner=None):
        record={'session_id':str(uuid4()),'epoch':1,'terminal_agent':agent,
                'terminal_owner_id':owner or self.owner}
        root=self.base/record['session_id']/'1'
        (root/'native').mkdir(parents=True)
        return root,record

    def test_new_session_gets_config_snapshot_and_previous_login(self):
        first,record=self.session()
        configs.initialize(first,record,'model = "first"\n')
        auth=first/'native/home/.codex/auth.json'
        auth.write_text('{"tokens":{"access_token":"fixture-private-token"}}')
        configs.capture(first,record)
        second,next_record=self.session()
        configs.initialize(second,next_record,'model = "second"\n')
        self.assertEqual((second/'native/home/.codex/auth.json').read_bytes(),auth.read_bytes())
        self.assertEqual((second/'native/home/.codex/config.toml').read_text(),'model = "second"\n')
        self.assertEqual((first/'native/home/.codex/config.toml').read_text(),'model = "first"\n')
        other,other_record=self.session(owner=str(uuid4()))
        configs.initialize(other,other_record,None)
        self.assertFalse((other/'native/home/.codex/auth.json').exists())

    def test_all_agents_use_native_paths_and_preserve_auth_after_bad_write(self):
        for agent,content in [('codex','model = "test"'),('claude','{"model":"test"}'),('opencode','{"model":"test/model"}')]:
            with self.subTest(agent=agent):
                root,record=self.session(agent)
                configs.initialize(root,record,content)
                self.assertEqual((root/'native/home'/configs.CONFIG_PATHS[agent]).read_text(),content)
                relative=configs.AUTH_PATHS[agent][0]
                auth=root/'native/home'/relative
                auth.parent.mkdir(parents=True,exist_ok=True)
                auth.write_text('{"token":"fixture"}')
                configs.capture(root,record)
                previous=(configs.cache(root,record)/relative).read_bytes()
                auth.write_text('{incomplete')
                configs.capture(root,record)
                self.assertEqual((configs.cache(root,record)/relative).read_bytes(),previous)

    def test_credentials_symlinks_and_special_files_are_not_followed(self):
        root,record=self.session()
        configs.initialize(root,record,None)
        outside=self.base/'outside';outside.mkdir()
        (outside/'auth.json').write_text('{"token":"outside"}')
        (root/'native/home/.codex').symlink_to(outside,target_is_directory=True)
        configs.capture(root,record)
        self.assertFalse(configs.cache(root,record).exists())
        (root/'native/home/.codex').unlink()
        (root/'native/home/.codex').mkdir()
        auth=root/'native/home/.codex/auth.json'
        auth.symlink_to(outside/'auth.json')
        configs.capture(root,record)
        self.assertFalse(configs.cache(root,record).exists())
        auth.unlink()
        import os
        os.mkfifo(auth)
        configs.capture(root,record)
        self.assertFalse(configs.cache(root,record).exists())

    def test_profile_fields_require_uuid_owner_and_native_config(self):
        request={'version':1,'node_id':'test','operation_id':str(uuid4()),'session_id':str(uuid4()),
                 'grant_id':uuid4().hex,'epoch':1,'operation':'session.prepare',
                 'data':{'terminal_agent':'codex','terminal_owner_id':self.owner,'agent_config':'model = "test"',
                         'restore':False,'native_session_id':'test','grant':{}}}
        for owner,content in [('../escape',''),(self.owner,'model = [')]:
            request['data'].update(terminal_owner_id=owner,agent_config=content)
            with self.assertRaises(AgentError):envelope(request,'test')
