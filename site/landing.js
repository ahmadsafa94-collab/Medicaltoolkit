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

// Phones and narrow windows: the section links sit behind a Menu button and open as a list over the
// page (owner, 21 and 27 Dec 2026); a tap anywhere else closes it.
document.addEventListener("DOMContentLoaded", function () {
  var top = document.querySelector(".top"), btn = document.querySelector(".menu-btn");
  if (!top || !btn) return;
  function set(open) {
    top.classList.toggle("open", open);
    btn.setAttribute("aria-expanded", open ? "true" : "false");
  }
  btn.addEventListener("click", function () { set(!top.classList.contains("open")); });
  document.querySelectorAll(".nav a").forEach(function (a) { a.addEventListener("click", function () { set(false); }); });
  document.addEventListener("click", function (e) { if (!e.target.closest(".nav, .menu-btn")) set(false); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") set(false); });
});
