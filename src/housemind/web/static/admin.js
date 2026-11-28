// Control page for the administrators of Home Assistant (D-38, D-40).
'use strict';

const $ = (id) => document.getElementById(id);
const MODE_LABELS = { manual: 'manuale', advice: 'consigli', trial: 'prova', automatic: 'automatico', paused: 'in pausa' };
// what became of each command (HOUSE-120): read back from Home Assistant
const RESULT_LABELS = {
  pending: 'in attesa', sent: 'inviato', failed: 'non inviato', confirmed: 'confermato', not_followed: 'non seguito',
  overridden: 'cambiato a mano', refused: 'rifiutato dai controlli', replaced: 'sostituito da uno più recente',
};
const STATUS_LABELS = { ok: 'ok', error: 'in errore', starting: 'in avvio', stopping: 'in arresto', unknown: 'non risponde' };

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
  if (!rows.length) return el('p', { class: 'hint' }, 'Niente da mostrare.');
  return el('table', {}, el('tr', {}, head.map((h) => el('th', {}, h))), rows.map((r) => el('tr', {}, r.map((c) => el('td', {}, c)))));
}

function failed(part) {
  return part && part.error ? el('p', { class: 'error' }, `Non disponibile: ${part.error}`) : null;
}

const percent = (v) => (v === null || v === undefined ? '-' : `${Math.round(v * 100)} %`);
const number = (v, digits = 3) => (v === null || v === undefined ? '-' : Number(v).toFixed(digits));
const when = (text) => (text ? new Date(text).toLocaleString('it-IT') : '-');

async function act(promise, done) {
  try {
    await promise;
    if (done) message(done, 'ok');
    await load();
  } catch (e) {
    message(e.message, 'error');
  }
}

function showServices(services) {
  $('services').replaceChildren(table(['Servizio', 'Stato', 'Ultimo segnale', 'Errore'],
    Object.entries(services).map(([name, s]) => [name, STATUS_LABELS[s.status] || s.status,
      s.seconds_ago === null ? '-' : `${s.seconds_ago} s fa`, s.error || ''])));
}

function showPlans(plans) {
  // D-70: how long the plans take on this server, and which devices the latest one moves
  if (!plans || !plans.count) { $('plan-solve').textContent = 'Nessun piano nelle ultime 24 ore.'; return; }
  const left = Object.entries(plans.left_alone).map(([d, why]) => `${d} (${why})`).join('; ');
  $('plan-solve').textContent = `Piani nelle ultime 24 ore: ${plans.count}, risolti in ${number(plans.median_s, 2)} s `
    + `(mediana), al peggio ${number(plans.worst_s, 1)} s; l'ultimo in ${number(plans.last_s, 2)} s`
    + `${plans.fallback ? `, piano di sicurezza: ${plans.reason}` : ''}. `
    + `Nel piano: ${plans.in_plan.length ? plans.in_plan.join(', ') : 'solo la batteria'}.`
    + `${left ? ` Sul loro controllo: ${left}.` : ''}`
    + stateText(plans.state || {});
}

function stateText(state) {
  // HOUSE-108: whether the plan started from the battery's and the tank's measured state, and how old it was
  const parts = Object.entries(state).map(([device, s]) => `${device} ${s.source === 'measured' ? 'misurato' : 'stimato'}`
    + `${s.age_s === null || s.age_s === undefined ? ' (nessuna lettura)' : ` (lettura di ${Math.round(s.age_s / 60)} min fa)`}`);
  return parts.length ? ` Stato di partenza: ${parts.join('; ')}.` : '';
}

function showDevices(modes) {
  if (failed(modes)) { $('devices').replaceChildren(failed(modes)); $('commands').replaceChildren(); return; }
  showPlans(modes.plans);
  $('devices').replaceChildren(table(['Dispositivo', 'Modalità', 'Dal', 'Cambia', 'Per l\'automatico'],
    modes.devices.map((d) => {
      const buttons = ['advice', 'manual', 'paused'].filter((m) => m !== d.mode).map((m) => el('button', {
        type: 'button', onclick: () => act(api('PUT', `api/modes/${d.device}`, { mode: m }), `${d.device}: ${MODE_LABELS[m]}`),
      }, MODE_LABELS[m]));
      if (d.mode === 'trial') {
        buttons.push(el('button', { type: 'button', class: 'primary', onclick: () => act(api('PUT', `api/modes/${d.device}`, { mode: 'automatic' }), `${d.device}: automatico`) }, 'Conferma l\'automatico'));
      } else if (d.mode !== 'automatic') {
        buttons.push(el('button', { type: 'button', disabled: d.missing_for_automatic.length ? 'disabled' : null, onclick: () => act(api('PUT', `api/modes/${d.device}`, { mode: 'trial' }), `${d.device}: prova di 24 ore avviata`) }, 'Avvia la prova'));
      }
      const trial = d.mode === 'trial'
        ? el('div', {}, el('small', {}, `Prova dal ${when(d.trial_started_at)}. Comandi che avrebbe mandato:`),
          el('ul', {}, d.trial.slice(-24).map((t) => el('li', {}, `${when(t.ts)}: ${t.action} ${number(t.value, 2)} kW`))))
        : null;
      return [d.device, MODE_LABELS[d.mode] || d.mode, when(d.since), el('div', { class: 'actions' }, buttons),
        el('div', {}, d.missing_for_automatic.length ? d.missing_for_automatic.join('; ') : 'pronto', trial)];
    })));
  $('commands').replaceChildren(table(['Ora', 'Dispositivo', 'Valore', 'Piano', 'Motivo', 'Esito', 'Dettaglio'],
    modes.commands.map((c) => [when(c.sent_at), c.device, number(c.value, 2), c.plan_id ?? '-', c.reason,
      RESULT_LABELS[c.result] || c.result, c.detail || ''])));
}

