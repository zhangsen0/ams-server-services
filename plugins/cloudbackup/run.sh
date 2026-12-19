#!/usr/bin/env bash
# 云存储备份：准备目录 + 检查 rclone。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=cloudbackup
ENVF=$(env_file "$ID")
CB="$CONF_DIR/plugins/cloudbackup"

do_install() {
    local auto
    auto=$(kv install_rclone "no")
    env_save "$ENVF" P_INSTALL_RCLONE "$auto"
    is_dry || { mkdir -p "$CB"; chmod 700 "$CB"; }
    if have rclone; then
        say "rclone: $(abs_cmd rclone)"
    else
        warn "没装 rclone：远端配置能存，但传不了文件"
        if [ "$auto" = "yes" ]; then
            say "装 rclone（apt，约 30MB）"
            pkg_install rclone || warn "apt 装失败，试官方脚本：curl https://rclone.org/install.sh | bash"
        else
            say "跳过安装（要装就改成 yes，或面板里点「安装 rclone」）"
        fi
    fi
    say "远端配置：$CB/rclone.conf（600）"
    warn "sync 会删目标端多余文件：第一次对生产桶用之前先 copy 跑一遍看清楚"
}

do_status() {
    have rclone && say "rclone: $(abs_cmd rclone)" || say "rclone: 未安装"
    local n
    n=$(grep -c '^\[' "$CB/rclone.conf" 2>/dev/null || echo 0)
    say "已配置远端：$n 个"
}

case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) say "已卸载（远端配置保留在 $CB）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
