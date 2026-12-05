"""
cairn/prompt_hook.py — UserPromptSubmit hook. Writes NOTHING to the vault.

Until 2026-10-29 this hook saved the prompt at send time, and the Stop hook
(turn_hook.py) swept for prompts it had missed, matching the two by the first
80 characters within a time window. That match had no identity: two different
turns with the same opening words could be taken for one and the second lost,
and the Desktop app's <system-reminder> in front of the owner's words made the
prompt text itself unreliable. The Stop sweep is now the ONE writer of a chat's
turns: it keys every saved turn on the transcript entry's own uuid, stamps the
entry's own time (so the feed still reads prompt -> actions -> reply), and
advances a durable cursor only after each save. A turn whose Stop never comes
is still in the transcript, where the next Stop (or a back-fill) finds it.

The hook stays registered so existing settings.json files keep working. It
must never block or slow a turn, prints nothing, and always exits 0.
"""
import sys


def main():
    try:
        sys.stdin.read()   # drain the event; nothing is written
    except Exception:
        pass
    sys.exit(0)


if __name__ == "__main__":
    main()
