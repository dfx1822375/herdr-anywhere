# herdr-t3-bridge

将 Windows Herdr 工作台中的会话**按需勾选接入 T3 Code 原生聊天**，在手机 T3 App 上直接以原生 Markdown 聊天气泡、工具折叠卡片与原生审批按钮低延迟操作回复，无需在手机端打开终端，也不经过额外大模型中转。

## 工作原理

```text
Windows Herdr 工作台（窗格标题栏「接入 T3」按钮 / 底栏「T3 同步」批量勾选弹窗）
    ↓ exec on wsl: herdr-t3-sync
WSL T3 Code Server (Local ACP Provider: `herdr` -> ~/.local/bin/herdr-acp)
    ↕ 毫秒级 ACP JSON-RPC（零 LLM 中转、零额外 Token）
WSL Herdr Core（正在运行的原终端，支持 Codex / Claude Code / Antigravity / Shell）
    ├── 输入：hc send / hc keys 直达原终端；原终端已退出时自动按原会话 ID 拉起续聊
    ├── 输出：优先实时解析本地结构化 JSONL 日志 → 原生气泡/思考/工具卡片（屏幕增量兜底）
    └── 确认：终端 blocked 状态 → 弹出 T3 原生确认按钮卡片 → 点选回填原终端
```

## Herdr 端入口

1. **按项目一键接入（推荐，每项目只需同步一次）**：
   - 在 Herdr 左侧项目列表右键任意 WSL 项目 → 选择 **`接入 T3（手机可用 /resume 切会话）`**（或选择 **`同步此项目全部在线会话到 T3`**）；
   - 接入后手机端在该线程里用 `/sessions`、`/resume`、`/new` 即可管完同目录下所有在线和历史会话。
2. **单会话一键开关**（位于每个 WSL 窗格标题栏「会话用量」按钮左侧）：
   - 未接入时显示 **`接入 T3`**，点击一键同步到 T3 原生聊天侧栏；
   - 已接入时高亮显示 **`已接入 T3 ✓`**，点击可选择「仅取消接入（保留 T3 记录）」「取消并归档 T3 线程」或「打开批量勾选管理」。
3. **批量勾选管理弹窗**（位于底栏右下角「消息记录」左侧 **`T3 同步`** 按钮）：
   - 列出当前所有 WSL Herdr 会话（含项目分组、标题、Agent 类型、实时状态）；
   - 自由勾选 / 取消勾选多个会话，支持「取消勾选时同时归档 T3 线程」，点击 **`同步变更`** 一次性推送到 T3。

## 手机端体验与斜杠命令

- 打开官方 T3 App，直接进入对应项目侧栏即可看到接入的会话，与普通 T3 线程完全一致。
- 直接打字回复 → 毫秒级送到电脑 Herdr 正在跑的同一个终端，回到电脑窗格上下文完全连续。
- 在聊天输入框输入 `/` 支持以下原生斜杠命令（零 LLM 延迟）：
  - **`/resume`**（也可带编号或关键词，如 `/resume 2`）：弹出 T3 原生可选会话卡片，列出当前目录下所有 **正在 Herdr 中运行的会话** + **磁盘上的 Codex / Claude Code / Antigravity 历史会话**，上下方向键或直接点击即可无缝切换或自动拉起续聊；
  - **`/sync`**（支持 `/sync` 增量同步 或 `/sync 10` 回看最近 10 条）：`herdr-quota.service` 后台已默认自动将电脑端完成的新对话以原生气泡实时镜像到手机端；若需手动回看更早历史，可随时发送 `/sync 10`；
  - **`/new codex|claude|agy`**：在当前目录新建 Herdr 会话并切换；
  - **`/status`**：查看当前绑定的终端、Agent、运行状态、**Codex 与 Antigravity（Gemini / Claude&GPT）的 5h / 周额度使用率与重置倒计时**，以及本会话 Token 用量（同时在 T3 手机端 `Usage → Limits` 页面自动通过本地 `herdr-quota.service` 展示 Antigravity 额度）。
- 原终端弹出确认时 → 手机端显示原生「确认 / 第二项 / 拒绝」按钮卡片，点选即可继续。
- 如果原 Herdr 终端中途退出或关闭 → 线程仍保留在 T3 中；手机继续发消息时，`herdr-acp` 自动在原项目目录用 `codex resume` / `claude --resume` / `agy --conversation` 重新拉起终端，并由桌面 Herdr 自动接纳。

## 安装与卸载

```bash
# 安装 WSL 命令并向 T3 Code 注册本地 Herdr ACP Provider
cd ~/herdr-t3-bridge
./install.sh

# 检查状态与列出可同步会话
herdr-t3-sync status
herdr-t3-sync list

# 卸载（自动注销 T3 中的 Herdr Provider 并删除命令）
./uninstall.sh                 # 保留 ~/.local/state/herdr-t3-bridge 状态
./uninstall.sh --purge-state   # 同时清理状态目录
```

## 自动化测试

```bash
cd ~/herdr-t3-bridge
python3 -m unittest discover -s tests -v
```
