"""Offline candidate: Claude current-target native/account proof for the
one-time N2 ADE rebaseline.

Read-only. Returns evidence DATA only; it is not owner approval, not a credential,
and not commit authority. Any doubt raises Held. Callers (trusted integration)
choose the roots, projects folder, vault and registry paths; never a peer note,
HTTP field or owner answer.

What it proves at call time, for BOTH the old bound Claude seat and the target:
  * exactly one Desktop app record for the native id across ALL roots and ALL
    account/profile folders, and it sits under the binding's exact app_profile;
  * record sessionId / cliSessionId / title / label agree with the binding;
  * canonical vault sessions row is account-locked, and its account maps to
    exactly one registry entry (case-insensitive, collision-free; the vault
    stores Title-case while the
    registry keys are lowercase) whose stable_id is the profile's account UUID.
For the TARGET only:
  * CURRENT: it is the only unarchived record in its chat series and has the
    strictly highest number in that series (archived or not);
  * its complete transcript (via the native_snapshot primitive) starts in the
    record's cwd and its own main chain is ONE logical chain: compaction is
    followed through logicalParentUuid, assistant rows sharing one message.id
    are one node, tool_result rows pair with their tool_use. Any other fork
    (edit / rewind / foreign parent) holds; no branch semantics are invented.
Rebaseline differences from seat_transfer_proof.identity(), all disclosed in the
returned evidence: no same-series and no consecutive-number requirement (the old
seat is 'Cairn - Continuity - Claude 16'); the account move is explicit, never a
relabel. Codex-side proof is out of scope here.
"""
import hashlib
import json
import os
import platform_api as host
from pathlib import Path
import re
import sqlite3
import stat

UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
NATIVE = re.compile('local_' + UUID)
PROFILE = re.compile(UUID + '/' + UUID)
RECORD_MAX = 4 * 1024 * 1024
REGISTRY_MAX = 1024 * 1024
# Copied verbatim from seat_transfer_proof.py (8e88a102...) so the series rules
# stay identical; the candidate does not import the preview package.
SERIES = ('Cairn - Continuity', 'II Cairn Bug Repair')
_SEP = r'\s*[-–—·]\s*'


class Held(ValueError):
    pass


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _prefix_pattern(prefix):
    parts = re.split(r'(\s*[-–—·]\s*|\s+)', prefix)
    return ''.join(re.escape(p) if i % 2 == 0 else (_SEP if p.strip() else r'\s+') for i, p in enumerate(parts))


def series_number(title, seat_word):
    if not isinstance(title, str):
        return None
    hits = []
    for prefix in SERIES:
        m = re.fullmatch(_prefix_pattern(prefix) + _SEP + re.escape(seat_word) + r'\s+([0-9]{1,6})', title)
        if m:
            hits.append((prefix, int(m[1])))
    return hits[0] if len(hits) == 1 else None


def _pairs(items):
    out = {}
    for k, v in items:
        if k in out:
            raise Held('duplicate_json_key')
        out[k] = v
    return out


def _const(_):
    raise Held('nonfinite_json')


def _strict(raw):
    try:
        return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_pairs, parse_constant=_const)
    except Held:
        raise
    except (UnicodeDecodeError, ValueError) as exc:
        raise Held('malformed_json: ' + type(exc).__name__) from None


def _plain(path):
    """Absolute, no '..', no symlink/junction/reparse on the path or its parents."""
    p = Path(path)
    if not p.is_absolute() or '..' in p.parts:
        raise Held('absolute_path_required')
    try:
        for q in (p, *p.parents):
            s = q.lstat()
            if host.is_link(s):
                raise Held('reparse_or_link_path')
    except OSError as exc:
        raise Held('path_unreadable: ' + type(exc).__name__) from None
    return p


def _small(path, cap):
    p = _plain(path)
    try:
        with p.open('rb') as f:
            raw = f.read(cap + 1)
    except OSError as exc:
        raise Held('file_unreadable: ' + type(exc).__name__) from None
    if len(raw) > cap:
        raise Held('file_over_bound')
    return raw


