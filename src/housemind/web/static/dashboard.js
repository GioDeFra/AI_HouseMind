// The home and its plan for everyone in the family (HOUSE-111), in the look of the first prototype (HOUSE-126): the
// home now, the saving, consumption and production of the last 24 hours, the plan of each device, the forecasts with
// their band, the advice and the assistant.
'use strict';

const $ = (id) => document.getElementById(id);
const NAMES = { consumption: 'Consumption', pv: 'Solar', heat_pump: 'Heat pump' };
const COLOURS = ['--s-hp', '--s-wh', '--s-cycles', '--s-dehum', '--s-base', '--s-grid'];  // one per device, in order
const num = (v, digits = 0) => (v === null || v === undefined || Number.isNaN(v) ? '–' : Number(v).toFixed(digits));
const kw = (v) => `${num(v, 1)} kW`;
// the currency of the tariff and the unit system of the home, from the plan (HOUSE-145)
const home = { currency: 'EUR', units: 'metric' };
const SYMBOLS = { EUR: '€', USD: '$', GBP: '£', JPY: '¥', INR: '₹', AUD: 'A$', CAD: 'C$' };
const euro = (v) => (v === null || v === undefined ? '–' : `${v < 0 ? '−' : ''}${SYMBOLS[home.currency] || `${home.currency} `}${Math.abs(v).toFixed(2)}`);
const imperial = () => home.units === 'imperial';
const deg = (c, digits = 1) => (imperial() ? num(c * 9 / 5 + 32, digits) : num(c, digits));  // a temperature, no unit
const degUnit = () => (imperial() ? '°F' : '°C');
const delta = (c) => (imperial() ? num(c * 9 / 5, 1) : c);  // a difference of temperature
const clamp = (v, low = 0, high = 1) => Math.min(high, Math.max(low, v));
const sum = (values) => values.reduce((a, b) => a + (b || 0), 0);
const label = (id) => String(id).replaceAll('_', ' ');
let current = {};
// the power measured now (HOUSE-150): of the home, of the sun and of each device with a power sensor, in kW
const measured = (key) => { const live = current.live || {}; return live.error ? null : live[key] ?? null; };
const measuredOf = (id) => { const live = current.live || {}; return live.error || !live.devices ? null : live.devices[id] ?? null; };

function esc(text) {
  const box = document.createElement('div');
  box.textContent = text;
  return box.innerHTML.replaceAll('"', '&quot;');
}

function when(iso, withDay = true) {
  const date = new Date(iso);
  const hour = date.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
  return withDay ? `${date.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })}, ${hour}` : hour;
}

function failed(part) {
  return part && part.error ? `<p class="empty">Not available now: ${esc(part.error)}</p>` : null;
}

// --- the scene: the home now ---------------------------------------------------------------------------------------
const SKY = [ // hour, top colour, horizon colour
  [0, '#0a1230', '#1a2550'], [5, '#0a1230', '#1f2b5a'], [6.3, '#3b4b86', '#f6b27a'], [8, '#3f8fdc', '#bfe4f5'],
  [17, '#3f8fdc', '#cfe9f5'], [19.8, '#4a3a7a', '#f28f5f'], [21.2, '#0f1838', '#2a2a5e'], [24, '#0a1230', '#1a2550'],
];
const hexMix = (a, b, share) => {
  const parts = (color) => (color.startsWith('#') ? [0, 1, 2].map((i) => parseInt(color.slice(1 + 2 * i, 3 + 2 * i), 16)) : color.match(/[\d.]+/g).map(Number));
  const pa = parts(a), pb = parts(b);
  return `rgb(${[0, 1, 2].map((i) => Math.round(pa[i] + (pb[i] - pa[i]) * share)).join(' ')})`;
};

function panels() {
  const out = [];
  const edge = (y) => { const share = (y - 160) / 66; return [442 - 42 * share, 598 + 42 * share]; };
  for (let r = 0; r < 2; r++) {
    const y0 = 168 + r * 28, y1 = y0 + 25;
    const [a0, b0] = edge(y0), [a1, b1] = edge(y1);
    for (let c = 0; c < 6; c++) {
      const at = (left, right, k) => left + (right - left) * k;
      const k0 = (c + 0.04) / 6, k1 = (c + 0.96) / 6;
      out.push(`<polygon class="module" points="${at(a0, b0, k0)},${y0} ${at(a0, b0, k1)},${y0} ${at(a1, b1, k1)},${y1} ${at(a1, b1, k0)},${y1}"/>`);
    }
  }
  return out.join('');
}

const chip = (id, x, y) => `<g id="${id}" class="chip-group" data-x="${x}" data-y="${y}" transform="translate(${x} ${y})"><rect class="chip" y="-23" height="46" rx="14"/>
  <circle class="chip-dot" r="5"/><text class="chip-label" y="-5"></text><text class="chip-value" y="15"></text></g>`;
const flowPath = (id, d) => `<path class="flow" id="${id}" d="${d}"/><g class="arrows" id="${id}Arrows">${[0, 1, 2].map((k) =>
  `<path class="arrow" d="M-7 -6 L3 0 L-7 6"><animateMotion dur="1.8s" begin="${(-0.6 * k).toFixed(1)}s" repeatCount="indefinite" rotate="auto" path="${d}"/></path>`).join('')}</g>`;

