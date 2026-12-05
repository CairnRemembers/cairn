"""Read-only retrieval scope and evidence context; never writes semantic links."""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path


from cairn.retrieval_scope import scope_clause, scoped_hits


def tags(row):
    try:
        value=row.get('tags') or []
        value=json.loads(value) if isinstance(value,str) else value
        return [s for s in value if isinstance(s,str)] if isinstance(value,list) else []
    except ValueError:return []


# Agent-to-agent relay packets: the V0.6 envelope, and the newer WORK:/NOTIFY:
# headed messages (2026-11; ~16% of the vault). Matched only at the START of the
# note so a note that merely mentions "WORK:" mid-text is not demoted.
_RELAY_HEAD=re.compile(r'\s*(WORK|NOTIFY|PROTOCOL):\s')


def coordination(row):
    text=' '.join(row.get(k) or '' for k in ('query','output_preview','episodic_text'))
    return ('PROTOCOL: CAIRN_RELAY' in text or bool(_RELAY_HEAD.match(row.get('query') or ''))
            or bool(set(tags(row)) & {'cloud-bridge','caller-unverified'}))


def coordination_query(query):
    # Relay readers keep relay notes at full rank: repair/relay vocabulary, a
    # relay marker, a WORK:/NOTIFY: header, a numbered agent seat (Codex303,
    # Claude 72), or a 12-hex node id (a handoff/REPLY_TO lookup). Seats need 2+
    # digits and no ".N" after them, so model/app versions ("Gemini 4",
    # "Antigravity 2.0", "Claude 5") don't count as seats (found by Antigravity).
    return bool(re.search(r'\b(relay|repair|coordination|handoff|work:|notify:)'
                          r'|CAIRN-[A-Z0-9]+-|\b(codex|claude|gemini|antigravity)\s?\d{2,}\b(?!\.\d)'
                          r'|\b[0-9a-f]{12}\b',query,re.I))


def normalized(text):
    return ' '.join(re.findall(r'[^\W_]+',str(text).casefold()))


def phrase_in(text, phrase):
    return (' '+normalized(phrase)+' ') in (' '+normalized(text)+' ')


def canonical_body(row):
    if row.get('kind')=='file_chunk' and row.get('output_preview'):return row['output_preview']
    return max((row.get(k) or '' for k in ('query','output_preview','episodic_text')),key=len)


def mention_excerpt(text,names):
    """Bound a text-only match without presenting it as a complete source."""
    spans=[]
    for name in names:
        tokens=re.findall(r'[^\W_]+',str(name))
        if not tokens:continue
        match=re.search(r'(?<!\w)'+r'[\W_]+'.join(map(re.escape,tokens))+r'(?!\w)',text,re.I)
        if match:spans.append(match.span())
    if not spans:return text[:240]
    start,end=min(spans)
    # Start near the mention; full unrelated tails do not consume this lane.
    left=max(0,start-80);right=min(len(text),end+240)
    return ('…' if left else '')+text[left:right]+('…' if right<len(text) else '')


CHRONOLOGY_CANDIDATES = 256
CONTEXT_COLUMNS = 'id,session,kind,query,output_preview,episodic_text,timestamp,tags,status,speaker,model'
# Non-ASCII characters whose casefold contains an ASCII letter or digit.
# Ordinary punctuation/whitespace must not turn this into an all-notes scan.
ASCII_CASEFOLD_SOURCES = '\u00df\u0130\u0149\u017f\u01f0\u1e96\u1e97\u1e98\u1e99\u1e9a\u1e9e\u212a\ufb00\ufb01\ufb02\ufb03\ufb04\ufb05\ufb06'


def chronology_candidates(v, scope, names):
    """Bound Python body materialization before exact normalized matching.

    SQLite's lower() only folds ASCII. Use an ASCII word from each name when
    available; a name without one requires the bounded recent fallback.
    The prefilter is discovery only; it never establishes membership.
    """
    clause,args=scope
    tokens=[]
    for name in names:
        words=[word for word in normalized(name).split() if word.isascii()]
        if not words:
            tokens=[];break
        if words:tokens.append(max(words,key=len))
    match='1=1';params=[]
    if tokens:
        parts=[]
        for token in sorted(set(tokens)):
            parts.append('('+' OR '.join(f"instr(lower(coalesce({field},'')),?)>0"
                         for field in ('tags','query','output_preview','episodic_text'))+')')
            params.extend([token]*4)
        # Unicode casefold can map non-ASCII source letters to ASCII (e.g. K).
        # Keep those rows as possible matches; SQLite lower alone loses them.
        for field in ('tags','query','output_preview','episodic_text'):
            parts.append(f"coalesce({field},'') GLOB ?")
            params.append('*['+ASCII_CASEFOLD_SOURCES+']*')
        match=' OR '.join(parts)
    # Select IDs first: the extra sentinel proves overflow without loading its
    # bodies. Full reviewed evidence is fetched/validated separately below.
    ids=[r[0] for r in v.conn.execute(
        'SELECT id FROM nodes WHERE '+clause+
        " AND kind!='conversation_turn' AND session NOT IN ('project-review','project-registry','registry')"
        +' AND ('+match+') ORDER BY timestamp DESC,id DESC LIMIT ?',
        args+params+[CHRONOLOGY_CANDIDATES+1])]
    truncated=len(ids)>CHRONOLOGY_CANDIDATES
    ids=ids[:CHRONOLOGY_CANDIDATES]
    rows={}
    if ids:
        marks=','.join('?' for _ in ids)
        rows={r['id']:dict(r) for r in v.conn.execute(
            'SELECT '+CONTEXT_COLUMNS+' FROM nodes WHERE id IN ('+marks+')',ids)}
    return rows,dict(candidate_limit=CHRONOLOGY_CANDIDATES,candidates_examined=len(ids),
                     truncated=truncated,token_prefilter=bool(tokens))


