# Security Policy

Cairn is local-first: your vault is one SQLite file under `~/.cairn/` on your own
machine. Cairn has no cloud service, no account and no telemetry, and it sends nothing
off your machine. The one network exception is the optional embedder: its ~80 MB model
downloads once, on first use. Your AI apps still talk to their own providers exactly as
they would without Cairn.

## Supported versions

| Version | Supported |
| --- | --- |
| 0.4.x | ✅ security fixes |
| < 0.4 | ❌ please upgrade |

## Reporting a vulnerability

**Please don't open a public issue for a security problem.** Report it privately:

1. **GitHub Private Vulnerability Reporting** (preferred) — on the repository's
   **Security** tab, choose **Report a vulnerability**:
   <https://github.com/CairnRemembers/cairn/security/advisories/new>
2. **Email** — [licensing@cairnremembers.com](mailto:licensing@cairnremembers.com)
   with "SECURITY" in the subject.

Include the Cairn version (`cairn --version`), your OS and Python version, the steps
to reproduce, and what an attacker gains. Use synthetic data only. Never send your
real vault, transcripts, tokens or other secrets.

Cairn is maintained by one person, so timelines are best effort. Expect an
acknowledgement within 7 days. Fixes ship in a 0.4.x release, credited to you unless
you'd rather stay anonymous. Please allow time for a fix before public disclosure.

## Scope

In scope: anything that lets another website, process or user read, change or
destroy a Cairn vault, or run code through Cairn, beyond what the local user granted.
That includes:

- **The local dashboard** (`cairn dashboard`). It binds to `127.0.0.1:7331` only and
  should reject foreign `Host` headers (DNS rebinding) and cross-site state-changing
  requests.
- **The Restart endpoint** (Garden's **Restart** button,
  `python -m cairn.desktop_launcher --restart`). It should accept only exact loopback,
  same-origin requests, and it must never force-kill a running Workspace.
- **Cairn Workspace.** This covers read-only-by-default access, per-chat edit access
  limited to one ticked folder, Seat Trust Tiers (Advisory and Sandbox handling), and
  the rule that nothing is sent to an engine before you press **Send**.
- **Capture hooks and the MCP server.** This covers Claude Code hooks, Codex `notify`
  and native hooks, Antigravity hooks, and `python -m cairn mcp`: secret scrubbing
  before write, the capture off-switches (`CAIRN_CAPTURE=0`, `cairn capture off`), and
  append-only guarantees.
- **The installers and the Windows desktop launcher** (`install.ps1`, `install.sh`,
  `--install-shortcut`).

Out of scope:

- Attacks that need prior control of your user account or machine.
- Behaviour of the third-party AI apps, CLIs and model providers you connect.
- Exposing the dashboard beyond loopback yourself, for example with a proxy or port
  forward.
- Findings from automated scanners without a demonstrated impact.
