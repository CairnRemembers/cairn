"""Read-only capture health for doctor and MCP session orientation."""
import json
import math
import os
from pathlib import Path
import re
import stat
import time

# Startup diagnostics: a startup refusal leaves this record under the run root so the owner sees WHY.
STARTUP_FAULT = 'startup-fault.json'
# fullmatch only: re's `$` also matches before a trailing newline.
_CODE = re.compile(r'[A-Za-z0-9_]{1,64}')
_HEX64 = re.compile(r'[0-9a-f]{64}')
_FAULT_KEYS = frozenset({'schema_version', 'event', 'state', 'severity', 'alarm_required', 'phase', 'reason',
                         'manifest_sha256', 'updated_at', 'pid'})


def pid_alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x100000, False, pid)
        if not handle:
            return False if ctypes.get_last_error() == 87 else None
        try:
            result = kernel.WaitForSingleObject(handle, 0)
            return True if result == 258 else (False if result == 0 else None)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return None


def read_json(path):
    with path.open('rb') as stream:
        data = stream.read(16 * 1024 * 1024 + 1)
    if len(data) > 16 * 1024 * 1024:
        raise ValueError('oversized health')
    return json.loads(data)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


_CARRY_SEMANTICS = 'historical_unrevalidated_not_current_counts'


def _carried_view(carried, clock, run_id=None):
    """health.carried_observation = an EARLIER run's unresolved HELD/PENDING
    observation carried across a clean rollover. Diagnostic history only: never current counts, never write authority,
    never added to held/pending. Read leniently: a malformed note is reported as unreadable, it does not hide the status."""
    try:
        if type(carried) is not dict or carried.get('schema_version') != 1 or carried.get('semantics') != _CARRY_SEMANTICS:
            raise ValueError
        coverage = carried.get('coverage')
        samples = carried.get('named_hold_samples', [])
        truncated = carried.get('samples_truncated', False)
        if coverage not in ('HELD', 'PENDING') or type(samples) is not list or len(samples) > 16 \
                or type(truncated) is not bool or any(type(s) is not dict for s in samples):
            raise ValueError
        reason = next((s.get('reason') for s in samples if isinstance(s.get('reason'), str)), None)
        view = dict(coverage=coverage, named=len(samples), truncated=truncated,
                    reason=reason if reason is not None and _CODE.fullmatch(reason) else None)
        as_of = carried.get('last_observed_at', carried.get('as_of'))
        if _finite(as_of):
            view['age_seconds'] = max(0, round(clock - as_of))
        # review208r9b F4b: the worker keeps carried_observation after EVERY non-COMPLETE pass, incl. ones that began in this
        # run (observed_run_id == health.run_id): those names are already in this run's own counts, so nothing extra is shown.
        origin, latest = carried.get('observed_run_id'), carried.get('last_observed_run_id')
        if isinstance(run_id, str) and run_id and isinstance(origin, str) and isinstance(latest, str):
            if origin == run_id:
                view['origin'] = 'current_run'
            elif latest == run_id:
                view['origin'] = 'earlier_run_rechecked'   # a fresh pass ran here; old names are history, not revalidated
            else:
                view['origin'] = 'earlier_run'             # no pass in this run yet
        else:
            view['origin'] = 'unknown'
        return view
    except (ValueError, AttributeError, TypeError):
        return dict(unreadable=True)


def startup_fault(root):
    """The launcher's startup-refusal record, or None if absent. Raises ValueError if present but malformed."""
    path = root / STARTUP_FAULT
    if not path.exists():
        return None
    fault = read_json(path)
    ok = (type(fault) is dict and set(fault) == _FAULT_KEYS
          and fault['schema_version'] == 1 and type(fault['schema_version']) is int
          and fault.get('event') == 'CAIRN_CAPTURE_FAULT' and fault.get('state') == 'FAULT'
          and fault.get('severity') == 'CRITICAL' and fault.get('alarm_required') is True
          and fault.get('phase') == 'startup_admission'
          and isinstance(fault.get('reason'), str) and _CODE.fullmatch(fault['reason'])
          and (fault.get('manifest_sha256') is None
               or (isinstance(fault.get('manifest_sha256'), str) and _HEX64.fullmatch(fault['manifest_sha256'])))
          and _finite(fault.get('updated_at'))
          and type(fault.get('pid')) is int and fault['pid'] > 0)
    if not ok:
        raise ValueError('malformed startup fault')
    return fault


