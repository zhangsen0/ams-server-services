#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=cf-tunnel
ENVF=$(env_file "$ID")

BIN="$PREFIX/cf-tunnel/cloudflared"
LOG="$PLOG/cf-tunnel.log"
UNIT=cf-tunnel

pick_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo amd64 ;;
    aarch64|arm64) echo arm64 ;;
    armv7l|armv6l) echo arm ;;
    *) return 1 ;;
  esac
}

dl_bin() {
  [ -x "$BIN" ] && return 0
  local a; a=$(pick_arch) || die "不支持的架构：$(uname -m)"
  local url="https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$a"
  if is_dry; then say "[dry-run] 取 cloudflared（内核源 → CF 官方仓库 → GitHub）"; return 0; fi
  mkdir -p "$(dirname "$BIN")"
  # 1) 内核源：已就位（offline/此前 custom 拉过）直接复用；再给 custom 源 30 秒机会，GitHub release 被墙时不会干等
  local ams="$PREFIX/bin/ams" ags="${AGS_HOME:-${AMS_HOME:-$HOME/agsbx}}"
  if [ -x "$ams" ] && [ ! -x "$ags/cloudflared" ]; then
    timeout 30 "$ams" bins stage --source custom --only agsbx --require cloudflared >/dev/null 2>&1 || true
  fi
  if [ -x "$ags/cloudflared" ]; then
    install -m 0755 "$ags/cloudflared" "$BIN"
    say "cloudflared 取自内核源：$ags/cloudflared"
    return 0
  fi
  # 2) Cloudflare 官方软件源（pkg.cloudflare.com，走 Cloudflare CDN，GitHub release 不可达时通常仍可用）
  if dl_pkg_repo "$a"; then
    "$BIN" --version >/dev/null 2>&1 || die "cloudflared 不可执行"
    say "cloudflared 取自 Cloudflare 官方软件源（pkg.cloudflare.com）"
    return 0
  fi
  # 3) GitHub release 直链（兜底）
  say "下载 cloudflared：$url"
  if have curl; then
    curl -fsSL --retry 2 --connect-timeout 15 --max-time 600 -o "$BIN.tmp" "$url" || die "下载失败（GitHub 直链不可达，建议配置自定义内核源 AMS_SOURCE_CUSTOM_BASE 后重试）"
  elif have wget; then
    wget -qO "$BIN.tmp" "$url" || die "下载失败"
  else
    die "缺少 curl/wget"
  fi
  chmod 0755 "$BIN.tmp" && mv "$BIN.tmp" "$BIN"
  "$BIN" --version >/dev/null 2>&1 || die "cloudflared 不可执行"
}

# 从 Cloudflare 官方 apt 仓库取 .deb 并抽出 usr/bin/cloudflared（无 dpkg-deb/ar 时用 python 解 ar）
dl_pkg_repo() {
  local a=$1 base="https://pkg.cloudflare.com/cloudflared" file deb tmpd
  have curl && have python3 && have tar || return 1
  file=$(curl -fsSL -m 20 "$base/dists/any/main/binary-$a/Packages" 2>/dev/null | awk -F': ' '/^Filename:/{f=$2} END{print f}') || return 1
  [ -n "$file" ] || return 1
  deb="$PREFIX/cf-tunnel/cloudflared.deb.tmp"
  curl -fsSL --retry 1 -m 300 -o "$deb" "$base/$file" 2>/dev/null || { rm -f "$deb"; return 1; }
  tmpd=$(mktemp -d)
  if have dpkg-deb; then
    dpkg-deb -x "$deb" "$tmpd" >/dev/null 2>&1 || true
  else
    python3 - "$deb" "$tmpd/data.tar" <<'PY' >/dev/null 2>&1 || true
import sys
d = open(sys.argv[1], "rb").read()
if d[:8] != b"!<arch>\n":
    sys.exit(1)
off = 8
while off + 60 <= len(d):
    h = d[off:off + 60]
    name = h[:16].decode("ascii", "ignore").strip().rstrip("/")
    try:
        size = int(h[48:58])
    except ValueError:
        break
    off += 60
    if name.startswith("data.tar"):
        open(sys.argv[2], "wb").write(d[off:off + size])
        sys.exit(0)
    off += size + (size % 2)
sys.exit(1)
PY
    if [ -s "$tmpd/data.tar" ]; then
      tar -xf "$tmpd/data.tar" -C "$tmpd" ./usr/bin/cloudflared >/dev/null 2>&1 || tar -xf "$tmpd/data.tar" -C "$tmpd" usr/bin/cloudflared >/dev/null 2>&1 || true
    fi
  fi
  if [ -x "$tmpd/usr/bin/cloudflared" ]; then
    install -m 0755 "$tmpd/usr/bin/cloudflared" "$BIN"
  fi
  rm -rf "$tmpd" "$deb"
  [ -x "$BIN" ]
}

