(function () {
  // 弹窗绑定与卡片轮播相互独立：空卡组没有轮播节点，也必须能打开“编辑主数据”“卡片工具”
  function openDialog(id) {
    var dialog = document.getElementById(id);
    if (dialog && typeof dialog.showModal === 'function') dialog.showModal();
  }
  Array.prototype.forEach.call(document.querySelectorAll('[data-dialog-open]'), function (btn) {
    btn.addEventListener('click', function () { openDialog(btn.getAttribute('data-dialog-open')); });
  });
  Array.prototype.forEach.call(document.querySelectorAll('[data-dialog-close]'), function (btn) {
    btn.addEventListener('click', function () {
      var dialog = btn.closest('dialog');
      if (dialog) dialog.close();
    });
  });
  Array.prototype.forEach.call(document.querySelectorAll('dialog.modal'), function (dialog) {
    dialog.addEventListener('click', function (event) {
      if (event.target !== dialog) return;
      var rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right ||
          event.clientY < rect.top || event.clientY > rect.bottom) {
        dialog.close();
      }
    });
  });

  var carousel = document.getElementById('af-carousel');
  var dataEl = document.getElementById('af-cards-data');
  if (!carousel || !dataEl) return;

  var cards;
  try {
    cards = JSON.parse(dataEl.textContent || '[]');
  } catch (err) {
    return;
  }
  if (!cards.length) return;

  var slides = Array.prototype.slice.call(carousel.querySelectorAll('.af-slide'));
  var counter = document.getElementById('af-current');
  var prevBtn = document.getElementById('af-prev');
  var nextBtn = document.getElementById('af-next');
  var current = 0;
  var swiped = false;

  function show(index) {
    current = Math.max(0, Math.min(slides.length - 1, index));
    slides.forEach(function (slide, i) {
      slide.classList.toggle('is-hidden', i !== current);
      if (i !== current) {
        var card = slide.querySelector('.fc-card');
        if (card) card.classList.remove('is-flipped');
      }
    });
    if (counter) counter.textContent = String(current + 1);
    if (prevBtn) prevBtn.disabled = current === 0;
    if (nextBtn) nextBtn.disabled = current === slides.length - 1;
  }

  function go(step) {
    show(current + step);
  }

  slides.forEach(function (slide) {
    var inner = slide.querySelector('.fc-inner');
    var card = slide.querySelector('.fc-card');
    if (!inner || !card) return;
    var toggle = function () {
      card.classList.toggle('is-flipped');
    };
    inner.addEventListener('click', function () {
      if (swiped) {
        swiped = false;
        return;
      }
      toggle();
    });
    inner.addEventListener('keydown', function (event) {
      if (event.key === ' ' || event.key === 'Enter') {
        event.preventDefault();
        toggle();
      }
    });
  });

  if (prevBtn) prevBtn.addEventListener('click', function () { go(-1); });
  if (nextBtn) nextBtn.addEventListener('click', function () { go(1); });

  var startX = null;
  var startY = null;
  carousel.addEventListener('pointerdown', function (event) {
    startX = event.clientX;
    startY = event.clientY;
  });
  carousel.addEventListener('pointerup', function (event) {
    if (startX === null) return;
    var dx = event.clientX - startX;
    var dy = event.clientY - startY;
    startX = null;
    if (Math.abs(dx) > 45 && Math.abs(dx) > Math.abs(dy) * 1.2) {
      swiped = true;
      go(dx < 0 ? 1 : -1);
    }
  });
  carousel.addEventListener('pointercancel', function () { startX = null; });

  document.addEventListener('keydown', function (event) {
    var tag = (event.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select' || event.target.isContentEditable) return;
    if (document.querySelector('dialog[open]')) return;
    if (event.key === 'ArrowLeft') {
      go(-1);
    } else if (event.key === 'ArrowRight') {
      go(1);
    }
  });

  // 弹窗打开 / 关闭（绑定已提到脚本开头，空卡组也可用）

  // 单卡编辑：共享同一张表单，在弹窗里切换当前卡片
  var editDialog = document.getElementById('af-edit-dialog');
  var editForm = document.getElementById('af-edit-form');
  var editCounter = document.getElementById('af-edit-current');
  var editPrev = document.getElementById('af-edit-prev');
  var editNext = document.getElementById('af-edit-next');
  var ankiNotice = document.getElementById('af-edit-anki');
  var ankiLink = document.getElementById('af-edit-anki-link');
  var providerSelect = document.getElementById('af-ai-provider');
  var modelInput = document.getElementById('af-ai-model');
  var editBtn = document.getElementById('af-edit-card');
  var editing = 0;

  function field(name) {
    return editForm.elements.namedItem(name);
  }

  function setProvider(provider, model) {
    if (!providerSelect || !modelInput) return;
    provider = provider || '';
    var exists = Array.prototype.some.call(providerSelect.options, function (option) {
      return option.value === provider;
    });
    if (provider && !exists) {
      var option = document.createElement('option');
      option.value = provider;
      option.textContent = '其他 AI';
      providerSelect.appendChild(option);
    }
    providerSelect.value = provider;
    modelInput.value = model || '';
  }

  function fillEdit(index) {
    editing = Math.max(0, Math.min(cards.length - 1, index));
    var card = cards[editing];
    if (editCounter) editCounter.textContent = String(editing + 1);
    if (editPrev) editPrev.disabled = editing === 0;
    if (editNext) editNext.disabled = editing === cards.length - 1;
    show(editing);

    var isAnki = !!card.is_anki_source;
    editForm.hidden = isAnki;
    if (ankiNotice) ankiNotice.hidden = !isAnki;
    if (isAnki) {
      if (ankiLink) ankiLink.href = card.anki_url || card.edit_url;
      return;
    }

    editForm.action = card.edit_url;
    var version = field('version');
    var snapshot = field('duplicate_snapshot');
    if (version) version.value = card.version || '';
    if (snapshot) snapshot.value = '';

    var typeSelect = field('card_type');
    if (typeSelect) {
      var basic = typeSelect.querySelector('option[value="basic"]');
      if (basic) basic.hidden = card.card_type !== 'basic';
      typeSelect.value = card.card_type;
    }
    field('front_html').value = card.front_html || '';
    field('back_html').value = card.back_html || '';
    field('chapter_path').value = card.chapter_path || '';
    field('tags').value = card.tags || '';
    field('keywords').value = (card.keywords || []).join('，');
    field('easy_mistake_tip').value = card.easy_mistake_tip || '';
    setProvider(card.ai_provider, card.ai_model);
  }

  if (editBtn && editDialog) {
    editBtn.addEventListener('click', function () {
      fillEdit(current);
      openDialog('af-edit-dialog');
    });
  }
  if (editPrev) editPrev.addEventListener('click', function () { fillEdit(editing - 1); });
  if (editNext) editNext.addEventListener('click', function () { fillEdit(editing + 1); });

  show(0);
})();
