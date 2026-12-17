#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=sshtunnel
ENVF=$(env_file "$ID")

UNIT=ams-sshtunnel
LOG="$PLOG/ams-sshtunnel.log"

do_apply() {
  local remote rport lport key
  remote=$(env_get "$ENVF" P_REMOTE)
  rport=$(env_get "$ENVF" P_RPORT)
  lport=$(env_get "$ENVF" P_LPORT)
  key=$(env_get "$ENVF" P_KEY)
  [ -n "$remote" ] && [ -n "$rport" ] && [ -n "$lport" ] || die "缺少 remote/rport/lport"
  have ssh || pkg_install openssh-client || die "缺少 ssh 客户端且安装失败"
  local args=(-N -T -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3
              -o StrictHostKeyChecking=accept-new -R "127.0.0.1:$rport:127.0.0.1:$lport")
  [ -n "$key" ] && args+=(-i "$key")
  args+=("$remote")
  if has_systemd; then
    unit_write "$UNIT" "AMS 反向 SSH 隧道" "" "" ssh "${args[@]}"
    svc_restart "$UNIT" "$LOG"
  else
    svc_restart "$UNIT" "$LOG" ssh "${args[@]}"
  fi
  say "反向隧道已建立：$remote 的 127.0.0.1:$rport → 本机 127.0.0.1:$lport"
}

do_uninstall() {
  svc_stop "$UNIT" >/dev/null 2>&1 || true
  if has_systemd; then
    systemctl disable "$UNIT" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$UNIT.service"
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  rm -f "$ENVF"
  say "反向隧道已移除"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_REMOTE "$(kv remote)" P_RPORT "$(kv rport)" P_LPORT "$(kv lport)" P_KEY "$(kv key)"
    do_apply ;;
  apply) do_apply ;;
  start) svc_start "$UNIT" "$LOG" || true ;;
  stop) svc_stop "$UNIT" ;;
  restart) svc_restart "$UNIT" "$LOG" ;;
  status) say "状态：$(svc_state "$UNIT")"; say "映射：$(env_get "$ENVF" P_REMOTE) :$(env_get "$ENVF" P_RPORT) → 本机 $(env_get "$ENVF" P_LPORT)" ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|start|stop|restart|status|uninstall" ;;
esac
