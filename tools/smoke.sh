#!/usr/bin/env bash
# 面板接口冒烟：用临时环境拉起本地面板，逐个请求关键接口，任何 5xx 即失败。
# 用途：改 panel.py 后先跑这个，避免「方法被误删」类回归（设置页 500 事故）。
# 用法：bash tools/smoke.sh   （不写系统目录，不动 /opt/ams，不联网）
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
PORT="${SMOKE_PORT:-18997}"
PASS="smokepass123"
SALT="$(date +%s | sha256sum | cut -c1-16)"
HASH="sha256\$${SALT}\$$(printf '%s%s' "$SALT" "$PASS" | sha256sum | cut -d' ' -f1)"
PID=""
# 隔离哨兵：本机若原本没有 /etc/ams，跑完必须仍不存在（有遗留说明某处用了默认 confdir）
ETC_AMS_PRE=0; [[ -d /etc/ams ]] && ETC_AMS_PRE=1

cleanup() {
    [[ -n "$PID" ]] && kill "$PID" 2>/dev/null || true
    rm -rf "$TMP"
    if [[ "$ETC_AMS_PRE" == "0" && -d /etc/ams ]]; then
        echo "WARN 测试过程创建了 /etc/ams（默认 confdir 泄漏），已清理：$(find /etc/ams -mindepth 1 | tr '\n' ' ')"
        rm -rf /etc/ams
    fi
}
trap cleanup EXIT

mkdir -p "$TMP/home" "$TMP/conf" "$TMP/log" "$TMP/prefix" "$TMP/conf/plugins"
cp -a "$SRC/plugins" "$TMP/prefix/plugins"
cp -a "$SRC/panel" "$TMP/prefix/panel"
cp -a "$SRC/VERSION" "$TMP/prefix/VERSION"
cp -a "$SRC/lib" "$TMP/prefix/lib"
cp -a "$SRC/bin" "$TMP/prefix/bin"
chmod -R 0755 "$TMP/prefix/bin"
printf "AMS_PROTOCOLS='hypt'\nAMS_PORTS='hypt=25683'\nAMS_NAME=''\nAMS_ARGO=''\nAMS_WARP=''\n" > "$TMP/conf/nodes.env"

cat > "$TMP/panel.env" <<EOF
PANEL_BIND=127.0.0.1
PANEL_PORT=$PORT
PANEL_USER=admin
PANEL_PASS_HASH='$HASH'
SESSION_SECRET=smoke-secret-0123456789abcdef
SUB_TOKEN=smoketoken
AMS_DRY_RUN=1
AMS_HOME=$TMP/home
AMS_CONF=$TMP/conf/nodes.env
AMS_SOURCES_ENV=$TMP/sources.env
AMS_PLUGIN_ENV_DIR=$TMP/conf/plugins
ET_ENV=$TMP/conf/easytier.env
EOF

AMS_PREFIX="$TMP/prefix" AMS_PANEL_ENV="$TMP/panel.env" AMS_TOTP_FILE="$TMP/panel-totp.json" \
    python3 "$SRC/panel/panel.py" > "$TMP/panel.log" 2>&1 &
PID=$!
BASE="http://127.0.0.1:$PORT"
for _ in $(seq 1 60); do
    curl -s -m 1 -o /dev/null "$BASE/login" && break
    sleep 0.25
done

JAR="$TMP/cookies"
code=$(curl -s -m 5 -c "$JAR" -o /dev/null -w '%{http_code}' -d "password=$PASS" "$BASE/login")
[[ "$code" == "303" ]] || { echo "登录失败（$code）"; exit 1; }

fail=0
check() {
    local path="$1" want="${2:-200}" got
    got=$(curl -s -m 8 -b "$JAR" -o "$TMP/body" -w '%{http_code}' "$BASE$path")
    if [[ "$got" != "$want" ]]; then
        echo "FAIL $path 期望 $want 实际 $got：$(head -c 120 "$TMP/body")"
        fail=1
    else
        echo "ok   $path ($got)"
    fi
}

for path in /api/status /api/settings /api/sources /api/services /api/plugins /api/nodes \
            "/api/logs?name=panel&lines=2" /api/job /api/relay /api/relay/detail \
            /api/relay/config /api/relay/health "/api/plugin/logs?id=argo&i=0&lines=2" \
            "/api/plugin/settings?id=cf-tunnel" /api/firewall; do
    check "$path"
done
check "/api/logs?name=nope" 400
check "/api/plugin/logs?id=nope" 400
check "/api/market" 404

# ---- 内核源：读写配置 + 非法输入拒绝 ----
json() { python3 -c "import json,sys;d=json.load(sys.stdin);print($1)" 2>/dev/null || echo ERR; }

