// Rules of the home with three profiles (D-37), and the sources of home empty and night (D-41): a step of the setup.
'use strict';

const RULE_LABELS = {
  battery_reserve: ['Riserva della batteria', { percent: '%' }],
  comfort_heat: ['Comfort in riscaldamento', { min_c: 'da °C', max_c: 'a °C' }],
  comfort_cool: ['Comfort in raffrescamento', { min_c: 'da °C', max_c: 'a °C' }],
  away_widen: ['Fascia allargata con la casa vuota', { degrees: '°C' }],
  heat_pump_min_on: ['Accensione minima', { hours: 'ore' }],
  hot_water_ready: ['Acqua calda pronta alle', { at: '' }],
  max_delay: ['Ritardo massimo', { hours: 'ore' }],
  quiet_hours: ['Ore di silenzio', { from: 'dalle', to: 'alle' }],
  humidity_max: ['Umidità massima', { percent: '%' }],
  ev_ready_by: ['Auto pronta', { weekday: 'feriali alle', weekend: 'weekend alle', mode: 'modo' }],
  ev_min_charge: ['Carica minima sempre garantita', { percent: '%' }],
};
const EV_MODES = [['ready_by', 'Pronta per le…'], ['solar_only', 'Solo sole'], ['now', 'Subito']];
const PROFILE_NAMES = { saving: 'Risparmio', balanced: 'Equilibrato', comfort: 'Comfort' };
// How much the plan weighs comfort against the bill, the bands staying those of the rules (D-68)
const COMFORT_NAMES = { saving: 'Risparmio', balanced: 'Bilanciato', comfort: 'Comfort' };

HM.state.profile = 'balanced';
HM.state.comfortLevel = 'balanced';
HM.state.rules = null;
HM.state.presence = null;

async function loadRules() {
  if (HM.state.rules) return;
  try {
    const saved = await HM.api('GET', 'api/rules');
    Object.assign(HM.state, {
      profile: saved.profile, rules: saved.rules, presence: saved.presence, comfortLevel: saved.comfort_level || 'balanced',
    });
  } catch (e) {
    await applyProfile(HM.state.profile);  // the home is not saved yet: base rules of the devices on the page
  }
  if (!HM.state.presence) {
    try {
      HM.state.presence = await HM.api('GET', 'api/presence/sources');
    } catch (e) {
      HM.state.presence = { away: { sources: [], people: 'all' }, night: { sources: [], schedule: { weekday: { sleep: '23:00', wake: '07:00' }, weekend: { sleep: '23:30', wake: '08:30' } } } };
    }
  }
}

async function applyProfile(profile) {
  syncDevices();
  const result = await HM.api('POST', 'api/rules/defaults', { profile, devices: HM.state.devices.map((d) => ({ id: d.id, kind: d.kind })) });
  HM.state.profile = profile;
  HM.state.rules = result.rules;
}

function ruleInput(rule, key) {
  const value = rule.params[key];
  if (key === 'mode') {
    return HM.el('select', { onchange: (e) => { rule.params[key] = e.target.value; } },
      EV_MODES.map(([v, label]) => HM.el('option', { value: v, selected: v === value ? 'selected' : null }, label)));
  }
  const isTime = typeof value === 'string';
  return HM.el('input', {
    type: isTime ? 'time' : 'number', step: isTime ? null : '0.5', value,
    onchange: (e) => { rule.params[key] = isTime ? e.target.value : Number(e.target.value); },
  });
}

function showRuleList() {
  const byDevice = {};
  for (const rule of HM.state.rules) (byDevice[rule.device] ||= []).push(rule);
  $('rule-list').replaceChildren(...Object.entries(byDevice).map(([device, rules]) => HM.el('div', { class: 'card' },
    HM.el('h3', {}, device),
    ...rules.map((rule) => {
      const [label, units] = RULE_LABELS[rule.type] || [rule.type, {}];
      return HM.el('div', { class: 'rule' }, HM.el('span', {}, label),
        ...Object.keys(rule.params).map((key) => HM.el('label', { class: 'inline' }, units[key] || key, ruleInput(rule, key))));
    }))));
  if (!HM.state.rules.length) $('rule-list').replaceChildren(HM.el('p', { class: 'hint' }, 'Nessun dispositivo con regole.'));
  $('profiles').replaceChildren(...Object.entries(PROFILE_NAMES).map(([key, label]) => HM.el('label', { class: 'inline' },
    HM.el('input', {
      type: 'radio', name: 'profile', value: key, checked: key === HM.state.profile ? 'checked' : null,
      onchange: async () => { await applyProfile(key); showRuleList(); },
    }), label)));
  $('comfort-levels').replaceChildren(...Object.entries(COMFORT_NAMES).map(([key, label]) => HM.el('label', { class: 'inline' },
    HM.el('input', {
      type: 'radio', name: 'comfort-level', value: key, checked: key === HM.state.comfortLevel ? 'checked' : null,
      onchange: () => { HM.state.comfortLevel = key; },
    }), label)));
}

