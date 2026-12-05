"""One-process bounded runtime lifecycle. No grant is created from CLI flags.

The trusted caller constructs Boundary only from the pinned v5 packet. The
assembled source is loaded before reservation; any live grant is consumed once.
No Garden/Brain workspace binding, follower, context monitor or autostart changes.
"""
from pathlib import Path
import sys,threading,time
from owner_admission import require
from runtime_bridge import prepare_runtime,runtime_factory

def run(boundary,reservation,server,*,wall=time.time,monotonic=time.monotonic):
    launch=dict(boundary.scope.launch)
    require(server._ADE_ASSEMBLY.manifest_path==Path(launch['manifest']).resolve(),'Wrong loaded assembly.')
    require(server._ADE_ASSEMBLY.manifest_sha==dict(boundary.scope.package)[launch['manifest']],'Loaded assembly is outside the approved scope.')
    prepare,factory=prepare_runtime,runtime_factory
    from fixed_trial import Boundary as FixedBoundary
    if type(boundary) is FixedBoundary:
        from fixed_trial import prepare_runtime as prepare, runtime_factory as factory
    lease=prepare(boundary,reservation,wall=wall,monotonic=monotonic)
    done=threading.Event();watcher=None
    def ready(http,info):
        nonlocal watcher
        require(info['url']=='http://127.0.0.1:'+str(launch['port'])+'/','Runtime listener differs from disclosure.')
        def watch():
            while not done.wait(.25):
                try:
                    stop=not lease('startup') or Path(launch['stop_file']).exists()
                    control=getattr(boundary,'control',None)
                    if control is not None and not stop:stop=not control.poll()
                except Exception:
                    stop=True
                if stop:
                    lease.revoke();http.shutdown();return
        watcher=threading.Thread(target=watch,daemon=True,name='ADE-trial-deadline');watcher.start()
    argv=sys.argv
    try:
        sys.argv=['serve.py','--port',str(launch['port']),'--messaging-config',str(boundary.config),'--embed-parent','http://127.0.0.1:7331']
        server.main(runtime_factory=factory(boundary,lease),on_ready=ready,disable_context=True)
    finally:
        lease.revoke();done.set();sys.argv=argv
        if watcher is not None:watcher.join(2)
