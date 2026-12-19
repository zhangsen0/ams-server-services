#!/usr/bin/env bash
# Redis 插件 API 断言：INFO 解析、SCAN、键操作、配置白名单、确认词、密码不入 argv。
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
API="$ROOT/plugins/redis/api.py"
TMP=$(mktemp -d /tmp/ams-redis.XXXXXX)
export AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" AMS_PREFIX="$ROOT" AMS_STATE_DIR="$TMP/state"
export AMS_REDIS_CLI_BIN="$ROOT/tools/mock-redis-cli.py"
export MOCK_REDIS_ARGV="$TMP/argv.log"
ARGV="$TMP/argv.log"
PASS=0 FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2-}"; }
has()  { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1" "缺 [$3]，实际=[${2:0:300}]" ;; esac; }
hasnt(){ case "$2" in *"$3"*) bad "$1" "不该有 [$3]" ;; *) ok "$1" ;; esac; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "want=[$3] got=[$2]"; fi; }
call() { printf '%s' "${2:-{\}}" | python3 "$API" "$1" 2>&1; }

mkdir -p "$TMP/conf/plugins" "$TMP/log" "$TMP/state"
printf 'P_HOST=127.0.0.1\nP_PORT=6379\nP_PASSWORD=Sup3rSecret\n' >"$TMP/conf/plugins/redis.env"
chmod 600 "$TMP/conf/plugins/redis.env"

echo "== 状态"
out=$(call status)
has "status ok" "$out" '"running": true'
has "解析版本" "$out" '"version": "7.2.4"'
has "解析内存" "$out" '"used_memory": 1048576'
has "命中率 90%" "$out" '"hit_rate": 90.0'
has "键数" "$out" '"keys": 3'
has "标记已认证" "$out" '"auth": true'

echo "== 密码不进 argv"
: >"$ARGV"
out=$(call status)
hasnt "argv 里没有明文密码" "$(cat "$ARGV")" 'Sup3rSecret'
has "记录到 argv 调用" "$(cat "$ARGV")" 'PING'
MOUT=$(MOCK_REDIS_NOAUTH=1 bash -c "printf '{}' | MOCK_REDIS_NOAUTH=1 python3 '$API' status" 2>&1)
has "无认证时给可读提示" "$MOUT" '认证失败'

echo "== 键浏览"
out=$(call keys '{"match":"user:*","meta":true}')
has "cursor 返回" "$out" '"cursor": "17"'
has "列出键" "$out" 'user:1'
has "带类型" "$out" '"type": "string"'
has "带 ttl" "$out" '"ttl": "-1"'
out=$(call keys '{"count":"99999"}')
has "count 上限被夹" "$out" '"ok": true'

echo "== 键读取"
out=$(call key_get '{"key":"user:1"}')
has "读到值" "$out" 'hello-redis'
has "返回类型" "$out" '"type": "string"'
out=$(call key_get '{"key":""}')
has "空键名被拒" "$out" '"error"'
out=$(MOCK_REDIS_TYPE=none bash -c "printf '{\"key\":\"nope\"}' | MOCK_REDIS_TYPE=none python3 '$API' key_get" 2>&1)
has "不存在的键提示" "$out" '键不存在'

echo "== 键写入"
out=$(call key_set '{"key":"k1","value":"v1"}')
has "写 string 成功" "$out" '"ok": true'
out=$(call key_set '{"key":"k1","value":"v1","ttl":"abc"}')
has "TTL 非数字被拒" "$out" 'TTL 必须是秒数'
out=$(MOCK_REDIS_TYPE=hash bash -c "printf '{\"key\":\"h\",\"value\":\"x\"}' | MOCK_REDIS_TYPE=hash python3 '$API' key_set" 2>&1)
has "非 string 类型拒改" "$out" '只改 string'

echo "== 删除需要确认词"
out=$(call key_del '{"keys":["user:1"]}')
has "缺确认词被拒" "$out" '输入 DELETE'
out=$(call key_del '{"keys":["user:1"],"confirm":"delete"}')
has "确认词大小写敏感" "$out" '输入 DELETE'
out=$(call key_del '{"keys":["user:1"],"confirm":"DELETE"}')
has "确认后删除成功" "$out" '"deleted": "1"'
out=$(call key_del '{"keys":[],"confirm":"DELETE"}')
has "空列表被拒" "$out" '没指定要删的键'

