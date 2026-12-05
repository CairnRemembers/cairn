"""Exact-session, read-only visible Codex events. No importer, vault or model calls.

Adapts Cairn codex_reader's event-stream-only boundary to native item_completed
events. Each completed visible item remains one message, not a collapsed turn.
Only source metadata and successful Cairn note receipts leave the tool-event path.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import threading

ENDPOINT = '00000000-0000-4000-9000-000000000002'
START = '2026-10-04T15:02:47Z'
ROLLOUT = None  # Native source must be supplied by explicit enrollment.
MAX_LINE = 16 * 1024 * 1024

def now():
    return datetime.now(timezone.utc).isoformat()

def timestamp(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)

def sha(value):
    return hashlib.sha256(value).hexdigest()

class VisibleReader:
    def __init__(self, path=ROLLOUT, endpoint=ENDPOINT):
        if path is None or endpoint is None: raise ValueError('Native source is not enrolled')
        self.path, self.endpoint = Path(path), endpoint
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.offset = 0
        self.prefix = b''
        self.file_key = None
        self.identity = ''
        self.session_ok = False
        self.session_conflict = False
        self.messages, self.writes = {}, {}
        self.conflicts, self.issues = set(), set()
        self.start = None
        self.generation = 0

    def poll(self, start):
        with self.lock:
            try:
                boundary = timestamp(start)
                st = self.path.stat()
                with self.path.open('rb') as f:
                    prefix = f.read(len(self.prefix) or 65536)
                    key = (st.st_dev, st.st_ino)
                    if self.start != start or self.file_key != key or st.st_size < self.offset or prefix != self.prefix:
                        generation = self.generation + 1
                        self.reset()
                        self.generation = generation
                        self.start, self.prefix, self.file_key = start, prefix, key
                        self.identity = sha((str(self.path.resolve()) + str(key) + str(generation)).encode() + prefix)
                    if self.session_conflict:
                        return self.error('Source session identity mismatch')
                    f.seek(self.offset)
                    partial = False
                    while True:
                        position = f.tell()
                        raw = f.readline(MAX_LINE + 1)
                        if not raw:
                            break
                        if len(raw) > MAX_LINE:
                            self.issues.add('oversized source record; source held')
                            break
                        if not raw.endswith(b'\n'):
                            partial = True
                            break
                        self.offset = f.tell()
                        try:
                            rec = json.loads(raw)
                            if not isinstance(rec, dict):
                                raise ValueError()
                        except (ValueError, UnicodeError):
                            self.issues.add('malformed complete source record')
                            continue
                        p = rec.get('payload')
                        if not isinstance(p, dict):
                            continue
                        if rec.get('type') == 'session_meta':
                            if p.get('id') != self.endpoint:
                                self.session_conflict = True
                                return self.error('Source session identity mismatch')
                            self.session_ok = True
                        if rec.get('type') != 'event_msg' or p.get('type') != 'item_completed':
                            continue
                        try:
                            if timestamp(rec.get('timestamp')) < boundary:
                                continue
                        except (ValueError, TypeError, AttributeError):
                            self.issues.add('visible-event timestamp unavailable')
                            continue
                        if p.get('thread_id') != self.endpoint:
                            self.issues.add('foreign-thread event excluded')
                            continue
                        item = p.get('item')
                        if not isinstance(item, dict):
                            continue
                        kind = item.get('type')
                        if kind in ('UserMessage', 'AgentMessage'):
                            self.visible(item, rec['timestamp'], position)
                        elif kind == 'McpToolCall':
                            self.note_receipt(item, rec['timestamp'])
                if not self.session_ok:
                    return self.error('Exact session_meta identity not found')
                detail = 'Completed owner and agent text, including commentary; no reasoning or tool output. Native source is not proof of vault capture.'
                if partial:
                    detail += ' Waiting for an incomplete trailing source record.'
                if self.issues:
                    detail += ' ' + '; '.join(sorted(self.issues))
                messages = sorted(self.messages.values(), key=lambda x: x['seq'])
                degraded = self.issues - {'non-text content requires native chat'}
                return dict(source='codex_native', state='STALE' if degraded else 'OK', detail=detail,
                            identity=self.identity, checked_at=now(), newest_at=messages[-1]['at'] if messages else None,
                            coverage='partial:' + '; '.join(sorted(self.issues)) if self.issues else 'full_visible',
                            messages=messages, relay_writes=list(self.writes.values()), relay_reads=[])
            except Exception as exc:
                return self.error('Source unavailable: ' + type(exc).__name__)

    def error(self, reason):
        return dict(source='codex_native', state='ERROR', detail=reason, identity=self.identity,
                    checked_at=now(), newest_at=None, coverage='partial:source unavailable',
                    messages=[], relay_writes=[], relay_reads=[])

    def visible(self, item, at, position):
        native_id = item.get('id')
        if not isinstance(native_id, str) or not native_id:
            self.issues.add('visible item lacks native identity')
            return
        if native_id in self.conflicts:
            return
        content = item.get('content')
        if not isinstance(content, list):
            self.issues.add('visible message has unsupported content shape')
            return
        parts = []
        for block in content:
            if isinstance(block, dict) and str(block.get('type')).lower() == 'text' and isinstance(block.get('text'), str):
                parts.append(block['text'])
            else:
                parts.append('[Attachment or non-text message content is not available in this text view.]')
                self.issues.add('non-text content requires native chat')
        text = '\n'.join(parts)
        role = 'owner' if item['type'] == 'UserMessage' else 'agent'
        if role == 'owner' and re.match(r'\AOwner-requested Cairn peer notification for this exact chat\. Node: (?:cloud-)?[a-f0-9]{12,64}\. ', text):
            role = 'delivery'
        old = self.messages.get(native_id)
        if old and (old['text'] != text or old['role'] != role or old['at'] != at):
            self.conflicts.add(native_id)
            self.messages.pop(native_id, None)
            self.issues.add('conflicting duplicate native identity excluded')
        elif not old:
            self.messages[native_id] = dict(native_id=native_id, seq=position, at=at, role=role, text=text,
                                           phase=item.get('phase') if item.get('phase') in ('commentary', 'final_answer') else None)

    def note_receipt(self, item, at):
        if item.get('server') != 'cairn' or item.get('tool') != 'cairn_note' or str(item.get('status')).lower() != 'completed':
            return
        result = item.get('result')
        if not isinstance(result, dict) or result.get('isError'):
            return
        for part in result.get('content') or []:
            if not isinstance(part, dict) or part.get('type') != 'text':
                continue
            match = re.fullmatch(r'written: \[((?:cloud-)?[a-f0-9]{12,64})\] [a-z_]+\s*', part.get('text', ''))
            if match and isinstance(item.get('id'), str):
                self.writes[match[1]] = dict(node_id=match[1], native_ref=item['id'], at=at)

_reader = VisibleReader()

def read_codex_visible(start_iso, endpoint):
    if start_iso != START or endpoint != ENDPOINT:
        return _reader.error('Requested scope differs from owner-approved start or endpoint')
    return _reader.poll(start_iso)