_GIB = 1024 ** 3
# Provisional policy (storage plan r2 A4), not a guarantee: free space is a sample, never a write promise.
VAULT_WARN_BYTES = 10 * _GIB
VAULT_CRITICAL_BYTES = 2 * _GIB
_DISK_STATES = frozenset({'OK', 'WARNING', 'HELD'})
_DISK_ROLES = frozenset({'target', 'receipts', 'temp'})  # 'temp' = SQLite/OS temp volume


def _disk_view(pressure):
    """Validate the worker's optional disk_pressure sample. Absent -> None.
    Present but malformed -> ValueError (the whole view degrades to UNVERIFIED, like any other malformed health)."""
    if pressure is None:
        return None
    if type(pressure) is not dict or pressure.get('state') not in _DISK_STATES:
        raise ValueError('health_disk_invalid')
    samples = pressure.get('samples')
    if type(samples) is not list or any(
            type(s) is not dict or s.get('role') not in _DISK_ROLES
            or type(s.get('free_bytes')) is not int or s['free_bytes'] < 0 for s in samples):
        raise ValueError('health_disk_invalid')
    reason = pressure.get('reason')
    if reason is not None and not (isinstance(reason, str) and _CODE.fullmatch(reason)):
        raise ValueError('health_disk_invalid')
    view = dict(state=pressure['state'])
    if reason:
        view['reason'] = reason
    if samples:
        low = min(samples, key=lambda s: s['free_bytes'])
        view.update(role=low['role'], free_gib=round(low['free_bytes'] / _GIB, 1))
    elif pressure.get('unknown_role') in _DISK_ROLES:
        view['role'] = pressure['unknown_role']
    return view


def vault_disk(home, usage=None):
    """Free space on the vault's drive, for the owner's LOW DISK warning (storage plan S1). None if unknown."""
    import shutil
    usage = shutil.disk_usage if usage is None else usage
    try:
        free = usage(Path(home) / '.cairn').free
    except (OSError, ValueError):
        return None
    if type(free) is not int or free < 0:
        return None
    level = 'CRITICAL' if free < VAULT_CRITICAL_BYTES else ('WARNING' if free < VAULT_WARN_BYTES else 'OK')
    return dict(level=level, free_gib=round(free / _GIB, 1))


class _Uncontained(Exception):
    """run_dir outside/equal to run_root, or a non-finite updated_at: a bare UNVERIFIED (unchanged since before V1)."""


