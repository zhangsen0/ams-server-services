#!/usr/bin/env bash
# AMS 防火墙插件：自实现端口防火墙（iptables/ip6tables 内核接口，不依赖 firewalld/ufw/宝塔）。
# 只维护自有链 AMS_FW + INPUT 第 1 条跳转；系统默认策略与云厂商自带的 INPUT 链一律不动。
# 零常驻：规则由 install/apply 一次写入内核，开机由 ams-firewall.service(oneshot) 或 @reboot 恢复。
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=firewall
ENVF=$(env_file "$ID")
LOG="$PLOG/ams-firewall.log"
UNIT=ams-firewall
CHAIN=AMS_FW
IPT=""
IP6T=""
SS=""

bin_path() { # 命令名... -> 绝对路径（PATH 缺 /usr/sbin 时兜底）
  local n p
  for n in "$@"; do
    p=$(command -v "$n" 2>/dev/null || true)
    [ -n "$p" ] && { printf '%s' "$p"; return 0; }
    for p in /usr/sbin /sbin /usr/bin /bin; do
      [ -x "$p/$n" ] && { printf '%s' "$p/$n"; return 0; }
    done
  done
  return 1
}

NNL='
'

logline() {
  is_dry && return 0
  mkdir -p "$PLOG" 2>/dev/null || true
  printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >>"$LOG" 2>/dev/null || true
}

# 读 KEY=VALUE 文件里的最后一个键（不 source 任意 env，避免 $ 展开/命令注入）
file_key() { # file key default
  local f=${1-} k=${2-} d=${3-} v=""
  if [ -n "$f" ] && [ -n "$k" ] && [ -r "$f" ]; then
    v=$(sed -n "s/^[[:space:]]*${k}=//p" "$f" 2>/dev/null | tail -n 1)
  fi
  v=$(printf '%s' "$v" | sed -e "s/^['\"]//" -e "s/['\"][[:space:]]*$//")
  printf '%s' "${v:-$d}"
}

is_port() { case "${1-}" in ''|*[!0-9]*) return 1 ;; esac; [ "$1" -ge 1 ] && [ "$1" -le 65535 ]; }

valid_cidr() {
  local c=${1-} ip mask o
  [ -n "$c" ] || return 1
  case "$c" in
    */*) mask=${c#*/}; ip=${c%%/*} ;;
    *) mask=""; ip=$c ;;
  esac
  case "$ip" in
    *:*)
      case "$ip" in *[!0-9a-fA-F:.]*) return 1 ;; esac
      [ -z "$mask" ] || [ "$((10#$mask))" -le 128 ] || return 1
      return 0 ;;
    *)
      printf '%s' "$ip" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}$' || return 1
      local IFS=.
      for o in $ip; do [ "$((10#$o))" -le 255 ] || return 1; done
      [ -z "$mask" ] || [ "$((10#$mask))" -le 32 ] || return 1
      return 0 ;;
  esac
}

# 规范化端口项：PORT[-PORT]/(tcp|udp)[@CIDR]，逗号/分号/空白分隔，去重排序保持输入顺序
normalize_specs() {
  local raw item lo hi port proto cidr out="" n
  raw=$(printf '%s' "${1-}" | tr ',;' '\n\n')
  for item in $raw; do
    item=$(printf '%s' "$item" | tr 'A-Z' 'a-z')
    case "$item" in */*) ;; *) continue ;; esac
    port=${item%%/*}; proto=${item#*/}; cidr=""
    case "$proto" in *@*) cidr=${proto#*@}; proto=${proto%%@*} ;; esac
    case "$proto" in tcp|udp) ;; *) continue ;; esac
    case "$port" in
      *-*) lo=${port%%-*}; hi=${port#*-} ;;
      *) lo=$port; hi=$port ;;
    esac
    is_port "$lo" && is_port "$hi" || continue
    lo=$((10#$lo)); hi=$((10#$hi))
    [ "$lo" -le "$hi" ] || continue
    if [ -n "$cidr" ]; then valid_cidr "$cidr" || continue; fi
    if [ "$lo" -eq "$hi" ]; then n="$lo/$proto"; else n="$lo-$hi/$proto"; fi
    [ -n "$cidr" ] && n="$n@$cidr"
    case ",$out," in *",$n,"*) ;; *) out="${out:+$out,}$n" ;; esac
  done
  printf '%s' "$out" | tr ',' '\n'
}

