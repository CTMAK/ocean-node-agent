"""Manual VM check: native CLI protocols against a deterministic local API. Requires Docker, root and 172.17.0.1."""
import base64,json,os,tempfile,time,uuid
from pathlib import Path
from ocean_node_agent.runtime import Runtime
from ocean_node_agent.agent_settings import initialize
from tests.chat_mock_provider import start,Handler,ANSWER

config=json.load(open(os.environ.get('OCEAN_NODE_CONFIG','/etc/ocean-node-agent/agent.json')));config['node_id']='chat-native-probe-'+uuid.uuid4().hex
server=start();results=[]
import struct,zlib
def chunk(kind,data):return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data)&0xffffffff)
picture=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',2,2,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(b'\0'+b'\x20\x80\xc0'*2+b'\0'+b'\x20\x80\xc0'*2))+chunk(b'IEND',b'')
png=base64.b64encode(picture).decode()

try:
 with tempfile.TemporaryDirectory(prefix='ocean-chat-native-') as temporary:
  for agent in ['codex','claude','opencode']:
   Handler.requests=[];Handler.tool_issued=False
   record={'session_id':str(uuid.uuid4()),'epoch':1,'grant_id':uuid.uuid4().hex,'terminal_agent':agent,
           'terminal_owner_id':str(uuid.uuid4()),'session_mode':'chat','expires_at':time.time()+600,'state':'Running'}
   root=Path(temporary)/record['session_id']/'1'
   (root/'native').mkdir(parents=True);(root/'workspace').mkdir();(root/'attachments').mkdir(mode=0o755);os.chown(root/'workspace',1000,1000)
   if agent=='codex':content='model = "fixture-model"\nmodel_provider = "fixture"\n[model_providers.fixture]\nname = "Fixture"\nbase_url = "http://172.17.0.1:19091/v1"\nwire_api = "responses"\nhttp_headers = { Authorization = "Bearer fixture-only" }\n'
   elif agent=='claude':content=json.dumps({'model':'claude-sonnet-4-5','env':{'ANTHROPIC_API_KEY':'fixture-only','ANTHROPIC_BASE_URL':'http://172.17.0.1:19091','CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC':'1'}})
   else:
    provider={'npm':'@ai-sdk/openai-compatible','options':{'baseURL':'http://172.17.0.1:19091/v1','apiKey':'fixture-only'},'models':{'fixture-model':{'name':'Fixture','limit':{'context':32768,'output':2048},'modalities':{'input':['text','image'],'output':['text']}}}}
    content=json.dumps({'model':'fixture/fixture-model','provider':{'fixture':provider}})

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
    cancel_turn=str(uuid.uuid4())
    runtime.chat_write(record,cancel_turn,{'op':'send','turn_id':cancel_turn,'text':'CANCEL_TEST','attachments':[]})
    wait(lambda e:any(v['kind']=='delta' and v.get('turn_id')==cancel_turn for v in e))
    runtime.chat_write(record,str(uuid.uuid4()),{'op':'control','action':'cancel','turn_id':cancel_turn})
    wait(lambda e:any(v['kind']=='turn_completed' and v.get('turn_id')==cancel_turn for v in e))
    cancelled=next(v for v in events if v['kind']=='turn_completed' and v.get('turn_id')==cancel_turn)
    assert cancelled['data']['status']=='cancelled',agent+' cancellation failed'
    print('PASS native',agent,'cancel',flush=True)
    results.append({'agent':agent,'text':True,'image':True,'native_tool_execution':True,'cancel':True,'inference':'deterministic upstream fixture'})
   finally:runtime.remove(record)
 result={'results':results,'provider_inference_performed':False};Path('/tmp/ocean-chat-native-results.json').write_text(json.dumps(result,indent=2));print(json.dumps(result),flush=True)
finally:server.shutdown();server.server_close()
