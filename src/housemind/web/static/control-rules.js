// The rules and the contract on the control page (HOUSE-149): once the home is saved the setup stays in the
// background, and what changes often is changed here. The rules editor is the setup's own (rules.js), given the few
// helpers of the setup page it reads; the contract is a form of its own, saved into the home file by the web service.
'use strict';

const SYMBOLS = { EUR: '€', USD: '$', GBP: '£', JPY: '¥', INR: '₹', AUD: 'A$', CAD: 'C$' };
const HM = {
  state: { home: {}, devices: [], presence: null, profile: 'balanced', rules: null, comfortLevel: 'balanced' },
  buttons: [],
  el,
  api,
  message,
  addStep: () => {},  // no steps here: the editor is shown once, below
  symbol: () => SYMBOLS[HM.state.home.currency || 'EUR'] || `${HM.state.home.currency} `,
};
function syncDevices() {}  // the devices are those of the saved home file

let rulesShown = false;
function startRules(control) {
  if (rulesShown || !control.home) return;  // shown once: a refresh of the page must not undo what is being changed
  rulesShown = true;
  Object.assign(HM.state, { home: control.home, devices: control.devices || [] });
  showRules().catch((e) => message(e.message, 'error'));
  showContract(control.contract, control.home);
}

// the contract: tariff, selling price, contracted power and currency
function showContract(contract, home) {
  if (!contract) { $('contract').replaceChildren(el('p', { class: 'hint' }, 'Not available now.')); return; }
  const bands = typeof contract.buy_eur_kwh === 'object';
  const input = (id, value, step = '0.001') => el('input', { id, type: 'number', step, min: '0', value: value ?? '' });
  const symbol = SYMBOLS[home.currency || 'EUR'] || home.currency;
  const type = el('select', { id: 'c-type', onchange: () => { $('c-bands').hidden = type.value === 'single'; $('c-single').hidden = type.value !== 'single'; } },
    el('option', { value: 'time_bands', selected: bands ? 'selected' : null }, 'Time bands (F1, F2, F3)'),
    el('option', { value: 'single', selected: bands ? null : 'selected' }, 'Single price'));
  const prices = bands ? contract.buy_eur_kwh : {};
  $('contract').replaceChildren(
    el('div', { class: 'grid' },
      el('label', {}, 'Tariff', type),
      el('div', { id: 'c-bands', class: 'grid', hidden: bands ? null : 'hidden' },
        ...['F1', 'F2', 'F3'].map((b) => el('label', {}, `${b} ${symbol}/kWh`, input(`c-${b}`, prices[b])))),
      el('label', { id: 'c-single', hidden: bands ? 'hidden' : null }, `Price ${symbol}/kWh`, input('c-price', bands ? null : contract.buy_eur_kwh)),
      el('label', {}, `Sale of exported energy ${symbol}/kWh`, input('c-sell', contract.sell_eur_kwh)),
      el('label', {}, 'Contracted power kW', input('c-kw', contract.contracted_kw, '0.5'))),
    el('p', { class: 'hint' }, 'Final prices, with charges and taxes, as on the bill. Saving starts the services again with the new contract.'),
    el('div', { class: 'actions' }, el('button', { type: 'button', class: 'primary', onclick: saveContract }, 'Save the contract')));
}

async function saveContract() {
  const value = (id) => ($(id).value === '' ? null : Number($(id).value));
  const single = $('c-type').value === 'single';
  const tariff = {
    type: $('c-type').value,
    buy_eur_kwh: single ? value('c-price') : { F1: value('c-F1'), F2: value('c-F2'), F3: value('c-F3') },
    sell_eur_kwh: value('c-sell'),
    contracted_kw: value('c-kw'),
  };
  try {
    await api('POST', 'api/contract', { tariff });
    message('Contract saved: the services start again with it, the plan follows in a minute.', 'ok');
  } catch (e) {
    message(e.message, 'error');
  }
}
