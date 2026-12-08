(function () {
  'use strict';

  var form = document.getElementById('pg-form');
  if (form) {
    form.querySelectorAll('[data-pg-target]').forEach(function (button) {
      button.addEventListener('click', function () {
        var list = document.getElementById(button.getAttribute('data-pg-target'));
        if (!list) return;
        var boxes = list.querySelectorAll('input[type="checkbox"]');
        var action = button.getAttribute('data-pg-action');
        boxes.forEach(function (box) {
          if (action === 'all') box.checked = true;
          else if (action === 'none') box.checked = false;
          else box.checked = !box.checked;
        });
      });
    });

    form.addEventListener('submit', function (event) {
      if (!form.querySelector('input[name="system_paper_ids"]:checked, input[name="exam_ids"]:checked')) {
        event.preventDefault();
        window.alert('请至少勾选一份参考试卷（系统题库或课程考试）。');
        return;
      }
      var submit = document.getElementById('pg-submit');
      if (submit) {
        submit.disabled = true;
        submit.textContent = '正在提交…';
      }
    });
  }

  var job = document.getElementById('pg-job');
  if (!job) return;

  var statusUrl = job.getAttribute('data-status-url');
  var statusEl = document.getElementById('pg-status');
  var progressEl = document.getElementById('pg-progress');
  var errorEl = document.getElementById('pg-error');
  var resultEl = document.getElementById('pg-result');
  var paperEl = document.getElementById('pg-paper');
  var warnEl = document.getElementById('pg-warn');
  var downloadBtn = document.getElementById('pg-download');
  var copyBtn = document.getElementById('pg-copy');
  var draftBtn = document.getElementById('pg-open-draft');
  var markdown = '';
  var timer = null;
  var labels = { queued: '排队中', running: '生成中', success: '已完成', failed: '失败', cancelled: '已取消' };

  function filename() {
    var now = new Date();
    var stamp = now.getFullYear() + String(now.getMonth() + 1).padStart(2, '0') +
      String(now.getDate()).padStart(2, '0') + '-' + String(now.getHours()).padStart(2, '0') +
      String(now.getMinutes()).padStart(2, '0');
    return '英语智能出题-' + job.getAttribute('data-op-id') + '-' + stamp + '.md';
  }

  function showResult(data) {
    markdown = data.markdown || '';
    if (paperEl) paperEl.innerHTML = data.html || '';
    if (warnEl) warnEl.hidden = !data.truncated;
    if (draftBtn && data.exam_url) {
      draftBtn.href = data.exam_url;
      draftBtn.hidden = false;
    }
    if (resultEl) {
      resultEl.hidden = false;
      resultEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  if (downloadBtn) {
    downloadBtn.addEventListener('click', function () {
      if (!markdown) return;
      var blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' });
      var link = document.createElement('a');
      link.href = URL.createObjectURL(blob);
      link.download = filename();
      document.body.appendChild(link);
      link.click();
      URL.revokeObjectURL(link.href);
      link.remove();
    });
  }

  if (copyBtn) {
    copyBtn.addEventListener('click', function () {
      if (!markdown) return;
      var done = function () { copyBtn.textContent = '已复制'; setTimeout(function () { copyBtn.textContent = '复制 Markdown'; }, 1600); };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(markdown).then(done, function () { window.prompt('复制 Markdown：', markdown); });
      } else {
        window.prompt('复制 Markdown：', markdown);
      }
    });
  }

  function poll() {
    fetch(statusUrl, { headers: { 'Accept': 'application/json' }, credentials: 'same-origin' })
      .then(function (response) {
        if (!response.ok) throw new Error('HTTP ' + response.status);
        return response.json();
      })
      .then(function (data) {
        if (statusEl) statusEl.textContent = labels[data.status] || data.status;
        if (progressEl && data.progress) progressEl.textContent = data.progress;
        if (data.status === 'success') {
          if (errorEl) errorEl.hidden = true;
          showResult(data);
          return;
        }
        if (data.status === 'failed' || data.status === 'cancelled') {
          if (errorEl) {
            errorEl.hidden = false;
            errorEl.textContent = data.error || '任务失败，请稍后重试。';
          }
          return;
        }
        timer = setTimeout(poll, 3000);
      })
      .catch(function (error) {
        if (errorEl) {
          errorEl.hidden = false;
          errorEl.textContent = '状态查询失败：' + error.message + '，3 秒后自动重试…';
        }
        timer = setTimeout(poll, 3000);
      });
  }

  if (timer) clearTimeout(timer);
  poll();
})();
