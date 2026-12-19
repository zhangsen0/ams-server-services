#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS FTP 插件后端 —— pure-ftpd 虚拟用户（对标宝塔「FTP」页）。

设计：
  * 真源是 users.json（元数据，**不含密码**）；密码只经由 stdin 交给 pure-pw，
    不落盘明文、不进 argv（ps 看不到）。
  * 每个用户对应 pure-pw 数据库里的一条记录，:file:`pureftpd.pdb` 是投影。
  * 明文 FTP 是危险面：TLS 开关默认「机会式」（-Y 2），强制 TLS 用 -Y 1；
    面板在 capabilities 与接口 warn 字段里写清代价，不拦。
  * 用 sftp 能覆盖的需求就不要开 FTP —— 这里存在是为了「宝塔有，咱也有」。
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("ftp")

FT_DIR = os.path.join(a.conf_dir, "plugins", "ftp")
USERS = os.path.join(FT_DIR, "users.json")
PWDB = os.path.join(FT_DIR, "pureftpd.passwd")
PDB = os.path.join(FT_DIR, "pureftpd.pdb")
ARGS = os.path.join(FT_DIR, "ftpd.args")
TLSD = os.path.join(FT_DIR, "tls")
UNIT = "ams-ftp"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
PORT_MIN, PORT_MAX = 1024, 65535
HOME_BAD = ("/", "/proc", "/sys", "/dev", "/boot")

# 测试与自定义安装路径的注入口（与 SDK 的 AMS_APT_BIN 同思路）
def pw_bin():
    return os.environ.get("AMS_FTP_PW_BIN") or a.which("pure-pw")


def ftpd_bin():
    return os.environ.get("AMS_FTP_BIN") or a.which("pure-ftpd")


def need_pw():
    path = pw_bin()
    if not path:
        raise AmsError("没装 pure-ftpd（面板「软件商店」装，或 apt install pure-ftpd）")
    return path


# ------------------------------------------------------------------ 配置
def load_users():
    try:
        with open(USERS, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    return data if isinstance(data, dict) else {}


def save_users(data):
    a.mkdir(FT_DIR, 0o700)
    tmp = USERS + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, USERS)


def svc_args():
    try:
        with open(ARGS, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def write_args(text):
    a.mkdir(FT_DIR, 0o700)
    tmp = ARGS + ".part"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text.strip() + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, ARGS)


def build_args():
    """按配置生成 pure-ftpd 启动参数（-lpuredb 必须带 pdb 绝对路径）。"""
    port = a.conf_int("P_PORT", 21, PORT_MIN, PORT_MAX)
    maxc = a.conf_int("P_MAX_CONN", 20, 1, 500)
    tls = a.conf("P_TLS", "2")
    pub = a.conf("P_PUBLIC_IP", "")
    parts = [
        ftpd_bin() or "/usr/sbin/pure-ftpd",
        "-lpuredb:%s" % PDB,
        "-j", "-E", "-H",              # 自动建家目录 / 禁匿名 / 隐藏点文件
        "-p", "21000:21100",           # 被动端口范围
        "-c", str(maxc),
        "-k", "90%",
        "-C", "20",                    # 每 IP 连接上限
    ]
    if port != 21:
        parts += ["-S", str(port)]
    if pub:
        parts += ["-P", pub]
    if tls in ("1", "2"):
        parts += ["-Y", tls, "-J", "HIGH"]
        if os.path.isfile(os.path.join(TLSD, "cert.pem")):
            parts += ["-K", os.path.join(TLSD, "cert.pem")]
    return " ".join(parts)


def run_sh(action):
    """生命周期交回 run.sh（它复用 _shared/lib.sh 的 systemd/nohup 双路径）。"""
    candidates = [os.path.join(a.prefix, "plugins", "ftp", "run.sh"),
                  os.path.join(os.path.dirname(os.path.abspath(__file__)), "run.sh")]
    for path in candidates:
        if os.path.isfile(path):
            return a.run(["/bin/bash", path, action], timeout=120)
    raise AmsError("找不到 run.sh，无法 %s 服务" % action)


