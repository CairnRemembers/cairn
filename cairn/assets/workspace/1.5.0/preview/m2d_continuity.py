"""Everyday context telemetry and explicit, atomic seat/room continuity.

No schema changes, native sends, or threshold policy. Lineage is append-only;
records become visible only when their successor configuration commits.
"""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import uuid

import platform_api as host
from m2c_admission import exact, identifier, need, text
from m2c_config_store import HybridTeamSetupStore
import message_store_v3 as store

TAIL_BYTES = 2 << 20


def now(): return datetime.now(timezone.utc).isoformat()


def integer(value, minimum=0): return type(value) is int and value >= minimum


def model_name(value):
    return value if type(value) is str and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,79}', value) else None


def tool_name(value):
    # Admit a tool identifier, not arbitrary text from tool arguments or errors.
    if type(value) is not str or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,63}', value): return None
    if re.search(r'token|secret|password|api_?key', value, re.IGNORECASE): return None
    return value


def structured_steps(value):
    """Only closed labels; native arguments, paths and thought text never escape."""
    if type(value) is not dict: return []
    kind = value.get('type') or value.get('event'); subtype = value.get('subtype')
    if kind == 'stream_event': return structured_steps(value.get('event'))
    if kind == 'assistant':
        message = value.get('message')
        content = message.get('content') if type(message) is dict else None
        return [step for block in content if type(block) is dict
                for step in structured_steps({'content_block': block})] if type(content) is list else []
    item = value.get('item'); block = value.get('content_block')
    item = item if type(item) is dict else {}; block = block if type(block) is dict else {}
    stage = label = None
    if kind == 'init': stage, label = 'thinking', 'Thinking'
    elif kind == 'message' and value.get('role') == 'assistant': stage, label = 'writing', 'Writing reply'
    elif kind == 'tool_use':
        name = tool_name(value.get('tool_name'))
        stage, label = 'using_tool', 'Using ' + name if name else 'Using tool'
    elif kind == 'step_update':
        step = value.get('step_update'); step = step if type(step) is dict else {}
        info = step.get('tool_info'); info = info if type(info) is dict else {}
        step_type = step.get('step_type')
        if step_type == 'tool':
            step_type = {'view_file': 'read', 'read_file': 'read', 'list_dir': 'read',
                         'write_to_file': 'edit', 'replace_file_content': 'edit', 'edit_file': 'edit',
                         'run_command': 'command'}.get(info.get('tool_name') or info.get('name'), 'tool')
        stage, label = {'thinking': ('thinking', 'Thinking'), 'reasoning': ('thinking', 'Thinking'),
            'tool': ('using_tool', 'Using tool'), 'read': ('reading', 'Reading files'),
            'read_file': ('reading', 'Reading files'), 'edit': ('writing', 'Editing files'),
            'edit_file': ('writing', 'Editing files'), 'command': ('using_tool', 'Running command'),
            'run_command': ('using_tool', 'Running command')}.get(step_type, (None, None))
    elif subtype in ('compact_boundary', 'compacting') or kind in ('context_compacted', 'compacting'):
        stage, label = 'thinking', 'Compacting context'
    elif kind in ('thread.started', 'turn.started', 'message_start') or item.get('type') == 'reasoning' or block.get('type') == 'thinking':
        stage, label = 'thinking', 'Thinking'
    elif item.get('type') == 'command_execution': stage, label = 'using_tool', 'Running command'
    elif item.get('type') == 'file_change': stage, label = 'writing', 'Editing files'
    elif item.get('type') == 'mcp_tool_call': stage, label = 'using_tool', 'Calling MCP tool'
    elif item.get('type') == 'web_search': stage, label = 'using_tool', 'Searching web'
    elif block.get('type') == 'tool_use':
        tool = block.get('name')
        if tool in ('Read', 'Glob', 'Grep'): stage, label = 'reading', 'Reading files'
        elif tool in ('Write', 'Edit', 'NotebookEdit'): stage, label = 'writing', 'Editing files'
        elif tool == 'Bash': stage, label = 'using_tool', 'Running command'
        elif type(tool) is str and tool.startswith('mcp__'):
            name = tool_name(tool.rsplit('__', 1)[-1])
            stage, label = 'using_tool', 'Calling ' + name if name else 'Calling MCP tool'
        else:
            name = tool_name(tool)
            stage, label = 'using_tool', 'Using ' + name if name else 'Using tool'
    return [{'stage': stage, 'label': label}] if stage else []


