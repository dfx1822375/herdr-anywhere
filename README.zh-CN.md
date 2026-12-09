# Herdr Anywhere

[English](README.md) | [简体中文](README.zh-CN.md)

**电脑多项目 AI 指挥台 × 手机 T3 原生无缝续聊**——面向 Windows + WSL 重度 **Codex** / **Claude Code** / **Antigravity** 用户的完整 [Herdr](https://herdr.dev) 布局与远程协同套件。

> 在电脑上用 Herdr 高效管理几十个项目与多路 Agent 会话；离开工位拿起手机，打开官方 **T3 Code** App 直接接着聊正在跑的同一个会话——**原生气泡、原生审批按钮、零延迟、0 额外 Token、电脑聊完自动同步，连 T3 缺失的 Antigravity 5h / 周额度也一并补齐。**

---

## 为什么做 Herdr Anywhere？

用过多个 AI Coding CLI（Codex / Claude Code / Antigravity）的人通常会遇到四个痛点：

1. **离开电脑就失联**：电脑上跑着长任务或等确认，手机只能连丑陋的 SSH 小黑框，屏幕小、难操作；
2. **手机电脑两张皮**：在手机新开会话没有电脑的现场上下文，回到电脑又接不上；
3. **多项目多会话难管**：几十个项目切来切去、弹窗确认频繁打断、每个会话花了多少 Token 看不清；
4. **额度分散难盯**：T3 手机端 `Usage → Limits` 默认看不到 Antigravity 的 5h 与周剩余额度。

**Herdr Anywhere 一套全解决。**

---

## 核心亮点

### 📱 手机 T3 原生无缝续聊（不是远程终端，是原生聊天！）

- **告别手机小黑框，全原生交互**：通过纯本地 ACP v1 协议桥（`herdr-t3-bridge`），把电脑 Herdr 正在运行的 Codex / Claude Code / Antigravity 终端直接映射为官方 T3 App 里的**原生 Markdown 气泡、思考折叠、工具调用卡片和审批按钮**。
- **毫秒级直达，0 额外 Token**：没有任何中间大模型转发或总结，手机打字直达电脑原终端，回复直接解析本地结构化 JSONL 实时回传，Token 消耗与电脑键盘直打完全一致。
- **电脑 ⇄ 手机无感双向同步**：
  - 电脑端刚聊完一轮，后台轻量进程（平时仅 `stat` 文件大小，近乎 0% CPU）2 秒内自动将「用户消息 + 最终回复」镜像成手机端原生气泡，**手机点开即看最新上下文**；
  - 手机发消息直达电脑原终端，回到电脑窗格上下文 100% 连续。
- **终端退出了也能自动续聊**：电脑上的原终端哪怕中途关了或重启了，手机继续发消息时后台会自动在原项目目录按原会话 ID 重新拉起并由桌面 Herdr 自动接纳，真正做到**永不断联**。
- **一线程管全目录（`/resume` 原生选择卡片）**：不必每个会话都同步一次！右键项目接入入口后，手机发 `/resume` 直接弹出 **T3 原生上下可选卡片**，列出同目录下所有在线与历史会话，点选即切换或自动拉起续聊。
- **打通 T3 原生缺失的 Antigravity 5h / 周额度**：
  - 后台 `herdr-quota.service` 自动接入 T3 的 `Usage → Limits`，**手机端直接并排查看 Codex 与 Antigravity（Gemini + Claude/GPT 两组）的 5h / 周额度与重置倒计时**；
  - 聊天内发 `/status` 同样秒查当前终端状态、全账号 5h / 周额度与本会话精确 Token 用量。
- **按需勾选，清爽不污染侧栏**：窗格顶栏一键 **`接入 T3`**、底栏 **`T3 同步`** 批量勾选、项目右键一键接入，想同步哪个就同步哪个；内置防抢占保护，绝不破坏 WSL 代理环境。

### 🖥️ 桌面多项目 AI 指挥台

左侧可在「项目」和「动态」之间切换，工作区标签页支持按 Agent 或工具分组。底部 Dock 提供额度速览、设置、远端主机管理和可选的 Insights 入口。

- **中文多级项目分组树（`cli-projects`）**：支持置顶、折叠分组、实时运行态图标（运行中 / 待确认 / 已完成 / 空闲）与在线会话数统计；左栏收窄后自动切换紧凑图标栏；添加项目支持系统选择器 + WSL `wslpath` 自动转换。
- **统一查看账号额度（`cli-quota`）**：鼠标悬停左侧 **Agent 额度** 弹出富交互速览卡片（`HoverCard`），支持 5 小时 / 周限额迷你进度条与原地刷新；点击进入双列总览面板，一屏查看 Codex、Antigravity 各模型组与 Claude Code 的剩余额度、三档语义预警、恢复倒计时与 Claude 一键采样配置。
- **单窗格精确会话 Token 用量（`cli-pane` + `cli-usage`）**：每个 Codex / Claude Code / Antigravity 窗格顶栏内置 **`会话用量`** 按钮，按 PID 精确锁定当前会话，每 12 秒自动刷新请求数、非缓存输入、缓存读写、输出与上下文占比。
- **Windows 桌面通知 + 消息记录 + 一键快捷审批（`cli-tabs` + `cli-alert-history` + `wsl-hooks`）**：
  - 任务完成或卡在审批时弹出 Windows Toast，点击直达对应窗格；右下角 **`消息记录`** 留存最近 100 条提醒；
  - 可选开启 `wsl-hooks/herdr-win-approval.py`，Codex / Claude Code 的简短 Shell 权限确认**不用切回窗口，直接在 Windows 弹窗里点「仅允许本次 / 拒绝 / 查看会话」**。
- **高自治 + 安全护栏启动预设（`programs.json`）**：默认给三大 Agent 配好“省去频繁回车、同时保留安全边界”的启动参数：
  - Codex：`codex --no-daemon --approve-for-me`（官方 `2. Approve for me` 自动安全审查）
  - Claude Code：`claude --permission-mode auto`
  - Antigravity：`agy --mode auto`

---

## 手机端斜杠命令一览（全部本地秒回，0 Token）

| 命令 | 作用 |
| :--- | :--- |
| `/resume` | 弹出 T3 原生交互选择卡片，一键切换同目录所有在线终端或自动拉起磁盘历史会话（也支持 `/resume 2` 或关键词直达） |
| `/status` | 秒查当前绑定终端状态、**Codex + Antigravity 5h / 周额度与重置倒计时**、本会话 Token 与上下文占比 |
| `/sync` | 手动增量同步电脑端记录，或 `/sync 10` 回看最近 10 条电脑端完整对话 |
| `/new codex\|claude\|agy` | 直接在电脑当前项目目录新建对应 Agent 会话并无缝切换过去 |

---

## 仓库结构

```text
herdr-anywhere/
├── README.md                          # 英文文档（默认）
├── README.zh-CN.md                    # 简体中文文档
├── RECIPE.md                          # Herdr 官方规范配方（用于 AI 一键安装）
├── layouts/
│   └── herdr-anywhere.json            # 完整桌面布局
├── mods/
│   ├── cli-projects/                  # 左侧中文项目分组树（初始为空模板）
│   ├── cli-tabs/                      # 顶部标签栏与 Windows 弹窗通知
│   ├── cli-pane/                      # 窗格顶栏（会话用量 + 一键接入 T3）
│   ├── cli-quota/                     # 账号限额与恢复时间
│   ├── cli-usage/                     # 会话精确 Token 统计
│   ├── cli-alert-history/             # 右下角消息记录（最近 100 条）
│   └── cli-t3-sync/                   # 右下角 T3 批量同步弹窗
├── programs.json                      # 可选：三大 Agent 高自治+安全护栏启动预设
├── install.ps1                        # Windows 一键安装脚本
├── wsl-hooks/                         # 可选：Windows 弹窗快捷审批钩子
│   ├── herdr-win-approval.py
│   └── install-hooks.sh
└── herdr-t3-bridge/                   # 可选：WSL → T3 Code 手机端无缝同步与额度服务
```

---

## 安装方式

### 方式一：Herdr 原生 AI 一键安装（推荐）

打开 Herdr，把本仓库地址直接发给你的 Agent（Codex / Claude Code / Antigravity）：

> “帮我安装这个 Herdr 布局：`https://github.com/dfx1822375/herdr-anywhere`”

Agent 会按 Herdr `AGENTS.md` 规范自动审计权限、复制 `layouts/` 与 `mods/`（绝不覆盖你已有文件）、自动适配本机环境、跑完 `herdr-app check` 并切到 `herdr-anywhere` 布局（随时按 `Ctrl+Shift+L` 切回原布局）。

### 方式二：一键脚本安装（Windows + WSL）

1. **安装桌面端布局与 Mod（Windows PowerShell）**：
   ```powershell
   git clone https://github.com/dfx1822375/herdr-anywhere.git
   cd herdr-anywhere

   # 仅安装布局与 Mod（不动现有 shared.json / programs.json）
   .\install.ps1

   # 如需同时启用三大 Agent 高自治启动参数（自动备份原 programs.json）：
   .\install.ps1 -IncludePrograms
   ```
   装完后在 Herdr 里按 `Ctrl+Shift+L` 切到 **`herdr-anywhere`** 即可。

   如需采集 Claude Code 额度，在 WSL 中进入仓库目录，运行 `python3 mods/cli-quota/quota.py configure-claude`。已有状态栏时，命令会给出可附加到现有脚本的采样指令。支持的订阅会话收到回复后，Claude Code 才会提供额度数据。 [Claude Code 状态栏字段](https://code.claude.com/docs/en/statusline)

2. **（可选，强烈推荐）启用手机 T3 无缝续聊 + Antigravity 额度（WSL 终端）**：
   > 前置条件：WSL 中已安装并运行 `herdr-core`（`hc`）与 `t3`（T3 Code Server）。
   ```bash
   cd ~/herdr-anywhere/herdr-t3-bridge
   ./install.sh
   herdr-t3-sync status
   ```

3. **（可选）启用 Windows 弹窗「仅允许本次 / 拒绝」快捷审批（WSL 终端）**：
   ```bash
   cd ~/herdr-anywhere/wsl-hooks
   ./install-hooks.sh
   ```

---

## 隐私与安全设计

- 仓库已完成全量脱敏：`mods/cli-projects/catalog.js` 为空模板，不含任何个人路径、账号、会话 ID、密钥或 `.exe` 预编译二进制；
- 所有跨 Windows / WSL 路径均动态探测（支持 `HERDR_SHARED_JSON`、`HERDR_WSL_HOME`、`HERDR_TOAST_SCRIPT` 覆盖）；
- `herdr-t3-bridge` 为纯 Python 3 标准库实现，零第三方依赖、零 LLM 中转、不额外消耗任何 Token。

## License

MIT
