"""Read one enrolled append-only rollout from its acknowledged byte boundary."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import time
from uuid import UUID

MAX_LINE = 2 * 1024 * 1024
MAX_BATCH = 8 * 1024 * 1024
MSG = re.compile(r"msg_(?:[0-9a-f]{16,128}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\Z")
ORIGINS = frozenset({("Codex Desktop", "vscode"), ("codex_exec", "exec"), ("codex-tui", "cli")})


def admitted_origin(payload):
    return (isinstance(payload, dict) and isinstance(payload.get("source"), str) and isinstance(payload.get("originator"), str)
            and (payload.get("originator"), payload["source"]) in ORIGINS
            and not any(payload.get(k) for k in ("parent_thread_id", "parent_session_id", "subagent_id")))


TOOL = re.compile(r"(?:call_|fc_|ctc_|fco_|exec-)[0-9a-f-]{12,128}\Z")


class Hold(Exception):
    """Only a fixed metadata reason may be supplied."""


def require(ok, reason):
    if not ok:
        raise Hold(reason)


def uuid_text(value):
    try:
        parsed = str(UUID(value))
    except (ValueError, AttributeError, TypeError):
        raise Hold("invalid_native_uuid") from None
    require(parsed == value, "noncanonical_native_uuid")
    return parsed


def timestamp(value):
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(instant.tzinfo is not None, "missing_timezone")
    return instant.astimezone(timezone.utc).isoformat()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def parse(line):
    require(len(line) <= MAX_LINE and line.endswith(b"\n"), "incomplete_or_large_row")
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate_json_key")
        return obj
    result = json.loads(line, object_pairs_hook=unique)
    require(isinstance(result, dict), "malformed_row")
    return result


@dataclass
class Position:
    offset: int
    line: int
    anchor: str
    turn: str | None
    model: str | None


def anchor_at(stream, offset):
    require(offset >= 0, "invalid_frontier")
    stream.seek(max(0, offset-4096))
    tail = stream.read(min(4096, offset))
    require(stream.tell() == offset and (not offset or tail.endswith(b"\n")), "frontier_truncated")
    return sha(tail)


def admit(stream, enrollment, session):
    if hasattr(stream, "verify"):
        stream.verify()
    else:
        st = os.fstat(stream.fileno())
        require(str(st.st_dev) == enrollment["device"] and str(st.st_ino) == enrollment["inode"], "source_replaced")
    header = parse(stream.readline(MAX_LINE+1))
    p = header.get("payload", {})
    require(isinstance(p, dict) and header.get("type") == "session_meta" and p.get("id") == session and
            p.get("creator_account_id") == enrollment["creator_account"] and
            p.get("creator_user_id") == enrollment["creator_user"] and
            admitted_origin(p),
            "source_identity_mismatch")
    require(enrollment["start_offset"] >= stream.tell(), "cutover_before_header")


def message(payload, row, position):
    role = payload.get("role")
    require(role in ("user", "assistant") and position.turn, "unbound_message")
    mid = payload.get("id")
    require(isinstance(mid, str) and MSG.fullmatch(mid), "missing_message_id")
    if role == "assistant":
        require(payload.get("phase") in ("final_answer","commentary"), "unverified_assistant_phase")
    require("status" not in payload or payload["status"] == "completed", "nonterminal_message")
    content = payload.get("content")
    expected = "input_text" if role == "user" else "output_text"
    require(isinstance(content, list) and content and all(isinstance(x, dict) and
            x.get("type") == expected and isinstance(x.get("text"), str) for x in content),
            "unsupported_message_content")
    text = "\n".join(x["text"] for x in content)
    require(text != "", "empty_message")
    return dict(mid=mid, turn=position.turn, speaker="user" if role=="user" else "agent",
                phase=payload.get("phase"), model="human" if role=="user" else position.model,
                text=text, event_time=timestamp(row["timestamp"]), line=position.line+1,
                full_ordinal=row.get("ordinal",position.line))


def native_parts(content, types):
    require(isinstance(content, list) and content and all(
        isinstance(block, dict) and block.get("type") in types and
        isinstance(block.get("text"), str) for block in content), "unsupported_message_content")
    return tuple(block["text"] for block in content)


def image_caption(text, count):
    """Remove Desktop's generated attachment header only on corroborated image messages."""
    text = text.replace("\r\n", "\n")
    if text.lstrip().startswith("# Files mentioned by the user:"):
        header, separator, caption = text.partition("\n## My request:\n")
        if not separator or "Image attachment: true" not in header.splitlines():
            return None
        text = caption
    # A changed wrapper must not expose a clipboard filename or temporary path.
    if re.search(r"(?i)(?:codex-clipboard-|[/\\](?:temp|tmp)[/\\]|%temp%|\$env:temp)", text):
        return None
    marker = "[1 image]" if count == 1 else f"[{count} images]"
    return "\n".join(part for part in (text.strip(), marker) if part)


