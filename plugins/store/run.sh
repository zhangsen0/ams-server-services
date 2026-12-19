#!/usr/bin/env bash
# 软件商店插件：只做目录准备与状态显示，装东西全在页面里按需触发。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=store
ENVF=$(env_file "$ID")

do_install() {
    env_save "$ENVF" P_ENABLED "1"
    mkdir -p "$PDIR/store/pkgs" 2>/dev/null || true
    mkdir -p "${PREFIX:-/opt/ams}/packages" 2>/dev/null || true
    say "软件商店就绪：插件包目录 $(printf '%s' "${PREFIX:-/opt/ams}/packages")"
    if ! have apt-get && ! have apk && ! have dnf && ! have yum; then
        warn "没检测到 apt/apk/dnf，组件一键安装可能不可用"
    fi
}

do_status() {
    say "配置：$ENVF"
    say "插件包目录：$(printf '%s' "${PREFIX:-/opt/ams}/packages")"
    if [ -d "${PREFIX:-/opt/ams}/plugins" ]; then
        say "已装插件数：$(find "${PREFIX:-/opt/ams}/plugins" -maxdepth 2 -name plugin.json 2>/dev/null | wc -l)"
    fi
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) rm -f "$ENVF"; say "已卸载（组件与插件包没动）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
