// =====================================================================
// Clinical calculators. Every form is drawn from /api/calculators and every
// answer comes from the server (calculators.py). With no connection both come
// from calc-engine.js, which build_offline.py generates from that same Python
// file. Used by the app (index.html, after app.js) and by the offline page
// (offline.html, after offline.js).
// =====================================================================

let calcCatalog = null;     // {categories, calculators}
let calcCurrent = null;     // the calculator whose form is open
let calcValues = {};        // key -> value typed / ticked / chosen (and key__unit -> unit index)
let calcTimer = null;
let calcSeq = 0;            // only the newest request may draw its result
const CALC_FAV_STORE = "mt_calc_favs";
const CALC_RECENT_STORE = "mt_calc_recent";
const CALC_UNIT_STORE = "mt_calc_units";

function calcStored(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) || fallback; } catch (_) { return fallback; }
}
function calcStore(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* private mode: not remembered */ }
}

// Couldn't reach the server at all (not: the server answered with an error)?
function calcNoConnection(e) { return e && e.status === undefined && typeof MedCalc !== "undefined"; }

async function openCalculators() {
  if (calcCatalog) { if (!calcCurrent) renderCalcList(); return; }
  const box = document.getElementById("calc-list");
  try {
    calcCatalog = await (navigator.onLine === false ? Promise.reject(new Error("offline")) : api("/api/calculators"));
  } catch (e) {
    if (calcNoConnection(e)) { calcCatalog = MedCalc.catalog(); renderCalcList(); return; }
    box.innerHTML = `<p class="error-text">${escapeHtml(e.message)}</p>`;
    return;
  }
  renderCalcList();
}

function calcRowHtml(c, favs) {
  const fav = favs.includes(c.id);
  return `<div class="calc-row" data-calc="${c.id}">
    <button class="calc-open"><strong>${escapeHtml(c.name)}</strong><span class="muted">${escapeHtml(c.about)}</span></button>
    <button class="calc-fav${fav ? " is-on" : ""}" data-fav="${c.id}" title="${fav ? "Remove from favourites" : "Add to favourites"}" aria-pressed="${fav}">${ic("star")}</button>
  </div>`;
}

function renderCalcList() {
  const box = document.getElementById("calc-list");
  if (!calcCatalog) return;
  const words = document.getElementById("calc-search").value.toLowerCase().split(/\s+/).filter(Boolean);
  const favs = calcStored(CALC_FAV_STORE, []);
  const all = calcCatalog.calculators;
  const byId = Object.fromEntries(all.map((c) => [c.id, c]));
  let html = "";
  if (words.length) {
    const hits = all.filter((c) => {
      const hay = `${c.name} ${c.about} ${c.keywords} ${c.category}`.toLowerCase();
      return words.every((w) => hay.includes(w));
    });
    html = hits.length
      ? hits.map((c) => calcRowHtml(c, favs)).join("")
      : `<p class="muted">No calculator matches. Try another word, e.g. “kidney”, “stroke”, “dose”.</p>`;
  } else {
    const favList = favs.map((id) => byId[id]).filter(Boolean);
    const recent = calcStored(CALC_RECENT_STORE, []).map((id) => byId[id]).filter((c) => c && !favs.includes(c.id)).slice(0, 4);
    if (favList.length) html += `<h3 class="calc-cat">${ic("star")} Favourites</h3>` + favList.map((c) => calcRowHtml(c, favs)).join("");
    if (recent.length) html += `<h3 class="calc-cat">${ic("history")} Recent</h3>` + recent.map((c) => calcRowHtml(c, favs)).join("");
    calcCatalog.categories.forEach((cat) => {
      const items = all.filter((c) => c.category === cat);
      if (items.length) html += `<h3 class="calc-cat">${escapeHtml(cat)}</h3>` + items.map((c) => calcRowHtml(c, favs)).join("");
    });
  }
  box.innerHTML = html;
}

function calcToggleFav(id) {
  let favs = calcStored(CALC_FAV_STORE, []);
  favs = favs.includes(id) ? favs.filter((x) => x !== id) : favs.concat(id);
  calcStore(CALC_FAV_STORE, favs);
}

// The unit a person picked once (µmol/L, lb…) is offered first from then on,
// in every calculator that has the same choice of units.
function calcUnitPref(input) {
  const prefs = calcStored(CALC_UNIT_STORE, {});
  const i = prefs[input.units.join("|")];
  return Number.isInteger(i) && i < input.units.length ? i : 0;
}

