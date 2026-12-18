#!/usr/bin/env bash
# OpenClaw 执行节点插件：安装 Node 24+/OpenClaw CLI，并把本机接入 Gateway。
# 约定：配置在 /etc/ams/plugins/openclaw-node.env（600），日志在 /var/log/ams/openclaw-node.log。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"

ID=openclaw-node
UNIT=openclaw-node
ENVF=$(env_file "$ID")
NODE_DIR="${OPENCLAW_NODE_DIR:-/opt/openclaw-node}"
OC_PREFIX="${OPENCLAW_PREFIX:-/opt/ams/openclaw}"
OC_BIN="$OC_PREFIX/bin/openclaw"
NODE_VER="${OPENCLAW_NODE_VERSION:-24.24.0}"
NODE_MIRROR_CN="https://cdn.npmmirror.com/binaries/node-unofficial-builds"
NODE_MIRROR_UP="https://unofficial-builds.nodejs.org/download/release"
NPM_MIRROR_DEFAULT="https://registry.npmmirror.com"

# 判断 Node 是否满足 OpenClaw 的运行要求（24.16+ / 26.1+）且 node:sqlite 可用
node_supported() {
  local bin=$1 v major minor
  [ -x "$bin" ] || return 1
  v=$("$bin" -v 2>/dev/null) || return 1
  v=${v#v}
  major=${v%%.*}
  minor=${v#*.}
  minor=${minor%%.*}
  case "$major" in
    24) [ "${minor:-0}" -ge 16 ] || return 1 ;;
    26) [ "${minor:-0}" -ge 1 ] || return 1 ;;
    *) [ "${major:-0}" -gt 26 ] || return 1 ;;
  esac
  "$bin" -e "require('node:sqlite')" >/dev/null 2>&1
}

find_node_bin() {
  if node_supported "$NODE_DIR/bin/node"; then
    printf '%s' "$NODE_DIR/bin/node"
    return 0
  fi
  local sysnode
  sysnode=$(command -v node 2>/dev/null || true)
  if [ -n "$sysnode" ] && node_supported "$sysnode"; then
    printf '%s' "$sysnode"
    return 0
  fi
  return 1
}

ensure_node() {
  local found
  if found=$(find_node_bin); then
    say "复用 Node：$found（$("$found" -v)）"
    return 0
  fi
  local arch
  case "$(uname -m)" in
    x86_64|amd64) arch=x64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) die "不支持的 CPU 架构：$(uname -m)" ;;
  esac
  local url name tmp base f
  if [ "$arch" = "x64" ]; then
    name="node-v$NODE_VER-linux-x64-glibc-217"
  else
    name="node-v$NODE_VER-linux-arm64"
  fi
  f="$name.tar.gz"
  tmp=$(mktemp -d) || die "mktemp 失败"
  say "下载 Node v$NODE_VER（$arch）…"
  if [ "$arch" = "x64" ]; then
    for base in "$NODE_MIRROR_CN" "$NODE_MIRROR_UP"; do
      url="$base/v$NODE_VER/$f"
      curl -fsSL --connect-timeout 8 -m 120 -o "$tmp/$f" "$url" 2>/dev/null && break
    done
  else
    url="https://nodejs.org/dist/v$NODE_VER/$f"
    curl -fsSL --connect-timeout 8 -m 120 -o "$tmp/$f" "$url" 2>/dev/null
  fi
  [ -s "$tmp/$f" ] || { rm -rf "$tmp"; die "Node 下载失败（$arch）：$url"; }
  tar -xzf "$tmp/$f" -C "$tmp" || { rm -rf "$tmp"; die "Node 解压失败"; }
  [ -x "$tmp/$name/bin/node" ] || { rm -rf "$tmp"; die "Node 包内容异常"; }
  node_supported "$tmp/$name/bin/node" || { rm -rf "$tmp"; die "下载的 Node 不满足版本/SQLite 要求"; }
  rm -rf "$NODE_DIR.new"
  mv "$tmp/$name" "$NODE_DIR.new" || { rm -rf "$tmp"; die "安装 Node 失败"; }
  rm -rf "$NODE_DIR" "$tmp"
  mv "$NODE_DIR.new" "$NODE_DIR"
  say "Node 已安装：$NODE_DIR（$("$NODE_DIR/bin/node" -v)）"
}

use_node_path() {
  local nb
  nb=$(find_node_bin 2>/dev/null || true)
  [ -n "$nb" ] && export PATH="$(dirname "$nb"):$PATH"
}

