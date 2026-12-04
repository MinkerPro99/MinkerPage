const background = document.querySelector('.site-backdrop');
const video = background?.querySelector('[data-background-video]');
const toggle = document.querySelector('[data-background-toggle]');
const motion = matchMedia('(prefers-reduced-motion: reduce)');
const connection = navigator.connection;
const largeScreen = matchMedia('(min-width: 900px)');

if (background && video && toggle) {
  let userPaused = false, hasPlayed = false, failed = false;
  let ready = document.readyState === 'complete';
  const source = () => {
    const slowNetwork = /^(slow-2g|2g|3g)$/.test(connection?.effectiveType ?? '')
      || (connection?.downlink > 0 && connection.downlink < 1.5);
    return largeScreen.matches && !slowNetwork && video.dataset.srcHd
      ? video.dataset.srcHd : video.dataset.src;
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
      video.src = source();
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
    if (video.getAttribute('src') === video.dataset.srcHd) {
      video.src = video.dataset.src;
    } else {
      failed = true;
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
