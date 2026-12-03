#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"

mkdir -p "${BIN_DIR}"

cat > "${BIN_DIR}/herdr-acp" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="${REPO_DIR}\${PYTHONPATH:+:\${PYTHONPATH}}"
exec python3 -m herdr_t3_bridge.acp_server "\$@"
EOF

cat > "${BIN_DIR}/herdr-t3-sync" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="${REPO_DIR}\${PYTHONPATH:+:\${PYTHONPATH}}"
exec python3 -m herdr_t3_bridge.sync_cli "\$@"
EOF

cat > "${BIN_DIR}/herdr-quota-server" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="${REPO_DIR}\${PYTHONPATH:+:\${PYTHONPATH}}"
exec python3 -m herdr_t3_bridge.agy_quota "\$@"
EOF

chmod +x "${BIN_DIR}/herdr-acp" "${BIN_DIR}/herdr-t3-sync" "${BIN_DIR}/herdr-quota-server"
pkill -f "herdr_t3_bridge.acp_server" >/dev/null 2>&1 || true
echo "已安装命令: ${BIN_DIR}/herdr-acp, ${BIN_DIR}/herdr-t3-sync, ${BIN_DIR}/herdr-quota-server"

UNIT_DIR="${HOME}/.config/systemd/user"
mkdir -p "${UNIT_DIR}"
cat > "${UNIT_DIR}/herdr-quota.service" <<EOF
[Unit]
Description=Herdr Antigravity Quota HTTP Source for T3 Code
After=network.target

[Service]
Type=simple
ExecStart=${BIN_DIR}/herdr-quota-server --serve --host 127.0.0.1 --port 3774
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload >/dev/null 2>&1 || true
  systemctl --user enable --now herdr-quota.service >/dev/null 2>&1 || true
  systemctl --user restart herdr-quota.service >/dev/null 2>&1 || true
fi

if "${BIN_DIR}/herdr-t3-sync" setup >/dev/null 2>&1; then
  echo "已向 T3 Code 注册本地 Herdr ACP Provider 与 Antigravity 额度源。"
else
  echo "提示: T3 服务未就绪，稍后可手动运行 herdr-t3-sync setup 注册 Provider。"
fi
