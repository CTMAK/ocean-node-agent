"""Node-owned JSONL process and durable, acknowledged event spool."""
import hashlib
import json
import os
from pathlib import Path
import select
import sqlite3
import subprocess
import threading
import time

from .errors import require

KINDS = {'ready', 'delta', 'message', 'tool', 'tool_delta', 'turn_started', 'turn_completed',
         'error', 'auth', 'usage', 'question', 'question_answered', 'question_closed', 'models', 'model', 'activity'}
MAX_EVENT = 1024 * 1024
SPOOL_BYTES = 16 * 1024 * 1024


class Chat:
    def __init__(self, argv, root):
        root = Path(root)
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(root/'events.db', check_same_thread=False)
        (root/'events.db').chmod(0o600)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commands (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
            INSERT OR IGNORE INTO metadata VALUES ('ack',0);''')
        self.condition = threading.Condition(threading.RLock())
        self.closed = False
        self.input_fault = False
        self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, bufsize=65536)
        os.set_blocking(self.process.stdin.fileno(), False)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def append(self, event):
        if not isinstance(event, dict) or event.get('kind') not in KINDS:
            return
        if set(event)-{'kind','turn_id','item_id','text','data'}:
            return
        if not isinstance(event.get('text',''),str) or not isinstance(event.get('data',{}),dict):
            return
        data = json.dumps(event, ensure_ascii=False, allow_nan=False)
        if len(data.encode()) > MAX_EVENT:
            return
        with self.condition:
            while not self.closed:
                size = self.db.execute('SELECT coalesce(sum(length(event)),0) FROM events').fetchone()[0]
                if size+len(data) <= SPOOL_BYTES:
                    break
                self.condition.wait(1)
            if self.closed:
                return
            with self.db:
                self.db.execute('INSERT INTO events(event) VALUES (?)',(data,))
                if event['kind']=='turn_completed' and event.get('turn_id'):
                    self.db.execute("UPDATE commands SET state='Done' WHERE id=?",(event['turn_id'],))
            self.condition.notify_all()

    def _read(self):
        try:
            while not self.closed:
                line = self.process.stdout.readline(MAX_EVENT+1)
                if not line:
                    break
                if len(line)>MAX_EVENT:
                    self.append({'kind':'error','text':'Слишком большое событие агента','data':{'code':'ProtocolFrameTooLarge'}})
                    break
                try:
                    self.append(json.loads(line))
                except (ValueError, TypeError):
                    continue
        finally:
            if not self.closed:
                self.append({'kind':'error','text':'Процесс чата завершился','data':{'code':'AgentExited'}})

    def read(self, after, limit):
        with self.condition:
            ack = self.db.execute("SELECT value FROM metadata WHERE key='ack'").fetchone()[0]
            last = self.db.execute("SELECT coalesce((SELECT seq FROM sqlite_sequence WHERE name='events'),0)").fetchone()[0]
            require(ack <= after <= last,'ChatHistoryGap',409)
            if after>ack:
                with self.db:
                    self.db.execute('DELETE FROM events WHERE seq<=?',(after,))
                    self.db.execute("UPDATE metadata SET value=? WHERE key='ack'",(after,))
                self.condition.notify_all()
            events=[]
            size=0
            for seq,raw in self.db.execute('SELECT seq,event FROM events WHERE seq>? ORDER BY seq LIMIT ?',(after,limit)):
                if events and size+len(raw)>MAX_EVENT:
                    break
                events.append({'sequence':seq,**json.loads(raw)})
                size+=len(raw)
            next_sequence=events[-1]['sequence'] if events else after
            return {'events':events,'alive':self.process.poll() is None,'next_sequence':next_sequence,'has_more':next_sequence<last}

    @staticmethod
    def archive(root, after, limit):
        path=Path(root)/'events.db'
        require(path.is_file(),'ChatUnavailable')
        with sqlite3.connect('file:'+str(path)+'?mode=ro',uri=True) as db:
            ack=db.execute("SELECT value FROM metadata WHERE key='ack'").fetchone()[0]
            require(after>=ack,'ChatHistoryGap')
            rows=db.execute('SELECT seq,event FROM events WHERE seq>? ORDER BY seq LIMIT ?',(after,limit)).fetchall()
            events=[];size=0
            for seq,raw in rows:
                if events and size+len(raw)>MAX_EVENT:break
                events.append({'sequence':seq,**json.loads(raw)});size+=len(raw)
            next_sequence=events[-1]['sequence'] if events else after
            last=db.execute("SELECT coalesce((SELECT seq FROM sqlite_sequence WHERE name='events'),0)").fetchone()[0]
            return {'events':events,'alive':False,'next_sequence':next_sequence,'has_more':next_sequence<last}

    def write(self, operation, message):
        raw = json.dumps(message,ensure_ascii=False).encode()+b'\n'
        fingerprint = hashlib.sha256(raw).hexdigest()
        with self.condition:
            require(not self.closed and not self.input_fault and self.process.poll() is None,'ChatUnavailable')
            previous=self.db.execute('SELECT fingerprint,state FROM commands WHERE id=?',(operation,)).fetchone()
            if previous:
                require(previous[0]==fingerprint,'OperationConflict')
                require(previous[1]!='Pending','OutcomeUnknown')
                return {'accepted':True}
            with self.db:
                self.db.execute("INSERT INTO commands VALUES (?,?,'Pending')",(operation,fingerprint))
            written=0
            deadline=time.monotonic()+2
            try:
                while written<len(raw):
                    require(time.monotonic()<deadline,'ChatInputUnconfirmed')
                    if select.select([], [self.process.stdin.fileno()], [], .1)[1]:
                        try:
                            written+=os.write(self.process.stdin.fileno(),raw[written:])
                        except BlockingIOError:
                            continue
            except BaseException:
                self.input_fault=True
                raise
            with self.db:
                self.db.execute("UPDATE commands SET state='Sent' WHERE id=? AND state='Pending'",(operation,))
            return {'accepted':True}

    def close(self):
        with self.condition:
            self.closed=True
            self.condition.notify_all()
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill(); self.process.wait()
        self.reader.join(timeout=5)
        self.process.stdin.close()
        self.process.stdout.close()
        self.db.close()
