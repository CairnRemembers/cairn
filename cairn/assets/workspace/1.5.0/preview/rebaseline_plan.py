"""Offline N2 byte-preserving proposal builder. No files, DB, sends or authority.

It consumes bytes supplied by the caller and returns a proposal. Native identity,
account/executable proof, owner approval and atomic commit are separate gates.
"""
import hashlib
import json
import re
import uuid
from pathlib import Path
import platform_api as host

CAP = 2 * 1024 * 1024
UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
MUTABLE = {
    'codex': frozenset(('native_id','label','transcript','executable','executable_sha256')),
    'claude': frozenset(('native_id','label','transcript','transcript_session','app_profile','reason')),
}

def sha(raw): return hashlib.sha256(raw).hexdigest()

def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result: raise ValueError('duplicate_json_key')
        result[key] = value
    return result

def reject_constant(value): raise ValueError('nonfinite_json')

DECODER = json.JSONDecoder(object_pairs_hook=unique, parse_constant=reject_constant)

def encoded(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf-8')

def document(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= CAP: raise ValueError('config_byte_limit')
    text = raw.decode('utf-8-sig')
    obj = DECODER.decode(text)
    if type(obj) is not dict: raise ValueError('config_object_required')
    # Locate top-level value spans using the same strict decoder; nested objects
    # and escaped strings are never searched/replaced using a regex.
    def ws(i):
        while i < len(text) and text[i] in ' \t\r\n': i += 1
        return i
    i = ws(0) + 1
    spans = {}
    while True:
        i = ws(i)
        if text[i] == '}': break
        key, end = DECODER.raw_decode(text,i); i = ws(end) + 1
        i = ws(i); _, end = DECODER.raw_decode(text,i)
        spans[key] = (i,end); i = ws(end)
        if text[i] == '}': break
        i += 1
    return obj, text, spans

def capture_bytes(raw):
    _, text, spans = document(raw)
    if 'cairn_capture' not in spans: raise ValueError('capture_block_required')
    start,end = spans['cairn_capture']
    return text[start:end].encode('utf-8')

def local_path(value, suffix):
    if not isinstance(value,str) or not value or any(ord(c)<32 for c in value):
        raise ValueError('invalid_local_path')
    p = host.native_local_path(value)
    if p.suffix.lower()!=suffix:
        raise ValueError('invalid_local_path')
    return p

def member(seat, old, new):
    if type(old) is not dict or type(new) is not dict: raise ValueError('member_object_required')
    addable = {'app_profile'} if seat == 'claude' else set()
    if not set(old) <= set(new) <= set(old)|addable:
        raise ValueError('member_shape_changed')
    for key in old:
        if key not in MUTABLE[seat] and encoded(old[key]) != encoded(new[key]):
            raise ValueError('immutable_member_field_changed')
    for key in MUTABLE[seat] & set(new):
        if not isinstance(new[key],str) or not new[key] or any(ord(c)<32 for c in new[key]):
            raise ValueError('identity_string_required')
    required = {'native_id','label','transcript'} | ({'executable','executable_sha256'} if seat=='codex' else {'transcript_session','app_profile'})
    if not required <= set(new): raise ValueError('identity_field_missing')
    if new['native_id'] == old.get('native_id'): raise ValueError('seat_not_changed')
    pattern = UUID if seat=='codex' else 'local_'+UUID
    if not re.fullmatch(pattern,new['native_id']): raise ValueError('invalid_native_id')
    if not re.fullmatch(seat.capitalize()+r' [0-9]+',new['label']): raise ValueError('invalid_label')
    p = local_path(new['transcript'],'.jsonl')
    if seat=='codex':
        if not p.name.endswith('-'+new['native_id']+'.jsonl'): raise ValueError('transcript_native_mismatch')
        if local_path(new['executable'],'.exe').name.lower()!='codex.exe': raise ValueError('invalid_codex_executable')
        if not re.fullmatch('[0-9a-f]{64}',new['executable_sha256']): raise ValueError('invalid_executable_pin')
    else:
        if not re.fullmatch(UUID,new['transcript_session']) or p.name != new['transcript_session']+'.jsonl':
            raise ValueError('transcript_session_mismatch')
        if not re.fullmatch(UUID+'/'+UUID,new['app_profile']): raise ValueError('invalid_app_profile')

def account_disclosure(accounts, seats):
    """Bind supplied account labels to intent; never proves their provenance."""
    if type(accounts) is not dict or set(accounts) != set(MUTABLE):
        raise ValueError('both_account_pairs_required')
    transitions = []
    for seat in MUTABLE:
        pair = accounts[seat]
        if type(pair) is not dict or set(pair) != {'old','new'}:
            raise ValueError('exact_account_pair_required')
        for name in pair.values():
            if (type(name) is not str or not 1 <= len(name) <= 100
                    or name != name.strip() or not name.isprintable()
                    or any(c in name for c in '\u2028\u2029\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')):
                raise ValueError('invalid_account_label')
        if pair['old'] != pair['new']:
            if seat != 'claude': raise ValueError('codex_account_change_not_supported')
            transitions.append(dict(seat=seat,old_native_id=seats[seat]['old']['native_id'],
                new_native_id=seats[seat]['new']['native_id'],old_account=pair['old'],new_account=pair['new']))
    return json.loads(encoded(accounts)), transitions

def build(old_raw, successors, *, accounts, expected_revision, issued_unix, proposal_id, review=None, runtime=None):
    if sha(old_raw) != expected_revision: raise ValueError('configuration_revision_changed')
    if type(issued_unix) is not int or issued_unix <= 0: raise ValueError('issued_time')
    if not isinstance(proposal_id,str) or not re.fullmatch(UUID,proposal_id): raise ValueError('proposal_id')
    old,text,spans = document(old_raw)
    if type(successors) is not dict or set(successors)!=set(MUTABLE): raise ValueError('both_seats_required')
    if type(old.get('members')) is not dict or not set(MUTABLE)<=set(old['members']): raise ValueError('members_required')
    new_members = dict(old['members'])
    for seat in MUTABLE:
        member(seat,old['members'][seat],successors[seat])
        # JSON round trip detaches the caller's mutable objects.
        new_members[seat] = json.loads(encoded(successors[seat]))
    start,end = spans['members']
    replacement = json.dumps(new_members,ensure_ascii=False,indent=2,allow_nan=False)
    new_raw = (b'\xef\xbb\xbf' if old_raw.startswith(b'\xef\xbb\xbf') else b'') + (text[:start]+replacement+text[end:]).encode('utf-8')
    new,_,_ = document(new_raw)
    old_without = {k:v for k,v in old.items() if k!='members'}
    new_without = {k:v for k,v in new.items() if k!='members'}
    if encoded(old_without)!=encoded(new_without): raise ValueError('config_scope_changed')
    if capture_bytes(old_raw)!=capture_bytes(new_raw): raise ValueError('capture_bytes_changed')
    seats = {s:dict(old=old['members'][s],new=new['members'][s]) for s in MUTABLE}
    accounts, transitions = account_disclosure(accounts, seats)
    plan = dict(schema='ade-rebaseline-proposal/2',proposal_id=proposal_id,
        issued_unix=issued_unix,expires_unix=issued_unix+1800,
        old_revision=sha(old_raw),new_revision=sha(new_raw),
        capture_sha256=sha(capture_bytes(old_raw)),
        seats=seats,accounts=accounts,account_transitions=transitions,
        old_deliveries='retain_exact_states_and_bindings_no_resend',
        automatic_following=False,dispatch=False)
    if review is not None:
        fields = {'config','workspace','python','serve','package_sha256','css_sha256','titles','nonfinal'}
        if 'gate_sha256' in review:
            fields.update(('gate_sha256','footer_sha256'))
        if type(review) is not dict or set(review) != fields:
            raise ValueError('review_package_fields')
        for key, filename in [('config','messaging-config.json'),('workspace','ade-workspace.json'),
                              ('python','python.exe'),('serve','serve.py')]:
            path = local_path(review[key], Path(filename).suffix)
            if path.name.lower() != filename or not review[key].isprintable():
                raise ValueError('review_path')
        for key in ('package_sha256','css_sha256'):
            if not re.fullmatch('[0-9a-f]{64}',review[key]):
                raise ValueError('review_pin')
        for key in ('gate_sha256','footer_sha256'):
            if key in review and not re.fullmatch('[0-9a-f]{64}',review[key]):
                raise ValueError('review_evidence_pin')
        titles = review['titles']
        if set(titles) != set(MUTABLE) or any(
            set(titles[s]) != {'old','new'} or any(not isinstance(t,str) or not t.isprintable()
            or len(t)>160 for t in titles[s].values()) for s in MUTABLE):
            raise ValueError('review_titles')
        counts = review['nonfinal']
        if type(counts) is not dict or any(not re.fullmatch('[A-Z_]{1,32}',k) or type(v) is not int
                                           or v < 0 for k,v in counts.items()):
            raise ValueError('review_queue_counts')
        plan.update(schema='ade-rebaseline-proposal/3',review=json.loads(encoded(review)),
                    review_port=56306, garden_port=7331, workspace_precondition='absent')
        if 'gate_sha256' in review:
            plan['schema'] = 'ade-rebaseline-proposal/4'
    if runtime is not None:
        if review is not None:raise ValueError('runtime_is_not_readonly_review')
        from owner_admission import Scope
        scope=Scope(**{**runtime,'package':tuple(tuple(p) for p in runtime['package']),'seats':tuple(tuple(p) for p in runtime['seats']),'effects':tuple(runtime['effects']),'launch':tuple(tuple(p) for p in runtime.get('launch',()))})
        if scope.config_sha256!=sha(new_raw) or scope.proposal_id!=proposal_id or scope.issued!=issued_unix or dict(scope.seats)!={s:seats[s]['new']['native_id'] for s in MUTABLE}:raise ValueError('runtime_scope_mismatch')
        plan.update(schema='ade-rebaseline-proposal/5',runtime=json.loads(encoded(scope.body())),expires_unix=scope.expires,dispatch='dispatch' in scope.effects)
    plan['intent_sha256']=sha(encoded(plan))
    return new_raw,plan

def validate(old_raw,new_raw,plan):
    if type(plan) is not dict: raise ValueError('proposal_object_required')
    candidate,expected = build(old_raw,{s:plan['seats'][s]['new'] for s in MUTABLE},
        accounts=plan['accounts'],expected_revision=plan['old_revision'],issued_unix=plan['issued_unix'],
        proposal_id=plan['proposal_id'],review=plan.get('review'),runtime=plan.get('runtime'))
    if candidate!=new_raw or encoded(expected)!=encoded(plan): raise ValueError('proposal_changed')
    return True

def question(plan):
    """Exact text for a future owner question; rendering never authorizes it."""
    if 'runtime' in plan:
        from owner_admission import Scope
        r=plan['runtime'];scope=Scope(**{**r,'package':tuple(tuple(p) for p in r['package']),'seats':tuple(tuple(p) for p in r['seats']),'effects':tuple(r['effects']),'launch':tuple(tuple(p) for p in r.get('launch',()))})
        lines=['Connect the ADE to '+plan['seats']['claude']['new']['label']+' and '+plan['seats']['codex']['new']['label']+' in place of the retired '+plan['seats']['claude']['old']['label']+' and '+plan['seats']['codex']['old']['label']+', keeping every old message as it is and resending nothing.']
        for seat in MUTABLE:
            pair=plan['seats'][seat];lines.append(seat+': '+pair['old']['label']+' -> '+pair['new']['label']+'. Accounts '+encoded(plan['accounts'][seat]).decode()+'.')
        lines.extend(['Exact target bindings: '+encoded({s:plan['seats'][s]['new'] for s in MUTABLE}).decode(), 'Config SHA256 '+plan['old_revision']+' -> '+plan['new_revision']+'.', 'Rebaseline and runtime intent SHA256 '+plan['intent_sha256']+'.',scope.question()])
        return '\n'.join(lines)
    if 'review' in plan:
        return review_question(plan)
    lines = ['Approve this one-time ADE rebaseline proposal '+plan['intent_sha256']+'?']
    for seat in MUTABLE:
        p=plan['seats'][seat]
        lines.append(seat+': '+p['old']['label']+' ('+p['old']['native_id']+') -> '+p['new']['label']+' ('+p['new']['native_id']+').')
        pair=plan['accounts'][seat]
        lines.append(seat+' account: '+encoded(pair['old']).decode()+' -> '+encoded(pair['new']).decode()+'.')
    if plan['account_transitions']:
        lines.append('This changes the Claude account. Old messages keep their original account attribution; no history is relabelled.')
        lines.append('Exact account transition: '+encoded(plan['account_transitions']).decode())
    p=plan['seats']['codex']['new']
    lines += ['Codex executable: '+p['executable']+'; SHA256 '+p['executable_sha256']+'.',
        'Full target bindings: '+encoded({s:plan['seats'][s]['new'] for s in MUTABLE}).decode(),
        'Config revision: '+plan['old_revision']+' -> '+plan['new_revision']+'.',
        'Preserve the capture block and all old queued deliveries; do not resend, start ADE, or enable automatic following.']
    return '\n'.join(lines)


def controlled_question(plan):
    from datetime import datetime, timezone
    r = plan['review']
    def code(value):
        value = str(value)
        if '`' in value or not value.isprintable():
            raise ValueError("binding_cannot_be_displayed_exactly")
        return '`' + value + '`'

    seats = plan['seats']
    lines = [f"May ADE use {seats['claude']['new']['label']} and {seats['codex']['new']['label']} and show their read-only outbox in Garden?"]
    for seat in ('claude','codex'):
        pair = seats[seat]
        numbers = [int(pair[k]['label'].split()[-1]) for k in ('old','new')]
        for k, word in [('old','From'),('new','To')]:
            lines.append(f"{word} {code(r['titles'][seat][k])}, native ID {code(pair[k]['native_id'])}, account {code(plan['accounts'][seat][k])}.")
        first, last = numbers[0] + 1, numbers[1] - 1
        if first <= last:
            skipped = f"chat number {first}" if first == last else f"chat numbers {first} through {last}"
            lines.append(f"This changes the {seat.capitalize()} series and skips {skipped}.")
        else:
            lines.append(f"This changes the {seat.capitalize()} series to the next chat number.")
    lines.append("Old messages keep their original destination and account. The change preserves the capture block and reformats the members block.")
    for seat in ('claude','codex'):
        for name, value in sorted(seats[seat]['new'].items()):
            if name not in ('native_id','label'):
                lines.append(f"- {seat.capitalize()} {name.replace('_',' ')} {code(value)}")
    counts = ', '.join(f"{v} {k.lower().replace('_',' ')}" for k,v in sorted(r['nonfinal'].items())) or 'none'
    lines.extend([
        f"Outbox deliveries requiring review include {counts}. Dispatch stays off. Existing deliveries keep their states. Automatic following requires separate approval.",
        f"Take the outbox lease at {code(host.native_local_path(r['config']).parent / 'messaging-state' / 'owner.lock')} (create if absent), commit two receipts with history and events, then export to {code(r['config'])}.",
        f"The database write target is {code(host.native_local_path(r['config']).parent / 'messaging-state' / 'messages.sqlite3')}, including SQLite journal, WAL and shared-memory sidecars as needed. Export uses a temporary sibling named {code(host.native_local_path(r['config']).name + '.transfer-<UUID>.tmp')} before replacing the configuration file.",
        f"The SQLite commit is durable. If export or startup fails, the seats may already have changed. Within this approval window the same receipts may finish export after all checks pass.",
        f"Reserve one start by creating {code('launch-once.json')} in proposal folder {code(plan['proposal_id'])}. Start {code(r['python'])} with {code(r['serve'])} in controlled read-only mode on {code('127.0.0.1:56306')} for up to 30 minutes.",
        "Verify the child, the outbox page, its stylesheet, and framing for Garden on port 7331. On startup failure, write the failed step to `startup-failure.json` in the proposal folder. A reserved or interrupted start requires inspection and a fresh grant before any further start.",
        f"Create {code(r['workspace']+'.'+plan['proposal_id']+'.tmp')}, then rename it only if {code(r['workspace'])} is absent. Its settings contain port 56306 and stylesheet SHA256 {code(r['css_sha256'])}. Garden can then open the page.",
        "The workspace settings file stays on disk after the child exits. Garden then shows the outbox offline until a separately approved start.",
        f"After you type Yes here, go to {seats['codex']['new']['label']} and explicitly authorize this same proposal's apply there. Both approvals are required before the apply command. Codex will request permission to run one apply command outside its sandbox because the workspace settings path is outside its writable roots. If Codex presents a permission prompt, approve that exact command in the Codex chat. Automatic approval review still evaluates the command; its result cannot be promised. If it refuses, the apply holds and a fresh grant is required.",
        f"Configuration SHA256 changes from {code(plan['old_revision'])} to {code(plan['new_revision'])}.",
        f"Package SHA256 {code(r['package_sha256'])}. Disclosure evidence SHA256 {code(r['gate_sha256'])}. Proposal intent SHA256 {code(plan['intent_sha256'])}.",
        "This expires at " + datetime.fromtimestamp(plan['expires_unix'],timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC') + ' (Unix '+str(plan['expires_unix'])+').',
        "Type Yes here in the desktop app to approve."
    ])
    return '\n\n'.join(lines)


def review_question(plan):
    r = plan['review']
    if plan['schema'] == 'ade-rebaseline-proposal/4':
        return controlled_question(plan)
    lines = ['Approve this one-time local ADE seat change and read-only outbox launch in Garden?']
    for seat in MUTABLE:
        for side, label in [('old','From'),('new','To')]:
            binding = plan['seats'][seat][side]
            lines.append(f"{label} {r['titles'][seat][side]} ({binding['native_id']}, account {plan['accounts'][seat][side]}).")
    lines += [
        'Both moves cross series and skip the intervening chat numbers. This explicitly selects the new seats.',
        'Old messages keep their original destinations and account attribution, including retired seats.',
        'First, take the outbox owner.lock (create it if absent), append the two transfer receipts, history and events, '
        'and export the new members block to '+r['config']+'. Preserve every earlier delivery state and the capture block.',
        'Then start one read-only outbox on 127.0.0.1:56306 using '+r['python']+' and '+r['serve']+
        ' with --review-outbox '+plan['new_revision']+' and the disclosed messaging config. Allow Garden on port 7331 to embed it.',
        'After verifying the served stylesheet, create '+r['workspace']+' only if absent, with port 56306 and release_css_sha256 '+r['css_sha256']+'.',
        'Outbox counts requiring review: '+encoded(r['nonfinal']).decode()+'. Dispatch stays off. No resend or follower grant is authorized.',
        'Codex executable: '+plan['seats']['codex']['new']['executable']+' SHA256 '+plan['seats']['codex']['new']['executable_sha256']+'.',
        'New bindings: '+encoded({s:plan['seats'][s]['new'] for s in MUTABLE}).decode(),
        'Config revision: '+plan['old_revision']+' to '+plan['new_revision']+'.',
        'Package SHA256 '+r['package_sha256']+'. Proposal SHA256 '+plan['intent_sha256']+
        '. Expires at Unix time '+str(plan['expires_unix'])+'.']
    return '\n'.join(lines)
