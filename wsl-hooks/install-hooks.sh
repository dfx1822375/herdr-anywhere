#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"

mkdir -p "${BIN_DIR}"
install -m 700 "${SCRIPT_DIR}/herdr-win-approval.py" "${BIN_DIR}/herdr-win-approval.py"

echo "已安装 Windows 弹窗快捷审批脚本: ${BIN_DIR}/herdr-win-approval.py"
echo ""
echo "如需启用，请在对应 Agent 的 hooks 配置中添加 PermissionRequest 钩子："
echo "  - Claude Code (~/.claude/settings.json): command = \"${BIN_DIR}/herdr-win-approval.py 'Claude Code'\""
echo "  - Codex (~/.codex/hooks.json):           command = \"${BIN_DIR}/herdr-win-approval.py Codex\"（并在 Codex 内运行 /hooks 设为信任）"
