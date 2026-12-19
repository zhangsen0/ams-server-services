#!/usr/bin/env bash
# Docker 插件的端到端测试：起一个假的 Engine API（tools/mock-docker.py），
# 让 plugins/docker/api.py 连它，逐个端点断言。
# 绝不连真实 dockerd —— 线上容器一个都不许碰。
#
#   bash tools/test-docker-api.sh          # 只跑 mock
#   bash tools/test-docker-api.sh --live   # 额外对真实 socket 做只读冒烟（list/images/df 缓存）
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
API="$ROOT/plugins/docker/api.py"
MOCK="$ROOT/tools/mock-docker.py"
TMP=$(mktemp -d)
SOCK="$TMP/docker.sock"
REQLOG="$TMP/req.log"
export AMS_CONF_DIR="$TMP/etc"
export AMS_LOG_DIR="$TMP/log"
export AMS_PREFIX="$TMP/opt"
mkdir -p "$AMS_CONF_DIR/plugins" "$AMS_LOG_DIR"
: >"$REQLOG"

MOCK_PID=""
cleanup() {
    [ -n "$MOCK_PID" ] && kill "$MOCK_PID" 2>/dev/null
    wait "$MOCK_PID" 2>/dev/null
    rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

printf 'P_HOST=%s\nP_ALLOW_EXEC=%s\nP_TIMEOUT=%s\n' "'unix://$SOCK'" "'1'" "'15'" \
    >"$AMS_CONF_DIR/plugins/docker.env"

python3 "$MOCK" --socket "$SOCK" --log "$REQLOG" 2>"$TMP/mock.err" &
MOCK_PID=$!
for _ in $(seq 1 60); do
    [ -S "$SOCK" ] && break
    sleep 0.1
done
if [ ! -S "$SOCK" ]; then
    echo "[失败] mock daemon 没起来：" >&2
    cat "$TMP/mock.err" >&2
    exit 1
fi

python3 - "$API" "$SOCK" "$AMS_CONF_DIR" "$REQLOG" <<'PY'
import json
import os
import subprocess
import sys

API, SOCK, CONF, REQLOG = sys.argv[1:5]
ENVF = os.path.join(CONF, "plugins", "docker.env")
BASE_ENV = os.environ.copy()
BASE_ENV.update({"AMS_CONF_DIR": CONF, "AMS_LOG_DIR": os.path.join(CONF, "..", "log"),
                 "AMS_PREFIX": os.path.join(CONF, "..", "opt")})

passed = failed = 0
fails = []


def ok(desc):
    global passed
    passed += 1


def bad(desc, extra=""):
    global failed
    failed += 1
    fails.append("%s %s" % (desc, extra))
    print("  x %s %s" % (desc, extra))


def eq(desc, want, got):
    if want == got:
        ok(desc)
    else:
        bad(desc, "｜期望 %r 实际 %r" % (want, got))


def contains(desc, needle, hay):
    if needle in (hay or ""):
        ok(desc)
    else:
        bad(desc, "｜%r 不在 %r 里" % (needle, str(hay)[:200]))


def not_contains(desc, needle, hay):
    if needle not in (hay or ""):
        ok(desc)
    else:
        bad(desc, "｜不该出现 %r" % (needle,))


def write_conf(dirname, host, allow_exec="1"):
    d = os.path.join(CONF, "..", dirname, "plugins")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "docker.env"), "w", encoding="utf-8") as fh:
        fh.write("P_HOST='%s'\nP_ALLOW_EXEC='%s'\n" % (host, allow_exec))
    return os.path.join(CONF, "..", dirname)


def call(ep, payload=None, conf=None, timeout=90):
    env = dict(BASE_ENV)
    if conf:
        env["AMS_CONF_DIR"] = conf
    proc = subprocess.run([sys.executable, API, ep],
                          input=json.dumps(payload or {}),
                          capture_output=True, text=True, timeout=timeout, env=env)
    out = (proc.stdout or "").strip()
    if not out:
        return {"error": "无输出：" + (proc.stderr or "").strip()[:200]}
    try:
        return json.loads(out)
    except ValueError:
        return {"error": "非 JSON：" + out[:200]}


