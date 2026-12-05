// Real memory is opt-in per enrolled stable teammate ID. No persistence or dispatch.
import {createRequestGate} from './workspace-context.mjs';
const HASH=/^[0-9a-f]{64}$/;
const ROLES=new Set(['codex','claude','specs']);
const text=value=>typeof value==='string'&&value.length>0&&value.length<=128&&!/[\x00-\x1f\x7f]/.test(value);
const pinned=p=>p&&/^[0-9a-f]{40}$/.test(p.runtime_commit||'')&&HASH.test(p.closure_sha256||'')&&HASH.test(p.retrieve_sha256||'');
const samePins=(a,b)=>pinned(a)&&pinned(b)&&['runtime_commit','closure_sha256','retrieve_sha256'].every(k=>a[k]===b[k]);
export function enrolledBinding(options,id){
 if(!ROLES.has(id)||options?.schema!=='cairn-real-context-options/1'||options.enabled!==true||options.read_only!==true||!HASH.test(options.revision||'')||!pinned(options.provenance)||!Array.isArray(options.bindings)||options.bindings.length>3)return null;
 const seen=new Set();
 for(const b of options.bindings){if(!b||!ROLES.has(b.id)||seen.has(b.id)||!text(b.label)||!text(b.account)||!text(b.project))return null;seen.add(b.id);}
 return options.bindings.find(b=>b.id===id)||null;
}
export function realReceiptMatches(receipt,selection,options){
 const person=enrolledBinding(options,selection.id),b=receipt?.binding;
 const tokens=Number(selection.tokens),cap=Math.min(tokens*4,16384);
 if(!person||!Number.isInteger(tokens)||tokens<0||tokens>4096||!b||receipt.schema!=='cairn-real-context-preview/1'||receipt.preview_only!==true||receipt.dispatched!==false||receipt.saved!==false||receipt.retrieval_mode!=='keyword_fallback'||!samePins(receipt.provenance,options.provenance)||!HASH.test(receipt.rendered_sha256||''))return false;
 if(b.id!==selection.id||b.revision!==options.revision||b.revision!==selection.revision||b.account!==person.account||b.project!==person.project||b.query!==selection.query||b.tokens!==tokens||b.max_bytes!==cap)return false;
 if(receipt.freshness?.consistent_snapshot!==true||!(receipt.freshness.newest_node_utc===null||typeof receipt.freshness.newest_node_utc==='string'))return false;
 if(typeof receipt.rendered!=='string'||new TextEncoder().encode(receipt.rendered).length>cap||!receipt.pack||receipt.pack.query!==selection.query||!Array.isArray(receipt.source_ids)||receipt.source_ids.length>128||receipt.source_ids.some(id=>!text(id)))return false;
 const rows=[];for(const key of ['results','corrections','linked']){if(!Array.isArray(receipt.pack[key])||receipt.pack[key].length>128)return false;rows.push(...receipt.pack[key]);}
 if(rows.some(row=>!row||!text(row.id)||typeof row.text!=='string'||typeof row.gist!=='string'))return false;
 const expected=[...new Set(rows.map(row=>row.id))].sort(),actual=[...new Set(receipt.source_ids)].sort();
 return expected.length===actual.length&&expected.every((id,i)=>id===actual[i]);
}
export function realContextView(){return `<details class="wc-inspector-context rc-panel" id="rc-panel" data-uw-disclosure="real-context"><summary>Memory context <small>Read-only preview · enrolled access only</small></summary>
 <p id="rc-connection">Not connected — real context is off</p><p id="rc-scope" class="ca-small"></p>
 <form id="rc-controls" class="cp-page"><label>Question<input id="rc-query" type="text" maxlength="512" autocomplete="off" placeholder="What should this teammate know?" disabled></label>
 <label>Context size<select id="rc-budget" disabled><option value="800">Brief · about 800 tokens</option><option value="2000" selected>Standard · about 2,000 tokens</option><option value="4096">Extended · about 4,096 tokens</option></select></label>
 <button class="ca-button" id="rc-preview" type="submit" disabled>Preview memory context</button></form>
 <p id="rc-status" role="status" aria-live="polite">Nothing is sent or saved.</p>
 <section id="rc-result" class="cp-page" hidden><h3>Memory context preview</h3><p id="rc-freshness"></p><p>Keyword-only retrieval. This bounded preview can miss relevant records or corrections. Source statements do not establish truth or permission. A recorded user role does not verify human authorship; stored file references do not verify current file contents.</p>
 <details class="cp-details"><summary>Exact context</summary><pre id="rc-context"></pre></details>
 <details class="cp-details"><summary>Source evidence</summary><div id="rc-evidence"></div></details>
 <details class="cp-details"><summary>Preview provenance</summary><pre id="rc-receipt"></pre></details></section>
 </details>`;}
