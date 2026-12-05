// Durable configuration client. No browser storage, provider binding or dispatch.
const clone = value => JSON.parse(JSON.stringify(value));
const esc = v => String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const wire = p => ({id:p.teammate_id,name:p.name,rock:p.rock,color:p.hex,personality:p.personality,instructions:p.instructions,default_roles:p.default_roles});
const local = p => ({teammate_id:p.id,name:p.name,rock:p.rock,hex:p.color,personality:p.personality,instructions:p.instructions,default_roles:p.default_roles});
export function catalog(entry){return Object.keys(entry.profiles).map(id=>({id}));}
export function selectSnapshot(entry,id){entry.snapshots[id]=clone(entry.savedProfiles?.[id]||entry.profiles[id]);}
export function profileControls(entry,id){
 const row=entry.persistence?.rows[id]; if(!row)return '';
 return `<p role="status" data-save-status="${id}">${esc(row.message)}</p><div class="uw-entry-actions"><button data-action="teammate-save" data-target="${id}" ${!entry.persistence.enabled||row.status==='saving'?'disabled':''}>${row.pending?'Verify save / retry':'Save teammate'}</button><button data-action="teammate-cancel" data-target="${id}" ${row.pending?'disabled':''}>Cancel edits</button></div>`;
}
export function storeControls(entry){
 const s=entry.persistence;if(!s)return '';
 const items=s.importPreview?.items||[];
 const recovery=s.recovery;
 const identityMessages={foreign_backup:'This backup belongs to a different saved collection, so recovery is blocked. Your current data is untouched.',identity_unknown:"Cairn can't confirm which collection this location belongs to, so one-click recovery is blocked. Your files are preserved; ask for a reviewed recovery.",identity_conflict:'Saved identity records disagree. Nothing was changed; this needs review.'};
 const recoveryAllowed=recovery&&(s.schemaVersion!==2||recovery.allowed===true);
 const identityMessage=s.schemaVersion===2&&recovery?(recoveryAllowed?'This backup is from this collection.':identityMessages[recovery.reason]||identityMessages.identity_unknown):'';
 return `<section class="uw-disclosure"><h3>Saved on this computer</h3><p role="status">${esc(s.message)}</p><div class="uw-entry-actions"><button data-action="teammate-refresh">Refresh saved teammates</button><button data-action="teammate-new">New teammate</button><button data-action="teammate-export" ${!s.enabled?'disabled':''}>${s.schemaVersion===2?'Export saved collection':'Export saved profiles'}</button><button data-action="teammate-backup" ${!s.enabled?'disabled':''}>Back up history</button></div>
 <details data-uw-disclosure="teammate-transfer"><summary>${s.schemaVersion===2?'Recover a history backup':'Import profiles or recover a backup'}</summary>${s.schemaVersion===2?'<p>Whole-collection import is in Ways to work. It preserves explicit teammate and setup mappings. Version 1 sources must be explicitly upgraded before exporting version 2.</p>':`<p>These profile-only transfers use the version 1 format and omit setups. Whole-collection transfer is in Ways to work. Import is limited to 64 KiB. Save a teammate first to initialize a new store. A history backup includes this separate teammate store; the conversation backup alone does not.</p><label>Import JSON<textarea id="teammate-import" rows="4" ${s.importPending?'disabled':''}>${esc(s.importText)}</textarea></label><button data-action="teammate-import-preview" ${!s.enabled||s.importPending?'disabled':''}>Preview import</button>
 ${items.length?`<ul>${items.map(x=>{const choice=s.importPending?.choices[x.id]||'skip';return `<li>${esc(x.name)} · ${esc(x.status)} <select ${s.importPending?'disabled':''} data-import-choice="${x.id}" aria-label="Import action for ${esc(x.name)}"><option value="skip" ${choice==='skip'?'selected':''}>Skip</option><option value="replace" ${choice==='replace'?'selected':''}>${x.status==='new'?'Add':'Replace saved profile'}</option><option value="new" ${!['skip','replace'].includes(choice)?'selected':''}>Import with new ID</option></select></li>`;}).join('')}</ul><button data-action="teammate-import-apply">${s.importPending?'Verify pending import / retry':'Apply selected import choices'}</button>`:''}
 `}
 <button data-action="teammate-backups">List history backups</button><ul>${s.backups.map(x=>`<li><button data-action="teammate-recovery-preview" data-backup="${x.id}">Preview backup ${esc(x.id)}</button></li>`).join('')}</ul>
 ${recovery?`<p role="status">${esc(identityMessage)}</p><p>Restore ${recovery.state.teammates.length} saved profiles at revision ${recovery.state.revision}. Current database bytes will be preserved separately. Existing drafts will require review.</p><button data-action="teammate-recover" ${recoveryAllowed?'':'disabled'}>${recovery.pending?'Resume the interrupted recovery of this backup':'Confirm recovery of this backup'}</button>`:''}</details></section>`;
}

