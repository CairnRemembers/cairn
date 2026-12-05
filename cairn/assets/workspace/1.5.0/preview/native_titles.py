"""Verified native chat titles for the ADE roster (Claude 9, 2026-10-18).

Titles are read from each provider's own local record, never parsed from a
Cairn note's FROM header:
  Claude Code desktop: the transcript's last {"type":"custom-title"} row whose
                       sessionId matches the bound transcript session.
  Codex:               ~/.codex/session_index.jsonl, last row for the thread id
                       (field "thread_name").
Both return {"title", "source", "verified"}; "verified" is False with title
None when no matching record exists. Read-only; bounded reads.
"""
import json
from pathlib import Path

MAX_LINE = 2 * 1024 * 1024
TAIL_BYTES = 8 * 1024 * 1024


def _rows(path, tail=None):
    with Path(path).open('rb') as f:
        if tail:
            f.seek(0, 2)
            start = max(0, f.tell() - tail)
            f.seek(start)
            if start:
                f.readline(MAX_LINE)            # drop the partial first line
        while True:
            raw = f.readline(MAX_LINE)
            if not raw:
                return
            if not raw.endswith(b'\n'):
                return                          # never trust a line still being written
            try:
                yield json.loads(raw)
            except ValueError:
                continue


def claude_title(transcript, session_id):
    title = None
    for row in _rows(transcript, tail=TAIL_BYTES):
        if row.get('type') == 'custom-title' and row.get('sessionId') == session_id:
            t = row.get('customTitle')
            if isinstance(t, str) and t.strip():
                title = t.strip()
    return {'title': title, 'source': 'claude_transcript_custom_title', 'verified': title is not None}


def codex_title(index_path, thread_id):
    title = None
    for row in _rows(index_path, tail=TAIL_BYTES):
        if row.get('id') == thread_id:
            t = row.get('thread_name')
            if isinstance(t, str) and t.strip():
                title = t.strip()
    return {'title': title, 'source': 'codex_session_index', 'verified': title is not None}


def title_for(binding, codex_index=None):
    """Binding as in messaging-config.json members."""
    try:
        if binding.get('kind') == 'claude_file_inbox':
            return claude_title(binding['transcript'], binding['transcript_session'])
        if binding.get('kind') == 'codex_queue':
            index = codex_index or (Path.home() / '.codex' / 'session_index.jsonl')
            return codex_title(index, binding['native_id'])
    except (OSError,ValueError):
        pass
    return {'title': None, 'source': 'none', 'verified': False}
