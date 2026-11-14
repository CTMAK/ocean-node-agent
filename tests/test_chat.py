import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

from ocean_node_agent.chat import Chat
from ocean_node_agent.chat_bridge import Bridge
from ocean_node_agent.errors import AgentError


class DurableChatTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        code='''import sys,json
print(json.dumps({'kind':'ready','data':{}}),flush=True)
n=0
for line in sys.stdin:
 d=json.loads(line);n+=1
 print(json.dumps({'kind':'message','turn_id':d.get('turn_id'),'item_id':'reply','text':str(n),'data':{}}),flush=True)
 print(json.dumps({'kind':'turn_completed','turn_id':d.get('turn_id'),'text':'','data':{'status':'completed'}}),flush=True)
'''
        self.chat=Chat([sys.executable,'-u','-c',code],Path(self.temp.name)/'spool')
        self.addCleanup(self.chat.close)

    def wait(self,count):
        until=time.monotonic()+5
        while time.monotonic()<until:
            events=self.chat.read(0,100)['events']
            if len(events)>=count:return events
            time.sleep(.01)
        self.fail('Spool did not receive events')

    def test_deduplication_and_acknowledgement(self):
        self.wait(1);id=str(uuid4());message={'op':'send','turn_id':id,'text':'Здравствуйте','attachments':[]}
        self.assertTrue(self.chat.write(id,message)['accepted'])
        self.wait(3)
        self.assertTrue(self.chat.write(id,message)['accepted'])
        time.sleep(.05)
        events=self.chat.read(0,100)['events']
        self.assertEqual([e['text'] for e in events if e['kind']=='message'],['1'])
        after=events[-1]['sequence']
        self.assertEqual(self.chat.read(after,100)['events'],[])
        with self.assertRaises(AgentError):self.chat.read(0,100)
        with self.assertRaises(AgentError):self.chat.write(id,{**message,'text':'changed'})

    def test_unknown_pending_input_is_not_replayed(self):
        self.wait(1);id=str(uuid4());message={'op':'send','turn_id':id,'text':'one','attachments':[]}
        fingerprint=hashlib.sha256(json.dumps(message,ensure_ascii=False).encode()+b'\n').hexdigest()
        with self.chat.condition,self.chat.db:
            self.chat.db.execute("INSERT INTO commands VALUES (?,?,'Pending')",(id,fingerprint))
        with self.assertRaises(AgentError) as error:self.chat.write(id,message)
        self.assertEqual(error.exception.code,'OutcomeUnknown')
        self.assertEqual(len(self.chat.read(0,100)['events']),1)

    def test_spool_survives_process_exit(self):
        self.wait(1)
        self.chat.process.terminate();self.chat.process.wait();self.chat.reader.join(3)
        result=Chat.archive(Path(self.temp.name)/'spool',0,100)
        self.assertFalse(result['alive']);self.assertTrue(result['events'])
        self.assertEqual((Path(self.temp.name)/'spool/events.db').stat().st_mode&0o777,0o600)