function sourceRow(question, s, index, all) {
  const move = (step) => {
    const other = index + step;
    if (other < 0 || other >= all.length) return;
    [all[index], all[other]] = [all[other], all[index]];
    showPresence();
  };
  return HM.el('li', {},
    HM.el('label', { class: 'inline' }, HM.el('input', {
      type: 'checkbox', checked: s.enabled ? 'checked' : null,
      onchange: (e) => { s.enabled = e.target.checked; showPresence(); },
    }), `${s.name} (${s.entities.join(', ')})`),
    s.personal ? HM.el('label', { class: 'inline consent' }, HM.el('input', {
      type: 'checkbox', checked: s.consent ? 'checked' : null,
      onchange: (e) => { s.consent = e.target.checked; },
    }), 'Le persone interessate sono d\'accordo') : null,
    HM.el('button', { type: 'button', title: 'Prima', onclick: () => move(-1) }, '↑'),
    HM.el('button', { type: 'button', title: 'Dopo', onclick: () => move(1) }, '↓'));
}

function showPresence() {
  const p = HM.state.presence;
  const list = (question) => HM.el('ol', {}, p[question].sources.map((s, i, all) => sourceRow(question, s, i, all)));
  const time = (day, moment) => HM.el('input', {
    type: 'time', value: p.night.schedule[day][moment], onchange: (e) => { p.night.schedule[day][moment] = e.target.value; },
  });
  $('presence').replaceChildren(
    HM.el('h3', {}, 'Casa vuota'),
    p.away.sources.length ? list('away') : HM.el('p', { class: 'hint' }, 'Nessuna fonte trovata in Home Assistant.'),
    HM.el('label', { class: 'inline' }, 'Con le persone di Home Assistant la casa è vuota quando',
      HM.el('select', { onchange: (e) => { p.away.people = e.target.value; } },
        HM.el('option', { value: 'all', selected: p.away.people === 'all' ? 'selected' : null }, 'sono uscite tutte'),
        HM.el('option', { value: 'any', selected: p.away.people === 'any' ? 'selected' : null }, 'ne basta una fuori'))),
    HM.el('h3', {}, 'Notte'),
    p.night.sources.length ? list('night') : HM.el('p', { class: 'hint' }, 'Nessuna fonte trovata in Home Assistant.'),
    HM.el('p', {}, 'Orario di sonno, sempre l\'ultima fonte:'),
    HM.el('div', { class: 'grid' },
      HM.el('label', {}, 'Feriali, a letto', time('weekday', 'sleep')),
      HM.el('label', {}, 'Feriali, sveglia', time('weekday', 'wake')),
      HM.el('label', {}, 'Weekend, a letto', time('weekend', 'sleep')),
      HM.el('label', {}, 'Weekend, sveglia', time('weekend', 'wake'))));
}

async function preview() {
  try {
    const result = await HM.api('POST', 'api/presence/preview', { presence: HM.state.presence });
    $('presence-preview').replaceChildren(HM.el('table', {},
      HM.el('tr', {}, HM.el('th', {}, 'Ora'), HM.el('th', {}, 'Casa vuota'), HM.el('th', {}, 'Notte')),
      result.hours.map((h) => HM.el('tr', {}, HM.el('td', {}, h.at),
        HM.el('td', {}, `${h.away ? 'sì' : 'no'}${h.away_by ? ` (${h.away_by})` : ''}`),
        HM.el('td', {}, `${h.night ? 'sì' : 'no'} (${h.night_by})`)))));
  } catch (e) {
    HM.message(e.message, 'error');
  }
}

// what each rule costs over a month, from the plans of the last weeks made again without it (D-37, HOUSE-114)
function eur(v) {
  return `${Math.abs(v).toFixed(2).replace('.', ',')} €`;
}

async function showRuleCosts() {
  try {
    const found = await HM.api('GET', 'api/rules/costs');
    const result = found.result;
    if (found.running) $('rule-costs').replaceChildren(HM.el('p', { class: 'hint' }, 'Stima in corso…'));
    else if (!result || !result.plans) $('rule-costs').replaceChildren(HM.el('p', { class: 'hint' }, 'Nessuna stima ancora.'));
    else {
      $('rule-costs').replaceChildren(HM.el('ul', {}, result.rules.map((r) => HM.el('li', {},
        `${r.device}, ${(RULE_LABELS[r.type] || [r.type])[0]}: `,
        r.cost_eur_month >= 0 ? `costa ${eur(r.cost_eur_month)} al mese` : `fa risparmiare ${eur(r.cost_eur_month)} al mese`,
        ` (confronto: ${r.relaxed})`))),
        HM.el('p', { class: 'hint' }, `Su ${result.plans} piani di ${result.days} giorni.`));
    }
    if (found.running) setTimeout(showRuleCosts, 5000);
  } catch (e) {
    $('rule-costs').replaceChildren(HM.el('p', { class: 'hint' }, e.message));
  }
}

$('rule-costs-run').addEventListener('click', async () => {
  await HM.api('POST', 'api/rules/costs', {});
  showRuleCosts();
});

HM.saveRules = async function () {
  await HM.api('PUT', 'api/rules', {
    profile: HM.state.profile, rules: HM.state.rules, presence: HM.state.presence, comfort_level: HM.state.comfortLevel,
  });
  HM.message('Regole salvate: il piano si ricalcola subito.', 'ok');
};

async function showRules() {
  await loadRules();
  showRuleList();
  showPresence();
  showRuleCosts();
}

HM.afterSave = async function (result) {
  if (result.saved && HM.state.rules) await HM.saveRules();
};

HM.addStep({ id: 'rules', title: 'Regole', show: showRules }, 'summary');
$('presence-preview-button').addEventListener('click', preview);
$('save-rules').addEventListener('click', () => HM.saveRules().catch((e) => HM.message(e.message, 'error')));
