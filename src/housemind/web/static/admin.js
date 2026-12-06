// Control page for the administrators of Home Assistant (D-38, D-40).
'use strict';

const $ = (id) => document.getElementById(id);
const MODE_LABELS = { manual: 'manual', advice: 'advice', trial: 'trial', automatic: 'automatic', paused: 'paused' };
// what became of each command (HOUSE-120): read back from Home Assistant
const RESULT_LABELS = {
  pending: 'pending', sent: 'sent', failed: 'not sent', confirmed: 'confirmed', not_followed: 'not followed',
  overridden: 'changed by hand', refused: 'refused by the checks', replaced: 'replaced by a newer one',
};
const STATUS_LABELS = { ok: 'ok', error: 'error', starting: 'starting', stopping: 'stopping', unknown: 'not answering' };

async function api(method, path, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.body = JSON.stringify(body);
    options.headers['Content-Type'] = 'application/json';
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

function message(text, kind) {
  $('message').textContent = text || '';
  $('message').className = kind || '';
  $('message').hidden = !text;
}

function el(tag, attributes, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attributes || {})) {
    if (k === 'class') node.className = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v !== undefined && v !== null && v !== false) node.setAttribute(k, v);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined) node.append(child.nodeType ? child : String(child));
  }
  return node;
}

function table(head, rows) {
  if (!rows.length) return el('p', { class: 'hint' }, 'Nothing to show.');
  return el('table', {}, el('tr', {}, head.map((h) => el('th', {}, h))), rows.map((r) => el('tr', {}, r.map((c) => el('td', {}, c)))));
}

function failed(part) {
  return part && part.error ? el('p', { class: 'error' }, `Not available: ${part.error}`) : null;
}

const percent = (v) => (v === null || v === undefined ? '-' : `${Math.round(v * 100)} %`);
const number = (v, digits = 3) => (v === null || v === undefined ? '-' : Number(v).toFixed(digits));
const when = (text) => (text ? new Date(text).toLocaleString('en-GB') : '-');

async function act(promise, done) {
  try {
    await promise;
    if (done) message(done, 'ok');
    await load();
  } catch (e) {
    message(e.message, 'error');
  }
}

// what each part of HouseMind is doing, as it tells it with its health every minute (HOUSE-149)
const NOW_NAMES = { connector: 'Data', forecaster: 'Forecasts', planner: 'Plan', assistant: 'Assistant', web: 'Pages' };
function showNow(services, forecasts) {
  const rows = [];
  for (const name of ['connector', 'forecaster', 'planner']) {
    const s = services[name] || {};
    const text = s.status === 'error' ? `Not working: ${s.error || 'see the log of the add-on'}`
      : s.seconds_ago === null || s.seconds_ago === undefined ? 'Not answering yet: starting, or busy'
        : s.activity || 'Working';
    rows.push(el('li', { class: s.status === 'error' ? 'bad' : '' }, el('b', {}, `${NOW_NAMES[name]}: `), text));
  }
  // the PC, from the studies: at work on a study, or waiting for one
  const studies = forecasts && !forecasts.error ? forecasts.studies : null;
  if (studies && studies.pcs.length) {
    const busy = studies.studying.length;
    rows.push(el('li', {}, el('b', {}, 'PC: '), busy
      ? `studying ${studies.studying.map((s) => `${s.quantity} ${s.horizon}`).join(', ')} since ${when(studies.studying[0].started_at)}`
      : (studies.skipped || []).length ? 'waiting for more recent data, it tries again every night'
      : studies.due.length ? `a study is due (${studies.due[0].quantity}): the PC takes it when it starts or at 01:30` : 'paired, no study to run'));
  }
  $('now').replaceChildren(...rows);
}

function showServices(services) {
  $('services').replaceChildren(table(['Service', 'Status', 'Last signal', 'Error'],
    Object.entries(services).map(([name, s]) => [name, STATUS_LABELS[s.status] || s.status,
      s.seconds_ago === null ? '-' : `${s.seconds_ago} s ago`, s.error || ''])));
}

function showPlans(plans) {
  // D-70: how long the plans take on this server, and which devices the latest one moves
  if (!plans || !plans.count) { $('plan-solve').textContent = 'No plan in the last 24 hours.'; return; }
  const left = Object.entries(plans.left_alone).map(([d, why]) => `${d} (${why})`).join('; ');
  $('plan-solve').textContent = `Plans in the last 24 hours: ${plans.count}, solved in ${number(plans.median_s, 2)} s `
    + `(median), at worst ${number(plans.worst_s, 1)} s; the latest in ${number(plans.last_s, 2)} s`
    + `${plans.fallback ? `, safe plan: ${plans.reason}` : ''}. `
    + `In the plan: ${plans.in_plan.length ? plans.in_plan.join(', ') : 'the battery only'}.`
    + `${left ? ` On their own control: ${left}.` : ''}`
    + stateText(plans.state || {});
}

