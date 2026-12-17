#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=backup
ENVF=$(env_file "$ID")

do_tick() {
  local dir keep ts file
  dir=$(env_get "$ENVF" P_DIR /var/backups/ams)
  keep=$(env_get "$ENVF" P_KEEP 7)
  is_dry && { say "[dry-run] 备份到 $dir"; return 0; }
  mkdir -p "$dir"
  ts=$(date +%Y%m%d-%H%M%S)
  file="$dir/ams-$ts.tar.gz"
  tar czf "$file" -C / etc/ams "$PREFIX/plugins" 2>/dev/null || { rm -f "$file"; die "打包失败"; }
  chmod 600 "$file"
  find "$dir" -name 'ams-*.tar.gz' -mtime +"$keep" -delete 2>/dev/null || true
  say "已备份：$file（保留 ${keep} 天）"
}

do_uninstall() { timer_remove backup; rm -f "$ENVF"; say "backup 已卸载（历史备份保留）"; }

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    local every; every=$(kv every 1440)
    env_save "$ENVF" P_DIR "$(kv dir /var/backups/ams)" P_KEEP "$(kv keep 7)" P_EVERY "$every"
    do_tick || true
    timer_install backup "$every" "$DIR/run.sh" tick ;;
  apply)
    timer_install backup "$(env_get "$ENVF" P_EVERY 1440)" "$DIR/run.sh" tick
    do_tick || true ;;
  tick) do_tick ;;
  status) say "备份目录：$(env_get "$ENVF" P_DIR /var/backups/ams)"; ls -1t "$(env_get "$ENVF" P_DIR /var/backups/ams)" 2>/dev/null | head -n 5 || true ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|tick|status|uninstall" ;;
esac
