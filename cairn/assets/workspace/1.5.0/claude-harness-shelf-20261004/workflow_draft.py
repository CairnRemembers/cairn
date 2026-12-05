"""workflow_draft.py: validate and present a proposed workflow draft (schema cairn-workflow-draft/0). Claude lane.

A draft turns someone's existing work (a checklist, SOP, prior chat or prior run) into a proposed Harness Library
manifest: steps, roles, context, review points and limits, where every proposed element cites the source lines it came
from. The source is DATA only: it never grants tools or credentials and nothing here executes it.

This module only validates and normalizes a draft. The bundled example (example-draft.json) is hand-written; no import,
model call or run exists yet. Those are later, separately approved steps.
"""
import json
from pathlib import Path
import re

SCHEMA = 'cairn-workflow-draft/0'
SOURCE_KINDS = ('checklist', 'sop', 'prior_chat', 'prior_run')
MEMBER_KEY_RE = re.compile(r'^(claude|codex|specs):[a-z0-9][a-z0-9-]{0,31}:[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
ID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,39}$')
MAX_BYTES = 262144
MAX_LINES = 400
TOP = {'schema', 'example', 'title', 'source', 'proposed', 'open_questions', 'assignments', 'status'}
FORBIDDEN = {'run', 'execute', 'command', 'commands', 'credentials', 'token', 'api_key', 'permissions_grant'}


class DraftError(ValueError):
    pass


def _str(v, field, lo=1, hi=2000):
    if not isinstance(v, str) or not lo <= len(v) <= hi:
        raise DraftError(f'{field} must be text of {lo}-{hi} characters')
    return v


def _cites(v, n, field):
    if not isinstance(v, list) or not v:
        raise DraftError(f'{field} must cite at least one source line range')
    out = []
    for c in v:
        if (not isinstance(c, list) or len(c) != 2 or not all(isinstance(x, int) and not isinstance(x, bool) for x in c)
                or not 1 <= c[0] <= c[1] <= n):
            raise DraftError(f'{field} cites {c!r}, which is not a range within source lines 1-{n}')
        out.append([c[0], c[1]])
    return out


def _scan_forbidden(obj, path='draft'):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in FORBIDDEN:
                raise DraftError(f'{path}.{k}: drafts are data and cannot carry execution or credential fields')
            _scan_forbidden(v, f'{path}.{k}')
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _scan_forbidden(v, f'{path}[{i}]')


