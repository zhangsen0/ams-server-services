#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=hosts
ENVF=$(env_file "$ID")

CONF=/etc/hosts

do_apply() {
  local entries tmp
  entries=$(env_get "$ENVF" P_ENTRIES)
  is_dry && { say "[dry-run] 更新 $CONF"; return 0; }
  tmp=$(mktemp) || die "mktemp 失败"
  awk '/^# ams begin$/{skip=1} /^# ams end$/{skip=0; next} !skip' "$CONF" >"$tmp" 2>/dev/null || true
  {
    cat "$tmp"
    echo "# ams begin"
    printf '%s\n' "$entries" | tr ';' '\n' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//' | grep -v '^$' | grep -v '^#' || true
    echo "# ams end"
  } >"$tmp.new"
  cat "$tmp.new" >"$CONF"
  rm -f "$tmp" "$tmp.new"
  say "已更新 hosts 自定义段（$(printf '%s' "$entries" | tr ';' '\n' | grep -c . ) 条）"
}

do_uninstall() {
  if [ -f "$CONF" ] && ! is_dry; then
    awk '/^# ams begin$/{skip=1} /^# ams end$/{skip=0; next} !skip' "$CONF" >"$CONF.tmp" && cat "$CONF.tmp" >"$CONF" && rm -f "$CONF.tmp"
  fi
  rm -f "$ENVF"
  say "hosts 自定义段已移除"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_ENTRIES "$(kv entries)"
    do_apply ;;
  apply) do_apply ;;
  status)
    awk '/^# ams begin$/{f=1} /^# ams end$/{f=0} f' /etc/hosts 2>/dev/null || true ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
