// Scoped adaptation of context-preview-r1/context.mjs: the same GET-only
// synthetic API, mounted inside the existing ADE shell. No storage or dispatch.
const SCHEMA='cairn-context-preview/1';
export function gardenLink(value){
 if(typeof value!=='string'||/[\x00-\x20\x7f\\]/.test(value))return null;
 const match=/^http:\/\/(?:127\.0\.0\.1|localhost):([1-9][0-9]*)\/garden$/.exec(value),port=Number(match?.[1]);
 if(!match||!Number.isInteger(port)||port<1024||port>65535)return null;
 try{const url=new URL(value);return url.protocol==='http:'&&['localhost','127.0.0.1'].includes(url.hostname)&&url.pathname==='/garden'&&!url.username&&!url.password&&!url.search&&!url.hash?value:null;}catch{return null;}
}
export function contextTeamSummary(){return '<p class="wc-team-summary">Real memory access is shown separately in teammate details; the demonstration uses sample data.</p>';}
const syntheticArt={
 '00000000-0000-4000-8000-000000000001':{art:'scout',color:'#79947b'},
 '00000000-0000-4000-8000-000000000002':{art:'steady',color:'#b88164'}
};
const canonical=value=>JSON.stringify(value&&typeof value==='object'&&!Array.isArray(value)?Object.fromEntries(Object.keys(value).sort().map(k=>[k,JSON.parse(canonical(value[k]))])):value);

export function receiptMatchesSelection(receipt,selection,config){
 const person=config?.recipients?.find(p=>p.id===selection.recipient),binding=receipt?.binding;
 return !!person&&receipt.schema===SCHEMA&&receipt.preview_only===true&&receipt.dispatched===false&&receipt.saved===false&&
   /^[0-9a-f]{64}$/.test(receipt.receipt_id||'')&&Array.isArray(receipt.items)&&
   binding?.query===selection.query&&binding.recipient?.id===person.id&&binding.recipient?.revision===person.revision&&
   binding.harness?.id===config.harness.id&&binding.harness?.sha256===config.harness.sha256&&
   binding.scope?.account===person.account&&binding.scope?.project===config.project&&binding.scope?.as_of===null&&binding.scope?.session_id===null&&
   binding.budget_requested?.tokens===Number(selection.tokens)&&binding.budget_requested?.max_bytes===Math.min(Number(selection.tokens)*4,16384)&&
   canonical(receipt.provenance)===canonical(config.provenance);
}

export function createRequestGate(){
 let revision=0,controller=null;
 return {
   invalidate(){revision++;controller?.abort();controller=null;},
   begin(){revision++;controller?.abort();controller=new AbortController();return {revision,signal:controller.signal};},
   current(value){return value===revision;},
   finish(value){if(value===revision)controller=null;}
 };
}

