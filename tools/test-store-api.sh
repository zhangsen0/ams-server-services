#!/usr/bin/env bash
# 软件商店 API 测试：造假 prefix / 假 apt，构造恶意 tar 包验证拒绝逻辑。
set -uo pipefail
cd "$(dirname "$0")/.."
TMP=$(mktemp -d)
export AMS_CONF_DIR=$TMP/conf
export AMS_LOG_DIR=$TMP/log
export AMS_PREFIX=$TMP/opt
mkdir -p "$AMS_CONF_DIR/plugins/store/pkgs" "$AMS_LOG_DIR" "$AMS_PREFIX/plugins" "$TMP/bin" "$TMP/src"
# 假 apt-get：只记录参数，不真装
APT_LOG=$TMP/apt.log
: > "$APT_LOG"
cat > "$TMP/bin/apt-get" <<EOF
#!/bin/sh
echo "\$*" >> "$APT_LOG"
exit 0
EOF
chmod +x "$TMP/bin/apt-get"
# 双保险：即使 PATH 被绕，也绝不调用真 apt-get（真装包会污染宿主机）
export AMS_APT_BIN=$TMP/bin/apt-get
# 假 nginx 二进制，让组件「已装」分支可测
printf '#!/bin/sh\necho "nginx version: nginx/1.30.8"\n' > "$TMP/bin/nginx"
chmod +x "$TMP/bin/nginx"
PATH="$TMP/bin:$PATH"
export PATH

API="python3 plugins/store/api.py"
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf '  \033[32mok\033[0m   %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m %s\n      %s\n' "$1" "${2:-}"; }
check()  { if printf '%s' "$2" | grep -q -- "$3"; then ok "$1"; else bad "$1" "期望含：$3；实际：$(printf '%s' "$2" | head -c 240)"; fi; }
reject() { if printf '%s' "$2" | grep -q '"error"'; then ok "$1"; else bad "$1" "期望 error；实际：$(printf '%s' "$2" | head -c 240)"; fi; }
ep() { printf '%s' "${2:-{\}}" | timeout 60 $API "$1" 2>&1; }

# ---- 造包：legit / 各色恶意
python3 - "$TMP" <<'PY'
import io, os, sys, tarfile
tmp = sys.argv[1]
def mk(name, members):
    path = os.path.join(tmp, "src", name)
    with tarfile.open(path, "w:gz") as tar:
        for m in members:
            data, typ, arc = m
            ti = tarfile.TarInfo(arc)
            if typ == "dir":
                ti.type = tarfile.DIRTYPE; ti.mode = 0o755
                tar.addfile(ti)
            elif typ == "sym":
                ti.type = tarfile.SYMTYPE; ti.linkname = data; ti.mode = 0o777
                tar.addfile(ti)
            else:
                blob = data.encode() if isinstance(data, str) else data
                ti.size = len(blob); ti.mode = 0o644
                tar.addfile(ti, io.BytesIO(blob))
    return path
meta = '{"id":"demoa","name":"演示插件","version":"0.1.0","install":{"kind":"cmd","form":[{"key":"x"}]}}'
mk("legit.tar.gz", [
    ("", "dir", "demoa"),
    (meta, "file", "demoa/plugin.json"),
    ("#!/bin/sh\necho hi\n", "file", "demoa/run.sh"),
    ("<h1>demo</h1>", "file", "demoa/ui/index.html"),
])
mk("traverse.tar.gz", [(meta, "file", "demoa/plugin.json"), ("x", "file", "demoa/../../etc/evil")])
mk("symlink.tar.gz", [(meta, "file", "demoa/plugin.json"), ("/etc/passwd", "sym", "demoa/link")])
mk("twotop.tar.gz", [(meta, "file", "demoa/plugin.json"), ("x", "file", "other/x.txt")])
mk("badid.tar.gz", [('{"id":"zzz","name":"x","version":"1"}', "file", "demoa/plugin.json")])
mk("nometa.tar.gz", [("x", "file", "demoa/readme.txt")])
mk("noform.tar.gz", [('{"id":"demob","name":"无表单","version":"1.0.0","install":{"kind":"cmd"}}', "file", "demob/plugin.json"),
                     ("#!/bin/sh\nexit 0\n", "file", "demob/run.sh")])
PY

echo "== status / components"
r=$(ep status); check "status 有 prefix" "$r" "\"prefix\": \"$AMS_PREFIX\""
check "status 组件总数 10" "$r" '"components_total": 10'
r=$(ep components); check "components 列出 nginx" "$r" 'nginx'
check "nginx 已装（假二进制）" "$r" '"installed": true'
check "组件带磁盘代价" "$r" '"size_mb"'
check "组件带内存建议" "$r" '"mem":'
check "components 有磁盘可用" "$r" '"disk_free_mb"'

echo "== component_install"
r=$(ep component_install '{"id":"redis"}'); check "未装组件走 apt" "$r" '"ok": true'
check "apt-get 被调用" "$(cat "$APT_LOG")" 'install'
check "apt 参数含 -y" "$(cat "$APT_LOG")" '\-y'
r=$(ep component_install '{"id":"nginx"}'); check "已装组件跳过" "$r" '"skipped": true'
r=$(ep component_install '{"id":"../../bin/sh"}'); reject "组件 id 白名单" "$r"
r=$(ep component_install '{}'); reject "缺 id 报错" "$r"

echo "== packages 扫描"
cp "$TMP/src/legit.tar.gz" "$AMS_CONF_DIR/plugins/store/pkgs/"
r=$(ep packages); check "扫描到 legit 包" "$r" 'legit.tar.gz'
check "包有大小" "$r" '"size_h"'
check "列出扫描目录" "$r" 'packages'

