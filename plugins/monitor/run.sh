#!/usr/bin/env bash
# 监控插件：无常驻进程；定时采样用 systemd timer（无 systemd 时退化到 crontab）。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=monitor
ENVF=$(env_file "$ID")
HIST="$PLOG/monitor.jsonl"

do_status() {
    local iv n last
    iv=$(env_get "$ENVF" P_INTERVAL 5)
    n=0
    [ -f "$HIST" ] && n=$(wc -l <"$HIST" 2>/dev/null || echo 0)
    last="-"
    [ -s "$HIST" ] && last=$(tail -n 1 "$HIST" 2>/dev/null | cut -c1-120)
    say "采样间隔：${iv} 分钟"
    say "历史文件：$HIST（${n} 点）"
    say "最近一点：$last"
    if has_systemd; then
        say "定时器：$(systemctl is-active ams-monitor.timer 2>/dev/null || echo unknown)"
    else
        say "定时器：crontab（$(crontab -l 2>/dev/null | grep -c 'ams-monitor' || echo 0) 条）"
    fi
    return 0
}

do_install() {
    local iv
    iv=$(kv interval 5)
    case "$iv" in 1|2|5|10|15|30|60) ;; *) die "采样间隔只能是 1/2/5/10/15/30/60 分钟" ;; esac
    env_save "$ENVF" P_INTERVAL "$iv"
    is_dry || mkdir -p "$PLOG"
    timer_install ams-monitor "$iv" "$DIR/tick.sh"
    do_status
}

case "${1:-}" in
    install)
        shift
        kv_parse "$@"
        need_root
        do_install
        ;;
    apply)
        # 只按现有配置重装定时器，不覆盖用户设定
        kv_parse "interval=$(env_get "$ENVF" P_INTERVAL 5)"
        do_install
        ;;
    status)
        do_status
        ;;
    uninstall)
        timer_remove ams-monitor
        rm -f "$ENVF"
        say "monitor 插件已卸载（历史数据保留在 $HIST）"
        ;;
    *)
        die "用法：run.sh install|apply|status|uninstall"
        ;;
esac