def citation_suffix(citation):
    """Render only the reviewed structured citation shape; never strip markup."""
    if not isinstance(citation, dict) or set(citation) != {"entries", "rolloutIds"}:
        return None
    entries, rollouts = citation["entries"], citation["rolloutIds"]
    if not isinstance(entries, list) or not entries or not isinstance(rollouts, list):
        return None
    lines = ["<oai-mem-citation>", "<citation_entries>"]
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != {"path", "lineStart", "lineEnd", "note"}:
            return None
        path, note = entry["path"], entry["note"]
        if (not isinstance(path, str) or not path or not isinstance(note, str)
                or any(c in path + note for c in "\r\n<>\x00")
                or any(c in path for c in "|[]")
                or type(entry["lineStart"]) is not int or type(entry["lineEnd"]) is not int
                or not 0 < entry["lineStart"] <= entry["lineEnd"]):
            return None
        lines.append(f'{path}:{entry["lineStart"]}-{entry["lineEnd"]}|note=[{note}]')
    lines.extend(["</citation_entries>", "<rollout_ids>"])
    for rollout in rollouts:
        try:
            uuid_text(rollout)
        except Hold:
            return None
        lines.append(rollout)
    lines.extend(["</rollout_ids>", "</oai-mem-citation>"])
    return "\n".join(lines)


def citation_peer(msg, outer):
    """Accept exactly one metadata-backed suffix on the same native final."""
    if (msg["mid"] != outer["id"] or msg["turn"] != outer.get("turn")
            or msg["speaker"] != "agent" or outer["speaker"] != "agent"
            or msg["phase"] != "final_answer" or outer["phase"] != "final_answer"):
        return False
    suffix = citation_suffix(outer.get("memory_citation"))
    parts = outer["parts"]
    if suffix is None or not parts or any("<oai-mem-citation" in p or "</oai-mem-citation" in p for p in parts):
        return False
    return msg["parts"] == (*parts[:-1], parts[-1] + suffix)


def corroborate(messages, mirrors, gaps):
    """Retain verifiable peers and describe each withheld record by its own bytes."""
    from collections import Counter, defaultdict
    canonical = Counter(m["mid"] for m in messages)
    outer_ids = Counter(m["id"] for m in mirrors)
    by_content = defaultdict(list)
    by_id = defaultdict(list)
    for msg in messages:
        by_id[msg["mid"]].append(msg)
        # Only a native user.text block may corroborate a caption. Repeated
        # blocks deliberately add two candidates, even within one message.
        keys = [msg["parts"]]
        if msg.get("caption_blocks") is not None:
            keys = [(part,) for part in msg["caption_blocks"] if part]
        for parts in keys:
            by_content[(msg["speaker"],parts,msg["phase"])].append(msg)
    links = defaultdict(list)
    for outer in mirrors:
        key = (outer["speaker"],outer["parts"],outer["phase"])
        if outer["id"].startswith("msg_"):
            matches = [msg for msg in by_content[key] if msg["mid"] == outer["id"]]
            # Metadata always requires the verified suffix. A literal tag in
            # otherwise identical text can still use ordinary equality.
            candidates = by_id[outer["id"]]
            if outer.get("memory_citation") is not None or (not matches and any(
                    "<oai-mem-citation" in p or "</oai-mem-citation" in p
                    for msg in candidates if msg["speaker"] == "agent" for p in msg["parts"])):
                matches = [msg for msg in candidates if citation_peer(msg, outer)]
        elif outer["speaker"]=="user":
            try:
                uuid_text(outer["id"])
                matches = by_content[key]
            except Hold:
                matches = []
        else:
            matches = []
        if len(matches)==1 and outer_ids[outer["id"]]==1 and canonical[matches[0]["mid"]]==1:
            links[matches[0]["mid"]].append(outer)
        else:
            gaps.append(("unlinked_outer",*outer["bytes"]))
    kept = []
    for msg in messages:
        peers = links[msg["mid"]]
        if len(peers)==1:
            msg.update(outer_id=peers[0]["id"], outer_time=peers[0]["time"])
            if citation_peer(msg, peers[0]):
                # Preserve the complete canonical response (citation included)
                # through the existing redactor/storage gate. This alternate
                # is only for Stop comparison and is never separately stored.
                msg["stop_text"] = "\n".join(peers[0]["parts"])
            if msg.get("caption_blocks") is not None:
                caption = image_caption(peers[0]["parts"][0], msg["image_count"])
                if caption is None or peers[0]["image_count"] != msg["image_count"]:
                    gaps.append(("unverified_image_caption", *msg["bytes"]))
                    continue
                msg["text"] = caption
            kept.append(msg)
        elif msg["runtime"] and not peers and canonical[msg["mid"]]==1:
            kept.append(msg)
        else:
            gaps.append(("unlinked_message",*msg["bytes"]))
            gaps.extend(("ambiguous_projection",*p["bytes"]) for p in peers)
    return kept