def apply_config():
    """写启动参数 → 重建 pdb → 重写 unit 并重启。服务没起来不算失败（参数已落盘）。"""
    write_args(build_args())
    mk = a.run([pw_bin() or "pure-pw", "mkdb", PDB, "-f", PWDB], timeout=30)
    res = run_sh("restart")
    out = {"ok": True, "args": build_args(), "mkdb": mk.ok}
    if not res.ok:
        out["warn"] = "参数已保存，但服务重启失败：" + (res.first_line() or "未知错误")
    return out


def make_selfsigned():
    a.mkdir(TLSD, 0o700)
    cert, key = os.path.join(TLSD, "cert.pem"), os.path.join(TLSD, "key.pem")
    if os.path.isfile(cert) and os.path.isfile(key):
        return cert
    res = a.run([a.which("openssl") or "openssl", "req", "-x509", "-nodes", "-days", "3650",
                 "-newkey", "rsa:2048", "-keyout", key, "-out", cert,
                 "-subj", "/CN=ams-ftp"], timeout=60)
    if not res.ok:
        raise AmsError("生成自签证书失败：" + (res.first_line() or "openssl 不可用"))
    os.chmod(key, 0o600)
    return cert


# ------------------------------------------------------------------ 端点
def ep_status(payload):
    users = load_users()
    return {
        "ok": True,
        "installed": bool(ftpd_bin()),
        "running": a.svc_state(UNIT) == "active",
        "port": a.conf_int("P_PORT", 21, PORT_MIN, PORT_MAX),
        "tls": a.conf("P_TLS", "2"),
        "users_total": len(users),
        "users_enabled": sum(1 for u in users.values() if u.get("enabled", True)),
        "home_root": a.conf("P_HOME_ROOT", "/www/wwwroot"),
        "warn": "FTP 是明文协议；仅内网/VPN 里用，公网请开强制 TLS 或改用 sftp",
    }


def ep_install(payload):
    a.need_root()
    if ftpd_bin():
        out = apply_config()
        out.update({"ok": True, "msg": "pure-ftpd 已安装，已按当前参数重启"})
        return out
    a.mkdir(FT_DIR, 0o700)
    a.pkg_install(["pure-ftpd"])
    if not os.path.isfile(PWDB):
        a.write_text(PWDB, "", 0o600)
    if a.conf("P_TLS", "2") in ("1", "2"):
        make_selfsigned()
    out = apply_config()
    out.update({"ok": True, "msg": "pure-ftpd 已安装"})
    return out


def ep_users(payload):
    data = load_users()
    rows = []
    for name in sorted(data):
        u = data[name]
        rows.append({
            "name": name,
            "home": u.get("home", ""),
            "quota_mb": u.get("quota_mb", 0),
            "enabled": bool(u.get("enabled", True)),
            "note": u.get("note", ""),
            "updated": u.get("updated", ""),
        })
    return {"ok": True, "rows": rows, "total": len(rows), "home_root": a.conf("P_HOME_ROOT", "/www/wwwroot")}


def ep_user_save(payload):
    a.need_root()
    pw = need_pw()
    name = a.need_name(payload.get("name"), "用户名", 32).lower()
    if not NAME_RE.match(name):
        raise AmsError("用户名只能用小写字母、数字、下划线、点、减号，且字母数字开头")
    home = str(payload.get("home") or "").strip()
    if not home.startswith("/"):
        raise AmsError("家目录必须是绝对路径")
    home = os.path.normpath(home)
    if home in HOME_BAD or home.startswith(tuple(p + "/" for p in HOME_BAD)):
        raise AmsError("家目录不能是系统目录：%s" % home)
    quota = int(payload.get("quota_mb") or 0)
    if quota < 0 or quota > 1024 * 1024:
        raise AmsError("配额范围 0–1048576 MB（0 表示不限）")
    data = load_users()
    existed = name in data
    password = str(payload.get("password") or "")
    if not existed and not password:
        raise AmsError("新用户必须设置密码（至少 8 位）")
    if not existed and len(password) < 8:
        raise AmsError("新用户密码至少 8 位")
    if password and len(password) > 128:
        raise AmsError("密码太长")
    if not a.have("pure-pw") and not os.environ.get("AMS_FTP_PW_BIN"):
        raise AmsError("没装 pure-ftpd")
    a.mkdir(home, 0o755)
    quota_arg = "%d:%d" % (quota, 0)
    if existed:
        res = a.run([pw, "usermod", name, "-u", "ftp", "-g", "ftp", "-d", home,
                     "-f", PWDB, "-t", quota_arg], timeout=30)
    else:
        if not password:
            raise AmsError("新用户必须设置密码")
        res = a.run([pw, "useradd", name, "-u", "ftp", "-g", "ftp", "-d", home,
                     "-f", PWDB, "-t", quota_arg], timeout=30,
                    input_text=password + "\n" + password + "\n")
    if not res.ok:
        raise AmsError("pure-pw 失败：" + (res.first_line() or "未知错误"))
    if password and existed:
        res = a.run([pw, "passwd", name, "-f", PWDB], timeout=30,
                    input_text=password + "\n" + password + "\n")
        if not res.ok:
            raise AmsError("改密码失败：" + (res.first_line() or "未知错误"))
    data[name] = {
        "home": home,
        "quota_mb": quota,
        "enabled": bool(payload.get("enabled", True)),
        "note": str(payload.get("note") or "")[:120],
        "updated": a.now(),
    }
    save_users(data)
    out = apply_config()
    out.update({"ok": True, "name": name, "created": not existed})
    return out


