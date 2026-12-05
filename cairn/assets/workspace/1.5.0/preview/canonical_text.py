"""Cairn's fullest stored body; shared by saved-turn rendering and receipts."""
import re

def longest(query,output_preview,episodic_text):
    return max((query or '',output_preview or '',strip_actor(episodic_text or '')),key=len)

def strip_actor(body):
    return re.sub(r'^[^\r\n:]{1,80} said: ', '', body, count=1)

def body_sql(db):
    # Python len preserves the exact rule even for embedded NUL characters.
    db.create_function('cairn_full_body',3,longest,deterministic=True)
    columns={r[1] for r in db.execute('PRAGMA table_info(nodes)')}
    args=[name if name in columns else 'NULL' for name in ('query','output_preview','episodic_text')]
    return 'cairn_full_body('+','.join(args)+')'