echo "== package_install 恶意包拒绝"
for f in traverse symlink twotop badid nometa; do
    r=$(ep package_install "{\"path\":\"$TMP/src/$f.tar.gz\"}")
    reject "$f 被拒" "$r"
done
check "traverse 提到非法路径" "$(ep package_install "{\"path\":\"$TMP/src/traverse.tar.gz\"}")" '非法路径'
check "symlink 提到文件类型" "$(ep package_install "{\"path\":\"$TMP/src/symlink.tar.gz\"}")" '文件类型'
check "twotop 提到顶层目录" "$(ep package_install "{\"path\":\"$TMP/src/twotop.tar.gz\"}")" '顶层目录'
check "badid 提到 id" "$(ep package_install "{\"path\":\"$TMP/src/badid.tar.gz\"}")" 'id'
check "nometa 提到 plugin.json" "$(ep package_install "{\"path\":\"$TMP/src/nometa.tar.gz\"}")" 'plugin.json'
r=$(ep package_install '{"path":"/nonexistent.tar.gz"}'); reject "不存在的包报错" "$r"
r=$(ep package_install '{"path":"/etc/passwd"}'); reject "非 tar 后缀报错" "$r"
if [ ! -d "$AMS_PREFIX/plugins/demoa" ]; then ok "被拒的包没落地"; else bad "被拒的包没落地" "demoa 目录竟然存在"; fi
if [ ! -d "$AMS_PREFIX/plugins/etc" ]; then ok "没解出 etc 目录"; else bad "没解出 etc 目录"; fi

echo "== package_install 正常"
r=$(ep package_install "{\"path\":\"$TMP/src/legit.tar.gz\"}")
check "安装成功" "$r" '"ok": true'
check "文件数 3" "$r" '"files": 3'
check "有 form 则提示手装" "$r" '点「安装」'
[ -f "$AMS_PREFIX/plugins/demoa/plugin.json" ] && ok "plugin.json 落地" || bad "plugin.json 落地"
[ -x "$AMS_PREFIX/plugins/demoa/run.sh" ] && ok "run.sh 可执行" || bad "run.sh 可执行"
if [ -z "$(ls -d "$AMS_PREFIX"/plugins/demoa.part* 2>/dev/null)" ]; then ok "无 .part 残留"; else bad "无 .part 残留"; fi
r=$(ep packages); check "已装插件列表含 demoa" "$r" '"id": "demoa"'

echo "== 覆盖保护"
r=$(ep package_install "{\"path\":\"$TMP/src/legit.tar.gz\"}"); reject "重复安装被拒" "$r"
check "提示 force" "$r" 'force'
r=$(ep package_install "{\"path\":\"$TMP/src/legit.tar.gz\",\"force\":true}"); reject "force 无确认被拒" "$r"
r=$(ep package_install "{\"path\":\"$TMP/src/legit.tar.gz\",\"force\":true,\"confirm\":\"demoa\"}")
check "force+确认可覆盖" "$r" '"ok": true'

echo "== 无表单插件自动 install"
r=$(ep package_install "{\"path\":\"$TMP/src/noform.tar.gz\"}")
check "自动跑 run.sh install" "$r" '已自动执行'

echo "== 上传"
B64=$(base64 -w0 "$TMP/src/legit.tar.gz")
r=$(ep upload "{\"name\":\"up1.tar.gz\",\"data\":\"$B64\"}")
check "上传成功" "$r" '"ok": true'
[ -f "$AMS_CONF_DIR/plugins/store/pkgs/up1.tar.gz" ] && ok "上传文件落地" || bad "上传文件落地"
r=$(ep upload '{"name":"x.tar.gz","data":"!!!notb64!!!"}'); reject "非法 base64 被拒" "$r"
r=$(ep upload '{"name":"x.zip","data":"aGk="}'); reject "非法后缀被拒" "$r"
r=$(ep upload '{"name":"../evil.tar.gz","data":"aGk="}')
check "穿越文件名被压成 basename" "$r" 'pkgs/evil.tar.gz' 
BIG=$(head -c 720000 /dev/zero | base64 -w0 2>/dev/null || true)
if [ -n "$BIG" ]; then r=$(ep upload "{\"name\":\"big.tar.gz\",\"data\":\"$BIG\"}"); reject "超大上传被拒" "$r"; fi

echo "== 卸载"
r=$(ep package_remove '{"id":"demoa"}'); reject "缺确认被拒" "$r"
r=$(ep package_remove '{"id":"demoa","confirm":"demoa"}')
check "卸载成功" "$r" '"ok": true'
if [ ! -d "$AMS_PREFIX/plugins/demoa" ]; then ok "目录已移走"; else bad "目录已移走"; fi
if [ -n "$(ls "$AMS_CONF_DIR"/plugins/store/trash/demoa-* 2>/dev/null)" ]; then ok "进 trash 可恢复"; else bad "进 trash 可恢复"; fi
r=$(ep package_remove '{"id":"demoa","confirm":"demoa"}'); reject "重复卸载报错" "$r"
r=$(ep package_remove '{"id":"../opt","confirm":"../opt"}'); reject "非法 id 被拒" "$r"

echo "== 未知端点"
r=$(ep nosuch); reject "未知端点报错" "$r"

echo
printf '通过 %d，失败 %d\n' "$PASS" "$FAIL"
if [ "$FAIL" -gt 0 ]; then echo "临时目录保留：$TMP"; exit 1; fi
rm -rf "$TMP"
