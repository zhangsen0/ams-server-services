#!/usr/bin/env bash
# 插件清单与脚本自检（不写系统目录、不联网）：
#   1) 21 个插件 manifest 合法、id 与目录一致、capabilities / install 命令齐全
#   2) run.sh / tick.py 语法检查
#   3) settings 表单键都有对应 P_<KEY> 环境变量
#   4) 每个插件 status 可执行且退出码 0
#   5) 每个非 apply 类插件 install 在 dry-run 下退出码 0
# 用法：bash tools/test-plugins.sh
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/prefix" "$TMP/conf/plugins" "$TMP/log"
cp -a "$SRC/plugins" "$TMP/prefix/plugins"
cp -a "$SRC/VERSION" "$TMP/prefix/VERSION"
export AMS_PREFIX="$TMP/prefix"
export AMS_CONF_DIR="$TMP/conf"
export AMS_LOG_DIR="$TMP/log"
export AMS_DRY_RUN=1

fail=0
bad() { echo "FAIL $*"; fail=1; }

mapfile -t IDS < <(cd "$SRC/plugins" && ls -d */ | sed 's:/$::' | grep -v '^_' | sort)
mans_all=" ${IDS[*]} "
WANT_PLUGINS=37   # 增删插件目录时同步改这里
[[ "${#IDS[@]}" -eq $WANT_PLUGINS ]] && echo "ok   插件数量 $WANT_PLUGINS" || bad "插件数量 ${#IDS[@]}（期望 $WANT_PLUGINS）"

for pid in "${IDS[@]}"; do
    man="$SRC/plugins/$pid/plugin.json"
    run="$SRC/plugins/$pid/run.sh"
    python3 - "$pid" "$man" <<'PY' || fail=1
import json, sys
pid, path = sys.argv[1], sys.argv[2]
m = json.load(open(path, encoding="utf-8"))
errs = []
if m.get("id") != pid:
    errs.append("id=%r" % m.get("id"))
if not m.get("name"):
    errs.append("缺 name")
if not m.get("description"):
    errs.append("缺 description")
if not (m.get("capabilities") or []):
    errs.append("缺 capabilities")
inst = m.get("install") or {}
if inst.get("kind") not in ("cmd", "apply", "easytier"):
    errs.append("install.kind=%r" % inst.get("kind"))
if inst.get("kind") == "cmd":
    cmds = inst.get("cmd") or []
    if not cmds or not cmds[0]:
        errs.append("缺 install.cmd")
    else:
        first = str(cmds[0][0])
        if "{{prefix}}/plugins/%s/" % pid not in first:
            errs.append("install.cmd 未指向本插件：%s" % first)
        keys = {f["key"] for f in (inst.get("form") or []) if f.get("key")}
        for tok in cmds[0][1:]:
            tok = str(tok)
            if not tok.startswith("P_"):
                continue
            env_key, _, ref = tok.partition("=")
            want = env_key[2:].lower()
            if want not in keys:
                errs.append("cmd 变量 %s 没有对应表单字段" % env_key)
            if "{{%s}}" % ref.strip("{}") not in tok:
                errs.append("cmd 变量格式异常：%s" % tok)
st = m.get("settings") or {}
if st:
    # kind=apply（节点类）：表单复用安装表单，保存后由面板跑一次 apply，不需要 env 文件
    if st.get("kind") == "apply":
        ref = st.get("form_ref") or ""
        if not ref and not st.get("form"):
            errs.append("settings.kind=apply 需要 form 或 form_ref")
        if ref and ref != "install" and ref not in mans_all:
            errs.append("settings.form_ref 指向不存在的插件：%s" % ref)
        if "form" in st and not st.get("form"):
            errs.append("settings.form 为空")
        st = {}
    elif not st.get("form"):
        errs.append("settings 缺 form")
    if st and not st.get("file"):
        errs.append("settings 缺 file")
    elif st:
        body = open(path.replace("plugin.json", "run.sh"), encoding="utf-8").read()
        for f in st["form"]:
            key = "P_" + str(f.get("key", "")).upper()
            if key not in body:
                errs.append("settings 字段 %s 未在 run.sh 出现" % key)
if errs:
    print("FAIL %s: %s" % (pid, "; ".join(errs)))
    sys.exit(1)
