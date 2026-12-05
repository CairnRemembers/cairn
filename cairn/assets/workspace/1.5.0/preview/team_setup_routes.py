"""Loopback config API; only collection import accepts the larger envelope."""
import json
import secrets
import sqlite3
import time
from urllib.parse import urlsplit
from _ade_teammate_routes import TeammateRoutes, configure
from _ade_teammate_store import StoreError, MAX_BYTES, encode, exact

IMPORT_PATHS = {'/api/config/import-preview', '/api/config/import-apply'}
COLLECTION_BYTES = 256 * 1024
IMPORT_BYTES = COLLECTION_BYTES + MAX_BYTES


class TeamSetupRoutes(TeammateRoutes):
    def teammate_request(self):
        parsed = urlsplit(self.path)
        if not any(parsed.path == p or parsed.path.startswith(p + '/')
                   for p in ('/api/teammates', '/api/setups', '/api/config')):
            return False
        self.teammate_body_read = False
        try:
            authority = f'127.0.0.1:{self.server.server_port}'
            if self.headers.get_all('Host') != [authority]:
                raise StoreError('origin', 'Use this preview’s advertised local address.', 403)
            origins = self.headers.get_all('Origin')
            if origins is not None and origins != ['http://' + authority]:
                raise StoreError('origin', 'Origin rejected.', 403)
            site = self.headers.get_all('Sec-Fetch-Site')
            if site is not None and site not in (['same-origin'], ['none']):
                raise StoreError('origin', 'Cross-origin request rejected.', 403)
            if parsed.query or parsed.fragment:
                raise StoreError('invalid', 'Query parameters are not supported.')
            store = getattr(self.server, 'teammates', None)
            path = parsed.path
            if self.command == 'GET' and path == '/api/teammates/session':
                self.teammate_json({'enabled': store is not None,
                                     'token': self.server.teammate_token if store else None})
                return True
            if store is None:
                raise StoreError('disabled', 'Saving is not enabled in this preview.', 503)
            if self.command == 'GET':
                if path in ('/api/teammates', '/api/setups'): result = store.read()
                elif path == '/api/config/export': result = store.export()
                elif path == '/api/teammates/export': result = store.export_profiles()
                elif path in ('/api/config/backups', '/api/teammates/backups'):
                    result = {'backups': store.backups()}
                elif path == '/api/config/migration-preview': result = store.migration_preview()
                elif path == '/api/config/downgrade-preview': result = store.downgrade_preview()
                else: raise StoreError('missing', 'Unknown route.', 404)
            elif self.command in ('POST', 'PUT'):
                if origins != ['http://' + authority]:
                    raise StoreError('origin', 'An exact same-origin request is required.', 403)
                tokens = self.headers.get_all('X-Cairn-CSRF')
                if tokens is None or len(tokens) != 1 or not secrets.compare_digest(tokens[0], self.server.teammate_token):
                    raise StoreError('token', 'Refresh this preview before retrying.', 403)
                lengths = self.headers.get_all('Content-Length')
                if self.headers.get_all('Transfer-Encoding') or lengths is None or len(lengths) != 1 or not lengths[0].isdigit():
                    raise StoreError('invalid', 'Unambiguous Content-Length required.')
                length = int(lengths[0])
                limit = IMPORT_BYTES if path in IMPORT_PATHS else MAX_BYTES
                if length > limit:
                    raise StoreError('size', f'Request exceeds {limit // 1024} KiB.', 413)
                if self.headers.get_all('Content-Type') not in (['application/json'], ['application/json; charset=utf-8']):
                    raise StoreError('type', 'JSON is required.', 415)
                with self.server.teammate_rate_lock:
                    stamp, balance = self.server.teammate_rate
                    current = time.monotonic()
                    balance = min(60, balance + current - stamp)
                    self.server.teammate_rate = [current, max(0, balance - 1)]
                    if balance < 1:
                        raise StoreError('rate', 'Too many requests. Wait briefly and retry.', 429)
                self.connection.settimeout(5)
                raw = self.rfile.read(length)
                self.teammate_body_read = True
                if len(raw) != length:
                    raise StoreError('invalid', 'Incomplete JSON request.')
                def pairs(items):
                    value = {}
                    for key, item in items:
                        if key in value: raise ValueError('Duplicate field')
                        value[key] = item
                    return value
                body = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs,
                                  parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite JSON')))
                if not isinstance(body, dict): raise ValueError('Object required')
                if path in IMPORT_PATHS:
                    if 'document' not in body: raise StoreError('invalid', 'Import document required.')
                    if len(encode(body['document'])) > COLLECTION_BYTES:
                        raise StoreError('size', 'Collection exceeds 256 KiB.', 413)
                    if len(encode({k: v for k, v in body.items() if k != 'document'})) > MAX_BYTES:
                        raise StoreError('size', 'Import controls exceed 64 KiB.', 413)
                if path == '/api/teammates': result = store.save(body)
                elif path == '/api/setups': result = store.save_setup(body)
                elif self.command != 'POST': raise StoreError('method', 'POST required.', 405)
                elif path == '/api/config/import-preview':
                    exact(body, {'document'} | ({'choices'} if 'choices' in body else set()))
                    result = store.preview_import(body['document'], body['choices']) if 'choices' in body else store.preview_import(body['document'])
                elif path == '/api/config/import-apply': result = store.import_apply(body)
                elif path == '/api/teammates/import-preview':
                    exact(body, {'document'}); result = store.preview_profile_import(body['document'])
                elif path == '/api/teammates/import-apply': result = store.import_profiles_apply(body)
                elif path in ('/api/config/backup', '/api/teammates/backup'):
                    exact(body, set()); result = store.backup()
                elif path in ('/api/config/recovery-preview', '/api/teammates/recovery-preview'):
                    exact(body, {'backup_id'}); result = store.recovery_preview(body['backup_id'])
                elif path in ('/api/config/recover', '/api/teammates/recover'): result = store.recover(body)
                elif path == '/api/config/migrate': result = store.migrate(body)
                elif path == '/api/config/downgrade': result = store.downgrade(body)
                else: raise StoreError('missing', 'Unknown route.', 404)
            else:
                raise StoreError('method', 'Method not supported.', 405)
            self.teammate_json(result)
        except StoreError as exc:
            self.close_connection = True
            self.drain_rejected_body()
            self.teammate_json({'error': str(exc), 'code': exc.code, 'current': exc.current}, exc.status)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            self.close_connection = True
            self.teammate_json({'error': 'Invalid JSON request.', 'code': 'invalid'}, 400)
        except (sqlite3.Error, OSError):
            self.close_connection = True
            self.teammate_json({'error': 'Store unavailable. Preserve your draft and verify any pending save before using a new operation.', 'code': 'unavailable'}, 503)
        return True
