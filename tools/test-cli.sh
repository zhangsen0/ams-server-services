#!/usr/bin/env bash
# CLI 回归：ams 命令树、参数校验、错误路径（全部在临时夹具里，不动 /opt/ams 与系统）
# 用法：bash tools/test-cli.sh
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

P="$TMP/prefix"
mkdir -p "$P/bin" "$P/lib" "$P/panel" "$P/plugins" "$TMP/conf" "$TMP/log" "$TMP/home"
cp -a "$SRC/bin/ams" "$P/bin/ams"
cp -a "$SRC/lib/." "$P/lib/"
cp -a "$SRC/panel/." "$P/panel/"
cp -a "$SRC/vendor" "$P/vendor"
cp -a "$SRC/VERSION" "$P/VERSION"
chmod 0755 "$P/bin/ams"
printf "AMS_PROTOCOLS='hypt'\nAMS_PORTS='hypt=25683'\nAMS_NAME=''\nAMS_ARGO=''\nAMS_WARP=''\nAMS_UUID='11111111-2222-3333-4444-555555555555'\n" \
    >"$TMP/conf/nodes.env"
printf "PANEL_PORT=26220\nPANEL_USER=admin\nAMS_PUBLIC_HOST=example.com\n" >"$TMP/conf/panel.env"

export AMS_PREFIX="$P"
export AMS_CONF="$TMP/conf/nodes.env"
export AMS_LOG_DIR="$TMP/log"
export AMS_PANEL_ENV="$TMP/conf/panel.env"
export AMS_ET_ENV="$TMP/conf/easytier.env"
export AMS_SOURCES_ENV="$TMP/conf/sources.env"
export AGS_HOME="$TMP/home/agsbx"
mkdir -p "$AGS_HOME"
echo 25683 >"$AGS_HOME/port_hy2"   # argosbx 部署后生成的真实端口文件（port_file 列）
AMS="$P/bin/ams"

fail=0
ok() { echo "ok   $*"; }
bad() { echo "FAIL $*"; fail=1; }

run_ok() { # 描述 命令...
    local desc="$1"; shift
    if out=$("$@" 2>&1); then ok "$desc"; else bad "$desc（exit $?）：$(echo "$out" | head -3)"; fi
}
run_fail() { # 描述 命令...
    local desc="$1"; shift
    if out=$("$@" 2>&1); then bad "$desc（本应失败却成功）"; else ok "$desc"; fi
}
has() { # 描述 文本 关键字
    if [[ "$2" == *"$3"* ]]; then ok "$1"; else bad "$1（缺 $3）"; fi
}

# ---- 命令树与帮助
out=$("$AMS" help 2>&1) || true
for k in status deploy nodes sub logs panel et rm bins upgrade uninstall version; do
    has "help 列出 $k" "$out" "$k"
done
for gone in "easytier-install" "easytier-remove" "nodes-remove" "argo-remove" "warp-remove" "ams apply"; do
    if [[ "$out" == *"$gone"* ]]; then bad "help 仍含旧命令 $gone"; else ok "help 无旧命令 $gone"; fi
done

run_ok "ams version" "$AMS" version
run_ok "ams（无参数）" "$AMS"
out=$("$AMS" 2>&1) || true
has "无参数=状态页" "$out" "AMS 小服务器节点状态"
run_ok "ams status" "$AMS" status
run_ok "ams nodes" "$AMS" nodes
out=$("$AMS" status 2>&1) || true
has "status 显示已配置节点" "$out" "hypt"

# ---- 错误路径
run_fail "未知命令报错" "$AMS" nosuchcmd
run_fail "rm 未知组件报错" "$AMS" rm foo --yes
run_fail "rm 缺组件名报错" "$AMS" rm
run_fail "panel port 非数字报错" "$AMS" panel port abc
run_fail "panel port 越界报错" "$AMS" panel port 70000
run_fail "sub 无参数报错" "$AMS" sub
run_fail "deploy 未知协议报错" "$AMS" deploy --protocols nosuch --dry-run

# ---- 部署 dry-run（不写盘）
if out=$("$AMS" deploy --protocols vlpt,hypt --dry-run 2>&1); then ok "deploy --dry-run"; else bad "deploy --dry-run 失败：$(echo "$out" | tail -3)"; fi
has "dry-run 打印端口" "$out" "hypt=25683"

# ---- panel / logs 只读路径
out=$("$AMS" panel 2>&1) || true
has "panel 显示访问地址" "$out" "26220"
out=$("$AMS" logs nosuch 1 2>&1) || true
has "logs 未知服务给提示" "$out" "没有可用日志"

if (( fail )); then
    echo "---- 失败 ----"
    exit 1
fi
echo "全部通过"
