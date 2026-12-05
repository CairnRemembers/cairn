"""Everyday-only seat standing and native-model fallback evidence."""
import json
import os
from pathlib import Path
import re
import uuid

import platform_api as host
from m2c_admission import exact, identifier, need, encode
from m2d_continuity import model_name

LIMIT = 256 << 10
TIERS = ('trusted', 'advisory', 'sandbox')
RANKS = ((1, r'(haiku|flash|mini|nano|lite|small)'),
         (2, r'(sonnet|gpt-4o|gpt-4\.1)'), (3, r'(opus|pro|gpt-5|o3|o1|neon|ultra)'))


def model_rank(name):
    if type(name) is not str: return None
    for rank, pattern in RANKS:
        if re.search(r'(?:^|[-_.:/])' + pattern + r'(?:$|[-_.:/0-9])', name, re.I): return rank
    return None


class Trust:
    def __init__(self, workspace):
        self.workspace, self.runtime = workspace, workspace.hybrid
        need(self.runtime.everyday_mode and self.runtime.lifecycle is None)
        self.path = Path(workspace.root) / 'seat-trust.json'
        self.runtime.trust = self

    def read(self):
        if self.path.is_symlink(): host.plain(self.path)
        if not self.path.exists(): return {'enabled': True, 'seats': {}}
        with host.pinned_file(self.path) as stream:
            need(os.fstat(stream.fileno()).st_nlink == 1, 'Linked trust file refused.')
            raw = stream.read(LIMIT + 1)
        need(len(raw) <= LIMIT, 'Seat trust exceeds its bound.')
        from m2c_http import strict_body
        value = strict_body(raw); exact(value, {'enabled', 'seats'})
        need(type(value['enabled']) is bool and type(value['seats']) is dict)
        for sid, seat in value['seats'].items():
            identifier(sid); exact(seat, {'configured_tier', 'baseline_model'})
            need(seat['configured_tier'] in TIERS)
            need(seat['baseline_model'] is None or model_name(seat['baseline_model']) is not None)
        return value

    def write(self, value):
        raw = encode(value); need(len(raw) <= LIMIT, 'Seat trust exceeds its bound.')
        with host.directory(self.path.parent):
            if self.path.exists() or self.path.is_symlink():
                need(host.plain(self.path).stat().st_nlink == 1, 'Linked trust file refused.')
            stage = self.path.with_name('.seat-trust-' + uuid.uuid4().hex + '.tmp')
            try:
                with stage.open('xb') as stream:
                    stream.write(raw); stream.flush(); os.fsync(stream.fileno())
                if self.path.exists() or self.path.is_symlink():
                    need(host.plain(self.path).stat().st_nlink == 1, 'Linked trust file refused.')
                os.replace(stage, self.path)
            finally:
                if stage.exists(): stage.unlink()

    def view(self, item, serving=None):
        with self.runtime.lock:
            value = self.read(); sid = identifier(item['slot_id'])
            seat = value['seats'].get(sid, {'configured_tier': 'trusted', 'baseline_model': None})
            expected = model_name(item['snapshot'].get('model'))
            serving = model_name(serving)
            if model_rank(expected) is None and seat['baseline_model'] is None and model_rank(serving) is not None:
                seat = {**seat, 'baseline_model': serving}; value['seats'][sid] = seat
                self.write(value)
            ref = expected if model_rank(expected) is not None else seat['baseline_model']
            sr, rr = model_rank(serving), model_rank(ref)
            fallback = bool(serving and ref and sr is not None and rr is not None and sr < rr)
            effective = ('trusted' if not value['enabled'] else 'advisory'
                         if seat['configured_tier'] == 'trusted' and fallback else seat['configured_tier'])
            return {'enabled': value['enabled'], 'configured_tier': seat['configured_tier'],
                'effective_tier': effective, 'expected_model': expected, 'baseline_model': seat['baseline_model'],
                'serving_model': serving, 'fallback_detected': fallback,
                'fallback_reason': 'SILENT FALLBACK from ' + ref + ' to ' + serving if fallback else None}

    def inherit(self, old, new):
        with self.runtime.lock:
            value = self.read()
            value['seats'][identifier(new)] = {'configured_tier': value['seats'].get(identifier(old), {}).get('configured_tier', 'trusted'),
                                             'baseline_model': None}
            self.write(value)

    def set_slot(self, body):
        exact(body, {'room_id', 'slot_id', 'trust_tier'})
        room, sid = identifier(body['room_id']), identifier(body['slot_id'])
        need(body['trust_tier'] in TIERS)
        with self.workspace.relay.lock, self.runtime.lock:
            need(self.workspace.health()['state'] == 'RUNNING', 'Workspace is paused.', 'unavailable', 503)
            item = self.runtime.roster(room, [sid])[sid]
            value = self.read(); seat = value['seats'].get(sid, {'baseline_model': None})
            value['seats'][sid] = {**seat, 'configured_tier': body['trust_tier']}; self.write(value)
            serving = (self.runtime.contexts.get(sid) or {}).get('serving_model')
            return {'room_id': room, 'slot_id': sid, 'trust': self.view(item, serving)}

    def set_policy(self, body):
        exact(body, {'enabled'}); need(type(body['enabled']) is bool)
        with self.workspace.relay.lock, self.runtime.lock:
            need(self.workspace.health()['state'] == 'RUNNING', 'Workspace is paused.', 'unavailable', 503)
            value = self.read(); value['enabled'] = body['enabled']; self.write(value)
            return {'enabled': value['enabled']}
