"""Append native items to an existing, explicitly enrolled vault in the caller's transaction."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from . import redact, tool_evidence
from .codex_native import Hold, TOOL, require, sha
from .vault import MicroNode, Vault
from .codex_turn_links import predecessor, tool_parent

REDACTOR = "d414153d969a4b9863dd4d231537d13d52bc3566c7b4664c5643ce928ee737b8"


def write(db, node):
    # Use the existing write gate without opening/migrating a database or changing
    # its journal. The explicit session row and identity are owned by enrollment.
    require(not db.execute("SELECT 1 FROM nodes WHERE id=?", (node.id,)).fetchone(),
            "preexisting_unbound_node")
    vault = object.__new__(Vault)
    vault.conn = db
    vault.write(node, commit=False, preserve_session_identity=True)
    row = db.execute("SELECT * FROM nodes WHERE id=?", (node.id,)).fetchone()
    require(row is not None, "write_readback_failed")
    native = next(tag.split(":",1)[1] for tag in node.tags if tag.startswith(("tool:", "msg:")))
    db.execute("INSERT INTO codex_hook_writes VALUES(?,?,?,?)",
               (node.id,node.session,native,datetime.now(timezone.utc).isoformat()))
    return row


def save_message(db, session, m):
    namespace = "codex_item"
    mid, speaker, turn = m["mid"], m["speaker"], m["turn"]
    source_speaker = speaker
    if m.get("runtime"):
        speaker, m["model"] = "system", "codex-runtime"
    provenance = ("source_agent" if source_speaker=="agent" else
                  "runtime_input" if speaker=="system" else "user_role_unverified")
    nid = sha(f"{namespace}|{session}|{mid}|{speaker}".encode())[:12]
    clean = redact.scrub(m["text"])
    require(clean and (speaker=="user" or m["model"]), "missing_message_representation")
    digest = sha(clean.encode())
    ordinal = m["full_ordinal"]
    require(type(ordinal) is int and ordinal>=0,"missing_message_ordinal")
    summary = m.get("tool_summary")
    model = m["model"]
    label = "user" if speaker=="user" else model
    expected = f"{label} said: {clean}"
    old = db.execute("SELECT * FROM turn_bindings WHERE session=? AND id_namespace=? AND msg_id=?",
                     (session,namespace,mid)).fetchone()
    outer = m.get("outer_id")
    if outer and outer != mid:
        alt = db.execute("SELECT 1 FROM turn_bindings WHERE session=? AND id_namespace=? AND msg_id=?",
                         (session,namespace,outer)).fetchone()
        require(not alt,"existing_distinct_worker_projection")
    if outer:
        projection=(session,outer,mid,turn,m["outer_time"])
        db.execute("INSERT OR IGNORE INTO codex_hook_projection VALUES(?,?,?,?,?)",projection)
        found=db.execute("SELECT * FROM codex_hook_projection WHERE session=? AND outer_id=?",
                         (session,outer)).fetchone()
        require(found and tuple(found)==projection, "native_projection_conflict")
    if old:
        # Worker outer times, source selection and classifier versions belong to
        # their original receipts. Never reinterpret these as hook evidence.
        require(db.execute("SELECT 1 FROM codex_hook_writes WHERE node_id=? AND session=? AND native_id=?",
                           (nid,session,mid)).fetchone(), "worker_binding_needs_reconciliation")
        for key, value in dict(node_id=nid, turn_id=turn, speaker=speaker, source_model=model,
                               source_phase=m["phase"], event_time=m["event_time"],full_ordinal=ordinal,
                               source_speaker=source_speaker,provenance=provenance,
                               text_repr_sha256=digest, redactor_sha256=REDACTOR).items():
            require(old[key] == value, "message_binding_conflict")
        saved = db.execute("SELECT session,speaker,episodic_text,tool_calls,parent FROM nodes WHERE status='active' AND kind='conversation_turn' AND id=?", (nid,)).fetchone()
        require(saved and tuple(saved)==(session,speaker,expected,redact.scrub(summary),
                predecessor(db,session,m["event_time"],ordinal)), "bound_content_conflict")
        return
    legacy = db.execute("SELECT 1 FROM nodes n WHERE n.session=? AND n.kind='conversation_turn' "
                        "AND (EXISTS(SELECT 1 FROM json_each(n.tags) WHERE value IN (?,?,?)) "
                        "OR NOT EXISTS(SELECT 1 FROM json_each(n.tags) WHERE value LIKE 'turn:%')) AND NOT EXISTS "
                        "(SELECT 1 FROM turn_bindings b WHERE b.node_id=n.id) LIMIT 1",
                        (session,"turn:"+turn,"msg:"+mid,"msg:"+(outer or mid))).fetchone()
    require(not legacy,"legacy_turn_needs_reconciliation")
    tags = ["codex","conversation","writer:codex-hook",speaker,f"turn:{turn}",f"msg:{mid}","ns:codex_item"]
    tags.extend(["source-role:"+source_speaker,"provenance:"+provenance])
    if source_speaker=="user" and not m.get("runtime"):
        tags.append("user-role-unverified")
    if m["phase"]:
        tags.append("phase:"+m["phase"])
    node = MicroNode(id=nid,session=session,kind="conversation_turn",speaker=speaker,model=model,
                     timestamp=m["event_time"],query=clean[:2000],output_preview=clean[:400],
                     parent=predecessor(db,session,m["event_time"],ordinal),tool_calls=summary,
                     episodic_full=clean,tags=tags)
    saved = write(db,node)
    require(saved["episodic_text"] == expected and json.loads(saved["tags"]) == tags,
            "write_gate_changed_representation")
    require(saved["tool_calls"]==redact.scrub(summary),"write_gate_changed_tool_summary")
    db.execute("""INSERT INTO turn_bindings(node_id,session,id_namespace,msg_id,turn_id,speaker,
        text_repr_sha256,event_time,source_line,bound_at,redactor_sha256,source_model,source_phase,
        source_speaker,provenance,full_ordinal) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (nid,session,namespace,mid,turn,speaker,digest,m["event_time"],m["line"],
         datetime.now(timezone.utc).isoformat(),REDACTOR,model,m["phase"],source_speaker,provenance,ordinal))


