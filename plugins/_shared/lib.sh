#!/usr/bin/env bash
# AMS 插件公共运行库（bash，仅依赖 coreutils）。
# 约定：
#   - 参数配置：/etc/ams/plugins/<id>.env（600，键名 P_<KEY>），插件自己读，不经 shell
#   - 安装/参数提交统一用 KEY=VALUE 形式的 argv，空值也不会丢位置
#   - 有 systemd 用 unit，没有则 nohup + pidfile；定时任务用 timer，退化到 crontab
set -u

PREFIX="${AMS_PREFIX:-/opt/ams}"
CONF_DIR="${AMS_CONF_DIR:-/etc/ams}"
PDIR="$CONF_DIR/plugins"
PLOG="${AMS_LOG_DIR:-/var/log/ams}"
STATE="$PDIR/state"
DRY="${AMS_DRY_RUN:-0}"

mkdir -p "$PDIR" "$STATE" "$PLOG" 2>/dev/null || true

say()  { printf '%s\n' "$*"; }
warn() { printf '[注意] %s\n' "$*" >&2; }
die()  { printf '[失败] %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
is_dry() { [ "$DRY" = "1" ]; }
do_run() { if is_dry; then say "[dry-run] $*"; else "$@"; fi; }
need_root() { [ "$(id -u)" = "0" ] || die "需要 root 运行"; }
has_systemd() { have systemctl && [ -d /run/systemd/system ]; }

env_file() { printf '%s/%s.env' "$PDIR" "$1"; }

# 从 KEY=VALUE 参数里取键值（缺失给默认值）
# 面板传 P_<KEY>=值，脚本里用 kv <key> 读；同时设置 KV_P_KEY 与 KV_KEY。
# 用 printf -v 赋值（不用 eval / compgen），值含空格、引号、& 时不会串值。
kv_parse() { while [ "$#" -gt 0 ]; do
    case "$1" in
      *=*) _k=${1%%=*}; _k=${_k^^}; _v=${1#*=}
           case "$_k" in
             ""|*[!A-Za-z0-9_]*) ;;
             *) printf -v "KV_$_k" '%s' "$_v"
                case "$_k" in P_*) printf -v "KV_${_k#P_}" '%s' "$_v" ;; esac ;;
           esac ;;
    esac
    shift
  done; }
kv() { local n d=${2-} v
  n="KV_${1^^}"   # kv token / kv token 都映射到 KV_TOKEN
  v=${!n-}
  if [ -n "$v" ]; then printf '%s' "$v"; else printf '%s' "$d"; fi; }

# 读 env 文件里的键（子 shell source，不污染当前环境）
env_get() {
  local f=$1 k=$2 d=${3-} v=""
  if [ -f "$f" ]; then
    v=$( set -a; . "$f" >/dev/null 2>&1; set +a; eval "printf '%s' \"\${$k-}\"" ) || v=""
  fi
  # dry-run 下 install 不落盘，值直接从本次 argv（P_KEY=VALUE）取
  [ -n "$v" ] || v=$(kv "${k#P_}" "")
  if [ -n "$v" ]; then printf '%s' "$v"; else printf '%s' "$d"; fi
}

# 合并写 env 文件（保留未提交的键），权限 600
env_save() {
  local f=$1; shift
  local tmp t2 k v
  tmp=$(mktemp) || die "mktemp 失败"
  [ -f "$f" ] && cat "$f" >"$tmp"
  while [ "$#" -ge 2 ]; do
    k=$1; v=$2; shift 2
    case "$k" in ""|*[!A-Za-z0-9_]*) warn "跳过非法键名：$k"; continue ;; esac
    t2=$(mktemp) || die "mktemp 失败"
    grep -v "^${k}=" "$tmp" >"$t2" 2>/dev/null || true
    printf "%s='%s'\n" "$k" "$(printf '%s' "$v" | sed "s/'/'\\\\''/g")" >>"$t2"
    mv "$t2" "$tmp"
  done
  if is_dry; then
    say "[dry-run] 写入 $f"
    rm -f "$tmp"
    return 0
  fi
  mkdir -p "$(dirname "$f")"
  install -m 0600 "$tmp" "$f"
  rm -f "$tmp"
}

