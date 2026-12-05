"""Real Garden -> controller -> bundled Backend -> iframe, with no model sends.

The browser's canonical Garden origin is forwarded to an ephemeral isolated
HTTP server. Responses are never fabricated or rewritten; only transport is
redirected so the owner's running Garden on port 7331 stays untouched.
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
    await page.route('http://127.0.0.1:7331/**', async route => {
      try {
      const request = route.request(), url = new URL(request.url());
      const response = await route.fetch({url:process.argv[3]+url.pathname+url.search,
        headers:{...request.headers(),host:'127.0.0.1:7331'}});
      if (url.pathname === holdPath) {
        holdPath = null;
        await new Promise(resolve => { release=resolve; entered(); });
      }
      await route.fulfill({response});
      } catch (error) { if (!closing) throw error; }
    });
    await page.goto('http://127.0.0.1:7331/garden');
    await page.getByRole('button',{name:'skip',exact:true}).click();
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
    console.log(JSON.stringify({real_integration:'PASS',races:cases.length,iframe:status.url,false_unavailable:0,page_errors:errors}));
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
    app=FastAPI(); app.state.garden_origin='http://127.0.0.1:7331'
    garden.register_garden(app,vault,lambda:'synthetic-garden-integration')
    endpoint=next(r.endpoint for r in app.routes if getattr(r,'path','')=='/api/garden/workspace-status')
    adapter=inspect.getclosurevars(endpoint).nonlocals['workspace_adapter']
    assert adapter is not None
    backend=adapter.controller.backend
    assert isinstance(backend, backend.bundle_loader.load('m2d_entry').Backend)
    assert workspace_host.status(adapter,app.state.garden_origin)=={'state':'STOPPED'}
    backend.everyday_setup.save({'workspace_paths':[str(project)],'consent':{'version':1,'accepted':True}})
    sock=socket.socket(); sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(app,log_level='error',access_log=False))
    thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True); thread.start()
    try:
        deadline=time.monotonic()+10
        while not server.started and thread.is_alive() and time.monotonic()<deadline: time.sleep(.02)
        assert server.started
        result=subprocess.run([node,'-e',BROWSER,str(package),str(browser),
            'http://127.0.0.1:'+str(port)],capture_output=True,timeout=120)
        output=(result.stdout+result.stderr).decode('utf-8',errors='replace')
        assert result.returncode==0,output
        print(output)
    finally:
        server.should_exit=True; thread.join(45)
        backend.close_owner(); sock.close(); vault.conn.close()
        assert not thread.is_alive()