ensure_openclaw() {
  local registry=$1
  use_node_path
  if [ -x "$OC_BIN" ]; then
    say "复用 OpenClaw：$("$OC_BIN" --version 2>/dev/null | tail -1)"
    return 0
  fi
  local nodebin bindir npm npmv major minor
  nodebin=$(find_node_bin) || die "缺少可用的 Node 24+"
  bindir=$(dirname "$nodebin")
  export PATH="$bindir:$PATH"
  npm=$(command -v npm 2>/dev/null || true)
  [ -n "$npm" ] || die "未找到 npm（Node 安装不完整）"
  [ -n "$registry" ] || registry=$NPM_MIRROR_DEFAULT
  local allow=""
  npmv=$(npm -v 2>/dev/null || echo 0)
  major=${npmv%%.*}; minor=${npmv#*.}; minor=${minor%%.*}
  if [ "${major:-0}" -gt 11 ] || { [ "${major:-0}" -eq 11 ] && [ "${minor:-0}" -ge 16 ]; }; then
    allow="--allow-scripts=@google/genai,esbuild,protobufjs,openclaw"
  fi
  say "安装 OpenClaw CLI（源 $registry）…"
  mkdir -p "$OC_PREFIX"
  if [ -n "$allow" ]; then
    npm install -g --prefix "$OC_PREFIX" "openclaw@latest" \
      --registry "$registry" --no-audit --no-fund "$allow" || die "npm 安装 openclaw 失败"
  else
    npm install -g --prefix "$OC_PREFIX" "openclaw@latest" \
      --registry "$registry" --no-audit --no-fund || die "npm 安装 openclaw 失败"
  fi
  [ -x "$OC_BIN" ] || die "安装后未找到 $OC_BIN"
  say "OpenClaw 已安装：$("$OC_BIN" --version 2>/dev/null | tail -1)"
}

# 读取配置并校验（不打印 Token）
load_cfg() {
  GW_HOST=$(env_get "$ENVF" P_GATEWAY_HOST "")
  GW_PORT=$(env_get "$ENVF" P_GATEWAY_PORT 443)
  GW_TLS=$(env_get "$ENVF" P_GATEWAY_TLS tls)
  GW_TOKEN=$(env_get "$ENVF" P_GATEWAY_TOKEN "")
  GW_NAME=$(env_get "$ENVF" P_DISPLAY_NAME "")
  [ -n "$GW_HOST" ] || die "未配置 Gateway 地址"
  case "$GW_PORT" in ''|*[!0-9]*) die "Gateway 端口无效：$GW_PORT" ;; esac
  [ "$GW_TLS" = "tls" ] || [ "$GW_TLS" = "plain" ] || die "传输方式无效：$GW_TLS"
  [ -n "$GW_TOKEN" ] || die "未配置 Gateway Token"
  [ -n "$GW_NAME" ] || GW_NAME=$(hostname 2>/dev/null || echo node)
}

do_install() {
  local host port tls token name registry session_host
  host=$(kv gateway_host "")
  port=$(kv gateway_port 443)
  tls=$(kv gateway_tls tls)
  token=$(kv gateway_token "")
  name=$(kv display_name "")
  registry=$(kv registry "$NPM_MIRROR_DEFAULT")
  session_host=$(kv session_host on)
  case "$session_host" in on|off) ;; *) die "会话托管取值无效：$session_host" ;; esac
  [ -n "$host" ] || die "Gateway 地址必填"
  case "$port" in ''|*[!0-9]*) die "Gateway 端口无效：$port" ;; esac
  [ "$tls" = "tls" ] || [ "$tls" = "plain" ] || die "传输方式无效：$tls"
  [ -n "$token" ] || die "Gateway Token 必填"
  [ -n "$registry" ] || registry=$NPM_MIRROR_DEFAULT
  env_save "$ENVF" P_GATEWAY_HOST "$host" P_GATEWAY_PORT "$port" \
    P_GATEWAY_TLS "$tls" P_GATEWAY_TOKEN "$token" \
    P_DISPLAY_NAME "$name" P_REGISTRY "$registry" P_SESSION_HOST "$session_host"
  if is_dry; then
    say "[dry-run] 安装 OpenClaw 执行节点 → $host:$port（$tls，显示名 ${name:-<hostname>}）"
    return 0
  fi
  ensure_node
  ensure_openclaw "$registry"
  if has_systemd; then
    unit_write "$UNIT" "AMS OpenClaw 执行节点" "" "$ENVF" "$DIR/run.sh" run
  fi
  do_apply
}

