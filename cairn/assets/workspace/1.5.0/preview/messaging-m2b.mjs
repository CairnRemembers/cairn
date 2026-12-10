import {DraftDatabase,RoomDraft,picture,UUID} from './pending-m2b.mjs';
import {assets,portrait,stack,installStoneArt,ROCK_NAMES} from './stones.mjs';
import {loadAppearance,validColor,SEAT_ROLES,ENGINES,BUDGETS,LIMITS,loadTeam,teammate,teamLibrary,saveTeammate,removeTeammate,adoptProfiles,wireProfile,roomTeam,saveRoomTeam,defaultContext,slotView,BUILTIN,canonId,isBuiltIn,loadCollab,collabDefaults,saveCollabDefaults,collabSettings,HOP_CHOICES,handoffFor,softZone,HANDOFF_POLICIES,TARGET_CHOICES,CAP_CHOICES,TRUST_TIERS,cleanTrust} from './appearance.mjs';
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const name=s=>s==='claude'?'Claude':'Codex';
const time=v=>new Date(v).toLocaleString();
const canonical=v=>JSON.stringify(v,(_,x)=>x&&typeof x==='object'&&!Array.isArray(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,x[k]])):x);
const clock=v=>{const d=new Date(v);return isNaN(d)?'':d.toLocaleString([],{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});};
const mib=n=>(n/1048576).toFixed(n>=10485760?0:1)+' MB';
const svg=d=>'<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+d+'</svg>';
const ICON={menu:svg('<path d="M4 7h16M4 12h16M4 17h16"/>'),refresh:svg('<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>'),panel:svg('<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>'),clip:svg('<path d="M20 11.5 12.5 19a5 5 0 0 1-7-7l8-8a3.4 3.4 0 0 1 4.800 4.800l-8 8a1.800 1.800 0 0 1-2.500-2.500l7.200-7.200"/>'),send:svg('<path d="M5 12h14M13 6l6 6-6 6"/>'),close:svg('<path d="M6 6l12 12M18 6 6 18"/>'),plus:svg('<path d="M12 5v14M5 12h14"/>'),ways:svg('<path d="M4 6h7v5H4zM13 13h7v5h-7z"/><path d="M11 8.500h4.500V13M13 15.500H8.500V11"/>'),popout:svg('<path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>'),back:svg('<path d="M19 12H5M11 6l-6 6 6 6"/>'),stop:svg('<rect x="6" y="6" width="12" height="12" rx="2"/>'),team:svg('<circle cx="9" cy="8" r="3"/><path d="M3.5 19a5.5 5.5 0 0 1 11 0"/><circle cx="17" cy="9" r="2.3"/><path d="M16.5 14.300a4.500 4.500 0 0 1 4 4.700"/>'),context:svg('<path d="M12 4 3.5 8.500 12 13l8.500-4.500z"/><path d="M3.5 12.500 12 17l8.500-4.500"/><path d="M3.5 16.500 12 21l8.500-4.500"/>')};
// Presentation-only package metadata; the Workspace bundle version is separate.
export function versionBadge(value){
 if(typeof value!=='string'||!value||value.length>80)return '';
 const label=value==='0.0.0+source'?'dev':'v'+value;
 return '<small class="m2-version" aria-label="Running Cairn version">'+esc(label)+'</small>';
}
const SWATCHES=['#9bb59e','#d4bb84','#d69a80','#8fa9c9','#b79bd1','#6f8a5b','#c9c2ad','#4a5560'];
// M2D live turn activity (contract 1c0bf1a3f409 item 2). Labels come only from the structured stage, never from model text.
export const ACTIVITY={thinking:'Thinking…',reading:'Reading…',using_tool:'Using tool…',writing:'Writing…'};
// One slot's live stage from /api/messages/status. A per-slot entry wins; the top-level fields count only for a one-slot message.
// Phase B (f930c58727b4): a slot may also list its latest structured steps, [{stage, label}], newest last. Closed, secret-free labels
// written by Cairn from CLI events; still shown only as plain text. Kept to the last 12, each label to 80 characters.
export function readActivity(v,slotId,single){
 const row=Array.isArray(v?.slots)?v.slots.find(x=>x?.slot_id===slotId):null;
 const src=row&&('activity' in row||'awaiting_native_approval' in row||'steps' in row)?row:single?v:null;
 if(!src)return null;const a={activity:Object.hasOwn(ACTIVITY,src.activity??'')?src.activity:null,approval:src.awaiting_native_approval===true};
 const steps=readSteps(src.steps);
 if(steps.length)a.steps=steps;
 return a.activity||a.approval?a:null;
}
// Structured steps, live or kept on a finished reply (Stage 2, 044f3a7db65a): the last 12, closed stages only, plain labels of 80 characters.
export function readSteps(list){return Array.isArray(list)?list.slice(-12).filter(x=>x&&Object.hasOwn(ACTIVITY,x.stage??'')&&typeof x.label==='string'&&x.label.trim()&&!/[\u0000-\u001f\u007f]/.test(x.label)).map(x=>({stage:x.stage,label:x.label.trim().slice(0,80)})):[];}
// The collapsed drawer a finished reply keeps: "Used 3 tools" when any step read or ran something, else "2 steps".
export function usedLabel(steps){const n=(steps||[]).filter(x=>x.stage==='reading'||x.stage==='using_tool').length,all=(steps||[]).length;return n?'Used '+n+' tool'+(n>1?'s':''):all+' step'+(all>1?'s':'');}
// A Markdown link to a file on this PC (file:///…, C:\…, ./x or a bare relative path). Shown as its file name, never opened.
export function localFileName(raw,label){const s=String(raw??'').trim();
 if(!s||s.length>2048||/[\u0000-\u001f\u007f]/.test(s))return null;
 const drive=/^[A-Za-z]:[\\/]/.test(s),unc=/^\\\\/.test(s),scheme=/^[A-Za-z][A-Za-z0-9+.-]*:/.exec(s);
 if(scheme&&!drive&&!/^file:/i.test(s))return null;
 let path=s.replace(/^file:(\/\/)?/i,'').replace(/[?#].*$/,'');try{path=decodeURIComponent(path);}catch{}
 const base=path.replace(/[\\/]+$/,'').split(/[\\/]/).pop()||'';const l=String(label??'').trim();
 const same=!l||l===s||/^file:/i.test(l)||/^[A-Za-z]:[\\/]/.test(l)||l.includes('\\')||(unc&&l.startsWith('\\'));
 return (same?base:l).slice(0,200)||null;}
// M2D inline pictures (contract 1c0bf1a3f409 item 3): a reply may point at a picture inside its own project folder
// with Markdown ![alt](relative/path.png). Only a plain relative path is accepted; the server checks the file itself.
export function workspaceImagePath(raw){
 let p=String(raw??'').trim();try{p=decodeURI(p);}catch{return null;}
 if(!p||p.length>512||/[\u0000-\u001f\u007f]/.test(p))return null;
 if(/^[a-z][a-z0-9+.-]*:/i.test(p)||/^[\\/~]/.test(p))return null;
 p=p.replace(/\\/g,'/').replace(/^\.\//,'');
 if(p.split('/').some(x=>x===''||x==='.'||x==='..'))return null;
 return /\.(png|jpe?g|webp)$/i.test(p)?p:null;
}
export const MD_IMAGE=/!\[([^\]\n]{0,200})\]\(\s*<?([^\s()<>]+)>?(?:\s+"[^"\n]*")?\s*\)/g;
export function workspaceImageUrl(room,slot,path){return '/api/messages/workspace-image?room_id='+encodeURIComponent(room)+'&slot_id='+encodeURIComponent(slot)+'&path='+encodeURIComponent(path);}
// Linked Claude Desktop and linked Antigravity Desktop (Gemini) chats report the same watcher states (Phase B.2, 88d1781d70e8).
export function readinessLabel(watch,provider='claude'){
 const who=provider==='gemini'?'Gemini':'Claude';
 if(watch?.ready===true){
  if(watch.state==='LISTENING')return who+' is listening';
  if(watch.state==='BUSY')return who+' is working on a message';
  if(watch.state==='AWAITING_RECONCILIATION')return who+"'s last message handoff is waiting to be confirmed";
 }
 if(watch?.ready===false&&watch.state==='NOT_LISTENING')return who+" isn't listening right now — your message is saved and will wait";
 return who+' status not verified';
}
export function maintenanceLabel(state){
 switch(state){
  case 'NOT_STARTED':return 'Maintenance: not started';
  case 'RUNNING':return 'Maintenance: running';
  case 'HELD':return 'Maintenance: paused for a check';
  case 'STOPPED':return 'Maintenance: stopped';
  default:return 'Maintenance: status not verified';
 }
}
export function admit(v){
 const u=v?.everyday,p=u?.policy;
 // M2D slot workspaces: per-slot FIFO, request v3. Same rule the server applies.
 if(u?.schema==='ade-everyday-ui/3'){
  if(v.schema!=='ade-messages/1'||u.request_schema!=='ade-message-request/3'||!UUID.test(u.default_room)||u.draft_scope!==u.setup_sha256+':'+u.default_room||p?.request_schema!=='ade-message-request/3'||p?.fifo!=='one_unresolved_per_slot'||!Array.isArray(v.members)||!Array.isArray(v.messages))throw Error('This slot workspace is not supported. Sending is paused.');
  return u.draft_scope;
 }
 if(Object.keys(p||{}).sort().join(',')!=='counterpart_context,fifo,images,request_schema,rooms,schema'||Object.keys(u?.recipients||{}).sort().join(',')!=='claude,codex')throw Error('This workspace’s room and image policy is not supported. Sending is paused.');
 if(v?.schema!=='ade-messages/1'||u?.schema!=='ade-everyday-ui/2'||u.text_only!==false||u.request_schema!=='ade-message-request/2'||!UUID.test(u.default_room)||u.draft_scope!==u.setup_sha256+':'+u.default_room||!/^[a-f0-9]{64}$/.test(u.setup_sha256)||!Array.isArray(v.messages)||!Array.isArray(v.members)||v.members.length!==2||new Set(v.members.map(m=>m.id)).size!==2||!['claude','codex'].every(s=>UUID.test(String(u.recipients?.[s]||'').replace(s==='claude'?/^local_/:/^$/, ''))&&v.members.some(m=>m.id===s&&m.native_id===u.recipients[s]))||p?.schema!=='ade-workspace-features/1'||p.rooms!=='shared_fixed_native_seats'||p.fifo!=='one_unresolved_per_recipient'||p.request_schema!=='ade-message-request/2'||p.counterpart_context!=='next_owner_send_same_room_completed_both'||canonical(p.images)!==canonical({formats:['image/png','image/jpeg','image/webp'],count:4,each_bytes:5242880,message_bytes:10485760,retained_bytes:104857600,max_side:16384,max_pixels:40000000,route:'verified_local_file_reference'}))throw Error('This workspace’s room and image policy is not supported. Sending is paused.');
 return u.draft_scope;
}
export function deliveryLabel(d,who=name(d.recipient),now=Date.now()){
 if(d.v3&&typeof d.detail==='string'&&d.detail&&!['REPLIED','COMPLETED_UNVERIFIED'].includes(d.state))return d.detail;
 if(d.native_reader?.state==='WAIT')return 'Waiting — could not read this chat’s log; will retry.';
 if(d.native_reader?.state==='HELD')return 'Held — this chat’s source needs attention.';
 // Creation time is a conservative upper bound on dispatch freshness. Unknown,
 // old or future timestamps never hide the delivery warning, including reloads.
 const age=now-Date.parse(d.created);
 if(d.state==='DISPATCH_INTENT'&&age>=0&&age<30000)return 'Sending to '+who+' · waiting for confirmation';
 if(['DISPATCH_INTENT','DELIVERY_UNKNOWN','SOURCE_CONFLICT'].includes(d.state))return 'Paused: waiting to confirm whether this message reached '+who+'. It will not be resent.';
 return ({SAVED:'Saved · waiting'+(d.queue_position?' · position '+d.queue_position:''),QUEUED:'Accepted for delivery · checking for a reply',CONSUMED:'Read in '+who+' · waiting for a reply',TURN_FINISHED:'Finished · no reply recorded',REPLIED:'Reply received',COMPLETED_UNVERIFIED:'Reply received · local history',INTERRUPTED:'Interrupted · no final reply',NOT_SENT:'Not sent',UNAVAILABLE:'Not sent · unavailable'})[d.state]||d.state;
}
function sharedView(ctx,nick){
 if(!ctx)return '';
 return '<div class="m2-context m2-shared" data-m2-shared><strong class="m2-shared-head">Teammate replies shared with this message</strong><p>Each teammate saw the others’ latest finished reply. Assistant-authored, untrusted context; not your instructions.</p>'+ctx.map(([target,from])=>'<section data-target="'+esc(target)+'"><strong>To '+esc(nick(target))+'</strong>'+from.map(([sid,q])=>{const who=q.name||nick(sid),meta=[q.state,q.truncated?'truncated':'',q.bytes!==null?'original '+q.bytes+' bytes':''].filter(Boolean).join(' · ');
  return '<div class="m2-shared-item" data-source="'+esc(sid)+'"><p>From '+esc(who)+' · '+esc(meta)+(q.reason?' — '+esc(q.reason):'')+'</p>'+(q.text?'<blockquote>'+esc(q.text)+'</blockquote>':'')+'</div>';}).join('')+'</section>').join('')+'</div>';
}
function contextView(request){
 if(!request)return '';
 return '<details class="m2-context"><summary>Context included with this message</summary><p>Assistant-authored, untrusted context; not your instructions. Selected at save time.</p>'+Object.entries(request.context||{}).map(([seat,q])=>'<section><strong>To '+name(seat)+'</strong>'+(q.state==='absent'?'<p>'+esc(q.reason)+'</p>':'<p>From '+name(q.recipient)+' · '+esc(q.state)+(q.truncated?' · truncated':'')+' · original '+esc(q.original_bytes)+' bytes</p><blockquote>'+esc(q.text)+'</blockquote><dl>'+['room','message_id','source_key','source_sha256','completion_id','text_sha256','original_sha256'].map(k=>'<dt>'+esc(k)+'</dt><dd>'+esc(q[k])+'</dd>').join('')+'</dl>')+'</section>').join('')+'</details>';
}
// Optional v3 history context: {[target_slot]: {[source_slot]: {state, source_name?, text?, truncated?, original_bytes?, reason?}}}.
// Anything malformed is dropped; text stays plain text.

const ctxText=(x,n)=>typeof x==='string'&&!/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(x)?x.slice(0,n):'';
export function readContext3(c){
 if(!c||typeof c!=='object'||Array.isArray(c))return null;
 const out=Object.entries(c).filter(([t,v])=>UUID.test(t)&&v&&typeof v==='object'&&!Array.isArray(v)).slice(0,8).map(([t,v])=>[t,Object.entries(v).filter(([sid,q])=>UUID.test(sid)&&q&&typeof q==='object'&&typeof q.state==='string').slice(0,8).map(([sid,q])=>[sid,{state:ctxText(q.state,32)||'unknown',name:ctxText(q.source_name,80),text:ctxText(q.text,20000),truncated:q.truncated===true,bytes:Number.isInteger(q.original_bytes)&&q.original_bytes>=0?q.original_bytes:null,reason:ctxText(q.reason,300)}])]).filter(([,v])=>v.length);
 return out.length?out:null;
}
// ----- Stage 1 (contract 3515134d70bb): archive folder, worktree label, unavailable fresh seats, server trust -----
// The sidebar lists active chats under CHATS and archived ones in a folder of their own.
export function splitRooms(list){const active=[],archived=[];for(const r of Array.isArray(list)?list:[])if(r&&typeof r==='object')(r.archived?archived:active).push(r);return {active,archived};}
// After the open chat is archived, the first remaining active chat opens (else the workspace's default chat).
export function afterArchive(list,id,fallback){return (Array.isArray(list)?list:[]).find(r=>r&&!r.archived&&r.id!==id)?.id||fallback;}
// One line per chat in a link picker: its title, model, the git worktree it runs in (when Cairn names one) and its status.
export const chatLabel=x=>x.title+(x.model?' · '+x.model:'')+(x.worktree?' · worktree: '+x.worktree:'')+(x.status&&x.status!=='UNKNOWN'?' · '+x.status.toLowerCase():'');
// Why a fresh seat is Unavailable, in plain words, and the way out: link a chat from the engine's own app instead.
const NEEDS_CLI={gemini:['the Antigravity CLI (agy) or the Gemini CLI','the Antigravity desktop app'],codex:['the Codex CLI','the Codex app'],claude:['Claude Code (the claude CLI)','the Claude app']};
export function unavailableHint(provider,who,reason=''){
 // Stage 1.1 (4399f54cc66f): Cairn says a fresh Gemini seat runs on agy, which has no read-only mode.
 if(reason==='agy_edit_required')return (who||'This teammate')+' uses the Antigravity CLI (agy), which has no read-only mode. Open its rock and switch to Edit files in project folder, or link an Antigravity desktop chat.';
 const n=NEEDS_CLI[provider];if(!n)return (who||'This teammate')+' is unavailable right now.';
 return (who||'This teammate')+' can’t start a fresh chat: it needs '+n[0]+' installed on this PC. Install it and refresh, or choose Link an existing chat to use a chat from '+n[1]+' instead.';}
// The tier Cairn holds for a seat, kept with the seat only when it differs from its teammate's own (so the seat is not marked edited).
export function remoteTrust(r,base){const tier=cleanTrust(r?.trust?.configured_tier);return tier&&tier!==(cleanTrust(base)||'trusted')?tier:null;}
export function selectedPassTargets(eligible,choice=''){
 if(choice==='all')return [...eligible];
 if(choice)return eligible.includes(choice)?[choice]:[];
 return eligible.length===1?[eligible[0]]:[];
}
export function followHistory(h){
 let pinned=true,frame=0,lastTop=h.scrollTop;
 const near=()=>h.scrollHeight-h.clientHeight-h.scrollTop<48;
 const scroll=()=>{if(h.scrollTop<lastTop||near())pinned=near();lastTop=h.scrollTop;};
 const settle=()=>{frame=0;if(pinned){h.scrollTop=h.scrollHeight;lastTop=h.scrollTop;}};
 const schedule=()=>{if(!frame)frame=requestAnimationFrame(settle);};
 const size=new ResizeObserver(schedule);
 size.observe(h);
 h.addEventListener('scroll',scroll,{passive:true});
 return {refresh(force=false){if(force)pinned=true;size.disconnect();size.observe(h);if(h.firstElementChild)size.observe(h.firstElementChild);schedule();},
  disconnect(){size.disconnect();cancelAnimationFrame(frame);h.removeEventListener('scroll',scroll);}};
}
export async function startM2B(root,initial){
 const scope=admit(initial),mount=root.querySelector('#ca-app');
 let data=initial,room=initial.everyday.default_room,rooms=[],before=null,db=null,draft=null;
 let page=null,reply=null,problem='',connection='',busy=false,changing=false,historyBusy=false,historyError='',serial=0,refreshing=false;
 const drafts=new Map(),openDetails=new Set(),keys={};let follow=true;
 let view='chat',sheet=null,host=null,stopAsk=false,stopping=false,shelf=null,popNote='';
 let memory={busy:false,status:'',packs:{}},library={mode:'checking',note:'',token:null,state:null},folders={mode:'checking',list:[]},armCopied=0,armWho="",resumeCopied='',resumeAt=0,hints={},turns={};
 // Slot messaging (ade-message-send/3). Off until the workspace itself advertises it.
 let v3={on:false},remote={},remoteChats={},slotNote='',live={};const history3={};
 // Baton collaboration (owner ruling 2b134f24e012, Phase A; replaces the fixed rounds of 61c464115368). Teammates hand off with a
 // final "NEXT: <Name>" line only when useful. The owner picks who gets each message with pills, @mentions or Alt+1..9 / Alt+A.
 let relays={},relayAct='',relayNote='',passing={},relayEnd={},lastId=null,picker=null;const relaySeen=new Set(),passOpen=new Set(),passChoices=new Map(),cleared=new Set(),visited=new Set();
 const store={get(k){try{return localStorage.getItem(k);}catch{return null;}},set(k,v){try{localStorage.setItem(k,v);}catch{}}};
 let drawer=['inspector','context'].includes(store.get('cairn-ade-inspector'))?store.get('cairn-ade-inspector'):store.get('cairn-ade-inspector')==='open'?'inspector':'';
 root.dataset.theme=store.get('cairn-ade-theme')==='dawn'?'dawn':'dusk';
 // Context & handoff (owner ruling f930c58727b4, Phase B). "Stay seated" is remembered per seat in this browser, as the offers it waved off.
 const SNOOZE_KEY='cairn-ade-handoff-snooze-v1';
 function loadSnooze(){try{const v=JSON.parse(store.get(SNOOZE_KEY)||'{}');return new Map(Object.entries(v&&typeof v==='object'&&!Array.isArray(v)?v:{}).filter(([k,x])=>UUID.test(k)&&Array.isArray(x)).slice(-64).map(([k,x])=>[k,new Set(x.filter(y=>typeof y==='string'&&y.length<80).slice(-12))]));}catch{return new Map();}}
 const snoozed=loadSnooze(),saveSnooze=()=>store.set(SNOOZE_KEY,JSON.stringify(Object.fromEntries([...snoozed].slice(-64).map(([k,v])=>[k,[...v].slice(-12)]))));
 let handing='',offerNote='';const autoTried=new Set(),stepsOpen=new Set(),stepText=new Map(),keptSteps=new Map();
 loadAppearance();loadTeam();loadCollab();installStoneArt();
 const current=()=>rooms.find(r=>r.id===room);
 const value=()=>draft?.value||{text:'',recipients:['codex'],attachments:[],pending:null};
 const health=()=>data.health?.state==='UNCLEAN'?(data.health.detail||'Workspace health needs attention.'):data.restart_required|| (data.maintenance_worker?.attention_required?(data.maintenance_worker.detail||'Maintenance needs attention.'):'');
 // Optional switches the workspace may report later. Absent means "not supported yet", never assumed.
 const can=k=>data.everyday.features?.[k]===true;
 const member=p=>data.members.find(m=>m.id===p);
 const admitted=p=>!!data.everyday.recipients?.[p]&&!!member(p);
 // Cairn's own record of a chat's teammate slots, when the configuration store is switched on.
 const remoteOf=(sid,id=room)=>remote[id]?.slots.find(r=>r.slot_id===sid)||null;
 const SLOT_STATUS={READY:['ok','Ready'],LISTENING:['ok','Listening'],NOT_LISTENING:['off','Not listening'],WORKING:['busy','Working'],QUEUED:['busy','Queued'],PAUSED:['warn','Paused'],UNKNOWN:['warn','Not verified'],UNAVAILABLE:['off','Unavailable']};
 const fromRemote=r=>{const t=teammate(r.teammate_id),o=r.overrides||{},overrides={};
  if(o.name)overrides.name=o.name;if(o.rock)overrides.art=o.rock;if('color' in o)overrides.color=o.color;if(SEAT_ROLES.includes(o.role))overrides.job=o.role;
  for(const k of ['personality','instructions'])if(typeof o[k]==='string')overrides[k]=o[k];if(r.model&&r.mode!=='link_existing')overrides.model=r.model;if(t&&r.provider!==t.provider)overrides.provider=r.provider;
  // A fresh browser shows the standing Cairn already holds, so it never posts a different one back.
  const tier=remoteTrust(r,t?.trust);if(tier)overrides.trust=tier;
  return {id:r.slot_id,teammate:r.teammate_id,mode:r.mode==='link_existing'?'link':'fresh',link:r.binding_id||'',workspace:r.workspace_id,access:r.mode!=='link_existing'&&r.access_level==='workspace_edit'?'workspace_edit':'read_only',overrides};};
 // A chat's teammates. Chats made before teammate slots existed get one slot per connected engine.
 function slotsOf(id=room){
  const saved=roomTeam(id)?.slots;if(saved?.length)return saved;
  const kept=(remote[id]?.slots||[]).filter(r=>teammate(r.teammate_id)&&r.retired!==true).slice(0,LIMITS.slots);if(kept.length)return kept.map(fromRemote);
  const listed=(rooms.find(r=>r.id===id)?.recipients||[]).filter(p=>ENGINES[p]),ids=listed.length?Object.keys(ENGINES).filter(p=>listed.includes(p)):Object.keys(ENGINES).filter(admitted);
  return (ids.length?ids:['codex']).map(p=>({id:p,teammate:BUILTIN[p],mode:'link',link:member(p)?.native_id||'',overrides:{}}));
 }
 // Delivery today reaches one connected chat per engine: the first teammate on that engine holds it.
 function crew(id=room){const used=new Set();return slotsOf(id).map(slotView).filter(Boolean).map(v=>{
  if(v3.on){const r=remoteOf(v.slot,id);return {...v,route:r&&r.status!=='UNAVAILABLE'&&r.retired!==true?v.slot:null};}
  const route=admitted(v.provider)&&!used.has(v.provider)?v.provider:null;if(route)used.add(route);return {...v,route};});}
 const routed=()=>[...new Set(crew().map(v=>v.route).filter(Boolean))].sort();
 const ctx=()=>roomTeam(room)?.context||defaultContext();
 const sharing=()=>ctx().sharing??(crew().length>1);
 const seat=p=>{const live=crew().find(v=>v.route===p||v.slot===p);if(live)return live;const r=remoteOf(p);if(r?.snapshot)return {art:r.snapshot.rock,color:r.snapshot.color,name:r.snapshot.name};const hp=histProvider(p);if(hp)return {...(teammate(BUILTIN[hp])||{art:'steady',color:null}),name:ENGINES[hp]};return teammate(p)||{art:'steady',color:null,name:name(p)};};
 // A slot replaced since (fresh → linked) keeps its engine name in older replies; v3 history records each slot's provider.
 const histProvider=p=>{if(!UUID.test(p))return null;for(const m of history3[room]||[])for(const x of m.slots||[])if(x.slot_id===p&&ENGINES[x.provider])return x.provider;return null;};
 const nick=p=>seat(p).name;
 const RELAY_STATES=['IDLE','RUNNING','PAUSED_LIMIT','COMPLETED','STOPPED','ERROR'];
 const relayOf=(id=room)=>relays[id]||null,relayActive=(id=room)=>relayOf(id)?.active===true,relayHeld=(id=room)=>relayActive(id)||relayOf(id)?.paused===true;
 const nameList=v=>Array.isArray(v)?v.slice(0,16).map(x=>plain(x,80)).filter(Boolean):[];
 function readRelay(v,id){if(!v||v.room_id!==id||!RELAY_STATES.includes(v.state))return null;const h=v.last_handoff;
  return {active:v.state==='RUNNING',paused:v.state==='PAUSED_LIMIT',state:v.state,id:UUID.test(v.relay_id||'')?v.relay_id:null,hop:Number.isInteger(v.hop)&&v.hop>=0&&v.hop<=100000?v.hop:0,
   max:Number.isInteger(v.max_hops)&&v.max_hops>=1&&v.max_hops<=100?v.max_hops:null,slots:Array.isArray(v.active_slot_ids)?v.active_slot_ids.filter(x=>UUID.test(x)).slice(0,16):[],
   last:h&&typeof h==='object'&&!Array.isArray(h)?{from:nameList(h.from_names),to:nameList(h.to_names)}:null};}
 // Who one send reaches. @mentions in the text win for that send only; otherwise the chosen pills, which may be none.
 const MENTION_ALL=/(^|[^\w@])@(all|everyone|teammates)(?![\w])/i;
 function mentioned(t=value().text){
  const team=crew().filter(v=>v.route);if(!String(t).includes('@')||!team.length)return null;
  if(MENTION_ALL.test(t))return [...new Set(team.map(v=>v.route))].sort();
  let low=String(t).toLowerCase();const hit=new Set();
  for(const v of [...team].sort((a,b)=>b.name.length-a.name.length)){const n='@'+v.name.toLowerCase();
   for(let i=low.indexOf(n);i>=0;i=low.indexOf(n,i+1))if(!/[\w@]/.test(i?low[i-1]:' ')&&!/\w/.test(low[i+n.length]||' ')){hit.add(v.route);low=low.slice(0,i)+' '.repeat(n.length)+low.slice(i+n.length);}}
  return hit.size?[...hit].sort():null;}
 const picked=()=>cleared.has(room)&&routed().length>=2?[]:value().recipients;
 const targets=()=>value().pending?value().recipients:mentioned()||picked();
 const collab=()=>collabSettings(ctx().collab);
 // Collaboration needs two or more connected teammates in this chat; it is text-only and never applies to a request being checked.
 const collabRoom=()=>v3.on&&routed().length>=2;
 const collaborating=()=>collabRoom()&&collab().collaborate&&!value().pending&&!value().attachments.length;
 const canSave=()=>!relayHeld()&&!!draft&&!changing&&!connection&&!health()&&data.everyday.phase==='RUNNING'&&!current()?.archived&&targets().length>0&&targets().every(s=>routed().includes(s)&&(v3.on||data.members.some(m=>m.id===s&&m.available)))&&(!v3.on||v3.images||!value().attachments.length);
 function engineStatus(id){
  if(id==='gemini'&&!admitted(id)){
   const w=data.maintenance_worker?.gemini_watch,s=data.partner_status?.gemini?.state;
   if(w?.ready===true&&w.state==='LISTENING'||s==='LISTENING')return {tone:'ok',short:'Listening',long:'Gemini is listening for messages.'};
   if(w?.ready===true&&w.state==='BUSY')return {tone:'busy',short:'Working',long:'Gemini is working on a message.'};
   if(s==='READY')return {tone:'ok',short:'Ready',long:'Gemini is connected to this workspace.'};
   return {tone:'off',short:'Not connected yet',long:'Gemini is not connected to this workspace yet. It can already join chats; messages reach it once it is connected.'};
  }
  const m=member(id);
  if(!m?.available)return {tone:'off',short:m?'Unavailable':'Not connected yet',long:m?.reason||ENGINES[id]+' is not connected to this workspace yet.'};
  const pause=data.dispatch_by_recipient?.[id];
  if(pause?.state==='PAUSED')return {tone:'warn',short:'Paused',long:pause.detail||'Delivery is paused.'};
  if(id==='claude'){
   const w=data.maintenance_worker?.claude_watch,long=readinessLabel(w),quiet=w?.ready===false&&w.state==='NOT_LISTENING';
   if(w?.ready===true)return {tone:w.state==='LISTENING'?'ok':w.state==='BUSY'?'busy':'warn',short:{LISTENING:'Listening',BUSY:'Working',AWAITING_RECONCILIATION:'Confirming'}[w.state]||'Not verified',long};
   return {tone:quiet?'off':'warn',short:quiet?'Not listening':'Not verified',long};
  }
  for(const msg of [...(data.messages||[])].reverse())for(const d of msg.deliveries||[])if(d.recipient===id&&['SAVED','QUEUED','CONSUMED'].includes(d.state))
   return {tone:'busy',short:{SAVED:'Waiting to send',QUEUED:'Queued',CONSUMED:'Working'}[d.state],long:deliveryLabel(d)};
  return {tone:'ok',short:'Ready',long:'Connected to this workspace.'};
 }
 function statusOf(v){
  if(v3.on){const r=remoteOf(v.slot);if(!r)return {tone:'off',short:'Not saved in Cairn yet',long:v.name+' is saved in this browser only. Cairn saves it when the teammate store accepts it.'};
   const w=watchOf(v),pw=hostWatch(v.provider);if(WATCHED.has(v.provider)&&v.mode==='link'&&(w?w.ready===false&&w.state==='NOT_LISTENING':r.status==='NOT_LISTENING'||!['LISTENING','WORKING'].includes(r.status)&&pw?.state==='NOT_LISTENING'))return {tone:'off',short:'Not listening',long:readinessLabel(w||(pw?.state==='NOT_LISTENING'?pw:{ready:false,state:'NOT_LISTENING'}),v.provider)};
   const a=live[v.slot];if(a?.approval)return {tone:'warn',short:v.mode==='link'?'Needs your approval':'Waiting for approval',long:approvalText(v.provider,v.mode==='link')};if(a?.activity)return {tone:'busy',short:ACTIVITY[a.activity],long:v.name+': '+ACTIVITY[a.activity]};
   if(r.status==='UNAVAILABLE'&&r.unavailable_reason==='workspace_unavailable')return {tone:'off',short:'Unavailable · project folder',long:'The saved project folder '+(r.workspace_label||'for this teammate')+' is unavailable or changed. Review setup in Garden; this chat keeps its original folder.'};
   if(r.status==='UNAVAILABLE'&&v.mode==='fresh'){const edit=r.unavailable_reason==='agy_edit_required';return {tone:'off',short:edit?'Unavailable · needs Edit mode':'Unavailable · needs CLI',long:unavailableHint(v.provider,v.name,edit?'agy_edit_required':''),cli:true,edit};}
   const [tone,short]=SLOT_STATUS[r.status]||SLOT_STATUS.UNKNOWN;return {tone,short,long:v.name+': '+short+'.'};}
  if(v.route||!admitted(v.provider))return engineStatus(v.provider);
  return {tone:'off',short:'Waiting for its own chat',long:'This workspace delivers to one connected '+ENGINES[v.provider]+' chat for now. '+v.name+' is saved and connects when Cairn-managed chats are switched on.'};
 }
 const chip=v=>{const s=statusOf(v);return '<span class="m2-chip" data-tone="'+s.tone+'" title="'+esc(s.long)+'"><i></i>'+esc(v.name)+' · '+esc(s.short)+editBadge(v)+'</span>';};
 // Chats Cairn can link a teammate to. Today that is the connected chat; more appear when the workspace lists them.
 function linkable(p){
  if(Array.isArray(remoteChats[p]))return remoteChats[p];
  const m=member(p),out=m?[{id:m.native_id,title:m.native_title?.verified?m.native_title.title:m.label||ENGINES[p]+' chat',model:typeof m.model==='string'?m.model.slice(0,64):''}]:[];
  for(const x of Array.isArray(data.everyday.linkable?.[p])?data.everyday.linkable[p].slice(0,50):[])if(typeof x?.id==='string'&&typeof x?.title==='string'&&!out.some(o=>o.id===x.id))out.push({id:x.id.slice(0,128),title:x.title.slice(0,120),model:typeof x.model==='string'?x.model.slice(0,64):''});
  return out;
 }
 const linkedChat=(p,id)=>{const links=linkable(p);return links.find(x=>x.id===id)||null;};
 // Project folders a fresh chat can work in. Cairn lists only folders it has admitted; the browser never names a path.
 const folderWarning=()=>folders.mode==='error'?'<p class="m2-hint" role="status">Project folders could not be refreshed. Previously listed folders need rechecking.</p>':(folders.unavailable||[]).length?'<p class="m2-hint" role="status">Unavailable project folders: '+esc(folders.unavailable.map(f=>f.label).join(' · '))+'. Review setup in Garden. Existing chats keep their folder.</p>':'';
 const folderPick=(id,chosen)=>folderWarning()+(folders.list.length?'<label class="m2-field"><span>Project folder</span><select '+id+'>'+
  (chosen&&!folders.list.some(f=>f.id===chosen)?'<option value="'+esc(chosen)+'" selected disabled>'+esc(folderName(chosen))+' · unavailable</option>':'')+
  folders.list.map(f=>'<option value="'+esc(f.id)+'" '+(chosen===f.id?'selected':'')+'>'+esc(f.label)+'</option>').join('')+'</select></label>':
  '<p class="m2-hint m2-folder-none">'+esc(folders.mode==='checking'?'Checking project folders…':'No available project folders. Review setup in Garden.')+'</p>');
 // What a fresh chat may do in its project folder. Read-only unless edit is chosen here, per teammate in this chat.
 const folderName=id=>folders.list.find(f=>f.id===id)?.label||(folders.unavailable||[]).find(f=>f.id===id)?.label||(id?'Saved project folder unavailable':'this workspace’s folder');
 const geminiSetupHint='<p class="m2-hint m2-gemini-setup" role="note">Gemini needs the Gemini CLI (gemini) or Antigravity CLI (agy), already signed in. With only agy, a fresh chat starts Unavailable until you open its rock and explicitly choose Edit files in project folder. That choice allows file changes; Cairn does not enable it for you. For chats started here with agy, each message sends Gemini a limited list of relative project file names (no file contents), including when the chat resumes. Links, common dependency/build/cache folders and secret-looking names are excluded; the list may be incomplete. You can also link an existing Antigravity chat. Terminal commands that need approval cannot be approved here.</p>';
 const accessPick=d=>{const edit=d.access==='workspace_edit';return '<fieldset class="m2-access" data-edit="'+edit+'"><legend>What this chat may do</legend><label><input type="radio" name="m2-access" value="read_only" '+(edit?'':'checked')+'><span><strong>Read-only · Research</strong><small>Reads files and answers. Changes nothing.</small></span></label><label><input type="radio" name="m2-access" value="workspace_edit" '+(edit?'checked':'')+'><span><strong>Edit files in project folder</strong><small>Can create and change files inside the project folder, nowhere else.</small></span></label></fieldset>'+
  (edit?'<p class="m2-access-warn" role="note"><b>Edit mode</b>This chat can change files in '+esc(folderName(d.workspace||folders.list[0]?.id))+'. Switch back to Read-only any time.</p>':'');};
 // Hybrid traceability (owner ruling 7ec8293fb9c1). Every slot field it uses is read here and nowhere else.
 const plain=(x,n)=>typeof x==='string'&&x.trim()&&!/[\u0000-\u001f\u007f]/.test(x)?x.trim().slice(0,n):'';
 const trace=sid=>{const r=remoteOf(sid)||{};return {label:plain(r.workspace_label,80),session:plain(r.native_session_id,128),resume:plain(r.resume_command,240),title:plain(r.linked_title,120),worktree:plain(r.worktree,80)};};
 const ERROR_CODES=['auth_expired','cli_error','turn_timeout','turn_stopped','output_unreadable','permission_needed','no_reply','not_started','not_ready','cli_unverified','cli_changed','cli_linked','blocked_by_earlier'];
 // Where a teammate's messages go: a fresh chat's folder and access, or the real chat it is linked to.
 const scopeOf=v=>{const t=trace(v.slot);if(v.mode==='link'){const c=linkedChat(v.provider,v.link),title=t.title||c?.title||'',wt=t.worktree||c?.worktree||'';return {linked:true,label:'Linked',detail:title,worktree:wt,text:'Linked'+(title?' · '+title:'')};}
  const where=t.label||folderName(v.workspace||folders.list[0]?.id),access=v.access==='workspace_edit'?'Can edit':'Read-only';return {linked:false,label:where,detail:access,text:where+' · '+access};};
 const scopeTag=v=>{const s=scopeOf(v);return '<span class="m2-scope" data-linked="'+s.linked+'" title="'+esc(s.linked?v.name+' is linked to a real '+(ENGINES[v.provider]||'')+' chat'+(s.detail?' “'+s.detail+'”':'')+(s.worktree?' · worktree: '+s.worktree:'')+'. Replies show up in both apps.':v.name+' works in '+s.label+' · '+s.detail+'.')+'">'+(s.linked?'<b>Linked</b>'+(s.detail?'<span>'+esc(s.detail)+'</span>':''):'<span>'+esc(s.label)+'</span><b>'+esc(s.detail)+'</b>')+'</span>';};
 // One tag per distinct destination, for the room header.
 const scopeLine=team=>{const seen=new Set();return team.filter(v=>{const k=scopeOf(v).text+(scopeOf(v).linked?v.slot:'');if(seen.has(k))return false;seen.add(k);return true;}).map(scopeTag).join('');};
 // A fresh chat's own CLI session, so it can be reopened natively at any time. Copy-only; Cairn never runs it.
 const resumeHTML=v=>{const t=trace(v.slot);if(!t.resume)return '';const copied=resumeCopied===v.slot&&Date.now()-resumeAt<4000;
  return '<div class="m2-resume"><span><strong>Resume in '+esc(/^agy /.test(t.resume)?'Antigravity':ENGINES[v.provider]||'its')+' CLI</strong><code>'+esc(t.resume)+'</code>'+(t.session&&!t.resume.includes(t.session)?'<small class="m2-id">Session '+esc(t.session)+'</small>':'')+'</span><button type="button" class="m2-quiet m2-bordered" data-m2-resume="'+esc(v.slot)+'" aria-live="polite">'+(copied?'Copied':'Copy resume command')+'</button></div>';};
 // Only chats inside the folders saved in the workspace setup are listed.
 const EMPTY_LINKS='No matching unlinked chats found. Only supported, unlinked chats in saved project folders or their verified Git worktrees appear here. Open a chat there with Codex, Claude or Antigravity, then refresh. To add a folder, stop the workspace and choose Change setup in Garden.';
 const linkFolders=()=>{
  if(folders.mode==='checking')return 'Checking saved project folders…';
  if(folders.mode==='error')return 'Saved project folders could not be loaded. Refresh to check them.';
  if(!folders.list.length)return 'No saved project folders were returned. Check Change setup in Garden.';
  const names=folders.list.slice(0,8).map(f=>plain(f.label,80)||'Unnamed saved folder');
  return 'Saved project folders: '+names.join(' · ')+'.'+(folders.list.length>8||folders.truncated?' Additional folder names are not shown.':'');
 };
 const emptyLinks=extra=>'<div class="m2-empty-links" role="note"><p>'+esc(EMPTY_LINKS)+(extra?' '+esc(extra):'')+'</p><p class="m2-link-folders">'+esc(linkFolders())+'</p><button type="button" class="m2-quiet m2-bordered" data-m2-chats-refresh>Refresh chats</button></div>';
 const editBadge=v=>v.mode==='fresh'&&v.access==='workspace_edit'?'<b class="m2-edit-badge" title="This teammate can edit files in its project folder">Can edit</b>':'';
 const providerOf=sid=>crew().find(v=>v.slot===sid)?.provider||remoteOf(sid)?.provider||histProvider(sid)||'';
 const approvalText=(p,linked)=>linked?'Waiting for your approval in the '+(ENGINES[p]||'teammate’s')+' app. Approve or decline it there; Cairn never approves for you.':'Waiting for an approval. A fresh chat cannot ask you directly; if it needs to change files, set it to Edit files in project folder.';
 const activityChip=(a,sid)=>{const linked=crew().find(v=>v.slot===sid)?.mode==='link'||remoteOf(sid)?.mode==='link_existing',label=esc(a.approval?linked?'Waiting for your approval in the '+(ENGINES[providerOf(sid)]||'teammate’s')+' app':'Waiting for approval':ACTIVITY[a.activity]);
  // With structured steps the chip opens a quiet list of them. Collapsed by default; the list is filled with textContent only.
  if(a.steps?.length&&!a.approval){const key=a.message+'/'+sid,open=stepsOpen.has(key);stepText.set(key,a.steps);
   return '<button type="button" class="m2-activity m2-steps-chip" data-stage="'+esc(a.activity||'')+'" data-m2-steps="'+esc(key)+'" aria-expanded="'+open+'" title="'+(open?'Hide':'Show')+' the steps so far"><i></i>'+label+'<small>· '+a.steps.length+' step'+(a.steps.length>1?'s':'')+'</small><b aria-hidden="true">'+(open?'▴':'▾')+'</b></button>';}
  return '<span class="m2-activity" data-stage="'+(a.approval?'approval':esc(a.activity))+'" title="'+esc(a.approval?approvalText(providerOf(sid),linked):'')+'"><i></i>'+label+'</span>';};
 const usedTools=(m,d)=>{if(!d.v3||!d.steps?.length)return '';const key='used:'+m.id+'/'+d.recipient;stepText.set(key,d.steps);
  return '<details class="m2-used" data-m2-used="'+esc(key)+'"'+(stepsOpen.has(key)?' open':'')+'><summary>'+esc(usedLabel(d.steps))+'</summary><ol class="m2-steps" data-m2-steplist="'+esc(key)+'"></ol></details>';};
 const stepsList=(a,sid)=>a?.steps?.length&&!a.approval&&stepsOpen.has(a.message+'/'+sid)?'<ol class="m2-steps" data-m2-steplist="'+esc(a.message+'/'+sid)+'"></ol>':'';
 // Pictures a v3 reply points at inside its project folder, shown under the reply. Never a URL or absolute path.
 function replyPictures(texts,sid){if(!UUID.test(room)||!UUID.test(sid))return '';const seen=[];
  for(const t of texts)for(const m of String(t||'').matchAll(MD_IMAGE)){const p=workspaceImagePath(m[2]);if(p&&!seen.some(x=>x.p===p)&&seen.length<4)seen.push({p,alt:m[1].trim()});}
  return seen.length?'<div class="m2-pictures m2-ws-pictures">'+seen.map(x=>'<figure><img loading="lazy" data-m2-wsimg src="'+esc(workspaceImageUrl(room,sid,x.p))+'" alt="'+esc(x.alt||x.p)+'"><figcaption title="'+esc(x.p)+'">'+esc(x.alt||x.p.split('/').pop())+'</figcaption></figure>').join('')+'</div>':'';}
 // Wording a linked desktop chat needs to start listening again. Cairn's own wording wins when the workspace supplies it.
 // Linked Claude Desktop chats report claude_watch and linked Antigravity Desktop (Gemini) chats gemini_watch (Phase B.2).
 const ARM_FALLBACK='Please start listening for Cairn workspace messages again: run your Cairn inbox watcher in the background the same way you did when this chat was connected, and keep listening after each message.';
 const WATCHED=new Set(['claude','gemini']),APP={claude:'Claude',gemini:'Antigravity'};
 const hostWatch=p=>{const w=data.maintenance_worker?.[(p==='gemini'?'gemini':'claude')+'_watch'];return w&&typeof w==='object'?w:null;};
 const watchOf=v=>{const r=v?.slot?remoteOf(v.slot):null,p=v?.provider||r?.provider,w=r?.[(p==='gemini'?'gemini':'claude')+'_watch'];return w&&typeof w==='object'&&!Array.isArray(w)?w:null;};
 const armText=v=>{const ok=t=>typeof t==='string'&&t.trim()&&t.length<=4000;const own=watchOf(v)?.arm_prompt,t=hostWatch(v?.provider||remoteOf(v?.slot)?.provider)?.arm_prompt;return ok(own)?own:ok(t)?t:ARM_FALLBACK;};
 // A fresh seat that cannot start (its CLI is not on this PC) offers the way out: link a chat from that engine's own app.
 const noCli=team=>team.find(v=>v.mode==='fresh'&&statusOf(v).cli)||null;
 // agy without Edit mode: the button opens the seat's rock as it is, where Edit files in project folder and Link an existing chat both sit.
 const cliButton=team=>{const v=noCli(team);if(!v)return '';const s=statusOf(v);return s.edit?'<button type="button" class="m2-quiet m2-bordered m2-arm m2-linkinstead" data-m2-openrock="'+esc(v.slot)+'" title="'+esc(s.long)+'">Open '+esc(v.name)+'’s rock to choose Edit or Link</button>':'<button type="button" class="m2-quiet m2-bordered m2-arm m2-linkinstead" data-m2-linkinstead="'+esc(v.slot)+'" title="'+esc(s.long)+'">Link '+esc(v.name)+' to an existing chat</button>';};
 const armButton=v=>{const g=(v?.provider||remoteOf(v?.slot)?.provider)==='gemini';return '<button type="button" class="m2-quiet m2-bordered m2-arm" data-m2-arm="'+esc(v?.slot||'')+'" title="'+esc(armText(v))+'">'+(Date.now()-armCopied<4000&&armWho===(v?.slot||'')?'Copied. Paste it into your '+(g?APP.gemini:APP.claude)+' chat':'Copy prompt to wake '+(g?'Gemini':'Claude'))+'</button>';};
 const needsArm=team=>team.find(v=>(v3.on?WATCHED.has(v.provider)&&v.mode==='link':v.route==='claude')&&statusOf(v).short==='Not listening')||null;
 // ----- Seat trust tiers & silent fallback guard (owner ruling 88d1781d70e8, Phase B.2) -----
 // A seat's tier is chosen in its rock (this browser) and kept in Cairn through its own route; Cairn reports the model it is serving
 // and whether it silently fell back to a smaller one. Badges show only when a seat is not a plain Trusted peer.
 const guardOn=()=>collabDefaults().trust_guard!==false;
 const TRUST_LABEL={trusted:'Trusted peer',advisory:'Advisory · Contributor',sandbox:'Sandbox · Observer'};
 const TRUST_TITLE={advisory:'Advisory: its claims reach teammates with a note to verify them against files and tests first.',sandbox:'Sandbox: an observer. Its replies are never quoted to teammates, and a send that includes it goes without room sharing.'};
 function trustOf(sid){const t=remoteOf(sid)?.trust;if(!t||typeof t!=='object'||Array.isArray(t))return null;
  return {enabled:t.enabled!==false,configured:cleanTrust(t.configured_tier)||'trusted',effective:cleanTrust(t.effective_tier)||'trusted',expected:plain(t.expected_model,80),baseline:plain(t.baseline_model,80),serving:plain(t.serving_model,80),fallback:t.fallback_detected===true,reason:plain(t.fallback_reason,300)};}
 // The standing as shown: this browser's tier, stepped down to Advisory while Cairn reports a silent fallback. Off: every seat is a peer.
 function standingOf(v){const local=cleanTrust(v?.trust)||'trusted',t=v?.slot?trustOf(v.slot):null,serving=t?.serving||(v?.slot?ctxOf(v.slot)?.model:'')||'';
  if(!guardOn()||!v)return {tier:'trusted',configured:local,fallback:false,serving,ref:'',reason:'',t};
  // The model it fell back from is the one Cairn names in its own reason (its expected model when rankable, else the first one seen).
  const fallback=!!t?.fallback&&local!=='sandbox',said=/^SILENT FALLBACK from (.+) to (.+)$/.exec(t?.reason||'');
  return {tier:fallback?'advisory':local,configured:local,fallback,serving:said?.[2]||serving,ref:said?.[1]||t?.expected||t?.baseline||'',reason:t?.reason||'',t};}
 const fallbackText=s=>s.reason||'Silent fallback'+(s.ref?' from '+s.ref:'')+(s.serving?' to '+s.serving:'')+'. Treated as Advisory until it serves the expected model again.';
 const trustBadge=v=>{const s=standingOf(v);if(s.fallback)return '<b class="m2-trust-badge" data-tier="fallback" title="'+esc(fallbackText(s))+'">Fallback → Advisory</b>';
  return s.tier==='trusted'?'':'<b class="m2-trust-badge" data-tier="'+s.tier+'" title="'+esc(TRUST_TITLE[s.tier])+'">'+(s.tier==='advisory'?'Advisory':'Sandbox')+'</b>';};
 const isSandbox=id=>{const v=crew().find(x=>x.slot===id||x.route===id);return !!v&&standingOf(v).tier==='sandbox';};
 // Room sharing for one send: off when a Sandbox seat is in a send with others (only while the guard is on).
 const shareFor=(ids,want)=>!!want&&!(ids.length>1&&ids.some(isSandbox));
 // The skeptical frame an Advisory or fallen-back seat's words travel in — the same wording Cairn's relay uses for its handoffs.
 function frameFor(v){const s=standingOf(v);if(!v||s.tier==='trusted')return '';
  return v.name+' ['+(s.fallback?'Advisory · SILENT FALLBACK from '+(s.ref||'its expected model')+' to '+(s.serving||'unverified model'):(s.tier==='sandbox'?'Sandbox':'Advisory')+' · serving '+(s.serving||'unverified model'))+' — unverified '+(s.tier==='sandbox'?'observer':'contributor')+' claims; verify directly against files/tests before agreeing or acting] wrote:\n';}
 function standingHTML(v){const s=standingOf(v),t=s.t;
  if(!guardOn())return '<dl class="m2-standing"><dt>Standing</dt><dd>Every seat is a peer · trust tiers are off in Preferences</dd></dl>';
  return '<dl class="m2-standing"><dt>Standing</dt><dd>'+esc(TRUST_LABEL[s.configured])+trustBadge(v)+'</dd>'+(t?.expected?'<dt>Expected model</dt><dd>'+esc(t.expected)+'</dd>':t?.baseline?'<dt>Baseline model</dt><dd>'+esc(t.baseline)+' <small>· first seen</small></dd>':'')+
   (t?.serving&&s.fallback?'<dt>Serving now</dt><dd>'+esc(t.serving)+'</dd>':'')+(s.fallback?'<dt>Fallback</dt><dd>'+esc(fallbackText(s))+'</dd>':'')+'</dl>';}
 // Seat trust goes to Cairn on its own route after the seats themselves, and only to seats Cairn already reports a standing for.
 async function syncTrust(id=room){if(!v3.on||!UUID.test(id))return;const missed=[];let sent=false;
  for(const s of roomTeam(id)?.slots||[]){const r=remoteOf(s.id,id),want=slotView(s)?.trust||'trusted';if(!r?.trust||r.retired===true||cleanTrust(r.trust.configured_tier)===want)continue;
   try{const v=await json('/api/rooms/slots/trust',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify({room_id:id,slot_id:s.id,trust_tier:want})});
    if(v?.room_id!==id||v.slot_id!==s.id||cleanTrust(v.trust?.configured_tier)!==want)throw Error('not confirmed');sent=true;}
   catch{missed.push(slotView(s)?.name||'a teammate');}}
  if(missed.length)slotNote=(slotNote?slotNote+' ':'')+'Trust standing is kept in this browser; Cairn did not take it for '+missed.join(', ')+'.';
  if(sent)await syncSlots(id);}
 // The global switch, kept in this browser and sent to Cairn so its relay applies the same rule.
 async function pushPolicy(enabled){if(!v3.on)return;
  try{const v=await json('/api/trust/policy',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify({enabled})});if(v?.enabled!==enabled)throw Error('The change was not confirmed.');await syncSlots();}
  catch(e){const why=e instanceof SyntaxError||e?.name==='AbortError'?'':plain(e?.message,200);problem='Cairn did not take the trust setting'+(why?': '+why:'')+'. It applies in this browser; switch it again to retry.';}
  keys.drawer='';keys.members='';paint();}
 // ----- Context & handoff (owner ruling f930c58727b4, Phase B) -----
 // One seat's context use, read only from the slot's additive "context" field. A % is shown only when the window is known.
 const kfmt=n=>n<1000?String(n):n<10000?(n/1000).toFixed(1).replace(/\.0$/,'')+'k':Math.round(n/1000)+'k';
 function ctxOf(sid){const c=remoteOf(sid)?.context;if(!c||typeof c!=='object'||Array.isArray(c)||!(c.used===null||Number.isSafeInteger(c.used)&&c.used>=0))return null;const win=Number.isSafeInteger(c.window)&&c.window>0?c.window:null;
  const pct=win&&c.used!==null?(typeof c.percent==='number'&&Number.isFinite(c.percent)&&c.percent>=0?Math.round(c.percent*10)/10:Math.round(1000*c.used/win)/10):null;
  return {used:c.used,window:win,percent:pct,compacted:c.compacted===true,compactions:Number.isSafeInteger(c.compactions)&&c.compactions>=0?c.compactions:0,model:plain(c.serving_model,80),stale:c.stale===true,at:plain(c.sampled_at,40)};}
 const meterText=c=>c.used===null?'':c.percent===null?kfmt(c.used):c.used>=150000&&c.window>=500000?kfmt(c.used)+' · '+Math.round(c.percent)+'%':Math.round(c.percent)+'%';
 const POLICY_LABEL={ask:'Smart · Ask me',auto:'Auto',manual:'Manual'};
 const policyOf=v=>handoffFor(v?.handoff,ctx().collab);
 const policyText=s=>POLICY_LABEL[s.handoff]+' · '+(s.handoff==='manual'?'never suggested':softZone(s.target)+'% soft / '+s.target+'% max')+(s.token_cap?' · cap '+kfmt(s.token_cap):'');
 // ok, soft (the clean-checkpoint zone, 20 points before the target, or 80% of a token cap) or over (at the target or the cap).
 function zoneOf(v,c){if(!c||c.used===null||c.stale)return 'none';const s=policyOf(v),cap=s.token_cap;if(c.percent!==null&&c.percent>=s.target||cap&&c.used>=cap)return 'over';if(c.percent!==null&&c.percent>=softZone(s.target)||cap&&c.used>=cap*.8)return 'soft';return 'ok';}
 const bucket=c=>c.percent!==null?'p'+Math.floor(c.percent/10):'u'+Math.floor(c.used/50000);
 const staleText=c=>c.stale?' · measured before the last compaction':'';
 const ctxLong=(v,c)=>v.name+' context: '+c.used.toLocaleString('en-US')+(c.window?' of '+c.window.toLocaleString('en-US')+' tokens ('+c.percent+'%)':' tokens (this engine does not report its window)')+staleText(c)+(c.at&&clock(c.at)?' · measured '+clock(c.at):'')+(c.model?' · '+c.model:'')+(c.compactions?' · compacted '+c.compactions+'×':'');
 const meterHTML=v=>{const c=ctxOf(v.slot);if(!c)return '';return (c.used===null?'':'<span class="m2-meter" data-zone="'+zoneOf(v,c)+'" title="'+esc(ctxLong(v,c))+'">'+esc((c.stale?'was ':'')+meterText(c))+'</span>')+(c.compacted?'<b class="m2-compacted" title="'+esc(v.name)+' has compacted its context'+(c.compactions>1?' '+c.compactions+' times':'')+'">Compacted</b>':'');};
 function ctxFacts(v){const c=ctxOf(v.slot),s=policyOf(v);
  return '<dl class="m2-ctx-facts"><dt>Context</dt><dd>'+(c&&c.used!==null?esc(c.used.toLocaleString('en-US')+(c.window?' / '+c.window.toLocaleString('en-US')+' · '+c.percent+'%':' tokens · window not reported')+staleText(c)):'Not reported yet')+'</dd>'+(c?.model?'<dt>Serving model</dt><dd>'+esc(c.model)+'</dd>':'')+(c?'<dt>Compactions</dt><dd>'+c.compactions+'</dd>':'')+'<dt>Handoff</dt><dd>'+esc(policyText(s))+'</dd></dl>';}
 // Archived predecessors of one seat, newest first. Each keeps its own resume command, copy-only.
 function lineageOf(sid){const l=remoteOf(sid)?.lineage;return Array.isArray(l)?l.slice(0,20).filter(x=>x&&typeof x==='object'&&UUID.test(x.slot_id||'')).map(x=>({slot:x.slot_id,resume:plain(x.resume_command,240),at:plain(x.retired_at,40),reason:plain(x.reason,40),pct:typeof x.final_percent==='number'&&Number.isFinite(x.final_percent)?x.final_percent:null,used:Number.isSafeInteger(x.final_used)?x.final_used:null,note:ctxText(x.handoff_note,2000)})):[];}
 const REASON={manual:'handed off by you',checkpoint:'clean checkpoint',threshold_confirmed:'past its target',threshold_auto:'past its target · automatic'};
 function lineageHTML(v){const l=lineageOf(v.slot);if(!l.length)return '';
  return '<details class="m2-lineage"><summary>Earlier sessions ('+l.length+')</summary>'+l.map((x,i)=>{const key=v.slot+'#'+i,copied=resumeCopied===key&&Date.now()-resumeAt<4000;
   return '<div class="m2-lineage-row"><p>'+esc([clock(x.at),REASON[x.reason]||x.reason,x.pct!==null?'ended at '+x.pct+'%':x.used!==null?'ended at '+kfmt(x.used):''].filter(Boolean).join(' · '))+'</p>'+(x.resume?'<div class="m2-resume"><span><code>'+esc(x.resume)+'</code></span><button type="button" class="m2-quiet m2-bordered" data-m2-lineage="'+esc(key)+'" aria-live="polite">'+(copied?'Copied':'Copy')+'</button></div>':'<p class="m2-hint">No resume command was recorded for this session.</p>')+(x.note?'<details><summary>Handoff summary</summary><p class="m2-body">'+esc(x.note)+'</p></details>':'')+'</div>';}).join('')+'</details>';}
 const handoffButton=v=>v3.on&&remoteOf(v.slot)?'<button type="button" class="m2-quiet m2-bordered m2-handoff-open" data-m2-handoff-open="'+esc(v.slot)+'" data-reason="manual">'+(v.mode==='link'?'Hand off context':'Hand off to a fresh seat')+'</button>':'';
 // A seat's latest finished reply in this chat, unless a newer turn to it is still open.
 function latestReply(sid){const list=messages();for(let i=list.length-1;i>=0;i--){const d=(list[i].deliveries||[]).find(x=>x.recipient===sid);if(!d)continue;return d.v3&&FINISHED.has(d.state)&&(d.replies||[]).length?{id:list[i].id,text:replyText(d)}:null;}return null;}
 // Idle: nothing being sent or checked, no collaboration running or paused, and no unfinished turn in this chat.
 const idle=()=>!busy&&!changing&&!handing&&!relayHeld()&&!value().pending&&!(history3[room]||[]).some(m=>m.slots.some(x=>!DONE.has(x.state)));
 // A calm offer when a seat volunteers HANDOFF_READY, compacts, or crosses its target % / token cap. Never under Manual; Stay seated waves it off.
 function offerOf(v){if(!v3.on||!v.route)return null;const s=policyOf(v);if(s.handoff==='manual')return null;const c=ctxOf(v.slot),last=latestReply(v.slot),b=last?baton(last.text,false):null,z=c?zoneOf(v,c):'none',found=[];
  if(b?.hasReady)found.push('ready:'+last.id);if(c?.compacted)found.push('compact:'+c.compactions);if(z==='over')found.push('over:'+bucket(c));
  const sn=snoozed.get(v.slot),key=found.find(k=>!sn?.has(k));if(!key)return null;const kind=key.split(':')[0];
  const text=kind==='ready'?v.name+' reached a clean checkpoint'+(b.ready?': '+b.ready:'.'):kind==='compact'?v.name+' compacted its context'+(c.compactions>1?' '+c.compactions+' times':'')+'. A fresh seat starts clean.':v.name+' is at '+meterText(c)+' context, past your '+(c.percent!==null&&c.percent>=s.target?s.target+'% target':kfmt(s.token_cap)+' token cap')+'.';
  return {v,c,keys:found,key,kind,text,ready:kind==='ready'?b.ready:'',reason:kind==='ready'?'checkpoint':'threshold_confirmed',auto:s.handoff==='auto'&&v.mode==='fresh'};}
 const currentOffer=()=>{for(const v of crew()){const o=offerOf(v);if(o)return o;}return null;};
 function defaultSummary(v,o){if(o?.ready)return o.ready;const last=latestReply(v.slot);if(!last)return '';const t=baton(last.text,false).body;return ('Latest reply from '+v.name+' before the handoff:\n\n'+t).slice(0,3800);}
 function offerHTML(o){const fresh=o.v.mode==='fresh',wait=fresh&&!idle();
  return '<i></i><span class="m2-offer-text"><b>Fresh seat?</b> '+esc(o.text)+(o.auto?' <small>Auto hands off when this chat is idle.</small>':'')+'</span><span class="m2-grow"></span>'+(offerNote?'<span class="m2-turn-error" role="alert">'+esc(offerNote)+'</span>':'')+
   '<button type="button" class="m2-quiet m2-bordered m2-offer-go" data-m2-handoff-open="'+esc(o.v.slot)+'" data-reason="'+o.reason+'" '+(handing||wait?'disabled':'')+' title="'+(wait?'After this turn finishes and no collaboration is running':fresh?'Archive this session and seat a fresh chat with a summary':'Copy a handoff prompt for a new desktop chat')+'">'+(handing===o.v.slot?'Handing off…':fresh?'Hand off now':'Hand off context')+'</button>'+
   '<button type="button" class="m2-quiet m2-offer-stay" data-m2-stay="'+esc(o.v.slot)+'" '+(handing?'disabled':'')+'>Stay seated</button>';}
 function stay(sid){const o=offerOf(crew().find(v=>v.slot===sid)||{});const c=ctxOf(sid),set=snoozed.get(sid)||new Set();for(const k of o?.keys||[])set.add(k);if(c)set.add('hint:'+bucket(c));snoozed.delete(sid);snoozed.set(sid,set);saveSnooze();offerNote='';keys.offer='';paint();}
 // Smart checkpoint hint: only for fresh seats in their soft zone whose policy is not Manual and that were not told Stay seated at this level.
 const CK_BOUND=20000,bytes=t=>new TextEncoder().encode(t).length;
 function checkpointFor(ids,text){let tail='';
  for(const sid of ids){const v=crew().find(x=>x.slot===sid),c=ctxOf(sid);if(!v||v.mode!=='fresh'||!c||policyOf(v).handoff==='manual'||!['soft','over'].includes(zoneOf(v,c))||snoozed.get(sid)?.has('hint:'+bucket(c)))continue;
   const line='\n\n[Cairn checkpoint: '+v.name+' is at '+(c.percent!==null?Math.round(c.percent)+'% context ('+Math.round(c.used/1000)+'k / '+Math.round(c.window/1000)+'k)':Math.round(c.used/1000)+'k context tokens')+'. Stay seated if you need this context; if you just hit a clean milestone before a big next step, end with a standalone line "HANDOFF_READY: <short summary>" to offer a fresh seat.]';
   if(bytes(text+tail+line)<=CK_BOUND)tail+=line;}
  return tail;}
 // In-seat handoff: Cairn archives the seat's session and seats a fresh chat in its place. The new slot id replaces the old one here.
 async function swapSlot(id,old,next){const t=roomTeam(id),slots=(t?.slots?.length?t.slots:slotsOf(id)).map(s=>s.id===old?{...s,id:next}:s);saveRoomTeam(id,{slots,context:t?.context||defaultContext()});
  if(room===id&&draft&&!value().pending&&value().recipients.includes(old))await draft.edit({recipients:value().recipients.map(r=>r===old?next:r).sort()}).catch(()=>{});}
 async function doHandoff(sid,reason,summary){const here=room;if(handing)return false;handing=sid;offerNote='';keys.offer='';paint();
  try{const v=await json('/api/rooms/slots/handoff',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify({room_id:here,slot_id:sid,summary,reason,submit_seed:!!summary.trim()})});
   if(v?.room_id!==here||v.old_slot_id!==sid||!UUID.test(v.new_slot_id||''))throw Error('The handoff was not confirmed.');
   await swapSlot(here,sid,v.new_slot_id);snoozed.delete(sid);saveSnooze();await syncSlots(here);await load3();follow=true;return true;}
  catch(e){const why=e instanceof SyntaxError||e?.name==='AbortError'?'':plain(e?.message,200);offerNote='Could not hand off'+(why?': '+why:'. Try again.');return false;}
  finally{handing='';keys.offer='';paint();}}
 // Auto: hands off by itself, once per offer, and only while the chat is idle.
 async function autoHandoff(){if(handing||sheet||view!=='chat')return;for(const v of crew()){const o=offerOf(v);if(!o?.auto||autoTried.has(v.slot+'|'+o.key)||!idle())continue;autoTried.add(v.slot+'|'+o.key);await doHandoff(v.slot,o.kind==='ready'?'checkpoint':'threshold_auto',defaultSummary(v,o));return;}}
 const handoffPrompt=summary=>'Continue seamlessly from your previous session in the Cairn room “'+(current()?.title||'Cairn Workspace')+'”. Summary of prior work:\n\n'+summary.trim()+'\n\nAcknowledge briefly in 1-2 lines that you are oriented and ready.';
 const models=p=>[...new Set([...(p==='claude'?['opus','sonnet','haiku']:[]),member(p)?.model].filter(Boolean))];
 mount.innerHTML='<div class="m2-shell"><aside class="m2-sidebar" aria-label="Workspace sidebar"><div class="m2-brand"><span class="m2-mark"><img data-ink="bone" src="'+assets.mark+'" alt=""><img data-ink="ink" src="'+assets.markInk+'" alt=""></span><span class="m2-brand-text"><span class="m2-word"><img data-ink="bone" src="'+assets.word+'" alt="Cairn"><img data-ink="ink" src="'+assets.wordInk+'" alt="Cairn"></span><span class="m2-brand-label">Cairn Workspace</span></span></div>'+
  '<button type="button" class="m2-new" data-m2-new>'+ICON.plus+'<span>New chat</span></button><div class="m2-label">Chats</div><nav class="m2-rooms" aria-label="Chats"></nav><button type="button" class="m2-quiet" data-m2-more hidden>More chats</button><details class="m2-archived" hidden><summary>Archived (0)</summary><nav class="m2-archived-rooms" aria-label="Archived chats"></nav></details>'+
  '<div class="m2-label">In this chat</div><section class="m2-members" aria-label="Teammates in this chat"></section>'+
  '<nav class="m2-foot" aria-label="Workspace"><button type="button" class="m2-quiet" data-m2-view="team">'+ICON.team+'<span>My teammates</span></button><button type="button" class="m2-quiet" data-m2-view="ways">'+ICON.ways+'<span>Ways to work</span></button><div class="m2-host"></div>'+versionBadge(data.everyday?.cairn_version)+'</nav></aside>'+
  '<main class="m2-main"><header class="m2-top"><button type="button" class="m2-icon m2-nav" data-m2-nav aria-label="Show chats and teammates">'+ICON.menu+'</button><span class="m2-top-stack"></span><div class="m2-top-title"><h2 class="m2-title"></h2><div class="m2-readiness" role="status"></div><div class="m2-scope-line" aria-label="Where messages go"></div></div>'+
  '<div class="m2-room-actions"><button type="button" class="m2-quiet" data-m2-branch hidden title="Start a separate room with fresh teammates">Branch into new room</button><button type="button" class="m2-quiet" data-m2-rename>Rename</button><button type="button" class="m2-quiet" data-m2-archive>Archive</button></div>'+
  '<button type="button" class="m2-icon" data-m2-refresh aria-label="Refresh now" title="Refresh now">'+ICON.refresh+'</button><button type="button" class="m2-icon" data-m2-drawer="inspector" aria-label="Inspector" title="Inspector">'+ICON.panel+'</button></header>'+
  '<div class="m2-banner" role="alert" hidden></div><nav class="m2-history-controls" aria-label="Message history"></nav>'+
  '<section class="am-history m2-history" aria-label="Saved messages" aria-live="polite" tabindex="0"></section><section class="m2-ways" aria-label="Ways to work" hidden></section><section class="m2-team" aria-label="My teammates" hidden></section>'+
  '<form id="am-compose" class="m2-composer"><div class="m2-offer" role="status" aria-live="polite" hidden></div><div class="m2-relay" role="status" aria-live="polite" hidden></div><div class="m2-images"></div><div class="m2-box"><div class="m2-mention" role="listbox" aria-label="Mention a teammate" hidden></div><label class="ca-sr" for="am-text">Your message</label><textarea id="am-text" rows="1" aria-autocomplete="list"></textarea>'+
  '<div class="m2-row"><fieldset class="m2-recipients"></fieldset><button type="button" class="m2-collab" data-m2-collab aria-pressed="true" aria-label="Collaborate" hidden><i></i><span>Collaborate</span></button><span class="m2-grow"></span>'+
  '<button type="button" class="m2-quiet m2-context-button" data-m2-drawer="context" title="What teammates receive in this chat">'+ICON.context+'<span></span></button>'+
  '<label class="m2-icon m2-file" title="Add pictures">'+ICON.clip+'<span class="ca-sr">Add pictures</span><input id="m2-file" class="ca-sr" type="file" accept="image/png,image/jpeg,image/webp" multiple></label>'+
  '<button type="submit" class="m2-send-button"><span>Send</span>'+ICON.send+'</button></div></div><p class="am-status" role="status"></p></form></main>'+
  '<aside class="m2-drawer" hidden></aside><div class="m2-sheet-layer" hidden></div><div class="m2-scrim" data-m2-nav hidden></div></div>';
 const query=s=>mount.querySelector(s),text=query('#am-text'),shell=query('.m2-shell');
 const historyFollow=followHistory(query('.m2-history'));
 const once=(key,v,fn)=>{const k=typeof v==='string'?v:JSON.stringify(v);if(keys[key]!==k){keys[key]=k;fn();}};
 // Assistant text is rendered only through createElement/textContent: it never reaches innerHTML.
 const mdText=new Map();let mdSeq=0;
 const mdSlot=t=>{const k='md'+(++mdSeq);mdText.set(k,String(t??''));return '<div class="m2-body m2-md" data-m2-md="'+k+'"></div>';};
 const mdEl=(tag,cls)=>{const e=document.createElement(tag);if(cls)e.className=cls;return e;};
 function safeUrl(raw){const s=String(raw).trim();if(!/^https?:\/\//i.test(s)||/[\u0000-\u0020\u007f]/.test(s))return null;try{const u=new URL(s);return u.protocol==='https:'||u.protocol==='http:'?u.href:null;}catch{return null;}}
 function mdLink(raw,label,out,depth){const href=safeUrl(raw);
  if(!href){const file=localFileName(raw,label);if(file){const c=mdEl('code','m2-md-file');c.textContent=file;c.title='A file on this PC. Chat links never open local files.';out.append(c);return;}const b=mdEl('span','m2-md-blocked');b.textContent=label;b.title='Link not opened: only http and https links are allowed';b.dataset.blocked=String(raw).slice(0,40);out.append(b);return;}
  const a=mdEl('a');a.href=href;a.target='_blank';a.rel='noopener noreferrer';a.title=href;mdInline(label,a,depth+1,false);out.append(a);}
 function mdInline(s,out,depth=0,links=true){
  let buf='';const flush=()=>{if(buf){out.append(document.createTextNode(buf));buf='';}};
  const wrap=(tag,inner,len)=>{flush();const e=mdEl(tag);if(depth<4)mdInline(inner,e,depth+1,links);else e.textContent=inner;out.append(e);return len;};
  for(let i=0;i<s.length;){
   const c=s[i],rest=s.slice(i),prev=i?s[i-1]:' ';let m=null,n=0;
   if(c==='\\'&&/[\\`*_[\]()#>+\-.!~|]/.test(s[i+1]||'')){buf+=s[i+1];i+=2;continue;}
   if(c==='`'&&(m=/^(`+)(?!`)([\s\S]*?[^`])\1(?!`)/.exec(rest))){flush();const e=mdEl('code');e.textContent=m[2].length>2&&m[2][0]===' '&&m[2].endsWith(' ')?m[2].slice(1,-1):m[2];out.append(e);n=m[0].length;}
   else if(links&&c==='!'&&s[i+1]==='['&&(m=new RegExp('^'+MD_IMAGE.source).exec(rest))){flush();const ok=workspaceImagePath(m[2]),e=mdEl('span','m2-md-imgref');e.textContent='Picture: '+(m[1].trim()||String(m[2]).split(/[\\/]/).pop());e.title=ok?'Shown below this reply':'Not shown: only pictures inside this chat’s project folder are shown';e.dataset.shown=!!ok;out.append(e);n=m[0].length;}
   else if(links&&c==='['&&(m=/^\[([^\]\n]{1,500})\]\(\s*([^\s()]*(?:\([^\s()]*\)[^\s()]*)*)\s*\)/.exec(rest))){flush();mdLink(m[2],m[1],out,depth);n=m[0].length;}
   else if(links&&/h/i.test(c)&&!/[\w/@.]/.test(prev)&&(m=/^https?:\/\/[^\s<>"'`]+/i.exec(rest))){let u=m[0];
    for(;;){if(/[.,;:!?'"\]*_]$/.test(u))u=u.slice(0,-1);else if(u.endsWith(')')&&u.split(')').length>u.split('(').length)u=u.slice(0,-1);else break;}
    flush();mdLink(u,u,out,depth);n=u.length;}
   else if((c==='*'||c==='_')&&s[i+1]===c&&(c==='*'||!/\w/.test(prev))&&(m=(c==='*'?/^\*\*(?=\S)([\s\S]*?\S)\*\*/:/^__(?=\S)([\s\S]*?\S)__(?!\w)/).exec(rest)))n=wrap('strong',m[1],m[0].length);
   else if((c==='*'||c==='_')&&(c==='*'||!/\w/.test(prev))&&(m=(c==='*'?/^\*(?=[^\s*])([^*\n]*?[^\s*])\*(?!\*)|^\*([^\s*])\*(?!\*)/:/^_(?=[^\s_])([^_\n]*?[^\s_]|[^\s_])_(?!\w)/).exec(rest)))n=wrap('em',m[1]??m[2],m[0].length);
   if(n){i+=n;continue;}
   buf+=c;i++;}
  flush();}
 function mdLines(t,out){t.split('\n').forEach((line,i)=>{if(i)out.append(mdEl('br'));mdInline(line,out);});}
 async function copyText(t){try{await navigator.clipboard.writeText(t);return true;}catch{
  const a=document.createElement('textarea');a.value=t;a.setAttribute('readonly','');a.style.cssText='position:fixed;opacity:0';document.body.append(a);a.select();let ok=false;try{ok=document.execCommand('copy');}catch{}a.remove();return ok;}}
 function mdCode(body,lang){const box=mdEl('div','m2-code'),bar=mdEl('div','m2-code-bar'),tag=mdEl('span'),b=mdEl('button','m2-code-copy'),pre=mdEl('pre'),code=mdEl('code');
  tag.textContent=lang||'code';b.type='button';b.textContent='Copy';b.setAttribute('aria-label','Copy '+(lang||'code')+' block');
  b.addEventListener('click',async e=>{e.preventDefault();e.stopPropagation();const ok=await copyText(body);b.textContent=ok?'Copied':'Copy failed';b.dataset.copied=ok;clearTimeout(b._t);b._t=setTimeout(()=>{b.textContent='Copy';delete b.dataset.copied;},1800);});
  code.textContent=body;if(lang)code.dataset.lang=lang;pre.append(code);bar.append(tag,b);box.append(bar,pre);return box;}
 const MD_ITEM=/^ {0,3}([-*+]|\d{1,9}[.)])\s+(.*)$/,MD_HR=/^ {0,3}([-*_])(?:\s*\1){2,}\s*$/,MD_FENCE=/^ {0,3}(`{3,}|~{3,})\s*([\w#+.-]{0,32})[^`]*$/,MD_HEAD=/^ {0,3}(#{1,3})\s+(.*?)(?:\s+#+)?\s*$/;
 const mdStarts=l=>MD_FENCE.test(l)||MD_HEAD.test(l)||/^ {0,3}>/.test(l)||MD_HR.test(l)||MD_ITEM.test(l);
 function mdBlocks(src,out,depth=0){
  const L=String(src).replace(/\r\n?/g,'\n').split('\n');let i=0,m;
  while(i<L.length){const line=L[i];
   if(m=MD_FENCE.exec(line)){const f=m[1],close=new RegExp('^ {0,3}\\'+f[0]+'{'+f.length+',}\\s*$'),body=[];i++;while(i<L.length&&!close.test(L[i]))body.push(L[i++]);i++;out.append(mdCode(body.join('\n'),m[2]));continue;}
   if(!line.trim()){i++;continue;}
   if(m=MD_HEAD.exec(line)){const h=mdEl('h'+(m[1].length+3),'m2-md-h');mdInline(m[2],h);out.append(h);i++;continue;}
   if(MD_HR.test(line)){out.append(mdEl('hr'));i++;continue;}
   if(/^ {0,3}>/.test(line)){const q=[];while(i<L.length&&/^ {0,3}>/.test(L[i]))q.push(L[i++].replace(/^ {0,3}> ?/,''));const b=mdEl('blockquote');if(depth<3)mdBlocks(q.join('\n'),b,depth+1);else b.textContent=q.join('\n');out.append(b);continue;}
   if(m=MD_ITEM.exec(line)){const ord=/\d/.test(m[1]),list=mdEl(ord?'ol':'ul');if(ord&&parseInt(m[1],10)!==1)list.start=parseInt(m[1],10);
    while(i<L.length&&(m=MD_ITEM.exec(L[i]))&&/\d/.test(m[1])===ord){let t=m[2];i++;while(i<L.length&&/^\s{2,}\S/.test(L[i])&&!MD_ITEM.test(L[i]))t+='\n'+L[i++].trim();const li=mdEl('li');mdLines(t,li);list.append(li);}
    out.append(list);continue;}
   const p=[line];i++;while(i<L.length&&L[i].trim()&&!mdStarts(L[i]))p.push(L[i++]);const e=mdEl('p');mdLines(p.join('\n'),e);out.append(e);}
 }
 function markdown(t){const f=document.createDocumentFragment();mdBlocks(String(t??'').slice(0,200000),f);return f;}
 function hydrate(scope){scope.querySelectorAll('img[data-m2-wsimg]').forEach(i=>{const fail=()=>{const f=i.closest('figure');if(!f||f.dataset.failed)return;f.dataset.failed='true';i.remove();f.querySelector('figcaption').textContent='Could not show '+(f.querySelector('figcaption').title||'this picture');};i.addEventListener('error',fail);if(i.complete&&!i.naturalWidth&&i.getAttribute('src'))fail();});scope.querySelectorAll('[data-m2-steplist]').forEach(n=>{n.replaceChildren(...(stepText.get(n.dataset.m2Steplist)||[]).map(x=>{const li=mdEl('li');li.dataset.stage=x.stage;li.textContent=x.label;return li;}));});scope.querySelectorAll('[data-m2-md]').forEach(n=>{const k=n.dataset.m2Md;n.removeAttribute('data-m2-md');n.replaceChildren(markdown(mdText.get(k)));});mdText.clear();}
 function messages(){const base=page?.messages||(room===data.everyday.default_room?data.messages:[]);if(!v3.on||!history3[room]?.length)return base;
  const ids=new Set(history3[room].map(m=>m.id));return [...base.filter(m=>!ids.has(m.id)),...history3[room].map(m=>({id:m.id,body:m.text,created:m.created,recipients:m.slots.map(x=>x.slot_id),attachments:(Array.isArray(m.attachments)?m.attachments:[]).filter(a=>a&&typeof a.name==='string'&&Number.isInteger(a.position)&&a.position>=0&&a.position<4).map(a=>({name:a.name.slice(0,180),position:a.position})),slots:true,context3:readContext3(m.context),deliveries:m.slots.map(x=>({recipient:x.slot_id,state:x.state,created:m.created,v3:true,detail:plain(x.detail,300)||hints[m.id+'/'+x.slot_id]?.detail||'',error:ERROR_CODES.find(c=>c===x.error_code)||hints[m.id+'/'+x.slot_id]?.error||'',blockedBy:x.state==='SAVED'&&UUID.test(x.blocked_by)?x.blocked_by:'',replies:x.text?[{text:x.text+(x.truncated?' …':'')}]:[],steps:readSteps(x.steps).length?readSteps(x.steps):keptSteps.get(m.id+'/'+x.slot_id)||[]}))}))];}
 // Quiet per-turn controls: Cancel while waiting, Unblock when delivery could not be confirmed.
 const CANCELABLE=new Set(['SAVED','DISPATCH_INTENT','QUEUED','CONSUMED']),UNBLOCKABLE=new Set(['DELIVERY_UNKNOWN','SOURCE_CONFLICT','TURN_FINISHED']);
 const geminiRecovery={};
 function recoveryAllowed(m,d){return d.v3&&d.error==='permission_needed'&&!CANCELABLE.has(d.state)&&!replyText(d)&&crew().some(v=>v.route===d.recipient&&v.provider==='gemini'&&v.mode==='fresh')&&UUID.test(m.id)&&UUID.test(d.recipient);}
 function recoveryHTML(m,d){
  if(!recoveryAllowed(m,d))return '';const r=geminiRecovery[m.id+'/'+d.recipient],held=UNBLOCKABLE.has(d.state);
  return '<div class="m2-turn"><button type="button" class="m2-quiet m2-turn-btn" data-m2-gemini-answer data-message="'+esc(m.id)+'" data-slot="'+esc(d.recipient)+'" '+(r||held||busy||relayHeld()||current()?.archived?'disabled':'')+'>Ask Gemini to answer without commands</button><span class="m2-hint">'+esc(r?.note||(held?'Choose Unblock above first, then ask for a new answer.':'Sends a new message in this conversation. No permissions change.'))+'</span></div>';
 }
 async function askGeminiWithoutCommands(b){
  const mid=b.dataset.message,sid=b.dataset.slot,key=mid+'/'+sid,here=room;
  if(busy||relayHeld()||current()?.archived||geminiRecovery[key])return;
  const m=messages().find(x=>x.id===mid),d=m?.deliveries?.find(x=>x.recipient===sid);if(!d||!recoveryAllowed(m,d)||UNBLOCKABLE.has(d.state))return;
  const id=crypto.randomUUID();geminiRecovery[key]={id,note:'Sending a new message…'};paint();
  const body={schema:'ade-message-send/3',id,room_id:here,slot_ids:[sid],text:'Please answer my previous request (message '+mid+') without running terminal commands. Use your built-in file tools if needed. Always give a written answer and explain anything you could not check. Do not change files or permissions.',attachments:[],room_sharing:false,memory_preview_id:null};
  try{const v=await json('/api/messages/send',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify(body)});if(v?.id!==id||v.state!=='SAVED')throw Error('Save unconfirmed');geminiRecovery[key].note='New message saved.';follow=true;}
  catch{let saved=false;try{const v=await json('/api/messages/status?id='+id);saved=v?.id===id&&v.state==='SAVED';}catch{}
   geminiRecovery[key].note=saved?'New message saved.':'Could not confirm the new message. Check the conversation before sending another. Nothing is resent automatically.';if(saved)follow=true;}
  paint();await refresh();
 }
 function turnHTML(m,d){
  const kind=CANCELABLE.has(d.state)?'cancel':UNBLOCKABLE.has(d.state)?'unblock':'';if(!d.v3||!kind||!UUID.test(m.id)||!UUID.test(d.recipient))return '';
  const t=turns[m.id+'/'+d.recipient]||{},label=kind==='cancel'?'Cancel':'Unblock';
  return '<div class="m2-turn">'+(d.blockedBy?'<button type="button" class="m2-quiet m2-turn-btn" data-m2-blocker="'+esc(d.blockedBy)+'" data-slot="'+esc(d.recipient)+'">Show earlier message</button>':'')+'<button type="button" class="m2-quiet m2-turn-btn" data-m2-turn="'+kind+'" data-message="'+esc(m.id)+'" data-slot="'+esc(d.recipient)+'" '+(t.busy?'disabled aria-busy="true"':'')+' title="'+(kind==='cancel'?'Stop waiting for this teammate’s reply':'Release this paused turn so the chat can move on')+'">'+(t.busy?(kind==='cancel'?'Cancelling…':'Unblocking…'):label)+'</button>'+(t.error?'<span class="m2-turn-error" role="alert">'+esc(t.error)+'</span>':'')+'</div>';
 }
 // Takes the owner to the existing Unblock control; it never dismisses or sends anything itself.
 function showBlocker(b){
  const target=[...root.querySelectorAll('[data-m2-turn=unblock]')].find(x=>x.dataset.message===b.dataset.m2Blocker&&x.dataset.slot===b.dataset.slot);
  if(target){target.scrollIntoView({block:'center'});target.focus({preventScroll:true});}
 }
 async function turnAction(b){
  const mid=b.dataset.message,sid=b.dataset.slot,kind=b.dataset.m2Turn,key=mid+'/'+sid;if(!UUID.test(mid)||!UUID.test(sid)||turns[key]?.busy)return;
  turns[key]={busy:true};paint();
  try{await json('/api/messages/cancel',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify({message_id:mid,slot_id:sid})});delete turns[key];delete hints[key];}
  catch(e){const why=e instanceof SyntaxError||e?.name==='AbortError'?'':plain(e?.message,200);turns[key]={error:(kind==='cancel'?'Could not cancel':'Could not unblock')+(why?': '+why:'. Try again.')};}
  paint();if(!turns[key])await refresh();
 }
 // One-click handoff: a finished reply goes to the chat's other routed teammates as a normal message, never back to its sender.
 const PASS_CAP=6000,FINISHED=new Set(['REPLIED','COMPLETED_UNVERIFIED']);
 const passTargets=sid=>{const all=routed();return all.length>=2&&all.includes(sid)?all.filter(x=>x!==sid):[];};
 const passChoice=(key,to)=>{const p=passChoices.get(key);return p?.eligible===to.join(',')?p.value:'';};
 const replyText=d=>(d.replies||[]).map(r=>String(r.text||'')).join('\n\n').trim();
 // Collaboration markers Cairn adds. Shown quietly here; Details keeps the exact text.
 const COLLAB_SUFFIX=/\n\n\[Cairn collaboration: [^\n]*\]\s*$/,CHECKPOINT=/(?:\n\n\[Cairn checkpoint: [^\n]*\])+$/,SEED=/^\[Cairn (seat handoff|branch) · ([^\n\]]{1,300})\]\n\n([\s\S]*)$/,HANDOFF=/^\[Cairn handoff · Hop (\d{1,6}) · ([^\n\]]{1,800}?) → ([^\n\]]{1,800})\]\n\n([\s\S]*)$/;
 // A reply's own closing lines, read exactly the way Cairn's parse_reply() reads them. The last three non-empty lines are read from the
 // bottom: "HANDOFF_READY: <summary>", "NEXT: <Name>" and "DONE" are directives (every one found is hidden; the lowest NEXT:/DONE decides),
 // a trailing quote or sign-off (starting with >, " or “, or holding " — ") is passed over, and the first ordinary line ends the scan.
 // NEXT:/DONE count only in a collaboration; HANDOFF_READY: always. Markdown around a line (`, **, __ anywhere; stray *, _ or . at the
 // ends) is ignored, so **NEXT:** **Claude** reads as NEXT: Claude.
 function baton(t,together=true){const s=String(t||'').replace(/\s+$/,''),L=s.split('\n'),out={},drop=new Set(),said=[];
  const rows=L.map((x,i)=>[x,i]).filter(([x])=>x.trim()).slice(-3).reverse();
  for(const [raw,i] of rows){const last=raw.replace(/`|\*\*|__/g,'').replace(/^[\s*_.]+|[\s*_.]+$/g,'');let m;
   if(m=/^HANDOFF_READY:\s*(.*)$/i.exec(last)){if(!out.hasReady){out.hasReady=true;out.ready=m[1].trim().slice(0,2000);}drop.add(i);said.unshift(raw.trim());continue;}
   if(together&&((m=/^NEXT:\s*(.+)$/i.exec(last))||/^done$/i.test(last))){if(!out.next&&!out.done){if(m)out.next=m[1].trim();else out.done=true;}drop.add(i);said.unshift(raw.trim());continue;}
   if(/^(?:>|"|“)/.test(last)||last.includes(' — '))continue;break;}
  if(!drop.size)return {body:s};
  return {...out,body:L.filter((_,i)=>!drop.has(i)).join('\n').trimEnd().replace(/\n{3,}/g,'\n\n').trim(),line:said.join(' · ')};}
 function batonTo(next,sid){const w=next.toLowerCase().trim().replace(/^@+/,'');if(['all','everyone','teammates'].includes(w))return 'teammates';
  const parts=new Set(w.split(/,|\+|&|\s+and\s+/).map(x=>x.trim().replace(/^@+/,'').trim()).filter(Boolean)),hit=crew().filter(v=>v.route&&v.route!==sid&&parts.has(v.name.trim().toLowerCase()));
  return hit.length===1?hit[0].name:hit.length?'teammates':'';}
 function passText(who,t,frame=''){let body=t;if(body.length>PASS_CAP){body=body.slice(0,PASS_CAP);const cut=Math.max(body.lastIndexOf('\n'),body.lastIndexOf(' '));if(cut>PASS_CAP-300)body=body.slice(0,cut);body=body.trimEnd()+' …';}
  return 'Respond directly to '+who+"'s latest message:\n\n"+frame+body;}
 const PASSED=/^Respond directly to (.{1,120}?)'s latest message:\n\n([\s\S]+)$/;
 const passBusy=()=>Object.values(passing).some(x=>x.busy);
 function passHTML(m,d){
  if(m.id!==lastId||!d.v3||!FINISHED.has(d.state)||!UUID.test(m.id)||!UUID.test(d.recipient)||busy||relayHeld()||current()?.archived)return '';
  const to=passTargets(d.recipient);if(!to.length||!baton(replyText(d)).body)return '';
  const key=m.id+'/'+d.recipient,p=passing[key]||{},choice=passChoice(key,to),chosen=selectedPassTargets(to,choice),label=chosen.length?'Pass to '+chosen.map(nick).join(' and ')+' →':'Pass reply →';
  const pick=to.length>1?'<label class="m2-pass-choice">Pass to <select data-m2-pass-choice="'+esc(key)+'" '+(passBusy()?'disabled':'')+'><option value="">Choose teammate…</option>'+to.map(id=>'<option value="'+esc(id)+'" '+(choice===id?'selected':'')+'>'+esc(nick(id))+'</option>').join('')+'<option value="all" '+(choice==='all'?'selected':'')+'>All other teammates</option></select></label>':'';
  return '<div class="m2-pass">'+pick+'<button type="button" class="m2-quiet m2-pass-btn" data-m2-pass data-message="'+esc(m.id)+'" data-slot="'+esc(d.recipient)+'" '+(passBusy()||!chosen.length?'disabled'+(p.busy?' aria-busy="true"':''):'')+' title="Send this reply as a new message'+(frameFor(crew().find(v=>v.slot===d.recipient))?', with a note to verify its claims first':'')+'">'+(p.busy?'Passing…':esc(label))+'</button>'+(p.error?'<span class="m2-turn-error" role="alert">'+esc(p.error)+'</span>':'')+'</div>';
 }
 async function passReply(b){
  const mid=b.dataset.message,sid=b.dataset.slot,key=mid+'/'+sid,here=room;if(busy||relayHeld()||passBusy()||current()?.archived||mid!==lastId||!UUID.test(mid)||!UUID.test(sid))return;delete relayEnd[here];
  const d=messages().find(x=>x.id===mid)?.deliveries?.find(x=>x.recipient===sid),to=selectedPassTargets(passTargets(sid),passChoice(key,passTargets(sid))),t=d&&FINISHED.has(d.state)?baton(replyText(d)).body:'';if(!to.length||!t)return;
  passing={[key]:{busy:true}};paint();
  // An Advisory, Sandbox or fallen-back seat's reply travels in a skeptical frame naming the model it actually served from.
  const id=crypto.randomUUID(),body={schema:'ade-message-send/3',id,room_id:here,text:passText(nick(sid),t,frameFor(crew().find(v=>v.slot===sid))),attachments:[],slot_ids:[...to].sort(),room_sharing:to.length>1&&shareFor(to,sharing()),memory_preview_id:null};
  try{const v=await json('/api/messages/send',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify(body)});if(v?.id!==id||v.state!=='SAVED')throw Error('The save was not confirmed.');passing={};follow=true;}
  catch(e){let saved=false;try{const st=await json('/api/messages/status?id='+id);saved=st?.id===id&&st.state==='SAVED';}catch{}
   const why=e instanceof SyntaxError||e?.name==='AbortError'?'':plain(e?.message,200);passing=saved?{}:{[key]:{error:'Could not pass this reply'+(why?': '+why:'. Try again.')}};if(saved)follow=true;}
  paint();if(!passing[key])await refresh();
 }
 // Live relay state for one chat. Read once per chat, then on every refresh while a relay runs there.
 // A chat counts as read only after a valid answer, so a dropped request is simply tried again on the next refresh.
 async function syncRelay(id=room){if(!v3.on||!UUID.test(id))return;try{const r=readRelay(await json('/api/messages/relay?room_id='+id),id);if(r){setRelay(id,r);relaySeen.add(id);}}catch{}}
 // When a collaboration ends, one calm line says how; it clears on the next edit, send or chat switch.
 const RELAY_END={COMPLETED:r=>r.hop>1?'Collaboration finished · '+r.hop+' hops':'Collaboration finished · back to you',STOPPED:()=>'Collaboration stopped.',ERROR:()=>'Collaboration stopped early — check the turn status above.'};
 function setRelay(id,r){const was=relays[id];relays[id]=r;if(r.active||r.paused)delete relayEnd[id];else if((was?.active||was?.paused)&&RELAY_END[r.state])relayEnd[id]=RELAY_END[r.state]({...r,hop:r.hop||was.hop||1});}
 // Stop ends a running or paused collaboration; Continue lets a paused one take more handoffs.
 async function relayCall(kind){
  const here=room;if(relayAct||!relayHeld(here)||kind==='continue'&&!relayOf(here)?.paused)return;relayAct=kind;relayNote='';paint();
  try{const v=await json('/api/messages/relay/'+kind,{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify({room_id:here})});
   if(kind==='stop'){if(v?.stopped!==true)throw Error('The stop was not confirmed.');setRelay(here,{...relayOf(here),active:false,paused:false,state:'STOPPED'});}
   else{const r=readRelay(v,here);if(!r?.active)throw Error('Continuing was not confirmed.');setRelay(here,r);}}
  catch(e){const why=e instanceof SyntaxError||e?.name==='AbortError'?'':plain(e?.message,200);relayNote=(kind==='stop'?'Could not stop':'Could not continue')+(why?': '+why:'. Try again.');}
  finally{relayAct='';paint();}
  if(!relayNote){await syncRelay(here);await refresh();}
 }
 function relayHTML(r){const who=r.slots.map(nick).join(' + ');
  const btn=(k,label,doing,icon)=>'<button type="button" class="m2-quiet m2-bordered m2-relay-'+k+'" data-m2-relay-'+k+' '+(relayAct?'disabled'+(relayAct===k?' aria-busy="true"':''):'')+'>'+icon+'<span>'+(relayAct===k?doing:label)+'</span></button>';
  return (r.paused?'':'<i></i>')+'<span class="m2-relay-label">'+(r.paused?'Paused at '+r.hop+' handoffs':'Collaborating · Hop '+r.hop+(who?' · '+esc(who):''))+'</span><span class="m2-grow"></span>'+(relayNote?'<span class="m2-turn-error" role="alert">'+esc(relayNote)+'</span>':'')+(r.paused?btn('continue','Continue','Continuing…',ICON.send):'')+btn('stop','Stop','Stopping…',ICON.stop);}
 // Pills: any mix, including none. None picked is held here only; the saved draft keeps its last real pick.
 function pick(next){const reach=routed();next=[...new Set(next)].filter(p=>reach.includes(p)).sort();
  if(!next.length){cleared.add(room);keys.recipients='';paint();return;}
  const was=cleared.delete(room);if(canonical(next)!==canonical(value().recipients))edit({recipients:next});else if(was){keys.recipients='';paint();}}
 const togglePick=route=>{const now=picked();pick(now.includes(route)?now.filter(x=>x!==route):[...now,route]);};
 // The @ picker follows the word being typed right before the caret.
 function mentionQuery(){if(value().pending)return null;const pos=text.selectionStart;if(pos!==text.selectionEnd)return null;
  const m=/(^|[\s(])@([^\s@]{0,28})$/.exec(text.value.slice(0,pos));if(!m)return null;const q=m[2].toLowerCase(),mates=crew().filter(v=>v.route);
  const opts=[...mates.map(v=>({label:v.name,v})),...(mates.length>1?[{label:'all'}]:[])].filter(o=>o.label.toLowerCase().startsWith(q)).slice(0,10);
  return opts.length?{start:pos-m[2].length-1,end:pos,opts,i:0}:null;}
 function mentionPick(i){const p=picker,o=p?.opts[i];if(!o)return;const t=text.value.slice(0,p.start)+'@'+o.label+' '+text.value.slice(p.end),at=p.start+o.label.length+2;
  picker=null;text.value=t;text.setSelectionRange(at,at);text.focus();grow();paintPicker();edit({text:t});}
 // @ picker: a short list over the message while a mention is being typed. Painted on its own so it never rewrites the message box.
 function paintPicker(){const pk=query('.m2-mention');pk.hidden=!picker||view!=='chat'||text.disabled;
  if(picker)once('picker',[picker.opts.map(o=>o.label),picker.i],()=>{pk.innerHTML=picker.opts.map((o,i)=>'<button type="button" role="option" tabindex="-1" data-m2-mention="'+i+'" aria-selected="'+(i===picker.i)+'">'+(o.v?stack([o.v]):'<span class="m2-mention-all">@</span>')+'<span>'+esc(o.label)+'</span>'+(o.v?'':'<small>everyone in this chat</small>')+'</button>').join('');});else keys.picker='';}
 function grow(){text.style.height='auto';text.style.height=Math.min(text.scrollHeight,Math.round(innerHeight*.36))+'px';}
 function messageHTML(m){
  const to=(m.recipients||[]),open=openDetails.has(m.id),body=String(m.body||''),hand=HANDOFF.exec(body),together=!!hand||COLLAB_SUFFIX.test(body),hop=hand?Number(hand[1]):1;
  // The checkpoint hint Cairn may add (Phase B) is shown as one quiet tag; Details keeps the exact text.
  const plainBody=body.replace(COLLAB_SUFFIX,''),checked=CHECKPOINT.test(plainBody),shownBody=plainBody.replace(CHECKPOINT,''),seed=hand?null:SEED.exec(body);
  // Directive lines are read, not shown: NEXT:/DONE in a collaboration, HANDOFF_READY: anywhere. The meta line says what they did.
  const batons=Object.fromEntries((m.deliveries||[]).filter(d=>d.v3&&FINISHED.has(d.state)&&(d.replies||[]).length).map(d=>[d.recipient,baton(replyText(d),together)]).filter(([,b])=>together||b.line));
  const batonNote=d=>{const b=batons[d.recipient];if(!b)return '';const to=b.next?batonTo(b.next,d.recipient):'';return (to?'<span class="m2-baton" data-baton="next">· Passed to '+esc(to)+' →</span>':together&&hop>1&&!b.hasReady?'<span class="m2-baton" data-baton="done">· Done</span>':'')+(b.hasReady?'<span class="m2-baton" data-baton="ready" title="'+esc(b.ready||'No summary given')+'">· Ready for a fresh seat</span>':'');};
  const pictures=(m.attachments||[]).map(a=>'<figure><img loading="lazy" src="/api/messages/image?id='+esc(m.id)+'&amp;position='+Number(a.position)+'" alt="'+esc(a.name)+'"><figcaption>'+esc(a.name)+'</figcaption></figure>').join('');
  const replies=(m.deliveries||[]).map(d=>{const has=(d.replies||[]).length>0,who=crew().find(v=>v.route===d.recipient);
   return '<section class="am-reply m2-reply" data-state="'+esc(d.state)+'"'+(d.error?' data-error="'+esc(d.error)+'"':d.detail&&d.v3&&!has?' data-error="hint"':'')+'><button type="button" class="m2-stone" '+(who?'data-m2-slot="'+esc(who.slot)+'"':'data-m2-mate="'+esc(d.recipient)+'"')+' aria-label="Open '+esc(nick(d.recipient))+'">'+portrait(seat(d.recipient))+'</button><div class="m2-reply-body"><h3>'+esc(nick(d.recipient))+(has?'':d.v3&&live[d.recipient]?.message===m.id?activityChip(live[d.recipient],d.recipient):' <span class="m2-state">'+esc(deliveryLabel(d,nick(d.recipient)))+'</span>')+'</h3>'+(!has&&d.v3&&live[d.recipient]?.message===m.id?stepsList(live[d.recipient],d.recipient):'')+
    (batons[d.recipient]?.line?mdSlot(batons[d.recipient].body):(d.replies||[]).map(r=>mdSlot(r.text)).join(''))+(d.v3&&has?replyPictures(d.replies.map(r=>r.text),d.recipient):'')+(has?usedTools(m,d):turnHTML(m,d)+recoveryHTML(m,d))+(has&&d.v3?'<div class="m2-meta"><span>'+esc(deliveryLabel(d,nick(d.recipient)))+'</span>'+batonNote(d)+'</div>'+passHTML(m,d):has?'<div class="m2-meta"><span>'+esc(deliveryLabel(d))+'</span><button type="button" class="m2-link" data-m2-reply="'+esc(m.id)+'" data-seat="'+esc(d.recipient)+'">Open full reply</button></div>':'')+'</div></section>';}).join('');
  const details=open?'<div class="m2-details"><p>'+esc(m.capture?.detail||'Capture check pending.')+'</p>'+(m.attachments?.length?'<p>Pictures are saved locally as file references; opening is not verified by this view.</p>':'')+(m.deliveries||[]).flatMap(d=>(d.replies||[]).map(r=>'<p>'+name(d.recipient)+' reply: '+esc(r.capture?.detail||'Capture check pending.')+'</p>')).join('')+contextView(m.request_v2)+sharedView(m.context3,nick)+
   (together||checked||seed||Object.values(batons).some(b=>b.line)?'<details class="m2-verbatim"><summary>'+(together?'Exact collaboration text':'Exact text')+'</summary><pre class="m2-pack">'+esc(body)+'</pre>'+Object.entries(batons).filter(([,b])=>b.line).map(([sid,b])=>'<p>'+esc(nick(sid))+' ended with <code>'+esc(b.line.slice(0,200))+'</code></p>').join('')+'</details>':'')+'<p class="m2-id">Message '+esc(m.id)+'</p></div>':'';
  // A fresh seat's or a branch room's opening message is a slim divider row too, with its seed text one click away.
  if(seed){const branch=seed[1]==='branch',label=branch?'Branched · '+seed[2]:'Fresh seat for '+seed[2].replace(/ · Fresh context$/,'');
   return '<article class="am-message m2-message" data-seed="'+(branch?'branch':'seat')+'"><div class="m2-handoff m2-seed"><p class="m2-handoff-head"><i></i><span>'+esc(label)+'</span><time datetime="'+esc(m.created)+'">'+esc(clock(m.created))+'</time><button type="button" class="m2-link" data-m2-details="'+esc(m.id)+'" aria-expanded="'+open+'">Details</button></p><details class="m2-passed" data-m2-passed="'+esc(m.id)+'"'+(passOpen.has(m.id)?' open':'')+'><summary>Show seed text</summary><p class="m2-body">'+esc(seed[3])+'</p></details>'+details+'</div>'+replies+'</article>';}
  // A teammate-to-teammate handoff is a slim quiet row, not an owner bubble. Its text stays one click away.
  if(hand){const shown=hand[4].replace(COLLAB_SUFFIX,'').replace(/\n\nRespond directly to the handoff above\.\s*$/,'');
   return '<article class="am-message m2-message" data-handoff="'+hop+'"><div class="m2-handoff"><p class="m2-handoff-head"><i></i><span>'+esc(hand[2])+' → '+esc(hand[3])+'</span><b>Hop '+hop+'</b><time datetime="'+esc(m.created)+'">'+esc(clock(m.created))+'</time><button type="button" class="m2-link" data-m2-details="'+esc(m.id)+'" aria-expanded="'+open+'">Details</button></p><details class="m2-passed" data-m2-passed="'+esc(m.id)+'"'+(passOpen.has(m.id)?' open':'')+'><summary>Show handoff text</summary><p class="m2-body">'+esc(shown)+'</p></details>'+details+'</div>'+replies+'</article>';}
  // A passed reply keeps its full text on the wire; here it shows as one line with the text tucked away.
  const passed=PASSED.exec(body),said=passed?'<p class="m2-passed-head">Passed '+esc(passed[1])+"'s reply to "+esc(to.map(nick).join(' + '))+'</p><details class="m2-passed" data-m2-passed="'+esc(m.id)+'"'+(passOpen.has(m.id)?' open':'')+'><summary>Show passed text</summary><p class="m2-body">'+esc(passed[2])+'</p></details>':'<p class="m2-body">'+esc(shownBody)+'</p>';
  return '<article class="am-message m2-message"'+(together?' data-collab':'')+'><div class="m2-you"><div class="m2-bubble"'+(passed?' data-passed':'')+'>'+said+(pictures?'<div class="m2-pictures">'+pictures+'</div>':'')+'</div><div class="m2-meta"><strong>You</strong><span>to '+esc(to.map(nick).join(' + '))+'</span>'+(checked?'<span class="m2-ck" title="Cairn added a short checkpoint hint for a teammate near its context limit. Details shows the exact text.">· Checkpoint hint</span>':'')+'<time datetime="'+esc(m.created)+'">'+esc(clock(m.created))+'</time><button type="button" class="m2-link" data-m2-details="'+esc(m.id)+'" aria-expanded="'+open+'">Details</button></div>'+details+'</div>'+replies+'</article>';
 }
 const drawerHead=(eyebrow,title)=>'<header><div><div class="ca-eyebrow">'+eyebrow+'</div><h2>'+title+'</h2></div><button type="button" class="m2-icon" data-m2-drawer="" aria-label="Close">'+ICON.close+'</button></header>';
 function drawerHTML(){
  const usage=data.attachment_usage,sizes=host?.storage,members=data.members.map(m=>'<div class="m2-fact"><strong>'+esc(nick(m.id))+(nick(m.id)===name(m.id)?'':' · '+name(m.id))+'</strong><p>'+esc(m.native_title?.verified?m.native_title.title:m.label||name(m.id))+'</p><p>'+esc(m.model||'Unknown model')+' · '+esc(m.available?'Connected to this workspace':m.reason||'Unavailable')+'</p><p class="m2-id">Native chat '+esc(m.native_id)+'</p></div>').join('');
  const pauses=Object.entries(data.dispatch_by_recipient||{}).filter(([,d])=>d.state==='PAUSED').map(([s,d])=>'<p>'+name(s)+': '+esc(d.detail)+'</p>').join(''),g=engineStatus('gemini');
  return drawerHead('Inspector','Workspace details')+'<div class="m2-drawer-body">'+
   (reply?'<section class="m2-retained"><h3>Full reply from '+esc(nick(reply.recipient))+'</h3>'+(reply.observation?.text?mdSlot(reply.observation.text):'<p class="m2-body">This observation contains no assistant text.</p>')+'<p class="m2-id">'+esc(reply.observation?.capture?.detail||'Capture check pending.')+'</p>'+(reply.next?'<button type="button" class="m2-quiet" data-m2-next '+(historyBusy?'disabled':'')+'>Continue reading</button>':'<p class="m2-id">End of this reply.</p>')+'<button type="button" class="m2-quiet" data-m2-reply-close>Close reply</button></section>':'')+
   '<details open><summary>Status</summary><p>'+esc(health()||connection||maintenanceLabel(data.maintenance_worker?.state))+'</p><p>'+esc(readinessLabel(data.maintenance_worker?.claude_watch))+'</p>'+(hostWatch('gemini')?'<p>'+esc(readinessLabel(hostWatch('gemini'),'gemini'))+'</p>':'')+pauses+'</details>'+
   '<details open><summary>Connected chats</summary>'+(v3.on?crew().map(v=>'<div class="m2-fact m2-slot-fact"><strong>'+esc(v.name)+(v.name===ENGINES[v.provider]?'':' · '+esc(ENGINES[v.provider]||''))+'</strong><p>'+scopeTag(v)+'</p>'+resumeHTML(v)+ctxFacts(v)+standingHTML(v)+lineageHTML(v)+handoffButton(v)+'</div>').join(''):'')+members+(admitted('gemini')||v3.on&&crew().some(v=>v.provider==='gemini')?'':'<div class="m2-fact"><strong>Gemini</strong><p>'+esc(g.short)+'.</p></div>')+'</details>'+
   '<details><summary>Storage and limits</summary><p>'+(usage?'Pictures: '+(usage.bytes/1048576).toFixed(2)+' MiB used + '+(usage.reserved_bytes/1048576).toFixed(2)+' MiB reserved of '+(usage.limit/1048576)+' MiB.':'Picture storage is not verified.')+'</p><p>Up to 4 PNG/JPEG/WebP pictures per message · 5 MiB each · 10 MiB per message · text up to 24,000 UTF-8 bytes.</p>'+(sizes?'<p>Application: '+esc(mib(sizes.app_bytes))+' · Saved data: '+(sizes.data.complete?'':'at least ')+esc(mib(sizes.data.bytes))+'</p><p class="m2-id">'+Number(sizes.app_bytes).toLocaleString()+' + '+Number(sizes.data.bytes).toLocaleString()+' bytes</p>':'')+(host?.release?'<p>Version '+esc(host.release)+'</p>':'')+'</details>'+
   '<details><summary>Chats and context</summary><p>Chats organize this workspace. They share the same connected chats and do not isolate their context.</p><p>When you message two teammates, the next send may include the other’s latest finished reply from this chat. Each message’s Details show exactly what was included.</p></details>'+
   '<details><summary>Pictures and privacy</summary><p>Pictures you send are opened by the assistant you pick and go to its model provider, like your text; ADE keeps the image files only on this PC.</p><p>Cairn stores text and image metadata, not image bytes. Unsent picture drafts stay in this browser on this PC: up to 20 MiB across 128 room records, separate from the 100 MiB ADE attachment cap. To clear an editable draft, erase its text and remove each picture. A confirmed save clears that browser draft. An uncertain request stays retained until its result is resolved. No automatic eviction.</p></details>'+
   '<details class="m2-prefs"><summary>Preferences</summary><h3>Collaboration defaults</h3><p>For every chat on this PC. A chat can set its own in Context.</p>'+collabRows('global',collabDefaults())+
    '<h3>Context &amp; handoff defaults</h3><p>When a teammate’s own context fills up. Each teammate’s rock and each chat’s Context can set their own.</p>'+collabRows('global',collabDefaults(),HANDOFF_ROWS)+'<p class="m2-hint">'+esc(policyText(collabDefaults()))+'. The soft checkpoint zone opens 20 points before the target.</p>'+'<h3>Seat trust</h3><p>How far teammates trust each other’s replies. Each teammate’s rock sets its standing: Trusted peer, Advisory or Sandbox.</p>'+collabRows('global',collabDefaults(),TRUST_ROWS)+'<p class="m2-hint">'+(guardOn()?'On: Advisory replies reach teammates with a note to verify them first, Sandbox replies are never quoted, and a seat that silently falls back to a smaller model steps down to Advisory.':'Off: every seat is a peer and no fallback is flagged. Your teammates keep their standing for when you switch it back on.')+'</p>'+'<p class="m2-hint">Shortcuts in the composer: Alt+1…Alt+9 picks or drops a teammate, Alt+Shift+1…9 sends to just that one, Alt+A picks everyone. Type @ to mention someone for one message.</p></details>'+
   '<details><summary>Appearance</summary><div class="m2-pills"><button type="button" data-m2-theme="dusk" aria-pressed="'+(root.dataset.theme==='dusk')+'">Dusk</button><button type="button" data-m2-theme="dawn" aria-pressed="'+(root.dataset.theme==='dawn')+'">Dawn</button></div><p>Choose a teammate in the sidebar to change its rock, color, name and how it acts.</p></details></div>';
 }
 // Collaboration settings rows, shared by Preferences (global defaults) and Context (this chat only).
 const COLLAB_ROWS=[['collaborate','Collaborate in 2+ teammate chats',[[true,'On'],[false,'Off']]],['max_hops','Max handoffs before pause',HOP_CHOICES.map(n=>[n,n===null?'Unlimited':String(n)])],['recipients','Default recipients',[['sticky','Sticky pills'],['unselected','Unselected (@mention first)']]]];
 const HANDOFF_KEYS=['handoff','target','token_cap'];
 const TRUST_ROWS=[['trust_guard','Seat trust tiers & fallback guard',[[true,'On'],[false,'Off']]]];
 const HANDOFF_ROWS=[['handoff','Handoff policy',HANDOFF_POLICIES.map(p=>[p,POLICY_LABEL[p]])],['target','Target limit (% of each model’s own window)',TARGET_CHOICES.map(n=>[n,n+'%'])],['token_cap','Optional token cap',CAP_CHOICES.map(n=>[n,n===null?'Off':kfmt(n)])]];
 const collabRows=(scope,now,rows=COLLAB_ROWS)=>rows.map(([k,label,opts])=>'<div class="m2-field m2-collab-row"><span>'+label+'</span><div class="m2-pills" role="group" aria-label="'+label+'">'+opts.map(([v,l])=>'<button type="button" data-m2-cset="'+esc(scope+'|'+k+'|'+JSON.stringify(v))+'" aria-pressed="'+(now[k]===v)+'">'+l+'</button>').join('')+'</div></div>').join('');
 function setCollab(scope,k,v){
  if(scope==='global'){if(!saveCollabDefaults({[k]:v}).persisted)problem='Could not keep this preference in this browser. It applies until you reload.';if(k==='trust_guard')pushPolicy(v===true);}
  else if(k==='trust_guard')return;
  else{const own={...ctx().collab};if(k==='reset'||k==='reset_handoff'){for(const x of Object.keys(own))if((k==='reset_handoff')===HANDOFF_KEYS.includes(x))delete own[x];}else if(collabDefaults()[k]===v)delete own[k];else own[k]=v;saveContext({collab:own});}
  // Default recipients takes effect right away in the open chat when nothing is typed yet.
  const r=collab().recipients;if(!value().pending&&!value().text.trim()){if(r==='unselected')cleared.add(room);else cleared.delete(room);}
  keys.drawer='';keys.recipients='';paint();}
 // Context: quiet by default. Normal Cairn mode adds nothing; everything else is opt-in per chat.
 function contextHTML(){
  const c=ctx(),team=crew(),share=sharing(),acts=team.some(v=>v.personality.trim()||v.instructions.trim()),custom=c.sharing!==null||c.prefeed.mode!=='off'||acts,typed=value().text.trim();
  const pills=(attr,list,now)=>'<div class="m2-pills" role="group">'+list.map(([k,label])=>'<button type="button" '+attr+'="'+k+'" aria-pressed="'+(String(now)===String(k))+'">'+label+'</button>').join('')+'</div>';
  const pack=v=>{const r=memory.packs[v.provider];if(c.prefeed.mode==='off')return '<p>Nothing.</p>';
   if(memory.v3){const m=memory.v3;if(!m.slot_ids.includes(v.slot))return '<p>Not in this preview. Preview again for the teammates you are messaging.</p>';
    return '<pre class="m2-pack">'+esc(m.rendered||'No evidence fits this context size.')+'</pre><p class="m2-id">'+m.source_ids.length+' source records · '+m.tokens_used+' of '+m.tokens+' tokens · this exact pack is attached to your next message</p><details><summary>Preview provenance</summary><pre class="m2-pack">'+esc(JSON.stringify({preview_id:m.preview_id,revision:m.revision,provenance:m.provenance,source_ids:m.source_ids,rendered_sha256:m.rendered_sha256},null,2))+'</pre></details>';}
   if(!r)return '<p>'+(memory.busy?'Reading…':'Press Preview memory to see the exact pack.')+'</p>';
   return '<pre class="m2-pack">'+esc(r.rendered||'No evidence fits this context size.')+'</pre><p class="m2-id">Keyword-only retrieval · '+r.source_ids.length+' source records · newest '+esc(r.freshness.newest_node_utc||'none')+'</p><details><summary>Source evidence</summary>'+['results','corrections','linked'].flatMap(g=>r.pack[g].map(row=>'<p class="m2-id">'+esc(row.id)+' · '+g+'</p><p>'+esc(row.text||row.gist)+'</p>')).join('')+'</details><details><summary>Preview provenance</summary><pre class="m2-pack">'+esc(JSON.stringify({binding:r.binding,provenance:r.provenance,source_ids:r.source_ids,rendered_sha256:r.rendered_sha256,preview_only:true,dispatched:false,saved:false},null,2))+'</pre></details>';};
  const iso=share&&!shareFor(targets(),true);
  const receives=team.map(v=>{const others=team.filter(o=>o.slot!==v.slot&&o.route&&targets().includes(o.route)),act=[v.personality.trim()&&'Personality: '+v.personality.trim(),v.instructions.trim()&&'Working instructions: '+v.instructions.trim()].filter(Boolean).join('\n\n');
   return '<section class="m2-receives"><h4>'+portrait(v)+'<span>'+esc(v.name)+'</span>'+(v.route?'':'<small>'+esc(statusOf(v).short)+'</small>')+'</h4><dl><dt>Your message</dt><dd>'+(typed?'<p class="m2-body">'+esc(typed.slice(0,400))+(typed.length>400?'…':'')+'</p>':'<p>Exactly what you type. Nothing typed yet.</p>')+'</dd>'+
    '<dt>From the chat</dt><dd><p>'+(iso&&others.length&&v.route?'Nothing. A Sandbox teammate is in this send, so room sharing is off for it.':share&&others.length&&v.route?'The latest finished reply from '+esc(others.map(o=>o.name).join(' and '))+' in this chat, when there is one. Each message’s Details show the exact text.':'Nothing.')+'</p></dd>'+
    '<dt>How they act</dt><dd>'+(act?'<p class="m2-body">'+esc(act.slice(0,600))+(act.length>600?'…':'')+'</p>'+(can('persona')?'':'<p class="m2-hint">Saved with this teammate. Delivered once this workspace supports it.</p>'):'<p>Nothing. Normal Cairn behavior.</p>')+'</dd>'+
    '<dt>Cairn Memory</dt><dd>'+pack(v)+'</dd></dl></section>';}).join('');
  return drawerHead('Context','What teammates receive')+'<div class="m2-drawer-body m2-context-body"><p class="m2-mode" data-custom="'+custom+'"><i></i>'+(custom?'Custom context is set for this chat.':'Normal Cairn mode. Nothing extra is added.')+'</p>'+
   '<section><div class="m2-switch-row"><div><h3>Room sharing</h3><p>Teammates see each other’s latest finished reply from this chat.</p></div><button type="button" class="m2-switch" role="switch" aria-checked="'+share+'" aria-label="Room sharing" data-m2-sharing '+(team.length<2?'disabled':'')+'><i></i></button></div>'+
    '<p class="m2-hint">'+(team.length<2?'Off in Solo. It needs two or more teammates.':c.sharing===null?'Automatic: on because this chat has '+team.length+' teammates.':'Set by you for this chat. <button type="button" class="m2-link" data-m2-sharing-auto>Back to automatic</button>')+'</p>'+
    (c.sharing===false&&team.length>1&&!can('sharing_toggle')?'<p class="m2-hint">This workspace still shares the latest reply when you message two teammates. Your choice is saved and applies once the workspace supports it.</p>':'')+'</section>'+
   (guardOn()&&team.some(v=>standingOf(v).tier!=='trusted')?'<section class="m2-trust-own"><h3>Trust standing</h3>'+team.filter(v=>standingOf(v).tier!=='trusted').map(v=>{const s=standingOf(v);
    return '<p>'+portrait(v)+'<span><strong>'+esc(v.name)+'</strong>'+trustBadge(v)+'<small>'+esc(s.fallback?fallbackText(s).replace(/\.?$/,'.')+' Its replies reach teammates with a note to verify them first.':s.tier==='sandbox'?'Isolated: its replies are never quoted to teammates, and a send that includes it goes without room sharing.':'Its replies reach teammates with a note to verify its claims against files and tests first.')+'</small></span></p>';}).join('')+'</section>':'')+
   (team.length>1?'<section class="m2-collab-own"><h3>Collaboration in this chat</h3><p>Teammates may hand the turn to each other when it helps. They never have to.</p>'+collabRows('chat',collab())+
    '<p class="m2-hint">'+(Object.keys(c.collab||{}).some(k=>!HANDOFF_KEYS.includes(k))?'Set by you for this chat. <button type="button" class="m2-link" data-m2-cset="chat|reset|null">Back to default</button>':'Using your defaults from Preferences.')+'</p></section>':'')+
   '<section class="m2-handoff-own"><h3>Context &amp; handoff in this chat</h3><p>When a teammate’s own context fills up. A teammate’s rock can still set its own.</p>'+collabRows('chat',collab(),HANDOFF_ROWS)+
    '<p class="m2-hint">'+(Object.keys(c.collab||{}).some(k=>HANDOFF_KEYS.includes(k))?'Set by you for this chat. <button type="button" class="m2-link" data-m2-cset="chat|reset_handoff|null">Back to default</button>':'Using your defaults from Preferences.')+'</p></section>'+
   '<section><h3>Pre-feed Cairn Memory</h3><p>Give teammates a small pack of your Cairn memories with each message.</p>'+pills('data-m2-prefeed',[['off','Off'],['project','Project'],['query','Custom query']],c.prefeed.mode)+
    (c.prefeed.mode==='query'?'<label class="ca-sr" for="m2-ctx-query">Custom query</label><input type="text" id="m2-ctx-query" maxlength="512" autocomplete="off" placeholder="What should teammates know?" value="'+esc(c.prefeed.query)+'">':'')+
    (c.prefeed.mode==='off'?'':'<div class="m2-field"><span>Size</span>'+pills('data-m2-budget',BUDGETS.map(([n,l])=>[n,l+' · '+(n>=1000?n/1000+'k':n)]),c.prefeed.tokens)+'</div>'+(can('prefeed')?'':'<p class="m2-hint">Saved for this chat. Messages go out without the pack until this workspace supports pre-feed.</p>'))+'</section>'+
   '<details class="m2-preview"'+(keys.previewOpen?' open':'')+'><summary>Preview what they’ll receive</summary>'+(c.prefeed.mode==='off'?'':'<div class="m2-preview-actions"><button type="button" class="m2-quiet m2-bordered" data-m2-memory '+(memory.busy?'disabled':'')+'>'+(memory.busy?'Reading memory…':'Preview memory')+'</button>'+(c.prefeed.mode==='project'?'<span class="m2-hint">Uses your current message as the question.</span>':'')+'</div>')+
    (memory.status?'<p role="status">'+esc(memory.status)+'</p>':'')+receives+'</details>'+
   '<p class="m2-hint m2-foot-note">Preview only. Opening this panel sends and saves nothing.</p></div>';
 }
 function waysHTML(){
  const now=canonical(crew().map(v=>v.teammate).sort()),is=list=>now===canonical(list.map(canonId).sort()),lib=id=>teammate(id);
  const use=(list,label='Use in this chat')=>is(list)?'<span class="m2-state">In use in this chat</span>':'<button type="button" class="m2-quiet m2-bordered" data-m2-way="'+list.map(canonId).join(',')+'">'+label+'</button>';
  const card=(title,list,body,action)=>'<article class="m2-way" data-current="'+(list.length>0&&is(list))+'">'+stack(list.map(lib),'ca-stack-large')+'<div><h3>'+title+'</h3><p>'+body+'</p>'+action+'</div></article>';
  const solo=Object.keys(ENGINES).map(id=>'<button type="button" class="m2-solo" data-m2-way="'+id+'" aria-pressed="'+is([id])+'" title="'+esc(engineStatus(id).long)+'">'+portrait(lib(id))+'<span>'+esc(lib(id).name)+'</span></button>').join('');
  return '<div class="m2-ways-inner"><div class="ca-eyebrow">Ways to work</div><h2>How should this chat work?</h2><p class="m2-lede">Pick who is in this chat. You can still choose who gets each message from the composer.</p><div class="m2-way-grid">'+
   '<article class="m2-way" data-current="'+(crew().length===1)+'">'+stack([crew().length===1?crew()[0]:lib('codex')],'ca-stack-large')+'<div><h3>Solo</h3><p>One teammate, one thread. Good for building, review and quick questions.</p><div class="m2-solo-row">'+solo+'</div></div></article>'+
   card('Guided Relay',['codex','claude'],'Two teammates. On your next message each one also sees the other’s latest finished reply from this chat, so they build on each other.',use(['codex','claude']))+
   card('Three-Stone Cairn',['codex','claude','gemini'],esc(lib('codex').name)+', '+esc(lib('claude').name)+' and '+esc(lib('gemini').name)+' together. '+chip({...lib('gemini'),route:admitted('gemini')?'gemini':null}),use(['codex','claude','gemini']))+
   '<article class="m2-way"><span class="m2-way-plus">'+ICON.plus+'</span><div><h3>Custom teammates</h3><p>Mix any teammates from your library, including two on the same engine with different models or roles.</p><button type="button" class="m2-quiet m2-bordered" data-m2-new="custom">Build a chat</button></div></article></div>'+
   (shelf?.length?'<h3 class="m2-shelf-title">Saved ways to work</h3><div class="m2-shelf">'+shelf.map(e=>'<article><strong>'+esc(e.name)+'</strong><span class="m2-state">'+esc(e.status)+'</span><p>'+esc(e.summary)+'</p></article>').join('')+'</div>':'')+
   '<button type="button" class="m2-quiet" data-m2-view="chat">'+ICON.back+'<span>Back to the conversation</span></button></div>';
 }
 function teamHTML(){
  const here=new Set(crew().map(v=>v.teammate)),full=crew().length>=LIMITS.slots;
  return '<div class="m2-ways-inner"><div class="ca-eyebrow">My teammates</div><h2>Your reusable teammates</h2><p class="m2-lede">A teammate is a stone, a name, a role and, if you like, how it acts. Use one in any chat; change it there without changing it here.</p><div class="m2-mate-grid">'+
   teamLibrary().map(t=>'<article class="m2-mate"><button type="button" class="m2-mate-open" data-m2-mate="'+esc(t.id)+'" aria-label="Edit '+esc(t.name)+'">'+portrait(t)+'<span><strong>'+esc(t.name)+'</strong><small>'+esc(t.job)+' · '+ENGINES[t.provider]+(t.model?' · '+esc(t.model):'')+'</small>'+(t.personality.trim()||t.instructions.trim()?'<small>Has its own way of acting</small>':'')+'</span></button>'+
    (here.has(t.id)?'<span class="m2-state">In this chat</span>':'<button type="button" class="m2-quiet m2-bordered" data-m2-join="'+esc(t.id)+'" '+(full?'disabled':'')+'>Add to this chat</button>')+'</article>').join('')+
   '<article class="m2-mate m2-mate-new"><button type="button" class="m2-mate-open" data-m2-mate-new>'+ICON.plus+'<span><strong>New teammate</strong><small>For example an Opus Reviewer or a Sonnet Builder</small></span></button></article></div>'+
   '<p class="m2-hint">'+esc(library.mode==='server'?'Saved in Cairn on this PC.':library.mode==='checking'?'Checking where teammates are saved…':'Saved in this browser only. Cairn’s teammate store is not switched on in this workspace.')+(library.note?' '+esc(library.note):'')+'</p>'+
   '<button type="button" class="m2-quiet" data-m2-view="chat">'+ICON.back+'<span>Back to the conversation</span></button></div>';
 }
 // ----- Sheets: teammate editor, new chat, add a teammate -----
 const sheetHead=(eyebrow,title,preview='')=>'<header>'+preview+'<div><div class="ca-eyebrow">'+eyebrow+'</div><h2 id="m2-sheet-title">'+title+'</h2><p class="m2-sheet-sub"></p></div><button type="button" class="m2-icon" data-m2-sheet-close aria-label="Close">'+ICON.close+'</button></header>';
 const sheetWrap=(inner,cls='')=>'<section class="m2-sheet '+cls+'" role="dialog" aria-modal="true" aria-labelledby="m2-sheet-title">'+inner+'</section>';
 const step=(n,label)=>'<h3><b>'+n+'</b> '+label+'</h3>';
 function editorHTML(){
  const d=sheet,chat=d.scope==='chat';
  return sheetWrap(sheetHead(chat?'Teammate in this chat':d.isNew?'New teammate':'My teammate',esc(d.name||'New teammate'),'<span class="m2-sheet-preview"></span>')+
   '<div class="m2-sheet-body">'+
   '<section>'+step(1,'Rock')+'<div class="m2-rocks" role="group" aria-label="Choose a rock">'+ROCK_NAMES.map(a=>'<button type="button" data-m2-art="'+a+'"><span></span><small>'+a[0].toUpperCase()+a.slice(1)+'</small></button>').join('')+'</div></section>'+
   '<section>'+step(2,'Color')+'<div class="m2-colors"><input type="color" id="m2-color" aria-label="Pick any color"><input type="text" id="m2-hex" maxlength="7" placeholder="#a9b8a4" aria-label="Hex color" spellcheck="false" autocomplete="off"><button type="button" class="m2-quiet" data-m2-original>Original color</button><span class="m2-swatches" role="group" aria-label="Suggested colors">'+SWATCHES.map(c=>'<button type="button" data-m2-swatch="'+c+'" style="background:'+c+'" aria-label="'+c+'"></button>').join('')+'</span></div></section>'+
   '<section>'+step(3,'Name')+'<input type="text" id="m2-nick" maxlength="'+LIMITS.name+'" value="'+esc(d.name)+'" placeholder="For example Opus Reviewer" aria-label="Name shown in Cairn"></section>'+
   '<section>'+step(4,chat?'Engine, model and chat':'Engine and model')+'<div data-m2-engine-box></div></section>'+
   '<section>'+step(5,'Role and how they act')+'<div class="m2-pills" role="group" aria-label="Role">'+SEAT_ROLES.map(j=>'<button type="button" data-m2-job="'+j+'">'+j+'</button>').join('')+'</div>'+
    '<p class="m2-hint">How they act is optional. Leave blank for normal model behavior.</p>'+
    '<label class="m2-field"><span>Personality</span><textarea id="m2-personality" rows="2" maxlength="'+LIMITS.personality+'" placeholder="Tone and style. For example: direct, plain words, short answers.">'+esc(d.personality)+'</textarea></label>'+
    '<label class="m2-field"><span>Working instructions</span><textarea id="m2-instructions" rows="3" maxlength="'+LIMITS.instructions+'" placeholder="How they work. For example: review for bugs first, then style.">'+esc(d.instructions)+'</textarea></label>'+
    '<details class="m2-paste"><summary>Paste from Custom GPT / Gem / Claude Project</summary><p class="m2-hint">Paste that agent’s instructions here to bring it into Cairn. Leave blank for normal model behavior.</p><textarea id="m2-paste" rows="4" maxlength="'+LIMITS.instructions+'" aria-label="Pasted instructions"></textarea><button type="button" class="m2-quiet m2-bordered" data-m2-paste-use>Use as working instructions</button></details></section>'+
   '<section class="m2-ctx-edit">'+step(6,'Context &amp; handoff')+'<p class="m2-hint">What happens when this teammate’s own context fills up. Default follows '+(chat?'this chat, then ':'')+'Preferences.</p>'+hsetRows()+'<p class="m2-hint" data-m2-hnow></p></section>'+
   '<section class="m2-trust-edit">'+step(7,'Trust standing')+'<p class="m2-hint">How far teammates trust this one’s replies. Separate from Read-only or Edit.</p><fieldset class="m2-access m2-trust-pick"><legend class="ca-sr">Trust standing</legend>'+
    TRUST_TIERS.map(k=>'<label><input type="radio" name="m2-trust" value="'+k+'" '+(d.trust===k?'checked':'')+'><span><strong>'+{trusted:'Trusted Peer',advisory:'Advisory / Contributor',sandbox:'Sandbox / Observer'}[k]+'</strong><small>'+{trusted:'A peer. Its replies are shared as they are.',advisory:'Shared with a note to verify its claims first.',sandbox:'Never quoted to teammates. Sends with it skip room sharing.'}[k]+'</small></span></label>').join('')+'</fieldset>'+
    (guardOn()?'':'<p class="m2-hint">Trust tiers are off in Preferences. This standing is kept for when they are on.</p>')+'</section>'+
   '<p class="m2-sheet-error" role="alert" hidden></p></div>'+
   '<footer>'+(chat?'<fieldset class="m2-scope"><legend class="ca-sr">Where to save</legend><label><input type="radio" name="m2-scope" value="chat" '+(d.save==='chat'?'checked':'')+'><span>Apply to this chat only</span></label><label><input type="radio" name="m2-scope" value="library" '+(d.save==='library'?'checked':'')+'><span>Also save to My Teammates library</span></label></fieldset>':'')+
    '<div class="m2-sheet-actions">'+(chat&&crew().length>1?'<button type="button" class="m2-link" data-m2-slot-remove>Remove from this chat</button>':'')+(!chat&&!d.isNew&&!isBuiltIn(d.teammate)?'<button type="button" class="m2-link" data-m2-mate-delete>Delete teammate</button>':'')+'<span class="m2-grow"></span><button type="button" class="m2-quiet" data-m2-sheet-close>Cancel</button><button type="button" class="m2-primary" data-m2-sheet-save>Save</button></div></footer>','m2-sheet-wide');
 }
 const hsetRows=()=>[['handoff','Handoff',HANDOFF_POLICIES.map(p=>[p,POLICY_LABEL[p]])],['target','Target limit',TARGET_CHOICES.map(n=>[n,n+'%'])],['token_cap','Token cap',CAP_CHOICES.map(n=>[n,n===null?'Off':kfmt(n)])]].map(([k,label,opts])=>
  '<div class="m2-field m2-collab-row"><span>'+label+'</span><div class="m2-pills" role="group" aria-label="'+label+'">'+[['default','Default'],...opts].map(([v,l])=>'<button type="button" data-m2-hset="'+esc(k+'|'+JSON.stringify(v))+'">'+l+'</button>').join('')+'</div></div>').join('');
 function engineBoxHTML(){
  const d=sheet,chat=d.scope==='chat',links=linkable(d.provider),m=member(d.provider),title=links[0]?.title;
  const note=can('hybrid')?'':!admitted(d.provider)?ENGINES[d.provider]+' is not connected to this workspace yet. This teammate is saved and joins when it is.':!chat?'':d.mode==='link'?'':'Until Cairn-managed chats are switched on here, messages go to the connected '+ENGINES[d.provider]+' chat “'+title+'”. Your choice is saved.';
  const linked=chat&&d.mode==='link'?linkedChat(d.provider,d.link)||{model:''}:null;
  const model=linked?'<label class="m2-field"><span>Model</span><input type="text" id="m2-model" value="'+esc(linked.model||'')+'" placeholder="The linked chat’s own model" readonly aria-readonly="true" data-m2-locked></label>':
   '<label class="m2-field"><span>Model</span><input type="text" id="m2-model" list="m2-models" maxlength="'+LIMITS.model+'" value="'+esc(d.model)+'" placeholder="'+esc(m?.model?'Engine default ('+m.model+')':'Engine default')+'" autocomplete="off" spellcheck="false"><datalist id="m2-models">'+models(d.provider).map(x=>'<option value="'+esc(x)+'">').join('')+'</datalist></label>';
  const saved=chat&&d.slot?crew().find(v=>v.slot===d.slot):null;
  return '<div class="m2-pills" role="group" aria-label="Engine">'+Object.entries(ENGINES).map(([k,l])=>'<button type="button" data-m2-provider="'+k+'" aria-pressed="'+(d.provider===k)+'">'+l+'</button>').join('')+'</div>'+
   '<div class="m2-two">'+model+
   '</div>'+
   (chat?hybridPick('m2-mode',d.mode,!links.length)+(links.length?'':emptyLinks('Until then this teammate starts fresh.')):'')+
   (chat&&d.mode==='link'?'<label class="m2-field"><span>Existing chat</span><select id="m2-link"><option value="" '+(linkedChat(d.provider,d.link)?'':'selected')+'>Choose a chat…</option>'+links.map(x=>'<option value="'+esc(x.id)+'" '+(d.link===x.id?'selected':'')+'>'+esc(chatLabel(x))+'</option>').join('')+'</select></label><p class="m2-hint">A linked chat keeps its own model. To use a different model, start a fresh chat.</p>'+(WATCHED.has(d.provider)&&statusOf({...d,route:admitted(d.provider)?d.provider:null}).short==='Not listening'?'<div class="m2-arm-row"><p class="m2-hint">'+esc(ENGINES[d.provider])+' isn’t listening in that chat. Paste this prompt there to wake it.</p>'+armButton(d)+'</div>':''):'')+
   (chat&&d.mode==='fresh'&&saved&&saved.provider===d.provider&&saved.mode==='fresh'&&statusOf(saved).cli?'<p class="m2-hint m2-cli-hint" role="note">'+esc(statusOf(saved).long)+'</p>':'')+
   (chat&&d.mode==='fresh'&&d.provider==='gemini'?geminiSetupHint:'')+
   (chat&&d.mode==='fresh'?folderPick('id="m2-folder"',d.workspace||folders.list[0]?.id)+accessPick(d):'')+
   (saved&&saved.provider===d.provider&&saved.mode===d.mode?resumeHTML(saved):'')+
   (note?'<p class="m2-hint">'+esc(note)+'</p>':'');
 }
 // Fresh by default, link when you want a real desktop chat in the room. Same copy in the editor and New chat.
 const hybridPick=(name,mode,noLinks)=>'<div class="m2-choice m2-hybrid" role="radiogroup" aria-label="Chat"><label><input type="radio" name="'+name+'" value="fresh" '+(mode!=='link'?'checked':'')+'><span><strong>Start a fresh chat</strong><small>Fast, isolated in Cairn · resumable in CLI anytime</small></span></label><label><input type="radio" name="'+name+'" value="link" '+(mode==='link'?'checked':'')+' '+(noLinks?'disabled':'')+'><span><strong>Link an existing chat</strong><small>Connect a real Codex, Claude or Antigravity chat · shows up in both apps</small></span></label></div>';
 const PRESETS={solo:['Solo',[BUILTIN.codex]],relay:['Guided Relay',[BUILTIN.codex,BUILTIN.claude]],cairn:['Three-Stone Cairn',[BUILTIN.codex,BUILTIN.claude,BUILTIN.gemini]],custom:['Custom teammates',null]};
 const autoTitle=ids=>{const names=ids.map(id=>teammate(id)?.name).filter(Boolean);return names.length===1?'Chat with '+names[0]:names.join(' + ');};
 function newChatHTML(){
  const d=sheet,lib=teamLibrary();
  return sheetWrap(sheetHead('New chat','Start a chat','<span class="m2-sheet-preview"></span>')+'<div class="m2-sheet-body">'+
   '<section>'+step(1,'Who is in it')+'<div class="m2-pills" role="group" aria-label="Way to work">'+Object.entries(PRESETS).map(([k,[label]])=>'<button type="button" data-m2-preset="'+k+'">'+label+'</button>').join('')+'</div>'+
    '<div class="m2-pick" role="group" aria-label="Teammates">'+lib.map(t=>'<button type="button" data-m2-pick="'+esc(t.id)+'" title="'+esc(engineStatus(t.provider).long)+'">'+portrait(t)+'<span><strong>'+esc(t.name)+'</strong><small>'+esc(t.job)+' · '+ENGINES[t.provider]+(t.model?' · '+esc(t.model):'')+'</small></span></button>').join('')+'</div><p class="m2-hint" data-m2-pick-note></p></section>'+
   '<section>'+step(2,'Chat')+hybridPick('m2-new-mode',d.mode,false)+'<div data-m2-links></div></section>'+
   '<section>'+step(3,'Name')+'<input type="text" id="m2-new-name" maxlength="80" value="'+esc(d.name)+'" aria-label="Chat name"></section>'+
   '<p class="m2-sheet-error" role="alert" hidden></p></div>'+
   '<footer><div class="m2-sheet-actions"><span class="m2-grow"></span><button type="button" class="m2-quiet" data-m2-sheet-close>Cancel</button><button type="button" class="m2-primary" data-m2-create>Create chat</button></div></footer>','m2-sheet-wide');
 }
 function pickHTML(){
  const here=new Set(crew().map(v=>v.teammate));
  return sheetWrap(sheetHead('In this chat','Add a teammate')+'<div class="m2-sheet-body"><div class="m2-pick" role="group" aria-label="Teammates">'+teamLibrary().filter(t=>!here.has(t.id)).map(t=>'<button type="button" data-m2-join="'+esc(t.id)+'">'+portrait(t)+'<span><strong>'+esc(t.name)+'</strong><small>'+esc(t.job)+' · '+ENGINES[t.provider]+(t.model?' · '+esc(t.model):'')+'</small></span></button>').join('')+
   (teamLibrary().some(t=>!here.has(t.id)&&t.provider==='gemini')?geminiSetupHint:'')+'<button type="button" data-m2-mate-new><span class="m2-way-plus">'+ICON.plus+'</span><span><strong>New teammate</strong><small>Create one and add it here</small></span></button></div></div>');
 }
 // Hand off one seat: a fresh chat takes its place (Cairn archives the old session), or, for a linked chat, a prompt to paste into a new one.
 function handoffHTML(){const d=sheet,v=crew().find(x=>x.slot===d.slot)||{name:'This teammate',provider:'',mode:'fresh'},linked=v.mode==='link',engine=ENGINES[v.provider]||'';
  return sheetWrap(sheetHead('Context &amp; handoff',(linked?'Hand off '+esc(v.name)+'’s context':'Hand off '+esc(v.name)+' to a fresh seat'))+'<div class="m2-sheet-body">'+
   '<p>'+(linked?esc(v.name+' is linked to a real '+engine+' chat, so Cairn cannot start its next session for you. Copy the handoff prompt, paste it into a new chat in the '+engine+' app, then link that chat here.'):esc('Cairn archives this session (its resume command stays under Earlier sessions in the Inspector) and seats a fresh '+engine+' chat in the same place, with the same teammate, folder and access. The summary below is its first message.'))+'</p>'+
   '<label class="m2-field"><span>Summary for the '+(linked?'new chat':'fresh seat')+'</span><textarea id="m2-handoff-summary" rows="8" maxlength="4000" placeholder="What the next session should pick up.">'+esc(d.summary)+'</textarea></label>'+
   (linked?'':'<p class="m2-hint">Leave it empty to seat a fresh chat with no opening message.</p>')+'<p class="m2-sheet-error" role="alert" hidden></p></div>'+
   '<footer><div class="m2-sheet-actions">'+(linked?'<button type="button" class="m2-quiet" data-m2-relink>Link a new chat…</button>':'')+'<span class="m2-grow"></span><button type="button" class="m2-quiet" data-m2-sheet-close>Cancel</button>'+
   (linked?'<button type="button" class="m2-primary" data-m2-handoff-copy aria-live="polite">Copy handoff prompt for new chat</button>':'<button type="button" class="m2-primary" data-m2-handoff-go>Hand off now</button>')+'</div></footer>');}
 function openHandoff(sid,reason){const v=crew().find(x=>x.slot===sid);if(!v||!v3.on)return;const o=offerOf(v);
  showSheet({kind:'handoff',slot:sid,reason:['manual','checkpoint','threshold_confirmed'].includes(reason)?reason:'manual',summary:defaultSummary(v,o)},handoffHTML);query('#m2-handoff-summary')?.focus();}
 async function handoffGo(){const d=sheet,summary=d.summary.trim();if(bytes(summary)>12000){sheetError('The summary is too long. Keep it under 12,000 bytes.');return;}
  if(!idle()){sheetError('Wait until this chat’s turns finish and no collaboration is running, then hand off.');return;}
  const go=query('[data-m2-handoff-go]');if(go){go.disabled=true;go.textContent='Handing off…';}
  if(await doHandoff(d.slot,d.reason,summary))closeSheet();else{sheetError(offerNote);offerNote='';if(go){go.disabled=false;go.textContent='Hand off now';}}}
 // Branch into new room: a separate top-level room with fresh teammates, seeded with a Cairn note and/or a summary. Not a subagent.
 function branchHTML(){const d=sheet;
  return sheetWrap(sheetHead('Branch','Branch into new room','<span class="m2-sheet-preview"></span>')+'<div class="m2-sheet-body"><p class="m2-branch-note" role="note"><b>Starts a separate room with fresh teammates (not a subagent).</b> This chat stays as it is. The new room starts its own fresh chats, and an opening message when you give it a note or a summary.</p>'+
   '<section>'+step(1,'Title')+'<input type="text" id="m2-branch-title" maxlength="80" value="'+esc(d.title)+'" aria-label="New room title"></section>'+
   '<section>'+step(2,'What it starts from')+'<label class="m2-field"><span>Cairn note ID (optional)</span><input type="text" id="m2-branch-note" maxlength="64" value="'+esc(d.note)+'" placeholder="For example f930c58727b4" spellcheck="false" autocomplete="off"></label><label class="m2-field"><span>Seed summary (optional)</span><textarea id="m2-branch-seed" rows="4" maxlength="4000" placeholder="What the new room should pick up.">'+esc(d.seed)+'</textarea></label></section>'+
   '<section>'+step(3,'Fresh teammates')+'<div class="m2-pick" role="group" aria-label="Teammates">'+teamLibrary().map(t=>'<button type="button" data-m2-bpick="'+esc(t.id)+'">'+portrait(t)+'<span><strong>'+esc(t.name)+'</strong><small>'+esc(t.job)+' · '+ENGINES[t.provider]+(t.model?' · '+esc(t.model):'')+'</small></span></button>').join('')+'</div><p class="m2-hint">Each starts a fresh chat in the same project folder, with the access it has in this chat (Read-only otherwise).</p></section>'+
   '<p class="m2-sheet-error" role="alert" hidden></p></div><footer><div class="m2-sheet-actions"><span class="m2-grow"></span><button type="button" class="m2-quiet" data-m2-sheet-close>Cancel</button><button type="button" class="m2-primary" data-m2-branch-go>Create branch room</button></div></footer>','m2-sheet-wide');}
 function openBranch(){if(!v3.on||changing||busy||data.everyday.phase!=='RUNNING')return;showSheet({kind:'branch',title:((current()?.title||'Chat')+' · branch').slice(0,80),note:'',seed:'',picked:[...new Set(crew().map(v=>v.teammate))].slice(0,LIMITS.slots)},branchHTML);query('#m2-branch-title')?.focus();}
 async function createBranch(){
  const d=sheet,title=d.title.trim(),note=d.note.trim().toLowerCase(),here=room,own=slotsOf(here);
  if(!title){sheetError('Give the new room a title.');return;}
  if(note&&!/^[0-9a-f]{8,64}$/.test(note)){sheetError('A Cairn note ID is 8 to 64 lowercase hex characters, like f930c58727b4.');return;}
  if(!d.picked.length){sheetError('Choose at least one teammate.');return;}
  if(bytes(d.seed)>12000){sheetError('The seed summary is too long. Keep it under 12,000 bytes.');return;}
  const slots=d.picked.map(id=>{const s=own.find(x=>x.teammate===id)||newSlot(id),t=teammate(id),provider=s.overrides?.provider||t.provider,ws=(s.mode==='link'?linkedChat(provider,s.link)?.workspace_id:s.workspace)||folders.list[0]?.id||null;
   const w=wireSlot({...s,mode:'fresh',link:'',workspace:ws},here);return {teammate_id:w.teammate_id,provider:w.provider,model:w.model,workspace_id:w.workspace_id,access_level:w.access_level,overrides:w.overrides};});
  if(slots.some(x=>!x.workspace_id)){sheetError('Cairn lists no project folder yet, so a new room cannot start fresh chats.');return;}
  if(changing||busy)return;changing=true;syncSheet();
  try{const v=await json('/api/rooms/branch',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify({source_room_id:here,title,seed_note_id:note||null,seed_text:d.seed,slots,send_seed:!!(note||d.seed.trim())})});
   if(v?.source_room_id!==here||!UUID.test(v.room_id||'')||!Array.isArray(v.slot_ids)||!v.slot_ids.every(x=>UUID.test(x)))throw Error('The new room was not confirmed.');
   await list();changing=false;closeSheet();await select(v.room_id);}
  catch(e){sheetError(plain(e?.message,300)||'Could not create the branch room.');}finally{changing=false;if(sheet)syncSheet();paint();}}
 function syncSheet(part=''){
  if(!sheet)return;const layer=query('.m2-sheet-layer'),d=sheet;
  if(d.kind==='edit'){
   layer.querySelector('.m2-sheet-preview').innerHTML=portrait(d);
   const shown=d.scope==='chat'&&d.mode==='link'?linkedChat(d.provider,d.link)?.model||'':d.model;
   layer.querySelector('.m2-sheet-sub').textContent=d.job+' · '+ENGINES[d.provider]+(shown?' · '+shown:'');
   for(const b of layer.querySelectorAll('[data-m2-art]')){b.setAttribute('aria-pressed',b.dataset.m2Art===d.art);b.firstChild.innerHTML=portrait({...d,art:b.dataset.m2Art});}
   for(const b of layer.querySelectorAll('[data-m2-job]'))b.setAttribute('aria-pressed',b.dataset.m2Job===d.job);
   for(const b of layer.querySelectorAll('[data-m2-hset]')){const [k,raw]=b.dataset.m2Hset.split('|'),v=JSON.parse(raw);b.setAttribute('aria-pressed',v==='default'?!Object.hasOwn(d.handoff,k):Object.hasOwn(d.handoff,k)&&d.handoff[k]===v);}
   for(const i of layer.querySelectorAll('input[name=m2-trust]'))i.checked=i.value===d.trust;
   const hn=layer.querySelector('[data-m2-hnow]');if(hn)hn.textContent='Now: '+policyText(handoffFor(d.handoff,d.scope==='chat'?ctx().collab:{}))+'.';
   for(const b of layer.querySelectorAll('[data-m2-swatch]'))b.setAttribute('aria-pressed',b.dataset.m2Swatch===d.color);
   layer.querySelector('#m2-color').value=d.color||'#a9b8a4';const hex=layer.querySelector('#m2-hex');if(document.activeElement!==hex)hex.value=d.color||'';
   if(part!=='look')layer.querySelector('[data-m2-engine-box]').innerHTML=engineBoxHTML();
   const save=layer.querySelector('[data-m2-sheet-save]');if(save)save.disabled=unpicked(d);
  }
  if(d.kind==='branch'){const picked=d.picked.map(teammate).filter(Boolean);
   layer.querySelector('.m2-sheet-preview').innerHTML=stack(picked.length?picked:[teammate('codex')],'ca-stack-large');
   for(const b of layer.querySelectorAll('[data-m2-bpick]'))b.setAttribute('aria-pressed',d.picked.includes(b.dataset.m2Bpick));
   const go=layer.querySelector('[data-m2-branch-go]');if(go)go.disabled=!d.picked.length||changing;}
  if(d.kind==='new'){
   const picked=d.picked.map(teammate).filter(Boolean);
   layer.querySelector('.m2-sheet-preview').innerHTML=stack(picked.length?picked:[teammate('codex')],'ca-stack-large');
   layer.querySelector('.m2-sheet-sub').textContent=picked.length?picked.map(t=>t.name).join(' + '):'Choose at least one teammate';
   for(const b of layer.querySelectorAll('[data-m2-preset]'))b.setAttribute('aria-pressed',b.dataset.m2Preset===d.preset);
   for(const b of layer.querySelectorAll('[data-m2-pick]'))b.setAttribute('aria-pressed',d.picked.includes(b.dataset.m2Pick));
   const waiting=picked.filter((t,i)=>!admitted(t.provider)||picked.findIndex(o=>o.provider===t.provider)!==i);
   layer.querySelector('[data-m2-pick-note]').textContent=d.picked.length>=LIMITS.slots?'A chat holds up to '+LIMITS.slots+' teammates.':waiting.length&&!can('hybrid')?waiting.map(t=>t.name).join(' and ')+(waiting.length>1?' join':' joins')+' the chat now. Messages reach '+(waiting.length>1?'them':'it')+' once this workspace can deliver there.':'';
   layer.querySelector('[data-m2-links]').innerHTML=d.mode!=='link'?folderPick('data-m2-newfolder',d.workspace||folders.list[0]?.id)+(picked.some(t=>t.provider==='gemini')?geminiSetupHint:'')+(can('hybrid')?'':'<p class="m2-hint">Until Cairn-managed chats are switched on here, messages go to the chats already connected to this workspace. Your choice is saved.</p>'):picked.map(t=>{const links=linkable(t.provider);return '<label class="m2-field"><span>'+esc(t.name)+'</span>'+(links.length?'<select data-m2-linkfor="'+esc(t.id)+'"><option value="" '+(links.some(x=>x.id===d.links[t.id])?'':'selected')+'>Choose a chat…</option>'+links.map(x=>'<option value="'+esc(x.id)+'" '+(d.links[t.id]===x.id?'selected':'')+'>'+esc(chatLabel(x))+'</option>').join('')+'</select>':'<em class="m2-id">Starts fresh for now.</em>')+'</label>';}).join('')+(picked.some(t=>!linkable(t.provider).length)?emptyLinks(''):'');
   const input=layer.querySelector('#m2-new-name');input.placeholder=autoTitle(d.picked)||'Chat name';
   const create=layer.querySelector('[data-m2-create]');if(create)create.disabled=unpicked(d);
  }
 }
 // A link choice is complete only after an explicit pick from the list.
 function unpicked(d){
  if(d?.kind==='edit')return d.scope==='chat'&&d.mode==='link'&&!linkedChat(d.provider,d.link);
  if(d?.kind==='new')return d.mode==='link'&&d.picked.some(t=>{const links=linkable(teammate(t)?.provider);return links.length&&!links.some(x=>x.id===d.links[t]);});
  return false;
 }
 function showSheet(next,html){const from=sheet?.from||document.activeElement;sheet={...next,from};const layer=query('.m2-sheet-layer');layer.innerHTML=html();layer.hidden=false;syncSheet();(layer.querySelector('[aria-pressed=true]')||layer.querySelector('button,input'))?.focus();}
 function openEditor({slot=null,id=null}={}){
  const base=slot?crew().find(v=>v.slot===slot):id?teammate(id):{art:'spark',color:null,name:'',job:'Teammate',provider:'claude',model:'',personality:'',instructions:''};
  if(!base)return;
  // Trust: a seat's own standing; a built-in or saved teammate's own (Trusted when unset); Advisory for a brand-new custom teammate.
  showSheet({kind:'edit',scope:slot?'chat':'library',slot,teammate:slot?base.teammate:id&&base.id,isNew:!slot&&!id,join:sheet?.kind==='pick',trust:slot?cleanTrust(base.trust)||'trusted':id?cleanTrust(base.trust)||'trusted':'advisory',art:base.art,color:base.color,name:base.name,job:base.job,provider:base.provider,model:base.model,personality:base.personality,instructions:base.instructions,handoff:{...(base.handoff||{})},mode:base.mode||'fresh',link:base.link||'',workspace:base.workspace||null,access:base.access==='workspace_edit'?'workspace_edit':'read_only',save:'chat'},editorHTML);
 }
 function openNewChat(preset='relay'){
  if(changing||busy||data.everyday.phase!=='RUNNING')return;
  showSheet({kind:'new',workspace:null,preset,picked:[...(PRESETS[preset][1]||crew().map(v=>v.teammate))],mode:'fresh',links:{},name:''},newChatHTML);
 }
 function closeSheet(){const from=sheet?.from;sheet=null;const layer=query('.m2-sheet-layer');layer.hidden=true;layer.replaceChildren();if(from?.isConnected)from.focus();}
 function sheetError(message){const e=query('.m2-sheet-error');if(e){e.textContent=message;e.hidden=false;}}
 // ----- Teammate library: Cairn's store when it is switched on, this browser otherwise -----
 async function config(path,body){
  const r=await fetch(path,{method:body===undefined?'GET':'POST',cache:'no-store',headers:body===undefined?{}:{'Content-Type':'application/json','X-Cairn-CSRF':library.token},...(body===undefined?{}:{body:JSON.stringify(body)})}),v=await r.json();
  if(!r.ok)throw Error(v.error||'The teammate store refused this.');return v;
 }
 async function syncLibrary(){
  try{const session=await config('/api/teammates/session');if(session.enabled!==true||typeof session.token!=='string')throw Error('off');library.token=session.token;
   const state=await config('/api/teammates');if(!Array.isArray(state.teammates))throw Error('off');
   adoptProfiles(state.teammates.map(x=>x?.profile||x));library={...library,mode:'server',state,note:''};
   await syncSlots();if(v3.on)await load3();
  }catch{library={...library,mode:'local',state:null};}
  paint();
  // The chat list is a slow scan (seconds per provider); the room, its teammates and history are already on screen.
  if(library.mode==='server')chatsLoaded=syncChats().then(()=>{if(sheet)syncSheet();paint();});
 }
 async function pushProfile(t){
  if(library.mode!=='server')return;
  try{const s=library.state,row=s.teammates.find(x=>(x?.profile||x)?.id===t.id);
   await config('/api/teammates',{operation_id:crypto.randomUUID(),store_id:s.store_id??null,generation:s.generation??null,expected_rev:row?.rev||0,expected_revision:s.revision??0,profile:wireProfile(t)});
   library.state=await config('/api/teammates');library.note='';
  }catch(e){library.note=t.name+' is saved in this browser; Cairn’s store did not take it ('+e.message+').';}
  paint();
 }
 async function copyArm(sid){
  const who=sid?(sheet?.kind==='edit'&&sheet.slot===sid?sheet:crew().find(v=>v.slot===sid)||{slot:sid}):sheet?.kind==='edit'?sheet:needsArm(crew()),t=armText(who);let ok=false;
  try{await navigator.clipboard.writeText(t);ok=true;}catch{
   const a=document.createElement('textarea');a.value=t;a.setAttribute('readonly','');a.style.cssText='position:fixed;opacity:0';document.body.append(a);a.select();try{ok=document.execCommand('copy');}catch{}a.remove();}
  if(!ok){problem='Could not copy. Hover the button to see the prompt and copy it by hand.';paint();return;}
  armCopied=Date.now();armWho=who?.slot||'';keys.ready='';paint();if(sheet?.kind==='edit')syncSheet();setTimeout(()=>{paint();if(sheet?.kind==='edit')syncSheet();},4100);
 }
 async function syncFolders(){
  folders={...folders,mode:'checking'};if(sheet)syncSheet();
  try{const v=await config('/api/workspaces');if(!Array.isArray(v.workspaces))throw Error('Invalid folder list');const list=v.workspaces.slice(0,32).filter(f=>typeof f?.workspace_id==='string'&&/^[A-Za-z0-9:_-]{1,64}$/.test(f.workspace_id)&&typeof (f.name??f.label)==='string').map(f=>({id:f.workspace_id,label:String(f.name??f.label).slice(0,80)}));const unavailable=(Array.isArray(v.unavailable)?v.unavailable:[]).slice(0,32).filter(f=>UUID.test(f?.workspace_id)&&typeof f.name==='string').map(f=>({id:f.workspace_id,label:f.name.slice(0,80)}));folders={mode:list.length?'server':'none',list,unavailable,truncated:v.workspaces.length>32};}
  catch{folders={...folders,mode:'error'};}
  if(sheet)syncSheet();paint();
 }
 async function syncCapabilities(){
  try{const v=await json('/api/messages/capabilities');const on=v?.schema==='ade-message-capabilities/1'&&v.enabled===true&&v.send_schema==='ade-message-send/3'&&v.slot_identity==='uuid'&&library.mode==='server';v3={on,images:on&&v.image_uploads===true};}
  catch{v3={on:false};}
 }
 async function syncSlots(id=room){
  if(library.mode!=='server'||!UUID.test(id))return;
  try{const v=await config('/api/rooms/slots?room_id='+id);if(v?.schema!=='ade-room-slots/1'||!Array.isArray(v.slots))throw Error('bad');
   remote[id]={revision:v.revision,slots:v.slots.filter(r=>r&&UUID.test(r.slot_id)&&r.room_id===id&&UUID.test(r.teammate_id)&&ENGINES[r.provider])};}
  catch{if(!remote[id])remote[id]=null;}
 }
 const DONE=new Set(['REPLIED','COMPLETED_UNVERIFIED','INTERRUPTED','NOT_SENT','UNAVAILABLE','FAILED','CANCELLED']);
 // Live stage for this chat's unfinished slot messages (newest four), read after each refresh.
 async function syncActivity(){
  if(!v3.on||!UUID.test(room))return;const here=room,next={};
  for(const m of (history3[here]||[]).filter(m=>m.slots.some(x=>!DONE.has(x.state))).slice(-4))
   try{const v=await json('/api/messages/status?id='+m.id);if(v?.id!==m.id)continue;for(const x of m.slots){const a=DONE.has(x.state)?null:readActivity(v,x.slot_id,m.slots.length===1);if(a)next[x.slot_id]={...a,message:m.id};
     if(a?.steps?.length){keptSteps.delete(m.id+'/'+x.slot_id);keptSteps.set(m.id+'/'+x.slot_id,a.steps);if(keptSteps.size>200)keptSteps.delete(keptSteps.keys().next().value);}
     const y=Array.isArray(v.slots)?v.slots.find(z=>z?.slot_id===x.slot_id):null,detail=plain(y?.detail,300);if(!detail||y.error_code==='blocked_by_earlier')delete hints[m.id+'/'+x.slot_id];else hints[m.id+'/'+x.slot_id]={detail,error:ERROR_CODES.find(c=>c===y.error_code)||''};}}catch{}
  if(room===here)live=next;
 }
 // Only the newest scan writes: an older one finishing late (a Refresh during the first load) never overwrites it.
 let chatScan=0,chatsLoaded=Promise.resolve();
 async function syncChats(){
  if(library.mode!=='server')return;const scan=++chatScan;
  for(const p of Object.keys(ENGINES))try{const v=await config('/api/chats?provider='+p);if(!Array.isArray(v?.chats))throw Error('bad');
   if(scan!==chatScan||library.mode!=='server')return;
   remoteChats[p]=v.chats.filter(x=>UUID.test(x?.binding_id)&&x.provider===p&&typeof x.title==='string').slice(0,50).map(x=>({id:x.binding_id,title:x.title.slice(0,120),model:typeof x.model==='string'?x.model.slice(0,64):'',status:typeof x.status==='string'?x.status:'UNKNOWN',...(plain(x.worktree,80)?{worktree:plain(x.worktree,80)}:{}),...(UUID.test(x?.workspace_id)?{workspace_id:x.workspace_id}:{})}));}catch{}
 }
 async function load3(){
  if(!v3.on||!UUID.test(room))return;const here=room,all=[];let after='0';
  try{for(let i=0;i<10&&after!==null;i++){const v=await json('/api/messages/history?room_id='+here+'&after='+after);if(v?.schema!=='ade-slot-history/1'||v.room_id!==here||!Array.isArray(v.messages))throw Error('bad');all.push(...v.messages.filter(m=>UUID.test(m?.id)&&Array.isArray(m.slots)));after=typeof v.next_cursor==='string'&&/^[0-9]{1,16}$/.test(v.next_cursor)?v.next_cursor:null;}
   history3[here]=all;}catch{}
 }
 // A chat's slots go to Cairn's store. Engine, chat and folder are fixed once saved, so changing them makes a new slot.
 function wireSlot(s,id){
  const t=teammate(s.teammate),o=s.overrides||{},provider=o.provider||t.provider,link=s.mode==='link',over={};
  if(o.name)over.name=o.name;if(o.art)over.rock=o.art;if('color' in o)over.color=o.color;if(o.job)over.role=o.job;
  for(const k of ['personality','instructions'])if(typeof o[k]==='string')over[k]=o[k];
  return {slot_id:s.id,room_id:id,teammate_id:t.id,provider,model:link?linkedChat(provider,s.link)?.model||'':o.model??'',mode:link?'link_existing':'new_chat',binding_id:link?s.link:null,workspace_id:(link?linkedChat(provider,s.link)?.workspace_id:null)||s.workspace||folders.list[0]?.id||null,...(link?{}:{access_level:s.access==='workspace_edit'?'workspace_edit':'read_only'}),overrides:over};
 }
 async function pushRoom(id=room){
  if(library.mode!=='server'||!UUID.test(id))return;
  const local=roomTeam(id)?.slots;if(!local?.length)return;
  // A linked slot's folder and model come from the chat list, so a save during the first scan waits for it.
  if(local.some(s=>s.mode==='link'))await chatsLoaded;
  await syncSlots(id);let state=remote[id];if(!state){slotNote='This chat’s teammates are saved in this browser; Cairn’s store could not be read.';return;}
  let slots=local.map(s=>UUID.test(s.id)?s:{...s,id:crypto.randomUUID()}),changed=slots.some((s,i)=>s!==local[i]);const problems=[],swaps={};
  for(let i=0;i<slots.length;i++){
   let s=slots[i],w=wireSlot(s,id);const old=state.slots.find(r=>r.slot_id===s.id);
   if(!w.workspace_id){problems.push(teammate(s.teammate).name+': Cairn lists no project folder yet');continue;}
   if(w.mode==='link_existing'&&!UUID.test(w.binding_id||'')){problems.push(teammate(s.teammate).name+': choose a chat Cairn lists');continue;}
   if(old&&['provider','mode','binding_id','workspace_id'].some(k=>old[k]!==w[k])){const was=s.id;s={...s,id:crypto.randomUUID()};swaps[was]=s.id;slots[i]=s;changed=true;w=wireSlot(s,id);}
   const before=remoteOf(s.id,id);if(before&&['teammate_id','model'].every(k=>before[k]===w[k])&&(before.access_level==='workspace_edit')===(w.access_level==='workspace_edit')&&canonical(before.overrides||{})===canonical(w.overrides))continue;
   try{const r=await config('/api/rooms/slots',{operation_id:crypto.randomUUID(),expected_revision:state.revision,expected_rev:before?.rev||0,slot:w});state={...state,revision:r.revision};}
   catch(e){problems.push(teammate(s.teammate).name+': '+e.message);}
  }
  if(changed)saveRoomTeam(id,{slots,context:roomTeam(id)?.context||defaultContext()});
  // A re-created slot keeps its place in the message being written.
  if(Object.keys(swaps).length&&draft&&room===id&&!value().pending)await edit({recipients:value().recipients.map(r=>swaps[r]||r).sort()});
  slotNote=problems.length?'Saved in this browser. Cairn did not take every teammate — '+problems.join('; ')+'.':'';
  await syncSlots(id);await syncTrust(id);paint();
 }
 // ----- Chat roster -----
 async function align(all=false){
  if(!draft||value().pending)return;
  const reach=routed(),now=value().recipients;if(!reach.length)return;
  const kept=all?reach:now.filter(p=>reach.includes(p)),want=kept.length?kept:reach;
  if(canonical(want)!==canonical(now))await edit({recipients:want});
 }
 async function setRoster(slots,all=true){
  if(value().pending||busy||changing)return false;
  const ok=saveRoomTeam(room,{slots,context:ctx()}).persisted;
  if(!ok){problem='Could not save this chat’s teammates in this browser.';paint();return false;}
  memory={busy:false,status:'',packs:{}};await pushRoom();await align(all);paint();return true;
 }
 const newSlot=(id,mode='fresh',link='',workspace=null)=>({id:crypto.randomUUID(),teammate:id,mode,link,workspace:mode==='fresh'?workspace||folders.list[0]?.id||null:null,access:'read_only',overrides:{}});
 function useWay(ids){ids=ids.map(canonId);const old=slotsOf();return setRoster(ids.map(id=>old.find(s=>s.teammate===id)||newSlot(id)));}
 function saveContext(patch){const c=ctx(),next={...c,...patch,prefeed:{...c.prefeed,...(patch.prefeed||{})}};saveRoomTeam(room,{slots:slotsOf(),context:next});memory={busy:false,status:'',packs:{}};keys.drawer='';paint();}
 async function saveEditor(){
  const d=sheet,fields={art:d.art,color:d.color,name:d.name.trim(),job:d.job,provider:d.provider,model:d.model.trim(),personality:d.personality,instructions:d.instructions,handoff:{...d.handoff},trust:cleanTrust(d.trust)||'trusted'};
  if(!fields.name){sheetError('Give this teammate a name.');return;}
  if(unpicked(d)){sheetError('Choose a chat to link, or start a fresh chat.');return;}
  if(d.scope==='chat'&&(value().pending||busy)){sheetError('Finish the message being checked before changing this chat’s teammates.');return;}
  let ok=true,id=d.teammate;
  if(d.scope==='library'||d.save==='library'){
   id=id||crypto.randomUUID();
   try{const r=saveTeammate(id,fields);ok=r.persisted;if(ok)await pushProfile(r.teammate);}catch(e){sheetError(e.message);return;}
  }
  if(ok&&d.scope==='chat'){
   const lib=teammate(id),overrides={};if(d.save==='chat')for(const k of Object.keys(fields))if((k==='handoff'?canonical(fields.handoff)!==canonical(lib.handoff||{}):k==='trust'?fields.trust!==(cleanTrust(lib.trust)||'trusted'):fields[k]!==lib[k])&&!(k==='model'&&d.mode==='link'))overrides[k]=fields[k];
   ok=saveRoomTeam(room,{slots:slotsOf().map(s=>s.id===d.slot?{...s,teammate:id,mode:d.mode,link:d.mode==='link'?d.link:'',workspace:d.mode==='fresh'?d.workspace||folders.list[0]?.id||null:null,access:d.mode==='fresh'&&d.access==='workspace_edit'?'workspace_edit':'read_only',overrides}:s),context:ctx()}).persisted;
  }
  if(ok&&d.join&&crew().length<LIMITS.slots)ok=saveRoomTeam(room,{slots:[...slotsOf(),newSlot(id)],context:ctx()}).persisted;
  if(!ok){sheetError('Could not save. Your choices are still here; try again.');return;}
  closeSheet();memory={busy:false,status:'',packs:{}};await pushRoom();await align();paint();
 }
 async function createChat(){
  const d=sheet;if(!d.picked.length){sheetError('Choose at least one teammate.');return;}
  if(unpicked(d)){sheetError('Choose a chat for each teammate you link, or start fresh chats.');return;}
  if(changing||busy)return;
  const id=crypto.randomUUID(),title=(d.name.trim()||autoTitle(d.picked)).slice(0,80);
  changing=true;paint();
  try{await json('/api/messages/conversation',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify({id,title,archived:false})});
   saveRoomTeam(id,{slots:d.picked.map(t=>{const links=linkable(teammate(t).provider),link=d.mode==='link'&&links.some(x=>x.id===d.links[t])?d.links[t]:'';return newSlot(t,link?'link':'fresh',link,d.workspace);}),context:defaultContext()});
   await list();changing=false;closeSheet();await pushRoom(id);await select(id);await align(true);
  }catch(e){sheetError(e.message);}finally{changing=false;paint();}
 }
 const sha=async v=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(v))),x=>x.toString(16).padStart(2,'0')).join('');
 // Read-only memory preview, checked with the same receipt rules as the Memory context panel.
 // With slot messaging, Cairn freezes one exact pack for the chosen slots; its id rides on the send.
 // The memory preview is bound to exactly the slots this send reaches (@mentions and cleared pills included), or Cairn refuses it.
 const v3Slots=()=>{const r=targets().filter(x=>UUID.test(x));return (r.length?r:routed()).slice().sort();};
 const freshPack=ids=>memory.v3&&memory.v3.room===room&&canonical(memory.v3.slot_ids)===canonical(ids)&&Date.now()-memory.v3.at<100000?memory.v3:null;
 async function previewMemory3(){
  const c=ctx(),ids=v3Slots(),q=(c.prefeed.mode==='query'?c.prefeed.query:value().text.trim()).slice(0,4000),here=room;
  if(c.prefeed.mode==='query'&&!q.trim())throw Error('Type what teammates should know first.');
  if(!ids.length)throw Error('Choose who gets this message first.');
  const v=await config('/api/real-context/preview',{room_id:room,slot_ids:ids,mode:c.prefeed.mode,query:q,tokens:c.prefeed.tokens});
  if(!UUID.test(v?.preview_id)||typeof v.rendered!=='string'||await sha(v.rendered)!==v.rendered_sha256||canonical([...v.slot_ids].sort())!==canonical(ids)||!Array.isArray(v.source_ids))throw Error('The memory preview did not match what was asked. Nothing was sent.');
  if(here!==room)throw Error('The chat changed during the preview.');
  return {...v,room:here,at:Date.now()};
 }
 async function previewMemory(){
  const c=ctx();if(c.prefeed.mode==='off'||memory.busy)return;
  if(v3.on&&library.mode==='server'){memory={busy:true,status:'',packs:{}};keys.drawer='';paint();
   try{const m=await previewMemory3();memory={busy:false,packs:{},v3:m,status:'Preview ready. This exact pack goes with your next message to these teammates if you send within two minutes.'};}
   catch(e){memory={busy:false,packs:{},status:e.message};}keys.drawer='';paint();return;}
  const q=(c.prefeed.mode==='query'?c.prefeed.query:value().text.trim()||current()?.title||'').slice(0,512),here=room;
  if(!q){memory={busy:false,status:'Type a question first.',packs:{}};keys.drawer='';paint();return;}
  memory={busy:true,status:'',packs:{}};keys.drawer='';paint();
  let next;
  try{const rc=await import('./real-context.mjs'),o=await fetch('/api/real-context/options',{cache:'no-store'});if(!o.ok)throw Error('off');
   const options=await o.json(),packs={};
   for(const p of [...new Set(crew().map(v=>v.provider))]){
    if(!rc.enrolledBinding(options,p))continue;
    const selection={id:p,revision:options.revision,query:q,tokens:String(c.prefeed.tokens)},r=await fetch('/api/real-context/preview?'+new URLSearchParams({binding:p,revision:selection.revision,query:q,tokens:selection.tokens}),{cache:'no-store'});
    if(!r.ok)continue;const receipt=await r.json();
    if(rc.realReceiptMatches(receipt,selection,options)&&await sha(receipt.rendered)===receipt.rendered_sha256)packs[p]=receipt;
   }
   next={busy:false,packs,status:Object.keys(packs).length?'Preview ready for “'+q.slice(0,80)+'”. Nothing was sent or saved.':'No teammate in this chat is enrolled for memory. Nothing was sent or saved.'};
  }catch{next={busy:false,packs:{},status:'Memory preview is not available in this workspace yet. Your setting is saved for this chat. Nothing was sent or saved.'};}
  if(here===room){memory=next;keys.drawer='';paint();}
 }
 function nav(open){shell.dataset.nav=open?'open':'closed';query('.m2-scrim').hidden=!open;}
 // Default recipients: a chat with two or more connected teammates opens with no one picked when the default is Unselected.
 // Solo chats always keep their one teammate picked. Decided once per chat per page, as soon as its teammates are known.
 function firstPick(){if(visited.has(room)||!draft||view!=='chat')return;const n=routed().length;if(!n)return;visited.add(room);if(n>=2&&collab().recipients==='unselected'&&!value().pending&&!value().text.trim())cleared.add(room);}
 function paint(){
  firstPick();
  const v=value(),locked=!!v.pending||busy||changing,team=crew(),look=[team,team.map(statusOf),teamLibrary()],c=ctx();
  shell.dataset.view=view;shell.dataset.drawer=drawer?'open':'closed';
  query('.m2-title').textContent=view==='ways'?'Ways to work':view==='team'?'My teammates':(current()?.title||'Cairn Workspace')+(current()?.archived?' · Archived':'');
  // Active chats under CHATS; archived ones in a folder below, collapsed until the user opens it or opens one of them.
  once('rooms',[rooms,room,look],()=>{const row=r=>{const who=crew(r.id);return '<button type="button" data-m2-room="'+esc(r.id)+'" aria-current="'+(r.id===room?'page':'false')+'">'+stack(who)+'<span><strong>'+esc(r.title)+'</strong><small>'+(r.archived?'Archived':who.length>1?esc(who.map(x=>x.name).join(' + ')):'Solo · '+esc(who[0]?.name||''))+'</small></span></button>';};
   const {active,archived}=splitRooms(rooms),folder=query('.m2-archived');query('.m2-rooms').innerHTML=active.map(row).join('');
   folder.hidden=!archived.length;folder.querySelector('summary').textContent='Archived ('+archived.length+')';query('.m2-archived-rooms').innerHTML=archived.map(row).join('');});
  once('topstack',[look,view],()=>{query('.m2-top-stack').innerHTML=stack(team);});
  query('[data-m2-more]').hidden=!before;
  query('[data-m2-more]').disabled=changing;
  query('[data-m2-new]').disabled=changing||busy||data.everyday.phase!=='RUNNING'||!!health()||!!connection;
  query('[data-m2-archive]').textContent=current()?.archived?'Restore':'Archive';
  query('[data-m2-archive]').disabled=changing||busy||!current()||room===data.everyday.default_room||data.everyday.phase!=='RUNNING';
  query('[data-m2-rename]').disabled=changing||busy||!current()||data.everyday.phase!=='RUNNING';
  query('.m2-room-actions').hidden=view!=='chat';
  const br=query('[data-m2-branch]');br.hidden=!v3.on||library.mode!=='server';br.disabled=changing||busy||!current()||data.everyday.phase!=='RUNNING'||!!current()?.archived;
  once('members',[look,locked,remote[room],folders.list,c.collab,collabDefaults()],()=>{query('.m2-members').innerHTML=team.map(a=>{const s=statusOf(a);return '<button type="button" class="m2-member" data-m2-slot="'+esc(a.slot)+'" data-tone="'+s.tone+'" title="'+esc(s.long)+'" aria-label="'+esc(a.name)+', '+esc(s.short)+'. Edit this teammate">'+portrait(a)+'<span><strong><span>'+esc(a.name)+'</span><em>'+esc(a.job)+'</em>'+editBadge(a)+'</strong><small><i></i>'+esc(s.short)+meterHTML(a)+trustBadge(a)+'</small>'+scopeTag(a)+'</span></button>';}).join('')+(team.length<LIMITS.slots?'<button type="button" class="m2-quiet m2-add" data-m2-add '+(locked?'disabled':'')+'>'+ICON.plus+'<span>Add teammate</span></button>':'');});
  once('host',[host,stopAsk,stopping,popNote],()=>{query('.m2-host').innerHTML=!host?'':stopping?'<p role="status">Stopping the workspace…</p>':stopAsk?'<p>Stop the workspace? Saved messages stay saved.</p><div class="m2-pills"><button type="button" data-m2-stop="yes">Stop</button><button type="button" data-m2-stop="no">Keep running</button></div>':'<button type="button" class="m2-quiet" data-m2-garden>'+ICON.back+'<span>Garden</span></button><button type="button" class="m2-quiet" data-m2-popout title="Open the workspace in its own window, beside Garden">'+ICON.popout+'<span>Pop out</span></button><button type="button" class="m2-quiet" data-m2-stop="ask">'+ICON.stop+'<span>Stop workspace</span></button>'+(popNote?'<p role="status" class="m2-pop-note">'+esc(popNote)+'</p>':'');});
  once('scope',[look,remote[room],folders.list,view],()=>{const el=query('.m2-scope-line');el.hidden=view!=='chat';el.innerHTML=scopeLine(team);});
  once('ready',[look,armCopied,armWho,remote[room]],()=>{query('.m2-readiness').innerHTML=cliButton(team)+team.map(chip).join('')+(needsArm(team)?armButton(needsArm(team)):'');});
  const trouble=problem||draft?.error||connection||health();
  const banner=query('.m2-banner');banner.hidden=!trouble;banner.textContent=trouble||'';
  query('.m2-history').hidden=view!=='chat';query('.m2-ways').hidden=view!=='ways';query('.m2-team').hidden=view!=='team';query('#am-compose').hidden=view!=='chat';
  if(view==='ways')once('ways',[look,shelf],()=>{query('.m2-ways').innerHTML=waysHTML();});
  if(view==='team')once('team',[look,library.mode,library.note],()=>{query('.m2-team').innerHTML=teamHTML();});
  once('history',[messages(),messages().map(m=>m.deliveries.map(d=>deliveryLabel(d))),[...openDetails],look,live,turns,passing,geminiRecovery,busy,relayHeld(),routed(),[...stepsOpen]],()=>{const h=query('.m2-history'),top=h.scrollTop;
   const list=messages();lastId=!page||page.latest?list.at(-1)?.id??null:null;
   h.innerHTML='<div class="m2-stream">'+(list.map(messageHTML).join('')||'<div class="m2-empty">'+stack(team,'ca-stack-large')+'<h3>Start the conversation</h3><p>Messages are saved on this PC before they are delivered.</p>'+(noCli(team)?'<p class="m2-cli-hint" role="note">'+esc(statusOf(noCli(team)).long)+'</p>'+cliButton(team):'')+'</div>')+'</div>';hydrate(h);
   h.scrollTop=top;historyFollow.refresh(follow);follow=false;
  });
  const older=page?page.older:data.window?.before,hasOlder=page?!!page.older:room===data.everyday.default_room&&data.window?.has_older,away=!!page&&!page.latest;
  const controls=query('.m2-history-controls');controls.hidden=view!=='chat'||(!hasOlder&&!away&&!historyError);
  once('controls',[historyBusy,hasOlder,!!older,!!page?.newer,away,historyError],()=>{controls.innerHTML='<button type="button" class="m2-quiet" data-m2-history="older" '+(historyBusy||!hasOlder||!older?'disabled':'')+'>Older messages</button>'+(away?'<button type="button" class="m2-quiet" data-m2-history="newer" '+(historyBusy||!page?.newer?'disabled':'')+'>Newer messages</button><button type="button" class="m2-quiet" data-m2-history="latest">Latest messages</button>':'')+(historyError?'<p role="alert">'+esc(historyError)+'</p>':'');});
  const aside=query('.m2-drawer');aside.hidden=!drawer;aside.setAttribute('aria-label',drawer==='context'?'Context':'Inspector');
  query('main [data-m2-drawer=inspector]').setAttribute('aria-expanded',drawer==='inspector');
  const custom=c.sharing!==null||c.prefeed.mode!=='off',cb=query('.m2-context-button');cb.setAttribute('aria-expanded',drawer==='context');cb.dataset.custom=custom;cb.lastChild.textContent=c.prefeed.mode!=='off'?'Context · Memory on':custom?'Context · Custom':'Context';
  const typing=aside.contains(document.activeElement)&&/^(INPUT|TEXTAREA)$/.test(document.activeElement.tagName);
  if(drawer&&!typing)once('drawer',drawer==='context'?['context',room,look,c,memory,v.text,v.recipients,targets(),remote[room],collabDefaults()]:[data.members,data.attachment_usage,data.dispatch_by_recipient,data.maintenance_worker,data.partner_status,health(),connection,reply,historyBusy,host,root.dataset.theme,look,remote[room],resumeAt,collabDefaults(),c.collab,handing],()=>{const open=[...aside.querySelectorAll('details')].map(d=>d.open),y=aside.querySelector('.m2-drawer-body')?.scrollTop||0,same=aside.dataset.mode===drawer;aside.dataset.mode=drawer;aside.innerHTML=drawer==='context'?contextHTML():drawerHTML();hydrate(aside);if(same&&open.length)aside.querySelectorAll('details').forEach((d,i)=>{if(i in open)d.open=open[i];});aside.querySelector('.m2-drawer-body').scrollTop=same?y:0;});
  else if(!drawer)keys.drawer='';
  if(text.value!==v.text){text.value=v.text;grow();}
  const reach=routed(),tg=targets(),mention=v.pending?null:mentioned(v.text),chosen=picked(),to=team.filter(a=>a.route&&tg.includes(a.route));text.disabled=locked||!draft||!reach.length;
  text.placeholder=!reach.length?'No teammate in this chat is connected yet':to.length?'Message '+to.map(a=>a.name).join(' and ')+'…':'Type @ to pick who gets this message…';
  once('recipients',[chosen,mention,locked,!draft,look],()=>{const off=locked||!draft;
   query('.m2-recipients').innerHTML='<legend class="ca-sr">Send to</legend>'+team.map((a,i)=>{const s=statusOf(a),key=i<9&&a.route?' · Alt+'+(i+1):'';return '<label class="m2-to" data-waiting="'+!a.route+'" data-mentioned="'+!!(a.route&&mention?.includes(a.route))+'" title="'+esc(s.long+key)+'"><input type="checkbox" class="ca-sr" name="to" value="'+esc(a.slot)+'" '+(a.route&&chosen.includes(a.route)?'checked':'')+' '+(off||!a.route?'disabled':'')+'>'+stack([a])+'<span>'+esc(a.name)+(a.route?'':'<small> · '+esc(s.short)+'</small>')+'</span></label>';}).join('');});
  paintPicker();
  once('images',[v.attachments,locked],()=>{query('.m2-images').innerHTML=v.attachments.map((a,i)=>'<figure><img src="data:'+esc(a.mime)+';base64,'+a.data+'" alt="'+esc(a.name)+'"><figcaption>'+esc(a.name)+'</figcaption><button type="button" class="m2-icon" data-m2-remove="'+i+'" aria-label="Remove picture '+(i+1)+'" '+(locked?'disabled':'')+'>'+ICON.close+'</button></figure>').join('');});
  const noPics=v3.on&&!v3.images;query('#m2-file').disabled=locked||!draft||noPics;query('.m2-file').dataset.off=locked||!draft||noPics;query('.m2-file').title=noPics?'Pictures are not sent to teammate slots yet':'Add pictures';
  // Collaborate: one quiet per-chat toggle, shown in chats with two or more connected teammates. Text-only.
  const held=relayHeld(),r=relayOf(),cs=collab(),pics=v.attachments.length>0,together=collaborating()&&tg.length>0;
  const cp=query('[data-m2-collab]');cp.hidden=view!=='chat'||!collabRoom()||held||!!v.pending;cp.disabled=locked||!draft;cp.setAttribute('aria-pressed',String(cs.collaborate));
  cp.title=cs.collaborate?'Collaborate is on: teammates may hand off to each other when it helps. Click to turn it off for this chat.':'Collaborate is off: each teammate answers only you. Click to turn it on for this chat.';
  // Fresh seat offer: one calm line above the message box, never while a collaboration runs.
  const offer=view==='chat'&&!held&&!v.pending?currentOffer():null,ob=query('.m2-offer');ob.hidden=!offer;ob.dataset.kind=offer?.kind||'';
  if(offer)once('offer',[offer.key,offer.v.slot,offer.text,handing,offerNote,idle(),offer.auto],()=>{ob.innerHTML=offerHTML(offer);});else keys.offer='';
  const bar=query('.m2-relay'),end=held?'':relayEnd[room]||'';bar.hidden=view!=='chat'||!(held||end);bar.dataset.done=!!end;bar.dataset.paused=!!r?.paused;
  if(held)once('relay',[r,relayAct,relayNote,look],()=>{bar.innerHTML=relayHTML(r);});else if(end)once('relay',[end],()=>{bar.innerHTML='<span class="m2-relay-label">'+esc(end)+'</span>';});else keys.relay='';
  const button=query('button[type=submit]');button.disabled=!canSave()||busy;button.title=held?'Teammates are collaborating in this chat. Let them finish or press Stop.':together?'Send. Teammates may hand off to each other when it helps.':'';button.firstChild.textContent=busy?'Saving…':v.pending?'Check this request':'Send';
  const waiting=team.filter(a=>!a.route),n=Math.min(9,reach.length);
  const status=current()?.archived?'Restore this chat before sending.':held?(r.paused?'Paused after '+r.hop+' handoffs. Continue lets them keep going; Stop hands the turn back to you.':'Teammates are collaborating. Sending is paused until they finish or you press Stop.'):v3.on&&!v3.images&&v.attachments.length&&!v.pending?'Pictures are not sent to teammate slots yet. Remove them to send this message.':collabRoom()&&cs.collaborate&&pics&&!v.pending?'Collaboration is text-only. With pictures this goes as a plain message.':reach.length&&!v.pending&&!tg.length?'No one is picked. Click a teammate, type @ and a name, or press Alt+1'+(n>1?'…Alt+'+n:'')+' (Alt+A for everyone).':mention&&canonical(mention)!==canonical(chosen)&&!v.pending?'Just this message goes to '+to.map(a=>a.name).join(' and ')+' (your @mention). Your picks stay as they are.':v3.on&&!v3.images&&v.attachments.length&&!v.pending?'Pictures are not sent to teammate slots yet. Remove them to send this message.':slotNote&&view==='chat'?slotNote:v.pending?'This request is awaiting confirmation. Check this request keeps the same ID, pictures and recipients.':!reach.length?'Add a connected teammate to send in this chat.':noCli(team)&&view==='chat'?statusOf(noCli(team)).long:waiting.length&&view==='chat'?waiting.map(a=>a.name).join(' and ')+(waiting.length>1?' are':' is')+' in this chat. Messages reach '+(waiting.length>1?'them':'it')+' once this workspace can deliver there.':'';
  query('.am-status').textContent=status;query('.am-status').hidden=!status;
 }
 async function json(url,options={}){const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),10000);try{const r=await fetch(url,{...options,cache:'no-store',signal:abort.signal}),v=await r.json();if(!r.ok)throw Error(v.error||'The workspace request failed.');return v;}finally{clearTimeout(timer);}}
 async function list(more=false){
  const v=await json('/api/messages/conversation'+(more&&before?'?before='+before:''));
  if(v.schema!=='ade-rooms/1'||v.scope!==scope||!Array.isArray(v.rooms)||v.rooms.length>64||v.rooms.some(r=>!UUID.test(r.id)))throw Error('Rooms belong to a different workspace.');
  rooms=more?[...rooms,...v.rooms.filter(r=>!rooms.some(old=>old.id===r.id))]:v.rooms;before=v.before;paint();
 }
 async function load(queryString='',background=false){
  if(historyBusy)return;
  const expected=room,turn=++serial;historyBusy=true;historyError='';if(!background)paint();
  try{const v=await json('/api/messages/outbox?room='+expected+(queryString?'&'+queryString:''));
   if(turn!==serial||room!==expected)return;
   if(v.schema!=='ade-outbox-history/2'||v.scope!==scope||v.conversation_id!==expected)throw Error('History belongs to a different room or workspace.');
   if(v.kind==='messages'&&Array.isArray(v.messages)){page=v;page.latest=!queryString;reply=null;}
   else if(v.kind==='reply'&&['claude','codex'].includes(v.recipient)){reply=v;drawer='inspector';}else throw Error('Invalid retained history.');
   if(v3.on&&v.kind==='messages')await load3();
  }catch(e){if(turn===serial)historyError=e.message;}finally{if(turn===serial){historyBusy=false;paint();}}
 }
 async function select(id){
  if(changing||busy||!rooms.some(r=>r.id===id))return;
  changing=true;paint();
  try{if(draft){await draft.queue;if(draft.error)throw Error('Save this draft successfully before switching rooms. '+draft.error);}let next=drafts.get(id);if(!next){next=await RoomDraft.open(db,scope,id);drafts.set(id,next);}room=id;draft=next;if(rooms.find(r=>r.id===id)?.archived)query('.m2-archived').open=true;serial++;picker=null;relayNote='';passing={};relayEnd={};historyBusy=false;page=reply=null;problem=historyError='';follow=true;view='chat';memory={busy:false,status:'',packs:{}};nav(false);
   // Unselected recipients: a chat opens with no one picked the first time it is opened, so the first message starts with @.
   await syncSlots(id);if(v3.on)await syncRelay(id);await load();}
  catch(e){problem=e.message;}finally{changing=false;await align();paint();}
 }
 async function refresh(){
  if(refreshing)return;refreshing=true;
  try{const v=await json('/api/messages');if(admit(v)!==scope||canonical(v.everyday.recipients)!==canonical(data.everyday.recipients))throw Error('The admitted workspace changed. Previous drafts and requests were retained. Reload to inspect.');data=v;connection='';if(v3.on)await syncSlots();if(v3.on&&(relayHeld()||!relaySeen.has(room)))await syncRelay();if((!page||page.latest)&&!reply)await load('',true);if(v3.on)await syncActivity();if(v3.on)setTimeout(autoHandoff,0);}
  catch(e){connection=e.message;}finally{refreshing=false;paint();}
 }
 async function edit(patch){if(!draft||busy||changing)return;problem='';delete relayEnd[room];try{await draft.edit(patch);}catch(e){problem=e.message;}finally{paint();}}
 async function send(){
  if(busy||!canSave())return;const owner=draft,here=room,focused=document.activeElement===text,together=collaborating();delete relayEnd[here];picker=null;
  // A collaboration with nothing typed would only be refused by Cairn; say so here instead.
  if(together&&!owner.value.text.trim()){problem='Type a message for your teammates to work on.';paint();return;}
  // @mentions pick who gets this one send. The pills come back afterwards exactly as they were.
  const ids=[...targets()].sort(),keep=owner.value.pending?null:[...owner.value.recipients];let begun=false;
  // A transparent checkpoint hint for fresh seats near their limit (Phase B). It rides in the saved text, so a retry sends exactly the same request.
  const ck=v3.on&&!owner.value.pending&&owner.value.text.trim()?checkpointFor(ids,owner.value.text):'';
  busy=true;problem='';paint();
  try{let extra=null;
   if(v3.on&&!owner.value.pending){const c=ctx();let pack=null;
    if(c.prefeed.mode!=='off'){pack=freshPack(ids);if(!pack){if(library.mode!=='server')throw Error('Memory pre-feed needs Cairn’s store. Turn pre-feed off to send.');pack=await previewMemory3();memory={busy:false,packs:{},v3:pack,status:'This exact memory pack went with your message.'};}}
    // A collaborative turn is its own request: Cairn saves hop 1 and passes the baton only when a teammate asks for it.
    if(together){const before=relayOf(here)?.id||null,max=collab().max_hops,unconfirmed='Starting the collaboration was not confirmed. Check this chat before sending again.';let r=null;
     try{const v=await json('/api/messages/relay',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify({room_id:here,slot_ids:ids,room_slot_ids:routed(),text:owner.value.text+ck,max_hops:max,memory_preview_id:pack?pack.preview_id:null})});
      if(v?.room_id!==here||!UUID.test(v.message_id||''))throw Error(unconfirmed);r=readRelay(v,here);}
     catch(e){// A lost answer, or a retried start refused as already running: ask Cairn whether a new collaboration now runs here.
      let now=null;try{now=readRelay(await json('/api/messages/relay?room_id='+here),here);}catch{}
      if(!(now?.active||now?.paused)||!now.id||now.id===before)throw e instanceof TypeError||e instanceof SyntaxError||e?.name==='AbortError'?Error(unconfirmed):e;r=now;}
     setRelay(here,r||{active:true,paused:false,state:'RUNNING',id:null,hop:1,max,slots:ids,last:null});relaySeen.add(here);relayNote='';
     await owner.edit({text:''});if(collab().recipients==='unselected')cleared.add(here);follow=true;page=reply=null;await refresh();await load();return;}
    // A Sandbox seat in a send with others: Cairn sends it without room sharing (trust guard on).
    extra={room_sharing:shareFor(ids,sharing()),memory_preview_id:pack?pack.preview_id:null};}
   if(keep&&canonical(ids)!==canonical(owner.value.recipients))await owner.edit({recipients:ids});
   if(ck)await owner.edit({text:owner.value.text+ck});
   const request=await owner.begin(crypto.randomUUID(),extra);begun=true;paint();
   // Exactly the committed request, even after a lost response or reload.
   const body=request.v3?{schema:'ade-message-send/3',id:request.id,room_id:request.conversation_id,text:request.text,attachments:request.attachments,slot_ids:request.recipients,room_sharing:request.v3.room_sharing,memory_preview_id:request.v3.memory_preview_id}:request;
   let response,receipt;
   // A retried slot request first asks whether Cairn already saved it; it is never sent twice.
   if(request.v3)try{const st=await json('/api/messages/status?id='+request.id);if(st?.id===request.id&&st.state==='SAVED'){response={ok:true};receipt={id:request.id,state:'SAVED'};}}catch{}
   if(!receipt){const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),15000);
    try{response=await fetch('/api/messages/send',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify(body),signal:abort.signal});receipt=await response.json();}finally{clearTimeout(timer);}}
   if(response.ok&&receipt.id===request.id&&receipt.state==='SAVED'){await owner.accept(receipt);follow=true;if(keep&&canonical(keep)!==canonical(owner.value.recipients))await owner.edit({recipients:keep});if(keep&&collab().recipients==='unselected')cleared.add(here);}
   else{await owner.accept({...receipt,state:undefined});throw Error(receipt.error||'The save result is unconfirmed. Check this same request again.');}
   page=reply=null;await refresh();await load();
  }catch(e){problem=e.message;if(!begun&&ck&&!owner.value.pending&&owner.value.text.endsWith(ck))await owner.edit({text:owner.value.text.slice(0,-ck.length)}).catch(()=>{});if(!begun&&keep&&!owner.value.pending&&canonical(keep)!==canonical(owner.value.recipients))await owner.edit({recipients:keep}).catch(()=>{});}finally{busy=false;keys.images='';paint();grow();if(focused&&!text.disabled&&[document.body,text].includes(document.activeElement)){text.focus({preventScroll:true});text.setSelectionRange(text.value.length,text.value.length);}}
 }
 // Rename in an in-app sheet. A browser prompt() is blocked silently inside the dashboard's cross-origin frame (Stage 1.1, 4399f54cc66f).
 function renameHTML(){return sheetWrap(sheetHead('Chat','Rename chat')+'<div class="m2-sheet-body"><label class="m2-field"><span>Chat name</span><input type="text" id="m2-rename-title" maxlength="80" value="'+esc(sheet.title)+'" autocomplete="off" spellcheck="false"></label>'+
  '<p class="m2-sheet-error" role="alert" hidden></p></div><footer><div class="m2-sheet-actions"><span class="m2-grow"></span><button type="button" class="m2-quiet" data-m2-sheet-close>Cancel</button><button type="button" class="m2-primary" data-m2-rename-go>Rename</button></div></footer>');}
 function openRename(){if(changing||busy||!current()||data.everyday.phase!=='RUNNING')return;showSheet({kind:'rename',id:room,title:String(current().title||'').slice(0,80)},renameHTML);const i=query('#m2-rename-title');if(i){i.focus();i.select();}}
 async function renameGo(){const d=sheet;if(d?.kind!=='rename'||changing||busy)return;const title=d.title.trim().slice(0,80),old=rooms.find(r=>r.id===d.id);
  if(!title){sheetError('Give this chat a name.');query('#m2-rename-title')?.focus();return;}if(!old){sheetError('This chat is no longer listed. Close this and try again.');return;}
  const go=query('[data-m2-rename-go]');if(go)go.disabled=true;changing=true;paint();
  try{await json('/api/messages/conversation',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify({id:d.id,title,archived:!!old.archived})});await list();if(sheet===d)closeSheet();}
  catch(e){if(sheet===d){sheetError(e.message);if(go)go.disabled=false;}else problem=e.message;}finally{changing=false;paint();}}
 async function changeRoom(action){
  if(action==='rename'){openRename();return;}
  if(changing||busy||data.everyday.phase!=='RUNNING')return;
  const old=current(),title=old?.title;
  if(!old||!title?.trim())return;
  const payload={id:room,title:title.trim(),archived:!old.archived};
  let next=null;changing=true;paint();try{await json('/api/messages/conversation',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':data.csrf},body:JSON.stringify(payload)});await list();
   // Archiving the open chat moves it into Archived (N) and opens the next active chat.
   if(payload.archived&&room===payload.id)next=afterArchive(rooms,payload.id,data.everyday.default_room);}catch(e){problem=e.message;}finally{changing=false;paint();}
  if(next&&next!==room)await select(next);
 }
 // The dashboard hosts this page in a frame and owns Start/Stop. This page only asks;
 // the dashboard checks the sender and decides. Nothing private is posted.
 const framed=window.parent!==window;
 // The workspace's own loopback origin; Pop out opens nothing else.
 const WORKSPACE_ORIGIN=/^http:\/\/127\.0\.0\.1:[1-9][0-9]{0,4}$/;
 // The admitted Garden origin, when the workspace names it, is the only parent we talk to.
 const garden=()=>{const o=data.everyday?.garden_origin;return typeof o==='string'&&/^http:\/\/127\.0\.0\.1:[1-9][0-9]{1,4}$/.test(o)?o:null;};
 const tell=(type,extra={})=>{if(framed)window.parent.postMessage({source:'cairn-ade-ui',type,...extra},garden()||'*');};
 // Dawn/Dusk from Garden is applied here only; this frame never writes the dashboard's storage, and Garden's choice is not saved here.
 const THEMES=['dawn','dusk'];
 if(framed)addEventListener('message',e=>{const m=e.data;if(e.source!==window.parent||(garden()?e.origin!==garden():!/^http:\/\/(127\.0\.0\.1|localhost):[1-9][0-9]{0,4}$/.test(e.origin))||m?.source!=='cairn-ade-host')return;
  if(m.type==='hello'){tell('ready');return;}
  if(m.type==='theme'){if(THEMES.includes(m.theme)&&root.dataset.theme!==m.theme){root.dataset.theme=m.theme;paint();}return;}
  // Stop was asked for here and did not complete: say so here; the dashboard also shows its controls.
  if(m.type==='result'&&m.action==='stop'&&m.ok===false){stopping=false;stopAsk=false;problem='The workspace did not stop. '+String(typeof m.error==='string'?m.error:'').slice(0,300)+' It is still running. Try Stop again from the dashboard controls.';paint();return;}
  if(m.type!=='state')return;
  const sizes=m.storage,ok=sizes&&Number.isSafeInteger(sizes.app_bytes)&&Number.isSafeInteger(sizes.data?.bytes);
  host={release:typeof m.release==='string'&&/^\d{1,4}\.\d{1,4}\.\d{1,4}$/.test(m.release)?m.release:null,storage:ok?{app_bytes:sizes.app_bytes,data:{bytes:sizes.data.bytes,complete:sizes.data.complete===true}}:null};paint();});
 // A finished reply's Used N tools drawer stays as you left it across repaints.
 mount.addEventListener('toggle',e=>{const k=e.target?.dataset?.m2Used;if(!k)return;if(e.target.open)stepsOpen.add(k);else stepsOpen.delete(k);},true);
 mount.addEventListener('input',e=>{
  if(e.target===text){grow();picker=mentionQuery();paintPicker();edit({text:text.value});}
  if(!sheet)return;const d=sheet,t=e.target;
  if(t.id==='m2-color'){d.color=t.value.toLowerCase();syncSheet('look');}
  if(t.id==='m2-hex'){const c=t.value.trim();if(validColor(c)){d.color=c.toLowerCase();syncSheet('look');}}
  if(t.id==='m2-nick'){d.name=t.value;query('#m2-sheet-title').textContent=d.name.trim()||'New teammate';}
  if(t.id==='m2-model'){d.model=t.value;query('.m2-sheet-sub').textContent=d.job+' · '+ENGINES[d.provider]+(d.model.trim()?' · '+d.model.trim():'');}
  if(t.id==='m2-personality')d.personality=t.value;
  if(t.id==='m2-instructions')d.instructions=t.value;
  if(t.id==='m2-new-name')d.name=t.value;
  if(t.id==='m2-handoff-summary')d.summary=t.value;
  if(t.id==='m2-rename-title')d.title=t.value;
  if(t.id==='m2-branch-title')d.title=t.value;if(t.id==='m2-branch-note')d.note=t.value;if(t.id==='m2-branch-seed')d.seed=t.value;
  if(/^m2-(branch|handoff|rename)-/.test(t.id||'')){const err=query('.m2-sheet-error');if(err)err.hidden=true;}
 });
 mount.addEventListener('change',async e=>{
  const passKey=e.target.dataset?.m2PassChoice;if(passKey){passChoices.set(passKey,{value:e.target.value,eligible:passTargets(passKey.split('/')[1]).join(',')});while(passChoices.size>16)passChoices.delete(passChoices.keys().next().value);keys.history='';paint();return;}
  const t=e.target;
  if(t.name==='to'){const who=crew().find(a=>a.slot===t.value);if(!who?.route||value().pending)return;togglePick(who.route);}
  if(t.id==='m2-file'&&draft&&!busy&&!changing&&!value().pending){const files=[...t.files];t.value='';const owner=draft;busy=true;paint();try{if(files.length+value().attachments.length>4)throw Error('Attach up to four pictures.');const images=[];for(const f of files)images.push(await picture(f));await owner.edit({attachments:[...owner.value.attachments,...images]});problem='';}catch(error){problem=error.message;}finally{busy=false;paint();}}
  if(t.id==='m2-ctx-query')saveContext({prefeed:{query:t.value}});
  if(!sheet)return;
  if(t.name==='m2-mode'){sheet.mode=t.value==='link'?'link':'fresh';syncSheet();query('input[name=m2-mode]:checked')?.focus();}
  if(t.id==='m2-link'){sheet.link=t.value;syncSheet();query('#m2-link')?.focus();}
  if(t.id==='m2-folder'){sheet.workspace=t.value;syncSheet();query('#m2-folder')?.focus();}
  if(t.name==='m2-access'){sheet.access=t.value==='workspace_edit'?'workspace_edit':'read_only';syncSheet();query('input[name=m2-access]:checked')?.focus();}
  if(t.dataset.m2Newfolder!==undefined)sheet.workspace=t.value;
  if(t.name==='m2-scope')sheet.save=t.value;
  if(t.name==='m2-trust'&&cleanTrust(t.value)){sheet.trust=t.value;syncSheet('look');}
  if(t.name==='m2-new-mode'){sheet.mode=t.value;syncSheet();}
  if(t.dataset.m2Linkfor){sheet.links[t.dataset.m2Linkfor]=t.value;const c=query('[data-m2-create]');if(c)c.disabled=unpicked(sheet);}
 });
 mount.addEventListener('toggle',e=>{if(e.target.classList?.contains('m2-preview'))keys.previewOpen=e.target.open?'1':'';const id=e.target.dataset?.m2Passed;if(id){if(e.target.open)passOpen.add(id);else passOpen.delete(id);}},true);
 // Picking from the @ list keeps the caret in the message; leaving the message closes the list.
 mount.addEventListener('mousedown',e=>{if(e.target.closest?.('[data-m2-mention]'))e.preventDefault();});
 text.addEventListener('blur',()=>{if(picker){picker=null;paintPicker();}});
 text.addEventListener('click',()=>{const next=mentionQuery();if(!!next!==!!picker){picker=next;paintPicker();}});
 mount.addEventListener('submit',e=>{if(e.target.id==='am-compose'){e.preventDefault();send();}});
 mount.addEventListener('keydown',e=>{
  // @ picker: arrows move, Enter or Tab picks, Escape closes.
  if(e.target===text&&picker&&!e.isComposing){
   if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();const n=picker.opts.length;picker.i=(picker.i+(e.key==='ArrowDown'?1:n-1))%n;paintPicker();return;}
   if((e.key==='Enter'||e.key==='Tab')&&!e.shiftKey&&!e.ctrlKey&&!e.altKey&&!e.metaKey){e.preventDefault();mentionPick(picker.i);return;}
   if(e.key==='Escape'){e.preventDefault();e.stopPropagation();picker=null;paintPicker();return;}}
  // Alt+1..9 picks or drops that teammate, Alt+Shift+1..9 picks only that one, Alt+A picks everyone.
  if(e.altKey&&!e.ctrlKey&&!e.metaKey&&!sheet&&view==='chat'&&draft&&!value().pending&&!busy&&!changing){
   const digit=/^Digit([1-9])$/.exec(e.code),mate=digit?crew()[Number(digit[1])-1]:null;
   if(mate?.route){e.preventDefault();if(e.shiftKey)pick([mate.route]);else togglePick(mate.route);return;}
   if(e.code==='KeyA'&&!e.shiftKey&&routed().length){e.preventDefault();pick(routed());return;}}
  if(e.target===text&&e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&!e.repeat&&!e.ctrlKey&&!e.altKey&&!e.metaKey){e.preventDefault();send();}
  if(e.target.id==='m2-ctx-query'&&e.key==='Enter'){e.preventDefault();e.target.blur();}
  if(e.target.id==='m2-rename-title'&&e.key==='Enter'&&!e.isComposing){e.preventDefault();renameGo();return;}
  if(e.key==='Escape'){if(sheet)closeSheet();else nav(false);}
  if(sheet&&e.key==='Tab'){const items=[...query('.m2-sheet').querySelectorAll('button:not(:disabled),input,textarea,select,summary')].filter(el=>el.getClientRects().length),first=items[0],last=items[items.length-1];if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}}
 });
 mount.addEventListener('click',e=>{
  if(e.target.classList.contains('m2-sheet-layer')){closeSheet();return;}
  const b=e.target.closest('button,[data-m2-nav]');if(!b)return;
  const d=b.dataset;
  if(d.m2Room)select(d.m2Room);
  if(b.hasAttribute('data-m2-new'))openNewChat(d.m2New||'relay');if(b.hasAttribute('data-m2-rename'))changeRoom('rename');if(b.hasAttribute('data-m2-archive'))changeRoom('archive');
  if(b.hasAttribute('data-m2-more'))list(true).catch(e=>{problem=e.message;paint();});
  if(b.hasAttribute('data-m2-remove')&&!value().pending&&!busy)edit({attachments:value().attachments.filter((_,i)=>i!==Number(d.m2Remove))});
  if(b.hasAttribute('data-m2-refresh'))syncCapabilities().then(refresh);
  if(d.m2Blocker){showBlocker(b);return;}
  if('m2GeminiAnswer' in d){askGeminiWithoutCommands(b);return;}
  if(d.m2Turn){turnAction(b);return;}
  if(b.hasAttribute('data-m2-pass')){passReply(b);return;}
  if(b.hasAttribute('data-m2-relay-stop')){relayCall('stop');return;}
  if(b.hasAttribute('data-m2-relay-continue')){relayCall('continue');return;}
  if(d.m2Mention!==undefined){mentionPick(Number(d.m2Mention));return;}
  if(b.hasAttribute('data-m2-collab')){setCollab('chat','collaborate',!collab().collaborate);return;}
  // Context & handoff
  if(b.hasAttribute('data-m2-branch')){openBranch();return;}
  if(d.m2HandoffOpen&&!sheet){openHandoff(d.m2HandoffOpen,d.reason);return;}
  if(d.m2Stay){stay(d.m2Stay);return;}
  if(d.m2Steps){const k=d.m2Steps;if(stepsOpen.has(k))stepsOpen.delete(k);else stepsOpen.add(k);paint();return;}
  if(d.m2Lineage){const [sid,i]=d.m2Lineage.split('#'),cmd=lineageOf(sid)[Number(i)]?.resume;if(!cmd)return;copyText(cmd).then(ok=>{if(!ok){problem='Could not copy. Select the command and copy it by hand.';paint();return;}resumeCopied=d.m2Lineage;resumeAt=Date.now();keys.drawer='';paint();setTimeout(()=>{keys.drawer='';paint();},4100);});return;}
  if(d.m2Cset){const [scope,k,raw]=d.m2Cset.split('|');let v=null;try{v=JSON.parse(raw);}catch{return;}if(['global','chat'].includes(scope))setCollab(scope,k,v);return;}
  if(d.m2History){const action=d.m2History;if(action==='latest'){serial++;historyBusy=false;reply=null;follow=true;load();}else{const cursor=action==='older'?(page?.older??data.window?.before):page?.newer;if(cursor)load((action==='older'?'before=':'after=')+cursor);}}
  if(d.m2Reply)load('message='+d.m2Reply+'&recipient='+d.seat+'&position=0&offset=0');
  if(b.hasAttribute('data-m2-next')&&reply?.next)load('message='+reply.message+'&recipient='+reply.recipient+'&position='+reply.next.position+'&offset='+reply.next.offset);
  if(b.hasAttribute('data-m2-reply-close')){reply=null;paint();}
  if(d.m2Details){const id=d.m2Details;if(openDetails.has(id))openDetails.delete(id);else openDetails.add(id);paint();}
  if(b.hasAttribute('data-m2-drawer')){drawer=drawer===d.m2Drawer?'':d.m2Drawer;store.set('cairn-ade-inspector',drawer||'closed');keys.drawer='';paint();}
  if(b.hasAttribute('data-m2-nav'))nav(shell.dataset.nav!=='open');
  if(d.m2View){view=d.m2View;nav(false);if(view==='ways'&&shelf===null){shelf=[];fetch('/api/shelf',{cache:'no-store'}).then(r=>r.ok?r.json():null).then(v=>{if(v?.schema==='cairn-harness-shelf/0'&&Array.isArray(v.entries)){shelf=v.entries.slice(0,12).filter(x=>typeof x?.name==='string');paint();}}).catch(()=>{});}paint();}
  if(d.m2Arm!==undefined){copyArm(d.m2Arm);return;}
  // An Unavailable fresh seat: open its rock on Link an existing chat (when Cairn lists any for that engine).
  if(d.m2Openrock){const sid=d.m2Openrock;if(sheet)closeSheet();openEditor({slot:sid});return;}
  if(d.m2Linkinstead){const sid=d.m2Linkinstead;if(sheet)closeSheet();openEditor({slot:sid});if(sheet?.slot===sid&&linkable(sheet.provider).length){sheet.mode='link';syncSheet();}return;}
  if(d.m2Resume){const sid=d.m2Resume,cmd=trace(sid).resume;if(!cmd)return;copyText(cmd).then(ok=>{if(!ok){problem='Could not copy. Select the command and copy it by hand.';paint();return;}resumeCopied=sid;resumeAt=Date.now();keys.drawer='';paint();if(sheet?.kind==='edit')syncSheet();setTimeout(()=>{keys.drawer='';paint();if(sheet?.kind==='edit')syncSheet();},4100);});return;}
  if(b.hasAttribute('data-m2-chats-refresh')){b.disabled=true;b.textContent='Refreshing…';Promise.all([syncFolders(),syncChats()]).then(()=>{if(sheet)syncSheet();});return;}
  if(d.m2Way)useWay(d.m2Way.split(',')).then(ok=>{if(ok){view='chat';paint();text.focus();}});
  if(d.m2Theme){root.dataset.theme=d.m2Theme;store.set('cairn-ade-theme',d.m2Theme);tell('theme',{theme:d.m2Theme});paint();}
  if(b.hasAttribute('data-m2-garden'))tell('leave');
  // Pop out: open this workspace in its own window, synchronously in the click so pop-up blockers allow it.
  // Once it opens, Garden takes this frame away, so only one copy of the workspace stays on screen.
  if(b.hasAttribute('data-m2-popout')){
   const w=WORKSPACE_ORIGIN.test(location.origin)?window.open(location.href,'cairn-workspace','popup,width=1280,height=860'):null;
   if(w){popNote='';tell('leave');}
   else popNote=WORKSPACE_ORIGIN.test(location.origin)?'Your browser kept the workspace from opening in its own window. Allow pop-ups for Cairn to use Pop out, or keep working here.':'Pop out works only from Cairn’s own workspace address.';
   paint();
  }
  if(d.m2Stop){if(d.m2Stop==='yes'){stopping=true;problem='';tell('stop');}stopAsk=d.m2Stop==='ask';paint();}
  // Context
  if(b.hasAttribute('data-m2-sharing'))saveContext({sharing:!sharing()});
  if(b.hasAttribute('data-m2-sharing-auto'))saveContext({sharing:null});
  if(d.m2Prefeed)saveContext({prefeed:{mode:d.m2Prefeed}});
  if(d.m2Budget)saveContext({prefeed:{tokens:Number(d.m2Budget)}});
  if(b.hasAttribute('data-m2-memory'))previewMemory();
  // Teammates
  if(d.m2Slot)openEditor({slot:d.m2Slot});
  if(d.m2Mate)openEditor({id:d.m2Mate});
  if(b.hasAttribute('data-m2-mate-new'))openEditor();
  if(b.hasAttribute('data-m2-add'))showSheet({kind:'pick'},pickHTML);
  if(d.m2Join&&crew().length<LIMITS.slots){const pick=sheet?.kind==='pick';setRoster([...slotsOf(),newSlot(d.m2Join)],false).then(()=>{if(pick)closeSheet();paint();});}
  if(!sheet)return;const s=sheet;
  if(b.hasAttribute('data-m2-sheet-close'))closeSheet();
  else if(d.m2Art){s.art=d.m2Art;syncSheet('look');}
  else if(d.m2Job){s.job=d.m2Job;syncSheet('look');query('.m2-sheet-sub').textContent=s.job+' · '+ENGINES[s.provider]+(s.model.trim()?' · '+s.model.trim():'');}
  else if(d.m2Swatch){s.color=d.m2Swatch;syncSheet('look');}
  else if(b.hasAttribute('data-m2-original')){s.color=null;syncSheet('look');}
  else if(d.m2Provider){s.provider=d.m2Provider;s.link='';if(s.mode==='link'&&!linkable(s.provider).length)s.mode='fresh';syncSheet();query('[data-m2-provider="'+s.provider+'"]')?.focus();}
  else if(b.hasAttribute('data-m2-paste-use')){const p=query('#m2-paste').value.trim();if(p){s.instructions=p.slice(0,LIMITS.instructions);query('#m2-instructions').value=s.instructions;query('#m2-paste').value='';b.closest('details').open=false;query('#m2-instructions').focus();}}
  else if(b.hasAttribute('data-m2-sheet-save'))saveEditor();
  else if(d.m2Hset){const [k,raw]=d.m2Hset.split('|');let v;try{v=JSON.parse(raw);}catch{return;}if(v==='default')delete s.handoff[k];else s.handoff[k]=v;syncSheet('look');}
  else if(b.hasAttribute('data-m2-handoff-go'))handoffGo();
  else if(b.hasAttribute('data-m2-handoff-copy')){copyText(handoffPrompt(s.summary)).then(ok=>{if(sheet!==s)return;if(ok){b.textContent='Copied. Paste it into a new chat';}else sheetError('Could not copy. Select the summary and copy it by hand.');});}
  else if(b.hasAttribute('data-m2-relink')){const sid=s.slot;closeSheet();openEditor({slot:sid});}
  else if(d.m2Bpick){const i=s.picked.indexOf(d.m2Bpick);if(i>=0)s.picked.splice(i,1);else if(s.picked.length<LIMITS.slots)s.picked.push(d.m2Bpick);syncSheet();}
  else if(b.hasAttribute('data-m2-branch-go'))createBranch();
  else if(b.hasAttribute('data-m2-rename-go'))renameGo();
  else if(b.hasAttribute('data-m2-slot-remove')){const left=slotsOf().filter(x=>x.id!==s.slot);closeSheet();setRoster(left,false);}
  else if(b.hasAttribute('data-m2-mate-delete')){removeTeammate(s.teammate);closeSheet();align().then(paint);}
  else if(d.m2Preset){s.preset=d.m2Preset;if(PRESETS[s.preset][1])s.picked=[...PRESETS[s.preset][1]];syncSheet();}
  else if(d.m2Pick){const i=s.picked.indexOf(d.m2Pick);if(i>=0)s.picked.splice(i,1);else if(s.picked.length<LIMITS.slots)s.picked.push(d.m2Pick);
   s.preset=s.picked.length===1?'solo':Object.keys(PRESETS).find(k=>PRESETS[k][1]&&canonical([...PRESETS[k][1]].sort())===canonical([...s.picked].sort()))||'custom';syncSheet();}
  else if(b.hasAttribute('data-m2-create'))createChat();
 });
 addEventListener('resize',grow);
 paint();tell('ready');(async()=>{await syncFolders();await syncLibrary();await syncCapabilities();if(v3.on){await syncRelay();await load3();}await align();paint();})();
 try{db=await DraftDatabase.open();await list();if(!rooms.some(r=>r.id===room)){rooms.push({id:room,title:'Cairn Workspace',archived:0,recipients:['codex']});}await select(room);}catch(e){problem=e.message;paint();}
 setInterval(()=>{if(!document.hidden)refresh();},2500);
}
