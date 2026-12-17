#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=timesync
ENVF=$(env_file "$ID")

do_apply() {
  local server
  server=$(env_get "$ENVF" P_SERVER ntp.aliyun.com)
  if have chronyc || have chronyd || [ -d /etc/chrony ]; then
    is_dry || { mkdir -p /etc/chrony/conf.d; printf 'server %s iburst\n' "$server" >/etc/chrony/conf.d/ams.conf; }
    is_dry || { systemctl restart chrony 2>/dev/null || systemctl restart chronyd 2>/dev/null || true; }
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
  is_dry || { mkdir -p /etc/chrony/conf.d; printf 'server %s iburst\n' "$server" >/etc/chrony/conf.d/ams.conf; systemctl enable --now chrony >/dev/null 2>&1 || true; }
  say "已安装 chrony 并指向 $server"
}

do_uninstall() { rm -f /etc/chrony/conf.d/ams.conf /etc/systemd/timesyncd.conf.d/ams.conf "$ENVF"; say "时间同步自定义配置已移除"; }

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
