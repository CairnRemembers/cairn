"""Owner-authorized Everyday baton collaboration. No persistence/startup replay."""
import copy
import re
import threading
import uuid

from m2c_admission import exact, identifier, need, text
import message_store_v3 as store

SUCCESS = frozenset(('COMPLETED_UNVERIFIED', 'REPLIED'))
CANCELLED = frozenset(('INTERRUPTED', 'NOT_SENT'))
FAILED = frozenset(('UNAVAILABLE', 'DELIVERY_UNKNOWN', 'SOURCE_CONFLICT'))
ACTIVE = frozenset(('RUNNING', 'PAUSED_LIMIT'))


def suffix(names):
    return ('\n\n[Cairn collaboration: Teammates in this room: ' + ', '.join(names.values()) +
            ". Only pass the baton if another teammate's input or review is useful (or asked for). "
            'To hand off next, end your reply with a standalone final line "NEXT: <Name>" '
            '(or "NEXT: ALL"). Otherwise omit NEXT: (or end with "DONE") to return to the owner. '
            'Put NEXT: <Name> (or DONE) on the very final line, after any sign-off or quote.]')


def parse_reply(body, sender, names):
    lines = body.rstrip().splitlines()
    control = None; removed = set(); match = None
    for index in [i for i, line in enumerate(lines) if line.strip()][-3:][::-1]:
        last = re.sub(r'^[*_.\s]+|[*_.\s]+$', '', re.sub(r'`|\*\*|__', '', lines[index]))
        if re.fullmatch(r'HANDOFF_READY:\s*.*', last, re.IGNORECASE):
            removed.add(index)
            continue
        candidate = re.fullmatch(r'NEXT:\s*(.+)', last, re.IGNORECASE)
        if candidate or last.casefold() == 'done':
            removed.add(index)
            if control is None: control, match = last, candidate
            continue
        if last.startswith(('>', '"', '“')) or ' — ' in last: continue
        break
    quote = '\n'.join(line for i, line in enumerate(lines) if i not in removed).rstrip()
    if match is None: return [], quote
    requested = match[1].strip().lstrip('@').strip().casefold()
    if requested in ('all', 'everyone', 'teammates'):
        targets = [sid for sid in names if sid != sender]
    else:
        parts = {part.strip().lstrip('@').strip().casefold()
                 for part in re.split(r',|\+|&|\s+and\s+', requested, flags=re.IGNORECASE)}
        parts -= {'none', 'owner', 'user'}
        targets = [sid for sid, name in names.items() if sid != sender and name.strip().casefold() in parts]
    return sorted(targets), quote


def clipped(value, budget):
    # Preserve UTF-8 and the per-sender character cap, marking any truncation.
    short = value[:6000].encode()[:budget].decode('utf-8', 'ignore')
    if short == value: return short
    if budget < 3: return ''
    short = short[:5999].encode()[:budget-3].decode('utf-8', 'ignore').rstrip()
    if ' ' in short: short = short.rsplit(' ', 1)[0]
    return short + '…'


