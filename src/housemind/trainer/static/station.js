// The page of the PC (HOUSE-151): what the trainer does and did, read again every few seconds.
'use strict';

const $ = (id) => document.getElementById(id);
const SYMBOLS = { EUR: '€', USD: '$', GBP: '£', JPY: '¥', INR: '₹', AUD: 'A$', CAD: 'C$' };
const NAMES = { consumption: 'Consumption', pv: 'Solar', heat_pump: 'Heat pump', non_controllable: 'Other consumption' };
const num = (v, digits = 0) => (v === null || v === undefined || Number.isNaN(v) ? '–' : Number(v).toFixed(digits));
// a small saving keeps its decimal: 3.5 %, not 3 %
const share = (v) => (v === null || v === undefined ? '–' : `${Math.abs(v) < 0.1 ? (100 * v).toFixed(1) : Math.round(100 * v)} %`);
const pct = (v) => (v === null || v === undefined ? '–' : `${Math.round(100 * v)} %`);
// the first letter in capitals, as everywhere in HouseMind (HOUSE-155)
const cap = (text) => (typeof text === 'string' && text ? text[0].toUpperCase() + text.slice(1) : text);
const gb = (bytes) => (bytes === null || bytes === undefined ? '–' : `${(bytes / 1024 ** 3).toFixed(1)} GB`);
let currency = 'EUR';
const money = (v) => (v === null || v === undefined ? '–' : `${v < 0 ? '−' : ''}${SYMBOLS[currency] || `${currency} `}${Math.abs(v).toFixed(0)}`);

function el(tag, attributes, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attributes || {})) {
    if (k === 'class') node.className = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) node.append(child.nodeType ? child : String(child));
  }
  return node;
}

function when(iso, withDay = true) {
  if (!iso) return '–';
  const date = new Date(iso);
  const hour = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  return withDay ? `${date.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })}, ${hour}` : hour;
}

