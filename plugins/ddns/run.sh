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

do_tick() {
  local token zone record rtype ttl ip last api out id
  is_dry && { say "[dry-run] ddns tick"; return 0; }
  token=$(env_get "$ENVF" P_TOKEN)
  zone=$(env_get "$ENVF" P_ZONE)
  record=$(env_get "$ENVF" P_RECORD)
  rtype=$(env_get "$ENVF" P_TYPE A)
  ttl=$(env_get "$ENVF" P_TTL 120)
  [ -n "$token" ] && [ -n "$zone" ] && [ -n "$record" ] || die "缺少 token/zone/record"
  have curl || die "缺少 curl"
  if [ "$rtype" = "AAAA" ]; then
    ip=$(ip -6 addr show scope global 2>/dev/null | awk '/inet6/{print $2}' | cut -d/ -f1 | grep -v '^fe80' | head -n1)
  else
    ip=$(public_ip)
  fi
  [ -n "$ip" ] || die "获取公网 IP 失败"
  last=$(env_get "$ENVF" P_LASTIP)
  if [ "$ip" = "$last" ]; then say "IP 未变化：$ip"; return 0; fi
  api="https://api.cloudflare.com/client/v4/zones/$zone/dns_records"
  out=$(curl -fsS -m 10 "$api?type=$rtype&name=$record" -H "Authorization: Bearer $token") || die "查询 DNS 记录失败"
  id=$(printf '%s' "$out" | tr ',' '\n' | grep '"id"' | head -n1 | sed 's/.*"id":"\([^"]*\)".*/\1/')
  if [ -n "$id" ] && [ "$id" != "$out" ]; then
    curl -fsS -m 10 -X PUT "$api/$id" -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
      --data "{\"type\":\"$rtype\",\"name\":\"$record\",\"content\":\"$ip\",\"ttl\":$ttl,\"proxied\":false}" >/dev/null \
      || die "更新记录失败"
    say "已更新 $record → $ip"
  else
    curl -fsS -m 10 -X POST "$api" -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
      --data "{\"type\":\"$rtype\",\"name\":\"$record\",\"content\":\"$ip\",\"ttl\":$ttl,\"proxied\":false}" >/dev/null \
      || die "创建记录失败"
    say "已创建 $record → $ip"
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