do_apply() {
  [ -f "$ENVF" ] || die "插件尚未安装（缺少 $ENVF）"
  if is_dry; then
    say "[dry-run] 重启 $UNIT"
    return 0
  fi
  svc_restart "$UNIT" "$PLOG/$UNIT.log" "$DIR/run.sh" run
}

do_start() {
  [ -f "$ENVF" ] || die "插件尚未安装（缺少 $ENVF）"
  svc_start "$UNIT" "$PLOG/$UNIT.log" "$DIR/run.sh" run
}

do_stop() {
  svc_stop "$UNIT"
}

do_run_node() {
  [ -f "$ENVF" ] || die "插件尚未安装（缺少 $ENVF）"
  load_cfg
  [ -x "$OC_BIN" ] || die "未找到 $OC_BIN，请重新安装插件"
  [ -n "${HOME:-}" ] || export HOME=/root
  use_node_path
  export OPENCLAW_GATEWAY_TOKEN="$GW_TOKEN"
  mkdir -p "$PLOG"
  exec >>"$PLOG/$UNIT.log" 2>&1
  local args=(node run --host "$GW_HOST" --port "$GW_PORT" --display-name "$GW_NAME" --auth-from-env)
  # 会话托管：默认开启（允许 Gateway 把 OpenClaw 会话放到本节点跑），可设为 off 只做命令执行
  local session_host
  session_host=$(env_get "$ENVF" P_SESSION_HOST on)
  case "$session_host" in
    off|0|false|no) say "[$(date '+%F %T')] 会话托管：关闭" ;;
    *) args+=(--session-host); say "[$(date '+%F %T')] 会话托管：开启" ;;
  esac
  if [ "$GW_TLS" = "tls" ]; then
    args+=(--tls)
  else
    export OPENCLAW_ALLOW_INSECURE_PRIVATE_WS=1
  fi
  say "[$(date '+%F %T')] 启动 OpenClaw 节点 → $GW_HOST:$GW_PORT（$GW_TLS，显示名 $GW_NAME）"
  exec "$OC_BIN" "${args[@]}"
}

do_uninstall() {
  svc_stop "$UNIT" >/dev/null 2>&1 || true
  if has_systemd; then
    if is_dry; then
      say "[dry-run] 移除 /etc/systemd/system/$UNIT.service"
    else
      systemctl disable --now "$UNIT" >/dev/null 2>&1 || true
      rm -f "/etc/systemd/system/$UNIT.service"
      systemctl daemon-reload >/dev/null 2>&1 || true
    fi
  fi
  if is_dry; then
    say "[dry-run] 删除 $ENVF"
  else
    rm -f "$ENVF"
  fi
  say "OpenClaw 执行节点已卸载（运行时保留在 $OC_PREFIX 与 $NODE_DIR）"
}

do_status() {
  if [ ! -f "$ENVF" ]; then
    say "OpenClaw 执行节点：未安装"
    return 0
  fi
  say "OpenClaw 执行节点：已安装 · $(svc_state "$UNIT")"
  say "  Gateway：$(env_get "$ENVF" P_GATEWAY_HOST "-"):$(env_get "$ENVF" P_GATEWAY_PORT 443)（$(env_get "$ENVF" P_GATEWAY_TLS tls)）"
  say "  显示名：$(env_get "$ENVF" P_DISPLAY_NAME "")"
  case "$(env_get "$ENVF" P_SESSION_HOST on)" in
    off|0|false|no) say "  会话托管：关闭（仅命令执行）" ;;
    *) say "  会话托管：开启" ;;
  esac
  say "  Token：$( [ -n "$(env_get "$ENVF" P_GATEWAY_TOKEN "")" ] && echo 已配置 || echo 未配置 )"
  use_node_path
  [ -x "$OC_BIN" ] && say "  CLI：$("$OC_BIN" --version 2>/dev/null | tail -1)" || say "  CLI：缺失（$OC_BIN）"
}

case "${1:-}" in
  install)
    shift
    kv_parse "$@"
    need_root
    do_install
    ;;
  apply)
    need_root
    do_apply
    ;;
  start)
    need_root
    do_start
    ;;
  stop)
    need_root
    do_stop
    ;;
  restart)
    need_root
    do_apply
    ;;
  run)
    do_run_node
    ;;
  uninstall)
    need_root
    do_uninstall
    ;;
  status)
    do_status
    ;;
  *)
    die "用法：run.sh install|apply|start|stop|restart|run|uninstall|status"
    ;;
esac
