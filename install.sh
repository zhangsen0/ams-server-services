#!/usr/bin/env bash
# ==================================================================
#  ams-server-services 安装器（小内存版）
#
#  目标：128M 内存起的 VPS / NAT 小鸡
#  组成：argosbx 原生内核（Xray + Sing-box）+ 轻量管理面板
#        + 可选 EasyTier 中继（core + etmgr 管理页）
#  不安装：宝塔面板、gost、watchdog、Docker、数据库
#
#  默认只安装管理面板；节点按需再装：
#  示例：
#    bash install.sh --yes                                   # 仅面板
#    bash install.sh --yes --protocols vlpt,hypt --panel-port 18080
#    bash install.sh --yes --all --panel-port 18080          # 面板 + 默认 5 节点
# ==================================================================
set -Eeuo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${AMS_PREFIX:-/opt/ams}"
CONF_DIR="/etc/ams"
PANEL_ENV="$CONF_DIR/panel.env"
TABLE="$SRC/lib/protocols.tsv"
VERSION="$(cat "$SRC/VERSION" 2>/dev/null || echo dev)"

# shellcheck source=lib/easytier-install.sh
. "$SRC/lib/easytier-install.sh"

G='\033[32m'; Y='\033[33m'; R='\033[31m'; N='\033[0m'
log()  { printf "${G}[安装]${N} %s\n" "$*"; }
warn() { printf "${Y}[注意]${N} %s\n" "$*" >&2; }
die()  { printf "${R}[失败]${N} %s\n" "$*" >&2; exit 1; }

usage() {
    cat <<'EOF'
用法：bash install.sh [选项]

  --yes                 非交互，使用默认值
  --protocols LIST      要部署的节点，逗号分隔（默认不装节点，仅面板）
  --all                 部署 protocols.tsv 中标记为默认的 5 个节点
  --ports LIST          端口列表，按 --protocols 顺序对应，逗号分隔
  --port KEY=PORT       单独指定某个协议端口（可重复）
  --panel / --no-panel  是否安装管理面板（默认安装）
  --panel-port PORT     面板端口（默认 18080）
  --panel-bind ADDR     面板监听地址（默认 0.0.0.0）
  --name PREFIX         节点名称前缀
  --uuid UUID           固定 UUID（默认生成）
  --argo KEY            启用 Argo 隧道（vmpt/vwpt/vxpt）
  --no-argo             关闭并清除已保存的 Argo 配置
  --argo-domain DOMAIN  固定 Argo 隧道域名
  --argo-token TOKEN    固定 Argo 隧道 Token
  --warp VALUE          WARP 出站组合，如 sx / s / x
  --no-warp             关闭并清除已保存的 WARP 配置
  --easytier            额外安装 EasyTier 中继（core + etmgr 管理页）
  --no-easytier         不安装 EasyTier 中继（默认）
  --et-port PORT        EasyTier 中继端口（默认 30168，TCP+UDP）
  --etmgr-port PORT     etmgr 管理页端口（默认 30291）
  --dry-run             只校验参数并打印摘要，不安装
  -h, --help            显示帮助

可选协议（key）：
EOF
    awk -F'\t' '$1 !~ /^#/ {printf "  %-6s %-32s 默认端口 %s%s\n", $1, $2, $5, ($6==1?"  [默认]":"")}' "$TABLE"
}

need_root() { [[ "$(id -u)" == "0" ]] || die "请用 root 执行。"; }

ensure_deps() {
    local missing=0
    for c in curl tar openssl python3; do
        command -v "$c" >/dev/null 2>&1 || missing=1
    done
    (( missing == 0 )) && return 0

    log "安装最小依赖（curl/openssl/python3）..."
    if command -v apt-get >/dev/null 2>&1; then
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -qq
        apt-get install -y -qq --no-install-recommends ca-certificates curl openssl tar gzip python3
    elif command -v apk >/dev/null 2>&1; then
        apk add --no-cache bash curl ca-certificates openssl tar python3
    elif command -v dnf >/dev/null 2>&1; then
        dnf install -y curl ca-certificates openssl tar gzip python3
    else
        die "无法识别的包管理器，请先安装 curl openssl python3"
    fi
}

