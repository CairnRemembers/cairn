import {catalog,profileControls,storeControls} from './teammates.mjs';
const E = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// Character IDs belong to Cairn's presentation catalog, never to a provider.
export const OPTIONS = ['steady','scout','spark','anchor','puzzler','kin'].map(id=>({id,label:id[0].toUpperCase()+id.slice(1)}));
export const CONNECTIONS = [
 {id:'',label:'Choose later',status:'No connection selected. Nothing starts from this preview.'},
 {id:'codex',tier:'CONNECTABLE',label:'Codex · local',status:'Local conversation preference. ADE creation and sending are not connected.'},
 {id:'claude',tier:'CONNECTABLE',label:'Claude Code · local',status:'Local conversation preference. ADE creation and sending are not connected.'},
 {id:'chatgpt',tier:'PLANNED',label:'ChatGPT · cloud · planned',status:'Cloud conversation preference only. No ADE connection is active.'},
 {id:'specs',tier:'PLANNED',label:'Specs · coordination chat · reference',status:'Existing separate coordination chat reference. Selecting it does not connect or control that chat.'},
 {id:'grok',tier:'MANUAL-ONLY',label:'Grok · manual reference',status:'Manual reference retained from the earlier design. No Grok connection or API integration is active in ADE.'},
 {id:'muse',tier:'MANUAL-ONLY',label:'Muse · manual reference',status:'Manual reference retained from the earlier design. No Muse connection or API integration is active in ADE.'},
 {id:'dot',tier:'LIMITED',label:'Dot · limited design reference',status:'Limited design reference retained from the earlier preview. No ADE chat or local-tool route is connected.'}
];
const SCOPE=[['thread','This conversation'],['project','Selected project'],['vault','Selected memories']];
const byId=id=>OPTIONS.find(o=>o.id===id);
const run=(entry,id)=>entry.runs[id];
const engine=(entry,id)=>CONNECTIONS.find(c=>c.id===run(entry,id).engine)?.label||'Choose later';
const profile=(entry,id)=>entry.profiles[id];
export function resolvedRole(entry,id){
 const r=run(entry,id),p=profile(entry,id),connection=CONNECTIONS.find(c=>c.id===r.engine);
 return r.role.trim()||p.default_roles.map(v=>v.trim()).filter(Boolean).join(', ')||connection?.default_role||'Role not chosen';
}
const label=(entry,id)=>profile(entry,id).name.trim()||'Your teammate';
const stone=(entry,id,portrait)=>portrait({art:profile(entry,id).rock,color:profile(entry,id).hex,tone:'original'});
export function defaultEntry(){
 const profiles=Object.fromEntries(OPTIONS.map(o=>{const id=crypto.randomUUID();return [id,{teammate_id:id,name:o.label,rock:o.id,hex:null,default_roles:[],personality:'',instructions:''}];}));
 const ids=Object.keys(profiles);
 return {mode:'solo',surface:'chat',targets:[ids[0]],project:'none',harness:'none',profiles,starters:[...ids],
 snapshots:{[ids[0]]:JSON.parse(JSON.stringify(profiles[ids[0]]))},
 scopes:Object.fromEntries(ids.map(id=>[id,'thread'])),runs:Object.fromEntries(ids.map(id=>[id,{engine:'',model:'',role:''}]))};
}
export function updateRun(entry,id,field,value){
 if(!entry.profiles[id]||!['engine','model','role'].includes(field)||typeof value!=='string')return false;
 if(field==='engine'&&!CONNECTIONS.some(c=>c.id===value))return false;
 entry.runs[id][field]=value.slice(0,field==='engine'?30:60);
 if(field==='engine')entry.runs[id].model='';
 return true;
}
function optionCard(entry,o,portrait){return `<button type="button" class="uw-option" data-action="choose-target" data-target="${o.id}" aria-pressed="${entry.targets.includes(o.id)}">${stone(entry,o.id,portrait)}<span class="uw-option-copy"><strong>${E(label(entry,o.id))}</strong><small>${E(profile(entry,o.id).default_roles.join(' · ')||'Choose a role for each task')}</small></span><span class="uw-check" aria-hidden="true">${entry.targets.includes(o.id)?'✓':'+'}</span></button>`;}
function scopeSelect(entry,id){return `<label>Shared context for ${E(label(entry,id))}<select data-scope-target="${id}">${SCOPE.map(([value,title])=>`<option value="${value}" ${entry.scopes[id]===value?'selected':''} ${value==='project'&&entry.project==='none'?'disabled':''}>${title}</option>`).join('')}</select></label>`;}
function runFields(entry,id){const r=run(entry,id),p=profile(entry,id);return `<div class="uw-run-fields">
 <label>Connection preference<select data-run-field="engine" data-target="${id}" aria-label="Connection preference for ${E(label(entry,id))}" aria-describedby="uw-connection-${id}">${CONNECTIONS.map(c=>`<option value="${c.id}" ${r.engine===c.id?'selected':''}>${c.label}</option>`).join('')}</select></label>
 <label>Model preference<input data-run-field="model" data-target="${id}" maxlength="60" value="${E(r.model)}" placeholder="Connection default" ${r.engine?'':'disabled'}></label>
 <label>Role for this task<input data-run-field="role" data-target="${id}" maxlength="60" value="${E(r.role)}" placeholder="${E(p.default_roles.join(', ')||'e.g. Researcher, reviewer')}"></label>
 </div><p class="uw-hint" id="uw-connection-${id}" data-connection-status="${id}"><span class="uw-tier">${E(CONNECTIONS.find(c=>c.id===r.engine)?.tier||"NOT SELECTED")}</span> ${E(CONNECTIONS.find(c=>c.id===r.engine)?.status||CONNECTIONS[0].status)}</p>`;}
