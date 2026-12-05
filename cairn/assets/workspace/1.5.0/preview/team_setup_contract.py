"""Pure contracts for local team configuration. No filesystem or provider access."""
import copy
import re
from _ade_teammate_store import StoreError, FIELDS, profile, exact, identifier, encode, digest

DOCUMENT_LIMIT = 262144
IMPORT_LIMIT = 327680
CONTROL_LIMIT = 65536
MAX_REV = 9007199254740991
SETUP_FIELDS = {'id', 'name', 'harness', 'roles'}
ASSIGNMENT_FIELDS = {'state', 'teammate_id', 'content_digest_at_save', 'local_rev_at_save', 'origin'}
ORIGIN_FIELDS = {'store_id', 'generation', 'id', 'rev'}


def fail(message='Invalid team configuration.', code='invalid', status=400):
    raise StoreError(code, message, status)


def revision(value, positive=False):
    if type(value) is not int or not (int(positive) <= value <= MAX_REV):
        fail('Revision must be an exact supported integer.')
    return value


def text(value, limit):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit or
            any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        fail('Text contains invalid characters or exceeds its limit.')
    return value


def sha(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value):
        fail('A SHA-256 digest is required.')
    return value


def origin(value):
    exact(value, ORIGIN_FIELDS)
    for key in ('store_id', 'generation', 'id'):
        identifier(value[key])
    r = value['rev']
    if (not isinstance(r, str) or not re.fullmatch('0|[1-9][0-9]{0,18}', r) or
            int(r) > 9223372036854775807):
        fail('Invalid source revision.')
    return value


def content_digest(p):
    return digest({'schema': 'teammate-content/1', 'content': {k: p[k] for k in FIELDS - {'id'}}})


def roles_digest(roles):
    return digest({'schema': 'harness-roles/1', 'roles': roles})


def assignment(value, portable=False):
    keys = ASSIGNMENT_FIELDS - ({'local_rev_at_save'} if portable else set())
    exact(value, keys)
    state = value['state']
    if state == 'unassigned':
        if any(value[k] is not None for k in keys - {'state'}):
            fail('Unassigned roles contain no identity or digest.')
    elif state in ('assigned', 'unresolved'):
        sha(value['content_digest_at_save']); origin(value['origin'])
        if state == 'assigned':
            identifier(value['teammate_id'])
            if not portable:
                revision(value['local_rev_at_save'], True)
        elif value['teammate_id'] is not None or (not portable and value['local_rev_at_save'] is not None):
            fail('Unresolved roles cannot bind a local teammate.')
    else:
        fail('Unknown assignment state.')
    return value


def setup(value, portable=False):
    exact(value, SETUP_FIELDS | ({'origin'} if portable else set()))
    identifier(value['id']); text(value['name'], 80)
    h = value['harness']
    exact(h, {'id', 'raw_manifest_sha256', 'roles_digest'})
    text(h['id'], 128); sha(h['raw_manifest_sha256']); sha(h['roles_digest'])
    roles = value['roles']
    if not isinstance(roles, dict) or not 1 <= len(roles) <= 32:
        fail('Use between one and 32 harness roles.')
    for key, a in roles.items():
        text(key, 80); assignment(a, portable)
    if portable:
        origin(value['origin'])
    encode(value)
    return copy.deepcopy(value)


def document(value):
    exact(value, {'schema', 'teammates', 'setups'})
    if value['schema'] != 'cairn-config-export/2':
        fail('Unsupported collection export.')
    if any(not isinstance(value[k], list) or len(value[k]) > 200 for k in ('teammates', 'setups')):
        fail('A collection supports at most 200 teammates and 200 setups.', 'quota', 413)
    for item in value['teammates']:
        exact(item, {'profile', 'origin'}); profile(item['profile']); origin(item['origin'])
    for item in value['setups']:
        setup(item, True)
    for kind in ('teammates', 'setups'):
        ids = [x['profile']['id'] if kind == 'teammates' else x['id'] for x in value[kind]]
        if len(ids) != len(set(ids)):
            fail('Duplicate record IDs in collection.')
    quota(value)
    return copy.deepcopy(value)


def quota(value):
    if any(len(value[k]) > 200 for k in ('teammates', 'setups')):
        fail('Collection record limit reached. Edit existing records; your draft is retained.', 'quota', 413)
    reserved = copy.deepcopy(value)
    full_origin = {'store_id': 'f' * 36, 'generation': 'f' * 36, 'id': 'f' * 36, 'rev': '9' * 19}
    for p in reserved['teammates']:
        p['origin'] = dict(full_origin)
    for s in reserved['setups']:
        s['origin'] = dict(full_origin)
        for key in s['roles']:
            s['roles'][key] = {'state': 'unresolved', 'teammate_id': 'f' * 36,
                               'content_digest_at_save': 'f' * 64, 'origin': dict(full_origin)}
    actual_bytes, reserved_bytes = len(encode(value)), len(encode(reserved))
    if max(actual_bytes, reserved_bytes) > DOCUMENT_LIMIT:
        fail('Saved collection size limit reached. Shorten saved text; your draft is retained.', 'quota', 413)
    return {'actual_bytes': actual_bytes, 'reserved_bytes': reserved_bytes,
            'remaining_bytes': DOCUMENT_LIMIT - reserved_bytes, 'limit_bytes': DOCUMENT_LIMIT,
            'teammates': len(value['teammates']), 'setups': len(value['setups'])}


def harnesses(reader):
    """The injected reader owns pinned manifest parsing and duplicate-key refusal."""
    try:
        shelf = reader() if reader else None
        if not isinstance(shelf, dict) or shelf.get('schema') != 'cairn-harness-shelf/0' or shelf.get('read_only') is not True:
            return {}
        entries = shelf['entries']
        result, seen = {}, set()
        for e in entries:
            hid = text(e['id'], 128)
            if hid in seen:
                result.pop(hid, None)
                continue
            seen.add(hid)
            if e.get('problems') != []:
                continue
            roles = e['contract']['roles']
            if not isinstance(roles, dict) or not 1 <= len(roles) <= 32:
                continue
            for role in roles:
                text(role, 80)
            result[hid] = {'id': hid, 'raw_manifest_sha256': sha(e['digest']),
                           'roles_digest': roles_digest(roles), 'role_keys': set(roles)}
        return result
    except (KeyError, TypeError, ValueError, OSError, StoreError):
        return {}


def drift(s, profiles, shelf):
    h = shelf.get(s['harness']['id'])
    state = ('unavailable' if not h else 'roles_changed' if h['roles_digest'] != s['harness']['roles_digest']
             else 'manifest_changed' if h['raw_manifest_sha256'] != s['harness']['raw_manifest_sha256'] else 'unchanged')
    roles = {}
    for key, a in s['roles'].items():
        p = profiles.get(a['teammate_id'])
        roles[key] = (a['state'] if a['state'] != 'assigned' else 'missing' if p is None
                      else 'unchanged' if content_digest(p) == a['content_digest_at_save'] else 'changed')
    return {'harness': state, 'roles': roles}
