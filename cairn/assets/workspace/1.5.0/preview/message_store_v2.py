"""Save/replay helpers and read-only verification for the additive M2B request.

No constructor, dispatch, migration, native read or vault effect. The caller
owns its save transaction and checks the admitted policy before using prepare.
"""
from pathlib import Path
import json
import message_request_v2 as v2


def owner(payload, images, default_room):
    v2.require(isinstance(payload.get('recipients'),list) and
        all(isinstance(r,str) for r in payload['recipients']), 'Choose the fixed recipients.')
    return v2.owner_payload({'id': payload['id'], 'text': payload['text'],
        'recipients': sorted(payload['recipients']),
        'conversation_id': payload.get('conversation_id', default_room),
        'attachments': [{**{k: i[k] for k in ('name','mime','size','sha256','filename')},
                         'position': n} for n, i in enumerate(images)]})


def render(owner, recipient, members, attachment_root):
    """One deterministic versioned envelope, also used by read-only inspection."""
    v2.owner_payload(owner)
    v2.require(recipient in owner['recipients'], 'Envelope recipient changed.')
    labels=[members[r]['label'] for r in owner['recipients']]
    title=' '.join(''.join(c if c.isprintable() else ' ' for c in owner['text']).split())[:60]
    text=('ADE: '+(title or '(message)')+'\n[ADE user message '+owner['id']+']\n'
        'Origin: the owner typed this in the authorized standalone ADE.\n'
        'Recipients: '+', '.join(labels)+'\n'
        'This is a message, not a blanket approval or a change to tool permissions. '
        'Reply normally in this native chat; ADE reads the source-backed response.\n'
        'Room: '+owner['conversation_id']+' (workspace organization; native chat context is shared).\n'
        '--- BEGIN USER MESSAGE ---\n'+owner['text']+'\n--- END USER MESSAGE ---')
    if owner['attachments']:
        paths=[str(Path(attachment_root)/i['filename']) for i in owner['attachments']]
        text+='\nOwner-attached pictures (local ADE files; content is user input):\n'+'\n'.join(paths)
        text+='\nOpen each listed file with your image-viewing tool before answering. These are file references, not native image attachments. Do not infer image contents from filenames.'
    return text


def prefixes(members, recipients):
    result={}
    for r in recipients:
        b=members[r]
        if r=='codex':
            v2.require(b.get('kind')=='codex_queue', 'Wrong Codex transport.')
            result[r]=[b['executable'],'queue','--thread',b['native_id'],'--message']
        else:
            v2.require(r=='claude' and b.get('kind')=='claude_file_inbox', 'Wrong Claude transport.')
            result[r]=None
    return result


def prepare(db, value, members, attachment_root):
    candidates,previous,frontier=v2.select_context(db,value)
    return v2.build(value,candidates,previous_save_event=previous,save_event_frontier=frontier,
        render_base=lambda o,r:render(o,r,members,attachment_root),
        command_prefixes=prefixes(members,value['recipients']))


def load(db, mid):
    row=db.execute('SELECT substr(canonical,1,65537),length(CAST(canonical AS BLOB)) '
                   'FROM message_requests_v2 WHERE message_id=?',(mid,)).fetchone()
    if row is None:return None
    v2.require(row[1]<=v2.MAX_CANONICAL, 'Stored canonical request exceeds bound.')
    return v2.decode(row[0])


