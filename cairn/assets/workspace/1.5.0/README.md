# Cairn Workspace

**A local-first room where Claude, Codex and Gemini work together on your project, with you in charge.**

Cairn Workspace (bundle 1.5.0) ships inside Cairn 0.4.2. It gives the AI tools you already use one shared chat on your own computer. There's nothing extra to install. The full guide is in Cairn's [README](https://github.com/CairnRemembers/cairn/blob/v0.4.2/README.md#cairn-workspace) and [QUICKSTART §8](https://github.com/CairnRemembers/cairn/blob/v0.4.2/QUICKSTART.md#8--cairn-workspace--your-ai-teammates-in-one-room--new-in-040).

> **Platform:** tested on Windows. macOS/Linux support is partial in 0.4.2.

## Start it

1. Run `cairn dashboard` and open Garden at `http://127.0.0.1:7331/garden`.
2. Click **Workspace** in the header.
3. The first time, the Living Stones card does three checks. It shows the `claude`, `codex` and `gemini` CLIs Cairn found (a missing one says *not installed*). It lets you tick the project folders fresh chats may use. It summarizes what Start agrees to.
4. Press **Start workspace**. After that, Start is one click.

Nothing runs, and no engine starts, until you press Start. **Garden** in the sidebar takes you back. Leaving never stops the Workspace; **Stop workspace** does.

## The rules

- **Local-first.** Messages, replies and pictures stay on this computer. Nothing goes to an engine until you press **Send**, and every message is saved locally before it's delivered.
- **Read-only by default.** A fresh chat can read and answer but can't change files. You can let one teammate edit, one chat at a time, inside one project folder you ticked.
- **Uses what you have.** Cairn finds the CLIs already installed. It never downloads an engine.
- **Provenance you can read.** Each message's *Details* shows what was sent, to whom, and with what context.

## What you get

- **Living Stones.** Each teammate is a stone in the sidebar with its own rock, color, role and instructions. Several teammates can share an engine.
- **Fresh or linked chats.** Start a fresh CLI chat, with a **Copy resume command** button to reopen it in its own tool. Or link a Claude, Codex Desktop or Antigravity chat that's already open on the folder.
- **Baton handoffs.** With **Collaborate** on, a teammate can end its reply with `NEXT: <Name>` or `NEXT: ALL` to pass the turn. A handoff limit pauses long chains (**Continue** / **Stop**).
- **Live context meters.** Each teammate shows how full its own context window is, or raw tokens when the engine reports no window. Near the limit, Cairn offers **Hand off now** to a fresh seat with the same teammate, folder and access, or **Stay seated**.
- **Seat Trust Tiers.** Each teammate can be **Trusted Peer**, **Advisory / Contributor** or **Sandbox / Observer**. A teammate that silently falls back to a smaller model is badged **Fallback → Advisory**. You can turn this on or off in **Preferences**.
- **Pop out.** Open the Workspace in its own window beside Garden (allow pop-ups for Cairn's local address).

## Where your data lives

The Workspace keeps its own local history in `~/.cairn-everyday` (the folder name is an internal identifier). Replies are recorded in Cairn's append-only vault at `~/.cairn/`. Nothing is sent anywhere except to the engines you chose, when you press **Send**.

## Security

Please report vulnerabilities privately. See [SECURITY.md](https://github.com/CairnRemembers/cairn/blob/v0.4.2/SECURITY.md).

## License

Cairn Workspace is part of Cairn and is covered by the `LICENSE` file in this folder and Cairn's [Business Source License 1.1](https://github.com/CairnRemembers/cairn/blob/v0.4.2/LICENSE).
