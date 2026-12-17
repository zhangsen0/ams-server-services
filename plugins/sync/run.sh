#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=sync
ENVF=$(env_file "$ID")

do_tick() {
  local src dst del
  is_dry && { say "[dry-run] sync tick"; return 0; }
  src=$(env_get "$ENVF" P_SRC)
  dst=$(env_get "$ENVF" P_DST)
  del=$(env_get "$ENVF" P_DELETE no)
  [ -n "$src" ] && [ -n "$dst" ] || die "缺少 src/dst"
  [ -e "$src" ] || die "源路径不存在：$src"
  have rsync || { pkg_install rsync || die "缺少 rsync"; }
  local args=(-a --delete-after)
  [ "$del" = "yes" ] || args=(-a)
  say "同步 $src → $dst"
  do_run rsync "${args[@]}" "$src" "$dst" || die "同步失败"
}

do_uninstall() { timer_remove ams-sync; rm -f "$ENVF"; say "sync 已卸载"; }

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    local every; every=$(kv every 10)
    env_save "$ENVF" P_SRC "$(kv src)" P_DST "$(kv dst)" P_DELETE "$(kv delete no)" P_EVERY "$every"
    do_tick || true
    timer_install ams-sync "$every" "$DIR/run.sh" tick ;;
  apply)
    timer_install ams-sync "$(env_get "$ENVF" P_EVERY 10)" "$DIR/run.sh" tick
    do_tick || true ;;
  tick) do_tick ;;
  status) say "源：$(env_get "$ENVF" P_SRC 未配置)"; say "目标：$(env_get "$ENVF" P_DST 未配置)" ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|tick|status|uninstall" ;;
esac