function stateText(state) {
  // HOUSE-108: whether the plan started from the battery's and the tank's measured state, and how old it was
  const parts = Object.entries(state).map(([device, s]) => `${device} ${s.source === 'measured' ? 'measured' : 'estimated'}`
    + `${s.age_s === null || s.age_s === undefined ? ' (no reading)' : ` (read ${Math.round(s.age_s / 60)} min ago)`}`);
  return parts.length ? ` Starting state: ${parts.join('; ')}.` : '';
}

function showDevices(modes) {
  if (failed(modes)) { $('devices').replaceChildren(failed(modes)); $('commands').replaceChildren(); return; }
  showPlans(modes.plans);
  $('devices').replaceChildren(table(['Device', 'Mode', 'Since', 'Change', 'For automatic'],
    modes.devices.map((d) => {
      const buttons = ['advice', 'manual', 'paused'].filter((m) => m !== d.mode).map((m) => el('button', {
        type: 'button', onclick: () => act(api('PUT', `api/modes/${d.device}`, { mode: m }), `${d.device}: ${MODE_LABELS[m]}`),
      }, MODE_LABELS[m]));
      if (d.mode === 'trial') {
        buttons.push(el('button', { type: 'button', class: 'primary', onclick: () => act(api('PUT', `api/modes/${d.device}`, { mode: 'automatic' }), `${d.device}: automatic`) }, 'Confirm automatic'));
      } else if (d.mode !== 'automatic') {
        buttons.push(el('button', { type: 'button', disabled: d.missing_for_automatic.length ? 'disabled' : null, onclick: () => act(api('PUT', `api/modes/${d.device}`, { mode: 'trial' }), `${d.device}: 24-hour trial started`) }, 'Start the trial'));
      }
      const trial = d.mode === 'trial'
        ? el('div', {}, el('small', {}, `Trial since ${when(d.trial_started_at)}. Commands it would have sent:`),
          el('ul', {}, d.trial.slice(-24).map((t) => el('li', {}, `${when(t.ts)}: ${t.action} ${number(t.value, 2)} kW`))))
        : null;
      return [d.device, MODE_LABELS[d.mode] || d.mode, when(d.since), el('div', { class: 'actions' }, buttons),
        el('div', {}, d.missing_for_automatic.length ? d.missing_for_automatic.join('; ') : 'ready', trial)];
    })));
  $('commands').replaceChildren(table(['Time', 'Device', 'Value', 'Plan', 'Reason', 'Outcome', 'Detail'],
    modes.commands.map((c) => [when(c.sent_at), c.device, number(c.value, 2), c.plan_id ?? '-', c.reason,
      RESULT_LABELS[c.result] || c.result, c.detail || ''])));
}

function showForecasts(status, trainer) {
  if (failed(status) && trainer && !trainer.set_up) {
    $('forecasts').replaceChildren(el('p', { class: 'hint' }, 'The forecasts start once the setup is saved.'));
    return;
  }
  if (failed(status)) { $('forecasts').replaceChildren(failed(status)); return; }
  const parts = status.quantities.map((q) => el('div', {},
    el('h3', {}, `${q.quantity}: ${q.in_use === status.baseline ? 'baseline rule' : `model ${q.in_use}`}`),
    el('p', { class: 'hint' }, q.champion ? `Latest model trained on ${when(q.champion.trained_at)}.` : 'No model trained yet.'),
    table(['Day', 'Source', 'Pinball', 'Median error', 'P10–P90 coverage'],
      q.evaluations.map((e) => [e.day.slice(0, 10), e.source, number(e.pinball), number(e.mae), percent(e.coverage)])),
    q.drift.length ? el('p', {}, `Drift (PSI) on ${when(q.drift[0].checked_at)}: ${q.drift.map((d) => `${d.feature} ${number(d.psi, 2)}`).join(', ')}`) : null));
  const pending = status.pending.map((p) => p.kind === 'change' ? askChange(p) : el('div', { class: 'card proposed' },
    el('p', {}, `Training of ${p.quantity} waiting since ${when(p.created_at)}: ${p.reason}`),
    el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'primary', onclick: () => act(api('POST', `api/training/${p.quantity}`, { approve: true }), 'Training approved') }, 'Approve'),
      el('button', { type: 'button', onclick: () => act(api('POST', `api/training/${p.quantity}`, { approve: false }), 'Training refused for 7 days') }, 'Refuse'))));
  $('forecasts').replaceChildren(...pending, ...parts);
}

