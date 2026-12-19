# 插件架构契约（1.16.0 起）

面板本体只做四件事：**登录鉴权、插件装载、请求转发、页面外壳**。所有业务功能都是插件。
新增功能时**不允许改 panel.py** —— 只加一个 `plugins/<id>/` 目录。

```
plugins/
  _shared/                 公共层（不是插件，面板不会装载，id 以下划线开头）
    lib.sh                 插件 shell 运行库：kv/env_save/unit_write/svc_*/timer_*
    api.py                 ★ 插件 Python 后端 SDK：Ams.conf/payload/run/cached/main()
    ui/ams.css             配色变量 + 表格/表单/弹窗/状态块样式
    ui/ams.js              ★ 插件前端 SDK：Ams.api/table/form/modal/poll/busy/copy
  _template/               新插件脚手架（plugin.json + run.sh + api.py + ui/）
  <id>/
    plugin.json            清单：元信息 + 生命周期 + 端点 + 页签 + 表单
    run.sh                 生命周期：install|apply|status|uninstall（bash，source _shared/lib.sh）
    api.py                 业务端点：只写函数，协议与异常由 SDK 处理
    ui/index.html          插件页（iframe 内，同源，Ams.init() 后调用 Ams.api）
    ui/app.js / style.css  可选，页面较大时才拆
```

---

## 1. plugin.json

```jsonc
{
  "id": "db",                          // 必须等于目录名，^[a-z][a-z0-9_]{1,23}$
  "name": "数据库",                     // 卡片标题
  "version": "1.0.0",
  "category": "system",                // system | proxy | network | tool | web
  "description": "一句话说明，展示在卡片上",
  "capabilities": [                    // 字符串或 {"label","hint"}，hint 显示为副标题
    "实例列表与连接测试",
    {"label": "本地安装 MySQL", "hint": "内存不足会拒绝（128M 机器请连远端）"}
  ],
  "requires": ["docker"],              // 依赖的插件 id，未装/未就绪 → 安装被面板拦截
  "conflicts": ["mariadb"],            // 互斥插件 id
  "provides": ["database"],            // 能力标签，供别的插件 requires 引用
  "probe": {"files": ["{{confdir}}/plugins/db.env"]},   // 全部存在才认为已安装
  "panel": {
    "tabs": [{"id": "db", "label": "数据库", "ui": "ui/index.html"}]
  },
  "install": {                         // 安装向导（缺省 = 不需要安装，点一下就行）
    "kind": "cmd",                     // cmd：按表单拼 argv 调 run.sh install
    "cmd": [["{{prefix}}/plugins/db/run.sh", "install", "P_MODE={{mode}}"]],
    "form": [ /* 见下表 */ ],
    "hint": "表单下方的说明文字"
  },
  "settings": {                        // 「参数」弹窗；form_ref 复用 install.form
    "kind": "apply",                   // apply：保存后自动执行 apply
    "form_ref": "install",
    "file": "{{confdir}}/plugins/db.env",
    "reload": [["{{prefix}}/plugins/db/run.sh", "apply"]]
  },
  "actions": [                         // 卡片上的按钮
    {"id": "restart", "label": "重启", "confirm": "确认重启？"}
  ],
  "services": [                        // 声明本插件带的服务，面板统一展示/启停
    {"name": "mysql", "label": "MySQL", "unit": "mysql", "match": "mysqld"}
  ],
  "logs": [                            // 日志页签
    {"label": "启动日志", "path": "/var/log/ams/db.log"}
  ],
  "stats": {"kind": "api", "ep": "stats"},   // 卡片上的实时数字，走端点返回的关键字段
  "api": {                             // ★ 白名单：只有这里声明的端点可被前端调用
    "list": {"cmd": ["python3", "{{prefix}}/plugins/db/api.py", "list"], "timeout": 25,
             "desc": "实例列表"}
  }
}
```

- 占位符：`{{prefix}}` `{{confdir}}` `{{logdir}}` `{{plugin}}` 由面板替换，**不要在 cmd 里写死路径**。
- `api` 的 `cmd` 末位参数**就是** `api.py` 的端点名，必须与 `Ams.main({...})` 的 key 一致。
- `timeout` 按最坏耗时给（默认 15s，超过 60s 的端点前端要配合轮询）。
- 表单字段类型：`text` `password` `number` `select` `textarea` `protocols` `uuid` `checkbox`；
  通用键：`key` `label` `type` `default` `placeholder` `hint`/`help` `required` `pattern` `options`(`[{value,label}]`)。

---

## 2. 后端 api.py（用 _shared/ams_api.py）