# 概览：本机 IP 字段（public_ip 走缓存后台刷新，可能首帧为空，但字段必须在）
ip_fields=$(curl -s -m 8 -b "$JAR" "$BASE/api/status" | json "'public_ip' in d and isinstance(d.get('ips'),list) and isinstance(d.get('ip'),str)")
[[ "$ip_fields" == "True" ]] && echo "ok   status 含 public_ip / ips / ip" || { echo "FAIL status IP 字段：$ip_fields"; fail=1; }

src_json=$(curl -s -m 8 -b "$JAR" "$BASE/api/settings" | json "len(d.get('sources',{}).get('items',[]))")
[[ "$src_json" == "3" ]] && echo "ok   settings.sources.items=3" || { echo "FAIL settings.sources.items=$src_json"; fail=1; }
src_form=$(curl -s -m 8 -b "$JAR" "$BASE/api/sources" | json "','.join(f['key'] for f in d.get('form',[]))+('|'+str('show_if' in d['form'][1]))+'|'+str(d.get('accelerator'))")
[[ "$src_form" == "default,custom,offline,accelerator|True|https://gh-proxy.com/#\${ams-url}" ]] \
  && echo "ok   内核源表单 schema + show_if 级联 + 加速代理默认值" \
  || { echo "FAIL 内核源表单 schema：$src_form"; fail=1; }

csrf=$(curl -s -m 8 -b "$JAR" "$BASE/" | grep -o 'const CSRF="[^"]*"' | cut -d'"' -f2)
post_src() { # json -> http code, body in $TMP/body
    curl -s -m 8 -b "$JAR" -o "$TMP/body" -w '%{http_code}' -X POST "$BASE/api/sources" \
        -H "Content-Type: application/json" -H "X-CSRF: $csrf" -d "$1"
}

code=$(post_src '{"default":"custom","custom":"https://example.com/c2"}')
if [[ "$code" == "200" ]] && grep -q "AMS_SOURCE_CUSTOM_BASE='https://example.com/c2'" "$TMP/sources.env"; then
    echo "ok   POST /api/sources 写入"
else
    echo "FAIL POST /api/sources 写入（$code）$(head -c 120 "$TMP/body")"; fail=1
fi
[[ "$(stat -c '%a' "$TMP/sources.env")" == "600" ]] && echo "ok   sources.env 权限 600" || { echo "FAIL sources.env 权限 $(stat -c '%a' "$TMP/sources.env")"; fail=1; }

grep -q "AMS_SOURCE_TOKEN" "$TMP/sources.env" && { echo "FAIL 仍写入 token"; fail=1; } || echo "ok   不写 token（仅公开仓库）"

# 加速代理：模板写入 + 非法值 400
code=$(post_src '{"accelerator":"https://gh-proxy.com?url=${ams-url}"}')
if [[ "$code" == "200" ]] && grep -q "AMS_ACCEL_TEMPLATE='https://gh-proxy.com?url=\${ams-url}'" "$TMP/sources.env"; then
    echo "ok   加速代理模板写入"
else
    echo "FAIL 加速代理模板写入（$code）$(head -c 160 "$TMP/body")"; fail=1
fi
acc_json=$(curl -s -m 8 -b "$JAR" "$BASE/api/sources" | json "d.get('accelerator')")
[[ "$acc_json" == 'https://gh-proxy.com?url=${ams-url}' ]] && echo "ok   加速代理回显" || { echo "FAIL 加速代理回显：$acc_json"; fail=1; }
code=$(post_src '{"accelerator":"javascript:alert(1)"}')
[[ "$code" == "400" ]] && echo "ok   加速代理非法值 400" || { echo "FAIL 加速代理非法值应 400，得 $code"; fail=1; }
code=$(post_src '{"accelerator":"off"}')
[[ "$code" == "200" ]] && grep -q "AMS_ACCEL_TEMPLATE='off'" "$TMP/sources.env" && echo "ok   加速代理可关闭（off）" \
  || { echo "FAIL 加速代理 off 写入（$code）$(head -c 160 "$TMP/body")"; fail=1; }
amsc_en=$(bash -c 'set -a; . "$1"; set +a; . "$2"; accel_url https://github.com/a/b.zip' _ "$TMP/sources.env" "$PWD/lib/accel.sh")
[[ "$amsc_en" == "https://github.com/a/b.zip" ]] && echo "ok   accel off 时原样返回" || { echo "FAIL accel off：$amsc_en"; fail=1; }
code=$(post_src '{"accelerator":"https://gh-proxy.com/#${ams-url}"}')
acc_def=$(bash -c 'set -a; . "$1"; set +a; . "$2"; accel_url https://github.com/a/b.zip' _ "$TMP/sources.env" "$PWD/lib/accel.sh")
[[ "$acc_def" == "https://gh-proxy.com/https://github.com/a/b.zip" ]] && echo "ok   accel 默认模板替换（# 归一化为路径）" || { echo "FAIL accel 默认：$acc_def"; fail=1; }
acc_skip=$(bash -c 'set -a; . "$1"; set +a; . "$2"; accel_url https://example.com/x.zip' _ "$TMP/sources.env" "$PWD/lib/accel.sh")
[[ "$acc_skip" == "https://example.com/x.zip" ]] && echo "ok   accel 非 GitHub 不改写" || { echo "FAIL accel 非 GitHub：$acc_skip"; fail=1; }