function buildScene() {
  const stars = [[90, 60], [180, 110], [260, 50], [350, 95], [640, 60], [720, 110], [800, 45], [900, 90], [950, 150], [50, 150], [470, 40], [560, 90]];
  const cloud = (id, x, y, scale) => `<g class="cloud" id="${id}" style="--x:${x}px;--y:${y}px;--scale:${scale}"><ellipse cx="0" cy="0" rx="62" ry="20"/><ellipse cx="-26" cy="-12" rx="28" ry="18"/><ellipse cx="18" cy="-18" rx="36" ry="24"/></g>`;
  $('scene').innerHTML = `<svg viewBox="0 0 1000 440" preserveAspectRatio="xMidYMax slice" role="img" aria-labelledby="sceneTitle">
    <title id="sceneTitle">The home now</title>
    <defs>
      <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop id="skyTop" offset="0"/><stop id="skyLow" offset="0.85"/></linearGradient>
      <radialGradient id="glow"><stop offset="0" stop-color="#fff3c4" stop-opacity="0.9"/><stop offset="0.3" stop-color="#ffd76a" stop-opacity="0.45"/><stop offset="1" stop-color="#ffd76a" stop-opacity="0"/></radialGradient>
      <linearGradient id="wall" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#f6f1e7"/><stop offset="1" stop-color="#e2d9c8"/></linearGradient>
      <linearGradient id="roof" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#4b4f5c"/><stop offset="1" stop-color="#363945"/></linearGradient>
    </defs>
    <rect width="1000" height="440" fill="url(#sky)"/>
    <g id="stars">${stars.map(([x, y], i) => `<circle cx="${x}" cy="${y}" r="${i % 3 ? 1.2 : 1.8}" fill="#fff"/>`).join('')}</g>
    <g id="sunGroup"><circle r="110" fill="url(#glow)"/><circle r="26" fill="#ffe08a"/></g>
    <g id="moonGroup"><circle r="22" fill="#e8ecf8"/><circle cx="9" cy="-5" r="19" id="moonCut"/></g>
    <g id="clouds">${cloud('c1', 190, 110, 1.15)}${cloud('c2', 640, 80, 0.9)}</g>
    <path d="M0 330 C150 270 300 300 450 320 S800 260 1000 320 V440 H0Z" fill="#6fa77c"/>
    <path d="M0 362 C200 345 400 372 600 360 S850 350 1000 366 V440 H0Z" fill="#4f8a5f"/>
    <g fill="#3c7350"><circle cx="150" cy="300" r="36"/><circle cx="118" cy="322" r="26"/><circle cx="182" cy="322" r="26"/></g><rect x="145" y="326" width="10" height="38" fill="#5a4636"/>
    <g fill="#3c7350"><circle cx="795" cy="322" r="24"/><circle cx="775" cy="336" r="17"/><circle cx="815" cy="336" r="17"/></g><rect x="791" y="340" width="7" height="24" fill="#5a4636"/>
    <g fill="none" stroke="#59606f" stroke-width="3" stroke-linejoin="round"><path d="M880 368 L898 196 L916 368 M886 310 H910 M890 262 H906 M872 220 H924 M878 240 H918 M886 310 L906 262 M910 310 L890 262"/></g>
    <rect x="404" y="226" width="232" height="140" fill="url(#wall)"/>
    <polygon points="384,230 442,156 598,156 656,230" fill="url(#roof)"/>
    ${panels()}
    <rect x="498" y="302" width="44" height="64" rx="3" fill="#7a5c43"/><circle cx="534" cy="336" r="2.5" fill="#e6c88a"/>
    <g id="heatPumpUnit" class="unit" tabindex="0" role="button" aria-label="Heat pump"><title id="heatPumpTitle">Heat pump</title><g transform="translate(700 366) scale(1.4) translate(-676 -366)"><rect x="648" y="326" width="56" height="40" rx="4" fill="#d9dde3"/><circle cx="676" cy="346" r="14" fill="#aab2bd"/><g class="fan" id="fan"><path d="M676 334 L681 346 L676 358 L671 346Z M664 346 L676 341 L688 346 L676 351Z" fill="#59606f"/></g><rect id="heatPumpRing" x="644" y="322" width="64" height="48" rx="7" fill="none" stroke-width="3"/></g></g>
    <g id="carUnit"><path d="M214 366 V350 Q214 342 222 340 L240 322 Q244 318 252 318 H284 Q292 318 296 324 L310 340 Q320 342 320 350 V366 Z" fill="#5d7fa8"/><path d="M246 324 H264 V338 H234Z M270 324 H286 L298 338 H270Z" fill="#c9daea"/><circle cx="238" cy="366" r="9" fill="#23262e"/><circle cx="298" cy="366" r="9" fill="#23262e"/><path id="carBolt" d="M268 346 L262 356 H267 L265 364 L272 352 H267Z" fill="#ffe08a"/></g>
    <g id="batteryUnit"><rect x="336" y="290" width="44" height="76" rx="6" fill="#2d3340"/><rect x="342" y="296" width="32" height="64" rx="3" fill="#191d26"/><path d="M360 318 L352 332 H358 L356 342 L364 328 H358Z" fill="#fff"/></g>
    <rect id="night" width="1000" height="440" fill="#070b20"/>
    <rect id="w1" x="424" y="246" width="56" height="44" rx="3"/><rect id="w2" x="560" y="246" width="56" height="44" rx="3"/>
    <path d="M452 246 V290 M424 268 H480 M588 246 V290 M560 268 H616" stroke="#6b6355" stroke-width="2"/>
    ${flowPath('fSunHome', 'M520 224 V302')}
    ${flowPath('fHomeBattery', 'M500 342 C450 356 420 340 382 332')}
    ${flowPath('fBatteryHome', 'M382 332 C420 340 450 356 500 342')}
    ${flowPath('fHomeCar', 'M404 360 C380 372 350 372 322 360')}
    ${flowPath('fHomePump', 'M636 346 C642 348 648 350 655 352')}
    ${flowPath('fGridHome', 'M898 214 C820 190 700 200 640 232')}
    ${flowPath('fHomeGrid', 'M640 232 C700 200 820 190 898 214')}
    ${chip('chipSun', 520, 122)}${chip('chipHome', 560, 398)}${chip('chipBattery', 358, 254)}${chip('chipClimate', 760, 262)}${chip('chipCar', 228, 304)}
  </svg>`;
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) $('scene').querySelector('svg').pauseAnimations();
  ['night', 'stars', 'moonGroup'].forEach((id) => { $(id).style.opacity = 0; });  // no fade from night when the page opens
}

function setFlow(id, power, color) {
  const on = power > 0.05;
  const path = $(id), arrows = $(`${id}Arrows`);
  path.classList.toggle('on', on);
  path.style.stroke = color;
  arrows.style.display = on ? '' : 'none';
  arrows.style.fill = color;
}

function setChip(id, name, value, color, visible = true) {
  const group = $(id);
  group.style.display = visible ? '' : 'none';
  if (!visible) return;
  const labelText = group.querySelector('.chip-label'), valueText = group.querySelector('.chip-value');
  labelText.textContent = name;
  valueText.textContent = String(value).replace(/[A-Za-z]+/g, (w) => (/^(kW|kWh|W)$/.test(w) ? w : w.toUpperCase()));  // OFF NOW, 0.9 kW NOW
  const width = Math.max(labelText.getComputedTextLength(), valueText.getComputedTextLength()) + 44;
  const rect = group.querySelector('.chip');
  rect.setAttribute('x', -width / 2);
  rect.setAttribute('width', width);
  group.querySelector('.chip-dot').setAttribute('cx', -width / 2 + 16);
  group.querySelector('.chip-dot').style.fill = color;
  labelText.setAttribute('x', -width / 2 + 28);
  valueText.setAttribute('x', -width / 2 + 28);
}

// The chips stay inside the part of the scene the screen shows (the picture is cut at the sides on a narrow screen)
// and never on one another: each is moved in from the edge, then down or up from the ones already placed (HOUSE-149).
function placeChips() {
  const svg = $('scene').querySelector('svg');
  const box = svg.getBoundingClientRect();
  if (!box.width) return;
  const scale = Math.max(box.width / 1000, box.height / 440);
  const shownWidth = box.width / scale, left = (1000 - shownWidth) / 2, right = left + shownWidth;
  const placed = [];
  for (const id of ['chipSun', 'chipBattery', 'chipHome', 'chipClimate', 'chipCar']) {
    const group = $(id);
    if (!group || group.style.display === 'none') continue;
    const width = Number(group.querySelector('.chip').getAttribute('width')) || 120;
    let x = Number(group.dataset.x), y = Number(group.dataset.y);
    x = Math.min(Math.max(x, left + width / 2 + 8), right - width / 2 - 8);
    const hits = (cx, cy) => placed.some((p) => Math.abs(p.x - cx) < (p.w + width) / 2 + 6 && Math.abs(p.y - cy) < 52);
    for (const dy of [0, -54, 54, -108, 108]) {
      if (!hits(x, y + dy) && y + dy > 28 && y + dy < 412) { y += dy; break; }
    }
    placed.push({ x, y, w: width });
    group.setAttribute('transform', `translate(${x} ${y})`);
  }
}

