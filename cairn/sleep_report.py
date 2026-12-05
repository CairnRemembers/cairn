"""Local per-run Sleep outcomes; no vault writes, network or scheduler changes."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
import uuid


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _error(exc):
    return dict(type=type(exc).__name__, message=str(exc),
                sqlite_errorname=getattr(exc, "sqlite_errorname", None),
                sqlite_errorcode=getattr(exc, "sqlite_errorcode", None))


class SleepReport:
    def __init__(self, root: Path, *, dry_run: bool):
        self.directory = root / "sleep-runs"
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ") + "-" + uuid.uuid4().hex
        self.path = self.directory / (run_id + ".json")
        self.data = dict(schema_version=1, run_id=run_id, pid=os.getpid(),
                         started_at=_utc(), completed_at=None, status="running",
                         dry_run=dry_run, stages=[])
        self.save()

    def save(self):
        # An interrupted run leaves either its last complete JSON or a .tmp;
        # it cannot replace a successful run's distinct receipt with a fragment.
        tmp = self.path.with_suffix(".tmp")
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with tmp.open("w", encoding="utf-8") as stream:
                json.dump(self.data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            # At most 0.75 seconds of retry delay per publication. Windows
            # readers can briefly hold a handle without sharing deletion.
            for attempt in range(4):
                try:
                    os.replace(tmp, self.path)
                    break
                except OSError:
                    if attempt == 3:
                        raise
                    time.sleep(0.25)
        except Exception as exc:
            self.data["persistence_error"] = _error(exc)
            print(f"  report: could not save {self.path}: {exc}")
            return False
        return True

    @contextmanager
    def stage(self, name, conn=None):
        row = dict(name=name, status="running", started_at=_utc())
        self.data["stages"].append(row)
        self.save()
        started = time.monotonic()
        try:
            yield row
        except BaseException as exc:
            row.update(status="failed" if isinstance(exc, Exception) else "interrupted",
                       error=_error(exc))
            if conn is not None and conn.in_transaction:
                try:
                    conn.rollback()
                    row["transaction_cleanup"] = "rolled_back"
                except Exception as cleanup:
                    row["cleanup_error"] = _error(cleanup)
                    raise  # never continue on a connection we could not reset
            print(f"  {name}: error — {exc}")
            if not isinstance(exc, Exception):
                raise
        else:
            if row["status"] == "running":
                row["status"] = "ok"
        finally:
            row.update(completed_at=_utc(), elapsed_ms=int((time.monotonic()-started)*1000))
            self.save()  # recording failure must not prevent maintenance

    def finish(self):
        stages = self.data["stages"]
        failed = (not stages or "persistence_error" in self.data
                  or any(s["status"] not in ("ok", "skipped") for s in stages))
        self.data.update(status="failed" if failed else "ok", completed_at=_utc())
        self.save()
        # A first publication failure at finish must also make the command fail.
        if "persistence_error" in self.data:
            self.data["status"] = "failed"
            failed = True
        return 1 if failed else 0
