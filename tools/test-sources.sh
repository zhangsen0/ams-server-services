#!/usr/bin/env bash
# 内核源单元测试（离线、无网络）：用假二进制验证「选源 → 下载/复制 → sha256 校验 → 落盘 → --require 过滤」
# 用法：bash tools/test-sources.sh [--live]
#   --live  额外跑一次真实私有 release 下载（需要 AMS_TEST_TOKEN 与网络）
set -uo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
FAIL=0
PASSED=0

cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT

ok()   { PASSED=$((PASSED+1)); echo "ok   $*"; }
bad()  { FAIL=$((FAIL+1)); echo "FAIL $*"; }

case "$(uname -m)" in
    x86_64|amd64)  ARCH=amd64 ;;
    aarch64|arm64) ARCH=arm64 ;;
    *)             ARCH="$(uname -m)" ;;
esac

P="$TMP/prefix"
mkdir -p "$P/lib" "$P/bin" "$TMP/home" "$TMP/conf" "$TMP/offline" "$TMP/et"
install -m 0755 "$SRC/bin/ams" "$P/bin/ams"
install -m 0644 "$SRC/lib/protocols.tsv" "$SRC/lib/gh_fetch.sh" "$SRC/lib/easytier-install.sh" "$P/lib/"
# 测试用清单：sha256 列留空，改用同目录 .sha256（避免假文件与真实哈希冲突）
awk -F'\t' 'BEGIN{OFS="\t"} /^#/||NF<5{print;next}{$6="";print}' "$SRC/lib/binaries.tsv" > "$P/lib/binaries.tsv"

ams() { # 在隔离环境里跑 ams
    AMS_PREFIX="$P" AMS_SOURCES_ENV="$TMP/conf/sources.env" AMS_CONF="$TMP/conf/nodes.env" \
    AGS_HOME="$TMP/home" ET_HOME="$TMP/et" "$P/bin/ams" "$@"
}

# ---- 造离线文件 ----
mk() { printf 'FAKE-BIN-%s\n' "$1" > "$TMP/offline/$1"; chmod 644 "$TMP/offline/$1"; }
mk "xray-$ARCH"
mk "sing-box-$ARCH"
mk "cloudflared-linux-$ARCH"
python3 - "$TMP/offline" "$ARCH" <<'PY'
import sys, zipfile, os
d, arch = sys.argv[1], sys.argv[2]
root = "easytier-linux-%s" % ("x86_64" if arch == "amd64" else "aarch64")
p = os.path.join(d, "easytier-linux-%s.zip" % ("x86_64" if arch == "amd64" else "aarch64"))
with zipfile.ZipFile(p, "w") as z:
    z.writestr(root + "/easytier-core", "FAKE-CORE")
    z.writestr(root + "/easytier-cli", "FAKE-CLI")
PY
sha() { sha256sum "$1" | awk '{print $1}'; }
for f in "xray-$ARCH" "sing-box-$ARCH" "cloudflared-linux-$ARCH" "easytier-linux-$([ "$ARCH" = amd64 ] && echo x86_64 || echo aarch64).zip"; do
    sha "$TMP/offline/$f" > "$TMP/offline/$f.sha256"
done
printf "%s  %s\n" "$(sha "$TMP/offline/xray-$ARCH")" "$TMP/offline/xray-$ARCH" > "$TMP/offline/xray-$ARCH.sha256"

cat > "$TMP/conf/sources.env" <<EOF
AMS_SOURCE_DEFAULT='offline'
AMS_SOURCE_OFFLINE_DIR='$TMP/offline'
EOF

# ---- 1. bins list 能认默认源与就位状态 ----
out="$(ams bins list 2>&1)"
[[ "$out" == *"默认内核源：offline"* ]] && ok "bins list 显示默认源" || bad "bins list 默认源：$out"
[[ "$out" == *"缺失"* ]] && ok "bins list 标记缺失" || bad "bins list 缺失标记"

# ---- 2. --require 过滤：只放 xray ----
out="$(ams bins stage --source offline --require xray 2>&1)"
[[ -f "$TMP/home/xray" ]] && ok "--require xray 落盘" || bad "--require xray 未落盘：$out"
[[ ! -f "$TMP/home/sing-box" ]] && ok "--require 未越界安装 sing-box" || bad "--require 放多了 sing-box"
[[ ! -f "$TMP/home/cloudflared" ]] && ok "--require 未越界安装 cloudflared" || bad "--require 放多了 cloudflared"

# ---- 3. 已存在则跳过，不覆盖 ----
printf 'LOCAL-MODIFIED\n' > "$TMP/home/xray"
out="$(ams bins stage --source offline --require xray 2>&1)"
[[ "$(cat "$TMP/home/xray")" == "LOCAL-MODIFIED" ]] && ok "已存在不覆盖" || bad "已存在被覆盖：$out"

# ---- 4. sha256 不符必须拒绝 ----
rm -f "$TMP/home/cloudflared"
printf 'TAMPERED\n' > "$TMP/offline/cloudflared-linux-$ARCH"
out="$(ams bins stage --source offline --require cloudflared 2>&1)"; rc=$?
[[ $rc -ne 0 && "$out" == *"sha256 校验失败"* ]] && ok "sha256 不符被拒" || bad "sha256 不符未拒（rc=$rc）：$out"
[[ ! -f "$TMP/home/cloudflared" ]] && ok "校验失败不落盘" || bad "校验失败仍落盘"
sha "$TMP/offline/cloudflared-linux-$ARCH" > "$TMP/offline/cloudflared-linux-$ARCH.sha256"

