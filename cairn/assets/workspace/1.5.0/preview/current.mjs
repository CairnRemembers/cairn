// Two explicit scopes. Continuity never consumes the historical health bindings.
import {esc,readable,excerpt} from './live.mjs';
import {messagePresentation} from './attribution.mjs';
import {appearanceMember,reportedAppearanceMember,validColor} from './appearance.mjs';
export {messagePresentation} from './attribution.mjs';
const HISTORY='CAIRN-SPECREF-20261001-6744',CONTINUITY='Cairn · Continuity';
const scopes={continuity:{marker:CONTINUITY,path:'/api/continuity-transcript',label:'Continuity'},history:{marker:HISTORY,path:'/api/current-transcript',label:'Specs relay · history'}};
let scope='continuity',data=null,checked=0,problem='',busy=false,cursor=null,back=[],requestDay='',pending=false;
let notify=()=>{},active=()=>false,controller=null,generation=0;
let portrait=()=>'';
const saved=new Map(),expanded=new Set(),openDetails=new Set();
const when=s=>s!==null&&s!==undefined&&Number.isFinite(new Date(s).getTime())?new Date(s).toLocaleString():'Time unknown';
const seatKey=s=>[s.role,s.part,s.native_id,s.status].join(':');
const detailKey=m=>scope+':'+m.id;
export function validateCurrent(value,marker=HISTORY){
 if(value?.schema!=='cairn-project-transcript/1'||value.marker!==marker||!/^\d{4}-\d{2}-\d{2}$/.test(value.day)||!Array.isArray(value.messages)||value.messages.length>100||!Array.isArray(value.pins)||value.pins.length>3||!Number.isFinite(Date.parse(value.updated_at))||!(value.next_cursor===null||typeof value.next_cursor==='string'))throw Error('Unexpected conversation scope');
 const ids=new Set();
 for(const m of value.messages){
  if(!m||!/^(?:cloud-)?[a-f0-9]{12,64}$/.test(m.id)||ids.has(m.id)||typeof m.text!=='string'||!m.identity||typeof m.identity.display_role!=='string'||!Array.isArray(m.delivery)||(m.linked_originals!==undefined&&!Array.isArray(m.linked_originals)))throw Error('Invalid conversation record');
  ids.add(m.id);
 }
 if(marker===CONTINUITY){
  if(!Array.isArray(value.roster)||typeof value.coverage!=='string')throw Error('Missing continuity roster');
  for(const s of value.roster)if(!s||!['codex','claude'].includes(s.role)||!/^\d{1,4}$/.test(s.part)||typeof s.label!=='string'||!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(s.native_id)||!['compatible','mismatch','unverified'].includes(s.status))throw Error('Invalid reported seat');
 }
 return value;
}
export function currentBody(m){
 const separator=m.fields?.WORK===CONTINUITY?'\n---\n':m.fields?.PROTOCOL==='CAIRN_RELAY_V0_6'?'---END_CONTROL---':null;
 const text=m.text.replaceAll('\r\n','\n'),at=separator?text.indexOf(separator):-1;
 return at<0?m.text:text.slice(at+separator.length).trim();
}
export function statusText(m){return String(m.work?.reported_status||m.fields?.STATUS||'Coordination note').replaceAll('_',' ').toLowerCase();}
export function isHandoff(m){return /handoff|successor|predecessor|retired|rollover/i.test(m.work?.reported_status||m.fields?.STATUS||'');}
export function adjacentDay(day,offset){
 if(!/^\d{4}-\d{2}-\d{2}$/.test(day))return null;
 const date=new Date(day+'T00:00:00Z');if(!Number.isFinite(date.getTime())||date.toISOString().slice(0,10)!==day)return null;
 date.setUTCDate(date.getUTCDate()+offset);const result=date.toISOString().slice(0,10);
 return /^\d{4}-\d{2}-\d{2}$/.test(result)&&result>='0001-01-01'&&result<='9999-12-30'?result:null;
}
export function currentScopeName(){return scopes[scope].label;}
function scopePicker(){return '<div class="cc-scope" role="group" aria-label="Coordination scope">'+Object.entries(scopes).map(([id,s])=>'<button data-current-scope="'+id+'" aria-pressed="'+(scope===id)+'">'+s.label+'</button>').join('')+'</div>';}
function author(m){
 if(scope==='history')return messagePresentation(m).label;
 return m.identity.reported_seat?.label||m.fields?.FROM||'Unspecified author';
}
export function currentAppearanceSeat(key){return (data?.roster||[]).find(s=>seatKey(s)===key&&s.status==='compatible')||null;}
export function currentPresentation(m){
 if(scope==='history'){const p=messagePresentation(m);return {role:p.role,label:p.label,tier:p.tier,member:appearanceMember(p.role,p.scope),seat:null};}
 const seat=m.identity.reported_seat,member=reportedAppearanceMember(seat);
 return {role:member?seat.role:'unknown',label:author(m),tier:seat?.status==='mismatch'?'mismatch':member?'reported':'unknown',member,seat};
}
// Only exact adjacent claims can share a visual group. This never merges source records.
export function currentConsecutive(a,b){
 if(!a||!b||isHandoff(a)||isHandoff(b))return false;
 const x=a.identity?.reported_seat,y=b.identity?.reported_seat,delta=Date.parse(b.timestamp)-Date.parse(a.timestamp);
 return !!x&&!!y&&x.status==='compatible'&&y.status==='compatible'&&seatKey(x)===seatKey(y)&&a.identity.channel_family===b.identity.channel_family&&delta>=0&&delta<=300000;
}
const palette={codex:'#a9d0f0',claude:'#efc2a2',specs:'#bdd9a4',unknown:'#b9bdb6'};
// Keep name text readable even when the owner chooses a near-black rock color.
export function currentAccent(member,role){
 const color=validColor(member?.color)?member.color:palette[role]||palette.unknown;
 const rgb=[1,3,5].map(i=>parseInt(color.slice(i,i+2),16));
 const light=rgb.reduce((n,v,i)=>n+(v/255<=.04045?v/255/12.92:((v/255+.055)/1.055)**2.4)*[.2126,.7152,.0722][i],0);
 return light<.22?'#'+rgb.map(v=>Math.round(v*.45+255*.55).toString(16).padStart(2,'0')).join(''):color;
}
function style(p){return ' style="--member-color:'+currentAccent(p.member,p.role)+'"';}
function mark(p){return p.member?portrait(p.member):'<span class="lf-author-neutral" aria-hidden="true">?</span>';}
function seatPortrait(s){const member=reportedAppearanceMember(s);return member?portrait(member):'<span class="lf-author-neutral" aria-hidden="true">?</span>';}
function message(m,i,list){
 const body=currentBody(m),short=excerpt(body),full=expanded.has(detailKey(m)),p=currentPresentation(m);
 const mismatch=p.tier==='mismatch',continuation=scope==='continuity'&&currentConsecutive(list[i-1],m);
 const tier=mismatch?'Channel mismatch':p.tier==='unknown'?'Unverified author':p.tier==='recorded'?'Recorded':'Reported';
 const details='<details data-current-detail="'+esc(m.id)+'" '+(openDetails.has(detailKey(m))?'open':'')+'><summary>Details · original & evidence</summary><p class="cc-status-line">'+(isHandoff(m)?'Handoff report · ':'')+esc(statusText(m))+'</p><dl class="cc-facts"><div><dt>Attribution</dt><dd>'+tier+'</dd></div><div><dt>Author claim</dt><dd>'+esc(m.fields?.FROM||'Unspecified')+'</dd></div><div><dt>Recorded channel</dt><dd>'+esc(m.identity.channel_family||'unknown')+' · '+esc(m.identity.verification)+'</dd></div><div><dt>Delivery evidence</dt><dd>'+esc(m.delivery.map(d=>d.label+(d.at?' · '+when(d.at):'')).join('; ')||'No delivery evidence attached')+'</dd></div></dl><p>A reported status does not prove delivery, completion, approval or current availability.</p><pre class="lf-evidence">'+esc(m.text)+'</pre><details><summary>Record metadata</summary><pre class="lf-evidence">'+esc(JSON.stringify({...m,text:undefined},null,2))+'</pre></details></details>';
 return '<article class="lf-message cc-message" id="cc-note-'+esc(m.id)+'" data-current-id="'+esc(m.id)+'" data-role="agent" data-member="'+p.role+'" data-attribution="'+p.tier+'" data-continuation="'+continuation+'"'+style(p)+(isHandoff(m)?' data-handoff="true"':'')+'><div class="lf-speaker"><span class="lf-author">'+mark(p)+'<strong class="lf-name">'+esc(p.label)+'</strong></span><time title="'+esc(when(m.timestamp))+'">'+esc(when(m.timestamp))+'</time>'+(isHandoff(m)?'<span class="cc-handoff">Handoff</span>':'')+'</div><div class="lf-message-content">'+(mismatch?'<p class="cc-warning">Author claim differs from the recorded connection family.</p>':p.tier==='unknown'?'<p class="cc-attribution-note">Unverified author · see original evidence.</p>':'')+'<div class="lf-body">'+readable(full?body:short)+'</div>'+(short!==body?'<button class="lf-expand" data-current-expand="'+esc(m.id)+'" aria-expanded="'+full+'">'+(full?'Show less':'Read full note')+'</button>':'')+'</div>'+details+'</article>';
}

