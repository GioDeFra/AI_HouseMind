// Rules of the home with three profiles (D-37), and the sources of home empty and night (D-41): a step of the setup.
'use strict';

// Each rule as a sentence with its values inside, as in the first prototype of the pages, where the rules were agreed
const RULE_ICONS = {
  battery_reserve: '🔋', comfort_heat: '🌡️', comfort_cool: '❄️', away_widen: '🏃', heat_pump_min_on: '♨️',
  hot_water_ready: '🚿', max_delay: '⏳', quiet_hours: '🌙', humidity_max: '💧', ev_ready_by: '🚗', ev_min_charge: '🔌',
  finish_by: '🏁', temperature_window: '🕒', battery_window: '🔋',
};
// short names of the rules, for what each rule costs
const RULE_LABELS = {
  battery_reserve: ['Battery reserve'], comfort_heat: ['Comfort when heating'], comfort_cool: ['Comfort when cooling'],
  away_widen: ['Band widened when the home is empty'], heat_pump_min_on: ['Minimum run'], hot_water_ready: ['Hot water ready'],
  max_delay: ['Maximum delay'], quiet_hours: ['Quiet hours'], humidity_max: ['Maximum humidity'], ev_ready_by: ['Car ready'],
  ev_min_charge: ['Minimum charge'], finish_by: ['Finished by'], temperature_window: ['Temperature in a time window'],
  battery_window: ['Battery reserve in a time window'],
};
// the rules the user can add (D-80); their device kind and starting values come from the web service
const ADD_NAMES = {
  quiet_hours: '+ Quiet hours',
  finish_by: '+ Finished by…',
  temperature_window: '+ Temperature in a time window',
  battery_window: '+ Battery reserve in a time window',
};
const KIND_NAMES = { shiftable_cycle: 'an appliance (washing machine, dishwasher…)', heat_pump: 'a heat pump', battery: 'a battery' };
const EV_MODES = [['ready_by', 'Ready by…'], ['solar_only', 'Sun only'], ['now', 'Now']];
const PROFILE_NAMES = { saving: 'Saving', balanced: 'Balanced', comfort: 'Comfort' };
// How much the plan weighs comfort against the bill, the bands staying those of the rules (D-68)
const COMFORT_NAMES = { saving: 'Saving', balanced: 'Balanced', comfort: 'Comfort' };

HM.state.profile = 'balanced';
HM.state.comfortLevel = 'balanced';
HM.state.rules = null;
HM.state.addable = {};
HM.state.limits = {};
HM.state.presence = null;

