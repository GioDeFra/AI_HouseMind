// Guided setup (D-32): one page, one step at a time. The draft is sent to the web service, which checks it
// and writes the home file. Other scripts add their steps with HM.addStep before the page starts.
'use strict';

const HM = {
  steps: [],
  state: { home: {}, tariff: {}, boxes: {}, sensors: {}, devices: [] },
  ha: null,
  current: 0,
};

const BOX_LABELS = {
  grid_import: 'Grid import',
  grid_export: 'Grid export',
  pv: 'Solar (PV)',
  consumption: 'Total consumption',
  heat_pump: 'Heat pump',
  water_heater: 'Water heater',
  shiftable_cycle: 'Shiftable appliances',
  dehumidifier: 'Dehumidifier',
  ev_charger: 'Electric car',
  non_controllable: 'Not controllable',
  environment: 'Indoors (temperature, humidity)',
  battery_soc: 'Battery charge (% or kWh)',
  battery_power: 'Battery power (positive when charging)',
  tank_temperature: 'Tank temperature (one, or top and bottom)',
  extras: 'Other sensors to try in the forecasts (the study keeps only the useful ones)',
};
const ENERGY = ['power', 'counter', 'energy'];
const BOX_KINDS = {
  grid_import: ENERGY, grid_export: ENERGY, pv: ENERGY, consumption: ENERGY, heat_pump: ENERGY,
  water_heater: ENERGY, shiftable_cycle: ENERGY, dehumidifier: ENERGY, ev_charger: ENERGY,
  non_controllable: ENERGY, environment: ['temperature', 'humidity'],
  battery_soc: ['state_of_charge'], battery_power: ['power'], tank_temperature: ['temperature'],
  extras: ['power', 'temperature', 'humidity', 'on_off'],
};
const SINGLE_BOXES = ['grid_import', 'grid_export', 'consumption', 'battery_soc', 'battery_power'];
const DEVICE_BOXES = ['heat_pump', 'water_heater', 'shiftable_cycle', 'dehumidifier', 'ev_charger'];

const $ = (id) => document.getElementById(id);

HM.api = async function (method, path, body, raw) {
  const options = { method, headers: {} };
  if (raw !== undefined) {
    options.body = raw;
    options.headers['Content-Type'] = 'text/csv';
  } else if (body !== undefined) {
    options.body = JSON.stringify(body);
    options.headers['Content-Type'] = 'application/json';
  }
  const response = await fetch(path, options);  // relative: works behind the Ingress prefix
  const type = response.headers.get('Content-Type') || '';
  const data = type.startsWith('application/json') ? await response.json() : await response.blob();
  if (!response.ok) throw new Error((data && data.error) || response.statusText);
  return data;
};

HM.message = function (text, kind) {
  const box = $('message');
  box.textContent = text || '';
  box.className = kind || '';
  box.hidden = !text;
};

HM.el = function (tag, attributes, ...children) {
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
};

// required fields (HOUSE-158): marked with a star, and the setup does not go on or save while one is empty
HM.star = (on) => (on ? [HM.el('span', { class: 'req', title: 'Required' }, ' *')] : []);

HM.markRequired = function (root) {
  // the star goes right after the name of the field, on its line: the name is wrapped in a span if it is bare text
  root.querySelectorAll('label').forEach((label) => {
    const field = label.querySelector('input[required], select[required]');
    if (!field || label.querySelector('.req')) return;
    const before = [];
    for (let node = label.firstChild; node && node !== field && !node.contains(field); node = node.nextSibling) before.push(node);
    const name = before.length === 1 && before[0].nodeType === 1 ? before[0] : HM.el('span', {}, ...before);
    if (!name.parentNode) field.before(name);
    name.append(...HM.star(true));
  });
};

function emptyOn(stepId) {
  const box = $(`step-${stepId}`);
  if (!box) return 0;
  box.querySelectorAll('.missing').forEach((f) => f.classList.remove('missing'));
  const empty = [...box.querySelectorAll('input[required], select[required]')]
    .filter((f) => f.offsetParent !== null && String(f.value).trim() === '');
  empty.forEach((f) => f.classList.add('missing'));
  return empty.length;
}