function ago(iso) {
  if (!iso) return 'never';
  const minutes = Math.round((Date.now() - new Date(iso)) / 60000);
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h ago`;
  return `${Math.round(minutes / 1440)} days ago`;
}

const gain = (model, base) => (model && base ? 100 * (1 - model / base) : null);
// below 1 % the decimal stays: 0.4 % better, not 0 % (HOUSE-159)
const pctText = (v) => (Math.abs(v) < 1 ? Math.abs(v).toFixed(1) : String(Math.round(Math.abs(v))));
const gainText = (g) => (g === null ? '–' : el('span', { class: g >= 0 ? 'good' : 'worse' }, `${pctText(g)} % ${g >= 0 ? 'better' : 'worse'}`));

// whether the data of the home changed, from the drift report, in plain words (HOUSE-159)
function driftCell(r) {
  if (!r.drift) return '–';
  const v = r.drift_verdict;
  const words = !v ? null : v.changed
    ? el('span', { class: 'worse' }, `Data changed: ${Math.round(100 * v.share)} % of the inputs, against ${v.against}`)
    : el('span', { class: 'good' }, `No meaningful change against ${v.against}`);
  return [words, words ? ' · ' : null, el('a', { href: `reports/${r.drift}`, target: '_blank', rel: 'noopener' }, 'Evidently')].filter(Boolean);
}

// --- now ------------------------------------------------------------------------------------------------------------
const IDLE = ['Waiting for the night', 'Done for now', 'Not paired', 'Waiting for the home server to take in the history'];
let pressedAt = 0;

function showNow(s) {
  const link = $('link');
  const contact = s.contact || {};
  const [text, kind] = !s.paired ? ['Not paired', 'bad']
    : contact.ok === false ? ['Home server not answering', 'bad']
      : contact.ok ? ['Connected to the home server', 'ok'] : ['Connecting…', 'waiting'];
  link.textContent = text;
  link.className = `state ${kind}`;
  link.title = s.server ? `Home server: ${s.server}` : '';
  $('problem').hidden = !s.problem;
  $('problem').textContent = s.problem || '';
  // busy from the press until the trainer is back to waiting: no second press (HOUSE-155)
  const busy = !IDLE.includes(s.doing.what) || Date.now() - pressedAt < 10000;
  $('studyNow').disabled = !s.paired || busy;
  $('studyNow').classList.toggle('working', s.paired && busy);
  $('studyNow').textContent = s.paired && busy ? 'Studying…' : 'Study now';
  // while the blue banner says what runs, the box of the moment is not needed: it comes back when the work ends (HOUSE-162)
  $('now').hidden = isWorking(s);
  $('doing').textContent = s.doing.what;
  $('since').textContent = `since ${when(s.doing.since)}${s.next_night && s.doing.what === 'Waiting for the night' ? ` · next night of work ${when(s.next_night)}` : ''}`;
  const studied = (s.reports || []).length;
  $('tiles').replaceChildren(
    el('div', { class: 'tile' }, el('b', {}, cap(ago(contact.at))), el('span', {}, 'last answer of the home server')),
    el('div', { class: 'tile' }, el('b', {}, studied), el('span', {}, studied === 1 ? 'study made here' : 'studies made here')),
    el('div', { class: 'tile' }, el('b', {}, s.next_night ? when(s.next_night) : '–'),
      el('span', {}, s.doing.what === IDLE[3] ? 'next check of the history' : 'next night of work')));
}

// --- the work in progress, at the top of the page (HOUSE-162) ---------------------------------------------------------
const isWorking = (s) => Boolean(s.paired && (Date.now() - pressedAt < 10000
  || !(IDLE.includes((s.doing || {}).what) || (s.doing || {}).what === 'Starting')));

function showWorking(s) {
  const box = $('working');
  const d = s.doing || {};
  box.hidden = !isWorking(s);
  if (box.hidden) return;
  const what = !d.what || IDLE.includes(d.what) ? 'Asking the home server what to study' : d.what;
  const minutes = d.since ? Math.max(0, Math.round((Date.now() - new Date(d.since)) / 60000)) : null;
  let sub = `Started at ${when(d.since, false)}.`;
  if (d.step) sub = `Study ${d.step} of ${d.of}${d.reason ? ` · ${cap(d.reason)}` : ''} · started at ${when(d.since, false)}. The replay of the year comes after the studies.`;
  else if (what.startsWith('Playing')) {
    const b = d.battery ? `With a ${d.battery.capacity_kwh} kWh battery tried. ` : '';
    sub = `${b}Started at ${when(d.since, false)}${d.minutes ? `; the last one took about ${Math.round(d.minutes)} minutes` : ''}.`;
  }
  box.replaceChildren(el('span', { class: 'spin', 'aria-hidden': 'true' }),
    el('div', {}, el('b', {}, what), el('span', {}, sub)),
    minutes === null ? null : el('span', { class: 'state busy steps' }, `${minutes} min`));
}

// --- the imported history on its way (HOUSE-158) -----------------------------------------------------------------
let wasTakingIn = false;
function showHistory(summary) {
  const t = summary && summary.taking_in;
  const box = $('history');
  if (t) {
    wasTakingIn = true;
    box.hidden = false;
    box.replaceChildren(
      el('div', { class: 'card-head' },
        el('div', {}, el('h2', {}, 'The home server is taking in the imported history'),
          el('p', { class: 'hint' }, `Two weeks of history every five minutes: ${t.days_left} days still to go, about ${t.minutes_left} minutes.`)),
        el('span', { class: 'state busy' }, `${t.percent} %`)),
      el('div', { class: 'bar big-bar' }, el('i', { style: `width:${Math.max(3, t.percent)}%` })),
      el('p', { class: 'note' }, 'Wait for the bar to fill before pressing "Study now": the studies and the replay of the year need the whole history. '
        + 'This PC waits for it by itself too.'));
    return;
  }
  const waiting = summary && summary.studies && summary.studies.some((s) => s.status === 'due');
  box.hidden = !(wasTakingIn && waiting);
  if (!box.hidden) {
    box.replaceChildren(
      el('div', { class: 'card-head' }, el('h2', {}, 'The history is all in'), el('span', { class: 'state ok' }, '100 %')),
      el('div', { class: 'bar big-bar' }, el('i', { style: 'width:100%' })),
      el('p', { class: 'note' }, 'Now press "Study now": the studies run, then the replay of the year.'));
  }
}

// --- the one-year replay ----------------------------------------------------------------------------------------------
// the bill month by month; with a model of the home in use, a dotted line where it took over (HOUSE-168)
function months(list, since) {
  const width = 760, height = 200, left = 44, bottom = 24, top = 10;
  const max = Math.max(1, ...list.flatMap((m) => [m.with_eur, m.without_eur]));
  const slot = (width - left - 8) / Math.max(list.length, 1);
  const bar = Math.min(16, slot * 0.34);
  const y = (v) => top + (height - top - bottom) * (1 - Math.max(v, 0) / max);
  const ticks = [0, max / 2, max].map((v) => `<line class="grid-line" x1="${left}" x2="${width - 8}" y1="${y(v)}" y2="${y(v)}"/><text class="axis" x="${left - 6}" y="${y(v) + 4}" text-anchor="end">${Math.round(v)}</text>`).join('');
  const bars = list.map((m, i) => {
    const x = left + slot * i + slot / 2;
    const label = new Date(`${m.month}-15`).toLocaleDateString('en-GB', { month: 'short' });
    return `<rect x="${x - bar - 1}" y="${y(m.without_eur)}" width="${bar}" height="${height - bottom - y(m.without_eur)}" rx="3" fill="var(--muted-bar)"><title>${m.month} without: ${money(m.without_eur)}</title></rect>`
      + `<rect x="${x + 1}" y="${y(m.with_eur)}" width="${bar}" height="${height - bottom - y(m.with_eur)}" rx="3" fill="var(--accent)"><title>${m.month} with HouseMind: ${money(m.with_eur)}</title></rect>`
      + `<text class="axis" x="${x}" y="${height - 6}" text-anchor="middle">${label}</text>`;
  }).join('');
  const at = since ? list.findIndex((m) => m.month >= since.slice(0, 7)) : -1;
  const split = at > 0 ? left + slot * at : null;
  const line = split === null ? '' : `<line class="takeover" x1="${split}" x2="${split}" y1="${top - 6}" y2="${height - bottom}"/>`
    + `<text class="axis" x="${split - 6}" y="${top + 4}" text-anchor="end">default settings</text>`
    + `<text class="axis" x="${split + 6}" y="${top + 4}">model of this home</text>`;
  const box = el('div', { class: 'months' });
  box.innerHTML = `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Bill month by month, with and without HouseMind">${ticks}${bars}${line}</svg>`;
  return box;
}

