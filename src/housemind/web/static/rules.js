// Rules of the home with three profiles (D-37), and the sources of home empty and night (D-41): a step of the setup.
'use strict';

const RULE_LABELS = {
  battery_reserve: ['Battery reserve', { percent: '%' }],
  comfort_heat: ['Comfort when heating', { min_c: 'from °C', max_c: 'to °C' }],
  comfort_cool: ['Comfort when cooling', { min_c: 'from °C', max_c: 'to °C' }],
  away_widen: ['Band widened when the home is empty', { degrees: '°C' }],
  heat_pump_min_on: ['Minimum run', { hours: 'hours' }],
  hot_water_ready: ['Hot water ready at', { at: '' }],
  max_delay: ['Maximum delay', { hours: 'hours' }],
  quiet_hours: ['Quiet hours', { from: 'from', to: 'to' }],
  humidity_max: ['Maximum humidity', { percent: '%' }],
  ev_ready_by: ['Car ready', { weekday: 'weekdays at', weekend: 'weekends at', mode: 'mode' }],
  ev_min_charge: ['Minimum charge always kept', { percent: '%' }],
  finish_by: ['Finished by', { at: '' }],
  temperature_window: ['Temperature in a time window', { from: 'from', to: 'to', min_c: 'from °C', max_c: 'to °C' }],
  battery_window: ['Battery reserve in a time window', { from: 'from', to: 'to', percent: '%' }],
};
// the rules the user can add to a device (D-80); their device kind and starting values come from the web service
const ADD_NAMES = {
  quiet_hours: '+ Quiet hours',
  finish_by: '+ Finished by…',
  temperature_window: '+ Temperature in a time window',
  battery_window: '+ Battery reserve in a time window',
};
const EV_MODES = [['ready_by', 'Ready by…'], ['solar_only', 'Sun only'], ['now', 'Now']];
const PROFILE_NAMES = { saving: 'Saving', balanced: 'Balanced', comfort: 'Comfort' };
// How much the plan weighs comfort against the bill, the bands staying those of the rules (D-68)
const COMFORT_NAMES = { saving: 'Saving', balanced: 'Balanced', comfort: 'Comfort' };

HM.state.profile = 'balanced';
HM.state.comfortLevel = 'balanced';
HM.state.rules = null;
HM.state.addable = {};
HM.state.presence = null;

async function loadRules() {
  if (HM.state.rules) return;
  try {
    const saved = await HM.api('GET', 'api/rules');
    Object.assign(HM.state, {
      profile: saved.profile, rules: saved.rules, presence: saved.presence, comfortLevel: saved.comfort_level || 'balanced',
      addable: saved.addable || {},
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
  // a profile moves the base rules only: the added ones stay, for the devices still on the page
  const ids = new Set(HM.state.devices.map((d) => d.id));
  const added = (HM.state.rules || []).filter((r) => r.added && ids.has(r.device));
  HM.state.rules = result.rules.concat(added);
  HM.state.addable = result.addable || HM.state.addable;
}

function addRule(device, type) {
  const prefix = `${device}:${type}:`;
  const taken = HM.state.rules.filter((r) => r.id.startsWith(prefix)).map((r) => Number(r.id.slice(prefix.length)) || 0);
  const n = Math.max(0, ...taken) + 1;
  HM.state.rules.push({ id: prefix + n, type, device, added: true, params: { ...HM.state.addable[type].params } });
  showRuleList();
}

function removeRule(rule) {
  HM.state.rules = HM.state.rules.filter((r) => r !== rule);
  showRuleList();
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

function addButtons(device) {
  const kind = (HM.state.devices.find((d) => d.id === device) || {}).kind;
  const types = Object.entries(HM.state.addable).filter(([, a]) => a.device_kind === kind).map(([type]) => type);
  return types.length ? HM.el('div', { class: 'rules-add' },
    ...types.map((type) => HM.el('button', { type: 'button', onclick: () => addRule(device, type) }, ADD_NAMES[type] || `+ ${type}`))) : null;
}

function showRuleList() {
  const byDevice = {};
  for (const rule of HM.state.rules) (byDevice[rule.device] ||= []).push(rule);
  $('rule-list').replaceChildren(...Object.entries(byDevice).map(([device, rules]) => HM.el('div', { class: 'card' },
    HM.el('h3', {}, device),
    ...rules.map((rule) => {
      const [label, units] = RULE_LABELS[rule.type] || [rule.type, {}];
      return HM.el('div', { class: rule.added ? 'rule added' : 'rule' }, HM.el('span', {}, label),
        ...Object.keys(rule.params).map((key) => HM.el('label', { class: 'inline' }, units[key] || key, ruleInput(rule, key))),
        rule.added ? HM.el('button', { type: 'button', class: 'remove', title: 'Remove this rule', onclick: () => removeRule(rule) }, 'Remove') : null);
    }),
    addButtons(device))));
  if (!HM.state.rules.length) $('rule-list').replaceChildren(HM.el('p', { class: 'hint' }, 'No device with rules.'));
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
    }), 'The people concerned agree') : null,
    // the order matters only with two sources or more: the first enabled one that answers decides
    all.length > 1 ? HM.el('button', { type: 'button', title: 'Earlier', onclick: () => move(-1) }, '↑') : null,
    all.length > 1 ? HM.el('button', { type: 'button', title: 'Later', onclick: () => move(1) }, '↓') : null);
}

