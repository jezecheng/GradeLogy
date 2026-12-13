(function () {
  'use strict';

  if (typeof document === 'undefined') return;

  var library = document.querySelector('[data-variant-practice-library][data-student-id]');
  if (!library) return;

  var studentId = library.getAttribute('data-student-id');
  if (!studentId || library.__variantPracticeInitialized) return;

  var cards = library.querySelectorAll('[data-variant-practice-card][data-variant-id]');
  if (!cards.length) return;
  library.__variantPracticeInitialized = true;

  var storage = null;
  try {
    if (typeof window !== 'undefined') storage = window.sessionStorage;
  } catch (_error) {
    // Storage may be blocked by the browser; the current page still works.
  }

  function storageKey(variantId) {
    return 'variant-practice:' + encodeURIComponent(studentId) + ':' + encodeURIComponent(variantId);
  }

  function readCompleted(key) {
    if (!storage) return false;
    try {
      return storage.getItem(key) === 'completed';
    } catch (_error) {
      return false;
    }
  }

  function saveCompleted(key) {
    if (!storage) return;
    try {
      storage.setItem(key, 'completed');
    } catch (_error) {
      // Keep the completed state in the DOM for this page view.
    }
  }

  cards.forEach(function (card) {
    var variantId = card.getAttribute('data-variant-id');
    var answer = card.querySelector('textarea[data-variant-answer]');
    var submit = card.querySelector('button[data-variant-submit]');
    var retry = card.querySelector('button[data-variant-retry]');
    var status = card.querySelector('[data-variant-status]');
    var feedback = card.querySelector('[data-variant-feedback]');
    var reference = card.querySelector('details[data-variant-reference][hidden]') ||
      card.querySelector('details[data-variant-reference]');

    if (!variantId || !answer || !submit || !retry || !status || !feedback || !reference) return;

    var key = storageKey(variantId);
    var completed = readCompleted(key);

    function showReference() {
      reference.removeAttribute('hidden');
      reference.open = true;
    }

    function hideReference() {
      reference.open = false;
      reference.setAttribute('hidden', '');
    }

    function updateInProgress() {
      var hasAnswer = answer.value.trim().length > 0;
      status.textContent = hasAnswer ? '进行中' : '未开始';
      submit.disabled = !hasAnswer;
    }

    if (completed) {
      status.textContent = '已完成 · 已查看参考答案';
      feedback.textContent = '本地仅保留完成状态，不保存作答文本；需要重做时可点击“再练一次”。';
      showReference();
      answer.disabled = true;
      submit.disabled = true;
      submit.textContent = '已完成';
      retry.hidden = false;
    } else {
      hideReference();
      feedback.textContent = '';
      answer.disabled = false;
      retry.hidden = true;
      updateInProgress();
    }

    answer.addEventListener('input', function () {
      if (completed) return;
      updateInProgress();
    });

    submit.addEventListener('click', function () {
      if (completed || !answer.value.trim()) return;

      completed = true;
      status.textContent = '已完成 · 已查看参考答案';
      feedback.textContent = '请对照答案自我核对；系统不自动评分，也不会记入错题。';
      showReference();
      answer.disabled = true;
      submit.disabled = true;
      submit.textContent = '已完成';
      retry.hidden = false;
      saveCompleted(key);
    });

    retry.addEventListener('click', function () {
      answer.value = '';
      answer.disabled = false;
      completed = false;
      hideReference();
      status.textContent = '未开始';
      feedback.textContent = '';
      submit.disabled = true;
      submit.textContent = '提交作答并查看参考答案';
      retry.hidden = true;
      if (storage) {
        try {
          storage.removeItem(key);
        } catch (_error) {
          // The reset remains effective in the current page view.
        }
      }
    });

    answer.addEventListener('keydown', function (event) {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        if (!submit.disabled) submit.click();
      }
    });
  });
})();
