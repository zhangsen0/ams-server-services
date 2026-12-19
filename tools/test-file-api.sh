#!/usr/bin/env bash
# 文件管理插件断言（重点：回收站生命周期）。
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
API="$ROOT/plugins/file/api.py"
TMP=$(mktemp -d /tmp/ams-file.XXXXXX)
export AMS_CONF_DIR="$TMP/conf"
mkdir -p "$AMS_CONF_DIR/plugins" "$TMP/root/sub"
export R="$TMP/root"
export ENVF="$AMS_CONF_DIR/plugins/file.env"
PASS=0 FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2-}"; }
has()  { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1" "缺 [$3]，实际=[${2:0:300}]" ;; esac; }
hasnt(){ case "$2" in *"$3"*) bad "$1" "不该有 [$3]" ;; *) ok "$1" ;; esac; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "want=[$3] got=[$2]"; fi; }
call() { printf '%s' "${2:-{\}}" | python3 "$API" "$1" 2>&1; }

envw() { cat >"$ENVF" <<EOF
P_ROOT='$R'
P_TRASH='${1:-yes}'
P_TRASH_DIR='$R/.trash'
P_TRASH_KEEP='${2:-200}'
P_TRASH_MAX_MB='200'
EOF
chmod 600 "$ENVF"; }

envw yes

echo "== 基础：列表与删除进回收站"
printf 'hello\n' >"$R/a.txt"
printf 'x\n' >"$R/sub/b.txt"
out=$(call list "{\"path\":\"$R\"}")
has "能列目录" "$out" 'a.txt'
out=$(call delete "{\"path\":\"$R/a.txt\"}")
has "默认删除成功" "$out" '"trash": true'
[ -f "$R/a.txt" ] && bad "文件应已从原处消失" "还在" || ok "文件已从原处消失"
out=$(call trash_list)
has "回收站有 1 条" "$out" '"total": 1'
has "记录原路径" "$out" 'a.txt'
has "带体积" "$out" 'human_size'
check "回收站目录 700" "$(stat -c %a "$R/.trash")" "700"

echo "== 恢复"
ID=$(call trash_list | python3 -c 'import json,sys;print(json.load(sys.stdin)["rows"][0]["id"])')
out=$(call trash_restore "{\"ids\":[\"$ID\"]}")
has "恢复成功" "$out" '"restored"'
[ -f "$R/a.txt" ] && ok "文件回到原位置" || bad "文件回到原位置" "没回来"
check "内容未损坏" "$(cat "$R/a.txt")" "hello"
out=$(call trash_list)
has "回收站已空" "$out" '"total": 0'

echo "== 恢复冲突"
call delete "{\"path\":\"$R/a.txt\"}" >/dev/null
printf 'new\n' >"$R/a.txt"
ID=$(call trash_list | python3 -c 'import json,sys;print(json.load(sys.stdin)["rows"][0]["id"])')
out=$(call trash_restore "{\"ids\":[\"$ID\"]}")
has "同名占用时跳过" "$out" '已有同名文件'
check "原文件没被覆盖" "$(cat "$R/a.txt")" "new"
out=$(call trash_restore "{\"ids\":[\"$ID\"],\"overwrite\":true}")
has "overwrite 可覆盖" "$out" '"restored"'
check "覆盖后是旧内容" "$(cat "$R/a.txt")" "hello"

echo "== 目录递归进回收站"
call delete "{\"path\":\"$R/sub\",\"recursive\":true}" >/dev/null
[ -d "$R/sub" ] && bad "目录应已移走" "还在" || ok "目录已移走"
out=$(call trash_list)
has "目录条目类型对" "$out" '"kind": "dir"'
ID=$(call trash_list | python3 -c 'import json,sys;print(json.load(sys.stdin)["rows"][0]["id"])')
call trash_restore "{\"ids\":[\"$ID\"]}" >/dev/null
[ -f "$R/sub/b.txt" ] && ok "目录及内容一起回来" || bad "目录及内容一起回来" "丢了"

echo "== 非空目录不 recursive 被拒"
out=$(call delete "{\"path\":\"$R/sub\"}")
has "非空目录要 recursive" "$out" '目录非空'

echo "== 彻底删除"
call delete "{\"path\":\"$R/a.txt\"}" >/dev/null
out=$(call trash_purge '{"ids":["x"]}')
has "彻底删要确认词" "$out" 'DELETE'
out=$(call trash_purge '{"ids":["x"],"confirm":"ok"}')
has "确认词错也拒" "$out" 'DELETE'
ID=$(call trash_list | python3 -c 'import json,sys;print(json.load(sys.stdin)["rows"][0]["id"])')
out=$(call trash_purge "{\"ids\":[\"$ID\"],\"confirm\":\"DELETE\"}")
has "彻底删除成功" "$out" '"purged": 1'
out=$(call trash_list)
has "彻底删除后回收站空" "$out" '"total": 0'

