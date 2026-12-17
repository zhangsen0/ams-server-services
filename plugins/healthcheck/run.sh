#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=healthcheck
ENVF=$(env_file "$ID")

STATE_F="$STATE/health.state"

notify() { # text
  local hook; hook=$(env_get "$ENVF" P_WEBHOOK)
  [ -n "$hook" ] || return 0
  have curl || return 0
  local msg; msg=$(printf '%s' "$1" | sed 's/"/\\"/g')
  curl -fsS -m 8 -X POST "$hook" -H 'Content-Type: application/json' \
    --data "{\"text\":\"$msg\"}" >/dev/null 2>&1 || warn "webhook 发送失败"
}

do_tick() {
  local mem_th disk_th issues=() mp dp port body
  is_dry && { say "[dry-run] health tick"; return 0; }
  mem_th=$(env_get "$ENVF" P_MEM 90)
  disk_th=$(env_get "$ENVF" P_DISK 90)
  mp=$(mem_used_pct); dp=$(disk_used_pct)
  [ "${mp:-0}" -ge "$mem_th" ] && issues+=("内存 ${mp}% ≥ ${mem_th}%")
  [ "${dp:-0}" -ge "$disk_th" ] && issues+=("磁盘 ${dp}% ≥ ${disk_th}%")
  port=$(sed -n 's/^PANEL_PORT=//p' /etc/ams/panel.env 2>/dev/null | tr -d "'\"" | head -n1)
  port=${port:-18080}
  if have curl; then
    body=$(curl -fsS -m 4 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$port/login" 2>/dev/null || true)
    case "$body" in 2*|3*) ;; *) issues+=("面板 /login 无响应（HTTP ${body:-000}）") ;; esac
  fi
  if [ "${#issues[@]}" -eq 0 ]; then
    is_dry || printf 'ok %s mem=%s disk=%s\n' "$(date -u +%FT%TZ)" "$mp" "$dp" >"$STATE_F"
    say "自检通过：内存 ${mp}% 磁盘 ${dp}%"
    return 0
  fi
  local text="[AMS] $(hostname) 自检异常：${issues[*]}"
  say "$text"
  is_dry || printf 'fail %s %s\n' "$(date -u +%FT%TZ)" "${issues[*]}" >"$STATE_F"
  notify "$text"
  return 1
}

do_uninstall() { timer_remove ams-health; rm -f "$ENVF" "$STATE_F"; say "healthcheck 已卸载"; }

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    local every; every=$(kv every 5)
    env_save "$ENVF" P_MEM "$(kv mem 90)" P_DISK "$(kv disk 90)" P_WEBHOOK "$(kv webhook)" P_EVERY "$every"
    do_tick || true
    timer_install ams-health "$every" "$DIR/run.sh" tick ;;
  apply) timer_install ams-health "$(env_get "$ENVF" P_EVERY 5)" "$DIR/run.sh" tick ;;
  tick) do_tick ;;
  status) cat "$STATE_F" 2>/dev/null || say "尚无自检记录" ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|tick|status|uninstall" ;;
esac
