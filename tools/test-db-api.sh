#!/usr/bin/env bash
# db 插件 API 端到端测试（不连真数据库，用 tools/mock-mysql.py）
set -uo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD
TMP=$(mktemp -d)
export AMS_CONF_DIR=$TMP
export AMS_LOG_DIR=$TMP/log
export AMS_MYSQL_CLIENT=$ROOT/tools/mock-mysql.py
export AMS_MYSQLDUMP=$ROOT/tools/mock-mysql.py
export MOCK_DB_STATE=$TMP/state.json
mkdir -p "$TMP/plugins" "$TMP/log"
printf "P_MODE='remote'\nP_HOST='127.0.0.1'\nP_PORT='3306'\nP_USER='root'\nP_PASSWORD='secret'\nP_ALLOW_SQL='0'\n" > "$TMP/plugins/db.env"
chmod 600 "$TMP/plugins/db.env"
API="python3 plugins/db/api.py"
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf '  \033[32mok\033[0m   %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m %s\n      %s\n' "$1" "${2:-}"; }
check() { if printf '%s' "$2" | grep -q -- "$3"; then ok "$1"; else bad "$1" "期望含：$3；实际：$(printf '%s' "$2" | head -c 300)"; fi; }
reject() { if printf '%s' "$2" | grep -q '"error"'; then ok "$1"; else bad "$1" "期望 error；实际：$(printf '%s' "$2" | head -c 300)"; fi; }

ep() { printf '%s' "${2:-{\}}" | timeout 40 $API "$1" 2>&1; }

echo "== 只读端点"
r=$(ep status); check "status 已连接" "$r" '"connected": true'
check "status 版本" "$r" '10.11.6-MariaDB'
check "status 连接数" "$r" '"threads": 3'
check "status 最大连接" "$r" '"max_connections": 151'
r=$(ep test); check "test 返回耗时" "$r" '"ms"'
r=$(ep dbs); check "dbs 列表" "$r" '"blog"'
check "dbs 表数" "$r" '"tables": 3'
check "dbs 总量" "$r" '"total": 2'
r=$(ep tables '{"db":"blog"}'); check "tables 列表" "$r" '"wp_posts"'
check "tables 注释" "$r" '"comment": "配置"'
r=$(ep users); check "users 列表" "$r" '"unix_socket"'

echo "== 新建 / 删除库"
r=$(ep db_create '{"name":"demo","charset":"utf8mb4"}'); check "db_create" "$r" '"ok": true'
r=$(ep dbs); check "新库出现在列表" "$r" '"demo"'
r=$(ep db_create '{"name":"bad name"}'); reject "库名带空格被拒" "$r"
r=$(ep db_create '{"name":"mysql"}'); reject "系统库名被拒" "$r"
r=$(ep db_create '{"name":"demo2","charset":"cp1252"}'); reject "非法字符集被拒" "$r"
r=$(ep db_drop '{"name":"demo","confirm":"nope"}'); reject "删库缺确认被拒" "$r"
r=$(ep db_drop '{"name":"demo","confirm":"demo"}'); check "删库成功" "$r" '"dropped": "demo"'
r=$(ep db_drop '{"name":"information_schema","confirm":"information_schema"}'); reject "系统库不许删" "$r"
r=$(ep dbs); if printf '%s' "$r" | grep -q '"demo"'; then bad "删库后仍可见"; else ok "删库后不可见"; fi

echo "== 用户"
r=$(ep user_create '{"user":"app","host":"%","password":"Passw0rd1","db":"blog","priv":"read"}')
check "建用户" "$r" '"ok": true'
r=$(ep users); check "新用户可见" "$r" '"app"'
r=$(ep user_create '{"user":"app2","password":"123"}'); reject "弱密码被拒" "$r"
r=$(ep user_create '{"user":"app2","password":"Passw0rd1","host":"a b"}'); reject "非法主机被拒" "$r"
r=$(ep user_create '{"user":"app3","password":"Passw0rd1","priv":"root"}'); reject "非法权限级别被拒" "$r"
r=$(ep user_drop '{"user":"app","host":"%","confirm":"x"}'); reject "删用户缺确认被拒" "$r"
r=$(ep user_drop '{"user":"app","host":"%","confirm":"DELETE"}'); check "删用户" "$r" '"dropped"'
r=$(ep user_drop '{"user":"root","host":"localhost","confirm":"DELETE"}'); reject "root 不许删" "$r"

echo "== SQL"
r=$(ep sql '{"sql":"select 1"}'); reject "SQL 默认关闭" "$r"
printf "P_MODE='remote'\nP_HOST='127.0.0.1'\nP_PORT='3306'\nP_USER='root'\nP_PASSWORD='secret'\nP_ALLOW_SQL='1'\n" > "$TMP/plugins/db.env"
chmod 600 "$TMP/plugins/db.env"
r=$(ep sql '{"sql":"select 1"}'); check "开启后可执行" "$r" '"columns"'
check "结果列名" "$r" '"n"'
r=$(ep sql '{"sql":"select 1; drop table t"}'); reject "多语句被拒" "$r"
r=$(ep sql "{\"sql\":\"insert into t values('a;b')\"}"); check "字符串里的分号不算多语句" "$r" '"columns"'
r=$(ep sql '{"sql":""}'); reject "空 SQL 被拒" "$r"

echo "== 导入导出"
r=$(ep dump '{"db":"blog"}'); check "dump 成功" "$r" '"ok": true'
p=$(printf '%s' "$r" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("path",""))' 2>/dev/null)
if [ -n "$p" ] && [ -f "$p" ]; then ok "dump 文件存在"; else bad "dump 文件缺失" "$p"; fi
if [ -n "$p" ] && gzip -t "$p" 2>/dev/null; then ok "dump 是合法 gzip"; else bad "dump 不是 gzip"; fi
if [ -n "$p" ] && [ "$(stat -c %a "$p")" = "600" ]; then ok "dump 权限 600"; else bad "dump 权限不对" "$(stat -c %a "$p" 2>/dev/null)"; fi
r=$(ep import '{"db":"blog","path":"/nonexistent.sql"}'); reject "导入不存在的文件被拒" "$r"
printf 'CREATE TABLE x(id int);\n' > "$TMP/t.sql"
r=$(ep import '{"db":"blog","path":"'$TMP'/t.sql"}'); check "导入 .sql" "$r" '"ok": true'
gzip -c "$TMP/t.sql" > "$TMP/t.sql.gz"
r=$(ep import '{"db":"blog","path":"'$TMP'/t.sql.gz"}'); check "导入 .sql.gz" "$r" '"ok": true'

echo "== 连接失败要优雅"
printf '{"deny": true}' > "$MOCK_DB_STATE"
r=$(ep status); check "拒绝访问时 status ok:false" "$r" '"ok": false'
check "拒绝访问有 error" "$r" '"error"'
r=$(ep dbs); reject "拒绝访问 dbs 报错" "$r"
r=$(ep test); reject "拒绝访问 test 报错" "$r"

echo "== 已弃用/未知端点"
r=$(printf '{}' | $API nope 2>&1); reject "未知端点报错" "$r"
r=$(printf '{}' | $API 2>&1); check "无参列出端点" "$r" '"endpoints"'

echo
echo "通过 $PASS，失败 $FAIL"
rm -rf "$TMP"
[ "$FAIL" -eq 0 ]