code=$(post_src '{"default":"nope"}')
[[ "$code" == "400" ]] && echo "ok   非法默认源被拒（400）" || { echo "FAIL 非法默认源未拒（$code）"; fail=1; }
code=$(post_src '{"default":"self"}')
[[ "$code" == "400" ]] && echo "ok   已删除的 self 源被拒（400）" || { echo "FAIL self 源未拒（$code）"; fail=1; }
code=$(post_src '{"custom":"ftp://x/y"}')
[[ "$code" == "400" ]] && echo "ok   非法地址被拒（400）" || { echo "FAIL 非法地址未拒（$code）"; fail=1; }
code=$(post_src '{"custom":"https://x/y'"'"'; rm -rf /"}')
[[ "$code" == "400" ]] && echo "ok   含引号命令注入被拒（400）" || { echo "FAIL 注入未拒（$code）"; fail=1; }
code=$(post_src '{"token":"ghp_x"}')
[[ "$code" == "400" ]] && echo "ok   未知字段 token 被拒（400）" || { echo "FAIL 未知字段未拒（$code）"; fail=1; }

# ---- 插件：capabilities / requires 强校验 / settings 读写 ----
post_api() { # path json -> http code, body in $TMP/body
    curl -s -m 15 -b "$JAR" -o "$TMP/body" -w '%{http_code}' -X POST "$BASE$1" \
        -H "Content-Type: application/json" -H "X-CSRF: $csrf" -d "$2"
}
api_get() { curl -s -m 8 -b "$JAR" "$BASE$1"; }
api_get_code() { curl -s -m 8 -b "$JAR" -o /dev/null -w '%{http_code}' "$BASE$1"; }

caps_n=$(api_get /api/plugins | json "[len(p.get('capabilities') or []) for p in d['items'] if p['id']=='cf-tunnel'][0]")
[[ "${caps_n:-0}" -ge 3 ]] && echo "ok   cf-tunnel capabilities=$caps_n" || { echo "FAIL cf-tunnel capabilities=$caps_n"; fail=1; }
extra=$(api_get /api/plugins | json "sum(1 for p in d['items'] if not p.get('capabilities'))")
[[ "$extra" == "0" ]] && echo "ok   22 个插件全部声明 capabilities" || { echo "FAIL $extra 个插件缺 capabilities"; fail=1; }
# 依赖强校验：临时移走 nodes.env，模拟「未安装 nodes」；验完恢复供后续节点参数测试使用
mv "$TMP/conf/nodes.env" "$TMP/conf/nodes.env.dep"
blocked=$(api_get /api/plugins | json "[p.get('blocked','') for p in d['items'] if p['id']=='argo'][0]")
[[ -n "$blocked" ]] && echo "ok   requires 未满足时 argo 被标记：$blocked" || { echo "FAIL argo 未被 requires 阻塞"; fail=1; }

code=$(post_api /api/plugin/install '{"name":"argo","values":{}}')
if [[ "$code" == "400" ]] && grep -q "需要先安装" "$TMP/body"; then
    echo "ok   安装 argo 缺依赖被拒（400）"
else
    echo "FAIL 安装 argo 未按依赖拒绝（$code）$(head -c 160 "$TMP/body")"; fail=1
fi
mv "$TMP/conf/nodes.env.dep" "$TMP/conf/nodes.env"
code=$(post_api /api/plugin/install '{"name":"nope","values":{}}')
[[ "$code" == "400" ]] && echo "ok   未知插件安装被拒（400）" || { echo "FAIL 未知插件未拒（$code）"; fail=1; }

