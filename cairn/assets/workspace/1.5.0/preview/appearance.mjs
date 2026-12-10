import {PAIR_BINDINGS} from './release-ui.mjs';

const KEY='cairn-ade-appearance-by-connection-v2';
const OLD_KEY='cairn-ade-appearance-by-connection-v1';
export const ROCKS=['steady','scout','spark','anchor','puzzler','kin'];
const legacyTones=new Set(['original','moss','clay','sky','violet']);
const ROLES=Object.keys(PAIR_BINDINGS.old);
const BASE={
  codex:{id:'codex:openai:'+PAIR_BINDINGS.old.codex,role:'codex',name:'Codex',art:'steady',tone:'original',color:null,engine:'Codex / OpenAI',model:'Existing chat',job:'Collaborator'},
  claude:{id:'claude:anthropic:'+PAIR_BINDINGS.old.claude,role:'claude',name:'Claude',art:'scout',tone:'original',color:null,engine:'Claude',model:'Existing chat',job:'Collaborator'},
  specs:{id:'specs:openai-cloud:'+PAIR_BINDINGS.old.specs,role:'specs',name:'Specs',art:'anchor',tone:'original',color:null,engine:'ChatGPT Work',model:'Existing cloud chat',job:'Coordinator'},
};
if(ROLES.length!==3||ROLES.some(role=>!BASE[role]))throw Error('Appearance roster differs from exact source binding');
const baseFor=(role,scope='old')=>BASE[role]?{...BASE[role],id:scope==='current'?BASE[role].id.replace(PAIR_BINDINGS.old[role],PAIR_BINDINGS.new[role]):BASE[role].id}:null;
const defaults=()=>Object.fromEntries(['old','current'].flatMap(scope=>ROLES.map(role=>[baseFor(role,scope).id,{art:BASE[role].art,tone:'original',color:null}])));
export const validColor=value=>typeof value==='string'&&/^#[0-9a-f]{6}$/i.test(value);
let chosen=defaults();
let draft=null;
let saveProblem=false;

export function appearanceMember(role,scope='old'){const base=baseFor(role,scope);return base?{...base,...chosen[base.id]}:null;}
export function appearanceMembers(scope='old'){return ROLES.map(role=>appearanceMember(role,scope));}

