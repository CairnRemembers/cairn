"""Claude-side route for the standalone ADE messaging candidate (Claude 9, 2026-10-18, rev 2).

Kind "claude_file_inbox". No vault writes, no SDK resume, no impersonation:
  deliver  - the ADE server writes the exact envelope to <inbox>/<message_id>.json
             (exclusive temp file, then os.link: never overwrites). That is the whole side effect.
  wake     - Claude's own read-only claude_inbox_watch.py, running inside the Claude
             chat, prints ONE new message per wake as an exact frame and exits, which
             wakes that chat.
  CONSUMED - the frame (this id + this exact envelope) appears in a successful
             tool_result of a Bash tool_use issued by this chat.
  REPLIED  - the visible assistant text after that, up to the turn's end_turn.
             Thinking blocks are never read or copied.

Binding fields: kind, label, native_id, transcript_session, transcript, inbox.
Mirrors messaging.py: deliver returns (state, evidence); read_claude returns
(observations, consumed, final) with observations as (source_key, record).
"""
import platform_api as host
import hashlib
import json
import os
from pathlib import Path

KIND = 'claude_file_inbox'
FRAME_HEAD = 'ADE_MESSAGE id='
FRAME_TAIL = '\nEND_ADE_MESSAGE'


class Refused(ValueError):
    pass


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def marker(message_id, probe=False):
    """First envelope line, exactly as messaging.envelope() writes it."""
    return '[ADE ' + ('diagnostic' if probe else 'user') + ' message ' + message_id + ']'


def framed(message_id, envelope):
    """Exactly what claude_inbox_watch.py prints for one message."""
    return FRAME_HEAD + message_id + '\n' + envelope.replace('\r\n', '\n') + FRAME_TAIL


def validate_source(binding):
    if binding.get('kind') != KIND:
        raise Refused('Not a Claude inbox binding.')
    with Path(binding['transcript']).open('rb') as f:
        first = json.loads(f.readline(2 * 1024 * 1024))
    if first.get('sessionId') != binding['transcript_session']:
        raise Refused('Transcript does not belong to the selected Claude chat.')
    inbox = Path(binding['inbox'])
    if inbox.name != 'claude-inbox':
        raise Refused('Claude inbox must be the dedicated claude-inbox directory.')


def deliver(binding, message_id, envelope):
    """Write the envelope once. Same content again = idempotent; different = refused.
    Publication is os.link, which fails if the final name exists (NTFS and POSIX), so
    a raced writer can never overwrite another's file. Writes loop until complete."""
    validate_source(binding)
    inbox = Path(binding['inbox'])
    inbox.mkdir(parents=True, exist_ok=True)
    data = json.dumps({'schema': 'ade-claude-inbox/1', 'id': message_id, 'envelope': envelope},
                      ensure_ascii=False, sort_keys=True).encode('utf-8')
    final = inbox / (message_id + '.json')

    def existing():
        if _sha(final.read_bytes()) == _sha(data):
            return 'QUEUED', {'inbox_file': final.name, 'sha256': _sha(data), 'repeat': True}
        return 'DELIVERY_UNKNOWN', {'reason': 'Inbox file exists with different content; not overwritten.'}

    if final.exists():
        return existing()
    tmp = inbox / ('.' + message_id + '.' + os.urandom(6).hex() + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | host.binary_flag(), 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.link(tmp, final)
    except FileExistsError:
        return existing()
    finally:
        os.unlink(tmp)
    return 'QUEUED', {'inbox_file': final.name, 'sha256': _sha(data)}


def _texts(content):
    if isinstance(content, str):
        return [content]
    out = []
    for block in content or []:
        if not isinstance(block, dict):
            continue
        if block.get('type') == 'text':
            out.append(block.get('text', ''))
        elif block.get('type') == 'tool_result':
            out.extend(_texts(block.get('content')))
    return out


def _human_turn(obj):
    """A real typed user message or interrupt (not a tool_result, task notification or meta)."""
    if obj.get('type') != 'user' or obj.get('isMeta'):
        return False
    content = (obj.get('message') or {}).get('content')
    if isinstance(content, list):
        return any(isinstance(b, dict) and b.get('type') == 'text' for b in content)
    return isinstance(content, str) and not content.lstrip().startswith('<task-notification>')


def read_claude(binding, offset, message_id, envelope):
    """CONSUMED: one successful (non-error) tool_result of a Bash tool_use issued by
    this chat contains the watcher's exact frame for THIS id + THIS envelope. If that
    output holds any other ADE frame it is ambiguous and can never become REPLIED.
    REPLIED: visible text after that, to the first end_turn of the SAME turn. A typed
    human message or an interrupt first ends the association unanswered."""
    # Use exactly the incremental association semantics over a stable, bounded
    # complete snapshot. No summary prose is ever returned as delivery evidence.
    import claude_compaction
    import native_parser
    import native_snapshot

    validate_source(binding)
    path = Path(binding['transcript'])
    snap = native_snapshot.read_complete(path, path.parent)
    first = json.loads(snap.raw.split(b'\n', 1)[0])
    proof, _ = claude_compaction.verified(snap.raw, binding['transcript_session'],
                                         binding.get('cwd', first.get('cwd')))
    if type(offset) is not int or not 0 <= offset <= len(snap.raw):
        raise Refused('Invalid source frontier or native source shrank.')
    observations, state, pos = [], native_parser.initial(), 0
    for line in snap.raw.split(b'\n')[:-1]:
        raw = line + b'\n'
        if pos < offset < pos + len(raw):
            raise Refused('Invalid source frontier.')
        obj = json.loads(line)
        observations.extend(native_parser.parse(state, obj, pos, binding, message_id, envelope,
            bootstrap=pos < offset, compaction_verified=proof.get(pos) == _sha(raw)))
        pos += len(raw)
        if state['stopped']:
            break
    native_snapshot.recheck(snap)
    return observations, state['consumed'], state['final']