# settings：先伪造一个已安装的 bbr（env 文件即 probe 依据）
printf "P_CONG='bbr'\nP_QDISC='fq'\nP_RMEM='16777216'\n" > "$TMP/conf/plugins/bbr.env"
chmod 600 "$TMP/conf/plugins/bbr.env"
psk=$(api_get "/api/plugin/settings?id=bbr" | json "','.join(f['key'] for f in d['form'])+'|'+str(d['values']['cong'])")
[[ "$psk" == "cong,qdisc,rmem|bbr" ]] && echo "ok   settings 读取 schema + 值" || { echo "FAIL settings 读取：$psk"; fail=1; }
code=$(post_api /api/plugin/settings '{"name":"bbr","values":{"cong":"cubic","qdisc":"fq_codel","rmem":8388608}}')
if [[ "$code" == "200" ]] && grep -Eq "P_CONG=?['\"]?cubic" "$TMP/conf/plugins/bbr.env" \
   && grep -Eq "P_RMEM=?['\"]?8388608" "$TMP/conf/plugins/bbr.env"; then
    echo "ok   settings 写入并触发 reload（dry-run）"
else
    echo "FAIL settings 写入（$code）$(head -c 160 "$TMP/body")"; fail=1
fi
[[ "$(stat -c '%a' "$TMP/conf/plugins/bbr.env")" == "600" ]] && echo "ok   插件 env 权限 600" || { echo "FAIL 插件 env 权限 $(stat -c '%a' "$TMP/conf/plugins/bbr.env")"; fail=1; }
code=$(post_api /api/plugin/settings '{"name":"bbr","values":{"cong":"nope"}}')
[[ "$code" == "400" ]] && echo "ok   非法 settings 取值被拒（400）" || { echo "FAIL 非法取值未拒（$code）"; fail=1; }
code=$(post_api /api/plugin/settings '{"name":"nodes","values":{}}')
[[ "$code" == "400" ]] && echo "ok   无 settings 声明的插件被拒（400）" || { echo "FAIL 无 settings 未拒（$code）"; fail=1; }

# nodes.env 里的协议由 ams 用 printf %q 落盘（带反斜杠），面板回填时必须还原
printf "AMS_PROTOCOLS='vlpt\\ vmpt\\'\nAMS_PORTS='vlpt=29401\\ vmpt=29404\\'\n" > "$TMP/conf/nodes.env"
nsp=$(api_get "/api/plugin/settings?id=nodes" | json "','.join(d['values']['protocols'])")
[[ "$nsp" == "vlpt,vmpt" ]] && echo "ok   nodes 协议反斜杠还原（vlpt,vmpt）" || { echo "FAIL nodes 协议还原：$nsp"; fail=1; }
printf "AMS_PROTOCOLS='hypt'\nAMS_PORTS='hypt=25683'\nAMS_NAME=''\nAMS_ARGO=''\nAMS_WARP=''\n" > "$TMP/conf/nodes.env"

# 节点插件参数编辑：kind=apply，表单复用安装表单，保存即重建
nsk=$(api_get "/api/plugin/settings?id=nodes" | json "str(d.get('kind'))+'|'+','.join(f['key'] for f in d['form'])+'|'+str('protocols' in d['values'])")
[[ "$nsk" == "apply|protocols,uuid,name,argo,argo_domain,argo_token,cdnym,warp|True" ]] \
    && echo "ok   nodes 参数表单（kind=apply + 安装表单复用）" \
    || { echo "FAIL nodes 参数表单：$nsk"; fail=1; }
code=$(post_api /api/plugin/settings '{"name":"nodes","values":{"protocols":[],"ports":{}}}')
[[ "$code" == "400" ]] && echo "ok   nodes 参数保存缺协议被拒（400）" || { echo "FAIL nodes 缺协议未拒（$code）"; fail=1; }
code=$(post_api /api/plugin/settings '{"name":"nodes","values":{"protocols":["hypt"],"ports":{"hypt":25690},"uuid":"","name":"","argo":"","argo_domain":"","argo_token":"","warp":""}}')
post_kind=$(json "str(d.get('job_source'))" < "$TMP/body")
if [[ "$code" == "200" && "$post_kind" == "apply" ]]; then
    echo "ok   nodes 参数保存触发重建（job_source=apply）"
else
    echo "FAIL nodes 参数保存（$code / $post_kind）$(head -c 160 "$TMP/body")"; fail=1
fi

# 参数页不提交 ports 时（真实页面就是这样），端口必须沿用 nodes.env / 协议默认值
code=$(post_api /api/plugin/settings '{"name":"nodes","values":{"protocols":["hypt"],"uuid":"","name":"","argo":"","argo_domain":"","argo_token":"","warp":""}}')
[[ "$code" == "200" ]] && echo "ok   nodes 参数保存缺 ports 时沿用原端口（200）" || { echo "FAIL nodes 缺 ports（$code）$(head -c 160 "$TMP/body")"; fail=1; }

