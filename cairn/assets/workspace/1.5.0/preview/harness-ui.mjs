import {createSetupClient,validSetupHarness} from './team-setups.mjs';
// A read-only view of the pinned Harness Library shelf and a hand-written workflow example.
const esc=v=>String(v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const titles={goal_contract:'Goal contract',roles:'Roles',capabilities:'Capabilities',context_policy:'Context policy',collaboration_graph:'Collaboration graph',control_envelope:'Control envelope',return_contract:'Return contract'};
let shelf=null,draft=null,error='',loading=true,tab='shelf',selected=null,highlight=null,setups=null;
const text=v=>v==null?'<span class="hl-empty">Not specified</span>':esc(v);
function value(v){
 if(v==null)return text(v);
 if(Array.isArray(v))return v.length?'<ul class="hl-value-list">'+v.map(x=>'<li>'+value(x)+'</li>').join('')+'</ul>':'<span class="hl-empty">None listed</span>';
 if(typeof v==='object')return '<dl class="hl-value-map">'+Object.entries(v).map(([k,x])=>'<div><dt>'+esc(k.replaceAll('_',' '))+'</dt><dd>'+value(x)+'</dd></div>').join('')+'</dl>';
 return text(v);
}
const countRoles=e=>e?.contract?.roles&&typeof e.contract.roles==='object'?Object.keys(e.contract.roles).length:0;
function entryButton(e){return '<button type="button" class="hl-entry" data-harness-action="entry" data-id="'+esc(e.id)+'" aria-pressed="'+(selected===e.id)+'"><span class="hl-entry-top"><strong>'+text(e.name)+'</strong><span class="hl-badge" data-status="'+esc(e.status)+'">'+text(e.status)+'</span></span><span>'+text(e.summary)+'</span><small>'+text(e.rung?.replaceAll('_',' '))+' · '+countRoles(e)+' roles</small></button>';}
function evidence(e){return '<details class="hl-evidence"><summary>Evidence ('+e.evidence.length+')</summary><div class="hl-evidence-list">'+e.evidence.map(item=>'<article><strong>'+text(item.verdict)+'</strong> · '+text(item.kind)+' · '+text(item.date)+'<p>'+text(item.claim)+'</p><small>Marker: '+text(item.marker)+' · Cairn nodes: '+value(item.node_ids)+'</small></article>').join('')+'</div></details>';}
function detail(e){return '<section class="hl-detail"><div class="hl-detail-heading"><div><div class="ca-eyebrow">Real Harness Library entry · '+text(e.rung?.replaceAll('_',' '))+'</div><h3>'+text(e.name)+'</h3><p>'+text(e.summary)+'</p></div><span class="hl-badge" data-status="'+esc(e.status)+'">'+text(e.status)+'</span></div><p class="hl-meta">Version '+text(e.version)+' · '+countRoles(e)+' roles · earned status from recorded evidence</p>'+(e.drift?'<p class="hl-warning">Manifest claims '+text(e.claimed_status)+'; evidence earns '+text(e.status)+'.</p>':'')+(e.problems.length?'<div class="hl-warning"><strong>Validation findings</strong>'+value(e.problems)+'</div>':'')+'<div class="hl-contract">'+Object.entries(titles).map(([key,title],i)=>'<details '+(i<2?'open':'')+'><summary>'+title+'</summary>'+value(e.contract[key])+'</details>').join('')+'</div>'+evidence(e)+'<details class="hl-evidence"><summary>Caveats, reuse, and provenance</summary>'+['caveats','drafts_not_proven','reuse','reference_doc','cairn_nodes','supersedes','superseded_by'].map(key=>'<div class="hl-field"><strong>'+esc(key.replaceAll('_',' '))+'</strong>'+value(e[key])+'</div>').join('')+'<small>Manifest: '+text(e.file)+' · SHA-256 '+text(e.digest)+'</small></details><div class="hl-disabled"><button data-setup-action="create" data-setup-id="'+esc(e.id)+'" '+(!validSetupHarness(e)||!setups?.state.enabled||setups?.state.busy?'disabled':'')+'>Create team setup</button><span id="hl-use-reason">Choose saved teammates for these roles. Saving an arrangement does not start work.</span></div></section>';}
function shelfView(){
 if(!shelf)return '<p role="status">'+(loading?'Reading the local Harness Library…':esc(error||'Shelf unavailable'))+'</p>';
 const e=shelf.entries.find(x=>x.id===selected)||shelf.entries[0];
 return '<p class="hl-source">Read-only shelf · '+shelf.entries.length+' manifests · checked '+text(shelf.checked_at)+' · statuses are earned from evidence.</p>'+(shelf.errors.length?'<div class="hl-warning">'+shelf.errors.length+' manifest read errors'+value(shelf.errors)+'</div>':'')+'<div class="hl-layout"><nav class="hl-list" aria-label="Harness Library entries">'+shelf.entries.map(entryButton).join('')+'</nav>'+(e?detail(e):'<p>No entries.</p>')+'</div>';
}
const cites=arr=>arr.map(([a,b])=>'<button type="button" class="hl-cite" data-harness-action="cite" data-first="'+a+'" data-last="'+b+'">Source '+a+(a===b?'':'–'+b)+'</button>').join(' ');
function step(st){return '<article class="hl-step"><div><strong>'+text(st.text)+'</strong>'+(st.review_point?'<span class="hl-badge" data-status="TESTED">Review point</span>':'')+'</div><p>Role: '+text(st.role)+' · After: '+(st.depends_on.length?st.depends_on.map(text).join(', '):'start')+'</p>'+(st.needs.length?'<p>Needs: '+st.needs.map(text).join(', ')+'</p>':'')+'<div>'+cites(st.cites)+'</div></article>';}
function workflowView(){
 if(!draft)return '<p role="status">'+(loading?'Reading the example draft…':esc(error||'Example unavailable'))+'</p>';
 const steps=draft.derived.step_order.map(id=>draft.proposed.steps.find(s=>s.id===id));
 return '<div class="hl-workflow"><div class="hl-example">EXAMPLE · hand-written proposal · DRAFT · no work assigned or run</div><h3>'+text(draft.title)+'</h3><p>'+text(draft.proposed.goal_contract.objective)+' '+cites(draft.proposed.goal_contract.cites)+'</p><div class="hl-workflow-grid"><section class="hl-source-lines"><h4>Source checklist</h4><p>'+text(draft.source.title)+' · '+text(draft.source.date)+'</p><ol>'+draft.source.lines.map((line,i)=>'<li id="hl-source-'+(i+1)+'" data-line="'+(i+1)+'" data-highlight="'+(highlight&&i+1>=highlight[0]&&i+1<=highlight[1])+'"><span>'+text(line)+'</span></li>').join('')+'</ol></section><section><h4>Proposed steps</h4>'+steps.map(step).join('')+'</section></div><div class="hl-workflow-tail"><section><h4>Proposed roles</h4>'+draft.proposed.roles.map(r=>'<div class="hl-field"><strong>'+text(r.id)+' · '+text(draft.assignments[r.id]==='open'?'Unassigned':'Example assignment')+'</strong><p>'+text(r.purpose)+' '+cites(r.cites)+'</p></div>').join('')+'</section><section><h4>Goal and return</h4><div class="hl-field"><strong>Deliverables</strong>'+value(draft.proposed.goal_contract.deliverables)+'</div><div class="hl-field"><strong>Stop criteria</strong>'+value(draft.proposed.goal_contract.stop_criteria)+'</div><div class="hl-field"><strong>Control envelope</strong>'+value(draft.proposed.control_envelope)+'</div><div class="hl-field"><strong>Return contract</strong>'+value(draft.proposed.return_contract)+'</div></section></div><details class="hl-evidence" open><summary>Open questions ('+draft.open_questions.length+')</summary>'+draft.open_questions.map(q=>'<p>'+text(q.text)+' '+cites(q.cites)+'</p>').join('')+'</details><div class="hl-disabled"><button disabled aria-describedby="hl-assign-reason">Assign roles</button><button disabled aria-describedby="hl-assign-reason">Save workflow</button><span id="hl-assign-reason">This is a source-cited example. Import, assignment, saving, and execution are not connected.</span></div></div>';
}
export function harnessLibrary(){return '<div class="hl-page">'+(setups?.view()||'')+'<div class="ca-page-heading"><div><div class="ca-eyebrow">Reusable ways to work</div><h2>Harness Library</h2><p>Inspect real working contracts and the evidence behind each one.</p></div></div><div class="hl-tabs" role="group" aria-label="Library view"><button data-harness-action="tab" data-tab="shelf" aria-pressed="'+(tab==='shelf')+'">Real shelf</button><button data-harness-action="tab" data-tab="workflow" aria-pressed="'+(tab==='workflow')+'">Workflow example</button><button data-harness-action="refresh">Refresh local source</button></div>'+(tab==='shelf'?shelfView():workflowView())+'</div>';}
function checkShelf(v){if(v?.schema!=='cairn-harness-shelf/0'||v.read_only!==true||!Array.isArray(v.entries)||!Array.isArray(v.errors)||!Array.isArray(v.ladder))throw Error('Shelf response failed validation');return v;}
function checkDraft(v){if(v?.schema!=='cairn-workflow-draft/0'||v.example!==true||v.status!=='DRAFT'||!Array.isArray(v.source?.lines)||!Array.isArray(v.proposed?.steps)||!Array.isArray(v.derived?.step_order))throw Error('Example response failed validation');return v;}
export function startHarness(root,onChange){
 setups=createSetupClient(onChange,root);setups.start();
 async function load(){
  loading=true;error='';onChange();
  const results=await Promise.allSettled(['/api/shelf','/api/workflow-example'].map(async url=>{const r=await fetch(url,{cache:'no-store'});if(!r.ok)throw Error('Local source unavailable');return r.json();}));
  try{if(results[0].status!=='fulfilled')throw results[0].reason;shelf=checkShelf(results[0].value);setups.setHarnesses(shelf.entries);selected=shelf.entries.some(e=>e.id===selected)?selected:shelf.entries[0]?.id||null;}catch(e){error=e.message;shelf=null;setups.setHarnesses([]);}
  try{if(results[1].status!=='fulfilled')throw results[1].reason;draft=checkDraft(results[1].value);}catch(e){draft=null;if(!error)error='Workflow example unavailable. The real shelf can still be used.';}
  loading=false;onChange();
 }
 root.addEventListener('click',e=>{const b=e.target.closest('button[data-harness-action]');if(!b)return;const action=b.dataset.harnessAction;
  if(action==='refresh'){load();return;}
  if(action==='tab')tab=b.dataset.tab;
  if(action==='entry')selected=b.dataset.id;
  if(action==='cite')highlight=[Number(b.dataset.first),Number(b.dataset.last)];
  onChange();
  if(action==='cite')root.querySelector('#hl-source-'+highlight[0])?.scrollIntoView({behavior:'smooth',block:'center'});
 });
 load();
}
