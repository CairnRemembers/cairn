"""Enrolled native discovery. Unknown archive, account or parent state excludes.

Only provider-owned metadata can register a link. Transcript directory names
alone never establish that a Gemini conversation is unarchived or top-level.
"""
from contextlib import closing, ExitStack
from pathlib import Path
import sqlite3
import uuid
import threading
import time

import platform_api as host
import native_snapshot
from m2c_admission import Catalog, need, identifier, protected_title
from m2c_native_sources import ManagedSources, rows


class NativeCatalog(Catalog):
    def __init__(self, setup, guard):
        self.setup, self.guard = setup, guard
        h = setup.value['hybrid']
        super().__init__({k: v['path'] for k, v in h['workspaces'].items()}, {},
            protected_ids=h['protected_ids'], verify=self.verify_native, platform=host)
        self.sources = ManagedSources(setup, self, guard)
        self.audit = threading.local()

    def consume_source(self, size):
        self.consume_work()
        if getattr(self.audit, 'remaining', None) is not None:
            self.audit.remaining -= size
            need(self.audit.remaining >= 0, 'Native catalog aggregate source bound exceeded.')

    def consume_work(self):
        if getattr(self.audit,'work',None) is not None:
            self.audit.work-=1
            need(self.audit.work>=0 and time.monotonic()<self.audit.deadline,
                 'Native catalog aggregate work bound exceeded.')

    def workspace(self, key):
        path = super().workspace(key)
        info = path.stat()
        need([info.st_dev, info.st_ino] == self.setup.value['hybrid']['workspaces'][key]['identity'],
             'Enrolled workspace identity changed.')
        return path

    def key(self, provider, native):
        return str(uuid.uuid5(uuid.NAMESPACE_URL, 'cairn:linked:' + provider + ':' + native))

    def _codex_rows(self, native=None):
        root = Path(self.setup.value['recipient']['profile'])
        with closing(sqlite3.connect(host.plain(root/'state_5.sqlite').as_uri()+'?mode=ro',
                                    uri=True, timeout=.1)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA query_only=ON')
            end=time.monotonic()+1
            db.set_progress_handler(lambda:int(time.monotonic()>end),1000)
            query = ('SELECT id,rollout_path,cwd,archived,creator_account_id,name,model,source,'
                     'attached_thread_parent_id FROM threads')
            data = db.execute(query + (' WHERE id=?' if native else ' ORDER BY updated_at DESC LIMIT 4097'),
                              (native,) if native else ()).fetchall()
            need(len(data) <= 4096, 'Native catalog exceeds its bound.')
            return [dict(r) for r in data]

    def _workspace_for(self, cwd):
        path = native_snapshot.native_local_path(cwd)
        matches = [key for key in self.workspaces if self.workspace(key) == path]
        need(len(matches) == 1, 'Native workspace is not enrolled.')
        return matches[0], path

    def _codex(self, native):
        identifier(native)
        data = self._codex_rows(native)
        need(len(data) == 1, 'Native chat is absent or ambiguous.')
        row = data[0]; v = self.setup.value; recipient = v['recipient']
        need(row['archived'] == 0 and row['creator_account_id'] == recipient['stable_id']
             and row['attached_thread_parent_id'] is None and row['source'] in ('vscode', 'cli'),
             'Native archive, account or parent state is not admitted.')
        title = row['name']
        need(type(title) is str and title.strip() and not protected_title(title)
             and native not in self.protected_ids, 'Protected or untitled native chat.')
        wid, cwd = self._workspace_for(row['cwd'])
        root = host.plain(Path(recipient['profile']))/'sessions'
        path = native_snapshot.native_local_path(row['rollout_path'])
        need(path.is_relative_to(root) and path.name.endswith('-'+native+'.jsonl'))
        self.consume_source(host.plain(path).stat().st_size)
        snap = native_snapshot.read_complete(path, root)
        meta = rows(snap.raw)[0][1]; p = meta.get('payload', {})
        need(meta.get('type') == 'session_meta' and p.get('id') == native
             and p.get('creator_account_id') == recipient['stable_id']
             and p.get('source') == row['source']
             and native_snapshot.native_local_path(p.get('cwd')) == cwd,
             'Native transcript identity differs from metadata.')
        self.sources.locked_account('codex-'+native, recipient['account'])
        need(self._codex_rows(native) == data, 'Native metadata changed during inspection.')
        binary = v['hybrid']['binaries'].get('codex')
        need(binary is not None, 'Linked Codex binary is not enrolled.')
        return {'provider':'codex','native_id':native,'kind':'codex_queue','title':title,
            'model':row['model'] or '', 'archived':False,'protected':False,'top_level':True,
            'identity_verified':True,'status':'UNKNOWN','cwd':str(cwd),'workspace_id':wid,
            'transcript':str(path),'account':recipient['account'],'executable':str(Path(binary['path']))}

    def discover(self, provider):
        self.guard('native_capture_audit')
        if provider == 'codex':
            candidates = [r['id'] for r in self._codex_rows()]
        elif provider == 'claude':
            from m2c_claude_source import records
            candidates = [r[2] for r in records(self.setup.value['reviewer']['roots'])]
        elif provider == 'gemini':
            from m2c_gemini_source import candidates as gemini_candidates
            candidates = gemini_candidates(self)
        else:
            # Gemini needs provider-owned archive/top-level metadata. Do not turn
            # an on-disk transcript into authority while these are unavailable.
            candidates = []
        # Replace this provider's inventory, so removed chats cannot linger.
        self.bindings = {k:v for k,v in self.bindings.items() if v['provider'] != provider}
        for native in candidates:
            key = self.key(provider, native)
            self.bindings[key] = {'provider':provider,'native_id':native}

    def verify_native(self, value):
        self.guard('native_capture_audit')
        if value['provider'] == 'codex': return self._codex(value['native_id'])
        if value['provider'] == 'gemini':
            from m2c_gemini_source import inspect
            try: return inspect(self,value['native_id'])
            except (ValueError,KeyError,OSError,sqlite3.Error) as exc:
                need(False,'Gemini native identity is unavailable: '+type(exc).__name__)
        if value['provider'] == 'claude':
            from m2c_claude_source import records, inspect
            try:
                inventory = getattr(self.audit, 'claude_records', None)
                return inspect(self, value['native_id'], inventory if inventory is not None else
                               records(self.setup.value['reviewer']['roots']))
            except (ValueError, KeyError, OSError) as exc:
                need(False, 'Claude native identity is unavailable: '+type(exc).__name__)
        need(False, 'Native link is unavailable.')

    def chats(self, provider):
        self.discover(provider)
        self.audit.remaining = 64 << 20
        self.audit.work=8192;self.audit.deadline=time.monotonic()+4
        try:
            if provider == 'claude':
                from m2c_claude_source import records
                self.audit.claude_records = records(self.setup.value['reviewer']['roots'])
            with ExitStack() as stack:
                if provider=='gemini' and 'metadata' in self.setup.value['hybrid']['gemini']:
                    from m2c_gemini_source import metadata
                    enrollment=self.setup.value['hybrid']['gemini']
                    self.consume_source(Path(enrollment['metadata']['path']).stat().st_size)
                    self.audit.gemini_db=stack.enter_context(metadata(enrollment))
                result = super().chats(provider)
            self.consume_work()
            need(self.audit.remaining>=0,'Native catalog aggregate source bound exceeded.')
            if provider == 'gemini' and 'metadata' not in self.setup.value['hybrid']['gemini']:
                result['reason'] = 'Native archive/top-level metadata and helper registration are not enrolled.'
            return result
        finally:
            self.audit.remaining = None
            self.audit.work = None
            self.audit.claude_records = None
            self.audit.gemini_db = None

    def binding(self, binding_id, provider):
        if binding_id not in self.bindings:
            self.discover(provider)
        return super().binding(binding_id, provider)

    def verify_binding(self, binding):
        return self.verify_native(binding) == binding
