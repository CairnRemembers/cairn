"""Source-backed project review, using the existing proposal registry.

Discovery is read-only and automatic from emerging families. Semantic judgments
are explicit agent submissions, never inferred from recurrence or file paths.
Original memories and owner declarations are never edited by this module.
"""
from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone

SCHEMA='cairn-project-review/1'
ROLES={'member','history','open_item','reference','excluded'}
_QUEUE_CACHE={}


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode('utf-8')


def fingerprint(row):
    return hashlib.sha256(canonical(dict(row))).hexdigest()


def source(vault,nid):
    row=vault.conn.execute('SELECT n.id,n.session,n.kind,n.speaker,n.model,n.timestamp,n.status,n.tags,n.query,n.output_preview,n.episodic_text,s.account FROM nodes n LEFT JOIN sessions s ON s.id=n.session WHERE n.id=?',(nid,)).fetchone()
    if row is None or row['status']!='active':raise ValueError('source_missing_or_inactive')
    return dict(row)


def evidence(vault,ids):
    if not isinstance(ids,list) or not 1<=len(ids)<=200 or any(not isinstance(i,str) for i in ids) or len(set(ids))!=len(ids):
        raise ValueError('explicit_unique_evidence_ids_required')
    out=[]
    for nid in ids:
        row=source(vault,nid)
        out.append({k:row[k] for k in ('id','session','kind','speaker','model','timestamp','account')} |
                   {'sha256':fingerprint(row)})
    return out


def reviews(vault, *, by_node=False):
    out={}
    for row in vault.conn.execute("SELECT id,output_preview,timestamp FROM nodes WHERE status='active' AND session='project-review' AND kind='procedure' AND tags LIKE '%\"project-review-row\"%' ORDER BY timestamp,rowid"):
        try:
            item=json.loads(row['output_preview'])
            if not isinstance(item,dict) or not isinstance(item.get('family'),str) or not isinstance(item.get('family_signature'),str):continue
            entries=item.get('evidence')
            if not isinstance(entries,list) or any(not isinstance(e,dict) or
                not isinstance(e.get('id'),str) or not isinstance(e.get('sha256'),str) or
                e.get('disposition') not in ROLES for e in entries):continue
            packet={k:v for k,v in item.items() if k not in ('reviewer','packet_sha256')}
            if item.get('schema')==SCHEMA and item.get('packet_sha256')==hashlib.sha256(canonical(packet)).hexdigest():
                out[row['id'] if by_node else item['family']]={**item,'node_id':row['id'],'reviewed_at':row['timestamp']}
        except (ValueError,KeyError,TypeError):continue
    return out


