"""Private, deterministic upstream for native CLI protocol tests; never a real model."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

ANSWER='Ocean native chat fixture'
TOOL_COMMAND='python3 -c "from pathlib import Path; Path(\'/workspace/native-tool-probe.txt\').write_text(\'native tool fixture\'); print(\'TOOL COMPLETE\')"'


class Handler(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    requests=[]
    tool_issued=False
    question_issued=False
    def log_message(self,*args):pass
    def reply(self,status,body):
        raw=json.dumps(body).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    def do_GET(self):
        if '/models/' in self.path:
            self.reply(200,{'id':self.path.split('?')[0].split('/')[-1],'type':'model','display_name':'Fixture','created_at':'2026-01-01T00:00:00Z'})
        else:
            self.reply(200,{'object':'list','data':[{'id':model,'type':'model','object':'model','display_name':'Fixture','owned_by':'fixture','created_at':'2026-01-01T00:00:00Z'} for model in ['fixture-model','claude-sonnet-4-5','claude-sonnet-5-5']], 'has_more':False})
    def stream(self,events,anthropic=False):
        self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Connection','close');self.end_headers()
        try:
            for event in events:
                raw=event if isinstance(event,str) else json.dumps(event,ensure_ascii=False)
                if anthropic and isinstance(event,dict):self.wfile.write(('event: '+event['type']+'\n').encode())
                self.wfile.write(('data: '+raw+'\n\n').encode());self.wfile.flush();time.sleep(.12 if getattr(self,'slow',False) else .015)
        except (BrokenPipeError,ConnectionResetError):pass
        self.close_connection=True
    def do_POST(self):
        path=self.path.split('?')[0]
        raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
        if self.headers.get('Content-Encoding')=='gzip':
            import gzip
            raw=gzip.decompress(raw)
        try:body=json.loads(raw)
        except ValueError:self.reply(400,{'error':{'message':'Invalid fixture request'}});return
        serialized=json.dumps(body)
        self.slow='CANCEL_TEST' in serialized
        tools=body.get('tools',[])
        names=[t.get('name') or t.get('function',{}).get('name') for t in tools if isinstance(t,dict)]
        self.question='QUESTION_TEST' in serialized and not Handler.question_issued
        Handler.requests.append({'path':self.path,'image':any(s in serialized for s in ['input_image','image_url','"type": "image"']), 'tools':names,'model':body.get('model'),'history_probe':'Native chat fixture text' in serialized})
        if path.endswith('count_tokens'):
            self.reply(200,{'input_tokens':50});return
        tool='TOOL_TEST' in serialized and not Handler.tool_issued
        if tool:Handler.tool_issued=True
        if path.endswith('/responses'):
            self.emit_responses(body,tool,names)
        elif path.endswith('/messages'):
            self.messages(body,tool)
        elif path.endswith('/chat/completions'):
            self.completions(body,tool,names)
        else:self.reply(404,{'error':{'message':'Unknown fixture endpoint'}})
    def emit_responses(self,body,tool,names):
        response={'id':'resp_fixture','object':'response','created_at':int(time.time()),'status':'in_progress','model':body.get('model'),'output':[]}
        events=[{'type':'response.created','response':response}]
        if tool:
            name=next((n for n in names if n in ['exec_command','shell_command','shell']),None)
            if not name:self.reply(400,{'error':{'message':'No shell tool in fixture request'}});return
            arguments={'cmd':TOOL_COMMAND} if name=='exec_command' else {'command':TOOL_COMMAND}
            if name=='shell':arguments={'command':['sh','-c',TOOL_COMMAND]}
            item={'type':'function_call','id':'fc_fixture','call_id':'call_fixture','name':name,'arguments':json.dumps(arguments),'status':'completed'}
            events += [{'type':'response.output_item.added','output_index':0,'item':{**item,'arguments':'','status':'in_progress'}},
                       {'type':'response.function_call_arguments.delta','output_index':0,'item_id':'fc_fixture','delta':json.dumps(arguments)},
                       {'type':'response.function_call_arguments.done','output_index':0,'item_id':'fc_fixture','arguments':json.dumps(arguments)},
                       {'type':'response.output_item.done','output_index':0,'item':item}]
        else:
            item={'id':'msg_fixture','type':'message','role':'assistant','status':'completed','content':[{'type':'output_text','text':ANSWER,'annotations':[]}]}
            events += [{'type':'response.output_item.added','output_index':0,'item':{**item,'status':'in_progress','content':[]}},
                       {'type':'response.content_part.added','output_index':0,'item_id':'msg_fixture','content_index':0,'part':{'type':'output_text','text':'','annotations':[]}},
                       {'type':'response.output_text.delta','output_index':0,'item_id':'msg_fixture','content_index':0,'delta':ANSWER},
                       {'type':'response.output_text.done','output_index':0,'item_id':'msg_fixture','content_index':0,'text':ANSWER},
                       {'type':'response.content_part.done','output_index':0,'item_id':'msg_fixture','content_index':0,'part':item['content'][0]},
                       {'type':'response.output_item.done','output_index':0,'item':item}]
        if self.slow:
            index=next(i for i,v in enumerate(events) if v.get('type')=='response.output_text.delta')
            events[index:index]=[dict(events[index]) for _ in range(20)]
        events.append({'type':'response.completed','response':{**response,'status':'completed','output':[item],
            'usage':{'input_tokens':50,'output_tokens':8,'total_tokens':58,'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}}})
        self.stream(events)
    def messages(self,body,tool):
        question=self.question
        if question:Handler.question_issued=True;tool=True
        content={'type':'tool_use','id':'toolu_fixture','name':'Bash','input':{}} if tool else {'type':'text','text':''}
        if question:content['name']='AskUserQuestion'
        events=[{'type':'message_start','message':{'id':'msg_fixture','type':'message','role':'assistant','content':[],'model':body.get('model'),'stop_reason':None,'stop_sequence':None,'usage':{'input_tokens':50,'output_tokens':0}}},
                {'type':'content_block_start','index':0,'content_block':content}]
        if tool:
            payload={'questions':[{'question':'Что выбрать?','header':'Выбор','options':[{'label':'Вариант A','description':'Первый'},{'label':'Вариант B','description':'Второй'}],'multiSelect':True}]} if question else {'command':TOOL_COMMAND,'description':'Write native protocol fixture'}
            events.append({'type':'content_block_delta','index':0,'delta':{'type':'input_json_delta','partial_json':json.dumps(payload)}})
        else:events.append({'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':ANSWER}})
        events += [{'type':'content_block_stop','index':0},{'type':'message_delta','delta':{'stop_reason':'tool_use' if tool else 'end_turn','stop_sequence':None},'usage':{'output_tokens':8}}, {'type':'message_stop'}]
        if self.slow:
            events[2:2]=[{'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'... '}} for _ in range(20)]
        self.stream(events,True)
    def completions(self,body,tool,names):
        common={'id':'chatcmpl_fixture','object':'chat.completion.chunk','created':int(time.time()),'model':body.get('model')}
        delta={'role':'assistant','content':ANSWER}
        question=self.question and 'question' in names
        if question:Handler.question_issued=True;tool=True
        if tool:
            name='question' if question else next((n for n in names if n in ['bash','shell']),None)
            if not name:self.reply(400,{'error':{'message':'No bash tool in fixture request'}});return
            payload={'questions':[{'question':'Что выбрать?','header':'Выбор','options':[{'label':'Вариант A','description':'Первый'},{'label':'Вариант B','description':'Второй'}],'multiple':True}]} if question else {'command':TOOL_COMMAND,'description':'Write native protocol fixture'}
            delta={'role':'assistant','tool_calls':[{'index':0,'id':'call_fixture','type':'function','function':{'name':name,'arguments':json.dumps(payload)}}]}
        events=[{**common,'choices':[{'index':0,'delta':delta,'finish_reason':None}]}]
        if self.slow:events += [{**common,'choices':[{'index':0,'delta':{'content':'... '},'finish_reason':None}]} for _ in range(20)]
        events += [{**common,'choices':[{'index':0,'delta':{},'finish_reason':'tool_calls' if tool else 'stop'}]},'[DONE]']
        self.stream(events)


def start(host='172.17.0.1',port=19091):
    server=ThreadingHTTPServer((host,port),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    return server
