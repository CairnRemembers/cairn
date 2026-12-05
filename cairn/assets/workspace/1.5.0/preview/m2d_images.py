"""Read-only assistant image previews scoped to an admitted slot workspace."""
import os
from pathlib import Path, PurePosixPath
import stat
from urllib.parse import parse_qs, urlsplit

import platform_api as host
from m2c_admission import need, identifier, Refused, encode
from m2c_http import check_boundary

MAX_IMAGE = 8 << 20
MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp'}


def image(root, relative, *, expected_identity=None):
    need(type(relative) is str and 0 < len(relative) <= 2048 and
         not any(c in relative for c in ('\\', ':', '\x00', '%')),
         'A workspace-relative image path is required.')
    parts = relative.split('/')
    need(not any(p in ('', '.', '..') for p in parts) and not PurePosixPath(relative).is_absolute(),
         'Image traversal is not allowed.')
    suffix = PurePosixPath(relative).suffix.lower()
    need(suffix in MIME, 'Only PNG, JPEG and WebP images are supported.', 'unsupported_image', 415)
    root = host.plain(Path(root))
    need(root.is_dir())
    info = root.stat()
    identity = expected_identity or (info.st_dev, info.st_ino)
    path = root.joinpath(*parts)
    # The facade pins all parent components and refuses reparse points at open.
    # Validate the actual handle, not merely a pre-open path resolution.
    with host.pinned_file(path) as stream:
        current = host.plain(root).stat()
        need((current.st_dev, current.st_ino) == tuple(identity),
             'Workspace identity changed.', 'conflict', 409)
        before = os.fstat(stream.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and 0 < before.st_size <= MAX_IMAGE,
             'Image is not a bounded unlinked regular file.')
        raw = stream.read(MAX_IMAGE + 1)
        after = os.fstat(stream.fileno())
        need((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) ==
             (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) and len(raw) == before.st_size,
             'Image changed during preview.', 'conflict', 409)
    valid = ((suffix == '.png' and raw.startswith(b'\x89PNG\r\n\x1a\n')) or
             (suffix in ('.jpg', '.jpeg') and raw.startswith(b'\xff\xd8\xff')) or
             (suffix == '.webp' and raw[:4] == b'RIFF' and raw[8:12] == b'WEBP'
              and int.from_bytes(raw[4:8], 'little') + 8 == len(raw)))
    need(valid, 'Image signature does not match its type.', 'unsupported_image', 415)
    return raw, MIME[suffix]


def request(handler):
    parsed = urlsplit(handler.path)
    if parsed.path != '/api/messages/workspace-image': return None
    try:
        need(handler.command == 'GET', 'Method not supported.', 'method', 405)
        need(not parsed.scheme and not parsed.netloc and not parsed.fragment and '#' not in handler.path)
        check_boundary(handler.server.everyday_boundary, handler, False)
        query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=3)
        need(set(query) == {'room_id', 'slot_id', 'path'} and all(len(v) == 1 for v in query.values()))
        room, sid = identifier(query['room_id'][0]), identifier(query['slot_id'][0])
        config = getattr(handler.server, 'm2c_config', None)
        need(config is not None, 'Workspace images are unavailable.', 'unavailable', 503)
        rows = [s for s in config.store.read()['slots'] if s['room_id'] == room and s['slot_id'] == sid]
        need(len(rows) == 1, 'Slot is not admitted.', 'unavailable', 404)
        root = config.store.catalog.workspace(rows[0]['workspace_id'])
        info = root.stat()
        raw, mime = image(root, query['path'][0], expected_identity=(info.st_dev, info.st_ino))
        # Handler.respond supplies no-store and nosniff to binary responses too.
        handler.respond(raw, mime, status=200)
    except Refused as exc:
        handler.respond(encode({'error': str(exc), 'code': exc.code}), 'application/json', status=exc.status)
    except (OSError, ValueError, TypeError):
        handler.respond(encode({'error': 'Workspace image is unavailable.'}), 'application/json', status=404)
    return True
