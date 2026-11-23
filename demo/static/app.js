const STEP_H = 0.25;
const WINDOW = 96; // steps shown ahead: 24 h
const STACK = [
  { key: 'base', name: 'Other loads', color: '--s-base' },
  { key: 'hp', name: 'Heat pump', color: '--s-hp' },
  { key: 'wh', name: 'Hot water', color: '--s-wh' },
  { key: 'dehum', name: 'Dehumidifier', color: '--s-dehum' },
  { key: 'cycles', name: 'Appliances', color: '--s-cycles' },
];
const NAMES = { washer: 'Washer', dryer: 'Dryer', dishwasher: 'Dishwasher' };

const state = { battery: true, climate: true, t: 0, timer: null, alarmManual: null };
const $ = (id) => document.getElementById(id);
const kw = (v) => `${v.toFixed(1)} kW`;
const num = (v, digits = 0) => v.toFixed(digits);
let data;

function scenario() {
  return data.scenarios[`b${state.battery ? 1 : 0}c${state.climate ? 1 : 0}`];
}

function when(text, withDay = true) {
  const date = new Date(`${text}:00`);
  const hour = text.slice(11, 16);
  if (!withDay) return hour;
  return `${date.toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })}, ${hour}`;
}

function minutesBetween(a, b) {
  return (new Date(`${b}:00`) - new Date(`${a}:00`)) / 60000;
}

function duration(minutes) {
  const h = Math.floor(minutes / 60), m = minutes % 60;
  return h && m ? `${h} h ${m} min` : h ? `${h} h` : `${m} min`;
}

const euro = (v) => `${v < 0 ? '−' : ''}€${num(Math.abs(v), 2)}`;

function priceAt(i) {
  // €/kWh to buy at step i, Italian bands on the house's clock (as the optimizer): F1 weekdays 8-19, F2 weekdays 7-8 and
  // 19-23 and Saturdays 7-23, F3 the rest.
  const tariff = data.meta.tariff, text = data.times[i];
  const day = new Date(`${text}:00`).getDay(), hour = Number(text.slice(11, 13));
  const weekday = day >= 1 && day <= 5;
  if (weekday && hour >= 8 && hour < 19) return tariff.f1;
  if ((weekday && (hour === 7 || (hour >= 19 && hour < 23))) || (day === 6 && hour >= 7 && hour < 23)) return tariff.f2;
  return tariff.f3;
}

function costSoFar(imports, exports, upTo = state.t) {
  // Net spending from the start of the week to the moment shown, €; null without a tariff.
  const tariff = data.meta.tariff;
  if (!tariff || !exports) return null;
  let total = 0;
  for (let i = 0; i <= Math.min(upTo, imports.length - 1); i++) total += (imports[i] * priceAt(i) - exports[i] * tariff.export) * STEP_H;
  return total;
}

function referenceSeries() {
  // The real NIST house, with the same battery or without, as the scenario shown.
  const key = state.battery ? 'with_battery' : 'without_battery';
  return { imports: data.nist_import[key], exports: data.nist_import[`${key}_export`] };
}

function renderHero() {
  const s = scenario().summary;
  const reference = data.baseline[state.battery ? 'Measured + battery' : 'Measured'];
  const less = 100 * (1 - s.import / reference.import);
  const hasCost = typeof s.cost === 'number' && typeof reference.cost === 'number';
  $('heroImport').textContent = num(s.import);
  $('heroCompare').textContent = `${num(less)} % less than the NIST house ${state.battery ? 'with the same battery' : 'without a battery'} (${num(reference.import)} kWh)`
    + (hasCost ? ` · net bill ${euro(s.cost)} against ${euro(reference.cost)}` : '');
  $('tiles').innerHTML = [
    [`${num(s.self_sufficiency)} %`, 'Self-sufficiency', `was ${num(reference.self_sufficiency)} %`],
    hasCost ? (() => {
      const mine = costSoFar(scenario().series.import, scenario().series.export), ref = referenceSeries();
      const theirs = costSoFar(ref.imports, ref.exports);
      return [mine === null ? euro(s.cost) : euro(mine), 'Net bill since Monday', theirs === null ? `week ${euro(s.cost)}` : `NIST house ${euro(theirs)} · ${mine < 0 ? 'you are earning' : theirs >= mine ? `you save ${euro(theirs - mine)}` : `so far ${euro(mine - theirs)} more`}`];
    })()
      : [`${num(s.export)} kWh`, 'Solar sold to the grid', 'this week'],
    [`${num(s.comfort_gap, 1)} °C·h`, 'Outside comfort', 'with someone home'],
    [`${num(s.hot_water_missing, 1)} kWh`, 'Hot water missing', 'of heat, this week'],
  ].map(([value, name, extra]) => `<div class="tile"><b>${value}</b><span>${name}</span><em>${extra}</em></div>`).join('');
}

const SKY = [ // hour, top colour, horizon colour
  [0, '#0a1230', '#1a2550'], [5, '#0a1230', '#1f2b5a'], [6.3, '#3b4b86', '#f6b27a'], [8, '#3f8fdc', '#bfe4f5'],
  [17, '#3f8fdc', '#cfe9f5'], [19.8, '#4a3a7a', '#f28f5f'], [21.2, '#0f1838', '#2a2a5e'], [24, '#0a1230', '#1a2550'],
];
const clamp = (v, low = 0, high = 1) => Math.min(high, Math.max(low, v));
const hexMix = (a, b, share) => {
  // Colours as '#rrggbb' or as the 'rgb(r g b)' this function returns, so mixes can be mixed again.
  const parts = (color) => (color.startsWith('#') ? [0, 1, 2].map((i) => parseInt(color.slice(1 + 2 * i, 3 + 2 * i), 16)) : color.match(/[\d.]+/g).map(Number));
  const pa = parts(a), pb = parts(b);
  return `rgb(${[0, 1, 2].map((i) => Math.round(pa[i] + (pb[i] - pa[i]) * share)).join(' ')})`;
};
let clearLevel = [];

function panels() {
  // A roof seen from the front: rows of modules narrowing towards the ridge.
  const rows = 2, columns = 6, out = [];
  const edge = (y) => { const share = (y - 160) / 66; return [442 - 42 * share, 598 + 42 * share]; };
  for (let r = 0; r < rows; r++) {
    const y0 = 168 + r * 28, y1 = y0 + 25;
    const [a0, b0] = edge(y0), [a1, b1] = edge(y1);
    for (let c = 0; c < columns; c++) {
      const at = (left, right, k) => left + (right - left) * k;
      const k0 = (c + 0.04) / columns, k1 = (c + 0.96) / columns;
      out.push(`<polygon class="module" points="${at(a0, b0, k0)},${y0} ${at(a0, b0, k1)},${y0} ${at(a1, b1, k1)},${y1} ${at(a1, b1, k0)},${y1}"/>`);
    }
  }
  return out.join('');
}

const chip = (id, x, y) => `<g id="${id}" class="chip-group" transform="translate(${x} ${y})"><rect class="chip" y="-23" height="46" rx="14"/>
  <circle class="chip-dot" r="5"/><text class="chip-label" y="-5"></text><text class="chip-value" y="15"></text></g>`;
// A flow: a faint track plus three arrowheads that run along it in the direction of the energy.
const flowPath = (id, d) => `<path class="flow" id="${id}" d="${d}"/><g class="arrows" id="${id}Arrows">${[0, 1, 2].map((k) =>
  `<path class="arrow" d="M-7 -6 L3 0 L-7 6"><animateMotion dur="1.8s" begin="${(-0.6 * k).toFixed(1)}s" repeatCount="indefinite" rotate="auto" path="${d}"/></path>`).join('')}</g>`;

