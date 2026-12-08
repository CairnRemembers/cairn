"""Gate 2.2: strict restart boundary, clean drain, local icon and inert CLI."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import threading
import time
from types import SimpleNamespace
import urllib.error
import urllib.request
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI

from cairn import dashboard, desktop_launcher as launcher, garden

ORIGIN = 'http://127.0.0.1:37331'
HEADERS = {'Origin':ORIGIN, 'Sec-Fetch-Site':'same-origin','X-Cairn-Restart':'1'}


@pytest.fixture
def boundary(monkeypatch):
    app=FastAPI()
    app.state.garden_origin=ORIGIN
    app.state.server=SimpleNamespace(should_exit=False)
    controller=SimpleNamespace(phase='STOPPED',stopping=False,lock=threading.RLock())
    controller.stop=MagicMock(return_value={'state':'STOPPED','last_stop':{'state':'CLEAN'}})
    adapter=SimpleNamespace(controller=controller)
    monkeypatch.setattr('cairn.workspace_host.status',lambda *args:{'state':controller.phase})
    spawn=MagicMock()
    monkeypatch.setattr(launcher,'spawn_restart',spawn)
    dashboard.register_restart(app,adapter)
    def post(payload=None,headers=None,peer='127.0.0.1',base=ORIGIN):
        async def call():
            transport=httpx.ASGITransport(app=app,client=(peer,43210))
            async with httpx.AsyncClient(transport=transport,base_url=base) as client:
                return await client.post('/api/garden/restart',headers=HEADERS if headers is None else headers,
                                         json={'stop_workspace':False} if payload is None else payload)
        return asyncio.run(call())
    return app,controller,spawn,post


@pytest.mark.parametrize('headers',[
    {}, {'Origin':ORIGIN}, {**HEADERS,'Origin':'null'},
    {**HEADERS,'Origin':'http://localhost:37331'},
    {**HEADERS,'Origin':'http://127.0.0.1:37332'},
    {**HEADERS,'Origin':ORIGIN+'/'},
    {**HEADERS,'Origin':'https://127.0.0.1:37331'},
    {**HEADERS,'Sec-Fetch-Site':'same-site'},
    {**HEADERS,'Sec-Fetch-Site':'cross-site'},
    {**HEADERS,'X-Cairn-Restart':'true'},
    {k:v for k,v in HEADERS.items() if k!='Origin'},
    {k:v for k,v in HEADERS.items() if k!='Sec-Fetch-Site'},
    {k:v for k,v in HEADERS.items() if k!='X-Cairn-Restart'},
])
def test_restart_rejects_csrf_before_effects(boundary,headers):
    app,c,spawn,post=boundary
    assert post(headers=headers).status_code==403
    c.stop.assert_not_called();spawn.assert_not_called()
    assert not app.state.server.should_exit


def test_restart_rejects_nonloopback_peer_and_wrong_host(boundary):
    app,c,spawn,post=boundary
    assert post(peer='192.0.2.5').status_code==403
    assert post(base='http://localhost:37331').status_code==403
    spawn.assert_not_called()


@pytest.mark.parametrize('phase',['RUNNING','STARTING'])
@pytest.mark.parametrize('consent',[False,'true',1,None])
def test_running_workspace_requires_literal_true(boundary,phase,consent):
    app,c,spawn,post=boundary;c.phase=phase
    r=post({'stop_workspace':consent})
    assert r.status_code==409 and r.json()['state']=='workspace_running'
    c.stop.assert_not_called();spawn.assert_not_called()
    assert not c.stopping and not app.state.server.should_exit


@pytest.mark.parametrize('phase',['RUNNING','STARTING'])
def test_confirmed_restart_stops_before_spawn_and_shutdown(boundary,phase):
    app,c,spawn,post=boundary;c.phase=phase
    def stop(**kwargs):
        assert c.stopping and not app.state.server.should_exit
        spawn.assert_not_called()
        c.phase='STOPPED'
        return {'state':'STOPPED','last_stop':{'state':'CLEAN'}}
    c.stop.side_effect=stop
    r=post({'stop_workspace':True})
    assert r.status_code==202 and r.json()['instance']==app.state.garden_instance
    assert r.headers['x-cairn-app']=='garden/1'
    c.stop.assert_called_once_with(dashboard=True)
    spawn.assert_called_once()
    assert app.state.server.should_exit and c.stopping
    assert post({'stop_workspace':True}).status_code==409
    assert spawn.call_count==1


@pytest.mark.parametrize('result',[{'state':'UNCLEAN'}, {'state':'STOPPED','last_stop':{'state':'UNCLEAN'}},RuntimeError('stop')])
def test_failed_clean_stop_never_restarts(boundary,result):
    app,c,spawn,post=boundary;c.phase='RUNNING'
    if isinstance(result,Exception):c.stop.side_effect=result
    else:c.stop.return_value=result
    assert post({'stop_workspace':True}).status_code==503
    spawn.assert_not_called()
    assert not c.stopping and not app.state.server.should_exit


@pytest.mark.parametrize('phase',['STOPPED','UNCLEAN','UNAVAILABLE'])
def test_stopped_restart_and_helper_failure_restore_admission(boundary,phase):
    app,c,spawn,post=boundary;c.phase=phase
    spawn.side_effect=OSError('fixture')
    assert post().status_code==503
    assert not c.stopping and not app.state.server.should_exit
    spawn.side_effect=None
    assert post().status_code==202
    c.stop.assert_not_called()


def test_busy_workspace_refuses_and_missing_server_refuses(boundary):
    app,c,spawn,post=boundary;c.phase='DRAINING'
    assert post({'stop_workspace':True}).status_code==409
    del app.state.server
    assert post().status_code==503
    spawn.assert_not_called()


def test_unavailable_adapter_can_restart(monkeypatch):
    app=FastAPI();app.state.garden_origin=ORIGIN
    app.state.server=SimpleNamespace(should_exit=False)
    spawn=MagicMock();monkeypatch.setattr(launcher,'spawn_restart',spawn)
    dashboard.register_restart(app,None)
    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app,client=('127.0.0.1',1)),base_url=ORIGIN) as client:
            return await client.post('/api/garden/restart',headers=HEADERS,json={})
    assert asyncio.run(call()).status_code==202
    spawn.assert_called_once()


def test_wait_helper_waits_for_process_and_port(monkeypatch):
    monkeypatch.setattr(launcher,'process_alive',MagicMock(side_effect=[True,False,False]))
    monkeypatch.setattr(launcher,'port_free',MagicMock(side_effect=[False,True]))
    sleep=MagicMock();monkeypatch.setattr(launcher.time,'sleep',sleep)
    start=MagicMock();monkeypatch.setattr(launcher,'start_dashboard',start)
    launcher.wait_restart(123,37331)
    assert sleep.call_count==2
    start.assert_called_once_with(37331)


def test_wait_helper_timeout_never_starts(monkeypatch):
    monkeypatch.setattr(launcher,'process_alive',lambda pid:True)
    start=MagicMock();monkeypatch.setattr(launcher,'start_dashboard',start)
    with pytest.raises(ValueError,match='still active'):launcher.wait_restart(123,37331,timeout=0)
    start.assert_not_called()


def test_process_probe_for_real_child_and_exit():
    child=subprocess.Popen([__import__('sys').executable,'-I','-B','-c','import time;time.sleep(.5)'])
    try:
        assert launcher.process_alive(child.pid)
        child.wait(timeout=5)
        assert not launcher.process_alive(child.pid)
    finally:
        if child.poll() is None:child.wait(timeout=5)


def test_spawn_flags_arguments_and_no_browser(monkeypatch,tmp_path):
    monkeypatch.setattr(launcher,'python_executable',lambda:tmp_path/'python.exe')
    spawn=MagicMock();monkeypatch.setattr(launcher.subprocess,'Popen',spawn)
    launcher.spawn_restart(123,37331)
    args=spawn.call_args.args[0];kw=spawn.call_args.kwargs
    assert args[1:]==['-X','utf8','-B','-m','cairn.desktop_launcher','--wait-restart','123','37331']
    if os.name == 'nt':
        assert kw['creationflags'] & subprocess.CREATE_NO_WINDOW
        assert kw['creationflags'] & subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        assert kw['start_new_session'] is True
    launcher.start_dashboard(37331)
    assert spawn.call_args.args[0][-4:]==['cairn','dashboard','--port=37331','--no-browser']


def test_cli_flags_are_inert_dispatch(monkeypatch):
    restart=MagicMock(return_value={'restarting':True});wait=MagicMock()
    monkeypatch.setattr(launcher,'restart',restart);monkeypatch.setattr(launcher,'wait_restart',wait)
    assert launcher.main(['--restart','--stop-workspace','--port','37331'])==0
    restart.assert_called_once_with(port=37331,stop_workspace=True)
    assert launcher.main(['--wait-restart','123','37331'])==0
    wait.assert_called_once_with(123,37331)


def test_cli_dead_port_starts_and_occupied_unresponsive_refuses(monkeypatch):
    opener=MagicMock();opener.open.side_effect=urllib.error.URLError('offline')
    monkeypatch.setattr(launcher.urllib.request,'build_opener',lambda *a:opener)
    start=MagicMock();monkeypatch.setattr(launcher,'start_dashboard',start)
    with socket.socket() as held:
        held.bind(('127.0.0.1',0));port=held.getsockname()[1];held.listen()
        with pytest.raises(ValueError,match='occupied'):launcher.restart(port=port)
        start.assert_not_called()
    assert launcher.restart(port=port)['started']
    start.assert_called_once_with(port)


def test_cli_refusal_never_falls_back(monkeypatch):
    opener=MagicMock();opener.open.side_effect=urllib.error.HTTPError(ORIGIN,409,'busy',{},None)
    monkeypatch.setattr(launcher.urllib.request,'build_opener',lambda *a:opener)
    start=MagicMock();monkeypatch.setattr(launcher,'start_dashboard',start)
    with pytest.raises(ValueError,match='--stop-workspace'):launcher.restart(port=37331)
    start.assert_not_called()


def test_ephemeral_http_restart_drains_lifespan(monkeypatch):
    import uvicorn
    events=[]
    @asynccontextmanager
    async def lifespan(app):
        yield
        events.append('drained')
    app=FastAPI(lifespan=lifespan)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    origin='http://127.0.0.1:'+str(port)
    app.state.garden_origin=origin
    monkeypatch.setattr(launcher,'spawn_restart',lambda *a:events.append('helper'))
    dashboard.register_restart(app,None)
    server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error'))
    app.state.server=server
    thread=threading.Thread(target=server.run);thread.start()
    try:
        deadline=time.monotonic()+10
        while not server.started:
            assert thread.is_alive() and time.monotonic()<deadline
            time.sleep(.02)
        result=launcher.restart(port=port)
        assert result['restarting']
        thread.join(10)
        assert not thread.is_alive() and events==['helper','drained']
        assert launcher.port_free(port)
    finally:
        server.should_exit=True;thread.join(10)


def test_icon_frames_are_rgba_png_with_cream_plate_and_dark_mark():
    from PIL import Image
    data=(launcher.ASSETS/'cairn-app.ico').read_bytes()
    assert struct.unpack_from('<HHH',data)==(0,1,5)
    for i,size in enumerate((16,24,32,48,256)):
        w,h,colors,reserved,planes,bpp,length,offset=struct.unpack_from('<BBBBHHII',data,6+16*i)
        assert (w or 256,h or 256,planes,bpp)==(size,size,1,32)
        raw=data[offset:offset+length]
        assert raw[:8]==b'\x89PNG\r\n\x1a\n'
        image=Image.open(io.BytesIO(raw));image.load()
        assert image.mode=='RGBA' and image.size==(size,size)
        assert image.getpixel((0,0))[3]==0
        pixels=[image.getpixel((x,y)) for y in range(size) for x in range(size)]
        assert sum(1 for r,g,b,a in pixels if r>220 and g>210 and b>195 and a>240)>size*size*.3
        assert sum(1 for r,g,b,a in pixels if max(r,g,b)<100 and a>200)>size*size*.1


def test_workspace_snippet_remains_exact():
    source=Path(garden.__file__).read_text(encoding='utf-8')
    start=source.index('function mountWorkspaceControls() {')
    end=source.index('\nasync function openNode(',start)
    assert hashlib.sha256(source[start:end].encode()).hexdigest()=='bda090e0e2988f6bcaf0a7ab823583635c5028e7b23411d9528ae28a9d976966'

def test_actual_dashboard_shutdown_with_open_event_stream(tmp_path,monkeypatch):
    import os
    import sys
    from cairn.vault import Vault
    # Isolate before child imports; no real vault, Desktop, browser, or :7331.
    home=tmp_path/'home';home.mkdir()
    env=dict(os.environ,HOME=str(home),USERPROFILE=str(home),PYTHONDONTWRITEBYTECODE='1')
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    marker=tmp_path/'helper.json'
    code=("import json;from pathlib import Path;from cairn import desktop_launcher as d;"
          "d.spawn_restart=lambda pid,port:Path("+repr(str(marker))+").write_text(json.dumps([pid,port]));"
          "from cairn.dashboard import run_dashboard;run_dashboard(port="+str(port)+",open_browser=False)")
    with (tmp_path/'dashboard.log').open('wb') as log:
        child=subprocess.Popen([sys.executable,'-X','utf8','-B','-c',code],
            cwd=str(Path(dashboard.__file__).parents[1]),env=env,stdout=log,stderr=subprocess.STDOUT)
        stream=None
        try:
            url='http://127.0.0.1:'+str(port)
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            deadline=time.monotonic()+15
            while True:
                try:
                    with opener.open(url+'/garden',timeout=.5) as page:
                        assert page.headers['X-Cairn-App']=='garden/1'
                        instance=page.headers['X-Cairn-Instance']
                    break
                except (urllib.error.URLError,TimeoutError):
                    assert child.poll() is None and time.monotonic()<deadline
                    time.sleep(.1)
            stream=opener.open(url+'/api/stream',timeout=5)
            assert stream.status==200
            result=launcher.restart(port=port)
            assert result['instance']==instance
            assert child.wait(timeout=15)==0
            assert json.loads(marker.read_text())==[child.pid,port]
            assert launcher.port_free(port)
            assert (home/'.cairn/cairn.db').is_file()
        finally:
            if stream is not None:stream.close()
            if child.poll() is None:
                # Only this disposable test process, never the live server.
                child.terminate();child.wait(timeout=10)


RESTART_BROWSER = r"""
const assert=require('node:assert/strict');
const {chromium}=require(process.argv[1]);
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[2],headless:true});
 try {
  const page=await browser.newPage();
  const requests=[],errors=[];
  let oldInstance=null,polls=0,documents=0,accepted=false;
  page.on('pageerror',e=>errors.push(e.message));
  page.on('dialog',()=>{throw Error('Native confirmation dialog used');});
  await page.route('**/api/garden/restart',async route=>{
   const body=route.request().postDataJSON();requests.push(body);
   if (!body.stop_workspace) {
    await route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({state:'workspace_running'})});
   } else {
    accepted=true;
    await route.fulfill({status:202,contentType:'application/json',body:JSON.stringify({restarting:true,instance:oldInstance})});
   }
  });
  await page.route('**/garden',async route=>{
   if (route.request().resourceType()==='document') documents++;
   const response=await route.fetch();
   if (!oldInstance) oldInstance=response.headers()['x-cairn-instance'];
   const headers={...response.headers()};
   if(accepted && route.request().resourceType()!=='document'){
    polls++;
    headers['x-cairn-instance']=polls<3?oldInstance:'fresh-instance';
   }
   await route.fulfill({response,headers});
  });
  await page.goto(process.argv[3]+'/garden');
  await page.getByRole('button',{name:'skip',exact:true}).click();
  await page.getByRole('button',{name:'Restart',exact:true}).click();
  await page.locator('#restart-dialog').waitFor({state:'visible'});
  assert.deepEqual(requests,[{stop_workspace:false}]);
  const box=await page.locator('#restart-dialog').boundingBox();
  const viewport=page.viewportSize();
  assert(Math.abs(box.x+box.width/2-viewport.width/2)<2,'confirmation must be horizontally centered');
  assert(Math.abs(box.y+box.height/2-viewport.height/2)<2,'confirmation must be vertically centered');
  await page.screenshot({path:process.argv[4]});
  await page.getByRole('button',{name:'Cancel',exact:true}).click();
  assert.deepEqual(requests,[{stop_workspace:false}]);
  await page.getByRole('button',{name:'Restart',exact:true}).click();
  await page.getByRole('button',{name:'Stop workspace and restart',exact:true}).click();
  await page.getByText('Restarting Cairn…',{exact:true}).waitFor();
  assert.deepEqual(requests,[{stop_workspace:false},{stop_workspace:false},{stop_workspace:true}]);
  await page.waitForTimeout(1100);
  assert.equal(documents,1,'old server must not trigger reload');
  await page.waitForFunction(()=>!document.getElementById('restart-status').textContent,{timeout:10000});
  assert.equal(documents,2);
  assert(polls>=3);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({cancel:true,explicit_confirmation:true,fresh_instance_reload:true,polls}));
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});
"""


def test_browser_restart_confirmation_cancel_and_fresh_instance(tmp_path,monkeypatch):
    import os
    import shutil
    import uvicorn
    from cairn.vault import Vault
    from browser_tools import browser_tools
    node, package, browser = browser_tools()
    monkeypatch.setenv('HOME',str(tmp_path));monkeypatch.setenv('USERPROFILE',str(tmp_path))
    (tmp_path/'.cairn').mkdir()
    vault=Vault(db_path=tmp_path/'.cairn/cairn.db')
    monkeypatch.setattr(garden,'_register_everyday_ade',lambda app, origin:None)
    app=FastAPI()
    sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    app.state.garden_origin='http://127.0.0.1:'+str(port)
    garden.register_garden(app,vault,lambda:'synthetic-restart-ui')
    server=uvicorn.Server(uvicorn.Config(app,log_level='error'))
    app.state.server=server
    thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);thread.start()
    try:
        deadline=time.monotonic()+10
        while not server.started:
            assert thread.is_alive() and time.monotonic()<deadline
            time.sleep(.02)
        result=subprocess.run([node,'-e',RESTART_BROWSER,str(package),str(browser),
            app.state.garden_origin,str(tmp_path/'restart-modal.png')],capture_output=True,timeout=35)
        assert result.returncode==0,(result.stdout+result.stderr).decode('utf-8',errors='replace')
        print(result.stdout.decode())
    finally:
        server.should_exit=True;thread.join(10);sock.close();vault.conn.close()
        assert not thread.is_alive()

@pytest.mark.parametrize('hostname',['localhost','127.0.0.1','[::1]'])
def test_exact_loopback_alias_on_same_port_is_accepted(boundary,hostname):
    app,c,spawn,post=boundary
    origin='http://'+hostname+':37331'
    assert post(headers={**HEADERS,'Origin':origin},base=origin).status_code==202
    spawn.assert_called_once()


def test_matching_origin_on_wrong_port_still_refused(boundary):
    app,c,spawn,post=boundary
    origin='http://127.0.0.1:37332'
    assert post(headers={**HEADERS,'Origin':origin},base=origin).status_code==403
    spawn.assert_not_called()


def test_unavailable_status_cannot_hide_running_controller(boundary,monkeypatch):
    app,c,spawn,post=boundary
    c.phase='RUNNING'
    monkeypatch.setattr('cairn.workspace_host.status',lambda *a:{'state':'UNAVAILABLE'})
    assert post().status_code==409
    spawn.assert_not_called()
