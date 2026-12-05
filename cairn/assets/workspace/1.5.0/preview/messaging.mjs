// Everyday M1: fixed text recipient, durable pending request, no M2 controls.
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const uuid=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
export const FIXED_RECIPIENT='00000000-0000-4000-8000-000000000001';
const validRequest=p=>p&&Object.keys(p).sort().join(',')==='id,recipients,text'&&uuid.test(p.id)&&typeof p.text==='string'&&JSON.stringify(p.recipients)==='["codex"]';

export class PendingStore {
 constructor(scope,storage){
  if(typeof scope!=='string'||!new RegExp('^[0-9a-f]{64}:[0-9a-f-]{36}:'+FIXED_RECIPIENT+'$').test(scope))throw Error('The draft belongs to an unverified workspace.');
  this.key='cairn-everyday-m1:'+scope;this.storage=storage;this.value={draft:'',pending:null};this.load();
 }
 load(){
  const raw=this.storage.getItem(this.key);if(raw===null)return;
  let v;try{v=JSON.parse(raw);}catch{throw Error('The saved draft needs attention. It has been retained.');}
  if(!v||Object.keys(v).sort().join(',')!=='draft,pending'||typeof v.draft!=='string'||(v.pending!==null&&!validRequest(v.pending)))throw Error('The saved request is invalid. It has been retained.');
  if(v.pending&&v.draft!==v.pending.text)throw Error('The saved request and draft differ. Both have been retained.');
  this.value=v;
 }
 write(value){
  const raw=JSON.stringify(value);this.storage.setItem(this.key,raw);
  if(this.storage.getItem(this.key)!==raw)throw Error('This browser did not preserve the request. Nothing new was submitted.');
  this.value=JSON.parse(raw);
 }
 draft(text){if(this.value.pending)throw Error('Resolve the saved request before editing.');this.write({draft:text,pending:null});}
 begin(id){
  if(this.value.pending)return this.value.pending;
  const p={id,text:this.value.draft,recipients:['codex']};
  if(!validRequest(p)||!p.text.trim()||p.text.includes('\0')||new TextEncoder().encode(p.text).length>24000)throw Error('Write a text message of up to 24 KB.');
  this.write({draft:p.text,pending:p});return this.value.pending;
 }
 accept(receipt){
  const p=this.value.pending;if(!p||receipt?.id!==p.id)return false;
  if(receipt.state==='SAVED'){this.write({draft:'',pending:null});return true;}
  // Only an explicit, request-bound server guarantee can unlock an unsaved
  // draft. HTTP status, absent lookup rows and connection errors cannot do so.
  if(receipt.save_state==='NOT_SAVED'&&receipt.no_save_guarantee===true){this.write({draft:p.text,pending:null});return true;}
  return false;
 }
 observed(message){
  const p=this.value.pending;
  if(p&&message?.id===p.id&&message.body===p.text&&JSON.stringify(message.recipients)==='["codex"]'&&!message.body_deferred_bytes){return this.accept({id:p.id,state:'SAVED'});}
  return false;
 }
}

