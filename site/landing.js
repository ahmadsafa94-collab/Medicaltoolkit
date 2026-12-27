// medicaltoolkit.app's landing page. Telegram opens the Mini App with its launch data in the address's #tgWebApp...
// part: if the bot's app link points here, it goes straight on to the app (before anything is drawn).
(function () {
  if (/tgWebApp(Data|Platform|Version)=/.test(location.hash + "&" + location.search)) {
    location.replace("/webapp/" + location.search + location.hash);
    return;
  }
  // Older links to the home page's sections go to the pages they moved to.
  var moved = {"#features": "/features", "#install": "/how-to-download", "#plans": "/plans", "#guides": "/guides", "#faq": "/faq"};
  if (location.pathname === "/" && moved[location.hash]) location.replace(moved[location.hash]);
})();

// Phones and narrow windows: the section links sit behind a Menu button and open as a list (owner, 21 Dec 2026).
document.addEventListener("DOMContentLoaded", function () {
  var top = document.querySelector(".top"), btn = document.querySelector(".menu-btn");
  if (!top || !btn) return;
  function set(open) {
    top.classList.toggle("open", open);
    btn.setAttribute("aria-expanded", open ? "true" : "false");
  }
  btn.addEventListener("click", function () { set(!top.classList.contains("open")); });
  document.querySelectorAll(".nav a").forEach(function (a) { a.addEventListener("click", function () { set(false); }); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") set(false); });
});

// The home page's question box (owner, 27 Dec 2026). The question goes to the app's Ask page through this browser's
// own storage, never in the address; the app then waits for the books to be chosen.
document.addEventListener("DOMContentLoaded", function () {
  var form = document.getElementById("ask-home");
  if (!form) return;
  var q = document.getElementById("ask-home-q"), help = form.querySelector(".ask-home-help"), hint = document.getElementById("ask-home-hint");
  function picked() { return form.querySelector("input[name=from]:checked"); }
  function show(on) { hint.hidden = !on; help.setAttribute("aria-expanded", on ? "true" : "false"); }
  help.addEventListener("click", function () { show(hint.hidden); });
  q.addEventListener("focus", function () { if (!picked()) show(true); });
  form.addEventListener("change", function () { show(false); });
  document.addEventListener("click", function (e) { if (!e.target.closest(".ask-home-box, .ask-home .btn")) show(false); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") show(false); });
  form.addEventListener("submit", function (e) {
    if (!picked()) { e.preventDefault(); return show(true); }
    try { sessionStorage.setItem("mtk-question", q.value.trim()); } catch (_) {}
  });
});
