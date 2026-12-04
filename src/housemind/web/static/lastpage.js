// The page each person left, opened again when Home Assistant opens HouseMind (HOUSE-158). The server sends every
// arrival to the home today with ?entry=1; from there the page goes to the one left last time, in this browser.
'use strict';
(function () {
  const KEY = 'housemind-last-page';
  const params = new URLSearchParams(location.search);
  if (params.has('entry')) {
    let last = null;
    try { last = localStorage.getItem(KEY); } catch (e) { /* storage blocked: the home today */ }
    if (last && !last.startsWith('dashboard.html')) { location.replace(last); return; }
    params.delete('entry');
    history.replaceState(null, '', location.pathname + (params.toString() ? `?${params}` : ''));
  }
  window.rememberPage = function () {
    const here = location.pathname.split('/').pop() + location.search;
    try { if (here) localStorage.setItem(KEY, here); } catch (e) { /* storage blocked: nothing kept */ }
  };
  window.rememberPage();
})();
