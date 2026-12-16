/* Dispatchd – setzt die Darstellung, bevor das Stylesheet greift (kein Aufblitzen).
   Wichtiges ist immer farbig hervorgehoben. Wählbar ist nur Hell oder Dunkel. */
(function () {
  var d = document.documentElement;
  d.setAttribute('data-highlight', 'on');
  try {
    var t = window.localStorage.getItem('dispatchd.theme');
    if (t === 'light' || t === 'dark') d.setAttribute('data-theme', t);
  } catch (e) { /* ohne Speicher gilt die Systemeinstellung */ }
})();
