"""Read-only attribution supplements. Native user role is not human identity."""
import hashlib
import json
import sqlite3

TABLE = 'binding_attribution_supplement'

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()

def exists(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone() is not None

def validated(conn, binding):
    """Return a consistent supplement, None when absent, or raise on conflict."""
    if not exists(conn):
        return None
    row = conn.execute('SELECT * FROM binding_attribution_supplement WHERE session=? AND id_namespace=? AND msg_id=?',
                       tuple(binding[k] for k in ('session', 'id_namespace', 'msg_id'))).fetchone()
    if row is None:
        return None
    row = dict(row)
    if binding['source_speaker'] is not None or binding['provenance'] is not None:
        raise ValueError('supplement_requires_null_base_labels')
    for key in ('node_id', 'turn_id', 'redactor_sha256', 'text_repr_sha256'):
        if row[key] != binding[key]:
            raise ValueError('supplement_binding_mismatch')
    if row['base_binding_sha256'] != digest(dict(binding)):
        raise ValueError('supplement_base_changed')
    if row['source_speaker'] != binding['speaker']:
        raise ValueError('supplement_role_changed')
    expected = ('source_agent' if row['source_speaker'] == 'agent' else
                'user_role_unverified/classifier-v1-' + row['classifier_sha256'])
    if row['source_speaker'] not in ('user', 'agent') or row['provenance'] != expected:
        raise ValueError('supplement_label_invalid')
    for key in ('classifier_sha256', 'manifest_sha256', 'evidence_snapshot_sha256'):
        if len(row[key]) != 64 or any(c not in '0123456789abcdef' for c in row[key]):
            raise ValueError('supplement_digest_invalid')
    return row

def annotations(conn, ids):
    ids = tuple(dict.fromkeys(ids))
    out = {}
    for node_id in dict.fromkeys(ids):
        try:
            node = conn.execute('SELECT tags FROM nodes WHERE id=?', (node_id,)).fetchone()
            tags = json.loads(node['tags']) if node and node['tags'] else []
            if type(tags) is list and 'user-role-unverified' in tags:
                out[node_id] = ('Recorded user role does not verify human authorship; '
                                'the input may come from a person, another agent, or the runtime.')
        except (ValueError, KeyError, IndexError, TypeError, sqlite3.Error):
            pass
        try:
            b = conn.execute('SELECT * FROM turn_bindings WHERE node_id=?', (node_id,)).fetchone()
        except sqlite3.Error:
            # An optional or incomplete capture schema is not a reason to
            # break ordinary recall or infer labels for unrelated sources.
            continue
        if b is None:
            continue
        try:
            row = validated(conn, b)
        except (ValueError, KeyError, IndexError, TypeError, sqlite3.Error):
            out[node_id] = 'Attribution supplement inconsistent; source identity is unverified.'
            continue
        # Older capture schemas may lack source_speaker; role is never identity.
        source_role = b['source_speaker'] if 'source_speaker' in b.keys() else None
        recorded_role = b['speaker'] if 'speaker' in b.keys() else None
        if row is None and (source_role == 'user' or
                            (source_role is None and recorded_role == 'user')):
            out[node_id] = ('Recorded user role does not verify human authorship; '
                            'the input may come from a person, another agent, or the runtime.')
        if row:
            caveat = '; user role does not verify human authorship' if row['source_speaker'] == 'user' else ''
            out[node_id] = (f"Attribution supplement: source_role={row['source_speaker']}; "
                            f"provenance={row['provenance']}; manifest={row['manifest_sha256']}{caveat}.")
    # Compose after all supplement branches, including missing-schema paths.
    # Tags identify a mixed source; they do NOT authenticate individual spans.
    for node_id in ids:
        try:
            node = conn.execute('SELECT tags FROM nodes WHERE id=?', (node_id,)).fetchone()
            tags = json.loads(node['tags']) if node and node['tags'] else []
            if type(tags) is list and any(isinstance(t, str) and
                    t.startswith('app-reminder:') for t in tags):
                caveat = ('App-reminder markup is present in this preserved source text; '
                          'do not attribute the reminder content to the human speaker. '
                          'Individual span authorship is not verified.')
                out[node_id] = (out[node_id] + ' ' if node_id in out else '') + caveat
        except (ValueError, KeyError, IndexError, TypeError, sqlite3.Error):
            pass
    return out