def queue(vault,*,limit=10,offset=0,family=None,triage_payload=None):
    from cairn import triage,registry
    if type(limit) is not int or not 1<=limit<=20 or type(offset) is not int or offset<0:raise ValueError('invalid_review_page')
    from pathlib import Path
    config=Path.home()/'.cairn/projects.json'
    stamp=(id(vault.conn),vault.conn.execute('SELECT COALESCE(MAX(rowid),0) FROM nodes').fetchone()[0],
        vault.conn.execute('PRAGMA data_version').fetchone()[0],vault.conn.total_changes,
        config.stat().st_mtime_ns if config.exists() else None)
    def page(cards):
        chosen=[c for c in cards if not family or c['family']==family]
        return dict(read_only=True,semantic_processing='on_agent_review_only',total=len(chosen),
            pending=sum(c['status']!='reviewed' for c in chosen),cards=chosen[offset:offset+limit],
            next_offset=offset+limit if offset+limit<len(chosen) else None)
    if triage_payload is None and _QUEUE_CACHE.get('connection') is vault.conn and _QUEUE_CACHE.get('stamp')==stamp:
        return page(_QUEUE_CACHE['cards'])
    idx=triage._Index(vault);fams=triage._families(idx)
    data=triage_payload if triage_payload is not None else triage.triage_data(vault,index=idx)
    verdicts={m:c for c in data['cards'] for m in c['members']}
    prior=reviews(vault);registry_rows=registry.rows(vault)
    cards=[]
    for key,fam in fams.items():
        existing=registry_rows.get(key) or registry_rows.get(registry.slugify(fam['display']))
        if existing and (existing.get('status') not in ('proposed','revived') or existing.get('parent')):continue
        verdict=verdicts.get(fam['display'],{})
        if not existing and verdict.get('stage')!=2:continue
        ids=sorted(fam['ids'])
        signature=hashlib.sha256(canonical(ids)).hexdigest()
        old=prior.get(key)
        status='reviewed' if old and old.get('family_signature')==signature else ('new_evidence' if old else 'pending_agent_review')
        kinds=idx.kinds(fam)
        signals=dict(independent_entities=len(idx.artifacts(fam['ids'])),
            decisions=kinds['decision'],open_items=kinds['open_item'],
            sessions=len(fam['sessions']),days=len(fam['days']))
        # Ordering only: recurrence and typed notes invite review; neither
        # automatically nominates a project. Caps prevent generic mass dominating.
        score=(4*min(signals['independent_entities'],3)+
            2*min(signals['decisions'],5)+min(signals['open_items'],3)+
            min(signals['sessions'],5)*min(signals['days'],5))
        cards.append(dict(family=key,provisional_name=fam['display'],aliases=sorted(fam['tags']),
            n=len(ids),sessions=len(fam['sessions']),days=len(fam['days']),
            review_priority=score,priority_signals=signals,
            latest_source=max(n['ts'] for n in fam['nodes']),family_signature=signature,
            status=status,assignment='unassigned',registry_slug=existing.get('slug') if existing else None,
            registry_sha256=hashlib.sha256(canonical(existing)).hexdigest() if existing else None,
            reviewed_sources=len(old['evidence']) if old else 0,
            other_matching_records=len(set(ids)-{e['id'] for e in old['evidence']}) if old else len(ids),
            reviewed_at=old.get('reviewed_at') if old else None,
            review_node=old.get('node_id') if old else None,
            reason=verdict.get('reason'),source_ids=ids[:200],source_page_truncated=len(ids)>200))
    cards.sort(key=lambda c:(c['status']!='reviewed',c['review_priority'],c['latest_source'],c['family']),reverse=True)
    _QUEUE_CACHE.clear();_QUEUE_CACHE.update(stamp=stamp,cards=cards,connection=vault.conn)
    return page(cards)


