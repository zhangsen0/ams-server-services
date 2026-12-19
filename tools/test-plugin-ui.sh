#!/usr/bin/env bash
# 插件自带 UI 端到端：/plugin-ui 静态路由、iframe 头、/api/csrf、/api/plugin/api 大请求体
# 全部断言，失败退出码 1。不碰真实系统：面板跑在临时前缀 + 临时 HOME 下。
set -uo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"; PORT=18998; PASS="p12345678"; PID=""
cleanup(){ [[ -n "$PID" ]] && kill "$PID" 2>/dev/null; rm -rf "$TMP"; }
trap cleanup EXIT
PASS_N=0; FAIL_N=0
ck(){ if [[ "$2" == "$3" ]]; then echo "ok   $1"; PASS_N=$((PASS_N+1));
      else echo "FAIL $1: got=[$2] want=[$3]"; FAIL_N=$((FAIL_N+1)); fi; }
ckm(){ if [[ "$2" == *"$3"* ]]; then echo "ok   $1"; PASS_N=$((PASS_N+1));
      else echo "FAIL $1: got=[${2:0:120}] want~[$3]"; FAIL_N=$((FAIL_N+1)); fi; }
finish(){ echo "---- 结果：$PASS_N 通过 / $FAIL_N 失败 ----"; [[ $FAIL_N -eq 0 ]]; }

mkdir -p "$TMP/home" "$TMP/conf/plugins" "$TMP/log" "$TMP/prefix"
cp -a "$SRC/plugins" "$TMP/prefix/plugins"; cp -a "$SRC/panel" "$TMP/prefix/panel"
cp -a "$SRC/VERSION" "$TMP/prefix/VERSION"; cp -a "$SRC/lib" "$TMP/prefix/lib"; cp -a "$SRC/bin" "$TMP/prefix/bin"
chmod -R 0755 "$TMP/prefix/bin"
printf "P_ROOT='/tmp'\n" > "$TMP/conf/plugins/file.env"
printf "P_INSTALL_CRON='1'\n" > "$TMP/conf/plugins/cron.env"
printf "P_INTERVAL='5'\n" > "$TMP/conf/plugins/monitor.env"
# docker 插件故意指向不存在的 socket：验证后端能被面板调起来，且绝不碰真实 daemon
printf "P_HOST='unix:///tmp/nosuch-docker-test.sock'\nP_ALLOW_EXEC='0'\n" > "$TMP/conf/plugins/docker.env"
SALT="$(date +%s | sha256sum | cut -c1-16)"
HASH="sha256\$${SALT}\$$(printf '%s%s' "$SALT" "$PASS" | sha256sum | cut -d' ' -f1)"
cat > "$TMP/panel.env" <<EOF
PANEL_BIND=127.0.0.1
PANEL_PORT=$PORT
PANEL_USER=admin
PANEL_PASS_HASH='$HASH'
SESSION_SECRET=e2e-secret-0123456789abcdef
SUB_TOKEN=tok
AMS_DRY_RUN=1
AMS_HOME=$TMP/home
AMS_CONF=$TMP/conf/nodes.env
AMS_SOURCES_ENV=$TMP/sources.env
AMS_PLUGIN_ENV_DIR=$TMP/conf/plugins
ET_ENV=$TMP/conf/easytier.env
EOF
AMS_PREFIX="$TMP/prefix" AMS_PANEL_ENV="$TMP/panel.env" python3 "$SRC/panel/panel.py" >"$TMP/panel.log" 2>&1 &
PID=$!
BASE="http://127.0.0.1:$PORT"
for _ in $(seq 1 60); do curl -s -m 1 -o /dev/null "$BASE/login" && break; sleep .25; done
JAR="$TMP/c"
CODE=$(curl -s -m 5 -c "$JAR" -o /dev/null -w '%{http_code}' -d "password=$PASS" "$BASE/login")
ck "登录 303" "$CODE" "303"