def _health_view(root, now, max_age, pid_probe, snap=None):
    """Read current.json and health.json ONCE and render every status field from that single read. Containment is checked BEFORE any read under run_dir. Raises _Uncontained for an
    outside/equal run_dir or a non-finite updated_at; raises on any other malformation.
    Returns (updated_at, fields, eligible); eligible = this view may supersede a startup fault."""
    probed = {}  # C49 STATUS49: the one pid probe result of this read, reused by restart_view
    current = read_json(root / 'current.json')
    directory = Path(current['run_dir']).resolve()
    if not directory.is_relative_to(root) or directory == root:
        raise _Uncontained('run_dir_outside_run_root')
    health = read_json(directory / 'health.json')
    updated = health['updated_at']
    if type(updated) not in (int, float) or not math.isfinite(updated):
        raise _Uncontained('health_updated_at_invalid')
    clock = time.time() if now is None else now
    age = clock - updated
    # Resident worker: heartbeat_at = liveness (advances on idle ticks); last_pass_at = last verified
    # pass; updated_at does not advance on idle. Both optional: absent = the legacy single-clock view, byte-identical output.
    beat, passed = health.get('heartbeat_at'), health.get('last_pass_at')
    if any(v is not None and not _finite(v) for v in (beat, passed)):
        raise ValueError('health_resident_time_invalid')
    live_age = age if beat is None else clock - beat      # freshness/liveness: never from the last-pass clock alone
    pass_age = age if passed is None else clock - passed  # shown as "last pass"; an idle tick never refreshes it
    # Partial-pass protocol: partial_pass_possible true from before a cycle can commit
    # until the returned attempt is recorded; survives exceptions/process death. pass_started_at = last started attempt.
    partial, started = health.get('partial_pass_possible'), health.get('pass_started_at')
    if (partial is not None and type(partial) is not bool) or (started is not None and not _finite(started)):
        raise ValueError('health_partial_pass_invalid')
    last = health.get('last_result')
    if last is None:
        last = {}  # absent or null -> defaults; any other non-dict (incl. []) is invalid
    if type(last) is not dict:
        raise ValueError('health_last_result_invalid')
    holds = last.get('source_holds', [])
    counts = [last.get(k, 0) for k in ('held_turns', 'pending_turns', 'pending_tail_sources')]
    if type(holds) is not list or any(type(c) is not int or c < 0 for c in counts):
        raise ValueError('health_counts_invalid')
    view = dict(age_seconds=max(0, round(pass_age)), coverage=last.get('coverage', 'UNKNOWN'),
                held=counts[0] + len(holds), pending=counts[1] + counts[2], state=health['state'])
    identity=last.get('attention_identity')
    if identity is not None and (type(identity) is not str or not re.fullmatch('[0-9a-f]{64}',identity)):
        raise ValueError('health_attention_identity_invalid')
    uncaptured=last.get('uncaptured_aborted_count',0)
    if type(uncaptured) is not int or not 0<=uncaptured<=3:raise ValueError('health_uncaptured_count_invalid')
    view.update(attention_identity=identity,uncaptured_aborted=uncaptured)
    has_history = 'coverage' in last  # null/absent last_result (e.g. first health after a carried rollover) = no history
    carried = health.get('carried_observation')
    if carried is not None:
        view['carried'] = _carried_view(carried, clock, health.get('run_id'))
    if beat is not None:
        view['heartbeat_age_seconds'] = max(0, round(live_age))
    # review206 S1: a worker with zero returned passes has no "last pass"; never print "last pass 0s ago" for it.
    if type(health.get('passes')) is int and health['passes'] == 0 and passed is None:
        view['age_seconds'] = None
        view['no_pass_yet'] = True
    # review206 S2: a degraded resident probe (backing off) is shown; read leniently (diagnostic only, never authority).
    resident = health.get('resident')
    nudge = resident.get('nudge') if type(resident) is dict else None
    if type(nudge) is dict and nudge.get('degraded') is True:
        retry = nudge.get('retry_after_seconds')
        view['probe_degraded'] = True
        if _finite(retry) and retry >= 0:
            view['probe_retry_seconds'] = round(retry)
    # resident.capture_fence_busy (present+true only while waiting on the lock) and
    # resident.nudge.verification_pending (+ verification_retry_after_seconds). A pending verification means "a change must
    # be verified", NOT a known count of missing turns, and there is no duration: show it without inventing either.
    busy = type(resident) is dict and resident.get('capture_fence_busy') is True
    pending = type(nudge) is dict and nudge.get('verification_pending') is True
    # last_result / last_completed_pass_coverage are
    # HISTORY (as of last_pass_at); current_coverage + top-level verification_pending are the CURRENT known state.
    # Absent (older workers) = fall back to the nudge-derived view above. Present but malformed = malformed health.
    current_cov = health.get('current_coverage')
    if current_cov is not None and not (isinstance(current_cov, str) and _CODE.fullmatch(current_cov)):
        raise ValueError('health_current_coverage_invalid')
    top_pending = health.get('verification_pending')
    if top_pending is not None and type(top_pending) is not bool:
        raise ValueError('health_verification_pending_invalid')
    if top_pending is True:
        pending = True
    if busy or pending:
        view['change_waiting'] = True
        if busy:
            view['capture_busy'] = True
        retry = nudge.get('verification_retry_after_seconds') if pending and type(nudge) is dict else None
        if _finite(retry) and retry >= 0:
            view['verify_retry_seconds'] = round(retry)
    if not (isinstance(view['coverage'], str) and _CODE.fullmatch(view['coverage'])
            and isinstance(view['state'], str) and _CODE.fullmatch(view['state'])):
        raise ValueError('health_fields_invalid')
    historical = view['coverage']
    if view['state'] == 'FAULT' or (view['state'] in ('HELD', 'STOPPED') and health.get('stop_reason') is not None):
        # HELD/STOPPED without a stop_reason keep the pinned rc1e view (no reason; v1d supersede test); a stated one is
        # shown (review206 S3: a STOPPED line must say why, e.g. global_capture_paused / scheduler_stop_requested).
        reason = health.get('stop_reason')
        view['reason'] = reason if isinstance(reason, str) and _CODE.fullmatch(reason) else 'unreported'
        if view['state'] == 'FAULT' and (health.get('severity') == 'CRITICAL' or health.get('alarm_required') is True):
            view['severity'] = 'CRITICAL'
    disk = _disk_view(health.get('disk_pressure'))
    if disk is not None:
        view['disk'] = disk
    if view['state'] == 'RUNNING':
        if type(health['pid']) is not int or type(current['pid']) is not int:
            raise ValueError('health_pid_invalid')
        if current['pid'] != health['pid']:
            view['state'] = 'UNVERIFIED'
        elif live_age < -5 or live_age > max_age:
            view['state'] = 'STALE'
        else:
            alive = probed['alive'] = pid_probe(health['pid'])
            view['state'] = 'RUNNING' if alive is True else ('DEAD' if alive is False else 'UNVERIFIED')
    if partial is True:
        if view['state'] == 'RUNNING':
            # A live loop mid-pass: shown, never used to excuse a stale heartbeat (STALE/DEAD were decided above).
            view['pass_in_progress'] = True
            if started is not None:
                view['pass_started_age_seconds'] = max(0, round(clock - started))
        else:
            # Not running and a pass may not have returned: prior coverage is NOT current; a census is needed.
            view['partial_pass'] = True
    # Current coverage by precedence (one place, so a later rule never overwrites history with an intermediate label):
    # HELD (worker state, history or current) > INTERRUPTED (not running, partial pass) > VERIFICATION_PENDING (known
    # pending change / uncertainty, in ANY state, incl. stopped/paused/dead: a clean stop is not proof pending content was
    # captured) > worker-reported current_coverage > history. History is shown separately whenever it differs.
    # a held pass keeps its last completed result; HELD is what the owner sees now.
    if view['state'] == 'HELD' or historical == 'HELD' or current_cov == 'HELD':
        final = 'HELD'
    elif view.get('partial_pass'):
        final = 'INTERRUPTED'
    elif view.get('change_waiting') or current_cov == 'VERIFICATION_PENDING':
        final = 'VERIFICATION_PENDING'
    elif current_cov is not None:
        final = current_cov
    else:
        final = historical
    view['coverage'] = final
    scope = last.get('forward_scope')
    if (type(scope) is dict and scope.get('mode') == 'activity_since_preparation'
            and scope.get('history_capture_complete') is False
            and type(scope.get('history_deferred_sources')) is int and scope['history_deferred_sources'] >= 0):
        view['forward_scope'] = dict(mode=scope['mode'], history_capture_complete=False,
                                    history_deferred_sources=scope['history_deferred_sources'])
    view['pass_deadline_at'] = health.get('pass_deadline_at')
    view['pass_only_pending'] = health.get('pass_only_pending') is True
    view['generation_invalidated'] = health.get('generation_invalidated') is True
    view['known_historical_exceptions'] = (last.get('sealed_history') or {}).get('known_historical_exceptions', 0)
    view['attention_policy'] = last.get('attention_policy')
    if final != historical and has_history:
        view['last_coverage'] = historical
    # May this view supersede a startup fault? Only a self-consistent run: the same positive int pid in current.json
    # and health.json for EVERY state, and a view that did not degrade to UNVERIFIED.
    eligible = (type(health.get('pid')) is int and health['pid'] > 0 and type(current.get('pid')) is int
                and current['pid'] == health['pid'] and view['state'] != 'UNVERIFIED')
    if snap is not None:
        # C49 STATUS49: only a FULLY validated single current/health read reaches this line; any failure above
        # leaves snap empty, so restart_view can never claim 'active' or 'required' from a failed read.
        snap.update(valid=True, state=view['state'], current_pid=current.get('pid'), health_pid=health.get('pid'),
                    current_run_id=current.get('run_id'), health_run_id=health.get('run_id'),
                    temporal_ok=not (age < -5 or live_age < -5))  # r2: future health never supports a claim
        if 'alive' in probed:
            snap['alive'] = probed['alive']
    return updated, view, eligible


