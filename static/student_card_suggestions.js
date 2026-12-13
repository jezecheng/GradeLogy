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
  var stageToken = '';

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

  function joinDeck(item, match, joinButton) {
    joinButton.disabled = true;
    fetch('/student/cards/decks/' + encodeURIComponent(match.deck_id) + '/join', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'X-CSRF-Token': csrf },
      body: new URLSearchParams({ action: 'join' }).toString()
    }).then(function (response) {
      if (!response.ok) throw new Error('加入卡组失败，请稍后重试');
      match.joined = true;
      item.classList.add('is-adopted');
      var actions = joinButton.parentElement;
      joinButton.replaceWith(el('span', 'suggest-done', '已加入所属系统卡组'));
      var copy = el('button', 'suggest-adopt', '复制到个人卡组');
      copy.type = 'button';
      copy.addEventListener('click', function () {
        adopt(item, { system_card_id: match.card_id });
      });
      actions.appendChild(copy);
      showStatus('已加入「' + (match.deck_name || '系统卡组') + '」，系统卡会出现在“我的专属卡片”中。', false);
    }).catch(function (error) {
      showStatus(error.message, true);
      joinButton.disabled = false;
    });
  }

  function renderMatch(match) {
    var item = el('article', 'suggest-item is-match');
    var head = el('div', 'suggest-item-head');
    var coverage = match.ai_coverage === 'full' ?
      (match.ai_confirmed ? '完整覆盖' : '低置信候选') :
      (match.ai_coverage === 'partial' ? '部分覆盖' :
        (match.ai_coverage === 'related' ? '相关卡' : '本地召回'));
    head.appendChild(el('span', 'suggest-badge', coverage));
    head.appendChild(el('span', 'suggest-meta', match.deck_name || '系统卡组'));
    if (match.ai_coverage) {
      head.appendChild(el('span', 'suggest-meta', '语义置信度 ' +
        Math.round((Number(match.ai_confidence) || 0) * 100) + '%'));
    }
    if (match.ai_reason || match.reason) {
      head.appendChild(el('span', 'suggest-reason', match.ai_reason || match.reason));
    }
    item.appendChild(head);
    item.appendChild(el('p', 'suggest-front', match.front));
    var details = el('details', 'suggest-back');
    details.appendChild(el('summary', '', '查看背面'));
    details.appendChild(el('p', '', match.back));
    item.appendChild(details);
    var actions = el('div', 'suggest-actions');
    if (!match.joined) {
      var join = el('button', 'suggest-adopt', '加入所属卡组');
      join.type = 'button';
      join.addEventListener('click', function () { joinDeck(item, match, join); });
      actions.appendChild(join);
    } else {
      var copy = el('button', 'suggest-adopt', '复制到个人卡组');
      copy.type = 'button';
      copy.addEventListener('click', function () {
        adopt(item, { system_card_id: match.card_id });
      });
      actions.appendChild(copy);
    }
    item.appendChild(actions);
    return item;
  }

  function renderCard(card) {
    var item = el('article', 'suggest-item');
    var head = el('div', 'suggest-item-head');
    head.appendChild(el('span', 'suggest-badge is-ai', card.kind === 'error' ? '错因提醒' : '知识点'));
    head.appendChild(el('span', 'suggest-meta', '置信度 ' +
      Math.round((Number(card.confidence) || 0) * 100) + '%'));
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

  function renderMatchStage(body) {
    results.replaceChildren();
    stageToken = body.stage_token || '';
    deckOptions = Array.isArray(body.decks) ? body.decks : [];
    var matches = Array.isArray(body.matches) ? body.matches : [];
    var gaps = Array.isArray(body.uncovered_points) ? body.uncovered_points : [];
    if (body.notice) showStatus(body.notice, false);
    else if (matches.length) showStatus('语义查重已完成；尚未生成任何卡片。', false);
    else showStatus('语义查重已完成，未找到可复用的系统卡。', false);

    if (matches.length) {
      results.appendChild(el('h3', 'suggest-section-title', body.local_only ?
        '本地文本召回（未经 AI 语义判重）' : 'AI 判定相关的系统卡'));
      results.appendChild(deckSelectNode());
      matches.forEach(function (match) { results.appendChild(renderMatch(match)); });
    } else if (!body.notice) {
      results.appendChild(el('p', 'suggest-no-match', body.local_only ?
        '本地关键词召回暂未找到系统卡候选。' : '当前可检索的已发布系统卡中没有语义匹配项。'));
    }
    if (body.local_only || !stageToken) {
      if (body.notice) results.appendChild(el('p', 'suggest-no-match', body.notice));
      return;
    }
    if (body.fully_covered) {
      results.appendChild(el('p', 'suggest-covered-note', '已有系统卡完整覆盖本题；本次不会生成重复卡片。'));
      return;
    }
    if (gaps.length) {
      var gapSection = el('section', 'suggest-gap-list');
      gapSection.appendChild(el('h3', 'suggest-section-title', '待补充的知识点 / 错因'));
      var list = document.createElement('ul');
      gaps.forEach(function (gap) { list.appendChild(el('li', '', gap)); });
      gapSection.appendChild(list);
      results.appendChild(gapSection);
    }
    var generate = el('button', 'paper-generate-button suggest-generate-gap', '生成缺口卡');
    generate.type = 'button';
    generate.disabled = !stageToken;
    generate.addEventListener('click', function () {
      generate.disabled = true;
      generate.textContent = '生成中…';
      showStatus('正在仅针对上述未覆盖内容生成候选卡；不会写入，需你确认采用。', false);
      post(panel.dataset.generateUrl, { stage_token: stageToken }).then(function (data) {
        stageToken = '';
        generate.remove();
        results.appendChild(el('h3', 'suggest-section-title', '仅针对缺口生成的候选卡'));
        (data.cards || []).forEach(function (card) { results.appendChild(renderCard(card)); });
        showStatus('候选卡已生成，检查或修改后再采用。', false);
      }).catch(function (error) {
        stageToken = '';
        generate.remove();
        showStatus(error.message, true);
      });
    });
    results.appendChild(generate);
  }

  if (button) button.addEventListener('click', function () {
    if (page && page.dataset.hasAnswer !== '1') {
      showStatus('请先补录当时的答案，再进行语义查重。', true);
      return;
    }
    stageToken = '';
    button.disabled = true;
    button.textContent = '查重中…';
    showStatus('将当前错题必要字段与已发布系统卡候选发送给 AI 查重；此步骤不会生成卡片。', false);
    post(panel.dataset.suggestUrl, {}).then(function (body) {
      renderMatchStage(body);
    }).catch(function (error) {
      showStatus(error.message, true);
    }).finally(function () {
      button.disabled = false;
      button.textContent = '重新查重';
    });
  });

  window.addEventListener('wrong-answer-updated', function () {
    stageToken = '';
    if (results) results.replaceChildren();
    if (button && page && page.dataset.hasAnswer === '1') button.disabled = false;
    showStatus('答案已更新；请重新进行语义查重。', false);
  });
})();
