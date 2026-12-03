const endpoint = 'https://api.the-finals-leaderboard.com/v1/leaderboard';
export const season = 's12';
const title = 'Season 12';
const club = 'cvlt';
const interval = 10 * 60 * 1000;
const format = new Intl.NumberFormat('de-CH');
const clock = new Intl.DateTimeFormat('de-CH', {hour: '2-digit', minute: '2-digit'});
const normalize = (value) => String(value ?? '').trim().toLowerCase();
const toText = (value) => typeof value === 'number' && Number.isFinite(value) ? format.format(value) : '–';

export function pickPlayer(rows, name, fullId) {
  const normalizedName = normalize(name);
  if (fullId) {
    return rows.find((row) => normalize(row.name) === normalize(fullId)) ?? null;
  }
  const matches = rows.filter((row) => [String(row.name ?? '').split('#')[0], row.steamName, row.psnName, row.xboxName].some((value) => normalize(value) === normalizedName));
  const clubMatches = matches.filter((row) => normalize(row.clubTag) === club);
  if (clubMatches.length === 1) return clubMatches[0];
  return matches.length === 1 ? matches[0] : null;
}

export async function fetchPlayer(name, fullId, fetcher = fetch) {
  const url = new URL(endpoint + '/' + season + '/crossplay');
  url.searchParams.set('name', fullId || name);
  const response = await fetcher(url, {signal: AbortSignal.timeout(9000), credentials: 'omit'});
  if (!response.ok) throw new Error('Leaderboard HTTP ' + response.status);
  const body = await response.json();
  if (!Array.isArray(body.data)) throw new Error('Leaderboard payload invalid');
  return pickPlayer(body.data, name, fullId);
}

function paint(card, row, failed = false) {
  card.querySelector('[data-league]').textContent = failed ? 'Abruf fehlgeschlagen' : row ? (row.league || 'League nicht verfügbar') : 'Nicht im öffentlichen Leaderboard';
  card.querySelector('[data-rank]').textContent = Number.isInteger(row?.rank) ? '#' + format.format(row.rank) : '–';
  card.querySelector('[data-score]').textContent = toText(row?.rankScore);
}

function setup() {
  const cards = [...document.querySelectorAll('[data-player]')];
  const status = document.getElementById('feed-status');
  const button = document.getElementById('refresh');
  const launcher = document.querySelector('[data-launcher]');
  if (launcher && document.documentElement.hasAttribute('data-minkerpage')) launcher.hidden = false;
  if (!cards.length || !status || !button) return;
  let busy = false;

  async function refresh() {
    if (busy) return;
    busy = true;
    button.disabled = true;
    status.textContent = 'Leaderboard wird abgerufen …';
    const results = await Promise.allSettled(cards.map((card) => fetchPlayer(card.dataset.player, card.dataset.embarkId)));
    let failed = 0;
    let found = 0;
    results.forEach((result, index) => {
      if (result.status === 'rejected') failed += 1;
      else if (result.value) found += 1;
      paint(cards[index], result.status === 'fulfilled' ? result.value : null, result.status === 'rejected');
    });
    status.textContent = failed === cards.length
      ? title + ' · Leaderboard aktuell nicht erreichbar'
      : failed
        ? title + ' · Nicht alle Einträge konnten geprüft werden'
        : title + ' · ' + found + '/' + cards.length + ' im Leaderboard · Abgerufen um ' + clock.format(new Date());
    button.disabled = false;
    busy = false;
  }
  button.addEventListener('click', refresh);
  window.setInterval(() => { if (!document.hidden) refresh(); }, interval);
  void refresh();
}
if (typeof document !== 'undefined') setup();
