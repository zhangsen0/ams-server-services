#!/usr/bin/env bash
# 云存储备份 API 断言：远端校验/打码、目录浏览、任务执行与历史、确认词。
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
API="$ROOT/plugins/cloudbackup/api.py"
TMP=$(mktemp -d /tmp/ams-cb.XXXXXX)
export AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" AMS_PREFIX="$ROOT" AMS_STATE_DIR="$TMP/state"
export AMS_RCLONE_BIN="$ROOT/tools/mock-rclone.py"
export MOCK_RCLONE_ARGV="$TMP/argv.log"
PASS=0 FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2-}"; }
has()  { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1" "缺 [$3]，实际=[${2:0:300}]" ;; esac; }
hasnt(){ case "$2" in *"$3"*) bad "$1" "不该有 [$3]" ;; *) ok "$1" ;; esac; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "want=[$3] got=[$2]"; fi; }
call() { printf '%s' "${2:-{\}}" | python3 "$API" "$1" 2>&1; }

mkdir -p "$TMP/conf/plugins" "$TMP/log" "$TMP/local/sub" "$TMP/dl"

echo "== 未装 rclone"
out=$(AMS_RCLONE_BIN=/nope/rclone python3 "$API" status </dev/null 2>&1)
has "未装给提示" "$out" '没装 rclone'
out=$(AMS_RCLONE_BIN=/nope/rclone bash -c "printf '{\"remote\":\"a:b\"}' | AMS_RCLONE_BIN=/nope/rclone python3 '$API' ls" 2>&1)
has "未装时也先校验远端" "$out" '没有这个远端'

echo "== 状态"
out=$(call status)
has "status ok" "$out" '"installed": true'
has "解析版本" "$out" 'rclone v1.65.0'
has "初始 0 远端" "$out" '"remotes": 0'

echo "== 远端校验"
out=$(call remote_save '{"name":"bad name","type":"s3"}')
has "远端名非法" "$out" '只能字母数字'
out=$(call remote_save '{"name":"r1","type":"oss"}')
has "类型非法" "$out" '类型只能是'
out=$(call remote_save '{"name":"r1","type":"s3","params":{"AccessKey":"x"}}')
has "参数名非法" "$out" '参数名不合法'
out=$(call remote_save '{"name":"r1","type":"s3","params":{"access_key_id":"AK"}}')
has "s3 缺 provider" "$out" '必须填 provider'
out=$(call remote_save '{"name":"r1","type":"b2","params":{"account":"a"}}')
has "b2 缺 key" "$out" '必须填 key'

echo "== 远端保存与打码"
out=$(call remote_save '{"name":"bkt","type":"s3","params":{"provider":"Other","access_key_id":"AKIA123","secret_access_key":"SEKRET-xyz","endpoint":"https://s3.example.com"}}')
has "保存成功" "$out" '"ok": true'
check "rclone.conf 权限 600" "$(stat -c %a "$TMP/conf/plugins/cloudbackup/rclone.conf")" "600"
has "conf 有段名" "$(cat "$TMP/conf/plugins/cloudbackup/rclone.conf")" '[bkt]'
has "conf 有 type" "$(cat "$TMP/conf/plugins/cloudbackup/rclone.conf")" 'type = s3'
out=$(call remotes)
has "列出远端" "$out" '"name": "bkt"'
has "参数打码" "$out" '******'
hasnt "不泄露 secret" "$out" 'SEKRET-xyz'
out=$(call remote_save '{"name":"bkt","type":"s3","params":{"provider":"Other","access_key_id":"AKIA123","secret_access_key":"******","endpoint":"https://s3.example.com"}}')
has "回传打码值保存成功" "$out" '"ok": true'
grep -q 'SEKRET-xyz' "$TMP/conf/plugins/cloudbackup/rclone.conf" && ok "打码不覆盖旧密钥" || bad "打码不覆盖旧密钥" "旧密钥丢"
out=$(call remote_save '{"name":"wd","type":"webdav","params":{"url":"https://dav.example.com","vendor":"other","user":"u","pass":"p"}}')
has "webdav 保存" "$out" '"ok": true'