// a battery tried in the replay only, asked on the control page (HOUSE-151)
function tried(r) {
  const b = r.tried_battery;
  if (!b) return null;
  return el('div', {},
    el('h3', {}, `With a ${b.capacity_kwh} kWh battery (${b.power_kw} kW), tried in the replay only`),
    el('div', { class: 'compare' },
      el('div', { class: 'tile' }, el('b', {}, money(b.with_eur)), el('span', {}, 'bill with the battery and HouseMind')),
      el('div', { class: 'tile' }, el('b', {}, share(1 - b.with_eur / b.without_battery_eur)), el('span', {}, 'saved against the home without a battery')),
      el('div', { class: 'tile' }, el('b', {}, share(b.saving_share)), el('span', {}, 'saved against the same battery on its own'))));
}

function showReplay(replay, serverReplay) {
  const r = replay || serverReplay;
  const state = $('replayState');
  if (!r) {
    state.textContent = 'Not made yet';
    state.className = 'state waiting';
    $('replay').replaceChildren(el('p', { class: 'empty' },
      'Made once, after the first studies, when the home has at least six weeks of history and most of its hours. It takes a few minutes on this PC.'));
    return;
  }
  currency = r.currency || 'EUR';
  const c = r.conservative, p = r.perfect;
  state.textContent = `${r.days} days played${r.weather === false ? ', without weather' : ''}`;
  state.className = 'state ok';
  $('replay').replaceChildren(...[  // nothing for the parts a replay does not have: no "null" on the page
    el('div', { class: 'saving' },
      el('div', {},
        el('p', { class: 'label' }, 'Saved on the bill'),
        el('p', { class: 'big' }, share(c.saving_share)),
        el('p', { class: 'sub' }, `${money(c.saving_eur)} from ${when(r.from, true).split(',')[0]} to ${when(r.to, true).split(',')[0]}`)),
      el('div', { class: 'compare' },
        el('div', { class: 'tile' }, el('b', {}, money(c.without_eur)), el('span', {}, 'bill as it went')),
        el('div', { class: 'tile' }, el('b', {}, money(c.with_eur)), el('span', {}, 'bill with HouseMind')),
        el('div', { class: 'tile' }, el('b', {}, p ? share(p.saving_share) : '–'), el('span', {}, 'with perfect forecasts: the most possible')),
        el('div', { class: 'tile' }, el('b', {}, `${num(c.import_without_kwh)} → ${num(c.import_kwh)} kWh`), el('span', {}, 'energy taken from the grid')),
        el('div', { class: 'tile' }, el('b', {}, `${pct(c.solar_used_without_share)} → ${pct(c.solar_used_share)}`), el('span', {}, 'solar energy used at home')),
        el('div', { class: 'tile' }, el('b', {}, c.moved), el('span', {}, 'cycles and charges moved')))),
    tried(r),
    months(c.months || [], r.home_model_since),
    el('div', { class: 'legend' }, el('span', {}, el('i', { style: 'background:var(--muted-bar)' }), 'Bill as it went'), el('span', {}, el('i', { style: 'background:var(--accent)' }), 'With HouseMind')),
    r.weather === false ? el('p', { class: 'note' }, 'Played without the weather, as set on the control page: the '
      + 'forecasts read only the calendar and the past days, so this saving is a lower bound.') : null,
    el('p', { class: 'note' }, (r.home_model_since
      ? `Played with the default settings of HouseMind, chosen on the development house, until ${when(r.home_model_since, true).split(',')[0]}, `
        + 'when the first model studied on this home entered service; the months after the dotted line are played with its settings, '
        + 'chosen only on the data before that day. '
      : 'Played with the default settings of HouseMind, chosen on the development house. A model studied on this home replaces them '
        + 'only after it forecasts better on the following week; from then on the months are played with its settings. ')
      + 'Each week a model is trained again only on the days before, with the weather as it was forecast, and the plan moves only '
      + 'the battery, the car and the cycles within their rules. The replay is made again every month.'),
    el('p', { class: 'note' }, 'A conservative estimate: presence, the night button and the annotations of the family are left out, '
      + 'and heat pump and water heater are not counted here.')].filter(Boolean));
}

