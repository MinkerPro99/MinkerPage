const api = 'https://api.the-finals-leaderboard.com';
const club = 'cvlt';
export const refreshInterval = 60_000;
const clock = new Intl.DateTimeFormat('de-CH', {hour: '2-digit', minute: '2-digit', second: '2-digit'});
const format = new Intl.NumberFormat('de-CH');
const normalize = (value) => String(value ?? '').trim().toLowerCase();
const toText = (value) => typeof value === 'number' && Number.isFinite(value) ? format.format(value) : '–';
const sortSeasons = (ids) => [...new Set(ids)].sort((a,b) => Number(b.slice(1)) - Number(a.slice(1)));
const firstSeason = 6;
const seasonNumber = (id) => Number(id.slice(1));
export const knownSeasons = sortSeasons(Array.from({length: 12 - firstSeason + 1}, (_,i) => 's' + (i + firstSeason)));
const seasonLabel = (id) => 'Season ' + id.slice(1);

// Sprite cells follow this order; artwork from the Enhanced THE FINALS Leaderboard.
const badgeOrder = ['bronze', 'silver', 'gold', 'platinum', 'diamond']
  .flatMap((tier) => [1, 2, 3, 4].map((division) => tier + '-' + division))
  .concat(['bronze', 'silver', 'gold', 'diamond', 'ruby']);

export function badgePosition(league) {
  const index = badgeOrder.indexOf(normalize(league).replace(/\s+/g, '-'));
  return index < 0 ? null : {x: (index % 5) * 25 + '%', y: Math.floor(index / 5) * 25 + '%'};
}
export function seasonMetric(season) {
  if (season === 's1') return {key: 'fame', label: 'Fame Points'};
  if (season === 's2') return {key: 'cashouts', label: 'Cashouts'};
  return {key: 'rankScore', label: 'Rank Score'};
}
export function seasonsFromSpec(spec) {
  return sortSeasons(Object.entries(spec?.paths ?? {}).flatMap(([path, endpoint]) => {
    const match = path.match(/^\/v1\/leaderboard\/(s[1-9]\d{0,2})\/\{platform\}$/);
    return match && seasonNumber(match[1]) >= firstSeason && endpoint?.get?.parameters?.some((p) => p.name === 'platform' && p.schema?.enum?.includes('crossplay'))
      ? [match[1]] : [];
  }));
}
export function pickPlayer(rows, name, fullId) {
  const normalizedName = normalize(name);
  if (fullId) return rows.find((row) => normalize(row.name) === normalize(fullId)) ?? null;
  const matches = rows.filter((row) => [String(row.name ?? '').split('#')[0], row.steamName, row.psnName, row.xboxName].some((value) => normalize(value) === normalizedName));
  const clubMatches = matches.filter((row) => normalize(row.clubTag) === club);
  if (clubMatches.length === 1) return clubMatches[0];
  return matches.length === 1 ? matches[0] : null;
}
export async function fetchPlayer(season, name, fullId, signal, fetcher = fetch) {
  if (!/^s[1-9]\d{0,2}$/.test(season)) throw new Error('Invalid season');
  const url = new URL(api + '/v1/leaderboard/' + season + '/crossplay');
  url.searchParams.set('name', fullId || name);
  const response = await fetcher(url, {signal, cache: 'no-cache', credentials: 'omit'});
  if (!response.ok) throw new Error('Leaderboard HTTP ' + response.status);
  const body = await response.json();
  if (!Array.isArray(body.data)) throw new Error('Leaderboard payload invalid');
  return pickPlayer(body.data, name, fullId);
}

function paint(card, season, row, empty) {
  const metric = seasonMetric(season);
  card.querySelector('[data-league]').textContent = row?.league || empty;
  card.querySelector('[data-rank]').textContent = Number.isInteger(row?.rank) ? '#' + format.format(row.rank) : '–';
  card.querySelector('[data-score-label]').textContent = metric.label;
  card.querySelector('[data-score]').textContent = toText(row?.[metric.key]);
  const badge = card.querySelector('[data-league-badge]');
  const position = badgePosition(row?.league);
  badge.hidden = !position;
  if (position) {
    badge.style.setProperty('--badge-x', position.x);
    badge.style.setProperty('--badge-y', position.y);
  }
}