function weatherDrops(count, kind, shape) {
  // Rain drops or snow flakes at fixed pseudo-random places, each with its own delay so they never fall in step.
  let seed = kind === 'drop' ? 7 : 11;
  const next = () => { seed = (seed * 9301 + 49297) % 233280; return seed / 233280; };
  return Array.from({ length: count }, (_, k) => `<g class="${kind}" data-k="${k}" style="animation-delay:-${(next() * (kind === 'drop' ? 0.8 : 7)).toFixed(2)}s">${shape(Math.round(next() * 1000), Math.round(-40 - next() * 120), k)}</g>`).join('');
}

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
    <g id="clouds">${cloud('c1', 190, 110, 1.15)}${cloud('c2', 640, 80, 0.9)}${cloud('c3', 860, 140, 1)}${cloud('c4', 380, 70, 1.35)}${cloud('c5', 760, 150, 1.2)}${cloud('c6', 40, 80, 1.05)}</g>
    <path d="M0 330 C150 270 300 300 450 320 S800 260 1000 320 V440 H0Z" fill="#6fa77c"/>
    <path d="M0 362 C200 345 400 372 600 360 S850 350 1000 366 V440 H0Z" fill="#4f8a5f"/>
    <g fill="#3c7350"><circle cx="150" cy="300" r="36"/><circle cx="118" cy="322" r="26"/><circle cx="182" cy="322" r="26"/></g><rect x="145" y="326" width="10" height="38" fill="#5a4636"/>
    <g fill="#3c7350"><circle cx="745" cy="322" r="24"/><circle cx="725" cy="336" r="17"/><circle cx="765" cy="336" r="17"/></g><rect x="741" y="340" width="7" height="24" fill="#5a4636"/>
    <g id="pylon" fill="none" stroke="#59606f" stroke-width="3" stroke-linejoin="round"><path d="M880 368 L898 196 L916 368 M886 310 H910 M890 262 H906 M872 220 H924 M878 240 H918 M886 310 L906 262 M910 310 L890 262"/></g>
    <path id="groundSnow" d="M0 334 C150 274 300 304 450 324 S800 264 1000 324 V440 H0Z" fill="#f4f7fb"/>
    <rect x="404" y="226" width="232" height="140" fill="url(#wall)"/>
    <polygon points="384,230 442,156 598,156 656,230" fill="url(#roof)"/>
    ${panels()}
    <polygon id="roofSnow" points="388,226 444,154 596,154 652,226 640,226 590,166 450,166 400,226" fill="#f4f7fb"/>
    <rect x="498" y="302" width="44" height="64" rx="3" fill="#7a5c43"/><circle cx="534" cy="336" r="2.5" fill="#e6c88a"/>
    <g id="heatPump"><rect x="648" y="326" width="56" height="40" rx="4" fill="#d9dde3"/><circle cx="676" cy="346" r="14" fill="#aab2bd"/><g class="fan" id="fan"><path d="M676 334 L681 346 L676 358 L671 346Z M664 346 L676 341 L688 346 L676 351Z" fill="#59606f"/></g></g>
    <g id="batteryUnit"><rect x="336" y="290" width="44" height="76" rx="6" fill="#2d3340"/><rect x="342" y="296" width="32" height="64" rx="3" fill="#191d26"/><rect id="batteryLevel" x="342" width="32" rx="3" fill="#35c46a"/><path d="M360 318 L352 332 H358 L356 342 L364 328 H358Z" fill="#fff"/></g>
    <rect id="night" width="1000" height="440" fill="#070b20"/>
    <g id="rain">${weatherDrops(70, 'drop', (x, y) => `<path d="M${x} ${y} l-5 14"/>`)}</g>
    <g id="snow">${weatherDrops(80, 'flake', (x, y, k) => `<circle cx="${x}" cy="${y}" r="${1.6 + (k % 3) * 0.9}"/>`)}</g>
    <rect id="w1" x="424" y="246" width="56" height="44" rx="3"/><rect id="w2" x="560" y="246" width="56" height="44" rx="3"/>
    <path d="M452 246 V290 M424 268 H480 M588 246 V290 M560 268 H616" stroke="#6b6355" stroke-width="2"/>
    ${flowPath('fSunHome', 'M520 224 V302')}
    ${flowPath('fHomeBattery', 'M500 342 C450 356 420 340 382 332')}
    ${flowPath('fBatteryHome', 'M382 332 C420 340 450 356 500 342')}
    ${flowPath('fHomeGrid', 'M636 240 C720 290 820 280 898 210')}
    ${flowPath('fGridHome', 'M898 210 C820 280 720 290 636 240')}
    ${chip('chipSun', 520, 122)}${chip('chipHome', 592, 324)}${chip('chipBattery', 358, 254)}${chip('chipGrid', 880, 158)}${chip('chipClimate', 690, 292)}
  </svg>`;
  // With reduced motion the arrows stay still, spread along each flow.
  if (matchMedia('(prefers-reduced-motion: reduce)').matches) $('scene').querySelector('svg').pauseAnimations();
}

function setFlow(id, power, color) {
  // power in kW; below 0.05 the flow is off. Arrows run faster with more power.
  const on = power > 0.05;
  const path = $(id), arrows = $(`${id}Arrows`);
  path.classList.toggle('on', on);
  path.style.stroke = color;
  arrows.style.display = on ? '' : 'none';
  arrows.style.fill = color;
  if (on) {
    const seconds = clamp(2.6 - 0.35 * power, 0.9, 2.6).toFixed(1);
    arrows.querySelectorAll('animateMotion').forEach((motion, k) => {
      if (motion.getAttribute('dur') !== `${seconds}s`) {
        motion.setAttribute('dur', `${seconds}s`);
        motion.setAttribute('begin', `${(-k * seconds / 3).toFixed(2)}s`);
      }
    });
  }
}

function setChip(id, label, value, color, visible = true) {
  const group = $(id);
  group.style.display = visible ? '' : 'none';
  if (!visible) return;
  const labelText = group.querySelector('.chip-label'), valueText = group.querySelector('.chip-value');
  labelText.textContent = label;
  valueText.textContent = value;
  const width = Math.max(labelText.getComputedTextLength(), valueText.getComputedTextLength()) + 44;
  const rect = group.querySelector('.chip');
  rect.setAttribute('x', -width / 2);
  rect.setAttribute('width', width);
  group.querySelector('.chip-dot').setAttribute('cx', -width / 2 + 16);
  group.querySelector('.chip-dot').style.fill = color;
  labelText.setAttribute('x', -width / 2 + 28);
  valueText.setAttribute('x', -width / 2 + 28);
}

function renderScene() {
  const s = scenario().series, t = state.t, text = data.times[t];
  const hour = Number(text.slice(11, 13)) + Number(text.slice(14, 16)) / 60;
  const pv = data.pv[t], load = s.load[t], imp = s.import[t], exp = s.export[t], charge = s.charge[t], discharge = s.discharge[t];
  const capacity = data.meta.battery.capacity_kwh, soc = s.soc[t] / capacity;

  const k = SKY.findIndex((row, i) => hour >= row[0] && hour < SKY[i + 1][0]);
  const share = (hour - SKY[k][0]) / (SKY[k + 1][0] - SKY[k][0]);
  $('moonCut').setAttribute('fill', hexMix(SKY[k][1], SKY[k + 1][1], share));
  const arc = clamp((hour - 5.6) / 15);
  const daylight = clamp(Math.sin(Math.PI * arc) * 2.2);
  const up = hour > 5.6 && hour < 20.6;
  $('sunGroup').setAttribute('transform', `translate(${100 + 800 * arc} ${330 - 270 * Math.sin(Math.PI * arc)})`);
  const nightHour = hour >= 20.6 ? hour - 20.6 : hour + 3.4;
  const moon = clamp(nightHour / 9);
  $('moonGroup').setAttribute('transform', `translate(${180 + 640 * moon} ${250 - 190 * Math.sin(Math.PI * moon)})`);
  $('moonGroup').style.opacity = up ? 0 : 1;
  $('stars').style.opacity = 1 - daylight;
  $('night').style.opacity = 0.62 * (1 - daylight);
  // Weather of this quarter-hour (HRRR): clouds, rain, snow. Without it, the clouds follow the solar production.
  const w = data.weather;
  const cloud = w ? w.cloud_pct[t] / 100 : (up && clearLevel[t] > 0.3 ? clamp(1 - pv / clearLevel[t]) : 0.15);
  const rain = w ? w.rain_mm_h[t] : 0, snowing = w ? w.snowing[t] && rain > 0.02 : false, snowCm = w ? w.snow_cm[t] : 0;
  const wet = rain > 0.1;
  const sky = wet || snowing ? Math.max(cloud, 0.8) : cloud;  // rain under a few clouds (a passing storm) still looks overcast
  const grey = clamp((sky - 0.45) / 0.55) * 0.75 + (wet ? 0.25 : 0);
  ['c1', 'c2', 'c3', 'c4', 'c5', 'c6'].forEach((id, k) => { $(id).style.display = k < Math.max(1, Math.ceil(sky * 6)) ? '' : 'none'; });
  $('clouds').style.opacity = 0.55 + 0.45 * sky;
  $('clouds').style.fill = hexMix('#ffffff', wet ? '#5f6672' : '#8d949f', clamp(grey));
  $('skyTop').setAttribute('stop-color', hexMix(hexMix(SKY[k][1], SKY[k + 1][1], share), '#5d6470', 0.7 * clamp(grey)));
  $('skyLow').setAttribute('stop-color', hexMix(hexMix(SKY[k][2], SKY[k + 1][2], share), '#8a9099', 0.7 * clamp(grey)));
  $('sunGroup').style.opacity = up ? 1 - 0.75 * clamp(grey) : 0;
  const drops = wet && !snowing ? Math.round(clamp(0.25 + rain / 4) * 70) : 0;
  document.querySelectorAll('#rain .drop').forEach((drop) => { drop.style.display = Number(drop.dataset.k) < drops ? '' : 'none'; });
  const flakes = snowing ? Math.round(clamp(0.35 + rain / 2) * 80) : 0;
  document.querySelectorAll('#snow .flake').forEach((flake) => { flake.style.display = Number(flake.dataset.k) < flakes ? '' : 'none'; });
  $('groundSnow').style.opacity = clamp(snowCm / 3);
  $('roofSnow').style.opacity = clamp(snowCm / 3);
  const lit = clamp(1 - daylight * 1.3);
  ['w1', 'w2'].forEach((id) => $(id).setAttribute('fill', hexMix('#9db6c9', '#ffd27a', lit)));

  $('batteryUnit').style.display = state.battery ? '' : 'none';
  const levelHeight = 64 * soc;
  $('batteryLevel').setAttribute('y', 360 - levelHeight);
  $('batteryLevel').setAttribute('height', levelHeight);
  $('fan').classList.toggle('spin', s.hp[t] > 0.05);

  const sun = '#ffb627', green = '#35c46a', power = '#e8ecf4', cool = '#7cc4ff';
  setFlow('fSunHome', pv, sun);
  setFlow('fHomeBattery', state.battery ? charge : 0, green);
  setFlow('fBatteryHome', state.battery ? discharge : 0, green);
  setFlow('fHomeGrid', exp, sun);
  setFlow('fGridHome', imp, power);
  setChip('chipSun', 'SUN', kw(pv), sun);
  setChip('chipHome', 'HOME', kw(load), '#ffffff');
  setChip('chipBattery', charge > 0.05 ? 'BATTERY · CHARGING' : discharge > 0.05 ? 'BATTERY · IN USE' : 'BATTERY',
    `${num(100 * soc)} %${charge > 0.05 ? ` · +${kw(charge)}` : discharge > 0.05 ? ` · ${kw(discharge)}` : ''}`, green, state.battery);
  setChip('chipGrid', exp > imp ? 'GRID · SELLING' : imp > 0.05 ? 'GRID · BUYING' : 'GRID', exp > imp ? kw(exp) : imp > 0.05 ? kw(imp) : 'idle', exp > imp ? sun : power);
  setChip('chipClimate', 'HEAT PUMP', kw(s.hp[t]), cool, s.hp[t] > 0.05);

  $('clockTime').textContent = text.slice(11, 16);
  $('clockDay').textContent = new Date(`${text}:00`).toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' });
  const lines = [];
  if (imp <= 0.05 && load > 0.05) lines.push(pv >= load ? 'The home runs on the sun alone.' : 'The home runs on sun and battery: nothing comes from the grid.');
  if (imp > 0.05) lines.push(`Buying ${kw(imp)} from the grid.`);
  if (charge > 0.05) lines.push(`The battery is charging (${kw(charge)}).`);
  lines.push(`Indoors ${num(s.temp[t], 1)} °C and ${num(s.rh[t])} % humidity.`);
  if (alarmOn(t)) lines.push(`Alarm armed: nobody home, comfort band ${num(awayWiden(), 1)} °C wider.`);
  if (snowing) lines.push('It is snowing outside.');
  else if (wet) lines.push(`It is raining outside (${num(rain, 1)} mm/h).`);
  else if (cloud > 0.75 && up) lines.push('Overcast: the panels produce less.');
  $('story').innerHTML = lines.map((line) => `<p>${line}</p>`).join('');
}

function hours() {
  const s = scenario().series;
  const out = [];
  const offset = state.t % 4;
  const first = state.t - offset;
  for (let h = 0; h < 24; h++) {
    const a = first + 4 * h, b = a + 4;
    if (b > data.times.length) break;
    const mean = (values) => values.slice(a, b).reduce((x, y) => x + y, 0) / 4;
    const row = { time: data.times[a], pv: mean(data.pv), soc: s.soc[a], imp: mean(s.import), exp: mean(s.export) };
    STACK.forEach(({ key }) => { row[key] = mean(s[key]); });
    row.total = STACK.reduce((sum, { key }) => sum + row[key], 0);
    out.push(row);
  }
  return out;
}

function tip(event, title, rows) {
  const box = $('tooltip');
  box.innerHTML = `<b>${title}</b>${rows.map(([a, b]) => `<div><span>${a}</span><span>${b}</span></div>`).join('')}`;
  box.hidden = false;
  const room = box.getBoundingClientRect();
  box.style.left = `${Math.max(8, Math.min(event.clientX + 14, innerWidth - room.width - 8))}px`;
  box.style.top = `${Math.max(8, Math.min(event.clientY + 14, innerHeight - room.height - 8))}px`;
}

function niceMax(value) {
  return Math.max(1, Math.ceil(value / 2) * 2);
}

function renderEnergy() {
  const rows = hours();
  const box = $('energy');
  const width = Math.max(box.clientWidth, 280), height = width < 500 ? 200 : 250;
  const left = 30, right = 8, top = 10, bottom = 22;
  const top_value = niceMax(Math.max(...rows.map((r) => Math.max(r.total, r.pv))));
  const band = (width - left - right) / rows.length;
  const barWidth = Math.min(18, band * 0.68);
  const y = (v) => top + (height - top - bottom) * (1 - v / top_value);
  const x = (i) => left + band * (i + 0.5);
  let bars = '';
  rows.forEach((r, i) => {
    let level = 0;
    const visible = STACK.filter(({ key }) => r[key] > 0.005);
    visible.forEach(({ key, color }, n) => {
      const from = y(level), to = y(level + r[key]);
      const last = n === visible.length - 1;
      const h = Math.max(from - to - (last ? 0 : 2), 0.5);
      const X = x(i) - barWidth / 2, Y = to + (last ? 0 : 2);
      const radius = last ? Math.min(4, h, barWidth / 2) : 0;
      bars += `<path fill="var(${color})" d="M${X} ${Y + h} V${Y + radius} Q${X} ${Y} ${X + radius} ${Y} H${X + barWidth - radius} Q${X + barWidth} ${Y} ${X + barWidth} ${Y + radius} V${Y + h} Z"/>`;
      level += r[key];
    });
  });
  const ticks = [];
  for (let v = 0; v <= top_value; v += top_value <= 4 ? 1 : 2) ticks.push(v);
  const grid = ticks.map((v) => `<line class="grid-line" x1="${left}" x2="${width - right}" y1="${y(v)}" y2="${y(v)}"/><text class="axis" x="${left - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`).join('');
  const every = width < 500 ? 6 : 3;
  const labels = rows.map((r, i) => (i % every === 0 ? `<text class="axis" x="${x(i)}" y="${height - 6}" text-anchor="middle">${when(r.time, false)}</text>` : '')).join('');
  const line = rows.map((r, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(r.pv).toFixed(1)}`).join(' ');
  const peak = rows.reduce((best, r, i) => (r.pv > rows[best].pv ? i : best), 0);
  const peakLabel = rows[peak].pv > 0.2
    ? `<circle cx="${x(peak)}" cy="${y(rows[peak].pv)}" r="4" fill="var(--s-sun)" stroke="var(--surface)" stroke-width="2"/><text class="direct" x="${x(peak)}" y="${Math.max(y(rows[peak].pv) - 9, 11)}" text-anchor="middle">Sun ${num(rows[peak].pv, 1)}</text>`
    : '';
  box.innerHTML = `<svg viewBox="0 0 ${width} ${height}" height="${height}" role="img" aria-label="Hourly consumption and solar production over the next 24 hours">
    ${grid}<path d="${line} L${x(rows.length - 1)} ${y(0)} L${x(0)} ${y(0)} Z" fill="var(--s-sun)" opacity="0.2"/>${bars}<path d="${line}" fill="none" stroke="var(--s-sun)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>${peakLabel}${labels}
    <line class="cross" id="cross" y1="${top}" y2="${height - bottom}" visibility="hidden"/>
    <rect id="energyHit" x="${left}" y="0" width="${width - left - right}" height="${height}" fill="transparent"/></svg>`;
  const hit = box.querySelector('#energyHit'), cross = box.querySelector('#cross');
  const move = (event) => {
    const rect = box.querySelector('svg').getBoundingClientRect();
    const i = Math.max(0, Math.min(rows.length - 1, Math.floor((event.clientX - rect.left - left) / band)));
    const r = rows[i];
    cross.setAttribute('x1', x(i)); cross.setAttribute('x2', x(i)); cross.setAttribute('visibility', 'visible');
    tip(event, when(r.time), [['Sun', kw(r.pv)], ...STACK.filter(({ key }) => r[key] > 0.005).map(({ key, name }) => [name, kw(r[key])]),
      ['Buying', kw(r.imp)], ['Selling', kw(r.exp)]]);
  };
  hit.addEventListener('pointermove', move);
  hit.addEventListener('pointerdown', move);
  hit.addEventListener('pointerleave', () => { $('tooltip').hidden = true; cross.setAttribute('visibility', 'hidden'); });
}

function renderSoc() {
  const box = $('soc');
  if (!state.battery) {
    box.innerHTML = '<p class="empty">Scenario without a battery.</p>';
    return;
  }
  const rows = hours();
  const capacity = data.meta.battery.capacity_kwh;
  const width = Math.max(box.clientWidth, 280), height = 96;
  const left = 30, right = 8, top = 8, bottom = 8;
  const band = (width - left - right) / rows.length;
  const x = (i) => left + band * (i + 0.5);
  const y = (v) => top + (height - top - bottom) * (1 - v / 100);
  const percent = rows.map((r) => 100 * r.soc / capacity);
  const line = percent.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(' ');
  const area = `${line} L${x(rows.length - 1)} ${y(0)} L${x(0)} ${y(0)} Z`;
  const grid = [0, 50, 100].map((v) => `<line class="grid-line" x1="${left}" x2="${width - right}" y1="${y(v)}" y2="${y(v)}"/><text class="axis" x="${left - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`).join('');
  box.innerHTML = `<svg viewBox="0 0 ${width} ${height}" height="${height}" role="img" aria-label="Battery charge over the next 24 hours, per cent">
    ${grid}<path d="${area}" fill="var(--s-battery)" opacity="0.1"/><path d="${line}" fill="none" stroke="var(--s-battery)" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
    <circle id="socDot" r="4" fill="var(--s-battery)" stroke="var(--surface)" stroke-width="2" visibility="hidden"/>
    <rect id="socHit" x="${left}" y="0" width="${width - left - right}" height="${height}" fill="transparent"/></svg>`;
  const dot = box.querySelector('#socDot'), hit = box.querySelector('#socHit');
  const move = (event) => {
    const rect = box.querySelector('svg').getBoundingClientRect();
    const i = Math.max(0, Math.min(rows.length - 1, Math.floor((event.clientX - rect.left - left) / band)));
    dot.setAttribute('cx', x(i)); dot.setAttribute('cy', y(percent[i])); dot.setAttribute('visibility', 'visible');
    tip(event, when(rows[i].time), [['Battery', `${num(percent[i])} %`]]);
  };
  hit.addEventListener('pointermove', move);
  hit.addEventListener('pointerdown', move);
  hit.addEventListener('pointerleave', () => { $('tooltip').hidden = true; dot.setAttribute('visibility', 'hidden'); });
}

