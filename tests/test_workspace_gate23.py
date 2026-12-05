"""Gate2.3 local plaques, navigation and strictly PID-scoped Windows polish."""
import ctypes
from ctypes import wintypes as w
import hashlib
from html.parser import HTMLParser
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest
from PIL import Image

from cairn import dashboard,garden,desktop_launcher as launcher


def test_workspace_plaque_dimensions_palette_and_existing_assets():
    assets=launcher.ASSETS
    im=Image.open(assets/'btn-workspace.png').convert('RGBA')
    source=Image.open(assets/'btn-garden.png').convert('RGBA')
    assert im.size==source.size==(240,60)
    # Existing Brain is 238x60; both reference artworks remain byte-identical.
    assert Image.open(assets/'btn-brain.png').size==(238,60)
    for name,digest in {'btn-brain.png': 'f3cfde98c7a0393dd57d269b1f7e3d658c5abe48a41085325e3918f069371ca7', 'btn-garden.png': '6facc2c263f84dade22406cbde79384d555f1a56d13aa80ded3a904ead79e7a3'}.items():
        assert hashlib.sha256((assets/name).read_bytes()).hexdigest()==digest
    assert im.getchannel('A').tobytes()==source.getchannel('A').tobytes()
    assert im.crop((195,17,220,44)).tobytes()==source.crop((195,17,220,44)).tobytes()
    assert im.crop((55,8,190,18)).tobytes()==source.crop((55,8,190,18)).tobytes()
    frame=[im.getpixel((x,y)) for y in range(60) for x in range(240)
           if y<13 or y>46 or x<20 or x>220]
    assert sum(1 for r,g,b,a in frame if r>180 and g>170 and b>155 and r>=g>=b and a>220)>100
    assert max(r for r,g,b,a in frame)>=226
    # Exact illustrated Living Stone anchor, decoded from preview/stones.mjs;
    # source PNG SHA256 8e6554be887d28490d32b3d1130f323d8adf991fcfc3a2f69ff466cb1551c156.
    # Locks its faceted artwork/eyes against a generic procedural-glyph regression.
    icon=im.crop((21,19,51,42))
    assert hashlib.sha256(icon.tobytes()).hexdigest()=='004a3d12c4c17c765f967a1e9ba1a773477ae2c70d87ff814449248270bf28af'
    assert len(icon.getcolors(690))>100


class Wiring(HTMLParser):
    def __init__(self):
        super().__init__();self.in_header=False;self.in_wayline=False;self.workspace=[];self.images=[]
    def handle_starttag(self,tag,attrs):
        a=dict(attrs)
        if tag=='header':self.in_header=True
        if tag=='nav' and a.get('id')=='wayline':self.in_wayline=True
        if a.get('id')=='way-workspace':self.workspace.append((self.in_header,self.in_wayline,a))
        if tag=='img':self.images.append(a)
    def handle_endtag(self,tag):
        if tag=='header':self.in_header=False
        if tag=='nav':self.in_wayline=False


def test_workspace_header_single_control_and_brain_sibling():
    wire=Wiring();wire.feed(garden.GARDEN_HTML)
    assert len(wire.workspace)==1
    header,nav,a=wire.workspace[0]
    assert header and not nav and a['onclick']=="show('workspace')"
    assert a['aria-pressed']=='false'
    header_html=garden.GARDEN_HTML.split('<header>',1)[1].split('</header>',1)[0]
    assert header_html.index('tour-brain-link')<header_html.index('way-workspace')
    assert '/assets/btn-workspace.png' in header_html
    assert 'href="/garden?view=workspace"' in dashboard.DASHBOARD_HTML
    assert '/assets/btn-workspace.png' in dashboard.DASHBOARD_HTML
    wayline=garden.GARDEN_HTML.split('<nav id="wayline">',1)[1].split('</nav>',1)[0]
    assert 'way-workspace' not in wayline
    for label in ('way-home','way-index','way-search'):assert label in wayline


