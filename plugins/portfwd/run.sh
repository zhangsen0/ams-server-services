#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=portfwd
ENVF=$(env_file "$ID")

do_apply() {
  local rules
  rules=$(env_get "$ENVF" P_RULES)
  is_dry && { say "[dry-run] 重建 NAT 转发规则：$rules"; return 0; }
  have iptables || pkg_install iptables || die "缺少 iptables 且安装失败"
  sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1 || warn "开启 ip_forward 失败"
  grep -q '^net.ipv4.ip_forward=1' /etc/sysctl.d/99-ams-bbr.conf 2>/dev/null || \
    printf 'net.ipv4.ip_forward=1\n' >/etc/sysctl.d/99-ams-portfwd.conf
  iptables -t nat -N AMS_PF 2>/dev/null || true
  iptables -t nat -F AMS_PF
  iptables -t nat -C PREROUTING -j AMS_PF 2>/dev/null || iptables -t nat -I PREROUTING 1 -j AMS_PF
  local item proto port target tip tport
  for item in $(printf '%s' "$rules" | tr ',;' '  '); do
    proto=${item%%:*}; item=${item#*:}
    port=${item%%:*}; item=${item#*:}
    tip=${item%%:*}; tport=${item#*:}
    case "$proto" in tcp|udp) ;; *) warn "跳过非法协议：$item"; continue ;; esac
    iptables -t nat -A AMS_PF -p "$proto" --dport "$port" -j DNAT --to-destination "$tip:$tport" || warn "规则失败：$item"
    iptables -t nat -C POSTROUTING -d "$tip" -j MASQUERADE 2>/dev/null || \
      iptables -t nat -A POSTROUTING -d "$tip" -j MASQUERADE
  done
  say "已应用 $(( $(iptables -t nat -S AMS_PF | wc -l) - 1 )) 条转发规则"
}

do_uninstall() {
  if have iptables && ! is_dry; then
    iptables -t nat -D PREROUTING -j AMS_PF 2>/dev/null || true
    iptables -t nat -F AMS_PF 2>/dev/null || true
    iptables -t nat -X AMS_PF 2>/dev/null || true
  fi
  rm -f "$ENVF" /etc/sysctl.d/99-ams-portfwd.conf
  say "端口转发规则已清除"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_RULES "$(kv rules)"
    do_apply ;;
  apply) do_apply ;;
  status) say "规则：$(env_get "$ENVF" P_RULES 未配置)"; iptables -t nat -S AMS_PF 2>/dev/null || true ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
