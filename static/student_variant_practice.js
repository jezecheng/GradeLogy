(function () {
  'use strict';

  if (typeof document === 'undefined') return;

  var library = document.querySelector('[data-variant-practice-library][data-student-id]');
  if (!library) return;

  var studentId = library.getAttribute('data-student-id');
  if (!studentId || library.__variantPracticeInitialized) return;

  var cards = library.querySelectorAll('[data-variant-practice-card][data-variant-id]');
  library.__variantPracticeInitialized = true;

  var csrfMeta = document.querySelector('meta[name="csrf-token"]');

  function safeReviewUrl(value) {
    if (typeof value !== 'string' || !value) return '';
    try {
      var url = new URL(value, window.location.href);
      if (url.origin !== window.location.origin ||
          !url.pathname.startsWith('/student/practice-errors/')) return '';
      return url.href;
    } catch (_error) {
      return '';
    }
  }

  function showConfirmedError(eventData, reviewItem) {
    var categoryLabels = {};
    library.querySelectorAll('[data-error-category] option').forEach(function (option) {
      if (option.value) categoryLabels[option.value] = option.textContent;
    });
    var eventId = String(eventData.id || (reviewItem && reviewItem.getAttribute('data-event-id')) || '');
    cards.forEach(function (card) {
      if (card.getAttribute('data-error-event-id') !== eventId) return;
      card.setAttribute('data-error-category', eventData.category || '');
      var candidate = card.querySelector('.variant-card-error-candidate');
      if (candidate) {
        var confirmed = document.createElement('aside');
        confirmed.className = 'variant-card-confirmed-error';
        var title = document.createElement('strong');
        title.textContent = '你确认的错因';
        var text = document.createElement('p');
        var category = categoryLabels[eventData.category] || eventData.category || '';
        text.textContent = category + (eventData.student_text ? '：' + eventData.student_text : '');
        confirmed.appendChild(title);
        confirmed.appendChild(text);
        candidate.parentNode.replaceChild(confirmed, candidate);
      }
    });
    if (reviewItem) {
      var form = reviewItem.querySelector('[data-error-review-form]');
      var heading = reviewItem.querySelector('h3');
      var candidateText = reviewItem.querySelector('.variant-error-candidate-text');
      if (heading) heading.textContent = '已确认的个人练习错因';
      if (candidateText) {
        var confirmedText = document.createElement('p');
        confirmedText.className = 'variant-error-confirmed-text';
        confirmedText.textContent = (categoryLabels[eventData.category] || eventData.category || '') +
          (eventData.student_text ? '：' + eventData.student_text : '');
        candidateText.parentNode.replaceChild(confirmedText, candidateText);
      }
      if (form) form.hidden = true;
    }
  }

  function submitErrorReview(form, action) {
    var item = form.closest('[data-error-event-item]');
    var status = item && item.querySelector('[data-error-review-status]');
    var category = form.querySelector('[data-error-category]');
    var studentText = form.querySelector('[data-error-student-text]');
    var confirmButton = form.querySelector('[data-error-confirm]');
    var dismissButton = form.querySelector('[data-error-dismiss]');
    var url = safeReviewUrl(form.getAttribute('data-review-url'));
    var selectedCategoryIsAllowed = category && Array.prototype.some.call(
      category.options, function (option) {
        return option.selected && !option.disabled && option.value !== '' &&
          option.value === category.value;
      });
    if (action === 'confirm' && !selectedCategoryIsAllowed) {
      if (status) status.textContent = '请先选择错因类别，再确认。';
      if (category) category.focus();
      return;
    }
    if (action === 'confirm' && item && !item.querySelector('.variant-error-candidate-text') &&
        (!studentText || !studentText.value.trim())) {
      if (status) status.textContent = '这条记录没有 AI 候选文案，请先补充你确认的错因。';
      if (studentText) studentText.focus();
      return;
    }
    if (action === 'confirm' && item && !item.querySelector('.variant-error-candidate-text') &&
        (!studentText || !studentText.value.trim())) {
      if (status) status.textContent = '这条记录没有 AI 候选文案，请先补充你确认的错因。';
      if (studentText) studentText.focus();
      return;
    }
    if (!url || !csrfMeta || !csrfMeta.content || typeof window.fetch !== 'function') {
      if (status) status.textContent = '暂时无法安全提交，请稍后重试；你的填写内容仍保留。';
      return;
    }
    [confirmButton, dismissButton].forEach(function (button) {
      if (button) button.disabled = true;
    });
    if (status) status.textContent = action === 'confirm' ? '正在保存你的确认…' : '正在驳回候选…';
    var payload = { action: action };
    if (action === 'confirm') {
      payload.category = category.value;
      payload.student_text = studentText ? studentText.value.trim() : '';
    }
    window.fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        Accept: 'application/json',
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfMeta.content
      },
      body: JSON.stringify(payload)
    }).then(function (response) {
      return response.json().then(function (data) {
        if (!response.ok || !data || data.ok !== true) {
          throw new Error(data && data.error ? String(data.error) : '保存失败，请重试。');
        }
        var eventData = data.event || data.error_event;
        if (!eventData || (action === 'confirm' && eventData.status !== 'confirmed') ||
            (action === 'dismiss' && eventData.status !== 'dismissed')) {
          throw new Error('服务器返回状态无效，请重试。');
        }
        if (action === 'confirm') {
          if (status) status.textContent = '已保存为你确认的个人练习错因。';
          showConfirmedError(eventData, item);
        } else {
          if (item) {
            var heading = item.querySelector('h3');
            var candidateText = item.querySelector('.variant-error-candidate-text');
            if (heading) heading.textContent = '候选已驳回';
            if (candidateText) candidateText.hidden = true;
            if (form) form.hidden = true;
            if (status) status.textContent = '已驳回；此候选不再作为活跃错因显示。';
          }
          cards.forEach(function (card) {
            if (card.getAttribute('data-error-event-id') !== String(eventData.id || '')) return;
            var candidate = card.querySelector('.variant-card-error-candidate');
            if (candidate) candidate.remove();
            card.setAttribute('data-error-category', '');
          });
        }
      });
    }).catch(function (error) {
      if (status) status.textContent = (error && error.message ? error.message : '提交失败') +
        '；内容仍保留，可以重试。';
      [confirmButton, dismissButton].forEach(function (button) {
        if (button) button.disabled = false;
      });
    });
  }

  library.querySelectorAll('form[data-error-review-form]').forEach(function (form) {
    var confirmButton = form.querySelector('[data-error-confirm]');
    var dismissButton = form.querySelector('[data-error-dismiss]');
    if (confirmButton) confirmButton.addEventListener('click', function () {
      submitErrorReview(form, 'confirm');
    });
    if (dismissButton) dismissButton.addEventListener('click', function () {
      submitErrorReview(form, 'dismiss');
    });
  });

  function newIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
      return window.crypto.randomUUID();
    }
    return 'practice-' + Date.now().toString(36) + '-' +
      Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2);
  }

  function sameOriginStatusUrl(value) {
    if (typeof value !== 'string' || !value) return '';
    try {
      var url = new URL(value, window.location.href);
      if (url.origin !== window.location.origin ||
          !url.pathname.startsWith('/student/practice-attempts/')) return '';
      return url.href;
    } catch (_error) {
      return '';
    }
  }

  var verdictLabels = {
    correct: '符合参考要点',
    partially_correct: '部分符合参考要点',
    incorrect: '与参考要点有差距',
    uncertain: 'AI 暂无法确定，请结合参考答案自行核对'
  };

  function appendFeedbackLine(parent, label, value) {
    if (value === null || value === undefined || value === '') return;
    var line = document.createElement('p');
    var title = document.createElement('strong');
    title.textContent = label;
    line.appendChild(title);
    line.appendChild(document.createTextNode(' ' + String(value)));
    parent.appendChild(line);
  }

  function renderFeedback(container, attempt) {
    container.textContent = '';
    if (!attempt) return;
    var verdict = verdictLabels[attempt.verdict];
    if (verdict) appendFeedbackLine(container, '练习参考（非教师成绩）：', verdict);
    if (attempt.score !== null && attempt.score !== undefined) {
      appendFeedbackLine(container, 'AI 练习参考分（非正式）：', String(attempt.score) + ' / 100');
    }

    var result = attempt.feedback;
    if (typeof result === 'string') {
      appendFeedbackLine(container, '反馈：', result);
      return;
    }
    if (!result || typeof result !== 'object') return;
    appendFeedbackLine(container, '反馈：', result.feedback);
    ['matched_points', 'missed_points'].forEach(function (field) {
      if (!Array.isArray(result[field]) || !result[field].length) return;
      var line = document.createElement('p');
      var title = document.createElement('strong');
      title.textContent = field === 'matched_points' ? '已涉及要点：' : '可再检查：';
      line.appendChild(title);
      var list = document.createElement('ul');
      result[field].forEach(function (item) {
        var entry = document.createElement('li');
        entry.textContent = String(item);
        list.appendChild(entry);
      });
      line.appendChild(list);
      container.appendChild(line);
    });
    if (result.possible_error) {
      appendFeedbackLine(container, 'AI 可能的错误点（建议由你确认）：', result.possible_error);
    }
    if (attempt.confidence !== null && attempt.confidence !== undefined && attempt.confidence !== '') {
      appendFeedbackLine(container, 'AI 判断置信度：', attempt.confidence);
    }
  }

  cards.forEach(function (card) {
    var variantId = card.getAttribute('data-variant-id');
    var form = card.querySelector('form[data-variant-attempt-form]');
    var answer = card.querySelector('textarea[data-variant-answer]');
    var submit = card.querySelector('button[data-variant-submit]');
    var query = card.querySelector('button[data-variant-query]');
    var retry = card.querySelector('button[data-variant-retry]');
    var status = card.querySelector('[data-variant-status]');
    var feedback = card.querySelector('[data-variant-feedback]');
    var reference = card.querySelector('details[data-variant-reference]');

    if (!variantId || !form || !answer || !submit || !query || !retry ||
        !status || !feedback || !reference) return;

    var attemptKey = null;
    var statusUrl = sameOriginStatusUrl(form.getAttribute('data-status-url'));
    var latest = null;
    var pollTimer = null;
    var requestInFlight = false;
    var ambiguousSubmission = false;
    try {
      latest = JSON.parse(form.getAttribute('data-latest-attempt') || 'null');
    } catch (_error) {
      latest = null;
    }

    function showReference() {
      reference.removeAttribute('hidden');
      reference.open = true;
    }

    function hideReference() {
      reference.open = false;
      reference.setAttribute('hidden', '');
    }

    function statusLabel(attempt) {
      if (!attempt) return '';
      if (attempt.status === 'pending') return 'AI 正在处理这次练习；这不是教师评分。';
      if (attempt.status === 'completed') return '练习反馈已完成，可查看 AI 反馈和参考答案；不代表掌握或正式成绩。';
      if (attempt.status === 'uncertain') return 'AI 对本次作答不确定，请自行对照参考答案；不代表正式成绩。';
      if (attempt.status === 'failed') return '这次练习处理失败。可以重新作答并发起新的练习；此前记录会保留。';
      return '请先独立作答；只有点击提交后才会发送给 AI。';
    }

    function renderAttempt(attempt) {
      if (!attempt || typeof attempt !== 'object') return;
      latest = attempt;
      status.textContent = statusLabel(attempt);
      renderFeedback(feedback, attempt);
      var finished = attempt.status === 'completed' || attempt.status === 'uncertain';
      if (finished) {
        showReference();
        retry.hidden = false;
        retry.textContent = '再练一次';
        query.hidden = true;
        answer.disabled = true;
        submit.disabled = true;
        submit.textContent = '本次练习已完成';
      } else if (attempt.status === 'pending') {
        hideReference();
        retry.hidden = true;
        query.hidden = !statusUrl;
        answer.disabled = true;
        submit.disabled = true;
        submit.textContent = '练习处理中';
      } else if (attempt.status === 'failed') {
        hideReference();
        query.hidden = true;
        retry.hidden = false;
        retry.textContent = '重新作答';
        answer.disabled = true;
        submit.disabled = true;
        submit.textContent = '本次练习失败';
      }
    }

    answer.addEventListener('input', function () {
      if (!requestInFlight && !ambiguousSubmission && !latest) {
        submit.disabled = answer.value.trim().length === 0;
      }
    });

    function setAmbiguousSubmission() {
      ambiguousSubmission = true;
      requestInFlight = false;
      answer.disabled = true;
      submit.disabled = false;
      submit.textContent = '安全重试提交（沿用本次请求）';
      status.textContent = '暂时无法确认服务器是否收到请求。作答和请求标识均保留；再次提交会复用同一标识，避免重复创建练习。';
    }

    function setAttemptResponse(data) {
      if (!data || data.ok !== true || !data.attempt) throw new Error('Invalid attempt response');
      statusUrl = sameOriginStatusUrl(data.status_url) || statusUrl;
      if (!statusUrl) throw new Error('Invalid status URL');
      form.setAttribute('data-status-url', statusUrl);
      ambiguousSubmission = false;
      renderAttempt(data.attempt);
      if (data.attempt.status === 'pending') beginPolling(0);
    }

    form.addEventListener('submit', function (event) {
      event.preventDefault();
      if (requestInFlight || (!ambiguousSubmission && (latest || !answer.value.trim()))) return;
      if (!csrfMeta || !csrfMeta.content) {
        status.textContent = '无法读取安全令牌，未提交作答。请刷新页面后重试。';
        return;
      }
      if (!window.fetch) {
        status.textContent = '当前浏览器不支持安全提交；作答仍保留在此页面。';
        return;
      }

      if (!attemptKey) attemptKey = newIdempotencyKey();
      var submittedAnswer = answer.value.trim();
      requestInFlight = true;
      answer.disabled = true;
      submit.disabled = true;
      submit.textContent = '正在提交…';
      status.textContent = '正在安全提交本次练习；答案将发送给配置的 AI，仅用于私人练习反馈。';
      window.fetch(form.getAttribute('action'), {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrfMeta.content
        },
        body: JSON.stringify({ answer: submittedAnswer, idempotency_key: attemptKey })
      }).then(function (response) {
        return response.json().then(function (data) {
          if (!response.ok || !data || data.ok !== true || !data.attempt) {
            if (response.status >= 500) {
              setAmbiguousSubmission();
              return;
            }
            requestInFlight = false;
            attemptKey = null;
            answer.disabled = false;
            submit.disabled = !answer.value.trim();
            submit.textContent = '提交作答并获取 AI 练习反馈';
            status.textContent = data && data.error
              ? String(data.error) + '；作答仍保留，可检查后重试。'
              : '提交未成功；作答仍保留，可重试。';
            return;
          }
          requestInFlight = false;
          setAttemptResponse(data);
        });
      }).catch(function () {
        setAmbiguousSubmission();
      });
    });

    function beginPolling(pollIndex) {
      if (!statusUrl || !window.fetch || !card.isConnected) return;
      query.hidden = true;
      status.textContent = '正在查询服务器保存的练习状态…';
      var delays = [700, 1100, 1700, 2500, 3500, 5000];
      if (pollIndex >= delays.length) {
        query.hidden = false;
        status.textContent = '练习仍在处理中。页面没有自动继续查询；需要时可点击“继续查询练习状态”。';
        return;
      }
      pollTimer = window.setTimeout(function () {
        pollTimer = null;
        if (!card.isConnected) return;
        window.fetch(statusUrl, {
          method: 'GET', credentials: 'same-origin', headers: { Accept: 'application/json' }
        }).then(function (response) {
          if (!response.ok) throw new Error('Status request failed');
          return response.json();
        }).then(function (data) {
          if (!data || data.ok !== true || !data.attempt) throw new Error('Invalid status response');
          renderAttempt(data.attempt);
          if (data.attempt.status === 'pending') beginPolling(pollIndex + 1);
        }).catch(function () {
          query.hidden = false;
          status.textContent = '暂时无法查询练习状态；服务器记录仍是准确信息。可以点击“继续查询练习状态”。';
        });
      }, delays[pollIndex]);
    }

    query.addEventListener('click', function () {
      if (latest && latest.status === 'pending') beginPolling(0);
    });

    retry.addEventListener('click', function () {
      var retryingFailedAttempt = !!latest && latest.status === 'failed';
      if (pollTimer !== null) window.clearTimeout(pollTimer);
      pollTimer = null;
      latest = null;
      statusUrl = '';
      attemptKey = null;
      ambiguousSubmission = false;
      if (!retryingFailedAttempt) answer.value = '';
      answer.disabled = false;
      hideReference();
      feedback.textContent = '';
      status.textContent = retryingFailedAttempt
        ? '作答已保留；可修改后重新提交，这会记录为新一次练习。'
        : '请独立完成新一轮练习；此前的练习记录会保留。';
      submit.disabled = answer.value.trim().length === 0;
      submit.textContent = '提交作答并获取 AI 练习反馈';
      query.hidden = true;
      retry.hidden = true;
    });

    hideReference();
    if (latest && ['pending', 'completed', 'uncertain', 'failed'].indexOf(latest.status) !== -1) {
      renderAttempt(latest);
    } else {
      submit.disabled = true;
    }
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
