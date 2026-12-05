"""Explicitly started, stoppable maintenance worker; never a dispatch authority."""
import threading
import sqlite3
from maintenance_runtime import WorkBudget, Held, is_transient


class Worker:
    def __init__(self, app):
        self.app=app
        self.stop_event=threading.Event()
        self.lock=threading.Lock()
        self.lifecycle=threading.Lock()
        self.thread=None
        self.recovery_done=False
        self.export_done=False
        self.status={'state':'NOT_STARTED'}
        self.failures=0

    def tick(self):
        if self.stop_event.is_set():return False
        if not self.lock.acquire(blocking=False):
            self.status={'state':'HELD','reason':'Maintenance already running','retryable':True,
                         'consecutive_failures':self.failures}
            return False
        try:
            self.app.check_config_identity()
            if getattr(self.app.maintenance,'guard',None) is not None:self.app.maintenance.preflight('schedule')
            self.app.maintenance.require('schedule')
            export=getattr(self.app,'export_recovery',None)
            if export is not None and not self.export_done:
                result=export.step()
                if result['restart_required']:
                    self.app.restart_required='Recovered configuration requires a newly admitted runtime.'
                    self.app.dispatch_enabled=False
                    raise Held(self.app.restart_required)
                self.export_done=True
            if not self.recovery_done:
                result=self.app.maintenance_step()
                self.recovery_done=self.app.maintenance.recovery_complete()
            native=getattr(self.app,'native_reader',None)
            native_result=native.step() if native is not None and self.recovery_done else None
            expiry=getattr(self.app,'expire_transfers',None)
            if expiry is not None:expiry()
            capture=getattr(self.app,'capture_maintenance',None)
            if capture is not None and self.recovery_done:capture.step()
            replies=getattr(self.app,'reply_capture',None)
            if replies is not None and self.recovery_done:replies.step()
            if getattr(self.app,'dispatch_enabled',False) and self.recovery_done:
                if self.app.maintenance.admit('dispatch') is True:self.app.dispatch_pending()
                else:self.app.dispatch_enabled=False
            if getattr(self.app,'dispatch_enabled',False):
                self.app.problems={name:self.app.source_problem(member) for name,member in self.app.members.items()}
            self.app.maintain_snapshot(admit=lambda:self.app.maintenance.require('publication'))
            self.failures=0
            self.status={'state':'RUNNING','recovery_complete':self.recovery_done,
                         'dispatch':'ADMITTED' if getattr(self.app,'dispatch_enabled',False) else 'DISABLED','native_reconcile':native_result or {'state':'NOT_RUN'}}
            return True
        except Exception as exc:
            transient=is_transient(exc)
            if not transient:self.app._snapshot_boundary.invalidate()
            self.failures+=1
            self.status={'state':'HELD','reason':type(exc).__name__,
                         'retryable':transient,'consecutive_failures':self.failures,
                         'attention_required':self.failures>=3,
                         'detail':'Maintenance repeatedly failed; check the held reason.' if self.failures>=3 else 'Maintenance is held for this cycle.'}
            return False
        finally:self.lock.release()

    def start(self):
        with self.lifecycle:
            self.app.maintenance.require('schedule')
            if self.thread is not None:
                raise ValueError('Worker cannot restart; create a newly admitted runtime.')
            if self.stop_event.is_set():raise ValueError('Worker is closed.')
            self.thread=threading.Thread(target=self._run,daemon=True,name='ADE-maintenance')
            self.thread.start()

    def _run(self):
        while not self.stop_event.is_set():
            if not self.tick():
                if not self.status.get('retryable'):
                    self.stop_event.set();break
            self.stop_event.wait(min(10.0,2.0*min(self.failures+1,5)))

    def close(self):
        with self.lifecycle:
            self.stop_event.set()
            thread=self.thread
        if thread is not None:
            thread.join(35.0)
            if thread.is_alive():raise RuntimeError('Maintenance did not stop within its budget.')
        if not self.lock.acquire(timeout=2.0):raise RuntimeError('Maintenance tick did not stop within its budget.')
        self.lock.release()
        self.app._snapshot_boundary.invalidate()
        self.status={'state':'STOPPED'}

    def snapshot(self):return dict(self.status)
