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
#    bash install.sh --auto --panel-port 26220 --public-host us-lax01.example.com
#        ↑ 全自动：自动装依赖、端口被占自动让位、启动后自检、失败直接给日志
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
# 私有 GitHub release 下载支持（自建源常见形态）
# shellcheck source=lib/gh_fetch.sh
[[ -f "$SRC/lib/gh_fetch.sh" ]] && . "$SRC/lib/gh_fetch.sh"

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
  --panel-user USER     面板账号（默认 admin）
  --panel-pass PASS     面板密码（默认随机生成 16 位十六进制）
  --public-host HOST    对外访问地址（NAT/端口映射机器填映射域名或公网 IP）
  --auto                全自动：等价 --yes，端口被占自动让位 + 启动自检
  --reapply             按 /etc/ams/nodes.env 的现有配置重建节点（默认重装不动节点）
  --source SRC          内核源：upstream|self|custom|offline，或 http(s) URL、绝对目录
  --offline             等价 --source offline（只用本机已放置的内核，不联网）
  --source-self URL     设置自建源地址（写入 /etc/ams/sources.env）
  --source-custom URL   设置自定义源地址
  --source-offline DIR  设置离线内核目录
  --source-token TOKEN  私有 release 下载令牌（可选；仅私有 github release 需要）
  --force               重装时重新生成密码与密钥（默认沿用已有凭据）
  --wait SECONDS        启动后等待面板就绪的秒数（默认 20，0=不等待）
  --deps-only           只安装依赖（curl/python3/openssl 等），不装面板与节点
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

# 内核源配置：写入 /etc/ams/sources.env（保留其它键）
# 把 /etc/ams/sources.env 读进当前进程环境（后续子进程 ams / EasyTier 下载要用）
sources_load() {
    local f="/etc/ams/sources.env"
    [[ -f "$f" ]] || return 0
    # shellcheck disable=SC1090
    set -a; . "$f"; set +a
}

sources_set() { # key value
    local key="$1" val="$2" f="/etc/ams/sources.env" tmp
    install -d -m 0700 /etc/ams
    [[ -f "$f" ]] || { : >"$f"; chmod 600 "$f"; }
    tmp="$(mktemp)"
    awk -F= -v k="$key" '$1 != k' "$f" >"$tmp" || true
    printf "%s='%s'\n" "$key" "${val//\'/}" >>"$tmp"
    install -m 600 "$tmp" "$f"
    rm -f "$tmp"
}

# 运行时需要的命令（缺一个就补对应包）
DEP_CMDS="curl tar gzip openssl python3 sha256sum install nohup hostname df free setsid pkill pgrep awk sed grep find"

deps_missing() {
    local c out=""
    for c in $DEP_CMDS; do
        command -v "$c" >/dev/null 2>&1 || out+="$c "
    done
    printf '%s' "${out% }"
}

# 命令 -> 包名（Debian/Alpine/RHEL 三套）
pkg_for() {
    case "$1" in
        curl|gzip|tar|find|sed|grep|bash) echo "$1" ;;
        sha256sum|install|nohup|df)     echo "coreutils" ;;
        hostname)                       echo "hostname" ;;
        free|pkill|pgrep)               echo "procps" ;;
        setsid)                         echo "util-linux" ;;
        awk)                            echo "gawk" ;;
        python3)                        echo "python3" ;;
        openssl)                        echo "openssl" ;;
    esac
}