function renderScene(data) {
  // The sky follows the clock; the chips show the latest hour measured by Home Assistant and the battery as planned
  // for this hour.
  const now = new Date();
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-GB', { hour: 'numeric', minute: 'numeric', hourCycle: 'h23', timeZone: home.timezone || undefined })
    .formatToParts(now).map((p) => [p.type, p.value]));
  const hour = Number(parts.hour) + Number(parts.minute) / 60;
  const k = SKY.findIndex((row, i) => hour >= row[0] && hour < SKY[i + 1][0]);
  const share = (hour - SKY[k][0]) / (SKY[k + 1][0] - SKY[k][0]);
  const arc = clamp((hour - 5.6) / 15);
  const daylight = clamp(Math.sin(Math.PI * arc) * 2.2);
  const up = hour > 5.6 && hour < 20.6;
  $('moonCut').setAttribute('fill', hexMix(SKY[k][1], SKY[k + 1][1], share));
  $('sunGroup').setAttribute('transform', `translate(${100 + 800 * arc} ${330 - 270 * Math.sin(Math.PI * arc)})`);
  $('sunGroup').style.opacity = up ? 1 : 0;
  const moon = clamp((hour >= 20.6 ? hour - 20.6 : hour + 3.4) / 9);
  $('moonGroup').setAttribute('transform', `translate(${180 + 640 * moon} ${250 - 190 * Math.sin(Math.PI * moon)})`);
  $('moonGroup').style.opacity = up ? 0 : 1;
  $('stars').style.opacity = 1 - daylight;
  $('night').style.opacity = 0.62 * (1 - daylight);
  $('skyTop').setAttribute('stop-color', hexMix(SKY[k][1], SKY[k + 1][1], share));
  $('skyLow').setAttribute('stop-color', hexMix(SKY[k][2], SKY[k + 1][2], share));
  $('clouds').style.opacity = 0.6;
  // nobody home: the windows stay unlit (HOUSE-156)
  const nobody = Boolean(data.awayState && data.awayState.away);
  ['w1', 'w2'].forEach((id) => $(id).setAttribute('fill', nobody ? '#5d6b77' : hexMix('#9db6c9', '#ffd27a', clamp(1 - daylight * 1.3))));

  const today = data.today || {};
  const last = (list) => (list && list.length ? list[list.length - 1].kw : null);
  // the power now when the sensors read it, else the last hour measured
  const pvNow = measured('pv'), useNow = measured('consumption');
  const pv = pvNow ?? last(today.pv), use = useNow ?? last(today.consumption);
  const plan = (data.plan || {}).plan;
  const battery = plan && plan.devices && plan.devices.battery ? plan.devices.battery[0] : null;
  const soc = plan && plan.soc_kwh && plan.soc_kwh.length ? plan.soc_kwh[0] : null;
  // only what the plan moves: a battery, a car; the heat pump also when it can be switched to managed (HOUSE-150)
  const devices = (data.plan || {}).home_devices || [];
  const step = (device) => (device && plan && plan.devices && plan.devices[device.id] ? plan.devices[device.id][0] : null);
  const planned = (kind) => devices.find((d) => d.kind === kind && step(d) !== null);
  const power = (device, planKw) => { const now = measuredOf(device.id); return now ?? planKw ?? 0; };
  const powerText = (device, planKw, idle) => {
    const now = measuredOf(device.id);
    if (now !== null) return now > 0.05 ? `${kw(now)} now` : `${idle} now`;
    return planKw === null ? 'not in the plan' : planKw > 0.05 ? `${kw(planKw)} planned` : idle;
  };
  $('batteryUnit').style.display = battery !== null ? '' : 'none';
  const climate = data.climate;
  const pump = planned('heat_pump') || (climate && devices.find((d) => d.id === climate.device));
  const pumpKw = step(pump);
  $('heatPumpUnit').style.display = pump ? '' : 'none';
  $('fan').classList.toggle('spin', Boolean(pump) && power(pump, pumpKw) > 0.05);
  setFlow('fHomePump', pump ? power(pump, pumpKw) : 0, '#eb6834');
  $('heatPumpUnit').classList.toggle('managed', Boolean(climate && climate.mode === 'managed'));
  $('heatPumpUnit').classList.toggle('clickable', Boolean(climate && data.admin));
  $('chipClimate').classList.toggle('clickable', Boolean(climate && data.admin));
  $('heatPumpTitle').textContent = !climate || !data.admin ? 'Heat pump'
    : climate.mode === 'managed' ? 'Heat pump managed by HouseMind: press to leave it to its thermostat'
      : climate.can_manage ? 'Heat pump on its thermostat: press to let HouseMind manage it'
        : 'Heat pump on its thermostat: managing it needs an indoor temperature sensor';
  setChip('chipClimate', climate && climate.mode === 'managed' ? 'CLIMATE · MANAGED' : 'CLIMATE · THERMOSTAT',
    pump ? powerText(pump, pumpKw, 'off') : '', '#eb6834', Boolean(pump));
  const car = planned('ev_charger'), carKw = step(car), carPower = car ? power(car, carKw) : 0;
  $('carUnit').style.display = car ? '' : 'none';
  $('carBolt').style.display = carPower > 0.05 ? '' : 'none';
  setFlow('fHomeCar', carPower, '#5d7fa8');
  setChip('chipCar', carPower > 0.05 ? 'CAR · CHARGING' : 'CAR', car ? powerText(car, carKw, 'not charging') : '', '#5d7fa8', Boolean(car));
  const sun = '#ffb627', green = '#35c46a';
  setFlow('fSunHome', pv || 0, sun);
  setFlow('fHomeBattery', Math.max(battery || 0, 0), green);
  setFlow('fBatteryHome', Math.max(-(battery || 0), 0), green);
  // the grid: what the home takes or gives back, after the sun and the battery (HOUSE-152)
  const grid = use === null ? 0 : use - (pv || 0) + (battery || 0);
  setFlow('fGridHome', Math.max(grid, 0), '#9aa3b2');
  setFlow('fHomeGrid', Math.max(-grid, 0), sun);
  setChip('chipSun', pvNow !== null ? 'SUN · NOW' : 'SUN · LAST HOUR', pv === null ? '–' : kw(pv), sun, pv !== null);
  setChip('chipHome', useNow !== null ? 'HOME · NOW' : 'HOME · LAST HOUR', use === null ? '–' : kw(use), '#ffffff', use !== null);
  setChip('chipBattery', battery > 0.05 ? 'BATTERY · CHARGING' : battery < -0.05 ? 'BATTERY · IN USE' : 'BATTERY',
    `${soc === null ? '' : `${num(soc, 1)} kWh`}${battery > 0.05 ? ` · +${kw(battery)}` : battery < -0.05 ? ` · ${kw(-battery)}` : ''}` || 'idle', green, battery !== null);
  placeChips();

  $('clockTime').textContent = now.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: home.timezone || undefined });
  $('clockDay').textContent = now.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long', timeZone: home.timezone || undefined });
  const lines = [];
  if (use !== null) lines.push(`${useNow !== null ? 'Now the home uses' : 'In the last hour the home used'} ${kw(use)}${pv ? `, ${kw(pv)} from the sun` : ''}.`);
  const running = devices.map((d) => [d, measuredOf(d.id)]).filter(([, value]) => value !== null && value > 0.05);
  if (running.length) lines.push(`Using power now: ${running.map(([d, value]) => `<b>${esc(label(d.id))}</b> ${kw(value)}`).join(', ')}.`);
  if (battery > 0.05) lines.push(`The battery is planned to charge (${kw(battery)}).`);
  else if (battery < -0.05) lines.push(`The battery is planned to run the home (${kw(-battery)}).`);
  const c = (data.plan || {}).comfort;
  if (c && c.temperature !== null && c.temperature !== undefined) lines.push(`Indoors ${deg(c.temperature)} ${degUnit()}${c.humidity !== null && c.humidity !== undefined ? ` and ${Math.round(c.humidity)} % humidity` : ''}.`);
  if (data.awayState && data.awayState.away) lines.push(`Nobody is home${data.awayState.manual ? ' (set by hand)' : ''}: the comfort band is wider.`);
  if (plan && plan.fallback) lines.push(`Safe plan: ${esc(plan.reason)}`);
  $('story').innerHTML = lines.map((line) => `<p>${line}</p>`).join('');
}

