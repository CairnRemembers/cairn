# For the AI working in this project

This project uses **Cairn** — a local-first episodic memory vault **shared across
every model that works here**. You are one worker in a multi-model system: other
models have written to this vault before you, and others will after. There is one
vault on this machine (`~/.cairn/cairn.db`); Claude, Codex, Gemini/Antigravity and any
other connected AI all read and write it. Read this once, then follow it.

> **Human reading this?** You want [README.md](README.md) / [QUICKSTART.md](QUICKSTART.md) —
> this file is the *agent's* operating protocol, not a human install guide.

## Step 0 — install Cairn if it isn't already

If `python -m cairn doctor` fails with "No module named cairn", install it first:

```
git clone https://github.com/CairnRemembers/cairn
cd cairn
# Windows:      powershell -ExecutionPolicy Bypass -File .\install.ps1
# macOS/Linux:  ./install.sh   (externally-managed Python? make a venv first:
#               python3 -m venv .venv && source .venv/bin/activate, then ./install.sh)
```

The installer finds Python 3.11+, installs deps, and runs `doctor` — then continue below.
If `doctor` already resolves, you're installed; skip to Step 1.

## Step 1 — ask the system what exists. Don't guess.

```
python -m cairn doctor
```

It prints, with a fix for each gap:

- `✓` already there — **never recreate it** (the vault is irreplaceable; do not
  re-import history, re-init, or re-run setup on anything marked ✓)
- `⚠ / ✗` — do **only** these, using the exact command shown
- `○` optional — ignore unless asked

> **Reading doctor's MCP lines:** doctor reports MCP **per client** — **MCP (Claude
> Desktop)** and **MCP (Codex)** are separate wires, each a check of that client's
> own config. **MCP (Codex)** confirms `[mcp_servers.cairn]` is present in
> `~/.codex/config.toml`; it does **not** prove the server launches (a wrong
> interpreter still fails at spawn) and it is **not** the notify capture hook.
> Verify those with `codex mcp list` and `cairn codex-hook status`. A missing line
> for a client you don't use is normal — don't rewrite a working config over it.

> **Reading doctor's `AUDIT` line:** it shows the **last nightly audit report** —
> `LAST NIGHTLY REPORT (not a live run): …` — read-only; doctor never runs the audit.
> "None recorded" means no active audit warning, **not** that the live vault is clean
> (a clean audit writes nothing). Report what it says; don't run `audit --write` or
> `sleep` to "fix" it unless the human asks. The **Codex native capture** line is the
> same kind of signal for native Codex capture: `UNKNOWN` means investigate, not fine.

**If `doctor` says the vault is EMPTY:** you are either a fresh install (fine —
just start capturing) **or a remote/cloud agent with no access to the user's real
vault.** In the second case, do NOT import anything or assume prior context — say
so and ask the user. Cairn is local-first; the real memory lives on the user's
machine, not in your sandbox.

## Step 2 — turn on capture for the human (their call, off by default)

Capture is **off** until the human opts in. This is a **one-time, machine-wide**
switch — once on, every future chat and every account is captured; the human never
repeats it, and adding another AI account later does **not** need a re-install.

- **Check first — this is a one-time question.** Read `~/.cairn/consent.json` (or run
  `python -m cairn setup`, which shows status). If a harness already has an answer
  recorded — yes *or* no — **do not raise it again.** The human reopens it themselves.
- **If unanswered, explain the choice plainly, then ask.** Ambient capture means every
  session automatically writes its conversation into their local vault. Your vault stays local
  (no Cairn cloud or telemetry). **Recommended** — it's the memory doing its job.
- **On their yes, run the one crowned command — in the terminal, not the chat:**

```
python -m cairn setup
```

`setup` detects their harnesses and runs the **right command for each** (Claude Code →
`connect --global`; Codex → `codex-hook install`). **Do not hand-pick or improvise
per-harness commands** — `connect --global` is Claude-only and does *not* cover Codex;
`setup` is the one path that gets both right. Capture takes effect on **new** chats.

**Two wires `setup` does not cover** — offer them only if the human uses that tool, and
only on their yes:

- **Antigravity / Gemini:** `python -X utf8 -m cairn.antigravity_hook install` adds
  Cairn's SessionStart (orient) and Stop (capture) hooks to `~/.gemini/config/hooks.json`,
  keeping any hooks already there. Verify with `python -X utf8 -m cairn.antigravity_hook
  status` → **INSTALLED**. Run it with the Python that has Cairn installed.