ensure_deps() {
    local missing pkgs=() c p seen=" "
    missing="$(deps_missing)"
    [[ -z "$missing" ]] && return 0

    # ca-certificates 跟 curl 一起补，避免 curl 因缺根证书失败
    pkgs=(ca-certificates)
    for c in $missing; do
        p="$(pkg_for "$c")"
        [[ -z "$p" ]] && continue
        [[ "$seen" == *" $p "* ]] && continue
        seen+="$p "
        pkgs+=("$p")
    done

    log "缺少依赖：$missing"
    log "自动安装：${pkgs[*]}"

    if command -v apt-get >/dev/null 2>&1; then
        export DEBIAN_FRONTEND=noninteractive
        local i ok=0
        for i in 1 2 3; do
            apt-get update -qq -o DPkg::Lock::Timeout=120 && { ok=1; break; }
            warn "apt-get update 第 $i 次失败，3 秒后重试"
            sleep 3
        done
        (( ok )) || warn "apt-get update 未成功，直接尝试安装（可能命中本地缓存）"
        apt-get install -y -qq --no-install-recommends \
            -o DPkg::Lock::Timeout=120 -o Dpkg::Options::=--force-confold "${pkgs[@]}" \
            || { apt-get -f install -y -qq -o DPkg::Lock::Timeout=120 || true; }
    elif command -v apk >/dev/null 2>&1; then
        # Alpine 用 busybox 提供 coreutils/procps 的子集，缺什么补什么
        local apk_pkgs=(ca-certificates bash curl openssl tar)
        for c in $missing; do
            case "$c" in
                python3) apk_pkgs+=(python3) ;;
                setsid)  apk_pkgs+=(util-linux) ;;
                find)    apk_pkgs+=(findutils) ;;
                awk)     apk_pkgs+=(gawk) ;;
                hostname) apk_pkgs+=(bind-tools) ;;
            esac
        done
        apk add --no-cache "${apk_pkgs[@]}"
    elif command -v dnf >/dev/null 2>&1; then
        local dnf_pkgs=(ca-certificates curl openssl tar gzip python3 util-linux procps-ng)
        dnf install -y "${dnf_pkgs[@]}"
    elif command -v yum >/dev/null 2>&1; then
        yum install -y ca-certificates curl openssl tar gzip python3 util-linux procps-ng
    else
        die "无法识别包管理器；请手动安装：$missing"
    fi

    # 复验：依赖必须全部到位，否则给出可执行提示
    missing="$(deps_missing)"
    if [[ -n "$missing" ]]; then
        die "依赖仍缺失：$missing（可手动执行：apt-get install -y ${pkgs[*]}）"
    fi
    log "依赖就绪"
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

# 端口被占时顺延找一个空闲端口（--auto 用）；找不到返回失败
pick_free_port() {
    local p="$1" limit="${2:-50}" used="${3:-}" i
    for ((i = 0; i < limit; i++)); do
        (( p > 65535 )) && p=1024
        valid_port "$p" || return 1
        if [[ " $used " != *" $p "* ]] && port_free "$p"; then
            printf '%s' "$p"
            return 0
        fi
        p=$((p + 1))
    done
    return 1
}

# 对外访问地址：--public-host 优先，其次探测公网 IP，最后退回本机名
resolve_public_host() {
    local h="${PUBLIC_HOST_ARG:-}" u
    if [[ -z "$h" ]]; then
        for u in https://api.ipify.org https://ifconfig.me/ip https://ipinfo.io/ip; do
            h="$(curl -4 -fsS --max-time 5 "$u" 2>/dev/null | tr -d '[:space:]')" || h=""
            [[ -n "$h" ]] && break
        done
    fi
    [[ -z "$h" ]] && h="$(hostname -f 2>/dev/null || hostname 2>/dev/null || echo 127.0.0.1)"
    [[ "$h" == *:* && "$h" != \[* ]] && h="[$h]"
    printf '%s' "$h"
}

# 等面板就绪：2xx/3xx 视为成功
wait_panel() {
    local port="$1" secs="${2:-20}" i code
    (( secs > 0 )) || return 0
    for ((i = 0; i < secs; i++)); do
        code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:${port}/login" 2>/dev/null || true)"
        [[ "$code" =~ ^[23] ]] && return 0
        sleep 1
    done
    return 1
}

# ---------- 参数 ----------
INTERACTIVE=0
[[ -t 0 && "${AMS_YES:-0}" != "1" ]] && INTERACTIVE=1
PROTOCOLS=""
PORT_LIST=""
declare -A PORT_MAP=()
PANEL=1
PANEL_PORT="${AMS_PANEL_PORT:-18080}"
PANEL_BIND="${AMS_PANEL_BIND:-0.0.0.0}"
PANEL_USER_ARG=""
PANEL_PASS_ARG="${AMS_PANEL_PASS:-}"
PUBLIC_HOST_ARG="${AMS_PUBLIC_HOST:-}"
AUTO=0
FORCE=0
WAIT_SECS="${AMS_WAIT:-20}"
DEPS_ONLY=0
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
REAPPLY=0
DRY=0
KERNEL_SOURCE=""
SOURCE_SELF=""
SOURCE_CUSTOM=""
SOURCE_OFFLINE_DIR=""
SOURCE_TOKEN=""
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
        --panel-user) PANEL_USER_ARG="${2:-}"; shift 2 ;;
        --panel-pass) PANEL_PASS_ARG="${2:-}"; shift 2 ;;
        --public-host) PUBLIC_HOST_ARG="${2:-}"; shift 2 ;;
        --auto) AUTO=1; YES=1; INTERACTIVE=0; shift ;;
        --reapply) REAPPLY=1; shift ;;
        --source) KERNEL_SOURCE="${2:-}"; shift 2 ;;
        --offline) KERNEL_SOURCE=offline; shift ;;
        --source-self) SOURCE_SELF="${2:-}"; shift 2 ;;
        --source-custom) SOURCE_CUSTOM="${2:-}"; shift 2 ;;
        --source-offline) SOURCE_OFFLINE_DIR="${2:-}"; shift 2 ;;
        --source-token) SOURCE_TOKEN="${2:-}"; shift 2 ;;
        --force) FORCE=1; shift ;;
        --wait) WAIT_SECS="${2:-}"; shift 2 ;;
        --deps-only) DEPS_ONLY=1; YES=1; INTERACTIVE=0; shift ;;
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

