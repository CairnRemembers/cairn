"""Read-only project card evidence; search aliases never determine membership."""
import json
import re


def find_project_names(vault, query):
    """Exact normalized name lookup, separate from the tag-gather lane."""
    from cairn.registry import rows
    from cairn.recall_context import normalized
    needle = normalized(query)
    if not needle:
        return []
    out = []
    for row in rows(vault).values():
        if row.get('status') not in ('proposed', 'revived', 'blessed'):
            continue
        names = [row.get('name', ''), row['slug']] + row.get('query_aliases', [])
        if any(isinstance(name, str) and normalized(name) == needle for name in names):
            out.append({'slug': row['slug'], 'name': row['name'], 'status': row['status'],
                        'description': concise_purpose(row)})
    return out


def concise_purpose(row):
    explicit = row.get('description')
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    why = row.get('why') or ''
    # Legacy why fields can be cut off at 300 characters. Use a complete short
    # sentence only; the full saved reason and review remain in Details.
    match = re.match(r'^(.+?[.!?])(?:\s|$)', why.strip())
    if match and len(match[1]) <= 180:
        return match[1]
    if len(why.strip()) <= 180 and why.rstrip().endswith(('.', '!', '?')):
        return why.strip()
    return 'Project proposal — review its purpose and evidence.'


def display_review(linked, reviewed):
    """(validated review | None, status) for ONE registry row. Only the review the row names,
    only while that review row is active, for the same family, with a well-formed summary.
    status: none | valid | unavailable | mismatch | malformed."""
    if linked is None:
        return None, 'none'
    if not isinstance(linked, dict) or not isinstance(linked.get('node_id'), str):
        return None, 'malformed'
    record = reviewed.get(linked['node_id'])
    if record is None:
        return None, 'unavailable'      # voided, never written, or failed verification
    if record.get('family') != linked.get('family'):
        return None, 'mismatch'
    summary = linked.get('summary')
    if not isinstance(summary, dict):
        return None, 'malformed'
    accounts = summary.get('accounts', [])
    if (any(type(summary.get(k)) is not int or summary[k] < 0 for k in ('sessions', 'days'))
            or not isinstance(accounts, list) or not all(isinstance(a, str) for a in accounts)):
        return None, 'malformed'
    return {'node_id': linked['node_id'], 'family': linked['family'],
            'summary': {'sessions': summary['sessions'], 'days': summary['days'],
                        'accounts': accounts}}, 'valid'


def registry_cards(vault):
    from cairn.registry import rows
    from cairn.project_review import reviews
    states = rows(vault)
    reviewed = reviews(vault, by_node=True)
    by_tag = {}
    for node in vault.conn.execute("SELECT id,tags FROM nodes WHERE status='active'"):
        try:
            tags = json.loads(node['tags'] or '[]')
        except (TypeError, ValueError):
            continue
        if not isinstance(tags, list):
            continue
        for tag in tags:
            if isinstance(tag, str):
                by_tag.setdefault(tag, set()).add(node['id'])
    cards = []
    for state in states.values():
        member_tags = [state['slug']] + state.get('aliases', [])
        matching = set().union(*(by_tag.get(tag, set()) for tag in member_tags))
        shown, status = display_review(state.get('review'), reviewed)
        review = reviewed[shown['node_id']] if shown else None
        reviewed_ids = {e['id'] for e in review['evidence']} if review else set()
        legacy = state.get('why') or ''
        # `review` is display-safe (validated or None); the registry's own pointer stays as
        # historical metadata in `registry_review`, never rendered as reviewed counts.
        cards.append({**state, 'review': shown, 'registry_review': state.get('review'),
                      'review_status': status, 'display_description': concise_purpose(state),
                      'review_reason': review.get('reason', legacy) if review else legacy,
                      'legacy_summary_truncated': len(legacy) >= 300 and not legacy.rstrip().endswith(('.', '!', '?')),
                      'matching_records': len(matching),
                      'other_matching_records': len(matching - reviewed_ids)})
    return sorted(cards, key=lambda state: -(state.get('evidence') or 0))
