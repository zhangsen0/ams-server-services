#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试用假 redis-cli：按命令回放固定响应，并把 argv 记账。

用法：mock-redis-cli.py -h HOST -p PORT --no-auth-warning <CMD...>
环境：MOCK_REDIS_ARGV（记账文件）、MOCK_REDIS_NOAUTH=1（模拟无密码认证失败）
"""
import json
import os
import sys

argv = sys.argv[1:]
if os.environ.get("MOCK_REDIS_ARGV"):
    with open(os.environ["MOCK_REDIS_ARGV"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(argv, ensure_ascii=False) + "\n")

# 剥掉连接参数
rest = []
skip = False
for token in argv:
    if skip:
        skip = False
        continue
    if token in ("-h", "-p", "-n", "-a", "--user"):
        skip = True
        continue
    if token.startswith("--"):
        continue
    rest.append(token)

if os.environ.get("MOCK_REDIS_NOAUTH") == "1" and rest and rest[0] not in ("PING",):
    sys.stderr.write("NOAUTH Authentication required.\n")
    sys.exit(1)

cmd = rest[0].upper() if rest else ""
args = rest[1:]

if cmd == "PING" and len(rest) > 1:
    print("PONG")
    print("# Server")
    print("redis_version:7.2.4")
    print("redis_mode:standalone")
    print("uptime_in_seconds:86400")
    print("connected_clients:3")
    print("used_memory:1048576")
    print("used_memory_human:1.00M")
    print("maxmemory:0")
    print("maxmemory_policy:noeviction")
    print("keyspace_hits:900")
    print("keyspace_misses:100")
    print("evicted_keys:0")
    print("rejected_connections:0")
    print("total_commands_processed:12345")
    print("expires:2")
    print("OK")
elif cmd == "PING":
    print("PONG")
elif cmd == "INFO":
    print("# Server")
    print("redis_version:7.2.4")
    print("redis_mode:standalone")
    print("uptime_in_seconds:86400")
    print("connected_clients:3")
    print("used_memory:1048576")
    print("used_memory_human:1.00M")
    print("maxmemory:0")
    print("maxmemory_policy:noeviction")
    print("keyspace_hits:900")
    print("keyspace_misses:100")
    print("evicted_keys:0")
    print("rejected_connections:0")
    print("total_commands_processed:12345")
    print("expires:2")
elif cmd == "DBSIZE":
    print("3")
elif cmd == "SCAN":
    print("17")
    print("user:1")
    print("user:2")
    print("cfg:app")
elif cmd == "TYPE":
    print(os.environ.get("MOCK_REDIS_TYPE", "string"))
elif cmd == "TTL":
    print("-1")
elif cmd == "GET":
    print("hello-redis")
elif cmd == "CONFIG" and args[:1] == ["GET"]:
    print(args[1] if len(args) > 1 else "?")
    print(os.environ.get("MOCK_REDIS_CFG_" + (args[1] if len(args) > 1 else "x").upper().replace("-", "_"), "0"))
elif cmd == "DEL":
    print("1")
elif cmd in ("SET", "SETEX", "CONFIG", "FLUSHDB", "REWRITE"):
    print("OK")
elif cmd == "HGETALL":
    print("f1"); print("v1"); print("f2"); print("v2")
elif cmd == "SLOWLOG":
    print("1")
    print("1700000000")
    print("12345")
    print("GET")
    print("user:1")
else:
    print("OK")
