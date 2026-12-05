"""Offline N2 integration candidate; no CLI, routes, native sends or live wiring.

The caller must own the same process-wide outbox lock used by Messaging. boundary
is TRUSTED CODE (not request data): it re-proves current native/account/profile/
branch/executable identity and authenticates the exact owner answer against the
validated plan at commit. Until real adapters are integrated, this module is only
exercised with synthetic boundary functions. A returned evidence dict is audit
data, not a public credential. No model name or text claim grants authority.

SQLite is the commit point. Two seat rows, receipts and REBASELINED events commit
together. Existing deliveries/deferred arrivals are never rebound or resent.
The caller must keep dispatch held until recovery/export and fresh admission.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid

import rebaseline_plan as proposal
import seat_transfer

TERMINAL = ('COMMITTED', 'CANCELLED', 'REBASELINED')


class OutboxLease:
    """Same owner.lock byte as actual Messaging._initialize, held through export.

    This excludes another ADE process using this outbox, including one that has
    not opened its listener yet. It does not inspect/control unrelated servers.
    """
    def __init__(self, path): self.path = path; self.file = None
    def __enter__(self):
        f = self.path.open('a+b')
        try:
            f.seek(0, 2)
            if f.tell() == 0: f.write(b'0'); f.flush()
            f.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            f.close()
            raise ValueError('outbox_owned_by_running_ADE_or_other_writer') from None
        self.file = f
        return self
    def __exit__(self, *args): self.file.close(); self.file = None


def check_evidence(evidence, plan):
    """Defense-in-depth consistency checks; cannot authenticate arbitrary data.

    Only the trusted boundary may supply this contract. No HTTP/user-input path.
    The Codex proof shape is an integration contract, not an implemented adapter.
    """
    def require(ok, why):
        if not ok: raise ValueError('boundary_evidence_' + why)
    def digest(value):return isinstance(value,str) and re.fullmatch('[0-9a-f]{64}',value) is not None
    require(type(evidence) is dict, 'object_required')
    approval=evidence.get('approval',{});claude=evidence.get('claude_target',{});codex=evidence.get('codex_target',{})
    require(all(type(v) is dict for v in (approval,claude,codex)), 'proof_objects')
    require(approval.get('schema')=='ade-native-answer-match/1'
            and approval.get('state')=='MATCHED_NOT_AUTHENTICATED'
            and approval.get('intent_sha256')==plan['intent_sha256'], 'approval_intent')
    for k in ('snapshot_sha256','question_sha256','question_row_sha256','answer_row_sha256'):
        require(digest(approval.get(k)), k)
    for k in ('question_uuid','answer_uuid'):
        require(isinstance(approval.get(k),str) and re.fullmatch(proposal.UUID,approval[k]) is not None,k)
    require(approval['question_uuid']!=approval['answer_uuid'],'question_answer_distinct')
    require(approval.get('session_id')==plan['seats']['claude']['new']['transcript_session'],'asking_session')
    require(claude.get('status')=='CLAUDE_TARGET_EVIDENCE_NOT_AUTHORIZATION','claude_status')
    require(codex.get('status')=='CODEX_TARGET_EVIDENCE_NOT_AUTHORIZATION','codex_status')
    for name,proof in (('claude',claude),('codex',codex)):
        for side in ('old','new'):
            value=proof.get(side,{})
            require(type(value) is dict and value.get('native_id')==plan['seats'][name][side]['native_id'], name+'_'+side+'_identity')
            require(value.get('account')==plan['accounts'][name][side], name+'_'+side+'_account')
            if 'review' in plan:
                require(value.get('title') == plan['review']['titles'][name][side], 'review_seat_title')
    for side in ('old','new'):
        require(digest(claude[side].get('record_stable_sha256')), 'claude_record_hash')
    require(digest(claude['new'].get('series_inventory_sha256')), 'claude_inventory_hash')
    require(claude['new'].get('transcript_sha256')==approval['snapshot_sha256'], 'same_approval_snapshot')
    transition=plan['account_transitions'][0] if plan['account_transitions'] else None
    require(claude.get('account_transition')==transition, 'account_transition')
    target=plan['seats']['codex']['new']
    require(codex['new'].get('executable')==target['executable']
            and codex['new'].get('executable_sha256')==target['executable_sha256'], 'codex_executable')


def receipt_ids(plan):
    return {seat: str(uuid.uuid5(uuid.UUID(plan['proposal_id']), 'rebaseline:' + seat))
            for seat in proposal.MUTABLE}


def check_schema(c):
    required = {
        'seat_transfers': {'id','seat','created','old_sha','new_sha','old_config','new_config','identity'},
        'seat_transfer_events': {'seq','transfer_id','state','at','evidence'},
        'seat_transfer_receipts': {'transfer_id','body'},
        'seat_history': {'seat','native_id','binding','first_seen','source'},
        'messages': {'id'}, 'deferred_arrivals': {'message_id','recipient','transfer_id','envelope'},
        'deliveries': {'message_id','recipient','binding','state'},
    }
    for table, columns in required.items():
        actual = {r[1] for r in c.execute('PRAGMA table_info('+table+')')}
        if not columns <= actual:
            raise ValueError('rebaseline_schema_missing_or_incompatible: '+table)
    for table in ('seat_transfers','seat_transfer_events','seat_transfer_receipts','deferred_arrivals'):
        for action in ('UPDATE','DELETE'):
            row=c.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name=? AND tbl_name=?",
                          ('immutable_'+table+'_'+action,table)).fetchone()
            if row is None or 'RAISE(ABORT' not in row[0].upper().replace(' ',''):
                raise ValueError('rebaseline_append_only_guard_missing: '+table+'_'+action)


def _receipts(c, plan):
    rows = [c.execute('SELECT body FROM seat_transfer_receipts WHERE transfer_id=?', (tid,)).fetchone()
            for tid in receipt_ids(plan).values()]
    if not any(rows):
        return None
    if not all(rows):
        raise ValueError('incomplete_rebaseline_receipt_group')
    result = [json.loads(row[0]) for row in rows]
    if any(r.get('intent_sha256') != plan['intent_sha256'] or r.get('state') != 'REBASELINED'
           or r.get('revision') != plan['new_revision'] for r in result):
        raise ValueError('rebaseline_receipt_conflict')
    return result


def commit(config_path, old_raw, new_raw, plan, *, owner_lock, boundary,
           clock=time.time, fault=lambda point: None, after_export=None):
    """Commit exact validated candidate under lock + SQLite write transaction.

    boundary(plan) must raise on any absent/expired/revoked/mismatched approval,
    stale proof or unsupported adapter. The callback is mandatory and not exposed
    as a configurable network input. It returns nonempty JSON audit evidence.
    A repeated exact commit recovers the prior export; it never calls a sender.
    """
    plan = json.loads(proposal.encoded(plan))
    proposal.validate(old_raw, new_raw, plan)
    if not callable(boundary):
        raise ValueError('trusted_boundary_required')
    path = Path(config_path)
    db = path.parent / 'messaging-state' / 'messages.sqlite3'
    if not db.is_file():
        raise ValueError('existing_outbox_required')
    with owner_lock, OutboxLease(db.parent / 'owner.lock'):
        with closing(sqlite3.connect(db, timeout=3)) as c:
            c.execute('PRAGMA synchronous=FULL')
            c.execute('BEGIN IMMEDIATE')
            try:
                check_schema(c)
                prior = _receipts(c, plan)
                if 'review' in plan:
                    verify_review_state(c, plan, path)
                if prior is not None:
                    if 'review' in plan:
                        if path.read_bytes() not in (old_raw, new_raw):
                            raise ValueError('recovery_configuration_changed')
                        latest = c.execute("SELECT transfer_id FROM seat_transfer_events WHERE state IN ('COMMITTED','REBASELINED') ORDER BY seq DESC LIMIT 1").fetchone()
                        if latest is None or latest[0] not in receipt_ids(plan).values():
                            raise ValueError('rebaseline_superseded')
                        if not plan['issued_unix'] <= clock() < plan['expires_unix']:
                            raise ValueError('proposal_expired_on_recovery')
                        current = boundary(plan)
                        check_evidence(current, plan)
                        for receipt in prior:
                            for key in ('question_row_sha256', 'answer_row_sha256'):
                                if receipt['approval_evidence']['approval'][key] != current['approval'][key]:
                                    raise ValueError('recovery_native_approval_changed')
                    c.rollback()
                    seat_transfer.recover(path)
                    if path.read_bytes() != new_raw:
                        raise ValueError('rebaseline_superseded_or_export_mismatch')
                    if after_export:
                        after_export()
                    return prior
                if path.read_bytes() != old_raw:
                    raise ValueError('configuration_revision_changed')
                if c.execute("SELECT 1 FROM seat_transfers t WHERE NOT EXISTS(SELECT 1 FROM seat_transfer_events e WHERE e.transfer_id=t.id AND e.state IN ('COMMITTED','CANCELLED','REBASELINED'))").fetchone():
                    raise ValueError('active_transfer_blocks_rebaseline')
                if not plan['issued_unix'] <= clock() < plan['expires_unix']:
                    raise ValueError('proposal_expired_or_future')
                fault('before_boundary')
                evidence = boundary(json.loads(proposal.encoded(plan)))
                if type(evidence) is not dict or not evidence:
                    raise ValueError('boundary_evidence_required')
                check_evidence(evidence, plan)
                # Strict serialization avoids a deferred error after partial inserts.
                evidence_raw = proposal.encoded(evidence).decode('utf-8')
                stamp = seat_transfer.now()
                position = c.execute('SELECT COALESCE(MAX(rowid),0) FROM messages').fetchone()[0]
                receipts = []
                for seat, tid in receipt_ids(plan).items():
                    pair = plan['seats'][seat]
                    receipt = dict(transfer_id=tid, group_id=plan['proposal_id'],
                        intent_sha256=plan['intent_sha256'], seat=seat, state='REBASELINED',
                        mode='rebaseline', at=stamp, old_native_id=pair['old']['native_id'],
                        new_native_id=pair['new']['native_id'], old_label=pair['old']['label'],
                        new_label=pair['new']['label'], after_position=position,
                        old_revision=plan['old_revision'], revision=plan['new_revision'],
                        accounts=plan['accounts'][seat], account_transitions=plan['account_transitions'],
                        old_deliveries=plan['old_deliveries'], automatic_following=False,
                        dispatch=False, approval_evidence=evidence)
                    c.execute('INSERT INTO seat_transfers VALUES(?,?,?,?,?,?,?,?)',
                              (tid, seat, stamp, plan['old_revision'], plan['new_revision'],
                               old_raw.decode('utf-8'), new_raw.decode('utf-8'), evidence_raw))
                    c.execute('INSERT INTO seat_history(seat,native_id,binding,first_seen,source) VALUES(?,?,?,?,?)',
                              (seat, pair['new']['native_id'], proposal.encoded(pair['new']).decode(),
                               stamp, 'explicit one-time rebaseline; no succession lineage inferred'))
                    c.execute('INSERT INTO seat_transfer_receipts VALUES(?,?)',
                              (tid, proposal.encoded(receipt).decode()))
                    c.execute('INSERT INTO seat_transfer_events(transfer_id,state,at,evidence) VALUES(?,?,?,?)',
                              (tid, 'REBASELINED', stamp, proposal.encoded({'group_id':plan['proposal_id'],
                               'intent_sha256':plan['intent_sha256'],'revision':plan['new_revision']}).decode()))
                    receipts.append(receipt)
                    fault('after_seat_' + seat)
                fault('before_commit')
                if path.read_bytes() != old_raw:
                    raise ValueError('configuration_changed_at_commit')
                if not plan['issued_unix'] <= clock() < plan['expires_unix']:
                    raise ValueError('proposal_expired_at_commit')
                c.commit()
            except BaseException:
                c.rollback()
                raise
        # Any error from here leaves a durable intent; caller must hold dispatch.
        fault('after_commit')
        seat_transfer.recover(path)
        fault('after_export')
        if path.read_bytes() != new_raw:
            raise ValueError('rebaseline_export_mismatch')
        if after_export:
            after_export()
        return receipts


def verify_review_state(db, plan, path):
    from review_bundle import verify
    verify(plan, path)
    counts = dict(db.execute("SELECT state,count(*) FROM deliveries WHERE state!='REPLIED' GROUP BY state"))
    if counts != plan['review']['nonfinal']:
        raise ValueError('review_queue_changed')
