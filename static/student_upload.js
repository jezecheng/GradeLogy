(function () {
  'use strict';
  var dialog = document.getElementById('student-upload-modal');
  if (!dialog) return;
  var openButton = document.getElementById('student-manual-upload-open');
  dialog.querySelectorAll('.student-upload-close').forEach(function (button) {
    button.addEventListener('click', function () { dialog.close(); });
  });
  dialog.addEventListener('click', function (event) {
    if (event.target === dialog && typeof dialog.close === 'function') dialog.close();
  });

  var form = document.getElementById('student-manual-upload-form');
  if (!form) {
    if (openButton) openButton.addEventListener('click', function () {
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
    });
    return;
  }
  var fileInput = document.getElementById('student-manual-file');
  var drop = document.getElementById('student-upload-drop');
  var preview = document.getElementById('student-upload-preview');
  var canvas = document.getElementById('student-upload-canvas');
  var ctx = canvas.getContext('2d');
  var fileName = document.getElementById('student-upload-file-name');
  var errorBox = document.getElementById('student-upload-error');
  var submit = document.getElementById('student-upload-submit');
  var image = new Image();
  var currentFile = null;
  var objectUrl = '';
  var rotation = 0;
  var scale = 1;
  var dragStart = null;
  var selection = null;
  var cropEnabled = false;

  function showError(message) {
    errorBox.textContent = message || '';
    errorBox.hidden = !message;
  }

  if (openButton) openButton.addEventListener('click', function () {
    showError('');
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
  });

  function isPdf(file) {
    return file && (file.type === 'application/pdf' || /\.pdf$/i.test(file.name || ''));
  }

  function setFile(file) {
    if (!file) return;
    currentFile = file;
    rotation = 0;
    selection = null;
    cropEnabled = false;
    showError('');
    fileName.textContent = file.name || '剪贴板截图';
    preview.hidden = false;
    if (isPdf(file)) {
      canvas.hidden = true;
      dialog.querySelectorAll('[data-rotate],#student-upload-crop,#student-upload-reset')
        .forEach(function (button) { button.disabled = true; });
      fileName.textContent += ' · PDF 将按页进行识别；多题时请先截图并框选一道题';
      return;
    }
    dialog.querySelectorAll('[data-rotate],#student-upload-crop,#student-upload-reset')
      .forEach(function (button) { button.disabled = false; });
    if (!/^image\/(png|jpeg|webp)$/.test(file.type)) {
      showError('图片只支持 PNG、JPG、WEBP；也可上传 PDF。');
      currentFile = null;
      return;
    }
    canvas.hidden = false;
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = URL.createObjectURL(file);
    image.onload = draw;
    image.onerror = function () { showError('图片无法读取，请重新选择文件。'); };
    image.src = objectUrl;
  }

  function draw() {
    if (!image.naturalWidth) return;
    var quarterTurn = Math.abs(rotation % 180) === 90;
    var srcW = image.naturalWidth;
    var srcH = image.naturalHeight;
    scale = Math.min(1, 2400 / Math.max(srcW, srcH));
    var width = Math.round((quarterTurn ? srcH : srcW) * scale);
    var height = Math.round((quarterTurn ? srcW : srcH) * scale);
    canvas.width = width;
    canvas.height = height;
    ctx.clearRect(0, 0, width, height);
    ctx.save();
    ctx.translate(width / 2, height / 2);
    ctx.rotate(rotation * Math.PI / 180);
    ctx.scale(scale, scale);
    ctx.drawImage(image, -srcW / 2, -srcH / 2);
    ctx.restore();
    if (selection) {
      var x = Math.min(selection.x1, selection.x2);
      var y = Math.min(selection.y1, selection.y2);
      var w = Math.abs(selection.x2 - selection.x1);
      var h = Math.abs(selection.y2 - selection.y1);
      ctx.fillStyle = 'rgba(2,6,23,.48)';
      ctx.fillRect(0, 0, width, height);
      ctx.clearRect(x, y, w, h);
      ctx.save();
      ctx.translate(width / 2, height / 2);
      ctx.rotate(rotation * Math.PI / 180);
      ctx.scale(scale, scale);
      ctx.drawImage(image, -srcW / 2, -srcH / 2);
      ctx.restore();
      ctx.strokeStyle = '#f97316';
      ctx.lineWidth = Math.max(2, width / 500);
      ctx.setLineDash([8, 5]);
      ctx.strokeRect(x, y, w, h);
    }
  }

  function point(event) {
    var rect = canvas.getBoundingClientRect();
    return {
      x: Math.max(0, Math.min(canvas.width, (event.clientX - rect.left) * canvas.width / rect.width)),
      y: Math.max(0, Math.min(canvas.height, (event.clientY - rect.top) * canvas.height / rect.height))
    };
  }

  fileInput.addEventListener('change', function () { setFile(fileInput.files && fileInput.files[0]); });

  ['dragenter', 'dragover'].forEach(function (name) {
    drop.addEventListener(name, function (event) { event.preventDefault(); drop.classList.add('is-dragging'); });
  });
  ['dragleave', 'drop'].forEach(function (name) {
    drop.addEventListener(name, function (event) {
      event.preventDefault();
      drop.classList.remove('is-dragging');
      if (name === 'drop' && event.dataTransfer.files.length) setFile(event.dataTransfer.files[0]);
    });
  });
  document.addEventListener('paste', function (event) {
    if (!dialog.open) return;
    var items = Array.from((event.clipboardData && event.clipboardData.items) || []);
    var imageItem = items.find(function (item) { return item.type.indexOf('image/') === 0; });
    var pasted = imageItem && imageItem.getAsFile();
    if (pasted) {
      event.preventDefault();
      setFile(new File([pasted], 'clipboard.png', { type: pasted.type || 'image/png' }));
    }
  });

  canvas.addEventListener('pointerdown', function (event) {
    if (!currentFile || isPdf(currentFile)) return;
    event.preventDefault();
    canvas.setPointerCapture(event.pointerId);
    var p = point(event);
    dragStart = p;
    selection = { x1: p.x, y1: p.y, x2: p.x, y2: p.y };
    draw();
  });
  canvas.addEventListener('pointermove', function (event) {
    if (!dragStart) return;
    var p = point(event);
    selection.x2 = p.x;
    selection.y2 = p.y;
    draw();
  });
  function endSelection(event) {
    if (!dragStart) return;
    var p = point(event);
    selection.x2 = p.x;
    selection.y2 = p.y;
    dragStart = null;
    if (Math.abs(selection.x2 - selection.x1) >= 24 && Math.abs(selection.y2 - selection.y1) >= 24) {
      cropEnabled = true;
    }
    draw();
  }
  canvas.addEventListener('pointerup', endSelection);
  canvas.addEventListener('pointercancel', endSelection);

  dialog.querySelectorAll('[data-rotate]').forEach(function (button) {
    button.addEventListener('click', function () {
      if (currentFile && !isPdf(currentFile)) {
        rotation = (rotation + Number(button.dataset.rotate) + 360) % 360;
        selection = null;
        draw();
      }
    });
  });
  document.getElementById('student-upload-crop').addEventListener('click', function () {
    cropEnabled = true;
    showError(selection ? '已选择裁剪区域。点击“识别并收录”提交该区域。' : '请在图片上拖动框选一道题，再点击“识别并收录”。');
  });
  document.getElementById('student-upload-reset').addEventListener('click', function () {
    selection = null;
    cropEnabled = false;
    draw();
    showError('');
  });

  function canvasBlob() {
    return new Promise(function (resolve, reject) {
      if (!selection || !cropEnabled) {
        canvas.toBlob(function (blob) { blob ? resolve(blob) : reject(new Error('图片处理失败')); }, 'image/png');
        return;
      }
      var x = Math.min(selection.x1, selection.x2);
      var y = Math.min(selection.y1, selection.y2);
      var width = Math.abs(selection.x2 - selection.x1);
      var height = Math.abs(selection.y2 - selection.y1);
      if (width < 24 || height < 24) return reject(new Error('裁剪区域太小，请重新框选'));
      var cropped = document.createElement('canvas');
      cropped.width = Math.round(width);
      cropped.height = Math.round(height);
      cropped.getContext('2d').drawImage(canvas, x, y, width, height, 0, 0, cropped.width, cropped.height);
      cropped.toBlob(function (blob) { blob ? resolve(blob) : reject(new Error('裁剪图片处理失败')); }, 'image/png');
    });
  }

  function appendManualCard(question) {
    var board = document.querySelector('.wq-board');
    var grid = document.getElementById('wq-grid');
    if (!board || !grid) return false;
    if (board.dataset.sourceFilter !== 'all' && board.dataset.sourceFilter !== 'manual') return false;
    if (board.dataset.reviewFilter && board.dataset.reviewFilter !== question.status) return false;
    if (board.dataset.subjectFilter && board.dataset.subjectFilter !== question.subject) return false;
    if (board.dataset.verdictFilter) return false;
    if (board.dataset.courseFilter && board.dataset.courseFilter !== String(question.course_id)) return false;
    if (board.dataset.searchFilter && ![question.stem, question.answer, question.solution].join(' ')
      .toLowerCase().includes(board.dataset.searchFilter.toLowerCase())) return false;
    var selectedTags = [];
    try { selectedTags = JSON.parse(board.dataset.tagFilter || '[]'); } catch (_) { selectedTags = []; }
    if (selectedTags.length && !selectedTags.some(function (tag) { return question.tags.indexOf(tag) >= 0; })) return false;

    var card = document.createElement('article');
    card.className = 'wq-card';
    card.id = 'manual-' + question.id;
    card.dataset.qid = question.id;
    card.dataset.recordId = question.record_id;
    card.dataset.sourceType = 'manual';
    card.dataset.status = question.status;

    var head = document.createElement('header');
    head.className = 'wq-card-head';
    var selectLabel = document.createElement('label');
    selectLabel.className = 'wq-checkbox-wrap';
    selectLabel.setAttribute('aria-label', '选择自主录题');
    var checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.className = 'wq-select-check';
    checkbox.value = question.record_id;
    checkbox.dataset.sourceType = 'manual';
    var checkmark = document.createElement('span');
    checkmark.className = 'checkmark';
    checkmark.setAttribute('aria-hidden', 'true');
    selectLabel.append(checkbox, checkmark);

    function badge(className, text) {
      var element = document.createElement('span');
      element.className = className;
      element.textContent = text || '';
      return element;
    }
    head.append(selectLabel, badge('wq-subject-badge', question.subject),
      badge('wq-source-badge source-manual', question.source_label),
      badge('wq-context', question.context), badge('wq-verdict-badge verdict-source', '自主录入'));
    var remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'wq-btn-dismiss';
    remove.title = '移出错题本';
    remove.setAttribute('aria-label', '移出自主录入题');
    remove.dataset.csrf = question.csrf;
    remove.textContent = '🗑';
    head.appendChild(remove);
    card.appendChild(head);

    var body = document.createElement('div');
    body.className = 'wq-card-body';
    var number = document.createElement('div');
    number.className = 'wq-question-no';
    var link = document.createElement('a');
    link.href = question.detail_url;
    link.textContent = '第 ' + question.no + ' 题 ↗';
    number.appendChild(link);
    body.appendChild(number);
    if (question.image_url) {
      var imageButton = document.createElement('button');
      imageButton.type = 'button';
      imageButton.className = 'wq-card-img-wrap';
      imageButton.dataset.lightboxSrc = question.image_url;
      imageButton.setAttribute('aria-label', '放大自主上传题图');
      var image = document.createElement('img');
      image.src = question.image_url;
      image.alt = question.image_title || '自主上传题图';
      image.loading = 'lazy';
      imageButton.appendChild(image);
      var hint = badge('wq-img-zoom-hint', '⌕ 点击放大原题');
      imageButton.appendChild(hint);
      body.appendChild(imageButton);
    } else {
      body.appendChild(badge('wq-card-stem question-stem', question.stem));
    }
    if (question.tags && question.tags.length) {
      var tags = document.createElement('div');
      tags.className = 'wq-card-tags';
      tags.setAttribute('aria-label', '匹配知识点');
      question.tags.forEach(function (tag) {
        var tagUrl = new URL('/student/wrong-questions', window.location.origin);
        tagUrl.searchParams.set('source', board.dataset.sourceFilter || 'all');
        tagUrl.searchParams.set('tags', Array.from(new Set(selectedTags.concat([tag]))).join(','));
        if (board.dataset.subjectFilter) tagUrl.searchParams.set('subject', board.dataset.subjectFilter);
        var chip = document.createElement('a');
        chip.className = 'wq-tag-chip';
        chip.href = tagUrl.toString();
        chip.textContent = tag;
        tags.appendChild(chip);
      });
      body.appendChild(tags);
    }
    card.appendChild(body);

    var details = document.createElement('details');
    details.className = 'wq-detail';
    var summary = document.createElement('summary');
    summary.textContent = '完整题干、答案与学习记录';
    details.appendChild(summary);
    var detail = document.createElement('div');
    detail.className = 'wq-detail-content';
    var detailLink = document.createElement('p');
    var detailAnchor = document.createElement('a');
    detailAnchor.className = 'wq-source-link';
    detailAnchor.href = question.detail_url;
    detailAnchor.textContent = '打开沉浸式详情与 AI 伴学 →';
    detailLink.appendChild(detailAnchor);
    detail.appendChild(detailLink);
    function detailBlock(label, value, className) {
      if (!value) return;
      var section = document.createElement('section');
      section.className = 'wq-block';
      section.appendChild(badge('wq-label', label));
      var text = document.createElement('div');
      text.className = className || 'wq-text';
      text.textContent = value;
      section.appendChild(text);
      detail.appendChild(section);
    }
    detailBlock('完整题干', question.stem, 'question-stem wq-text');
    detailBlock('参考答案', question.answer);
    detailBlock('解析', question.solution);
    if (question.image_url) {
      var original = document.createElement('a');
      original.className = 'wq-source-link';
      original.href = question.source_url || question.image_url;
      original.target = '_blank';
      original.rel = 'noopener';
      original.textContent = question.source_url ? '查看原始 PDF' : '打开原始题图';
      detail.appendChild(original);
    }
    details.appendChild(detail);
    card.appendChild(details);

    var footer = document.createElement('footer');
    footer.className = 'wq-card-foot';
    footer.appendChild(badge('wq-date', (question.created_at || '').slice(0, 10)));
    var mastery = document.createElement('button');
    mastery.type = 'button';
    mastery.className = 'wq-mastery-btn state-open';
    mastery.dataset.csrf = question.csrf;
    mastery.setAttribute('aria-label', '掌握状态：未掌握');
    mastery.textContent = '○ 未掌握';
    footer.appendChild(mastery);
    card.appendChild(footer);
    grid.prepend(card);
    if (window.renderKatexIn) window.renderKatexIn(card.querySelector('.wq-card-stem'));
    return true;
  }

  form.addEventListener('submit', async function (event) {
    event.preventDefault();
    showError('');
    if (!currentFile) return showError('请先选择或粘贴一道题目的图片 / PDF。');
    submit.disabled = true;
    submit.textContent = '识别中…';
    try {
      var body = new FormData(form);
      if (!isPdf(currentFile)) {
        var blob = (rotation || cropEnabled) ? await canvasBlob() : currentFile;
        var filename = (rotation || cropEnabled) ? 'manual-question.png' : (currentFile.name || 'manual-question.png');
        body.set('file', blob, filename);
      } else {
        body.set('file', currentFile, currentFile.name || 'manual-question.pdf');
      }
      var response = await fetch('/student/manual-wrong-question/upload', {
        method: 'POST', body: body, credentials: 'same-origin',
        headers: { 'Accept': 'application/json', 'X-CSRF-Token': body.get('_csrf') || '' }
      });
      var result = await response.json().catch(function () { return {}; });
      if (!response.ok || !result.ok) throw new Error(result.error || '识别失败，请稍后重试');
      submit.textContent = result.warning ? '题目已收录（解析待补充）' : '已识别并收录';
      var inserted = appendManualCard(result.question);
      dialog.close();
      if (!inserted) {
        var target = new URL('/student/wrong-questions', window.location.origin);
        target.searchParams.set('source', 'manual');
        window.location.assign(target.toString());
      }
    } catch (error) {
      showError(error.message || '上传失败，请稍后重试。');
      submit.disabled = false;
      submit.textContent = '识别并收录';
    }
  });
})();
