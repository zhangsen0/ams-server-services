#!/usr/bin/env bash
# 计划任务插件：没有常驻进程，安装 = 登记权限 + （可选）补 cron 包。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=cron
ENVF=$(env_file "$ID")
STORE="$CONF_DIR/plugins/cron.json"

do_status() {
    if have crontab; then
        say "crontab: $(command -v crontab)"
    else
        say "crontab: 缺失（任务无法生效）"
    fi
    if [ -f "$STORE" ]; then
        say "任务配置：$STORE（$(grep -c '"id"' "$STORE" 2>/dev/null || echo 0) 条）"
    else
        say "任务配置：尚未创建"
    fi
    say "日志目录：$PLOG/cron"
    return 0
}

ensure_cron() {
    have crontab && return 0
    case "$(env_get "$ENVF" P_INSTALL_CRON 1)" in
        1) have apt-get && pkg_install cron || warn "apt 安装 cron 失败，请手工处理" ;;
        *) warn "未安装 cron（按配置跳过）；任务不会执行" ;;
    esac
}

case "${1:-}" in
    install)
        shift
        kv_parse "$@"
        need_root
        env_save "$ENVF" P_INSTALL_CRON "$(kv install_cron 1)"
        mkdir -p "$PLOG/cron" "$CONF_DIR/plugins"
        is_dry || chmod 0755 "$PLOG/cron" 2>/dev/null || true
        ensure_cron
        do_status
        say "计划任务插件已安装（在面板「计划任务」页新建任务）"
        ;;
    apply)
        ensure_cron
        do_status
        ;;
    status)
        do_status
        ;;
    uninstall)
        if [ -f "$STORE" ]; then
            if ! is_dry && have crontab; then
                tmp=$(mktemp)
                crontab -l 2>/dev/null | grep -vE '# ams:[0-9a-f]{8}\|' >"$tmp" || true
                crontab "$tmp" 2>/dev/null || warn "清理 crontab 失败，请手工检查"
                rm -f "$tmp"
            fi
            rm -f "$STORE"
        fi
        rm -f "$ENVF"
        say "cron 插件已卸载（已从 crontab 移除本插件任务）"
        ;;
    *)
        die "用法：run.sh install|apply|status|uninstall"
        ;;
esac
