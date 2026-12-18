#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=traffic
ENVF=$(env_file "$ID")

TF="$STATE/traffic.state"

do_tick() {
  local rx tx prx=0 ptx=0 total_rx=0 total_tx=0 drx dtx
  # /proc/net/dev 每行：iface: rx_bytes ... tx_bytes ...（16 列），行首有空格，
  # 必须先去前导空格再 split，否则 $2 是接口名，统计恒为 0；lo 不计入对外流量。
  rx=$(awk 'NR>2{gsub(/^[ \t]+/,"") ; if(split($0,a,/[ \t]+/)>=10 && a[1]!="lo:") s+=a[2]} END{printf "%d", s+0}' /proc/net/dev)
  tx=$(awk 'NR>2{gsub(/^[ \t]+/,"") ; if(split($0,a,/[ \t]+/)>=10 && a[1]!="lo:") s+=a[10]} END{printf "%d", s+0}' /proc/net/dev)
  if [ -f "$TF" ]; then read -r prx ptx total_rx total_tx <"$TF" || true; fi
  prx=${prx:-0}; ptx=${ptx:-0}; total_rx=${total_rx:-0}; total_tx=${total_tx:-0}
  drx=$((rx - prx)); [ "$drx" -lt 0 ] && drx=$rx
  dtx=$((tx - ptx)); [ "$dtx" -lt 0 ] && dtx=$tx
  total_rx=$(( total_rx + drx ))
  total_tx=$(( total_tx + dtx ))
  is_dry && { say "[dry-run] 记录流量"; return 0; }
  printf '%s %s %s %s\n' "$rx" "$tx" "$total_rx" "$total_tx" >"$TF"
  say "本周期 收 $(awk -v b=$drx 'BEGIN{printf "%.2f", b/1048576}')MB 发 $(awk -v b=$dtx 'BEGIN{printf "%.2f", b/1048576}')MB"
  say "累计 收 $(awk -v b=$total_rx 'BEGIN{printf "%.2f", b/1048576}')MB 发 $(awk -v b=$total_tx 'BEGIN{printf "%.2f", b/1048576}')MB"
}

do_uninstall() { timer_remove ams-traffic; rm -f "$ENVF" "$TF"; say "traffic 已卸载"; }

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    every=$(kv every 5)
    env_save "$ENVF" P_EVERY "$every"
    timer_install ams-traffic "$every" "$DIR/run.sh" tick
    do_tick || true ;;
  apply) timer_install ams-traffic "$(env_get "$ENVF" P_EVERY 5)" "$DIR/run.sh" tick ;;
  tick) do_tick ;;
  status)
    read -r prx ptx trx ttx < <(cat "$TF" 2>/dev/null || echo "0 0 0 0")
    say "累计接收：$(awk -v b=${trx:-0} 'BEGIN{printf "%.2f", b/1048576}') MB"
    say "累计发送：$(awk -v b=${ttx:-0} 'BEGIN{printf "%.2f", b/1048576}') MB" ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|tick|status|uninstall" ;;
esac
