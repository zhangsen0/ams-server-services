#!/usr/bin/env bash
# 项目管理器 API 断言：强制 nohup 路径（AMS_PROJ_SYSTEMD=0），不碰真 systemd。
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
API="$ROOT/plugins/projects/api.py"
TMP=$(mktemp -d /tmp/ams-proj.XXXXXX)
export AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" AMS_PREFIX="$ROOT" AMS_PROJ_SYSTEMD=0
PASS=0 FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2-}"; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "want=[$3] got=[$2]"; fi; }
has()  { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1" "缺 [$3]，实际=[$2]" ;; esac; }
hasnt(){ case "$2" in *"$3"*) bad "$1" "不该有 [$3]，实际=[$2]" ;; *) ok "$1" ;; esac; }
call() { printf '%s' "${2:-{\}}" | python3 "$API" "$1" 2>&1; }

mkdir -p "$TMP/conf/plugins" "$TMP/log" "$TMP/app"
APP="$TMP/app"

echo "== 初始状态"
out=$(call status)
has "status ok" "$out" '"ok": true'
has "无 systemd 时 mode=nohup" "$out" '"mode": "nohup"'
has "status 带 runtimes" "$out" '"runtimes"'
out=$(call list)
has "list 空" "$out" '"total": 0'

echo "== 参数校验"
out=$(call save '{"name":""}')
has "缺项目名" "$out" 'name'
out=$(call save '{"name":"x","cwd":"relative/path"}')
has "目录必须绝对路径" "$out" '绝对路径'
out=$(call save '{"name":"x","cwd":"/proc/1"}')
has "拒绝 /proc" "$out" '系统目录'
out=$(call save '{"name":"x","cwd":"/sys"}')
has "拒绝 /sys（自身）" "$out" '系统目录'
out=$(call save '{"name":"x","kind":"ruby","cwd":"'$APP'"}')
has "类型非法" "$out" '类型只能是'
out=$(call save '{"name":"x","kind":"shell","cwd":"'$APP'","cmd":""}')
has "shell 类型必须给命令" "$out" '启动命令不能为空'
out=$(call save '{"name":"x","kind":"node","cwd":"'$APP'","cmd":"sleep 1","port":70000}')
has "端口越界" "$out" '端口范围'
out=$(call save '{"name":"x","kind":"node","cwd":"'$APP'","cmd":"sleep 1","env":"1BAD=1"}')
has "环境变量名非法" "$out" '环境变量名非法'

echo "== 新建（含 ID 自动生成、env/cmd 落文件）"
out=$(call save '{"name":"My Demo App","kind":"node","cwd":"'$APP'","cmd":"sleep 30","port":18081,"env":"APP_ENV=prod\nSECRET=abc","auto_restart":true}')
has "新建成功" "$out" '"ok": true'
has "created=true" "$out" '"created": true'
has "ID 从名字生成" "$out" '"id": "my-demo-app"'
check "meta 权限 600" "$(stat -c %a "$TMP/conf/plugins/projects/my-demo-app.json")" "600"
check "env 文件权限 600" "$(stat -c %a "$TMP/conf/plugins/projects/my-demo-app.env")" "600"
has "env 文件内容" "$(cat "$TMP/conf/plugins/projects/my-demo-app.env")" 'SECRET=abc'
has "cmd 文件含命令" "$(cat "$TMP/conf/plugins/projects/my-demo-app.cmd")" 'sleep 30'
check "cmd 文件可执行" "$(stat -c %a "$TMP/conf/plugins/projects/my-demo-app.cmd")" "700"
out=$(call list)
has "列表 1 条" "$out" '"total": 1'
has "列表带 cmd" "$out" '"cmd": "sleep 30"'
has "初始停止" "$out" '"state": "inactive"'