STEP_LABELS = {'thinking': {'Thinking', 'Compacting context'},
    'reading': {'Reading files'}, 'writing': {'Writing reply', 'Editing files'},
    'using_tool': {'Using tool', 'Running command', 'Calling MCP tool', 'Searching web'}}


def bounded_steps(values):
    """Closed display vocabulary; no native identifiers, paths or arguments."""
    if type(values) is not list: return []
    result = []
    for value in values[-12:]:
        if type(value) is not dict: continue
        stage, label = value.get('stage'), value.get('label')
        if type(stage) is not str or stage not in STEP_LABELS: continue
        if type(label) is not str or label not in STEP_LABELS[stage]:
            label = {'thinking': 'Thinking', 'reading': 'Reading files',
                     'writing': 'Writing reply', 'using_tool': 'Using tool'}[stage]
        result.append({'stage': stage, 'label': label})
    return result


def finished_steps(values):
    return [step for step in bounded_steps(values) if step['stage'] in ('reading', 'using_tool')
            or step == {'stage': 'writing', 'label': 'Editing files'}]


def base_model(value):
    # Claude names its long-window variant "model[1m]" in some events only.
    return value.split('[', 1)[0] if type(value) is str else None


def percent(used, window):
    return round(100 * used / window, 1) if used is not None and window else None