function showPresence() {
  const p = HM.state.presence;
  const list = (question) => HM.el('ol', {}, p[question].sources.map((s, i, all) => sourceRow(question, s, i, all)));
  const time = (day, moment) => HM.el('input', {
    type: 'time', value: p.night.schedule[day][moment], onchange: (e) => { p.night.schedule[day][moment] = e.target.value; },
  });
  $('presence').replaceChildren(
    HM.el('h3', {}, 'Home empty'),
    p.away.sources.length ? list('away') : HM.el('p', { class: 'hint' }, 'No source found in Home Assistant.'),
    HM.el('label', { class: 'inline' }, 'With the people of Home Assistant the home is empty when',
      HM.el('select', { onchange: (e) => { p.away.people = e.target.value; } },
        HM.el('option', { value: 'all', selected: p.away.people === 'all' ? 'selected' : null }, 'all of them are out'),
        HM.el('option', { value: 'any', selected: p.away.people === 'any' ? 'selected' : null }, 'any one of them is out'))),
    HM.el('h3', {}, 'Night'),
    p.night.sources.length ? list('night') : HM.el('p', { class: 'hint' }, 'No source found in Home Assistant.'),
    HM.el('p', {}, 'Sleep schedule, always the last source:'),
    HM.el('div', { class: 'grid' },
      HM.el('label', {}, 'Weekdays, bedtime', time('weekday', 'sleep')),
      HM.el('label', {}, 'Weekdays, wake-up', time('weekday', 'wake')),
      HM.el('label', {}, 'Weekends, bedtime', time('weekend', 'sleep')),
      HM.el('label', {}, 'Weekends, wake-up', time('weekend', 'wake'))));
}

async function preview() {
  try {
    const result = await HM.api('POST', 'api/presence/preview', { presence: HM.state.presence });
    $('presence-preview').replaceChildren(HM.el('table', {},
      HM.el('tr', {}, HM.el('th', {}, 'Hour'), HM.el('th', {}, 'Home empty'), HM.el('th', {}, 'Night')),
      result.hours.map((h) => HM.el('tr', {}, HM.el('td', {}, h.at),
        HM.el('td', {}, `${h.away ? 'yes' : 'no'}${h.away_by ? ` (${h.away_by})` : ''}`),
        HM.el('td', {}, `${h.night ? 'yes' : 'no'} (${h.night_by})`)))));
  } catch (e) {
    HM.message(e.message, 'error');
  }
}

// what each rule costs over a month, from the plans of the last weeks made again without it (D-37, HOUSE-114)
function eur(v) {
  return `€${Math.abs(v).toFixed(2)}`;
}

async function showRuleCosts() {
  try {
    const found = await HM.api('GET', 'api/rules/costs');
    const result = found.result;
    if (found.running) $('rule-costs').replaceChildren(HM.el('p', { class: 'hint' }, 'Estimate running…'));
    else if (!result || !result.plans) $('rule-costs').replaceChildren(HM.el('p', { class: 'hint' }, 'No estimate yet.'));
    else {
      $('rule-costs').replaceChildren(HM.el('ul', {}, result.rules.map((r) => HM.el('li', {},
        `${r.device}, ${(RULE_LABELS[r.type] || [r.type])[0]}: `,
        r.cost_eur_month >= 0 ? `costs ${eur(r.cost_eur_month)} a month` : `saves ${eur(r.cost_eur_month)} a month`,
        ` (compared with: ${r.relaxed})`))),
        HM.el('p', { class: 'hint' }, `Over ${result.plans} plans of ${result.days} days.`));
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
  HM.message('Rules saved: the plan is made again now.', 'ok');
};

async function showRules() {
  syncDevices();  // the devices of the boxes, for the rules that can be added to each
  await loadRules();
  showRuleList();
  showPresence();
  showRuleCosts();
}

HM.afterSave = async function (result) {
  if (result.saved && HM.state.rules) await HM.saveRules();
};

HM.addStep({ id: 'rules', title: 'Rules', show: showRules }, 'summary');
$('presence-preview-button').addEventListener('click', preview);
$('save-rules').addEventListener('click', () => HM.saveRules().catch((e) => HM.message(e.message, 'error')));
