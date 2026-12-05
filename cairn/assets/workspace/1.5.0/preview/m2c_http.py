"""Exact Everyday configuration routes; no route grants native dispatch.

The sealed runtime must explicitly supply the service and its admitted store.
Browser choices cannot enable a provider or select a filesystem destination.
"""
import json
import secrets
import sqlite3
from urllib.parse import parse_qs, urlsplit
import uuid

from m2c_admission import Refused, need, exact, identifier, encode, digest, builtin_profiles

GET = frozenset(('/api/appearance', '/api/teammates/session', '/api/teammates',
    '/api/setups', '/api/config/export', '/api/config/backups', '/api/config/migration-preview',
    '/api/teammates/export', '/api/teammates/backups', '/api/shelf', '/api/workflow-example',
    '/api/rooms/slots', '/api/chats', '/api/workspaces'))
POST = frozenset(('/api/appearance', '/api/teammates', '/api/setups', '/api/config/import-preview',
    '/api/config/import-apply', '/api/config/backup', '/api/config/recovery-preview',
    '/api/config/recover', '/api/config/migrate', '/api/teammates/backup',
    '/api/teammates/recovery-preview', '/api/teammates/recover',
    '/api/teammates/import-preview', '/api/teammates/import-apply', '/api/rooms/slots',
    '/api/real-context/preview'))
PATHS = GET | POST
IMPORTS = frozenset(('/api/config/import-preview', '/api/config/import-apply',
                    '/api/teammates/import-preview', '/api/teammates/import-apply'))
ALIASES = {p: p.replace('/api/teammates/', '/api/config/') for p in (
    '/api/teammates/backups', '/api/teammates/backup', '/api/teammates/recovery-preview',
    '/api/teammates/recover', '/api/teammates/import-preview', '/api/teammates/import-apply')}


def strict_body(raw):
    def pairs(items):
        out = {}
        for key, value in items:
            need(key not in out, 'Duplicate JSON field.')
            out[key] = value
        return out
    value = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs,
                       parse_constant=lambda _: need(False, 'Nonfinite JSON value.'))
    need(type(value) is dict, 'JSON object required.')
    return value


def check_boundary(boundary, handler, write, *, image_message=False):
    try:
        if image_message:
            return boundary.check(handler, write=write, image_message=True)
        return boundary.check(handler, write=write)
    except Exception as exc:
        status = getattr(exc, 'status', 503)
        raise Refused('The local request could not be verified.', 'boundary',
                      status if status in (400, 403, 405, 408, 413, 415) else 503) from exc


