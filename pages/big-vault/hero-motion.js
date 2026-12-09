const background = document.querySelector('.site-backdrop');
const video = background?.querySelector('[data-background-video]');
const toggle = document.querySelector('[data-background-toggle]');
const motion = matchMedia('(prefers-reduced-motion: reduce)');
const connection = navigator.connection;
const largeScreen = matchMedia('(min-width: 900px)');

if (background && video && toggle) {
  let userPaused = false, hasPlayed = false, failed = false;
  let ready = document.readyState === 'complete';
  const attempted = new Set();
  const sources = () => {
    const slowNetwork = /^(slow-2g|2g|3g)$/.test(connection?.effectiveType ?? '')
      || (connection?.downlink > 0 && connection.downlink < 1.5);
    const canUseHd = largeScreen.matches && !slowNetwork;
    const canUseFullHd = canUseHd && !(connection?.downlink > 0 && connection.downlink < 3)
      && video.canPlayType('video/webm; codecs="vp9"') !== '';
    return [
      canUseFullHd && video.dataset.srcFullHd,
      canUseHd && video.dataset.srcHd,
      video.dataset.src,
    ].filter(Boolean);
  };
  const allowed = () => !motion.matches && !connection?.saveData && !failed;
  const canPlay = () => allowed() && !document.hidden && !userPaused;

  function update() {
    const label = userPaused ? 'Hintergrundvideo abspielen' : 'Hintergrundvideo pausieren';
    toggle.hidden = !hasPlayed || !allowed();
    toggle.setAttribute('aria-label', label);
    toggle.title = label;
    toggle.toggleAttribute('data-paused', userPaused);
    if (!canPlay()) {
      video.pause();
      if (document.hidden || userPaused || !allowed()) background.removeAttribute('data-playing');
      return;
    }
    if (!ready) return;
    if (!video.hasAttribute('src')) {
      video.muted = true;
      const next = sources().find((url) => !attempted.has(url));
      if (!next) { failed = true; return; }
      attempted.add(next);
      video.src = next;
    }
    video.play().catch(() => { /* keep the still if autoplay is unavailable */ });
  }

  video.addEventListener('playing', () => {
    if (!canPlay()) { video.pause(); return; }
    hasPlayed = true;
    background.setAttribute('data-playing', '');
    toggle.hidden = false;
  });
  video.addEventListener('error', () => {
    background.removeAttribute('data-playing');
    if (!video.hasAttribute('src')) return;
    if (!sources().some((url) => !attempted.has(url))) {
      failed = true;
    } else {
      video.removeAttribute('src');
    }
    update();
  });
  toggle.addEventListener('click', () => { userPaused = !userPaused; update(); });
  motion.addEventListener('change', update);
  connection?.addEventListener('change', update);
  document.addEventListener('visibilitychange', update);
  if (!ready) window.addEventListener('load', () => { ready = true; update(); }, {once: true});
  update();
}