echo "== permanent 直删"
printf 'y\n' >"$R/p.txt"
out=$(call delete "{\"path\":\"$R/p.txt\",\"permanent\":true}")
has "permanent 真删" "$out" '"permanent": true'
out=$(call trash_list)
has "真删不进回收站" "$out" '"total": 0'

echo "== 路径穿越防护"
out=$(call trash_purge '{"ids":["../../etc"],"confirm":"DELETE"}')
has "穿越 ID 无效但不炸" "$out" '"purged": 0'
out=$(call trash_restore '{"ids":["../../etc"]}')
has "穿越恢复被跳过" "$out" '条目不存在'

echo "== 清空"
printf '1\n' >"$R/c1.txt"; printf '2\n' >"$R/c2.txt"
call delete "{\"path\":\"$R/c1.txt\"}" >/dev/null
call delete "{\"path\":\"$R/c2.txt\"}" >/dev/null
out=$(call trash_clear '{}')
has "清空要确认词" "$out" '清空'
out=$(call trash_clear '{"confirm":"清空"}')
has "清空成功" "$out" '"purged": 2'
out=$(call trash_list)
has "清空后为 0" "$out" '"total": 0'

echo "== 条数上限自动清最旧"
envw yes 2
for n in 1 2 3; do printf "n$n\n" >"$R/k$n.txt"; sleep 0.05; call delete "{\"path\":\"$R/k$n.txt\"}" >/dev/null; done
out=$(call trash_list)
has "只留 2 条" "$out" '"total": 2'
has "最旧的 k1 被清掉" "$out" 'k3'
hasnt "k1 已不在回收站" "$out" 'k1.txt'

echo "== 回收站关闭 = 直删"
envw no
printf 'z\n' >"$R/z.txt"
out=$(call delete "{\"path\":\"$R/z.txt\"}")
has "关闭后直删" "$out" '"permanent": true'
[ -f "$R/z.txt" ] && bad "关闭后文件应消失" "还在" || ok "关闭后文件消失"

echo "== 回收站目录越界"
envw yes
cat >"$ENVF" <<EOF
P_ROOT='$R'
P_TRASH='yes'
P_TRASH_DIR='/tmp/outside-ams'
EOF
out=$(call trash_list)
has "越界回收站被拒" "$out" '必须在限制根目录'

echo "== 系统目录保护"
cat >"$ENVF" <<EOF
P_ROOT='/'
P_TRASH='yes'
P_TRASH_DIR='$TMP/trash2'
EOF
out=$(call delete '{"path":"/etc"}')
has "拒绝删 /etc" "$out" '系统关键目录'
out=$(call delete '{"path":"/proc/self"}')
has "拒绝动 /proc" "$out" '内核/设备目录'

echo "== run.sh install"
out=$(cd "$TMP" && AMS_CONF_DIR="$TMP/conf2" AMS_LOG_DIR="$TMP/log2" bash "$ROOT/plugins/file/run.sh" install "P_ROOT=$TMP/root" P_TRASH=yes P_TRASH_DIR="$TMP/root/.t2" 2>&1)
has "install 成功" "$out" '文件管理已就绪'
check "env 权限 600" "$(stat -c %a "$TMP/conf2/plugins/file.env")" "600"
has "env 写了回收站开关" "$(cat "$TMP/conf2/plugins/file.env")" "P_TRASH='yes'"
[ -d "$TMP/root/.t2" ] && ok "回收站目录已创建" || bad "回收站目录已创建" "没建"
out=$(cd "$TMP" && AMS_CONF_DIR="$TMP/conf2" AMS_LOG_DIR="$TMP/log2" bash "$ROOT/plugins/file/run.sh" status 2>&1)
has "status 显示回收站" "$out" '回收站：开启'
out=$(cd "$TMP" && AMS_CONF_DIR="$TMP/conf2" AMS_LOG_DIR="$TMP/log2" bash "$ROOT/plugins/file/run.sh" install "P_ROOT=/tmp" P_TRASH=yes P_TRASH_DIR="/var/other" 2>&1)
has "回收站必须在根目录内" "$out" '要放在限制根目录'
out=$(cd "$TMP" && AMS_CONF_DIR="$TMP/conf2" AMS_LOG_DIR="$TMP/log2" bash "$ROOT/plugins/file/run.sh" install "P_ROOT=/tmp" P_TRASH=maybe P_TRASH_DIR="/tmp/x" 2>&1)
has "开关值校验" "$out" '只能是 yes / no'

printf '\n== 汇总: %d 通过, %d 失败\n' "$PASS" "$FAIL"
rm -rf "$TMP"
[ "$FAIL" -eq 0 ] || exit 1
