(function () {
  'use strict';

  var root = document.querySelector('.student-latex-compile');
  if (!root) return;

  var statusNode = root.querySelector('[data-status]');
  var compileButton = root.querySelector('[data-compile]');
  var cancelButton = root.querySelector('[data-cancel]');
  var reloadButton = root.querySelector('[data-reload]');
  var reloadMessage = root.querySelector('[data-reload-message]');
  var staleBadge = root.querySelector('[data-stale]');
  var diagnosticsNode = root.querySelector('[data-diagnostics]');
  var viewer = root.querySelector('[data-viewer]');
  var emptyViewer = root.querySelector('[data-empty]');
  var pageControls = root.querySelector('[data-page-controls]');
  var previousPageButton = root.querySelector('[data-page-previous]');
  var nextPageButton = root.querySelector('[data-page-next]');
  var pageIndicator = root.querySelector('[data-page-indicator]');
  var downloadLink = root.querySelector('[data-download]');
  var localInput = root.querySelector('[data-local-input]');
  var localSaveButton = root.querySelector('[data-local-save]');
  var localStatus = root.querySelector('[data-local-status]');
  var localList = root.querySelector('[data-local-list]');
  var revision = positiveInteger(root.dataset.revision);
  var currentJobId = null;
  var pollingTimer = null;
  var pollDelay = 1200;
  var busy = false;
  var hasPdf = false;
  var currentPdfRevision = 0;
  var activePdfDocument = null;
  var currentPageNumber = 0;
  var pageRendering = false;
  var operationToken = 0;
  var localFileNames = Object.create(null);
  var MAX_CANVAS_PIXELS = 8000000;
  var localFilesUrl = root.dataset.localFilesUrl || '';
  var jobsTemplate = root.dataset.jobUrlTemplate || '';

  function positiveInteger(value) {
    var parsed = Number(value);
    return Number.isInteger(parsed) && parsed > 0 ? parsed : 0;
  }

  function csrfToken() {
    var meta = document.querySelector('meta[name="csrf-token"]');
    return meta && meta.content ? meta.content : '';
  }

  function sameOriginUrl(value) {
    if (typeof value !== 'string' || !value) throw new Error('本站地址不可用');
    var url = new URL(value, window.location.href);
    if (url.origin !== window.location.origin) throw new Error('仅允许访问本站地址');
    return url.href;
  }

  function apiError(statusCode, errorCode) {
    if (statusCode === 401 || statusCode === 403) return '操作未获授权，请刷新页面后重试。';
    if (statusCode === 404) return '项目或编译任务不可用，请重新载入项目。';
    if (statusCode === 409) return '项目修订已冲突。请重新载入项目后再继续。';
    if (statusCode === 413) return '所选文件超过服务器允许的大小。';
    if (statusCode === 429) return '你的编译队列已满；请等待现有任务完成或取消后重试。';
    if (statusCode === 503 && errorCode === 'compile_queue_unavailable') {
      return '编译队列暂不可用；请管理员检查服务端任务队列和 worker。';
    }
    if (statusCode === 503 && errorCode === 'package_environment_unavailable') {
      return '编译 package 环境暂不可用；请管理员检查 TeX Live 版本索引、缓存目录权限和服务端日志。';
    }
    if (statusCode === 503) return '编译服务暂不可用；请管理员检查服务端日志后重试。';
    return '请求失败，请稍后重试。';
  }

  function request(url, options) {
    var settings = options || {};
    var method = settings.method || 'GET';
    var headers = { Accept: 'application/json' };
    var token;
    if (method !== 'GET') {
      token = csrfToken();
      if (!token) return Promise.reject(new Error('缺少安全令牌，无法执行此操作。'));
      headers['X-CSRF-Token'] = token;
      headers['Content-Type'] = 'application/json';
    }
    return fetch(sameOriginUrl(url), {
      method: method,
      credentials: 'same-origin',
      mode: 'same-origin',
      headers: headers,
      body: settings.body === undefined ? undefined : JSON.stringify(settings.body)
    }).then(function (response) {
      if (!response.ok) {
        return response.json().catch(function () { return {}; }).then(function (payload) {
          var errorCode = payload && typeof payload.error_code === 'string'
            ? payload.error_code : '';
          var safeMessage = response.status === 400 && payload &&
            typeof payload.error === 'string' && payload.error.length <= 240
            ? payload.error : apiError(response.status, errorCode);
          var error = new Error(safeMessage);
          error.status = response.status;
          error.code = errorCode;
          throw error;
        });
      }
      if (response.status === 204) return {};
      return response.json();
    });
  }

  function updateStatus(state, message) {
    root.dataset.state = state;
    statusNode.textContent = message;
  }

  function setStale(isStale) {
    if (hasPdf) staleBadge.hidden = !isStale;
  }

  function syncRevision() {
    var host = root.closest('.tex-workbench');
    var latest = (host ? positiveInteger(host.dataset.revision) : 0) ||
      positiveInteger(root.dataset.revision);
    if (latest) {
      revision = latest;
      setStale(hasPdf && currentPdfRevision !== revision);
    }
    root.dataset.revision = String(revision);
    return revision;
  }

  function updateRevisionFromResponse(payload, fallback) {
    var project = payload && payload.project;
    var next = positiveInteger(project && project.revision) ||
      positiveInteger(payload && payload.revision) || fallback;
    if (next) {
      revision = next;
      root.dataset.revision = String(revision);
      var host = root.closest('.tex-workbench');
      if (host) host.dataset.revision = String(revision);
      document.dispatchEvent(new CustomEvent('student-latex:revision-changed', {
        detail: { projectId: root.dataset.projectId, revision: revision }
      }));
    }
  }

  function showReloadRequired(message) {
    if (message) reloadMessage.textContent = message;
    reloadMessage.hidden = false;
    reloadButton.hidden = false;
    reloadButton.focus();
  }

  function projectHasUnsavedChanges() {
    var host = root.closest('.tex-workbench');
    return !!(host && host.classList.contains('has-unsaved-changes'));
  }

  function compileUrl() {
    return sameOriginUrl(root.dataset.compileUrl || '');
  }

  function jobUrl(jobId) {
    if (!jobsTemplate || !jobId) throw new Error('编译任务地址不可用');
    return sameOriginUrl(jobsTemplate.replace('{job_id}', encodeURIComponent(jobId)));
  }

  function parsePackages(value) {
    var names = value.split(',').map(function (name) { return name.trim(); }).filter(Boolean);
    var seen = Object.create(null);
    names.forEach(function (name) {
      if (!/^[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}$/.test(name)) {
        throw new Error('Package 名称格式无效，请检查输入。');
      }
      var key = name.toLowerCase();
      if (seen[key]) throw new Error('Package 名称不能重复。');
      seen[key] = true;
    });
    if (names.length > 100) throw new Error('最多可填写 100 个 package 名称。');
    return names;
  }

  function setBusy(value) {
    busy = value;
    compileButton.disabled = value;
    cancelButton.disabled = !value || !currentJobId;
    localSaveButton.disabled = value;
  }

  function extractJob(payload) {
    return payload && payload.job && typeof payload.job === 'object' ? payload.job : payload;
  }

  function findDiagnostics(summary) {
    if (typeof summary !== 'string') return [];
    var matches = [];
    var seen = Object.create(null);
    var pattern = /(?:^|[\s([{"'])(\.?\/?[A-Za-z0-9_.-]+\.(?:tex|sty|cls)):(\d+)(?::\d+)?/g;
    var match;
    while ((match = pattern.exec(summary)) !== null && matches.length < 30) {
      var file = match[1].replace(/^\.\//, '');
      var line = positiveInteger(match[2]);
      if (!line || !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.(?:tex|sty|cls)$/i.test(file)) continue;
      var key = file + ':' + line;
      if (seen[key]) continue;
      seen[key] = true;
      matches.push({ file: file, line: line });
    }
    return matches;
  }

  function showDiagnostics(summary) {
    diagnosticsNode.replaceChildren();
    var entries = findDiagnostics(summary).filter(function (entry) {
      return entry.file === 'exam.tex' || entry.file === 'solutions.tex' || localFileNames[entry.file];
    });
    diagnosticsNode.hidden = entries.length === 0;
    entries.forEach(function (entry) {
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'student-latex-compile__diagnostic';
      button.textContent = entry.file + ' · 第 ' + entry.line + ' 行';
      button.setAttribute('aria-label', '打开 ' + entry.file + ' 第 ' + entry.line + ' 行');
      button.addEventListener('click', function () {
        var tab = document.querySelector('[data-tab-file="' + entry.file + '"]');
        if (tab) tab.click();
        var fileButton = document.querySelector('[data-file="' + entry.file + '"]');
        if (fileButton) fileButton.click();
        navigateToSourceLine(entry.file, entry.line);
        document.dispatchEvent(new CustomEvent('student-latex:navigate-to-line', {
          bubbles: true,
          detail: { projectId: root.dataset.projectId, file: entry.file, line: entry.line }
        }));
      });
      diagnosticsNode.appendChild(button);
    });
  }

  function navigateToSourceLine(file, lineNumber) {
    var panel = document.querySelector('[data-editor-panel="' + file + '"]');
    var lines = panel ? panel.querySelectorAll('.cm-line') : [];
    var target = lines.length >= lineNumber ? lines[lineNumber - 1] : null;
    if (target) {
      target.setAttribute('tabindex', '-1');
      target.scrollIntoView({ block: 'center' });
      target.focus({ preventScroll: true });
      return;
    }
    var textarea = document.querySelector('[data-source-editor="' + file + '"]');
    if (!textarea || textarea.hidden) return;
    var content = textarea.value.split('\n');
    var offset = 0;
    for (var i = 0; i < Math.min(lineNumber - 1, content.length); i += 1) {
      offset += content[i].length + 1;
    }
    textarea.focus();
    textarea.setSelectionRange(offset, offset + (content[lineNumber - 1] || '').length);
  }

  function markJobStale(job, submittedRevision) {
    var jobRevision = positiveInteger(job.revision);
    return job.stale === true || revision !== submittedRevision ||
      (jobRevision > 0 && jobRevision !== revision);
  }

  function finishJob(job, submittedRevision) {
    var state = job.status;
    var stale = markJobStale(job, submittedRevision);
    currentJobId = null;
    if (pollingTimer) window.clearTimeout(pollingTimer);
    pollingTimer = null;
    setBusy(false);
    cancelButton.disabled = true;
    if (state === 'succeeded') {
      if (stale) {
        updateStatus('succeeded', '编译已完成，但源码已更新；该结果不是当前修订版本。');
        setStale(true);
      } else if (typeof job.pdf_url === 'string' && job.pdf_url) {
        updateStatus('succeeded', '编译完成，正在加载 PDF 预览…');
        loadPdf(job.pdf_url, submittedRevision).then(function () {
          if (!busy && revision === submittedRevision) {
            updateStatus('succeeded', '编译完成 · 修订 ' + submittedRevision);
          }
        }).catch(function () {
          updateStatus('succeeded', '编译完成，但 PDF 预览暂不可用；可尝试下载 PDF。');
          setStale(hasPdf);
        });
      } else {
        updateStatus('succeeded', '编译完成，但服务器未提供 PDF 地址。');
        setStale(hasPdf);
      }
      showDiagnostics('');
    } else if (state === 'failed') {
      updateStatus('failed', hasPdf
        ? '编译失败。可使用下方错误位置返回源文件检查；原有 PDF 已保留并标记为旧版。'
        : '编译失败。可使用下方错误位置返回源文件检查。');
      showDiagnostics(job.log_summary);
      setStale(hasPdf);
    } else if (state === 'cancelled') {
      updateStatus('cancelled', hasPdf
        ? '编译已取消。原有 PDF 已保留并标记为旧版。'
        : '编译已取消。');
      showDiagnostics('');
      setStale(hasPdf);
    } else {
      updateStatus('error', '编译任务结束时返回了无法识别的状态。');
      setStale(hasPdf);
    }
  }

  function displayJob(job, submittedRevision) {
    if (!job || typeof job !== 'object') throw new Error('编译任务响应无效。');
    var state = job.status;
    if (state === 'queued') {
      updateStatus('queued', '已排队，等待编译资源…');
    } else if (state === 'preparing') {
      updateStatus('preparing', '正在准备编译环境…');
    } else if (state === 'running') {
      updateStatus('running', '正在编译…');
    } else if (state === 'succeeded' || state === 'failed' || state === 'cancelled') {
      finishJob(job, submittedRevision);
      return true;
    } else {
      throw new Error('编译任务状态无效。');
    }
    cancelButton.disabled = !currentJobId;
    pollingTimer = window.setTimeout(function () { pollJob(submittedRevision); }, pollDelay);
    pollDelay = Math.min(Math.round(pollDelay * 1.35), 5000);
    return false;
  }

  function pollJob(submittedRevision) {
    if (!currentJobId) return;
    var id = currentJobId;
    request(jobUrl(id)).then(function (payload) {
      if (currentJobId !== id) return;
      var job = extractJob(payload);
      displayJob(job, submittedRevision);
    }).catch(function (error) {
      if (currentJobId !== id) return;
      currentJobId = null;
      setBusy(false);
      cancelButton.disabled = true;
      updateStatus('error', error.message || '无法查询编译状态。原有 PDF 仍可查看。');
      setStale(hasPdf);
    });
  }

  function startCompile() {
    if (busy) return;
    if (projectHasUnsavedChanges()) {
      updateStatus('error', '请先保存 TeX 源文件；未保存的更改不会发送到编译服务。');
      return;
    }
    var submittedRevision = syncRevision();
    if (!submittedRevision) {
      updateStatus('error', '项目修订号不可用，请重新载入项目。');
      return;
    }
    var version = root.querySelector('[data-texlive]').value.trim();
    var profile = root.querySelector('[data-profile]').value.trim();
    if (!/^20\d{2}$/.test(version) || !/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(profile)) {
      updateStatus('error', '请检查 TeX Live 版本与 package profile。');
      return;
    }
    var packages;
    try {
      packages = parsePackages(root.querySelector('[data-packages]').value);
    } catch (error) {
      updateStatus('error', error.message);
      return;
    }
    var requestBody = {
      revision: submittedRevision,
      engine: root.querySelector('[data-engine]').value,
      texlive_version: version,
      package_profile: profile,
      packages: packages
    };
    if (['xelatex', 'pdflatex', 'lualatex'].indexOf(requestBody.engine) === -1) {
      updateStatus('error', '请选择有效的 TeX 引擎。');
      return;
    }
    operationToken += 1;
    var thisOperation = operationToken;
    currentJobId = null;
    pollDelay = 1200;
    setBusy(true);
    cancelButton.disabled = true;
    showDiagnostics('');
    setStale(hasPdf);
    updateStatus('submitting', '正在提交编译请求…');
    request(compileUrl(), { method: 'POST', body: requestBody }).then(function (payload) {
      if (thisOperation !== operationToken) return;
      var job = extractJob(payload);
      currentJobId = (job && (job.id || job.job_id)) || payload.job_id || null;
      if (!currentJobId) throw new Error('服务器未返回编译任务编号。');
      cancelButton.disabled = false;
      displayJob(job, submittedRevision);
    }).catch(function (error) {
      if (thisOperation !== operationToken) return;
      setBusy(false);
      cancelButton.disabled = true;
      updateStatus('failed', error.message || '无法提交编译请求。');
      setStale(hasPdf);
      if (error.status === 409) showReloadRequired();
    });
  }

  function cancelCompile() {
    if (!currentJobId) return;
    var id = currentJobId;
    if (pollingTimer) window.clearTimeout(pollingTimer);
    pollingTimer = null;
    cancelButton.disabled = true;
    updateStatus('running', '正在请求取消…');
    request(jobUrl(id), { method: 'DELETE' }).then(function (payload) {
      if (currentJobId !== id) return;
      var job = extractJob(payload);
      if (job && job.status === 'cancelled') {
        finishJob(job, revision);
      } else {
        updateStatus('running', '已请求取消，正在确认任务状态…');
        pollingTimer = window.setTimeout(function () { pollJob(revision); }, 500);
      }
    }).catch(function (error) {
      if (currentJobId !== id) return;
      cancelButton.disabled = false;
      updateStatus('error', error.message || '取消请求失败，编译任务仍可能运行。');
      pollingTimer = window.setTimeout(function () { pollJob(revision); }, 1200);
    });
  }

  function normalizeLocalFileName(name) {
    if (typeof name !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.(?:sty|cls)$/i.test(name)) return '';
    return name;
  }

  function renderLocalFiles(payload) {
    localList.replaceChildren();
    localFileNames = Object.create(null);
    var values = payload && (payload.local_files || payload.files || payload.items);
    if (!Array.isArray(values) && values && typeof values === 'object') {
      values = Object.keys(values).map(function (key) {
        return typeof values[key] === 'object' ? values[key] : { file_name: key };
      });
    }
    if (!Array.isArray(values)) values = [];
    values.forEach(function (item) {
      var name = normalizeLocalFileName(typeof item === 'string' ? item :
        (item && (item.file_name || item.name || item.filename)));
      if (!name || localFileNames[name]) return;
      localFileNames[name] = true;
      var row = document.createElement('li');
      row.textContent = name;
      localList.appendChild(row);
    });
  }

  function loadLocalFiles() {
    if (!localFilesUrl) return;
    request(localFilesUrl).then(function (payload) {
      renderLocalFiles(payload);
    }).catch(function () {
      localStatus.textContent = '暂时无法读取本地 package 文件清单。';
    });
  }

  function saveLocalFile() {
    if (projectHasUnsavedChanges()) {
      localStatus.textContent = '请先保存 TeX 源码，再保存本地 package 文件。';
      return;
    }
    var file = localInput.files && localInput.files[0];
    if (!file) {
      localStatus.textContent = '请先选择 .sty 或 .cls 文件。';
      return;
    }
    var fileName = normalizeLocalFileName(file.name);
    if (!fileName) {
      localStatus.textContent = '文件名必须是安全的 .sty 或 .cls basename。';
      return;
    }
    var submittedRevision = syncRevision();
    if (!submittedRevision) {
      localStatus.textContent = '项目修订号不可用，请重新载入项目。';
      return;
    }
    localSaveButton.disabled = true;
    localStatus.textContent = '正在保存本地文件…';
    file.text().then(function (content) {
      var url = sameOriginUrl(localFilesUrl.replace(/\/$/, '') + '/' + encodeURIComponent(fileName));
      return request(url, {
        method: 'PUT',
        body: { content: content, expected_revision: submittedRevision }
      });
    }).then(function (payload) {
      updateRevisionFromResponse(payload, submittedRevision + 1);
      localStatus.textContent = '文件已保存；源码修订号已更新为 ' + revision + '。';
      setStale(hasPdf);
      localInput.value = '';
      showReloadRequired('本地文件已保存，源码修订号已更新；请重新载入项目以同步编辑器。');
    }).catch(function (error) {
      localStatus.textContent = error.message || '本地文件保存失败。';
      if (error.status === 409) showReloadRequired();
    }).finally(function () {
      localSaveButton.disabled = busy;
    });
  }

  function pdfJsModule() {
    return import(sameOriginUrl(root.dataset.pdfjsUrl || ''));
  }

  function renderPdfPage(pdf, token, pageNumber) {
    var width = Math.max(280, viewer.clientWidth - 64);
    return pdf.getPage(pageNumber).then(function (page) {
      if (token !== operationToken) throw new Error('Preview superseded');
      var initial = page.getViewport({ scale: 1 });
      var scale = Math.min(width / initial.width, 1.5);
      var viewport = page.getViewport({ scale: scale });
      var deviceScale = Math.min(
        window.devicePixelRatio || 1,
        2,
        Math.sqrt(MAX_CANVAS_PIXELS / (viewport.width * viewport.height))
      );
      var canvas = document.createElement('canvas');
      canvas.className = 'student-latex-compile__page';
      canvas.width = Math.max(1, Math.floor(viewport.width * deviceScale));
      canvas.height = Math.max(1, Math.floor(viewport.height * deviceScale));
      canvas.style.width = viewport.width + 'px';
      canvas.style.height = viewport.height + 'px';
      canvas.setAttribute('role', 'img');
      canvas.setAttribute('aria-label', 'PDF 第 ' + pageNumber + ' 页，共 ' + pdf.numPages + ' 页');
      return page.render({
        canvas: canvas,
        canvasContext: canvas.getContext('2d'),
        viewport: viewport,
        transform: deviceScale === 1 ? null : [deviceScale, 0, 0, deviceScale, 0, 0]
      }).promise.then(function () {
        if (token !== operationToken) {
          canvas.width = 0;
          canvas.height = 0;
          throw new Error('Preview superseded');
        }
        viewer.querySelectorAll('canvas').forEach(function (oldCanvas) {
          oldCanvas.width = 0;
          oldCanvas.height = 0;
        });
        viewer.replaceChildren(canvas);
        currentPageNumber = pageNumber;
        pageControls.hidden = false;
        pageIndicator.textContent = '第 ' + pageNumber + ' / ' + pdf.numPages + ' 页';
        if (activePdfDocument && activePdfDocument !== pdf) activePdfDocument.destroy();
        activePdfDocument = pdf;
        updatePageButtons();
      }).catch(function (error) {
        canvas.width = 0;
        canvas.height = 0;
        throw error;
      });
    });
  }

  function updatePageButtons() {
    if (!activePdfDocument) {
      previousPageButton.disabled = true;
      nextPageButton.disabled = true;
      return;
    }
    previousPageButton.disabled = pageRendering || currentPageNumber <= 1;
    nextPageButton.disabled = pageRendering || currentPageNumber >= activePdfDocument.numPages;
  }

  function navigateToPdfPage(pageNumber) {
    if (pageRendering || !activePdfDocument || pageNumber < 1 ||
        pageNumber > activePdfDocument.numPages || pageNumber === currentPageNumber) return;
    var token = ++operationToken;
    pageRendering = true;
    pageIndicator.textContent = '正在加载第 ' + pageNumber + ' 页…';
    updatePageButtons();
    renderPdfPage(activePdfDocument, token, pageNumber).catch(function () {
      if (token !== operationToken) return;
      pageIndicator.textContent = '无法显示第 ' + pageNumber + ' 页；仍保留当前页面。';
    }).finally(function () {
      pageRendering = false;
      updatePageButtons();
    });
  }

  function loadPdfPageOne(pdf, token) {
    return renderPdfPage(pdf, token, 1).then(function () {
      if (activePdfDocument && activePdfDocument !== pdf) activePdfDocument.destroy();
    });
  }

  function loadPdf(pdfUrl, pdfRevision) {
    var token = ++operationToken;
    var url;
    try {
      url = sameOriginUrl(pdfUrl);
    } catch (error) {
      return Promise.reject(error);
    }
    return Promise.all([
      fetch(url, { credentials: 'same-origin', mode: 'same-origin', headers: { Accept: 'application/pdf' } }).then(function (response) {
        if (!response.ok) throw new Error('PDF 下载失败。');
        return response.arrayBuffer();
      }),
      pdfJsModule()
    ]).then(function (results) {
      var pdfjs = results[1];
      pdfjs.GlobalWorkerOptions.workerSrc = sameOriginUrl(root.dataset.pdfjsWorkerUrl || '');
      var loadingTask = pdfjs.getDocument({
        data: new Uint8Array(results[0]),
        cMapUrl: sameOriginUrl(root.dataset.pdfjsCmapsUrl || ''),
        cMapPacked: true,
        standardFontDataUrl: sameOriginUrl(root.dataset.pdfjsFontsUrl || '')
      });
      return loadingTask.promise.then(function (pdf) {
        return loadPdfPageOne(pdf, token).then(function () { return pdf; });
      });
    }).then(function (pdf) {
      emptyViewer.hidden = true;
      hasPdf = true;
      currentPdfRevision = pdfRevision;
      downloadLink.href = url;
      downloadLink.download = 'student-project.pdf';
      downloadLink.hidden = false;
      setStale(revision !== pdfRevision);
      return pdf;
    });
  }

  compileButton.addEventListener('click', startCompile);
  cancelButton.addEventListener('click', cancelCompile);
  localSaveButton.addEventListener('click', saveLocalFile);
  previousPageButton.addEventListener('click', function () { navigateToPdfPage(currentPageNumber - 1); });
  nextPageButton.addEventListener('click', function () { navigateToPdfPage(currentPageNumber + 1); });
  viewer.addEventListener('keydown', function (event) {
    if (event.target !== viewer) return;
    if (event.key === 'ArrowLeft' || event.key === 'PageUp') {
      event.preventDefault();
      navigateToPdfPage(currentPageNumber - 1);
    } else if (event.key === 'ArrowRight' || event.key === 'PageDown') {
      event.preventDefault();
      navigateToPdfPage(currentPageNumber + 1);
    }
  });
  reloadButton.addEventListener('click', function () { window.location.reload(); });
  document.addEventListener('student-latex:revision-changed', function (event) {
    if (!event.detail || event.detail.projectId !== root.dataset.projectId) return;
    var latest = positiveInteger(event.detail.revision);
    if (latest) {
      var previous = revision;
      revision = latest;
      root.dataset.revision = String(latest);
      setStale(hasPdf && (latest !== previous || currentPdfRevision !== latest));
    }
  });

  var revisionHost = root.closest('.tex-workbench');
  if (revisionHost && window.MutationObserver) {
    new MutationObserver(function () {
      var latest = positiveInteger(revisionHost.dataset.revision);
      if (!latest || latest === revision) return;
      revision = latest;
      root.dataset.revision = String(latest);
      setStale(hasPdf && currentPdfRevision !== latest);
    }).observe(revisionHost, { attributes: true, attributeFilter: ['data-revision'] });
  }

  loadLocalFiles();
})();
