// Applied before first paint so the saved theme doesn't flash.
(function () {
  var themes = ["crimson-navy", "scarlet-gold", "emerald-silver", "blue-bronze", "yellow-black"];
  try {
    var saved = localStorage.getItem("fp-theme");
    if (themes.indexOf(saved) !== -1) document.documentElement.setAttribute("data-theme", saved);
  } catch (e) { /* storage blocked: keep default */ }
})();
