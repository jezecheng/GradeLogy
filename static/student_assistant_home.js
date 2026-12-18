// Student Dialog home viewport support and the legacy coursework deep link.
(function () {
  const home = document.querySelector('[data-student-assistant-home], [data-student-dialog-home]');
  if (!home) return;

  const assistant = document.getElementById('assistant');
  const body = document.body;
  const main = home.closest('main.container') || home;
  const overview = document.getElementById('student-homework');
  const dismiss = home.querySelector('[data-task-sentinel-dismiss]');
  const mobile = window.matchMedia ? window.matchMedia('(max-width: 767px)') : null;
  const viewport = window.visualViewport || null;
  let baselineLayoutHeight = Math.max(window.innerHeight || 0,
    document.documentElement && document.documentElement.clientHeight || 0);

  function isMobile() {
    return mobile ? mobile.matches : window.innerWidth <= 767;
  }

  function isTextEntry(element) {
    if (!element) return false;
    if (element.isContentEditable) return true;
    if (!/^(INPUT|TEXTAREA)$/.test(element.tagName)) return false;
    return !/^(button|checkbox|color|file|hidden|image|radio|range|reset|submit)$/i.test(element.type || 'text');
  }

  // 顶部通栏高度实测后再算可用高度：通栏换行或含刘海安全区时仍能保证输入区可见。
  function updateChromeTop() {
    const rect = main.getBoundingClientRect();
    const top = Math.round(rect.top + (window.pageYOffset || 0));
    if (top > 0) body.style.setProperty('--student-assistant-chrome-top', top + 'px');
  }

  function updateViewport() {
    updateChromeTop();
    if (!isMobile()) {
      body.classList.remove('student-assistant-focus');
      body.style.removeProperty('--student-assistant-viewport-height');
      return;
    }

    const active = document.activeElement;
    const layoutHeight = Math.max(window.innerHeight || 0,
      document.documentElement && document.documentElement.clientHeight || 0);
    const visibleHeight = viewport && Number.isFinite(viewport.height) && viewport.height > 0
      ? viewport.height : window.innerHeight;
    if (Number.isFinite(visibleHeight) && visibleHeight > 0) {
      body.style.setProperty('--student-assistant-viewport-height', Math.round(visibleHeight) + 'px');
    }

    // Keep the mobile bottom nav out of the way only while a soft keyboard is
    // actually covering the page. A focused button or a hardware keyboard does
    // not count as an open text-entry keyboard.
    const textEntryFocused = !!(assistant && active && assistant.contains(active) && isTextEntry(active));
    const viewportDelta = Math.max(0, baselineLayoutHeight - visibleHeight);
    const keyboardOpen = textEntryFocused && (!viewport
      || viewportDelta > Math.max(120, baselineLayoutHeight * 0.15));
    body.classList.toggle('student-assistant-focus', keyboardOpen);
    if (!textEntryFocused) baselineLayoutHeight = layoutHeight;
  }

  function expandHomeworkAnchor() {
    if (window.location.hash !== '#student-homework' || !overview) return;
    overview.open = true;
    window.requestAnimationFrame(function () {
      overview.scrollIntoView({block: 'start', behavior: 'auto'});
    });
  }

  if (dismiss) {
    dismiss.addEventListener('click', function () {
      const sentinel = home.querySelector('[data-task-sentinel]');
      if (sentinel) {
        sentinel.hidden = true;
        home.dataset.taskSentinelKind = 'none';
      }
    });
  }

  document.addEventListener('focusin', updateViewport);
  document.addEventListener('focusout', function () {
    // Let focus move from the textarea to the skill picker without briefly
    // restoring the mobile navigation underneath the keyboard.
    window.setTimeout(updateViewport, 0);
  });
  window.addEventListener('resize', updateViewport);
  window.addEventListener('orientationchange', function () {
    baselineLayoutHeight = Math.max(window.innerHeight || 0,
      document.documentElement && document.documentElement.clientHeight || 0);
    updateViewport();
  });
  window.addEventListener('hashchange', expandHomeworkAnchor);
  if (mobile && typeof mobile.addEventListener === 'function') {
    mobile.addEventListener('change', updateViewport);
  } else if (mobile && typeof mobile.addListener === 'function') {
    mobile.addListener(updateViewport);
  }
  if (viewport) {
    viewport.addEventListener('resize', updateViewport);
    viewport.addEventListener('scroll', updateViewport);
  }

  updateViewport();
  expandHomeworkAnchor();
})();
