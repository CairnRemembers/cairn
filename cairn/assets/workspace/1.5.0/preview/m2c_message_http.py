"""V3 message HTTP boundary. Only a reserved runtime can advertise v3 sends."""
import json
import re
import sqlite3
from urllib.parse import parse_qs, urlsplit

from m2c_admission import Refused, need, encode
from m2c_http import check_boundary, strict_body

READS = {'/api/messages/capabilities', '/api/messages/history', '/api/messages/status'}
WRITES = {'/api/messages/send', '/api/messages/cancel'}
RELAY = {'/api/messages/relay', '/api/messages/relay/stop', '/api/messages/relay/continue'}
CONTINUITY = {'/api/rooms/slots/handoff', '/api/rooms/branch'}
TRUST = {'/api/rooms/slots/trust', '/api/trust/policy'}


def request(handler):
    import m2d_images
    image_result = m2d_images.request(handler)
    if image_result is not None: return image_result
    parsed = urlsplit(handler.path)
    app = getattr(handler.server, 'messaging', None)
    runtime = getattr(app, 'hybrid', None)
    if parsed.path not in READS | RELAY | CONTINUITY | TRUST and not (runtime is not None and parsed.path in WRITES):
        return None
    def respond(value, status=200):
        handler.respond(encode(value), 'application/json; charset=utf-8', status=status)
    try:
        need(not parsed.scheme and not parsed.netloc and not parsed.fragment and '#' not in handler.path,
             'Exact local route required.')
        relay_route = parsed.path in RELAY
        write = parsed.path in WRITES | CONTINUITY | TRUST or relay_route and not (parsed.path == '/api/messages/relay' and handler.command == 'GET')
        need(handler.command == ('POST' if write else 'GET'), 'Method not supported.', 'method', 405)
        original = handler.server.everyday_boundary
        # The wire upload uses the existing bounded image policy. The frozen
        # canonical request still has its separate 64 KiB metadata/text cap.
        uploads = runtime is not None and getattr(runtime, 'image_store', None) is not None
        boundary = type(original)(original.origin, app.token,
            max_bytes=65536) if write else original
        # Only this exact image-send route opts into RequestBoundary's larger
        # upload allowance; ordinary JSON/config routes keep their own caps.
        length = check_boundary(boundary, handler, write, image_message=parsed.path == '/api/messages/send' and uploads)
        from m2c_runtime import Runtime
        from everyday_control import Lifecycle
        admitted = (type(runtime) is Runtime and type(runtime.lifecycle) is Lifecycle
                    and runtime.lifecycle is getattr(app, 'everyday', None)
                    and runtime.collaboration_id is not None and runtime.capture_boot == runtime.lifecycle.boot_id)
        if type(runtime) is Runtime and runtime.everyday_mode and runtime.lifecycle is None:
            admitted = getattr(app, 'everyday_runtime', None) is runtime
        if parsed.path == '/api/messages/capabilities':
            need(not parsed.query, 'Unexpected query parameters.')
            respond({'schema': 'ade-message-capabilities/1', 'send_schema': 'ade-message-send/3' if admitted else None,
                     'enabled': admitted, 'slot_identity': 'uuid' if admitted else None,
                     'image_uploads': bool(admitted and uploads),
                     'capture_status': 'UNVERIFIED' if admitted and runtime.everyday_mode else 'PENDING'})
            return True
        need(admitted,
             'Slot messaging is not admitted.', 'unavailable', 503)
        if relay_route:
            need(runtime.everyday_mode and runtime.lifecycle is None and getattr(app, 'relay', None) is not None,
                 'Relay requires Everyday mode.', 'unavailable', 503)
        if parsed.path in CONTINUITY:
            need(runtime.everyday_mode and runtime.lifecycle is None and getattr(app, 'continuity', None) is not None,
                 'Continuity requires Everyday mode.', 'unavailable', 503)
        if parsed.path in TRUST:
            need(runtime.everyday_mode and runtime.lifecycle is None and getattr(app, 'trust', None) is not None,
                 'Trust requires Everyday mode.', 'unavailable', 503)
        if write:
            need(not parsed.query, 'Unexpected query parameters.')
            health = handler.server.everyday_health()
            # Owner recovery remains available after a worker failure; sending
            # still requires RUNNING and STOPPED never admits either write.
            allowed = ('RUNNING', 'UNCLEAN') if parsed.path in ('/api/messages/cancel', '/api/messages/relay/stop') else ('RUNNING',)
            need(type(health) is dict and health.get('state') in allowed, 'Workspace is paused.', 'unavailable', 503)
            handler.connection.settimeout(5)
            raw = handler.rfile.read(length)
            need(len(raw) == length, 'Incomplete request body.')
            body = strict_body(raw)
            if parsed.path == '/api/messages/relay': receipt = app.relay.start(body)
            elif parsed.path == '/api/messages/relay/continue': receipt = app.relay.resume(body)
            elif parsed.path == '/api/messages/relay/stop': receipt = app.relay.stop(body)
            elif parsed.path == '/api/rooms/slots/handoff': receipt = app.continuity.handoff(body)
            elif parsed.path == '/api/rooms/branch': receipt = app.continuity.branch(body)
            elif parsed.path == '/api/rooms/slots/trust': receipt = app.trust.set_slot(body)
            elif parsed.path == '/api/trust/policy': receipt = app.trust.set_policy(body)
            elif parsed.path == '/api/messages/cancel':
                relay = getattr(app, 'relay', None) if runtime.everyday_mode else None
                receipt = relay.cancel(body) if relay is not None else runtime.cancel(body)
            else: receipt = runtime.submit(body)
            # Native dispatch belongs to the existing worker, never this
            # request thread. Relay progress is available through its GET route.
            handler.server.messaging.maintenance_worker.notify_saved()
            respond(receipt)
        else:
            values = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
            need(all(len(v) == 1 for v in values.values()), 'Repeated query field.')
            if relay_route:
                need(set(values) == {'room_id'}, 'Room ID required.')
                respond(app.relay.status(values['room_id'][0]))
            elif parsed.path == '/api/messages/status':
                need(set(values) == {'id'}, 'Message ID required.')
                respond(runtime.status(values['id'][0]))
            else:
                need(set(values) in ({'room_id'}, {'room_id', 'after'}), 'Room ID required.')
                cursor = values.get('after', ['0'])[0]
                need(re.fullmatch(r'0|[1-9][0-9]{0,15}', cursor), 'Invalid history cursor.')
                respond(runtime.history(values['room_id'][0], int(cursor)))
    except Refused as exc:
        handler.close_connection = True
        respond({'error': str(exc), 'code': exc.code, 'save_state': 'UNCONFIRMED'}, exc.status)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        handler.close_connection = True
        respond({'error': 'Invalid message request.', 'save_state': 'UNCONFIRMED'}, 400)
    except Exception:
        handler.close_connection = True
        respond({'error': 'Message state is unavailable. Preserve this message ID.', 'save_state': 'UNCONFIRMED'}, 503)
    return True
