// The offline page (offline.html, shown by sw.js with no connection): the few helpers calc.js takes from app.js.
function ic(name, extra = "") {
  return `<svg class="ic${extra}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}
function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}
async function api() { throw new Error("offline"); }

document.getElementById("offline-retry").addEventListener("click", () => location.reload());
window.addEventListener("online", async () => {
  // "online" only means there is a network: the app opens again once the server really answers. Not while a calculator
  // is open, its values would be lost. (offline-check isn't one of the files sw.js keeps, so it can't answer itself.)
  try { await fetch("/webapp/offline-check", { method: "HEAD", cache: "no-store" }); } catch (_) { return; }
  if (document.getElementById("calc-form-view").hidden) location.reload();
});
document.addEventListener("DOMContentLoaded", async () => {
  await openCalculators();
  const id = new URLSearchParams(location.search).get("calc");
  if (id) openCalc(id);
});