svc_pid() {
  local f="$STATE/$1.pid" p
  [ -f "$f" ] || return 1
  p=$(cat "$f" 2>/dev/null)
  [ -n "$p" ] || return 1
  kill -0 "$p" 2>/dev/null || return 1
  printf '%s' "$p"
}

abs_cmd() { # 命令名 -> 绝对路径（找不到原样返回）
  local c=${1-}
  case "$c" in
    /*|"") printf '%s' "$c" ;;
    *) local q; q=$(type -P "$c" 2>/dev/null || true); printf '%s' "${q:-$c}" ;;
  esac
}

unit_write() { # unit desc workdir envfile exec...
  local unit=$1 desc=$2 wd=$3 ef=$4; shift 4
  local path="/etc/systemd/system/$unit.service"
  if [ "$#" -gt 0 ]; then
    local _exe; _exe=$(abs_cmd "$1")
    [ "$_exe" != "$1" ] && { shift; set -- "$_exe" "$@"; }
  fi
  if is_dry; then say "[dry-run] 写入 $path"; return 0; fi
  {
    printf '[Unit]\nDescription=%s\nAfter=network-online.target\nWants=network-online.target\n\n[Service]\nType=simple\n' "$desc"
    [ -n "$wd" ] && printf 'WorkingDirectory=%s\n' "$wd"
    [ -n "$ef" ] && printf 'EnvironmentFile=%s\n' "$ef"
    printf 'ExecStart=%s\nRestart=always\nRestartSec=5\nLimitNOFILE=65535\n\n[Install]\nWantedBy=multi-user.target\n' "$*"
  } >"$path"
  systemctl daemon-reload >/dev/null 2>&1 || true
  systemctl enable "$unit" >/dev/null 2>&1 || true
}

svc_start() { # name logfile cmd...
  local name=$1 log=${2:-"$PLOG/$1.log"}
  shift
  [ "$#" -gt 0 ] && shift
  if has_systemd && [ -f "/etc/systemd/system/$name.service" ]; then
    do_run systemctl start "$name" || die "启动 $name 失败"
    return 0
  fi
  if svc_pid "$name" >/dev/null; then
    say "$name 已在运行（PID $(svc_pid "$name")）"
    return 0
  fi
  if [ "$#" -eq 0 ]; then
    warn "没有 systemd 单元且未提供启动命令，无法启动 $name"
    return 0
  fi
  if is_dry; then say "[dry-run] 后台启动：$*"; return 0; fi
  nohup "$@" >>"$log" 2>&1 &
  echo $! >"$STATE/$name.pid"
  sleep 0.2
  svc_pid "$name" >/dev/null || die "启动 $name 失败，见 $log"
  say "$name 已启动（PID $(cat "$STATE/$name.pid")，nohup）"
}

svc_stop() {
  local name=$1 p
  if has_systemd && [ -f "/etc/systemd/system/$name.service" ]; then
    do_run systemctl stop "$name" >/dev/null 2>&1 || true
  fi
  if p=$(svc_pid "$name"); then
    do_run kill "$p" >/dev/null 2>&1 || true
    sleep 0.3
    p=$(svc_pid "$name") && do_run kill -9 "$p" >/dev/null 2>&1 || true
  fi
  rm -f "$STATE/$name.pid"
  say "$name 已停止"
}

svc_restart() { # name logfile cmd...
  local name=$1; shift
  svc_stop "$name" >/dev/null 2>&1 || true
  svc_start "$name" "$@"
}

svc_state() {
  local name=$1
  if has_systemd && [ -f "/etc/systemd/system/$name.service" ]; then
    printf '%s' "$(systemctl is-active "$name" 2>/dev/null)"
    return 0
  fi
  if svc_pid "$name" >/dev/null; then printf 'running'; else printf 'inactive'; fi
}

cron_set() { # tag line
  have crontab || { warn "缺少 crontab，跳过定时任务"; return 0; }
  if is_dry; then say "[dry-run] crontab: $2"; return 0; fi
  { crontab -l 2>/dev/null | grep -vF "# ams:$1"; printf '%s # ams:%s\n' "$2" "$1"; } | crontab - || warn "写入 crontab 失败"
}

cron_del() {
  have crontab || return 0
  is_dry && return 0
  { crontab -l 2>/dev/null | grep -vF "# ams:$1"; true; } | crontab - || true
}

timer_install() { # name minutes cmd...
  local name=$1 mins=$2; shift 2
  # systemd ExecStart 必须是绝对路径（cron 下也统一用绝对路径）
  if [ "$#" -gt 0 ]; then
    local _exe; _exe=$(abs_cmd "$1")
    [ "$_exe" != "$1" ] && { shift; set -- "$_exe" "$@"; }
  fi
  if has_systemd; then
    local svc="/etc/systemd/system/$name.service" t="/etc/systemd/system/$name.timer"
    if is_dry; then say "[dry-run] 写入 $svc + $t"; return 0; fi
    # 定时任务是一次性动作：必须 Type=oneshot，绝不能带 Restart=always（否则会被 systemd 无限重启刷屏）
    {
      printf '[Unit]\nDescription=AMS %s\nAfter=network-online.target\nWants=network-online.target\n\n[Service]\nType=oneshot\n' "$name"
      printf 'ExecStart=%s\n' "$*"
    } >"$svc"
    {
      printf '[Unit]\nDescription=AMS %s timer\n\n[Timer]\nOnBootSec=2min\nOnUnitActiveSec=%smin\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n' "$name" "$mins"
    } >"$t"
    systemctl daemon-reload >/dev/null 2>&1 || true
    systemctl enable --now "$name.timer" >/dev/null 2>&1 || die "启用 $name.timer 失败"
    say "$name.timer 已启用（每 ${mins} 分钟）"
    return 0
  fi
  cron_set "$name" "*/$mins * * * * $* >>$PLOG/$name.log 2>&1"
  say "已写入 crontab（每 ${mins} 分钟）"
}