```python
#!/usr/bin/env python3
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "_shared"))
from ams_api import Ams, AmsError

a = Ams("db")                      # 自动绑定 <confdir>/plugins/db.env

def ep_list(payload):
    items = []
    return {"items": items, "total": len(items)}

def ep_create(payload):
    name = a.need_name(payload.get("name"), "实例名")
    port = a.conf_int("P_PORT", 3306, 1, 65535)
    a.need(a.have("mysql"), "本机没有 mysql 客户端")
    res = a.run(["mysql", "-e", "select 1"], timeout=10)
    if not res.ok:
        raise AmsError("连接失败：" + res.first_line())
    return {"name": name, "port": port}

if __name__ == "__main__":
    a.main({"list": ep_list, "create": ep_create})
```

SDK 提供的全部能力（不要重复实现）：

| 分类 | 方法 |
|------|------|
| 配置 | `conf(k,d)` `conf_int(k,d,lo,hi)` `conf_bool(k,d)` `env_all()` |
| 协议 | `payload()` `ok(obj)` `fail(msg)` `main(routes)` `need(cond,msg)` `need_str/need_name` |
| 校验 | `need_root()` `need_mem(mb,what)` |
| 执行 | `run(cmd,input_text,timeout,cwd,env,check)` → `Proc(code,out,err).ok/first_line()`；`which/have/pkg_install` |
| 文件 | `safe_path(base,rel,must_exist)` `read_text` `write_text`(原子) `mkdir` `tail` |
| 缓存 | `cached(key,ttl,producer,fresh)` → `(值,{"cached":age})`；`state_read/state_write` |
| 系统 | `mem_total_mb` `disk_free_mb` `pid_alive` `svc_state(unit)` `svc_ctl(unit,action)` |
| 展示 | `human_bytes` `human_secs` `mask_value(key,val,reveal)` |

规则：
- 端点函数**只返回 dict**，不要自己 `print`/`json.dumps`/`sys.exit`。
- 出错 `raise AmsError("人话")`，SDK 转成 `{"error": "..."}`，前端 `Ams.api` 会 reject。
- 输出上限 2MB、请求体上限 1MB；列表要分页/截断，日志要 `tail(n)`。
- 慢操作（安装、拉包、扫描）先返回 `{"job": "..."}`，前端用 `Ams.poll` 轮询状态端点，别让 HTTP 挂着。
- 需要 root 的端点第一行 `a.need_root()`。

---

## 3. 前端 ui/index.html（用 _shared/ui/ams.js）

```html
<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>数据库</title>
<link rel="stylesheet" href="/plugin-ui/_shared/ui/ams.css">
<link rel="stylesheet" href="style.css"><!-- 可选 -->
</head><body>
<div class="toolbar">
  <button class="primary" id="add">新建</button>
  <span class="grow"></span><span class="small muted" id="hint"></span>
</div>
<div id="list" class="card"></div>
<script src="/plugin-ui/_shared/ui/ams.js"></script>
<script src="app.js"></script>
</body></html>
```

```js
Ams.init();                                  // 插件 id 从 ?plugin= 自动取
var rows = [];
function render() {
  document.getElementById("list").innerHTML = Ams.table({
    cols: [
      {k: "name", label: "名称"},
      {k: "state", label: "状态", fmt: function (v) { return Ams.pill(v, v === "running"); }},
      {k: "port", label: "端口", cls: "mono"},
      {k: "_", label: "操作", fmt: function (_, r) {
        return '<button class="mini" data-act="restart" data-name="' + Ams.esc(r.name) + '">重启</button>';
      }}
    ],
    rows: rows, empty: "还没有实例"
  });
}
async function load() { rows = (await Ams.api("list")).items || []; render(); }

document.getElementById("add").addEventListener("click", function () {
  Ams.modal({title: "新建实例", body: Ams.form([
      {k: "name", label: "名称", required: true},
      {k: "port", label: "端口", type: "number", value: 3306}
  ]), buttons: [
      {text: "取消"},
      {text: "创建", cls: "primary", onClick: function (m) {
          return Ams.api("create", Ams.formData(m)).then(load);   // 返回 promise = 自动转圈
      }}
  ]});
});
Ams.poll(load, 5000);                        // 页面隐藏时自动暂停
load();
```

组件（全部落在这份 SDK 里，**不要页面内重写**）：
`Ams.table(opts)` `Ams.form(spec,values)` `Ams.formData(root)` `Ams.modal(opts)` `Ams.confirm(opts)`
`Ams.closeModal()` `Ams.poll(fn,ms)` `Ams.busy(btn,promise)` `Ams.copy(text)` `Ams.pill(text,kind)`
`Ams.api(ep,payload)` `Ams.uploadFile/downloadFile` `Ams.esc/bytes/time/toast/sleep/applyTheme`

样式必备类（ams.css 已定义，直接用）：`.card .toolbar .row .grow .grid2 .pill.ok .pill.bad .muted
.small .mono .empty .bar .log .kv .danger-text .ok-text` 与 `button.primary/.danger/.mini/.link`。

---

## 4. run.sh 生命周期

