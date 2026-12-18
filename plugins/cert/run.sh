#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=cert
ENVF=$(env_file "$ID")

CERTDIR=/etc/ams/certs

cert_path() { printf '%s/%s.crt' "$CERTDIR" "$1"; }
key_path() { printf '%s/%s.key' "$CERTDIR" "$1"; }

do_apply() {
  local domain days keytype crt key
  domain=$(env_get "$ENVF" P_DOMAIN)
  days=$(env_get "$ENVF" P_DAYS 365)
  keytype=$(env_get "$ENVF" P_KEYTYPE rsa)
  [ -n "$domain" ] || die "缺少域名"
  have openssl || die "缺少 openssl"
  crt=$(cert_path "$domain"); key=$(key_path "$domain")
  if [ -f "$crt" ] && openssl x509 -checkend $((days * 86400 / 2)) -noout -in "$crt" >/dev/null 2>&1; then
    say "证书仍然有效：$crt"
    return 0
  fi
  is_dry && { say "[dry-run] 生成自签证书 $domain"; return 0; }
  mkdir -p "$CERTDIR"; chmod 700 "$CERTDIR"
  local san="DNS:$domain"
  if [ "$keytype" = "ec" ]; then
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout "$key" -out "$crt" -days "$days" \
      -subj "/CN=$domain" -addext "subjectAltName=$san" >/dev/null 2>&1 || true
  else
    openssl req -x509 -newkey rsa:2048 -nodes -keyout "$key" -out "$crt" -days "$days" \
      -subj "/CN=$domain" -addext "subjectAltName=$san" >/dev/null 2>&1 || true
  fi
  if [ ! -s "$crt" ] || [ ! -s "$key" ]; then
    # OpenSSL < 1.1.1（CentOS 7 的 1.0.2）没有 -addext，用临时配置文件写 SAN 重试
    rm -f "$key" "$crt"
    local cfg; cfg=$(mktemp) || die "mktemp 失败"
    {
      printf '[req]\ndistinguished_name=dn\nx509_extensions=v3\nprompt=no\n[dn]\nCN=%s\n[v3]\nsubjectAltName=%s\n' "$domain" "$san"
    } >"$cfg"
    if [ "$keytype" = "ec" ]; then
      openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout "$key" -out "$crt" -days "$days" -config "$cfg" >/dev/null 2>&1 || true
    else
      openssl req -x509 -newkey rsa:2048 -nodes -keyout "$key" -out "$crt" -days "$days" -config "$cfg" >/dev/null 2>&1 || true
    fi
    rm -f "$cfg"
    if [ ! -s "$crt" ] || [ ! -s "$key" ]; then
      rm -f "$key" "$crt"
      die "生成证书失败（openssl 版本可能过旧）"
    fi
  fi
  chmod 600 "$key"; chmod 644 "$crt"
  say "已生成自签证书：$crt（$days 天）"
}

do_uninstall() { timer_remove ams-cert; rm -f "$ENVF"; say "cert 已卸载（证书文件保留在 $CERTDIR）"; }

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_DOMAIN "$(kv domain)" P_DAYS "$(kv days 365)" P_KEYTYPE "$(kv keytype rsa)"
    do_apply
    timer_install ams-cert 1440 "$DIR/run.sh" apply ;;
  apply) do_apply ;;
  status)
    d=$(env_get "$ENVF" P_DOMAIN)
    if [ -n "$d" ] && [ -f "$(cert_path "$d")" ]; then
      openssl x509 -noout -subject -enddate -in "$(cert_path "$d")" 2>/dev/null || true
    else say "尚未生成证书"; fi ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
