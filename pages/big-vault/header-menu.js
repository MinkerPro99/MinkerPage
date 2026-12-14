const menu = document.querySelector('[data-header-menu]');
const toggle = menu?.querySelector('summary');

if (menu && toggle) {
  document.addEventListener('pointerdown', (event) => {
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  });
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || !menu.open) return;
    menu.open = false;
    toggle.focus({preventScroll: true});
  });
  menu.querySelectorAll('a[href^="#"]').forEach((link) => link.addEventListener('click', () => {
    menu.open = false;
    toggle.focus({preventScroll: true});
  }));
}
