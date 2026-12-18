#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=ssh-harden
ENVF=$(env_file "$ID")

CONF=/etc/ssh/sshd_config.d/99-ams-ssh.conf
MAIN=/etc/ssh/sshd_config

# 判断 sshd 是否支持 Include 指令（OpenSSH >= 8.2；CentOS 7 的 7.4p1 不支持）
sshd_supports_include() {
  if grep -qE '^[[:space:]]*Include[[:space:]]+.*sshd_config\.d' "$MAIN" 2>/dev/null; then
    return 0
  fi
  have sshd || return 1
  local t; t=$(mktemp) || return 1
  printf 'Include /etc/ssh/sshd_config.d/*.conf\n' >"$t"
  sshd -t -f "$t" >/dev/null 2>&1
  local rc=$?
  rm -f "$t"
  return $rc
}

# 从主配置里删除 AMS 的受管段与 Include 行
main_strip() {
  [ -f "$MAIN" ] || return 0
  awk '
    $0=="# ams ssh-harden begin"{skip=1; next}
    $0=="# ams ssh-harden end"{skip=0; next}
    $0=="# ams ssh-harden include"{skipinc=1; next}
    skipinc==1 && /^Include \/etc\/ssh\/sshd_config\.d\/\*\.conf$/{skipinc=0; next}
    !skip && !skipinc {print}
  ' "$MAIN" >"$MAIN.ams.tmp" && cat "$MAIN.ams.tmp" >"$MAIN"
  rm -f "$MAIN.ams.tmp"
}

do_apply() {
  local port pwa root
  port=$(env_get "$ENVF" P_PORT 22)
  pwa=$(env_get "$ENVF" P_PASSWORD yes)
  root=$(env_get "$ENVF" P_ROOT prohibit-password)
  if [ "$pwa" = "no" ] && ! ls /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys >/dev/null 2>&1; then
    warn "关闭密码登录但没有找到 authorized_keys，可能把自己锁在外面"
  fi
  if [ "$root" != "yes" ] && [ ! -s /root/.ssh/authorized_keys ] && ! ls /home/*/.ssh/authorized_keys >/dev/null 2>&1; then
    warn "root 登录限制为 $root，但没有可用的 authorized_keys，可能把自己锁在外面"
  fi
  if is_dry; then say "[dry-run] 写入 SSH 加固配置（端口 $port，密码登录 $pwa，root $root）"; return 0; fi

  mkdir -p /etc/ssh/sshd_config.d
  [ -f "$MAIN" ] && cp -p "$MAIN" "$MAIN.ams-bak" 2>/dev/null || true
  main_strip

  if [ -f "$MAIN" ] && sshd_supports_include; then
    # 新 sshd：走 sshd_config.d，主配置没有 Include 就补一行（放文件头，sshd 取首次出现的值）
    cat >"$CONF" <<EOF
# AMS ssh-harden 插件
Port $port
PasswordAuthentication $pwa
PermitRootLogin $root
EOF
    if ! grep -qE '^[[:space:]]*Include[[:space:]]+.*sshd_config\.d' "$MAIN"; then
      { printf '# ams ssh-harden include\nInclude /etc/ssh/sshd_config.d/*.conf\n'; cat "$MAIN"; } >"$MAIN.ams.tmp" && cat "$MAIN.ams.tmp" >"$MAIN"
      rm -f "$MAIN.ams.tmp"
    fi
  else
    # 老 sshd（CentOS 7 等）不支持 Include：直接在主配置头部写受管段
    rm -f "$CONF"
    {
      printf '# ams ssh-harden begin\nPort %s\nPasswordAuthentication %s\nPermitRootLogin %s\n# ams ssh-harden end\n' "$port" "$pwa" "$root"
      cat "$MAIN"
    } >"$MAIN.ams.tmp" && cat "$MAIN.ams.tmp" >"$MAIN"
    rm -f "$MAIN.ams.tmp"
  fi

  if have sshd; then
    if ! sshd -t; then
      if [ -f "$MAIN.ams-bak" ]; then cat "$MAIN.ams-bak" >"$MAIN"; fi
      rm -f "$MAIN.ams-bak" "$CONF"
      die "sshd 配置校验失败，已回滚"
    fi
    rm -f "$MAIN.ams-bak"
    systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || service ssh reload 2>/dev/null || warn "重载 sshd 失败，重启后生效"
  else
    rm -f "$MAIN.ams-bak"
    warn "未找到 sshd，仅写入了配置"
  fi
  say "SSH 已加固：端口 $port，密码登录 $pwa，root $root"
}

do_uninstall() {
  rm -f "$CONF"
  if [ -f "$MAIN" ] && grep -qE '# ams ssh-harden (begin|include)' "$MAIN"; then
    cp -p "$MAIN" "$MAIN.ams-bak" 2>/dev/null || true
    main_strip
    if have sshd && ! sshd -t; then
      if [ -f "$MAIN.ams-bak" ]; then cat "$MAIN.ams-bak" >"$MAIN"; fi
      warn "移除后 sshd 配置校验失败，已还原"
    fi
    rm -f "$MAIN.ams-bak"
    systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true
  fi
  rm -f "$ENVF"
  say "SSH 加固配置已移除（sshd 需重载/重启）"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_PORT "$(kv port 22)" P_PASSWORD "$(kv password yes)" P_ROOT "$(kv root prohibit-password)"
    do_apply ;;
  apply) do_apply ;;
  status)
    if [ -f "$CONF" ]; then
      cat "$CONF"
    elif grep -qF '# ams ssh-harden begin' "$MAIN" 2>/dev/null; then
      sed -n '/# ams ssh-harden begin/,/# ams ssh-harden end/p' "$MAIN"
    else
      say "未配置"
    fi ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