# Reviewed transport fields are deliberately not copied as message/tool values.
# Unknown top-level response fields still receive an explicit byte gap.
REVIEWED_PAYLOAD_FIELDS = {'compacted/<absent>': ('compaction_response_id',
                        'first_window_id',
                        'latest_token_usage_record',
                        'message',
                        'previous_window_id',
                        'replacement_history',
                        'replacement_history_metadata',
                        'resume_metadata',
                        'retained_context',
                        'window_id',
                        'window_number'),
 'event_msg/item_completed': ('completed_at_ms',
                              'content_token_count',
                              'item',
                              'started_at_ms',
                              'thread_id',
                              'turn_id',
                              'type'),
 'event_msg/task_complete': ('completed_at',
                             'duration_ms',
                             'last_agent_message',
                             'root_turn_id',
                             'started_at',
                             'time_to_first_token_ms',
                             'turn_id',
                             'type'),
 'event_msg/task_started': ('collaboration_mode_kind',
                            'model_context_window',
                            'root_turn_id',
                            'started_at',
                            'turn_attribution',
                            'turn_id',
                            'type'),
 'event_msg/thread_settings_applied': ('thread_id', 'thread_settings', 'type'),
 'event_msg/token_count': ('info', 'rate_limits', 'type'),
 'event_msg/turn_aborted': ('completed_at',
                            'duration_ms',
                            'reason',
                            'root_turn_id',
                            'started_at',
                            'turn_id',
                            'type'),
 'response_item/additional_tools': ('id', 'role', 'tools', 'type'),
 'response_item/compaction': ('encrypted_content',
                              'id',
                              'internal_chat_message_metadata_passthrough',
                              'type'),
 'response_item/configuration_update': ('reasoning', 'type'),
 'response_item/custom_tool_call': ('call_id',
                                    'encrypted_content',
                                    'id',
                                    'input',
                                    'internal_chat_message_metadata_passthrough',
                                    'name',
                                    'status',
                                    'turn_id',
                                    'type'),
 'response_item/custom_tool_call_output': ('call_id',
                                           'id',
                                           'internal_chat_message_metadata_passthrough',
                                           'output',
                                           'turn_id',
                                           'type'),
 'response_item/function_call': ('arguments',
                                 'call_id',
                                 'id',
                                 'internal_chat_message_metadata_passthrough',
                                 'name',
                                 'namespace',
                                 'status',
                                 'turn_id',
                                 'type'),
 'response_item/function_call_output': ('call_id',
                                        'id',
                                        'internal_chat_message_metadata_passthrough',
                                        'name',
                                        'namespace',
                                        'output',
                                        'turn_id',
                                        'type'),
 'response_item/message': ('content',
                           'encrypted_content',
                           'id',
                           'internal_chat_message_metadata_passthrough',
                           'phase',
                           'role',
                           'status',
                           'turn_id',
                           'type'),
 'response_item/reasoning': ('encrypted_content',
                             'id',
                             'internal_chat_message_metadata_passthrough',
                             'summary',
                             'type'),
 'session_meta/<absent>': ('account_scoped',
                           'base_instructions',
                           'cli_version',
                           'context_window',
                           'creator_account_id',
                           'creator_user_id',
                           'cwd',
                           'history_mode',
                           'id',
                           'model_provider',
                           'multi_agent_version',
                           'originator',
                           'parent_thread_id',
                           'runtime_workspace_roots',
                           'session_id',
                           'source',
                           'subagent_history_start_ordinal',
                           'thread_source',
                           'timestamp'),
 'token_usage_record/<absent>': ('response_id',
                                 'root_turn_id',
                                 'session_id',
                                 'thread_id',
                                 'thread_token_usage',
                                 'turn_id',
                                 'turn_token_usage',
                                 'usage'),
 'turn_context/<absent>': ('active_permission_profile',
                           'approval_policy',
                           'approvals_reviewer',
                           'collaboration_mode',
                           'comp_hash',
                           'cwd',
                           'cyber_access_program',
                           'disabled_plugin_ids',
                           'effort',
                           'file_system_sandbox_policy',
                           'model',
                           'multi_agent_version',
                           'permission_profile',
                           'realtime_active',
                           'root_turn_id',
                           'sandbox_policy',
                           'summary',
                           'turn_id'),
 'world_state/<absent>': ('full', 'state')}

