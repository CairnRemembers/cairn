"""Narrow loopback-only teammate API for the explicit ADE candidate writer."""
import json
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlsplit
from _ade_teammate_store import StoreError, MAX_BYTES, encode, exact


def configure(server, store):
    server.teammates = store
    server.teammate_token = secrets.token_urlsafe(32)
    server.teammate_rate_lock = threading.Lock()
    server.teammate_rate = [time.monotonic(), 60.0]


class TeammateRoutes:
    def teammate_request(self):
        parsed = urlsplit(self.path)
        if not parsed.path.startswith('/api/teammates'):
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
            route = parsed.path.removeprefix('/api/teammates')
            if self.command == 'GET':
                if route == '/session':
                    self.teammate_json({'enabled': store is not None, 'token': self.server.teammate_token if store else None})
                    return True
                if store is None:
                    raise StoreError('disabled', 'Saving is not enabled in this preview.', 503)
                if route == '': result = store.read()
                elif route == '/export': result = store.export()
                elif route == '/backups': result = {'backups': store.backups()}
                else: raise StoreError('missing', 'Unknown route.', 404)
            elif self.command in ('POST', 'PUT'):
                if store is None:
                    raise StoreError('disabled', 'Saving is not enabled in this preview.', 503)
                if origins != ['http://' + authority]:
                    raise StoreError('origin', 'An exact same-origin request is required.', 403)
                tokens = self.headers.get_all('X-Cairn-CSRF')
                if tokens is None or len(tokens) != 1 or not secrets.compare_digest(tokens[0], self.server.teammate_token):
                    raise StoreError('token', 'Refresh this preview before retrying.', 403)
                lengths = self.headers.get_all('Content-Length')
                if self.headers.get_all('Transfer-Encoding') or lengths is None or len(lengths) != 1 or not lengths[0].isdigit():
                    raise StoreError('invalid', 'Unambiguous Content-Length required.')
                length = int(lengths[0])
                if length > MAX_BYTES:
                    raise StoreError('size', 'Request exceeds 64 KiB.', 413)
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
                if route == '' and self.command in ('POST', 'PUT'): result = store.save(body)
                elif self.command != 'POST': raise StoreError('method', 'POST required.', 405)
                elif route == '/import-preview':
                    exact(body, {'document'}); result = store.preview_import(body['document'])
                elif route == '/import-apply': result = store.import_apply(body)
                elif route == '/backup':
                    exact(body, set()); result = store.backup()
                elif route == '/recovery-preview':
                    exact(body, {'backup_id'}); result = store.recovery_preview(body['backup_id'])
                elif route == '/recover': result = store.recover(body)
                else: raise StoreError('missing', 'Unknown route.', 404)
            else:
                raise StoreError('method', 'Method not supported.', 405)
            self.teammate_json(result)
        except StoreError as exc:
            self.close_connection = True
            self.drain_rejected_body()
            self.teammate_json({'error': str(exc), 'code': exc.code, 'current': exc.current}, exc.status)
        except (ValueError, TypeError, UnicodeError):
            self.close_connection = True
            self.teammate_json({'error': 'Invalid JSON request.', 'code': 'invalid'}, 400)
        except (sqlite3.Error, OSError):
            self.close_connection = True
            self.teammate_json({'error': 'Store unavailable. Preserve your draft; if a save was sent, verify its outcome before retrying with a new operation.', 'code': 'unavailable'}, 503)
        return True

    def drain_rejected_body(self):
        # Windows can reset a connection closed with an unread request body,
        # discarding the rejection response. Drain only a bounded amount, never
        # parse it or touch storage. Ambiguous framing still ends the connection.
        if self.command not in ('POST', 'PUT') or self.teammate_body_read:
            return
        lengths = self.headers.get_all('Content-Length')
        valid = lengths and len(lengths) == 1 and lengths[0].isdigit() and not self.headers.get_all('Transfer-Encoding')
        remaining = min(int(lengths[0]), MAX_BYTES) if valid else MAX_BYTES
        self.connection.settimeout(.2)
        try:
            while remaining:
                chunk = self.rfile.read1(remaining)
                if not chunk: break
                remaining -= len(chunk)
        except OSError:
            pass

    def teammate_json(self, result, status=200):
        self.respond(encode(result), 'application/json; charset=utf-8', status=status)
