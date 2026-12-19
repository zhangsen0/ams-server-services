#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板前端：登录页与单页应用的 HTML/CSS/JS。

纯字符串常量，不含逻辑；由 panel.py 导入后在响应时做占位符替换：
  LOGIN_HTML → __ERROR__ / __OTP_FIELD__
  APP_HTML   → __CSRF__
"""

LOGIN_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AMS 登录</title>
<style>
html{color-scheme:light}
:root{--bg:#f6f8fb;--box:#ffffff;--line:#e3e8ef;--text:#0f172a;--muted:#64748b;--label:#475569;--input:#ffffff;--err-fg:#b91c1c;--err-bd:#fecaca;--err-bg:#fef2f2;--shadow:0 18px 50px rgba(15,23,42,.10)}
html[data-theme="dark"]{color-scheme:dark;--bg:#0b1020;--box:#121a2e;--line:#24304d;--text:#e6edf3;--muted:#8b9bb4;--label:#a9b7cc;--input:#0b1222;--err-fg:#ffb4bf;--err-bd:#6b1f2b;--err-bg:#3b1219;--shadow:0 20px 60px rgba(0,0,0,.45)}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--text);font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,"PingFang SC","Microsoft YaHei",sans-serif}
.box{width:min(360px,92vw);background:var(--box);border:1px solid var(--line);border-radius:14px;padding:28px;box-shadow:var(--shadow)}
h1{margin:0 0 4px;font-size:20px}
p.sub{margin:0 0 22px;color:var(--muted);font-size:12px}
label{display:block;font-size:12px;color:var(--label);margin-bottom:6px}
input{width:100%;padding:11px 12px;border-radius:9px;border:1px solid var(--line);background:var(--input);color:var(--text);font-size:14px;outline:none}
input:focus{border-color:#2563eb}
button{margin-top:16px;width:100%;padding:11px;border:0;border-radius:9px;background:#2563eb;color:#fff;font-weight:600;font-size:14px;cursor:pointer}
button:hover{background:#1d4ed8}
.err{margin:0 0 14px;padding:9px 11px;border-radius:8px;background:var(--err-bg);border:1px solid var(--err-bd);color:var(--err-fg);font-size:12px}
.foot{margin-top:18px;color:var(--muted);font-size:11px;text-align:center}
.theme{position:fixed;right:14px;top:12px;background:transparent;border:1px solid var(--line);color:var(--muted);width:auto;margin:0;padding:5px 10px;font-weight:400;font-size:12px}
.theme:hover{background:transparent;border-color:var(--muted)}
</style>
<script>try{if(localStorage.getItem("ams-theme")==="dark")document.documentElement.dataset.theme="dark"}catch(e){}</script>
</head>
<body>
<button class="theme" id="themeBtn" type="button">🌙 暗色</button>
<form class="box" method="post" action="/login">
  <h1>AMS 管理面板</h1>
  <p class="sub">小内存服务器 · 节点与服务管理</p>
  __ERROR__
  <label for="password">登录密码</label>
  <input id="password" name="password" type="password" autocomplete="current-password" autofocus required>
  __OTP_FIELD__
  <button type="submit">登录</button>
  <div class="foot">默认用户 admin · 密码见 /root/ams-panel.txt</div>
</form>
<script>
(function(){var b=document.getElementById("themeBtn");function paint(){var d=document.documentElement.dataset.theme==="dark";b.textContent=d?"☀️ 亮色":"🌙 暗色";}paint();b.onclick=function(){var t=document.documentElement.dataset.theme==="dark"?"light":"dark";try{localStorage.setItem("ams-theme",t)}catch(e){}document.documentElement.dataset.theme=t==="dark"?"dark":"";paint();};})();
</script>
</body></html>
"""

