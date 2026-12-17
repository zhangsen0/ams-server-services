#!/usr/bin/env bash
# 生成插件市场索引：market/index.json + market/plugins/<id>-<ver>.tar.gz
# 用法：bash tools/gen-market.sh
# 产物可直接托管（GitHub raw / 任意静态站），面板用 PLUGIN_INDEX_URLS 指向 index.json。
set -euo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 - "$SRC" <<'PY'
import gzip
import hashlib
import io
import json
import os
import sys
import tarfile

root = sys.argv[1]
src = os.path.join(root, "plugins")
out = os.path.join(root, "market")
pkgdir = os.path.join(out, "plugins")
os.makedirs(pkgdir, exist_ok=True)
for name in os.listdir(pkgdir):
    if name.endswith(".tar.gz"):
        os.remove(os.path.join(pkgdir, name))

VERSION = open(os.path.join(root, "VERSION"), encoding="utf-8").read().strip()
rows = []
for pid in sorted(os.listdir(src)):
    pdir = os.path.join(src, pid)
    mpath = os.path.join(pdir, "plugin.json")
    if pid.startswith("_") or pid.startswith(".") or not os.path.isfile(mpath):
        continue
    with open(mpath, encoding="utf-8") as fh:
        man = json.load(fh)
    if str(man.get("id")) != pid:
        raise SystemExit("id 与目录不一致：%s" % pid)
    version = str(man.get("version") or "1.0.0")

    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, compresslevel=9) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tf:
            for base, dirs, files in os.walk(pdir):
                dirs.sort()
                for name in sorted(files):
                    path = os.path.join(base, name)
                    rel = os.path.relpath(path, pdir)
                    info = tf.gettarinfo(path, arcname=os.path.join(pid, rel))
                    info.mtime = 0
                    info.uid = info.gid = 0
                    info.uname = info.gname = "root"
                    info.mode = 0o755 if (name.endswith((".sh", ".py")) or os.access(path, os.X_OK)) else 0o644
                    with open(path, "rb") as fh:
                        tf.addfile(info, fh)
    blob = buf.getvalue()
    fname = "%s-%s.tar.gz" % (pid, version)
    with open(os.path.join(pkgdir, fname), "wb") as fh:
        fh.write(blob)
    rows.append({
        "id": pid,
        "name": man.get("name") or pid,
        "version": version,
        "category": man.get("category") or "other",
        "description": man.get("description") or "",
        "capabilities": man.get("capabilities") or [],
        "requires": man.get("requires") or [],
        "conflicts": man.get("conflicts") or [],
        "arch": ["any"],
        "min_panel": "1.7.0",
        "url": "plugins/" + fname,
        "sha256": hashlib.sha256(blob).hexdigest(),
        "size": len(blob),
    })
    print("%-16s %8d  %s" % (pid, len(blob), rows[-1]["sha256"][:12]))

doc = {"schema": 1, "panel_min": "1.7.0", "count": len(rows), "plugins": rows}
with open(os.path.join(out, "index.json"), "w", encoding="utf-8") as fh:
    json.dump(doc, fh, ensure_ascii=False, indent=2)
    fh.write("\n")
print("共 %d 个插件 → market/index.json" % len(rows))
PY