def project_context(v, query, scope, *, as_of=None):
    from cairn import registry,project_review,triage
    # Current mutable registry state cannot establish a historical registry.
    # Explicit historical callers keep ordinary scoped evidence only.
    if as_of is not None:return {'notice':'Project context omitted for historical cutoff; current registry is not a historical snapshot.'}
    # Registry/review identities are global metadata. Without a scoped registry
    # ledger, fail closed rather than expose another account's project metadata.
    if scope[1]:return {'notice':'Project context omitted for explicit scope; only filtered retrieval evidence follows.'}
    records=registry.rows(v)
    declared_path=Path.home()/'.cairn/projects.json'
    try:
        declared=json.loads(declared_path.read_bytes())
    except (OSError,ValueError):declared={}
    if isinstance(declared,dict):
        for slug,value in declared.items():
            if slug in records or not isinstance(value,list) or not value:continue
            aliases=value[2] if len(value)>2 and isinstance(value[2],list) else []
            records[slug]=dict(slug=slug,name=value[0],aliases=aliases,status='declared')
    matched=[];ambiguous=[]
    common={'portfolio','blender','approval','step','project','work','tools','design','research'}
    for slug,row in records.items():
        if row.get('status') not in ('proposed','blessed','revived','declared'):continue
        names=[row.get('name',''),slug]+row.get('aliases',[])
        names=[n for n in names if isinstance(n,str) and normalized(n)]
        # Query aliases identify the project; they never become membership tags
        # or expand chronology matching to generic resume/portfolio material.
        lookup_names=names+[a for a in row.get('query_aliases',[]) if isinstance(a,str)]
        exact=[n for n in lookup_names if phrase_in(query,n)]
        if not exact:continue
        good=[]
        for name in exact:
            guard=triage._project_name_guard(name)
            own=guard and normalized(guard[1]) in {normalized(x) for x in names}
            if normalized(name) in common or (guard and not own):continue
            good.append(name)
        if not good:ambiguous.append(row.get('name',slug))
        else:matched.append((slug,row,names))
    if len(matched)!=1 or ambiguous:
        names=ambiguous+[r[1].get('name',r[0]) for r in matched]
        return {'notice':'Ambiguous project reference: '+', '.join(names)} if names else {}
    slug,record,names=matched[0]
    review=project_review.reviews(v).get(record.get('review',{}).get('family',slug))
    clause,args=scope
    review_ids=[e['id'] for e in review['evidence']] if review else []
    scoped,coverage=chronology_candidates(v,scope,names)
    if review_ids:
        marks=','.join('?' for _ in review_ids)
        scoped.update({r['id']:dict(r) for r in v.conn.execute(
            'SELECT '+CONTEXT_COLUMNS+' FROM nodes WHERE '+clause+' AND id IN ('+marks+')',args+review_ids)})
    evidence=[];excluded=set();reviewed=set();omitted=0
    if review:
        scoped_ids={r[0] for r in v.conn.execute('SELECT id FROM nodes WHERE '+clause,args)}
        for e in review['evidence']:
            if e['disposition']=='excluded':excluded.add(e['id'])
            reviewed.add(e['id'])
            row=scoped.get(e['id'])
            if row is None:omitted+=1;continue
            # Validate every source fingerprint; stale source bytes cannot inherit
            # an old reviewer disposition. Immutable edits are still fail-closed.
            try:source=project_review.source(v,e['id'])
            except ValueError:return {'notice':'Project evidence is unavailable since review; explicit source review required.'}
            if project_review.fingerprint(source)!=e['sha256']:
                return {'notice':'Project evidence changed since review; explicit source review required.'}
            evidence.append(dict(row=row,disposition=e['disposition']))
    # Recompute the same generic family signature used at review, never assume
    # a reviewed family remains current. Counts are scoped before disclosure.
    family_signature=None;new_count=0
    if review:
        families=triage._families(triage._Index(v))
        family=families.get(review['family'])
        if family:
            family_signature=hashlib.sha256(project_review.canonical(sorted(family['ids']))).hexdigest()
            new_count=len((set(family['ids']) & scoped_ids) - reviewed)
    # Related text is a discovery lane, not inferred membership or a correction.
    related=[]
    roles={entry['row']['id']:entry['disposition'] for entry in evidence}
    for row in scoped.values():
        if row['id'] in excluded or row.get('kind')=='conversation_turn' or coordination(row):continue
        # Consolidated summaries can mix unrelated families. Original records
        # drive this small chronology; summaries remain in ordinary retrieval.
        if 'consolidated' in tags(row):continue
        if row.get('session') in ('project-review','project-registry','registry'):continue
        text=canonical_body(row)
        topic=any(phrase_in(t,n) and normalized(t)==normalized(n) for t in tags(row) for n in names)
        if topic or any(phrase_in(text,n) for n in names):
            role=roles.get(row['id'])
            match_type='reviewed '+role if role else ('family-tagged, not reviewed' if topic else 'text mention, not membership')
            related.append(dict(row=row,disposition=match_type,review_role=role,
                render_body=(mention_excerpt(text,names) if not role and not topic else text),
                excerpt=not role and not topic))
    related.sort(key=lambda r:(r['row'].get('timestamp') or '',r['row']['id']),reverse=True)
    # Human-authored registry/review data is source evidence, not caller authority.
    return dict(name=record.get('name',slug),status=record['status'],review=review,
        evidence=evidence,chronology=related[:6],omitted_scope=omitted,
        chronology_coverage=coverage,
        signature_changed=bool(review and family_signature!=review['family_signature']),
        new_evidence_count=new_count)