class Service:
    def __init__(self, store, *, boundary, seat_identity=None, shelf=None, example=None,
                 context_preview=None, lifecycle=None):
        self.store = store
        self.lifecycle=lifecycle
        if lifecycle is not None:
            from everyday_control import Lifecycle
            need(type(lifecycle) is Lifecycle, 'Reserved config lifecycle required.')
        self.token = secrets.token_urlsafe(32)
        self.boundaries = {limit: type(boundary)(boundary.origin, self.token,
            header='X-Cairn-CSRF', max_bytes=limit) for limit in (65536, 327680)}
        self.shelf, self.example = shelf, example
        self.context_preview = context_preview
        self.seat_key = digest(seat_identity) if seat_identity is not None else None
        self.appearance_id = str(uuid.uuid5(uuid.NAMESPACE_URL, 'cairn:appearance:' + self.seat_key)) if self.seat_key else None

    def appearance(self, body=None):
        need(self.seat_key is not None, 'Appearance identity is unavailable.', 'unavailable', 503)
        state = self.store.read()
        row = next((p for p in state['teammates'] if p['profile']['id'] == self.appearance_id), None)
        if body is None:
            return {'seat_key': self.seat_key, 'profile_id': self.appearance_id,
                'store_id': state['store_id'], 'generation': state['generation'],
                'revision': state['revision'], 'rev': row['rev'] if row else 0,
                'rock': row['profile']['rock'] if row else 'steady',
                'color': row['profile']['color'] if row else None}
        exact(body, {'operation_id', 'store_id', 'generation', 'expected_revision',
                     'expected_rev', 'seat_key', 'rock', 'color'})
        need(body['seat_key'] == self.seat_key, 'Appearance belongs to another seat.', 'conflict', 409)
        profile = row['profile'].copy() if row else {'id': self.appearance_id, 'name': 'You',
            'role': '', 'personality': '', 'instructions': '', 'default_provider': 'codex', 'default_model': ''}
        profile.update(rock=body['rock'], color=body['color'])
        return self.store.save({k: v for k, v in body.items() if k not in ('seat_key', 'rock', 'color')} | {'profile': profile})

    def read(self, path, query):
        if path == '/api/teammates/session': return {'enabled': True, 'token': self.token}
        if path == '/api/appearance': return self.appearance()
        if path == '/api/teammates':
            state = {k: v for k, v in self.store.read().items() if k != 'slots'}
            rows = {p['id']: {'profile': p, 'rev': 0} for p in builtin_profiles()}
            rows.update({p['profile']['id']: p for p in state['teammates']})
            return {**state, 'teammates': list(rows.values())}
        if path == '/api/workspaces': return self.store.catalog.workspace_options()
        if path == '/api/rooms/slots':
            result=self.store.slots(query['room_id'])
            if hasattr(self,'helpers'):
                for item in result['slots']:
                    field='gemini_watch' if item['provider']=='gemini' else 'claude_watch'
                    try:item[field]=self.helpers.status(item)
                    except (OSError,ValueError):item[field]={'ready':False,'state':'UNAVAILABLE'}
            if hasattr(self, 'slot_status'):
                result['slots'] = [self.slot_status(item) for item in result['slots']]
            return result
        if path == '/api/chats': return self.store.catalog.chats(query['provider'])
        readers = {'/api/config/migration-preview': self.store.migration_preview,
                   '/api/shelf': self.shelf, '/api/workflow-example': self.example}
        methods = {'/api/config/export': 'export', '/api/teammates/export': 'export_profiles',
                   '/api/config/backups': 'backups', '/api/setups': 'read_setups'}
        reader = readers.get(path) or getattr(self.store, methods.get(path, '_unavailable'), None)
        need(callable(reader), 'This configuration operation is unavailable.', 'unavailable', 503)
        return reader()

    def write(self, path, body):
        if self.lifecycle is None:return self._write(path,body)
        with self.lifecycle.operation('save'):
            self.lifecycle.preflight('save')
            if path=='/api/real-context/preview':return self._write(path,body)
            with self.lifecycle.effect_boundary():
                self.lifecycle.preflight('save_commit')
                return self._write(path,body)

    def _write(self, path, body):
        if path == '/api/appearance': return self.appearance(body)
        if path == '/api/real-context/preview':
            need(callable(self.context_preview), 'Context preview is unavailable.', 'unavailable', 503)
            exact(body, {'room_id', 'slot_ids', 'mode', 'query', 'tokens'})
            identifier(body['room_id'])
            need(type(body['slot_ids']) is list and body['slot_ids'] and len(body['slot_ids']) <= 16)
            for sid in body['slot_ids']: identifier(sid)
            need(len(set(body['slot_ids'])) == len(body['slot_ids']) and body['mode'] in ('project', 'query')
                 and type(body['tokens']) is int and body['tokens'] in (800, 2000, 4000)
                 and type(body['query']) is str and len(body['query']) <= 4000)
            return self.context_preview(body)
        methods = {'/api/teammates': 'save', '/api/rooms/slots': 'save_slot', '/api/setups': 'save_setup',
            '/api/config/import-preview': 'preview_import', '/api/config/import-apply': 'import_apply',
            '/api/config/backup': 'backup', '/api/config/recovery-preview': 'recovery_preview',
            '/api/config/recover': 'recover', '/api/config/migrate': 'migrate'}
        method = getattr(self.store, methods.get(path, '_unavailable'), None)
        need(callable(method), 'This configuration operation is unavailable.', 'unavailable', 503)
        if path == '/api/config/backup':
            exact(body, set()); return method()
        if path == '/api/config/recovery-preview':
            exact(body, {'backup_id'}); return method(body['backup_id'])
        if path == '/api/config/import-preview':
            exact(body, {'document'} | ({'choices'} if 'choices' in body else set()))
            return method(body['document'], body['choices']) if 'choices' in body else method(body['document'])
        result=method(body)
        if path=='/api/rooms/slots' and hasattr(self,'helpers'):self.helpers.sync()
        return result