function requiredMissing() {
  const home = HM.state.home || {}, tariff = HM.state.tariff || {}, found = [];
  if (['name', 'latitude', 'longitude', 'timezone'].some((k) => home[k] === null || home[k] === undefined || home[k] === '')
    || tariff.sell_eur_kwh === null || tariff.sell_eur_kwh === undefined
    || [tariff.buy_eur_kwh].flat().some((v) => v === null || v === undefined)
    || (tariff.buy_eur_kwh && typeof tariff.buy_eur_kwh === 'object' && Object.values(tariff.buy_eur_kwh).some((v) => v === null))) {
    found.push('Home and contract');
  }
  for (const d of HM.state.devices || []) {
    const required = ((HM.kinds || {})[d.kind] || {}).required || [];
    if (required.some((k) => d[k] === null || d[k] === undefined)) found.push(`Devices: ${d.id}`);
  }
  return found;
}

HM.addStep = function (step, before) {
  const at = before ? HM.steps.findIndex((s) => s.id === before) : -1;
  HM.steps.splice(at < 0 ? HM.steps.length : at, 0, step);
};

// --- step 1: home and contract ----------------------------------------------------------------------------
function showHome() {
  const { home, tariff } = HM.state;
  for (const key of ['name', 'latitude', 'longitude', 'timezone', 'holidays']) $(`home-${key}`).value = home[key] ?? '';
  $('home-holidays').value = (home.holidays || '').toUpperCase();  // a country not in the list shows None
  $('home-currency').value = home.currency || 'EUR';  // HOUSE-145
  $('home-units').value = home.units || 'metric';
  showCurrency();
  const prices = tariff.buy_eur_kwh;
  $('tariff-type').value = tariff.type === 'single' ? 'single' : 'time_bands';
  for (const band of ['F1', 'F2', 'F3']) $(`tariff-${band}`).value = typeof prices === 'object' ? prices[band] ?? '' : '';
  $('tariff-single').value = typeof prices === 'number' ? prices : '';
  $('tariff-sell').value = tariff.sell_eur_kwh ?? '';
  $('tariff-contracted').value = tariff.contracted_kw ?? '';
  bandsVisible();
}

// the symbol of the chosen currency next to every price of the page (HOUSE-145)
const SYMBOLS = { EUR: '€', USD: '$', GBP: '£', JPY: '¥', INR: '₹', AUD: 'A$', CAD: 'C$' };
HM.symbol = () => {
  const code = $('home-currency').value || HM.state.home.currency || 'EUR';  // the choice on the page, saved or not
  return SYMBOLS[code] || `${code} `;
};
function showCurrency() {
  const code = $('home-currency').value || 'EUR';
  document.querySelectorAll('.cur').forEach((n) => { n.textContent = SYMBOLS[code] || code; });
  if (HM.showSpent) HM.showSpent();  // the assistant's spending, written before the currency was known
}

function bandsVisible() {
  const single = $('tariff-type').value === 'single';
  document.querySelectorAll('.bands').forEach((n) => { n.hidden = single; });
  document.querySelectorAll('.single').forEach((n) => { n.hidden = !single; });
}

function number(id) {
  const value = $(id).value;
  return value === '' ? null : Number(value);
}

function readHome() {
  const home = {};
  for (const key of ['name', 'timezone', 'holidays', 'currency', 'units']) home[key] = $(`home-${key}`).value.trim() || null;
  home.latitude = number('home-latitude');
  home.longitude = number('home-longitude');
  const type = $('tariff-type').value;
  const buy = type === 'single'
    ? number('tariff-single')
    : { F1: number('tariff-F1'), F2: number('tariff-F2'), F3: number('tariff-F3') };
  HM.state.home = home;
  HM.state.tariff = { type, buy_eur_kwh: buy, sell_eur_kwh: number('tariff-sell'), contracted_kw: number('tariff-contracted') };
}

// --- step 2: sensors dragged into boxes (D-33) ---------------------------------------------------------------
function sparkline(points) {
  const values = points.map((p) => p[1]).filter((v) => v !== null);
  if (values.length < 2) return HM.el('span', { class: 'spark empty' }, 'no data in the last 24 h');
  const low = Math.min(...values);
  const high = Math.max(...values);
  const span = high - low || 1;
  const step = 100 / (points.length - 1);
  const path = points
    .map((p, i) => (p[1] === null ? null : `${(i * step).toFixed(1)},${(20 - ((p[1] - low) / span) * 18 - 1).toFixed(1)}`))
    .filter(Boolean).join(' ');
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 100 20');
  svg.setAttribute('class', 'spark');
  const line = document.createElementNS('http://www.w3.org/2000/svg', 'polyline');
  line.setAttribute('points', path);
  svg.append(line);
  return svg;
}

