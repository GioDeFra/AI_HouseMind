// The home and its plan for everyone in the family (HOUSE-111): saving, advice, consumption and production,
// forecasts with their band, the plan of each device, comfort.
'use strict';

const $ = (id) => document.getElementById(id);
const NAMES = { consumption: 'Consumo', pv: 'Fotovoltaico', heat_pump: 'Pompa di calore' };

function el(tag, attributes, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attributes || {})) {
    if (k === 'class') node.className = v;
    else if (v !== undefined && v !== null) node.setAttribute(k, v);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined) node.append(child.nodeType ? child : String(child));
  }
  return node;
}

function svg(tag, attributes) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attributes)) node.setAttribute(k, v);
  return node;
}

const hour = (t) => new Date(t).toLocaleTimeString('it-IT', { hour: '2-digit', minute: '2-digit' });
const euro = (v) => (v === null || v === undefined ? '-' : `${v.toFixed(2).replace('.', ',')} €`);

// A small line chart: lines {name, values}, an optional band {low, high}, times on the horizontal axis.
function chart(times, lines, band) {
  const width = 640, height = 160, pad = 28;
  const all = [...lines.flatMap((l) => l.values), ...(band ? [...band.low, ...band.high] : [])].filter((v) => v !== null);
  const top = Math.max(0.1, ...all);
  const x = (i) => pad + (i * (width - 2 * pad)) / Math.max(times.length - 1, 1);
  const y = (v) => height - pad - (v / top) * (height - 2 * pad);
  const root = svg('svg', { viewBox: `0 0 ${width} ${height}`, class: 'chart', role: 'img' });
  if (band) {
    const upper = band.high.map((v, i) => `${x(i)},${y(v)}`);
    const lower = band.low.map((v, i) => `${x(i)},${y(v)}`).reverse();
    root.append(svg('polygon', { points: [...upper, ...lower].join(' '), class: 'band' }));
  }
  lines.forEach((line, k) => {
    const points = line.values.map((v, i) => (v === null ? null : `${x(i)},${y(v)}`)).filter(Boolean);
    root.append(svg('polyline', { points: points.join(' '), class: `line line-${k}` }));
  });
  for (let i = 0; i < times.length; i += Math.max(1, Math.floor(times.length / 6))) {
    const label = svg('text', { x: x(i), y: height - 6, class: 'axis' });
    label.textContent = hour(times[i]);
    root.append(label);
  }
  const scale = svg('text', { x: 2, y: pad, class: 'axis' });
  scale.textContent = `${top.toFixed(1)} kW`;
  root.append(scale);
  const legend = el('p', { class: 'hint' }, lines.map((l, k) => el('span', { class: `legend line-${k}` }, `${l.name} `)));
  return el('div', {}, root, legend);
}

function failed(part) {
  return part && part.error ? el('p', { class: 'hint' }, `Non disponibile ora: ${part.error}`) : null;
}

function show(data) {
  const plan = data.plan || {};
  $('savings').replaceChildren(
    el('div', {}, el('strong', {}, euro(plan.saving_today_eur)), el('p', { class: 'hint' }, 'risparmio di oggi')),
    el('div', {}, el('strong', {}, euro(plan.saving_month_eur)), el('p', { class: 'hint' }, 'risparmio del mese')),
    el('div', {}, el('strong', {}, euro(plan.plan ? plan.plan.saving_eur : null)), el('p', { class: 'hint' }, 'previsto nelle prossime 24 ore')),
  );
  $('advice').replaceChildren(...((plan.advice || []).map((a) => el('li', {}, a.text))));
  if (!(plan.advice || []).length) $('advice').replaceChildren(el('li', { class: 'hint' }, 'Nessun consiglio per ora.'));

  const today = data.today || {};
  $('today').replaceChildren(failed(today) || chart((today.consumption || []).map((p) => p.start), [
    { name: 'Consumo', values: (today.consumption || []).map((p) => p.kw) },
    { name: 'Fotovoltaico', values: (today.pv || []).map((p) => p.kw) },
  ]));

  const forecasts = (data.forecasts || {}).forecasts || {};
  $('forecasts').replaceChildren(failed(data.forecasts) || el('div', {}, Object.entries(forecasts).map(([q, f]) => el('div', {},
    el('h3', {}, `${NAMES[q] || q} (${f.source === 'baseline' ? 'regola di base' : 'modello'})`),
    chart(f.steps.map((s) => s.valid_at), [{ name: 'mediana', values: f.steps.map((s) => s.p50) }],
      { low: f.steps.map((s) => s.p10), high: f.steps.map((s) => s.p90) })))));

  const p = plan.plan;
  $('plan').replaceChildren(failed(plan) || (p ? chart(p.hours,
    Object.entries(p.devices).map(([device, kw]) => ({ name: device, values: kw }))) : el('p', { class: 'hint' }, 'Nessun piano ancora.')));
  if (p && p.fallback) $('plan').append(el('p', { class: 'hint' }, `Piano di sicurezza: ${p.reason}`));

  const c = plan.comfort;
  $('comfort').replaceChildren(c ? el('p', {},
    c.temperature !== null ? `Temperatura ${c.temperature.toFixed(1)} °C` : '',
    c.low !== null && c.low !== undefined ? ` (fascia ${c.low}–${c.high} °C)` : '',
    c.humidity !== null && c.humidity !== undefined ? `, umidità ${Math.round(c.humidity)} %` : '') : el('p', { class: 'hint' }, 'Nessun sensore interno.'));
}

async function load() {
  try {
    const response = await fetch('api/dashboard');
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || response.statusText);
    $('message').hidden = true;
    show(data);
  } catch (e) {
    $('message').textContent = e.message;
    $('message').hidden = false;
  }
}

// the assistant (HOUSE-112): the LLM the user set, or a plain answer from the plan
$('chat').addEventListener('submit', async (event) => {
  event.preventDefault();
  $('answer').textContent = '…';
  try {
    const response = await fetch('api/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question: $('question').value }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || response.statusText);
    $('answer').textContent = data.answer + (data.source === 'template' ? ' (risposta semplice: nessun LLM disponibile)' : '');
  } catch (e) {
    $('answer').textContent = e.message;
  }
});

$('refresh').addEventListener('click', load);
load();
setInterval(load, 5 * 60 * 1000);