check_arch() {
    case "$(uname -m)" in
        x86_64|amd64|aarch64|arm64) ;;
        *) die "Argosbx 仅支持 x86_64 / arm64，当前：$(uname -m)" ;;
    esac
}

check_memory() {
    local mb
    mb="$(awk '/MemTotal/{printf "%d", $2/1024}' /proc/meminfo 2>/dev/null || echo 0)"
    if (( mb > 0 && mb < 96 )); then
        warn "检测到内存仅 ${mb}MB，低于 96MB；默认 5 节点建议关闭 Argo/WARP。"
    elif (( mb > 0 )); then
        log "内存：${mb}MB"
    fi
}

port_free() {
    python3 - "$1" <<'PY'
import sys
port = int(sys.argv[1])
for path in ("/proc/net/tcp", "/proc/net/tcp6", "/proc/net/udp", "/proc/net/udp6"):
    try:
        with open(path, encoding="ascii") as f:
            next(f, None)
            for line in f:
                cols = line.split()
                if len(cols) > 3 and int(cols[1].split(":")[1], 16) == port:
                    state = cols[3]
                    if state in ("0A", "07"):  # LISTEN / UDP
                        sys.exit(1)
    except (FileNotFoundError, PermissionError, ValueError):
        pass
sys.exit(0)
PY
}

table_keys() { awk -F'\t' '$1 !~ /^#/ {print $1}' "$TABLE"; }
default_protocols() { awk -F'\t' '$6==1 {printf "%s ", $1}' "$TABLE"; }
label_of() { awk -F'\t' -v k="$1" '$1==k {print $2}' "$TABLE"; }
default_port_of() { awk -F'\t' -v k="$1" '$1==k {print $5}' "$TABLE"; }
key_exists() { [[ -n "$(awk -F'\t' -v k="$1" '$1==k {print $1}' "$TABLE")" ]]; }

valid_port() { [[ "$1" =~ ^[0-9]+$ ]] && (( $1 >= 1 && $1 <= 65535 )); }

# ---------- 参数 ----------
INTERACTIVE=0
[[ -t 0 && "${AMS_YES:-0}" != "1" ]] && INTERACTIVE=1
PROTOCOLS=""
PORT_LIST=""
declare -A PORT_MAP=()
PANEL=1
PANEL_PORT="${AMS_PANEL_PORT:-18080}"
PANEL_BIND="${AMS_PANEL_BIND:-0.0.0.0}"
EASYTIER=0
ET_EXPLICIT=0
ET_PORT="${ET_PORT:-30168}"
ETMGR_PORT="${ETMGR_PORT:-30291}"
ET_RPC_PORT="${ET_RPC_PORT:-15888}"
ET_VERSION="${ET_VERSION:-}"
NAME_PREFIX=""
UUID_ARG=""
ARGO_KEY=""
ARGO_DOMAIN=""
ARGO_TOKEN=""
WARP_VAL=""
YES=0
DRY=0
NO_ARGO=0
NO_WARP=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --yes|-y) YES=1; INTERACTIVE=0; shift ;;
        --protocols) PROTOCOLS="${2:-}"; shift 2 ;;
        --all) PROTOCOLS="$(default_protocols)"; shift ;;
        --ports) PORT_LIST="${2:-}"; shift 2 ;;
        --port)
            [[ "${2:-}" == *=* ]] || die "--port 需要 key=端口"
            PORT_MAP["${2%%=*}"]="${2#*=}"; shift 2 ;;
        --panel) PANEL=1; shift ;;
        --no-panel) PANEL=0; shift ;;
        --panel-port) PANEL_PORT="${2:-}"; shift 2 ;;
        --panel-bind) PANEL_BIND="${2:-}"; shift 2 ;;
        --name) NAME_PREFIX="${2:-}"; shift 2 ;;
        --uuid) UUID_ARG="${2:-}"; shift 2 ;;
        --argo) ARGO_KEY="${2:-}"; shift 2 ;;
        --no-argo) NO_ARGO=1; shift ;;
        --argo-domain) ARGO_DOMAIN="${2:-}"; shift 2 ;;
        --argo-token) ARGO_TOKEN="${2:-}"; shift 2 ;;
        --warp) WARP_VAL="${2:-}"; shift 2 ;;
        --no-warp) NO_WARP=1; shift ;;
        --easytier) EASYTIER=1; ET_EXPLICIT=1; shift ;;
        --no-easytier) EASYTIER=0; ET_EXPLICIT=1; shift ;;
        --et-port) ET_PORT="${2:-}"; ET_EXPLICIT=1; shift 2 ;;
        --etmgr-port) ETMGR_PORT="${2:-}"; ET_EXPLICIT=1; shift 2 ;;
        --dry-run) DRY=1; INTERACTIVE=0; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "未知参数：$1" ;;
    esac