function boxOf(entity) {
  return Object.keys(HM.state.boxes).find((box) => HM.state.boxes[box].includes(entity));
}

function sensorCard(sensor) {
  const usable = sensor.problems.length === 0;
  const card = HM.el('div', {
    class: `sensor ${usable ? '' : 'problem'}`, draggable: usable ? 'true' : 'false', title: sensor.problems.join('\n'),
    ondragstart: (e) => e.dataTransfer.setData('text/plain', sensor.entity),
  },
  HM.el('strong', {}, sensor.name),
  HM.el('small', {}, `${sensor.entity} · ${sensor.kind} · ${sensor.unit || '-'} · ${sensor.history_days} days`),
  sparkline(sensor.last_day || []),
  usable ? null : HM.el('small', { class: 'why' }, sensor.problems[0]));
  return card;
}

function showSensorList() {
  const list = $('sensor-list');
  list.replaceChildren();
  const filter = $('sensor-filter').value;
  const byRoom = {};
  for (const sensor of HM.ha.sensors || []) {
    if (filter && sensor.kind !== filter) continue;
    if (boxOf(sensor.entity)) continue;
    (byRoom[sensor.room || 'No room'] ||= []).push(sensor);
  }
  for (const room of Object.keys(byRoom).sort()) {
    list.append(HM.el('h4', {}, room), ...byRoom[room].map(sensorCard));
  }
}

function accepts(box, entity) {
  const info = HM.state.sensors[entity];
  return info && BOX_KINDS[box].includes(info.kind);
}

function dropInto(box, entity) {
  if (!accepts(box, entity)) {
    HM.message(`${entity}: a sensor of kind ${HM.state.sensors[entity]?.kind} does not go in “${BOX_LABELS[box]}”.`, 'error');
    return;
  }
  const from = boxOf(entity);
  if (from) removeFrom(from, entity);
  if (SINGLE_BOXES.includes(box)) {
    for (const old of [...HM.state.boxes[box]]) removeFrom(box, old);
  }
  HM.state.boxes[box].push(entity);
  HM.message('');
  showSensors();
}

function removeFrom(box, entity) {
  HM.state.boxes[box] = HM.state.boxes[box].filter((e) => e !== entity);
  if (DEVICE_BOXES.includes(box)) {
    // a device keeps its sensor: without it, it goes too (it can be added back without one in the devices step)
    HM.state.devices = HM.state.devices.filter((d) => d.power !== entity);
  }
}

function showBoxes() {
  const area = $('boxes');
  area.replaceChildren();
  for (const box of Object.keys(BOX_LABELS)) {
    const zone = HM.el('div', {
      class: 'box', 'data-box': box,
      ondragover: (e) => { e.preventDefault(); zone.classList.add('over'); },
      ondragleave: () => zone.classList.remove('over'),
      ondrop: (e) => { e.preventDefault(); zone.classList.remove('over'); dropInto(box, e.dataTransfer.getData('text/plain')); },
    }, HM.el('h4', {}, BOX_LABELS[box]));
    for (const entity of HM.state.boxes[box]) {
      const info = HM.state.sensors[entity] || {};
      zone.append(HM.el('div', { class: 'chip' }, `${info.name || entity}`,
        HM.el('button', { type: 'button', title: 'Remove', onclick: () => { removeFrom(box, entity); showSensors(); } }, '×')));
    }
    if (!HM.state.boxes[box].length) zone.append(HM.el('small', {}, 'empty'));
    area.append(zone);
  }
}

function showSensors() {
  if (HM.ha.error) HM.message(`Home Assistant does not answer: ${HM.ha.error}`, 'error');
  else if (!HM.ha.energy_panel) HM.message('The Energy dashboard of Home Assistant is not set up: choose the main sensors by hand.');
  showSensorList();
  showBoxes();
}

// --- step 3: summary -------------------------------------------------------------------------------------
HM.draft = function () {
  return { home: HM.state.home, tariff: HM.state.tariff, boxes: HM.state.boxes, sensors: HM.state.sensors, devices: HM.state.devices, map: HM.state.map || null };
};