MESSAGE_ITEM_FIELDS = {
    "UserMessage": {"type", "id", "client_id", "content"},
    "AgentMessage": {"type", "id", "content", "phase", "delivery", "memory_citation", "questions"},
}


def output_item(payload, thread, turn, position, form):
    """An injected output is evidence, never an invented call or parent binding."""
    require(turn is not None and "output" in payload, "unbound_injected_output")
    require(payload.get("turn_id", turn) == turn, "output_turn_conflict")
    meta = payload.get("internal_chat_message_metadata_passthrough") or {}
    require(isinstance(meta, dict) and meta.get("turn_id", turn) == turn, "output_turn_conflict")
    # Item IDs and response offsets occupy separate namespaces. No content-based
    # merging of a response and its possible item mirror is claimed.
    native_id = payload.get("id")
    if form == "item":
        require(isinstance(native_id, str) and native_id, "missing_output_id")
        identity = native_id
    else:
        require(isinstance(payload.get("name"), str) and payload["name"], "unnamed_injected_output")
        identity = str(position[0])
    ident = "output-" + sha(f"{thread}|{turn}|{form}|{identity}".encode())
    result = {k:v for k,v in payload.items()
              if k not in ("type", "id", "turn_id", "internal_chat_message_metadata_passthrough")}
    result.update(type="FunctionCallOutput", id=ident, source_form=form)
    if "id" in payload:
        result["source_id"] = native_id
    return result

