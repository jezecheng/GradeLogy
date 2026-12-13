(function () {
  'use strict';

  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrfToken = csrfMeta ? csrfMeta.content : '';

  function requestJson(url, payload) {
    return window.fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRF-Token': csrfToken
      },
      body: JSON.stringify(payload || {})
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok || !data.ok) {
          throw new Error(data.error || '暂时无法处理，请稍后重试');
        }
        return data;
      });
    });
  }

  function setStatus(tools, message) {
    var status = tools.querySelector('[data-error-card-status]');
    if (status) status.textContent = message || '';
  }

  function renderMatches(tools, matches) {
    var container = tools.querySelector('[data-error-card-matches]');
    if (!container) return;
    container.textContent = '';
    if (!matches || !matches.length) {
      var empty = document.createElement('p');
      empty.textContent = '没有召回可参考的系统卡；可自行编写并采纳个人卡片。';
      container.appendChild(empty);
      return;
    }
    var heading = document.createElement('p');
    heading.textContent = '可参考的系统卡（只读，不会复制到系统卡组）：';
    container.appendChild(heading);
    var list = document.createElement('ul');
    matches.forEach(function (match) {
      var item = document.createElement('li');
      var label = match.deck_name ? '「' + match.deck_name + '」' : '系统卡';
      var coverage = match.ai_coverage ? ' · AI 判定：' + match.ai_coverage : '';
      var title = document.createElement('strong');
      title.textContent = label + coverage + '：' + (match.front || '');
      item.appendChild(title);
      if (match.back) {
        var detail = document.createElement('p');
        detail.textContent = '背面：' + match.back;
        item.appendChild(detail);
      }
      if (match.ai_reason || match.reason) {
        var reason = document.createElement('p');
        reason.textContent = match.ai_reason || match.reason;
        item.appendChild(reason);
      }
      list.appendChild(item);
    });
    container.appendChild(list);
  }

  function setDecks(tools, decks, selectedId) {
    var select = tools.querySelector('[data-error-card-deck]');
    if (!select) return;
    select.textContent = '';
    var defaultOption = document.createElement('option');
    defaultOption.value = '0';
    defaultOption.textContent = '新建 / 默认「错因知识卡」';
    select.appendChild(defaultOption);
    (decks || []).forEach(function (deck) {
      var option = document.createElement('option');
      option.value = String(deck.id);
      option.textContent = deck.name;
      select.appendChild(option);
    });
    select.value = String(selectedId || 0);
  }

  function showEditor(tools, suggestions) {
    var form = tools.querySelector('[data-error-card-editor]');
    var select = tools.querySelector('[data-error-card-suggestion]');
    if (!form || !select) return;
    form.hidden = false;
    form._practiceCardSuggestions = suggestions || [];
    select.textContent = '';
    (suggestions || []).forEach(function (card, index) {
      var option = document.createElement('option');
      option.value = String(index);
      option.textContent = '建议 ' + (index + 1) + (card.reason ? '：' + card.reason : '');
      select.appendChild(option);
    });
    if (suggestions && suggestions.length) {
      select.hidden = false;
      select.value = '0';
      applySuggestion(form, suggestions[0]);
    } else {
      select.hidden = true;
      applySuggestion(form, { front: '', back: '', tags: '' });
    }
  }

  function applySuggestion(form, card) {
    form.querySelector('[data-error-card-front]').value = card.front || '';
    form.querySelector('[data-error-card-back]').value = card.back || '';
    form.querySelector('[data-error-card-tags]').value = card.tags || '';
    var category = form.querySelector('[data-error-card-category]');
    if (category && card.category && Array.prototype.some.call(category.options, function (option) {
      return option.value === card.category;
    })) category.value = card.category;
  }

  document.querySelectorAll('[data-practice-card-tools]').forEach(function (tools) {
    var start = tools.querySelector('[data-error-card-start]');
    var workspace = tools.querySelector('[data-error-card-workspace]');
    var generate = tools.querySelector('[data-error-card-generate]');
    var form = tools.querySelector('[data-error-card-editor]');
    var resultLink = tools.querySelector('[data-error-card-result-link]');
    if (!start || !workspace || !form) return;

    start.addEventListener('click', function () {
      start.disabled = true;
      workspace.hidden = false;
      setStatus(tools, '正在进行本地查重…');
      requestJson(start.getAttribute('data-suggest-url'), {})
        .then(function (data) {
          renderMatches(tools, data.matches || []);
          setDecks(tools, data.decks, data.default_deck_id);
          form.querySelector('[data-error-card-category]').value = data.category || 'common_mistake';
          if (data.fully_covered) {
            setStatus(tools, data.notice || '已有系统卡完整覆盖；为避免重复，不生成个人卡片建议。');
            return;
          }
          if (data.local_only) {
            showEditor(tools, []);
            setStatus(tools, data.notice || '仅完成本地召回；请编辑卡片后自行采纳。');
            return;
          }
          form._practiceCardStageToken = data.stage_token;
          generate.hidden = false;
          setStatus(tools, '本地查重与 AI 语义判重已完成。核对参考系统卡后，再生成个人卡片建议。');
        })
        .catch(function (error) {
          setStatus(tools, error.message);
          start.disabled = false;
        });
    });

    generate.addEventListener('click', function () {
      generate.disabled = true;
      setStatus(tools, '正在生成可编辑的个人知识卡建议…');
      requestJson(generate.getAttribute('data-generate-url'), {
        stage_token: form._practiceCardStageToken
      }).then(function (data) {
        renderMatches(tools, data.matches || []);
        setDecks(tools, data.decks, data.default_deck_id);
        showEditor(tools, data.cards || []);
        setStatus(tools, '建议可编辑；只有点击“确认采纳”后才会写入你的个人卡组。');
      }).catch(function (error) {
        setStatus(tools, error.message);
        start.disabled = false;
      }).then(function () {
        generate.disabled = false;
        generate.hidden = true;
      });
    });

    var suggestionSelect = form.querySelector('[data-error-card-suggestion]');
    suggestionSelect.addEventListener('change', function () {
      var suggestions = form._practiceCardSuggestions || [];
      applySuggestion(form, suggestions[Number(suggestionSelect.value)] || {});
    });

    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var button = form.querySelector('button[type="submit"]');
      button.disabled = true;
      setStatus(tools, '正在保存到你的个人卡组…');
      var rawDeckId = form.querySelector('[data-error-card-deck]').value;
      requestJson(start.getAttribute('data-adopt-url'), {
        front: form.querySelector('[data-error-card-front]').value,
        back: form.querySelector('[data-error-card-back]').value,
        tags: form.querySelector('[data-error-card-tags]').value,
        category: form.querySelector('[data-error-card-category]').value,
        deck_id: Number(rawDeckId) || 0
      }).then(function (data) {
        setStatus(tools, data.message || '卡片已保存。');
        if (resultLink && data.deck_id) {
          resultLink.href = '/student/cards?source=personal&deck=' + encodeURIComponent(data.deck_id);
          resultLink.hidden = false;
        }
      }).catch(function (error) {
        setStatus(tools, error.message);
      }).then(function () {
        button.disabled = false;
      });
    });
  });
}());