function setup() {
  const grid = document.querySelector('.roster-grid');
  const allCards = [...(grid?.querySelectorAll('[data-player]') ?? [])];
  const status = document.getElementById('feed-status');
  const button = document.getElementById('refresh');
  const picker = document.getElementById('season');
  const mode = document.getElementById('rank-mode');
  const launcher = document.querySelector('[data-launcher]');
  if (launcher && document.documentElement.hasAttribute('data-minkerpage')) launcher.hidden = false;
  if (!allCards.length || !status || !button || !picker || !mode) return;

  let seasons = knownSeasons;
  let requested = new URLSearchParams(window.location.search).get('season');
  let season = seasons.includes(requested) ? requested : seasons[0];
  let active = null;
  let lastStarted = 0;
  let cached = new Map();

  function renderOptions() {
    picker.replaceChildren(...seasons.map((id) => new Option(seasonLabel(id), id)));
    picker.value = season;
  }

  function selectSeason(next) {
    if (!seasons.includes(next) || next === season) return;
    active?.abort();
    active = null;
    season = next;
    cached = new Map();
    void refresh('change');
  }

  async function refresh(reason) {
    if (active) return;
    const current = season;
    const number = seasonNumber(current);
    const cards = allCards.filter((card) => {
      const from = Number(card.dataset.rosterFrom ?? firstSeason);
      const through = Number(card.dataset.rosterThrough ?? Infinity);
      const inLineup = number >= from && number <= through;
      card.hidden = !inLineup;
      return inLineup;
    });
    grid.dataset.lineupSize = String(cards.length);
    const label = seasonLabel(current);
    const controller = new AbortController();
    active = controller;
    lastStarted = Date.now();
    button.disabled = true;
    mode.textContent = current === 's3' ? 'Ranked Terminal Attack · Crossplay'
      : /^s[12]$/.test(current) ? 'Ranked Tournament · Crossplay' : 'Ranked Cashout · Crossplay';
    if (reason !== 'auto') status.textContent = label + ' · Wird abgerufen …';
    if (reason === 'change' || reason === 'initial') {
      for (const card of cards) paint(card, current, null, 'Wird geladen …');
    }
    const timeout = window.setTimeout(() => controller.abort(), 9_000);
    const results = await Promise.allSettled(cards.map((card) =>
      fetchPlayer(current, card.dataset.player, card.dataset.embarkId, controller.signal)));
    window.clearTimeout(timeout);
    if (active !== controller || season !== current) return;

    let failed = 0, found = 0, stale = false;
    results.forEach((result, i) => {
      const card = cards[i];
      if (result.status === 'fulfilled') {
        cached.set(card, result.value);
        if (result.value) found += 1;
        paint(card, current, result.value, 'Nicht im öffentlichen Leaderboard');
      } else {
        failed += 1;
        const previous = cached.get(card);
        if (previous) stale = true;
        paint(card, current, previous, 'Abruf fehlgeschlagen');
      }
    });
    status.textContent = failed
      ? label + ' · ' + (failed === cards.length ? 'Leaderboard nicht erreichbar' : 'Einträge teilweise nicht erreichbar') + (stale ? ' · Letzte Werte angezeigt' : '')
      : label + ' · ' + found + '/' + cards.length + ' im Leaderboard · Abgerufen um ' + clock.format(new Date());
    active = null;
    button.disabled = false;
  }

  picker.addEventListener('change', () => {
    if (!seasons.includes(picker.value)) return;
    requested = picker.value;
    const url = new URL(window.location.href);
    url.searchParams.set('season', requested);
    window.history.replaceState(window.history.state, '', url);
    selectSeason(requested);
  });
  button.addEventListener('click', () => void refresh('manual'));
  window.setInterval(() => { if (!document.hidden) void refresh('auto'); }, refreshInterval);
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && Date.now() - lastStarted >= refreshInterval) void refresh('auto');
  });
  renderOptions();
  void refresh('initial');

  // A failed catalogue lookup keeps the verified seasons usable.
  void (async () => {
    try {
      const response = await fetch(api + '/openapi.json', {signal: AbortSignal.timeout(6_000), credentials: 'omit'});
      if (!response.ok) return;
      const discovered = seasonsFromSpec(await response.json());
      if (!discovered.length) return;
      seasons = sortSeasons([...knownSeasons, ...discovered]);
      selectSeason(seasons.includes(requested) ? requested : seasons[0]);
      renderOptions();
    } catch { /* use the built-in list */ }
  })();
}

if (typeof document !== 'undefined') setup();