done

# 已有配置时沿用节点、端口、UUID、Argo/WARP（除非命令行显式覆盖）
CONF_FILE="${AMS_NODES_CONF:-/etc/ams/nodes.env}"
if [[ -f "$CONF_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    . "$CONF_FILE"
    set +a
    PROTOCOLS="${PROTOCOLS:-${AMS_PROTOCOLS:-}}"
    if [[ -z "$PORT_LIST" && ${#PORT_MAP[@]} -eq 0 ]]; then
        for item in ${AMS_PORTS:-}; do
            [[ "$item" == *=* ]] && PORT_MAP["${item%%=*}"]="${item#*=}"
        done
    fi
    NAME_PREFIX="${NAME_PREFIX:-${AMS_NAME:-}}"
    UUID_ARG="${UUID_ARG:-${AMS_UUID:-}}"
    ARGO_KEY="${ARGO_KEY:-${AMS_ARGO:-}}"
    ARGO_DOMAIN="${ARGO_DOMAIN:-${AMS_ARGO_DOMAIN:-}}"
    ARGO_TOKEN="${ARGO_TOKEN:-${AMS_ARGO_TOKEN:-}}"
    WARP_VAL="${WARP_VAL:-${AMS_WARP:-}}"
fi
(( NO_ARGO )) && { ARGO_KEY=""; ARGO_DOMAIN=""; ARGO_TOKEN=""; }
(( NO_WARP )) && WARP_VAL=""

# 已装过 EasyTier 时默认沿用（除非命令行显式 --easytier/--no-easytier）
ET_ENV="$CONF_DIR/easytier.env"
if [[ -f "$ET_ENV" ]]; then
    if (( ET_EXPLICIT == 0 )); then
        EASYTIER=1
        ET_PORT="$(awk -F= '$1=="ET_PORT"{print $2}' "$ET_ENV" | tr -d "\"'" || true)"
        ETMGR_PORT="$(awk -F= '$1=="ETMGR_PORT"{print $2}' "$ET_ENV" | tr -d "\"'" || true)"
        ET_RPC_PORT="$(awk -F= '$1=="ET_RPC_PORT"{print $2}' "$ET_ENV" | tr -d "\"'" || true)"
        ET_PORT="${ET_PORT:-30168}"; ETMGR_PORT="${ETMGR_PORT:-30291}"; ET_RPC_PORT="${ET_RPC_PORT:-15888}"
    fi
fi

need_root
check_arch
check_memory
if (( DRY )); then
    for c in curl openssl python3; do
        command -v "$c" >/dev/null 2>&1 || die "dry-run 需要 $c，请先安装"
    done
else
    ensure_deps
fi

# ---------- 交互选择 ----------
declare -a ALL_KEYS=()
mapfile -t ALL_KEYS < <(table_keys)

if (( INTERACTIVE )); then
    echo
    echo "可部署节点："
    i=1
    for k in "${ALL_KEYS[@]}"; do
        mark=""
        [[ "$(awk -F'\t' -v k="$k" '$1==k {print $6}' "$TABLE")" == "1" ]] && mark="（推荐）"
        printf '  %2d) %-32s 端口 %s%s\n' "$i" "$(label_of "$k")" "$(default_port_of "$k")" "$mark"
        i=$((i+1))
    done
    echo
    read -r -p "选择节点编号（逗号分隔，回车=不装节点，仅面板）：" sel || true
    if [[ -n "${sel// /}" ]]; then
        PROTOCOLS=""
        IFS=', ' read -r -a picks <<<"$sel"
        for p in "${picks[@]}"; do
            if [[ "$p" =~ ^[0-9]+$ ]] && (( p >= 1 && p <= ${#ALL_KEYS[@]} )); then
                PROTOCOLS+="${ALL_KEYS[$((p-1))]} "
            elif key_exists "$p"; then
                PROTOCOLS+="$p "
            else
                die "无效选择：$p"
            fi
        done
    fi

    read -r -p "安装管理面板？[Y/n]：" yn || true
    [[ "$yn" =~ ^[Nn] ]] && PANEL=0
    if (( PANEL )); then
        read -r -p "面板端口（回车=${PANEL_PORT}）：" pp || true
        PANEL_PORT="${pp:-$PANEL_PORT}"
    fi

    if [[ -n "${PROTOCOLS// /}" ]]; then
        read -r -p "启用 Argo 隧道？[y/N]：" yn || true
        if [[ "$yn" =~ ^[Yy] ]]; then
            for k in $PROTOCOLS; do
                case "$k" in vmpt|vwpt|vxpt) ARGO_KEY="$k"; break ;; esac
            done
            [[ -n "$ARGO_KEY" ]] || die "Argo 需要先选择 vmpt / vwpt / vxpt 之一"
            read -r -p "固定隧道域名（留空=临时隧道）：" ARGO_DOMAIN || true
            if [[ -n "$ARGO_DOMAIN" ]]; then
                read -r -p "固定隧道 Token：" ARGO_TOKEN || true
            fi
        else
            ARGO_KEY=""; ARGO_DOMAIN=""; ARGO_TOKEN=""
        fi
    fi

    read -r -p "启用 WARP 出站？[y/N]：" yn || true
    if [[ "$yn" =~ ^[Yy] ]]; then
        WARP_VAL="sx"
    else
        WARP_VAL=""
    fi

    echo
    echo "EasyTier 中继（可选，额外占用 50–80MB，128M 机器不建议与节点同机）"
    read -r -p "安装 EasyTier 中继 + etmgr 管理页？[y/N]：" yn || true
    if [[ "$yn" =~ ^[Yy] ]]; then
        EASYTIER=1
        read -r -p "  中继端口（回车=${ET_PORT}，TCP+UDP）：" v || true
        ET_PORT="${v:-$ET_PORT}"
        read -r -p "  etmgr 管理页端口（回车=${ETMGR_PORT}）：" v || true
        ETMGR_PORT="${v:-$ETMGR_PORT}"
    else
        EASYTIER=0
    fi
fi

PROTOCOLS="${PROTOCOLS:-}"
PROTOCOLS="${PROTOCOLS//,/ }"
PROTOCOLS="$(echo "$PROTOCOLS" | xargs)"
if [[ -z "$PROTOCOLS" ]] && (( PANEL == 0 )); then
    die "没有选择节点，也没有安装面板：至少安装其中一个"
fi

# 端口：--ports 按选择顺序分配；--port 优先；其余用默认
declare -a SEL_KEYS=()
for k in $PROTOCOLS; do
    key_exists "$k" || die "未知协议：$k"
    [[ " ${SEL_KEYS[*]} " == *" $k "* ]] || SEL_KEYS+=("$k")
done

if [[ -n "$PORT_LIST" ]]; then
    IFS=', ' read -r -a plist <<<"$PORT_LIST"
    (( ${#plist[@]} == ${#SEL_KEYS[@]} )) || die "--ports 数量（${#plist[@]}）与节点数量（${#SEL_KEYS[@]}）不一致"
    for i in "${!SEL_KEYS[@]}"; do PORT_MAP["${SEL_KEYS[$i]}"]="${plist[$i]}"; done
fi

declare -A FINAL_PORT=()
if (( INTERACTIVE )); then
    echo
    echo "端口配置（直接回车用默认值）："
    for k in "${SEL_KEYS[@]}"; do
        def="${PORT_MAP[$k]:-$(default_port_of "$k")}"
        while :; do
            read -r -p "  $(label_of "$k") [$k] 端口（默认 $def）：" p || true
            p="${p:-$def}"
            if ! valid_port "$p"; then echo "    端口无效"; continue; fi
            dup=""
            for kk in "${!FINAL_PORT[@]}"; do [[ "${FINAL_PORT[$kk]}" == "$p" ]] && dup="$kk"; done
            [[ -n "$dup" ]] && { echo "    已被 $dup 占用"; continue; }
            FINAL_PORT["$k"]="$p"; break
        done
    done
else
    declare -A used=()
    for k in "${SEL_KEYS[@]}"; do
        p="${PORT_MAP[$k]:-$(default_port_of "$k")}"
        valid_port "$p" || die "协议 $k 端口无效：$p"
        [[ -n "${used[$p]:-}" ]] && die "端口 $p 重复（${used[$p]} 与 $k）"
        used[$p]="$k"
        FINAL_PORT["$k"]="$p"
    done
fi

# 占用检查（只提示，不阻断：可能是本机旧进程，apply 前会清理）
for k in "${SEL_KEYS[@]}"; do
    port_free "${FINAL_PORT[$k]}" || warn "端口 ${FINAL_PORT[$k]} 当前被占用（$k）"
done

if [[ -z "$UUID_ARG" ]]; then
    if [[ -s "${HOME}/agsbx/uuid" ]]; then
        UUID_ARG="$(cat "${HOME}/agsbx/uuid")"
    else
        UUID_ARG="$(python3 -c 'import uuid;print(uuid.uuid4())')"
    fi
fi
[[ "$UUID_ARG" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] \
    || die "UUID 格式不正确（需要 8-4-4-4-12 的十六进制）"

if [[ -n "$ARGO_KEY" ]]; then
    if [[ " ${SEL_KEYS[*]} " != *" $ARGO_KEY "* ]]; then
        warn "已保存的 Argo 协议 $ARGO_KEY 不在本次选择中，自动关闭 Argo"
        ARGO_KEY=""; ARGO_DOMAIN=""; ARGO_TOKEN=""
    fi
fi
if [[ -n "$ARGO_KEY" ]]; then
    if [[ -n "$ARGO_DOMAIN" || -n "$ARGO_TOKEN" ]]; then
        [[ -n "$ARGO_DOMAIN" && -n "$ARGO_TOKEN" ]] || die "固定 Argo 隧道需要域名和 Token"
    fi
fi

# 面板端口必须与节点端口区分，且先于任何写入校验
if (( PANEL )); then
    valid_port "$PANEL_PORT" || die "面板端口无效：$PANEL_PORT"
    for k in "${SEL_KEYS[@]}"; do
        [[ "${FINAL_PORT[$k]}" == "$PANEL_PORT" ]] && die "面板端口与 $k 节点端口重复：$PANEL_PORT"
    done
fi

# EasyTier 端口同样可改，但不能与已有端口撞
if (( EASYTIER )); then
    valid_port "$ET_PORT" || die "中继端口无效：$ET_PORT"
    valid_port "$ETMGR_PORT" || die "etmgr 端口无效：$ETMGR_PORT"
    [[ "$ET_PORT" == "$ETMGR_PORT" ]] && die "中继端口与 etmgr 端口不能相同：$ET_PORT"
    for k in "${SEL_KEYS[@]}"; do
        [[ "${FINAL_PORT[$k]}" == "$ET_PORT" ]] && die "中继端口与 $k 节点端口重复：$ET_PORT"
        [[ "${FINAL_PORT[$k]}" == "$ETMGR_PORT" ]] && die "etmgr 端口与 $k 节点端口重复：$ETMGR_PORT"
    done
    (( PANEL )) && { [[ "$PANEL_PORT" == "$ET_PORT" || "$PANEL_PORT" == "$ETMGR_PORT" ]] && die "面板端口与 EasyTier 端口重复"; }
fi

# 摘要
echo
echo "================ 安装摘要 ================"
if (( ${#SEL_KEYS[@]} == 0 )); then
    echo "  节点: 不安装（仅面板）"
else
    for k in "${SEL_KEYS[@]}"; do printf '  %-32s %s\n' "$(label_of "$k")" "${FINAL_PORT[$k]}"; done
fi
echo "  管理面板: $([[ $PANEL == 1 ]] && echo "端口 $PANEL_PORT" || echo 不安装)"
echo "  Argo 隧道: ${ARGO_KEY:-关闭}"
echo "  WARP 出站: ${WARP_VAL:-关闭}"
echo "  EasyTier 中继: $([[ $EASYTIER == 1 ]] && echo "端口 $ET_PORT（TCP+UDP），etmgr $ETMGR_PORT" || echo 不安装)"
(( ${#SEL_KEYS[@]} )) && echo "  UUID: $UUID_ARG"
echo "========================================="
if (( INTERACTIVE )); then
    read -r -p "确认安装？[Y/n]：" ok || true
    [[ "$ok" =~ ^[Nn] ]] && { echo "已取消"; exit 0; }
fi

# ---------- 铺设文件 ----------
if (( DRY )); then
    log "dry-run：参数校验通过，未写入任何文件"
    exit 0
fi

log "安装到 $PREFIX"
install -d -m 0755 "$PREFIX" "$PREFIX/bin" "$PREFIX/lib" "$PREFIX/panel" "$PREFIX/systemd" "$PREFIX/vendor/argosbx"
install -m 0755 "$SRC/bin/ams" "$PREFIX/bin/ams"
install -m 0644 "$SRC/lib/protocols.tsv" "$PREFIX/lib/protocols.tsv"
install -m 0644 "$SRC/panel/panel.py" "$PREFIX/panel/panel.py"
install -m 0644 "$SRC"/systemd/*.service "$PREFIX/systemd/"
install -m 0644 "$SRC/VERSION" "$PREFIX/VERSION"
install -m 0644 "$SRC/vendor/argosbx/argosbx.sh" "$PREFIX/vendor/argosbx/argosbx.sh"
install -m 0644 "$SRC/vendor/argosbx/LICENSE" "$PREFIX/vendor/argosbx/LICENSE"
ln -sfn "$PREFIX/bin/ams" /usr/local/bin/ams

# ---------- EasyTier 中继（可选） ----------
(( EASYTIER )) && install_easytier

# ---------- 部署节点（默认不装，仅面板） ----------
if [[ -n "$PROTOCOLS" ]]; then
    APPLY=(apply --protocols "$PROTOCOLS" --uuid "$UUID_ARG")
    for k in "${SEL_KEYS[@]}"; do APPLY+=(--port "$k=${FINAL_PORT[$k]}"); done
    [[ -n "$NAME_PREFIX" ]] && APPLY+=(--name "$NAME_PREFIX")
    [[ -n "$ARGO_KEY" ]] && APPLY+=(--argo "$ARGO_KEY")
    [[ -n "$ARGO_DOMAIN" ]] && APPLY+=(--argo-domain "$ARGO_DOMAIN" --argo-token "$ARGO_TOKEN")
    [[ -n "$WARP_VAL" ]] && APPLY+=(--warp "$WARP_VAL")

    "$PREFIX/bin/ams" "${APPLY[@]}"
else
    log "未选择节点：跳过 argosbx 部署，仅安装管理面板"
    log "之后可随时补装：ams apply --protocols vlpt,hypt"
fi

# ---------- 面板 ----------
if (( PANEL )); then
    port_free "$PANEL_PORT" || warn "面板端口 $PANEL_PORT 当前被占用"
    PANEL_PASS="${AMS_PANEL_PASS:-$(openssl rand -hex 8)}"
    SALT="$(openssl rand -hex 8)"
    PASS_HASH="sha256\$${SALT}\$$(printf '%s%s' "$SALT" "$PANEL_PASS" | sha256sum | awk '{print $1}')"
    SESSION_SECRET="$(openssl rand -hex 32)"
    SUB_TOKEN="$(openssl rand -hex 16)"
    PUBLIC_IP="$(curl -4 -fsS --max-time 6 https://api.ipify.org 2>/dev/null || hostname -I 2>/dev/null | awk '{print $1}')"
    if [[ "$PUBLIC_IP" == *:* && "$PUBLIC_IP" != \[* ]]; then
        PUBLIC_IP="[$PUBLIC_IP]"
    fi

    install -d -m 0700 "$CONF_DIR"
    umask 077
    cat >"$PANEL_ENV" <<EOF
PANEL_BIND=$PANEL_BIND
PANEL_PORT=$PANEL_PORT
PANEL_USER=admin
PANEL_PASS_HASH='$PASS_HASH'
SESSION_SECRET=$SESSION_SECRET
SUB_TOKEN=$SUB_TOKEN
AMS_HOME=${AGS_HOME:-${HOME}/agsbx}
AMS_CONF=${CONF_FILE:-/etc/ams/nodes.env}
AMS_BIN=$PREFIX/bin/ams
AMS_PUBLIC_HOST=$PUBLIC_IP
EOF
    chmod 600 "$PANEL_ENV"

    if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
        sed "s|/opt/ams|$PREFIX|g" "$SRC/systemd/ams-panel.service" >/etc/systemd/system/ams-panel.service
        chmod 0644 /etc/systemd/system/ams-panel.service
        systemctl daemon-reload
        systemctl enable ams-panel >/dev/null 2>&1 || true
        systemctl restart ams-panel
        sleep 1
        systemctl is-active --quiet ams-panel || warn "面板未启动，查看：journalctl -u ams-panel -n 30"
    else
        log "无 systemd，使用 nohup 启动面板"
        install -d -m 0755 /var/log/ams
        # 面板自己读 $PANEL_ENV；不 source，避免哈希里的 $ 被 shell 展开
        ( AMS_PANEL_ENV="$PANEL_ENV" setsid nohup python3 -S "$PREFIX/panel/panel.py" >>/var/log/ams/panel.log 2>&1 & echo $! >/run/ams-panel.pid )
    fi

    {
        echo "AMS 管理面板"
        echo "地址: http://${PUBLIC_IP}:${PANEL_PORT}/"
        echo "账号: admin"
        echo "密码: ${PANEL_PASS}"
        echo "订阅: http://${PUBLIC_IP}:${PANEL_PORT}/sub/${SUB_TOKEN}/clash.yaml"
        echo
        echo "生成时间: $(date '+%F %T')"
    } >/root/ams-panel.txt
    chmod 600 /root/ams-panel.txt
fi

# ---------- 收尾 ----------
echo
printf "${G}========== 安装完成 ==========${N}\n"
if [[ -n "$PROTOCOLS" ]]; then
    echo "节点入口："
    "$PREFIX/bin/ams" nodes || true
    echo
fi
if (( PANEL )); then
    echo "管理面板：http://${PUBLIC_IP:-<公网IP>}:${PANEL_PORT}/"
    echo "账号：admin"
    echo "密码：${PANEL_PASS}"
    echo "（已保存到 /root/ams-panel.txt，权限 600）"
    echo
fi
echo "常用命令：ams status | ams logs xr | ams start all | ams nodes"
echo
warn "如果服务商只放行固定端口，请先把上面用到的 TCP/UDP 端口在服务商面板放行。"
warn "128M 机器建议只保留 2-3 个协议；Argo/WARP 会增加 20-40MB 内存。"