// --- charts ---------------------------------------------------------------------------------------------------------
function tip(event, title, rows) {
  const box = $('tooltip');
  box.innerHTML = `<b>${esc(title)}</b>${rows.map(([a, b]) => `<div><span>${esc(a)}</span><span>${esc(b)}</span></div>`).join('')}`;
  box.hidden = false;
  const room = box.getBoundingClientRect();
  box.style.left = `${Math.max(8, Math.min(event.clientX + 14, innerWidth - room.width - 8))}px`;
  box.style.top = `${Math.max(8, Math.min(event.clientY + 14, innerHeight - room.height - 8))}px`;
}

function hover(box, rows, left, band, show) {
  const hit = box.querySelector('.hit-area'), cross = box.querySelector('.cross');
  const move = (event) => {
    const rect = box.querySelector('svg').getBoundingClientRect();
    const i = Math.max(0, Math.min(rows.length - 1, Math.floor((event.clientX - rect.left - left) / band)));
    if (cross) { cross.setAttribute('x1', left + band * (i + 0.5)); cross.setAttribute('x2', left + band * (i + 0.5)); cross.setAttribute('visibility', 'visible'); }
    show(event, i);
  };
  hit.addEventListener('pointermove', move);
  hit.addEventListener('pointerdown', move);
  hit.addEventListener('pointerleave', () => { $('tooltip').hidden = true; if (cross) cross.setAttribute('visibility', 'hidden'); });
}

