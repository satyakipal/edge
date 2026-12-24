#!/usr/bin/env bash
# Installs or updates the Edge host script on this host. Run as root from the agent folder:
#   sudo EDGE_AGENT_TOKEN=... [EDGE_AGENT_ALLOW=10.0.0.5] [EDGE_AGENT_NAT_IP=...] bash install_agent.sh
# Running it again updates the script and keeps /etc/edge-agent.env.
set -euo pipefail
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "Run this as root."; exit 1; }
command -v python3 >/dev/null || { echo "python3 is missing. Install it first: dnf install -y python3"; exit 1; }

id edge-agent >/dev/null 2>&1 || useradd --system --no-create-home --shell /sbin/nologin edge-agent
install -d -m 755 /opt/edge-agent
install -m 755 edge_agent.py /opt/edge-agent/edge_agent.py
install -m 644 edge-agent.service /etc/systemd/system/edge-agent.service

if [ ! -f /etc/edge-agent.env ]; then
  [ -n "${EDGE_AGENT_TOKEN:-}${EDGE_AGENT_ALLOW:-}" ] || { echo "Give EDGE_AGENT_TOKEN (agent.token on the Edge server)."; exit 1; }
  umask 077
  {
    echo "EDGE_AGENT_TOKEN=${EDGE_AGENT_TOKEN:-}"
    echo "EDGE_AGENT_ALLOW=${EDGE_AGENT_ALLOW:-}"
    echo "EDGE_AGENT_PORT=${EDGE_AGENT_PORT:-9105}"
    echo "EDGE_AGENT_NAT_IP=${EDGE_AGENT_NAT_IP:-}"
  } > /etc/edge-agent.env
fi
systemctl daemon-reload
systemctl enable edge-agent >/dev/null 2>&1
systemctl restart edge-agent
sleep 1
systemctl is-active --quiet edge-agent || { journalctl -u edge-agent -n 20 --no-pager; exit 1; }
port=$(sed -n 's/^EDGE_AGENT_PORT=//p' /etc/edge-agent.env)
echo "Edge host script is running. Address for Edge: http://$(hostname -I | awk '{print $1}'):${port:-9105}/edge"