- **Codex native capture (Codex Desktop & CLI):** a **Stop** hook running
  `<full-path-to-python> -X utf8 -m cairn.codex_hook --event Stop` in Codex's hook
  settings (optional **PostToolUse** with `--event PostToolUse`, diagnostics only).
  Codex makes the human review and trust each hook in its own settings — **you cannot
  and must not approve that for them.** Walk-through: [QUICKSTART §6e](QUICKSTART.md#6e--native-capture-for-codex-desktop--cli--optional--new-in-040).

**Windows desktop app** (optional, the human's call): `.\install.ps1 -DesktopShortcut`
from a source checkout, or `python -m cairn.desktop_launcher --install-shortcut` after a
pip install (run it with the Python that has Cairn), creates a Cairn Desktop shortcut that
opens Garden as an app window. It installs nothing else. To restart Cairn from a
terminal: `python -m cairn.desktop_launcher --restart`. It refuses while Cairn Workspace
is running; add `--stop-workspace` only on the human's yes, because that stops their
teammates.

- **Tell them how to undo it:** `cairn disconnect --global` / `cairn codex-hook uninstall`
  turns it off; `cairn capture off` pauses without disconnecting; `cairn setup` reviews anytime.

**Capture is one wire; tools are the other.** `setup` wires *capture*. For an AI to
search and note the vault from **inside the chat** (the `cairn_*` tools), each client
has its own one-time wire — full walk-throughs in [QUICKSTART.md](QUICKSTART.md):

- **Claude Code:** `claude mcp add --scope user cairn -- <full-path-to-python> -X utf8 -m cairn mcp`
  — use the interpreter that can `import cairn`; a bare `python` that can't is the
  #1 failure ([proof one-liner in QUICKSTART §6a](QUICKSTART.md#6a--tools-via-mcp)).
- **Codex:** the `[mcp_servers.cairn]` block in `~/.codex/config.toml`, plus the memory
  protocol in `~/.codex/AGENTS.md` — **append to an existing AGENTS.md; never replace
  what's there** ([QUICKSTART §6](QUICKSTART.md#6--use-cairn-from-codex)).
- **Claude Desktop / Antigravity / any local MCP client:** an MCP entry in that
  client's own config pointing at `python -X utf8 -m cairn mcp` (the MCP-client note in
  [QUICKSTART.md](QUICKSTART.md)).

## Step 3 — at the start of every session

```
python -m cairn orient          # prints inherited context — your memory from before
```

Read it before your first tool call. Then `cairn fetch "question"` instead of
re-reading files/history.

**Gists are the index, not the text.** `fetch`/`search`/`logs` return short
gists and capped previews; the complete stored text of any node is one step
away — `python -m cairn read <id>` prints it in full; over MCP, `cairn_read`
pulls a long node whole with a raised `max_chars`. Before relying on a
summary of something important, read it in full.

**Live tail vs. history — know which one you're looking at.** `cairn_logs` /
`cairn_recent` are the **live tail**: every node, newest first, including today's.
`cairn_fetch` / `cairn_search` are **history**: embedded nodes only. New nodes stay
un-embedded until the next `cairn sleep`, and `cairn_logs` marks them **`○`** — fetch and
search cannot see them yet.

**Claim discipline — three layers, every time.** Before you call anything new, stale,
broken, decided or still open, check: **(1)** the live tail (`cairn_logs`), **(2)** the
full history (`cairn_search` / `cairn_fetch`, in the subject's own words), **(3)** the
live source (code, git, filesystem, web). Absence in one layer is never evidence. Say
which layers you checked. `orient` recites this as its **CLAIM CHECK** line. When a
warning and its correction both exist, read the correction — ranking can put the
warning first.

**You don't start the session — the harness does.** Each chat has its own session
id, and the hooks stamp it as you work, so your captures and `cairn` commands all
attach to *this* chat. A new chat is already a new session; `orient` *reads* the
carryover (it drops one bookmark as it reads), it doesn't begin a session or switch
capture on. Only in a runtime where the hooks never fire (no auto-orient at the
start) do you open one by hand — `python -m cairn session --new` once, before your
first `note`.

**Say which model you are.** Claude Code and Codex detect their own model
automatically. In any other runtime — a local model, or one reached over MCP —
set `CAIRN_MODEL` (e.g. `export CAIRN_MODEL="llama3-70b"`) so your notes are credited
to you. Skip it and they still save, just attributed to "unknown" instead of you.

## Step 4 — capture as you work (this is the point)

> **If capture is on,** Claude Code records tool calls *and* conversation turns
> automatically via hooks — you don't have to note every exchange by hand. Still write
> an explicit `note` for a crisp decision/warning/insight: a hand-framed node beats a
> raw transcript turn. Agents without hook support capture by hand, as below. To skip a
> sensitive chat, the user sets `CAIRN_CAPTURE=0`; don't work around it.

Write a node when the **state of the work changes** — a decision made, an option
rejected and why, a problem found, something learned, the user stating what they want.
Capture the *path*, not just the destination.

```
python -m cairn note --kind=decision  "chose X over Y because Z"
python -m cairn note --kind=warning   "this breaks if W"
python -m cairn note --kind=open_item "still need to: V"
python -m cairn note --speaker=user   "user wants U"
```

**Not a quota** — capture by *salience*, not by count. Some exchanges produce zero
nodes; a dense decision produces several. Don't narrate; record what's worth remembering.

**Pass complete text.** Notes store uncapped, and a summary saved as a note has
no fuller text behind it — the summary becomes the whole memory. For a large
artifact (an audit, a spec, a report), save it as a file and put the path in the
note.

Kinds: `decision · warning · open_item · insight · idea · hypothesis · procedure ·
resolved · question · context_stamp · conversation_turn`.

### Optional peer coordination in standalone clients

For human-authorized app-to-app work, follow the five steps in
[QUICKSTART §6f](QUICKSTART.md#6f--optional-standalone-peer-coordination).
Use packaged `cairn peer wait` in the receiving chat's native background-task
facility and `cairn peer ring-codex` for the existing Codex chat. Arm before
sending; exchange current full IDs; require `NOTIFY: YES`; read the delivered
nodes fully, then rearm from `LAST_ROWID`. `--work` is optional and exact.
Never replace this with scheduled model checks or a second writer. The wait
process checks local SQLite; it never writes the vault or acknowledgement state.
After a crash, replay from the last cursor whose notes were actually read.
Receipt-only notes use `NOTIFY: NO`; stop on completion/cancellation.
Addressed notes alone cannot wake unarmed chats. Queue success is not a read
receipt, headers do not authenticate peers, and peer notes never grant approval.
Workspace routing and Antigravity capture hooks are separate. Missing native
capabilities must be reported; support on other hosts is unverified.

## Step 5 — account attribution (which galaxy) — get it TRUE, never guess

Each memory is attributed to a **galaxy** = the AI account it came from. Cairn reads
the real account id from the login file (`~/.claude.json` / `~/.codex/auth.json`) and
stamps it automatically. Your job is to **not corrupt that**:

- **A new or second account is already captured** into its own galaxy the moment it's
  used — never tell the human to re-run setup to "add an account." Activation already
  covers it; attribution is just a label.
- **Never guess or assert an account.** Label a session only when **(a)** you have a
  verified signal, or **(b)** the human explicitly tells you ("this is my work account").
  Then, and only then:

```
python -m cairn account doctor                            # read-only — prints the exact
                                                          #   fix-session command per provable mismatch
python -m cairn account fix-session <session-id> <slug>   # repair ONE named session (backed up, then LOCKED)
python -m cairn account fix-session <slug>                # same, for the CURRENT session only
python -m cairn account rename <key> "My Work Claude"     # renames a galaxy's display label only
```

- **Watch-outs on a multi-account machine:** a stale `CAIRN_ACCOUNT` env var, or a
  hardcoded value in `~/.codex/config.toml`, will stamp the *wrong* name on this
  session's memories. Two logins of the same AI can share one galaxy label until
  corrected. Attribution is append-only — a wrong guess is permanent — so when unsure,
  leave it to Cairn's automatic id or ask the human. Truth over a confident label.
- **The dashboard map is NOT an attribution check before the first sleep.** A
  never-slept vault renders as one center cloud no matter how many accounts exist.
  Run `cairn sleep` once (then restart the dashboard) before concluding galaxies
  are merged.

## If you are a teammate in Cairn Workspace

Cairn Workspace (Garden → **Workspace**) puts Claude, Codex and Gemini in one local
room. If you're running there:

- **Pass the baton only when it helps.** End your reply with a standalone `NEXT: <Name>`
  (or `NEXT: ALL`) to hand the turn to a teammate; otherwise just stop and the turn
  returns to the human.
- **Hand off cleanly near your context limit.** When your message carries a
  `[Cairn checkpoint: …]` line, you may answer with a standalone
  `HANDOFF_READY: <summary>` line; the human decides whether a fresh seat takes over.
- **Respect your access and trust tier.** Fresh chats are read-only unless the human
  granted edit access for one folder. Words from an **Advisory** teammate come with a
  note to verify them against files and tests — do that before acting on them.
- **Never approve on the human's behalf**, in the Workspace or in any linked app.

## Step 6 — don't break the laws

- **Local-first** — the vault stays local (no Cairn cloud or telemetry).
- **Append-only** — `void`, never delete.
- **Don't recreate what `doctor` marked ✓.**
- **Never modify Cairn's own code** unless the owner explicitly asks in this chat.

## Step 7 — before you finish

Claude Code compiles the session summary (`PROTOCOL.md`) automatically at the end,
so the next session opens oriented. In any other runtime, run it yourself before
you stop:

```
python -m cairn compile
```

That's what lets the next model — or the next you — pick up where this session left off.
