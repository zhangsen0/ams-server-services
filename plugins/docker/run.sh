#!/usr/bin/env bash
# Docker 管理插件：只写一个 env（守护进程地址/是否允许 exec），无常驻进程。
# 不安装 dockerd、不安装 docker CLI —— 全部走 Engine HTTP API。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=docker
ENVF=$(env_file "$ID")
API="$DIR/api.py"

host_of() { env_get "$ENVF" P_HOST "unix:///var/run/docker.sock"; }

do_probe() { # 调 version 端点，成功打印摘要，失败打印原因
    local out
    out=$(printf '%s' '{}' | python3 "$API" version 2>&1) || {
        say "守护进程不可达：$(printf '%s' "$out" | head -c 300)"
        return 1
    }
    printf '%s' "$out" | python3 -c '
import json,sys
d=json.load(sys.stdin)
c=d.get("counts") or {}
warn="（明文远端，仅限内网/隧道）" if d.get("plaintext") else ""
print("守护进程 %s：Docker %s / API %s / %s %s%s" % (
    d.get("endpoint"), d.get("version") or "?", d.get("api_version") or "?",
    d.get("os") or "?", d.get("arch") or "?", warn))
print("容器 %s（运行 %s，暂停 %s） / 镜像 %s / exec %s" % (
    c.get("containers",0), c.get("running",0), c.get("paused",0), c.get("images",0),
    "已开启" if d.get("allow_exec") else "已关闭"))
' 2>/dev/null || { say "守护进程有响应但解析失败"; return 1; }
    return 0
}

do_status() {
    if [ -f "$ENVF" ]; then
        say "已安装：地址=$(host_of)，exec=$(env_get "$ENVF" P_ALLOW_EXEC 0)"
    else
        say "未安装：$ENVF 不存在"
        return 0
    fi
    if ! have python3; then
        say "python3: 缺失（插件后端依赖，需补齐）"
        return 0
    fi
    case "$(host_of)" in
        unix://*)
            local p
            p=$(host_of); p=${p#unix://}
            [ -S "$p" ] || say "socket 不存在：$p（dockerd 没跑？）"
            ;;
    esac
    do_probe || true
    return 0
}

do_install() {
    local host exec_flag tmo sock
    host=$(kv host "unix:///var/run/docker.sock")
    exec_flag=$(kv allow_exec "0")
    tmo=$(kv timeout "15")
    case "$host" in
        unix://*) ;;
        tcp://*|http://*|https://*) ;;
        *) die "地址必须以 unix:// 或 tcp:// 开头：$host" ;;
    esac
    case "$host" in
        unix://*)
            sock=${host#unix://}
            case "$sock" in
                /*) ;;
                *) die "unix socket 必须是绝对路径：$host" ;;
            esac
            if ! is_dry && [ ! -S "$sock" ]; then
                warn "socket 不存在：$sock"
                warn "先把 dockerd 跑起来（本插件不安装它），或改填远端 tcp:// 地址"
            fi
            ;;
        *)
            local rest=${host#*://}
            rest=${rest%%/*}
            case "$rest" in
                *:*[0-9]) ;;
                *) is_dry || die "tcp 地址要带端口，例如 tcp://10.0.0.2:2375" ;;
            esac
            ;;
    esac
    case "$exec_flag" in
        0|1) ;;
        *) die "allow_exec 只能是 0 或 1：$exec_flag" ;;
    esac
    case "$tmo" in
        ''|*[!0-9]*) tmo=15 ;;
    esac
    env_save "$ENVF" P_HOST "$host" P_ALLOW_EXEC "$exec_flag" P_TIMEOUT "$tmo"
    say "Docker 管理已就绪（地址 $host，exec=$exec_flag）"
    if ! is_dry && have python3; then
        do_probe || warn "现在连不上不要紧，容器/镜像页会显示具体原因；守护进程起来后刷新即可"
    fi
}

case "${1:-}" in
    install)
        shift
        kv_parse "$@"
        need_root
        do_install
        ;;
    apply|status)
        do_status
        ;;
    uninstall)
        rm -f "$ENVF"
        say "docker 插件已卸载（容器、镜像、网络、卷都没有动）"
        ;;
    *)
        die "用法：run.sh install|apply|status|uninstall"
        ;;
esac
