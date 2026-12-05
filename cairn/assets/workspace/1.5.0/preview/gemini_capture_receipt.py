"""Read-only equivalence to the pinned Antigravity Stop hook representation.

This proves a captured visible row, not consumption or final-turn association.
The linked adapter must independently prove its successful helper output frame.
Hook timestamps are capture time, so source timestamp equality is NOT asserted.
"""
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from platform_api import pinned_file
from m2c_admission import identifier
from claude_capture_receipt import Held, need, result, representation, authorizer

CONTRACT = 'antigravity-stop-hook-representation/1'
PINS = {
    'antigravity_hook.py': 'c7655d8036cb5bc9f1c9491b806af35a9bfeaab36d1df9bba6542ab6a97d88bd',
    'vault.py': 'a79dd8a4473fcc1afd1a7a15b8213f487c8e26bb4b7f3f6c69fb59ab52affb01',
    'redact.py': 'd414153d969a4b9863dd4d231537d13d52bc3566c7b4664c5643ce928ee737b8',
}


def visible(row, native_id):
    identifier(native_id)
    need(type(row) is dict and row.get('type') == 'PLANNER_RESPONSE'
         and type(row.get('step_index')) is int and row['step_index'] >= 0,
         'SOURCE_ROW_UNSUPPORTED')
    body = row.get('content')
    need(type(body) is str and body.strip() and len(body.encode()) <= 1048576, 'SOURCE_CONTENT_UNSUPPORTED')
    model = row.get('model') if type(row.get('model')) is str else ''
    need(len(model) <= 160, 'SOURCE_MODEL_UNSUPPORTED')
    return {'session': 'antigravity-' + native_id, 'step': row['step_index'],
            'text': body.strip(), 'model': model or 'gemini-antigravity'}


@contextmanager
def source_row(binding, offset, row_sha256):
    """Reopen one exact native row while the caller audits its capture receipt."""
    identifier(binding['native_id'])
    path = Path(binding['transcript'])
    need(path.parts[-4:] == (binding['native_id'], '.system_generated', 'logs', 'transcript_full.jsonl')
         and type(offset) is int and 0 <= offset < 32 << 20, 'SOURCE_PATH_OR_OFFSET_INVALID')
    with pinned_file(path, shared_write=True) as stream:
        info = os.fstat(stream.fileno())
        need([info.st_dev, info.st_ino] == binding['source_identity'] and info.st_size <= 32 << 20,
             'SOURCE_IDENTITY_CHANGED')
        if offset:
            stream.seek(offset - 1); need(stream.read(1) == b'\n', 'SOURCE_OFFSET_INVALID')
        stream.seek(offset); raw = stream.readline((1 << 20) + 1)
        need(len(raw) <= 1 << 20 and raw.endswith(b'\n') and hashlib.sha256(raw).hexdigest() == row_sha256,
             'SOURCE_ROW_CHANGED')
        source = visible(json.loads(raw), binding['native_id'])
        yield source
        stream.seek(offset)
        need(stream.read(len(raw)) == raw and os.fstat(stream.fileno()).st_size >= info.st_size, 'SOURCE_CHANGED')


