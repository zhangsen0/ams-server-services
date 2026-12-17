#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=ssh-harden
ENVF=$(env_file "$ID")

CONF=/etc/ssh/sshd_config.d/99-ams-ssh.conf

do_apply() {
  local port pwa root
  port=$(env_get "$ENVF" P_PORT 22)
  pwa=$(env_get "$ENVF" P_PASSWORD yes)
  root=$(env_get "$ENVF" P_ROOT prohibit-password)
  if [ "$pwa" = "no" ] && ! ls /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys >/dev/null 2>&1; then
    warn "关闭密码登录但没有找到 authorized_keys，可能把自己锁在外面"
  fi
  if is_dry; then say "[dry-run] 写入 $CONF（端口 $port，密码登录 $pwa，root $root）"; return 0; fi
  mkdir -p /etc/ssh/sshd_config.d
  cat >"$CONF" <<EOF
# AMS ssh-harden 插件
Port $port
PasswordAuthentication $pwa
PermitRootLogin $root
EOF
  if have sshd; then
    sshd -t || { rm -f "$CONF"; die "sshd 配置校验失败，已回滚"; }
    systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || service ssh reload 2>/dev/null || warn "重载 sshd 失败，重启后生效"
  else
    warn "未找到 sshd，仅写入了配置"
  fi
  say "SSH 已加固：端口 $port，密码登录 $pwa，root $root"
}

do_uninstall() { rm -f "$CONF" "$ENVF"; say "SSH 加固配置已移除（sshd 需重载/重启）"; }

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_PORT "$(kv port 22)" P_PASSWORD "$(kv password yes)" P_ROOT "$(kv root prohibit-password)"
    do_apply ;;
  apply) do_apply ;;
  status) say "配置：$([ -f "$CONF" ] && cat "$CONF" || echo 未写入)" ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
