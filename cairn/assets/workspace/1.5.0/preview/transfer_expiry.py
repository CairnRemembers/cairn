"""Bounded expiry of prepared transfers; never retarget existing deliveries.

At most one transfer and sixteen deferred arrivals per tick. The transfer stays
active until every deferred arrival is safely bound back to its original seat.
The original transcript validation/frontier routines are reused unchanged.
"""
from datetime import datetime,timedelta,timezone
import hashlib
import json
from maintenance_runtime import Held
from export_recovery import read_small
from seat_transfer import TRANSFER_TERMINAL_SQL


def encoded(value):return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'))


def native_frontier(binding):
    from messaging import validate_source,source_frontier
    validate_source(binding)
    return source_frontier(binding['transcript'])


def expire(app, *, at=None, frontier=native_frontier):
    at=at or datetime.now(timezone.utc)
    if at.tzinfo is None:raise Held('Expiry needs an aware clock.')
    m=app.maintenance;m.require('expire_transfers')
    with app.mutex:
        with app.connection() as c,m.bounded(c):
            row=c.execute("SELECT t.id,t.seat,t.created,t.old_sha,substr(t.old_config,1,65537),length(CAST(t.old_config AS BLOB)) "
                          "FROM seat_transfers t WHERE NOT EXISTS(SELECT 1 FROM seat_transfer_events e WHERE e.transfer_id=t.id "
                          f"AND e.state IN {TRANSFER_TERMINAL_SQL}) ORDER BY t.rowid LIMIT 1").fetchone()
            if row is None:return {'state':'IDLE','changed':0}
            tid,seat,created,revision,old_raw,n=row
            if at<datetime.fromisoformat(created)+timedelta(minutes=30):return {'state':'NOT_DUE','changed':0}
            if n>65536:raise Held('Transfer configuration exceeds bound.')
            old=json.loads(old_raw)['members'][seat]
            if app.members.get(seat)!=old:raise Held('Expiry original seat differs from runtime.')
            pending=c.execute('SELECT 1 FROM deferred_arrivals a WHERE a.transfer_id=? AND NOT EXISTS '
                              '(SELECT 1 FROM deliveries d WHERE d.message_id=a.message_id AND d.recipient=a.recipient) LIMIT 1',(tid,)).fetchone()
        if hashlib.sha256(read_small(app.config_path)).hexdigest()!=revision:
            raise Held('Expiry configuration revision changed.')
        # Native read is outside the SQLite write transaction. Both routines are
        # bounded (2MiB identity line; 4MiB frontier tail), with no native command.
        offset=frontier(old) if pending else 0
        if type(offset) is not int or offset<0:raise Held('Invalid native frontier.')
        binding=encoded(old)
        def step(c,cursor):
            current=c.execute('SELECT old_sha,old_config FROM seat_transfers WHERE id=?',(tid,)).fetchone()
            terminal=c.execute(f"SELECT 1 FROM seat_transfer_events WHERE transfer_id=? AND state IN {TRANSFER_TERMINAL_SQL} LIMIT 1",(tid,)).fetchone()
            if not current or tuple(current)!=(revision,old_raw) or terminal:
                raise Held('Transfer changed before expiry.')
            conflict=c.execute('SELECT 1 FROM deferred_arrivals a JOIN deliveries d ON d.message_id=a.message_id AND d.recipient=a.recipient '
                               'WHERE a.transfer_id=? AND (d.binding!=? OR d.envelope!=a.envelope) LIMIT 1',(tid,binding)).fetchone()
            if conflict:raise Held('Previously bound deferred arrival conflicts with its original seat.')
            arrivals=c.execute('SELECT a.message_id,a.recipient,a.envelope FROM deferred_arrivals a WHERE a.transfer_id=? AND NOT EXISTS '
                               '(SELECT 1 FROM deliveries d WHERE d.message_id=a.message_id AND d.recipient=a.recipient) ORDER BY a.rowid LIMIT 16',(tid,)).fetchall()
            for mid,recipient,envelope in arrivals:
                if recipient!=seat or len(envelope.encode('utf-8'))>32768:raise Held('Invalid deferred arrival.')
                m.require('expire_transfers')
                c.execute('INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)',(mid,seat,binding,envelope,offset,'SAVED','{}'))
                app.transition(c,mid,seat,'SAVED',{'transfer_id':tid,'deferred_arrival':True})
            done=len(arrivals)<16
            if done:
                m.require('expire_transfers')
                app.transfers.event(c,tid,'CANCELLED',{'reason':'expired after 30 minutes; deferred arrivals returned to original binding'})
            return cursor+len(arrivals),{'state':'CANCELLED' if done else 'DRAINING','changed':len(arrivals),'transfer_id':tid}
        return m.atomic_step('expire_transfers',step)
