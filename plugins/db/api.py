#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AMS 数据库插件后端 —— MySQL / MariaDB 管理（对标宝塔「数据库」页）。

两种模式（P_MODE）：
  local  —— 本机 MariaDB（可一键 apt 安装并初始化）
  remote —— 只连远端实例，什么都不装（小机器推荐）

安全要点：
  * 密码**永远不进 argv**：一律写临时 --defaults-extra-file（600，用完即删），SQL 走 stdin；
  * 库名/用户名/主机用白名单正则 + 反引号转义，字符串值严格转义；
  * 删库/删用户要求 confirm 精确匹配，回显密码默认打码（reveal=1 才明文）；
  * 任意 SQL 默认关闭（P_ALLOW_SQL=0），开启后也只跑单条、限时、限行。
"""

import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("db")

IDENT_RE = re.compile(r"^[A-Za-z0-9_$][A-Za-z0-9_$]{0,63}$")
HOST_RE = re.compile(r"^[A-Za-z0-9_.%\-]{1,60}$")
SYS_DBS = ("information_schema", "performance_schema", "mysql", "sys")
CHARSETS = {"utf8mb4": "utf8mb4_general_ci", "utf8": "utf8_general_ci",
            "gbk": "gbk_chinese_ci", "latin1": "latin1_swedish_ci"}
PRIVS = {
    "read": "SELECT, SHOW VIEW, LOCK TABLES",
    "write": "SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, INDEX, ALTER, "
             "CREATE TEMPORARY TABLES, LOCK TABLES, EXECUTE, SHOW VIEW",
    "all": "ALL PRIVILEGES",
}


# ---------------------------------------------------------------- 连接
def client():
    override = os.environ.get("AMS_MYSQL_CLIENT")
    if override:
        return override
    for name in ("mysql", "mariadb"):
        path = a.which(name)
        if path:
            return path
    raise AmsError("本机没有 mysql 客户端：apt-get install -y default-mysql-client（或 mariadb-client）")


def conn_conf():
    """把连接参数写成 mysql 客户端配置；密码不经过命令行。"""
    mode = a.conf("P_MODE", "remote")
    lines = ["[client]", "default-character-set=utf8mb4"]
    if mode == "local":
        sock = a.conf("P_SOCKET", "") or guess_socket()
        if sock:
            lines.append("socket=%s" % sock)
        else:
            lines.append("host=127.0.0.1")
            lines.append("port=%d" % a.conf_int("P_PORT", 3306, 1, 65535))
        user = a.conf("P_USER", "root")
        pw = a.conf("P_PASSWORD", "")
    else:
        lines.append("host=%s" % a.conf("P_HOST", "127.0.0.1"))
        lines.append("port=%d" % a.conf_int("P_PORT", 3306, 1, 65535))
        user = a.conf("P_USER", "root")
        pw = a.conf("P_PASSWORD", "")
    lines.append("user=%s" % user)
    if pw:
        lines.append('password="%s"' % pw.replace("\\", "\\\\").replace('"', '\\"'))
    lines.append("connect-timeout=8")
    return "\n".join(lines) + "\n", mode, sock_of(mode)


def sock_of(mode):
    if mode != "local":
        return ""
    return a.conf("P_SOCKET", "") or guess_socket()


def guess_socket():
    for path in ("/run/mysqld/mysqld.sock", "/var/run/mysqld/mysqld.sock",
                 "/tmp/mysql.sock", "/var/lib/mysql/mysql.sock"):
        if os.path.exists(path):
            return path
    return ""


def test_env():
    """测试注入点：把 AMS_MYSQL*/MOCK_* 透传给子进程（生产环境返回 None）。"""
    keep = {k: v for k, v in os.environ.items()
            if k.startswith("AMS_MYSQL") or k.startswith("MOCK_")}
    return keep or None


def _defaults_file():
    text = conn_conf()[0]
    fd, path = tempfile.mkstemp(prefix="amsdb-", suffix=".cnf")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(path, 0o600)
    return path


def mysql(sql, db=None, timeout=30):
    """执行 SQL（走 stdin，不出现在 ps 里），返回 (columns, rows, raw)。"""
    cnf = _defaults_file()
    try:
        cmd = [client(), "--defaults-extra-file=" + cnf, "--batch"]
        if db:
            cmd += ["-D", db]
        res = a.run(cmd, input_text=sql, timeout=timeout, env=test_env())
    finally:
        try:
            os.remove(cnf)
        except OSError:
            pass
    if not res.ok:
        raise AmsError(clean_err(res.err or res.out))
    cols, rows = parse_tsv(res.out)
    return cols, rows, res.out


def clean_err(text):
    text = (text or "").strip()
    text = re.sub(r"^mysql: \[Warning\].*$", "", text, flags=re.M)
    text = re.sub(r"ERROR \d+ \(\w+\) at line \d+: ", "", text)
    lines = [l for l in text.splitlines() if l.strip()]
    return lines[-1] if lines else "未知错误"


def parse_tsv(out):
    if not out:
        return [], []
    lines = out.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines:
        return [], []
    cols = [unesc(c) for c in lines[0].split("\t")]
    rows = [[unesc(c) for c in line.split("\t")] for line in lines[1:]]
    return cols, rows


def unesc(text):
    return (text.replace("\\t", "\t").replace("\\n", "\n")
                .replace("\\\\", "\\").replace("\\0", ""))


def rows_dict(cols, rows):
    return [dict(zip(cols, r)) for r in rows]


def ident(name, label="名称"):
    text = str(name or "").strip()
    if not IDENT_RE.match(text):
        raise AmsError("%s只能包含字母、数字、下划线、$，且不超过 64 字符：%s" % (label, text))
    return text


def qi(name):
    return "`" + ident(name).replace("`", "``") + "`"


def qs(text):
    return "'" + str(text).replace("\\", "\\\\").replace("'", "''").replace("\x00", "") + "'"


def need_db(payload):
    return ident(payload.get("db"), "数据库名")


# ---------------------------------------------------------------- 端点
def ep_status(_p):
    mode = a.conf("P_MODE", "remote")
    warn = ""
    info = {"mode": mode, "host": a.conf("P_HOST", "127.0.0.1"), "port": a.conf_int("P_PORT", 3306),
            "user": a.conf("P_USER", "root"), "socket": sock_of(mode),
            "client": bool(os.environ.get("AMS_MYSQL_CLIENT")
                           or a.which("mysql") or a.which("mariadb")),
            "server_installed": bool(a.which("mysqld") or a.which("mariadb-server") is not None
                                     or os.path.isdir("/etc/mysql")),
            "connected": False, "version": "", "error": "",
            "threads": 0, "max_connections": 0, "uptime": 0, "datadir_mb": 0}
    if mode == "local":
        for unit in ("mariadb", "mysql"):
            st = a.svc_state(unit)
            if st and st != "inactive":
                info["service"] = st
                info["unit"] = unit
                break
        warn = a.mem_hint(600, "MySQL/MariaDB")
    try:
        cols, rows, _ = mysql("SELECT VERSION();", timeout=12)
        if rows:
            info["version"] = rows[0][0]
            info["connected"] = True
    except AmsError as exc:
        info["error"] = str(exc)
        return {"ok": False, "info": info, "warn": warn}
    for name, key, cast in (("Threads_connected", "threads", int), ("Uptime", "uptime", int)):
        try:
            c, r, _ = mysql("SHOW GLOBAL STATUS LIKE '%s';" % name, timeout=10)
            if r:
                info[key] = cast(r[0][1])
        except (AmsError, ValueError):
            pass
    try:
        c, r, _ = mysql("SHOW VARIABLES LIKE 'max_connections';", timeout=10)
        if r:
            info["max_connections"] = int(r[0][1])
    except (AmsError, ValueError):
        pass
    datadir = "/var/lib/mysql"
    if os.path.isdir(datadir):
        res = a.run(["du", "-sm", datadir], timeout=12)
        try:
            info["datadir_mb"] = int(res.out.split()[0])
        except (IndexError, ValueError):
            info["datadir_mb"] = 0
    return {"ok": True, "info": info, "warn": warn}


def ep_test(_p):
    started = time.time()
    cols, rows, _ = mysql("SELECT VERSION(), CURRENT_USER();", timeout=15)
    return {"ok": True, "version": rows[0][0] if rows else "",
            "user": rows[0][1] if rows and len(rows[0]) > 1 else "",
            "ms": int((time.time() - started) * 1000)}


def ep_dbs(_p):
    sql = ("SELECT t.table_schema AS db, COUNT(*) AS tables, "
           "ROUND(SUM(t.data_length + t.index_length) / 1024 / 1024, 1) AS mb, "
           "MAX(t.table_collation) AS collation "
           "FROM information_schema.tables t GROUP BY t.table_schema ORDER BY t.table_schema;")
    cols, rows, _ = mysql(sql, timeout=25)
    items = []
    for row in rows_dict(cols, rows):
        if row["db"] in SYS_DBS:
            continue
        items.append({"name": row["db"], "tables": int(row["tables"] or 0),
                      "mb": float(row["mb"] or 0), "collation": row.get("collation") or ""})
    total_mb = round(sum(i["mb"] for i in items), 1)
    return {"items": items, "total": len(items), "total_mb": total_mb, "sys_dbs": list(SYS_DBS)}


def ep_db_create(p):
    a.need_root()
    name = ident(p.get("name"), "数据库名")
    cs = str(p.get("charset") or "utf8mb4")
    if cs not in CHARSETS:
        raise AmsError("不支持的字符集：" + cs)
    if name in SYS_DBS:
        raise AmsError("系统库名不能占用：" + name)
    mysql("CREATE DATABASE IF NOT EXISTS %s DEFAULT CHARACTER SET %s COLLATE %s;"
          % (qi(name), cs, CHARSETS[cs]), timeout=30)
    return {"ok": True, "name": name, "charset": cs}


def ep_db_drop(p):
    a.need_root()
    name = ident(p.get("name"), "数据库名")
    if name in SYS_DBS:
        raise AmsError("系统库不允许删除")
    if str(p.get("confirm") or "") != name:
        raise AmsError("请输入数据库名确认删除")
    cols, rows, _ = mysql("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=%s;" % qs(name))
    tables = int(rows[0][0]) if rows else 0
    mysql("DROP DATABASE %s;" % qi(name), timeout=60)
    return {"ok": True, "dropped": name, "tables": tables}


def ep_tables(p):
    name = need_db(p)
    limit = max(10, min(500, int(p.get("limit") or 200)))
    offset = max(0, int(p.get("offset") or 0))
    sql = ("SELECT table_name, engine, table_rows, "
           "ROUND((data_length + index_length) / 1024, 1) AS kb, table_collation, table_comment "
           "FROM information_schema.tables WHERE table_schema=%s "
           "ORDER BY table_name LIMIT %d OFFSET %d;" % (qs(name), limit, offset))
    cols, rows, _ = mysql(sql, timeout=25)
    items = [{"name": r["table_name"], "engine": r["engine"], "rows": int(r["table_rows"] or 0),
              "kb": float(r["kb"] or 0), "collation": r["table_collation"], "comment": r["table_comment"]}
             for r in rows_dict(cols, rows)]
    c2, r2, _ = mysql("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema=%s;" % qs(name))
    return {"items": items, "total": int(r2[0][0]) if r2 else len(items), "limit": limit, "offset": offset}


def ep_users(_p):
    try:
        cols, rows, _ = mysql("SELECT user, host, plugin FROM mysql.user ORDER BY user, host;", timeout=20)
    except AmsError:
        cols, rows, _ = mysql("SELECT user, host, '' AS plugin FROM mysql.user ORDER BY user, host;", timeout=20)
    items = [{"user": r["user"], "host": r["host"], "plugin": r.get("plugin") or ""}
             for r in rows_dict(cols, rows)]
    return {"items": items, "total": len(items)}


def ep_user_create(p):
    a.need_root()
    user = ident(p.get("user"), "用户名")
    host = str(p.get("host") or "localhost").strip()
    if not HOST_RE.match(host):
        raise AmsError("主机名不合法：" + host)
    password = str(p.get("password") or "")
    if len(password) < 8 or not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise AmsError("密码至少 8 位，且必须同时包含字母和数字")
    level = str(p.get("priv") or "read")
    if level not in PRIVS:
        raise AmsError("权限级别只能是 read / write / all")
    db = p.get("db")
    stmts = ["CREATE USER IF NOT EXISTS %s@%s IDENTIFIED BY %s;" % (qs(user), qs(host), qs(password)),
             "ALTER USER %s@%s IDENTIFIED BY %s;" % (qs(user), qs(host), qs(password))]
    if db:
        stmts.append("GRANT %s ON %s.* TO %s@%s;" % (PRIVS[level], qi(db), qs(user), qs(host)))
    else:
        stmts.append("GRANT %s ON *.* TO %s@%s;" % (PRIVS[level], qs(user), qs(host)))
    stmts.append("FLUSH PRIVILEGES;")
    mysql("\n".join(stmts), timeout=40)
    return {"ok": True, "user": user, "host": host, "priv": level, "db": db or "*"}


def ep_user_drop(p):
    a.need_root()
    user = ident(p.get("user"), "用户名")
    host = str(p.get("host") or "localhost").strip()
    if not HOST_RE.match(host):
        raise AmsError("主机名不合法：" + host)
    if str(p.get("confirm") or "") != "DELETE":
        raise AmsError("请输入 DELETE 确认删除用户")
    if user == "root":
        raise AmsError("不允许删除 root")
    mysql("DROP USER %s@%s;" % (qs(user), qs(host)), timeout=30)
    return {"ok": True, "dropped": user + "@" + host}


def ep_sql(p):
    a.need_root()
    if not a.conf_bool("P_ALLOW_SQL", False):
        raise AmsError("任意 SQL 默认关闭：到插件「参数」里把「允许执行 SQL」设为 1 再试")
    sql = str(p.get("sql") or "").strip()
    if not sql:
        raise AmsError("SQL 不能为空")
    if len(sql) > 20000:
        raise AmsError("SQL 太长（上限 20000 字符）")
    body = sql.rstrip(";").strip()
    if ";" in strip_quotes(body):
        raise AmsError("一次只能执行一条语句")
    started = time.time()
    cols, rows, _ = mysql(body + ";", db=p.get("db") or None, timeout=20)
    truncated = False
    if len(rows) > 200:
        rows = rows[:200]
        truncated = True
    return {"columns": cols, "rows": list(rows), "count": len(rows),
            "truncated": truncated, "ms": int((time.time() - started) * 1000)}


def strip_quotes(sql):
    """去掉字符串字面量，避免把值里的分号误判成多语句。"""
    out, quote = [], ""
    i = 0
    while i < len(sql):
        ch = sql[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "'\"`":
            quote = ch
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def ep_dump(p):
    a.need_root()
    db = need_db(p)
    outdir = os.path.join(a.log_dir, "db")
    a.mkdir(outdir)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    plain = os.path.join(outdir, "%s-%s.sql" % (db, stamp))
    cnf = _defaults_file()
    try:
        cmd = [os.environ.get("AMS_MYSQLDUMP") or a.which("mysqldump") or "mysqldump",
               "--defaults-extra-file=" + cnf,
               "--single-transaction", "--quick", "--routines", "--events",
               "--result-file=" + plain, db]
        res = a.run(cmd, timeout=600, env=test_env())
    finally:
        try:
            os.remove(cnf)
        except OSError:
            pass
    if not res.ok or not os.path.isfile(plain):
        try:
            os.remove(plain)
        except OSError:
            pass
        raise AmsError("导出失败：" + clean_err(res.err or res.out))
    gz = plain + ".gz"
    with open(plain, "rb") as src, gzip.open(gz, "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst, 1024 * 512)
    os.remove(plain)
    os.chmod(gz, 0o600)
    size = os.path.getsize(gz)
    return {"ok": True, "path": gz, "size": size, "size_h": a.human_bytes(size)}


def ep_import(p):
    a.need_root()
    db = need_db(p)
    path = str(p.get("path") or "").strip()
    if not path or not os.path.isfile(path):
        raise AmsError("找不到 SQL 文件：" + path)
    if os.path.getsize(path) > 512 * 1024 * 1024:
        raise AmsError("文件太大（上限 512MB），请用 mysqldump 在服务器上直接导入")
    opener = gzip.open if path.endswith(".gz") else open
    cnf = _defaults_file()
    try:
        cmd = [client(), "--defaults-extra-file=" + cnf, db]
        with opener(path, "rb") as fh:
            proc = subprocess.Popen(cmd, stdin=fh, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=test_env())
            try:
                _out, err = proc.communicate(timeout=900)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise AmsError("导入超时（900s）")
    finally:
        try:
            os.remove(cnf)
        except OSError:
            pass
    if proc.returncode != 0:
        raise AmsError("导入失败：" + clean_err(err.decode("utf-8", "replace")))
    return {"ok": True, "path": path, "db": db}


def ep_install_local(_p):
    a.need_root()
    warn = a.mem_hint(600, "MariaDB")
    if a.which("mysqld"):
        for unit in ("mariadb", "mysql"):
            a.run(["systemctl", "enable", "--now", unit], timeout=120)
        return {"ok": True, "skipped": True, "detail": "本机已有 MariaDB/MySQL", "warn": warn}
    a.pkg_install(["mariadb-server", "mariadb-client"])
    sock = guess_socket()
    for unit in ("mariadb", "mysql"):
        res = a.run(["systemctl", "enable", "--now", unit], timeout=180)
        if res.ok:
            break
    time.sleep(2)
    sock = sock or guess_socket()
    cf = os.path.join(a.conf_dir, "plugins", "db.env")
    lines = []
    if os.path.isfile(cf):
        with open(cf, encoding="utf-8") as fh:
            lines = [l for l in fh if not l.startswith(("P_MODE=", "P_SOCKET="))]
    lines.append("P_MODE='local'\n")
    if sock:
        lines.append("P_SOCKET='%s'\n" % sock)
    a.write_text(cf, "".join(lines), 0o600)
    a._env = None
    return {"ok": True, "socket": sock, "detail": "MariaDB 已安装并启动（root 走 unix_socket 免密）", "warn": warn}


ROUTES = {
    "status": ep_status,
    "test": ep_test,
    "dbs": ep_dbs,
    "db_create": ep_db_create,
    "db_drop": ep_db_drop,
    "tables": ep_tables,
    "users": ep_users,
    "user_create": ep_user_create,
    "user_drop": ep_user_drop,
    "sql": ep_sql,
    "dump": ep_dump,
    "import": ep_import,
    "install_local": ep_install_local,
}

if __name__ == "__main__":
    a.main(ROUTES)