# ---- 1. panel_tabs 自动补 key / ui_url ----
OUT=$(curl -s -m 8 -b "$JAR" "$BASE/api/plugins" | python3 -c '
import sys,json
d=json.load(sys.stdin); got={p["id"]:p for p in d["items"]}
bad=[]
for pid in ("file","cron","monitor","docker"):
    p=got.get(pid)
    if not p: bad.append("%s missing"%pid); continue
    if not p.get("installed"): bad.append("%s not installed"%pid); continue
    uis=[t for t in (p.get("panel_tabs") or []) if t.get("ui_url")]
    if not uis: bad.append("%s no ui_url"%pid); continue
    t=uis[0]
    if t["ui_url"] != "/plugin-ui/%s/ui/index.html"%pid: bad.append("%s bad url %s"%(pid,t["ui_url"]))
    if t.get("key") != "u-%s-%s"%(pid,t["id"]): bad.append("%s bad key %s"%(pid,t.get("key")))
print("OK" if not bad else "; ".join(bad))')
ck "四个插件 panel_tabs 带 key/ui_url" "$OUT" "OK"

# ---- 2. UI 入口 200 + SAMEORIGIN + CSP ----
for p in file cron monitor docker; do
  hd="$TMP/h-$p"; curl -s -m 8 -b "$JAR" -D "$hd" -o "$TMP/b-$p" "$BASE/plugin-ui/$p/ui/index.html"
  ck "$p UI 200" "$(head -1 "$hd" | awk '{print $2}')" "200"
  ck "$p X-Frame-Options" "$(grep -i '^x-frame-options:' "$hd" | tr -d '\r' | awk '{print $2}')" "SAMEORIGIN"
  ckm "$p CSP frame-ancestors" "$(grep -i '^content-security-policy:' "$hd" | tr -d '\r')" "frame-ancestors 'self'"
  ckm "$p UI 非空" "$(wc -c < "$TMP/b-$p")" ""
  [[ -s "$TMP/b-$p" ]] || ck "$p UI 有内容" "empty" "nonempty"
done

# ---- 3. 静态资源（含 _shared 下划线 id） ----
for f in file/ui/app.js file/ui/style.css cron/ui/app.js monitor/ui/app.js \
         docker/ui/app.js docker/ui/style.css _shared/ui/ams.js _shared/ui/ams.css; do
  read -r code ctype <<<"$(curl -s -m 8 -b "$JAR" -o /dev/null -w '%{http_code} %{content_type}' "$BASE/plugin-ui/$f")"
  ck "$f 200" "$code" "200"
  ckm "$f content-type" "$ctype" "$( [[ "$f" == *.css ]] && echo text/css || echo javascript )"
done

CSRF0=$(curl -s -m 5 -b "$JAR" "$BASE/api/csrf" | python3 -c 'import sys,json;print(json.load(sys.stdin)["csrf"])' 2>/dev/null)

# ---- 3b. docker 后端可被调用（连不上假 socket 时返回结构化错误） ----
OUT=$(curl -s -m 20 -b "$JAR" -H "X-CSRF: $CSRF0" -H 'Content-Type: application/json' \
  -d '{"id":"docker","ep":"version","payload":{}}' "$BASE/api/plugin/api")
ckm "docker version 走 python 后端" "$OUT" 'socket 不存在'

# ---- 4. 安全边界 ----
ck "未登录 401" "$(curl -s -m 5 -o /dev/null -w '%{http_code}' "$BASE/plugin-ui/file/ui/index.html")" "401"
ck "路径穿越 404" "$(curl -s -m 5 -b "$JAR" -o /dev/null -w '%{http_code}' "$BASE/plugin-ui/file/../../panel/panel.py")" "404"
ck "非白名单扩展名 404" "$(curl -s -m 5 -b "$JAR" -o /dev/null -w '%{http_code}' "$BASE/plugin-ui/file/api.py")" "404"
ck "未知插件 404" "$(curl -s -m 5 -b "$JAR" -o /dev/null -w '%{http_code}' "$BASE/plugin-ui/nosuch/ui/index.html")" "404"

# ---- 5. CSRF + plugin api ----
CSRF=$(curl -s -m 5 -b "$JAR" "$BASE/api/csrf" | python3 -c 'import sys,json;print(json.load(sys.stdin)["csrf"])' 2>/dev/null)
ck "csrf 长度 24" "${#CSRF}" "24"
BODY=$(curl -s -m 10 -b "$JAR" -H "X-CSRF: $CSRF" -H 'Content-Type: application/json' \
  -d '{"id":"file","ep":"list","payload":{"path":"/tmp"}}' "$BASE/api/plugin/api")
ckm "plugin api list 返回 items" "$BODY" '"items"'
CODE=$(curl -s -m 10 -b "$JAR" -H 'Content-Type: application/json' \
  -d '{"id":"file","ep":"list","payload":{"path":"/tmp"}}' -o /dev/null -w '%{http_code}' "$BASE/api/plugin/api")
ck "缺 X-CSRF 被拒" "$CODE" "403"
CODE=$(curl -s -m 10 -b "$JAR" -H "X-CSRF: $CSRF" -H 'Content-Type: application/json' \
  -d '{"id":"nosuch","ep":"list","payload":{}}' -o /dev/null -w '%{http_code}' "$BASE/api/plugin/api")
ck "未知插件接口 400" "$CODE" "400"

# ---- 6. 大请求体（300KB，超过普通路由 64KB 上限） ----
python3 - "$TMP/big.json" "$TMP/big.txt" <<'PY'
import json,sys
json.dump({"id":"file","ep":"write","payload":{"path":sys.argv[2],"text":"x"*(300*1024)}}, open(sys.argv[1],"w"))
PY
OUT=$(curl -s -m 20 -b "$JAR" -H "X-CSRF: $CSRF" -H 'Content-Type: application/json' \
  --data-binary "@$TMP/big.json" "$BASE/api/plugin/api")
ckm "300KB 写入成功" "$OUT" '"size": 307200'
ck "落盘大小一致" "$(wc -c < "$TMP/big.txt")" "307200"
# 普通路由仍守 64KB
CODE=$(python3 - "$TMP/mid.json" <<'PY'
import json,sys
json.dump({"name":"bbr","action":"start","pad":"x"*(80*1024)}, open(sys.argv[1],"w"))
PY
curl -s -m 10 -b "$JAR" -H "X-CSRF: $CSRF" -H 'Content-Type: application/json' \
  --data-binary "@$TMP/mid.json" -o /dev/null -w '%{http_code}' "$BASE/api/plugin")
ck "普通路由 80KB 被拒（413）" "$CODE" "413"

finish && exit 0
echo "== 面板日志尾部 =="; tail -5 "$TMP/panel.log"; exit 1
