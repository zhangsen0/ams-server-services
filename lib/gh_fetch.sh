#!/usr/bin/env bash
# 私有 GitHub release 下载支持（被 bin/ams 与 lib/easytier-install.sh 复用）
#
# 为什么需要：私有仓库的 https://github.com/<o>/<r>/releases/download/<tag>/<file>
# 即使带 Authorization 也返回 404，必须走
#   GET /repos/<o>/<r>/releases/tags/<tag>        → 取 asset id
#   GET /repos/<o>/<r>/releases/assets/<id>       → 带 Accept: application/octet-stream
# 这里把这条路径封装成 gh_download，返回码约定：
#   0 = 已处理且成功
#   2 = 不适用（非 github release 下载地址 / 无 token），调用方走普通下载
#   1 = 适用但失败（调用方应报错，不要静默回退）

AMS_GH_API="${AMS_GH_API:-https://api.github.com}"

gh_release_cache_file() { # owner repo tag -> path
    local slug
    slug="$(printf '%s/%s/%s' "$1" "$2" "$3" | tr '/. ' '___')"
    echo "${AMS_GH_CACHE_DIR:-${TMPDIR:-/tmp}}/ams-gh-${slug}.json"
}

# 取（并缓存）某个 release 的 JSON，成功打印路径
gh_release_json() { # owner repo tag
    local owner="$1" repo="$2" tag="$3" cache
    cache="$(gh_release_cache_file "$owner" "$repo" "$tag")"
    if [[ -s "$cache" ]]; then
        printf '%s' "$cache"
        return 0
    fi
    mkdir -p "$(dirname "$cache")" 2>/dev/null || true
    if ! curl -fsSL --max-time 30 \
            -H "Authorization: Bearer ${AMS_SOURCE_TOKEN}" \
            -H "Accept: application/vnd.github+json" \
            -o "$cache.tmp" "${AMS_GH_API}/repos/${owner}/${repo}/releases/tags/${tag}"; then
        rm -f "$cache.tmp"
        return 1
    fi
    mv -f "$cache.tmp" "$cache"
    printf '%s' "$cache"
}

# 从缓存的 release JSON 里查 asset id
gh_asset_id() { # json name
    python3 - "$1" "$2" <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    sys.exit(1)
for a in d.get("assets", []):
    if a.get("name") == sys.argv[2]:
        print(a.get("id"))
        break
PY
}

# gh_download <url> <out>
gh_download() {
    local url="$1" out="$2" rest owner repo tag name cache aid
    [[ -z "${AMS_SOURCE_TOKEN:-}" ]] && return 2
    case "$url" in
        https://github.com/*/releases/download/*) ;;
        *) return 2 ;;
    esac
    rest="${url#https://github.com/}"
    owner="${rest%%/*}"; rest="${rest#*/}"
    repo="${rest%%/*}";  rest="${rest#*/}"
    [[ "$rest" == releases/download/* ]] || return 2
    rest="${rest#releases/download/}"
    tag="${rest%%/*}"
    name="${rest#*/}"
    cache="$(gh_release_json "$owner" "$repo" "$tag")" || return 1
    aid="$(gh_asset_id "$cache" "$name")"
    [[ -n "$aid" ]] || return 1
    curl -fsSL --max-time 1800 -L -o "$out" \
        -H "Authorization: Bearer ${AMS_SOURCE_TOKEN}" \
        -H "Accept: application/octet-stream" \
        "${AMS_GH_API}/repos/${owner}/${repo}/releases/assets/${aid}"
}
