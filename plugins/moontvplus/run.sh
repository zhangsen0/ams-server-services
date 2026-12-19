#!/usr/bin/env bash
# MoonTVPlus 影视站：写配置 → 建数据目录；真正的容器编排在 api.py（Engine API，零 CLI 依赖）。
#   install  校验并落配置（不拉镜像、不起容器）
#   apply    按当前配置重建容器（settings 保存后的 reload）
#   deploy   拉镜像 + 建网络/容器 + 启动
#   start|stop|restart  只动容器
#   status   打印配置摘要
#   uninstall 删容器与网络（保留数据目录）
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=moontvplus
ENVF=$(env_file "$ID")
API="$DIR/api.py"
LOG="$PLOG/moontvplus.log"

call_api() { # call_api <endpoint> <json-payload> [timeout]
    local ep=$1 body=${2:-"{}"} tmo=${3:-120}
    local out rc
    out=$(printf '%s' "$body" | timeout "$tmo" python3 "$API" "$ep" 2>&1)
    rc=$?
    printf '%s\n' "$out" >>"$LOG" 2>/dev/null || true
    printf '%s\n' "$out"
    return $rc
}

do_install() {
    local port storage user pass site_name site_base announce data_dir image backend_image
    local cron_pass upstash_url upstash_token old_pass old_cron

    port=$(kv port "3000")
    storage=$(kv storage "kvrocks")
    user=$(kv user "admin")
    pass=$(kv password "")
    site_name=$(kv site_name "MoonTV")
    site_base=$(kv site_base "")
    announce=$(kv announce "")
    data_dir=$(kv data_dir "$PREFIX/moontv-data")
    image=$(kv image "ghcr.io/mtvpls/moontvplus:latest")
    backend_image=$(kv backend_image "")
    cron_pass=$(kv cron_pass "")
    upstash_url=$(kv upstash_url "")
    upstash_token=$(kv upstash_token "")

    case "$port" in ''|*[!0-9]*) die "端口必须是数字：$port" ;; esac
    [ "$port" -ge 1 ] && [ "$port" -le 65535 ] || die "端口范围 1–65535：$port"
    case "$storage" in kvrocks|redis|upstash) ;; *) die "存储后端只能是 kvrocks / redis / upstash：$storage" ;; esac
    printf '%s' "$user" | grep -Eq '^[A-Za-z0-9_.@-]{2,32}$' || die "站长账号只能是 2–32 位字母数字 _ . @ -"
    printf '%s' "$image" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$' || die "核心镜像名不合法：$image"
    if [ -n "$backend_image" ]; then
        printf '%s' "$backend_image" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,254}$' || die "存储镜像名不合法：$backend_image"
    fi
    case "$data_dir" in /*) ;; *) die "数据目录必须是绝对路径：$data_dir" ;; esac
    [ "$data_dir" != "/" ] || die "数据目录不能是根目录"

    # 密码留空 = 不修改（settings 保存时常用）；首次安装必须给
    if [ -z "$pass" ]; then
        pass=$(env_get "$ENVF" P_PASSWORD "")
        [ -n "$pass" ] || die "站长密码不能为空"
    fi
    [ ${#pass} -ge 6 ] || die "站长密码至少 6 位"
    if [ "$storage" = "upstash" ] && [ -z "$upstash_url" ]; then
        die "storage=upstash 时必须填 Upstash URL"
    fi
    if [ -z "$cron_pass" ]; then
        old_cron=$(env_get "$ENVF" P_CRON_PASS "")
        if [ -n "$old_cron" ]; then cron_pass=$old_cron
        else cron_pass=$(head -c 12 /dev/urandom | od -An -tx1 | tr -d ' \n'); fi
    fi

    env_save "$ENVF" \
        P_PORT "$port" P_STORAGE "$storage" P_USER "$user" P_PASSWORD "$pass" \
        P_SITE_NAME "$site_name" P_SITE_BASE "$site_base" P_ANNOUNCE "$announce" \
        P_DATA_DIR "$data_dir" P_IMAGE "$image" P_BACKEND_IMAGE "$backend_image" \
        P_CRON_PASS "$cron_pass" P_UPSTASH_URL "$upstash_url" P_UPSTASH_TOKEN "$upstash_token" \
        P_INSTALLED "1"

    if ! is_dry; then
        mkdir -p "$data_dir" || die "数据目录建不了：$data_dir"
        chmod 700 "$data_dir" 2>/dev/null || true
        if [ "$storage" = "kvrocks" ] || [ "$storage" = "redis" ]; then
            mkdir -p "$data_dir/$storage" && chmod 700 "$data_dir/$storage" 2>/dev/null || true
        fi
    fi

    say "配置已写入 $ENVF（600）"
    say "端口 $port ｜存储 $storage ｜账号 $user ｜站点名 $site_name"
    warn "还没有部署容器：面板点「部署站点」，或 bash $DIR/run.sh deploy"
    warn "首次拉镜像几百 MB；内存建议 ≥300MB，128M 小机别装"
}

do_status() {
    if [ ! -f "$ENVF" ]; then say "未安装"; return 0; fi
    say "端口 $(env_get "$ENVF" P_PORT 3000) ｜存储 $(env_get "$ENVF" P_STORAGE kvrocks) ｜账号 $(env_get "$ENVF" P_USER admin)"
    say "数据目录 $(env_get "$ENVF" P_DATA_DIR "$PREFIX/moontv-data")"
    say "镜像 $(env_get "$ENVF" P_IMAGE ghcr.io/mtvpls/moontvplus:latest)"
    if is_dry; then say "[dry-run] 不查容器状态"; return 0; fi
    call_api status '{}' 30
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|deploy)
        [ -f "$ENVF" ] || die "还没安装：先走安装向导"
        is_dry && { say "[dry-run] 跳过部署"; exit 0; }
        call_api deploy '{}' 850
        ;;
    start|stop|restart)
        [ -f "$ENVF" ] || die "还没安装"
        is_dry && { say "[dry-run] 跳过 $1"; exit 0; }
        call_api svc "{\"action\":\"$1\"}" 110
        ;;
    status) do_status ;;
    uninstall)
        [ -f "$ENVF" ] || die "还没安装"
        if is_dry; then say "[dry-run] 跳过卸载"; exit 0; fi
        out=$(printf '%s' '{"confirm":"moontvplus","keep_data":true}' \
            | timeout 150 python3 "$API" uninstall 2>&1)
        rc=$?
        say "$out"
        if [ "$rc" -ne 0 ] || printf '%s' "$out" | grep -q '"error"'; then
            die "卸载没成功，配置保留（排查看 $LOG）"
        fi
        rm -f "$ENVF"
        say "已卸载 MoonTVPlus；数据目录保留，需要一并删就手动 rm -rf"
        ;;
    *) die "用法：run.sh install|apply|deploy|start|stop|restart|status|uninstall" ;;
esac
