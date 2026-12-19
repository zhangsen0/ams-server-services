#!/usr/bin/env bash
# MoonTVPlus 插件的端到端测试：起一个带状态的假 Engine API（tools/mock-docker.py --stateful），
# 让 plugins/moontvplus/api.py 与 run.sh 真的走一遍安装 → 部署 → 启停 → 改配置 → 卸载。
# 绝不连真实 dockerd —— 线上容器一个都不许碰。
#
#   bash tools/test-moontvplus-api.sh
set -u
ROOT=$(cd "$(dirname "$0")/.." && pwd)
RUNSH="$ROOT/plugins/moontvplus/run.sh"
MOCK="$ROOT/tools/mock-docker.py"
TMP=$(mktemp -d)
SOCK="$TMP/docker.sock"
REQLOG="$TMP/req.log"
export AMS_CONF_DIR="$TMP/etc"
export AMS_LOG_DIR="$TMP/log"
export AMS_PREFIX="$ROOT"        # run.sh 从 $AMS_PREFIX/plugins/moontvplus 取
export AMS_DRY_RUN=0
mkdir -p "$AMS_CONF_DIR/plugins" "$AMS_LOG_DIR"
: >"$REQLOG"

MOCK_PID=""
cleanup() {
    [ -n "$MOCK_PID" ] && kill "$MOCK_PID" 2>/dev/null
    wait "$MOCK_PID" 2>/dev/null
    rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

printf "P_HOST='unix://%s'\nP_TIMEOUT='15'\n" "$SOCK" >"$AMS_CONF_DIR/plugins/docker.env"
chmod 600 "$AMS_CONF_DIR/plugins/docker.env"

python3 "$MOCK" --socket "$SOCK" --log "$REQLOG" --stateful 2>"$TMP/mock.err" &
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

python3 - "$ROOT" "$SOCK" "$TMP" "$REQLOG" <<'PY'
import json
import os
import subprocess
import sys

ROOT, SOCK, TMP, REQLOG = sys.argv[1:5]
API = os.path.join(ROOT, "plugins", "moontvplus", "api.py")
RUNSH = os.path.join(ROOT, "plugins", "moontvplus", "run.sh")
CONF = os.path.join(TMP, "etc")
ENVF = os.path.join(CONF, "plugins", "moontvplus.env")
DATA = os.path.join(TMP, "data")
BASE_ENV = os.environ.copy()
BASE_ENV.update({"AMS_CONF_DIR": CONF, "AMS_LOG_DIR": os.path.join(TMP, "log"),
                 "AMS_PREFIX": ROOT, "AMS_DRY_RUN": "0"})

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


def true_(desc, got):
    eq(desc, True, bool(got))


def false_(desc, got):
    eq(desc, False, bool(got))


def contains(desc, needle, hay):
    if needle in (hay or ""):
        ok(desc)
    else:
        bad(desc, "｜%r 不在 %r 里" % (needle, str(hay)[:260]))


def not_contains(desc, needle, hay):
    if needle not in (hay or ""):
        ok(desc)
    else:
        bad(desc, "｜不该出现 %r" % (needle,))


def call(ep, payload=None, timeout=120):
    proc = subprocess.run([sys.executable, API, ep],
                          input=json.dumps(payload or {}),
                          capture_output=True, text=True, timeout=timeout, env=BASE_ENV)
    out = (proc.stdout or "").strip()
    if not out:
        return {"error": "无输出：" + (proc.stderr or "").strip()[:300]}
    try:
        return json.loads(out)
    except ValueError:
        return {"error": "非 JSON：" + out[:300]}


def runsh(*args, timeout=120):
    proc = subprocess.run(["bash", RUNSH] + list(args), capture_output=True,
                          text=True, timeout=timeout, env=BASE_ENV)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def install(*pairs):
    args = ["install"]
    for k, v in pairs:
        args.append("P_%s=%s" % (k.upper(), v))
    return runsh(*args)


def req_lines():
    with open(REQLOG, encoding="utf-8") as fh:
        return fh.read().splitlines()


def creates(name=None):
    out = []
    for line in req_lines():
        if line.startswith("BODY-CREATE "):
            _, cname, blob = line.split(" ", 2)
            if name is None or cname == name:
                out.append((cname, json.loads(blob)))
    return out


def last_create(name):
    items = creates(name)
    return items[-1][1] if items else {}


def actions():
    out = []
    for line in req_lines():
        if line.startswith("ACTION "):
            _, act, cname = line.split(" ", 2)
            out.append((act, cname))
    return out


def action_index(act, cname):
    try:
        return actions().index((act, cname))
    except ValueError:
        return -1


def env_of(body):
    return "\n".join(body.get("Env") or [])


def env_file_text():
    try:
        with open(ENVF, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


# ------------------------------------------------------------------ 1 安装校验
print("== 安装校验")
base = [("storage", "kvrocks"), ("user", "admin"), ("password", "secret123"),
        ("site_name", "MoonTV"), ("data_dir", DATA), ("image", "ghcr.io/mtvpls/moontvplus:latest")]
for desc, key, val, needle in [
    ("端口非数字被拒", "port", "abc", "端口必须是数字"),
    ("端口越界被拒", "port", "70000", "端口范围"),
    ("存储后端非法被拒", "storage", "memcache", "存储后端只能是"),
    ("密码太短被拒", "password", "123", "至少 6 位"),
    ("数据目录必须绝对路径", "data_dir", "rel/path", "绝对路径"),
    ("账号带空格被拒", "user", "a b", "站长账号"),
]:
    pairs = [(k, v) for k, v in base if k != key] + [(key, val)]
    rc, out = install(*pairs)
    if rc != 0:
        ok(desc)
    else:
        bad(desc, "｜期望非 0 退出")
    contains(desc + "（提示明确）", needle, out)

rc, out = install(*base)
eq("正常安装退出码", 0, rc)
true_("env 文件已生成", os.path.isfile(ENVF))
eq("env 权限 600", "600", oct(os.stat(ENVF).st_mode & 0o777)[2:])
txt = env_file_text()
contains("端口落库", "P_PORT='3000'", txt)
contains("密码落库", "P_PASSWORD='secret123'", txt)
contains("随机 CRON 密码落库", "P_CRON_PASS='", txt)
true_("数据目录已创建", os.path.isdir(DATA))
eq("数据目录权限 700", "700", oct(os.stat(DATA).st_mode & 0o777)[2:])
true_("kvrocks 子目录已创建", os.path.isdir(os.path.join(DATA, "kvrocks")))

# ------------------------------------------------------------------ 2 未部署状态
print("== 未部署状态")
c = call("config")
eq("config 密码打码", "***", (c.get("config") or {}).get("password"))
eq("config CRON 密码打码", "***", (c.get("config") or {}).get("cron_pass"))
eq("config 端口", 3000, (c.get("config") or {}).get("port"))
not_contains("config 不泄漏明文", "secret123", json.dumps(c))

st = call("status")
true_("installed", st.get("installed"))
false_("未部署", st.get("deployed"))
eq("core 还不存在", False, (st.get("core") or {}).get("exists"))
false_("未部署时不探活", "http" in st)
not_contains("status 不泄漏明文", "secret123", json.dumps(st))

# ------------------------------------------------------------------ 3 部署
print("== 部署")
d = call("deploy")
eq("deploy 成功", None, d.get("error"))
steps = "\n".join(d.get("steps") or [])
contains("拉了核心镜像", "拉取 ghcr.io/mtvpls/moontvplus:latest", steps)
contains("拉了存储镜像", "拉取 apache/kvrocks:2.11", steps)
contains("建了网络", "网络 moontv-net", steps)
lines = req_lines()
true_("发了 images/create", any(l.startswith("POST /images/create?fromImage=") for l in lines))
true_("fromImage 带 moontvplus", any("moontvplus" in l for l in lines
                                    if l.startswith("POST /images/create?")))
true_("发了 networks/create", any(l.startswith("POST /networks/create") for l in lines))

kv = last_create("moontv-kvrocks")
core = last_create("moontv-core")
true_("建了存储容器", bool(kv))
true_("建了核心容器", bool(core))
eq("存储镜像", "apache/kvrocks:2.11", kv.get("Image"))
eq("核心镜像", "ghcr.io/mtvpls/moontvplus:latest", core.get("Image"))
eq("存储挂载", [os.path.join(DATA, "kvrocks") + ":/var/lib/kvrocks"],
   (kv.get("HostConfig") or {}).get("Binds"))
eq("存储重启策略", "unless-stopped", ((kv.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name"))
eq("核心重启策略", "unless-stopped", ((core.get("HostConfig") or {}).get("RestartPolicy") or {}).get("Name"))
eq("两容器同网络", "moontv-net", (core.get("HostConfig") or {}).get("NetworkMode"))
cen = env_of(core)
contains("站长账号进 env", "USERNAME=admin", cen)
contains("站长密码进 env", "PASSWORD=secret123", cen)
contains("存储类型进 env", "NEXT_PUBLIC_STORAGE_TYPE=kvrocks", cen)
contains("Kvrocks 地址进 env", "KVROCKS_URL=redis://moontv-kvrocks:6666", cen)
contains("站点名进 env", "NEXT_PUBLIC_SITE_NAME=MoonTV", cen)
contains("CRON 密码进 env", "CRON_PASSWORD=", cen)
pb = ((core.get("HostConfig") or {}).get("PortBindings") or {}).get("3000/tcp") or []
eq("端口映射", [{"HostIp": "0.0.0.0", "HostPort": "3000"}], pb)
true_("核心有 label", (core.get("Labels") or {}).get("ams.plugin") == "moontvplus")
true_("存储有 label", (kv.get("Labels") or {}).get("ams.plugin") == "moontvplus")
true_("后端先于核心启动",
      action_index("start", "moontv-kvrocks") < action_index("start", "moontv-core"))

st = call("status")
true_("已部署", st.get("deployed"))
eq("core running", "running", (st.get("core") or {}).get("state"))
eq("backend running", "running", (st.get("backend") or {}).get("state"))
true_("返回探活结果", "http" in st)
eq("端口号回显", 3000, st.get("port"))

# ------------------------------------------------------------------ 4 日志
print("== 日志")
lg = call("logs", {"role": "core", "tail": 50})
contains("stdout 解多路复用", "hello stdout", lg.get("text"))
contains("stderr 也带上", "oops stderr", lg.get("stderr"))
eq("日志容器名", "moontv-core", lg.get("name"))
lb = call("logs", {"role": "backend"})
eq("后端日志容器名", "moontv-kvrocks", lb.get("name"))
bad_role = call("logs", {"role": "nope"})
true_("非法 role 被拒", bad_role.get("error"))

# ------------------------------------------------------------------ 5 启停顺序
print("== 启停")
s = call("svc", {"action": "stop"})
eq("停止顺序（core 先）", ["moontv-core", "moontv-kvrocks"], s.get("done"))
true_("真的先停 core",
      action_index("stop", "moontv-core") < action_index("stop", "moontv-kvrocks"))
st = call("status")
false_("停止后 deployed=False", st.get("deployed"))
eq("core 状态 exited", "exited", (st.get("core") or {}).get("state"))
s = call("svc", {"action": "start"})
eq("启动顺序（后端先）", ["moontv-kvrocks", "moontv-core"], s.get("done"))
s = call("svc", {"action": "restart"})
eq("重启两个容器", ["moontv-kvrocks", "moontv-core"], s.get("done"))
true_("非法 action 被拒", call("svc", {"action": "kill"}).get("error"))

# ------------------------------------------------------------------ 6 改配置
print("== 改配置（save_config）")
pulls_before = sum(1 for l in req_lines() if l.startswith("POST /images/create?"))
r = call("save_config", {"port": 3100, "password": "***", "site_name": "我的影视"})
eq("保存成功", None, r.get("error"))
contains("env 端口已更新", "P_PORT='3100'", env_file_text())
contains("打码值不覆盖密码", "P_PASSWORD='secret123'", env_file_text())
core = last_create("moontv-core")
pb = ((core.get("HostConfig") or {}).get("PortBindings") or {}).get("3000/tcp") or []
eq("重建后端口变了", "3100", (pb[0] or {}).get("HostPort"))
contains("站点名已更新", "NEXT_PUBLIC_SITE_NAME=我的影视", env_of(core))
pulls_after = sum(1 for l in req_lines() if l.startswith("POST /images/create?"))
eq("save_config 不重复拉镜像", pulls_before, pulls_after)

print("== 切到 upstash")
r = call("save_config", {"storage": "upstash", "upstash_url": "https://x.upstash.io",
                         "upstash_token": "tok"})
eq("切 upstash 成功", None, r.get("error"))
core = last_create("moontv-core")
cen = env_of(core)
contains("存储类型变 upstash", "NEXT_PUBLIC_STORAGE_TYPE=upstash", cen)
contains("UPSTASH_URL 进 env", "UPSTASH_URL=https://x.upstash.io", cen)
contains("UPSTASH_TOKEN 进 env", "UPSTASH_TOKEN=tok", cen)
not_contains("不再注入 KVROCKS_URL", "KVROCKS_URL=", cen)
true_("旧 kvrocks 容器被清掉",
      any(l.startswith("ACTION rm moontv-kvrocks") for l in req_lines()))
st = call("status")
eq("backend 为外部服务", "external", (st.get("backend") or {}).get("state"))

bad_up = call("save_config", {"storage": "upstash", "upstash_url": ""})
true_("upstash 缺 URL 被拒", bad_up.get("error"))
contains("提示要 URL", "Upstash URL", bad_up.get("error") or "")

print("== 切回 kvrocks")
r = call("save_config", {"storage": "kvrocks"})
eq("切回 kvrocks 成功", None, r.get("error"))
core = last_create("moontv-core")
contains("KVROCKS_URL 回来了", "KVROCKS_URL=redis://moontv-kvrocks:6666", env_of(core))
st = call("status")
true_("又部署起来了", st.get("deployed"))

# ------------------------------------------------------------------ 7 升级
print("== 升级")
pulls_before = sum(1 for l in req_lines() if l.startswith("POST /images/create?"))
u = call("upgrade")
eq("升级成功", None, u.get("error"))
pulls_after = sum(1 for l in req_lines() if l.startswith("POST /images/create?"))
true_("升级会重新拉镜像", pulls_after > pulls_before)

# ------------------------------------------------------------------ 8 卸载
print("== 卸载")
w = call("uninstall", {"confirm": "wrong"})
true_("确认词不对就拒绝", w.get("error"))
contains("提示确认词", "moontvplus", w.get("error") or "")
d = call("uninstall", {"confirm": "moontvplus", "keep_data": True})
eq("卸载成功", None, d.get("error"))
eq("数据目录保留", True, os.path.isdir(DATA))
st = call("status")
false_("卸载后没容器", (st.get("core") or {}).get("exists"))
false_("卸载后未部署", st.get("deployed"))
true_("网络已删", any(l.startswith("ACTION netrm moontv-net") for l in req_lines()))
eq("只剩 core 缺失", "absent", (st.get("core") or {}).get("state"))

print("== 重装后跑 run.sh uninstall")
rc, out = install(*base)
eq("重装退出码", 0, rc)
d = call("deploy")
eq("再部署成功", None, d.get("error"))
rc, out = runsh("uninstall")
eq("run.sh uninstall 退出码", 0, rc)
false_("run.sh 卸载后 env 已删", os.path.isfile(ENVF))
true_("run.sh 卸载后容器已删",
      any(l.startswith("ACTION rm moontv-core") for l in req_lines()))

# ------------------------------------------------------------------ 9 边界
print("== 边界")
n = call("uninstall", {"confirm": "moontvplus"})
true_("未安装时卸载报错", n.get("error"))
s = call("status")
false_("未安装时 installed=False", s.get("installed"))

print("")
print("通过 %d 项，失败 %d 项" % (passed, failed))
for f in fails:
    print("  - %s" % f)
sys.exit(1 if failed else 0)
PY
