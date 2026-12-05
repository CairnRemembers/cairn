"""Copy-only integration. The caller supplies trusted gate evidence and Codex recheck."""
from pathlib import Path
import time

import approval_match
import claude_target62
import native_snapshot


def collect(plan, *, gate, roots, projects, vault, registry, recheck_codex,
            question_id, answer_id, footer, clock=time.time):
    """The trusted integration reads footer from the CLAUDE.md canary.

    Never derive it from the transcript or plan. Keep the asking seat quiet
    during collection. All evidence belongs to the same attempt.
    """
    seats = plan["seats"]["claude"]
    for attempt in range(1, 4):
        try:
            source = native_snapshot.read_complete(seats["new"]["transcript"], projects)
        except native_snapshot.Held:
            if attempt == 3:
                raise
            continue
        evidence = _prove(source, seats, plan, gate, roots, projects, vault,
                          registry, recheck_codex, question_id, answer_id, footer, clock)
        try:
            native_snapshot.recheck(source)
        except native_snapshot.Held:
            if attempt == 3:
                raise
            continue
        return evidence


def _prove(source, seats, plan, gate, roots, projects, vault, registry,
           recheck_codex, question_id, answer_id, footer, clock):

    def same_snapshot(path, root):
        if Path(path) != Path(source.path) or Path(root) != Path(source.root):
            raise ValueError("Claude adapter requested a different approval source")
        return source

    claude = claude_target62.recheck(
        gate, seats["old"], seats["new"], roots=roots, projects=projects,
        vault=vault, registry=registry, reader=same_snapshot,
    )
    answer = approval_match.match(
        source.raw, plan, session_id=seats["new"]["transcript_session"],
        question_uuid=question_id, answer_uuid=answer_id, now=clock(), footer=footer,
    )
    codex = recheck_codex(plan)
    return {"approval": answer, "claude_target": claude, "codex_target": codex}
