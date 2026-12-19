/* 文件管理页：面板只提供 /plugin-ui 静态服务与 /api/plugin/api 通道，
   所有文件语义都在 plugins/file/api.py 里，这里只做交互。 */
(function () {
  "use strict";
  var $ = function (s) { return document.querySelector(s); };
  var esc = Ams.esc;
  var cwd = "/";
  var items = [];
  var sel = new Set();
  var editing = null;
  var searching = false;

  function call(ep, payload) {
    return Ams.api(ep, payload || {}).catch(function (e) {
      Ams.toast(e.message, 3600);
      throw e;
    });
  }

  function byPath(p) {
    for (var i = 0; i < items.length; i++) if (items[i].path === p) return items[i];
    return null;
  }

  function icon(t) {
    return t === "dir" ? "📁" : t === "link" ? "🔗" : "📄";
  }

  /* ---------------------------------------------------------------- 渲染 */
  function renderCrumbs(d) {
    var parts = cwd.split("/").filter(Boolean);
    var html = '<a href="#" data-go="/">/</a>';
    var acc = "";
    parts.forEach(function (p) {
      acc += "/" + p;
      html += '<span class="sep">›</span><a href="#" data-go="' + esc(acc) + '">' + esc(p) + "</a>";
    });
    $("#crumbs").innerHTML = html;
    $("#crumbs").querySelectorAll("a[data-go]").forEach(function (a) {
      a.onclick = function (e) { e.preventDefault(); load(a.dataset.go); };
    });
    $("#up").disabled = cwd === "/";
  }

  function render(d) {
    var tb = $("#rows");
    if (!items.length) {
      tb.innerHTML = '<tr><td colspan="7" class="empty">空目录</td></tr>';
    } else {
      tb.innerHTML = items.map(function (it) {
        return '<tr data-path="' + esc(it.path) + '" data-type="' + esc(it.type) + '">' +
          '<td><input type="checkbox" class="pick" style="width:auto"></td>' +
          '<td class="name"><span class="ico">' + icon(it.type) + "</span>" + esc(it.name) +
          (it.type === "link" && it.target ? ' <span class="small muted">→ ' + esc(it.target) + "</span>" : "") +
          "</td>" +
          "<td>" + (it.type === "dir" ? "-" : Ams.bytes(it.size)) + "</td>" +
          '<td class="small muted">' + Ams.time(it.mtime) + "</td>" +
          '<td class="mono small">' + esc(it.mode) + "</td>" +
          '<td class="small muted">' + esc(it.owner) + "</td>" +
          '<td class="ops">' +
          (it.type === "dir" ? '<button data-act="enter">进入</button>' :
            it.type === "file" ? '<button data-act="edit">编辑</button><button data-act="get">下载</button>' : "") +
          '<button data-act="rename">改名</button><button data-act="perm">权限</button>' +
          '<button data-act="del" class="danger">删除</button>' +
          "</td></tr>";
      }).join("");
    }
    $("#foot").textContent = (searching ? "搜索结果 " : "") + items.length + " 项 · " +
      (d.disk ? "磁盘可用 " + Ams.bytes(d.disk.free) + " / " + Ams.bytes(d.disk.total) : "");
    syncSel();
  }

  function syncSel() {
    sel.clear();
    document.querySelectorAll("#rows tr[data-path]").forEach(function (tr) {
      var box = tr.querySelector(".pick");
      if (box && box.checked) sel.add(tr.dataset.path);
      tr.classList.toggle("sel", !!(box && box.checked));
    });
    $("#selInfo").textContent = sel.size ? "已选 " + sel.size + " 项" : "未选中";
    $("#delBtn").disabled = !sel.size;
    $("#permBtn").disabled = sel.size !== 1;
    $("#unpackBtn").disabled = !(sel.size === 1 && /\.(zip|tar|tar\.gz|tgz)$/i.test([...sel][0] || ""));
  }

  async function load(path) {
    searching = false;
    var q = { path: path || cwd, hidden: $("#hidden").checked };
    var d = await call("list", q);
    cwd = d.path;
    items = d.items || [];
    sel.clear();
    renderCrumbs(d);
    render(d);
  }

  /* ---------------------------------------------------------------- 交互 */
  $("#rows").addEventListener("click", function (e) {
    var tr = e.target.closest("tr[data-path]");
    if (!tr) return;
    var box = tr.querySelector(".pick");
    if (e.target.classList.contains("pick")) { syncSel(); return; }
    var btn = e.target.closest("button[data-act]");
    if (btn) {
      e.stopPropagation();
      var it = byPath(tr.dataset.path);
      var act = btn.dataset.act;
      if (act === "enter") load(it.path);
      else if (act === "edit") openEditor(it.path);
      else if (act === "get") Ams.downloadFile(it.path, function (d, t) {
        $("#foot").textContent = "下载中 " + Math.round(d / t * 100) + "%";
      }).then(function () { Ams.toast("已开始下载"); }).catch(function (err) { Ams.toast(err.message); });
      else if (act === "rename") rename(it);
      else if (act === "perm") chmodSingle(it);
      else if (act === "del") del([it.path]);
      return;
    }
    if (e.target.closest("td.name")) {
      box.checked = !box.checked;
      syncSel();
      return;
    }
  });

  $("#rows").addEventListener("dblclick", function (e) {
    var tr = e.target.closest("tr[data-path]");
    if (!tr) return;
    var it = byPath(tr.dataset.path);
    if (!it) return;
    if (it.type === "dir") load(it.path);
    else if (it.type === "file") openEditor(it.path);
  });

  $("#checkAll").onchange = function () {
    var on = $("#checkAll").checked;
    document.querySelectorAll("#rows .pick").forEach(function (b) { b.checked = on; });
    syncSel();
  };
  $("#hidden").onchange = function () { load(cwd); };
  $("#refresh").onclick = function () { load(cwd); };
  $("#up").onclick = function () { load(cwd.replace(/\/[^/]+\/?$/, "") || "/"); };

  /* ------------------------------------------------------- 通用对话框 */
  function prompt(title, def, hint) {
    return new Promise(function (resolve) {
      $("#promptTitle").textContent = title;
      $("#promptInput").value = def || "";
      $("#promptInput").placeholder = hint || "";
      $("#promptMask").classList.add("on");
      $("#promptInput").focus();
      function done(ok) {
        $("#promptMask").classList.remove("on");
        $("#promptOk").onclick = $("#promptCancel").onclick = null;
        $("#promptInput").onkeydown = null;
        resolve(ok ? $("#promptInput").value.trim() : null);
      }
      $("#promptOk").onclick = function () { done(true); };
      $("#promptCancel").onclick = function () { done(false); };
      $("#promptInput").onkeydown = function (e) {
        if (e.key === "Enter") done(true);
        if (e.key === "Escape") done(false);
      };
    });
  }

  function confirmBox(title, text) {
    return new Promise(function (resolve) {
      $("#confirmTitle").textContent = title;
      $("#confirmText").textContent = text || "";
      $("#confirmMask").classList.add("on");
      function done(ok) {
        $("#confirmMask").classList.remove("on");
        $("#confirmOk").onclick = $("#confirmCancel").onclick = null;
        resolve(ok);
      }
      $("#confirmOk").onclick = function () { done(true); };
      $("#confirmCancel").onclick = function () { done(false); };
    });
  }

  /* ---------------------------------------------------------------- 动作 */
  $("#mkdirBtn").onclick = async function () {
    var name = await prompt("新建目录", "", "目录名");
    if (!name) return;
    await call("mkdir", { path: cwd.replace(/\/$/, "") + "/" + name });
    Ams.toast("已创建");
    load(cwd);
  };

  $("#touchBtn").onclick = async function () {
    var name = await prompt("新建文件", "", "文件名，如 app.log");
    if (!name) return;
    await call("touch", { path: cwd.replace(/\/$/, "") + "/" + name });
    Ams.toast("已创建");
    load(cwd);
  };

  function rename(it) {
    prompt("重命名", it.name, "新名称").then(async function (name) {
      if (!name || name === it.name) return;
      await call("rename", { path: it.path, to: cwd.replace(/\/$/, "") + "/" + name });
      Ams.toast("已重命名");
      load(cwd);
    });
  }

  function chmodSingle(it) {
    prompt("修改权限（八进制）", it.mode, "如 644 / 755").then(async function (mode) {
      if (!mode) return;
      await call("chmod", { path: it.path, mode: mode });
      Ams.toast("权限已更新");
      load(cwd);
    });
  }

  async function del(paths) {
    var one = paths.length === 1;
    var it = one ? byPath(paths[0]) : null;
    var isDir = one && it && it.type === "dir";
    var target = one ? paths[0] : paths.length + " 个文件";
    var ok = await confirmBox("确认删除",
      target + (isDir ? "\n\n目录会连同内容一起删除。" : "") +
      "\n\n默认移入回收站，可以再恢复；回收站里彻底删除才不可恢复。");
    if (!ok) return;
    var failed = 0, freed = false;
    for (var i = 0; i < paths.length; i++) {
      try {
        var r = await call("delete", { path: paths[i], recursive: true });
        if (r && r.trash) freed = true;
      } catch (e) { failed++; }
    }
    Ams.toast(failed ? (paths.length - failed) + " 个已删除，" + failed + " 个失败"
                     : (freed ? "已移入回收站" : "已彻底删除"));
    load(cwd);
  }

  /* ---------------------------------------------------------------- 回收站 */
  var trashRows = [];

  async function trashLoad() {
    var d = await call("trash_list", {});
    trashRows = d.rows || [];
    $("#trashMeta").textContent = d.total + " 条 · " + d.human_size;
    $("#trashHint").textContent = d.enabled
      ? "删除的文件先放这里（" + d.dir + "，上限 " + d.keep + " 条 / " + d.max_mb + "MB，超了自动清最旧）"
      : "回收站当前关闭（P_TRASH=no）：删除即真删，请注意";
    var html = trashRows.map(function (r, i) {
      return "<tr data-id='" + Ams.esc(r.id) + "'>" +
        "<td><input type='checkbox' class='tpick' data-i='" + i + "' style='width:auto'></td>" +
        "<td class='name'>" + (r.kind === "dir" ? "📁 " : r.kind === "link" ? "🔗 " : "📄 ") +
          "<span class='mono'>" + Ams.esc(r.orig) + "</span></td>" +
        "<td class='mono'>" + Ams.esc(r.human_size) + "</td>" +
        "<td class='mono small'>" + Ams.esc(r.time_str) + "</td>" +
        "<td><button class='mini' data-tact='restore' data-id='" + Ams.esc(r.id) + "'>恢复</button> " +
          "<button class='mini danger' data-tact='purge' data-id='" + Ams.esc(r.id) + "'>彻底删</button></td></tr>";
    }).join("");
    $("#trashRows").innerHTML = html || "<tr><td colspan='5' class='empty'>回收站是空的</td></tr>";
    trashSync();
  }

  function trashPicked() {
    return Array.prototype.map.call(document.querySelectorAll("#trashRows .tpick:checked"),
      function (b) { return trashRows[Number(b.dataset.i)].id; });
  }

  function trashSync() {
    var n = trashPicked().length;
    $("#trashRestore").disabled = n === 0;
    $("#trashPurge").disabled = n === 0;
  }

  async function trashRestore(ids) {
    if (!ids || !ids.length) return;
    var ok = await confirmBox("恢复", "把 " + ids.length + " 个条目放回原路径？原位置已有同名文件会跳过。");
    if (!ok) return;
    var d = await call("trash_restore", { ids: ids });
    Ams.toast(d.msg || "已恢复");
    if (d.skipped && d.skipped.length) {
      Ams.toast("跳过：" + d.skipped.map(function (x) { return x.why; }).join("；"), 5000);
    }
    trashLoad();
    load(cwd);
  }

  async function trashPurge(ids) {
    if (!ids || !ids.length) return;
    var ok = await confirmBox("彻底删除", ids.length + " 个条目将被永久删除，无法恢复。确认词请输入 DELETE。");
    if (!ok) return;
    await call("trash_purge", { ids: ids, confirm: "DELETE" });
    Ams.toast("已彻底删除");
    trashLoad();
  }

  $("#trashBtn").onclick = function () {
    $("#trashMask").classList.add("on");
    $("#trashRows").innerHTML = "<tr><td colspan='5' class='empty'>加载中…</td></tr>";
    trashLoad().catch(function () {});
  };
  $("#trashClose").onclick = function () { $("#trashMask").classList.remove("on"); };
  $("#trashAll").onchange = function () {
    var on = this.checked;
    document.querySelectorAll("#trashRows .tpick").forEach(function (b) { b.checked = on; });
    trashSync();
  };
  $("#trashRows").addEventListener("click", function (e) {
    if (e.target.classList.contains("tpick")) { trashSync(); return; }
    var b = e.target.closest("button[data-tact]");
    if (!b) return;
    if (b.dataset.tact === "restore") trashRestore([b.dataset.id]);
    else trashPurge([b.dataset.id]);
  });
  $("#trashRestore").onclick = function () { trashRestore(trashPicked()); };
  $("#trashPurge").onclick = function () { trashPurge(trashPicked()); };
  $("#trashClear").onclick = async function () {
    var ok = await confirmBox("清空回收站", "回收站里的全部内容将被永久删除。确认词请输入 清空。");
    if (!ok) return;
    var word = await prompt("清空回收站", "", "输入 清空 两个字");
    if (word !== "清空") { Ams.toast("确认词不对，已取消"); return; }
    await call("trash_clear", { confirm: "清空" });
    Ams.toast("回收站已清空");
    trashLoad();
  };

  /* ---------------------------------------------------------------- 上传 */
  function progress(on, done, total) {
    var box = $("#progress");
    box.style.display = on ? "block" : "none";
    if (!on) return;
    var pct = total ? Math.round(done / total * 100) : 0;
    $("#progressText").textContent = done == null ? "准备中…" : "上传 " + Ams.bytes(done) + " / " + Ams.bytes(total);
    $("#progressPct").textContent = pct + "%";
    $("#progressBar").style.width = pct + "%";
  }

  $("#uploadBtn").onclick = function () { $("#fileInput").click(); };
  $("#fileInput").onchange = async function (e) {
    var files = Array.prototype.slice.call(e.target.files || []);
    if (!files.length) return;
    progress(true, 0, 0);
    for (var i = 0; i < files.length; i++) {
      var f = files[i];
      try {
        await Ams.uploadFile(cwd, f, function (d, t) { progress(true, d, t); });
        $("#progressText").textContent = f.name + " 完成";
      } catch (err) {
        Ams.toast(f.name + "：" + err.message, 4000);
      }
    }
    setTimeout(function () { progress(false); }, 400);
    e.target.value = "";
    load(cwd);
  };

  /* ---------------------------------------------------------------- 编辑 */
  async function openEditor(path) {
    var d = await call("read", { path: path });
    editing = path;
    $("#editorTitle").textContent = path;
    $("#editorMeta").textContent = (d.binary ? "二进制文件（只读预览）" : Ams.bytes(d.size)) +
      (d.truncated ? " · 已截断" : "") + " · " + d.mode;
    $("#editor").value = d.binary ? "(二进制内容不显示)" : d.text;
    $("#editor").readOnly = !!d.binary || !!d.truncated;
    $("#editorSave").disabled = $("#editor").readOnly;
    $("#editorMask").classList.add("on");
  }

  $("#editorClose").onclick = function () { $("#editorMask").classList.remove("on"); editing = null; };
  $("#editorSave").onclick = async function () {
    if (!editing) return;
    await call("write", { path: editing, text: $("#editor").value });
    Ams.toast("已保存");
    $("#editorMask").classList.remove("on");
    editing = null;
    load(cwd);
  };

  load("/").catch(function () { /* toast 已提示 */ });
  if (!Ams.pluginId) Ams.toast("未识别插件 id，接口调用会失败", 5000);
})();
