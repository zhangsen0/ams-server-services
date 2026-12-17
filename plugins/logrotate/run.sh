#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=logrotate
ENVF=$(env_file "$ID")

CONF=/etc/logrotate.d/ams

do_apply() {
  local days
  days=$(env_get "$ENVF" P_DAYS 7)
  have logrotate || { pkg_install logrotate || die "缺少 logrotate 且安装失败"; }
  is_dry && { say "[dry-run] 写入 $CONF"; return 0; }
  cat >"$CONF" <<EOF
# AMS 日志轮转（面板管理）
/var/log/ams/*.log {
    daily
    rotate $days
    missingok
    notifempty
    compress
    delaycompress
    copytruncate
}
EOF
  say "已写入 $CONF（保留 $days 天）"
}

do_uninstall() { timer_remove ams-logrotate; rm -f "$CONF" "$ENVF"; say "日志轮转配置已移除"; }

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_DAYS "$(kv days 7)"
    do_apply
    timer_install ams-logrotate 1440 logrotate -f "$CONF" ;;
  apply) do_apply; timer_install ams-logrotate 1440 logrotate -f "$CONF" ;;
  status) [ -f "$CONF" ] && cat "$CONF" || say "未配置" ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