sync_routes() {
  local routes acct tok tid cidr out
  routes=$(env_get "$ENVF" P_ROUTES)
  [ -n "$routes" ] || { say "未配置私网路由（参数 routes 可填 10.0.0.0/8,192.168.1.0/24）"; return 0; }
  acct=$(env_get "$ENVF" P_ACCOUNT); tok=$(env_get "$ENVF" P_API_TOKEN); tid=$(env_get "$ENVF" P_TUNNEL_ID)
  if [ -z "$acct" ] || [ -z "$tok" ] || [ -z "$tid" ]; then
    warn "缺少 account / api_token / tunnel_id，跳过路由下发"
    return 0
  fi
  have curl || { warn "缺少 curl，跳过路由下发"; return 0; }
  for cidr in $(printf '%s' "$routes" | tr ',;' '  '); do
    out=$(curl -fsS -m 10 -X POST "https://api.cloudflare.com/client/v4/accounts/$acct/teamnet/routes" \
      -H "Authorization: Bearer $tok" -H 'Content-Type: application/json' \
      --data "{\"network\":\"$cidr\",\"tunnel_id\":\"$tid\"}" 2>/dev/null) \
      && say "私网路由已下发：$cidr" || say "路由 $cidr 下发失败（多半已存在或权限不足）"
  done
}

do_apply() {
  local token proto dom local_url args
  token=$(env_get "$ENVF" P_TOKEN)
  [ -n "$token" ] || die "缺少隧道 Token"
  dl_bin
  env_save "$ENVF" TUNNEL_TOKEN "$token"
  proto=$(env_get "$ENVF" P_PROTO auto)
  args="--no-autoupdate"
  [ "$proto" != auto ] && args="$args --protocol $proto"
  if has_systemd; then
    unit_write "$UNIT" "Cloudflare Tunnel (AMS)" "" "$ENVF" "$BIN" tunnel $args run
    svc_restart "$UNIT" "$LOG"
  else
    svc_stop "$UNIT" >/dev/null 2>&1 || true
    if is_dry; then
      say "[dry-run] nohup cloudflared tunnel $args run"
    else
      ( export TUNNEL_TOKEN="$token"; nohup "$BIN" tunnel $args run >>"$LOG" 2>&1 & echo $! >"$STATE/$UNIT.pid" )
      sleep 0.4
      say "cf-tunnel 已启动（nohup，PID $(cat "$STATE/$UNIT.pid" 2>/dev/null)）"
    fi
  fi
  sync_routes
  dom=$(env_get "$ENVF" P_DOMAIN)
  local_url=$(env_get "$ENVF" P_LOCAL "http://127.0.0.1:26220")
  [ -n "$dom" ] && say "公网域名：$dom → 在 Zero Trust 控制台把该主机名指向 $local_url"
  say "组网：设备用 WARP 客户端登录同一 Zero Trust 团队后，即可访问上面下发的私网网段。"
}

do_status() {
  say "服务状态：$(svc_state "$UNIT")"
  say "架构：$(uname -m)"
  say "二进制：$BIN"
  if [ -n "$(env_get "$ENVF" P_TOKEN)" ]; then say "隧道 Token：已配置"; else say "隧道 Token：未配置"; fi
  say "私网路由：$(env_get "$ENVF" P_ROUTES 未配置)"
  say "本地映射：$(env_get "$ENVF" P_DOMAIN 未配置) → $(env_get "$ENVF" P_LOCAL http://127.0.0.1:26220)"
}

do_uninstall() {
  svc_stop "$UNIT" >/dev/null 2>&1 || true
  if has_systemd; then
    systemctl disable "$UNIT" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$UNIT.service"
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  rm -f "$ENVF" "$STATE/$UNIT.pid"
  rm -rf "$PREFIX/cf-tunnel"
  say "cf-tunnel 已卸载"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" \
      P_TOKEN "$(kv token)" \
      P_PROTO "$(kv proto auto)" \
      P_DOMAIN "$(kv domain)" \
      P_LOCAL "$(kv local http://127.0.0.1:26220)"
    do_apply ;;
  apply)    do_apply ;;
  start)    svc_start "$UNIT" "$LOG" || true ;;
  stop)     svc_stop "$UNIT" ;;
  restart)  svc_restart "$UNIT" "$LOG" ;;
  status)   do_status ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|start|stop|restart|status|uninstall" ;;
esac