function showQuestions(found) {
  // D-44: the consumption shows long blocks of a few kW; yes proposes the car in the setup
  const asked = ((found && found.questions) || []).filter((q) => q.kind === 'ev' && q.status === 'pending');
  $('questions').replaceChildren(...asked.map((q) => el('div', { class: 'card proposed' },
    el('p', {}, `In the last 30 days the consumption rose by about ${number(q.details.kw, 1)} kW for hours at a time on `
      + `${q.details.days} days: is an electric car charging at home?`),
    el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'primary', onclick: () => act(api('POST', 'api/questions/ev', { yes: true }), 'Car proposed in the setup: check it and save') }, 'Yes'),
      el('button', { type: 'button', onclick: () => act(api('POST', 'api/questions/ev', { yes: false }), 'All right: we will not ask again for three months') }, 'No')))));
}

function askChange(p) {
  // an undeclared change (D-61): yes becomes a dated change, no marks the days as exceptional
  const answer = (approve, done) => act(api('POST', `api/training/${p.quantity}`, { approve, kind: 'change', since: p.since }), done);
  return el('div', { class: 'card proposed' },
    el('p', {}, `The forecasts of ${p.quantity} miss more than usual: has something changed in the home since ${when(p.since)}?`),
    el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'primary', onclick: () => answer(true, 'Change in the home noted: starting again from the baseline rule') }, 'Yes, it changed'),
      el('button', { type: 'button', onclick: () => answer(false, 'Period marked as exceptional: it stays out of training') }, 'No, an exceptional period')));
}

// the code that pairs a PC of the home (D-54), kept until the page is reloaded so a refresh does not hide it
let pairing = null;
let trainerPort = 8765;  // of the trainer API, as the control page last told it

async function pairPc() {
  // one code at a time: a new one makes the file already taken useless (HOUSE-162)
  if (pairing && Date.now() < pairing.until
    && !confirm('A new code replaces the one inside the file you already took: that file will not pair any more. Make a new code?')) return;
  try {
    const found = await api('POST', 'api/trainer/pairing');
    pairing = { ...found, until: Date.now() + found.valid_minutes * 60000, since: new Date().toISOString() };
    // a name such as "homeassistant" is often not found inside Docker: an IP address of the home server instead,
    // Tailscale first, as Home Assistant tells them (HOUSE-157)
    if (!pcServer && !/^\[?[\d.:a-f]+\]?$/i.test(location.hostname)) {
      try {
        const { addresses } = await api('GET', 'api/trainer/addresses');
        if (addresses && addresses.length) pcServer = `http://${addresses[0]}:${trainerPort}`;
      } catch (e) { /* the address of the browser stays, with its warning */ }
    }
    follow();
    await load();
  } catch (e) {
    message(e.message, 'error');
  }
}

async function disconnectPc(name) {
  if (!confirm(`Disconnect ${name}? It stops studying for this home until it is paired again with a new file.`)) return;
  try {
    await api('POST', 'api/trainer/disconnect', { name });
    message(`${name} disconnected.`, 'ok');
    await load();
  } catch (e) {
    message(e.message, 'error');
  }
}

let keepHistory = false;
let pcServer = null;  // the address written in the file of the PC (HOUSE-149)

// the system of this browser, to name its starter first (HOUSE-151)
const SYSTEM = /Windows/i.test(navigator.userAgent) ? 'Windows' : /Mac/i.test(navigator.userAgent) ? 'Mac' : 'Linux';
const STARTER = { Windows: 'Start HouseMind (Windows).bat', Mac: 'Start HouseMind (Mac).command', Linux: 'start-housemind.sh' };

async function downloadPcFile(server) {
  // one zip for the PC, filled in by the web service (HOUSE-142, HOUSE-151): the file and a starter for each system
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Europe/Rome';
    const found = await api('POST', 'api/trainer/pc-file', { server, code: pairing.code, zone, history: keepHistory });
    const bytes = Uint8Array.from(atob(found.zip), (c) => c.charCodeAt(0));
    const link = el('a', { href: URL.createObjectURL(new Blob([bytes], { type: 'application/zip' })), download: 'HouseMind-PC.zip' });
    document.body.append(link);
    link.click();
    link.remove();
  } catch (e) {
    message(e.message, 'error');
  }
}

