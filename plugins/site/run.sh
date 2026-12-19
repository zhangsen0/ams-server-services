#!/usr/bin/env bash
# 网站插件：只写 env（站点根目录/vhost 目录），站点本身由 api.py 生成配置。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=site
ENVF=$(env_file "$ID")

do_install() {
    local root nginx vhost
    root=$(kv site_root "/www/wwwroot")
    nginx=$(kv install_nginx "1")
    vhost=$(kv vhost_dir "")
    case "$root" in /*) ;; *) if is_dry; then warn "[dry-run] 网站根目录不是绝对路径：$root"; else die "网站根目录必须是绝对路径：$root"; fi ;; esac
    case "$nginx" in 0|1) ;; *) die "install_nginx 只能是 0 或 1" ;; esac
    if [ -n "$vhost" ]; then
        case "$vhost" in /*) ;; *) if is_dry; then warn "[dry-run] vhost 目录不是绝对路径：$vhost"; else die "vhost 目录必须是绝对路径：$vhost"; fi ;; esac
    fi
    if is_dry; then
        say "[dry-run] mkdir -p $root"
    else
        mkdir -p "$root" /var/log/ams/nginx 2>/dev/null || true
    fi
    env_save "$ENVF" P_SITE_ROOT "$root" P_VHOST_DIR "$vhost"
    if [ "$nginx" = "1" ]; then
        if have nginx; then
            say "nginx 已存在，跳过安装"
        else
            say "安装 nginx（apt）…"
            DEBIAN_FRONTEND=noninteractive pkg_install nginx || warn "nginx 安装失败，稍后可在软件商店重试"
            is_dry || { systemctl enable --now nginx >/dev/null 2>&1 || true; }
        fi
    fi
    say "网站插件已就绪：根目录=$root vhost=${vhost:-自动探测}"
    if ! is_dry && have nginx; then
        nginx -t 2>&1 | tail -n 2 || warn "nginx 配置当前有错，站点保存会被拒绝"
    fi
}

do_status() {
    if [ ! -f "$ENVF" ]; then say "未安装"; return 0; fi
    say "网站根目录=$(env_get "$ENVF" P_SITE_ROOT /www/wwwroot)"
    say "vhost 目录=$(env_get "$ENVF" P_VHOST_DIR "")"
    if have nginx; then
        say "nginx: $(${nginx:-nginx} -v 2>&1)"
        nginx -t >/dev/null 2>&1 && say "配置校验: 通过" || say "配置校验: 失败"
    else
        say "nginx: 未安装"
    fi
    local n
    n=$(ls "$CONF_DIR/plugins/sites" 2>/dev/null | grep -c '\.json$' || true)
    say "已配置站点：${n:-0} 个"
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) rm -f "$ENVF"; say "已卸载（站点配置与 nginx 配置都保留）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
