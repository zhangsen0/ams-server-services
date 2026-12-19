#!/usr/bin/env bash
# 文件管理插件：只写一个 env（限制根目录），没有任何常驻进程。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=file
ENVF=$(env_file "$ID")

do_status() {
    local r
    r=$(env_get "$ENVF" P_ROOT /)
    if [ -f "$ENVF" ]; then
        say "已安装：限制根目录=$r"
    else
        say "未安装：$ENVF 不存在"
    fi
    if have python3; then say "python3: $(python3 -V 2>&1)"; else say "python3: 缺失（面板依赖，需补齐）"; fi
    return 0
}

do_install() {
    local r
    r=$(kv root /)
    case "$r" in
        /*) ;;
        *) die "限制根目录必须是绝对路径：$r" ;;
    esac
    if ! is_dry && [ ! -d "$r" ]; then
        die "目录不存在：$r"
    fi
    env_save "$ENVF" P_ROOT "$r"
    say "文件管理已就绪（根目录 $r）"
}

case "${1:-}" in
    install)
        shift
        kv_parse "$@"
        need_root
        do_install
        ;;
    apply)
        do_status
        ;;
    status)
        do_status
        ;;
    uninstall)
        rm -f "$ENVF"
        say "file 插件已卸载（未触碰磁盘上的任何文件）"
        ;;
    *)
        die "用法：run.sh install|apply|status|uninstall"
        ;;
esac
