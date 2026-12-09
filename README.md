# Herdr Anywhere

[English](README.md) | [简体中文](README.zh-CN.md)

**Desktop Multi-Project AI Command Center × Native T3 Mobile Continuation** — a complete [Herdr](https://herdr.dev) layout, mod suite, and mobile bridge built for heavy Windows + WSL **Codex**, **Claude Code**, and **Antigravity** users.

> Run dozens of projects and parallel AI coding agents cleanly on your PC with Herdr. Step away from your desk, pick up your phone, and open the official **T3 Code** app to continue the exact same live session—with **native chat bubbles, native approval buttons, zero latency, zero extra tokens, automatic PC-to-phone sync, and Antigravity 5h/weekly quota tracking right inside T3**.

---

## Why Herdr Anywhere?

If you run multiple AI coding CLIs (`Codex`, `Claude Code`, `Antigravity`) every day, you probably hit four recurring frustrations:

1. **Disconnected the moment you leave your desk**: long tasks or permission prompts stall on your PC, leaving you stuck squinting at a tiny mobile SSH terminal.
2. **Split brain between PC and phone**: starting a fresh mobile chat loses your desktop terminal context, and returning to your PC means losing the mobile thread.
3. **Chaotic multi-project juggling**: switching across dozens of workspaces, losing track of which agent is blocked on approval, and having no clear view of per-session token spend.
4. **Fragmented quota visibility**: T3's `Usage → Limits` view does not natively show Antigravity's 5-hour and weekly quota limits.

**Herdr Anywhere solves all four in one integrated setup.**

---

## Highlights

### 📱 Native T3 Mobile Continuation (Not a Remote Terminal — Native Chat!)

- **Ditch tiny SSH boxes for native UI**: a pure-local ACP v1 protocol bridge (`herdr-t3-bridge`) maps your live desktop Herdr terminals (`Codex` / `Claude Code` / `Antigravity`) directly into the official T3 Code app—complete with **native Markdown bubbles, collapsible reasoning, tool-call cards, and one-tap approval buttons**.
- **Millisecond delivery, 0 extra tokens**: no intermediary LLM proxy or summarizer. Messages sent from your phone go straight into the live desktop terminal, and replies stream back by parsing local structured JSONL logs—exact same token usage as typing on your keyboard.
- **Seamless PC ⇄ Phone two-way sync**:
  - Finished a turn on your PC? A lightweight background mirror (stat-only when idle, near-0% CPU) automatically pushes the user prompt + final reply to your phone as native bubbles within ~2 seconds, so **your phone is always up to date the instant you open it**.
  - Reply from your phone and it injects directly into your desktop terminal, keeping your PC pane 100% continuous when you get back.
- **Auto-resume even if the desktop terminal closed**: if the original PC terminal exited or restarted, sending a message from T3 mobile automatically relaunches the session in the original directory by its native session UUID and lets desktop Herdr adopt it—**never lose a thread**.
- **One thread for an entire project (`/resume` interactive picker card)**: no need to sync every tab manually. Bind a project once, then type `/resume` on your phone to pop a **native T3 interactive picker card** listing all live and disk-history sessions in that directory—tap to switch or auto-resume.
- **Brings Antigravity 5h / weekly quotas into T3**:
  - Background `herdr-quota.service` plugs directly into T3's native `Usage → Limits` view, showing **Codex alongside Antigravity (Gemini + Claude/GPT pools) 5h & weekly quotas with reset countdowns**.
  - Type `/status` in chat anytime to check terminal binding status, all account 5h/weekly quotas, and exact per-session token usage.
- **Opt-in sync, clutter-free sidebar**: toggle per pane with **`接入 T3`** in the pane header, batch-select via **`T3 同步`** in the status bar, or right-click any project in the sidebar. Built-in autostart guard ensures background services never hijack your WSL proxy environment.

### 🖥️ Desktop Multi-Project AI Command Center

Switch between projects and live agents in the sidebar, and group workspace tabs by agent or tool. The bottom dock provides quota previews, settings, machine controls, and an entry for the optional Insights mod.

- **Grouped Project Tree (`cli-projects`)**: pinned section on top, collapsible folders, real-time status icons (working / blocked / done / idle), and active session counts. Automatically collapses into a compact icon rail when narrowed; supports native folder picking with automatic WSL `wslpath` conversion.
- **Exact Per-Pane Session Token Usage (`cli-pane` + `cli-usage`)**: every Codex / Claude Code / Antigravity pane header includes a **`会话用量`** button locked to that exact pane's PID and native session UUID, refreshing every 12 seconds with request count, uncached input, cache read/write, output, context percentage, and estimated cost.
- **Account Limits (`cli-quota`)**: hover **Agent 额度** in the sidebar for an interactive quick-view `HoverCard` with live 5-hour/weekly progress bars and in-place refresh, or open the full tab for a 2-column overview of Codex, Antigravity model groups, and Claude Code with semantic status colors, reset countdowns, and one-click Claude sampling setup.
- **Windows Toast Alerts + Alert History + Quick Toast Approval (`cli-tabs` + `cli-alert-history` + `wsl-hooks`)**:
  - Pops a Windows Toast notification whenever an agent finishes or blocks on approval; clicking jumps straight to the source pane. Bottom-right **`消息记录`** keeps the latest 100 alerts.
  - Optional `wsl-hooks/herdr-win-approval.py` adds **Allow once / Deny / View session** action buttons directly inside the Windows Toast for short Codex / Claude Code shell permission prompts—approve without even switching windows.
- **High-Autonomy + Guardrail Launch Presets (`programs.json`)**: optional ready-to-use launch presets that cut down repetitive confirmation prompts while keeping safety guardrails intact:
  - Codex: `codex --no-daemon --approve-for-me`
  - Claude Code: `claude --permission-mode auto`
  - Antigravity: `agy --mode auto`

---

## Mobile Slash Commands (Local, Instant, 0 Tokens)

| Command | Description |
| :--- | :--- |
| `/resume` | Opens a native T3 interactive picker card to switch between all live terminals and disk-history sessions in the same directory (also supports `/resume 2` or keyword matching) |
| `/status` | Shows bound terminal state, **Codex + Antigravity 5h/weekly quotas & reset countdowns**, and exact session token usage / context ratio |
| `/sync` | Pulls recent PC-side conversation turns on demand, or `/sync 10` to replay the last 10 desktop turns |
| `/new codex\|claude\|agy` | Spawns a fresh agent session in the current project directory on your PC and switches the mobile thread to it seamlessly |

---

## Repository Structure

```text
herdr-anywhere/
├── README.md                          # English documentation
├── README.zh-CN.md                    # Simplified Chinese documentation
├── RECIPE.md                          # Herdr layout recipe (for AI one-click install)
├── layouts/
│   └── herdr-anywhere.json            # Full desktop layout definition
├── mods/
│   ├── cli-projects/                  # Grouped project tree sidebar (clean empty catalog)
│   ├── cli-tabs/                      # Workspace tab bar & Windows Toast notifier
│   ├── cli-pane/                      # Pane header (Session Usage + one-click T3 bind)
│   ├── cli-quota/                     # Account usage limits and reset times
│   ├── cli-usage/                     # Exact PID-to-session token usage tracker
│   ├── cli-alert-history/             # Bottom-right alert history popup (last 100 alerts)
│   └── cli-t3-sync/                   # Bottom-right T3 batch sync manager
├── programs.json                      # Optional: high-autonomy agent launch presets
├── install.ps1                        # Windows one-click installer
├── wsl-hooks/                         # Optional: interactive Windows Toast approval hook
│   ├── herdr-win-approval.py
│   └── install-hooks.sh
└── herdr-t3-bridge/                   # Optional: WSL → T3 Code mobile bridge & quota service
```

---

## Installation

### Option 1: Herdr Native AI One-Click Install (Recommended)

Open Herdr and send this repository URL to your AI agent (Codex / Claude Code / Antigravity):

> "Install this Herdr layout for me: `https://github.com/dfx1822375/herdr-anywhere`"

Following Herdr's `AGENTS.md` workflow, the agent will audit permissions, copy `layouts/` and `mods/` without overwriting your existing files, adapt local paths, run `herdr-app check`, and switch to the `herdr-anywhere` layout (press `Ctrl+Shift+L` anytime to switch back).

### Option 2: Scripted Install (Windows + WSL)

1. **Install the desktop layout and mods (Windows PowerShell)**:
   ```powershell
   git clone https://github.com/dfx1822375/herdr-anywhere.git
   cd herdr-anywhere

   # Install layout and mods only (leaves existing shared.json / programs.json untouched)
   .\install.ps1

   # Optional: also apply the high-autonomy launch presets (backs up existing programs.json)
   .\install.ps1 -IncludePrograms
   ```
   Then press `Ctrl+Shift+L` in Herdr and select **`herdr-anywhere`**.

   For Claude Code limits, run `python3 mods/cli-quota/quota.py configure-claude` from the repository in WSL. The command preserves an existing status-line configuration and prints the sampler command if you need to add it to your script. Claude Code supplies quota data after an eligible subscription session receives a reply. [Claude Code status-line fields](https://code.claude.com/docs/en/statusline)

2. **(Optional, Recommended) Enable T3 Mobile Continuation + Antigravity Quotas (WSL)**:
   > Prerequisite: `herdr-core` (`hc`) and `t3` (T3 Code Server) installed and running in WSL.
   ```bash
   cd ~/herdr-anywhere/herdr-t3-bridge
   ./install.sh
   herdr-t3-sync status
   ```

3. **(Optional) Enable Interactive Windows Toast Approval Buttons (WSL)**:
   ```bash
   cd ~/herdr-anywhere/wsl-hooks
   ./install-hooks.sh
   ```

---

## Privacy & Security

- **Clean & sanitized**: `mods/cli-projects/catalog.js` ships as an empty template with zero personal paths, accounts, session UUIDs, secrets, or precompiled `.exe` binaries.
- **Zero hardcoded paths**: all Windows/WSL bridges auto-discover paths dynamically (with optional overrides via `HERDR_SHARED_JSON`, `HERDR_WSL_HOME`, and `HERDR_TOAST_SCRIPT`).
- **Pure Python 3 stdlib**: `herdr-t3-bridge` has zero third-party dependencies, zero external relay servers, and consumes zero extra LLM tokens.

## License

MIT
