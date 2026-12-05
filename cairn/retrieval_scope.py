"""Read-only retrieval scope and bounded fresh candidates; no project registry dependencies."""
import json
import re
from datetime import datetime

def scope_clause(session_id=None, account=None, project=None, as_of=None, include_void=False):
    # Reused from reviewed assembly-v3 Vault.retrieval_scope.
    clauses=['1=1' if include_void else "nodes.status != 'void'"]
    args=[]
    if session_id:
        clauses.append('nodes.session=?');args.append(session_id)
    if account is not None:
        clauses.append('EXISTS (SELECT 1 FROM sessions s WHERE s.id=nodes.session AND lower(trim(s.account))=lower(trim(?)))');args.append(account)
    if project is not None:
        clauses.append("EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(nodes.tags) THEN nodes.tags ELSE '[]' END) t WHERE t.value=?)");args.append(project)
    if as_of is not None:
        cutoff=datetime.fromisoformat(as_of.replace('Z','+00:00'))
        if cutoff.tzinfo is None:raise ValueError('as_of must include a timezone')
        clauses.append('julianday(nodes.timestamp)<=julianday(?)');args.append(cutoff.isoformat())
    return ' AND '.join(clauses),args


def scoped_hits(v, query, k, scope, *, scoped=False, include_fresh=True):
    if k<=0:return []
    clause,args=scope
    allowed={r[0] for r in v.conn.execute('SELECT id FROM nodes WHERE '+clause,args)}
    # Reused assembly mask filters before preselection/top-k. Never request all
    # node bodies just to enforce a scope after ranking.
    hits=(v.query_episodic(query,k=k,allowed_ids=sorted(allowed)) if scoped else v.query_episodic(query,k=k))
    hits=[d for d in hits if d['id'] in allowed][:k]
    if not include_fresh:return hits
    # Reuse reviewed bounded fresh lexical union; no embedding/index writes.
    stop={'what','does','how','should','why','did','the','with','from','where','when','which','this','that','current','latest','today','now'}
    words=sorted({w for w in re.findall(r'[^\W_]+',query.lower()) if len(w)>=3 and w not in stop})[:32]
    if not words:return hits
    expr="lower(coalesce(query,'')||' '||coalesce(output_preview,'')||' '||coalesce(episodic_text,''))"
    match=' OR '.join(f'instr({expr},?)>0' for _ in words)
    rows=v.conn.execute(f'SELECT * FROM nodes WHERE {clause} AND embedding IS NULL AND ({match}) ORDER BY julianday(timestamp) DESC,id LIMIT 256',args+words)
    seen={r['id'] for r in hits};fresh=[]
    for row in rows:
        if row['id'] in seen:continue
        d=dict(row);tokens=set(re.findall(r'[^\W_]+',' '.join(d.get(f) or '' for f in ('query','output_preview','episodic_text')).lower()))
        coverage=sum(w in tokens for w in words)/len(words)
        if coverage>0:
            d.update(score=coverage,score_keyword=coverage,retrieval='unembedded_lexical');fresh.append(d)
    def epoch(row):
        try:return datetime.fromisoformat(row['timestamp'].replace('Z','+00:00')).timestamp()
        except (ValueError,TypeError,KeyError):return 0
    fresh.sort(key=lambda d:(-d['score_keyword'], -epoch(d),d['id']))
    return hits+fresh[:min(k,4)]