# ---- 5. 缺文件必须报错，不回退 ----
mv "$TMP/offline/sing-box-$ARCH" "$TMP/offline/sing-box.bak"
out="$(ams bins stage --source offline --require sing-box 2>&1)"; rc=$?
[[ $rc -ne 0 && "$out" == *"缺少 sing-box-$ARCH"* ]] && ok "离线缺文件报错" || bad "离线缺文件未报错（rc=$rc）：$out"
mv "$TMP/offline/sing-box.bak" "$TMP/offline/sing-box-$ARCH"

# ---- 5b. 清单里钉死的 sha256 优先级高于 .sha256，且必须强制 ----
cp "$P/lib/binaries.tsv" "$P/lib/binaries.tsv.bak"
awk -F'\t' -v OFS='\t' '$1=="cloudflared"{$6="0000000000000000000000000000000000000000000000000000000000000000"} {print}' \
    "$P/lib/binaries.tsv.bak" > "$P/lib/binaries.tsv"
rm -f "$TMP/home/cloudflared"
out="$(ams bins stage --source offline --require cloudflared 2>&1)"; rc=$?
[[ $rc -ne 0 && "$out" == *"sha256 校验失败"* ]] && ok "清单钉死 sha 优先强制" || bad "清单 sha 未生效（rc=$rc）：$out"
mv "$P/lib/binaries.tsv.bak" "$P/lib/binaries.tsv"

# ---- 6. 没有 sha256 时告警但继续 ----
rm -f "$TMP/offline/sing-box-$ARCH.sha256" "$TMP/home/sing-box"
out="$(ams bins stage --source offline --require sing-box 2>&1)"; rc=$?
[[ $rc -eq 0 && "$out" == *"未固定 sha256"* && -f "$TMP/home/sing-box" ]] && ok "无 sha 告警但安装" || bad "无 sha 行为异常（rc=$rc）：$out"

# ---- 7. EasyTier zip 解包 ----
out="$(ams bins stage --source offline --require easytier 2>&1)"; rc=$?
if [[ $rc -eq 0 && -x "$TMP/et/bin/easytier-core" && -x "$TMP/et/bin/easytier-cli" ]]; then
    ok "easytier zip 解包出 core+cli"
else
    bad "easytier zip 解包失败（rc=$rc）：$out"
fi

# ---- 8. 未配置地址的源直接报错，不回退上游 ----
cat > "$TMP/conf/sources.env" <<EOF
AMS_SOURCE_DEFAULT='custom'
AMS_SOURCE_CUSTOM_BASE=''
EOF
rm -f "$TMP/home/sing-box"
out="$(ams bins stage --source custom --require sing-box 2>&1)"; rc=$?
[[ $rc -ne 0 && "$out" == *"未配置地址"* ]] && ok "未配置的自定义源报错" || bad "未配置源未报错（rc=$rc）：$out"

# ---- 9. 未知源名报错 ----
out="$(ams bins stage --source nosuch --require xray 2>&1)"; rc=$?
[[ $rc -ne 0 && "$out" == *"未知内核源"* ]] && ok "未知源名报错" || bad "未知源名未报错（rc=$rc）：$out"

# ---- 10. upstream 源直接跳过（交给 argosbx）----
out="$(ams bins stage --source upstream 2>&1)"; rc=$?
[[ $rc -eq 0 ]] && ok "upstream 源直接跳过" || bad "upstream 源异常（rc=$rc）：$out"

# ---- 11. 离线目录不存在报错 ----
out="$(ams bins stage --source /nonexistent/dir --require xray 2>&1)"; rc=$?
[[ $rc -ne 0 && "$out" == *"目录不存在"* ]] && ok "离线目录不存在报错" || bad "目录检查缺失（rc=$rc）：$out"

# ---- 12. --live：真实私有 release ----
if [[ "${1:-}" == "--live" ]]; then
    TOK="${AMS_TEST_TOKEN:-}"
    if [[ -z "$TOK" ]]; then
        echo "skip  --live（未设置 AMS_TEST_TOKEN）"
    else
        cat > "$TMP/conf/sources.env" <<EOF
AMS_SOURCE_DEFAULT='custom'
AMS_SOURCE_CUSTOM_BASE='https://github.com/zhangsen0/ams-server-services/releases/download/bins-v1'
AMS_SOURCE_TOKEN='$TOK'
EOF
        rm -rf "$TMP/home2"; mkdir -p "$TMP/home2"
        out="$(AMS_PREFIX="$P" AMS_SOURCES_ENV="$TMP/conf/sources.env" AGS_HOME="$TMP/home2" ET_HOME="$TMP/et2" "$P/bin/ams" bins stage --source custom --require xray 2>&1)"; rc=$?
        [[ $rc -eq 0 && -x "$TMP/home2/xray" ]] && ok "私有 release 下载+校验（$ARCH）" || bad "私有 release 失败（rc=$rc）：$out"
        rm -rf "$TMP/et2"
    fi
fi

echo "-----"
echo "通过 $PASSED，失败 $FAIL"
(( FAIL == 0 )) || exit 1
