#!/usr/bin/env bash
# EasyTier 中继安装逻辑（由 install.sh source）
# 依赖调用方提供的变量：PREFIX CONF_DIR ET_ENV ET_PORT ETMGR_PORT ET_RPC_PORT
#                        ET_VERSION PANEL_PORT PUBLIC_IP SRC
#                        log warn die

et_write_conf() {
    python3 - "$1" "$ET_PORT" "$ETMGR_PORT" "$ET_RPC_PORT" "${PUBLIC_IP:-}" "$2" <<'PY'
import json, os, sys
home, port, mgr, rpc, pub = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]), sys.argv[5]
pw_sha = sys.argv[6] if len(sys.argv) > 6 else ""
conf_path = os.path.join(home, "etmgr.json")
conf = {}
if os.path.exists(conf_path):
    try:
        with open(conf_path, encoding="utf-8") as f:
            conf = json.load(f)
    except Exception:
        conf = {}
conf.setdefault("listen_host", "0.0.0.0")
conf["listen_port"] = mgr
conf.setdefault("auth", {})
conf["auth"]["username"] = "admin"
if pw_sha:
    conf["auth"]["password_sha256"] = pw_sha
    conf["auth"].pop("password", None)
conf.setdefault("node", {})
n = conf["node"]
n["hostname"] = n.get("hostname") or "ams-relay-01"
n["machine_id"] = n.get("machine_id") or "ams-relay-01"
n["port"] = port
n.setdefault("listen_tcp", True)
n.setdefault("listen_udp", True)
n.setdefault("network_name", "default")
n.setdefault("network_secret", "")
n.setdefault("relay_network_whitelist", "*")
n["rpc_portal"] = "127.0.0.1:%d" % rpc
n.setdefault("extra_args", [])
conf.setdefault("public_domain", "")
if pub:
    # 传入的是域名就记为对外域名，是 IP 就记为对外 IP（接入模板要用）
    if any(ch.isalpha() for ch in pub):
        if not conf.get("public_domain"):
            conf["public_domain"] = pub
    else:
        conf["public_ip"] = pub
tmp = conf_path + ".tmp"
with open(tmp, "w", encoding="utf-8") as f:
    json.dump(conf, f, indent=2, ensure_ascii=False)
os.replace(tmp, conf_path)
os.chmod(conf_path, 0o600)
PY
}

# 带鉴权的下载（私有 release 需要 token；token 来自 /etc/ams/sources.env 的 AMS_SOURCE_TOKEN）
et_curl() { # out url [max-time]
    local out="$1" url="$2" max="${3:-300}"
    declare -F load_sources >/dev/null 2>&1 && load_sources || true
    if declare -F gh_download >/dev/null 2>&1; then
        local rc=0
        gh_download "$url" "$out" || rc=$?
        case "$rc" in
            0) return 0 ;;
            2) : ;;
            *) return 1 ;;
        esac
    fi
    if [[ -n "${AMS_SOURCE_TOKEN:-}" ]] && [[ "$url" == https://github.com/* || "$url" == https://api.github.com/* ]]; then
        curl -fsSL --max-time "$max" -H "Authorization: Bearer ${AMS_SOURCE_TOKEN}" -o "$out" "$url"
    else
        curl -fsSL --max-time "$max" -o "$out" "$url"
    fi
}

et_fetch_binaries() {
    local ET_HOME="$1" TMP ASSET URL SRC SRC_KIND SRC_LOC ZIP NAME
    if [[ -x "$ET_HOME/bin/easytier-core" && -x "$ET_HOME/bin/easytier-cli" ]]; then
        log "复用已有 EasyTier 二进制：$ET_HOME/bin/easytier-core"
        return 0
    fi
    case "$(uname -m)" in
        x86_64|amd64)  ASSET=x86_64 ;;
        aarch64|arm64) ASSET=aarch64 ;;
        armv7l|armv7*) ASSET=armhf ;;
        armv6l|armv6*) ASSET=arm ;;
        *) die "EasyTier 无该架构预编译包：$(uname -m)；可用 --no-easytier，或自行放置二进制到 $ET_HOME/bin/" ;;
    esac

    # 内核源：upstream（默认，GitHub 官方）| offline（本地目录）| http(s)（自建/自定义源）
    SRC="${ET_SOURCE:-upstream}"
    case "$SRC" in
        self)    SRC="${AMS_SOURCE_SELF_BASE:-}" ;;
        custom)  SRC="${AMS_SOURCE_CUSTOM_BASE:-}" ;;
        offline) SRC="offline:${AMS_SOURCE_OFFLINE_DIR:-$PREFIX/vendor/bin}" ;;
    esac

    TMP="$(mktemp -d)"

    if [[ "$SRC" == offline:* ]]; then
        SRC_LOC="${SRC#offline:}"
        ZIP="$(find "$SRC_LOC" -maxdepth 1 -type f -name "easytier-linux-${ASSET}*.zip" 2>/dev/null | head -1)"
        if [[ -z "$ZIP" ]]; then
            rm -rf "$TMP"
            die "离线源缺少 easytier-linux-${ASSET}*.zip（目录 $SRC_LOC）"
        fi
        log "使用离线包：$ZIP"
        if [[ -f "$ZIP.sha256" ]]; then
            local want
            want="$(awk 'NR==1{print $1}' "$ZIP.sha256")"
            echo "$want  $ZIP" | sha256sum -c - >/dev/null 2>&1 \
                || { rm -rf "$TMP"; die "离线包 sha256 校验失败：$ZIP"; }
            log "离线包校验通过"
        fi
        cp -f "$ZIP" "$TMP/et.zip"

    elif [[ "$SRC" == http://* || "$SRC" == https://* ]]; then
        # 依次尝试稳定名与上游版本名，兼容「镜像整份上游资产」和「自建稳定名」两种自建源
        local names=() n ok=0
        names+=("easytier-linux-${ASSET}.zip")
        [[ -n "$ET_VERSION" ]] && names+=("easytier-linux-${ASSET}-${ET_VERSION}.zip")
        for n in "${names[@]}"; do
            URL="${SRC%/}/$n"
            if et_curl "$TMP/et.zip" "$URL" 300; then NAME="$n"; ok=1; break; fi
        done
        if (( ! ok )); then
            rm -rf "$TMP"
            die "从 $SRC 下载 EasyTier 包失败（试过：${names[*]}）"
        fi
        log "已下载 $NAME"
        if et_curl "$TMP/et.sha" "${URL}.sha256" 20 2>/dev/null; then
            echo "$(awk 'NR==1{print $1}' "$TMP/et.sha")  $TMP/et.zip" | sha256sum -c - >/dev/null 2>&1 \
                || { rm -rf "$TMP"; die "$NAME 的 sha256 校验失败"; }
            log "校验通过：$NAME"
        else
            warn "$NAME 未提供 .sha256，跳过校验"
        fi

    else
        if [[ -z "$ET_VERSION" ]]; then
            ET_VERSION="$(curl -fsSL --max-time 20 \
                https://api.github.com/repos/EasyTier/EasyTier/releases/latest \
                | python3 -c 'import json,sys;print(json.load(sys.stdin)["tag_name"])' 2>/dev/null || true)"
        fi
        [[ -n "$ET_VERSION" ]] || die "无法获取 EasyTier 版本，可用 --et-version vX.Y.Z 指定，或改用 --source offline"
        URL="https://github.com/EasyTier/EasyTier/releases/download/${ET_VERSION}/easytier-linux-${ASSET}-${ET_VERSION}.zip"
        log "下载 $URL"
        if ! curl -fL --max-time 300 -o "$TMP/et.zip" "$URL"; then
            rm -rf "$TMP"
            die "EasyTier 下载失败（国内网络可能需要代理）；可改用 --source offline 或 self/custom"
        fi
    fi

    python3 - "$TMP/et.zip" "$TMP" <<'UNZIP'
import sys, zipfile
zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])
UNZIP
    ZIP="$(find "$TMP" -type f -name easytier-core | head -1)"
    [[ -n "$ZIP" ]] || { rm -rf "$TMP"; die "压缩包内未找到 easytier-core"; }
    install -m 0755 "$ZIP" "$ET_HOME/bin/easytier-core"
    install -m 0755 "$(dirname "$ZIP")/easytier-cli" "$ET_HOME/bin/easytier-cli"
    rm -rf "$TMP"
    "$ET_HOME/bin/easytier-core" --version 2>/dev/null | head -1 || true
}

