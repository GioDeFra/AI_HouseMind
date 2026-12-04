// Devices with brand and model (D-35, D-44) and past readings from CSV (D-31): two steps of the setup.
'use strict';

const NUMBER_LABELS = {
  capacity_kwh: 'Capacity', max_charge_kw: 'Maximum charge', max_discharge_kw: 'Maximum discharge',
  max_kw: 'Maximum power', min_kw: 'Minimum power', cycle_hours: 'Cycle length',
  tank_litres: 'Tank capacity', cop: 'Efficiency',
};

function deviceId(entity) {
  const name = entity.split('.').pop().replace(/_(power|energy|consumption|consumo|potenza|w|kw|kwh)$/, '');
  return name.toLowerCase().replace(/[^a-z0-9_]/g, '_') || 'device';
}

function syncDevices() {
  // one device for each sensor in a device box, as the web service does when it writes the file
  const used = new Set(HM.state.devices.flatMap((d) => [d.power || []].flat()));
  const ids = new Set(HM.state.devices.map((d) => d.id));
  for (const box of DEVICE_BOXES) {
    for (const entity of HM.state.boxes[box] || []) {
      if (used.has(entity)) continue;
      let id = deviceId(entity);
      for (let n = 2; ids.has(id); n += 1) id = `${deviceId(entity)}_${n}`;
      HM.state.devices.push({ id, kind: box, power: entity });
      ids.add(id);
    }
  }
}

async function propose(device, card) {
  if (!device.brand || !device.model) {
    HM.message('Enter the brand and model of the device.', 'error');
    return;
  }
  try {
    HM.message('Asking the language model for the technical data…');
    const result = await HM.api('POST', 'api/devices/limits', { kind: device.kind, brand: device.brand, model: device.model });
    Object.assign(device, result.values, { unconfirmed: Object.keys(result.values).length > 0 });
    const dropped = result.dropped.length ? ` Dropped as outside the plausible values: ${result.dropped.join(', ')}.` : '';
    HM.message(Object.keys(result.values).length
      ? `Proposed values for ${result.brand} ${result.model}: check them and confirm.${dropped}`
      : `No reliable values for ${result.brand} ${result.model}: enter them by hand.${dropped}`, 'warning');
  } catch (e) {
    HM.message(e.message, 'error');  // no network or no key: the values are typed by hand
  }
  card.replaceWith(deviceCard(device));
}

const HEAT_PUMP_MODES = [
  ['forecast', 'stays on its own thermostat: HouseMind forecasts it'],
  ['managed', 'HouseMind runs it, within the comfort band'],
];

function deviceCard(device) {
  const kinds = HM.kinds || {};
  const spec = kinds[device.kind] || { label: device.kind, fields: {} };
  const input = (key, attributes) => HM.el('input', {
    value: device[key] ?? '', ...attributes,
    onchange: (e) => {
      const v = e.target.value.trim();
      device[key] = attributes && attributes.type === 'number' ? (v === '' ? null : Number(v)) : v || null;
    },
  });
  const card = HM.el('div', { class: `card ${device.unconfirmed ? 'proposed' : ''}` },
    HM.el('h3', {}, `${spec.label}: `, input('id', { size: 18 })),
    device.power ? HM.el('small', {}, `Measured by ${[device.power].flat().join(', ')}`) : HM.el('small', {}, 'No power sensor: it stays in advice.'),
    HM.el('div', { class: 'grid' },
      HM.el('label', {}, 'Brand', input('brand')),
      HM.el('label', {}, 'Model', input('model')),
      HM.el('label', {}, 'Control entity', input('control', { list: 'controls', placeholder: 'optional' })),
      ...Object.entries(spec.fields).map(([key, unit]) => HM.el('label', {},
        `${NUMBER_LABELS[key] || key} (${unit})`,
        input(key, { type: 'number', step: 'any', min: '0', required: (spec.required || []).includes(key) ? 'required' : null }))),
      // HOUSE-105: the family sets in Home Assistant by when it must be done, HouseMind picks the cheapest start
      device.kind === 'shiftable_cycle' ? HM.el('label', { title: 'An input_datetime of Home Assistant: the family sets by when the cycle must be over, and HouseMind starts it at the cheapest time that ends by then.' },
        'Done by (optional): a time set in Home Assistant',
        input('request', { placeholder: 'input_datetime.washing_machine_done_by' })) : null,
      device.kind === 'heat_pump' ? HM.el('label', {}, 'The heat pump',  // D-67: forecast unless chosen
        HM.el('select', { onchange: (e) => { device.mode = e.target.value; } },
          HEAT_PUMP_MODES.map(([value, label]) => HM.el('option', {
            value, selected: value === (device.mode || 'forecast') ? 'selected' : null,
          }, label)))) : null),
    HM.el('div', { class: 'actions' },
      HM.el('button', { type: 'button', onclick: () => propose(device, card) }, 'Propose the values from brand and model'),
      device.unconfirmed ? HM.el('button', {
        type: 'button', class: 'primary',
        onclick: () => { device.unconfirmed = false; card.replaceWith(deviceCard(device)); HM.message(''); },
      }, 'Confirm the values') : null,
      HM.el('button', {
        type: 'button',
        onclick: () => {
          HM.state.devices = HM.state.devices.filter((d) => d !== device);
          for (const box of DEVICE_BOXES) HM.state.boxes[box] = (HM.state.boxes[box] || []).filter((e) => e !== device.power);
          showDevices();
        },
      }, 'Remove')));
  HM.markRequired(card);  // HOUSE-158
  return card;
}