echo "== 目录浏览"
out=$(call ls '{"remote":"bkt:/"}')
has "列出目录" "$out" 'backup'
has "列出文件" "$out" 'a.txt'
has "带大小" "$out" '1.0K'
out=$(call ls '{"remote":"nope:/"}')
has "未配置的远端被拒" "$out" '没有这个远端'
out=$(call ls '{"remote":"badformat"}')
has "格式错误被拒" "$out" 'name:bucket/path'

echo "== 任务校验"
out=$(call job_save '{"name":"j1","remote":"bkt:/b","local":"/no/such/dir"}')
has "本地目录不存在" "$out" '本地目录不存在'
out=$(call job_save '{"name":"j1","remote":"bkt/b","local":"'"$TMP"'/local"}')
has "远端缺冒号" "$out" 'name:bucket/path'
out=$(call job_save '{"name":"j1","remote":"ghost:/b","local":"'"$TMP"'/local"}')
has "远端未配置" "$out" '还没配置'
out=$(call job_save '{"name":"j1","remote":"bkt:/b","local":"relative/path"}')
has "本地要绝对路径" "$out" '绝对路径'
out=$(call job_save '{"name":"j1","remote":"bkt:/b","local":"'"$TMP"'/local","mode":"purge"}')
has "方向非法" "$out" '方向只能是'
out=$(call job_save '{"name":"j1","remote":"bkt:/b","local":"'"$TMP"'/local","mode":"copy","direction":"upload"}')
has "任务保存成功" "$out" '"ok": true'
check "jobs.json 权限 600" "$(stat -c %a "$TMP/conf/plugins/cloudbackup/jobs.json")" "600"

echo "== 任务执行"
: >"$MOCK_RCLONE_ARGV"
out=$(call job_run '{"name":"j1"}')
has "执行成功" "$out" '"ok": true'
has "返回耗时" "$out" '"secs":'
has "rclone 收到 copy" "$(cat "$MOCK_RCLONE_ARGV")" 'copy'
has "源是本地目录" "$(cat "$MOCK_RCLONE_ARGV")" "$TMP/local"
out=$(call runs)
has "历史记录成功" "$out" '"ok": true'
has "历史带任务名" "$out" '"job": "j1"'
out=$(MOCK_RCLONE_FAIL=1 bash -c "printf '{\"name\":\"j1\"}' | MOCK_RCLONE_FAIL=1 python3 '$API' job_run" 2>&1)
has "执行失败报错" "$out" 'rclone copy 失败'
has "失败给人话原因" "$out" 'connection reset'
out=$(call runs)
has "失败也进历史" "$out" '"ok": false'

echo "== 下载方向"
out=$(call job_save '{"name":"down","remote":"bkt:/b","local":"'"$TMP"'/dl","mode":"copy","direction":"download"}')
has "下载任务保存" "$out" '"ok": true'
out=$(call job_run '{"name":"down"}')
has "下载执行成功" "$out" '"ok": true'
has "rclone 源是远端" "$(cat "$MOCK_RCLONE_ARGV")" 'bkt:/b'

echo "== 删除保护"
out=$(call remote_remove '{"name":"bkt"}')
has "删远端要先给确认词" "$out" '需要输入远端名确认'
out=$(call remote_remove '{"name":"bkt","confirm":"bkt"}')
has "即使确认也拒绝" "$out" '还有任务在用'
out=$(call remote_remove '{"name":"bkt","confirm":"bkt","force":true}')
has "force 可删" "$out" '"removed": "bkt"'
out=$(call job_remove '{"name":"j1"}')
has "删任务需确认词" "$out" '需要输入任务名确认'
out=$(call job_remove '{"name":"j1","confirm":"j1"}')
has "确认后删除" "$out" '"removed": "j1"'
out=$(call job_remove '{"name":"ghost","confirm":"ghost"}')
has "删不存在的任务" "$out" '没有这个任务'

echo "== 已装时不重复装"
out=$(call install_rclone)
has "已装直接返回" "$out" '已经装了'

echo "== run.sh install（dry-run）"
out=$(cd "$TMP" && AMS_DRY_RUN=1 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/cloudbackup/run.sh" install P_INSTALL_RCLONE=no 2>&1)
has "dry-run 成功" "$out" '远端配置'
has "提到 rclone" "$out" 'rclone'

printf '\n== 汇总: %d 通过, %d 失败\n' "$PASS" "$FAIL"
rm -rf "$TMP"
[ "$FAIL" -eq 0 ] || exit 1
