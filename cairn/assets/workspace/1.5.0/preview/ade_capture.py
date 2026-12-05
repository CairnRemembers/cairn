"""Opt-in, source-backed ADE human capture through Cairn's existing write gate.

No model calls, transcript impersonation, scheduler changes or core edits.
Deterministic node IDs make a crash between vault commit and receipt harmless.
"""
import hashlib
import importlib
import importlib.util
import json
import logging
import os
import re
from pathlib import Path
import sqlite3
import sys
import threading


def sha(text): return hashlib.sha256(text.encode('utf-8')).hexdigest()


_ALLOWED_SQL = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
                sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_SAVEPOINT, sqlite3.SQLITE_RECURSIVE}
_READ_PRAGMAS = {'database_list', 'table_info', 'table_xinfo', 'index_list', 'index_info', 'index_xinfo'}


def _no_schema_writes(action, arg1, arg2, database, source):
    if action == sqlite3.SQLITE_PRAGMA:
        return sqlite3.SQLITE_OK if arg1.lower() in _READ_PRAGMAS else sqlite3.SQLITE_DENY
    if action not in _ALLOWED_SQL:
        return sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE):
        if database != 'main' or arg1 in ('sqlite_master', 'sqlite_schema', 'sqlite_temp_master', 'sqlite_temp_schema'):
            return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _schema_sha(conn):
    if any(r[1] not in ('main', 'temp') for r in conn.execute('PRAGMA database_list')):
        raise ValueError('Attached database refused.')
    if conn.execute('SELECT 1 FROM sqlite_temp_master LIMIT 1').fetchone():
        raise ValueError('Temp schema objects refused.')
    rows = [tuple(r) for r in conn.execute('SELECT type,name,tbl_name,rootpage,sql FROM main.sqlite_master ORDER BY type,name')]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()


from owner_capture_source import capture_source, capture_identity


