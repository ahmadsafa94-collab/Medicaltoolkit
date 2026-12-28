// medicaltoolkit.app's landing page. Telegram opens the Mini App with its launch data in the address's #tgWebApp...
// part: if the bot's app link points here, it goes straight on to the app (before anything is drawn).
(function () {
  if (/tgWebApp(Data|Platform|Version)=/.test(location.hash + "&" + location.search)) {
    location.replace("/webapp/" + location.search + location.hash);
    return;
  }
  // Older links to the home page's sections go to the pages they moved to.
  var moved = {"#features": "/how-it-works", "#install": "/how-to-download", "#plans": "/plans", "#guides": "/guides", "#faq": "/faq"};
  if (location.pathname === "/" && moved[location.hash]) location.replace(moved[location.hash]);
  // and those of the old Features page to the category's own page (28 Dec 2026)
  var part = {"#start": "getting-started", "#shelf": "add-your-book", "#reader": "pdf-reader", "#highlights": "highlights-notes", "#ask": "ask-your-books", "#summaries": "summaries", "#quizzes": "quizzes", "#flashcards": "flashcards", "#cases": "patient-case-practice", "#drugs": "drug-interactions", "#lookup": "drug-lookup", "#patients": "patient-drug-lists", "#calculators": "calculators"};
  if (location.pathname === "/how-it-works" && part[location.hash]) location.replace("/how-it-works/" + part[location.hash]);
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

// A section's video plays where its picture is (nothing of it loads before the tap); one plays at a time.
// Without this script the picture is a plain link to the video.
document.addEventListener("click", function (e) {
  var a = e.target.closest && e.target.closest("a.vid");
  if (!a || e.ctrlKey || e.metaKey || e.shiftKey) return;
  e.preventDefault();
  var v = document.createElement("video");
  v.src = a.getAttribute("href"); v.controls = true; v.autoplay = true; v.playsInline = true;
  v.setAttribute("playsinline", ""); v.setAttribute("aria-label", a.getAttribute("aria-label"));
  v.poster = v.getAttribute("src").replace(/\.mp4$/, ".jpg");
  a.replaceWith(v); v.focus();
  var p = v.play(); if (p && p.catch) p.catch(function () {});
});
document.addEventListener("play", function (e) {
  document.querySelectorAll("video").forEach(function (v) { if (v !== e.target) v.pause(); });
}, true);