// --- forecasts and studies --------------------------------------------------------------------------------------------
function showForecasts(summary) {
  if (!summary) { $('forecasts').replaceChildren(el('p', { class: 'empty' }, 'Waiting for the home server.')); return; }
  if (!summary.forecasts.length) { $('forecasts').replaceChildren(el('p', { class: 'empty' }, 'No forecast yet.')); return; }
  $('forecasts').replaceChildren(el('div', { class: 'table-wrap' }, el('table', {},
    el('tr', {}, ['Forecast', 'In use', 'Trained', 'Next training', 'Last week *'].map((h) => el('th', {}, h))),
    summary.forecasts.map((f) => el('tr', {},
      el('td', {}, NAMES[f.quantity] || f.quantity),
      el('td', {}, cap(f.in_use === 'baseline' ? 'base rule' : f.in_use),
        f.trial_until ? el('span', { class: 'trial' }, `Model of this PC on trial until ${when(f.trial_until)}`) : null),
      el('td', {}, f.trained_at ? cap(ago(f.trained_at)) : '–'),
      el('td', {}, f.next_training ? when(f.next_training) : '–'),
      el('td', {}, gainText(gain(f.pinball, f.baseline_pinball))))))));
}

const STATUS = { due: 'to do', done: 'done', dropped: 'dropped' };
function studyState(s) {
  if (s.status === 'due' && s.started_at && !s.finished_at) return ['studying', 'busy'];
  if (s.status === 'due' && s.skipped_at) return ['waiting for more data', 'waiting'];
  return [STATUS[s.status] || s.status, s.status === 'done' ? 'ok' : ''];
}

