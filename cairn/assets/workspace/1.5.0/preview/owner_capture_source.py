"""Pure version-aware owner representation shared by capture and read-only admission."""
import hashlib
import json
import re

def sha(text): return hashlib.sha256(text.encode("utf-8")).hexdigest()


def capture_source(row, scrub=lambda value:value):
    """Keep text capture identical; represent empty-body pictures by durable metadata."""
    if 'request_v3' in row:
        from message_request_v3 import validate, capture_text
        from m2c_admission import digest
        if 'request_v2' in row: raise ValueError('Ambiguous capture request version.')
        request = validate(row['request_v3']); owner = request['owner']
        images = [{k: i[k] for k in ('name', 'mime', 'sha256', 'size')} for i in owner['attachments']]
        if (owner['id'] != row['id'] or owner['text'] != row['body']
                or owner['slot_ids'] != json.loads(row['recipients'])
                or row['request_sha'] != digest(request) or row.get('attachments', []) != images
                or row['origin'] != 'local_same_origin_ade' or row['author'] != 'Owner'):
            raise ValueError('Canonical capture source differs from the saved slot request.')
        return capture_text(request)
    if 'request_v2' in row:
        from message_request_v2 import validate, capture_text, encoded
        request=validate(row['request_v2']);owner=request['owner']
        expected_images=[{k:i[k] for k in ('name','mime','sha256','size')} for i in owner['attachments']]
        if (owner['id']!=row['id'] or owner['text']!=row['body']
                or owner['recipients']!=json.loads(row['recipients'])
                or row['request_sha']!=sha(encoded(request))
                or row.get('attachments',[])!=expected_images
                or row['origin']!='local_same_origin_ade' or row['author']!='Owner'):
            raise ValueError('Canonical capture source differs from the saved owner request.')
        return capture_text(request)
    body = row['body']
    if body.strip(): return body
    images = row.get('attachments', [])
    if not isinstance(images, list) or not 1 <= len(images) <= 4:
        raise ValueError('An empty message needs durable picture metadata.')
    metadata = []
    for image in images:
        if not isinstance(image, dict): raise ValueError('Invalid durable picture metadata.')
        name, mime, size, digest = (image.get(k) for k in ('name','mime','size','sha256'))
        if (not isinstance(name, str) or not name.strip() or len(name) > 240
                or mime not in ('image/png','image/jpeg','image/webp')
                or type(size) is not int or not 0 < size <= 5*1024*1024
                or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)):
            raise ValueError('Invalid durable picture metadata.')
        metadata.append(dict(name=scrub(name),mime=mime,size=size,sha256=digest))
    return '[Owner sent '+str(len(metadata))+' image(s); attachment metadata only; image content not transcribed: '+json.dumps(metadata,ensure_ascii=False,sort_keys=True)+']'


def capture_identity(row, collaboration_id):
    """Legacy IDs/body hashes are unchanged; v2 pins the complete typed source."""
    version = 3 if 'request_v3' in row else 2 if 'request_v2' in row else 1
    source=capture_source(row) if version > 1 else row['body']
    namespace='ade-owner-v'+str(version)
    return sha(namespace+'\0'+collaboration_id+'\0'+row['id'])[:32],sha(source)


def owner_source(c, row):
    """One version-aware capture representation, shared by writer and gate."""
    fields = ('position', 'id', 'created', 'body', 'recipients', 'request_sha', 'origin', 'author')
    source = dict(zip(fields, row)); mid = source['id']
    source['attachments'] = [dict(zip(('name', 'mime', 'sha256', 'size'), r)) for r in c.execute(
        'SELECT name,mime,sha256,size FROM attachments WHERE message_id=? ORDER BY position LIMIT 5', (mid,))]
    for version in (2, 3):
        table = 'message_requests_v' + str(version)
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            if version == 2:
                from message_store_v2 import load
            else:
                from message_request_v3 import load_frozen as load
            request = load(c, mid)
            if request is not None:
                source['request_v' + str(version)] = request
                room = c.execute('SELECT conversation_id FROM message_conversations WHERE message_id=?', (mid,)).fetchone()
                if room is None or room[0] != request['owner']['conversation_id' if version == 2 else 'room_id']:
                    raise ValueError('Canonical capture room changed.')
    if not any(k in source for k in ('request_v2', 'request_v3')):
        # A UUID-addressed message must never degrade to untyped legacy capture.
        if any(r not in ('claude', 'codex', 'specs') for r in json.loads(source['recipients'])):
            raise ValueError('Slot capture is missing its immutable request.')
    capture_source(source)
    return source
