#!/usr/bin/env bash
# PHP 插件：只做环境检查与配置落盘，装包由 api.py 的 install 端点负责。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=php
ENVF=$(env_file "$ID")

do_install() {
    env_save "$ENVF" P_ENABLED "1"
    if [ -d /etc/php ]; then
        say "已检测到 PHP：$(ls /etc/php 2>/dev/null | tr '\n' ' ')"
    else
        warn "本机没有 PHP。到插件页面点「安装 PHP」会 apt 装 php-fpm + 常用扩展。"
    fi
    for bin in php php-fpm; do
        if have "$bin"; then say "$bin: $(command -v "$bin")"; else warn "$bin: 未安装"; fi
    done
}

do_status() {
    say "配置：$ENVF"
    if [ -d /etc/php ]; then
        for v in /etc/php/*/; do
            [ -d "$v" ] || continue
            vn=$(basename "$v")
            if [ -d "$v/fpm" ]; then say "PHP $vn: fpm 目录存在"; else say "PHP $vn: 无 fpm"; fi
        done
    else
        say "PHP：未安装"
    fi
}

case "${1:-}" in
    install) shift; kv_parse "$@"; do_install ;;
    apply|status) do_status ;;
    uninstall) rm -f "$ENVF"; say "已卸载（PHP 本身没动）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