def request(handler):
    """Return None for non-M2C routes; all recognized routes finish here."""
    try:
        parsed = urlsplit(handler.path)
    except ValueError:
        return None
    if parsed.path not in PATHS: return None
    # Existing real-context GET stays in its enrolled read-only adapter.
    if parsed.path == '/api/real-context/preview' and handler.command == 'GET': return None
    service = getattr(handler.server, 'm2c_config', None)
    def respond(value, status=200):
        handler.respond(encode(value), 'application/json; charset=utf-8', status=status)
    try:
        need(not parsed.scheme and not parsed.netloc and not parsed.fragment and '#' not in handler.path,
             'Exact local route required.')
        method = handler.command
        need(method in ('GET', 'POST') and parsed.path in (GET if method == 'GET' else POST),
             'Method not supported.', 'method', 405)
        if service is None:
            # Even disabled-session discovery keeps the admitted read boundary.
            boundary = handler.server.everyday_boundary
            check_boundary(boundary, handler, method == 'POST')
            need(not parsed.query, 'Unexpected query parameters.')
            if parsed.path == '/api/teammates/session' and method == 'GET':
                respond({'enabled': False, 'token': None}); return True
            raise Refused('This workspace has no admitted M2C configuration service.', 'unavailable', 503)
        boundary = service.boundaries[327680 if parsed.path in IMPORTS else 65536]
        length = check_boundary(boundary, handler, method == 'POST')
        query = {}
        if method == 'GET' and parsed.path in ('/api/rooms/slots', '/api/chats'):
            values = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
            expected = {'room_id'} if parsed.path == '/api/rooms/slots' else {'provider'}
            need(set(values) == expected and all(len(v) == 1 for v in values.values()), 'Invalid selection query.')
            query = {k: v[0] for k, v in values.items()}
        else:
            need(not parsed.query, 'Unexpected query parameters.')
        path = ALIASES.get(parsed.path, parsed.path)
        if method == 'GET':
            result = service.read(path, query)
        else:
            handler.connection.settimeout(5)
            raw = handler.rfile.read(length)
            need(len(raw) == length, 'Incomplete request body.')
            body = strict_body(raw)
            if parsed.path in IMPORTS:
                need('document' in body and len(encode(body['document'])) <= 262144
                     and len(encode({k: v for k, v in body.items() if k != 'document'})) <= 65536,
                     'Import exceeds its limit.', 'size', 413)
            result = service.write(path, body)
        respond(result)
    except Refused as exc:
        handler.close_connection = True
        respond({'error': str(exc), 'code': exc.code}, exc.status)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        handler.close_connection = True
        respond({'error': 'Invalid configuration request.', 'code': 'invalid'}, 400)
    except (OSError, sqlite3.Error):
        handler.close_connection = True
        respond({'error': 'Configuration unavailable. Preserve the pending operation.', 'code': 'unavailable'}, 503)
    except Exception as exc:
        # RequestBoundary exceptions have a safe numeric status, never return
        # their message or arbitrary exception names to the browser.
        handler.close_connection = True
        status = getattr(exc, 'status', 503)
        respond({'error': 'The local request could not be verified.', 'code': 'boundary'},
                status if status in (400, 403, 405, 408, 413, 415) else 503)
    return True
