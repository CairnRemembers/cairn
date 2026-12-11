# Cairn Remembers

<!-- mcp-name: io.github.CairnRemembers/cairn-remembers -->

[![License: BUSL-1.1](https://img.shields.io/badge/License-BUSL--1.1-blue.svg)](https://github.com/CairnRemembers/cairn/blob/v0.4.3/LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![PyPI](https://img.shields.io/pypi/v/cairn-remembers)
[![Checks](https://github.com/CairnRemembers/cairn/actions/workflows/ci.yml/badge.svg)](https://github.com/CairnRemembers/cairn/actions/workflows/ci.yml)
![Patent pending](https://img.shields.io/badge/patent-pending-orange)
![Local-first](https://img.shields.io/badge/local--first-local%20vault-brightgreen)

> **Build knowledge. Leave signals.** — Tools for modern explorers.

**Your AI tools don't share memory. Cairn Remembers gives Claude, Codex and Gemini one local, append-only SQLite memory via MCP or CLI — plus a shared Workspace.**

Your AI tools already have instructions, chat histories, and memory features. Cairn adds a shared local record of the decisions, dead ends, and unfinished work you and your agents save — ready to retrieve across different makers, models, and sessions.

### Three parts, one local install
- **Vault (`~/.cairn/cairn.db`)** — One append-only SQLite memory file for any local MCP or CLI tool — whether its model runs in the cloud (like Claude, Codex, or Gemini) or locally on your machine. Claude, Codex, and Antigravity (Gemini) are our primary tested setups today as we keep testing and adding more. Memories are voided, never deleted. No Cairn cloud, no account, no telemetry.
- **Garden (`cairn dashboard`)** — A local browser dashboard for browsing saved notes, exploring linked memories, and keeping project knowledge organized across sessions.
- **Workspace *(New in 0.4)*** — Skip the copy-paste between AI apps. Bring Claude, Codex, and Gemini (using the CLIs you already have) into one local room where they can divide work and hand turns back and forth with you in the loop.

**Privacy:** Your vault stays local (no Cairn cloud, no account, no telemetry). Cloud models still receive the prompts and retrieved notes you send them; a fully local model and tool setup keeps everything on your machine.

**Two ways in:**
- 🧑 **A person setting this up?** Keep reading — [Quick start](#quick-start) takes about 5 minutes. Every option and fix: [QUICKSTART.md](https://github.com/CairnRemembers/cairn/blob/v0.4.4/QUICKSTART.md).
- 🤖 **An AI agent installing Cairn for someone?** → [SETUP_FOR_AGENTS.md](https://github.com/CairnRemembers/cairn/blob/v0.4.4/SETUP_FOR_AGENTS.md) is written for you (install, consent, attribution).

**Latest (`0.4.4`):** packaged standalone native-chat doorbells with a
[five-step guide](https://github.com/CairnRemembers/cairn/blob/v0.4.4/QUICKSTART.md#6f--optional-standalone-peer-coordination),
Gemini's golden default rock, and running-version badges in Garden and Workspace.
Saved custom appearances are preserved. Standalone doorbells do not change
[Workspace](#cairn-workspace) Collaborate/Pass routing.
Full list: [CHANGELOG.md](https://github.com/CairnRemembers/cairn/blob/v0.4.4/CHANGELOG.md).

---

## See inside Cairn

Keep the decisions, reasons and unfinished work you want to return to. Cairn stores them in a local vault that you and your connected AI tools can read and add to. Each AI keeps its own memory and context.

### Cairn Workspace *(New in 0.4)* — Claude, Codex & Gemini in one local room

<a href="#cairn-workspace"><img src="https://raw.githubusercontent.com/CairnRemembers/cairn/v0.4.3/docs/inside-cairn/posters/workspace.png" alt="Cairn Workspace with Codex, Claude and Gemini as teammates in one chat" width="840"></a>

*Illustrative multi-agent Cairn Workspace conversation (still image, not a recorded session). See [Cairn Workspace details](#cairn-workspace) below.*

### Dashboard demos *(click any preview to open its clip)*

<table>
<tr><th>Hub</th><th>Projects</th><th>Connections</th></tr>
<tr>
<td width="33%"><a href="https://github.com/CairnRemembers/cairn/blob/v0.4.3/docs/inside-cairn/clips/hub.mp4"><img src="https://raw.githubusercontent.com/CairnRemembers/cairn/v0.4.3/docs/inside-cairn/posters/hub.jpg" alt="Cairn Hub preview" width="300"></a></td>
<td width="33%"><a href="https://github.com/CairnRemembers/cairn/blob/v0.4.3/docs/inside-cairn/clips/projects.mp4"><img src="https://raw.githubusercontent.com/CairnRemembers/cairn/v0.4.3/docs/inside-cairn/posters/projects.jpg" alt="Cairn Projects preview" width="300"></a></td>
<td width="33%"><a href="https://github.com/CairnRemembers/cairn/blob/v0.4.3/docs/inside-cairn/clips/connections.mp4"><img src="https://raw.githubusercontent.com/CairnRemembers/cairn/v0.4.3/docs/inside-cairn/posters/connections.jpg" alt="Cairn Connections preview" width="300"></a></td>
</tr>
<tr><td>Pick up unfinished work.</td><td>Keep project knowledge organized.</td><td>Explore linked memories.</td></tr>
</table>

[Explore all demos and descriptions](https://github.com/CairnRemembers/cairn/blob/main/docs/inside-cairn/README.md).

- [Workspace (New in 0.4) — illustrative preview](#cairn-workspace)
- [Hub — 9 seconds](https://github.com/CairnRemembers/cairn/blob/v0.4.3/docs/inside-cairn/clips/hub.mp4)
- [Projects — 18 seconds](https://github.com/CairnRemembers/cairn/blob/v0.4.3/docs/inside-cairn/clips/projects.mp4)
- [Index — 6 seconds](https://github.com/CairnRemembers/cairn/blob/v0.4.3/docs/inside-cairn/clips/index.mp4)
- [Live Feed — 14 seconds](https://github.com/CairnRemembers/cairn/blob/v0.4.3/docs/inside-cairn/clips/live-feed.mp4)
- [Connections — 8 seconds](https://github.com/CairnRemembers/cairn/blob/v0.4.3/docs/inside-cairn/clips/connections.mp4)

Dashboard clips were recorded in release 0.3.3 (before Cairn Workspace shipped) using example notes while keeping real controls and source labels. Some labels and controls have evolved since 0.3.3 — see [demo descriptions and recording notes](https://github.com/CairnRemembers/cairn/blob/main/docs/inside-cairn/README.md).

---

## Contents
- [Quick start](#quick-start)
- [Wire up your AI](#wire-up-your-ai)
- [Prove it across two AIs](#prove-it-across-two-ais-30-seconds)
- [Daily habits (New → Pro)](#daily-habits-new--pro)
- [Cairn Workspace](#cairn-workspace)
- [Windows desktop app](#windows-desktop-app)
- [What you get](#what-you-get)
- [Advanced install](#advanced-install)
- [Multiple accounts](#multiple-accounts)
- [What to back up](#what-to-back-up)
- [Common commands](#common-commands)
- [Security](#security)
- [License](#license)

---

## Quick start

> **Two places, never mixed up:**
> 🖥️ **Your terminal** (PowerShell / Terminal) — every command on this page runs here, on your computer. Wiring is always a terminal command or a config-file edit — an AI can run those terminal steps *for* you (that's the fastest path below), but wiring is never something you paste into the chat box.
> 💬 **The AI chat** — where memory shows up, and where you *test* the wiring by asking the AI to use it.

### Fastest — let your AI do it
Open Claude Code, Codex, or Antigravity (or any shell-capable AI) and paste:

> Install and set up Cairn for me from https://github.com/CairnRemembers/cairn

Your AI runs the terminal steps and asks before switching memory on — one yes/no per
AI on your machine, default **No**. Nothing records without your yes. *(Using Codex?
There's one extra paste after that — see [Wire up your AI](#wire-up-your-ai).)*

### Or do it yourself

**1 — Install** 🖥️ *(installs software only — records nothing, the vault starts empty)*

> ⚠️ **Installing `[all]` on Linux / WSL?** Run
> `pip install torch --index-url https://download.pytorch.org/whl/cpu` **first**, or pip
> pulls a multi-GB CUDA torch stack you don't need. Windows and macOS torch wheels are
> already CPU-only.

```bash
pip install cairn-remembers            # base install
pip install "cairn-remembers[all]"     # + embedder + dashboard
```

Upgrade in the Python environment that runs Cairn, using the same extras you installed with: `python -m pip install --upgrade "cairn-remembers[dashboard]"` for dashboard-only, or `python -m pip install --upgrade "cairn-remembers[all]"` if you also use the embedder.
Then stop Workspace and use Garden’s **Restart**, or fully exit and reopen Cairn, to load the updated code.

#### From source *(optional)*

Prefer a source checkout or an automated installer script (handles the Linux/WSL CPU-PyTorch step and optional Windows desktop shortcut for you)?

**Get the code** 🖥️
```bash
git clone https://github.com/CairnRemembers/cairn
cd cairn
```

**Run the installer** 🖥️
```bash
# Windows:      .\install.ps1      (blocked? powershell -ExecutionPolicy Bypass -File .\install.ps1)
# macOS/Linux:  ./install.sh
```
The installer finds Python 3.11+, installs everything (first run downloads PyTorch — the
lean CPU build on Linux/Windows, a few minutes), and checks itself.

**2 — Wire up your AI.** This is where memory actually turns on, and **each AI needs
different wiring** — a `y` in setup finishes the job for Claude Code, but *not* for
Codex or Claude Desktop. Find your AI below and follow it to its ✅.

---

## Wire up your AI

Cairn has **two separate wires**, and knowing the difference prevents every common surprise:

- **Capture** — your chats get *remembered* automatically (writes to the vault).
- **Tools** — the AI can *search and note* your vault from inside the chat (reads + on-demand writes).

Some AIs need one wire, some need both. Don't stop at the first ✓ — follow your AI to its ✅ line.

### Claude Code — one command
🖥️ In the terminal:
```bash
python -X utf8 -m cairn setup        # answer y for Claude Code
```
That wires **capture**: every **new** Claude Code chat auto-orients (you'll see the
banner), records as you work, and compiles when it ends. Machine-wide, one-time,
reversible (`cairn disconnect --global`). Prefer one project only? Run `cairn connect`
inside that repo instead (global and per-project are mutually exclusive — `doctor` flags it).

✅ **Done when:** a **new** chat opens with a **"CAIRN — inherited context"** banner,
and 🖥️ `python -X utf8 -m cairn doctor` shows **✓ capture**.

*Optional — native tools:* Claude Code can already read the vault by running `cairn`
commands in its shell. For native `cairn_*` tools instead, register the MCP server
user-wide, pointing at the Python that can `import cairn` (a bare `python` that can't
is the #1 failure — [prove the path first, QUICKSTART §6a](https://github.com/CairnRemembers/cairn/blob/v0.4.4/QUICKSTART.md#6a--tools-via-mcp)):
```bash
claude mcp add --scope user cairn -- <full-path-to-python> -X utf8 -m cairn mcp
```
💬 Proof: ask the chat to *"call cairn_orient"*. *(`doctor` can't see this wire — the ask is the test.)*

### OpenAI Codex — three pieces, each does a different job
1. **Capture** 🖥️ — `python -X utf8 -m cairn setup` → `y` for Codex (= `codex-hook install`).
   Captures turns live as Codex fires `notify` (deduped by turn id). For a comprehensive
   sweep of everything on disk, run 🖥️ `python -X utf8 -m cairn import codex-sessions --apply` anytime.
2. **Tools** 📄 — add to `~/.codex/config.toml`, then fully restart Codex
   ([full §6 walk-through](https://github.com/CairnRemembers/cairn/blob/v0.4.4/QUICKSTART.md#6--use-cairn-from-codex)):
```toml
[mcp_servers.cairn]
command = "<full-path-to-python>"
args = ["-X", "utf8", "-m", "cairn", "mcp"]
startup_timeout_sec = 30
tool_timeout_sec = 120
default_tools_approval_mode = "approve"
```
3. **Habit** 📄 — create `~/.codex/AGENTS.md` and paste the memory protocol from
   [QUICKSTART §6c](https://github.com/CairnRemembers/cairn/blob/v0.4.4/QUICKSTART.md#6--use-cairn-from-codex) so Codex orients, fetches,
   and notes **unprompted**. *(Needs piece 2 — the protocol calls those tools.)*

✅ **Done when:** 🖥️ `python -X utf8 -m cairn codex-hook status` prints **INSTALLED**,
and 💬 a Codex chat answers *"call cairn_orient"* with a digest (with piece 3, its first
reply starts `[cairn: oriented — N nodes]`).
⚠️ *Honest note:* `cairn doctor` structurally detects Codex MCP registration (the
`[mcp_servers.cairn]` block), but it does not prove the server launches or that the notify
hook captures — the checks above are the real proof of those.

#### Codex Desktop & CLI native capture
*New in 0.4.0, optional.* Besides `notify`, Cairn can read Codex's own append-only
session record through Codex's lifecycle hooks, for both the **Codex Desktop app** and
the **Codex CLI**. Each turn is read from its last acknowledged position, so a missed or
re-fired hook never double-writes; subagent threads are left out, oversized records are
skipped and counted rather than guessed at, and new tool-call nodes are labelled
`codex-tool` instead of an invented model name. Register the entry point as a **Stop**
hook (and, for diagnostics only, a **PostToolUse** hook) in Codex's hook settings — Codex
asks you to review and trust each hook before it runs:
```bash
<full-path-to-python> -X utf8 -m cairn.codex_hook --event Stop
<full-path-to-python> -X utf8 -m cairn.codex_hook --event PostToolUse
```
Every orient then prints one **Codex native capture** health line (last evidenced write,
failures and partials in the last 24 h), so a silent capture outage can't hide.

### Antigravity / Gemini
*New in 0.4.0.* Google Antigravity (Gemini) gets **capture plus an orient at session
start** through its own hook file:
```bash
python -X utf8 -m cairn.antigravity_hook install     # adds Cairn's entry to ~/.gemini/config/hooks.json
python -X utf8 -m cairn.antigravity_hook status      # INSTALLED? capture muted? debug-log tail
python -X utf8 -m cairn.antigravity_hook uninstall   # removes only Cairn's entry
```
`install` keeps any hooks you already have (and backs the file up first). The hooks are
fail-open and time-boxed: a session-start hook injects a bounded Cairn orient, and a
stop hook files the conversation's new steps, deduped by step, under the **Gemini**
galaxy (override with `CAIRN_ACCOUNT`). `CAIRN_CAPTURE=0` and `cairn capture off` mute it
like every other wire. For the `cairn_*` tools inside Antigravity, add the same MCP
server (`<full-path-to-python> -X utf8 -m cairn mcp`) in Antigravity's MCP settings.

✅ **Done when:** `antigravity_hook status` prints **INSTALLED** and a new Antigravity
conversation opens with Cairn's orient.

### Claude Desktop / Any Local MCP Client — one paste
📄 Add to `claude_desktop_config.json` (or your local MCP client's settings), then fully restart the app:
```json
{
  "mcpServers": {
    "cairn": { "command": "<full-path-to-python>", "args": ["-X", "utf8", "-m", "cairn", "mcp"] }
  }
}
```
That's the **tools** wire — search, fetch, wander, note from inside the chat (works with local apps running cloud or local models; any shell-capable agent can also call `cairn` directly from the CLI). These
surfaces have **no ambient capture**; what you ask the AI to `cairn_note` is what lands.
*(`<full-path-to-python>` is the Python that installed Cairn — on Windows use forward
slashes or escaped backslashes. A bare `python` that can't `import cairn` is the #1
failure; [prove the path first](https://github.com/CairnRemembers/cairn/blob/v0.4.4/QUICKSTART.md#6a--tools-via-mcp).)*

✅ **Done when:** `doctor` shows **✓ MCP — registered in Claude Desktop config**
(Claude Desktop), or 💬 the *"call cairn_orient"* smoke test answers in your MCP client.

---

**Applies to every AI above:**
- **Wiring is one-time.** New chats pick up your wiring automatically — you never activate per chat. `orient` *reads* memory; it never switches anything on. Scope varies by wire: Claude Code hooks are machine-wide (or one project via `cairn connect`); Claude Desktop, Codex, and other MCP clients live in each app's own config, per account.
- **Only NEW chats pick up new wiring** — finish wiring, then open a fresh chat. (Long-lived MCP clients re-read the tools only on a full restart.)
- **Privacy controls:** skip one chat — `CAIRN_CAPTURE=0` in that shell (PowerShell `$env:CAIRN_CAPTURE="0"` · cmd `set CAIRN_CAPTURE=0` · bash `export CAIRN_CAPTURE=0`) · pause everywhere: `cairn capture off` / `on` · secrets scrubbed before write (append-only, fail-closed).
- **Undo:** `cairn disconnect [--global]` · `cairn codex-hook uninstall` · `python -X utf8 -m cairn.antigravity_hook uninstall` · re-run `cairn setup` to review.

---

## Prove it across two AIs (30 seconds)

Once your AI tools are wired, skip the plumbing checks and watch Cairn pay off:

1. **In Claude** (or your first AI), say:
   > *"Note in Cairn that we chose SQLite over Postgres for the local prototype because we want zero external services."*
2. **Open Codex or Gemini** (or a brand-new chat in another connected AI) and ask — using the returned note ID or an exact keyword like `prototype`:
   > *"Check Cairn for that note (`<id>` or `prototype`) — what database did we pick and why?"*
3. **Watch it answer** with the exact decision, reasoning, and Cairn node ID — pulled straight from `~/.cairn/cairn.db`, with zero copy-paste and zero cloud sync. *(Works even on a base install without embeddings.)*

---

## Daily habits (New → Pro)

- **Day 1 — Orient & note by salience:** Start sessions oriented (`cairn_orient`), and ask your AI to `cairn_note` key decisions, dead ends, and warnings — not every line of chat.
- **Week 1 — Search before re-explaining:** Have your AI run `cairn_fetch` or `cairn_search` to find past context, then `cairn_read <id>` whenever it needs the complete, verbatim record instead of a gist.
- **On your schedule — Run the Sleep cycle:** Run `cairn sleep` manually or on your own OS schedule to embed new notes, consolidate clusters, rebuild the graph, and audit vault structure — all locally on your machine.
- **Power user — Organize & collaborate:** Open **Cairn Garden** (`cairn dashboard`) to browse projects, review emerging project families (`cairn_project_review`), explore linked memories (`cairn_wander`), separate work/personal logins with `CAIRN_ACCOUNT`, or open **Cairn Workspace** to put Claude, Codex, and Gemini in one room together.

---

## Cairn Workspace

**Skip the copy-paste between AI apps — bring Claude, Codex and Gemini into one local room, with you in charge.** Rather than manually ferrying prompts and answers across separate model apps, teammates can divide work, review each other's output, and hand turns back and forth while bringing you into the loop whenever needed. Cairn Workspace ships inside Cairn (bundle 1.5.0) and opens from the **Workspace** button in the top header of Cairn Garden — the same dashboard, no separate install.

```bash
cairn dashboard          # → http://127.0.0.1:7331/garden, then click Workspace in the header
```

*See the [Cairn Workspace preview](#see-inside-cairn) above.*

> **Platform:** Cairn Workspace is tested on Windows. macOS/Linux support is partial
> in 0.4.x (first shipped in 0.4.0).

- **Living Stones.** Each teammate is a stone in the sidebar with its own rock, color,
  role and working instructions. The Workspace card shows which engine CLIs Cairn found
  (`claude`, `codex`, and either `gemini` or `agy`) — Cairn uses the CLIs you already have and never downloads
  an engine. Nothing runs until you press **Start workspace**.
- **Read-only by default.** A fresh chat can read and answer but can't change files;
  you can let one teammate edit, one chat at a time, inside one project folder you tick.
  Nothing goes to an engine until you press **Send**, and every message is saved locally
  before it is delivered.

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

- **Baton handoffs.** With **Collaborate** on, a teammate can end its reply with
  `NEXT: Codex` (or `NEXT: ALL`) to pass the turn; a slim *Claude → Codex · Hop 2* row
  shows each handoff, a bar offers **Stop**, and a handoff limit pauses long chains.
- **Live context meters.** Each teammate shows how full its own context window is (or
  the raw token count when the engine reports no window — never a made-up %). Near the
  limit, Cairn offers **Hand off now** to a fresh seat with the same teammate, folder and
  access, or **Stay seated**.
- **Seat Trust Tiers.** Mark each teammate **Trusted Peer**, **Advisory / Contributor**
  or **Sandbox / Observer**. Advisory words reach the others with a note to verify them;
  Sandbox words are never quoted to the others. A silent fallback to a smaller model is
  badged **Fallback → Advisory**. Turn the whole guard on or off in Preferences.
- **Fresh or linked chats.** Start a fresh CLI chat (with a copyable resume command), or
  link a chat already open in Claude, Codex Desktop or Antigravity.
- **Pop out.** Open the Workspace in its own window beside Garden (allow pop-ups for
  Cairn's local address).
- **One-click navigation.** Header plaques jump between **Garden**, the **Brain** (the
  galaxy map) and **Workspace**; leaving the Workspace never stops it — **Stop workspace**
  does.

---

## Windows desktop app

Make Cairn a one-click app on Windows:

```powershell
.\install.ps1 -DesktopShortcut
```

Installed with pip instead of from a source checkout? Run this after installing Cairn,
with the Python that has Cairn:

```powershell
python -m cairn.desktop_launcher --install-shortcut
```

Either command creates (or updates) a **Cairn** shortcut on your Desktop with Cairn's
icon — it installs nothing else. The shortcut starts the dashboard if it isn't running
and opens Garden as its own app window in Microsoft Edge or Google Chrome, with a dark
title bar.

**Graceful Restart.** Garden's header has a **Restart** button. It restarts Cairn in
place; if Cairn Workspace is running it asks first, stops the Workspace cleanly, and
does not restart if that stop can't be verified. Restart accepts only same-origin
requests from this machine. The same restart from a terminal:

```bash
python -m cairn.desktop_launcher --restart                    # refuses while Workspace is running
python -m cairn.desktop_launcher --restart --stop-workspace   # stop Workspace cleanly, then restart
```

---

## What you get

- **One vault, every model.** Any agent that speaks MCP or can run `cairn` reads and writes the same memory — so one agent builds on what another wrote, even across rival vendors.
- **Keep your place across a usage cap.** Hit a limit on one model, continue on another, and point it at where you left off — the trail is in the vault, not in one model's context.
- **Opt-in capture as you work** — turn on capture for Claude Code, Codex, or Antigravity/Gemini and decisions, dead ends, tool calls, and turns become searchable nodes automatically.
- **Nothing worth keeping disappears.** Every captured turn stores its complete text: search results are gists — an index — `cairn read <id>` prints any node in full, and MCP `cairn_read` pulls it whole with a raised `max_chars`.
- **The Sleep cycle (local maintenance you control)** — run `cairn sleep` manually or on your own OS schedule (it doesn't schedule itself): embed → consolidate → prune → rebuild the graph → audit, all on your machine. One exception to "no network": the very first embed downloads the ~90 MB default model, once.
- **A map of your thinking** — the dashboard galaxy (`cairn dashboard` → http://127.0.0.1:7331), plus a human-readable Hub / Book / Index.
- **Backfill** — distill old conversations into sharp, connected `claim` nodes.

---

## Advanced install

<details>
<summary>Manual install, lighter builds, and venvs</summary>

**By hand** (what the installer runs):
```bash
# Linux / WSL: install the CPU-only PyTorch first, or pip pulls a ~4.6 GB CUDA
# stack you don't need. (Want a GPU build? Install your torch first, then run the
# line below — it's preserved.) macOS: skip this line — its default wheel is CPU/MPS.
pip install torch --index-url https://download.pytorch.org/whl/cpu

pip install -e ".[all]"      # package + embedder + dashboard
```
**Lighter builds:**
```bash
pip install -e ".[embeddings]"   # no dashboard
pip install -e ".[dashboard]"    # no embedder
```
Base install is stdlib + `numpy`. Extras add the embedder (`sentence-transformers` — the ~90 MB default model downloads once, on first use) and the dashboard (`fastapi` + `uvicorn`).

**PEP-668 "externally-managed-environment"** (Ubuntu/Debian/Homebrew/WSL): install into a venv first —
```bash
python3 -m venv .venv && source .venv/bin/activate && ./install.sh
```
</details>

---

## Multiple accounts

**One login per AI? Skip this — it just works.** Each AI signs in with its own
account, and Cairn files that AI's work under its own galaxy automatically —
Claude and GPT never mix, with zero setup.

**Read on only if you run two accounts of the *same* AI** (two Claude logins, two
ChatGPT/Codex logins — say, **personal and company**). Galaxies are keyed to each
login's stable id and **never merge** — but with two same-AI logins on one machine,
Cairn can't always *prove* which one is active. The rule that keeps it clean:

> **Declare, don't detect: set `CAIRN_ACCOUNT` per account, up front.**

```bash
# Claude Code — launch each account with its label:
export CAIRN_ACCOUNT=work && claude        # bash/zsh (or set it in that profile)
#   PowerShell: $env:CAIRN_ACCOUNT="work"; claude
# Codex — put it in that account's ~/.codex/config.toml:
#   [mcp_servers.cairn]  env = { CAIRN_ACCOUNT = "work" }
# Importing old history? Always pass the flag:
cairn import <export> --source=claude --account=work
```

Name and manage them anytime:
```bash
cairn account                          # list galaxies + node counts
cairn account rename <key> "Company"   # display label only — never merges or deletes
cairn account doctor                   # read-only check — prints the exact fix command per mismatch
cairn account fix-session <session-id> <slug>   # re-file ONE named session (backed up, then locked)
cairn account fix-session <slug>                # same, for the current session only
```

**Honest limits** — so you're never surprised:
- **Claude Desktop** proves the active account per session automatically. **Claude Code CLI and Codex can't** — they follow the machine's current login file, so an account switch mid-stream can label sessions with the previous account, silently. `CAIRN_ACCOUNT` is the guarantee; detection is not.
- `account doctor` verifies what's *provable* (Claude Desktop sessions); it can't audit pure-CLI or Codex history.
- Append-only applies here too: renames change display labels only; nothing merges, nothing deletes.

---

## What to back up

One folder: your vault at **`~/.cairn/`** (that's `cairn.db` — your actual memories). Before copying, stop Workspace, dashboard, connected MCP clients, capture hooks, background vault users, and all background and scheduled Cairn jobs. Once all vault users have stopped, copy the whole `~/.cairn/` folder, including any `-wal`/`-shm` files. Never copy an active `cairn.db` alone or delete WAL files. If writers cannot stop, use a SQLite-aware online backup. Check the backup before relying on it. Everything else is replaceable — the code lives here on GitHub, and reinstalling never touches your vault.

---

## Common commands

`orient` · `note` · `fetch` · `wander` · `query` · `read` (any node in full) · `dashboard` · `doctor` · `setup` · `connect` / `disconnect` / `capture` · `account` · `backfill` · `sleep` (the Sleep cycle — you run it) · `edges` · `book` · `import`

Full reference with every option: [QUICKSTART.md](https://github.com/CairnRemembers/cairn/blob/v0.4.4/QUICKSTART.md).

---

## Security

Found a vulnerability? Please report it privately, not in a public issue. See
[SECURITY.md](https://github.com/CairnRemembers/cairn/blob/v0.4.3/SECURITY.md) for how to
report it and what's in scope.

---

## License

**Free for individual use, including paid work, and for noncommercial use** under the [Business Source License 1.1](https://github.com/CairnRemembers/cairn/blob/v0.4.3/LICENSE). You can read, test, modify, and redistribute Cairn under that license. A for-profit business rollout to two or more people, a product or service that includes Cairn or runs Cairn for external users, or a hosted Cairn service needs a commercial license for production use before the Change License takes effect. See the [license decision guide](https://github.com/CairnRemembers/cairn/blob/v0.4.3/LICENSE_GUIDE.md) for examples or email **licensing@cairnremembers.com**. Cairn is source-available, not OSI open source. Each version converts to MIT on its stated Change Date or the fourth anniversary of that version's first public distribution, whichever comes first.

Patent pending — a U.S. provisional patent application covering Cairn's core mechanisms was filed 2026-07-07. **Cairn Remembers™** is a trademark of James Wescott Maitland IV.

---

*Knowledge is a trail, not a destination.*
