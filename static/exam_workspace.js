/* 同源 PDF 连续预览、框选截图与题目图片附加；保存图片不刷新页面，保留录分和预览位置。 */
(function () {
  'use strict';

  function unit(value) { return Math.max(0, Math.min(1, value)); }
  function selectionRect(start, end) {
    var x1 = unit(start.x), y1 = unit(start.y), x2 = unit(end.x), y2 = unit(end.y);
    return { x: Math.min(x1, x2), y: Math.min(y1, y2), width: Math.abs(x2 - x1), height: Math.abs(y2 - y1) };
  }
  function cropBounds(rect, width, height) {
    if (!rect || ![rect.x, rect.y, rect.width, rect.height, width, height].every(Number.isFinite) ||
        rect.width <= 0 || rect.height <= 0 || width <= 0 || height <= 0) return null;
    var left = Math.floor(unit(rect.x) * width), top = Math.floor(unit(rect.y) * height);
    var right = Math.ceil(unit(rect.x + rect.width) * width), bottom = Math.ceil(unit(rect.y + rect.height) * height);
    return right > left && bottom > top ? { x: left, y: top, width: right - left, height: bottom - top } : null;
  }
  function visiblePageAt(pageTops, anchor, atBottom) {
    if (atBottom) return pageTops.length;
    var page = 1;
    pageTops.some(function (top, index) {
      if (top > anchor) return true;
      page = index + 1;
      return false;
    });
    return page;
  }
  // 几何计算可单独在 Node 中回归，不依赖浏览器或真实教学资料。
  if (typeof document === 'undefined' && typeof module !== 'undefined') {
    module.exports = { selectionRect: selectionRect, cropBounds: cropBounds, visiblePageAt: visiblePageAt };
    return;
  }

  function initialize() {
    var panel = document.getElementById('exam-preview');
    var csrf = document.querySelector('meta[name="csrf-token"]');
    if (!panel || !csrf) return;
    var sourceSelect = document.getElementById('exam-preview-source');
    var zoomSelect = document.getElementById('exam-preview-zoom');
    var pageInput = document.getElementById('exam-preview-page');
    var totalLabel = document.getElementById('exam-preview-total');
    var prevBtn = document.getElementById('exam-preview-prev');
    var nextBtn = document.getElementById('exam-preview-next');
    var closeBtn = document.getElementById('exam-preview-close');
    var scrollBox = document.getElementById('exam-preview-scroll');
    var pagesBox = document.getElementById('exam-preview-pages');
    var status = document.getElementById('exam-preview-status');
    var feedback = document.getElementById('exam-preview-feedback');
    var targetSelect = document.getElementById('exam-capture-target');
    var captureBar = document.getElementById('exam-capture-bar');
    var captureLabel = document.getElementById('exam-capture-label');
    var selectBtn = document.getElementById('exam-capture-select');
    var fullBtn = document.getElementById('exam-capture-full');
    var saveBtn = document.getElementById('exam-capture-save');
    var cancelBtn = document.getElementById('exam-capture-cancel');
    var resultBox = document.getElementById('exam-capture-result');
    var thumbnail = document.getElementById('exam-capture-thumbnail');
    var sizeLabel = document.getElementById('exam-capture-size');
    var slots = Array.from(document.querySelectorAll('.exam-image-upload'));
    var links = Array.from(document.querySelectorAll('[data-exam-preview]'));
    var wide = window.matchMedia('(min-width: 1600px)');
    var lastFocus = null;
    var state = { source: '', pages: 0, page: 1, generation: 0, figures: [], positions: {},
      observer: null, controller: null, target: null, selecting: false, selection: null, drag: null, canvas: null, saving: false };

    function fieldLabel(slot) { return slot.dataset.field === 'stem_image' ? '题干' : '答案'; }
    function targetLabel(slot) { return slot.dataset.questionLabel + ' · ' + fieldLabel(slot) + '图片'; }
    function message(text, error) { feedback.textContent = text; feedback.classList.toggle('is-error', !!error); }
    function sourceOption(key) { return Array.from(sourceSelect.options).find(function (option) { return option.value === key; }); }
    function updateLinks() {
      links.forEach(function (link) { link.setAttribute('aria-expanded', panel.open && link.dataset.examPreview === state.source ? 'true' : 'false'); });
    }
    function updatePager() {
      pageInput.disabled = !state.pages;
      pageInput.value = state.page;
      pageInput.max = state.pages || 1;
      totalLabel.textContent = state.pages || '—';
      prevBtn.disabled = !state.pages || state.page <= 1;
      nextBtn.disabled = !state.pages || state.page >= state.pages;
      var current = state.figures[state.page - 1];
      fullBtn.disabled = state.saving || !current || !current.image.naturalWidth;
    }
    function ensurePage(figure) {
      if (!figure || figure.image.dataset.requested === '1') return;
      figure.image.dataset.requested = '1';
      figure.image.src = figure.url;
    }
    function updateVisiblePage() {
      if (!panel.open || !state.pages) return;
      var anchor = scrollBox.getBoundingClientRect().top + Math.min(120, scrollBox.clientHeight / 3);
      // 横向 / 短页 PDF 到底时，末页可能无法顶到锚点；仍应显示末页并禁用「下一页」。
      var atBottom = scrollBox.scrollHeight > scrollBox.clientHeight + 2 &&
        scrollBox.scrollTop + scrollBox.clientHeight >= scrollBox.scrollHeight - 2;
      state.page = visiblePageAt(state.figures.map(function (figure) { return figure.node.getBoundingClientRect().top; }), anchor, atBottom);
      updatePager();
    }
    function goToPage(number) {
      if (!state.pages) return;
      var page = Math.max(1, Math.min(state.pages, Math.round(Number(number) || 1)));
      var figure = state.figures[page - 1];
      ensurePage(figure);
      var top = figure.node.getBoundingClientRect().top - scrollBox.getBoundingClientRect().top + scrollBox.scrollTop;
      scrollBox.scrollTo({ top: Math.max(0, top - 8), behavior: 'auto' });
      state.page = page;
      updatePager();
    }
    function clearSelection() {
      var drag = state.drag;
      state.drag = null;
      if (drag && drag.surface.hasPointerCapture(drag.pointerId)) drag.surface.releasePointerCapture(drag.pointerId);
      if (state.selection) state.selection.surface.querySelector('.exam-crop-selection').hidden = true;
      state.selection = null;
      state.canvas = null;
      saveBtn.disabled = true;
      resultBox.hidden = true;
      thumbnail.removeAttribute('src');
    }
    function setSelecting(selecting) {
      state.selecting = !!selecting && !!state.target;
      panel.classList.toggle('is-selecting', state.selecting);
      selectBtn.setAttribute('aria-pressed', state.selecting ? 'true' : 'false');
      selectBtn.textContent = state.selecting ? '暂停框选' : '开始框选';
    }
    function cancelCapture() {
      clearSelection();
      if (state.target) state.target.classList.remove('capture-target');
      state.target = null;
      setSelecting(false);
      targetSelect.value = '';
      captureBar.hidden = true;
    }
    function closePreview() {
      if (state.saving) return;
      cancelCapture();
      panel.close();
      document.body.classList.remove('exam-preview-open');
      updateLinks();
      if (lastFocus && lastFocus.isConnected) lastFocus.focus({ preventScroll: true });
    }

    function makePage(number, url, label, generation) {
      var node = document.createElement('figure');
      node.className = 'exam-preview-page';
      node.dataset.pageNumber = number;
      var caption = document.createElement('figcaption');
      caption.textContent = '第 ' + number + ' 页';
      var surface = document.createElement('div');
      surface.className = 'exam-preview-image';
      var image = document.createElement('img');
      image.alt = label + ' · 第 ' + number + ' 页';
      image.draggable = false;
      image.hidden = true;
      var selection = document.createElement('div');
      selection.className = 'exam-crop-selection';
      selection.hidden = true;
      var retry = document.createElement('button');
      retry.type = 'button';
      retry.className = 'ghost small exam-preview-retry';
      retry.textContent = '第 ' + number + ' 页加载失败，点击重试';
      retry.hidden = true;
      surface.append(image, selection, retry);
      node.append(caption, surface);
      var pageUrl = new URL(url, window.location.href);
      pageUrl.searchParams.set('page', number);
      var figure = { node: node, image: image, url: pageUrl.href };
      image.addEventListener('load', function () {
        if (generation !== state.generation) return;
        surface.style.aspectRatio = image.naturalWidth + ' / ' + image.naturalHeight;
        surface.dataset.loaded = '1';
        delete surface.dataset.error;
        image.hidden = false;
        retry.hidden = true;
        updateVisiblePage();
      });
      image.addEventListener('error', function () {
        if (generation !== state.generation) return;
        image.hidden = true;
        delete surface.dataset.loaded;
        surface.dataset.error = '1';
        retry.hidden = false;
        updatePager();
      });
      retry.addEventListener('click', function () {
        retry.hidden = true;
        delete surface.dataset.error;
        delete image.dataset.requested;
        image.removeAttribute('src');
        ensurePage(figure);
      });
      return figure;
    }
    async function loadSource(key) {
      var option = sourceOption(key);
      if (!option) return;
      sourceSelect.value = key;
      document.getElementById('exam-preview-title').textContent = option.textContent + ' · 预览';
      document.getElementById('exam-preview-external').href = option.dataset.url;
      if (state.source === key && state.pages) { updateLinks(); return; }
      if (state.source) state.positions[state.source] = state.page;
      clearSelection();
      if (state.observer) state.observer.disconnect();
      if (state.controller) state.controller.abort();
      state.controller = new AbortController();
      var generation = ++state.generation;
      state.source = key;
      state.pages = 0;
      state.page = 1;
      state.figures = [];
      pagesBox.replaceChildren();
      scrollBox.scrollTop = 0;
      status.hidden = false;
      status.textContent = '正在加载 ' + option.textContent + '…';
      updatePager();
      updateLinks();
      try {
        var metaUrl = new URL(option.dataset.url, window.location.href);
        metaUrl.searchParams.set('meta', '1');
        var response = await fetch(metaUrl.href, { credentials: 'same-origin', headers: { Accept: 'application/json' }, signal: state.controller.signal });
        if (!response.ok) throw new Error('附件无法读取，请检查文件或访问权限');
        var data = await response.json();
        if (generation !== state.generation) return;
        var total = Number(data.pages);
        if (!Number.isInteger(total) || total <= 0) throw new Error('PDF 暂时无法预览，可尝试新标签打开');
        state.pages = total;
        var fragment = document.createDocumentFragment();
        for (var number = 1; number <= total; number++) {
          var figure = makePage(number, option.dataset.url, option.textContent, generation);
          state.figures.push(figure);
          fragment.appendChild(figure.node);
        }
        pagesBox.appendChild(fragment);
        status.hidden = true;
        if ('IntersectionObserver' in window) {
          state.observer = new IntersectionObserver(function (entries) {
            entries.forEach(function (entry) {
              if (entry.isIntersecting) ensurePage(state.figures[Number(entry.target.dataset.pageNumber) - 1]);
            });
          }, { root: scrollBox, rootMargin: '600px 0px' });
          state.figures.forEach(function (figure) { state.observer.observe(figure.node); });
        } else {
          state.figures.forEach(function (figure) { figure.image.loading = 'lazy'; ensurePage(figure); });
        }
        goToPage(state.positions[key] || 1);
      } catch (error) {
        if (generation !== state.generation || error.name === 'AbortError') return;
        status.textContent = error.message || '预览失败，请尝试新标签打开';
      }
    }
    function openPreview(key) {
      if (!panel.open) {
        lastFocus = document.activeElement;
        document.body.classList.add('exam-preview-open');
        if (wide.matches) panel.show(); else panel.showModal();
      }
      return loadSource(key || sourceSelect.value);
    }
    function startCapture(slot, keepSource) {
      if (state.saving) return;
      if (slot.dataset.uploading === '1') {
        targetSelect.value = state.target ? String(slots.indexOf(state.target)) : '';
        message('该题图片正在附加，请稍候。');
        return;
      }
      cancelCapture();
      state.target = slot;
      slot.classList.add('capture-target');
      targetSelect.value = String(slots.indexOf(slot));
      captureLabel.textContent = '正在截图：' + targetLabel(slot);
      captureBar.hidden = false;
      // 触屏先定位，再显式开启框选，避免拖动翻页被截图手势抢走。
      setSelecting(!navigator.maxTouchPoints);
      var preferred = slot.dataset.field === 'answer_image' && sourceOption('answer') ? 'answer' : 'exam';
      var chosenSource = keepSource ? sourceSelect.value : sourceOption(preferred) ? preferred : sourceSelect.value;
      var figurePage = Number(slot.dataset.imagePage || 0);
      openPreview(chosenSource).then(function () {
        if (chosenSource === preferred && figurePage > 0 && figurePage <= state.pages) goToPage(figurePage);
      });
      message('定位后拖动框选，可重新框选；确认附加前不会保存截图。');
      scrollBox.focus({ preventScroll: true });
    }

    function showUploadedImage(slot, url, name) {
      var field = slot.dataset.field;
      if (slot.dataset.appendImages === '1') {
        // 系统题库支持一题多图：直接追加到表格行内图片区，而不是替换已有图片。
        var list = slot.parentElement.querySelector('[data-image-field="' + field + '"]');
        if (!list) {
          list = document.createElement('details');
          list.className = 'exam-image-details bank-table-image-details';
          list.dataset.imageField = field;
          list.open = true;
          var listSummary = document.createElement('summary');
          listSummary.className = 'small muted';
          listSummary.textContent = '🖼️ ' + fieldLabel(slot) + '图片';
          var listPreview = document.createElement('div');
          listPreview.className = 'exam-image-preview';
          list.append(listSummary, listPreview);
          slot.before(list);
        }
        var wrapper = document.createElement('div');
        wrapper.className = 'exam-image-wrapper';
        var link = document.createElement('a');
        link.href = url;
        link.target = '_blank';
        link.rel = 'noopener';
        var image = document.createElement('img');
        image.src = url;
        image.alt = fieldLabel(slot) + '图片';
        link.appendChild(image);
        wrapper.appendChild(link);
        if (slot.dataset.deleteUrl) {
          var remove = document.createElement('button');
          remove.type = 'button';
          remove.className = 'exam-image-del-btn';
          remove.textContent = '✕';
          remove.title = '删除这张图片';
          remove.setAttribute('aria-label', '删除图片');
          remove.dataset.bankImageDelete = '';
          remove.dataset.questionKey = slot.dataset.questionKey;
          remove.dataset.field = field;
          remove.dataset.path = name || url.split('/').pop();
          remove.dataset.deleteUrl = slot.dataset.deleteUrl;
          remove.dataset.label = fieldLabel(slot);
          wrapper.appendChild(remove);
        }
        list.querySelector('.exam-image-preview').appendChild(wrapper);
        list.open = true;
        slot.dataset.hasImage = '1';
        var uploadLink = slot.querySelector('.upload-link');
        if (uploadLink) uploadLink.textContent = '📷 替换' + fieldLabel(slot) + '图片';
        return;
      }
      var details = slot.parentElement.querySelector('[data-image-field="' + field + '"]');
      if (!details) {
        details = document.createElement('details');
        details.className = 'exam-image-details';
        details.dataset.imageField = field;
        var summary = document.createElement('summary');
        summary.className = 'small muted';
        summary.textContent = '🖼️ ' + fieldLabel(slot) + '图片';
        var preview = document.createElement('div');
        preview.className = 'exam-image-preview';
        var image = document.createElement('img');
        image.alt = fieldLabel(slot) + '图片';
        preview.appendChild(image);
        details.append(summary, preview);
        slot.before(details);
      }
      details.querySelector('img').src = url;
      details.querySelectorAll('[data-auto-image-badge]').forEach(function (badge) { badge.remove(); });
      details.querySelectorAll('img').forEach(function (image, index) { if (index) image.remove(); });
      slot.parentElement.querySelectorAll('[data-image-match-notice], [data-image-inherited="' + field + '"]').forEach(function (notice) { notice.remove(); });
      details.open = true;
      slot.dataset.hasImage = '1';
      slot.querySelector('.upload-link').textContent = '📷 替换' + fieldLabel(slot) + '图片';
      if (field === 'stem_image') {
        var confidence = slot.closest('tr').querySelector('[data-base-confidence]');
        if (confidence) {
          var value = Number(confidence.dataset.baseConfidence);
          confidence.querySelector('.conf-value').textContent = value + '%';
          confidence.classList.remove('conf-high', 'conf-medium', 'conf-low');
          confidence.classList.add(value >= 70 ? 'conf-high' : value >= 40 ? 'conf-medium' : 'conf-low');
          confidence.title = 'AI 信心：' + value + '%';
          var warning = confidence.querySelector('.conf-warning');
          if (warning) warning.remove();
        }
      }
    }
    function imageMessage(slot, text, error) {
      var label = slot.querySelector('[data-image-status]');
      label.textContent = text;
      label.classList.toggle('is-error', !!error);
    }
    document.addEventListener('exam:image-updates', function (event) {
      (event.detail || []).forEach(function (update) {
        var slot = slots.find(function (item) { return item.dataset.questionKey === update.key && item.dataset.field === update.field; });
        if (!slot || slot.dataset.uploading === '1' || slot.dataset.localOverride === '1') return;
        if (['low_confidence', 'uncertain', 'save_failed'].includes(update.status)) {
          imageMessage(slot, '配图待人工确认，现有图片保留，可使用动态截图补充', false);
          return;
        }
        if (!update.urls.length) {
          return;
        }
        if (update.source !== 'auto') return;
        var signature = JSON.stringify([update.urls, update.confidence]);
        if (slot.dataset.autoImageSignature === signature) return;
        showUploadedImage(slot, update.urls[0]);
        var details = slot.parentElement.querySelector('[data-image-field="' + update.field + '"]');
        var preview = details.querySelector('.exam-image-preview');
        update.urls.slice(1).forEach(function (url) {
          var image = document.createElement('img'); image.src = url; image.alt = fieldLabel(slot) + '图片'; preview.appendChild(image);
        });
        var badge = document.createElement('span');
        badge.dataset.autoImageBadge = '1';
        badge.textContent = ' · 自动匹配 ' + update.confidence + '%';
        details.querySelector('summary').appendChild(badge);
        slot.dataset.autoImageSignature = signature;
        slot.dataset.imagePage = update.page || 0;
        imageMessage(slot, '✓ 已自动附加，可手动替换或重新截图', false);
        if (update.field === 'stem_image') {
          slots.filter(function (child) {
            return child.dataset.field === 'stem_image' && child.closest('tr').dataset.parentRow === update.key && child.dataset.hasImage !== '1';
          }).forEach(function (child) {
            child.dataset.imagePage = update.page || 0;
            var confidence = child.closest('tr').querySelector('[data-base-confidence]');
            if (confidence) {
              var value = Number(confidence.dataset.baseConfidence);
              confidence.querySelector('.conf-value').textContent = value + '%';
              confidence.classList.remove('conf-high', 'conf-medium', 'conf-low');
              confidence.classList.add(value >= 70 ? 'conf-high' : value >= 40 ? 'conf-medium' : 'conf-low');
              var warning = confidence.querySelector('.conf-warning'); if (warning) warning.remove();
            }
            child.querySelector('.upload-link').textContent = '📷 单独上传题干图片';
            imageMessage(child, '使用母题配图；也可单独重新截图', false);
          });
        }
      });
    });
    // 系统题库编辑页与考试页共用本脚本；题库表单统一保存，因此截图/粘贴先累计到文件输入框。
    var deferred = new WeakMap();
    function deferredState(slot) {
      var state = deferred.get(slot);
      if (!state) { state = { files: [] }; deferred.set(slot, state); }
      return state;
    }
    function syncDeferredInput(slot, deferredFiles) {
      var input = slot.querySelector('input[type="file"]');
      if (!input) return;
      var transfer = new DataTransfer();
      deferredFiles.forEach(function (file) { transfer.items.add(file); });
      input.files = transfer.files;
    }
    function renderDeferred(slot, deferredFiles) {
      var box = slot.querySelector('[data-bank-image-pending]');
      if (!box) return;
      box.replaceChildren();
      deferredFiles.forEach(function (file, index) {
        var item = document.createElement('span');
        item.className = 'bank-image-pending-item';
        var image = document.createElement('img');
        image.alt = file.name;
        image.src = URL.createObjectURL(file);
        var remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'ghost small';
        remove.textContent = '移除';
        remove.addEventListener('click', function () {
          URL.revokeObjectURL(image.src);
          deferredFiles.splice(index, 1);
          syncDeferredInput(slot, deferredFiles);
          renderDeferred(slot, deferredFiles);
          imageMessage(slot, deferredFiles.length ? '待保存附图 ' + deferredFiles.length + ' 张' : '未添加新附图', false);
        });
        item.append(image, remove);
        box.appendChild(item);
      });
    }
    function deferAddFile(slot, file) {
      if (!file || !/\.(png|jpe?g|webp)$/i.test(file.name)) throw new Error('请使用 PNG / JPG / WebP 图片');
      var current = deferredState(slot);
      current.files.push(file);
      syncDeferredInput(slot, current.files);
      renderDeferred(slot, current.files);
      imageMessage(slot, '已加入，保存母题后写入题库（待提交 ' + current.files.length + ' 张）', false);
      if (state.target === slot && !state.saving) cancelCapture();
      return { ok: true, deferred: true };
    }
    async function uploadImage(slot, file) {
      if (slot.dataset.uploadMode === 'defer') return deferAddFile(slot, file);
      if (slot.dataset.uploading === '1') throw new Error('图片正在上传，请稍候');
      if (!file || !/\.(png|jpe?g|gif|webp)$/i.test(file.name)) throw new Error('请使用 PNG / JPG / GIF / WebP 图片');
      var input = slot.querySelector('input[type="file"]');
      var buttons = slot.querySelectorAll('button');
      slot.dataset.uploading = '1';
      slot.classList.add('is-uploading');
      slot.classList.remove('drag-over');
      slot.setAttribute('aria-busy', 'true');
      input.disabled = true;
      buttons.forEach(function (button) { button.disabled = true; });
      imageMessage(slot, '正在附加图片…');
      try {
        var form = new FormData();
        form.append('file', file);
        form.append('question_key', slot.dataset.questionKey);
        form.append('field', slot.dataset.field);
        // 系统题库直接写入题库，并带上当前编辑版本做乐观锁；考试页仍走原有接口。
        var versionBox = document.querySelector('[data-bank-paper-version]');
        if (versionBox && versionBox.dataset.bankPaperVersion) form.append('version', versionBox.dataset.bankPaperVersion);
        var uploadUrl = slot.dataset.uploadUrl || ('/exam/' + slot.dataset.examId + '/scope/upload-image');
        var response = await fetch(uploadUrl, {
          method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': csrf.content, Accept: 'application/json' }, body: form
        });
        var data = await response.json().catch(function () { return {}; });
        if (response.status === 413) throw new Error('图片过大，请压缩后重试');
        if (!response.ok || !data.ok || !data.url) throw new Error(data.error || '上传失败，请检查登录状态或网络后重试');
        if (versionBox && data.version) versionBox.dataset.bankPaperVersion = data.version;
        showUploadedImage(slot, data.url, data.name);
        document.dispatchEvent(new CustomEvent('exam:input-edited', {detail:{key:slot.dataset.questionKey, field:slot.dataset.field}}));
        slot.dataset.localOverride = '1';
        delete slot.dataset.autoImageSignature;
        imageMessage(slot, '✓ ' + fieldLabel(slot) + '图片已附加');
        if (state.target === slot && !state.saving) cancelCapture();
        return data;
      } catch (error) {
        imageMessage(slot, error.message, true);
        throw error;
      } finally {
        delete slot.dataset.uploading;
        slot.classList.remove('is-uploading');
        slot.removeAttribute('aria-busy');
        input.disabled = false;
        input.value = '';
        buttons.forEach(function (button) { button.disabled = button.hasAttribute('data-exam-capture') && !sourceSelect.options.length; });
      }
    }
    function attachFile(slot, file) {
      uploadImage(slot, file).catch(function (error) { imageMessage(slot, error.message, true); });
    }
    function pastedImage(items) {
      return Array.from(items || []).find(function (item) { return item.type.startsWith('image/'); });
    }
    slots.forEach(function (slot, index) {
      // 整卷页行内已有图片槽；编辑表单里的延迟上传槽不重复出现在截图目标下拉中。
      if (slot.dataset.captureHidden !== '1') {
        var option = document.createElement('option');
        option.value = index;
        option.textContent = targetLabel(slot);
        targetSelect.appendChild(option);
      }
      var input = slot.querySelector('input[type="file"]');
      var pasteBtn = slot.querySelector('.paste-btn');
      slot.setAttribute('tabindex', '0');
      slot.querySelector('.upload-link').addEventListener('click', function () { if (!input.disabled) input.click(); });
      var captureBtn = slot.querySelector('[data-exam-capture]');
      if (captureBtn) captureBtn.addEventListener('click', function () { startCapture(slot, false); });
      input.addEventListener('change', function () {
        if (!input.files.length) return;
        if (slot.dataset.uploadMode === 'defer') {
          var chosen = Array.from(input.files);
          input.value = '';
          chosen.forEach(function (file) { attachFile(slot, file); });
          return;
        }
        attachFile(slot, input.files[0]);
      });
      pasteBtn.addEventListener('click', async function () {
        if (!navigator.clipboard || !navigator.clipboard.read) {
          imageMessage(slot, '当前浏览器无法读取剪贴板，请在此处用 Ctrl+V / ⌘V 粘贴，或拖入图片', true);
          slot.focus();
          return;
        }
        pasteBtn.disabled = true;
        pasteBtn.textContent = '读取中…';
        try {
          var item = (await navigator.clipboard.read()).find(function (entry) { return entry.types.some(function (type) { return type.startsWith('image/'); }); });
          if (!item) throw new Error('剪贴板中没有图片，请先截图再粘贴');
          var type = item.types.find(function (mime) { return mime.startsWith('image/'); });
          var blob = await item.getType(type);
          var ext = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/webp': 'webp' }[type];
          if (!ext) throw new Error('请粘贴 PNG / JPG / GIF / WebP 图片');
          await uploadImage(slot, new File([blob], 'screenshot.' + ext, { type: type }));
        } catch (error) {
          imageMessage(slot, error.name === 'NotAllowedError' ? '请允许访问剪贴板，或在此处用 Ctrl+V / ⌘V 粘贴' : error.message, true);
        } finally {
          pasteBtn.disabled = false;
          pasteBtn.textContent = '📋 粘贴';
        }
      });
      slot.addEventListener('dragover', function (event) { event.preventDefault(); if (!input.disabled) slot.classList.add('drag-over'); });
      slot.addEventListener('dragleave', function () { slot.classList.remove('drag-over'); });
      slot.addEventListener('drop', function (event) {
        event.preventDefault();
        slot.classList.remove('drag-over');
        if (input.disabled) return;
        var item = pastedImage(event.dataTransfer.items);
        var file = event.dataTransfer.files[0] || (item && item.getAsFile());
        if (file) attachFile(slot, file); else imageMessage(slot, '请拖入图片文件', true);
      });
      slot.addEventListener('paste', function (event) {
        if (input.disabled) return;
        var item = pastedImage(event.clipboardData && event.clipboardData.items);
        if (item) { event.preventDefault(); attachFile(slot, item.getAsFile()); }
      });
    });
    targetSelect.disabled = !slots.length;
    links.forEach(function (link) {
      link.addEventListener('click', function (event) {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button) return;
        event.preventDefault();
        if (!state.saving) openPreview(link.dataset.examPreview);
      });
    });
    var openButton = document.getElementById('exam-capture-open');
    if (openButton) openButton.addEventListener('click', function () {
      openPreview(sourceSelect.value);
      message('请选择截图附加的题目及题干 / 答案。');
      targetSelect.focus();
    });
    targetSelect.addEventListener('change', function () {
      if (targetSelect.value === '') { cancelCapture(); return; }
      var slot = slots[Number(targetSelect.value)];
      startCapture(slot, true);
      if (wide.matches) slot.scrollIntoView({ block: 'center', behavior: 'auto' });
    });
    sourceSelect.addEventListener('change', function () { if (!state.saving) loadSource(sourceSelect.value); });
    zoomSelect.addEventListener('change', function () {
      pagesBox.style.width = Number(zoomSelect.value) * 100 + '%';
      goToPage(state.selection ? Number(state.selection.surface.closest('figure').dataset.pageNumber) : state.page);
    });
    prevBtn.addEventListener('click', function () { goToPage(state.page - 1); });
    nextBtn.addEventListener('click', function () { goToPage(state.page + 1); });
    pageInput.addEventListener('change', function () { goToPage(pageInput.value); });
    pageInput.addEventListener('keydown', function (event) { if (event.key === 'Enter') { event.preventDefault(); goToPage(pageInput.value); } });
    var scrollQueued = false;
    scrollBox.addEventListener('scroll', function () {
      if (scrollQueued) return;
      scrollQueued = true;
      requestAnimationFrame(function () { scrollQueued = false; updateVisiblePage(); });
    });

    function pointOnImage(event, image) {
      var bounds = image.getBoundingClientRect();
      return { x: unit((event.clientX - bounds.left) / bounds.width), y: unit((event.clientY - bounds.top) / bounds.height) };
    }
    function drawSelection() {
      var selection = state.selection, rect = selection.rect;
      var box = selection.surface.querySelector('.exam-crop-selection');
      box.hidden = false;
      box.style.left = rect.x * 100 + '%';
      box.style.top = rect.y * 100 + '%';
      box.style.width = rect.width * 100 + '%';
      box.style.height = rect.height * 100 + '%';
    }
    function prepareCrop() {
      var selection = state.selection;
      var image = selection.image;
      var bounds = cropBounds(selection.rect, image.naturalWidth, image.naturalHeight);
      if (!bounds || selection.rect.width * image.clientWidth < 4 || selection.rect.height * image.clientHeight < 4) {
        clearSelection();
        message('截图区域太小，请重新拖动框选。', true);
        return;
      }
      try {
        var canvas = document.createElement('canvas');
        var scale = Math.min(1, 4096 / Math.max(bounds.width, bounds.height), Math.sqrt(16000000 / (bounds.width * bounds.height)));
        canvas.width = Math.max(1, Math.round(bounds.width * scale));
        canvas.height = Math.max(1, Math.round(bounds.height * scale));
        canvas.getContext('2d').drawImage(image, bounds.x, bounds.y, bounds.width, bounds.height, 0, 0, canvas.width, canvas.height);
        state.canvas = canvas;
        thumbnail.src = canvas.toDataURL('image/png');
        sizeLabel.textContent = '第 ' + selection.surface.closest('figure').dataset.pageNumber + ' 页 · ' + canvas.width + ' × ' + canvas.height;
        resultBox.hidden = false;
        saveBtn.disabled = false;
        message('截图已预览；点击「确认附加」保存，或重新框选。');
      } catch (_) {
        clearSelection();
        message('截图失败，请重试，或使用图片上传 / 粘贴。', true);
      }
    }
    pagesBox.addEventListener('pointerdown', function (event) {
      if (!state.target || !state.selecting || state.saving || event.button !== 0 || event.isPrimary === false) return;
      var surface = event.target.closest('.exam-preview-image[data-loaded="1"]');
      if (!surface) return;
      var image = surface.querySelector('img');
      clearSelection();
      var start = pointOnImage(event, image);
      state.selection = { surface: surface, image: image, rect: selectionRect(start, start) };
      state.drag = { surface: surface, image: image, start: start, pointerId: event.pointerId };
      surface.setPointerCapture(event.pointerId);
      drawSelection();
      event.preventDefault();
    });
    pagesBox.addEventListener('pointermove', function (event) {
      if (!state.drag || state.drag.pointerId !== event.pointerId) return;
      state.selection.rect = selectionRect(state.drag.start, pointOnImage(event, state.drag.image));
      drawSelection();
      event.preventDefault();
    });
    pagesBox.addEventListener('pointerup', function (event) {
      var drag = state.drag;
      if (!drag || drag.pointerId !== event.pointerId) return;
      state.selection.rect = selectionRect(drag.start, pointOnImage(event, drag.image));
      state.drag = null;
      if (drag.surface.hasPointerCapture(event.pointerId)) drag.surface.releasePointerCapture(event.pointerId);
      drawSelection();
      prepareCrop();
    });
    pagesBox.addEventListener('pointercancel', function (event) {
      if (state.drag && state.drag.pointerId === event.pointerId) clearSelection();
    });
    pagesBox.addEventListener('lostpointercapture', function () { if (state.drag) clearSelection(); });
    selectBtn.addEventListener('click', function () { if (!state.saving) setSelecting(!state.selecting); });
    fullBtn.addEventListener('click', function () {
      var figure = state.figures[state.page - 1];
      if (state.saving || !state.target || !figure || !figure.image.naturalWidth) return;
      clearSelection();
      state.selection = { surface: figure.image.parentElement, image: figure.image, rect: { x: 0, y: 0, width: 1, height: 1 } };
      drawSelection();
      prepareCrop();
    });
    cancelBtn.addEventListener('click', function () { if (!state.saving) { cancelCapture(); message('已取消截图，仍可继续预览附件。'); } });
    saveBtn.addEventListener('click', async function () {
      if (!state.canvas || !state.target || state.saving) return;
      var slot = state.target;
      var label = targetLabel(slot);
      state.saving = true;
      [saveBtn, selectBtn, fullBtn, cancelBtn, sourceSelect, targetSelect, closeBtn].forEach(function (button) { button.disabled = true; });
      saveBtn.textContent = '附加中…';
      try {
        var blob = await new Promise(function (resolve) { state.canvas.toBlob(resolve, 'image/png'); });
        if (!blob) throw new Error('截图生成失败，请重新框选');
        await uploadImage(slot, new File([blob], 'exam-screenshot.png', { type: 'image/png' }));
        cancelCapture();
        message(slot.dataset.uploadMode === 'defer'
          ? '✓ 已加入 ' + label + ' 的待保存附图，保存母题后写入题库。'
          : '✓ 已附加到 ' + label + '，可继续为其他题目截图。');
        state.saving = false;
        if (!wide.matches) closePreview();
      } catch (error) {
        message('附加失败：' + error.message + '；截图保留，可重试。', true);
      } finally {
        state.saving = false;
        [selectBtn, cancelBtn, sourceSelect, closeBtn].forEach(function (button) { button.disabled = false; });
        targetSelect.disabled = !slots.length;
        saveBtn.disabled = !state.canvas;
        saveBtn.textContent = '确认附加';
        updatePager();
      }
    });
    closeBtn.addEventListener('click', closePreview);
    panel.addEventListener('cancel', function (event) {
      event.preventDefault();
      if (state.saving) return;
      if (state.target) { cancelCapture(); message('已取消截图。'); } else closePreview();
    });
    document.addEventListener('keydown', function (event) {
      if (!panel.open || !wide.matches || event.defaultPrevented || event.target.closest('input, textarea, select, [contenteditable="true"]') ||
          Array.from(document.querySelectorAll('dialog[open]')).some(function (dialog) { return dialog !== panel; })) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        if (!state.saving) { if (state.target) cancelCapture(); else closePreview(); }
      }
      if (panel.contains(event.target) && !state.selecting && (event.key === 'ArrowLeft' || event.key === 'ArrowRight')) {
        event.preventDefault();
        goToPage(state.page + (event.key === 'ArrowLeft' ? -1 : 1));
      }
    });
    function changeLayout() {
      if (!panel.open) return;
      var page = state.page;
      panel.close();
      if (wide.matches) panel.show(); else panel.showModal();
      goToPage(page);
    }
    if (wide.addEventListener) wide.addEventListener('change', changeLayout); else wide.addListener(changeLayout);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initialize); else initialize();
})();