class NativeProtocolTests(unittest.TestCase):
    def bridge(self,agent):
        bridge=Bridge(agent);bridge.active=str(uuid4());bridge.thread_id='native-thread'
        bridge.events=[]
        bridge.emit=lambda kind,**values:bridge.events.append({'kind':kind,**values})
        bridge.native_write=lambda message:bridge.events.append({'wire':message})
        bridge.save=lambda:None
        return bridge

    def test_codex_stream_tool_completion_and_question(self):
        bridge=self.bridge('codex');turn=bridge.active
        bridge.codex_event({'method':'item/agentMessage/delta','params':{'itemId':'a','delta':'Привет'}})
        bridge.codex_event({'method':'item/completed','params':{'item':{'id':'tool','type':'commandExecution','command':'pwd','aggregatedOutput':'/workspace'}}})
        bridge.codex_event({'id':9,'method':'item/tool/requestUserInput','params':{'questions':[{'id':'q','question':'Как?'}]}})
        request=next(e['data']['request_id'] for e in bridge.events if e.get('kind')=='question')
        bridge.control({'action':'answer','request_id':request,'answers':{'q':['Так']}})
        self.assertEqual(next(e['wire'] for e in bridge.events if 'wire' in e)['result']['answers'],{'q':{'answers':['Так']}})
        self.assertTrue(any(e.get('kind')=='question_answered' for e in bridge.events))
        bridge.codex_event({'method':'turn/completed','params':{'turn':{'id':'t','status':'completed'}}})
        self.assertTrue(any(e.get('kind')=='delta' and e['text']=='Привет' for e in bridge.events))
        self.assertTrue(any(e.get('kind')=='tool' and e['text']=='/workspace' for e in bridge.events))
        self.assertIsNone(bridge.active)

    def test_claude_partial_final_and_usage(self):
        bridge=self.bridge('claude')
        bridge.claude_event({'type':'stream_event','event':{'type':'message_start','message':{'id':'m'}}})
        bridge.claude_event({'type':'stream_event','event':{'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'Ответ'}}})
        bridge.claude_event({'type':'assistant','message':{'id':'m','content':[{'type':'text','text':'Ответ целиком'}]}})
        events=[e for e in bridge.events if e.get('kind') in {'delta','message'}]
        self.assertEqual(events[0]['item'],events[1]['item'])
        bridge.claude_event({'type':'result','is_error':False,'result':'Ответ целиком','usage':{'input_tokens':12}})
        self.assertEqual(len([e for e in bridge.events if e.get('kind')=='message']),1)
        self.assertIsNone(bridge.active)

    def test_models_are_applied_to_native_protocols(self):
        for agent in ('codex','claude','opencode'):
            with self.subTest(agent=agent):
                bridge=self.bridge(agent);bridge.active=None
                id='fixture/model-b' if agent=='opencode' else 'model-b'
                bridge.models={id:{'id':id,'name':id}}
                calls=[]
                bridge.rpc=lambda method,params:calls.append((method,params)) or {'turn':{'id':'native-turn'}}
                bridge.claude_rpc=lambda method,**params:calls.append((method,params)) or {'model':'resolved-model-b'}
                bridge.http=lambda path,body:calls.append((path,body))
                bridge.send({'turn_id':str(uuid4()),'text':'Same conversation','attachments':[],'model':id})
                method,params=calls[0]
                self.assertEqual(params['model'],{'providerID':'fixture','modelID':'model-b'} if agent=='opencode' else id)
                self.assertTrue(any(e.get('kind')=='model' for e in bridge.events))

    def test_unknown_model_does_not_reach_native_process(self):
        bridge=self.bridge('codex');bridge.active=None
        bridge.rpc=lambda *args:self.fail('Unknown model reached native process')
        with self.assertRaisesRegex(RuntimeError,'модель'):
            bridge.send({'turn_id':str(uuid4()),'text':'Hello','attachments':[],'model':'unknown'})

    def test_claude_question_reply_and_turn_close(self):
        bridge=self.bridge('claude')
        bridge.claude_event({'type':'control_request','request_id':'native-question','request':{'subtype':'can_use_tool','tool_name':'AskUserQuestion','input':{'questions':[{'question':'Как?','multiSelect':True,'options':[{'label':'A'},{'label':'B'}]}]}}})
        id=next(e['data']['request_id'] for e in bridge.events if e.get('kind')=='question')
        bridge.control({'action':'answer','request_id':id,'answers':{'Как?':['A','B']}})
        reply=next(e['wire'] for e in bridge.events if 'wire' in e)
        self.assertEqual(reply['response']['response']['updatedInput']['answers'],{'Как?':'A, B'})
        self.assertTrue(any(e.get('kind')=='question_answered' for e in bridge.events))
        bridge.questions['pending']={'native':'next'};bridge.finish()
        self.assertTrue(any(e.get('kind')=='question_closed' and e['data']['request_id']=='pending' for e in bridge.events))

    def test_opencode_filters_user_parts_and_streams_assistant(self):
        bridge=self.bridge('opencode')
        bridge.opencode_event({'type':'message.updated','properties':{'info':{'sessionID':'native-thread','id':'u','role':'user'}}})
        bridge.opencode_event({'type':'message.part.updated','properties':{'part':{'sessionID':'native-thread','messageID':'u','id':'up','type':'text','text':'question'}}})
        self.assertFalse(bridge.events)
        bridge.opencode_event({'type':'message.updated','properties':{'info':{'sessionID':'native-thread','id':'a','role':'assistant'}}})
        bridge.opencode_event({'type':'message.part.delta','properties':{'sessionID':'native-thread','messageID':'a','partID':'p','field':'text','delta':'Ответ'}})
        bridge.opencode_event({'type':'session.idle','properties':{'sessionID':'native-thread'}})
        self.assertTrue(any(e.get('kind')=='delta' and e['text']=='Ответ' for e in bridge.events))
        self.assertIsNone(bridge.active)

    def test_cancel_does_not_interrupt_another_turn(self):
        bridge=self.bridge('codex');bridge.native_turn='active-native-turn'
        bridge.rpc=lambda *args: self.fail('Wrong turn was cancelled')
        bridge.control({'action':'cancel','turn_id':str(uuid4())})
        self.assertFalse(bridge.cancelled)

    def test_claude_image_uses_native_content_block(self):
        bridge=self.bridge('claude');bridge.active=None
        id=str(uuid4())
        with patch('ocean_node_agent.chat_bridge.Path.read_bytes',return_value=b'fixture-image'):
            bridge.send({'turn_id':str(uuid4()),'text':'Картинка','attachments':[{'id':id,'filename':'image.png','media_type':'image/png'}]})
        wire=next(e['wire'] for e in bridge.events if 'wire' in e)
        self.assertEqual(wire['message']['content'][1]['source']['type'],'base64')


class ChatProtocolTests(unittest.TestCase):
    from tests.test_lifecycle import LifecycleTest as Base
    setUp=Base.setUp
    request=Base.request
    call=Base.call

    def test_attachment_mount_access_under_private_service_umask(self):
        import os
        previous=os.umask(0o077)
        try:
            self.launch()
        finally:
            os.umask(previous)
        root=self.service.root(self.service.registry.get(self.session))
        self.assertEqual((root/'attachments').stat().st_mode&0o777,0o755)
        self.assertEqual(root.stat().st_mode&0o777,0o700)

    def launch(self):
        self.runtime.terminal_images={'codex':{'image':'sha256:'+'a'*64,'version':'0.169.0'}}
        self.received=[]
        self.runtime.chat_write=lambda record,operation,message:self.received.append(message) or {'accepted':True}
        self.runtime.chat_read=lambda record,after,limit,root:{'events':[],'alive':record['state']=='Running','next_sequence':after,'has_more':False}
        self.runtime.chat_upload=lambda record,data:{'stored':True}
        result=self.call('session.prepare',{'grant':{'grant_id':self.grant_id,'epoch':self.epoch,'token':'fixture-chat-grant-token','expires_at':time.time()+300,'generation':None},
            'restore':False,'native_session_id':'native-chat','terminal_agent':'codex','terminal_owner_id':str(uuid4()),'agent_config':'model = "fixture"','session_mode':'chat'})
        self.assertIn('result',result);self.assertIn('result',self.call('session.start'))

    def test_chat_send_is_idempotent_and_terminal_input_is_rejected(self):
        self.launch();message={'turn_id':str(uuid4()),'text':'Один раз','attachments':[],'model':'fixture-model'}
        request=self.request('chat.send',message)
        first=self.service.handle(request);second=self.service.handle(request)
        self.assertEqual(first,second);self.assertEqual(len(self.received),1)
        self.assertEqual(self.received[0],{'op':'send',**message})
        self.assertEqual(self.call('terminal.input',{'content':'G w=='.replace(' ','')})['error']['code'],'UseChat')

    def test_binding_lease_and_stopped_history_are_separate_from_writes(self):
        self.launch();request=self.request('chat.read',{'after':0,'limit':64});request['epoch']+=1
        with self.assertRaises(AgentError):self.service.handle(request)
        self.service.deadlines[self.session]=time.monotonic()-1
        with self.assertRaises(AgentError):self.call('chat.read',{'after':0,'limit':64})
        self.service.deadlines[self.session]=time.monotonic()+60
        self.assertIn('result',self.call('session.terminal_stop'))
        self.assertIn('result',self.call('chat.read',{'after':0,'limit':64}))
        self.assertEqual(self.call('chat.send',{'turn_id':str(uuid4()),'text':'late','attachments':[]})['error']['code'],'ChatUnavailable')

    def test_attachment_and_control_fields_cannot_supply_host_paths(self):
        self.launch()
        cases=[('chat.upload',{'id':'../outside','filename':'file','media_type':'text/plain','content':'YQ=='}),
               ('chat.upload',{'id':str(uuid4()),'filename':'../file','media_type':'text/plain','content':'YQ=='}),
               ('chat.control',{'action':'auth_start','data':{'op':'send'}}),
               ('chat.send',{'turn_id':str(uuid4()),'text':'test','attachments':[],'model':'bad\nmodel'}),
               ('chat.send',{'turn_id':str(uuid4()),'text':'test','attachments':[],'model':'bad\ud800model'}),
               ('chat.control',{'action':'cancel','data':{'turn_id':'not-uuid'}})]
        for method,data in cases:
            with self.subTest(method=method),self.assertRaises(AgentError):self.call(method,data)
        self.assertFalse(self.received)


class NativeResumeProtocolTests(unittest.TestCase):
    setUp=ChatProtocolTests.setUp
    request=ChatProtocolTests.request
    call=ChatProtocolTests.call
    launch=ChatProtocolTests.launch
    def resume_input(self,owner):
        return {'grant':{'grant_id':self.grant_id,'epoch':self.epoch,'token':'fixture-chat-grant-token','expires_at':time.time()+300,'generation':None},
                'restore':False,'native_session_id':'native-chat','terminal_agent':'codex','terminal_owner_id':owner,
                'agent_config':None,'session_mode':'chat','from_epoch':1}

    def test_stopped_native_state_moves_with_spool_and_binding(self):
        self.launch();old=self.service.root(self.service.registry.get(self.session));owner=self.service.registry.get(self.session)['terminal_owner_id']
        (old/'chat-spool').mkdir();(old/'chat-spool/events.db').write_bytes(b'host-owned spool fixture')
        (old/'native/thread-marker').write_text('saved-native-thread')
        self.assertIn('result',self.call('session.terminal_stop'))
        self.epoch=2;self.grant_id=uuid4().hex
        result=self.call('session.prepare',self.resume_input(owner));self.assertIn('result',result)
        current=self.service.registry.get(self.session);new=self.service.root(current)
        self.assertTrue(current['native_resumed']);self.assertEqual((new/'native/thread-marker').read_text(),'saved-native-thread')
        self.assertTrue((new/'chat-spool/events.db').is_file());self.assertFalse((old/'native').exists())
        self.assertIn('result',self.call('session.start'))

    def test_native_resume_cannot_change_owner(self):
        self.launch();old=self.service.root(self.service.registry.get(self.session))
        self.call('session.terminal_stop');self.epoch=2;self.grant_id=uuid4().hex
        self.assertEqual(self.call('session.prepare',self.resume_input(str(uuid4())))['error']['code'],'NativeResumeUnavailable')
        self.assertEqual(self.service.registry.get(self.session)['epoch'],1);self.assertTrue((old/'native').exists())

class ClaudeAccountTests(unittest.TestCase):
    def test_native_login_code_is_private_and_sdk_restarts_on_same_thread(self):
        import os
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);binary=root/'claude'
            binary.write_text('''#!/usr/bin/env python3
import json,sys
if sys.argv[1:]==['auth','login','--claudeai']:
 print('https://claude.com/oauth/authorize?state=fixture',flush=True)
 code=input('Paste code here: ')
 sys.exit(0 if code=='one-time-secret' else 1)
if sys.argv[1:]==['auth','status']:
 print(json.dumps({'loggedIn':True,'authMethod':'claude.ai'}))
''')
            binary.chmod(0o700)
            bridge=Bridge('claude');bridge.thread_id='same-conversation';bridge.claude_has_session=True
            bridge.events=[];bridge.emit=lambda kind,**values:bridge.events.append({'kind':kind,**values})
            bridge.process=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            process=bridge.process
            restarted=[];bridge.claude_start=lambda:restarted.append(bridge.thread_id)
            settings=root/'.claude/settings.json';settings.parent.mkdir();settings.write_text(json.dumps({'env':{'ANTHROPIC_API_KEY':'old-api-key','CUSTOM':'keep'},'model':'custom','language':'ru'}))
            try:
                with patch.dict(os.environ,{'PATH':directory+os.pathsep+os.environ['PATH']}),patch.object(Path,'home',return_value=root):
                    bridge.control({'action':'auth_start'})
                    until=time.monotonic()+5
                    while not any(e.get('data',{}).get('requires_code') for e in bridge.events) and time.monotonic()<until:time.sleep(.01)
                    self.assertTrue(any(e.get('data',{}).get('requires_code') for e in bridge.events))
                    bridge.control({'action':'auth_code','code':'one-time-secret'})
                    while bridge.auth_pending and time.monotonic()<until:time.sleep(.01)
                self.assertEqual(restarted,['same-conversation'])
                self.assertTrue(any(e.get('data',{}).get('logged_in') for e in bridge.events))
                self.assertNotIn('one-time-secret',json.dumps(bridge.events))
                self.assertEqual(json.loads(settings.read_text()),{'env':{'CUSTOM':'keep'},'language':'ru'})
                self.assertFalse(bridge.closed.is_set())
            finally:
                if process.poll() is None:process.terminate();process.wait()
                process.stdin.close();process.stdout.close()

    def test_code_requires_pending_login_and_rejects_terminal_controls(self):
        bridge=Bridge('claude')
        with self.assertRaises(RuntimeError):bridge.control({'action':'auth_code','code':'secret'})
        bridge.auth_pending=True;bridge.auth_fd=1
        for code in ('bad\ncode','\x1b','x'*2049):
            with self.subTest(code_length=len(code)),self.assertRaises(RuntimeError):bridge.control({'action':'auth_code','code':code})


class OpenCodeAccountModelsTests(unittest.TestCase):
    def test_account_login_replaces_custom_default_and_uses_openai_for_next_message(self):
        bridge=Bridge('opencode');bridge.thread_id='conversation';bridge.save=lambda:None
        bridge.events=[];bridge.emit=lambda kind,**values:bridge.events.append({'kind':kind,**values})
        def get(path,**kwargs):
            if path=='/config':return {'model':'custom/qwen'}
            return {'connected':['custom','openai'],'default':{'openai':'gpt-codex'},'all':[
                {'id':'custom','models':{'qwen':{'name':'Qwen'}}},
                {'id':'openai','models':{'gpt-codex':{'name':'Codex'}}}]}
        bridge.http=get
        bridge.opencode_models(prefer_openai=True)
        self.assertEqual(bridge.account_model,'openai/gpt-codex')
        sent=[];bridge.http=lambda path,body:sent.append(body)
        bridge.send({'turn_id':str(uuid4()),'text':'Hello','attachments':[]})
        self.assertEqual(sent[0]['model'],{'providerID':'openai','modelID':'gpt-codex'})

    def test_opencode_native_device_code_can_have_five_characters_per_group(self):
        bridge=Bridge('opencode');bridge.events=[]
        bridge.emit=lambda kind,**values:bridge.events.append({'kind':kind,**values})
        def http(path,body=None,**kwargs):
            if path=='/provider/auth':return {'openai':[{'type':'oauth','label':'ChatGPT Device Code'}]}
            if path.endswith('/authorize'):return {'method':'auto','url':'https://auth.openai.com/codex/device','instructions':'Enter code: ABCDE-FGHI'}
            return False
        bridge.http=http
        bridge.control({'action':'auth_start'})
        self.assertTrue(any(e.get('data',{}).get('user_code')=='ABCDE-FGHI' for e in bridge.events))
