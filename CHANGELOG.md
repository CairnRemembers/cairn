# Changelog

All notable changes to Cairn Remembers (`cairn-remembers` on PyPI). Versions follow
[Semantic Versioning](https://semver.org/). Each version is licensed under the
Business Source License 1.1 — see [LICENSE](LICENSE).

## [0.4.4] — 2026-12-09

### Added
- Standalone `cairn peer wait` and `cairn peer ring-codex`: exact addressed-note
  filtering, explicit replay cursors and native queue delivery, separate from
  Workspace routing. The five-step guide replaces scheduled model checks.
- Garden and Workspace show the running Cairn package version (or `dev` for
  a source checkout without installed package metadata).

### Fixed
- Gemini's unsaved default artwork is now the golden `spark`, matching the
  three-stone brand palette. Saved teammate appearances, colors, room overrides
  and historical snapshots are preserved; the owner's `kin` rock is unchanged.

## [0.4.3] — 2026-12-08

### Fixed
- Codex native capture now matches a final response's inline memory citation to
  its structured outer citation metadata, with strict identity and content checks.
  Stop accepts either corroborated text form; stored citations pass through the
  existing redactor.
- Built-in teammate IDs now match the server, fixing duplicate starter cards and
  new Solo, Guided Relay and Three-Stone rooms that could not save their slots.
  Saved custom teammates and existing slot snapshots keep their identities.
- Picking a second teammate after Solo adds it instead of replacing the first.
- Incoming content and composer resizing follow only while the reader stays at
  the bottom. Confirmed owner sends and handoffs return to the latest message.
  The composer and teammate picker remain scrollable in short windows.
- Fresh dispatch shows a calm sending status; stale or uncertain delivery retains
  its warning. CLI file-change refusals name the affected provider.
- A second Garden's owner-lease refusal stays Stopped when no child was created.
  Later startup failures still require review.
- An unavailable saved project folder no longer hides working folders. Missing
  or replaced folders stay unavailable until reviewed; rooms are never retargeted.
- Dashboard telemetry auto-configuration is disabled for the dashboard instance
  on supporting FastAPI versions, without changing agent or child environments.

### Changed
- Pass reply can target one eligible teammate or explicitly all other teammates,
  using the existing message API and sharing/trust rules.
- Added upgrade and restart guidance for the Python environment running Cairn.
- Documented optional, human-requested standalone Claude Code / Codex peer
  coordination and added a conditional discovery hint to the note and log tools.

### Known limitations
- Ultra-large single turns can exceed the native Codex Stop capture budget,
  leaving that turn and later turns uncaptured. Intra-turn budget/resumption
  improvements are deferred to 0.4.4; this release does not replay existing gaps.

No database migration. Room removal is deferred to 0.4.4. The Antigravity CLI
PowerShell flash is not changed in this release.

## [0.4.2] — 2026-12-07

### Changed
- Chats started in Workspace with Antigravity CLI (`agy`) receive guidance to use
  available file tools and finish with a written answer when a check fails.
  This does not approve commands, change permissions, or guarantee a reply.
- **Ask Gemini to answer without commands** explicitly sends a new message in
  the same conversation. An uncertain earlier turn must be unblocked first;
  Workspace never automatically retries it.
- Gemini setup explains the installed, signed-in CLI requirement and the explicit
  **Edit files in project folder** choice required for fresh `agy` chats.
- Each message to a chat started here with `agy`, including exact-chat resume,
  sends Gemini a bounded list of relative project file/folder names, not file
  contents. Names are untrusted data; links/junctions, common dependency/build/cache
  folders and secret-looking names are excluded. Truncation and listing failures
  are disclosed. Full limits and filtering caveats are in QUICKSTART.

### Fixed
- Workspace controls use the configured Garden port, including custom ports,
  while retaining exact loopback-origin, Host and CSRF checks.
- Concurrent status polling no longer turns a clean Workspace Stop into a false
  unclean-stop warning. Unexpected child exits still report as unclean.
- Gemini tool-step errors can be followed by a valid final reply; denied or empty
  results end visibly without leaving the teammate's queue locked. A successful
  permission-stop with missing/null response text keeps its permission diagnostic;
  other malformed success responses remain refused.
- Workspace distinguishes CLI verification, changed or hardlinked executables,
  permission, cancellation, timeout and unreadable-output failures. Turns have a
  15-minute limit and retain Cancel/Stop controls.
- Later waiting messages link to the earlier unresolved turn's existing Unblock
  control; navigation does not resend or dismiss either message.
- Context meters use individual model-call measurements instead of billed turn
  totals, invalidate incompatible samples, and label measurements from before
  compaction. Missing evidence stays unknown; the last observed model identity
  survives bounded transcript reads while Workspace keeps running.
- Folder setup distinguishes staged and saved choices and explains recovery.
  The Link-chat empty state names saved folders and explains filtering, loading
  failures, and where to add a folder; discovery roots are unchanged.
- Packaged Workspace accepts verified hardlinked payload files and narrow benign
  installer artifacts, reports actionable startup reasons in the dashboard and
  doctor, and chooses another port when Windows reserves the preferred one.

### Known limitations
- An automatically detected model downgrade can be lost after a full Workspace
  restart when the model evidence is outside the bounded transcript tail. A later
  turn is not guaranteed to restore it. User-selected trust tiers remain saved;
  persistent automatic fallback evidence is deferred.
- Project-name filtering is heuristic and may omit ordinary files, including
  names beginning with `id_`; it is not a guarantee that every sensitive name
  is recognized. Tightening this filter is deferred.

## [0.4.1] — 2026-12-05

**Docs, metadata, and Official MCP Registry sync — no Python code or runtime changes since 0.4.0.**
Existing `0.4.0` users do not need to upgrade unless they want the updated package metadata.

### Changed
- Aligned package metadata (`pyproject.toml`), Official MCP Registry manifest (`server.json`),
  `README.md`, and `docs/inside-cairn/README.md` under the **Cairn Remembers** brand with
  updated keywords and unified cross-surface positioning.
- Added the Workspace preview banner, a 30-second cross-AI recall walkthrough, and a
  beginner-to-pro daily habits guide to `README.md` (included in the PyPI distribution).

## [0.4.0] — 2026-12-04

The multi-agent release: Cairn Workspace ships inside Cairn, Gemini joins capture,
Codex capture moves to the native session record, and Cairn becomes a desktop app on
Windows.

### Added
- **Cairn Workspace (bundle 1.5.0), bundled.** A local-first room where Claude, Codex
  and Gemini work together on your project, opened from the **Workspace** button in the top header of Garden:
  Living Stones teammates, read-only by default with per-chat edit access, baton
  handoffs (`NEXT: <Name>`), live per-teammate context meters with fresh-seat handoff,
  Seat Trust Tiers with a silent-fallback guard, fresh or linked chats (Claude, Codex
  Desktop, Antigravity), and **Pop out** into its own window.
- **Antigravity / Gemini capture.** `python -X utf8 -m cairn.antigravity_hook
  install|status|uninstall` wires a fail-open, time-boxed SessionStart orient and Stop
  capture into `~/.gemini/config/hooks.json`, deduped by step, filed under the Gemini
  galaxy.
- **Native Codex Desktop & CLI capture.** Codex lifecycle hooks
  (`python -m cairn.codex_hook --event Stop`, optional `--event PostToolUse`) read the
  native session record from its last acknowledged position; subagent threads excluded;
  oversized or malformed records skipped and counted. `orient` and `doctor` report a
  **Codex native capture** health line.
- **1-click Windows desktop app.** `.\install.ps1 -DesktopShortcut` creates a Cairn
  Desktop shortcut (no other installs) that opens Garden as an Edge/Chrome app window
  with a dark title bar, starting the dashboard if needed.
- **Graceful in-app Restart.** A **Restart** button in Garden's header; it asks before
  stopping a running Workspace, stops it cleanly, and refuses to restart if the stop
  can't be verified. Same-origin, loopback-only.
- **Header plaques** for one-click navigation between Garden, Brain and Workspace.
- **`AUDIT` line in `cairn doctor`** (and in MCP `cairn_orient`): the last nightly
  audit report, read-only and time-bounded — never a live audit run.
- **`cairn_project_review`** MCP tool for reviewing emerging project families against
  their evidence (nine `cairn_*` tools in total).
- Glama ownership metadata (`glama.json`), first published on `main` after 0.3.4.

### Changed
- **`orient` is about 24× faster** on a large vault (≈72k memories: 33 s → 1.4 s in a
  local benchmark), and its NAVIGATE line now routes live work vs. history.
- **Capture repair.** Codex event validation hardened (absolute transcript paths,
  admitted origins only, bounded policy scan, archived-session roots recognized);
  PostToolUse is diagnostic-only; Antigravity and Claude transcript capture repaired.
- **Honest attribution.** New Codex tool-call nodes are labelled `codex-tool`, and
  hook-written stamps default to `cairn-hook` / `claude-hook`, instead of a guessed model.
- **Void tier hygiene.** Voiding (`void`, `note --supersedes`, backfill reset) moves the
  node to the cold tier in the same guarded update; nothing is deleted.
- `doctor` and MCP orient open the vault read-only for their status reads.
- Docs: README, QUICKSTART and SETUP_FOR_AGENTS cover Cairn Workspace, Antigravity,
  native Codex capture, the desktop app, `cairn_logs` / `○` freshness and the
  three-layer claim discipline. Added `SECURITY.md` (private vulnerability reporting
  and scope) and an illustrative Cairn Workspace image.

### Upgrading from 0.3.x
- **Your vault carries over.** `~/.cairn/` is untouched by the upgrade. Back it up first
  anyway; it's one folder.
- **Upgrade the package**, then restart anything that runs Cairn (the dashboard and
  every MCP client), so they load 0.4.0: `pip install -U cairn-remembers`, or
  `git pull` and re-run the installer for a source checkout.
- **Check your existing wiring.** Claude Code hooks, Codex `notify` and MCP entries
  don't need re-running setup. Run `cairn doctor` and act only on its ✗/⚠ lines.
- **New wires are opt-in:** Antigravity hooks (`python -X utf8 -m
  cairn.antigravity_hook install`), native Codex hooks (QUICKSTART §6e) and the Windows
  desktop shortcut (`python -m cairn.desktop_launcher --install-shortcut`). If you change
  Pythons later, re-run the Antigravity `install`.
- **Cairn Workspace** needs no setup until you open it from Garden's header. Use
  `http://127.0.0.1:7331/garden`. Tested on Windows; macOS/Linux support is partial in
  0.4.0.

## [0.3.4] — 2026-09-24

### Added
- MCP Registry listing: `server.json` and the README `mcp-name` marker
  (`io.github.CairnRemembers/cairn-remembers`); `cairn-remembers` console alias.
- **Inside Cairn** demos: five dashboard recordings with posters and notes under
  `docs/inside-cairn/`.

### Changed
- Live feed labels show the user's request after Codex's automatic browser context.
- Source comments: provenance references retained, maintenance notes clarified.

## [0.3.3] — 2026-09-13

### Added
- `cairn --version`; single-source `__version__` from package metadata; MCP
  `serverInfo` reports the real version.
- Annotate-only relation flags on notes (`--corrects`, `--narrows`, `--applies-after`,
  `--conflicts-with`, `--resolves`) with reverse lookup; relations rendered on every
  read surface.
- PAGE ONE **CLAIM CHECK** line reciting the three-layer rule at every orient.
- Index A–Z view with spelling-variant merge; read-only Emerging triage in Projects.

### Changed
- MCP server validates the JSON-RPC envelope, isolates each message, and flags tool
  failures with `isError`; bounded input validation on fetch/search/recent.
- Void is atomic and accountable: one immutable audit node per successful void.
- Import gate fails closed on reserved relation tags; MCP tags are string-only.
- Fetch packs carry ranking components so each hit's rank is explainable.
- Install: CPU-first PyTorch on Linux/Windows; the default embedding model is pinned
  and verified.

### Fixed
- Every automatic writer honors the capture off-switch.

[0.4.3]: https://github.com/CairnRemembers/cairn/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/CairnRemembers/cairn/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/CairnRemembers/cairn/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/CairnRemembers/cairn/compare/v0.3.4...v0.4.0
[0.3.4]: https://github.com/CairnRemembers/cairn/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/CairnRemembers/cairn/compare/v0.3.2...v0.3.3
