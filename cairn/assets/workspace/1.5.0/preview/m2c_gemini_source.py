"""Provider metadata and transcript identity, with no provider database writes.

Only an explicitly enrolled native-to-workspace mapping admits discovery.
Metadata is deserialized into memory under a whole-file shared lock and a
replacement-denying handle. Sidecars are unavailable, never recovered. A checkpointed WAL-mode
header is changed only in the private memory copy so SQLite can deserialize it.
"""
from contextlib import contextmanager, closing, nullcontext
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sqlite3
import time

import platform_api as host
import gemini_adapter
from m2c_admission import need, identifier, protected_title

MAX_DATABASE = 16 << 20
MAX_RECORDS = 4096
MAX_CHUNKS = 8192


def nanoseconds(value):
    """Provider datetime -> epoch integer, preserving all nine fractional digits."""
    need(type(value) is str, 'Gemini metadata timestamp is unavailable.')
    match = re.fullmatch(r'(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?(Z|[+-]\d\d:\d\d)', value)
    need(match is not None, 'Unsupported Gemini metadata timestamp.')
    base = datetime.fromisoformat(match[1]+'T'+match[2]+match[4].replace('Z','+00:00'))
    delta = base.astimezone(timezone.utc)-datetime(1970,1,1,tzinfo=timezone.utc)
    return (delta.days*86400+delta.seconds)*1000000000+int((match[3] or '').ljust(9,'0'))


def no_sidecars(path):
    for suffix in ('-wal','-shm','-journal'):
        need(not Path(str(path)+suffix).exists(), 'Gemini metadata has a live or recovery sidecar.')


@contextmanager
def metadata(enrollment):
    entry = enrollment.get('metadata')
    need(type(entry) is dict, 'Gemini metadata is not enrolled.')
    path = host.plain(Path(entry['path']))
    parent = path.parent.stat()
    need([parent.st_dev,parent.st_ino] == entry['directory_identity'], 'Gemini metadata directory changed.')
    with host.locked_snapshot(path) as stream:
        before = os.fstat(stream.fileno())
        need(100 <= before.st_size <= MAX_DATABASE and before.st_nlink == 1, 'Gemini metadata size or links changed.')
        no_sidecars(path)
        raw = stream.read(MAX_DATABASE+1)
        need(len(raw) == before.st_size and raw[:16] == b'SQLite format 3\x00'
             and raw[18:20] in (b'\x01\x01',b'\x02\x02'), 'Unsupported Gemini metadata database.')
        with closing(sqlite3.connect(':memory:')) as db:
            db.deserialize(raw[:18]+b'\x01\x01'+raw[20:])
            db.execute('PRAGMA query_only=ON');db.execute('PRAGMA trusted_schema=OFF')
            deadline = time.monotonic()+1
            db.set_progress_handler(lambda: int(time.monotonic()>deadline),1000)
            need(db.execute('PRAGMA quick_check(1)').fetchone() == ('ok',), 'Gemini metadata is inconsistent.')
            yield db
        stream.seek(0)
        after = os.fstat(stream.fileno())
        need((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns) ==
             (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns)
             and stream.read(MAX_DATABASE+1) == raw, 'Gemini metadata changed during verification.')
        no_sidecars(path)


def record(db, native):
    db.row_factory = sqlite3.Row
    schema = db.execute("SELECT type FROM sqlite_master WHERE name='conversation_summaries'").fetchall()
    need([tuple(r) for r in schema] == [('table',)], 'Gemini summary schema is unavailable.')
    rows = db.execute('SELECT conversation_id,title,step_count,last_modified_time,workspace_uris,status,'
        'source,parent_conversation_id,nesting_depth,killed,not_fully_idle,app_data_dir,battle_id,'
        'winning_conversation_id FROM conversation_summaries WHERE conversation_id=? LIMIT 2',(native,)).fetchall()
    need(len(rows) == 1, 'Gemini native metadata is absent or ambiguous.')
    row = dict(rows[0])
    need(row['parent_conversation_id'] == '' and type(row['nesting_depth']) is int and row['nesting_depth'] == 0
         and row['killed'] == 0 and row['not_fully_idle'] == 0 and row['source'] == ''
         and row['app_data_dir'] == 'antigravity' and row['battle_id'] == '' and row['winning_conversation_id'] == ''
         and row['status'] in ('CASCADE_RUN_STATUS_IDLE','CASCADE_RUN_STATUS_RUNNING'),
         'Gemini lineage or native state is not admitted.')
    need(not db.execute('SELECT 1 FROM conversation_parents WHERE conversation_id=? LIMIT 1',(native,)).fetchone(),
         'Gemini has parent metadata.')
    # Provider index -1 is the conversation header. Content chunks carry zero
    # timestamp/count and can omit non-indexed native steps between ranges.
    chunks = db.execute('SELECT chunk_index,chunk_first_step,chunk_last_step,archived,step_count,last_modified_time '
        'FROM conversations_fts WHERE conversation_id=? LIMIT ?',(native,MAX_CHUNKS+1)).fetchall()
    need(0 < len(chunks) <= MAX_CHUNKS, 'Gemini archive index is unavailable or exceeds its bound.')
    stamp = nanoseconds(row['last_modified_time']); count = row['step_count']
    need(type(count) is int and 0 < count <= 100000, 'Gemini step count is unavailable.')
    indexes = set(); ranges=[]; headers=0
    for chunk in chunks:
        index,first,last,archived,steps,modified = tuple(chunk)
        need(all(type(n) is int for n in chunk) and -1 <= index < MAX_CHUNKS and index not in indexes
             and 0 <= first <= last < count and archived == 0, 'Gemini archive index differs from its summary.')
        if index == -1:
            need(first == last == 0 and steps == count and modified == stamp, 'Gemini archive header is stale.')
            headers += 1
        else:
            need(steps == modified == 0, 'Unsupported Gemini chunk version.')
            ranges.append((index,first,last))
        indexes.add(index)
    ranges.sort()
    need(headers == 1 and ranges and indexes == set(range(-1,len(chunks)-1))
         and ranges[0][1] == 0 and ranges[-1][2] == count-1
         and all(a[2] < b[1] for a,b in zip(ranges,ranges[1:])),
         'Gemini archive index is incomplete or stale.')
    return row