PY
    [[ -f "$run" ]] && { bash -n "$run" || bad "$pid/run.sh 语法"; }
    # local 只能出现在函数体内；顶层 case 分支用 local 会在运行时炸（ddns 1.0.0 踩过）
    if [[ -f "$run" ]]; then
        worse=$(python3 - "$run" <<'PYCHK'
import re, sys
depth = 0
bad = []
for i, line in enumerate(open(sys.argv[1], encoding="utf-8"), 1):
    st = line.strip()
    if st.startswith("local ") and depth == 0:
        bad.append(str(i))
    if st.startswith("#"):
        continue
    depth += line.count("{") - line.count("}")
    if depth < 0:
        depth = 0
print(",".join(bad))
PYCHK
)
        [[ -z "$worse" ]] || bad "$pid/run.sh 第 $worse 行在函数外使用 local"
    fi
    if [[ -f "$SRC/plugins/$pid/tick.py" ]]; then
        python3 -c "import sys;compile(open(sys.argv[1]).read(), sys.argv[1], 'exec')" \
            "$SRC/plugins/$pid/tick.py" || bad "$pid/tick.py 语法"
    fi
done
echo "ok   清单/脚本静态检查"

for pid in "${IDS[@]}"; do
    # file 的 trash_dir 依赖 root（必须在 root 之内），通用取值造不出合法组合，
    # 它的 install dry-run 由 tools/test-file-api.sh 单独断言。
    case "$pid" in nodes|argo|warp|easytier|file) continue ;; esac
    if ! timeout 20 bash "$SRC/plugins/$pid/run.sh" status >"$TMP/out" 2>&1; then
        bad "$pid status 退出码非 0：$(tail -2 "$TMP/out" | tr '\n' ' ')"
    fi
done
echo "ok   每个插件 status 可执行"

# 带参数的 install dry-run（按表单默认值生成 P_KEY=VALUE）
for pid in "${IDS[@]}"; do
    # file 的 trash_dir 依赖 root（必须在 root 之内），通用取值造不出合法组合，
    # 它的 install dry-run 由 tools/test-file-api.sh 单独断言。
    case "$pid" in nodes|argo|warp|easytier|file) continue ;; esac
    args=$(python3 - "$SRC/plugins/$pid/plugin.json" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
out = []
for f in (m.get("install") or {}).get("form") or []:
    key = f.get("key")
    if not key:
        continue
    if f.get("type") == "select":
        val = f.get("default") or (f.get("options") or [{"value": ""}])[0]["value"]
    elif f.get("type") == "number":
        val = f.get("default", 1)
    elif f.get("type") == "password":
        val = "dryrun-token"
    elif key in ("remote",):
        val = "root@127.0.0.1"
    elif key in ("src", "dst", "zone", "record", "domain"):
        val = "example.com"
    elif (f.get("pattern") or "").startswith("^/"):
        val = "/tmp/ams-dry"
    else:
        val = f.get("default") or "test"
    out.append("P_%s=%s" % (key.upper(), val))
print(" ".join(out))
PY
    )
    # shellcheck disable=SC2086
    if ! timeout 25 bash "$SRC/plugins/$pid/run.sh" install $args >"$TMP/out" 2>&1; then
        bad "$pid install(dry) 退出码非 0：$(tail -3 "$TMP/out" | tr '\n' ' ')"
    fi
done
echo "ok   全部插件 install dry-run 通过"

# ---- 运行库：env 读写（空格/引号保留，权限 600）
TMPENV="$TMP/libtest.env"
AMS_DRY_RUN=0 bash -c '. "$1"; env_save "$2" P_A "x y" P_B "it'"'"'s ok"; env_get "$2" P_A' \
    _ "$SRC/plugins/_shared/lib.sh" "$TMPENV" >"$TMP/lib.out" 2>&1 || bad "lib env_save 失败"
[[ "$(cat "$TMP/lib.out")" == "x y" ]] && echo "ok   插件 env 读写（空格保留）" || bad "env 读写：$(cat "$TMP/lib.out")"
[[ "$(AMS_DRY_RUN=0 bash -c '. "$1"; env_get "$2" P_B' _ "$SRC/plugins/_shared/lib.sh" "$TMPENV")" == "it's ok" ]] \
    && echo "ok   插件 env 单引号转义" || bad "env 单引号转义"
[[ "$(stat -c '%a' "$TMPENV")" == "600" ]] && echo "ok   插件 env 权限 600" || bad "env 权限 $(stat -c '%a' "$TMPENV")"

# kv_parse：面板传 P_<KEY>=值，脚本用 kv <key> 必须读到同一个值（大小写不敏感）
KVOUT=$(bash -c '. "$1"; kv_parse "P_TOKEN=a b&c" "P_Zone=zzz" "P_EVERY=7"; printf "%s|%s|%s" "$(kv token)" "$(kv zone)" "$(kv every 5)"'     _ "$SRC/plugins/_shared/lib.sh" 2>&1)
[[ "$KVOUT" == "a b&c|zzz|7" ]] && echo "ok   kv_parse 键值大小写 + 特殊字符" || bad "kv_parse：$KVOUT"

if (( fail )); then
    echo "---- 失败 ----"
    exit 1
fi
echo "全部通过"
