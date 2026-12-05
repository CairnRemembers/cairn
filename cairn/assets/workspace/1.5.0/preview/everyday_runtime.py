"""Everyday child lifecycle. No launcher, grant issuance or automatic restart.

The trusted entry supplies an already reserved Messaging and bound listener.
Child closure is local evidence only: the parent must prove process exit and
port closure before creating the unique durable terminal receipt.
"""
import threading
import time
import math
import sqlite3

from maintenance_runtime import Held, is_transient
from live_prefix import LiveSourceDefer
from everyday_timing import Timings
from claude_watch import finite, NOT_LISTENING


def recover_local(app, *, seconds=2.0, max_steps=16):
    """Called only after confirmed preview and reservation, before activation.

    Startup intent recovery records uncertainty; it never resubmits native work.
    Existing capture intents are audited by the admitted capture worker. Legacy
    transfer/configuration recovery is outside M1 and must not run implicitly.
    Hot-journal recovery needs a separate recovery-only controller path, then a
    new preview; callers must refuse it before constructing Messaging until
    the trusted backend has completed that separate recovery-only path.
    """
    if type(max_steps) is not int or not 1 <= max_steps <= 16 or not 0 < seconds <= 2:
        raise Held("Invalid local recovery bound.")
    if app.everyday.phase != "STARTING":
        raise Held("Recovery is only admitted during explicit startup.")
    app.maintenance.preflight("recover_intents")
    start = time.monotonic()
    for _ in range(max_steps):
        if time.monotonic() - start >= seconds:
            break
        result = app.maintenance_step()
        if app.maintenance.recovery_complete():
            return {"state": "LOCAL_RECOVERY_COMPLETE", "result": result,
                    "native_resubmissions": 0, "capture_audit_pending": True}
    raise Held("Local recovery needs attention; sending was not started.")


