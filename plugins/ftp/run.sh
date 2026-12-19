#!/usr/bin/env bash
# FTP 插件：装 pure-ftpd、生成启动参数、重建虚拟用户库、systemd/nohup 双路径启停。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=ftp
ENVF=$(env_file "$ID")
FTD="$CONF_DIR/plugins/ftp"
LOG="$PLOG/ftp.log"

build_args() {
    local port tls maxc pub bin
    port=$(env_get "$ENVF" P_PORT 21)
    tls=$(env_get "$ENVF" P_TLS 2)
    maxc=$(env_get "$ENVF" P_MAX_CONN 20)
    pub=$(env_get "$ENVF" P_PUBLIC_IP "")
    bin=$(abs_cmd pure-ftpd)
    [ "$bin" = "pure-ftpd" ] && bin=/usr/sbin/pure-ftpd
    local out="$bin -lpuredb:$FTD/pureftpd.pdb -j -E -H -p 21000:21100 -c $maxc -C 20"
    [ "$port" != "21" ] && out="$out -S $port"
    [ -n "$pub" ] && out="$out -P $pub"
    case "$tls" in
        1|2) out="$out -Y $tls -J HIGH"
             [ -f "$FTD/tls/cert.pem" ] && out="$out -K $FTD/tls/cert.pem" ;;
    esac
    printf '%s' "$out"
}

do_apply() {
    if [ ! -f "$ENVF" ] && ! is_dry; then die "先 install 再 apply（缺 $ENVF）"; fi
    local args
    args=$(build_args)
    if is_dry; then
        say "[dry-run] $args"
        return 0
    fi
    mkdir -p "$FTD" "$PLOG"
    chmod 700 "$FTD" 2>/dev/null
    printf '%s\n' "$args" >"$FTD/ftpd.args"
    chmod 644 "$FTD/ftpd.args"
    [ -f "$FTD/pureftpd.passwd" ] || { touch "$FTD/pureftpd.passwd"; chmod 600 "$FTD/pureftpd.passwd"; }
    if have pure-pw; then
        pure-pw mkdb "$FTD/pureftpd.pdb" -f "$FTD/pureftpd.passwd" >/dev/null 2>&1 \
            || warn "pure-pw mkdb 失败（还没有用户时可忽略）"
    fi
    read -r -a ARGV <<<"$args"
    unit_write "$ID" "AMS pure-ftpd（虚拟用户）" "/" "$ENVF" "${ARGV[@]}"
    svc_restart "$ID" "$LOG" "${ARGV[@]}" || warn "服务启动失败，见 $LOG"
}

do_install() {
    local home_root port tls
    home_root=$(kv home_root "/www/wwwroot")
    port=$(kv port "21")
    tls=$(kv tls "2")
    case "$home_root" in /*) ;; *) if is_dry; then warn "[dry-run] 家目录不是绝对路径：$home_root"; else die "家目录必须是绝对路径：$home_root"; fi ;; esac
    case "$port" in ''|*[!0-9]*) die "端口必须是数字：$port" ;; esac
    { [ "$port" -ge 1024 ] && [ "$port" -le 65535 ]; } || die "端口范围 1024–65535"
    case "$tls" in 0|1|2) ;; *) die "tls 只能是 0/1/2" ;; esac

    env_save "$ENVF" P_HOME_ROOT "$home_root" P_PORT "$port" P_TLS "$tls" \
        P_MAX_CONN "20" P_PUBLIC_IP "" P_LOG_LINES "200"
    is_dry || mkdir -p "$home_root" "$FTD/tls"
    is_dry || chmod 700 "$FTD" 2>/dev/null

    if have pure-ftpd; then
        say "pure-ftpd 已安装"
    else
        say "安装 pure-ftpd（apt）…"
        pkg_install pure-ftpd || warn "pure-ftpd 安装失败，可稍后在软件商店重试"
    fi
    if [ "$tls" != "0" ] && ! is_dry && ! [ -f "$FTD/tls/cert.pem" ] && have openssl; then
        openssl req -x509 -nodes -days 3650 -newkey rsa:2048 \
            -keyout "$FTD/tls/key.pem" -out "$FTD/tls/cert.pem" -subj "/CN=ams-ftp" >/dev/null 2>&1 \
            && chmod 600 "$FTD/tls/key.pem" && say "已生成自签证书"
    fi
    do_apply
    say "FTP 插件已就绪（端口 $port，TLS 模式 $tls）"
    warn "FTP 是明文协议：公网请用强制 TLS（tls=1），或改用 sftp（走已加固的 sshd）"
}

do_status() {
    if [ ! -f "$ENVF" ]; then say "未安装"; return 0; fi
    say "家目录=$(env_get "$ENVF" P_HOME_ROOT /www/wwwroot) 端口=$(env_get "$ENVF" P_PORT 21) TLS=$(env_get "$ENVF" P_TLS 2)"
    have pure-ftpd && say "pure-ftpd: 已安装" || say "pure-ftpd: 未安装"
    say "服务状态=$(svc_state "$ID" 2>/dev/null || echo unknown)"
    local n
    n=$(grep -c . "$FTD/pureftpd.passwd" 2>/dev/null || echo 0)
    say "虚拟用户：$n 个"
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply) do_apply ;;
    start|stop|restart)
        read -r -a ARGV <<<"$(build_args)"
        case "$1" in
            start) svc_start "$ID" "$LOG" "${ARGV[@]}" ;;
            stop) svc_stop "$ID" ;;
            restart) svc_restart "$ID" "$LOG" "${ARGV[@]}" ;;
        esac ;;
    status) do_status ;;
    uninstall) svc_stop "$ID" 2>/dev/null; rm -f "$ENVF"; say "已卸载（用户库与家目录保留在 $FTD）" ;;
    *) die "用法：run.sh install|apply|start|stop|restart|status|uninstall" ;;
esac
