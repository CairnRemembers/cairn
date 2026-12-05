"""Confined A2 transport adapter; constructed only by trusted admitted runtime.

No process launcher, setup grant or native receipt writer. Creation/activation
is explicit. The operator invokes one helper separately. Runtime and helper use
the same Windows gate for Stop, publication and one-shot output. A dead runtime,
stale boot, changed pin, source or parent Stop request disables that gate.
"""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import threading
import uuid

import claude_watch as watch
import platform_api as win

def need(value, code):
    if not value:raise watch.Held(code)
JOURNAL_BYTES=20<<20


def raw(value):return watch.encoded(value).encode('utf-8')


def schema(db):
    return dict(db.execute("SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))


def check_journal(db):
    with closing(sqlite3.connect(':memory:')) as expected:
        expected.executescript(watch.JOURNAL_SCHEMA)
        need(schema(db)==schema(expected),'WATCH_JOURNAL_SCHEMA_CHANGED')
    need(db.execute('PRAGMA quick_check(1)').fetchone()==('ok',),'WATCH_JOURNAL_CORRUPT')
    need(db.execute('SELECT count(*) FROM watch_intents').fetchone()[0]<=watch.JOURNAL_LIMIT,
         'WATCH_JOURNAL_LIMIT_REVIEW_REQUIRED')


class Transport:
    def __init__(self, data_root, binding, expected, *, guard, helper_image, helper_command_sha256, everyday=False):
        """Arguments come from Setup/Bindings, never HTTP or a loose config file.

        helper_command_sha256 hashes CommandLineToArgvW's exact full vector,
        normalizing only argv[0]'s case. Includes boot/setup and sealed helper
        command flags. The helper verifies its own process before any output.
        guard must recheck the installed seal, operator identity and authority.
        """
        need(callable(guard),'WATCH_TRUSTED_GUARD_REQUIRED')
        self.root=win.watch_plain(data_root)
        self.everyday = everyday
        self.binding=watch.strict(raw(binding));self.scope=watch.strict(raw(expected))
        need(watch.scope(expected['setup_sha256'],expected['boot'],binding,
                         expected['helper_sha256'])==expected,'WATCH_SCOPE_CHANGED')
        self.base=self.root/'messaging-state';self.inbox=self.base/'claude-inbox'
        self.home=self.base/'claude-watch';self.store=self.base/'messages.sqlite3'
        if binding.get('provider') in ('claude','gemini'):
            key=binding['binding_id']
            self.inbox=self.base/'linked-inboxes'/key
            self.home=self.base/'linked-watch'/key
        if everyday:
            need(binding.get('provider') == 'claude', 'WATCH_EVERYDAY_PROVIDER_INVALID')
            self.base = self.root/'inboxes'
            self.inbox = self.base/'claude'/binding['binding_id']
            self.home = self.root/'linked-watch'/binding['binding_id']
            self.store = self.root/'everyday.sqlite3'
        need(str(self.inbox)==binding['inbox'],'WATCH_INBOX_OUTSIDE_DATA_ROOT')
        self.journal_path=self.home/'journal.sqlite3';self.control=self.home/'control.json'
        self.lease_path=self.home/'lease.json'
        self.parent_stop=self.root/'sessions'/expected['boot']/'stop-request.json'
        self.guard=guard;self.helper_image=win.watch_plain(helper_image)
        self.image_sha256=win.file_sha(self.helper_image)
        need(isinstance(helper_command_sha256,str) and watch.HEX.fullmatch(helper_command_sha256),
             'WATCH_HELPER_COMMAND_REQUIRED')
        self.command_sha256=helper_command_sha256
        key=[win.normalize_path(self.root),binding['native_id']]
        self.fence=win.EffectFence(self.root,expected['boot'])
        self.lock=self.fence.lock;self.singleton_lock=win.Mutex(['singleton',*key])
        self.runtime_process=None

    def _value(self,path,limit=8192):return watch.strict(win.read(path,limit))

    def _write(self,path,value, *, replace=False):
        """Atomic control publication or immutable inbox write; failures retained."""
        path=Path(path);data=raw(value) if not isinstance(value,bytes) else value
        need(path.parent in (self.home,self.inbox) and len(data)<=65536,'WATCH_WRITE_BOUND')
        with win.directory(path.parent):
            if path.exists():win.watch_plain(path)
            staged=path.with_name(path.name+'.'+uuid.uuid4().hex+'.part')
            with staged.open('xb') as stream:
                need(stream.write(data)==len(data),'WATCH_SHORT_WRITE')
                stream.flush();os.fsync(stream.fileno())
            if replace:os.replace(staged,path)  # Only explicit mutable control/lease.
            else:os.rename(staged,path)  # Windows refuses an existing target.
            need(win.read(path,65536)==data,'WATCH_PUBLICATION_CHANGED')

    def _journal_plain(self):
        win.watch_plain(self.journal_path)
        need(self.journal_path.stat().st_size<=JOURNAL_BYTES,'WATCH_JOURNAL_SIZE_REVIEW_REQUIRED')
        for suffix in ('-journal','-wal','-shm'):
            extra=Path(str(self.journal_path)+suffix)
            if extra.exists():
                win.watch_plain(extra)
                need(extra.stat().st_size==0,'WATCH_JOURNAL_RECOVERY_REVIEW_REQUIRED')

    def activate(self):
        """Called once after explicit runtime activation, with a verified guard.

        Creates only approved data directories/journal. Refuses a surviving
        helper or live runtime; never adopts another boot's process or queue.
        """
        self.guard()  # Bounded retry never sleeps under the effect lock.
        with self.lock.held(milliseconds=1000):
            self.fence.check()
            need(self.runtime_process is None,'WATCH_RUNTIME_ALREADY_ACTIVATED')
            need(not self.singleton_lock.occupied(),'WATCH_PREVIOUS_HELPER_STILL_ACTIVE')
            with win.directory(self.root):
                self.base.mkdir(exist_ok=True)
                with win.directory(self.base):
                    if self.binding.get('provider') in ('claude','gemini'):
                        for path in (self.home.parent,self.inbox.parent):
                            path.mkdir(exist_ok=True);win.watch_plain(path)
                    self.home.mkdir(exist_ok=True);self.inbox.mkdir(exist_ok=True)
            with win.directory(self.home):
                if self.control.exists():
                    old=self._value(self.control)
                    need(old.get('scope',{}).get('boot')!=self.scope['boot'],'WATCH_BOOT_ALREADY_USED')
                    need(old.get('state')=='STOPPED' or not win.matches(old.get('runtime_process')),
                         'WATCH_PREVIOUS_RUNTIME_STILL_ACTIVE')
                need(not self.parent_stop.exists(),'WATCH_PARENT_STOPPED')
                if not self.journal_path.exists():
                    with self.journal_path.open('xb') as stream:stream.flush();os.fsync(stream.fileno())
                    with closing(sqlite3.connect(self.journal_path)) as db:
                        db.execute('PRAGMA synchronous=FULL');db.executescript(watch.JOURNAL_SCHEMA)
                self._journal_plain()
                with closing(sqlite3.connect(self.journal_path.as_uri()+'?mode=ro',uri=True)) as db:
                    check_journal(db)
                self.runtime_process=win.process(os.getpid())
                self._write(self.control,{'schema':'ade-claude-runtime/1','scope':self.scope,
                    'runtime_process':self.runtime_process,'state':'RUNNING'},replace=True)

    def _running(self):
        self.fence.check()
        state=self._value(self.control)
        need(set(state)=={'schema','scope','runtime_process','state'}
             and state['schema']=='ade-claude-runtime/1' and state['scope']==self.scope
             and state['state']=='RUNNING' and win.matches(state['runtime_process']),
             'WATCH_RUNTIME_NOT_RUNNING')
        need(not self.parent_stop.exists(),'WATCH_PARENT_STOPPED')
        return state

    @contextmanager
    def gate(self, *, retry_busy=False):
        self.fence.check()
        self.guard()  # Retry outside the lock; Stop/boot/process checked again inside.
        with self.lock.held(milliseconds=1000,retry_busy=retry_busy),win.directory(self.home),win.directory(self.inbox):
            self._running()
            yield

    def stop(self, change_phase=lambda:None):
        """Serialize the lifecycle transition with publication and frame output.

        Runtime calls this before completing Stop/fault. It does not kill or
        renew the helper; its next gate rejects STOPPED, and clears readiness.
        """
        with self.lock.held(milliseconds=1000):
            self.fence.stop()
            try:
                if self.runtime_process is not None and self.control.exists():
                    state=self._value(self.control)
                    need(state.get('scope')==self.scope,'WATCH_STOP_SCOPE_CHANGED')
                    need(self.runtime_process is not None and state.get('runtime_process')==self.runtime_process,
                         'WATCH_STOP_OWNER_CHANGED')
                    self._write(self.control,{**state,'state':'STOPPED'},replace=True)
            finally:change_phase()

    def _publication(self,binding,message_id,envelope):
        need(binding==self.binding and isinstance(message_id,str) and watch.MID.fullmatch(message_id),
             'WATCH_PUBLICATION_IDENTITY_CHANGED')
        need(isinstance(envelope,str) and len(envelope.encode())<=32768
             and win.command_bytes(envelope)<=56000,'WATCH_ENVELOPE_BOUND')
        provider=binding.get('provider','claude')
        need(provider in ('claude','gemini'),'WATCH_PROVIDER_INVALID')
        data=json.dumps({'schema':'ade-'+provider+'-inbox/1','id':message_id,'envelope':envelope},
                        ensure_ascii=False,sort_keys=True,
                        **({'separators':(',',':')} if binding.get('provider') in ('claude','gemini') else {})).encode()
        need(len(data)<=65536,'WATCH_INBOX_BOUND')
        return data

    def _publish_locked(self,message_id,envelope,data):
        # Caller owns the effect gate. Never run a guard/retry inside this primitive.
        self._running()
        delivery=self.read_delivery()
        need(delivery is not None and delivery['message_id']==message_id
             and delivery['state']=='DISPATCH_INTENT' and delivery['envelope']==envelope,
             'WATCH_SAVED_DISPATCH_INTENT_REQUIRED')
        path=self.inbox/(message_id+'.json')
        repeat=path.exists()
        if repeat:need(win.read(path,65536)==data,'WATCH_INBOX_CONFLICT')
        else:self._write(path,data)
        return 'QUEUED',{'inbox_file':path.name,'sha256':hashlib.sha256(data).hexdigest(),'repeat':repeat}

    def publish(self,binding,message_id,envelope):
        data=self._publication(binding,message_id,envelope)
        with self.gate():
            return self._publish_locked(message_id,envelope,data)

    @contextmanager
    def handoff(self,binding,message_id,envelope):
        """Sender owns app mutex, then this gate, across intent/inbox/receipt.

        The yielded one-use publisher is confined to this thread and scope.
        Intent and receipt use separate committed SQLite transactions; neither
        may span inbox I/O. Expensive guard runs at gate entry, before its lock.
        """
        data=self._publication(binding,message_id,envelope)
        with self.gate():
            delivery=self.read_delivery()
            need(delivery is not None and delivery['message_id']==message_id
                 and delivery['state']=='SAVED' and delivery['envelope']==envelope,
                 'WATCH_SAVED_HANDOFF_REQUIRED')
            thread=threading.get_ident();active=True;used=False
            def publish():
                nonlocal used
                need(active and not used and threading.get_ident()==thread,
                     'WATCH_HANDOFF_SCOPE_CHANGED')
                used=True
                return self._publish_locked(message_id,envelope,data)
            try:yield publish
            finally:active=False

    def read_delivery(self):
        # No hot-journal recovery or message-store write capability in the helper.
        with win.pinned_file(self.store,shared_write=True),closing(sqlite3.connect(
                self.store.as_uri()+'?mode=ro',uri=True,timeout=.05)) as db:
            db.execute('PRAGMA query_only=ON');end=time.monotonic()+.25
            db.set_progress_handler(lambda:int(time.monotonic()>end),1000)
            delivery = watch.pending(db,self.binding)
            # Everyday commits intent and queue acknowledgement separately.
            # The helper must not emit or fail in that short publication gap.
            if self.everyday and delivery and delivery['state'] == 'DISPATCH_INTENT': return None
            return delivery

    def read_inbox(self,message_id):
        need(isinstance(message_id,str) and watch.MID.fullmatch(message_id),'WATCH_BAD_MESSAGE_ID')
        return win.read(self.inbox/(message_id+'.json'),65536)

    @contextmanager
    def journal_connection(self):
        # Journal.record uses closing(), so this context is adapted below.
        with win.directory(self.home):
            self._journal_plain()
            with win.pinned_file(self.journal_path,shared_write=True):
                db=sqlite3.connect(self.journal_path.as_uri()+'?mode=rw',uri=True,timeout=.05)
                try:
                    db.execute('PRAGMA recursive_triggers=ON');check_journal(db)
                    yield db
                finally:db.close()

    def journal(self):
        owner=self
        class Connection:
            def __init__(self):
                self.context=owner.journal_connection();self.db=self.context.__enter__()
            def __getattr__(self,name):return getattr(self.db,name)
            def close(self):self.context.__exit__(None,None,None)
        return watch.Journal(Connection)

    def process_matches(self,lease):
        try:
            p=win.process(lease['pid'])
            return (p['created']==lease['created'] and p['image_sha256']==self.image_sha256
                and p['image_path_sha256']==win.token(win.normalize_path(self.helper_image))
                and p['command_sha256']==self.command_sha256)
        except (OSError,ValueError,TypeError,KeyError):return False

    def readiness(self,now=None):
        checked=time.time() if now is None else now
        try:
            with self.gate():
                # A slow source audit/gate wait may let the helper renew its
                # lease. Compare against the time of this locked observation.
                if now is None: checked = time.time()
                lease=self._value(self.lease_path)
                good=watch.ready(lease,self.scope,now=checked,
                    process_matches=self.process_matches,singleton_owned=self.singleton_lock.occupied)
                return {'ready':good,'state':lease['state'] if good else 'NOT_LISTENING',
                        'detail':'' if good else watch.NOT_LISTENING,
                        'checked_at_unix':checked,'expires_at_unix':lease['expires'] if good else checked}
        except (OSError,ValueError,TypeError,KeyError):
            return {'ready':False,'state':'NOT_LISTENING','detail':watch.NOT_LISTENING,
                    'checked_at_unix':checked,'expires_at_unix':checked}

    def one_shot(self,*,emit,deadline=None):
        me=win.process(os.getpid())
        need(self.process_matches({'pid':me['pid'],'created':me['created']}),'WATCH_HELPER_PROCESS_CHANGED')
        need(deadline is None or (watch.finite(deadline) and time.time()<deadline<=time.time()+1800),
             'WATCH_DEADLINE_BOUND')
        instance=watch.OneShot(self.scope,pid=me['pid'],created=me['created'],gate=lambda:self.gate(retry_busy=True),
            singleton=lambda:self.singleton_lock.held(abandoned_ok=True),read_delivery=self.read_delivery,
            read_inbox=self.read_inbox,journal=self.journal(),
            publish_lease=lambda value:self._write(self.lease_path,value,replace=True),emit=emit)
        return instance.run(deadline=deadline)
