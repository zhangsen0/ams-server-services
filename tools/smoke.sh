#!/usr/bin/env bash
# 面板接口冒烟：用临时环境拉起本地面板，逐个请求关键接口，任何 5xx 即失败。
# 用途：改 panel.py 后先跑这个，避免「方法被误删」类回归（设置页 500 事故）。
# 用法：bash tools/smoke.sh   （不写系统目录，不动 /opt/ams，不联网）
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
PORT="${SMOKE_PORT:-18997}"
PASS="smokepass123"
SALT="$(date +%s | sha256sum | cut -c1-16)"
HASH="sha256\$${SALT}\$$(printf '%s%s' "$SALT" "$PASS" | sha256sum | cut -d' ' -f1)"
PID=""

cleanup() {
    [[ -n "$PID" ]] && kill "$PID" 2>/dev/null || true
    rm -rf "$TMP"
}
trap cleanup EXIT

mkdir -p "$TMP/home" "$TMP/conf"
printf "AMS_PROTOCOLS=''\nAMS_PORTS=''\n" > "$TMP/conf/nodes.env"
cat > "$TMP/panel.env" <<EOF
PANEL_BIND=127.0.0.1
PANEL_PORT=$PORT
PANEL_USER=admin
PANEL_PASS_HASH='$HASH'
SESSION_SECRET=smoke-secret-0123456789abcdef
SUB_TOKEN=smoketoken
AMS_DRY_RUN=1
AMS_HOME=$TMP/home
AMS_CONF=$TMP/conf/nodes.env
AMS_SOURCES_ENV=$TMP/sources.env
EOF

AMS_PANEL_ENV="$TMP/panel.env" python3 "$SRC/panel/panel.py" > "$TMP/panel.log" 2>&1 &
PID=$!
BASE="http://127.0.0.1:$PORT"
for _ in $(seq 1 40); do
    curl -s -m 1 -o /dev/null "$BASE/login" && break
    sleep 0.25
done

JAR="$TMP/cookies"
code=$(curl -s -m 5 -c "$JAR" -o /dev/null -w '%{http_code}' -d "password=$PASS" "$BASE/login")
[[ "$code" == "303" ]] || { echo "登录失败（$code）"; exit 1; }

fail=0
check() {
    local path="$1" want="${2:-200}" got
    got=$(curl -s -m 8 -b "$JAR" -o "$TMP/body" -w '%{http_code}' "$BASE$path")
    if [[ "$got" != "$want" ]]; then
        echo "FAIL $path 期望 $want 实际 $got：$(head -c 120 "$TMP/body")"
        fail=1
    else
        echo "ok   $path ($got)"
    fi
}

for path in /api/status /api/settings /api/sources /api/services /api/plugins /api/nodes \
            "/api/logs?name=panel&lines=2" /api/job /api/relay /api/relay/detail \
            /api/relay/config /api/relay/health "/api/plugin/logs?id=argo&i=0&lines=2"; do
    check "$path"
done
check "/api/logs?name=nope" 400
check "/api/plugin/logs?id=nope" 400

# ---- 内核源：读写配置 + 非法输入拒绝 ----
json() { python3 -c "import json,sys;d=json.load(sys.stdin);print($1)" 2>/dev/null || echo ERR; }

src_json=$(curl -s -m 8 -b "$JAR" "$BASE/api/settings" | json "len(d.get('sources',{}).get('items',[]))")
[[ "$src_json" == "3" ]] && echo "ok   settings.sources.items=3" || { echo "FAIL settings.sources.items=$src_json"; fail=1; }
src_form=$(curl -s -m 8 -b "$JAR" "$BASE/api/sources" | json "','.join(f['key'] for f in d.get('form',[]))+('|'+str('show_if' in d['form'][1]))")
[[ "$src_form" == "default,custom,offline|True" ]] && echo "ok   内核源表单 schema + show_if 级联" || { echo "FAIL 内核源表单 schema：$src_form"; fail=1; }

csrf=$(curl -s -m 8 -b "$JAR" "$BASE/" | grep -o 'const CSRF="[^"]*"' | cut -d'"' -f2)
post_src() { # json -> http code, body in $TMP/body
    curl -s -m 8 -b "$JAR" -o "$TMP/body" -w '%{http_code}' -X POST "$BASE/api/sources" \
        -H "Content-Type: application/json" -H "X-CSRF: $csrf" -d "$1"
}

code=$(post_src '{"default":"custom","custom":"https://example.com/c2"}')
if [[ "$code" == "200" ]] && grep -q "AMS_SOURCE_CUSTOM_BASE='https://example.com/c2'" "$TMP/sources.env"; then
    echo "ok   POST /api/sources 写入"
else
    echo "FAIL POST /api/sources 写入（$code）$(head -c 120 "$TMP/body")"; fail=1
fi
[[ "$(stat -c '%a' "$TMP/sources.env")" == "600" ]] && echo "ok   sources.env 权限 600" || { echo "FAIL sources.env 权限 $(stat -c '%a' "$TMP/sources.env")"; fail=1; }

grep -q "AMS_SOURCE_TOKEN" "$TMP/sources.env" && { echo "FAIL 仍写入 token"; fail=1; } || echo "ok   不写 token（仅公开仓库）"

code=$(post_src '{"default":"nope"}')
[[ "$code" == "400" ]] && echo "ok   非法默认源被拒（400）" || { echo "FAIL 非法默认源未拒（$code）"; fail=1; }
code=$(post_src '{"default":"self"}')
[[ "$code" == "400" ]] && echo "ok   已删除的 self 源被拒（400）" || { echo "FAIL self 源未拒（$code）"; fail=1; }
code=$(post_src '{"custom":"ftp://x/y"}')
[[ "$code" == "400" ]] && echo "ok   非法地址被拒（400）" || { echo "FAIL 非法地址未拒（$code）"; fail=1; }
code=$(post_src '{"custom":"https://x/y'"'"'; rm -rf /"}')
[[ "$code" == "400" ]] && echo "ok   含引号命令注入被拒（400）" || { echo "FAIL 注入未拒（$code）"; fail=1; }
code=$(post_src '{"token":"ghp_x"}')
[[ "$code" == "400" ]] && echo "ok   未知字段 token 被拒（400）" || { echo "FAIL 未知字段未拒（$code）"; fail=1; }

if (( fail )); then
    echo "---- 面板日志 ----"; tail -20 "$TMP/panel.log"
    exit 1
fi
echo "全部通过"