let whyWaiting = null;  // the reason of the last study that found too few data (HOUSE-158)

function showStudies(summary) {
  if (!summary) { $('studies').replaceChildren(el('p', { class: 'empty' }, 'Waiting for the home server.')); return; }
  if (!summary.studies.length) { $('studies').replaceChildren(el('p', { class: 'empty' }, 'No study asked yet.')); return; }
  // why a study waits, in plain words (HOUSE-157)
  const waiting = summary.studies.some((s) => s.status === 'due' && s.skipped_at)
    ? el('p', { class: 'note waiting-note' }, el('b', {}, 'Why "Waiting for more data": '),
      whyWaiting ? `${whyWaiting}. ` : 'a study needs the last weeks of the home. ',
      'The studies are tried again every night, or now with "Study now".')
    : null;
  $('studies').replaceChildren(...[waiting].filter(Boolean), el('div', { class: 'table-wrap' }, el('table', {},
    el('tr', {}, ['Study', 'Why', 'State', 'Asked'].map((h) => el('th', {}, h))),
    summary.studies.slice(0, 8).map((s) => {
      const [text, kind] = studyState(s);
      return el('tr', {},
        el('td', {}, `${NAMES[s.quantity] || s.quantity} ${s.horizon}`),
        el('td', {}, cap(s.reason)),
        el('td', {}, el('span', { class: `state ${kind}` }, cap(text))),
        el('td', {}, cap(ago(s.requested_at))));
    }))));
}

const reportName = (r) => cap(NAMES[r.name.split('-')[0]] ? `${NAMES[r.name.split('-')[0]]} ${r.name.split('-')[1]}` : r.name.replace('-', ' '));

function showReports(reports) {
  if (!reports.length) { $('reports').replaceChildren(el('p', { class: 'empty' }, 'No study made here yet.')); return; }
  $('reports').replaceChildren(el('div', { class: 'table-wrap' }, el('table', {},
    el('tr', {}, ['Study', 'Made', 'Against the base rule *', 'Band 10–90 % covers **', 'History used', 'Drift'].map((h) => el('th', {}, h))),
    reports.map((r) => el('tr', {},
      el('td', {}, reportName(r)),
      el('td', {}, when(r.at)),
      el('td', {}, gainText(gain(r.pinball, r.baseline_pinball))),
      el('td', {}, r.coverage === null || r.coverage === undefined ? '–' : `${Math.round(100 * r.coverage)} %`),
      el('td', {}, cap(r.window) || '–'),
      el('td', {}, ...[driftCell(r)].flat()))))));
}

function showLinks(s) {
  const latest = (s.reports || []).find((r) => r.drift);
  const tile = (href, name, text) => el('a', { class: 'link', href, target: '_blank', rel: 'noopener' },
    el('div', {}, el('b', {}, name), el('span', {}, text)), el('span', { class: 'go' }, 'Open ↗'));
  const items = [];
  if (s.links.grafana) items.push(tile(s.links.grafana, 'Grafana', 'The services of the home server over time: forecasts, plans, errors.'));
  if (s.links.prometheus) items.push(tile(s.links.prometheus, 'Prometheus', 'The raw metrics and the alerts.'));
  if (latest) items.push(tile(`reports/${latest.drift}`, 'Evidently', `How the data changed, last study (${latest.name.replace('-', ' ')}).`));
  if (!s.links.grafana) items.push(el('p', { class: 'empty' }, 'Grafana and Prometheus run here when the file of this PC is taken with "keep the history" ticked.'));
  $('links').replaceChildren(...items);
}