echo "== 配置白名单"
out=$(call config)
has "读到 maxmemory" "$out" '"maxmemory": "0"'
has "给出策略列表" "$out" 'allkeys-lru'
out=$(call save_config '{"items":{"datadir":"/tmp"}}')
has "非白名单项被拒" "$out" '不在白名单里'
out=$(call save_config '{"items":{"maxmemory-policy":"bogus"}}')
has "策略值非法被拒" "$out" '的值不合法'
out=$(call save_config '{"items":{"timeout":"abc"}}')
has "timeout 非数字被拒" "$out" 'timeout 的值不合法'
out=$(call save_config '{"items":{"maxmemory":"64mb","maxmemory-policy":"allkeys-lru","timeout":"300","save":"900 1","appendonly":"no"}}')
has "合法配置保存成功" "$out" '"ok": true'
has "报告改动项" "$out" 'maxmemory-policy'
out=$(call save_config '{}')
has "空提交被拒" "$out" '没提交要改的配置'

echo "== 密码修改"
out=$(call set_password '{"password":"short"}')
has "短密码被拒" "$out" '至少 8 位'
out=$(call set_password '{"password":"NewSecret123"}')
has "改密码成功" "$out" '"ok": true'
grep -q 'P_PASSWORD=NewSecret123' "$TMP/conf/plugins/redis.env" && ok "新密码写回 env" || bad "新密码写回 env" "env 没更新"
check "env 权限仍是 600" "$(stat -c %a "$TMP/conf/plugins/redis.env")" "600"
grep -q 'P_PORT=6379' "$TMP/conf/plugins/redis.env" && ok "其它键保留" || bad "其它键保留" "P_PORT 丢了"
out=$(call set_password '{"password":"NewSecret123"}')
has "密码没变时直接返回" "$out" '密码没变'
out=$(call set_password '{"password":""}')
has "清空密码=关认证" "$out" '"auth": false'

echo "== 清库"
out=$(call flush '{"db":"0"}')
has "缺确认词被拒" "$out" '原样输入确认'
out=$(call flush '{"db":"0","confirm":"1"}')
has "确认词不匹配被拒" "$out" '原样输入确认'
out=$(call flush '{"db":"0","confirm":"0"}')
has "清库成功" "$out" '"ok": true'
out=$(call flush '{"db":"99","confirm":"99"}')
has "库号越界被拒" "$out" '只能是 0–15'

echo "== 慢日志"
out=$(call slowlog '{"count":10}')
has "slowlog ok" "$out" '"total": 1'
has "解析出命令" "$out" 'user:1'

echo "== 服务控制"
out=$(AMS_REDIS_UNIT=ams-nonexistent.service bash -c "printf '{\"action\":\"stop\"}' | AMS_REDIS_UNIT=ams-nonexistent.service python3 '$API' svc" 2>&1)
has "不存在的服务要报错" "$out" '没有 ams-nonexistent.service 这个服务'
out=$(call svc '{"action":"explode"}')
has "非法动作被拒" "$out" '只能是 start/stop/restart'

echo "== 未安装 redis-cli"
out=$(AMS_REDIS_CLI_BIN=/nonexistent/redis-cli python3 "$API" status </dev/null 2>&1)
has "没装时给提示" "$out" '没装 redis'

echo "== run.sh install（dry-run）"
mkdir -p "$TMP/bin" && ln -sf "$ROOT/tools/mock-redis-cli.py" "$TMP/bin/redis-cli"
out=$(cd "$TMP" && PATH="$TMP/bin:$PATH" AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/redis/run.sh" install P_HOST=127.0.0.1 P_PORT=6380 P_PASSWORD=abcdefgh 2>&1)
has "dry-run 成功" "$out" '连接：127.0.0.1:6380'
grep -q "P_PORT='6380'" "$TMP/conf/plugins/redis.env" && ok "端口已写入 env" || bad "端口已写入 env" "没写"
out=$(cd "$TMP" && PATH="$TMP/bin:$PATH" AMS_DRY_RUN=1 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/redis/run.sh" install P_PORT=70000 2>&1)
has "端口范围校验" "$out" '端口范围'
out=$(cd "$TMP" && PATH="$TMP/bin:$PATH" AMS_DRY_RUN=1 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/redis/run.sh" install P_PASSWORD=short 2>&1)
has "密码长度校验" "$out" '至少 8 位'

printf '\n== 汇总: %d 通过, %d 失败\n' "$PASS" "$FAIL"
rm -rf "$TMP"
[ "$FAIL" -eq 0 ] || exit 1