class Worker:
    """Single explicitly started worker. Stop and faults never spawn a successor."""
    def __init__(self, app, *, interval=2.0, clock=time.monotonic):
        if not 0 < interval <= 10:
            raise Held("Invalid maintenance interval.")
        self.app = app
        self.lifecycle = app.everyday
        self.clock, self.interval = clock, interval
        self.timings = Timings(clock)
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.lock = threading.Lock()
        self.control = threading.RLock()
        self.thread = None
        self.started = False
        self.deadline = None
        self.failures = 0
        self.defers = 0
        self.fault = None
        self.status = {"state": "NOT_STARTED", "retryable": False}
        self._claude_watch = None

    def sample_claude_watch(self):
        """Admitted worker I/O only; lease evidence is never send authority."""
        sampled=self.clock();checked=time.time();expires=checked;state='NOT_LISTENING'
        if not finite(sampled) or not finite(checked):
            with self.control:self._claude_watch=None
            return
        transport=getattr(self.app,'claude_transport',None)
        if transport is not None:
            try:
                value=transport.readiness()
                if type(value) is not dict:raise ValueError('Invalid readiness advisory.')
                at,end=value.get('checked_at_unix'),value.get('expires_at_unix')
                if (value.get('ready') is True and value.get('state') in
                        ('LISTENING','BUSY','AWAITING_RECONCILIATION') and finite(at)
                        and finite(end) and checked<=at<=time.time() and 0<end-at<=10):
                    checked,expires,state=at,end,value['state']
            except (OSError,ValueError,TypeError,KeyError):
                pass  # No exception body or native/helper metadata is published.
        with self.control:
            self._claude_watch=(sampled,{'schema':'ade-claude-watch-status/1',
                'state':state,'ready':state!='NOT_LISTENING','advisory':True,
                'checked_at_unix':checked,'expires_at_unix':expires,
                'detail':NOT_LISTENING if state=='NOT_LISTENING' else ''})

    def claude_watch_status(self):
        """Copy cached advisory only; expiry, Stop and clock faults fail closed."""
        with self.control:
            cached=self._claude_watch
            value=dict(cached[1]) if cached else {'schema':'ade-claude-watch-status/1',
                'checked_at_unix':None,'expires_at_unix':None,'advisory':True}
            age=self.clock()-cached[0] if cached else None
            wall=time.time()
            fresh=(cached is not None and finite(age) and 0<=age<10
                and finite(wall) and value['checked_at_unix']<=wall
                and wall-value['checked_at_unix']<10
                and self.lifecycle.phase=='RUNNING' and not self.stop_event.is_set()
                and self.fault is None)
            if value.get('ready') and fresh:fresh=wall<value['expires_at_unix']
            value['stale']=not fresh
            if not fresh:value.update(ready=False,state='NOT_LISTENING',detail=NOT_LISTENING)
            return value

    def fail(self, exc):
        """Latch only safe metadata in memory, before any fallible publication."""
        with self.control:
            if self.fault is None:
                fault = {'state': 'HELD', 'retryable': False, 'attention_required': True,
                         'detail': 'Paused: the workspace could not update its state. Stop, then Review Start to inspect.'}
                if isinstance(exc, sqlite3.Error):
                    code = getattr(exc, 'sqlite_errorcode', None)
                    if type(code) is int and 0 <= code <= 65535:
                        fault['sqlite_errorcode'] = code
                        # Derive an allowlisted name from the numeric code, never exception text.
                        names = {sqlite3.SQLITE_FULL:'SQLITE_FULL', sqlite3.SQLITE_IOERR:'SQLITE_IOERR',
                                 sqlite3.SQLITE_CORRUPT:'SQLITE_CORRUPT', sqlite3.SQLITE_NOTADB:'SQLITE_NOTADB',
                                 sqlite3.SQLITE_READONLY:'SQLITE_READONLY', sqlite3.SQLITE_NOMEM:'SQLITE_NOMEM',
                                 sqlite3.SQLITE_CANTOPEN:'SQLITE_CANTOPEN', sqlite3.SQLITE_CONSTRAINT:'SQLITE_CONSTRAINT'}
                        fault['sqlite_errorname'] = names.get(code & 255, 'SQLITE_ERROR')
                        fault['detail'] = 'Paused: the message store could not be updated. Stop, then Review Start to inspect.'
                self.fault = fault
            self.status = dict(self.fault)
            self.app.dispatch_enabled = False
            try:self.lifecycle.fail(self.fault['detail'])
            finally:
                self.stop_event.set()
                self.wake_event.set()
        self.app._snapshot_boundary.invalidate()

    def tick(self):
        if self.stop_event.is_set() or self.lifecycle.phase != "RUNNING":
            return False
        if not self.lock.acquire(blocking=False):
            return False
        try:
            self.timings.call("guard", self.app.check_config_identity)
            self.app.maintenance.preflight("schedule")
            if not self.app.maintenance.recovery_complete():
                raise Held("Disclosed startup recovery is incomplete.")
            native = self.timings.call("native_read", self.app.native_reader.step)
            if self.stop_event.is_set() or self.lifecycle.phase != "RUNNING":
                return False
            capture = getattr(self.app, "capture_maintenance", None)
            if capture is not None:
                self.lifecycle.preflight("capture")
                # A crossed capture effect may still finish its receipt while
                # draining. New capture intents are refused by Lifecycle.
                with self.lifecycle.operation("capture"):
                    self.timings.call("owner_capture", capture.step)
            if self.stop_event.is_set() or self.lifecycle.phase != "RUNNING":
                return False
            replies = getattr(self.app, "reply_capture", None)
            if replies is not None:
                self.timings.call("reply_capture", replies.step)
            if self.stop_event.is_set() or self.lifecycle.phase != "RUNNING":
                return False
            if getattr(self.app, "dispatch_enabled", False):
                self.timings.call("dispatch", self.app.dispatch_pending)  # owns its native lifecycle ticket
            hybrid = getattr(self.app, 'hybrid', None)
            if hybrid is not None and self.lifecycle.phase == 'RUNNING' and not self.stop_event.is_set():
                self.timings.call('slot_capture', hybrid.reconcile_pending)
                if getattr(self.app, 'dispatch_enabled', False):
                    self.timings.call('slot_schedule', hybrid.schedule)
            if self.lifecycle.phase != "RUNNING":
                return False
            self.app.problems = {"codex": self.app.source_problem(self.app.members["codex"]),
                                 "claude": "Everyday M1 sends to the fixed Codex chat only."}
            if getattr(self.app,'request_v2',False):
                self.app.problems['claude']=self.app.source_problem(self.app.members['claude'])
                self.sample_claude_watch()
            self.timings.call("publication", self.app.maintain_snapshot,
                              admit=lambda: self.app.maintenance.require("publication"))
            with self.control:
                if self.fault is not None:return False
                self.failures = 0
                self.defers = 0
                self.status = {"state": "RUNNING", "retryable": False,
                               "recovery_complete": True, "native_reconcile": native}
            return True
        except Exception as exc:
            if self.lifecycle.phase != "RUNNING" or self.stop_event.is_set():
                return False
            if isinstance(exc,LiveSourceDefer):
                with self.control:
                    self.defers += 1
                    self.status={'state':'RUNNING','retryable':True,
                                 'attention_required':self.defers>=3}
                return False
            transient = is_transient(exc)
            with self.control:
                self.defers = 0
                self.failures += 1
                self.status = {"state": "HELD", "reason": type(exc).__name__,
                               "retryable": transient, "consecutive_failures": self.failures,
                               "attention_required": self.failures >= 3}
            if not transient:
                self.fail(exc)
            return False
        finally:
            self.lock.release()

    def start(self):
        with self.control:
            if self.started or self.stop_event.is_set() or self.lifecycle.phase != "RUNNING":
                raise Held("This maintenance worker cannot be started or restarted.")
            self.app.maintenance.preflight("schedule")
            self.started = True
            self.thread = threading.Thread(target=self._run, daemon=True, name="ADE-everyday-maintenance")
            self.thread.start()

    def notify_saved(self):
        """A durable save only wakes the existing worker; it never dispatches."""
        with self.control:
            if not self.stop_event.is_set() and self.lifecycle.phase == "RUNNING":
                self.wake_event.set()

    def _run(self):
        while not self.stop_event.is_set() and self.lifecycle.phase == "RUNNING":
            # Clear before reading durable work. A save during tick survives
            # into wait; a save before clear is already visible to this tick.
            self.wake_event.clear()
            self.tick()
            if self.stop_event.is_set():
                break
            self.wake_event.wait(min(10.0, self.interval * (1 if self.defers else max(1,self.failures))))

    def request_stop(self, *, deadline):
        """One shared deadline comes from the owning runtime's first Stop."""
        with self.control:
            now = self.clock()
            if type(deadline) not in (int,float) or not math.isfinite(deadline) or deadline > now + 40:
                raise Held("Invalid shared shutdown deadline.")
            self.deadline = deadline if self.deadline is None else min(self.deadline, deadline)
            self.stop_event.set()
            self.wake_event.set()

        hybrid = getattr(self.app, 'hybrid', None)
        if hybrid is not None: hybrid.stop()

    def close(self):
        # Compatible with Messaging.close; runtime sets the common deadline
        # first. A fallback can only shorten the original lifecycle budget.
        with self.control:
            self.stop_event.set()
            self.wake_event.set()
            if self.deadline is None:
                self.deadline = min(self.clock() + 40, self.lifecycle._deadline or self.clock() + 40)
            thread = self.thread
            deadline = self.deadline
        if thread is not None:
            thread.join(max(0, deadline - self.clock()))
            if thread.is_alive():
                self.lifecycle.fail("Maintenance did not drain before the deadline.")
                raise Held("Maintenance did not drain before the deadline.")
        if not self.lock.acquire(timeout=max(0, deadline - self.clock())):
            self.lifecycle.fail("An admitted maintenance operation did not drain.")
            raise Held("An admitted maintenance operation did not drain.")
        self.lock.release()
        hybrid = getattr(self.app, 'hybrid', None)
        if hybrid is not None: hybrid.drain(deadline)
        with self.control:
            self.status = {"state": "STOPPED", "retryable": False}

    def snapshot(self):
        with self.control:
            value={**(self.fault or self.status), "timing": self.timings.snapshot()}
            if getattr(self.app,'request_v2',False):value['claude_watch']=self.claude_watch_status()
            return value