# ws/CDN 回源域名：保存后写 AMS_CDNYM，并能在参数页回填
code=$(post_api /api/plugin/settings '{"name":"nodes","values":{"protocols":["hypt"],"ports":{"hypt":25683},"uuid":"","name":"","argo":"","argo_domain":"","argo_token":"","cdnym":"ws.example.com","warp":""}}')
cdn_cmd=$(api_get /api/job | json "d.get('output') or d.get('log') or ''")
bad=$(post_api /api/plugin/settings '{"name":"nodes","values":{"protocols":["hypt"],"ports":{"hypt":25683},"uuid":"","name":"","argo":"","argo_domain":"","argo_token":"","cdnym":"bad domain","warp":""}}')
if [[ "$code" == "200" ]] && [[ "$cdn_cmd" == *"--cdnym ws.example.com"* ]] && [[ "$bad" == "400" ]]; then
    echo "ok   ws/CDN 回源域名进入 apply 命令，非法域名被拒（400）"
else
    echo "FAIL ws/CDN 回源域名（$code / $bad / $cdn_cmd）"; fail=1
fi

# settings 必填：ddns 的 zone/record 为空时必须在保存阶段 400，而不是跑脚本后退出码 1
printf "P_TOKEN='tok'\nP_ZONE=''\nP_RECORD=''\nP_EVERY='5'\n" > "$TMP/conf/plugins/ddns.env"
chmod 600 "$TMP/conf/plugins/ddns.env"
code=$(post_api /api/plugin/settings '{"name":"ddns","values":{"token":"","zone":"","record":"","type":"A","ttl":120,"every":5}}')
[[ "$code" == "400" ]] && echo "ok   settings 必填项为空被拒（400）" || { echo "FAIL 必填项空值未拒（$code）"; fail=1; }
code=$(post_api /api/plugin/settings '{"name":"ddns","values":{"token":"","zone":"abc123","record":"home.example.com","type":"A","ttl":120,"every":9}}')
if [[ "$code" == "200" ]] && grep -Eq "P_EVERY=?['\"]?9" "$TMP/conf/plugins/ddns.env"; then
    echo "ok   settings 密码留空=保持原值"
else
    echo "FAIL 密码留空/必填填写后写入失败（$code）$(head -c 160 "$TMP/body")"; fail=1
fi

# ---- 防火墙插件：未安装无数据；装后状态/端口/安全校验；写入均 dry-run 不落盘 ----
fw_inst=$(api_get /api/firewall | json "str(d.get('installed'))")
[[ "$fw_inst" == "False" ]] && echo "ok   firewall 未安装返回 installed=false" || { echo "FAIL firewall 未安装：$fw_inst"; fail=1; }
printf "P_MODE='deny'\nP_ENABLED='1'\nP_ALLOW='22/tcp,26220/tcp'\nP_DENY=''\n" > "$TMP/conf/plugins/firewall.env"
chmod 600 "$TMP/conf/plugins/firewall.env"
fwj=$(api_get /api/firewall | json "'%s|%s|%s|%s' % (d.get('installed'), d.get('mode'), 'True' if any(p.get('spec')=='22/tcp' and p.get('allowed') and p.get('safety') for p in (d.get('ports') or [])) else 'False', 'True' if '26220/tcp' in str(d.get('allow')) else 'False')")
[[ "$fwj" == "True|deny|True|True" ]] && echo "ok   firewall 读取状态与放行清单" || { echo "FAIL firewall 状态：$fwj"; fail=1; }
code=$(post_api /api/firewall '{"action":"allow","spec":"8080;rm -rf /"}')
[[ "$code" == "400" ]] && echo "ok   firewall 非法端口被拒（400）" || { echo "FAIL firewall 非法端口未拒（$code）"; fail=1; }
code=$(post_api /api/firewall '{"action":"nope"}')
[[ "$code" == "400" ]] && echo "ok   firewall 未知操作被拒（400）" || { echo "FAIL firewall 未知操作未拒（$code）"; fail=1; }
code=$(post_api /api/firewall '{"action":"mode","spec":"bogus"}')
[[ "$code" == "400" ]] && echo "ok   firewall 非法策略被拒（400）" || { echo "FAIL firewall 非法策略未拒（$code）"; fail=1; }
code=$(post_api /api/firewall '{"action":"auto"}')
if [[ "$code" == "200" ]] && grep -q "dry-run" "$TMP/body" && grep -q "P_ALLOW='22/tcp,26220/tcp'" "$TMP/conf/plugins/firewall.env"; then
    echo "ok   firewall 一键放行（dry-run，不写 env）"
else
    echo "FAIL firewall 一键放行（$code）$(head -c 160 "$TMP/body")"; fail=1
fi
code=$(post_api /api/firewall '{"action":"allow","spec":"8080/tcp"}')
[[ "$code" == "200" ]] && grep -q "dry-run" "$TMP/body" && echo "ok   firewall 放行端口（dry-run）" || { echo "FAIL firewall 放行端口（$code）"; fail=1; }
code=$(post_api /api/firewall '{"action":"prune"}')
[[ "$code" == "200" ]] && grep -q "firewall" "$TMP/body" && echo "ok   firewall 清理残留（dry-run）" || { echo "FAIL firewall 清理残留（$code）$(head -c 160 "$TMP/body")"; fail=1; }

