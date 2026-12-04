const hero = document.querySelector('.hero');
const layer = hero?.querySelector('[data-hero-motion]');
const video = hero?.querySelector('[data-hero-video]');
const toggle = hero?.querySelector('[data-hero-toggle]');
const clips = (video?.dataset.clips ?? '').split(/\s+/).filter(Boolean);
const preference = window.matchMedia('(prefers-reduced-motion: reduce)');
const connection = navigator.connection;

if (hero && layer && video && toggle && clips.length) {
  let visible = !('IntersectionObserver' in window);
  let userPaused = false;
  let started = false;
  let index = 0;
  let consecutiveFailures = 0;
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
    if (video.getAttribute('src') !== clips[index]) {
      video.muted = true;
      video.src = clips[index];
    }
    video.play().catch(() => { /* keep the original still if playback is blocked */ });
  }

  video.addEventListener('playing', () => {
    if (!active()) { video.pause(); return; }
    started = true;
    consecutiveFailures = 0;
    layer.setAttribute('data-visible', '');
    toggle.hidden = false;
  });
  function advance() {
    index = (index + 1) % clips.length;
    // Only load the next clip if the hero is eligible to play.
    update();
  }

  video.addEventListener('ended', advance);
  video.addEventListener('error', () => {
    layer.removeAttribute('data-visible');
    if (++consecutiveFailures >= clips.length) {
      failed = true;
      update();
    } else {
      advance();
    }
  });
  toggle.addEventListener('click', () => { userPaused = !userPaused; update(); });
  preference.addEventListener('change', update);
  connection?.addEventListener('change', update);
  document.addEventListener('visibilitychange', update);
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; update(); }, {threshold: .15}).observe(hero);
  } else update();
}
