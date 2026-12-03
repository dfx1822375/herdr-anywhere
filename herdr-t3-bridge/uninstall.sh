#!/usr/bin/env bash
set -euo pipefail

BIN_DIR="${HOME}/.local/bin"

if [[ -x "${BIN_DIR}/herdr-t3-sync" ]]; then
  "${BIN_DIR}/herdr-t3-sync" unregister >/dev/null 2>&1 || true
fi

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user disable --now herdr-quota.service >/dev/null 2>&1 || true
  rm -f "${HOME}/.config/systemd/user/herdr-quota.service"
  systemctl --user daemon-reload >/dev/null 2>&1 || true
fi

rm -f "${BIN_DIR}/herdr-acp" "${BIN_DIR}/herdr-t3-sync" "${BIN_DIR}/herdr-quota-server"
echo "已移除 ~/.local/bin/herdr-acp、herdr-t3-sync 与 herdr-quota-server"

if [[ "${1:-}" == "--purge-state" ]]; then
  rm -rf "${HOME}/.local/state/herdr-t3-bridge"
  echo "已清除同步状态目录 ~/.local/state/herdr-t3-bridge"
fi