timer_remove() {
  local name=$1
  if has_systemd; then
    do_run systemctl disable --now "$name.timer" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$name.timer" "/etc/systemd/system/$name.service"
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  cron_del "$name"
  say "$name 定时任务已移除"
}

pkg_install() {
  have apt-get || return 1
  if is_dry; then say "[dry-run] apt-get install $*"; return 0; fi
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" >/dev/null 2>&1
}

public_ip() {
  local ip=""
  if have curl; then
    ip=$(curl -fsS --max-time 6 https://api.cloudflare.com/cdn-cgi/trace 2>/dev/null | sed -n 's/^ip=//p' | head -n1)
    [ -n "$ip" ] || ip=$(curl -fsS --max-time 6 https://api.ipify.org 2>/dev/null)
  fi
  printf '%s' "$ip"
}

mem_total_kb() { awk '/^MemTotal:/{print $2}' /proc/meminfo 2>/dev/null; }
mem_avail_kb() { awk '/^MemAvailable:/{print $2}' /proc/meminfo 2>/dev/null; }
mem_used_pct() {
  local t a
  t=$(mem_total_kb); a=$(mem_avail_kb)
  [ -n "$t" ] && [ -n "$a" ] && [ "$t" -gt 0 ] || { printf '0'; return; }
  printf '%s' $(( (t - a) * 100 / t ))
}
disk_used_pct() { df -P / 2>/dev/null | awk 'NR==2{gsub("%","",$5); print $5}'; }
