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
    $('llm-state').textContent = `Spent this month: €${s.spent_eur.toFixed(2)} of €${s.monthly_limit_eur.toFixed(2)}.`;
  } catch (e) {
    $('llm-state').textContent = `The assistant does not answer now: ${e.message}`;
  }
}

$('llm-save').addEventListener('click', async () => {
  try {
    await HM.api('PUT', 'api/llm', {
      base_url: $('llm-url').value.trim(), model: $('llm-model').value.trim(), key: $('llm-key').value,
      price_per_1k_eur: Number($('llm-price').value), monthly_limit_eur: Number($('llm-limit').value),
    });
    $('llm-key').value = '';
    HM.message('Assistant saved.', 'ok');
    loadLlm();
  } catch (e) {
    HM.message(e.message, 'error');
  }
});

loadLlm();
