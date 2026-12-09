(function () {
  'use strict';

  var toastTimer;

  function csrfFor(element) {
    var card = element && element.closest('.wq-card');
    var token = card && card.querySelector('[data-csrf]');
    return token ? token.dataset.csrf : '';
  }

  function postJson(url, data, csrf) {
    return fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
        'X-CSRF-Token': csrf || ''
      },
      body: JSON.stringify(data)
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok || !body.ok) {
          var error = new Error(body.error || '操作失败，请稍后重试');
          error.payload = body;
          throw error;
        }
        return body;
      });
    });
  }

  function showToast(message, undo) {
    var toast = document.getElementById('wq-toast');
    if (!toast) return;
    window.clearTimeout(toastTimer);
    toast.querySelector('span').textContent = message;
    var button = toast.querySelector('button');
    button.hidden = !undo;
    button.onclick = null;
    if (undo) {
      button.onclick = function () {
        button.disabled = true;
        undo().then(function () {
          toast.hidden = true;
        }).catch(function (error) {
          toast.querySelector('span').textContent = error.message;
          button.hidden = true;
          toastTimer = window.setTimeout(function () { toast.hidden = true; }, 2800);
        });
      };
    }
    toast.hidden = false;
    toastTimer = window.setTimeout(function () {
      toast.hidden = true;
      button.disabled = false;
    }, undo ? 4500 : 3000);
  }

  function cardItems(cards) {
    return cards.map(function (card) {
      return { source_type: card.dataset.sourceType, id: Number(card.dataset.recordId) };
    });
  }

  function animateRemove(cards) {
    cards.forEach(function (card) {
      card.classList.add('is-removing');
      window.setTimeout(function () {
        card.remove();
        refreshToolbar();
      }, 210);
    });
    refreshToolbar();
  }

  function dismissCards(cards) {
    var items = cardItems(cards);
    if (!items.length) return;
    var csrf = csrfFor(cards[0]);
    postJson('/student/wrong-questions/dismiss', { items: items, action: 'dismiss' }, csrf)
      .then(function () {
        animateRemove(cards);
        var message = items.length === 1 ? '已从错题本移出' : '已移出 ' + items.length + ' 道错题';
        showToast(message, function () {
          return postJson('/student/wrong-questions/dismiss', { items: items, action: 'restore' }, csrf)
            .then(function () { window.location.reload(); });
        });
      }).catch(function (error) { showToast(error.message); });
  }

  function selectedCards() {
    return Array.prototype.slice.call(document.querySelectorAll('.wq-select-check:checked'))
      .map(function (input) { return input.closest('.wq-card'); })
      .filter(Boolean);
  }

  function refreshToolbar() {
    var toolbar = document.getElementById('wq-batch-toolbar');
    if (!toolbar) return;
    var selected = selectedCards();
    document.getElementById('wq-selected-count').textContent = selected.length;
    toolbar.hidden = selected.length === 0;
    document.querySelectorAll('.wq-card').forEach(function (card) {
      var input = card.querySelector('.wq-select-check');
      card.classList.toggle('is-selected', !!input && input.checked);
    });
    var selectAll = document.getElementById('wq-select-all');
    if (selectAll) {
      var all = document.querySelectorAll('.wq-select-check');
      selectAll.checked = all.length > 0 && selected.length === all.length;
      selectAll.indeterminate = selected.length > 0 && selected.length < all.length;
    }
  }

  function setMastery(card, status) {
    var button = card.querySelector('.wq-mastery-btn');
    var labels = {
      open: ['○', '未掌握'],
      reviewed: ['◐', '学习中'],
      mastered: ['✓', '已掌握']
    };
    card.dataset.status = status;
    card.classList.toggle('is-mastered', status === 'mastered');
    button.className = 'wq-mastery-btn state-' + status;
    button.textContent = labels[status][0] + ' ' + labels[status][1];
    button.setAttribute('aria-label', '掌握状态：' + labels[status][1]);

    var filter = document.querySelector('.wq-board').dataset.reviewFilter;
    var keep = !filter || filter === status || (filter === 'reviewed' && status === 'reviewed');
    if (!keep) animateRemove([card]);
  }

  function changeMastery(card, status) {
    var button = card.querySelector('.wq-mastery-btn');
    button.disabled = true;
    postJson('/student/wrong-questions/status', {
      source_type: card.dataset.sourceType, record_id: Number(card.dataset.recordId), status: status
    }, csrfFor(card)).then(function () {
      setMastery(card, status);
    }).catch(function (error) {
      showToast(error.message);
    }).finally(function () { button.disabled = false; });
  }

  function applyAnswerNote(card, note) {
    card.dataset.hasAnswer = '1';
    card.dataset.answerNote = JSON.stringify(note || {});
    var region = card.querySelector('[data-my-answer]');
    if (!region) return;
    var body = region.querySelector('.wq-my-answer-body');
    if (body && window.WrongAnswerDialog) window.WrongAnswerDialog.render(body, note);
    var openButton = region.querySelector('[data-answer-open]');
    if (openButton) openButton.textContent = '编辑我的答案';
    var geometry = region.querySelector('.wq-geometry-note');
    if (geometry) geometry.hidden = !note || note.figure_complexity !== 'complex';
  }

  function openAnswerForCard(card) {
    if (!window.WrongAnswerDialog) return Promise.resolve(null);
    return window.WrongAnswerDialog.open({
      sourceType: card.dataset.sourceType,
      recordId: card.dataset.recordId,
      note: window.WrongAnswerDialog.noteFrom(card)
    }).then(function (note) {
      if (note) applyAnswerNote(card, note);
      return note;
    });
  }

  function toggleCorrectionForm(button) {
    var section = button.closest('.wq-correction-section');
    var form = section.querySelector('.wq-correction-form');
    form.hidden = !form.hidden;
    if (!form.hidden) section.querySelector('.wq-correction-history').hidden = true;
  }

  function addHistoryText(parent, className, text) {
    var node = document.createElement('div');
    node.className = className;
    node.textContent = text || '';
    parent.appendChild(node);
  }

  function loadCorrectionHistory(section, questionId) {
    var loading = section.querySelector('.wq-history-loading');
    var list = section.querySelector('.wq-history-list');
    loading.hidden = false;
    list.replaceChildren();
    fetch('/student/question/' + encodeURIComponent(questionId) + '/corrections', {
      credentials: 'same-origin', headers: { 'Accept': 'application/json' }
    }).then(function (response) { return response.json(); }).then(function (data) {
      loading.hidden = true;
      if (!data.ok) throw new Error(data.error || '加载失败');
      if (!data.corrections || !data.corrections.length) {
        addHistoryText(list, 'wq-history-empty', '暂无订正记录');
        return;
      }
      data.corrections.forEach(function (correction) {
        var item = document.createElement('div');
        item.className = 'wq-history-item';
        addHistoryText(item, 'wq-history-time', correction.created_at);
        if (correction.content) addHistoryText(item, 'wq-history-content', correction.content);
        if (correction.image_url) {
          var image = document.createElement('img');
          image.src = correction.image_url;
          image.alt = '订正图片';
          image.loading = 'lazy';
          item.appendChild(image);
        }
        list.appendChild(item);
      });
    }).catch(function (error) {
      loading.hidden = true;
      addHistoryText(list, 'wq-history-empty', error.message || '加载失败，请稍后重试');
    });
  }

  function toggleCorrectionHistory(button, questionId) {
    var section = button.closest('.wq-correction-section');
    var history = section.querySelector('.wq-correction-history');
    history.hidden = !history.hidden;
    if (!history.hidden) {
      section.querySelector('.wq-correction-form').hidden = true;
      loadCorrectionHistory(section, questionId);
    }
  }

  function removeCorrectionPreview(button) {
    var preview = button.closest('.wq-preview');
    var input = preview.previousElementSibling;
    if (input && input.type === 'file') input.value = '';
    preview.hidden = true;
  }

  function init() {
    var grid = document.getElementById('wq-grid');
    if (!grid) return;

    grid.addEventListener('change', function (event) {
      if (!event.target.matches('.wq-select-check')) return;
      if (event.target.checked && selectedCards().length > 100) {
        event.target.checked = false;
        showToast('每次最多选择 100 道错题');
      }
      refreshToolbar();
    });
    grid.addEventListener('click', function (event) {
      var dismiss = event.target.closest('.wq-btn-dismiss');
      if (dismiss) {
        event.preventDefault();
        if (window.confirm('确认将此题移出错题本？可在 5 秒内撤销。')) dismissCards([dismiss.closest('.wq-card')]);
        return;
      }
      var mastery = event.target.closest('.wq-mastery-btn');
      if (mastery) {
        event.preventDefault();
        var card = mastery.closest('.wq-card');
        var next = { open: 'reviewed', reviewed: 'mastered', mastered: 'open' }[card.dataset.status] || 'reviewed';
        if (next !== 'open' && card.dataset.hasAnswer !== '1') {
          openAnswerForCard(card).then(function (note) {
            if (note) changeMastery(card, next);
          });
          return;
        }
        changeMastery(card, next);
        return;
      }
      var answerOpen = event.target.closest('[data-answer-open]');
      if (answerOpen) {
        event.preventDefault();
        openAnswerForCard(answerOpen.closest('.wq-card'));
        return;
      }
      var preview = event.target.closest('[data-lightbox-src]');
      if (preview) {
        var dialog = document.getElementById('wq-lightbox');
        dialog.querySelector('img').src = preview.dataset.lightboxSrc;
        if (typeof dialog.showModal === 'function') dialog.showModal();
        else dialog.setAttribute('open', '');
      }
    });

    document.querySelectorAll('.wq-correction-toggle').forEach(function (button) {
      button.addEventListener('click', function () { toggleCorrectionForm(button); });
    });
    document.querySelectorAll('.wq-history-toggle').forEach(function (button) {
      var id = button.closest('.wq-correction-section').dataset.questionId;
      button.addEventListener('click', function () { toggleCorrectionHistory(button, id); });
    });
    document.querySelectorAll('.wq-preview-remove').forEach(function (button) {
      button.addEventListener('click', function () { removeCorrectionPreview(button); });
    });
    document.querySelectorAll('.wq-file-input').forEach(function (input) {
      input.addEventListener('change', function () {
        var preview = input.nextElementSibling;
        var file = input.files && input.files[0];
        if (!preview || !file || !file.type.startsWith('image/')) {
          if (preview) preview.hidden = true;
          return;
        }
        var reader = new FileReader();
        reader.onload = function (event) {
          preview.querySelector('img').src = event.target.result;
          preview.hidden = false;
        };
        reader.readAsDataURL(file);
      });
    });

    var selectAll = document.getElementById('wq-select-all');
    if (selectAll) selectAll.addEventListener('change', function () {
      var inputs = Array.prototype.slice.call(document.querySelectorAll('.wq-select-check'));
      inputs.forEach(function (input, index) { input.checked = selectAll.checked && index < 100; });
      if (selectAll.checked && inputs.length > 100) showToast('一次最多选择 100 道，已选中前 100 道');
      refreshToolbar();
    });
    document.querySelector('.wq-batch-clear').addEventListener('click', function () {
      document.querySelectorAll('.wq-select-check').forEach(function (input) { input.checked = false; });
      refreshToolbar();
    });
    document.querySelector('.wq-batch-master').addEventListener('click', function () {
      var cards = selectedCards();
      var items = cardItems(cards);
      if (!items.length) return;
      postJson('/student/wrong-questions/batch-status', { items: items, status: 'mastered' }, csrfFor(cards[0]))
        .then(function () { cards.forEach(function (card) { setMastery(card, 'mastered'); }); showToast('已将 ' + items.length + ' 道错题标记为已掌握'); })
        .catch(function (error) {
          var missing = error.payload && error.payload.need_answer && error.payload.missing;
          if (missing && missing.length) {
            showToast(error.message + '，请先补录');
            var first = missing[0];
            var card = document.querySelector(
              '.wq-card[data-source-type="' + first.source_type + '"][data-record-id="' + first.record_id + '"]');
            if (card) {
              card.scrollIntoView({ behavior: 'smooth', block: 'center' });
              openAnswerForCard(card);
            }
            return;
          }
          showToast(error.message);
        });
    });
    document.querySelector('.wq-batch-dismiss').addEventListener('click', function () {
      var cards = selectedCards();
      if (!cards.length || !window.confirm('确定移出选中的 ' + cards.length + ' 道错题？可在 5 秒内撤销。')) return;
      dismissCards(cards);
    });
    document.querySelector('.wq-batch-compose').addEventListener('click', function () {
      var cards = selectedCards();
      if (!cards.length) {
        showToast('请至少选择 1 道错题');
        return;
      }
      var form = document.createElement('form');
      form.method = 'post';
      form.action = '/student/paper-compose';
      [['items', JSON.stringify(cardItems(cards))], ['_csrf', csrfFor(cards[0])]].forEach(function (pair) {
        var input = document.createElement('input');
        input.type = 'hidden';
        input.name = pair[0];
        input.value = pair[1];
        form.appendChild(input);
      });
      document.body.appendChild(form);
      form.submit();
    });

    var dialog = document.getElementById('wq-lightbox');
    dialog.querySelector('.wq-lightbox-close').addEventListener('click', function () { dialog.close(); });
    dialog.addEventListener('click', function (event) {
      if (event.target === dialog) dialog.close();
    });
  }

  window.toggleCorrectionForm = toggleCorrectionForm;
  window.toggleCorrectionHistory = toggleCorrectionHistory;
  window.removeCorrectionPreview = removeCorrectionPreview;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
