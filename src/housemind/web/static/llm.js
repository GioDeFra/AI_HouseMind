// The LLM of the assistant, chosen by the user (D-71): address, model, key, price and monthly limit.
'use strict';

async function loadLlm() {
  try {
    const s = await HM.api('GET', 'api/llm');
    $('llm-url').value = s.base_url || '';
    $('llm-model').value = s.model || '';
    $('llm-price').value = s.price_per_1k_eur;
    $('llm-limit').value = s.monthly_limit_eur;
    $('llm-key').placeholder = s.has_key ? 'già salvata: lascia vuoto per tenerla' : '';
    $('llm-state').textContent = `Speso questo mese: ${s.spent_eur.toFixed(2)} € di ${s.monthly_limit_eur.toFixed(2)} €.`;
  } catch (e) {
    $('llm-state').textContent = `L'assistente non risponde ora: ${e.message}`;
  }
}

$('llm-save').addEventListener('click', async () => {
  try {
    await HM.api('PUT', 'api/llm', {
      base_url: $('llm-url').value.trim(), model: $('llm-model').value.trim(), key: $('llm-key').value,
      price_per_1k_eur: Number($('llm-price').value), monthly_limit_eur: Number($('llm-limit').value),
    });
    $('llm-key').value = '';
    HM.message('Assistente salvato.', 'ok');
    loadLlm();
  } catch (e) {
    HM.message(e.message, 'error');
  }
});

loadLlm();