def render_context(context, cap):
    if not context or cap<=0:return ''
    if 'notice' in context:
        out='# '+context['notice'];return out if len(out.encode())<=cap else ''
    review=context.get('review') or {}
    header=(f"# Project {json.dumps(context['name'])}: {context['status'].upper()} — "
        f"review {review.get('node_id','none')} by {review.get('reviewer','unknown')} at {review.get('reviewed_at','unknown')}. "
        'Historical reviewer claims, not current truth or owner confirmation.\n')
    header+=f"# Scope omitted {context['omitted_scope']} review sources; family signature changed={context['signature_changed']}; {context['new_evidence_count']} scoped family notes outside reviewed evidence.\n"
    rows=[];seen=set()
    # Preserve role pointers, including rejected/history/reference items, while
    # allocating bodies in a separately labeled bounded chronology section.
    for entry in context['evidence']:
        row=entry['row'];rows.append(f"[{row['id']}] reviewer disposition={entry['disposition']}\n")
    coverage=context.get('chronology_coverage',{})
    if coverage.get('truncated'):
        rows.append(f"# CHRONOLOGY INCOMPLETE: newest 6 matches within {coverage['candidates_examined']} recent prefilter candidates plus reviewed sources; older candidates omitted. Related text is not membership, time is not truth.\n")
    else:
        rows.append('# CHRONOLOGY: newest 6 matching original notes; related text is not membership, time is not truth.\n')
    bodies=[]
    for entry in context['chronology']:
        row=entry['row'];seen.add(row['id'])
        text=entry.get('render_body',canonical_body(row))
        label=f"[{row['id']}] {row.get('timestamp')} {entry['disposition']}: "
        bodies.append((label,text,row['id'],entry))
    # Reserve all chronology IDs first, then upgrade bodies only within the cap.
    outlines=[label+json.dumps(text[:240 if entry.get('excerpt') else 90],ensure_ascii=False)+f' [excerpt; read {nid}]\n' for label,text,nid,entry in bodies]
    base=header+''.join(rows)
    if len(base.encode())>cap:return '# Project context could not fit; use explicit project evidence read.' if cap>=90 else ''
    while outlines and len((base+''.join(outlines)).encode())>cap:outlines.pop()
    priorities={'member':0,'open_item':1,'history':2,'reference':3}
    order=sorted(range(len(outlines)),key=lambda i:(priorities.get(bodies[i][3].get('review_role'),5 if bodies[i][3].get('excerpt') else 4),i))
    for i in order:
        label,text,nid,entry=bodies[i]
        full=label+json.dumps(text,ensure_ascii=False)+(f' [excerpt; read {nid}]' if entry.get('excerpt') else '')+'\n'
        before=outlines[i];outlines[i]=full
        if len((base+''.join(outlines)).encode())>cap:outlines[i]=before
    return base+''.join(outlines)


def context_source_ids(context, rendered):
    """Only IDs whose context labels were actually rendered count as shown."""
    ids=[]
    for entry in context.get('evidence',[])+context.get('chronology',[]):
        nid=entry['row']['id']
        if re.search(r'^\['+re.escape(nid)+r'\] ',rendered,re.M) and nid not in ids:ids.append(nid)
    review=(context.get('review') or {}).get('node_id')
    if review and re.search(r'^# Project .* — review '+re.escape(review)+r' by ',rendered,re.M):ids.append(review)
    return ids