function showForecasts(status) {
  if (failed(status)) { $('forecasts').replaceChildren(failed(status)); return; }
  const parts = status.quantities.map((q) => el('div', {},
    el('h3', {}, `${q.quantity}: ${q.in_use === status.baseline ? 'regola di base' : `modello ${q.in_use}`}`),
    el('p', { class: 'hint' }, q.champion ? `Ultimo modello addestrato il ${when(q.champion.trained_at)}.` : 'Nessun modello addestrato ancora.'),
    table(['Giorno', 'Fonte', 'Pinball', 'Errore della mediana', 'Copertura P10–P90'],
      q.evaluations.map((e) => [e.day.slice(0, 10), e.source, number(e.pinball), number(e.mae), percent(e.coverage)])),
    q.drift.length ? el('p', {}, `Drift (PSI) del ${when(q.drift[0].checked_at)}: ${q.drift.map((d) => `${d.feature} ${number(d.psi, 2)}`).join(', ')}`) : null));
  const pending = status.pending.map((p) => p.kind === 'change' ? askChange(p) : el('div', { class: 'card proposed' },
    el('p', {}, `Addestramento di ${p.quantity} in attesa dal ${when(p.created_at)}: ${p.reason}`),
    el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'primary', onclick: () => act(api('POST', `api/training/${p.quantity}`, { approve: true }), 'Addestramento approvato') }, 'Approva'),
      el('button', { type: 'button', onclick: () => act(api('POST', `api/training/${p.quantity}`, { approve: false }), 'Addestramento rifiutato per 7 giorni') }, 'Rifiuta'))));
  $('forecasts').replaceChildren(...pending, ...parts, ...showStudies(status.studies));
}

function showQuestions(found) {
  // D-44: the consumption shows long blocks of a few kW; yes proposes the car in the setup
  const asked = ((found && found.questions) || []).filter((q) => q.kind === 'ev' && q.status === 'pending');
  $('questions').replaceChildren(...asked.map((q) => el('div', { class: 'card proposed' },
    el('p', {}, `Negli ultimi 30 giorni il consumo è salito di circa ${number(q.details.kw, 1)} kW per ore di fila in `
      + `${q.details.days} giorni: c'è un'auto elettrica che si carica in casa?`),
    el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'primary', onclick: () => act(api('POST', 'api/questions/ev', { yes: true }), 'Auto proposta nella configurazione: controllala e salva') }, 'Sì'),
      el('button', { type: 'button', onclick: () => act(api('POST', 'api/questions/ev', { yes: false }), 'Va bene: non lo chiediamo per tre mesi') }, 'No')))));
}

function askChange(p) {
  // an undeclared change (D-61): yes becomes a dated change, no marks the days as exceptional
  const answer = (approve, done) => act(api('POST', `api/training/${p.quantity}`, { approve, kind: 'change', since: p.since }), done);
  return el('div', { class: 'card proposed' },
    el('p', {}, `Le previsioni di ${p.quantity} sbagliano più del solito: è cambiato qualcosa in casa dal ${when(p.since)}?`),
    el('div', { class: 'actions' },
      el('button', { type: 'button', class: 'primary', onclick: () => answer(true, 'Cambio in casa annotato: si riparte dalla regola di base') }, 'Sì, è cambiato'),
      el('button', { type: 'button', onclick: () => answer(false, 'Periodo annotato come eccezionale: non entra negli addestramenti') }, 'No, periodo eccezionale')));
}

function showStudies(studies) {
  if (!studies) return [];
  const last = Object.entries(studies.last).map(([q, s]) => el('li', {},
    `${q}: studio del ${when(s.finished_at)}, finestra ${s.window}, pinball ${number(s.pinball)} (regola di base ${number(s.baseline_pinball)}), copertura ${percent(s.coverage)}`));
  const pcs = studies.pcs.length
    ? `PC abbinati: ${studies.pcs.map((p) => `${p.name} (ultima richiesta ${p.last_seen_at ? when(p.last_seen_at) : 'mai'})`).join(', ')}.`
    : 'Nessun PC abbinato.';
  const due = studies.due.length ? `Studi da fare: ${studies.due.map((s) => `${s.quantity} (${s.reason})`).join(', ')}.` : 'Nessuno studio da fare.';
  return [el('h3', {}, 'Studio sul PC di casa'), el('p', {}, `${pcs} ${due}`),
    studies.waiting_for_pc || !studies.pcs.length
      ? el('p', { class: 'hint' }, 'Nessun PC sta facendo lo studio: la casa resta sulla regola di base o sul modello attuale, riaddestrato ogni settimana.')
      : null,
    last.length ? el('ul', {}, last) : null];
}

