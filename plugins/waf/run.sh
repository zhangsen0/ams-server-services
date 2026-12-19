#!/usr/bin/env bash
# 网站防火墙：准备目录 + 探测 nginx 是否可用（规则由 api.py 按站点生成）。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=waf
ENVF=$(env_file "$ID")
WAF="$CONF_DIR/plugins/waf"

do_install() {
    local nginx_conf
    nginx_conf=$(kv nginx_conf "")
    env_save "$ENVF" P_NGINX_CONF "$nginx_conf"
    is_dry || { mkdir -p "$WAF/sites" "$WAF/tamper"; chmod 755 "$WAF/sites"; chmod 700 "$WAF/tamper"; }
    if have nginx; then
        say "nginx: $(abs_cmd nginx)"
    else
        warn "没装 nginx：WAF 规则能存但不会生效，先装 nginx（软件商店）"
    fi
    say "WAF 目录：$WAF（规则 <站点>.json，片段 <站点>.conf）"
    warn "IP/UA/URL 规则由 nginx 片段生效；CC 限流还需 http 级 limit_req_zone（自动探测 conf.d）"
}

do_status() {
    local n
    n=$(ls -1 "$WAF/sites"/*.json 2>/dev/null | wc -l)
    say "已配置站点：$n 个"
    say "已应用片段：$(ls -1 "$WAF/sites"/*.conf 2>/dev/null | wc -l) 个"
    have nginx && say "nginx: 已安装" || say "nginx: 未安装"
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) rm -f "$WAF/sites"/*.conf; say "已卸载（规则文件保留在 $WAF）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
