#!/usr/bin/env bash
# 数据库插件：只写连接参数（600），安装/重活由 api.py 端点完成。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=db
ENVF=$(env_file "$ID")

do_install() {
    local mode host port user pass allow
    mode=$(kv mode "remote"); host=$(kv host "127.0.0.1"); port=$(kv port "3306")
    user=$(kv user "root"); pass=$(kv password ""); allow=$(kv allow_sql "0")
    case "$mode" in local|remote) ;; *) die "mode 只能是 local 或 remote：$mode" ;; esac
    case "$port" in ''|*[!0-9]*) die "端口必须是数字：$port" ;; esac
    case "$allow" in 0|1) ;; *) die "allow_sql 只能是 0 或 1" ;; esac
    if [ "$mode" = "remote" ] && [ -z "$host" ]; then die "remote 模式必须填主机地址"; fi
    env_save "$ENVF" P_MODE "$mode" P_HOST "$host" P_PORT "$port" P_USER "$user" \
             P_PASSWORD "$pass" P_ALLOW_SQL "$allow"
    say "数据库插件已配置：mode=$mode host=$host port=$port user=$user allow_sql=$allow"
    if ! have mysql && ! have mariadb; then
        warn "本机没有 mysql 客户端，页面上的查询会失败：apt-get install -y default-mysql-client"
    fi
    if [ "$mode" = "local" ] && ! have mysqld; then
        say "local 模式但本机没装 MariaDB：页面顶部「安装 MariaDB」按钮可一键安装"
    fi
}

do_status() {
    if [ ! -f "$ENVF" ]; then say "未安装"; return 0; fi
    say "模式=$(env_get "$ENVF" P_MODE remote) 主机=$(env_get "$ENVF" P_HOST 127.0.0.1) 端口=$(env_get "$ENVF" P_PORT 3306) 用户=$(env_get "$ENVF" P_USER root)"
    say "允许执行 SQL=$(env_get "$ENVF" P_ALLOW_SQL 0)"
    if have mysqld; then say "本机 mysqld: 已安装"; else say "本机 mysqld: 未安装"; fi
    if have mysql || have mariadb; then say "客户端: 已安装"; else say "客户端: 缺失"; fi
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) rm -f "$ENVF"; say "已卸载（数据库与数据目录都没有动）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