class Runtime:
    """Explicit child coordination with one monotonic deadline, at most 40s.

    prepare() does disclosed local recovery and capture initialization, without
    native dispatch. start() is called only after the controller's handshake.
    No HTTP field can construct this object, issue authority or start it.
    """
    def __init__(self, app, server, *, clock=time.monotonic):
        from everyday_control import Lifecycle
        if (type(getattr(app,'everyday',None)) is not Lifecycle
                or app.everyday.phase!='STARTING'
                or type(getattr(app,'maintenance_worker',None)) is not Worker
                or getattr(server,'messaging',None) is not app):
            raise Held('A reserved everyday child and owned listener are required.')
        self.app,self.server,self.lifecycle=app,server,app.everyday
        self.clock=clock
        self.lock=threading.RLock()
        self.stopping=threading.Event()
        self.thread=None
        self.prepared=self.started=False
        self.result=None
        self.errors=[]
        self.server.everyday_health = self.health

    def health(self):
        """No SQLite, publication, config checks, recovery or external effects."""
        worker = self.app.maintenance_worker.snapshot()
        phase = self.lifecycle.phase
        healthy = phase == 'RUNNING' and self.app.maintenance_worker.fault is None and not self.stopping.is_set()
        if healthy and self.lifecycle.fence is not None:
            try:self.lifecycle.fence.check()
            except ValueError:healthy=False
        value = {'schema':'ade-everyday-health/1','boot':self.lifecycle.boot_id,
                 'state':'RUNNING' if healthy else 'UNCLEAN', 'phase':phase,
                 'detail':'' if healthy else worker.get('detail') or
                    'Paused: the workspace needs attention. Stop, then Review Start to inspect.'}
        for key in ('sqlite_errorcode','sqlite_errorname'):
            if key in worker:value[key]=worker[key]
        return value

    def prepare(self):
        with self.lock:
            if self.prepared or self.started or self.stopping.is_set():
                raise Held('This child cannot be prepared again.')
            try:
                recovery=recover_local(self.app)
                hybrid = getattr(self.app, 'hybrid', None)
                if hybrid is not None:
                    recovery['slot_unknown_intents'] = hybrid.recover_intents()
                self.lifecycle.activate()
                self.app.configure_effects(capture=True,dispatch=False)
                self.app.maintain_snapshot(admit=lambda:self.app.maintenance.require('publication'))
            except BaseException as exc:
                self.errors.append(type(exc).__name__)
                self.lifecycle.fail('Child preparation failed.')
                raise
            self.prepared=True
            return {'schema':'ade-everyday-child-ready/1','boot':self.lifecycle.boot_id,
                    'setup_sha256':self.lifecycle.setup_sha256,'recovery':recovery,
                    'dispatch_enabled':False}

    def start(self):
        with self.lock:
            if not self.prepared or self.started or self.stopping.is_set():
                raise Held('This child cannot be started or restarted.')
            try:
                self.lifecycle.preflight('enable_dispatch')
                # prepare() may already be RUNNING locally. Only this explicit
                # parent ACTIVATE boundary may publish a live Claude control.
                with self.lifecycle.effect_boundary():
                    if self.lifecycle.fence is not None:self.lifecycle.fence.check()
                    transport=getattr(self.app,'claude_transport',None)
                    if transport is not None:
                        from claude_watch_io import Transport
                        fence=self.lifecycle.fence
                        if (type(transport) is not Transport or fence is None
                                or (transport.fence.key,transport.fence.boot)!=(fence.key,fence.boot)):
                            raise Held('Claude transport differs from the reserved lifecycle.')
                        transport.activate()
                        self.app.claude_delivery=transport.publish
                        self.app.claude_handoff=transport.handoff
                    hybrid=getattr(self.app,'hybrid',None)
                    if hybrid is not None and hasattr(hybrid,'helpers'):hybrid.helpers.activate()
                    self.app.configure_effects(dispatch=True)
                self.started=True
                # handle_request has a short listener timeout; close never invokes
                # BaseServer.shutdown(), which can block forever before its loop.
                self.server.timeout=.1
                self.thread=threading.Thread(target=self._serve,name='ADE-everyday-http',daemon=True)
                self.thread.start()
                self.app.maintenance_worker.start()
            except BaseException as exc:
                self.errors.append(type(exc).__name__)
                self.request_stop('Maintenance startup failed.')
                raise

    def _serve(self):
        try:
            while not self.stopping.is_set():
                # On a held lifecycle keep the independent read-only health view
                # responsive. Lifecycle guards still refuse saves and dispatch.
                self.server.handle_request()
        except Exception as exc:
            self.errors.append(type(exc).__name__)
            self.lifecycle.fail('The local listener failed.')
            self.stopping.set()

    def request_stop(self, reason='Owner clicked Stop.', *, deadline=None):
        with self.lock:
            now=self.clock()
            if deadline is not None and (type(deadline) not in (int,float)
                    or not math.isfinite(deadline) or deadline>now+40):
                raise Held('Invalid parent shutdown deadline.')
            self.lifecycle.stop(reason)
            # A previous fault may already be UNCLEAN with no Stop deadline.
            # The cleanup deadline cannot subsequently be extended.
            if not hasattr(self,'deadline'):
                self.deadline=self.lifecycle._deadline or now+40
            if deadline is not None:self.deadline=min(self.deadline,deadline)
            with self.lifecycle._condition:
                if self.lifecycle._deadline is not None:
                    self.lifecycle._deadline=min(self.lifecycle._deadline,self.deadline)
            self.stopping.set()
            self.app.dispatch_enabled=False
            self.app.maintenance_worker.request_stop(deadline=self.deadline)
            return self.deadline

    def _summary(self):
        # After requests and maintenance drain, capture bounded durable cursors.
        with self.app.connection() as db,self.app.maintenance.bounded(db):
            db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN')
            states=dict(db.execute('SELECT state,count(*) FROM deliveries GROUP BY state'))
            counts={name:db.execute('SELECT count(*) FROM '+name).fetchone()[0]
                    for name in ('messages','events','observations','everyday_refusals')}
            cursors=[dict(row) for row in db.execute(
                'SELECT task,cursor FROM maintenance_progress ORDER BY task LIMIT 129')]
            if len(cursors)>128:raise Held('Shutdown cursors exceed their receipt bound.')
            result = {'counts':counts,'deliveries':states,'cursors':cursors,
                    'remaining':sum(n for state,n in states.items()
                                    if state not in ('REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE'))}
            if getattr(self.app, 'hybrid', None) is not None:
                slot_states = dict(db.execute('SELECT e.state,count(*) FROM slot_events e WHERE e.id='
                    '(SELECT max(id) FROM slot_events WHERE message_id=e.message_id AND slot_id=e.slot_id) GROUP BY e.state'))
                result['slot_deliveries'] = slot_states
                result['remaining'] += sum(n for state,n in slot_states.items()
                    if state not in ('REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE'))
            return result

    def close(self, reason='Owner clicked Stop.', *, deadline=None):
        with self.lock:
            if self.result is not None:return self.result
            health=self.health()
            deadline=self.request_stop(reason,deadline=deadline)
            local_clean=False
            summary={}
            try:
                if self.thread is not None:
                    self.thread.join(max(0,deadline-self.clock()))
                    if self.thread.is_alive():raise Held('The local listener did not stop.')
                if not self.server.close_requests(deadline):
                    raise Held('An HTTP request did not drain.')
                self.app.maintenance_worker.close()
                if self.lifecycle.phase!='DRAINING' or not self.lifecycle.wait_for_operations():
                    raise Held('An admitted operation did not drain cleanly.')
                summary=self._summary()
                self.app.close()
                if self.errors:raise Held('A runtime exception prevents a clean receipt.')
                self.lifecycle.closed(listener=True,workers=True)
                local_clean=self.lifecycle.finish()
            except Exception as exc:
                self.errors.append(type(exc).__name__)
                self.lifecycle.fail('Local shutdown could not be verified.')
                # Do not release the outbox lock behind an undrained operation.
                # The parent must end the contained process, retain UNCLEAN.
                try:self.server.server_close()
                except Exception:pass
            self.result={'schema':'ade-everyday-child-stop/1','boot':self.lifecycle.boot_id,
                         'setup_sha256':self.lifecycle.setup_sha256,'local_clean':local_clean,
                         'parent_exit_proven':False,'port_closed_proven':False,
                         'phase':self.lifecycle.phase,'summary':summary,'errors':list(self.errors),'health':health}
            return self.result


