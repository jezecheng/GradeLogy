(function () {
  'use strict';

  var dialog = document.getElementById('wq-answer-dialog');
  if (!dialog) return;
  var form = dialog.querySelector('form');
  var errorBox = form.querySelector('.wq-answer-error');
  var preview = form.querySelector('.wq-answer-preview');
  var fileInput = form.querySelector('input[name="answer_image"]');
  var geometryHint = form.querySelector('[data-geometry-hint]');
  var submitBtn = form.querySelector('button[type="submit"]');
  var pending = null;
  var existingImageUrl = '';

  function field(name) { return form.elements[name]; }

  function setError(message) {
    errorBox.textContent = message || '';
    errorBox.hidden = !message;
  }

  function recallValue() {
    var checked = form.querySelector('input[name="recall_status"]:checked');
    return checked ? checked.value : 'remembered';
  }

  function updateGeometryHint() {
    geometryHint.hidden = field('figure_complexity').value !== 'complex';
  }

  function showPreview(src) {
    preview.querySelector('img').src = src;
    preview.hidden = false;
  }

  function resetPreview() {
    existingImageUrl = '';
    fileInput.value = '';
    preview.hidden = true;
    preview.querySelector('img').removeAttribute('src');
  }

  function close() {
    if (dialog.open && typeof dialog.close === 'function') dialog.close();
    else dialog.removeAttribute('open');
  }

  function finish(note) {
    var current = pending;
    pending = null;
    if (current) current.resolve(note || null);
  }

  function open(options) {
    options = options || {};
    form.reset();
    setError('');
    resetPreview();
    field('source_type').value = options.sourceType || '';
    field('record_id').value = options.recordId || '';
    field('figure_complexity').value = 'unknown';
    var note = options.note || null;
    if (note) {
      var recall = form.querySelector('input[name="recall_status"][value="' + (note.recall_status || 'remembered') + '"]');
      if (recall) recall.checked = true;
      field('student_answer').value = note.student_answer || '';
      field('error_reason').value = note.error_reason || '';
      field('figure_complexity').value = note.figure_complexity || 'unknown';
      existingImageUrl = note.answer_image_url || '';
      if (existingImageUrl) showPreview(existingImageUrl);
    }
    updateGeometryHint();
    if (pending) {
      var stale = pending;
      pending = null;
      stale.resolve(null);
    }
    var promise = new Promise(function (resolve) { pending = { resolve: resolve }; });
    if (!dialog.open) {
      if (typeof dialog.showModal === 'function') dialog.showModal();
      else dialog.setAttribute('open', '');
    }
    return promise;
  }

  function renderNoteBody(body, note) {
    body.replaceChildren();
    var paragraph = function (className, text) {
      var el = document.createElement('p');
      el.className = className;
      el.textContent = text;
      return el;
    };
    if (!note) {
      body.appendChild(paragraph('muted small', '还没有补录当时的答案。补充后才能标记“学习中”或“已掌握”。'));
      return;
    }
    if (note.recall_status === 'blank') body.appendChild(paragraph('muted small', '当时没有作答 / 空白。'));
    else if (note.recall_status === 'unsure') body.appendChild(paragraph('muted small', '回忆不太准确，以下内容仅供参考。'));
    if (note.student_answer) {
      var pre = document.createElement('pre');
      pre.className = 'wq-text';
      pre.textContent = note.student_answer;
      body.appendChild(pre);
    }
    if (note.answer_image_url) {
      var img = document.createElement('img');
      img.className = 'wq-my-answer-image';
      img.src = note.answer_image_url;
      img.alt = '我当时的答案照片';
      img.loading = 'lazy';
      body.appendChild(img);
    }
    if (note.error_reason) body.appendChild(paragraph('muted small', '错因：' + note.error_reason));
    if (!note.student_answer && !note.answer_image_url) body.appendChild(paragraph('muted small', '（没有填写文字或照片）'));
  }

  function noteFrom(element) {
    if (!element) return null;
    try { return JSON.parse(element.dataset.answerNote || 'null'); }
    catch (exception) { return null; }
  }

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    var recall = recallValue();
    var hasText = field('student_answer').value.trim() !== '';
    var hasFile = fileInput.files && fileInput.files[0];
    if (recall === 'remembered' && !hasText && !hasFile && !existingImageUrl) {
      setError('请填写当时的答案或上传照片；如果记不清，请选择“记得不太清楚”或“当时不会 / 空白”。');
      return;
    }
    setError('');
    submitBtn.disabled = true;
    submitBtn.textContent = '保存中…';
    fetch(form.action, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Accept': 'application/json', 'X-CSRF-Token': field('_csrf').value },
      body: new FormData(form)
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok || !body.ok) throw new Error(body.error || '保存失败，请稍后重试');
        return body;
      });
    }).then(function (body) {
      finish(body.note);
      close();
    }).catch(function (exception) {
      setError(exception.message || '保存失败，请稍后重试');
    }).finally(function () {
      submitBtn.disabled = false;
      submitBtn.textContent = '保存我的答案';
    });
  });

  form.querySelector('.wq-answer-close').addEventListener('click', function () { finish(null); close(); });
  form.querySelector('.wq-answer-cancel').addEventListener('click', function () { finish(null); close(); });
  dialog.addEventListener('cancel', function (event) {
    event.preventDefault();
    finish(null);
    close();
  });
  dialog.addEventListener('click', function (event) {
    if (event.target === dialog) { finish(null); close(); }
  });

  fileInput.addEventListener('change', function () {
    var file = fileInput.files && fileInput.files[0];
    if (!file || !file.type.startsWith('image/')) {
      if (existingImageUrl) showPreview(existingImageUrl);
      else preview.hidden = true;
      return;
    }
    var reader = new FileReader();
    reader.onload = function (loadEvent) { showPreview(loadEvent.target.result); };
    reader.readAsDataURL(file);
  });
  preview.querySelector('.wq-answer-preview-remove').addEventListener('click', function () {
    resetPreview();
  });
  field('figure_complexity').addEventListener('change', updateGeometryHint);

  window.WrongAnswerDialog = {
    open: open,
    close: close,
    render: renderNoteBody,
    noteFrom: noteFrom
  };
})();