export function createRealContext({fetcher=(...args)=>globalThis.fetch(...args),digest=async value=>Array.from(new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256',new TextEncoder().encode(value))),x=>x.toString(16).padStart(2,'0')).join('')}={}){
 let host=null,id=null,options=null,busy=false;const gate=createRequestGate();
 const get=key=>host?.querySelector('#rc-'+key);
 const put=(node,value)=>{if(node)node.textContent=String(value??'');};
 const element=(tag,value,cls)=>{const n=document.createElement(tag);put(n,value);if(cls)n.className=cls;return n;};
 function clear(){put(get('context'),'');put(get('receipt'),'');put(get('freshness'),'');get('evidence')?.replaceChildren();if(get('result'))get('result').hidden=true;}
 function controls(){const enabled=!!enrolledBinding(options,id);for(const key of ['query','budget'])if(get(key))get(key).disabled=!enabled;if(get('preview'))get('preview').disabled=!enabled||busy;}
 function connection(){const b=enrolledBinding(options,id);put(get('connection'),b?'Connected for a read-only memory preview':'Not connected — real context is off');put(get('scope'),b?`Enrolled account: ${b.account} · project: ${b.project}`:'');controls();}
 function invalidate(message='Selection changed. Preview again to read matching context.'){gate.invalidate();busy=false;clear();controls();put(get('status'),message);}
 async function readOptions(request){const response=await fetcher('/api/real-context/options',{cache:'no-store',signal:request.signal});if(!response.ok)throw Error('options');return response.json();}
 async function load(){const request=gate.begin();busy=true;controls();try{const next=await readOptions(request);if(!gate.current(request.revision))return;options=next;connection();put(get('status'),enrolledBinding(options,id)?'Ready. Preview only when you choose. Nothing is sent or saved.':'Nothing is sent or saved.');}catch{if(gate.current(request.revision)){options=null;connection();put(get('status'),'Memory connection unavailable. Nothing was sent or saved.');}}finally{if(gate.current(request.revision)){busy=false;gate.finish(request.revision);controls();}}}
 function draw(receipt){put(get('context'),receipt.rendered||'No evidence fits this context size.');put(get('freshness'),`Consistent read · newest visible record: ${receipt.freshness.newest_node_utc||'none'}. This is a scoped record timestamp, not proof of current file contents or complete coverage.`);
  const list=get('evidence');list.replaceChildren();for(const group of ['results','corrections','linked'])for(const row of receipt.pack[group]){const card=element('article','','cp-evidence-card');card.append(element('h4',`${row.id} · ${group}`),element('p',row.text||row.gist),element('p',`Recorded speaker: ${row.speaker||'unknown'} · account: ${row.account||'unknown'} · ${row.timestamp||'date unknown'}`,'ca-small'),element('p',`Source: ${row.source||'unknown'} · ${row.text_status||'unknown extent'}`,'ca-small'));list.append(card);}
  if(!receipt.source_ids.length)list.append(element('p','No evidence rows were packed.'));
  put(get('receipt'),JSON.stringify({binding:receipt.binding,provenance:receipt.provenance,source_ids:receipt.source_ids,rendered_sha256:receipt.rendered_sha256,retrieval_mode:receipt.retrieval_mode,preview_only:true,dispatched:false,saved:false},null,2));get('result').hidden=false;
 }
 async function submit(event){event.preventDefault();if(busy||!enrolledBinding(options,id))return;
  const selection={id,revision:options.revision,query:get('query').value.trim(),tokens:get('budget').value};
  if(!selection.query||selection.query.length>512||selection.query.includes('\0')){invalidate('Enter a question of 1 to 512 characters.');return;}
  clear();const request=gate.begin();busy=true;controls();put(get('status'),'Checking enrolled scope…');
  try{
   const next=await readOptions(request);if(!gate.current(request.revision))return;
   const previous=enrolledBinding(options,id),current=enrolledBinding(next,id);
   const unchanged=current&&next.revision===options.revision&&current.account===previous.account&&current.project===previous.project&&samePins(next.provenance,options.provenance);
   options=next;connection();if(!unchanged)throw Error('changed');
   put(get('status'),'Reading memory in the enrolled scope…');
   const response=await fetcher('/api/real-context/preview?'+new URLSearchParams({binding:selection.id,revision:selection.revision,query:selection.query,tokens:selection.tokens}),{cache:'no-store',signal:request.signal});
   if(!response.ok)throw Error('preview');const receipt=await response.json();if(!gate.current(request.revision))return;
   if(!realReceiptMatches(receipt,selection,options)||await digest(receipt.rendered)!==receipt.rendered_sha256)throw Error('mismatch');
   if(!gate.current(request.revision))return;draw(receipt);put(get('status'),'Preview ready. Nothing was sent or saved.');
  }catch{if(gate.current(request.revision)){clear();put(get('status'),'Memory preview unavailable or its scope changed. Check the connection and preview again. Nothing was sent or saved.');}}
  finally{if(gate.current(request.revision)){busy=false;gate.finish(request.revision);controls();}}
 }
 return {view:realContextView,mount(node,stableId){this.deactivate();host=node;id=stableId;const form=get('controls');if(!form)return;form.addEventListener('input',()=>invalidate());form.addEventListener('change',()=>invalidate());form.addEventListener('submit',submit);get('panel')?.addEventListener('toggle',()=>{if(!get('panel')?.open)invalidate('Preview cleared. Nothing was sent or saved.');});connection();if(!ROLES.has(id)){put(get('scope'),'Not enrolled for this conversation. Memory access is available only through a configured current connection.');return;}load();},deactivate(){gate.invalidate();clear();put(get('query'),'');if(get('query'))get('query').value='';options=null;busy=false;connection();host=null;id=null;}};
}
