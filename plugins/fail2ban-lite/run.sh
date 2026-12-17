#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=fail2ban-lite
ENVF=$(env_file "$ID")

do_run_tick() {
  have python3 || die "需要 python3"
  is_dry && { say "[dry-run] fail2ban-lite tick"; return 0; }
  have iptables || pkg_install iptables || warn "缺少 iptables，封禁将不生效"
  mkdir -p "$STATE"
  python3 "$DIR/tick.py" "$ENVF" "$STATE/fail2ban.json"
}

do_uninstall() {
  timer_remove ams-f2b
  if have python3 && [ -f "$STATE/fail2ban.json" ]; then
    python3 - "$STATE/fail2ban.json" <<'PY' || true
import json,subprocess,sys
try:
    st=json.load(open(sys.argv[1]))
except Exception:
    sys.exit(0)
for ip in st.get("banned",{}):
    for cmd in (["iptables","-D","INPUT","-s",ip,"-j","DROP"],["ip6tables","-D","INPUT","-s",ip,"-j","DROP"]):
        try: subprocess.run(cmd,capture_output=True,timeout=5)
        except Exception: pass
PY
  fi
  rm -f "$ENVF" "$STATE/fail2ban.json"
  say "fail2ban-lite 已卸载并解封全部 IP"
}

case "${1:-}" in
  install)
    shift; kv_parse "$@"; need_root
    env_save "$ENVF" P_MAX "$(kv max 5)" P_WINDOW "$(kv window 10)" P_BANTIME "$(kv bantime 60)"
    do_run_tick || true
    timer_install ams-f2b 1 "$DIR/run.sh" tick ;;
  apply) timer_install ams-f2b 1 "$DIR/run.sh" tick ;;
  tick) do_run_tick ;;
  status)
    say "阈值：$(env_get "$ENVF" P_MAX 5) 次 / $(env_get "$ENVF" P_WINDOW 10) 分钟，封禁 $(env_get "$ENVF" P_BANTIME 60) 分钟"
    [ -f "$STATE/fail2ban.json" ] && python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print('当前封禁：',len(d.get('banned',{})),'个')" "$STATE/fail2ban.json" 2>/dev/null || true ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|tick|status|uninstall" ;;
esac
