#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=swap
ENVF=$(env_file "$ID")

do_apply() {
  local size path cur
  size=$(env_get "$ENVF" P_SIZE 256)
  path=$(env_get "$ENVF" P_PATH /swapfile)
  if [ -f "$path" ] && swapon --show=NAME 2>/dev/null | grep -qx "$path"; then
    cur=$(awk -v p="$path" '$1==p{print $3}' /proc/swaps 2>/dev/null)
    say "交换文件已启用：$path（${cur}KB）"
    return 0
  fi
  is_dry && { say "[dry-run] 创建 ${size}MB 交换文件 $path"; return 0; }
  if [ -f "$path" ]; then swapoff "$path" >/dev/null 2>&1 || true; rm -f "$path"; fi
  if have fallocate; then
    fallocate -l "${size}M" "$path" 2>/dev/null || dd if=/dev/zero of="$path" bs=1M count="$size" status=none
  else
    dd if=/dev/zero of="$path" bs=1M count="$size" status=none || die "创建交换文件失败"
  fi
  chmod 600 "$path"
  mkswap "$path" >/dev/null || die "mkswap 失败"
  swapon "$path" || die "swapon 失败（容器可能不允许）"
  grep -q "^$path " /etc/fstab || echo "$path none swap sw 0 0" >>/etc/fstab
  say "已启用 ${size}MB 交换：$path"
  say "$(free -m | awk '/Swap/{print "Swap 总计："$2"MB"}')"
}

do_uninstall() {
  local path; path=$(env_get "$ENVF" P_PATH /swapfile)
  swapoff "$path" >/dev/null 2>&1 || true
  rm -f "$path"
  if [ -f /etc/fstab ]; then
    sed -i "\#^$path #d" /etc/fstab 2>/dev/null || true
  fi
  rm -f "$ENVF"
  say "交换文件已移除"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_SIZE "$(kv size 256)" P_PATH "$(kv path /swapfile)"
    do_apply ;;
  apply) do_apply ;;
  status) free -m | awk '/Swap/{print "Swap："$3"/"$2" MB 已用"}' ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
