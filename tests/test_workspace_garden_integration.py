"""Real Garden -> controller -> bundled Backend -> iframe, with no model sends.

Both Gardens use their actual non-default ports, without Host/origin rewriting.
"""
import inspect
import os
from pathlib import Path
import shutil
import socket
import subprocess
import threading
import time

import pytest


BROWSER = r"""
const assert = require('node:assert/strict');
const {chromium} = require(process.argv[1]);
(async () => {
  const browser = await chromium.launch({executablePath:process.argv[2],headless:true});
  let release = null, closing = false;
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('dialog', d => d.accept());
    // Record the real 15s callback without altering its implementation or timer.
    await page.addInitScript(() => {
      const original = window.setInterval;
      window.setInterval = function(fn, ms, ...args) {
        if (ms === 15000) window.gardenHubRefresh = fn;
        return original.call(this,fn,ms,...args);
      };
    });
    let holdPath = null, entered = null;
    await page.route(process.argv[3]+'/api/**', async route => {
      try {
      const request = route.request(), url = new URL(request.url());
      const response = await route.fetch();
      if (url.pathname === holdPath) {
        holdPath = null;
        await new Promise(resolve => { release=resolve; entered(); });
      }
      await route.fulfill({response});
      } catch (error) { if (!closing) throw error; }
    });
    await page.goto(process.argv[3]+'/garden');
    const toured=page.waitForResponse(r=>r.url()===process.argv[3]+'/api/garden/toured'&&r.request().method()==='POST'&&r.ok());
    await page.getByRole('button',{name:'skip',exact:true}).click();
    await toured;
    await page.locator('#tour-scrim').waitFor({state:'detached'});
    await page.waitForFunction(()=>!document.body.classList.contains('touring'));
    await page.evaluate(() => show('workspace'));
    await page.getByRole('button',{name:'Start workspace',exact:true}).waitFor();
    async function noFalseHint() {
      assert(!await page.locator('#main').innerText().then(t => t.includes("The workspace isn't available right now.")));
    }
    await noFalseHint();
    await page.getByRole('button',{name:'Start workspace',exact:true}).click();
    await page.locator('#workspace-frame').waitFor({timeout:20000});
    await page.frameLocator('#workspace-frame').locator('body').waitFor();
    const status = await page.evaluate(() => fetch('/api/garden/workspace-status').then(r=>r.json()));
    assert.equal(status.state,'RUNNING');
    assert.match(status.child.workspace_url,/^http:\/\/127\.0\.0\.1:[1-9][0-9]*$/);
    assert.equal(status.url,status.child.workspace_url+'/');
    assert.equal(status.workspace_url,status.url);
    assert.equal(await page.locator('#workspace-frame').getAttribute('src'),status.url);
    await noFalseHint();
    const second=await browser.newPage();
    second.on('pageerror',e=>errors.push(e.message));
    second.on('dialog',d=>d.accept());
    await second.goto(process.argv[4]+'/garden');
    assert.equal(await second.evaluate(()=>fetch('/api/garden/hub').then(r=>r.json()).then(h=>h.toured)),true);
    await second.evaluate(()=>show('workspace'));
    async function leaseRefused() {
      await second.locator('[data-ade="start"]').click();
      const refusal=second.locator('[data-ade="refusal"]');
      // A typed prelaunch owner refusal stays STOPPED; no recovery is needed.
      await second.waitForFunction(()=>['confirm','refusal'].some(k=>{
        const el=document.querySelector('[data-ade="'+k+'"]');return el&&!el.hidden&&el.getClientRects().length;
      }));
      const confirm=second.locator('[data-ade="confirm"]');
      if(await confirm.isVisible())await confirm.click();
      await refusal.waitFor();
      const text=await refusal.innerText();
      assert.match(text,/another|already|owner|held|busy/i);
      assert(!await second.locator('#workspace-frame').count());
      assert.equal(await second.evaluate(()=>fetch('/api/ade/status').then(r=>r.json()).then(s=>s.state)),'STOPPED');
      return text;
    }
    const refusalWhileRunning=await leaseRefused();
    const stillRunning=await page.evaluate(()=>fetch('/api/ade/status').then(r=>r.json()));
    assert.equal(stillRunning.state,'RUNNING');assert.equal(stillRunning.boot,status.child.boot);
    // Every response below is a real Garden response delayed across navigation.
    const cases = [
      ['hub','/api/garden/hub',null],
      ['book','/api/garden/book',null],
      ['index','/api/garden/bookindex',null],
      ['knowledge','/api/garden/bookindex',null],
      ['archive','/api/garden/archived',null],
      ['flagged','/api/garden/flagged',null],
      ['ideas','/api/garden/ideas',null],
      ['projects','/api/garden/projects',null],
      ['projects','/api/garden/registry',null],
      ['fresh','/api/garden/justlanded',null],
      ['review','/api/garden/review',null],
      ['hubs','/api/garden/hubs',null],
      ['syslog','/api/garden/syslog',null],
      ['index','/api/garden/topic/synthetic-topic',"renderTopic('synthetic-topic')"],
      ['projects','/api/garden/project/synthetic-project',"renderProject('synthetic-project')"],
      ['hubs','/api/garden/hub/synthetic-tag',"renderHub('synthetic-tag')"],
      ['hub','/api/garden/hub','gardenHubRefresh()'],
    ];
    for (const [viewName,endpoint,drill] of cases) {
      if (drill) {
        await page.evaluate(v => show(v),viewName);
        await page.waitForTimeout(150);
      }
      holdPath=endpoint;
      const waiting=new Promise(resolve=>{entered=resolve;});
      await page.evaluate(({viewName,drill}) => {
        if (drill) window.raceRender=eval(drill); else show(viewName);
      },{viewName,drill});
      await Promise.race([waiting,new Promise((_,reject)=>setTimeout(()=>reject(Error('No request '+endpoint)),5000))]);
      await page.evaluate(async()=>{show('workspace'); await renderWorkspace();});
      await page.locator('#workspace-frame').waitFor();
      const frame=await page.locator('#workspace-frame').elementHandle();
      release(); release=null;
      await page.waitForTimeout(150);
      assert(await frame.evaluate(el=>el.isConnected),'stale '+endpoint+' replaced Workspace');
      await noFalseHint();
    }
    assert.deepEqual(errors,[]);
    const stopped=await page.evaluate(async()=>{
      const s=await (await fetch('/api/ade/status')).json();
      const r=await fetch('/api/ade/stop',{method:'POST',headers:{'Content-Type':'application/json','X-ADE-CSRF':s.csrf},body:'{}'});
      return r.ok;
    });
    assert(stopped);
    const stoppedStatus = await page.evaluate(async()=>({
      host:await (await fetch('/api/garden/workspace-status')).json(),
      control:await (await fetch('/api/ade/status')).json()}));
    assert.equal(stoppedStatus.host.state,'STOPPED');
    assert.equal(stoppedStatus.control.state,'STOPPED');
    assert.equal(stoppedStatus.control.last_stop.state,'CLEAN');
    assert(stoppedStatus.control.last_stop.child_exited && stoppedStatus.control.last_stop.listener_closed);
    assert.equal(stoppedStatus.control.child.workspace_url,status.child.workspace_url);
    await page.locator('#workspace-frame').waitFor({state:'detached',timeout:15000});
    await noFalseHint();
    const refusalAfterStop=await leaseRefused();
    await second.close();
    console.log(JSON.stringify({refusalWhileRunning,refusalAfterStop,real_integration:'PASS',races:cases.length,iframe:status.url,false_unavailable:0,page_errors:errors}));
  } finally {
    closing = true;
    if (release) release();
    await browser.close();
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


def test_real_garden_backend_frames_and_preserves_workspace(tmp_path, monkeypatch):
    from fastapi import FastAPI
    import uvicorn
    from cairn import garden, workspace_host
    from cairn.vault import Vault

    from browser_tools import browser_tools
    node, package, browser = browser_tools()
    monkeypatch.setenv('HOME',str(tmp_path))
    monkeypatch.setenv('USERPROFILE',str(tmp_path))
    monkeypatch.setenv('CAIRN_WORKSPACE_MODE','everyday')
    (tmp_path/'.cairn').mkdir()
    project=tmp_path/'project'; project.mkdir()
    vault=Vault(db_path=tmp_path/'.cairn/cairn.db')
    sock=socket.socket(); sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    assert port != 7331
    app=FastAPI(); app.state.garden_origin='http://127.0.0.1:'+str(port)
    garden.register_garden(app,vault,lambda:'synthetic-garden-integration')
    endpoint=next(r.endpoint for r in app.routes if getattr(r,'path','')=='/api/garden/workspace-status')
    adapter=inspect.getclosurevars(endpoint).nonlocals['workspace_adapter']
    assert adapter is not None
    backend=adapter.controller.backend
    assert isinstance(backend, backend.bundle_loader.load('m2d_entry').Backend)
    assert workspace_host.status(adapter,app.state.garden_origin)=={'state':'STOPPED'}
    backend.everyday_setup.save({'workspace_paths':[str(project)],'consent':{'version':1,'accepted':True}})
    sock2=socket.socket(); sock2.bind(('127.0.0.1',0)); port2=sock2.getsockname()[1]
    app2=FastAPI(); app2.state.garden_origin='http://127.0.0.1:'+str(port2)
    garden.register_garden(app2,vault,lambda:'synthetic-second-garden')
    endpoint2=next(r.endpoint for r in app2.routes if getattr(r,'path','')=='/api/garden/workspace-status')
    adapter2=inspect.getclosurevars(endpoint2).nonlocals['workspace_adapter']
    backend2=adapter2.controller.backend
    # Bound fixture HTTP connection drain after Chromium closes; the real
    # controller lifespan still runs and must release the owner lease below.
    server2=uvicorn.Server(uvicorn.Config(app2,log_level='error',access_log=False,timeout_graceful_shutdown=5))
    thread2=threading.Thread(target=lambda:server2.run(sockets=[sock2]),daemon=True); thread2.start()
    server=uvicorn.Server(uvicorn.Config(app,log_level='error',access_log=False,timeout_graceful_shutdown=5))
    thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True); thread.start()
    try:
        deadline=time.monotonic()+10
        while not (server.started and server2.started) and thread.is_alive() and thread2.is_alive() and time.monotonic()<deadline: time.sleep(.02)
        assert server.started and server2.started
        result=subprocess.run([node,'-e',BROWSER,str(package),str(browser),
            'http://127.0.0.1:'+str(port),'http://127.0.0.1:'+str(port2)],capture_output=True,timeout=120)
        output=(result.stdout+result.stderr).decode('utf-8',errors='replace')
        assert result.returncode==0,output
        print(output)
        # Stopping Workspace did not release the lease. Garden shutdown does.
        assert backend.lease is not None and backend2.lease is None
        server.should_exit=True; thread.join(45)
        assert not thread.is_alive() and backend.lease is None
        offer=adapter2.controller.preview()
        started=adapter2.controller.confirm({k:offer[k] for k in ('generation','nonce')})
        assert started['state']=='RUNNING'
        assert adapter2.controller.stop()['last_stop']['state']=='CLEAN'
    finally:
        server.should_exit=True; thread.join(45)
        server2.should_exit=True; thread2.join(45)
        backend.close_owner(); backend2.close_owner(); sock.close(); sock2.close(); vault.conn.close()
        assert not thread2.is_alive()
        assert not thread.is_alive()
