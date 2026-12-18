#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=timesync
ENVF=$(env_file "$ID")

MANAGE_MARK='# ams timesync include'

# 写 chrony 配置：优先 conf.d，主配置不支持 conf.d 时（如 CentOS 7 的 /etc/chrony.conf）追加 include
chrony_conf_write() { # server
  local server=$1 main="" f
  for f in /etc/chrony.conf /etc/chrony/chrony.conf; do
    [ -f "$f" ] && { main=$f; break; }
  done
  if [ -n "$main" ] && grep -qE '^[[:space:]]*(confdir|sourcedir)[[:space:]].*conf\.d' "$main" 2>/dev/null; then
    main=""   # 主配置已包含 conf.d，不需要 include
  fi
  if [ -n "$main" ] && grep -qF "$MANAGE_MARK" "$main" 2>/dev/null; then
    # 已经加过 include，仅更新 conf.d 文件
    :
  fi
  mkdir -p /etc/chrony/conf.d
  printf 'server %s iburst\n' "$server" >/etc/chrony/conf.d/ams.conf
  if [ -n "$main" ]; then
    if ! grep -qF "$MANAGE_MARK" "$main" 2>/dev/null; then
      printf '\n%s\ninclude /etc/chrony/conf.d/ams.conf\n' "$MANAGE_MARK" >>"$main"
    fi
  fi
}

chrony_include_remove() {
  local main=$1
  [ -f "$main" ] || return 0
  grep -qF "$MANAGE_MARK" "$main" 2>/dev/null || return 0
  awk -v m="$MANAGE_MARK" '$0==m{skip=1; next} skip==1 && /^include \/etc\/chrony\/conf\.d\/ams\.conf$/{skip=0; next} {print}' "$main" >"$main.ams.tmp" && cat "$main.ams.tmp" >"$main"
  rm -f "$main.ams.tmp"
}

do_apply() {
  local server
  server=$(env_get "$ENVF" P_SERVER ntp.aliyun.com)
  if have chronyc || have chronyd || [ -d /etc/chrony ]; then
    if ! is_dry; then
      chrony_conf_write "$server"
      systemctl restart chrony 2>/dev/null || systemctl restart chronyd 2>/dev/null || true
    fi
    say "chrony 已指向 $server"
    return 0
  fi
  if [ -d /etc/systemd ] && systemctl list-unit-files systemd-timesyncd.service >/dev/null 2>&1; then
    is_dry || { mkdir -p /etc/systemd/timesyncd.conf.d; printf '[Time]\nNTP=%s\n' "$server" >/etc/systemd/timesyncd.conf.d/ams.conf; }
    is_dry || { systemctl enable --now systemd-timesyncd >/dev/null 2>&1 || true; systemctl restart systemd-timesyncd >/dev/null 2>&1 || true; }
    say "systemd-timesyncd 已指向 $server"
    return 0
  fi
  pkg_install chrony || die "没有可用的时间同步服务，且安装 chrony 失败"
  if ! is_dry; then
    chrony_conf_write "$server"
    systemctl enable --now chrony >/dev/null 2>&1 || true
  fi
  say "已安装 chrony 并指向 $server"
}

do_uninstall() {
  rm -f /etc/chrony/conf.d/ams.conf /etc/systemd/timesyncd.conf.d/ams.conf "$ENVF"
  local f
  for f in /etc/chrony.conf /etc/chrony/chrony.conf; do
    chrony_include_remove "$f"
  done
  systemctl restart chrony 2>/dev/null || systemctl restart chronyd 2>/dev/null || true
  say "时间同步自定义配置已移除"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_SERVER "$(kv server ntp.aliyun.com)"
    do_apply ;;
  apply) do_apply ;;
  status) timedatectl 2>/dev/null | head -n 6 || date ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
