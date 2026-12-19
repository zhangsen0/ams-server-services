/* 计划任务页交互。业务全在 plugins/cron/api.py。 */
(function () {
  "use strict";
  var $ = function (s) { return document.querySelector(s); };
  var esc = Ams.esc;
  var tasks = [];
  var presets = [];
  var editing = null;
  var logTask = null;

  function call(ep, payload) {
    return Ams.api(ep, payload || {}).catch(function (e) { Ams.toast(e.message, 3600); throw e; });
  }

  function render(d) {
    tasks = d.tasks || [];
    presets = d.presets || presets;
    $("#cronPill").textContent = d.cron ? "crontab 可用" : "无 crontab";
    $("#cronPill").className = "pill " + (d.cron ? "ok" : "bad");
    var tb = $("#rows");
    if (!tasks.length) {
      tb.innerHTML = '<tr><td colspan="6" class="empty">还没有任务，点右上「新建任务」</td></tr>';
    } else {
      tb.innerHTML = tasks.map(function (t) {
        return "<tr data-id=\"" + esc(t.id) + "\">" +
          '<td><span class="pill ' + (t.enabled ? "ok" : "") + '">' + (t.enabled ? "启用" : "停用") + "</span></td>" +
          "<td>" + esc(t.name) + "</td>" +
          '<td class="mono small">' + esc(t.schedule) + "</td>" +
          '<td class="mono small" style="max-width:320px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(t.cmd) + "</td>" +
          '<td class="small muted">' + (t.last_run ? Ams.time(t.last_run) : "-") + "</td>" +
          '<td class="ops">' +
          '<button class="mini" data-act="run">立即执行</button>' +
          '<button class="mini" data-act="toggle">' + (t.enabled ? "停用" : "启用") + "</button>" +
          '<button class="mini" data-act="edit">编辑</button>' +
          '<button class="mini" data-act="log">日志</button>' +
          '<button class="mini danger" data-act="del">删除</button>' +
          "</td></tr>";
      }).join("");
    }
    $("#foot").textContent = tasks.length + " 个任务";
    if (!$("#fPreset").options.length && presets.length) {
      $("#fPreset").innerHTML = presets.map(function (p) {
        return '<option value="' + esc(p.value) + '">' + esc(p.label) + " → " + esc(p.value) + "</option>";
      }).join("");
    }
  }

  async function load() {
    render(await call("list"));
  }

  $("#refresh").onclick = load;

  $("#rows").addEventListener("click", async function (e) {
    var btn = e.target.closest("button[data-act]");
    if (!btn) return;
    var id = btn.closest("tr").dataset.id;
    var task = tasks.filter(function (t) { return t.id === id; })[0];
    if (!task) return;
    var act = btn.dataset.act;
    if (act === "edit") return openForm(task);
    if (act === "log") return openLog(task);
    if (act === "toggle") {
      render(await call("toggle", { id: id, enabled: !task.enabled }));
      return;
    }
    if (act === "run") {
      await call("run", { id: id });
      Ams.toast("已触发执行，稍后看日志");
      setTimeout(load, 1500);
      return;
    }
    if (act === "del") {
      if (!confirm("删除任务「" + task.name + "」？")) return;
      render(await call("delete", { id: id }));
      Ams.toast("已删除");
    }
  });

  function openForm(task) {
    editing = task || null;
    $("#formTitle").textContent = task ? "编辑任务" : "新建任务";
    $("#fName").value = task ? task.name : "";
    $("#fSchedule").value = task ? task.schedule : "0 3 * * *";
    $("#fCmd").value = task ? task.cmd : "";
    $("#fEnabled").checked = task ? !!task.enabled : true;
    $("#formMask").classList.add("on");
    $("#fName").focus();
  }

  $("#fPreset").onchange = function () {
    if (this.value) $("#fSchedule").value = this.value;
  };
  $("#fCancel").onclick = function () { $("#formMask").classList.remove("on"); };

  $("#fSave").onclick = async function () {
    var body = {
      name: $("#fName").value.trim(),
      schedule: $("#fSchedule").value.trim(),
      cmd: $("#fCmd").value.trim(),
      enabled: $("#fEnabled").checked
    };
    if (editing) body.id = editing.id;
    if (!body.name || !body.cmd) { Ams.toast("名称和命令都要填"); return; }
    var d = await call("save", body);
    $("#formMask").classList.remove("on");
    Ams.toast("已保存");
    render(d);
  };

  function openLog(task) {
    logTask = task;
    $("#logTitle").textContent = "日志 · " + task.name;
    $("#logMask").classList.add("on");
    $("#logText").textContent = "读取中…";
    refreshLog();
  }

  async function refreshLog() {
    if (!logTask) return;
    try {
      var d = await Ams.api("logs", { id: logTask.id, lines: 400 });
      $("#logText").textContent = d.text || "(暂无输出)";
      $("#logPath").textContent = d.path || "";
    } catch (e) {
      $("#logText").textContent = "读取失败：" + e.message;
    }
  }

  $("#logRefresh").onclick = refreshLog;
  $("#logClose").onclick = function () { $("#logMask").classList.remove("on"); logTask = null; };
  $("#newBtn").onclick = function () { openForm(null); };

  load().catch(function () {});
})();