def _listdir(p):
    """Names in a folder the caller selected or already saw listed. A folder that
    disappears after being seen is a raced inventory: hold, never skip (r2)."""
    try:
        return sorted(os.listdir(p))
    except FileNotFoundError:
        raise Held('discovery_raced_or_missing: ' + str(p)) from None
    except OSError as exc:
        raise Held('discovery_incomplete: ' + type(exc).__name__) from None


def _subdir(p):
    """True for a plain listed folder, False for a stray non-folder entry; a listed
    entry that vanished, or a link/junction, holds (r2)."""
    try:
        s = os.lstat(p)
    except FileNotFoundError:
        raise Held('discovery_raced: ' + str(p)) from None
    except OSError as exc:
        raise Held('discovery_incomplete: ' + type(exc).__name__) from None
    if host.is_link(s):
        raise Held('reparse_or_link_path')
    return stat.S_ISDIR(s.st_mode)


def all_records(roots):
    """[(path, profile, native_id)] for every app record under every root/profile.
    One scan is a point-in-time inventory, not an atomic one: prove() must be re-run
    at commit and recheck() compares the series inventory. Unreadable or vanished
    folders hold; nothing is skipped silently."""
    if not roots:
        raise Held('no_app_roots')
    out = []
    for root in roots:
        root = _plain(root)
        for acct in _listdir(root):
            if not re.fullmatch(UUID, acct) or not _subdir(root / acct):
                continue
            for prof in _listdir(root / acct):
                if not re.fullmatch(UUID, prof) or not _subdir(root / acct / prof):
                    continue
                for name in _listdir(root / acct / prof):
                    if name.endswith('.json') and NATIVE.fullmatch(name[:-5]):
                        out.append((root / acct / prof / name, acct + '/' + prof, name[:-5]))
    return out


def record(path):
    meta = _strict(_small(path, RECORD_MAX))
    if not isinstance(meta, dict):
        raise Held('record_not_object')
    return meta


def one_record(native_id, records):
    found = [(p, prof) for p, prof, nid in records if nid == native_id]
    if len(found) != 1:
        raise Held('app_record_missing_or_ambiguous: %d' % len(found))
    path, prof = found[0]
    meta = record(path)
    if meta.get('sessionId') != native_id:
        raise Held('record_session_mismatch')
    return path, prof, meta


def current_in_series(native_id, series, records):
    """Target is the ONLY unarchived seat of its series and strictly the highest number."""
    target_no, others = None, []
    for path, _, nid in records:
        meta = record(path)
        found = series_number(meta.get('title'), 'Claude')
        if not found or found[0] != series:
            continue
        if nid == native_id:
            target_no = found[1]
            if meta.get('isArchived') is not False:
                raise Held('target_archived_or_unknown')
        else:
            others.append((found[1], meta.get('isArchived'), nid))
    if target_no is None:
        raise Held('target_not_in_series')
    live = [o for o in others if o[1] is not True]
    if live:
        raise Held('another_live_seat_in_series: ' + ','.join(sorted(o[2] for o in live)))
    if any(n >= target_no for n, _, _ in others):
        raise Held('newer_or_equal_seat_number_exists')
    # r2: the series inventory is evidence; recheck() at commit must see the same one.
    inventory = sorted([[nid, n, a] for n, a, nid in others] + [[native_id, target_no, False]])
    return target_no, sha(json.dumps(inventory, separators=(',', ':')).encode())


