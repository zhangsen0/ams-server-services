/* Docker 管理前端：零依赖，跑在 /plugin-ui/docker/ui/index.html 的 iframe 里。
 * 所有写操作都在服务端二次校验，这里只负责交互与提示。 */
(function () {
  "use strict";

  var A = window.Ams;
  A.init("docker");
  var esc = A.esc;
  var $ = function (id) { return document.getElementById(id); };

  var S = {
    ver: null, cs: [], imgs: [], nets: [], vols: [],
    group: true, q: "", tab: "containers",
    sig: "", imgsSig: "", netsSig: "", volsSig: "",
    pollTimer: null, modalTimer: null, auto: true, modal: null, hidden: false
  };

  /* ---------------------------------------------------------------- 工具 */
  function api(ep, payload) {
    return A.api(ep, payload || {}).catch(function (e) {
      A.toast(e.message || String(e), 4000);
      throw e;
    });
  }

  function stateDot(state) {
    var map = { running: "s-run", paused: "s-pause", exited: "s-off", dead: "s-err",
                created: "s-off", restarting: "s-pause" };
    return map[state] || "s-off";
  }

  function portsText(ports) {
    if (!ports || !ports.length) return "—";
    return ports.map(function (p) {
      return (p.host ? p.host + "→" : "") + p.container + "/" + p.type;
    }).join("  ");
  }

  function ago(ts) {
    var sec = Math.max(0, Math.floor(Date.now() / 1000 - Number(ts || 0)));
    if (sec < 60) return sec + " 秒前";
    if (sec < 3600) return Math.floor(sec / 60) + " 分钟前";
    if (sec < 86400) return Math.floor(sec / 3600) + " 小时前";
    return Math.floor(sec / 86400) + " 天前";
  }

  /* ------------------------------------------------------------ 顶部状态 */
  function renderVer() {
    var v = S.ver;
    if (!v) {
      $("dot").className = "dk-dot s-err";
      $("status").textContent = "守护进程不可达";
      return;
    }
    $("dot").className = "dk-dot s-run";
    var c = v.counts || {};
    var bits = ["Docker " + (v.version || "?"), "API " + (v.api_version || "?")];
    bits.push("容器 " + c.running + "/" + c.containers + " 运行");
    bits.push("镜像 " + c.images);
    if (v.remote) bits.push("远端 " + v.endpoint + (v.plaintext ? "（明文）" : ""));
    if (!v.allow_exec) bits.push("exec 关闭");
    $("status").textContent = bits.join(" · ");
    $("status").title = v.endpoint + " · " + (v.kernel || "");
  }

  /* -------------------------------------------------------------- 容器页 */
  function containerItem(c) {
    var ops = [];
    if (c.state === "running") {
      ops.push('<button class="mini" data-act="stop" data-id="' + esc(c.id) + '">停止</button>');
      ops.push('<button class="mini" data-act="restart" data-id="' + esc(c.id) + '">重启</button>');
    } else if (c.state === "paused") {
      ops.push('<button class="mini" data-act="unpause" data-id="' + esc(c.id) + '">继续</button>');
    } else {
      ops.push('<button class="mini primary" data-act="start" data-id="' + esc(c.id) + '">启动</button>');
    }
    ops.push('<button class="mini" data-act="logs" data-id="' + esc(c.id) + '" data-name="' + esc(c.name) + '">日志</button>');
    ops.push('<button class="mini" data-act="detail" data-id="' + esc(c.id) + '" data-name="' + esc(c.name) + '">详情</button>');
    if (S.ver && S.ver.allow_exec && c.state === "running") {
      ops.push('<button class="mini" data-act="exec" data-id="' + esc(c.id) + '" data-name="' + esc(c.name) + '">命令</button>');
    }
    ops.push('<button class="mini danger" data-act="remove" data-id="' + esc(c.id) + '" data-name="' + esc(c.name) + '">删除</button>');
    var health = c.health ? '<span class="dk-badge h-' + esc(c.health) + '">' + esc(c.health) + "</span>" : "";
    var tag = c.project ? '<span class="dk-tag" title="compose 项目">' + esc(c.project) +
      (c.service ? "/" + esc(c.service) : "") + "</span>" : "";
    return '<div class="dk-item" data-id="' + esc(c.id) + '">' +
      '<span class="dk-dot ' + stateDot(c.state) + '" title="' + esc(c.state) + '"></span>' +
      '<div class="dk-main">' +
        '<div class="dk-name">' + esc(c.name) + tag + health + "</div>" +
        '<div class="dk-sub mono">' + esc(c.image) + "</div>" +
        '<div class="dk-sub">' + esc(c.status) + ' · <span class="mono">' + esc(portsText(c.ports)) + "</span></div>" +
      "</div>" +
      '<div class="dk-ops">' + ops.join("") + "</div>" +
    "</div>";
  }

  function renderContainers() {
    var list = S.cs || [];
    var q = S.q.trim().toLowerCase();
    if (q) {
      list = list.filter(function (c) {
        return (c.name + " " + c.image + " " + c.project + " " + c.state + " " + c.status)
          .toLowerCase().indexOf(q) >= 0;
      });
    }
    var box = $("cList");
    if (!list.length) {
      box.innerHTML = '<div class="dk-empty">' + (S.cs.length ? "没有匹配的容器" : "还没有容器，去「创建」页建一个") + "</div>";
      return;
    }
    if (!S.group) {
      box.innerHTML = list.map(containerItem).join("");
      return;
    }
    var groups = {}, order = [];
    list.forEach(function (c) {
      var key = c.project || "";
      if (!groups[key]) { groups[key] = []; order.push(key); }
      groups[key].push(c);
    });
    box.innerHTML = order.map(function (key) {
      var arr = groups[key];
      var head = key
        ? '<div class="dk-group"><b>' + esc(key) + "</b>" +
          '<span class="small muted">' + arr.length + " 个容器</span>" +
          '<span class="grow"></span>' +
          '<button class="mini" data-cp="start" data-p="' + esc(key) + '">全部启动</button>' +
          '<button class="mini" data-cp="restart" data-p="' + esc(key) + '">全部重启</button>' +
          '<button class="mini" data-cp="stop" data-p="' + esc(key) + '">全部停止</button></div>'
        : '<div class="dk-group"><b>独立容器</b><span class="small muted">' + arr.length + "</span></div>";
      return head + arr.map(containerItem).join("");
    }).join("");
  }

  function loadContainers(force) {
    return api("list").then(function (d) {
      var sig = JSON.stringify(d.items);
      if (force || sig !== S.sig) {
        S.sig = sig;
        S.cs = d.items || [];
        renderContainers();
      }
    });
  }

  function loadVer() {
    return api("version").then(function (d) {
      S.ver = d;
      renderVer();
    }).catch(function () {
      S.ver = null;
      renderVer();
    });
  }

  /* -------------------------------------------------------------- 镜像页 */
  function renderImages() {
    var list = S.imgs || [];
    var q = S.q.trim().toLowerCase();
    if (q) list = list.filter(function (i) { return i.tags.join(" ").toLowerCase().indexOf(q) >= 0; });
    if (!list.length) {
      $("iList").innerHTML = '<div class="dk-empty">没有镜像</div>';
      return;
    }
    $("iList").innerHTML = list.map(function (i) {
      var tag = i.tags[0];
      return '<div class="dk-item">' +
        '<span class="dk-dot ' + (i.dangling ? "s-off" : "s-run") + '"></span>' +
        '<div class="dk-main">' +
          '<div class="dk-name mono">' + esc(tag) + "</div>" +
          '<div class="dk-sub">' + esc(i.size_h) + " · " + esc(i.id) +
            (i.containers ? " · 被 " + i.containers + " 个容器使用" : "") +
            " · " + esc(ago(i.created)) + "</div>" +
        "</div>" +
        '<div class="dk-ops">' +
          '<button class="mini danger" data-rmi="' + esc(tag) + '">删除</button>' +
        "</div></div>";
    }).join("");
    var dl = $("imgList");
    if (dl) {
      dl.innerHTML = list.filter(function (i) { return !i.dangling; }).map(function (i) {
        return '<option value="' + esc(i.tags[0]) + '"></option>';
      }).join("");
    }
  }

  function loadImages(force) {
    return api("images").then(function (d) {
      var sig = JSON.stringify(d.items);
      if (force || sig !== S.imgsSig) {
        S.imgsSig = sig;
        S.imgs = d.items || [];
        renderImages();
      }
    });
  }

  /* --------------------------------------------------------- 网络 / 卷 */
  function loadNets() {
    return api("networks").then(function (d) {
      var sig = JSON.stringify(d.items);
      if (sig !== S.netsSig) {
        S.netsSig = sig;
        S.nets = d.items || [];
        $("nList").innerHTML = S.nets.map(function (n) {
          return '<div class="dk-item">' +
            '<div class="dk-main">' +
              '<div class="dk-name mono">' + esc(n.name) + (n.builtin ? ' <span class="dk-tag">内置</span>' : "") + "</div>" +
              '<div class="dk-sub">' + esc(n.driver) + " · " + esc(n.scope) + " · 容器 " + n.containers + " · " + esc(n.id) + "</div>" +
            "</div>" +
            '<div class="dk-ops">' + (n.builtin ? "" :
              '<button class="mini danger" data-rmnet="' + esc(n.id) + '" data-name="' + esc(n.name) + '">删除</button>') + "</div>" +
          "</div>";
        }).join("") || '<div class="dk-empty">没有网络</div>';
        var sel = $("cfNet");
        if (sel) {
          var cur = sel.value;
          sel.innerHTML = '<option value="">默认 bridge</option>' + S.nets
            .filter(function (n) { return n.name !== "host" && n.name !== "none"; })
            .map(function (n) { return '<option value="' + esc(n.name) + '">' + esc(n.name) + "</option>"; })
            .join("");
          sel.value = cur;
        }
      }
    });
  }

  function loadVols() {
    return api("volumes").then(function (d) {
      var sig = JSON.stringify(d.items);
      if (sig !== S.volsSig) {
        S.volsSig = sig;
        S.vols = d.items || [];
        $("vList").innerHTML = S.vols.map(function (v) {
          return '<div class="dk-item">' +
            '<div class="dk-main">' +
              '<div class="dk-name mono">' + esc(v.name) + "</div>" +
              '<div class="dk-sub">' + esc(v.driver) + " · " + esc(v.mount || "—") + "</div>" +
            "</div>" +
            '<div class="dk-ops"><button class="mini danger" data-rmvol="' + esc(v.name) + '">删除</button></div>' +
          "</div>";
        }).join("") || '<div class="dk-empty">没有数据卷</div>';
      }
    });
  }

  /* -------------------------------------------------------------- 存储页 */
  function loadDf(fresh) {
    var info = $("dfInfo");
    info.textContent = fresh ? "重算中，daemon 要遍历所有层，可能要 1-2 分钟…" : "统计中…";
    return api("df", { fresh: !!fresh }).then(function (d) {
      info.textContent = d.cached
        ? "缓存于 " + (d.age || 0) + " 秒前（5 分钟内不重复统计）"
        : "刚刚统计（缓存 5 分钟）";
      var cards = [
        ["镜像层", d.layers_h], ["镜像", d.images_h], ["容器可写层", d.containers_h],
        ["数据卷", d.volumes_h], ["合计", d.total_h]
      ];
      $("dfBox").innerHTML = cards.map(function (kv) {
        return '<div class="dk-stat"><span class="small muted">' + esc(kv[0]) + "</span><b>" + esc(kv[1]) + "</b></div>";
      }).join("");
    }).catch(function () {
      info.textContent = "统计失败";
    });
  }

  /* --------------------------------------------------------------- 弹窗 */
  function openModal(title, html, opts) {
    opts = opts || {};
    if (S.modalTimer) { clearInterval(S.modalTimer); S.modalTimer = null; }
    $("mTitle").textContent = title;
    $("mBody").innerHTML = html;
    $("modal").hidden = false;
    S.modal = opts.kind || "info";
    var act = $("mAction");
    if (opts.action) {
      act.hidden = false;
      act.textContent = opts.action.label;
      act.onclick = opts.action.onclick;
    } else {
      act.hidden = true;
      act.onclick = null;
    }
  }

  function closeModal() {
    $("modal").hidden = true;
    S.modal = null;
    if (S.modalTimer) { clearInterval(S.modalTimer); S.modalTimer = null; }
  }

  function openLogs(id, name) {
    openModal("日志 · " + name,
      '<div class="toolbar">' +
        '<select class="dk-input" id="lgTail">' +
          '<option value="100">最近 100 行</option>' +
          '<option value="500" selected>最近 500 行</option>' +
          '<option value="2000">最近 2000 行</option>' +
        "</select>" +
        '<label class="row small"><input type="checkbox" id="lgAuto" checked style="width:auto"> 每 3 秒刷新</label>' +
        '<span class="grow"></span><span class="small muted" id="lgInfo"></span>' +
      "</div>" +
      '<pre class="dk-log" id="lgBox">加载中…</pre>', { kind: "logs" });

    function pull() {
      if ($("modal").hidden) return;
      api("logs", { id: id, tail: Number($("lgTail").value) }).then(function (d) {
        var box = $("lgBox");
        if (!box) return;
        var atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 40;
        var text = (d.stdout || "") + (d.stderr ? (d.stdout ? "\n" : "") + d.stderr : "");
        box.textContent = text || "（没有输出）";
        if (atBottom) box.scrollTop = box.scrollHeight;
        $("lgInfo").textContent = (d.tty ? "TTY " : "") + d.bytes + " 字节" +
          (d.truncated ? " · 已截断（256KB）" : "");
      });
    }
    pull();
    $("lgTail").onchange = pull;
    S.modalTimer = setInterval(function () {
      if (!$("modal").hidden && $("lgAuto") && $("lgAuto").checked) pull();
    }, 3000);
  }

  function openDetail(id, name) {
    openModal("详情 · " + name, '<div class="dk-empty">读取中…</div>', {
      kind: "detail",
      action: {
        label: "显示敏感值",
        onclick: function () { openDetailReveal(id, name); }
      }
    });
    api("inspect", { id: id }).then(function (d) {
      var rows = [
        ["镜像", d.image + "（" + d.image_id + "）"],
        ["状态", d.state + (d.running ? "" : "，退出码 " + d.exit_code)],
        ["重启策略", d.restart_policy + "，已重启 " + d.restart_count + " 次"],
        ["启动时间", d.started || "—"],
        ["端口", portsText(d.ports)],
        ["网络", Object.keys(d.networks || {}).map(function (k) {
          return k + (d.networks[k] ? "=" + d.networks[k] : "");
        }).join("，") || "—"],
        ["项目", d.project || "—"],
        ["入口", (d.entrypoint || []).join(" ") || "—"],
        ["命令", (d.cmd || []).join(" ") || "—"],
        ["工作目录", d.workdir || "—"],
        ["日志文件", d.log_path || "—"]
      ];
      var html = '<table class="dk-kv">' + rows.map(function (r) {
        return "<tr><th>" + esc(r[0]) + "</th><td class=\"mono\">" + esc(r[1]) + "</td></tr>";
      }).join("") + "</table>";

      html += '<h4 class="dk-h">资源</h4><div class="dk-live" id="dtLive">采样中…</div>';
      html += '<h4 class="dk-h">挂载</h4>';
      html += (d.mounts || []).length
        ? '<table class="dk-kv">' + d.mounts.map(function (m) {
            return "<tr><th>" + esc(m.type) + "</th><td class=\"mono\">" +
              esc(m.src) + " → " + esc(m.dst) + (m.rw ? "" : " (只读)") + "</td></tr>";
          }).join("") + "</table>"
        : '<div class="small muted">无挂载</div>';
      html += '<h4 class="dk-h">环境变量' + (d.masked ? '（敏感值已打码）' : "") + "</h4>";
      html += (d.env || []).length
        ? '<pre class="dk-log small">' + esc((d.env || []).join("\n")) + "</pre>"
        : '<div class="small muted">无</div>';
      if (Object.keys(d.labels || {}).length) {
        html += '<h4 class="dk-h">标签</h4><pre class="dk-log small">' +
          esc(Object.keys(d.labels).map(function (k) { return k + "=" + d.labels[k]; }).join("\n")) + "</pre>";
      }
      $("mBody").innerHTML = html;
      if (d.running) liveStats(id);
    }).catch(function () { $("mBody").innerHTML = '<div class="dk-empty">读取失败</div>'; });
  }

  function openDetailReveal(id, name) {
    api("inspect", { id: id, reveal: 1 }).then(function (d) {
      var html = '<div class="small">以下是明文环境变量，注意屏幕与录屏风险。</div>' +
        '<pre class="dk-log small">' + esc((d.env || []).join("\n")) + "</pre>";
      openModal("详情 · " + name + "（明文）", html, { kind: "detail" });
    });
  }

  function liveStats(id) {
    function tick() {
      if ($("modal").hidden || !$("dtLive")) return;
      api("stats", { id: id }).then(function (s) {
        var box = $("dtLive");
        if (!box) return;
        var cpu = s.cpu_known ? s.cpu_pct + "%" : "不可用";
        var mem = s.mem_known
          ? s.mem_used_h + " / " + s.mem_limit_h + "（" + s.mem_pct + "%）"
          : "该 daemon 未提供内存记账";
        box.innerHTML =
          '<div class="dk-grid">' +
            "<div><span class=\"small muted\">CPU</span><b>" + esc(cpu) + "</b></div>" +
            "<div><span class=\"small muted\">内存</span><b>" + esc(mem) + "</b></div>" +
            "<div><span class=\"small muted\">网络</span><b>" + esc(s.net_rx_h) + " ↓ / " + esc(s.net_tx_h) + " ↑</b></div>" +
            "<div><span class=\"small muted\">磁盘</span><b>" + esc(s.blk_read_h) + " 读 / " + esc(s.blk_write_h) + " 写</b></div>" +
            "<div><span class=\"small muted\">进程</span><b>" + esc(String(s.pids || 0)) + "</b></div>" +
            "<div><span class=\"small muted\">采样</span><b>" + (s.sampled === "double" ? "两帧" : "单帧") + "</b></div>" +
          "</div>";
      }).catch(function () {
        var box = $("dtLive");
        if (box) box.textContent = "采样失败";
      });
    }
    tick();
    if (S.modalTimer) clearInterval(S.modalTimer);
    S.modalTimer = setInterval(tick, 2000);
  }

  function openExec(id, name) {
    openModal("执行命令 · " + name,
      '<div class="small muted">只能单条非交互执行：没有 stdin，超时 20 秒，输出截断 64KB。</div>' +
      '<div class="toolbar"><input class="dk-input grow mono" id="exCmd" placeholder="ls /data"></div>' +
      '<pre class="dk-log" id="exOut">等待命令…</pre>', { kind: "exec" });
    $("exCmd").focus();
    $("exCmd").onkeydown = function (e) {
      if (e.key === "Enter") run();
    };
    function run() {
      var text = ($("exCmd").value || "").trim();
      if (!text) return;
      var cmd = text.split(/\s+/);
      $("exOut").textContent = "执行中…";
      api("exec", { id: id, cmd: cmd, timeout: 20 }).then(function (d) {
        var out = d.stdout || "";
        if (d.stderr) out += (out ? "\n--- stderr ---\n" : "") + d.stderr;
        $("exOut").textContent = (out || "（无输出）") +
          "\nexit=" + d.exit_code + (d.truncated ? "（已截断）" : "");
      }).catch(function (e) {
        $("exOut").textContent = "失败：" + (e.message || e);
      });
    }
  }

  function askRemove(kind, id, name) {
    openModal("删除" + kind, 
      '<div class="small">把名字 <b class="mono">' + esc(name) +
      '</b> 填进下面的框才会执行，删除不可恢复。</div>' +
      '<div class="toolbar"><input class="dk-input grow mono" id="cfm" placeholder="' + esc(name) + '">' +
      '<button class="mini danger" id="cfmGo">确认删除</button></div>', { kind: "confirm" });
    $("cfm").focus();
    $("cfmGo").onclick = function () {
      var val = ($("cfm").value || "").trim();
      if (val !== name) { A.toast("确认词不一致"); return; }
      doRemove(kind, id, name);
    };
  }

  function doRemove(kind, id, name) {
    if (kind === "容器") {
      api("action", { id: id, action: "remove", confirm: name, force: true })
        .then(function () { A.toast("已删除容器 " + name); closeModal(); refresh(); });
    } else if (kind === "镜像") {
      api("rmi", { image: id }).then(function () {
        A.toast("已删除镜像 " + id); closeModal(); loadImages(true);
      });
    } else if (kind === "网络") {
      api("rmnetwork", { id: id }).then(function () {
        A.toast("已删除网络 " + name); closeModal(); loadNets();
      });
    } else if (kind === "数据卷") {
      api("rmvolume", { name: id, confirm: id }).then(function () {
        A.toast("已删除卷 " + name); closeModal(); loadVols();
      });
    }
  }

  /* ------------------------------------------------------------- 操作 */
  function act(id, action, name) {
    var label = { start: "启动", stop: "停止", restart: "重启", pause: "暂停", unpause: "继续" }[action];
    A.toast(label + " " + (name || id) + " …");
    api("action", { id: id, action: action }).then(function () {
      A.toast(label + "完成");
      setTimeout(refresh, 600);
    });
  }

  function composeAct(project, action) {
    A.toast("项目 " + project + "：" + action + " 中…");
    api("compose", { project: project, action: action }).then(function (d) {
      A.toast((d.ok ? "完成：" : "部分失败：") + (d.done.length ? d.done.join(",") : "无需操作") +
        (d.failed.length ? "；失败 " + d.failed.length : ""), 4000);
      setTimeout(refresh, 800);
    });
  }

  /* ------------------------------------------------------- 创建表单 */
  function addRow(kind) {
    var wrap = { port: $("cfPorts"), env: $("cfEnv"), bind: $("cfBinds") }[kind];
    var row = document.createElement("div");
    row.className = "dk-row";
    if (kind === "port") {
      row.innerHTML = '<input class="dk-input mono" placeholder="宿主 8080"><input class="dk-input mono" placeholder="容器 80">' +
        '<select class="dk-input"><option>tcp</option><option>udp</option></select>' +
        '<button class="mini" type="button" data-del="1">×</button>';
    } else if (kind === "env") {
      row.innerHTML = '<input class="dk-input mono" placeholder="KEY"><input class="dk-input mono" placeholder="值">' +
        '<button class="mini" type="button" data-del="1">×</button>';
    } else {
      row.innerHTML = '<input class="dk-input mono" placeholder="/host/path"><input class="dk-input mono" placeholder="/container/path">' +
        '<label class="row small"><input type="checkbox" style="width:auto"> 只读</label>' +
        '<button class="mini" type="button" data-del="1">×</button>';
    }
    wrap.appendChild(row);
  }

  function collectCreate() {
    var image = ($("cfImage").value || "").trim();
    if (!image) throw new Error("镜像不能为空");
    var ports = [];
    Array.prototype.forEach.call($("cfPorts").children, function (row) {
      var ins = row.querySelectorAll("input, select");
      var h = (ins[0].value || "").trim(), c = (ins[1].value || "").trim();
      if (!h && !c) return;
      if (!h || !c) throw new Error("端口映射要同时填宿主和容器端口");
      ports.push([Number(h), Number(c), ins[2].value]);
    });
    var env = [];
    Array.prototype.forEach.call($("cfEnv").children, function (row) {
      var ins = row.querySelectorAll("input");
      var k = (ins[0].value || "").trim(), v = ins[1].value || "";
      if (!k) return;
      env.push([k, v]);
    });
    var binds = [];
    Array.prototype.forEach.call($("cfBinds").children, function (row) {
      var ins = row.querySelectorAll("input");
      var src = (ins[0].value || "").trim(), dst = (ins[1].value || "").trim();
      if (!src && !dst) return;
      if (!src.startsWith("/") || !dst.startsWith("/")) throw new Error("挂载两侧都必须是绝对路径");
      binds.push(src + ":" + dst + (ins[2].checked ? ":ro" : ""));
    });
    var cmd = ($("cfCmd").value || "").split("\n").map(function (s) { return s.trim(); })
      .filter(function (s) { return s.length; });
    return {
      image: image,
      name: ($("cfName").value || "").trim(),
      restart: $("cfRestart").value,
      network: $("cfNet").value,
      ports: ports, env: env, binds: binds, cmd: cmd,
      start: $("cfStart").checked
    };
  }

  function submitCreate() {
    var body;
    try {
      body = collectCreate();
    } catch (e) {
      A.toast(e.message, 4000);
      return;
    }
    if (!body.image) { A.toast("先填镜像"); return; }
    var btn = $("cfSubmit");
    btn.disabled = true;
    btn.textContent = "创建中…";
    api("create", body).then(function (d) {
      A.toast("已创建 " + d.name + (d.started ? " 并启动" : "（未启动）"), 4000);
      refresh();
      switchTab("containers");
    }).catch(function () {}).then(function () {
      btn.disabled = false;
      btn.textContent = "创建";
    });
  }

  function resetCreate() {
    ["cfImage", "cfName", "cfCmd"].forEach(function (id) { $(id).value = ""; });
    $("cfPorts").innerHTML = "";
    $("cfEnv").innerHTML = "";
    $("cfBinds").innerHTML = "";
    $("cfRestart").value = "unless-stopped";
    $("cfStart").checked = true;
  }

  /* ------------------------------------------------------------- 刷新 */
  function refresh() {
    loadVer();
    if (S.tab === "containers") loadContainers(true);
    if (S.tab === "images") loadImages(true);
    if (S.tab === "networks") loadNets();
    if (S.tab === "volumes") loadVols();
  }

  function tick() {
    if (S.hidden || !$("auto").checked || S.modal) return;
    loadVer();
    if (S.tab === "containers") loadContainers(false);
    if (S.tab === "images") loadImages(false);
    if (S.tab === "storage") loadDf(false);
  }

  function switchTab(sec) {
    S.tab = sec;
    Array.prototype.forEach.call(document.querySelectorAll(".dk-tabs button"), function (b) {
      b.classList.toggle("on", b.dataset.sec === sec);
    });
    Array.prototype.forEach.call(document.querySelectorAll(".dk-sec"), function (s) {
      s.classList.toggle("on", s.id === "sec-" + sec);
    });
    if (sec === "containers") loadContainers(true);
    if (sec === "images") loadImages(true);
    if (sec === "networks") loadNets();
    if (sec === "volumes") loadVols();
    if (sec === "storage") loadDf(false);
    if (sec === "create") { loadImages(); loadNets(); }
  }

  /* ------------------------------------------------------------- 绑定 */
  $("tabs").addEventListener("click", function (e) {
    var b = e.target.closest("button[data-sec]");
    if (b) switchTab(b.dataset.sec);
  });

  $("auto").addEventListener("change", function () {
    A.toast(this.checked ? "自动刷新已开" : "自动刷新已关");
  });

  $("refresh").addEventListener("click", function () { refresh(); A.toast("已刷新"); });
  $("q").addEventListener("input", function () {
    S.q = this.value;
    if (S.tab === "containers") renderContainers();
    if (S.tab === "images") renderImages();
  });
  $("group").addEventListener("change", function () {
    S.group = this.checked;
    renderContainers();
  });
  $("addBtn").addEventListener("click", function () { switchTab("create"); });

  $("cList").addEventListener("click", function (e) {
    var cp = e.target.closest("button[data-cp]");
    if (cp) { composeAct(cp.dataset.p, cp.dataset.cp); return; }
    var b = e.target.closest("button[data-act]");
    if (!b) return;
    var id = b.dataset.id, name = b.dataset.name || id, a = b.dataset.act;
    if (a === "logs") return openLogs(id, name);
    if (a === "detail") return openDetail(id, name);
    if (a === "exec") return openExec(id, name);
    if (a === "remove") return askRemove("容器", id, name);
    act(id, a, name);
  });

  $("iList").addEventListener("click", function (e) {
    var b = e.target.closest("button[data-rmi]");
    if (b) askRemove("镜像", b.dataset.rmi, b.dataset.rmi);
  });

  $("nList").addEventListener("click", function (e) {
    var b = e.target.closest("button[data-rmnet]");
    if (b) askRemove("网络", b.dataset.rmnet, b.dataset.name);
  });

  $("vList").addEventListener("click", function (e) {
    var b = e.target.closest("button[data-rmvol]");
    if (b) askRemove("数据卷", b.dataset.rmvol, b.dataset.rmvol);
  });

  $("pullBtn").addEventListener("click", function () {
    var img = ($("pullImage").value || "").trim();
    if (!img) { A.toast("填个镜像名"); return; }
    var btn = this;
    btn.disabled = true;
    btn.textContent = "拉取中…";
    A.toast("开始拉取 " + img + "，大镜像可能要几分钟");
    api("pull", { image: img }).then(function (d) {
      A.toast("拉取完成：" + (d.status || img), 4000);
      $("pullImage").value = "";
      loadImages(true);
    }).catch(function () {}).then(function () {
      btn.disabled = false;
      btn.textContent = "拉取";
    });
  });

  $("pruneImg").addEventListener("click", function () {
    api("prune", { what: "images" }).then(function (d) {
      A.toast("清理完成，释放 " + d.space_h, 4000);
      loadImages(true);
    });
  });

  $("dfFresh").addEventListener("click", function () { loadDf(true); });

  document.querySelector(".dk-prunes").addEventListener("click", function (e) {
    var b = e.target.closest("button[data-prune]");
    if (!b) return;
    var what = b.dataset.prune;
    var names = { containers: "已停止容器", images: "悬空镜像", volumes: "未使用卷",
                  networks: "未使用网络", builder: "构建缓存" };
    openModal("清理" + names[what],
      '<div class="small">清理 <b>' + esc(names[what]) + '</b>，不可恢复。确认？</div>' +
      '<div class="toolbar"><button class="mini danger" id="pGo">确认清理</button></div>', { kind: "confirm" });
    $("pGo").onclick = function () {
      $("pGo").disabled = true;
      api("prune", { what: what }).then(function (d) {
        A.toast("释放 " + d.space_h + "，删除 " + d.deleted.length + " 项", 4000);
        closeModal();
        loadDf(true);
        loadImages(true);
      }).catch(function () { $("pGo").disabled = false; });
    };
  });

  document.querySelectorAll("button[data-add]").forEach(function (b) {
    b.addEventListener("click", function () { addRow(b.dataset.add); });
  });
  document.body.addEventListener("click", function (e) {
    var d = e.target.closest("button[data-del]");
    if (d) d.parentNode.remove();
  });

  $("cfSubmit").addEventListener("click", submitCreate);
  $("cfReset").addEventListener("click", resetCreate);
  $("mClose").addEventListener("click", closeModal);
  $("modal").addEventListener("click", function (e) {
    if (e.target === $("modal")) closeModal();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && !$("modal").hidden) closeModal();
  });
  document.addEventListener("visibilitychange", function () {
    S.hidden = document.hidden;
  });

  /* --------------------------------------------------------------- 启动 */
  resetCreate();
  loadVer();
  switchTab("containers");
  S.pollTimer = setInterval(tick, 5000);
})();
