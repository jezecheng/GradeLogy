(function () {
  'use strict';
  var page = document.querySelector('.wrong-detail-layout');
  if (!page) return;
  var csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  var variantPanel = document.querySelector('.variant-panel');
  var generate = document.querySelector('[data-generate-variants]');
  var results = document.querySelector('.variant-results');
  var error = document.querySelector('.variant-error');

  function appendText(parent, tag, className, text) {
    var element = document.createElement(tag);
    if (className) element.className = className;
    element.textContent = text || '';
    parent.appendChild(element);
    return element;
  }

  if (generate && variantPanel) generate.addEventListener('click', function () {
    generate.disabled = true;
    generate.textContent = '生成中…';
    error.hidden = true;
    results.replaceChildren();
    fetch(variantPanel.dataset.variantsUrl, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Accept': 'application/json', 'X-CSRF-Token': csrf }
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok || !body.ok) throw new Error(body.error || '变式题生成失败，请稍后重试');
        return body;
      });
    }).then(function (body) {
      body.variants.forEach(function (variant, index) {
        var card = document.createElement('article');
        card.className = 'variant-card';
        appendText(card, 'h3', '', variant.title || ('变式' + (index + 1)));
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
          'AI 生成 · ' + (variant.model || '模型未知') + ' · ' + (variant.generated_at || '时间未知'));
        var saveButton = document.createElement('button');
        saveButton.type = 'button';
        saveButton.className = 'ghost small';
        saveButton.textContent = '存入我的练习题库';
        saveButton.addEventListener('click', function () {
          saveButton.disabled = true;
          fetch(variantPanel.dataset.saveUrlTemplate.replace('/0/save', '/' + variant.id + '/save'), {
            method: 'POST', credentials: 'same-origin',
            headers: {'Accept': 'application/json', 'X-CSRF-Token': csrf}
          }).then(function (response) {
            return response.json().catch(function () { return {}; }).then(function (body) {
              if (!response.ok || !body.ok) throw new Error(body.error || '保存失败');
              return body;
            });
          }).then(function () {
            saveButton.textContent = '✓ 已存入练习题库';
            saveButton.disabled = true;
          }).catch(function (exception) {
            saveButton.disabled = false;
            error.textContent = exception.message || '保存失败';
            error.hidden = false;
          });
        });
        card.appendChild(saveButton);
        results.appendChild(card);
        if (window.renderKatexIn) window.renderKatexIn(card.querySelector('.variant-card-stem'));
        if (window.renderKatexIn) window.renderKatexIn(answer);
      });
    }).catch(function (exception) {
      error.textContent = exception.message || '变式题生成失败';
      error.hidden = false;
    }).finally(function () {
      generate.disabled = false;
      generate.textContent = '重新生成 3 道变式题';
    });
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
      error.hidden = false;
      error.textContent = exception.message;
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