function showDevices() {
  syncDevices();
  const area = $('device-list');
  area.replaceChildren(...HM.state.devices.map(deviceCard));
  const list = $('controls');
  list.replaceChildren(...((HM.ha && HM.ha.controls) || []).map((c) => HM.el('option', { value: c.entity }, c.name)));
  const kind = $('new-device-kind');
  if (!kind.options.length) {
    kind.append(...Object.entries(HM.kinds || {}).map(([k, spec]) => HM.el('option', { value: k }, spec.label)));
  }
}

function addDevice() {
  const kind = $('new-device-kind').value;
  const ids = new Set(HM.state.devices.map((d) => d.id));
  let id = kind;
  for (let n = 2; ids.has(id); n += 1) id = `${kind}_${n}`;
  HM.state.devices.push({ id, kind });
  showDevices();
}

// --- past readings from CSV ---------------------------------------------------------------------------------
let upload = null;

function select(options, value, onchange) {
  return HM.el('select', { onchange: (e) => onchange(e.target.value) },
    options.map(([v, label]) => HM.el('option', { value: v, selected: v === value ? 'selected' : null }, label)));
}

// the interval of the file's readings (HOUSE-126): found from the times; chosen by the user when they are irregular
const INTERVALS = [[300, '5 minutes'], [600, '10 minutes'], [900, '15 minutes'], [1800, '30 minutes'], [3600, '1 hour']];

function intervalNote() {
  const found = upload.interval || {};
  const choose = !found.regular ? HM.el('label', { class: 'inline' }, 'Interval of the readings',
    select([['', '—'], ...INTERVALS.map(([s, label]) => [String(s), label])], String(upload.mapping.interval_s || ''),
      (v) => { upload.mapping.interval_s = v ? Number(v) : null; })) : null;
  const hourly = (found.models || []).length === 1;
  return HM.el('div', { class: `interval ${!found.regular || hourly ? 'warning' : ''}` }, HM.el('p', {}, found.error || found.text), choose);
}

// the import as a list (HOUSE-149): the file, the time, then one row per column with its first values, the sensor
// it goes to and its unit; nothing to scroll sideways
function showMapping() {
  const { preview, mapping, sensors } = upload;
  const sensorOptions = [['', '— not imported'], ...sensors.map((s) => [s.source, `${s.source} (${s.role})`])];
  const timeAt = preview.header.indexOf(mapping.time_column);
  const offset = timeAt >= 0 && preview.rows.length && /([+-]\d\d:?\d\d|Z)$/.test(String(preview.rows[0][timeAt]).trim());
  const columns = preview.header.filter((c) => c !== mapping.time_column);
  const matched = columns.filter((c) => mapping.columns[c]).length;
  const rows = columns.map((column) => {
    const at = preview.header.indexOf(column);
    const first = preview.rows.slice(0, 3).map((r) => r[at]).filter((v) => v !== '' && v !== undefined).join(' · ');
    const sensor = sensors.find((x) => x.source === mapping.columns[column]);
    return HM.el('tr', { class: mapping.columns[column] ? '' : 'ignored' },
      HM.el('td', {}, HM.el('b', {}, column)),
      HM.el('td', {}, HM.el('small', {}, first || '—')),
      HM.el('td', {}, select(sensorOptions, mapping.columns[column] || '', (v) => {
        if (v) mapping.columns[column] = v; else delete mapping.columns[column];
        const chosen = sensors.find((x) => x.source === v);
        if (chosen) mapping.units[column] = chosen.unit;
        showMapping();
      })),
      HM.el('td', {}, sensor ? (mapping.units[column] || sensor.unit) : '—'));
  });
  $('csv-mapping').replaceChildren(
    HM.el('h3', {}, '1. The file'),
    intervalNote(),
    HM.el('h3', {}, '2. The time'),
    HM.el('div', { class: 'grid' },
      HM.el('label', {}, 'Time column', select(preview.header.map((c) => [c, c]), mapping.time_column, (v) => { mapping.time_column = v; showMapping(); })),
      HM.el('label', {}, 'Time format', HM.el('input', { value: mapping.time_format || '', placeholder: 'ISO 8601', onchange: (e) => { mapping.time_format = e.target.value || null; } })),
      HM.el('label', {}, 'Time zone', HM.el('input', { value: mapping.timezone, onchange: (e) => { mapping.timezone = e.target.value; } })),
      HM.el('label', {}, 'Decimal separator', select([['.', 'point'], [',', 'comma']], mapping.decimal, (v) => { mapping.decimal = v; }))),
    HM.el('p', { class: 'hint' }, offset
      ? 'The times of this file carry their offset from UTC (for example +00:00): the time zone is not needed for them.'
      : 'The times of this file carry no offset from UTC: the time zone says in which local time they are written.'),
    HM.el('h3', {}, `3. The columns: ${matched} of ${columns.length} go to a sensor`),
    HM.el('table', { class: 'csv-columns' },
      HM.el('thead', {}, HM.el('tr', {}, ['Column of the file', 'First values', 'Goes to the sensor', 'Unit'].map((t) => HM.el('th', {}, t)))),
      HM.el('tbody', {}, rows)),
    HM.el('div', { class: 'actions' }, HM.el('button', { type: 'button', class: 'primary', onclick: importFile, disabled: matched ? null : 'disabled' }, 'Import')));
}

