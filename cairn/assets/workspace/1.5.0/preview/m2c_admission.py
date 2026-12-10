"""M2C contracts. Provider names select adapters; UUIDs identify room slots.

Historical one-message owner_admission and M2B readers remain unchanged.
Browser inputs never choose native paths, commands, or workspace directories.
"""
import copy
import hashlib
import json
from pathlib import Path
import re
import uuid

PROVIDERS = frozenset(('claude', 'codex', 'gemini'))
ART = frozenset(('steady', 'scout', 'spark', 'anchor', 'puzzler', 'kin'))
PROFILE = frozenset(('id', 'name', 'rock', 'color', 'role', 'personality',
                     'instructions', 'default_provider', 'default_model'))
OVERRIDES = frozenset(('name', 'rock', 'color', 'role', 'model', 'personality', 'instructions'))
LIMITS = {'name': 28, 'role': 100, 'personality': 2000, 'instructions': 8000, 'model': 64}
VERSIONS = {'setup': 'ade-everyday-setup/3', 'question': 'ade-everyday-setup-question/3',
            'messaging': 'ade-local-messaging/2', 'features': 'ade-workspace-features/2',
            'request': 'ade-message-request/3', 'preview': 'ade-start-preview/3',
            'adoption': 'ade-store-adoption/3'}
ADAPTERS = {'claude': frozenset(('claude_file_inbox', 'claude_cli')),
            'codex': frozenset(('codex_queue', 'codex_cli')),
            'gemini': frozenset(('gemini_file_inbox',))}


def builtin_profiles():
    """Stable library defaults; reading them neither creates nor saves a store."""
    stones = {'codex': 'steady', 'claude': 'scout', 'gemini': 'spark'}
    return [profile({'id': str(uuid.uuid5(uuid.NAMESPACE_URL, 'cairn:builtin:' + provider)),
        'name': provider.capitalize(), 'rock': stones[provider], 'color': None,
        'default_provider': provider}) for provider in ('codex', 'claude', 'gemini')]


def behavior_prose(value):
    return '\n'.join(label+': '+value[key] for key,label in
        (('personality','Personality'),('instructions','Working instructions'))
        if value.get(key,'').strip())


class Refused(ValueError):
    # Optional closed diagnostic shown to the owner; never native text.
    error_code = None

    def __init__(self, message, code='invalid', status=400):
        super().__init__(message)
        self.code, self.status = code, status


def need(value, message='Invalid M2C request.', code='invalid', status=400):
    if not value:
        raise Refused(message, code, status)


def exact(value, keys):
    need(type(value) is dict and set(value) == set(keys), 'Unexpected or missing fields.')


def identifier(value):
    try:
        need(type(value) is str and str(uuid.UUID(value)) == value, 'Canonical UUID required.')
    except (ValueError, AttributeError, TypeError) as exc:
        raise Refused('Canonical UUID required.') from exc
    return value


def revision(value):
    need(type(value) is int and 0 <= value <= 9007199254740991, 'Invalid revision.')
    return value


def encode(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                          allow_nan=False).encode('utf-8')
    except (TypeError, ValueError, UnicodeError) as exc:
        raise Refused('Invalid JSON data.') from exc


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def text(value, limit, *, blank=True):
    need(type(value) is str and len(value) <= limit and (blank or bool(value.strip()))
         and not any(ord(c) == 0 or 0xD800 <= ord(c) <= 0xDFFF for c in value),
         'Text exceeds its limit or contains invalid characters.')
    return value


def appearance(value):
    if 'rock' in value:
        need(type(value['rock']) is str and value['rock'] in ART, 'Unknown stone.')
    if 'color' in value:
        color = value['color']
        need(color is None or type(color) is str and re.fullmatch('#[0-9a-fA-F]{6}', color),
             'Color must be a six-digit hex value or null.')
        value['color'] = color.lower() if color else None


def profile(value):
    # Optional text may be omitted, but unexpected fields never survive.
    need(type(value) is dict)
    value = copy.deepcopy(value)
    for key in ('role', 'personality', 'instructions', 'default_model'):
        value.setdefault(key, '')
    exact(value, PROFILE)
    identifier(value['id']); appearance(value)
    need(type(value['default_provider']) is str and value['default_provider'] in PROVIDERS,
         'Unknown default provider.')
    for key, limit in LIMITS.items():
        field = 'default_model' if key == 'model' else key
        text(value[field], limit, blank=key != 'name')
    return value