function pairingCard(trainer) {
  if (!pairing || Date.now() > pairing.until) return null;
  // the address the PC uses: a name such as "homeassistant" works in the browser but often not inside Docker, so an IP
  // address (of the home network or of Tailscale) is safer; it can be changed here before the file is made (HOUSE-149)
  pcServer = pcServer || `http://${location.hostname}:${trainer.port}`;
  const named = !/^\[?[\d.:a-f]+\]?$/i.test(new URL(pcServer).hostname);
  const command = 'docker compose -f housemind-pc.yaml up -d';
  const minutesLeft = Math.max(1, Math.round((pairing.until - Date.now()) / 60000));
  return el('div', { class: 'card pairing' },
    el('div', { class: 'pairing-head' },
      el('div', {}, el('p', { class: 'hint' }, 'Pairing code'), el('p', { class: 'code' }, pairing.code)),
      el('p', { class: 'hint' }, `Works once, for ${minutesLeft} more minutes. It is already inside the file below.`)),
    el('ol', { class: 'pc-steps' },
      el('li', {}, el('b', {}, 'Install Docker Desktop on the PC and open it. '),
        el('a', { href: 'https://www.docker.com/products/docker-desktop/', target: '_blank', rel: 'noopener' }, 'Docker Desktop ↗'),
        el('span', { class: 'hint' }, ' On Linux, Docker Engine with compose works too. Skip this if Docker is already there.')),
      el('li', {}, el('b', {}, 'Download the file for the PC and unzip it there. '),
        el('details', {}, el('summary', {}, 'Address of HouseMind for the PC: ', el('code', {}, pcServer)),
          el('label', {}, 'Change it only if the PC cannot reach this one',
            el('input', { value: pcServer, size: 34, onchange: (e) => { pcServer = e.target.value.trim(); showPcAddress(e.target); } })),
          named ? el('p', { class: 'hint warning' }, `"${new URL(pcServer).hostname}" is a name: inside Docker it may not be found. Better an IP address `
            + `of Home Assistant, of the home network or of Tailscale, for example http://100.x.y.z:${trainer.port}.`) : null),
        el('label', { class: 'inline' }, el('input', { type: 'checkbox', checked: keepHistory ? 'checked' : null, onchange: (e) => { keepHistory = e.target.checked; } }),
          'Also keep the history of the home on the PC (Grafana and Prometheus)'),
        el('div', { class: 'actions' }, el('button', { type: 'button', class: 'primary big', onclick: () => downloadPcFile(pcServer) }, 'Download the file for the PC'))),
      el('li', {}, el('b', {}, `Double click “${STARTER[SYSTEM]}” in the unzipped folder.`),
        el('span', { class: 'hint' }, SYSTEM === 'Mac' ? ' The first time macOS asks: right click on it, Open, then Open again.'
          : SYSTEM === 'Linux' ? ' If the file manager asks, choose "Run in terminal".' : ' If Windows warns about it, choose "More info" and "Run anyway".'),
        el('p', { class: 'hint' }, 'The page of the PC opens by itself on http://localhost:8770: there you see what it does, the studies, '
          + 'the year played again and the reports. The ticks below confirm it here too.'))),
    el('details', {}, el('summary', {}, 'Prefer the terminal?'),
      el('p', {}, 'In the unzipped folder:'),
      el('pre', {}, command),
      el('div', { class: 'actions' }, el('button', {
        type: 'button',
        onclick: async () => {
          try { await navigator.clipboard.writeText(command); message('Command copied', 'ok'); } catch (e) { message('Select the command and copy it', 'error'); }
        },
      }, 'Copy the command'))));
}

// who sees what (HOUSE-152): the people of Home Assistant, with the role Home Assistant gives them
function showPeople(found) {
  if (!found || found.error) { $('people').replaceChildren(el('p', { class: 'hint' }, 'Not available now.')); return; }
  $('people').replaceChildren(
    el('ul', { class: 'people' }, found.people.map((p) => el('li', {},
      el('span', { class: 'avatar', 'aria-hidden': 'true' }, (p.name || '?').slice(0, 1).toUpperCase()),
      el('span', {}, el('b', {}, p.name), el('br'), el('span', { class: 'hint' }, p.is_admin
        ? 'Administrator: the home today, the control page and the setup' : 'Family: the home today and the night button')),
      el('span', { class: `state ${p.is_admin ? 'ok' : ''}` }, p.is_admin ? 'Administrator' : 'Family')))),
    el('div', { class: 'actions' }, el('a', { class: 'pill', href: '/config/person', target: '_top' }, 'Manage people in Home Assistant ↗')));
}

