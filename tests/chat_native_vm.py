"""Manual VM check: native CLI protocols against a deterministic local API. Requires Docker, root and 172.17.0.1."""
import base64,json,os,tempfile,time,uuid
from pathlib import Path
from ocean_node_agent.runtime import Runtime
from ocean_node_agent.agent_settings import initialize
from tests.chat_mock_provider import start,Handler,ANSWER

config=json.load(open(os.environ.get('OCEAN_NODE_CONFIG','/etc/ocean-node-agent/agent.json')));config['node_id']='chat-native-probe-'+uuid.uuid4().hex
if os.environ.get('OCEAN_RESOURCE_VIEW')=='1':config['hide_host_metrics']=True
server=start();results=[]
import struct,zlib
def chunk(kind,data):return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data)&0xffffffff)
picture=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',2,2,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\0'+b'\x20\x80\xc0'*2+b'\0'+b'\x20\x80\xc0'*2))+chunk(b'IEND',b'')
png=base64.b64encode(picture).decode()

try:
 with tempfile.TemporaryDirectory(prefix='ocean-chat-native-') as temporary:
  for agent in ['codex','claude','opencode']:
   Handler.requests=[];Handler.tool_issued=False;Handler.question_issued=False
   record={'session_id':str(uuid.uuid4()),'epoch':1,'grant_id':uuid.uuid4().hex,'terminal_agent':agent,
           'terminal_owner_id':str(uuid.uuid4()),'session_mode':'chat','expires_at':time.time()+600,'state':'Running'}
   root=Path(temporary)/record['session_id']/'1'
   (root/'native').mkdir(parents=True);(root/'workspace').mkdir();(root/'attachments').mkdir(mode=0o755);os.chown(root/'workspace',1000,1000)
   if agent=='codex':content='model = "fixture-model"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "Fixture"\nbase_url = "http://172.17.0.1:19091/v1"\nwire_api = "responses"\nhttp_headers = { Authorization = "Bearer fixture-only" }\n'
   elif agent=='claude':content=json.dumps({'model':'claude-sonnet-4-5','env':{'ANTHROPIC_API_KEY':'fixture-only','ANTHROPIC_BASE_URL':'http://172.17.0.1:19091','CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC':'1'}})
   else:
    provider={'npm':'@ai-sdk/openai-compatible','options':{'baseURL':'http://172.17.0.1:19091/v1','apiKey':'fixture-only'},'models':{'fixture-model':{'name':'Fixture','limit':{'context':32768,'output':2048},'modalities':{'input':['text','image'],'output':['text']}}}}
    content=json.dumps({'model':'fixture/fixture-model','provider':{'fixture':provider}})

   if agent=='opencode':
    value=json.loads(content);value['provider']['fixture']['models']['fixture-model-two']=value['provider']['fixture']['models']['fixture-model'];content=json.dumps(value)
   initialize(root,record,content);runtime=Runtime(config);runtime.prepare_access(record,root);offset=0;events=[]
   def wait(predicate,timeout=90):
    global offset
    until=time.monotonic()+timeout
    while time.monotonic()<until:
     result=runtime.chat_read(record,offset,100);offset=result['next_sequence'];events.extend(result['events'])
     if predicate(events):return
     if not result['alive']:raise RuntimeError(agent+' bridge exited: '+str([(e.get('kind'),e.get('text'),e.get('data')) for e in events[-5:]]))
     time.sleep(.1)
    raise RuntimeError(agent+' protocol timed out: '+str([(e.get('kind'),e.get('text'),e.get('data')) for e in events[-6:]]))
   try:
    runtime._start_terminal(record,root);wait(lambda e:any(v['kind']=='ready' for v in e))
    print('READY',agent,flush=True)
    wait(lambda e:any(v['kind']=='models' for v in e))
    for kind in ['text','image','tool']:
     turn=str(uuid.uuid4());attachments=[]
     if kind=='image':
      id=str(uuid.uuid4());runtime.chat_upload(record,{'id':id,'filename':'image.png','media_type':'image/png','content':png});attachments=[{'id':id,'filename':'image.png','media_type':'image/png'}]
     runtime.chat_write(record,turn,{'op':'send','turn_id':turn,'text':'TOOL_TEST' if kind=='tool' else 'Native chat fixture '+kind,'attachments':attachments})
     wait(lambda e:any(v['kind']=='turn_completed' and v.get('turn_id')==turn for v in e))
     current=[e for e in events if e.get('turn_id')==turn]
     completed=next(v for v in current if v['kind']=='turn_completed')
     if completed['data']['status']!='completed':raise RuntimeError(agent+' '+kind+' failed: '+str(current[-5:]))
     if not any(ANSWER in e.get('text','') for e in current if e['kind'] in ('delta','message')):raise RuntimeError('Missing native answer '+agent)
     if kind=='image' and not any(r['image'] for r in Handler.requests):raise RuntimeError('Image not sent to model '+agent)
     if kind=='tool' and (not (root/'workspace/native-tool-probe.txt').exists() or not any(e['kind']=='tool' for e in current)):raise RuntimeError('Native tool did not execute '+agent)
     print('PASS native',agent,kind,flush=True)
    catalog=next(e['data'] for e in events if e['kind']=='models')
    candidate='fixture/fixture-model-two' if agent=='opencode' else next((m['id'] for m in catalog['items'] if m['id']!=catalog.get('current') and m['id'] not in ('default',)),None)
    assert candidate,agent+' model catalog has no selectable alternative'
    switch=str(uuid.uuid4());previous_requests=len(Handler.requests)
    runtime.chat_write(record,switch,{'op':'send','turn_id':switch,'text':'Switch model in same conversation','attachments':[],'model':candidate})
    wait(lambda e:any(v['kind']=='turn_completed' and v.get('turn_id')==switch for v in e))
    done=next(v for v in events if v['kind']=='turn_completed' and v.get('turn_id')==switch)
    assert done['data']['status']=='completed',(agent,done,events[-4:])
    assert any(e['kind']=='model' and e.get('turn_id')==switch for e in events),agent+' model acknowledgement missing'
    assert len(Handler.requests)>previous_requests,agent+' selected model never reached upstream'
    assert any(r.get('model')==candidate.partition('/')[2] if agent=='opencode' else r.get('model')==candidate or agent=='claude' and r.get('model','').startswith('claude-') for r in Handler.requests[previous_requests:]),agent+' wrong upstream model'
    print('PASS native',agent,'model switch',candidate,flush=True)
    question_checked=False
    if agent in ('claude','opencode'):
     question_turn=str(uuid.uuid4())
     runtime.chat_write(record,question_turn,{'op':'send','turn_id':question_turn,'text':'QUESTION_TEST','attachments':[]})
     wait(lambda e:any(v['kind']=='question' and v.get('turn_id')==question_turn for v in e))
     question=next(v for v in events if v['kind']=='question' and v.get('turn_id')==question_turn)
     q=question['data']['questions'][0];key=q.get('id') or q.get('question') or q.get('header') or '0'
     runtime.chat_write(record,str(uuid.uuid4()),{'op':'control','action':'answer','request_id':question['data']['request_id'],'answers':{key:['Вариант A','Вариант B']}})
     wait(lambda e:any(v['kind']=='turn_completed' and v.get('turn_id')==question_turn for v in e))
     assert any(v['kind']=='question_answered' and v.get('turn_id')==question_turn for v in events)
     question_checked=True;print('PASS native',agent,'question/answer continuation',flush=True)
    cancel_turn=str(uuid.uuid4())
    runtime.chat_write(record,cancel_turn,{'op':'send','turn_id':cancel_turn,'text':'CANCEL_TEST','attachments':[]})
    wait(lambda e:any(v['kind']=='delta' and v.get('turn_id')==cancel_turn for v in e))
    runtime.chat_write(record,str(uuid.uuid4()),{'op':'control','action':'cancel','turn_id':cancel_turn})
    wait(lambda e:any(v['kind']=='turn_completed' and v.get('turn_id')==cancel_turn for v in e))
    cancelled=next(v for v in events if v['kind']=='turn_completed' and v.get('turn_id')==cancel_turn)
    assert cancelled['data']['status']=='cancelled',agent+' cancellation failed'
    print('PASS native',agent,'cancel',flush=True)
    if os.environ.get('OCEAN_TEST_RESUME')=='1':
     from ocean_node_agent.native_resume import move_state
     previous_thread=json.loads((root/'native/ocean-chat-state.json').read_text())['thread_id']
     runtime.remove(record);old=root
     record={**record,'epoch':2,'grant_id':uuid.uuid4().hex,'native_resumed':True}
     root=old.parent/'2';root.mkdir();(root/'attachments').mkdir();os.rename(old/'workspace',root/'workspace')
     move_state(old,root);runtime.prepare_access(record,root);before=offset
     runtime._start_terminal(record,root)
     wait(lambda e:any(v['kind']=='ready' and v['data'].get('epoch')==2 for v in e))
     ready=next(v for v in events if v['kind']=='ready' and v['data'].get('epoch')==2)
     assert ready['data']['thread_id']==previous_thread and ready['sequence']>before,agent+' native conversation was replaced'
     resumed=str(uuid.uuid4());requests_before=len(Handler.requests)
     runtime.chat_write(record,resumed,{'op':'send','turn_id':resumed,'text':'Continue after reopening saved session','attachments':[]})
     wait(lambda e:any(v['kind']=='turn_completed' and v.get('turn_id')==resumed for v in e))
     finished=next(v for v in events if v['kind']=='turn_completed' and v.get('turn_id')==resumed)
     assert finished['data']['status']=='completed',(agent,finished,events[-4:])
     assert any(r.get('history_probe') for r in Handler.requests[requests_before:]),agent+' earlier conversation missing from resumed request'
     print('PASS native',agent,'resume same UUID/native thread/context/spool',flush=True)
    results.append({'agent':agent,'text':True,'image':True,'native_tool_execution':True,'cancel':True,'model_switch_same_thread':True,'resume_same_native_thread':os.environ.get('OCEAN_TEST_RESUME')=='1','native_question_answer':question_checked,'inference':'deterministic upstream fixture'})
   finally:runtime.remove(record)
 result={'results':results,'provider_inference_performed':False};Path('/tmp/ocean-chat-native-results.json').write_text(json.dumps(result,indent=2));print(json.dumps(result),flush=True)
finally:server.shutdown();server.server_close()
