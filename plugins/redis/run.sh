#!/usr/bin/env bash
# Redis 管理：记录连接信息 + 可选装 redis（apt）。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=redis
ENVF=$(env_file "$ID")

do_install() {
    local host port pass
    host=$(kv host "127.0.0.1")
    port=$(kv port "6379")
    pass=$(kv password "")
    case "$port" in ''|*[!0-9]*) die "端口必须是数字" ;; esac
    [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || die "端口范围 1–65535"
    [ -n "$pass" ] && [ ${#pass} -lt 8 ] && die "密码至少 8 位"
    env_save "$ENVF" P_HOST "$host" P_PORT "$port" P_PASSWORD "$pass"
    if ! have redis-cli && ! is_dry; then
        warn "没装 redis-cli：面板能存配置但连不上实例"
        if have apt-get; then
            say "装 redis（apt install redis-server，会拉 ~30MB 依赖）"
            pkg_install redis-server redis-tools || warn "apt 安装失败，手动装：apt install redis-server"
        fi
    fi
    if have systemctl && systemctl cat redis-server.service >/dev/null 2>&1; then
        say "检测到系统 redis-server.service"
        is_dry || systemctl is-enabled redis-server >/dev/null 2>&1 || warn "redis 未设开机自启：systemctl enable redis-server"
    fi
    say "连接：$host:$port$( [ -n "$pass" ] && echo '（已设密码）')"
    warn "Redis 默认绑 127.0.0.1：别把 6379 开到公网，未认证实例 5 分钟就被挖矿"
}

do_status() {
    if have redis-cli; then
        say "redis-cli: $(abs_cmd redis-cli)"
        local pong
        pong=$(redis-cli -h "$(kv host 127.0.0.1)" -p "$(kv port 6379)" --no-auth-warning PING 2>&1 | head -1)
        say "PING: $pong"
    else
        say "redis-cli: 未安装"
    fi
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) say "已卸载（连接配置保留在 $ENVF）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