def stop_rows(stream, start, target_turn, thread, deadline, *, at_stop=False, last_assistant=None):
    """Return closed turn batches. Each permanent representation gap has a byte receipt."""
    require(start.turn is None and anchor_at(stream,start.offset)==start.anchor, "unsafe_turn_frontier")
    from .codex_source import size as source_size
    size=source_size(stream)
    limit=min(size,start.offset+MAX_BATCH)
    pos=begin=start
    turn=model=None
    seen_turns=set()
    messages,mirrors,complete,gaps=[],[],[],[]
    calls,outputs={},{}
    items=[]
    digest=hashlib.sha256()

    def finish(outcome):
        require(turn is not None,"unmatched_turn_end")
        kept=corroborate(messages,mirrors,gaps)
        for cid in calls.keys() ^ outputs.keys():
            gaps.append(("missing_tool_peer",*(calls.get(cid) or outputs[cid])[1]))
        return (turn,begin,pos,digest.hexdigest(),kept,outcome,calls,outputs,gaps,list(items))

    while stream.tell()<limit:
        require(time.monotonic()<deadline,"time_budget")
        offset=stream.tell()
        raw=stream.readline(limit-offset)
        if not raw.endswith(b"\n"):
            break  # A torn row or the bounded window ended mid-row.
        byte_info=(offset,len(raw),sha(raw),1)
        # Never decode oversized rows. Their length, location and digest are
        # accounted for inside the next corroborated terminal boundary.
        if len(raw)>MAX_LINE:
            kind,sub,p,row=None,None,{},{}
            gaps.append(("oversized_row",*byte_info))
        else:
            try:
                row=parse(raw)
                p=row.get("payload",{})
                require(isinstance(p,dict),"invalid_payload")
                kind,sub=row["type"],p.get("type")
            except (Hold,KeyError,ValueError,TypeError):
                kind,sub,p,row=None,None,{},{}
                gaps.append(("unreadable_record",*byte_info))
        if kind is not None:
            row_unknown = row.keys() - {"type", "timestamp", "payload", "ordinal", "metadata"}
            if row_unknown:
                gaps.append(("row_unknown_fields", *byte_info[:3], len(row_unknown)))
            reviewed = REVIEWED_PAYLOAD_FIELDS.get(str(kind)+"/"+str(sub if sub is not None else "<absent>"))
            if reviewed is None:
                gaps.append(("unreviewed_payload_type", *byte_info))
            else:
                unknown = p.keys() - set(reviewed)
                if unknown:
                    gaps.append(("payload_unknown_fields", *byte_info[:3], len(unknown)))
        if kind=="event_msg" and sub=="task_started":
            new=uuid_text(p.get("turn_id"))
            require(new not in seen_turns,"duplicate_turn_start")
            if turn is not None:
                complete.append(finish("missing_end"))
                if turn==target_turn:
                    return complete
                begin,digest=pos,hashlib.sha256()
                messages,mirrors,calls,outputs,gaps=[],[],{},{},[]
                items=[]
            seen_turns.add(new)
            turn,model=new,None
        elif kind=="turn_context":
            require(uuid_text(p.get("turn_id"))==turn,"ambiguous_turn_boundary")
            model=p.get("model")
        elif kind=="response_item" and sub=="message" and p.get("role") not in ("system","developer"):
            try:
                meta=p.get("internal_chat_message_metadata_passthrough") or {}
                require(all(t is None or t==turn for t in (meta.get("turn_id"),p.get("turn_id"))),
                        "message_turn_conflict")
                content=p.get("content")
                require(isinstance(content,list),"unsupported_message_content")
                visible=[block for block in content if isinstance(block,dict)
                         and block.get("type")==("input_text" if p.get("role")=="user" else "output_text")
                         and isinstance(block.get("text"),str)]
                withheld=len(content)-len(visible)
                images=sum(isinstance(block,dict) and block.get("type") in ("input_image","image")
                           for block in content)
                if images:
                    gaps.append(("images_withheld",*byte_info[:3],images))
                if withheld>images:
                    gaps.append(("nontext_withheld",*byte_info[:3],withheld-images))
                m=message(dict(p,content=visible),row,Position(pos.offset,pos.line,pos.anchor,turn,model))
                parts=native_parts(visible,{"input_text","output_text"})
                kinds=meta.get("content_item_kinds") or []
                allowed=("agents_md.instructions","environments.environment_context")
                runtime=(m["speaker"]=="user" and not withheld and len(kinds)==len(parts)
                         and all(k in allowed for k in kinds))
                require(runtime or not any(k in allowed for k in kinds),"mixed_runtime_message")
                if images and m["speaker"] == "user":
                    require(isinstance(kinds, list) and len(kinds) == len(content)
                            and all(isinstance(block, dict) and (
                                (kind == "user.text" and block.get("type") == "input_text"
                                 and isinstance(block.get("text"), str))
                                or (kind == "user.image" and block.get("type") in ("input_image", "image")))
                                for block, kind in zip(content, kinds)), "unverified_caption_shape")
                    m["caption_blocks"] = parts
                    m["image_count"] = images
                m.update(parts=parts,runtime=runtime,bytes=byte_info)
                messages.append(m)
            except (Hold,AttributeError,ValueError,TypeError,KeyError):
                gaps.append(("unverified_message",*byte_info))
        elif kind=="event_msg" and sub=="item_completed":
            try:
                require(turn and p.get("thread_id")==thread and p.get("turn_id")==turn,"outer_identity_conflict")
                item=p["item"]
                it=item.get("type")
                if it in ("UserMessage","AgentMessage"):
                    unknown = item.keys() - MESSAGE_ITEM_FIELDS[it]
                    if unknown:
                        gaps.append(("outer_unknown_fields", *byte_info[:3], len(unknown)))
                    ident=item.get("id")
                    require(isinstance(ident,str) and ident,"missing_outer_id")
                    content=item.get("content")
                    require(isinstance(content,list),"unsupported_outer")
                    visible=[b for b in content if isinstance(b,dict) and b.get("type") in ("text","Text")]
                    if len(visible)!=len(content):
                        gaps.append(("outer_nontext",*byte_info[:3],len(content)-len(visible)))
                    mirrors.append(dict(id=ident,speaker="user" if it=="UserMessage" else "agent",
                                        parts=native_parts(visible,{"text","Text"}),phase=item.get("phase"),
                                        turn=turn, memory_citation=item.get("memory_citation"),
                                        time=timestamp(row["timestamp"]),bytes=byte_info,
                                        image_count=sum(isinstance(b,dict) and b.get("type") in
                                                        ("image","Image","local_image","localImage","LocalImage") for b in content)))
                elif it == "FunctionCallOutput":
                    items.append((output_item(item,thread,turn,byte_info,"item"),byte_info))
                elif it in ("CommandExecution","McpToolCall","FileChange","Extension"):
                    ident=item.get("id")
                    require(isinstance(ident,str) and TOOL.fullmatch(ident),"missing_tool_id")
                    items.append((item,byte_info))
                elif it in ("Reasoning", "ContextCompaction"):
                    reviewed = {"id", "type"} | ({"raw_content", "summary_text"} if it == "Reasoning" else set())
                    unknown = item.keys() - reviewed
                    if unknown:
                        gaps.append(("outer_unknown_fields", *byte_info[:3], len(unknown)))
                else:
                    gaps.append(("unbound_outer_item",*byte_info))
            except (Hold,AttributeError,ValueError,TypeError,KeyError):
                gaps.append(("unverified_outer",*byte_info))
        elif (kind == "response_item" and sub == "function_call_output"
              and isinstance(p.get("name"), str) and p["name"]
              and (not isinstance(p.get("call_id"), str) or p["call_id"] not in calls)):
            try:
                items.append((output_item(p,thread,turn,byte_info,"response_item"),byte_info))
            except (Hold, AttributeError, ValueError, TypeError, KeyError):
                gaps.append(("unverified_injected_output", *byte_info))
        elif kind=="response_item" and sub in ("function_call","custom_tool_call",
                                                "function_call_output","custom_tool_call_output"):
            cid=p.get("call_id")
            inventory=outputs if sub.endswith("_output") else calls
            if not (turn and p.get("turn_id",turn)==turn and isinstance(cid,str) and TOOL.fullmatch(cid)):
                gaps.append(("unbound_tool",*byte_info))
            elif cid in inventory:
                gaps.append(("repeated_tool_record",*byte_info))
                inventory[cid]=(None,byte_info)
            else:
                inventory[cid]=(p,byte_info)
                if inventory is outputs and cid not in calls:
                    gaps.append(("orphan_output",*byte_info))
                    inventory[cid]=(None,byte_info)
        # Owner 2026-11-24: additional_tools is Desktop boilerplate; reasoning
        # remains private. Compaction is encrypted/internal state; configuration
        # updates are runtime configuration, not conversation. Unknown fields
        # were already receipted above, including on these known exclusions.
        elif kind=="response_item" and sub not in ("message","reasoning","additional_tools",
                                                 "compaction","configuration_update"):
            gaps.append(("unsupported_response",*byte_info))
        elif kind=="event_msg" and sub in ("exec_command_end","mcp_tool_call_end","patch_apply_end"):
            gaps.append(("unbound_nested_evidence",*byte_info))
        elif kind not in (None,"event_msg","response_item","compacted","world_state",
                          "token_usage_record","inter_agent_communication_metadata"):
            gaps.append(("unknown_record",*byte_info))
        digest.update(raw)
        end=stream.tell()
        pos=Position(end,pos.line+1,anchor_at(stream,end),None,None)
        if kind=="event_msg" and sub in ("task_complete","turn_aborted"):
            require(turn and uuid_text(p.get("turn_id"))==turn,"unmatched_turn_end")
            complete.append(finish("completed" if sub=="task_complete" else "aborted"))
            if turn==target_turn:
                return complete
            turn=model=None
            begin,digest=pos,hashlib.sha256()
            messages,mirrors,calls,outputs,gaps=[],[],{},{},[]
            items=[]
    require(complete or not at_stop or target_turn in seen_turns,"target_absent_or_beyond_budget")
    if at_stop and getattr(stream,"at_eof",True) and turn == target_turn and pos.offset == limit == size:
        batch = finish("completed_at_stop")
        final = [msg for msg in batch[4] if msg["phase"] == "final_answer"]
        if len(final) == 1 and (last_assistant is None or last_assistant == final[0]["text"]
                               or last_assistant == final[0].get("stop_text")):
            complete.append(batch)
    return complete
