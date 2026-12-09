"""v0.4.3 contracts exercised from real locally built archives; no installs/sends."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from cairn import workspace_host as host
from test_release_hygiene import archives


def test_dashboard_telemetry_is_instance_only(monkeypatch):
    from cairn.dashboard import _dashboard_app
    monkeypatch.setenv('FASTAPI_OTEL_AUTO_CONFIGURE', 'true')
    before = dict(os.environ)
    def old(*, title): return {'title': title}
    def current(*, title, telemetry=None): return {'title': title, 'telemetry': telemetry}
    assert _dashboard_app(old) == {'title': 'Cairn Dashboard'}
    assert _dashboard_app(current)['telemetry'] == {'auto_configure': False}
    assert dict(os.environ) == before


def test_missing_and_replaced_folders_keep_original_identity(packaged_bundle, tmp_path):
    loader = host.Loader(packaged_bundle)
    setup_module = loader.load('m2d_setup')
    linked = loader.load('m2d_linked')
    good, absent = tmp_path/'good', tmp_path/'absent'
    good.mkdir(); absent.mkdir()
    setup = setup_module.Setup(tmp_path/'config', discover=lambda: [])
    setup.save({'workspace_paths': [str(absent), str(good)], 'consent': {'version': 1, 'accepted': True}})
    saved = setup.read(); original = setup.path.read_bytes()
    missing_id, good_id = [w['id'] for w in saved['workspaces']]
    absent.rename(tmp_path/'original-absent')
    catalog = linked.LocalCatalog(setup.read(), tmp_path, home=tmp_path)
    options = catalog.workspace_options()
    assert [w['workspace_id'] for w in options['workspaces']] == [good_id]
    assert options['unavailable'][0]['workspace_id'] == missing_id
    assert options['unavailable'][0]['name'] == 'absent'
    with pytest.raises((ValueError, OSError)): catalog.workspace(missing_id)
    absent.mkdir()  # Same spelling, different directory: never silently adopt it.
    with pytest.raises(ValueError, match='changed'): catalog.workspace(missing_id)
    assert catalog.workspace(good_id) == good
    assert catalog.workspace_options()['unavailable'][0]['workspace_id'] == missing_id
    assert setup.path.read_bytes() == original
    assert setup.read() == saved


def test_cli_pin_refusal_names_provider(packaged_bundle, tmp_path):
    managed = host.Loader(packaged_bundle).load('m2c_managed')
    binary = tmp_path/'fake.exe'; binary.write_bytes(b'not an executable; never launched')
    for provider in ('codex', 'claude', 'gemini'):
        with pytest.raises(ValueError, match=provider.capitalize()+' CLI files changed'):
            managed.executable({'path':str(binary), 'version':'1.0', 'sha256':'0'*64}, provider)


@pytest.fixture(scope='module')
def packaged_bundle(archives, tmp_path_factory):
    root = tmp_path_factory.mktemp('v043-wheel')
    prefix = 'cairn/assets/workspace/1.5.0/'
    for name, data in archives[0].items():
        if name.startswith(prefix):
            target = root / name[len(prefix):]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
    host.Loader(root)  # Every manifest hash must describe the shipped bytes.
    return root


def test_packaged_builtin_identity_and_legacy_custom_profiles(packaged_bundle):
    profiles = host.Loader(packaged_bundle).load('m2c_admission').builtin_profiles()
    script = r'''
import assert from 'node:assert/strict';
const a=await import(process.argv[1]),profiles=JSON.parse(process.argv[2]);
assert.deepEqual(a.BUILTIN,Object.fromEntries(profiles.map(p=>[p.default_provider,p.id])));
const old='00000000-0000-4000-9000-000000000006',real=a.BUILTIN.codex;
const storage={value:null,getItem(){return JSON.stringify(this.value)},setItem(k,v){this.value=JSON.parse(v)}};
const seed=()=>({version:1,library:{[old]:{name:'Browser custom',provider:'codex',art:'steady'}},rooms:{room:{slots:[{id:'slot',teammate:old}],context:{}}}});
storage.value=seed();a.loadTeam(storage);
// The old server record arrives AFTER the canonical edit; neither is aliased.
a.adoptProfiles([...profiles.map(p=>p.id===real?{...p,name:'New canonical edit'}:p),{...profiles[0],id:old,name:'Saved legacy custom'}]);
assert.equal(a.teammate(real).name,'New canonical edit');
assert.equal(a.teammate(old).name,'Saved legacy custom');
assert.equal(a.roomTeam('room').slots[0].teammate,old);
assert.equal(a.teamLibrary().length,4);
storage.value=seed();a.loadTeam(storage);a.adoptProfiles(profiles);
assert.equal(a.teamLibrary().length,3);
assert.equal(a.roomTeam('room').slots[0].teammate,real);
assert.equal(a.wireProfile(a.teammate(old)).id,real);
// Reconciliation is in-memory; it does not silently rewrite saved browser data.
assert(storage.value.library[old]);
const saved=a.saveTeammate(old,{...a.teammate(old),name:'Explicit next save'},storage);
assert(saved.persisted);assert.equal(saved.teammate.id,real);
assert(!storage.value.library[old]);
'''
    result = subprocess.run(['node', '--input-type=module', '-e', script,
                             (packaged_bundle/'preview/appearance.mjs').as_uri(), json.dumps(profiles)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


PRESETS_BROWSER = r'''
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[1]);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[2],headless:true});
 try{
  const page=await browser.newPage(),errors=[],sends=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',route=>{
   const u=new URL(route.request().url());
   if(u.protocol==='http:'&&u.hostname==='127.0.0.1'&&u.origin===process.argv[3]){
    if(route.request().method()==='POST'&&['/api/messages/send','/api/messages/relay'].includes(u.pathname)){
     sends.push(u.pathname);return route.abort();
    }
    return route.continue();
   }
   return route.abort();
  });
  const library=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/teammates'&&r.ok());
  await page.goto(process.argv[3]);await library;
  await page.waitForFunction(()=>document.querySelector('[data-m2-new]')&&!document.querySelector('[data-m2-new]').disabled);
  let lastRoom;
  for(const [preset,count] of [['solo',1],['relay',2],['cairn',3],['custom',1]]){
   await page.locator('[data-m2-new]').click();
   await page.locator('[data-m2-preset="'+preset+'"]').click();
   assert.equal(await page.locator('[data-m2-pick]').count(),3);
   assert((await page.locator('.m2-sheet-body').innerText()).includes('offline-project'));
   if(preset==='solo'){
    await page.locator('[data-m2-pick]').nth(1).click();
    assert.equal(await page.locator('[data-m2-pick][aria-pressed=true]').count(),2);
    await page.locator('[data-m2-pick]').nth(1).click();
   }
   if(preset==='custom'){
    while(await page.locator('[data-m2-pick][aria-pressed=true]').count())await page.locator('[data-m2-pick][aria-pressed=true]').first().click();
    await page.locator('[data-m2-pick]').last().click();
   }
   await page.locator('#m2-new-name').fill('Packaged '+preset);
   const created=page.waitForResponse(r=>r.url().endsWith('/api/messages/conversation')&&r.request().method()==='POST');
   await page.locator('[data-m2-create]').click();
   const response=await created;assert(response.ok());const {id}=await response.json();
   lastRoom=id;
   let slots;
   for(let attempt=0;attempt<40;attempt++){
    slots=await page.evaluate(id=>fetch('/api/rooms/slots?room_id='+id).then(r=>r.json()),id);
    if(slots.slots?.length===count)break;
    await new Promise(r=>setTimeout(r,100));
   }
   assert.equal(slots.slots.length,count,JSON.stringify({preset,id,slots,storage:await page.evaluate(()=>localStorage.getItem('cairn-ade-team-v1')),body:await page.locator('body').innerText()}));
   assert(slots.slots.every(s=>!s.teammate_id.startsWith('00000000-')));
   assert(!(await page.locator('body').innerText()).includes('Teammate is missing'));
   if(preset==='cairn'){
    // Synthetic completed history only: every send is fulfilled in the browser,
    // and no request reaches the runtime or any native/model transport.
    const ids=slots.slots.map(s=>s.slot_id),mid='11111111-1111-4111-8111-111111111111',passed=[];
    let history=[{id:mid,created:new Date().toISOString(),text:'Synthetic owner message',slots:[{slot_id:ids[0],state:'REPLIED',text:'Synthetic completed reply'}]}],captureOwn=false;
    await page.route('**/api/rooms/slots?**',async route=>{
     const r=await route.fetch(),v=await r.json();
     return route.fulfill({json:{...v,slots:v.slots.map(s=>({...s,status:'READY'}))}});
    });
    await page.route('**/api/messages/history?**',route=>route.fulfill({json:{schema:'ade-slot-history/1',room_id:id,next_cursor:null,
     messages:history}}));
    await page.route('**/api/messages/send',route=>{
     const body=route.request().postDataJSON();passed.push(body);
     if(captureOwn)history.push({id:body.id,created:new Date().toISOString(),text:body.text,slots:body.slot_ids.map(slot_id=>({slot_id,state:'SAVED',text:null}))});
     return route.fulfill({json:{id:body.id,state:'SAVED'}});
    });
    await page.locator('[data-m2-refresh]').click();
    const choice=page.locator('[data-m2-pass-choice]'),pass=page.locator('[data-m2-pass]');
    await choice.waitFor();assert(await pass.isDisabled());
    await choice.selectOption(ids[1]);await pass.click();
    await page.waitForFunction(()=>!document.querySelector('[data-m2-pass][aria-busy=true]'));
    assert.deepEqual(passed[0].slot_ids,[ids[1]]);assert.equal(passed[0].room_sharing,false);
    assert.equal(passed[0].memory_preview_id,null);assert.deepEqual(passed[0].attachments,[]);
    assert(passed[0].text.includes('Synthetic completed reply'));
    await choice.selectOption('all');await pass.click();
    await page.waitForFunction(()=>!document.querySelector('[data-m2-pass][aria-busy=true]'));
    assert.deepEqual(passed[1].slot_ids,ids.slice(1).sort());assert(!passed[1].slot_ids.includes(ids[0]));
    assert.notEqual(passed[0].id,passed[1].id);
    // Real-page regression: an incoming reply must not move a reader, but
    // the owner's confirmed send must reveal their own new message.
    history=Array.from({length:12},(_,i)=>({id:require('node:crypto').randomUUID(),created:new Date().toISOString(),
     text:'Earlier owner message '+i,slots:[{slot_id:ids[0],state:'REPLIED',text:('Earlier reply '+i+'\n').repeat(12)}]}));
    await page.locator('[data-m2-refresh]').click();
    await page.getByText('Earlier owner message 11',{exact:true}).waitFor({state:'attached'});
    const collaborate=page.locator('[data-m2-collab]');
    if(await collaborate.getAttribute('aria-pressed')==='true')await collaborate.click();
    const target=page.locator('.m2-to input').first();if(!await target.isChecked())await target.check({force:true});
    await page.locator('#am-text').fill('Owner scroll-up then send regression');
    await page.evaluate(()=>{document.querySelector('.m2-history').scrollTop=100;});await page.waitForTimeout(150);
    const top=await page.locator('.m2-history').evaluate(h=>h.scrollTop);
    history.at(-1).slots[0].text+='\nIncoming while reading up';
    await page.locator('[data-m2-refresh]').click();
    await page.getByText('Incoming while reading up',{exact:false}).waitFor({state:'attached'});
    await page.waitForTimeout(150);
    assert.equal(await page.locator('.m2-history').evaluate(h=>h.scrollTop),top,'incoming reply moved reader');
    captureOwn=true;await page.locator('.m2-send-button').click();
    await page.getByText('Owner scroll-up then send regression',{exact:true}).waitFor({state:'attached'});
    await page.waitForTimeout(200);
    const position=await page.locator('.m2-history').evaluate(h=>{const last=h.querySelector('.m2-message:last-child .m2-you'),r=last.getBoundingClientRect(),v=h.getBoundingClientRect();return {gap:h.scrollHeight-h.clientHeight-h.scrollTop,visible:r.top>=v.top&&r.bottom<=v.bottom};});
    assert(position.gap<2&&position.visible,JSON.stringify(position));
    console.log(JSON.stringify({incoming_preserves_reading:true,owner_send_visible:position.visible,gap:position.gap}));
    await page.unroute('**/api/messages/send');await page.unroute('**/api/messages/history?**');await page.unroute('**/api/rooms/slots?**');
   }
  }
  const fs=require('node:fs'),project=process.argv[4];
  const before=await page.evaluate(id=>fetch('/api/rooms/slots?room_id='+id).then(r=>r.json()),lastRoom);
  fs.renameSync(project,project+'-offline');
  try{
   const after=await page.evaluate(async id=>{const r=await fetch('/api/rooms/slots?room_id='+id);return {ok:r.ok,body:await r.json()};},lastRoom);
   assert(after.ok,JSON.stringify(after.body));assert.equal(after.body.slots.length,1);
   assert.equal(after.body.slots[0].unavailable_reason,'workspace_unavailable');
   assert.equal(after.body.slots[0].workspace_id,before.slots[0].workspace_id);
   assert.deepEqual(after.body.slots[0].snapshot,before.slots[0].snapshot);
   await page.locator('[data-m2-refresh]').click();
   await page.getByText('Unavailable · project folder',{exact:false}).first().waitFor();
  }finally{fs.renameSync(project+'-offline',project);}
  const scroll=await page.evaluate(async()=>{
   const {followHistory,deliveryLabel,selectedPassTargets}=await import('/messaging-m2b.mjs');
   if(selectedPassTargets(['a','b']).length||selectedPassTargets(['a','b'],'gone').length)throw Error('unsafe pass default');
   const now=Date.now(),fresh={state:'DISPATCH_INTENT',created:new Date(now).toISOString()};
   if(!deliveryLabel(fresh,'Claude',now).startsWith('Sending'))throw Error('fresh status');
   for(const d of [{...fresh,created:null},{...fresh,created:new Date(now-31000).toISOString()},{...fresh,state:'DELIVERY_UNKNOWN'}])
    if(!deliveryLabel(d,'Claude',now).startsWith('Paused'))throw Error('uncertain status');
   const h=document.createElement('div');h.style.cssText='height:180px;width:200px;overflow:auto;position:fixed;top:0;left:0';
   const c=document.createElement('div');c.style.height='900px';h.append(c);document.body.append(h);
   const f=followHistory(h),settle=()=>new Promise(r=>setTimeout(r,100));f.refresh();await settle();
   c.style.height='1100px';await settle();const followed=Math.abs(h.scrollHeight-h.clientHeight-h.scrollTop)<2;
   h.scrollTop=200;await settle();c.style.height='1500px';await settle();const stayed=h.scrollTop===200;
   h.style.height='140px';await settle();const resizeStayed=h.scrollTop===200;
   f.refresh(true);await settle();h.style.height='100px';await settle();const resized=Math.abs(h.scrollHeight-h.clientHeight-h.scrollTop)<2;
   f.disconnect();h.remove();return {followed,stayed,resizeStayed,resized};
  });
  assert(Object.values(scroll).every(Boolean),JSON.stringify(scroll));
  // CSS viewport equivalent to a 900x420 window at 125% browser zoom.
  await page.setViewportSize({width:720,height:336});
  await page.waitForTimeout(100);
  const box=await page.locator('.m2-composer').boundingBox();assert(box.y+box.height<=337,JSON.stringify(box));
  await page.locator('.am-status').scrollIntoViewIfNeeded();
  assert.deepEqual(sends,[]);assert.deepEqual(errors,[]);
  console.log(JSON.stringify({packaged_presets:4,server_slots:7,model_sends:0,page_errors:errors}));
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
'''


def test_packaged_new_chats_save_every_preset_and_manual_pick(packaged_bundle, tmp_path, monkeypatch):
    from browser_tools import browser_tools
    node, module, browser = browser_tools()
    monkeypatch.setenv('HOME', str(tmp_path)); monkeypatch.setenv('USERPROFILE', str(tmp_path))
    project=tmp_path/'project'; project.mkdir()
    missing=tmp_path/'offline-project'; missing.mkdir()
    control, backend, _ = host.construct('http://127.0.0.1:17431', bundle=packaged_bundle, home=tmp_path, mode='everyday')
    backend.port=0; backend.everyday_setup.discover=lambda: []
    controller=control.Controller(backend, backend.origin)
    try:
        backend.everyday_setup.save({'workspace_paths':[str(missing),str(project)],'consent':{'version':1,'accepted':True}})
        missing.rename(tmp_path/'offline-original')
        offer=controller.preview()
        result=controller.confirm({k:offer[k] for k in ('generation','nonce')})
        assert result['state']=='RUNNING'
        url=backend.status()['workspace_url']
        result=subprocess.run([node,'-e',PRESETS_BROWSER,module,browser,url,str(project)],capture_output=True,text=True,timeout=100)
        assert result.returncode==0, result.stdout+result.stderr
        print(result.stdout)
        assert controller.stop()['state']=='STOPPED'
    finally: backend.close_owner()
