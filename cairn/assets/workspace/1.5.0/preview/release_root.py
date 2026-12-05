"""One sealed release descriptor; no environment override or historical fallback."""
import hashlib
import json
from pathlib import Path
import re


class Refused(ValueError):
    pass


def pairs(items):
    value = {}
    for key, item in items:
        if key in value:
            raise Refused('Duplicate release field.')
        value[key] = item
    return value


class Release:
    def __init__(self, raw):
        if not isinstance(raw, bytes) or not 1 <= len(raw) <= 4096:
            raise Refused('Invalid release descriptor size.')
        value = json.loads(raw, object_pairs_hook=pairs)
        if (type(value) is not dict or set(value) != {'schema', 'version'}
                or value['schema'] != 'ade-release/1'
                or not isinstance(value['version'], str)
                or not re.fullmatch(r'(?:0|[1-9][0-9]{0,3})(?:\.(?:0|[1-9][0-9]{0,3})){2}', value['version'])):
            raise Refused('Invalid release descriptor.')
        self.version = value['version']
        self.directory = 'v' + self.version
        self.sha256 = hashlib.sha256(raw).hexdigest()

    def installed_root(self):
        return _ADE_PLATFORM.home() / '.cairn' / 'ade' / 'app' / self.directory

    def require_root(self, root):
        # Callers independently verify plain, non-reparse paths and sealed bytes.
        if Path(root) != self.installed_root():
            raise Refused('The release descriptor and installed root differ.')
        return Path(root)

    def resolve_setup(self, template, root):
        """Expand only the two documented package bindings into immutable Setup."""
        root = self.require_root(root)
        value = json.loads(json.dumps(template, allow_nan=False))
        if type(value) is not dict or value.get('app_root') != '@release':
            raise Refused('The setup needs the sealed release-root template.')
        reader = value.get('external', {}).get('reply_reader')
        relative = 'preview/ade_verify_codex33.py'
        if (type(reader) is not dict or set(reader) != {'path', 'sha256'}
                or reader['path'] != '@release/' + relative):
            raise Refused('The reply reader needs the sealed package-relative template.')
        value['app_root'] = str(root)
        reader['path'] = str(root / relative)
        return value
