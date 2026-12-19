#!/usr/bin/env bash
# 文件管理插件：只写一个 env（限制根目录），没有任何常驻进程。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=file
ENVF=$(env_file "$ID")

do_status() {
    local r t td n
    r=$(env_get "$ENVF" P_ROOT /)
    t=$(env_get "$ENVF" P_TRASH yes)
    td=$(env_get "$ENVF" P_TRASH_DIR "")
    if [ -f "$ENVF" ]; then
        say "已安装：限制根目录=$r"
        if [ "$t" = "yes" ]; then
            say "回收站：开启（${td:-$CONF_DIR/plugins/state/file-trash}）"
            n=$(ls -1 "${td:-$CONF_DIR/plugins/state/file-trash}" 2>/dev/null | wc -l)
            say "回收站条目：${n:-0}"
        else
            say "回收站：关闭（删除即真删）"
        fi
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
    local t td
    t=$(kv trash yes)
    td=$(kv trash_dir "")
    case "$t" in
        yes|no) ;;
        *) die "回收站开关只能是 yes / no：$t" ;;
    esac
    [ -z "$td" ] && td="$CONF_DIR/plugins/state/file-trash"
    case "$td" in
        /*) ;;
        *) die "回收站目录必须是绝对路径：$td" ;;
    esac
    case "$r" in
        /) ;;
        *) case "$td" in "$r"/*) ;; *) die "回收站目录要放在限制根目录 $r 之内：$td" ;; esac ;;
    esac
    env_save "$ENVF" P_ROOT "$r"
    env_save "$ENVF" P_TRASH "$t"
    env_save "$ENVF" P_TRASH_DIR "$td"
    if [ "$t" = "yes" ]; then
        is_dry || { mkdir -p "$td" && chmod 700 "$td"; }
        say "回收站：$td（上限 200 条 / 2048MB，超了自动清最旧）"
    else
        warn "回收站已关闭：删除操作直接真删，不可恢复"
    fi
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
