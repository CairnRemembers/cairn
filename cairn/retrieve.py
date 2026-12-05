"""
cairn/retrieve.py — the token-saving layer (Karpathy/Graphify pattern, for memory).

Two halves:

  INGEST — pull project files into the vault as searchable chunks
           (kind='file_chunk', cold tier). Code/docs/configs become
           queryable memory instead of files an AI must re-read.

  FETCH  — the retrieval primitive an AI calls INSTEAD of reading the repo:
           one query → a compact, token-budgeted context pack. Top hits
           verbatim, the rest as gists. Replaces the "re-read 20k tokens
           every session" tax with a targeted ~1k-token answer.

Local, zero external calls. The embeddings do the work.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

from cairn.vault import Vault, MicroNode

# What to ingest — source/docs/config. Binaries and build noise skipped.
INGEST_EXT = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".md", ".txt", ".json",
    ".html", ".css", ".sql", ".sh", ".yaml", ".yml", ".toml", ".rs",
    ".go", ".java", ".c", ".cpp", ".h", ".rb", ".php", ".vue", ".svelte",
}
SKIP_DIRS = {
    "node_modules", ".git", "__pycache__", ".venv", "venv", "dist",
    "build", ".next", ".cache", "target", ".idea", ".vscode", "media",
}
MAX_FILE_BYTES = 400_000   # skip giant generated files
CHUNK_CHARS    = 1400      # ~350 tokens/chunk — precise retrieval granularity
PREVIEW_CHARS  = 1800


def _chunk(text: str, path: str) -> list[str]:
    """
    Split a file into retrieval chunks at natural boundaries:
    markdown headings, then blank-line blocks, then hard windows.
    """
    text = text.replace("\r\n", "\n")
    if path.endswith(".md"):
        parts = re.split(r"\n(?=#{1,4}\s)", text)
    else:
        parts = re.split(r"\n\s*\n", text)

    chunks, buf = [], ""
    for p in parts:
        if len(buf) + len(p) < CHUNK_CHARS:
            buf += ("\n\n" if buf else "") + p
        else:
            if buf.strip():
                chunks.append(buf)
            while len(p) > CHUNK_CHARS:
                chunks.append(p[:CHUNK_CHARS])
                p = p[CHUNK_CHARS:]
            buf = p
    if buf.strip():
        chunks.append(buf)
    return [c for c in chunks if c.strip()]


def ingest_path(
    root: Path,
    vault: Optional[Vault] = None,
    project: Optional[str] = None,
    dry_run: bool = False,
) -> dict:
    """
    Ingest a file or directory into the vault as file_chunk nodes.

    Idempotent per (path, mtime): unchanged files skip; changed files void
    their old chunks and re-add — the vault always reflects current code,
    and history stays archived (append-only invariant intact).
    """
    v = vault or Vault()
    root = Path(root)
    project = project or (root.name if root.is_dir() else root.parent.name)

    files: list[Path] = []
    if root.is_file():
        files = [root]
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for fn in filenames:
                p = Path(dirpath) / fn
                if p.suffix.lower() in INGEST_EXT:
                    files.append(p)

    report = {"files": 0, "chunks": 0, "skipped": 0, "updated": 0,
              "project": project}

    for f in files:
        try:
            if f.stat().st_size > MAX_FILE_BYTES:
                report["skipped"] += 1
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
        except Exception:
            report["skipped"] += 1
            continue

        rel      = str(f)
        mtime    = int(f.stat().st_mtime)
        file_tag = f"file:{rel}"

        existing = v.conn.execute(
            "SELECT id, tags FROM nodes WHERE status='active' AND tags LIKE ?",
            (f'%"{file_tag}"%',)
        ).fetchall()
        if existing:
            if any(f'"mtime:{mtime}"' in (e["tags"] or "") for e in existing):
                report["skipped"] += 1
                continue
            for e in existing:           # file changed → retire stale chunks
                v.void(e["id"], source="file-reindex")
            report["updated"] += 1

        chunks = _chunk(text, rel)
        report["files"] += 1
        report["chunks"] += len(chunks)
        if dry_run:
            continue

        for i, ch in enumerate(chunks):
            v.write(MicroNode(
                session        = f"files-{project}",
                kind           = "file_chunk",
                query          = f"{f.name} [{i+1}/{len(chunks)}]: " + ch[:300],
                output_preview = ch[:PREVIEW_CHARS],
                model          = "ingest",
                memory_tier    = 2,   # cold — retrieval-only, never floods injection
                tags           = ["file", file_tag, f"mtime:{mtime}",
                                  f"ext:{f.suffix.lower().lstrip('.')}", project],
            ))

    return report


def _strong_neighbors(v: Vault, node_ids: list[str], limit: int = 6) -> list[dict]:
    """
    Graph-RAG hop: the strongest precomputed edges out of the top hits.
    A query lands on a node; what that node is WIRED to is often the answer's
    other half (the decision behind the turn, the warning next to the plan).
    Returns neighbor rows not already in node_ids, best edge first.
    """
    if not node_ids:
        return []
    seen = set(node_ids)
    qmarks = ",".join("?" * len(node_ids))
    rows = v.conn.execute(f"""
        SELECT src, dst, weight FROM edges
        WHERE type = 'semantic' AND tier = 'strong'
          AND (src IN ({qmarks}) OR dst IN ({qmarks}))
        ORDER BY weight DESC LIMIT 40
    """, node_ids + node_ids).fetchall()

    out, picked = [], []
    for r in rows:
        nb = r["dst"] if r["src"] in seen else r["src"]
        if nb in seen:
            continue
        seen.add(nb)
        picked.append((nb, float(r["weight"])))
        if len(picked) >= limit:
            break
    if not picked:
        return []
    qmarks = ",".join("?" * len(picked))
    found = {n["id"]: n for n in (dict(x) for x in v.conn.execute(
        f"SELECT id, kind, session, gist, query, tags FROM nodes "
        f"WHERE id IN ({qmarks}) AND status = 'active'",
        [p[0] for p in picked]))}
    for nid, w in picked:
        if nid in found:
            n = found[nid]
            n["edge_weight"] = w
            out.append(n)
    return out


def _current_session() -> str:
    f = Path.home() / ".cairn" / "last_session.txt"
    try:
        return f.read_text().strip() if f.exists() else ""
    except Exception:
        return ""


def _session_origin(v, session_id, cache):
    """(account, harness) for a session id, cached per pack. (None, None) when
    unknown — provenance is decoration, never a hard dependency."""
    if not session_id:
        return (None, None)
    if session_id in cache:
        return cache[session_id]
    acct = harn = None
    try:
        row = v.conn.execute(
            "SELECT account, harness FROM sessions WHERE id=?",
            (session_id,)).fetchone()
        if row:
            acct, harn = row["account"], row["harness"]
    except Exception:
        pass                      # pre-migration vaults have no such columns
    cache[session_id] = (acct, harn)
    return (acct, harn)


def _origin_label(acct, harn):
    """'account/harness' provenance tag; '' when nothing is known (honest
    'unknown' — we never invent an origin)."""
    return "/".join(p for p in (acct, harn) if p)


# The ranking engine (vault.query_episodic) scores each hit as a weighted blend
# of these four raw signals. Carrying them through makes a top result explainable
# — "recent + keyword" vs "genuinely similar" — instead of a bare opaque number.
_COMPONENT_KEYS = ("score_cosine", "score_recency", "score_keyword", "score_import")


def _components(d: dict):
    """Copy the per-hit ranking components that are ACTUALLY present, at full
    precision. Missing stays missing (the keyword fallback emits none; legacy
    packs have none) — we never default to 0, so a real 0.0 is distinguishable
    from 'not measured'. Returns None when the hit carries no components."""
    c = {k: d[k] for k in _COMPONENT_KEYS if isinstance(d.get(k), (int, float))}
    return c or None


def drift_pack(
    query: str,
    vault: Optional[Vault] = None,
    hops: int = 3,
    k: int = 10,
    session: Optional[str] = None,
) -> dict:
    """
    The creative complement to fetch_pack. fetch answers "what's relevant?" —
    strong ties, same topic. drift answers "what's ADJACENT that I'd never
    think to ask for?" — it walks the precomputed edge graph outward from the
    query's best hits, preferring medium/weak semantic ties that CROSS topic
    communities. Granovetter: new ideas arrive through weak ties; the strong
    ones only know what you already know.

    Scoring per hop: edge_weight x tier_mult x community_mult x hop_decay.
      tier_mult      weak 1.0 / medium 0.9 / strong 0.5  (penalize the obvious)
      community_mult 1.5 crossing a topic boundary / 0.7 staying home
      hop_decay      0.8 per hop

    Pure graph walk on the edges table — no model, no embedding call. Runs
    on anything (the NPU/Pi story). Results are receipted in the attention
    ledger as channel='drift'; cited drift hits are confirmed creative leaps.
    """
    TIER_MULT = {"weak": 1.0, "medium": 0.9, "strong": 0.5}
    HOP_DECAY = 0.8
    CROSS, HOME = 1.5, 0.7

    v = vault or Vault()
    seeds = v.query_episodic(query, k=5)
    seed_ids = [s["id"] for s in seeds if s.get("id")]
    if not seed_ids:
        return {"query": query, "results": [], "seeds": []}

    adj: dict = {}
    comm: dict = {}
    for r in v.conn.execute(
            "SELECT src, dst, tier, weight FROM edges WHERE type='semantic'"):
        w = float(r["weight"] or 0.5) * TIER_MULT.get(r["tier"], 0.8)
        adj.setdefault(r["src"], []).append((r["dst"], w))
        adj.setdefault(r["dst"], []).append((r["src"], w))
    for r in v.conn.execute(
            "SELECT id, community FROM nodes WHERE community IS NOT NULL"):
        comm[r["id"]] = (r["community"] or "").partition("|")[0]

    seed_set = set(seed_ids)
    best: dict = {}      # node -> (score, hop, via)
    frontier = {sid: 1.0 for sid in seed_ids}
    for hop in range(1, hops + 1):
        nxt: dict = {}
        for nid, score in frontier.items():
            for nb, w in adj.get(nid, []):
                if nb in seed_set:
                    continue
                boundary = CROSS if comm.get(nb) != comm.get(nid) else HOME
                s = score * w * boundary * HOP_DECAY
                if s > best.get(nb, (0,))[0]:
                    best[nb] = (s, hop, nid)
                    nxt[nb] = max(nxt.get(nb, 0.0), s)
        frontier = nxt
        if not frontier:
            break

    ranked = sorted(best.items(), key=lambda kv: -kv[1][0])[:k]
    if not ranked:
        return {"query": query, "results": [],
                "seeds": [s.get("gist") or (s.get("query") or "")[:60]
                          for s in seeds[:3]]}

    qmarks = ",".join("?" * len(ranked))
    # Resolve ALL ranked neighbors regardless of status. A voided node isn't
    # dead — it was once recorded, may since have been corrected or was a
    # misunderstanding — and it's still a real connection worth surfacing. We
    # filtered on status='active' here before, which meant a void node in the
    # top-k silently vanished and could leave an active neighbor unreturned.
    # Now every present neighbor comes back, carrying its status so the surface
    # can label the historical ones (only a truly absent row — no body — is
    # skipped). The walk itself is unchanged.
    rows = {r["id"]: r for r in v.conn.execute(
        f"SELECT id, kind, status, session, gist, query, community FROM nodes "
        f"WHERE id IN ({qmarks})",
        [nid for nid, _ in ranked])}

    origin_cache: dict = {}
    results = []
    for nid, (score, hop, via) in ranked:
        r = rows.get(nid)
        if not r:
            continue
        acct, harn = _session_origin(v, r["session"], origin_cache)
        results.append({
            "id":      nid,
            "kind":    r["kind"],
            "status":  r["status"],
            "source":  (r["session"] or "")[:40],
            "gist":    r["gist"] or (r["query"] or "")[:90],
            "topic":   (r["community"] or "").partition("|")[2],
            "score":   round(score, 3),
            "hops":    hop,
            "origin":  _origin_label(acct, harn),
        })

    v.record_shown([r["id"] for r in results], channel="drift",
                   session=(session or _current_session()), trigger=query[:80])

    try:
        ann = v.relation_annotations([r["id"] for r in results])
        for r in results:
            if r["id"] in ann:
                r["relation"] = ann[r["id"]]
    except Exception:
        pass

    return {"query": query, "results": results,
            "seeds": [s.get("gist") or (s.get("query") or "")[:60]
                      for s in seeds[:3]]}


def render_drift(pack: dict) -> str:
    """Render a drift pack — adjacent-possible context, clearly labeled."""
    lines = [
        f'# cairn wander: "{pack["query"]}"',
        "# weak-tie walk — adjacent ideas, NOT direct answers. The unseen",
        "# connections live here: different topics, faint edges, old sessions.",
        "",
    ]
    if pack.get("seeds"):
        lines.append("wandering out from: " + " | ".join(pack["seeds"]))
        lines.append("")
    if not pack["results"]:
        lines.append("(nothing to wander to — vault may need `cairn edges` rebuilt)")
        return "\n".join(lines)
    for r in pack["results"]:
        topic = f" [{r['topic']}]" if r["topic"] else ""
        tag = f"  · {r['origin']}" if r.get("origin") else ""
        retired = r.get("status") and r["status"] != "active"
        mark = " ⟲ retired" if retired else ""
        lines.append(f"~ [{r['kind']}]{mark}{topic} {r['gist']}")
        lines.append(f"    {r['hops']} hop(s) out, wander score {r['score']} "
                     f"(id {r['id']}){tag}")
        if retired:
            lines.append(f"    ⚠ status={r['status']} — a past connection that "
                         f"may no longer hold (kept as history, not deleted).")
        if r.get("relation"):
            lines.append(f"    {r['relation']}")
    return "\n".join(lines)


def _raw_components(comp: dict) -> str:
    """Compact display of the raw (UNWEIGHTED) ranking signals, rounded for the
    eye only. '' when none were measured. Never claims they sum to the rank."""
    if not comp:
        return ""
    order = (("sim", "score_cosine"), ("rec", "score_recency"),
             ("kw", "score_keyword"), ("imp", "score_import"))
    parts = [f"{lbl} {comp[key]:.2f}" for lbl, key in order if key in comp]
    return ("; raw: " + ", ".join(parts)) if parts else ""


def _scoped_neighbors(v, node_ids, scope, limit=6):
    if not node_ids:
        return []
    marks = ','.join('?' for _ in node_ids)
    clause, args = scope
    # Scope and dedup precede LIMIT, so out-of-scope edges cannot displace hits.
    rows = v.conn.execute(f"""
        SELECT nodes.*, max(e.weight) AS edge_weight FROM edges e JOIN nodes
        ON nodes.id=CASE WHEN e.src IN ({marks}) THEN e.dst ELSE e.src END
        WHERE e.type='semantic' AND e.tier='strong'
        AND (e.src IN ({marks}) OR e.dst IN ({marks}))
        AND nodes.id NOT IN ({marks}) AND {clause}
        GROUP BY nodes.id ORDER BY edge_weight DESC, nodes.id LIMIT ?
    """, node_ids * 4 + args + [limit]).fetchall()
    return [dict(r) for r in rows]


def _packed_source(v, d, origin_cache, project=None):
    import json
    try:
        tags = json.loads(d.get('tags') or '[]') if isinstance(d.get('tags'), str) else d.get('tags', [])
    except (ValueError, TypeError):
        tags = []
    tags = tags if isinstance(tags, list) else []
    members = [t[7:] for t in tags if isinstance(t, str) and t.startswith('member:')]
    acct, harn = _session_origin(v, d.get('session'), origin_cache)
    source = next((t[5:] for t in tags if isinstance(t, str) and t.startswith('file:')),
                  d.get('session') or 'memory')
    return {
        'id': d['id'], 'kind': d.get('kind'), 'source': source,
        'session': d.get('session'), 'speaker': d.get('speaker') or 'unknown',
        'account': acct, 'project': project, 'timestamp': d.get('timestamp'),
        'origin': _origin_label(acct, harn), 'model': d.get('model'),
        'source_event': None,  # No verified event identifier exists in this schema.
        'derivation': 'consolidated_members' if 'consolidated' in tags else 'unknown',
        'source_ids': members, 'lineage_status': 'recorded_tags_unverified' if members else 'unknown',
        'evidence_status': 'source_statement_not_truth_or_permission',
        'status': d.get('status'), 'indexing': 'unembedded' if d.get('embedding') is None else 'embedded',
        'retrieval': d.get('retrieval', 'semantic_or_keyword'),
        'gist': d.get('gist') or (d.get('query') or '')[:90],
        'text': '', 'text_status': 'gist_only',
        'score': round(d.get('score', 0), 3),
        'components': _components(d),
        'relations': [],
    }


def fetch_pack(query: str, vault: Optional[Vault] = None, budget_tokens: int = 2500,
               k: int = 20, channel: str = 'fetch', account: Optional[str] = None,
               session=None, *, session_id=None, project=None, as_of=None, include_void=False,
               max_bytes=None, include_fresh=True) -> dict:
    """Scoped candidate assembly with bounded correction hydration.

    k counts semantic/fallback candidates; fresh union adds at most min(k,4).
    budget_tokens is an estimate (4 UTF-8 bytes/token), not tokenizer accounting.
    max_bytes optionally imposes an exact rendered UTF-8 byte cap. All rendered
    headers, provenance, relation labels and bodies consume that same cap.
    empty_render flags zero-evidence packs; a bounded notice is rendered when
    it fits. evidence_rows counts results, corrections and linked evidence.
    """
    v = vault or Vault()
    if include_void:
        raise ValueError('Archived retrieval is not supported by this runtime.')
    cap = max(0, int(budget_tokens) * 4)
    if max_bytes is not None:
        cap = min(cap, max(0, int(max_bytes)))
    from cairn import recall_context as rc
    scope = rc.scope_clause(session_id, account, project, as_of, include_void)
    hits = rc.scoped_hits(v, query, k, scope, scoped=any(x is not None for x in (session_id, account, project, as_of)), include_fresh=include_fresh)
    if not rc.coordination_query(query):
        hits.sort(key=rc.coordination)
    project_context = rc.project_context(v, query, scope, as_of=as_of)
    # Fresh candidates are additive; protect the original semantic top-k.
    raw = {d['id']: d for d in hits}
    ordered = list(raw)
    relation_ids = []
    relation_map = {}
    frontier = ordered[:8]
    # Two hops catch correction-of-correction; bounded expansion is disclosed.
    for depth in range(2):
        incoming = v.incoming_relations(frontier)
        next_frontier = []
        for nid in frontier:
            for relation, rid in incoming.get(nid, []):
                row = v.conn.execute('SELECT * FROM nodes WHERE id=? AND ' + scope[0],
                                     [rid] + scope[1]).fetchone()
                if row is None:
                    # Do not leak identifiers from another account/project/time.
                    if not scope[1]:
                        exists = v.conn.execute('SELECT 1 FROM nodes WHERE id=?', (rid,)).fetchone()
                        if not exists:
                            relation_map.setdefault(nid, []).append({'type': relation, 'id': rid, 'body_status': 'unavailable'})
                    continue
                relation_map.setdefault(nid, []).append({'type': relation, 'id': rid, 'body_status': 'not_packed'})
                if rid not in raw and len(relation_ids) < 8:
                    raw[rid] = dict(row)
                    relation_ids.append(rid)
                    next_frontier.append(rid)
                elif rid in raw and rid not in frontier:
                    next_frontier.append(rid)
        frontier = list(dict.fromkeys(next_frontier))[:8]
        if not frontier:
            break
    neighbor_ids = []
    for d in _scoped_neighbors(v, ordered[:6], scope):
        if d['id'] not in raw:
            raw[d['id']] = d
            neighbor_ids.append(d['id'])
    cache = {}
    rows = {nid: _packed_source(v, d, cache, project) for nid, d in raw.items()}
    from cairn.attribution import annotations as attribution_annotations
    for nid, label in attribution_annotations(v.conn, list(rows)).items():
        rows[nid]['attribution_supplement'] = label
    for nid, relations in relation_map.items():
        rows[nid]['relations'] = list({(r['type'], r['id']): r for r in relations}.values())
        # Preserve the existing structured fetch annotation for API callers,
        # using only relations that survived the explicit retrieval scope.
        words={'corrects':'corrected by','supersedes':'superseded by','resolves':'resolved by',
               'narrows':'scope narrowed by','applies-after':'later state in','conflicts-with':'conflicts with'}
        rows[nid]['relation']='; '.join(f"{words.get(r['type'],'related source')} [{r['id']}]" for r in rows[nid]['relations'])
    pack = {'query': query, 'results': [], 'linked': [], 'corrections': [],
            'tokens_est': 0, 'count': 0, 'omitted': 0, 'budget_bytes': cap,
            'coverage': 'bounded: fresh<=4/256 lexical rows; relation<=8/two hops; graph<=6',
            'as_of': as_of, 'include_void': include_void, 'project_context': rc.render_context(project_context, int(cap * .4))}
    def measure():
        current = {r['id']: r for g in ('results', 'corrections', 'linked') for r in pack[g]}
        for row in current.values():
            for relation in row['relations']:
                if relation['body_status'] != 'unavailable':
                    target = current.get(relation['id'])
                    relation['body_status'] = target['text_status'] if target else 'not_packed'
        return len(render_pack(pack).encode('utf-8'))
    # Reserve explicit follow-up evidence immediately after its source, before
    # unrelated hits spend the budget. This is not a truth/rank override: only
    # already-hydrated, scope-checked relations participate, and older evidence
    # remains. One admission attempt per ID also bounds cycles/shared targets.
    groups = {nid: group for group, ids in
              [('results', ordered), ('corrections', relation_ids), ('linked', neighbor_ids)]
              for nid in ids}
    attempted = set()
    def admit(nid):
        if nid in attempted or nid not in groups:
            return
        attempted.add(nid)
        group = groups[nid]
        pack[group].append(rows[nid])
        if measure() > cap:
            pack[group].pop()
            pack['omitted'] += 1
        for relation in relation_map.get(nid, []):
            admit(relation['id'])
    for nid in ordered + relation_ids + neighbor_ids:
        admit(nid)
    # Correction body priority applies equally when it was already a normal hit.
    related = [r['id'] for rels in relation_map.values() for r in rels]
    priority = list(dict.fromkeys(related + ordered + relation_ids + neighbor_ids))
    packed = {r['id']: r for group in ('results', 'corrections', 'linked') for r in pack[group]}
    for nid in priority:
        if nid not in packed:
            continue
        d, row = raw[nid], packed[nid]
        # ingest_path stores the actual file chunk in output_preview; its
        # episodic text is a lossy query/preview synthesis, not the source body.
        if d.get('kind') == 'file_chunk' and d.get('output_preview'):
            body = d['output_preview']
        else:
            body = max((d.get(field) or '' for field in
                        ('query', 'output_preview', 'episodic_text')), key=len)
        row['text'] = body[:PREVIEW_CHARS]
        row['text_status'] = 'stored_preview' if len(body) <= PREVIEW_CHARS else 'truncated_preview'
        if measure() > cap:
            row['text'], row['text_status'] = '', 'gist_only'
    for row in packed.values():
        for relation in row['relations']:
            target = packed.get(relation['id'])
            if target:
                relation['body_status'] = target['text_status']
    # Updating status labels can cost bytes; remove body upgrades, then rows,
    # deterministically until the complete serialized rendering fits.
    for nid in reversed(priority):
        if measure() <= cap:
            break
        if nid in packed:
            packed[nid]['text'], packed[nid]['text_status'] = '', 'gist_only'
    for group in ('linked', 'corrections', 'results'):
        while pack[group] and measure() > cap:
            pack[group].pop()
            pack['omitted'] += 1
    pack['evidence_rows'] = sum(len(pack[g]) for g in ('results', 'corrections', 'linked'))
    if not pack['evidence_rows'] or measure() > cap:
        pack['empty_render'] = True
    pack['count'] = len(pack['results'])
    pack['rendered_bytes'] = measure()
    pack['tokens_est'] = (pack['rendered_bytes'] + 3) // 4
    shown = [r['id'] for g in ('results', 'corrections', 'linked') for r in pack[g]]
    pack['context_source_ids'] = ([] if pack.get('empty_render') else
        rc.context_source_ids(project_context, pack['project_context']))
    shown = list(dict.fromkeys(shown + pack['context_source_ids']))
    if pack.get('empty_render'):shown=[]
    v.record_shown(shown, channel=channel, session=(session or _current_session()), trigger=query[:80])
    return pack


def render_pack(pack: dict) -> str:
    """One budgeted reader view, including all evidence and provenance labels."""
    if pack.get('empty_render'):
        notice = '# No evidence rows were packed.'
        return notice if len(notice.encode('utf-8')) <= pack.get('budget_bytes', 0) else ''
    lines = [f"# cairn fetch: {pack['query']}",
             '# Source statements; relation claims establish neither truth nor permission.',
             '# ' + pack.get('coverage', ''),
             f"# omitted candidates: {pack.get('omitted', 0)}"]
    if pack.get('project_context'):
        lines.append(pack['project_context'])
    if pack.get('as_of'):
        lines.append(f"# created as of {pack['as_of']}; archived evidence={pack['include_void']}")
    for group in ('results', 'corrections', 'linked'):
        for r in pack.get(group, []):
            lines.append(f"## [{r['id']}] {r['kind']} ({group}; {r['text_status']})")
            origin = f" · {r['origin']}" if r.get('origin') else ''
            lines.append(f"time={r['timestamp']} speaker={r['speaker']}{origin} indexing={r['indexing']}")
            if r['source_ids']:
                lines.append('recorded member IDs (unverified independence): ' + ','.join(r['source_ids']))
            for rel in r['relations']:
                # incoming_relations stores the resolver on its TARGET row.
                phrase = {
                    'corrects': 'corrected by', 'supersedes': 'superseded by',
                    'resolves': 'resolved by', 'narrows': 'scope narrowed by',
                    'applies-after': 'later state in', 'conflicts-with': 'conflicts with',
                }.get(rel['type'], 'related source')
                lines.append(f"relation claim: {rel['type']}; this source {phrase} [{rel['id']}] ({rel['body_status']})")
            if r.get('attribution_supplement'):
                lines.append(r['attribution_supplement'])
            lines.append(r['text'] or r['gist'])
    return '\n'.join(lines)