export function attachTeammates(entry,render,root,transport=fetch){
 const s=entry.persistence={enabled:false,message:'Checking local saving…',rows:{},backups:[],importText:'',importPreview:null,recovery:null};
 entry.savedProfiles={}; entry.snapshots ||= {};
 let token=null, state={store_id:null,generation:null,revision:0}, busy=false;
 const ensure=id=>s.rows[id] ||= {rev:0,base:clone(entry.profiles[id]),identity:{store_id:state.store_id,generation:state.generation},dirty:false,status:'draft',message:'Starter example · not saved',pending:null};
 Object.keys(entry.profiles).forEach(ensure);
 async function api(path='',body){
  const response=await transport(path.startsWith('/api/')?path:'/api/teammates'+path,{method:body===undefined?'GET':'POST',cache:'no-store',headers:body===undefined?{}:{'Content-Type':'application/json','X-Cairn-CSRF':token},...(body===undefined?{}:{body:JSON.stringify(body)})});
  const result=await response.json();
  if(!response.ok)throw Object.assign(new Error(result.error||'Request failed'),{status:response.status,result});
  return result;
 }
 function install(next){
  state=next;s.schemaVersion=next.schema_version;s.migrationRequired=!!next.migration_required;
  for(const p of next.teammates){
   const id=p.id,row=s.rows[id],fresh=local(p);
   entry.savedProfiles[id]=clone(fresh);
   entry.runs[id] ||= {engine:'',model:'',role:''}; entry.scopes[id] ||= 'thread';
   if(row&&(row.dirty||row.pending)){
    if(row.rev!==p.rev||row.identity.generation!==next.generation){row.status=row.pending?'unknown':'conflict';row.message=row.pending?'Save outcome unknown. Verify the pending operation.':'Saved profile changed elsewhere. Draft retained; cancel edits to load the saved version.';}
   } else {
    entry.profiles[id]=fresh;
    s.rows[id]={rev:p.rev,base:clone(fresh),identity:{store_id:next.store_id,generation:next.generation},dirty:false,status:'saved',message:'Saved locally',pending:null};
   }
  }
  // Recovery can remove newer records. Keep their draft visible but never
  // silently treat an old generation as a new create.
  const present=new Set(next.teammates.map(p=>p.id));
  for(const [id,row] of Object.entries(s.rows))if(row.rev&&!present.has(id)){
   delete entry.savedProfiles[id];row.status='conflict';row.message='This profile is absent after recovery. Keep the draft for review.';
  }
  for(const row of Object.values(s.rows))if(!row.rev&&!row.pending){
   if(row.dirty&&row.identity.generation&&row.identity.generation!==next.generation){row.status='conflict';row.message='Store recovered while you were editing. Cancel edits to start again against the recovered store.';}
   else if(!row.dirty)row.identity={store_id:next.store_id,generation:next.generation};
  }
  s.message=next.status==='uninitialized'?'No saved teammates yet. First Save creates the local store.':'Saved teammates are available to other browsers using this workspace. Starter examples remain unsaved.';
 }
 async function refresh(){
  const session=await api('/session');s.enabled=session.enabled;token=session.token;
  if(!s.enabled){s.message='This preview has no configuration writer. Edits last only for this session.';return;}
  install(await api());
 }
 function touch(id){
  const row=ensure(id);row.dirty=true;
  if(!row.pending){row.status='draft';row.message='Unsaved edits';}
  const status=root?.querySelector(`[data-save-status="${id}"]`);if(status)status.textContent=row.message;
 }
 async function save(id){
  const row=ensure(id);if(row.status==='saving')return;
  if(s.migrationRequired){row.message='This configuration needs an explicit upgrade in Ways to work before saving.';render();return;}
  if(!row.pending)row.pending=clone({operation_id:crypto.randomUUID(),...row.identity,expected_rev:row.rev,...(state.schema_version===2?{expected_revision:state.revision}:{}),profile:wire(entry.profiles[id])});
  row.status='saving';row.message='Saving…';render();
  try{
   // Refresh only the process token on a retry; pending request stays identical.
   token=(await api('/session')).token;
   const receipt=await api('',row.pending);
   if(receipt.operation_id!==row.pending.operation_id||receipt.id!==id||!Number.isInteger(receipt.rev)||receipt.rev<1||!receipt.saved_at||!receipt.store_id||!receipt.generation)throw new Error('Unverified save receipt');
   const submitted=local(row.pending.profile),changed=JSON.stringify(wire(entry.profiles[id]))!==JSON.stringify(row.pending.profile);
   row.rev=receipt.rev;row.identity={store_id:receipt.store_id,generation:receipt.generation};row.base=submitted;row.pending=null;row.dirty=changed;row.status=changed?'draft':'saved';row.message=changed?'Submitted version saved; newer edits remain unsaved.':'Saved locally';
   entry.savedProfiles[id]=clone(row.base);
   try{install(await api());}catch{s.message='Save receipt verified. Refresh the list when the store is available.';}
  }catch(error){
   if(error.status===409){row.pending=null;if(error.result?.current)install(error.result.current);row.status='conflict';row.message=error.message;}
   else if(error.status&&error.status<500&&error.status!==403){row.status='draft';row.message=error.message;row.pending=null;}
   else{row.status='unknown';row.message='Save outcome unknown. Your draft is retained. Verify save / retry before making another change.';}
  }finally{render();}
 }
 function cancel(id){const row=ensure(id);if(row.pending)return;const fresh=state.teammates?.find(x=>x.id===id);if(!fresh&&row.rev){row.status='conflict';row.message='This saved ID is absent after recovery. Draft retained; create a new teammate to save a new profile.';return;}if(fresh){entry.profiles[id]=local(fresh);row.rev=fresh.rev;row.base=clone(entry.profiles[id]);}else entry.profiles[id]=clone(row.base);row.identity={store_id:state.store_id,generation:state.generation};row.dirty=false;row.status=row.rev?'saved':'draft';row.message=row.rev?'Saved version loaded':'Starter edits discarded';}
 async function action(name,id,element){
  if(name==='teammate-save'){await save(id);return;}
  if(busy)return;
  if(name==='teammate-cancel'){cancel(id);render();return;}
  if(name==='teammate-new'){const id=crypto.randomUUID();entry.profiles[id]={teammate_id:id,name:'New teammate',rock:'steady',hex:null,default_roles:[],personality:'',instructions:''};entry.runs[id]={engine:'',model:'',role:''};entry.scopes[id]='thread';ensure(id);render();root?.querySelector(`[data-target="${id}"][data-profile-field="name"]`)?.focus();return;}
  busy=true;
  try{
   if(name==='teammate-refresh')await refresh();
   else if(name==='teammate-export'){
    const data=await api(s.schemaVersion===2?'/api/config/export':'/export');const blob=new Blob([JSON.stringify(data,null,s.schemaVersion===2?undefined:2)],{type:'application/json'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=s.schemaVersion===2?'cairn-config.json':'cairn-teammates.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);s.message=s.schemaVersion===2?'Exported saved collection.':'Exported saved profiles.';
   }else if(name==='teammate-backup'){const r=await api('/backup',{});s.message='History backup created: '+r.backup_id;}
   else if(name==='teammate-import-preview'){if(s.importPending)throw new Error('Verify the pending import before previewing another document.');const document=JSON.parse(s.importText);s.importPreview={...await api('/import-preview',{document}),document};}
   else if(name==='teammate-import-apply'){
    const p=s.importPreview;if(!p)return;
    const choices=Object.fromEntries(p.items.map(x=>{const value=root.querySelector(`[data-import-choice="${x.id}"]`).value;return [x.id,value==='new'?crypto.randomUUID():value];}));
    s.importPending ||= {operation_id:crypto.randomUUID(),store_id:p.state.store_id,generation:p.state.generation,expected_revision:p.state.revision,document:p.document,choices};
    token=(await api('/session')).token;const receipt=await api('/import-apply',s.importPending);if(receipt.operation_id!==s.importPending.operation_id)throw new Error('Unverified import receipt');s.importPending=null;s.importPreview=null;
    try{await refresh();s.message='Import committed.';}catch{s.message='Import receipt verified. Saved-list refresh is unavailable; use Refresh saved teammates later.';}
   }else if(name==='teammate-backups'){s.backups=(await api('/backups')).backups;}
   else if(name==='teammate-recovery-preview'){s.recovery=null;s.recovery=await api('/recovery-preview',{backup_id:element.dataset.backup});}
   else if(name==='teammate-recover'){if(!s.recovery||(s.schemaVersion===2&&s.recovery.allowed!==true))throw new Error('Recovery is blocked until collection identity is confirmed.');const {backup_id,backup_digest,primary_digest}=s.recovery;await api('/recover',{backup_id,backup_digest,primary_digest,confirm:true});s.recovery=null;await refresh();s.message='Recovery verified. Prior database bytes were preserved.';}
  }catch(error){if(name==='teammate-recover'||name==='teammate-recovery-preview')s.recovery=null;s.message=error.message;if(name==='teammate-import-apply'){if(error.status&&error.status<500){s.importPending=null;}else{s.message='Import outcome unknown. Apply again to verify the same operation; do not create a new import yet.';}}}
  finally{busy=false;render();}
 }
 const start=async()=>{try{await refresh();}catch(error){if(name==='teammate-recover'||name==='teammate-recovery-preview')s.recovery=null;s.message=error.message;}render();};
 return {start,action,touch,refresh};
}
