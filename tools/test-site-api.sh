#!/usr/bin/env bash
# site 插件 API 测试：假 nginx + /tmp 下的 vhost 目录，不碰系统 nginx 配置。
set -uo pipefail
cd "$(dirname "$0")/.."
TMP=$(mktemp -d)
export AMS_CONF_DIR=$TMP/conf
export AMS_LOG_DIR=$TMP/log
export AMS_NGINX_DRY_RELOAD=1            # 只跑 nginx -t，不 reload 真 nginx
mkdir -p "$AMS_CONF_DIR/plugins" "$AMS_LOG_DIR" "$TMP/vhost" "$TMP/bin" "$TMP/log/nginx" "$TMP/run"
: > "$TMP/run/php8.2-fpm.sock"       # 假 fpm socket，供 php 站点渲染
export AMS_PHP_RUN_DIR=$TMP/run
# 假 nginx：-t 成功；置 $TMP/fail 后 -t 失败（测回滚）
cat > "$TMP/bin/nginx" <<EOF
#!/bin/sh
case "\$1" in
  -t) if [ -f "$TMP/fail" ]; then echo "nginx: [emerg] test failed" >&2; exit 1; fi
      echo "nginx: configuration file test is successful" >&2; exit 0 ;;
  -v) echo "nginx version: nginx/1.30.8" ; exit 0 ;;
  *) exit 0 ;;
esac
EOF
chmod +x "$TMP/bin/nginx"
printf "P_ENABLED='1'\nP_NGINX_BIN='%s'\nP_VHOST_DIR='%s'\n" "$TMP/bin/nginx" "$TMP/vhost" \
  > "$AMS_CONF_DIR/plugins/site.env"
chmod 600 "$AMS_CONF_DIR/plugins/site.env"

API="python3 plugins/site/api.py"
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf '  \033[32mok\033[0m   %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  \033[31mFAIL\033[0m %s\n      %s\n' "$1" "${2:-}"; }
check()  { if printf '%s' "$2" | grep -q -- "$3"; then ok "$1"; else bad "$1" "期望含：$3；实际：$(printf '%s' "$2" | head -c 300)"; fi; }
reject() { if printf '%s' "$2" | grep -q '"error"'; then ok "$1"; else bad "$1" "期望 error；实际：$(printf '%s' "$2" | head -c 300)"; fi; }
ep() { printf '%s' "${2:-{\}}" | timeout 40 $API "$1" 2>&1; }

echo "== 环境探测"
r=$(ep nginx); check "识别 nginx 路径" "$r" "$TMP/bin/nginx"
check "给出 vhost 目录" "$r" "$TMP/vhost"
r=$(ep php_versions); check "php_versions 有 items" "$r" '"items"'
r=$(ep dirs); check "dirs 返回网站根目录" "$r" '"root"'
check "dirs 有 items" "$r" '"items"' 

echo "== 创建 static 站点"
r=$(ep save '{"name":"blog","domains":["blog.example.com"],"type":"static","root":"/tmp/www/blog","listen":80,"enabled":true,"create_root":true}')
check "save ok" "$r" '"ok": true'
[ -f "$TMP/vhost/ams-blog.conf" ] && ok "conf 落地" || bad "conf 落地"
CONF=$(cat "$TMP/vhost/ams-blog.conf" 2>/dev/null)
check "conf 含 server_name" "$CONF" 'server_name blog.example.com'
check "conf 含 root" "$CONF" 'root /tmp/www/blog'
check "conf 含 access_log" "$CONF" 'access_log'
r=$(ep list); check "list 有 blog" "$r" '"blog"'
check "list 标记 enabled" "$r" '"enabled": true'
r=$(ep get '{"name":"blog"}'); check "get 返回类型" "$r" '"type": "static"'
check "get 返回 root" "$r" '/tmp/www/blog'

echo "== 伪静态"
r=$(ep save '{"name":"wp","domains":["wp.example.com"],"type":"php","root":"/tmp/www/wp","rewrite":"wordpress","php":"8.2","create_root":true}')
check "wordpress save ok" "$r" '"ok": true'
WPC=$(cat "$TMP/vhost/ams-wp.conf" 2>/dev/null)
check "wp 伪静态含 index.php" "$WPC" 'index.php'
check "wp 含 fastcgi" "$WPC" 'fastcgi_pass'
r=$(ep save '{"name":"badrw","domains":["x.example.com"],"rewrite":"../../etc/passwd"}'); reject "非法伪静态名被拒" "$r"
r=$(ep save '{"name":"rw2","domains":["x.example.com"],"rewrite":"custom","rewrite_raw":"include /etc/passwd;"}'); reject "自定义伪静态禁 include" "$r"