function chart(box, rows, { stack = [], lines = [], band = null, unit = 'kW', name }) {
  // Hours on the horizontal axis; stacked bars, lines with a light area, an optional band from low to high.
  const width = Math.max(box.clientWidth, 280), height = width < 500 ? 190 : 230;
  const left = 34, right = 8, top = 10, bottom = 22;
  const values = rows.flatMap((r) => [stack.reduce((s, { key }) => s + Math.max(r[key] || 0, 0), 0), ...lines.map(({ key }) => r[key] || 0), band ? r[band.high] || 0 : 0]);
  const topValue = Math.max(1, Math.ceil(Math.max(...values) / 2) * 2);
  // a battery that runs the home is negative: the axis goes below zero only then
  const lowValue = Math.min(0, Math.floor(Math.min(...rows.flatMap((r) => lines.map(({ key }) => r[key] || 0))) / 2) * 2);
  const slot = (width - left - right) / Math.max(rows.length, 1);
  const barWidth = Math.min(18, slot * 0.68);
  const y = (v) => top + (height - top - bottom) * (topValue - v) / (topValue - lowValue);
  const x = (i) => left + slot * (i + 0.5);
  let bars = '';
  rows.forEach((r, i) => {
    let level = 0;
    const visible = stack.filter(({ key }) => (r[key] || 0) > 0.005);
    visible.forEach(({ key, color }, n) => {
      const last = n === visible.length - 1;
      const to = y(level + r[key]), h = Math.max(y(level) - to - (last ? 0 : 2), 0.5);
      const X = x(i) - barWidth / 2, Y = to + (last ? 0 : 2), radius = last ? Math.min(4, h, barWidth / 2) : 0;
      bars += `<path fill="var(${color})" d="M${X} ${Y + h} V${Y + radius} Q${X} ${Y} ${X + radius} ${Y} H${X + barWidth - radius} Q${X + barWidth} ${Y} ${X + barWidth} ${Y + radius} V${Y + h} Z"/>`;
      level += r[key];
    });
  });
  const ticks = [];
  for (let v = lowValue; v <= topValue; v += topValue - lowValue <= 4 ? 1 : 2) ticks.push(v);
  const grid = ticks.map((v) => `<line class="grid-line" x1="${left}" x2="${width - right}" y1="${y(v)}" y2="${y(v)}"/><text class="axis" x="${left - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`).join('');
  const every = width < 500 ? 6 : 3;
  const labels = rows.map((r, i) => (i % every === 0 ? `<text class="axis" x="${x(i)}" y="${height - 6}" text-anchor="middle">${when(r.time, false)}</text>` : '')).join('');
  const path = (key) => rows.map((r, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(r[key] || 0).toFixed(1)}`).join(' ');
  const area = band ? `<path d="${rows.map((r, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(r[band.high] || 0).toFixed(1)}`).join(' ')} ${rows.map((r, i) => [i, r]).reverse().map(([i, r]) => `L${x(i).toFixed(1)} ${y(r[band.low] || 0).toFixed(1)}`).join(' ')} Z" fill="var(${band.color})" opacity="0.16"/>` : '';
  const drawn = lines.map(({ key, color, fill }) => `${fill ? `<path d="${path(key)} L${x(rows.length - 1)} ${y(0)} L${x(0)} ${y(0)} Z" fill="var(${color})" opacity="0.2"/>` : ''}<path d="${path(key)}" fill="none" stroke="var(${color})" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`).join('');
  box.innerHTML = `<svg viewBox="0 0 ${width} ${height}" height="${height}" role="img" aria-label="${esc(name)}">
    ${grid}${area}${bars}${drawn}${labels}<text class="axis" x="${left}" y="${top - 1}">${unit}</text>
    <line class="cross" y1="${top}" y2="${height - bottom}" visibility="hidden"/>
    <rect class="hit-area" x="${left}" y="0" width="${width - left - right}" height="${height}" fill="transparent"/></svg>`;
  return { left, band: slot };
}

function renderToday(data) {
  const box = $('today'), today = data.today || {};
  $('todayLegend').innerHTML = '<span><i style="background:var(--s-base)"></i>Consumption</span><span><i class="line" style="background:var(--s-sun)"></i>Solar</span>';
  const down = failed(today);
  if (down || !(today.consumption || []).length) {
    box.innerHTML = down || '<p class="empty">No readings in the last 24 hours.</p>';
    $('todayTotal').innerHTML = '';
    return;
  }
  const pv = Object.fromEntries((today.pv || []).map((p) => [p.start, p.kw]));
  const rows = today.consumption.map((p) => ({ time: p.start, use: p.kw, pv: pv[p.start] }));
  $('todayTotal').innerHTML = `<b>${num(sum(rows.map((r) => r.use)), 1)} kWh</b><span>used · ${num(sum(rows.map((r) => r.pv)), 1)} kWh from the sun</span>`;
  const drawn = chart(box, rows, { stack: [{ key: 'use', color: '--s-base' }], lines: [{ key: 'pv', color: '--s-sun', fill: true }], name: 'Consumption and production in the last 24 hours' });
  hover(box, rows, drawn.left, drawn.band, (event, i) => tip(event, when(rows[i].time), [['Consumption', kw(rows[i].use)], ['Solar', kw(rows[i].pv)]]));
}

function renderPlan(data) {
  const plan = data.plan || {}, p = plan.plan;
  const box = $('plan');
  if (failed(plan) || !p) {
    box.innerHTML = failed(plan) || '<p class="empty">No plan yet.</p>';
    $('planLegend').innerHTML = ''; $('soc').innerHTML = ''; $('table').innerHTML = '';
    return;
  }
  const devices = Object.keys(p.devices).filter((d) => d !== 'battery');
  const stack = devices.map((d, k) => ({ key: d, name: label(d), color: COLOURS[k % COLOURS.length] }));
  const battery = p.devices.battery;
  const rows = p.hours.map((time, i) => ({ time, ...Object.fromEntries(Object.entries(p.devices).map(([d, values]) => [d, values[i]])), soc: (p.soc_kwh || [])[i] }));
  $('planLegend').innerHTML = stack.map(({ name, color }) => `<span><i style="background:var(${color})"></i>${esc(name)}</span>`).join('')
    + (battery ? '<span><i class="line" style="background:var(--s-battery)"></i>Battery, + charging</span>' : '');
  const drawn = chart(box, rows, { stack, lines: battery ? [{ key: 'battery', color: '--s-battery' }] : [], name: 'Plan of the devices over the next 24 hours' });
  hover(box, rows, drawn.left, drawn.band, (event, i) => tip(event, when(rows[i].time),
    [...stack.map(({ key, name }) => [name, kw(rows[i][key])]), ...(battery ? [['Battery', kw(rows[i].battery)]] : [])]));
  if (p.fallback) box.insertAdjacentHTML('beforeend', `<p class="hint">Safe plan: ${esc(p.reason)}</p>`);
  if ((p.soc_kwh || []).length) {
    const drawnSoc = chart($('soc'), rows, { lines: [{ key: 'soc', color: '--s-battery', fill: true }], unit: 'kWh', name: 'Battery charge over the next 24 hours' });
    hover($('soc'), rows, drawnSoc.left, drawnSoc.band, (event, i) => tip(event, when(rows[i].time), [['Battery', `${num(rows[i].soc, 1)} kWh`]]));
  } else $('soc').innerHTML = '<p class="empty">No battery in the plan.</p>';
  const head = ['Hour', ...Object.keys(p.devices).map(label), ...((p.soc_kwh || []).length ? ['Battery kWh'] : [])];
  $('table').innerHTML = `<table><thead><tr>${head.map((h) => `<th scope="col">${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows.map((r) => `<tr><td>${when(r.time)}</td>${Object.keys(p.devices).map((d) => `<td>${num(r[d], 2)}</td>`).join('')}${(p.soc_kwh || []).length ? `<td>${num(r.soc, 1)}</td>` : ''}</tr>`).join('')}</tbody></table>`;
}

function renderForecasts(data) {
  const part = data.forecasts || {};
  const forecasts = part.forecasts || {};
  const area = $('forecasts');
  if (failed(part)) { area.innerHTML = failed(part); return; }
  if (!Object.keys(forecasts).length) { area.innerHTML = '<p class="empty">No forecasts yet.</p>'; return; }
  area.innerHTML = Object.keys(forecasts).map((q) => `<h3>${esc(NAMES[q] || q)} <span class="tag">${forecasts[q].source === 'baseline' ? 'baseline rule' : 'model'}</span></h3><div class="chart" id="forecast-${q}"></div>`).join('');
  Object.entries(forecasts).forEach(([q, f]) => {
    const colour = q === 'pv' ? '--s-sun' : q === 'heat_pump' ? '--s-hp' : '--s-base';
    const rows = f.steps.map((s) => ({ time: s.valid_at, p10: s.p10, p50: s.p50, p90: s.p90 }));
    const box = $(`forecast-${q}`);
    const drawn = chart(box, rows, { lines: [{ key: 'p50', color: colour }], band: { low: 'p10', high: 'p90', color: colour }, name: `${NAMES[q] || q} forecast` });
    hover(box, rows, drawn.left, drawn.band, (event, i) => tip(event, when(rows[i].time), [['Median', kw(rows[i].p50)], ['10th–90th', `${num(rows[i].p10, 1)}–${num(rows[i].p90, 1)} kW`]]));
  });
}

// --- your home: the devices in their rooms (HOUSE-126) -----------------------------------------------------------------
// Rooms and floors are the ones the family set for each device in the setup; a device without one stays in a room
// of its own, named so, until they are set. The rooms are laid out in a grid: the map shows where, not how big.
const NO_ROOM = 'Room not set';
const NO_FLOOR = 'Floor not set';
let shownFloor = 0;

const glyphOf = HMap.glyphOf;

function liveState(device, plan) {
  const now = measuredOf(device.id);
  if (now !== null && device.kind !== 'battery') {  // the power measured now wins over the plan (HOUSE-150)
    return { on: now > 0.05, kw: Math.max(now, 0), text: now > 0.05 ? `${kw(now)} now` : 'off now', unmanaged: Boolean(device.left_alone) };
  }
  if (device.left_alone) return { on: false, kw: 0, text: 'on its own control', unmanaged: true };
  const p = plan && plan.plan;
  const value = p && p.devices[device.id] ? p.devices[device.id][0] : null;
  if (value === null) return { on: false, kw: 0, text: p ? 'not in the plan' : 'no plan yet' };
  if (device.kind === 'battery') {
    const level = (p.soc_kwh || []).length ? `${num(p.soc_kwh[0], 1)} kWh` : '';
    return { on: Math.abs(value) > 0.05, kw: 0, text: [level, value > 0.05 ? 'charging' : value < -0.05 ? 'in use' : ''].filter(Boolean).join(' · ') || 'idle' };
  }
  return value > 0.05 ? { on: true, kw: value, text: `${kw(value)} planned` } : { on: false, kw: 0, text: 'off' };
}

function renderMap(data) {
  const plan = data.plan || {};
  const devices = plan.home_devices || [];
  if (!devices.length) {
    $('floorTabs').innerHTML = ''; $('mapLive').innerHTML = '';
    $('map').innerHTML = `<p class="empty" style="padding:16px">${failed(plan) ? 'Not available now.' : 'No devices in the home file.'}</p>`;
    return;
  }
  if (plan.map) { drawnMap(plan, devices); return; }
  const floors = [...new Set(devices.map((d) => d.floor || NO_FLOOR))];
  shownFloor = Math.min(shownFloor, floors.length - 1);
  $('floorTabs').innerHTML = floors.map((name, i) => `<button type="button" role="tab" class="floor-tab ${i === shownFloor ? 'on' : ''}" data-floor="${i}" aria-selected="${i === shownFloor}">
    ${esc(name)}<span>${devices.filter((d) => (d.floor || NO_FLOOR) === name).length}</span></button>`).join('');
  const here = devices.filter((d) => (d.floor || NO_FLOOR) === floors[shownFloor]);
  const rooms = [...new Set(here.map((d) => d.room || NO_ROOM))].map((name) => ({ name, devices: here.filter((d) => (d.room || NO_ROOM) === name) }));
  const width = 1100, pad = 40, columns = Math.min(rooms.length, 3), cell = 170;
  const roomW = (width - 2 * pad) / columns;
  const perRow = Math.max(1, Math.floor((roomW - 40) / cell));
  let y = pad, markup = '';
  for (let r = 0; r < rooms.length; r += columns) {
    const row = rooms.slice(r, r + columns);
    const roomH = 80 + Math.max(...row.map((room) => Math.ceil(room.devices.length / perRow))) * 160;
    row.forEach((room, k) => {
      const x = pad + k * roomW;
      const load = sum(room.devices.map((d) => liveState(d, plan).kw));
      markup += `<g class="room"><rect class="floor" x="${x}" y="${y}" width="${roomW}" height="${roomH}"/>
        <rect x="${x}" y="${y}" width="${roomW}" height="${roomH}" fill="url(#planTiles)"/><rect class="walls" x="${x}" y="${y}" width="${roomW}" height="${roomH}"/>
        <text class="room-name" x="${x + 18}" y="${y + 34}">${esc(room.name.toUpperCase())}</text>
        <text class="room-load" x="${x + 18}" y="${y + 58}">${load > 0.05 ? `⚡ ${kw(load)}` : ''}</text></g>`;
      room.devices.forEach((d, i) => {
        const live = liveState(d, plan);
        const used = Math.min(room.devices.length, perRow);
        const dx = x + roomW / 2 + ((i % perRow) - (used - 1) / 2) * cell, dy = y + 120 + Math.floor(i / perRow) * 160;
        markup += `<g class="device-mark ${live.on ? 'running' : ''} ${live.unmanaged ? 'unmanaged' : ''}" transform="translate(${dx} ${dy})" role="img" aria-label="${esc(label(d.id))}: ${esc(live.text)}">
          <circle class="pulse" r="34"/><rect class="disc" x="-30" y="-30" width="60" height="60" rx="18"/>
          <g class="glyph">${glyphOf(d)}</g><circle class="dot" cx="24" cy="-24" r="7"/>
          <g class="label"><rect class="label-bg" rx="11" x="-76" y="38" width="152" height="42"/><text class="device-name" y="56">${esc(label(d.id))}</text><text class="device-state" y="72">${esc(live.text)}</text></g></g>`;
      });
    });
    y += roomH;
  }
  const height = y + pad;
  $('map').innerHTML = `<svg viewBox="0 0 ${width} ${height}" aria-label="Map of the home, ${esc(floors[shownFloor])}">
    <defs><pattern id="planGrid" width="20" height="20" patternUnits="userSpaceOnUse"><circle cx="10" cy="10" r="1.2" class="plan-grid"/></pattern>
      <pattern id="planTiles" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M40 0H0V40" fill="none" class="plan-tile"/></pattern></defs>
    <rect width="${width}" height="${height}" fill="url(#planGrid)"/>${markup}</svg>`;
  const running = devices.map((d) => [d, liveState(d, plan)]).filter(([, live]) => live.on);
  $('mapLive').innerHTML = running.length
    ? `<span class="live-dot"></span>Running now: ${running.map(([d, live]) => `<span class="live-chip">${esc(label(d.id))} <b>${esc(live.text)}</b>${floors.length > 1 ? ` <i>${esc(d.floor || NO_FLOOR)}</i>` : ''}</span>`).join('')}`
    : '<span class="live-dot off"></span>No device is using power now.';
}

function drawnMap(plan, devices) {
  // the map drawn in the setup (HOUSE-141): its floors and rooms, the devices where the family put them
  const floors = plan.map.floors;
  const byId = Object.fromEntries(devices.map((d) => [d.id, d]));
  shownFloor = Math.min(shownFloor, floors.length - 1);
  const floor = floors[shownFloor];
  $('floorTabs').innerHTML = floors.length < 2 ? '' : floors.map((f, i) => `<button type="button" role="tab" class="floor-tab ${i === shownFloor ? 'on' : ''}" data-floor="${i}" aria-selected="${i === shownFloor}">
    ${esc(f.name)}<span>${f.items.filter((it) => it.device).length || ''}</span></button>`).join('');
  const look = (item) => {
    const d = byId[item.device];
    if (!d) return { name: item.name || HMap.THINGS[item.thing] || 'Other', glyph: HMap.GLYPHS[item.thing] || HMap.GLYPHS.other, state: '', unmanaged: true };
    const live = liveState(d, plan);
    return { name: label(d.id), glyph: glyphOf(d), state: live.text, running: live.on, unmanaged: live.unmanaged };
  };
  const load = (room) => sum(floor.items.filter((it) => byId[it.device] && HMap.roomAt(floor, it.x, it.y) === room).map((it) => liveState(byId[it.device], plan).kw));
  const box = $('map');
  box.innerHTML = HMap.svg(floor, { look, load, label: `Map of the home, ${floor.name}` });
  HMap.settle(box, floor);
  const floorOf = Object.fromEntries(floors.flatMap((f) => f.items.filter((it) => it.device).map((it) => [it.device, f.name])));
  const running = devices.map((d) => [d, liveState(d, plan)]).filter(([, live]) => live.on);
  $('mapLive').innerHTML = running.length
    ? `<span class="live-dot"></span>Running now: ${running.map(([d, live]) => `<span class="live-chip">${esc(label(d.id))} <b>${esc(live.text)}</b>${floors.length > 1 && floorOf[d.id] ? ` <i>${esc(floorOf[d.id])}</i>` : ''}</span>`).join('')}`
    : '<span class="live-dot off"></span>No device is using power now.';
}

// --- rules of the home, as the plan keeps them -------------------------------------------------------------------------
const RULES = {
  battery_reserve: ['🔋', (p) => `Keep at least <b class="rule-value">${p.percent} %</b> in the battery`],
  comfort_heat: ['🌡️', (p) => `When heating, keep the home between <b class="rule-value">${deg(p.min_c, 0)}</b> and <b class="rule-value">${deg(p.max_c, 0)} ${degUnit()}</b>`],
  comfort_cool: ['❄️', (p) => `When cooling, keep the home between <b class="rule-value">${deg(p.min_c, 0)}</b> and <b class="rule-value">${deg(p.max_c, 0)} ${degUnit()}</b>`],
  away_widen: ['🏃', (p) => `With the home empty, widen the comfort band by <b class="rule-value">${delta(p.degrees)} ${degUnit()}</b>`],
  heat_pump_min_on: ['♨️', (p) => `Once on, run the heat pump at least <b class="rule-value">${p.hours} h</b>`],
  hot_water_ready: ['🚿', (p) => `Hot water ready at <b class="rule-value">${p.at}</b>`],
  max_delay: ['⏳', (p) => `Wait at most <b class="rule-value">${p.hours} h</b> before starting`],
  quiet_hours: ['🌙', (p) => `Never runs from <b class="rule-value">${p.from}</b> to <b class="rule-value">${p.to}</b>`],
  humidity_max: ['💧', (p) => `Keep the humidity under <b class="rule-value">${p.percent} %</b>`],
  ev_ready_by: ['🚗', (p) => `Car ready on weekdays at <b class="rule-value">${p.weekday}</b>, at weekends at <b class="rule-value">${p.weekend}</b>`],
  ev_min_charge: ['🔌', (p) => `Keep the car at least at <b class="rule-value">${p.percent} %</b>`],
  finish_by: ['🏁', (p) => `Finished by <b class="rule-value">${p.at}</b>`],
  temperature_window: ['🕒', (p) => `From <b class="rule-value">${p.from}</b> to <b class="rule-value">${p.to}</b>, keep the home between <b class="rule-value">${deg(p.min_c, 0)}</b> and <b class="rule-value">${deg(p.max_c, 0)} ${degUnit()}</b>`],
  battery_window: ['🔋', (p) => `From <b class="rule-value">${p.from}</b> to <b class="rule-value">${p.to}</b>, keep at least <b class="rule-value">${p.percent} %</b> in the battery`],
};

function renderRules(data) {
  const found = data.rules || {};
  if (found.error || !found.rules) {
    $('rulesStatus').textContent = found.error ? 'Not available now' : '';
    $('rules').innerHTML = `<li class="empty">${esc(found.error || 'No rules yet: they are set in the setup.')}</li>`;
    return;
  }
  const profile = (found.profiles || {})[found.profile] || found.profile;
  const level = (found.comfort_levels || {})[found.comfort_level] || found.comfort_level;
  $('rulesStatus').textContent = [profile && `Profile: ${profile}`, level && `comfort weight: ${level}`].filter(Boolean).join(' · ');
  const safe = (p) => Object.fromEntries(Object.entries(p || {}).map(([k, v]) => [k, esc(String(v))]));
  $('rules').innerHTML = found.rules.map((rule) => {
    const [icon, sentence] = RULES[rule.type] || ['•', () => esc(rule.type)];
    return `<li class="rule read-only"><span class="rule-icon" aria-hidden="true">${icon}</span><span class="rule-text"><b>${esc(label(rule.device || ''))}</b> · ${sentence(safe(rule.params))}</span></li>`;
  }).join('') || '<li class="empty">No rules.</li>';
}

// --- saving, comfort, advice --------------------------------------------------------------------------------------------
// the switches of the home (HOUSE-148, HOUSE-149): the night, for everyone, until the next wake-up of the home; the
// climate managed or only forecast, for the administrators, as in the setup
const homeTime = (iso) => new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: home.timezone || undefined });

function showSwitches(data) {
  const night = data.night, on = Boolean(night && !night.error && night.on);
  const button = $('nightButton');
  button.hidden = Boolean(!night || night.error);
  button.setAttribute('aria-pressed', String(on));
  button.textContent = on ? `Night until ${homeTime(night.until)}` : 'Night';
  button.title = 'Everyone is in bed: no noisy appliance and no message until the wake-up of the sleep schedule. Press again to end it.';
  const climate = data.climate, pump = $('climateButton');
  pump.hidden = !climate || !data.admin;
  if (climate) {
    pump.setAttribute('aria-pressed', String(climate.mode === 'managed'));
    pump.disabled = climate.mode !== 'managed' && !climate.can_manage;
    pump.title = pump.disabled ? 'Needs an indoor temperature sensor: add it in the setup.'
      : 'Managed: HouseMind sets the thermostat. Off: the heat pump keeps its own thermostat and HouseMind only forecasts it.';
  }
  // home empty (HOUSE-156): it follows the alarm or the people of Home Assistant, and a press holds it by hand
  const away = data.awayState = data.away && !data.away.error ? data.away : null, empty = Boolean(away && away.away);
  const awayButton = $('awayButton');
  awayButton.hidden = !away;
  awayButton.setAttribute('aria-pressed', String(empty));
  awayButton.textContent = `Home empty${away && away.manual ? ' · by hand' : ''}`;
  awayButton.title = away && away.has_source
    ? 'Follows the alarm or the people of Home Assistant. A press holds it by hand until they change.'
    : 'Press it when everybody leaves and again when someone is back: the plan widens the comfort band meanwhile, and with time the forecasts learn from it.';
  $('tabs').hidden = !data.admin;
  const notes = [];
  if (on) notes.push(`Good night: HouseMind keeps quiet until ${homeTime(night.until)}${home.timezone ? ` (time of the home)` : ''}.`);
  if (empty) notes.push(`Home empty${away.manual ? ', set by hand' : ''}: the comfort band is wider until someone is back.`);
  $('toggleNote').textContent = notes.join(' ');
}

function show(data) {
  home.timezone = data.timezone || null;
  // HOUSE-158: no plan yet because an imported history is still on its way, said plainly
  const t = data.taking_in && !data.taking_in.error ? data.taking_in.taking_in : null;
  $('taking-in').hidden = !t;
  if (t) $('taking-in').textContent = `⏳ HouseMind is taking in the imported history: about ${t.minutes_left} minutes `
    + 'still. The forecasts and the plan come once it is all in.';
  showSwitches(data);
  Object.assign(home, { currency: (data.plan || {}).currency || 'EUR', units: (data.plan || {}).units || 'metric' });
  const plan = data.plan || {};
  const p = plan.plan;
  const status = $('planStatus');
  status.className = `pill ${!p ? 'warn' : p.fallback ? 'warn' : 'ok'}`;
  status.textContent = !p ? 'No plan yet' : p.fallback ? 'Safe plan' : `Plan from ${when(p.hours[0], false)}`;
  $('saving-today').textContent = euro(plan.saving_today_eur);
  $('savings').innerHTML = [
    [euro(plan.saving_month_eur), 'Saving this month', 'by the hours HouseMind ran'],
    [euro(p ? p.saving_eur : null), 'Expected in the next 24 hours', 'against every device on its own control'],
    plan.comfort && plan.comfort.temperature !== null && plan.comfort.temperature !== undefined
      ? [`${deg(plan.comfort.temperature)} ${degUnit()}`, 'Indoors now', plan.comfort.low !== null && plan.comfort.low !== undefined ? `band ${deg(plan.comfort.low, 0)}–${deg(plan.comfort.high, 0)} ${degUnit()}` : '']
      : ['–', 'Indoors now', 'no indoor sensor'],
  ].map(([value, name, extra]) => `<div class="tile"><b>${value}</b><span>${name}</span><em>${esc(extra)}</em></div>`).join('');
  const c = plan.comfort;
  $('comfort').textContent = c
    ? [c.temperature !== null ? `Indoors ${deg(c.temperature)} ${degUnit()}` : '',
      c.low !== null && c.low !== undefined ? ` (band ${deg(c.low, 0)}–${deg(c.high, 0)} ${degUnit()})` : '',
      c.humidity !== null && c.humidity !== undefined ? `, humidity ${Math.round(c.humidity)} %` : ''].join('')
    : 'No indoor sensor.';
  const advice = (plan.advice || []).slice().sort((a, b) => ((a.at || '') < (b.at || '') ? -1 : 1));
  $('advice').innerHTML = advice.length
    ? advice.map((a) => `<li><span class="when">${a.at ? when(a.at, false) : ''}</span><span><span class="what">${esc(label(a.device || ''))}</span><span class="why">${esc(a.text)}</span></span></li>`).join('')
    : '<li class="empty" style="display:block">No advice for now.</li>';
  renderScene(data);
  renderToday(data);
  renderPlan(data);
  renderForecasts(data);
  renderMap(data);
  renderRules(data);
  // a study has waited a week and no PC is paired; closed with its ×, it stays closed in this browser (HOUSE-147)
  let closed = false;
  try { closed = localStorage.getItem('housemind-no-pc-closed') === '1'; } catch (e) { /* storage blocked: shown */ }
  $('no-pc').hidden = !data.no_pc || closed;
}

async function load() {
  try {
    const response = await fetch('api/dashboard');
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || response.statusText);
    $('message').hidden = true;
    current = data;
    show(data);
  } catch (e) {
    $('message').textContent = e.message;
    $('message').hidden = false;
  } finally {
    document.body.classList.remove('loading');
  }
}

