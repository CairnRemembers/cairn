"""Explicit memory previews, bound to exact room slots and retrieval provenance.

The trusted enrolled reader owns retrieval. This module never opens a vault,
chooses a database, or regenerates memory during an idempotent message retry.
"""
import copy
import hashlib
import math
import threading
import time
import uuid
from m2c_admission import need, exact, identifier, digest, encode, text


class Enrolled:
    """Server-selected mapping to the existing read-only context application.

    Rechecking repeats the bounded enrolled retrieval and compares the complete
    evidence digest. No default vault, implicit account or browser binding ID.
    """
    def __init__(self, application, roster, mapping, guard):
        self.application,self.roster,self.mapping,self.guard=application,roster,dict(mapping),guard

    def _read(self, binding, revision, query, tokens):
        self.guard('native_capture_audit')
        value=self.application.preview(binding,revision,query,tokens)
        self.guard('native_capture_audit')
        return value

    def retrieve(self, request):
        self.guard('native_capture_audit')
        slots={s['slot_id']:s for s in self.roster(request['room_id'])['slots']}
        selected=[slots[s] for s in request['slot_ids']]
        bindings={self.mapping.get(s['workspace_id']) for s in selected}
        need(len(bindings)==1 and None not in bindings,
             'Selected slots need one explicitly enrolled memory scope.', 'unavailable',503)
        binding=next(iter(bindings));options=self.application.options()
        need(options['enabled'] is True,'Memory enrollment is unavailable.','unavailable',503)
        row=next((r for r in options['bindings'] if r['id']==binding),None)
        need(row is not None,'Memory binding is unavailable.','unavailable',503)
        query=row['project'] if request['mode']=='project' else request['query']
        value=self._read(binding,options['revision'],query,request['tokens'])
        selection={k:value['binding'][k] for k in ('id','revision','query','tokens')}
        return {'rendered':value['rendered'],'source_ids':value['source_ids'],
            'provenance':{'reader':value['provenance'],'selection':selection,
                          'account':row['account'],'project':row['project']},
            'revision':digest(value),'tokens_used':(len(value['rendered'].encode())+3)//4}

    def recheck(self, result):
        s=result['provenance']['selection']
        value=self._read(s['id'],s['revision'],s['query'],s['tokens'])
        return (digest(value)==result['revision'] and value['rendered']==result['rendered']
                and value['source_ids']==result['source_ids'])


class Previews:
    def __init__(self, roster, retrieve, recheck, *, clock=time.time, lifetime=120):
        need(callable(roster) and callable(retrieve) and callable(recheck) and callable(clock))
        need(type(lifetime) is int and 1 <= lifetime <= 300)
        self.roster, self.retrieve, self.recheck = roster, retrieve, recheck
        self.clock, self.lifetime = clock, lifetime
        self.lock = threading.RLock()
        self.items = {}

    def _selection(self, room_id, ids):
        identifier(room_id)
        need(type(ids) is list and 1 <= len(ids) <= 16 and len(set(ids)) == len(ids))
        for sid in ids: identifier(sid)
        value = self.roster(room_id)
        need(type(value) is dict and type(value.get('slots')) is list, 'Room selection is unavailable.', 'conflict', 409)
        selected = {s['slot_id']: s for s in value['slots'] if s['slot_id'] in ids}
        need(set(selected) == set(ids) and all(s.get('room_id') == room_id for s in selected.values()),
             'Room selection changed.', 'conflict', 409)
        # Display-only native activity does not invalidate a configuration preview.
        selected = {sid: {k: v for k, v in selected[sid].items() if k != 'status'} for sid in sorted(selected)}
        return digest(selected)

    def create(self, request):
        exact(request, {'room_id', 'slot_ids', 'mode', 'query', 'tokens'})
        need(request['mode'] in ('project', 'query') and type(request['tokens']) is int
             and request['tokens'] in (800, 2000, 4000))
        text(request['query'], 4000, blank=request['mode'] == 'project')
        selected = self._selection(request['room_id'], request['slot_ids'])
        result = self.retrieve(copy.deepcopy(request))
        exact(result, {'rendered', 'source_ids', 'provenance', 'revision', 'tokens_used'})
        text(result['rendered'], 32000)
        need(type(result['tokens_used']) is int and 0 <= result['tokens_used'] <= request['tokens'],
             'Memory reader exceeded the selected budget.', 'unavailable', 503)
        need(type(result['source_ids']) is list and all(type(s) is str for s in result['source_ids'])
             and type(result['provenance']) is dict and type(result['revision']) is str
             and len(encode(result)) <= 49152, 'Memory provenance is unavailable.', 'unavailable', 503)
        need(self._selection(request['room_id'], request['slot_ids']) == selected
             and self.recheck(copy.deepcopy(result)) is True, 'Memory preview changed. Preview again.', 'conflict', 409)
        stamp = self.clock()
        need(type(stamp) in (int, float) and math.isfinite(stamp), 'Preview clock is unavailable.', 'unavailable', 503)
        value = {**copy.deepcopy(result), 'preview_id': str(uuid.uuid4()),
                 'room_id': request['room_id'], 'slot_ids': sorted(request['slot_ids']),
                 'mode': request['mode'], 'query': request['query'], 'tokens': request['tokens'],
                 'selection_sha256': selected, 'created_at': stamp, 'expires_at': stamp + self.lifetime,
                 'rendered_sha256': hashlib.sha256(result['rendered'].encode()).hexdigest()}
        with self.lock:
            self.items = {key: item for key, item in self.items.items() if item['expires_at'] > stamp}
            need(len(self.items) < 64, 'Too many pending previews. Wait briefly.', 'busy', 429)
            self.items[value['preview_id']] = value
        return copy.deepcopy(value)

    def resolve(self, preview_id, room_id, slot_ids):
        if preview_id is None:
            return None  # Off performs no retrieval, selection read, or recheck.
        identifier(preview_id)
        with self.lock:
            value = copy.deepcopy(self.items.get(preview_id))
        now = self.clock()
        need(value is not None and type(now) in (int, float) and math.isfinite(now)
             and value['created_at'] <= now < value['expires_at']
             and value['room_id'] == room_id and value['slot_ids'] == sorted(slot_ids),
             'Memory preview expired or selection changed.', 'conflict', 409)
        need(self._selection(room_id, slot_ids) == value['selection_sha256'],
             'Slot settings changed after the memory preview.', 'conflict', 409)
        result = {k: value[k] for k in ('rendered', 'source_ids', 'provenance', 'revision', 'tokens_used')}
        need(self.recheck(result) is True, 'Memory sources changed. Preview again.', 'conflict', 409)
        return value
