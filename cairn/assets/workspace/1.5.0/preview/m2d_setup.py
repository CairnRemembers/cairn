"""Explicit Everyday consent and folder admission; sealed enrollment is separate.

Constructing or reading the service never creates files or starts a model.
The owning runtime supplies the user config directory and engine discovery.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
import uuid

import platform_api as host
from m2c_admission import need, exact, encode

SCHEMA = 'ade-everyday-onboarding/1'
CONSENT = {'version': 1, 'text': 'Messages stay on your PC; fresh chats start read-only; nothing sends until you press Send.'}


class Setup:
    def __init__(self, directory, *, discover, strict=False):
        self.directory = Path(directory)
        need(self.directory.is_absolute() and '..' not in self.directory.parts)
        self.path = self.directory / 'everyday.json'
        self.discover, self.strict = discover, strict
        self.lock = threading.RLock()

    def read(self):
        if not self.path.exists(): return None
        with host.pinned_file(self.path) as stream:
            need(os.fstat(stream.fileno()).st_nlink == 1, 'Everyday config must not be hardlinked.')
            raw = stream.read(65537)
        need(len(raw) <= 65536, 'Everyday config exceeds its bound.')
        from m2c_http import strict_body
        value = strict_body(raw)
        exact(value, {'schema', 'workspaces', 'consent', 'engines'})
        need(value['schema'] == SCHEMA)
        consent = value['consent']
        exact(consent, {'version', 'text', 'accepted', 'accepted_at'})
        need(consent['version'] == 1 and type(consent['version']) is int and
             consent['text'] == CONSENT['text'] and consent['accepted'] is True and
             type(consent['accepted_at']) is str)
        need(type(value['workspaces']) is list and 1 <= len(value['workspaces']) <= 32)
        seen = set()
        for row in value['workspaces']:
            exact(row, {'id', 'path', 'identity'})
            from m2c_admission import identifier
            identifier(row['id'])
            need(row['id'] not in seen); seen.add(row['id'])
            need(type(row['path']) is str and 1 <= len(row['path']) <= 2048)
            path = host.native_local_path(row['path'])
            need(path != Path(path.anchor))
            need(type(row['identity']) is list and len(row['identity']) == 2 and
                 all(type(n) is int and n >= 0 for n in row['identity']))
            # Saved admission survives offline/removable folders. LocalCatalog
            # checks the original path and identity on every use; no retargeting.
            if self.strict:
                info = host.plain(path).stat()
                need(path.is_dir() and row['identity'] == [info.st_dev, info.st_ino],
                     'An admitted project folder changed. Review setup again.', 'conflict', 409)
        need(type(value['engines']) is dict and set(value['engines']) <= {'claude', 'codex', 'gemini'})
        return value

    def status(self, token=None):
        with self.lock:
            saved = self.read()
            engines = self.discover()
            for engine in engines:
                previous = (saved or {}).get('engines', {}).get(engine['id'])
                if previous and engine['version'] and previous != engine['version']:
                    engine['note'] = 'CLI updated from ' + previous + ' to ' + engine['version'] + '.'
            return {'schema': SCHEMA, 'mode': 'strict' if self.strict else 'everyday',
                'configured': saved is not None, 'engines': engines,
                'workspaces': [{k: row[k] for k in ('id', 'path')} for row in saved['workspaces']] if saved else [],
                'consent': dict(CONSENT), 'token': None if self.strict else token}

    def save(self, body, token=None):
        need(not self.strict, 'Strict mode keeps its sealed setup.', 'strict_mode', 409)
        exact(body, {'workspace_paths', 'consent'})
        exact(body['consent'], {'version', 'accepted'})
        need(type(body['consent']['version']) is int and body['consent']['version'] == 1
             and body['consent']['accepted'] is True, 'Explicit consent is required.')
        paths = body['workspace_paths']
        need(type(paths) is list and 1 <= len(paths) <= 32, 'Choose one to thirty-two project folders.')
        with self.lock:
            workspaces = []; seen = set()
            for value in paths:
                need(type(value) is str and 1 <= len(value) <= 2048)
                path = host.plain(Path(value))
                need(path.is_dir() and path != Path(path.anchor), 'Choose a project folder, not a filesystem root.')
                info = path.stat(); identity = (info.st_dev, info.st_ino)
                need(identity not in seen, 'Duplicate project folder.'); seen.add(identity)
                workspaces.append({'id': str(uuid.uuid5(uuid.NAMESPACE_URL,
                    'cairn:everyday-workspace:' + host.normalize_path(path))),
                    'path': str(path), 'identity': list(identity)})
            engines = self.discover()
            value = {'schema': SCHEMA, 'workspaces': workspaces,
                'consent': {**CONSENT, 'accepted': True, 'accepted_at': datetime.now(timezone.utc).isoformat()},
                'engines': {e['id']: e['version'] for e in engines if e.get('version')}}
            # The runtime owns the destination. Browser fields cannot select it.
            host.plain(self.directory.parent)
            self.directory.mkdir(exist_ok=True)
            with host.directory(self.directory):
                if self.path.exists():
                    need(host.plain(self.path).stat().st_nlink == 1)
                stage = self.directory / ('.everyday-' + uuid.uuid4().hex + '.tmp')
                try:
                    with stage.open('xb') as stream:
                        stream.write(encode(value)); stream.flush(); os.fsync(stream.fileno())
                    os.replace(stage, self.path)
                finally:
                    if stage.exists(): stage.unlink()
            return {**self.status(token), 'saved': True}