let historyPage=null,historyReply=null,historyBusy=false,historyError='',historySerial=0;
let data=null,store=null,scope=null,problem='',connectionProblem='',restartProblem='',healthProblem='',sending=false,refreshing=false;
let redraw=()=>{},isActive=()=>true,portrait=()=>'',host=null,localDraft='',scrollState={top:0,bottom:true},follow=true,started=false;
const pending=()=>store?.value.pending;
const draft=()=>store?.value.draft??localDraft;
export function messagingTitle(){return 'Everyday workspace';}
export function messagingTeam(){return (data?.members||[]).filter(m=>m.id==='codex');}
export function messagingPortraits(){return '<span class="am-sidebar-rocks">'+messagingTeam().map(m=>portrait(m)+'<small>Codex</small>').join('')+'</span>';}
export function messagingConversations(stack=()=>'',team=[],open=true){return '<div class="am-conversation-list"><div class="ca-chat-item cc-collab-row">'+stack(team,'')+'<button type="button" class="cc-collab-open" data-action="open-chat" data-chat="current" aria-current="'+(open?'page':'false')+'">Everyday workspace</button></div></div>';}
export function captureMessagingScroll(){const el=host?.querySelector('.am-history');if(el)scrollState={top:el.scrollTop,bottom:el.scrollHeight-el.clientHeight-el.scrollTop<48};return scrollState;}
export function restoreMessagingScroll(value=scrollState){const el=host?.querySelector('.am-history');if(el)el.scrollTop=follow||value?.bottom?el.scrollHeight:(value?.top||0);follow=false;}
export function deliveryLabel(d){
 if(d.native_reader?.state==='WAIT')return 'Waiting — could not read this chat’s log; will retry.';
 if(d.native_reader?.state==='HELD')return 'Held — this chat’s source needs attention.';
 if(['DELIVERY_UNKNOWN','DISPATCH_INTENT','SOURCE_CONFLICT'].includes(d.state))return 'Paused: waiting to confirm whether this message reached Codex. It will not be resent.';
 if(d.state==='SAVED')return 'Saved · queued'+(d.queue_position?' · position '+d.queue_position:'');
 return ({QUEUED:'Accepted for delivery · checking for a reply',CONSUMED:'Read in Codex · waiting for a reply',REPLIED:'Reply received',INTERRUPTED:'Interrupted · no final reply',NOT_SENT:'Not sent',UNAVAILABLE:'Not sent · unavailable'})[d.state]||d.state;
}
function alerts(){
 const w=healthProblem?null:data?.maintenance_worker;const failure=healthProblem||restartProblem||data?.restart_required||(w?.attention_required?(w.detail||w.reason||'Maintenance needs attention.'):'');
 return (failure?'<p role="alert">'+esc(failure)+'</p>':'')+(w?'<details class="am-details"><summary>Workspace details</summary><p role="'+(w.attention_required?'alert':'status')+'">Maintenance: '+esc(w.state)+(w.reason?' · '+esc(w.reason):'')+(w.detail?' · '+esc(w.detail):'')+'</p></details>':'')+(data?.dispatch_held?.detail?'<p role="status">'+esc(data.dispatch_held.detail)+'</p>':'');
}
export function localTime(value){const time=new Date(value);return Number.isNaN(time.getTime())?String(value??''):time.toLocaleString();}
function history(){return (historyPage?.messages||data?.messages||[]).map(m=>'<article class="am-message"><strong>You</strong><time>'+esc(localTime(m.created))+'</time><div class="am-reply-content" style="white-space:pre-wrap">'+esc(m.body)+'</div><small>'+esc(m.capture?.detail||'Capture check pending.')+'</small>'+(m.deliveries||[]).map(d=>'<section class="am-reply"><strong>Codex</strong><p role="status">'+esc(deliveryLabel(d))+'</p>'+(d.replies||[]).map(r=>'<div class="am-reply-content" style="white-space:pre-wrap">'+esc(r.text)+'</div><small>'+esc(r.capture?.detail||'Capture check pending.')+'</small>').join('')+'</section>').join('')+(historyPage?'<button type="button" data-am-replies="'+esc(m.id)+'">Read retained replies</button>':'')+'</article>').join('')||'<p>No saved messages are shown yet.</p>';}
function historyControls(){
 const page=historyPage;
 return '<nav aria-label="Message history"><button type="button" data-am-history="latest" '+(historyBusy?'disabled':'')+'>Latest messages</button><button type="button" data-am-history="older" '+(historyBusy||!(page?page.older:data?.window?.has_older)?'disabled':'')+'>Older messages</button>'+(page?'<button type="button" data-am-history="newer" '+(historyBusy||!page.newer?'disabled':'')+'>Newer messages</button>':'')+'</nav>'+(historyError?'<p role="alert">'+esc(historyError)+'</p>':'')+(historyReply?'<section aria-label="Retained reply"><p>Retained outbox reply. This view does not recheck capture.</p><div style="white-space:pre-wrap">'+esc(historyReply.observation?.text||'This record contains no assistant text.')+'</div>'+(historyReply.next?'<button type="button" data-am-next-reply '+(historyBusy?'disabled':'')+'>Continue replies</button>':'<p>End of retained replies.</p>')+'</section>':'');
}
async function loadHistory(query){
 if(historyBusy||!scope)return;
 const serial=++historySerial,expected=scope;historyBusy=true;historyError='';paint();
 try{
  const response=await fetch('/api/messages/outbox'+(query?'?'+query:''),{cache:'no-store'}),v=await response.json();
  if(serial!==historySerial||scope!==expected)return;
  if(!response.ok||v.schema!=='ade-outbox-history/1'||v.recipient!==FIXED_RECIPIENT||v.scope!==expected)throw Error(v.error||'History belongs to a different workspace.');
  if(v.kind==='messages'&&Array.isArray(v.messages)){historyPage=v;historyReply=null;}
  else if(v.kind==='reply'){historyReply=v;}else throw Error('Invalid history page.');
 }catch(e){if(serial===historySerial)historyError=e.message;}
 finally{if(serial===historySerial){historyBusy=false;paint();}}
}
function historyClick(e){
 const nav=e.target.closest('[data-am-history]');
 if(nav){
  const action=nav.getAttribute('data-am-history');
  if(action==='latest'){historySerial++;historyBusy=false;historyPage=null;historyReply=null;historyError='';paint();refresh();}
  else if(!historyBusy){const position=action==='older'?(historyPage?.older??data?.window?.before):historyPage?.newer;if(position)loadHistory((action==='older'?'before=':'after=')+position);}
  return;
 }
 const reply=e.target.closest('[data-am-replies]');
 if(reply&&!historyBusy){const id=reply.getAttribute('data-am-replies');if(uuid.test(id))loadHistory('message='+id+'&position=0&offset=0');return;}
 if(e.target.closest('[data-am-next-reply]')&&historyReply?.next&&!historyBusy){const n=historyReply.next;loadHistory('message='+historyReply.message+'&position='+n.position+'&offset='+n.offset);}
}
function status(){return healthProblem||problem||restartProblem||connectionProblem||(pending()?'This request is awaiting confirmation. Check again keeps the same message ID.':'Messages are saved locally before delivery.');}
function admitted(){return !!store&&!healthProblem&&!connectionProblem&&!restartProblem&&!data?.restart_required&&data?.everyday?.phase==='RUNNING'&&data?.members?.some(m=>m.id==='codex'&&m.available);}
export function messagingView(){return '<section class="am-panel" aria-label="Everyday workspace"><h2>Everyday workspace</h2><p>Send text to the connected Codex chat.</p><div class="am-monitor-wrap">'+alerts()+'</div><div class="am-history" aria-live="polite">'+history()+'</div>'+'<div class="am-history-controls">'+historyControls()+'</div><form id="am-compose"><label for="am-text">Your message</label><textarea id="am-text" rows="4" '+(pending()||sending?'disabled':'')+'>'+esc(draft())+'</textarea><div class="am-actions"><small>Enter to send · Shift+Enter for a new line · text up to 24 KB</small><button type="submit" '+(!admitted()||sending?'disabled':'')+'>'+(sending?'Saving…':pending()?'Check this request':'Send')+'</button></div></form><p class="am-status" role="'+(healthProblem||restartProblem||problem?'alert':'status')+'">'+esc(status())+'</p><button type="button" data-am-refresh>Refresh delivery</button></section>';}
function paint(){
 if(!host?.querySelector('#am-compose'))redraw();
 if(!host?.querySelector('#am-compose'))return;
 // Keep the actual textarea across ALL polls/history/send states, not just focus.
 const monitor=host.querySelector('.am-monitor-wrap');
 if(monitor){const open=monitor.querySelector('details')?.open;monitor.innerHTML=alerts();if(open&&monitor.querySelector('details'))monitor.querySelector('details').open=true;}
 const line=host.querySelector('.am-status');if(line){line.textContent=status();line.setAttribute('role',healthProblem||restartProblem||problem?'alert':'status');}
 const saved=captureMessagingScroll(),el=host.querySelector('.am-history');if(el)el.innerHTML=history();restoreMessagingScroll(saved);
 const controls=host.querySelector('.am-history-controls');if(controls)controls.innerHTML=historyControls();
 const text=host.querySelector('#am-text');
 if(text){if(text.value!==draft())text.value=draft();text.disabled=!!pending()||sending;}
 const button=host.querySelector('#am-compose button[type=submit]');
 if(button){button.disabled=!admitted()||sending;button.textContent=sending?'Saving…':pending()?'Check this request':'Send';}
}
async function refresh(){
 if(refreshing)return;refreshing=true;
 const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),2000);let polledProblem='';
 try{
  const response=await fetch('/api/messages',{cache:'no-store',signal:abort.signal}),v=await response.json();
  healthProblem=polledProblem=v.health?.state==='UNCLEAN'?(v.health.detail||'Paused: the workspace needs attention. Stop, then Review Start to inspect.'):'';
  restartProblem=typeof v.restart_required==='string'?v.restart_required:'';
  if(v.maintenance_worker?.attention_required)restartProblem ||= v.maintenance_worker.detail||v.maintenance_worker.reason||'Maintenance needs attention.';
  if(!response.ok||v.schema!=='ade-messages/1'||v.everyday?.schema!=='ade-everyday-ui/1'||v.everyday.recipient!==FIXED_RECIPIENT||v.everyday.text_only!==true||!Array.isArray(v.messages)||!Array.isArray(v.members))throw Error(v.error||'The Everyday workspace is unavailable.');
  if(scope&&scope!==v.everyday.draft_scope){restartProblem='The workspace changed. The previous draft and pending request were retained.';throw Error(restartProblem);}
  if(!store){const loaded=new PendingStore(v.everyday.draft_scope,globalThis.localStorage);scope=v.everyday.draft_scope;store=loaded;if(localDraft&&!store.value.draft&&!pending())store.draft(localDraft);}
  data=v;connectionProblem='';for(const m of v.messages)store.observed(m);
 }catch(e){connectionProblem=e.message;healthProblem=polledProblem||restartProblem||'Paused: workspace health could not be verified. Stop, then Review Start to inspect.';}
 finally{clearTimeout(timer);refreshing=false;paint();}
}
async function send(){
 if(sending||!admitted())return;
 const composer=host?.querySelector('#am-text'),returnTypingFocus=composer===document.activeElement;
 sending=true;problem='';
 try{
  // Storage confirmation happens BEFORE network I/O. No new UUID on retries.
  const request=store.begin(crypto.randomUUID());paint();
  const response=await fetch('/api/messages/send',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify(request)});
  const receipt=await response.json();
  if(response.ok&&receipt.state==='SAVED'&&receipt.id===request.id){store.accept(receipt);follow=true;}
  else{if(receipt.id===request.id)store.accept({...receipt,state:undefined});throw Error(receipt.error||'The save result is unconfirmed. Check this request again.');}
  await refresh();
 }catch(e){problem=e.message;}
 finally{
  sending=false;paint();
  const active=document.activeElement;
  if(returnTypingFocus&&composer?.isConnected&&!composer.disabled&&(!active||active===document.body||active===composer)){
   composer.focus({preventScroll:true});composer.setSelectionRange(composer.value.length,composer.value.length);
  }
 }
}
export async function startMessaging(root,render,active,renderPortrait=()=>{}){
 if(started)return;started=true;host=root;redraw=render;isActive=active;portrait=renderPortrait;
 root.addEventListener('input',e=>{if(e.target.id!=='am-text'||pending()||sending)return;localDraft=e.target.value;try{if(store)store.draft(localDraft);problem='';}catch{problem='The browser could not save your draft. Sending is paused.';store=null;paint();}});
 root.addEventListener('submit',e=>{if(e.target.id==='am-compose'){e.preventDefault();send();}});
 root.addEventListener('keydown',e=>{if(e.target.id==='am-text'&&e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&!e.repeat&&!e.ctrlKey&&!e.altKey&&!e.metaKey){e.preventDefault();send();}});
 root.addEventListener('click',e=>{historyClick(e);if(e.target.closest('[data-am-refresh]'))refresh();});
 await refresh();setInterval(()=>{if(isActive()&&!document.hidden)refresh();},2500);
}
