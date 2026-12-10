"""Candidate defaults and badges from real offline-built archives; no installs."""
import base64
import hashlib
import json
import subprocess
from types import SimpleNamespace

import cairn
from cairn import workspace_host as host
from test_release_hygiene import archives
from test_workspace_v043 import packaged_bundle


def test_original_stone_bytes(packaged_bundle):
    script="const {assets}=await import(process.argv[1]);console.log(JSON.stringify(assets));"
    result=subprocess.run(['node','--input-type=module','-e',script,(packaged_bundle/'preview/stones.mjs').as_uri()],
                          capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stderr
    assets=json.loads(result.stdout)
    expected={'steady':'5a0dccbcade6fe4d77a5e516f5984c5ab5f48965f2050c8fe163add760b6855d',
        'scout':'ea63630ec0409158f7d43acf885378d1abe72988c2941a727eea49e279c8e586',
        'spark':'c3335577d385dd3b566ac2683c88f49f7edcb4eb11ade41d6033c68a53296b24',
        'kin':'345259667a827fc2e482dc625d744115cdcd53114341ed47d9e04a4d626004e4',
        'anchor':'8e6554be887d28490d32b3d1130f323d8adf991fcfc3a2f69ff466cb1551c156',
        'puzzler':'8bdc18b76763d9b12886dcf84059ed61bc2eb30f4e962a65e8b6762d46fef141'}
    for name,digest in expected.items():
        assert hashlib.sha256(base64.b64decode(assets[name].split(',',1)[1])).hexdigest()==digest


def test_defaults_saved_appearance_and_version_rendering(packaged_bundle):
    profiles=host.Loader(packaged_bundle).load('m2c_admission').builtin_profiles()
    assert {p['default_provider']:p['rock'] for p in profiles}=={'codex':'steady','claude':'scout','gemini':'spark'}
    assert all(p['color'] is None for p in profiles)
    script=r'''
import assert from 'node:assert/strict';
const root=process.argv[1],profiles=JSON.parse(process.argv[2]);
const a=await import(root+'appearance.mjs'),s=await import(root+'stones.mjs');
const {presentation}=await import(root+'messaging-identity.mjs');
const {MEMBERS}=await import(root+'release-ui.mjs');
const {versionBadge}=await import(root+'messaging-m2b.mjs');
const store={v:{},getItem(k){return this.v[k]??null},setItem(k,v){this.v[k]=v}};
a.loadAppearance(store);a.loadTeam(store);
assert.deepEqual(a.teamLibrary().map(m=>m.art),['steady','scout','spark']);
assert(a.teamLibrary().every(m=>m.color===null));assert.equal(MEMBERS.owner.art,'kin');
assert.equal(presentation({id:'gemini',available:true,label:'Gemini'}).art,'spark');
for(const art of s.ROCK_NAMES)assert(s.portrait({art,color:null}).includes('data-color-mode="original"'));
const gem=a.BUILTIN.gemini;
a.saveSeatAppearance('gemini',{art:'kin',color:'#123456'},store);
a.loadAppearance(store);assert.equal(a.seatAppearance('gemini').color,'#123456');
a.saveTeammate(gem,{...a.teammate(gem),art:'anchor',color:'#234567'},store);
a.saveRoomTeam('room',{slots:[{id:'slot',teammate:gem,overrides:{art:'puzzler',color:'#345678'}}]},store);
a.loadTeam(store);assert.equal(a.teammate(gem).art,'anchor');assert.equal(a.teammate(gem).color,'#234567');
const original=JSON.stringify(store.v);
a.adoptProfiles(profiles.map(p=>p.id===gem?{...p,rock:'anchor',color:'#234567'}:p));
assert.equal(a.teammate(gem).art,'anchor');
const v=a.slotView(a.roomTeam('room').slots[0]);assert.equal(v.art,'puzzler');assert.equal(v.color,'#345678');
assert.equal(JSON.stringify(store.v),original,'adoption must not rewrite saved browser storage');
a.saveTeammate(gem,{...a.teammate(gem),color:null},store);assert.equal(a.teammate(gem).color,null);
// Old saved built-in kin is a saved choice, not a candidate for auto-migration.
a.saveTeammate(gem,{...a.teammate(gem),art:'kin'},store);a.loadTeam(store);assert.equal(a.teammate(gem).art,'kin');
for(const bad of [{getItem(){return '{invalid'}},{getItem(){throw Error('blocked')}},{getItem(){return null}}]){
 a.loadAppearance(bad);a.loadTeam(bad);assert.equal(a.teammate(gem).art,'spark');assert.equal(a.teammate(gem).color,null);
}
assert.equal(versionBadge(null),'');assert.equal(versionBadge(''),'');
assert(versionBadge('0.4.4').includes('v0.4.4'));assert(versionBadge('0.0.0+source').includes('>dev<'));
assert(!versionBadge('<img src=x onerror="bad">').includes('<img'));assert(versionBadge('<x>').includes('&lt;x&gt;'));
'''
    result=subprocess.run(['node','--input-type=module','-e',script,(packaged_bundle/'preview').as_uri()+'/',json.dumps(profiles)],capture_output=True,text=True,timeout=25)
    assert result.returncode==0,result.stdout+result.stderr


def test_runtime_snapshot_reports_running_package(packaged_bundle,monkeypatch):
    entry=host.Loader(packaged_bundle).load('m2d_entry')
    monkeypatch.setattr(cairn,'__version__','0.4.4')
    fake=SimpleNamespace(token='synthetic',hybrid=SimpleNamespace(image_store=SimpleNamespace(usage=lambda:{})),
        health=lambda:{'state':'RUNNING'},request={'setup_sha256':'synthetic','origin':'http://127.0.0.1:7331'},
        collaboration_id='synthetic-room')
    result=entry.Workspace.snapshot(fake)
    assert result['everyday']['cairn_version']=='0.4.4'
    assert result['everyday']['schema']=='ade-everyday-ui/3'


def test_wheel_metadata_exposes_candidate_version(archives,tmp_path):
    import sys
    for name,data in archives[0].items():
        destination=tmp_path/name;destination.parent.mkdir(parents=True,exist_ok=True);destination.write_bytes(data)
    result=subprocess.run([sys.executable,'-I','-S','-B','-c',
        'import sys;sys.path.insert(0,sys.argv[1]);import cairn;print(cairn.__version__)',str(tmp_path)],
        capture_output=True,text=True,timeout=20)
    assert result.returncode==0,result.stderr
    assert result.stdout.strip()=='0.4.4'


BADGE_BROWSER=r'''
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[1]);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[2],headless:true});
 try{
  const page=await browser.newPage(),errors=[],sends=[];let replacement;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
   const u=new URL(route.request().url());
   if(u.origin!==process.argv[3])return route.abort();
   if(route.request().method()==='POST'&&['/api/messages/send','/api/messages/relay'].includes(u.pathname)){
    sends.push(u.pathname);return route.abort();
   }
   if(u.pathname==='/api/messages'&&replacement!==undefined){
    const response=await route.fetch(),body=await response.json();body.everyday.cairn_version=replacement;
    return route.fulfill({response,json:body});
   }
   return route.continue();
  });
  await page.goto(process.argv[3]);await page.locator('.m2-version').waitFor();
  const running=await page.evaluate(()=>fetch('/api/messages').then(r=>r.json()));
  const label=running.everyday.cairn_version==='0.0.0+source'?'dev':'v'+running.everyday.cairn_version;
  assert.equal(await page.locator('.m2-version').innerText(),label);
  await page.locator('[data-m2-view="team"]').click();
  assert.equal(await page.locator('.m2-version').innerText(),label);
  await page.locator('[data-m2-view="ways"]').click();
  assert.equal(await page.locator('.m2-version').innerText(),label);
  for(const scheme of ['dark','light']){
   await page.emulateMedia({colorScheme:scheme});
   for(const size of [{width:1200,height:800},{width:720,height:420},{width:390,height:720}]){
    await page.setViewportSize(size);
    if(size.width<900){const nav=page.locator('[data-m2-nav]').first();if(await nav.isVisible())await nav.click();}
    await page.locator('.m2-version').scrollIntoViewIfNeeded();
    const box=await page.locator('.m2-version').boundingBox();
    assert(box&&box.width>0&&box.y>=0&&box.y+box.height<=size.height+1,JSON.stringify({scheme,size,box}));
    if(size.width<900&&await page.locator('.m2-scrim').isVisible())await page.locator('.m2-scrim').click({position:{x:size.width-5,y:10}});
   }
  }
  await page.setViewportSize({width:1200,height:800});
  replacement='0.0.0+source';await page.reload();await page.locator('.m2-version').waitFor();
  assert.equal(await page.locator('.m2-version').innerText(),'dev');
  replacement=null;await page.reload();await page.locator('.m2-shell').waitFor();
  assert.equal(await page.locator('.m2-version').count(),0);
  replacement='0.4.4';await page.reload();await page.locator('.m2-version').waitFor();
  assert.equal(await page.locator('.m2-version').innerText(),'v0.4.4');
  await page.locator('[data-m2-view="team"]').click();
  await page.screenshot({path:process.argv[4]});
  assert.deepEqual(sends,[]);assert.deepEqual(errors,[]);
  console.log(JSON.stringify({running_version:running.everyday.cairn_version,fixture_version:'0.4.4',model_sends:0,errors}));
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
'''


def test_packaged_badge_in_live_footer(packaged_bundle,tmp_path,monkeypatch):
    from browser_tools import browser_tools
    node,module,browser=browser_tools()
    monkeypatch.setenv('HOME',str(tmp_path));monkeypatch.setenv('USERPROFILE',str(tmp_path))
    project=tmp_path/'project';project.mkdir()
    control,backend,_=host.construct('http://127.0.0.1:17431',bundle=packaged_bundle,home=tmp_path,mode='everyday')
    backend.port=0;backend.everyday_setup.discover=lambda:[]
    controller=control.Controller(backend,backend.origin)
    try:
        backend.everyday_setup.save({'workspace_paths':[str(project)],'consent':{'version':1,'accepted':True}})
        offer=controller.preview()
        assert controller.confirm({k:offer[k] for k in ('generation','nonce')})['state']=='RUNNING'
        result=subprocess.run([node,'-e',BADGE_BROWSER,module,browser,backend.status()['workspace_url'],
                               str(tmp_path/'badge-ui-fixture.png')],capture_output=True,text=True,timeout=90)
        assert result.returncode==0,result.stdout+result.stderr
        print(result.stdout)
        assert controller.stop()['state']=='STOPPED'
    finally:backend.close_owner()
