// Durable browser requests. No network, native dispatch, or automatic retry.
export const UUID=/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const bytes=s=>new TextEncoder().encode(s).length;
const copy=v=>JSON.parse(JSON.stringify(v));
const same=(a,b)=>JSON.stringify(a)===JSON.stringify(b);
const need=(ok,why)=>{if(!ok)throw Error(why);};
const empty=()=>({text:'',recipients:['codex'],attachments:[],pending:null});
// Recipients are engines for request/2 and sorted teammate slot UUIDs for ade-message-send/3.
const slotList=r=>Array.isArray(r)&&r.length>=1&&r.length<=16&&r.every(x=>typeof x==='string'&&UUID.test(x))&&JSON.stringify([...new Set(r)].sort())===JSON.stringify(r);
export function validateDraft(v){
 need(v&&Object.keys(v).sort().join(',')==='attachments,pending,recipients,text','The retained draft is invalid; it has not been changed.');
 need(typeof v.text==='string'&&!v.text.includes('\0')&&bytes(v.text)<=24000,'Use text up to 24,000 UTF-8 bytes.');
 need(['["claude"]','["codex"]','["claude","codex"]'].includes(JSON.stringify(v.recipients))||slotList(v.recipients),'Choose who gets this message.');
 need(Array.isArray(v.attachments)&&v.attachments.length<=4,'Attach up to four pictures.');
 let total=0;
 for(const a of v.attachments){
  need(a&&Object.keys(a).sort().join(',')==='data,mime,name','Invalid retained picture fields.');
  need(typeof a.name==='string'&&[...a.name].length>=1&&[...a.name].length<=180&&!/[\p{Cc}\p{Cf}/\\]/u.test(a.name),'Use a plain picture filename of 1–180 characters.');
  need(['image/png','image/jpeg','image/webp'].includes(a.mime)&&typeof a.data==='string'&&a.data.length<=6990508&&a.data.length%4===0&&!/[^A-Za-z0-9+/=]/.test(a.data),'Use PNG, JPEG or WebP pictures up to 5 MiB each.');
  const pad=a.data.indexOf('=');
  need(pad===-1||(pad>=a.data.length-2&&/^={1,2}$/.test(a.data.slice(pad))),'Invalid retained picture encoding.');
  const n=a.data.length/4*3-(a.data.endsWith('==')?2:a.data.endsWith('=')?1:0);
  need(n>0&&n<=5*1048576,'Use pictures up to 5 MiB each.');total+=n;
 }
 need(total<=10*1048576,'Pictures exceed the 10 MiB total limit.');
 if(v.pending){
  const p=v.pending;
  const v3=Object.keys(p).sort().join(',')==='attachments,conversation_id,id,recipients,text,v3';
  // A v3 request also freezes room sharing and the exact memory preview it was saved with. Its pictures are the
  // same bounded draft pictures (4 × 5 MiB, 10 MiB total), sent only when Cairn advertises image_uploads.
  if(v3)need(p.v3&&Object.keys(p.v3).sort().join(',')==='memory_preview_id,room_sharing'&&typeof p.v3.room_sharing==='boolean'&&(p.v3.memory_preview_id===null||UUID.test(p.v3.memory_preview_id))&&slotList(p.recipients),'The saved teammate request is invalid; it has been retained.');
  else need(!slotList(p.recipients),'The saved request and draft differ; both have been retained.');
  need((v3||Object.keys(p).sort().join(',')==='attachments,conversation_id,id,recipients,text')&&UUID.test(p.id)&&UUID.test(p.conversation_id)&&p.text===v.text&&same(p.recipients,v.recipients)&&same(p.attachments,v.attachments),'The saved request and draft differ; both have been retained.');
 }
 return total;
}
export class DraftDatabase {
 static async open(factory=globalThis.indexedDB){
  need(factory,'This browser cannot preserve image requests. Sending is paused.');
  const db=await new Promise((resolve,reject)=>{
   const r=factory.open('cairn-everyday-m2b',1);
   r.onupgradeneeded=()=>r.result.createObjectStore('rooms',{keyPath:'key'});
   r.onsuccess=()=>resolve(r.result);r.onerror=()=>reject(Error('Browser draft storage is unavailable. Your draft is retained on screen.'));
   r.onblocked=()=>reject(Error('Close the other workspace tab to open draft storage.'));
  });
  db.onversionchange=()=>db.close();return new DraftDatabase(db);
 }
 constructor(db){this.db=db;}
 read(key){return new Promise((resolve,reject)=>{
  const tx=this.db.transaction('rooms','readonly'),r=tx.objectStore('rooms').get(key);let value;
  r.onsuccess=()=>{value=r.result;};tx.oncomplete=()=>resolve(value);tx.onabort=tx.onerror=()=>reject(Error('The saved draft could not be read. Sending is paused.'));
 });}
 write(key,revision,value){
  validateDraft(value);
  return new Promise((resolve,reject)=>{
   const tx=this.db.transaction('rooms','readwrite'),s=tx.objectStore('rooms');let why='Browser storage is full or unavailable. Your draft is retained; nothing new was sent.';
   const all=s.getAll();
   all.onsuccess=()=>{try{
    const rows=all.result,old=rows.find(r=>r.key===key);
    need((old?.revision??0)===revision,'Another workspace tab changed this draft. Reload to inspect the retained request before sending.');
    need(old||rows.length<128,'This browser holds 128 room drafts. Review retained drafts before adding another.');
    const total=rows.filter(r=>r.key!==key).reduce((n,r)=>n+validateDraft(r.value),0)+validateDraft(value);
    need(total<=20*1048576,'Browser picture drafts exceed 20 MiB. Remove pictures from an editable draft before adding more.');
    s.put({key,revision:revision+1,value:copy(value)});
   }catch(e){why=e.message;tx.abort();}};
   tx.oncomplete=()=>resolve(revision+1);tx.onabort=()=>reject(Error(why));tx.onerror=()=>{};
  });
 }
 close(){this.db.close();}
}
export class RoomDraft {
 static async open(db,scope,room){
  need(new RegExp('^[0-9a-f]{64}:'+UUID.source.slice(1,-1)+'$').test(scope)&&UUID.test(room),'Unverified workspace draft scope.');
  const result=new RoomDraft(db,scope+':'+room,room),saved=await db.read(result.key);
  if(saved){validateDraft(saved.value);need(Number.isSafeInteger(saved.revision)&&saved.revision>0,'Invalid draft revision.');result.value=copy(saved.value);result.revision=saved.revision;}
  if(result.value.pending)need(result.value.pending.conversation_id===room,'The pending request belongs to another room.');
  return result;
 }
 constructor(db,key,room){this.db=db;this.key=key;this.room=room;this.revision=0;this.value=empty();this.queue=Promise.resolve();this.error='';}
 async persist(value){
  const revision=await this.db.write(this.key,this.revision,value);
  // The completed transaction, followed by independent readback, precedes send.
  this.revision=revision;
  const saved=await this.db.read(this.key);
  need(saved?.revision===revision&&same(saved.value,value),'Browser request readback differed. Nothing new was sent. Reload to inspect retained state.');
  this.error='';return copy(value);
 }
 enqueue(fn){const run=this.queue.then(fn);this.queue=run.catch(e=>{this.error=e.message;});return run;}
 edit(patch){
  need(!this.value.pending,'Resolve the pending request before editing this room.');
  const value={...this.value,...copy(patch)};this.value=value;
  // One writer coalesces typing while a large picture draft is committing.
  // Do not retain an unbounded queue of full image copies per keystroke.
  this.editVersion=(this.editVersion||0)+1;
  if(this.editTask)return this.editTask;
  const task=this.enqueue(async()=>{let version;do{version=this.editVersion;await this.persist(copy(this.value));}while(version!==this.editVersion);});
  this.editTask=task;const done=()=>{if(this.editTask===task)this.editTask=null;};task.then(done,done);return task;
 }
 begin(id,v3=null){return this.enqueue(async()=>{
  if(this.error)throw Error(this.error);
  if(this.value.pending){await this.persist(this.value);return copy(this.value.pending);}
  need(UUID.test(id)&&(this.value.text.trim()||this.value.attachments.length),'Write a message or attach a picture.');
  const p={id,text:this.value.text,recipients:copy(this.value.recipients),conversation_id:this.room,attachments:copy(this.value.attachments),...(v3?{v3:{room_sharing:v3.room_sharing,memory_preview_id:v3.memory_preview_id}}:{})};
  // Lock immediately, including on ambiguous local persistence failure.
  this.value={...this.value,pending:p};await this.persist(this.value);return copy(p);
 });}
 accept(receipt){return this.enqueue(async()=>{
  const p=this.value.pending;if(!p||receipt?.id!==p.id)return false;
  let next;
  if(receipt.state==='SAVED')next={...empty(),recipients:this.value.recipients};
  else if(receipt.save_state==='NOT_SAVED'&&receipt.no_save_guarantee===true)next={...this.value,pending:null};
  else return false;
  await this.persist(next);this.value=next;return true;
 });}
}
export async function picture(file){
 need(['image/png','image/jpeg','image/webp'].includes(file.type)&&file.size>0&&file.size<=5*1048576,'Use PNG, JPEG or WebP pictures up to 5 MiB each.');
 const raw=new Uint8Array(await file.arrayBuffer());
 const sig=Array.from(raw.slice(0,12));
 need(file.type==='image/png'?same(sig.slice(0,8),[137,80,78,71,13,10,26,10]):file.type==='image/jpeg'?same(sig.slice(0,3),[255,216,255]):String.fromCharCode(...sig.slice(0,4))==='RIFF'&&String.fromCharCode(...sig.slice(8,12))==='WEBP','Picture type does not match its content.');
 const bitmap=await createImageBitmap(file);
 try{need(bitmap.width<=16384&&bitmap.height<=16384&&bitmap.width*bitmap.height<=40000000,'Picture dimensions exceed the supported limit.');}finally{bitmap.close();}
 let binary='';for(let i=0;i<raw.length;i+=16384)binary+=String.fromCharCode(...raw.subarray(i,i+16384));
 const value={name:file.name,mime:file.type,data:btoa(binary)};validateDraft({...empty(),attachments:[value]});return value;
}
