#!/bin/bash
# systemd 入口：读 /etc/ams/easytier.env + data/relay.args，exec 中继 core
set -euo pipefail
ET="${ET_HOME:-/opt/ams/easytier}"
[[ -f /etc/ams/easytier.env ]] && { set -a; . /etc/ams/easytier.env; set +a; }
cd "$ET"
if [[ -s "$ET/data/relay.args" ]]; then
    mapfile -t ARGS <"$ET/data/relay.args"
else
    ARGS=(--no-tun
          --listeners "tcp://0.0.0.0:${ET_PORT:-30168}" "udp://0.0.0.0:${ET_PORT:-30168}"
          --relay-network-whitelist "*"
          --hostname ams-relay-01
          --machine-id ams-relay-01
          --rpc-portal "127.0.0.1:${ET_RPC_PORT:-15888}")
fi
exec "$ET/bin/easytier-core" "${ARGS[@]}"