function bars(days) {
  return el('span', { class: 'bars', title: days.map(percent).join(' · ') },
    days.map((d) => el('i', { style: `height:${Math.max(2, Math.round(d * 18))}px` })));
}

function showQuality(quality) {
  if (failed(quality)) { $('quality').replaceChildren(failed(quality)); return; }
  const select = $('annotation-sensor');
  select.replaceChildren(el('option', { value: '' }, '—'), ...quality.sensors.map((s) => el('option', { value: s.sensor }, s.sensor)));
  $('quality').replaceChildren(table(['Sensore', 'Ruolo', 'Copertura', 'Per giorno', 'Buco più lungo', 'Scartati', 'Guasti', 'Ultima misura'],
    quality.sensors.map((s) => [s.sensor, s.role, percent(s.coverage), bars(s.days), `${s.longest_gap_h} h`,
      Object.entries(s.refused).map(([rule, n]) => `${rule}: ${n}`).join(', ') || '-', s.faults, when(s.newest)])));
}

function showAnnotations(annotations) {
  if (failed(annotations)) { $('annotations').replaceChildren(failed(annotations)); return; }
  $('annotations').replaceChildren(table(['Tipo', 'Sensore', 'Dal', 'Al', 'Nota', 'Da', ''],
    annotations.annotations.map((a) => [a.kind, a.sensor || 'tutta la casa', when(a.start), when(a.end), a.note, a.source,
      el('button', { type: 'button', onclick: () => act(api('DELETE', `api/annotations/${a.id}`), 'Annotazione tolta') }, 'Togli')])));
}

function showImports(imports) {
  if (failed(imports)) { $('imports').replaceChildren(el('li', {}, imports.error)); return; }
  $('imports').replaceChildren(...imports.imports.map((i) => el('li', {},
    `${i.name}: ${i.accepted} misure, ${i.rejected} scartate `,
    el('button', { type: 'button', onclick: () => act(api('DELETE', `api/history/${i.id}`), 'Import tolto') }, 'Togli'))));
  if (!imports.imports.length) $('imports').replaceChildren(el('li', { class: 'hint' }, 'Nessun file importato.'));
}

function showLlm(llm) {
  if (failed(llm)) { $('llm').replaceChildren(failed(llm)); return; }
  $('llm').replaceChildren(table(['Mese', 'Richieste', 'Token', 'Spesa stimata'],
    llm.months.map((m) => [m.month, m.requests, m.tokens, `${number(m.cost_eur, 2)} €`])));
}

function period() {
  const start = $('annotation-start').value;
  const end = $('annotation-end').value;
  if (!start || !end) throw new Error('Indica inizio e fine del periodo.');
  return { start: new Date(start).toISOString(), end: new Date(end).toISOString() };
}

async function effect() {
  try {
    const result = await api('POST', 'api/annotations/effect', period());
    $('effect').textContent = `Giorni per l'addestramento: ${result.training_days}, dopo l'annotazione ${result.training_days_after}.`;
  } catch (e) {
    message(e.message, 'error');
  }
}

async function annotate() {
  try {
    const body = { ...period(), kind: $('annotation-kind').value, sensor: $('annotation-sensor').value || null, note: $('annotation-note').value };
    await act(api('POST', 'api/annotations', body), 'Annotazione aggiunta');
    $('effect').textContent = '';
  } catch (e) {
    message(e.message, 'error');
  }
}

async function load() {
  const control = await api('GET', 'api/control');
  showServices(control.services);
  showDevices(control.modes);
  showForecasts(control.forecasts);
  showQuestions(control.questions);
  showQuality(control.quality);
  showAnnotations(control.annotations);
  showImports(control.imports);
  showLlm(control.llm);
}

async function start() {
  try {
    const me = await api('GET', 'api/me');
    $('user').textContent = me.user.name || '';
    if (!me.user.is_admin) {
      message('Questa pagina è solo per gli amministratori di Home Assistant.', 'error');
      document.querySelectorAll('section').forEach((s) => { s.hidden = true; });
      return;
    }
    await load();
  } catch (e) {
    message(e.message, 'error');
  }
}

$('refresh').addEventListener('click', () => load().catch((e) => message(e.message, 'error')));
$('all-advice').addEventListener('click', () => act(api('POST', 'api/modes/advice', {}), 'Tutti i dispositivi sono in consigli.'));
$('annotation-effect').addEventListener('click', effect);
$('annotation-add').addEventListener('click', annotate);
$('delete-everything').addEventListener('click', () => {
  if ($('delete-word').value !== 'CANCELLA') { message('Scrivi CANCELLA per confermare.', 'error'); return; }
  act(api('POST', 'api/delete-everything', { confirm: 'CANCELLA' }), 'Tutti i dati della casa sono stati cancellati.');
});
window.addEventListener('DOMContentLoaded', start);