// Reported seats have their own display keys. Never reuse a historical connection binding.
const reportedKey=/^reported:(codex|claude):(?:local_)?[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
export function reportedAppearanceMember(seat){
  const id='reported:'+seat?.role+':'+seat?.native_id;
  if(!reportedKey.test(id)||seat.status!=='compatible')return null;
  return {id,role:seat.role,name:seat.label,art:BASE[seat.role].art,tone:'original',color:null,...chosen[id],reported:true};
}
export function openReportedAppearance(seat){
  const member=reportedAppearanceMember(seat);if(!member)throw Error('No compatible reported seat');
  saveProblem=false;draft={...member,reported:true};return member;
}
export function loadAppearance(storage){
  chosen=defaults();
  try{
    const source=storage??globalThis.localStorage;
    const saved=JSON.parse(source?.getItem(KEY)||source?.getItem(OLD_KEY)||'null');
    if((saved?.version===2||saved?.version===1)&&saved.members&&typeof saved.members==='object'){
      for(const [key,v] of Object.entries(saved.members))if(reportedKey.test(key)&&ROCKS.includes(v?.art)){
        chosen[key]={art:v.art,tone:legacyTones.has(v.tone)?v.tone:'original',color:validColor(v.color)?v.color.toLowerCase():null};
      }
      for(const role of Object.keys(SEATS)){const v=cleanSeat(role,saved.members['seat:'+role]);if(v)chosen['seat:'+role]=v;}
      for(const scope of ['old','current'])for(const role of ROLES){
        const key=baseFor(role,scope).id,v=saved.members[key];
        if(!ROCKS.includes(v?.art))continue;
        const tone=legacyTones.has(v?.tone)?v.tone:'original';
        chosen[key]={art:v.art,tone,color:saved.version===2&&validColor(v.color)?v.color.toLowerCase():null};
      }
    }
  }catch{} // Unavailable or corrupt local storage leaves the exact team on original artwork.
  return appearanceMembers();
}

export function updateAppearance(role,art,color,storage,tone='original',scope='old'){
  if(!BASE[role]||!ROCKS.includes(art)||(color!==null&&!validColor(color))||!legacyTones.has(tone))throw Error('Invalid appearance choice');
  const next={...chosen,[baseFor(role,scope).id]:{art,tone:color?'original':tone,color:color?.toLowerCase()??null}};
  try{
    const target=storage??globalThis.localStorage;
    if(typeof target?.setItem!=='function')throw Error('Storage unavailable');
    target.setItem(KEY,JSON.stringify({version:2,members:next}));
  }catch{return {persisted:false,member:appearanceMember(role,scope)};}
  chosen=next;
  return {persisted:true,member:appearanceMember(role,scope)};
}

export function openAppearance(role,scope='old'){if(!BASE[role])throw Error('Unknown member');saveProblem=false;draft={role,scope,...chosen[baseFor(role,scope).id]};return appearanceMember(role,scope);}
export function chooseAppearanceArt(art){if(!draft||!ROCKS.includes(art))throw Error('Invalid rock choice');draft.art=art;}
export function chooseAppearanceColor(color){if(!draft||!validColor(color))throw Error('Invalid color choice');draft.color=color.toLowerCase();draft.tone='original';}
export function resetAppearanceColor(){if(!draft)throw Error('No appearance draft');draft.color=null;draft.tone='original';}
export function saveAppearance(storage){if(!draft)throw Error('No appearance draft');let result;
  if(draft.reported){
    const next={...chosen,[draft.id]:{art:draft.art,tone:draft.tone,color:draft.color}};
    try{const target=storage??globalThis.localStorage;if(typeof target?.setItem!=='function')throw Error('Storage unavailable');target.setItem(KEY,JSON.stringify({version:2,members:next}));chosen=next;result={persisted:true,member:{...draft}};}
    catch{result={persisted:false,member:{...draft}};}
  }else result=updateAppearance(draft.role,draft.art,draft.color,storage,draft.tone,draft.scope);saveProblem=!result.persisted;if(result.persisted)draft=null;return result;}
export function cancelAppearance(){draft=null;saveProblem=false;}
export function appearancePanel(portrait){
  if(!draft)return '<p>Choose a teammate in Team & connections.</p>';
  const member=draft.reported?{...draft}:{...appearanceMember(draft.role,draft.scope),art:draft.art,tone:draft.tone,color:draft.color};
  const label=String(member.name).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const rocks=ROCKS.map(art=>'<button type="button" class="rc-rock-option" data-action="choose-live-art" data-art="'+art+'" aria-pressed="'+(draft.art===art)+'">'+portrait({...member,art})+'<span>'+art[0].toUpperCase()+art.slice(1)+'</span></button>').join('');
  const picker='<label class="rc-color-control" for="rc-rock-color"><span>Pick any color for '+label+'’s rock</span><input id="rc-rock-color" type="color" value="'+(member.color||'#a9b8a4')+'"><output for="rc-rock-color">'+(member.color||'Original')+'</output></label>';
  return '<div class="rc-appearance-preview">'+portrait(member)+'<div><strong>'+label+'</strong><p>This rock only. Other teammates keep their colors.</p></div></div>'+
    '<div class="ca-field-label">Rock</div><div class="rc-rock-options" role="group" aria-label="Choose rock">'+rocks+'</div>'+
    '<div class="ca-field-label">Color</div><div class="rc-color-options">'+picker+'<button type="button" class="ca-button" data-action="reset-live-color">Original color</button></div>'+
    (draft.reported?'<p class="rc-appearance-limit">Saved in this browser for this reported seat only. Its source name stays unchanged. Artwork does not verify an author, connect a chat, or change a reusable teammate preset.</p>':'<p class="rc-appearance-limit">This appearance belongs to the selected existing chat. It does not change its native identity, permission, role, or other teammates. Reusable teammate presets are being designed separately.</p>')+
    (saveProblem?'<p role="alert">Could not save appearance. Your draft is still here; retry or cancel. The previous saved appearance is unchanged.</p>':'')+
    '<div class="ca-actions"><button type="button" class="ca-button ca-primary" data-action="save-live-appearance">'+(saveProblem?'Retry save':'Save appearance')+'</button><button type="button" class="ca-button" data-action="close">Cancel</button></div>';
}

// Living workspace seats (M2C): one saved look per partner, in this browser only.
// Artwork, color, nickname and role label never change a native chat or its identity.
export const SEAT_ROLES=['Builder','Reviewer','Researcher','Writer','Planner','Teammate'];
const SEATS={codex:{name:'Codex',art:'steady',job:'Builder'},claude:{name:'Claude',art:'scout',job:'Reviewer'},gemini:{name:'Gemini',art:'spark',job:'Researcher'}};
function cleanSeat(role,v){
  if(!SEATS[role]||!v||typeof v!=='object'||!ROCKS.includes(v.art))return null;
  const name=typeof v.name==='string'?v.name.replace(/[ -]/g,'').trim().slice(0,28):'';
  return {art:v.art,tone:'original',color:validColor(v.color)?v.color.toLowerCase():null,name:name||SEATS[role].name,job:SEAT_ROLES.includes(v.job)?v.job:SEATS[role].job};
}
export function seatAppearance(role){
  if(!SEATS[role])return null;
  return {id:role,role,color:null,tone:'original',...SEATS[role],...chosen['seat:'+role],engine:SEATS[role].name};
}
export function saveSeatAppearance(role,value,storage){
  const next=cleanSeat(role,value);if(!next)throw Error('Invalid appearance choice');
  const members={...chosen,['seat:'+role]:next};
  try{const target=storage??globalThis.localStorage;if(typeof target?.setItem!=='function')throw Error('Storage unavailable');target.setItem(KEY,JSON.stringify({version:2,members}));}
  catch{return {persisted:false,member:seatAppearance(role)};}
  chosen=members;return {persisted:true,member:seatAppearance(role)};
}

// Reusable teammates and per-chat teammate slots (M2C Phase 1B).
// A teammate is a look plus optional "how they act" text and a preferred engine and model.
// A chat holds slots; each slot points at a teammate and may override it for that chat only.
// The server store is the lasting copy when it is switched on; this browser copy is the
// fallback and cache. Nothing here selects a recipient, a native chat or a permission.
const TEAM_KEY='cairn-ade-team-v1';
export const ENGINES={codex:'Codex',claude:'Claude',gemini:'Gemini'};
export const BUDGETS=[[800,'Brief'],[2000,'Standard'],[4000,'Extended']];
export const LIMITS={name:28,model:64,personality:2000,instructions:8000,slots:4,library:48,query:512,link:128,rooms:128};
const line=(v,max)=>typeof v==='string'?v.replace(/[\x00-\x1f\x7f]/g,' ').trim().slice(0,max):'';
const prose=(v,max)=>typeof v==='string'?v.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g,'').slice(0,max):'';
const slug=v=>typeof v==='string'&&/^[A-Za-z0-9:_-]{1,64}$/.test(v)?v:null;
let team={library:{},rooms:{}};
// Built-in teammates have stable ids: uuid5(NAMESPACE_URL,'cairn:builtin:<provider>'), the same on
// every PC so the server store can hold them. Older browsers saved them as 'codex' / 'claude' / 'gemini'.
export const BUILTIN={codex:'2cbcf19f-d368-5fe9-ab0b-7d4ec8a93a8e',claude:'4314debb-d230-50ed-a7ef-8381fa33fafb',gemini:'b8839072-092a-5a51-a98a-ec4540ea2ff3'};
// v0.4.0–0.4.2 mistakenly sanitized these public constants. A server-saved
// placeholder is a real custom profile; only unsaved browser aliases converge.
const LEGACY_BUILTIN={'00000000-0000-4000-9000-000000000006':BUILTIN.codex,'00000000-0000-4000-9000-000000000008':BUILTIN.claude,'00000000-0000-4000-9000-000000000011':BUILTIN.gemini};
let serverProfileIds=null;
const BUILTIN_PROVIDER=Object.fromEntries(Object.entries(BUILTIN).map(([p,id])=>[id,p]));
export const canonId=id=>BUILTIN[id]||(serverProfileIds&&!serverProfileIds.has(id)&&LEGACY_BUILTIN[id])||id;
export const isBuiltIn=id=>!!BUILTIN_PROVIDER[canonId(id)];
function cleanTeammate(v,base={}){
  if(!v||typeof v!=='object')return null;
  const provider=ENGINES[v.provider]?v.provider:ENGINES[base.provider]?base.provider:'codex';
  return {art:ROCKS.includes(v.art)?v.art:base.art||'steady',color:validColor(v.color)?v.color.toLowerCase():null,name:line(v.name,LIMITS.name)||base.name||ENGINES[provider],
    job:SEAT_ROLES.includes(v.job)?v.job:base.job||'Teammate',provider,model:line(v.model,LIMITS.model),personality:prose(v.personality,LIMITS.personality),instructions:prose(v.instructions,LIMITS.instructions),handoff:cleanHandoff(v.handoff),
    ...(cleanTrust(v.trust)?{trust:cleanTrust(v.trust)}:{})};
}
const builtIn=id=>{const s=seatAppearance(BUILTIN_PROVIDER[canonId(id)]);return s?{art:s.art,color:s.color,name:s.name,job:s.job,provider:s.role,model:'',personality:'',instructions:''}:null;};
export function teammate(id){
  id=canonId(id);const base=builtIn(id),saved=team.library[id];
  if(!base&&!saved)return null;
  return {id,tone:'original',builtIn:!!base,...(base||{}),...(saved||{})};
}
export function teamLibrary(){return [...Object.values(BUILTIN),...Object.keys(team.library).filter(id=>!isBuiltIn(id))].map(teammate);}
function cleanSlot(v){
  if(!v||typeof v!=='object'||!slug(v.id)||!slug(v.teammate))return null;
  v={...v,teammate:canonId(v.teammate)};
  const o=v.overrides&&typeof v.overrides==='object'?v.overrides:{},overrides={};
  if(ROCKS.includes(o.art))overrides.art=o.art;
  if(o.color===null||validColor(o.color))overrides.color=o.color?.toLowerCase()??null;
  if(line(o.name,LIMITS.name))overrides.name=line(o.name,LIMITS.name);
  if(SEAT_ROLES.includes(o.job))overrides.job=o.job;
  if(ENGINES[o.provider])overrides.provider=o.provider;
  if(typeof o.model==='string')overrides.model=line(o.model,LIMITS.model);
  if(typeof o.personality==='string')overrides.personality=prose(o.personality,LIMITS.personality);
  if(typeof o.instructions==='string')overrides.instructions=prose(o.instructions,LIMITS.instructions);
  const h=cleanHandoff(o.handoff);if(Object.keys(h).length)overrides.handoff=h;
  if(cleanTrust(o.trust))overrides.trust=cleanTrust(o.trust);
  // Access applies to fresh chats only and is read-only unless edit was chosen explicitly. Linked chats keep their own app's permissions.
  return {id:v.id,teammate:v.teammate,mode:v.mode==='link'?'link':'fresh',link:line(v.link,LIMITS.link),workspace:slug(v.workspace),access:v.mode!=='link'&&v.access==='workspace_edit'?'workspace_edit':'read_only',overrides};
}
// Baton collaboration settings (owner ruling 2b134f24e012, Phase A). Global defaults live in this
// browser; a chat may override any of them in its own context. Absent keys mean "use the default".
const COLLAB_KEY='cairn-ade-collab-v1';
export const HOP_CHOICES=[null,30,12,4];
// Context & handoff (owner ruling f930c58727b4, Phase B): when a seat's own context gets full, Cairn may suggest a fresh seat.
// handoff: ask = suggest and wait for you, auto = hand off by itself when the chat is idle, manual = never suggest.
// target: % of each model's own window; the soft checkpoint zone opens 20 points earlier. token_cap: optional absolute cap.
export const HANDOFF_POLICIES=['ask','auto','manual'];
export const TARGET_CHOICES=[50,65,75,85];
export const CAP_CHOICES=[null,150000,250000,400000];
const HANDOFF_KEYS=['handoff','target','token_cap'];
// Seat trust tiers (owner ruling 88d1781d70e8, Phase B.2). How far Cairn trusts one seat's replies, orthogonal to Read-only/Edit:
// trusted = a peer; advisory = an unverified contributor whose claims are passed on with a verify-first frame; sandbox = an observer
// whose replies are never quoted to peers. trust_guard turns tiers and the silent-fallback guard on or off for every chat on this PC.
// Tiers live in this browser (and in Cairn's seat-trust file via its own route); they never ride in a profile or slot record.
export const TRUST_TIERS=['trusted','advisory','sandbox'];
export const cleanTrust=v=>TRUST_TIERS.includes(v)?v:null;
// Default recipients: unselected in chats with two or more teammates (Solo chats always keep their one teammate picked).
export const COLLAB_DEFAULT=Object.freeze({collaborate:true,max_hops:null,recipients:'unselected',handoff:'ask',target:75,token_cap:null,trust_guard:true});
export function cleanCollab(v,whole=false){
  const out={};
  if(v&&typeof v==='object'&&!Array.isArray(v)){
    if(typeof v.collaborate==='boolean')out.collaborate=v.collaborate;
    if(Object.hasOwn(v,'max_hops')&&HOP_CHOICES.includes(v.max_hops))out.max_hops=v.max_hops;
    if(v.recipients==='sticky'||v.recipients==='unselected')out.recipients=v.recipients;
    if(HANDOFF_POLICIES.includes(v.handoff))out.handoff=v.handoff;
    if(TARGET_CHOICES.includes(v.target))out.target=v.target;
    if(Object.hasOwn(v,'token_cap')&&CAP_CHOICES.includes(v.token_cap))out.token_cap=v.token_cap;
    if(typeof v.trust_guard==='boolean')out.trust_guard=v.trust_guard;
  }
  return whole?{...COLLAB_DEFAULT,...out}:out;
}
let collabGlobal={...COLLAB_DEFAULT};
export function loadCollab(storage){
  collabGlobal={...COLLAB_DEFAULT};
  try{const saved=JSON.parse((storage??globalThis.localStorage)?.getItem(COLLAB_KEY)||'null');if(saved?.version===1)collabGlobal=cleanCollab(saved.defaults,true);}catch{}
  return {...collabGlobal};
}
export const collabDefaults=()=>({...collabGlobal});
// Applies for this session even when the browser cannot keep it; persisted says whether it was kept.
export function saveCollabDefaults(patch,storage){
  const next=cleanCollab({...collabGlobal,...cleanCollab(patch)},true);collabGlobal=next;
  try{const target=storage??globalThis.localStorage;if(typeof target?.setItem!=='function')throw Error('Storage unavailable');target.setItem(COLLAB_KEY,JSON.stringify({version:1,defaults:next}));}
  catch{return {persisted:false,defaults:{...next}};}
  return {persisted:true,defaults:{...next}};
}
// The settings one chat uses: its own choices over the global defaults. own lists what this chat set itself.
export function collabSettings(own){const mine=cleanCollab(own);return {...collabGlobal,...mine,own:mine};}
// Only the context & handoff part of a settings object (a teammate or a seat may set just these).
export function cleanHandoff(v){const c=cleanCollab(v);return Object.fromEntries(HANDOFF_KEYS.filter(k=>Object.hasOwn(c,k)).map(k=>[k,c[k]]));}
// One seat's effective policy: the seat (or its teammate) over this chat over the global defaults.
export function handoffFor(seat,chat){const c=collabSettings(chat);return {handoff:c.handoff,target:c.target,token_cap:c.token_cap,...cleanHandoff(seat)};}
export const softZone=target=>Math.max(10,target-20);
function cleanContext(v){
  const p=v?.prefeed||{},tokens=BUDGETS.some(([n])=>n===p.tokens)?p.tokens:2000;
  return {sharing:typeof v?.sharing==='boolean'?v.sharing:null,prefeed:{mode:['project','query'].includes(p.mode)?p.mode:'off',query:line(p.query,LIMITS.query),tokens},collab:cleanCollab(v?.collab)};
}
function cleanRoom(v){
  const slots=[],seen=new Set();
  for(const raw of Array.isArray(v?.slots)?v.slots.slice(0,LIMITS.slots):[]){const s=cleanSlot(raw);if(s&&!seen.has(s.id)){seen.add(s.id);slots.push(s);}}
  return {slots,context:cleanContext(v?.context)};
}
export function loadTeam(storage){
  serverProfileIds=null;
  team={library:{},rooms:{}};
  try{
    const saved=JSON.parse((storage??globalThis.localStorage)?.getItem(TEAM_KEY)||'null');
    if(saved?.version!==1)return team;
    let legacy=false;
    for(const [raw,v] of Object.entries(saved.library||{}).slice(0,LIMITS.library)){const id=slug(raw)&&canonId(raw),t=id&&cleanTeammate(v,builtIn(id)||{});if(t&&!(id!==raw&&team.library[id]))team.library[id]=t;if(id!==raw)legacy=true;}
    for(const [id,v] of Object.entries(saved.rooms||{}).slice(-LIMITS.rooms))if(slug(id)){team.rooms[id]=cleanRoom(v);if((v?.slots||[]).some(s=>BUILTIN[s?.teammate]))legacy=true;}
    // Rewrite older provider-named ids once, so this browser and the server agree from now on.
    if(legacy)persist(team,storage);
  }catch{} // Unavailable or corrupt storage leaves the built-in teammates.
  return team;
}
function persist(next,storage){
  try{const target=storage??globalThis.localStorage;if(typeof target?.setItem!=='function')throw Error('Storage unavailable');target.setItem(TEAM_KEY,JSON.stringify({version:1,...next}));}
  catch{return false;}
  team=next;return true;
}
export function saveTeammate(id,value,storage){
  const key=slug(id)&&canonId(id),next=key&&cleanTeammate(value,builtIn(key)||team.library[key]||{});if(!next)throw Error('Invalid teammate');
  if(!team.library[key]&&!isBuiltIn(key)&&Object.keys(team.library).length>=LIMITS.library)throw Error('My Teammates is full. Remove one before adding another.');
  return {persisted:persist({library:{...team.library,[key]:next},rooms:team.rooms},storage),teammate:teammate(key)};
}
export function removeTeammate(id,storage){
  id=canonId(id);if(isBuiltIn(id)||!team.library[id])return {persisted:false};
  const library={...team.library};delete library[id];
  const rooms=Object.fromEntries(Object.entries(team.rooms).map(([k,r])=>[k,{...r,slots:r.slots.filter(s=>s.teammate!==id)}]));
  return {persisted:persist({library,rooms},storage)};
}
// Server profiles fill the library when the store is live (profile shape: Codex contract ae38a52fc474).
export function adoptProfiles(profiles){
  if(!Array.isArray(profiles))return;
  serverProfileIds=new Set(profiles.map(p=>p?.id).filter(id=>slug(id)));
  // Preserve canonical browser edits if both keys exist; never alias incoming
  // server records or rewrite the server's historical slot snapshots.
  for(const [old,id] of Object.entries(LEGACY_BUILTIN))if(!serverProfileIds.has(old)){
    if(team.library[old]&&!team.library[id])team.library[id]=team.library[old];
    delete team.library[old];
    for(const room of Object.values(team.rooms))for(const s of room.slots)if(s.teammate===old)s.teammate=id;
  }
  for(const p of Array.isArray(profiles)?profiles.slice(0,LIMITS.library):[]){
    const id=slug(p?.id)&&canonId(p.id);if(!id)continue;
    const old=team.library[id]||builtIn(id)||{},t=cleanTeammate({...old,name:p.name,art:p.rock,color:p.color,personality:p.personality,instructions:p.instructions,job:typeof p.role==='string'?p.role:Array.isArray(p.default_roles)?p.default_roles[0]:old.job,provider:p.default_provider??old.provider,model:p.default_model??old.model},old);
    if(t)team.library[id]=t;
  }
}
export const wireProfile=t=>({id:t.id,name:t.name,rock:t.art,color:t.color,role:t.job,personality:t.personality,instructions:t.instructions,default_provider:t.provider,default_model:t.model});
export function roomTeam(room){return team.rooms[room]?{slots:team.rooms[room].slots.filter(s=>teammate(s.teammate)),context:team.rooms[room].context}:null;}
export function saveRoomTeam(room,value,storage){
  if(!slug(room))throw Error('Invalid chat');
  const next=cleanRoom(value);next.slots=next.slots.filter(s=>teammate(s.teammate));
  return {persisted:persist({library:team.library,rooms:{...team.rooms,[room]:next}},storage),room:next};
}
export const defaultContext=()=>cleanContext(null);
// A slot as shown: the teammate, with this chat's own changes laid over it.
// trust: the seat's own tier, else its teammate's, else Trusted (the same default Cairn applies to an unset seat).
export function slotView(slot){const t=teammate(slot.teammate);return t?{...t,...slot.overrides,trust:cleanTrust(slot.overrides.trust)||cleanTrust(t.trust)||'trusted',handoff:{...(t.handoff||{}),...(slot.overrides.handoff||{})},slot:slot.id,teammate:t.id,mode:slot.mode,link:slot.link,workspace:slot.workspace||null,access:slot.mode==='fresh'&&slot.access==='workspace_edit'?'workspace_edit':'read_only',edited:Object.keys(slot.overrides).length>0}:null;}
