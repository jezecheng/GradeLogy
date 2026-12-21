/* 学生自主模拟考试 —— Flashcard 交互
 * 计时器、暂停/恢复、答题保存、标记切换、图片上传
 * 全部请求用 fetch + CSRF token；跨会话/刷新状态由服务端持久化
 */
(function () {
  'use strict';

  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';

  // ==================== 通用 ====================
  function postJSON(url, data) {
    return fetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrf,
      },
      body: JSON.stringify(data || {}),
    }).then(function (r) { return r.json().catch(function () { return { ok: false }; }); });
  }

  function fmtTime(sec) {
    sec = Math.max(0, Math.floor(sec));
    var h = Math.floor(sec / 3600);
    var m = Math.floor((sec % 3600) / 60);
    var s = sec % 60;
    if (h > 0) return h + ':' + pad(m) + ':' + pad(s);
    return pad(m) + ':' + pad(s);
  }
  function pad(n) { return n < 10 ? '0' + n : '' + n; }

  // ==================== 启动确认 ====================
  function bindStartModal() {
    var modal = document.getElementById('exam-start-modal');
    if (!modal) return;
    var options = modal.querySelectorAll('.time-option');
    var selectedTime = 0;
    options.forEach(function (el) {
      el.addEventListener('click', function () {
        options.forEach(function (o) { o.classList.remove('selected'); });
        el.classList.add('selected');
        selectedTime = parseInt(el.dataset.seconds || '0', 10);
        var customInput = document.getElementById('exam-time-custom');
        if (customInput) customInput.value = selectedTime;
      });
    });
    var customInput = document.getElementById('exam-time-custom');
    if (customInput) {
      customInput.addEventListener('input', function () {
        options.forEach(function (o) { o.classList.remove('selected'); });
      });
    }
    var cancelBtn = modal.querySelector('[data-start-cancel]');
    if (cancelBtn) cancelBtn.addEventListener('click', function () { modal.close(); });

    var startBtn = modal.querySelector('[data-start-confirm]');
    if (startBtn) {
      startBtn.addEventListener('click', function () {
        var paperSource = modal.dataset.paperSource;
        var paperId = parseInt(modal.dataset.paperId, 10);
        var input = customInput ? parseInt(customInput.value || '0', 10) : selectedTime;
        var limit = (input > 0) ? input : selectedTime;
        if (limit === undefined || isNaN(limit) || limit < 0) limit = 0;
        startBtn.disabled = true;
        startBtn.textContent = '正在准备…';
        postJSON('/student/exams/start', {
          paper_source: paperSource,
          paper_id: paperId,
          time_limit_seconds: limit,
        }).then(function (d) {
          if (d.ok && d.redirect) {
            window.location.href = d.redirect;
          } else {
            alert('启动失败：' + (d.error || '未知错误'));
            startBtn.disabled = false;
            startBtn.textContent = '开始考试';
          }
        }).catch(function () {
          alert('网络错误，请重试');
          startBtn.disabled = false;
          startBtn.textContent = '开始考试';
        });
      });
    }
  }

  // ==================== Flashcard 考试 ====================
  function initSession() {
    var root = document.getElementById('exam-session-root');
    if (!root) return;

    var sid = parseInt(root.dataset.sessionId, 10);
    var total = parseInt(root.dataset.totalQuestions, 10);
    var limit = parseInt(root.dataset.timeLimit, 10);
    var status = root.dataset.status; // active | paused
    var used = parseInt(root.dataset.timeUsed, 10);
    var currentIdx = parseInt(root.dataset.currentIndex, 10) || 1;
    // 每题本地计时 —— 用于上报到服务端累加
    var localElapsedPerAnswer = parseInt(root.dataset.localElapsed || '0', 10);

    // ---- 计时器 ----
    var timerEl = document.getElementById('exam-timer');
    var timerHandle = null;
    var startTs = Math.floor(Date.now() / 1000);  // 本次 resume 的起始时间戳
    var sessionUsed = used;                        // 服务端认可的累计用时

    function renderTimer() {
      var displayUsed = sessionUsed + (status === 'active' ? (Math.floor(Date.now()/1000) - startTs) : 0);
      var remaining = 0;
      var html;
      if (limit > 0) {
        remaining = Math.max(0, limit - displayUsed);
        html = '<span class="icon">⏱</span>' + fmtTime(remaining) +
               '<span class="muted small" style="font-weight:400;margin-left:4px">已用 ' + fmtTime(displayUsed) + '</span>';
        timerEl.classList.toggle('is-warning', remaining > 0 && remaining < 600 && limit > 0);
        timerEl.classList.toggle('is-danger', remaining > 0 && remaining < 120 && limit > 0);
        if (remaining === 0) {
          // 时间到 —— 自动交卷
          stopTimer();
          autoSubmit();
        }
      } else {
        html = '<span class="icon">⏱</span>不限时 · 已用 ' + fmtTime(displayUsed);
      }
      timerEl.innerHTML = html;
    }
    function tick() { renderTimer(); }
    function startTimer() {
      if (timerHandle) return;
      startTs = Math.floor(Date.now() / 1000);
      timerHandle = setInterval(tick, 1000);
      renderTimer();
    }
    function stopTimer() {
      if (timerHandle) { clearInterval(timerHandle); timerHandle = null; }
    }

    // ---- 暂停 ----
    var pausedOverlay = document.getElementById('exam-paused-overlay');
    function pauseExam() {
      stopTimer();
      // 上报 elapsed
      var now = Math.floor(Date.now() / 1000);
      var delta = Math.max(0, now - startTs);
      sessionUsed += delta;
      localElapsedPerAnswer += delta;
      postJSON('/student/exams/sessions/' + sid + '/pause', { elapsed_seconds: delta }).catch(function () {});
      status = 'paused';
      if (pausedOverlay) pausedOverlay.hidden = false;
    }
    function resumeExam() {
      postJSON('/student/exams/sessions/' + sid + '/resume', {}).catch(function () {});
      status = 'active';
      if (pausedOverlay) pausedOverlay.hidden = true;
      startTimer();
    }

    var pauseBtn = document.getElementById('exam-pause-btn');
    var resumeBtn = document.getElementById('exam-resume-btn');
    if (pauseBtn) pauseBtn.addEventListener('click', pauseExam);
    if (resumeBtn) resumeBtn.addEventListener('click', resumeExam);

    // ---- 答题保存 ----
    var currentQuestionIdx = currentIdx;
    var textarea = document.getElementById('exam-answer-textarea');

    function buildAnswerPayload() {
      return {
        answer_text: textarea ? textarea.value : '',
        elapsed_seconds: localElapsedPerAnswer,
      };
    }
    function saveAnswerAndMove(nextIdx) {
      var payload = buildAnswerPayload();
      var saveUrl = '/student/exams/sessions/' + sid + '/answers/' + currentQuestionIdx + '/save';
      postJSON(saveUrl, payload).then(function (d) {
        localElapsedPerAnswer = 0;
        if (!d.ok) {
          console.warn('保存失败', d.error);
        } else {
          refreshNavDots();
        }
        if (nextIdx) {
          goToQuestion(nextIdx);
        }
      });
    }

    function saveTextOnly() {
      var payload = buildAnswerPayload();
      var saveUrl = '/student/exams/sessions/' + sid + '/answers/' + currentQuestionIdx + '/save';
      postJSON(saveUrl, payload).then(function (d) {
        localElapsedPerAnswer = 0;
        if (d.ok) refreshNavDots();
      });
    }

    // 自动保存（每 10 秒），避免长文丢失
    var autoSaveHandle = setInterval(function () {
      if (status !== 'active') return;
      saveTextOnly();
    }, 10000);

    // ---- 导航 ----
    function goToQuestion(idx) {
      if (idx < 1 || idx > total) return;
      // 先保存当前题
      saveAnswerAndMove(null);
      // 跳转刷新页面 —— 这里简单用 query 参数
      var url = window.location.pathname + '?q=' + idx;
      window.location.href = url;
    }

    var prevBtn = document.getElementById('exam-prev-btn');
    var nextBtn = document.getElementById('exam-next-btn');
    var submitBtn = document.getElementById('exam-submit-btn');
    var abandonBtn = document.getElementById('exam-abandon-btn');

    if (prevBtn) prevBtn.addEventListener('click', function () { if (currentQuestionIdx > 1) goToQuestion(currentQuestionIdx - 1); });
    if (nextBtn) nextBtn.addEventListener('click', function () { if (currentQuestionIdx < total) goToQuestion(currentQuestionIdx + 1); });

    if (submitBtn) submitBtn.addEventListener('click', function () {
      var unanswered = parseInt(root.dataset.unanswered || '0', 10);
      var msg = '确定交卷吗？';
      if (unanswered > 0) msg += '\n还有 ' + unanswered + ' 道题未作答，交卷后不能再修改。';
      if (!confirm(msg)) return;
      pauseExam();
      autoSubmit();
    });

    if (abandonBtn) abandonBtn.addEventListener('click', function () {
      if (!confirm('确定放弃本次考试吗？所有答题记录都会保留，但不能继续或补交。')) return;
      postJSON('/student/exams/sessions/' + sid + '/abandon', {}).then(function (d) {
        if (d.ok && d.redirect) window.location.href = d.redirect;
      });
    });

    function autoSubmit() {
      var now = Math.floor(Date.now() / 1000);
      var delta = Math.max(0, now - startTs);
      sessionUsed += delta;
      postJSON('/student/exams/sessions/' + sid + '/submit', { elapsed_seconds: delta }).then(function (d) {
        if (d.ok && d.redirect) window.location.href = d.redirect;
      }).catch(function () {
        alert('交卷请求失败，请刷新页面查看状态');
      });
    }

    // 导航点点击
    var navDots = document.querySelectorAll('.exam-nav-dot');
    navDots.forEach(function (dot) {
      dot.addEventListener('click', function () {
        var idx = parseInt(dot.dataset.idx, 10);
        if (idx && idx !== currentQuestionIdx) goToQuestion(idx);
      });
    });

    // ---- 标记按钮 ----
    var markReviewed = document.getElementById('exam-mark-reviewed');
    var markUncertain = document.getElementById('exam-mark-uncertain');
    var markClear = document.getElementById('exam-mark-clear');

    function currentStatus() {
      var el = document.getElementById('exam-answer-status');
      return el ? el.dataset.status : 'unanswered';
    }

    function refreshMarkButtons() {
      var s = currentStatus();
      if (markReviewed) markReviewed.classList.toggle('active-reviewed', s === 'reviewed');
      if (markUncertain) markUncertain.classList.toggle('active-uncertain', s === 'uncertain');
    }
    refreshMarkButtons();

    function setMark(kind) {
      postJSON('/student/exams/sessions/' + sid + '/answers/' + currentQuestionIdx + '/mark', { mark: kind }).then(function (d) {
        if (d.ok && d.answer) {
          var statusEl = document.getElementById('exam-answer-status');
          if (statusEl) {
            statusEl.dataset.status = d.answer.status;
            statusEl.textContent = statusLabel(d.answer.status);
            statusEl.className = 'ef-status-badge ef-badge-' + d.answer.status;
          }
          refreshMarkButtons();
          refreshNavDots();
        }
      });
    }
    if (markReviewed) markReviewed.addEventListener('click', function () {
      setMark(currentStatus() === 'reviewed' ? null : 'reviewed');
    });
    if (markUncertain) markUncertain.addEventListener('click', function () {
      setMark(currentStatus() === 'uncertain' ? null : 'uncertain');
    });
    if (markClear) markClear.addEventListener('click', function () { setMark(null); });

    function statusLabel(s) {
      return { unanswered: '未作答', answered: '已作答', reviewed: '✓ 已检查', uncertain: '❓ 不确定' }[s] || s;
    }

    function refreshNavDots() {
      // 从服务端重新拉状态
      var fetchUrl = '/student/exams/sessions/' + sid + '/answers/' + currentQuestionIdx;
      // 这里只做一次静默 save + 全量刷新 nav dots
      // 简单实现：重新拉一下整个页面的 nav 状态太重 —— 改为服务端在 save/mark 返回时带答案列表
      // MVP：本地维护当前状态类 —— 用 data attr 渲染
    }

    // ---- 图片上传 ----
    var uploadInput = document.getElementById('exam-image-input');
    var uploadGrid = document.getElementById('exam-image-grid');
    if (uploadInput && uploadGrid) {
      uploadInput.addEventListener('change', function () {
        var files = Array.prototype.slice.call(uploadInput.files || []);
        var currentCount = uploadGrid.querySelectorAll('.eiu-item').length;
        var remaining = Math.max(0, 10 - currentCount);
        if (files.length > remaining) {
          alert('最多上传 10 张图片，当前还能添加 ' + remaining + ' 张');
          files = files.slice(0, remaining);
        }
        files.forEach(function (file) { uploadOneImage(file); });
        uploadInput.value = '';
      });
    }

    function uploadOneImage(file) {
      // 创建临时占位
      var item = document.createElement('div');
      item.className = 'eiu-item eiu-uploading';
      var reader = new FileReader();
      reader.onload = function (ev) {
        var img = document.createElement('img');
        img.src = ev.target.result;
        item.appendChild(img);
        uploadGrid.appendChild(item);
      };
      reader.readAsDataURL(file);

      var fd = new FormData();
      fd.append('image', file);
      var csrfInput = document.querySelector('input[name="_csrf"]');
      var xhr = new XMLHttpRequest();
      xhr.open('POST', '/student/exams/sessions/' + sid + '/answers/' + currentQuestionIdx + '/upload');
      xhr.setRequestHeader('X-CSRF-Token', csrf);
      xhr.onload = function () {
        item.classList.remove('eiu-uploading');
        try {
          var resp = JSON.parse(xhr.responseText);
          if (!resp.ok) throw new Error(resp.error || '上传失败');
          var delBtn = document.createElement('button');
          delBtn.type = 'button';
          delBtn.className = 'eiu-del';
          delBtn.textContent = '×';
          delBtn.title = '删除';
          var basename = resp.path.split('/').pop();
          delBtn.addEventListener('click', function () { deleteImage(item, basename); });
          item.appendChild(delBtn);
          refreshNavDots();
        } catch (e) {
          item.remove();
          alert('上传失败：' + e.message);
        }
      };
      xhr.onerror = function () {
        item.remove();
        alert('网络错误，上传失败');
      };
      xhr.send(fd);
    }

    function deleteImage(itemEl, basename) {
      fetch('/student/exams/sessions/' + sid + '/answers/' + currentQuestionIdx + '/images/' + encodeURIComponent(basename), {
        method: 'DELETE',
        headers: { 'X-CSRF-Token': csrf },
      }).then(function (r) { return r.json(); }).then(function (d) {
        if (d.ok) itemEl.remove();
        else alert('删除失败：' + (d.error || ''));
      }).catch(function () { alert('网络错误'); });
    }

    // ---- 离开保护 ----
    window.addEventListener('beforeunload', function (e) {
      if (status === 'active') {
        // 刷新时先 pause 一下
        var now = Math.floor(Date.now() / 1000);
        var delta = Math.max(0, now - startTs);
        // 同步发一个 pause（navigator.sendBeacon 更稳，但我们 fetch 即可）
        try {
          navigator.sendBeacon('/student/exams/sessions/' + sid + '/pause',
            JSON.stringify({ elapsed_seconds: delta }));
        } catch (ex) {}
        e.preventDefault();
        e.returnValue = '考试进行中，确定要离开吗？系统会自动暂停计时。';
      }
    });

    // ---- 启动计时器 ----
    if (status === 'active') {
      startTimer();
    } else if (status === 'paused' && pausedOverlay) {
      pausedOverlay.hidden = false;
      pausedOverlay.querySelector('[data-paused-since]').textContent =
        pausedOverlay.querySelector('[data-paused-since]').textContent || '考试已暂停';
    }

    // KaTeX
    if (window.renderMathInElement) {
      window.renderMathInElement(document.body, {
        delimiters: [
          { left: '$$', right: '$$', display: true },
          { left: '$', right: '$', display: false },
        ],
        throwOnError: false,
      });
    }
  }

  // ==================== DOMContentLoaded ====================
  document.addEventListener('DOMContentLoaded', function () {
    bindStartModal();
    initSession();
  });

})();
