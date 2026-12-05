"""harness_shelf.py: read-only view of the Harness Library shelf (schema cairn-harness-shelf/0). Claude lane.

Source: an explicitly supplied absolute Harness Library root; absent means OFF. Its harness_lib.py is loaded by
exact pinned bytes, and its validate(), earned_status() and LADDER decide everything, so the rules exist in one place.
Status shown is always the EARNED status, recomputed from evidence; the status a manifest claims is reported beside it.

Read-only, standard library only, no model calls, no network. Nothing is written. harness_lib's render/save are never
called. A malformed manifest becomes an entry in `errors`, never a crash.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import types

SCHEMA = 'cairn-harness-shelf/0'
DEFAULT_ROOT = None  # rc1f: no implicit live Harness Library access.
LIB_SHA256 = '646a4c74a97d5a9ded98585501b021e1cd1987a5bd1f2d2adcf6abce0e3ddc41'
MAX_MANIFEST_BYTES = 262144
MAX_MANIFESTS = 200
CONTRACT = ('goal_contract', 'roles', 'capabilities', 'context_policy', 'collaboration_graph', 'control_envelope',
            'return_contract')
PASSTHROUGH = ('reuse', 'drafts_not_proven', 'caveats', 'reference_doc', 'cairn_nodes', 'supersedes', 'superseded_by')
EVIDENCE_KEYS = ('date', 'marker', 'verdict', 'kind', 'claim', 'node_ids')


def _iso(t):
    return t.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def load_lib(root, want=LIB_SHA256):
    """Execute harness_lib.py only if its bytes match the pin. Raises ValueError otherwise."""
    path = Path(root) / 'harness_lib.py'
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != want:
        raise ValueError('harness_lib.py changed; refusing to load unpinned rules')
    mod = types.ModuleType('pinned_harness_lib')
    mod.__file__ = str(path)
    exec(compile(data, str(path), 'exec'), mod.__dict__)
    return mod


def _counts(evidence):
    v = [e.get('verdict') for e in evidence if isinstance(e, dict)]
    live = [e for e in evidence if isinstance(e, dict) and e.get('verdict') == 'PASS' and e.get('kind') == 'live']
    return {'pass': v.count('PASS'), 'live_pass': len(live), 'fail': v.count('FAIL'), 'falsified': v.count('FALSIFIED'),
            'partial': v.count('PARTIAL')}


class ShelfReader:
    def __init__(self, root=None, lib_sha256=LIB_SHA256, now=None):
        if root is not None and (not isinstance(root, (str, Path)) or not str(root).strip()
                                 or not Path(root).is_absolute()):
            raise ValueError('Harness Library root must be an explicit absolute path')
        self.root = Path(root) if root is not None else None
        self.lib_sha256 = lib_sha256
        self.now = now

    def read(self):
        if self.root is None:
            raise RuntimeError('Harness Library is not configured')
        now = self.now() if callable(self.now) else datetime.now(timezone.utc)
        lib = load_lib(self.root, self.lib_sha256)
        shelf = self.root / 'harnesses'
        entries, errors = [], []
        files = sorted(shelf.glob('*.json'))
        if len(files) > MAX_MANIFESTS:
            errors.append(dict(file=None, reason=f'{len(files)} manifests; only the first {MAX_MANIFESTS} are shown'))
            files = files[:MAX_MANIFESTS]
        seen = {}
        for f in files:
            try:
                raw = f.read_bytes()
                if len(raw) > MAX_MANIFEST_BYTES:
                    raise ValueError('manifest is larger than the read bound')
                h = json.loads(raw.decode('utf-8'))
                if not isinstance(h, dict):
                    raise ValueError('manifest is not an object')
                if not isinstance(h.get('evidence', []), list):
                    raise ValueError('evidence is not a list')
                if not all(isinstance(e, dict) for e in h.get('evidence', [])):
                    raise ValueError('an evidence item is not an object')
                hid = h.get('id')
                if not isinstance(hid, str) or not hid:
                    raise ValueError('manifest has no id')
                if hid in seen:
                    raise ValueError(f'duplicate id {hid!r} (also in {seen[hid]})')
                problems = lib.validate(h)
                earned = lib.earned_status(h)
            except (OSError, UnicodeDecodeError, ValueError, TypeError, AttributeError) as exc:
                errors.append(dict(file=f.name, reason=str(exc)[:200]))
                continue
            seen[hid] = f.name
            claimed = h.get('status')
            entry = dict(
                id=hid, name=h.get('name'), version=h.get('version'), summary=h.get('summary'),
                rung=h.get('rung'), rung_n=lib.RUNG.get(h.get('rung')) if isinstance(h.get('rung'), str) else None,
                status=earned, claimed_status=claimed, drift=claimed != earned, problems=list(problems),
                contract={k: h.get(k) for k in CONTRACT},
                evidence=[{k: e.get(k) for k in EVIDENCE_KEYS} for e in h.get('evidence', [])],
                evidence_counts=_counts(h.get('evidence', [])),
                file=f.name, digest=hashlib.sha256(raw).hexdigest())
            entry.update({k: h.get(k) for k in PASSTHROUGH})
            entries.append(entry)
        entries.sort(key=lambda e: (-(e['rung_n'] if isinstance(e['rung_n'], int) else -1), e['id']))
        return dict(schema=SCHEMA, read_only=True, checked_at=_iso(now),
                    source=dict(root=str(self.root), lib_sha256=self.lib_sha256, manifest_count=len(files)),
                    statuses=list(lib.STATUSES),
                    ladder=[dict(n=n, rung=name, meaning=meaning) for n, name, meaning in lib.LADDER],
                    entries=entries, errors=errors)


if __name__ == '__main__':
    print(json.dumps(ShelfReader().read(), indent=1, ensure_ascii=False))
