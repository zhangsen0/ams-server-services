#!/usr/bin/env bash
# 终端插件：只写参数；daemon 的启停统一走 api.py（前端按钮 / 命令行都行）。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=terminal
ENVF=$(env_file "$ID")

do_install() {
    local enabled maxs idle
    enabled=$(kv enabled "0"); maxs=$(kv max_sessions "3"); idle=$(kv idle "1800")
    case "$enabled" in 0|1) ;; *) die "enabled 只能是 0 或 1：$enabled" ;; esac
    case "$maxs" in ''|*[!0-9]*) die "max_sessions 必须是数字" ;; esac
    case "$idle" in ''|*[!0-9]*) die "idle 必须是数字" ;; esac
    env_save "$ENVF" P_ENABLED "$enabled" P_MAX_SESSIONS "$maxs" P_IDLE "$idle"
    if [ "$enabled" = "1" ]; then
        warn "终端已启用：面板用户将拥有 root shell，用完请把 P_ENABLED 改回 0"
    else
        say "终端保持关闭（P_ENABLED=0）"
    fi
}

do_apply() {
    local st
    st=$(env_get "$ENVF" P_ENABLED 0)
    if [ "$st" = "1" ] && ! python3 "$DIR/api.py" status </dev/null 2>/dev/null | grep -q '"alive": true'; then
        python3 "$DIR/api.py" start </dev/null >/dev/null 2>&1 && say "终端服务已启动" || warn "终端服务启动失败，见日志"
    fi
    do_status
}

do_status() {
    if [ ! -f "$ENVF" ]; then say "未安装"; return 0; fi
    say "启用=$(env_get "$ENVF" P_ENABLED 0) 最大会话=$(env_get "$ENVF" P_MAX_SESSIONS 3) 空闲回收=$(env_get "$ENVF" P_IDLE 1800)s"
    python3 "$DIR/api.py" status </dev/null 2>/dev/null | head -c 400 || true
    echo
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply) need_root; do_apply ;;
    status) do_status ;;
    uninstall) python3 "$DIR/api.py" stop </dev/null >/dev/null 2>&1 || true; rm -f "$ENVF"; say "已卸载（daemon 已停）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
