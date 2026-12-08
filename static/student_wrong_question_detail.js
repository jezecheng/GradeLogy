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

  var mastery = document.querySelector('.wrong-detail-head .wq-mastery-btn');
  if (mastery) mastery.addEventListener('click', function () {
    var current = page.dataset.status || 'open';
    var next = { open: 'reviewed', reviewed: 'mastered', mastered: 'open' }[current] || 'reviewed';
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
