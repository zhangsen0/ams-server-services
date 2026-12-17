#!/usr/bin/env bash
# 面板接口冒烟：用临时环境拉起本地面板，逐个请求关键接口，任何 5xx 即失败。
# 用途：改 panel.py 后先跑这个，避免「方法被误删」类回归（设置页 500 事故）。
# 用法：bash tools/smoke.sh   （不写系统目录，不动 /opt/ams，不联网）
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
PORT="${SMOKE_PORT:-18997}"
MKPORT=$((PORT + 1))
PASS="smokepass123"
SALT="$(date +%s | sha256sum | cut -c1-16)"
HASH="sha256\$${SALT}\$$(printf '%s%s' "$SALT" "$PASS" | sha256sum | cut -d' ' -f1)"
PID=""
MKPID=""

cleanup() {
    [[ -n "$PID" ]] && kill "$PID" 2>/dev/null || true
    [[ -n "$MKPID" ]] && kill "$MKPID" 2>/dev/null || true
    rm -rf "$TMP"
}
trap cleanup EXIT

mkdir -p "$TMP/home" "$TMP/conf" "$TMP/log" "$TMP/prefix" "$TMP/conf/plugins"
cp -a "$SRC/plugins" "$TMP/prefix/plugins"
cp -a "$SRC/VERSION" "$TMP/prefix/VERSION"
printf "AMS_PROTOCOLS=''\nAMS_PORTS=''\n" > "$TMP/conf/nodes.env"

# ---- 插件市场：本地静态站 + 一条故意写错 sha256 的条目（用于校验失败用例）
bash "$SRC/tools/gen-market.sh" >/dev/null
cp -a "$SRC/market" "$TMP/market"
python3 - "$TMP/market/index.json" <<'PY'
import json, sys
p = sys.argv[1]
d = json.load(open(p, encoding="utf-8"))
src = next(x for x in d["plugins"] if x["id"] == "bbr")
evil = dict(src)
evil.update({"id": "evil", "name": "篡改包", "sha256": "0" * 64})
d["plugins"].append(evil)
json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False)
PY
( cd "$TMP/market" && exec python3 -m http.server "$MKPORT" --bind 127.0.0.1 >/dev/null 2>&1 ) &
MKPID=$!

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
AMS_PLUGIN_ENV_DIR=$TMP/conf/plugins
PLUGIN_INDEX_URLS=http://127.0.0.1:$MKPORT/index.json
EOF

AMS_PREFIX="$TMP/prefix" AMS_PANEL_ENV="$TMP/panel.env" python3 "$SRC/panel/panel.py" > "$TMP/panel.log" 2>&1 &
PID=$!
BASE="http://127.0.0.1:$PORT"
for _ in $(seq 1 60); do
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
            /api/relay/config /api/relay/health "/api/plugin/logs?id=argo&i=0&lines=2" \
            /api/market "/api/plugin/settings?id=cf-tunnel"; do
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

# ---- 插件：capabilities / requires 强校验 / settings 读写 ----
post_api() { # path json -> http code, body in $TMP/body
    curl -s -m 15 -b "$JAR" -o "$TMP/body" -w '%{http_code}' -X POST "$BASE$1" \
        -H "Content-Type: application/json" -H "X-CSRF: $csrf" -d "$2"
}
api_get() { curl -s -m 8 -b "$JAR" "$BASE$1"; }

caps_n=$(api_get /api/plugins | json "[len(p.get('capabilities') or []) for p in d['items'] if p['id']=='cf-tunnel'][0]")
[[ "${caps_n:-0}" -ge 3 ]] && echo "ok   cf-tunnel capabilities=$caps_n" || { echo "FAIL cf-tunnel capabilities=$caps_n"; fail=1; }
extra=$(api_get /api/plugins | json "sum(1 for p in d['items'] if not p.get('capabilities'))")
[[ "$extra" == "0" ]] && echo "ok   20 个插件全部声明 capabilities" || { echo "FAIL $extra 个插件缺 capabilities"; fail=1; }
blocked=$(api_get /api/plugins | json "[p.get('blocked','') for p in d['items'] if p['id']=='argo'][0]")
[[ -n "$blocked" ]] && echo "ok   requires 未满足时 argo 被标记：$blocked" || { echo "FAIL argo 未被 requires 阻塞"; fail=1; }

code=$(post_api /api/plugin/install '{"name":"argo","values":{}}')
if [[ "$code" == "400" ]] && grep -q "需要先安装" "$TMP/body"; then
    echo "ok   安装 argo 缺依赖被拒（400）"
