/* 薄弱点针对性练习 · 前端交互
 * 原生 JS，无外部依赖。所有 AJAX 走 X-CSRF-Token header。
 */
(function () {
  'use strict';

  var csrfToken = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
  var sessionEl = document.getElementById('practice-session-root');
  if (!sessionEl) return;

  var sid = sessionEl.dataset.sid;
  var currentIdx = parseInt(sessionEl.dataset.currentIdx || '1', 10);
  var totalCount = parseInt(sessionEl.dataset.totalCount || '0', 10);

  // ----- 工具 -----
  function setLoading(btn, loading, text) {
    if (!btn) return;
    btn.disabled = !!loading;
    var orig = btn.dataset.origText || btn.textContent;
    if (loading) {
      btn.dataset.origText = orig;
      btn.textContent = text || '处理中…';
    } else {
      btn.textContent = orig;
    }
  }
  function toast(msg, ok) {
    var t = document.createElement('div');
    t.textContent = msg;
    t.style.cssText = 'position:fixed;top:20px;left:50%;transform:translateX(-50%);' +
      'padding:10px 20px;border-radius:8px;color:#fff;font-size:14px;z-index:999;' +
      'background:' + (ok ? '#18794e' : '#c93338') + ';box-shadow:0 2px 12px rgba(0,0,0,.15);' +
      'transition:opacity .3s;';
    document.body.appendChild(t);
    setTimeout(function () { t.style.opacity = '0'; }, 2500);
    setTimeout(function () { t.remove(); }, 3000);
  }
  function doFetch(url, opts) {
    opts = opts || {};
    opts.headers = Object.assign({
      'Content-Type': 'application/json',
      'X-CSRF-Token': csrfToken,
    }, opts.headers || {});
    return fetch(url, opts).then(function (r) {
      return r.json().then(function (data) {
        if (!r.ok) throw new Error(data.error || '请求失败');
        return data;
      });
    });
  }

  // ----- 底部导航浮层（题号点） -----
  var footerNav = document.querySelector('.pp-footer-nav');
  var navDots = document.querySelectorAll('.pp-nav-dot');
  var finishBtn = document.getElementById('pp-finish-btn');

  function highlightCurrent(idx) {
    navDots.forEach(function (dot) {
      var dIdx = parseInt(dot.dataset.idx, 10);
      dot.classList.toggle('is-current', dIdx === idx);
    });
  }
  highlightCurrent(currentIdx);

  navDots.forEach(function (dot) {
    dot.addEventListener('click', function () {
      var targetIdx = parseInt(dot.dataset.idx, 10);
      if (targetIdx === currentIdx) return;
      // 直接跳转：重载页面到该题（服务端会渲染对应题）
      window.location.href = '/student/practice/sessions/' + sid + '?item=' + targetIdx;
    });
  });

  // ----- 进度条和计数更新 -----
  function updateProgress(progress) {
    var bar = document.querySelector('.pp-progress-fill');
    var rateEl = document.querySelector('.pp-progress-meta .rate');
    var countEl = document.querySelector('.pp-progress-meta .count');
    if (bar) bar.style.width = progress.progress_pct + '%';
    if (rateEl) rateEl.textContent = progress.self_rate + '% 自测正确率';
    if (countEl) countEl.textContent = '已答 ' + progress.answered + '/' + progress.total;
  }

  // ----- 保存当前题 -----
  function getJudge() {
    var checked = document.querySelector('input[name="my_judge"]:checked');
    return checked ? checked.value : null;
  }

  function saveCurrentAndGo(nextIdx) {
    var judge = getJudge();
    if (!judge) {
      toast('请先选择自我判定', false);
      return;
    }
    var answer = document.getElementById('pp-answer-textarea');
    var answerVal = answer ? answer.value.trim() : '';

    // 前置校验：空作答 + 判定时温和提示
    if (!answerVal) {
      if (!confirm('还没写下你的解题思路哦，至少写一下再自我判定吧。\n仍然跳过？')) return;
    }

    var saveBtn = document.getElementById('pp-save-btn');
    setLoading(saveBtn, true, '保存中…');

    doFetch('/student/practice/sessions/' + sid + '/items/' + currentIdx + '/save', {
      method: 'POST',
      body: JSON.stringify({ my_answer: answerVal, my_judge: judge }),
    }).then(function (data) {
      toast('已保存', true);
      if (data.all_answered) {
        // 全部判完 → finish
        return doFetch('/student/practice/sessions/' + sid + '/finish', { method: 'POST' });
      } else if (nextIdx && data.next_index !== undefined) {
        window.location.href = '/student/practice/sessions/' + sid + '?item=' + data.next_index;
      } else if (data.next_index) {
        window.location.href = '/student/practice/sessions/' + sid + '?item=' + data.next_index;
      }
    }).then(function (finishData) {
      if (finishData && finishData.redirect) {
        window.location.href = finishData.redirect;
      }
    }).catch(function (err) {
      toast(err.message, false);
    }).finally(function () {
      setLoading(saveBtn, false);
    });
  }

  var saveBtn = document.getElementById('pp-save-btn');
  if (saveBtn) {
    saveBtn.addEventListener('click', function () {
      saveCurrentAndGo();
    });
  }

  // ----- 上一题 -----
  var prevBtn = document.getElementById('pp-prev-btn');
  if (prevBtn) {
    prevBtn.addEventListener('click', function () {
      window.location.href = '/student/practice/sessions/' + sid + '?item=' + Math.max(1, currentIdx - 1);
    });
  }

  // ----- 放弃 -----
  var abandonBtn = document.getElementById('pp-abandon-btn');
  if (abandonBtn) {
    abandonBtn.addEventListener('click', function () {
      if (!confirm('放弃后当前练习进度不会保存到错题本，但已完成的题目记录仍会保留。确认放弃？')) return;
      doFetch('/student/practice/sessions/' + sid + '/abandon', { method: 'POST' })
        .then(function (data) {
          window.location.href = data.redirect || '/student/weak-points';
        }).catch(function (err) { toast(err.message, false); });
    });
  }

  // ----- 底部 finish 按钮 -----
  if (finishBtn) {
    finishBtn.addEventListener('click', function () {
      var judge = getJudge();
      if (!judge) {
        // 检查是否所有题都已判完
        var total = totalCount;
        var answered = sessionEl.dataset.answeredCount || '0';
        if (parseInt(answered, 10) < total) {
          if (!confirm('还有 ' + (total - parseInt(answered, 10)) + ' 题没判完，确定提前结束？')) return;
        } else {
          if (!confirm('当前这道题还没判，确定提前结束？')) return;
        }
      }
      var answer = document.getElementById('pp-answer-textarea');
      var answerVal = answer ? answer.value.trim() : '';
      if (judge) {
        doFetch('/student/practice/sessions/' + sid + '/items/' + currentIdx + '/save', {
          method: 'POST',
          body: JSON.stringify({ my_answer: answerVal, my_judge: judge }),
        }).catch(function () {});
      }
      setTimeout(function () {
        doFetch('/student/practice/sessions/' + sid + '/finish', { method: 'POST' })
          .then(function (data) { window.location.href = data.redirect; })
          .catch(function (err) { toast(err.message, false); });
      }, 300);
    });
  }

  // ----- 键盘导航 -----
  document.addEventListener('keydown', function (e) {
    if (e.target && (e.target.tagName === 'TEXTAREA' || e.target.tagName === 'INPUT')) {
      if (e.target.tagName === 'TEXTAREA' && (e.key === '1' || e.key === '2' || e.key === '3' || e.key === '4')) {
        // 在 textarea 内也允许快速选判定
      } else {
        return;  // textarea/input 内不拦截
      }
    }
    // 数字键快速选判定
    if (e.key === '1') { selectJudge('right'); e.preventDefault(); }
    else if (e.key === '2') { selectJudge('partial'); e.preventDefault(); }
    else if (e.key === '3') { selectJudge('wrong'); e.preventDefault(); }
    else if (e.key === '4') { selectJudge('skip'); e.preventDefault(); }
    else if (e.key === 'ArrowRight' || e.key === 'ArrowRight') {
      // → 保存并下一题（需已判）
      if (getJudge() && saveBtn) saveBtn.click();
      e.preventDefault();
    } else if (e.key === 'ArrowLeft') {
      if (prevBtn) prevBtn.click();
      e.preventDefault();
    } else if (e.key === 'Escape') {
      if (abandonBtn) abandonBtn.click();
    }
  });

  function selectJudge(val) {
    var radio = document.querySelector('input[name="my_judge"][value="' + val + '"]');
    if (radio && !radio.checked) radio.checked = true;
  }
})();