async function readFile(event) {
  const file = event.target.files[0];
  if (!file) return;
  // HOUSE-158: a large file takes some seconds to reach the home server and be read: say so at once
  const box = $('csv-result');
  box.replaceChildren(HM.el('span', { class: 'spinner', 'aria-hidden': 'true' }),
    ` Reading ${file.name} (${(file.size / 2 ** 20).toFixed(1)} MB): the columns appear here in a moment…`);
  box.className = 'result working';
  box.hidden = false;
  $('csv-mapping').replaceChildren();
  event.target.disabled = true;
  try {
    upload = await HM.api('POST', 'api/history/upload', undefined, await file.text());
    upload.name = file.name;
    box.hidden = true;
    showMapping();
  } catch (e) {
    showResult(box, e.message, 'error');
  } finally {
    event.target.disabled = false;
  }
}

async function importFile(event) {
  // the button turns into a spinner until the import is done; the outcome is written below it, not on top (HOUSE-157)
  const button = event && event.currentTarget;
  if (button) { button.disabled = true; button.classList.add('working'); button.textContent = 'Importing…'; }
  $('csv-result').hidden = true;
  try {
    const result = await HM.api('POST', 'api/history/import', { upload: upload.upload, mapping: upload.mapping, name: upload.name });
    // HOUSE-144: the hours the weather archive does not reach are learned without weather, and the user is told
    const noWeather = result.without_weather_hours
      ? ` ${result.without_weather_hours} of these hours are before ${result.archive_since}: Open-Meteo has no weather forecasts for them, so the models learn them from the calendar only and forecast worse. The weather of the later hours is fetched in the next minutes; the control page shows how much was found.`
      : ' Their weather forecasts are fetched in the next minutes; the control page shows how much was found.';
    // HOUSE-158: the readings are in, the forecasts take them in two weeks at a time: how long, said plainly
    const days = result.from && result.to ? (new Date(result.to) - new Date(result.from)) / 86400000 : 0;
    const takingIn = days > 14
      ? ` The forecasts take this history in two weeks at a time: about ${Math.ceil(days / 14) * 5} minutes, shown on the control page. Until then "No plan yet" and "Waiting for more data" are normal.`
      : '';
    showResult($('csv-result'), `✓ Imported ${result.accepted} readings from ${result.from || '-'} to ${result.to || '-'}; ${result.rejected} rejected by the checks. ${result.interval.text}${noWeather}${takingIn}`, result.without_weather_hours ? 'warning' : 'ok');
    $('csv-mapping').replaceChildren();
    $('csv-file').value = '';
    showImports();
  } catch (e) {
    showResult($('csv-result'), e.message, 'error');
    if (button) { button.disabled = false; button.classList.remove('working'); button.textContent = 'Import'; }
  }
}

function showResult(box, text, kind) {
  box.textContent = text;
  box.className = `result ${kind}`;
  box.hidden = false;
}

async function showImports() {
  try {
    const { imports } = await HM.api('GET', 'api/history');
    $('csv-imports').replaceChildren(...imports.map((i) => HM.el('li', {},
      `${i.name}: ${i.accepted} readings (${(i.first || '').slice(0, 10)} … ${(i.last || '').slice(0, 10)}), ${i.rejected} rejected `,
      HM.el('button', { type: 'button', onclick: async () => { await HM.api('DELETE', `api/history/${i.id}`); showImports(); } }, 'Remove'))));
  } catch (e) {
    $('csv-imports').replaceChildren(HM.el('li', {}, e.message));
  }
}

HM.addStep({ id: 'devices', title: 'Devices', show: showDevices }, 'summary');
HM.addStep({ id: 'history', title: 'CSV history (after saving)', show: showImports });
$('add-device').addEventListener('click', addDevice);
$('csv-file').addEventListener('change', readFile);