function renderHistory() {
  // Energy bought since the start of the week, up to the moment shown: HouseMind against the real NIST house with the
  // same battery (or without, when the battery is off). The gap between the two is the energy saved.
  const reference = data.nist_import[state.battery ? 'with_battery' : 'without_battery'];
  const mine = scenario().series.import;
  const hoursAll = Math.floor(data.times.length / 4);
  const cumulative = (series) => {
    const out = [0];
    for (let h = 0; h < hoursAll; h++) out.push(out[h] + series.slice(4 * h, 4 * h + 4).reduce((s, v) => s + v, 0) * STEP_H);
    return out;
  };
  const ref = cumulative(reference), hm = cumulative(mine);
  const nowHour = Math.min(Math.floor(state.t / 4), hoursAll);
  const saved = ref[nowHour] - hm[nowHour];
  const share = ref[nowHour] > 0.05 ? 100 * saved / ref[nowHour] : 0;
  const dayStart = nowHour - (Number(data.times[Math.min(state.t, data.times.length - 1)].slice(11, 13)));
  const today = (ref[nowHour] - ref[Math.max(dayStart, 0)]) - (hm[nowHour] - hm[Math.max(dayStart, 0)]);
  const name = state.battery ? 'NIST house with the same battery' : 'NIST house without a battery';
  const refSeries = referenceSeries();
  const theirCost = costSoFar(refSeries.imports, refSeries.exports), myCost = costSoFar(mine, scenario().series.export);
  $('historyFigures').innerHTML = [
    [`${num(saved, 1)} kWh`, 'saved so far'],
    [`${num(share)} %`, 'less than the NIST house'],
    theirCost === null ? [`${num(today, 1)} kWh`, 'saved today'] : [euro(theirCost - myCost), 'saved so far'],
  ].map(([value, label]) => `<div><b>${value}</b><span>${label}</span></div>`).join('');
  $('historyLegend').innerHTML = `<span><i class="line" style="background:var(--ink-3)"></i>${name}</span><span><i class="line" style="background:var(--accent)"></i>HouseMind</span><span><i style="background:var(--s-battery);opacity:.35"></i>Saving</span>`;

  const box = $('history');
  const width = Math.max(box.clientWidth, 260), height = 250;
  const left = 34, right = 10, top = 10, bottom = 22;
  const top_value = Math.max(10, Math.ceil(ref[hoursAll] / 20) * 20);
  const x = (h) => left + (width - left - right) * h / hoursAll;
  const y = (v) => top + (height - top - bottom) * (1 - v / top_value);
  const path = (values) => values.slice(0, nowHour + 1).map((v, h) => `${h ? 'L' : 'M'}${x(h).toFixed(1)} ${y(v).toFixed(1)}`).join(' ');
  const gap = nowHour > 0 ? `${path(ref)} ${hm.slice(0, nowHour + 1).map((v, h) => [h, v]).reverse().map(([h, v]) => `L${x(h).toFixed(1)} ${y(v).toFixed(1)}`).join(' ')} Z` : '';
  const ticks = [0, top_value / 2, top_value];
  const grid = ticks.map((v) => `<line class="grid-line" x1="${left}" x2="${width - right}" y1="${y(v)}" y2="${y(v)}"/><text class="axis" x="${left - 6}" y="${y(v) + 4}" text-anchor="end">${num(v)}</text>`).join('');
  const days = data.times.map((text, i) => [text, i]).filter(([text, i]) => text.endsWith('T00:00') && i % 4 === 0)
    .map(([text, i]) => `<line class="grid-line" x1="${x(i / 4)}" x2="${x(i / 4)}" y1="${top}" y2="${height - bottom}" opacity="0.6"/><text class="axis" x="${x(i / 4) + 3}" y="${height - 6}">${new Date(`${text}:00`).toLocaleDateString('en-GB', { weekday: 'short' })}</text>`).join('');
  const end = nowHour > 0 ? `<circle cx="${x(nowHour)}" cy="${y(hm[nowHour])}" r="4" fill="var(--accent)" stroke="var(--surface)" stroke-width="2"/>
    <circle cx="${x(nowHour)}" cy="${y(ref[nowHour])}" r="4" fill="var(--ink-3)" stroke="var(--surface)" stroke-width="2"/>` : '';
  box.innerHTML = `<svg viewBox="0 0 ${width} ${height}" height="${height}" role="img" aria-label="kWh bought from the grid since the start of the week: HouseMind against the NIST house">
    ${grid}${days}<path d="${gap}" fill="var(--s-battery)" opacity="0.18"/>
    <path d="${path(ref)}" fill="none" stroke="var(--ink-3)" stroke-width="2" stroke-linejoin="round"/>
    <path d="${path(hm)}" fill="none" stroke="var(--accent)" stroke-width="2.5" stroke-linejoin="round"/>
    <line class="cross" x1="${x(nowHour)}" x2="${x(nowHour)}" y1="${top}" y2="${height - bottom}"/>${end}
    <circle id="historyDot" r="4" fill="var(--accent)" stroke="var(--surface)" stroke-width="2" visibility="hidden"/>
    <rect id="historyHit" x="${left}" y="0" width="${width - left - right}" height="${height}" fill="transparent"/></svg>`;
  const hit = box.querySelector('#historyHit'), dot = box.querySelector('#historyDot');
  const move = (event) => {
    const rect = box.querySelector('svg').getBoundingClientRect();
    const h = Math.max(0, Math.min(nowHour, Math.round((event.clientX - rect.left - left) / (width - left - right) * hoursAll)));
    dot.setAttribute('cx', x(h)); dot.setAttribute('cy', y(hm[h])); dot.setAttribute('visibility', 'visible');
    tip(event, when(data.times[Math.min(4 * h, data.times.length - 1)]), [['HouseMind', `${num(hm[h], 1)} kWh`], [state.battery ? 'NIST with battery' : 'NIST without battery', `${num(ref[h], 1)} kWh`], ['Saved', `${num(ref[h] - hm[h], 1)} kWh`]]);
  };
  hit.addEventListener('pointermove', move);
  hit.addEventListener('pointerdown', move);
  hit.addEventListener('pointerleave', () => { $('tooltip').hidden = true; dot.setAttribute('visibility', 'hidden'); });
}

