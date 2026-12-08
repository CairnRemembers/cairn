// Mount only from Garden's pinned integration. Import and status are passive.
// M2C: when the workspace is running its frame fills the whole window; Start, Stop and
// the storage numbers stay here, tucked behind the workspace's own sidebar and Inspector.
const WORDS={STOPPED:'The workspace is stopped.',RUNNING:'The workspace is running.',STARTING:'Starting the workspace…',STOPPING:'Stopping the workspace…',RECOVERING:'Recovering…'};
const STORE={INSPECTED:'Checked',FIRST_RUN:'First run',RECOVERY_REQUIRED:'Needs recovery'};
const PREVIOUS={CLEAN:'Stopped cleanly',UNCLEAN:'Did not stop cleanly',FIRST_RUN:'None yet'};
// M2D everyday setup. Every field name the setup API uses is read here and nowhere else.
const ENGINE_NAMES={claude:'Claude',codex:'Codex',gemini:'Gemini'};
// Setup endpoints (GET /api/ade/setup-status, POST /api/ade/everyday-setup).
// A local folder the server may admit. It only shapes the request; the server checks the folder for real.
export const absolutePath=p=>typeof p==='string'&&p.length<=1024&&!/[\u0000-\u001f]/.test(p)&&(/^[A-Za-z]:[\\/]/.test(p)||/^\\\\[^\\]+\\[^\\]+/.test(p)||/^\/(?!\/)/.test(p));
export function readSetup(v){
 if(v?.schema!=='ade-everyday-onboarding/1'||!['everyday','strict'].includes(v.mode)||!Array.isArray(v.engines)||!Array.isArray(v.workspaces))return null;
 const str=(x,n)=>typeof x==='string'&&x.trim()?x.trim().slice(0,n):null;
 const engines=v.engines.filter(e=>ENGINE_NAMES[e?.id]).slice(0,6).map(e=>({id:e.id,installed:e.installed===true,available:e.available===true,version:str(e.version,40),driver:str(e.driver,32),note:str(e.note,240)}));
 const workspaces=v.workspaces.filter(w=>typeof w?.id==='string'&&absolutePath(w.path)).slice(0,32).map(w=>({id:w.id.slice(0,64),path:w.path}));
 const consent=v.consent&&Number.isInteger(v.consent.version)&&typeof v.consent.text==='string'&&v.consent.text.trim()?{version:v.consent.version,text:v.consent.text.trim().slice(0,600)}:null;
 if(v.mode==='everyday'&&!consent)return null;
 return {mode:v.mode,configured:v.configured===true,engines,workspaces,consent,token:typeof v.token==='string'&&v.token?v.token:null};
}
// The folder's own name, for the short summary line. The full path is kept in its title.
const leaf=p=>String(p).replace(/[\\/]+$/,'').split(/[\\/]/).pop()||p;
const CSS=`
#ade-controls.ade-m2c{display:grid;justify-items:center;gap:12px;max-width:520px;margin:6vh auto 24px;padding:34px 30px 26px;border:1px solid var(--line,#363329);border-radius:16px;background:var(--card,#1c1b14);text-align:center}
#ade-controls.ade-m2c[data-mode=bar]{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-start;gap:10px 14px;max-width:none;margin:0 0 12px;padding:10px 14px;text-align:left;border-radius:10px}
#ade-controls.ade-m2c[data-mode=bar] .ade-cairn,#ade-controls.ade-m2c[data-mode=bar] .ade-more{display:none}
#ade-controls.ade-m2c h3{margin:0;font:400 23px/1.1 Anton,CairnAnton,Impact,'Arial Narrow',sans-serif;letter-spacing:.05em;text-transform:uppercase}
#ade-controls.ade-m2c[data-mode=bar] h3{font-size:15px}
#ade-controls.ade-m2c h3 small{font:11px ui-monospace,'SF Mono',Menlo,Consolas,monospace;letter-spacing:.12em;text-transform:none;color:var(--moss,#7ca38c);vertical-align:3px;margin-left:9px}
#ade-controls.ade-m2c p{margin:0;font-size:13.5px;line-height:1.55}
#ade-controls.ade-m2c .ade-status{opacity:.8}
#ade-controls.ade-m2c [role=alert]{opacity:1;border-left:3px solid #d69a80;padding:6px 10px;text-align:left}
#ade-controls.ade-m2c .ade-actions{display:flex;flex-wrap:wrap;justify-content:center;gap:10px;margin-top:8px}
#ade-controls.ade-m2c button{font:inherit;font-size:13.5px;font-weight:500;border:1px solid var(--border-strong,#3a3528);border-radius:6px;background:var(--card2,#1c1a12);color:var(--ink,#e8e2d2);padding:8px 16px;cursor:pointer}
#ade-controls.ade-m2c button:not(:disabled):hover{border-color:var(--ink,#e8e2d2)}
#ade-controls.ade-m2c button:focus-visible{outline:2px solid var(--ink,#e8e2d2);outline-offset:2px}
#ade-controls.ade-m2c button:disabled{opacity:.45;cursor:not-allowed}
#ade-controls.ade-m2c button.ade-primary{background:var(--ink,#e8e2d2);border-color:var(--ink,#e8e2d2);color:var(--paper,#16140e);font-weight:600;padding:10px 26px;font-size:15px;letter-spacing:.1px}
#ade-controls.ade-m2c button.ade-primary:not(:disabled):hover{filter:brightness(1.08)}
#ade-controls.ade-m2c button.ade-secondary{padding:10px 20px;font-size:15px}
#ade-controls.ade-m2c[data-mode=bar] button{padding:6px 14px;font-size:13.5px}
#ade-controls.ade-m2c .ade-more{width:100%;text-align:left;font-size:12.5px;opacity:.85;margin-top:6px}
#ade-controls.ade-m2c .ade-more summary{cursor:pointer;text-align:center;opacity:.7}
#ade-controls.ade-m2c .ade-more>*+*{margin-top:8px}
#ade-controls.ade-m2c dl{display:grid;grid-template-columns:auto minmax(0,1fr);gap:4px 14px;margin:0}
#ade-controls.ade-m2c dt{opacity:.65}
#ade-controls.ade-m2c dd{margin:0;overflow-wrap:anywhere}
#ade-controls.ade-m2c [hidden]{display:none}
#ade-controls.ade-m2c[data-setup=open]{margin-top:3vh;padding-top:22px;gap:8px}
#ade-controls.ade-m2c[data-setup=open] .ade-cairn{width:56px;height:96px}
#ade-controls.ade-m2c[data-mode=bar] .ade-setup,#ade-controls.ade-m2c[data-mode=bar] .ade-setup-line{display:none}
#ade-controls.ade-m2c .ade-setup{width:100%;text-align:left;border:1px solid var(--line,#363329);border-radius:12px;background:var(--card2,#1c1a12);padding:16px 18px 14px;margin-top:4px}
#ade-controls.ade-m2c .ade-setup h4{margin:0 0 2px;font-size:14.5px;font-weight:600}
#ade-controls.ade-m2c .ade-setup>p{opacity:.75;font-size:12.5px}
#ade-controls.ade-m2c .ade-steps{list-style:none;margin:10px 0 0;padding:0;display:grid;gap:11px;counter-reset:ade-step}
#ade-controls.ade-m2c .ade-steps>li{position:relative;padding-left:34px;min-width:0;counter-increment:ade-step}
#ade-controls.ade-m2c .ade-steps>li::before{content:counter(ade-step);position:absolute;left:0;top:0;width:22px;height:22px;border-radius:50%;border:1px solid var(--border-strong,#3a3528);display:grid;place-items:center;font:12px/1 ui-monospace,'SF Mono',Menlo,Consolas,monospace;opacity:.85}
#ade-controls.ade-m2c .ade-steps strong{font-size:13.5px;font-weight:600}
#ade-controls.ade-m2c .ade-steps small{display:block;font-size:12px;opacity:.7;line-height:1.45}
#ade-controls.ade-m2c .ade-engines{display:flex;flex-wrap:wrap;gap:6px;margin:6px 0 2px;padding:0;list-style:none}
#ade-controls.ade-m2c .ade-engine{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--line,#363329);border-radius:999px;padding:3px 10px 3px 8px;font-size:12.5px}
#ade-controls.ade-m2c .ade-engine i{width:7px;height:7px;border-radius:50%;background:#9bb59e}
#ade-controls.ade-m2c .ade-engine[data-tone=limited] i{background:#d4bb84}
#ade-controls.ade-m2c .ade-engine[data-tone=missing]{opacity:.6}
#ade-controls.ade-m2c .ade-engine[data-tone=missing] i{background:transparent;border:1px solid currentColor}
#ade-controls.ade-m2c .ade-folders span{overflow-wrap:anywhere;font:12.5px ui-monospace,Consolas,monospace}
#ade-controls.ade-m2c .ade-folder-hint{color:#d69a80;font-size:12px;min-height:0}
#ade-controls.ade-m2c .ade-engine code{font:11.5px ui-monospace,Consolas,monospace;opacity:.75}
#ade-controls.ade-m2c .ade-folders{display:grid;gap:4px;margin:6px 0 4px}
#ade-controls.ade-m2c .ade-folders label{display:flex;align-items:center;gap:8px;font-size:13px;cursor:pointer}
#ade-controls.ade-m2c .ade-folders input{accent-color:#9bb59e;margin:0}
#ade-controls.ade-m2c .ade-add{display:flex;gap:6px;margin-top:4px}
#ade-controls.ade-m2c .ade-add input{flex:1;min-width:0;font:inherit;font-size:12.5px;border:1px solid var(--border-strong,#3a3528);border-radius:6px;background:var(--paper,#16140e);color:var(--ink,#e8e2d2);padding:6px 9px}
#ade-controls.ade-m2c .ade-add button{padding:6px 12px;font-size:12.5px}
#ade-controls.ade-m2c .ade-consent{margin:6px 0 0;padding-left:18px;font-size:12.5px;line-height:1.55}
#ade-controls.ade-m2c .ade-update{font-size:12px;opacity:.8;margin-top:4px}
#ade-controls.ade-m2c .ade-strict{display:inline-block;font:10.5px/1.5 ui-monospace,'SF Mono',Menlo,Consolas,monospace;letter-spacing:.18em;text-transform:uppercase;border:1px solid var(--gold,#d4bb84);color:var(--gold,#d4bb84);border-radius:4px;padding:1px 6px;margin-left:8px;vertical-align:2px}
#ade-controls.ade-m2c .ade-setup-line{font-size:12.5px;opacity:.75}
#ade-controls.ade-m2c .ade-setup-line button,#ade-controls.ade-m2c .ade-textlink{border:0;background:none;padding:0 2px;font-size:12.5px;text-decoration:underline;text-underline-offset:2px;color:inherit}
.ade-pill{position:fixed;left:12px;bottom:12px;z-index:2147483001;font:13px/1.4 "Segoe UI",system-ui,sans-serif;border:1px solid var(--border-strong,#3a3528);border-radius:6px;background:var(--card2,#1c1b14);color:var(--ink,#e8e2d2);padding:7px 14px;cursor:pointer}
`;
let sheet=null,collapsed=false,active=null,mounts=0;
const FULL='position:fixed;inset:0;width:100vw;height:100vh;height:100dvh;border:0;border-radius:0;margin:0;z-index:2147483000;background:var(--paper,#16140e)';
// Theme synchronization: the two themes Garden and the workspace share. Anything else is ignored both ways.
export const THEMES=['dawn','dusk'];
// The loopback address the Controller reports for the running workspace (child.workspace_url). Anything else is not framed.
// Core's workspace_host sends the origin without a trailing '/': accept both, always hand back the canonical 'http://127.0.0.1:<port>/'.
export const workspaceUrl=u=>typeof u==='string'&&/^http:\/\/127\.0\.0\.1:[1-9][0-9]{0,4}\/?$/.test(u)?(u.endsWith('/')?u:u+'/'):null;
// Garden marks Dusk as body[data-theme=dusk]; no mark is Dawn.
const gardenTheme=()=>document.body?.dataset?.theme==='dusk'?'dusk':'dawn';
function style(){
 if(sheet||typeof CSSStyleSheet!=='function'||!Array.isArray(document.adoptedStyleSheets))return;
 sheet=new CSSStyleSheet();sheet.replaceSync(CSS);document.adoptedStyleSheets=[...document.adoptedStyleSheets,sheet];
}
// The real Living Stones, rendered once from the workspace's own artwork (Steady, Scout
// and Kin, three colors) so the Start card shows the same stones as the workspace.
const STONES='data:image/webp;base64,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';
function cairn(){
 const img=document.createElement('img');img.src=STONES;img.alt='';img.width=92;img.height=157;return img;
}
// One listener for the page; it serves whichever control mount is current.
if(typeof globalThis.addEventListener==='function')globalThis.addEventListener('message',e=>active?.message(e));
// onLeave: the workspace's Garden button returns to Garden in one click (no confirm). Without it, Garden folds the workspace to these controls.
// onTheme: the workspace's Dawn/Dusk choice, already checked against THEMES. theme: Garden's current theme, sent to the workspace.
export function mountADEControls(root,{onStateChange=()=>{},onLeave=null,onTheme=null,theme=gardenTheme}={}){
 if(!root||root.dataset.adeMounted)return;root.dataset.adeMounted='true';
 let csrf=null,generation=null,offer=null,busy=false,lastState=null,lastStatus=null,frameReady=false,pill=null,pillTimer=null,observer=null,owned=null,gone=false,timer=null,themeWatch=null,sentTheme=null;
 const me=String(++mounts);
 style();root.className='ade-m2c';
 const make=(tag,role,textContent='')=>{const el=document.createElement(tag);el.dataset.ade=role;el.textContent=textContent;return el;};
 const mark=cairn();if(mark.setAttribute)mark.setAttribute('class','ade-cairn');
 const title=make('h3','title','Cairn Workspace'),version=make('small','version');
 const status=make('p','status');status.className='ade-status';status.setAttribute('role','status');
 const refusal=make('p','refusal');refusal.hidden=true;refusal.setAttribute('role','alert');
 const start=make('button','start','Start workspace');start.type='button';start.className='ade-primary';
 const confirm=make('button','confirm');confirm.type='button';confirm.className='ade-primary';confirm.hidden=true;
 const stop=make('button','stop','Stop');stop.type='button';
 const wide=make('button','full','Open full page');wide.type='button';wide.hidden=true;
 const popout=make('button','popout','Open in new window');popout.type='button';popout.hidden=true;
 const review=make('button','review','Review before starting');review.type='button';review.className='ade-secondary';
 const actions=make('div','actions');actions.className='ade-actions';actions.append(start,confirm,stop,wide,popout,review);
 const more=make('details','more');more.className='ade-more';
 const summary=make('summary','summary','Details');
 const detail=make('p','detail','Closing a browser tab does not stop the workspace. Use Stop. It also stops when the dashboard server exits. To add or change project folders, stop the workspace, then choose Change setup.');
 const usage=make('p','usage');
 const preview=make('div','preview');
 more.append(summary,detail,usage,preview);title.append(version);
 // First run: which engines are here, which folders fresh chats may use, and what Start agrees to.
 const card=make('section','setup');card.className='ade-setup';card.hidden=true;card.setAttribute('aria-label','Set up your workspace');
 const line=make('p','setup-line');line.className='ade-setup-line';line.hidden=true;
 let setup=null,setupOpen=false,setupFor=null,picked=new Set(),extra=[],typed='';
 root.replaceChildren(mark,title,line,status,card,refusal,actions,more);
 const buttons=value=>{for(const b of [start,confirm,stop,review])b.disabled=value;};
 const el=(tag,props={},...kids)=>{const e=document.createElement(tag);for(const [k,v] of Object.entries(props))if(k==='data')Object.assign(e.dataset,v);else if(k in e)e[k]=v;else e.setAttribute(k,v);e.append(...kids.filter(x=>x!==null&&x!==undefined&&x!==false));return e;};
 const strict=()=>setup?.mode==='strict';
 // The server accepts setup changes only after a clean stop, so recovery is never held behind a save it would refuse.
 const needsSetup=()=>!!setup&&!strict()&&lastState!=='UNCLEAN'&&(!setup.configured||setupOpen);
 const isSaved=p=>!!setup?.workspaces.some(w=>w.path===p);
 const unsaved=()=>folderList().some(p=>picked.has(p)!==isSaved(p));
 const folderState=()=>!picked.size?'Tick at least one folder.':unsaved()?'Not saved yet. Start workspace saves your choice.':'Saved.';
 const folderList=()=>[...new Set([...(setup?.workspaces||[]).map(w=>w.path),...extra])];
 const engineText=e=>ENGINE_NAMES[e.id]+(e.installed?(e.version?' '+e.version:''):' · not installed');
 const engineTone=e=>!e.installed?'missing':e.available?'ready':'limited';
 function renderSetup(){
  // Strict mode keeps its Sealed card in view while the review is open; the everyday card steps aside for a review.
  const idle=['STOPPED','UNCLEAN'].includes(lastState),show=!!setup&&idle&&(!offer||strict());
  card.hidden=!(show&&(needsSetup()||strict()));line.hidden=!(show&&card.hidden&&setup.configured&&!strict()&&!offer);root.dataset.setup=card.hidden?'':'open';
  // Rebuilt only when what it shows changes, so the 2.5-second status poll never steals focus from the folder box.
  const key=JSON.stringify([setup,setupOpen,lastState,show,card.hidden,line.hidden,extra]);if(!show||key===renderSetup.key){renderSetup.key=show?key:null;gate();return;}renderSetup.key=key;
  const notes=setup.engines.filter(e=>e.installed&&e.note).map(e=>el('p',{className:'ade-update',data:{adeNote:e.id}},ENGINE_NAMES[e.id]+': '+e.note));
  if(!card.hidden){
   const engines=el('ul',{className:'ade-engines'},...setup.engines.map(e=>el('li',{className:'ade-engine',data:{tone:engineTone(e),engine:e.id},title:!e.installed?'Not found on this PC. Install it yourself if you want it; Cairn never downloads an engine.':e.available?'Ready for fresh chats'+(e.driver?' through '+e.driver:''):'Installed, but fresh chats cannot use it yet. Linked chats still work.'},el('i'),engineText(e),e.installed&&e.driver&&e.driver!==e.id?el('code',{},e.driver):null)));
   const none=!setup.engines.some(e=>e.installed);
   const stepEngines=el('li',{},el('strong',{},'Your AI engines'),el('small',{},none?'No engine was found on this PC. Install Claude Code, Codex or Gemini, then reload this page.':'Found on this PC. Cairn never downloads one.'),engines,...notes);
   if(strict()){card.replaceChildren(el('h4',{},'Strict start',el('span',{className:'ade-strict'},'Sealed')),el('p',{},'This install checks every start against its sealed record. Review before starting shows exactly what will run.'),el('ol',{className:'ade-steps'},stepEngines));gate();return;}
   const pending=el('small',{role:'status',data:{ade:'folder-state'}},folderState());
   const boxes=el('div',{className:'ade-folders',role:'group','aria-label':'Project folders'},...folderList().map(p=>{const box=el('input',{type:'checkbox',value:p,checked:picked.has(p),data:{adeFolder:p}});box.addEventListener('change',()=>{box.checked?picked.add(p):picked.delete(p);pending.textContent=folderState();gate();});return el('label',{title:p},box,el('span',{},p),isSaved(p)?null:el('em',{data:{adePending:p}},'not saved yet'));}));
   const input=el('input',{type:'text',value:typed,placeholder:'Paste a folder path, for example C:\\Projects\\my-site',spellcheck:false,autocomplete:'off','aria-label':'Folder path to allow',data:{ade:'folder-path'}});
   const add=el('button',{type:'button',data:{ade:'folder-add'}},'Add folder');
   const hint=el('small',{className:'ade-folder-hint',role:'status'});
   input.addEventListener('input',()=>{typed=input.value;add.disabled=!typed.trim();hint.textContent='';});add.disabled=!typed.trim();
   input.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();add.click();}});
   add.addEventListener('click',()=>{const p=typed.trim();if(!absolutePath(p)){hint.textContent='Use the full path of a folder on this PC.';return;}typed='';if(!folderList().includes(p))extra=[...extra,p];picked.add(p);renderSetup();card.querySelector('[data-ade=folder-path]')?.focus();});
   const stepFolders=el('li',{},el('strong',{},'Project folder'),el('small',{},'Fresh chats and linked chats work only inside the folders you tick.'),boxes,el('div',{className:'ade-add'},input,add),hint,pending);
   const stepConsent=el('li',{},el('strong',{},'What Start means'),el('small',{},'Pressing Start workspace agrees to this:'),el('ul',{className:'ade-consent',data:{adeConsent:String(setup.consent.version)}},...setup.consent.text.split(/;\s*/).map(t=>t.trim()).filter(Boolean).map(t=>el('li',{},t.replace(/^./,c=>c.toUpperCase()).replace(/[^.!?]$/,c=>c+'.')))));
   card.replaceChildren(el('h4',{},setup.configured?'Your setup':'Set up in a minute'),el('p',{},setup.configured?'Change what this workspace may use, then start.':'Three quick checks, then one click to start.'),el('ol',{className:'ade-steps'},stepEngines,stepFolders,stepConsent),...(setup.configured?[el('button',{type:'button',className:'ade-textlink',data:{ade:'setup-close'},onclick:()=>{setupOpen=false;extra=[];picked=new Set(setup.workspaces.map(w=>w.path));renderSetup();}},'Keep current setup')]:[]));
  }
  if(!line.hidden){const folders=setup.workspaces.map(w=>leaf(w.path));
   line.replaceChildren(setup.engines.filter(e=>e.installed).map(engineText).join(' · ')+(folders.length?' · Folder'+(folders.length>1?'s':'')+': '+folders.join(', '):'')+' ',lastState==='UNCLEAN'?'· Review recovery first. If Stop cannot finish, restart the dashboard before changing folders.':el('button',{type:'button',data:{ade:'setup-open'},onclick:()=>{setupOpen=true;renderSetup();}},'Change setup'),...notes);
   line.title=setup.workspaces.map(w=>w.path).join('\n');}
  gate();
 }
 // Start is held back only while the everyday setup is incomplete. Strict mode keeps its own review.
 function gate(){
  if(!lastStatus||busy)return;const idle=['STOPPED','UNCLEAN'].includes(lastState);
  const blocked=needsSetup()&&(!picked.size||!setup.engines.some(e=>e.installed&&e.available)||!setup.token);
  start.disabled=lastStatus.dashboard_stopping||!idle||blocked;start.title=!blocked?'':!picked.size?'Choose a project folder first':!setup.token?'Setup is not accepting changes right now':'No engine on this PC can start fresh chats yet';
 }
 function takeSetup(v){
  const next=readSetup(v);if(!next){setup=null;renderSetup();return false;}
  const saved=next.workspaces.map(w=>w.path);
  if(!setup)picked=new Set(saved);else{for(const p of saved)picked.add(p);extra=extra.filter(p=>!saved.includes(p));}
  setup=next;renderSetup();return true;
 }
 async function loadSetup(){
  setupFor=lastState;
  try{takeSetup(await request('/api/ade/setup-status'));}catch{setup=null;renderSetup();}
 }
 // Saves the ticked folders and the consent shown above, nothing else. No message is sent.
 async function saveSetup(){
  if(busy||!setup?.token)return false;busy=true;buttons(true);refusal.hidden=true;
  const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),45000);
  try{
   const r=await fetch('/api/ade/everyday-setup',{method:'POST',headers:{'Content-Type':'application/json','X-Cairn-CSRF':setup.token},body:JSON.stringify({workspace_paths:folderList().filter(p=>picked.has(p)),consent:{version:setup.consent.version,accepted:true}}),signal:abort.signal});
   const v=await r.json().catch(()=>({}));
   if(!r.ok||v.saved!==true)throw Error(typeof v.error==='string'?v.error.slice(0,300):'The setup was not saved. Nothing was started.');
   if(!readSetup(v))throw Error('The setup answer was not understood. Nothing was started.');
   setup=null;takeSetup(v);setupOpen=false;extra=[];return true;
  }catch(e){refusal.textContent=e.name==='AbortError'?'The setup did not answer in time. Nothing was started.':e.message;refusal.hidden=false;return false;}
  finally{clearTimeout(timer);busy=false;buttons(false);renderSetup();}
 }
 async function startClicked(){
  if(needsSetup()&&!await saveSetup())return;
  return action('/api/ade/preview',{},!strict());
 }
 // The running workspace's checked address, or null: never a stopped workspace's retained one.
 const popUrl=()=>lastStatus?.state==='RUNNING'&&lastStatus.child?.health?.state!=='UNCLEAN'?workspaceUrl(lastStatus.child?.workspace_url):null;
 function note(text,error=false){status.textContent=text;status.setAttribute('role',error?'alert':'status');}
 const frame=()=>typeof document.getElementById==='function'?document.getElementById('workspace-frame'):null;
 // Full page: the workspace frame covers the window, so the dashboard's narrow column,
 // margins and page scrollbar are out of the picture. Leaving restores every style.
 // Give back only what this mount took. A frame or page lock that a newer mount owns is left alone.
 function release(f){
  const page=document.documentElement;
  if(f&&f.dataset.adeOwner===me){f.style.cssText=f.dataset.adeInline||'';delete f.dataset.adeInline;delete f.dataset.adeFull;delete f.dataset.adeOwner;}
  if(page.dataset.adeOwner===me){page.style.overflow=page.dataset.adeOverflow||'';delete page.dataset.adeOverflow;delete page.dataset.adeOwner;}
  clearTimeout(pillTimer);pill?.remove();pill=null;
 }
 function layout(){
  if(gone)return;
  // Garden only frames a running workspace, so before the first status answer a frame is taken full page at once (no small-frame flash).
  const f=frame(),want=!!f&&(lastState==='RUNNING'||lastState===null)&&!collapsed;
  root.dataset.mode=f?'bar':'card';popout.hidden=!f||!popUrl();
  // The dashboard's older line under the card still says "Review Start above"; this card replaces it.
  const stale=root.nextElementSibling;if(stale?.classList?.contains('empty'))stale.hidden=!f;wide.hidden=!f||want;review.hidden=!!f||!['STOPPED','UNCLEAN'].includes(lastState);
  if(f!==owned){release(owned);owned=f;frameReady=false;hello();}
  if(want===(!!f&&f.dataset.adeOwner===me&&f.dataset.adeFull==='1'))return;
  if(!want){release(f);return;}
  const page=document.documentElement;
  if(f.dataset.adeInline===undefined)f.dataset.adeInline=f.style.cssText;
  f.dataset.adeOwner=me;f.dataset.adeFull='1';f.style.cssText=FULL;
  if(page.dataset.adeOverflow===undefined)page.dataset.adeOverflow=page.style.overflow||'';page.dataset.adeOwner=me;page.style.overflow='hidden';
  clearTimeout(pillTimer);pillTimer=setTimeout(()=>{if(!gone&&owned?.dataset.adeOwner===me&&!frameReady&&!pill&&root.isConnected){pill=document.createElement('button');pill.type='button';pill.className='ade-pill';pill.textContent='Workspace controls';pill.addEventListener('click',()=>{collapsed=true;layout();});document.body.append(pill);}},4000);
 }
 // Runs once per mount, however many of the observer and the timer notice the removal.
 function leave(){if(gone)return;gone=true;clearInterval(timer);observer?.disconnect();themeWatch?.disconnect();release(owned);owned=null;if(active===api)active=null;}
 function post(message){
  const f=owned;if(!f)return;
  try{f.contentWindow.postMessage({source:'cairn-ade-host',...message},new URL(f.src).origin);}catch{}
 }
 // A frame that was already open when this mount took over is asked to introduce itself again.
 function hello(){post({type:'hello'});}
 // Garden's Dawn/Dusk, sent once the frame is ready and again whenever Garden changes it.
 function sendTheme(force=false){if(!frameReady)return;let t;try{t=theme();}catch{return;}if(!THEMES.includes(t)||(!force&&t===sentTheme))return;sentTheme=t;post({type:'theme',theme:t});}
 function tellFrame(){
  if(!frameReady||!lastStatus)return;
  post({type:'state',release:lastStatus.child?.release??null,storage:lastStatus.child?.storage??null});
 }
 // Stop asked for from inside the full-page workspace. If it fails, the frame steps back so
 // the reason and the Stop button here are in view, and the workspace is told as well.
 async function stopFromFrame(){
  const result=await action('/api/ade/stop',{});
  if(result.ok)return;
  if(result.busy){post({type:'result',action:'stop',ok:false,error:'The dashboard is busy with another workspace action. Try Stop again in a moment.'});return;}
  collapsed=true;layout();post({type:'result',action:'stop',ok:false,error:String(result.error||'Stop did not complete.').slice(0,300)});
 }
 const api={message(e){
  const f=owned,m=e.data;if(gone||!f||!root.isConnected||e.source!==f.contentWindow||m?.source!=='cairn-ade-ui')return;
  try{if(e.origin!==new URL(f.src).origin)return;}catch{return;}
  if(m.type==='ready'){frameReady=true;clearTimeout(pillTimer);pill?.remove();pill=null;tellFrame();sendTheme(true);}
  else if(m.type==='collapse'){collapsed=true;layout();}
  // Back to Garden in one click. The frame is given back first, then Garden navigates; the workspace keeps running.
  else if(m.type==='leave'){if(typeof onLeave!=='function'){collapsed=true;layout();return;}release(owned);onLeave();}
  else if(m.type==='theme'){if(THEMES.includes(m.theme)&&typeof onTheme==='function'){sentTheme=m.theme;onTheme(m.theme);}}
  else if(m.type==='stop')stopFromFrame();
 }};
 active=api;
 function showOffer(value){
  offer=value;preview.replaceChildren();more.open=true;
  const p=value.preview,previous=p.previous?.state||p.boot_index?.previous?.state;
  const fields=[['Codex chat',p.target?.native_id||'Unavailable'],['Account',p.target?.account||'Unavailable'],['Last session',PREVIOUS[previous]||previous||'Unknown'],['Message store',STORE[p.state]||p.state],['Saved messages',p.message_count??'Unknown'],['Waiting to send',p.queue_count??'Checked after recovery'],['Waiting to be recorded',p.capture_backlog??'Checked after recovery']];
  if(p.targets?.claude)fields.splice(2,0,['Claude chat',p.targets.claude.native_id],['Claude account',p.targets.claude.account]);
  const list=document.createElement('dl');for(const [key,value] of fields){const dt=document.createElement('dt'),dd=document.createElement('dd');dt.textContent=key;dd.textContent=String(value);list.append(dt,dd);}preview.append(list);
  for(const q of p.queued||[]){const row=document.createElement('p');row.textContent=q.id+' · '+q.recipient+' · '+q.state+(q.position?' · waiting '+q.position:'')+' · '+q.summary;preview.append(row);}
  if(p.pause){const pause=document.createElement('p');pause.textContent=p.pause;preview.append(pause);}
  for(const text of Object.values(p.pause_by_recipient||{})){const pause=document.createElement('p');pause.textContent=text;preview.append(pause);}
  for(const action of p.actions||[]){const row=document.createElement('p');row.textContent=action;preview.append(row);}
  confirm.textContent=value.confirmation||'Start workspace';confirm.hidden=false;start.hidden=true;
  note(value.error||value.detail||'Something changed since the last start. Review this, then confirm.');
 }
 function clearOffer(){offer=null;confirm.hidden=true;start.hidden=false;preview.replaceChildren();}
 async function request(path,payload){
  const abort=new AbortController(),timer=setTimeout(()=>abort.abort(),payload===undefined?2000:45000);
  try{
   const r=await fetch(path,payload===undefined?{cache:'no-store',signal:abort.signal}:{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':csrf},body:JSON.stringify(payload),signal:abort.signal});
   const v=await r.json();
   if(!r.ok&&v.state!=='REVIEW_AGAIN')throw Error(v.error||'The workspace result is unconfirmed. Refresh status.');
   return v;
  }finally{clearTimeout(timer);}
 }
 async function refresh(){
  if(busy)return;
  try{
   const v=await request('/api/ade/status');
   if(busy||!root.isConnected)return;
   if(v.schema!=='ade-garden-control/1'||typeof v.csrf!=='string')throw Error('The workspace controls are unavailable.');
   if(generation&&generation!==v.generation)clearOffer();
   csrf=v.csrf;generation=v.generation;lastStatus=v;
   const release=v.child?.release;
   version.textContent=typeof release==='string'&&/^\d{1,4}\.\d{1,4}\.\d{1,4}$/.test(release)?release:'';
   const sizes=v.child?.storage;
   usage.textContent=sizes?'Application: '+sizes.app_bytes.toLocaleString()+' bytes · Saved data: '+(sizes.data.complete?'':'at least ')+sizes.data.bytes.toLocaleString()+' bytes'+(sizes.data.complete?'':' (bounded count; some files were not counted)'):'';
   const previous=lastState;lastState=v.state;
   if(v.state==='STOPPED')collapsed=false;
   // Reconcile RUNNING even on first mount and after a transient reachability miss.
   // Only a RUNNING workspace has an address: a stopped Backend keeps its last child.workspace_url, which must never reach the host.
   if(v.state==='RUNNING'||(previous!==null&&previous!==v.state&&['STOPPED','UNCLEAN'].includes(v.state))){const state=v.child?.health?.state==='UNCLEAN'?'UNCLEAN':v.state;onStateChange(state,{url:state==='RUNNING'?workspaceUrl(v.child?.workspace_url):null});}
   const health=v.child?.health;
   if(health?.state==='UNCLEAN'){
    clearOffer();
    note(health.detail||'Paused: the workspace needs attention. Stop, then review before starting again.',true);
   }else if(!offer)note(v.state==='UNCLEAN'?'The last session did not stop cleanly. Review the recovery plan before starting.':WORDS[v.state]||'Workspace status: '+String(v.state).toLowerCase()+'.',v.state==='UNCLEAN');
   const idle=['STOPPED','UNCLEAN'].includes(v.state);
   start.disabled=review.disabled=v.dashboard_stopping||!idle;start.hidden=!idle||!!offer;
   start.textContent=v.state==='UNCLEAN'?'Review recovery':'Start workspace';
   stop.disabled=v.state==='STOPPED'||v.dashboard_stopping;stop.hidden=v.state==='STOPPED';
   if(idle&&setupFor!==v.state)loadSetup();else if(!idle)setupFor=null;
   renderSetup();layout();tellFrame();
  }catch(e){note('Paused: workspace health could not be verified. Stop, then review before starting again.',true);start.disabled=true;confirm.disabled=true;}
 }
 // Start is one click when the server reports a clean, empty, unchanged restart; the
 // server still rechecks the same preview before launching. Anything else is reviewed.
 async function action(path,payload,direct=false){
  if(busy||!csrf)return {ok:false,busy:true};busy=true;buttons(true);
  refusal.textContent='';refusal.hidden=true;let result={ok:true};
  try{
   let v=await request(path,payload);
   const quick=v&&v.quick_start&&typeof v.quick_start==='object'?v.quick_start.eligible===true:v&&v.one_click===true;
   if(direct&&v.state==='PREVIEW'&&quick&&!v.error&&typeof v.nonce==='string'){note('Starting the workspace…');v=await request('/api/ade/start',{generation:v.generation,nonce:v.nonce,intent:'quick'});}
   if(['PREVIEW','REVIEW_AGAIN'].includes(v.state))showOffer(v);else{clearOffer();note(WORDS[v.state]||'Workspace status: '+String(v.state).toLowerCase()+'.');}
  }
  catch(e){clearOffer();refusal.textContent=e.message;refusal.hidden=false;result={ok:false,error:e.message};}
  finally{busy=false;buttons(false);await refresh();}
  return result;
 }
 start.addEventListener('click',startClicked);
 review.addEventListener('click',()=>action('/api/ade/preview',{}));
 confirm.addEventListener('click',()=>{if(offer)action('/api/ade/start',{generation:offer.generation,nonce:offer.nonce,intent:'reviewed'});});
 stop.addEventListener('click',()=>action('/api/ade/stop',{}));
 wide.addEventListener('click',()=>{collapsed=false;layout();});
 // Open in new window: the checked running address only, synchronously in the click so pop-up blockers allow it.
 popout.addEventListener('click',()=>{const u=popUrl();if(!u)return;const w=window.open(u,'cairn-workspace','popup,width=1280,height=860');if(!w)note('Your browser kept the workspace from opening in its own window. Allow pop-ups for Cairn, or keep using it here.');});
 if(typeof MutationObserver==='function'&&root.parentNode){observer=new MutationObserver(()=>{if(root.isConnected)layout();else leave();});observer.observe(root.parentNode,{childList:true});}
 if(typeof MutationObserver==='function'&&document.body){themeWatch=new MutationObserver(()=>sendTheme());themeWatch.observe(document.body,{attributes:true,attributeFilter:['data-theme']});}
 layout();
 refresh();timer=setInterval(()=>{if(!root.isConnected){leave();return;}if(!document.hidden)refresh();},2500);
}
