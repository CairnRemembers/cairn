"""Everyday opt-in local links. Discovery is read-only; no vault receipts claimed."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import shlex
import sqlite3
import sys
import threading
import time
import uuid
from urllib.parse import urlsplit, unquote

import platform_api as host
import native_snapshot
from m2c_admission import Catalog, need, identifier, protected_title, digest
from m2c_native_sources import rows, codex_final
from m2c_linked import CodexQueue, FileInbox
import m2c_claude_source as claude
import m2c_watch
import gemini_adapter
import gemini_capture_receipt
import claude_watch as watch
from claude_watch_io import Transport, check_journal


class LocalCatalog(Catalog):
    def __init__(self, saved, root, *, home=None, claude_roots=None, antigravity_root=None):
        self.saved, self.root = saved, Path(root)
        self.home = Path(home) if home is not None else host.home()
        self.claude_roots = claude_roots
        self.projects = self.home/'.claude/projects'
        self.antigravity_root = Path(antigravity_root) if antigravity_root is not None else self.home/'.gemini/antigravity'
        super().__init__({w['id']: w['path'] for w in saved['workspaces']}, {},
                         protected_ids=[], verify=self.verify_native, platform=host, allow_unavailable=True)
        self.lock = threading.RLock()
        self.audit = threading.local()

    def consume_source(self, path):
        size = host.plain(path).stat().st_size
        if getattr(self.audit, 'remaining', None) is not None:
            self.audit.remaining -= size
            need(self.audit.remaining >= 0, 'Native aggregate source bound exceeded.')

    def workspace(self, key):
        path = super().workspace(key)
        row = next(w for w in self.saved['workspaces'] if w['id'] == key)
        need([path.stat().st_dev, path.stat().st_ino] == row['identity'], 'Approved workspace changed.')
        return path

    def _workspace_for(self, value):
        path = host.plain(native_snapshot.native_local_path(value))
        need(path.is_dir(), 'Native workspace is not a directory.')
        available = {}
        for key in self.workspaces:
            try: available[key] = self.workspace(key)
            except (OSError, ValueError): pass
        keys = [k for k, directory in available.items() if directory == path]
        if keys:
            need(len(keys) == 1, 'Native workspace mapping is ambiguous.')
            return keys[0], path, None
        pointer = path / '.git'
        need(pointer.is_file(), 'Native chat has no plain worktree pointer.')
        forward, identity = self._git_pointer(pointer)
        match = re.fullmatch(r'gitdir:[ \t]*(.+?)[ \t]*', forward)
        need(match is not None, 'Native worktree pointer is invalid.')
        directory = self._pointer_path(match[1], path)
        slug = directory.name
        need(directory.is_dir() and re.fullmatch(r'[A-Za-z0-9._-]{1,80}', slug)
             and slug not in ('.', '..'), 'Native worktree identity is invalid.')
        keys = [k for k, project in available.items()
                if directory == project / '.git' / 'worktrees' / slug]
        need(len(keys) == 1, 'Native chat is outside approved workspaces.')
        reverse, reverse_identity = self._git_pointer(directory / 'gitdir')
        target = self._pointer_path(reverse, directory)
        need(target == host.plain(pointer) and
             (target.stat().st_dev, target.stat().st_ino) == identity,
             'Native worktree reverse pointer differs.')
        need(self._git_pointer(pointer) == (forward, identity), 'Native worktree pointer changed.')
        need(self._git_pointer(directory / 'gitdir') == (reverse, reverse_identity),
             'Native worktree reverse pointer changed.')
        return keys[0], self.workspace(keys[0]), slug

    @staticmethod
    def _git_pointer(path):
        with host.pinned_file(path) as stream:
            info = os.fstat(stream.fileno())
            need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= 4096,
                 'Native worktree pointer is not a bounded plain file.')
            raw = stream.read(4097)
            need(len(raw) == info.st_size, 'Native worktree pointer changed.')
        text = raw.decode('utf-8')
        lines = text.splitlines()
        need(len(lines) == 1 and lines[0].strip() and '\x00' not in text,
             'Native worktree pointer must be one line.')
        return lines[0], (info.st_dev, info.st_ino)

    @staticmethod
    def _pointer_path(value, base):
        path = Path(value)
        need(not path.drive or path.is_absolute(), 'Drive-relative worktree pointer refused.')
        path = path if path.is_absolute() else base / path
        # Check the original traversal before collapsing relative .. components.
        for part in (path, *path.parents):
            need(not host.is_link(part.lstat()), 'Linked worktree pointer refused.')
        return host.plain(native_snapshot.native_local_path(os.path.abspath(path)))

    @staticmethod
    def key(provider, native):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, 'cairn:linked:' + provider + ':' + native))

    def _codex_rows(self, native=None):
        path = host.plain(self.home/'.codex/state_5.sqlite')
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.1)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA query_only=ON')
            end = time.monotonic()+1
            db.set_progress_handler(lambda: int(time.monotonic()>end), 1000)
            sql = 'SELECT id,rollout_path,cwd,archived,creator_account_id,name,model,source,attached_thread_parent_id FROM threads'
            data = db.execute(sql + (' WHERE id=?' if native else ' ORDER BY updated_at DESC LIMIT 4097'),
                              (native,) if native else ()).fetchall()
            need(len(data) <= 4096, 'Native inventory exceeds its bound.')
            return [dict(r) for r in data]

    def _codex(self, native):
        identifier(native)
        data = self._codex_rows(native); need(len(data) == 1)
        row = data[0]
        need(row['archived'] == 0 and row['attached_thread_parent_id'] is None
             and row['source'] in ('vscode', 'cli') and type(row['creator_account_id']) is str
             and row['creator_account_id'], 'Native archive/account/parent metadata unavailable.')
        title = row['name']
        need(type(title) is str and 0 < len(title) <= 512 and title.strip() and not protected_title(title))
        wid, cwd, worktree = self._workspace_for(row['cwd'])
        native_cwd = native_snapshot.native_local_path(row['cwd'])
        path = native_snapshot.native_local_path(row['rollout_path'])
        root = self.home/'.codex/sessions'
        need(path.is_relative_to(root) and path.name.endswith('-'+native+'.jsonl'))
        self.consume_source(path)
        snap = native_snapshot.read_complete(path, root)
        first = rows(snap.raw)[0][1]; meta = first.get('payload', {})
        need(first.get('type') == 'session_meta' and meta.get('id') == native
             and meta.get('creator_account_id') == row['creator_account_id']
             and meta.get('source') == row['source'] and not meta.get('parent_thread_id')
             and native_snapshot.native_local_path(meta.get('cwd')) == native_cwd)
        native_snapshot.recheck(snap)
        need(self._codex_rows(native) == data, 'Native metadata changed during inspection.')
        found = host.find_cli('codex'); need(found is not None, 'Codex is unavailable.')
        argv = host.cli_argv(found); need(len(argv) == 1, 'Desktop linking requires its native Codex executable.')
        return {'provider':'codex', 'native_id':native, 'binding_id':self.key('codex',native),
            'kind':'codex_queue', 'title':title, 'model':row['model'] or '', 'cwd':str(cwd),
            'workspace_id':wid, 'transcript':str(path), 'executable':argv[0],
            **({'worktree':worktree} if worktree is not None else {}),
            'archived':False, 'protected':False, 'top_level':True, 'identity_verified':True, 'status':'READY'}

    def _claude_records(self):
        return claude.records(self.claude_roots if self.claude_roots is not None else host.claude_roots())

    def _claude(self, native, inventory=None):
        # Desktop metadata supplies archive, top-level and title proof. A loose
        # project JSONL alone never implies that a chat is eligible for linking.
        path, profile, meta = claude.target.one_record(native, inventory if inventory is not None else self._claude_records())
        cli = identifier(meta.get('cliSessionId'))
        need(meta.get('isArchived') is False and meta.get('lineageDetached') is True
             and type(meta.get('completedTurns')) is int and meta['completedTurns'] > 0)
        title = meta.get('title')
        need(type(title) is str and 0 < len(title) <= 512 and title.strip() and not protected_title(title))
        wid, cwd, worktree = self._workspace_for(meta.get('cwd'))
        native_cwd = native_snapshot.native_local_path(meta.get('cwd'))
        files = []
        for n, directory in enumerate(host.plain(self.projects).iterdir()):
            need(n < 4096, 'Claude inventory exceeds its bound.')
            directory = host.plain(directory)
            if directory.is_dir() and (directory/(cli+'.jsonl')).exists(): files.append(directory/(cli+'.jsonl'))
        need(len(files) == 1, 'Claude transcript is missing or ambiguous.')
        self.consume_source(files[0])
        snap = native_snapshot.read_complete(files[0], self.projects)
        own = [r for _,r,_ in rows(snap.raw) if r.get('type') in ('user','assistant') and not r.get('isSidechain')]
        need(own and all(r.get('sessionId') == cli and native_snapshot.native_local_path(r.get('cwd')) == native_cwd for r in own))
        claude.claude_compaction.verified(snap.raw, cli, str(native_cwd))
        native_snapshot.recheck(snap)
        need(claude.target.one_record(native, [(path,profile,native)]) == (path,profile,meta))
        key = self.key('claude', native)
        return {'provider':'claude', 'native_id':native, 'binding_id':key, 'kind':'claude_file_inbox',
            'transcript_session':cli, 'transcript':str(files[0]), 'app_profile':profile,
            'title':title, 'model':'', 'cwd':str(cwd), 'workspace_id':wid,
            **({'worktree':worktree} if worktree is not None else {}),
            'inbox':str(self.root/'inboxes/claude'/key), 'archived':False, 'protected':False,
            'top_level':True, 'identity_verified':True, 'status':'UNKNOWN'}

    def _gemini_rows(self, native=None):
        path = host.plain(self.antigravity_root/'conversation_summaries.db')
        need(path.stat().st_nlink == 1 and path.stat().st_size <= 32 << 20)
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.1)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA query_only=ON')
            end = time.monotonic()+1
            db.set_progress_handler(lambda: int(time.monotonic()>end), 1000)
            sql = ("SELECT conversation_id,title,workspace_uris FROM conversation_summaries s WHERE "
                "parent_conversation_id='' AND nesting_depth=0 AND killed=0 "
                "AND source='' AND app_data_dir='antigravity' AND battle_id='' AND winning_conversation_id='' "
                "AND status IN ('CASCADE_RUN_STATUS_IDLE','CASCADE_RUN_STATUS_RUNNING') "
                "AND NOT EXISTS (SELECT 1 FROM conversations_fts f WHERE f.conversation_id=s.conversation_id AND archived!=0)")
            data = db.execute(sql + (' AND conversation_id=?' if native else '') + ' LIMIT 4097',
                              (native,) if native else ()).fetchall()
            need(len(data) <= 4096, 'Native inventory exceeds its bound.')
            return [dict(r) for r in data]

    def _gemini_workspace(self, value):
        need(type(value) is str and 0 < len(value) <= 32768, 'Gemini workspace URIs are unavailable.')
        values = json.loads(value) if value.lstrip().startswith('[') else re.split(r'[\r\n,]+', value)
        need(type(values) is list and 1 <= len(values) <= 32)
        matched = set()
        for uri in values:
            need(type(uri) is str and uri.strip(), 'Empty workspace URI.')
            uri = uri.strip()
            need(not any(ord(c) < 32 for c in uri) and not re.search(r'%(?![0-9a-fA-F]{2})', uri))
            parsed = urlsplit(uri)
            need(parsed.scheme == 'file' and not parsed.netloc and not parsed.query and not parsed.fragment
                 and uri.startswith('file:///'), 'Only local file URIs are supported.')
            path = unquote(parsed.path, errors='strict')
            if re.match(r'^/[A-Za-z]:/', path): path = path[1].upper() + path[2:]
            matched.add(self._workspace_for(path))
        need(len(matched) == 1, 'Gemini workspace mapping is ambiguous.')
        return next(iter(matched))

    def _gemini(self, native):
        identifier(native)
        data = self._gemini_rows(native); need(len(data) == 1)
        row = data[0]; title = row['title']
        need(type(title) is str and 0 < len(title) <= 512 and title.strip() and not protected_title(title))
        wid, cwd, worktree = self._gemini_workspace(row['workspace_uris'])
        root = self.antigravity_root/'brain'
        path = root/native/'.system_generated/logs/transcript_full.jsonl'
        self.consume_source(path)
        snap = native_snapshot.read_complete(path, root)
        need(gemini_adapter.rows(snap.raw), 'Gemini transcript is empty.')
        native_snapshot.recheck(snap)
        need(self._gemini_rows(native) == data, 'Native metadata changed during inspection.')
        key = self.key('gemini', native)
        return {'provider':'gemini', 'native_id':native, 'binding_id':key, 'kind':'gemini_file_inbox',
            'title':title, 'model':'', 'cwd':str(cwd), 'workspace_id':wid, 'transcript':str(path),
            **({'worktree':worktree} if worktree is not None else {}),
            'source_identity':list(snap.stamp[:2]), 'inbox':str(self.root/'inboxes/gemini'/key),
            'archived':False, 'protected':False, 'top_level':True, 'identity_verified':True, 'status':'UNKNOWN'}

    def verify_native(self, value):
        if value['provider'] == 'codex': return self._codex(value['native_id'])
        if value['provider'] == 'claude': return self._claude(value['native_id'])
        if value['provider'] == 'gemini': return self._gemini(value['native_id'])
        raise ValueError('Unknown native provider.')

    def verify_binding(self, value):
        try: return self.verify_native(value) == value
        except (OSError, ValueError, sqlite3.Error): return False

    def chats(self, provider):
        need(provider in ('codex','claude','gemini'))
        with self.lock:
            self.bindings = {k:v for k,v in self.bindings.items() if v['provider'] != provider}
            found = []; total = 0; end = time.monotonic()+4
            self.audit.remaining = 64 << 20
            try:
                inventory = self._claude_records() if provider == 'claude' else None
                candidates = ([r['id'] for r in self._codex_rows()] if provider == 'codex' else
                              [r[2] for r in inventory] if provider == 'claude' else
                              [r['conversation_id'] for r in self._gemini_rows()])
                for native in candidates:
                    if time.monotonic() > end: break
                    try:
                        binding = (self._codex(native) if provider == 'codex' else self._claude(native, inventory)
                                   if provider == 'claude' else self._gemini(native))
                        total += Path(binding['transcript']).stat().st_size
                        if total > 64 << 20: break
                        key = self.key(provider, native); self.bindings[key] = binding
                        found.append({'binding_id':key, 'title':binding['title'], 'provider':provider,
                                      'workspace_id':binding['workspace_id'],
                                      **({'worktree':binding['worktree']} if 'worktree' in binding else {}),
                                      'model':binding['model'], 'status':binding['status']})
                    except (OSError, ValueError, sqlite3.Error): continue
            except (OSError, ValueError, sqlite3.Error): pass
            finally: self.audit.remaining = None
            return {'revision':digest(found), 'chats':found, 'next_cursor':None}

    def binding(self, key, provider):
        with self.lock:
            if key not in self.bindings: self.chats(provider)
            return super().binding(key, provider)

    def claude_source_binding(self, raw, binding):
        # Keep approved cwd in the durable binding/launch scope. Only the native
        # transcript verifier receives its separately proved worktree cwd.
        if 'worktree' not in binding: return binding
        own = [r for _, r, _ in rows(raw) if r.get('type') in ('user', 'assistant') and not r.get('isSidechain')]
        need(own, 'Claude native workspace is unavailable.')
        cwd = native_snapshot.native_local_path(own[0].get('cwd'))
        need(all(native_snapshot.native_local_path(r.get('cwd')) == cwd for r in own)
             and self._workspace_for(str(cwd)) == (binding['workspace_id'], Path(binding['cwd']), binding['worktree']),
             'Claude native worktree changed.')
        return {**binding, 'cwd':str(cwd)}


class DynamicCodex:
    image_capable = True
    def __init__(self, catalog, binaries, runner=None):
        self.catalog, self.binaries, self.runner = catalog, binaries, runner
    def adapter(self, binding):
        binary = self.binaries.resolve('codex', binding['cwd'])
        return CodexQueue(binary, self.catalog.verify_binding, **({'runner':self.runner} if self.runner else {}))
    def check(self, binding): self.adapter(binding).check(binding)
    def deliver(self, binding, mid, envelope, **kwargs): return self.adapter(binding).deliver(binding, mid, envelope, **kwargs)


class EverydayTransport(Transport):
    """Everyday paths for both inbox providers; retain shared gate/lease I/O.

    The sealed Transport constructor intentionally keeps its existing policy.
    This constructor uses only platform_api primitives and the same scope pins.
    """
    def __init__(self, root, binding, expected, *, guard, helper_image, helper_command_sha256):
        need(callable(guard) and binding.get('provider') in ('claude', 'gemini'))
        self.root = host.watch_plain(root); self.everyday = True
        self.binding = watch.strict(json.dumps(binding)); self.scope = watch.strict(json.dumps(expected))
        need(watch.scope(expected['setup_sha256'], expected['boot'], binding, expected['helper_sha256']) == expected)
        self.base = self.root/'inboxes'
        self.inbox = self.base/binding['provider']/binding['binding_id']
        self.home = self.root/'linked-watch'/binding['binding_id']
        self.store = self.root/'everyday.sqlite3'
        need(str(self.inbox) == binding['inbox'], 'Watch inbox is outside the data root.')
        self.journal_path = self.home/'journal.sqlite3'; self.control = self.home/'control.json'
        self.lease_path = self.home/'lease.json'
        self.parent_stop = self.root/'sessions'/expected['boot']/'stop-request.json'
        self.guard = guard; self.helper_image = host.watch_plain(helper_image)
        self.image_sha256 = host.file_sha(self.helper_image)
        need(type(helper_command_sha256) is str and watch.HEX.fullmatch(helper_command_sha256))
        self.command_sha256 = helper_command_sha256
        self.fence = host.EffectFence(self.root, expected['boot'])
        self.lock = self.fence.lock
        self.singleton_lock = host.Mutex(['singleton', host.normalize_path(self.root), binding['native_id']])
        self.runtime_process = None


class Helpers:
    image_capable = True
    def __init__(self, root, request, catalog, config, guard):
        self.root, self.request, self.catalog, self.config, self.guard = root, request, catalog, config, guard
        self.boot = request.get('boot') or uuid.uuid4().hex
        self.transports = {}; self.lock = threading.RLock()
        self.entry = Path(__file__).with_name('m2d_entry.py')
        self.source_pin = digest({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(self.entry.parent.glob('*.py'))})

    def command(self, binding, boot=None):
        return [Path(sys.executable).as_posix(), '-X','utf8','-I','-B','-S',self.entry.as_posix(),
            '--everyday-watch', str(self.root), boot or self.boot, self.request['setup_sha256'], self.source_pin, binding['binding_id'], digest(binding)]

    def transport(self, binding, boot=None):
        argv = self.command(binding, boot); argv[0] = host.normalize_path(Path(sys.executable))
        expected = watch.scope(self.request['setup_sha256'], boot or self.boot, binding, self.source_pin)
        def guard():
            self.guard('native_capture_audit')
            need(self.catalog.verify_binding(binding), 'Linked chat changed.')
        return EverydayTransport(self.root, binding, expected, guard=guard, helper_image=Path(sys.executable),
                                 helper_command_sha256=host.token(argv))

    def sync(self):
        with self.lock:
            for item in self.config.read()['slots']:
                if item['provider'] not in ('claude', 'gemini') or item['mode'] != 'link_existing': continue
                key = item['binding_id']
                if key in self.transports: continue
                current = None
                try:
                    binding = self.catalog.binding(key, item['provider'])
                    current = self.transport(binding)
                    current.activate()
                except (OSError,ValueError,sqlite3.Error):
                    if current is not None: current.fence.close()
                    continue  # A stale optional link must not block fresh rooms.
                self.transports[key] = current

    def selected(self, binding):
        with self.lock: current = self.transports.get(binding['binding_id'])
        need(current is not None and current.binding == binding, 'Linked helper is not active.')
        return current

    def invoked(self, binding):
        root = self.catalog.antigravity_root/'brain' if binding['provider'] == 'gemini' else self.catalog.projects
        snap = native_snapshot.read_complete(Path(binding['transcript']), root)
        command = m2c_watch.native_command(binding, self.command(binding))
        if binding['provider'] == 'gemini':
            need(gemini_adapter.pending_command(snap.raw, command, binding['native_id']),
                 'Gemini helper invocation is no longer pending.', 'unavailable', 409)
        else:
            need(claude.helper_invoked(snap.raw, self.catalog.claude_source_binding(snap.raw, binding), command),
                 'Native helper invocation is unverified.', 'unavailable',409)
        native_snapshot.recheck(snap)
        return True

    def check(self, binding):
        current = self.selected(binding)
        label = 'Gemini' if binding['provider'] == 'gemini' else 'Claude'
        need(current.readiness()['ready'], label + ' is not listening. Copy its wake prompt.', 'unavailable',409)
        self.invoked(binding)

    def status(self, item):
        if item['provider'] not in ('claude', 'gemini') or item['mode'] != 'link_existing': return None
        binding = self.catalog.binding(item['binding_id'], item['provider'])
        state = self.selected(binding).readiness()
        if state['ready']:
            try: self.check(binding)
            except (OSError,ValueError): state = {**state,'ready':False,'state':'NOT_LISTENING'}
        return {**state,'arm_prompt':watch.arm_prompt(binding,self.command(binding))}

    def deliver(self, binding, mid, envelope, *, effect_boundary):
        current = self.selected(binding)
        self.check(binding)
        adapter = FileInbox(binding['provider'], Path(binding['inbox']), self.catalog.verify_binding,
                            self.invoked)
        # Hold the same watch gate as Stop and the one-shot output boundary.
        with effect_boundary(), current.gate():
            return adapter.deliver(binding, mid, envelope)

    def capture_command(self, binding, mid, envelope):
        path = self.root/'linked-watch'/binding['binding_id']/'journal.sqlite3'
        if not path.exists(): return None
        host.plain(path); need(path.stat().st_size <= 20 << 20)
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.05)) as db:
            db.execute('PRAGMA query_only=ON'); check_journal(db)
            row = db.execute('SELECT body,sha256 FROM watch_intents WHERE native_id=? AND message_id=?', (binding['native_id'],mid)).fetchone()
        if row is None: return None
        need(hashlib.sha256(row[0].encode()).hexdigest() == row[1])
        intent = watch.strict(row[0]); scope = intent['scope']
        need(scope == watch.scope(self.request['setup_sha256'], scope['boot'], binding, self.source_pin)
             and intent['message_id'] == mid and intent['envelope_sha256'] == hashlib.sha256(envelope.encode()).hexdigest())
        return m2c_watch.native_command(binding,self.command(binding,scope['boot']))

    def close(self):
        with self.lock:
            for current in self.transports.values():
                try: current.stop()
                finally: current.fence.close()


def helper_main(args):
    """Owner-invoked one-shot helper; never launches or messages a model."""
    import re
    from m2d_setup import Setup
    from m2c_config_store import HybridTeamSetupStore
    directory, boot, setup_pin, source_pin, key, binding_pin = args
    need(re.fullmatch('[0-9a-f]{32}',boot) and all(re.fullmatch('[0-9a-f]{64}',p) for p in (setup_pin,source_pin,binding_pin)))
    identifier(key); root = host.plain(Path(directory))
    setup = Setup(root, discover=lambda: [])
    saved = setup.read(); need(saved is not None and digest(saved) == setup_pin)
    catalog = LocalCatalog(saved,root); config = HybridTeamSetupStore(root,catalog=catalog)
    matches = [s for s in config.read()['slots'] if s['binding_id']==key and s['mode']=='link_existing'
               and s['provider'] in ('claude', 'gemini')]
    need(matches and len({s['provider'] for s in matches}) == 1)
    binding = catalog.binding(key,matches[0]['provider']); need(digest(binding)==binding_pin)
    def guard(effect): need(digest(setup.read())==setup_pin, 'Everyday setup changed.')
    helpers = Helpers(root,{'boot':boot,'setup_sha256':setup_pin},catalog,config,guard)
    need(helpers.source_pin==source_pin, 'Everyday helper source changed. Restart and copy a new wake prompt.')
    current = helpers.transport(binding)
    def emit(frame):
        raw = frame.encode('utf-8')
        need(sys.stdout.buffer.write(raw) == len(raw), 'Incomplete helper frame output.')
        sys.stdout.buffer.flush()
    try: current.one_shot(emit=emit)
    finally: current.fence.close()


class Reader:
    def __init__(self, catalog, helpers): self.catalog, self.helpers = catalog, helpers
    def __call__(self, item, session, mid, envelope):
        if item['mode'] != 'link_existing': return {'state':'UNVERIFIED'}
        binding = self.catalog.binding(item['binding_id'],item['provider'])
        need(binding == item['binding'] and session is None, 'Linked identity changed.')
        root = (self.catalog.home/'.codex/sessions' if item['provider'] == 'codex' else
                self.catalog.antigravity_root/'brain' if item['provider'] == 'gemini' else self.catalog.projects)
        snap = native_snapshot.read_complete(Path(binding['transcript']), root)
        if item['provider'] == 'codex': final = codex_final(snap.raw,binding['native_id'],envelope)
        else:
            command = self.helpers.capture_command(binding,mid,envelope)
            if command is None: return {'state':'WAITING_FOR_INVOCATION'}
            if item['provider'] == 'gemini':
                association = gemini_adapter.associated_command(snap.raw, command, mid, envelope, native_id=binding['native_id'])
                if association['state'] != 'ASSOCIATED': return association
                row = association['row']; source = gemini_capture_receipt.visible(row, binding['native_id'])
                final = {'text': source['text'], 'key': 'gemini:' + binding['native_id'] + ':' + str(source['step']),
                         'row_sha256': row['row_sha256'], 'steps': association.get('steps', [])}
            else:
                final = claude.associated_final(snap.raw,self.catalog.claude_source_binding(snap.raw,binding),mid,envelope,command)
        if final is None: return {'state':'WAITING_FOR_FINAL'}
        native_snapshot.recheck(snap)
        need(self.catalog.verify_binding(binding), 'Linked identity changed after reading.')
        return {'state':'LOCAL_VERIFIED','message_id':mid,'slot_id':item['slot_id'],
            'envelope_sha256':hashlib.sha256(envelope.encode()).hexdigest(),'native_id':binding['native_id'],
            'consumed':True,'final':True,'text':final['text'],'source_key':final['key'],
            'source_sha256':final['row_sha256'], 'steps': final.get('steps', []),
            'capture_receipt':{'state':'UNVERIFIED','source':'native_transcript','capture_verified':False}}