# ---- 升级页：状态接口与非法操作；检查更新走离线目录（不联网） ----
upj=$(api_get /api/upgrade | json "'%s|%s|%s' % (d.get('current'), len(d.get('plugins') or []), 'True' if (d.get('sources') or {}).get('items') else 'False')")
[[ "$upj" =~ ^[0-9].*\|[0-9]+\|True$ ]] && echo "ok   upgrade 状态（版本/插件/源）" || { echo "FAIL upgrade 状态：$upj"; fail=1; }
code=$(post_api /api/upgrade '{"action":"nope"}')
[[ "$code" == "400" ]] && echo "ok   upgrade 非法操作被拒（400）" || { echo "FAIL upgrade 非法操作未拒（$code）"; fail=1; }
mkdir -p "$TMP/updist" "$TMP/upsrc"
tar czf "$TMP/updist/ams.tar.gz" -C "$SRC" bin lib panel plugins systemd extras vendor VERSION install.sh 2>/dev/null
code=$(post_api /api/upgrade "{\"action\":\"check\",\"source\":\"$TMP/updist\"}")
upver=$(json "str((d.get('panel') or {}).get('latest'))+'|'+str(((d.get('plugins') or {}).get('nodes') or {}).get('current'))" < "$TMP/body")
if [[ "$code" == "200" && "$upver" == "$(cat "$SRC/VERSION")|$(sed -n 's/.*\"version\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p' "$SRC/plugins/nodes/plugin.json" | head -1)" ]]; then
    echo "ok   upgrade 检查更新（离线目录，不写盘）"
else
    echo "FAIL upgrade 检查更新（$code / $upver）$(head -c 200 "$TMP/body")"; fail=1
fi

# ---- 插件卡状态行（stats.cmd）与流量卡数据 ----
printf "P_DIR=%s\nP_KEEP=7\nP_EVERY=1\n" "$TMP/bk" > "$TMP/conf/plugins/backup.env"
mkdir -p "$TMP/bk"
hs=$(api_get /api/plugins | json "'True' if any(p.get('id')=='backup' and p.get('has_stats') for p in (d.get('items') or [])) else 'False'")
[[ "$hs" == "True" ]] && echo "ok   plugins 暴露 has_stats" || { echo "FAIL has_stats 未暴露：$hs"; fail=1; }
st=$(api_get "/api/plugin/stats?id=backup" | json "'True' if '备份目录' in (d.get('text') or '') else 'False'")
[[ "$st" == "True" ]] && echo "ok   插件状态行（backup status）" || { echo "FAIL 插件状态行：$st"; fail=1; }
code=$(api_get_code "/api/plugin/stats?id=nope" || true)
[[ "$code" == "400" ]] && echo "ok   未知插件状态被拒（400）" || { echo "FAIL 未知插件状态未拒（$code）"; fail=1; }

printf "P_EVERY=5\n" > "$TMP/conf/plugins/traffic.env"
mkdir -p "$TMP/conf/plugins/state"
printf "1000 2000 5000 9000\n" > "$TMP/conf/plugins/state/traffic.state"
trj=$(api_get /api/status | json "'%s|%s|%s' % (d['traffic'].get('installed'), d['traffic'].get('total_rx'), d['traffic'].get('every'))")
[[ "$trj" == "True|5000|5" ]] && echo "ok   status 带 traffic 累计流量" || { echo "FAIL status.traffic：$trj"; fail=1; }

# ---- 订阅对外地址（AMS_SUB_BASE） ----
sb=$(api_get /api/settings | json "'%s|%s' % (d.get('sub_base',''), 'True' if d.get('sub_effective') else 'False')")
[[ "$sb" == "|True" ]] && echo "ok   settings 含 sub_base / sub_effective" || { echo "FAIL settings.sub_base：$sb"; fail=1; }
code=$(post_api /api/settings '{"sub_base":"https://ams.example.com/"}')
sb2=$(api_get /api/settings | json "'%s|%s' % (d.get('sub_base',''), d.get('sub_effective',''))")
[[ "$code" == "200" && "$sb2" == "https://ams.example.com|https://ams.example.com" ]] \
  && echo "ok   订阅对外地址保存（去尾斜杠）" || { echo "FAIL 订阅对外地址保存（$code / $sb2）"; fail=1; }