def handoff(hop, senders, targets, replies, names, trusts=None):
    trusts = trusts or {}
    senders = [s for s in senders if not (trusts.get(s, {}).get('enabled') and
                                         trusts[s]['effective_tier'] == 'sandbox')]
    details = {'from_slot_ids': list(senders), 'from_names': [names[s] for s in senders],
               'to_slot_ids': list(targets), 'to_names': [names[s] for s in targets]}
    heading = (f"[Cairn handoff · Hop {hop} · {', '.join(details['from_names'])} → "
               f"{', '.join(details['to_names'])}]\n\n")
    ending = '\n\nRespond directly to the handoff above.' + suffix(names)
    labels = []
    for sid in senders:
        trust = trusts.get(sid, {}); label = names[sid]
        if trust.get('enabled') and trust['effective_tier'] == 'advisory':
            model = trust.get('serving_model') or 'unverified model'
            evidence = (trust['fallback_reason'] if trust.get('fallback_detected')
                        else 'serving ' + model)
            label += (' [Advisory · ' + evidence +
                      ' — unverified contributor claims; verify directly against files/tests before agreeing or acting]')
        labels.append(label + ' wrote:\n')
    budget = 24000 - len((heading + '\n\n'.join(labels) + ending).encode())
    need(budget >= 0, 'Room names exceed the handoff text bound.')
    sections = []
    for index, sid in enumerate(senders):
        quote = clipped(replies[sid], budget // (len(senders)-index))
        budget -= len(quote.encode())
        sections.append(labels[index] + quote)
    return {'slot_ids': list(targets), 'text': heading + '\n\n'.join(sections) + ending,
            'last_handoff': details}


class Relay:
    def __init__(self, workspace):
        need(workspace.hybrid.everyday_mode and workspace.hybrid.lifecycle is None,
             'Relay requires Everyday mode.', 'unavailable', 503)
        self.workspace = workspace
        self.runtime = workspace.hybrid
        self.lock = threading.RLock()
        self.rooms = {}
        self.closed = False

    def available(self, *, stopping=False):
        allowed = ('RUNNING', 'UNCLEAN') if stopping else ('RUNNING',)
        need(not self.closed and not self.workspace.stopped.is_set()
             and self.workspace.health()['state'] in allowed,
             'Workspace is paused.', 'unavailable', 503)

    @staticmethod
    def payload(room, slots, words, memory=None):
        return {'schema': 'ade-message-send/3', 'id': str(uuid.uuid4()),
                'room_id': room, 'slot_ids': list(slots), 'text': words,
                'attachments': [], 'room_sharing': len(slots) >= 2, 'memory_preview_id': memory}

    def names(self, room, slots, *, admit=False):
        rows = self.runtime.roster(room, slots)
        if admit:
            for item in rows.values(): self.runtime.admit_slot(item)
        return {sid: rows[sid]['snapshot']['name'] for sid in sorted(rows)}

    def trusts(self, room, slots):
        return {sid: self.workspace.slot_status(item)['trust']
                for sid, item in self.runtime.roster(room, slots).items()}

    def isolate(self, payload):
        if len(payload['slot_ids']) >= 2 and any(t['enabled'] and t['effective_tier'] == 'sandbox'
                for t in self.trusts(payload['room_id'], payload['slot_ids']).values()):
            payload['room_sharing'] = False
        return payload

    @staticmethod
    def receipt(relay):
        return copy.deepcopy({key: relay[key] for key in
            ('relay_id', 'room_id', 'hop', 'max_hops', 'active_slot_ids', 'last_handoff', 'state')} | {
                'message_id': relay['active_message_id']})

    @staticmethod
    def finish(relay, state):
        relay.update(state=state, pending_handoff=None)

    def start(self, body):
        exact(body, {'room_id', 'slot_ids', 'room_slot_ids', 'text', 'max_hops', 'memory_preview_id'})
        room = identifier(body['room_id'])
        slots = body['slot_ids']
        room_slots = body['room_slot_ids']
        for ids, minimum in ((room_slots, 2), (slots, 1)):
            need(type(ids) is list and minimum <= len(ids) <= 16, 'Invalid room or addressed slot count.')
            for sid in ids: identifier(sid)
            need(len(set(ids)) == len(ids), 'Duplicate slot.')
        need(set(slots) <= set(room_slots), 'Addressed slots must belong to this room.')
        maximum = body['max_hops']
        need(maximum is None or type(maximum) is int and 1 <= maximum <= 100, 'Choose one to one hundred hops, or Unlimited.')
        text(body['text'], 20000, blank=False)
        need(len(body['text'].encode()) <= 20000, 'Owner text exceeds its bound.')
        if body['memory_preview_id'] is not None: identifier(body['memory_preview_id'])
        with self.lock:
            self.available()
            need(self.rooms.get(room, {}).get('state') not in ACTIVE,
                 'This room already has an active relay.', 'conflict', 409)
            names = self.names(room, room_slots, admit=True)
            payload = self.payload(room, sorted(slots), body['text'] + suffix(names), body['memory_preview_id'])
            self.isolate(payload)
            self.runtime.submit(payload)
            relay = {'relay_id': str(uuid.uuid4()), 'room_id': room, 'room_slot_ids': sorted(room_slots),
                     'max_hops': maximum, 'hop_limit': maximum, 'hop': 1, 'active_slot_ids': payload['slot_ids'],
                     'active_message_id': payload['id'], 'state': 'RUNNING', 'pending_handoff': None, 'last_handoff': None}
            self.rooms[room] = relay
            self.workspace.notify_saved()
            return self.receipt(relay)

    def status(self, room):
        identifier(room)
        with self.lock:
            relay = self.rooms.get(room, {'relay_id': None, 'hop': 0, 'max_hops': None,
                                         'active_slot_ids': [], 'last_handoff': None, 'state': 'IDLE'})
            return copy.deepcopy({key: relay[key] for key in
                ('relay_id', 'hop', 'max_hops', 'active_slot_ids', 'last_handoff', 'state')} | {
                'room_id': room, 'active': relay['state'] == 'RUNNING', 'paused': relay['state'] == 'PAUSED_LIMIT'})

    def submit_handoff(self, relay, pending):
        self.available()
        # A paused handoff can outlive a trust toggle or new native telemetry.
        # Reframe from the retained finals at the actual submission boundary.
        if pending.get('last_handoff') is not None:
            with self.runtime.lock:
                names = self.names(relay['room_id'], relay['room_slot_ids'])
                trusts = self.trusts(relay['room_id'], relay['room_slot_ids'])
                with self.runtime.connection() as db:
                    finals = dict(db.execute('SELECT slot_id,body FROM slot_finals WHERE message_id=?',
                                             (relay['active_message_id'],)))
                senders = []; replies = {}; targets = set()
                for sid in pending['last_handoff']['from_slot_ids']:
                    if trusts[sid]['enabled'] and trusts[sid]['effective_tier'] == 'sandbox': continue
                    selected, replies[sid] = parse_reply(finals[sid], sid, names)
                    if selected: senders.append(sid); targets.update(selected)
                if not targets:
                    self.finish(relay, 'COMPLETED')
                    return
                pending = handoff(relay['hop']+1, senders, sorted(targets), replies, names, trusts)
        payload = self.payload(relay['room_id'], pending['slot_ids'], pending['text'])
        self.isolate(payload)
        try: self.runtime.submit(payload)
        except Exception:
            self.finish(relay, 'ERROR')
            raise
        relay.update(hop=relay['hop']+1, active_message_id=payload['id'], active_slot_ids=payload['slot_ids'],
                     last_handoff=pending['last_handoff'], pending_handoff=None, state='RUNNING')

    def resume(self, body):
        exact(body, {'room_id'}); room = identifier(body['room_id'])
        with self.lock:
            self.available()
            relay = self.rooms.get(room)
            need(relay is not None and relay['state'] == 'PAUSED_LIMIT' and relay['pending_handoff'] is not None,
                 'This room has no paused handoff.', 'conflict', 409)
            limit = (relay['hop_limit'] if relay['hop_limit'] is not None else relay['hop']) + (relay['max_hops'] or 12)
            self.submit_handoff(relay, relay['pending_handoff'])
            relay['hop_limit'] = limit
            self.workspace.notify_saved()
            return self.receipt(relay)

    def running(self):
        with self.lock: return any(r['state'] == 'RUNNING' for r in self.rooms.values())

    def states(self, relay):
        with self.runtime.connection() as db:
            return {sid: store.state(db, relay['active_message_id'], sid) for sid in relay['active_slot_ids']}

    def no_final(self, relay):
        """A teammate that ended without a reply failed; the owner did not stop it."""
        with self.runtime.connection() as db:
            return any(db.execute('SELECT 1 FROM slot_events WHERE message_id=? AND slot_id=? '
                "AND state='INTERRUPTED' AND json_extract(evidence,'$.no_final')=1 LIMIT 1",
                (relay['active_message_id'], sid)).fetchone() for sid in relay['active_slot_ids'])

    def stop(self, body):
        exact(body, {'room_id'}); room = identifier(body['room_id'])
        with self.lock:
            self.available(stopping=True)
            relay = self.rooms.get(room)
            if relay is not None:
                # Publish STOPPED before cancellation; a failed cancellation can
                # be retried but can never resume or advance this relay.
                self.finish(relay, 'STOPPED')
                errors = []
                for sid, state in self.states(relay).items():
                    if state not in store.TERMINAL:
                        try: self.runtime.cancel({'message_id': relay['active_message_id'], 'slot_id': sid})
                        except Exception as exc: errors.append(exc)
                if errors: raise errors[0]
            self.workspace.notify_saved()
            return {'room_id': room, 'stopped': True, 'state': 'STOPPED'}

    def cancel(self, body):
        # The HTTP per-slot Cancel shares the advance lock, so cancellation
        # cannot race a successful frontier check into another round.
        with self.lock:
            receipt = self.runtime.cancel(body)
            for relay in self.rooms.values():
                if relay['state'] in ACTIVE and relay['active_message_id'] == receipt['message_id']:
                    self.finish(relay, 'STOPPED')
            return receipt

    def advance(self):
        submitted = False
        with self.lock:
            if self.closed: return False
            for relay in self.rooms.values():
                if relay['state'] != 'RUNNING': continue
                # Snapshot and save serialize with native receipts/cancellation.
                with self.runtime.lock:
                    states = set(self.states(relay).values())
                    if states & (FAILED | CANCELLED):
                        self.finish(relay, 'ERROR' if states & FAILED or self.no_final(relay) else 'STOPPED')
                    elif states and states <= SUCCESS:
                        try:
                            names = self.names(relay['room_id'], relay['room_slot_ids'])
                            with self.runtime.connection() as db:
                                finals = dict(db.execute('SELECT slot_id,body FROM slot_finals WHERE message_id=?',
                                                         (relay['active_message_id'],)))
                            need(set(finals) == set(relay['active_slot_ids']), 'Completed handoff replies are missing.')
                            targets = set(); replies = {}; senders = []
                            trusts = self.trusts(relay['room_id'], relay['room_slot_ids'])
                            for sid in sorted(relay['active_slot_ids']):
                                if trusts[sid]['enabled'] and trusts[sid]['effective_tier'] == 'sandbox': continue
                                selected, replies[sid] = parse_reply(finals[sid], sid, names)
                                if selected:
                                    senders.append(sid)
                                    targets.update(selected)
                            if not targets:
                                self.finish(relay, 'COMPLETED')
                                continue
                            pending = handoff(relay['hop']+1, senders, sorted(targets), replies, names, trusts)
                            if relay['hop_limit'] is not None and relay['hop'] >= relay['hop_limit']:
                                relay.update(state='PAUSED_LIMIT', pending_handoff=pending)
                                continue
                            self.submit_handoff(relay, pending)
                            submitted = True
                        except Exception:
                            self.finish(relay, 'ERROR')
                            raise
            return submitted

    def fail(self):
        with self.lock:
            for relay in self.rooms.values():
                if relay['state'] in ACTIVE: self.finish(relay, 'ERROR')

    def shutdown(self):
        with self.lock:
            self.closed = True
            for relay in self.rooms.values():
                if relay['state'] in ACTIVE: self.finish(relay, 'STOPPED')
