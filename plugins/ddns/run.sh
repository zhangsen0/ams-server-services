#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=ddns
ENVF=$(env_file "$ID")

require_cfg() {
  local token zone record
  token=$(env_get "$ENVF" P_TOKEN)
  zone=$(env_get "$ENVF" P_ZONE)
  record=$(env_get "$ENVF" P_RECORD)
  [ -n "$token" ] || die "缺少 API Token（面板 → 插件 → DDNS → 参数）"
  [ -n "$zone" ] || die "缺少 Zone ID（面板 → 插件 → DDNS → 参数）"
  [ -n "$record" ] || die "缺少记录名（面板 → 插件 → DDNS → 参数）"
}

# 从 Cloudflare 返回体里取出 success / errors[0].message
cf_ok() { case "$1" in *'"success":true'*) return 0 ;; esac; return 1; }
cf_msg() {
  printf '%s' "$1" | tr ',' '\n' | grep -o '"message":"[^"]*"' | head -n1 | sed 's/"message":"//; s/"$//'
}
# Cloudflare 请求：返回体写到 $CF_BODY，HTTP 码写到 $CF_CODE
cf_call() { # method url [data...]
  local method=$1 url=$2; shift 2
  local resp
  resp=$(curl -sS -m 15 -X "$method" "$url" -H "Authorization: Bearer $TOKEN_CF" \
        -H 'Content-Type: application/json' "$@" -w '\n%{http_code}' 2>&1) \
    || { CF_BODY=$resp; CF_CODE=000; return 0; }
  CF_CODE=${resp##*$'\n'}
  CF_BODY=${resp%$'\n'*}
}

# Zone 允许填 Zone ID（32 位 hex）或域名；填域名时用 API 换成 ID
resolve_zone() {
  local z=$1 out id
  case "$z" in
    *[!0-9a-fA-F]*|"") ;;                                  # 含非 hex 字符 -> 当域名
    *) [ "${#z}" -eq 32 ] && { printf '%s' "$z"; return 0; } ;;
  esac
  cf_call GET "https://api.cloudflare.com/client/v4/zones?name=$z"
  if [ "$CF_CODE" = "200" ] && cf_ok "$CF_BODY"; then
    id=$(printf '%s' "$CF_BODY" | tr ',' '\n' | grep -o '"id":"[0-9a-f]*"' | head -n1 | sed 's/"id":"//; s/"//')
  fi
  if [ -z "${id:-}" ]; then
    if [ "$CF_CODE" = "200" ]; then
      die "找不到 zone「$z」：域名拼写错误，或 Token 没有该域名的访问权限"
    fi
    die "查询 zone 失败（HTTP $CF_CODE：$(cf_msg "$CF_BODY")）"
  fi
  printf '%s' "$id"
}