// the assistant (HOUSE-112): the LLM the user set, or a plain answer from the plan
$('chat').addEventListener('submit', async (event) => {
  event.preventDefault();
  const question = $('question').value.trim();
  if (!question) return;
  const log = $('chat-log');
  const message = (kind, text) => { const item = document.createElement('div'); item.className = `msg ${kind}`; item.textContent = text; log.append(item); return item; };
  message('user', question);
  const answer = message('assistant thinking', '…');
  $('question').value = '';
  $('chat').querySelector('button').disabled = true;
  try {
    const response = await fetch('api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question }) });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || response.statusText);
    answer.className = 'msg assistant';
    answer.textContent = data.answer + (data.source === 'template' ? ' (plain answer: no LLM available)' : '');
  } catch (e) {
    answer.className = 'msg error';
    answer.textContent = e.message;
  } finally {
    $('chat').querySelector('button').disabled = false;
    log.scrollTop = log.scrollHeight;
  }
});

buildScene();
$('floorTabs').addEventListener('click', (event) => {
  const tab = event.target.closest('[data-floor]');
  if (tab) { shownFloor = Number(tab.dataset.floor); renderMap(current); }
});
$('refresh').addEventListener('click', load);
load();
setInterval(load, 5 * 60 * 1000);
setInterval(() => renderScene(current), 60 * 1000);
async function loadLive() {
  if (document.hidden || !current.plan) return;
  try {
    const response = await fetch('api/live');
    if (!response.ok) return;
    current.live = await response.json();
    renderScene(current);
    renderMap(current);
  } catch (e) { /* the next full load says what is wrong */ }
}
setInterval(loadLive, 30 * 1000);
new ResizeObserver(() => { if (current.plan) { renderToday(current); renderPlan(current); renderForecasts(current); } }).observe($('today'));
$('no-pc-close').addEventListener('click', () => {
  $('no-pc').hidden = true;
  try { localStorage.setItem('housemind-no-pc-closed', '1'); } catch (e) { /* storage blocked: closed until the page reloads */ }
});
async function post(path, body) {
  const response = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const found = await response.json();
  if (!response.ok) throw new Error(found.error || response.statusText);
  return found;
}

$('nightButton').addEventListener('click', async () => {
  try {
    current.night = await post('api/night', { on: $('nightButton').getAttribute('aria-pressed') !== 'true' });
    showSwitches(current);
  } catch (e) {
    $('message').textContent = e.message;
    $('message').hidden = false;
  }
});

$('awayButton').addEventListener('click', async () => {
  try {
    current.away = await post('api/away', { on: $('awayButton').getAttribute('aria-pressed') !== 'true' });
    show(current);  // the switch, the story and the windows of the scene
  } catch (e) {
    $('message').textContent = e.message;
    $('message').hidden = false;
  }
});

$('climateButton').addEventListener('click', async () => {
  try {
    current.climate = await post('api/climate', { mode: $('climateButton').getAttribute('aria-pressed') === 'true' ? 'forecast' : 'managed' });
    show(current);
    $('toggleNote').textContent = 'Climate changed: the services start again with it, the plan follows in a minute.';
  } catch (e) {
    $('message').textContent = e.message;
    $('message').hidden = false;
  }
});

// the heat pump of the scene is a switch too, as in the prototype (HOUSE-149)
function pressHeatPump() {
  if (!$('heatPumpUnit').classList.contains('clickable')) return;
  if ($('climateButton').disabled) $('toggleNote').textContent = 'Managing the heat pump needs an indoor temperature sensor: add it in the setup.';
  else $('climateButton').click();
}
$('scene').addEventListener('click', (event) => { if (event.target.closest('#heatPumpUnit, #chipClimate')) pressHeatPump(); });
$('scene').addEventListener('keydown', (event) => {
  if (event.target.closest('#heatPumpUnit') && (event.key === 'Enter' || event.key === ' ')) { event.preventDefault(); pressHeatPump(); }
});
addEventListener('resize', () => placeChips());  // a narrower or wider window moves them again