function list(title, items, kind) {
  if (!items.length) return null;
  return HM.el('div', { class: kind }, HM.el('h3', {}, title), HM.el('ul', {}, items.map((i) => HM.el('li', {}, i))));
}

async function showSummary() {
  const result = await HM.api('POST', 'api/setup/check', HM.draft());
  const home = result.home;
  const read = [];
  for (const [role, value] of Object.entries(home.sensors)) {
    for (const s of [value].flat()) if (s.source) read.push(`${s.source} (${role}, ${s.kind}, ${s.unit})`);
  }
  $('summary').replaceChildren(
    list('To fix before saving', result.errors, 'error') || '',
    list('Good to know', result.warnings, 'warning') || '',
    list('Sensors HouseMind will read', read, '') || '',
    list('Devices', home.devices.map((d) => `${d.id} (${d.kind})`), '') || '',
    changeQuestion(result.changes || []) || '',
  );
  $('save').disabled = result.errors.length > 0;
}

function changeQuestion(changes) {
  // a change in the home (D-61): from that day only the quantity touched goes back to the baseline rule
  if (!changes.length) return null;
  const today = new Date().toISOString().slice(0, 10);
  const replaced = changes.some((c) => c.replaced);
  return HM.el('fieldset', { class: 'warning' },
    HM.el('legend', {}, 'Change in the home'),
    HM.el('ul', {}, changes.map((c) => HM.el('li', {}, `${c.quantity}: ${c.reasons.join(', ')}`))),
    HM.el('label', {}, 'Since: ', HM.el('input', { id: 'change-date', type: 'date', value: today })),
    replaced ? HM.el('label', { class: 'inline' }, HM.el('input', { id: 'change-continues', type: 'checkbox' }),
      'The new sensors replace the old ones and continue their series') : null,
    HM.el('label', { class: 'inline' }, HM.el('input', { id: 'change-correction', type: 'checkbox' }),
      'This only corrects a mistake of the setup (for example a sensor in the wrong box): keep all the history'),
    HM.el('p', { class: 'hint' }, 'Saving a real change makes the forecasts of these quantities start again from the base rule: '
      + 'they learn only from the days after the change, and the history before it, imported files included, is no longer '
      + 'used for them. Tick the correction above if nothing changed in the home.'));
}

function changeAnswer() {
  const date = $('change-date');
  if (!date) return undefined;
  const local = new Date(`${date.value}T00:00:00`);
  const offset = -local.getTimezoneOffset();
  const sign = offset >= 0 ? '+' : '-';
  const pad = (n) => String(Math.floor(Math.abs(n))).padStart(2, '0');
  const continues = $('change-continues');
  const correction = $('change-correction');
  return {
    date: `${date.value}T00:00:00${sign}${pad(offset / 60)}:${pad(offset % 60)}`,
    continues: Boolean(continues && continues.checked),
    correction: Boolean(correction && correction.checked),  // HOUSE-149
  };
}

// after a save the services start again with the new home: the save is done only once they all answer with it,
// so the next steps (the CSV above all) find HouseMind ready (HOUSE-159)
const STARTING = ['connector', 'forecaster', 'planner'];
const SERVICE_WORDS = { connector: 'data', forecaster: 'forecasts', planner: 'plan' };

async function servicesReady(since, say) {
  const until = Date.now() + 120000;
  for (let first = true; Date.now() < until; first = false) {
    if (!first) await new Promise((resolve) => { setTimeout(resolve, 2000); });
    try {
      const control = await HM.api('GET', 'api/control');
      // services never heard of (the first setup, before they ever ran): nothing to wait for here, the CSV step
      // waits for them itself
      if (STARTING.every((name) => (control.services[name] || {}).status === 'unknown')) return null;
      const waited = (Date.now() - since) / 1000;
      const late = STARTING.filter((name) => {
        const s = control.services[name] || {};
        return s.status !== 'ok' || s.seconds_ago === null || s.seconds_ago > waited;
      });
      if (!late.length) { await HM.api('GET', 'api/history'); return true; }
      say(`HouseMind starts again with the new home: waiting for ${late.map((n) => SERVICE_WORDS[n]).join(', ')}…`);
    } catch (e) {
      say('HouseMind starts again with the new home…');  // the pages answer again in a moment
    }
  }
  return false;
}

