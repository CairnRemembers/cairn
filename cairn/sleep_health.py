"""Read-only nightly-sleep health for PAGE ONE, orient and doctor (claude 6 candidate; r2/r3 by claude 7).

Reads the per-run reports `python -m cairn sleep` already writes to ~/.cairn/sleep-runs and
names what happened in plain words. Never writes, never repairs, never starts a run. A run
whose report still says "running" after its process is gone, or after max_run, DIED: on Oct 19
and Oct 22 2026 sleep was killed mid-embed by "out of virtual memory" and said nothing.

r2 (Codex26 review A1-A3): a report that can't be read or has impossible times is a BAD
report, listed as a problem and never healthy; when it is the newest, the state is UNKNOWN.
A dry run is not a night's work: it never sets the state or the last good run.
r3 (Codex27 review A4-A5): the run id in the FILE NAME is the only order and window clock.
A file not named like a real run id (including impossible dates) and a report whose own
start time disagrees with its file name are BAD reports; nothing inside a report can stop
the scan early or hide an older report.
"""
import ctypes
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
import time

MAX_REPORT = 1024 * 1024
WINDOW_DAYS = 14
CLOCK_SKEW = 600   # seconds a report time may sit ahead of this machine's clock
NAME_SLACK = 60    # seconds a report's started_at may differ from the time in its run id
RUN_NAME = re.compile(r'^(\d{8}T\d{6}\.\d{6})Z-[0-9a-f]{32}\.json$')


def _parse(ts):
    try:
        t = datetime.fromisoformat(ts) if isinstance(ts, str) else None
    except ValueError:
        return None
    # A time without a zone can't be placed; sleep always writes UTC with +00:00.
    return t.timestamp() if t is not None and t.tzinfo is not None else None


def _name_time(path):
    """UTC start time from a real run-id file name, or None (not a run id, or an impossible date)."""
    m = RUN_NAME.match(path.name)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), '%Y%m%dT%H%M%S.%f').replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def _day(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%b %d').replace(' 0', ' ')


def _read(path):
    with path.open('rb') as stream:
        data = stream.read(MAX_REPORT + 1)
    if len(data) > MAX_REPORT:
        raise ValueError('oversized report')
    r = json.loads(data)
    if not isinstance(r, dict):
        raise ValueError('report is not an object')
    return r


def free_commit_bytes():
    """(free, total) commit charge in bytes on Windows, else (None, None). Read-only."""
    if os.name != 'nt':
        return None, None

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ('total_phys', 'avail_phys', 'total_page', 'avail_page',
                                              'total_virtual', 'avail_virtual', 'extended')]
    m = MEMORYSTATUSEX()
    m.length = ctypes.sizeof(m)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return None, None
    return m.avail_page, m.total_page


def _bad_times(r, started, now):
    """Why this report's times are impossible, or None. Only an ok run must have a sane end."""
    if started > now + CLOCK_SKEW:
        return 'starts in the future'
    if r.get('status') != 'ok':
        return None
    done = _parse(r.get('completed_at'))
    if done is None:
        return 'has no valid end time'
    if done < started:
        return 'ends before it starts'
    if done > now + CLOCK_SKEW:
        return 'ends in the future'
    return None


