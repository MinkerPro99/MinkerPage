const api = 'https://api.the-finals-leaderboard.com';
const club = 'cvlt';
export const refreshInterval = 60_000;
const clock = new Intl.DateTimeFormat('en-CH', {hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'});
const format = new Intl.NumberFormat('en-CH');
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

export async function fetchSeasonHigh(season, signal, fetcher = fetch) {
  const response = await fetcher('/api/swiss-vault/season-high?season=' + encodeURIComponent(season),
    {signal, cache: 'no-cache', credentials: 'omit'});
  if (!response.ok) throw new Error('Season high HTTP ' + response.status);
  const body = await response.json();
  if (body?.season !== season || !body.players || typeof body.players !== 'object' || Array.isArray(body.players))
    throw new Error('Season high payload invalid');
  return body.players;
}

function paint(card, season, row, empty, high = false) {
  const metric = seasonMetric(season);
  const final = high && row?.coverage === 'archive_final';
  const rank = high && !final ? row?.bestRank : row?.rank;
  card.querySelector('[data-league]').textContent = final ? row.league + ' · Final snapshot only' : row?.league || empty;
  card.querySelector('[data-rank]').textContent = Number.isInteger(rank) ? '#' + format.format(rank) : '–';
  const rankLabel = card.querySelector('[data-rank-label]');
  if (rankLabel) rankLabel.textContent = final ? 'Final Rank' : high ? 'Best Rank' : 'Rank';
  card.querySelector('[data-score-label]').textContent = final ? 'Final RS' : high ? 'Peak RS' : metric.label;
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
  const highToggle = document.getElementById('season-high');
  const peakControl = document.getElementById('peak-control');
  const peakNote = document.getElementById('peak-note');
  if (highToggle && peakControl) {
    highToggle.checked = false;
    peakControl.hidden = false;
  }
  const launcher = document.querySelector('[data-launcher]');
  if (launcher && document.documentElement.hasAttribute('data-minkerpage')) launcher.hidden = false;
  if (!allCards.length || !status || !button || !picker || !mode) return;

  let seasons = knownSeasons;
  let requested = new URLSearchParams(window.location.search).get('season');
  let season = seasons.includes(requested) ? requested : seasons[0];
  let active = null;
  let lastStarted = 0;
  let cached = new Map();
  let warm = false;

  function startChange() {
    active?.abort();
    active = null;
    cached = new Map();
    void refresh('change');
  }

  function renderOptions() {
    picker.replaceChildren(...seasons.map((id) => new Option(seasonLabel(id), id)));
    picker.value = season;
  }

  function selectSeason(next) {
    if (!seasons.includes(next) || next === season) return;
    season = next;
    startChange();
  }

  async function refresh(reason) {
    if (active) return;
    const current = season;
    const high = highToggle?.checked === true;
    if (peakNote) peakNote.hidden = !high;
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
    if (reason !== 'auto') status.textContent = label + (high ? ' · Fetching season highs…' : ' · Fetching ranks…');
    if (reason === 'change' || reason === 'initial') {
      for (const card of cards) paint(card, current, null, 'Loading…', high);
    }
    const timeout = window.setTimeout(() => controller.abort(), 9_000);
    // Let normal lineup visits contribute a server snapshot, without delaying live ranks.
    if (!high && current === seasons[0] && !warm) {
      warm = true;
      void fetchSeasonHigh(current, AbortSignal.timeout(9_000)).catch(() => {}).finally(() => { warm = false; });
    }
    const highs = high ? fetchSeasonHigh(current, controller.signal) : null;
    const results = await Promise.allSettled(cards.map((card) => {
      const name = card.dataset.player;
      return highs ? highs.then((rows) => Object.hasOwn(rows, name) ? rows[name] : null)
        : fetchPlayer(current, name, card.dataset.embarkId, controller.signal);
    }));
    window.clearTimeout(timeout);
    if (active !== controller || season !== current || high !== (highToggle?.checked === true)) return;

    let failed = 0, found = 0, stale = false;
    results.forEach((result, i) => {
      const card = cards[i];
      if (result.status === 'fulfilled') {
        cached.set(card, result.value);
        if (result.value && (!high || result.value.coverage !== 'archive_final')) found += 1;
        paint(card, current, result.value, high ? 'No recorded season high' : 'Not on the public leaderboard', high);
      } else {
        failed += 1;
        const previous = cached.get(card);
        if (previous) stale = true;
        paint(card, current, previous, high ? 'Could not load season high' : 'Could not load rank', high);
      }
    });
    status.textContent = failed
      ? label + ' · ' + (high ? 'Season highs unavailable' : failed === cards.length ? 'Leaderboard unavailable' : 'Some ranks are unavailable')
        + (stale ? ' · Showing last loaded results' : '')
      : label + ' · ' + found + '/' + cards.length + (high ? ' with observed highs' : ' on the leaderboard · Updated at ' + clock.format(new Date()));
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
  highToggle?.addEventListener('change', startChange);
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
