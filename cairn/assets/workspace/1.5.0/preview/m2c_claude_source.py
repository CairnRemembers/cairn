"""Read-only linked Desktop identity and exact native Bash/result association.

Only explicit detached metadata admits a chat. A copied frame, generic Bash
output, or task notification never establishes an owner delivery.
"""
import os
from pathlib import Path
import re

import claude_compaction
import claude_target62 as target
import native_snapshot
import platform_api as host
from m2c_admission import need, identifier, protected_title
from m2c_native_sources import rows
from claude_capture_receipt import _joined, iso

MAX_ENTRIES = 4096
MAX_RECORD_BYTES = 8 << 20


def records(roots):
    """Bound the aggregate inventory, including irrelevant directory entries."""
    found = []; count = 0
    def children(directory):
        nonlocal count
        with os.scandir(host.plain(Path(directory))) as items:
            for item in items:
                count += 1
                need(count <= MAX_ENTRIES, 'Claude inventory exceeds its bound.')
                yield host.plain(Path(item.path))
    for root in roots:
        for account in children(root):
            if not re.fullmatch(target.UUID, account.name) or not account.is_dir(): continue
            for profile in children(account):
                if not re.fullmatch(target.UUID, profile.name) or not profile.is_dir(): continue
                for path in children(profile):
                    if path.suffix == '.json' and target.NATIVE.fullmatch(path.stem):
                        found.append((path, account.name+'/'+profile.name, path.stem))
    need(sum(p.stat().st_size for p, _, _ in found) <= MAX_RECORD_BYTES,
         'Claude metadata exceeds its aggregate bound.')
    return found


def inspect(catalog, native, inventory):
    need(type(native) is str and target.NATIVE.fullmatch(native), 'Invalid Claude native identity.')
    path, profile, meta = target.one_record(native, inventory)
    cli = identifier(meta.get('cliSessionId'))
    need(meta.get('isArchived') is False and meta.get('lineageDetached') is True
         and type(meta.get('completedTurns')) is int and meta['completedTurns'] > 0,
         'Claude archive, detachment or activation is unproved.')
    title = meta.get('title')
    need(type(title) is str and 0 < len(title) <= 512 and title.strip() and not protected_title(title)
         and not {native.removeprefix('local_'), cli} & catalog.protected_ids,
         'Claude chat is protected or untitled.')
    wid, cwd = catalog._workspace_for(meta.get('cwd'))
    value = catalog.setup.value
    identity = target.account(profile, cli, value['vault']['path'], value['vault']['registry'])
    # Source resolution checks the locked enrolled account and every own row's
    # workspace; detached Desktop metadata additionally pins its native ID.
    binding, snap = catalog.sources.claude(cli, cwd)
    need(identity['account'] == binding['account'], 'Claude enrolled account differs.')
    claude_compaction.verified(snap.raw, cli, str(cwd))
    native_snapshot.recheck(snap)
    need(target.one_record(native, inventory) == (path, profile, meta), 'Claude metadata changed.')
    key = catalog.key('claude', native)
    return {**binding, **identity, 'kind':'claude_file_inbox', 'provider':'claude',
        'native_id':native, 'title':title, 'model':'', 'app_profile':profile,
        'cwd':str(cwd), 'workspace_id':wid, 'archived':False, 'protected':False,
        'top_level':True, 'identity_verified':True, 'status':'UNKNOWN',
        'binding_id':key, 'inbox':str(Path(value['data_root'])/'messaging-state'/'linked-inboxes'/key)}


def associated_final(raw, binding, mid, envelope, command):
    """Exact foreground Bash association. Unqualified background routes wait."""
    identifier(mid)
    proof, _ = claude_compaction.verified(raw, binding['transcript_session'], binding['cwd'])
    frame = 'ADE_MESSAGE id='+mid+'\n'+envelope+'\nEND_ADE_MESSAGE'
    calls = {}; consumed = None; final = None; seen = set(); steps = []
    for offset, obj, pin in rows(raw):
        if offset in proof: continue
        role = obj.get('type'); msg = obj.get('message', {})
        if role not in ('user','assistant') or obj.get('sessionId') != binding['transcript_session'] or obj.get('isSidechain'): continue
        key = identifier(obj.get('uuid'))
        need(key not in seen, 'Repeated native row.'); seen.add(key)
        need(msg.get('role') == role, 'Native role differs.')
        blocks = msg.get('content'); blocks = blocks if type(blocks) is list else []
        if role == 'assistant':
            for b in blocks:
                if type(b) is not dict or b.get('type') != 'tool_use': continue
                call = b.get('id'); args = b.get('input', {})
                need(type(call) is str and call and call not in calls and len(calls) < 256,
                     'Native tool identity is ambiguous.')
                match = (b.get('name') == 'Bash' and args.get('command') == command
                         and args.get('run_in_background',False) is False)
                calls[call] = (match, b.get('name'), args)
                if consumed is not None and final is None and not match:
                    from m2d_continuity import structured_steps, finished_steps
                    steps.extend(finished_steps(structured_steps({'content_block':b})))
            if consumed is not None and final is None and msg.get('stop_reason') == 'end_turn':
                need(not any(b.get('type') == 'tool_use' for b in blocks), 'Native final has pending tools.')
                text = _joined(blocks, hook=True)
                need(text.strip() and len(text.encode()) <= 32768 and type(msg.get('model')) is str
                     and msg['model'] not in ('','unknown'), 'Native final is unavailable.')
                final = {'key':key,'text':text,'row_sha256':pin,'steps':steps[-12:],
                    'source':{'uuid':key,'session':binding['transcript_session'],'text':text,
                              'model':msg['model'],'timestamp':iso(obj.get('timestamp'))}}
        else:
            import claude_adapter
            if final is None and claude_adapter._human_turn(obj):
                if consumed is not None: return None
                calls.clear()
            for b in blocks:
                if type(b) is not dict or b.get('type') != 'tool_result': continue
                call = calls.get(b.get('tool_use_id'))
                if call is None or not call[0] or b.get('is_error'): continue
                text = '\n'.join(claude_adapter._texts(b.get('content'))).replace('\r\n','\n')
                result=obj.get('toolUseResult',{})
                if (type(result) is not dict or result.get('interrupted')
                    or result.get('backgroundTaskId') or result.get('exitCode',0)!=0):continue
                if frame not in text: continue
                need(consumed is None and text.count('ADE_MESSAGE id=') == 1
                     and re.search(r'(?:\A|\n)'+re.escape(frame)+r'(?=\n|\Z)', text),
                     'Native helper frame is ambiguous.')
                consumed = key
    return final


def helper_invoked(raw, binding, command):
    """Current boot's exact foreground call is still the last native row."""
    claude_compaction.verified(raw,binding['transcript_session'],binding['cwd'])
    last=None
    for _,obj,_ in rows(raw):
        if (obj.get('type') not in ('user','assistant') or obj.get('sessionId')!=binding['transcript_session']
            or obj.get('isSidechain') or obj.get('message',{}).get('role')!=obj['type']):continue
        last=obj
    if last is None or last['type']!='assistant':return False
    blocks=last['message'].get('content',[])
    if type(blocks) is not list:return False
    calls=[b for b in blocks if type(b) is dict and b.get('type')=='tool_use']
    return (len(calls)==1 and calls[0].get('name')=='Bash'
            and calls[0].get('input',{}).get('command')==command
            and calls[0]['input'].get('run_in_background',False) is False)