class PracticeRuntime:
    """A separate install-gate Start/Stop path, with no messaging capability.

    The sealed entry verifies the installed package and receives the parent's
    explicit practice handshake BEFORE construction. It supplies the sealed
    bounded HTTP server and request boundary classes, never browser values.
    This class receives NO config, grant, recipient, native adapter or writer.
    No Messaging/Lifecycle/Worker is constructed; even retained SAVED messages
    cannot dispatch because the outbox is never opened. Only the listener is
    exercised. This is a practice check, not everyday-session qualification.
    Parent containment and original-handle exit/port proof remain mandatory.
    """
    def __init__(self, server_type, boundary_type, *, boot, package_sha256,
                 clock=time.monotonic):
        import re
        import secrets
        from http.server import BaseHTTPRequestHandler
        if (not isinstance(boot,str) or not re.fullmatch('[0-9a-f]{32}',boot)
                or not isinstance(package_sha256,str)
                or not re.fullmatch('[0-9a-f]{64}',package_sha256)):
            raise Held('A sealed practice reservation is required.')
        self.boot,self.package_sha256,self.clock=boot,package_sha256,clock
        self.stopping=threading.Event()
        self.lock=threading.RLock()
        self.started=False
        self.prepared=False
        self.thread=None
        self.deadline=None
        self.result=None
        self.errors=[]
        boundary=boundary_type('http://127.0.0.1:56306',secrets.token_urlsafe(32))
        owner=self
        class Handler(BaseHTTPRequestHandler):
            protocol_version='HTTP/1.0'
            def log_message(self,*args):
                pass
            def respond(self,raw,mime,status):
                self.close_connection=True
                self.send_response(status)
                self.send_header('Content-Type',mime)
                self.send_header('Content-Length',str(len(raw)))
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.send_header('Content-Security-Policy',"default-src 'none'; frame-ancestors 'none'")
                self.end_headers()
                self.wfile.write(raw)
            def do_GET(self):
                try:
                    boundary.check(self,write=False)
                except Exception:
                    self.respond(b'Local practice requests only.','text/plain; charset=utf-8',403)
                    return
                if owner.stopping.is_set():
                    self.respond(b'Practice is stopping.','text/plain; charset=utf-8',503)
                elif self.path=='/':
                    self.respond(b'<!doctype html><html lang="en"><meta charset="utf-8">'
                        b'<title>Practice workspace</title><main><h1>Practice workspace</h1>'
                        b'<p>Nothing can be sent from this run.</p>'
                        b'<p>Use Stop in the dashboard to finish the check.</p></main></html>',
                        'text/html; charset=utf-8',200)
                elif self.path=='/api/practice/status':
                    import json
                    self.respond(json.dumps(owner.snapshot()).encode(),'application/json',200)
                else:
                    self.respond(b'This is a practice run; messages are unavailable.',
                                 'text/plain; charset=utf-8',403)
            def refuse(self):
                # Do not read any submitted body or call a generic adapter.
                self.respond(b'Practice cannot save, capture or send messages.',
                             'text/plain; charset=utf-8',403)
            do_POST=do_PUT=do_PATCH=do_DELETE=do_OPTIONS=do_HEAD=refuse
        # Same fixed ADE port and bounded server implementation. No port/host
        # option and no attach-to-existing-listener behavior.
        self.server=server_type(('127.0.0.1',56306),Handler)
        self.server.messaging=None
        self.server.practice_mode=True
        self.server.timeout=.1

    def snapshot(self):
        return {'schema':'ade-practice-status/1','boot':self.boot,
                'state':'STOPPING' if self.stopping.is_set() else 'RUNNING' if self.started else 'READY',
                'mode':'practice','message_store_opened':False,'dispatch_enabled':False,
                'capture_enabled':False,'new_messages_allowed':False}

    def prepare(self):
        with self.lock:
            if self.prepared or self.started or self.stopping.is_set():
                raise Held('This practice cannot be prepared again.')
            self.prepared=True
            return {'schema':'ade-practice-child-ready/1','boot':self.boot,
                    'package_sha256':self.package_sha256,'dispatch_enabled':False,
                    'message_store_opened':False,'capture_enabled':False}

    def start(self):
        with self.lock:
            if not self.prepared or self.started or self.stopping.is_set():
                raise Held('This practice cannot start again.')
            self.started=True
            self.thread=threading.Thread(target=self._serve,name='ADE-practice-http',daemon=True)
            try:
                self.thread.start()
            except BaseException as exc:
                self.errors.append(type(exc).__name__)
                self.stopping.set()
                raise

    def _serve(self):
        try:
            while not self.stopping.is_set():
                self.server.handle_request()
        except Exception as exc:
            self.errors.append(type(exc).__name__)
            self.stopping.set()

    def close(self, *, deadline):
        with self.lock:
            if self.result is not None:
                return self.result
            now=self.clock()
            if type(deadline) not in (int,float) or not math.isfinite(deadline) or deadline>now+40:
                raise Held('Invalid parent practice shutdown deadline.')
            self.deadline=deadline if self.deadline is None else min(self.deadline,deadline)
            self.stopping.set()
            clean=False
            try:
                if self.thread is not None:
                    self.thread.join(max(0,self.deadline-self.clock()))
                    if self.thread.is_alive():
                        raise Held('The practice listener did not stop.')
                clean=(self.server.close_requests(self.deadline) and not self.errors
                       and self.clock()<self.deadline)
            except Exception as exc:
                self.errors.append(type(exc).__name__)
            finally:
                self.server.server_close()
            self.result={'schema':'ade-practice-child-stop/1','boot':self.boot,
                'package_sha256':self.package_sha256,'mode':'practice','local_clean':clean,
                'parent_exit_proven':False,'port_closed_proven':False,
                'message_store_opened':False,'dispatch_enabled':False,'capture_enabled':False,
                'errors':list(self.errors)}
            return self.result
