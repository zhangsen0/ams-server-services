#!/usr/bin/env bash
# file / cron / monitor 三个插件后端的接口测试。
# 全程在临时目录里跑，cron 用假 crontab，绝不碰真实 crontab。
set -uo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
export AMS_CONF_DIR="$TMP/conf"
export AMS_LOG_DIR="$TMP/log"
export AMS_PREFIX="$SRC"
mkdir -p "$AMS_CONF_DIR/plugins" "$AMS_LOG_DIR" "$TMP/work" "$TMP/bin"
PASS=0; FAIL=0
ok()   { PASS=$((PASS+1)); printf 'ok   %s\n' "$*"; }
bad()  { FAIL=$((FAIL+1)); printf 'FAIL %s\n' "$*"; }
chk()  { if [ "$2" = "$3" ]; then ok "$1"; else bad "$1（期望 [$3] 实际 [$2]）"; fi; }
has()  { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1（缺 [$3]）: $2" ;; esac; }
hasnt(){ case "$2" in *"$3"*) bad "$1（不该有 [$3]）: $2" ;; *) ok "$1" ;; esac; }
py()   { python3 -c "import sys,json;d=json.load(sys.stdin);print(eval(sys.argv[1]))" "$1"; }
api()  { printf '%s' "$2" | python3 "$SRC/plugins/$1/api.py" "$3"; }

# ---------------------------------------------------------------- 假 crontab
cat >"$TMP/bin/crontab" <<'EOS'
#!/bin/sh
F="$AMS_TEST_CRONTAB"
case "${1:-}" in
  -l) if [ -s "$F" ]; then cat "$F"; else echo "no crontab for root" >&2; exit 1; fi ;;
  -)  cat > "$F" ;;
  *)  exit 1 ;;
esac
EOS
chmod +x "$TMP/bin/crontab"
export AMS_CRONTAB="$TMP/bin/crontab"
export AMS_TEST_CRONTAB="$TMP/crontab.txt"
printf '%s\n' "LANG=C" "*/3 * * * * /usr/local/bin/user-job >> /tmp/user.log 2>&1" >"$AMS_TEST_CRONTAB"

echo "=== file ==="
printf "P_ROOT='%s'\nP_TRASH='yes'\nP_TRASH_DIR='%s'\n" "$TMP/work" "$TMP/work/.trash" >"$AMS_CONF_DIR/plugins/file.env"
chk "roots" "$(api file '{}' roots | py 'd["root"]')" "$TMP/work"
mkdir -p "$TMP/work/sub"
echo "seed" >"$TMP/work/seed.txt"
LI=$(api file "{\"path\":\"$TMP/work\"}" list)
has "list 含 seed.txt" "$LI" "seed.txt"
has "list 含 sub" "$LI" '"name": "sub"'
chk "越界读" "$(api file '{"path":"/etc/passwd"}' read | py 'd["error"][:6]')" "路径超出允许"
chk "越界写" "$(api file '{"path":"/etc/ams-evil"}' write | py 'd["error"][:6]')" "路径超出允许"
chk "写 + 读回" "$(api file "{\"path\":\"$TMP/work/a.txt\",\"text\":\"你好 AMS\"}" write >/dev/null; api file "{\"path\":\"$TMP/work/a.txt\"}" read | py 'd["text"]')" "你好 AMS"
chk "mkdir" "$(api file "{\"path\":\"$TMP/work/d1\"}" mkdir >/dev/null; [ -d "$TMP/work/d1" ] && echo y)" "y"
chk "touch" "$(api file "{\"path\":\"$TMP/work/empty.log\"}" touch >/dev/null; [ -f "$TMP/work/empty.log" ] && echo y)" "y"
chk "rename" "$(api file "{\"path\":\"$TMP/work/a.txt\",\"to\":\"$TMP/work/b.txt\"}" rename | py 'd["path"].rsplit("/",1)[1]')" "b.txt"
chk "copy" "$(api file "{\"path\":\"$TMP/work/b.txt\",\"to\":\"$TMP/work/c.txt\"}" copy >/dev/null; cat "$TMP/work/c.txt")" "你好 AMS"
chk "chmod" "$(api file "{\"path\":\"$TMP/work/c.txt\",\"mode\":\"600\"}" chmod | py 'd["mode"]')" "600"
# 分片上传：3 片（base64：AAA / BBB / CCC）
UID1=$(api file "{\"path\":\"$TMP/work\",\"name\":\"up.bin\",\"size\":9}" upload_begin | py 'd["upload_id"]')
chk "upload_id 32 位" "${#UID1}" "32"
chk "乱序分片拒绝" "$(api file "{\"upload_id\":\"$UID1\",\"offset\":2,\"data\":\"QUFB\"}" upload_chunk | py 'len(d["error"])>0')" "True"
api file "{\"upload_id\":\"$UID1\",\"offset\":0,\"data\":\"QUFB\"}" upload_chunk >/dev/null
api file "{\"upload_id\":\"$UID1\",\"offset\":3,\"data\":\"QkJC\"}" upload_chunk >/dev/null
api file "{\"upload_id\":\"$UID1\",\"offset\":6,\"data\":\"Q0ND\"}" upload_chunk >/dev/null
chk "分片上传落盘" "$(api file "{\"upload_id\":\"$UID1\"}" upload_end | py 'd["size"]')" "9"
chk "上传内容" "$(cat "$TMP/work/up.bin")" "AAABBBCCC"
chk "下载分片" "$(python3 -c "import base64;print(base64.b64decode('$(api file "{\"path\":\"$TMP/work/up.bin\",\"offset\":0,\"limit\":4}" download_chunk | py 'd["data"]')').decode())")" "AAAB"
chk "打包" "$(api file "{\"paths\":[\"$TMP/work/seed.txt\",\"$TMP/work/d1\"],\"to\":\"$TMP/work/pack.tar.gz\"}" compress >/dev/null; ls "$TMP/work/pack.tar.gz" >/dev/null && echo y)" "y"
chk "解压到已存在目录" "$(api file "{\"path\":\"$TMP/work/pack.tar.gz\",\"to\":\"$TMP/work/sub\"}" extract >/dev/null; [ -f "$TMP/work/sub/seed.txt" ] && echo y)" "y"
chk "解压到不存在目录拒绝" "$(api file "{\"path\":\"$TMP/work/pack.tar.gz\",\"to\":\"$TMP/work/nope\"}" extract | py 'len(d["error"])>0')" "True"
chk "搜索" "$(api file "{\"path\":\"$TMP/work\",\"q\":\"seed\"}" search | py 'len(d["items"])>0')" "True"
chk "递归删除目录（默认进回收站）" "$(api file "{\"path\":\"$TMP/work/sub\",\"recursive\":true}" delete >/dev/null; [ -e "$TMP/work/sub" ] && echo still || echo gone)" "gone"
chk "删除后回收站有记录" "$(api file '{}' trash_list | py 'd["total"]')" "1"
chk "回收站可恢复" "$(api file '{}' trash_list | py 'd["rows"][0]["orig"]')" "$TMP/work/sub"
chk "permanent 直删不进回收站" "$(api file "{\"path\":\"$TMP/work/seed.txt\",\"permanent\":true}" delete >/dev/null; [ -e "$TMP/work/seed.txt" ] && echo still || echo gone)" "gone"
chk "permanent 不增加回收站条目" "$(api file '{}' trash_list | py 'd["total"]')" "1"
chk "受保护路径拒绝" "$(api file '{"path":"/etc"}' delete | py 'd["error"][:4]')" "路径超出"

