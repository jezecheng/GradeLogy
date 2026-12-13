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

  cards.forEach(function (card) {
    var toggle = card.querySelector('button[data-variant-related][data-related-url][aria-expanded][aria-controls]');
    var panel = card.querySelector('[data-related-panel]');
    if (!toggle || !panel) return;

    var status = panel.querySelector('[data-related-status]');
    var savedResults = panel.querySelector('[data-related-saved-results]');
    var savedList = panel.querySelector('[data-related-saved-list]');
    var systemResults = panel.querySelector('[data-related-system-results]');
    var systemList = panel.querySelector('[data-related-system-list]');
    if (!status || !savedResults || !savedList || !systemResults || !systemList) return;

    var loaded = false;
    var loading = false;

    function setPanelOpen(open) {
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      panel.hidden = !open;
      toggle.textContent = open ? '收起同源变式与相似题' : '查看同源变式与相似题';
    }

    function clearResults() {
      savedList.textContent = '';
      systemList.textContent = '';
      savedResults.hidden = true;
      systemResults.hidden = true;
    }

    function safeLinkUrl(value) {
      if (typeof value !== 'string' || !value.trim()) return '';
      try {
        var url = new URL(value, window.location.href);
        if ((url.protocol !== 'http:' && url.protocol !== 'https:') || url.origin !== window.location.origin) return '';
        return url.href;
      } catch (_error) {
        return '';
      }
    }

    function addText(parent, className, value) {
      if (value === null || value === undefined || value === '') return null;
      var element = document.createElement('p');
      element.className = className;
      element.textContent = Array.isArray(value) ? value.join('、') : String(value);
      parent.appendChild(element);
      return element;
    }

    function addLink(parent, value) {
      var href = safeLinkUrl(value);
      if (!href) return;
      var link = document.createElement('a');
      link.className = 'variant-related-link';
      link.href = href;
      link.textContent = '查看题目';
      parent.appendChild(link);
    }

    function renderSavedVariant(item) {
      var entry = document.createElement('article');
      entry.className = 'variant-related-item';
      addText(entry, 'variant-related-item-title', item.title);
      addText(entry, 'variant-related-source', item.question_type_label);
      addText(entry, 'variant-related-item-stem', item.stem);
      addLink(entry, item.url);
      savedList.appendChild(entry);
    }

    function renderSystemQuestion(item) {
      var entry = document.createElement('article');
      entry.className = 'variant-related-item';
      var source = [];
      if (item.question_no !== null && item.question_no !== undefined && item.question_no !== '') {
        source.push('题号 ' + item.question_no);
      }
      if (item.part_no !== null && item.part_no !== undefined && item.part_no !== '') {
        source.push('部分 ' + item.part_no);
      }
      if (item.year !== null && item.year !== undefined && item.year !== '') source.push(String(item.year));
      if (item.exam_type) source.push(String(item.exam_type));
      addText(entry, 'variant-related-item-title', '相似系统题');
      addText(entry, 'variant-related-item-stem', item.stem);
      if (item.material) source.push(String(item.material));
      addText(entry, 'variant-related-source', source.join(' · '));
      addText(entry, 'variant-related-reasons', item.reasons);
      addLink(entry, item.url);
      systemList.appendChild(entry);
    }

    function loadRelated() {
      if (loaded || loading) return;
      loading = true;
      clearResults();
      status.textContent = '正在加载关联练习…';

      if (typeof window.fetch !== 'function') {
        loading = false;
        status.textContent = '暂时无法加载关联练习，请重试。';
        return;
      }

      window.fetch(toggle.getAttribute('data-related-url'), {
        method: 'GET',
        credentials: 'same-origin',
        headers: { Accept: 'application/json' }
      }).then(function (response) {
        if (!response.ok) throw new Error('Request failed');
        return response.json();
      }).then(function (data) {
        if (!data || data.ok !== true) throw new Error('Invalid response');
        loading = false;

        var variants = Array.isArray(data.related_variants) ? data.related_variants : [];
        variants.forEach(renderSavedVariant);
        savedResults.hidden = variants.length === 0;

        if (data.source_visible === false) {
          loaded = true;
          status.textContent = variants.length
            ? '原题来源当前不可见；仍可查看本账号已保存的同源变式。'
            : '原题来源当前不可见，暂时没有可显示的关联练习。';
          return;
        }

        var questions = Array.isArray(data.similar_questions) ? data.similar_questions : [];
        questions.forEach(renderSystemQuestion);
        systemResults.hidden = questions.length === 0;
        loaded = true;
        status.textContent = variants.length || questions.length
          ? '关联练习已加载。'
          : '暂无可显示的关联练习。';
      }).catch(function () {
        loading = false;
        clearResults();
        status.textContent = '关联练习加载失败，请重试。';
      });
    }

    toggle.hidden = false;
    setPanelOpen(false);
    toggle.addEventListener('click', function () {
      var open = toggle.getAttribute('aria-expanded') !== 'true';
      setPanelOpen(open);
      if (open) loadRelated();
    });
  });
})();
