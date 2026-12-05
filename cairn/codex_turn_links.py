"""Durable conversation ordering across worker and event-hook writers."""
from .codex_native import require


def predecessor(db,session,event_time,ordinal):
    require(type(ordinal) is int and ordinal>=0,"missing_message_ordinal")
    bound=db.execute("""SELECT b.node_id,b.event_time,b.full_ordinal FROM turn_bindings b
        JOIN nodes n ON n.id=b.node_id WHERE b.session=? AND n.session=?
        AND n.kind='conversation_turn'
        AND (b.event_time<? OR (b.event_time=? AND b.full_ordinal<?))
        AND n.timestamp<=? ORDER BY b.event_time DESC,b.full_ordinal DESC LIMIT 1""",
        (session,session,event_time,event_time,ordinal,event_time)).fetchone()
    # Pre-worker conversation nodes can have no binding. A strictly earlier
    # timestamp is safe; equal timestamps have no shared ordinal, so hold.
    legacy=list(db.execute("""SELECT n.id,n.timestamp FROM nodes n
        WHERE n.session=? AND n.kind='conversation_turn' AND n.status='active'
        AND n.timestamp<=? AND NOT EXISTS(SELECT 1 FROM turn_bindings b WHERE b.node_id=n.id)
        ORDER BY n.timestamp DESC,n.rowid DESC LIMIT 2""",(session,event_time)))
    if legacy and (bound is None or legacy[0][1]>=bound[1]):
        require(legacy[0][1]<event_time and
                (len(legacy)<2 or legacy[0][1]!=legacy[1][1]),"ambiguous_unbound_parent_order")
        return legacy[0][0]
    return bound[0] if bound else None


def tool_parent(db,session,turn):
    row=db.execute("""SELECT n.id FROM turn_bindings b JOIN nodes n ON n.id=b.node_id
        WHERE b.session=? AND b.turn_id=? AND n.session=? AND n.status='active'
        AND n.kind='conversation_turn' AND n.speaker IN ('agent','user')
        ORDER BY CASE n.speaker WHEN 'agent' THEN 0 ELSE 1 END,
        b.source_line DESC,b.full_ordinal DESC LIMIT 1""",(session,turn,session)).fetchone()
    require(row is not None,"missing_tool_parent")
    return row[0]