class Telemetry:
    """One seat's context use: the latest single model call, never a turn total.

    A turn total counts the same context once per call, so it can pass the
    window many times over. `stale` means the sample predates a compaction.
    """
    def __init__(self, provider, initial=None, *, live=True):
        self.provider = provider; self.value = dict(initial) if initial else None; self.live = live

    def sampled_at(self, row):
        stamp = row.get('timestamp')
        if type(stamp) is str and re.fullmatch(r'\d{4}-\d\d-\d\dT[0-9:.]{5,18}(Z|[+-]\d\d:\d\d)', stamp): return stamp
        return now() if self.live else None

    def row(self, value, *, session=None):
        if type(value) is not dict: return self.value
        if self.provider == 'claude' and (value.get('isSidechain') is True or value.get('parent_tool_use_id') is not None or
                session is not None and value.get('sessionId') != session): return self.value
        kind = value.get('type'); subtype = value.get('subtype')
        used = window = model = None; compact = False; compacting = False
        if self.provider == 'codex':
            payload = value.get('payload', {})
            payload = payload if type(payload) is dict else {}
            if kind == 'event_msg' and payload.get('type') == 'token_count':
                info = payload.get('info'); info = info if type(info) is dict else {}
                usage = info.get('last_token_usage'); usage = usage if type(usage) is dict else {}
                used = usage.get('total_tokens'); window = info.get('model_context_window')
            if kind in ('turn_context', 'session_meta'): model = model_name(payload.get('model'))
            compact = kind in ('compacted', 'context_compacted') or payload.get('type') == 'context_compacted'
        elif self.provider == 'claude':
            message = value.get('message'); message = message if type(message) is dict else {}
            if kind == 'assistant':
                usage = message.get('usage'); usage = usage if type(usage) is dict else {}
                parts = [usage.get(k, 0) for k in ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')]
                if 'input_tokens' in usage and all(integer(p) for p in parts): used = sum(parts)
                model = model_name(message.get('model'))
            if kind == 'system' and subtype == 'init': model = model_name(value.get('model'))
            compact = kind == 'system' and subtype == 'compact_boundary'
            compacting = kind == 'system' and subtype == 'compacting'
            if kind == 'result' and type(value.get('modelUsage')) is dict:
                models = value['modelUsage']; current = self.value.get('serving_model') if self.value else None
                # A window counts only for the model that produced the sample.
                same = [m for m in models if current is None or base_model(m) == base_model(current)]
                selected = current if current in models else same[0] if len(same) == 1 else None
                usage = models.get(selected)
                if type(usage) is dict:
                    window = usage.get('contextWindow')
                    if current is None: model = model_name(selected)
        elif self.provider == 'gemini':
            event = value.get('event') or kind
            if event in ('init', 'result', 'PLANNER_RESPONSE'):
                payload = value.get(event) if event in ('init', 'result') else value
                payload = payload if type(payload) is dict else value
                model = model_name(payload.get('model')) or model_name(value.get('model'))
                usage = payload.get('usage') or payload.get('stats') or {}
                usage = usage if type(usage) is dict else {}
                tokens = usage.get('tokens') if type(usage.get('tokens')) is dict else usage
                if event == 'PLANNER_RESPONSE':
                    used = tokens.get('total_tokens', tokens.get('total'))
                    if integer(value.get('input_tokens')):
                        cached = value.get('cache_read_tokens')
                        used = value['input_tokens'] + (cached if integer(cached) else 0)
                window = payload.get('context_window', usage.get('context_window'))
        if not integer(used): used = None
        if not integer(window, 1): window = None
        if used is None and window is None and model is None and not compact and not compacting: return self.value
        current = dict(self.value or {'used': None, 'window': None, 'window_source': 'unknown',
            'percent': None, 'compacted': False, 'compactions': 0, 'serving_model': None,
            'sampled_at': None, 'stale': False, 'updated_at': now()})
        if model is not None and base_model(current['serving_model']) not in (None, base_model(model)):
            current.update(used=None, window=None, window_source='unknown', sampled_at=None, stale=False)
        if window is not None and current['window'] not in (None, window) and used is None:
            # A changed limit is not a new measurement. The first Claude result
            # may supply a previously unknown limit for its preceding sample.
            current.update(used=None, sampled_at=None, stale=False)
        if used is not None: current.update(used=used, sampled_at=self.sampled_at(value), stale=False)
        if window is not None: current.update(window=window, window_source='native')
        if model is not None: current['serving_model'] = model
        if compact: current.update(compacted=True, compactions=current['compactions'] + 1, stale=current['used'] is not None)
        if compacting: current['compacted'] = True
        current['percent'] = percent(current['used'], current['window'])
        current['updated_at'] = now(); self.value = current
        return current


def tail_context(path, provider, *, session=None):
    """Read at most 2 MiB, skipping partial edges, sidechains and malformed rows."""
    path = host.plain(Path(path)); before = path.stat()
    need(path.is_file() and before.st_nlink == 1, 'Linked telemetry file refused.')
    with path.open('rb') as stream:
        start = max(0, before.st_size - TAIL_BYTES); stream.seek(start)
        raw = stream.read(min(before.st_size, TAIL_BYTES))
    after = path.stat()
    need((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino) and after.st_size >= before.st_size,
         'Telemetry file changed.')
    lines = raw.split(b'\n')[:-1]
    if start and lines: lines.pop(0)
    telemetry = Telemetry(provider, live=False)
    for line in lines:
        try: value = json.loads(line)
        except (ValueError, UnicodeError, RecursionError): continue
        telemetry.row(value, session=session)
    return telemetry.value


class TransactionConfig(HybridTeamSetupStore):
    """Use the normal save_slot validation/event chain in an outer transaction."""
    def __init__(self, source, db):
        self.__dict__.update(source.__dict__); self.db = db
    def writer(self): return nullcontext()
    @contextmanager
    def connection(self, *, write=False): yield self.db


class Continuity:
    def __init__(self, workspace):
        self.workspace = workspace; self.runtime = workspace.hybrid
        need(self.runtime.everyday_mode and self.runtime.lifecycle is None)
        self.path = workspace.root / 'seat-lineage.jsonl'
        self.runtime.continuity = self

    def records(self):
        with self.runtime.lock: return self._records()

    def _records(self):
        if self.path.is_symlink(): host.plain(self.path)
        if not self.path.exists(): return []
        host.plain(self.path); need(self.path.stat().st_nlink == 1, 'Linked lineage refused.')
        config = getattr(self.runtime.continuity_local, 'config', self.runtime.config)
        slots = {s['slot_id'] for s in config.read()['slots']}
        records = []
        with self.path.open('rb') as stream:
            while line := stream.readline(65537):
                need(len(line) <= 65536 and line.endswith(b'\n'), 'Incomplete lineage record.')
                value = json.loads(line)
                # An append followed by a failed SQL commit is an inert intent.
                ids = [value['new_slot_id']] if value['kind'] == 'seat_handoff' else value['slot_ids']
                if set(ids) <= slots: records.append(value)
        return records

    def retired(self, sid):
        return any(r['kind'] == 'seat_handoff' and r['old_slot_id'] == sid for r in self.records())

    def view(self, item, native, binding=None):
        records = self.records(); sid = item['slot_id']; ancestors = []; current = sid
        handoffs = [r for r in records if r['kind'] == 'seat_handoff']
        for _ in range(20):
            record = next((r for r in reversed(handoffs) if r['new_slot_id'] == current), None)
            if record is None: break
            ancestors.append({k: record[k] for k in ('slot_id', 'native_session_id', 'resume_command',
                'retired_at', 'reason', 'final_percent', 'final_used', 'handoff_note')})
            current = record['old_slot_id']
        context = self.runtime.contexts.get(sid)
        try:
            path = None; session = None
            if binding is not None and item['provider'] in ('codex', 'claude', 'gemini'):
                path = binding.get('transcript'); session = binding.get('transcript_session')
            elif native and item['provider'] == 'codex':
                rows = self.runtime.catalog._codex_rows(native)
                if len(rows) == 1:
                    candidate = Path(rows[0]['rollout_path'])
                    root = host.plain(self.runtime.catalog.home / '.codex' / 'sessions')
                    candidate = host.plain(candidate)
                    if candidate.is_relative_to(root) and candidate.name.endswith(native + '.jsonl'): path = candidate
            if path:
                sampled = tail_context(path, item['provider'], session=session)
                if sampled:
                    if context:
                        sampled['compactions'] = max(sampled['compactions'], context['compactions'])
                        sampled['compacted'] = sampled['compacted'] or context['compacted']
                        # The bounded transcript and live stream can observe
                        # different model/window generations. Keep the tail's
                        # measured pair intact; missing evidence stays unknown.
                        # Counts are display history, never a freshness clock.
                        # Trust also consumes the last observed model. Retain
                        # that identity independently of the measured pair.
                        if sampled['serving_model'] is None:
                            sampled['serving_model'] = context['serving_model']
                    context = sampled
                    self.runtime.context(sid, sampled)
        except (OSError, ValueError, sqlite3.Error): pass
        return {'context': dict(context) if context else None, 'lineage': ancestors,
                'retired': any(r['old_slot_id'] == sid for r in handoffs)}

    @contextmanager
    def transaction(self):
        runtime = self.runtime; config = runtime.config
        with self.workspace.relay.lock, runtime.lock, config.writer():
            need(self.workspace.health()['state'] == 'RUNNING', 'Workspace is paused.', 'unavailable', 503)
            with runtime.connection(): pass  # Validate the message schema before borrowing.
            if not config.path.exists(): config._initialize()
            config.guard(); host.plain(runtime.path)
            db = sqlite3.connect(config.path.as_uri() + '?mode=rw', uri=True, isolation_level=None, timeout=2)
            try:
                db.execute('PRAGMA trusted_schema=OFF'); db.execute('PRAGMA recursive_triggers=ON')
                db.execute('PRAGMA foreign_keys=ON'); db.execute('PRAGMA synchronous=FULL')
                db.execute('ATTACH DATABASE ? AS continuity_messages', (runtime.path.as_uri() + '?mode=rw',))
                need(all(db.execute('PRAGMA ' + name + '.journal_mode').fetchone()[0] == 'delete'
                         for name in ('main', 'continuity_messages')), 'Continuity requires rollback journals.')
                db.execute('PRAGMA continuity_messages.synchronous=FULL')
                db.execute('BEGIN IMMEDIATE')
                local = runtime.continuity_local; local.db = db; local.config = TransactionConfig(config, db)
                yield local.config, db
                runtime.guard('save_commit'); config.guard()
                db.execute('COMMIT')
            finally:
                runtime.continuity_local.__dict__.clear()
                if db.in_transaction: db.execute('ROLLBACK')
                db.close()

    def append(self, record):
        host.plain(self.path.parent)
        if self.path.exists() or self.path.is_symlink():
            host.plain(self.path); need(self.path.stat().st_nlink == 1, 'Linked lineage refused.')
        raw = (json.dumps(record, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
        need(len(raw) <= 65536, 'Lineage record exceeds its bound.')
        with self.path.open('ab') as stream:
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())

    def save_slot(self, config, room, value):
        sid = str(uuid.uuid4()); state = config.read()
        config.save_slot({'operation_id': str(uuid.uuid4()), 'expected_revision': state['revision'], 'expected_rev': 0,
            'slot': {**value, 'room_id': room, 'slot_id': sid, 'mode': 'new_chat', 'binding_id': None}})
        item = next(s for s in config.read()['slots'] if s['slot_id'] == sid)
        self.runtime.admit_slot(item)
        return sid

    def seed(self, room, ids, body):
        mid = str(uuid.uuid4())
        self.runtime.submit({'schema': 'ade-message-send/3', 'id': mid, 'room_id': room, 'text': body,
            'slot_ids': sorted(ids), 'room_sharing': len(ids) >= 2, 'attachments': [], 'memory_preview_id': None})
        return mid

    def handoff(self, body):
        exact(body, {'room_id', 'slot_id', 'summary', 'reason', 'submit_seed'})
        room = identifier(body['room_id']); sid = identifier(body['slot_id']); summary = text(body['summary'], 12000)
        need(len(summary.encode()) <= 12000, 'Summary exceeds 12000 UTF-8 bytes.')
        need(body['reason'] in ('manual', 'checkpoint', 'threshold_confirmed', 'threshold_auto'))
        need(type(body['submit_seed']) is bool)
        with self.transaction() as (config, db):
            need(self.workspace.relay.status(room)['state'] not in ('RUNNING', 'PAUSED_LIMIT'), 'Stop the room relay first.', 'conflict', 409)
            item = self.runtime.roster(room, [sid])[sid]
            need(item['mode'] == 'new_chat', 'Only fresh seats can hand off.', 'conflict', 409)
            need(db.execute('SELECT 1 FROM conversations WHERE id=? AND archived=0', (room,)).fetchone() is not None, 'Room is unavailable.', 'conflict', 409)
            mids = [r[0] for r in db.execute('SELECT message_id FROM slot_deliveries WHERE slot_id=?', (sid,))]
            need(all(store.state(db, mid, sid) in store.TERMINAL for mid in mids), 'Seat has an unfinished turn.', 'conflict', 409)
            status = self.workspace.slot_status(item)
            successor = self.save_slot(config, room, {k: item[k] for k in
                ('teammate_id', 'provider', 'model', 'workspace_id', 'overrides')} |
                {'access_level': item.get('access_level', 'read_only')})
            self.workspace.trust.inherit(sid, successor)
            seed = None
            if body['submit_seed'] and summary.strip():
                seed = self.seed(room, [successor], '[Cairn seat handoff · ' + item['snapshot']['name'] +
                    ' · Fresh context]\n\nContinue seamlessly from your previous session in this room. Summary of prior work:\n\n' +
                    summary + '\n\nAcknowledge briefly in 1-2 lines that you are oriented and ready.')
            usage = status['context'] or {}
            if usage.get('stale'): usage = {}  # Measured before a compaction: not where this seat ended.
            self.append({'kind': 'seat_handoff', 'room_id': room, 'old_slot_id': sid, 'new_slot_id': successor,
                'slot_id': sid, 'native_session_id': status['native_session_id'], 'resume_command': status['resume_command'],
                'retired_at': now(), 'reason': body['reason'], 'final_percent': usage.get('percent'),
                'final_used': usage.get('used'), 'handoff_note': summary[:2000]})
            result = {'room_id': room, 'old_slot_id': sid, 'new_slot_id': successor,
                'archived_resume_command': status['resume_command'], 'seed_message_id': seed, 'revision': config.read()['revision']}
        self.workspace.notify_saved(); return result

    def branch(self, body):
        exact(body, {'source_room_id', 'title', 'seed_note_id', 'seed_text', 'slots', 'send_seed'})
        source = identifier(body['source_room_id']); title = text(body['title'], 80, blank=False)
        seed_text = text(body['seed_text'], 12000); note = body['seed_note_id']
        need(len(seed_text.encode()) <= 12000, 'Seed exceeds 12000 UTF-8 bytes.')
        need(note is None or type(note) is str and re.fullmatch(r'[0-9a-f]{8,64}', note))
        need(type(body['send_seed']) is bool and type(body['slots']) is list and 1 <= len(body['slots']) <= 16)
        for value in body['slots']: exact(value, {'teammate_id', 'provider', 'model', 'workspace_id', 'access_level', 'overrides'})
        with self.transaction() as (config, db):
            original = db.execute('SELECT title FROM conversations WHERE id=?', (source,)).fetchone()
            need(original is not None, 'Source room is missing.', 'conflict', 409)
            room = str(uuid.uuid4()); db.execute('INSERT INTO conversations VALUES(?,?,?,0)', (room, title, now()))
            ids = sorted(self.save_slot(config, room, value) for value in body['slots']); seed = None
            if body['send_seed'] and (note or seed_text.strip()):
                prompt = '[Cairn branch · From ' + original[0] + (' · Note ' + note if note else '') + ']\n\n'
                prompt += seed_text + ('\n\n' if seed_text.strip() and note else '')
                if note: prompt += 'Read Cairn note ' + note + ' via cairn_read to orient on this branch.'
                seed = self.seed(room, ids, prompt)
            self.append({'kind': 'room_branch', 'room_id': room, 'source_room_id': source, 'title': title,
                'slot_ids': ids, 'seed_note_id': note, 'created_at': now()})
            result = {'room_id': room, 'source_room_id': source, 'title': title, 'slot_ids': ids,
                'seed_message_id': seed, 'revision': config.read()['revision']}
        self.workspace.notify_saved(); return result
