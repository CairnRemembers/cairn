"""Copy-only publication boundary. No scheduler, transport, or live startup."""
import json
import math
import threading
import time


class SnapshotUnavailable(ValueError):
    pass


class SnapshotBoundary:
    def __init__(self, *, max_bytes=262144, max_age=15.0, clock=time.monotonic):
        if type(max_bytes) is not int or not 1 <= max_bytes <= 1048576:
            raise ValueError('Invalid snapshot size limit')
        if not isinstance(max_age, (int, float)) or not math.isfinite(max_age) or not 0 < max_age <= 60:
            raise ValueError('Invalid snapshot freshness limit')
        self.max_bytes, self.max_age, self.clock = max_bytes, max_age, clock
        self._cycle = threading.Lock()
        self._publication = threading.Lock()
        self._raw = None
        self._at = None

    def refresh(self, collect, *, admit, retain_on=None):
        """Explicit maintenance caller only. Admission is not itself authorization.

        The integration must supply the real current maintenance admission proof.
        Collection is still responsible for its own bounded work and write gates.
        This boundary limits publication, not the collector's allocations or SQL.
        """
        if not self._cycle.acquire(blocking=False):
            raise SnapshotUnavailable('Maintenance is already running.')
        try:
            if admit() is not True:
                raise SnapshotUnavailable('Maintenance is not admitted.')
            value = collect()
            if not isinstance(value, dict) or value.get('schema') != 'ade-messages/1':
                raise SnapshotUnavailable('Invalid message snapshot.')
            raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
            if len(raw) > self.max_bytes:
                raise SnapshotUnavailable('Message snapshot exceeds the publication limit.')
            if admit() is not True:
                raise SnapshotUnavailable('Maintenance admission changed.')
            now = self.clock()
            if not math.isfinite(now):
                raise SnapshotUnavailable('Snapshot clock unavailable.')
            with self._publication:
                self._raw, self._at = raw, now
        except BaseException as exc:
            if retain_on is None or retain_on(exc) is not True:
                with self._publication:
                    self._raw, self._at = None, None
            raise
        finally:
            self._cycle.release()

    def read(self):
        """Serve only a detached, fresh publication; never refresh on a GET."""
        with self._publication:
            raw, at = self._raw, self._at
        now = self.clock()
        if raw is None or not math.isfinite(now) or not 0 <= now - at < self.max_age:
            raise SnapshotUnavailable('Message status is unavailable. Last displayed messages are retained.')
        return json.loads(raw)

    def invalidate(self):
        with self._publication:
            self._raw, self._at = None, None
