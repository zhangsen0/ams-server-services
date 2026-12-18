#!/usr/bin/env bash
# 下载加速代理（GitHub 镜像）——单一真源，被 bin/ams 与 install.sh 共同 source。
#
# 配置：/etc/ams/sources.env 的 AMS_ACCEL_TEMPLATE（面板「内核源 → 加速代理」写入）
#   默认（未配置）：https://gh-proxy.com/#${ams-url}
#   关闭：填 off / none / 空
#   模板占位符：${ams-url} / {ams-url} / ${url} / {url} / $URL；都不含则当作前缀拼在 URL 前，
#   例如 https://gh-proxy.com/# 或 https://gh-proxy.com?url=
#
# 只对 GitHub 系列主机生效（避免把自建源/离线目录也改写），调用方需自带「加速失败回退原址」。

ACCEL_DEFAULT='https://gh-proxy.com/#${ams-url}'
ACCEL_HOSTS="github.com raw.githubusercontent.com codeload.github.com objects.githubusercontent.com gist.githubusercontent.com api.github.com"

accel_template() { # 输出当前模板（空 = 关闭）
    local tpl=""
    if [ -n "${AMS_ACCEL_TEMPLATE:-}" ]; then
        tpl="$AMS_ACCEL_TEMPLATE"
    elif [ -f "${AMS_SOURCES_ENV:-/etc/ams/sources.env}" ]; then
        tpl="$(sed -n "s/^AMS_ACCEL_TEMPLATE='\{0,1\}\([^']*\)'\{0,1\}$/\1/p" "${AMS_SOURCES_ENV:-/etc/ams/sources.env}" 2>/dev/null | tail -1)"
    elif [ -n "${AMS_ACCEL_TEMPLATE_SET:-}" ]; then
        tpl="$AMS_ACCEL_TEMPLATE_SET"
    fi
    [ -n "$tpl" ] || tpl="$ACCEL_DEFAULT"
    case "$tpl" in
        off|none|OFF|None|NONE) tpl="" ;;
    esac
    printf '%s' "$tpl"
}

accel_url() { # url -> 加速后的 URL；不适用时原样输出
    local url="$1" tpl host h hit=0 out
    tpl="$(accel_template)"
    [ -n "$tpl" ] || { printf '%s' "$url"; return 0; }
    case "$url" in
        http://*|https://*) ;;
        *) printf '%s' "$url"; return 0 ;;
    esac
    host="${url#*://}"
    host="${host%%/*}"
    for h in $ACCEL_HOSTS; do
        if [ "$host" = "$h" ] || [ "${host%.$h}" != "$host" ]; then hit=1; break; fi
    done
    [ "$hit" = 1 ] || { printf '%s' "$url"; return 0; }
    case "$tpl" in
        *'${ams-url}'*) out="${tpl//\$\{ams-url\}/$url}" ;;
        *'{ams-url}'*)  out="${tpl//\{ams-url\}/$url}" ;;
        *'${url}'*)     out="${tpl//\$\{url\}/$url}" ;;
        *'{url}'*)      out="${tpl//\{url\}/$url}" ;;
        *'$URL'*)       out="${tpl//\$URL/$url}" ;;
        *)              out="$tpl$url" ;;
    esac
    # `https://gh-proxy.com/#https://github.com/...` 里的 # 只是模板占位分隔符，
    # 真发出去会被当 fragment 丢掉（服务端只看得到 /），所以这里归一化成路径形式。
    case "$out" in
        *"/#"http://*|*"/#"https://*) out="$(printf '%s' "$out" | sed 's|/#http|/http|')" ;;
    esac
    printf '%s' "$out"
}