function renderTable() {
  const rows = hours();
  const head = ['Time', 'Sun', ...STACK.map(({ name }) => name), 'Buying', 'Selling', 'Battery'];
  const capacity = data.meta.battery.capacity_kwh;
  $('table').innerHTML = `<table><thead><tr>${head.map((h) => `<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows.map((r) => `<tr>
    <td>${when(r.time)}</td><td>${num(r.pv, 2)}</td>${STACK.map(({ key }) => `<td>${num(r[key], 2)}</td>`).join('')}
    <td>${num(r.imp, 2)}</td><td>${num(r.exp, 2)}</td><td>${state.battery ? `${num(100 * r.soc / capacity)} %` : '–'}</td></tr>`).join('')}</tbody></table>`;
}

function renderAgenda() {
  const now = data.times[state.t];
  const limit = data.times[Math.min(state.t + WINDOW, data.times.length - 1)];
  const items = scenario().starts.filter((job) => job.end > now && job.start <= limit).sort((a, b) => (a.start < b.start ? -1 : 1));
  if (!items.length) {
    $('agenda').innerHTML = '<li class="empty" style="display:block">No cycle in the next 24 hours.</li>';
    return;
  }
  $('agenda').innerHTML = items.map((job) => {
    const moved = minutesBetween(job.release, job.start);
    const running = job.start <= now;
    const detail = running ? 'running' : moved > 0 ? `loaded at ${when(job.release, false)}, moved by ${duration(moved)}` : 'starts as soon as loaded';
    return `<li><span class="when">${when(job.start, false)}</span><span><span class="what">${NAMES[job.device] || job.device}</span><span class="why">${detail}</span></span></li>`;
  }).join('');
}

const CATALOG = {
  washer: { name: 'Washer', icon: '<rect x="-11" y="-12" width="22" height="24" rx="3"/><circle cy="2" r="6"/><path d="M-7-8h4"/>' },
  dryer: { name: 'Dryer', icon: '<rect x="-11" y="-12" width="22" height="24" rx="3"/><circle cy="2" r="6"/><path d="M-3 2c2-2 4 2 6 0M7-8h-3"/>' },
  dishwasher: { name: 'Dishwasher', icon: '<rect x="-11" y="-12" width="22" height="24" rx="3"/><path d="M-11-6h22M-6 2h12M-6 7h12"/>' },
  water_heater: { name: 'Water heater', icon: '<rect x="-8" y="-13" width="16" height="26" rx="7"/><path d="M0-4c4 5 4 9 0 10-4-1-4-5 0-10z"/>' },
  heat_pump: { name: 'Heat pump', icon: '<rect x="-13" y="-10" width="26" height="20" rx="3"/><circle r="6"/><path d="M0-6v12M-6 0h12"/>' },
  dehumidifier: { name: 'Dehumidifier', icon: '<rect x="-9" y="-13" width="18" height="26" rx="3"/><path d="M0-7c4 5 4 8 0 9-4-1-4-4 0-9zM-5 9h10"/>' },
  battery: { name: 'Battery', icon: '<rect x="-9" y="-12" width="18" height="25" rx="3"/><path d="M-3-15h6M2-7l-5 7h5l-3 7"/>' },
  fridge: { name: 'Fridge', icon: '<rect x="-9" y="-14" width="18" height="28" rx="3"/><path d="M-9-3h18M-5-9v3M-5 1v5"/>' },
  oven: { name: 'Oven', icon: '<rect x="-12" y="-12" width="24" height="24" rx="3"/><rect x="-7" y="-3" width="14" height="10" rx="1"/><path d="M-7-8h2M-1-8h2M5-8h2"/>' },
  tv: { name: 'TV', icon: '<rect x="-14" y="-9" width="28" height="17" rx="2"/><path d="M-5 12h10"/>' },
  ev: { name: 'Electric car', icon: '<path d="M-13 5v-5l4-7h14l5 7v5zM-8 5v3M8 5v3"/><path d="M1-4l-3 4h3l-2 3"/>' },
  other: { name: 'Other', icon: '<circle r="11"/><path d="M-5 0h10M0-5v10"/>' },
};
const MANAGED = ['washer', 'dryer', 'dishwasher', 'water_heater', 'heat_pump', 'dehumidifier', 'battery'];
const HOME_KEY = 'housemind-home-floors';
const PLAN = { width: 1100, height: 680, snap: 10 };
// The NIST Net-Zero Energy Residential Test Facility (NIST TN 1854, figure 1-2 and the sensor locations): two floors,
// a basement with the mechanical equipment, a detached garage. Each is a floor (or area) of its own; sizes are drawn to fit.
const DEFAULT_HOME = {
  floors: [
    { id: 'f1', name: 'Ground floor', rooms: [
      { id: 'r1', name: 'Bathroom', x: 40, y: 40, w: 280, h: 200 },
      { id: 'r2', name: 'Laundry', x: 40, y: 240, w: 280, h: 200 },
      { id: 'r3', name: 'Bedroom 4 / study', x: 40, y: 440, w: 280, h: 200 },
      { id: 'r4', name: 'Kitchen', x: 320, y: 40, w: 420, h: 260 },
      { id: 'r5', name: 'Dining room', x: 740, y: 40, w: 320, h: 260 },
      { id: 'r6', name: 'Living room', x: 320, y: 300, w: 740, h: 260 },
      { id: 'r7', name: 'Porch', x: 320, y: 560, w: 740, h: 80 },
    ], devices: [
      { id: 'd1', type: 'washer', x: 110, y: 340 }, { id: 'd2', type: 'dryer', x: 240, y: 340 },
      { id: 'd3', type: 'dishwasher', x: 430, y: 170 }, { id: 'd8', type: 'fridge', x: 640, y: 170 },
      { id: 'd9', type: 'tv', x: 690, y: 420 },
    ] },
    { id: 'f2', name: 'First floor', rooms: [
      { id: 'r8', name: 'Master bathroom', x: 40, y: 40, w: 320, h: 260 },
      { id: 'r9', name: 'Master bedroom', x: 360, y: 40, w: 700, h: 260 },
      { id: 'r10', name: 'Bathroom', x: 40, y: 300, w: 320, h: 300 },
      { id: 'r11', name: 'Bedroom 2', x: 360, y: 300, w: 340, h: 300 },
      { id: 'r12', name: 'Bedroom 3', x: 700, y: 300, w: 360, h: 300 },
    ], devices: [] },
    { id: 'f3', name: 'Basement', rooms: [
      { id: 'r13', name: 'Mechanical room', x: 40, y: 40, w: 640, h: 420 },
      { id: 'r15', name: 'Storage', x: 680, y: 40, w: 380, h: 420 },
    ], devices: [
      { id: 'd4', type: 'water_heater', x: 170, y: 230 }, { id: 'd5', type: 'dehumidifier', x: 340, y: 230 },
      { id: 'd6', type: 'heat_pump', x: 510, y: 230 },
    ] },
    { id: 'f4', name: 'Garage (detached)', rooms: [
      { id: 'r14', name: 'Garage', x: 40, y: 40, w: 560, h: 400 },
    ], devices: [{ id: 'd7', type: 'battery', x: 200, y: 240 }] },
  ],
};
const plan = { layout: null, floor: 0, home: null, selected: null, drag: null };  // home: the floor shown

function typeNote(type) {
  const d = data.devices, battery = data.meta.battery;
  return {
    battery: `${num(battery.capacity_kwh)} kWh, ${num(battery.max_charge_kw)} kW. Simulated: the NIST house has none.`,
    heat_pump: 'Comfort 22–24 °C when cooling, 20–22 °C when heating.',
    water_heater: `Heat pump of ${num(d.water_heater.heat_pump_kw, 1)} kW. ${d.water_heater.assumed_tank_litres} litres: assumed.`,
    dehumidifier: 'Switched on or off one hour at a time.',
    washer: `${num(d.washer.energy_kwh, 2)} kWh per cycle, may wait up to ${d.washer.max_delay_h} h.`,
    dryer: `${num(d.dryer.energy_kwh, 2)} kWh per cycle, after the washer, up to ${d.dryer.max_delay_h} h.`,
    dishwasher: `${num(d.dishwasher.energy_kwh, 2)} kWh per cycle, may wait up to ${d.dishwasher.max_delay_h} h.`,
  }[type] || 'Not run by the optimizer yet: it shows on the plan, but the plan does not move it.';
}

function loadHome() {
  try {
    const saved = JSON.parse(localStorage.getItem(HOME_KEY));
    if (saved?.floors?.length) return saved;
  } catch {
    // Storage can be blocked: start from the default home.
  }
  return structuredClone(DEFAULT_HOME);
}

function useFloor(index) {
  plan.floor = Math.max(0, Math.min(index, plan.layout.floors.length - 1));
  plan.home = plan.layout.floors[plan.floor];
}

function allDevices() {
  // Every device of every floor, with the floor and room it is in.
  return plan.layout.floors.flatMap((floor) => floor.devices.map((d) => ({ ...d, floor: floor.name,
    room: floor.rooms.find((r) => d.x >= r.x && d.x <= r.x + r.w && d.y >= r.y && d.y <= r.y + r.h)?.name || '' })));
}

function renderFloorTabs() {
  $('floorTabs').innerHTML = plan.layout.floors.map((floor, i) => `<button type="button" role="tab" class="floor-tab ${i === plan.floor ? 'on' : ''}" data-floor="${i}" aria-selected="${i === plan.floor}">
    ${esc(floor.name)}<span>${floor.devices.length || ''}</span></button>`).join('') + '<button type="button" class="floor-tab add" id="addFloor">+ Floor or area</button>';
}

function saveHome() {
  try {
    localStorage.setItem(HOME_KEY, JSON.stringify(plan.layout));
  } catch {
    // Storage can be blocked: the changes last until the page is closed.
  }
}

function esc(text) {
  const box = document.createElement('div');
  box.textContent = text;
  return box.innerHTML.replaceAll('"', '&quot;');
}

const snap = (v) => Math.round(v / PLAN.snap) * PLAN.snap;
const newId = (prefix) => `${prefix}${Date.now().toString(36)}${Math.floor(Math.random() * 1e4)}`;

function liveState(type) {
  const s = scenario(), t = state.t, now = data.times[t];
  if (type === 'battery') {
    if (!state.battery) return { on: false, kw: 0, text: 'off' };
    const flow = s.series.charge[t] - s.series.discharge[t];
    const level = `${num(100 * s.series.soc[t] / data.meta.battery.capacity_kwh)} %`;
    return { on: Math.abs(flow) > 0.05, kw: 0, text: flow > 0.05 ? `${level} · charging` : flow < -0.05 ? `${level} · discharging` : level };
  }
  const key = { heat_pump: 'hp', water_heater: 'wh', dehumidifier: 'dehum' }[type];
  if (key) return s.series[key][t] > 0.05 ? { on: true, kw: s.series[key][t], text: kw(s.series[key][t]) } : { on: false, kw: 0, text: 'off' };
  if (MANAGED.includes(type)) {
    const job = s.starts.find((j) => j.device === type && j.start <= now && now < j.end);
    const next = s.starts.filter((j) => j.device === type && j.start > now).sort((x, y) => (x.start < y.start ? -1 : 1))[0];
    if (job) return { on: true, kw: 0, text: `running until ${when(job.end, false)}` };
    return { on: false, kw: 0, text: next && minutesBetween(now, next.start) <= 24 * 60 ? `starts at ${when(next.start, false)}` : 'off' };
  }
  return { on: false, kw: 0, text: 'not managed', unmanaged: true };
}

function roomAt(x, y) {
  return plan.home.rooms.find((r) => x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h);
}

function renderPlan() {
  const { rooms, devices } = plan.home;
  const roomMarkup = rooms.map((r) => {
    const on = plan.selected === r.id;
    return `<g class="room ${on ? 'selected' : ''}" data-kind="room" data-id="${r.id}" tabindex="0" role="button" aria-label="Room ${esc(r.name)}">
      <rect class="floor" x="${r.x}" y="${r.y}" width="${r.w}" height="${r.h}"/>
      <rect class="tiles" x="${r.x}" y="${r.y}" width="${r.w}" height="${r.h}" fill="url(#planTiles)"/>
      <rect class="walls" x="${r.x}" y="${r.y}" width="${r.w}" height="${r.h}"/>
      <text class="room-name" x="${r.x + 18}" y="${r.y + 34}">${esc(r.name.toUpperCase())}</text>
      <text class="room-load" x="${r.x + 18}" y="${r.y + 58}" data-room="${r.id}"></text>
      ${on ? `<g class="handle" data-kind="resize" data-id="${r.id}"><rect x="${r.x + r.w - 30}" y="${r.y + r.h - 30}" width="38" height="38" fill="transparent"/><path d="M${r.x + r.w - 20} ${r.y + r.h - 6} L${r.x + r.w - 6} ${r.y + r.h - 20} M${r.x + r.w - 12} ${r.y + r.h - 6} L${r.x + r.w - 6} ${r.y + r.h - 12}"/></g>` : ''}
    </g>`;
  }).join('');
  const deviceMarkup = devices.map((d) => {
    const item = CATALOG[d.type] || CATALOG.other;
    return `<g class="device-mark ${plan.selected === d.id ? 'selected' : ''}" data-kind="device" data-id="${d.id}" data-type="${d.type}" transform="translate(${d.x} ${d.y})" tabindex="0" role="button" aria-label="${esc(d.name || item.name)}">
      <circle class="hit" r="44"/><circle class="pulse" r="34"/>
      <rect class="disc" x="-30" y="-30" width="60" height="60" rx="18"/>
      <g class="glyph">${item.icon}</g><circle class="dot" cx="24" cy="-24" r="7"/>
      <g class="label"><rect class="label-bg" rx="11"/><text class="device-name">${esc(d.name || item.name)}</text><text class="device-state"></text></g></g>`;
  }).join('');
  $('plan').innerHTML = `<svg viewBox="0 0 ${PLAN.width} ${PLAN.height}" aria-label="Floor plan of the home: drag rooms and appliances" id="planSvg">
    <defs><pattern id="planGrid" width="20" height="20" patternUnits="userSpaceOnUse"><circle cx="10" cy="10" r="1.2" class="plan-grid"/></pattern>
      <pattern id="planTiles" width="40" height="40" patternUnits="userSpaceOnUse"><path d="M40 0H0V40" fill="none" class="plan-tile"/></pattern></defs>
    <rect width="${PLAN.width}" height="${PLAN.height}" fill="url(#planGrid)" data-kind="floor"/>
    ${roomMarkup}${deviceMarkup}</svg>`;
  renderPlanStatus();
}

function fitRoomNames() {
  // A room name longer than its room gets a smaller font, down to 10 px.
  plan.home.rooms.forEach((room) => {
    const label = document.querySelector(`.room[data-id="${room.id}"] .room-name`);
    if (!label) return;
    label.style.fontSize = '';
    const room_space = room.w - 30, used = label.getComputedTextLength();
    if (used > room_space) label.style.fontSize = `${Math.max(10, 16 * room_space / used)}px`;
  });
}

function placeLabels() {
  // A pill with name and state for each device, below it, beside it or above it: wherever it covers least.
  const obstacles = plan.home.devices.map((d) => ({ x0: d.x - 32, x1: d.x + 32, y0: d.y - 32, y1: d.y + 32, owner: d.id }));
  plan.home.rooms.forEach((r) => obstacles.push({ x0: r.x + 10, x1: r.x + r.w - 10, y0: r.y + 12, y1: r.y + 62 }));
  const overlap = (b, o) => Math.max(0, Math.min(b.x1, o.x1) - Math.max(b.x0, o.x0)) * Math.max(0, Math.min(b.y1, o.y1) - Math.max(b.y0, o.y0));
  plan.home.devices.forEach((d) => {
    const mark = document.querySelector(`.device-mark[data-id="${d.id}"]`);
    if (!mark) return;
    const name = mark.querySelector('.device-name'), status = mark.querySelector('.device-state');
    const width = Math.max(name.getComputedTextLength(), status.getComputedTextLength()) + 22;
    const height = 42;
    const candidates = [[0, 38], [38 + width / 2, -height / 2], [-38 - width / 2, -height / 2], [0, -38 - height],
      [-width / 3, 38], [width / 3, 38]];
    const boxOf = ([dx, top]) => ({ x0: d.x + dx - width / 2, x1: d.x + dx + width / 2, y0: d.y + top, y1: d.y + top + height });
    const cost = (c) => {
      const b = boxOf(c);
      const outside = b.x0 < 0 || b.x1 > PLAN.width || b.y0 < 0 || b.y1 > PLAN.height ? 1e6 : 0;
      return outside + obstacles.reduce((sum, o) => sum + (o.owner === d.id ? 0 : overlap(b, o)), 0);
    };
    const best = candidates.reduce((pick, c) => (cost(c) < cost(pick) ? c : pick), candidates[0]);
    const [dx, top] = best;
    obstacles.push(boxOf(best));
    const bg = mark.querySelector('.label-bg');
    bg.setAttribute('x', dx - width / 2); bg.setAttribute('y', top); bg.setAttribute('width', width); bg.setAttribute('height', height);
    name.setAttribute('x', dx); name.setAttribute('y', top + 18);
    status.setAttribute('x', dx); status.setAttribute('y', top + 34);
  });
}

function renderPlanStatus() {
  const running = [];
  const roomLoad = {};
  document.querySelectorAll('.device-mark').forEach((mark) => {
    const live = liveState(mark.dataset.type);
    const device = plan.home.devices.find((d) => d.id === mark.dataset.id);
    mark.classList.toggle('running', live.on);
    mark.classList.toggle('unmanaged', Boolean(live.unmanaged));
    mark.querySelector('.device-state').textContent = live.text;
    const room = device && roomAt(device.x, device.y);
    if (room && live.kw) roomLoad[room.id] = (roomLoad[room.id] || 0) + live.kw;
  });
  document.querySelectorAll('.room-load').forEach((label) => { label.textContent = roomLoad[label.dataset.room] ? `⚡ ${kw(roomLoad[label.dataset.room])}` : ''; });
  fitRoomNames();
  placeLabels();
  allDevices().forEach((d) => {
    const live = liveState(d.type);
    if (live.on) running.push(`${esc(d.name || CATALOG[d.type]?.name || '')} <b>${esc(live.text)}</b>${plan.layout.floors.length > 1 ? ` <i>${esc(d.floor)}</i>` : ''}`);
  });
  $('planLive').innerHTML = running.length ? `<span class="live-dot"></span>Running now: ${running.map((text) => `<span class="live-chip">${text}</span>`).join('')}`
    : '<span class="live-dot off"></span>No managed appliance is running right now.';
}

function renderCatalog() {
  $('catalog').innerHTML = Object.entries(CATALOG).map(([type, item]) => {
    const taken = MANAGED.includes(type) && allDevices().some((d) => d.type === type);
    return `<button class="add-device ${MANAGED.includes(type) ? 'managed' : ''}" data-add="${type}" ${taken ? 'disabled' : ''} title="${taken ? 'Already in the home' : `Add: ${item.name}`}">
      <svg viewBox="-16 -16 32 32" aria-hidden="true"><g class="glyph">${item.icon}</g></svg><span>${item.name}</span>${taken ? '<em>added</em>' : ''}</button>`;
  }).join('');
}

// Brand -> how Home Assistant reaches the device. Official integrations unless marked; the list is a starting point.
const INTEGRATIONS = [
  { brands: ['bosch', 'siemens', 'neff', 'gaggenau', 'balay', 'pitsos', 'constructa'], name: 'Home Connect', can: 'cycle state and, if the appliance has "Remote Start", a start sent by HouseMind' },
  { brands: ['samsung'], name: 'SmartThings', can: 'state, consumption and, on compatible models, remote start' },
  { brands: ['lg'], name: 'LG ThinQ', can: 'cycle state and, on compatible models, remote start' },
  { brands: ['miele'], name: 'Miele', can: 'cycle state, time left and, with "SmartStart", a start at the chosen time' },
  { brands: ['whirlpool', 'maytag', 'kitchenaid'], name: 'Whirlpool Appliances', can: 'cycle state; the start depends on the model' },
  { brands: ['haier', 'candy', 'hoover'], name: 'hOn (community integration)', can: 'state and some commands, unofficial' },
  { brands: ['electrolux', 'aeg'], name: 'Electrolux (community integration)', can: 'state and some commands, unofficial' },
  { brands: ['daikin'], name: 'Daikin AC', can: 'mode, setpoint and power: HouseMind can shift its work' },
  { brands: ['mitsubishi'], name: 'MELCloud', can: 'mode, setpoint and power' },
  { brands: ['tesla'], name: 'Tesla Powerwall / Tesla Fleet', can: 'battery charge, power and, for the car, start and stop of charging' },
  { brands: ['enphase'], name: 'Enphase Envoy', can: 'solar production and battery' },
  { brands: ['solaredge'], name: 'SolarEdge', can: 'solar production and battery' },
  { brands: ['fronius'], name: 'Fronius', can: 'solar production and battery' },
  { brands: ['sma'], name: 'SMA', can: 'solar production' },
  { brands: ['huawei'], name: 'Huawei Solar (community integration)', can: 'solar production and battery, unofficial' },
  { brands: ['shelly'], name: 'Shelly', can: 'measured consumption and switching the plug on or off' },
];

function integrationFor(brand) {
  const words = (brand || '').toLowerCase().split(/[^a-z0-9]+/);
  return INTEGRATIONS.find((item) => item.brands.some((b) => words.includes(b)));
}

function renderIntegration(device) {
  const box = $('integration');
  if (!box) return;
  const found = integrationFor(device.brand);
  box.className = `integration ${found ? 'found' : ''}`;
  box.innerHTML = !device.brand
    ? '<b>Connection</b><span>Type the brand: HouseMind tells you how to connect it to Home Assistant.</span>'
    : found
      ? `<b>Home Assistant: ${esc(found.name)}</b><span>Gives ${esc(found.can)}.</span>`
      : `<b>No known integration for ${esc(device.brand)}</b><span>With a smart plug that measures consumption (for example Shelly) HouseMind sees what it uses; to shift its start it needs a model with remote start.</span>`;
}

function renderSpec(device) {
  const box = $('deviceSpec');
  if (!box) return;
  const spec = device.spec;
  if (!spec) { box.innerHTML = ''; return; }
  const rows = [['Maximum power', spec.max_power_kw, 'kW'], ['Energy per cycle', spec.cycle_energy_kwh, 'kWh'], ['Cycle length', spec.cycle_minutes, 'min'],
    ['Yearly consumption', spec.yearly_kwh, 'kWh'], ['Energy class', spec.energy_class, ''], ['Remote start', spec.remote_start, ''],
    ['Integration', spec.home_assistant_integration, '']].filter(([, v]) => v !== null && v !== undefined && v !== '');
  box.innerHTML = `<b>The assistant's estimate for ${esc([device.brand, device.model].filter(Boolean).join(' '))}</b>
    <dl>${rows.map(([k, v, unit]) => `<dt>${k}</dt><dd>${esc(typeof v === 'number' ? num(v, v < 10 ? 2 : 0) : String(v))}${unit ? ` ${unit}` : ''}</dd>`).join('')}</dl>
    ${spec.note ? `<p>${esc(spec.note)}</p>` : ''}<em>To check on the label or in the manual: the optimizer uses the consumption measured at home.</em>`;
}

function renderDetail() {
  const box = $('planDetail');
  const room = plan.home.rooms.find((r) => r.id === plan.selected);
  const device = plan.home.devices.find((d) => d.id === plan.selected);
  if (room) {
    const inside = plan.home.devices.filter((d) => roomAt(d.x, d.y) === room).map((d) => d.name || CATALOG[d.type]?.name);
    box.innerHTML = `<div class="detail-head"><span class="detail-icon room-icon" aria-hidden="true"></span><div><h3>${esc(room.name)}</h3><span class="tag">Room</span></div></div>
      <label for="roomName">Name</label><input id="roomName" value="${esc(room.name)}" maxlength="30">
      <p class="hint">${inside.length ? `Inside: ${esc(inside.join(', '))}.` : 'No appliance inside.'} Drag to move it; use the bottom right corner to resize it.</p>
      <button class="ghost danger" id="removeItem">Delete the room</button>`;
    $('roomName').addEventListener('input', (event) => {
      room.name = event.target.value; saveHome();
      const label = document.querySelector(`[data-id="${room.id}"] .room-name`); if (label) label.textContent = room.name.toUpperCase();
      box.querySelector('h3').textContent = room.name;
    });
  } else if (device) {
    const item = CATALOG[device.type] || CATALOG.other;
    const where = roomAt(device.x, device.y);
    const live = liveState(device.type);
    const managed = MANAGED.includes(device.type);
    box.innerHTML = `<div class="detail-head"><svg class="detail-icon ${live.on ? 'on' : ''}" viewBox="-16 -16 32 32" aria-hidden="true"><g class="glyph">${item.icon}</g></svg>
      <div><h3>${esc(device.name || item.name)}</h3><span class="tag ${managed ? 'managed' : ''}">${managed ? 'Managed by HouseMind' : 'Only on the plan'}</span></div></div>
      <p class="detail-live ${live.on ? 'on' : ''}">${live.on ? '● ' : '○ '}${esc(live.text)}${where ? ` · ${esc(where.name)}` : ''}</p>
      <p class="hint">${typeNote(device.type)}</p>
      ${device.type === 'other' ? `<label for="deviceName">Name</label><input id="deviceName" value="${esc(device.name || '')}" maxlength="30" placeholder="e.g. Hair dryer">` : ''}
      <div class="two"><div><label for="deviceBrand">Brand</label><input id="deviceBrand" value="${esc(device.brand || '')}" autocomplete="off" placeholder="e.g. Bosch"></div>
      <div><label for="deviceModel">Model</label><input id="deviceModel" value="${esc(device.model || '')}" autocomplete="off" placeholder="e.g. SMS4HVI33E"></div></div>
      <div class="integration" id="integration"></div>
      <button class="ghost" id="askSpec">Estimate the specifications with the assistant</button><span class="hint spec-status" id="specStatus"></span>
      <div class="spec" id="deviceSpec"></div>
      <button class="ghost danger" id="removeItem">Remove from the home</button>`;
    [['deviceBrand', 'brand'], ['deviceModel', 'model'], ['deviceName', 'name']].forEach(([id, key]) => {
      $(id)?.addEventListener('input', (event) => {
        device[key] = event.target.value;
        saveHome();
        if (key === 'name') { document.querySelector(`[data-id="${device.id}"] .device-name`).textContent = device.name || item.name; box.querySelector('h3').textContent = device.name || item.name; placeLabels(); }
        if (key === 'brand') renderIntegration(device);
      });
    });
    renderIntegration(device);
    renderSpec(device);
    $('askSpec').addEventListener('click', async () => {
      if (!device.brand) { $('specStatus').textContent = 'Type the brand first.'; return; }
      $('askSpec').disabled = true;
      $('specStatus').textContent = 'Asking the assistant…';
      try {
        const response = await fetch('/api/device-info', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ type: item.name, brand: device.brand, model: device.model || '' }) });
        const answer = await response.json();
        if (!response.ok) throw new Error(answer.error);
        device.spec = answer;
        saveHome();
        $('specStatus').textContent = '';
        renderSpec(device);
      } catch (problem) {
        $('specStatus').textContent = problem.message || 'Assistant not reachable.';
      } finally {
        $('askSpec').disabled = false;
      }
    });
  } else {
    const floor = plan.home;
    box.innerHTML = `<div class="detail-head"><span class="detail-icon room-icon" aria-hidden="true"></span><div><h3>${esc(floor.name)}</h3><span class="tag">Floor or area</span></div></div>
      <label for="floorName">Name</label><input id="floorName" value="${esc(floor.name)}" maxlength="30">
      <p class="hint">${floor.rooms.length} rooms, ${floor.devices.length} appliances. Tap a room or an appliance to edit it; drag them to move them.</p>
      <button class="ghost danger" id="removeFloor" ${plan.layout.floors.length < 2 ? 'disabled title="The home needs at least one floor"' : ''}>Delete this floor</button>`;
    $('floorName').addEventListener('input', (event) => { floor.name = event.target.value; saveHome(); box.querySelector('h3').textContent = floor.name; renderFloorTabs(); });
    $('removeFloor').addEventListener('click', () => {
      plan.layout.floors.splice(plan.floor, 1);
      useFloor(plan.floor - 1);
      planChanged();
    });
    return;
  }
  $('removeItem').addEventListener('click', () => {
    plan.home.rooms = plan.home.rooms.filter((r) => r.id !== plan.selected);
    plan.home.devices = plan.home.devices.filter((d) => d.id !== plan.selected);
    plan.selected = null;
    planChanged();
  });
}

function planChanged() {
  saveHome();
  renderFloorTabs();
  renderPlan();
  renderCatalog();
  renderDetail();
}

function select(id) {
  if (plan.selected === id) return;
  plan.selected = id;
  renderPlan();
  renderDetail();
}

function pointIn(event) {
  const svg = $('planSvg');
  const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
  return { x: point.x, y: point.y };
}

function setUpPlan() {
  plan.layout = loadHome();
  useFloor(0);
  const area = $('plan');
  area.addEventListener('pointerdown', (event) => {
    const target = event.target.closest('[data-kind]');
    if (!target) return;
    const { kind, id } = target.dataset;
    if (kind === 'floor') { select(null); return; }
    const owner = kind === 'device' ? plan.home.devices.find((d) => d.id === id) : plan.home.rooms.find((r) => r.id === id);
    const wasSelected = plan.selected === id;
    const at = pointIn(event);
    // A room moves only once selected, so a finger can still scroll the page across it.
    if (kind === 'device' || kind === 'resize' || wasSelected) {
      plan.drag = { kind, id, start: at, x: owner.x, y: owner.y, w: owner.w, h: owner.h, moved: false };
      event.preventDefault();
    }
    if (kind !== 'resize') select(id);
  });
  addEventListener('pointermove', (event) => {
    const drag = plan.drag;
    if (!drag) return;
    const at = pointIn(event);
    const dx = at.x - drag.start.x, dy = at.y - drag.start.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    if (drag.kind === 'device') {
      const device = plan.home.devices.find((d) => d.id === drag.id);
      device.x = clamp(snap(drag.x + dx), 30, PLAN.width - 30);
      device.y = clamp(snap(drag.y + dy), 30, PLAN.height - 60);
      document.querySelector(`[data-id="${device.id}"]`).setAttribute('transform', `translate(${device.x} ${device.y})`);
    } else {
      const room = plan.home.rooms.find((r) => r.id === drag.id);
      if (drag.kind === 'room') {
        room.x = clamp(snap(drag.x + dx), 0, PLAN.width - room.w);
        room.y = clamp(snap(drag.y + dy), 0, PLAN.height - room.h);
      } else {
        room.w = clamp(snap(drag.w + dx), 80, PLAN.width - room.x);
        room.h = clamp(snap(drag.h + dy), 80, PLAN.height - room.y);
      }
      renderPlan();
    }
  });
  addEventListener('pointerup', () => {
    if (plan.drag?.moved) { saveHome(); renderDetail(); }
    plan.drag = null;
  });
  area.addEventListener('keydown', (event) => {
    const target = event.target.closest('[data-kind]');
    if (!target) return;
    const { kind, id } = target.dataset;
    if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); select(id); document.querySelector(`[data-id="${id}"]`)?.focus(); return; }
    const move = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
    if (!move) return;
    event.preventDefault();
    const owner = kind === 'device' ? plan.home.devices.find((d) => d.id === id) : plan.home.rooms.find((r) => r.id === id);
    owner.x = clamp(owner.x + move[0] * PLAN.snap, 0, PLAN.width - (owner.w || 30));
    owner.y = clamp(owner.y + move[1] * PLAN.snap, 0, PLAN.height - (owner.h || 60));
    saveHome(); renderPlan(); document.querySelector(`[data-id="${id}"]`)?.focus();
  });
  $('catalog').addEventListener('click', (event) => {
    const button = event.target.closest('[data-add]');
    if (!button) return;
    const count = plan.home.devices.length;
    const device = { id: newId('d'), type: button.dataset.add, x: 100 + (count * 70) % 800, y: 100 + (count * 50) % 400 };
    plan.home.devices.push(device);
    plan.selected = device.id;
    planChanged();
  });
  $('addRoom').addEventListener('click', () => {
    const room = { id: newId('r'), name: 'New room', x: 40, y: 40, w: 200, h: 160 };
    plan.home.rooms.push(room);
    plan.selected = room.id;
    planChanged();
  });
  $('resetPlan').addEventListener('click', () => {
    plan.layout = structuredClone(DEFAULT_HOME);
    useFloor(0);
    plan.selected = null;
    planChanged();
  });
  $('floorTabs').addEventListener('click', (event) => {
    if (event.target.closest('#addFloor')) {
      plan.layout.floors.push({ id: newId('f'), name: `Floor ${plan.layout.floors.length + 1}`, rooms: [{ id: newId('r'), name: 'New room', x: 40, y: 40, w: 400, h: 300 }], devices: [] });
      useFloor(plan.layout.floors.length - 1);
      plan.selected = null;
      planChanged();
      $('floorName')?.select();
      return;
    }
    const tab = event.target.closest('[data-floor]');
    if (!tab) return;
    useFloor(Number(tab.dataset.floor));
    plan.selected = null;
    renderFloorTabs(); renderPlan(); renderDetail();
  });
  renderFloorTabs(); renderPlan(); renderCatalog(); renderDetail();
}

// Alerts: fixed rules decide whether to tell the residents something now; otherwise HouseMind stays silent.
const ALERT_RULES = { surplusKwh: 2, lookAheadH: 6, batteryFull: 0.9, exportKw: 0.3, startSoonH: 3, eveningImportKwh: 3, cloudy: 70 };

function alertsAt(t) {
  const s = scenario().series, capacity = data.meta.battery.capacity_kwh, now = data.times[t];
  const ahead = (key, hoursAhead) => s[key].slice(t, t + 4 * hoursAhead).reduce((sum, v) => sum + v, 0) * STEP_H;
  const hourOf = (k) => data.times[Math.min(k, data.times.length - 1)].slice(11, 16);
  const out = [];
  // Sun the home will not use: a good moment for a load that can wait.
  const surplus = ahead('export', ALERT_RULES.lookAheadH);
  if (surplus >= ALERT_RULES.surplusKwh) {
    const exportSteps = s.export.slice(t, t + 4 * ALERT_RULES.lookAheadH).map((v, k) => [v, k]).filter(([v]) => v > 0.1);
    const from = hourOf(t + exportSteps[0][1]), to = hourOf(t + exportSteps[exportSteps.length - 1][1] + 1);
    out.push({ kind: 'sun', icon: '☀️', title: `Between ${from} and ${to} about ${num(surplus)} kWh of sun will be left over`,
      text: 'A good moment for a wash, the dishwasher or charging the car: otherwise it goes to the grid.' });
  }
  // Exporting now: whatever can run now uses the home's own sun instead of selling it.
  if (s.export[t] > ALERT_RULES.exportKw) {
    const full = state.battery && s.soc[t] / capacity >= ALERT_RULES.batteryFull;
    const tariff = data.meta.tariff;
    const low = tariff ? Math.min(tariff.f1, tariff.f2, tariff.f3) : 0, high = tariff ? Math.max(tariff.f1, tariff.f2, tariff.f3) : 0;
    const worth = tariff ? ` Sold, it earns €${num(tariff.export, 2)} per kWh; bought back later it costs €${num(low, 2)}–${num(high, 2)}.` : '';
    out.push({ kind: 'battery', icon: full ? '🔋' : '⚡', title: `${full ? 'Battery full: you are' : 'You are'} selling ${kw(s.export[t])} to the grid now`,
      text: `If you have a wash, the dishwasher or the car to charge, start them now.${worth}` });
  }
  // A cycle the plan has moved will start soon.
  const soon = scenario().starts.filter((job) => job.start > now && minutesBetween(now, job.start) <= 60 * ALERT_RULES.startSoonH && minutesBetween(job.release, job.start) > 0)
    .sort((x, y) => (x.start < y.start ? -1 : 1))[0];
  if (soon) {
    out.push({ kind: 'plan', icon: '🧺', title: `${NAMES[soon.device] || soon.device}: will start at ${when(soon.start, false)}`,
      text: `Loaded at ${when(soon.release, false)}, moved by ${duration(minutesBetween(soon.release, soon.start))} to use the sun. Nothing to do.` });
  }
  // Clouds or rain on the way while the sun is up.
  const w = data.weather;
  if (w) {
    const next = Array.from({ length: 12 }, (_, k) => t + 1 + k).filter((k) => k < data.times.length);
    const rainAt = next.find((k) => w.rain_mm_h[k] > 0.3), cloudAt = next.find((k) => w.cloud_pct[k] >= ALERT_RULES.cloudy);
    const sunUp = data.pv[t] > 0.3;
    if (sunUp && rainAt !== undefined && w.rain_mm_h[t] <= 0.3) {
      out.push({ kind: 'weather', icon: '🌧️', title: `Rain on the way around ${hourOf(rainAt)}`, text: 'Solar will drop: HouseMind keeps more charge in the battery for later.' });
    } else if (sunUp && cloudAt !== undefined && w.cloud_pct[t] < ALERT_RULES.cloudy) {
      out.push({ kind: 'weather', icon: '☁️', title: `Clouds on the way around ${hourOf(cloudAt)}`, text: 'Less sun in the next hours.' });
    }
  }
  // An evening that will buy a lot from the grid: avoid big loads.
  const hour = Number(now.slice(11, 13));
  if (hour >= 16 && hour < 19) {
    const evening = ahead('import', 5);
    if (evening >= ALERT_RULES.eveningImportKwh) {
      out.push({ kind: 'import', icon: '⚡', title: `Tonight you will buy about ${num(evening)} kWh from the grid`, text: 'If you can, put off large loads that can wait until tomorrow morning.' });
    }
  }
  return out;
}

const COOLDOWN_H = 3;  // the same kind of alert is not sent again within 3 hours

function renderAlerts() {
  const items = alertsAt(state.t).map((alert) => {
    // Already sent? Look back hour by hour for the first time this kind fired in the cooldown.
    let sentAt = null;
    for (let h = COOLDOWN_H; h >= 1; h--) {
      const k = state.t - 4 * h;
      if (k >= 0 && alertsAt(k).some((other) => other.kind === alert.kind)) { sentAt = data.times[k]; break; }
    }
    return { ...alert, sentAt };
  });
  const fresh = items.filter((item) => !item.sentAt), sent = items.filter((item) => item.sentAt);
  const sentLine = sent.length ? `<li class="alert-sent-line">Already sent in the last ${COOLDOWN_H} hours, not repeated: ${sent.map((item) => `${item.icon} ${esc(item.title)}`).join(' · ')}</li>` : '';
  $('alerts').innerHTML = fresh.length
    ? fresh.map((item) => `<li class="alert ${item.kind}"><span class="alert-icon" aria-hidden="true">${item.icon}</span><div><b>${esc(item.title)}</b><span>${esc(item.text)}</span><em class="new">To send now</em></div></li>`).join('') + sentLine
    : `<li class="alert quiet"><span class="alert-icon" aria-hidden="true">🤫</span><div><b>No new alert</b><span>Nothing new to tell you right now: HouseMind stays silent.</span></div></li>${sentLine}`;
}

// House rules: edited here, saved by the server in demo/house-rules.json, applied by the optimizer notebook.
const RULE_DEVICES = { washer: 'The washer', dryer: 'The dryer', dishwasher: 'The dishwasher' };
const RULE_ICONS = { tariff: '💶', comfort: '🌡️', away_widen: '🏃', battery_reserve: '🔋', humidity_max: '💧', heat_pump_min_on: '♨️', max_delay: '⏳', quiet_hours: '🌙',
  temperature_window: '🕒', battery_window: '🔋', finish_by: '🏁' };
const RULE_TEMPLATES = {
  quiet_hours: () => ({ type: 'quiet_hours', device: 'dishwasher', from: '23:00', to: '07:00' }),
  max_delay: () => ({ type: 'max_delay', device: 'washer', hours: 4 }),
  finish_by: () => ({ type: 'finish_by', device: 'washer', time: '20:00' }),
  temperature_window: () => ({ type: 'temperature_window', from: '23:00', to: '07:00', min_c: 21, max_c: 25 }),
  battery_window: () => ({ type: 'battery_window', from: '18:00', to: '22:00', percent: 50 }),
};
const rulesState = { list: [], saved: '[]', modified: null, poll: null };

function ruleSentence(rule, k) {
  const n = (field, step, min, max, width = 64) => `<input class="rule-input" type="number" data-k="${k}" data-field="${field}" value="${rule[field]}" step="${step}" min="${min}" max="${max}" style="width:${width}px" aria-label="${field}">`;
  const time = (field) => `<input class="rule-input" type="time" data-k="${k}" data-field="${field}" value="${rule[field]}" aria-label="${field}">`;
  const device = `<select class="rule-input" data-k="${k}" data-field="device" aria-label="Appliance">${Object.entries(RULE_DEVICES).map(([v, label]) => `<option value="${v}" ${rule.device === v ? 'selected' : ''}>${label}</option>`).join('')}</select>`;
  const euro = (field, max) => `€${n(field, 0.01, 0, max, 72)}`;
  return {
    tariff: () => `Tariff: F1 (weekdays 8–19) ${euro('f1', 1)}, F2 ${euro('f2', 1)}, F3 (nights and Sundays) ${euro('f3', 1)} per kWh; energy sold is paid ${euro('export', 0.5)} per kWh`,
    comfort: () => `${rule.season === 'cool' ? 'In summer (cooling)' : 'In winter (heating)'}, with someone home, temperature between ${n('min_c', 0.5, 15, 30)} and ${n('max_c', 0.5, 16, 32)} °C`,
    away_widen: () => `With nobody home and the alarm armed, the band widens by ${n('degrees', 0.5, 0, 5)} °C`,
    battery_reserve: () => `The battery never goes below ${n('percent', 5, 5, 90)} %`,
    humidity_max: () => `Indoor humidity at most ${n('percent', 1, 40, 65)} %`,
    heat_pump_min_on: () => `Once started, the heat pump runs at least ${n('hours', 1, 1, 6)} hours`,
    max_delay: () => `${device} may wait at most ${n('hours', 0.5, 0, 24)} hours after it is loaded`,
    quiet_hours: () => `${device} never runs between ${time('from')} and ${time('to')}`,
    finish_by: () => `${device} must have finished by ${time('time')}`,
    temperature_window: () => `Between ${time('from')} and ${time('to')}, temperature between ${n('min_c', 0.5, 15, 30)} and ${n('max_c', 0.5, 16, 32)} °C`,
    battery_window: () => `Between ${time('from')} and ${time('to')}, keep the battery at least at ${n('percent', 5, 10, 95)} %`,
  }[rule.type]();
}

function renderRules() {
  const removable = (rule) => rule.type in RULE_TEMPLATES;
  $('rules').innerHTML = rulesState.list.map((rule, k) => `<li class="rule ${rule.enabled ? '' : 'off'}">
    <span class="rule-icon" aria-hidden="true">${RULE_ICONS[rule.type] || '•'}</span>
    <span class="rule-text">${ruleSentence(rule, k)}</span>
    <label class="switch" title="${rule.enabled ? 'On' : 'Off: the default value applies'}"><input type="checkbox" data-k="${k}" data-field="enabled" ${rule.enabled ? 'checked' : ''}><span></span></label>
    ${removable(rule) ? `<button class="rule-remove" type="button" data-remove="${k}" aria-label="Remove the rule">✕</button>` : '<span class="rule-remove-space"></span>'}</li>`).join('');
  if (!rulesState.list.some((rule) => rule.type === 'finish_by' && rule.enabled)) {
    $('rules').insertAdjacentHTML('beforeend', `<li class="rule-tip">💡 <span>The more time the appliances have, the more sun they can use: for example <b>"The washer must have finished by 18:00"</b>: loaded in the morning, it can wait for the early afternoon sun instead of starting within 4 hours. Use <b>+ Finished by…</b>.</span></li>`);
  }
  const dirty = JSON.stringify(rulesState.list) !== rulesState.saved;
  const applied = data.meta.rules?.modified, stale = rulesState.modified && applied && rulesState.modified > applied + 1;
  const running = rulesState.run?.state === 'running';
  $('rulesStatus').textContent = running ? 'Recalculating…' : dirty ? 'Unsaved changes' : stale ? 'Saved, to recalculate' : 'Applied in the data shown';
  $('rulesStatus').className = `pill ${running ? 'busy' : dirty || stale ? 'warn' : 'ok'}`;
  $('rulesApply').disabled = running;
  $('rulesReset').disabled = running || !dirty;
}

async function loadRules() {
  try {
    const answer = await (await fetch('/api/rules')).json();
    if (answer.error) throw new Error(answer.error);
    rulesState.list = answer.rules;
    rulesState.saved = JSON.stringify(answer.rules);
    rulesState.modified = answer.modified;
    rulesState.run = answer.run;
    renderRules();
    if (answer.run?.state === 'running') watchRun();
  } catch (problem) {
    $('rules').innerHTML = `<li class="rule off"><span class="rule-text">Rules not available: ${esc(problem.message || 'server not running')}.</span></li>`;
    $('rulesStatus').textContent = 'Not available';
  }
}

function watchRun() {
  clearInterval(rulesState.poll);
  rulesState.poll = setInterval(async () => {
    const run = await (await fetch('/api/optimizer/status')).json();
    rulesState.run = run;
    $('rulesMessage').textContent = run.message;
    renderRules();
    if (run.state !== 'running') {
      clearInterval(rulesState.poll);
      if (run.state === 'done') {
        try { sessionStorage.setItem('housemind-t', String(state.t)); } catch { /* storage blocked: start from the morning */ }
        location.reload();
      }
    }
  }, 3000);
}

function setUpRules() {
  $('rules').addEventListener('input', (event) => {
    const { k, field } = event.target.dataset;
    if (k === undefined) return;
    const rule = rulesState.list[Number(k)];
    rule[field] = field === 'enabled' ? event.target.checked : event.target.type === 'number' ? Number(event.target.value) : event.target.value;
    if (field === 'enabled') renderRules(); else { const dirty = JSON.stringify(rulesState.list) !== rulesState.saved; $('rulesStatus').textContent = dirty ? 'Unsaved changes' : 'Applied in the data shown'; $('rulesStatus').className = `pill ${dirty ? 'warn' : 'ok'}`; $('rulesReset').disabled = !dirty; }
  });
  $('rules').addEventListener('click', (event) => {
    const button = event.target.closest('[data-remove]');
    if (!button) return;
    rulesState.list.splice(Number(button.dataset.remove), 1);
    renderRules();
  });
  document.querySelector('.rules-add').addEventListener('click', (event) => {
    const kind = event.target.closest('[data-add-rule]')?.dataset.addRule;
    if (!kind) return;
    rulesState.list.push({ id: newId(`${kind.replace('_', '-')}-`), ...RULE_TEMPLATES[kind](), enabled: true });
    renderRules();
  });
  $('rulesReset').addEventListener('click', () => { rulesState.list = JSON.parse(rulesState.saved); $('rulesMessage').textContent = ''; renderRules(); });
  $('rulesApply').addEventListener('click', async () => {
    $('rulesMessage').textContent = 'Saving the rules…';
    const saved = await fetch('/api/rules', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ rules: rulesState.list }) });
    const answer = await saved.json();
    if (!saved.ok) { $('rulesMessage').textContent = answer.error; return; }
    rulesState.list = answer.rules; rulesState.saved = JSON.stringify(answer.rules); rulesState.modified = answer.modified;
    const started = await fetch('/api/optimizer/run', { method: 'POST' });
    const run = await started.json();
    rulesState.run = run;
    $('rulesMessage').textContent = started.ok ? 'Recalculating the four weeks: a few minutes…' : run.error;
    renderRules();
    if (started.ok || run.state === 'running') watchRun();
  });
  loadRules();
}

// Alarm: it follows the simulated alarm of the home; a press arms or disarms it by hand until the simulated alarm changes
// (someone leaves or comes back), as a real system would. Armed with nobody home, the comfort band is wider.
function simulatedAlarm(t) {
  return Boolean(data.alarm?.armed[t]);
}

function alarmOn(t = state.t) {
  const manual = state.alarmManual;
  if (manual && simulatedAlarm(t) === manual.simulated) return manual.value;
  state.alarmManual = null;
  return simulatedAlarm(t);
}

function awayWiden() {
  const rule = data.meta.rules?.applied?.find((r) => r.type === 'away_widen');
  return rule ? rule.degrees : 1.5;
}

function renderAlarm() {
  const on = alarmOn();
  $('alarm').setAttribute('aria-pressed', on);
  $('alarm').textContent = `${on ? 'Alarm armed' : 'Alarm off'}${state.alarmManual ? ' · by hand' : ''}`;
  if (ha.connected && ha.alarm !== on) {
    ha.alarm = on;
    post('/api/ha/controls', { alarm: on }).catch(() => {});
  }
}

function setAlarmByHand(value) {
  state.alarmManual = value === simulatedAlarm(state.t) ? null : { value, simulated: simulatedAlarm(state.t) };
  renderAlarm();
  renderScene();
}

function renderMoment() {
  $('now').textContent = when(data.times[state.t]);
  renderHero();
  renderScene();
  renderEnergy();
  renderSoc();
  renderTable();
  renderAgenda();
  renderAlarm();
  renderAlerts();
  renderHistory();
  renderPlanStatus();
  sendMomentSoon();
  if (plan.home?.devices.some((d) => d.id === plan.selected)) renderDetail();
}

function renderAll() {
  renderHero();
  renderMoment();
}

function stop() {
  clearInterval(state.timer);
  state.timer = null;
  $('play').textContent = '▶';
  $('play').setAttribute('aria-label', 'Play the week');
}

function setToggle(button, key) {
  button.addEventListener('click', () => {
    state[key] = !state[key];
    button.setAttribute('aria-pressed', state[key]);
    renderAll();
    if (ha.connected) post('/api/ha/controls', { [key]: state[key] }).catch(() => {});
  });
}

// Home Assistant: the page sends each moment's values (as if they came from the home's meters) and follows the two
// switches, so changing them in Home Assistant changes the scenario here. The server holds the token.
const ha = { connected: false, timer: null, poll: null };
const post = async (url, body) => {
  const response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!response.ok) throw new Error(response.status);
  return response.json();
};

function sendMomentSoon() {
  if (!ha.connected) return;
  clearTimeout(ha.timer);
  ha.timer = setTimeout(() => {
    const s = scenario().series, t = state.t, capacity = data.meta.battery.capacity_kwh;
    const r = (v) => Math.round(v * 100) / 100;
    const alerts = alertsAt(t);
    post('/api/ha/moment', {
      solar_kw: r(data.pv[t]), home_kw: r(s.load[t]), import_kw: r(s.import[t]), export_kw: r(s.export[t]),
      battery_pct: state.battery ? Math.round(100 * s.soc[t] / capacity) : 0, battery_kw: state.battery ? r(s.charge[t] - s.discharge[t]) : 0,
      heat_pump_kw: r(s.hp[t]), indoor_c: Math.round(10 * s.temp[t]) / 10, indoor_rh: Math.round(s.rh[t]),
      moment: when(data.times[t]), advice: alerts.length ? alerts[0].title : 'No alert',
    }).catch(() => setHaStatus(false, 'Home Assistant does not answer'));
  }, 300);
}

function setHaStatus(connected, message) {
  ha.connected = connected;
  $('haStatus').textContent = connected ? 'Home Assistant: connected' : 'Home Assistant: not connected';
  $('haStatus').title = message;
  $('haStatus').classList.toggle('on', connected);
}

async function followControls() {
  try {
    const controls = await (await fetch('/api/ha/controls')).json();
    let changed = false;
    [['battery', 'battery'], ['climate', 'climate']].forEach(([key, id]) => {
      if (typeof controls[key] === 'boolean' && controls[key] !== state[key]) {
        state[key] = controls[key];
        $(id).setAttribute('aria-pressed', state[key]);
        changed = true;
      }
    });
    if (typeof controls.alarm === 'boolean' && controls.alarm !== alarmOn()) {
      ha.alarm = controls.alarm;
      state.alarmManual = controls.alarm === simulatedAlarm(state.t) ? null : { value: controls.alarm, simulated: simulatedAlarm(state.t) };
      renderAlarm(); renderScene();
    }
    if (changed) renderAll();
  } catch {
    // Home Assistant restarting: the next round tries again.
  }
}

async function setUpHomeAssistant() {
  try {
    const status = await (await fetch('/api/ha/status')).json();
    setHaStatus(status.connected, status.message);
  } catch {
    setHaStatus(false, 'HouseMind server not running');
  }
  if (!ha.connected) return;
  ha.alarm = alarmOn();
  await post('/api/ha/controls', { battery: state.battery, climate: state.climate, alarm: ha.alarm }).catch(() => {});
  sendMomentSoon();
  ha.poll = setInterval(followControls, 3000);
}

// Chat: the question goes to demo/server.py with the state shown on the page; the server holds the LLM key.
const chat = { messages: [], busy: false };
const SUGGESTIONS = ['What is happening right now?', 'Why was the washer moved?', 'When is the best time for the dishwasher today?',
  'How much have I saved this week?'];

function chatContext() {
  const s = scenario(), t = state.t, series = s.series, capacity = data.meta.battery.capacity_kwh;
  const r = (v, d = 2) => Math.round(v * 10 ** d) / 10 ** d;
  const next = hours().slice(0, 24).map((row) => ({ time: row.time.slice(11, 16), sun_kw: r(row.pv), consumption_kw: r(row.total),
    buying_kw: r(row.imp), selling_kw: r(row.exp), battery_pct: state.battery ? Math.round(100 * row.soc / capacity) : null }));
  const now = data.times[t];
  const limit = data.times[Math.min(t + WINDOW, data.times.length - 1)];
  return {
    moment: when(now), scenario: { battery: state.battery, heat_pump_managed: state.climate },
    alarm: { armed: alarmOn(t), by_hand: Boolean(state.alarmManual), someone_home: Boolean(data.alarm?.home[t]) },
    now: { sun_kw: r(data.pv[t]), home_kw: r(series.load[t]), buying_from_grid_kw: r(series.import[t]), selling_to_grid_kw: r(series.export[t]),
      battery_pct: state.battery ? Math.round(100 * series.soc[t] / capacity) : null, charging_kw: r(series.charge[t]), discharging_kw: r(series.discharge[t]),
      heat_pump_kw: r(series.hp[t]), water_heater_kw: r(series.wh[t]), dehumidifier_kw: r(series.dehum[t]), appliances_kw: r(series.cycles[t]),
      indoor_temperature_c: r(series.temp[t], 1), humidity_pct: Math.round(series.rh[t]) },
    next_24_hours: next,
    appliances: s.starts.filter((job) => job.end > now && job.start <= limit).map((job) => ({
      appliance: NAMES[job.device] || job.device, loaded: when(job.release), starts: when(job.start), ends: when(job.end) })),
    week: { bought_kwh: r(s.summary.import, 1), sold_kwh: r(s.summary.export, 1), self_sufficiency_pct: r(s.summary.self_sufficiency, 1),
      outside_comfort_c_h: r(s.summary.comfort_gap, 1), nist_house_kwh: r(data.baseline.Measured.import, 1),
      nist_house_with_battery_kwh: r(data.baseline['Measured + battery'].import, 1) },
    home: plan.layout ? allDevices().map((d) => ({ type: CATALOG[d.type]?.name || d.type, name: d.name || '', brand: d.brand || '', model: d.model || '',
      floor: d.floor, room: d.room })) : [],
  };
}

function formatAnswer(text) {
  // The assistant's small markup, made safe: **bold**, lines starting with "- " as a list, "Tip:" as a tip.
  const inline = (line) => esc(line.replace(/<[^>]*>/g, '').trim()).replace(/\*\*(.+?)\*\*/g, '<b>$1</b>');  // no HTML from the model, not even as text
  const out = [];
  let list = [];
  const flush = () => { if (list.length) { out.push(`<ul>${list.map((item) => `<li>${item}</li>`).join('')}</ul>`); list = []; } };
  text.split('\n').map((line) => line.trim()).filter(Boolean).forEach((line) => {
    if (/^[-•*] /.test(line)) { list.push(inline(line.replace(/^[-•*] /, ''))); return; }
    flush();
    out.push(/^tip:/i.test(line) ? `<p class="tip">💡 ${inline(line)}</p>` : `<p>${inline(line)}</p>`);
  });
  flush();
  return out.join('');
}

function addMessage(role, text) {
  const item = document.createElement('div');
  item.className = `msg ${role}`;
  if (role === 'assistant') item.innerHTML = formatAnswer(text); else item.textContent = text;
  $('chatLog').append(item);
  $('chatLog').scrollTop = $('chatLog').scrollHeight;
  return item;
}

async function sendQuestion(question) {
  question = question.trim();
  if (!question || chat.busy) return;
  chat.busy = true;
  $('chatSend').disabled = true;
  $('chatInput').value = '';
  $('chatSuggest').innerHTML = '';
  addMessage('user', question);
  chat.messages.push({ role: 'user', content: question });
  const waiting = addMessage('assistant thinking', 'Thinking…');
  try {
    const response = await fetch('/api/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ messages: chat.messages, context: chatContext() }) });
    const answer = await response.json().catch(() => ({ error: `Unreadable answer from the server (${response.status}).` }));
    waiting.remove();
    if (!response.ok || answer.error) {
      chat.messages.pop();
      addMessage('error', answer.error || `Error ${response.status}.`);
    } else {
      chat.messages.push({ role: 'assistant', content: answer.reply });
      addMessage('assistant', answer.reply);
    }
  } catch {
    waiting.remove();
    chat.messages.pop();
    addMessage('error', 'The chat server does not answer: start the demo with python demo/server.py.');
  } finally {
    chat.busy = false;
    $('chatSend').disabled = false;
    $('chatInput').focus();
  }
}

async function setUpChat() {
  $('chatSuggest').innerHTML = SUGGESTIONS.map((text) => `<button type="button">${esc(text)}</button>`).join('');
  $('chatSuggest').addEventListener('click', (event) => { if (event.target.matches('button')) sendQuestion(event.target.textContent); });
  $('chatForm').addEventListener('submit', (event) => { event.preventDefault(); sendQuestion($('chatInput').value); });
  try {
    const health = await (await fetch('/api/health')).json();
    $('chatStatus').textContent = health.llm ? health.model : 'LLM key missing';
  } catch {
    $('chatStatus').textContent = 'Chat server not running';
  }
}

// Weeks: one per season, each replayed by the optimizer notebook with the house rules (or cut from the full-year run).
const WEEK_KEY = 'housemind-week';
let currentWeek = 'week-summer.json';
let year = null;

function lastStep() {
  return data.times.length - WINDOW - 1;
}

async function loadWeek(file, keepMoment = false) {
  stop();
  data = await (await fetch(file)).json();
  currentWeek = file;
  try { localStorage.setItem(WEEK_KEY, file); } catch { /* storage blocked: the summer week next time */ }
  const last = lastStep();
  const slider = $('time');
  slider.max = last;
  let kept = null;
  try { kept = sessionStorage.getItem('housemind-t'); sessionStorage.removeItem('housemind-t'); } catch { /* storage blocked */ }
  state.t = keepMoment && kept !== null ? Math.min(Number(kept), last) : Math.min(data.times.findIndex((text) => text.endsWith('T07:00')), last);
  state.alarmManual = null;
  slider.value = state.t;
  $('days').innerHTML = data.times.map((text, i) => [text, i]).filter(([text, i]) => text.endsWith('T00:00') && i <= last)
    .map(([text, i]) => `<span style="left:${(100 * i / last).toFixed(2)}%">${new Date(`${text}:00`).toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric' })}</span>`).join('');
  const [from, to] = data.meta.period;
  const day = (text) => new Date(`${text}T12:00`).toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: 'numeric' });
  $('note').textContent = `Week from ${day(from)} to ${day(to)} on the NIST house, with a simulated battery. The future shown is what the replay did, not the plan made at that moment. `
    + 'The optimizer sees the forecasts of the models for the sun and the non-controllable consumption.'
    + ' It follows the house rules: recalculating updates all four weeks.';
  const best = {};
  data.times.forEach((text, i) => { const key = text.slice(11, 16); best[key] = Math.max(best[key] || 0, data.pv[i]); });
  clearLevel = data.times.map((text) => best[text.slice(11, 16)]);
  document.querySelectorAll('#seasons [data-week]').forEach((button) => button.setAttribute('aria-pressed', button.dataset.week === file));
  if (rulesState.list.length) renderRules();
  renderAll();
  renderYear();
}