export function contextPreviewView(){return `<div class="cp-page">
 <div class="ca-eyebrow">Demonstration sample data</div><h3>What would an example teammate receive?</h3>
 <p class="cp-lead">Choose Moss or Flint to inspect sample context and its sources.</p>
 <p class="cp-boundary">Demonstration sample data · synthetic keyword fixture. Moss and Flint are example recipients only. This preview is not bound to the selected native teammate, their role, model, instructions or scope. No actual teammate context is assembled. Nothing is sent or saved.</p>
 <form id="cp-controls"><div class="cp-fields"><label for="cp-recipient">Sample recipient<select id="cp-recipient" required></select></label><label for="cp-budget">Context budget<select id="cp-budget"><option value="800">800 estimated tokens</option><option value="2000" selected>2,000 estimated tokens</option><option value="4096">4,096 estimated tokens</option><option value="0">0 · empty preview</option></select></label></div>
 <div class="cp-person" id="cp-person"></div><label for="cp-query">What should they know?<input id="cp-query" maxlength="512" value="Seed Library" required></label>
 <div class="cp-actions"><button id="cp-preview" type="submit" class="ca-button ca-primary" disabled>Preview context</button><span class="ca-small" id="cp-scope">Loading the reviewed fixture…</span></div></form>
 <p id="cp-status" role="status" aria-live="polite">Loading…</p>
 <section id="cp-result" hidden><p class="cp-stale" role="status">Selection changed. This earlier preview is out of date.</p><div class="cp-result-head"><h3 id="cp-result-title">Proposed context</h3><span id="cp-meter" class="ca-preview-tag"></span></div><p id="cp-coverage" class="ca-small"></p>
 <div class="cp-columns"><section class="cp-paper"><h3>Exact proposed context</h3><p class="ca-small">Quoted source material. Recorded statements do not grant permission.</p><pre id="cp-context"></pre></section><section><h3>Where it comes from</h3><div id="cp-evidence"></div></section></div>
 <details class="cp-details"><summary>Limits of this preview</summary><ul><li>Human authorship stays unknown for these legacy records, including a recorded “user” role.</li><li>Corrections outside this scope are not available. Missing untyped corrections may remain undiscovered.</li><li>Stored file references are metadata. Current file contents, existence and freshness have not been checked.</li><li>This fixture uses keyword fallback. It does not prove semantic-search quality, saved composition or native delivery.</li></ul></details>
 <details class="cp-details"><summary>Source checkpoint and context receipt</summary><pre id="cp-receipt"></pre></details></section></div>`;}

