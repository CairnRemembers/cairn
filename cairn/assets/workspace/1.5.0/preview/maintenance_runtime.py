"""Explicit, bounded maintenance. No timers, native transport, or implicit retry.

Admission is supplied by the owning integration; this module cannot grant it.
Only database-local work belongs in atomic_step. External effects need a durable
intent and a separate receipt audit, and are deliberately not accepted here.
"""
from contextlib import contextmanager
import json
import math
import sqlite3
import threading
import time
import uuid
from live_prefix import LiveSourceDefer


class Held(ValueError):
    pass


class WorkBudget(Held):
    """Transient bounded-work exhaustion, safe to retry after rollback."""
    pass


def is_transient(exc):
    code=getattr(exc,'sqlite_errorcode',0) or 0
    return isinstance(exc,(WorkBudget,LiveSourceDefer)) or (isinstance(exc,sqlite3.OperationalError) and (code & 255) in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED))


class Maintenance:
    def __init__(self, connection, admit, *, clock=time.monotonic, boot_id=None, guard=None):
        """admit MUST be pure in-memory logic: no I/O, locks or database access.

        It runs within write transactions. Its result is checked against a 50ms
        deadline; an invalid/slow callback holds work, never grants authority.
        boot_id may be reused only by a replacement object in the SAME process
        holding the SAME owner lock. A new process must have a fresh boot id.
        """
        if not callable(admit):
            raise Held('Explicit maintenance admission is required.')
        self.connection, self.admit, self.clock = connection, admit, clock
        self.guard=guard
        self.lock = threading.Lock()
        self.boot_id=boot_id or uuid.uuid4().hex
        if not isinstance(self.boot_id,str) or len(self.boot_id)!=32 or any(ch not in '0123456789abcdef' for ch in self.boot_id):
            raise Held('Invalid maintenance boot identity.')

    def require(self, effect):
        before=self.clock()
        accepted=self.admit(effect)
        if not math.isfinite(before) or not 0 <= self.clock()-before < 0.05:
            raise Held('Admission callback exceeded its in-memory budget.')
        if accepted is not True:
            raise Held('Maintenance admission refused: ' + effect)
        return True

    def preflight(self,effect):
        # I/O-capable source/seat check, ONLY outside write transactions.
        # A hop between this check and an external effect remains a race.
        if not callable(self.guard):raise Held('Trusted external-effect boundary is required.')
        self.guard(effect)
        self.require(effect)

    @contextmanager
    def bounded(self, c):
        start = self.clock()
        if not math.isfinite(start):
            raise Held('Maintenance clock unavailable.')
        steps = 0
        def progress():
            nonlocal steps
            steps += 100
            elapsed = self.clock() - start
            return int(steps >= 100000 or not 0 <= elapsed < 0.25)
        c.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1048576)
        c.execute('PRAGMA busy_timeout=50')
        c.execute('PRAGMA cache_size=-1024')
        c.execute('PRAGMA mmap_size=0')
        c.set_progress_handler(progress, 100)
        try:
            yield
            if not 0 <= self.clock() - start < 0.25:
                raise WorkBudget('Maintenance time budget exhausted.')
        except sqlite3.OperationalError as exc:
            if getattr(exc,'sqlite_errorcode',None)==sqlite3.SQLITE_INTERRUPT:
                raise WorkBudget('Maintenance SQL budget exhausted.') from exc
            raise
        finally:
            c.set_progress_handler(None, 0)

    def initialize(self):
        self.require('maintenance_schema')
        with self.connection() as c, self.bounded(c):
            c.execute('BEGIN IMMEDIATE')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_progress '
                      '(task TEXT PRIMARY KEY, cursor INTEGER NOT NULL, detail TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_boot '
                      '(boot TEXT PRIMARY KEY, recovery_complete INTEGER NOT NULL)')
            c.execute('INSERT OR IGNORE INTO maintenance_boot VALUES(?,0)',(self.boot_id,))
            self.require('maintenance_schema')

    def atomic_step(self, task, step):
        """One transaction: effect, cursor and admission recheck commit together.

        step must use ONLY the supplied connection; it must not perform filesystem
        or native effects. A failure rolls back progress and the local effect.
        """
        if task not in ('recover_intents','expire_transfers'):
            raise Held('Unreviewed maintenance task.')
        if not self.lock.acquire(blocking=False):
            raise Held('Maintenance is already running.')
        try:
            self.require(task)
            with self.connection() as c, self.bounded(c):
                c.execute('BEGIN IMMEDIATE')
                key=task+':'+self.boot_id
                row = c.execute('SELECT cursor FROM maintenance_progress WHERE task=?', (key,)).fetchone()
                cursor = row[0] if row else 0
                new_cursor, detail = step(c, cursor)
                if type(new_cursor) is not int or new_cursor < cursor:
                    raise Held('Invalid maintenance progress.')
                raw = json.dumps(detail, allow_nan=False, separators=(',', ':'))
                if len(raw.encode('utf-8')) > 4096:
                    raise Held('Maintenance receipt exceeds limit.')
                c.execute('INSERT INTO maintenance_progress VALUES(?,?,?) '
                          'ON CONFLICT(task) DO UPDATE SET cursor=excluded.cursor,detail=excluded.detail',
                          (key, new_cursor, raw))
                self.require(task)
                return detail
        finally:
            self.lock.release()

    def recover_intents(self, transition):
        """Never resend an intent left by a stopped process. At most 16 per step.

        The owner's exclusive process lock must remain held. State transitions
        themselves advance progress; rowid cannot be a cursor for mutable states.
        Recovery completes durably for this boot before dispatch may be admitted.
        SAVED/QUEUED are untouched. Completed boot recovery never runs again.
        """
        def step(c, cursor):
            boot=c.execute('SELECT recovery_complete FROM maintenance_boot WHERE boot=?',(self.boot_id,)).fetchone()
            if boot is None:raise Held('Maintenance boot was not initialized.')
            if boot[0]:return cursor, {'changed':0,'more_possible':False,'dispatch':'DISABLED'}
            rows = c.execute("SELECT rowid,message_id,recipient FROM deliveries "
                             "WHERE state='DISPATCH_INTENT' ORDER BY rowid LIMIT 16").fetchall()
            for position, mid, recipient in rows:
                self.require('recover_intents')
                transition(c, mid, recipient, 'DELIVERY_UNKNOWN',
                           {'reason':'Server stopped after intent; no automatic resend.'})
                cursor += 1
            if len(rows)<16:
                c.execute('UPDATE maintenance_boot SET recovery_complete=1 WHERE boot=?',(self.boot_id,))
            return cursor, {'changed':len(rows), 'more_possible':len(rows)==16,
                            'dispatch':'DISABLED'}
        return self.atomic_step('recover_intents', step)

    def recovery_complete(self):
        with self.connection() as c, self.bounded(c):
            row=c.execute('SELECT recovery_complete FROM maintenance_boot WHERE boot=?',(self.boot_id,)).fetchone()
            return bool(row and row[0])


def bounded_json(path, max_bytes=65536):
    with path.open('rb') as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise Held('Configuration exceeds limit.')
    return json.loads(raw.decode('utf-8-sig'))