def account(profile, cli_session, vault, registry):
    """Locked canonical account -> exactly one registry entry -> profile account UUID."""
    db = _plain(vault)
    try:
        c = sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=3)
        try:
            c.execute('PRAGMA query_only=ON')
            row = c.execute('SELECT account, account_locked FROM sessions WHERE id=?', (cli_session,)).fetchone()
        finally:
            c.close()
    except sqlite3.Error as exc:
        raise Held('vault_unreadable: ' + type(exc).__name__) from None
    if not row or not isinstance(row[0], str) or not row[0].strip() or row[1] != 1:
        raise Held('canonical_account_not_locked')
    label = row[0]
    reg = _strict(_small(registry, REGISTRY_MAX))
    if not isinstance(reg, dict):
        raise Held('registry_not_object')
    folded = {}
    for key in reg:
        folded.setdefault(key.casefold(), []).append(key)
    if any(len(v) > 1 for v in folded.values()):
        raise Held('registry_case_collision')
    keys = folded.get(label.casefold(), [])
    if len(keys) != 1 or not isinstance(reg[keys[0]], dict):
        raise Held('registry_entry_missing')
    stable = reg[keys[0]].get('stable_id')
    want = profile.split('/')[0]
    if stable != want:
        raise Held('registry_stable_id_mismatch')
    same = [k for k, v in reg.items() if isinstance(v, dict) and v.get('stable_id') == want]
    if same != keys:
        raise Held('registry_stable_id_not_unique')
    return {'account': label, 'registry_key': keys[0], 'stable_id': stable}


def _content(r):
    m = r.get('message') if isinstance(r.get('message'), dict) else {}
    return m, m.get('content')


def _tool_uses(r):
    """tool_use ids issued in THIS assistant row."""
    _, c = _content(r)
    if r.get('type') != 'assistant' or not isinstance(c, list):
        return []
    return [b.get('id') for b in c if isinstance(b, dict) and b.get('type') == 'tool_use']


def _tool_results(r):
    """tool_use_ids answered if r is a pure tool_result user row, else None."""
    _, c = _content(r)
    if r.get('type') == 'user' and isinstance(c, list) and c and all(
            isinstance(b, dict) and b.get('type') == 'tool_result' for b in c):
        return [b.get('tool_use_id') for b in c]
    return None


DEAD_ATTACH = frozenset(('hook_success', 'hook_additional_context', 'hook_cancelled', 'hook_non_blocking_error'))


def _inert(r):
    """May sit on a dead side chain: a pure tool_result row, or a hook-output
    attachment from DEAD_ATTACH. Never a human row, assistant row or other type."""
    if _tool_results(r) is not None:
        return True
    a = r.get('attachment') if isinstance(r.get('attachment'), dict) else {}
    return r.get('type') == 'attachment' and a.get('type') in DEAD_ATTACH