def test_deep_link_boot_and_active_state_execute_in_javascript():
    source=garden.GARDEN_HTML
    boot=next(line for line in source.splitlines() if line.startswith('show(new URLSearchParams'))
    start=source.index('function setWayline(v) {')
    end=source.index('\nfunction show(v)',start)
    js=r"""
const assert=require('node:assert/strict');
const elements=new Map();
function $(id) {
 if(!elements.has(id)) elements.set(id,{active:false,attrs:{},classList:{toggle(name,value){elements.get(id).active=value;}},setAttribute(k,v){this.attrs[k]=v;}});
 return elements.get(id);
}
""" + source[start:end] + r"""
setWayline('workspace');assert($('way-workspace').active);assert.equal($('way-workspace').attrs['aria-pressed'],'true');
setWayline('hub');assert(!$('way-workspace').active);assert.equal($('way-workspace').attrs['aria-pressed'],'false');
""" + "\nconst boot = "+__import__('json').dumps(boot)+r""";
for (const [search,hash,expected] of [
 ['?view=workspace','','workspace'],['','#workspace','workspace'],['?view=hub','#workspace','workspace'],
 ['','','hub'],['?view=other','','hub'],['?view=workspace-other','','hub'],['','#other','hub']]) {
 let actual;new Function('location','show',boot)({search,hash},v=>actual=v);assert.equal(actual,expected);
}
"""
    result=subprocess.run(['node','-e',js],capture_output=True,text=True)
    assert result.returncode==0,result.stdout+result.stderr


@pytest.fixture
def dwm(monkeypatch):
    if os.name != 'nt':
        pytest.skip('Windows DWM titlebar API')
    rows=[(101,42,True),(102,77,True),(103,42,False)]
    user=SimpleNamespace(EnumWindows=MagicMock(),IsWindowVisible=MagicMock(),
                         GetWindowThreadProcessId=MagicMock())
    api=SimpleNamespace(DwmSetWindowAttribute=MagicMock(return_value=0))
    def enumerate_windows(callback,param):
        for hwnd,pid,visible in rows:assert callback(hwnd,param)
        return 1
    user.EnumWindows.side_effect=enumerate_windows
    user.IsWindowVisible.side_effect=lambda hwnd:next(r[2] for r in rows if r[0]==hwnd)
    def owner(hwnd,pointer):
        ctypes.cast(pointer,ctypes.POINTER(w.DWORD)).contents.value=next(r[1] for r in rows if r[0]==hwnd)
        return 1
    user.GetWindowThreadProcessId.side_effect=owner
    calls=[]
    def attribute(hwnd,key,pointer,size):
        calls.append((hwnd,key,ctypes.cast(pointer,ctypes.POINTER(w.DWORD)).contents.value,size))
        return 0
    api.DwmSetWindowAttribute.side_effect=attribute
    monkeypatch.setattr(launcher.ctypes,'WinDLL',lambda name,**kw:user if name=='user32' else api)
    return rows,user,api,calls


def test_dwm_only_visible_top_level_launched_pid_once_and_new_popout(dwm):
    rows,user,api,calls=dwm
    seen=set();launcher.style_app_windows(42,seen)
    assert calls==[(101,20,1,4),(101,35,0x000E1416,4),(101,36,0x00D2E2E8,4)]
    assert seen=={101}
    rows.append((104,42,True))
    launcher.style_app_windows(42,seen)
    assert [c[0] for c in calls]==[101,101,101,104,104,104]
    assert seen=={101,104}
    assert user.EnumWindows.call_count==2


@pytest.mark.parametrize('pid',[None,0,-1,True,'42'])
def test_dwm_invalid_pid_does_not_enumerate(dwm,pid):
    rows,user,api,calls=dwm
    launcher.style_app_windows(pid,set())
    user.EnumWindows.assert_not_called();assert not calls


def test_dwm_unsupported_attributes_fail_open(dwm):
    rows,user,api,calls=dwm
    api.DwmSetWindowAttribute.side_effect=None
    api.DwmSetWindowAttribute.return_value=-2147024809
    seen=set();launcher.style_app_windows(42,seen)
    assert api.DwmSetWindowAttribute.call_count==3 and seen=={101}


@pytest.mark.skipif(os.name != 'nt', reason='Windows DWM titlebar API')
def test_dwm_library_failure_is_optional(monkeypatch):
    monkeypatch.setattr(launcher.ctypes,'WinDLL',MagicMock(side_effect=OSError('unsupported')))
    launcher.style_app_windows(42,set())


def test_dwm_callback_failure_does_not_escape(dwm):
    rows,user,api,calls=dwm
    user.GetWindowThreadProcessId.side_effect=OSError('window closed')
    launcher.style_app_windows(42,set())
    assert not calls


