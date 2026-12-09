(function () {
  // 示例卡片：不入库，点击 / 空格 / 回车翻转，让新同学先看到效果。
  var demo = document.querySelector('[data-demo-card]');
  if (demo) {
    var demoInner = demo.querySelector('.fc-inner');
    var toggleDemo = function () { demo.classList.toggle('is-flipped'); };
    if (demoInner) {
      demoInner.addEventListener('click', toggleDemo);
      demoInner.addEventListener('keydown', function (event) {
        if (event.key === ' ' || event.key === 'Enter') {
          event.preventDefault();
          toggleDemo();
        }
      });
    }
  }

  // 聚焦卡组：展开卡组区按钮 + 记住上次学习的卡组
  var deckSection = document.getElementById('fc-decks');
  var focusBar = document.querySelector('.fc-focus');
  var uiUser = (document.body && document.body.dataset && document.body.dataset.uiUser) || '';
  var storageKey = 'gradelogy.student.cards.lastDeck.' + uiUser;

  Array.prototype.forEach.call(document.querySelectorAll('[data-open-decks]'), function (link) {
    link.addEventListener('click', function () {
      if (deckSection) deckSection.open = true;
    });
  });

  var lastDeck = '';
  try { lastDeck = localStorage.getItem(storageKey) || ''; } catch (e) {}

  if (focusBar && focusBar.dataset.focusDeck) {
    try { localStorage.setItem(storageKey, focusBar.dataset.focusDeck); } catch (e) {}
  }

  // 无任何筛选参数进入时，若上次卡组仍可学且不同于本次推荐，直接回到该卡组。
  if (window.location.search.length <= 1 && lastDeck
      && (!focusBar || lastDeck !== focusBar.dataset.focusDeck)) {
    var lastTarget = document.querySelector(
      '.fc-deck[data-deck-id="' + lastDeck + '"][data-deck-active="1"]');
    if (lastTarget) window.location.replace('?deck=' + encodeURIComponent(lastDeck));
  }

  var cards = Array.prototype.slice.call(document.querySelectorAll('.fc-stage .fc-card'));
  if (!cards.length) return;

  var idx = 0;
  var flipped = false;
  var progress = document.getElementById('fc-progress');
  var form = document.getElementById('fc-review-form');
  var prevBtn = document.getElementById('fc-prev');
  var nextBtn = document.getElementById('fc-next');
  var flipBtn = document.getElementById('fc-flip');
  var rateButtons = form ? Array.prototype.slice.call(form.querySelectorAll('button[name="rating"]')) : [];

  function render() {
    cards.forEach(function (card, i) {
      card.classList.toggle('is-hidden', i !== idx);
      card.classList.toggle('is-flipped', i === idx && flipped);
    });
    if (progress) progress.textContent = String(idx + 1);
    if (form && cards[idx].dataset.reviewUrl) form.action = cards[idx].dataset.reviewUrl;
    rateButtons.forEach(function (btn) {
      // 与 Anki 一致：先翻面核对答案，再评分；按钮上显示下次间隔
      btn.disabled = !flipped;
      var hint = btn.querySelector('[data-next-for]');
      var key = 'preview' + btn.value.charAt(0).toUpperCase() + btn.value.slice(1);
      if (hint) hint.textContent = cards[idx].dataset[key] || '';
    });
    if (prevBtn) prevBtn.disabled = idx === 0;
    if (nextBtn) nextBtn.disabled = idx === cards.length - 1;
  }

  function go(step) {
    idx = Math.max(0, Math.min(cards.length - 1, idx + step));
    flipped = false;
    render();
  }

  function flip() {
    flipped = !flipped;
    render();
  }

  cards.forEach(function (card, i) {
    var inner = card.querySelector('.fc-inner');
    if (!inner) return;
    inner.addEventListener('click', function () {
      idx = i;
      flip();
    });
    inner.addEventListener('keydown', function (event) {
      if (event.key === ' ' || event.key === 'Enter') {
        event.preventDefault();
        flip();
      }
    });
  });

  if (flipBtn) flipBtn.addEventListener('click', flip);
  if (prevBtn) prevBtn.addEventListener('click', function () { go(-1); });
  if (nextBtn) nextBtn.addEventListener('click', function () { go(1); });

  document.addEventListener('keydown', function (event) {
    var tag = (event.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    if (event.key === 'ArrowLeft') {
      go(-1);
    } else if (event.key === 'ArrowRight') {
      go(1);
    } else if (event.key === ' ') {
      event.preventDefault();
      flip();
    } else if (event.key >= '1' && event.key <= '4') {
      // 1–4 对应 忘记 / 困难 / 良好 / 简单
      var button = rateButtons[Number(event.key) - 1];
      if (button && !button.disabled) {
        event.preventDefault();
        button.click();
      }
    }
  });

  render();
})();