// a battery tried in the one-year replay only (HOUSE-151): never planned, never commanded; a home with a battery of its
// own already has it in the replay (HOUSE-152)
let homeHasBattery = false;
function showTried(studies) {
  if (homeHasBattery) {
    $('tried').replaceChildren(el('p', { class: 'hint' }, 'The home has a battery: the year played again already plans it.'));
    return;
  }
  if (!studies || !studies.pcs.length) { $('tried').replaceChildren(); return; }
  if ($('tried').contains(document.activeElement)) return;  // the page reads again while a value is typed
  const tried = studies.tried_battery, replay = studies.replay;
  const kwh = el('input', { type: 'number', min: '1', max: '100', step: '0.5', value: tried ? tried.capacity_kwh : 10, size: 5 });
  const kw = el('input', { type: 'number', min: '0.5', max: '50', step: '0.5', value: tried ? tried.power_kw : 5, size: 5 });
  const send = async (body, done) => {
    try { await api('POST', 'api/replay/battery', body); message(done, 'ok'); await load(); } catch (e) { message(e.message, 'error'); }
  };
  const result = replay && replay.tried_battery;
  const symbol = replay ? ({ EUR: '€', USD: '$', GBP: '£' }[replay.currency] || `${replay.currency} `) : '';
  $('tried').replaceChildren(el('div', { class: 'card tried' },
    el('h3', {}, 'Try a battery in the replay'),
    el('p', { class: 'hint' }, 'The PC plays the last year again as if the home had this battery, planned by HouseMind. Only a calculation: '
      + 'nothing is added to the home, nothing is commanded.'),
    el('div', { class: 'actions' },
      el('label', { class: 'inline' }, 'Capacity kWh', kwh), el('label', { class: 'inline' }, 'Power kW', kw),
      el('button', { type: 'button', class: 'primary', onclick: () => send({ capacity_kwh: Number(kwh.value), power_kw: Number(kw.value) },
        'The PC plays the year again with this battery: now with "Study now" on its page, else tonight.') }, tried ? 'Play again' : 'Try it'),
      tried ? el('button', { type: 'button', onclick: () => send({ capacity_kwh: null }, 'No battery to try.') }, 'Remove') : null),
    result && replay.tried && tried && replay.tried.capacity_kwh === tried.capacity_kwh && replay.tried.power_kw === tried.power_kw
      ? el('p', {}, `With a ${result.capacity_kwh} kWh battery the bill of the year would be ${symbol}${Math.round(result.with_eur)}: `
        + `${symbol}${Math.round(result.without_battery_eur - result.with_eur)} less than without any battery, `
        + `${symbol}${Math.round(result.without_eur - result.with_eur)} less than the same battery left on its own.`)
      : tried ? el('p', { class: 'hint' }, 'Waiting for the PC to play the year with it.') : null));
}

function showPcAddress(input) {
  const summary = input.closest('details').querySelector('code');
  if (summary) summary.textContent = pcServer;
}

function lastStudies(studies) {
  return Object.entries(studies.last).map(([name, s]) => el('li', {},
    `${name}: study of ${when(s.finished_at)}, window ${s.window}, pinball ${number(s.pinball)} (baseline rule ${number(s.baseline_pinball)}), coverage ${percent(s.coverage)}`,
    s.drift_report
      ? [' · ', el('a', { href: `api/studies/${encodeURIComponent(s.quantity)}/${encodeURIComponent(s.horizon)}/drift`, target: '_blank', rel: 'noopener' }, 'Drift report (Evidently)')]
      : ' · no drift report'));
}

// the section guides step by step: setup, then the add-on's option, then the code, then what the PC did
function showStudies(trainer, forecasts) {
  const studies = forecasts && !forecasts.error ? forecasts.studies : null;
  const steps = [];
  const step = (done, text, extra) => steps.push(el('li', { class: done ? 'done' : '' }, done ? '✓ ' : '', text, extra || null));
  step(trainer.set_up, 'Save the setup: the study needs the data of the home.');
  step(trainer.enabled, 'Turn on "trainer" in the add-on\'s Configuration, give port 8765 a number under Network and restart the add-on.',
    !trainer.enabled && trainer.addon_config ? [' ', el('a', { href: trainer.addon_config, target: '_top' }, 'Open the add-on configuration')] : null);
  const paired = Boolean(studies && studies.pcs.length);
  step(paired, 'Pair a PC with Docker: the button gives a code and a file for the PC, started with a double click.');
  const ready = trainer.set_up && trainer.enabled && studies;
  const parts = [el('ol', { class: 'steps-list' }, steps),
    el('div', { class: 'actions' }, el('button', { type: 'button', disabled: ready ? null : 'disabled', onclick: pairPc }, paired ? 'Pair another PC' : 'Pair a PC'),
      paired ? studies.pcs.map((p) => el('button', { type: 'button', onclick: () => disconnectPc(p.name) }, `Disconnect ${p.name}`)) : null),
    ready ? el('p', { class: 'hint' }, 'Each press gives a new code: a file taken before stops pairing. Take the file once, then start it on the PC.') : null,
    ready ? pairingCard(trainer) : null];
  if (studies) {
    const pcs = paired
      ? `Paired PCs: ${studies.pcs.map((p) => `${p.name} (last request ${p.last_seen_at ? when(p.last_seen_at) : 'never'})`).join(', ')}.`
      : 'No paired PC.';
    const due = studies.due.length ? `Studies to run: ${studies.due.map((s) => `${s.quantity} (${s.reason})`).join(', ')}.` : 'No study to run.';
    parts.push(el('p', {}, `${pcs} ${due}`));
    if (paired && studies.waiting_for_pc) parts.push(el('p', { class: 'hint' }, 'The paired PC has not run the due study for two weeks: is it on at the time of the study?'));
    const last = lastStudies(studies);
    if (last.length) parts.push(el('ul', {}, last));
  } else if (trainer.set_up) {
    parts.push(el('p', { class: 'hint' }, 'The forecasts are starting: the studies show here in a minute.'));
  }
  $('studies').replaceChildren(...parts.filter(Boolean));  // no pairing card yet: nothing, not "null"
}

