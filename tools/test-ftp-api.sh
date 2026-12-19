#!/usr/bin/env bash
# FTP 插件 API 断言测试：用假 pure-pw 验证「密码只走 stdin、不进 argv」等安全边界。
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
API="$ROOT/plugins/ftp/api.py"
TMP=$(mktemp -d /tmp/ams-ftp.XXXXXX)
export AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" AMS_PREFIX="$ROOT"
PASS=0 FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2-}"; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "want=[$3] got=[$2]"; fi; }
has()  { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1" "缺 [$3]，实际=[$2]" ;; esac; }
hasnt(){ case "$2" in *"$3"*) bad "$1" "不该有 [$3]，实际=[$2]" ;; *) ok "$1" ;; esac; }
call() { printf '%s' "${2:-{\}}" | python3 "$API" "$1" 2>&1; }

mkdir -p "$TMP/conf/plugins" "$TMP/log" "$TMP/bin"
FTLOG="$TMP/pw-calls.log"
cat >"$TMP/bin/pure-pw" <<EOF
#!/bin/sh
{ printf 'ARGV: %s\n' "\$*"; IFS= read -r l1 && printf 'STDIN1: %s\n' "\$l1"; IFS= read -r l2 && printf 'STDIN2: %s\n' "\$l2"; } >>"$FTLOG"
case "\$1" in mkdb) exit 0 ;; esac
exit 0
EOF
chmod +x "$TMP/bin/pure-pw"
export AMS_FTP_PW_BIN="$TMP/bin/pure-pw"

echo "== 未安装 / 空列表"
out=$(call status)
has "status 报未安装" "$out" '"installed": false'
out=$(call users)
has "users 空列表" "$out" '"total": 0'
has "users 带家目录根提示" "$out" '"home_root"'

echo "== 用户名与家目录校验"
out=$(call user_save '{"name":"Bad Name","home":"/srv/x","password":"12345678"}')
has "拒绝非法用户名" "$out" '用户名只能'
out=$(call user_save '{"name":"u1","home":"srv/x","password":"12345678"}')
has "拒绝相对家目录" "$out" '绝对路径'
out=$(call user_save '{"name":"u1","home":"/","password":"12345678"}')
has "拒绝家目录 /" "$out" '系统目录'
out=$(call user_save '{"name":"u1","home":"/proc/1","password":"12345678"}')
has "拒绝 /proc" "$out" '系统目录'
out=$(call user_save '{"name":"u1","home":"/srv/u1"}')
has "新用户缺密码" "$out" '必须设置密码'
out=$(call user_save '{"name":"u1","home":"/srv/u1","password":"1234567"}')
has "密码太短" "$out" '至少 8 位'
out=$(call user_save '{"name":"u1","home":"/srv/u1","password":"12345678","quota_mb":-1}')
has "配额为负" "$out" '配额范围'
out=$(call user_save '{"name":"u1","home":"/srv/u1","password":"12345678","quota_mb":99999999}')
has "配额超上限" "$out" '配额范围'

echo "== 正常新建（密码只走 stdin）"
: >"$FTLOG"
out=$(call user_save '{"name":"u1","home":"'$TMP'/srv/u1","password":"Sup3rSecret","quota_mb":512,"note":"站点1"}')
has "新建成功" "$out" '"ok": true'
has "返回 created" "$out" '"created": true'
LOG=$(cat "$FTLOG")
has "调用 useradd" "$LOG" 'ARGV: useradd u1'
has "useradd 带家目录" "$LOG" "-d $TMP/srv/u1"
has "useradd 带配额 -t 512:0" "$LOG" '-t 512:0'
has "密码经 stdin 第一次" "$LOG" 'STDIN1: Sup3rSecret'
has "密码经 stdin 第二次" "$LOG" 'STDIN2: Sup3rSecret'
hasnt "argv 不含明文密码" "$(grep '^ARGV' "$FTLOG")" 'Sup3rSecret'
out=$(cat "$TMP/conf/plugins/ftp/users.json")
hasnt "users.json 不存密码" "$out" 'Sup3rSecret'
check "users.json 权限 600" "$(stat -c %a "$TMP/conf/plugins/ftp/users.json")" "600"
has "users.json 有备注" "$out" '站点1'

