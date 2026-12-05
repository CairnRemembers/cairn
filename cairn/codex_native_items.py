"""Store reviewed native operation fields, independently of wrapper parentage."""
from collections import Counter
import json
from .codex_native import Hold, require, sha
from .codex_event_store import field, write
from .vault import MicroNode
from .codex_turn_links import tool_parent
from . import tool_evidence

FIELDS = {
    "Wrapper": ("name", "input", "output"),
    "CommandExecution": ("command", "process_id", "cwd", "parsed_cmd", "source", "status", "aggregated_output", "exit_code", "duration"),
    "McpToolCall": ("server", "tool", "arguments", "status", "result", "duration",
                    "error", "environmentId", "pluginId", "readOnlyHint"),
    "FileChange": ("status", "changes", "stdout", "stderr"),
    "Extension": ("status", "name", "arguments", "result", "action", "durationMs", "kind", "query", "results"),
    "FunctionCallOutput": ("call_id", "name", "namespace", "output", "source_id", "source_form"),
}


def native_field(value):
    evidence, clean = tool_evidence.evidence(value, output=True)
    if clean is tool_evidence.ABSENT:
        return {"state": "partial", "reason": evidence.get("reason", "withheld")}
    return {"state": "full", "value": clean}


def save_items(db, session, turn, items, gaps):
    counts = Counter(item["id"] for item, _ in items)
    for item, position in items:
        db.execute("SAVEPOINT native_item")
        try:
            ident = item["id"]
            require(counts[ident] == 1, "duplicate_native_item")
            kind = item["type"]
            parent = tool_parent(db,session,turn)
            fields = FIELDS[kind]
            body = {key: native_field(item[key]) for key in fields if key in item}
            required = {"Wrapper": {"name", "input", "output"}, "CommandExecution": {"aggregated_output", "exit_code", "parsed_cmd"},
                        "McpToolCall": {"server", "tool", "arguments", "result"},
                        "FileChange": {"changes"}, "Extension": set(),
                        "FunctionCallOutput": {"output"}}[kind]
            if kind == "Extension" and not ({"result", "results"} & item.keys()):
                gaps.append(("native_missing_result", *position))
            for key in required - item.keys():
                gaps.append(("native_missing_"+key, *position))
            for key, value in body.items():
                if value["state"] != "full":
                    gaps.append(("native_field_"+key+"_"+value.get("reason", "partial"), *position))
            unknown = item.keys() - set(fields) - {"id", "type"}
            if unknown:
                gaps.append(("native_unknown_fields", *position[:3], len(unknown)))
            # Namespace separates wrapper records from individual native operations.
            namespace = "codex_native_output" if kind == "FunctionCallOutput" else "codex_native_tool"
            nid = sha(f"{namespace}|{session}|{ident}".encode())[:12]
            encoded = json.dumps(body, sort_keys=True, ensure_ascii=False)
            tags = ["codex", "writer:codex-hook", "ns:"+namespace, "tool:"+ident, "turn:"+turn]
            existing = db.execute("SELECT session,tool,tool_calls,tags,parent FROM nodes WHERE id=?", (nid,)).fetchone()
            if existing:
                require(tuple(existing[:3]) == (session,kind,encoded) and json.loads(existing[3]) == tags and existing[4] == parent, "native_item_conflict")
            else:
                write(db, MicroNode(id=nid,session=session,kind="tool_call",tool=kind,
                                    query=kind,tool_calls=encoded,tags=tags,speaker="tool",model="codex-tool",parent=parent))
        except (Hold, KeyError, TypeError, ValueError):
            db.execute("ROLLBACK TO native_item")
            gaps.append(("native_item_held", *position))
        db.execute("RELEASE native_item")
