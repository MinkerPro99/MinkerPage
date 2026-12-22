const routesByButtonId = {
  calendarBtn: 'pages/studyCallendar.html',
  studyTrainerBtn: 'pages/studyTrainer.html',
  smartHomeBtn: 'pages/SmartHome.html',
  vocabularyBtn: 'pages/Vocabulary.html'
};

const swissVaultRoute = '/swissvault';

const routesByAccessKey = {
  IWannaStudy: 'pages/studyCallendar.html',
  StudyTrainer: 'pages/studyTrainer.html',
  SmartHome: 'pages/SmartHome.html',
  movies: 'pages/Movies.html',
  business: '/business',
  Voc: 'pages/Vocabulary.html',
  JÄNNER: 'pages/jan_18_gta6_premiere.html'
};

// Hides the PWA install action when the site already runs as an installed app.
function checkPwaStatus() {
  const isStandalone = typeof isRunningAsInstalledPwa === 'function'
    ? isRunningAsInstalledPwa()
    : window.matchMedia('(display-mode: standalone)').matches
      || window.navigator.standalone === true
      || document.referrer.includes('android-app://');

  if (isStandalone) {
    document.getElementById('install_button')?.setAttribute('hidden', '');
  }
}

// Navigates to the page associated with the entered access key.
function connectWithAccessKey() {
  const key = document.getElementById('connectString')?.value.trim() || '';
  const teamKey = key.toUpperCase();
  const route = ['CHVLT', 'BVLT', 'CVLT'].includes(teamKey)
    ? swissVaultRoute
    : ['movies', 'business'].includes(key.toLowerCase()) ? routesByAccessKey[key.toLowerCase()]
    : Object.hasOwn(routesByAccessKey, key) ? routesByAccessKey[key] : null;

  if (route) {
    window.location.href = route;
    return;
  }

  const errorMessage = document.getElementById('invalidKeyMessage');
  if (errorMessage) errorMessage.hidden = false;
}

// Attaches launcher button routes and install-state listeners.
function initializeMainLauncher() {
  Object.entries(routesByButtonId).forEach(([buttonId, route]) => {
    document.getElementById(buttonId)?.addEventListener('click', () => {
      window.location.href = route;
    });
  });

  document.getElementById('connectBtn')?.addEventListener('click', connectWithAccessKey);
  document.getElementById('connectString')?.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.isComposing) connectWithAccessKey();
  });
  window.addEventListener('appinstalled', () => {
    document.getElementById('install_button')?.setAttribute('hidden', '');
  });
  checkPwaStatus();
}

document.addEventListener('DOMContentLoaded', initializeMainLauncher);