def set_allow_exec(flag):
    with open(ENVF, "w", encoding="utf-8") as fh:
        fh.write("P_HOST='unix://%s'\nP_ALLOW_EXEC='%s'\nP_TIMEOUT='15'\n" % (SOCK, flag))


print("== version")
v = call("version")
eq("版本号", "24.0.7", v.get("version"))
eq("API 版本", "1.43", v.get("api_version"))
eq("容器总数", 3, (v.get("counts") or {}).get("containers"))
eq("运行中", 2, (v.get("counts") or {}).get("running"))
eq("镜像数", 3, (v.get("counts") or {}).get("images"))
eq("exec 状态", True, v.get("allow_exec"))
eq("本机端点不算远端", False, v.get("remote"))
eq("端点回显", "unix://" + SOCK, v.get("endpoint"))

print("== list")
d = call("list")
items = d.get("items") or []
eq("容器条数", 3, len(items))
eq("运行中的排前面", "db1", items[0].get("name") if items else None)
eq("compose 项目", "demo", (items[0] or {}).get("project"))
web = next((x for x in items if x.get("name") == "web1"), {})
eq("健康状态", "healthy", web.get("health"))
eq("端口去重（0.0.0.0 与 :: 只留一条）", 2, len(web.get("ports") or []))
eq("映射端口", 8080, ((web.get("ports") or [{}])[0] or {}).get("host"))
eq("短 ID 12 位", 12, len(web.get("id") or ""))

print("== inspect")
d = call("inspect", {"id": "db1"})
env_text = "\n".join(d.get("env") or [])
contains("密码打码", "MYSQL_ROOT_PASSWORD=***", env_text)
contains("另一类密钥也打码", "AWS_SECRET_ACCESS_KEY=***", env_text)
contains("普通变量不动", "PLAIN=visible", env_text)
not_contains("明文不泄漏", "hunter2", json.dumps(d))
eq("标记已打码", True, d.get("masked"))
d2 = call("inspect", {"id": "db1", "reveal": 1})
contains("reveal 后是明文", "hunter2", "\n".join(d2.get("env") or []))
w = call("inspect", {"id": "web1"})
eq("挂载来源", "/srv/web", ((w.get("mounts") or [{}])[0] or {}).get("src"))
eq("inspect 端口也去重", 2, len(w.get("ports") or []))
eq("重启策略", "unless-stopped", w.get("restart_policy"))
eq("容器 IP", "172.17.0.2", (w.get("networks") or {}).get("bridge"))
e = call("inspect", {"id": "nosuch"})
contains("不存在的容器报 404", "No such container", e.get("error"))

print("== logs")
d = call("logs", {"id": "web1", "tail": 50})
contains("stdout 解出来", "hello stdout", d.get("stdout"))
contains("stderr 解出来", "oops stderr", d.get("stderr"))
eq("非 TTY", False, d.get("tty"))
d = call("logs", {"id": "old1"})
eq("TTY 容器", True, d.get("tty"))
contains("TTY 纯文本", "tty line 1", d.get("stdout"))

print("== stats")
s = call("stats", {"id": "web1"})
eq("双帧采样", "double", s.get("sampled"))
eq("CPU% 算对", 50.0, s.get("cpu_pct"))
eq("内存兜底（无 usage 字段，用 stats 相加）", 130 * 1024 * 1024, s.get("mem_used"))
eq("内存可信", True, s.get("mem_known"))
eq("内存上限缺失时的文案", "未限制", s.get("mem_limit_h"))
eq("进程数", 7, s.get("pids"))
eq("网络接收", "4.9 KB", s.get("net_rx_h"))
eq("块设备读", "4.0 KB", s.get("blk_read_h"))

print("== 镜像/网络/卷/df")
d = call("images")
imgs = d.get("items") or []
eq("镜像条数", 3, len(imgs))
eq("按创建时间倒序", "mysql:8", (imgs[0].get("tags") or [""])[0])
eq("dangling 识别", 1, len([i for i in imgs if i.get("dangling")]))
d = call("networks")
nets = d.get("items") or []
eq("网络条数", 2, len(nets))
eq("内置网络标记", True, (nets[0] or {}).get("builtin"))
d = call("volumes")
eq("卷条数", 1, len(d.get("items") or []))
d = call("df")
eq("层大小", 900 * 1024 * 1024, d.get("layers"))
eq("首次不是缓存", False, d.get("cached"))
d = call("df")
eq("第二次命中缓存", True, d.get("cached"))
d = call("df", {"fresh": True})
eq("强制刷新绕过缓存", False, d.get("cached"))