function selected(entry,portrait){return `<ol class="uw-selected">${entry.targets.map(id=>`<li>
 <div class="uw-selected-main">${stone(entry,id,portrait)}<span><strong>${E(label(entry,id))}</strong><small data-role-summary="${id}">${E(resolvedRole(entry,id))}</small></span>${entry.mode==='team'?`<div class="uw-order"><button data-action="move-target" data-target="${id}" data-dir="-1" aria-label="Move ${E(label(entry,id))} earlier">↑</button><button data-action="move-target" data-target="${id}" data-dir="1" aria-label="Move ${E(label(entry,id))} later">↓</button></div>`:''}</div>
 ${runFields(entry,id)}
 </li>`).join('')}</ol>`;}
export function startView(entry,portrait){
 const runEntry={...entry,profiles:{...entry.profiles,...entry.snapshots}},catalogEntry={...entry,profiles:{...entry.profiles,...entry.savedProfiles}};
 const toggle=`<div class="uw-entry-actions"><button type="button" data-action="entry-mode" data-mode="${entry.mode==='solo'?'team':'solo'}">${entry.mode==='solo'?'+ Add team':'Use one teammate'}</button><button data-action="my-teammates">Customize teammates</button></div>`;
 const catalogMarkup=`<details class="uw-disclosure uw-catalog" data-uw-disclosure="catalog" ${entry.mode==='team'?'open':''}><summary>${entry.mode==='team'?'Choose teammates':'Change teammate'}</summary><div class="uw-options">${catalog(catalogEntry).map(o=>optionCard(catalogEntry,o,portrait)).join('')}</div></details>`;
 const settings=`<details class="uw-disclosure" data-uw-disclosure="settings"><summary>Project or way to work <small>Optional</small></summary><div class="uw-optional-fields"><label>Project<select id="uw-project"><option value="none" ${entry.project==='none'?'selected':''}>No project · quick chat</option><option value="example" ${entry.project==='example'?'selected':''}>Example project</option></select></label><label>Way to work<select id="uw-harness"><option value="none" ${entry.harness==='none'?'selected':''}>None</option><option value="make" ${entry.harness==='make'?'selected':''}>Make & review · example</option></select></label></div><p class="uw-hint">Project linking and workflow activation are not connected in this preview.</p></details>`;
 const context=`<details class="uw-disclosure" data-uw-disclosure="context"><summary>Shared context <small>Review before sharing</small></summary><div class="uw-scope-fields">${entry.targets.map(id=>scopeSelect(entry,id)).join('')}</div><p class="uw-hint">Nothing is shared from this preview. Each teammate would receive only the context you choose.</p></details>`;
 const compact=entry.targets.map(id=>`<span class="uw-compact-person">${stone(runEntry,id,portrait)}<span><strong>${E(label(runEntry,id))}</strong><small data-role-summary="${id}">${E(resolvedRole(runEntry,id))}</small></span></span>`).join('');
 const chat=`<section class="uw-chat-surface"><div class="ca-eyebrow">Your work · your teammates</div><h2>What would you like to work on?</h2><div class="uw-chat-card"><label for="uw-prompt">Your message</label><textarea id="uw-prompt" rows="3" disabled aria-describedby="uw-disabled-reason" placeholder="Ask a question or describe what you want to make…"></textarea><div class="uw-compose-row"><div class="uw-compact-selected">${compact}</div><button disabled aria-describedby="uw-disabled-reason">Start conversation</button></div><p id="uw-disabled-reason">Conversation creation and sending are not connected in this preview.</p></div>${toggle}${catalogMarkup}<details class="uw-disclosure" data-uw-disclosure="engines"><summary>Models and roles <small>Choose independently</small></summary>${selected(runEntry,portrait)}<p class="uw-hint">These are preferences for a future conversation. Available models and access must be confirmed when connecting.</p></details>${settings}${context}</section>`;
 const team=`<section class="uw-team-surface"><h2>In this conversation</h2><p class="uw-lead">Keep the character. Choose its model and role for the task.</p>${selected(runEntry,portrait)}${toggle}${catalogMarkup}${context}${settings}<p class="uw-hint">Two teammates can use the same model. Each needs its own connected conversation before work can start.</p></section>`;
 const work=`<section class="uw-work-surface"><h2>Work from this conversation</h2><div class="uw-empty-work"><strong>No linked result yet</strong><p>This conversation has not started. Results and reviews will belong here.</p></div></section>`;
 const surface=['chat','work','team'].includes(entry.surface)?entry.surface:'chat';
 return `<div class="uw-page uw-entry-page"><div class="uw-surface-tabs" role="tablist" aria-label="Draft conversation views">${['chat','work','team'].map(view=>`<button role="tab" id="uw-tab-${view}" aria-selected="${surface===view}" aria-controls="uw-surface-body" data-action="entry-surface" data-surface="${view}">${view[0].toUpperCase()+view.slice(1)}</button>`).join('')}</div><div id="uw-surface-body" role="tabpanel" aria-labelledby="uw-tab-${surface}">${surface==='team'?team:surface==='work'?work:chat}</div></div>`;
}
export function teammatesView(entry,portrait){
 const card=o=>{const p=profile(entry,o.id);return `<article class="uw-profile" data-profile="${o.id}">
 <div class="uw-profile-head">${stone(entry,o.id,portrait)}<div><strong>${E(label(entry,o.id))}</strong><small>Your character · any model</small></div></div>
 <fieldset ${entry.persistence?.rows[o.id]?.pending?'disabled':''}><label>Name<input data-profile-field="name" data-target="${o.id}" maxlength="28" value="${E(p.name)}"></label>
 <div class="uw-profile-pair"><label>Character<select data-profile-field="rock" data-target="${o.id}">${OPTIONS.map(a=>`<option value="${a.id}" ${a.id===p.rock?'selected':''}>${a.label}</option>`).join('')}</select></label><label class="uw-color-picker" data-original="${!p.hex}">Color<span class="uw-color-input"><span class="uw-color-prompt">Choose tint</span><input type="color" data-profile-field="hex" data-target="${o.id}" value="${p.hex||'#a9b8a4'}" aria-label="Choose color for ${E(label(entry,o.id))}"></span></label></div>
 <div class="uw-color-caption"><output data-color-label>${p.hex||'Original artwork'}</output><button type="button" data-action="reset-profile-color" data-target="${o.id}" ${p.hex?'':'disabled'}>Original color</button></div>
 <details class="uw-style" data-uw-disclosure="style-${o.id}"><summary>Working style <small>Optional</small></summary>
 <label>Usual roles<input data-profile-field="default_roles" data-target="${o.id}" maxlength="100" value="${E(p.default_roles.join(', '))}" placeholder="e.g. Researcher, reviewer"></label>
 <label>Personality<textarea data-profile-field="personality" data-target="${o.id}" maxlength="240" rows="2" placeholder="How should this teammate sound or work?">${E(p.personality)}</textarea></label>
 <label>Working instructions<textarea data-profile-field="instructions" data-target="${o.id}" maxlength="400" rows="2" placeholder="How should it approach the work?">${E(p.instructions)}</textarea></label></details></fieldset>${profileControls(entry,o.id)}
 </article>`;};
 const isStarter=o=>entry.starters.includes(o.id)&&!entry.persistence?.rows[o.id]?.rev;
 const saved=catalog(entry).filter(o=>!isStarter(o)),starters=catalog(entry).filter(isStarter);
 return `<div class="uw-page"><div class="ca-eyebrow">My teammates</div><h2>Make the rock yours.</h2><p class="uw-lead">Choose a name, character, color and working style. Choose models and task roles when putting a team together.</p><p class="uw-session-note">Names, characters and style are reusable configuration. Saving never connects a model or starts work.</p>${storeControls(entry)}${saved.length?`<h3>Your teammates and drafts</h3><div class="uw-profiles">${saved.map(card).join('')}</div>`:''}<details data-uw-disclosure="starter-teammates" ${!saved.length?'open':''}><summary>Starter examples · customize and save your own</summary><div class="uw-profiles">${starters.map(card).join('')}</div></details><p class="uw-hint">Limits: name 28 characters, usual roles 100 total and up to 8 roles, personality 240, working instructions 400.</p><div class="uw-entry-actions"><button data-action="start-chat">Use these teammates →</button></div></div>`;
}