echo "== 列表与修改"
out=$(call users)
has "列表含 u1" "$out" '"name": "u1"'
has "列表带配额" "$out" '"quota_mb": 512'
: >"$FTLOG"
out=$(call user_save '{"name":"u1","home":"'$TMP'/srv/u1b","password":"","quota_mb":0}')
has "改用户成功" "$out" '"ok": true'
has "改用户报 created=false" "$out" '"created": false'
LOG=$(cat "$FTLOG")
has "已有用户走 usermod" "$LOG" 'ARGV: usermod u1'
hasnt "空密码不动密码" "$LOG" 'ARGV: passwd'
: >"$FTLOG"
out=$(call user_save '{"name":"u1","home":"'$TMP'/srv/u1b","password":"NewPass123"}')
LOG=$(cat "$FTLOG")
has "改密码走 passwd" "$LOG" 'ARGV: passwd u1'
has "改密码走 stdin" "$LOG" 'STDIN1: NewPass123'

echo "== 删除需要确认词"
out=$(call user_remove '{"name":"ghost"}')
has "用户不存在" "$out" '没有这个用户'
out=$(call user_remove '{"name":"u1"}')
has "缺 confirm 拒绝" "$out" '确认删除'
out=$(call user_remove '{"name":"u1","confirm":"u2"}')
has "confirm 不匹配拒绝" "$out" '确认删除'
: >"$FTLOG"
out=$(call user_remove '{"name":"u1","confirm":"u1"}')
has "删除成功" "$out" '"removed": "u1"'
has "调用 userdel" "$(cat "$FTLOG")" 'ARGV: userdel u1'
out=$(call users)
has "删完列表为空" "$out" '"total": 0'

echo "== 服务与 TLS 参数校验"
out=$(call svc '{"action":"boom"}')
has "非法 action" "$out" 'action 只能是'
out=$(call tls '{"mode":"9"}')
has "非法 TLS 模式" "$out" 'mode'
out=$(call dirs)
has "dirs 有根目录" "$out" '"dirs"'
out=$(call status)
has "status 有明文警告" "$out" '"warn"'
out=$(call bogus)
has "未知端点" "$out" '未知端点'

echo "== run.sh install（dry-run）"
out=$(cd "$TMP" && AMS_DRY_RUN=1 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/ftp/run.sh" install P_HOME_ROOT=/srv P_PORT=2121 P_TLS=1 2>&1)
has "dry-run 打印启动参数" "$out" '[dry-run]'
has "dry-run 含 -S 2121" "$out" '2121'
has "dry-run 提示明文风险" "$out" '明文协议'
out=$(cd "$TMP" && AMS_DRY_RUN=1 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/ftp/run.sh" install P_HOME_ROOT=relative P_PORT=2121 P_TLS=1 2>&1)
has "dry-run 相对家目录只警告" "$out" '[注意]'
out=$(cd "$TMP" && AMS_DRY_RUN=0 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/ftp/run.sh" install P_HOME_ROOT=/srv P_PORT=99999 P_TLS=1 2>&1)
has "端口越界拒绝" "$out" '端口范围'
out=$(cd "$TMP" && AMS_DRY_RUN=0 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/ftp/run.sh" install P_HOME_ROOT=/srv P_PORT=2121 P_TLS=7 2>&1)
has "TLS 非法拒绝" "$out" 'tls 只能是'

printf '\n== 汇总: %d 通过, %d 失败\n' "$PASS" "$FAIL"
rm -rf "$TMP"
[ "$FAIL" -eq 0 ] || exit 1