// the cores of the studies, chosen here; the next study uses them (HOUSE-162)
async function chooseCores(cores) {
  const response = await fetch('api/cores', { method: 'POST', headers: { 'X-HouseMind-Station': '1', 'Content-Type': 'application/json' },
    body: JSON.stringify({ cores }) });
  $('coresSaved').textContent = response.ok ? 'Saved: the next study uses them.' : 'Not saved.';
}

function showCores(r) {
  const box = $('cores');
  const most = r.cpu_available || r.cpus;
  if (!most || box.contains(document.activeElement)) return;  // the page reads again while a value is chosen
  const pick = el('select', { id: 'coresPick', 'aria-label': 'Cores for the studies', onchange: (e) => chooseCores(Number(e.target.value)) },
    Array.from({ length: most }, (_, k) => el('option', { value: k + 1, selected: k + 1 === r.cpu_limit }, k + 1)));
  const saved = $('coresSaved') ? $('coresSaved').textContent : '';
  box.replaceChildren(el('label', { for: 'coresPick' }, 'Cores for the studies'), pick, el('span', {}, `of the ${most} this PC gives Docker`),
    el('span', { class: 'hint', id: 'coresSaved' }, saved));
}

function showResources(r) {
  if (r.cpu_limit) {
    const fewer = r.cpu_available && r.cpus && r.cpu_available < r.cpus;
    $('limits').textContent = `What the trainer takes: ${r.cpu_limit} of the ${r.cpus} cores of this PC and at most 4 GB, so the PC stays usable.`
      + (fewer ? ` The file of this PC lets it use ${r.cpu_available}: to choose more, take the file again from the control page.` : '');
  }
  showCores(r);
  const meter = (name, used, total, text) => el('div', { class: 'meter' },
    el('div', {}, el('b', {}, name), el('span', {}, text)),
    el('div', { class: 'bar' }, el('i', { style: `width:${total ? Math.min(100, Math.round(100 * used / total)) : 0}%` })));
  $('resources').replaceChildren(
    meter('Cores', r.load || 0, r.cpu_limit || r.cpus || 1, `load ${num(r.load, 1)} of ${r.cpu_limit || r.cpus || '–'} cores`),
    meter('Memory', r.memory_used || 0, r.memory_limit || 0, r.memory_limit ? `${gb(r.memory_used)} of ${gb(r.memory_limit)}` : gb(r.memory_used)),
    meter('Disk', (r.disk_total || 0) - (r.disk_free || 0), r.disk_total || 0, `${gb(r.disk_free)} free`));
}

function showLog(lines) {
  $('log').replaceChildren(...lines.slice(-60).reverse().map((l) => el('li', { class: l.level },
    el('time', {}, when(l.at, false)), l.text)));
}

async function load() {
  try {
    const response = await fetch('api/state');
    const s = await response.json();
    whyWaiting = s.why_waiting ? s.why_waiting[0].toUpperCase() + s.why_waiting.slice(1) : null;
    showNow(s);
    showWorking(s);
    showHistory(s.summary);
    showReplay(s.replay, s.summary && s.summary.replay);
    showForecasts(s.summary);
    showStudies(s.summary);
    showReports(s.reports || []);
    showLinks(s);
    showResources(s.resources || {});
    showLog(s.log || []);
  } catch (e) {
    $('link').textContent = 'The trainer is not running';
    $('link').className = 'state bad';
  } finally {
    document.body.classList.remove('loading');
  }
}

$('studyNow').addEventListener('click', async () => {
  pressedAt = Date.now();
  // the request leaves first: nothing drawn on the page can keep it from the trainer
  // the header keeps other sites from pressing it (station.py)
  const sent = fetch('api/study-now', { method: 'POST', headers: { 'X-HouseMind-Station': '1' } });
  $('studyNow').disabled = true;
  $('studyNow').classList.add('working');
  $('studyNow').textContent = 'Studying…';
  showWorking({ paired: true, doing: {} });
  $('now').hidden = true;
  try {
    await sent;
  } finally {
    setTimeout(load, 1500);
  }
});

load();
setInterval(load, 5000);
