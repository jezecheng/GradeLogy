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

  var cards = Array.prototype.slice.call(document.querySelectorAll('.fc-stage .fc-card'));
  if (!cards.length) return;

  var idx = 0;
  var flipped = false;
  var progress = document.getElementById('fc-progress');
  var form = document.getElementById('fc-review-form');
  var prevBtn = document.getElementById('fc-prev');
  var nextBtn = document.getElementById('fc-next');
  var flipBtn = document.getElementById('fc-flip');

  function render() {
    cards.forEach(function (card, i) {
      card.classList.toggle('is-hidden', i !== idx);
      card.classList.toggle('is-flipped', i === idx && flipped);
    });
    if (progress) progress.textContent = String(idx + 1);
    if (form && cards[idx].dataset.reviewUrl) form.action = cards[idx].dataset.reviewUrl;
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
    }
  });

  render();
})();