do_tick() {
  local token zone zid record rtype ttl ip last api out id
  is_dry && { say "[dry-run] ddns tick"; return 0; }
  token=$(env_get "$ENVF" P_TOKEN)
  zone=$(env_get "$ENVF" P_ZONE)
  record=$(env_get "$ENVF" P_RECORD)
  rtype=$(env_get "$ENVF" P_TYPE A)
  ttl=$(env_get "$ENVF" P_TTL 120)
  [ -n "$token" ] && [ -n "$zone" ] && [ -n "$record" ] || die "缺少 token/zone/record"
  have curl || die "缺少 curl"
  case "$record" in *.*) ;; *) die "记录名要写完整域名，例如 home.example.com" ;; esac

  if [ "$rtype" = "AAAA" ]; then
    ip=$(ip -6 addr show scope global 2>/dev/null | awk '/inet6/{print $2}' | cut -d/ -f1 | grep -v '^fe80' | head -n1)
  else
    ip=$(public_ip)
  fi
  [ -n "$ip" ] || die "获取公网 IP 失败"

  TOKEN_CF=$token
  zid=$(resolve_zone "$zone") || exit 1
  [ -n "$zid" ] || die "Zone 解析失败"

  last=$(env_get "$ENVF" P_LASTIP)
  if [ "$ip" = "$last" ]; then say "IP 未变化：$ip"; return 0; fi

  api="https://api.cloudflare.com/client/v4/zones/$zid/dns_records"
  cf_call GET "$api?type=$rtype&name=$record"
  if [ "$CF_CODE" != "200" ] || ! cf_ok "$CF_BODY"; then
    die "查询 DNS 记录失败（HTTP $CF_CODE：$(cf_msg "$CF_BODY")）"
  fi
  out=$CF_BODY
  id=$(printf '%s' "$out" | tr ',' '\n' | grep '"id"' | head -n1 | sed 's/.*"id":"\([^"]*\)".*/\1/')
  # 已存在的记录若开着 Cloudflare 代理，多半是隧道/网站入口，改成 proxied:false 会直接打断，
  # 这种情况一律不动，让用户换一个未代理的子域名。
  if [ -n "$id" ] && [ "$id" != "$out" ] && printf '%s' "$out" | grep -q '"proxied":true'; then
    die "记录 $record 当前走 Cloudflare 代理，改写为直连会中断现有服务；请改用未代理的子域名（如 home.example.com）"
  fi
  if [ -n "$id" ] && [ "$id" != "$out" ]; then
    cf_call PUT "$api/$id" --data "{\"type\":\"$rtype\",\"name\":\"$record\",\"content\":\"$ip\",\"ttl\":$ttl,\"proxied\":false}"
    { [ "$CF_CODE" = "200" ] && cf_ok "$CF_BODY"; } || die "更新记录失败（HTTP $CF_CODE：$(cf_msg "$CF_BODY")）"
    say "已更新 $record → $ip"
  else
    cf_call POST "$api" --data "{\"type\":\"$rtype\",\"name\":\"$record\",\"content\":\"$ip\",\"ttl\":$ttl,\"proxied\":false}"
    if [ "$CF_CODE" = "200" ] && cf_ok "$CF_BODY"; then
      say "已创建 $record → $ip"
    else
      # 定时器刚启用时会立刻触发一次，与本函数的首次同步撞车：记录已被另一路创建（HTTP 400 已存在），
      # 此时重新查一次 ID 转为更新，避免误报安装失败。
      cf_call GET "$api?type=$rtype&name=$record"
      id=$(printf '%s' "$CF_BODY" | tr ',' '\n' | grep '"id"' | head -n1 | sed 's/.*"id":"\([^"]*\)".*/\1/')
      if [ "$CF_CODE" = "200" ] && cf_ok "$CF_BODY" && [ -n "$id" ]; then
        cf_call PUT "$api/$id" --data "{\"type\":\"$rtype\",\"name\":\"$record\",\"content\":\"$ip\",\"ttl\":$ttl,\"proxied\":false}"
        { [ "$CF_CODE" = "200" ] && cf_ok "$CF_BODY"; } || die "更新记录失败（HTTP $CF_CODE：$(cf_msg "$CF_BODY")）"
        say "已更新 $record → $ip"
      else
        die "创建记录失败（HTTP $CF_CODE：$(cf_msg "$CF_BODY")）"
      fi
    fi
  fi
  env_save "$ENVF" P_LASTIP "$ip"
}

do_uninstall() { timer_remove ddns; rm -f "$ENVF"; say "ddns 已卸载"; }

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    every=$(kv every 5)
    env_save "$ENVF" P_TOKEN "$(kv token)" P_ZONE "$(kv zone)" P_RECORD "$(kv record)" \
      P_TYPE "$(kv type A)" P_TTL "$(kv ttl 120)" P_EVERY "$every"
    require_cfg
    timer_install ddns "$every" "$DIR/run.sh" tick
    # 子 shell 里跑 tick：Cloudflare 临时失败不会连累安装，定时任务已经就位
    ( do_tick ) || warn "首次同步失败（定时任务已保留，每 ${every} 分钟重试）" ;;
  apply)
    every=$(env_get "$ENVF" P_EVERY 5)
    [ -n "$every" ] || every=5
    require_cfg
    timer_install ddns "$every" "$DIR/run.sh" tick
    ( do_tick ) || warn "首次同步失败（定时任务已保留，每 ${every} 分钟重试）" ;;
  tick) do_tick ;;
  status)
    say "记录：$(env_get "$ENVF" P_RECORD 未配置)（$(env_get "$ENVF" P_TYPE A)）"
    say "上次 IP：$(env_get "$ENVF" P_LASTIP 未知)"
    say "间隔：$(env_get "$ENVF" P_EVERY 5) 分钟" ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|tick|status|uninstall" ;;
esac
