#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 插件后端 SDK —— 标准库，零依赖。

每个插件只需写「业务函数」，配置读取、stdin/stdout 协议、异常包装、
子进程、缓存、路径守卫这些样板全在这里。

最小插件（plugins/hello/api.py）：

    import os, sys
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
    from ams_api import Ams

    a = Ams("hello")

    def ep_ping(payload):
        return {"pong": True, "name": a.conf("P_NAME", "world")}

    if __name__ == "__main__":
        a.main({"ping": ep_ping})

约定（与 panel.py 的 plugin_api 一致）：
  * 面板用 `python3 api.py <ep>` 起进程，stdin 一个 JSON，stdout 一个 JSON；
  * 业务函数收到的 payload 一定是 dict（缺省 {}），返回 dict 即成功；
  * 出错抛 AmsError（或任何异常），SDK 统一转成 {"error": "..."} 并 exit 1；
  * 配置读 `$AMS_CONF_DIR/plugins/<pid>.env`（600，P_ 前缀，由 run.sh 写）。
"""

import errno
import json
import os
import re
import subprocess
import sys
import time

MAX_PAYLOAD = 1024 * 1024          # 与面板 /api/plugin/api 的 1MB 上限一致
MAX_OUTPUT = 2 * 1024 * 1024       # 单次子进程输出上限（超出截断）


class AmsError(Exception):
    """业务错误：消息会原样回给前端。"code" 只是给日志分类用。"""

    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


class Proc(object):
    """subprocess 结果的小包装，省得每处都写 .stdout/.returncode。"""

    __slots__ = ("code", "out", "err", "cmd")

    def __init__(self, code, out, err, cmd):
        self.code = code
        self.out = out
        self.err = err
        self.cmd = cmd

    @property
    def ok(self):
        return self.code == 0

    def text(self):
        return (self.out or "") + (self.err or "")

    def first_line(self):
        for line in self.text().splitlines():
            if line.strip():
                return line.strip()
        return ""


class Ams(object):
    def __init__(self, pid, conf_dir=None, log_dir=None, prefix=None):
        self.pid = pid
        self.conf_dir = conf_dir or os.environ.get("AMS_CONF_DIR") or "/etc/ams"
        self.log_dir = log_dir or os.environ.get("AMS_LOG_DIR") or "/var/log/ams"
        self.prefix = prefix or os.environ.get("AMS_PREFIX") or "/opt/ams"
        self.env_file = os.path.join(self.conf_dir, "plugins", pid + ".env")
        self.state_dir = os.path.join(self.conf_dir, "plugins", "state")
        self._env = None

    # ------------------------------------------------------------ 配置
    def env_all(self):
        """读一次 env 文件并缓存（同一进程内只读一次）。"""
        if self._env is not None:
            return self._env
        data = {}
        try:
            with open(self.env_file, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    val = val.strip()
                    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                        val = val[1:-1]
                    data[key.strip()] = val
        except OSError:
            pass
        self._env = data
        return data

    def conf(self, key, default=""):
        val = self.env_all().get(key)
        return default if val is None or val == "" else val

    def conf_int(self, key, default=0, lo=None, hi=None):
        try:
            num = int(str(self.conf(key, default)).strip())
        except (TypeError, ValueError):
            num = int(default)
        if lo is not None and num < lo:
            num = lo
        if hi is not None and num > hi:
            num = hi
        return num

    def conf_bool(self, key, default=False):
        val = str(self.conf(key, "1" if default else "0")).strip().lower()
        return val in ("1", "true", "yes", "on")

    # ------------------------------------------------------------ 输入输出
    @staticmethod
    def payload():
        """读 stdin 的 JSON；空输入、非 JSON、超大一律当 {}（不让请求体打崩插件）。"""
        try:
            raw = sys.stdin.buffer.read(MAX_PAYLOAD)
        except (AttributeError, OSError):
            raw = b""
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def emit(obj):
        text = json.dumps(obj, ensure_ascii=False, default=str)
        sys.stdout.write(text)
        sys.stdout.write("\n")
        sys.stdout.flush()

    def ok(self, obj=None):
        self.emit(obj if obj is not None else {"ok": True})

    def fail(self, message, code=1):
        self.emit({"error": str(message)})
        sys.exit(code)

    def main(self, routes, argv=None):
        """argv[1] 是端点名，等价于 plugin.json 里 api 的 cmd 第三个参数。"""
        argv = list(sys.argv[1:] if argv is None else argv)
        if not argv or argv[0] in ("-h", "--help", "help"):
            self.emit({"endpoints": sorted(routes)})
            return
        ep = argv[0]
        fn = routes.get(ep)
        if fn is None:
            self.fail("未知端点：%s（可用：%s）" % (ep, ", ".join(sorted(routes))), 2)
        try:
            result = fn(self.payload())
        except AmsError as exc:
            self.fail(exc, exc.code)
            return
        except KeyboardInterrupt:
            self.fail("已中断", 130)
            return
        except Exception as exc:            # noqa: BLE001 - 插件不该把 traceback 丢给前端
            self.fail("%s: %s" % (type(exc).__name__, exc))
            return
        self.ok(result if result is not None else {"ok": True})

    # ------------------------------------------------------------ 校验
    @staticmethod
    def need(cond, message):
        if not cond:
            raise AmsError(message)

    @staticmethod
    def need_str(payload, key, message=None, maxlen=200, pattern=None):
        val = payload.get(key)
        val = "" if val is None else str(val).strip()
        if not val:
            raise AmsError(message or ("缺少参数：" + key))
        if len(val) > maxlen:
            raise AmsError((message or key) + " 太长（上限 %d）" % maxlen)
        if pattern and not re.match(pattern, val):
            raise AmsError((message or key) + " 格式不合法：" + val)
        return val

    @staticmethod
    def need_name(value, label="名称", maxlen=64):
        text = str(value or "").strip()
        if not text:
            raise AmsError(label + "不能为空")
        if len(text) > maxlen:
            raise AmsError(label + "太长（上限 %d）" % maxlen)
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.@-]*$", text):
            raise AmsError(label + "只能用字母、数字、下划线、点、@、减号，且不能以符号开头：" + text)
        return text

    def need_root(self):
        if os.geteuid() != 0:
            raise AmsError("该操作需要 root")

    # ------------------------------------------------------------ 子进程
    def run(self, cmd, input_text=None, timeout=30, cwd="/", env=None, check=False):
        """跑外部命令。永不抛异常（除了 AmsError 当 check=True）。"""
        cmd = [str(x) for x in cmd]
        base = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
                "DEBIAN_FRONTEND": "noninteractive"}
        if env:
            base.update(env)
        try:
            proc = subprocess.run(
                cmd,
                input=None if input_text is None else input_text.encode("utf-8"),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
                cwd=cwd or "/", env=base,
            )
            out = proc.stdout.decode("utf-8", "replace")
            err = proc.stderr.decode("utf-8", "replace")
            res = Proc(proc.returncode, out, err, cmd)
        except subprocess.TimeoutExpired:
            res = Proc(124, "", "命令超时（%ds）：%s" % (timeout, " ".join(cmd)), cmd)
        except OSError as exc:
            res = Proc(127, "", str(exc), cmd)
        if len(res.out) > MAX_OUTPUT:
            res.out = res.out[:MAX_OUTPUT] + "\n…（输出超长已截断）"
        if check and not res.ok:
            raise AmsError(res.first_line() or ("命令失败：" + " ".join(cmd)))
        return res

    @staticmethod
    def which(name):
        for path in ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"):
            full = os.path.join(path, name)
            if os.path.isfile(full) and os.access(full, os.X_OK):
                return full
        return ""

    def have(self, name):
        return bool(self.which(name))

    def pkg_install(self, names, timeout=600):
        """apt 装包；同一时刻只允许一个 apt 在跑（df 锁冲突会直接失败）。

        测试注入点：AMS_APT_BIN 指一个假 apt-get，避免测试真装包污染宿主机。
        """
        binp = os.environ.get("AMS_APT_BIN") or self.which("apt-get")
        if not binp or not os.path.isfile(binp):
            raise AmsError("这台机器没有 apt-get，无法自动安装软件包")
        cmd = [binp, "install", "-y", "-qq",
               "-o", "DPkg::Lock::Timeout=120", "-o", "Acquire::Retries=3"]
        res = self.run(cmd + list(names), timeout=timeout)
        if not res.ok:
            raise AmsError("安装失败：" + (res.err.strip().splitlines() or ["未知错误"])[-1])

    # ------------------------------------------------------------ 文件 / 路径
    @staticmethod
    def safe_path(base, rel, must_exist=False):
        """把用户给的相对路径拼到 base 下并确认真身没跑出 base（防 ../ 穿越与软链逃逸）。"""
        base_abs = os.path.realpath(base)
        text = str(rel or "").strip() or "/"
        if "\x00" in text:
            raise AmsError("路径含非法字符")
        full = os.path.realpath(os.path.join(base_abs, text.lstrip("/")))
        if full != base_abs and not full.startswith(base_abs + os.sep):
            raise AmsError("路径越界：" + text)
        if must_exist and not os.path.exists(full):
            raise AmsError("不存在：" + text)
        return full

    @staticmethod
    def read_text(path, limit=256 * 1024):
        try:
            with open(path, "rb") as fh:
                data = fh.read(limit)
            return data.decode("utf-8", "replace")
        except OSError:
            return ""

    def write_text(self, path, text, mode=0o644):
        """原子写：先写临时文件再 rename，避免半截配置被 reload。"""
        parent = os.path.dirname(path) or "."
        self.mkdir(parent)
        tmp = os.path.join(parent, ".%s.tmp%d" % (os.path.basename(path), os.getpid()))
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        return path

    @staticmethod
    def mkdir(path, mode=0o755):
        if path and not os.path.isdir(path):
            try:
                os.makedirs(path, mode)
            except OSError as exc:
                if exc.errno != errno.EEXIST:
                    raise AmsError("建目录失败 %s：%s" % (path, exc))
        return path

    @staticmethod
    def now(fmt="%Y-%m-%d %H:%M:%S"):
        return time.strftime(fmt)

    @staticmethod
    def file_size(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0

    def tail(self, path, lines=100):
        data = self.read_text(path, 1024 * 1024)
        if not data:
            return ""
        rows = data.splitlines()
        return "\n".join(rows[-max(1, int(lines)):])

    # ------------------------------------------------------------ 缓存（带 TTL）
    def _state_file(self, name):
        return os.path.join(self.state_dir, "%s-%s.json" % (self.pid, name))

    def state_read(self, name, default=None):
        try:
            with open(self._state_file(name), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return default

    def state_write(self, name, obj):
        self.mkdir(self.state_dir)
        path = self._state_file(name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return path

    def cached(self, key, ttl, producer, fresh=False):
        """带 TTL 的 JSON 缓存。producer() 只在过期时执行。

        返回 (值, meta)，meta 形如 {"cached": True, "age": 12}。
        producer 抛异常时不写缓存（下次还会重试），错误原样往外抛。
        """
        now = time.time()
        if not fresh:
            hit = self.state_read(key)
            if isinstance(hit, dict) and "value" in hit:
                age = now - float(hit.get("at") or 0)
                if age <= ttl:
                    return hit["value"], {"cached": True, "age": int(age)}
        value = producer()
        self.state_write(key, {"at": now, "value": value})
        return value, {"cached": False, "age": 0}

    # ------------------------------------------------------------ 展示
    @staticmethod
    def human_bytes(num):
        try:
            num = float(num or 0)
        except (TypeError, ValueError):
            num = 0.0
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if num < 1024 or unit == "TB":
                return ("%d%s" % (num, unit)) if unit == "B" else ("%.1f%s" % (num, unit))
            num /= 1024.0
        return "%.1fTB" % num

    @staticmethod
    def human_secs(sec):
        sec = int(sec or 0)
        if sec < 60:
            return "%d 秒" % sec
        if sec < 3600:
            return "%d 分钟" % (sec // 60)
        if sec < 86400:
            return "%d 小时" % (sec // 3600)
        return "%d 天" % (sec // 86400)

    @staticmethod
    def mask_value(key, value, reveal=False):
        """配置里的密码/密钥默认打码，要明文得显式 reveal。"""
        if reveal:
            return value
        if re.search(r"(PASS|PASSWD|SECRET|TOKEN|KEY|CREDENTIAL|AUTH|COOKIE|PRIVATE)", str(key or ""), re.I):
            return "***"
        return value

    # ------------------------------------------------------------ 系统
    @staticmethod
    def mem_total_mb():
        try:
            with open("/proc/meminfo", encoding="ascii") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        return int(line.split()[1]) // 1024
        except (OSError, ValueError):
            pass
        return 0

    @staticmethod
    def disk_free_mb(path="/"):
        try:
            st = os.statvfs(path)
            return st.f_bavail * st.f_frsize // (1024 * 1024)
        except OSError:
            return 0

    def mem_hint(self, mb, what="该组件"):
        """内存提示（**只提示、不拦截**）：装重件前把它塞进返回值的 warn 字段给前端展示。

        小机器上装 MySQL/PHP 完全可行，代价是自己盯住 OOM —— 由用户决定，不由插件替用户决定。
        """
        total = self.mem_total_mb()
        avail = self.mem_avail_mb()
        if total and total < int(mb):
            return ("%s 官方建议 ≥%d MB 内存，本机只有 %d MB（可用 %d MB）："
                    "能装，但并发上来可能被 OOM 杀掉；建议先加 swap 或改用远端连接。"
                    % (what, int(mb), total, avail))
        return ""

    @staticmethod
    def mem_avail_mb():
        try:
            with open("/proc/meminfo", encoding="ascii") as fh:
                for line in fh:
                    if line.startswith("MemAvailable:"):
                        return int(line.split()[1]) // 1024
        except (OSError, ValueError):
            pass
        return 0

    @staticmethod
    def pid_alive(pid):
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return False
        if pid <= 1:
            return False
        try:
            os.kill(pid, 0)
        except OSError as exc:
            return exc.errno == errno.EPERM
        return True

    def svc_state(self, unit):
        """systemd 优先；没有 systemd 的环境按 pidfile 判断（小容器里常见）。"""
        if self.have("systemctl") and os.path.isdir("/run/systemd/system"):
            res = self.run([self.which("systemctl"), "is-active", unit], timeout=6)
            state = (res.out or res.err).strip()
            if state:
                return state
        pidfile = os.path.join(self.state_dir, unit + ".pid")
        try:
            with open(pidfile, encoding="ascii") as fh:
                pid = fh.read().strip()
        except OSError:
            return "inactive"
        return "active" if self.pid_alive(pid) else "inactive"

    def svc_ctl(self, unit, action):
        if action not in ("start", "stop", "restart", "reload", "enable", "disable"):
            raise AmsError("不支持的服务动作：" + action)
        if self.have("systemctl") and os.path.isdir("/run/systemd/system"):
            res = self.run([self.which("systemctl"), action, unit], timeout=90)
            if not res.ok and action != "stop":
                raise AmsError("%s %s 失败：%s" % (action, unit, res.first_line()))
            return True
        raise AmsError("这台机器没有 systemd，请用插件自带的启停方式")
