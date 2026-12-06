// Keep the bundled portrait visible if the Steam lookup fails or is slow.
const portrait = document.querySelector("[data-steam-avatar]");
if (portrait) {
  const avatar = new Image();
  avatar.src = portrait.dataset.steamAvatar;
  avatar.decode().then(() => {
    portrait.src = avatar.src;
  }).catch(() => {});
}
