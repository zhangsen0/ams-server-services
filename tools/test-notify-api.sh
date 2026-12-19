#!/usr/bin/env bash
# 通知渠道 API 断言：校验、凭据打码、五种渠道发送、加签、历史。
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
API="$ROOT/plugins/notify/api.py"
TMP=$(mktemp -d /tmp/ams-notify.XXXXXX)
export AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" AMS_PREFIX="$ROOT"
PASS=0 FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2-}"; }
has()  { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1" "缺 [$3]，实际=[$2]" ;; esac; }
hasnt(){ case "$2" in *"$3"*) bad "$1" "不该有 [$3]" ;; *) ok "$1" ;; esac; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "want=[$3] got=[$2]"; fi; }
call() { printf '%s' "${2:-{\}}" | python3 "$API" "$1" 2>&1; }

mkdir -p "$TMP/conf" "$TMP/log"
PORT=$(( 20000 + RANDOM % 20000 ))
MOCKLOG="$TMP/mock.jsonl"
python3 "$ROOT/tools/mock-webhook.py" "$PORT" "$MOCKLOG" &
MPID=$!
trap 'kill $MPID 2>/dev/null; rm -rf "$TMP"' EXIT
for _ in $(seq 1 40); do
  (exec 3<>/dev/tcp/127.0.0.1/$PORT) 2>/dev/null && break
  sleep 0.1
done
HOOK="http://127.0.0.1:$PORT/hook"

echo "== 初始状态"
out=$(call status)
has "status ok" "$out" '"ok": true'
has "初始 0 渠道" "$out" '"total": 0'
out=$(call channels)
has "渠道列表为空" "$out" '"total": 0'
has "给出支持的渠道类型" "$out" 'dingtalk'

echo "== 保存校验"
out=$(call save '{"name":"c1","type":"sms"}')
has "类型非法被拒" "$out" '渠道类型只能是'
out=$(call save '{"name":"bad name!","type":"webhook"}')
has "渠道名非法被拒" "$out" '渠道名只能用'
out=$(call save '{"name":"c1","type":"smtp"}')
has "SMTP 缺 host" "$out" 'SMTP 渠道必须填服务器地址'
out=$(call save '{"name":"c1","type":"dingtalk"}')
has "钉钉缺 webhook" "$out" '必须填 webhook'
out=$(call save '{"name":"c1","type":"telegram","token":"abc"}')
has "Telegram 缺 chat_id" "$out" 'token 和 chat_id'
out=$(call save '{"name":"c1","type":"smtp","host":"127.0.0.1","port":"abc"}')
has "端口非数字" "$out" '端口必须是数字'

echo "== 保存与打码"
out=$(call save '{"name":"hook1","type":"webhook","url":"'"$HOOK"'","token":"SEKRET-TOKEN"}')
has "webhook 保存成功" "$out" '"ok": true'
check "channels.json 权限 600" "$(stat -c %a "$TMP/conf/plugins/notify/channels.json")" "600"
out=$(call channels)
has "列表打码 token" "$out" '******'
hasnt "列表不含明文 token" "$out" 'SEKRET-TOKEN'
hasnt "列表不含明文 url 凭据" "$out" 'SEKRET'
out=$(call save '{"name":"hook1","type":"webhook","url":"'"$HOOK"'","token":"******"}')
has "回传打码值保存成功" "$out" '"ok": true'
grep -q 'SEKRET-TOKEN' "$TMP/conf/plugins/notify/channels.json" && ok "打码回传不覆盖旧密钥" || bad "打码回传不覆盖旧密钥" "旧 token 丢了"

echo "== 发送：webhook"
out=$(call test '{"name":"hook1"}')
has "测试发送成功" "$out" '"ok": true'
has "假服务器收到 1 条" "$(wc -l <"$MOCKLOG" 2>/dev/null || echo 0)" "1"
has "带 Bearer 头" "$(cat "$MOCKLOG" 2>/dev/null)" 'Bearer SEKRET-TOKEN'
has "body 含 source" "$(cat "$MOCKLOG" 2>/dev/null)" 'ams'

echo "== 发送：钉钉加签"
out=$(call save '{"name":"dd","type":"dingtalk","webhook":"'"$HOOK"'?a=1","secret":"SECabc123"}')
out=$(call test '{"name":"dd","title":"T","body":"B"}')
has "钉钉发送成功" "$out" '"ok": true'
has "钉钉 URL 带 timestamp" "$(cat "$MOCKLOG" 2>/dev/null)" 'timestamp='
has "钉钉 URL 带 sign" "$(cat "$MOCKLOG" 2>/dev/null)" 'sign='
has "钉钉 body 是 text 类型" "$(cat "$MOCKLOG" 2>/dev/null)" 'msgtype'

echo "== 发送：企业微信"
out=$(call save '{"name":"wx","type":"wecom","webhook":"'"$HOOK"'/wecom"}')
out=$(call test '{"name":"wx"}')
has "企业微信发送成功" "$out" '"ok": true'

echo "== 发送失败要落历史"
out=$(call save '{"name":"dead","type":"webhook","url":"http://127.0.0.1:1/x"}')
out=$(call test '{"name":"dead"}')
has "不可达地址报错" "$out" '连不上'
out=$(call history)
has "历史记录失败" "$out" '"ok": false'
has "历史带渠道名" "$out" 'dead'
has "历史记录成功项" "$out" '"ok": true'

echo "== SMTP 失败路径"
out=$(call save '{"name":"mail","type":"smtp","host":"127.0.0.1","port":1,"from":"a@b.com","to":"c@d.com"}')
has "SMTP 保存成功" "$out" '"ok": true'
out=$(call test '{"name":"mail"}')
has "SMTP 连不上要报错" "$out" 'SMTP 发送失败'
out=$(call save '{"name":"mail2","type":"smtp","host":"127.0.0.1","port":1,"from":"a@b.com","to":"not-an-email"}')
out=$(call test '{"name":"mail2"}')
has "收件地址非法被拒" "$out" '收件地址不合法'

echo "== 群发与删除"
out=$(call send '{"all":true,"title":"群发","body":"hello"}')
has "群发返回 sent" "$out" '"sent":'
has "群发跳过失败渠道" "$out" '"errors":'
out=$(call send '{"channel":"nope"}')
has "不存在的渠道" "$out" '没有这个渠道'
out=$(call send '{"channel":"hook1","title":"单发"}')
has "单渠道发送" "$out" '"ok": true'
out=$(call remove '{"name":"dead"}')
has "删除需确认词" "$out" '需要输入渠道名确认'
out=$(call remove '{"name":"dead","confirm":"dead"}')
has "确认后删除成功" "$out" '"removed": "dead"'
out=$(call remove '{"name":"dead","confirm":"dead"}')
has "重复删除报不存在" "$out" '没有这个渠道'
out=$(call clear_history)
has "清空历史" "$out" '"ok": true'
out=$(call history)
has "历史已空" "$out" '"total": 0'

echo "== run.sh install（dry-run）"
out=$(cd "$TMP" && AMS_DRY_RUN=1 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/notify/run.sh" install P_TIMEOUT=10 2>&1)
has "dry-run 成功" "$out" '通知配置目录'
out=$(cd "$TMP" && AMS_DRY_RUN=1 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/notify/run.sh" install P_TIMEOUT=999 2>&1)
has "超时范围校验" "$out" '超时范围'

printf '\n== 汇总: %d 通过, %d 失败\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
