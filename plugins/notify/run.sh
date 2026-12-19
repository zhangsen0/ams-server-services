#!/usr/bin/env bash
# 通知渠道：只准备目录（发信逻辑在 api.py，纯标准库）。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=notify
ENVF=$(env_file "$ID")
ND="$CONF_DIR/plugins/notify"

do_install() {
    local tmo
    tmo=$(kv timeout "10")
    case "$tmo" in ''|*[!0-9]*) die "超时必须是数字（秒）" ;; esac
    [ "$tmo" -ge 3 ] && [ "$tmo" -le 60 ] || die "超时范围 3–60 秒"
    env_save "$ENVF" P_TIMEOUT "$tmo"
    is_dry || { mkdir -p "$ND"; chmod 700 "$ND"; }
    say "通知配置目录：$ND（600，含凭据）"
    say "支持渠道：SMTP / Telegram / 钉钉(加签) / 企业微信 / 通用 Webhook"
    warn "发信是对外动作：测试消息会真的发出去；生产前先确认收件人"
}

do_status() {
    local n
    n=$(python3 -c 'import json,sys
try: print(len(json.load(open(sys.argv[1]))))
except Exception: print(0)' "$ND/channels.json" 2>/dev/null || echo 0)
    say "渠道数：$n"
    [ -f "$ND/channels.json" ] && say "配置文件：$ND/channels.json" || say "还没有配置任何渠道"
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) say "已卸载（渠道配置保留在 $ND）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