// HOUSE-147: the training on a PC at a glance, first on the page
const PC_STATES = {
  off: ['Not set up', 'off'],
  waiting: ['Waiting for the PC', 'waiting'],
  studying: ['Studying', 'busy'],
  data: ['Waiting for more data', 'waiting'],  // HOUSE-150
  ready: ['Up to date', 'ok'],
};

function pcState(trainer, studies) {
  if (studies && studies.studying && studies.studying.length) return 'studying';
  const paired = Boolean(studies && studies.pcs.length);
  if (pairing && Date.now() < pairing.until && !newPc(studies)) return 'waiting';
  if (paired && studies.skipped && studies.skipped.length) return 'data';
  return paired ? 'ready' : 'off';
}

// a PC paired, or a study received, after the code was given: the steps of the pairing tick by themselves
const newPc = (studies) => pairing && studies && studies.pcs.some((p) => p.created_at >= pairing.since);
const newStudy = (studies) => pairing && studies && Object.values(studies.last).some((s) => s.finished_at && s.finished_at >= pairing.since);

function showPc(trainer, forecasts) {
  const studies = forecasts && !forecasts.error ? forecasts.studies : null;
  const [text, kind] = PC_STATES[pcState(trainer, studies)];
  const state = $('pc-state');
  state.textContent = text;
  state.className = `state ${kind}`;
  const lines = [];
  if (studies && studies.studying.length) {
    lines.push(`At work since ${when(studies.studying[0].started_at)}: ${studies.studying.map((s) => `${s.quantity} ${s.horizon}`).join(', ')}.`);
  }
  // the one-year replay of the first studies (HOUSE-151)
  const replay = studies && studies.replay;
  if (replay && replay.conservative) {
    const c = replay.conservative, p = replay.perfect || {};
    const symbol = { EUR: '€', USD: '$', GBP: '£' }[replay.currency] || `${replay.currency} `;
    const share = (v) => (v === null || v === undefined ? '–' : `${Math.abs(v) < 0.1 ? (100 * v).toFixed(1) : Math.round(100 * v)} %`);
    lines.push(`The last ${replay.days} days played again with HouseMind: ${symbol}${Math.round(c.saving_eur)} saved on the bill (${share(c.saving_share)}), `
      + `a conservative estimate; with perfect forecasts at most ${share(p.saving_share)}. `
      + (replay.home_model_since
        ? `Played with the default settings of HouseMind until ${when(replay.home_model_since)}, then with the model studied on this home. `
        : 'Played with the default settings of HouseMind: a model studied on this home replaces them only after it forecasts better on the following week. ')
      + 'Made again every month. Details on the page of the PC.');
  }
  if (studies && !studies.studying.length && studies.skipped && studies.skipped.length) {
    // the PC looked and found too little recent data: it says so instead of "studying" (HOUSE-150)
    lines.push(`The PC looked on ${when(studies.skipped[0].skipped_at)} (${studies.skipped.map((s) => `${s.quantity} ${s.horizon}`).join(', ')}): `
      + 'too little recent data on the home server yet. A study needs 28 days of readings up to today; the PC tries again every night.');
  }
  // the gain of the last study, in numbers: how much better than the base rule, on the same days
  const best = studies && (studies.last.consumption || Object.values(studies.last)[0]);
  if (best && best.pinball && best.baseline_pinball) {
    const gain = Math.round(100 * (1 - best.pinball / best.baseline_pinball));
    lines.push(`Last study, ${when(best.finished_at)}: ${best.quantity} forecast ${gain >= 0 ? `${gain} % better` : `${-gain} % worse`} than the base rule (pinball ${number(best.pinball)} against ${number(best.baseline_pinball)}).`);
  } else if (studies && studies.pcs.length && studies.due.length) {
    lines.push(`Study to run: ${studies.due.map((s) => `${s.quantity} (${s.reason})`).join(', ')}; the PC takes it when it starts and every night at 01:30.`);
  }
  $('pc-gain').replaceChildren(...lines.map((t) => el('span', {}, t, el('br'))));
  showTried(studies);
  if (pairing) {
    const ticks = [['Code given', true], ['PC connected', newPc(studies)], ['First study received', newStudy(studies)]];
    $('studies').prepend(el('ol', { class: 'steps-list pairing-ticks' }, ticks.map(([t, done]) => el('li', { class: done ? 'done' : '' }, done ? '✓ ' : '… ', t))));
  }
}

