#!/usr/bin/env bash
# 网站防火墙 API 断言：规则注入防护、片段生成、nginx 门禁、防篡改与木马扫描。
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
API="$ROOT/plugins/waf/api.py"
TMP=$(mktemp -d /tmp/ams-waf.XXXXXX)
export AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" AMS_PREFIX="$ROOT"
PASS=0 FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2-}"; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1" "want=[$3] got=[$2]"; fi; }
has()  { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1" "缺 [$3]，实际=[$2]" ;; esac; }
hasnt(){ case "$2" in *"$3"*) bad "$1" "不该有 [$3]，实际=[$2]" ;; *) ok "$1" ;; esac; }
call() { printf '%s' "${2:-{\}}" | python3 "$API" "$1" 2>&1; }

mkdir -p "$TMP/conf/plugins/site" "$TMP/log" "$TMP/bin" "$TMP/www/site1" "$TMP/nginxconf.d"
printf '{"site1": {"name": "site1", "root": "%s"}}' "$TMP/www/site1" >"$TMP/conf/plugins/site/sites.json"

# 假 nginx：$TMP/nginx-fail 存在时 -t 失败
cat >"$TMP/bin/nginx" <<EOF
#!/bin/sh
case "\$1" in
  -t) if [ -f "$TMP/nginx-fail" ]; then echo "nginx: [emerg] invalid" >&2; exit 1; fi
      echo "nginx: configuration file test is successful"; exit 0 ;;
  -s) echo "reload ok"; exit 0 ;;
esac
exit 0
EOF
chmod +x "$TMP/bin/nginx"
export AMS_WAF_NGINX_BIN="$TMP/bin/nginx"

