"""Everyday lifecycle policy. Internal integration supplies the verified setup guard.

This module grants nothing from an HTTP field, JSON record or CLI flag. It has
no process launcher, vault connection or automatic restart. All clocks are
monotonic. Stop blocks new operations before waiting for admitted operations.
"""
from contextlib import contextmanager, nullcontext
import math
import threading
import time
import uuid


class Refused(ValueError):
    pass


_STARTUP = frozenset(("startup", "maintenance_schema", "publication",
                     "config_export_audit", "recover_intents"))
_RUNNING = _STARTUP | frozenset((
    "schedule", "native_reconcile", "native_receipt_audit",
    "enable_capture", "capture", "capture_intent", "capture_write",
    "capture_receipt", "capture_open", "capture_audit", "native_capture_audit",
    "enable_dispatch", "dispatch", "dispatch_intent", "native_dispatch"))
_DRAIN = {
    "save": frozenset(("save_commit", "publication")),
    "native": frozenset(("dispatch_receipt", "publication")),
    "capture": frozenset(("capture_write", "capture_receipt", "capture_audit",
                          "capture_open", "publication")),
}
# Transfers/config exports remain unsupported in M1. Recovery that needs a new
# configuration must stop and return to a new preview/setup admission.


class Lifecycle:
    def __init__(self, guard, *, clock=time.monotonic, drain_seconds=40.0, fence=None):
        if not callable(guard):
            raise Refused("A verified setup boundary is required.")
        if not isinstance(drain_seconds, (int, float)) or not 0 < drain_seconds <= 40:
            raise Refused("Invalid shutdown budget.")
        self.guard = guard
        self.fence = fence  # Trusted constructor only; never config or HTTP.
        self.clock = clock
        self.drain_seconds = float(drain_seconds)
        self.boot_id = fence.boot if fence is not None else uuid.uuid4().hex
        self._condition = threading.Condition(threading.RLock())
        self._local = threading.local()
        self._active = {}
        self._phase = "STARTING"
        self._deadline = None
        self._reason = None
        self._last_clock = self._now()
        self._listener_closed = False
        self._workers_closed = False

    def _now(self):
        now = self.clock()
        if not isinstance(now, (int, float)) or not math.isfinite(now):
            raise Refused("The shutdown clock is unavailable.")
        return now

    @property
    def phase(self):
        with self._condition:
            return self._phase

    def _clock_valid(self):
        # Caller holds effect boundary BEFORE condition. Never reverse this order.
        try:now = self._now()
        except Refused:
            self._fail_locked("The shutdown clock is unavailable.")
            return False
        if now < self._last_clock:
            self._fail_locked("The monotonic clock moved backwards.")
            return False
        self._last_clock = now
        return self._deadline is None or now < self._deadline

    def admit(self, effect):
        """No files/SQL/guard I/O; Stop event and clock checked under the gate."""
        with self.effect_boundary(), self._condition:
            if not self._clock_valid():
                return False
            if self.fence is not None and self._phase in ('STARTING','RUNNING'):
                try:self.fence.check()
                except ValueError:return False
            if self._phase == "STARTING":
                return effect in _STARTUP
            if self._phase == "RUNNING":
                return effect in _RUNNING or effect in ("save", "save_commit",
                                                       "dispatch_receipt")
            if self._phase != "DRAINING":
                return False
            if effect == "publication":
                return True
            ticket = getattr(self._local, "ticket", None)
            kind = self._active.get(ticket)
            return effect in _DRAIN.get(kind, ())

    def preflight(self, effect):
        """I/O-capable trusted guard; call outside a write transaction."""
        self.guard(effect)
        if not self.admit(effect):
            raise Refused("The dashboard is stopping." if self.phase == "DRAINING"
                          else "The workspace is not admitted for this operation.")

    def check_fence(self, effect):
        """Final source-proof check, including already admitted drain receipts.

        Stop remains visible to every external helper. A thread holding a
        pre-Stop ticket may finish only its enumerated local continuation;
        this never resets the shared stop event or admits another native send.
        """
        with self.effect_boundary(), self._condition:
            if self._phase == 'DRAINING':
                if not self.admit(effect): raise Refused('The workspace is stopping.')
            elif self.fence is not None:
                self.fence.check()

    def activate(self):
        # The owning runtime verifies setup + preview and completes disclosed
        # recovery BEFORE it calls activate. The guard rechecks those facts.
        self.guard("start")
        with self.effect_boundary(), self._condition:
            if self.fence is not None:self.fence.check()
            if self._phase != "STARTING":
                raise Refused("This runtime cannot be started again.")
            if not self._clock_valid():
                raise Refused("The runtime clock is unavailable.")
            self._phase = "RUNNING"

    @contextmanager
    def operation(self, kind):
        """Track one admitted operation so Stop cannot discard its receipt.

        The native ticket must be acquired BEFORE committing dispatch intent.
        If Stop wins the race, no new intent or external call is allowed.
        """
        if kind not in _DRAIN:
            raise Refused("Unknown operation.")
        with self.effect_boundary(), self._condition:
            if self._phase != "RUNNING" or not self._clock_valid():
                raise Refused("The dashboard is stopping.")
            if self.fence is not None:self.fence.check()
            if getattr(self._local, "ticket", None) is not None:
                raise Refused("Nested operations are not supported.")
            ticket = uuid.uuid4().hex
            self._active[ticket] = kind
            self._local.ticket = ticket
        try:
            yield ticket
        finally:
            with self._condition:
                self._active.pop(ticket, None)
                self._local.ticket = None
                self._condition.notify_all()

    def stop(self, reason="Owner clicked Stop."):
        with self.effect_boundary(), self._condition:
            if self._phase in ("STOPPED", "UNCLEAN", "DRAINING"):
                return self.snapshot()
            if not self._clock_valid():return self.snapshot()
            self._disable_effects()
            self._phase = "DRAINING"
            self._reason = str(reason)[:240]
            self._deadline = self._last_clock + self.drain_seconds
            self._condition.notify_all()
            return self.snapshot()

    def wait_for_operations(self):
        while True:
            with self.effect_boundary(), self._condition:
                if self._phase != "DRAINING":
                    raise Refused("Stop must be requested first.")
                if not self._clock_valid():
                    self._fail_locked("Shutdown reached its time limit.")
                    return False
                if not self._active:return True
                remaining=self._deadline-self._last_clock
            # Do not retain the process gate while waiting for ticket owners.
            with self._condition:
                if self._active:self._condition.wait(min(remaining,.25))

    def closed(self, *, listener=False, workers=False):
        with self._condition:
            if self._phase != "DRAINING":
                raise Refused("Closure proof is only accepted while stopping.")
            self._listener_closed |= listener is True
            self._workers_closed |= workers is True

    def finish(self):
        """Local closure evidence only; parent must also prove child/port exit."""
        with self.effect_boundary(), self._condition:
            if (self._phase != "DRAINING" or self._active
                    or not self._listener_closed or not self._workers_closed
                    or not self._clock_valid()):
                self._fail_locked("Clean shutdown could not be verified.")
                return False
            self._disable_effects()
            self._phase = "STOPPED"
            return True

    def fail(self, reason):
        with self.effect_boundary(), self._condition:
            self._fail_locked(reason)

    def effect_boundary(self):
        return self.fence.held() if self.fence is not None else nullcontext()

    def _disable_effects(self):
        if self.fence is not None:self.fence.stop()

    def _fail_locked(self, reason):
        self._disable_effects()
        self._phase = "UNCLEAN"
        self._reason = str(reason)[:240]
        self._condition.notify_all()

    def snapshot(self):
        with self._condition:
            return {"boot": self.boot_id, "phase": self._phase,
                    "active_operations": len(self._active),
                    "listener_closed": self._listener_closed,
                    "workers_closed": self._workers_closed,
                    "reason": self._reason}