async function save() {
  const missing = requiredMissing();
  if (missing.length) { HM.message(`Fill in the fields marked * first: ${missing.join(', ')}.`, 'error'); return; }
  const button = $('save');
  button.disabled = true;
  button.classList.add('working');
  button.textContent = 'Saving…';
  const since = Date.now();
  try {
    const result = await HM.api('POST', 'api/setup/save', { ...HM.draft(), change: changeAnswer() });
    const link = $('download');
    link.href = URL.createObjectURL(new Blob([result.yaml], { type: 'text/yaml' }));
    link.hidden = false;
    if (!result.saved) {
      HM.message('The home file cannot be written here: download it and put it in place.', 'warning');
      return;
    }
    if (HM.afterSave) await HM.afterSave(result);
    const ready = await servicesReady(since, (text) => { button.textContent = text; });
    HM.message(ready === null ? 'Home file saved: the services start with it in a moment.'
      : ready ? 'Home file saved: HouseMind runs with the new home.'
        : 'Home file saved: HouseMind is still starting with it, give it another minute.', ready === false ? 'warning' : 'ok');
    if (!HM.only) showNext();  // the next steps, now that HouseMind runs with the home (HOUSE-149)
  } catch (e) {
    HM.message(e.message, 'error');
  } finally {
    button.disabled = false;
    button.classList.remove('working');
    button.textContent = 'Save the home file';
  }
}

// after the first save: what comes next, optional (HOUSE-149)
function showNext() {
  const history = HM.steps.findIndex((s) => s.id === 'history');
  $('next-steps').replaceChildren(
    HM.el('a', { class: 'button-primary big', href: 'admin.html' }, 'Go to the control panel →'),  // HOUSE-155
    HM.el('h3', {}, 'Saved. Next, optional'),
    HM.el('ul', {},
      HM.el('li', {}, HM.el('a', { href: '#', onclick: (e) => { e.preventDefault(); go(history); } }, 'Import past readings from a CSV file →'),
        ' the forecasts get good sooner with a history.'),
      HM.el('li', {}, HM.el('a', { href: 'admin.html' }, 'Pair a PC of the home →'), ' it studies the forecasts and sends back a better model.'),
      HM.el('li', {}, HM.el('a', { href: 'dashboard.html' }, 'See the home today →'))));
  $('next-steps').hidden = false;
}

// --- start ------------------------------------------------------------------------------------------------
function fromCurrent(current) {
  const boxes = Object.fromEntries(Object.keys(BOX_LABELS).map((b) => [b, []]));
  const sensors = {};
  const remember = (s) => { sensors[s.source] = { kind: s.kind, unit: s.unit, name: s.source }; };
  const s = current.sensors;
  for (const role of ['grid_import', 'grid_export']) if (s[role]) { boxes[role].push(s[role].source); remember(s[role]); }
  if (s.consumption && s.consumption.source) { boxes.consumption.push(s.consumption.source); remember(s.consumption); }
  for (const p of s.pv || []) { boxes.pv.push(p.source); remember(p); }
  const devicePower = new Set();
  for (const d of current.devices) {
    for (const p of [d.power || []].flat()) {
      devicePower.add(p);
      if (DEVICE_BOXES.includes(d.kind)) boxes[d.kind].push(p);
    }
  }
  for (const m of s.submeters || []) {
    remember(m);
    if (!devicePower.has(m.source)) boxes.non_controllable.push(m.source);
  }
  for (const role of ['indoor_temperature', 'indoor_humidity']) if (s[role]) { boxes.environment.push(s[role].source); remember(s[role]); }
  for (const st of s.states || []) remember(st);  // the state of battery and tank (HOUSE-108)
  for (const e of s.extras || []) {  // the extra inputs of the models (HOUSE-109)
    boxes.extras.push(e.source);
    sensors[e.source] = { kind: e.kind === 'presence' ? 'on_off' : e.kind, unit: e.unit, name: e.source };
  }
  for (const d of current.devices) {
    if (d.kind === 'battery' && d.soc) boxes.battery_soc.push(d.soc);
    if (d.kind === 'battery' && d.power) boxes.battery_power.push(d.power);
    if (d.kind === 'water_heater') boxes.tank_temperature.push(...[d.temperature || []].flat());
  }
  return { boxes, sensors };
}

