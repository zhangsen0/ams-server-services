#!/usr/bin/env bash
# php 插件 API 测试：造一棵假 /etc/php 树（AMS_PHP_ROOT 指过去），不装 PHP、不动系统。
set -uo pipefail
cd "$(dirname "$0")/.."
TMP=$(mktemp -d)
export AMS_CONF_DIR=$TMP/conf
export AMS_LOG_DIR=$TMP/log
export AMS_PHP_ROOT=$TMP/php
export AMS_PHP_BIN_DIR=$TMP/bin
mkdir -p "$AMS_CONF_DIR/plugins" "$TMP/log" "$TMP/bin" \
         "$AMS_PHP_ROOT/8.2/fpm/conf.d" "$AMS_PHP_ROOT/8.2/fpm/pool.d" \
         "$AMS_PHP_ROOT/8.3/fpm/conf.d" "$AMS_PHP_ROOT/8.3/fpm/pool.d" \
         "$AMS_PHP_ROOT/8.2/mods-available"
printf "P_ENABLED='1'\n" > "$AMS_CONF_DIR/plugins/php.env"
chmod 600 "$AMS_CONF_DIR/plugins/php.env"
: > "$AMS_PHP_ROOT/8.2/fpm/php.ini"
printf '[www]\nuser = www-data\ngroup = www-data\nlisten = /run/php/php8.2-fpm.sock\npm = dynamic\npm.max_children = 5\npm.start_servers = 2\npm.max_requests = 500\n' \
    > "$AMS_PHP_ROOT/8.2/fpm/pool.d/www.conf"
touch "$AMS_PHP_ROOT/8.2/mods-available/mbstring.ini" "$AMS_PHP_ROOT/8.2/mods-available/redis.ini"
cat > "$TMP/bin/php8.2" <<'EOF'
#!/bin/sh
case "$1" in
  -m) printf '[PHP Modules]\nCore\ncurl\nmbstring\nopcache\n[Zend Modules]\nZend OPcache\n' ;;
  -r) printf 'memory_limit=128M\nupload_max_filesize=2M\npost_max_size=8M\nmax_execution_time=30\nmax_input_time=60\nmax_input_vars=1000\ndisplay_errors=Off\nlog_errors=On\nerror_reporting=E_ALL\ndate.timezone=UTC\nshort_open_tag=Off\nopcache.enable=1\nopcache.memory_consumption=128\nopcache.max_accelerated_files=10000\n' ;;
  -v) echo "PHP 8.2.20 (cli)" ;;
  *) exit 0 ;;
esac
EOF
chmod +x "$TMP/bin/php8.2"
API="python3 plugins/php/api.py"
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf '  \033[32mok\033[0m   %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m %s\n      %s\n' "$1" "${2:-}"; }
check()  { if printf '%s' "$2" | grep -q -- "$3"; then ok "$1"; else bad "$1" "期望含：$3；实际：$(printf '%s' "$2" | head -c 240)"; fi; }
reject() { if printf '%s' "$2" | grep -q '"error"'; then ok "$1"; else bad "$1" "期望 error；实际：$(printf '%s' "$2" | head -c 240)"; fi; }
ep() { printf '%s' "${2:-{\}}" | timeout 40 $API "$1" 2>&1; }

echo "== 版本探测"
r=$(ep status); check "status 两个版本" "$r" '"total": 2'
check "status 识别 8.2" "$r" '"version": "8.2"'
check "status 有 fpm" "$r" '"fpm": true'
check "status 给了 ini 白名单" "$r" 'memory_limit'
check "status 给了扩展白名单" "$r" 'redis'
r=$(ep pools '{"version":"8.2"}'); check "pools 解析 user" "$r" '"user": "www-data"'
check "pools 解析 max_children" "$r" '"max_children": 5'
check "pools 解析 listen" "$r" 'php8.2-fpm.sock'
r=$(ep pools '{"version":"9.9"}'); reject "未知版本被拒" "$r"

echo "== 扩展"
r=$(ep ext_list '{"version":"8.2"}'); check "ext_list 已装" "$r" '"mbstring"'
check "ext_list 可用" "$r" '"redis"'
check "ext_list 未装清单排除已装" "$r" '"allow_install"'
r=$(ep ext_list '{"version":"8.3"}'); check "8.3 无 bin 也不崩" "$r" '"version": "8.3"'
r=$(ep ext_install '{"version":"8.2","ext":"shell_exec"}'); reject "非白名单扩展被拒" "$r"

echo "== ini"
r=$(ep ini_get '{"version":"8.2"}'); check "ini_get 生效值" "$r" '"memory_limit": "128M"'
check "ini_get 尚未有覆盖文件" "$r" '"exists": false'
r=$(ep ini_set '{"version":"8.2","values":{"memory_limit":"256M","date.timezone":"Asia/Shanghai"}}')
check "ini_set 成功" "$r" '"ok": true'
f="$AMS_PHP_ROOT/8.2/fpm/conf.d/99-ams.ini"
if grep -q 'memory_limit = 256M' "$f" 2>/dev/null; then ok "99-ams.ini 写入正确"; else bad "99-ams.ini 内容不对" "$(cat "$f" 2>/dev/null)"; fi
if grep -q 'date.timezone = Asia/Shanghai' "$f" 2>/dev/null; then ok "时区写入正确"; else bad "时区未写入"; fi
r=$(ep ini_get '{"version":"8.2"}'); check "ini_get 读回覆盖" "$r" '"memory_limit": "256M"'
check "ini_get 标记存在" "$r" '"exists": true'
r=$(ep ini_set '{"version":"8.2","values":{"allow_url_include":"On"}}'); reject "非白名单键被拒" "$r"
r=$(ep ini_set '{"version":"8.2","values":{"memory_limit":"256MB"}}'); reject "非法值被拒" "$r"
r=$(ep ini_set '{"version":"8.2","values":{"display_errors":"yes"}}'); reject "开关值必须是 On/Off" "$r"
r=$(ep ini_set '{"version":"8.2","values":{"memory_limit":""}}')
check "清空值允许" "$r" '"ok": true'
if grep -q 'memory_limit' "$f" 2>/dev/null; then bad "清空后仍留在文件里"; else ok "清空后从文件移除"; fi
r=$(ep ini_set '{"version":"8.2","values":{"error_reporting":"E_ALL & ~E_DEPRECATED"}}')
check "带空格的表达式允许" "$r" '"ok": true'

echo "== 服务动作"
r=$(ep fpm_control '{"version":"8.2","action":"destroy"}'); reject "非法 action 被拒" "$r"
r=$(ep logs '{}'); check "logs 无文件也不崩" "$r" '"path"'

echo "== 未安装 PHP 的环境"
export AMS_PHP_ROOT=$TMP/none
r=$(ep status); check "无 PHP 时 total=0" "$r" '"total": 0'
check "无 PHP 时有提示" "$r" '本机没有装 PHP'
python3 -c "import json,sys; d=json.loads(sys.stdin.read()); assert isinstance(d.get('warn'), str)" <<< "$r" && ok "warn 是字符串字段" || bad "warn 字段异常"

echo
echo "通过 $PASS，失败 $FAIL"
rm -rf "$TMP"
[ "$FAIL" -eq 0 ]