def candidates(catalog):
    enrollment = catalog.setup.value['hybrid']['gemini']
    if 'metadata' not in enrollment: return []
    with metadata(enrollment) as db:
        rows = db.execute('SELECT conversation_id FROM conversation_summaries LIMIT ?', (MAX_RECORDS+1,)).fetchall()
        need(len(rows) <= MAX_RECORDS, 'Gemini metadata inventory exceeds its bound.')
        return [r[0] for r in rows if r[0] in enrollment['workspace_bindings']]


def inspect(catalog, native):
    identifier(native)
    value = catalog.setup.value; enrollment = value['hybrid']['gemini']
    need(native not in catalog.protected_ids and enrollment['account'] == 'Gemini', 'Gemini identity is protected.')
    wid = enrollment.get('workspace_bindings',{}).get(native)
    need(wid is not None, 'Gemini workspace mapping is not explicitly enrolled.')
    cwd = catalog.workspace(wid)
    root = host.plain(Path(enrollment['brain']['path'])); info = root.stat()
    need([info.st_dev,info.st_ino] == enrollment['brain']['identity'], 'Gemini source root changed.')
    path = root/native/'.system_generated/logs/transcript_full.jsonl'
    cached=getattr(catalog.audit,'gemini_db',None)
    if cached is None:catalog.consume_source(Path(enrollment['metadata']['path']).stat().st_size)
    with (nullcontext(cached) if cached is not None else metadata(enrollment)) as db:
        row = record(db,native);title = row['title']
        need(type(title) is str and 0 < len(title) <= 512 and title.strip() and not protected_title(title),
             'Gemini chat is protected or untitled.')
        # Unknown nonempty URI encodings must not override the explicit mapping.
        need(row['workspace_uris'] == '', 'Gemini provider workspace requires a qualified URI mapping.')
        with host.pinned_file(path,shared_write=True) as stream:
            info = os.fstat(stream.fileno());catalog.consume_source(info.st_size)
            need(info.st_size <= gemini_adapter.MAX_SOURCE and info.st_nlink == 1, 'Gemini transcript exceeds bound.')
            raw = stream.read(info.st_size)
            data = gemini_adapter.rows(raw)
            need(raw.endswith(b'\n') and data and len(data) <= 100000
                 and [r['step_index'] for r in data] == sorted(set(r['step_index'] for r in data))
                 and data[0]['step_index'] == 0 and data[-1]['step_index']+1 == row['step_count'],
                 'Gemini transcript and metadata steps differ.')
            catalog.sources.locked_account('antigravity-'+native,'Gemini')
            stream.seek(0)
            need(stream.read(len(raw)+1) == raw and os.fstat(stream.fileno()).st_size == info.st_size,
                 'Gemini native source changed.')
    key = catalog.key('gemini',native)
    return {'provider':'gemini','native_id':native,'kind':'gemini_file_inbox','title':title,'model':'',
        'archived':False,'protected':False,'top_level':True,'identity_verified':True,'status':'UNKNOWN',
        'cwd':str(cwd),'workspace_id':wid,'transcript':str(path),'source_identity':[info.st_dev,info.st_ino],
        'account':'Gemini','binding_id':key,
        'inbox':str(Path(value['data_root'])/'messaging-state/linked-inboxes'/key)}