def slot(value):
    exact(value, {'slot_id', 'room_id', 'teammate_id', 'provider', 'model', 'mode',
                  'binding_id', 'workspace_id', 'overrides'} |
          ({'access_level'} if type(value) is dict and 'access_level' in value else set()))
    value = copy.deepcopy(value)
    need(value.get('access_level', 'read_only') in ('read_only', 'workspace_edit'), 'Unknown access level.')
    need(value['mode'] != 'link_existing' or value.get('access_level', 'read_only') == 'read_only',
         'Linked chats keep their native permissions.')
    for key in ('slot_id', 'room_id', 'teammate_id', 'workspace_id'):
        identifier(value[key])
    need(type(value['provider']) is str and value['provider'] in PROVIDERS, 'Unknown provider.')
    need(value['mode'] in ('new_chat', 'link_existing'), 'Unknown chat mode.')
    text(value['model'], 64)
    if value['mode'] == 'new_chat':
        need(value['binding_id'] is None, 'A new chat cannot choose a native binding.')
    else:
        identifier(value['binding_id'])
    overrides = value['overrides']
    need(type(overrides) is dict and not set(overrides) - OVERRIDES, 'Invalid chat overrides.')
    appearance(overrides)
    for key, limit in LIMITS.items():
        if key in overrides:
            text(overrides[key], limit, blank=key != 'name')
    return value


def snapshot(teammate, room_slot):
    teammate, room_slot = profile(teammate), slot(room_slot)
    need(teammate['id'] == room_slot['teammate_id'], 'Slot teammate differs.')
    result = {k: teammate[k] for k in ('name', 'rock', 'color', 'role', 'personality', 'instructions')}
    result['model'] = room_slot['model'] or teammate['default_model']
    result.update(room_slot['overrides'])
    return result


def validate_snapshot(value):
    exact(value, {'name', 'rock', 'color', 'role', 'model', 'personality', 'instructions'})
    value = copy.deepcopy(value)
    appearance(value)
    for key, limit in LIMITS.items(): text(value[key], limit, blank=key != 'name')
    return value


def protected_title(title):
    return bool(re.search(r'\b(?:codex\s*344|claude\s*(?:0|900|901|902|903|904))\b', title, re.I))


class Catalog:
    """Trusted registration plus fresh source verification, never browser paths."""
    def __init__(self, workspaces, bindings, *, protected_ids, verify, platform, allow_unavailable=False):
        need(type(workspaces) is dict and type(bindings) is dict and callable(verify))
        self.workspaces = {}
        for key, directory in workspaces.items():
            identifier(key)
            path = Path(directory)
            need(path.is_absolute() and '..' not in path.parts)
            self.workspaces[key] = path if allow_unavailable else platform.plain(path)
            if not allow_unavailable:
                need(self.workspaces[key].is_dir(), 'Workspace must be an admitted project folder.')
        self.bindings = copy.deepcopy(bindings)
        self.protected_ids = frozenset(i.removeprefix('local_') for i in protected_ids)
        self.platform = platform
        self.verify = verify

    def workspace(self, workspace_id):
        identifier(workspace_id)
        need(workspace_id in self.workspaces, 'Workspace is not admitted.', 'unavailable', 409)
        directory = self.workspaces[workspace_id]
        need(self.platform.plain(directory) == directory and directory.is_dir(),
             'Admitted workspace changed.', 'unavailable', 409)
        return directory

    def workspace_options(self):
        # Only opaque IDs and display labels cross the HTTP boundary. Neither
        # this response nor a later slot save accepts a browser-authored cwd.
        rows, unavailable = [], []
        for key in sorted(self.workspaces):
            try: rows.append({'workspace_id': key, 'name': self.workspace(key).name})
            except (OSError, ValueError):
                unavailable.append({'workspace_id': key, 'name': self.workspaces[key].name,
                                    'reason': 'Unavailable or changed. Review setup in Garden.'})
        return {'revision': digest([rows, unavailable]), 'workspaces': rows, 'unavailable': unavailable}

    def binding(self, binding_id, provider):
        identifier(binding_id)
        need(provider in PROVIDERS)
        stored = self.bindings.get(binding_id)
        need(type(stored) is dict and stored.get('provider') == provider, 'Chat is not admitted.', 'unavailable', 409)
        current = self.verify(copy.deepcopy(stored))
        need(type(current) is dict and current.get('native_id') == stored.get('native_id')
             and type(current.get('native_id')) is str and bool(current['native_id'])
             and current.get('provider') == provider and current.get('archived') is False
             and current.get('protected') is False and current.get('top_level') is True
             and current.get('identity_verified') is True
             and current.get('native_id').removeprefix('local_') not in self.protected_ids
             and type(current.get('title')) is str and not protected_title(current['title']),
             'Chat identity, archive, or protection state needs review.', 'unavailable', 409)
        return current

    def chats(self, provider):
        need(type(provider) is str and provider in PROVIDERS)
        rows = []
        for key, value in sorted(self.bindings.items()):
            if value.get('provider') != provider:
                continue
            try:
                current = self.binding(key, provider)
            except (Refused, OSError):
                continue
            rows.append({'binding_id': key, 'title': current['title'], 'provider': provider,
                         'workspace_id': current.get('workspace_id'),
                         'model': current.get('model', ''), 'status': current.get('status', 'UNKNOWN')})
        return {'revision': digest(rows), 'chats': rows, 'next_cursor': None}