def submit(vault,packet,*,by,amend=False):
    from cairn import registry,triage
    from cairn.vault import MicroNode
    if not isinstance(packet,dict) or packet.get('schema')!=SCHEMA:raise ValueError('invalid_review_schema')
    if set(packet)-{'schema','family','family_signature','provisional_name','outcome','reason','evidence','aliases','description','query_aliases','expected_registry_sha256'}:
        raise ValueError('unsupported_review_fields')
    if not isinstance(by,str) or not by.strip():raise ValueError('reviewer_identity_required')
    family=packet.get('family');name=packet.get('provisional_name');outcome=packet.get('outcome')
    if not isinstance(family,str) or not isinstance(name,str) or not 1<=len(name)<=80:raise ValueError('invalid_review_name')
    if outcome not in ('propose','not_project','needs_more_evidence'):raise ValueError('invalid_review_outcome')
    reason=packet.get('reason')
    if not isinstance(reason,str) or not 20<=len(reason)<=4000:raise ValueError('substantive_review_reason_required')
    entries=packet.get('evidence');ids=[e.get('id') for e in entries] if isinstance(entries,list) and all(isinstance(e,dict) for e in entries) else []
    # Fingerprints cover full immutable source content, roles, session and account.
    current=evidence(vault,ids)
    for entry,now in zip(entries,current):
        if entry.get('sha256')!=now['sha256']:raise ValueError('review_source_changed')
        if entry.get('disposition') not in ROLES or not isinstance(entry.get('reason'),str) or not 10<=len(entry['reason'])<=2000:
            raise ValueError('evidence_disposition_required')
    if outcome=='propose' and not any(e['disposition']=='member' for e in entries):raise ValueError('positive_project_evidence_required')
    aliases=packet.get('aliases',[])
    if not isinstance(aliases,list) or len(aliases)>40 or any(not isinstance(a,str) or not 1<=len(a)<=64 for a in aliases):raise ValueError('invalid_aliases')
    description=packet.get('description','')
    if not isinstance(description,str) or len(description)>180 or '\n' in description:raise ValueError('concise_description_required')
    query_aliases=packet.get('query_aliases',[])
    if not isinstance(query_aliases,list) or len(query_aliases)>20:raise ValueError('invalid_query_aliases')
    import re
    for alias in query_aliases:
        if not isinstance(alias,str) or not 3<=len(alias)<=80 or len(re.findall(r'[a-z0-9]+',alias.lower()))<2:
            raise ValueError('compound_query_alias_required')
    guard=triage._project_name_guard(name)
    if guard and outcome=='propose':raise ValueError('project_name_requires_existing_home')
    # Revalidate under the same write lock as the append-only review/proposal pair.
    vault.conn.execute('BEGIN IMMEDIATE')
    try:
        slug=registry.slugify(name)
        existing=registry.rows(vault).get(slug) or registry.rows(vault).get(family)
        if existing and not amend:
            vault.conn.rollback()
            return dict(state='existing_registry_preserved',registry=existing)
        if amend:
            if not existing or existing.get('status') not in ('proposed','revived') or existing.get('parent'):
                raise ValueError('only_unfiled_proposal_can_be_amended')
            if packet.get('expected_registry_sha256')!=hashlib.sha256(canonical(existing)).hexdigest():
                raise ValueError('registry_changed_since_review')
            if name!=existing['name'] or aliases!=existing.get('aliases',[]) or outcome!='propose':
                raise ValueError('amendment_must_preserve_identity_membership_and_status')
            old=reviews(vault).get(family)
            if old and not {e['id'] for e in old['evidence']}<=set(ids):
                raise ValueError('amendment_must_retain_prior_evidence')
        discovered=queue(vault,family=family)
        if not discovered['cards']:raise ValueError('review_family_not_pending')
        card=discovered['cards'][0]
        if packet.get('family_signature')!=card['family_signature']:raise ValueError('review_family_changed')
        if not amend and not set(aliases)<=set(card['aliases']):raise ValueError('unreviewed_alias_scope')
        if not any(e['id'] in card['source_ids'] and e['disposition'] in ('member','history','open_item') for e in entries):
            raise ValueError('review_not_grounded_in_family')
        for entry,now in zip(entries,evidence(vault,ids)):
            if entry['sha256']!=now['sha256']:raise ValueError('review_source_changed')
        digest=hashlib.sha256(canonical(packet)).hexdigest()
        prior=reviews(vault).get(family)
        if prior and prior.get('packet_sha256')==digest:
            vault.conn.rollback();return dict(state='already_reviewed',review_node=prior['node_id'])
        data={**packet,'reviewer':by,'packet_sha256':digest}
        text=json.dumps(data,ensure_ascii=False)
        node=vault.write(MicroNode(session='project-review',kind='procedure',query='Project review: '+name,
            output_preview=text,episodic_full=text,model=by,tags=['project-review','project-review-row','registry',f'review-family:{family}']),commit=False)
        # The generic write gate may redact submitted prose. Never commit a
        # registry pointer to a review whose stored packet no longer verifies.
        stored=vault.conn.execute('SELECT output_preview FROM nodes WHERE id=?',(node.id,)).fetchone()
        try:
            unchanged=json.loads(stored[0])==data
        except (ValueError,TypeError):
            unchanged=False
        if not unchanged:raise ValueError('review_changed_by_write_gate; remove sensitive content and review again')
        nomination=None
        members=[c for e,c in zip(entries,current) if e['disposition'] in ('member','history','open_item')]
        summary=dict(nodes=len(members),sessions=len({e['session'] for e in members}),
            days=len({e['timestamp'][:10] for e in members}),accounts=sorted({e['account'] for e in members if e['account']}))
        if amend:
            state=dict(existing);state.pop('as_of',None)
            state.update(description=description,query_aliases=query_aliases,evidence=len(members),
                span=f"{summary['sessions']} sessions / {summary['days']} days",
                review=dict(node_id=node.id,family=family,summary=summary,
                    member_ids=[e['id'] for e in members],reference_ids=[e['id'] for e in entries if e['disposition']=='reference']))
            nomination=registry._write_row(vault,state,'REGISTRY '+existing['slug']+' — evidence review amended by '+by,commit=False).id
        elif outcome=='propose':
            nomination=registry.propose(vault,name,aliases=aliases,evidence=len(members),
                span=f"{summary['sessions']} sessions / {summary['days']} {'day' if summary['days']==1 else 'days'}",why=reason,
                by=by,description=description,query_aliases=query_aliases,review=dict(node_id=node.id,family=family,summary=summary,
                    member_ids=[e['id'] for e in members],reference_ids=[e['id'] for e in entries if e['disposition']=='reference']),commit=False)
            if nomination is None:raise ValueError('registry_refused_proposal')
        vault.conn.commit()
        return dict(state='amended' if amend else ('proposed' if nomination else 'reviewed'),review_node=node.id,proposal_node=nomination,summary=summary)
    except BaseException:
        vault.conn.rollback();raise