function renderYear() {
  if (!year) return;
  const months = year.months;
  const name = (m) => new Date(`${m}-15T12:00`).toLocaleDateString('en-GB', { month: 'short' });
  const saved = 100 * (1 - year.totals.housemind / year.totals.nist_battery);
  const bill = typeof year.totals.housemind_eur === 'number'
    ? `<span>Net bill of the year: <b class="eur">${euro(year.totals.housemind_eur)}</b> against ${euro(year.totals.nist_battery_eur)}</span>` : '';
  $('yearTotal').innerHTML = `<b>−${num(saved)} %</b><span>${num(year.totals.housemind)} kWh against ${num(year.totals.nist_battery)} for the NIST house with the same battery</span>${bill}`;
  $('yearLegend').innerHTML = '<span><i style="background:var(--muted-bar)"></i>NIST house with the same battery</span><span><i style="background:var(--accent)"></i>HouseMind</span>';
  const box = $('year');
  const width = Math.max(box.clientWidth, 300), height = 210;
  const left = 36, right = 8, top = 22, bottom = 24;
  const topValue = Math.ceil(Math.max(...months.map((m) => m.nist_battery)) / 100) * 100;
  const band = (width - left - right) / months.length;
  const barWidth = Math.min(22, band * 0.32);
  const y = (v) => top + (height - top - bottom) * (1 - v / topValue);
  const shown = data.meta.period[0].slice(0, 7);
  const bar = (x, v, color) => { const Y = y(v), h = Math.max(y(0) - Y, 1), r = Math.min(4, h, barWidth / 2);
    return `<path fill="${color}" d="M${x} ${Y + h} V${Y + r} Q${x} ${Y} ${x + r} ${Y} H${x + barWidth - r} Q${x + barWidth} ${Y} ${x + barWidth} ${Y + r} V${Y + h} Z"/>`; };
  const ticks = [0, topValue / 2, topValue].map((v) => `<line class="grid-line" x1="${left}" x2="${width - right}" y1="${y(v)}" y2="${y(v)}"/><text class="axis" x="${left - 6}" y="${y(v) + 4}" text-anchor="end">${num(v)}</text>`).join('');
  const bars = months.map((m, i) => {
    const cx = left + band * (i + 0.5);
    const pct = 100 * (1 - m.housemind / m.nist_battery);
    return `${m.month === shown ? `<rect x="${cx - band / 2 + 2}" y="${top - 18}" width="${band - 4}" height="${height - top - bottom + 18}" rx="8" class="year-current"/>` : ''}
      ${bar(cx - barWidth - 1, m.nist_battery, 'var(--muted-bar)')}${bar(cx + 1, m.housemind, 'var(--accent)')}
      <text class="direct" x="${cx}" y="${Math.min(y(m.nist_battery), y(m.housemind)) - 6}" text-anchor="middle">−${num(pct)}%</text>
      <text class="axis" x="${cx}" y="${height - 7}" text-anchor="middle">${name(m.month)}</text>`;
  }).join('');
  box.innerHTML = `<svg viewBox="0 0 ${width} ${height}" height="${height}" role="img" aria-label="kWh bought from the grid each month: NIST house with battery and HouseMind">${ticks}${bars}
    <rect id="yearHit" x="${left}" y="0" width="${width - left - right}" height="${height}" fill="transparent"/></svg>`;
  const hit = box.querySelector('#yearHit');
  const move = (event) => {
    const rect = box.querySelector('svg').getBoundingClientRect();
    const i = Math.max(0, Math.min(months.length - 1, Math.floor((event.clientX - rect.left - left) / band)));
    const m = months[i];
    tip(event, new Date(`${m.month}-15T12:00`).toLocaleDateString('en-GB', { month: 'long', year: 'numeric' }), [
      ['NIST house with battery', `${num(m.nist_battery)} kWh`], ['HouseMind', `${num(m.housemind)} kWh`], ['Saved', `${num(m.nist_battery - m.housemind)} kWh`],
      ...(typeof m.housemind_eur === 'number' ? [['Net bill', `${euro(m.housemind_eur)} against ${euro(m.nist_battery_eur)}`]] : [])]);
  };
  hit.addEventListener('pointermove', move);
  hit.addEventListener('pointerdown', move);
  hit.addEventListener('pointerleave', () => { $('tooltip').hidden = true; });
}

