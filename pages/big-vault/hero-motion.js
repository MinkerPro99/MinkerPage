const background = document.querySelector('.site-backdrop');
const video = background?.querySelector('[data-background-video]');
const toggle = document.querySelector('[data-background-toggle]');
const motion = matchMedia('(prefers-reduced-motion: reduce)');
const connection = navigator.connection;

if (background && video && toggle) {
  let userPaused = false, hasPlayed = false, failed = false;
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
    if (!video.hasAttribute('src')) {
      video.muted = true;
      video.src = video.dataset.src;
    }
    video.play().catch(() => { /* keep the still if autoplay is unavailable */ });
  }

  video.addEventListener('playing', () => {
    if (!canPlay()) { video.pause(); return; }
    hasPlayed = true;
    background.setAttribute('data-playing', '');
    toggle.hidden = false;
  });
  video.addEventListener('error', () => { failed = true; update(); });
  toggle.addEventListener('click', () => { userPaused = !userPaused; update(); });
  motion.addEventListener('change', update);
  connection?.addEventListener('change', update);
  document.addEventListener('visibilitychange', update);
  update();
}
