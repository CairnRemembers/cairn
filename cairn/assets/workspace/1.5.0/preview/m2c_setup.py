"""Closed hybrid enrollment in the actual Everyday setup/grant boundary.

Enrollment permits candidate discovery, never native identity or helper
readiness. The per-slot native verifier must independently recheck both.
"""
from pathlib import Path
import copy
import platform_api as host

from m2c_admission import need, exact, identifier, encode, text
from workspace_policy import HYBRID_POLICY

SCHEMA='ade-everyday-setup/3'
QUESTION='ade-everyday-setup-question/3'
MODULES={'preview/'+name+'.py' for name in (
    'm2c_setup','m2c_admission','m2c_config_store','m2c_http','m2c_message_http',
    'm2c_runtime','m2c_managed','m2c_linked','m2c_context','m2d_images','m2d_setup','m2d_engines','message_request_v3',
    'message_store_v3','owner_capture_source','gemini_adapter','gemini_capture_receipt',
    'm2c_native_sources','m2c_catalog','m2c_bootstrap','m2c_adoption','m2c_claude_source','m2c_watch','m2c_gemini_source')}


def policy(legacy):
    return {**legacy,'text_only':False,'fifo':'one_unresolved_per_slot'}


def directory(value):
    exact(value,{'path','identity'})
    path=Path(value['path'])
    need(path.is_absolute() and '..' not in path.parts, 'Absolute enrollment directory required.')
    identity=value['identity']
    need(type(identity) is list and len(identity)==2 and all(type(n) is int and n>=0 for n in identity)
         and identity[1]>0, 'Enrollment directory identity required.')


def validate(value):
    import m2b_admission
    from gemini_capture_receipt import PINS
    need(encode(value['workspace_features'])==encode(HYBRID_POLICY), 'Unsupported slot workspace policy.')
    need(MODULES<=value['package'].keys(), 'Hybrid package inventory is incomplete.')
    # Retained legacy identities remain fully checked, never reinterpreted as
    # slot UUIDs. This projection does not change the actual setup/grant hash.
    legacy=copy.deepcopy(value);legacy['workspace_features']=m2b_admission.FEATURES
    m2b_admission.validate(legacy)
    enrollment=value['hybrid']
    need(set(enrollment) in ({'schema','workspaces','binaries','gemini','protected_ids'},
                            {'schema','workspaces','binaries','gemini','protected_ids','memory'}))
    need(enrollment['schema']=='ade-hybrid-enrollment/1')
    workspaces=enrollment['workspaces']
    need(type(workspaces) is dict and 1<=len(workspaces)<=32)
    seen=set()
    for key,entry in workspaces.items():
        identifier(key);directory(entry)
        canonical=host.normalize_path(Path(entry['path']))
        need(canonical not in seen, 'Duplicate enrolled workspace.');seen.add(canonical)
    if 'memory' in enrollment:
        memory=enrollment['memory'];exact(memory,{'path','sha256','bindings'})
        need(Path(memory['path'])==Path(value['data_root'])/'context-bindings.json',
             'Memory config must be the separately enrolled local input.')
        need(type(memory['sha256']) is str and len(memory['sha256'])==64
             and all(c in '0123456789abcdef' for c in memory['sha256']))
        need(type(memory['bindings']) is dict and memory['bindings']
             and set(memory['bindings'])<=set(workspaces)
             and all(b in ('codex','claude','specs') for b in memory['bindings'].values()))
    binaries=enrollment['binaries']
    need(type(binaries) is dict and set(binaries)<= {'claude','codex'})
    for provider,pin in binaries.items():
        exact(pin,{'path','sha256','version'});text(pin['version'],128,blank=False)
        need(Path(pin['path']).is_absolute() and '..' not in Path(pin['path']).parts)
        need(type(pin['sha256']) is str and len(pin['sha256'])==64 and all(c in '0123456789abcdef' for c in pin['sha256']))
        need(value['external'][provider+'_managed']=={k:pin[k] for k in ('path','sha256')},
             'Managed executable is outside the setup closure.')
    gemini=enrollment['gemini']
    need(type(gemini) is dict and set(gemini) in ({'brain','account'},
         {'brain','account','metadata','workspace_bindings'}))
    directory(gemini['brain'])
    need(gemini['account']=='Gemini', 'Unsupported Gemini account.')
    if 'metadata' in gemini:
        meta=gemini['metadata'];exact(meta,{'path','directory_identity'})
        path=Path(meta['path'])
        need(path.name=='conversation_summaries.db' and path.parent==Path(gemini['brain']['path']).parent,
             'Gemini metadata must be beside its enrolled brain directory.')
        directory({'path':str(path.parent),'identity':meta['directory_identity']})
        mapping=gemini['workspace_bindings']
        need(type(mapping) is dict and 0<len(mapping)<=128, 'Explicit Gemini workspace mapping required.')
        for native,key in mapping.items():
            identifier(native);identifier(key)
            need(key in workspaces, 'Gemini workspace is not enrolled.')
    root=Path(value['external']['writer']['path']).parent
    need(value['external']['gemini_hook']=={'path':str(root/'antigravity_hook.py'),'sha256':PINS['antigravity_hook.py']}
         and value['external']['writer']['sha256']==PINS['vault.py']
         and value['external']['redactor']['sha256']==PINS['redact.py'], 'Gemini capture closure changed.')
    protected=enrollment['protected_ids']
    need(type(protected) is list and len(protected)<=128 and protected==sorted(set(protected)))
    for native in protected:identifier(native)
    required={value['recipient']['native_id'],value['operator']['binding']['native_id'].removeprefix('local_'),
              value['operator']['binding']['transcript_session'],value['reviewer']['binding']['native_id'].removeprefix('local_'),
              value['reviewer']['binding']['transcript_session']}
    required.update(i.removeprefix('local_') for p in value['operator']['protected'].values() for i in p.values())
    need(required<=set(protected), 'Hybrid protected identity inventory is incomplete.')


