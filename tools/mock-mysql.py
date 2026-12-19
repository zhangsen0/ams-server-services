#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""假 mysql / mysqldump 客户端 —— 给 db 插件做端到端测试用，不碰真数据库。

用法：
  AMS_MYSQL_CLIENT=$PWD/tools/mock-mysql.py   # 让 api.py 用这个当 mysql
  AMS_MYSQLDUMP=$PWD/tools/mock-mysql.py      # 同一个文件，按 --result-file 走 dump 分支

支持的行为（够覆盖 db 插件全部端点）：
  SELECT VERSION() / CURRENT_USER() / SELECT 1
  SHOW GLOBAL STATUS LIKE 'x' / SHOW VARIABLES LIKE 'x'
  information_schema.tables 聚合与 WHERE table_schema=...
  information_schema.tables COUNT(*)
  mysql.user 列表
  CREATE DATABASE / DROP DATABASE / CREATE USER / ALTER USER / GRANT / FLUSH / DROP USER
状态存在 $MOCK_DB_STATE（默认 /tmp/mock-mysql-state.json）里，可被测试反复读写。
"""

import json
import os
import re
import sys

STATE = os.environ.get("MOCK_DB_STATE", "/tmp/mock-mysql-state.json")
DEFAULT = {
    "version": "10.11.6-MariaDB",
    "user": "root@localhost",
    "dbs": {"blog": {"tables": 3, "mb": 1.2, "collation": "utf8mb4_general_ci"},
            "shop": {"tables": 8, "mb": 4.6, "collation": "utf8mb4_general_ci"}},
    "users": [{"user": "root", "host": "localhost", "plugin": "unix_socket"},
              {"user": "blog", "host": "%", "plugin": "mysql_native_password"}],
    "tables": [{"table_name": "wp_posts", "engine": "InnoDB", "table_rows": 120,
                "kb": 320.0, "table_collation": "utf8mb4_general_ci", "table_comment": ""},
               {"table_name": "wp_options", "engine": "InnoDB", "table_rows": 900,
                "kb": 240.0, "table_collation": "utf8mb4_general_ci", "table_comment": "配置"}],
    "deny": False,
}


def load():
    try:
        with open(STATE, encoding="utf-8") as fh:
            data = json.load(fh)
        for k, v in DEFAULT.items():
            data.setdefault(k, v)
        return data
    except (OSError, ValueError):
        return json.loads(json.dumps(DEFAULT))


def save(data):
    with open(STATE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)


def out(cols, rows):
    esc = lambda v: str(v).replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n")
    sys.stdout.write("\t".join(cols) + "\n")
    for row in rows:
        sys.stdout.write("\t".join(esc(c) for c in row) + "\n")


def die(msg):
    sys.stderr.write("ERROR 1045 (28000) at line 1: %s\n" % msg)
    sys.exit(1)


def args():
    opts = {"db": None, "result": None, "sql": None}
    for arg in sys.argv[1:]:
        if arg.startswith("--defaults-extra-file="):
            path = arg.split("=", 1)[1]
            if not os.path.isfile(path):
                die("找不到配置文件 " + path)
            mode = os.stat(path).st_mode & 0o777
            if mode != 0o600:
                die("配置文件权限太宽：%o" % mode)
            opts["cnf"] = path
        elif arg.startswith("--result-file="):
            opts["result"] = arg.split("=", 1)[1]
        elif arg in ("-D", "--database"):
            opts["want_db"] = True
        elif opts.get("want_db"):
            opts["db"] = arg
            opts["want_db"] = False
        elif arg == "-e":
            opts["want_sql"] = True
        elif opts.get("want_sql"):
            opts["sql"] = arg
            opts["want_sql"] = False
    return opts


def main():
    opts = args()
    if "cnf" not in opts:
        die("缺少 --defaults-extra-file")
    data = load()
    if data.get("deny"):
        die("Access denied for user")
    sql = opts["sql"]
    if sql is None:
        raw = sys.stdin.buffer.read()
        if raw[:2] == b"\x1f\x8b":
            import gzip
            raw = gzip.decompress(raw)
        sql = raw.decode("utf-8", "replace")
    if opts["result"]:                                    # mysqldump 分支
        with open(opts["result"], "w", encoding="utf-8") as fh:
            fh.write("-- mock dump of %s\nCREATE TABLE t (id int);\n" % (opts["db"] or "all"))
        sys.exit(0)

    sql = sql.strip()
    if not sql:
        sys.exit(0)

    low = sql.lower()

    if "version()" in low and "current_user()" in low:
        out(["VERSION()", "CURRENT_USER()"], [[data["version"], data["user"]]])
        return
    if low.startswith("select version()"):
        out(["VERSION()"], [[data["version"]]])
        return
    if "show global status like" in low:
        key = re.search(r"like '([^']+)'", sql, re.I).group(1)
        val = {"Threads_connected": 3, "Uptime": 86400}.get(key, 0)
        out(["Variable_name", "Value"], [[key, val]])
        return
    if "show variables like 'max_connections'" in low:
        out(["Variable_name", "Value"], [["max_connections", 151]])
        return
    if "information_schema.tables" in low and "group by" in low:
        rows = [[k, v["tables"], v["mb"], v["collation"]] for k, v in data["dbs"].items()]
        out(["db", "tables", "mb", "collation"], rows)
        return
    if "information_schema.tables" in low and "count(*)" in low:
        name = re.search(r"table_schema='([^']+)'", sql).group(1)
        if name not in data["dbs"]:
            die("Unknown database '%s'" % name)
        out(["COUNT(*)"], [[data["dbs"][name]["tables"]]])
        return
    if "information_schema.tables" in low:
        name = re.search(r"table_schema='([^']+)'", sql).group(1)
        if name not in data["dbs"]:
            die("Unknown database '%s'" % name)
        rows = [[t["table_name"], t["engine"], t["table_rows"], t["kb"],
                 t["table_collation"], t["table_comment"]] for t in data["tables"]]
        out(["table_name", "engine", "table_rows", "kb", "table_collation", "table_comment"], rows)
        return
    if "from mysql.user" in low:
        cols = ["user", "host", "plugin"] if "plugin" in low else ["user", "host", ""]
        out(cols, [[u["user"], u["host"], u["plugin"]] for u in data["users"]])
        return
    if low.startswith("create database"):
        name = re.search(r"`([^`]+)`", sql).group(1)
        data["dbs"].setdefault(name, {"tables": 0, "mb": 0, "collation": "utf8mb4_general_ci"})
        save(data)
        return
    if low.startswith("drop database"):
        name = re.search(r"`([^`]+)`", sql).group(1)
        if name not in data["dbs"]:
            die("Can't drop database '%s'; database doesn't exist" % name)
        data["dbs"].pop(name)
        save(data)
        return
    if low.startswith(("create user", "alter user")):
        name = re.search(r"'([^']+)'@'([^']+)'", sql)
        if not re.search(r"identified by '[^']+'", low):
            die("You have an error in your SQL syntax near IDENTIFIED")
        entry = {"user": name.group(1), "host": name.group(2), "plugin": "mysql_native_password"}
        if not any(u["user"] == entry["user"] and u["host"] == entry["host"] for u in data["users"]):
            data["users"].append(entry)
        save(data)
        return
    if low.startswith("grant"):
        if not re.search(r" on [^ ]+\.\* to ", low):
            die("GRANT 语法不对：" + sql[:60])
        return
    if low.startswith("drop user"):
        name = re.search(r"'([^']+)'@'([^']+)'", sql)
        data["users"] = [u for u in data["users"]
                         if not (u["user"] == name.group(1) and u["host"] == name.group(2))]
        save(data)
        return
    if low.startswith("flush privileges"):
        return
    if low.startswith("select"):
        if opts["db"] and opts["db"] not in data["dbs"]:
            die("Unknown database '%s'" % opts["db"])
        out(["n", "s"], [[1, "hello\tworld"], [2, "NULL"]])
        return
    if low.startswith(("insert", "update", "delete", "replace", "create table",
                      "alter table", "set ", "begin", "commit", "start transaction")):
        return
    die("mock 不支持的语句：" + sql[:80])


if __name__ == "__main__":
    main()