APP_HTML = r"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AMS 管理面板</title>
<style>
html{color-scheme:light}
:root{--bg:#f6f8fb;--card:#ffffff;--line:#e3e8ef;--text:#0f172a;--muted:#64748b;
--head:#ffffff;--btn:#f1f5f9;--btn-hover:#e2e8f0;--input:#ffffff;--pre:#f8fafc;--th:#f1f5f9;--bar:#e2e8f0;
--blue:#2563eb;--green:#16a34a;--red:#dc2626;--amber:#d97706;
--pill-ok-fg:#15803d;--pill-ok-bd:#bbf7d0;--pill-ok-bg:#f0fdf4;
--pill-bad-fg:#b91c1c;--pill-bad-bd:#fecaca;--pill-bad-bg:#fef2f2;
--danger-fg:#b91c1c;--danger-bd:#fecaca;--danger-bg:#fef2f2;
--toast-bg:#ffffff;--toast-bd:#cbd5e1;--toast-fg:#0f172a}
html[data-theme="dark"]{color-scheme:dark;--bg:#0b1020;--card:#121a2e;--line:#24304d;--text:#e6edf3;--muted:#8b9bb4;
--head:#0e1526;--btn:#18233c;--btn-hover:#1d2a47;--input:#0b1222;--pre:#080d19;--th:#0f172a;--bar:#1e293b;
--blue:#3b82f6;--green:#22c55e;--red:#ef4444;--amber:#f59e0b;
--pill-ok-fg:#86efac;--pill-ok-bd:#14532d;--pill-ok-bg:#052e16;
--pill-bad-fg:#fca5a5;--pill-bad-bd:#7f1d1d;--pill-bad-bg:#2a0b0b;
--danger-fg:#ffb4bf;--danger-bd:#6b1f2b;--danger-bg:#3b1219;
--toast-bg:#13233f;--toast-bd:#2b4670;--toast-fg:#dbeafe}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",Arial,"PingFang SC","Microsoft YaHei",sans-serif}
header{display:flex;align-items:center;gap:14px;padding:14px 20px;border-bottom:1px solid var(--line);background:var(--head);position:sticky;top:0;z-index:5}
header h1{margin:0;font-size:16px;font-weight:700;letter-spacing:.2px}
header h1 span{color:var(--muted);font-weight:400;font-size:12px;margin-left:6px}
header .grow{flex:1}
.pill{font-size:11px;padding:3px 9px;border-radius:99px;border:1px solid var(--line);color:var(--muted)}
.pill.ok{color:var(--pill-ok-fg);border-color:var(--pill-ok-bd);background:var(--pill-ok-bg)}
.pill.bad{color:var(--pill-bad-fg);border-color:var(--pill-bad-bd);background:var(--pill-bad-bg)}
button{font:inherit;cursor:pointer;border:1px solid var(--line);background:var(--btn);color:var(--text);padding:7px 12px;border-radius:8px}
button:hover{border-color:var(--muted);background:var(--btn-hover)}
button.primary{background:#2563eb;border-color:#2563eb;color:#fff}
button.primary:hover{background:#1d4ed8}
button.danger{background:var(--danger-bg);border-color:var(--danger-bd);color:var(--danger-fg)}
button.mini{padding:4px 9px;font-size:12px}
nav{display:flex;gap:2px;padding:0 14px;border-bottom:1px solid var(--line);background:var(--head);overflow:auto}
nav a{padding:11px 14px;color:var(--muted);text-decoration:none;font-size:13px;border-bottom:2px solid transparent;white-space:nowrap}
nav a.on{color:var(--text);border-bottom-color:var(--blue)}
main{padding:20px;max-width:1100px;margin:0 auto}
section{display:none}
section.on{display:block}
section.plugui.on{display:block}
section.plugui iframe{width:100%;height:calc(100vh - 170px);min-height:460px;border:0;display:block}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:15px}
.card h3{margin:0 0 8px;font-size:12px;color:var(--muted);font-weight:500}
.card .big{font-size:22px;font-weight:700}
.card .small{font-size:11px;color:var(--muted);margin-top:2px}
.bar{height:6px;border-radius:99px;background:var(--bar);margin-top:9px;overflow:hidden}
.bar i{display:block;height:100%;background:linear-gradient(90deg,#3b82f6,#22d3ee)}
.bar.warn i{background:linear-gradient(90deg,#f59e0b,#ef4444)}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--line);font-size:13px;vertical-align:middle}
th{color:var(--muted);font-weight:500;font-size:11px;text-transform:uppercase;letter-spacing:.5px;background:var(--th)}
tr:last-child td{border-bottom:0}
.dot{display:inline-block;width:7px;height:7px;border-radius:99px;margin-right:6px;background:#64748b}
.dot.ok{background:var(--green)}.dot.bad{background:var(--red)}.dot.warn{background:var(--amber)}
.tag{display:inline-block;padding:1px 7px;margin:0 4px 4px 0;border:1px solid var(--line);border-radius:99px;font-size:11px;color:var(--muted)}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
pre{background:var(--pre);border:1px solid var(--line);border-radius:10px;padding:13px;overflow:auto;max-height:420px;font-size:12px;white-space:pre-wrap;word-break:break-all}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.row>*{margin:0}
/* 同一行控件统一高度：输入框/下拉/按钮不再一大一小 */
.row>input:not([type=checkbox]):not([type=radio]),.row>select,.row>button{height:37px;box-sizing:border-box;font-size:13px}
.row>input:not([type=checkbox]):not([type=radio]),.row>select{flex:0 1 auto;min-width:190px;max-width:420px;padding:0 10px}
.row>select{padding-right:32px;line-height:35px}
.row>button,.row>button.mini{padding:0 13px;line-height:35px}
.spacer{flex:1}
.muted{color:var(--muted)}
.small{font-size:12px}
.linkbox{display:flex;gap:8px;margin-top:6px}
.linkbox input{flex:1;min-width:0;padding:7px 9px;border-radius:7px;border:1px solid var(--line);background:var(--input);color:var(--text);font-size:12px}
.protos{display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:8px;margin:10px 0 16px}
.proto{display:flex;align-items:center;gap:9px;background:var(--th);border:1px solid var(--line);border-radius:9px;padding:9px 11px}
.proto input[type=checkbox]{width:16px;height:16px;accent-color:#2563eb}
.proto .name{flex:1;font-size:12px}
.proto input[type=number]{width:76px;padding:5px 7px;border-radius:6px;border:1px solid var(--line);background:var(--input);color:var(--text);font-size:12px}
.field{display:flex;flex-direction:column;gap:5px;margin-bottom:11px;min-width:0}
.field label{font-size:12px;color:var(--muted);line-height:1.4}
.field input,.field select{margin-top:auto;width:100%;max-width:420px;padding:8px 10px;border-radius:8px;border:1px solid var(--line);background:var(--input);color:var(--text);font:inherit;line-height:1.55;box-sizing:border-box}
.field input[type=checkbox]{width:16px;height:16px;margin:0;padding:0;accent-color:#2563eb}
/* 通用输入框：不在 .field/.linkbox/.proto 里的裸 input 也要跟主题一致（此前用浏览器原生样式，行内与按钮对不齐） */
:where(input:not([type=checkbox]):not([type=radio]),textarea){font:inherit;padding:8px 10px;border-radius:8px;border:1px solid var(--line);background:var(--input);color:var(--text);line-height:1.55;box-sizing:border-box}
select{font:inherit;line-height:1.55;padding:8px 32px 8px 10px;border-radius:8px;border:1px solid var(--line);background-color:var(--input);color:var(--text);max-width:100%;-webkit-appearance:none;appearance:none;background-image:url("data:image/svg+xml;charset=utf8,%3Csvg xmlns='http://www.w3.org/2000/svg' width='14' height='14' viewBox='0 0 24 24' fill='none' stroke='%2364748b' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpolyline points='6 9 12 15 18 9'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 11px center;cursor:pointer;transition:border-color .15s,box-shadow .15s}
select:hover{border-color:var(--muted)}
select:focus,input:focus{outline:none;border-color:var(--blue);box-shadow:0 0 0 3px rgba(37,99,235,.16)}
select option{background:var(--card);color:var(--text)}
h2{font-size:15px;margin:0 0 12px}
h3.sec{font-size:12px;color:var(--muted);margin:18px 0 8px;text-transform:uppercase;letter-spacing:.5px}
.toast{position:fixed;right:16px;bottom:16px;background:var(--toast-bg);border:1px solid var(--toast-bd);color:var(--toast-fg);box-shadow:0 8px 24px rgba(15,23,42,.14);padding:10px 14px;border-radius:9px;font-size:12px;opacity:0;transform:translateY(8px);transition:.2s;z-index:20;max-width:70vw}
.toast.on{opacity:1;transform:none}
@media(max-width:600px){main{padding:12px}header{padding:12px}th:nth-child(3),td:nth-child(3){display:none}}
</style>
<script>try{if(localStorage.getItem("ams-theme")==="dark")document.documentElement.dataset.theme="dark"}catch(e){}</script>
</head>
<body>
<header>
  <h1>AMS<span>小服务器管理面板</span></h1>
  <span class="pill" id="statePill">连接中</span>
  <div class="grow"></div>
  <span class="small muted" id="userBox">__USER__</span>
  <button class="mini" id="themeBtn" title="切换亮色/暗色">🌙 暗色</button>
  <button class="mini" id="logout">退出</button>
</header>
<nav>
  <a href="#" data-tab="overview" class="on">概览</a>
  <a href="#" data-tab="services">服务</a>
  <a href="#" data-tab="plugins">插件</a>
  <a href="#" data-tab="firewall" data-plugin="firewall" hidden>防火墙</a>
  <a href="#" data-tab="nodes" data-plugin="nodes" hidden>节点</a>
  <a href="#" data-tab="logs">日志</a>
  <a href="#" data-tab="relay" data-plugin="easytier" hidden>EasyTier</a>
  <a href="#" data-tab="upgrade">升级</a>
  <a href="#" data-tab="settings">设置</a>
</nav>
<main>
<section id="tab-overview" class="on">
  <div class="grid">
    <div class="card"><h3>内存</h3><div class="big" id="memBig">-</div><div class="bar" id="memBar"><i style="width:0"></i></div><div class="small" id="memSmall">-</div></div>
    <div class="card"><h3>负载（1/5/15 分钟）</h3><div class="big" id="loadBig">-</div><div class="small" id="loadSmall">-</div></div>
    <div class="card"><h3>磁盘</h3><div class="big" id="diskBig">-</div><div class="bar" id="diskBar"><i style="width:0"></i></div><div class="small" id="diskSmall">-</div></div>
    <div class="card"><h3>运行时间</h3><div class="big" id="uptimeBig">-</div><div class="small" id="hostSmall">-</div></div>
    <div class="card"><h3>本机 IP</h3><div class="big" id="ipBig">-</div><div class="small" id="ipSmall">-</div></div>
    <div class="card" id="trCard" style="display:none"><h3>流量统计</h3><div class="big" id="trBig">-</div><div class="small" id="trSmall">-</div></div>
  </div>
  <h3 class="sec">服务状态</h3>
  <table><thead><tr><th>服务</th><th>状态</th><th>PID</th><th>内存</th></tr></thead><tbody id="svcMini"></tbody></table>
  <h3 class="sec">节点</h3>
  <table><thead><tr><th>协议</th><th>端口</th><th>状态</th></tr></thead><tbody id="nodeMini"></tbody></table>
</section>

<section id="tab-services">
  <h2>服务</h2>
  <p class="small muted">只列出面板自身与<b>已安装插件</b>声明的服务；插件未安装则不占位。启停通常由插件页统一管理。</p>
  <table><thead><tr><th>服务</th><th>所属插件</th><th>状态</th><th>PID</th><th>内存</th><th>操作</th></tr></thead><tbody id="svcRows"></tbody></table>
</section>

<section id="tab-plugins">
  <h2>插件管理</h2>
  <p class="small muted">面板只做服务器管理（资源、服务、网络、账号）。节点、Argo、WARP、EasyTier 等都是插件：安装后才会出现对应菜单，卸载后菜单自动消失。卸载会停止服务并删除其配置与数据，需输入插件 ID 确认。</p>
  <h3 class="sec">已安装</h3>
  <div class="grid" id="pluginGrid"><div class="card"><div class="small muted">加载中…</div></div></div>
  <h3 class="sec">插件市场</h3>
  <p class="small muted">仓库内置插件；把插件目录放进 <code>plugins/&lt;id&gt;/plugin.json</code> 后刷新即可出现在这里。</p>
  <div class="grid" id="marketGrid"></div>
  <h3 class="sec">插件日志</h3>
  <div class="row">
    <select id="pluginLogSel"></select>
    <select id="pluginLogLines"><option>60</option><option selected>200</option><option>500</option></select>
    <button class="mini" id="pluginLogBtn">刷新</button>
    <span class="small muted" id="pluginLogMeta"></span>
  </div>
  <pre id="pluginLog">-</pre>
  <h3 class="sec">操作输出</h3>
  <pre id="pluginOut">-</pre>
</section>

<section id="tab-relay">
  <h2>EasyTier 中继</h2>
  <div id="relayGate" class="card" style="display:none">
    <h3>未安装</h3>
    <p class="small muted" id="relayGateMsg">-</p>
    <div class="row" style="margin-top:10px">
      <div class="field"><label>中继端口（TCP+UDP）</label><input id="etInstallPort" type="number" value="30168" min="1" max="65535"></div>
      <button class="primary" id="etInstallBtn">安装 EasyTier</button>
    </div>
    <pre id="etInstallLog" style="display:none;margin-top:12px">-</pre>
  </div>

  <div id="relayMain" style="display:none">
    <div class="grid">
      <div class="card"><h3>核心状态</h3><div class="big" id="etState">-</div><div class="small" id="etPid">-</div></div>
      <div class="card"><h3>虚拟 IP / NAT</h3><div class="big" id="etIp">-</div><div class="small" id="etNat">-</div></div>
      <div class="card"><h3>对端 / 连接</h3><div class="big" id="etPeers">-</div><div class="small" id="etConns">-</div></div>
      <div class="card"><h3>流量（收 / 发）</h3><div class="big" id="etRx">-</div><div class="small" id="etTx">-</div></div>
    </div>
    <div class="row" style="margin-top:12px">
      <button class="primary mini" id="etStart">启动</button>
      <button class="mini" id="etRestart">重启</button>
      <button class="danger mini" id="etStop">停止</button>
      <button class="mini" id="etRefresh">刷新</button>
      <span class="spacer"></span><span class="small muted" id="etMeta"></span>
    </div>

    <h3 class="sec">对端</h3>
    <table><thead><tr><th>主机</th><th>虚拟 IP</th><th>延迟</th><th>丢包</th><th>收</th><th>发</th><th>NAT</th><th>版本</th></tr></thead><tbody id="etPeerRows"></tbody></table>

    <h3 class="sec">路由</h3>
    <table><thead><tr><th>虚拟 IP</th><th>主机</th><th>代理网段</th><th>下一跳</th><th>跳数</th><th>延迟</th></tr></thead><tbody id="etRouteRows"></tbody></table>

    <h3 class="sec">网络流量</h3>
    <table><thead><tr><th>网络</th><th>接收</th><th>发送</th><th>转发</th><th>自身收</th><th>自身发</th></tr></thead><tbody id="etNetRows"></tbody></table>

    <h3 class="sec">监听端口（/proc 实测）</h3>
    <div class="row" id="etPortTags"><span class="small muted">-</span></div>

    <h3 class="sec">当前连接</h3>
    <table><thead><tr><th>远端</th><th>状态</th><th>本地</th></tr></thead><tbody id="etConnRows"></tbody></table>

    <h3 class="sec">接入模板</h3>
    <p class="small muted">在客户端机器上执行即可接入本中继（需先在参数里填对外域名或公网 IP）。</p>
    <div id="etTemplates"><span class="small muted">-</span></div>

    <h3 class="sec">自检</h3>
    <div class="row"><button class="mini" id="etHealthBtn">运行自检</button><span class="small muted" id="etHealthMeta"></span></div>
    <table><thead><tr><th>检查项</th><th>结果</th><th>详情</th></tr></thead><tbody id="etHealthRows"><tr><td colspan="3" class="muted">点「运行自检」</td></tr></tbody></table>

    <h3 class="sec">进程</h3>
    <table><thead><tr><th>进程</th><th>状态</th><th>PID</th><th>内存</th><th>已运行</th></tr></thead><tbody id="etProcRows"></tbody></table>

    <h3 class="sec">组网配置</h3>
    <p class="small muted">中继模式只转发流量、不建 TUN；自定义组网可分配虚拟 IP、代理网段、接入对端，表单覆盖 easytier-core 官方全部组网参数；也可直接贴官方 TOML。</p>
    <div class="grid">
      <div class="field"><label>组网模式</label><select id="etMode"><option value="relay">中继（仅转发，默认）</option><option value="custom">自定义组网（建 TUN / 分配 IP）</option></select></div>
      <div class="field"><label>主机名</label><input id="etHost"></div>
      <div class="field"><label>网络名称</label><input id="etNetName"></div>
      <div class="field"><label>网络密钥</label><input id="etNetSecret" type="password" autocomplete="new-password" placeholder="留空不修改"></div>
      <div class="field"><label>转发白名单</label><input id="etWhitelist" placeholder="* 或 net1,net2"></div>
      <div class="field"><label>监听端口（TCP+UDP）</label><input id="etPort" type="number" min="1" max="65535"></div>
      <div class="field"><label>RPC 端口</label><input id="etRpc" placeholder="127.0.0.1:15888"></div>
      <div class="field"><label>对外域名（接入模板用）</label><input id="etPublicDomain" placeholder="例如 relay.example.com"></div>
      <div class="field"><label>对外 IP（接入模板用）</label><input id="etPublicIp" placeholder="可留空"></div>
      <div class="field"><label>额外参数（空格分隔）</label><input id="etExtra" placeholder="可选"></div>
    </div>
    <div class="row">
      <label class="small muted"><input type="checkbox" id="etTcp" style="width:14px;height:14px;vertical-align:-2px"> 监听 TCP</label>
      <label class="small muted"><input type="checkbox" id="etUdp" style="width:14px;height:14px;vertical-align:-2px"> 监听 UDP</label>
      <label class="small muted"><input type="checkbox" id="etNoTun" style="width:14px;height:14px;vertical-align:-2px"> 不创建 TUN（仅转发）</label>
    </div>
    <div id="etAdv"></div>
    <details style="margin-top:10px"><summary class="small muted">高级：官方 TOML 配置（填写后优先于上面的表单）</summary>
      <p class="small muted">直接粘贴 easytier-core 官方配置文件全文；留空则使用表单参数。保存时会写入 data/custom.toml（600）并以 --config-file 启动。</p>
      <textarea id="etToml" rows="12" spellcheck="false" style="width:100%;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px"></textarea>
      <div class="row"><button class="mini" id="etTomlParse">解析到表单</button><span class="small muted" id="etTomlMeta">把官方 TOML 反向填入上面的表单，可视化改完再保存</span></div>
    </details>
    <div class="row">
      <button class="primary" id="etSave">保存参数</button>
      <button class="mini" id="etApply">保存并重启</button>
      <span class="small muted">保存后需重启核心生效</span>
    </div>

    <h3 class="sec">启动参数</h3>
    <pre id="etArgs">-</pre>

    <h3 class="sec">日志</h3>
    <div class="row">
      <select id="etLogSrc"><option value="core">core.log</option></select>
      <select id="etLogLines"><option>60</option><option selected>200</option><option>500</option></select>
      <button class="mini" id="etLoadLog">刷新</button>
      <span class="small muted" id="etLogMeta"></span>
    </div>
    <pre id="etLog">-</pre>
  </div>
</section>

<section id="tab-nodes">
  <h2>节点与订阅</h2>
  <div class="row"><button id="refreshNodes" class="mini">刷新</button><span class="small muted" id="nodeMeta"></span></div>
  <h3 class="sec">订阅地址</h3>
  <div id="subBox"></div>
  <h3 class="sec">分享链接</h3>
  <pre id="linksBox">-</pre>
</section>

<section id="tab-firewall">
  <h2>防火墙</h2>
  <p class="small muted">自实现端口防火墙（iptables 内核接口，不依赖 firewalld/ufw/宝塔）：只维护自有链 AMS_FW，默认拒绝时仅放行清单与基础保护端口可达。SSH 与当前面板端口始终保留，规则一次写入内核，零常驻。</p>
  <div class="grid">
    <div class="card"><h3>状态</h3><div class="big" id="fwState">-</div><div class="small" id="fwMeta">-</div><div class="small muted" style="margin-top:2px" id="fwTune">-</div></div>
    <div class="card"><h3>默认策略</h3>
      <div class="row" style="margin-top:2px"><select id="fwMode"><option value="deny">拒绝（仅放行清单）</option><option value="allow">允许（仅封禁清单）</option></select><button class="mini" id="fwModeBtn">切换</button></div>
      <div class="small muted" id="fwModeHint">拒绝模式：未列出的端口全部丢弃，封禁清单优先级最高；允许模式：只丢弃封禁清单中的端口。</div>
    </div>
  </div>
  <div class="row" style="margin-top:12px">
    <button class="primary" id="fwAuto">一键放行插件端口</button>
    <button class="mini" id="fwPrune" title="移除无声明、无监听的历史放行项">清理残留</button>
    <button class="mini" id="fwEnable">启用</button>
    <button class="mini" id="fwDisable">停用</button>
    <button class="mini" id="fwRefresh">刷新</button>
    <span class="small muted" id="fwMsg"></span>
  </div>
  <h3 class="sec">暴露端口</h3>
  <table><thead><tr><th>端口</th><th>协议</th><th>来源</th><th>监听</th><th>状态</th><th>操作</th></tr></thead><tbody id="fwRows"></tbody></table>
  <div class="row" style="margin-top:8px">
    <input id="fwAddSpec" placeholder="端口/协议，如 8080/tcp 或 8000-8010/udp，可加 @CIDR 限制来源">
    <button class="mini" id="fwAddAllow">放行</button>
    <button class="mini danger" id="fwAddDeny">封禁</button>
  </div>
  <h3 class="sec">规则快照（AMS_FW）</h3>
  <pre id="fwRules">-</pre>
</section>

<section id="tab-logs">
  <h2>日志</h2>
  <div class="row">
    <select id="logName"></select>
    <select id="logLines"><option>60</option><option selected>120</option><option>300</option></select>
    <button id="loadLogs" class="mini">刷新</button>
    <span class="small muted" id="logMeta"></span>
  </div>
  <pre id="logBox">加载中…</pre>
</section>

<section id="tab-install">
  <h2 id="installTitle">安装插件</h2>
  <p class="small muted" id="installHint">表单由插件清单声明，面板统一渲染与校验。</p>
  <div id="installCaps" class="small muted" style="margin-bottom:10px"></div>
  <div class="grid" id="installForm"></div>
  <div class="row" style="margin-top:14px">
    <button class="primary" id="installBtn">开始安装</button>
    <button class="mini" id="installCancel">返回</button>
    <span class="small muted" id="installMeta"></span>
  </div>
  <h3 class="sec">安装日志</h3>
  <pre id="installLog">-</pre>
</section>

<section id="tab-psettings">
  <h2 id="psettingsTitle">插件参数</h2>
  <p class="small muted" id="psettingsHint">参数保存到插件自己的 env 文件（600），保存后按插件声明自动重载。</p>
  <div class="grid" id="psettingsForm"></div>
  <div class="row" style="margin-top:14px">
    <button class="primary" id="psettingsSave">保存</button>
    <button class="mini" id="psettingsBack">返回插件</button>
    <span class="small muted" id="psettingsMeta"></span>
  </div>
  <h3 class="sec">输出</h3>
  <pre id="psettingsOut">-</pre>
</section>

<section id="tab-upgrade">
  <h2>升级</h2>
  <p class="small muted">面板与插件从同一个源升级（官方上游 / 自定义源 / 离线目录）。只替换程序文件：<code>/etc/ams</code> 下的配置、面板密码、插件 env 与数据不受影响；插件服务升级后自动重启，面板升级后自动重启面板。</p>
  <div class="card">
    <h3>面板与源</h3>
    <div class="row">
      <select id="upSource"></select>
      <button class="mini" id="upCheck">检查更新</button>
      <button class="primary" id="upPanelBtn">升级面板并重启</button>
      <span class="small muted" id="upPanelMeta">当前 -</span>
    </div>
    <div class="small muted" id="upSourceHint" style="margin-top:8px"></div>
  </div>
  <h3 class="sec">插件</h3>
  <table><thead><tr><th>插件</th><th>当前</th><th>最新</th><th>状态</th><th>操作</th></tr></thead><tbody id="upRows"></tbody></table>
  <div class="row" style="margin-top:8px">
    <button class="primary" id="upAllBtn">升级全部插件</button>
    <span class="small muted" id="upMsg"></span>
  </div>
  <h3 class="sec">升级日志</h3>
  <pre id="upLog">-</pre>
</section>

<section id="tab-settings">
  <h2>设置</h2>
  <div class="card">
    <h3>修改面板密码</h3>
    <div class="field"><label>原密码</label><input id="oldPass" type="password" autocomplete="current-password"></div>
    <div class="field"><label>新密码（至少 8 位）</label><input id="newPass" type="password" autocomplete="new-password"></div>
    <button class="primary" id="savePass">保存</button>
  </div>
  <div class="card">
    <h3>二步验证（TOTP）</h3>
    <p class="small muted">给登录加一道动态验证码。任何 TOTP 验证器都能用（Google Authenticator / 1Password / Aegis / 微软 Authenticator）。密钥存在 <code>/etc/ams/panel-totp.json</code>（600）。</p>
    <div id="totpBody"><span class="small muted">读取中…</span></div>
  </div>
  <div class="card">
    <h3>订阅对外地址</h3>
    <p class="small muted">客户端拉取订阅用的地址。服务器 IP 被墙、或经 Cloudflare 隧道/代理访问时，填对外域名（如 <code>https://ams.example.com</code>）；留空则用浏览器当前访问的主机名。</p>
    <div class="field"><label>对外地址</label><input id="subBase" placeholder="https://ams.example.com"></div>
    <button class="primary" id="saveSubBase">保存</button>
    <div class="small muted" id="subBaseHint"></div>
  </div>
  <div class="card">
    <h3>内核源</h3>
    <p class="small muted">安装插件时下载内核的来源，仅公开仓库。</p>
    <div id="srcForm"></div>
    <button class="primary" id="saveSources">保存</button>
    <div class="small muted" id="srcHint"></div>
  </div>
  <h3 class="sec">运行信息</h3>
  <pre id="settingsBox">-</pre>
</section>
</main>
<div class="toast" id="toast"></div>
<script>
const CSRF="__CSRF__";
const $=s=>document.querySelector(s);
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let lastStatus=null, jobTimer=null;

// ---------------- 通用表单渲染：schema + show_if 级联（插件安装表单与设置页共用） ----------------
function formVisible(f, vals){
  const c=f.show_if;
  if(!c)return true;
  const v=vals[c.key]==null?"":String(vals[c.key]);
  if(c.in)return c.in.map(String).indexOf(v)>=0;
  if(c.not_in)return c.not_in.map(String).indexOf(v)<0;
  if(c.equals!==undefined)return v===String(c.equals);
  return true;
}
function renderForm(host, fields, values, opts){
  opts=opts||{};
  fields=fields||[];
  const state=Object.assign({},values||{});
  function html(f){
    const key=esc(f.key), label=esc(f.label||f.key);
    const hint=f.hint?` <span class="small muted">${esc(f.hint)}</span>`:"";
    if(f.type==="protocols")
      return `<div class="field" style="grid-column:1/-1"><label>${label}${hint}</label><div data-custom="${key}"></div></div>`;
    if(f.type==="select"){
      const cur=state[f.key]==null?(f.default==null?"":f.default):state[f.key];
      const os=(f.options||[]).map(o=>`<option value="${esc(o.value)}"${String(o.value)===String(cur)?" selected":""}>${esc(o.label)}</option>`).join("");
      return `<div class="field"><label>${label}${hint}</label><select data-f="${key}">${os}</select></div>`;
    }
    const type=f.type==="password"?"password":f.type==="number"?"number":"text";
    const attrs=[`data-f="${key}"`,`type="${type}"`,`value="${esc(state[f.key]==null?(f.default==null?"":f.default):state[f.key])}"`];
    if(f.type==="number"){attrs.push(`min="${f.min??1}"`,`max="${f.max??65535}"`);}
    if(f.placeholder)attrs.push(`placeholder="${esc(f.placeholder)}"`);
    if(f.readonly)attrs.push("readonly");
    return `<div class="field"><label>${label}${hint}</label><input ${attrs.join(" ")}></div>`;
  }
  host.innerHTML=fields.map(html).join("");
  fields.forEach((f,i)=>{
    const row=host.children[i];
    if(!row)return;
    const el=row.querySelector(`[data-f="${f.key}"]`);
    if(el){
      const sync=()=>{state[f.key]=el.value;refresh();};
      el.oninput=sync;el.onchange=sync;
    }
    const box=row.querySelector(`[data-custom="${f.key}"]`);
    if(box&&opts.custom)opts.custom(f,box,state,()=>refresh());
  });
  function refresh(){
    fields.forEach((f,i)=>{const row=host.children[i];if(row)row.style.display=formVisible(f,state)?"":"none";});
    if(opts.onChange)opts.onChange(state);
  }
  refresh();
  return {state:state, fields:fields, refresh:refresh, values:()=>Object.assign({},state)};
}

function formMissing(ctl,opts){
  opts=opts||{};
  if(!ctl||!ctl.fields)return "";
  for(const f of ctl.fields){
    if(f.type==="protocols")continue;
    if(!f.required)continue;
    if(opts.skipPassword&&f.type==="password")continue;
    if(typeof formVisible==="function"&&!formVisible(f,ctl.state))continue;
    const v=String(ctl.state[f.key]==null?(f.default==null?"":f.default):ctl.state[f.key]).trim();
    if(!v)return f.label||f.key;
  }
  return "";
}
function toast(msg,ms=2600){const t=$("#toast");t.textContent=msg;t.classList.add("on");clearTimeout(t._t);t._t=setTimeout(()=>t.classList.remove("on"),ms);}
async function fetchR(path,opts){
  // 网络层抖动（代理/高负载主机）会让 fetch 直接抛 TypeError；重试两次再放弃
  let last;
  for(let i=0;i<3;i++){
    try{return await fetch(path,opts);}
    catch(e){last=e;if(i<2)await new Promise(r=>setTimeout(r,600*(i+1)));}
  }
  throw last;
}
async function api(path,opts={}){
  opts.headers=Object.assign({},opts.headers||{});
  if(opts.method&&opts.method!=="GET") opts.headers["X-CSRF"]=CSRF;
  if(opts.body&&typeof opts.body!=="string"){opts.headers["Content-Type"]="application/json";opts.body=JSON.stringify(opts.body);}
  const r=await fetchR(path,opts);
  if(r.status===401){location="/login";throw new Error("未登录");}
  const txt=await r.text();
  let data; try{data=JSON.parse(txt);}catch(e){data=txt;}
  if(!r.ok) throw new Error((data&&data.error)||txt||("HTTP "+r.status));
  return data;
}
function fmtBytes(kb){if(!kb)return"0 MB";const mb=kb/1024;return mb>=1024?(mb/1024).toFixed(1)+" GB":mb.toFixed(0)+" MB";}
function fmtDur(sec){sec=Math.max(0,sec|0);const d=Math.floor(sec/86400),h=Math.floor(sec%86400/3600),m=Math.floor(sec%3600/60);return d?`${d}天 ${h}小时`:(h?`${h}小时 ${m}分`:`${m}分钟`);}
function stateDot(s){const ok=["active","running","active (running)"].includes(s);const bad=["failed","inactive","dead"].includes(s);return `<span class="dot ${ok?"ok":bad?"bad":"warn"}"></span>${esc(s)}`;}

// ---- 主题：默认亮色，暗色存 localStorage
function paintTheme(){const b=document.getElementById("themeBtn");if(b)b.textContent=document.documentElement.dataset.theme==="dark"?"☀️ 亮色":"🌙 暗色";}
paintTheme();
document.getElementById("themeBtn").onclick=()=>{
  const dark=document.documentElement.dataset.theme==="dark";
  const t=dark?"light":"dark";
  try{localStorage.setItem("ams-theme",t);}catch(e){}
  document.documentElement.dataset.theme=dark?"":"dark";
  paintTheme();
};

// ---- 插件管理（面板只做服务器管理，业务能力全部插件化）
const PLUGIN_VERBS={install:["primary","安装"],start:["","启动"],restart:["","重启"],stop:["","停止"],uninstall:["danger","卸载"]};
let PLUGINS=[];
function escAttr(x){return esc(x);}
function pluginButtons(p){
  const btns=(p.actions||[]).map(a=>{
    const m=PLUGIN_VERBS[a]||["",a];
    const off=a==="install"&&p.blocked;
    return `<button class="mini ${m[0]}" data-pid="${escAttr(p.id)}" data-pact="${a}" data-plabel="${escAttr(p.name)}"${off?" disabled title=\""+escAttr(p.blocked)+"\"":""}>${m[1]}</button>`;
  });
  if(p.installed&&p.has_settings)
    btns.unshift(`<button class="mini" data-pid="${escAttr(p.id)}" data-pact="settings" data-plabel="${escAttr(p.name)}">参数</button>`);
  return btns.join(" ")||`<span class="small muted">无可用操作</span>`;
}
function pluginCard(p){
  const dot=p.running?"ok":p.installed?"warn":"bad";
  const state=p.running?"运行中":p.installed?"已安装 · 未运行":"未安装";
  const meta=[p.version?"v"+p.version:"",p.rss_kb?fmtBytes(p.rss_kb):""].filter(Boolean).join(" · ");
  const caps=(p.capabilities||[]).map(c=>`<span class="tag">${esc(c)}</span>`).join(" ");
  const block=p.blocked?`<div class="small" style="margin-top:2px;color:#b45309">${esc(p.blocked)}</div>`:"";
  const trs=(p.id==="traffic"&&p.installed&&lastStatus&&lastStatus.traffic&&lastStatus.traffic.installed)?lastStatus.traffic:null;
  const trLine=trs?`<div class="small" style="margin-top:2px">\u7d2f\u8ba1\u6536 ${fmtBytes(trs.total_rx/1024)} \u00b7 \u53d1 ${fmtBytes(trs.total_tx/1024)}${trs.updated?" \u00b7 \u66f4\u65b0\u4e8e "+new Date(trs.updated*1000).toLocaleTimeString():""}</div>`:"";
  return `<div class="card">
    <h3>${esc(p.name)}</h3>
    <div class="big"><span class="dot ${dot}"></span>${state}</div>
    <div class="small">${esc(p.summary||"")}</div>
    <div class="small muted" style="margin-top:2px">${esc(p.description||"")}</div>
    <div class="small muted" style="margin-top:2px">${esc(meta)}</div>
    ${trLine}
    ${(p.installed&&p.has_stats)?`<div class="small" style="margin-top:2px;white-space:pre-line" id="pstat-${p.id}">\u72b6\u6001\u8bfb\u53d6\u4e2d\u2026</div>`:""}
    ${caps?`<div class="small" style="margin-top:6px">${caps}</div>`:""}
    ${block}
    <div class="row" style="margin-top:10px">${pluginButtons(p)}</div>
  </div>`;
}
function applyPluginTabs(){
  document.querySelectorAll("nav a[data-plugin]").forEach(a=>{
    const p=PLUGINS.find(x=>x.id===a.dataset.plugin);
    const tabs=(p&&p.panel_tabs)||[];
    const show=!!(p&&p.installed&&tabs.some(t=>t.id===a.dataset.tab));
    a.hidden=!show;
    if(!show&&a.classList.contains("on"))setTab("plugins");
  });
  // 插件自带 UI：面板只挂一个同源 iframe，页面内容全部在插件目录里，核心零改动
  document.querySelectorAll("nav a[data-dyn],main section[data-dyn]").forEach(n=>n.remove());
  const nav=document.querySelector("nav"), main=document.querySelector("main");
  if(!nav||!main)return;
  PLUGINS.filter(p=>p.installed).forEach(p=>{
    (p.panel_tabs||[]).filter(t=>t&&t.ui_url&&t.key).forEach(t=>{
      const cur=document.querySelector(`nav a[data-tab="${t.key}"]`);
      if(cur)return;
      const a=document.createElement("a");
      a.href="#"; a.dataset.tab=t.key; a.dataset.dyn="1"; a.textContent=t.label||t.id;
      a.onclick=e=>{e.preventDefault();setTab(t.key);};
      nav.appendChild(a);
      const sec=document.createElement("section");
      sec.id="tab-"+t.key; sec.dataset.dyn="1"; sec.className="plugui";
      const fr=document.createElement("iframe");
      fr.title=(p.name||p.id)+" · "+(t.label||t.id);
      fr.dataset.src=t.ui_url+(t.ui_url.indexOf("?")>=0?"&":"?")+"plugin="+encodeURIComponent(p.id);
      fr.setAttribute("allow","clipboard-write");
      sec.appendChild(fr);
      main.appendChild(sec);
    });
  });
}
function fillPluginLogs(){
  const sel=document.getElementById("pluginLogSel");
  if(!sel)return;
  const opts=[];
  PLUGINS.filter(p=>p.installed).forEach(p=>{
    (p.logs||[]).forEach((l,i)=>opts.push(`<option value="${escAttr(p.id)}:${i}">${esc(p.name)} · ${esc(l.label)}</option>`));
  });
  sel.innerHTML=opts.join("")||`<option value="">暂无插件日志</option>`;
}
function renderPlugins(d){
  PLUGINS=d.items||[];
  const grid=document.getElementById("pluginGrid");
  const market=document.getElementById("marketGrid");
  const installed=PLUGINS.filter(p=>p.installed);
  const rest=PLUGINS.filter(p=>!p.installed);
  grid.innerHTML=installed.map(pluginCard).join("")||`<div class="card"><div class="small muted">还没有安装任何插件</div></div>`;
  market.innerHTML=rest.map(pluginCard).join("")||`<div class="card"><div class="small muted">全部已安装</div></div>`;
  document.querySelectorAll("#pluginGrid button[data-pid],#marketGrid button[data-pid]").forEach(b=>{
    b.onclick=()=>pluginClick(b.dataset.pid,b.dataset.pact,b.dataset.plabel);
  });
  applyPluginTabs();
  fillPluginLogs();
  fillPluginStats();
}
async function fillPluginStats(){
  const list=(PLUGINS||[]).filter(p=>p.installed&&p.has_stats);
  await Promise.all(list.map(async p=>{
    const el=document.getElementById("pstat-"+p.id);
    if(!el)return;
    try{
      const d=await api("/api/plugin/stats?id="+encodeURIComponent(p.id));
      el.textContent=d.text||"\u6682\u65e0\u8f93\u51fa";
    }catch(e){el.textContent="\u72b6\u6001\u8bfb\u53d6\u5931\u8d25\uff1a"+e.message;}
  }));
}
async function loadPlugins(){
  try{renderPlugins(await api("/api/plugins"));}catch(e){toast("插件列表读取失败："+e.message);}
}
async function loadPluginLog(){
  const sel=document.getElementById("pluginLogSel");
  if(!sel||!sel.value){document.getElementById("pluginLog").textContent="没有可查看的插件日志";return;}
  const [pid,idx]=sel.value.split(":");
  const lines=document.getElementById("pluginLogLines").value;
  document.getElementById("pluginLogMeta").textContent="加载中…";
  try{
    const d=await api(`/api/plugin/logs?id=${encodeURIComponent(pid)}&i=${idx}&lines=${lines}`);
    document.getElementById("pluginLog").textContent=d.text||"（空）";
    document.getElementById("pluginLogMeta").textContent=d.label+" · "+new Date().toLocaleTimeString();
  }catch(e){
    document.getElementById("pluginLog").textContent="读取失败："+e.message;
    document.getElementById("pluginLogMeta").textContent="";
  }
}
async function pluginClick(pid,action,label){
  const p=PLUGINS.find(x=>x.id===pid);
  if(!p)return;
  const out=document.getElementById("pluginOut");
  if(action==="install"){openInstall(pid);return;}
  if(action==="settings"){openPluginSettings(pid);return;}
  const verb=PLUGIN_VERBS[action]?PLUGIN_VERBS[action][1]:action;
  if(action==="uninstall"){
    const typed=prompt(`卸载「${label}」会停止服务并删除其配置与数据。\n\n请输入插件 ID ${pid} 确认：`);
    if(typed===null)return;
    if(typed.trim()!==pid){toast("确认词不匹配，已取消");return;}
    if(!confirm(`最后确认：立即卸载「${label}」？此操作不可撤销。`))return;
  }else if(!confirm(`确定${verb}「${label}」？`))return;
  out.textContent="执行中…";
  try{
    const r=await api("/api/plugin",{method:"POST",body:{name:pid,action,confirm:action==="uninstall"?pid:""}});
    out.textContent=r.output||"完成";
    if(r.items)renderPlugins({items:r.items});
    toast(r.ok?verb+"完成":verb+"失败，见输出");
    loadStatus();
  }catch(e){
    out.textContent="失败："+e.message;
    toast("失败："+e.message);
  }
}
document.getElementById("pluginLogBtn").onclick=loadPluginLog;
document.getElementById("pluginLogSel").onchange=loadPluginLog;
document.getElementById("pluginLogLines").onchange=loadPluginLog;

// ---- 插件参数（settings）：渲染/保存都走通用表单
let PSETTINGS={pid:"",ctl:null,kind:""};
async function openPluginSettings(pid){
  const out=document.getElementById("psettingsOut");
  out.textContent="-";
  try{
    const d=await api("/api/plugin/settings?id="+encodeURIComponent(pid));
    PSETTINGS.pid=pid;
    document.getElementById("psettingsTitle").textContent="参数 · "+d.name;
    document.getElementById("psettingsHint").textContent=d.hint||"参数保存到插件自己的 env 文件（600），保存后按插件声明自动重载。";
    PSETTINGS.kind=d.kind||"";
    PSETTINGS.ctl=renderForm(document.getElementById("psettingsForm"),d.form,d.values,{
      custom:(f,host,state,refresh)=>renderInstallProtos(host,state,refresh)
    });
    document.getElementById("psettingsMeta").textContent=d.file||"";
    document.getElementById("psettingsForm").dataset.pid=pid;
    setTab("psettings");
  }catch(e){toast("读取参数失败："+e.message);}
}
document.getElementById("psettingsSave").onclick=async()=>{
  if(!PSETTINGS.ctl||!PSETTINGS.pid)return;
  const out=document.getElementById("psettingsOut");
  const miss=formMissing(PSETTINGS.ctl,{skipPassword:true});
  if(miss){out.textContent="请先填写："+miss;toast("请先填写："+miss);return;}
  const vals=PSETTINGS.ctl.values();
  if(PSETTINGS.kind==="apply"){
    const protocols=[],ports={};
    document.querySelectorAll("#psettingsForm [data-key]").forEach(c=>{if(c.checked)protocols.push(c.dataset.key);});
    if(!protocols.length){out.textContent="至少选择一个节点";toast("至少选择一个节点");return;}
    protocols.forEach(k=>{const el=document.querySelector(`#psettingsForm input[data-port="${k}"]`);ports[k]=el?el.value:"";});
    vals.protocols=protocols;vals.ports=ports;
  }
  out.textContent="保存中…";
  try{
    const r=await api("/api/plugin/settings",{method:"POST",body:{name:PSETTINGS.pid,values:vals}});
    out.textContent=r.output||"已保存";
    if(r.items)renderPlugins({items:r.items});
    if(r.job_source==="apply")startInstallJobPoll("/api/job","psettingsOut");
    toast(r.ok?(r.kind==="apply"?"正在重建节点":"参数已保存"):"保存失败，见输出");
  }catch(e){out.textContent="保存失败："+e.message;toast("保存失败："+e.message);}
};
document.getElementById("psettingsBack").onclick=()=>{loadPlugins();setTab("plugins");};

// ---- 防火墙（插件 firewall，规则由插件脚本维护）
let FW={installed:false};
function fwCellRow(p){
  const acts=[];
  if(!p.allowed)acts.push(`<button class="mini" data-fwact="allow" data-spec="${escAttr(p.spec)}">放行</button>`);
  else if(!p.safety)acts.push(`<button class="mini" data-fwact="unallow" data-spec="${escAttr(p.spec)}">移除</button>`);
  if(p.denied)acts.push(`<button class="mini" data-fwact="undeny" data-spec="${escAttr(p.spec)}">解封</button>`);
  else acts.push(`<button class="mini danger" data-fwact="deny" data-spec="${escAttr(p.spec)}">封禁</button>`);
  const lis=p.listening==="public"?`<span class="dot ok"></span>对外监听`:p.listening==="local"?`<span class="dot warn"></span>仅回环`:`<span class="dot"></span>未监听`;
  const tags=[];
  if(p.safety)tags.push(`<span class="tag">基础保护</span>`);
  else if(p.allowed)tags.push(`<span class="dot ok"></span>已放行`);
  else tags.push(`<span class="dot bad"></span>未放行`);
  if(p.denied)tags.push(`<span class="tag">已封禁</span>`);
  const scope=p.scope?`<div class="small muted">@${esc(p.scope)}</div>`:"";
  return `<tr><td><code>${esc(p.port)}</code></td><td>${esc(p.proto)}${scope}</td><td class="small">${esc(p.source||"-")}</td><td class="small">${lis}</td><td class="small">${tags.join(" ")}</td><td>${acts.join(" ")}</td></tr>`;
}
function renderFirewall(d){
  FW=d||{};
  const state=document.getElementById("fwState");
  if(!state)return;
  if(!FW.installed){
    state.textContent="未安装";
    document.getElementById("fwMeta").textContent="-";
    document.getElementById("fwTune").textContent="-";
    document.getElementById("fwRows").innerHTML='<tr><td colspan="6" class="muted">防火墙插件未安装</td></tr>';
    document.getElementById("fwRules").textContent="-";
    return;
  }
  const on=!!FW.enabled, act=!!FW.active;
  state.innerHTML=(on?'<span class="dot ok"></span>':'<span class="dot bad"></span>')+(on?'已启用':'已停用')+(on&&!act?'<div class="small muted">内核规则未生效</div>':"");
  document.getElementById("fwMeta").textContent=(FW.mode_label||"")+" · 后端 "+(FW.backend||"无")+" · 规则 "+(FW.rules_count||0)+" 条 · 系统 INPUT "+(FW.policy||"-")+(FW.ipv6_active?" · IPv6 已启用":"");
  document.getElementById("fwTune").textContent="已放行 "+(FW.ports_allowed||0)+" / "+(FW.ports_total||0)+" 个端口 · 对外监听 "+(FW.listening_public||0)+" 个"+(FW.stale_count?" · 残留放行 "+FW.stale_count+" 项（点「清理残留」）":"")+(FW.available?"":" · iptables 不可用");
  document.getElementById("fwMode").value=FW.mode||"deny";
  const rows=FW.ports||[];
  document.getElementById("fwRows").innerHTML=rows.map(fwCellRow).join("")||'<tr><td colspan="6" class="muted">暂无可展示的端口</td></tr>';
  document.querySelectorAll("#fwRows button[data-fwact]").forEach(b=>{b.onclick=()=>fwAction(b.dataset.fwact,{spec:b.dataset.spec});});
  document.getElementById("fwRules").textContent=(FW.rules||[]).join("\n")||"（无规则：未启用或尚未应用）";
}
async function loadFirewall(){
  try{renderFirewall(await api("/api/firewall"));}catch(e){toast("防火墙读取失败："+e.message);}
}
async function fwAction(action,extra){
  const msg=document.getElementById("fwMsg");
  if(msg)msg.textContent="执行中…";
  try{
    const r=await api("/api/firewall",{method:"POST",body:Object.assign({action},extra||{})});
    if(r.firewall)renderFirewall(r.firewall);
    const last=String(r.output||"").trim().split("\n").filter(Boolean).pop()||"";
    toast(r.ok?"操作完成"+(last?"："+last:""):"失败："+(last||r.error||""));
    if(msg)msg.textContent=r.ok?"操作完成："+(last||""):"失败："+(last||r.error||"");
    if(!r.ok)loadFirewall();
  }catch(e){toast("失败："+e.message);if(msg)msg.textContent="失败："+e.message;loadFirewall();}
}
document.getElementById("fwAuto").onclick=()=>fwAction("auto");
document.getElementById("fwPrune").onclick=()=>fwAction("prune");
document.getElementById("fwEnable").onclick=()=>fwAction("enable");
document.getElementById("fwDisable").onclick=()=>fwAction("disable");
document.getElementById("fwRefresh").onclick=loadFirewall;
document.getElementById("fwModeBtn").onclick=()=>fwAction("mode",{spec:document.getElementById("fwMode").value});
document.getElementById("fwAddAllow").onclick=()=>{const i=document.getElementById("fwAddSpec");if(!i.value.trim())return toast("请输入端口");fwAction("allow",{spec:i.value.trim()});i.value="";};
document.getElementById("fwAddDeny").onclick=()=>{const i=document.getElementById("fwAddSpec");if(!i.value.trim())return toast("请输入端口");fwAction("deny",{spec:i.value.trim()});i.value="";};

// ---- 升级（面板 + 插件；源与「设置 → 内核源」共用）
let UP={state:null,check:null,timer:null};
function upRender(){
  const st=UP.state||{},ck=UP.check||{},pl=ck.plugins||{};
  const meta=document.getElementById("upPanelMeta");
  if(meta)meta.textContent="当前 "+(st.current||"-")+(ck.panel?` · 最新 ${ck.panel.latest}${ck.panel.update?"（可升级）":"（已最新）"}`:"");
  const sel=document.getElementById("upSource");
  const src=st.sources||{};
  if(sel){
    const prev=sel.value;
    sel.innerHTML=(src.items||[]).map(s=>`<option value="${escAttr(s.id)}">${esc(s.label)}${s.ready?"":"（未配置）"}</option>`).join("");
    sel.value=prev||src.default||"upstream";
  }
  const item=((src.items||[]).find(x=>x.id===(sel&&sel.value)))||{};
  const hint=document.getElementById("upSourceHint");
  if(hint)hint.textContent=["源："+(item.label||"-"),item.detail||"",item.kind==="upstream"?"发布包：GitHub main 归档":(item.base?"位置："+item.base:"")].filter(Boolean).join(" · ");
  const rows=(st.plugins||[]).map(p=>{
    const c=pl[p.id],can=!!(c&&c.update);
    const latest=c?c.latest:'<span class="small muted">-</span>';
    const btn=`<button class="mini${can?" primary":""}" data-uppid="${escAttr(p.id)}">${can?"升级":"同步"}</button>`;
    return `<tr><td>${esc(p.name)}</td><td><code>${esc(p.version||"-")}</code></td><td>${c?"<code>"+esc(c.latest)+"</code>":latest}</td><td>${p.installed?'<span class="dot ok"></span>已安装':'<span class="dot"></span>未安装'}</td><td>${btn}</td></tr>`;
  }).join("");
  const body=document.getElementById("upRows");
  if(body){
    body.innerHTML=rows||'<tr><td colspan="5" class="muted">无插件</td></tr>';
    body.querySelectorAll("button[data-uppid]").forEach(b=>b.onclick=()=>upStart("plugin",{id:b.dataset.uppid}));
  }
}
async function upLoad(){
  try{
    UP.state=await api("/api/upgrade");
    upRender();
    const box=document.getElementById("upLog");
    if(box)box.textContent=UP.state.log||"-";
    if(UP.state.running)upPoll();
  }catch(e){toast("读取升级信息失败："+e.message);}
}
async function upCheck(){
  const src=document.getElementById("upSource").value;
  const msg=document.getElementById("upMsg");
  if(msg)msg.textContent="检查中…";
  try{
    UP.check=await api("/api/upgrade",{method:"POST",body:{action:"check",source:src}});
    upRender();
    const up=(UP.check.panel&&UP.check.panel.update)?"面板有新版本":(Object.values(UP.check.plugins||{}).filter(x=>x.update).length+" 个插件有新版本");
    if(msg)msg.textContent="检查完成："+up;
  }catch(e){if(msg)msg.textContent="";toast("检查失败："+e.message);}
}
function upPoll(){
  if(UP.timer)return;
  UP.timer=setInterval(async()=>{
    try{
      const d=await api("/api/upgrade");
      UP.state=d;upRender();
      const box=document.getElementById("upLog");
      if(box)box.textContent=d.log||"-";
      if(!d.running){clearInterval(UP.timer);UP.timer=null;upLoad();}
    }catch(e){clearInterval(UP.timer);UP.timer=null;}
  },3000);
}
async function upStart(action,extra){
  const src=document.getElementById("upSource").value;
  const body=Object.assign({action,source:src},extra||{});
  if(action==="panel"||action==="all"){
    if(!confirm("升级面板会替换程序文件并重启面板，页面会短暂中断，继续？"))return;
  }
  const msg=document.getElementById("upMsg");
  if(msg)msg.textContent="启动中…";
  try{
    const r=await api("/api/upgrade",{method:"POST",body});
    toast(r.output||"已启动");
    if(msg)msg.textContent=r.output||"已启动";
    upPoll();
    if(action==="panel"||action==="all")setTimeout(()=>location.reload(),15000);
  }catch(e){if(msg)msg.textContent="";toast("升级失败："+e.message);}
}
document.getElementById("upCheck").onclick=upCheck;
document.getElementById("upPanelBtn").onclick=()=>upStart("panel");
document.getElementById("upAllBtn").onclick=()=>upStart("plugins");
document.getElementById("upSource").onchange=()=>{UP.check=null;upRender();};

function setTab(name){
  document.querySelectorAll("nav a").forEach(a=>a.classList.toggle("on",a.dataset.tab===name));
  document.querySelectorAll("main section").forEach(s=>s.classList.toggle("on",s.id==="tab-"+name));
  const host=document.getElementById("tab-"+name);
  if(host&&host.dataset.dyn==="1"){
    const fr=host.querySelector("iframe");
    if(fr&&!fr.getAttribute("src"))fr.setAttribute("src",fr.dataset.src);
  }
  if(name==="logs")loadLogs();
  if(name==="nodes")loadNodes();
  if(name==="settings")loadSettings();
  if(name==="plugins")loadPlugins();
  if(name==="relay")loadRelay();
  if(name==="firewall")loadFirewall();
  if(name==="upgrade")upLoad();
}
document.querySelectorAll("nav a").forEach(a=>a.onclick=e=>{e.preventDefault();if(a.hidden)return;setTab(a.dataset.tab);});

async function loadStatus(){
  let d;
  try{d=await api("/api/status");}catch(e){$("#statePill").className="pill bad";$("#statePill").textContent="断开";return;}
  lastStatus=d;
  $("#statePill").className="pill ok";$("#statePill").textContent="运行中";
  const m=d.memory,mb=m.total_kb/1024;
  $("#memBig").textContent=(m.used_kb/1024).toFixed(0)+" / "+mb.toFixed(0)+" MB";
  $("#memSmall").textContent=m.percent+"% 已用 · 可用 "+fmtBytes(m.available_kb);
  const bar=$("#memBar");bar.classList.toggle("warn",m.percent>85);bar.querySelector("i").style.width=Math.min(100,m.percent)+"%";
  $("#loadBig").textContent=d.load.join("  ");
  $("#loadSmall").textContent="1 / 5 / 15 分钟平均";
  $("#diskBig").textContent=fmtBytes(d.disk.used/1024)+" / "+fmtBytes(d.disk.total/1024);
  $("#diskSmall").textContent=d.disk.percent+"% 已用 · 剩余 "+fmtBytes(d.disk.free/1024);
  $("#diskBar").querySelector("i").style.width=d.disk.percent+"%";
  $("#uptimeBig").textContent=fmtDur(d.uptime);
  $("#hostSmall").textContent=d.host+" · "+d.kernel;
  $("#ipBig").textContent=d.public_ip||"检测中…";
  $("#ipSmall").textContent="内网 "+(((d.ips||[]).join(" · "))||d.ip||"-");
  const tr=d.traffic||{};
  const trCard=document.getElementById("trCard");
  if(trCard){
    if(tr.installed){
      trCard.style.display="";
      $("#trBig").textContent="\u2193 "+fmtBytes(tr.total_rx/1024)+"\u3000\u2191 "+fmtBytes(tr.total_tx/1024);
      const up=tr.updated?new Date(tr.updated*1000).toLocaleTimeString():"\u5c1a\u672a\u91c7\u6837";
      $("#trSmall").textContent="\u7d2f\u8ba1\u6536\u53d1 \u00b7 \u6bcf "+(tr.every||"-")+" \u5206\u949f\u91c7\u6837 \u00b7 "+up;
    }else{
      trCard.style.display="none";
    }
  }
  $("#svcMini").innerHTML=d.services.map(s=>svcRow(s,false)).join("")||`<tr><td colspan="4" class="muted">暂无服务</td></tr>`;
  $("#svcRows").innerHTML=d.services.map(s=>svcRow(s,true)).join("")||`<tr><td colspan="6" class="muted">暂无服务</td></tr>`;
  $("#nodeMini").innerHTML=d.protocols.filter(p=>p.enabled).map(p=>`<tr><td>${esc(p.label)}</td><td><code>${esc(p.port)}</code></td><td><span class="dot ok"></span>已启用</td></tr>`).join("")||`<tr><td colspan="3" class="muted">尚未部署</td></tr>`;
  $("#svcRows").querySelectorAll("button[data-svc]").forEach(b=>b.onclick=()=>svcAction(b.dataset.svc,b.dataset.act));
  fillLogOptions(d.services);
  if(d.job&&d.job.running)startJobPoll();
}
function svcRow(s,withActions){
  const owner=esc(s.plugin_name||(s.plugin==="core"?"面板":"插件"));
  const cells=[`<td>${esc(s.label)}</td>`];
  if(withActions)cells.push(`<td class="small muted">${owner}</td>`);
  cells.push(`<td>${stateDot(s.state)}</td>`,`<td>${s.pid||"-"}</td>`,`<td>${s.rss_kb?fmtBytes(s.rss_kb):"-"}</td>`);
  if(withActions){
    cells.push(`<td>${s.name==="panel"?'<span class="small muted">-</span>':
      `<button class="mini" data-svc="${esc(s.name)}" data-act="restart">重启</button> <button class="mini" data-svc="${esc(s.name)}" data-act="stop">停止</button> <button class="mini" data-svc="${esc(s.name)}" data-act="start">启动</button>`}</td>`);
  }
  return "<tr>"+cells.join("")+"</tr>";
}
function fillLogOptions(services){
  const sel=document.getElementById("logName");
  if(!sel||!services)return;
  const cur=sel.value;
  sel.innerHTML=services.map(s=>`<option value="${esc(s.name)}">${esc(s.label)}</option>`).join("");
  if(cur&&services.some(s=>s.name===cur))sel.value=cur;
}
async function svcAction(name,action){
  if(!confirm(`确定 ${action} ${name}？`))return;
  try{const r=await api("/api/service",{method:"POST",body:{name,action}});toast(r.ok?"操作完成":("失败："+(r.output||r.error)));}catch(e){toast("失败："+e.message);}
  loadStatus();
}
async function loadNodes(){
  try{
    const d=await api("/api/nodes");
    const stamp=d.updated?new Date(d.updated*1000).toLocaleString():"未知";
    $("#nodeMeta").textContent=(d.uuid?("UUID "+d.uuid+(d.name?" · 前缀 "+d.name:"")):"尚未部署")
      +(d.updated?" · 订阅生成于 "+stamp+"（客户端显示旧节点请强制更新订阅）":"");
    const subs=[
      ["Clash / mihomo",d.subs.clash,d.files.clash],
      ["Sing-box",d.subs.singbox,d.files.singbox],
      ["分享链接",d.subs.links,true],
      ["Base64 订阅",d.subs.base64,true],
    ];
    $("#subBox").innerHTML=subs.map(([n,u,ok])=>`<div class="linkbox"><span class="small" style="width:110px">${esc(n)}</span><input readonly value="${esc(u)}" ${ok?"":"disabled"}><button class="mini" data-copy="${esc(u)}">复制</button></div>`).join("");
    $("#subBox").querySelectorAll("button[data-copy]").forEach(b=>b.onclick=()=>copy(b.dataset.copy,b));
  $("#subBox").querySelectorAll("input").forEach(i=>i.onclick=()=>i.select());
    $("#linksBox").textContent=d.links.length?d.links.join("\n"):"尚未生成节点链接";
  }catch(e){toast("节点读取失败："+e.message);}
}
async function copy(text,btn){
  // 面板常跑在 http://host:port（非安全上下文），navigator.clipboard 不可用，必须有回退
  if(window.isSecureContext&&navigator.clipboard&&navigator.clipboard.writeText){
    try{await navigator.clipboard.writeText(text);toast("已复制");return;}catch(e){}
  }
  const ta=document.createElement("textarea");
  ta.value=text;ta.setAttribute("readonly","");
  ta.style.cssText="position:fixed;top:-1000px;left:-1000px;opacity:0";
  document.body.appendChild(ta);
  ta.focus();ta.select();
  if(ta.setSelectionRange)ta.setSelectionRange(0,text.length);
  let ok=false;
  try{ok=document.execCommand("copy");}catch(e){ok=false;}
  document.body.removeChild(ta);
  if(ok){toast("已复制");return;}
  // 兜底：选中同一行的输入框，让用户自己按 Ctrl+C
  const row=btn&&btn.closest(".linkbox");
  const inp=row&&row.querySelector("input");
  if(inp){inp.focus();inp.select();toast("请按 Ctrl+C 复制（已为你选中）");}
  else toast("复制失败，请手动选择文本");
}
async function loadLogs(){
  const name=$("#logName").value,lines=$("#logLines").value;
  if(!name){$("#logBox").textContent="请选择服务";return;}
  $("#logMeta").textContent="加载中…";
  try{const d=await api(`/api/logs?name=${encodeURIComponent(name)}&lines=${lines}`);$("#logBox").textContent=d.text;$("#logMeta").textContent=new Date().toLocaleTimeString();}
  catch(e){$("#logBox").textContent="读取失败："+e.message;$("#logMeta").textContent="";}
}
$("#loadLogs").onclick=loadLogs;$("#logName").onchange=loadLogs;$("#logLines").onchange=loadLogs;
$("#refreshNodes").onclick=loadNodes;

// ---------------- 通用安装向导（插件 form schema 驱动）
let INSTALL={pid:null, man:null, timer:null};
function renderInstallProtos(host, state, refresh){
  if(!host)return;
  if(!lastStatus){setTimeout(()=>{if(document.body.contains(host))renderInstallProtos(host,state,refresh);},300);return;}
  const want=(state&&state.protocols)||[];
  host.className="protos";
  host.innerHTML=lastStatus.protocols.map(p=>{
    const on=(want.length?want.indexOf(p.key)>=0:p.default)?"checked":"";
    return `<label class="proto"><input type="checkbox" data-key="${esc(p.key)}" ${on}><span class="name">${esc(p.label)}<br><span class="muted small">${esc(p.key)} · ${esc(p.engine)}</span></span><input type="number" min="1" max="65535" data-port="${esc(p.key)}" value="${esc(p.port||p.default_port)}"></label>`;
  }).join("");
}
function openInstall(pid){
  const p=PLUGINS.find(x=>x.id===pid);
  if(!p||!p.install)return;
  INSTALL.pid=pid;INSTALL.man=p;
  const form=p.install.form||[];
  const preset=Object.assign({},p.install.preset||{});
  document.getElementById("installTitle").textContent="安装 · "+p.name;
  document.getElementById("installHint").textContent=p.install.hint||"表单由插件清单声明，面板统一渲染与校验。";
  const caps=p.capabilities||[];
  const reqs=p.requires||[];
  document.getElementById("installCaps").innerHTML=[
    caps.length?"将获得："+caps.map(c=>`<span class="tag">${esc(c)}</span>`).join(""):"",
    reqs.length?`依赖：<code>${esc(reqs.join("、"))}</code>`:"",
    p.blocked?`<span style="color:#b45309">${esc(p.blocked)}</span>`:""
  ].filter(Boolean).join("　");
  document.getElementById("installLog").textContent="-";
  INSTALL.ctl=renderForm(document.getElementById("installForm"), form, preset, {
    custom:(f,host,state,refresh)=>renderInstallProtos(host,state,refresh)
  });
  setTab("install");
  document.querySelectorAll("nav a").forEach(a=>a.classList.remove("on"));
}
function startInstallJobPoll(path,targetId){
  if(INSTALL.timer)clearInterval(INSTALL.timer);
  const box=()=>document.getElementById(targetId||"installLog");
  const tick=async()=>{
    let j;try{j=await api(path);}catch(e){return;}
    if(box())box().textContent=j.log||"等待输出…";
    if(!j.running){
      clearInterval(INSTALL.timer);INSTALL.timer=null;
      toast(j.exit===0?"完成":"失败，退出码 "+j.exit);
      await loadPlugins();loadStatus();
      if(j.exit===0&&!targetId)setTab("plugins");
    }
  };
  INSTALL.timer=setInterval(tick,1200);
  tick();
}
async function submitInstall(){
  const p=INSTALL.man;if(!p)return;
  const form=p.install.form||[];
  const values=INSTALL.ctl?INSTALL.ctl.values():{};
  const protoField=form.some(f=>f.type==="protocols");
  if(protoField){
    const protocols=[],ports={};
    document.querySelectorAll("#installForm [data-key]").forEach(c=>{if(c.checked)protocols.push(c.dataset.key);});
    if(!protocols.length){toast("至少选择一个协议");return;}
    protocols.forEach(k=>{const el=document.querySelector(`#installForm input[data-port="${k}"]`);ports[k]=el?el.value:"";});
    values.protocols=protocols;values.ports=ports;
  }
  if(p.blocked){toast(p.blocked);return;}
  const miss=formMissing(INSTALL.ctl,{});
  if(miss){document.getElementById("installLog").textContent="请先填写："+miss;toast("请先填写："+miss);return;}
  const capText=(p.capabilities||[]).length?"\n\n将获得：\n- "+(p.capabilities||[]).join("\n- "):"";
  if(!confirm(`开始安装「${p.name}」？现有服务可能短暂中断。${capText}`))return;
  const btn=document.getElementById("installBtn");
  btn.disabled=true;
  document.getElementById("installLog").textContent="提交中…";
  try{
    const r=await api("/api/plugin/install",{method:"POST",body:{name:p.id,values}});
    document.getElementById("installLog").textContent=r.output||r.message||"已提交";
    toast(r.message||"已提交");
    if(r.job_source==="apply")startInstallJobPoll("/api/job");
    else if(r.job_source==="relay")startInstallJobPoll("/api/relay/job");
    else{await loadPlugins();setTab("plugins");}
  }catch(e){
    const msg=String(e&&e.message||e);
    // 网络层失败（TypeError: Failed to fetch）不代表任务没开始：去查 job 真实状态
    if(!/未登录|^HTTP \d+/.test(msg)){
      document.getElementById("installLog").textContent="网络中断（"+msg+"），正在确认后台任务…";
      toast("网络中断，正在确认后台任务状态");
      startInstallJobPoll("/api/job");
    }else{
      document.getElementById("installLog").textContent="失败："+msg;
      toast("失败："+msg);
    }
  }finally{btn.disabled=false;}
}
document.getElementById("installBtn").onclick=submitInstall;
document.getElementById("installCancel").onclick=()=>setTab("plugins");
async function loadSettings(){
  try{
    const d=await api("/api/settings");
    $("#settingsBox").textContent=JSON.stringify(d,null,2);
    fillSources(d.sources||{});
    const sb=$("#subBase");
    if(sb){
      sb.value=d.sub_base||"";
      $("#subBaseHint").textContent="当前生效："+(d.sub_effective||"-");
    }
  }catch(e){$("#settingsBox").textContent="读取失败："+e.message;}
}
async function saveSubBase(){
  const v=($("#subBase").value||"").trim();
  try{
    const r=await api("/api/settings",{method:"POST",body:{sub_base:v}});
    toast(r.message||"已保存");
    $("#subBase").value=r.sub_base||"";
    $("#subBaseHint").textContent="当前生效："+(r.sub_effective||"-");
    loadNodes().catch(()=>{});
  }catch(e){toast("保存失败："+e.message);}
}
$("#saveSubBase").onclick=saveSubBase;
let SRC_CTL=null;
function fillSources(st){
  const items=st.items||[];
  const pick=id=>items.find(x=>x.id===id)||{};
  const vals={default:st.default||"upstream",custom:pick("custom").base||"",offline:pick("offline").base||""};
  SRC_CTL=renderForm($("#srcForm"), st.form||[], vals, {onChange:v=>{
    const it=items.find(x=>x.id===v.default)||{};
    $("#srcHint").textContent = it.ready ? "" : "未配置，安装前请先填写。";
  }});
}
$("#saveSources").onclick=async()=>{
  const body=SRC_CTL?SRC_CTL.values():{};
  try{
    const r=await api("/api/sources",{method:"POST",body});
    toast(r.message||"已保存");
    fillSources(r.sources||{});
  }catch(e){toast("保存失败："+e.message);}
};
// ---------------- EasyTier 中继 ----------------
let relayTimer=null, relayCfgLoaded=false, relayJobTimer=null;
async function loadRelay(){
  let d;
  try{d=await api("/api/relay");}catch(e){toast("EasyTier 状态读取失败："+e.message);return;}
  const gate=$("#relayGate"), main=$("#relayMain");
  if(!d.component||!d.installed){
    gate.style.display="block";main.style.display="none";
    $("#relayGateMsg").textContent=d.error||(d.component?"未检测到 easytier-core 二进制":"未安装中继组件，可在「组件」页安装");
    return;
  }
  gate.style.display="none";main.style.display="block";
  const ov=d.overview||{};
  $("#etState").innerHTML=d.core_up?'<span class="dot ok"></span>运行中':'<span class="dot bad"></span>已停止';
  $("#etPid").textContent=d.core_up?("PID "+(ov.core_pid||"-")+" · "+(ov.rss||"-")+" · 线程 "+(ov.threads||"-")+" · 已运行 "+fmtDur(ov.uptime||0)):"核心未运行";
  $("#etIp").textContent=ov.public_ipv4||ov.hostname||"-";
  const nat=(ov.stun_type&&ov.stun_type!=="None")?ov.stun_type:"-";
  $("#etNat").textContent=(ov.hostname||"-")+" · NAT "+nat+" · 版本 "+(ov.version||"-");
  $("#etPeers").textContent=(ov.peer_count==null?"-":ov.peer_count);
  $("#etConns").textContent=(ov.conn_count==null?"-":ov.conn_count)+" 条已建立连接";
  const tr=ov.traffic||{};
  $("#etRx").textContent=tr.rx||"0 B";$("#etTx").textContent="发送 "+(tr.tx||"0 B")+(tr.forwarded?" · 转发 "+tr.forwarded:"");
  $("#etMeta").textContent="中继端口 "+d.et_port+" · 管理页已内置于面板 · 更新于 "+new Date().toLocaleTimeString();
  $("#etPortTags").innerHTML=(ov.ports||[]).map(p=>`<span class="pill ${p.up?"ok":"bad"}">${esc(p.port)} ${p.up?"LISTEN":"DOWN"}</span>`).join("")||`<span class="small muted">-</span>`;
  if(!relayCfgLoaded){relayCfgLoaded=true;loadRelayConfig();}
  loadRelayDetail();
  clearTimeout(relayTimer);
  relayTimer=setTimeout(()=>{if(document.visibilityState==="visible"&&$("#tab-relay").classList.contains("on"))loadRelay();},5000);
}
async function loadRelayDetail(){
  let d;try{d=await api("/api/relay/detail");}catch(e){return;}
  const peerCols=[r=>r.hostname||r.ipv4,r=>r.ipv4,r=>r.lat_ms==null?"-":r.lat_ms+" ms",r=>r.loss_rate==null?"-":r.loss_rate,r=>r.rx_bytes,r=>r.tx_bytes,r=>r.nat_type,r=>r.version];
  $("#etPeerRows").innerHTML=(d.peers||[]).map(r=>"<tr>"+peerCols.map(f=>`<td>${esc(f(r)??"-")}</td>`).join("")+"</tr>").join("")||`<tr><td colspan="8" class="muted">当前没有对端</td></tr>`;
  const routeCols=[r=>r.ipv4,r=>r.hostname,r=>r.proxy_cidrs,r=>r.next_hop_hostname,r=>r.path_len,r=>r.path_latency];
  $("#etRouteRows").innerHTML=(d.routes||[]).map(r=>"<tr>"+routeCols.map(f=>`<td>${esc(f(r)??"-")}</td>`).join("")+"</tr>").join("")||`<tr><td colspan="6" class="muted">没有路由</td></tr>`;
  const nets=(d.stats&&d.stats.networks)||[];
  $("#etNetRows").innerHTML=nets.map(r=>`<tr><td>${esc(r.network)}</td><td>${esc(r.rx)}</td><td>${esc(r.tx)}</td><td>${esc(r.forwarded)}</td><td>${esc(r.self_rx)}</td><td>${esc(r.self_tx)}</td></tr>`).join("")||`<tr><td colspan="6" class="muted">暂无统计</td></tr>`;
  $("#etConnRows").innerHTML=(d.conns||[]).map(r=>`<tr><td>${esc(r.remote)}</td><td>${esc(r.state)}</td><td>${esc(r.local)}</td></tr>`).join("")||`<tr><td colspan="3" class="muted">此刻没有连到中继端口的 TCP 连接</td></tr>`;
  $("#etProcRows").innerHTML=(d.processes||[]).map(r=>`<tr><td>${esc(r.name)}</td><td><span class="dot ${r.up?"ok":"bad"}"></span>${r.up?"运行中":"未运行"}</td><td>${esc(r.pid||"-")}</td><td>${esc(r.rss||"-")}</td><td>${esc(r.uptime?fmtDur(r.uptime):"-")}</td></tr>`).join("")||`<tr><td colspan="5" class="muted">-</td></tr>`;
}
const ET_ADV=[
 ["虚拟 IP 与网段",[
  ["ipv4","虚拟 IPv4","text","10.144.144.1 或 10.144.144.1/24"],
  ["ipv6","虚拟 IPv6","text","fd00::1/64"],
  ["dhcp","自动分配 IP（DHCP）","check"],
  ["dev_name","TUN 网卡名","text","easytier0"],
  ["mtu","MTU","number","1360"],
  ["proxy_networks","子网代理网段","list","10.168.1.0/24,10.168.99.0/24"],
  ["proxy_forward_by_system","代理网段由系统内核转发","check"],
  ["manual_routes","手动路由网段","list","192.168.0.0/16"],
  ["exit_nodes","出口节点虚拟 IP","list","10.144.144.1"],
  ["enable_exit_node","允许本机作为出口节点","check"],
  ["latency_first","延迟优先选路","check"],
  ["use_smoltcp","使用 smoltcp 栈","check"]
 ]],
 ["对端与发现",[
  ["peers","初始对端","list","tcp://1.2.3.4:11010 udp://5.6.7.8:11010"],
  ["external_node","公共共享节点","text","tcp://public.easytier.top:11010"],
  ["no_listener","不监听任何端口","check"],
  ["listeners","自定义监听地址","list","tcp://0.0.0.0:11010 ws://0.0.0.0:11011"],
  ["mapped_listeners","公网映射地址","list","tcp://1.2.3.4:11223"],
  ["default_protocol","默认连接协议","select",["tcp","udp","ws","wss","quic","wg"]],
  ["instance_name","实例名","text","default"]
 ]],
 ["穿透与中继",[
  ["relay_all_peer_rpc","转发所有对端 RPC","check"],
  ["p2p_only","仅 P2P 直连","check"],
  ["lazy_p2p","按需建立 P2P","check"],
  ["disable_p2p","禁用自动 P2P","check"],
  ["need_p2p","主动要求对端建 P2P","check"],
  ["disable_udp_hole_punching","禁用 UDP 打洞","check"],
  ["disable_tcp_hole_punching","禁用 TCP 打洞","check"],
  ["disable_sym_hole_punching","禁用对称 NAT 打洞","check"],
  ["disable_upnp","禁用 UPnP 端口映射","check"],
  ["disable_relay_kcp","禁止转发 KCP","check"],
  ["disable_relay_quic","禁止转发 QUIC","check"],
  ["enable_relay_foreign_network_kcp","允许转发外网 KCP","check"],
  ["enable_relay_foreign_network_quic","允许转发外网 QUIC","check"],
  ["foreign_relay_bps_limit","外网转发限速（B/s）","number","0 = 不限"],
  ["instance_recv_bps_limit","实例总收速限（B/s）","number","0 = 不限"]
 ]],
 ["协议与性能",[
  ["compression","压缩算法","select",["none","zstd"]],
  ["multi_thread","多线程运行时","check"],
  ["multi_thread_count","线程数","number","> 2 生效"],
  ["disable_ipv6","禁用 IPv6","check"],
  ["enable_kcp_proxy","KCP 代理 TCP","check"],
  ["disable_kcp_input","禁止他人用 KCP 连本机","check"],
  ["enable_quic_proxy","QUIC 代理 TCP","check"],
  ["disable_quic_input","禁止他人用 QUIC 连本机","check"],
  ["tcp_whitelist","TCP 端口白名单","list","80,8000-9000"],
  ["udp_whitelist","UDP 端口白名单","list","53,5000-6000"],
  ["stun_servers","STUN 服务器","list","stun.miwifi.com"],
  ["stun_servers_v6","IPv6 STUN 服务器","list",""],
  ["ipv6_public_addr_provider","共享本机公网 IPv6","check"],
  ["ipv6_public_addr_auto","自动获取公网 IPv6","check"],
  ["ipv6_public_addr_prefix","公网 IPv6 前缀","text","2001:db8::/64"]
 ]],
 ["安全与凭据",[
  ["private_mode","私有模式（校验网络密钥）","check"],
  ["secure_mode","安全模式","check"],
  ["disable_encryption","关闭加密","check"],
  ["encryption_algorithm","加密算法","select",["xor","aes-gcm","aes-256-gcm","chacha20"]],
  ["local_private_key","本机私钥","text","留空自动生成"],
  ["local_public_key","本机公钥","text",""],
  ["credential","入网凭据","text","base64 私钥，可替代网络密钥"],
  ["credential_file","凭据存储文件","text","/opt/ams/easytier/data/credential"],
  ["rpc_portal_whitelist","RPC 访问白名单","text","127.0.0.1,::1"]
 ]],
 ["对外入口与 DNS",[
  ["vpn_portal","VPN Portal","text","wg://0.0.0.0:11010/10.14.14.0/24"],
  ["socks5","Socks5 端口","number","1080"],
  ["port_forward","端口转发","list","udp://0.0.0.0:12345/10.126.126.1:23456"],
  ["accept_dns","启用 Magic DNS","check"],
  ["tld_dns_zone","Magic DNS 顶级域","text","et.net."]
 ]]
];
const ET_LIST_KEYS=/^(peers|listeners|mapped_listeners|proxy_networks|manual_routes|exit_nodes|port_forward|tcp_whitelist|udp_whitelist|stun_servers|stun_servers_v6)$/;
const ET_SECRET_KEYS=/^(local_private_key|local_public_key|credential)$/;
function etAdvRender(){
  const box=$("#etAdv");
  if(!box||box.dataset.done)return;
  box.dataset.done="1";
  box.innerHTML=ET_ADV.map(([sec,fields])=>
    `<details class="card" style="margin-top:8px"><summary style="cursor:pointer"><b>${esc(sec)}</b></summary><div class="grid" style="margin-top:8px">`+
    fields.map(([k,label,type,ph])=>{
      const id="eta_"+k;
      if(type==="check")return `<label class="small muted" style="display:flex;align-items:center;gap:6px;padding-top:18px"><input type="checkbox" id="${id}" style="width:14px;height:14px">${esc(label)}</label>`;
      if(type==="select"){
        const opts=(Array.isArray(ph)?ph:[]).map(v=>`<option value="${esc(v)}">${esc(v)}</option>`).join("");
        return `<div class="field"><label>${esc(label)}</label><select id="${id}"><option value="">默认</option>${opts}</select></div>`;
      }
      const t=type==="number"?"number":"text";
      return `<div class="field"><label>${esc(label)}</label><input id="${id}" type="${t}" placeholder="${esc(ph||"")}"></div>`;
    }).join("")+`</div></details>`).join("");
}
function etAdvFill(n){
  etAdvRender();
  ET_ADV.forEach(([sec,fields])=>fields.forEach(([k,label,type])=>{
    const el=$("#eta_"+k); if(!el)return;
    const v=n[k];
    if(type==="check")el.checked=!!v;
    else if(type==="select")el.value=v||"";
    else if(Array.isArray(v))el.value=v.join(" ");
    else el.value=(v===undefined||v===null)?"":v;
  }));
}
// 插件自带 API：面板只做通用转发，业务逻辑在插件内（plugin.json 的 api 声明）
async function etApi(ep,payload){
  return api("/api/plugin/api",{method:"POST",body:{id:"easytier",ep,payload:payload||{}}});
}
function etAdvCollect(){
  const o={};
  ET_ADV.forEach(([sec,fields])=>fields.forEach(([k,label,type])=>{
    const el=$("#eta_"+k); if(!el)return;
    const v=(el.value||"").trim();
    if(type==="check"){o[k]=el.checked;return;}
    if(type==="number"){o[k]=v?parseInt(v,10)||0:0;return;}
    if(type==="select"){o[k]=v;return;}
    if(ET_LIST_KEYS.test(k)){o[k]=v?v.split(/[\s,]+/).filter(Boolean):[];return;}
    if(ET_SECRET_KEYS.test(k)&&!v)return;
    o[k]=v;
  }));
  return o;
}
async function loadRelayConfig(){
  let d;try{d=await api("/api/relay/config");}catch(e){return;}
  const c=d.config||{},n=c.node||{};
  etFormFill(n);
  $("#etNetSecret").value="";
  $("#etPublicDomain").value=c.public_domain||"";$("#etPublicIp").value=c.public_ip||"";
  $("#etMode").value=n.mode==="custom"?"custom":"relay";
  $("#etToml").value=n.config_toml||"";
  $("#etArgs").textContent=(d.args||[]).join(" ");
  const tpl=d.templates||[];
  $("#etTemplates").innerHTML=tpl.length?tpl.map(t=>`<div class="linkbox"><span class="small" style="width:190px">${esc(t.label)}</span><input readonly value="${esc(t.cmd)}"><button class="mini" data-tpl="${esc(t.cmd)}">复制</button></div>`).join(""):
    `<span class="small muted">先填写「对外域名」或「对外 IP」并保存，才能生成接入模板。</span>`;
  $("#etTemplates").querySelectorAll("button[data-tpl]").forEach(b=>b.onclick=()=>copy(b.dataset.tpl,b));
  $("#etTemplates").querySelectorAll("input").forEach(i=>i.onclick=()=>i.select());
}
function etFormFill(n){
  $("#etHost").value=n.hostname||"";$("#etNetName").value=n.network_name||"";
  $("#etNetSecret").value=n.network_secret||"";
  $("#etWhitelist").value=n.relay_network_whitelist||"";
  $("#etPort").value=n.port||"";$("#etRpc").value=n.rpc_portal||"";
  $("#etExtra").value=(n.extra_args||[]).join(" ");
  $("#etTcp").checked=n.listen_tcp!==false;$("#etUdp").checked=n.listen_udp!==false;
  $("#etNoTun").checked=!!n.no_tun;
  etAdvFill(n);
}
$("#etTomlParse").onclick=async()=>{
  const text=($("#etToml").value||"").trim();
  if(!text){toast("先粘贴官方 TOML");return;}
  $("#etTomlMeta").textContent="解析中…";
  try{
    const d=await etApi("toml_parse",{toml:text});
    etFormFill(d.node||{});
    const un=d.unmapped||[],warn=d.warnings||[];
    if(un.length){
      $("#etTomlMeta").textContent=`已填 ${d.fields} 项；${un.length} 个键无法映射，TOML 原文保留以不丢配置：${un.join(", ")}`;
    }else{
      $("#etToml").value="";
      $("#etTomlMeta").textContent=`已把 ${d.fields} 项填进表单，TOML 已清空；保存后按表单参数运行`;
    }
    if(warn.length)toast(warn.join("；"));
  }catch(e){$("#etTomlMeta").textContent="";toast("解析失败："+e.message);}
};
async function relayAction(doit){
  if(doit!=="start"&&!confirm(`确定 ${doit} EasyTier 中继？组网会短暂中断。`))return;
  try{const r=await api("/api/relay/action",{method:"POST",body:{do:doit}});toast(r.msg||"已执行");}
  catch(e){toast("失败："+e.message);}
  setTimeout(loadRelay,1500);
}
$("#etStart").onclick=()=>relayAction("start");
$("#etRestart").onclick=()=>relayAction("restart");
$("#etStop").onclick=()=>relayAction("stop");
$("#etRefresh").onclick=loadRelay;
async function etSave(apply){
  const node=Object.assign({}, etAdvCollect(), {
    mode:$("#etMode").value, hostname:$("#etHost").value.trim(), network_name:$("#etNetName").value.trim(),
    relay_network_whitelist:$("#etWhitelist").value.trim(), port:$("#etPort").value,
    rpc_portal:$("#etRpc").value.trim(), listen_tcp:$("#etTcp").checked, listen_udp:$("#etUdp").checked,
    no_tun:$("#etNoTun").checked, config_toml:$("#etToml").value,
    extra_args:$("#etExtra").value.trim()?$("#etExtra").value.trim().split(/\s+/):[]});
  if($("#etNetSecret").value)node.network_secret=$("#etNetSecret").value;
  const body={node,public_domain:$("#etPublicDomain").value.trim(),public_ip:$("#etPublicIp").value.trim()};
  if(apply)body.apply=true;
  try{
    const r=await api("/api/relay/config",{method:"POST",body});
    toast(r.note||"已保存");$("#etArgs").textContent=(r.args||[]).join(" ");$("#etNetSecret").value="";
    loadRelayConfig();
    if(apply)setTimeout(loadRelay,1500);
  }catch(e){toast("保存失败："+e.message);}
}
$("#etSave").onclick=()=>etSave(false);
$("#etApply").onclick=()=>etSave(true);
$("#etHealthBtn").onclick=async()=>{
  $("#etHealthMeta").textContent="检查中…";
  try{
    const d=await api("/api/relay/health");
    $("#etHealthRows").innerHTML=(d.checks||[]).map(c=>`<tr><td>${esc(c.name)}</td><td><span class="dot ${c.ok?"ok":"bad"}"></span>${c.ok?"通过":"失败"}</td><td class="small muted">${esc(c.detail||"")}</td></tr>`).join("")||`<tr><td colspan="3" class="muted">-</td></tr>`;
    $("#etHealthMeta").textContent=`通过 ${d.pass} / 总计 ${d.total}`;
  }catch(e){$("#etHealthMeta").textContent="失败："+e.message;}
};
$("#etInstallBtn").onclick=async()=>{
  $("#etInstallLog").style.display="block";
  try{
    await api("/api/relay/action",{method:"POST",body:{do:"install",et_port:$("#etInstallPort").value}});
    relayJobPoll();
  }catch(e){$("#etInstallLog").textContent="提交失败："+e.message;}
};
async function relayJobPoll(){
  if(relayJobTimer)return;
  const tick=async()=>{
    let j;try{j=await api("/api/relay/job");}catch(e){return;}
    $("#etInstallLog").textContent=j.log||"等待输出…";
    if(!j.running){
      clearInterval(relayJobTimer);relayJobTimer=null;
      $("#etInstallBtn").disabled=false;
      toast(j.exit===0?"EasyTier 安装完成":"安装结束，退出码 "+j.exit);
      relayCfgLoaded=false;loadRelay();
    }
  };
  $("#etInstallBtn").disabled=true;
  relayJobTimer=setInterval(tick,1500);
  await tick();
}
async function loadRelayLogs(){
  const src=$("#etLogSrc").value,lines=$("#etLogLines").value;
  $("#etLogMeta").textContent="加载中…";
  try{const d=await api(`/api/relay/logs?src=${encodeURIComponent(src)}&lines=${lines}`);$("#etLog").textContent=d.text||"（空）";$("#etLogMeta").textContent=new Date().toLocaleTimeString();}
  catch(e){$("#etLog").textContent="读取失败："+e.message;$("#etLogMeta").textContent="";}
}
$("#etLoadLog").onclick=loadRelayLogs;
$("#etLogSrc").onchange=loadRelayLogs;
$("#etLogLines").onchange=loadRelayLogs;

// ---- 二步验证
let totpState={};
async function loadTotp(){
  try{totpState=await api("/api/totp");}catch(e){$("#totpBody").innerHTML="<span class='small muted'>读取失败："+esc(e.message)+"</span>";return;}
  renderTotp();
}
function totpRecoveryHtml(list){
  if(!list||!list.length)return "";
  return `<div class="field"><label>恢复码（只显示这一次，抄下来放离线）</label>
    <pre class="mono" style="line-height:1.7">${list.map(esc).join("\n")}</pre></div>`;
}
function renderTotp(){
  const st=totpState, box=$("#totpBody");
  if(st.enabled){
    box.innerHTML=`<p class="small">状态：<b style="color:var(--green)">已启用</b> · 剩余恢复码 ${st.recovery_left} 个</p>
      <div class="field"><label>当前验证码（关闭或重置恢复码时需要）</label>
      <input id="totpCode" inputmode="numeric" autocomplete="one-time-code" placeholder="000000"></div>
      <button class="primary" id="totpRegen">重新生成恢复码</button>
      <button id="totpOff">关闭二步验证</button>`;
    $("#totpRegen").onclick=async()=>{
      const code=$("#totpCode").value.trim();
      if(!code){toast("先填当前验证码");return;}
      try{const r=await api("/api/totp",{method:"POST",body:{action:"recovery",code}});
        toast(r.message||"已生成");
        box.insertAdjacentHTML("afterbegin",totpRecoveryHtml(r.recovery||[]));
        totpState=r.state||totpState; $("#totpCode").value="";
        setTimeout(renderTotp,0);
      }catch(e){toast("失败："+e.message);}
    };
    $("#totpOff").onclick=async()=>{
      const code=$("#totpCode").value.trim();
      if(!confirm("关闭后登录只校验密码，确认？"))return;
      try{const r=await api("/api/totp",{method:"POST",body:{action:"disable",code}});
        toast(r.message||"已关闭"); totpState=r.state||{}; renderTotp();
      }catch(e){toast("失败："+e.message);}
    };
    return;
  }
  if(st.pending){
    box.innerHTML=`<p class="small">状态：<b style="color:var(--amber)">待确认</b>（还没生效）</p>
      <div class="field"><label>密钥（手动输入）</label>
      <input readonly value="${escAttr(st.secret||"")}" onclick="this.select()"></div>
      <div class="field"><label>otpauth 链接（验证器里「导入」用）</label>
      <input readonly value="${escAttr(st.uri||"")}" onclick="this.select()"></div>
      <div class="field"><label>填一个验证器上当前的 6 位码来启用</label>
      <input id="totpCode" inputmode="numeric" autocomplete="one-time-code" placeholder="000000"></div>
      <button class="primary" id="totpOn">启用</button>
      <button id="totpCancel">放弃</button>`;
    $("#totpOn").onclick=async()=>{
      const code=$("#totpCode").value.trim();
      if(!code){toast("先填验证码");return;}
      try{const r=await api("/api/totp",{method:"POST",body:{action:"enable",code}});
        toast(r.message||"已启用"); totpState=r.state||{}; renderTotp();
      }catch(e){toast("失败："+e.message);}
    };
    $("#totpCancel").onclick=()=>{ if(confirm("放弃这次配置？"))loadTotp(); };
    return;
  }
  box.innerHTML=`<p class="small">状态：<b>未启用</b></p>
    <button class="primary" id="totpSetup">生成密钥</button>`;
  $("#totpSetup").onclick=async()=>{
    try{const r=await api("/api/totp",{method:"POST",body:{action:"setup"}});
      totpState=r.state||{}; renderTotp();
      $("#totpBody").insertAdjacentHTML("beforeend",totpRecoveryHtml(r.recovery||[]));
      toast(r.message||"密钥已生成");
    }catch(e){toast("失败："+e.message);}
  };
}
loadTotp();

$("#savePass").onclick=async()=>{
  const old=$("#oldPass").value,neo=$("#newPass").value;
  if(neo.length<8){toast("新密码至少 8 位");return;}
  try{const r=await api("/api/password",{method:"POST",body:{old,new:neo}});toast(r.message||"已保存");$("#oldPass").value="";$("#newPass").value="";}
  catch(e){toast("失败："+e.message);}
};
$("#logout").onclick=async()=>{await fetch("/logout",{method:"POST"});location="/login";};

loadStatus();
loadPlugins();
setInterval(()=>{if(document.visibilityState==="visible")loadStatus();},5000);
setInterval(()=>{if(document.visibilityState==="visible"&&$("#tab-logs").classList.contains("on"))loadLogs();},10000);
</script>
</body></html>
"""
