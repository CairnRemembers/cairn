"""Offline N5 adapter slice. No HTTP, admission, maintenance or dispatch wiring."""
import base64
import math
import sqlite3
import threading
import time
import uuid
from snapshot_read import Changed, BudgetExceeded, encode

# Deliberately incomplete public model. Observation payloads need a separate
# reviewed reply extractor. Never expose generic raw field/page endpoints.
PUBLIC = {
    'messages': ('id', 'created', 'body', 'recipients', 'origin', 'author'),
    'deliveries': ('message_id', 'recipient', 'state'),
    'observations': ('message_id', 'recipient', 'source_sha'),
    'attachments': ('message_id', 'position', 'name', 'mime', 'sha256', 'size'),
}
CHUNKABLE = frozenset({('messages', 'body')})


def scalar(field):
    kind = field['type']
    if field['state'] == 'NULL':
        return {'state': 'COMPLETE', 'type': 'null', 'value': None}
    if field['state'] == 'DEFERRED':
        return {'state': 'DEFERRED', 'type': kind, 'bytes': field['bytes']}
    raw = base64.b64decode(field['base64'], validate=True)
    if kind == 'text': value = raw.decode('utf-8', errors='strict')
    elif kind == 'integer': value = int(raw.decode('ascii'))
    elif kind == 'real':
        value = float(raw.decode('ascii'))
        if not math.isfinite(value): raise ValueError('nonfinite_scalar')
    elif kind == 'blob':
        return {'state': 'UNSUPPORTED', 'type': 'blob', 'bytes': len(raw)}
    else: raise ValueError('unknown_scalar')
    return {'state': 'COMPLETE', 'type': kind, 'value': value}


class View:
    """One thread-affine reader/view, server-owned cursors, finite lifetime/work.

    revision is an already-admitted seat/config epoch, not client authority.
    current_revision must come from the future trusted server admission layer.
    Only explicit owner refresh may create another view after a terminal state.
    """
    def __init__(self, reader, revision, *, max_invalidations=2, max_calls=128,
                 ttl=60, clock=time.monotonic):
        if not isinstance(revision, str) or not revision: raise ValueError('revision')
        if type(max_invalidations) is not int or not 0 <= max_invalidations <= 3:
            raise ValueError('invalidations')
        if type(max_calls) is not int or not 1 <= max_calls <= 256: raise ValueError('calls')
        if type(ttl) not in (int, float) or not 0 < ttl <= 120: raise ValueError('ttl')
        self.reader, self.revision, self.clock = reader, revision, clock
        self.deadline = clock() + ttl
        self.owner = threading.get_ident()
        self.max_invalidations, self.max_calls = max_invalidations, max_calls
        self.invalidations = self.calls = 0
        self.generation = uuid.uuid4().hex
        self.token = None
        self.cursors = {}
        self.terminal = None

    def _result(self, state, **values):
        result = dict(schema='ade-public-page/1', state=state,
                      generation=self.generation, **values)
        if len(encode(result)) > self.reader.limits.response_bytes:
            self.terminal = 'READ_LIMIT'
            return dict(schema='ade-public-page/1', state='READ_LIMIT', generation=self.generation)
        return result

    def _admit(self, generation, current_revision):
        if threading.get_ident() != self.owner: raise RuntimeError('view_thread_affinity')
        if self.terminal: return self._result(self.terminal)
        if current_revision != self.revision or self.clock() >= self.deadline:
            self.terminal = 'VIEW_EXPIRED'
            return self._result(self.terminal)
        if generation != self.generation: return self._result('STALE_GENERATION', discard_previous=True)
        if self.calls >= self.max_calls:
            self.terminal = 'READ_LIMIT'
            return self._result(self.terminal)
        self.calls += 1

    def _changed(self):
        self.invalidations += 1
        self.generation = uuid.uuid4().hex
        self.token = None
        self.cursors.clear()
        if self.invalidations > self.max_invalidations:
            self.terminal = 'STILL_CHANGING'
        return self._result(self.terminal or 'RESET_REQUIRED', discard_previous=True)

    def page(self, table, *, generation, current_revision):
        if table not in PUBLIC: raise ValueError('public_table_not_allowed')
        refusal = self._admit(generation, current_revision)
        if refusal: return refusal
        after, through = self.cursors.get(table, (0, None))
        try:
            raw = self.reader.page(table, after=after, through=through, token=self.token)
            rows = [{'rowid': row['rowid'], 'fields': {
                name: scalar(row['fields'][name]) for name in PUBLIC[table]
            }} for row in raw['rows']]
            self.token = raw['token']
            self.cursors[table] = (raw['next_after'], raw['through'])
            return self._result('PAGE', table=table, rows=rows, has_more=raw['has_more'])
        except Changed: return self._changed()
        except BudgetExceeded:
            self.terminal = 'READ_LIMIT'
            return self._result(self.terminal)
        except (sqlite3.Error, ValueError, KeyError, UnicodeError):
            self.terminal = 'READ_ERROR'
            return self._result(self.terminal)

    def field(self, table, rowid, column, *, offset, generation, current_revision):
        if (table, column) not in CHUNKABLE: raise ValueError('public_field_not_allowed')
        refusal = self._admit(generation, current_revision)
        if refusal: return refusal
        # No field access before that row has been admitted in this generation.
        after, _ = self.cursors.get(table, (0, None))
        if type(rowid) is not int or not 0 < rowid <= after or self.token is None:
            raise ValueError('page_required')
        try:
            raw = self.reader.field(table, rowid, column, offset=offset, token=self.token)
            return self._result('FIELD', table=table, rowid=rowid, column=column,
                **{k: raw[k] for k in ('type', 'total_bytes', 'offset', 'next_offset', 'has_more', 'base64')})
        except Changed: return self._changed()
        except BudgetExceeded:
            self.terminal = 'READ_LIMIT'
            return self._result(self.terminal)
        except (sqlite3.Error, ValueError, KeyError):
            self.terminal = 'READ_ERROR'
            return self._result(self.terminal)

    def close(self):
        if threading.get_ident() != self.owner: raise RuntimeError('view_thread_affinity')
        self.terminal = 'VIEW_CLOSED'
        self.reader.close()
