"""Explicit setup-pinned, append-only ownership transitions outside SQLite.

No discovery confers authority. Only an ordered, approved receipt list is read.
The original owner and every retained record remain immutable. Legacy receipts
allow only relocation. M2B has four closed validators, never a JSON patch engine.
"""
import platform_api as host
import hashlib
import json
import os
from pathlib import Path
import re
import stat

HEX = re.compile(r'[0-9a-f]{64}')
VERSION = re.compile(r'v[0-9]+\.[0-9]+(?:\.[0-9]+)?')
READER = 'preview/ade_verify_codex33.py'
FIELD = 'cairn_capture.codex_reader.reader_path'
MAX_HOPS = 16


class AdoptionHeld(ValueError):
    def __init__(self, code='ADOPTION_INVALID'):
        self.code = code
        super().__init__(code)


def need(ok, code='ADOPTION_INVALID'):
    if not ok:
        raise AdoptionHeld(code)


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def parse(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            need(key not in value)
            value[key] = item
        return value
    def constant(_):
        raise AdoptionHeld()
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def plain(path, absent=False):
    path = Path(path)
    need(path.is_absolute() and '..' not in path.parts and ':' not in ''.join(path.parts[1:]))
    for p in (path, *path.parents):
        try:
            s = p.lstat()
        except FileNotFoundError:
            if absent:
                continue
            raise AdoptionHeld('ADOPTION_MISSING') from None
        need(not host.is_link(s))
    return path.resolve()


def read(path, limit):
    path = plain(path)
    before = path.stat()
    need(stat.S_ISREG(before.st_mode))
    key = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    with path.open('rb') as f:
        opened = os.fstat(f.fileno()); raw = f.read(limit + 1); after = os.fstat(f.fileno())
    need(len(raw) <= limit and key(before) == key(opened) == key(after) == key(path.stat()))
    return raw


def pins(value):
    need(type(value) is list and len(value) <= MAX_HOPS)
    seen = set()
    for item in value:
        need(type(item) is dict and set(item) == {'sha256'})
        pin = item['sha256']
        need(type(pin) is str and HEX.fullmatch(pin) and pin not in seen)
        seen.add(pin)
    return value


def context(setup):
    """Called only from verified Setup; snapshot again at the runtime boundary."""
    return {'pins': pins(setup.get('store_adoptions', [])), 'app_root': setup['app_root'],
            'reader_sha256': setup['external']['reply_reader']['sha256']}


def records(root, approved):
    """Rechecked by Bindings even before a setup question/grant can be issued."""
    result = []
    for item in pins(approved):
        raw = read(Path(root) / 'store-adoptions' / (item['sha256'] + '.json'), 300000)
        need(sha(raw) == item['sha256'])
        value = parse(raw)
        need(encoded(value) == raw)
        result.append((item['sha256'], value))
    return result


def transition(value, root, owner_sha, cid, expected_from, previous):
    need(type(value) is dict and set(value) == {
        'schema', 'original_owner_sha256', 'collaboration_id', 'store_directory',
        'from_config_sha256', 'to_config_sha256', 'prev_adoption_sha256',
        'from_config_utf8', 'to_config_utf8', 'changes'})
    need(value['schema'] in ('ade-store-adoption/1','ade-store-adoption/2','ade-store-adoption/3') and
         value['original_owner_sha256'] == owner_sha and value['collaboration_id'] == cid and
         value['store_directory'] == str(Path(root) / 'messaging-state') and
         value['prev_adoption_sha256'] == previous and value['from_config_sha256'] == expected_from)
    snapshots = []
    for side in ('from', 'to'):
        text = value[side + '_config_utf8']
        need(type(text) is str)
        raw = text.encode('utf-8')
        need(0 < len(raw) <= 65536 and sha(raw) == value[side + '_config_sha256'])
        snapshots.append((raw, parse(raw)))
    old, new = [pair[1] for pair in snapshots]
    before = old['cairn_capture']['codex_reader']
    after = new['cairn_capture']['codex_reader']
    destination = Path(after['reader_path'])
    app = destination.parent.parent
    need(app.parent == Path(root) / 'app' and VERSION.fullmatch(app.name) and destination == app / READER)
    reader_pin = before['reader_sha256']
    need(type(reader_pin) is str and HEX.fullmatch(reader_pin))
    need(before['reader_path'] != after['reader_path'] and
         after['reader_sha256'] == reader_pin)
    relocation={'kind': 'relocation', 'path': FIELD,
        'from': before['reader_path'], 'to': after['reader_path'],
        'evidence': {'reader_sha256': reader_pin, 'installed_root': str(app)}}
    # Compare the complete object after exactly one permitted substitution.
    allowed = parse(snapshots[0][0])
    allowed['cairn_capture']['codex_reader']['reader_path'] = after['reader_path']
    expected=[relocation]
    if value['schema']=='ade-store-adoption/2':
        expected.extend(_m2b_changes(old,new,root))
        allowed['members']['claude']=new['members']['claude']
        allowed['cairn_capture']['claude_reader']=new['cairn_capture']['claude_reader']
        allowed['workspace_features']=new['workspace_features']
    elif value['schema']=='ade-store-adoption/3':
        expected.extend(_m2c_changes(old,new))
        allowed['schema']=new['schema']
        allowed['workspace_features']=new['workspace_features']
    # Canonical equality rejects bool/int equivalence, order changes, duplicate
    # kinds/paths, overlapping parents, undeclared leaves and extra evidence.
    need(encoded(value['changes'])==encoded(expected))
    need(encoded(allowed) == encoded(new))
    # Historical paths are evidence in pinned snapshots, never live dependencies.
    return snapshots[0][0], snapshots[1][0], app


def _m2c_changes(old,new):
    """M2B -> slots preserves every historical member and capture binding.

    Native enrollment is separately pinned by setup/3. This receipt permits
    no retargeting, no credentials, no arbitrary configuration patch.
    """
    from workspace_policy import version
    need(version(old)==2 and version(new)==3)
    need(set(old)==set(new)=={'schema','store_directory','members','legacy_feed',
        'context_monitor','cairn_capture','workspace_features'})
    need(set(old['members'])=={'codex','claude'}
         and old['members']['codex'].get('kind')=='codex_queue'
         and old['members']['claude'].get('kind')=='claude_file_inbox')
    return [
        {'kind':'messaging_version','path':'schema','from':old['schema'],'to':new['schema'],
         'evidence':{'legacy_bindings':'retained_unchanged'}},
        {'kind':'slot_workspace_policy','path':'workspace_features',
         'from':old['workspace_features'],'to':new['workspace_features'],
         'evidence':{'request_schema':'ade-message-request/3','schema_inventory':'legacy_plus_slots/1'}},
    ]


def _m2b_changes(old,new,root):
    """Validate exactly the reviewed unavailable -> fixed-operator transition.

    Structural evidence only. Setup/Bindings separately prove the live operator,
    package, capture pins and approval; a receipt alone never admits a runtime.
    """
    from claude_operator import KIND,LABEL
    from claude_target62 import NATIVE,UUID,PROFILE
    from claude_capture_receipt import Reader,CONTRACT
    from workspace_policy import enabled
    before=old['members']['claude'];after=new['members']['claude']
    required={'kind','label','native_id','transcript_session','transcript',
              'app_profile','cwd','inbox','account','stable_id'}
    need(type(before) is dict and before.get('kind')=='unavailable')
    need(type(after) is dict and set(after)==required and all(
        type(v) is str and v and len(v)<=32768 for v in after.values()))
    need(after['kind']==KIND and after['label']==LABEL and NATIVE.fullmatch(after['native_id'])
         and re.fullmatch(UUID,after['transcript_session']) and PROFILE.fullmatch(after['app_profile']))
    for key in ('transcript','cwd','inbox'):
        p=Path(after[key]);need(p.is_absolute() and '..' not in p.parts)
    need(Path(after['transcript']).name==after['transcript_session']+'.jsonl'
         and Path(after['inbox'])==Path(root)/'messaging-state/claude-inbox')
    codex=new['members']['codex']
    need(after['native_id'].removeprefix('local_')!=codex['native_id']
         and after['transcript_session']!=codex['native_id']
         and host.normalize_path(after['transcript'])!=host.normalize_path(codex['transcript']))
    need('claude_reader' not in old['cairn_capture'] and 'workspace_features' not in old)
    capture=new['cairn_capture']['claude_reader']
    Reader(capture)  # Closed supported representation; no I/O or writer import.
    need(capture['source_root']==old['cairn_capture']['source_root']
         and capture['account']==after['account'])
    need(enabled(new))
    return [
        {'kind':'member_added','path':'members.claude','from':before,'to':after,
         'evidence':{'policy':'fixed_detached_operator/1'}},
        {'kind':'capture_binding_added','path':'cairn_capture.claude_reader','from':None,'to':capture,
         'evidence':{'contract':CONTRACT}},
        {'kind':'workspace_features_enabled','path':'workspace_features','from':None,
         'to':new['workspace_features'],'evidence':{'request_schema':'ade-message-request/2'}},
    ]


def verify_owner(original, cid, root, config_raw, approved=None):
    """The single effective-owner verifier for preview, startup and history."""
    try:
        need(type(original) is str and len(original.encode('utf-8')) <= 4096)
        need(type(config_raw) is bytes and 0 < len(config_raw) <= 65536)
        owner = parse(original)
        need(type(owner) is dict and set(owner) == {'schema', 'collaboration_id', 'store_directory', 'config_sha256'})
        need(owner['schema'] == 'ade-everyday-store/1' and owner['collaboration_id'] == cid and
             owner['store_directory'] == str(Path(root) / 'messaging-state') and encoded(owner).decode() == original)
        need(type(owner['config_sha256']) is str and HEX.fullmatch(owner['config_sha256']))
        expected = {**owner, 'config_sha256': sha(config_raw)}
        if approved is None:
            approved = {'pins': [], 'app_root': None, 'reader_sha256': None}
        need(type(approved) is dict and set(approved) == {'pins', 'app_root', 'reader_sha256'})
        chain = records(root, approved['pins'])
        if not chain:
            need(owner == expected, 'ADOPTION_REQUIRED')
            return expected
        need(owner != expected and type(approved['reader_sha256']) is str and HEX.fullmatch(approved['reader_sha256']))
        previous = None; config_sha = owner['config_sha256']; last_raw = None
        seen = {config_sha}
        for receipt_sha, value in chain:
            old_raw, next_raw, app = transition(value, root, sha(original.encode('utf-8')),
                cid, config_sha, previous)
            need(last_raw is None or last_raw == old_raw)
            config_sha = sha(next_raw)
            need(config_sha not in seen)
            seen.add(config_sha); previous = receipt_sha; last_raw = next_raw
        need(last_raw == config_raw and app == Path(approved['app_root']))
        final_reader = parse(last_raw)['cairn_capture']['codex_reader']
        need(final_reader['reader_sha256'] == approved['reader_sha256'])
        need(sha(read(app / READER, 1048576)) == approved['reader_sha256'])
        return expected
    except AdoptionHeld:
        raise
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise AdoptionHeld() from None


def receipt(original, cid, root, before, after, app_root, previous=None):
    """Pure proposal builder. Caller validates the complete chain before approval."""
    old, new = parse(before), parse(after)
    a, b = (v['cairn_capture']['codex_reader'] for v in (old, new))
    value = dict(schema='ade-store-adoption/1', original_owner_sha256=sha(original.encode('utf-8')),
        collaboration_id=cid, store_directory=str(Path(root) / 'messaging-state'),
        from_config_sha256=sha(before), to_config_sha256=sha(after), prev_adoption_sha256=previous,
        from_config_utf8=before.decode('utf-8'), to_config_utf8=after.decode('utf-8'),
        changes=[{'kind': 'relocation', 'path': FIELD, 'from': a['reader_path'], 'to': b['reader_path'],
                  'evidence': {'reader_sha256': b['reader_sha256'], 'installed_root': str(app_root)}}])
    return value


def receipt_m2b(original,cid,root,before,after,app_root,previous=None):
    """Pure direct-or-chained proposal. No file creation, migration or grant."""
    value=receipt(original,cid,root,before,after,app_root,previous)
    value['schema']='ade-store-adoption/2'
    value['changes'].extend(_m2b_changes(parse(before),parse(after),root))
    transition(value,root,sha(original.encode('utf-8')),cid,sha(before),previous)
    return value


def receipt_m2c(original,cid,root,before,after,app_root,previous=None):
    value=receipt(original,cid,root,before,after,app_root,previous)
    value['schema']='ade-store-adoption/3'
    value['changes'].extend(_m2c_changes(parse(before),parse(after)))
    transition(value,root,sha(original.encode('utf-8')),cid,sha(before),previous)
    return value


def create(root, value):
    """Explicit later installation step, never invoked by preview or startup."""
    raw = encoded(value)
    need(len(raw) <= 300000)
    path = plain(Path(root) / 'store-adoptions' / (sha(raw) + '.json'), absent=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    plain(path, absent=True)
    with path.open('xb') as f:
        f.write(raw); f.flush(); os.fsync(f.fileno())
    return {'sha256': sha(raw)}
