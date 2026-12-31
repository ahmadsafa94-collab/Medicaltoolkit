// Book Shelf mini app frontend. Vanilla JS, no build step -- this is a
// small enough app that a framework would add more ceremony than value,
// and it keeps the whole thing servable as static files by webapp_api.py.

// Telegram's script also loads in an ordinary browser (the website), where
// its WebApp object exists but reports platform "unknown" and its pop-ups do
// nothing: there it is treated as absent.
const tg = window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.platform !== "unknown"
  ? window.Telegram.WebApp : null;
if (tg) {
  tg.ready();
  tg.expand();
}
// Outside Telegram (e.g. opening this URL directly in a normal browser for
// a quick look) initData will be empty and every API call will get a clean
// 401 from webapp_auth -- that's correct: this app only works signed-in
// through Telegram.
//
// On some Telegram clients (observed on Telegram Desktop and a few older
// mobile WebView builds), `window.Telegram.WebApp` exists the instant this
// script runs, but `tg.initData` itself is populated by the native app a
// beat later rather than being ready synchronously. Reading it exactly
// once at parse time can race that and capture "" permanently even for a
// perfectly legitimate launch through the 📚 Book Shelf button -- which
// surfaces as a confusing "Missing Telegram sign-in data" error on the
// very first load. `let` (not `const`) plus a short retry below covers
// that without changing behavior for clients that populate it instantly.
let INIT_DATA = tg ? tg.initData : "";

// Polls tg.initData for up to ~2s before giving up. Resolves immediately,
// with no delay, if it was already present on the first read.
function waitForInitData() {
  return new Promise((resolve) => {
    if (!tg || tg.initData) return resolve(tg ? tg.initData : "");
    let tries = 0;
    const timer = setInterval(() => {
      tries++;
      if (tg.initData || tries >= 20) {
        clearInterval(timer);
        resolve(tg.initData || "");
      }
    }, 100);
  });
}

// ---------------------------------------------------------------------
// The website and Android app (outside Telegram)
// ---------------------------------------------------------------------
// With no Telegram sign-in data, the app signs in with the account's
// username and password instead: /api/web/login gives a session token,
// kept in this browser and sent as "Authorization: Bearer ...".

const WEB_TOKEN_KEY = "mtk_web_token";
let WEB_TOKEN = "";
try { WEB_TOKEN = localStorage.getItem(WEB_TOKEN_KEY) || ""; } catch (_) { /* storage blocked */ }
let IS_WEB = false;   // set at start-up once it's clear there's no Telegram
// The website in guest mode (web_guest.py): the guest id is in an HttpOnly cookie the server set; this flag only
// says to send it (X-Web-Guest), and is dropped when the server says the guest visit has ended.
const WEB_GUEST_KEY = "mtk_web_guest";
let WEB_GUEST = false;
try { WEB_GUEST = localStorage.getItem(WEB_GUEST_KEY) === "1"; } catch (_) { /* storage blocked */ }

let plansPublic = null;  // GET /api/plans, for the plans sheet before anyone is signed in

function setWebGuest(on) {
  WEB_GUEST = !!on;
  try { WEB_GUEST ? localStorage.setItem(WEB_GUEST_KEY, "1") : localStorage.removeItem(WEB_GUEST_KEY); } catch (_) {}
}

function setWebToken(token) {
  WEB_TOKEN = token || "";
  try {
    if (WEB_TOKEN) localStorage.setItem(WEB_TOKEN_KEY, WEB_TOKEN);
    else localStorage.removeItem(WEB_TOKEN_KEY);
  } catch (_) { /* storage blocked: signed in for this visit only */ }
}

// The sign-in headers every request carries: Telegram's, or the website session's.
function authHeaders() {
  if (INIT_DATA) return { "X-Telegram-Init-Data": INIT_DATA };
  if (WEB_TOKEN) return { Authorization: `Bearer ${WEB_TOKEN}` };
  if (WEB_GUEST) return { "X-Web-Guest": "1" };
  return {};
}

const MAX_QUIZ_QUESTIONS = 30;
const MAX_FLASHCARD_CARDS = 50;

// ---------------------------------------------------------------------
// API helper
// ---------------------------------------------------------------------

let sessionExpiredShown = false;

// Icons: Lucide line icons (ISC licence) in the sprite at the top of index.html,
// drawn in the text colour so they follow the theme.
function ic(name, extra = "") {
  return `<svg class="ic${extra}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

// While the server restarts for an update (about 10-30 s) Railway answers
// 502/503 itself, without reaching the app. Those requests never ran, so
// they are retried quietly instead of showing "Request failed (502)".
// The app's own 502s carry a JSON "detail" and are reported as usual.
const RESTART_WAITS_MS = [1500, 3000, 5000, 8000, 10000, 10000, 10000];

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

// An export: in Telegram the server sends the file to the chat with the
// bot (the in-app WebView can't download reliably); on the website it is
// downloaded here directly. Returns true when it was downloaded.
async function apiExport(path, opts = {}) {
  if (!IS_WEB) { await api(path, opts); return false; }
  const headers = Object.assign(authHeaders(), opts.headers || {}, { "X-Deliver": "download" });
  const res = await fetch(path, Object.assign({}, opts, { headers }));
  if (!res.ok) {
    let body = null;
    try { body = await res.json(); } catch (_) {}
    const detail = body && body.detail;
    const err = new Error((typeof detail === "string" && detail) || (detail && detail.message) || `Request failed (${res.status})`);
    err.status = res.status;
    if (body && body.limit) { err.limit = body.limit; showPlansSheet(err.message, body.limit); }
    throw err;
  }
  // A generic type, so phones save the .pdf as a file in Downloads instead
  // of opening it in the browser's own PDF viewer.
  const blob = new Blob([await res.arrayBuffer()], { type: "application/octet-stream" });
  const cd = res.headers.get("Content-Disposition") || "";
  const m = cd.match(/filename\*=UTF-8''([^;]+)/) || cd.match(/filename="([^"]+)"/);
  let name = "export.pdf";
  try { if (m) name = decodeURIComponent(m[1]); } catch (_) { /* odd header: keep the default name */ }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
  return true;
}

// A button that exports to a PDF: busy while it runs, then says where it went.
async function exportPdfFrom(btn, path) {
  const label = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = IS_WEB ? "Preparing…" : "Sending…";
  try {
    await apiExport(path, { method: "POST" });
    btn.innerHTML = `${ic("circle-check")} ${IS_WEB ? "Downloaded" : "Sent to your chat"}`;
    setTimeout(() => { btn.innerHTML = label; btn.disabled = false; }, 2500);
  } catch (e) {
    btn.innerHTML = label;
    btn.disabled = false;
    alertMsg("Couldn't export: " + e.message);
  }
}

// The message after an export, wherever it went.
function exportDone(telegramMessage) {
  alertMsg(IS_WEB ? "Downloaded. Check your downloads folder." : telegramMessage);
}

async function api(path, opts = {}) {
  const signedIn = Object.keys(authHeaders()).length > 0;  // this request carries a sign-in (or a guest visit)
  const headers = Object.assign(authHeaders(), opts.headers || {});
  const method = (opts.method || "GET").toUpperCase();
  let res, data;
  for (let attempt = 0; ; attempt++) {
    const wait = RESTART_WAITS_MS[attempt];
    try {
      res = await fetch(path, Object.assign({}, opts, { headers }));
    } catch (e) {
      // A dropped connection: only a read is safe to repeat (a POST may have run).
      if (method === "GET" && wait !== undefined) { await sleep(wait); continue; }
      throw e;
    }
    data = null;
    try { data = await res.json(); } catch (_) { /* no body */ }
    const fromProxy = (res.status === 502 || res.status === 503) && !(data && data.detail);
    if (fromProxy && wait !== undefined) { await sleep(wait); continue; }
    if (fromProxy) data = { detail: "The server is restarting for an update. Please try again in a moment." };
    break;
  }
  if (!res.ok) {
    // `detail` is usually a string, but the drug endpoints answer a name
    // miss with {message, suggestions} so the client can offer the
    // alternatives as buttons. Both shapes are handled here so no caller
    // has to, and the raw detail is attached for the ones that want it.
    const detail = data && data.detail;
    const message =
      (typeof detail === "string" && detail) ||
      (detail && detail.message) ||
      `Request failed (${res.status})`;
    const err = new Error(message);
    err.status = res.status;
    if (res.status >= 500 || res.status === 0) try { noteError(`${res.status} ${path}: ${message}`); } catch (_) {}
    err.detail = detail;
    // A plan limit (guest caps, credits, not in the plan, guest mode): the server names it, and the plans sheet
    // shows what to buy (the message stays on the error for the caller too).
    if (data && data.limit) { err.limit = data.limit; showPlansSheet(message, data.limit); }
    if (res.status === 401 && IS_WEB) {
      // The website session ended (expired, password changed, account
      // disabled, or the guest visit ended): back to the login screen.
      // Without a session at all it just means "not logged in yet" -- no
      // error to show for that.
      // A call sent before any sign-in (the start-up's first /api/me, while a first visit's guest start is on its
      // way) says nothing about a session started since: only the start-up decides then.
      if (signedIn) {
        const hadSession = !!WEB_TOKEN || WEB_GUEST;
        setWebToken("");
        setWebGuest(false);
        showWebLogin(hadSession ? message : "");
      }
    } else if (res.status === 401 && INIT_DATA && !sessionExpiredShown) {
      sessionExpiredShown = true;
      err.message = "Your session has expired. Close the app and open it again from the bot.";
    }
    throw err;
  }
  return data;
}

function alertMsg(msg) {
  // Already on screen in the plans sheet: no second box with the same words.
  if (plansSheetShowing(msg)) return;
  const m = String(msg || "Something went wrong.").slice(0, 250);
  try {
    if (tg && tg.showAlert) return tg.showAlert(m);
  } catch (_) { /* popup already open, or an old client */ }
  appDialog(m, false);
}

// In-page message box for the website: the browser's own alert/confirm
// would title it with the server's address.
function appDialog(msg, withCancel) {
  return new Promise((resolve) => {
    const wrap = document.createElement("div");
    wrap.className = "app-dialog-backdrop";
    wrap.innerHTML = `<div class="app-dialog" role="alertdialog" aria-modal="true">
      <p class="app-dialog-msg"></p>
      <div class="app-dialog-actions">
        ${withCancel ? '<button type="button" class="mini-btn" data-v="0">Cancel</button>' : ""}
        <button type="button" class="mini-btn primary" data-v="1">OK</button>
      </div></div>`;
    wrap.querySelector(".app-dialog-msg").textContent = msg;
    const done = (v) => { wrap.remove(); resolve(v); };
    wrap.addEventListener("click", (e) => {
      const b = e.target.closest("button[data-v]");
      if (b) done(b.dataset.v === "1");
      else if (e.target === wrap) done(false);
    });
    document.body.appendChild(wrap);
    wrap.querySelector('button[data-v="1"]').focus();
  });
}

// 🎁 The free trial's welcome (owner, 24 Dec 2026): a short text and big buttons for things that work at once. A patient
// case is not one of them: it is made from the customer's own book, so it needs an upload first.
function trialWelcome(t) {
  const card = (key, icon, title, text, main) =>
    `<button type="button" class="start-card${main ? " is-main" : ""}" data-start="${key}"><span class="start-ic">${ic(icon)}</span>` +
    `<span class="start-txt"><strong>${title}</strong><small>${text}</small></span></button>`;
  const wrap = document.createElement("div");
  wrap.className = "app-dialog-backdrop";
  wrap.innerHTML = `<div class="app-dialog trial-welcome" role="dialog" aria-modal="true" aria-labelledby="trial-welcome-title" tabindex="-1">
    <h2 id="trial-welcome-title">Welcome! Where do you want to start?</h2>
    <p class="app-dialog-msg"></p>
    <div class="start-cards">
      ${sampleBook() ? card("sample", "book-open", "Ask a sample book", "A general medicine textbook, ready now: tap a question and see the cited answer", true) : ""}
      ${card("upload", "upload", "Upload a book", "Read it, ask it questions, make summaries, quizzes and patient cases", !sampleBook())}
      ${card("ix", "arrow-left-right", "Check two drugs", "See an example: warfarin with ibuprofen")}
      ${card("calc", "calculator", "Use a calculator", "eGFR, CHA₂DS₂-VASc, Wells and more")}
    </div>
    <button type="button" class="trial-later" data-v="1">Look around first</button></div>`;
  wrap.querySelector(".app-dialog-msg").textContent = t.text;
  const close = () => { document.removeEventListener("keydown", onKey); wrap.remove(); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  wrap.addEventListener("click", (e) => {
    const start = e.target.closest("[data-start]");
    if (!start && !e.target.closest("[data-v]") && e.target !== wrap) return;
    close();
    if (start) runStart(start.dataset.start);
  });
  document.addEventListener("keydown", onKey);
  document.body.appendChild(wrap);
  wrap.querySelector(".trial-welcome").focus({ preventScroll: true });
}

// tg.showConfirm, but it can't throw and never leaves the caller hanging.
function confirmMsg(msg) {
  const m = String(msg || "Are you sure?").slice(0, 250);
  return new Promise((resolve) => {
    try {
      if (tg && tg.showConfirm) return tg.showConfirm(m, (ok) => resolve(!!ok));
    } catch (_) {}
    appDialog(m, true).then(resolve);
  });
}

// ---------------------------------------------------------------------
// View switching
// ---------------------------------------------------------------------

const views = [
  "view-shelf", "view-ask", "view-drugs", "view-bookmarks", "view-request-book",
  "view-upload", "view-book", "view-reader", "view-web", "view-accounts", "view-patients", "view-calc",
];

// The tab bar's destinations. A root view resets the navigation stack
// rather than being pushed onto it, so the Telegram BackButton is hidden
// there -- there is nothing above a tab to go back to, and switching tabs
// is not a step you reverse.
const ROOT_VIEWS = ["view-ask", "view-shelf", "view-drugs", "view-patients", "view-calc", "view-accounts"];
const HOME_VIEW = "view-ask";   // the first tab, and the page the app opens on (owner, 27 Dec 2026)
let viewStack = [HOME_VIEW];
// The tabs visited before this one, so Back on a tab returns to the last
// tab (and finally the first one) instead of doing nothing.
let tabHistory = [];

// 📊 Visits for the owner's admin panel (visits.py): one "open" per start of the page and one view per screen shown.
// Fire and forget; nothing about the person is sent beyond the usual sign-in header.
let _lastVisitView = "";
function recordVisit(view) {
  if (view !== "open" && view === _lastVisitView) return;
  if (view !== "open") _lastVisitView = view;
  try {
    fetch("/api/visit", { method: "POST", keepalive: true, headers: Object.assign({ "Content-Type": "application/json" }, authHeaders()),
      body: JSON.stringify({ view: view, ch: INIT_DATA ? "miniapp" : "website" }) }).catch(() => {});
  } catch (_) {}
}

const viewScroll = {};   // where each screen was left
function showView(id, { pushHistory = true, fromBack = false } = {}) {
  recordVisit(id);
  if (id !== "view-reader" && typeof readerFullscreen !== "undefined" && readerFullscreen) setReaderFullscreen(false);
  const current = document.querySelector("section.view:not([hidden])");
  if (pushHistory && !fromBack && ROOT_VIEWS.includes(id) && current && current.id !== id) {
    const from = ROOT_VIEWS.includes(current.id) ? current.id : viewStack[0];
    if (from && from !== id && ROOT_VIEWS.includes(from)) {
      tabHistory = tabHistory.filter((v) => v !== from).concat(from).slice(-10);
    }
  }
  const leaving = current && current.id !== id ? current.id : null;
  if (leaving) viewScroll[leaving] = window.scrollY;
  if (leaving === "view-ask") askHint(false);
  views.forEach((v) => (document.getElementById(v).hidden = v !== id));
  // The page is one scroller for every screen: a screen opens at its top, not where the last one was left. Only Back
  // out of something opened from a screen (a book, the reader) returns to the place it was opened from.
  if (leaving) window.scrollTo(0, !pushHistory && !ROOT_VIEWS.includes(leaving) ? viewScroll[id] || 0 : 0);
  if (pushHistory) {
    if (ROOT_VIEWS.includes(id)) viewStack = [id];
    else if (viewStack[viewStack.length - 1] !== id) viewStack.push(id);
  }
  syncTabBar(id);
  updateBackButton();
  if (id === "view-book") refreshBookJobs();
}

// The bar is only up on the root views: anything you navigated INTO is
// depth that the BackButton owns, and a sideways jump out of the reader
// would both fight that and eat the bottom of the page being read.
function syncTabBar(activeId) {
  const bar = document.getElementById("tabbar");
  if (!bar) return;
  const isRoot = ROOT_VIEWS.includes(activeId);
  bar.hidden = !isRoot;
  document.body.classList.toggle("has-tabbar", isRoot);
  bar.querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("is-active", t.dataset.tab === activeId);
  });
}

// Whether Back has somewhere to go from where the user is now.
function canGoBack() {
  const current = document.querySelector("section.view:not([hidden])");
  if (!current) return false;
  if (!ROOT_VIEWS.includes(current.id)) return true;
  if (current.id === "view-ask" && !document.getElementById("ask-pick").hidden) return true;
  if (current.id === "view-book" && current.classList.contains("tool-open")) return true;
  return tabHistory.length > 0 || current.id !== HOME_VIEW;
}

function goBack() {
  if (readerFullscreen) return setReaderFullscreen(false);  // Back first leaves full screen
  const now = document.querySelector("section.view:not([hidden])");
  if (now && ROOT_VIEWS.includes(now.id)) {
    // On a tab: first its own inner page, then the previous tab, then the first tab.
    if (now.id === "view-ask" && !document.getElementById("ask-pick").hidden) return askShowPage("chat");
    const prev = tabHistory.pop() || (now.id !== HOME_VIEW ? HOME_VIEW : null);
    if (!prev) return;
    showView(prev, { fromBack: true });
    refreshTab(prev);
    return;
  }
  // Back from a book tool returns to the book's list of tools.
  const bookView = document.getElementById("view-book");
  if (!bookView.hidden && bookView.classList.contains("tool-open")) return closeBookTool();
  if (viewStack.length <= 1) {
    // Opened straight on an inner screen (a link): back means the first tab.
    const current = document.querySelector("section.view:not([hidden])");
    if (current && !ROOT_VIEWS.includes(current.id)) { showView(HOME_VIEW); refreshTab(HOME_VIEW); }
    return;
  }
  if (viewStack.length > 1) {
    if (viewStack[viewStack.length - 1] === "view-web") webClose();
    viewStack.pop();
    const prev = viewStack[viewStack.length - 1];
    showView(prev, { pushHistory: false });
    refreshTab(prev);
  }
}

function refreshTab(id) {
  if (id === "view-shelf") setShelfTab(shelfTab);
  if (id === "view-ask") loadAskLibrary({ quiet: !!askLib });   // a book may have been added on the shelf meanwhile
}

// A visible Back button on every screen reached from a tab (Telegram's own
// header button is easy to miss, and the website has none).
const NO_BACK_VIEWS = ["view-upload"];   // an upload in progress finishes by itself
function addBackButtons() {
  document.querySelectorAll("section.view").forEach((view) => {
    if (NO_BACK_VIEWS.includes(view.id)) return;
    const bar = view.querySelector("header.topbar");
    if (!bar || bar.querySelector(".app-back")) return;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "app-back";
    btn.setAttribute("aria-label", "Back");
    btn.innerHTML = `${ic("chevron-left")}<span>Back</span>`;
    btn.addEventListener("click", () => goBack());
    if (ROOT_VIEWS.includes(view.id)) {
      // Tabs: on a row of its own above the title and profile button.
      const row = document.createElement("div");
      row.className = "root-back-row";
      row.appendChild(btn);
      bar.prepend(row);
    } else {
      bar.prepend(btn);
    }
  });
  updateBackButton();
}

function updateBackButton() {
  const can = canGoBack();
  document.querySelectorAll(".root-back-row").forEach((r) => { r.hidden = !can; });
  if (!tg || !tg.BackButton) return;
  if (can) {
    tg.BackButton.show();
    tg.BackButton.onClick(goBack);
  } else {
    tg.BackButton.hide();
  }
}

// ---------------------------------------------------------------------
// Shelf
// ---------------------------------------------------------------------

const SHELF_COLS = 4;

// Free-plan shelf cap, refreshed on every shelf load. Only so the "+" button
// can explain itself before a file is picked -- the server enforces the real
// limit in upload_book(). null = unlimited (Premium).
let shelfLimit = null;
let shelfCount = 0;
// The server's upload limit, sent with every shelf/ask-library load so this
// pre-check can't drift from what the server enforces.
let maxUploadMb = 500;

let shelfLoadSeq = 0;

// Book title search: case and accents ignored, every typed word must appear.
function bookQueryWords(q) {
  return (q || "").normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().split(/\s+/).filter(Boolean);
}
function titleMatches(title, words) {
  if (!words.length) return true;
  const t = (title || "").normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
  return words.every((w) => t.includes(w));
}

let shelfLoaded = false;
let shelfBooks = [];   // the user's own books, as last loaded (the search filters these)
let shelfQuery = "";

async function loadShelf() {
  const grid = document.getElementById("shelf-grid");
  const empty = document.getElementById("shelf-empty");
  const seq = ++shelfLoadSeq;
  try {
    const { books, shelf_limit, shelf_used, max_upload_mb } = await api("/api/books");
    if (seq !== shelfLoadSeq) return;  // a newer load is on its way
    grid.innerHTML = "";
    shelfLimit = shelf_limit ?? null;
    if (max_upload_mb) maxUploadMb = max_upload_mb;
    // From the server, not books.length: paid 📚 Requested Books sit on the
    // shelf but don't count toward the free cap.
    shelfCount = shelf_used ?? books.length;
    shelfBooks = books;
    shelfLoaded = true;
    renderMyShelf();
    loadToday();
  } catch (e) {
    // TEMPORARY diagnostics appended to the error itself -- this specific
    // failure (401 "missing sign-in data") has resisted two rounds of
    // guessing based on symptoms alone, so instead of shipping a third
    // blind fix, surface exactly what the Telegram JS bridge looked like
    // on the device that hit it. Safe to remove once this is root-caused.
    const diag = tg
      ? `tg=yes platform=${tg.platform} ver=${tg.version} initDataLen=${INIT_DATA.length} unsafeUserPresent=${!!(tg.initDataUnsafe && tg.initDataUnsafe.user)}`
      : "tg=no (window.Telegram.WebApp was never defined -- telegram-web-app.js did not load or this wasn't opened as a Web App)";
    alertMsg("Couldn't load your shelf: " + e.message + "\n\n[debug] " + diag);
  }
}

// Builds the shelf as explicit rows of SHELF_COLS books, with a wood
// "shelf-ledge" div after each row -- see style.css's .shelf-row/.shelf-ledge
// comment for why this is done in JS rather than a CSS background trick.
function shelfView() {
  try { return localStorage.getItem("shelfView") === "list" ? "list" : "grid"; } catch (_) { return "grid"; }
}

function renderShelf(grid, books, { shared = false } = {}) {
  grid.classList.toggle("is-list", shelfView() === "list");
  // A specialty book added to My books is still the library's (its cover
  // and file come from there).
  const isShared = (book) => shared || book.source === "shared";
  if (shelfView() === "list") {
    books.forEach((book) => grid.appendChild(bookTile(book, { shared: isShared(book), list: true })));
    loadCoverThumbs(grid);
    return;
  }
  for (let i = 0; i < books.length; i += SHELF_COLS) {
    const row = document.createElement("div");
    row.className = "shelf-row";
    books.slice(i, i + SHELF_COLS).forEach((book) => row.appendChild(bookTile(book, { shared: isShared(book) })));
    grid.appendChild(row);
    const ledge = document.createElement("div");
    ledge.className = "shelf-ledge";
    grid.appendChild(ledge);
  }
  loadCoverThumbs(grid);
}

// --- Shelf tabs: 📚 My books | 🏥 Specialty books ------------------------
// Specialty books open exactly like an uploaded book (reader, chapters,
// summaries, Ask AI, quizzes, flashcards, notes) -- the server keeps a
// per-user reference to the shared copy, see webapp_api._book_or_404.

let shelfTab = "mine";
let shelfSpecialty = null;
// The specialty lists (Specialty books, the Ask picker) open on the user's
// own specialty from their profile, until they pick another in the list --
// then that one stays for the rest of the visit.
let shelfSpecChosen = false;
let askSpecChosen = false;

// Every specialty is listed; one with no books yet says "coming soon".
function specialtyLabel(spec, extra = "") {
  return spec.books.length ? `${spec.name} (${spec.books.length})${extra}` : `${spec.name} · coming soon`;
}

// A specialty list's options: the ones with books first, the rest under
// their own heading. An empty one can still be picked (to suggest a book).
const OTHER_SPECIALTIES = "Other specialties (coming soon)";
function specialtyOptionsHtml(specs, selected, labelOf = (x) => specialtyLabel(x)) {
  const opt = (x, label) => `<option value="${escapeHtml(x.name)}" ${x.name === selected ? "selected" : ""}>${escapeHtml(label)}</option>`;
  const stocked = specs.filter((x) => x.books.length);
  const empty = specs.filter((x) => !x.books.length);
  return stocked.map((x) => opt(x, labelOf(x))).join("") +
    (empty.length ? `<optgroup label="${OTHER_SPECIALTIES}">${empty.map((x) => opt(x, x.name)).join("")}</optgroup>` : "");
}

// With nothing chosen, open on the first specialty that has books.
function firstStocked(catalog) {
  const s = catalog.find((x) => x.books.length) || catalog[0];
  return s ? s.name : null;
}

function comingSoonHtml(name) {
  return `<div class="coming-soon"><p><strong>Coming soon</strong></p><p class="muted">${escapeHtml(name)} books are on their way.</p></div>`;
}

function preferredSpecialty(names) {
  const want = me && me.specialty ? me.specialty.toLowerCase() : null;
  return want ? names.find((n) => n.toLowerCase() === want) || null : null;
}
let shelfCatalog = null;

// The specialty books come with a plan (owner, 22 Dec 2026): a guest and the free trial see them locked. The server
// refuses them too; this only decides what is drawn.
let libraryAccess = true;
function libraryLocked() { return !(me ? me.library_access !== false : libraryAccess); }
// ... except the sample book, which the free trial may open (sample_book.py)
function sampleBook() { return (me && me.sample_book) || null; }
function bookLocked(id) { return libraryLocked() && !(sampleBook() && sampleBook().book_id === id); }
function canUpload() { return !me || !(me.tier === "guest" || me.tier === "expired"); }
function showLibraryPlans() {
  showPlansSheet("The specialty books come with a plan. Choose one below to ask them questions and study from them.", "plan");
}

// The specialty books are never opened to read: an answer quotes the passage and its page (owner, 27 Dec 2026). The
// server refuses their pages too; only the admin opens them.
function isSharedId(id) { return String(id || "").startsWith("sh"); }
function readingOff(id) { return isSharedId(id) && !(me && me.is_admin); }

// A citation of a specialty book: the quoted passage and where it stands, on a card.
function showCitation({ title, page, text, n }) {
  showActionSheet(`<div class="citation" role="dialog" aria-label="Source"><div class="foryou-head"><h2>${ic("pin")} Source${n ? ` [${Number(n)}]` : ""}</h2>` +
    `<button class="foryou-close" data-foryou-close aria-label="Close">${ic("x")}</button></div>` +
    `<p class="citation-book" dir="auto"><strong>${escapeHtml(title || "Specialty book")}</strong>, page ${Number(page)}</p>` +
    `<blockquote class="rich" dir="auto">${richText(text || "")}</blockquote></div>`);
}

function setShelfTab(tab) {
  shelfTab = tab;
  document.querySelectorAll("#view-shelf .subtab").forEach((t) => t.classList.toggle("is-active", t.dataset.shelftab === tab));
  document.getElementById("shelf-pane-mine").hidden = tab !== "mine";
  document.getElementById("shelf-pane-spec").hidden = tab !== "spec";
  document.getElementById("btn-add-book").hidden = tab !== "mine";
  if (tab === "spec") loadSpecialtyShelf();
  else loadShelf();
}

let shelfInLibrary = new Set();  // specialty books this user added to My books

async function toggleInLibrary(book, on, btn) {
  if (btn) btn.disabled = true;
  try {
    await api(`/api/shared/books/${encodeURIComponent(book.book_id)}/library`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ on }),
    });
  } catch (e) {
    if (btn) btn.disabled = false;
    return alertMsg(e.message);
  }
  if (on) shelfInLibrary.add(book.book_id);
  else shelfInLibrary.delete(book.book_id);
  shelfToast(on ? `“${book.title}” added to My books` : `Removed from My books (still in its specialty)`);
  if (shelfTab === "spec") renderSpecialtyShelf();
  else loadShelf();
}

let shelfToastTimer = null;
function shelfToast(text) {
  const t = document.getElementById("reader-toast");
  if (t.parentElement !== document.body) document.body.appendChild(t);  // shown outside the reader too
  t.textContent = text;
  t.hidden = false;
  clearTimeout(shelfToastTimer);
  shelfToastTimer = setTimeout(() => { t.hidden = true; }, 2400);
}

async function loadSpecialtyShelf() {
  try {
    const lib = await api("/api/ask/library");
    shelfCatalog = lib.specialties;
    libraryAccess = lib.library_access !== false;
    shelfInLibrary = new Set(lib.in_library || []);
  } catch (e) {
    return alertMsg("Couldn't load the specialty books: " + e.message);
  }
  const select = document.getElementById("shelf-specialty");
  const names = shelfCatalog.map((x) => x.name);
  if (!shelfSpecChosen && preferredSpecialty(names)) shelfSpecialty = preferredSpecialty(names);
  if (!names.includes(shelfSpecialty)) shelfSpecialty = askSpecialty && names.includes(askSpecialty) ? askSpecialty : firstStocked(shelfCatalog);
  select.hidden = !names.length;
  select.innerHTML = specialtyOptionsHtml(shelfCatalog, shelfSpecialty);
  renderSpecialtyShelf();
}

function renderMyShelf() {
  const grid = document.getElementById("shelf-grid");
  const empty = document.getElementById("shelf-empty");
  const words = bookQueryWords(shelfQuery);
  const books = shelfBooks.filter((b) => titleMatches(b.title, words));
  grid.innerHTML = "";
  empty.hidden = books.length > 0;
  empty.innerHTML = shelfBooks.length && words.length
    ? `<p>No book on your shelf matches “${escapeHtml(shelfQuery)}”.</p>`
    : blankShelfHtml();
  empty.classList.toggle("shelf-blank", !shelfBooks.length);
  renderToday();
  renderShelf(grid, books);
}

// A shelf with no books yet: only that, and the one thing to do about it. Everything else to try is under ✨ For you.
function blankShelfHtml() {
  const text = canUpload() ? "Upload a PDF to read it, ask it questions, and make summaries, quizzes and flashcards."
    : "Your own books will be here. Uploading comes with a plan; the rest of the app is ready to try.";
  return `${ic("library-big")}<h2>Your shelf is empty</h2><p>${text}</p>` +
    (canUpload() ? `<button class="btn" data-start="upload">${ic("upload")} Upload your first book</button>` +
        (sampleBook() ? `<button class="btn secondary" data-start="sample">${ic("book-open")} Try the sample book</button>` : "")
      : `<button class="btn" data-start="foryou">${ic("sparkles")} See what you can do</button>`);
}

// ✨ For you: what to do next, in a sheet of its own (owner, 23 Dec 2026: apart from the bookshelf, still one tap away).
function startCardsHtml() {
  const card = (key, icon, title, text) =>
    `<button class="start-card" data-start="${key}"><span class="start-ic">${ic(icon)}</span>` +
    `<span class="start-txt"><strong>${title}</strong><small>${text}</small></span></button>`;
  const locked = libraryLocked();
  const cards = [];
  if (sampleBook()) cards.push(card("sample", "book-open", "Ask the sample book", "Ready now, no upload needed"));
  if (canUpload() && !shelfBooks.length) cards.push(card("upload", "upload", "Upload your first book", "Read it, ask it questions, make summaries, quizzes and flashcards"));
  if (!locked) cards.push(card("spec", "hospital", "Ask the specialty books", "Ready to ask, included in your plan"));
  cards.push(card("ix", "arrow-left-right", "Check two drugs", "Example: warfarin with ibuprofen"));
  cards.push(card("drug", "pill", "Look up a drug", "Example: metformin, its doses and warnings"));
  cards.push(card("calc", "calculator", "Use a calculator", "eGFR, CHA₂DS₂-VASc, Wells and more"));
  if (locked) cards.push(card("spec", "lock", "See the specialty books", "They come with a plan"));
  if (!canUpload()) cards.push(card("plans", "sparkles", "Add your own books", "Uploading comes with a plan"));
  return cards;
}

function openForYou() {
  const today = todayRows(), section = (title, cards) => (cards.length ? `<p class="start-title">${title}</p><div class="start-cards">${cards.join("")}</div>` : "");
  showActionSheet(`<div class="foryou" role="dialog" aria-label="For you"><div class="foryou-head"><h2>${ic("sparkles")} For you</h2>` +
    `<button class="foryou-close" data-foryou-close aria-label="Close">${ic("x")}</button></div>` +
    section("Today", today) + section(today.length ? "Try next" : "Start here", startCardsHtml()) + `</div>`);
}
document.getElementById("btn-foryou").addEventListener("click", openForYou);
document.getElementById("action-sheet").addEventListener("click", (e) => {
  if (e.target.closest("[data-foryou-close]")) return hideActionSheet();
  const start = e.target.closest("[data-start]"), today = e.target.closest("[data-today]");
  if (!start && !today) return;
  hideActionSheet();
  if (start) runStart(start.dataset.start);
  else openToday(today.dataset.book, today.dataset.today);
});

function openTab(id) {
  const tab = document.querySelector(`#tabbar .tab[data-tab="${id}"]`);
  if (tab) tab.click();
}

document.getElementById("shelf-empty").addEventListener("click", (e) => {
  const b = e.target.closest("[data-start]");
  if (b) runStart(b.dataset.start);
});

// The Ask tab with the sample book chosen and its example questions
async function askSample() {
  const sample = sampleBook();
  if (!sample) return;
  askPreselected = true;   // their own books aren't ticked on top of it
  askSelected.clear();
  askSelected.add(sample.book_id);
  openTab("view-ask");
  askShowPage("chat");
  if (askLib) renderAskLibrary();
}

function uploadNeedsPlan() {
  showPlansSheet((me && me.trial_ended ? "Your free days have ended. " : "") +
    "Uploading your own books needs a plan. Log in to your account, or get one below.", "guest_mode");
}

async function runStart(what) {
  if (what === "foryou") return openForYou();
  if (what === "upload") return document.getElementById("btn-add-book").click();
  if (what === "plans") return uploadNeedsPlan();
  if (what === "spec") {
    if (libraryLocked()) { openTab("view-shelf"); return setShelfTab("spec"); }
    openTab("view-ask");
    return askShowPage("pick", "spec");
  }
  if (what === "sample") return askSample();
  if (what === "calc") return openTab("view-calc");
  openTab("view-drugs");
  if (what === "drug") {
    drugsTab("lookup");
    if (!lookupDrug) setLookupDrug("Metformin");
    return;
  }
  drugsTab("interactions");
  if (interactionDrugs.length) return;   // their own list is not touched
  await addInteractionDrug("Warfarin");
  await addInteractionDrug("Ibuprofen");
}

// Today, the first part of ✨ For you: flashcards due, the book to go on with, and what the last quizzes showed as weak.
let todayData = null;
async function loadToday() {
  if (!shelfBooks.length) { todayData = null; return renderToday(); }
  try { todayData = await api("/api/today"); } catch (_) { todayData = null; }  // an extra: the shelf works without it
  renderToday();
}

function todayRows() {
  const t = todayData;
  const rows = [];
  const row = (what, b, icon, title, text) =>
    rows.push(`<button class="start-card" data-today="${what}" data-book="${escapeHtml(b.book_id)}"><span class="start-ic">${ic(icon)}</span>` +
      `<span class="start-txt"><strong>${escapeHtml(title)}</strong><small dir="auto">${escapeHtml(text)}</small></span></button>`);
  if (t) {
    t.due.forEach((d) => row("flashcards", d, "layers", `${d.count} flashcard${d.count === 1 ? "" : "s"} to review`, d.title));
    if (t.last_book) row("read", t.last_book, "book-open", "Continue reading", t.last_book.title + (t.last_book.page ? `, page ${t.last_book.page}` : ""));
    t.weak.forEach((w) => row("quiz", w, "repeat", `Revise: ${w.percentage}% on your last quiz`, `${w.chapter} · ${w.title}`));
  }
  return rows;
}

function renderToday() {   // the shelf itself only says how many there are
  const n = todayRows().length, badge = document.getElementById("foryou-count");
  badge.textContent = n;
  badge.hidden = !n;
}

let openingToday = false;
async function openToday(bookId, action) {
  if (openingToday) return;
  openingToday = true;
  try {
    if (await openBook(bookId)) document.querySelector(`#view-book .action-btn[data-action="${action}"]`).click();
  } finally {
    openingToday = false;
  }
}

function renderSpecialtyShelf() {
  const grid = document.getElementById("shelf-spec-grid");
  const empty = document.getElementById("shelf-spec-empty");
  grid.innerHTML = "";
  const words = bookQueryWords(shelfQuery);
  let books;
  if (words.length) {
    // A search looks through every specialty, not just the one picked.
    const seen = new Set();
    books = (shelfCatalog || []).flatMap((x) => x.books).filter((b) => {
      if (seen.has(b.book_id) || !titleMatches(b.title, words)) return false;
      seen.add(b.book_id);
      return true;
    });
  } else {
    const spec = (shelfCatalog || []).find((x) => x.name === shelfSpecialty);
    books = spec ? spec.books : [];
  }
  document.getElementById("shelf-specialty").disabled = words.length > 0;
  document.getElementById("shelf-spec-lock").hidden = !libraryLocked();
  empty.hidden = books.length > 0;
  if (!words.length && shelfSpecialty) empty.innerHTML = comingSoonHtml(shelfSpecialty);
  else empty.textContent = words.length ? `No specialty book matches “${shelfQuery}”.` : "No specialty libraries yet.";
  renderShelf(grid, books, { shared: true });
}

{
  let t = null;
  document.getElementById("shelf-search").addEventListener("input", (e) => {
    clearTimeout(t);
    t = setTimeout(() => {
      shelfQuery = e.target.value.trim();
      if (shelfTab === "spec") renderSpecialtyShelf();
      else renderMyShelf();
    }, 120);
  });
}

function bookTile(book, { shared = false, list = false } = {}) {
  const wrap = document.createElement("div");
  wrap.className = list ? "book-row" : "book-tile-wrap";

  const btn = document.createElement("button");
  btn.className = "book-tile";
  btn.setAttribute("aria-label", `Open ${book.title}`);
  const dot = book.qa_indexed ? '<span class="status-dot" title="Indexed for AI Q&A"></span>' : "";
  const coverStyle = book.cover_color ? ` style="background:${book.cover_color}"` : "";
  // The real cover (page 1) replaces the 📘 placeholder once it loads --
  // see loadCoverThumbs. A chosen cover colour still shows until then.
  btn.innerHTML = `<div class="book-cover"${coverStyle} data-cover="${book.book_id}" data-shared="${shared ? 1 : 0}">${ic("book", " cover-ic")}${dot}</div>`;
  const locked = shared && bookLocked(book.book_id);
  const open = () => (locked ? showLibraryPlans() : openBook(book.book_id));
  if (locked) {
    wrap.classList.add("is-locked");
    btn.setAttribute("aria-label", `${book.title}: comes with a plan`);
    btn.insertAdjacentHTML("beforeend", `<span class="lock-badge">${ic("lock")}</span>`);
  }
  btn.addEventListener("click", open);

  // The title is its own control: in the grid a long one is cut to two
  // lines, and a tap shows it whole (a tap on the cover opens the book).
  const title = document.createElement(list ? "button" : "div");
  title.className = "book-title-label";
  title.textContent = book.title;
  title.title = book.title;
  if (list) {
    title.classList.add("book-row-title");
    const pages = book.page_count ? `<span class="book-row-meta">${Number(book.page_count)} pages</span>` : "";
    title.innerHTML = `<span>${escapeHtml(book.title)}</span>${pages}`;
    title.addEventListener("click", open);
  } else {
    title.setAttribute("role", "button");
    title.tabIndex = 0;
    title.addEventListener("click", () => title.classList.toggle("is-expanded"));
  }
  wrap.appendChild(btn);
  wrap.appendChild(title);
  if (locked && !book.in_library) return wrap;
  if (shared) {
    // Specialty books are the library's: no rename/colour/delete menu, but a
    // toggle that shows the book in My books as well (or takes it off).
    const on = book.source === "shared" ? !!book.in_library : shelfInLibrary.has(book.book_id);
    const toggle = document.createElement("button");
    toggle.className = "lib-toggle" + (on ? " is-on" : "");
    toggle.setAttribute("aria-pressed", on ? "true" : "false");
    toggle.innerHTML = on ? `${ic("check")}<span>In my books</span>` : `${ic("plus")}<span>Add to my books</span>`;
    toggle.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleInLibrary(book, !on, toggle);
    });
    wrap.appendChild(toggle);
    return wrap;
  }

  const menuBtn = document.createElement("button");
  menuBtn.className = "book-menu-btn";
  menuBtn.textContent = "⋮";
  menuBtn.title = "Book options";
  menuBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    openBookMenu(book);
  });

  wrap.appendChild(menuBtn);
  return wrap;
}

function renderShelfViewToggle() {
  const view = shelfView();
  document.querySelectorAll("#view-shelf .view-btn").forEach((b) => b.classList.toggle("is-active", b.dataset.view === view));
}
document.querySelectorAll("#view-shelf .view-btn").forEach((b) =>
  b.addEventListener("click", () => {
    try { localStorage.setItem("shelfView", b.dataset.view); } catch (_) {}
    renderShelfViewToggle();
    if (shelfTab === "spec") renderSpecialtyShelf();
    else renderMyShelf();
  })
);
renderShelfViewToggle();

// Safe for text AND for double- or single-quoted attribute values: titles
// come from uploaded file names, and a '"' there used to end the attribute.
function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

// ---------------------------------------------------------------------
// Rich text for AI answers: right-to-left lines, bold, bullets, citations
// ---------------------------------------------------------------------
// A Persian/Arabic answer is full of English terms (SSRI, CBT, ESRD), and
// a whole bubble given one direction lays such lines out backwards and
// aligned to the wrong side. Each line is therefore its own block whose
// direction follows the line's DOMINANT script (counting letters, not just
// the first one -- "- SSRI ها خط اول..." is a right-to-left line).
// Markdown the model writes (**bold**, "- " bullets, # headings) is
// rendered instead of shown as raw asterisks.

const RTL_CHARS = /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]/g;
const LTR_CHARS = /[A-Za-z\u00C0-\u024F\u0400-\u04FF]/g;

function lineDir(line, fallback) {
  const rtl = (line.match(RTL_CHARS) || []).length;
  const ltr = (line.match(LTR_CHARS) || []).length;
  if (!rtl && !ltr) return fallback;
  return rtl >= ltr ? "rtl" : "ltr";
}

function inlineMarkdown(escapedLine) {
  return escapedLine
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*\*(?=\s|$)/g, "$1")       // a dangling ** left over by the model
    .replace(/\[(\d+)\]/g, (m, n) => `<span class="cite-marker" data-n="${n}">[${n}]</span>`);
}

function richText(text) {
  const lines = String(text || "").replace(/\r/g, "").split("\n");
  const whole = lineDir(text || "", "ltr");
  let prev = whole;
  const out = lines.map((raw) => {
    let line = raw.replace(/\s+$/, "");
    if (!line.trim()) return `<div class="gap"></div>`;
    const dir = lineDir(line, prev);
    prev = dir;
    let html;
    const heading = line.match(/^\s*#{1,4}\s+(.*)$/);
    const bullet = line.match(/^(\s*)[-*•]\s+(.*)$/);
    if (heading) html = `<strong>${inlineMarkdown(escapeHtml(heading[1]))}</strong>`;
    else if (bullet) html = `${bullet[1] ? "&nbsp;&nbsp;" : ""}• ${inlineMarkdown(escapeHtml(bullet[2]))}`;
    else html = inlineMarkdown(escapeHtml(line));
    return `<div dir="${dir}">${html}</div>`;
  });
  return `<div class="rich" dir="${whole}">${out.join("")}</div>`;
}

// ---------------------------------------------------------------------
// Book ⋮ menu (rename / cover color / delete) -- a generic bottom action
// sheet, reused for all three so there's one popup pattern in the app
// rather than three different ones.
// ---------------------------------------------------------------------

const COVER_COLORS = ["#8a5a3c", "#c0392b", "#2678b6", "#2e8b57", "#8e44ad", "#e67e22", "#34495e", "#d4af37"];

function showActionSheet(html) {
  document.getElementById("action-sheet").innerHTML = html;
  document.getElementById("action-sheet-backdrop").hidden = false;
}

function hideActionSheet() {
  document.getElementById("action-sheet-backdrop").hidden = true;
  document.getElementById("action-sheet").innerHTML = "";
}

document.getElementById("action-sheet-backdrop").addEventListener("click", (e) => {
  if (e.target.id === "action-sheet-backdrop") hideActionSheet();
});

function openBookMenu(book) {
  showActionSheet(`
    <div class="sheet-title">${escapeHtml(book.title)}</div>
    <button id="sheet-edit-name">${ic("pencil")} Edit name</button>
    <button id="sheet-delete" class="danger">${ic("trash-2")} Delete book</button>
  `);
  document.getElementById("sheet-edit-name").addEventListener("click", () => promptRenameFromShelf(book));
  document.getElementById("sheet-delete").addEventListener("click", () => confirmDeleteBook(book));
}

function promptRenameFromShelf(book) {
  showActionSheet(`
    <div class="sheet-title">Rename book</div>
    <div class="name-editor" style="padding: 0 20px 18px;">
      <input id="sheet-rename-input" type="text" maxlength="200" value="${escapeHtml(book.title)}" />
      <button id="sheet-rename-save" class="btn">Save</button>
    </div>
  `);
  const input = document.getElementById("sheet-rename-input");
  input.focus();
  input.select();
  const save = async () => {
    const newTitle = input.value.trim();
    if (!newTitle) {
      alertMsg("Title can't be empty.");
      return;
    }
    try {
      await api(`/api/books/${book.book_id}/rename`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: newTitle }),
      });
    } catch (e) {
      alertMsg("Couldn't rename this book: " + e.message);
      return;
    }
    hideActionSheet();
    // Keep the open book detail view (if this is the currently-open book)
    // in sync too, since renaming now happens from the shelf, not from
    // inside the book itself.
    if (currentBook && currentBook.book_id === book.book_id) {
      currentBook.title = newTitle;
      renderBookHeader();
    }
    loadShelf();
  };
  document.getElementById("sheet-rename-save").addEventListener("click", save);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") save();
  });
}

function openCoverPicker(book) {
  const swatches = COVER_COLORS
    .map(
      (c) =>
        `<button class="color-swatch ${book.cover_color === c ? "selected" : ""}" data-color="${c}" style="background:${c}" title="${c}"></button>`
    )
    .join("");
  showActionSheet(`
    <div class="sheet-title">Cover color</div>
    <div class="color-swatch-row">${swatches}</div>
  `);
  document.querySelectorAll(".color-swatch").forEach((sw) => {
    sw.addEventListener("click", async () => {
      try {
        await api(`/api/books/${book.book_id}/cover`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ color: sw.dataset.color }),
        });
      } catch (e) {
        alertMsg("Couldn't change the cover color: " + e.message);
        return;
      }
      hideActionSheet();
      loadShelf();
    });
  });
}

function confirmDeleteBook(book) {
  const doDelete = async () => {
    try {
      await api(`/api/books/${book.book_id}`, { method: "DELETE" });
    } catch (e) {
      alertMsg("Couldn't delete this book: " + e.message);
      return;
    }
    if (currentBook && currentBook.book_id === book.book_id) showView("view-shelf");
    loadShelf();
  };
  // Long titles are shortened: Telegram refuses a dialog over 256 characters,
  // which used to make such a book impossible to delete.
  const shortTitle = book.title.length > 120 ? book.title.slice(0, 117) + "…" : book.title;
  hideActionSheet();
  confirmMsg(`Delete "${shortTitle}"? This can't be undone.`).then((ok) => { if (ok) doDelete(); });
}

// ---------------------------------------------------------------------
// Bookmarks (main shelf page): one row per book that currently has a
// bookmark set, tapping jumps straight into that book's reader at that
// exact page.
// ---------------------------------------------------------------------

document.getElementById("btn-bookmarks").addEventListener("click", () => {
  showView("view-bookmarks");
  loadBookmarks();
});

let bookmarksLoadSeq = 0;

async function loadBookmarks() {
  const list = document.getElementById("bookmarks-list");
  const empty = document.getElementById("bookmarks-empty");
  const seq = ++bookmarksLoadSeq;
  let books;
  try {
    ({ books } = await api("/api/books?all=1"));
  } catch (e) {
    alertMsg("Couldn't load bookmarks: " + e.message);
    return;
  }
  if (seq !== bookmarksLoadSeq) return;
  list.innerHTML = "";
  const bookmarked = books.filter((b) => b.bookmark_page && !readingOff(b.book_id));
  empty.hidden = bookmarked.length > 0;
  bookmarked.forEach((book) => {
    const row = document.createElement("button");
    row.className = "bookmark-row";
    const coverStyle = book.cover_color ? ` style="background:${book.cover_color}"` : "";
    row.innerHTML = `
      <span class="bookmark-cover"${coverStyle}>${ic("book", " cover-ic")}</span>
      <span class="bookmark-info">
        <span class="bookmark-title">${escapeHtml(book.title)}</span>
        <span class="muted">Page ${book.bookmark_page}</span>
      </span>
      <span class="bookmark-chevron">›</span>
    `;
    row.addEventListener("click", () => openBookAtPage(book.book_id, book.bookmark_page));
    list.appendChild(row);
  });
}

async function openBookAtPage(bookId, page) {
  if (await openBook(bookId)) await openReader(page);
}

// A citation tapped in an answer: open that book at the cited page, show
// the quoted passage above the page, and highlight it on the page itself.
// Works for specialty books too (the server opens them on first use).
let readerSource = null;   // {page, text, n} while a cited passage is being shown

async function openSource(bookId, page, text, n, title) {
  if (readingOff(bookId)) return showCitation({ title, page, text, n });
  readerSource = { page, text: text || "", n };
  if (!currentBook || currentBook.book_id !== bookId) {
    try {
      currentBook = await api(`/api/books/${bookId}`);
    } catch (e) {
      readerSource = null;
      return alertMsg("Couldn't open that book: " + e.message);
    }
    renderBookHeader();
  }
  await openReader(page);
}

function showReaderSource() {
  const box = document.getElementById("reader-source");
  if (!readerSource || readerSource.page !== readerState.pageNum) {
    box.hidden = true;
    return;
  }
  document.getElementById("reader-source-label").innerHTML =
    `${ic("pin")} Source${readerSource.n ? ` [${Number(readerSource.n)}]` : ""} · page ${Number(readerSource.page)}`;
  document.getElementById("reader-source-text").innerHTML = richText(readerSource.text);
  box.hidden = false;
}

// Best effort: mark the text-layer pieces of this page that belong to the
// quoted passage. Pieces are matched on normalised words, so line breaks
// and hyphenation in the PDF don't stop the match.
function highlightSourceOnPage() {
  if (!readerSource || readerSource.page !== readerState.pageNum) return;
  const norm = (t) => t.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
  const excerpt = " " + norm(readerSource.text.replace(/…$/, "")) + " ";
  if (excerpt.trim().length < 12) return;
  const packed = excerpt.replace(/ /g, "");  // a line that ends in half a word: the passage has the word whole
  document.querySelectorAll("#reader-text-layer span").forEach((span) => {
    const t = norm(span.textContent || "");
    if ((t.length >= 4 && excerpt.includes(" " + t + " ")) || (t.length >= 16 && packed.includes(t.replace(/ /g, "")))) span.classList.add("src-hl");
  });
  const first = document.querySelector("#reader-text-layer span.src-hl");
  if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
}

// ---------------------------------------------------------------------
// Request a Book: send a URL to the admin from the shelf itself (the
// customer doesn't have this book yet, so it can't live under one book's
// own action grid). Everything past this submit step -- the admin's price
// quote, payment, delivery -- happens as chat messages, not in this mini
// app, since the customer needs a live notification when the admin
// responds and a screen left open here can't reliably deliver that.
// ---------------------------------------------------------------------

document.getElementById("btn-request-book").addEventListener("click", () => {
  document.getElementById("request-book-url").value = "";
  document.getElementById("request-book-note").value = "";
  document.getElementById("request-book-result").innerHTML = "";
  showView("view-request-book");
});

document.getElementById("request-book-send").addEventListener("click", async () => {
  const url = document.getElementById("request-book-url").value.trim();
  const note = document.getElementById("request-book-note").value.trim();
  const result = document.getElementById("request-book-result");
  if (!url) {
    result.innerHTML = `<p class="error-text">Please enter the book's URL.</p>`;
    return;
  }
  const btn = document.getElementById("request-book-send");
  btn.disabled = true;
  result.innerHTML = `<p class="spinner-line">${ic("hourglass")} Sending…</p>`;
  try {
    await api("/api/request-book", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, note }),
    });
    result.innerHTML = `<p class="muted">${ic("circle-check")} Sent! Check your Telegram chat with this bot for the admin's reply.</p>`;
    document.getElementById("request-book-url").value = "";
    document.getElementById("request-book-note").value = "";
  } catch (e) {
    result.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
  } finally {
    btn.disabled = false;
  }
});

document.getElementById("btn-add-book").addEventListener("click", () => {
  if (shelfLimit !== null && shelfCount >= shelfLimit) {
    alertMsg(
      `Your free plan holds ${shelfLimit} books on the shelf at a time, and you have ${shelfCount}. ` +
        "Delete a book you're done with to free up a slot, or buy a plan (profile button > Buy a plan) " +
        "for an unlimited shelf."
    );
    return;
  }
  document.getElementById("file-input").click();
});

document.getElementById("file-input").addEventListener("change", (e) => {
  const files = Array.from(e.target.files || []);
  e.target.value = "";
  if (files.length) uploadFiles(files);
});

// ---------------------------------------------------------------------
// Chunked upload (shelf books, and specialty books for the admin)
// ---------------------------------------------------------------------
// The file goes up in small parts (the server sets the size, 1 MB),
// UPLOAD_PARALLEL at a time, each written straight into place on the
// server. Several streams use a slow or far-away connection much better
// than one, and a part that fails is retried on its own instead of the
// whole book starting over. The server keeps an upload's progress on disk,
// so a restart (every deploy is one) only pauses it: parts are retried for
// about two minutes, which outlasts a restart, and carry on where they were.

const UPLOAD_PARALLEL = 4;
const UPLOAD_RETRIES = 16;
const uploadRetryDelay = (attempt) => Math.min(2000 * attempt, 10000);

// --- stay on the latest deployed version -------------------------------
// Telegram keeps a mini app's page alive between opens, so a user can run
// an old app.js for hours after a deploy. The page compares its own
// version (the ?v= it was loaded with) with the server's and reloads when
// it's behind -- checked when the app comes back to the foreground and
// right before an upload starts.
const APP_VERSION = (() => {
  const src = (document.currentScript && document.currentScript.src) || "";
  const m = src.match(/[?&]v=(\d+)/);
  return m ? parseInt(m[1], 10) : 0;
})();

// Something the user would lose on a reload: an upload or a question in
// flight, or text typed into a question box.
function userIsBusy() {
  if (uploadsInFlight > 0 || askBusy || drugsBusy) return true;
  if (!document.getElementById("view-web").hidden) return true;  // a reload would drop the live browser
  return ["ask-question", "lookup-question", "web-live"].some((id) => {
    const el = document.getElementById(id);
    return el && el.value.trim();
  });
}

async function reloadIfOutdated() {
  if (userIsBusy()) return false;  // try again next time the app comes back
  try {
    const { version } = await api("/api/version");
    if (version && APP_VERSION && version > APP_VERSION) {
      window.location.reload();
      return true;
    }
  } catch (_) { /* offline or server busy: keep going on this version */ }
  return false;
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") reloadIfOutdated();
});

// "12.4 / 85.0 MB · 1.8 MB/s · ~41 s left" -- so a slow upload shows
// whether it's moving, and how fast the connection really is.
function uploadProgressText(fraction, bytesDone, total, startedAt) {
  const mb = (b) => (b / 1048576).toFixed(1);
  const secs = (Date.now() - startedAt) / 1000;
  if (fraction >= 1) return "Checking the file…";
  if (secs < 1.5 || bytesDone <= 0) return `Uploading… ${mb(bytesDone)} / ${mb(total)} MB`;
  const rate = bytesDone / secs;
  const left = Math.max(0, (total - bytesDone) / rate);
  const eta = left > 90 ? `~${Math.round(left / 60)} min left` : `~${Math.round(left)} s left`;
  return `Uploading… ${mb(bytesDone)} / ${mb(total)} MB · ${(rate / 1048576).toFixed(1)} MB/s · ${eta}`;
}

function putChunk(url, blob, onBytes) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url);
    Object.entries(authHeaders()).forEach(([k, v]) => xhr.setRequestHeader(k, v));
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.addEventListener("progress", (e) => { if (e.lengthComputable) onBytes(e.loaded); });
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) return resolve();
      let detail = null;
      try { detail = JSON.parse(xhr.responseText).detail; } catch (_) { /* ignore */ }
      const err = new Error((typeof detail === "string" && detail) || `Upload failed (${xhr.status})`);
      err.status = xhr.status;
      reject(err);
    };
    xhr.onerror = () => reject(new Error("Network error"));
    xhr.send(blob);
  });
}

let uploadsInFlight = 0;

async function chunkedUpload(file, opts) {
  if (await reloadIfOutdated()) throw new Error("The app was just updated -- please start the upload again.");
  uploadsInFlight++;
  try {
    return await _chunkedUploadAwake(file, opts);
  } finally {
    uploadsInFlight--;
  }
}

async function _chunkedUploadAwake(file, { target = "shelf", title, specialty, series, volume, onProgress }) {
  // Keep the screen on: Android pauses a backgrounded WebView, and a
  // sleeping screen is the usual reason a long upload "stops". (This used
  // to share its name with _chunkedUpload below, which replaced it, so the
  // screen was never actually kept on.)
  let wakeLock = null;
  try { if (navigator.wakeLock) wakeLock = await navigator.wakeLock.request("screen"); } catch (_) { /* not supported */ }
  try {
    return await _chunkedUpload(file, { target, title, specialty, series, volume, onProgress });
  } finally {
    try { if (wakeLock) await wakeLock.release(); } catch (_) { /* already released */ }
  }
}

// One part straight to the bucket (a presigned URL: no sign-in header, which
// the bucket wouldn't accept). Resolves with the part's ETag.
function putPart(url, blob, onBytes) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url);
    xhr.upload.addEventListener("progress", (e) => { if (e.lengthComputable) onBytes(e.loaded); });
    xhr.onload = () => {
      const etag = xhr.getResponseHeader("ETag");
      if (xhr.status >= 200 && xhr.status < 300 && etag) return resolve(etag);
      const err = new Error(`Upload failed (${xhr.status}${etag ? "" : ", no ETag"})`);
      err.status = xhr.status || 0;
      reject(err);
    };
    xhr.onerror = () => { const err = new Error("Network error"); err.status = 0; reject(err); };
    xhr.send(blob);
  });
}

// The phone sends the parts to the bucket itself (book_store.py), skipping the
// server's long route. Returns null if the bucket can't be reached at all, so
// the caller falls back to uploading through the server.
async function _directUpload(file, start, onProgress, startedAt) {
  const { upload_id: id, part_size: size, urls } = start;
  const loaded = new Array(urls.length).fill(0);
  const etags = new Array(urls.length).fill(null);
  let anyDone = false;
  const report = () => {
    if (!onProgress) return;
    const done = loaded.reduce((a, b) => a + b, 0);
    onProgress(done / file.size, uploadProgressText(done / file.size, done, file.size, startedAt));
  };
  let next = 0;
  const worker = async () => {
    while (next < urls.length) {
      const i = next++;
      const blob = file.slice(i * size, Math.min(file.size, (i + 1) * size));
      for (let attempt = 1; ; attempt++) {
        try {
          etags[i] = await putPart(urls[i], blob, (b) => { loaded[i] = b; report(); });
          loaded[i] = blob.size;
          anyDone = true;
          report();
          break;
        } catch (e) {
          // Never reached the bucket even once (blocked, CORS): give up on
          // the direct route quickly and let the server take the file.
          if (!anyDone && attempt >= 2) throw Object.assign(e, { unreachable: true });
          if (attempt >= UPLOAD_RETRIES) throw e;
          loaded[i] = 0;
          report();
          await new Promise((r) => setTimeout(r, uploadRetryDelay(attempt)));
        }
      }
    }
  };
  try {
    await Promise.all(Array.from({ length: Math.min(UPLOAD_PARALLEL, urls.length) }, worker));
  } catch (e) {
    api(`/api/uploads/${id}`, { method: "DELETE" }).catch(() => {});
    if (e.unreachable) return null;
    throw e;
  }
  if (onProgress) onProgress(1, "Checking the file…");
  for (let attempt = 1; ; attempt++) {
    try {
      return await api(`/api/uploads/${id}/complete`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ parts: etags.map((etag, i) => ({ n: i + 1, etag })) }),
      });
    } catch (e) {
      const unreachable = !e.status || e.status === 502 || e.status === 503;
      if (!unreachable || attempt >= 8) throw e;
      await new Promise((r) => setTimeout(r, uploadRetryDelay(attempt)));
    }
  }
}

let directUploadBroken = false;  // the bucket couldn't be reached once: use the server for the rest of this visit

async function _chunkedUpload(file, { target, title, specialty, series, volume, onProgress }) {
  const startedAt = Date.now();
  const startBody = { filename: file.name, size: file.size, title, target, specialty, series, volume };
  let start = await api("/api/uploads", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ...startBody, direct: !directUploadBroken }),
  });
  if (start.mode === "direct") {
    const done = await _directUpload(file, start, onProgress, startedAt);
    if (done) return done;
    directUploadBroken = true;
    if (onProgress) onProgress(0, "Uploading through the server…");
    start = await api("/api/uploads", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(startBody),
    });
  }
  const { upload_id: id, chunk_size: size, chunks } = start;
  const loaded = new Array(chunks).fill(0);
  const report = () => {
    if (!onProgress) return;
    const done = loaded.reduce((a, b) => a + b, 0);
    onProgress(done / file.size, uploadProgressText(done / file.size, done, file.size, startedAt));
  };

  let next = 0;
  const worker = async () => {
    while (next < chunks) {
      const i = next++;
      const blob = file.slice(i * size, Math.min(file.size, (i + 1) * size));
      for (let attempt = 1; ; attempt++) {
        try {
          await putChunk(`/api/uploads/${id}/chunk?index=${i}`, blob, (b) => { loaded[i] = b; report(); });
          loaded[i] = blob.size;
          report();
          break;
        } catch (e) {
          // 4xx other than a cut-off chunk is not going to improve on retry.
          const permanent = e.status && e.status !== 400 && e.status < 500;
          if (permanent || attempt >= UPLOAD_RETRIES) throw e;
          loaded[i] = 0;
          report();
          await new Promise((r) => setTimeout(r, uploadRetryDelay(attempt)));
        }
      }
    }
  };
  try {
    await Promise.all(Array.from({ length: Math.min(UPLOAD_PARALLEL, chunks) }, worker));
  } catch (e) {
    api(`/api/uploads/${id}`, { method: "DELETE" }).catch(() => {});
    throw e;
  }
  if (onProgress) onProgress(1, "Checking the file…");
  for (let attempt = 1; ; attempt++) {
    try {
      return await api(`/api/uploads/${id}/finish`, { method: "POST" });
    } catch (e) {
      // Only while the server is unreachable (a restart): anything it
      // actually answered is final.
      const unreachable = !e.status || e.status === 502 || e.status === 503;
      if (!unreachable || attempt >= 8) throw e;
      await new Promise((r) => setTimeout(r, uploadRetryDelay(attempt)));
    }
  }
}

// Shelf upload: the sheet asks for the title (and the volume numbers when
// it is a multi-volume book), then the files go up one after another.
async function uploadFiles(files) {
  const items = await askVolumes(files);
  if (!items) return;
  showView("view-upload");
  const bar = document.getElementById("upload-bar");
  const status = document.getElementById("upload-status");
  let lastId = null;
  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    const label = items.length > 1 ? `${it.label} (${i + 1} of ${items.length}): ` : "";
    bar.style.width = "0%";
    status.textContent = `${label}Starting upload…`;
    try {
      const data = await chunkedUpload(it.file, {
        target: "shelf",
        title: it.title,
        series: it.series,
        volume: it.volume,
        onProgress: (f, text) => {
          bar.style.width = Math.round(f * 100) + "%";
          status.textContent = label + text;
        },
      });
      lastId = data.book_id;
    } catch (e) {
      showView("view-shelf");
      await loadShelf();
      if (e.detail && e.detail.refused) {
        // Not a medical book: say so, and offer the appeal. Further volumes of the same book stop here too.
        return showRefused(e.detail);
      }
      const msg = e.message === "Network error" ? "Upload failed -- check your connection and try again." : e.message;
      return alertMsg(items.length > 1 ? `${it.label}: ${msg}` : msg);
    }
  }
  showView("view-shelf");
  // One book opens straight away; several volumes stay on the shelf, together.
  loadShelf().then(() => { if (items.length === 1 && lastId) openBook(lastId); });
}

// ---------------------------------------------------------------------
// A refused upload (medical books only) and its appeal
// ---------------------------------------------------------------------

let refusedAppealId = null;

function showRefused(detail) {
  refusedAppealId = detail.appeal_id || null;
  const title = detail.title ? `“${detail.title}”` : "This book";
  document.getElementById("refused-text").textContent =
    `${title} wasn't added: only medical books are allowed in Medical Toolkit.` +
    (detail.reason ? ` It looks like: ${detail.reason}` : "");
  document.getElementById("refused-note").value = "";
  document.getElementById("refused-error").hidden = true;
  const btn = document.getElementById("refused-appeal");
  btn.hidden = !refusedAppealId;
  btn.disabled = false;
  document.getElementById("refused-sheet").hidden = false;
}

function closeRefused() {
  document.getElementById("refused-sheet").hidden = true;
  refusedAppealId = null;
}

async function sendAppeal() {
  if (!refusedAppealId) return;
  const btn = document.getElementById("refused-appeal");
  const err = document.getElementById("refused-error");
  btn.disabled = true;
  try {
    await api("/api/uploads/appeal", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ appeal_id: refusedAppealId, note: document.getElementById("refused-note").value }),
    });
    closeRefused();
    alertMsg("Sent for review. You'll get a message in the bot once an admin has checked the book.");
  } catch (e) {
    btn.disabled = false;
    err.textContent = e.message;
    err.hidden = false;
  }
}

document.getElementById("refused-appeal").addEventListener("click", sendAppeal);
document.getElementById("refused-ok").addEventListener("click", closeRefused);
document.getElementById("refused-close").addEventListener("click", closeRefused);
document.getElementById("refused-sheet").addEventListener("click", (e) => {
  if (e.target.id === "refused-sheet") closeRefused();
});

// ---------------------------------------------------------------------
// Several volumes of one book
// ---------------------------------------------------------------------
// A multi-volume book is uploaded as one file per volume, all under the
// book's own title; each is stored as "<title> — Volume N" and the Ask
// picker shows them together (tick the title for every volume, or one).

const VOLUME_RE = /(?:^|[\s._\-(\[])(?:vol(?:ume)?|v|part|pt|tome|book)[\s._\-]*0*(\d{1,2})(?=$|[\s._\-)\]])/i;

function cleanFileTitle(name) {
  // "Harrison_s_Principles" -> "Harrison's Principles" (an apostrophe can't be in many shared file names)
  return name.replace(/\.pdf$/i, "").replace(/([A-Za-z])_s(?=_|$)/g, "$1's").replace(/[_]+/g, " ").replace(/\s+/g, " ").trim();
}

// "Harrison_s_Principles_Vol_2_22e.pdf" -> {base: "Harrison s Principles 22e", volume: 2}
function detectVolume(name) {
  const raw = name.replace(/\.pdf$/i, "");
  const m = raw.match(VOLUME_RE);
  if (!m) return { base: cleanFileTitle(name), volume: null };
  const base = cleanFileTitle((raw.slice(0, m.index) + " " + raw.slice(m.index + m[0].length)).replace(/[\s._\-]+$/, ""));
  return { base: base.replace(/[\s\-–—,(\[]+$/, "").trim(), volume: parseInt(m[1], 10) };
}

let volSheetResolve = null;

// Resolves with [{file, title, series, volume, label}] in upload order, or null if cancelled.
// `volumes`: numbers this book already has (new files are numbered after
// them); `multi`: it is known to be a multi-volume book.
function askVolumes(files, { title = "", head = "Add a book", volumes = [], multi: knownMulti = false, convertId = null } = {}) {
  files = Array.from(files || []).filter((f) => f && f.size);
  if (!files.length) return Promise.resolve(null);
  for (const f of files) {
    if (f.size > maxUploadMb * 1024 * 1024) {
      alertMsg(`"${f.name}" is over the ${maxUploadMb}MB limit (${(f.size / 1024 / 1024).toFixed(1)}MB).`);
      return Promise.resolve(null);
    }
  }
  const found = files.map((f) => ({ file: f, ...detectVolume(f.name) }));
  // Volumes found in the names: in that order; otherwise as picked.
  if (found.every((x) => x.volume)) found.sort((a, b) => a.volume - b.volume);
  const multi = knownMulti || files.length > 1 || found[0].volume != null;
  document.getElementById("vol-head").textContent = files.length > 1 ? `Add ${files.length} files` : head;
  document.getElementById("vol-title").value = title || found[0].base || cleanFileTitle(files[0].name);
  document.getElementById("vol-multi").checked = multi;
  document.getElementById("vol-error").hidden = true;
  volSheetExisting = new Set(volumes);
  volSheetConverting = !!convertId;
  const used = new Set(volumes);
  document.getElementById("vol-files").innerHTML = found
    .map((x, i) => {
      let n = x.volume && !used.has(x.volume) ? x.volume : null;
      if (!n) { n = 1; while (used.has(n)) n++; }
      used.add(n);
      return `<div class="vol-file" data-i="${i}">${ic("file-text")}<span class="vol-name">${escapeHtml(x.file.name)}</span>` +
        `<label class="vol-num">Volume <input type="number" min="1" max="99" inputmode="numeric" value="${n}" data-vol="${i}" /></label></div>`;
    })
    .join("");
  volSheetFiles = found.map((x) => x.file);
  // A volume added later joins its book by the same title: offer the titles
  // of the multi-volume books already here.
  const known = new Set();
  const addSeries = (b) => { if (b && b.series) known.add(b.series); };
  shelfBooks.forEach(addSeries);
  if (askLib) {
    (askLib.my_books || []).forEach(addSeries);
    (askLib.specialties || []).forEach((sp) => sp.books.forEach(addSeries));
  }
  document.getElementById("vol-series-list").innerHTML = [...known].map((t) => `<option value="${escapeHtml(t)}"></option>`).join("");
  syncVolSheet();
  document.getElementById("vol-sheet").hidden = false;
  return new Promise((resolve) => { volSheetResolve = resolve; });
}

let volSheetFiles = [];
let volSheetExisting = new Set();
let volSheetConverting = false;  // the book already in becomes Volume 1  // volumes the book already has (adding to a multi-volume book)

function syncVolSheet() {
  const multi = document.getElementById("vol-multi").checked;
  const several = volSheetFiles.length > 1;
  const hint = document.getElementById("vol-hint");
  hint.hidden = !multi;
  hint.textContent = volSheetConverting && multi
    ? "The file already in the library becomes Volume 1, and these files are added as the next volumes, all under this title."
    : "The volumes are kept together under this title. In Ask, ticking the title picks every volume, or tick just the one you need.";
  document.querySelectorAll("#vol-files .vol-num").forEach((el) => { el.hidden = !multi; });
  // Several files that aren't volumes of one book are separate books, each under its own name.
  const label = document.querySelector("#vol-sheet .vol-label");
  label.textContent = multi ? "Title of the book (all volumes)" : "Title";
  label.hidden = several && !multi;
  document.getElementById("vol-title").hidden = several && !multi;
}

function closeVolSheet(result) {
  document.getElementById("vol-sheet").hidden = true;
  const resolve = volSheetResolve;
  volSheetResolve = null;
  if (resolve) resolve(result);
}

function submitVolSheet() {
  const err = document.getElementById("vol-error");
  const fail = (msg) => { err.textContent = msg; err.hidden = false; };
  const multi = document.getElementById("vol-multi").checked;
  const title = document.getElementById("vol-title").value.replace(/\s+/g, " ").trim();
  if (!multi) {
    if (volSheetFiles.length > 1) {
      return closeVolSheet(volSheetFiles.map((f) => ({ file: f, title: cleanFileTitle(f.name), label: cleanFileTitle(f.name) })));
    }
    if (!title) return fail("Type the book's title.");
    return closeVolSheet([{ file: volSheetFiles[0], title, label: title }]);
  }
  if (!title) return fail("Type the book's title: every volume is kept under it.");
  const items = [];
  const seen = new Set();
  for (const input of document.querySelectorAll("#vol-files input[data-vol]")) {
    const n = parseInt(input.value, 10);
    if (!(n >= 1 && n <= 99)) return fail("Each volume needs a number from 1 to 99.");
    if (seen.has(n)) return fail(`Volume ${n} is listed twice.`);
    if (volSheetExisting.has(n)) {
      return fail(volSheetConverting && n === 1
        ? "Volume 1 is the file already in the library. Number these from 2."
        : `Volume ${n} is already in the library.`);
    }
    seen.add(n);
    const file = volSheetFiles[parseInt(input.dataset.vol, 10)];
    items.push({ file, title: `${title} — Volume ${n}`, series: title, volume: n, label: `Volume ${n}` });
  }
  items.sort((a, b) => a.volume - b.volume);
  closeVolSheet(items);
}

document.getElementById("vol-multi").addEventListener("change", syncVolSheet);
document.getElementById("vol-go").addEventListener("click", submitVolSheet);
document.getElementById("vol-cancel").addEventListener("click", () => closeVolSheet(null));
document.getElementById("vol-close").addEventListener("click", () => closeVolSheet(null));
document.getElementById("vol-sheet").addEventListener("click", (e) => {
  if (e.target.id === "vol-sheet") closeVolSheet(null);
});

// ---------------------------------------------------------------------
// Book detail
// ---------------------------------------------------------------------

let currentBook = null;

async function openBook(bookId) {
  let book;
  try {
    book = await api(`/api/books/${bookId}`);
  } catch (e) {
    if (!e.limit) alertMsg("Couldn't open that book: " + e.message);   // e.limit: the plans are already shown
    return false;
  }
  currentBook = book;
  if (!readingOff(bookId)) prefetchBook(bookId, book.bookmark_page || 1);
  panelSeq++;
  flashcardChapterFilter = null;  // a chapter index from a previously-open book wouldn't mean anything here
  renderBookHeader();
  renderBookJobs([]);
  closeBookTool();
  showView("view-book");
  return true;
}

function isSpecialtyBook(book) {
  return !!book && book.source === "shared";
}

// Specialty books are divided into chapters for everyone when the admin
// adds them, so they have no "Divide into chapters" step -- if chapters
// aren't there yet, they're still being prepared.
function noChaptersText(what) {
  return isSpecialtyBook(currentBook)
    ? `This book's chapters are still being prepared. Please check back in a few minutes to ${what}.`
    : `Divide this book into chapters first, then come back to ${what}.`;
}

// "Ask questions using AI" inside a book goes to the 💬 Ask tab with only
// this book ticked, ready for a question -- one place to ask, whether it's
// one book or several. A book that isn't searchable yet is made searchable
// first and ticked when that finishes.
async function askAboutCurrentBook() {
  const book = currentBook;
  showView("view-ask");
  await loadAskLibrary();
  askSelected.clear();
  if (isSpecialtyBook(book)) {
    const spec = askLib.specialties.find((x) => x.books.some((b) => b.book_id === book.book_id));
    if (spec) askSpecialty = spec.name;
  }
  if (book.qa_indexed) {
    askSelected.add(book.book_id);
  } else if (!isSpecialtyBook(book)) {
    askIndexOwn(book.book_id);  // ticks it itself once searchable
  }
  askStartTopic();
  renderAskLibrary();
  askShowPage("chat");
  const q = document.getElementById("ask-question");
  q.focus();
  q.scrollIntoView({ block: "center" });
}

function renderBookHeader() {
  // Specialty books come divided into chapters; the button would only confuse.
  document.querySelector('.action-btn[data-action="chapters"]').hidden = isSpecialtyBook(currentBook);
  const noRead = readingOff(currentBook.book_id);
  document.querySelector('.action-btn[data-action="read"]').hidden = noRead;
  document.getElementById("book-noread").hidden = !noRead;
  document.getElementById("book-title").textContent = currentBook.title;
  const chStatus = currentBook.chapters_status;
  document.getElementById("book-meta").textContent =
    `${currentBook.page_count} pages` + (currentBook.qa_indexed ? " · AI Q&A ready" : "");

  const badge = document.getElementById("chapters-badge");
  badge.className = "badge";
  if (chStatus === "done") { badge.innerHTML = `${ic("check")} done`; badge.classList.add("ok"); }
  else if (chStatus === "pending") { badge.textContent = "working…"; }
  else if (chStatus === "error") { badge.textContent = "failed"; badge.classList.add("err"); }
  else { badge.textContent = ""; }
}

// The book page's "In progress" list: this book's running work, each with its progress, Open and Cancel.
let bookJobsTimer = null;
let bookJobsShown = [];
let resumeJobType = null;  // the job tapped there or on the "ready" banner: what the menu opens with (see resumeBookJob)

function jobAction(type) {
  return type.startsWith("summary:") ? "summarize" : ["quiz", "flashcards", "case", "chapters"].includes(type) ? type : null;
}

function renderBookJobs(jobs) {
  const box = document.getElementById("book-jobs");
  bookJobsShown = jobs;
  box.hidden = !jobs.length;
  box.innerHTML = !jobs.length ? "" : `<p class="book-jobs-head">In progress</p>` + jobs.map((j, i) => `
    <div class="book-job">
      <button type="button" class="book-job-open" data-job-open="${i}"${jobAction(j.type) ? "" : " disabled"}>
        ${ic("hourglass")}<span><strong>${escapeHtml(j.type.startsWith("summary:") ? summaryLabel(j.type) : jobTypeLabel(j.type))}</strong>
        <span class="muted">${escapeHtml(j.progress || "Working…")}</span></span></button>
      ${j.can_cancel ? `<button type="button" class="mini-btn" data-job-cancel="${i}">Cancel</button>` : ""}
    </div>`).join("");
}

async function refreshBookJobs() {
  clearTimeout(bookJobsTimer);
  const book = currentBook;
  const showing = () => currentBook === book && !document.getElementById("view-book").hidden
    && !document.getElementById("view-book").classList.contains("tool-open");
  if (!book || !showing()) return;
  let jobs;
  try {
    ({ jobs } = await api(`/api/jobs?book_id=${encodeURIComponent(book.book_id)}`));
  } catch (_) {
    if (showing() && bookJobsShown.length) bookJobsTimer = setTimeout(refreshBookJobs, 8000);
    return;
  }
  if (!showing()) return;
  clearTimeout(bookJobsTimer);
  const running = jobs.filter((j) => j.status === "running");
  const ended = bookJobsShown.filter((j) => !running.some((r) => r.type === j.type));
  renderBookJobs(running);
  if (running.length) bookJobsTimer = setTimeout(refreshBookJobs, 3000);
  if (!ended.length) return;
  checkBackgroundJobs();  // finished while this list showed it: announce it now
  if (ended.some((j) => j.type === "chapters" || j.type === "index")) {
    const fresh = await api(`/api/books/${book.book_id}`).catch(() => null);
    if (fresh && showing()) { Object.assign(book, fresh); renderBookHeader(); }
  }
}

document.getElementById("book-jobs").addEventListener("click", async (e) => {
  const open = e.target.closest("[data-job-open]");
  const cancel = e.target.closest("[data-job-cancel]");
  const j = bookJobsShown[(open || cancel || { dataset: {} }).dataset[open ? "jobOpen" : "jobCancel"]];
  if (!j) return;
  if (open) {
    resumeJobType = j.type;
    document.querySelector(`.action-btn[data-action="${jobAction(j.type)}"]`).click();
  } else {
    await cancelJob(j.book_id, j.type, cancel);
    refreshBookJobs();
  }
});

let panelSeq = 0;  // bumped whenever the book panel or the open book changes

// A book tool (summaries, quiz, flashcards, cases...) takes the whole
// screen: the other tools are hidden and Back returns to them.
let bookToolLabel = "";

function panel(html) {
  panelSeq++;
  const p = document.getElementById("book-panel");
  const view = document.getElementById("view-book");
  const opening = !view.classList.contains("tool-open");
  p.hidden = false;
  p.innerHTML = html;
  view.classList.add("tool-open");
  const tool = document.getElementById("book-tool");
  tool.hidden = !bookToolLabel;
  tool.innerHTML = bookToolLabel;
  if (opening) { window.scrollTo({ top: 0 }); updateBackButton(); }
  return p;
}

function closeBookTool() {
  panelSeq++;  // anything still loading into the panel lets go of it
  if (window.CaseVoice) window.CaseVoice.close();
  const p = document.getElementById("book-panel");
  p.hidden = true;
  p.innerHTML = "";
  document.getElementById("view-book").classList.remove("tool-open");
  document.getElementById("book-tool").hidden = true;
  window.scrollTo({ top: 0 });
  updateBackButton();
  refreshBookJobs();
}

document.querySelectorAll(".action-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const action = btn.dataset.action;
    const label = btn.querySelector("span:not(.icon):not(.badge)");
    bookToolLabel = `${btn.querySelector(".icon").innerHTML} ${escapeHtml(label ? label.textContent : "")}`;
    if (action === "chapters") handleChapters();
    else if (action === "read") openReader();
    else if (action === "summarize") handleSummarizeMenu();
    else if (action === "ask") askAboutCurrentBook();
    else if (action === "quiz") handleQuizMenu();
    else if (action === "flashcards") handleFlashcardsMenu();
    else if (action === "case") handleCaseMenu();
  });
});

// ---------------------------------------------------------------------
// Generic job polling
// ---------------------------------------------------------------------

// The callbacks run only while the same book and the same panel are still
// on screen: a job finishing after the user moved on (another book, a quiz
// started meanwhile) must not redraw -- or act on -- what is there now.
function pollJob(bookId, jobType, { onProgress, onDone, onError, onCancelled, screenBound = true }) {
  const myPanel = panelSeq;
  const current = () => !screenBound || (currentBook && currentBook.book_id === bookId && panelSeq === myPanel
    && !document.getElementById("view-book").hidden);
  const jobKey = `${bookId}|${jobType}`;
  watchedJobs.set(jobKey, current);
  const safely = (fn, arg) => {
    if (!fn || !current()) return;
    Promise.resolve()
      .then(() => fn(arg))
      .catch((e) => alertMsg(e.message));
  };
  let failures = 0;
  let stopped = false;
  const forget = () => {
    stopped = true;
    if (jobPolls.has(jobKey)) jobPolls.get(jobKey).delete(cancelled);
    if (watchedJobs.get(jobKey) === current) watchedJobs.delete(jobKey);
  };
  // Cancelled (here, or from the book's In progress list): stop asking at once, so the same job can be started again.
  const cancelled = () => {
    if (stopped) return;
    forget();
    safely(onCancelled);
  };
  if (!jobPolls.has(jobKey)) jobPolls.set(jobKey, new Set());
  jobPolls.get(jobKey).add(cancelled);
  const tick = async () => {
    if (stopped) return;
    let job;
    try {
      job = await api(`/api/books/${bookId}/jobs/${jobType}`);
      failures = 0;
    } catch (e) {
      // One dropped request isn't a failed job: the server keeps working.
      if (++failures < 4 && e.status !== 401 && e.status !== 404) {
        setTimeout(tick, 2500);
      } else if (!stopped) {
        safely(onError, e.message);
        forget();
      }
      return;
    }
    if (stopped) return;
    if (job.status === "cancelled") return cancelled();
    if (!current() && job.status === "running") {
      setTimeout(tick, 1500);  // keep following quietly; nothing is drawn while away
      return;
    }
    if (job.status === "running") {
      safely(onProgress, job.progress);
      setTimeout(tick, 1500);
      return;
    }
    forget();
    if (job.status === "done" || job.status === "error") {
      // Shown here, or -- when the user has moved on -- announced with a banner.
      if (current()) markJobSeen(bookId, jobType, job.finished_at);
      else checkBackgroundJobs();
    }
    if (job.status === "done") {
      safely(onDone, job.result);
    } else if (job.status === "error") {
      safely(onError, job.error || "Something went wrong.");
    } else {
      safely(onError, "No job in progress.");
    }
  };
  tick();
}

const jobPolls = new Map();  // "bookId|type" -> what to call when that job is cancelled

// Stop a running job (the server finishes the one step it is on and nothing more).
async function cancelJob(bookId, jobType, btn) {
  // "Cancel" is the dialog's own "no" button, so the question doesn't use that word.
  const paid = jobType !== "send_chapters" ? " Credits already used for the finished part aren't returned." : "";
  if (!(await confirmMsg(`Tap OK to stop this.${paid}`))) return false;
  if (btn) btn.disabled = true;
  let r;
  try {
    r = await api(`/api/books/${bookId}/jobs/${jobType}/cancel`, { method: "POST" });
  } catch (e) {
    if (btn) btn.disabled = false;
    alertMsg("Couldn't cancel: " + e.message);
    return false;
  }
  if (!r.cancelled && r.status !== "cancelled") return false;  // it finished meanwhile: its result is shown as usual
  Array.from(jobPolls.get(`${bookId}|${jobType}`) || []).forEach((stop) => stop());
  return true;
}

// Under a "working…" line: that it goes on without this screen, and Cancel.
function addJobFooter(box, jobType, hint = "You can leave this screen: it keeps going, and you'll be told when it's ready.") {
  if (!box) return;
  const bookId = currentBook.book_id;
  box.insertAdjacentHTML("beforeend", `${hint ? `<p class="muted job-bg-hint">${hint}</p>` : ""}
    <button type="button" class="btn secondary job-cancel">${ic("x")} Cancel</button>`);
  const btn = box.querySelector(".job-cancel");
  btn.addEventListener("click", () => cancelJob(bookId, jobType, btn));
}

function showCancelled(boxId) {
  const box = document.getElementById(boxId);
  if (box) box.innerHTML = `<p class="muted">Cancelled.</p>`;
}

// ---------------------------------------------------------------------
// 1. Divide into chapters
// ---------------------------------------------------------------------

async function handleChapters() {
  if (currentBook.chapters_status === "done") {
    renderChapterList();
    return;
  }
  panel(`<p class="spinner-line">${ic("hourglass")} <span id="chapters-progress">Starting…</span></p>`);
  try {
    await api(`/api/books/${currentBook.book_id}/chapters`, { method: "POST" });
  } catch (e) {
    panel(`<p class="error-text">${escapeHtml(e.message)}</p>`);
    return;
  }
  const reload = async () => {
    currentBook = await api(`/api/books/${currentBook.book_id}`);
    renderBookHeader();
  };
  addJobFooter(document.getElementById("book-panel"), "chapters");
  pollJob(currentBook.book_id, "chapters", {
    onCancelled: async () => { await reload(); closeBookTool(); },
    onProgress: (p) => {
      const el = document.getElementById("chapters-progress");
      if (el) el.textContent = p || "Working…";
    },
    onDone: async () => {
      await reload();
      renderChapterList();
    },
    onError: (msg) => {
      panel(`<p class="error-text">Couldn't divide this book: ${escapeHtml(msg)}</p>
             <button class="btn" id="retry-chapters">Try again</button>`);
      document.getElementById("retry-chapters").addEventListener("click", handleChapters);
    },
  });
}

function renderChapterList() {
  const chapters = currentBook.chapters || [];
  const items = chapters
    .map((c) => `<li>${escapeHtml(c.title)} <span class="muted">(p.${c.start_page}-${c.end_page})</span></li>`)
    .join("");
  panel(`
    <ul class="chapter-list">${items}</ul>
    <button class="btn" id="send-chapters"${readingOff(currentBook.book_id) ? " hidden" : ""}>${ic("share")} Send chapter files to chat</button>
    <p id="send-chapters-progress" class="muted"></p>
    <div id="send-chapters-cancel"></div>
    <button class="btn secondary" id="redo-chapters">Re-divide</button>
  `);
  document.getElementById("redo-chapters").addEventListener("click", () => {
    currentBook.chapters_status = "none";
    handleChapters();
  });
  document.getElementById("send-chapters").addEventListener("click", sendChapterFilesToChat);
}

// Physically splits the book into one PDF per chapter and delivers each as
// a Telegram document straight to the user's chat with the bot -- same as
// what a chat-uploaded PDF gets automatically, just triggered on demand
// from the Book Shelf mini app for a book that was uploaded/divided there.
async function sendChapterFilesToChat() {
  const btn = document.getElementById("send-chapters");
  const progressEl = document.getElementById("send-chapters-progress");
  btn.disabled = true;
  progressEl.textContent = "Splitting and sending…";
  try {
    await api(`/api/books/${currentBook.book_id}/chapters/send`, { method: "POST" });
  } catch (e) {
    progressEl.textContent = e.message;
    progressEl.classList.add("error-text");
    btn.disabled = false;
    return;
  }
  const cancelBox = document.getElementById("send-chapters-cancel");
  addJobFooter(cancelBox, "send_chapters", "");
  pollJob(currentBook.book_id, "send_chapters", {
    onCancelled: () => {
      cancelBox.innerHTML = "";
      progressEl.textContent = "Cancelled. Files already sent stay in your chat.";
      btn.disabled = false;
    },
    onDone: (result) => {
      cancelBox.innerHTML = "";
      progressEl.classList.remove("error-text");
      progressEl.textContent =
        result.sent === result.total
          ? `Sent all ${result.total} chapter file(s) to your Telegram chat.`
          : `Sent ${result.sent} of ${result.total} chapter file(s) -- the rest failed (they may be too large for Telegram).`;
      btn.disabled = false;
    },
    onError: (msg) => {
      cancelBox.innerHTML = "";
      progressEl.classList.add("error-text");
      progressEl.textContent = msg;
      btn.disabled = false;
    },
  });
}

// ---------------------------------------------------------------------
// 2. Reader (pdf.js)
// ---------------------------------------------------------------------

// zoomFactor is a multiplier applied on top of the auto-fit-to-width scale
// (1 = fit width, 1.4 = 40% zoomed in past fit-width, etc.) so zoom keeps
// working sensibly across pages/devices with different fit-width scales.
let readerState = { pdf: null, pageNum: 1, rendering: false, zoomFactor: 1, notes: [], highlights: [] };
const ZOOM_STEP = 0.2;
const ZOOM_MIN = 1;   // 100% = the whole page fitted to the screen; zooming in reflows the text (see reflowTextLayer)
const ZOOM_MAX = 3;

// Large books (1,000 pages, 100+ MB) on mobile: pdf.js by default keeps
// downloading the WHOLE file in small pieces in the background, so any
// dropped connection -- or a server restart during a deploy -- failed the
// reader with "Failed to fetch". Now it fetches only the pages being read
// (disableAutoFetch), in 1 MB pieces, and a failed open is retried.
// One PDF engine (pdf.js worker) for the whole visit: it used to be loaded
// and started again for every book, which was most of the wait on a phone.
let pdfWorker = null;
// pdf.js (320 KB) is loaded only when a book is first opened, not before the app's first screen.
let pdfJsLoading = null;
function loadPdfJs() {
  if (window.pdfjsLib) return Promise.resolve(window.pdfjsLib);
  if (!pdfJsLoading) {
    pdfJsLoading = new Promise((resolve, reject) => {
      const el = document.createElement("script");
      el.src = "vendor/pdf.min.js";
      el.onload = () => (window.pdfjsLib ? resolve(window.pdfjsLib) : reject(new Error("The book reader didn't load.")));
      el.onerror = () => { el.remove(); reject(new Error("The book reader didn't load. Check your connection and try again.")); };
      document.head.appendChild(el);
    }).catch((e) => { pdfJsLoading = null; throw e; });  // a failed load is tried again next time
  }
  return pdfJsLoading;
}
function getPdfWorker() {
  if (!pdfWorker && window.pdfjsLib) {
    pdfjsLib.GlobalWorkerOptions.workerSrc = "vendor/pdf.worker.min.js";
    pdfWorker = new pdfjsLib.PDFWorker({ name: "reader" });
  }
  return pdfWorker;
}

// A book's page opens -> its PDF starts loading in the background (only the
// few parts needed, see openPdfWithRetry), with the page it will open on,
// so "Read" shows the page almost at once.
let pdfPrefetch = null;   // {bookId, promise}

function prefetchBook(bookId, page) {
  if (pdfPrefetch && pdfPrefetch.bookId === bookId) return;
  dropPrefetch();
  const entry = { bookId, used: false };
  entry.promise = openPdfWithRetry(`/api/books/${bookId}/file`, 1).then((pdf) => {
    if (pdfPrefetch !== entry && !entry.used) { pdf.destroy(); return null; }
    pdf.getPage(Math.min(Math.max(1, page || 1), pdf.numPages)).catch(() => {});  // warm the first page too
    return pdf;
  });
  entry.promise.catch(() => {});
  pdfPrefetch = entry;
}

function dropPrefetch() {
  const old = pdfPrefetch;
  pdfPrefetch = null;
  if (old && !old.used) old.promise.then((pdf) => { if (pdf && !old.used) pdf.destroy(); }).catch(() => {});
}

// The prefetched document for this book, if there is one (null otherwise).
async function takePrefetched(bookId) {
  const entry = pdfPrefetch;
  if (!entry || entry.bookId !== bookId) return null;
  entry.used = true;
  pdfPrefetch = null;
  try {
    return await entry.promise;
  } catch (_) {
    return null;  // a failed prefetch: the reader just loads it again
  }
}

async function openPdfWithRetry(url, attempts = 3) {
  let lastErr;
  await loadPdfJs();
  for (let i = 0; i < attempts; i++) {
    try {
      const task = pdfjsLib.getDocument({
        url,
        worker: getPdfWorker(),
        httpHeaders: authHeaders(),
        disableAutoFetch: true,
        disableStream: true,
        rangeChunkSize: 1024 * 1024,
        // A crafted font in a PDF could otherwise run code (CVE-2024-4367).
        isEvalSupported: false,
      });
      return await task.promise;
    } catch (e) {
      lastErr = e;
      if (e && e.name === "InvalidPDFException") break;  // a broken file won't get better
      document.getElementById("reader-page-label").textContent = "Reconnecting…";
      await new Promise((r) => setTimeout(r, 1500 * (i + 1)));
    }
  }
  throw lastErr;
}

let readerSeq = 0;

async function openReader(targetPage) {
  if (!currentBook || readingOff(currentBook.book_id)) return;
  const seq = ++readerSeq;
  const bookId = currentBook.book_id;
  // The previous book's document is released now, not kept driving the
  // pager (and holding memory) while the new one loads.
  const old = readerState.pdf;
  readerState.pdf = null;
  readerState.pending = false;
  if (old) old.destroy();
  if (readerSource && readerSource.page !== targetPage) readerSource = null;
  document.getElementById("reader-source").hidden = true;
  showView("view-reader");
  document.getElementById("reader-page-label").textContent = "Loading…";
  document.getElementById("reader-goto-row").hidden = true;
  // Notes and highlights load alongside the PDF, not after it.
  const notesP = api(`/api/books/${bookId}/notes`).then((r) => r.notes).catch(() => []);
  const highlightsP = api(`/api/books/${bookId}/highlights`).then((r) => r.highlights || []).catch(() => []);
  try {
    const pdf = (await takePrefetched(bookId)) || (await openPdfWithRetry(`/api/books/${bookId}/file`));
    if (seq !== readerSeq) {  // another book was opened meanwhile
      pdf.destroy();
      return;
    }
    readerState.pdf = pdf;
    // targetPage (from a bookmark tap) wins; otherwise resume from the
    // book's own bookmark if one is set, otherwise page 1.
    readerState.pageNum = targetPage || currentBook.bookmark_page || 1;
    readerState.zoomFactor = 1;
    updateZoomLabel();
    document.getElementById("reader-notes-panel").hidden = true;
    // Non-fatal either way: the reader works without notes or highlights loaded.
    [readerState.notes, readerState.highlights] = await Promise.all([notesP, highlightsP]);
    readerSearchTerm = "";
    document.getElementById("reader-search-results").innerHTML = "";
    document.getElementById("reader-search-status").textContent = "";
    hideSelBar();
    readerClosePanels();
    readerApplyNight();
    if (seq !== readerSeq) return;
    renderReaderPage();
  } catch (e) {
    if (seq !== readerSeq) return;
    alertMsg("Couldn't open the reader: " + e.message);
    goBack();
  }
}

// A flip or zoom while a page is still drawing is remembered and drawn
// right after, so the page on screen always ends up matching the label,
// the bookmark button and the notes.
async function renderReaderPage() {
  if (!readerState.pdf) return;
  if (readerState.rendering) {
    readerState.pending = true;
    return;
  }
  readerState.rendering = true;
  try {
    do {
      readerState.pending = false;
      const pdf = readerState.pdf;
      if (!pdf) break;
      await _renderReaderPage(pdf, readerState.pageNum);
    } while (readerState.pending);
  } catch (e) {
    // A failed page fetch used to leave `rendering` stuck at true, so the
    // reader froze on "Loading…" with a blank page for good.
    document.getElementById("reader-page-label").innerHTML = `${ic("triangle-alert")} Couldn't load -- tap here to retry`;
  } finally {
    readerState.rendering = false;
  }
}

async function getPageWithRetry(pdf, num, attempts = 3) {
  for (let i = 0; ; i++) {
    try {
      return await pdf.getPage(num);
    } catch (e) {
      if (i >= attempts - 1) throw e;
      document.getElementById("reader-page-label").textContent = "Reconnecting…";
      await new Promise((r) => setTimeout(r, 1200 * (i + 1)));
    }
  }
}

async function _renderReaderPage(pdf, num) {
  const page = await getPageWithRetry(pdf, num);
  const canvas = document.getElementById("reader-canvas");
  const ctx = canvas.getContext("2d");
  // Fit to the screen's width, measured from the screen itself: the reader's
  // box could grow to the last page's size, and then every page after a wide
  // (or zoomed) one was drawn wider than the screen.
  const wrapWidth = document.getElementById("reader-canvas-wrap").clientWidth || window.innerWidth;
  const containerWidth = Math.min(wrapWidth, document.documentElement.clientWidth || window.innerWidth) - 16;
  const baseViewport = page.getViewport({ scale: 1 });
  let fitScale = Math.max(0.5, containerWidth / baseViewport.width);
  if (readerFullscreen) {
    // Full screen: the whole page fits the screen (width and height).
    const cs = getComputedStyle(document.documentElement);
    const inset = (name) => parseFloat(cs.getPropertyValue(name)) || 0;
    const availH = window.innerHeight - 56 - inset("--tg-safe-area-inset-top") - inset("--tg-content-safe-area-inset-top")
      - inset("--tg-safe-area-inset-bottom");
    fitScale = Math.min(fitScale, Math.max(0.2, availH / baseViewport.height));
  }
  // Zoomed in, the page reads like an e-book: its text, rewrapped to the
  // screen at the zoomed size (reflowTextLayer). The page picture itself is
  // only drawn at 100%, fitted to the screen.
  const reflow = readerState.zoomFactor > 1.001;
  const displayScale = reflow ? fitScale : fitScale * readerState.zoomFactor;
  document.getElementById("reader-page-container").classList.toggle("is-reflow", reflow);
  // This is the CSS-pixel-sized viewport: used for the canvas's ON-SCREEN
  // size and for the text layer, which is positioned in CSS pixels.
  const viewport = page.getViewport({ scale: displayScale });

  // A <canvas>'s backing-store resolution defaults to CSS pixels, capped
  // at whatever size it's drawn on screen -- on a phone with a 2x-3x pixel
  // density (nearly all of them), that means every page was rendered at
  // roughly a THIRD of the screen's real resolution, which is exactly why
  // text looked soft until zooming in forced more actual pixels to be
  // drawn. Rendering at devicePixelRatio instead (capped at 2x, so a
  // zoomed-in page on a high-DPI phone can't balloon into a huge canvas
  // and risk running out of memory) fixes that at the default zoom level
  // too, not just when zoomed in.
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const renderViewport = page.getViewport({ scale: displayScale * dpr });
  canvas.width = Math.floor(renderViewport.width);
  canvas.height = Math.floor(renderViewport.height);
  canvas.style.width = `${viewport.width}px`;
  canvas.style.height = `${viewport.height}px`;

  if (!reflow) await page.render({ canvasContext: ctx, viewport: renderViewport }).promise;
  // The page is on screen: say so now. The selectable text layer below can
  // take a moment on a dense page, and the reader used to show "Loading…"
  // until it was done.
  document.getElementById("reader-page-label").textContent = `Page ${num} / ${pdf.numPages}`;
  document.getElementById("reader-fs-label").textContent = `/ ${pdf.numPages}`;
  syncPageScrubbers(num, pdf.numPages);

  // Text layer: an invisible but selectable text overlay positioned over
  // the canvas, matching every glyph pdf.js just drew as pixels -- this is
  // what makes "select and copy text from the book" actually work, since
  // a <canvas> render on its own is just an image with no selectable text.
  const textLayerDiv = document.getElementById("reader-text-layer");
  textLayerDiv.innerHTML = "";
  textLayerDiv.classList.remove("reflow");
  textLayerDiv.style.fontSize = "";
  textLayerDiv.style.width = `${viewport.width}px`;
  textLayerDiv.style.height = `${viewport.height}px`;
  // pdf.js sizes and places every text piece by this value: without it the
  // text layer (and the highlights and search marks drawn on it) only lined
  // up with the page near 100% and drifted at any other zoom.
  textLayerDiv.style.setProperty("--scale-factor", String(viewport.scale));
  if (typeof pdfjsLib.renderTextLayer === "function") {
    try {
      const textContent = await page.getTextContent();
      await pdfjsLib.renderTextLayer({ textContentSource: textContent, container: textLayerDiv, viewport }).promise;
    } catch (_) {
      // Non-fatal -- the page still displays fine, it just won't be
      // selectable for this one page (e.g. a scanned/image-only page with
      // no extractable text at all).
    }
  }

  if (reflow && !reflowTextLayer(textLayerDiv, readerState.zoomFactor)) {
    // No text on this page (a scan or a picture): show the page itself.
    document.getElementById("reader-page-container").classList.remove("is-reflow");
    await page.render({ canvasContext: ctx, viewport: renderViewport }).promise;
    readerToast("This page is a picture, so it's shown as it is.");
  }

  showReaderSource();
  highlightSourceOnPage();
  applyReaderMarks();
  document.getElementById("reader-page-label").textContent = `Page ${num} / ${pdf.numPages}`;
  updateBookmarkButton();
  updateNotesButton();
  if (!document.getElementById("reader-notes-panel").hidden) renderNotesPanel();
}

// The page's text pieces (the same spans pdf.js laid over the page, so
// highlights, the highlighter, selection and search keep working) turned
// into ordinary wrapping text: words on a line joined by spaces, a line
// break inside a paragraph read as a space, a bigger gap as a new paragraph,
// headings kept larger. Returns false when the page has no text.
function reflowTextLayer(layer, zoom) {
  const spans = Array.from(layer.children).filter((el) => el.tagName === "SPAN");
  const geo = spans.map((sp) => { const r = sp.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, h: r.height }; });
  if (!spans.some((sp) => sp.textContent.trim())) return false;
  const heights = geo.map((g) => g.h).filter((h) => h > 0).sort((a, b) => a - b);
  const body = heights[Math.floor(heights.length / 2)] || 10;
  layer.querySelectorAll("br").forEach((br) => br.remove());
  layer.classList.add("reflow");
  layer.style.fontSize = `${Math.round(16 * zoom)}px`;
  let prev = null, prevSpan = null;
  spans.forEach((sp, i) => {
    const g = geo[i];
    const big = g.h > body * 1.35;
    if (big) {
      sp.style.setProperty("font-size", `${Math.min(1.8, g.h / body).toFixed(2)}em`, "important");
      sp.classList.add("rf-head");
    }
    if (prev && g.h > 0) {
      const sameLine = Math.abs(g.top - prev.top) < Math.max(prev.h, 1) * 0.5;
      const t0 = prevSpan.textContent, t1 = sp.textContent;
      let joint = null;
      if (sameLine) {
        if (g.left - prev.right > prev.h * 0.15 && !/\s$/.test(t0) && !/^\s/.test(t1)) joint = " ";
      } else if (g.top - prev.bottom > Math.max(prev.h, g.h) * 0.8 || big || prevSpan.classList.contains("rf-head")) {
        joint = "para";
      } else if (!/-$/.test(t0) && !/\s$/.test(t0)) {
        joint = " ";
      }
      if (joint === "para") {
        const gap = document.createElement("div");
        gap.className = "rf-p";
        layer.insertBefore(gap, sp);
      } else if (joint) {
        layer.insertBefore(document.createTextNode(joint), sp);
      }
    }
    if (g.h > 0) { prev = g; prevSpan = sp; }
  });
  layer.style.width = "";
  layer.style.height = "";
  return true;
}

let reflowHintShown = false;
function zoomChanged() {
  updateZoomLabel();
  if (readerState.zoomFactor > 1.001 && !reflowHintShown) {
    reflowHintShown = true;
    readerToast("Zoomed in: the text wraps to your screen. Pictures and tables show at 100%.");
  }
  renderReaderPage();
}

function updateZoomLabel() {
  document.getElementById("reader-zoom-label").textContent = Math.round(readerState.zoomFactor * 100) + "%";
}

function updateBookmarkButton() {
  const btn = document.getElementById("reader-bookmark");
  const isBookmarked = currentBook.bookmark_page === readerState.pageNum;
  btn.innerHTML = `${ic("bookmark", isBookmarked ? " ic-fill" : "")}<span>${isBookmarked ? "Bookmarked" : "Bookmark"}</span>`;
  btn.title = isBookmarked ? "Bookmarked: tap to remove" : "Bookmark this page";
  btn.classList.toggle("is-on", isBookmarked);
}

// ---------------------------------------------------------------------
// Reader notes -- 📝 Notes button, tied to the page currently on screen.
// Shares the exact same notes.py-backed store as the chat-side
// 🧠 Study Tools -> 📓 My Notes, so a note added here shows up there too.
// ---------------------------------------------------------------------

function notesForCurrentPage() {
  return readerState.notes.filter((n) => n.page === readerState.pageNum);
}

function updateNotesButton() {
  const btn = document.getElementById("reader-notes");
  const count = notesForCurrentPage().length;
  btn.innerHTML = `${ic("notebook-pen")}<span>Notes${count ? ` (${count})` : ""}</span>`;
}

function renderNotesPanel() {
  const list = document.getElementById("reader-notes-list");
  const pageNotes = notesForCurrentPage();
  if (!pageNotes.length) {
    list.innerHTML = `<p class="muted">No notes on this page yet.</p>`;
  } else {
    list.innerHTML = "";
    pageNotes.forEach((n) => {
      const row = document.createElement("div");
      row.className = "reader-note-row";
      const text = document.createElement("div");
      text.className = "reader-note-text";
      text.textContent = n.text;
      const del = document.createElement("button");
      del.className = "link-btn";
      del.innerHTML = ic("trash-2");
      del.setAttribute("aria-label", "Delete note");
      del.addEventListener("click", () => deleteReaderNote(n.id));
      row.appendChild(text);
      row.appendChild(del);
      list.appendChild(row);
    });
  }
  document.getElementById("reader-note-input").value = "";
}

document.getElementById("reader-notes").addEventListener("click", () => {
  const panel = document.getElementById("reader-notes-panel");
  panel.hidden = !panel.hidden;
  if (!panel.hidden) renderNotesPanel();
});

document.getElementById("reader-notes-close").addEventListener("click", () => {
  document.getElementById("reader-notes-panel").hidden = true;
});

document.getElementById("reader-note-save").addEventListener("click", async () => {
  const input = document.getElementById("reader-note-input");
  const text = input.value.trim();
  if (!text) return;
  const saveBtn = document.getElementById("reader-note-save");
  saveBtn.disabled = true;
  try {
    const note = await api(`/api/books/${currentBook.book_id}/notes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ page: readerState.pageNum, text }),
    });
    readerState.notes.push(note);
    updateNotesButton();
    renderNotesPanel();
  } catch (e) {
    alertMsg("Couldn't save that note: " + e.message);
  } finally {
    saveBtn.disabled = false;
  }
});

async function deleteReaderNote(noteId) {
  try {
    await api(`/api/books/${currentBook.book_id}/notes/${noteId}`, { method: "DELETE" });
  } catch (e) {
    alertMsg("Couldn't delete that note: " + e.message);
    return;
  }
  readerState.notes = readerState.notes.filter((n) => n.id !== noteId);
  updateNotesButton();
  renderNotesPanel();
}

// Shared by the ‹ › buttons and the swipe gesture below. Scroll is reset so
// a new page always opens at its top-left: without that, flipping while
// scrolled down lands you in the middle of the next page, and a zoomed page
// would start already scrolled away from the edge the swipe logic tests.
function flipPage(delta) {
  if (!readerState.pdf) return false;
  const target = readerState.pageNum + delta;
  if (target < 1 || target > readerState.pdf.numPages) return false;
  readerState.pageNum = target;
  readerCanvasWrap.scrollTop = 0;
  readerCanvasWrap.scrollLeft = 0;
  renderReaderPage();
  return true;
}

document.getElementById("reader-page-label").addEventListener("click", () => renderReaderPage());
document.getElementById("reader-prev").addEventListener("click", () => flipPage(-1));
document.getElementById("reader-next").addEventListener("click", () => flipPage(1));

// ---- Full screen: only the page, with a small floating bar (‹ page › exit) ----
let readerFullscreen = false;

function setReaderFullscreen(on) {
  if (on === readerFullscreen) return;
  readerFullscreen = on;
  document.body.classList.toggle("reader-fs", on);
  document.getElementById("reader-fs-bar").hidden = !on;
  readerClosePanels();
  // The app's own full screen: everything but the page goes away and the
  // page is fitted to the whole screen. The system's full screen isn't used:
  // Android puts up its own "drag from top to exit" notice over the page.
  readerLastWidth = -1;  // the page size changes: refit it
  if (on) showFsBar();
  setTimeout(() => renderReaderPage(), 60);
}

// The floating bar fades after a moment so the page has the whole screen; a
// tap on the page brings it back.
let fsBarTimer = null;
function showFsBar() {
  const bar = document.getElementById("reader-fs-bar");
  bar.classList.remove("is-faded");
  clearTimeout(fsBarTimer);
  fsBarTimer = setTimeout(() => { if (!readerHlMode) bar.classList.add("is-faded"); }, 2800);
}

document.getElementById("reader-fullscreen").addEventListener("click", () => setReaderFullscreen(true));
document.getElementById("reader-fs-exit").addEventListener("click", () => setReaderFullscreen(false));
document.getElementById("reader-fs-prev").addEventListener("click", () => document.getElementById("reader-prev").click());
document.getElementById("reader-fs-next").addEventListener("click", () => document.getElementById("reader-next").click());
document.getElementById("reader-canvas-wrap").addEventListener("click", (e) => {
  if (!readerFullscreen || readerHlMode || e.target.closest("mark[data-hl]")) return;
  const sel = window.getSelection();
  if (sel && !sel.isCollapsed) return;
  const bar = document.getElementById("reader-fs-bar");
  if (bar.classList.contains("is-faded")) showFsBar(); else bar.classList.add("is-faded");
});

// Tapping the percentage snaps back to fit the page to the screen.
document.getElementById("reader-zoom-label").addEventListener("click", () => {
  if (readerState.zoomFactor === 1) return;
  readerState.zoomFactor = 1;
  updateZoomLabel();
  renderReaderPage();
});

// Turning the phone (or resizing) refits the page.
// Only a change of width: the keyboard opening (reader search) changes the height.
let readerResizeTimer = null;
let readerLastWidth = window.innerWidth;
window.addEventListener("resize", () => {
  if (window.innerWidth === readerLastWidth) return;
  readerLastWidth = window.innerWidth;
  if (document.getElementById("view-reader").hidden || !readerState.pdf) return;
  clearTimeout(readerResizeTimer);
  readerResizeTimer = setTimeout(renderReaderPage, 250);
});

document.getElementById("reader-zoom-in").addEventListener("click", () => {
  readerState.zoomFactor = Math.min(ZOOM_MAX, +(readerState.zoomFactor + ZOOM_STEP).toFixed(2));
  zoomChanged();
});
document.getElementById("reader-zoom-out").addEventListener("click", () => {
  readerState.zoomFactor = Math.max(ZOOM_MIN, +(readerState.zoomFactor - ZOOM_STEP).toFixed(2));
  zoomChanged();
});

// ---------------------------------------------------------------------
// Pinch to zoom (two-finger touch)
// ---------------------------------------------------------------------
//
// Re-rendering the actual PDF page (page.render()) on every touchmove tick
// would be far too slow to track a finger smoothly, so during the pinch we
// just apply a cheap CSS transform: scale() to the already-rendered canvas
// for instant visual feedback, and only do the real, crisp pdf.js
// re-render once (on touchend) at the final zoom level.
let pinchState = null;

function touchDistance(touches) {
  const dx = touches[0].clientX - touches[1].clientX;
  const dy = touches[0].clientY - touches[1].clientY;
  return Math.hypot(dx, dy);
}

const readerCanvasWrap = document.getElementById("reader-canvas-wrap");

readerCanvasWrap.addEventListener(
  "touchstart",
  (e) => {
    if (e.touches.length === 2) {
      pinchState = { startDist: touchDistance(e.touches), startZoom: readerState.zoomFactor, liveZoom: null };
    }
  },
  { passive: true }
);

readerCanvasWrap.addEventListener(
  "touchmove",
  (e) => {
    if (!pinchState || e.touches.length !== 2) return;
    e.preventDefault();
    const dist = touchDistance(e.touches);
    const liveZoom = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, pinchState.startZoom * (dist / pinchState.startDist)));
    pinchState.liveZoom = liveZoom;
    // Scale the whole page container (canvas + text layer together) so the
    // selectable text overlay stays visually aligned with the image during
    // the live gesture, not just the canvas underneath it.
    document.getElementById("reader-page-container").style.transform = `scale(${liveZoom / readerState.zoomFactor})`;
  },
  { passive: false }
);

function endPinch() {
  if (!pinchState) return;
  document.getElementById("reader-page-container").style.transform = "";
  if (pinchState.liveZoom != null && pinchState.liveZoom !== readerState.zoomFactor) {
    readerState.zoomFactor = Math.max(ZOOM_MIN, +pinchState.liveZoom.toFixed(2));
    zoomChanged();
  }
  pinchState = null;
}
readerCanvasWrap.addEventListener("touchend", endPinch);
readerCanvasWrap.addEventListener("touchcancel", endPinch);

// ---------------------------------------------------------------------
// Swipe to flip pages (one-finger horizontal drag)
// ---------------------------------------------------------------------
//
// Edge-aware on purpose. #reader-canvas-wrap scrolls -- that's what makes a
// zoomed-in page pannable (see style.css) -- so a horizontal drag is only
// treated as a page flip when there is no more page left to pan toward in
// that direction. Without that check, zooming in would make a page
// impossible to pan sideways: every pan would jump to the next page.
const SWIPE_MIN_PX = 60;      // shorter than this is a tap or jitter, not a flip
const SWIPE_MAX_MS = 800;     // a slow drag is a pan or a text selection, not a flip
const SWIPE_H_RATIO = 1.5;    // must be clearly horizontal, not a diagonal scroll
const SCROLL_EDGE_SLACK = 2;  // px of rounding slack when testing "already at the edge"

let swipeState = null;

readerCanvasWrap.addEventListener(
  "touchstart",
  (e) => {
    // Anything but a single finger (i.e. the start of a pinch) cancels the
    // swipe outright, so lifting out of a pinch can't register as one.
    if (readerHlMode) {  // the highlighter has the finger: no page turning
      swipeState = null;
      return;
    }
    if (e.touches.length !== 1) {
      swipeState = null;
      return;
    }
    swipeState = {
      x: e.touches[0].clientX,
      y: e.touches[0].clientY,
      startedAt: Date.now(),
      atLeftEdge: readerCanvasWrap.scrollLeft <= SCROLL_EDGE_SLACK,
      atRightEdge:
        readerCanvasWrap.scrollLeft + readerCanvasWrap.clientWidth >=
        readerCanvasWrap.scrollWidth - SCROLL_EDGE_SLACK,
    };
  },
  { passive: true }
);

readerCanvasWrap.addEventListener(
  "touchend",
  (e) => {
    const start = swipeState;
    swipeState = null;
    // e.touches is what's STILL down: >0 means a finger remains (lifting out
    // of a pinch one finger at a time), which is not the end of a swipe.
    if (!start || e.touches.length > 0 || e.changedTouches.length !== 1) return;
    if (Date.now() - start.startedAt > SWIPE_MAX_MS) return;
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed) return;  // dragging a text selection, not flipping

    const dx = e.changedTouches[0].clientX - start.x;
    const dy = e.changedTouches[0].clientY - start.y;
    if (Math.abs(dx) < SWIPE_MIN_PX || Math.abs(dx) < Math.abs(dy) * SWIPE_H_RATIO) return;

    // Swipe left = pull the next page in from the right, as in any reader.
    if (dx < 0 && start.atRightEdge) flipPage(1);
    else if (dx > 0 && start.atLeftEdge) flipPage(-1);
  },
  { passive: true }
);

document.getElementById("reader-goto").addEventListener("click", () => {
  if (!readerState.pdf) return;
  const row = document.getElementById("reader-goto-row");
  const input = document.getElementById("reader-goto-input");
  input.max = readerState.pdf.numPages;
  input.placeholder = `Page 1-${readerState.pdf.numPages}`;
  row.hidden = false;
  input.focus();
});
document.getElementById("reader-goto-cancel").addEventListener("click", () => {
  document.getElementById("reader-goto-row").hidden = true;
});
function jumpToPage() {
  const input = document.getElementById("reader-goto-input");
  const n = parseInt(input.value, 10);
  if (readerState.pdf && n >= 1 && n <= readerState.pdf.numPages) {
    readerState.pageNum = n;
    document.getElementById("reader-goto-row").hidden = true;
    input.value = "";
    renderReaderPage();
  } else {
    alertMsg(`Enter a page between 1 and ${readerState.pdf ? readerState.pdf.numPages : "?"}.`);
  }
}
document.getElementById("reader-goto-go").addEventListener("click", jumpToPage);
document.getElementById("reader-goto-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") jumpToPage();
});

document.getElementById("reader-bookmark").addEventListener("click", async () => {
  const alreadyBookmarked = currentBook.bookmark_page === readerState.pageNum;
  const newPage = alreadyBookmarked ? null : readerState.pageNum;
  try {
    currentBook = await api(`/api/books/${currentBook.book_id}/bookmark`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ page: newPage }),
    });
  } catch (e) {
    alertMsg("Couldn't update the bookmark: " + e.message);
    return;
  }
  updateBookmarkButton();
});

// ---------------------------------------------------------------------
// 3. Summarize
// ---------------------------------------------------------------------

const MAX_PAGE_RANGE = 300;
const MAX_BOOK_SUMMARY_PAGES = 200;  // config.py has the same number: a longer book is summarized by chapter or pages

// "From page [ ] to page [ ]" -- the same two boxes for summaries and flashcards.
function pageRangeHtml(prefix) {
  const total = currentBook.page_count || "";
  return `
    <div class="page-range">
      <label>From page <input id="${prefix}-from" type="number" inputmode="numeric" min="1" ${total ? `max="${total}"` : ""} placeholder="1" /></label>
      <label>to page <input id="${prefix}-to" type="number" inputmode="numeric" min="1" ${total ? `max="${total}"` : ""} placeholder="${total || ""}" /></label>
    </div>
    <p class="muted page-range-hint">PDF page numbers, as shown in the reader${total ? ` (1–${total})` : ""}. Up to ${MAX_PAGE_RANGE} pages.</p>`;
}

// {start_page, end_page} from those boxes, or null after telling the user what's wrong.
function readPageRange(prefix) {
  const total = currentBook.page_count || Infinity;
  const from = parseInt(document.getElementById(`${prefix}-from`).value, 10);
  const toRaw = document.getElementById(`${prefix}-to`).value;
  const to = toRaw === "" ? from : parseInt(toRaw, 10);
  if (!Number.isInteger(from) || !Number.isInteger(to)) {
    alertMsg("Enter the first and last page.");
    return null;
  }
  if (from < 1 || to > total) {
    alertMsg(`Pages must be between 1 and ${total}.`);
    return null;
  }
  if (to < from) {
    alertMsg("The last page must come after the first page.");
    return null;
  }
  if (to - from + 1 > MAX_PAGE_RANGE) {
    alertMsg(`Choose at most ${MAX_PAGE_RANGE} pages at a time.`);
    return null;
  }
  return { start_page: from, end_page: to };
}

function pageRangeLabel(r) {
  return r.end_page > r.start_page ? `Pages ${r.start_page}–${r.end_page}` : `Page ${r.start_page}`;
}

function handleSummarizeMenu() {
  const chapters = currentBook.chapters || [];
  const wholeBook = (currentBook.page_count || 0) <= MAX_BOOK_SUMMARY_PAGES;
  const options = chapters
    .map((c, i) => `<option value="${i}">${escapeHtml(c.title)}</option>`)
    .join("");
  panel(`
    ${chapters.length ? `
    ${wholeBook ? `<button class="btn" id="summarize-book">Summarize whole book</button>`
      : `<p class="muted" id="summarize-book-limit">Whole-book summaries are for books of up to ${MAX_BOOK_SUMMARY_PAGES} pages. For this one, pick a chapter or pages.</p>`}
    <div style="margin-top:12px;">
      <select id="summarize-chapter-select" class="ask-select">${options}</select>
      <button class="btn secondary" id="summarize-chapter">Summarize this chapter</button>
    </div>` : `<p class="muted">${noChaptersText("summarize the whole book or a chapter")}</p>`}
    <div class="page-range-box">
      <p><strong>Or summarize specific pages:</strong></p>
      ${pageRangeHtml("sum-pages")}
      <button class="btn secondary" id="summarize-pages">Summarize these pages</button>
    </div>
    <div id="summarize-result"></div>
  `);
  if (chapters.length) {
    if (wholeBook) document.getElementById("summarize-book").addEventListener("click", () => runSummarize({ scope: "book" }));
    document.getElementById("summarize-chapter").addEventListener("click", () => {
      const idx = parseInt(document.getElementById("summarize-chapter-select").value, 10);
      runSummarize({ scope: "chapter", chapter_index: idx });
    });
  }
  document.getElementById("summarize-pages").addEventListener("click", () => {
    const range = readPageRange("sum-pages");
    if (range) runSummarize({ scope: "pages", ...range });
  });
  resumeBookJob("summary:");
}

async function runSummarize(body) {
  const jobType = body.scope === "book" ? "summary:book"
    : body.scope === "pages" ? `summary:pages:${body.start_page}-${body.end_page}`
    : `summary:chapter:${body.chapter_index}`;
  // Title for the exported PDF's cover/filename -- the book's own title for
  // a whole-book summary, "Book Title — Chapter Title" for a single chapter.
  const summaryTitle =
    body.scope === "book"
      ? currentBook.title
      : body.scope === "pages"
        ? `${currentBook.title} — ${pageRangeLabel(body)}`
        : `${currentBook.title} — ${(currentBook.chapters || [])[body.chapter_index]?.title || "Chapter"}`;

  const result = document.getElementById("summarize-result");
  result.innerHTML = `<p class="spinner-line">${ic("hourglass")} <span id="summarize-progress">Starting…</span></p>`;
  try {
    await api(`/api/books/${currentBook.book_id}/summarize`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch (e) {
    result.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }
  followSummaryJob(jobType);
}

// "Book — Chapter 3" for a summary job type (the exported PDF's title too).
function summaryLabel(jobType) {
  const parts = jobType.split(":");
  if (parts[1] === "book") return "Whole-book summary";
  if (parts[1] === "pages") return `Summary of pages ${parts[2].replace("-", "–")}`;
  const ch = (currentBook && currentBook.chapters || [])[parseInt(parts[2], 10)];
  return `Summary: ${ch ? ch.title : "chapter"}`;
}

function showSummaryResult(jobType, text) {
  const result = document.getElementById("summarize-result");
  if (!result) return;
  const parts = jobType.split(":");
  const ch = (currentBook.chapters || [])[parseInt(parts[2], 10)];
  const title = parts[1] === "book" ? currentBook.title
    : parts[1] === "pages" ? `${currentBook.title} — Pages ${parts[2].replace("-", "–")}`
    : `${currentBook.title} — ${ch ? ch.title : "Chapter"}`;
  result.innerHTML = `
    <p class="muted job-ready-label">${ic("check")} ${escapeHtml(summaryLabel(jobType))}</p>
    <div style="margin-top:10px;">${richText(text)}</div>
    <button class="btn secondary" id="summarize-export" style="margin-top:12px;">${ic("file-text")} Export as PDF</button>
  `;
  document.getElementById("summarize-export").addEventListener("click", (e) => exportSummaryAsPdf(e.target, title, text));
}

function followSummaryJob(jobType) {
  const result = document.getElementById("summarize-result");
  if (result && !document.getElementById("summarize-progress")) {
    result.innerHTML = `<p class="spinner-line">${ic("hourglass")} <span id="summarize-progress">Working…</span></p>`;
  }
  addJobFooter(result, jobType);
  pollJob(currentBook.book_id, jobType, {
    onProgress: (p) => {
      const el = document.getElementById("summarize-progress");
      if (el) el.textContent = p || "Working…";
    },
    onDone: (text) => showSummaryResult(jobType, text),
    onCancelled: () => showCancelled("summarize-result"),
    onError: (msg) => {
      const r = document.getElementById("summarize-result");
      if (r) r.innerHTML = `<p class="error-text">${escapeHtml(msg)}</p>`;
    },
  });
}

// Same reasoning as Ask AI's exportAnswerAsPdf: a browser download doesn't
// reliably land anywhere findable inside Telegram's in-app WebView, so the
// backend sends the PDF as a Telegram document to the user's own chat with
// the bot instead of streaming it back over HTTP.
async function exportSummaryAsPdf(btn, title, text) {
  const originalLabel = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = IS_WEB ? "Preparing…" : "Sending…";
  try {
    await apiExport(`/api/books/${currentBook.book_id}/summarize/export`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title, text }),
    });
    exportDone("Sent! Check your Telegram chat with this bot to download the PDF.");
  } catch (e) {
    alertMsg("Couldn't export: " + e.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = originalLabel;
  }
}

// ---------------------------------------------------------------------
// 4. Ask AI
// ---------------------------------------------------------------------

let qaHistory = [];
let qaMode = "single"; // "single" | "conversational"
let qaSessionId = null; // client-generated thread id -- every turn asked under it lands in the same history entry

// A question box that grows with what's typed (up to 40% of the screen);
// Ctrl/Cmd+Enter sends.
function autoGrowComposer(id, send) {
  const q = document.getElementById(id);
  const grow = () => { q.style.height = "auto"; q.style.height = Math.min(q.scrollHeight + 2, window.innerHeight * 0.4) + "px"; };
  q.addEventListener("input", grow);
  q.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); }
  });
}

// crypto.randomUUID() isn't guaranteed in every WebView this mini app might
// run in, so fall back to a plain timestamp+random id -- it only needs to be
// unique enough to tell two conversation threads apart, not cryptographic.
function genId() {
  if (window.crypto && typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

function handleAskMenu() {
  qaHistory = [];
  qaMode = "single";
  qaSessionId = genId();
  if (!currentBook.qa_indexed) {
    panel(`
      <p>This book isn't indexed for AI Q&A yet.</p>
      <button class="btn" id="start-index">Index this book</button>
      <p id="index-progress" class="muted"></p>
    `);
    document.getElementById("start-index").addEventListener("click", startIndexing);
    return;
  }
  renderAskUI();
}

async function startIndexing() {
  const progressEl = document.getElementById("index-progress");
  document.getElementById("start-index").disabled = true;
  try {
    await api(`/api/books/${currentBook.book_id}/index`, { method: "POST" });
  } catch (e) {
    progressEl.textContent = e.message;
    progressEl.classList.add("error-text");
    return;
  }
  pollJob(currentBook.book_id, "index", {
    onProgress: (p) => { progressEl.textContent = p || "Working…"; },
    onDone: async () => {
      currentBook = await api(`/api/books/${currentBook.book_id}`);
      renderBookHeader();
      renderAskUI();
    },
    onError: (msg) => {
      progressEl.textContent = msg;
      document.getElementById("start-index").disabled = false;
    },
  });
}

function renderAskUI() {
  panel(`
    <div class="qa-top-row">
      <button class="link-btn" id="qa-new">🆕 New chat</button>
      <button class="link-btn" id="qa-history">${ic("history")} History</button>
    </div>
    <div class="qa-mode-row">
      <button class="qa-mode-btn ${qaMode === "single" ? "selected" : ""}" data-mode="single">${ic("message-circle")} Single answers</button>
      <button class="qa-mode-btn ${qaMode === "conversational" ? "selected" : ""}" data-mode="conversational">${ic("link")} Conversational</button>
    </div>
    <p class="qa-mode-hint">${
      qaMode === "conversational"
        ? "Each answer can build on earlier ones in this chat."
        : "Every question is answered on its own, with no memory of earlier ones."
    }</p>
    <div id="qa-log" class="qa-log"></div>
    <div class="qa-input-row">
      <input id="qa-input" type="text" placeholder="Ask a question about this book…" />
      <button class="btn" id="qa-send">Ask</button>
    </div>
  `);
  renderQaLog();
  document.getElementById("qa-send").addEventListener("click", sendQuestion);
  document.getElementById("qa-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") sendQuestion();
  });
  document.getElementById("qa-new").addEventListener("click", () => {
    qaHistory = [];
    qaMode = "single";
    qaSessionId = genId();
    renderAskUI();
  });
  document.getElementById("qa-history").addEventListener("click", showQaHistoryList);
  document.querySelectorAll(".qa-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      qaMode = btn.dataset.mode;
      // Switching modes mid-conversation would mix "continuous" answers
      // with a fresh no-memory mode confusingly, so start the thread over
      // (a new history entry, not a continuation of the old one).
      qaHistory = [];
      qaSessionId = genId();
      renderAskUI();
    });
  });
}

// "🕘 History": lists past Ask AI conversations for this book (each ask
// turn is saved server-side under its session_id -- see sendQuestion()) so
// the user can reopen and continue one instead of it vanishing the moment
// they leave this panel.
async function showQaHistoryList() {
  panel(`
    <button class="link-btn" id="qa-hist-back">← Back</button>
    <div id="qa-hist-list" class="bookmarks-list"><p class="muted">Loading…</p></div>
  `);
  document.getElementById("qa-hist-back").addEventListener("click", renderAskUI);

  let sessions;
  try {
    const result = await api(`/api/books/${currentBook.book_id}/qa/sessions`);
    sessions = result.sessions || [];
  } catch (e) {
    document.getElementById("qa-hist-list").innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }

  const list = document.getElementById("qa-hist-list");
  if (!sessions.length) {
    list.innerHTML = `<p class="muted">No past conversations yet -- ask a question to start one.</p>`;
    return;
  }
  list.innerHTML = sessions
    .map(
      (s) => `
      <button class="bookmark-row" data-session-id="${s.session_id}">
        <span class="bookmark-info">
          <strong>${escapeHtml(s.preview || "(empty)")}</strong>
          <span class="muted">${s.turn_count} message${s.turn_count === 1 ? "" : "s"} · ${
            s.mode === "conversational" ? "Conversational" : "Single answers"
          } · ${new Date(s.updated_at * 1000).toLocaleString()}</span>
        </span>
        <span class="bookmark-chevron">›</span>
      </button>`
    )
    .join("");
  list.querySelectorAll(".bookmark-row").forEach((btn) => {
    btn.addEventListener("click", () => openQaSession(btn.dataset.sessionId));
  });
}

async function openQaSession(sessionId) {
  let session;
  try {
    session = await api(`/api/books/${currentBook.book_id}/qa/sessions/${sessionId}`);
  } catch (e) {
    alertMsg("Couldn't load that conversation: " + e.message);
    return;
  }
  qaSessionId = session.session_id;
  qaMode = session.mode === "conversational" ? "conversational" : "single";
  qaHistory = [];
  (session.turns || []).forEach((t) => {
    qaHistory.push({ role: "q", text: t.question });
    qaHistory.push({ role: "a", text: t.answer, sources: t.sources || [] });
  });
  renderAskUI();
}

// Turns literal "[1]", "[2]" markers Claude wrote inline into small
// superscript citation numbers, and appends a numbered source list at the
// bottom of the bubble -- exactly the footnote-style citation the mini
// app's Ask AI panel is meant to show.
// Source lines under an answer show a short preview; tapping one opens the
// book at that page with the full passage shown and highlighted.
function sourcePreview(text) {
  const t = String(text || "").replace(/\s+/g, " ").trim();
  return t.length > 100 ? t.slice(0, 100).replace(/\s\S*$/, "") + "…" : t;
}

function renderAnswerHtml(text, sources) {
  const body = richText(text);
  if (!sources || !sources.length) return body;
  const lines = sources
    .map((s) => `<span class="src-line" data-n="${s.n}"><span class="n">[${s.n}]</span><span>p.${s.page} — ${escapeHtml(sourcePreview(s.text))}</span></span>`)
    .join("");
  return `${body}<span class="qa-sources">${lines}</span>`;
}

function renderQaLog() {
  const log = document.getElementById("qa-log");
  if (!log) return;
  log.innerHTML = qaHistory
    .map((m, i) => {
      if (m.role === "q") return `<div class="qa-msg q" dir="auto">${escapeHtml(m.text)}</div>`;
      // m.sources is only set once a real answer has come back (it's absent
      // on the "…thinking…" placeholder and on an "Error: ..." bubble), so
      // it doubles as the signal that there's a finished answer to export.
      const exportBtn =
        m.sources !== undefined
          ? `<button class="qa-export-btn" data-msg-index="${i}">${ic("file-text")} Export as PDF</button>`
          : "";
      return `<div class="qa-msg a" data-msg-index="${i}">${renderAnswerHtml(m.text, m.sources)}${exportBtn}</div>`;
    })
    .join("");
  log.scrollTop = log.scrollHeight;
}

// Tapping a small citation number re-shows that excerpt. Delegated on the
// static #view-book container (rather than #qa-log, which is rebuilt from
// scratch by panel()/renderAskUI() and wouldn't keep a directly-attached
// listener) since bubbles are re-rendered wholesale on every turn.
document.getElementById("view-book").addEventListener("click", (e) => {
  const marker = e.target.closest(".cite-marker, .src-line");
  if (!marker) return;
  const bubble = marker.closest(".qa-msg");
  if (!bubble) return;
  const msg = qaHistory[parseInt(bubble.dataset.msgIndex, 10)];
  const source = msg && msg.sources && msg.sources.find((s) => String(s.n) === marker.dataset.n);
  // Opens the book at the cited page with the quoted passage shown and
  // highlighted, instead of an alert with a 150-character snippet.
  if (source) openSource(currentBook.book_id, source.page, source.text, source.n, currentBook.title);
});

// Same delegation pattern as the citation-marker handler above, for the
// per-answer "Export as PDF" button.
document.getElementById("view-book").addEventListener("click", (e) => {
  const btn = e.target.closest(".qa-export-btn");
  if (!btn) return;
  const msgIndex = parseInt(btn.dataset.msgIndex, 10);
  const answerMsg = qaHistory[msgIndex];
  const questionMsg = qaHistory[msgIndex - 1];
  if (!answerMsg || !questionMsg) return;
  exportAnswerAsPdf(btn, questionMsg.text, answerMsg.text, answerMsg.sources || []);
});

// A browser-download trick (object URL + hidden <a download>) doesn't
// reliably produce a file the user can find again inside Telegram's in-app
// WebView -- confirmed broken in practice. The backend now sends the PDF as
// a Telegram document straight to the user's own chat with the bot instead
// (every mini-app user already has one, since that's how they got here), so
// this just posts the exchange and reports whether it was sent.
async function exportAnswerAsPdf(btn, question, answer, sources) {
  const originalLabel = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = IS_WEB ? "Preparing…" : "Sending…";
  try {
    await apiExport(`/api/books/${currentBook.book_id}/ask/export`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, answer, sources }),
    });
    exportDone("Sent! Check your Telegram chat with this bot to download the PDF.");
  } catch (e) {
    alertMsg("Couldn't export: " + e.message);
  } finally {
    btn.disabled = false;
    btn.innerHTML = originalLabel;
  }
}

async function sendQuestion() {
  const input = document.getElementById("qa-input");
  const question = input.value.trim();
  if (!question) return;
  input.value = "";

  qaHistory.push({ role: "q", text: question });
  qaHistory.push({ role: "a", text: "…thinking…" });
  renderQaLog();

  const priorTurns = [];
  if (qaMode === "conversational") {
    for (let i = 0; i < qaHistory.length - 2; i += 2) {
      priorTurns.push({ question: qaHistory[i].text, answer: qaHistory[i + 1].text });
    }
  }

  try {
    const result = await api(`/api/books/${currentBook.book_id}/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      // session_id ties every turn asked in this thread to the same saved
      // conversation server-side (see library.append_qa_turn), which is
      // what "🕘 History" reopens later.
      body: JSON.stringify({ question, history: priorTurns, session_id: qaSessionId, mode: qaMode }),
    });
    qaHistory[qaHistory.length - 1] = { role: "a", text: result.answer, sources: result.sources || [] };
  } catch (e) {
    qaHistory[qaHistory.length - 1] = { role: "a", text: "Error: " + e.message };
  }
  renderQaLog();
}

// ---------------------------------------------------------------------
// 5. Quiz
// ---------------------------------------------------------------------

let quizDifficulty = "medium";
// State for the quiz CURRENTLY on screen -- needed by "🏁 End Test" to build
// a summary and save the attempt without re-fetching anything.
let currentQuizQuestions = [];
let currentQuizAnswers = [];   // parallel to currentQuizQuestions: chosen option index, or null if unanswered
let currentQuizMeta = { difficulty: "medium", chapterTitles: [] };

function handleQuizMenu() {
  const chapters = currentBook.chapters || [];
  if (!chapters.length) {
    panel(`<p>${noChaptersText("create a quiz")}</p>`);
    return;
  }
  quizDifficulty = "medium";
  const items = chapters
    .map(
      (c, i) => `
      <li>
        <label><input type="checkbox" class="quiz-chapter-cb" value="${i}" checked /> ${escapeHtml(c.title)}</label>
      </li>`
    )
    .join("");
  panel(`
    <button class="link-btn" id="quiz-history">${ic("history")} Quiz History</button>
    <p><strong>Select chapters:</strong></p>
    <div class="quiz-select-row">
      <button class="link-btn" id="quiz-select-all">${ic("square-check")} Select all</button>
      <button class="link-btn" id="quiz-select-none">⬜ Unselect all</button>
    </div>
    <ul class="chapter-list">${items}</ul>
    <p><strong>Difficulty:</strong></p>
    <div class="diff-row">
      <button class="diff-btn" data-diff="easy">Easy</button>
      <button class="diff-btn selected" data-diff="medium">Medium</button>
      <button class="diff-btn" data-diff="difficult">Difficult</button>
    </div>
    <p><strong>Number of questions (max ${MAX_QUIZ_QUESTIONS}):</strong></p>
    <input id="quiz-count" type="number" min="1" max="${MAX_QUIZ_QUESTIONS}" value="10" style="width:80px;padding:8px;" />
    <div style="margin-top:12px;">
      <button class="btn" id="quiz-generate">Generate quiz</button>
    </div>
    <div id="quiz-result"></div>
  `);

  document.querySelectorAll(".diff-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      quizDifficulty = btn.dataset.diff;
      document.querySelectorAll(".diff-btn").forEach((b) => b.classList.remove("selected"));
      btn.classList.add("selected");
    });
  });

  document.getElementById("quiz-generate").addEventListener("click", runQuizGeneration);
  document.getElementById("quiz-history").addEventListener("click", showQuizHistoryList);
  document.getElementById("quiz-select-all").addEventListener("click", () => {
    document.querySelectorAll(".quiz-chapter-cb").forEach((cb) => { cb.checked = true; });
  });
  document.getElementById("quiz-select-none").addEventListener("click", () => {
    document.querySelectorAll(".quiz-chapter-cb").forEach((cb) => { cb.checked = false; });
  });
  resumeBookJob("quiz");
}

async function runQuizGeneration() {
  const checkedBoxes = Array.from(document.querySelectorAll(".quiz-chapter-cb:checked"));
  const chapterIndices = checkedBoxes.map((cb) => parseInt(cb.value, 10));
  let numQuestions = parseInt(document.getElementById("quiz-count").value, 10) || 10;
  numQuestions = Math.max(1, Math.min(MAX_QUIZ_QUESTIONS, numQuestions));

  if (!chapterIndices.length) {
    alertMsg("Select at least one chapter.");
    return;
  }

  const chapters = currentBook.chapters || [];
  currentQuizMeta = {
    difficulty: quizDifficulty,
    chapterTitles: chapterIndices.map((i) => chapters[i] && chapters[i].title).filter(Boolean),
  };

  const result = document.getElementById("quiz-result");
  result.innerHTML = `<p class="spinner-line">${ic("hourglass")} Generating ${numQuestions} questions…</p>`;
  try {
    await api(`/api/books/${currentBook.book_id}/quiz`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chapter_indices: chapterIndices,
        difficulty: quizDifficulty,
        num_questions: numQuestions,
      }),
    });
  } catch (e) {
    result.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }
  followQuizJob();
}

function followQuizJob() {
  const result = document.getElementById("quiz-result");
  if (result && !result.querySelector(".spinner-line")) {
    result.innerHTML = `<p class="spinner-line">${ic("hourglass")} Generating your quiz…</p>`;
  }
  addJobFooter(result, "quiz");
  pollJob(currentBook.book_id, "quiz", {
    onCancelled: () => showCancelled("quiz-result"),
    onDone: (questions) => renderQuiz(questions),
    onError: (msg) => {
      const r = document.getElementById("quiz-result");
      if (r) r.innerHTML = `<p class="error-text">${escapeHtml(msg)}</p>`;
    },
  });
}

function renderQuiz(questions) {
  currentQuizQuestions = questions;
  currentQuizAnswers = new Array(questions.length).fill(null);

  const result = document.getElementById("quiz-result");
  const score = { correct: 0, answered: 0 };
  result.innerHTML = `<p class="quiz-score" id="quiz-score">Score: 0 / ${questions.length}</p>`;

  questions.forEach((q, qi) => {
    const block = document.createElement("div");
    block.className = "quiz-q";
    block.innerHTML = `<div class="q-text">${qi + 1}. ${escapeHtml(q.question)}</div>`;
    q.options.forEach((opt, oi) => {
      const optBtn = document.createElement("button");
      optBtn.className = "quiz-opt";
      optBtn.textContent = opt;
      optBtn.addEventListener("click", () => {
        if (block.dataset.answered) return;
        block.dataset.answered = "1";
        currentQuizAnswers[qi] = oi;
        score.answered += 1;
        const buttons = block.querySelectorAll(".quiz-opt");
        buttons[q.correct_index].classList.add("correct");
        if (oi !== q.correct_index) optBtn.classList.add("wrong");
        else score.correct += 1;
        if (q.explanation) {
          const exp = document.createElement("div");
          exp.className = "quiz-explain";
          exp.textContent = q.explanation;
          block.appendChild(exp);
        }
        document.getElementById("quiz-score").textContent = `Score: ${score.correct} / ${questions.length}`;
      });
      block.appendChild(optBtn);
    });
    result.appendChild(block);
  });

  const endBtn = document.createElement("button");
  endBtn.className = "btn";
  endBtn.id = "quiz-end-test";
  endBtn.innerHTML = `${ic("flag")} End Test`;
  endBtn.addEventListener("click", endQuizTest);
  result.appendChild(endBtn);
}

// "🏁 End Test": can be tapped at any point, whether every question has been
// answered or not (unanswered ones just count against the score, same as a
// real exam) -- shows a summary and saves the attempt to Quiz History.
async function endQuizTest() {
  const questions = currentQuizQuestions;
  const answers = currentQuizAnswers;
  const total = questions.length;
  let correct = 0;
  let incorrect = 0;
  let unanswered = 0;
  questions.forEach((q, qi) => {
    if (answers[qi] === null) unanswered += 1;
    else if (answers[qi] === q.correct_index) correct += 1;
    else incorrect += 1;
  });
  const percentage = total ? Math.round((1000 * correct) / total) / 10 : 0;

  const result = document.getElementById("quiz-result");
  result.innerHTML = `
    <div class="quiz-summary">
      <p class="quiz-summary-pct">${percentage}%</p>
      <p class="quiz-summary-row">${ic("circle-check")} Correct: ${correct}</p>
      <p class="quiz-summary-row">${ic("circle-x")} Incorrect: ${incorrect}</p>
      <p class="quiz-summary-row">${ic("circle-minus")} Unanswered: ${unanswered}</p>
      <p class="muted">${correct} / ${total} questions correct</p>
      <p id="quiz-save-status" class="muted">Saving to history…</p>
      <button class="btn secondary" id="quiz-retake">Back to quiz setup</button>
    </div>
  `;
  document.getElementById("quiz-retake").addEventListener("click", handleQuizMenu);

  try {
    const saved = await api(`/api/books/${currentBook.book_id}/quiz/attempts`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        questions,
        answers,
        difficulty: currentQuizMeta.difficulty,
        chapter_titles: currentQuizMeta.chapterTitles,
      }),
    });
    const statusEl = document.getElementById("quiz-save-status");
    if (statusEl) statusEl.textContent = "Saved to Quiz History.";
    const retake = document.getElementById("quiz-retake");
    if (retake && saved && saved.attempt_id) {
      const b = document.createElement("button");
      b.className = "btn secondary";
      b.innerHTML = `${ic("file-text")} Export as PDF`;
      b.addEventListener("click", () => exportPdfFrom(b, `/api/books/${currentBook.book_id}/quiz/attempts/${saved.attempt_id}/export`));
      retake.before(b);
    }
  } catch (e) {
    const statusEl = document.getElementById("quiz-save-status");
    if (statusEl) {
      statusEl.textContent = "Couldn't save this attempt to history: " + e.message;
      statusEl.classList.add("error-text");
    }
  }
}

// "🕘 Quiz History": lists past finished/ended attempts for this book.
async function showQuizHistoryList() {
  panel(`
    <button class="link-btn" id="quiz-hist-back">← Back</button>
    <div id="quiz-hist-list" class="bookmarks-list"><p class="muted">Loading…</p></div>
  `);
  document.getElementById("quiz-hist-back").addEventListener("click", handleQuizMenu);

  let attempts;
  try {
    const result = await api(`/api/books/${currentBook.book_id}/quiz/attempts`);
    attempts = result.attempts || [];
  } catch (e) {
    document.getElementById("quiz-hist-list").innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }

  const list = document.getElementById("quiz-hist-list");
  if (!attempts.length) {
    list.innerHTML = `<p class="muted">No past quiz attempts yet.</p>`;
    return;
  }
  list.innerHTML = attempts
    .map(
      (a) => `
      <button class="bookmark-row" data-attempt-id="${a.attempt_id}">
        <span class="bookmark-info">
          <strong>${a.percentage}% (${a.correct_count}/${a.total}) · ${escapeHtml(a.difficulty || "medium")}</strong>
          <span class="muted">${escapeHtml((a.chapter_titles || []).join(", ") || "All chapters")} · ${new Date(
            a.created_at * 1000
          ).toLocaleString()}</span>
        </span>
        <span class="bookmark-chevron">›</span>
      </button>`
    )
    .join("");
  list.querySelectorAll(".bookmark-row").forEach((btn) => {
    btn.addEventListener("click", () => openQuizAttempt(btn.dataset.attemptId));
  });
}

async function openQuizAttempt(attemptId) {
  let attempt;
  try {
    attempt = await api(`/api/books/${currentBook.book_id}/quiz/attempts/${attemptId}`);
  } catch (e) {
    alertMsg("Couldn't load that quiz attempt: " + e.message);
    return;
  }
  renderQuizReview(attempt);
}

// Read-only replay of a past attempt: each question shows the correct
// answer and the user's own pick (if any) already marked, no further
// interaction -- this is a review, not a retake.
function renderQuizReview(attempt) {
  panel(`
    <div class="case-top">
      <button class="link-btn" id="quiz-review-back">← Back to history</button>
      ${attempt.attempt_id ? `<button class="mini-btn" id="quiz-pdf">${ic("file-text")} Export as PDF</button>` : ""}
    </div>
    <div class="quiz-summary">
      <p class="quiz-summary-pct">${attempt.percentage}%</p>
      <p class="muted">${attempt.correct_count} / ${attempt.total} questions correct</p>
    </div>
    <div id="quiz-review-list"></div>
  `);
  document.getElementById("quiz-review-back").addEventListener("click", showQuizHistoryList);
  const quizPdf = document.getElementById("quiz-pdf");
  if (quizPdf) quizPdf.addEventListener("click", () =>
    exportPdfFrom(quizPdf, `/api/books/${currentBook.book_id}/quiz/attempts/${attempt.attempt_id}/export`));

  const list = document.getElementById("quiz-review-list");
  attempt.questions.forEach((q, qi) => {
    const chosen = attempt.answers[qi];
    const block = document.createElement("div");
    block.className = "quiz-q";
    block.innerHTML = `<div class="q-text">${qi + 1}. ${escapeHtml(q.question)}</div>`;
    q.options.forEach((opt, oi) => {
      const optBtn = document.createElement("button");
      optBtn.className = "quiz-opt";
      optBtn.disabled = true;
      optBtn.textContent = opt;
      if (oi === q.correct_index) optBtn.classList.add("correct");
      else if (oi === chosen) optBtn.classList.add("wrong");
      block.appendChild(optBtn);
    });
    if (chosen === null) {
      const skipped = document.createElement("div");
      skipped.className = "muted";
      skipped.textContent = "(left unanswered)";
      block.appendChild(skipped);
    }
    if (q.explanation) {
      const exp = document.createElement("div");
      exp.className = "quiz-explain";
      exp.textContent = q.explanation;
      block.appendChild(exp);
    }
    list.appendChild(block);
  });
}

// ---------------------------------------------------------------------
// 6. Flashcards -- shares the exact same per-book deck (flashcards.py on
// the server) as the chat-side 🧠 Study Tools -> 🗂 Flashcards flow, so
// cards generated or reviewed in either place show up in both.
// ---------------------------------------------------------------------

let flashcardDeck = null;   // last-fetched {cards, due_count, all_count, hard_count}
let flashcardQueue = [];    // current review session's card queue
let flashcardIndex = 0;
let flashcardRevealed = false;
let flashcardChapterFilter = null;  // null = every chapter; otherwise a chapter index -- scopes the due/all/hard counts and review queue below

// {chapter_index: {title, count}} across the current deck, built from
// currentBook.chapters + each card's own chapter_indices (a card generated
// from several chapters at once counts toward each of them) -- the exact
// same "which chapters actually have cards" data flashcard_flow.py's
// flashcards.chapter_breakdown() computes server-side for the chat flow.
function flashcardChapterBreakdown() {
  const chapters = currentBook.chapters || [];
  const breakdown = {};
  (flashcardDeck.cards || []).forEach((c) => {
    (c.chapter_indices || []).forEach((idx) => {
      if (!breakdown[idx]) breakdown[idx] = { title: (chapters[idx] && chapters[idx].title) || `Chapter ${idx + 1}`, count: 0 };
      breakdown[idx].count += 1;
    });
  });
  return breakdown;
}

function cardsForFilter() {
  const cards = flashcardDeck.cards || [];
  if (flashcardChapterFilter === null) return cards;
  return cards.filter((c) => (c.chapter_indices || []).includes(flashcardChapterFilter));
}

async function handleFlashcardsMenu() {
  panel(`<p class="spinner-line">${ic("hourglass")} Loading…</p>`);
  try {
    flashcardDeck = await api(`/api/books/${currentBook.book_id}/flashcards`);
  } catch (e) {
    panel(`<p class="error-text">${escapeHtml(e.message)}</p>`);
    return;
  }
  renderFlashcardsMenu();
  resumeBookJob("flashcards");
}

function renderFlashcardsMenu() {
  const deck = flashcardDeck;
  const chapters = currentBook.chapters || [];
  const breakdown = flashcardChapterBreakdown();
  const breakdownEntries = Object.entries(breakdown).sort((a, b) => a[0] - b[0]);

  // Scoped to flashcardChapterFilter -- computed client-side from the
  // already-fetched cards array rather than re-hitting the server, same
  // pattern the due/all/hard split itself already uses.
  const scoped = cardsForFilter();
  const now = Date.now() / 1000;
  const dueCount = scoped.filter((c) => c.due_ts <= now).length;
  const hardCount = scoped.filter((c) => (c.ease_factor || 2.5) < 2.5).length;
  const allCount = scoped.length;

  const chapterFilterSection = breakdownEntries.length > 1
    ? `
      <p style="margin-top:12px;"><strong>Filter by chapter:</strong></p>
      <select id="flash-chapter-filter" style="width:100%;padding:8px;border-radius:8px;">
        <option value="all"${flashcardChapterFilter === null ? " selected" : ""}>All chapters (${deck.cards.length})</option>
        ${breakdownEntries
          .map(([idx, info]) => `<option value="${idx}"${flashcardChapterFilter === Number(idx) ? " selected" : ""}>${escapeHtml(info.title)} (${info.count})</option>`)
          .join("")}
      </select>
    `
    : "";

  const reviewButtons = [];
  if (dueCount) reviewButtons.push(`<button class="btn flash-mode-btn" data-mode="due">${ic("repeat")} Review due (${dueCount})</button>`);
  if (allCount) reviewButtons.push(`<button class="btn secondary flash-mode-btn" data-mode="all">${ic("library-big")} Review all (${allCount})</button>`);
  if (hardCount) reviewButtons.push(`<button class="btn secondary flash-mode-btn" data-mode="hard">${ic("circle-alert")} Review hard (${hardCount})</button>`);

  const countAndPages = `
      <div class="seg-row flash-source" role="tablist">
        ${chapters.length ? `<button class="seg-btn${flashSource === "chapters" ? " is-on" : ""}" data-flash-source="chapters">Chapters</button>` : ""}
        <button class="seg-btn${flashSource === "pages" || !chapters.length ? " is-on" : ""}" data-flash-source="pages">Pages</button>
      </div>`;
  const pagesSection = `
      <div id="flash-pages-box" ${chapters.length && flashSource !== "pages" ? "hidden" : ""}>
        ${chapters.length ? "" : `<p style="margin-top:12px;"><strong>Generate cards from pages:</strong></p>`}
        ${pageRangeHtml("flash-pages")}
      </div>`;
  const countSection = `
      <p><strong>Number of cards (max ${MAX_FLASHCARD_CARDS}):</strong></p>
      <input id="flash-count" type="number" min="1" max="${MAX_FLASHCARD_CARDS}" value="20" style="width:80px;padding:8px;" />
      <div style="margin-top:12px;">
        <button class="btn" id="flash-generate">Generate flashcards</button>
      </div>
      <div id="flash-gen-result"></div>`;
  const genSection = !chapters.length
    ? `<p style="margin-top:16px;" class="muted">${noChaptersText("generate cards from whole chapters")}</p>${pagesSection}${countSection}`
    : `
      <p style="margin-top:16px;"><strong>Generate new cards from:</strong></p>
      ${countAndPages}
      ${pagesSection}
      <div id="flash-chapters-box" ${flashSource === "pages" ? "hidden" : ""}>
      <div class="quiz-select-row">
        <button class="link-btn" id="flash-select-all">${ic("square-check")} Select all</button>
        <button class="link-btn" id="flash-select-none">⬜ Unselect all</button>
      </div>
      <ul class="chapter-list">
        ${chapters
          .map((c, i) => `<li><label><input type="checkbox" class="flash-chapter-cb" value="${i}" /> ${escapeHtml(c.title)}</label></li>`)
          .join("")}
      </ul>
      </div>
      ${countSection}
    `;

  panel(`
    <p>Cards in deck: ${deck.cards.length}</p>
    ${chapterFilterSection}
    ${reviewButtons.length
      ? `<div class="flash-review-row">${reviewButtons.join("")}</div>`
      : `<p class="muted">${deck.cards.length ? "Nothing to review in this chapter right now." : "No cards yet -- generate some below."}</p>`}
    ${deck.cards.length ? `
      <div class="flash-review-row">
        <button class="btn secondary" id="flash-pdf">${ic("file-text")} Export as PDF</button>
        <button class="btn secondary" id="flash-export">${ic("share")} Export to Anki</button>
        <button class="btn secondary" id="flash-delete">${ic("trash-2")} Delete deck</button>
      </div>` : ""}
    ${genSection}
  `);

  const chapterFilterSelect = document.getElementById("flash-chapter-filter");
  if (chapterFilterSelect) {
    chapterFilterSelect.addEventListener("change", () => {
      const val = chapterFilterSelect.value;
      flashcardChapterFilter = val === "all" ? null : Number(val);
      renderFlashcardsMenu();
    });
  }

  document.querySelectorAll(".flash-mode-btn").forEach((btn) => {
    btn.addEventListener("click", () => startFlashcardReview(btn.dataset.mode));
  });

  const exportBtn = document.getElementById("flash-export");
  if (exportBtn) exportBtn.addEventListener("click", () => exportFlashcards(exportBtn));
  const pdfBtn = document.getElementById("flash-pdf");
  if (pdfBtn) pdfBtn.addEventListener("click", () => exportPdfFrom(pdfBtn, `/api/books/${currentBook.book_id}/flashcards/export-pdf`));

  const deleteBtn = document.getElementById("flash-delete");
  if (deleteBtn) {
    deleteBtn.addEventListener("click", async () => {
      if (await confirmMsg("Delete this whole flashcard deck?")) deleteFlashcardDeck();
    });
  }

  document.getElementById("flash-generate").addEventListener("click", runFlashcardGeneration);
  document.querySelectorAll("[data-flash-source]").forEach((b) => b.addEventListener("click", () => {
    flashSource = b.dataset.flashSource;
    document.querySelectorAll("[data-flash-source]").forEach((x) => x.classList.toggle("is-on", x === b));
    document.getElementById("flash-pages-box").hidden = flashSource !== "pages";
    const chBox = document.getElementById("flash-chapters-box");
    if (chBox) chBox.hidden = flashSource === "pages";
  }));
  if (chapters.length) {
    document.getElementById("flash-select-all").addEventListener("click", () => {
      document.querySelectorAll(".flash-chapter-cb").forEach((cb) => { cb.checked = true; });
    });
    document.getElementById("flash-select-none").addEventListener("click", () => {
      document.querySelectorAll(".flash-chapter-cb").forEach((cb) => { cb.checked = false; });
    });
  }
}

// Where new cards come from: whole chapters (checkboxes) or a page range.
let flashSource = "chapters";

async function runFlashcardGeneration() {
  const usePages = flashSource === "pages" || !(currentBook.chapters || []).length;
  let source;
  if (usePages) {
    const range = readPageRange("flash-pages");
    if (!range) return;
    source = range;
  } else {
    const checkedBoxes = Array.from(document.querySelectorAll(".flash-chapter-cb:checked"));
    const chapterIndices = checkedBoxes.map((cb) => parseInt(cb.value, 10));
    if (!chapterIndices.length) {
      alertMsg("Select at least one chapter.");
      return;
    }
    source = { chapter_indices: chapterIndices };
  }
  let numCards = parseInt(document.getElementById("flash-count").value, 10) || 20;
  numCards = Math.max(1, Math.min(MAX_FLASHCARD_CARDS, numCards));

  const result = document.getElementById("flash-gen-result");
  result.innerHTML = `<p class="spinner-line">${ic("hourglass")} Generating ${numCards} flashcard(s)…</p>`;
  try {
    await api(`/api/books/${currentBook.book_id}/flashcards/generate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...source, num_cards: numCards }),
    });
  } catch (e) {
    result.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }
  followFlashcardJob();
}

function followFlashcardJob() {
  const result = document.getElementById("flash-gen-result");
  if (result && !result.querySelector(".spinner-line")) {
    result.innerHTML = `<p class="spinner-line">${ic("hourglass")} Generating flashcards…</p>`;
  }
  addJobFooter(result, "flashcards");
  pollJob(currentBook.book_id, "flashcards", {
    onCancelled: () => showCancelled("flash-gen-result"),
    onDone: (summary) => {
      flashcardDeck = summary;
      renderFlashcardsMenu();
      if (summary && summary.added_count) shelfToast(`${summary.added_count} new flashcards added`);
    },
    onError: (msg) => {
      const r = document.getElementById("flash-gen-result");
      if (r) r.innerHTML = `<p class="error-text">${escapeHtml(msg)}</p>`;
    },
  });
}

async function deleteFlashcardDeck() {
  try {
    await api(`/api/books/${currentBook.book_id}/flashcards`, { method: "DELETE" });
  } catch (e) {
    alertMsg("Couldn't delete: " + e.message);
    return;
  }
  handleFlashcardsMenu();
}

// Same "send to Telegram chat" pattern as exportSummaryAsPdf/exportAnswerAsPdf
// above -- Telegram's in-app WebView has no reliable browser-download path.
async function exportFlashcards(btn) {
  btn.disabled = true;
  try {
    await apiExport(`/api/books/${currentBook.book_id}/flashcards/export`, { method: "POST" });
    exportDone("Sent! Check your Telegram chat with this bot to download the .apkg file.");
  } catch (e) {
    alertMsg("Couldn't export: " + e.message);
  } finally {
    btn.disabled = false;
  }
}

function startFlashcardReview(mode) {
  const scoped = cardsForFilter();  // respects flashcardChapterFilter
  let queue;
  if (mode === "due") queue = scoped.filter((c) => c.due_ts <= Date.now() / 1000);
  else if (mode === "hard") queue = scoped.filter((c) => (c.ease_factor || 2.5) < 2.5).sort((a, b) => (a.ease_factor || 2.5) - (b.ease_factor || 2.5));
  else queue = scoped.slice();

  if (!queue.length) {
    alertMsg("Nothing to review in that mode right now.");
    return;
  }
  flashcardQueue = queue;
  flashcardIndex = 0;
  flashcardRevealed = false;
  renderFlashcardReview();
}

function renderFlashcardReview() {
  if (flashcardIndex >= flashcardQueue.length) {
    panel(`
      <p class="quiz-summary-pct">${ic("party-popper", " big-ic")}</p>
      <p class="quiz-summary-row">All done for now!</p>
      <button class="btn secondary" id="flash-review-back">Back to Flashcards</button>
    `);
    document.getElementById("flash-review-back").addEventListener("click", handleFlashcardsMenu);
    return;
  }

  const card = flashcardQueue[flashcardIndex];
  const progress = `${flashcardIndex + 1} / ${flashcardQueue.length}`;

  if (!flashcardRevealed) {
    panel(`
      <p class="muted">${progress}</p>
      <div class="flash-card">${escapeHtml(card.front)}</div>
      <button class="btn" id="flash-reveal">${ic("search")} Show answer</button>
    `);
    document.getElementById("flash-reveal").addEventListener("click", () => {
      flashcardRevealed = true;
      renderFlashcardReview();
    });
  } else {
    panel(`
      <p class="muted">${progress}</p>
      <div class="flash-card">${escapeHtml(card.front)}</div>
      <div class="flash-card flash-card-back">${escapeHtml(card.back)}</div>
      <div class="flash-rate-row">
        <button class="flash-rate-btn again" data-q="0">${ic("circle-x")} Again</button>
        <button class="flash-rate-btn hard" data-q="3">${ic("frown")} Hard</button>
        <button class="flash-rate-btn good" data-q="4">${ic("smile")} Good</button>
        <button class="flash-rate-btn easy" data-q="5">${ic("laugh")} Easy</button>
      </div>
    `);
    document.querySelectorAll(".flash-rate-btn").forEach((btn) => {
      btn.addEventListener("click", () => rateFlashcard(card, parseInt(btn.dataset.q, 10)));
    });
  }
}

async function rateFlashcard(card, quality) {
  try {
    await api(`/api/books/${currentBook.book_id}/flashcards/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ card_id: card.id, quality }),
    });
  } catch (e) {
    alertMsg("Couldn't record that rating: " + e.message);
    return;
  }
  flashcardIndex += 1;
  flashcardRevealed = false;
  renderFlashcardReview();
}


// ---------------------------------------------------------------------
// Drugs tab: interactions + label Q&A
// ---------------------------------------------------------------------
//
// Both tools exist in the bot's chat menu already. The point of having
// them here is that neither is really a turn-by-turn conversation: an
// interaction check is a SET of drugs you assemble and then run, which in
// chat means typing one name per message and re-reading the list from
// scrollback, and a drug Q&A is a thread against one label, which in chat
// has no visible "which drug am I asking about" state. Chips you can
// remove, and a thread with the drug pinned above it, are what those two
// shapes actually want.
//
// Neither reimplements anything: both POST to endpoints that call the same
// interaction_ai / drug_qa functions the chat flows call.

const DRUG_SUGGEST_MIN_CHARS = 2;
const DRUG_SUGGEST_DEBOUNCE_MS = 250;

let interactionDrugs = [];
let lookupDrug = null;
let lookupMono = null;      // the drug's full monograph, when it is in the drug reference
let lookupMode = "read";    // "read" the monograph or "ask" the AI
let lookupThread = [];   // [{q, a}] -- sent back as history so follow-ups keep context
let lookupTopicId = null;      // saved-topic id for this drug thread (kind "drug")
let lookupWebSites = [];       // [{id, title}] websites Drug LookUp can also search (web_sources.py)
const lookupWebOff = new Set(); // the ones this user unticked
let interactionTopicId = null; // saved-topic id of the check on screen (kind "interactions")
let drugsBusy = false;

function drugsTab(name) {
  document.querySelectorAll("#view-drugs .subtab[data-drugtab]").forEach((t) => {
    t.classList.toggle("is-active", t.dataset.drugtab === name);
  });
  document.getElementById("drugs-pane-interactions").hidden = name !== "interactions";
  document.getElementById("drugs-pane-lookup").hidden = name !== "lookup";
  document.getElementById("drugs-pane-web").hidden = name !== "web";
  if (name === "web") loadWebSites();
  window.scrollTo(0, 0);
}

// --- shared name autocomplete ----------------------------------------
// One debounced fetch per input. Suggestions are a convenience, so a
// failed or slow lookup just leaves the list closed rather than surfacing
// an error over something the user is still typing.
function wireDrugSuggest(inputId, boxId, onPick, extraQuery = "") {
  const input = document.getElementById(inputId);
  const box = document.getElementById(boxId);
  let timer = null;
  let seq = 0;

  function close() {
    // Also cancel a pending or in-flight lookup, so its late reply can't
    // reopen the list after the name was already set.
    clearTimeout(timer);
    seq++;
    box.hidden = true;
    box.innerHTML = "";
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length < DRUG_SUGGEST_MIN_CHARS) return close();
    timer = setTimeout(async () => {
      const mine = ++seq;
      let names = [];
      let hints = {};
      try {
        ({ names, hints = {} } = await api(`/api/drugs/search?q=${encodeURIComponent(q)}${extraQuery}`));
      } catch (_) {
        return close();
      }
      // A slower earlier request must not overwrite a newer one's results.
      if (mine !== seq) return;
      if (!names || !names.length) return close();
      box.innerHTML = names
        .map((n) => `<button class="suggestion" data-name="${escapeHtml(n)}">${escapeHtml(n)}${hints[n] ? `<small class="suggestion-hint">${escapeHtml(hints[n])}</small>` : ""}</button>`)
        .join("");
      box.hidden = false;
    }, DRUG_SUGGEST_DEBOUNCE_MS);
  });

  box.addEventListener("click", (e) => {
    const btn = e.target.closest(".suggestion");
    if (!btn) return;
    input.value = btn.dataset.name;
    close();
    onPick(btn.dataset.name);
  });

  return { close };
}

// A name miss comes back as 404 + suggestions; offer them instead of
// making the user guess the spelling again.
function renderNameSuggestions(container, err, onPick) {
  const suggestions = (err.detail && err.detail.suggestions) || [];
  if (!suggestions.length) {
    container.innerHTML = `<p class="muted">${escapeHtml(err.message)}</p>`;
    return;
  }
  container.innerHTML =
    `<p class="muted">${escapeHtml(err.message)} Did you mean:</p>` +
    `<div class="suggestions is-inline">` +
    suggestions.map((n) => `<button class="suggestion" data-name="${escapeHtml(n)}">${escapeHtml(n)}</button>`).join("") +
    `</div>`;
  container.querySelectorAll(".suggestion").forEach((b) => {
    b.addEventListener("click", () => onPick(b.dataset.name));
  });
}

// --- interactions -----------------------------------------------------

function renderInteractionChips() {
  const box = document.getElementById("interaction-chips");
  box.innerHTML = interactionDrugs
    .map((n, i) => `<span class="chip">${escapeHtml(n)}<button class="chip-x" data-i="${i}">×</button></span>`)
    .join("");
  document.getElementById("interaction-check").disabled = interactionDrugs.length < 1 || drugsBusy;
  document.getElementById("interaction-clear").hidden = interactionDrugs.length === 0;
}

// Each name is matched to a drug in the interaction database as it is
// added, not when the check runs: a typo is then a one-second "did you
// mean" instead of a check that fails at the end.
async function addInteractionDrug(name) {
  const clean = (name || "").trim();
  if (!clean || drugsBusy) return;
  if (interactionDrugs.some((d) => d.toLowerCase() === clean.toLowerCase())) {
    alertMsg(`${clean} is already on the list.`);
    return;
  }

  const input = document.getElementById("interaction-input");
  const result = document.getElementById("interaction-result");
  drugsBusy = true;
  renderInteractionChips();
  input.disabled = true;
  try {
    const { name: resolved } = await api("/api/drugs/resolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: clean, ix: true }),
    });
    // Guard again post-await: the database's own name may collide with a
    // chip that is already there ("Coumadin" resolving onto "Warfarin").
    if (interactionDrugs.some((d) => d.toLowerCase() === resolved.toLowerCase())) {
      alertMsg(`${resolved} is already on the list.`);
    } else {
      interactionDrugs.push(resolved);
    }
    input.value = "";
    result.hidden = true;
  } catch (e) {
    result.hidden = false;
    if (e.status === 404) {
      renderNameSuggestions(result, e, (picked) => {
        result.hidden = true;
        addInteractionDrug(picked);
      });
    } else {
      result.innerHTML = `<p class="muted">${escapeHtml(e.message)}</p>`;
    }
  } finally {
    input.disabled = false;
    drugsBusy = false;
    renderInteractionChips();
  }
}

async function checkInteractions() {
  if (interactionDrugs.length < 1 || drugsBusy) return;
  const result = document.getElementById("interaction-result");
  drugsBusy = true;
  renderInteractionChips();
  result.hidden = false;
  result.innerHTML = `<p class="muted">Checking interactions…</p>`;
  const myCheck = genId();
  try {
    const { answer, result: ixResult, drugs } = await api("/api/drugs/interactions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ names: interactionDrugs, topic_id: (interactionTopicId = myCheck) }),
    });
    // Another saved check was opened (or the list cleared) meanwhile.
    if (interactionTopicId !== myCheck) return;
    // The server answers with the database's own name for each drug; show
    // that back so it is clear which products were actually checked.
    if (Array.isArray(drugs) && drugs.length) {
      interactionDrugs = drugs;
      renderInteractionChips();
    }
    renderInteractionResult(interactionDrugs, answer, ixResult);
  } catch (e) {
    if (interactionTopicId !== myCheck) return;  // the screen has moved on to another check
    if (e.status === 404) {
      // Every chip was confirmed when it was added, so reaching here means
      // a saved check names a drug the database no longer holds. Drop the
      // one that failed and let them re-add it, rather than guessing a fix.
      const failed = interactionDrugs.find((d) => e.message.includes(d));
      renderNameSuggestions(result, e, (name) => {
        if (failed) interactionDrugs = interactionDrugs.filter((d) => d !== failed);
        result.hidden = true;
        addInteractionDrug(name);
      });
    } else {
      result.innerHTML = `<p class="muted">${escapeHtml(e.message)}</p>`;
    }
  } finally {
    drugsBusy = false;
    renderInteractionChips();
  }
}

// One card per interaction, most severe first, with a colour badge; the
// label's own sentence (when one was matched) folds out under it.
const IX_SEVERITY_ORDER = ["contraindicated", "major", "moderate", "minor", "possible"];

function interactionCardsHtml(r) {
  const L = r.labels || {};
  const counts = {};
  (r.interactions || []).forEach((e) => { counts[e.severity] = (counts[e.severity] || 0) + 1; });
  const summary = IX_SEVERITY_ORDER.filter((s) => counts[s])
    .map((s) => `<span class="ix-badge ix-${s}">${counts[s]} ${escapeHtml(L[s] || s)}</span>`).join("");
  const field = (key, text) => text
    ? `<div class="ix-field"><span class="ix-field-name">${escapeHtml(L[key] || key)}</span><span dir="auto">${escapeHtml(text)}</span></div>`
    : "";
  const cards = (r.interactions || []).map((e) => {
    const quotes = (e.quotes || []).map((q) =>
      `<blockquote dir="auto">“${escapeHtml(q.text)}”<cite>${escapeHtml(q.source)}</cite></blockquote>`).join("");
    return `
      <div class="ix-card ix-card-${e.severity}">
        <div class="ix-card-head">
          <span class="ix-badge ix-${e.severity}">${escapeHtml(L[e.severity] || e.severity)}</span>
          <strong class="ix-pair" dir="auto">${escapeHtml(e.drugs.join(" + "))}</strong>
        </div>
        ${e.title ? `<p class="ix-title" dir="auto">${escapeHtml(e.title)}</p>` : ""}
        ${field("mechanism", e.mechanism)}
        ${field("effect", e.effect)}
        ${field("management", e.management)}
        ${quotes ? `<details class="ix-quotes"><summary>${escapeHtml(L.label_says || "Label says")}</summary>${quotes}</details>` : ""}
        ${(e.sources || []).length ? `<p class="ix-sources">${escapeHtml(L.source || "Source")}: ${escapeHtml(e.sources.join("; "))}</p>` : ""}
      </div>`;
  }).join("");
  return (
    (r.bottom_line ? `<div class="ix-bottom" dir="auto"><strong>${escapeHtml(L.bottom_line || "Bottom line")}:</strong> ${escapeHtml(r.bottom_line)}</div>` : "") +
    (summary ? `<div class="ix-summary">${summary}</div>` : "") +
    cards +
    ((r.no_interaction || []).length
      ? `<p class="ix-none"><strong>${escapeHtml(L.no_interaction || "No interaction found")}:</strong> ${escapeHtml(r.no_interaction.join(", "))}</p>`
      : "") +
    (r.note ? `<p class="muted ix-note">${escapeHtml(r.note)}</p>` : "")
  );
}

// --- the label-database checker's cards --------------------------------
// One card per drug pair, plus each drug's alcohol, food, lab-test,
// pregnancy and breastfeeding warnings. Most severe first; the severity
// pills and the type tabs above the cards filter them.
const IXC_GRADES = ["contraindicated", "major", "moderate", "minor", "none"];
let ixView = null;   // { result, off: Set of hidden grades, type }

function ixcCardHtml(c) {
  const L = c.severity_label || c.severity;
  const badge = `<span class="ix-badge ixb-${c.severity}">${escapeHtml(L)}</span>`;
  const isInfo = c.type === "Pregnancy" || c.type === "Lactation";
  const lead = isInfo && c.warning.length > 140 ? c.warning.slice(0, 140) + "…" : c.warning;
  const head =
    `<summary><div class="ixc-head">${badge}<strong class="ix-pair" dir="auto">${escapeHtml(c.heading)}</strong></div>` +
    `<div class="ixc-lead" dir="auto">${escapeHtml(lead)}</div>` +
    `<div class="ixc-meta">${escapeHtml(c.type)}${c.evidence ? " · " + escapeHtml(c.evidence) : ""}</div></summary>`;
  let body = "";
  const section = (name, html) => `<h4>${name}</h4>${html}`;
  if (c.severity === "not_found") {
    body = `<p>${escapeHtml(c.detail || "")}</p>`;
  } else if (isInfo) {
    body = section("Summary", `<p dir="auto">${escapeHtml(c.warning)}</p>`) +
      (c.info_source ? `<p class="ix-sources">${escapeHtml(c.info_source)}</p>` : "");
  } else {
    body =
      section("Evidence", `<p>${escapeHtml(c.evidence)}</p>`) +
      section("Severity", `<p>${escapeHtml(L)}</p>`) +
      section("Warning", `<p dir="auto">${escapeHtml(c.warning)}</p>`);
    if ((c.management_list || []).length) {
      body += section("Clinical management", `<ul>${c.management_list.map((m) =>
        `<li dir="auto">${escapeHtml(m.text)} <span class="ixc-src">(${escapeHtml(m.source)})</span></li>`).join("")}</ul>`);
    }
    if ((c.mechanisms || []).length) body += section("Probable mechanism", `<p>${escapeHtml(c.mechanisms.join("; "))}</p>`);
    const texts = c.source_texts || [];
    if (texts.length) {
      body += `<details class="ixc-more"><summary>Source text (${c.source_count || texts.length})</summary>${texts.map((t) =>
        `<div class="ixc-ex"><span class="ixc-src">${escapeHtml(t.source)} · ${escapeHtml(t.section)}${t.via ? " · matched via: " + escapeHtml(t.via) : ""}${t.severity ? " · " + escapeHtml(t.severity) : ""}</span><br><span dir="auto">${escapeHtml(t.text)}</span></div>`).join("")}</details>`;
    }
    const refs = c.references || [];
    if (refs.length) {
      body += `<details class="ixc-more"><summary>References (${refs.length})</summary><ul>${refs.map((r) =>
        `<li class="ixc-src">${escapeHtml(r)}</li>`).join("")}</ul></details>`;
    }
  }
  return `<details class="ixc ixc-${c.severity}">${head}<div class="ixc-body">${body}</div></details>`;
}

function ixcHtml() {
  const r = ixView.result;
  const cards = r.cards || [];
  const counts = {};
  cards.forEach((c) => { if (IXC_GRADES.includes(c.severity)) counts[c.severity] = (counts[c.severity] || 0) + 1; });
  const pills = IXC_GRADES.filter((g) => counts[g]).map((g) =>
    `<button class="ix-badge ixb-${g} ixc-pill${ixView.off.has(g) ? " is-off" : ""}" data-ix-grade="${g}">${escapeHtml((r.labels || {})[g] || g)} (${counts[g]})</button>`).join("");
  const types = ["All", ...new Set(cards.map((c) => c.type))];
  if (!types.includes(ixView.type)) ixView.type = "All";
  const tabs = types.length > 2
    ? types.map((t) => `<button class="ixc-tab${t === ixView.type ? " is-on" : ""}" data-ix-type="${escapeHtml(t)}">${escapeHtml(t)}</button>`).join("")
    : "";
  const shown = cards.filter((c) =>
    (ixView.type === "All" || c.type === ixView.type) && (!IXC_GRADES.includes(c.severity) || !ixView.off.has(c.severity)));
  return (
    (r.bottom_line ? `<div class="ix-bottom" dir="auto"><strong>Bottom line:</strong> ${escapeHtml(r.bottom_line)}</div>` : "") +
    (pills ? `<div class="ix-summary">${pills}</div>` : "") +
    (tabs ? `<div class="ixc-tabs">${tabs}</div>` : "") +
    (shown.map(ixcCardHtml).join("") || `<p class="muted">Nothing to show with these filters.</p>`) +
    (r.note ? `<p class="muted ix-note"><strong>How results are made:</strong> ${escapeHtml(r.note)}</p>` : "")
  );
}

function renderInteractionResult(drugs, answer, structured) {
  const result = document.getElementById("interaction-result");
  result.hidden = false;
  ixView = structured && Array.isArray(structured.cards) ? { result: structured, off: new Set(), type: "All" } : null;
  const body = ixView ? `<div id="ixc-body" class="ix-result">${ixcHtml()}</div>`
    : structured && Array.isArray(structured.interactions) ? interactionCardsHtml(structured) : richText(answer);
  result.innerHTML =
    `<p class="muted">${escapeHtml(drugs.join(" · "))}</p>` +
    `<div class="qa-msg a ix-result">${body}` +
    (interactionTopicId
      ? `<div class="ask-turn-tools"><button class="mini-btn" data-export-interaction="1">${ic("file-text")} Save as PDF</button></div>`
      : "") +
    `</div>`;
}

// --- saved Drugs-tab topics (same store as Ask your books, by kind) ----

async function showDrugTopics(panelId, kind, emptyText) {
  const box = document.getElementById(panelId);
  const list = box.querySelector(".topics-list");
  box.hidden = false;
  list.innerHTML = `<p class="muted">Loading…</p>`;
  let topics;
  try {
    ({ topics } = await api(`/api/ask/topics?kind=${kind}`));
  } catch (e) {
    list.innerHTML = `<p class="muted">${escapeHtml(e.message)}</p>`;
    return;
  }
  list.innerHTML = topics.length
    ? topics
        .map((t) => {
          const when = new Date(t.updated * 1000).toLocaleDateString();
          const meta = kind === "interactions" ? when : `${t.turns} answer${t.turns === 1 ? "" : "s"} · ${when}`;
          return (
            `<div class="topic-row"><button class="topic-main" data-topic="${t.topic_id}">` +
            `<span class="topic-title" dir="auto">${escapeHtml(t.title)}</span>` +
            `<span class="topic-meta">${meta}</span>` +
            `</button><button class="mini-btn" data-del-topic="${t.topic_id}" title="Delete">${ic("trash-2")}</button></div>`
          );
        })
        .join("")
    : `<p class="muted">${emptyText}</p>`;
  box.scrollIntoView({ block: "start", behavior: "smooth" });
}

function wireDrugTopicsPanel(panelId, kind, emptyText, onOpen, onDeleted) {
  const box = document.getElementById(panelId);
  box.addEventListener("click", async (e) => {
    if (e.target.closest(".topics-close")) {
      box.hidden = true;
      return;
    }
    const open = e.target.closest("button.topic-main");
    if (open) {
      try {
        const topic = await api(`/api/ask/topics/${open.dataset.topic}`);
        box.hidden = true;
        onOpen(open.dataset.topic, topic);
      } catch (err) {
        alertMsg(err.message);
      }
      return;
    }
    const del = e.target.closest("button[data-del-topic]");
    if (del) {
      try {
        await api(`/api/ask/topics/${del.dataset.delTopic}`, { method: "DELETE" });
        onDeleted(del.dataset.delTopic);
        showDrugTopics(panelId, kind, emptyText);
      } catch (err) {
        alertMsg(err.message);
      }
    }
  });
}

// --- drug lookup (Q&A against one label) ------------------------------

// The websites an answer can also draw on, and (for the admin) the
// 🌐 Websites tab where they are added. Refreshed after the admin changes one.
async function loadDrugWebsites() {
  let data;
  try {
    data = await api("/api/drugs/websites");
  } catch (_) {
    return;  // the label alone still answers
  }
  lookupWebSites = data.sites || [];
  document.querySelector('#view-drugs .subtab[data-drugtab="web"]').hidden = !data.is_admin;
  renderLookupWebsites();
}

function renderLookupWebsites() {
  document.getElementById("lookup-web").hidden = lookupWebSites.length === 0;
  document.getElementById("lookup-web-list").innerHTML = lookupWebSites
    .map(
      (w) =>
        `<label class="check-row"><input type="checkbox" data-web-id="${escapeHtml(w.id)}" ${lookupWebOff.has(w.id) ? "" : "checked"} />` +
        `<span class="web-row-icon">${ic("globe")}</span><span class="check-title">${escapeHtml(w.title)}</span></label>`
    )
    .join("");
}

function lookupWebIds() {
  return lookupWebSites.filter((w) => !lookupWebOff.has(w.id)).map((w) => w.id).slice(0, 5);
}

function renderLookupState() {
  const label = document.getElementById("lookup-current");
  const askPanel = document.getElementById("lookup-ask-panel");
  const modeBox = document.getElementById("lookup-mode");
  const monoBox = document.getElementById("lookup-mono");
  const hasMono = !!(lookupDrug && lookupMono);
  const mode = hasMono ? lookupMode : "ask";
  modeBox.hidden = !hasMono;
  modeBox.querySelectorAll("[data-lookup-mode]").forEach((b) => b.classList.toggle("is-active", b.dataset.lookupMode === mode));
  monoBox.hidden = !(hasMono && mode === "read");
  document.getElementById("lookup-thread").hidden = mode === "read";
  document.getElementById("lookup-web").classList.toggle("mono-hidden", mode === "read");
  if (lookupDrug) {
    // With a monograph its heading names the drug; the input already shows it too.
    label.hidden = hasMono;
    label.textContent = `Asking about: ${lookupDrug}`;
    askPanel.hidden = mode === "read";
  } else {
    label.hidden = true;
    askPanel.hidden = true;
  }
  renderLookupThread();
}

function renderLookupThread() {
  const box = document.getElementById("lookup-thread");
  box.innerHTML = lookupThread
    .map(
      (t, i) =>
        `<div class="qa-msg q" dir="auto">${escapeHtml(t.q)}</div>` +
        `<div class="qa-msg a" data-turn="${i}">${t.sources && t.sources.length ? askAnswerHtml(t.a, t.sources) : richText(t.a)}` +
        (t.done && lookupTopicId
          ? `<div class="ask-turn-tools"><button class="mini-btn" data-export-turn="${i}">${ic("file-text")} Save as PDF</button></div>`
          : "") +
        `</div>`
    )
    .join("");
  box.scrollTop = box.scrollHeight;
  const answered = lookupThread.some((t) => t.done);
  document.getElementById("lookup-topic-note").hidden = !answered;
  document.getElementById("lookup-topic-pdf").hidden = !(answered && lookupTopicId);
}

// ---- The full monograph ----

function monoTextHtml(text, find) {
  // Lines from the reference: "Heading:" subheadings, "- " bullets, the rest paragraphs.
  const re = find ? new RegExp(find.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi") : null;
  // Marked before escaping, so a search for "amp" can't land inside "&amp;".
  const mark = (s) => {
    if (!re) return escapeHtml(s);
    return escapeHtml(s.replace(re, (m) => `\u0001${m}\u0002`)).replace(/\u0001/g, "<mark>").replace(/\u0002/g, "</mark>");
  };
  let out = "", inList = false;
  for (const line of String(text).split("\n")) {
    if (line.startsWith("- ")) {
      if (!inList) { out += "<ul>"; inList = true; }
      out += `<li dir="auto">${mark(line.slice(2))}</li>`;
      continue;
    }
    if (inList) { out += "</ul>"; inList = false; }
    const sub = line.length < 90 && line.endsWith(":");
    out += `<p dir="auto"${sub ? ' class="mono-sub"' : ""}>${mark(line)}</p>`;
  }
  return out + (inList ? "</ul>" : "");
}

function renderMonograph() {
  const m = lookupMono;
  if (!m) return;
  const find = document.getElementById("mono-find").value.trim();
  const findLc = find.length >= 2 ? find.toLowerCase() : "";
  const meta = [["Brands", m.brands], ["Class", m.classes], ["Route", m.routes]]
    .filter(([, v]) => v)
    .map(([k, v]) => `<p class="mono-meta"><b>${k}:</b> ${escapeHtml(v)}</p>`).join("");
  document.getElementById("mono-head").innerHTML = `<h3>${escapeHtml(m.name)}</h3>${meta}`;

  const topics = [];
  let body = "", hits = 0;
  m.sections.forEach((s, i) => {
    if (findLc && !(s.title + "\n" + s.text).toLowerCase().includes(findLc)) return;
    if (findLc) hits++;
    const topic = s.topic || s.title;
    if (!topics.includes(topic)) {
      topics.push(topic);
      body += `<h4 class="mono-topic" id="mono-t-${topics.length - 1}">${escapeHtml(topic)}</h4>`;
    }
    const warn = /boxed warning|contraindications/i.test(s.title) ? " is-warning" : "";
    // Searching opens every matching section; otherwise the first (adult dosing) starts open.
    const open = findLc || i === 0 ? " open" : "";
    body += `<details class="mono-sec${warn}"${open}><summary>${escapeHtml(s.title)}</summary>` +
      `<div class="mono-text">${monoTextHtml(s.text, findLc ? find : "")}</div></details>`;
  });
  document.getElementById("mono-toc").innerHTML = topics
    .map((t, k) => `<button class="chip-btn" data-mono-topic="${k}">${escapeHtml(t)}</button>`).join("");
  document.getElementById("mono-body").innerHTML = body ||
    `<p class="muted">Nothing in this monograph mentions “${escapeHtml(find)}”. Try the Ask AI tab.</p>`;
  const count = document.getElementById("mono-count");
  count.hidden = !findLc;
  count.textContent = findLc ? `${hits} section${hits === 1 ? "" : "s"} mention “${find}”.` : "";
}

function lookupStartTopic() {
  lookupMono = null;
  lookupDrug = null;
  lookupThread = [];
  lookupTopicId = null;
  document.getElementById("lookup-drug-input").value = "";
  renderLookupState();
}

async function setLookupDrug(name) {
  const clean = (name || "").trim();
  if (!clean || drugsBusy) return;

  const input = document.getElementById("lookup-drug-input");
  const thread = document.getElementById("lookup-thread");
  drugsBusy = true;
  input.disabled = true;
  try {
    // Confirmed before the first question rather than on it, so a typo
    // costs a second here instead of a full answer round-trip.
    const { name: resolved, monograph } = await api("/api/drugs/resolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: clean }),
    });
    // A different drug means a different label, so the thread cannot carry
    // over -- its history would be answered against the wrong document.
    if (lookupDrug && resolved.toLowerCase() !== lookupDrug.toLowerCase()) {
      lookupThread = [];
      lookupTopicId = null;
    }
    lookupDrug = resolved;
    lookupMono = monograph || null;
    lookupMode = lookupMono ? "read" : "ask";
    document.getElementById("mono-find").value = "";
    renderMonograph();
    input.value = resolved;
    renderLookupState();
  } catch (e) {
    if (e.status === 404) {
      renderNameSuggestions(thread, e, (picked) => setLookupDrug(picked));
    } else {
      alertMsg(e.message);
    }
  } finally {
    input.disabled = false;
    drugsBusy = false;
  }
}

async function askLookup() {
  if (drugsBusy) return;
  const input = document.getElementById("lookup-question");
  const question = input.value.trim();
  if (!lookupDrug) return alertMsg("Pick a drug first.");
  if (!question) return;

  drugsBusy = true;
  const askBtn = document.getElementById("lookup-ask");
  askBtn.disabled = true;
  const thread = lookupThread;
  const topicId = lookupTopicId || (lookupTopicId = genId());
  const askedDrug = lookupDrug;
  const webIds = lookupWebIds();
  const turn = { q: question, a: webIds.length ? "…reading the label and searching the websites…" : "…reading the label…" };
  const history = thread.map((t) => ({ question: t.q, answer: t.a }));
  thread.push(turn);
  input.value = "";
  renderLookupThread();
  let suggestionsShown = false;

  try {
    const { answer, drug, sources, skipped } = await api("/api/drugs/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        drug: askedDrug,
        question,
        history,  // everything answered so far in this thread
        topic_id: topicId,
        web_ids: webIds,
      }),
    });
    const note = skipped && skipped.length ? `\n\n(Couldn't search: ${skipped.join(", ")}.)` : "";
    Object.assign(turn, { a: answer + note, sources: sources || [], done: true });
    if (thread === lookupThread && drug && drug !== lookupDrug) {
      lookupDrug = drug;
      renderLookupState();
    }
  } catch (e) {
    // The failed turn is dropped rather than left in the thread: it would
    // otherwise be replayed as history on the next question, teaching the
    // model that an error message is a valid answer.
    const i = thread.indexOf(turn);
    if (i >= 0) thread.splice(i, 1);
    if (e.status === 404 && thread === lookupThread) {
      const panel = document.getElementById("lookup-thread");
      renderNameSuggestions(panel, e, (name) => {
        setLookupDrug(name);
        document.getElementById("lookup-question").value = question;
      });
      suggestionsShown = true;
    } else {
      alertMsg(e.message);
    }
  } finally {
    drugsBusy = false;
    askBtn.disabled = false;
    if (!suggestionsShown) renderLookupThread();
  }
}

function wireDrugsTab() {
  document.querySelectorAll("#tabbar .tab").forEach((t) => {
    t.addEventListener("click", () => {
      showView(t.dataset.tab);
      if (t.dataset.tab === "view-shelf") setShelfTab(shelfTab);
      if (t.dataset.tab === "view-ask") loadAskLibrary();
      if (t.dataset.tab === "view-accounts") openAccounts();
      if (t.dataset.tab === "view-patients") openPatients();
      if (t.dataset.tab === "view-calc") openCalculators();
    });
  });
  document.querySelectorAll("#view-drugs .subtab[data-drugtab]").forEach((t) => {
    t.addEventListener("click", () => drugsTab(t.dataset.drugtab));
  });

  const interactionSuggest = wireDrugSuggest("interaction-input", "interaction-suggestions", addInteractionDrug, "&ix=1");
  document.getElementById("interaction-add").addEventListener("click", () => {
    interactionSuggest.close();
    addInteractionDrug(document.getElementById("interaction-input").value);
  });
  document.getElementById("interaction-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      interactionSuggest.close();
      addInteractionDrug(e.target.value);
    }
  });
  document.getElementById("interaction-chips").addEventListener("click", (e) => {
    const x = e.target.closest(".chip-x");
    if (!x) return;
    interactionDrugs.splice(Number(x.dataset.i), 1);
    renderInteractionChips();
  });
  document.getElementById("interaction-check").addEventListener("click", checkInteractions);
  document.getElementById("interaction-clear").addEventListener("click", () => {
    interactionDrugs = [];
    interactionTopicId = null;
    document.getElementById("interaction-result").hidden = true;
    renderInteractionChips();
  });

  const lookupSuggest = wireDrugSuggest("lookup-drug-input", "lookup-suggestions", setLookupDrug, "&ref=1");
  document.getElementById("lookup-drug-set").addEventListener("click", () => {
    lookupSuggest.close();
    setLookupDrug(document.getElementById("lookup-drug-input").value);
  });
  document.getElementById("lookup-drug-input").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      lookupSuggest.close();
      setLookupDrug(e.target.value);
    }
  });
  document.getElementById("lookup-ask").addEventListener("click", askLookup);
  document.getElementById("lookup-reset").addEventListener("click", lookupStartTopic);
  document.getElementById("lookup-mode").addEventListener("click", (e) => {
    const b = e.target.closest("[data-lookup-mode]");
    if (!b) return;
    lookupMode = b.dataset.lookupMode;
    renderLookupState();
    if (lookupMode === "ask") document.getElementById("lookup-question").focus();
  });
  let monoFindTimer = null;
  document.getElementById("mono-find").addEventListener("input", () => {
    clearTimeout(monoFindTimer);
    monoFindTimer = setTimeout(renderMonograph, 200);
  });
  document.getElementById("mono-expand").addEventListener("click", () => {
    const secs = [...document.querySelectorAll("#mono-body details")];
    const openAll = secs.some((d) => !d.open);
    secs.forEach((d) => { d.open = openAll; });
  });
  document.getElementById("mono-toc").addEventListener("click", (e) => {
    const b = e.target.closest("[data-mono-topic]");
    if (!b) return;
    const h = document.getElementById(`mono-t-${b.dataset.monoTopic}`);
    if (!h) return;
    let n = h.nextElementSibling;
    while (n && n.tagName === "DETAILS") { n.open = true; n = n.nextElementSibling; }
    h.scrollIntoView({ block: "start", behavior: "smooth" });
  });
  document.getElementById("lookup-topic-pdf").addEventListener("click", (e) => exportTopic(e.currentTarget, lookupTopicId));
  document.getElementById("lookup-thread").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-export-turn]");
    if (btn) return exportTopic(btn, lookupTopicId, parseInt(btn.dataset.exportTurn, 10));
    // a [n] marker or source line: the website page it came from
    const cite = e.target.closest(".cite-marker, .src-line");
    const msg = cite && cite.closest(".qa-msg");
    const t = msg && lookupThread[parseInt(msg.dataset.turn, 10)];
    const src = t && t.sources && t.sources.find((x) => String(x.n) === cite.dataset.n);
    if (src && src.url) openExternal(src.url);
  });
  document.getElementById("lookup-web-list").addEventListener("change", (e) => {
    const box = e.target.closest("input[data-web-id]");
    if (!box) return;
    if (box.checked) lookupWebOff.delete(box.dataset.webId);
    else lookupWebOff.add(box.dataset.webId);
  });
  loadDrugWebsites();
  const lookupEmpty = "No saved drug questions yet. Every answer here is saved automatically.";
  document.getElementById("lookup-history").addEventListener("click", () =>
    showDrugTopics("lookup-topics", "drug", lookupEmpty)
  );
  wireDrugTopicsPanel(
    "lookup-topics", "drug", lookupEmpty,
    (topicId, topic) => {
      lookupTopicId = topicId;
      lookupDrug = (topic.books && topic.books[0] && topic.books[0].title) || null;
      lookupMono = null;  // a saved conversation opens on its questions
      lookupThread = (topic.turns || []).map((t) => ({ q: t.q, a: t.a, sources: t.sources || [], done: true }));
      document.getElementById("lookup-drug-input").value = lookupDrug || "";
      renderLookupState();
      document.getElementById("lookup-thread").scrollIntoView({ block: "start", behavior: "smooth" });
    },
    (deleted) => { if (lookupTopicId === deleted) lookupStartTopic(); }
  );

  document.getElementById("interaction-result").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-export-interaction]");
    if (btn) return exportTopic(btn, interactionTopicId);
    const grade = e.target.closest("[data-ix-grade]");
    const type = e.target.closest("[data-ix-type]");
    if (!ixView || (!grade && !type)) return;
    if (grade) {
      const g = grade.dataset.ixGrade;
      if (ixView.off.has(g)) ixView.off.delete(g); else ixView.off.add(g);
    } else {
      ixView.type = type.dataset.ixType;
    }
    document.getElementById("ixc-body").innerHTML = ixcHtml();
  });
  const interactionEmpty = "No saved interaction checks yet. Every check is saved automatically.";
  document.getElementById("interaction-history").addEventListener("click", () =>
    showDrugTopics("interaction-topics", "interactions", interactionEmpty)
  );
  wireDrugTopicsPanel(
    "interaction-topics", "interactions", interactionEmpty,
    (topicId, topic) => {
      const turn = (topic.turns || [])[0];
      if (!turn) return;
      interactionTopicId = topicId;
      interactionDrugs = (topic.books || []).map((b) => b.title);
      renderInteractionChips();
      renderInteractionResult(interactionDrugs, turn.a, turn.data);
      document.getElementById("interaction-result").scrollIntoView({ block: "start", behavior: "smooth" });
    },
    (deleted) => {
      if (interactionTopicId === deleted) {
        interactionTopicId = null;
        document.getElementById("interaction-result").hidden = true;
      }
    }
  );

  renderInteractionChips();
  renderLookupState();
}


// ---------------------------------------------------------------------
// Ask tab: one question across several books + specialty libraries
// ---------------------------------------------------------------------
//
// A book's own "Ask questions using AI" panel answers from that one book.
// This tab is the other shape of the same need: tick any mix of your own
// indexed books and the admin-provided books of a specialty (Psychiatry,
// Cardiology, ...), and ask once across all of them. The ticks survive
// switching specialty, so books from two specialties plus your own shelf
// can be combined in one question.
//
// Shared books are answer sources only: they are never opened or
// downloaded, a citation shows the quoted passage (readingOff above).

let askLib = null;            // last /api/ask/library response
let askSelected = new Set();  // ticked book ids (own and shared)
let askSpecialty = null;      // name of the specialty being shown
let askThread = [];           // [{q, a, sources}] -- sent back as history
let askTopicId = null;        // server-side id of the saved topic these turns belong to
let askBusy = false;
let askPollTimer = null;
let askIndexingOwn = new Set();  // own books whose index job this tab started

// The books that can be ticked now: indexed, and not a specialty book this user has no plan for.
function askUsableBooks() {
  if (!askLib) return [];
  const shared = askLib.specialties.flatMap((s) => s.books).filter((b) => !bookLocked(b.book_id));
  return askLib.my_books.concat(shared).filter((b) => b.qa_indexed);
}

// Ask opens ready to use: the user's specialty library (their only indexed book without one) is chosen for them once
// per visit; whatever they tick or clear after that stays.
let askPreselected = false;
function askPreselect() {
  if (askPreselected || !askLib || !me || askSelected.size || askThread.length) return;
  askPreselected = true;
  const mine = askLib.my_books.filter((b) => b.qa_indexed);
  const spec = !libraryLocked() && me.specialty && askLib.specialties.find((s) => s.name === me.specialty);
  const ready = spec ? spec.books.filter((b) => b.qa_indexed) : [];
  const many = me.is_admin || !!(me.plan && me.plan.features && me.plan.features.multi_book);  // Basic asks one book at a time
  if (ready.length) ready.slice(0, many ? askLib.max_books : 1).forEach((b) => askSelected.add(b.book_id));
  else if (mine.length === 1) askSelected.add(mine[0].book_id);
  else if (!mine.length && sampleBook()) askSelected.add(sampleBook().book_id);
}

const ASK_EXAMPLES = {
  "Psychiatry": ["First-line treatment for bipolar depression?", "How is lithium monitored?", "Criteria for major depressive disorder?"],
  "Internal Medicine": ["How is DKA managed in the first hours?", "Causes of hyponatremia and the approach to it?", "When is anticoagulation started in atrial fibrillation?"],
  "Cardiology": ["Initial treatment of acute heart failure?", "When is anticoagulation started in atrial fibrillation?", "ECG signs of pericarditis?"],
  "Pediatrics": ["How is dehydration graded in a child?", "Treatment of croup by severity?", "Red flags in a febrile infant?"],
  "Surgery": ["Signs and workup of acute appendicitis?", "Management of small bowel obstruction?", "How is acute cholecystitis graded?"],
  "Obstetrics and Gynecology": ["Management of severe preeclampsia?", "Causes of postpartum hemorrhage and first steps?", "Workup of a suspected ectopic pregnancy?"],
  "Emergency Medicine": ["First steps in anaphylaxis?", "Initial management of septic shock?", "When is a head CT needed after minor head injury?"],
  "Neurology": ["Who can have thrombolysis for ischemic stroke?", "Treatment of status epilepticus, step by step?", "Red flags in a new headache?"],
};

// Above an empty conversation: example questions when books are chosen, or the quickest way to choose some.
function renderAskStart() {
  const box = document.getElementById("ask-start");
  document.getElementById("ask-chat").classList.toggle("is-home", !askThread.length);   // the question box in the middle
  if (!askLib || askThread.length) { box.hidden = true; return; }
  let html = "";
  if (askSelected.size) {
    const spec = libraryLocked() ? null : askLib.specialties.find((s) => ASK_EXAMPLES[s.name] && s.books.some((b) => askSelected.has(b.book_id)));
    if (spec) {
      html = `<p class="start-title">Try a question</p><div class="ask-examples">` +
        ASK_EXAMPLES[spec.name].map((q) => `<button class="ask-example" data-ask-example="${escapeHtml(q)}">${escapeHtml(q)}</button>`).join("") + `</div>`;
    } else if (sampleBook() && askSelected.has(sampleBook().book_id)) {
      html = `<p class="start-title">Try a question on the sample book</p><div class="ask-examples">` +
        sampleBook().examples.map((q) => `<button class="ask-example" data-ask-example="${escapeHtml(q)}">${escapeHtml(q)}</button>`).join("") +
        `</div><p class="muted sample-source">${escapeHtml(sampleBook().source)}</p>`;
    }
  } else if (!libraryLocked()) {
    const stocked = askLib.specialties.filter((s) => s.books.some((b) => b.qa_indexed));
    if (stocked.length && !(me && me.specialty && stocked.some((s) => s.name === me.specialty))) {
      html = `<p class="start-title">What is your specialty?</p><p class="muted">Ask opens on its books, now and next time.</p><div class="ask-examples">` +
        stocked.map((s) => `<button class="ask-example" data-ask-specialty="${escapeHtml(s.name)}">${escapeHtml(s.name)}</button>`).join("") + `</div>`;
    }
  } else if (!askLib.my_books.length) {
    html = `<p class="start-title">Cited answers from your books</p><div class="start-cards">` +
      (sampleBook()
        ? `<button class="start-card is-main" data-ask-go="sample"><span class="start-ic">${ic("book-open")}</span><span class="start-txt"><strong>Ask the sample book</strong><small>${escapeHtml(sampleBook().title)}</small></span></button>`
        : "") +
      (canUpload()
        ? `<button class="start-card${sampleBook() ? "" : " is-main"}" data-ask-go="upload"><span class="start-ic">${ic("upload")}</span><span class="start-txt"><strong>Upload a book to ask</strong><small>Your own medical PDF</small></span></button>`
        : "") +
      `<button class="start-card" data-ask-go="drug"><span class="start-ic">${ic("pill")}</span><span class="start-txt"><strong>Ask about a drug</strong><small>Answers from its official label</small></span></button>` +
      `<button class="start-card" data-ask-go="plans"><span class="start-ic">${ic("lock")}</span><span class="start-txt"><strong>Ask the specialty books</strong><small>They come with a plan</small></span></button></div>`;
  }
  box.innerHTML = html;
  box.hidden = !html;
}

document.getElementById("ask-start").addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.askExample) {
    const input = document.getElementById("ask-question");
    input.value = b.dataset.askExample;
    input.focus();
    return;
  }
  if (b.dataset.askSpecialty) {
    b.disabled = true;
    try {
      const r = await api("/api/me/specialty", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ specialty: b.dataset.askSpecialty }),
      });
      me.specialty = r.specialty;
    } catch (err) {
      b.disabled = false;
      return alertMsg(err.message);
    }
    askSpecialty = me.specialty;
    askPreselected = false;
    askPreselect();
    applyPreferredSpecialty();
    renderAskLibrary();
    return;
  }
  if (b.dataset.askGo === "plans") return showLibraryPlans();
  if (b.dataset.askGo === "sample") return askSample();
  if (b.dataset.askGo === "drug") { openTab("view-drugs"); return drugsTab("lookup"); }
  openTab("view-shelf");
  setShelfTab("mine");
  document.getElementById("btn-add-book").click();
});

function askAllBooks() {
  if (!askLib) return [];
  return askLib.my_books.concat(...askLib.specialties.map((s) => s.books));
}

async function loadAskLibrary({ quiet = false } = {}) {
  try {
    askLib = await api("/api/ask/library");
  } catch (e) {
    if (!quiet) alertMsg(e.message);
    return;
  }
  if (askLib.max_upload_mb) maxUploadMb = askLib.max_upload_mb;
  libraryAccess = askLib.library_access !== false;
  // A tick on a book that has since been removed (or lost its index) would
  // make the next question fail, so it is dropped here.
  const askable = new Set(askUsableBooks().map((b) => b.book_id));
  askSelected.forEach((id) => { if (!askable.has(id)) askSelected.delete(id); });
  const names = askLib.specialties.map((s) => s.name);
  if (!askSpecChosen && preferredSpecialty(names)) askSpecialty = preferredSpecialty(names);
  else if (!askSpecChosen && libraryLocked() && sampleBook()) askSpecialty = sampleBook().specialty;
  if (!names.includes(askSpecialty)) askSpecialty = firstStocked(askLib.specialties);
  askPreselect();
  // A background refresh must not rebuild the list under a title being typed.
  if (!(quiet && askEditingId)) renderAskLibrary();

  // Keep refreshing while anything is still being indexed, so a book
  // becomes tickable by itself the moment it is ready.
  clearTimeout(askPollTimer);
  const pending = askLib.specialties.some((s) => s.books.some((b) => b.indexing)) || askIndexingOwn.size > 0;
  if (pending && !document.getElementById("view-ask").hidden) {
    askPollTimer = setTimeout(() => loadAskLibrary({ quiet: true }), 3000);
  }
}

function askRowHtml(b, { shared, label }) {
  const shown = escapeHtml(label || b.title);
  const pages = b.page_count ? `${b.page_count} p.` : "";
  const admin = shared && askLib.is_admin;
  const del = admin ? `<button class="mini-btn" data-del="${b.book_id}" title="Remove from library">${ic("trash-2")}</button>` : "";
  const edit = admin ? `<button class="mini-btn" data-rename="${b.book_id}" title="Edit title">${ic("pencil")}</button>` : "";
  const open = readingOff(b.book_id) ? "" : `<button class="mini-btn" data-open="${b.book_id}" title="Open the book">${ic("book-open")}</button>`;
  const cover = coverButtonHtml(b.book_id, shared);
  if (shared && bookLocked(b.book_id)) {
    return (
      `<div class="check-row is-disabled is-locked">${cover}` +
      `<span class="check-title">${shown}${pages ? `<span class="check-sub">${pages}</span>` : ""}</span>` +
      `<button class="mini-btn" data-library-plans="1" title="Comes with a plan" aria-label="Comes with a plan">${ic("lock")}</button></div>`
    );
  }
  if (admin && askEditingId === b.book_id) {
    // Inline title editor (window.prompt is unreliable inside Telegram).
    return (
      `<div class="check-row">${cover}` +
      `<input class="rename-input" type="text" maxlength="200" value="${escapeHtml(b.title)}" data-rename-input="${b.book_id}" />` +
      `<button class="mini-btn" data-rename-save="${b.book_id}">Save</button>` +
      `<button class="mini-btn" data-rename-cancel="1">${ic("x")}</button></div>`
    );
  }
  if (b.qa_indexed) {
    const checked = askSelected.has(b.book_id) ? "checked" : "";
    return (
      `<label class="check-row"><input type="checkbox" data-id="${b.book_id}" ${checked} />${cover}` +
      // The page count sits under the title: beside it, it pushed the row's buttons out of the card.
      `<span class="check-title">${shown}${pages ? `<span class="check-sub">${pages}</span>` : ""}</span>${open}${edit}${del}</label>`
    );
  }
  // Not answerable yet: say why (under the title, so a long progress line
  // can't squeeze the title into a one-letter column), and offer the one
  // thing that fixes it.
  let meta, action = "";
  if (b.indexing || askIndexingOwn.has(b.book_id)) {
    meta = `<span class="check-sub">${ic("hourglass")} ${escapeHtml(b.progress || "Preparing…")}</span>`;
    if (!shared) action = `<button class="mini-btn" data-index-cancel="${b.book_id}">Cancel</button>`;
  } else if (shared) {
    meta = b.index_error
      ? `<span class="check-sub is-error">${escapeHtml(b.index_error)}</span>`
      : `<span class="check-sub">Not ready yet</span>`;
    if (admin) action = `<button class="mini-btn" data-reindex="${b.book_id}">Retry</button>`;
  } else {
    meta = "";
    action = `<button class="mini-btn" data-index="${b.book_id}">Make searchable</button>`;
  }
  return (
    `<div class="check-row is-disabled"><input type="checkbox" disabled />${cover}` +
    `<span class="check-title">${shown}${meta}</span>${action}${open}${edit}${del}</div>`
  );
}

// The dropdown shows how many books are ticked inside each specialty, so
// ticks made in one are still visible after switching to another.
function renderAskSpecialtyOptions() {
  document.getElementById("ask-specialty").innerHTML = specialtyOptionsHtml(askLib.specialties, askSpecialty, (s) => {
    const ticked = s.books.filter((b) => askSelected.has(b.book_id)).length;
    return specialtyLabel(s, ticked ? ` — ${ticked} ticked` : "");
  });
}

let askQuery = "";  // the picker's search box

// The rows of one list, with the volumes of a multi-volume book together
// under one title: its tick picks every ready volume, or tick one alone.
function askListHtml(books, { shared }) {
  const groups = new Map();
  const order = [];
  books.forEach((b) => {
    if (b.series && b.volume) {
      const key = b.series.toLowerCase();
      if (!groups.has(key)) { groups.set(key, []); order.push({ key }); }
      groups.get(key).push(b);
    } else {
      order.push({ book: b });
    }
  });
  return order
    .map((o) => {
      if (o.book) return askRowHtml(o.book, { shared });
      const vols = groups.get(o.key).slice().sort((a, b) => a.volume - b.volume);
      const ready = shared && libraryLocked() ? [] : vols.filter((b) => b.qa_indexed).map((b) => b.book_id);
      const n = vols.length;
      const sub = `${n} volume${n === 1 ? "" : "s"}` + (ready.length < n && !(shared && libraryLocked()) ? ` · ${ready.length} ready` : "");
      const head =
        `<label class="check-row vol-head${ready.length ? "" : " is-disabled"}">` +
        `<input type="checkbox" data-group="${ready.join(",")}" ${ready.length ? "" : "disabled"} />` +
        `<span class="vol-icon">${ic("layers")}</span>` +
        `<span class="check-title">${escapeHtml(vols[0].series)}<span class="check-sub">${sub}</span></span></label>`;
      const rows = vols.map((b) => askRowHtml(b, { shared, label: `Volume ${b.volume}` })).join("");
      return `<div class="vol-group">${head}<div class="vol-children">${rows}</div></div>`;
    })
    .join("");
}

// A title's tick shows all (ticked), some (a dash) or none of its volumes.
function syncAskGroupTicks(root) {
  root.querySelectorAll('input[type="checkbox"][data-group]').forEach((box) => {
    const ids = box.dataset.group ? box.dataset.group.split(",") : [];
    const on = ids.filter((id) => askSelected.has(id)).length;
    box.checked = ids.length > 0 && on === ids.length;
    box.indeterminate = on > 0 && on < ids.length;
  });
}

function renderAskLibrary() {
  if (!askLib) return;
  const select = document.getElementById("ask-specialty");
  const sharedBox = document.getElementById("ask-shared-books");
  const mineBox = document.getElementById("ask-my-books");

  const words = bookQueryWords(askQuery);
  if (askLib.specialties.length) {
    select.hidden = false;
    select.disabled = words.length > 0;
    renderAskSpecialtyOptions();
    if (words.length) {
      // A search looks through every specialty, not just the one picked.
      const seen = new Set();
      const hits = askLib.specialties.flatMap((s) => s.books).filter((b) => {
        if (seen.has(b.book_id) || !(titleMatches(b.title, words) || (b.series && titleMatches(b.series, words)))) return false;
        seen.add(b.book_id);
        return true;
      });
      sharedBox.innerHTML = hits.length
        ? askListHtml(hits, { shared: true })
        : `<p class="muted">No specialty book matches “${escapeHtml(askQuery)}”.</p>`;
    } else {
      const spec = askLib.specialties.find((s) => s.name === askSpecialty);
      sharedBox.innerHTML = spec && spec.books.length
        ? askListHtml(spec.books, { shared: true })
        : comingSoonHtml(askSpecialty || "");
    }
  } else {
    select.hidden = true;
    sharedBox.innerHTML = `<p class="muted">No specialty libraries yet.</p>`;
  }

  const mine = askLib.my_books.filter((b) => titleMatches(b.title, words) || (b.series && titleMatches(b.series, words)));
  mineBox.innerHTML = mine.length
    ? askListHtml(mine, { shared: false })
    : askLib.my_books.length
      ? `<p class="muted">None of your books matches “${escapeHtml(askQuery)}”.</p>`
      : `<p class="muted">No books on your shelf yet. Tap <strong>Add books</strong> above.</p>`;
  loadCoverThumbs(document.getElementById("view-ask"));
  syncAskGroupTicks(document.getElementById("view-ask"));

  const admin = document.getElementById("ask-admin");
  admin.hidden = askPickTab !== "spec" || !askLib.is_admin;
  if (askLib.is_admin) renderRecommended();
  if (askLib.is_admin) {
    document.getElementById("ask-admin-target").textContent = askSpecialty
      ? `Books you add go into: ${askSpecialty}`
      : "Add a specialty first, then add books to it.";
    ["ask-admin-upload", "ask-admin-publish", "ask-admin-del-spec"].forEach((id) => {
      document.getElementById(id).disabled = !askSpecialty;
    });
  }
  renderAskSelection();
}

function renderAskSpecActions() {
  const spec = askLib && askLib.specialties.find((x) => x.name === askSpecialty);
  const ready = spec && !libraryLocked() ? spec.books.filter((b) => b.qa_indexed) : [];
  const btn = document.getElementById("ask-tick-all");
  btn.hidden = ready.length === 0 || bookQueryWords(askQuery).length > 0;  // ticks one specialty: not while searching
  btn.innerHTML = ready.length && ready.every((b) => askSelected.has(b.book_id)) ? `${ic("square")} Untick all` : `${ic("square-check")} Tick all`;
  document.getElementById("ask-suggest").hidden = !askLib;
}

function renderAskSelection() {
  renderAskSpecActions();
  renderAskStart();
  document.getElementById("ask-spec-lock").hidden = !libraryLocked();
  const n = askSelected.size;
  // What the answers come from: a count on each of the two libraries, and every chosen book by name with an ✕.
  const nSpec = Array.from(askSelected).filter(isSharedId).length;
  document.querySelectorAll("#view-ask [data-ask-from], #view-ask [data-asktab]").forEach((b) => {
    const k = (b.dataset.askFrom || b.dataset.asktab) === "spec" ? nSpec : n - nSpec;
    const badge = b.querySelector(".pick-n");
    if (!badge) return;
    badge.textContent = k;
    badge.hidden = !k;
    b.classList.toggle("has-picks", k > 0);
  });
  const chosen = askAllBooks().filter((b, i, all) => askSelected.has(b.book_id) && all.findIndex((x) => x.book_id === b.book_id) === i);
  const SHOWN = 4;
  document.getElementById("ask-res-list").innerHTML = chosen.length
    ? chosen.slice(0, chosen.length > SHOWN + 1 ? SHOWN : SHOWN + 1).map((b) =>
        `<span class="res-chip"><span dir="auto">${escapeHtml(b.title)}</span><button type="button" data-unpick="${b.book_id}" aria-label="Remove ${escapeHtml(b.title)}">${ic("x")}</button></span>`).join("") +
      (chosen.length > SHOWN + 1 ? `<button type="button" class="res-more" data-ask-from="${nSpec ? "spec" : "mine"}">+${chosen.length - SHOWN} more</button>` : "")
    : `<span class="res-none">No books chosen yet</span>`;
  if (n) askHint(false);
  document.getElementById("ask-send").disabled = askBusy;
  document.getElementById("ask-clear").hidden = n === 0;
  const done = document.getElementById("ask-pick-done");
  done.innerHTML = `${ic("circle-check")} Done${n ? ` — ${n} selected` : ""}`;
}

// The "?" in the question box: how to ask. It also opens by itself when someone starts a question with no book chosen.
function askHint(on) {
  document.getElementById("ask-hint").hidden = !on;
  document.getElementById("ask-help").setAttribute("aria-expanded", on ? "true" : "false");
}

// The Ask tab is two pages: choosing the books (their own library, or the
// specialty books), and the questions and answers themselves.
let askPickTab = "mine";
function askSetPickTab(tab) {
  askPickTab = tab === "spec" ? "spec" : "mine";
  document.querySelectorAll("#ask-pick [data-asktab]").forEach((b) => b.classList.toggle("is-active", b.dataset.asktab === askPickTab));
  document.getElementById("ask-pane-mine").hidden = askPickTab !== "mine";
  document.getElementById("ask-add-books").hidden = askPickTab !== "mine";
  document.getElementById("ask-pane-spec").hidden = askPickTab !== "spec";
  document.getElementById("ask-admin").hidden = askPickTab !== "spec" || !(askLib && askLib.is_admin);
}

function askShowPage(page, tab) {
  const picking = page === "pick";
  if (picking) askSetPickTab(tab || askPickTab);
  askHint(false);
  document.getElementById("ask-pick").hidden = !picking;
  document.getElementById("ask-chat").hidden = picking;
  window.scrollTo(0, 0);
  updateBackButton();
}

function askAnswerHtml(text, sources) {
  const body = richText(text);
  if (!sources || !sources.length) return body;
  const lines = sources
    .map(
      (s) =>
        `<span class="src-line" data-n="${s.n}"><span class="n">[${s.n}]</span>` +
        (s.url
          ? `<span>${ic("globe")} <strong>${escapeHtml(s.title)}</strong> <span class="muted">(${escapeHtml(hostOf(s.url))})</span> — ${escapeHtml(sourcePreview(s.text))}</span></span>`
          : `<span><strong>${escapeHtml(s.title)}</strong>, p.${s.page} — ${escapeHtml(sourcePreview(s.text))}</span></span>`)
    )
    .join("");
  return `${body}<span class="qa-sources">${lines}</span>`;
}

function renderAskThread() {
  renderAskStart();
  const box = document.getElementById("ask-thread");
  box.innerHTML = askThread
    .map(
      (t, i) =>
        `<div class="qa-msg q" dir="auto">${escapeHtml(t.q)}</div>` +
        `<div class="qa-msg a" data-turn="${i}">${t.sources ? askAnswerHtml(t.a, t.sources) : escapeHtml(t.a)}` +
        (t.sources ? `<div class="ask-turn-tools"><button class="mini-btn" data-export-turn="${i}">${ic("file-text")} Save as PDF</button></div>` : "") +
        `</div>`
    )
    .join("");
  box.scrollTop = box.scrollHeight;
  const answered = askThread.some((t) => t.sources);
  document.getElementById("ask-topic-note").hidden = !answered;
  document.getElementById("ask-topic-pdf").hidden = !answered;
}

function askStartTopic() {
  askThread = [];
  askTopicId = null;
  renderAskThread();
}

// Answers go to the user's Telegram chat as a PDF: the in-app browser
// can't save files itself. One answer, or the whole topic.
function askExport(btn, turn) {
  return exportTopic(btn, askTopicId, turn);
}

async function exportTopic(btn, topicId, turn) {
  if (!topicId) return;
  const label = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = IS_WEB ? "Preparing…" : "Sending…";
  try {
    await apiExport("/api/ask/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(turn === undefined ? { topic_id: topicId } : { topic_id: topicId, turn }),
    });
    btn.innerHTML = `${ic("circle-check")} ${IS_WEB ? "Downloaded" : "Sent to your chat"}`;
    setTimeout(() => { btn.innerHTML = label; btn.disabled = false; }, 2500);
  } catch (e) {
    btn.innerHTML = label;
    btn.disabled = false;
    alertMsg(e.message);
  }
}

async function askShowTopics() {
  const box = document.getElementById("ask-topics");
  const list = document.getElementById("ask-topics-list");
  box.hidden = false;
  list.innerHTML = `<p class="muted">Loading…</p>`;
  let topics;
  try {
    ({ topics } = await api("/api/ask/topics"));
  } catch (e) {
    list.innerHTML = `<p class="muted">${escapeHtml(e.message)}</p>`;
    return;
  }
  list.innerHTML = topics.length
    ? topics
        .map((t) => {
          const when = new Date(t.updated * 1000).toLocaleDateString();
          return (
            `<div class="topic-row"><button class="topic-main" data-topic="${t.topic_id}">` +
            `<span class="topic-title">${escapeHtml(t.title)}</span>` +
            `<span class="topic-meta">${t.turns} answer${t.turns === 1 ? "" : "s"} · ${when} · ${escapeHtml(t.books.join(", "))}</span>` +
            `</button><button class="mini-btn" data-del-topic="${t.topic_id}" title="Delete">${ic("trash-2")}</button></div>`
          );
        })
        .join("")
    : `<p class="muted">No saved topics yet. Every question you ask here is saved automatically.</p>`;
  box.scrollIntoView({ block: "start", behavior: "smooth" });
}

// Reopen a saved topic: its answers come back, its books are ticked again
// (those still available), and new questions continue it.
async function askOpenTopic(topicId) {
  let topic;
  try {
    topic = await api(`/api/ask/topics/${topicId}`);
  } catch (e) {
    return alertMsg(e.message);
  }
  askTopicId = topicId;
  askThread = (topic.turns || []).map((t) => ({ q: t.q, a: t.a, sources: t.sources || [] }));
  const available = new Set(askUsableBooks().map((b) => b.book_id));
  askSelected.clear();
  (topic.books || []).forEach((b) => { if (available.has(b.book_id)) askSelected.add(b.book_id); });
  document.getElementById("ask-topics").hidden = true;
  renderAskLibrary();
  askShowPage("chat");
  renderAskThread();
  document.getElementById("ask-thread").scrollIntoView({ block: "start", behavior: "smooth" });
}

async function askSend() {
  if (askBusy) return;
  const input = document.getElementById("ask-question");
  const question = input.value.trim();
  if (!askSelected.size) return askHint(true);
  if (!question) return;

  askBusy = true;
  const n = askSelected.size;
  // The answer belongs to this thread and this turn, even if the user opens
  // another topic or starts a new one while it is on its way.
  const thread = askThread;
  const turn = { q: question, a: `…searching ${n} book${n === 1 ? "" : "s"}…` };
  const history = thread.map((t) => ({ question: t.q, answer: t.a }));
  thread.push(turn);
  input.value = "";
  renderAskThread();
  renderAskSelection();
  try {
    const { answer, sources, skipped } = await api("/api/ask/multi", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        book_ids: Array.from(askSelected),
        question,
        topic_id: askTopicId || (askTopicId = genId()),
        history,
      }),
    });
    const note = skipped && skipped.length ? `\n\n(Couldn't search: ${skipped.join(", ")}.)` : "";
    Object.assign(turn, { a: answer + note, sources: sources || [] });
  } catch (e) {
    const i = thread.indexOf(turn);
    if (i >= 0) thread.splice(i, 1);  // never replay an error as history
    if (thread === askThread && !input.value) input.value = question;
    alertMsg(e.message);
    if (e.status === 404 || e.status === 409) loadAskLibrary({ quiet: true });
  } finally {
    askBusy = false;
    renderAskThread();
    renderAskSelection();
  }
}

// Index one of the user's own books from here, so they don't have to leave
// the tab, open the book, and come back just to be able to tick it.
async function askIndexOwn(bookId) {
  askIndexingOwn.add(bookId);
  renderAskLibrary();
  const finish = (err) => {
    askIndexingOwn.delete(bookId);
    if (err) alertMsg(err);
    loadAskLibrary({ quiet: true });
  };
  try {
    await api(`/api/books/${bookId}/index`, { method: "POST" });
  } catch (e) {
    return finish(e.message);
  }
  pollJob(bookId, "index", {
    screenBound: false,  // runs from the Ask tab, whatever book was last opened
    onProgress: (p) => {
      const b = askLib && askLib.my_books.find((x) => x.book_id === bookId);
      // Not while the admin is typing a new title: a redraw would wipe it.
      if (b) { b.progress = p; if (!askEditingId) renderAskLibrary(); }
    },
    onDone: () => { askSelected.add(bookId); finish(); },
    onCancelled: () => finish(),
    onError: (msg) => finish(msg),
  });
}

// --- admin: manage the specialty libraries ----------------------------

// window.confirm is unreliable inside Telegram's WebView (it can silently
// return false), so Telegram's own dialog is used when there is one.
function askConfirm(message) {
  return confirmMsg(message);
}

async function askAdminCall(path, opts, { confirmText } = {}) {
  if (confirmText && !(await askConfirm(confirmText))) return;
  try {
    const data = await api(path, opts);
    if (data && data.name) askSpecialty = data.name;
  } catch (e) {
    alertMsg(e.message);
  }
  loadAskLibrary({ quiet: true });
}

// Into the specialty library (admin): the same title/volumes sheet as the
// shelf, then the files go up one after another.
async function askAdminUpload(files, { specialty = askSpecialty, title = "", volumes = [], multi = false, convertId = null } = {}) {
  if (!specialty) return;
  const items = await askVolumes(files, { title, head: `Add a book to ${specialty}`, volumes, multi, convertId });
  if (!items) return;
  if (convertId && items[0].series) {
    // The single book already in the library becomes Volume 1 of this title.
    try {
      await api(`/api/shared/books/${encodeURIComponent(convertId)}/volume`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ series: items[0].series, volume: 1 }),
      });
    } catch (e) {
      return alertMsg(e.message);
    }
  }
  const wrap = document.getElementById("ask-admin-progress");
  const bar = document.getElementById("ask-admin-bar");
  const status = document.getElementById("ask-admin-status");
  const uploadBtn = document.getElementById("ask-admin-upload");
  wrap.hidden = false;
  uploadBtn.disabled = true;
  wrap.scrollIntoView({ block: "nearest", behavior: "smooth" });
  let error = null;
  for (let i = 0; i < items.length && !error; i++) {
    const it = items[i];
    const label = items.length > 1 ? `${it.label} (${i + 1} of ${items.length}): ` : "";
    bar.style.width = "0%";
    status.textContent = `${label}Uploading "${it.title}" to ${specialty}…`;
    try {
      await chunkedUpload(it.file, {
        target: "shared",
        specialty,
        title: it.title,
        series: it.series,
        volume: it.volume,
        onProgress: (f, text) => {
          bar.style.width = Math.round(f * 100) + "%";
          status.textContent = label + text;
        },
      });
    } catch (e) {
      const msg = e.message === "Network error" ? "Upload failed -- check your connection and try again." : e.message;
      error = items.length > 1 ? `${it.label}: ${msg}` : msg;
    }
    loadAskLibrary({ quiet: true });  // each volume shows up (and starts indexing) as soon as it's in
  }
  wrap.hidden = true;
  uploadBtn.disabled = false;
  if (error) alertMsg(error);
  loadAskLibrary({ quiet: true });
}

// --- recommended books (admin): the standard references per specialty ---

let recSpecialty = null;
let recPending = null;  // {specialty, title} waiting for its PDF

// What the specialty already has of a recommended book: a single book, or
// the volumes of a multi-volume one (more volumes can still be added).
function recBookInLibrary(specialty, rec) {
  const spec = (askLib.specialties || []).find((s) => s.name.toLowerCase() === specialty.toLowerCase());
  if (!spec) return null;
  const words = rec.match.map((w) => w.toLowerCase());
  const hits = spec.books.filter((b) => {
    const t = (b.series || b.title || "").toLowerCase().replace(/[_-]+/g, " ");
    return words.every((w) => t.includes(w));
  });
  if (!hits.length) return null;
  const vols = hits.filter((b) => b.series && b.volume);
  if (!vols.length) return { single: true, book_id: hits[0].book_id };
  return { series: vols[0].series, volumes: vols.map((b) => b.volume).sort((x, y) => x - y) };
}

function renderRecommended() {
  const rec = askLib && askLib.recommended;
  const box = document.getElementById("rec-list");
  const select = document.getElementById("rec-specialty");
  if (!rec) return;
  const names = Object.keys(rec);
  if (!names.includes(recSpecialty)) {
    const current = names.find((n) => askSpecialty && n.toLowerCase() === askSpecialty.toLowerCase());
    recSpecialty = current || names[0];
  }
  select.innerHTML = names
    .map((n) => {
      const have = rec[n].filter((r) => recBookInLibrary(n, r)).length;
      return `<option value="${escapeHtml(n)}" ${n === recSpecialty ? "selected" : ""}>${escapeHtml(n)} (${have}/${rec[n].length} added)</option>`;
    })
    .join("");
  box.innerHTML = rec[recSpecialty]
    .map((r, i) => {
      const have = recBookInLibrary(recSpecialty, r);
      let status;
      if (!have) {
        status = `<button class="mini-btn" data-rec="${i}">${ic("upload")} Add PDF</button>`;
      } else if (have.single) {
        // Uploaded as one file: it can still become Volume 1 of a set.
        status = `<span class="rec-have">${ic("circle-check")} In library</span>` +
          `<button class="mini-btn" data-rec="${i}" title="Add another volume of this book">${ic("plus")} Volume</button>`;
      } else {
        // A multi-volume book: which volumes are in, and a button for the rest.
        const v = have.volumes;
        status =
          `<span class="rec-have">${ic("layers")} Vol. ${v.join(", ")}</span>` +
          `<button class="mini-btn" data-rec="${i}">${ic("plus")} Volume</button>`;
      }
      return `<div class="check-row rec-row"><span class="rec-num">${i + 1}</span>` +
        `<span class="check-title"><strong>${escapeHtml(r.title)}</strong><br><span class="muted">${escapeHtml(r.by)}</span></span>` +
        status + `</div>`;
    })
    .join("");
}

async function recUpload(files) {
  const pending = recPending;
  recPending = null;
  if (!pending) return;
  // The specialty is created first if the library doesn't have it yet.
  const existing = (askLib.specialties || []).find((s) => s.name.toLowerCase() === pending.specialty.toLowerCase());
  let specialty = existing && existing.name;
  if (!specialty) {
    try {
      const data = await api("/api/shared/specialties", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: pending.specialty }),
      });
      specialty = (data && data.name) || pending.specialty;
    } catch (e) {
      return alertMsg(e.message);
    }
  }
  askSpecialty = specialty;
  askAdminUpload(files, { specialty, title: pending.title, volumes: pending.volumes, multi: pending.multi, convertId: pending.convertId });
}

function renderAskAdminShelf() {
  const box = document.getElementById("ask-admin-shelf");
  if (!askLib.my_books.length) {
    box.innerHTML = `<p class="muted">Your own shelf is empty.</p>`;
    return;
  }
  box.innerHTML = askLib.my_books
    .map(
      (b) =>
        `<div class="check-row"><span class="check-title">${escapeHtml(b.title)}</span>` +
        `<button class="mini-btn" data-publish="${b.book_id}">Add to ${escapeHtml(askSpecialty)}</button></div>`
    )
    .join("");
}

// --- book covers --------------------------------------------------------
// Page 1 of each PDF, rendered by the server. Fetched with the Telegram
// sign-in header (an <img src> can't send it) and kept as object URLs, so
// the frequent list re-renders don't fetch the same image again.

const coverUrls = new Map();   // "s:<id>" / "m:<id>" -> object URL, or null if it failed
const coverQueue = [];
let coverActive = 0;
const COVER_PARALLEL = 4;

function coverKey(id, shared) { return (shared ? "s:" : "m:") + id; }

function coverButtonHtml(id, shared) {
  const book = askAllBooks().find((b) => b.book_id === id);
  const title = book ? escapeHtml(book.title) : "";
  const url = coverUrls.get(coverKey(id, shared));
  const inner = url ? `<img src="${url}" alt="" />` : `<span class="cover-ph">${ic("book", " cover-ic")}</span>`;
  return `<button type="button" class="cover-btn" data-cover="${id}" data-shared="${shared ? 1 : 0}" data-title="${title}" title="Show cover">${inner}</button>`;
}

function coverPath(id, shared, size) {
  return `${shared ? "/api/shared/books" : "/api/books"}/${id}/cover?size=${size}`;
}

async function fetchImage(path) {
  const res = await fetch(path, { headers: authHeaders() });
  if (!res.ok) throw new Error(`cover ${res.status}`);
  return URL.createObjectURL(await res.blob());
}

function setCoverImage(el, url) {
  if (el.classList.contains("book-cover")) {
    const dot = el.querySelector(".status-dot");
    el.classList.add("has-img");
    el.innerHTML = `<img src="${url}" alt="" />`;
    if (dot) el.appendChild(dot);
  } else {
    el.innerHTML = `<img src="${url}" alt="" />`;
  }
}

function loadCoverThumbs(root) {
  root.querySelectorAll("[data-cover]").forEach((btn) => {
    const cached = coverUrls.get(coverKey(btn.dataset.cover, btn.dataset.shared === "1"));
    if (cached) setCoverImage(btn, cached);
  });
  root.querySelectorAll("[data-cover]").forEach((btn) => {
    const key = coverKey(btn.dataset.cover, btn.dataset.shared === "1");
    if (coverUrls.has(key) || coverQueue.some((q) => q.key === key)) return;
    coverQueue.push({ key, id: btn.dataset.cover, shared: btn.dataset.shared === "1" });
  });
  pumpCovers();
}

function pumpCovers() {
  while (coverActive < COVER_PARALLEL && coverQueue.length) {
    const job = coverQueue.shift();
    coverActive++;
    fetchImage(coverPath(job.id, job.shared, "thumb"))
      .then((url) => {
        coverUrls.set(job.key, url);
        document.querySelectorAll(`[data-cover="${job.id}"][data-shared="${job.shared ? 1 : 0}"]`)
          .forEach((b) => setCoverImage(b, url));
      })
      .catch(() => coverUrls.set(job.key, null))  // keep the 📘 placeholder; don't retry every render
      .finally(() => { coverActive--; pumpCovers(); });
  }
}

async function showCover(id, shared, title) {
  const box = document.getElementById("cover-viewer");
  const img = document.getElementById("cover-viewer-img");
  document.getElementById("cover-viewer-title").textContent = title || "";
  img.hidden = true;
  document.getElementById("cover-viewer-status").textContent = "Loading cover…";
  box.hidden = false;
  try {
    const url = await fetchImage(coverPath(id, shared, "full"));
    if (img.dataset.url) URL.revokeObjectURL(img.dataset.url);
    img.dataset.url = url;
    img.src = url;
    img.hidden = false;
    document.getElementById("cover-viewer-status").textContent = "";
  } catch (_) {
    document.getElementById("cover-viewer-status").textContent = "This book's cover couldn't be shown.";
  }
}

let askEditingId = null;  // shared book whose title is being edited inline (admin)

function askSaveRename(id) {
  const input = document.querySelector(`input[data-rename-input="${id}"]`);
  const title = input ? input.value.trim() : "";
  const book = askAllBooks().find((b) => b.book_id === id);
  askEditingId = null;
  if (!title || (book && title === book.title)) return renderAskLibrary();
  askAdminCall(`/api/shared/books/${id}/rename`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title }),
  });
}

// Tick every searchable book of the specialty on screen (up to the limit).
function askTickAll() {
  const spec = askLib && askLib.specialties.find((x) => x.name === askSpecialty);
  if (!spec) return;
  const ready = spec.books.filter((b) => b.qa_indexed).map((b) => b.book_id);
  const allTicked = ready.length && ready.every((id) => askSelected.has(id));
  if (allTicked) {
    ready.forEach((id) => askSelected.delete(id));  // second tap unticks them again
  } else {
    for (const id of ready) {
      if (askSelected.size >= askLib.max_books) {
        alertMsg(`Ticked as many as fit -- up to ${askLib.max_books} books can be asked at once.`);
        break;
      }
      askSelected.add(id);
    }
  }
  renderAskLibrary();
}

async function askSendSuggestion() {
  const title = document.getElementById("ask-suggest-title").value.trim();
  const note = document.getElementById("ask-suggest-note").value.trim();
  if (!title) return alertMsg("Type the book's title (and author, if you know it).");
  const btn = document.getElementById("ask-suggest-send");
  btn.disabled = true;
  try {
    await api("/api/suggest-book", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ specialty: askSpecialty, title, note }),
    });
    document.getElementById("ask-suggest-title").value = "";
    document.getElementById("ask-suggest-note").value = "";
    document.getElementById("ask-suggest-form").hidden = true;
    alertMsg("Thanks! Your suggestion was sent to the admin.");
  } catch (e) {
    alertMsg(e.message);
  } finally {
    btn.disabled = false;
  }
}

function wireAskTab() {
  const view = document.getElementById("view-ask");

  document.getElementById("ask-specialty").addEventListener("change", (e) => {
    askSpecialty = e.target.value;
    askSpecChosen = true;
    document.getElementById("ask-admin-shelf").hidden = true;
    renderAskLibrary();
  });

  // One delegated listener for both checklists and every row button.
  view.addEventListener("change", (e) => {
    const group = e.target.closest('.check-row input[type="checkbox"][data-group]');
    if (group) {
      // The title of a multi-volume book: every ready volume, or none.
      const ids = group.dataset.group ? group.dataset.group.split(",") : [];
      if (group.checked) {
        const adding = ids.filter((id) => !askSelected.has(id));
        if (askLib && askSelected.size + adding.length > askLib.max_books) {
          syncAskGroupTicks(view);
          return alertMsg(`That's more than ${askLib.max_books} books at once. Untick a few, or tick single volumes.`);
        }
        adding.forEach((id) => askSelected.add(id));
      } else {
        ids.forEach((id) => askSelected.delete(id));
      }
      view.querySelectorAll('.check-row input[type="checkbox"][data-id]').forEach((b) => {
        if (ids.includes(b.dataset.id)) b.checked = askSelected.has(b.dataset.id);
      });
      syncAskGroupTicks(view);
      renderAskSpecialtyOptions();
      renderAskSelection();
      return;
    }
    const box = e.target.closest('.check-row input[type="checkbox"][data-id]');
    if (!box) return;
    if (box.checked) {
      if (askLib && askSelected.size >= askLib.max_books) {
        box.checked = false;
        return alertMsg(`You can ask up to ${askLib.max_books} books at once. Untick one first.`);
      }
      askSelected.add(box.dataset.id);
    } else {
      askSelected.delete(box.dataset.id);
    }
    // Only the counters are refreshed: rebuilding the lists on every tick
    // would replace the checkbox under the user's finger.
    syncAskGroupTicks(view);
    renderAskSpecialtyOptions();
    renderAskSelection();
  });
  view.addEventListener("click", (e) => {
    const coverBtn = e.target.closest("button.cover-btn");
    if (coverBtn) {
      // Inside a <label>: without this the tap would also tick the book.
      e.preventDefault();
      return showCover(coverBtn.dataset.cover, coverBtn.dataset.shared === "1", coverBtn.dataset.title);
    }
    const cite = e.target.closest("#ask-thread .cite-marker, #ask-thread .src-line");
    if (cite) {
      const turn = askThread[parseInt(cite.closest(".qa-msg").dataset.turn, 10)];
      const src = turn && turn.sources && turn.sources.find((x) => String(x.n) === cite.dataset.n);
      if (src && src.url) openExternal(src.url);
      else if (src) openSource(src.book_id, src.page, src.text, src.n, src.title);
      return;
    }
    const topicBtn = e.target.closest("button.topic-main");
    if (topicBtn) return askOpenTopic(topicBtn.dataset.topic);
    const btn = e.target.closest("button.mini-btn");
    if (!btn) return;
    e.preventDefault();
    if (btn.dataset.exportTurn !== undefined) return askExport(btn, parseInt(btn.dataset.exportTurn, 10));
    if (btn.dataset.delTopic) {
      return api(`/api/ask/topics/${btn.dataset.delTopic}`, { method: "DELETE" })
        .then(() => {
          if (askTopicId === btn.dataset.delTopic) askStartTopic();
          askShowTopics();
        })
        .catch((err) => alertMsg(err.message));
    }
    if (btn.dataset.libraryPlans) return showLibraryPlans();
    if (btn.dataset.open) return openBook(btn.dataset.open);
    if (btn.id === "ask-tick-all") return askTickAll();
    if (btn.id === "ask-suggest") {
      const form = document.getElementById("ask-suggest-form");
      form.hidden = !form.hidden;
      if (!form.hidden) document.getElementById("ask-suggest-title").focus();
      return;
    }
    if (btn.dataset.rename) {
      askEditingId = btn.dataset.rename;
      renderAskLibrary();
      const input = document.querySelector(`input[data-rename-input="${askEditingId}"]`);
      if (input) { input.focus(); input.select(); }
      return;
    }
    if (btn.dataset.renameSave) return askSaveRename(btn.dataset.renameSave);
    if (btn.dataset.renameCancel) { askEditingId = null; return renderAskLibrary(); }
    if (btn.dataset.index) return askIndexOwn(btn.dataset.index);
    if (btn.dataset.indexCancel) return cancelJob(btn.dataset.indexCancel, "index", btn);
    if (btn.dataset.reindex) {
      return askAdminCall(`/api/shared/books/${btn.dataset.reindex}/index`, { method: "POST" });
    }
    if (btn.dataset.del) {
      return askAdminCall(`/api/shared/books/${btn.dataset.del}`, { method: "DELETE" }, {
        confirmText: "Remove this book from the specialty library for everyone?",
      });
    }
    if (btn.dataset.publish) {
      btn.disabled = true;
      btn.textContent = "Adding…";
      document.getElementById("ask-admin-shelf").hidden = true;
      return askAdminCall("/api/shared/publish", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ book_id: btn.dataset.publish, specialty: askSpecialty }),
      });
    }
  });

  document.getElementById("ask-send").addEventListener("click", askSend);
  document.getElementById("ask-suggest-send").addEventListener("click", askSendSuggestion);
  document.getElementById("ask-suggest-cancel").addEventListener("click", () => {
    document.getElementById("ask-suggest-form").hidden = true;
  });
  document.getElementById("reader-source-close").addEventListener("click", () => {
    readerSource = null;
    document.getElementById("reader-source").hidden = true;
    document.querySelectorAll("#reader-text-layer span.src-hl").forEach((x) => x.classList.remove("src-hl"));
  });
  view.addEventListener("keydown", (e) => {
    const input = e.target.closest("input[data-rename-input]");
    if (!input) return;
    if (e.key === "Enter") { e.preventDefault(); askSaveRename(input.dataset.renameInput); }
    if (e.key === "Escape") { askEditingId = null; renderAskLibrary(); }
  });
  const viewer = document.getElementById("cover-viewer");
  viewer.addEventListener("click", () => { viewer.hidden = true; });
  document.getElementById("ask-new").addEventListener("click", () => {
    askStartTopic();
    document.getElementById("ask-question").focus();
  });
  document.getElementById("ask-history").addEventListener("click", askShowTopics);
  document.getElementById("ask-topics-close").addEventListener("click", () => {
    document.getElementById("ask-topics").hidden = true;
  });
  document.getElementById("ask-topic-pdf").addEventListener("click", (e) => askExport(e.currentTarget));
  // The question box grows with what's typed (up to 40% of the screen).
  autoGrowComposer("ask-question", askSend);
  autoGrowComposer("lookup-question", askLookup);
  document.getElementById("ask-clear").addEventListener("click", () => {
    askSelected.clear();
    renderAskLibrary();
  });
  view.addEventListener("click", (e) => {
    const from = e.target.closest("[data-ask-from]"), tab = e.target.closest("[data-asktab]"), off = e.target.closest("[data-unpick]");
    if (from) askShowPage("pick", from.dataset.askFrom);
    else if (tab) askSetPickTab(tab.dataset.asktab);
    else if (off) { askSelected.delete(off.dataset.unpick); renderAskLibrary(); }
    else if (!e.target.closest(".ask-box, #ask-send")) askHint(false);
  });
  // To the shelf to add books; its Back button returns to this list (owner, 27 Dec 2026).
  document.getElementById("ask-add-books").addEventListener("click", () => {
    showView("view-shelf");
    setShelfTab("mine");
  });
  document.getElementById("ask-help").addEventListener("click", () => askHint(document.getElementById("ask-hint").hidden));
  document.getElementById("ask-hint-close").addEventListener("click", () => askHint(false));
  document.getElementById("ask-question").addEventListener("focus", () => { if (askLib && !askSelected.size) askHint(true); });
  view.addEventListener("keydown", (e) => { if (e.key === "Escape") askHint(false); });
  document.getElementById("ask-pick-done").addEventListener("click", () => {
    askShowPage("chat");
    if (askSelected.size) document.getElementById("ask-question").focus();
  });

  const addSpec = () => {
    const input = document.getElementById("ask-admin-new-spec");
    const name = input.value.trim();
    if (!name) return;
    input.value = "";
    askAdminCall("/api/shared/specialties", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
  };
  document.getElementById("ask-admin-add-spec").addEventListener("click", addSpec);
  document.getElementById("ask-admin-new-spec").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); addSpec(); }
  });
  document.getElementById("ask-admin-del-spec").addEventListener("click", () => {
    if (!askSpecialty) return;
    askAdminCall("/api/shared/specialties/remove", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: askSpecialty }),
    }, { confirmText: `Remove the "${askSpecialty}" specialty? (Only works once its books are removed.)` });
  });
  document.getElementById("ask-admin-upload").addEventListener("click", () => {
    document.getElementById("ask-admin-file").click();
  });
  document.getElementById("ask-admin-file").addEventListener("change", (e) => {
    const files = Array.from(e.target.files || []);
    e.target.value = "";
    if (files.length) askAdminUpload(files);
  });
  document.getElementById("rec-specialty").addEventListener("change", (e) => {
    recSpecialty = e.target.value;
    renderRecommended();
  });
  document.getElementById("rec-list").addEventListener("click", (e) => {
    const b = e.target.closest("[data-rec]");
    if (!b) return;
    const r = askLib.recommended[recSpecialty][parseInt(b.dataset.rec, 10)];
    const have = recBookInLibrary(recSpecialty, r);
    recPending = have && have.series
      ? { specialty: recSpecialty, title: have.series, volumes: have.volumes, multi: true }
      : have && have.single
        // The file already in becomes Volume 1; the new files follow it.
        ? { specialty: recSpecialty, title: r.title, volumes: [1], multi: true, convertId: have.book_id }
        : { specialty: recSpecialty, title: r.title };
    document.getElementById("rec-file").click();
  });
  document.getElementById("rec-file").addEventListener("change", (e) => {
    const files = Array.from(e.target.files || []);
    e.target.value = "";
    if (files.length) recUpload(files);
    else recPending = null;
  });
  document.getElementById("ask-admin-publish").addEventListener("click", () => {
    const box = document.getElementById("ask-admin-shelf");
    box.hidden = !box.hidden;
    if (!box.hidden) renderAskAdminShelf();
  });

  renderAskSelection();
}

// ---------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------

(async () => {
  if (!INIT_DATA) {
    INIT_DATA = await waitForInitData();
  }
  if (!INIT_DATA && /\.up\.railway\.app$/.test(location.hostname)) {
    // The hosting address opened in a browser: move to the real site.
    location.replace("https://medicaltoolkit.app" + location.pathname + location.search + location.hash);
    return;
  }
  if (!INIT_DATA) {
    // The website / Android app: nothing works until the person logs in.
    IS_WEB = true;
    document.body.classList.add("is-web");
    // Installable as an app (and the base of the Android app): see sw.js.
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("sw.js", { scope: "./" }).catch(() => {});
    }
    loadSigninOptions();
    // The landing page's Log in (?login=1): the login screen, even for a guest visit already going.
    const loginAsked = new URLSearchParams(location.search).get("login") === "1";
    const fromGoogle = new URLSearchParams(location.search).get("google") === "1";
    if (loginAsked || fromGoogle) history.replaceState(null, "", location.pathname);   // once: a reload starts the app
    if (!WEB_TOKEN && fromGoogle && (await finishGoogle())) return;
    if (!WEB_TOKEN && (!WEB_GUEST || loginAsked)) {
      // No login wall (owner, 20 Dec 2026): a first visit starts as a guest at once, and /api/me then starts its
      // free trial (promos.on_web_visit: once per guest and per network). Only someone who chose to log in, or
      // whose guest start was refused (the guest caps), sees the login screen.
      if (loginAsked || webLoginWanted() || !(await startWebGuest())) {
        showWebLogin();
        return;
      }
    }
  }
  addBackButtons();
  wireDrugsTab();
  wireAskTab();
  wireWebSources();
  setTimeout(() => { if (!me) loadMe({ prompt: true }); }, 0);  // if the sign-in data arrived late
  document.querySelectorAll("#view-shelf .subtab").forEach((t) =>
    t.addEventListener("click", () => setShelfTab(t.dataset.shelftab))
  );
  document.getElementById("shelf-specialty").addEventListener("change", (e) => {
    shelfSpecialty = e.target.value;
    shelfSpecChosen = true;
    renderSpecialtyShelf();
  });
  // "?tab=ask" is how the chat's "Ask several books" button lands here.
  if (new URLSearchParams(window.location.search).get("tab") === "ask") {
    showView("view-ask");
    loadAskLibrary();
  } else if (new URLSearchParams(window.location.search).get("tab") === "shelf") {   // the bot's Book Shelf button
    showView("view-shelf");
    setShelfTab("mine");
  } else {
    syncTabBar(HOME_VIEW);
    loadAskLibrary();
    loadShelf();   // its books and limits are needed before the shelf is opened (✨ For you, uploading)
    // "?calc=curb65" is how the website's calculator pages open their calculator.
    const calcId = new URLSearchParams(window.location.search).get("calc");
    if (calcId) {
      showView("view-calc");
      openCalculators().then(() => { if (calcCatalog) openCalc(calcId); });
    }
  }
})();


// ---------------------------------------------------------------------
// 🌐 Web sources (admin): log in to a website in the bot's own browser,
// then tell the bot how to search it. The page is a live picture of the
// server's browser; a tap on it is a click at the same spot.
// ---------------------------------------------------------------------

let webSites = [];
let webSitesLoaded = false;
let webOpenSettings = null;   // site_id whose settings form is open
let webFrame = null;          // last frame: {url, width, height, steps, site_id}
let webBusy = false;
let webRefreshTimer = null;

function openExternal(url) {
  let u;
  try { u = new URL(url); } catch (_) { return; }
  if (u.protocol !== "https:" && u.protocol !== "http:") return;
  try {
    if (tg && tg.openLink) return tg.openLink(u.href);
  } catch (_) {}
  window.open(u.href, "_blank", "noopener");
}

function hostOf(url) {
  try { return new URL(url).hostname.replace(/^www\./, ""); } catch (_) { return ""; }
}

async function loadWebSites() {
  webSitesLoaded = true;
  try {
    ({ sites: webSites } = await api("/api/admin/web/sites"));
  } catch (e) {
    webSitesLoaded = false;
    return;
  }
  renderWebSites();
  loadDrugWebsites();  // a site switched on or off changes what Drug LookUp can search
}

function webStatusLine(s) {
  const parts = [];
  parts.push(s.has_session ? `${ic("circle-check")} Login saved` : "No login saved");
  if (s.last_login) {
    const when = new Date(s.last_login * 1000).toLocaleString();
    parts.push(s.last_login_ok === false ? `<span class="bad">${ic("triangle-alert")} Needs you to log in again (${when}): ${escapeHtml(s.last_error || "")}</span>` : `logged in ${when}`);
  }
  parts.push(s.enabled ? `${ic("circle", " ic-on")} Searched in Drug LookUp` : `${ic("circle")} Not searched in Drug LookUp`);
  return parts.join(" · ");
}

function renderWebSites() {
  const box = document.getElementById("web-sites");
  if (!webSites.length) {
    box.innerHTML = `<p class="muted">No websites yet. Type an address above and tap Open.</p>`;
    return;
  }
  box.innerHTML = webSites
    .map((s) => {
      const form =
        webOpenSettings === s.site_id
          ? `<div class="web-form" data-form="${s.site_id}">
              <label>Name<input class="drug-input" data-f="name" maxlength="80" value="${escapeHtml(s.name || "")}" /></label>
              <label>Search address <span class="hint">— the page that shows search results, with {query} where the words go. Search the site once in the browser and copy the address it lands on.</span>
                <input class="drug-input" data-f="search_url" placeholder="https://pubmed.ncbi.nlm.nih.gov/?term={query}" value="${escapeHtml(s.search_url)}" /></label>
              <label>Result links contain <span class="hint">— text (or a regular expression) found in the address of each result to read. Empty = read the results page itself.</span>
                <input class="drug-input" data-f="link_pattern" placeholder="pubmed.ncbi.nlm.nih.gov/\\d+" value="${escapeHtml(s.link_pattern)}" /></label>
              <label>Results to read
                <select class="ask-select" data-f="max_results">${[1, 2, 3, 4, 5]
                  .map((n) => `<option ${n === s.max_results ? "selected" : ""}>${n}</option>`)
                  .join("")}</select></label>
              <label class="web-check"><input type="checkbox" data-f="enabled" ${s.enabled ? "checked" : ""} /> Search it in Drug LookUp</label>
              <button class="btn" data-web-save="${s.site_id}">Save settings</button>
              <div class="drug-input-row"><input class="drug-input" data-f="test" placeholder="Test search, e.g. lithium bipolar" />
                <button class="btn secondary" data-web-test="${s.site_id}">Test</button></div>
              <div data-test-out="${s.site_id}"></div>
            </div>`
          : "";
      return (
        `<div class="web-site"><div class="web-site-head"><strong>${escapeHtml(s.name || "")}</strong>` +
        `<span class="muted">${escapeHtml(new URL(s.start_url).hostname)}</span></div>` +
        `<div class="web-site-status">${webStatusLine(s)}</div>` +
        `<div class="web-site-actions">` +
        `<button class="mini-btn" data-web-open="${s.site_id}">${ic("key-round")} Open &amp; log in</button>` +
        `<button class="mini-btn" data-web-settings="${s.site_id}">${ic("settings")} Where to search</button>` +
        `<button class="mini-btn" data-web-del="${s.site_id}">${ic("trash-2")}</button></div>${form}</div>`
      );
    })
    .join("");
}

function webFormValues(siteId) {
  const form = document.querySelector(`[data-form="${siteId}"]`);
  const val = (f) => form.querySelector(`[data-f="${f}"]`);
  return {
    name: val("name").value.trim(),
    search_url: val("search_url").value.trim(),
    link_pattern: val("link_pattern").value.trim(),
    max_results: parseInt(val("max_results").value, 10),
    enabled: val("enabled").checked,
  };
}

async function webSiteClick(e) {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.webOpen) return webOpen(null, b.dataset.webOpen);
  if (b.dataset.webSettings) {
    webOpenSettings = webOpenSettings === b.dataset.webSettings ? null : b.dataset.webSettings;
    return renderWebSites();
  }
  const id = b.dataset.webSave || b.dataset.webTest || b.dataset.webRelogin || b.dataset.webDel;
  if (!id) return;
  const label = b.innerHTML;
  b.disabled = true;
  try {
    if (b.dataset.webSave) {
      await api(`/api/admin/web/sites/${id}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(webFormValues(id)),
      });
      webOpenSettings = null;
      await loadWebSites();
      loadAskLibrary({ quiet: true });  // the source may have just appeared under Websites
    } else if (b.dataset.webTest) {
      const out = document.querySelector(`[data-test-out="${id}"]`);
      const query = document.querySelector(`[data-form="${id}"] [data-f="test"]`).value.trim();
      b.textContent = "Searching…";
      out.innerHTML = "";
      const { results } = await api(`/api/admin/web/sites/${id}/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query }),
      });
      out.innerHTML = results.length
        ? results
            .map(
              (r) =>
                `<div class="web-test-result"><strong>${escapeHtml(r.title || r.url)}</strong> (${r.chars} characters)<br>` +
                `<span class="muted">${escapeHtml(r.url)}</span><br>${escapeHtml(r.preview)}…</div>`
            )
            .join("")
        : `<p class="muted">Nothing found. Check the search address and the result-link text.</p>`;
    } else if (b.dataset.webRelogin) {
      b.textContent = "Logging in…";
      await api(`/api/admin/web/sites/${id}/relogin`, { method: "POST" });
      await loadWebSites();
      alertMsg("Logged in again and saved.");
    } else if (b.dataset.webDel) {
      const ok = await confirmMsg("Delete this website and its saved login?");
      if (!ok) return;
      await api(`/api/admin/web/sites/${id}`, { method: "DELETE" });
      await loadWebSites();
      loadAskLibrary({ quiet: true });
    }
  } catch (err) {
    alertMsg(err.message);
    if (b.dataset.webRelogin) loadWebSites();
  } finally {
    b.disabled = false;
    if (document.body.contains(b)) b.innerHTML = label;
  }
}

// --- the browser view -------------------------------------------------

function webSetBusy(on) {
  webBusy = on;
  document.getElementById("web-busy").hidden = !on;
}

function webShow(frame) {
  webFrame = frame;
  const shot = document.getElementById("web-shot");
  shot.src = `data:image/jpeg;base64,${frame.image}`;
  shot.style.transform = "";  // a swipe's preview offset, now replaced by the real picture
  webSetFocus(frame.focus || {});
  const url = document.getElementById("web-url");
  if (document.activeElement !== url) url.value = frame.url;
  renderWebTabs(frame.tabs || []);
  const notice = document.getElementById("web-notice");
  notice.hidden = !frame.notice;
  notice.textContent = frame.notice || "";
}

// A ring where the finger landed, so a tap visibly registered.
function webTapMark(clientX, clientY) {
  const screen = document.querySelector("#view-web .web-screen");
  const r = screen.getBoundingClientRect();
  const dot = document.createElement("span");
  dot.className = "web-tap";
  dot.style.left = `${clientX - r.left}px`;
  dot.style.top = `${clientY - r.top}px`;
  screen.appendChild(dot);
  setTimeout(() => dot.remove(), 650);
}

// The browser's tabs: shown once a site opens a second one. A new tab never
// takes over the view by itself; it gets a dot until the admin opens it.
function renderWebTabs(tabs) {
  const bar = document.getElementById("web-tabs");
  bar.hidden = tabs.length < 2;
  bar.replaceChildren(...tabs.map((t) => {
    const tab = document.createElement("div");
    tab.className = "web-tab" + (t.active ? " is-active" : "") + (t.new ? " is-new" : "");
    const open = document.createElement("button");
    open.className = "web-tab-open";
    open.dataset.tab = t.i;
    open.title = t.title;
    open.textContent = t.title;
    const close = document.createElement("button");
    close.className = "web-tab-close";
    close.dataset.closeTab = t.i;
    close.title = "Close this tab";
    close.setAttribute("aria-label", `Close ${t.title}`);
    close.innerHTML = ic("x");
    tab.append(open, close);
    return tab;
  }));
  const active = bar.querySelector(".is-active");
  if (active) active.scrollIntoView({ block: "nearest", inline: "nearest" });
}

async function webCall(path, body) {
  if (webBusy) return;
  webSetBusy(true);
  clearTimeout(webRefreshTimer);
  try {
    const frame = await api(path, body === undefined ? {} : {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    webShow(frame);
    // Pages often keep drawing after they report "loaded": take one more
    // picture a moment later.
    webRefreshTimer = setTimeout(webRefresh, 1800);
  } catch (e) {
    alertMsg(e.message);
  } finally {
    webSetBusy(false);
  }
}

// A quiet second picture: no busy overlay, and dropped if an action has
// started meanwhile (that action brings its own picture).
async function webRefresh() {
  clearTimeout(webRefreshTimer);
  if (document.getElementById("view-web").hidden || document.visibilityState !== "visible") return;
  if (!webBusy && !webDrag && !webTypeTimer && !webTyping) {
    try {
      const frame = await api("/api/admin/web/browser/frame");
      if (!webBusy && !webDrag) webShow(frame);
    } catch (_) { /* the next action will show the state */ }
  }
  // Keep the picture live: pages load, pop-ups open, timers tick.
  if (!document.getElementById("view-web").hidden) webRefreshTimer = setTimeout(webRefresh, 2500);
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && !document.getElementById("view-web").hidden) webRefresh();
});

async function webOpen(url, siteId) {
  const site = siteId && webSites.find((s) => s.site_id === siteId);
  document.getElementById("web-save-name").value = site ? site.name : "";
  document.getElementById("web-shot").removeAttribute("src");
  document.getElementById("web-url").value = url || (site && site.start_url) || "";
  showView("view-web");
  await webCall("/api/admin/web/browser/open", siteId ? { site_id: siteId } : { url });
}

function webClose() {
  clearTimeout(webRefreshTimer);
  clearTimeout(webTypeTimer);
  webTypeTimer = null;
  webResetTyping();
  api("/api/admin/web/browser/close", { method: "POST" }).catch(() => {});
}

function webAction(body) {
  return webCall("/api/admin/web/browser/action", body);
}

// --- typing straight into the page ---------------------------------------
// The bar under the picture mirrors the focused field: what is typed there is
// sent a few letters at a time (corrections as backspaces), so the phone's own
// keyboard writes into the website.

let webSent = "";          // what the bar has already sent to the page
let webTypeTimer = null;   // pending send (a short pause after the last key)
let webTyping = 0;         // sends in flight
let webTypeChain = Promise.resolve();
let webFocusAfterTap = false;

function webResetTyping() {
  const input = document.getElementById("web-live");
  input.value = "";
  webSent = "";
}

function webSetFocus(focus) {
  const input = document.getElementById("web-live");
  const bar = input.closest(".web-kbd");
  bar.classList.toggle("is-on", !!focus.editable);
  bar.classList.toggle("is-secret", !!(focus.editable && focus.password));
  // Switch to a hidden field only between words, never mid-typing.
  const type = focus.editable && focus.password ? "password" : "text";
  if (input.type !== type && !input.value) input.type = type;
  input.placeholder = !focus.editable
    ? "Tap a field on the page, then type here"
    : focus.password
      ? "Password: goes straight into the page (hidden)"
      : `Typing into ${focus.label ? `“${focus.label}”` : "the selected field"}`;
  if (webFocusAfterTap) {
    webFocusAfterTap = false;
    webResetTyping();
    input.type = type;
    if (focus.editable) input.focus({ preventScroll: true });  // opens the phone's keyboard
  }
}

// Send what changed since the last send; returns once it has been typed.
function webFlushTyping() {
  clearTimeout(webTypeTimer);
  webTypeTimer = null;
  const input = document.getElementById("web-live");
  const value = input.value;
  let k = 0;
  while (k < value.length && k < webSent.length && value[k] === webSent[k]) k++;
  const backspaces = webSent.length - k;
  const text = value.slice(k);
  if (!backspaces && !text) return webTypeChain;
  webSent = value;
  const secret = input.type === "password";
  const pieces = [];
  for (let i = 0; i < text.length; i += 400) pieces.push(text.slice(i, i + 400));
  if (!pieces.length) pieces.push("");
  pieces.forEach((piece, i) => {
    const body = { type: "edit", backspaces: i === 0 ? Math.min(backspaces, 500) : 0, text: piece, secret };
    webTypeChain = webTypeChain.then(async () => {
      webTyping++;
      try {
        const frame = await api("/api/admin/web/browser/action", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        if (!webDrag) webShow(frame);
      } catch (e) {
        alertMsg(e.message);
      } finally {
        webTyping--;
      }
    });
  });
  return webTypeChain;
}

async function webKey(key) {
  await webFlushTyping();
  webResetTyping();
  webFocusAfterTap = true;  // Tab moves to the next field: follow it
  await webAction({ type: "key", key });
}

// --- tapping and swiping on the picture -----------------------------------

let webDrag = null;

function wireWebScreen() {
  const shot = document.getElementById("web-shot");
  const end = async (e, cancelled) => {
    const d = webDrag;
    webDrag = null;
    if (!d || !webFrame) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    const sx = webFrame.width / d.rect.width, sy = webFrame.height / d.rect.height;
    const px = (d.x - d.rect.left) * sx, py = (d.y - d.rect.top) * sy;
    if (cancelled || webBusy) { shot.style.transform = ""; return; }
    if (!d.moved) {
      if (Date.now() - d.t > 900) return;  // a long press: nothing
      webTapMark(d.x, d.y);
      await webFlushTyping();
      webFocusAfterTap = true;
      await webAction({ type: "click", x: px, y: py });
      return;
    }
    const horizontal = Math.abs(dx) > Math.abs(dy);
    await webAction({
      type: "scroll", x: px, y: py,
      dx: horizontal ? Math.round(-dx * sx) : 0,
      dy: horizontal ? 0 : Math.round(-dy * sy),
    });
    shot.style.transform = "";
  };
  shot.addEventListener("pointerdown", (e) => {
    if (!webFrame || e.button > 0) return;
    shot.setPointerCapture(e.pointerId);
    webDrag = { x: e.clientX, y: e.clientY, t: Date.now(), moved: false, rect: shot.getBoundingClientRect() };
  });
  shot.addEventListener("pointermove", (e) => {
    if (!webDrag) return;
    const dx = e.clientX - webDrag.x, dy = e.clientY - webDrag.y;
    if (!webDrag.moved && Math.hypot(dx, dy) > 10) webDrag.moved = true;
    if (webDrag.moved) {
      shot.style.transform = Math.abs(dx) > Math.abs(dy) ? `translateX(${dx}px)` : `translateY(${dy}px)`;
    }
  });
  shot.addEventListener("pointerup", (e) => end(e, false));
  shot.addEventListener("pointercancel", (e) => end(e, true));

  const input = document.getElementById("web-live");
  input.addEventListener("input", () => {
    clearTimeout(webTypeTimer);
    webTypeTimer = setTimeout(webFlushTyping, 300);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); webKey("Enter"); }
    // Backspace on an empty bar still deletes in the page (text that was already there).
    else if (e.key === "Backspace" && !input.value) {
      e.preventDefault();
      webTypeChain = webTypeChain.then(() => webAction({ type: "key", key: "Backspace" }));
    }
  });
}

async function webSave() {
  if (webBusy) return;
  const name = document.getElementById("web-save-name").value.trim();
  await webFlushTyping();  // letters still waiting to be sent belong to the login
  webSetBusy(true);
  clearTimeout(webRefreshTimer);
  try {
    const { site } = await api("/api/admin/web/browser/save", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    webOpenSettings = site.site_id;  // next step: tell the bot where to search
    await loadWebSites();
    goBack();  // closes the browser too
    alertMsg(`Saved "${site.name}". Now set where the bot should search it.`);
  } catch (e) {
    alertMsg(e.message);
  } finally {
    webSetBusy(false);
  }
}

function wireWebSources() {
  document.getElementById("web-sites").addEventListener("click", webSiteClick);
  const openNew = () => {
    const url = document.getElementById("web-new-url").value.trim();
    if (!url) return alertMsg("Type the website's address first.");
    webOpen(url, null);
  };
  document.getElementById("web-new-open").addEventListener("click", openNew);
  document.getElementById("web-new-url").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); openNew(); }
  });

  document.getElementById("web-tabs").addEventListener("click", (e) => {
    const close = e.target.closest("[data-close-tab]");
    const open = e.target.closest("[data-tab]");
    if (close) webAction({ type: "close_tab", i: Number(close.dataset.closeTab) });
    else if (open && !open.closest(".is-active")) webAction({ type: "tab", i: Number(open.dataset.tab) });
  });
  wireWebScreen();
  const go = () => {
    const url = document.getElementById("web-url").value.trim();
    if (url) webAction({ type: "goto", url });
  };
  document.getElementById("web-go").addEventListener("click", go);
  document.getElementById("web-url").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); go(); }
  });
  document.querySelector("#view-web .web-tools").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-web]");
    if (!b) return;
    const what = b.dataset.web;
    if (what === "back") webAction({ type: "back" });
    else if (what === "reload") webAction({ type: "reload" });
    else if (what === "up") webAction({ type: "scroll", dy: -500 });
    else if (what === "down") webAction({ type: "scroll", dy: 500 });
    else webCall("/api/admin/web/browser/frame");
  });
  document.querySelectorAll("#view-web [data-key]").forEach((b) => {
    // keep the keyboard open: the tap must not take focus from the typing bar
    b.addEventListener("pointerdown", (e) => e.preventDefault());
    b.addEventListener("click", () => webKey(b.dataset.key));
  });
  document.getElementById("web-save").addEventListener("click", webSave);
}


// ---------------------------------------------------------------------
// Reader tools: highlights, things to do with selected text, search in the
// book, the chapter list and night reading (reader_tools.py on the server).
//
// A highlight is anchored to the page's text layer -- the index of its first
// and last text piece and the character offsets in them -- so it lands on the
// same words at any zoom. Scanned pages have no text layer, so nothing can be
// selected or highlighted on them.
// ---------------------------------------------------------------------

const HL_COLORS = ["yellow", "green", "blue", "pink"];
let readerSel = null;       // {page, text, anchor} of the selection the bar acts on
let readerSelEdit = null;   // a highlight tapped on the page (bar in edit mode)
let readerSearchTerm = "";  // marked on the page after a search result is opened

function textLayerSpans() {
  const layer = document.getElementById("reader-text-layer");
  return Array.from(layer.children).filter((el) => el.tagName === "SPAN");
}

// Wrap characters [a, b) of a text piece in a <mark>, across the text nodes
// earlier marks may already have split it into.
function markRange(span, a, b, cls, id) {
  if (b <= a) return;
  const walker = document.createTreeWalker(span, NodeFilter.SHOW_TEXT);
  const nodes = [];
  for (let n = walker.nextNode(); n; n = walker.nextNode()) nodes.push(n);
  let pos = 0;
  for (const node of nodes) {
    const len = node.data.length;
    const from = Math.max(a, pos), to = Math.min(b, pos + len);
    if (from < to) {
      let target = node;
      if (from > pos) target = target.splitText(from - pos);
      if (to < pos + len) target.splitText(to - from);
      const mark = document.createElement("mark");
      mark.className = cls;
      if (id) mark.dataset.hl = id;
      target.parentNode.insertBefore(mark, target);
      mark.appendChild(target);
    }
    pos += len;
  }
}

function clearReaderMarks() {
  const layer = document.getElementById("reader-text-layer");
  layer.querySelectorAll("mark").forEach((m) => m.replaceWith(...m.childNodes));
  layer.querySelectorAll(":scope > span").forEach((s) => s.normalize());
}

function applyReaderMarks() {
  clearReaderMarks();
  const spans = textLayerSpans();
  if (!spans.length) return;
  for (const h of readerState.highlights || []) {
    if (h.page !== readerState.pageNum || !h.anchor) continue;
    const { s, so, e, eo } = h.anchor;
    for (let i = s; i <= e && i < spans.length; i++) {
      const len = spans[i].textContent.length;
      markRange(spans[i], i === s ? so : 0, i === e ? Math.min(eo, len) : len, `hl hl-${h.color}`, h.id);
    }
  }
  if (readerSearchTerm) {
    const term = readerSearchTerm.toLowerCase();
    let first = null;
    spans.forEach((span) => {
      const t = span.textContent.toLowerCase();
      const hits = [];
      for (let i = t.indexOf(term); i >= 0; i = t.indexOf(term, i + term.length)) hits.push(i);
      hits.reverse().forEach((i) => markRange(span, i, i + term.length, "search-hl"));
      if (hits.length && !first) first = span;
    });
    if (first) first.scrollIntoView({ block: "center", behavior: "smooth" });
  }
}

// The current text selection as a highlight anchor, or null when it isn't
// a selection inside this page's text.
function currentSelection() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
  const range = sel.getRangeAt(0);
  const layer = document.getElementById("reader-text-layer");
  if (!layer.contains(range.commonAncestorContainer)) return null;
  const spans = textLayerSpans();
  const pieceOf = (node) => {
    while (node && node.parentNode !== layer) node = node.parentNode;
    return node;
  };
  const offsetIn = (span, node, off) => {
    const r = document.createRange();
    r.setStart(span, 0);
    r.setEnd(node, off);
    return r.toString().length;
  };
  let sNode = range.startContainer, sOff = range.startOffset;
  let eNode = range.endContainer, eOff = range.endOffset;
  if (sNode === layer) { sNode = layer.childNodes[sOff] || layer.lastChild; sOff = 0; }
  if (eNode === layer) {
    const prev = layer.childNodes[eOff - 1] || layer.firstChild;
    eNode = prev; eOff = prev.childNodes.length;
  }
  const sSpan = pieceOf(sNode), eSpan = pieceOf(eNode);
  let s = spans.indexOf(sSpan), e = spans.indexOf(eSpan);
  if (s < 0 || e < 0) return null;
  let so = sNode === sSpan && sOff === 0 ? 0 : offsetIn(sSpan, sNode, sOff);
  let eo = offsetIn(eSpan, eNode, eOff);
  if (s > e || (s === e && so >= eo)) return null;
  const text = range.toString().replace(/\s+/g, " ").trim();
  if (!text) return null;
  return { page: readerState.pageNum, text, anchor: { s, so, e, eo } };
}

function showSelBar(editId) {
  const bar = document.getElementById("reader-selbar");
  readerSelEdit = editId || null;
  bar.querySelector('[data-sel="delete"]').hidden = !editId;
  // A tap on a highlight: copy, unhighlight or change its colour. New text: explain, flashcard, note too.
  ["explain", "card", "note"].forEach((k) => { bar.querySelector(`[data-sel="${k}"]`).hidden = !!editId; });
  const h = editId && (readerState.highlights || []).find((x) => x.id === editId);
  bar.querySelectorAll(".selbar-color").forEach((b) => b.classList.toggle("is-current", !!h && b.dataset.color === h.color));
  bar.hidden = false;
}

function hideSelBar() {
  document.getElementById("reader-selbar").hidden = true;
  readerSel = null;
  readerSelEdit = null;
}

let selTimer = null;
document.addEventListener("selectionchange", () => {
  clearTimeout(selTimer);
  selTimer = setTimeout(() => {
    if (document.getElementById("view-reader").hidden) return;
    const sel = currentSelection();
    if (sel && readerHlMode) return;  // the highlighter saves it on release
    if (sel) {
      readerSel = sel;
      showSelBar(null);
    } else if (!readerSelEdit && !document.getElementById("reader-selbar").matches(":hover")) {
      // Collapsed: give a tap on the bar itself time to land first.
      setTimeout(() => { if (!currentSelection() && !readerSelEdit) hideSelBar(); }, 350);
    }
  }, 220);
});

// A tap on a highlight: copy it, unhighlight it, or change its colour.
function openHighlightMenu(mark) {
  const h = (readerState.highlights || []).find((x) => x.id === mark.dataset.hl);
  if (!h) return;
  window.getSelection().removeAllRanges();
  readerSel = { page: h.page, text: h.text, anchor: h.anchor };
  showSelBar(h.id);
}
document.getElementById("reader-text-layer").addEventListener("click", (e) => {
  const mark = e.target.closest("mark[data-hl]");
  const sel = window.getSelection();
  if (!mark || (sel && !sel.isCollapsed)) return;
  openHighlightMenu(mark);
});

let toastTimer = null;
function readerToast(text) {
  const t = document.getElementById("reader-toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, 2600);
}

async function addHighlight(color) {
  const sel = readerSel;
  if (!sel) return;
  try {
    const h = await api(`/api/books/${currentBook.book_id}/highlights`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ page: sel.page, text: sel.text, color, anchor: sel.anchor }),
    });
    readerState.highlights.push(h);
    window.getSelection().removeAllRanges();
    hideSelBar();
    applyReaderMarks();
    if (color !== hlColor) rememberHlColor(color);
    if (!readerHlMode) readerToast("Highlighted");
  } catch (e) {
    alertMsg(e.message);
  }
}

async function recolorHighlight(id, color) {
  try {
    const h = await api(`/api/books/${currentBook.book_id}/highlights/${id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ color }),
    });
    const i = readerState.highlights.findIndex((x) => x.id === id);
    if (i >= 0) readerState.highlights[i] = h;
    hideSelBar();
    applyReaderMarks();
    rememberHlColor(color);
  } catch (e) {
    alertMsg(e.message);
  }
}

async function deleteHighlight(id) {
  try {
    await api(`/api/books/${currentBook.book_id}/highlights/${id}`, { method: "DELETE" });
  } catch (e) {
    if (e.status !== 404) return alertMsg(e.message);
  }
  readerState.highlights = readerState.highlights.filter((x) => x.id !== id);
  hideSelBar();
  applyReaderMarks();
  readerToast("Unhighlighted");
}

function readerClosePanels(except) {
  ["reader-search-panel", "reader-chapters-panel", "reader-hl-panel", "reader-explain", "reader-notes-panel"].forEach((id) => {
    if (id !== except) document.getElementById(id).hidden = true;
  });
}

function readerOpenPanel(id) {
  const panel = document.getElementById(id);
  const opening = panel.hidden;
  readerClosePanels(id);
  panel.hidden = !opening;
  if (opening) panel.scrollIntoView({ block: "nearest", behavior: "smooth" });
  return opening;
}

function readerGoToPage(n) {
  if (!readerState.pdf || n < 1 || n > readerState.pdf.numPages) return;
  readerState.pageNum = n;
  renderReaderPage();
}

async function explainSelection(sel) {
  const panel = document.getElementById("reader-explain");
  readerClosePanels("reader-explain");
  panel.hidden = false;
  panel.dataset.text = sel.text;
  panel.dataset.page = sel.page;
  document.getElementById("reader-explain-title").innerHTML = `${ic("sparkles")} Explaining page ${Number(sel.page)}`;
  document.getElementById("reader-explain-body").innerHTML =
    `<blockquote>${escapeHtml(sel.text.slice(0, 600))}</blockquote><p class="spinner-line">${ic("hourglass")} Thinking…</p>`;
  document.getElementById("reader-explain-note").hidden = true;
  panel.scrollIntoView({ block: "start", behavior: "smooth" });
  try {
    const { answer } = await api(`/api/books/${currentBook.book_id}/explain`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: sel.text, page: sel.page }),
    });
    panel.dataset.answer = answer;
    document.getElementById("reader-explain-title").innerHTML = `${ic("sparkles")} Explained (page ${Number(sel.page)})`;
    document.getElementById("reader-explain-body").innerHTML =
      `<blockquote>${escapeHtml(sel.text.slice(0, 600))}</blockquote>${richText(answer)}`;
    document.getElementById("reader-explain-note").hidden = false;
  } catch (e) {
    document.getElementById("reader-explain-body").innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
  }
}

async function flashcardFromSelection(sel) {
  readerToast("Making a flashcard…");
  try {
    const { cards } = await api(`/api/books/${currentBook.book_id}/flashcards/from-selection`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: sel.text, page: sel.page }),
    });
    const panel = document.getElementById("reader-explain");
    readerClosePanels("reader-explain");
    panel.hidden = false;
    document.getElementById("reader-explain-title").innerHTML =
      `${ic("layers")} ${cards.length} flashcard${cards.length === 1 ? "" : "s"} added to this book's deck`;
    document.getElementById("reader-explain-body").innerHTML = cards
      .map((c) => `<div class="sel-card"><p><strong>${escapeHtml(c.front)}</strong></p><p class="muted">${escapeHtml(c.back)}</p></div>`)
      .join("");
    document.getElementById("reader-explain-note").hidden = true;
    panel.scrollIntoView({ block: "start", behavior: "smooth" });
  } catch (e) {
    alertMsg(e.message);
  }
}

async function noteFromText(page, text) {
  try {
    const note = await api(`/api/books/${currentBook.book_id}/notes`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ page, text: text.slice(0, 10000) }),
    });
    readerState.notes.unshift(note);
    updateNotesButton();
    readerToast("Added to this page's notes");
  } catch (e) {
    alertMsg(e.message);
  }
}

// The selection bar: buttons must not take the selection away when tapped.
(() => {
  const bar = document.getElementById("reader-selbar");
  bar.addEventListener("pointerdown", (e) => e.preventDefault());
  bar.addEventListener("mousedown", (e) => e.preventDefault());
  bar.addEventListener("click", (e) => {
    const sel = readerSel;
    const colorBtn = e.target.closest(".selbar-color");
    if (colorBtn) {
      if (readerSelEdit) recolorHighlight(readerSelEdit, colorBtn.dataset.color);
      else addHighlight(colorBtn.dataset.color);
      return;
    }
    const btn = e.target.closest("[data-sel]");
    if (!btn || !sel) return;
    const what = btn.dataset.sel;
    if (what === "delete" && readerSelEdit) return deleteHighlight(readerSelEdit);
    if (what === "copy") {
      const text = sel.text;
      window.getSelection().removeAllRanges();
      hideSelBar();
      (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject())
        .then(() => readerToast("Copied"))
        .catch(() => alertMsg(text));
      return;
    }
    window.getSelection().removeAllRanges();
    hideSelBar();
    if (what === "explain") explainSelection(sel);
    else if (what === "card") flashcardFromSelection(sel);
    else if (what === "note") noteFromText(sel.page, `“${sel.text}”`);
  });
})();

document.getElementById("reader-explain-note").addEventListener("click", () => {
  const panel = document.getElementById("reader-explain");
  const page = parseInt(panel.dataset.page, 10) || readerState.pageNum;
  noteFromText(page, `“${panel.dataset.text || ""}”\n\n${panel.dataset.answer || ""}`);
});

document.querySelectorAll("#view-reader .reader-panel-close").forEach((b) =>
  b.addEventListener("click", () => { b.closest(".reader-panel").hidden = true; })
);

// --- highlights list ---

function renderHighlightsPanel() {
  const box = document.getElementById("reader-hl-list");
  if (!box) return;
  const items = (readerState.highlights || []).slice().sort((a, b) => a.page - b.page);
  document.getElementById("reader-hl-export").hidden = items.length === 0;
  box.innerHTML = items.length
    ? items
        .map(
          (h) =>
            `<div class="reader-list-row"><button class="reader-list-main" data-hl-page="${Number(h.page)}">` +
            `<span class="hl-dot hl-${escapeHtml(h.color)}"></span><span class="reader-list-page">p.${Number(h.page)}</span>` +
            `<span class="reader-list-text">${escapeHtml(h.text.slice(0, 220))}</span></button>` +
            `<button class="mini-btn" data-hl-del="${escapeHtml(h.id)}" aria-label="Delete highlight">${ic("trash-2")}</button></div>`
        )
        .join("")
    : `<p class="muted">No highlights yet. Long-press text on a page to select it, then pick a colour.</p>`;
}

// ---- Highlighter: while it's on, a finger dragged over text highlights it
// (in the last colour used) instead of turning the page.
let readerHlMode = false;
let hlColor = "yellow";
try { hlColor = localStorage.getItem("mtk_hl_color") || "yellow"; } catch (_) {}
function rememberHlColor(color) {
  hlColor = color;
  try { localStorage.setItem("mtk_hl_color", color); } catch (_) {}
  updateHlButton();
}

function updateHlButton() {
  const btn = document.getElementById("reader-hl-btn");
  btn.classList.toggle("is-on", readerHlMode);
  btn.innerHTML = `${ic("highlighter")}<span>${readerHlMode ? "Highlighting" : "Highlighter"}</span>` +
    (readerHlMode ? `<i class="hl-swatch hl-${hlColor}"></i>` : "");
  document.getElementById("reader-canvas-wrap").classList.toggle("is-hl-mode", readerHlMode);
  const fab = document.getElementById("reader-hl-fab");
  fab.classList.toggle("is-on", readerHlMode);
  fab.setAttribute("aria-pressed", String(readerHlMode));
  fab.style.background = readerHlMode ? HL_SWATCH[hlColor] : "";
  const palette = document.getElementById("reader-hl-palette");
  palette.hidden = !readerHlMode;
  palette.querySelectorAll("[data-hl-pick]").forEach((b) => b.classList.toggle("is-current", b.dataset.hlPick === hlColor));
}

function setHlMode(on) {
  readerHlMode = on;
  hideSelBar();
  updateHlButton();
  if (on) readerToast("Drag your finger over text to highlight it. Tap the button again to stop.");
  if (readerFullscreen) showFsBar();
}

const HL_SWATCH = { yellow: "#f5c400", green: "#2fb565", blue: "#3b8cf0", pink: "#f0559a" };

document.getElementById("reader-hl-palette").addEventListener("click", (e) => {
  const pick = e.target.closest("[data-hl-pick]");
  if (pick) rememberHlColor(pick.dataset.hlPick);
});
document.getElementById("reader-hl-fab").addEventListener("click", () => setHlMode(!readerHlMode));

// While highlighting, a finger drag marks text instead of scrolling, so the
// palette has ▲ ▼ to move up and down the page: a tap scrolls about two
// thirds of a screen, holding keeps scrolling.
function readerScrollBy(dy, smooth = true) {
  const wrap = document.getElementById("reader-canvas-wrap");
  const behavior = smooth ? "smooth" : "auto";
  if (wrap.scrollHeight > wrap.clientHeight + 2) wrap.scrollBy({ top: dy, behavior });
  else window.scrollBy({ top: dy, behavior });
}
document.querySelectorAll("[data-hl-scroll]").forEach((btn) => {
  const dir = parseInt(btn.dataset.hlScroll, 10);
  let holdTimer = null, repeat = null;
  const stop = () => { clearTimeout(holdTimer); clearInterval(repeat); holdTimer = repeat = null; };
  btn.addEventListener("pointerdown", (e) => {
    e.preventDefault();
    readerScrollBy(dir * Math.round(window.innerHeight * 0.65));
    holdTimer = setTimeout(() => { repeat = setInterval(() => readerScrollBy(dir * 18, false), 16); }, 450);
  });
  ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => btn.addEventListener(ev, stop));
});

// ---- Page scroller (bottom of the reader, and in the full-screen bar) ----
function syncPageScrubbers(num, total) {
  ["reader-scrub", "reader-fs-scrub"].forEach((id) => {
    const r = document.getElementById(id);
    r.max = String(total);
    if (!r.matches(":active")) r.value = String(num);
  });
  ["reader-scrub-input", "reader-fs-input"].forEach((id) => {
    const inp = document.getElementById(id);
    inp.max = String(total);
    if (document.activeElement !== inp) inp.value = String(num);
  });
  document.getElementById("reader-scrub-total").textContent = total;
}

["reader-scrub", "reader-fs-scrub"].forEach((id) => {
  const r = document.getElementById(id);
  // While dragging: show the page it would open; on release: open it.
  r.addEventListener("input", () => {
    const n = parseInt(r.value, 10);
    document.getElementById("reader-scrub-input").value = String(n);
    document.getElementById("reader-fs-input").value = String(n);
    if (readerFullscreen) showFsBar();
  });
  r.addEventListener("change", () => readerGoToPage(parseInt(r.value, 10)));
});

// Jump to page: type a number in the scroller's page box (or the full-screen bar's) and press Go.
["reader-scrub-input", "reader-fs-input"].forEach((id) => {
  const inp = document.getElementById(id);
  const go = () => {
    const total = readerState.pdf ? readerState.pdf.numPages : 1;
    const n = parseInt(inp.value, 10);
    if (!(n >= 1 && n <= total)) {
      inp.value = String(readerState.pageNum);
      return readerToast(`Type a page from 1 to ${total}.`);
    }
    inp.blur();
    if (n !== readerState.pageNum) readerGoToPage(n);
  };
  inp.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); go(); } });
  inp.addEventListener("change", go);
  inp.addEventListener("focus", () => { inp.select(); if (readerFullscreen) showFsBar(); });
});
document.getElementById("reader-fs-exit-top").addEventListener("click", () => setReaderFullscreen(false));

document.getElementById("reader-hl-btn").addEventListener("click", () => setHlMode(!readerHlMode));

// The caret (text node and offset) under a point, inside the page's text layer only.
function caretAt(x, y) {
  let node = null, offset = 0;
  if (document.caretRangeFromPoint) {
    const r = document.caretRangeFromPoint(x, y);
    if (r) { node = r.startContainer; offset = r.startOffset; }
  } else if (document.caretPositionFromPoint) {
    const p = document.caretPositionFromPoint(x, y);
    if (p) { node = p.offsetNode; offset = p.offset; }
  }
  const layer = document.getElementById("reader-text-layer");
  return node && layer.contains(node) && node !== layer ? { node, offset } : null;
}

let hlDrag = null;   // {start: caret}
(() => {
  const wrap = document.getElementById("reader-canvas-wrap");
  const select = (a, b) => {
    const sel = window.getSelection();
    const r = document.createRange();
    r.setStart(a.node, a.offset);
    r.setEnd(b.node, b.offset);
    if (r.collapsed) { r.setStart(b.node, b.offset); r.setEnd(a.node, a.offset); }  // dragged backwards
    sel.removeAllRanges();
    sel.addRange(r);
  };
  wrap.addEventListener("touchstart", (e) => {
    if (!readerHlMode || e.touches.length !== 1) return;
    const t = e.touches[0];
    hlDrag = { start: caretAt(t.clientX, t.clientY), last: null, mark: e.target.closest && e.target.closest("mark[data-hl]") };
    e.preventDefault();
  }, { passive: false });
  wrap.addEventListener("touchmove", (e) => {
    if (!readerHlMode || !hlDrag || e.touches.length !== 1) return;
    e.preventDefault();
    const t = e.touches[0];
    const here = caretAt(t.clientX, t.clientY);
    if (!here) return;
    if (!hlDrag.start) hlDrag.start = here;
    hlDrag.last = here;
    try { select(hlDrag.start, here); } catch (_) {}
  }, { passive: false });
  wrap.addEventListener("touchend", () => {
    if (!readerHlMode || !hlDrag) return;
    const drag = hlDrag;
    hlDrag = null;
    if (!drag.last && drag.mark) return openHighlightMenu(drag.mark);  // a tap on a highlight, not a stroke
    finishHlStroke();
  });
  // A mouse (the website on a computer): drag-select as usual, then it's highlighted on release.
  wrap.addEventListener("mouseup", () => { if (readerHlMode) setTimeout(finishHlStroke, 0); });
})();

function finishHlStroke() {
  const sel = currentSelection();
  if (!sel) return;
  readerSel = sel;
  addHighlight(hlColor);
}
document.getElementById("reader-hl-list").addEventListener("click", (e) => {
  const del = e.target.closest("[data-hl-del]");
  if (del) return deleteHighlight(del.dataset.hlDel);
  const go = e.target.closest("[data-hl-page]");
  if (go) readerGoToPage(parseInt(go.dataset.hlPage, 10));
});
document.getElementById("reader-hl-export").addEventListener("click", async (e) => {
  const btn = e.currentTarget;
  const label = btn.innerHTML;
  btn.disabled = true;
  btn.textContent = IS_WEB ? "Preparing…" : "Sending…";
  try {
    await apiExport(`/api/books/${currentBook.book_id}/highlights/export`, { method: "POST" });
    btn.innerHTML = `${ic("circle-check")} ${IS_WEB ? "Downloaded" : "Sent to your chat"}`;
    setTimeout(() => { btn.innerHTML = label; btn.disabled = false; }, 2500);
  } catch (err) {
    btn.innerHTML = label;
    btn.disabled = false;
    alertMsg(err.message);
  }
});

// --- search in the book ---

async function runBookSearch() {
  const input = document.getElementById("reader-search-input");
  const q = input.value.trim();
  const status = document.getElementById("reader-search-status");
  const box = document.getElementById("reader-search-results");
  if (q.length < 2) return alertMsg("Type at least 2 characters to search.");
  status.textContent = "Searching the book… (the first search in a big book takes a little longer)";
  box.innerHTML = "";
  try {
    const { results, total, pages_with_text } = await api(
      `/api/books/${currentBook.book_id}/search?q=${encodeURIComponent(q)}`
    );
    readerSearchTerm = q;
    if (!pages_with_text) {
      status.textContent = "This book has no searchable text (it looks like scanned images).";
      return;
    }
    status.textContent = total
      ? `${total} match${total === 1 ? "" : "es"}${total > results.length ? ` (showing the first ${results.length})` : ""}`
      : "No matches.";
    box.innerHTML = results
      .map((r) => {
        const s = r.snippet;
        const snip = escapeHtml(s.slice(0, r.start)) + `<mark class="search-hl">${escapeHtml(s.slice(r.start, r.end))}</mark>` + escapeHtml(s.slice(r.end));
        return `<button class="reader-list-main reader-list-row" data-search-page="${Number(r.page)}">` +
          `<span class="reader-list-page">p.${Number(r.page)}</span><span class="reader-list-text">${snip}</span></button>`;
      })
      .join("");
  } catch (e) {
    status.textContent = "";
    alertMsg(e.message);
  }
}
document.getElementById("reader-search-btn").addEventListener("click", () => {
  if (readerOpenPanel("reader-search-panel")) document.getElementById("reader-search-input").focus();
});
document.getElementById("reader-search-go").addEventListener("click", runBookSearch);
document.getElementById("reader-search-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); runBookSearch(); }
});
document.getElementById("reader-search-results").addEventListener("click", (e) => {
  const r = e.target.closest("[data-search-page]");
  if (!r) return;
  const n = parseInt(r.dataset.searchPage, 10);
  if (n === readerState.pageNum) applyReaderMarks();
  else readerGoToPage(n);
});

// --- chapters ---

function renderChaptersPanel() {
  const box = document.getElementById("reader-chapters-list");
  const chapters = (currentBook && currentBook.chapters) || [];
  if (!chapters.length) {
    box.innerHTML = `<p class="muted">This book hasn't been divided into chapters yet. Go back to the book and tap “Divide into chapters”.</p>`;
    return;
  }
  const here = readerState.pageNum;
  let current = -1;
  chapters.forEach((c, i) => { if ((c.start_page || 0) <= here) current = i; });
  box.innerHTML = chapters
    .map(
      (c, i) =>
        `<button class="reader-list-main reader-list-row${i === current ? " is-current" : ""}" data-chapter-page="${Number(c.start_page)}">` +
        `<span class="reader-list-text">${escapeHtml(c.title || `Chapter ${i + 1}`)}</span><span class="reader-list-page">p.${Number(c.start_page)}</span></button>`
    )
    .join("");
}
document.getElementById("reader-chapters-btn").addEventListener("click", () => {
  if (readerOpenPanel("reader-chapters-panel")) renderChaptersPanel();
});
document.getElementById("reader-chapters-list").addEventListener("click", (e) => {
  const c = e.target.closest("[data-chapter-page]");
  if (!c) return;
  readerGoToPage(parseInt(c.dataset.chapterPage, 10));
  document.getElementById("reader-chapters-panel").hidden = true;
});

// --- night reading ---

function readerNightOn() {
  try { return localStorage.getItem("readerNight") === "1"; } catch (_) { return false; }
}
function readerApplyNight() {
  const on = readerNightOn();
  document.getElementById("view-reader").classList.toggle("is-night", on);
  document.getElementById("reader-night-btn").innerHTML = on ? `${ic("sun")}<span>Day</span>` : `${ic("moon")}<span>Night</span>`;
}
document.getElementById("reader-night-btn").addEventListener("click", () => {
  try { localStorage.setItem("readerNight", readerNightOn() ? "0" : "1"); } catch (_) {}
  readerApplyNight();
});
readerApplyNight();

{
  let t = null;
  document.getElementById("ask-book-search").addEventListener("input", (e) => {
    clearTimeout(t);
    t = setTimeout(() => {
      askQuery = e.target.value.trim();
      renderAskLibrary();
    }, 120);
  });
}


// ---------------------------------------------------------------------
// Account: log in with a username and password from the admin (linked to
// this Telegram account), or use the app as a guest with limits. The admin
// manages accounts and reads each one's activity log (accounts.py).
// ---------------------------------------------------------------------

let me = null;  // {tier: admin|account|premium|guest, username, is_admin, full_access, guest?}

function choiceKey() { return "guestChoice"; }
function guestChosen() { try { return localStorage.getItem(choiceKey()) === "1"; } catch (_) { return false; } }
function setGuestChosen(on) { try { on ? localStorage.setItem(choiceKey(), "1") : localStorage.removeItem(choiceKey()); } catch (_) {} }

async function loadMe({ prompt = false } = {}) {
  try {
    me = await api("/api/me");
  } catch (_) {
    return;
  }
  renderAccountUI();
  applyPreferredSpecialty();
  // What the shelf and Ask draw depends on the plan, and may have been drawn before it was known
  if (shelfLoaded) renderMyShelf();
  if (shelfCatalog) renderSpecialtyShelf();
  if (askLib) {
    const usable = new Set(askUsableBooks().map((b) => b.book_id));
    askSelected.forEach((id) => { if (!usable.has(id)) askSelected.delete(id); });
    askPreselect();
    if (!askEditingId) renderAskLibrary();
  }
  if (prompt && me.tier === "guest" && !guestChosen()) openLoginSheet();
  // 🎁 a website guest's free trial: its start (once), or its end with the plans and where to buy (once)
  if (me.promo_message) trialWelcome({ text: me.promo_message });
  else if (me.promo_ended) showPlansSheet(me.promo_ended, "trial_end");
}

function openTelegramUser(username) {
  const url = `https://t.me/${username}`;
  try {
    if (tg && tg.openTelegramLink) return tg.openTelegramLink(url);
  } catch (_) {}
  window.open(url, "_blank", "noopener");
}

// This site's own checkout page (owner, 23 Dec 2026), for the website and inside Telegram alike. In Telegram its launch
// data goes along in the address, so the page (and the way back) still knows who it is.
function openCheckout(plan) {
  let hash = "";
  if (INIT_DATA) {
    hash = "#tgWebAppData=" + encodeURIComponent(INIT_DATA) + "&tgWebAppVersion=" + encodeURIComponent((tg && tg.version) || "7.0") +
      "&tgWebAppPlatform=" + encodeURIComponent((tg && tg.platform) || "unknown");
  }
  location.href = "/checkout" + (plan ? "?plan=" + encodeURIComponent(plan) : "") + hash;
}

// Plans are bought in the checkout page; the sales bot stays as the other way.
function renderBuyButtons() {
  const sb = (me && me.sales_bot) || (plansPublic && plansPublic.sales_bot) || { username: "MedicAccounts_bot", name: "Medic SalesBot" };
  const html = `<button class="btn buy-btn" data-checkout>${ic("globe")}` +
    `<span><b>Buy a plan</b><small>Card, crypto or your country's local method</small></span></button>` +
    `<button class="btn secondary buy-btn" data-buy="${escapeHtml(sb.username)}">${ic("message-circle")}` +
    `<span><b>${escapeHtml(sb.name)}</b><small>@${escapeHtml(sb.username)}</small></span></button>` +
    `<button class="btn secondary buy-btn" data-contact aria-expanded="false">${ic("circle-help")}` +
    `<span><b>Contact us</b><small>Telegram or WhatsApp</small></span></button>` +
    `<div class="contact-ways" data-contact-ways hidden></div>`;
  document.querySelectorAll("[data-buy-buttons]").forEach((box) => (box.innerHTML = html));
  const table = planTableHtml();
  document.querySelectorAll("[data-plan-table]").forEach((box) => (box.innerHTML = table));
}

const PLAN_FEATURE_NAMES = {
  questions: "AI questions", summaries: "Summaries", quizzes: "Quizzes", flashcards: "Flashcard sets",
  interactions: "Interaction checks", books: "Book uploads", cases: "Patient cases",
};

function capText(n) {
  return n == null ? "unlimited" : String(n);
}

// The three plans with prices and limits (me.plans, from config.TIERS).
// choose: the account screen's list, with a button on each plan.
function planTableHtml(choose = false) {
  const plans = (me && me.plans) || (plansPublic && plansPublic.plans) || [];
  if (!plans.length) return "";
  const current = me && me.plan && me.plan.tier;
  const priceText = (prices) => Object.entries(prices)
    .sort((a, b) => Number(a[0]) - Number(b[0]))
    .map(([days, usd]) => `<span><b>$${escapeHtml(String(usd))}</b> ${Number(days) >= 365 ? "1 year" : ((m) => `${m} month${m === 1 ? "" : "s"}`)(Math.round(Number(days) / 30))}</span>`)
    .join("");
  const packs = (me && me.credit_packs) || (plansPublic && plansPublic.credit_packs) || [];
  return plans.map((p) => {
    const extras = [p.multi_book && "ask several books at once"].filter(Boolean);
    const lines = [
      "All the specialty books, to ask and study from",
      `${p.monthly_credits} AI credits a month (about ${Math.floor(p.monthly_credits / 2)} questions or ${Math.floor(p.monthly_credits / 5)} chapter summaries)`,
      `${p.shelf_books == null ? "Unlimited shelf" : `${p.shelf_books} books on the shelf`}`,
      `${p.devices} device${p.devices === 1 ? "" : "s"} at a time`,
    ];
    if (p.daily_cases) lines.splice(2, 0, `${p.daily_cases} patient practice case${p.daily_cases === 1 ? "" : "s"} a day`);
    if (extras.length) lines.push(extras.join(", ").replace(/^./, (x) => x.toUpperCase()));
    return `<div class="plan-card${p.tier === current ? " is-current" : ""}">` +
      `<div class="plan-head"><strong>${escapeHtml(p.label)}</strong>${p.tier === current ? `<span class="acc-tag on">Your plan</span>` : ""}</div>` +
      `<div class="plan-prices">${priceText(p.prices_usd || {})}</div>` +
      `<ul>${lines.map((l) => `<li>${escapeHtml(l)}</li>`).join("")}</ul>${choose ? planPickHtml(p, plans) : ""}</div>`;
  }).join("") +
    `<p class="muted plan-note">Credits refill every month on the day your plan started. At 0, AI pauses until the refill; calculators, dose lookup and your books keep working.</p>` +
    (packs.length ? `<div class="plan-card plan-packs"><div class="plan-head"><strong>Extra credits</strong></div>` +
      `<div class="plan-prices">${packs.map((k) => `<span><b>$${escapeHtml(String(k.price_usd))}</b> ${escapeHtml(String(k.credits))} credits</span>`).join("")}</div>` +
      `<ul><li>Used after your monthly credits</li><li>Don't expire while you have a plan</li></ul>` +
      (choose ? (canAddCredits() ? `<button class="btn" data-buy-plan="credits">Add credits</button>` : `<p class="muted">Extra credits can be added once you have a plan.</p>`) : "") +
      `</div>` : "");
}

// A bought plan that is running (not a trial, not a free account): extra credits count on it, and it isn't replaced by a lower one.
function planRunning() {
  return !!(me && me.username && !me.is_admin && !me.free_account && me.tier === "account");
}
const canAddCredits = planRunning;

function planPickHtml(p, plans) {
  const at = plans.findIndex((x) => x.tier === (me.plan || {}).tier), i = plans.indexOf(p);
  if (planRunning() && i < at) return `<p class="muted">You can move to this plan once your ${escapeHtml(plans[at].label)} plan ends.</p>`;
  const word = planRunning() ? (i === at ? "Renew" : "Upgrade to") : "Buy";
  return `<button class="btn" data-buy-plan="${escapeHtml(p.tier)}">${word} ${escapeHtml(p.label)}</button>`;
}

function fmtCreditDate(ts) {
  return new Date(ts * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", timeZone: "UTC" });
}

function fmtCredits(n) {
  return Number(n || 0).toLocaleString(undefined, { maximumFractionDigits: 0 });
}

// The credit meter: fills as credits are used, refills on resets_at.
function creditMeterHtml(c, opts = {}) {
  if (!c || c.unlimited) return "";
  const pct = Math.max(0, Math.min(100, c.percent || 0));
  const level = pct >= 95 ? " is-crit" : pct >= 80 ? " is-warn" : "";
  const out = c.remaining <= 0;
  return `<div class="credit-meter${level}">` +
    `<div class="credit-top"><span>${ic("sparkles")} ${opts.title || "AI credits this month"}</span><b>${pct}% used</b></div>` +
    `<div class="credit-bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct}"><i style="width:${pct}%"></i></div>` +
    `<div class="credit-sub">${out
      ? (c.refills === false
        ? `AI is paused: your plan ends before the next refill. Extra credits or a renewal let you keep going.`
        : `AI is paused until <b>${escapeHtml(fmtCreditDate(c.resets_at))}</b>. Extra credits let you keep going now.`)
      : `<b>${fmtCredits(c.remaining)}</b> of ${fmtCredits(c.total)} left · about ${c.questions_left} questions`}</div>` +
    `<div class="credit-sub muted">${c.extra ? `Includes ${fmtCredits(c.extra)} extra credits · ` : ""}${c.refills === false
      ? `No refill before your plan ends on ${escapeHtml(fmtCreditDate(c.plan_ends_at))}`
      : `Refills to ${fmtCredits(c.monthly)} on ${escapeHtml(fmtCreditDate(c.resets_at))}`}</div>` +
    `</div>`;
}

// What the user has used of their plan today / this month.
function planUsageHtml(plan) {
  if (!plan || plan.tier === "admin") return "";
  if (plan.credits && !plan.credits.unlimited) {
    const missing = Object.entries(plan.features || {}).filter(([, on]) => !on)
      .map(([f]) => ({ multi_book: "asking several books at once" }[f] || f));
    const caseLimit = (plan.limits || {}).cases;
    const caseRow = caseLimit != null
      ? `<div class="access-card"><div class="access-row${((plan.usage || {}).cases || 0) >= caseLimit ? " is-full" : ""}">${ic("stethoscope")}<span>Patient cases today</span>` +
        `<b>${(plan.usage || {}).cases || 0} / ${caseLimit}</b></div></div>`
      : "";
    return creditMeterHtml(plan.credits) + caseRow +
      (missing.length ? `<p class="muted">Not in your plan: ${escapeHtml(missing.join(", "))}.</p>` : "");
  }
  const rows = Object.entries(plan.limits || {}).map(([f, limit]) => {
    const used = (plan.usage || {})[f] || 0;
    const period = (plan.periods || {})[f];
    const per = period === "month" ? "this month" : period === "week" ? "this week" : "today";
    const full = limit != null && used >= limit;
    return `<div class="access-row${full ? " is-full" : ""}">${ic("activity")}<span>${escapeHtml(PLAN_FEATURE_NAMES[f] || f)} ${per}</span>` +
      `<b>${limit == null ? `${used} · no limit` : `${used} / ${limit}`}</b></div>`;
  });
  const missing = Object.entries(plan.features || {}).filter(([, on]) => !on)
    .map(([f]) => ({ multi_book: "asking several books at once" }[f] || f));
  return `<div class="access-card">${rows.join("")}</div>` +
    (missing.length ? `<p class="muted">Not in your plan: ${escapeHtml(missing.join(", "))}.</p>` : "");
}

function renderLanguageChoice() {
  const langs = (me && me.languages) || ["English"];
  const current = (me && me.language) || "English";
  document.querySelectorAll(".lang-select").forEach((sel) => {
    sel.innerHTML = langs.map((l) => `<option value="${escapeHtml(l)}" ${l === current ? "selected" : ""}>${escapeHtml(l)}</option>`).join("");
  });
  // English only (the server offers one language): no picker at all.
  document.querySelectorAll("[data-lang-box]").forEach((box) => { box.hidden = langs.length < 2; });
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-buy]");
  if (b) openTelegramUser(b.dataset.buy);
  if (e.target.closest("[data-checkout]")) openCheckout();
  const pick = e.target.closest("[data-buy-plan]");
  if (pick) openCheckout(pick.dataset.buyPlan);
  const c = e.target.closest("[data-contact]");
  if (c) toggleContact(c);
  const way = e.target.closest("[data-contact-ways] a");
  if (way && tg && INIT_DATA) {   // inside Telegram its own ways of opening a link
    const wa = way.href.startsWith("https://wa.me/");
    if (wa ? tg.openLink : tg.openTelegramLink) { e.preventDefault(); wa ? tg.openLink(way.href) : tg.openTelegramLink(way.href); }
  }
});

// Contact us: Telegram at once; the WhatsApp number is the shop's (as on the checkout page), so it is asked for.
let contactInfo = null;
async function toggleContact(btn) {
  const box = btn.parentElement.querySelector("[data-contact-ways]");
  box.hidden = !box.hidden;
  btn.setAttribute("aria-expanded", String(!box.hidden));
  if (box.hidden) return;
  await fillContactWays(box);
}

async function fillContactWays(box) {
  const draw = () => {
    const c = contactInfo || {}, name = /^\w{4,32}$/.test(c.telegram || "") ? c.telegram : "uptodate_admin", wa = String(c.whatsapp || "").replace(/\D/g, "");
    box.innerHTML = `<a href="https://t.me/${name}" target="_blank" rel="noopener">Telegram<small>@${name}</small></a>` +
      (wa ? `<a href="https://wa.me/${wa}" target="_blank" rel="noopener">WhatsApp<small>+${wa}</small></a>` : "");
  };
  draw();
  if (contactInfo) return;
  try {
    const r = await fetch("/api/checkout/options");
    if (r.ok) contactInfo = (await r.json()).contact || null;
  } catch (_) { /* Telegram stays */ }
  draw();
}

// ---------------------------------------------------------------------
// Upgrade to keep going: whenever a plan limit is hit (a guest's daily
// questions, uploads in guest
// mode, a feature not in the plan, used-up credits, an ended plan), the
// server's error carries a "limit" code and this sheet lists the plans
// with where to buy them.
// ---------------------------------------------------------------------

let plansSheetMessage = "";

function plansSheetShowing(msg) {
  const sheet = document.getElementById("plans-sheet");
  return !!(sheet && !sheet.hidden && msg && String(msg) === plansSheetMessage);
}

function showPlansSheet(reason, code) {
  const sheet = document.getElementById("plans-sheet");
  if (!sheet || (me && me.is_admin)) return;
  recordVisit("plans");   // 📊 the funnel's "saw plans" (visits.py / funnel.py)
  plansSheetMessage = String(reason || "");
  document.getElementById("plans-reason").textContent = plansSheetMessage ||
    "This needs a plan. Choose one below to keep going.";
  renderBuyButtons();
  // Not signed in to an account (a guest, Telegram or website): logging in may be all it takes.
  const guest = (IS_WEB && !WEB_TOKEN) || !me || me.tier === "guest";
  document.getElementById("plans-login").hidden = !guest || code === "credits";
  sheet.dataset.limit = code || "";
  sheet.hidden = false;
  if (!me) {
    // Not signed in yet (the website's start screen): the plans come from the public list.
    fetch("/api/plans").then((r) => (r.ok ? r.json() : null)).then((p) => {
      if (!p || me) return;
      plansPublic = p;
      renderBuyButtons();
    }).catch(() => {});
  }
}

function closePlansSheet() {
  document.getElementById("plans-sheet").hidden = true;
  plansSheetMessage = "";
}

document.getElementById("plans-ok").addEventListener("click", closePlansSheet);
document.getElementById("plans-close").addEventListener("click", closePlansSheet);
document.getElementById("plans-sheet").addEventListener("click", (e) => {
  if (e.target.id === "plans-sheet") closePlansSheet();
});
document.getElementById("plans-login").addEventListener("click", () => {
  closePlansSheet();
  if (IS_WEB && !WEB_TOKEN && !WEB_GUEST) return;  // already on the login screen
  openLoginSheet();
});

document.querySelectorAll(".lang-select").forEach((sel) => sel.addEventListener("change", async (e) => {
  const language = e.target.value;
  try {
    const r = await api("/api/me/language", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ language }),
    });
    me.language = r.language;
    renderLanguageChoice();
    shelfToast(`AI answers will now be in ${r.language}.`);
  } catch (err) {
    alertMsg(err.message);
    renderLanguageChoice();
  }
}));

function renderSpecialtyChoice() {
  const sel = document.getElementById("account-specialty");
  if (!sel || !me) return;
  const names = me.specialties || [];
  // Which ones have books is known once a specialty list has loaded.
  const catalog = (typeof askLib !== "undefined" && askLib && askLib.specialties) || shelfCatalog || [];
  const stocked = new Set(catalog.filter((x) => x.books.length).map((x) => x.name));
  const opt = (n) => `<option value="${escapeHtml(n)}" ${me.specialty === n ? "selected" : ""}>${escapeHtml(n)}</option>`;
  const empty = stocked.size ? names.filter((n) => !stocked.has(n)) : [];
  sel.innerHTML = `<option value="">— None —</option>` +
    names.filter((n) => !empty.includes(n)).map(opt).join("") +
    (empty.length ? `<optgroup label="${OTHER_SPECIALTIES}">${empty.map(opt).join("")}</optgroup>` : "");
}

// The profile's specialty arrived (or changed): lists not picked by hand yet open on it now.
function applyPreferredSpecialty() {
  if (!shelfSpecChosen && shelfCatalog) {
    const pick = preferredSpecialty(shelfCatalog.map((x) => x.name));
    if (pick && pick !== shelfSpecialty) {
      shelfSpecialty = pick;
      const sel = document.getElementById("shelf-specialty");
      if (sel) sel.value = pick;
      renderSpecialtyShelf();
    }
  }
  if (!askSpecChosen && askLib) {
    const pick = preferredSpecialty(askLib.specialties.map((x) => x.name));
    if (pick && pick !== askSpecialty) {
      askSpecialty = pick;
      renderAskLibrary();
    }
  }
}

document.getElementById("account-specialty").addEventListener("change", async (e) => {
  const value = e.target.value || null;
  try {
    const r = await api("/api/me/specialty", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ specialty: value }),
    });
    me.specialty = r.specialty;
    // A new choice here wins over a pick made in the lists earlier.
    shelfSpecChosen = false;
    askSpecChosen = false;
    applyPreferredSpecialty();
    shelfToast(r.specialty ? `Specialty books will open on ${r.specialty}.` : "No specialty chosen.");
  } catch (err) {
    alertMsg(err.message);
    renderSpecialtyChoice();
  }
});

function renderAccountUI() {
  if (!me) return;
  // The profile button is on every tab (Shelf, Ask, Drugs, Users): all kept the same.
  let html;
  if (me.tier === "guest" || me.web_guest) html = `${ic("log-in")} <span>Log in</span>`;  // a website guest on its trial too
  else if (me.is_admin) html = `${ic("shield-check")} <span>Admin</span>`;
  else if (me.username) html = `${ic("user-check")} <span>${escapeHtml(me.username)}</span>`;
  else html = `${ic("user-check")} <span>${escapeHtml((me.plan && me.plan.label) || "Account")}</span>`;
  document.querySelectorAll("[data-account]").forEach((btn) => {
    btn.innerHTML = html;
    btn.classList.toggle("is-guest", me.tier === "guest" || me.tier === "expired");
  });
  document.getElementById("tab-users").hidden = !me.is_admin;  // User management: the admin's own tab
  const banner = document.getElementById("guest-banner");
  banner.hidden = me.tier !== "guest" && me.tier !== "expired";
  // 🎁 free Basic days (the 3-day trial, or the bonus with an iMD subscription): what it is and the days left
  const promo = document.getElementById("promo-banner");
  if (promo) {
    const p = me.promo;
    promo.hidden = !p;
    if (p) {
      const left = p.days_left === 1 ? "1 day left" : `${p.days_left} days left`;
      document.getElementById("promo-banner-text").textContent = p.kind === "imd_gift"
        ? `Free Basic with your subscription · ${left}` : `Free Basic trial · ${left}`;
    }
  }
  renderSaveWork();
  document.getElementById("guest-banner-kind").textContent = me.free_account ? "Free account" : "Guest mode";
  document.querySelector("#guest-banner [data-open-login]").hidden = !!me.free_account;   // already signed in
  if (me.tier === "expired") {
    document.getElementById("guest-banner-text").textContent = me.access && me.access.kind === "account"
      ? "your access period has ended, so guest limits apply. Contact the admin to extend it"
      : "your Premium has ended, so guest limits apply. Tap your profile to renew";
  }
  if (me.guest) {
    const q = me.guest;
    document.getElementById("guest-banner-text").textContent =
      `${q.questions_left} of ${q.questions_per_day} AI questions left today · no uploads or saving`;
    document.getElementById("guest-limit-q").textContent =
      `${q.questions_per_day} AI questions a day (Drug LookUp, and books still on your shelf)`;
    if (q.interactions_per_week != null) {
      document.getElementById("guest-limit-ix").textContent = `${q.interactions_per_week} drug interaction checks a week`;
    }
  }
}

// The cursor in the username box, with a mouse and keyboard only: on a phone or tablet it would bring up the
// on-screen keyboard by itself, over the logo that plays while the app opens (owner, 27 Dec 2026).
function focusLoginField() {
  if (window.matchMedia("(pointer: coarse)").matches) return;
  setTimeout(() => { if (document.getElementById("signin-free").hidden) document.getElementById("login-user").focus(); }, 50);
}

function openLoginSheet(note) {
  renderBuyButtons();
  renderLanguageChoice();
  const sheet = document.getElementById("login-sheet");
  const loggedIn = !!(me && me.tier !== "guest" && !me.web_guest);
  document.getElementById("login-pane").hidden = loggedIn;
  document.getElementById("account-pane").hidden = !loggedIn;
  const err = document.getElementById("login-error");
  err.hidden = !note;
  err.textContent = note || "";
  document.getElementById("login-leave-guest").hidden = !(IS_WEB && WEB_GUEST && !WEB_TOKEN);
  if (loggedIn) renderAccountPane("me");
  if (IS_WEB) {
    document.getElementById("guest-login-note").textContent =
      "Logging in with your account's username and password unlocks everything.";
  }
  sheet.hidden = false;
  if (!loggedIn) focusLoginField();
}

// ---------------------------------------------------------------------
// The account screen's tabs: My account, My plan, Purchases, Support (owner, 24 Dec 2026)
// ---------------------------------------------------------------------
const byId = (id) => document.getElementById(id);

function renderAccountPane(tab) {
  byId("account-title").textContent = me.is_admin ? "Admin" : me.username ? `Logged in as ${me.username}` : "Premium";
  byId("account-sub").textContent = me.is_admin
    ? "You have full access and manage the accounts."
    : me.free_account
      ? "Your free account: your books and work are saved here. Log in with your username and password on any device."
      : me.username ? "Log in with your username and password on any device." : "Your plan is on this Telegram account.";
  byId("plan-sub").textContent = me.is_admin
    ? "You have full access."
    : me.free_account
      ? "You have a free account. A plan opens the specialty books, more AI and uploading your own books."
      : me.tier === "expired" ? "Your plan has ended, so guest limits apply for now." : "";
  byId("account-access").innerHTML = accessDetailsHtml(me.access);
  const planBox = byId("account-plan");
  planBox.innerHTML = planUsageHtml(me.plan);
  planBox.hidden = !planBox.innerHTML;
  byId("plan-buy").innerHTML = `${ic("sparkles")} ` + (planRunning() ? "Renew or upgrade" : me.tier === "expired" && !me.free_account ? "Renew your plan" : "Buy a plan");
  byId("plan-credits").hidden = !canAddCredits();
  byId("plan-list").innerHTML = planTableHtml(true);
  const sb = me.sales_bot || { username: "MedicAccounts_bot", name: "Medic SalesBot" };
  byId("plan-bot").textContent = `Or buy in Telegram with ${sb.name}`;
  byId("plan-bot").dataset.buy = sb.username;
  document.querySelector('[data-acctab="purchases"]').hidden = !me.username;
  renderMeRows();
  renderSpecialtyChoice();
  byId("account-manage").hidden = !me.is_admin;
  byId("account-logout").hidden = !me.username;
  showAccountTab(tab);
}

function showAccountTab(tab) {
  document.querySelectorAll("[data-acctab]").forEach((b) => {
    const on = b.dataset.acctab === tab;
    b.classList.toggle("is-active", on);
    b.setAttribute("aria-selected", String(on));
  });
  document.querySelectorAll("[data-accpane]").forEach((p) => (p.hidden = p.dataset.accpane !== tab));
  showPlanList(false);
  meChange(null);
  if (tab === "purchases") loadPurchases();
  if (tab === "support") fillContactWays(byId("support-ways"));
}

function showPlanList(on) {
  byId("plan-now").hidden = on;
  byId("plan-choose").hidden = !on;
  document.querySelector("#login-sheet .login-card").scrollTop = 0;
}

function renderMeRows() {
  const box = byId("me-rows"), note = byId("me-note");
  box.hidden = !me.username;
  note.hidden = true;
  if (!me.username) return;
  const row = (what, label, value, action) => `<div class="access-row"><span>${label}</span><b>${escapeHtml(value)}</b>` +
    (me.can_change ? `<button class="link-btn" data-change="${what}" aria-label="${action} ${label.toLowerCase()}">${action}</button>` : "") + `</div>`;
  box.innerHTML = row("username", "Username", me.username, "Change") +
    row("email", "Email", me.email || "None yet", me.email ? "Change" : "Add") +
    row("password", "Password", "••••••••", "Change");
  if (!me.can_change && !me.is_admin) meNote("To change any of these, write to us in Support.");
}

function meNote(text) {
  byId("me-note").textContent = text;
  byId("me-note").hidden = !text;
}

// One change at a time: { what, ticket, step }. step: "ask" (the new value), "code" (sent to the address on the
// account), "new" (a new address proves itself with its own code).
let meState = null;

function meError(text) {
  byId("me-error").textContent = text || "";
  byId("me-error").hidden = !text;
}

function meChange(what) {
  meState = what ? { what, step: "ask", ticket: "" } : null;
  byId("me-change").hidden = !what;
  byId("me-rows").hidden = !!what || !(me && me.username);
  meError("");
  ["me-new", "me-current", "me-code", "me-pass"].forEach((id) => (byId(id).value = ""));
  mePasswordShown(false);
  if (!what) return;
  meNote("");
  if (!me.email && what !== "email") {
    meChange(null);
    return meNote("Add your email address first: the code for this change is sent there.");
  }
  const input = byId("me-new");
  input.type = what === "email" ? "email" : "text";
  input.autocomplete = what === "email" ? "email" : "off";
  input.maxLength = what === "email" ? 200 : 32;
  input.placeholder = what === "email" ? "New email address" : "New username";
  input.setAttribute("aria-label", input.placeholder);
  drawMeChange();
  (what === "password" ? byId("me-go") : input).focus();
}

function drawMeChange(sentTo) {
  const { what, step } = meState, ask = step === "ask";
  byId("me-change-title").textContent = { username: "Change your username", email: me.email ? "Change your email" : "Add your email", password: "Change your password" }[what];
  byId("me-change-hint").textContent = ask
    ? (me.email ? `We send a code to ${me.email} to confirm it's you.` : "We send a code to this address to confirm it's yours.") +
      (what === "username" ? " 3 to 32 letters, numbers, dots, dashes or underscores." : "")
    : (step === "new" && me.email ? "Now confirm the new address. " : "") +
      `We sent a code to ${sentTo}. It works for 10 minutes. If it isn't there, look in the spam folder.` +
      (what === "password" ? " Your other devices are logged out after the change." : "");
  byId("me-new").hidden = !ask || what === "password";
  byId("me-current").hidden = !ask || !!me.email;
  byId("me-code").hidden = ask;
  byId("me-pass").hidden = byId("me-show").hidden = ask || what !== "password";
  byId("me-go").textContent = ask ? "Email me a code" : what === "email" && step === "code" ? "Continue" : "Save";
}

function mePasswordShown(on) {
  byId("me-pass").type = on ? "text" : "password";
  byId("me-show").textContent = on ? "Hide password" : "Show password";
  byId("me-show").setAttribute("aria-pressed", String(on));
}

async function meGo() {
  const state = meState, btn = byId("me-go");
  if (!state || btn.disabled) return;
  let body;
  if (state.step === "ask") {
    const value = byId("me-new").value.trim();
    if (state.what !== "password" && !value) return meError(state.what === "email" ? "Enter your new email address." : "Enter a new username.");
    if (!me.email && !byId("me-current").value) return meError("Enter your password.");
    body = { what: state.what, value, password: byId("me-current").value };
  } else {
    const code = byId("me-code").value.replace(/\s/g, ""), password = byId("me-pass").value;
    if (!/^\d{6}$/.test(code)) return meError("Enter the 6-digit code from the email.");
    if (state.what === "password" && password.length < 8) return meError("Choose a password of 8 characters or more.");
    body = { ticket: state.ticket, code, password };
  }
  btn.disabled = true;
  meError("");
  try {
    const d = await signinPost("/api/account/change", body);
    if (d.done) {
      const word = { username: "username", email: "email address", password: "password" }[d.done];
      me.username = d.username;
      me.email = d.email;
      renderAccountUI();
      byId("account-title").textContent = `Logged in as ${me.username}`;
      if (meState === state) meChange(null);
      renderMeRows();
      meNote(`✓ Your ${word} was changed.` + (d.done === "username" ? " Log in with the new one from now on." : ""));
      return;
    }
    if (meState !== state) return;       // cancelled meanwhile
    state.ticket = d.ticket;
    state.step = d.step;
    byId("me-code").value = "";
    drawMeChange(d.email);
    byId("me-code").focus();
  } catch (e) {
    if (meState === state) meError(e.message);
  } finally {
    btn.disabled = false;
  }
}

async function loadPurchases() {
  const box = byId("purchases-list");
  box.innerHTML = `<p class="muted">Loading…</p>`;
  try {
    const { purchases, partial } = await api("/api/account/purchases");
    box.innerHTML = purchases.length
      ? purchases.map((p) => {
        const when = p.bought_at ? Date.parse(/Z|[+-]\d\d:\d\d$/.test(p.bought_at) ? p.bought_at : p.bought_at + "Z") / 1000 : p.at;
        const small = [when ? fmtDate(when) : "", `Order #${p.order_id}`, p.method || ""].filter(Boolean).join(" · ");
        return `<div class="purchase"><span><b>${escapeHtml(p.title || "Medical Toolkit")}</b><small>${escapeHtml(small)}</small></span>` +
          (p.total != null ? `<b>$${escapeHtml(Number(p.total).toFixed(2))}</b>` : "") + `</div>`;
      }).join("") + (partial ? `<p class="muted">Some details can't be shown right now. Please try again later.</p>` : "")
      : `<p class="muted">No purchases yet. Plans and credits you buy for this account are listed here.</p>`;
  } catch (e) {
    box.innerHTML = `<p class="muted">${escapeHtml(e.message)}</p>`;
  }
}

document.querySelectorAll("[data-acctab]").forEach((b) => b.addEventListener("click", () => showAccountTab(b.dataset.acctab)));
byId("plan-buy").addEventListener("click", () => showPlanList(true));
byId("plan-back").addEventListener("click", () => showPlanList(false));
byId("me-rows").addEventListener("click", (e) => { const b = e.target.closest("[data-change]"); if (b) meChange(b.dataset.change); });
byId("me-go").addEventListener("click", meGo);
byId("me-cancel").addEventListener("click", () => meChange(null));
byId("me-show").addEventListener("click", () => mePasswordShown(byId("me-pass").type === "password"));
["me-new", "me-current", "me-code", "me-pass"].forEach((id) => byId(id).addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  const next = id === "me-new" ? byId("me-current") : id === "me-code" ? byId("me-pass") : null;
  if (next && !next.hidden) next.focus(); else meGo();
}));

function closeLoginSheet() {
  document.getElementById("login-sheet").hidden = true;
}

// The website's "log in first" choice: set when someone leaves guest mode or logs out (they asked for the login
// screen), cleared when they start as a guest again. Without it a first visit starts as a guest at once.
const WEB_LOGIN_WANTED_KEY = "mtk_web_login_wanted";
function webLoginWanted() { try { return localStorage.getItem(WEB_LOGIN_WANTED_KEY) === "1"; } catch (_) { return false; } }
function setWebLoginWanted(on) {
  try { on ? localStorage.setItem(WEB_LOGIN_WANTED_KEY, "1") : localStorage.removeItem(WEB_LOGIN_WANTED_KEY); } catch (_) {}
}

// A new website guest (web_guest.py's cookie): true when the server gave this browser one. Quiet on a refusal (the
// guest caps): the caller shows the login screen instead of a pop-up.
async function startWebGuest() {
  try {
    const res = await fetch("/api/web/guest", { method: "POST", headers: { "X-Web-Guest": "1" } });
    if (!res.ok) return false;
  } catch (_) {
    return false;
  }
  setWebGuest(true);
  setGuestChosen(true);
  setWebLoginWanted(false);
  return true;
}

// The website's login screen: log in, or continue as a guest (web_guest.py);
// it can't be closed until the person has chosen one.
function showWebLogin(note) {
  const sheet = document.getElementById("login-sheet");
  sheet.classList.add("is-web-login");
  document.body.classList.add("needs-login");  // no bug reports before logging in
  if (!document.getElementById("web-login-logo")) {
    const logo = document.createElement("img");
    logo.id = "web-login-logo";
    logo.src = "icons/icon-192.png";
    logo.alt = "";
    document.getElementById("login-pane").prepend(logo);
  }
  document.querySelector("#login-pane > p.muted").textContent =
    "Start free, or log in with your Medical Toolkit username and password.";
  document.getElementById("guest-login-note").textContent =
    "Already have an account? Log in below to unlock everything.";
  // Free first (owner, 20 Dec 2026): the free start and what it gives above the login form.
  const pane = document.getElementById("login-pane");
  const guestBtn = document.getElementById("login-guest");
  guestBtn.innerHTML = "🎁 Start free · 3 days of Basic, no sign-up";
  guestBtn.classList.remove("secondary");
  document.getElementById("guest-free-head").innerHTML =
    "<strong>3 days of Basic free — no sign-up.</strong> Read and highlight your own books, ask them questions, check drug interactions. After that it stays free with:";
  pane.insertBefore(guestBtn, document.getElementById("signin-free"));
  pane.insertBefore(pane.querySelector(".guest-limits"), document.getElementById("signin-free"));
  document.getElementById("login-leave-guest").hidden = true;
  document.getElementById("login-buy").hidden = false;   // Buy a subscription: the checkout page
  renderBuyButtons();
  document.getElementById("account-pane").hidden = true;
  document.getElementById("login-pane").hidden = false;
  const err = document.getElementById("login-error");
  err.hidden = !note;
  err.textContent = note || "";
  sheet.hidden = false;
  focusLoginField();
}

// Free accounts (signup.py): sign up or in with Google or an emailed code. Each way shows once its keys are set.
let signinOptions = { google: false, email: false };
let signinTicket = null;
let signinChoose = null;   // showChooseLogin
const GOOGLE_ERRORS = {
  cancelled: "The Google sign-in was cancelled.",
  expired: "The Google sign-in expired. Please try again.",
  unverified: "Google hasn't confirmed that email address. Use another way to sign in.",
  failed: "Google couldn't confirm the sign-in. Please try again.",
};

async function loadSigninOptions() {
  const code = new URLSearchParams(location.search).get("google_error");   // before the wait: init cleans the address
  try {
    const res = await fetch("/api/web/signin");
    if (res.ok) signinOptions = await res.json();
  } catch (_) { /* the username login still works */ }
  document.getElementById("signin-free").hidden = !(signinOptions.google || signinOptions.email || signinChoose);
  if (signinOptions.google || signinOptions.email) {
    document.getElementById("login-intro").textContent = "Create a free account, log in, or continue as a guest.";
  }
  document.getElementById("signin-google").hidden = !signinOptions.google;
  document.getElementById("signin-email-box").hidden = !signinOptions.email;
  if (code) signinError(GOOGLE_ERRORS[code] || GOOGLE_ERRORS.failed);
  renderSaveWork();
}

// A guest on the free trial: the way to keep what they made.
function renderSaveWork() {
  document.getElementById("save-work").hidden = !(me && me.web_guest && (signinOptions.google || signinOptions.email));
}

function signinError(text) {
  const err = document.getElementById("signin-error");
  err.hidden = !text;
  err.textContent = text || "";
  if (text) err.scrollIntoView({ block: "center" });
}

// A new address: no account yet, the person picks its username and password first (signup.choose_login).
function showChooseLogin(data) {
  signinChoose = data ? data.choose : null;
  document.getElementById("login-pane").classList.toggle("is-choosing", !!data);
  document.getElementById("signin-login-box").hidden = !data;
  document.getElementById("signin-code-box").hidden = true;
  document.getElementById("signin-email-box").hidden = !signinOptions.email;
  document.getElementById("signin-pass").value = "";
  document.getElementById("signin-go").disabled = false;
  signinError("");
  if (!data) return;
  document.getElementById("signin-free").hidden = false;
  document.getElementById("signin-login-note").textContent = `${data.email} is confirmed. You log in to the app with this username and password on every device, so keep them.`;
  document.getElementById("signin-user").focus();
}

async function createChosenLogin() {
  const username = document.getElementById("signin-user").value.trim();
  const password = document.getElementById("signin-pass").value;
  if (!username) return signinError("Choose a username.");
  if (password.length < 8) return signinError("Choose a password of 8 characters or more.");
  const btn = document.getElementById("signin-create");
  if (btn.disabled) return;
  btn.disabled = true;
  signinError("");
  try {
    signedIn(await signinPost("/api/web/choose", { choose: signinChoose, username, password }));
  } catch (e) {
    signinError(e.message);
    btn.disabled = false;
  }
}

function signedIn(data) {
  if (data.choose) return showChooseLogin(data);
  setWebGuest(false);  // the server moved the guest visit's work into the account and dropped its cookie
  setWebLoginWanted(false);
  setWebToken(data.token);
  window.location.replace(afterLogin() || "/webapp/");
}

// Where the checkout page wants the person back after signing in here, once; "" when it didn't send them.
function afterLogin() {
  let next = "";   // set by the checkout page when it sent the person here to sign in
  try { next = sessionStorage.getItem("mtk_after_login") || ""; sessionStorage.removeItem("mtk_after_login"); } catch (_) { /* storage blocked */ }
  return /^\/checkout(\?plan=[a-z]+)?$/.test(next) ? next : "";
}

const signinPost = (path, body) => api(path, {
  method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}),
});

async function finishGoogle() {
  try {
    const data = await signinPost("/api/web/google/finish", { choose: true });
    if (data.choose) showWebLogin();
    signedIn(data);
    return true;
  } catch (e) {
    showWebLogin();
    signinError(e.message);
    return true;
  }
}

async function signinSend() {
  const email = document.getElementById("signin-email").value.trim();
  if (!email) return signinError("Enter your email address.");
  const btn = document.getElementById("signin-send");
  btn.disabled = true;
  signinError("");
  try {
    signinTicket = (await signinPost("/api/web/email/start", { email })).ticket;
    document.getElementById("signin-sent").textContent = `We sent a code to ${email}. It works for 10 minutes. If it isn't there, look in the spam folder.`;
    document.getElementById("signin-email-box").hidden = true;
    document.getElementById("signin-code-box").hidden = false;
    document.getElementById("signin-code").value = "";
    document.getElementById("signin-code").focus();
  } catch (e) {
    signinError(e.message);
  } finally {
    btn.disabled = false;
  }
}

async function signinFinish() {
  const btn = document.getElementById("signin-go");
  if (btn.disabled) return;
  btn.disabled = true;
  signinError("");
  try {
    signedIn(await signinPost("/api/web/email/finish", { choose: true, ticket: signinTicket, code: document.getElementById("signin-code").value }));
  } catch (e) {
    signinError(e.message);
    btn.disabled = false;
  }
}

document.getElementById("signin-create").addEventListener("click", createChosenLogin);
document.getElementById("signin-pass").addEventListener("keydown", (e) => { if (e.key === "Enter") createChosenLogin(); });
document.getElementById("signin-user").addEventListener("keydown", (e) => { if (e.key === "Enter") document.getElementById("signin-pass").focus(); });
document.getElementById("signin-restart").addEventListener("click", () => showChooseLogin(null));
[["signin-show", "signin-pass"], ["forgot-show", "forgot-pass"]].forEach(([btn, input]) => document.getElementById(btn).addEventListener("click", (e) => {
  const p = document.getElementById(input), show = p.type === "password";
  p.type = show ? "text" : "password";
  e.currentTarget.textContent = show ? "Hide password" : "Show password";
  e.currentTarget.setAttribute("aria-pressed", String(show));
}));

// Forgot password: a code to the account's email address, then a new password, and logged in with it (signup.reset_start).
let forgotTicket = null;
function showForgot(on) {
  forgotTicket = null;
  document.getElementById("login-pane").classList.toggle("is-forgot", on);
  document.getElementById("forgot-box").hidden = !on;
  document.getElementById("forgot-ask").hidden = false;
  document.getElementById("forgot-set").hidden = true;
  document.getElementById("forgot-pass").value = document.getElementById("forgot-code").value = "";
  document.getElementById("login-error").hidden = true;
  forgotError("");
  if (on) {
    document.getElementById("forgot-who").value = document.getElementById("login-user").value.trim();
    document.getElementById("forgot-who").focus();
  }
}

function forgotError(text) {
  const err = document.getElementById("forgot-error");
  err.hidden = !text;
  err.textContent = text || "";
}

async function forgotSend() {
  const btn = document.getElementById("forgot-send");
  if (btn.disabled) return;
  btn.disabled = true;
  forgotError("");
  try {
    const d = await signinPost("/api/web/forgot", { who: document.getElementById("forgot-who").value.trim() });
    forgotTicket = d.ticket;
    document.getElementById("forgot-sent").textContent = `We sent a code to ${d.email}. It works for 10 minutes. If it isn't there, look in the spam folder.`;
    document.getElementById("forgot-ask").hidden = true;
    document.getElementById("forgot-set").hidden = false;
    document.getElementById("forgot-code").focus();
  } catch (e) {
    forgotError(e.message);
  } finally {
    btn.disabled = false;
  }
}

async function forgotSave() {
  const code = document.getElementById("forgot-code").value.replace(/\s/g, "");
  const password = document.getElementById("forgot-pass").value;
  if (!/^\d{6}$/.test(code)) return forgotError("Enter the 6-digit code from the email.");
  if (password.length < 8) return forgotError("Choose a password of 8 characters or more.");
  const btn = document.getElementById("forgot-save");
  if (btn.disabled) return;
  btn.disabled = true;
  forgotError("");
  try {
    const { username } = await signinPost("/api/web/forgot", { ticket: forgotTicket, code, password });
    showForgot(false);
    document.getElementById("login-user").value = username;
    document.getElementById("login-pass").value = password;
    await doLogin();
  } catch (e) {
    forgotError(e.message);
  } finally {
    btn.disabled = false;
  }
}

document.getElementById("login-forgot").addEventListener("click", () => showForgot(true));
document.getElementById("forgot-back").addEventListener("click", () => showForgot(false));
document.getElementById("forgot-again").addEventListener("click", () => {
  const who = document.getElementById("forgot-who").value;
  showForgot(true);
  document.getElementById("forgot-who").value = who;
});
document.getElementById("forgot-send").addEventListener("click", forgotSend);
document.getElementById("forgot-save").addEventListener("click", forgotSave);
document.getElementById("forgot-who").addEventListener("keydown", (e) => { if (e.key === "Enter") forgotSend(); });
document.getElementById("forgot-code").addEventListener("keydown", (e) => { if (e.key === "Enter") document.getElementById("forgot-pass").focus(); });
document.getElementById("forgot-pass").addEventListener("keydown", (e) => { if (e.key === "Enter") forgotSave(); });
document.getElementById("signin-send").addEventListener("click", signinSend);
document.getElementById("signin-go").addEventListener("click", signinFinish);
document.getElementById("signin-email").addEventListener("keydown", (e) => { if (e.key === "Enter") signinSend(); });
document.getElementById("signin-code").addEventListener("keydown", (e) => { if (e.key === "Enter") signinFinish(); });
document.getElementById("signin-again").addEventListener("click", () => {
  signinError("");
  document.getElementById("signin-code-box").hidden = true;
  document.getElementById("signin-email-box").hidden = false;
  document.getElementById("signin-email").focus();
});

async function doWebLogin(user, pass) {
  const data = await api("/api/web/login", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username: user, password: pass }),
  });
  setWebGuest(false);  // the server dropped the guest cookie: the account replaces the guest visit
  setWebToken(data.token);
  const next = afterLogin();
  if (next) window.location.replace(next);
  else window.location.reload();  // start the app signed in
}

async function doLogin() {
  const user = document.getElementById("login-user").value.trim();
  const pass = document.getElementById("login-pass").value;
  const err = document.getElementById("login-error");
  if (!user || !pass) {
    err.hidden = false;
    err.textContent = "Enter your username and password.";
    return;
  }
  const btn = document.getElementById("login-go");
  btn.disabled = true;
  err.hidden = true;
  try {
    if (IS_WEB) return await doWebLogin(user, pass);
    await api("/api/account/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: user, password: pass }),
    });
    document.getElementById("login-pass").value = "";
    setGuestChosen(false);
    await loadMe();
    closeLoginSheet();
    alertMsg(`Welcome, ${me && me.username ? me.username : user}! You now have full access.`);
    loadShelf();
    loadAskLibrary({ quiet: true });
  } catch (e) {
    err.hidden = false;
    err.textContent = e.message;
  } finally {
    btn.disabled = false;
  }
}

document.querySelectorAll("[data-account]").forEach((b) => b.addEventListener("click", () => openLoginSheet()));
document.querySelectorAll("[data-open-login]").forEach((b) => b.addEventListener("click", () => openLoginSheet()));
document.querySelector("#shelf-spec-lock [data-library-plans]").addEventListener("click", showLibraryPlans);
document.querySelectorAll("[data-open-plans]").forEach((b) => b.addEventListener("click", () => showPlansSheet("Keep everything after your free days with a plan.")));
document.getElementById("login-go").addEventListener("click", doLogin);
document.getElementById("login-pass").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); doLogin(); } });
document.getElementById("login-user").addEventListener("keydown", (e) => {
  if (e.key === "Enter") { e.preventDefault(); document.getElementById("login-pass").focus(); }
});
document.getElementById("login-guest").addEventListener("click", async () => {
  if (IS_WEB && !WEB_TOKEN && !WEB_GUEST) {
    // The website: the server gives this browser an anonymous guest id (a cookie), then the app starts as a guest.
    const btn = document.getElementById("login-guest");
    const err = document.getElementById("login-error");
    btn.disabled = true;
    err.hidden = true;
    try {
      await api("/api/web/guest", { method: "POST", headers: { "X-Web-Guest": "1" } });
      setWebGuest(true);
      setGuestChosen(true);
      setWebLoginWanted(false);
      window.location.reload();
    } catch (e) {
      if (!e.limit) { err.hidden = false; err.textContent = e.message; }
    } finally {
      btn.disabled = false;
    }
    return;
  }
  setGuestChosen(true);
  closeLoginSheet();
});
document.getElementById("login-leave-guest").addEventListener("click", async () => {
  try { await api("/api/account/logout", { method: "POST" }); } catch (_) { /* the guest visit ends here either way */ }
  setWebLoginWanted(true);  // they asked for the login screen: no new guest start on the reload
  setWebGuest(false);
  setGuestChosen(false);
  window.location.reload();  // back to the login screen
});
document.getElementById("login-close").addEventListener("click", () => {
  if (IS_WEB && !WEB_TOKEN && !WEB_GUEST) return;  // the website can't be used before logging in or choosing guest mode
  if (me && me.tier === "guest") setGuestChosen(true);
  closeLoginSheet();
});
document.getElementById("login-sheet").addEventListener("click", (e) => {
  if (e.target.id === "login-sheet") document.getElementById("login-close").click();
});
document.getElementById("account-logout").addEventListener("click", async () => {
  if (IS_WEB) {
    if (!(await askConfirm("Log out of Medical Toolkit on this device?"))) return;
    try { await api("/api/account/logout", { method: "POST" }); } catch (_) { /* signed out here either way */ }
    setWebLoginWanted(true);  // back to the login screen, not a new guest visit
    setWebToken("");
    window.location.reload();
    return;
  }
  if (!(await askConfirm("Log out? This Telegram account goes back to guest mode until you log in again."))) return;
  try {
    await api("/api/account/logout", { method: "POST" });
  } catch (e) {
    return alertMsg(e.message);
  }
  closeLoginSheet();
  await loadMe();
});
document.getElementById("account-manage").addEventListener("click", () => {
  closeLoginSheet();
  openAccounts();
});

// Guests can't upload: say why before a file is picked, not after.
document.getElementById("btn-add-book").addEventListener("click", (e) => {
  if (me && me.tier === "guest") {
    e.stopImmediatePropagation();
    e.preventDefault();
    uploadNeedsPlan();
  }
}, true);

// --- admin: accounts ---------------------------------------------------

let accList = [];

function fmtWhen(ts) {
  if (!ts) return "never";
  const d = new Date(ts * 1000);
  const mins = Math.round((Date.now() - d.getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins} min ago`;
  if (mins < 48 * 60) return `${Math.round(mins / 60)} h ago`;
  return d.toLocaleDateString();
}

// ---------------------------------------------------------------------
// Access: type, duration and end date (profile sheet and User management)
// ---------------------------------------------------------------------

function fmtDate(ts) {
  return new Date(ts * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

function fmtDays(n) {
  if (n % 365 === 0) return n === 365 ? "1 year" : `${n / 365} years`;
  if (n % 30 === 0 && n < 365) return n === 30 ? "1 month" : `${n / 30} months`;
  if (n === 7) return "1 week";
  return `${n} days`;
}

function daysLeft(ts) {
  return Math.ceil((ts * 1000 - Date.now()) / 86400000);
}

// "Valid until 1 Jan 2027 · 29 days left", or "Ended on …", or "No end date".
function validityText(until) {
  if (!until) return "No end date";
  const left = daysLeft(until);
  if (left <= 0) return `Ended on ${fmtDate(until)}`;
  return `Valid until ${fmtDate(until)} · ${left === 1 ? "1 day" : `${left} days`} left`;
}

// The end-date row: ["Valid until", "27 Dec 2026 · 25 days left"], ["Ended on", …] or no end date.
function untilRow(until) {
  if (!until) return [ic("circle-check"), "Valid until", "No end date"];
  const left = daysLeft(until);
  if (left <= 0) return [ic("circle-alert"), "Ended on", fmtDate(until)];
  return [ic("circle-check"), "Valid until", `${fmtDate(until)} · ${left === 1 ? "1 day" : `${left} days`} left`];
}

function accessDetailsHtml(a) {
  if (!a) return "";
  const rows = [[ic("shield-check"), "Access", a.label]];
  if (a.kind === "account") {
    if (a.days) rows.push([ic("history"), "Duration", `${fmtDays(a.days)}${a.start ? `, from ${fmtDate(a.start)}` : ""}`]);
    rows.push(untilRow(a.until));
  } else if (a.kind === "premium" || a.kind === "expired" || a.kind === "admin") {
    rows.push(untilRow(a.until));
  }
  const ended = a.until && daysLeft(a.until) <= 0;
  return `<div class="access-card${ended ? " is-ended" : ""}">` +
    rows.map(([icon, k, v]) => `<div class="access-row">${icon}<span>${escapeHtml(k)}</span><b>${escapeHtml(v)}</b></div>`).join("") +
    `</div>`;
}

function money(usd) {
  if (!usd) return "$0.00";
  return usd < 0.01 ? "<$0.01" : `$${usd.toFixed(2)}`;
}

async function openAccounts() {
  showView("view-accounts");
  document.getElementById("acc-list-pane").hidden = false;
  document.getElementById("acc-log-pane").hidden = true;
  document.getElementById("acc-created").hidden = true;
  await loadAccounts();
}

let accQuery = "";
let accTiers = [{ tier: "basic", label: "Basic" }, { tier: "pro", label: "Pro" }, { tier: "max", label: "Max" }];

function tierLabel(t) {
  const hit = accTiers.find((x) => x.tier === t);
  return hit ? hit.label : t || "";
}

function fillTierSelects(selected) {
  document.querySelectorAll(".tier-select").forEach((sel) => {
    const keep = sel.id === "acc-tier" ? selected : sel.value || "pro";
    sel.innerHTML = accTiers.map((t) => `<option value="${escapeHtml(t.tier)}" ${t.tier === keep ? "selected" : ""}>${escapeHtml(t.label)}</option>`).join("");
  });
}

function accMatches(a, q) {
  if (!q) return true;
  return [a.username, a.email, a.note].some((v) => v && String(v).toLowerCase().includes(q));
}

// What each plan's customers really cost in the last 30 days vs what the plan sells for.
function renderPlanCosts(pc) {
  const box = document.getElementById("plan-costs");
  if (!box) return;
  if (!pc || !pc.plans) { box.hidden = true; return; }
  const usd = (n) => `$${Number(n || 0).toFixed(2)}`;
  const rows = Object.entries(pc.plans).map(([tier, p]) => {
    const kept = p.price_usd != null ? p.price_usd - p.avg_monthly_usd : null;
    return `<tr><td><b>${escapeHtml(p.label)}</b></td><td>${p.customers}<span class="muted"> (${p.active} used AI)</span></td>` +
      `<td>${usd(p.avg_usd)}</td><td>${usd(p.median_usd)}</td><td>${usd(p.max_usd)}</td><td>${usd(p.avg_monthly_usd)}</td>` +
      `<td>${p.price_usd != null ? `${usd(p.price_usd)} → <b>${usd(kept)}</b>` : "–"}</td></tr>`;
  }).join("");
  box.hidden = false;
  box.innerHTML = `<p><strong>Cost per plan</strong> <span class="muted">(last ${pc.days} days, real AI cost per customer)</span></p>
    <div style="overflow-x:auto;"><table class="plan-cost-table"><thead><tr><th>Plan</th><th>Customers</th><th>Average</th><th>Median</th><th>Highest</th><th>Per month*</th><th>1-month price → you keep</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <p class="muted">*Each customer's cost scaled to a full month by the days they've been on the plan (at least 7). Before payment fees and hosting.</p>`;
}

async function loadAccounts() {
  try {
    const r = await api("/api/admin/accounts");
    accList = r.accounts;
    if (r.tiers && r.tiers.length) accTiers = r.tiers;
    renderPlanCosts(r.plan_costs);
  } catch (e) {
    return alertMsg(e.message);
  }
  fillTierSelects();
  renderNewAccountChoices();
  renderAccountList();
}

function renderAccountList() {
  const q = accQuery.trim().toLowerCase();
  const shown = accList.filter((a) => accMatches(a, q));
  document.getElementById("acc-count").textContent = q ? `${shown.length} of ${accList.length}` : `${accList.length}`;
  document.getElementById("acc-list").innerHTML = shown.length
    ? shown
        .map((a) => {
          const kind = a.access === "paid"
            ? `<span class="acc-tag paid">Premium (self-registered)</span>`
            : a.access === "free" ? `<span class="acc-tag">Free sign-up, no plan</span>`
            : `<span class="acc-tag tier-tag tier-${escapeHtml(a.tier)}">${escapeHtml(tierLabel(a.tier))} · ${a.devices} device${a.devices === 1 ? "" : "s"}</span>`;
          const status = a.disabled
            ? `<span class="acc-tag off">${ic("ban")} Disabled</span>`
            : a.telegram_id
              ? `<span class="acc-tag on">${ic("user-check")} Linked</span>`
              : `<span class="acc-tag">Not logged in yet</span>`;
          const u = escapeHtml(a.username);
          const ended = a.access !== "paid" && a.expires_at && daysLeft(a.expires_at) <= 0;
          const accessLine = a.access === "paid" || a.access === "free" ? "" :
            `<div class="acc-access${ended ? " is-ended" : ""}">${ic("key-round")} ${escapeHtml(validityText(a.expires_at))}${a.access_days ? ` (${escapeHtml(fmtDays(a.access_days))})` : ""}</div>`;
          return `<div class="acc-row" data-acc-open="${u}">
            <div class="acc-head"><strong>${u}</strong>${status}</div>${kind}
            ${a.email ? `<div class="muted acc-meta">${escapeHtml(a.email)}</div>` : ""}
            ${accessLine}
            <div class="acc-cost-line">${ic("activity")} Cost: <b>${money(a.cost_usd)}</b> total · ${money(a.cost_30d_usd)} in the last 30 days</div>
            ${a.credits ? `<div class="acc-credit-line">${creditMeterHtml(a.credits, { title: "Credits this month" })}</div>` : ""}
            <div class="muted acc-meta">${a.note ? escapeHtml(a.note) + " · " : ""}active ${fmtWhen(a.last_active)} · logged in ${fmtWhen(a.last_login)}</div>
            <div class="acc-actions">
              <button class="mini-btn" data-acc-log="${u}">${ic("activity")} Usage &amp; details</button>
              <button class="mini-btn" data-acc-pass="${u}">${ic("key-round")} New password</button>
              ${a.telegram_id ? `<button class="mini-btn" data-acc-unlink="${u}">${ic("unlink")} Unlink</button>` : ""}
              <button class="mini-btn" data-acc-disable="${u}" data-on="${a.disabled ? 0 : 1}">${ic("ban")} ${a.disabled ? "Enable" : "Disable"}</button>
              <button class="mini-btn" data-acc-del="${u}" aria-label="Delete ${u}">${ic("trash-2")}</button>
            </div>
          </div>`;
        })
        .join("")
    : accList.length
      ? `<p class="muted">No user matches “${escapeHtml(accQuery)}”.</p>`
      : `<p class="muted">No users yet. Add the first one above.</p>`;
}

document.getElementById("acc-search").addEventListener("input", (e) => {
  accQuery = e.target.value;
  renderAccountList();
});

document.getElementById("acc-pw-go").addEventListener("click", async () => {
  const input = document.getElementById("acc-pw-input");
  const out = document.getElementById("acc-pw-result");
  const password = input.value;
  if (!password) return alertMsg("Type the password to look for.");
  const btn = document.getElementById("acc-pw-go");
  btn.disabled = true;
  out.textContent = "Checking every account…";
  try {
    const { usernames } = await api("/api/admin/accounts/find-password", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password }),
    });
    out.innerHTML = usernames.length
      ? `Used by: ` + usernames.map((u) => `<button class="mini-btn" data-acc-open-pw="${escapeHtml(u)}">${escapeHtml(u)}</button>`).join(" ")
      : "No account uses that password.";
  } catch (e) {
    out.textContent = e.message;
  } finally {
    btn.disabled = false;
  }
});
document.getElementById("acc-pw-result").addEventListener("click", (e) => {
  const b = e.target.closest("[data-acc-open-pw]");
  if (b) openAccountLog(b.dataset.accOpenPw);
});

function showCreated(username, password, label) {
  const box = document.getElementById("acc-created");
  box.hidden = false;
  box.innerHTML = `<p><strong>${escapeHtml(label)}</strong> Send these to the person; the password isn't shown again.</p>
    <div class="acc-cred"><span>Username</span><code>${escapeHtml(username)}</code></div>
    <div class="acc-cred"><span>Password</span><code>${escapeHtml(password)}</code></div>
    <button class="mini-btn" id="acc-copy">${ic("copy")} Copy both</button>`;
  document.getElementById("acc-copy").addEventListener("click", async () => {
    const text = `Medical Toolkit login\nUsername: ${username}\nPassword: ${password}`;
    try { await navigator.clipboard.writeText(text); alertMsg("Copied."); } catch (_) { alertMsg(text); }
  });
  box.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

// ---- "Add a user": plan, length and extra-credit buttons, with the total ----
const newAcc = { tier: "pro", len: "30", credits: 0 };

function choiceBtn(group, value, title, sub, on) {
  return `<button type="button" class="choice-btn${on ? " is-on" : ""}" role="radio" aria-checked="${on}" data-choice="${group}" data-value="${escapeHtml(String(value))}">` +
    `<strong>${escapeHtml(title)}</strong>${sub ? `<span>${escapeHtml(sub)}</span>` : ""}</button>`;
}

function planPrice(tier, days) {
  const plan = ((me && me.plans) || []).find((p) => p.tier === tier);
  const v = plan && (plan.prices_usd || {})[String(days)];
  return v == null ? null : Number(v);
}

function renderNewAccountChoices() {
  const plans = (me && me.plans) || accTiers;
  if (!plans.some((p) => p.tier === newAcc.tier) && plans.length) newAcc.tier = plans[0].tier;
  document.getElementById("acc-new-tier").innerHTML =
    plans.map((p) => `<option value="${escapeHtml(p.tier)}" ${p.tier === newAcc.tier ? "selected" : ""}>${escapeHtml(p.label)}</option>`).join("");
  document.getElementById("acc-new-plan-choices").innerHTML = plans.map((p) =>
    choiceBtn("tier", p.tier, p.label, p.monthly_credits ? `${p.monthly_credits} credits/mo` : "", p.tier === newAcc.tier)).join("");

  const lens = [["30", "1 month"], ["90", "3 months"]];
  document.getElementById("acc-new-len-choices").innerHTML =
    lens.map(([d, label]) => {
      const price = planPrice(newAcc.tier, d);
      return choiceBtn("len", d, label, price == null ? "" : `$${price}`, newAcc.len === d);
    }).join("") + choiceBtn("len", "other", "Other", "no price", newAcc.len === "other");
  document.getElementById("acc-new-other-row").hidden = newAcc.len !== "other";
  document.getElementById("acc-new-days-custom").hidden = newAcc.len !== "other" || document.getElementById("acc-new-days").value !== "custom";

  const packs = (me && me.credit_packs) || [];
  document.getElementById("acc-new-credit-choices").innerHTML =
    choiceBtn("credits", 0, "None", "", !newAcc.credits) +
    packs.map((k) => choiceBtn("credits", k.credits, `+${k.credits}`, `$${k.price_usd}`, newAcc.credits === k.credits)).join("");

  const planUsd = newAcc.len === "other" ? null : planPrice(newAcc.tier, newAcc.len);
  const pack = packs.find((k) => k.credits === newAcc.credits);
  const label = (plans.find((p) => p.tier === newAcc.tier) || {}).label || newAcc.tier;
  const lenText = newAcc.len === "30" ? "1 month" : newAcc.len === "90" ? "3 months" : "custom length";
  const parts = [`${label}, ${lenText}${planUsd != null ? ` $${planUsd}` : ""}`];
  if (pack) parts.push(`${pack.credits} extra credits $${pack.price_usd}`);
  const total = (planUsd || 0) + (pack ? pack.price_usd : 0);
  document.getElementById("acc-new-total").innerHTML =
    `<span>${escapeHtml(parts.join(" + "))}</span>` +
    (planUsd != null ? `<b>Customer pays $${total}</b>` : `<b>${pack ? `Credits $${pack.price_usd} · plan price not listed` : "Plan price not listed"}</b>`);
}

document.getElementById("acc-list-pane").addEventListener("click", (e) => {
  const b = e.target.closest("[data-choice]");
  if (!b) return;
  const v = b.dataset.value;
  if (b.dataset.choice === "tier") newAcc.tier = v;
  else if (b.dataset.choice === "len") newAcc.len = v;
  else newAcc.credits = Number(v);
  renderNewAccountChoices();
});

document.getElementById("acc-new-days").addEventListener("change", (e) => {
  document.getElementById("acc-new-days-custom").hidden = e.target.value !== "custom";
});

document.getElementById("acc-create").addEventListener("click", async () => {
  const username = document.getElementById("acc-new-user").value.trim();
  const password = document.getElementById("acc-new-pass").value.trim();
  const note = document.getElementById("acc-new-note").value.trim();
  const email = document.getElementById("acc-new-email").value.trim();
  const choice = newAcc.len === "other" ? document.getElementById("acc-new-days").value : newAcc.len;
  let days = null;
  if (choice === "custom") {
    days = parseInt(document.getElementById("acc-new-days-custom").value, 10);
    if (!(days >= 1 && days <= 3650)) return alertMsg("Type the number of days (1 to 3650).");
  } else if (choice !== "unlimited") {
    days = parseInt(choice, 10);
  }
  if (!username) return alertMsg("Type a username first.");
  try {
    const r = await api("/api/admin/accounts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password: password || null, note, email, days, tier: newAcc.tier, extra_credits: newAcc.credits || 0 }),
    });
    ["acc-new-user", "acc-new-pass", "acc-new-note", "acc-new-email", "acc-new-days-custom"].forEach((id) => (document.getElementById(id).value = ""));
    const planName = tierLabel(newAcc.tier);
    showCreated(r.username, r.password, `Account created: ${planName}${days ? `, ${fmtDays(days)}` : ", no end date"}` +
      (r.extra_credits ? `, +${r.extra_credits} extra credits.` : "."));
    newAcc.credits = 0;
    renderNewAccountChoices();
    loadAccounts();
  } catch (e) {
    alertMsg(e.message);
  }
});

document.getElementById("acc-list").addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b) {
    const row = e.target.closest("[data-acc-open]");
    if (row) openAccountLog(row.dataset.accOpen);
    return;
  }
  const post = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
  try {
    if (b.dataset.accLog) return openAccountLog(b.dataset.accLog);
    if (b.dataset.accPass) {
      if (!(await askConfirm(`Give ${b.dataset.accPass} a new password? The old one stops working.`))) return;
      const r = await post(`/api/admin/accounts/${encodeURIComponent(b.dataset.accPass)}/password`);
      showCreated(b.dataset.accPass, r.password, "New password set.");
    } else if (b.dataset.accUnlink) {
      if (!(await askConfirm(`Unlink ${b.dataset.accUnlink} from its Telegram account? It can then be logged into again (from any Telegram account).`))) return;
      await post(`/api/admin/accounts/${encodeURIComponent(b.dataset.accUnlink)}/unlink`);
    } else if (b.dataset.accDisable) {
      await post(`/api/admin/accounts/${encodeURIComponent(b.dataset.accDisable)}/disable`, { disabled: b.dataset.on === "1" });
    } else if (b.dataset.accDel) {
      if (!(await askConfirm(`Delete the account ${b.dataset.accDel} and its log? Its Telegram account goes back to guest mode.`))) return;
      await api(`/api/admin/accounts/${encodeURIComponent(b.dataset.accDel)}`, { method: "DELETE" });
    }
    loadAccounts();
  } catch (err) {
    alertMsg(err.message);
  }
});

async function openAccountLog(username) {
  let data;
  try {
    data = await api(`/api/admin/accounts/${encodeURIComponent(username)}/log`);
  } catch (e) {
    return alertMsg(e.message);
  }
  document.getElementById("acc-list-pane").hidden = true;
  document.getElementById("acc-log-pane").hidden = false;
  document.getElementById("acc-log-title").textContent = username;
  accLogUser = username;
  const acct = data.account || {};
  document.getElementById("acc-log-account").innerHTML =
    `<div class="kv">` +
    `<span>Email</span><b>${escapeHtml(acct.email || "–")}</b>` +
    `<span>Telegram</span><b>${acct.telegram_id ? "Linked" : "Not linked"}</b>` +
    `<span>Created</span><b>${acct.created ? fmtDate(acct.created) : "–"}</b>` +
    (acct.note ? `<span>Note</span><b>${escapeHtml(acct.note)}</b>` : "") +
    `</div>`;
  const isPaid = acct.access === "paid";
  document.getElementById("acc-access-info").innerHTML = isPaid
    ? `<p class="muted">Registered by its owner after an older in-bot purchase: access follows that purchase.</p>`
    : acct.access === "free" ? `<p class="muted">Signed up on the website: no plan yet (guest limits after the free days). Adding days gives it one.</p>`
    : accessDetailsHtml({ kind: "account", label: `${tierLabel(acct.tier)} plan (given by you)`, until: acct.expires_at, start: acct.access_start || acct.created, days: acct.access_days });
  document.querySelectorAll("#acc-log-pane [data-access-mode]").forEach((b) => (b.hidden = isPaid));
  document.getElementById("acc-access-days").parentElement.hidden = isPaid;
  fillTierSelects(acct.tier);
  document.querySelector("#acc-log-pane .acc-tier-row").hidden = isPaid;
  document.getElementById("acc-budget").innerHTML =
    (isPaid ? "" : `<p class="muted">${escapeHtml(tierLabel(acct.tier))} plan · ${acct.devices} device${acct.devices === 1 ? "" : "s"} at a time</p>`) +
    creditMeterHtml(data.credits, { title: "Credits this month" });
  const packSel = document.getElementById("acc-credits-amount");
  if (packSel && !packSel.options.length) {
    packSel.innerHTML = ((me && me.credit_packs) || []).map((k) => `<option value="${k.credits}">+${k.credits} credits ($${k.price_usd} pack)</option>`).join("") +
      `<option value="custom">Other amount…</option>`;
  }
  const c = data.costs || { total_usd: 0, calls: 0, by_feature: {} };
  const feats = Object.entries(c.by_feature || {});
  const maxUsd = Math.max(0.0001, ...feats.map(([, v]) => v.usd));
  document.getElementById("acc-cost").innerHTML =
    `<div class="stat-grid">` +
    `<div class="stat-card"><span>Total cost</span><strong>${money(c.total_usd)}</strong></div>` +
    `<div class="stat-card"><span>Last 30 days</span><strong>${money(c.last_30d_usd)}</strong></div>` +
    `<div class="stat-card"><span>AI calls</span><strong>${c.calls}</strong></div>` +
    `</div>` +
    (feats.length
      ? `<div class="cost-rows">` + feats.map(([k, v]) =>
          `<div class="cost-row"><span class="cost-name">${escapeHtml(featureLabel(k))}</span>` +
          `<span class="cost-bar"><i style="width:${Math.max(2, Math.round((v.usd / maxUsd) * 100))}%"></i></span>` +
          `<b>${money(v.usd)}</b><span class="muted cost-calls">${v.calls}×</span></div>`).join("") + `</div>`
      : `<p class="muted">No AI use recorded yet.</p>`) +
    `<p class="muted">Estimated from the AI services' own token counts.${c.since ? ` Recorded since ${fmtDate(c.since)}.` : ""}</p>`;
  const s = data.stats;
  const card = (label, value, warn) => `<div class="stat-card${warn ? " warn" : ""}"><span>${escapeHtml(label)}</span><strong>${escapeHtml(String(value ?? "–"))}</strong></div>`;
  const maxDay = Math.max(1, ...s.per_day.map(([, n]) => n));
  document.getElementById("acc-log-stats").innerHTML =
    `<div class="stat-grid">` +
    card("Requests (24 h)", s.requests_24h) + card("Requests (7 days)", s.requests_7d) + card("All requests", s.requests) +
    card("AI calls", s.ai_calls_total) + card("Errors (7 days)", s.errors_7d, s.errors_7d > 0) + card("Server errors", s.server_errors, s.server_errors > 0) +
    card("Typical response", s.median_ms != null ? `${s.median_ms} ms` : "–") + card("Logins", s.logins) +
    card("Failed logins", s.failed_logins, s.failed_logins > 0) +
    `</div>` +
    (s.per_day.length
      ? `<p class="stat-label">Requests per day (last 14 days)</p><div class="day-bars">` +
        s.per_day.map(([d, n]) => `<div class="day-bar" title="${d}: ${n}"><i style="height:${Math.round((n / maxDay) * 100)}%"></i><span>${d.slice(8)}</span></div>`).join("") +
        `</div>`
      : "") +
    (Object.keys(s.ai_calls).length
      ? `<p class="stat-label">AI use</p><div class="kv">` + Object.entries(s.ai_calls).map(([k, v]) => `<span>${escapeHtml(k)}</span><b>${v}</b>`).join("") + `</div>`
      : "") +
    (s.top_endpoints.length
      ? `<p class="stat-label">Most used</p><div class="kv">` + s.top_endpoints.map(([k, v]) => `<span><code>${escapeHtml(k)}</code></span><b>${v}</b>`).join("") + `</div>`
      : "") +
    `<p class="muted">Logged since ${s.since ? new Date(s.since * 1000).toLocaleString() : "–"}.</p>`;
  const row = (e) => {
    const when = new Date(e.ts * 1000).toLocaleString();
    if (e.kind === "api") {
      const bad = e.s >= 400;
      return `<div class="acc-event${bad ? " bad" : ""}"><span class="ev-when">${when}</span>` +
        `<span class="ev-what"><b>${e.s}</b> ${escapeHtml(e.m)} <code>${escapeHtml(e.p)}</code> · ${e.ms} ms</span>` +
        (e.err ? `<span class="ev-err">${escapeHtml(e.err)}</span>` : "") + `</div>`;
    }
    const labels = { login: "Logged in", logout: "Logged out", login_failed: "Wrong password", login_refused: "Login refused (linked elsewhere)",
      created: "Account created", registered: "Registered after paying", tier_changed: "Plan changed", password_reset: "Password reset", unlinked: "Unlinked by admin", disabled: "Disabled", enabled: "Enabled" };
    return `<div class="acc-event${/failed|refused/.test(e.kind) ? " bad" : ""}"><span class="ev-when">${when}</span>` +
      `<span class="ev-what">${escapeHtml(labels[e.kind] || e.kind)}${e.telegram_id ? ` · Telegram ${Number(e.telegram_id)}` : ""}</span></div>`;
  };
  document.getElementById("acc-log-errors").innerHTML = data.errors.length ? data.errors.map(row).join("") : `<p class="muted">No errors.</p>`;
  document.getElementById("acc-log-events").innerHTML = data.events.length ? data.events.slice(0, 150).map(row).join("") : `<p class="muted">Nothing yet.</p>`;
  window.scrollTo(0, 0);
}

let accLogUser = null;

// Cost log feature names -> what the admin reads.
function featureLabel(f) {
  const names = {
    ask_ai: "Ask a book", ask_ai_multi: "Ask your books", drug_qa: "Drug LookUp", lexidrug_qa: "Lexicomp",
    interaction_analysis: "Interactions", chapter_summary: "Summaries", book_summary: "Book summaries",
    chapter_quiz: "Quizzes", quiz: "Quizzes", mnemonics: "Mnemonics", flashcards: "Flashcards",
    chapter_split: "Chapter division", chapter_ai: "Chapter tools", book_indexing: "Book indexing (search)",
    query_embedding: "Search (questions)", rerank: "Search ranking", reader_explain: "Explain (reader)",
    medical_check: "Medical-book check", question_translation: "Translations", ui_translation: "Translations",
    name_resolver: "Drug name matching", case_create: "Patient cases (new)", case_turn: "Patient cases (messages)",
    case_feedback: "Patient cases (feedback)", patient_review: "Patients (dose review)",
  };
  return names[f] || f.replace(/_/g, " ").replace(/^./, (x) => x.toUpperCase());
}

document.querySelectorAll("#acc-log-pane [data-access-mode]").forEach((b) => {
  b.addEventListener("click", async () => {
    if (!accLogUser) return;
    const mode = b.dataset.accessMode;
    const days = parseInt(document.getElementById("acc-access-days").value, 10);
    const what = mode === "unlimited" ? "remove the end date of" : mode === "extend" ? `extend by ${fmtDays(days)}` : `restart for ${fmtDays(days)} from today`;
    if (!(await askConfirm(`${what.charAt(0).toUpperCase() + what.slice(1)} ${mode === "unlimited" ? accLogUser + "'s access" : "the access of " + accLogUser}?`))) return;
    try {
      await api(`/api/admin/accounts/${encodeURIComponent(accLogUser)}/access`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode, days }),
      });
      openAccountLog(accLogUser);
    } catch (e) {
      alertMsg(e.message);
    }
  });
});

document.getElementById("acc-tier-set").addEventListener("click", async () => {
  if (!accLogUser) return;
  const tier = document.getElementById("acc-tier").value;
  if (!(await askConfirm(`Move ${accLogUser} to the ${tierLabel(tier)} plan?`))) return;
  try {
    await api(`/api/admin/accounts/${encodeURIComponent(accLogUser)}/tier`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tier }),
    });
    openAccountLog(accLogUser);
  } catch (e) {
    alertMsg(e.message);
  }
});

document.getElementById("acc-credits-add").addEventListener("click", async () => {
  if (!accLogUser) return;
  let credits = document.getElementById("acc-credits-amount").value;
  if (credits === "custom") {
    credits = window.prompt(`Extra credits to add to ${accLogUser} (negative to take back):`, "100");
    if (credits == null || !String(credits).trim()) return;
  }
  if (!(await askConfirm(`Add ${credits} extra credits to ${accLogUser}?`))) return;
  try {
    await api(`/api/admin/accounts/${encodeURIComponent(accLogUser)}/credits`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ credits: Number(credits) }),
    });
    openAccountLog(accLogUser);
  } catch (e) {
    alertMsg(e.message);
  }
});

document.getElementById("acc-email-edit").addEventListener("click", async () => {
  if (!accLogUser) return;
  const email = window.prompt(`Email for ${accLogUser} (leave empty to remove):`, "");
  if (email === null) return;
  try {
    await api(`/api/admin/accounts/${encodeURIComponent(accLogUser)}/email`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email }),
    });
    openAccountLog(accLogUser);
  } catch (e) {
    alertMsg(e.message);
  }
});

document.getElementById("acc-log-back").addEventListener("click", () => {
  document.getElementById("acc-log-pane").hidden = true;
  document.getElementById("acc-list-pane").hidden = false;
  loadAccounts();
});

loadMe({ prompt: true });
setTimeout(() => recordVisit("open"), 800);   // 📊 after Telegram's sign-in data had a moment to arrive

// ---------------------------------------------------------------------
// Report a problem: the bug button on every screen
// ---------------------------------------------------------------------
// The report carries what the customer typed, up to two pictures (the
// screen they were on, captured here, and a screenshot of their own), and
// where it happened: screen, book, page, app version, recent errors.

const recentErrors = [];
function noteError(msg) {
  recentErrors.push(`${new Date().toISOString().slice(11, 19)} ${String(msg).slice(0, 160)}`);
  if (recentErrors.length > 6) recentErrors.shift();
}
window.addEventListener("error", (e) => noteError(e.message || "script error"));
window.addEventListener("unhandledrejection", (e) => noteError((e.reason && e.reason.message) || e.reason || "promise rejected"));

let bugCapture = null;   // Blob: the screen they were on
let bugShot = null;      // Blob: their own screenshot

function currentViewId() {
  const v = document.querySelector("section.view:not([hidden])");
  return v ? v.id : "";
}

function bugContext() {
  const view = currentViewId();
  const ctx = {
    screen: view.replace("view-", ""),
    app: (document.querySelector('script[src^="app.js"]') || {}).getAttribute?.("src") || "",
    platform: tg ? `telegram-${tg.platform} ${tg.version || ""}` : IS_WEB ? "website" : "browser",
    size: `${window.innerWidth}x${window.innerHeight}`,
    device: navigator.userAgent.slice(0, 140),
  };
  if (currentBook && (view === "view-reader" || view === "view-book")) {
    ctx.book = `${currentBook.title || ""} (${currentBook.book_id})`;
    if (view === "view-reader") {
      ctx.page = readerState.pageNum;
      ctx.zoom = Math.round((readerState.zoomFactor || 1) * 100) + "%";
    }
  }
  if (view === "view-ask" && askSpecialty) ctx.specialty = askSpecialty;
  if (recentErrors.length) ctx.errors = recentErrors.join(" | ");
  return ctx;
}

function loadHtml2Canvas() {
  if (window.html2canvas) return Promise.resolve(window.html2canvas);
  return new Promise((resolve, reject) => {
    const sc = document.createElement("script");
    sc.src = "vendor/html2canvas-pro-1.5.8.min.js";
    sc.onload = () => resolve(window.html2canvas);
    sc.onerror = reject;
    document.head.appendChild(sc);
  });
}

// The visible part of the screen, as a JPEG.
async function captureScreen() {
  const h2c = await loadHtml2Canvas();
  const canvas = await h2c(document.body, {
    x: window.scrollX, y: window.scrollY, width: window.innerWidth, height: window.innerHeight,
    scale: Math.min(window.devicePixelRatio || 1, 1.5), useCORS: true, logging: false,
    ignoreElements: (el) => el.id === "bug-btn" || el.id === "bug-sheet",
  });
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.82));
}

// A phone screenshot can be several MB: shrink it to at most 1600 px.
function shrinkImage(file) {
  return new Promise((resolve) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      const scale = Math.min(1, 1600 / Math.max(img.width, img.height));
      const c = document.createElement("canvas");
      c.width = Math.round(img.width * scale);
      c.height = Math.round(img.height * scale);
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      URL.revokeObjectURL(url);
      c.toBlob((b) => resolve(b || file), "image/jpeg", 0.85);
    };
    img.onerror = () => { URL.revokeObjectURL(url); resolve(file); };
    img.src = url;
  });
}

function showBugImage(which, blob) {
  const box = document.getElementById(which === "capture" ? "bug-capture-box" : "bug-shot-box");
  const img = document.getElementById(which === "capture" ? "bug-capture-img" : "bug-shot-img");
  if (img.src && img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
  if (blob) img.src = URL.createObjectURL(blob);
  box.hidden = !blob;
  document.getElementById("bug-attach").hidden = !!bugShot;
}

async function openBugSheet() {
  const btn = document.getElementById("bug-btn");
  btn.disabled = true;
  bugShot = null;
  bugCapture = null;
  try { bugCapture = await captureScreen(); } catch (_) { bugCapture = null; }  // the report works without it
  btn.disabled = false;
  document.getElementById("bug-text").value = "";
  document.getElementById("bug-error").hidden = true;
  showBugImage("capture", bugCapture);
  showBugImage("shot", null);
  document.getElementById("bug-sheet").hidden = false;
  setTimeout(() => document.getElementById("bug-text").focus(), 60);
}

function closeBugSheet() {
  document.getElementById("bug-sheet").hidden = true;
}

async function sendBugReport() {
  const text = document.getElementById("bug-text").value.trim();
  const err = document.getElementById("bug-error");
  if (!text && !bugShot) {
    err.textContent = "Describe the problem (or add a screenshot) first.";
    err.hidden = false;
    return;
  }
  const fd = new FormData();
  fd.append("text", text);
  fd.append("context", JSON.stringify(bugContext()));
  if (bugShot) fd.append("screenshot", bugShot, "screenshot.jpg");
  if (bugCapture) fd.append("capture", bugCapture, "screen.jpg");
  const send = document.getElementById("bug-send");
  send.disabled = true;
  try {
    await api("/api/bug-report", { method: "POST", body: fd });
    closeBugSheet();
    alertMsg("Thank you! Your report was sent. We'll look into it.");
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
  } finally {
    send.disabled = false;
  }
}

document.getElementById("bug-btn").addEventListener("click", openBugSheet);

// Feedback and suggestions, from the profile sheet: a note to the team.
function openFeedbackSheet() {
  document.getElementById("feedback-text").value = "";
  document.getElementById("feedback-error").hidden = true;
  document.getElementById("feedback-sheet").hidden = false;
  setTimeout(() => document.getElementById("feedback-text").focus(), 60);
}
function closeFeedbackSheet() {
  document.getElementById("feedback-sheet").hidden = true;
}
async function sendFeedback() {
  const text = document.getElementById("feedback-text").value.trim();
  const err = document.getElementById("feedback-error");
  if (text.length < 3) {
    err.textContent = "Write your feedback or suggestion first.";
    err.hidden = false;
    return;
  }
  const send = document.getElementById("feedback-send");
  send.disabled = true;
  try {
    await api("/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, kind: document.getElementById("feedback-kind").value }),
    });
    closeFeedbackSheet();
    alertMsg("Thank you! Your message was sent to the team.");
  } catch (e) {
    err.textContent = e.message;
    err.hidden = false;
  } finally {
    send.disabled = false;
  }
}
document.querySelectorAll("[data-feedback]").forEach((b) => b.addEventListener("click", openFeedbackSheet));
document.getElementById("feedback-send").addEventListener("click", sendFeedback);
document.getElementById("feedback-cancel").addEventListener("click", closeFeedbackSheet);
document.getElementById("feedback-close").addEventListener("click", closeFeedbackSheet);
document.getElementById("feedback-sheet").addEventListener("click", (e) => { if (e.target.id === "feedback-sheet") closeFeedbackSheet(); });
document.getElementById("bug-send").addEventListener("click", sendBugReport);
document.getElementById("bug-cancel").addEventListener("click", closeBugSheet);
document.getElementById("bug-close").addEventListener("click", closeBugSheet);
document.getElementById("bug-sheet").addEventListener("click", (e) => { if (e.target.id === "bug-sheet") closeBugSheet(); });
document.getElementById("bug-attach").addEventListener("click", () => document.getElementById("bug-file").click());
document.getElementById("bug-file").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  e.target.value = "";
  if (!f) return;
  bugShot = await shrinkImage(f);
  showBugImage("shot", bugShot);
});
document.querySelector("#bug-sheet .bug-shots").addEventListener("click", (e) => {
  const x = e.target.closest("[data-bug-drop]");
  if (!x) return;
  if (x.dataset.bugDrop === "capture") { bugCapture = null; showBugImage("capture", null); }
  else { bugShot = null; showBugImage("shot", null); }
});


// ---------------------------------------------------------------------
// Work that keeps going in the background
// ---------------------------------------------------------------------
// Summaries, quizzes, flashcards and chapter division run on the server,
// whatever the app does meanwhile. Leaving the screen (or the app) only
// stops the drawing: reopening the screen picks the job up again, and a
// job that finishes while the user is elsewhere is announced with a banner
// that opens its result.

const watchedJobs = new Map();  // "bookId|type" -> is its screen showing right now
const JOB_SEEN_STORE = "mt_jobs_seen";
let jobCheckTimer = null;

function jobsSeen() {
  try { return JSON.parse(localStorage.getItem(JOB_SEEN_STORE) || "{}") || {}; } catch (_) { return {}; }
}

function markJobSeen(bookId, type, finishedAt) {
  try {
    const seen = jobsSeen();
    seen[`${bookId}|${type}`] = Math.max(finishedAt || 0, Date.now() / 1000);
    const keys = Object.keys(seen);
    if (keys.length > 200) keys.sort((a, b) => seen[a] - seen[b]).slice(0, keys.length - 200).forEach((k) => delete seen[k]);
    localStorage.setItem(JOB_SEEN_STORE, JSON.stringify(seen));
  } catch (_) { /* private mode: the banner may just show again */ }
}

function jobTypeLabel(type) {
  if (type.startsWith("summary:")) {
    const p = type.split(":");
    return p[1] === "book" ? "Book summary" : p[1] === "pages" ? `Summary of pages ${p[2].replace("-", "–")}` : "Chapter summary";
  }
  return { quiz: "Quiz", flashcards: "Flashcards", case: "Patient case", chapters: "Chapter division", send_chapters: "Chapter files", index: "Preparing for questions" }[type] || "Your request";
}

function jobBanner() {
  let b = document.getElementById("job-banner");
  if (!b) {
    b = document.createElement("div");
    b.id = "job-banner";
    b.hidden = true;
    document.body.appendChild(b);
  }
  return b;
}

async function checkBackgroundJobs() {
  clearTimeout(jobCheckTimer);
  if (!me || me.tier === "guest") return;
  let jobs;
  try {
    ({ jobs } = await api("/api/jobs"));
  } catch (_) {
    return;
  }
  const seen = jobsSeen();
  const ready = jobs.filter((j) => j.status !== "running"
    && (j.finished_at || 0) > (seen[`${j.book_id}|${j.type}`] || 0)
    && !(watchedJobs.get(`${j.book_id}|${j.type}`) || (() => false))());
  if (jobs.some((j) => j.status === "running")) jobCheckTimer = setTimeout(checkBackgroundJobs, 8000);
  const b = jobBanner();
  if (!ready.length) { b.hidden = true; return; }
  const j = ready[0];
  const ok = j.status === "done";
  b.innerHTML = `
    <span class="job-banner-text">${ok ? ic("circle-check") : ic("circle-alert")}
      <span><strong>${escapeHtml(jobTypeLabel(j.type))} ${ok ? "is ready" : "failed"}</strong> · ${escapeHtml(j.title || "")}
      ${ready.length > 1 ? `<span class="muted"> (+${ready.length - 1} more)</span>` : ""}</span></span>
    <button class="btn small" id="job-banner-open">${ok ? "Open" : "See why"}</button>
    <button class="mini-btn" id="job-banner-close" title="Dismiss">✕</button>`;
  b.hidden = false;
  document.getElementById("job-banner-open").onclick = () => { b.hidden = true; openJobResult(j); };
  document.getElementById("job-banner-close").onclick = () => {
    markJobSeen(j.book_id, j.type, j.finished_at);
    checkBackgroundJobs();
  };
}

async function openJobResult(j) {
  markJobSeen(j.book_id, j.type, j.finished_at);
  if (!currentBook || currentBook.book_id !== j.book_id || document.getElementById("view-book").hidden) {
    if (!(await openBook(j.book_id))) return;
  }
  if (jobAction(j.type) && j.type !== "chapters") {
    resumeJobType = j.type;  // marked as seen above, so the menu is told which result to show
    document.querySelector(`.action-btn[data-action="${jobAction(j.type)}"]`).click();
  } else if (j.type === "chapters") {
    await openBook(j.book_id);  // fresh chapter list
    handleChapters();
  } else if (j.status === "error") alertMsg(j.error || "Something went wrong.");
  else shelfToast("Done: check your chat with the bot.");
  // The menus above pick the finished job up themselves (resumeBookJob).
  checkBackgroundJobs();
}

// A menu just opened: show a job of this kind that is still running or
// finished while the user was away, instead of an empty form.
async function resumeBookJob(prefix) {
  const book = currentBook;
  const myPanel = panelSeq;
  const wanted = resumeJobType;
  resumeJobType = null;
  let jobs;
  try {
    ({ jobs } = await api(`/api/jobs?book_id=${encodeURIComponent(book.book_id)}`));
  } catch (_) {
    return;
  }
  if (currentBook !== book || panelSeq !== myPanel) return;
  const seen = jobsSeen();
  const j = jobs.find((x) => wanted && x.type === wanted && x.type.startsWith(prefix)) || jobs.find((x) => x.type.startsWith(prefix)
    && (x.status === "running" || (x.finished_at || 0) > (seen[`${x.book_id}|${x.type}`] || 0)));
  if (!j) return;
  if (j.status === "error") {
    markJobSeen(j.book_id, j.type, j.finished_at);
    const box = document.getElementById(prefix === "case" ? "case-result" : prefix === "quiz" ? "quiz-result" : prefix === "flashcards" ? "flash-gen-result" : "summarize-result");
    if (box) box.innerHTML = `<p class="error-text">${escapeHtml(jobTypeLabel(j.type))}: ${escapeHtml(j.error || "Something went wrong.")}</p>`;
    return;
  }
  if (j.type.startsWith("summary:")) followSummaryJob(j.type);
  else if (j.type === "quiz") followQuizJob();
  else if (j.type === "case") {
    if (j.status === "running") followCaseJob();
    else markJobSeen(j.book_id, j.type, j.finished_at);  // the new case is already in the list shown
  } else if (j.type === "flashcards") {
    if (j.status === "running") followFlashcardJob();
    else markJobSeen(j.book_id, j.type, j.finished_at);  // the cards are already in the deck shown
  }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) { checkBackgroundJobs(); refreshBookJobs(); }
});
setTimeout(checkBackgroundJobs, 2500);


// ---------------------------------------------------------------------
// Searchable specialty lists
// ---------------------------------------------------------------------
// With every specialty listed, a plain dropdown is a long scroll. Tapping
// one of these lists opens a sheet with a search box instead; picking sets
// the real <select> and fires its usual "change", so nothing else changes.

const SEARCHABLE_SELECTS = ["shelf-specialty", "ask-specialty", "account-specialty", "rec-specialty"];

function openSelectSearch(sel) {
  const sheet = document.createElement("div");
  sheet.className = "sheet-backdrop sel-search-backdrop";
  sheet.innerHTML = `
    <div class="sel-search-sheet" role="dialog" aria-label="Choose a specialty">
      <div class="sel-search-head">
        <input type="search" class="sel-search-input" placeholder="Search specialties…" autocomplete="off" />
        <button class="mini-btn sel-search-close" title="Close">✕</button>
      </div>
      <div class="sel-search-list"></div>
    </div>`;
  document.body.appendChild(sheet);
  const input = sheet.querySelector(".sel-search-input");
  const list = sheet.querySelector(".sel-search-list");
  const close = () => sheet.remove();
  const options = Array.from(sel.options).map((o) => ({
    value: o.value, text: o.textContent, group: o.parentNode.tagName === "OPTGROUP" ? o.parentNode.label : "",
  }));
  const draw = () => {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    const hits = options.filter((o) => words.every((w) => o.text.toLowerCase().includes(w)));
    let group = "";
    list.innerHTML = hits.length
      ? hits.map((o) => {
          const head = o.group && o.group !== group ? `<p class="sel-search-group">${escapeHtml(o.group)}</p>` : "";
          group = o.group;
          return head + `<button class="sel-search-item${o.value === sel.value ? " is-current" : ""}${o.group ? " is-soon" : ""}" data-v="${escapeHtml(o.value)}" dir="auto">${escapeHtml(o.text)}</button>`;
        }).join("")
      : `<p class="muted sel-search-empty">No specialty matches “${escapeHtml(input.value)}”.</p>`;
  };
  draw();
  input.addEventListener("input", draw);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); const first = list.querySelector(".sel-search-item"); if (first) first.click(); }
    if (e.key === "Escape") close();
  });
  list.addEventListener("click", (e) => {
    const item = e.target.closest(".sel-search-item");
    if (!item) return;
    close();
    if (sel.value !== item.dataset.v) {
      sel.value = item.dataset.v;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
    }
  });
  sheet.querySelector(".sel-search-close").addEventListener("click", close);
  sheet.addEventListener("click", (e) => { if (e.target === sheet) close(); });
  // Only a long list needs the keyboard straight away.
  if (options.length > 12) setTimeout(() => input.focus(), 50);
}

SEARCHABLE_SELECTS.forEach((id) => {
  const sel = document.getElementById(id);
  if (!sel) return;
  const wrap = document.createElement("span");
  wrap.className = "sel-search-wrap";
  sel.parentNode.insertBefore(wrap, sel);
  wrap.appendChild(sel);
  const cover = document.createElement("button");
  cover.type = "button";
  cover.className = "sel-search-cover";
  cover.setAttribute("aria-label", "Choose a specialty");
  wrap.appendChild(cover);
  cover.addEventListener("click", () => {
    if (sel.disabled || sel.hidden || !sel.options.length) return;
    openSelectSearch(sel);
  });
  // The cover follows the list's own visibility and enabled state.
  const sync = () => {
    wrap.hidden = sel.hidden;
    cover.disabled = sel.disabled;
  };
  new MutationObserver(sync).observe(sel, { attributes: true, attributeFilter: ["hidden", "disabled"] });
  sync();
});


// =====================================================================
// Patient case practice (beta): the AI plays a patient built from one
// chapter (case_practice.py). The diagnosis stays on the server until the
// student commits to one.
// =====================================================================

let caseLevel = "student";
let caseOpen = null;      // the case on screen (public view)
let caseBusy = false;

// "Counts as one of your 3 patient cases a day (Pro plan)." -- from config.TIERS daily_cases.
function caseAllowanceText() {
  const plan = me && me.plan;
  if (!plan || plan.tier === "admin") return "";
  const limit = (plan.limits || {}).cases;
  if (limit == null) return "";
  if (!limit) return "Patient cases come with the Basic, Pro and Max plans.";
  return `Counts as one of your ${limit} patient case${limit === 1 ? "" : "s"} a day (${plan.label} plan).`;
}

async function handleCaseMenu() {
  const chapters = currentBook.chapters || [];
  if (!chapters.length) {
    panel(`<p>${noChaptersText("practise a patient case")}</p>`);
    return;
  }
  caseOpen = null;
  if (window.CaseVoice) window.CaseVoice.close();
  caseLevel = "student";
  panel(`
    <p class="case-intro"><span class="beta-badge">BETA</span> Meet a patient built from a chapter of this book. Take the history,
      examine, order tests, then give your diagnosis and plan and get feedback against the book.</p>
    <p><strong>Chapter:</strong></p>
    <select id="case-chapter" class="ask-select">${chapters.map((c, i) => `<option value="${i}">${escapeHtml(c.title)}</option>`).join("")}</select>
    <p><strong>Level:</strong></p>
    <div class="diff-row">
      <button class="diff-btn selected" data-level="student">Student: typical presentation</button>
      <button class="diff-btn" data-level="resident">Resident: with distractors</button>
    </div>
    <div style="margin-top:12px;"><button class="btn" id="case-start">${ic("stethoscope")} Meet the patient</button></div>
    <p class="muted">${escapeHtml(caseAllowanceText())} Works best on clinical chapters.</p>
    <div id="case-result"></div>
    <div id="case-list"></div>
  `);
  document.querySelectorAll("#book-panel [data-level]").forEach((b) => b.addEventListener("click", () => {
    caseLevel = b.dataset.level;
    document.querySelectorAll("#book-panel [data-level]").forEach((x) => x.classList.toggle("selected", x === b));
  }));
  document.getElementById("case-start").addEventListener("click", startCase);
  resumeBookJob("case");
  loadCaseList();
}

async function loadCaseList() {
  const book = currentBook;
  const myPanel = panelSeq;
  let data;
  try {
    data = await api(`/api/books/${book.book_id}/cases`);
  } catch (_) {
    return;
  }
  const box = document.getElementById("case-list");
  if (currentBook !== book || panelSeq !== myPanel || !box) return;
  if (!data.cases.length) { box.innerHTML = ""; return; }
  box.innerHTML = `<p><strong>Your cases:</strong></p>` + data.cases.map((c) => `
    <div class="check-row case-row" data-case="${c.id}">
      <span class="check-title"><strong>${escapeHtml(c.patient.name)}, ${escapeHtml(c.patient.age)}</strong>
        <br><span class="muted">${escapeHtml(c.chapter_title)} · ${c.finished
          ? `${escapeHtml(c.diagnosis || "")}${c.score != null ? ` · ${c.score}/100` : ""}`
          : `in progress, ${c.turns} ${c.turns === 1 ? "turn" : "turns"}`}</span></span>
      <button class="mini-btn" data-open>${c.finished ? "Review" : "Continue"}</button>
      <button class="mini-btn" data-pdf title="Save as PDF">${ic("file-text")}</button>
      <button class="mini-btn" data-del title="Delete this case">${ic("trash-2")}</button>
    </div>`).join("");
  box.onclick = async (e) => {
    const row = e.target.closest("[data-case]");
    if (!row) return;
    const pdfBtn = e.target.closest("[data-pdf]");
    if (pdfBtn) return exportCase(pdfBtn, row.dataset.case);
    if (e.target.closest("[data-del]")) {
      if (!(await askConfirm("Delete this case?"))) return;
      try { await api(`/api/cases/${row.dataset.case}`, { method: "DELETE" }); } catch (err) { return alertMsg(err.message); }
      loadCaseList();
    } else if (e.target.closest("[data-open]")) {
      openCase(row.dataset.case);
    }
  };
}

async function startCase() {
  const result = document.getElementById("case-result");
  result.innerHTML = `<p class="spinner-line">${ic("hourglass")} Preparing your patient…</p>`;
  try {
    await api(`/api/books/${currentBook.book_id}/case`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chapter_index: parseInt(document.getElementById("case-chapter").value, 10), level: caseLevel }),
    });
  } catch (e) {
    result.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }
  followCaseJob();
}

function followCaseJob() {
  const result = document.getElementById("case-result");
  if (result && !result.querySelector(".spinner-line")) {
    result.innerHTML = `<p class="spinner-line">${ic("hourglass")} Preparing your patient…</p>`;
  }
  addJobFooter(result, "case", "You can leave this screen: the case will be waiting in “Your cases”.");
  pollJob(currentBook.book_id, "case", {
    onCancelled: () => showCancelled("case-result"),
    onDone: (c) => renderCase(c),
    onError: (msg) => {
      const r = document.getElementById("case-result");
      if (r) r.innerHTML = `<p class="error-text">${escapeHtml(msg)}</p>`;
    },
  });
}

async function openCase(caseId) {
  const book = currentBook;
  const myPanel = panelSeq;
  let c;
  try {
    c = await api(`/api/cases/${caseId}`);
  } catch (e) {
    alertMsg(e.message);
    return;
  }
  if (currentBook !== book || panelSeq !== myPanel) return;
  renderCase(c);
}

function caseMsgHtml(m) {
  const who = m.role === "student" ? "You" : m.role === "patient" ? (caseOpen.patient.name || "Patient") : "Finding";
  return `<div class="case-msg case-${m.role}"><span class="case-who">${escapeHtml(who)}</span><div dir="auto">${escapeHtml(m.text)}</div></div>`;
}

// Same "send to the Telegram chat" route as the other PDF exports.
async function exportCase(btn, caseId) {
  btn.disabled = true;
  try {
    await apiExport(`/api/cases/${caseId}/export`, { method: "POST" });
    exportDone("Sent! Check your Telegram chat with this bot for the PDF.");
  } catch (e) {
    alertMsg("Couldn't export: " + e.message);
  } finally {
    btn.disabled = false;
  }
}

function renderCase(c) {
  caseOpen = c;
  caseBusy = false;
  const head = `
    <div class="case-top">
      <button class="link-btn" id="case-back">${ic("chevron-left")} Cases</button>
      <button class="mini-btn" id="case-pdf">${ic("file-text")} Save as PDF</button>
    </div>
    <div class="case-card">
      <div class="case-avatar">${ic("user")}</div>
      <div><strong>${escapeHtml(c.patient.name)}</strong>, ${escapeHtml(c.patient.age)}, ${escapeHtml(c.patient.sex)}
        <br><span class="muted">${escapeHtml(c.setting)}</span></div>
    </div>`;
  const thread = `<div id="case-thread" class="case-thread">
      <div class="case-msg case-patient"><span class="case-who">${escapeHtml(c.patient.name)}</span><div dir="auto">${escapeHtml(c.opening)}</div></div>
      ${c.messages.map(caseMsgHtml).join("")}
    </div>`;
  if (c.finished) {
    panel(head + thread + caseFeedbackHtml(c));
    document.getElementById("case-read").addEventListener("click", () => openReader(c.start_page));
    document.getElementById("case-new").addEventListener("click", handleCaseMenu);
  } else {
    panel(head + thread + `
      <div class="case-chips">
        <button class="chip-btn" data-say="What are the vital signs?">Vital signs</button>
        <button class="chip-btn" data-say="I perform a general physical examination.">Examine</button>
        <button class="chip-btn" data-fill="I examine the ">Examine a system…</button>
        <button class="chip-btn" data-fill="I order ">Order a test…</button>
      </div>
      <div class="drug-input-row case-input-row">
        <textarea id="case-input" class="drug-input" rows="1" maxlength="600" placeholder="Ask the patient, examine, or order a test"></textarea>
        <button class="btn" id="case-send" title="Send">${ic("send")}</button>
      </div>
      <p class="muted" id="case-turns"></p>
      <button class="btn" id="case-diagnose">${ic("circle-check")} Give my diagnosis</button>
      <div id="case-answer" hidden>
        <p><strong>Your diagnosis:</strong></p>
        <input id="case-dx" class="drug-input case-wide" maxlength="400" placeholder="e.g. Acute pancreatitis" />
        <p><strong>Your management plan:</strong></p>
        <textarea id="case-plan" class="drug-input case-wide" rows="4" maxlength="1500" placeholder="Immediate treatment, further tests, follow-up"></textarea>
        <div><button class="btn" id="case-submit">Submit and see feedback</button>
          <button class="btn secondary" id="case-cancel">Keep asking</button></div>
      </div>
      <div id="case-result"></div>`);
    caseTurnsLeft(c.turns_left);
    const input = document.getElementById("case-input");
    document.getElementById("case-send").addEventListener("click", () => sendCaseMessage(input.value));
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendCaseMessage(input.value); }
    });
    document.querySelectorAll("#book-panel .chip-btn").forEach((b) => b.addEventListener("click", () => {
      if (b.dataset.say) return sendCaseMessage(b.dataset.say);
      input.value = b.dataset.fill;
      input.focus();
    }));
    document.getElementById("case-diagnose").addEventListener("click", () => {
      document.getElementById("case-answer").hidden = false;
      document.getElementById("case-diagnose").hidden = true;
      document.getElementById("case-dx").focus();
    });
    document.getElementById("case-cancel").addEventListener("click", () => {
      document.getElementById("case-answer").hidden = true;
      document.getElementById("case-diagnose").hidden = false;
    });
    document.getElementById("case-submit").addEventListener("click", submitCase);
  }
  document.getElementById("case-back").addEventListener("click", handleCaseMenu);
  const t = document.getElementById("case-thread");
  if (!c.finished && t.lastElementChild) t.lastElementChild.scrollIntoView({ block: "nearest" });
  attachCaseVoice(c);
}

function caseTurnsLeft(n) {
  const el = document.getElementById("case-turns");
  if (!el) return;
  el.textContent = n > 5 ? "" : n > 0 ? `${n} ${n === 1 ? "turn" : "turns"} left in this case.` : "No turns left: give your diagnosis.";
  const out = n <= 0;
  ["case-input", "case-send", "case-mic"].forEach((id) => { const b = document.getElementById(id); if (b) b.disabled = out; });
  document.querySelectorAll("#book-panel .chip-btn").forEach((b) => { b.disabled = out; });
}

// 🎙 Voice (voice.js), a private trial: only the admin's app gets `voice_cases`, and only then is the script loaded.
let caseVoiceLoad = null;
function attachCaseVoice(c) {
  if (!me || !me.voice_cases) return;
  caseVoiceLoad = caseVoiceLoad || new Promise((done, failed) => {
    const s = document.createElement("script");
    s.src = "voice.js?v=1";
    s.onload = done;
    s.onerror = failed;
    document.head.appendChild(s);
  });
  caseVoiceLoad.then(() => { if (caseOpen === c && document.getElementById("case-thread")) window.CaseVoice.attach(c, me.voice_cases); })
    .catch(() => { caseVoiceLoad = null; });
}

async function sendCaseMessage(text) {
  text = (text || "").trim();
  if (!text || caseBusy || !caseOpen) return;
  const c = caseOpen;
  const thread = document.getElementById("case-thread");
  const input = document.getElementById("case-input");
  caseBusy = true;
  if (window.CaseVoice) window.CaseVoice.stopPlaying();
  input.value = "";
  thread.insertAdjacentHTML("beforeend", caseMsgHtml({ role: "student", text }) +
    `<div class="case-msg case-patient case-typing" id="case-typing"><span class="case-who">…</span></div>`);
  thread.lastElementChild.scrollIntoView({ block: "nearest" });
  let out;
  try {
    out = await api(`/api/cases/${c.id}/message`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
  } catch (e) {
    caseBusy = false;
    if (caseOpen !== c || !document.getElementById("case-typing")) return;
    document.getElementById("case-typing").remove();
    thread.lastElementChild.remove();  // the message that wasn't answered
    input.value = text;
    alertMsg(e.message);
    return;
  }
  caseBusy = false;
  if (caseOpen !== c || !document.getElementById("case-typing")) return;
  c.messages.push({ role: "student", text }, out.message);
  document.getElementById("case-typing").outerHTML = caseMsgHtml(out.message);
  if (window.CaseVoice) window.CaseVoice.answered(thread, out.message.role === "patient");
  thread.lastElementChild.scrollIntoView({ block: "nearest" });
  caseTurnsLeft(out.turns_left);
}

async function submitCase() {
  if (caseBusy || !caseOpen) return;
  const c = caseOpen;
  const diagnosis = document.getElementById("case-dx").value.trim();
  const plan = document.getElementById("case-plan").value.trim();
  if (!diagnosis && !(await askConfirm("Finish without a diagnosis? The answer will be shown."))) return;
  const result = document.getElementById("case-result");
  caseBusy = true;
  document.getElementById("case-submit").disabled = true;
  result.innerHTML = `<p class="spinner-line">${ic("hourglass")} Reviewing your consultation…</p>`;
  let done;
  try {
    done = await api(`/api/cases/${c.id}/finish`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ diagnosis, plan }),
    });
  } catch (e) {
    caseBusy = false;
    if (caseOpen !== c || !document.getElementById("case-submit")) return;
    document.getElementById("case-submit").disabled = false;
    result.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }
  caseBusy = false;
  if (caseOpen !== c || !document.getElementById("case-submit")) return;
  renderCase(done);
  const fb = document.getElementById("case-feedback");
  if (fb) fb.scrollIntoView({ block: "start" });
}

function caseFeedbackHtml(c) {
  const f = c.feedback;
  const verdict = { correct: ["Correct diagnosis", "ok"], partly: ["Partly correct", "warn"], incorrect: ["Not the diagnosis", "bad"] }[f.verdict];
  const list = (title, items) => items && items.length
    ? `<p><strong>${title}</strong></p><ul class="case-list">${items.map((t) => `<li dir="auto">${escapeHtml(t)}</li>`).join("")}</ul>` : "";
  return `
    <div id="case-feedback" class="calc-result tone-${verdict[1]} case-feedback">
      <div class="calc-res-row is-main"><span class="calc-res-label">${verdict[0]}</span>
        ${f.score != null ? `<span class="calc-res-value"><strong>${f.score}</strong> / 100</span>` : ""}</div>
      <p><strong>Diagnosis:</strong> <span dir="auto">${escapeHtml(f.true_diagnosis)}</span></p>
      ${c.answer && c.answer.diagnosis ? `<p class="muted">You said: <span dir="auto">${escapeHtml(c.answer.diagnosis)}</span></p>` : ""}
      ${f.diagnosis_comment ? `<p dir="auto">${escapeHtml(f.diagnosis_comment)}</p>` : ""}
      ${list("What you did well", f.did_well)}
      ${list("What was missed", f.missed)}
      ${f.plan_comment ? `<p><strong>Your plan</strong></p><p dir="auto">${escapeHtml(f.plan_comment)}</p>` : ""}
      <p><strong>Management in the book</strong></p><div dir="auto">${richText(f.management)}</div>
      ${list("Differentials", f.differentials)}
      ${list("Learning points", f.teaching_points)}
    </div>
    <div style="margin-top:12px;">
      <button class="btn" id="case-read"${currentBook && readingOff(currentBook.book_id) ? " hidden" : ""}>${ic("book-open")} Read the chapter (p. ${c.start_page})</button>
      <button class="btn secondary" id="case-new">${ic("plus")} New case</button>
    </div>
    <p class="muted">Written by AI from “${escapeHtml(c.chapter_title)}”. Check anything important against the book.</p>`;
}


// =====================================================================
// Patients (Drugs > Patients): a medication list per patient, checked on
// every change (patients.py). Fixed-rule alerts are free and automatic;
// "Full review" adds the AI's reading of each dose against the reference.
// =====================================================================

let ptList = null;        // {patients, limit, can_add, max_drugs}
let ptState = null;       // the open patient: {patient, alerts, kidney, unresolved, review, reasons}
let ptSeq = 0;            // only the newest request may redraw
let ptBusy = false;
const PT_SEV = ["contraindicated", "major", "moderate", "minor", "possible"];
const PT_SEV_LABEL = { contraindicated: "Contraindicated", major: "Major", moderate: "Moderate", minor: "Minor", possible: "To check" };
const PT_TYPE = { interaction: "Interaction", renal: "Kidney", hepatic: "Liver", pregnancy: "Pregnancy", age: "Age",
  allergy: "Allergy", disease: "Diagnosis", dose: "Dose", complaint: "Complaint" };

function ptView() { return document.getElementById("pt-view"); }

async function openPatients() {
  if (ptState) return;  // a patient is open: leave it as it is
  const mine = ++ptSeq;
  try {
    ptList = await api("/api/patients");
  } catch (e) {
    if (mine === ptSeq) ptView().innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }
  if (mine === ptSeq) renderPatientList();
}

function ptCountsHtml(counts) {
  return PT_SEV.filter((s) => counts && counts[s])
    .map((s) => `<span class="ix-badge ix-${s}" title="${PT_SEV_LABEL[s]}">${counts[s]}</span>`).join(" ");
}

function renderPatientList() {
  ptState = null;
  const rows = ptList.patients.map((p) => `
    <button class="pt-row" data-pt="${p.id}">
      <span class="case-avatar">${ic("user")}</span>
      <span class="pt-row-main"><strong dir="auto">${escapeHtml(p.label)}</strong>
        <span class="muted">${[p.age != null ? `${p.age} y` : "", p.sex === "F" ? "female" : p.sex === "M" ? "male" : "",
          `${p.drugs} ${p.drugs === 1 ? "drug" : "drugs"}`].filter(Boolean).join(" · ")}</span>
        ${p.diagnoses.length ? `<span class="muted" dir="auto">${escapeHtml(p.diagnoses.slice(0, 3).join(", "))}</span>` : ""}</span>
      <span class="pt-row-counts">${ptCountsHtml(p.counts) || (p.drugs ? `<span class="pt-clear">${ic("circle-check")}</span>` : "")}</span>
    </button>`).join("");
  ptView().innerHTML = `
    <p class="muted pt-intro">Keep a patient's complaints, diagnoses and drugs together. The list is checked every time you change it:
      interactions, kidney and liver dosing, pregnancy, age, allergies and diagnoses.</p>
    ${rows || `<p class="pt-empty">No patients yet.</p>`}
    <div class="pt-actions">
      <button class="btn" id="pt-add" ${ptList.can_add ? "" : "disabled"}>${ic("plus")} Add a patient</button>
    </div>
    ${ptList.can_add ? "" : `<p class="muted">A list can hold ${ptList.limit} patients. Delete one to add another.</p>`}
    <p class="muted pt-privacy">${ic("lock")} Use initials or a nickname, never a full name or ID number. Only you can see your patients.</p>`;
}

function ptFormHtml(p) {
  const v = (x) => (x == null ? "" : escapeHtml(String(x)));
  return `
    <button class="link-btn" id="pt-form-cancel">${ic("chevron-left")} Back</button>
    <h2 class="calc-title">${p.id ? "Patient details" : "New patient"}</h2>
    <label class="calc-field"><span class="calc-label">Label</span>
      <input class="calc-num" id="pf-label" maxlength="24" value="${v(p.label)}" placeholder="Initials or nickname, e.g. A.S. bed 4" />
      <span class="calc-hint">No full names or ID numbers.</span></label>
    <div class="pt-grid">
      <label class="calc-field"><span class="calc-label">Age (years)</span><input class="calc-num" id="pf-age" inputmode="decimal" value="${v(p.age)}" /></label>
      <label class="calc-field"><span class="calc-label">Weight (kg)</span><input class="calc-num" id="pf-weight" inputmode="decimal" value="${v(p.weight)}" /></label>
    </div>
    <div class="calc-field"><span class="calc-label">Sex</span>
      <div class="calc-opts" id="pf-sex">
        <button type="button" class="calc-opt${p.sex === "M" ? " is-on" : ""}" data-v="M">Male</button>
        <button type="button" class="calc-opt${p.sex === "F" ? " is-on" : ""}" data-v="F">Female</button>
      </div></div>
    <label class="calc-check" id="pf-preg-row" ${p.sex === "F" ? "" : "hidden"}><input type="checkbox" id="pf-pregnant" ${p.pregnant ? "checked" : ""} />
      <span class="calc-check-text">Pregnant</span></label>
    <label class="calc-field"><span class="calc-label">Serum creatinine</span>
      <span class="calc-num-row"><input class="calc-num" id="pf-cr" inputmode="decimal" value="${v(p.cr)}" placeholder="optional" />
        <select class="calc-unit" id="pf-cr-unit"><option ${p.cr_unit !== "µmol/L" ? "selected" : ""}>mg/dL</option><option ${p.cr_unit === "µmol/L" ? "selected" : ""}>µmol/L</option></select></span>
      <span class="calc-hint">With age, sex and weight it gives the kidney function that doses are checked against.</span></label>
    <label class="calc-field"><span class="calc-label">Liver</span>
      <select class="calc-unit pt-wide" id="pf-liver">
        <option value="">No impairment</option>
        ${["A", "B", "C"].map((c) => `<option value="${c}" ${p.liver === c ? "selected" : ""}>Cirrhosis, Child-Pugh ${c}</option>`).join("")}
      </select></label>
    <label class="calc-field"><span class="calc-label">Allergies</span>
      <input class="calc-num" id="pf-allergies" value="${v((p.allergies || []).join(", "))}" placeholder="e.g. penicillin, sulfa" />
      <span class="calc-hint">Separate with commas.</span></label>
    <div class="pt-actions"><button class="btn" id="pt-form-save">${p.id ? "Save" : "Create patient"}</button></div>
    <div id="pt-form-error"></div>`;
}

function showPatientForm(p) {
  ptView().innerHTML = ptFormHtml(p);
  let sex = p.sex || null;
  document.getElementById("pf-sex").addEventListener("click", (e) => {
    const b = e.target.closest(".calc-opt");
    if (!b) return;
    sex = b.dataset.v;
    document.querySelectorAll("#pf-sex .calc-opt").forEach((x) => x.classList.toggle("is-on", x === b));
    document.getElementById("pf-preg-row").hidden = sex !== "F";
  });
  document.getElementById("pt-form-cancel").addEventListener("click", () => (p.id ? renderPatient() : backToPatientList()));
  document.getElementById("pt-form-save").addEventListener("click", async () => {
    const val = (id) => document.getElementById(id).value.trim();
    const body = Object.assign({}, p, {
      label: val("pf-label"), age: val("pf-age"), weight: val("pf-weight"), sex,
      pregnant: sex === "F" && document.getElementById("pf-pregnant").checked,
      cr: val("pf-cr"), cr_unit: val("pf-cr-unit"), liver: val("pf-liver") || null, allergies: val("pf-allergies"),
    });
    const btn = document.getElementById("pt-form-save");
    btn.disabled = true;
    try {
      if (p.id) {
        await savePatient(body);
      } else {
        const made = await api("/api/patients", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
        await loadPatient(made.patient.id);
      }
    } catch (e) {
      btn.disabled = false;
      const err = document.getElementById("pt-form-error");
      if (err) err.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    }
  });
}

function backToPatientList() {
  ptState = null;
  ptView().innerHTML = `<p class="muted">Loading…</p>`;
  openPatients();
}

async function loadPatient(id) {
  const mine = ++ptSeq;
  ptView().innerHTML = `<p class="spinner-line">${ic("hourglass")} Checking the list…</p>`;
  let data;
  try {
    data = await api(`/api/patients/${id}`);
  } catch (e) {
    if (mine === ptSeq) { alertMsg(e.message); backToPatientList(); }
    return;
  }
  if (mine !== ptSeq) return;
  ptState = data;
  renderPatient();
}

// Saves the whole record; the answer carries the re-checked alerts. Throws on a refused value.
async function savePatient(patient) {
  const mine = ++ptSeq;
  ptSetChecking(true);
  let data;
  try {
    data = await api(`/api/patients/${patient.id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(patient) });
  } catch (e) {
    if (mine === ptSeq) ptSetChecking(false);
    throw e;
  }
  if (mine !== ptSeq) return;
  ptState = data;
  renderPatient();
}

async function ptChange(fn) {
  const patient = JSON.parse(JSON.stringify(ptState.patient));
  fn(patient);
  try {
    await savePatient(patient);
  } catch (e) {
    alertMsg(e.message);
  }
}

function ptSetChecking(on) {
  const el = document.getElementById("pt-checking");
  if (el) el.hidden = !on;
}

function ptWorst(name) {
  let worst = null;
  ptState.alerts.forEach((a) => {
    if (a.dismissed || !a.drugs.includes(name)) return;
    if (worst === null || PT_SEV.indexOf(a.severity) < PT_SEV.indexOf(worst)) worst = a.severity;
  });
  return worst;
}

function ptChipsHtml(kind, items, placeholder) {
  return `<div class="pt-chips">${items.map((t, i) =>
    `<span class="chip" dir="auto">${escapeHtml(t)}<button class="chip-x" data-rm="${kind}" data-i="${i}" title="Remove">✕</button></span>`).join("")}
    <input class="pt-chip-input" data-add="${kind}" placeholder="${placeholder}" maxlength="120" enterkeyhint="done" /></div>`;
}

function ptAlertHtml(a) {
  const field = (name, text) => text
    ? `<div class="ix-field"><span class="ix-field-name">${name}</span><span dir="auto">${escapeHtml(text)}</span></div>` : "";
  return `
    <div class="ix-card ix-card-${a.severity}${a.dismissed ? " is-dismissed" : ""}">
      <div class="ix-card-head">
        <span class="ix-badge ix-${a.severity}">${PT_SEV_LABEL[a.severity]}</span>
        <span class="pt-type">${PT_TYPE[a.type] || ""}</span>
        <strong class="ix-pair" dir="auto">${escapeHtml(a.drugs.join(" + "))}</strong>
      </div>
      <p class="ix-title" dir="auto">${escapeHtml(a.title)}</p>
      ${a.dismissed
        ? `<p class="muted">Dismissed${a.dismiss_reason ? `: ${escapeHtml(a.dismiss_reason)}` : ""}</p>
           <button class="mini-btn" data-restore="${escapeHtml(a.key)}">${ic("rotate-cw")} Show again</button>`
        : `${field("What can happen", a.detail)}${field("What to do", a.action)}
           ${a.quote ? `<details class="ix-quotes"><summary>Source says</summary><blockquote dir="auto">“${escapeHtml(a.quote)}”</blockquote></details>` : ""}
           ${a.source ? `<p class="ix-sources">Source: ${escapeHtml(a.source)}</p>` : ""}
           <button class="mini-btn pt-dismiss" data-dismiss="${escapeHtml(a.key)}" data-sev="${a.severity}">Dismiss</button>`}
    </div>`;
}

// Drugs the app holds no data on: never shown as "no alerts".
function ptUncheckedHtml(unresolved, total) {
  if (!unresolved.length) return "";
  return `<p class="pt-unchecked" dir="auto">${ic("triangle-alert")} <span><strong>${unresolved.length} of ${total} ${total === 1 ? "drug" : "drugs"} not checked:</strong> ${
    escapeHtml(unresolved.join(", "))}. ${unresolved.length < total ? "The alerts cover only the others." : "Nothing could be checked."}</span></p>`;
}

function renderPatient() {
  const s = ptState;
  const p = s.patient;
  const k = s.kidney;
  const active = s.alerts.filter((a) => !a.dismissed);
  const quiet = s.alerts.filter((a) => a.dismissed);
  const counts = {};
  active.forEach((a) => { counts[a.severity] = (counts[a.severity] || 0) + 1; });
  const facts = [
    p.age != null ? `${p.age} y` : null, p.sex === "F" ? "Female" : p.sex === "M" ? "Male" : null,
    p.weight ? `${p.weight} kg` : null, k.value != null ? k.basis : null,
    p.liver ? `Child-Pugh ${p.liver}` : null, p.pregnant ? "Pregnant" : null,
    p.allergies.length ? `Allergy: ${p.allergies.join(", ")}` : null,
  ].filter(Boolean);
  const missing = [];
  if (p.age == null) missing.push("age");
  if (!p.sex) missing.push("sex");
  if (p.cr == null) missing.push("creatinine");
  const rev = s.review;
  const drugs = p.drugs.map((d, i) => {
    const worst = ptWorst(d.name);
    const unresolved = s.unresolved.includes(d.name);
    const limited = (s.limited || []).includes(d.name);
    return `<div class="pt-drug${worst ? ` sev-${worst}` : ""}${unresolved ? " is-unresolved" : ""}">
      <div class="pt-drug-main"><strong dir="auto">${escapeHtml(d.name)}</strong>
        ${worst ? `<span class="ix-badge ix-${worst}">${PT_SEV_LABEL[worst]}</span>` : unresolved || limited ? "" : `<span class="pt-clear">${ic("circle-check")}</span>`}
        ${unresolved ? `<span class="pt-unres">Not checked: not in the app's drug data. Check the spelling or use the generic name.</span>`
          : limited ? `<span class="pt-unres">Interactions only: the app has no kidney, liver or dose advice for this drug.</span>` : ""}</div>
      <input class="pt-dose" data-dose="${i}" value="${escapeHtml(d.dose || "")}" placeholder="Dose, e.g. 500 mg twice daily" maxlength="80" />
      <button class="mini-btn" data-rm="drug" data-i="${i}" title="Remove">${ic("trash-2")}</button>
    </div>`;
  }).join("");

  ptView().innerHTML = `
    <div class="pt-top"><button class="link-btn" id="pt-back">${ic("chevron-left")} Patients</button>
      <span id="pt-checking" class="muted" hidden>${ic("hourglass")} Checking…</span></div>
    <div class="case-card pt-head">
      <div class="case-avatar">${ic("user")}</div>
      <div class="pt-head-main"><strong dir="auto">${escapeHtml(p.label)}</strong>
        <br><span class="muted" dir="auto">${escapeHtml(facts.join(" · ")) || "No details yet"}</span></div>
      <button class="mini-btn" id="pt-edit" title="Edit details">${ic("pencil")}</button>
    </div>
    ${missing.length ? `<p class="muted pt-missing">${ic("lightbulb")} Add ${escapeHtml(missing.join(", "))} to check kidney dosing.</p>` : ""}

    <h3 class="calc-cat">Complaints</h3>${ptChipsHtml("complaints", p.complaints, "Add a complaint")}
    <h3 class="calc-cat">Diagnoses</h3>${ptChipsHtml("diagnoses", p.diagnoses, "Add a diagnosis")}

    <h3 class="calc-cat">Medications</h3>
    ${drugs || `<p class="muted">No drugs yet.</p>`}
    <div class="drug-input-row pt-add-row">
      <input id="pt-drug-input" class="drug-input" type="text" placeholder="Add a drug, e.g. metformin" autocomplete="off" maxlength="80" />
      <button class="btn" id="pt-drug-add">Add</button>
    </div>
    <div id="pt-drug-suggestions" class="suggestions" hidden></div>

    <h3 class="calc-cat">Alerts</h3>
    ${ptUncheckedHtml(s.unresolved, p.drugs.length)}
    <div class="ix-summary">${ptCountsFullHtml(counts) || (s.unresolved.length ? "" : p.drugs.length ? `<span class="pt-clear">${ic("circle-check")} No alerts from the automatic checks</span>` : `<span class="muted">Add drugs to check them.</span>`)}</div>
    ${rev && rev.fresh && rev.summary ? `<div class="ix-bottom" dir="auto"><strong>Review:</strong> ${escapeHtml(rev.summary)}</div>` : ""}
    <div class="pt-review-row">
      <button class="btn" id="pt-review" ${p.drugs.length ? "" : "disabled"}>${ic("sparkles")} ${rev && rev.fresh ? "Review again" : "Full review with dosing"}</button>
      <button class="btn secondary" id="pt-export" ${p.drugs.length ? "" : "disabled"}>${ic("file-text")} PDF</button>
    </div>
    <p class="muted pt-review-note">${rev && rev.fresh
      ? `Fully reviewed ${new Date(rev.at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}.`
      : rev ? "The list changed since the last full review: the alerts below are from the automatic checks only."
        : "The alerts below are automatic. A full review also reads each dose against the app's drug reference for this patient (uses one question)."}</p>
    <div id="pt-review-result"></div>
    <div class="ix-result">${active.map(ptAlertHtml).join("")}</div>
    ${rev && rev.fresh && rev.ok.length ? `<details class="pt-ok"><summary>${ic("circle-check")} ${rev.ok.length} ${rev.ok.length === 1 ? "dose" : "doses"} within the reference range</summary>
      <ul class="case-list">${rev.ok.map((o) => `<li dir="auto"><strong>${escapeHtml(o.drug)}</strong>: ${escapeHtml(o.note)}</li>`).join("")}</ul></details>` : ""}
    ${rev && rev.fresh && rev.missing.length ? `<p class="muted" dir="auto">${ic("lightbulb")} Would sharpen the review: ${escapeHtml(rev.missing.join("; "))}</p>` : ""}
    ${quiet.length ? `<details class="pt-ok"><summary>${quiet.length} dismissed</summary><div class="ix-result">${quiet.map(ptAlertHtml).join("")}</div></details>` : ""}
    <p class="muted ix-note">From the app's own drug data (interaction database, drug reference) and fixed prescribing rules (AGS Beers Criteria, guideline cautions). It supports,
      and does not replace, clinical judgment; a missing alert does not prove a combination is safe.</p>
    <div class="pt-actions"><button class="btn secondary pt-delete" id="pt-delete">${ic("trash-2")} Delete this patient</button></div>`;

  wireDrugSuggest("pt-drug-input", "pt-drug-suggestions", (name) => ptAddDrug(name));
}

function ptCountsFullHtml(counts) {
  return PT_SEV.filter((s) => counts[s]).map((s) => `<span class="ix-badge ix-${s}">${counts[s]} ${PT_SEV_LABEL[s]}</span>`).join("");
}

function ptAddDrug(raw) {
  const name = (raw || "").trim();
  if (!name) return;
  const p = ptState.patient;
  if (p.drugs.some((d) => d.name.toLowerCase() === name.toLowerCase())) return alertMsg(`${name} is already in the list.`);
  if (p.drugs.length >= (ptList ? ptList.max_drugs : 15)) return alertMsg("This list is full.");
  ptChange((x) => x.drugs.push({ name, dose: "" }));
}

async function ptPickReason(reasons) {
  return new Promise((resolve) => {
    const sheet = document.createElement("div");
    sheet.className = "sheet-backdrop sel-search-backdrop";
    sheet.innerHTML = `<div class="sel-search-sheet" role="dialog" aria-label="Why dismiss this alert?">
      <div class="sel-search-head"><strong class="pt-reason-title">Why dismiss this alert?</strong>
        <button class="mini-btn sel-search-close" title="Cancel">✕</button></div>
      <div class="sel-search-list">${reasons.map((r) => `<button class="sel-search-item" data-r="${escapeHtml(r)}">${escapeHtml(r)}</button>`).join("")}
        <div class="drug-input-row pt-reason-other"><input class="drug-input" id="pt-reason-input" maxlength="120" placeholder="Another reason" />
          <button class="btn" id="pt-reason-ok">OK</button></div></div></div>`;
    document.body.appendChild(sheet);
    const done = (v) => { sheet.remove(); resolve(v); };
    sheet.addEventListener("click", (e) => {
      if (e.target === sheet || e.target.closest(".sel-search-close")) return done(null);
      const item = e.target.closest("[data-r]");
      if (item) return done(item.dataset.r);
      if (e.target.closest("#pt-reason-ok")) done(sheet.querySelector("#pt-reason-input").value.trim() || "No reason given");
    });
  });
}

async function ptDismiss(body) {
  const mine = ++ptSeq;
  ptSetChecking(true);
  try {
    const data = await api(`/api/patients/${ptState.patient.id}/dismiss`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (mine !== ptSeq) return;
    ptState = data;
    renderPatient();
  } catch (e) {
    if (mine === ptSeq) ptSetChecking(false);
    alertMsg(e.message);
  }
}

async function ptFullReview() {
  if (ptBusy) return;
  const id = ptState.patient.id;
  const mine = ++ptSeq;
  ptBusy = true;
  const btn = document.getElementById("pt-review");
  btn.disabled = true;
  document.getElementById("pt-review-result").innerHTML =
    `<p class="spinner-line">${ic("hourglass")} Reading every label for this patient… this takes up to a minute.</p>`;
  let data;
  try {
    data = await api(`/api/patients/${id}/review`, { method: "POST" });
  } catch (e) {
    ptBusy = false;
    if (mine !== ptSeq) return;
    btn.disabled = false;
    document.getElementById("pt-review-result").innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }
  ptBusy = false;
  if (mine !== ptSeq || !ptState || ptState.patient.id !== id) return;
  ptState = data;
  renderPatient();
}

(function wirePatients() {
  const view = ptView();
  view.addEventListener("click", async (e) => {
    const row = e.target.closest("[data-pt]");
    if (row) return loadPatient(row.dataset.pt);
    if (e.target.closest("#pt-add")) return showPatientForm({ allergies: [], complaints: [], diagnoses: [], drugs: [] });
    if (!ptState) return;
    if (e.target.closest("#pt-back")) return backToPatientList();
    if (e.target.closest("#pt-edit")) return showPatientForm(ptState.patient);
    if (e.target.closest("#pt-drug-add")) return ptAddDrug(document.getElementById("pt-drug-input").value);
    if (e.target.closest("#pt-review")) return ptFullReview();
    if (e.target.closest("#pt-export")) {
      const btn = e.target.closest("#pt-export");
      const label = btn.innerHTML;
      btn.disabled = true;
      try {
        await apiExport(`/api/patients/${ptState.patient.id}/export`, { method: "POST" });
        btn.innerHTML = `${ic("circle-check")} ${IS_WEB ? "Downloaded" : "Sent to your chat"}`;
        setTimeout(() => { btn.innerHTML = label; btn.disabled = false; }, 2500);
      } catch (err) {
        btn.disabled = false;
        alertMsg(err.message);
      }
      return;
    }
    if (e.target.closest("#pt-delete")) {
      if (!(await askConfirm(`Delete ${ptState.patient.label} and their list? This can't be undone.`))) return;
      try { await api(`/api/patients/${ptState.patient.id}`, { method: "DELETE" }); } catch (err) { return alertMsg(err.message); }
      return backToPatientList();
    }
    const rm = e.target.closest("[data-rm]");
    if (rm) {
      const kind = rm.dataset.rm === "drug" ? "drugs" : rm.dataset.rm;
      return ptChange((x) => x[kind].splice(parseInt(rm.dataset.i, 10), 1));
    }
    const dis = e.target.closest("[data-dismiss]");
    if (dis) {
      const reason = await ptPickReason(ptState.reasons);
      if (reason) ptDismiss({ key: dis.dataset.dismiss, severity: dis.dataset.sev, reason });
      return;
    }
    const res = e.target.closest("[data-restore]");
    if (res) ptDismiss({ key: res.dataset.restore, restore: true });
  });
  view.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !ptState) return;
    if (e.target.matches("[data-add]")) {
      const text = e.target.value.trim();
      const kind = e.target.dataset.add;
      if (text) ptChange((x) => { if (!x[kind].some((t) => t.toLowerCase() === text.toLowerCase())) x[kind].push(text); });
    } else if (e.target.matches("#pt-drug-input")) ptAddDrug(e.target.value);
    else if (e.target.matches(".pt-dose")) e.target.blur();
  });
  view.addEventListener("change", (e) => {
    if (!ptState) return;
    if (e.target.matches(".pt-dose")) {
      const i = parseInt(e.target.dataset.dose, 10);
      const dose = e.target.value.trim();
      if ((ptState.patient.drugs[i].dose || "") !== dose) ptChange((x) => { x.drugs[i].dose = dose; });
    } else if (e.target.matches("[data-add]") && e.target.value.trim()) {
      // Leaving the field with text in it adds it too (phones often have no Enter key here).
      const text = e.target.value.trim();
      const kind = e.target.dataset.add;
      ptChange((x) => { if (!x[kind].some((t) => t.toLowerCase() === text.toLowerCase())) x[kind].push(text); });
    }
  });
})();
