#!/usr/bin/env bash
# 项目管理器：只做安装期准备（建目录、清理残留 unit）。启停由 api.py 按项目粒度做。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=projects
ENVF=$(env_file "$ID")
PROJ="$CONF_DIR/plugins/projects"

do_install() {
    local log_lines
    log_lines=$(kv log_lines "200")
    case "$log_lines" in ''|*[!0-9]*) die "日志行数必须是数字" ;; esac
    env_save "$ENVF" P_LOG_LINES "$log_lines"
    is_dry || { mkdir -p "$PROJ"; chmod 700 "$PROJ"; }
    say "项目管理器已就绪（数据目录 $PROJ）"
    say "运行时按需在面板里装：Node.js / Python / JRE / Go —— 只装你要用的那个"
    warn "项目以 root 运行，等同宝塔项目管理器；给不可信代码单独建低权限用户更稳"
}

do_status() {
    local n
    n=$(ls -1 "$PROJ"/*.json 2>/dev/null | wc -l)
    say "项目数：$n"
    say "守护方式：$(has_systemd && echo systemd || echo nohup)"
    for c in node npm python3 java go; do
        if have "$c"; then say "  $c: $(abs_cmd "$c")"; fi
    done
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) say "已卸载（项目配置保留在 $PROJ）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
