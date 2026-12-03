# Herdr Anywhere

A desktop-to-mobile AI coding command center for Herdr (Windows + WSL), pairing a grouped project-tree workbench, per-pane exact session token usage popups, and Windows interactive toast notifications with zero-latency, zero-extra-token **T3 Code** mobile continuation—so you can start Codex, Claude Code, or Antigravity on your PC and seamlessly continue, approve, switch sessions, and track 5h/weekly quotas right from your phone.

## What you see

- **Left sidebar (`sidebar`, 300px wide, `chrome` background, collapses to 44px compact rail / 76px on macOS):**
  - Top (`brand`, 46px, draggable): built-in `workspace-chrome` brand header.
  - Middle (`sidebar-lists`, split 1:1 with `min: 110px` each):
    - Upper (`spaces`, `cli-projects`): grouped project tree with pinned section on top, collapsible folders, inline live status dot/spinner and active session count, pin & quick-launch buttons on hover, and `+` add-project/group controls.
    - Lower (`agents`, built-in `agents`): live agent activity list across spaces.
  - Bottom (`sidebar-footer`, 69px): built-in `workspace-chrome` (`{ "footer": true }`) settings/controls.
- **Right work column (`work`, `canvas` background):**
  - Top (`tabs`, 42px, draggable, `cli-tabs`): workspace tab bar with agent status badges and Windows desktop toast notification triggers.
  - Main area (`work-body`, `padding: 8`, `gap: 8`):
    - Active terminal panes (`main`, `radius: 10`, `gap: 8`, `1px` `border` / `accent` on focus, `terminal_padding: [14, 12]`) with a 32px top header (`cli-pane`, always revealed) showing terminal title, `会话用量` (Session Usage) button for Codex/Claude/Antigravity panes, and `接入 T3` / `已接入 T3 ✓` one-click mobile sync toggle for WSL terminals.
    - Collapsible right utility panel (`panel`, 368px default, `min: 280`, `max: 900`, `hidden: true` by default) hosting built-in `files` and `changes` mods.
  - Bottom status bar (`status`, 28px):
    - Left (`workspace-status`, `weight: 1`): built-in `workspace-status`.
    - Right (`t3-sync`, 106px, `cli-t3-sync`): `T3 同步` batch sync manager button with synced-count badge.
    - Far right (`alert-history`, 100px, `cli-alert-history`): `消息记录` button opening a compact popup of the latest 100 completion/blocked alerts.

## How it behaves

- **Agent statuses:**
  - `working`: spinning `working`-colored SVG indicator in `cli-projects` and tab badge.
  - `blocked`: `blocked`-colored `!` badge, triggers Windows Toast notification (`windows-alert.ps1`) and logs into `cli-alert-history`; when `wsl-hooks/herdr-win-approval.py` is installed for Codex/Claude Code, short shell permission prompts show **仅允许本次 / 拒绝 / 查看会话** buttons directly in the Windows Toast. When synced to T3, `blocked` also pops native T3 mobile approval buttons.
  - `done`: solid `done`-colored dot; triggers completion toast and records in alert history.
  - `idle`: hollow ring dot.
- **Desktop clicks, menus & dialogs:**
  - Clicking a project switches to its open space; double-clicking or clicking the launch icon starts a new session (or opens a new tab in an existing space). Right-click a project or group to choose an icon or remove the entry from the tree. Removing a group moves its projects and subgroups up one level. The project directories and open sessions stay available.
  - Clicking `会话用量` from the tab bar’s `⋯` menu in a single-pane tab or from a split pane’s header opens a compact popup (`cli-usage`) strictly locked to that pane's terminal and resolved native session UUID, auto-refreshing every 12s with request count, uncached input, cache read/write, output, context usage, and estimated cost.
  - Clicking `消息记录` opens the recent 100 alerts popup; clicking an entry focuses the source terminal.
  - Folding the sidebar below 160px collapses `cli-projects` into a compact icon/initial rail aligned with built-in sidebar mods.
- **Mobile T3 continuation (`cli-t3-sync` + optional `herdr-t3-bridge`):**
  - Clicking `接入 T3` from the tab bar’s `⋯` menu or a split pane’s header, or `T3 同步` in the status bar, binds selected WSL terminals to native T3 Code chat threads (zero LLM relay, zero extra token cost).
  - Finished PC conversation turns automatically mirror into T3 mobile as native user & assistant bubbles within ~2s (and never echo back into the PC terminal).
  - If the original PC terminal exits or closes, sending a message from T3 mobile automatically resumes the session in Herdr Core using its native session UUID and desktop Herdr adopts it.
  - In T3 mobile chat, `/resume` opens a native T3 interactive picker card to switch across all live and disk-history sessions in the project directory; `/status` displays binding state, Codex + Antigravity 5h/weekly quotas with reset countdowns, and session token usage; `/sync` pulls history on demand; `/new codex|claude|agy` spawns a fresh agent session.
  - `herdr-quota.service` also feeds Antigravity (Gemini + Claude/GPT) 5h/weekly quotas directly into T3 mobile's native `Usage → Limits` page.

