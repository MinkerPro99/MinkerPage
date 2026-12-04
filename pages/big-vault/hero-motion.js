const hero = document.querySelector('.hero');
const layer = hero?.querySelector('[data-hero-motion]');
const video = hero?.querySelector('[data-hero-video]');
const toggle = hero?.querySelector('[data-hero-toggle]');
const preference = window.matchMedia('(prefers-reduced-motion: reduce)');
const connection = navigator.connection;

if (hero && layer && video && toggle) {
  let visible = !('IntersectionObserver' in window);
  let userPaused = false;
  let started = false;
  let failed = false;
  const allowed = () => !preference.matches && !connection?.saveData;
  const active = () => allowed() && visible && !document.hidden && !userPaused && !failed;

  function update() {
    toggle.hidden = !started || failed || !allowed();
    toggle.textContent = userPaused ? 'Video abspielen' : 'Video pausieren';
    if (!active()) {
      video.pause();
      if (userPaused || !allowed()) layer.removeAttribute('data-visible');
      return;
    }
    if (!video.getAttribute('src')) {
      video.muted = true;
      video.src = video.dataset.src;
    }
    video.play().catch(() => { /* keep the original still if playback is blocked */ });
  }

  video.addEventListener('playing', () => {
    if (!active()) { video.pause(); return; }
    started = true;
    layer.setAttribute('data-visible', '');
    toggle.hidden = false;
  });
  video.addEventListener('error', () => {
    failed = true;
    layer.removeAttribute('data-visible');
    update();
  });
  toggle.addEventListener('click', () => { userPaused = !userPaused; update(); });
  preference.addEventListener('change', update);
  connection?.addEventListener('change', update);
  document.addEventListener('visibilitychange', update);
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; update(); }, {threshold: .15}).observe(hero);
  } else update();
}