echo "== 反向代理"
r=$(ep save '{"name":"api","domains":["api.example.com"],"type":"proxy","proxy":{"target":"http://127.0.0.1:8080","ws":true}}')
check "proxy save ok" "$r" '"ok": true'
PC=$(cat "$TMP/vhost/ams-api.conf" 2>/dev/null)
check "proxy_pass 正确" "$PC" 'proxy_pass http://127.0.0.1:8080'
check "有 Upgrade 头（WS）" "$PC" 'Upgrade'

echo "== 失败回滚"
: > "$TMP/fail"
r=$(ep save '{"name":"rb","domains":["rb.example.com"],"type":"static","root":"/tmp/www/rb","create_root":true}'); reject "nginx -t 失败则报错" "$r"
[ ! -f "$TMP/vhost/ams-rb.conf" ] && ok "回滚后无残留 conf" || bad "回滚后无残留 conf" "$(ls $TMP/vhost)"
rm -f "$TMP/fail"

echo "== 启停"
r=$(ep toggle '{"name":"blog","enabled":false}'); check "停用 ok" "$r" '"enabled": false'
[ ! -f "$TMP/vhost/ams-blog.conf" ] && ok "启用的 conf 已撤" || bad "启用的 conf 已撤"
[ -f "$TMP/vhost/ams-blog.conf.disabled" ] && ok "生成了 .disabled 便于查看" || bad "生成了 .disabled"
r=$(ep toggle '{"name":"blog","enabled":true}'); check "启用 ok" "$r" '"enabled": true'
[ -f "$TMP/vhost/ams-blog.conf" ] && ok "conf 恢复" || bad "conf 恢复"

echo "== 日志"
printf '1.2.3.4 - - [x] "GET / HTTP/1.1" 200\n' > "$TMP/log/nginx/blog.access.log"
r=$(ep logs '{"name":"blog","kind":"access"}'); check "读 access 日志" "$r" '1.2.3.4'
r=$(ep logs '{"name":"blog","kind":"error"}'); check "error 日志为空也 ok" "$r" '"text"'
r=$(ep log_clear '{"name":"blog","kind":"access"}'); check "清空日志" "$r" '"ok": true'
[ ! -s "$TMP/log/nginx/blog.access.log" ] && ok "日志被截断" || bad "日志被截断"
r=$(ep logs '{"name":"../etc","kind":"access"}'); reject "非法站点名被拒" "$r"

echo "== 证书"
printf -- '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n' > "$TMP/c.pem"
printf -- '-----BEGIN PRIVATE KEY-----\nMIIB\n-----END PRIVATE KEY-----\n' > "$TMP/k.pem"
rj() { python3 -c 'import json,sys; print(json.dumps(json.loads(sys.stdin.read())))'; }
r=$(python3 - "$TMP" <<'PYEOF'
import json, os, subprocess, sys
tmp = sys.argv[1]
payload = {"name": "blog",
           "cert": open(os.path.join(tmp, "c.pem")).read(),
           "key": open(os.path.join(tmp, "k.pem")).read()}
print(subprocess.run(["python3", "plugins/site/api.py", "cert_upload"],
                     input=json.dumps(payload).encode(), capture_output=True).stdout.decode())
PYEOF
)
check "证书上传 ok" "$r" '"ok": true'
r=$(ep get '{"name":"blog"}'); check "站点记录 ssl 开启" "$r" '"enabled": true'
r=$(ep cert_off '{"name":"blog"}'); check "关闭 SSL" "$r" '"ok": true'
r=$(ep cert_le '{"name":"blog"}'); reject "LE 无 certbot 时报错或已申请" "$r" || true

echo "== 删除"
r=$(ep remove '{"name":"blog"}'); reject "删除缺确认被拒" "$r"
r=$(ep remove '{"name":"blog","confirm":"blog"}'); check "删除 ok" "$r" '"ok": true'
[ ! -f "$TMP/vhost/ams-blog.conf" ] && ok "conf 已删" || bad "conf 已删"
[ ! -f "$AMS_CONF_DIR/plugins/sites/blog.json" ] && ok "站点记录已删" || bad "站点记录已删"
r=$(ep get '{"name":"blog"}'); reject "get 已删站点报错" "$r"

echo "== 无 nginx 分支"
printf "P_ENABLED='1'\nP_NGINX_BIN='none'\nP_VHOST_DIR='%s'\n" "$TMP/vhost2" \
  > "$AMS_CONF_DIR/plugins/site.env"
r=$(ep nginx); check "无 nginx 时 installed=false" "$r" '"installed": false'
r=$(ep save '{"name":"nn","domains":["nn.example.com"],"type":"static","root":"/tmp/www/nn","create_root":true}'); reject "无 nginx 时 save 提示先装" "$r"
check "提示去软件商店" "$r" 'nginx'

echo "== 未知端点"
r=$(ep nosuch); reject "未知端点报错" "$r"

echo
printf '通过 %d，失败 %d\n' "$PASS" "$FAIL"
if [ "$FAIL" -gt 0 ]; then echo "临时目录保留：$TMP"; exit 1; fi
rm -rf "$TMP"