has_spec() { # spec csv
  case ",${2-}," in *",${1-},"*) return 0 ;; esac
  return 1
}

specs_exclude() { # csv exclude_csv -> 逗号分隔（去掉 exclude 中已存在的项）
  local csv=${1-} ex=${2-} out="" spec
  local IFS=,
  for spec in $csv; do
    [ -n "$spec" ] || continue
    has_spec "$spec" "$ex" && continue
    out="${out}${out:+,}$spec"
  done
  printf '%s' "$out"
}

parse_spec() { # spec -> PS_LO PS_HI PS_PROTO PS_CIDR PS_FAM
  local item=${1-} rest
  PS_LO=""; PS_HI=""; PS_PROTO=""; PS_CIDR=""; PS_FAM=both
  case "$item" in */*) ;; *) return 1 ;; esac
  rest=${item#*/}; PS_PROTO=${rest%%@*}
  case "$rest" in *@*) PS_CIDR=${rest#*@} ;; esac
  PS_LO=${item%%/*}
  case "$PS_LO" in *-*) PS_HI=${PS_LO#*-}; PS_LO=${PS_LO%%-*} ;; *) PS_HI=$PS_LO ;; esac
  case "$PS_PROTO" in tcp|udp) ;; *) return 1 ;; esac
  is_port "$PS_LO" && is_port "$PS_HI" || return 1
  PS_LO=$((10#$PS_LO)); PS_HI=$((10#$PS_HI))
  [ "$PS_LO" -le "$PS_HI" ] || return 1
  if [ -n "$PS_CIDR" ]; then
    valid_cidr "$PS_CIDR" || return 1
    case "$PS_CIDR" in *:*) PS_FAM=v6 ;; *) PS_FAM=v4 ;; esac
  fi
  return 0
}

detect_backend() {
  if [ -z "$IPT" ]; then IPT=$(bin_path iptables iptables-legacy || true); fi
  if [ -z "$IP6T" ]; then IP6T=$(bin_path ip6tables ip6tables-legacy || true); fi
  if [ -z "$SS" ]; then SS=$(bin_path ss || true); fi
}

v4_ok() { [ -n "$IPT" ] && "$IPT" -S INPUT >/dev/null 2>&1; }
v6_ok() { [ -n "$IP6T" ] && "$IP6T" -S INPUT >/dev/null 2>&1; }

# 基础保护端口：SSH（22 + sshd_config 中的 Port）、当前面板端口，永远放行，避免把自己锁死
safety_specs_raw() {
  local v f k rest
  printf '22/tcp\n'
  for f in /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*.conf; do
    [ -r "$f" ] || continue
    while read -r k v rest; do
      case "$k" in Port) is_port "$v" && printf '%s/tcp\n' "$v" ;; esac
    done <"$f"
  done
  v=$(file_key "$CONF_DIR/panel.env" PANEL_PORT "18080")
  is_port "$v" && printf '%s/tcp\n' "$v"
  return 0
}

safety_specs() {
  normalize_specs "$(safety_specs_raw | tr '\n' ',')" | tr '\n' ',' | sed 's/,$//'
}

# 已安装插件声明的端口（spec|来源）
collect_declared() {
  local raw tok key port proto rest v
  # 面板
  v=$(file_key "$CONF_DIR/panel.env" PANEL_PORT "")
  is_port "$v" && printf '%s/tcp|面板\n' "$v"
  # 节点（protocols.tsv：hypt/tupt/xupt 走 UDP，其余 TCP）
  raw=$(file_key "$CONF_DIR/nodes.env" AMS_PORTS "")
  raw=$(printf '%s' "$raw" | sed "s/\\\\//g; s/[\"']//g")
  for tok in $raw; do
    case "$tok" in *=*) key=${tok%%=*}; port=${tok#*=} ;; *) continue ;; esac
    is_port "$port" || continue
    case "$key" in hypt|tupt|xupt) proto=udp ;; *) proto=tcp ;; esac
    printf '%s/%s|节点 %s\n' "$port" "$proto" "$key"
  done
  # EasyTier 中继：ET_PORT 同时监听 TCP+UDP（管理页在 ams 面板内，无独立端口）
  v=$(file_key "$CONF_DIR/easytier.env" ET_PORT "")
  if is_port "$v"; then printf '%s/tcp|EasyTier\n%s/udp|EasyTier\n' "$v" "$v"; fi
  # 端口转发 P_RULES=proto:port:tip:tport,...
  raw=$(file_key "$PDIR/portfwd.env" P_RULES "")
  raw=$(printf '%s' "$raw" | sed "s/[\"']//g" | tr ',; ' '\n\n\n')
  for tok in $raw; do
    proto=${tok%%:*}; rest=${tok#*:}
    [ "$rest" = "$tok" ] && continue
    port=${rest%%:*}
    case "$proto" in tcp|udp) ;; *) continue ;; esac
    is_port "$port" || continue
    printf '%s/%s|端口转发\n' "$port" "$proto"
  done
  return 0
}

proc_listen() { # 无 ss 时回退读 /proc/net/{tcp,udp}{,6}
  local f proto sl laddr raddr st rest p a scope
  for f in /proc/net/tcp /proc/net/tcp6 /proc/net/udp /proc/net/udp6; do
    [ -r "$f" ] || continue
    proto=tcp; case "$f" in *udp*) proto=udp ;; esac
    while read -r sl laddr raddr st rest; do
      [ "$sl" = "sl" ] && continue
      if [ "$proto" = "tcp" ]; then
        [ "$st" = "0A" ] || continue
      else
        case "$raddr" in *:0000) ;; *) continue ;; esac
      fi
      p=${laddr##*:}; a=${laddr%:*}
      p=$((16#$p))
      [ "$p" -gt 0 ] || continue
      [ "$proto" = "udp" ] && [ "$p" -eq 68 ] && continue
      scope=public
      case "$a" in
        00000000|00000000000000000000000000000000) ;;
        00000000000000000000000001000000) scope=local ;;
        *) if [ "${#a}" -eq 8 ]; then case "$a" in *7F) scope=local ;; esac; fi ;;
      esac
      printf '%s/%s|%s\n' "$p" "$proto" "$scope"
    done <"$f"
  done
}

listen_dump() { # 所有本机监听 -> spec|public|local
  [ -n "$SS" ] || detect_backend
  if [ -n "$SS" ]; then
    "$SS" -lntu 2>/dev/null | awk '
      NR==1 { next }
      {
        net=$1; loc=$5; if (loc=="") next
        p=loc; sub(/^.*:/, "", p)
        if (p !~ /^[0-9]+$/) next
        proto=(net ~ /^udp/) ? "udp" : "tcp"
        if (proto=="udp" && p=="68") next
        addr=loc; sub(/:[^:]*$/, "", addr)
        scope="public"
        if (addr ~ /^127\./ || addr ~ /%lo$/ || addr ~ /^\[::1\]$/ || addr ~ /^\[::ffff:127\./ || addr=="::1") scope="local"
        printf "%s/%s|%s\n", p, proto, scope
      }' | sort -u
  else
    proc_listen | sort -u
  fi
}

listen_summary() { # 去重：spec|public 或 spec|local（任一对外绑定即 public）
  listen_dump | awk -F'|' '{ if ($2=="public") pub[$1]=1; seen[$1]=1 } END { for (s in seen) printf "%s|%s\n", s, (pub[s]?"public":"local") }' | sort
}

# 对外暴露清单：声明端口 ∪ 对外监听端口 -> spec|来源（同端口来源用、合并）
exposed_pairs() {
  {
    collect_declared
    listen_summary | awk -F'|' '$2=="public" { print $1"|监听端口" }'
  } | awk -F'|' '
      NF<2 { next }
      { if (!($1 in seen)) { seen[$1]=1; order[++n]=$1 } srcs[$1]=(srcs[$1] ? srcs[$1]"、" $2 : $2) }
      END { for (i=1;i<=n;i++) printf "%s|%s\n", order[i], srcs[order[i]] }'
}

apply_specs() { # bin fam target csv
  local bin=$1 fam=$2 target=$3 csv=$4 spec dport
  local IFS=,
  for spec in $csv; do
    [ -n "$spec" ] || continue
    if ! parse_spec "$spec"; then
      warn "跳过非法端口项：$spec"
      continue
    fi
    if [ "$PS_FAM" != "both" ] && [ "$PS_FAM" != "$fam" ]; then continue; fi
    if [ "$PS_LO" -eq "$PS_HI" ]; then dport=$PS_LO; else dport="$PS_LO:$PS_HI"; fi
    if [ -n "$PS_CIDR" ]; then
      "$bin" -A "$CHAIN" -s "$PS_CIDR" -p "$PS_PROTO" -m "$PS_PROTO" --dport "$dport" -j "$target" || { warn "规则添加失败：$spec"; return 1; }
    else
      "$bin" -A "$CHAIN" -p "$PS_PROTO" -m "$PS_PROTO" --dport "$dport" -j "$target" || { warn "规则添加失败：$spec"; return 1; }
    fi
  done
  return 0
}

apply_family() { # bin fam mode allow deny safety
  local bin=$1 fam=$2 mode=$3 allow=$4 deny=$5 safety=$6
  "$bin" -N "$CHAIN" 2>/dev/null || true
  "$bin" -F "$CHAIN" || { warn "$bin 清空 $CHAIN 失败"; return 1; }
  "$bin" -A "$CHAIN" -i lo -j RETURN || return 1
  "$bin" -A "$CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN || return 1
  if [ "$fam" = "v6" ]; then
    "$bin" -A "$CHAIN" -p ipv6-icmp -j RETURN || return 1
    "$bin" -A "$CHAIN" -s fe80::/10 -j RETURN || return 1
    "$bin" -A "$CHAIN" -p udp -m udp --dport 546:547 -j RETURN || return 1
  else
    "$bin" -A "$CHAIN" -p icmp -j RETURN || return 1
    "$bin" -A "$CHAIN" -p udp -m udp --dport 67:68 -j RETURN || return 1
  fi
  # 基础保护端口永远最后追加；从 allow/deny 里剔除，避免链内出现重复规则
  apply_specs "$bin" "$fam" DROP "$(specs_exclude "$deny" "$safety")" || return 1
  apply_specs "$bin" "$fam" RETURN "$(specs_exclude "$allow" "$safety")" || return 1
  apply_specs "$bin" "$fam" RETURN "$safety" || return 1
  if [ "$mode" = "deny" ]; then
    "$bin" -A "$CHAIN" -j DROP || return 1
  else
    "$bin" -A "$CHAIN" -j RETURN || return 1
  fi
  "$bin" -C INPUT -j "$CHAIN" 2>/dev/null || "$bin" -I INPUT 1 -j "$CHAIN" || return 1
  return 0
}

disable_family() { # bin
  local bin=$1 n=0
  [ -n "$bin" ] || return 0
  "$bin" -S INPUT >/dev/null 2>&1 || return 0
  while [ "$n" -lt 10 ] && "$bin" -D INPUT -j "$CHAIN" 2>/dev/null; do n=$((n + 1)); done
  "$bin" -F "$CHAIN" 2>/dev/null || true
  "$bin" -X "$CHAIN" 2>/dev/null || true
  return 0
}

do_apply() {
  local mode allow deny safety enabled rc=0
  detect_backend
  mode=$(env_get "$ENVF" P_MODE deny)
  case "$mode" in allow|deny) ;; *) mode=deny ;; esac
  enabled=$(env_get "$ENVF" P_ENABLED 1)

  if is_dry; then
    allow=$(normalize_specs "$(env_get "$ENVF" P_ALLOW '')" | tr '\n' ',')
    say "[dry-run] 应用防火墙：mode=$mode enabled=$enabled allow=[${allow%,}]"
    return 0
  fi
  if ! v4_ok; then
    warn "iptables 不可用（缺少命令或内核 filter 表不可用）"
    return 1
  fi
  allow=$(normalize_specs "$(env_get "$ENVF" P_ALLOW '')" | tr '\n' ',')
  deny=$(normalize_specs "$(env_get "$ENVF" P_DENY '')" | tr '\n' ',')
  safety=$(safety_specs)

  if [ "$enabled" != "1" ]; then
    disable_family "$IPT"
    v6_ok && disable_family "$IP6T"
    logline "disabled"
    say "防火墙已停用：已移除 INPUT 跳转与 AMS_FW 链，系统原有规则未改动"
    return 0
  fi

  apply_family "$IPT" v4 "$mode" "$allow" "$deny" "$safety" || rc=1
  if v6_ok; then
    apply_family "$IP6T" v6 "$mode" "$allow" "$deny" "$safety" || rc=1
  elif [ -n "$IP6T" ]; then
    warn "ip6tables 不可用，仅应用 IPv4 规则"
  fi
  if [ "$rc" -ne 0 ]; then
    warn "部分防火墙规则应用失败（已放行的基础端口不会中断；详见上方输出）"
    logline "apply-failed mode=$mode allow=[$allow] deny=[$deny]"
    return 1
  fi
  logline "applied mode=$mode allow=[$allow] deny=[$deny] safety=[$safety]"
  say "防火墙规则已应用：模式 $mode，放行 [${allow:-无}]，封禁 [${deny:-无}]，基础保护 [${safety}]"
  return 0
}

claimed_specs() { # 有意义的端口全集：声明 ∪ 监听 ∪ 基础保护
  { collect_declared | cut -d'|' -f1
    listen_summary | cut -d'|' -f1
    safety_specs | tr ',' '\n'
  } | sed '/^$/d' | sort -u | tr '\n' ','
}

stale_specs() { # P_ALLOW 中「无声明、无监听、非基础保护」的历史残留（每行一项）
  local cur claimed s
  cur=$(normalize_specs "$(env_get "$ENVF" P_ALLOW '')")
  claimed=$(claimed_specs)
  while IFS= read -r s; do
    [ -n "$s" ] || continue
    has_spec "$s" "$claimed" || printf '%s\n' "$s"
  done <<EOF
$cur
EOF
}

do_prune() { # 清掉残留放行项（例如已下线的 EasyTier 管理端口），并重写规则
  local cur keep="" s stale
  cur=$(normalize_specs "$(env_get "$ENVF" P_ALLOW '')")
  stale=$(stale_specs)
  if [ -z "$stale" ]; then
    say "没有残留放行项"
    return 0
  fi
  while IFS= read -r s; do
    [ -n "$s" ] || continue
    printf '%s\n' "$stale" | grep -Fxq "$s" && continue
    keep="${keep:+$keep,}$s"
  done <<EOF
$cur
EOF
  env_save "$ENVF" P_ALLOW "$keep"
  say "已移除残留放行：$(printf '%s' "$stale" | tr '\n' ' ')"
  do_apply
}

auto_merge() { # 把探测到的对外端口并入 P_ALLOW，输出新增项（基础保护端口由 safety 隐式放行，不写入）
  local cur det="" merged s added="" safety
  cur=$(normalize_specs "$(env_get "$ENVF" P_ALLOW '')" | tr '\n' ',')
  safety=$(safety_specs)
  for s in $(exposed_pairs | cut -d'|' -f1); do
    [ -n "$s" ] || continue
    has_spec "$s" "$safety" && continue
    det="${det}${det:+,}$s"
  done
  for s in $(printf '%s' "$det" | tr ',' ' '); do
    has_spec "$s" "$cur" || added="${added:+$added,}$s"
  done
  merged=$(normalize_specs "$cur,$det" | tr '\n' ',' | sed 's/,$//')
  env_save "$ENVF" P_ALLOW "$merged" P_ENABLED 1
  printf '%s' "$added"
}

do_auto() {
  local added
  added=$(auto_merge)
  if is_dry; then
    say "[dry-run] 一键放行：新增 [${added:-无}]"
    return 0
  fi
  say "一键放行完成：新增 [${added:-无}]"
  do_apply
}

do_allow() {
  local spec=${1-} norm cur
  norm=$(normalize_specs "$spec" | head -n 1)
  [ -n "$norm" ] || die "端口格式不正确：$spec（示例 8080/tcp、8000-8010/udp、22/tcp@10.0.0.0/8）"
  cur=$(normalize_specs "$(env_get "$ENVF" P_ALLOW '')" | tr '\n' ',')
  if ! has_spec "$norm" "$cur"; then cur="${cur:+$cur,}$norm"; fi
  env_save "$ENVF" P_ALLOW "$cur"
  say "已加入放行清单：$norm"
  do_apply
}

do_unallow() {
  local spec=${1-} norm cur safety s out="" found=0
  norm=$(normalize_specs "$spec" | head -n 1)
  [ -n "$norm" ] || die "端口格式不正确：$spec"
  safety=$(safety_specs)
  if has_spec "$norm" "$safety"; then die "$norm 是基础保护端口（SSH/面板），不能移除"; fi
  cur=$(normalize_specs "$(env_get "$ENVF" P_ALLOW '')")
  for s in $cur; do
    if [ "$s" = "$norm" ]; then found=1; continue; fi
    out="${out:+$out,}$s"
  done
  [ "$found" = "1" ] || warn "$norm 不在放行清单中"
  env_save "$ENVF" P_ALLOW "$out"
  say "已从放行清单移除：$norm"
  do_apply
}

do_deny() {
  local spec=${1-} norm cur safety
  norm=$(normalize_specs "$spec" | head -n 1)
  [ -n "$norm" ] || die "端口格式不正确：$spec"
  safety=$(safety_specs)
  if has_spec "$norm" "$safety"; then die "$norm 是基础保护端口（SSH/面板），不能封禁"; fi
  cur=$(normalize_specs "$(env_get "$ENVF" P_DENY '')" | tr '\n' ',')
  if ! has_spec "$norm" "$cur"; then cur="${cur:+$cur,}$norm"; fi
  env_save "$ENVF" P_DENY "$cur"
  say "已加入封禁清单：$norm（优先级高于放行）"
  do_apply
}

do_undeny() {
  local spec=${1-} norm cur s out="" found=0
  norm=$(normalize_specs "$spec" | head -n 1)
  [ -n "$norm" ] || die "端口格式不正确：$spec"
  cur=$(normalize_specs "$(env_get "$ENVF" P_DENY '')")
  for s in $cur; do
    if [ "$s" = "$norm" ]; then found=1; continue; fi
    out="${out:+$out,}$s"
  done
  [ "$found" = "1" ] || warn "$norm 不在封禁清单中"
  env_save "$ENVF" P_DENY "$out"
  say "已解除封禁：$norm"
  do_apply
}

do_mode() {
  local mode=${1-}
  case "$mode" in deny|allow) ;; *) die "模式只能是 deny 或 allow" ;; esac
  env_save "$ENVF" P_MODE "$mode"
  say "默认策略已切换为：$mode"
  do_apply
}

boot_install() {
  if is_dry; then say "[dry-run] 注册开机恢复（$UNIT.service 或 @reboot）"; return 0; fi
  if has_systemd; then
    {
      printf '[Unit]\nDescription=AMS firewall (iptables port whitelist)\nAfter=network-online.target\nWants=network-online.target\n\n'
      printf '[Service]\nType=oneshot\nRemainAfterExit=yes\nExecStart=%s/run.sh apply\n\n' "$DIR"
      printf '[Install]\nWantedBy=multi-user.target\n'
    } >"/etc/systemd/system/$UNIT.service"
    systemctl daemon-reload >/dev/null 2>&1 || true
    systemctl enable "$UNIT" >/dev/null 2>&1 || true
  elif have crontab; then
    cron_set firewall-boot "@reboot $DIR/run.sh apply"
  else
    warn "无 systemd/crontab，重启后需手动执行 $DIR/run.sh apply 恢复规则"
  fi
}

boot_remove() {
  is_dry && return 0
  if has_systemd; then
    systemctl disable "$UNIT" >/dev/null 2>&1 || true
    rm -f "/etc/systemd/system/$UNIT.service"
    systemctl daemon-reload >/dev/null 2>&1 || true
  elif have crontab; then
    cron_del firewall-boot
  fi
}

do_install() {
  kv_parse "$@"
  need_root
  detect_backend
  local mode auto cur_allow cur_deny
  mode=$(kv mode deny)
  case "$mode" in deny|allow) ;; *) mode=deny ;; esac
  auto=$(kv auto 1)
  case "$auto" in 0|1) ;; *) auto=1 ;; esac
  cur_allow=$(env_get "$ENVF" P_ALLOW '')
  cur_deny=$(env_get "$ENVF" P_DENY '')
  if is_dry; then
    say "[dry-run] 防火墙插件安装：mode=$mode auto=$auto（不写 env、不动 iptables）"
    return 0
  fi
  if ! v4_ok; then
    warn "缺少可用的 iptables（filter 表不可用）"
    return 1
  fi
  env_save "$ENVF" P_MODE "$mode" P_ENABLED 1 P_AUTO "$auto" P_ALLOW "$cur_allow" P_DENY "$cur_deny"
  if [ "$auto" = "1" ]; then
    local added
    added=$(auto_merge)
    say "已自动放行已装插件端口：新增 [${added:-无}]"
  fi
  do_apply || return 1
  boot_install
  say "防火墙插件已安装（$(iptables --version 2>/dev/null | head -n 1)）；默认策略 $mode，基础保护 $(safety_specs)"
}

do_uninstall() {
  need_root
  detect_backend
  if is_dry; then say "[dry-run] 卸载防火墙插件（移除 AMS_FW 链）"; return 0; fi
  disable_family "$IPT"
  v6_ok && disable_family "$IP6T"
  boot_remove
  rm -f "$ENVF"
  say "防火墙插件已卸载：AMS_FW 链与跳转已移除，系统原有规则未改动"
}

bool_json() { if [ "${1-}" = "1" ]; then printf 'true'; else printf 'false'; fi; }

do_api() {
  detect_backend
  local enabled=0 active=0 ipv6_active=0 mode allow deny safety policy backend ver
  local rows lst nl=$NNL spec src listen allowed safety_flag denied cidr
  local jrows="" jrules="" line rules_count=0 total=0 allowed_count=0 listen_pub=0
  enabled=$(env_get "$ENVF" P_ENABLED 1)
  mode=$(env_get "$ENVF" P_MODE deny)
  case "$mode" in allow|deny) ;; *) mode=deny ;; esac
  allow=$(normalize_specs "$(env_get "$ENVF" P_ALLOW '')" | tr '\n' ',' | sed 's/,$//')
  stale=$(stale_specs | tr '\n' ',' | sed 's/,$//')
  deny=$(normalize_specs "$(env_get "$ENVF" P_DENY '')" | tr '\n' ',' | sed 's/,$//')
  safety=$(safety_specs)
  policy=""; backend=""
  if [ -n "$IPT" ]; then
    ver=$("$IPT" --version 2>/dev/null | head -n 1)
    backend=$(printf '%s' "$ver" | sed 's/[^A-Za-z0-9._ -]//g')
  fi
  if v4_ok; then
    policy=$("$IPT" -S INPUT 2>/dev/null | awk '/^-P INPUT /{print $3; exit}')
    "$IPT" -C INPUT -j "$CHAIN" >/dev/null 2>&1 && active=1
  fi
  if v6_ok && "$IP6T" -C INPUT -j "$CHAIN" >/dev/null 2>&1; then ipv6_active=1; fi

  rows=$(exposed_pairs)
  lst=$(listen_summary)

  while IFS='|' read -r spec src; do
    [ -n "$spec" ] || continue
    listen=none
    case "$nl$lst$nl" in
      *"$nl$spec|public$nl"*) listen=public ;;
      *"$nl$spec|local$nl"*) listen=local ;;
    esac
    allowed=0
    { has_spec "$spec" "$allow" || has_spec "$spec" "$safety"; } && allowed=1
    denied=0; has_spec "$spec" "$deny" && denied=1
    safety_flag=0; has_spec "$spec" "$safety" && safety_flag=1
    total=$((total + 1)); [ "$allowed" = "1" ] && allowed_count=$((allowed_count + 1))
    [ "$listen" = "public" ] && listen_pub=$((listen_pub + 1))
    cidr=""
    case "$spec" in *@*) cidr=${spec#*@} ;; esac
    local port proto
    port=${spec%%/*}; proto=${spec#*/}; proto=${proto%%@*}
    jrows="${jrows}${jrows:+,}{\"spec\":\"$(json_esc "$spec")\",\"port\":\"$port\",\"proto\":\"$proto\",\"scope\":\"$(json_esc "$cidr")\",\"source\":\"$(json_esc "$src")\",\"listening\":\"$listen\",\"allowed\":$(bool_json "$allowed"),\"denied\":$(bool_json "$denied"),\"safety\":$(bool_json "$safety_flag")}"
  done <<EOF
$rows
EOF

  if v4_ok; then
    while IFS= read -r line; do
      [ -n "$line" ] || continue
      rules_count=$((rules_count + 1))
      jrules="${jrules}${jrules:+,}\"$(json_esc "$line")\""
    done <<EOF
$("$IPT" -S "$CHAIN" 2>/dev/null || true)
EOF
  fi

  printf '{"backend":"%s","available":%s,"enabled":%s,"active":%s,"ipv6_active":%s,"mode":"%s","policy":"%s","allow":"%s","deny":"%s","safety":"%s","ports":[%s],"rules":[%s],"rules_count":%d,"ports_total":%d,"ports_allowed":%d,"listening_public":%d,"stale":"%s","stale_count":%d}\n' \
    "$(json_esc "$backend")" "$(bool_json "$(v4_ok && echo 1 || echo 0)")" "$(bool_json "$enabled")" "$(bool_json "$active")" "$(bool_json "$ipv6_active")" \
    "$mode" "$(json_esc "${policy:-UNKNOWN}")" "$(json_esc "$allow")" "$(json_esc "$deny")" "$(json_esc "$safety")" \
"$jrows" "$jrules" "$rules_count" "$total" "$allowed_count" "$listen_pub" "$(json_esc "$stale")" "$(printf '%s' "$stale" | tr ',' '\n' | sed '/^$/d' | wc -l | tr -d ' ')"
}

