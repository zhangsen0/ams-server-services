#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=bbr
ENVF=$(env_file "$ID")

CONF=/etc/sysctl.d/99-ams-bbr.conf

do_apply() {
  local cong qdisc rmem
  cong=$(env_get "$ENVF" P_CONG bbr)
  qdisc=$(env_get "$ENVF" P_QDISC fq)
  rmem=$(env_get "$ENVF" P_RMEM 16777216)
  local have_bbr=0
  grep -qw bbr /proc/sys/net/ipv4/tcp_available_congestion_control 2>/dev/null && have_bbr=1
  if (( ! have_bbr )); then
    modprobe tcp_bbr 2>/dev/null || true
    grep -qw bbr /proc/sys/net/ipv4/tcp_available_congestion_control 2>/dev/null && have_bbr=1
  fi
  # 内核没有 bbr 时不能把 bbr 写进 sysctl（会整行失败且用户以为已生效），明确回退并用实际值写入
  if (( ! have_bbr )) && [ "$cong" = "bbr" ]; then
    cong=cubic
    warn "当前内核 $(uname -r) 不支持 bbr，拥塞控制保持 cubic（其余缓冲区/队列参数照常应用）"
  fi
  if is_dry; then
    say "[dry-run] 写入 $CONF"
  else
    cat >"$CONF" <<EOF
# AMS bbr 插件（由面板管理）
net.core.default_qdisc=$qdisc
net.ipv4.tcp_congestion_control=$cong
net.core.rmem_max=$rmem
net.core.wmem_max=$rmem
net.ipv4.tcp_rmem=4096 87380 $rmem
net.ipv4.tcp_wmem=4096 65536 $rmem
net.ipv4.ip_forward=1
EOF
  fi
  do_run sysctl --system >/dev/null 2>&1 || warn "sysctl 应用部分失败（容器内可能受限）"
  say "已应用：qdisc=$qdisc congestion=$cong rmem=$rmem"
}

do_uninstall() {
  rm -f "$CONF" "$ENVF"
  do_run sysctl --system >/dev/null 2>&1 || true
  say "bbr 配置已移除"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_CONG "$(kv cong bbr)" P_QDISC "$(kv qdisc fq)" P_RMEM "$(kv rmem 16777216)"
    do_apply ;;
  apply) do_apply ;;
  status)
    if grep -qw bbr /proc/sys/net/ipv4/tcp_available_congestion_control 2>/dev/null; then
      say "bbr 支持：是"
    else
      say "bbr 支持：否（当前内核 $(uname -r) 未提供 tcp_bbr，只能 cubic）"
    fi
    say "拥塞控制：$(cat /proc/sys/net/ipv4/tcp_congestion_control 2>/dev/null)"
    say "默认队列：$(cat /proc/sys/net/core/default_qdisc 2>/dev/null)"
    say "配置文件：$([ -f "$CONF" ] && echo 已写入 || echo 未写入)" ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