def test_titlebar_poll_fast_then_gentle_and_stops_when_app_exits(monkeypatch):
    app=SimpleNamespace(pid=42,poll=MagicMock(side_effect=[None,None,None,0]),wait=MagicMock(return_value=0))
    style=MagicMock();sleep=MagicMock()
    monkeypatch.setattr(launcher,'style_app_windows',style)
    monkeypatch.setattr(launcher.time,'sleep',sleep)
    monkeypatch.setattr(launcher.time,'monotonic',MagicMock(side_effect=[10,10.1,13.1,14]))
    assert launcher.wait_app_windows(app)==0
    assert [c.args[0] for c in sleep.call_args_list]==[.1,.5,.5]
    assert style.call_count==3
    assert all(c.args[0]==42 for c in style.call_args_list)
    assert len({id(c.args[1]) for c in style.call_args_list})==1
    app.wait.assert_called_once()


def test_pinned_workspace_snippet_is_unchanged():
    s=Path(garden.__file__).read_bytes()
    start=s.index(b'function mountWorkspaceControls() {')
    end=s.index(b'\nasync function openNode(',start)
    assert hashlib.sha256(s[start:end]).hexdigest()=='81836512e140715005688d160265a63ce97b83cedbe0f41981e8118ec8a7ea1b'

def test_browser_header_and_direct_workspace_boot(tmp_path,monkeypatch):
    import os,shutil,socket,threading,time
    from fastapi import FastAPI
    from fastapi.responses import FileResponse
    import uvicorn
    from cairn.vault import Vault
    from browser_tools import browser_tools
    node, package, browser = browser_tools()
    monkeypatch.setenv('HOME',str(tmp_path));monkeypatch.setenv('USERPROFILE',str(tmp_path))
    (tmp_path/'.cairn').mkdir()
    vault=Vault(db_path=tmp_path/'.cairn/cairn.db')
    app=FastAPI();app.state.garden_origin='http://127.0.0.1:7331'
    garden.register_garden(app,vault,lambda:'synthetic-header')
    @app.get('/assets/{path:path}')
    def assets(path:str):
        target=(launcher.ASSETS/path).resolve()
        assert target.is_relative_to(launcher.ASSETS.resolve())
        return FileResponse(target)
    sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(app,log_level='error'));app.state.server=server
    thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);thread.start()
    js=r"""
const assert=require('node:assert/strict');const {chromium}=require(process.argv[1]);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[2],headless:true});
 let closing=false;
 try{
  const page=await browser.newPage();const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('cairn-toured','1'));
  await page.route('http://127.0.0.1:7331/**',async route=>{
   try{
    const u=new URL(route.request().url());
    const response=await route.fetch({url:process.argv[3]+u.pathname+u.search,
      headers:{...route.request().headers(),host:'127.0.0.1:7331'}});
    await route.fulfill({response});
   }catch(e){if(!closing)throw e;}
  });
  for(const suffix of ['?view=workspace','#workspace']){
   await page.goto('http://127.0.0.1:7331/garden'+suffix);
   await page.waitForFunction(()=>view==='workspace');
   const button=page.locator('header #way-workspace');
   assert.equal(await button.getAttribute('aria-pressed'),'true');
   assert.equal(await page.locator('nav#wayline #way-workspace').count(),0);
   assert(await button.locator('img').evaluate(im=>im.complete&&im.naturalWidth===240));
   await page.locator('#way-home').click();
   await page.waitForFunction(()=>view==='hub');
   assert.equal(await button.getAttribute('aria-pressed'),'false');
   await button.click();
   await page.waitForFunction(()=>view==='workspace');
   await page.getByRole('button',{name:'Start workspace',exact:true}).waitFor();
  }
  await page.screenshot({path:process.argv[4]});
  assert.deepEqual(errors,[]);
 }finally{closing=true;await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    try:
        deadline=time.monotonic()+10
        while not server.started:
            assert thread.is_alive() and time.monotonic()<deadline
            time.sleep(.02)
        result=subprocess.run([node,'-e',js,str(package),str(browser),
            'http://127.0.0.1:'+str(port),str(tmp_path/'workspace-header.png')],capture_output=True,timeout=45)
        assert result.returncode==0,(result.stdout+result.stderr).decode('utf-8',errors='replace')
    finally:
        server.should_exit=True;thread.join(45);sock.close();vault.conn.close()
        assert not thread.is_alive()
