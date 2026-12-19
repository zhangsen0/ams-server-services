#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""测试用假 rclone：模拟 version/listremotes/lsf/copy/sync/move/about。

环境：
  MOCK_RCLONE_ARGV  记账文件（每次调用追加一行 JSON）
  MOCK_RCLONE_FAIL=1  让传输类命令失败
"""
import json
import os
import sys

argv = sys.argv[1:]
if os.environ.get("MOCK_RCLONE_ARGV"):
    with open(os.environ["MOCK_RCLONE_ARGV"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps(argv, ensure_ascii=False) + "\n")

rest = []
skip = False
for token in argv:
    if skip:
        skip = False
        continue
    if token in ("--config", "--max-depth", "--format", "--stats", "--transfers", "--checkers"):
        skip = True
        continue
    if token.startswith("--"):
        continue
    rest.append(token)

cmd = rest[0] if rest else ""

if cmd == "version":
    print("rclone v1.65.0")
    print("- os/version: linux")
elif cmd == "listremotes":
    print("mybucket:")
elif cmd == "lsf":
    if "--dirs-only" in argv:
        print("backup/")
        print("photos/")
    elif "--format" in argv:
        print("a.txt;1024;2026-01-01 00:00:00")
        print("b.tar.gz;10485760;2026-01-02 00:00:00")
    else:
        print("a.txt")
elif cmd in ("copy", "sync", "move"):
    if os.environ.get("MOCK_RCLONE_FAIL") == "1":
        sys.stderr.write("Failed to copy: connection reset by peer\n")
        sys.exit(1)
    print("Transferred:   2 / 2, 100%, 10 MiB, 1.0 MiB/s, ETA 0s")
elif cmd == "about":
    print("Total:   10G")
    print("Used:    1G")
else:
    print("OK")
