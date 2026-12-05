"""Synthetic tests for sleep_health (claude 6; r2 claude 7). No real ~/.cairn is read: every test uses a temp home."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
import uuid

from cairn import sleep_health as S

NOW = datetime(2026, 10, 26, 12, 0, tzinfo=timezone.utc)
MEM = lambda: (8 * 1024 ** 3, 31 * 1024 ** 3)


def report(home, start, status, *, minutes=6, stages=None, pid=1234, **override):
    """Write a report shaped exactly like cairn/sleep_report.py's (real run-id file name)."""
    runs = Path(home) / '.cairn' / 'sleep-runs'
    runs.mkdir(parents=True, exist_ok=True)
    started = start.isoformat()
    done = (start + timedelta(minutes=minutes)).isoformat() if status != 'running' else None
    if stages is None:
        stages = [{'name': 'initialize', 'status': 'ok'}, {'name': 'embed', 'status': 'running' if status == 'running' else 'ok'}]
    body = dict(schema_version=1, run_id=start.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ') + '-' + uuid.uuid4().hex,
                pid=pid, started_at=started, completed_at=done, status=status, dry_run=False, stages=stages)
    body.update(override)
    path = runs / (body['run_id'] + '.json')
    path.write_text(json.dumps(body))
    return path


def night(days_ago):
    return (NOW - timedelta(days=days_ago)).replace(hour=6, minute=0)


def check(home, alive=False, **kw):
    return S.status(home=home, now=NOW.timestamp(), pid_probe=lambda pid: alive, memory=MEM, **kw)