export function createContextPreview(portrait,{fetcher=globalThis.fetch.bind(globalThis)}={}){
 let host=null,config=null,loading=null,busy=false,receipt=null,outdated=false;
 let chosen={recipient:'',query:'Seed Library',tokens:'2000'},message='Loading the reviewed fixture…',error=false;
 const gate=createRequestGate();
 const get=id=>host?.querySelector('#'+id);
 const put=(node,value)=>{if(node)node.textContent=String(value);};
 const element=(tag,text,cls)=>{const node=document.createElement(tag);put(node,text);if(cls)node.className=cls;return node;};
 function status(text,failed=false){message=text;error=failed;put(get('cp-status'),message);if(get('cp-status'))get('cp-status').dataset.error=String(error);}
 function person(){
   const who=config?.recipients.find(p=>p.id===chosen.recipient),node=get('cp-person');if(!node)return;
   node.replaceChildren();
   if(who){
     // Only the fixed character map feeds the shell's trusted portrait renderer.
     // All fixture names, IDs and source text use textContent.
     const art=syntheticArt[who.id];if(art){const stone=document.createElement('span');stone.className='cp-example-art';stone.innerHTML=portrait(art);node.append(stone);}
     const copy=element('span','');copy.append(element('strong',who.name+' · example teammate'),element('small','Synthetic profile · revision '+who.revision));node.append(copy);
   }
   put(get('cp-scope'),who?`Fixture account ${who.account} · ${config.project}`:'No example teammate selected');
 }
 function drawReceipt(){
   const result=get('cp-result');if(!result)return;result.hidden=!receipt;result.dataset.outdated=String(outdated);if(!receipt)return;
   const who=config.recipients.find(p=>p.id===receipt.binding.recipient.id);
   put(get('cp-result-title'),`${who?.name||'Example teammate'}’s sample context`);
   put(get('cp-meter'),`${receipt.budget_used.bytes.toLocaleString()} bytes · ≈${receipt.budget_used.tokens_estimate.toLocaleString()} tokens`);
   put(get('cp-coverage'),`Bounded keyword search across notes and linked corrections · ${receipt.items.length} packed sources · ${receipt.omitted_candidates} candidates omitted. Counts cover this search only.`);
   put(get('cp-context'),receipt.rendered||'No source text fits the selected budget.');get('cp-evidence').replaceChildren();
   for(const item of receipt.items){
     const source=item.source,card=element('article','','cp-evidence-card');
     card.append(element('h4',`${source.id} · ${item.group}`),element('p',source.text||source.gist),
       element('p',`${source.text_status} · ${source.indexing} · ${source.timestamp||'date unknown'}`,'ca-small'),
       element('p',`Recorded speaker: ${source.speaker} · human authorship: ${item.human_provenance}`,'ca-small'),
       element('p',`Source: ${source.source}`,'ca-small'));
     if(item.file_status==='not_verified')card.append(element('p','Stored file reference; current file not opened or verified.','ca-small'));
     if(source.relations.length)card.append(element('p',source.relations.map(r=>`${r.type}: ${r.id} (${r.body_status})`).join(' · '),'ca-small'));
     get('cp-evidence').append(card);
   }
   if(!receipt.items.length)get('cp-evidence').append(element('p','No evidence rows were packed.'));
   put(get('cp-receipt'),JSON.stringify({receipt_id:receipt.receipt_id,created_utc:receipt.created_utc,binding:receipt.binding,provenance:receipt.provenance,coverage:receipt.pack.coverage,rendered_sha256:receipt.rendered_sha256,budget_used:receipt.budget_used,source_ids:receipt.source_ids,corrections_outside_scope:receipt.corrections_outside_scope},null,2));
 }
 function populate(){
   if(!host)return;const select=get('cp-recipient');select.replaceChildren();
   for(const who of config?.recipients||[]){const option=element('option',who.name+' · synthetic example');option.value=who.id;select.append(option);}
   select.value=chosen.recipient;get('cp-query').value=chosen.query;get('cp-budget').value=chosen.tokens;
   get('cp-preview').disabled=!config||busy;person();drawReceipt();status(message,error);
 }
 function invalidate(){
   chosen={recipient:get('cp-recipient').value,query:get('cp-query').value,tokens:get('cp-budget').value};
   gate.invalidate();busy=false;outdated=!!receipt;get('cp-preview').disabled=!config;
   if(get('cp-result'))get('cp-result').dataset.outdated=String(outdated);
   status('Selection changed. Preview again to see the matching context.');person();
 }
 async function submit(event){
   event.preventDefault();const selection={...chosen},request=gate.begin();busy=true;outdated=!!receipt;
   get('cp-preview').disabled=true;if(get('cp-result'))get('cp-result').dataset.outdated=String(outdated);
   status('Reading the pinned synthetic snapshot…');
   try{
     const response=await fetcher('/api/context/preview?'+new URLSearchParams(selection),{cache:'no-store',signal:request.signal});
     if(!response.ok)throw Error('Preview unavailable for this selection. Nothing was sent.');
     const result=await response.json();if(!gate.current(request.revision))return;
     if(!receiptMatchesSelection(result,selection,config))throw Error('Selection or source checkpoint changed. Preview again.');
     receipt=result;outdated=false;drawReceipt();status('Sample preview ready. Nothing was sent or saved.');
   }catch(problem){if(gate.current(request.revision)&&problem.name!=='AbortError')status(problem.message,true);}
   finally{if(gate.current(request.revision)){gate.finish(request.revision);busy=false;if(get('cp-preview'))get('cp-preview').disabled=!config;}}
 }
 async function load(){
   try{
     const response=await fetcher('/api/context/options',{cache:'no-store'});if(!response.ok)throw Error('Fixture checkpoint unavailable.');
     const value=await response.json();
     if(value.schema!=='cairn-context-options/1'||value.fixture!==true||!Array.isArray(value.recipients)||!value.recipients.length)throw Error('Synthetic fixture required.');
     config=value;chosen.recipient=value.recipients[0].id;message='Ready. Preview example context from the reviewed snapshot.';error=false;populate();
   }catch(problem){config=null;status(problem.message,true);}
 }
 return {
   view:contextPreviewView,
   mount(node){host=node;const form=get('cp-controls');if(!form)return;form.addEventListener('input',invalidate);form.addEventListener('change',invalidate);form.addEventListener('submit',submit);populate();if(!loading)loading=load();},
   deactivate(){gate.invalidate();busy=false;host=null;outdated=!!receipt;if(receipt)message='Earlier preview retained. Preview again to confirm the selection.';}
 };
}