def ep_user_remove(payload):
    a.need_root()
    pw = need_pw()
    name = a.need_name(payload.get("name"), "用户名", 32).lower()
    data = load_users()
    if name not in data:
        raise AmsError("没有这个用户：%s" % name)
    if str(payload.get("confirm") or "") != name:
        raise AmsError("需要输入用户名确认删除")
    res = a.run([pw, "userdel", name, "-f", PWDB], timeout=30)
    if not res.ok:
        raise AmsError("删除失败：" + (res.first_line() or "未知错误"))
    data.pop(name, None)
    save_users(data)
    apply_config()
    return {"ok": True, "removed": name}


def ep_svc(payload):
    a.need_root()
    action = str(payload.get("action") or "")
    if action not in ("start", "stop", "restart"):
        raise AmsError("action 只能是 start/stop/restart")
    res = run_sh(action)
    return {"ok": res.ok, "action": action, "state": a.svc_state(UNIT),
            "detail": (res.out or res.err or "").strip()[:400]}


def ep_tls(payload):
    a.need_root()
    mode = str(payload.get("mode") or "2")
    if mode not in ("0", "1", "2"):
        raise AmsError("mode：0=关闭 1=强制 2=机会式")
    if mode in ("1", "2"):
        make_selfsigned()
    env = os.path.join(a.conf_dir, "plugins", "ftp.env")
    lines = []
    try:
        with open(env, encoding="utf-8") as fh:
            lines = [ln for ln in fh.read().splitlines() if not ln.startswith("P_TLS=")]
    except OSError:
        pass
    lines.append("P_TLS='%s'" % mode)
    a.write_text(env, "\n".join(lines) + "\n", 0o600)
    apply_config()
    return {"ok": True, "tls": mode}


def ep_apply(payload):
    a.need_root()
    return apply_config()


def ep_logs(payload):
    path = os.path.join(a.log_dir, "ftp.log")
    lines = a.conf_int("P_LOG_LINES", 200, 10, 2000)
    if not os.path.isfile(path):
        for cand in ("/var/log/pure-ftpd/transfer.log", "/var/log/messages"):
            if os.path.isfile(cand):
                path = cand
                break
    return {"ok": True, "path": path, "text": a.tail(path, lines)}


def ep_dirs(payload):
    """可选家目录（站点根 + 已有站点目录），方便前端下拉。"""
    root = a.conf("P_HOME_ROOT", "/www/wwwroot")
    out = [root]
    try:
        for name in sorted(os.listdir(root))[:50]:
            full = os.path.join(root, name)
            if os.path.isdir(full):
                out.append(full)
    except OSError:
        pass
    return {"ok": True, "dirs": out}


ROUTES = {
    "status": ep_status,
    "install": ep_install,
    "apply": ep_apply,
    "users": ep_users,
    "user_save": ep_user_save,
    "user_remove": ep_user_remove,
    "svc": ep_svc,
    "tls": ep_tls,
    "logs": ep_logs,
    "dirs": ep_dirs,
}

if __name__ == "__main__":
    sys.exit(a.main(ROUTES))
