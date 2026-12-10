# Cairn Remembers — Field Manual

> **The complete human manual.** New here? The [README](README.md) gets you running in
> ~5 minutes; this is the deep reference for when you want every option and fix.

> **Build knowledge. Leave signals.**
> Tools for modern explorers. Local-first memory for you and your AI.

A cairn is a stack of stones that marks a trail for whoever comes next. This one
marks the trail of your *thinking* — every decision, dead end, and reason becomes
a node you (and any connected model) can find again, across sessions and across model
generations. **Your vault stays local** (no Cairn cloud, no account, no telemetry; cloud
AI models still receive the prompts and retrieved notes you send them, while a fully local
model and tool setup keeps everything on your machine).

---

## Before you set out
- **Python 3.11+** — check with `python --version`
- ~**1.5 GB** free disk — mostly PyTorch (the CPU build; the installer avoids the multi-GB CUDA stack). The ~90 MB default embedder model downloads once, on first use
- **Windows:** if any output looks garbled, prefix commands with `python -X utf8 -m cairn …`
  (the console needs UTF-8 to print Cairn's maps). The installer already does this for you.

---

## 1 · Install — one command
From the `cairn` folder:

**Windows**
```powershell
.\install.ps1
```
> If Windows blocks it with *"running scripts is disabled on this system,"* run:
> `powershell -ExecutionPolicy Bypass -File .\install.ps1`

**macOS / Linux**
```bash
./install.sh
```
> Downloaded the ZIP instead of `git clone`? The run bit can be stripped — use
> `bash install.sh` (or `chmod +x install.sh` first).

Prefer to do it by hand? That's all the script does:
```bash
# Linux / WSL: CPU-only PyTorch first, or pip pulls a ~4.6 GB CUDA stack you
# don't need (GPU build? install your torch first — it's kept). macOS: skip this line.
pip install torch --index-url https://download.pytorch.org/whl/cpu

pip install -e ".[all]"      # the package + embedder + dashboard
```
Lighter builds: `".[embeddings]"` (no dashboard) · `".[dashboard]"` (no embedder).

Your **vault auto-creates** at `~/.cairn/` on first run — no cloud, no sign-in. Cairn
separates each AI login into its own local **galaxy**; it reads the login you already
have (nothing to register).

---

## 2 · Verify the wiring
```bash
python -m cairn doctor   # 'cairn doctor' also works once your PATH picks up the new command
```
One glance confirms everything's in place — package, dependencies, the vault, the
embedder, capture scope. It ends with **`all set.`** when you're good. Run it any
time something feels off; it's always the first move.

Two lines are worth knowing by name:
- **`AUDIT`** — the **last nightly audit report**, read-only (`LAST NIGHTLY REPORT (not a
  live run): …`). Doctor never runs the audit itself; `cairn sleep` does. "None recorded"
  means no active audit warning — a clean audit writes nothing, so it is not proof that
  the live vault is clean.
- **`Codex native capture`** — health of the native Codex capture (§6e): last evidenced
  write plus recent failures and partials. `UNKNOWN` means "go look", not "fine".

---

## 3 · Open the brain
```bash
cairn dashboard          # → http://127.0.0.1:7331
```
A fresh vault shows an empty galaxy — that's correct, you haven't left any signals
yet. **Galaxy** (the Brain) is the full map; **garden** (`/garden`) is the
human-readable Hub / Book / Index, plus **Workspace** (§8). Header plaques jump
between Garden, Brain and Workspace in one click. On Windows you can make all of this a
desktop app (§9).

---

## 4 · Leave your first signal
```bash
cairn note --kind=decision "chose SQLite over Postgres — local-first, zero ops"
cairn fetch "what did I decide about the database"
```
`fetch` is token-budgeted recall; `cairn wander "<topic>"` walks the weak ties for
serendipity. Everything list-like returns **gists** — an index, not the text; print any
node in full with `cairn read <id>` (add `--max-chars=N` to dial depth).

---

## 5 · Turn on ambient memory  *(optional — off by default)*
Let Cairn capture as you work with an AI, instead of noting everything by hand:

| Scope | Command | Captures |
|---|---|---|
| **🌍 Everywhere** *(recommended)* | `cairn connect --global` | every Claude Code chat on this machine |
| **This project** | `cairn connect` | every Claude Code chat in this repo |
| **Off** (default) | — | only what you `cairn note` |

Most people want **Everywhere** — one command, every chat, nothing to repeat (`cairn
setup` picks it for you). A connected session **auto-orients** at the start, **records
as it works** — the conversation *and* the tools it runs, grouped under each turn — and
**compiles + embeds** at the end. Per-project and global are mutually exclusive; `cairn
doctor` flags a conflict. Reverse anytime: `cairn disconnect [--global]`.

> **This scope is Claude Code only.** Codex has its own switch — `cairn codex-hook
> install` (or let `cairn setup` do both). `connect --global` does not capture Codex.
> Antigravity / Gemini has its own too (§7); `cairn setup` does not wire it.

**Privacy controls** — not every chat belongs in your brain:
- Skip one chat — set `CAIRN_CAPTURE=0` in that shell before launching:
  PowerShell `$env:CAIRN_CAPTURE="0"` · cmd `set CAIRN_CAPTURE=0` · bash/zsh `export CAIRN_CAPTURE=0`.
- Pause everywhere: `cairn capture off` (resume: `cairn capture on`).
- Secrets are scrubbed before write (append-only, fail-closed).

> Using **Claude Desktop or any other local MCP client**? Point your client's MCP config
> at `python -m cairn mcp` — command = the Python your install used, args =
> `-X utf8 -m cairn mcp` — and you get all nine as native tools — `cairn_orient /
> fetch / search / recent / read / logs / wander / note / project_review`. Same shape as the Codex
> block in [§6a](#6a--tools-via-mcp), adapted to your client's config format.
> Using **OpenAI Codex**? See [§6](#6--use-cairn-from-codex).

---

## 6 · Use Cairn from Codex
**OpenAI Codex** (desktop app + CLI) connects to the vault **five separate ways** —
each opt-in, each independent (wiring one does not wire the others):

1. **Tools over MCP** (§6a) — the nine `cairn_*` tools, native in Codex.
2. **Live capture** (§6b) — the `notify` hook records the turns Codex fires `notify`
   for, as they happen (deduped by turn id).
3. **The `AGENTS.md` protocol** (§6c) — makes Codex *use* memory without being asked.
4. **Plain-chat import** (§6d) — `import codex-sessions` files your conversational chat.
5. **Native hooks** (§6e) — Codex's lifecycle hooks let Cairn read the native session
   record of Codex Desktop and the Codex CLI.

### 6a · Tools via MCP
Add this to `~/.codex/config.toml`:

```toml
[mcp_servers.cairn]
command = '<full-path-to-python>'
args = ["-X", "utf8", "-m", "cairn", "mcp"]
startup_timeout_sec = 30
tool_timeout_sec = 120
default_tools_approval_mode = "approve"
```

- `<full-path-to-python>` — the interpreter that can `import cairn` (the one your
  install used; with a venv that's `<repo>\.venv\Scripts\python.exe` on Windows,
  `<repo>/.venv/bin/python` on macOS/Linux). On Windows use forward slashes or
  escaped backslashes inside the quotes. **A bare `python` is the #1 failure:** if
  that interpreter can't import cairn, the server dies at launch and the tools
  simply never appear. Prove the path first:

  ```
  <full-path-to-python> -X utf8 -c "import cairn; print(cairn.__file__)"
  ```
- `-X utf8` — required on Windows so the server can print Cairn's Unicode output.
- `default_tools_approval_mode = "approve"` — lets Codex call the tools without a
  per-call approval popup, which would otherwise auto-cancel in a headless run.

**Restart Codex** (fully quit the desktop app, or start a new CLI thread) so it
re-reads the config and launches the server.

**Smoke test:** in a Codex chat, ask it to *call the `cairn_orient` tool*. A fresh
vault returns an empty-but-valid digest — that's success. You now have all nine:
`cairn_orient`, `cairn_fetch`, `cairn_search`, `cairn_recent`, `cairn_read`,
`cairn_logs`, `cairn_wander`, `cairn_note`, `cairn_project_review`.

> **What `cairn doctor` tells you here.** Doctor reports **MCP (Codex)** on its own
> line — it confirms `[mcp_servers.cairn]` is present in your `~/.codex/config.toml`.
> It does **not** prove the server launches (a wrong interpreter still fails) or that
> the notify hook is installed, so still confirm with the smoke test, `codex mcp
> list`, and `cairn codex-hook status`.

### 6b · Live capture  *(optional — off by default)*
Wrap Codex's `notify` hook so notify-fired turns (agentic/computer-use turns and
filtered backstage helper events) are captured as `conversation_turn` nodes (session
`codex-<thread-id>`, tagged `codex` + `conversation`), no manual noting. What Codex
fires `notify` for is **version-dependent** — current builds fire per turn (plain
conversation included); older builds fired only on agentic/computer-use turns. Whatever
`notify` sees lands live and deduped; for a comprehensive sweep of everything on disk,
use `import codex-sessions` (§6d below). `cairn_note` remains the on-demand path for salience:

```bash
python -X utf8 -m cairn codex-hook install
```

- **Wraps, never replaces** — if you already had a `notify` command, it keeps
  running (it's replayed after capture). `config.toml` is backed up once first.
- **Fail-safe by design** — capture can never break or delay Codex; any failure is
  logged and the turn is skipped.
- **Reverse it:** `python -X utf8 -m cairn codex-hook uninstall` restores the exact
  original notify.
- **Check it:** `python -X utf8 -m cairn codex-hook status` shows whether it's
  installed, the current notify line, and the tail of the debug log.

**Live test:** run one turn in Codex, then `python -X utf8 -m cairn codex-hook status`
(or `python -m cairn fetch "codex"`) to see the captured turns.

### 6c · The `AGENTS.md` protocol
A global `~/.codex/AGENTS.md` makes Codex orient at session start, fetch before
answering personal/history questions, and write salience notes tagged `codex`.
Create the file if it doesn't exist; **if it does, append this block to the end —
never replace what's already there** (your other global rules live in it too):

```markdown
# Cairn memory protocol — MANDATORY in every session

You have nine Cairn MCP tools: `cairn_orient`, `cairn_fetch`, `cairn_search`,
`cairn_recent`, `cairn_read`, `cairn_logs`, `cairn_wander`, `cairn_note`,
`cairn_project_review`. Cairn is the owner's local,
append-only, cross-model memory vault. Other AI sessions read and write the same
vault you do. Your job in EVERY chat: use it like a native.

## FIRST ACTION — before answering the user's first message
Call `cairn_orient`. Then begin your first reply with one line:
`[cairn: oriented — N nodes]` so the owner can see the protocol is live.
Do this in every new chat, unprompted, even for casual questions.

## READ — reach into memory before guessing
Call `cairn_fetch` BEFORE answering whenever the user asks about:
- their life, history, preferences, vehicles, family, purchases, projects
- anything that happened in past sessions (any model's)
- prior decisions, plans, or "what was I doing with X"
Never answer "I don't know about your personal context" without fetching first.
Use `cairn_wander` when brainstorming; `cairn_recent` for "what's been going on".

## READ DEEPER — gists are the index, not the text
`search`/`recent`/`logs`/`wander` return short gists; `fetch` returns capped
previews. The COMPLETE stored text of any node is one call away: `cairn_read`
with the id(s) (`max_chars` dials depth). Before relying on a summary of
something that matters — an audit, a decision, "what did X say" — read the
full node. Never quote a gist as if it were the whole record.

## WRITE — cairn_note without being asked, when these happen
- The user states a DECISION, preference, or plan → kind=decision
- The user shares a durable FACT about their life/work → kind=insight
- A problem gets diagnosed or solved → kind=resolved
- A risk, gotcha, or mistake is discovered → kind=warning
- Something is left unfinished / to do → kind=open_item
- A question is raised but not answered → kind=question

Rules for every note:
- tags MUST include `"codex"` plus topical tags (e.g. `"cairn"`, `"trucks"`).
  The codex tag is your provenance stamp — never omit it.
- One note per salient moment. Not a transcript: a casual chat may deserve
  0 notes; a working session may deserve 5. Capture when the STATE of things
  changed, not every message.
- Write notes in plain, complete sentences with concrete specifics.
  GOOD: "User decided to hold the X build until after launch; protocol-only
  for now." BAD: "talked about stuff."
- Capture SILENTLY — do NOT announce each note. A `[cairn: noted]` on every
  reply is UI noise; the owner sees what's captured in the dashboard. One
  `[cairn: oriented — N nodes]` at the START of a session is plenty
  — never a marker per message.

## NEVER
- Never delete/overwrite memory — impossible by design (append-only). If a
  memory is wrong, write a correcting note (kind=warning) that names the
  wrong node's id.
- Never send vault contents to any external service beyond your own context.
- Never modify Cairn's code (your Cairn checkout) unless the owner explicitly
  asks in the current chat.

## If the owner says "follow your Cairn protocol"
That means you have drifted: immediately cairn_orient, re-read this file's
rules, and resume the READ/WRITE habits above.
```

### 6d · Full plain-chat capture  *(optional — `import codex-sessions`)*
The notify hook (§6b) captures turns live as Codex fires `notify`; this command is the
comprehensive backfill. Your Codex conversation is written to
`~/.codex/sessions/**/rollout-*.jsonl` — this command reads those (READ-ONLY) and files
them as `conversation_turn` nodes, deduped
against the hook so the two never double-capture.

```bash
python -X utf8 -m cairn import codex-sessions            # dry-run: scope + counts, writes nothing
python -X utf8 -m cairn import codex-sessions --apply    # write the new-going-forward turns
```

- **Dry-run by default** — prints threads/turns/date-span and changes nothing. Review
  the numbers, then re-run with `--apply` (a reversible manifest is saved to `~/.cairn/`
  first; imported nodes are append-only and can be voided).
- **Forward-only by default** — the first `--apply` sets a watermark, so existing
  history stays on disk untouched. To also pull older chat, add `--history-from=YYYY-MM-DD`
  — it imports turns dated *on or after* that date (a lower bound), up to the current
  watermark. (`--include-before` is a backward-compatible alias for the same option,
  kept despite its misleading name.)
- **Windows long paths** — very deeply-nested session files can exceed the 260-char
  path limit; Cairn uses extended-length paths so they still import. (A file that
  still hits a read error mid-stream is counted as a truncated file — re-run to finish;
  dedup makes that safe.)
- **Attribution** — `--account=NAME` stamps + locks the account. The store has no
  per-record account id, so everything is attributed to one account: a second OpenAI
  login on the same machine can't be told apart (a documented known limit).

### 6e · Native capture for Codex Desktop & CLI  *(optional — new in 0.4.0)*
Codex also runs **lifecycle hooks**. Pointed at Cairn, they let Cairn read the native
session record of the **Codex Desktop app** and the **Codex CLI** directly, from the
last acknowledged position — so a missed or re-fired hook never double-writes.

Add these in Codex's hook settings (global user config), using the same
`<full-path-to-python>` as §6a; Codex asks you to review and trust each hook before it
runs:

| Event | Command | Role |
|---|---|---|
| **Stop** | `<full-path-to-python> -X utf8 -m cairn.codex_hook --event Stop` | captures the finished turn |
| **PostToolUse** *(optional)* | `<full-path-to-python> -X utf8 -m cairn.codex_hook --event PostToolUse` | diagnostics only — never ingests the transcript |

- **Admitted sources only:** Codex Desktop and the Codex CLI's main threads; subagent
  threads are left out. Anything outside the enrolled session folders is refused.
- **Fail-closed:** an oversized or malformed record is skipped and counted, never guessed.
- **Honest labels:** new Codex tool-call nodes are attributed `codex-tool`, not an
  invented model name.
- **Visible health:** `orient` and `cairn doctor` each print a **Codex native capture**
  line — last evidenced write, failures and partials in the last 24 h.

The Codex→vault paths, kept distinct: `cairn_note` = salience · `notify` = live
per-turn capture · native hooks = record-level capture (§6e) · `import codex-sessions`
= comprehensive deduped backfill.

### 6f · Optional standalone peer coordination

For human-authorized app-to-app work, use a native doorbell, **not scheduled
model checks**. Workspace Collaborate/Pass uses its own routing. These helpers
do not change it, start another agent, or grant approval.

1. **Exchange current full chat IDs.** Codex exposes `CODEX_THREAD_ID`; use the
   Claude session ID supplied by its current runtime/metadata (and the Desktop
   ID if available). Never copy a predecessor's IDs. Both peers agree on the
   task and verify their native background-task/queue capabilities.
2. **Arm before sending.** In Claude's own native background-task facility
   (Claude Code Bash: `run_in_background: true`), run:
   `cairn peer wait --me <full-id[,alias]> --from <full-peer-id[,alias]> --after now`.
   Wait for `READY` and share its cursor. Optional `--work "Task label"` adds an
   exact filter, shown in `READY`. `now` means the startup high-water mark;
   it deliberately ignores older notes. No hidden lookback or model timer.
3. **Write an addressed note** using `cairn_note`, a salient kind (for example
   `open_item`), and your provenance/topic tags. Keep this header at the start:

   ```text
   WORK: Task label
   FROM: Codex (<full-native-id>)
   TO: Claude (<full-native-id>; <optional-full-alias>)
   REPLY_TO: <source-node-id>
   NOTIFY: YES
   RETURN_REQUIRED: YES
   ---
   The result is ready. Read it in full within the already authorized scope.
   ```

   Omit `REPLY_TO` for the first message and omit unused aliases. Full UUIDs,
   optionally prefixed `local_`, are required; labels/prefixes are not IDs.
4. **Ring the actual recipient.** The armed Claude receiver exits on the note;
   its native background-task completion returns control to that Claude chat.
   To notify Codex, run `cairn peer ring-codex --thread <full-uuid> --node <note-id>`.
   It queues a short note pointer to that existing chat. **Queued is not read.**
   An addressed note alone does not wake an unarmed chat. Never launch a headless
   `claude --resume` or another writer for an already open chat.
5. **Read, acknowledge, rearm.** Read every `DOORBELL` node in full with
   `cairn_read`, then rearm with `--after <LAST_ROWID>` before substantive work.
   Retain the last acknowledged cursor in the chat's handoff. The helper writes
   no acknowledgement state: after a crash before reading, reuse the earlier
   cursor and expect replay. Use `NOTIFY: NO` on receipt-only notes to prevent
   ping-pong. Stop the background task on completion/cancellation; Ctrl-C exits
   130 without advancing any durable cursor. Other failures exit 2 visibly.

The receiver checks local read-only SQLite every three seconds; **this is local
I/O, not periodic model turns or an OS event-only implementation**. It rejects
self, transcript, derived, malformed and non-notifying notes. Matching is exact
for full `--me`/`--from` IDs; headers are routing declarations, not authenticated
identity or human permission. Redacted routing IDs fail visibly; never shorten
them to bypass a mismatch. `--db <path>` selects an explicit vault for testing.
Keep the cursor paired with that vault. No database initialization or migration
occurs. A missing receiver or queue capability is a visible limitation, not a
reason to start timed model checks or a second writer.

The native roundtrip was verified on Windows with Claude Desktop's Code tab
and Codex. Other hosts, idle/active queue behavior and provider versions need
their own delivery verification; Antigravity hooks do not establish a native
standalone receiver. Confirm a read receipt before claiming delivery.

### Troubleshooting
- **Tools never appeared at all?** The configured interpreter probably can't
  `import cairn`. Run `<full-path-to-python> -X utf8 -c "import cairn; print(cairn.__file__)"` —
  if it errors, point `command` at the Python your install actually used (venv:
  `Scripts\python.exe`), then fully restart Codex.
- **Tools don't show up?** Restart Codex (quit the desktop app fully, or open a
  new CLI thread) so it relaunches the MCP server after a config change.
- **`cairn doctor` shows "MCP (Codex): … no cairn server" but the tools work?** Its
  Codex line reads `[mcp_servers.cairn]` from `~/.codex/config.toml` only — if the
  server launches anyway, believe the smoke test / `codex mcp list` over that line.
- **Garbled output / Unicode errors on Windows?** The `-X utf8` flag in `args` is
  what fixes it — make sure it's there.
- **A turn asks for approval, or the tool call cancels itself?** Set
  `default_tools_approval_mode = "approve"` in the config block above.
- **Capture not landing?** Read the debug log at `~/.cairn/codex_hook_debug.log`
  (also shown by `codex-hook status`) — every capture failure records the raw
  payload there.

---

## 7 · Use Cairn from Antigravity / Gemini  *(new in 0.4.0)*
Google Antigravity runs hook commands from `~/.gemini/config/hooks.json`. One command
adds Cairn's entry:

```bash
python -X utf8 -m cairn.antigravity_hook install     # add Cairn's SessionStart + Stop hooks
python -X utf8 -m cairn.antigravity_hook status      # INSTALLED? capture muted? debug-log tail
python -X utf8 -m cairn.antigravity_hook uninstall   # remove only Cairn's entry
```

- **Session start** injects a bounded Cairn orient into the new conversation.
- **Stop** files the conversation's new steps from Antigravity's transcript as
  `conversation_turn` nodes (session `antigravity-<conversationId>`), deduped by step, so
  a re-fired or timed-out Stop never writes twice and a missed turn is picked up next time.
- **Gemini galaxy** by default; set `CAIRN_ACCOUNT` in the hook's environment to override.
- **Safe by design:** hooks are synchronous in Antigravity, so Cairn's are fail-open and
  time-boxed — they can't break a chat. `install` keeps your other hooks and backs up an
  existing file first; an unreadable file is refused, never overwritten.
- **Muted** by `CAIRN_CAPTURE=0` or `cairn capture off`, like every other wire.
  Failures go to `~/.cairn/antigravity_hook_debug.log` (shown by `status`).
- **Tools:** for the `cairn_*` tools inside Antigravity, add an MCP server in
  Antigravity's MCP settings with the same command and args as §6a.
- **Run `install` with the Python that has Cairn** — the hook entry records that exact
  interpreter. If you change Pythons, `status` says *differs* — re-run `install`.

---

## 8 · Cairn Workspace — your AI teammates in one room  *(new in 0.4.0)*
Cairn Workspace is a local-first room where Claude, Codex and Gemini work together on
your project, with you in charge. It ships inside Cairn (bundle 1.5.0) and opens from
the **Workspace** button in the top header of Garden:

```bash
cairn dashboard          # → http://127.0.0.1:7331/garden → Workspace
```

Open Garden at `127.0.0.1`, as above. Workspace runs only on that origin, and from
`localhost` it asks you to switch.

> **Platform:** Cairn Workspace is tested on Windows. macOS/Linux support is partial
> in 0.4.x (first shipped in 0.4.0).

**First run.** The Living Stones card lists the engine CLIs Cairn found (`claude`,
`codex`, and either `gemini` or `agy`, with versions — a missing one says *not installed*), lets you tick
the project folders fresh chats may use, and summarizes what Start agrees to. Press
**Start workspace**; after that, Start is one click. Cairn uses the CLIs you already have
and never downloads an engine.


**Gemini setup.** Sign in to your installed Gemini CLI (`gemini`) or Antigravity
CLI (`agy`) first. With only `agy`, a fresh Gemini teammate starts **Unavailable**
until you open its rock and explicitly choose **Edit files in project folder**.
That choice allows file changes; Cairn never enables it automatically. Alternatively,
link an existing Antigravity chat. Workspace cannot approve terminal commands for
Gemini. It asks Gemini to use file tools and write an answer even when a check fails.
If Gemini stops for permission without answering, click **Ask Gemini to answer
without commands** to send a new message in that conversation. No automatic retry
or permission change occurs; guidance cannot guarantee a model response.

For chats started in Workspace with `agy`, each message (including exact-chat
resume) sends Gemini a filtered list of relative project file names, not file
contents. The list is untrusted data, limited to 200 file/folder names, four path components
and 12,000 UTF-8 bytes including framing. Scanning stops after 2,048 entries or
128 directories. Eligible top-level folders appear first; files get 40 places
per directory before leftover space is shared. Links/junctions, common dependency/build/cache folders and
secret-looking names (including `.env` files) are excluded. These name filters
are not a guarantee that every sensitive name is recognized. A truncation or
listing-failure notice marks an incomplete list; listing failure never blocks
your message. This applies to the agy transport for chats started here, not
linked desktop chats or the separate `gemini` CLI. File contents may still be
read by Gemini's existing file tools under the access you selected.

**What you get:**
- **Living Stones** — each teammate is a stone with its own rock, color, role and
  instructions; several can share an engine (an *Opus Reviewer* and a *Sonnet Builder*).
- **Read-only by default** — edit access is per chat, for one teammate, inside one
  ticked folder, with a warning that names it. Nothing is sent until you press **Send**;
  every message is saved locally first.
- **Baton handoffs** — with **Collaborate** on, a teammate ends its reply with
  `NEXT: Codex` or `NEXT: ALL` to pass the turn; handoffs show as slim rows, and a
  handoff limit pauses long chains (**Continue** / **Stop**).
- **Live context meters** — each teammate shows how full its own window is (raw tokens
  when the engine reports no window). Near your target it offers **Hand off now** to a
  fresh seat, or **Stay seated**.
- **Seat Trust Tiers** — **Trusted Peer**, **Advisory / Contributor** or **Sandbox /
  Observer** per teammate, plus a **Fallback → Advisory** badge when a seat silently drops
  to a smaller model. On/off in **Inspector → Preferences**.
- **Fresh or linked** — start a fresh CLI chat (with a copyable resume command), or link
  a chat already open in Claude, Codex Desktop or Antigravity.
- **Pop out** — open the Workspace in its own window beside Garden (allow pop-ups for
  Cairn's local address).
- **Leaving never stops it** — **Garden** in the sidebar takes you back; **Stop
  workspace** stops it.

---

## 9 · The Windows desktop app  *(new in 0.4.0)*
```powershell
.\install.ps1 -DesktopShortcut                       # from a source checkout
python -m cairn.desktop_launcher --install-shortcut  # pip install: run after installing, with the Python that has Cairn
```
Either command creates or updates a **Cairn** shortcut on your Desktop, with Cairn's
icon — and does nothing else (no dependency install). Double-click it: Cairn starts the
dashboard if it isn't already running and opens Garden as its own app window in
Microsoft Edge or Google Chrome, with a dark title bar.

**Restart, gracefully.** Garden's header has a **Restart** button. If Cairn Workspace is
running it asks first, stops the Workspace cleanly, and won't restart if that stop can't
be verified — it never force-kills your teammates mid-turn. Restart only accepts
same-origin requests from this machine. This is the restart command the app's messages
refer to:

```bash
python -m cairn.desktop_launcher --restart                    # refuses while Workspace is running
python -m cairn.desktop_launcher --restart --stop-workspace   # stop Workspace cleanly, then restart
```

---

## 10 · Live tail vs. history — how to know what's true
Cairn has two ways to look, and they see different things:

| Look | Tools | Sees |
|---|---|---|
| **Live tail** | `cairn_logs`, `cairn_recent` | everything, newest first — including today's work |
| **History** | `cairn_fetch`, `cairn_search` (CLI `fetch`, `xquery`) | embedded nodes only, ranked |

New nodes are embedded by the next `cairn sleep`. Until then `cairn_logs` marks them
**`○`** — *not yet embedded*, invisible to fetch/search. So a search that finds nothing
about this morning's work is not evidence that it didn't happen.

**Claim discipline — three layers.** Before calling anything new, stale, broken,
decided or still open, check all three; absence in one is never evidence:
1. the **live tail** (`cairn_logs`),
2. the **full history** (`cairn_search` / `cairn_fetch`, in the subject's own words),
3. the **live source** (the code, git, the filesystem, the web).

Every `orient` prints this rule as its **CLAIM CHECK** line. And gists are an index:
`cairn read <id>` (MCP `cairn_read`) before relying on any summary.

---

## Where your memory lives · back this up
| Folder | What | Back up? |
|---|---|---|
| the **code** (this repo) | replaceable | no |
| **`~/.cairn/`** | your **vault** — `cairn.db`, irreplaceable | **yes — this is your memory** |

To back up Cairn, copy `~/.cairn/`. To move machines, copy it across. That's the whole story.

---

## If something's off
1. **`cairn doctor`** — always first; it names exactly what's missing. *(Its
   **MCP (Codex)** line checks `[mcp_servers.cairn]` only — it doesn't prove the
   server launches or the notify hook is installed; for those trust `codex mcp
   list` and `cairn codex-hook status`, per [§6a](#6a--tools-via-mcp).)*
2. **Garbled output on Windows?** Use `python -X utf8 -m cairn …`.
3. **Dashboard won't load, or shows the old UI?** Restart it and **hard-refresh**
   the browser (`Ctrl+Shift+R`) — the page is served inline and caches hard.
4. **`cairn` not found?** The editable install puts it on your PATH — re-run the
   installer, or just use `python -m cairn …`.
5. **Memory map is one big cloud in the middle?** A vault before its first
   `cairn sleep` renders as one center cloud — normal, not merged accounts. Run
   `python -X utf8 -m cairn sleep` once, restart the dashboard, hard-refresh;
   galaxies separate after the first bake.
6. **Searched and found nothing recent?** Check `cairn_logs` — un-embedded (`○`) nodes
   are invisible to fetch/search until the next `cairn sleep` (§10).
7. **Antigravity not capturing?** `python -X utf8 -m cairn.antigravity_hook status` —
   it shows whether the hook is installed, whether capture is muted, and the debug-log tail.
8. **Pop out blocked?** Allow pop-ups for Cairn's local address, or keep working in
   the Garden tab — the Workspace is the same either way.

---

## The laws
**Local-first** (your vault stays local — no Cairn cloud, no telemetry) · **append-only** (memories are
voided, never deleted) · **model-agnostic** · **stdlib + numpy** (everything else is an
optional extra).

*Knowledge is a trail, not a destination.*