class Reader:
    def __init__(self, config):
        need(type(config) is dict and set(config) == {'contract', 'source_root', 'pins', 'account'}
             and config['contract'] == CONTRACT and config['pins'] == PINS and config['account'] == 'Gemini',
             'CAPTURE_CONTRACT_UNSUPPORTED')
        self.root = Path(config['source_root'])
        need(self.root.is_absolute(), 'CAPTURE_ROOT_INVALID')

    @contextmanager
    def pinned(self):
        need(os.environ.get('CAIRN_NO_REDACT') != '1', 'CAPTURE_REDACTION_DISABLED')
        with ExitStack() as stack:
            redactor = None
            for name, pin in PINS.items():
                stream = stack.enter_context(pinned_file(self.root / 'cairn' / name))
                raw = stream.read((1 << 20) + 1)
                need(len(raw) <= 1 << 20 and hashlib.sha256(raw).hexdigest() == pin, 'CAPTURE_SOURCE_PIN_CHANGED')
                if name == 'redact.py': redactor = raw
            namespace = {'__name__': 'ade_gemini_redactor_pinned'}
            exec(compile(redactor, str(self.root / 'cairn/redact.py'), 'exec'), namespace)
            yield namespace['scrub']

    def verify(self, vault, binding, source, maintenance):
        try:
            need(binding.get('account') == 'Gemini' and source['session'] == 'antigravity-' + binding['native_id'],
                 'CAPTURE_IDENTITY_CHANGED')
            maintenance.require('native_capture_audit')
            with self.pinned() as scrub, pinned_file(vault, shared_write=True):
                expected = representation(source['text'], source['model'], scrub)
                db = sqlite3.connect(Path(vault).as_uri() + '?mode=ro', uri=True, timeout=.05)
                try:
                    db.row_factory = sqlite3.Row
                    with maintenance.bounded(db):
                        db.execute('PRAGMA query_only=ON'); db.set_authorizer(authorizer); db.execute('BEGIN')
                        value = self.read_receipt(db, source, expected)
                        maintenance.require('native_capture_audit')
                        return value
                finally: db.close()
        except Held as exc: return result('NOT_VERIFIED', str(exc))
        except Exception: return result('NOT_VERIFIED', 'CAPTURE_SOURCE_UNAVAILABLE')

    @staticmethod
    def read_receipt(db, source, expected):
        need(not db.execute('SELECT 1 FROM temp.sqlite_master LIMIT 1').fetchone(), 'CAPTURE_TEMP_SCHEMA')
        for name in ('nodes', 'sessions', 'archived'):
            rows = db.execute('SELECT type,name FROM main.sqlite_master WHERE lower(name)=?', (name,)).fetchall()
            need([tuple(r) for r in rows] == [('table', name)], 'CAPTURE_SCHEMA_UNSUPPORTED')
        sessions = db.execute('SELECT account,account_locked FROM main.sessions WHERE id=? LIMIT 2', (source['session'],)).fetchall()
        need([tuple(r) for r in sessions] == [('Gemini', 1)], 'CAPTURE_ACCOUNT_UNPROVED')
        tag = 'step:' + str(source['step'])
        rows = db.execute("SELECT id,speaker,status,model,tags,query,output_preview,episodic_text FROM main.nodes "
            "WHERE session=? AND kind='conversation_turn' AND EXISTS(SELECT 1 FROM json_each(tags) WHERE value=?) LIMIT 2",
            (source['session'], tag)).fetchall()
        if not rows: return result('NOT_VERIFIED', 'CAPTURE_RECEIPT_MISSING')
        need(len(rows) == 1, 'CAPTURE_DUPLICATE_SOURCE')
        node = rows[0]; tags = json.loads(node['tags'])
        need(type(tags) is list and all(type(t) is str for t in tags)
             and {'antigravity', 'conversation', 'agent', tag} <= set(tags) and tags.count(tag) == 1,
             'CAPTURE_TAGS_CHANGED')
        need(node['speaker'] == 'agent' and node['status'] == 'active' and node['model'] == source['model'], 'CAPTURE_IDENTITY_CHANGED')
        need(not db.execute('SELECT 1 FROM main.archived WHERE node_id=? LIMIT 1', (node['id'],)).fetchone(), 'CAPTURE_NODE_ARCHIVED')
        need((node['query'], node['output_preview'], node['episodic_text']) == expected, 'CAPTURE_REPRESENTATION_CHANGED')
        need(type(node['id']) is str and re.fullmatch('[0-9a-f]{12,64}', node['id']), 'CAPTURE_NODE_ID_INVALID')
        return result('VERIFIED', 'CAPTURE_REPRESENTATION_MATCH', node_id=node['id'], contract=CONTRACT,
                      redactor_sha256=PINS['redact.py'], timestamp_semantics='capture_time', final_association=False)