function calcInputHtml(i) {
  const hint = i.hint ? `<span class="calc-hint">${escapeHtml(i.hint)}</span>` : "";
  if (i.type === "num") {
    const unit = i.units.length > 1
      ? `<select class="calc-unit" data-unit="${i.key}">${i.units.map((u, n) => `<option value="${n}" ${n === calcValues[i.key + "__unit"] ? "selected" : ""}>${escapeHtml(u)}</option>`).join("")}</select>`
      : i.units.length ? `<span class="calc-unit-label">${escapeHtml(i.units[0])}</span>` : "";
    const v = calcValues[i.key];
    return `<label class="calc-field"><span class="calc-label">${escapeHtml(i.label)}${i.optional ? "" : ""}</span>
      <span class="calc-num-row"><input type="text" inputmode="decimal" class="calc-num" data-key="${i.key}" value="${v == null ? "" : escapeHtml(String(v))}" placeholder="${i.optional ? "optional" : ""}" autocomplete="off" />${unit}</span>${hint}</label>`;
  }
  if (i.type === "check") {
    const pts = i.points ? `<span class="calc-pts">${i.points > 0 ? "+" : "−"}${Math.abs(i.points)}</span>` : "";
    return `<label class="calc-check"><input type="checkbox" data-key="${i.key}" ${calcValues[i.key] ? "checked" : ""} />
      <span class="calc-check-text">${escapeHtml(i.label)}${hint}</span>${pts}</label>`;
  }
  if (i.type === "choice") {
    return `<div class="calc-field"><span class="calc-label">${escapeHtml(i.label)}</span>${hint}
      <div class="calc-opts" data-choice="${i.key}">${i.options.map((o, n) =>
        `<button type="button" class="calc-opt${calcValues[i.key] === n ? " is-on" : ""}" data-opt="${n}">${escapeHtml(o)}</button>`).join("")}</div></div>`;
  }
  return `<label class="calc-field"><span class="calc-label">${escapeHtml(i.label)}</span>
    <input type="date" class="calc-date" data-key="${i.key}" value="${escapeHtml(calcValues[i.key] || "")}" />${hint}</label>`;
}

function openCalc(id) {
  const c = calcCatalog.calculators.find((x) => x.id === id);
  if (!c) return;
  calcCurrent = c;
  calcValues = {};
  c.inputs.forEach((i) => {
    if (i.type === "num") {
      if (i.units.length > 1) calcValues[i.key + "__unit"] = calcUnitPref(i);
      // A default is in the base unit: only shown when that unit is the one selected.
      if (i.default != null && !calcValues[i.key + "__unit"]) calcValues[i.key] = i.default;
    } else if (i.type === "choice" && i.default != null) calcValues[i.key] = i.default;
  });
  calcStore(CALC_RECENT_STORE, [id].concat(calcStored(CALC_RECENT_STORE, []).filter((x) => x !== id)).slice(0, 8));
  const view = document.getElementById("calc-form-view");
  view.innerHTML = `
    <button class="link-btn" id="calc-back">${ic("chevron-left")} All calculators</button>
    <h2 class="calc-title">${escapeHtml(c.name)}</h2>
    <p class="muted calc-about">${escapeHtml(c.about)}</p>
    <div id="calc-inputs">${c.inputs.map(calcInputHtml).join("")}</div>
    <div id="calc-result" class="calc-result" aria-live="polite"></div>
    <div class="calc-actions"><button class="btn secondary" id="calc-reset">${ic("rotate-cw")} Clear</button></div>
    <p class="muted calc-ref">${ic("book")} ${escapeHtml(c.ref)}</p>
    <p class="muted calc-disclaimer">For trained health professionals. It supports, and does not replace, clinical judgment: check the result before acting on it.</p>`;
  document.getElementById("calc-list-view").hidden = true;
  view.hidden = false;
  view.scrollIntoView({ block: "start" });
  calcRun();
}

function closeCalc() {
  calcCurrent = null;
  calcSeq++;
  document.getElementById("calc-form-view").hidden = true;
  document.getElementById("calc-list-view").hidden = false;
  renderCalcList();
}

