"""Standalone native-chat doorbells. Stdlib only; no Workspace turn routing.

The receiver only reads the vault. Its cursor is an explicit acknowledgement
from the caller, never a receipt written before the agent reads the notes.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time

from .vault import Vault

UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
CHAT_ID = re.compile(r"(?:local_)?" + UUID, re.I)
ID_TOKEN = re.compile(r"(?<![\w-])(?:local_)?" + UUID + r"(?![\w-])", re.I)
NODE_ID = re.compile(r"[0-9a-f]{12}(?:[0-9a-f]{20})?", re.I)
KINDS = frozenset(('open_item', 'decision', 'insight', 'warning', 'resolved',
                   'procedure', 'question', 'idea', 'hypothesis'))
HEADERS = frozenset(('WORK', 'FROM', 'TO', 'REPLY_TO', 'NOTIFY', 'RETURN_REQUIRED'))
REQUIRED = frozenset(('WORK', 'FROM', 'TO', 'NOTIFY'))


def identities(value):
    """CLI identities are full native IDs, not labels or ambiguous prefixes."""
    parts = value.split(',')
    if not parts or any(not CHAT_ID.fullmatch(p.strip()) for p in parts):
        raise argparse.ArgumentTypeError('use comma-separated full chat UUIDs (local_ prefix allowed)')
    return frozenset(p.strip().lower() for p in parts)


def cursor(value):
    if value == 'now':
        return value
    if not re.fullmatch(r'0|[1-9][0-9]{0,18}', value) or int(value) > 2**63 - 1:
        raise argparse.ArgumentTypeError('use now or a nonnegative SQLite rowid')
    return int(value)


def parse_header(text):
    """Only an initial, bounded header is eligible; quoted/body headers are not."""
    if not isinstance(text, str) or not text.startswith('WORK:'):
        return None
    fields = {}
    for line in text[:8193].splitlines():
        if line == '---':
            if not REQUIRED <= fields.keys():
                raise ValueError('missing required header')
            if any(not fields[k] for k in REQUIRED):
                raise ValueError('empty required header')
            if fields['NOTIFY'] not in ('YES', 'NO'):
                raise ValueError('NOTIFY must be YES or NO')
            if fields.get('RETURN_REQUIRED', 'NO') not in ('YES', 'NO'):
                raise ValueError('RETURN_REQUIRED must be YES or NO')
            if fields.get('REPLY_TO') and not NODE_ID.fullmatch(fields['REPLY_TO']):
                raise ValueError('REPLY_TO must be a node ID')
            for key in ('FROM', 'TO'):
                if '[REDACTED' in fields[key]:
                    raise ValueError('redacted routing identity; supply full native IDs again')
                fields[key] = frozenset(m.group().lower() for m in ID_TOKEN.finditer(fields[key]))
                if not fields[key]:
                    raise ValueError('FROM and TO need full native IDs')
            return fields
        key, sep, value = line.partition(':')
        if not sep or key not in HEADERS or key in fields:
            raise ValueError('unknown, malformed or duplicate header')
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError('control character in header')
        fields[key] = value.strip()
    raise ValueError('missing header terminator or oversized header')


def eligible(row, me, senders, work=None):
    if (row['kind'] not in KINDS or row['agent_role'] != 'worker'
            or row['status'] != 'active'
            or (row['session'] or '').startswith(('consolidation-', 'distill-'))):
        return False
    fields = parse_header(row['query'] or '')
    return bool(fields and fields['NOTIFY'] == 'YES'
                and fields['TO'] & me and fields['FROM'] & senders
                and not fields['FROM'] & me
                and (work is None or fields['WORK'] == work))


def scan(conn, after, me, senders, work=None, *, warn=lambda message: None):
    """One bounded batch. Cursor includes skipped rows, but is not persisted."""
    rows = conn.execute('SELECT rowid AS cursor,id,kind,agent_role,status,session,query '
                        'FROM nodes WHERE rowid>? ORDER BY rowid LIMIT 256', (after,)).fetchall()
    found, seen = [], set()
    for row in rows:
        try:
            hit = eligible(row, me, senders, work)
        except ValueError as exc:
            warn(f"ignored note {row['id']}: {exc}")
            hit = False
        if hit and row['id'] not in seen:
            found.append(row['id'])
            seen.add(row['id'])
    return found, rows[-1]['cursor'] if rows else after, len(rows) == 256


def wait(args, *, output=None, errors=None, sleep=time.sleep):
    output, errors = output or sys.stdout, errors or sys.stderr
    # Vault(read_only=True) uses mode=ro and query_only; missing DBs fail closed.
    vault = Vault(args.db, read_only=True)
    try:
        conn = vault.conn
        latest = conn.execute('SELECT COALESCE(MAX(rowid),0) FROM nodes').fetchone()[0]
        after = latest if args.after == 'now' else args.after
        if after > latest:
            raise ValueError('cursor is ahead of this vault; verify the vault/cursor pair')
        identity = (vault.db_path.stat().st_dev, vault.db_path.stat().st_ino)
        print('READY ' + json.dumps({'after': after, 'me': sorted(args.me),
              'from': sorted(args.senders), 'work': args.work}), file=output, flush=True)
        retries = 0
        while True:
            current = vault.db_path.stat()
            if (current.st_dev, current.st_ino) != identity:
                raise ValueError('vault file replaced; verify the vault/cursor pair')
            try:
                nodes, next_cursor, more = scan(conn, after, args.me, args.senders, args.work,
                    warn=lambda m: print('cairn peer: ' + m, file=errors, flush=True))
                retries = 0
            except sqlite3.OperationalError as exc:
                if 'locked' not in str(exc).lower() and 'busy' not in str(exc).lower():
                    raise
                retries += 1
                if retries >= 3:
                    raise
                sleep(1)
                continue
            if nodes:
                for node in nodes:
                    print('DOORBELL ' + node, file=output)
                print('LAST_ROWID=' + str(next_cursor), file=output, flush=True)
                return
            after = next_cursor
            if not more:
                sleep(3)  # Local background I/O only, never scheduled model turns.
    finally:
        vault.conn.close()


def resolve_codex(*, which=shutil.which, environ=None):
    environ = os.environ if environ is None else environ
    located = which('codex')
    if located:
        path = Path(located)
        # On Windows a cmd/bat wrapper invokes a shell. Use the actual executable.
        if path.is_file() and (os.name != 'nt' or path.suffix.lower() == '.exe'):
            return path.resolve()
    local = environ.get('LOCALAPPDATA')
    candidates = []
    if local:
        for path in (Path(local) / 'OpenAI/Codex/bin').glob('*/codex.exe'):
            if path.is_file():
                candidates.append(path)
    if not candidates:
        raise ValueError('Codex executable not found; open/update Codex yourself and retry')
    return max(candidates, key=lambda p: (p.stat().st_mtime_ns, str(p))).resolve()


def ring_codex(thread, node, *, run=subprocess.run, resolve=resolve_codex, output=None):
    if not re.fullmatch(UUID, thread, re.I) or not NODE_ID.fullmatch(node):
        raise ValueError('ring-codex requires a full thread UUID and a 12- or 32-hex node ID')
    exe = str(resolve())
    options = dict(capture_output=True, text=True, encoding='utf-8', errors='replace',
                   timeout=30, shell=False)
    probe = run([exe, 'queue', '--help'], **options)
    if probe.returncode:
        raise ValueError('this Codex has no usable queue command')
    message = 'Cairn doorbell: read node ' + node.lower() + ' in full with cairn_read.'
    result = run([exe, 'queue', '--thread', thread.lower(), '--message', message], **options)
    if result.returncode:
        raise ValueError('Codex queue failed (exit ' + str(result.returncode) + '); delivery unconfirmed')
    print('queued (not read): ' + node.lower(), file=output or sys.stdout)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='cairn peer', description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    receiver = commands.add_parser('wait', help='one-shot receiver for a native background task')
    receiver.add_argument('--me', required=True, type=identities)
    receiver.add_argument('--from', required=True, dest='senders', type=identities)
    receiver.add_argument('--work', help='optional exact WORK filter (shown in READY)')
    receiver.add_argument('--after', required=True, type=cursor)
    receiver.add_argument('--db', type=Path, help='explicit vault path; default ~/.cairn/cairn.db')
    ring = commands.add_parser('ring-codex', help='queue a note pointer to an existing Codex chat')
    ring.add_argument('--thread', required=True)
    ring.add_argument('--node', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'wait':
            if args.me & args.senders:
                raise ValueError('--me and --from must not overlap')
            wait(args)
        else:
            ring_codex(args.thread, args.node)
    except KeyboardInterrupt:
        print('cairn peer: stopped; no cursor was acknowledged', file=sys.stderr)
        return 130
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print('cairn peer: ' + str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