print("== action")
eq("启动", True, call("action", {"id": "old1", "action": "start"}).get("ok"))
eq("停止", True, call("action", {"id": "web1", "action": "stop", "time": 3}).get("ok"))
eq("重启", True, call("action", {"id": "web1", "action": "restart"}).get("ok"))
eq("暂停", True, call("action", {"id": "web1", "action": "pause"}).get("ok"))
eq("非法操作被拒", True, "不支持的操作" in (call("action", {"id": "web1", "action": "explode"}).get("error") or ""))
eq("没确认词不许删", True, "需要确认词" in (call("action", {"id": "old1", "action": "remove"}).get("error") or ""))
eq("确认词不对不删", True, "确认词不匹配" in (
    call("action", {"id": "old1", "action": "remove", "confirm": "nope"}).get("error") or ""))
eq("确认词正确才删", True, call("action", {"id": "old1", "action": "remove", "confirm": "old1"}).get("ok"))

print("== create")
d = call("create", {
    "image": "nginx:alpine", "name": "web9",
    "ports": [[9090, 80, "tcp"]],
    "env": [["TZ", "Asia/Shanghai"]],
    "binds": ["/srv/x:/data:ro"],
    "restart": "unless-stopped",
    "cmd": ["nginx", "-g", "daemon off;"],
    "start": False,
})
eq("创建成功", True, d.get("ok"))
eq("未启动", False, d.get("started"))
with open(REQLOG, encoding="utf-8") as fh:
    log = fh.read()
contains("create 带 name 参数", "POST /containers/create?name=web9", log)
create_line = next((ln for ln in log.splitlines() if ln.startswith("BODY-CREATE ")), "")
contains("端口绑定", '"80/tcp"', create_line)
contains("目录映射", "/srv/x:/data:ro", create_line)
contains("重启策略", "unless-stopped", create_line)
contains("环境变量", "TZ=Asia/Shanghai", create_line)
eq("端口越界被拒", True, "超出范围" in (
    call("create", {"image": "a:1", "ports": [[70000, 80]]}).get("error") or ""))
eq("容器名非法被拒", True, "容器名不合法" in (
    call("create", {"image": "a:1", "name": "-bad name"}).get("error") or ""))
eq("相对路径挂载被拒", True, "绝对路径" in (
    call("create", {"image": "a:1", "binds": ["rel:/data"]}).get("error") or ""))
eq("危险字段不被接受", True, "privileged" not in json.dumps(
    call("create", {"image": "a:1", "name": "p1", "privileged": True})))

print("== pull / rmi / prune")
d = call("pull", {"image": "nginx:alpine"})
eq("拉取成功", True, d.get("ok"))
with open(REQLOG, encoding="utf-8") as fh:
    log = fh.read()
contains("拉取请求带 tag", "fromImage=nginx&tag=alpine", log)
eq("拉取失败有原因", True, "pull access denied" in (
    call("pull", {"image": "nosuch/img:1"}).get("error") or ""))
eq("删除镜像", True, call("rmi", {"image": "nginx:alpine"}).get("ok"))
eq("删除不存在的镜像报错", True, "No such image" in (
    call("rmi", {"image": "nosuch/x:1"}).get("error") or ""))
d = call("prune", {"what": "images"})
eq("清理返回删除条数", 2, len(d.get("deleted") or []))
eq("清理返回释放空间", True, "MB" in (d.get("space_h") or ""))
eq("不支持的清理目标被拒", True, "不支持清理目标" in (
    call("prune", {"what": "everything"}).get("error") or ""))

