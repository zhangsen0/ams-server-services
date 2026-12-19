# shellcheck shell=bash
# systemd 单元兼容层：按本机 systemd 版本裁掉高版本才支持的指令
# 背景：CentOS 7 是 systemd 219，unit 里写 MemoryHigh/MemoryMax/Protect*/RestrictSUIDSGID
#       会得到 "Unknown lvalue" 警告（功能静默失效），日志被噪声占满。
# 用法：unit_filter < 模板 > 结果        （systemctl 不可用时按最高版本处理，不过滤）

unit_systemd_version() {
    local ver=""
    command -v systemctl >/dev/null 2>&1 && ver="$(systemctl --version 2>/dev/null | awk 'NR==1{print $2+0}')"
    case "$ver" in
        ''|*[!0-9]*) echo 999 ;;
        *) echo "$ver" ;;
    esac
}

unit_filter() {
    local ver
    ver="$(unit_systemd_version)"
    awk -v ver="$ver" '
        # 资源控制（systemd 231+）：cgroup v1 时代的 219 不支持
        ver < 231 && /^(MemoryHigh|MemoryLow|MemoryMax|MemorySwapMax|TasksMax|CPUQuota|IOWeight)=/ { next }
        # 沙箱加固（232+）：219 只认 ProtectSystem/ProtectHome/PrivateTmp/NoNewPrivileges
        ver < 232 && /^(ProtectKernelTunables|ProtectKernelModules|ProtectKernelLogs|ProtectControlGroups|ProtectClock|ProtectHostname|ProtectProc|ProcSubset|RestrictSUIDSGID|RestrictNamespaces|RestrictRealtime|RestrictAddressFamilies|PrivateUsers|SystemCallFilter|SystemCallArchitectures)=/ { next }
        { print }'
}