def paths(value):
    h=value['hybrid']
    return [*(d['path'] for d in h['workspaces'].values()),h['gemini']['brain']['path'],
            *([h['gemini']['metadata']['path']] if 'metadata' in h['gemini'] else []),
            *(d['path'] for d in h['binaries'].values()),
            *([h['memory']['path']] if 'memory' in h else [])]


def recheck(value):
    from everyday_admission import plain
    h=value['hybrid']
    for entry in [*h['workspaces'].values(),h['gemini']['brain']]:
        path=plain(entry['path']);info=path.stat()
        need(path.is_dir() and [info.st_dev,info.st_ino]==entry['identity'], 'Enrolled directory changed.')
    if 'metadata' in h['gemini']:
        entry=h['gemini']['metadata'];path=plain(entry['path']);info=path.parent.stat()
        need(path.is_file() and [info.st_dev,info.st_ino]==entry['directory_identity'],
             'Enrolled Gemini metadata directory changed.')
    if 'memory' in h:
        from real_context import read_bounded, digest, MAX_CONFIG
        need(digest(read_bounded(h['memory']['path'],MAX_CONFIG))==h['memory']['sha256'],
             'Enrolled memory configuration changed.')
    # Binary contents are verified by Bindings' complete external inventory.
    # No launch, reader import from outside the sealed package, or credential read.


def question(plan):
    exact(plan['hybrid'],{'workspaces','managed_providers','linked_providers','enrollment_sha256'})
    h=plan['hybrid']
    need(h['linked_providers']==['claude','codex','gemini'] and type(h['workspaces']) is list)
    return ('Approve this Everyday ADE hybrid workspace setup?\n'
        'Allow owner-created room slots to start isolated native Claude/Codex chats using the pinned available CLIs, '
        'or link individually verified unarchived, unprotected native chats. Multiple slots may use the same provider. '
        'Gemini supports linked chats only; helper readiness and source-backed capture are independently required.\n'
        'Managed providers: '+', '.join(h['managed_providers'])+'.\n'
        'Approved project folders: '+', '.join(h['workspaces'])+'.\n'
        'Empty personality/instructions and Memory Off add no behavior or memory text. Explicit selections are frozen on save. '
        'Room sharing quotes only eligible earlier completed replies addressed to both slots in this room, as untrusted reference material.\n'
        'Allow the pinned picture policy: up to 4 PNG/JPEG/WebP files, 5 MiB each, 10 MiB per message and 100 MiB retained. '
        'Text and opened pictures go to the chosen model provider. Cairn captures text and metadata, never image bytes.\n'
        'Preserve old messages, native bindings and receipts. Add immutable slot records and the approved adoption chain. '
        'One unresolved delivery per slot; uncertainty never resends. No assistant-triggered sends.\n'
        'Effects require explicit Review Start and Start. Stop drains local work; no automatic restart. '
        'Changed setup requires fresh approval.\nExact enrollment SHA256 '+h['enrollment_sha256']+'.\n'
        'Exact setup SHA256 '+plan['setup_sha256']+'.\n'
        'This question expires at Unix time '+str(plan['expires_unix'])+'.\nApprove this setup?')