json_esc() {
  printf '%s' "${1-}" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g' | tr '\n\r\t' '   '
}

do_status() {
  detect_backend
  local enabled active
  enabled=$(env_get "$ENVF" P_ENABLED 1)
  active=0
  if v4_ok && "$IPT" -C INPUT -j "$CHAIN" >/dev/null 2>&1; then active=1; fi
  say "防火墙：$( [ "$enabled" = "1" ] && echo 已启用 || echo 已停用 )（内核跳转：$( [ "$active" = "1" ] && echo 生效 || echo 未生效 )）"
  say "模式：$(env_get "$ENVF" P_MODE deny)"
  say "放行：$(env_get "$ENVF" P_ALLOW '')"
  say "封禁：$(env_get "$ENVF" P_DENY '')"
  say "基础保护：$(safety_specs)"
  if v4_ok; then
    "$IPT" -S "$CHAIN" 2>/dev/null || say "规则链 $CHAIN 尚未创建"
  else
    say "iptables 不可用，无内核规则"
  fi
}

case "${1:-}" in
  install) shift; do_install "$@" ;;
  apply) do_apply ;;
  enable)
    env_save "$ENVF" P_ENABLED 1
    do_apply ;;
  disable)
    env_save "$ENVF" P_ENABLED 0
    do_apply ;;
  auto) do_auto ;;
  set-mode) shift; do_mode "${1-}" ;;
  allow) shift; do_allow "${1-}" ;;
  unallow) shift; do_unallow "${1-}" ;;
  deny) shift; do_deny "${1-}" ;;
  undeny) shift; do_undeny "${1-}" ;;
  api) do_api ;;
  status) do_status ;;
  uninstall) do_uninstall ;;
  *) die "用法：run.sh install|apply|enable|disable|auto|set-mode|allow|unallow|deny|undeny|api|status|uninstall" ;;
esac