class SleepHealth(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.home = self.t.name

    def tearDown(self):
        self.t.cleanup()

    def test_healthy_quiet(self):
        for d in (3, 2, 1, 0):
            report(self.home, night(d), 'ok')
        r = check(self.home)
        self.assertEqual(r['state'], 'HEALTHY')
        self.assertTrue(S.healthy(r))
        self.assertTrue(S.summary(r).startswith('Nightly sleep: OK · last good run 6h ago (6m)'))

    def test_real_october_pattern_newest_ok_but_breaks_listed(self):
        # Oct 19 and Oct 22: report stuck at "running" in embed, process gone.
        for d in range(7, -1, -1):
            report(self.home, night(d), 'running' if d in (7, 4) else 'ok')
        r = check(self.home)
        self.assertEqual(r['state'], 'HEALTHY')
        self.assertFalse(S.healthy(r))   # PAGE ONE must still show the line
        self.assertEqual([(p['kind'], p['day'], p['stage']) for p in r['problems']],
                         [('DIED', 'Oct 22', 'embed'), ('DIED', 'Oct 19', 'embed')])
        self.assertIn('2 of last 8 runs broke (Oct 22 died in embed, Oct 19 died in embed)', S.summary(r))
        self.assertIn('memory free 8.0 of 31.0 GB commit', S.summary(r))

    def test_newest_died_is_the_state(self):
        report(self.home, night(1), 'ok')
        report(self.home, night(0), 'running')
        r = check(self.home, alive=False)
        self.assertEqual(r['state'], 'DIED')
        self.assertTrue(S.summary(r).startswith('Nightly sleep: DIED (never finished) · 1 of last 2 runs broke'))

    def test_live_run_is_running_not_died(self):
        report(self.home, night(1), 'ok')
        report(self.home, NOW - timedelta(minutes=30), 'running')
        r = check(self.home, alive=True)
        self.assertEqual(r['state'], 'RUNNING')
        self.assertTrue(S.healthy(r))

    def test_overlong_run_died_even_if_pid_reused(self):
        report(self.home, NOW - timedelta(hours=5), 'running')
        self.assertEqual(check(self.home, alive=True)['state'], 'DIED')

    def test_older_running_report_is_dead_even_if_pid_alive(self):
        report(self.home, night(1), 'running')   # pid could now belong to something else
        report(self.home, night(0), 'ok')
        r = check(self.home, alive=True)
        self.assertEqual([p['kind'] for p in r['problems']], ['DIED'])

    def test_failed_names_the_stage(self):
        report(self.home, night(0), 'failed', stages=[{'name': 'initialize', 'status': 'ok'},
                                                      {'name': 'edges', 'status': 'failed'},
                                                      {'name': 'book', 'status': 'ok'}])
        r = check(self.home)
        self.assertEqual((r['state'], r['problems'][0]['stage']), ('FAILED', 'edges'))

    def test_stale_when_no_good_run_in_36h(self):
        report(self.home, night(2), 'ok')
        r = check(self.home)
        self.assertEqual(r['state'], 'STALE')
        self.assertIn('NOT RUN RECENTLY', S.summary(r))

    def test_nothing_in_window_is_stale(self):
        report(self.home, night(30), 'ok')
        self.assertEqual(check(self.home)['state'], 'STALE')

    def test_never_ran(self):
        self.assertEqual(check(self.home)['state'], 'NEVER_RAN')

    def test_unknown_pid_probe_is_unknown_not_healthy(self):
        report(self.home, NOW - timedelta(minutes=10), 'running')
        r = S.status(home=self.home, now=NOW.timestamp(), pid_probe=lambda pid: None, memory=MEM)
        self.assertEqual(r['state'], 'UNKNOWN')
        self.assertFalse(S.healthy(r))

    # --- r2: Codex26 review A1 (unreadable newest must stay loud) ---

    def test_a1_unreadable_newest_is_unknown_not_hidden(self):
        report(self.home, night(1), 'ok')
        good = report(self.home, night(0), 'ok')
        good.write_text('{bad')   # the newest real-named report is corrupt
        r = check(self.home)
        self.assertEqual((r['state'], r['unreadable']), ('UNKNOWN', 1))
        self.assertFalse(S.healthy(r))
        self.assertIn("Oct 26 report can't be read", S.summary(r))

    def test_a1_foreign_file_sorts_first_and_is_loud(self):
        report(self.home, night(0), 'ok')
        (Path(self.home) / '.cairn' / 'sleep-runs' / 'zzzz.json').write_text('{not json')
        r = check(self.home)
        self.assertEqual((r['state'], r['unreadable']), ('UNKNOWN', 1))
        self.assertFalse(S.healthy(r))
        self.assertIn('undated report is not named like a sleep run', S.summary(r))
        self.assertIn('1 unreadable report(s)', S.summary(r))

    # --- r3: Codex27 review A4/A5 (the file name is the only order and window clock) ---

    def test_a4_impossible_calendar_name_is_a_bad_report_not_a_crash(self):
        report(self.home, night(0), 'ok')
        (Path(self.home) / '.cairn' / 'sleep-runs' / ('20261399T250000.000000Z-' + 'a' * 32 + '.json')).write_text('{}')
        r = check(self.home)
        self.assertEqual((r['state'], r['unreadable']), ('UNKNOWN', 1))
        self.assertFalse(S.healthy(r))

    def test_a4_valid_report_under_a_foreign_name_cannot_stand_in_for_the_newest_run(self):
        report(self.home, night(0), 'running')                   # tonight's real run died
        old = report(self.home, night(1), 'ok')
        (old.parent / 'backup-copy.json').write_text(old.read_text())   # a copy of last night's good report
        r = check(self.home, alive=False)
        self.assertEqual(r['state'], 'UNKNOWN')
        self.assertEqual([p['kind'] for p in r['problems']], ['BAD_REPORT', 'DIED'])

    def test_a5_old_body_in_newest_file_cannot_hide_an_older_failure(self):
        report(self.home, night(2), 'ok')
        report(self.home, night(1), 'failed')
        report(self.home, night(0), 'ok', started_at=night(20).isoformat(), completed_at=night(20).isoformat())
        r = check(self.home)
        self.assertEqual(r['state'], 'UNKNOWN')
        self.assertEqual([(p['kind'], p.get('why')) for p in r['problems']],
                         [('BAD_REPORT', "start time doesn't match its file name"), ('FAILED', None)])
        self.assertEqual(r['runs_checked'], 3)
        self.assertFalse(S.healthy(r))

    def test_a5_start_within_a_minute_of_the_name_is_fine(self):
        report(self.home, night(0), 'ok', started_at=(night(0) + timedelta(seconds=30)).isoformat())
        self.assertTrue(S.healthy(check(self.home)))

    def test_a1_older_unreadable_in_window_still_not_healthy(self):
        report(self.home, night(2), 'ok').write_text('[]')   # valid JSON, not a report
        report(self.home, night(1), 'ok')
        report(self.home, night(0), 'ok')
        r = check(self.home)
        self.assertEqual(r['state'], 'HEALTHY')
        self.assertFalse(S.healthy(r))
        self.assertEqual(r['problems'][0]['why'], "can't be read")

    def test_a1_unreadable_older_than_window_is_ignored(self):
        report(self.home, night(20), 'ok').write_text('{bad')
        report(self.home, night(0), 'ok')
        r = check(self.home)
        self.assertTrue(S.healthy(r))
        self.assertEqual(r['unreadable'], 0)

    # --- r2: A2 (a dry run is not a night's work) ---

    def test_a2_dry_run_does_not_reset_last_good_age(self):
        report(self.home, night(2), 'ok')
        report(self.home, night(0), 'ok', dry_run=True)
        r = check(self.home)
        self.assertEqual((r['state'], r['dry_runs']), ('STALE', 1))
        self.assertEqual(r['last_ok_age_seconds'], 2 * 86400 + 6 * 3600 - 6 * 60)
        self.assertFalse(S.healthy(r))

    def test_a2_only_dry_runs_is_stale(self):
        report(self.home, night(0), 'ok', dry_run=True)
        r = check(self.home)
        self.assertEqual(r['state'], 'STALE')
        self.assertIn('no good run in the last 14 days', S.summary(r))

    def test_a2_missing_or_odd_dry_run_flag_is_a_bad_report(self):
        report(self.home, night(1), 'ok')
        report(self.home, night(0), 'ok', dry_run='no')
        r = check(self.home)
        self.assertEqual(r['state'], 'UNKNOWN')
        self.assertEqual(r['problems'][0]['why'], 'has no valid dry-run flag')

    # --- r2: A3 (impossible times are evidence of a problem, not health) ---

    def test_a3_future_start_is_unknown(self):
        report(self.home, night(1), 'ok')
        report(self.home, NOW + timedelta(days=2), 'ok')
        r = check(self.home)
        self.assertEqual(r['state'], 'UNKNOWN')
        self.assertFalse(S.healthy(r))
        self.assertEqual(r['problems'][0]['why'], 'starts in the future')

    def test_a3_end_before_start_is_unknown(self):
        report(self.home, night(0), 'ok', minutes=-5)
        r = check(self.home)
        self.assertEqual((r['state'], r['problems'][0]['why']), ('UNKNOWN', 'ends before it starts'))

    def test_a3_ok_run_without_valid_end_is_unknown(self):
        report(self.home, night(0), 'ok', completed_at='yesterday-ish')
        self.assertEqual(check(self.home)['problems'][0]['why'], 'has no valid end time')

    def test_a3_end_in_future_beyond_skew_is_unknown(self):
        report(self.home, NOW - timedelta(minutes=5), 'ok', minutes=30)   # ends 25 min from now
        self.assertEqual(check(self.home)['problems'][0]['why'], 'ends in the future')

    def test_a3_small_clock_skew_is_tolerated(self):
        report(self.home, NOW - timedelta(minutes=10), 'ok', minutes=15)   # ends 5 min from now
        r = check(self.home)
        self.assertTrue(S.healthy(r))
        self.assertEqual(r['last_ok_age_seconds'], 0)

    def test_a3_time_without_zone_is_bad(self):
        report(self.home, night(0), 'ok', started_at='2026-10-26T06:00:00')
        self.assertEqual(check(self.home)['problems'][0]['why'], 'has no valid start time')


if __name__ == '__main__':
    unittest.main()