async function start() {
  HM.markRequired(document);
  try {
    const me = await HM.api('GET', 'api/me');
    $('user').textContent = me.user.name || '';
    if (!me.user.is_admin) {
      HM.message('The setup is for Home Assistant administrators only.', 'error');
      document.querySelector('footer').hidden = true;
      return;
    }
    // once the home is saved the server sends the administrator to the control page; the setup opens from there,
    // whole (?setup) or one step at a time (?step=..., HOUSE-147, HOUSE-149)
    HM.only = new URLSearchParams(location.search).get('step');
    const view = await HM.api('GET', 'api/setup');
    HM.ha = view.ha;
    HM.kinds = view.kinds;
    for (const sensor of HM.ha.sensors || []) {
      HM.state.sensors[sensor.entity] = { kind: sensor.kind, unit: sensor.unit, name: sensor.name, mean_last_day: sensor.mean_last_day };
    }
    if (view.current) {
      const { boxes, sensors } = fromCurrent(view.current);
      HM.state.sensors = { ...sensors, ...HM.state.sensors };
      Object.assign(HM.state, { home: view.current.home, tariff: view.current.tariff, boxes, devices: view.current.devices, map: view.current.map || null });
    } else {
      HM.state.home = HM.ha.home || {};
      HM.state.tariff = view.example_tariff;
      HM.state.boxes = { ...Object.fromEntries(Object.keys(BOX_LABELS).map((b) => [b, []])), ...(HM.ha.boxes || {}) };
    }
    // a device the administrator confirmed from a question of the data, such as the car (HOUSE-115)
    for (const device of view.proposed || []) {
      if (!HM.state.devices.some((d) => d.kind === device.kind)) HM.state.devices.push(device);
    }
    // the step left last time (HOUSE-158), or the one asked from the control page
    const at = new URLSearchParams(location.search).get('at');
    HM.current = Math.max(0, HM.steps.findIndex((s) => s.id === (HM.only || at)));
    showStep();
  } catch (e) {
    HM.message(e.message, 'error');
  } finally {
    document.body.classList.remove('loading');  // shown once ready: no page in between (HOUSE-152)
  }
}

function showStep() {
  // one step opened from the control page: no other steps, a way back, and a save for the contract (HOUSE-147)
  const single = Boolean(HM.only);
  $('steps').hidden = single;
  document.querySelector('footer').hidden = single;
  $('single').hidden = !single;
  $('single-save').hidden = HM.only !== 'home';
  const nav = $('steps');
  nav.replaceChildren(...HM.steps.map((s, i) => HM.el('button', {
    type: 'button', class: i === HM.current ? 'active' : '', onclick: () => go(i),
  }, `${i + 1}. ${s.title}`)));
  document.querySelectorAll('.step').forEach((n) => { n.hidden = n.id !== `step-${HM.steps[HM.current].id}`; });
  if (!single && window.rememberPage) {  // the step is kept, so HouseMind opens on it next time (HOUSE-158)
    history.replaceState(null, '', `${location.pathname}?setup&at=${HM.steps[HM.current].id}`);
    window.rememberPage();
  }
  $('back').disabled = HM.current === 0;
  $('next').hidden = HM.current === HM.steps.length - 1;
  Promise.resolve(HM.steps[HM.current].show()).catch((e) => HM.message(e.message, 'error'));
}

function go(index) {
  const leaving = HM.steps[HM.current];
  if (index > HM.current && emptyOn(leaving.id)) {
    HM.message('Fill in the fields marked * before going on.', 'error');
    return;
  }
  if (leaving.leave) leaving.leave();
  HM.message('');
  HM.current = Math.max(0, Math.min(index, HM.steps.length - 1));
  showStep();
}

HM.addStep({ id: 'home', title: 'Home and contract', show: showHome, leave: readHome });
HM.addStep({ id: 'sensors', title: 'Sensors', show: showSensors });
HM.addStep({ id: 'summary', title: 'Summary', show: showSummary });

$('tariff-type').addEventListener('change', bandsVisible);
$('home-currency').addEventListener('change', showCurrency);
$('sensor-filter').addEventListener('change', showSensorList);
$('back').addEventListener('click', () => go(HM.current - 1));
$('next').addEventListener('click', () => go(HM.current + 1));
$('save').addEventListener('click', save);
$('single-save').addEventListener('click', async () => {
  readHome();  // the contract is part of the home file: saving it restarts the services, as the whole setup does
  await save();
});
window.addEventListener('DOMContentLoaded', start);
