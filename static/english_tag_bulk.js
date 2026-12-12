/* Keep the teacher workspace current while mother-level tagging runs. */
(function () {
  "use strict";

  var panel = document.querySelector("[data-english-bulk-progress]");
  if (!panel) return;

  var statusNode = panel.querySelector("[data-progress-status]");
  var summaryNode = panel.querySelector("[data-progress-summary]");
  var progressNode = panel.querySelector("[data-progress-bar]");
  var logNode = panel.querySelector("[data-progress-log]");
  var errorNode = panel.querySelector("[data-progress-error]");
  var statusUrl = panel.dataset.statusUrl;
  var timer = null;
  var busy = false;
  var terminalSeen = false;
  var statusLabels = {
    queued: "排队中",
    running: "运行中",
    success: "已完成",
    failed: "失败",
    canceled: "已取消"
  };

  function updateProgress(log) {
    var lines = String(log || "").trim().split("\n");
    var latest = null;
    lines.forEach(function (line) {
      var match = line.match(/已生成\s*(\d+)\s*\/\s*(\d+)\s*个小问标签；失败母题\s*(\d+)/);
      if (match) latest = match;
    });
    if (!latest) return;
    var done = Number(latest[1]);
    var total = Number(latest[2]);
    if (progressNode) {
      progressNode.max = Math.max(1, total);
      progressNode.value = Math.min(done, total);
    }
    if (summaryNode) {
      summaryNode.textContent = "已处理 " + done + "/" + total + " 小问 · 失败母题 " + latest[3];
    }
  }

  async function refresh() {
    if (busy || !statusUrl) return;
    busy = true;
    try {
      var response = await fetch(statusUrl, { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) return;
      var data = await response.json();
      if (statusNode) statusNode.textContent = statusLabels[data.status] || data.status || "未知";
      if (logNode && data.progress_log) {
        logNode.textContent = data.progress_log;
        logNode.scrollTop = logNode.scrollHeight;
        updateProgress(data.progress_log);
      }
      if (errorNode) errorNode.textContent = data.error || "";
      if (!["queued", "running"].includes(data.status) && !terminalSeen) {
        terminalSeen = true;
        if (timer) window.clearInterval(timer);
        window.setTimeout(function () { window.location.reload(); }, 1000);
      }
    } catch (_error) {
      // A transient poll failure should not interrupt the server-side job.
    } finally {
      busy = false;
    }
  }

  refresh();
  timer = window.setInterval(refresh, 4000);
})();