// while a pairing is under way the page asks again every few seconds, so the steps tick as they happen
let following = null;
function follow() {
  clearInterval(following);
  following = setInterval(async () => {
    if (!pairing || Date.now() > pairing.until + 30 * 60000) { clearInterval(following); return; }
    try { await load(); } catch (e) { /* the next round tries again */ }
  }, 5000);
}


function bars(days) {
  return el('span', { class: 'bars', title: days.map(percent).join(' · ') },
    days.map((d) => el('i', { style: `height:${Math.max(2, Math.round(d * 18))}px` })));
}

function showQuality(quality) {
  if (failed(quality)) { $('quality').replaceChildren(failed(quality)); return; }
  const select = $('annotation-sensor');
  select.replaceChildren(el('option', { value: '' }, '—'), ...quality.sensors.map((s) => el('option', { value: s.sensor }, s.sensor)));
  $('quality').replaceChildren(table(['Sensor', 'Role', 'Coverage', 'Per day', 'Longest gap', 'Rejected', 'Faults', 'Latest reading'],
    quality.sensors.map((s) => [s.sensor, s.role, percent(s.coverage), bars(s.days), `${s.longest_gap_h} h`,
      Object.entries(s.refused).map(([rule, n]) => `${rule}: ${n}`).join(', ') || '-', s.faults, when(s.newest)])));
}

function showAnnotations(annotations) {
  if (failed(annotations)) { $('annotations').replaceChildren(failed(annotations)); return; }
  $('annotations').replaceChildren(table(['Kind', 'Sensor', 'From', 'To', 'Note', 'By', ''],
    annotations.annotations.map((a) => [a.kind, a.sensor || 'the whole home', when(a.start), when(a.end), a.note, a.source,
      el('button', { type: 'button', onclick: () => act(api('DELETE', `api/annotations/${a.id}`), 'Annotation removed') }, 'Remove')])));
}

// HOUSE-158: while an imported history is being taken in, the forecasts wait for it: the page says so and how long
function showTakingIn(box, part) {
  const t = part && !part.error ? part.taking_in : null;
  box.hidden = !t;
  if (t) box.textContent = `⏳ HouseMind is taking in the imported history: ${t.days_left} days still to go, about `
    + `${t.minutes_left} minutes. The forecasts, the plan and the studies of the PC use it once it is all in.`;
}

function showImports(imports) {
  if (failed(imports)) { $('imports').replaceChildren(el('li', {}, imports.error)); return; }
  $('imports').replaceChildren(...imports.imports.map((i) => el('li', {},
    `${i.name}: ${i.accepted} readings, ${i.rejected} rejected `,
    el('button', { type: 'button', onclick: () => act(api('DELETE', `api/history/${i.id}`), 'Import removed') }, 'Remove'))));
  if (!imports.imports.length) $('imports').replaceChildren(el('li', { class: 'hint' }, 'No file imported.'));
}

function showLlm(llm) {
  if (failed(llm)) { $('llm').replaceChildren(failed(llm)); return; }
  $('llm').replaceChildren(table(['Month', 'Requests', 'Tokens', 'Estimated cost'],
    llm.months.map((m) => [m.month, m.requests, m.tokens, `${number(m.cost_eur, 2)} ${currency}`])));
}

function period() {
  const start = $('annotation-start').value;
  const end = $('annotation-end').value;
  if (!start || !end) throw new Error('Give the start and end of the period.');
  return { start: new Date(start).toISOString(), end: new Date(end).toISOString() };
}

async function effect() {
  try {
    const result = await api('POST', 'api/annotations/effect', period());
    $('effect').textContent = `Days for training: ${result.training_days}, after the annotation ${result.training_days_after}.`;
  } catch (e) {
    message(e.message, 'error');
  }
}

