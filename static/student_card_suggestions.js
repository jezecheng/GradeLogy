(function () {
  'use strict';
  var panel = document.querySelector('.card-suggest-panel');
  if (!panel) return;
  var page = document.querySelector('.wrong-detail-layout');
  var csrf = panel.dataset.csrf || document.querySelector('meta[name="csrf-token"]')?.content || '';
  var button = panel.querySelector('[data-suggest-cards]');
  var status = panel.querySelector('.suggest-status');
  var results = panel.querySelector('.suggest-results');
  var deckOptions = [];
  var deckSelect = null;

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function showStatus(message, isError) {
    status.textContent = message || '';
    status.hidden = !message;
    status.classList.toggle('is-error', Boolean(isError));
  }

  function deckSelectNode() {
    deckSelect = el('select', 'suggest-deck-select');
    // 新建卡组置顶：没有个人卡组时默认用它，避免误存进无关的旧卡组。
    var fresh = el('option', '', '新建卡组「错题卡片」');
    fresh.value = '0';
    deckSelect.appendChild(fresh);
    deckOptions.forEach(function (deck) {
      var option = el('option', '', deck.name + '（' + deck.card_count + ' 张）');
      option.value = deck.id;
      deckSelect.appendChild(option);
    });
    if (deckOptions.length) deckSelect.value = String(deckOptions[0].id);
    return deckSelect;
  }

  function post(url, body) {
    return fetch(url, {
      method: 'POST', credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json', 'Accept': 'application/json',
        'X-CSRF-Token': csrf
      },
      body: JSON.stringify(body)
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok || !data.ok) {
          var failure = new Error(data.error || '操作失败，请稍后重试');
          failure.payload = data;
          throw failure;
        }
        return data;
      });
    });
  }

  function markAdopted(item, body) {
    item.classList.add('is-adopted');
    var actions = item.querySelector('.suggest-actions');
    if (actions) {
      actions.replaceChildren();
      actions.appendChild(el('span', 'suggest-done', body.message || '已加入卡组'));
      var link = el('a', 'suggest-deck-link', '去卡组查看');
      link.href = '/student/cards?source=personal&deck=' + encodeURIComponent(body.deck_id);
      actions.appendChild(link);
    }
    item.querySelectorAll('textarea,input').forEach(function (field) { field.disabled = true; });
  }

  function adopt(item, payload) {
    payload.deck_id = deckSelect ? Number(deckSelect.value) : 0;
    var buttons = item.querySelectorAll('button');
    buttons.forEach(function (node) { node.disabled = true; });
    post(panel.dataset.adoptUrl, payload).then(function (body) {
      markAdopted(item, body);
      showStatus(body.duplicate ? body.message : (body.message || '已加入卡组'), false);
    }).catch(function (error) {
      showStatus(error.message, true);
      buttons.forEach(function (node) { node.disabled = false; });
    });
  }

  function renderMatch(match) {
    var item = el('article', 'suggest-item is-match');
    var head = el('div', 'suggest-item-head');
    head.appendChild(el('span', 'suggest-badge', '系统已有'));
    head.appendChild(el('span', 'suggest-meta', match.deck_name || ''));
    if (match.reason) head.appendChild(el('span', 'suggest-reason', match.reason));
    item.appendChild(head);
    item.appendChild(el('p', 'suggest-front', match.front));
    var details = el('details', 'suggest-back');
    details.appendChild(el('summary', '', '查看背面'));
    details.appendChild(el('p', '', match.back));
    item.appendChild(details);
    var actions = el('div', 'suggest-actions');
    var adoptButton = el('button', 'suggest-adopt', '采用这张卡');
    adoptButton.type = 'button';
    adoptButton.addEventListener('click', function () {
      adopt(item, { system_card_id: match.card_id });
    });
    var ignore = el('button', 'suggest-ignore', '忽略');
    ignore.type = 'button';
    ignore.addEventListener('click', function () { item.remove(); });
    actions.appendChild(adoptButton);
    actions.appendChild(ignore);
    item.appendChild(actions);
    return item;
  }

  function renderCard(card) {
    var item = el('article', 'suggest-item');
    var head = el('div', 'suggest-item-head');
    head.appendChild(el('span', 'suggest-badge is-ai', card.kind === 'error' ? '错因提醒' : '知识点'));
    head.appendChild(el('span', 'suggest-meta',
      '置信度 ' + Math.round((Number(card.confidence) || 0) * 100) + '%'));
    if (card.reason) head.appendChild(el('span', 'suggest-reason', card.reason));
    item.appendChild(head);

    var front = el('textarea', 'suggest-textarea');
    front.rows = 2;
    front.value = card.front || '';
    front.setAttribute('aria-label', '卡片正面');
    item.appendChild(front);

    var back = el('textarea', 'suggest-textarea');
    back.rows = 3;
    back.value = card.back || '';
    back.setAttribute('aria-label', '卡片背面');
    item.appendChild(back);

    var tags = el('input', 'suggest-tags');
    tags.value = card.tags || '';
    tags.placeholder = '标签（空格分隔）';
    tags.setAttribute('aria-label', '卡片标签');
    item.appendChild(tags);

    var actions = el('div', 'suggest-actions');
    var adoptButton = el('button', 'suggest-adopt', '采用这张卡');
    adoptButton.type = 'button';
    adoptButton.addEventListener('click', function () {
      adopt(item, { front: front.value, back: back.value, tags: tags.value });
    });
    var ignore = el('button', 'suggest-ignore', '忽略');
    ignore.type = 'button';
    ignore.addEventListener('click', function () { item.remove(); });
    actions.appendChild(adoptButton);
    actions.appendChild(ignore);
    item.appendChild(actions);
    return item;
  }

  function render(body) {
    results.replaceChildren();
    deckOptions = Array.isArray(body.decks) ? body.decks : [];
    var matches = Array.isArray(body.matches) ? body.matches : [];
    var cards = Array.isArray(body.cards) ? body.cards : [];
    if (body.notice) showStatus(body.notice, false);
    if (!matches.length && !cards.length) {
      if (!body.notice) showStatus('暂时没有找到合适的建卡建议，可以稍后再试。', false);
      return;
    }
    results.appendChild(deckSelectNode());
    if (matches.length) {
      results.appendChild(el('h3', 'suggest-section-title', '系统里已经有这些卡'));
      matches.forEach(function (match) { results.appendChild(renderMatch(match)); });
    }
    if (cards.length) {
      results.appendChild(el('h3', 'suggest-section-title', '为你生成的候选卡'));
      cards.forEach(function (card) { results.appendChild(renderCard(card)); });
    }
  }

  if (button) button.addEventListener('click', function () {
    if (page && page.dataset.hasAnswer !== '1') {
      showStatus('请先补录当时的答案，再生成建卡建议。', true);
      return;
    }
    button.disabled = true;
    button.textContent = '生成中…';
    showStatus('正在匹配系统卡片并生成建议…', false);
    post(panel.dataset.suggestUrl, {}).then(function (body) {
      render(body);
    }).catch(function (error) {
      if (error.payload && ((error.payload.matches || []).length || (error.payload.cards || []).length)) {
        render(error.payload);
      }
      showStatus(error.message, true);
    }).finally(function () {
      button.disabled = false;
      button.textContent = '重新生成建卡建议';
    });
  });

  window.addEventListener('wrong-answer-updated', function () {
    if (button && page && page.dataset.hasAnswer === '1') button.disabled = false;
  });
})();