def media(value):
    if isinstance(value, list):
        if value and all(type(x) is int and 0<=x<=255 for x in value):
            return True
        return any(map(media,value))
    if isinstance(value, dict):
        return (value.get("type") in ("input_image","image","image_url","audio","video","resource","blob")
                or any(k.lower() in ("base64","inputimages","imagedata","audiobase64","blob") or media(v)
                       for k,v in value.items()))
    if isinstance(value,str):
        stripped=value.strip()
        if stripped.startswith(("{","[")):
            try:
                return media(json.loads(stripped))
            except ValueError:
                pass
        return bool(re.search(r"data:(?:image|audio|video|application)/",stripped,re.I) or
                    re.search(r"[a-zA-Z0-9+/=_-]{256,}",stripped))
    return False


def field(value):
    if value is tool_evidence.ABSENT:
        return {"state":"partial","reason":"missing"}
    if media(value):
        return {"state":"partial","reason":"media_withheld"}
    status, clean = tool_evidence.evidence(value)
    if clean is tool_evidence.ABSENT or status.get("status")!="full":
        return {"state":"partial","reason":status.get("reason","withheld")}
    return {"state":"full","value":clean}


def save_tool(db, session, turn, p, source="post-tool-use"):
    parent = tool_parent(db,session,turn)
    require(not any(p.get(k) for k in ("agent_id","subagent_id","parent_tool_use_id")), "partial_child_identity")
    call = p.get("tool_use_id")
    require(isinstance(call,str) and TOOL.fullmatch(call), "partial_unbound_tool")
    name = p.get("tool_name")
    require(isinstance(name,str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,180}",name) and
            redact.scrub(name)==name, "partial_tool_name")
    result_keys = [k for k in ("tool_response","tool_result") if k in p]
    output = (field(p[result_keys[0]]) if len(result_keys)==1 else
              {"state":"partial","reason":"ambiguous" if result_keys else "missing"})
    body = {"input":field(p.get("tool_input",tool_evidence.ABSENT)), "output":output}
    for key in ("error","is_error","isError","status"):
        if key in p:
            body[key] = field(p[key])
    # A result can be a structured MCP error inside a successful transport.
    # Preserve it. Only recognized and consistent status fields prove an outcome.
    flags = []
    ambiguous = len(result_keys)!=1
    result = p[result_keys[0]] if len(result_keys)==1 else None
    for container in (p, result if isinstance(result,dict) else {}):
        for key in ("is_error","isError"):
            if key in container:
                if type(container[key]) is bool:
                    flags.append(container[key])
                else:
                    ambiguous=True
        if "status" in container:
            status=container["status"]
            if status in ("ok","success","completed","error","failed"):
                flags.append(status in ("error","failed"))
            else:
                ambiguous=True
        if container.get("error"):
            flags.append(True)
    ambiguous = ambiguous or len(set(flags))!=1 or result is None
    quality = "partial" if ambiguous or any(x["state"]!="full" for x in body.values()) else "full"
    encoded = tool_evidence.canonical(body)
    nid = sha(f"codex_tool|{session}|{call}|tool".encode())[:12]
    tags = ["codex","writer:codex-hook","ns:codex_tool","tool:"+call,"turn:"+turn,"coverage:"+quality]
    tags.append("source:"+source)
    saved = db.execute("SELECT * FROM nodes WHERE id=?",(nid,)).fetchone()
    if saved:
        require(saved["parent"]==parent,"tool_parent_conflict")
        require(saved["status"]=="active" and db.execute(
            "SELECT 1 FROM codex_hook_writes WHERE node_id=? AND session=? AND native_id=?",
            (nid,session,call)).fetchone(), "partial_unverified_tool_writer")
        old_tags=json.loads(saved["tags"])
        if "source:native-log" in old_tags and source=="post-tool-use":
            require(saved["session"]==session and "turn:"+turn in old_tags and saved["tool"]==name
                    and json.loads(saved["tool_calls"])==body,"partial_late_hook_disagrees")
            return "partial" if "coverage:partial" in old_tags else quality
    else:
        saved = write(db,MicroNode(id=nid,session=session,kind="tool_call",tool=name,
                                   query=name,tool_calls=encoded,tags=tags,speaker="tool",model="codex-tool",parent=parent))
    require((saved["session"],saved["kind"],saved["tool"],saved["tool_calls"],json.loads(saved["tags"]))
            == (session,"tool_call",name,encoded,tags),"tool_binding_or_content_conflict")
    return quality
