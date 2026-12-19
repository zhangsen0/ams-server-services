#!/usr/bin/env bash
# 插件生命周期骨架：复制 plugins/_template 改名为 plugins/<id> 后改这里的 ID 与逻辑。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=example
ENVF=$(env_file "$ID")

do_install() {
    local name mode
    name=$(kv name "")
    mode=$(kv mode "fast")
    env_save "$ENVF" P_NAME "$name" P_MODE "$mode"
    say "已安装：name=$name mode=$mode"
}

do_status() {
    if [ ! -f "$ENVF" ]; then say "未安装"; return 0; fi
    say "name=$(env_get "$ENVF" P_NAME "") mode=$(env_get "$ENVF" P_MODE fast)"
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) rm -f "$ENVF"; say "已卸载（未触碰任何数据）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