# 自造 nginx.conf：默认没有任何 http 级 include（模拟宝塔布局：只有 stream 的 tcp/*.conf）
cat >"$TMP/nginx.conf" <<EOF
events { worker_connections 1024; }
http {
    include mime.types;
    server { listen 80; }
}
stream {
    include $TMP/tcp/*.conf;
}
EOF
mkdir -p "$TMP/tcp"
export AMS_WAF_NGINX_CONF="$TMP/nginx.conf"

echo "== 状态与默认规则"
out=$(call status)
has "status ok" "$out" '"ok": true'
has "读到 site 插件的站点" "$out" '"name": "site1"'
has "nginx 就绪" "$out" '"nginx": true'
out=$(call get '{"site":"site1"}')
has "默认规则默认关闭 CC" "$out" '"cc_on": false'
has "默认未应用" "$out" '"applied": false'
out=$(call get '{"site":"../etc"}')
has "非法站点名" "$out" '非法站点名'

echo "== 规则校验（防配置注入）"
out=$(call save '{"site":"site1","ip_black":"1.2.3.4; return 200"}')
has "IP 黑名单注入被拒" "$out" '非法 IP/CIDR'
out=$(call save '{"site":"site1","ip_black":"1.2.3.0/24"}')
has "CIDR 合法" "$out" '"ok": true'
out=$(call save '{"site":"site1","ua_black":"sqlmap;) { return 403; }"}')
has "UA 注入被拒" "$out" '非法字符'
out=$(call save '{"site":"site1","url_black":"union.*select|..%2f"}')
has "URL 规则合法" "$out" '"ok": true'
out=$(call save '{"site":"site1","cc_rate":"abc"}')
has "CC rate 必须数字" "$out" '必须是数字'
out=$(call save '{"site":"nosuch","ip_black":"1.1.1.1"}')
has "不存在的站点" "$out" '没有这个站点'

echo "== 应用（生成片段 + nginx -t + reload）"
out=$(call save '{"site":"site1","ip_black":"9.9.9.9","ip_white":"10.0.0.0/8","ua_black":"sqlmap|nikto","url_black":"\\.\\./|etc/passwd","deny_methods":"put,delete","body_limit_mb":32,"cc_on":true,"cc_rate":30,"cc_burst":60}')
has "保存成功" "$out" '"ok": true'
out=$(call apply '{"site":"site1"}')
has "应用成功" "$out" '"ok": true'
has "已 reload" "$out" '"reloaded": true'
CONF="$TMP/conf/plugins/waf/sites/site1.conf"
[ -f "$CONF" ] && ok "片段已生成" || bad "片段已生成" "缺 $CONF"
BODY=$(cat "$CONF" 2>/dev/null)
has "白名单 allow" "$BODY" 'allow 10.0.0.0/8;'
has "黑名单 deny" "$BODY" 'deny 9.9.9.9/32;'
has "UA 规则" "$BODY" 'if ($http_user_agent ~* "(sqlmap|nikto)")'
has "URL 规则返回 444" "$BODY" 'return 444'
has "方法限制" "$BODY" 'PUT|DELETE'
has "上传限制" "$BODY" 'client_max_body_size 32m;'
has "CC limit_req" "$BODY" 'limit_req zone=ams_cc_site1 burst=60 nodelay;'
has "没有 http include 目录时告警" "$out" 'limit_req_zone'
[ -d "$TMP/tcp" ] && ls "$TMP/tcp"/*.conf >/dev/null 2>&1 && bad "不该往 stream 的 tcp 目录写 zone" "写了" || ok "没有污染 stream 的 tcp 目录"
hasnt "片段里没有注入残留" "$BODY" 'return 200'

echo "== 有 http 级 conf.d 时写入全局 zone"
mkdir -p "$TMP/conf.d"
cat >"$TMP/nginx2.conf" <<EOF
events { worker_connections 1024; }
http {
    include $TMP/conf.d/*.conf;
    server { listen 80; }
}
EOF
out=$(AMS_WAF_NGINX_CONF="$TMP/nginx2.conf" bash -c "printf '{\"site\":\"site1\"}' | python3 '$API' apply" 2>&1)
has "写入成功" "$out" '"ok": true'
has "zone 文件已生成" "$(cat "$TMP/conf.d/ams-waf.conf" 2>/dev/null)" 'limit_req_zone $binary_remote_addr zone=ams_cc_site1:10m rate=30r/s;'
has "conn zone 已生成" "$(cat "$TMP/conf.d/ams-waf.conf" 2>/dev/null)" 'limit_conn_zone'
has "有目录时不再告警" "$out" '"warns": []'
rm -f "$TMP/conf.d/ams-waf.conf"

echo "== nginx -t 不通过则不 reload"
touch "$TMP/nginx-fail"
out=$(call save '{"site":"site1","ip_black":"8.8.8.8"}')
out=$(call apply '{"site":"site1"}')
has "nginx -t 失败要报错" "$out" 'nginx -t 未通过'
rm -f "$TMP/nginx-fail"

echo "== 停用"
out=$(call disable '{"site":"site1"}')
has "停用成功" "$out" '"ok": true'
[ -f "$CONF" ] && bad "停用后片段应删除" "还在" || ok "停用后片段已删"

echo "== 文件防篡改"
printf '<?php echo 1;' >"$TMP/www/site1/index.php"
printf 'body' >"$TMP/www/site1/app.css"
out=$(call tamper_baseline '{"site":"site1","root":"'$TMP'/www/site1"}')
has "基线建立" "$out" '"files": 2'
has "基线不含密码" "$(cat "$TMP/conf/plugins/waf/tamper/site1.json")" 'index.php'
check "基线文件权限 600" "$(stat -c %a "$TMP/conf/plugins/waf/tamper/site1.json")" "600"
out=$(call tamper_check '{"site":"site1"}')
has "刚建基线无差异" "$out" '"changed": 0'
printf '<?php echo 2;' >"$TMP/www/site1/index.php"
printf 'new' >"$TMP/www/site1/new.txt"
rm -f "$TMP/www/site1/app.css"
out=$(call tamper_check '{"site":"site1"}')
has "检出修改" "$out" '"changed": 1'
has "检出新增" "$out" '"added": 1'
has "检出删除" "$out" '"removed": 1'
has "变更列表带文件名" "$out" 'index.php'
out=$(call tamper_check '{"site":"ghost"}')
has "无基线要提示" "$out" '还没有基线'
out=$(call tamper_baseline '{"site":"site1","root":"/nope/nope"}')
has "根目录不存在" "$out" '不存在'

echo "== 木马查杀"
mkdir -p "$TMP/www/bad"
printf '<?php eval($_POST["cmd"]); ?>' >"$TMP/www/bad/shell.php"
printf '<?php echo "clean"; ?>' >"$TMP/www/bad/ok.php"
printf '{"a":1}' >"$TMP/www/bad/data.json"
out=$(call malware_scan '{"root":"'$TMP'/www/bad"}')
has "扫到一句话木马" "$out" 'PHP 一句话'
has "命中文件路径" "$out" 'shell.php'
hasnt "干净文件不误报" "$out" 'ok.php'
has "统计扫描数" "$out" '"scanned": 2'
out=$(call malware_scan '{"root":"/nope"}')
has "目录不存在" "$out" '不存在'

echo "== 拦截日志"
out=$(call logs '{"site":"site1"}')
has "logs ok" "$out" '"ok": true'

echo "== run.sh install（dry-run）"
out=$(cd "$TMP" && AMS_DRY_RUN=1 AMS_CONF_DIR="$TMP/conf" AMS_LOG_DIR="$TMP/log" bash "$ROOT/plugins/waf/run.sh" install P_NGINX_CONF= 2>&1)
has "dry-run 建目录" "$out" '[dry-run]'
has "dry-run 提到 nginx" "$out" 'nginx'

echo "== site 渲染会 include WAF 片段"
grep -q "waf_snip" "$ROOT/plugins/site/api.py" && ok "site 渲染含 WAF include 钩子" || bad "site 渲染含 WAF include 钩子" "grep 不到 waf_snip"
printf '\n== 汇总: %d 通过, %d 失败\n' "$PASS" "$FAIL"
rm -rf "$TMP"
[ "$FAIL" -eq 0 ] || exit 1