else
    echo "FAIL 安装 argo 未按依赖拒绝（$code）$(head -c 160 "$TMP/body")"; fail=1
fi
code=$(post_api /api/plugin/install '{"name":"nope","values":{}}')
[[ "$code" == "400" ]] && echo "ok   未知插件安装被拒（400）" || { echo "FAIL 未知插件未拒（$code）"; fail=1; }

# settings：先伪造一个已安装的 bbr（env 文件即 probe 依据）
printf "P_CONG='bbr'\nP_QDISC='fq'\nP_RMEM='16777216'\n" > "$TMP/conf/plugins/bbr.env"
chmod 600 "$TMP/conf/plugins/bbr.env"
psk=$(api_get "/api/plugin/settings?id=bbr" | json "','.join(f['key'] for f in d['form'])+'|'+str(d['values']['cong'])")
[[ "$psk" == "cong,qdisc,rmem|bbr" ]] && echo "ok   settings 读取 schema + 值" || { echo "FAIL settings 读取：$psk"; fail=1; }
code=$(post_api /api/plugin/settings '{"name":"bbr","values":{"cong":"cubic","qdisc":"fq_codel","rmem":8388608}}')
if [[ "$code" == "200" ]] && grep -Eq "P_CONG=?['\"]?cubic" "$TMP/conf/plugins/bbr.env" \
   && grep -Eq "P_RMEM=?['\"]?8388608" "$TMP/conf/plugins/bbr.env"; then
    echo "ok   settings 写入并触发 reload（dry-run）"
else
    echo "FAIL settings 写入（$code）$(head -c 160 "$TMP/body")"; fail=1
fi
[[ "$(stat -c '%a' "$TMP/conf/plugins/bbr.env")" == "600" ]] && echo "ok   插件 env 权限 600" || { echo "FAIL 插件 env 权限 $(stat -c '%a' "$TMP/conf/plugins/bbr.env")"; fail=1; }
code=$(post_api /api/plugin/settings '{"name":"bbr","values":{"cong":"nope"}}')
[[ "$code" == "400" ]] && echo "ok   非法 settings 取值被拒（400）" || { echo "FAIL 非法取值未拒（$code）"; fail=1; }
code=$(post_api /api/plugin/settings '{"name":"nodes","values":{}}')
[[ "$code" == "400" ]] && echo "ok   无 settings 声明的插件被拒（400）" || { echo "FAIL 无 settings 未拒（$code）"; fail=1; }

# ---- 插件市场：索引 + sha256 校验 + 安装 ----
mk_count=$(api_get /api/market | json "len(d['items'])")
[[ "${mk_count:-0}" -ge 20 ]] && echo "ok   市场索引条目 $mk_count" || { echo "FAIL 市场条目 $mk_count"; fail=1; }
mk_err=$(api_get /api/market | json "len(d.get('errors') or [])")
[[ "$mk_err" == "0" ]] && echo "ok   市场索引无错误" || { echo "FAIL 市场索引错误 $mk_err"; fail=1; }
mk_caps=$(api_get /api/market | json "len([m for m in d['items'] if m['id']=='cf-tunnel'][0]['capabilities'])")
[[ "${mk_caps:-0}" -ge 3 ]] && echo "ok   市场条目带 capabilities" || { echo "FAIL 市场条目缺 capabilities"; fail=1; }

rm -rf "$TMP/prefix/plugins/bbr"
code=$(post_api /api/market/install '{"name":"bbr"}')
if [[ "$code" == "200" ]] && [[ -f "$TMP/prefix/plugins/bbr/plugin.json" ]]; then
    echo "ok   市场安装成功（下载 + sha256 + 解包）"
else
    echo "FAIL 市场安装（$code）$(head -c 160 "$TMP/body")"; fail=1
fi
code=$(post_api /api/market/install '{"name":"evil"}')
if [[ "$code" == "400" ]] && grep -q "sha256" "$TMP/body"; then
    echo "ok   篡改包 sha256 校验失败被拒（400）"
else
    echo "FAIL 篡改包未被拒（$code）$(head -c 160 "$TMP/body")"; fail=1
fi
code=$(post_api /api/market/install '{"name":"nope"}')
[[ "$code" == "400" ]] && echo "ok   市场未知插件被拒（400）" || { echo "FAIL 市场未知插件未拒（$code）"; fail=1; }

if (( fail )); then
    echo "---- 面板日志 ----"; tail -20 "$TMP/panel.log"
    exit 1
fi
echo "全部通过"