grep -q '^AMS_SUB_BASE=https://ams.example.com$' "$TMP/panel.env" && echo "ok   AMS_SUB_BASE 写入 panel.env" || { echo "FAIL AMS_SUB_BASE 未写入"; fail=1; }
nodes_sub=$(api_get /api/nodes | json "d['subs']['clash']")
[[ "$nodes_sub" == "https://ams.example.com/sub/smoketoken/clash.yaml" ]] && echo "ok   /api/nodes 用对外地址生成订阅" || { echo "FAIL 订阅链接：$nodes_sub"; fail=1; }
code=$(post_api /api/settings '{"sub_base":"javascript:alert(1)"}')
[[ "$code" == "400" ]] && echo "ok   非法对外地址被拒（400）" || { echo "FAIL 非法对外地址未拒（$code）"; fail=1; }
code=$(post_api /api/settings '{"sub_base":"http://user:pw@ams.example.com"}')
[[ "$code" == "400" ]] && echo "ok   带账号的对外地址被拒（400）" || { echo "FAIL 带账号地址未拒（$code）"; fail=1; }
code=$(post_api /api/settings '{"sub_base":""}')
sb3=$(api_get /api/settings | json "d.get('sub_base','x')")
[[ "$code" == "200" && "$sb3" == "" ]] && echo "ok   清空对外地址回退到访问主机" || { echo "FAIL 清空对外地址（$code / $sb3）"; fail=1; }

# ---- 插件自带 API：EasyTier 官方 TOML 反向解析到表单 ----
mkdir -p "$TMP/prefix/easytier/bin" "$TMP/prefix/easytier/data"
printf '#!/bin/sh\nexit 0\n' > "$TMP/prefix/easytier/bin/easytier-core"
chmod 0755 "$TMP/prefix/easytier/bin/easytier-core"
printf "ET_PORT=11010\n" > "$TMP/conf/easytier.env"
tq=$(cat <<'TOML'
instance_name = "default"
ipv4 = "10.144.144.10"
listeners = ["tcp://0.0.0.0:11010"]
rpc_portal = "127.0.0.1:15888"

[network_identity]
network_name = "mynet"
network_secret = "s3cret#not-comment"

[[peer]]
uri = "tcp://public.easytier.top:11010"

[[proxy_network]]
cidr = "10.168.1.0/24"

[flags]
enable_ipv6 = false
mtu = 1380
latency_first = true
unknown_option = 1

[file_logger]
level = "info"
TOML
)
tq_json=$(printf '%s' "$tq" | python3 -c 'import json,sys;print(json.dumps({"toml":sys.stdin.read()},ensure_ascii=False))')
code=$(post_api /api/plugin/api "{\"id\":\"easytier\",\"ep\":\"toml_parse\",\"payload\":$tq_json}")
if [[ "$code" == "200" ]]; then
    tpj=$(json "(';'.join([str(d['node'].get(k)) for k in ('network_name','network_secret','machine_id','disable_ipv6','mtu','ipv4')]) + '|' + ','.join(d.get('unmapped',[])))" < "$TMP/body")
    [[ "$tpj" == "mynet;s3cret#not-comment;None;True;1380;10.144.144.10|flags.unknown_option,file_logger" ]] \
      && echo "ok   TOML 解析映射与未映射键" || { echo "FAIL TOML 映射：$tpj"; fail=1; }
    echo "ok   TOML 解析接口可用（200）"
else
    echo "FAIL TOML 解析接口（$code）：$(head -c 160 "$TMP/body")"; fail=1
fi

