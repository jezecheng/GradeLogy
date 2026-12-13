(function () {
  'use strict';

  function focusRegion(region) {
    try {
      region.focus({ preventScroll: true });
    } catch (error) {
      region.focus();
    }
  }

  function initializeCard(card) {
    var front = card.querySelector('[data-wq-flip-front]');
    var back = card.querySelector('[data-wq-flip-back]');
    var openButton = card.querySelector('[data-wq-flip-open]');
    var closeButton = card.querySelector('[data-wq-flip-close]');

    if (!front || !back || !openButton || !closeButton || !back.id ||
        openButton.getAttribute('aria-controls') !== back.id || !back.hidden ||
        openButton.getAttribute('aria-expanded') !== 'false') {
      return;
    }

    openButton.addEventListener('click', function () {
      if (back.hidden) {
        front.hidden = true;
        back.hidden = false;
        card.classList.add('is-flipped');
        openButton.setAttribute('aria-expanded', 'true');
        focusRegion(back);
      }
    });

    closeButton.addEventListener('click', function () {
      if (!back.hidden) {
        back.hidden = true;
        front.hidden = false;
        card.classList.remove('is-flipped');
        openButton.setAttribute('aria-expanded', 'false');
        focusRegion(openButton);
      }
    });

    openButton.hidden = false;
  }

  function initialize() {
    document.querySelectorAll('[data-wq-flip-card]').forEach(initializeCard);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initialize, { once: true });
  } else {
    initialize();
  }
}());