# 已有配置时沿用凭据类参数（UUID/Argo/WARP），但**不自动重新部署节点**：
# 重装只更新程序与面板，避免把在线节点配置、端口重建一遍（端口被自身进程占用还会被自动顶到下一个）。
# 需要按旧配置重建时显式加 --reapply。
CONF_FILE="${AMS_NODES_CONF:-/etc/ams/nodes.env}"
if [[ -f "$CONF_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    . "$CONF_FILE"
    set +a
    EXIST_PROTOCOLS="${AMS_PROTOCOLS:-}"
    EXIST_PORTS="${AMS_PORTS:-}"
    if (( REAPPLY )) && [[ -z "$PROTOCOLS" ]]; then
        PROTOCOLS="$EXIST_PROTOCOLS"
        if [[ -z "$PORT_LIST" && ${#PORT_MAP[@]} -eq 0 ]]; then
            for item in ${EXIST_PORTS:-}; do
                [[ "$item" == *=* ]] && PORT_MAP["${item%%=*}"]="${item#*=}"
            done
        fi
        log "按 --reapply 使用现有节点配置重建：${PROTOCOLS:-无}"
    elif [[ -z "$PROTOCOLS" && -n "$EXIST_PROTOCOLS" ]]; then
        log "检测到已部署节点（${EXIST_PROTOCOLS}），本次不重建；需要重建请加 --reapply"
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
if (( DEPS_ONLY )); then
    log "依赖检查/安装完成（--deps-only）"
    exit 0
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

# 占用检查：默认只提示（可能是本机旧进程，apply 前会清理）；--auto 自动让位
for k in "${SEL_KEYS[@]}"; do
    port_free "${FINAL_PORT[$k]}" && continue
    if (( AUTO && REAPPLY == 0 )); then
        np="$(pick_free_port "$((FINAL_PORT[$k] + 1))" 50 "${FINAL_PORT[*]:-}")" \
            || die "端口 ${FINAL_PORT[$k]}（$k）被占用，且未找到可用替代端口"
        warn "端口 ${FINAL_PORT[$k]}（$k）被占用，自动改用 $np"
        FINAL_PORT["$k"]="$np"
    else
        warn "端口 ${FINAL_PORT[$k]} 当前被占用（$k）"
    fi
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
    if ! port_free "$PANEL_PORT"; then
        if [[ -f "$PANEL_ENV" ]] && grep -qx "PANEL_PORT=$PANEL_PORT" "$PANEL_ENV" 2>/dev/null; then
            warn "面板已在 $PANEL_PORT 运行，将原地重启（沿用原有配置）"
        elif (( AUTO )); then
            np="$(pick_free_port "$((PANEL_PORT + 1))" 100 "${FINAL_PORT[*]:-}")" \
                || die "面板端口 $PANEL_PORT 被占用，且未找到可用替代端口"
            warn "面板端口 $PANEL_PORT 被占用，自动改用 $np"
            PANEL_PORT="$np"
        else
            warn "面板端口 $PANEL_PORT 当前被占用"
        fi
    fi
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
echo "  内核源: ${KERNEL_SOURCE:-$( [[ -f /etc/ams/sources.env ]] && awk -F= '$1=="AMS_SOURCE_DEFAULT"{gsub(/[\047\"]/,"",$2);print $2}' /etc/ams/sources.env || echo upstream )}"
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

if [[ -n "$SOURCE_SELF$SOURCE_CUSTOM$SOURCE_OFFLINE_DIR$SOURCE_TOKEN" || -n "$KERNEL_SOURCE" ]]; then
    [[ -n "$SOURCE_SELF" ]] && sources_set AMS_SOURCE_SELF_BASE "$SOURCE_SELF"
    [[ -n "$SOURCE_CUSTOM" ]] && sources_set AMS_SOURCE_CUSTOM_BASE "$SOURCE_CUSTOM"
    [[ -n "$SOURCE_OFFLINE_DIR" ]] && sources_set AMS_SOURCE_OFFLINE_DIR "$SOURCE_OFFLINE_DIR"
    [[ -n "$SOURCE_TOKEN" ]] && sources_set AMS_SOURCE_TOKEN "$SOURCE_TOKEN"
    [[ -n "$KERNEL_SOURCE" ]] && sources_set AMS_SOURCE_DEFAULT "$KERNEL_SOURCE"
    log "内核源已写入 /etc/ams/sources.env"
fi

# 自定义源默认指向官方自建镜像（公开 release，可直接下载）；用户可用 --source-custom 覆盖
OFFICIAL_MIRROR="https://github.com/zhangsen0/ams-server-services/releases/download/bins-v1"
if [[ -z "$SOURCE_CUSTOM" ]] && ! grep -q '^AMS_SOURCE_CUSTOM_BASE=' /etc/ams/sources.env 2>/dev/null; then
    sources_set AMS_SOURCE_CUSTOM_BASE "$OFFICIAL_MIRROR"
    log "自定义源默认值：$OFFICIAL_MIRROR（公开 release，无需 Token）"
fi

log "安装到 $PREFIX"
install -d -m 0755 "$PREFIX" "$PREFIX/bin" "$PREFIX/lib" "$PREFIX/panel" "$PREFIX/systemd" "$PREFIX/vendor/argosbx"
install -m 0755 "$SRC/bin/ams" "$PREFIX/bin/ams"
install -m 0644 "$SRC/lib/protocols.tsv" "$PREFIX/lib/protocols.tsv"
install -m 0644 "$SRC/lib/easytier-install.sh" "$PREFIX/lib/easytier-install.sh"
install -m 0644 "$SRC/lib/binaries.tsv" "$PREFIX/lib/binaries.tsv"
install -m 0644 "$SRC/lib/gh_fetch.sh" "$PREFIX/lib/gh_fetch.sh"
install -m 0644 "$SRC/panel/panel.py" "$PREFIX/panel/panel.py"
install -m 0644 "$SRC"/systemd/*.service "$PREFIX/systemd/"
install -m 0644 "$SRC/VERSION" "$PREFIX/VERSION"
install -m 0644 "$SRC/vendor/argosbx/argosbx.sh" "$PREFIX/vendor/argosbx/argosbx.sh"
install -m 0644 "$SRC/vendor/argosbx/LICENSE" "$PREFIX/vendor/argosbx/LICENSE"
ln -sfn "$PREFIX/bin/ams" /usr/local/bin/ams

# ---------- 插件清单（面板据此生成菜单与操作，插件目录可增删） ----------
install -d -m 0755 "$PREFIX/plugins"
for pdir in "$SRC"/plugins/*/; do
    pid="$(basename "$pdir")"
    [[ -f "$pdir/plugin.json" ]] || continue
    install -d -m 0755 "$PREFIX/plugins/$pid"
    install -m 0644 "$pdir/plugin.json" "$PREFIX/plugins/$pid/plugin.json"
done

# EasyTier 管理组件常驻安装（面板里的 EasyTier 页签靠它工作；
# 真正的 easytier-core 二进制仍按需安装：面板按钮或 ams easytier-install）
install -d -m 0755 "$PREFIX/extras/easytier" "$PREFIX/easytier"
for f in etctl run-core.sh start.sh stop.sh status.sh; do
    install -m 0755 "$SRC/extras/easytier/$f" "$PREFIX/extras/easytier/$f"
    install -m 0755 "$SRC/extras/easytier/$f" "$PREFIX/easytier/$f"
done
install -m 0644 "$SRC/extras/easytier/etmgr.py" "$PREFIX/extras/easytier/etmgr.py"
install -m 0644 "$SRC/extras/easytier/etmgr.py" "$PREFIX/easytier/etmgr.py"

# ---------- EasyTier 中继（可选） ----------
if (( EASYTIER )); then
    sources_load
    [[ -n "$KERNEL_SOURCE" ]] && export ET_SOURCE="$KERNEL_SOURCE"
    install_easytier
fi

# ---------- 部署节点（默认不装，仅面板） ----------
if [[ -n "$PROTOCOLS" ]]; then
    APPLY=(apply --protocols "$PROTOCOLS" --uuid "$UUID_ARG")
    [[ -n "$KERNEL_SOURCE" ]] && APPLY+=(--source "$KERNEL_SOURCE")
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
PANEL_FAIL=0
if (( PANEL )); then
    # 重装默认沿用已有凭据，避免把在用的登录态和订阅链接改掉
    PASS_HASH=""; SESSION_SECRET=""; SUB_TOKEN=""; PANEL_PASS="${PANEL_PASS_ARG}"
    if [[ -f "$PANEL_ENV" ]] && (( FORCE == 0 )); then
        PASS_HASH="$(awk -F= '$1=="PANEL_PASS_HASH"{sub(/^PANEL_PASS_HASH=/,"");print;exit}' "$PANEL_ENV" | tr -d "\"'")"
        SESSION_SECRET="$(awk -F= '$1=="SESSION_SECRET"{sub(/^SESSION_SECRET=/,"");print;exit}' "$PANEL_ENV" | tr -d "\"'")"
        SUB_TOKEN="$(awk -F= '$1=="SUB_TOKEN"{sub(/^SUB_TOKEN=/,"");print;exit}' "$PANEL_ENV" | tr -d "\"'")"
        [[ -z "$PANEL_USER_ARG" ]] && PANEL_USER_ARG="$(awk -F= '$1=="PANEL_USER"{print $2;exit}' "$PANEL_ENV" | tr -d "\"'")"
        if [[ -n "$PASS_HASH" ]]; then
            log "检测到已安装配置：沿用原密码/会话密钥（重置用 --force 或 --panel-pass）"
        fi
    fi

    PANEL_USER="${PANEL_USER_ARG:-admin}"
    if [[ -z "$PANEL_PASS" ]]; then
        if [[ -n "$PASS_HASH" ]]; then
            PANEL_PASS=""   # 只有哈希，无法回显明文
        else
            PANEL_PASS="$(openssl rand -hex 8)"
        fi
    fi
    if [[ -z "$PASS_HASH" || -n "$PANEL_PASS" ]]; then
        SALT="$(openssl rand -hex 8)"
        PASS_HASH="sha256\$${SALT}\$$(printf '%s%s' "$SALT" "$PANEL_PASS" | sha256sum | awk '{print $1}')"
    fi
    [[ -n "$SESSION_SECRET" ]] || SESSION_SECRET="$(openssl rand -hex 32)"
    [[ -n "$SUB_TOKEN" ]] || SUB_TOKEN="$(openssl rand -hex 16)"
    PUBLIC_IP="$(resolve_public_host)"

    install -d -m 0700 "$CONF_DIR"
    umask 077
    cat >"$PANEL_ENV" <<EOF
PANEL_BIND=$PANEL_BIND
PANEL_PORT=$PANEL_PORT
PANEL_USER=$PANEL_USER
PANEL_PASS_HASH='$PASS_HASH'
SESSION_SECRET=$SESSION_SECRET
SUB_TOKEN=$SUB_TOKEN
AMS_HOME=${AGS_HOME:-${HOME}/agsbx}
AMS_CONF=${CONF_FILE:-/etc/ams/nodes.env}
AMS_BIN=$PREFIX/bin/ams
AMS_PUBLIC_HOST=$PUBLIC_IP
ET_HOME=$PREFIX/easytier
ET_ENV=$CONF_DIR/easytier.env
EOF
    chmod 600 "$PANEL_ENV"

    if command -v systemctl >/dev/null 2>&1 && [[ -d /run/systemd/system ]]; then
        sed "s|/opt/ams|$PREFIX|g" "$SRC/systemd/ams-panel.service" >/etc/systemd/system/ams-panel.service
        chmod 0644 /etc/systemd/system/ams-panel.service
        systemctl daemon-reload
        systemctl enable ams-panel >/dev/null 2>&1 || true
        systemctl restart ams-panel
        wait_panel "$PANEL_PORT" "$WAIT_SECS" || {
            PANEL_FAIL=1
            warn "面板未就绪，查看：journalctl -u ams-panel -n 40"
        }
    else
        log "无 systemd，使用 nohup 启动面板"
        install -d -m 0755 /var/log/ams
        # 先停旧进程，避免端口占用/双实例
        pkill -f "$PREFIX/panel/panel.py" 2>/dev/null || true
        for _ in 1 2 3 4 5; do
            pgrep -f "$PREFIX/panel/panel.py" >/dev/null 2>&1 || break
            sleep 1
        done
        # 面板自己读 $PANEL_ENV；不 source，避免哈希里的 $ 被 shell 展开
        ( AMS_PANEL_ENV="$PANEL_ENV" setsid nohup python3 -S "$PREFIX/panel/panel.py" >>/var/log/ams/panel.log 2>&1 & echo $! >/run/ams-panel.pid )
        if ! wait_panel "$PANEL_PORT" "$WAIT_SECS"; then
            PANEL_FAIL=1
            warn "面板未就绪，最近日志："
            tail -n 20 /var/log/ams/panel.log 2>/dev/null || true
        fi
    fi

    if [[ -n "$PANEL_PASS" ]]; then
        {
            echo "AMS 管理面板"
            echo "地址: http://${PUBLIC_IP}:${PANEL_PORT}/"
            echo "账号: ${PANEL_USER}"
            echo "密码: ${PANEL_PASS}"
            echo "订阅: http://${PUBLIC_IP}:${PANEL_PORT}/sub/${SUB_TOKEN}/clash.yaml"
            echo
            echo "生成时间: $(date '+%F %T')"
        } >/root/ams-panel.txt
        chmod 600 /root/ams-panel.txt
    elif [[ -f /root/ams-panel.txt ]]; then
        log "密码未变更，凭据仍见 /root/ams-panel.txt"
    fi
    (( PANEL_FAIL )) && warn "面板自检未通过：http://${PUBLIC_IP}:${PANEL_PORT}/login"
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
    echo "账号：${PANEL_USER:-admin}"
    if [[ -n "${PANEL_PASS:-}" ]]; then
        echo "密码：${PANEL_PASS}"
        echo "（已保存到 /root/ams-panel.txt，权限 600）"
    else
        echo "密码：沿用原有密码（见 /root/ams-panel.txt）"
    fi
    echo "本地自检：$([[ ${PANEL_FAIL:-0} == 1 ]] && echo "失败，查看 /var/log/ams/panel.log" || echo "通过（/login 有响应）")"
    echo
fi
echo "常用命令：ams status | ams logs xr | ams start all | ams nodes"
echo
warn "如果服务商只放行固定端口，请先把上面用到的 TCP/UDP 端口在服务商面板放行。"
warn "128M 机器建议只保留 2-3 个协议；Argo/WARP 会增加 20-40MB 内存。"
