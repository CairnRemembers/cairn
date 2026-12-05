"""Local conversation organization and immutable owner-uploaded image files."""
import base64,hashlib,json,re,os,uuid,unicodedata,sqlite3
from contextlib import nullcontext
from pathlib import Path

MAX_IMAGE=5*1024*1024
MAX_TOTAL=10*1024*1024
MAX_REQUEST=14*1024*1024+32768
UUID=re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
SCHEMA='''
CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY,title TEXT NOT NULL,created TEXT NOT NULL,archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS message_conversations(message_id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS attachments(message_id TEXT NOT NULL,position INTEGER NOT NULL,name TEXT NOT NULL,mime TEXT NOT NULL,sha256 TEXT NOT NULL,size INTEGER NOT NULL,filename TEXT NOT NULL,PRIMARY KEY(message_id,position));
'''

def initialize(app,created):
 with app.connection() as c:
  c.executescript(SCHEMA)
  c.execute('INSERT OR IGNORE INTO conversations VALUES(?,?,?,0)',(app.collaboration_id,'Cairn · Continuity',created))
  for table in ('attachments','message_conversations'):
   for action in ('UPDATE','DELETE'):
    c.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'append-only record'); END")

def validate(payload,*,strict=False):
 images=payload.get('attachments',[])
 if not isinstance(images,list) or len(images)>4:raise ValueError('Attach up to four pictures.')
 parsed=[];total=0
 for item in images:
  if not isinstance(item,dict) or set(item)!={'name','mime','data'}:raise ValueError('Invalid picture fields.')
  name,mime,data=item['name'],item['mime'],item['data']
  if not isinstance(name,str) or not 1<=len(name)<=180 or any(unicodedata.category(ch) in ('Cc','Cf') for ch in name) or '/' in name or '\\' in name:raise ValueError('Invalid picture name.')
  if mime not in ('image/png','image/jpeg','image/webp') or not isinstance(data,str) or len(data)>((MAX_IMAGE+2)//3)*4:raise ValueError('Use PNG, JPEG or WebP pictures up to 5 MiB each.')
  raw=base64.b64decode(data,validate=True);total+=len(raw)
  if not raw or len(raw)>MAX_IMAGE or total>MAX_TOTAL:raise ValueError('Pictures exceed the 10 MiB total limit.')
  valid=(mime=='image/png' and raw.startswith(b'\x89PNG\r\n\x1a\n') or mime=='image/jpeg' and raw.startswith(b'\xff\xd8\xff') or mime=='image/webp' and raw.startswith(b'RIFF') and raw[8:12]==b'WEBP')
  if not valid:raise ValueError('Picture type does not match its content.')
  if strict:
   from image_storage import dimensions
   dimensions(raw,mime)
  sha=hashlib.sha256(raw).hexdigest();ext={'image/png':'png','image/jpeg':'jpg','image/webp':'webp'}[mime]
  parsed.append({'name':name,'mime':mime,'sha256':sha,'size':len(raw),'filename':sha+'.'+ext,'raw':raw})
 return parsed

def public(item):return {k:v for k,v in item.items() if k!='raw'}

def image_root(app):
 return app.root.parent/'attachments' if (getattr(app,'request_v2',False) or getattr(app,'request_v3',False)) else app.root/'attachments'

def conversation(c,app,payload):
 cid=payload.get('conversation_id',app.collaboration_id)
 if not isinstance(cid,str) or not UUID.fullmatch(cid):raise ValueError('Invalid conversation.')
 row=c.execute('SELECT * FROM conversations WHERE id=?',(cid,)).fetchone()
 if not row or row['archived']:raise ValueError('Restore this conversation before sending.')
 return cid

def persist(c,app,mid,cid,images):
 c.execute('INSERT INTO message_conversations VALUES(?,?)',(mid,cid))
 folder=image_root(app)
 if (getattr(app,'request_v2',False) or getattr(app,'request_v3',False)):
  from image_storage import Store
  Store(folder).publish(images)
  for index,item in enumerate(images):
   c.execute('INSERT INTO attachments VALUES(?,?,?,?,?,?,?)',(mid,index,item['name'],item['mime'],item['sha256'],item['size'],item['filename']))
  return
 if images:folder.mkdir(exist_ok=True)
 for index,item in enumerate(images):
  path=folder/item['filename']
  if not path.exists():
   # A crash leaves an unreferenced .part file, never a partially published image.
   staged=folder/(str(uuid.uuid4())+'.part')
   with staged.open('xb') as f:f.write(item['raw']);f.flush();os.fsync(f.fileno())
   os.rename(staged,path)
  if hashlib.sha256(path.read_bytes()).hexdigest()!=item['sha256']:raise ValueError('Stored image integrity conflict; nothing sent.')
  c.execute('INSERT INTO attachments VALUES(?,?,?,?,?,?,?)',(mid,index,item['name'],item['mime'],item['sha256'],item['size'],item['filename']))

def image_paths(app,mid):
 with app.connection() as c:rows=c.execute('SELECT * FROM attachments WHERE message_id=? ORDER BY position',(mid,)).fetchall()
 paths=[]
 for row in rows:
  if not re.fullmatch(r'[0-9a-f]{64}\.(png|jpg|webp)',row['filename']):raise ValueError('Invalid stored picture path.')
  path=image_root(app)/row['filename']
  if (getattr(app,'request_v2',False) or getattr(app,'request_v3',False)):
   from image_storage import Store
   Store(image_root(app)).image(dict(row));paths.append(str(path));continue
  if hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha256']:raise ValueError('Stored picture changed; no dispatch.')
  paths.append(str(path))
 return paths

def enrich(c,app,item):
 row=c.execute('SELECT conversation_id FROM message_conversations WHERE message_id=?',(item['id'],)).fetchone()
 item['conversation_id']=row[0] if row else app.collaboration_id
 item['attachments']=[{**dict(r),'url':'/api/messages/image?id='+item['id']+'&position='+str(r['position']),'capture_detail':'Image file saved locally in ADE; image bytes are not in the Cairn text vault.'} for r in c.execute('SELECT position,name,mime,sha256,size FROM attachments WHERE message_id=? ORDER BY position',(item['id'],))]

def listing(app):
 with app.connection() as c:
  return [dict(r) for r in c.execute('SELECT c.*,COUNT(m.id) AS message_count FROM conversations c LEFT JOIN messages m ON COALESCE((SELECT conversation_id FROM message_conversations WHERE message_id=m.id),?)=c.id GROUP BY c.id ORDER BY c.created DESC,c.id',(app.collaboration_id,))]

def organize(app,payload,created):
 if not isinstance(payload,dict) or set(payload)!={'id','title','archived'}:raise ValueError('Invalid conversation fields.')
 cid,title,archived=payload['id'],payload['title'],payload['archived']
 if not isinstance(cid,str) or not UUID.fullmatch(cid) or not isinstance(title,str) or not 1<=len(title.strip())<=80 or any(unicodedata.category(ch) in ('Cc','Cf') for ch in title) or type(archived) is not bool:raise ValueError('Use a conversation name of 1–80 characters.')
 if cid==app.collaboration_id and archived:raise ValueError('The default conversation must stay active for connected teammates.')
 lifecycle=getattr(app,'everyday',None)
 if lifecycle is not None:
  if not (getattr(app,'request_v2',False) or getattr(app,'request_v3',False)):raise ValueError('Room changes are not admitted.')
  lifecycle.preflight('save')
 ticket=lifecycle.operation('save') if lifecycle is not None else nullcontext()
 wake=app.maintenance_worker.notify_saved if lifecycle is not None else None
 try:
  with ticket,app.mutex,app.connection(after_commit=wake) as c:
   c.execute('BEGIN IMMEDIATE')
   c.execute('INSERT INTO conversations VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,archived=excluded.archived',(cid,title.strip(),created,int(archived)))
   if lifecycle is not None:app.maintenance.require('save_commit')
 except (OSError,sqlite3.Error) as exc:
  if lifecycle is not None:
   from messaging import is_transient
   if not is_transient(exc):app.maintenance_worker.fail(exc)
  raise
 return cid

def serve_image(app,handler,query):
 if set(query)!={'id','position'} or any(len(v)!=1 for v in query.values()) or not UUID.fullmatch(query['id'][0]):raise ValueError('Invalid picture selection.')
 if not re.fullmatch('[0-3]',query['position'][0]):raise ValueError('Invalid picture position.')
 position=int(query['position'][0])
 with app.read_connection() as c:
  if (getattr(app,'request_v2',False) or getattr(app,'request_v3',False)):verify_workspace(app,c)
  row=c.execute('SELECT * FROM attachments WHERE message_id=? AND position=?',(query['id'][0],position)).fetchone()
 if not row:raise ValueError('Picture not found.')
 if not re.fullmatch(r'[0-9a-f]{64}\.(png|jpg|webp)',row['filename']):raise ValueError('Invalid stored picture path.')
 if (getattr(app,'request_v2',False) or getattr(app,'request_v3',False)):
  from image_storage import Store
  raw=Store(image_root(app)).image(dict(row))
 else:raw=(app.root/'attachments'/row['filename']).read_bytes()
 if hashlib.sha256(raw).hexdigest()!=row['sha256']:raise ValueError('Stored picture changed.')
 handler.respond(raw,row['mime']);return True


def verify_workspace(app,c):
 # Recheck immutable ownership and current config without opening any native
 # transcript or capture source. No journal-mode PRAGMA or write connection.
 from store_adoption import verify_owner
 from messaging import read_small
 owner=c.execute("SELECT value FROM metadata WHERE key='everyday_owner'").fetchone()
 if not owner:raise ValueError('The message store identity changed.')
 raw=read_small(app.config_path)
 if hashlib.sha256(raw).hexdigest()!=app.config_revision:raise ValueError('The message configuration changed.')
 verify_owner(owner[0],app.collaboration_id,app.config_path.parent,raw,json.loads(app._adoption_raw))


def query_fields(query):
 if type(query) is not dict or any(type(v) is not list or len(v)!=1 or type(v[0]) is not str for v in query.values()):
  raise ValueError('Invalid workspace query.')
 return {k:v[0] for k,v in query.items()}


def position(value,minimum=0):
 if type(value) is not str or not re.fullmatch(r'0|[1-9][0-9]{0,18}',value):raise ValueError('Invalid history position.')
 number=int(value)
 if not minimum<=number<9223372036854775807:raise ValueError('Invalid history position.')
 return number


def rooms(app,query):
 q=query_fields(query)
 if not (getattr(app,'request_v2',False) or getattr(app,'request_v3',False)) or set(q) not in (set(),{'before'}):raise ValueError('Invalid room listing.')
 before=position(q['before'],1) if q else 9223372036854775807
 with app.read_connection() as c:
  verify_workspace(app,c)
  rows=c.execute('SELECT rowid,id,title,created,archived FROM conversations WHERE rowid<? ORDER BY rowid DESC LIMIT 65',(before,)).fetchall()
  values=[]
  for row in rows[:64]:
   room=dict(row)
   last=c.execute('SELECT m.recipients FROM messages m WHERE COALESCE((SELECT conversation_id FROM message_conversations WHERE message_id=m.id),?)=? ORDER BY m.rowid DESC LIMIT 1',(app.collaboration_id,room['id'])).fetchone()
   room['recipients']=json.loads(last[0]) if last else []
   values.append(room)
 return {'schema':'ade-rooms/1','scope':app.everyday.setup_sha256+':'+app.collaboration_id,
         'rooms':values,'before':rows[63][0] if len(rows)>64 else None}


def history(app,query):
 from message_window import collect,capture_status
 q=query_fields(query)
 if 'room' not in q or not UUID.fullmatch(q['room']):raise ValueError('Select one room.')
 keys=set(q)-{'room'}
 if keys not in (set(),{'before'},{'after'},{'message','recipient','position','offset'}):raise ValueError('Invalid room history query.')
 room=q['room']
 result={'schema':'ade-outbox-history/2','conversation_id':room,
         'scope':app.everyday.setup_sha256+':'+app.collaboration_id,'older':None,'newer':None}
 with app.read_connection() as c:
  verify_workspace(app,c)
  if not c.execute('SELECT 1 FROM conversations WHERE id=?',(room,)).fetchone():raise ValueError('This room is unavailable.')
  if 'message' in q:
   mid=q['message'];seat=q['recipient'];start=position(q['position']);offset=position(q['offset'])
   if not UUID.fullmatch(mid) or seat not in ('codex','claude') or offset>1048576:raise ValueError('Invalid reply selection.')
   match=c.execute('SELECT d.binding FROM messages m JOIN deliveries d ON d.message_id=m.id WHERE m.id=? AND d.recipient=? AND COALESCE((SELECT conversation_id FROM message_conversations WHERE message_id=m.id),?)=?',(mid,seat,app.collaboration_id,room)).fetchone()
   if not match or json.loads(match[0]).get('native_id')!=app.members[seat]['native_id']:raise ValueError('Reply is outside this room or admitted recipient.')
   row=c.execute('SELECT rowid,body,source_key,source_sha FROM observations WHERE message_id=? AND recipient=? AND rowid>=? ORDER BY rowid LIMIT 1',(mid,seat,start)).fetchone()
   result.update(kind='reply',message=mid,recipient=seat,observation=None,next=None)
   if row:
    pos,raw,key,sha=row
    if pos!=start and offset:raise ValueError('Reply cursor changed.')
    value=json.loads(raw);payload=value.get('payload',{});text='';phase=None
    if value.get('type')=='reply':text=value.get('text') or '';phase='final_answer' if value.get('end_turn') else 'commentary'
    elif value.get('type')=='response_item' and payload.get('type')=='message' and payload.get('role')=='assistant':
     text='\n'.join(x.get('text','') for x in payload.get('content',[]) if x.get('type')=='output_text');phase=payload.get('phase')
    if type(text) is not str or offset>len(text):raise ValueError('Invalid reply text or cursor.')
    end=min(len(text),offset+8192)
    cap=None
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='maintenance_reply_capture'").fetchone():
     cap=c.execute('SELECT source_sha,boot,at,body FROM maintenance_reply_capture WHERE message_id=? AND recipient=? AND source_key=?',(mid,seat,key)).fetchone()
    result['observation']={'position':pos,'offset':offset,'text':text[offset:end],'phase':phase,
       'event':str(value.get('type','observation'))[:80],'continued':end<len(text),
       'source_key':key,'source_sha256':sha,'capture':capture_status(cap,sha,app.maintenance.boot_id)}
    if end<len(text):result['next']={'position':pos,'offset':end}
    elif c.execute('SELECT 1 FROM observations WHERE message_id=? AND recipient=? AND rowid>? LIMIT 1',(mid,seat,pos)).fetchone():result['next']={'position':pos+1,'offset':0}
   return result
  direction='after' if 'after' in q else 'before'
  cursor=position(q[direction],1) if direction in q else None
  window=collect(app,room=room,cursor=cursor,direction=direction,connection=c)
  result.update(kind='messages',messages=window['messages'],window=window['window'])
  if result['messages']:
   for key,op,pos in (('older','<',result['messages'][0]['position']),('newer','>',result['messages'][-1]['position'])):
    if c.execute('SELECT 1 FROM messages m WHERE COALESCE((SELECT conversation_id FROM message_conversations WHERE message_id=m.id),?)=? AND m.rowid'+op+'? LIMIT 1',(app.collaboration_id,room,pos)).fetchone():result[key]=pos
  return result