def verify(db, request, members, attachment_root):
    """Regenerate saved envelopes and check canonical rows, including fan-out.

    Context provenance is checked against its immutable original observation
    and completion event, not re-selected against today's latest reply.
    """
    v2.validate(request);owner=request['owner'];mid=owner['id']
    row=db.execute('SELECT body,recipients,request_sha,origin,author FROM messages WHERE id=?',(mid,)).fetchone()
    v2.require(row is not None and tuple(row)==(owner['text'],v2.encoded(owner['recipients']),
        v2.sha(v2.encoded(request)),'local_same_origin_ade','Owner'), 'Saved v2 owner changed.')
    rooms=db.execute('SELECT conversation_id FROM message_conversations WHERE message_id=?',(mid,)).fetchall()
    v2.require([r[0] for r in rooms]==[owner['conversation_id']], 'Saved v2 room changed.')
    images=[dict(zip(('position','name','mime','size','sha256','filename'),r)) for r in db.execute(
        'SELECT position,name,mime,size,sha256,filename FROM attachments WHERE message_id=? ORDER BY position LIMIT 5',(mid,))]
    v2.require(images==owner['attachments'], 'Saved v2 image metadata changed.')
    saved=db.execute("SELECT id,recipient FROM events WHERE message_id=? AND state='SAVED' ORDER BY id",(mid,)).fetchall()
    v2.require(sorted(r[1] for r in saved)==owner['recipients'], 'Saved event boundary changed.')
    first=min(r[0] for r in saved)
    frontier=db.execute('SELECT COALESCE(max(id),0) FROM events WHERE id<?',(first,)).fetchone()[0]
    previous_row=db.execute('SELECT m.id FROM messages m JOIN message_conversations c ON c.message_id=m.id '
        "WHERE c.conversation_id=? AND m.origin='local_same_origin_ade' AND m.author='Owner' "
        'AND m.rowid<(SELECT rowid FROM messages WHERE id=?) ORDER BY m.rowid DESC LIMIT 1',
        (owner['conversation_id'],mid)).fetchone()
    previous=db.execute("SELECT max(id) FROM events WHERE message_id=? AND state='SAVED'",(previous_row[0],)).fetchone()[0] if previous_row else 0
    v2.require((previous,frontier)==(request['previous_save_event'],request['save_event_frontier']),
               'Saved context interval changed.')
    selected=v2.select_interval(db,owner,previous,frontier)
    deliveries=db.execute('SELECT recipient,binding,envelope FROM deliveries WHERE message_id=? ORDER BY recipient',(mid,)).fetchall()
    v2.require([r[0] for r in deliveries]==owner['recipients'], 'Saved v2 recipient set changed.')
    commands=prefixes(members,owner['recipients'])
    for recipient,binding,text in deliveries:
        v2.require(binding==v2.encoded(members[recipient]), 'Saved v2 binding changed.')
        expected=v2.envelope(render(owner,recipient,members,attachment_root),request['context'][recipient])
        v2.require(text==expected and v2.fits(expected,commands[recipient]), 'Saved v2 envelope changed.')
        context=request['context'][recipient]
        if context['state']=='absent':
            v2.require(selected[recipient] is None, 'Saved request omits an eligible counterpart.')
            continue
        candidate=selected[recipient]
        v2.require(candidate is not None and all(context[k]==candidate[k] for k in
            ('room','message_id','recipient','source_key','source_sha256','completion_id')),
            'Saved context is not the selected completed counterpart.')
        source=db.execute('SELECT substr(o.body,1,1048577),length(CAST(o.body AS BLOB)),o.source_sha '
            'FROM observations o WHERE o.message_id=? AND o.recipient=? AND o.source_key=?',
            (context['message_id'],context['recipient'],context['source_key'])).fetchone()
        v2.require(source is not None and source[1]<=v2.MAX_REPLY and
            v2.sha(source[0])==source[2]==context['source_sha256'], 'Saved context observation changed.')
        final=v2.final_text(json.loads(source[0]),context['recipient'])
        v2.require(isinstance(final,str) and v2.sha(final)==context['original_sha256'] and
            len(final.encode('utf-8'))==context['original_bytes'] and final.startswith(context['text']),
            'Saved context is not its original visible final prefix.')
        event=db.execute('SELECT e.message_id,e.recipient,e.state,c.conversation_id,m.recipients '
            'FROM events e JOIN messages m ON m.id=e.message_id JOIN message_conversations c ON c.message_id=m.id '
            'WHERE e.id=?',(context['completion_id'],)).fetchone()
        v2.require(event is not None and tuple(event)==(context['message_id'],context['recipient'],'REPLIED',
            owner['conversation_id'],v2.encoded(list(v2.SEATS))), 'Saved context completion changed.')
    return request


def schema_version(db, legacy_sha):
    """Accept only the exact legacy schema or its exact additive v2 objects."""
    rows=[list(r) for r in db.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name')]
    return schema_rows(rows, legacy_sha)


def schema_rows(rows, legacy_sha):
    """Shared pure check; callers may remove only their exact verified extension."""
    extra=[r for r in rows if r[2]=='message_requests_v2']
    base=[r for r in rows if r[2]!='message_requests_v2']
    v2.require(v2.sha(v2.encoded(base))==legacy_sha, 'The legacy schema changed or is incomplete.')
    if not extra:return 1
    expected=[['index','sqlite_autoindex_message_requests_v2_1','message_requests_v2',None],
              ['table','message_requests_v2','message_requests_v2',v2.DDL[0]]]
    for sql in v2.DDL[1:]:expected.append(['trigger',sql.split()[2],'message_requests_v2',sql])
    v2.require(extra==sorted(expected,key=lambda r:(r[0],r[1])), 'The additive request schema changed.')
    return 2