async function start() {
  const slider = $('time');
  slider.addEventListener('input', () => { stop(); state.t = Number(slider.value); renderMoment(); });
  $('play').addEventListener('click', () => {
    if (state.timer) { stop(); return; }
    $('play').textContent = '❚❚';
    $('play').setAttribute('aria-label', 'Pause');
    state.timer = setInterval(() => {
      state.t = state.t >= lastStep() ? 0 : state.t + 1;
      slider.value = state.t;
      renderMoment();
    }, 250);
  });
  setToggle($('battery'), 'battery');
  setToggle($('climate'), 'climate');
  $('alarm').addEventListener('click', () => setAlarmByHand(!alarmOn()));
  $('seasons').addEventListener('click', (event) => {
    const button = event.target.closest('[data-week]');
    if (button && button.dataset.week !== currentWeek) loadWeek(button.dataset.week);
  });
  $('legend').innerHTML = `${STACK.map(({ name, color }) => `<span><i style="background:var(${color})"></i>${name}</span>`).join('')}<span><i class="line" style="background:var(--s-sun)"></i>Sun</span>`;
  try { year = await (await fetch('year.json')).json(); } catch { $('yearHint').textContent = 'Summary of the year not available: year.json is missing.'; }
  let first = 'week-summer.json';
  try { first = localStorage.getItem(WEEK_KEY) || first; } catch { /* storage blocked */ }
  try {
    data = await (await fetch(first)).json();
  } catch {
    first = 'week-summer.json';
    data = await (await fetch(first)).json();
  }
  buildScene();
  setUpPlan();
  setUpChat();
  setUpRules();
  await loadWeek(first, true);
  setUpHomeAssistant();
  new ResizeObserver(() => { renderEnergy(); renderSoc(); renderHistory(); renderYear(); }).observe($('energy'));
}

start();