def one_chain(raw, cli_session, cwd, *, check=lambda:None):
    """Own main-chain rows form ONE connected, acyclic logical chain. Rules, each measured on real transcripts first:
    exactly one root (parentUuid AND logicalParentUuid both null); every other row's
    parent (parentUuid, else logicalParentUuid for compaction) is an own row; every
    row is reachable from the root; every tool_result row answers only tool_use ids
    issued by its DIRECT parent assistant row, each id answered once; the only fork
    allowed is a parallel tool call: an assistant parent whose children are its
    paired tool_result row(s) plus at most one assistant row with the SAME message.id.
    Anything else holds."""
    rows = []
    for line in raw.split(b'\n')[:-1]:
        check()
        r = _strict(line)
        if isinstance(r, dict) and r.get('sessionId') == cli_session and r.get('isSidechain') is not True \
                and isinstance(r.get('uuid'), str):
            rows.append(r)
    if not rows:
        raise Held('no_own_rows')
    first_cwd = next((r['cwd'] for r in rows if isinstance(r.get('cwd'), str)), None)
    if first_cwd is None or host.normalize_path(first_cwd) != host.normalize_path(str(cwd)):
        raise Held('transcript_cwd_mismatch')
    by = {}
    for r in rows:
        check()
        if r['uuid'] in by:
            raise Held('duplicate_row_uuid')
        by[r['uuid']] = r
    kids, roots = {}, []
    for r in rows:
        check()
        p, lp = r.get('parentUuid'), r.get('logicalParentUuid')
        if p is None and lp is None:
            roots.append(r['uuid'])
            continue
        parent = p if p is not None else lp
        if not isinstance(parent, str) or parent not in by:
            raise Held('unknown_parent at ' + r['uuid'])
        kids.setdefault(parent, []).append(r['uuid'])
    if len(roots) != 1:
        raise Held('branch_roots_%d' % len(roots))
    seen, stack, order = {roots[0]}, [roots[0]], [roots[0]]
    while stack:
        check()
        for k in kids.get(stack.pop(), []):
            check()
            if k in seen:
                raise Held('cycle_at ' + k)
            seen.add(k)
            stack.append(k)
            order.append(k)
    if len(seen) != len(rows):
        raise Held('detached_or_cyclic_rows_%d' % (len(rows) - len(seen)))
    answered = set()
    for r in rows:
        check()
        ids = _tool_results(r)
        if ids is None:
            continue
        parent = by.get(r.get('parentUuid'))
        issued = set(_tool_uses(parent)) if parent is not None else set()
        for i in ids:
            check()
            if not isinstance(i, str) or not i or i not in issued:
                raise Held('tool_result_unpaired at ' + r['uuid'])
            if i in answered:
                raise Held('tool_result_duplicate at ' + r['uuid'])
            answered.add(i)
    # every row has AT MOST ONE live child. A child is
    # dead only if it starts a linear, leaf-terminated side chain made solely of
    # pure tool_result rows and allowlisted non-human hook-output attachments
    # (DEAD_ATTACH). Measured on 8 real transcripts: benign side branches are exactly
    # those; abandoned branches (api_error retries, interrupted replies) contain
    # assistant/user rows and hold. A queued_command (human) is never dead.
    # r3b: a parallel tool call is ONE logical step. Group = every assistant row of one
    # message.id plus their paired tool_result rows (pairing proved above). The group
    # must be entered once, and the rule below applies to the GROUP, not to each row:
    # real native shape (Claude62, 23:18:10Z) continues from the FIRST result while
    # the second call's result dead-ends, so a per-row rule wrongly holds.
    # Hook-output attachments (DEAD_ATTACH) hanging off a group member join that
    # group: measured, the app parents the next parallel tool_use of the same message
    # onto the PostToolUse hook rows that follow a tool_result.
    parent_of = {k: u for u, ks in kids.items() for k in ks}
    grp = {}
    for u in order:
        check()
        r = by[u]
        m, _ = _content(r)
        p = parent_of.get(u)
        if r.get('type') == 'assistant' and isinstance(m.get('id'), str) and m['id']:
            grp[u] = 'A:' + m['id']
        elif _tool_results(r) is not None and p is not None:
            grp[u] = grp[p]
        elif p is not None and grp[p].startswith('A:') and _inert(r):
            grp[u] = grp[p]
        else:
            grp[u] = 'U:' + u
    entries = {}
    for u in order:
        check()
        p = parent_of.get(u)
        if p is None or grp[p] != grp[u]:
            entries[grp[u]] = entries.get(grp[u], 0) + 1
    if any(n != 1 for n in entries.values()):
        raise Held('logical_group_entered_twice')
    dead = {}
    for u in reversed(order):
        check()
        ks = kids.get(u, [])
        dead[u] = _inert(by[u]) and len(ks) <= 1 and all(dead[k] for k in ks)
    exits = {}
    for u in order:
        check()
        for k in kids.get(u, []):
            check()
            if grp[k] != grp[u]:
                exits.setdefault(grp[u], []).append(k)
    for g, ks in exits.items():
        check()
        if sum(1 for k in ks if not dead[k]) > 1:
            raise Held('branch_fork_unproven at ' + g)
    forks = sum(1 for u in order if len(kids.get(u, [])) > 1)
    return {'own_rows': len(rows), 'benign_forks': forks}