async function annotate() {
  try {
    const body = { ...period(), kind: $('annotation-kind').value, sensor: $('annotation-sensor').value || null, note: $('annotation-note').value };
    await act(api('POST', 'api/annotations', body), 'Annotation added');
    $('effect').textContent = '';
  } catch (e) {
    message(e.message, 'error');
  }
}

// HOUSE-144: how much of the history has weather forecasts, and whether the live one keeps arriving
function showWeather(weather) {
  if (failed(weather)) { $('weather').replaceChildren(); return; }
  const lines = [];
  if (weather.hours) {
    lines.push(el('p', {}, `Weather forecasts: ${weather.with_weather} of ${weather.hours} hours of the history have one (${weather.with_weather && weather.with_weather < weather.hours / 100 ? 'less than 1 %' : percent(weather.with_weather / weather.hours)}).`));
  }
  if (weather.before_archive) {
    lines.push(el('p', { class: 'warning' }, `${weather.before_archive} hours are before ${weather.archive_since}: Open-Meteo keeps no forecasts so old, `
      + 'so the models learn those hours from the calendar only and forecast worse there.'));
  }
  if (weather.archive_days_pending) lines.push(el('p', { class: 'hint' }, `Weather of ${weather.archive_days_pending} more days of history still to fetch: a month every few minutes.`));
  if (weather.stale) {
    lines.push(el('p', { class: 'warning' }, `No new weather forecast since ${when(weather.newest_issued)}: is the home online? The plan goes on with the last one.`));
  } else {
    lines.push(el('p', { class: 'hint' }, weather.newest_issued ? `Latest weather forecast: ${when(weather.newest_issued)}.` : 'No live weather forecast yet: the first one comes within the hour.'));
  }
  $('weather').replaceChildren(...lines);
}

let currency = 'EUR';  // of the tariff, for the amounts of the page (HOUSE-145)

async function load() {
  const control = await api('GET', 'api/control');
  if (control.trainer && control.trainer.port) trainerPort = control.trainer.port;
  currency = control.currency || 'EUR';
  homeHasBattery = (control.devices || []).some((d) => d.kind === 'battery');
  showServices(control.services);
  showNow(control.services, control.forecasts);
  showDevices(control.modes);
  showForecasts(control.forecasts, control.trainer);
  showStudies(control.trainer, control.forecasts);
  showPc(control.trainer, control.forecasts);
  showPeople(control.people);
  if (typeof startRules === 'function') startRules(control);  // the rules and the contract, edited here (HOUSE-149)
  showQuestions(control.questions);
  showQuality(control.quality);
  showWeather(control.weather);
  $('use-weather').checked = control.use_weather !== false;  // HOUSE-157
  showAnnotations(control.annotations);
  showImports(control.imports);
  showTakingIn($('taking-in'), control.taking_in);
  showLlm(control.llm);
}

async function start() {
  try {
    const me = await api('GET', 'api/me');
    $('user').textContent = me.user.name || '';
    if (!me.user.is_admin) {
      message('This page is for Home Assistant administrators only.', 'error');
      document.querySelectorAll('section').forEach((s) => { s.hidden = true; });
      return;
    }
    await load();
  } catch (e) {
    message(e.message, 'error');
  } finally {
    document.body.classList.remove('loading');
  }
}

$('refresh').addEventListener('click', () => load().catch((e) => message(e.message, 'error')));
$('all-advice').addEventListener('click', () => act(api('POST', 'api/modes/advice', {}), 'All devices are in advice.'));
$('annotation-effect').addEventListener('click', effect);
$('annotation-add').addEventListener('click', annotate);
// the button turns into a spinner until everything is deleted; the outcome is written below it, not on top (HOUSE-157)
$('delete-everything').addEventListener('click', async () => {
  const button = $('delete-everything'), box = $('delete-result');
  const say = (text, kind) => { box.textContent = text; box.className = `result ${kind}`; box.hidden = false; };
  if ($('delete-word').value !== 'DELETE') { say('Type DELETE to confirm.', 'error'); return; }
  button.disabled = true;
  button.classList.add('working');
  button.textContent = 'Deleting…';
  box.hidden = true;
  try {
    await api('POST', 'api/delete-everything', { confirm: 'DELETE' });
    $('delete-word').value = '';
    say('✓ All the data of the home has been deleted. The readings come back from Home Assistant at the next read.', 'ok');
    await load();
  } catch (e) {
    say(e.message, 'error');
  } finally {
    button.disabled = false;
    button.classList.remove('working');
    button.textContent = 'Delete all the data';
  }
});
$('use-weather').addEventListener('change', (e) => act(api('POST', 'api/weather', { on: e.target.checked }),
  e.target.checked ? 'The forecasts read the weather again.' : 'The forecasts leave the weather out.'));
window.addEventListener('DOMContentLoaded', start);
