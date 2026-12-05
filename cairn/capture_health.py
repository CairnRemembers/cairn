"""Integrated read-only capture health; no notification transport."""
import hashlib,json,math,time
COMPLETE = frozenset(('COMPLETE_FOR_ENROLLMENT', 'COMPLETE_WITH_UNCAPTURED_ABORTED',
    'COMPLETE_WITH_HISTORICAL_EXCEPTIONS',
    'COMPLETE_WITH_UNCAPTURED_ABORTED_AND_HISTORICAL_EXCEPTIONS'))
def finite(value):
    return type(value) in (int, float) and math.isfinite(value)

class _BaseAttention:
    def __init__(self, *, warmup_seconds, stall_seconds, notified, clock=time.monotonic):
        if any(not finite(x) or x <= 0 for x in (warmup_seconds, stall_seconds)):
            raise ValueError('explicit_attention_deadlines_required')
        if type(notified) is not set:
            raise ValueError('existing_notified_identity_set_required')
        self.warmup, self.stall, self.notified, self.clock = warmup_seconds, stall_seconds, notified, clock
        self.started = self.progress_at = clock()
        self.progress = None
    def evaluate(self, sealed, *, progress, problem=None):
        now = self.clock()
        if progress != self.progress:
            self.progress, self.progress_at = progress, now
        status = sealed['status']
        reason = problem or ('sealed_hold' if status == 'HELD' else None)
        if reason is None and status != 'VERIFIED_AS_OF_PRIOR_EPOCH':
            if now < self.started or now < self.progress_at:
                reason = 'clock_invalid'
            elif now-self.started >= self.warmup:
                reason = 'sealed_warmup_deadline'
            elif now-self.progress_at >= self.stall:
                reason = 'sealed_verification_stalled'
        identity = None
        if reason:
            hold = sealed.get('hold_identity') or {}
            # Detection time and restart identity are deliberately not keys.
            fact = hold.get('identity', hold)
            identity = hashlib.sha256(json.dumps(dict(manifest=sealed['manifest_sha256'],
                reason=reason, hold=fact), sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        popup = bool(identity and identity not in self.notified)
        # Evaluation never marks an unsent popup delivered. The existing sender
        # records identity only after successful delivery.
        return dict(popup_required=popup, attention_identity=identity, reason=reason,
            status_line=('verifying sealed history (started %.0fs ago)' % max(0,now-self.started))
                if status == 'DEFERRED' else 'sealed history held' if reason else 'sealed history verified',
            severity='WARNING' if reason else 'VERIFYING' if status == 'DEFERRED' else 'OK')

def _base_doctor_healthy(view, *, now=None):
    now = time.time() if now is None else now
    if (view.get('state') != 'RUNNING' or view.get('held', 0) or view.get('pending', 0)
        or view.get('generation_invalidated') or view.get('probe_degraded')
        or view.get('severity') in ('WARNING', 'CRITICAL')
        or (view.get('disk') or {}).get('level') in ('WARNING', 'CRITICAL')):
        return False
    if view.get('pass_in_progress'):
        deadline = view.get('pass_deadline_at')
        if not finite(deadline) or now >= deadline:
            return False
    coverage = view.get('coverage')
    if coverage in COMPLETE:
        return True
    return (coverage == 'VERIFICATION_PENDING' and view.get('pass_in_progress') is True
            and view.get('pass_only_pending') is True and view.get('last_coverage') in COMPLETE)

POPUP_OWNER = 'capture_attention_dispatcher'
def stable_hold(row):
    result = {k: row[k] for k in ('session','reason','turn_id','component','kind','quarantine_reasons','implicated_by') if k in row}
    if 'path' in row: result['path'] = str(row['path']).casefold()
    gen = row.get('generation')
    # File identity survives ordinary append. Size/mtime are report facts only.
    if isinstance(gen, (tuple,list)) and len(gen) >= 2: result['dev_ino'] = list(gen[:2])
    elif 'dev_ino' in row: result['dev_ino'] = row['dev_ino']
    for k in ('quarantine_reasons',):
        if isinstance(result.get(k), list): result[k] = sorted(set(result[k]))
    return result

def stable_problem(problem):
    if not isinstance(problem, dict): return problem
    keys = {json.dumps(stable_hold(r), sort_keys=True, separators=(',',':')) for r in problem.get('sources', [])}
    classes = set(problem.get('hold_classes', []))
    if keys: classes.add('source_hold')
    if problem.get('held_turns'): classes.add('held_turn')
    if problem.get('inventory_held'): classes.add('inventory_hold')
    return dict(reason=problem.get('reason'), sources=[json.loads(k) for k in sorted(keys)], hold_classes=sorted(classes))

class Attention(_BaseAttention):
    def evaluate(self, sealed, *, progress, problem=None):
        result = super().evaluate(sealed, progress=progress, problem=stable_problem(problem))
        result.update(popup_owner=POPUP_OWNER, clear_return_policy='dedupe_same_key_until_explicit_occurrence_rearm')
        # Diagnostic counts are retained without entering the hashed identity.
        if isinstance(problem, dict): result['problem_report'] = problem
        return result

def genuine_warning(view, now=None):
    now = time.time() if now is None else now
    if (view.get('state') != 'RUNNING' or view.get('held',0) or view.get('pending',0)
        or view.get('generation_invalidated') or view.get('probe_degraded')
        or view.get('severity') in ('WARNING','CRITICAL')
        or (view.get('disk') or {}).get('level') in ('WARNING','CRITICAL')): return True
    if view.get('change_waiting') and not view.get('pass_only_pending'): return True
    if view.get('pass_in_progress'):
        deadline = view.get('pass_deadline_at')
        if not finite(deadline) or now >= deadline: return True
    return False

def doctor_healthy(view, *, now=None):
    return not genuine_warning(view, now) and _base_doctor_healthy(view, now=now)

def status_line(view, *, now=None):
    if not doctor_healthy(view, now=now): return 'WARNING: capture needs attention'
    n=view.get('known_historical_exceptions',0)
    return 'OK, capturing'+('; %d known historical exceptions (listed)' % n if n else '')

def pass_deadline(started, slice_seconds, run_remaining):
    # Diagnostic health grace = one additional slice. This never authorizes work.
    return started + min(max(0,run_remaining), 2*slice_seconds)

SCHEDULING_DEFERRALS = frozenset(('pass_slice','predicted_raw_budget','actual_raw_budget','oversize_prediction_exhausted','second_oversize_source'))
