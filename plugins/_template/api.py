#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""插件后端骨架：业务函数只管返回 dict，协议/异常/超时由 _shared/api.py 处理。"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError  # noqa: E402

a = Ams("example")


def ep_status(_payload):
    return {"installed": bool(a.env_all()), "name": a.conf("P_NAME"), "mode": a.conf("P_MODE", "fast")}


def ep_save(payload):
    a.need_root()
    name = a.need_name(payload.get("name"), "名称")
    res = a.run([os.path.join(a.prefix, "plugins", "example", "run.sh"), "install",
                 "P_NAME=" + name, "P_MODE=" + str(payload.get("mode") or "fast")], timeout=30)
    if not res.ok:
        raise AmsError(res.first_line() or "保存失败")
    return {"ok": True, "output": res.out}


if __name__ == "__main__":
    a.main({"status": ep_status, "save": ep_save})
