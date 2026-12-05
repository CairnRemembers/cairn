"""Isolated N5 read-model candidate, not wired to ADE or HTTP.

One dedicated read-only SQLite connection per Reader. No app imports, startup,
reconcile, capture, native transcripts, delivery or config mutation. Tables are
separate paged streams; large fields are explicit deferred values, never silently
truncated. A persistent reader token detects intervening DB commits; the caller
must restart its view on Changed rather than merge different database versions.
"""
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import json
import sqlite3
import time
import uuid

FIELDS = {
    'messages': ('id','created','body','recipients','request_sha','origin','author'),
    'deliveries': ('message_id','recipient','binding','envelope','source_offset','state','evidence'),
    'observations': ('message_id','recipient','source_key','body','source_sha'),
    'attachments': ('message_id','position','name','mime','sha256','size','filename'),
}


class Changed(ValueError): pass
class BudgetExceeded(ValueError): pass


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')


@dataclass(frozen=True)
class Limits:
    rows: int = 64
    field_bytes: int = 256
    chunk_bytes: int = 32768
    response_bytes: int = 65536
    sql_steps: int = 200000
    sqlite_bytes: int = 1048576
    seconds: float = 1.0

    def __post_init__(self):
        for name in ('rows','field_bytes','chunk_bytes','response_bytes','sql_steps','sqlite_bytes'):
            if type(getattr(self,name)) is not int or getattr(self,name)<=0:
                raise ValueError('positive_integer_limit_required')
        if not 1<=self.rows<=512 or not 1<=self.field_bytes<=4096 or not 1<=self.chunk_bytes<=262144:
            raise ValueError('limit_out_of_range')
        if not 4096<=self.response_bytes<=1048576 or self.response_bytes<4*((self.chunk_bytes+2)//3)+2048:
            raise ValueError('response_cannot_fit_chunk')
        if not 0<self.seconds<=5: raise ValueError('time_limit')
        if not 65536<=self.sqlite_bytes<=8388608: raise ValueError('sqlite_cell_limit')


class Reader:
    def __init__(self, connection, limits=Limits()):
        # Only a dedicated connection is accepted. Authorizer remains attached for
        # its lifetime; caller must not share it with mutation/maintenance workers.
        if connection.in_transaction: raise ValueError('dedicated_idle_connection_required')
        self.c=connection
        self.limits=limits
        self.identity=uuid.uuid4().hex
        self.c.execute('PRAGMA query_only=ON')
        self.c.execute('PRAGMA temp_store=MEMORY')
        self.c.execute('PRAGMA cache_size=-2048')
        self.c.execute('PRAGMA mmap_size=0')
        self.c.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,self.limits.sqlite_bytes)
        self.c.set_authorizer(self._authorize)

    @classmethod
    def open(cls, path, limits=Limits()):
        # Path admission and owner/account binding belong to the ADE adapter.
        return cls(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=0.1),limits)

    def _authorize(self, action, arg1, arg2, db, source):
        if action in (sqlite3.SQLITE_SELECT,sqlite3.SQLITE_TRANSACTION): return sqlite3.SQLITE_OK
        if action==sqlite3.SQLITE_READ and db=='main' and arg1 in FIELDS and (arg2 in FIELDS[arg1] or arg2 in ('ROWID','')):
            return sqlite3.SQLITE_OK
        # SQLite also emits a table-only read (empty column, no database name)
        # for aggregate/count access. Restrict it to the same approved tables.
        if action==sqlite3.SQLITE_READ and db is None and arg1 in FIELDS and arg2=='':
            return sqlite3.SQLITE_OK
        if action==sqlite3.SQLITE_FUNCTION and arg2.lower() in ('max','length','substr','typeof'):
            return sqlite3.SQLITE_OK
        if action==sqlite3.SQLITE_PRAGMA and arg1=='data_version' and arg2 is None:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    @contextmanager
    def transaction(self, token=None):
        started=time.monotonic();steps=0
        def progress():
            nonlocal steps
            steps+=100
            return int(steps>=self.limits.sql_steps or time.monotonic()-started>=self.limits.seconds)
        self.c.set_progress_handler(progress,100)
        try:
            self.c.execute('BEGIN')
            # Pin a SQLite read snapshot before checking the connection-scoped
            # data version, then keep all rows in this response in that snapshot.
            self.c.execute('SELECT max(rowid) FROM messages').fetchone()
            current={'reader':self.identity,'version':self.c.execute('PRAGMA data_version').fetchone()[0]}
            if token is not None and token!=current: raise Changed('database_changed_restart_view')
            yield current
            if time.monotonic()-started>=self.limits.seconds: raise BudgetExceeded('read_time_budget')
        except sqlite3.OperationalError as e:
            if 'interrupt' in str(e).lower(): raise BudgetExceeded('sqlite_work_budget') from e
            raise
        except sqlite3.DataError as e:
            raise BudgetExceeded('sqlite_record_size_budget') from e
        finally:
            self.c.set_progress_handler(None,0)
            if self.c.in_transaction:self.c.rollback()

    def page(self, table, *, after=0, through=None, token=None):
        if table not in FIELDS: raise ValueError('table_not_allowed')
        if type(after) is not int or after<0: raise ValueError('invalid_cursor')
        if through is not None and (type(through) is not int or not after<=through): raise ValueError('invalid_high_water')
        if (after or through is not None) and token is None: raise ValueError('continuation_token_required')
        cols=FIELDS[table]
        with self.transaction(token) as current:
            high=self.c.execute('SELECT max(rowid) FROM '+table).fetchone()[0] or 0
            if through is None: through=high
            elif through>high: raise Changed('high_water_changed')
            result=dict(schema='ade-read-page/1',table=table,token=current,through=through,
                        rows=[],next_after=after,has_more=False)
            projection=','.join('typeof("'+col+'"),length(CAST("'+col+'" AS BLOB)),substr(CAST("'+col+'" AS BLOB),1,?)' for col in cols)
            sql='SELECT rowid,'+projection+' FROM '+table+' WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT ?'
            cursor=self.c.execute(sql,(*(self.limits.field_bytes+1 for _ in cols),after,through,self.limits.rows+1))
            for row in cursor:
                if len(result['rows'])>=self.limits.rows:
                    result['has_more']=True;break
                item={'rowid':row[0],'fields':{}}
                for i,col in enumerate(cols):
                    kind,length,raw=row[1+3*i:4+3*i]
                    field={'type':kind,'bytes':length}
                    if kind=='null':field['state']='NULL'
                    elif length>self.limits.field_bytes:field['state']='DEFERRED'
                    else:
                        if length == 0 and raw is None:
                            raw = b''
                        field.update(state='COMPLETE',base64=base64.b64encode(raw).decode('ascii'))
                    item['fields'][col]=field
                previous=result['next_after']
                result['rows'].append(item);result['next_after']=row[0];result['has_more']=True
                if len(encode(result))>self.limits.response_bytes:
                    result['rows'].pop();result['next_after']=previous
                    if not result['rows']: raise BudgetExceeded('single_row_metadata_exceeds_response')
                    break
            else: result['has_more']=False
            if len(encode(result))>self.limits.response_bytes: raise BudgetExceeded('response_bytes')
            return result

    def field(self, table, rowid, column, *, offset=0, token):
        if token is None: raise ValueError('continuation_token_required')
        if table not in FIELDS or column not in FIELDS[table]: raise ValueError('field_not_allowed')
        if type(rowid) is not int or rowid<=0 or type(offset) is not int or offset<0:
            raise ValueError('invalid_field_cursor')
        with self.transaction(token) as current:
            row=self.c.execute('SELECT typeof("'+column+'"),length(CAST("'+column+'" AS BLOB)),substr(CAST("'+column+'" AS BLOB),?,?) FROM '+table+' WHERE rowid=?',
                               (offset+1,self.limits.chunk_bytes,rowid)).fetchone()
            if row is None: raise Changed('row_missing_restart_view')
            kind,total,raw=row
            if kind=='null':total=0;raw=b''
            elif total==0 and raw is None:raw=b''
            if offset>total: raise ValueError('offset_beyond_field')
            result=dict(schema='ade-read-field/1',table=table,rowid=rowid,column=column,
                        token=current,type=kind,total_bytes=total,offset=offset,
                        next_offset=offset+len(raw),has_more=offset+len(raw)<total,
                        base64=base64.b64encode(raw).decode('ascii'))
            if len(encode(result))>self.limits.response_bytes: raise BudgetExceeded('response_bytes')
            return result

    def close(self): self.c.close()