function status(){
 if(!checked)return problem||'Reading coordination notes…';
 return (problem?'Read unavailable. Showing last good record from ':Date.now()-checked>60000?'Last read ':'Read at ')+when(checked)+(data?' · UTC day '+data.day:'')+(requestDay?' · Selected day':' · Following today')+(cursor?' · Earlier page; refresh paused':'')+(typeof document!=='undefined'&&document.hidden?' · Paused while hidden':'')+(busy?' · Updating…':'');
}
export function currentSidebarPortraits(){
 // One portrait per role from this day's reported roster, not a live/active roster.
 const seats=(data?.roster||[]).filter(s=>s.status==='compatible');
 const representatives=['codex','claude'].map(role=>seats.filter(s=>s.role===role).sort((a,b)=>Number(b.part)-Number(a.part))[0]).filter(Boolean);
 return '<span class="cc-sidebar-portraits" aria-hidden="true">'+representatives.map(s=>'<span style="--member-color:'+currentAccent(reportedAppearanceMember(s),s.role)+'">'+seatPortrait(s)+'</span>').join('')+'</span>';
}
export function currentSummary(){
 return '<div class="cc-summary"><button class="cc-team-link" data-action="view-team">'+currentSidebarPortraits()+'<span>'+(scope==='continuity'?(data?.roster.length||0)+' reported seats':'Historical Specs relay')+'</span></button><span>Source-reported · availability unverified</span></div>';
}
export function currentSources(){return '<div class="cc-sources"><h3>'+esc(scopes[scope].label)+' sources</h3><p>'+esc(data?.coverage||(scope==='continuity'?'Coordination notes with an exact leading Cairn · Continuity header. Full native chats are not included.':'Historical Specs relay records, beginning October 1.'))+'</p><p>Seats are source claims compared with the recorded connection family. They are not active routing addresses or authenticated identities. This view cannot send tasks or grant approval.</p><p>'+esc(status())+'</p></div>';}
export function currentTeam(){
 if(scope==='history')return scopePicker()+currentSources()+'<p>The historical scope does not establish a current team roster.</p>';
 return scopePicker()+'<div class="cc-team"><h2>Seats reported in this day</h2><p>Earlier and successor chats can both appear. Connection health and current activity are unverified.</p><p class="lf-status" data-current-status role="status">'+esc(status())+'</p>'+(data?.roster||[]).map(s=>{const member=reportedAppearanceMember(s);return '<details class="cc-seat" data-uw-disclosure="seat-'+esc(seatKey(s))+'" style="--member-color:'+currentAccent(member,s.role)+'"><summary>'+seatPortrait(s)+'<span><strong>'+esc(s.label)+'</strong><small>'+esc(s.status==='mismatch'?'Channel mismatch':s.status==='compatible'?'Reported · claim matches channel family':'Channel unverified')+'</small></span></summary><dl class="cc-facts"><div><dt>Reported native ID</dt><dd>'+esc(s.native_id)+'</dd></div><div><dt>Recorded channel</dt><dd>'+esc(s.channel_family)+'</dd></div></dl><p>Availability: unknown. This record does not establish an active connection.</p><p>Open the note’s original evidence in Chat for its full FROM claim.</p>'+(member?'<button data-action="customize-current-seat" data-seat-key="'+esc(seatKey(s))+'">Customize appearance</button>':'')+'</details>';}).join('')+(!data?.roster.length?'<p>No numbered seat claims are available for this day. Unparsed claims remain in the original notes.</p>':'')+'<button data-action="view-chat">Back to notes</button></div>';
}
function requests(){
 const cards=(data?.pins||[]).filter(c=>c.state==='open');
 const entries=cards.flatMap(c=>(c.current||[]).filter(r=>!r.acknowledged).map(r=>({c,r})));
 return '<details class="cc-requests" data-uw-disclosure="cc-owner-requests"><summary>'+(!data?'Owner review · waiting for a read':entries.length?'Owner review · '+entries.length+' explicit request'+(entries.length===1?'':'s'):'Nothing waiting on you')+'</summary>'+(!entries.length?'<p>Only explicit open requests in this bounded read are shown. Other chats and notes may contain requests. Held work is not treated as a new request.</p>':'<p>Requests are source statements, not permission to act. '+entries.length+' shown'+(data.pin_count>3?' · more cards exist outside this display limit':'')+'.</p>'+entries.map(({c,r})=>'<details class="cc-request" data-uw-disclosure="request-'+esc(r.node)+'"><summary>'+esc(r.step)+'</summary><dl class="cc-facts"><div><dt>Where</dt><dd>'+esc(r.where)+'</dd></div><div><dt>Unlocks</dt><dd>'+esc(r.unlocks||'Not specified')+'</dd></div></dl><pre class="lf-evidence">'+esc(JSON.stringify({node:r.node,key:c.key,device:c.device,requester:r.requester,provenance:r.provenance,account:c.account},null,2))+'</pre></details>').join(''))+'</details>';
}
export function currentWork(){
 return scopePicker()+requests()+'<section class="cc-work"><h3>Reported work & handoffs</h3><p>Statuses from the displayed page. Open a note to inspect its original evidence.</p>'+(data?.messages||[]).filter(m=>m.work?.reported_status).map(m=>'<button class="cc-work-row" data-current-jump="'+esc(m.id)+'"><span>'+esc(statusText(m))+'</span><small>'+esc(author(m))+' · '+esc(when(m.timestamp))+'</small></button>').join('')+(!data?.messages.length?'<p>No work reports in this page.</p>':'')+'</section>';
}
export function currentChat(){
 return '<div class="lf-chat cc-chat" data-current-chat>'+scopePicker()+'<div class="cc-context"><p>'+(scope==='continuity'?'Decisions, reviews and handoffs.':'Specs relay history · from October 1.')+'</p><details class="rc-coverage" data-uw-disclosure="cc-coverage"><summary>Sources & coverage</summary>'+currentSources()+'</details></div><nav class="lf-pager" aria-label="Coordination pages"><label>UTC day <input type="date" id="cc-day" data-current-day value="'+esc(requestDay||data?.day||'')+'"></label><button data-current-action="today">Follow today</button><button data-current-action="latest">Refresh day</button><button data-current-action="jump-latest"'+(!data?.messages.length?' disabled':'')+'>Jump to latest</button><button data-current-action="older"'+(!data||busy||(!data.next_cursor&&!adjacentDay(data.day,-1))?' disabled':'')+'>'+(data?.next_cursor?'Earlier notes':'Previous day')+'</button><button data-current-action="newer"'+(!back.length||busy?' disabled':'')+'>Newer</button></nav><details class="cc-read-details" data-uw-disclosure="cc-read-status" data-problem="'+!!problem+'" ><summary>'+(problem?(data?'Read unavailable · showing last good record':'Read unavailable · no record loaded'):'Read status')+'</summary><div class="lf-status" data-current-status role="status" aria-live="polite">'+esc(status())+'</div></details>'+requests()+(data?'<div class="lf-list">'+data.messages.map(message).join('')+'</div>'+(!data.messages.length?'<p class="lf-empty">No matching coordination notes for this UTC day.</p>':''):'<p class="lf-empty">'+esc(problem||'Loading the selected scope…')+'</p>')+'<button class="lf-new" data-current-action="show" '+(!pending?'hidden':'')+'>Updated notes available — show</button></div>';
}
function draw(){pending=false;notify();}
function rememberDetails(){for(const e of document.querySelectorAll('[data-current-detail]')){const key=scope+':'+e.dataset.currentDetail;e.open?openDetails.add(key):openDetails.delete(key);}}
function changed(){
 if(!active())return;
 const host=document.querySelector('[data-current-chat]');
 if(host?.querySelector('.lf-list')&&(window.getSelection()?.toString()||document.activeElement?.closest('[data-current-chat]')||document.documentElement.scrollHeight-innerHeight-scrollY>180)){
  pending=true;const button=host.querySelector('[data-current-action="show"]');if(button)button.hidden=false;return;
 }
 rememberDetails();const y=scrollY;draw();scrollTo(0,y);
}
async function read(nextCursor=cursor,nextDay=requestDay,manual=false,nextBack=back){
 if(busy&&!manual)return;
 controller?.abort();const ownController=new AbortController();controller=ownController;const mine=++generation,ownScope=scope;
 busy=true;const timer=setTimeout(()=>ownController.abort(),10000);
 const query=new URLSearchParams();if(nextDay)query.set('day',nextDay);if(nextCursor)query.set('cursor',nextCursor);
 try{
  const response=await fetch(scopes[ownScope].path+(query.size?'?'+query:''),{cache:'no-store',signal:ownController.signal});
  if(!response.ok)throw Error('Read unavailable');
  const value=validateCurrent(await response.json(),scopes[ownScope].marker);if(mine!==generation||scope!==ownScope)return;
  const different=JSON.stringify([data?.day,data?.messages,data?.pins,data?.roster])!==JSON.stringify([value.day,value.messages,value.pins,value.roster]);
  data=value;checked=Date.parse(value.updated_at);problem='';cursor=nextCursor;back=nextBack;requestDay=nextDay;busy=false;
  if(manual){rememberDetails();draw();}else if(different)changed();
  return true;
 }catch(error){if(mine===generation){problem='Read unavailable';if(!data)draw();}}
 finally{clearTimeout(timer);if(mine===generation){busy=false;for(const label of document.querySelectorAll('[data-current-status]'))label.textContent=status();const detail=document.querySelector('.cc-read-details');if(detail){detail.dataset.problem=String(!!problem);detail.querySelector('summary').textContent=problem?(data?'Read unavailable · showing last good record':'Read unavailable · no record loaded'):'Read status';}}}
}
function switchScope(next){
 if(!scopes[next]||next===scope)return;
 rememberDetails();saved.set(scope,{data,checked,problem,cursor,back,requestDay,y:scrollY});
 controller?.abort();generation++;busy=false;scope=next;
 const old=saved.get(next)||{};data=old.data||null;checked=old.checked||0;problem=old.problem||'';cursor=old.cursor||null;back=old.back||[];requestDay=old.requestDay||'';
 draw();scrollTo(0,old.y||0);if(!data)read();
}
export function startCurrent(root,onChange,isActive,renderPortrait=()=> ''){
 portrait=renderPortrait;
 notify=onChange;active=isActive;
 root.addEventListener('click',async event=>{
  const select=event.target.closest('[data-current-scope]');if(select){switchScope(select.dataset.currentScope);return;}
  const jump=event.target.closest('[data-current-jump]');if(jump){const id=jump.dataset.currentJump;openDetails.add(scope+':'+id);root.querySelector('[data-action="view-chat"]')?.click();const item=document.getElementById('cc-note-'+id);item?.scrollIntoView({block:'center'});item?.querySelector('summary')?.focus({preventScroll:true});return;}
  const expand=event.target.closest('[data-current-expand]');if(expand){const key=scope+':'+expand.dataset.currentExpand;expanded.has(key)?expanded.delete(key):expanded.add(key);rememberDetails();draw();return;}
  const action=event.target.closest('[data-current-action]')?.dataset.currentAction;
  if(action==='show'){rememberDetails();draw();}
  if(action==='today'||action==='jump-latest'){
   if(await read(null,action==='today'?'':requestDay,true,[])){
    const item=document.querySelector('[data-current-chat] .cc-message:last-child');
    if(item){item.tabIndex=-1;item.focus({preventScroll:true});item.scrollIntoView({block:'start'});}
   }
  }
  if(action==='latest')read(null,requestDay,true,[]);
  if(action==='older'&&data&&!busy){const day=data.next_cursor?data.day:adjacentDay(data.day,-1);if(day)read(data.next_cursor||null,day,true,[...back,{day:requestDay,cursor}]);}
  if(action==='newer'&&back.length&&!busy){const p=back.at(-1);read(p.cursor,p.day,true,back.slice(0,-1));}
  if(event.target.closest('[data-action="open-chat"][data-chat="current"]')&&(!checked||Date.now()-checked>30000))read();
 });
 root.addEventListener('toggle',event=>{if(event.target.matches?.('[data-current-detail]')){const key=scope+':'+event.target.dataset.currentDetail;event.target.open?openDetails.add(key):openDetails.delete(key);}},true);
 root.addEventListener('change',event=>{if(event.target.matches('[data-current-day]'))read(null,event.target.value,true,[]);});
 document.addEventListener('visibilitychange',()=>{if(!document.hidden&&active()&&!cursor)read();});
 setInterval(()=>{if(active()&&!document.hidden&&!cursor)read();},30000);
 if(active())read();
}