# Restart status is read-only:
# show what the worker's own restart record indicates. The worker binding is NEVER checked here, worker.lock is never
# opened and nothing is written. 'active' or 'required' needs ONE fully validated current/health read whose positive int
# pids and canonical run ids equal the record's run; everything else is 'unknown'. Not an atomic multi-file snapshot and
# not protection against a malicious concurrent writer.
_RESTART_FILES = ('restart.json', 'restart.intent.json', 'restart.candidate.json', 'recovery.pending.json')
_RESTART_LIMIT = 65536
_RESTART_KEYS = frozenset({'schema_version', 'state', 'binding', 'binding_sha256', 'generation', 'run_id',
                           'reason', 'receipt_ref', 'receipt_authentication', 'written_at'})
_RESTART_STATES = frozenset({'CLEAN', 'IN_RUN', 'STOPPED', 'FAULT'})
_RUN_ID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
_ENDED = frozenset({'DEAD', 'STALE', 'STOPPED', 'HELD', 'FAULT'})


class _Unstable(Exception):
    """Restart evidence is not a stable, regular, single-link, non-reparse file of bounded size."""


def _stable_read(path):
    """None if absent. Otherwise the bytes, read through an opened handle that must match the path before and after."""
    try:
        before = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise _Unstable('lstat') from None
    if (not stat.S_ISREG(before.st_mode) or getattr(before, 'st_file_attributes', 0) & 0x400
            or before.st_nlink != 1 or before.st_size > _RESTART_LIMIT):
        raise _Unstable('type')
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
    except OSError:
        raise _Unstable('open') from None
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino, opened.st_size) != (before.st_dev, before.st_ino, before.st_size)):
            raise _Unstable('handle')
        data = b''
        while len(data) <= _RESTART_LIMIT:
            part = os.read(fd, _RESTART_LIMIT + 1 - len(data))
            if not part:
                break
            data += part
    finally:
        os.close(fd)
    try:
        after = os.lstat(path)
    except OSError:
        raise _Unstable('lstat_after') from None
    if (any(getattr(after, k) != getattr(before, k)
            for k in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_nlink', 'st_mode'))
            or len(data) != before.st_size):
        raise _Unstable('changed')
    return data


def _restart_record(raw, clock):
    """restart_gate._record schema rules except binding equality (status cannot rebuild the worker binding)."""
    row = json.loads(raw)
    if type(row) is not dict or set(row) != _RESTART_KEYS:
        raise ValueError('keys')
    if type(row['schema_version']) is not int or row['schema_version'] != 1:
        raise ValueError('schema')
    if row['state'] not in _RESTART_STATES or type(row['generation']) is not int or row['generation'] < 0:
        raise ValueError('state')
    if not isinstance(row['reason'], str) or len(row['reason']) > 128:
        raise ValueError('reason')
    if (type(row['written_at']) not in (int, float) or not math.isfinite(row['written_at'])
            or row['written_at'] > clock + 5):
        raise ValueError('written_at')
    if row['receipt_authentication'] != 'caller_responsibility' or (
            row['receipt_ref'] is not None and (type(row['receipt_ref']) is not str or len(row['receipt_ref']) > 2048)):
        raise ValueError('receipt')
    if (type(row['binding']) is not dict or type(row['binding_sha256']) is not str
            or not _HEX64.fullmatch(row['binding_sha256'])):
        raise ValueError('binding_shape')
    if row['run_id'] is not None and (type(row['run_id']) is not str or not _RUN_ID.fullmatch(row['run_id'])):
        raise ValueError('run_id')
    if row['state'] == 'IN_RUN' and (row['run_id'] is None or row['generation'] < 1):
        raise ValueError('in_run')
    return row


def _same_run_pid(record, snap):
    """The positive int pid only when ONE validated current/health read names the record's own run; else None.
    A missing or null run id never matches another missing or null run id."""
    if record is None or snap.get('valid') is not True or snap.get('temporal_ok') is not True:
        return None   # r2: no claim from a failed read or from future-dated health evidence
    rid = record['run_id']
    if type(rid) is not str or not _RUN_ID.fullmatch(rid):
        return None
    if snap.get('current_run_id') != rid or snap.get('health_run_id') != rid:
        return None
    cp, hp = snap.get('current_pid'), snap.get('health_pid')
    if type(cp) is not int or type(hp) is not int or cp <= 0 or cp != hp:
        return None
    return hp


def restart_view(root, snap, clock, pid_probe):
    """Read-only. evidence: missing|unreadable|valid|incomplete. recovery: active|required|unknown|not_indicated."""
    view = dict(binding_checked=False)
    try:
        raws = {name: _stable_read(Path(root) / name) for name in _RESTART_FILES}
    except _Unstable:
        return dict(view, evidence='unreadable', recovery='unknown')
    uncertain = sorted(name for name in _RESTART_FILES[1:] if raws[name] is not None)
    record = None
    if raws['restart.json'] is not None:
        try:
            record = _restart_record(raws['restart.json'], clock)
        except (ValueError, TypeError, KeyError, AttributeError):
            return dict(view, evidence='unreadable', recovery='unknown')
    if record is None and not uncertain:
        return dict(view, evidence='missing', recovery='unknown')
    if record is not None and record['state'] == 'CLEAN' and not uncertain:
        return dict(view, evidence='valid', state='CLEAN', recovery='not_indicated')
    view.update(evidence='valid' if record is not None else 'incomplete',
                state=None if record is None else record['state'], uncertain=uncertain,
                indicated='restart_write_uncertain' if uncertain else 'restart_' + record['state'].lower())
    pid = _same_run_pid(record, snap)
    if pid is None:
        view['recovery'] = 'unknown'
    elif snap.get('state') == 'RUNNING':
        # _health_view keeps RUNNING only for a fresh heartbeat AND a live pid. r2 Q1: only an IN_RUN record can be
        # 'active'; a STOPPED/FAULT (or CLEAN + uncertain) record beside live same-run health is contradictory -> unknown.
        view['recovery'] = 'active' if record['state'] == 'IN_RUN' else 'unknown'
    else:
        alive = snap['alive'] if 'alive' in snap else pid_probe(pid)
        view['recovery'] = 'required' if (alive is False and snap.get('state') in _ENDED) else 'unknown'
    return view


def status(home=None, now=None, max_age=180, pid_probe=pid_alive, disk_usage=None):
    ctx = {}
    result = _status(home, now, max_age, pid_probe, disk_usage, ctx)
    if 'root' in ctx:
        try:
            clock = time.time() if now is None else now
            result['restart'] = restart_view(ctx['root'], ctx['snap'], clock, pid_probe)
        except Exception:
            result['restart'] = dict(binding_checked=False, evidence='unreadable', recovery='unknown')
    return result


def _status(home, now, max_age, pid_probe, disk_usage, ctx):
    home = Path.home() if home is None else Path(home)
    marker = home / '.cairn' / 'CODEX_CAPTURE_WORKER'
    result = dict(state='NOT_ENABLED', coverage='UNKNOWN', held=0, pending=0, age_seconds=None)
    space = vault_disk(home, disk_usage)
    if space is not None and space['level'] != 'OK':  # only a low drive adds a key; healthy output is unchanged
        result['vault_disk'] = space
    if not marker.exists():
        return result
    result['state'] = 'UNVERIFIED'
    try:
        owner = read_json(marker)
        if owner['schema_version'] != 1 or owner['writer'] != 'transcript-worker':
            return result
        root = Path(owner['run_root']).resolve()
        ctx.update(root=root, snap={})
        try:
            fault = startup_fault(root)
        except Exception:
            result['reason'] = 'malformed_startup_fault'
            return result
        updated = view = failure = eligible = None
        try:
            updated, view, eligible = _health_view(root, now, max_age, pid_probe, ctx['snap'])
        except Exception as exc:  # judged below, after the startup fault
            failure = exc
        if fault is not None and (view is None or not eligible or not updated > fault['updated_at']):
            # A startup refusal stays shown unless the SAME fully rendered, self-consistent health is newer.
            age = (time.time() if now is None else now) - fault['updated_at']
            result.update(state='FAULT', severity='CRITICAL', reason=fault['reason'],
                          phase='startup_admission', age_seconds=max(0, round(age)))
            if (home / '.cairn' / 'CAPTURE_OFF').exists():
                result['state'] = 'PAUSED'
            return result
        if isinstance(failure, _Uncontained):
            return result
        if failure is not None:
            raise failure
        result.update(view)
        if (home / '.cairn' / 'CAPTURE_OFF').exists():
            result['state'] = 'PAUSED'
    except Exception:
        result['state'] = 'UNVERIFIED'
        result['reason'] = 'malformed_or_unavailable_health'
    return result


def _low_disk(result):
    """Owner-facing LOW DISK prefix for the vault's drive (None when OK or unknown)."""
    vault = result.get('vault_disk')
    if not vault or vault.get('level') not in ('WARNING', 'CRITICAL'):
        return None
    return f"LOW DISK ({vault['level']}): {vault['free_gib']} GiB free on the vault drive. Free space soon."


def _restart_text(result):
    """the binding is never checked here, so never promise the exact
    next-start reason; say what the restart record indicates."""
    r = result.get('restart')
    if type(r) is not dict:
        return ''
    if r.get('evidence') == 'unreadable':
        return ' · restart record unreadable or unstable; restart eligibility unknown (binding not checked)'
    if r.get('evidence') == 'missing':
        if result.get('state') in ('RUNNING', 'NOT_ENABLED'):
            return ''
        return ' · no restart record found; restart eligibility unknown (binding not checked)'
    reason = r.get('indicated')
    if not reason or r.get('recovery') == 'active':
        return ''
    if r.get('recovery') == 'required':
        return f' · restart record indicates {reason}; manual recovery review required (binding not checked)'
    return (f' · restart record indicates {reason}; restart eligibility and earlier-run completion remain unverified'
            ' (binding not checked)')


def summary(result):
    age = result['age_seconds']
    line = ('Codex capture worker: ' + result['state'] +
            (' · no completed pass yet' if result.get('no_pass_yet') else
             ' · last pass age unknown' if age is None else f' · last pass {age}s ago') +
            # heartbeat age only means something for a live/supposedly-live loop; hidden in terminal states
            (f" · heartbeat {result['heartbeat_age_seconds']}s ago"
             if 'heartbeat_age_seconds' in result and result['state'] in ('RUNNING', 'STALE', 'DEAD') else '') +
            f" · coverage {result['coverage']} · held {result['held']} · pending {result['pending']}")
    scope = result.get('forward_scope')
    if type(scope) is dict and scope.get('mode') == 'activity_since_preparation':
        line += f" · current activity only; {scope['history_deferred_sources']} older sources deferred (history incomplete)"
    # A worker marker still suppresses the notify hook when the worker stops.
    # Health is evidence only: never transfer writer ownership from this reader.
    if result.get('reason') and result['state'] != 'RUNNING':
        line += f" · reason {result['reason']}"
    if result.get('pass_in_progress'):
        started = result.get('pass_started_age_seconds')
        line += ' · pass in progress' + ('' if started is None else f' (started {started}s ago)')
    if result.get('change_waiting'):
        retry = result.get('verify_retry_seconds')
        # pending = a verification is due, not proof of an uncaptured change
        # outside a busy lock the retry is the next SCHEDULED check (backoff); appends
        # and new files are still detected by the probe meanwhile (~2-3 s commits measured on r5 copies), so "next try" misled.
        busy = result.get('capture_busy')
        line += (' · capture verification is pending' +
                 (' (capture waiting for a busy lock)' if busy else '') +
                 ('' if retry is None else f' (next try in {retry}s)' if busy else
                  f' (next scheduled check in {retry}s; new changes can trigger an earlier check)'))
        # "detected as they arrive" overclaimed (probe lag is bounded, not zero)
    if result.get('probe_degraded'):
        retry = result.get('probe_retry_seconds')
        line += ' · change detection degraded' + ('' if retry is None else f' (retry in {retry}s)')
    if result.get('partial_pass'):
        line += ' · a capture pass may have been interrupted; run a census before trusting coverage'
    if result.get('last_coverage'):
        line += f" · last completed pass coverage {result['last_coverage']}"
    carried = result.get('carried')
    if carried and carried.get('origin') != 'current_run':
        if carried.get('unreadable'):
            line += " · an earlier run's unresolved-item note is unreadable"
        else:
            n = carried['named'] if carried['named'] else 'some'
            more = '+' if carried['truncated'] and carried['named'] else ''
            detail = (f"{carried['coverage']}" + (f", e.g. {carried['reason']}" if carried.get('reason') else '')
                      + (f", as of {carried['age_seconds']}s ago" if 'age_seconds' in carried else ''))
            if carried.get('origin') == 'earlier_run':
                line += f" · an earlier run left {n}{more} unresolved item(s) ({detail}; not yet re-checked, not counted above)"
            elif carried.get('origin') == 'earlier_run_rechecked':
                line += (f" · {n}{more} item(s) first seen by an earlier run are not yet confirmed resolved ({detail};"
                         " history, not counted above)")
            else:
                line += f" · {n}{more} unresolved item(s) from an earlier observation ({detail}; history, not counted above)"
    if result.get('uncaptured_aborted'):
        line += f" · uncaptured—aborted {result['uncaptured_aborted']} (owner-declared, not captured)"
    line += _restart_text(result)
    disk = result.get('disk')
    if disk and 'free_gib' in disk:
        line += f" · worker disk {disk['state']} ({disk['free_gib']} GiB free on the {disk.get('role', '?')} drive)"
    low = _low_disk(result)
    text = _summary_text(result, line, disk)
    return text if low is None else low + '\n' + text


def _summary_text(result, line, disk):
    if result['state'] == 'NOT_ENABLED':
        return line
    if result.get('severity') == 'CRITICAL' and result['state'] == 'FAULT':
        return ('CRITICAL: ' + line +
                ' · Codex capture STOPPED with a critical fault; nothing is being captured until it is fixed.')
    if result['state'] == 'HELD' and result.get('reason') in ('disk_pressure', 'disk_space_unavailable'):
        # a disk-pressure stop is health HELD + termination_held=True, so the
        # restart gate REFUSES every later start until the hold is explicitly cleared; freeing space alone resumes nothing.
        return ('WARNING: ' + line + ' · Codex capture is HOLDING because disk space is low or unknown; its saved place'
                ' is kept and it resumes only after space is freed AND the hold is cleared. New Codex chats wait until'
                ' then.')
    if result['state'] != 'RUNNING':
        return ('WARNING: ' + line +
                ' · Codex capture is not verified active; the worker marker still disables notify capture.')
    if __import__('cairn.capture_health', fromlist=['capture_health']).doctor_healthy(result) and not (disk and disk.get('state') == 'WARNING'):
        return __import__('cairn.capture_health', fromlist=['capture_health']).status_line(result) + ' · ' + line
    if __import__('cairn.capture_health', fromlist=['capture_health']).genuine_warning(result):
        return 'WARNING: ' + line + ' · capture requires verification or attention'
    notice = result.get('attention_policy') or {}
    if notice.get('severity') == 'VERIFYING' and not (result['held'] or result['pending']) and not (disk and disk.get('state') == 'WARNING'):
        return notice['status_line'] + ' · ' + line
    if result.get('change_waiting') and result['coverage'] == 'VERIFICATION_PENDING' and not (result['held']
                                                                                            or result['pending']):
        return 'WARNING: ' + line + ' · Codex capture is running; current coverage has not been verified.'
    if result['coverage'] == 'COMPLETE_WITH_UNCAPTURED_ABORTED' and not (result['held'] or result['pending']):
        return 'WARNING: ' + line + ' · The completed pass left the approved aborted turns uncaptured.'
    if result['coverage'] != 'COMPLETE_FOR_ENROLLMENT' or result['held'] or result['pending']:
        return 'WARNING: ' + line + ' · Codex capture has incomplete or unverified coverage.'
    if disk and disk.get('state') == 'WARNING':
        return 'WARNING: ' + line + ' · Codex capture is running, but disk space is getting low.'
    return line


if __name__ == '__main__':
    print(summary(status()))
