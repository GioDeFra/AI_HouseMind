// The LLM of the assistant, chosen by the user (D-71): address, model, key, price and monthly limit.
'use strict';

async function loadLlm() {
  try {
    const s = await HM.api('GET', 'api/llm');
    $('llm-url').value = s.base_url || '';
    $('llm-model').value = s.model || '';
    $('llm-price').value = s.price_per_1k_eur;
    $('llm-limit').value = s.monthly_limit_eur;
    $('llm-key').placeholder = s.has_key ? 'already saved: leave empty to keep it' : '';
    $('llm-no-key').checked = Boolean(s.base_url) && !s.has_key;
    $('llm-key').disabled = $('llm-no-key').checked;
    HM.showSpent = () => { $('llm-state').textContent = `Spent this month: ${HM.symbol()}${s.spent_eur.toFixed(2)} of ${HM.symbol()}${s.monthly_limit_eur.toFixed(2)}.`; };
    HM.showSpent();
  } catch (e) {
    $('llm-state').textContent = `The assistant does not answer now: ${e.message}`;
  }
}

$('llm-save').addEventListener('click', async () => {
  try {
    await HM.api('PUT', 'api/llm', {
      base_url: $('llm-url').value.trim(), model: $('llm-model').value.trim(), key: $('llm-key').value, no_key: $('llm-no-key').checked,
      price_per_1k_eur: Number($('llm-price').value), monthly_limit_eur: Number($('llm-limit').value),
    });
    $('llm-key').value = '';
    HM.message('Assistant saved.', 'ok');
    loadLlm();
  } catch (e) {
    HM.message(e.message, 'error');
  }
});

$('llm-no-key').addEventListener('change', (e) => { $('llm-key').disabled = e.target.checked; if (e.target.checked) $('llm-key').value = ''; });
HM.addStep({ id: 'assistant', title: 'Assistant (optional)', show: loadLlm }, 'home');  // first (HOUSE-155)