async function loadRules() {
  if (HM.state.rules) return;
  try {
    const saved = await HM.api('GET', 'api/rules');
    Object.assign(HM.state, {
      profile: saved.profile, rules: saved.rules, presence: saved.presence, comfortLevel: saved.comfort_level || 'balanced',
      addable: saved.addable || {}, limits: saved.limits || {},
    });
  } catch (e) {
    await applyProfile(HM.state.profile);  // the home is not saved yet: base rules of the devices on the page
  }
  // the sources found in Home Assistant, and every switch or button that can be added to the night (HOUSE-148)
  let found = null;
  try { found = await HM.api('GET', 'api/presence/sources'); } catch (e) { found = null; }
  HM.buttons = (found && found.buttons) || [];
  if (!HM.state.presence) {
    try {
      if (!found) throw new Error('no sources');
      HM.state.presence = { away: found.away, night: found.night };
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
  HM.state.limits = result.limits || HM.state.limits;
}

function devicesOf(kind) {
  return HM.state.devices.filter((d) => d.kind === kind);
}

function deviceName(id) {
  const name = String(id || '').replace(/_/g, ' ');
  return name.charAt(0).toUpperCase() + name.slice(1);
}

function newId(device, type) {
  const prefix = `${device}:${type}:`;
  const taken = HM.state.rules.filter((r) => r.id.startsWith(prefix)).map((r) => Number(r.id.slice(prefix.length)) || 0);
  return prefix + (Math.max(0, ...taken) + 1);
}

function addRule(type) {
  const device = devicesOf(HM.state.addable[type].device_kind)[0].id;
  HM.state.rules.push({ id: newId(device, type), type, device, added: true, params: { ...HM.state.addable[type].params } });
  showRuleList();
}

function removeRule(rule) {
  HM.state.rules = HM.state.rules.filter((r) => r !== rule);
  showRuleList();
}

function sentence(rule) {
  const p = rule.params;
  const n = (key) => {
    const [min, max, step] = (HM.state.limits[rule.type] || {})[key] || [null, null, 0.5];
    return HM.el('input', {
      class: 'rule-input', type: 'number', min, max, step, value: p[key], 'aria-label': key,
      onchange: (e) => { p[key] = Number(e.target.value); },
    });
  };
  const t = (key) => HM.el('input', {
    class: 'rule-input', type: 'time', value: p[key], 'aria-label': key, onchange: (e) => { p[key] = e.target.value; },
  });
  const mode = () => HM.el('select', { class: 'rule-input', onchange: (e) => { p.mode = e.target.value; } },
    EV_MODES.map(([v, label]) => HM.el('option', { value: v, selected: v === p.mode ? 'selected' : null }, label)));
  // an added rule of an appliance can move to another appliance of the home
  const same = rule.added ? devicesOf((HM.state.addable[rule.type] || {}).device_kind) : [];
  const device = same.length > 1
    ? HM.el('select', {
      class: 'rule-input', 'aria-label': 'device',
      onchange: (e) => { rule.device = e.target.value; rule.id = newId(rule.device, rule.type); },
    }, same.map((d) => HM.el('option', { value: d.id, selected: d.id === rule.device ? 'selected' : null }, deviceName(d.id))))
    : HM.el('b', {}, deviceName(rule.device));
  return {
    battery_reserve: () => ['The battery never goes below ', n('percent'), ' %'],
    comfort_heat: () => ['When heating, with people at home, the temperature stays between ', n('min_c'), ' and ', n('max_c'), ' °C'],
    comfort_cool: () => ['When cooling, with people at home, the temperature stays between ', n('min_c'), ' and ', n('max_c'), ' °C'],
    away_widen: () => ['With the home empty, the comfort band widens by ', n('degrees'), ' °C'],
    heat_pump_min_on: () => ['The heat pump, once on, stays on at least ', n('hours'), ' hours'],
    hot_water_ready: () => ['Hot water ready at ', t('at')],
    max_delay: () => [device, ' waits at most ', n('hours'), ' hours after being loaded'],
    quiet_hours: () => [device, ' never runs between ', t('from'), ' and ', t('to')],
    finish_by: () => [device, ' must have finished by ', t('at')],
    humidity_max: () => ['Humidity in the home at most ', n('percent'), ' %'],
    temperature_window: () => ['Between ', t('from'), ' and ', t('to'), ' the temperature stays between ', n('min_c'), ' and ', n('max_c'), ' °C'],
    battery_window: () => ['Between ', t('from'), ' and ', t('to'), ' the battery stays at least at ', n('percent'), ' %'],
    ev_ready_by: () => [device, ' ready on weekdays at ', t('weekday'), ', at weekends at ', t('weekend'), ' ', mode()],
    ev_min_charge: () => [device, ' always keeps at least ', n('percent'), ' %'],
  }[rule.type]?.() || [rule.type];
}

function addButtons() {
  const missing = [];
  const buttons = Object.entries(HM.state.addable).map(([type, a]) => {
    const none = !devicesOf(a.device_kind).length;
    if (none && !missing.includes(KIND_NAMES[a.device_kind])) missing.push(KIND_NAMES[a.device_kind]);
    return HM.el('button', {
      type: 'button', disabled: none ? 'disabled' : null, onclick: () => addRule(type),
      title: none ? `Needs ${KIND_NAMES[a.device_kind]} in the home` : null,
    }, ADD_NAMES[type] || `+ ${type}`);
  });
  return [
    HM.el('div', { class: 'rules-add' }, ...buttons),
    missing.length ? HM.el('p', { class: 'hint' }, `Greyed out until the home has ${missing.join(', ')}: put its sensor in a box in the Sensors step.`) : null,
  ];
}

function showRuleList() {
  const rows = HM.state.rules.map((rule) => HM.el('li', { class: rule.added ? 'rule added' : 'rule' },
    HM.el('span', { class: 'rule-icon', 'aria-hidden': 'true' }, RULE_ICONS[rule.type] || '•'),
    HM.el('span', { class: 'rule-text' }, ...sentence(rule)),
    rule.added
      ? HM.el('button', { type: 'button', class: 'rule-remove', title: 'Remove this rule', 'aria-label': 'Remove this rule', onclick: () => removeRule(rule) }, '✕')
      : HM.el('span', {})));
  const tip = devicesOf('shiftable_cycle').length && !HM.state.rules.some((r) => r.type === 'finish_by')
    ? HM.el('li', { class: 'rule-tip' }, '💡 ', HM.el('span', {}, 'The more time the appliances are given, the more sun they can use: for example ',
      HM.el('b', {}, '"The washing machine must have finished by 18:00"'),
      ': loaded in the morning, it can wait for the early-afternoon sun instead of starting within 4 hours. Use ', HM.el('b', {}, '+ Finished by…'), '.'))
    : null;
  $('rule-list').replaceChildren(
    HM.state.rules.length
      ? HM.el('ul', { class: 'rules' }, ...rows, tip)
      : HM.el('p', { class: 'hint' }, 'No rules yet: the rules come with the devices. Put a battery, a heat pump or an appliance in a box in the Sensors step and its rules appear here.'),
    ...addButtons().filter(Boolean));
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

// any switch, button or on/off sensor of Home Assistant can be a night source, not only those found by name (HOUSE-148)
function nightButtonChoice(p) {
  const taken = new Set(p.night.sources.flatMap((s) => s.entities));
  const free = (HM.buttons || []).filter((b) => !taken.has(b.entity));
  if (!free.length) return null;
  const select = HM.el('select', {}, HM.el('option', { value: '' }, '—'), ...free.map((b) => HM.el('option', { value: b.entity }, `${b.name} (${b.entity})`)));
  return HM.el('div', { class: 'actions' },
    HM.el('label', { class: 'inline' }, 'Add a switch or button of Home Assistant that means "everyone is in bed"', select),
    HM.el('button', {
      type: 'button',
      onclick: () => {
        const found = free.find((b) => b.entity === select.value);
        if (!found) return;
        p.night.sources.push({ kind: 'button', entities: [found.entity], name: found.name, personal: false, enabled: true, consent: false });
        showPresence();
      },
    }, 'Add'));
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
    HM.el('p', { class: 'hint' }, 'First of all comes the night button of HouseMind, on the dashboard and the control page: '
      + 'pressed, everyone is in bed until the next wake-up. Then the sources below, in their order.'),
    p.night.sources.length ? list('night') : HM.el('p', { class: 'hint' }, 'No source found in Home Assistant.'),
    nightButtonChoice(p) || '',  // nothing to add: no "null" on the page
    HM.el('p', {}, 'Sleep schedule, the last source:'),
    HM.el('p', { class: 'hint' }, 'Used only when no source above answers: the night button is not pressed and the sources '
      + 'of Home Assistant are off, unavailable or not chosen. It always answers, so HouseMind never starts a noisy '
      + 'appliance or sends a message while you sleep, even when everything else is off.'),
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
  // the rules keep their temperatures in °C; a home on the imperial system gets the equivalents (HOUSE-145)
  $('rules-units').hidden = HM.state.home.units !== 'imperial';
  showPresence();
}

HM.afterSave = async function (result) {
  if (result.saved && HM.state.rules) await HM.saveRules();
};

HM.addStep({ id: 'rules', title: 'Rules', show: showRules }, 'summary');
$('presence-preview-button').addEventListener('click', preview);
// a button of their own only on the control page; in the setup they are saved with the home file (HOUSE-158)
if ($('save-rules')) $('save-rules').addEventListener('click', () => HM.saveRules().catch((e) => HM.message(e.message, 'error')));