export function projectsView() {
  return `<div class="uw-page"><div class="ca-eyebrow">Organization · proposed ADE view</div>
    <h2>Projects hold the work. Threads hold the talk.</h2>
    <p class="uw-lead">A quick chat can stay unfiled. A project can gather related threads, files, decisions, and results later. The current Cairn Garden already has project tags; this mock does not turn those tags into conversation containers.</p>
    <div class="uw-map">
      <article><span>01</span><h3>Project <small>Optional</small></h3><p>The goal and relevant work. Several threads may belong here without sharing all their history.</p></article>
      <article><span>02</span><h3>Thread</h3><p>One native conversation with one teammate or a chosen group. Its native identity and source coverage stay visible.</p></article>
      <article><span>03</span><h3>Teammates</h3><p>Reusable names, stones, colors, and optional style. Each thread separately binds them to real provider accounts and sessions.</p></article>
      <article><span>04</span><h3>Harness <small>Optional</small></h3><p>A reusable way to work. Selecting one never changes who can access the project or thread.</p></article>
    </div>
    <div class="uw-callout"><strong>Current boundary:</strong> Cairn Garden projects organize vault nodes by declared tags. ADE conversation-to-project linking, context-sharing previews, and new-chat routing are proposed here, not connected. Associating a project never silently widens context.</div>
  </div>`;
}