class ADECapture:
    def __init__(self, config, collaboration_id, *, admit=None, before_effect=None):
        if not callable(admit):raise ValueError('Explicit capture admission is required.')
        self.admit=admit
        self.before_effect=before_effect
        self.config = config
        self.collaboration_id = collaboration_id
        self.session = 'ade-' + collaboration_id
        self.lock = threading.RLock()
        self.vault = None
        self.verified = {}

    def require(self,effect):
        if self.admit(effect) is not True:raise ValueError('Capture admission refused: '+effect)

    def _open(self):
        if not callable(self.before_effect):raise ValueError('Trusted capture boundary required.')
        self.before_effect('capture_open')
        self.require('capture_open')
        if os.environ.get('CAIRN_NO_REDACT') == '1':
            raise ValueError('Capture requires the existing secret-redaction gate.')
        root = Path(self.config['source_root']).resolve()
        db = Path(self.config['vault_path']).resolve()
        if not db.is_file(): raise ValueError('The configured vault must already exist.')
        for name in ('vault.py','redact.py'):
            p = root/'cairn'/name
            if hashlib.sha256(p.read_bytes()).hexdigest() != self.config['pins'][name]:
                raise ValueError('Cairn writer changed; capture requires review.')
        if not self.config.get('account'): raise ValueError('Explicit ADE owner account required.')
        # Load the already installed local source, never acquire dependencies.
        if str(root) not in sys.path: sys.path.insert(0,str(root))
        module = importlib.import_module('cairn.vault')
        redact = importlib.import_module('cairn.redact')
        for value,name in ((module,'vault.py'),(redact,'redact.py')):
            if Path(value.__file__).resolve() != root/'cairn'/name:
                raise ValueError('A different Cairn runtime is already loaded.')
        self.node_type,self.scrub = module.MicroNode,redact.scrub
        pin = self.config.get('existing_schema_sha256')
        if not isinstance(pin, str) or not re.fullmatch('[0-9a-f]{64}', pin):
            raise ValueError('Capture requires an admitted existing-schema pin; the migrating constructor is not used.')
        # check_same_thread=False exactly as Vault.__init__ (vault.py:1161): ThreadingHTTPServer calls capture() from many
        # threads; every use of this connection is serialized by self.lock (found by the r3 HTTP smoke, http-run1).
        conn = sqlite3.connect(db.as_uri() + '?mode=rw', uri=True, timeout=5, check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.set_authorizer(_no_schema_writes)
            if _schema_sha(conn) != pin: raise ValueError('Vault schema differs from the admitted pin.')
            vault = module.Vault.__new__(module.Vault)
            vault.db_path, vault.conn = db, conn
            vault._embedder = vault._index = None
        except BaseException:
            conn.close(); raise
        self.vault = vault


    def capture(self, row):
        if row['origin'] != 'local_same_origin_ade' or row['author'] != 'Owner':
            return {'state':'NOT_APPLICABLE','detail':'Diagnostic; not an owner-authored message.'}
        with self.lock:
            try:
                if self.vault is None: self._open()
                return self._capture(row)
            except Exception as exc:
                # Never break delivery or assert capture on a failed write/readback.
                if self.vault is not None: self.vault.conn.rollback()
                retryable=isinstance(exc,sqlite3.OperationalError) and ('locked' in str(exc) or 'busy' in str(exc))
                logging.getLogger(__name__).warning('ADE capture %s: %s',row['id'],self.scrub(str(exc)) if hasattr(self,'scrub') else type(exc).__name__)
                return {'state':'CAPTURE_PENDING' if retryable else 'CAPTURE_FAILED',
                        'detail':'Saved in ADE; Cairn is busy and capture will retry.' if retryable else 'Saved in ADE; Cairn capture needs attention.',
                        'error_type':type(exc).__name__}

    def _capture(self,row):
        source = capture_source(row)
        text = self.scrub(capture_source(row, self.scrub))
        if not isinstance(text,str) or not text.strip(): raise ValueError('Redaction produced no text.')
        recipients = json.loads(row['recipients'])
        if not isinstance(recipients,list) or not all(isinstance(r,str) for r in recipients):
            raise ValueError('Invalid durable recipient record.')
        node_id, source_sha = capture_identity(row,self.collaboration_id)
        tags = ['ade','conversation','source:ade-outbox','ade-message:'+row['id'],
                'ade-collaboration:'+self.collaboration_id,'ade-source-sha256:'+source_sha,
                'ade-request-sha256:'+row['request_sha']]+['ade-recipient:'+r for r in sorted(recipients)]
        if 'request_v2' in row:tags+=['ade-request-schema:2','ade-context:assistant-authored-untrusted']
        if 'request_v3' in row:tags+=['ade-request-schema:3','ade-context:assistant-authored-untrusted']
        expected = {'id':node_id,'session':self.session,'kind':'conversation_turn','speaker':'user',
                    'model':'human','query':text[:6000],'output_preview':text[:6000],
                    'episodic_text':'user said: '+text,'timestamp':row['created'],'tags':json.dumps(tags),
                    'agent_id':'ade-owner','status':'active'}
        fingerprint = sha(json.dumps(expected,sort_keys=True))
        cached = self.verified.get(node_id)
        if cached and cached[0] != fingerprint: raise ValueError('Source record changed after capture.')
        self.require('capture_audit')
        conn = self.vault.conn
        if _schema_sha(conn) != self.config['existing_schema_sha256']: raise ValueError('Capture schema changed.')
        # Read the committed node again before each displayed receipt. Cached proof
        # only avoids writing; it never replaces checking the durable record.
        existing = conn.execute('SELECT * FROM nodes WHERE id=?',(node_id,)).fetchone()
        if existing is None:
            self.before_effect('capture_write')
            self.require('capture_write')
            conn.execute('BEGIN IMMEDIATE')
            try:
                if _schema_sha(conn) != self.config['existing_schema_sha256']: raise ValueError('Capture schema changed under lock.')
                # Another process may have committed the same deterministic ID.
                existing = conn.execute('SELECT * FROM nodes WHERE id=?',(node_id,)).fetchone()
                account = self.config['account']
                identity = conn.execute('SELECT account,account_locked FROM sessions WHERE id=?',(self.session,)).fetchone()
                if identity and (identity[0] != account or identity[1] != 1):
                    raise ValueError('ADE session identity conflicts with enrollment.')
                if not identity:
                    conn.execute('INSERT INTO sessions(id,started_at,node_count,account,harness,account_locked) VALUES(?,?,0,?,?,1)',
                                 (self.session,row['created'],account,'ade'))
                if existing is None:
                    node = self.node_type(id=node_id,session=self.session,kind='conversation_turn',
                        speaker='user',model='human',agent_id='ade-owner',query=text[:6000],output_preview=text[:6000],
                        episodic_full=text,timestamp=row['created'],tags=tags)
                    self.require('capture_write')
                    self.vault.write(node,commit=False,preserve_session_identity=True)
                actual=conn.execute('SELECT * FROM nodes WHERE id=?',(node_id,)).fetchone()
                if not actual or any(actual[k]!=v for k,v in expected.items()):
                    raise ValueError('Cairn readback differs from the source-backed record.')
                self.require('capture_write')
                conn.commit()
            except BaseException:
                conn.rollback();raise
        actual=conn.execute('SELECT * FROM nodes WHERE id=?',(node_id,)).fetchone()
        identity=conn.execute('SELECT account,account_locked FROM sessions WHERE id=?',(self.session,)).fetchone()
        if not actual or any(actual[k]!=v for k,v in expected.items()) or tuple(identity or ())!=(self.config['account'],1):
            raise ValueError('Committed capture receipt conflicts with source or identity.')
        receipt={'state':'CAPTURED_REDACTED' if text!=source else 'CAPTURED',
                 'node_id':node_id,'session':self.session,'source_sha256':source_sha,
                 'detail':('Your message and selected context are saved in Cairn' if 'request_v3' in row else
                    'Your message and selected assistant context are saved in Cairn' if 'request_v2' in row else
                    'Your image attachment metadata is saved in Cairn' if source!=row['body'] else 'Your message is saved in Cairn')+(' with secret redaction.' if text!=source else '.')}
        self.require('capture_audit')
        self.verified[node_id]=(fingerprint,receipt)
        return receipt

    def close(self):
        if self.vault is not None: self.vault.conn.close()

    # ade-route33 (Claude 33, COPY_ONLY derivative of rc1f/ader1f ade_capture.py ddc7ba93): Codex reply receipts go through
    # the read-only R3 binding reader (ade_verify_codex33). The reply path NEVER opens the Vault writer (rc1f opened
    # Vault(), i.e. the migrating writer, just to read a reply) and never compares with the live redactor (R3 stores the
    # R3-redacted form, so a live-scrub comparison stayed PENDING forever whenever the two redactors differ).
    # config['codex_reader'] = {'reader_path','reader_sha256','redact_path','redact_sha256','account'}; all pinned.
    _READER_STATE = {'VERIFIED': 'CAPTURED', 'WAITING': 'PENDING', 'CONFLICT': 'CAPTURE_CONFLICT',
                     'UNSUPPORTED': 'NOT_VERIFIED', 'UNAVAILABLE': 'CAPTURE_UNAVAILABLE'}
    _READER_DETAIL = {'CAPTURED': 'Reply saved in Cairn; its redacted form matches the pinned capture binding.',
                      'PENDING': 'Cairn capture waits for the native turn to finish.',
                      'CAPTURE_CONFLICT': 'Cairn has a conflicting record for this reply; capture needs attention.',
                      'NOT_VERIFIED': 'This reply cannot be verified by the configured Cairn reader.',
                      'CAPTURE_UNAVAILABLE': 'Cairn could not be read; this is not a capture result.'}

    def _codex_reader(self):
        cached = getattr(self, '_reader_bundle', None)
        if cached is not None: return cached
        cfg = self.config.get('codex_reader')
        if not isinstance(cfg, dict): raise LookupError('Codex reply reader not configured.')
        for key in ('reader_path', 'reader_sha256', 'redact_path', 'redact_sha256', 'account'):
            if not isinstance(cfg.get(key), str) or not cfg[key]: raise LookupError('Codex reply reader identity incomplete.')
        loaded = {}
        for name, path_key, pin_key in (('ade_codex_reader_pinned', 'reader_path', 'reader_sha256'),
                                        ('ade_codex_r3_redact_pinned', 'redact_path', 'redact_sha256')):
            p = Path(cfg[path_key])
            if not p.is_absolute(): raise LookupError('Codex reply reader paths must be absolute.')
            raw = p.read_bytes()
            if hashlib.sha256(raw).hexdigest() != cfg[pin_key]: raise LookupError('Codex reply reader changed; needs review.')
            spec = importlib.util.spec_from_loader(name, loader=None)
            module = importlib.util.module_from_spec(spec)
            exec(compile(raw, str(p), 'exec'), module.__dict__)  # the exact pinned bytes, under a private name
            loaded[name] = module
        reader, redact = loaded['ade_codex_reader_pinned'], loaded['ade_codex_r3_redact_pinned']
        def decode(row):  # R3 reader_fixture.legacy_text, verbatim rule
            label = 'user' if row['speaker'] == 'user' else row['model']
            if not label or label == 'unknown': label = 'agent'
            text, prefix = row['episodic_text'], label + ' said: '
            if not isinstance(text, str) or not text.startswith(prefix): raise ValueError('legacy_text_representation_unknown')
            return text[len(prefix):]
        self._reader_bundle = (reader, dict(scrub=redact.scrub, redactor_sha256=cfg['redact_sha256'],
                                            account=cfg['account'], decode=decode))
        return self._reader_bundle

    def reply_receipt(self,binding,msg_id,text):
        """Read canonical Codex binding read-only; never mint a parallel reply record, never open the writer."""
        if (not isinstance(binding, dict) or binding.get('kind')!='codex_queue' or not isinstance(msg_id, str) or not msg_id
                or not isinstance(binding.get('native_id'), str) or not binding['native_id'] or not isinstance(text,str)):
            return {'state':'PENDING','detail':self._READER_DETAIL['PENDING']}
        self.require('capture_audit')
        try:
            reader, kw = self._codex_reader()
        except (LookupError, OSError, SyntaxError, ImportError):
            return {'state':'NOT_VERIFIED','detail':'Codex reply reader is not configured or failed its pin check.'}
        # every input/resolve/encode/reader failure stays inside this boundary, so a bad config
        # or text can never escape into App.snapshot (messaging.py:609).
        try:
            vault_path = self.config.get('vault_path')
            if not isinstance(vault_path, str) or not vault_path or not Path(vault_path).is_absolute():
                return {'state':'NOT_VERIFIED','detail':'Codex reply reader needs an absolute vault path.'}
            raw = text.encode('utf-8')  # strict: lone surrogates raise and are contained below
            result = reader.verify_codex_reply(str(Path(vault_path).resolve()), binding['native_id'], msg_id, raw, **kw)
            if not isinstance(result, dict): raise TypeError('reader result')
        except Exception:
            return {'state':'CAPTURE_UNAVAILABLE','detail':self._READER_DETAIL['CAPTURE_UNAVAILABLE']}
        state = self._READER_STATE.get(result.get('state'), 'CAPTURE_UNAVAILABLE')
        out = {'state':state,'detail':self._READER_DETAIL[state],'reader_state':result.get('state'),
               'meaning':result.get('meaning'),'raw_source_equality':False,'provenance_authenticated':False}
        if result.get('reason'): out['reason'] = result['reason']
        if state == 'CAPTURED': out['node_id'] = result.get('node_id')
        return out
