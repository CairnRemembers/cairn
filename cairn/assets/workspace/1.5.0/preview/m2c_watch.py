"""Boot-scoped linked native helpers, created by explicit startup/slot saves.

No native process is launched. The native chat runs the displayed exact command;
leases and successful paired native output remain separate evidence.
"""
from contextlib import closing
from pathlib import Path
import shlex
import sqlite3
import threading
import re
import hashlib

import platform_api as host
import claude_watch as watch
from claude_watch_io import Transport
from m2c_admission import need, identifier, digest


def command(seal, setup, boot, binding):
    need(setup.value['schema']=='ade-everyday-setup/3' and re.fullmatch('[0-9a-f]{32}',boot))
    identifier(binding['binding_id'])
    need(binding.get('provider') in ('claude','gemini')
         and binding.get('kind')==binding['provider']+'_file_inbox')
    return [seal.python.as_posix(),'-X','utf8','-I','-B','-S',
        (seal.root/'preview/everyday_entry.py').as_posix(),'--slot-watch',boot,
        setup.sha256,seal.sha256,seal.package['FREEZE-v1.json'],binding['binding_id'],digest(binding)]


def native_command(binding, argv):
    if binding['provider']=='gemini':
        need(type(argv) is list and argv and all(type(a) is str and a and not any(c in a for c in '\x00\n\r') for a in argv))
        return '& '+' '.join("'"+a.replace("'","''")+"'" for a in argv)
    return shlex.join(argv)


def transport(seal,setup,boot,binding,guard):
    argv=command(seal,setup,boot,binding);argv[0]=host.normalize_path(seal.python)
    expected=watch.scope(setup.sha256,boot,binding,seal.package['preview/everyday_entry.py'])
    return Transport(seal.data_root,binding,expected,guard=guard,helper_image=seal.python,
                     helper_command_sha256=host.token(argv))


class Helpers:
    image_capable=True

    def __init__(self,seal,setup,catalog,config,lifecycle):
        self.seal,self.setup,self.catalog,self.config,self.lifecycle=seal,setup,catalog,config,lifecycle
        self.boot=lifecycle.boot_id;self.transports={};self.lock=threading.RLock();self.active=False

    def guard(self,binding):
        self.lifecycle.preflight('native_capture_audit')
        need(self.catalog.verify_binding(binding), 'Linked native identity changed.')

    def sync(self):
        """Explicit startup or successful owner slot POST only; never a GET."""
        need(self.active, 'Linked helpers have not been activated.')
        with self.lock:
            for item in self.config.read()['slots']:
                if item['provider'] not in ('claude','gemini') or item['mode']!='link_existing':continue
                key=item['binding_id']
                if key in self.transports:continue
                need(len(self.transports)<200, 'Linked helper count exceeds configuration bound.')
                binding=self.catalog.binding(key,item['provider'])
                current=transport(self.seal,self.setup,self.boot,binding,lambda b=binding:self.guard(b))
                try:
                    with self.lifecycle.effect_boundary():
                        self.lifecycle.preflight('save_commit')
                        current.activate()
                except BaseException:
                    current.fence.close();raise
                self.transports[key]=current

    def activate(self):
        need(not self.active and self.lifecycle.phase=='RUNNING', 'Linked helpers cannot restart.')
        self.active=True;self.sync()

    def selected(self,binding):
        with self.lock:current=self.transports.get(binding['binding_id'])
        need(current is not None and current.binding==binding, 'Linked helper is not activated. Review Start.', 'unavailable',409)
        self.guard(binding)
        return current

    def check(self,binding):
        current=self.selected(binding)
        need(current.readiness()['ready'], 'Linked chat is not listening. Arm its displayed helper.', 'unavailable',409)
        if binding['provider']=='gemini':
            import gemini_adapter as adapter
            with adapter.snapshot(binding) as raw:
                records=adapter.registrations(raw,native_command(binding,command(self.seal,self.setup,self.boot,binding)))
                need(records,'The native helper invocation is unproved.','unavailable',409)
                # A completed/background result cannot prove a currently pending
                # foreground invocation. Readiness must be tied to the last row.
                need(adapter.rows(raw)[-1]['step_index']==records[-1]['step_index'],
                     'Gemini foreground invocation is no longer pending.','unavailable',409)
            return
        from m2c_claude_source import helper_invoked
        import native_snapshot
        snap=native_snapshot.read_complete(Path(binding['transcript']),Path(self.setup.value['reviewer']['projects']))
        need(helper_invoked(snap.raw,binding,shlex.join(command(self.seal,self.setup,self.boot,binding))),
             'The native helper invocation is unproved.', 'unavailable',409)
        native_snapshot.recheck(snap)

    def deliver(self,binding,mid,envelope,*,effect_boundary):
        self.check(binding)
        with effect_boundary():
            return self.selected(binding).publish(binding,mid,envelope)

    def status(self,item):
        if item['provider'] not in ('claude','gemini') or item['mode']!='link_existing':return None
        binding=self.catalog.binding(item['binding_id'],item['provider'])
        current=self.selected(binding)
        state=current.readiness()
        if state['ready']:
            try:self.check(binding)
            except (OSError,ValueError):state={**state,'ready':False,'state':'INVOCATION_UNVERIFIED'}
        return {**state, 'arm_prompt':watch.arm_prompt(binding,
                command(self.seal,self.setup,self.boot,binding))}

    def capture_command(self,binding,mid,envelope):
        """Reconstruct the emission's boot, including a retained previous boot.

        The immutable journal pins the setup, helper and binding. Current boot
        readiness is not required to reconcile a previously emitted reply.
        """
        identifier(mid)
        path=Path(binding['inbox']).parent.parent/'linked-watch'/binding['binding_id']/'journal.sqlite3'
        if not path.exists():return None
        host.plain(path);need(path.stat().st_size<=20<<20, 'Helper journal exceeds bound.')
        for suffix in ('-journal','-wal','-shm'):
            extra=Path(str(path)+suffix)
            if extra.exists():
                host.plain(extra);need(extra.stat().st_size==0,'Helper journal needs stopped recovery.')
        with host.pinned_file(path,shared_write=True),closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.05)) as db:
            db.execute('PRAGMA query_only=ON')
            from claude_watch_io import check_journal
            check_journal(db)
            row=db.execute('SELECT body,sha256 FROM watch_intents WHERE native_id=? AND message_id=?',
                           (binding['native_id'],mid)).fetchone()
        if row is None:return None
        need(hashlib.sha256(row[0].encode()).hexdigest()==row[1],
             'No verified helper emission intent.')
        intent=watch.strict(row[0]);scope=intent['scope']
        need(scope==watch.scope(self.setup.sha256,scope['boot'],binding,self.seal.package['preview/everyday_entry.py'])
             and intent['message_id']==mid and intent['envelope_sha256']==hashlib.sha256(envelope.encode()).hexdigest(),
             'Helper emission scope changed.')
        return native_command(binding,command(self.seal,self.setup,scope['boot'],binding))

    def close(self):
        with self.lock:
            for current in self.transports.values():current.fence.close()