```bash
#!/usr/bin/env bash
set -u
DIR=$(cd "$(dirname "$0")" && pwd)
. "$DIR/../_shared/lib.sh"
ID=db
ENVF=$(env_file "$ID")

do_install() {
    local mode port
    mode=$(kv mode "remote"); port=$(kv port "3306")
    env_save "$ENVF" P_MODE "$mode" P_PORT "$port"     # 0600，合并写
}
do_status() { [ -f "$ENVF" ] || { say "未安装"; return 0; }; say "模式=$(env_get "$ENVF" P_MODE remote)"; }
case "${1:-}" in
    install) shift; kv_parse "$@"; need_root; do_install ;;
    apply|status) do_status ;;
    uninstall) rm -f "$ENVF"; say "已卸载（数据未删除）" ;;
    *) die "用法：run.sh install|apply|status|uninstall" ;;
esac
```

- 面板传参形式为 `P_KEY=VALUE`，`kv_parse "$@"` 后 `kv mode` 读（键名大小写不敏感）。
- 常驻进程用 `svc_start/svc_stop/svc_state`；定时任务用 `timer_install/timer_remove`；
  没有 systemd 的环境这两个函数会自动退化（nohup + crontab），**不要自己写 systemctl**。
- `uninstall` 只删配置，**绝不删用户数据**。

---

## 5. 安全基线（硬性）

1. 路径一律 `a.safe_path(root, rel)`，禁止裸 `os.path.join` + 用户输入。
2. 密码/Token 回显必须 `mask_value` 打码，明文要 `reveal=1` 且前端二次点击。
3. 危险动作（删库、删站点、删容器、清空目录）要 `Ams.confirm({danger:true, needWord:"DELETE"})`。
4. 任何写操作端点先 `a.need_root()`；任何 `run()` 的 argv 用列表传，禁止 `shell=True` / 字符串拼接。
5. **不替用户做容量决定**：装重件（MySQL/PHP/Node…）前用 `a.mem_hint(mb, "MySQL")` 生成一句提示，
   放进返回值的 `warn` 字段，前端用黄色提示条展示。内存小只是警告，**不是拦截** ——
   能不能装由用户判断，插件负责把代价说清楚（建议加 swap / 或改用远端连接）。
6. 端点里不做无限循环、不做无超时的网络/子进程调用。

## 5.1 依赖策略（1.16.0 起放宽）

面板本体仍然是**标准库 + 零第三方 Python 包**（`panel/` 不 import 任何 pip 包），
但**插件可以自由依赖系统组件**：apt 包（nginx / mariadb-server / php-fpm / certbot / redis…）、
系统二进制（mysql / nginx / openssl / curl）、甚至 pip 包。

原则只有一条：**装什么、花了多少磁盘、会不会 OOM，必须让用户看见**。
- `run.sh install` 里 `pkg_install` 前先 `say` 出要装的包和大致体积；
- 端点返回 `warn`/`hint` 字段，前端展示成提示条；
- 卸载只删配置，不删用户数据与业务软件。

---

## 6. 测试（每个插件必带）

- `tools/test-<id>-api.sh`：纯 shell，直接 `printf '{}' | python3 plugins/<id>/api.py <ep>`，
  用临时 `AMS_CONF_DIR` 指向 `/tmp` 目录，断言 JSON 关键字段；网络/守护进程相关的用 mock
  （参考 `tools/mock-docker.py`）。
- 面板级：`tools/test-plugin-ui.sh`（页签 + 静态资源 200）、`tools/test-plugins-api.sh`（转发链路）、
  `tools/smoke.sh`（面板本身）。
- 提交前本地必跑：`bash -n plugins/<id>/run.sh`、`python3 -m py_compile plugins/<id>/api.py`、
  `node --check plugins/<id>/ui/app.js`。

---

## 7. 现有插件一览（30 个）

| 分类 | 插件 |
|------|------|
| 基础 | nodes argo warp easytier cf-tunnel portfwd sshtunnel |
| 系统 | bbr swap timesync hosts logrotate healthcheck traffic cert |
| 安全 | fail2ban-lite ssh-harden |
| 运维 | backup sync ddns |
| 面板增强 | file cron monitor docker |
| **1.16.0 新增** | **db php site store terminal** |

---

## 8. 已知例外：`docker/api.py` 没有迁到 SDK

`plugins/docker/api.py`（1004 行）仍保留自己的 `env_get` / `Err` / 入口解析，没有换成 `Ams`。
原因不是懒：

- 它的核心是**Docker Engine HTTP 协议层**（unix socket / tcp / https、chunked 流、日志复用解包、
  stats 双帧、df 缓存 5 分钟），这部分本来就不属于 SDK 的通用能力，搬过去也是原样搬。
- 剩下的样板（读 env、读 stdin、发 JSON、错误出口）约 80 行，占全文件 8%；
  换收益有限，却要重跑 93 条断言并重新验证流式读取的边界。
- 它是 1.15.0 已上线并跑过真机的插件，稳定性优先于形式统一。

新插件请照 `_template/` 用 SDK。老插件（`file` / `cron` / `monitor` / `docker`）在有实际改动需求时再顺手迁。
