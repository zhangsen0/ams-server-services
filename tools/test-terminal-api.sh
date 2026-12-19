#!/usr/bin/env bash
# terminal 插件 API 测试：真 pty + 真 bash，但 socket / 配置全在临时目录，跑完清理进程。
set -uo pipefail
cd "$(dirname "$0")/.."
TMP=$(mktemp -d)
export AMS_CONF_DIR=$TMP/conf
export AMS_LOG_DIR=$TMP/log
export AMS_TERM_SOCKET=$TMP/term.sock
mkdir -p "$AMS_CONF_DIR/plugins" "$AMS_LOG_DIR"
ENVF="$AMS_CONF_DIR/plugins/terminal.env"
printf "P_ENABLED='0'\nP_SOCKET='%s'\nP_MAX_SESSIONS='3'\nP_IDLE='1800'\nP_SHELL='/bin/bash'\n" \
    "$AMS_TERM_SOCKET" > "$ENVF"
chmod 600 "$ENVF"

PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf '  \033[32mok\033[0m   %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m %s\n      %s\n' "$1" "${2:-}"; }
check()  { if printf '%s' "$2" | grep -q -- "$3"; then ok "$1"; else bad "$1" "期望含：$3；实际：$(printf '%s' "$2" | head -c 240)"; fi; }
reject() { if printf '%s' "$2" | grep -q '"error"'; then ok "$1"; else bad "$1" "期望 error；实际：$(printf '%s' "$2" | head -c 240)"; fi; }

cleanup() {
    local pid
    pid=$(cat "$AMS_CONF_DIR/plugins/state/ams-terminal.pid" 2>/dev/null || echo "")
    [ -n "$pid" ] && kill "$pid" 2>/dev/null
    rm -rf "$TMP"
}
trap cleanup EXIT

API="python3 plugins/terminal/api.py"
ep() { printf '%s' "${2:-{\}}" | timeout 40 $API "$1" 2>&1; }

echo "== 默认关闭"
r=$(ep status); check "status enabled=false" "$r" '"enabled": false'
check "status 给出风险提示" "$r" 'root shell'
r=$(ep open); reject "关闭时 open 被拒" "$r"
check "提示怎么开" "$r" '启用终端'

echo "== 启动服务"
sed -i "s/P_ENABLED='0'/P_ENABLED='1'/" "$ENVF"
r=$(ep start); check "start ok" "$r" '"ok": true'
[ -S "$AMS_TERM_SOCKET" ] && ok "unix socket 已创建" || bad "unix socket 已创建"
PERM=$(stat -c '%a' "$AMS_TERM_SOCKET" 2>/dev/null)
[ "$PERM" = "600" ] && ok "socket 权限 600" || bad "socket 权限 600" "实际 $PERM"
PIDF="$AMS_CONF_DIR/plugins/state/ams-terminal.pid"
[ -f "$PIDF" ] && ok "写了 pidfile" || bad "写了 pidfile"

echo "== 会话读写"
python3 - "$API" <<'PY' > "$TMP/out" 2>&1
import json, subprocess, sys, time
API = sys.argv[1].split()
def ep(name, payload=None):
    r = subprocess.run(API + [name], input=json.dumps(payload or {}).encode(),
                       capture_output=True, timeout=40)
    return json.loads(r.stdout.decode() or "{}")
o = ep("open", {"rows": 24, "cols": 80})
sid = o.get("id")
assert sid == 1, o
print("open_ok", sid, o.get("pid"))
print("write", ep("write", {"id": sid, "data": "echo AMS_TERM_OK\n"}).get("ok"))
time.sleep(0.7)
r1 = ep("read", {"id": sid, "off": 0})
data = r1.get("data") or ""
assert "AMS_TERM_OK" in data, repr(data)
print("read_ok", r1.get("off"))
r2 = ep("read", {"id": sid, "off": r1["off"]})
assert (r2.get("data") or "") == "", repr(r2.get("data"))
print("incremental_ok")
print("resize", ep("resize", {"id": sid, "rows": 40, "cols": 120}).get("rows"))
a = ep("open"); b = ep("open"); c = ep("open")
print("limit", c.get("error") or "")
assert "上限" in (c.get("error") or ""), c
print("close", ep("close", {"id": sid}).get("ok"))
print("read_closed", ep("read", {"id": sid, "off": 0}).get("error") or "")
for x in (a, b):
    if x.get("id"):
        ep("close", {"id": x["id"]})
PY
O=$(cat "$TMP/out")
check "前台开出会话 #1" "$O" 'open_ok 1'
check "write 返回 ok" "$O" 'write True'
check "read 拿到真实 bash 输出" "$O" 'read_ok'
check "增量游标不重发" "$O" 'incremental_ok'
check "resize 生效" "$O" 'resize 40'
check "第 4 个会话被拒" "$O" '上限'
check "close ok" "$O" 'close True'
check "关掉的会话读不到" "$O" 'read_closed .*不存在'

echo "== 参数与状态"
r=$(ep open '{"rows":10,"cols":40,"cwd":"/tmp"}'); check "指定 cwd 可开会话" "$r" '"ok": true'
SID=$(printf '%s' "$r" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("id") or 0)')
[ "$SID" != "0" ] && ok "拿到会话 id" || bad "拿到会话 id"
r=$(ep write '{"id":9999,"data":"x"}'); reject "不存在会话写入被拒" "$r"
r=$(ep write "{\"id\":$SID,\"data\":\"$(head -c 9000 /dev/zero | tr '\0' 'x')\"}"); reject "单次输入超长被拒" "$r"
r=$(ep status); check "status 报在线会话数" "$r" '"sessions_total"'
check "status 给出 max_sessions" "$r" '"max_sessions": 3'
ep close "{\"id\":$SID}" >/dev/null

echo "== 停止服务"
r=$(ep stop); check "stop ok" "$r" '"ok": true'
r=$(ep open); check "停服务后 open 会拉起一次" "$r" '"ok": true'
SID2=$(printf '%s' "$r" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("id") or 0)')
[ -n "$SID2" ] && ep close "{\"id\":$SID2}" >/dev/null
ep stop >/dev/null
[ ! -S "$AMS_TERM_SOCKET" ] && ok "socket 已清理" || bad "socket 已清理"

echo "== 未知端点"
r=$(ep nosuch); reject "未知端点报错" "$r"

echo
printf '通过 %d，失败 %d\n' "$PASS" "$FAIL"
if [ "$FAIL" -gt 0 ]; then exit 1; fi
