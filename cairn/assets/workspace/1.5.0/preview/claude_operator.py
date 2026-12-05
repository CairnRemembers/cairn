"""Read-only fixed-operator identity proof, separate from numbered reviewers.

Evidence only: this module never creates/detaches a chat, grants a setup, arms a
watcher or delivers an envelope. Trusted Setup supplies the binding and roots.
"""
import platform_api as host
import hashlib
import json
import os
from pathlib import Path
import re

import claude_target62 as target
import native_snapshot
import claude_compaction
from everyday_consistency import safe_path

TITLE = 'II Cairn ADE — Claude Operator'
LABEL = 'Claude Operator'
KIND = 'claude_file_inbox'


def inspect(binding, records, *, vault, registry, projects, data_root,
            protected_ids, reader=native_snapshot.read_complete, checker=None):
    """Prove the pinned, unarchived, detached operator and its complete chain.

    protected_ids comes from trusted Setup/lifecycle inventory, never a browser
    request. Include both native and transcript IDs for reviewer/protected seats.
    The snapshot reader retains its existing size/row bounds.
    """
    checker=native_snapshot.recheck if checker is None else checker
    required={'kind','label','native_id','transcript_session','transcript',
              'app_profile','cwd','inbox','account','stable_id'}
    if not isinstance(binding,dict) or not required<=binding.keys() or any(
            not isinstance(binding[k],str) or not binding[k] for k in required):
        raise target.Held('operator_binding_incomplete')
    if (binding['kind']!=KIND or binding['label']!=LABEL
            or not target.NATIVE.fullmatch(binding['native_id'])
            or not re.fullmatch(target.UUID,binding['transcript_session'])
            or not target.PROFILE.fullmatch(binding['app_profile'])):
        raise target.Held('operator_binding_shape')
    if not isinstance(protected_ids,(list,tuple,set,frozenset)) or not protected_ids or any(
            not isinstance(i,str) or not re.fullmatch(target.UUID,i.removeprefix('local_')) for i in protected_ids):
        raise target.Held('operator_protected_inventory_required')
    protected={i.removeprefix('local_').casefold() for i in protected_ids}
    if {binding['native_id'].removeprefix('local_').casefold(),binding['transcript_session'].casefold()} & protected:
        raise target.Held('operator_is_protected_seat')
    _,profile,meta=target.one_record(binding['native_id'],records)
    if profile!=binding['app_profile'] or meta.get('cliSessionId')!=binding['transcript_session']:
        raise target.Held('operator_native_binding_changed')
    if meta.get('title')!=TITLE or meta.get('isArchived') is not False:
        raise target.Held('operator_title_or_archive_changed')
    # Observed Desktop metadata uses this explicit boolean after detach; an
    # absent parent field or guessed lineage is not evidence of detachment.
    if meta.get('lineageDetached') is not True:
        raise target.Held('operator_not_detached')
    if type(meta.get('completedTurns')) is not int or meta['completedTurns']<1:
        raise target.Held('operator_not_activated')
    if (not isinstance(meta.get('cwd'),str) or
            host.normalize_path(meta['cwd'])!=host.normalize_path(binding['cwd'])):
        raise target.Held('operator_cwd_changed')
    source=target._plain(binding['transcript'])
    projects=target._plain(projects).resolve()
    if source.name!=binding['transcript_session']+'.jsonl' or not source.resolve().is_relative_to(projects):
        raise target.Held('operator_transcript_path_changed')
    root=target._plain(data_root)
    inbox=safe_path(binding['inbox'],root,absent=True)
    if inbox!=root/'messaging-state'/'claude-inbox':
        raise target.Held('operator_inbox_changed')
    identity=target.account(profile,binding['transcript_session'],vault,registry)
    if (identity['account'].casefold()!=binding['account'].casefold()
            or identity['stable_id']!=binding['stable_id']):
        raise target.Held('operator_account_changed')
    snap=reader(str(source),str(projects))
    check=snap.cycle.check if hasattr(snap,'cycle') else lambda:None
    _,chain=claude_compaction.verified(snap.raw,binding['transcript_session'],binding['cwd'],check=check)
    # Re-read the owning record after the snapshot; do not mix two generations
    # of title/archive/detach/account identity into one apparently valid proof.
    _,after_profile,after=target.one_record(binding['native_id'],records)
    keys=('sessionId','cliSessionId','title','cwd','isArchived','lineageDetached')
    stable={k:meta.get(k) for k in keys}
    if after_profile!=profile or {k:after.get(k) for k in keys}!=stable:
        raise target.Held('operator_record_changed_while_reading')
    def final_record():
        _,p,m=target.one_record(binding['native_id'],records)
        if p!=profile or {k:m.get(k) for k in keys}!=stable:
            raise target.Held('operator_record_changed_while_reading')
        if target.account(profile,binding['transcript_session'],vault,registry)!=identity:
            raise target.Held('operator_account_changed')
    checker(snap)
    if checker is not native_snapshot.recheck:
        import live_prefix
        live_prefix.current().checks.append(final_record)
    return {**identity,**chain,'native_id':binding['native_id'],
            'transcript_session':binding['transcript_session'],'app_profile':profile,
            'title':TITLE,'label':LABEL,'detached':True,'archived':False,
            'transcript_sha256':snap.sha256,'transcript_bytes':len(snap.raw),
            'record_stable_sha256':hashlib.sha256(json.dumps(stable,sort_keys=True).encode()).hexdigest()}
