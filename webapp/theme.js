// Sky (light) or Midnight (dark), following the user's Telegram theme -- or,
// on the website / Android app, the device's own dark mode setting;
// ?theme=<name> overrides it for testing.
(function () {
  var root = document.documentElement, forced = null;
  try { forced = new URLSearchParams(location.search).get("theme"); } catch (e) {}
  var tg = window.Telegram && window.Telegram.WebApp;
  if (tg && tg.platform === "unknown") tg = null;  // Telegram's script in an ordinary browser
  // Pinch to zoom (owner, 24 Dec 2026): free on the website. Kept off inside Telegram (as before); on an iPhone
  // maximum-scale only stops the jump into a small field, pinching works there anyway.
  var ios = /iP(hone|ad|od)/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  var vp = document.querySelector('meta[name="viewport"]');
  if (vp && (tg || window.MTK_IN_TELEGRAM)) vp.content += ", maximum-scale=1, user-scalable=no";
  else if (vp && ios) vp.content += ", maximum-scale=1";
  function apply() {
    var dark = tg && tg.colorScheme
      ? tg.colorScheme === "dark"
      : !!(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    var theme = forced || (dark ? "midnight" : "sky");
    root.setAttribute("data-theme", theme);
    if (tg) {
      try {
        tg.setHeaderColor(theme === "midnight" ? "#12223b" : "#bfe0fb");
        tg.setBackgroundColor(theme === "midnight" ? "#0c1524" : "#f2f8fe");
      } catch (e) {}
    }
  }
  window.applyTheme = apply;  // splash.js restores the theme's colours with it
  apply();
  if (tg && tg.onEvent) tg.onEvent("themeChanged", apply);
  else if (window.matchMedia) {
    try { window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", apply); } catch (e) {}
  }
})();