install_easytier() {
    local ET_HOME="$PREFIX/easytier"
    local ET_PASS ET_HASH

    log "安装 EasyTier 中继：端口 $ET_PORT/TCP+UDP，etmgr $ETMGR_PORT"
    install -d -m 0755 "$ET_HOME" "$ET_HOME/bin" "$ET_HOME/data" "$ET_HOME/logs"
    install -m 0755 "$SRC/extras/easytier/etctl"       "$ET_HOME/etctl"
    install -m 0755 "$SRC/extras/easytier/run-core.sh" "$ET_HOME/run-core.sh"
    install -m 0644 "$SRC/extras/easytier/etmgr.py"    "$ET_HOME/etmgr.py"
    ln -sfn "$ET_HOME/etctl" /usr/local/bin/etctl

    et_fetch_binaries "$ET_HOME"

    ET_PASS="${AMS_ETMGR_PASS:-$(openssl rand -hex 8)}"
    ET_HASH="$(printf 'etmgr:%s' "$ET_PASS" | sha256sum | awk '{print $1}')"

    install -d -m 0700 "$CONF_DIR"
    umask 077
    cat >"$ET_ENV" <<EOF
ET_HOME=$ET_HOME
ET_PORT=$ET_PORT
ETMGR_PORT=$ETMGR_PORT
ET_RPC_PORT=$ET_RPC_PORT
ETMGR_USER=admin
ETMGR_PASS_SHA256=$ET_HASH
AMS_PANEL_PORT=$PANEL_PORT
EOF
    chmod 600 "$ET_ENV"
    et_write_conf "$ET_HOME" "$ET_HASH"

    if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
        # etmgr 管理页由 ams 面板内置，不再单独起服务/占端口
        sed "s|/opt/ams|$PREFIX|g" "$SRC/systemd/et.service" >/etc/systemd/system/et.service
        chmod 0644 /etc/systemd/system/et.service
        rm -f /etc/systemd/system/etmgr.service
        systemctl daemon-reload
        systemctl enable et >/dev/null 2>&1 || true
        systemctl restart et
        sleep 2
        systemctl is-active --quiet et || warn "et 未启动，查看：journalctl -u et -n 30"
    else
        log "无 systemd，使用 nohup 运行 EasyTier"
        "$ET_HOME/etctl" start core || warn "EasyTier 启动失败"
    fi

    {
        echo
        echo "EasyTier 中继"
        echo "  中继端口: ${ET_PORT} (TCP+UDP)"
        echo "  管理入口: ams 面板 → EasyTier 页（etmgr 不再单独开端口）"
        echo "  客户端接入: etctl args，或面板 EasyTier 页「接入模板」"
    } >>/root/ams-panel.txt
}
