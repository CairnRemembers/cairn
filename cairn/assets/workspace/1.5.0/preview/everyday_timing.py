"""Bounded diagnostic metadata. Never authority, content, or an extra effect."""
from collections import deque
from datetime import datetime
import math
import threading
import time

STAGES = ('guard', 'native_read', 'owner_capture', 'reply_capture', 'dispatch', 'publication')
MAX_MS = 86_400_000


class Timings:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.samples = {stage: deque(maxlen=32) for stage in STAGES}

    def _now(self):
        try:
            value = self.clock()
            return value if type(value) in (int, float) and math.isfinite(value) else None
        except Exception:
            return None

    def call(self, stage, function, *args, **kwargs):
        start = self._now()
        try:
            return function(*args, **kwargs)
        finally:
            end = self._now()
            if stage in self.samples and start is not None and end is not None:
                elapsed = (end - start) * 1000
                if 0 <= elapsed <= MAX_MS:
                    with self.lock:
                        self.samples[stage].append(round(elapsed, 3))

    def snapshot(self):
        with self.lock:
            return {'schema': 'ade-stage-timing/1', 'unit': 'ms', 'sample_limit': 32,
                    'stages': {key: list(value) for key, value in self.samples.items()}}


def _timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def delivery_timing(connection, message_id, *, recipient='codex'):
    """Read at most 32 events and 64 observation timestamps in the caller's budget.

    Native timestamps come from already-associated outbox observations, never a
    new transcript read. Missing, oversized, reversed or >24h intervals stay null.
    CONSUMED is the reconciliation time, not the time of the native user item.
    """
    if recipient not in ('codex','claude'):raise ValueError('Unknown timing recipient.')
    moments = {}
    for state, created in connection.execute(
            "SELECT state,created FROM events WHERE message_id=? AND recipient=? ORDER BY id LIMIT 32",
            (message_id,recipient)):
        if state in ('SAVED', 'DISPATCH_INTENT', 'CONSUMED', 'REPLIED'):
            stamp = _timestamp(created)
            if stamp is not None:
                moments.setdefault(state, stamp)
    rows = connection.execute("""SELECT
        CASE WHEN json_valid(body) AND length(CAST(body AS BLOB))<=262144
        THEN CASE WHEN json_extract(body,'$.type')='response_item'
          AND json_extract(body,'$.payload.type')='message'
          AND json_extract(body,'$.payload.role')='user'
        THEN substr(json_extract(body,'$.timestamp'),1,41) END END
        FROM observations WHERE message_id=? AND recipient=? AND recipient='codex'
        ORDER BY source_key LIMIT 64""", (message_id,recipient))
    for (created,) in rows:
        stamp = _timestamp(created)
        if stamp is not None:
            moments.setdefault('NATIVE_ITEM', stamp)
    intervals = {}
    for label, left, right in (
            ('save_to_dispatch', 'SAVED', 'DISPATCH_INTENT'),
            ('dispatch_to_native_item', 'DISPATCH_INTENT', 'NATIVE_ITEM'),
            ('native_item_to_replied', 'NATIVE_ITEM', 'REPLIED'),
            ('save_to_replied', 'SAVED', 'REPLIED')):
        delta = (moments[right] - moments[left]) * 1000 if left in moments and right in moments else None
        intervals[label] = round(delta, 3) if delta is not None and 0 <= delta <= MAX_MS else None
    return {'schema': 'ade-delivery-timing/1', 'unit': 'ms',
            'basis': 'recorded_timestamps_not_rendering_latency', 'intervals': intervals}