def status(home=None, now=None, max_run=4 * 3600, max_gap=36 * 3600, pid_probe=None, memory=None):
    """HEALTHY / RUNNING / FAILED / DIED / STALE / NEVER_RAN / UNKNOWN, worst recent problem first."""
    home = Path.home() if home is None else Path(home)
    now = time.time() if now is None else now
    if pid_probe is None:
        from cairn.capture_worker_status import pid_alive as pid_probe
    result = dict(state='UNKNOWN', last_ok_at=None, last_ok_age_seconds=None, last_ok_minutes=None,
                  problems=[], runs_checked=0, unreadable=0, dry_runs=0, free_commit=None, total_commit=None)
    try:
        result['free_commit'], result['total_commit'] = (memory or free_commit_bytes)()
    except Exception:
        pass
    runs = home / '.cairn' / 'sleep-runs'
    try:
        # Newest first by the run id's own UTC time; the file name is the only order and
        # window clock. A file not named like a run id sorts first and is a bad report, so
        # nothing can hide behind an older good run.
        named_at = {p: _name_time(p) for p in runs.glob('*.json') if p.is_file()}
        reports = sorted(named_at, key=lambda p: (named_at[p] is None, named_at[p] or 0, p.name), reverse=True)
    except OSError:
        return result
    if not reports:
        result['state'] = 'NEVER_RAN' if not runs.exists() or not any(runs.iterdir()) else 'UNKNOWN'
        return result
    newest = None   # the state follows the newest live run; older breaks are listed, not the state
    for path in reports:
        named = named_at[path]
        if named is not None and now - named > WINDOW_DAYS * 86400:
            break   # every later file is older still, by the same clock
        r, started, why = None, None, None
        if named is None:
            why = 'is not named like a sleep run'
        else:
            try:
                r = _read(path)
                started = _parse(r.get('started_at'))
            except (OSError, ValueError, AttributeError):
                why = "can't be read"
        if why is None and started is None:
            why = 'has no valid start time'
        if why is None and abs(started - named) > NAME_SLACK:
            why = "start time doesn't match its file name"
        if why is None:
            why = _bad_times(r, started, now)
        if why is None and r.get('dry_run') is True:
            result['dry_runs'] += 1   # a dry run proves nothing about the night's work
            continue
        if why is None and r.get('dry_run') is not False:
            why = 'has no valid dry-run flag'
        result['runs_checked'] += 1
        if why is not None:
            result['unreadable'] += 1
            result['problems'].append(dict(kind='BAD_REPORT', day=_day(named) if named is not None else None,
                                           stage=None, why=why))
            if newest is None:
                newest = 'UNKNOWN'
            continue
        day = _day(started)
        stages = r.get('stages') if isinstance(r.get('stages'), list) else []
        last_stage = next((s.get('name') for s in reversed(stages) if isinstance(s, dict)), None)
        if r.get('status') == 'ok':
            kind = 'HEALTHY'
            if result['last_ok_at'] is None:
                done = _parse(r['completed_at'])
                result.update(last_ok_at=r['completed_at'],
                              last_ok_age_seconds=max(0, round(now - done)),
                              last_ok_minutes=round((done - started) / 60))
        elif r.get('status') == 'running':
            # Only the newest run can still be running; an older "running" report is a dead run.
            alive = pid_probe(r.get('pid')) if newest is None and now - started <= max_run else False
            kind = 'RUNNING' if alive is True else 'DIED'
            if alive is None:
                kind = 'UNKNOWN'
        else:
            kind = 'FAILED'
        if kind in ('DIED', 'FAILED'):
            stage = last_stage if kind == 'DIED' else next(
                (s.get('name') for s in stages if isinstance(s, dict) and s.get('status') == 'failed'), last_stage)
            result['problems'].append(dict(kind=kind, day=day, stage=stage))
        if newest is None:
            newest = kind
    if newest is None:
        result['state'] = 'STALE'
    elif newest in ('RUNNING', 'DIED', 'FAILED', 'UNKNOWN'):
        result['state'] = newest
    elif result['last_ok_age_seconds'] > max_gap:
        result['state'] = 'STALE'
    else:
        result['state'] = 'HEALTHY'
    return result


def _gb(n):
    return f'{n / 1024 ** 3:.1f}'


def _problem(x):
    day = x['day'] or 'undated'
    if x['kind'] == 'BAD_REPORT':
        return f"{day} report {x['why']}"
    return f"{day} {x['kind'].lower()}" + (f" in {x['stage']}" if x['stage'] else '')


def summary(result):
    """One plain line; loud words for anything but HEALTHY."""
    s, p = result['state'], result['problems']
    parts = ['Nightly sleep: ' + {'HEALTHY': 'OK', 'RUNNING': 'running now', 'FAILED': 'FAILED',
                                 'DIED': 'DIED (never finished)', 'STALE': 'NOT RUN RECENTLY',
                                 'NEVER_RAN': 'has never run', 'UNKNOWN': 'status unknown'}[s]]
    if p:
        parts.append(f"{len(p)} of last {result['runs_checked']} runs broke ({', '.join(_problem(x) for x in p[:4])})")
    if result['last_ok_age_seconds'] is not None:
        hours = result['last_ok_age_seconds'] / 3600
        parts.append(f"last good run {hours:.0f}h ago ({result['last_ok_minutes']}m)")
    elif s not in ('NEVER_RAN',):
        parts.append('no good run in the last %d days' % WINDOW_DAYS)
    if result['unreadable']:
        parts.append(f"{result['unreadable']} unreadable report(s)")
    if result['free_commit'] is not None and result['total_commit']:
        parts.append(f"memory free {_gb(result['free_commit'])} of {_gb(result['total_commit'])} GB commit")
    return ' · '.join(parts)


def healthy(result):
    """True only when the newest run is fine AND nothing broke in the window (PAGE ONE stays quiet)."""
    return result['state'] in ('HEALTHY', 'RUNNING') and not result['problems'] and not result['unreadable']


if __name__ == '__main__':
    print(summary(status()))