## Built from

- **Layout and theme:** `layouts/herdr-anywhere.json` and `themes/herdr-workbench.json`.
- **Shipped Herdr mods used:** `workspace-chrome`, `agents`, `files`, `changes`, `workspace-status`.
- **Custom mods included:**
  - `mods/cli-projects/` (`main.js`, `catalog.js`, `mod.json`, `DESIGN.md`): project tree & space/tab launcher.
  - `mods/cli-tabs/` (`main.js`, `alert-history.js`, `windows-alert.ps1`, `focus-alert.cs`, `focus-alert.ps1`, `focus-alert.vbs`, `mod.json`): tab bar & Windows Toast alerts.
  - `mods/cli-pane/` (`main.js`, `mod.json`): pane header with `会话用量` and `接入 T3` buttons.
  - `mods/cli-usage/` (`main.js`, `usage.py`, `mod.json`): exact PID-to-transcript token usage analyzer for Codex, Claude Code, and Antigravity.
  - `mods/cli-alert-history/` (`main.js`, `mod.json`): bottom-right alert history popup (also supports `{ "mode": "insights" }` if third-party `insights` mod is installed).
  - `mods/cli-t3-sync/` (`main.js`, `mod.json`): bottom-right T3 batch sync dialog & single-pane toggle menu.
- **Herdr APIs & commands called:** `spaces`, `tabs`, `panes`, `terminals`, `agents`, `focused`, `theme`, `shared`, `setShared`, `openOverlay`, `closeOverlay`, `pickFolder`, `exec`, `hc`, `run` (`space.new`, `space.select`, `tab.new`, `pane.focus`, `pane.split`, `pane.close`, `pane.zoom`).
- **External programs invoked (optional / platform-scoped):**
  - `python3` / `python` (for `cli-usage/usage.py` and `herdr-t3-bridge`).
  - `powershell.exe` / `wsl.exe` / `wslpath` (Windows Toast alerts & WSL folder picking).
  - `~/.local/bin/herdr-t3-sync` on WSL (only when clicking T3 sync buttons).
- **Optional companion modules in this repo:**
  - `programs.json`: safer high-autonomy launcher flags (`codex --no-daemon --approve-for-me`, `claude --permission-mode auto`, `agy --mode auto`).
  - `herdr-t3-bridge/`: WSL-side pure-stdlib ACP v1 server (`herdr-acp`), `herdr-t3-sync` CLI, Antigravity `/usage` HTTP quota source (`herdr-quota.service` for T3 `Usage → Limits`), and automatic PC-to-Phone conversation mirroring.
  - `wsl-hooks/herdr-win-approval.py`: optional Codex & Claude Code `PermissionRequest` hook for interactive Windows Toast buttons.

## Watch out

- **Platform assumptions:** `cli-tabs` Windows Toast notifications and `herdr-t3-bridge` target **Windows + WSL**. On macOS or native Linux, the layout, `cli-projects`, `cli-pane`, `cli-usage`, and `cli-alert-history` still work, while PowerShell toast alerts and WSL T3 sync buttons gracefully no-op unless adapted.
- **Empty initial project catalog:** `mods/cli-projects/catalog.js` ships empty (`groups: [], projects: [], pinned: [], collapsed: []`); add your own projects via the sidebar `+` button.
- **T3 buttons are optional:** If you do not install `herdr-t3-bridge` on WSL, simply ignore the `接入 T3` / `T3 同步` buttons or remove the `t3-sync` block from `layouts/herdr-anywhere.json`.
- **Optional `focus-alert.exe`:** Binary executables are not committed to Git. `install.ps1` compiles `mods/cli-tabs/focus-alert.cs` locally using Windows `.NET csc.exe` when available; otherwise `windows-alert.ps1` automatically falls back to `focus-alert.vbs` / `focus-alert.ps1`.
- **Third-party `insights` mod:** Not bundled here. If you separately install `herdr-insights`, you can add a 36px block `{ "mod": "cli-alert-history", "props": { "mode": "insights" } }` above `sidebar-footer`.

## Done when

- `herdr-app check` passes with zero `.error` files for all 6 mods (`cli-projects`, `cli-tabs`, `cli-pane`, `cli-usage`, `cli-alert-history`, `cli-t3-sync`).
- `layout.switch { "name": "herdr-anywhere" }` shows the project tree and Agents list on the left, a single title row for a single terminal, individual headers for split panes, and the bottom status bar.
- Adding a project via `+` in the left sidebar and clicking it opens a working space/tab; clicking `会话用量` on an active Codex/Claude/Antigravity pane displays token usage without freezing.
- Optional: after running `herdr-t3-bridge/install.sh` on WSL, `herdr-t3-sync status` reports Herdr Core and T3 Server healthy, `/resume` opens an interactive session picker card on T3 mobile, `/status` shows Codex + Antigravity 5h/weekly quotas, and `python3 -m unittest discover -s tests -v` passes all 21 tests.
