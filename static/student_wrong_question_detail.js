(function () {
  'use strict';
  var page = document.querySelector('.wrong-detail-layout');
  if (!page) return;
  var csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  var variantPanel = document.querySelector('[data-variants-url]');
  var generate = document.querySelector('[data-generate-variants]');
  var results = variantPanel && variantPanel.querySelector('.variant-results');
  var error = variantPanel && variantPanel.querySelector('.variant-error');
  var questionTypeControl = variantPanel && variantPanel.querySelector('[data-variant-question-type]');
  var difficultyControl = variantPanel && variantPanel.querySelector('[data-variant-difficulty]');
  var countControl = variantPanel && variantPanel.querySelector('[data-variant-count]');
  var bulkActions = variantPanel && variantPanel.querySelector('[data-variant-bulk-actions]');
  var saveAllButton = variantPanel && variantPanel.querySelector('[data-save-all-variants]');
  var bulkSaveStatus = variantPanel && variantPanel.querySelector('[data-bulk-save-status]');
  var bulkBankLink = variantPanel && variantPanel.querySelector('[data-bulk-bank-link]');
  var generatedOnce = false;
  var variantStates = [];
  var bulkSaving = false;
  var activeSaves = 0;
  var isGenerating = false;
  var saveQueue = Promise.resolve();

  function appendText(parent, tag, className, text) {
    var element = document.createElement(tag);
    if (className) element.className = className;
    element.textContent = text || '';
    parent.appendChild(element);
    return element;
  }

  function selectedLabel(control) {
    return control && control.selectedIndex >= 0
      ? control.options[control.selectedIndex].textContent.trim() : '';
  }

  function updateGenerateLabel() {
    if (!generate || !countControl) return;
    var count = Number(countControl.value) || 3;
    generate.textContent = isGenerating ? '生成中…'
      : (generatedOnce ? '重新生成 ' : '生成 ') + count + ' 道变式题';
    generate.disabled = isGenerating || bulkSaving || activeSaves > 0;
  }

  function setVariantOptionsDisabled(disabled) {
    [questionTypeControl, difficultyControl, countControl].forEach(function (control) {
      if (control) control.disabled = disabled;
    });
  }

  function updateBulkSaveUi() {
    if (!bulkActions || !saveAllButton) return;
    var remaining = variantStates.filter(function (state) { return !state.saved; }).length;
    var total = variantStates.length;
    bulkActions.hidden = total === 0;
    saveAllButton.hidden = remaining === 0;
    saveAllButton.disabled = isGenerating || bulkSaving || activeSaves > 0 || remaining === 0;
    variantStates.forEach(function (state) {
      state.button.disabled = isGenerating || bulkSaving || activeSaves > 0 || state.saved;
    });
    saveAllButton.textContent = bulkSaving
      ? '正在顺序保存…' : (remaining === total
        ? '全部保存到我的专属题库' : '重试保存剩余 ' + remaining + ' 道');
    if (remaining === 0 && total > 0) {
      bulkBankLink.hidden = isGenerating;
      if (!bulkSaving && !isGenerating) bulkSaveStatus.textContent = '全部 ' + total + ' 道变式题已保存。';
    } else {
      bulkBankLink.hidden = true;
      if (!bulkSaving && !isGenerating) bulkSaveStatus.textContent = '已保存 ' + (total - remaining)
        + '/' + total + ' 道；剩余 ' + remaining + ' 道待保存';
    }
  }

  function saveVariant(state) {
    if (state.saved || isGenerating) return Promise.resolve();
    if (state.savePromise) return state.savePromise;
    activeSaves += 1;
    updateGenerateLabel();
    updateBulkSaveUi();
    state.button.disabled = true;
    state.receipt.textContent = '保存中…';
    var url = variantPanel.dataset.saveUrlTemplate.replace('/0/save', '/' + state.variant.id + '/save');
    var request = saveQueue.catch(function () {}).then(function () {
      return fetch(url, {
        method: 'POST', credentials: 'same-origin',
        headers: {'Accept': 'application/json', 'X-CSRF-Token': csrf}
      }).then(function (response) {
        return response.json().catch(function () { return {}; }).then(function (body) {
          if (!response.ok || !body.ok) throw new Error(body.error || '保存失败');
          return body;
        });
      });
    });
    saveQueue = request.then(function () {}, function () {});
    state.savePromise = request.then(function () {
      state.saved = true;
      state.button.textContent = '✓ 已存入我的专属题库';
      state.button.disabled = true;
      state.receipt.textContent = '已保存到我的专属题库';
      updateBulkSaveUi();
    }, function (exception) {
      state.button.disabled = false;
      state.receipt.textContent = '保存失败：' + (exception.message || '请重试');
      updateBulkSaveUi();
      throw exception;
    }).finally(function () {
      state.savePromise = null;
      activeSaves = Math.max(0, activeSaves - 1);
      updateGenerateLabel();
      updateBulkSaveUi();
    });
    return state.savePromise;
  }

  if (countControl) countControl.addEventListener('change', updateGenerateLabel);
  updateGenerateLabel();

  if (generate && variantPanel) generate.addEventListener('click', function () {
    var questionType = variantPanel.querySelector('[data-variant-question-type]').value;
    var difficulty = variantPanel.querySelector('[data-variant-difficulty]').value;
    var count = Number(variantPanel.querySelector('[data-variant-count]').value);
    if (!window.confirm('设置：' + selectedLabel(questionTypeControl) + ' · '
        + selectedLabel(difficultyControl) + '难度 · ' + count + '题。'
        + '本次会占用 1 次生成额度；即使生成失败也可能消耗额度。是否继续？')) return;

    isGenerating = true;
    setVariantOptionsDisabled(true);
    updateGenerateLabel();
    error.hidden = true;
    bulkSaveStatus.textContent = variantStates.length
      ? '保留已有 ' + variantStates.length + ' 道；正在生成新变式…' : '正在生成变式…';
    updateBulkSaveUi();
    fetch(variantPanel.dataset.variantsUrl, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify({ question_type: questionType, difficulty: difficulty, count: count })
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok || !body.ok) throw new Error(body.error || '变式题生成失败，请稍后重试');
        return body;
      });
    }).then(function (body) {
      generatedOnce = true;
      var variants = Array.isArray(body.variants) ? body.variants : [];
      variants.forEach(function (variant) {
        var card = document.createElement('article');
        card.className = 'variant-card';
        appendText(card, 'h3', '', variant.title || ('变式' + (variantStates.length + 1)));
        if (variant.question_type_label) appendText(card, 'span', 'variant-question-type', variant.question_type_label);
        if (Array.isArray(variant.tested_concepts) && variant.tested_concepts.length) {
          appendText(card, 'p', 'muted small variant-tested-concepts', '考点：' + variant.tested_concepts.join('、'));
        }
        appendText(card, 'div', 'variant-card-stem question-stem', variant.stem);
        var disclosure = document.createElement('details');
        var summary = document.createElement('summary');
        summary.className = 'variant-answer-toggle';
        summary.textContent = '查看答案与解析';
        disclosure.appendChild(summary);
        var answer = document.createElement('div');
        answer.className = 'variant-answer question-comment';
        if (variant.answer) appendText(answer, 'p', '', '参考答案：' + variant.answer);
        if (variant.solution) appendText(answer, 'p', '', '解题思路：' + variant.solution);
        disclosure.appendChild(answer);
        card.appendChild(disclosure);
        appendText(card, 'p', 'muted small variant-provenance',
          'AI 新生成 · ' + (variant.model || '模型未知') + ' · ' + (variant.generated_at || '时间未知'));
        var saveButton = document.createElement('button');
        saveButton.type = 'button';
        saveButton.className = 'ghost small';
        saveButton.textContent = '存入我的专属题库';
        var saveReceipt = appendText(card, 'p', 'muted small', '');
        var state = { variant: variant, button: saveButton, receipt: saveReceipt,
          saved: false, savePromise: null };
        variantStates.push(state);
        saveButton.addEventListener('click', function () {
          saveVariant(state).catch(function () {});
        });
        card.appendChild(saveButton);
        results.appendChild(card);
        if (window.renderKatexIn) window.renderKatexIn(card.querySelector('.variant-card-stem'));
        if (window.renderKatexIn) window.renderKatexIn(answer);
      });
      bulkSaveStatus.textContent = variants.length
        ? '本次新增 ' + variants.length + ' 道；当前共 ' + variantStates.length + ' 道变式。'
        : '本次未生成新变式；已保留之前的题目。';
      updateBulkSaveUi();
    }).catch(function (exception) {
      error.textContent = exception.message || '变式题生成失败';
      error.hidden = false;
      if (variantStates.length) bulkSaveStatus.textContent = '本次生成失败；已保留之前的 ' + variantStates.length + ' 道题。';
    }).finally(function () {
      isGenerating = false;
      setVariantOptionsDisabled(false);
      updateGenerateLabel();
      updateBulkSaveUi();
    });
  });

  if (saveAllButton) saveAllButton.addEventListener('click', async function () {
    if (bulkSaving) return;
    var pending = variantStates.filter(function (state) { return !state.saved; });
    if (!pending.length) return;
    bulkSaving = true;
    updateGenerateLabel();
    var failures = 0;
    bulkSaveStatus.textContent = '已保存 ' + (variantStates.length - pending.length) + '/'
      + variantStates.length + ' 道；剩余 ' + pending.length + ' 道';
    variantStates.forEach(function (state) {
      if (!state.saved) state.button.disabled = true;
    });
    updateBulkSaveUi();
    for (var index = 0; index < pending.length; index += 1) {
      var state = pending[index];
      if (state.saved) continue;
      try {
        await saveVariant(state);
      } catch (exception) {
        failures += 1;
      }
      var remaining = variantStates.filter(function (item) { return !item.saved; }).length;
      var savedCount = variantStates.length - remaining;
      bulkSaveStatus.textContent = '已保存 ' + savedCount + '/' + variantStates.length
        + ' 道；剩余 ' + remaining + ' 道' + (failures ? '（' + failures + ' 道失败，可重试）' : '');
    }
    bulkSaving = false;
    updateGenerateLabel();
    variantStates.forEach(function (state) {
      if (!state.saved && !state.savePromise) state.button.disabled = false;
    });
    if (variantStates.length && variantStates.every(function (state) { return state.saved; })) {
      bulkSaveStatus.textContent = '全部 ' + variantStates.length + ' 道变式题已保存。';
    } else if (failures) {
      bulkSaveStatus.textContent = '部分保存成功，仍有 ' + variantStates.filter(function (state) {
        return !state.saved;
      }).length + ' 道未保存；失败题目可单独重试。';
    }
    updateBulkSaveUi();
  });

  var answerRegion = document.querySelector('[data-my-answer]');

  function currentAnswerNote() {
    try { return JSON.parse(page.dataset.answerNote || 'null'); }
    catch (exception) { return null; }
  }

  function applyAnswerNote(note) {
    page.dataset.hasAnswer = '1';
    page.dataset.answerNote = JSON.stringify(note || {});
    window.dispatchEvent(new CustomEvent('wrong-answer-updated', { detail: note || {} }));
    if (!answerRegion) return;
    var body = answerRegion.querySelector('.wq-my-answer-body');
    if (body && window.WrongAnswerDialog) window.WrongAnswerDialog.render(body, note);
    var openButton = answerRegion.querySelector('[data-answer-open]');
    if (openButton) openButton.textContent = '编辑我的答案';
    var geometry = answerRegion.querySelector('.wq-geometry-note');
    if (geometry) geometry.hidden = !note || note.figure_complexity !== 'complex';
  }

  function openAnswerDialog() {
    if (!window.WrongAnswerDialog) return Promise.resolve(null);
    return window.WrongAnswerDialog.open({
      sourceType: page.dataset.sourceType,
      recordId: page.dataset.recordId,
      note: currentAnswerNote()
    }).then(function (note) {
      if (note) applyAnswerNote(note);
      return note;
    });
  }

  var answerButton = document.querySelector('[data-answer-open]');
  if (answerButton) answerButton.addEventListener('click', function () { openAnswerDialog(); });

  var mastery = document.querySelector('.wrong-detail-head .wq-mastery-btn');

  function updateMastery(next) {
    mastery.disabled = true;
    fetch('/student/wrong-questions/status', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify({ source_type: page.dataset.sourceType,
        record_id: Number(mastery.dataset.recordId), status: next })
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok || !body.ok) throw new Error(body.error || '状态更新失败');
        return body;
      });
    }).then(function () {
      page.dataset.status = next;
      mastery.className = 'wq-mastery-btn state-' + next;
      var labels = { open: ['○', '未掌握'], reviewed: ['◐', '学习中'], mastered: ['✓', '已掌握'] };
      mastery.textContent = labels[next][0] + ' ' + labels[next][1];
      mastery.setAttribute('aria-label', '掌握状态：' + labels[next][1]);
    }).catch(function (exception) {
      if (error) {
        error.hidden = false;
        error.textContent = exception.message;
      }
    }).finally(function () { mastery.disabled = false; });
  }

  if (mastery) mastery.addEventListener('click', function () {
    var current = page.dataset.status || 'open';
    var next = { open: 'reviewed', reviewed: 'mastered', mastered: 'open' }[current] || 'reviewed';
    if (next !== 'open' && page.dataset.hasAnswer !== '1') {
      openAnswerDialog().then(function (note) { if (note) updateMastery(next); });
      return;
    }
    updateMastery(next);
  });

  var similarPanel = document.querySelector('[data-similar-url]');
  if (similarPanel) {
    var loading = similarPanel.querySelector('[data-similar-loading]');
    var empty = similarPanel.querySelector('[data-similar-empty]');
    var similarError = similarPanel.querySelector('[data-similar-error]');
    var similarSuccess = similarPanel.querySelector('[data-similar-success]');
    var similarResults = similarPanel.querySelector('[data-similar-results]');
    var policy = similarPanel.querySelector('[data-similar-policy]');

    function showSimilarState(state, message) {
      loading.hidden = state !== 'loading';
      empty.hidden = state !== 'empty';
      similarError.hidden = state !== 'error';
      similarSuccess.hidden = state !== 'success';
      similarResults.hidden = state !== 'success';
      if (state === 'error') similarError.textContent = message || '相似题加载失败，请稍后重试。';
    }

    function appendSimilarMatch(match, index) {
      var card = document.createElement('article');
      card.className = 'similar-card';
      var head = document.createElement('div');
      head.className = 'similar-card-head';
      appendText(head, 'span', 'practice-origin-badge', '题库已有');
      var number = match.granularity === 'part' && match.part_no
        ? '小问 ' + match.part_no + ' · 母题 ' + (match.question_no || '—')
        : '第 ' + (match.question_no || (index + 1)) + ' 题';
      appendText(head, 'strong', '', number);
      card.appendChild(head);

      appendText(card, 'div', 'similar-stem question-stem', match.stem || '查看题目详情');
      var sourceParts = [match.subject, match.material, match.year, match.exam_type].filter(function (value) {
        return value !== null && value !== undefined && String(value).trim() !== '';
      });
      if (sourceParts.length) appendText(card, 'p', 'similar-source muted small', '来源：' + sourceParts.join(' · '));

      if (Array.isArray(match.reasons) && match.reasons.length) {
        var reasonList = document.createElement('ul');
        reasonList.className = 'similar-reasons';
        match.reasons.forEach(function (reason) {
          if (typeof reason === 'string' && reason.trim()) appendText(reasonList, 'li', '', reason);
        });
        if (reasonList.childElementCount) card.appendChild(reasonList);
      }

      if (typeof match.url === 'string' && match.url.trim()) {
        try {
          var target = new URL(match.url, window.location.href);
          if (target.origin === window.location.origin && ['http:', 'https:'].indexOf(target.protocol) !== -1) {
            var link = appendText(card, 'a', 'similar-detail-link', '打开题目详情 →');
            link.href = target.href;
          }
        } catch (exception) { /* Ignore malformed detail URLs from the response. */ }
      }
      similarResults.appendChild(card);
      if (window.renderKatexIn) window.renderKatexIn(card.querySelector('.similar-stem'));
    }

    showSimilarState('loading');
    fetch(similarPanel.dataset.similarUrl, {
      method: 'GET', credentials: 'same-origin', headers: { 'Accept': 'application/json' }
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok || !body.ok) throw new Error(body.error || '相似题加载失败，请稍后重试。');
        return body;
      });
    }).then(function (body) {
      var granularityLabels = { question: '按整题匹配', part: '按小问匹配' };
      if (body.policy) {
        var policyText = [];
        if (body.policy.version) policyText.push('规则 ' + body.policy.version);
        if (body.policy.granularity) policyText.push(granularityLabels[body.policy.granularity] || body.policy.granularity);
        policy.textContent = policyText.join(' · ');
      }
      var matches = Array.isArray(body.matches) ? body.matches : [];
      similarResults.replaceChildren();
      if (!matches.length) {
        showSimilarState('empty');
        return;
      }
      matches.forEach(function (match, index) {
        if (match && typeof match === 'object') appendSimilarMatch(match, index);
      });
      if (similarResults.childElementCount) {
        similarSuccess.textContent = '找到 ' + similarResults.childElementCount + ' 道相似题';
        showSimilarState('success');
      }
      else showSimilarState('empty');
    }).catch(function (exception) {
      showSimilarState('error', exception.message);
    });
  }

  var dialog = document.getElementById('wq-lightbox');
  if (dialog) {
    dialog.querySelector('.wq-lightbox-close').addEventListener('click', function () { dialog.close(); });
    document.querySelectorAll('[data-lightbox-src]').forEach(function (button) {
      button.addEventListener('click', function () {
        dialog.querySelector('img').src = button.dataset.lightboxSrc;
        dialog.showModal();
      });
    });
  }
})();
