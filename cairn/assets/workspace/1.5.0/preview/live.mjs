import {speakerIdentity,speakerMark,memberPresentation,consecutive,teamView,refreshTeam} from './release-ui.mjs';
import {workView} from './layout.mjs';
import {currentChat} from './current.mjs';
export const START='2026-10-04T15:02:47Z';
export const ENDPOINTS={codex:'00000000-0000-4000-9000-000000000002',claude:'00000000-0000-4000-9000-000000000010',specs:'00000000-0000-4000-9000-000000000001'};
export const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const hex=x=>typeof x==='string'&&/^[a-f0-9]{64}$/.test(x);
export async function sha(s){return [...new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(s)))].map(b=>b.toString(16).padStart(2,'0')).join('');}
export async function validate(f){
 const fail=()=>{throw Error('Conversation source failed validation');};
 if(f?.schema!=='cairn-ade-feed/0'||f.read_only!==true||f.scope?.start!==START||f.scope.marker!=='CAIRN-SPECREF-20261001-6744'||Object.entries(ENDPOINTS).some(([k,v])=>f.scope.endpoints?.[k]!==v)||Object.keys(f.scope.endpoints).length!==3||!hex(f.epoch)||!hex(f.revision)||!Array.isArray(f.messages)||!Array.isArray(f.sources)||!Array.isArray(f.warnings))fail();
 const seen=new Set();
 for(const m of f.messages){
  if(!m||typeof m.id!=='string'||seen.has(m.id)||!Object.values(ENDPOINTS).includes(m.session)||!['chat','relay_note','delivery'].includes(m.kind)||!['owner','agent','coordinator','delivery'].includes(m.role)||typeof m.text!=='string'||typeof m.speaker!=='string'||m.authenticated!==false||!Number.isFinite(Date.parse(m.at))||Date.parse(m.at)<Date.parse(START)||!hex(m.digest)||!hex(m.text_sha256)||typeof m.redacted!=='boolean')fail();
  if(await sha(m.text)!==m.text_sha256)fail();
  if(m.relay!==null&&(!m.relay||typeof m.relay.body!=='string'||!m.text.includes(m.relay.body)))fail();
  seen.add(m.id);
 }
 for(const s of f.sources)if(!s||!['OK','STALE','DEGRADED','ERROR','UNAVAILABLE'].includes(s.state)||typeof s.coverage!=='string'||typeof s.detail!=='string')fail();
 return f;
}
let feed=null,online=false,lastChecked=null,problem='',changed=0,pendingRender=false;
const expandedMessages=new Set();
const PAGE_SIZE=60,ROUTING_PAGE_SIZE=30;
let chatPageEndId=null,routingPageEndId=null,pageNavigation=false;
export function excerpt(text){if(text.length<=600&&text.split('\n').length<=8)return text;let short=Array.from(text).slice(0,520).join('');const lines=short.split('\n');if(lines.length>6)short=lines.slice(0,6).join('\n');const space=short.lastIndexOf(' ');if(space>300&&short.length>=500)short=short.slice(0,space);return short.trimEnd();}
const time=s=>new Date(s).toLocaleTimeString('en-US',{hour:'numeric',minute:'2-digit'});
const messages=()=>feed?.messages.filter(m=>m.kind!=='delivery')||[];
const deliveries=()=>feed?.messages.filter(m=>m.kind==='delivery')||[];
export function page(items,endId,size){
 const found=endId===null?-1:items.findIndex(m=>m.id===endId);
 const end=found<0?items.length:found+1,start=Math.max(0,end-size);
 return {items:items.slice(start,end),start,end,total:items.length};
}
function pager(kind,p){
 if(p.total<=p.items.length)return '';
 const noun=kind==='chat'?'messages':'routing events';
 return '<nav class="lf-pager" aria-label="'+(kind==='chat'?'Conversation':'Routing activity')+' pages"><span>Showing '+(p.start+1)+'–'+p.end+' of '+p.total+' '+noun+'</span><div><button type="button" data-feed-page="'+kind+'" data-step="older"'+(p.start===0?' disabled':'')+'>Earlier</button><button type="button" data-feed-page="'+kind+'" data-step="newer"'+(p.end===p.total?' disabled':'')+'>Newer</button></div></nav>';
}
export function readable(text){return text.split(/```/).map((part,i)=>i%2?'<pre>'+esc(part)+'</pre>':part.split(/\n\s*\n/).map(p=>'<p>'+esc(p).replace(/\*\*([^\n]+?)\*\*/g,'<strong>$1</strong>').replace(/`([^`\n]+)`/g,'<code>$1</code>')+'</p>').join('')).join('');}
export function connectionLabel({online,checked,problem,hidden}){if(hidden)return 'Paused while this tab is hidden';if(problem)return 'Offline — showing last received messages';if(!checked)return 'Connecting…';return online?'Updating locally':'Connecting…';}
function status(){const gaps=feed?.sources.filter(s=>s.state!=='OK')||[];return connectionLabel({online,checked:lastChecked,problem,hidden:document.hidden})+(lastChecked?' · checked '+time(lastChecked):'')+(gaps.length?' · '+gaps.length+' source delayed or unavailable':'');}
function detail(m){return '<details><summary>Details</summary><pre class="lf-evidence">'+esc(JSON.stringify({source:m.source,session:m.session,native_message:m.id,at:m.at,redacted:m.redacted,storage:m.links,relay:m.relay,evidence:m.evidence,[m.redacted?'sanitized_canonical_text':'canonical_text']:m.text,source_sha256:m.text_sha256},null,2))+'</pre></details>';}
export function direction(m){if(!m.relay)return '';const to=Object.entries(ENDPOINTS).filter(([k,v])=>m.relay.to_label?.includes(v)).map(([k])=>({claude:'Claude',codex:'Codex',specs:'Specs'})[k]);return 'Note → '+(to.join(', ')||'collaborator');}
function messageBody(m){const text=m.relay?m.relay.body:m.text,short=excerpt(text),long=short!==text,expanded=expandedMessages.has(m.id);return '<div class="lf-body">'+readable(expanded?text:short)+'</div>'+(long?'<button class="lf-expand" aria-expanded="'+expanded+'">'+(expanded?'Show less':'Read full message')+'</button>':'');}
function message(m,i=0,items=[]){const member=speakerIdentity(m),p=memberPresentation(member),color=typeof p?.color==='string'&&/^#[0-9a-f]{6}$/i.test(p.color)?p.color:'';const tone=color?'original':p?.tone||'original';return '<article class="lf-message" data-message-id="'+esc(m.id)+'" data-digest="'+esc(m.digest)+'" data-role="'+esc(m.role)+'" data-member="'+member+'" data-tone="'+tone+'" data-color-mode="'+(color?'custom':'original')+'"'+(color?' style="--member-color:'+color+'"':'')+' data-continuation="'+consecutive(items[i-1],m)+'"><div class="lf-speaker">'+speakerMark(m)+'<span class="lf-name">'+esc(m.role==='owner'?'You':m.speaker)+'</span>'+(m.relay?'<small>'+esc(direction(m))+'</small>':'')+'<time datetime="'+esc(m.at)+'">'+time(m.at)+'</time></div><div class="lf-message-content">'+messageBody(m)+'</div>'+detail(m)+'</article>';}
function routing(){const p=page(deliveries(),routingPageEndId,ROUTING_PAGE_SIZE);return '<details class="lf-routing"><summary>Routing activity ('+p.total+')</summary><div class="lf-routing-pager">'+pager('routing',p)+'</div><div class="lf-routing-list">'+p.items.map(message).join('')+'</div></details>';}
export function humanChat(scope='live'){if(scope==='current')return currentChat();const p=page(messages(),chatPageEndId,PAGE_SIZE);return '<div class="lf-chat"><div class="rc-intro"><p>Previous collaboration</p><span>Source-backed Codex '+esc(ENDPOINTS.codex.slice(0,8))+'… and Claude '+esc(ENDPOINTS.claude.slice(0,8))+'… chats, plus scoped Specs notes. The current pair has its own view.</span><button data-action="open-team">Team & connections →</button></div><details class="rc-coverage"><summary>What appears here?</summary><p>Messages since this view began, October 4 at 11:02 AM ET. Some Claude in-progress updates are not available as saved text. Specs contributes coordination notes; its full chat is not mirrored here.</p><button data-action="open-sources">Sources & coverage</button></details><div class="lf-status" data-stale="'+(!online)+'" role="status">'+esc(status())+'</div><div class="lf-chat-pager">'+pager('chat',p)+'</div><div class="lf-list">'+p.items.map(message).join('')+'</div>'+(!messages().length?'<p class="lf-empty">'+(feed?'No conversation messages have reached the selected sources since this view began.':'Connecting to the selected conversations…')+'</p>':'')+'<div class="lf-routing-host">'+routing()+'</div><button class="lf-new" hidden>New messages ↓</button></div>';}
export function liveSources(){return '<p class="lf-small">Messages are read from these existing sources. Native source visibility and Cairn storage are separate.</p>'+((feed?.sources||[]).map(s=>'<section class="lf-source"><strong>'+esc(s.source)+'</strong><div>'+esc(s.state)+' · '+esc(s.coverage)+'</div><p>'+esc(s.detail)+'</p></section>').join(''))+'<div class="lf-small">'+(feed?.warnings||[]).map(w=>'<p>'+esc(w)+'</p>').join('')+'</div>';}
export function liveWork(scope='live'){return workView(scope);}
export function liveTeam(){return teamView();}
function nearBottom(){return document.documentElement.scrollHeight-innerHeight-scrollY<180;}
export function reconcileMessages(list,items){
 const existing=new Map([...list.children].map(e=>[e.dataset.messageId,e]));let added=0,index=0;
 for(const m of items){
  let el=existing.get(m.id);existing.delete(m.id);
  if(!el||el.dataset.digest!==m.digest){const wrapper=document.createElement('div');wrapper.innerHTML=message(m);const replacement=wrapper.firstElementChild;if(el){replacement.querySelector('details').open=el.querySelector('details').open;el.replaceWith(replacement);}else added++;el=replacement;}
  el.dataset.continuation=String(consecutive(items[index-1],m));
  if(list.children[index]!==el)list.insertBefore(el,list.children[index]||null);index++;
 }
 for(const el of existing.values())el.remove();return added;
}
export function resumeDeferred(onChange){if(!document.hidden&&pendingRender&&!window.getSelection()?.toString()){pendingRender=false;onChange();}}
export function refreshView(render){
 if(refreshTeam())return;
 const list=document.querySelector('.lf-list');
 if(!list){const y=scrollY;render();scrollTo(0,y);return;}
 const statusEl=document.querySelector('.lf-status');
 statusEl.textContent=status();statusEl.dataset.stale=String(!online);
 if(window.getSelection()?.toString()){
  pendingRender=true;
  const displayed=new Map([...list.children].map(e=>[e.dataset.messageId,e.dataset.digest]));
  const waiting=messages().filter(m=>displayed.get(m.id)!==m.digest).length;
  statusEl.textContent+=' · Message updates paused while text is selected'+(waiting?' · '+waiting+' new or changed messages waiting':'');
  return;
 }
 pendingRender=false;
  const follow=nearBottom(),y=scrollY,chat=page(messages(),chatPageEndId,PAGE_SIZE),added=reconcileMessages(list,chat.items),navigated=pageNavigation;
  pageNavigation=false;
  const chatPager=document.querySelector('.lf-chat-pager'),chatPagerKey=[chat.start,chat.end,chat.total].join(':');
  if(chatPager.dataset.pageKey!==chatPagerKey){chatPager.innerHTML=pager('chat',chat);chatPager.dataset.pageKey=chatPagerKey;}
 document.querySelector('.lf-empty')?.remove();
 const host=document.querySelector('.lf-routing-host');
  const routingPage=page(deliveries(),routingPageEndId,ROUTING_PAGE_SIZE);
  reconcileMessages(host.querySelector('.lf-routing-list'),routingPage.items);
  const routingPager=host.querySelector('.lf-routing-pager'),routingPagerKey=[routingPage.start,routingPage.end,routingPage.total].join(':');
  if(routingPager.dataset.pageKey!==routingPagerKey){routingPager.innerHTML=pager('routing',routingPage);routingPager.dataset.pageKey=routingPagerKey;}
 host.querySelector('summary').textContent='Routing activity ('+deliveries().length+')';
 const btn=document.querySelector('.lf-new');
  if(follow&&added&&chat.end===chat.total&&!navigated){scrollTo(0,document.documentElement.scrollHeight);changed=0;btn.hidden=true;}else{scrollTo(0,y);const newer=chat.total-chat.end;if(newer){btn.textContent=newer+' newer message'+(newer===1?'':'s')+' ↓';btn.hidden=false;}else if(added&&!navigated){changed+=added;btn.textContent=changed+' new message'+(changed===1?'':'s')+' ↓';btn.hidden=false;}else{changed=0;btn.hidden=true;}}
}
export function startFeed(root,onChange){
  let etag='',busy=false;
  root.addEventListener('click',e=>{if(e.target.closest('.lf-new')){chatPageEndId=null;pageNavigation=true;onChange();scrollTo({top:document.documentElement.scrollHeight,behavior:'smooth'});changed=0;e.target.closest('.lf-new').hidden=true;}});
  root.addEventListener('click',e=>{const button=e.target.closest('[data-feed-page]');if(!button)return;const kind=button.dataset.feedPage,items=kind==='routing'?deliveries():messages(),size=kind==='routing'?ROUTING_PAGE_SIZE:PAGE_SIZE,current=page(items,kind==='routing'?routingPageEndId:chatPageEndId,size);let end=button.dataset.step==='older'?current.start:Math.min(items.length,current.end+size);if(end===current.end)return;const id=end===items.length?null:items[end-1]?.id||null;if(kind==='routing')routingPageEndId=id;else chatPageEndId=id;pageNavigation=true;onChange();document.querySelector(kind==='routing'?'.lf-routing':'.lf-list')?.scrollIntoView({block:'start'});});
 root.addEventListener('click',e=>{const button=e.target.closest('.lf-expand');if(!button)return;const article=button.closest('[data-message-id]');if(!article)return;const id=article.dataset.messageId,m=feed?.messages.find(m=>m.id===id);if(!m)return;const y=scrollY;if(expandedMessages.has(id))expandedMessages.delete(id);else expandedMessages.add(id);article.querySelector('.lf-message-content').innerHTML=messageBody(m);scrollTo(0,y);});
 async function poll(){if(busy||document.hidden)return;busy=true;const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),12000);try{
   const r=await fetch('/api/feed',{cache:'no-store',headers:etag?{'If-None-Match':etag}:{},signal:controller.signal});
    if(r.status!==304){if(!r.ok)throw Error('Local source unavailable');const next=await validate(await r.json());if(feed?.epoch!==next.epoch){chatPageEndId=null;routingPageEndId=null;expandedMessages.clear();}else if(feed){if(chatPageEndId===null&&document.querySelector('.lf-list')&&!nearBottom()&&next.messages.filter(m=>m.kind!=='delivery').length>messages().length)chatPageEndId=messages().at(-1)?.id||null;if(routingPageEndId===null&&document.querySelector('.lf-routing')?.open&&next.messages.filter(m=>m.kind==='delivery').length>deliveries().length)routingPageEndId=deliveries().at(-1)?.id||null;}feed=next;etag=r.headers.get('ETag')||'';}
   online=true;problem='';lastChecked=new Date().toISOString();onChange();
  }catch(e){online=false;problem=e.name==='AbortError'?'refresh timed out':e.message;onChange();}finally{clearTimeout(timer);busy=false;}}
 document.addEventListener('visibilitychange',()=>{onChange();if(!document.hidden)poll();});
 document.addEventListener('selectionchange',()=>resumeDeferred(onChange));
 window.addEventListener('focus',()=>{if(!document.hidden)poll();});poll();setInterval(poll,3000);
}