def seat(binding, records, *, vault, registry, projects=None, reader=None, series=None):
    """Evidence for one Claude binding. series=None: old/bound seat (may be archived).
    series='<name>': target, must be current in that series with a single chain."""
    for k in ('native_id', 'label', 'transcript', 'transcript_session', 'app_profile'):
        if not isinstance(binding.get(k), str) or not binding[k]:
            raise Held('binding_field_missing: ' + k)
    if not NATIVE.fullmatch(binding['native_id']) or not PROFILE.fullmatch(binding['app_profile']):
        raise Held('binding_shape')
    path, prof, meta = one_record(binding['native_id'], records)
    if prof != binding['app_profile']:
        raise Held('profile_mismatch')
    if meta.get('cliSessionId') != binding['transcript_session']:
        raise Held('transcript_session_mismatch')
    found = series_number(meta.get('title'), 'Claude')
    if not found or not re.fullmatch(r'Claude 0*' + str(found[1]), binding['label']):
        raise Held('title_label_mismatch')
    t = _plain(binding['transcript'])
    if t.name != meta['cliSessionId'] + '.jsonl':
        raise Held('transcript_name_mismatch')
    ev = {'native_id': binding['native_id'], 'app_profile': prof, 'title': meta['title'],
          'series': found[0], 'number': found[1], 'transcript_session': meta['cliSessionId'],
          'record_stable_sha256': sha(json.dumps({k: meta.get(k) for k in ('sessionId', 'cliSessionId', 'title', 'cwd')},
                                                  sort_keys=True).encode()),
          'archived': meta.get('isArchived')}
    ev.update(account(prof, meta['cliSessionId'], vault, registry))
    if series is None:
        if not t.is_file():
            raise Held('old_transcript_missing')
        return ev
    if found[0] != series:
        raise Held('target_series_mismatch')
    if type(meta.get('completedTurns')) is not int or meta['completedTurns'] < 1:
        raise Held('target_has_no_completed_turn')
    _, ev['series_inventory_sha256'] = current_in_series(binding['native_id'], series, records)
    if projects is None or reader is None:
        raise Held('target_needs_projects_and_reader')
    proj = _plain(projects).resolve()
    if not t.resolve().is_relative_to(proj):
        raise Held('transcript_outside_projects')
    snap = reader(str(t), str(proj))
    ev['transcript_sha256'] = snap.sha256
    ev.update(one_chain(snap.raw, meta['cliSessionId'], meta.get('cwd')))
    return ev


def prove(old, new, *, roots, vault, registry, projects, reader, series='II Cairn Bug Repair'):
    """Old bound seat + current target -> disclosure for rebaseline_plan.build and the
    exact transition identity() expects. Evidence only; re-run at gate AND commit."""
    records = all_records(roots)
    o = seat(old, records, vault=vault, registry=registry)
    n = seat(new, records, vault=vault, registry=registry, projects=projects, reader=reader, series=series)
    transition = None
    if o['account'] != n['account']:
        transition = {'seat': 'claude', 'old_native_id': o['native_id'], 'new_native_id': n['native_id'],
                      'old_account': o['account'], 'new_account': n['account']}
    return {'status': 'CLAUDE_TARGET_EVIDENCE_NOT_AUTHORIZATION', 'old': o, 'new': n,
            'accounts_pair': {'old': o['account'], 'new': n['account']},
            'account_transition': transition,
            'disclosure': {'series_change': [o['series'], n['series']] if o['series'] != n['series'] else None,
                           'number_gap': [o['number'], n['number']],
                           'lineage_requirement': 'not_applied_rebaseline'}}


# Fields that must be identical between the gate-time and commit-time proofs. The
# transcript hash, row counts and fork counts may grow (append-only chat); the chain
# rules are re-checked on the new bytes instead.
STABLE = ('native_id', 'app_profile', 'title', 'series', 'number', 'transcript_session',
          'record_stable_sha256', 'archived', 'account', 'registry_key', 'stable_id')


def recheck(gate_evidence, old, new, **kw):
    """r2: re-run prove() at commit and require the same seats, accounts, transition
    and target-series inventory as at gate time. A new seat in the series, an archive
    flip, an account or registry change, or a vanished folder holds. Point-in-time
    again; the integration must still commit immediately after this returns."""
    now = prove(old, new, **kw)
    for side in ('old', 'new'):
        for k in STABLE:
            if gate_evidence[side].get(k) != now[side].get(k):
                raise Held('changed_since_gate: %s.%s' % (side, k))
    if gate_evidence['new'].get('series_inventory_sha256') != now['new'].get('series_inventory_sha256'):
        raise Held('changed_since_gate: series_inventory')
    for k in ('accounts_pair', 'account_transition', 'disclosure'):
        if gate_evidence[k] != now[k]:
            raise Held('changed_since_gate: ' + k)
    return now