// What is still missing before the server can be asked.
function calcMissing() {
  return calcCurrent.inputs.filter((i) =>
    (i.type === "num" && !i.optional && (calcValues[i.key] == null || String(calcValues[i.key]).trim() === ""))
    || (i.type === "choice" && calcValues[i.key] == null)
    || (i.type === "date" && !calcValues[i.key]));
}

function calcRun() {
  clearTimeout(calcTimer);
  const box = document.getElementById("calc-result");
  if (!box || !calcCurrent) return;
  const missing = calcMissing();
  if (missing.length) {
    calcSeq++;
    const n = missing.length;
    box.className = "calc-result is-empty";
    box.innerHTML = `<p class="muted">${n === calcCurrent.inputs.length ? "Fill in the fields to see the result." : `${n} more ${n === 1 ? "field" : "fields"} to fill in: ${escapeHtml(missing[0].label)}${n > 1 ? "…" : ""}`}</p>`;
    return;
  }
  calcTimer = setTimeout(calcSend, 250);
}

async function calcSend() {
  const mine = ++calcSeq;
  const calc = calcCurrent;
  const box = document.getElementById("calc-result");
  let out;
  try {
    if (navigator.onLine === false) throw new Error("offline");
    out = await api(`/api/calculators/${calc.id}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ values: calcValues }),
    });
  } catch (err) {
    if (mine !== calcSeq || calcCurrent !== calc) return;
    let e = err;
    if (calcNoConnection(err)) {
      try { out = MedCalc.compute(calc.id, calcValues); } catch (e2) { e = e2; }
    }
    if (!out) {
    box.className = "calc-result tone-warn";
    box.innerHTML = `<p class="calc-error">${ic("triangle-alert")} ${escapeHtml(e.message)}</p>`;
    return;
    }
  }
  if (mine !== calcSeq || calcCurrent !== calc) return;
  box.className = `calc-result tone-${out.tone}`;
  box.innerHTML =
    out.results.map(([label, value, unit], n) =>
      `<div class="calc-res-row${n === 0 ? " is-main" : ""}">${label ? `<span class="calc-res-label">${escapeHtml(label)}</span>` : `<span class="calc-res-label"></span>`}
        <span class="calc-res-value"><strong>${escapeHtml(value)}</strong> ${escapeHtml(unit || "")}</span></div>`).join("") +
    (out.interpretation ? `<p class="calc-interp">${escapeHtml(out.interpretation)}</p>` : "") +
    (out.notes.length ? `<ul class="calc-notes">${out.notes.map((t) => `<li>${escapeHtml(t)}</li>`).join("")}</ul>` : "");
}

(function wireCalculators() {
  document.getElementById("calc-search").addEventListener("input", renderCalcList);
  document.getElementById("calc-list").addEventListener("click", (e) => {
    const fav = e.target.closest("[data-fav]");
    if (fav) { calcToggleFav(fav.dataset.fav); renderCalcList(); return; }
    const row = e.target.closest("[data-calc]");
    if (row) openCalc(row.dataset.calc);
  });
  const view = document.getElementById("calc-form-view");
  view.addEventListener("click", (e) => {
    if (e.target.closest("#calc-back")) return closeCalc();
    if (e.target.closest("#calc-reset")) return openCalc(calcCurrent.id);
    const opt = e.target.closest(".calc-opt");
    if (opt) {
      const group = opt.parentNode;
      calcValues[group.dataset.choice] = parseInt(opt.dataset.opt, 10);
      group.querySelectorAll(".calc-opt").forEach((b) => b.classList.toggle("is-on", b === opt));
      calcRun();
    }
  });
  view.addEventListener("input", (e) => {
    const t = e.target;
    if (t.matches(".calc-num")) calcValues[t.dataset.key] = t.value.trim();
    else if (t.matches(".calc-date")) calcValues[t.dataset.key] = t.value;
    else return;
    calcRun();
  });
  view.addEventListener("change", (e) => {
    const t = e.target;
    if (t.matches(".calc-unit")) {
      const input = calcCurrent.inputs.find((i) => i.key === t.dataset.unit);
      calcValues[t.dataset.unit + "__unit"] = parseInt(t.value, 10);
      const prefs = calcStored(CALC_UNIT_STORE, {});
      prefs[input.units.join("|")] = parseInt(t.value, 10);
      calcStore(CALC_UNIT_STORE, prefs);
    } else if (t.matches('input[type="checkbox"]')) calcValues[t.dataset.key] = t.checked;
    else return;
    calcRun();
  });
})();