echo "== 启停（nohup 路径）"
out=$(call svc '{"id":"my-demo-app","action":"start"}')
has "启动成功" "$out" '"ok": true'
has "启动走 nohup" "$out" '"mode": "nohup"'
PID=$(printf '%s' "$out" | python3 -c 'import json,sys; print(json.load(sys.stdin).get("pid",0))')
if kill -0 "$PID" 2>/dev/null; then ok "进程 $PID 存活"; else bad "进程存活" "pid=$PID"; fi
check "pidfile 写入" "$(cat "$TMP/conf/plugins/state/ams-proj-my-demo-app.pid" 2>/dev/null)" "$PID"
out=$(call list)
has "状态变 active" "$out" '"state": "active"'
out=$(call svc '{"id":"my-demo-app","action":"stop"}')
has "停止成功" "$out" '"ok": true'
sleep 0.3
if kill -0 "$PID" 2>/dev/null; then bad "停止后进程应消失" "pid=$PID 还在"; else ok "停止后进程消失"; fi
out=$(call list)
has "回到 inactive" "$out" '"inactive"'
out=$(call svc '{"id":"my-demo-app","action":"boom"}')
has "非法 action" "$out" 'action 只能是'
out=$(call svc '{"id":"ghost","action":"start"}')
has "不存在的项目" "$out" '项目不存在'

echo "== 启动失败要报错"
out=$(call save '{"name":"Bad","id":"bad","kind":"shell","cwd":"'$APP'","cmd":"exit 3"}')
has "保存成功" "$out" '"ok": true'
out=$(call svc '{"id":"bad","action":"start"}')
has "立即退出被捕获" "$out" '启动后立即退出'
has "错误里带退出码" "$out" '退出码 3'

echo "== 日志"
out=$(call logs '{"id":"my-demo-app"}')
has "logs ok" "$out" '"ok": true'
has "logs 有路径" "$out" 'proj-my-demo-app.log'
out=$(call log_clear '{"id":"my-demo-app"}')
has "清空日志" "$out" '"ok": true'

echo "== 依赖安装（按类型的正确提示）"
out=$(call deps '{"id":"bad"}')
has "shell 类型不需要依赖" "$out" '不需要装依赖'
out=$(call runtime_install '{"runtime":"rust"}')
has "运行时非法" "$out" 'runtime 只能是'

echo "== 端口列表"
out=$(call ports)
has "ports ok" "$out" '"rows"'

echo "== 修改与删除"
out=$(call save '{"name":"My Demo App","id":"my-demo-app","kind":"node","cwd":"'$APP'","cmd":"sleep 40","port":18082}')
has "修改成功" "$out" '"created": false'
has "端口已更新" "$(call list)" '"port": 18082'
out=$(call remove '{"id":"my-demo-app"}')
has "删项目需确认词" "$out" '确认删除'
out=$(call remove '{"id":"my-demo-app","confirm":"other"}')
has "确认词不匹配" "$out" '确认删除'
out=$(call remove '{"id":"my-demo-app","confirm":"my-demo-app"}')
has "删除成功" "$out" '"removed": "my-demo-app"'
[ -f "$TMP/conf/plugins/projects/my-demo-app.json" ] && bad "meta 应被删" "还在" || ok "meta 已删除"
out=$(call list)
has "列表剩 1 条（bad）" "$out" '"total": 1'

echo "== run.sh install（dry-run）"
out=$(cd "$TMP" && AMS_DRY_RUN=1 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/projects/run.sh" install P_LOG_LINES=300 2>&1)
has "dry-run 打印目录" "$out" '[dry-run]'
has "dry-run 提示 root 风险" "$out" 'root'
out=$(cd "$TMP" && AMS_DRY_RUN=0 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/projects/run.sh" install P_LOG_LINES=abc 2>&1)
has "非数字行数被拒" "$out" '必须是数字'

printf '\n== 汇总: %d 通过, %d 失败\n' "$PASS" "$FAIL"
rm -rf "$TMP"
[ "$FAIL" -eq 0 ] || exit 1