# ---- 二步验证（TOTP）端到端 ----
totp_code() { python3 - "$TMP/panel-totp.json" "$1" <<'PY'
import base64, hashlib, hmac, json, struct, sys, time
path, delta = sys.argv[1], int(sys.argv[2] or 0)
secret = json.load(open(path))["secret"]
key = base64.b32decode(secret + "=" * (-len(secret) % 8))
step = int(time.time() // 30) + delta
mac = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
off = mac[-1] & 0x0F
print(str((struct.unpack(">I", mac[off:off+4])[0] & 0x7FFFFFFF) % 1000000).zfill(6))
PY
}

totp_state=$(api_get /api/totp | json "str(d.get('enabled'))+'|'+str(d.get('pending'))")
[[ "$totp_state" == "False|False" ]] && echo "ok   TOTP 初始未启用" || { echo "FAIL TOTP 初始状态：$totp_state"; fail=1; }

code=$(post_api /api/totp '{"action":"setup"}')
if [[ "$code" == "200" ]] && [[ -f "$TMP/panel-totp.json" ]]; then
    [[ "$(stat -c '%a' "$TMP/panel-totp.json")" == "600" ]] && echo "ok   TOTP 密钥文件 600" || { echo "FAIL TOTP 文件权限 $(stat -c '%a' "$TMP/panel-totp.json")"; fail=1; }
    grep -q '"enabled": false' "$TMP/panel-totp.json" && echo "ok   setup 后仍是待确认" || { echo "FAIL setup 后直接启用了"; fail=1; }
else
    echo "FAIL TOTP setup（$code）$(head -c 160 "$TMP/body")"; fail=1
fi
pend=$(api_get /api/totp | json "str(d.get('pending'))+'|'+str(bool(d.get('secret')))")
[[ "$pend" == "True|True" ]] && echo "ok   待确认时回显 secret 与 otpauth" || { echo "FAIL 待确认状态：$pend"; fail=1; }

good=$(totp_code 0)
code=$(post_api /api/totp "{\"action\":\"enable\",\"code\":\"000000\"}")
[[ "$code" == "400" ]] && echo "ok   错误验证码被拒（400）" || { echo "FAIL 错误验证码未拒（$code）"; fail=1; }
code=$(post_api /api/totp "{\"action\":\"enable\",\"code\":\"$good\"}")
[[ "$code" == "200" ]] && echo "ok   正确验证码启用" || { echo "FAIL 启用失败（$code）$(head -c 160 "$TMP/body")"; fail=1; }
on=$(api_get /api/totp | json "str(d.get('enabled'))+'|'+str('secret' in d)")
[[ "$on" == "True|False" ]] && echo "ok   启用后不再回显 secret" || { echo "FAIL 启用后回显：$on"; fail=1; }

# 登录页此时应出现验证码输入框
curl -s -m 5 "$BASE/login" | grep -q 'name="otp"' && echo "ok   启用后登录页出现 OTP 输入框" || { echo "FAIL 登录页无 OTP 字段"; fail=1; }
# 只给密码 → 401 且含提示
code=$(curl -s -m 5 -o "$TMP/body" -w '%{http_code}' -d "password=$PASS" "$BASE/login")
[[ "$code" == "401" ]] && grep -q "请输入二步验证码" "$TMP/body" && echo "ok   缺验证码被挡（401）" || { echo "FAIL 缺验证码未挡（$code）"; fail=1; }
# 错误验证码 → 401
code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' -d "password=$PASS&otp=000000" "$BASE/login")
[[ "$code" == "401" ]] && echo "ok   错误验证码被挡（401）" || { echo "FAIL 错误验证码未挡（$code）"; fail=1; }

# 启用时已经消耗了当前时间步，登录必须用下一步的码（同时也验证了 ±1 步漂移容忍）
good2=$(totp_code 1)
JAR2="$TMP/cookies2"
code=$(curl -s -m 5 -c "$JAR2" -o /dev/null -w '%{http_code}' -d "password=$PASS&otp=$good2" "$BASE/login")
[[ "$code" == "303" ]] && echo "ok   密码 + 验证码登录成功" || { echo "FAIL 双因子登录（$code）"; fail=1; }
api2=$(curl -s -m 8 -b "$JAR2" -o /dev/null -w '%{http_code}' "$BASE/api/status")
[[ "$api2" == "200" ]] && echo "ok   双因子会话可用" || { echo "FAIL 双因子会话（$api2）"; fail=1; }
# 同一个码重放必须失败
code=$(curl -s -m 5 -o /dev/null -w '%{http_code}' -d "password=$PASS&otp=$good2" "$BASE/login")
[[ "$code" == "401" ]] && echo "ok   同一验证码重放被拒（防重放）" || { echo "FAIL 重放未被拒（$code）"; fail=1; }

# 恢复码：关掉二步验证
rec=$(api_get /api/totp | json "d.get('recovery_left')")
[[ "$rec" == "10" ]] && echo "ok   生成 10 个恢复码" || { echo "FAIL 恢复码数量：$rec"; fail=1; }
code=$(post_api /api/totp '{"action":"disable","code":"000000"}')
[[ "$code" == "400" ]] && echo "ok   关闭需要正确验证码" || { echo "FAIL 关闭未校验验证码（$code）"; fail=1; }
next=$(totp_code 2)
code=$(post_api /api/totp "{\"action\":\"disable\",\"code\":\"$next\"}")
[[ "$code" == "200" ]] && [[ ! -f "$TMP/panel-totp.json" ]] && echo "ok   关闭后删除密钥文件" || { echo "FAIL 关闭失败（$code）"; fail=1; }
code=$(curl -s -m 5 -c "$TMP/cookies3" -o /dev/null -w '%{http_code}' -d "password=$PASS" "$BASE/login")
[[ "$code" == "303" ]] && echo "ok   关闭后单密码即可登录" || { echo "FAIL 关闭后登录（$code）"; fail=1; }

if (( fail )); then
    echo "---- 面板日志 ----"; tail -20 "$TMP/panel.log"
    exit 1
fi
echo "全部通过"