print("== exec")
set_allow_exec("1")
d = call("exec", {"id": "web1", "cmd": ["ls", "/"]})
eq("执行成功", 0, d.get("exit_code"))
contains("stdout", "total 0", d.get("stdout"))
contains("stderr", "warn", d.get("stderr"))
set_allow_exec("0")
eq("关闭时拒绝", True, "已关闭" in (
    call("exec", {"id": "web1", "cmd": ["ls"]}).get("error") or ""))
set_allow_exec("1")
eq("空命令被拒", True, "需要命令" in (
    call("exec", {"id": "web1", "cmd": []}).get("error") or ""))

print("== compose")
d = call("compose", {"project": "demo", "action": "stop"})
eq("批量停止命中两台", 2, len(d.get("done") or []))
contains("命中 web1", "web1", ",".join(d.get("done") or []))
eq("不存在的项目无操作", 0, len((call("compose", {"project": "nope", "action": "start"})
                                  .get("done") or [])))
eq("非法动作被拒", True, "只支持" in (
    call("compose", {"project": "demo", "action": "rm"}).get("error") or ""))

print("== 网络 / 卷删除")
eq("内置网络不可删", True, "内置网络" in (
    call("rmnetwork", {"id": "bridge"}).get("error") or ""))
eq("删自定义网络", True, call("rmnetwork", {"id": "m" * 12}).get("ok"))
eq("删卷要确认词", True, "不可恢复" in (
    call("rmvolume", {"name": "dbdata", "confirm": "wrong"}).get("error") or ""))
eq("删卷", True, call("rmvolume", {"name": "dbdata", "confirm": "dbdata"}).get("ok"))

print("== 连接异常")
e = call("version", conf=write_conf("c-nosock", "unix:///tmp/definitely-not-here.sock"))
contains("socket 不存在有明确提示", "socket 不存在", e.get("error"))
e = call("version", conf=write_conf("c-badproto", "ftp://x"))
contains("非法协议被拒", "只支持 unix://", e.get("error"))
e = call("version", conf=write_conf("c-noconn", "tcp://127.0.0.1:1"))
contains("连不上有明确提示", "连不上守护进程", e.get("error"))
eq("未知端点", True, "未知端点" in (call("nope").get("error") or ""))
set_allow_exec("1")

print()
print("通过 %d 项，失败 %d 项" % (passed, failed))
if failed:
    for line in fails:
        print("  - " + line)
sys.exit(1 if failed else 0)
PY
RC=$?

if [ "${1:-}" = "--live" ]; then
    echo
    echo "== 真实 daemon 只读冒烟（不改任何状态）"
    LENVF="$TMP/live.env"
    if [ ! -S /var/run/docker.sock ]; then
        echo "  跳过：本机没有 /var/run/docker.sock"
    else
        printf "P_HOST='unix:///var/run/docker.sock'\nP_ALLOW_EXEC='0'\n" >"$LENVF"
        mkdir -p "$TMP/live/plugins" && cp "$LENVF" "$TMP/live/plugins/docker.env"
        AMS_CONF_DIR="$TMP/live" python3 - "$API" <<'PY'
import json, subprocess, sys
api = sys.argv[1]
def call(ep, p=None):
    r = subprocess.run([sys.executable, api, ep], input=json.dumps(p or {}),
                       capture_output=True, text=True, timeout=200)
    return json.loads(r.stdout or "{}")
v = call("version")
if v.get("error"):
    print("  x version: %s" % v["error"]); sys.exit(1)
print("  ok Docker %s / API %s / 容器 %s" % (v.get("version"), v.get("api_version"),
      (v.get("counts") or {}).get("containers")))
d = call("list")
names = [i["name"] for i in d.get("items") or []]
print("  ok 列出 %d 个容器：%s" % (len(names), ", ".join(names[:6])))
if names:
    s = call("stats", {"id": names[0]})
    print("  ok stats %s：cpu=%s mem=%s 采样=%s" % (names[0], s.get("cpu_pct"),
          s.get("mem_used_h"), s.get("sampled")))
d = call("df")
print("  ok df %s（cached=%s）" % (d.get("total_h"), d.get("cached")))
PY
        [ $? -ne 0 ] && RC=1
    fi
fi

[ "$RC" -eq 0 ] && echo "Docker 插件测试全绿" || echo "Docker 插件测试有失败项"
exit "$RC"