def validate(d):
    """Return a normalized draft or raise DraftError with the first problem found."""
    if not isinstance(d, dict) or set(d) != TOP:
        raise DraftError('draft keys must be exactly ' + ', '.join(sorted(TOP)))
    if d['schema'] != SCHEMA:
        raise DraftError('wrong schema')
    if d['example'] is not True and d['example'] is not False:
        raise DraftError('example must be true or false')
    if d['status'] != 'DRAFT':
        raise DraftError('a workflow draft can only be DRAFT; status is earned later from evidence')
    _scan_forbidden(d)
    _str(d['title'], 'title', 1, 120)
    s = d['source']
    if not isinstance(s, dict) or set(s) != {'title', 'kind', 'date', 'lines'}:
        raise DraftError('source must be {title, kind, date, lines}')
    _str(s['title'], 'source.title', 1, 120)
    if s['kind'] not in SOURCE_KINDS:
        raise DraftError('source.kind must be one of ' + ', '.join(SOURCE_KINDS))
    _str(s['date'], 'source.date', 4, 40)
    if not isinstance(s['lines'], list) or not 1 <= len(s['lines']) <= MAX_LINES:
        raise DraftError(f'source.lines must hold 1-{MAX_LINES} lines')
    for i, line in enumerate(s['lines']):
        _str(line, f'source.lines[{i}]', 0, 2000)
    n = len(s['lines'])

    p = d['proposed']
    if not isinstance(p, dict) or set(p) != {'goal_contract', 'roles', 'steps', 'control_envelope', 'return_contract'}:
        raise DraftError('proposed must be {goal_contract, roles, steps, control_envelope, return_contract}')
    g = p['goal_contract']
    if not isinstance(g, dict) or set(g) != {'objective', 'deliverables', 'stop_criteria', 'cites'}:
        raise DraftError('goal_contract must be {objective, deliverables, stop_criteria, cites}')
    _str(g['objective'], 'goal_contract.objective', 1, 400)
    for k in ('deliverables', 'stop_criteria'):
        if not isinstance(g[k], list) or not g[k]:
            raise DraftError(f'goal_contract.{k} must be a non-empty list')
        for i, x in enumerate(g[k]):
            _str(x, f'goal_contract.{k}[{i}]', 1, 400)
    _cites(g['cites'], n, 'goal_contract.cites')

    roles = {}
    if not isinstance(p['roles'], list) or not 1 <= len(p['roles']) <= 8:
        raise DraftError('proposed.roles must list 1-8 roles')
    for r in p['roles']:
        if not isinstance(r, dict) or set(r) != {'id', 'purpose', 'cites'}:
            raise DraftError('each role must be {id, purpose, cites}')
        if not isinstance(r['id'], str) or not ID_RE.match(r['id']) or r['id'] in roles:
            raise DraftError(f'role id {r.get("id")!r} is invalid or repeated')
        _str(r['purpose'], f'roles.{r["id"]}.purpose', 1, 300)
        _cites(r['cites'], n, f'roles.{r["id"]}.cites')
        roles[r['id']] = r

    steps = {}
    if not isinstance(p['steps'], list) or not 1 <= len(p['steps']) <= 40:
        raise DraftError('proposed.steps must list 1-40 steps')
    for st in p['steps']:
        keys = {'id', 'text', 'role', 'needs', 'depends_on', 'context_refs', 'review_point', 'cites'}
        if not isinstance(st, dict) or set(st) != keys:
            raise DraftError('each step must be {' + ', '.join(sorted(keys)) + '}')
        sid = st['id']
        if not isinstance(sid, str) or not ID_RE.match(sid) or sid in steps:
            raise DraftError(f'step id {sid!r} is invalid or repeated')
        _str(st['text'], f'steps.{sid}.text', 1, 400)
        if st['role'] not in roles:
            raise DraftError(f'steps.{sid}.role {st["role"]!r} is not a proposed role')
        for k in ('needs', 'depends_on', 'context_refs'):
            if not isinstance(st[k], list) or not all(isinstance(x, str) and x for x in st[k]):
                raise DraftError(f'steps.{sid}.{k} must be a list of text')
        if st['review_point'] is not True and st['review_point'] is not False:
            raise DraftError(f'steps.{sid}.review_point must be true or false')
        _cites(st['cites'], n, f'steps.{sid}.cites')
        steps[sid] = st
    for sid, st in steps.items():
        for dep in st['depends_on']:
            if dep not in steps:
                raise DraftError(f'steps.{sid} depends on unknown step {dep!r}')
    state = {}

    def visit(sid):
        if state.get(sid) == 1:
            raise DraftError(f'step dependencies form a cycle at {sid!r}')
        if state.get(sid) == 2:
            return
        state[sid] = 1
        for dep in steps[sid]['depends_on']:
            visit(dep)
        state[sid] = 2
    for sid in steps:
        visit(sid)

    for k in ('control_envelope', 'return_contract'):
        v = p[k]
        if not isinstance(v, dict) or 'cites' not in v or len(v) < 2:
            raise DraftError(f'{k} must be an object with at least one field and cites')
        for f, x in v.items():
            if f != 'cites':
                _str(x, f'{k}.{f}', 1, 400)
        _cites(v['cites'], n, f'{k}.cites')

    q = d['open_questions']
    if not isinstance(q, list):
        raise DraftError('open_questions must be a list')
    for i, x in enumerate(q):
        if not isinstance(x, dict) or set(x) != {'text', 'cites'}:
            raise DraftError(f'open_questions[{i}] must be {{text, cites}}')
        _str(x['text'], f'open_questions[{i}].text', 1, 400)
        _cites(x['cites'], n, f'open_questions[{i}].cites')

    a = d['assignments']
    if not isinstance(a, dict) or set(a) != set(roles):
        raise DraftError('assignments must name every proposed role exactly once')
    for rid, v in a.items():
        if v == 'open':
            continue
        if not isinstance(v, dict) or set(v) != {'member_key'} or not isinstance(v['member_key'], str) \
                or not MEMBER_KEY_RE.match(v['member_key']):
            raise DraftError(f'assignments.{rid} must be "open" or {{member_key: provider:namespace:session}}')
    used = {st['role'] for st in steps.values()}
    unused = sorted(set(roles) - used)
    return dict(d, derived=dict(source_line_count=n, step_order=_order(steps), unused_roles=unused,
                                review_points=[s for s, st in steps.items() if st['review_point']],
                                open_roles=sorted(r for r, v in a.items() if v == 'open')))


def _order(steps):
    done, out = set(), []
    while len(out) < len(steps):
        before = len(out)
        for sid, st in steps.items():
            if sid not in done and all(dep in done for dep in st['depends_on']):
                done.add(sid)
                out.append(sid)
        if len(out) == before:
            raise DraftError('could not order the steps')
    return out


def load_draft(path):
    path = Path(path)
    raw = path.read_bytes()
    if len(raw) > MAX_BYTES:
        raise DraftError('draft is larger than the read bound')
    try:
        d = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise DraftError(f'draft is not valid JSON: {exc}') from None
    return validate(d)


if __name__ == '__main__':
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else Path(__file__).with_name('example-draft.json')
    print(json.dumps(load_draft(target), indent=1, ensure_ascii=False))