echo "=== cron ==="
CL=$(api cron '{}' list)
chk "初始无任务" "$(printf '%s' "$CL" | py 'len(d["tasks"])')" "0"
chk "cron 可用（假 crontab）" "$(printf '%s' "$CL" | py 'd["cron"]')" "True"
SA=$(api cron '{"name":"备份","schedule":"0 3 * * *","cmd":"echo backup","enabled":true}' save)
CRON_ID=$(printf '%s' "$SA" | py 'd["id"]')
chk "保存返回 id" "${#CRON_ID}" "8"
has "crontab 写入标记行" "$(cat "$AMS_TEST_CRONTAB")" "# ams:$CRON_ID|备份"
has "crontab 保留用户行" "$(cat "$AMS_TEST_CRONTAB")" "user-job"
chk "非法表达式拒绝" "$(api cron '{"name":"x","schedule":"0 3 * *","cmd":"echo"}' save | py 'd["error"][:4]')" "cron"
chk "非法名称拒绝" "$(api cron '{"name":"a;b","schedule":"0 3 * * *","cmd":"echo"}' save | py 'len(d["error"])>0')" "True"
chk "命令含换行拒绝" "$(api cron '{"name":"x","schedule":"0 3 * * *","cmd":"echo a\nreboot"}' save | py 'len(d["error"])>0')" "True"
chk "停用后从 crontab 移除" "$(api cron "{\"id\":\"$CRON_ID\",\"enabled\":false}" toggle >/dev/null; grep -c "ams:$CRON_ID" "$AMS_TEST_CRONTAB" || true)" "0"
has "停用后保留用户行" "$(cat "$AMS_TEST_CRONTAB")" "user-job"
chk "启用后回到 crontab" "$(api cron "{\"id\":\"$CRON_ID\",\"enabled\":true}" toggle >/dev/null; grep -c "ams:$CRON_ID" "$AMS_TEST_CRONTAB")" "1"
chk "立即执行" "$(api cron "{\"id\":\"$CRON_ID\"}" run | py 'd["started"]')" "True"
sleep 1.2
has "日志有输出" "$(api cron "{\"id\":\"$CRON_ID\",\"lines\":50}" logs | py 'd["text"]')" "backup"
chk "日志缺 id 拒绝" "$(api cron '{"id":"../x"}' logs | py 'len(d["error"])>0')" "True"
chk "删除任务" "$(api cron "{\"id\":\"$CRON_ID\"}" delete >/dev/null; grep -c "ams:$CRON_ID" "$AMS_TEST_CRONTAB" || true)" "0"
chk "导出为空" "$(api cron '{}' export | py 'd["text"]')" ""

echo "=== monitor ==="
SN=$(api monitor '{}' snapshot)
chk "snapshot 有 cpu" "$(printf '%s' "$SN" | py 'isinstance(d["cpu"]["usage"],float)')" "True"
chk "snapshot 有 mem" "$(printf '%s' "$SN" | py 'd["mem"]["total"]>0')" "True"
chk "snapshot 有 top" "$(printf '%s' "$SN" | py 'len(d["top"])>0')" "True"
chk "snapshot 有 ports" "$(printf '%s' "$SN" | py 'isinstance(d["ports"],list)')" "True"
chk "sample 落盘" "$(api monitor '{}' sample | py 'd["point"]["mem"]>=0')" "True"
chk "history 读到 1 点" "$(api monitor '{}' history | py 'len(d["points"])')" "1"
chk "usage" "$(api monitor "{\"path\":\"$TMP\"}" usage | py 'd["pct"]>=0')" "True"
chk "usage 相对路径拒绝" "$(api monitor '{"path":"etc"}' usage | py 'len(d["error"])>0')" "True"

echo "---- 结果：$PASS 通过 / $FAIL 失败 ----"
[ "$FAIL" -eq 0 ]
