// medicaltoolkit.app/checkout (owner, 23 Dec 2026): choose a plan, an account and a payment method; pay; send the receipt;
// follow the order. The same page opens inside @Medicaltoolkit_bot (Telegram's launch data in the address). It talks only to
// this server (/api/checkout/...), which passes it on to the shop. An order is opened with its own token, kept on this device
// and in the emailed link (after the #, so it never reaches a server log).
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var TIERS = { basic: ["Basic", "150 AI credits a month, up to 5 books"], pro: ["Pro", "350 AI credits a month, up to 30 books, ask several at once"],
                max: ["Max", "700 AI credits a month, unlimited books, ask several at once"] };
  var ORDERS_KEY = "mtk_orders", opts = null, order = null, token = "", timer = 0;
  var run = 0, keep = "";   // run: a late answer never opens its view over a newer one; keep: whose login ended while ordering
  var pick = { days: 30, item: "", who: "me", method: "" };
  // the methods' own logos (site/img/pay); one the owner adds later gets its first letter, a country keeps its flag
  var LOGOS = { card: ["visa", "mastercard"], cryptocurrency: ["btc", "usdt"], revolut: ["revolut"], remitly: ["remitly"], paysend: ["paysend"],
                ria: ["ria"], taptapsend: ["taptap"], sendwave: ["sendwave"] };

  // ---- who is here: Telegram's launch data, or the website's sign-in
  var hash = location.hash.replace(/^#/, ""), tgHash = /(^|&)tgWebAppData=/.test(hash) ? hash : "";
  var initData = tgHash ? new URLSearchParams(tgHash).get("tgWebAppData") || "" : "";
  if (tgHash) {
    var s = document.createElement("script");
    s.src = "https://telegram.org/js/telegram-web-app.js"; s.async = true;
    s.onload = function () { try { window.Telegram.WebApp.ready(); window.Telegram.WebApp.expand(); } catch (_) {} };
    document.head.appendChild(s);
    $("co-back").href = "/webapp/#" + tgHash;
  }
  // The login: on the website the app's own (logged in here is logged in there); inside the bot only for this page, as
  // Telegram already says who it is there. `login` also keeps it where the browser saves nothing.
  var login = "", loginKey = initData ? "mtk_checkout_login" : "mtk_web_token";
  function store() { return initData ? sessionStorage : localStorage; }
  function getLogin() { try { return login || store().getItem(loginKey) || ""; } catch (_) { return login; } }
  function setLogin(t) {
    login = t;
    try { store().setItem(loginKey, t); if (!initData) { localStorage.removeItem("mtk_web_guest"); localStorage.removeItem("mtk_web_login_wanted"); } } catch (_) {}
  }
  function headers() {
    var h = { "Content-Type": "application/json" }, t = getLogin();
    if (initData) h["X-Telegram-Init-Data"] = initData;
    if (t) h.Authorization = "Bearer " + t;
    return h;
  }
  function api(name, body) { return call("/api/checkout/" + name, body); }
  function call(url, body) {
    return fetch(url, { method: body ? "POST" : "GET", headers: headers(), body: body ? JSON.stringify(body) : undefined })
      .catch(function () { throw new Error("No connection. Check your internet and try again."); })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (!r.ok) { var e = new Error(typeof d.detail === "string" ? d.detail : "Something went wrong. Please try again."); e.status = r.status; throw e; }
          return d;
        });
      });
  }

  // ---- small helpers: everything from the server is put in as text, never as HTML
  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") n.textContent = attrs[k];
      else if (k === "on") n.addEventListener("click", attrs[k]);
      else if (attrs[k] !== null && attrs[k] !== undefined && attrs[k] !== false) n.setAttribute(k, attrs[k] === true ? "" : attrs[k]);
    });
    (kids || []).forEach(function (k) { if (k) n.appendChild(typeof k === "string" ? document.createTextNode(k) : k); });
    return n;
  }
  function fill(box, kids) { box.textContent = ""; kids.forEach(function (k) { if (k) box.appendChild(k); }); }
  function money(n) { return "$" + (Math.round(n * 100) % 100 ? n.toFixed(2) : String(Math.round(n))); }
  function error(box, text) { box.textContent = text || ""; box.hidden = !text; if (text) box.scrollIntoView({ block: "center" }); }
  function copyBtn(text) {
    return el("button", { type: "button", class: "co-copy", title: "Copy", text: text, on: function (e) {
      var b = e.currentTarget;
      var done = function () { b.textContent = "Copied ✓"; setTimeout(function () { b.textContent = text; }, 1200); };
      var old = function () {
        var t = el("textarea", { style: "position:fixed;opacity:0" }); t.value = text; document.body.appendChild(t); t.select();
        try { if (document.execCommand("copy")) done(); } catch (_) {} t.remove();
      };
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, old); else old();
    } });
  }
  function ext(url, kids, cls) { return el("a", { href: url, target: "_blank", rel: "noopener noreferrer", class: cls }, kids); }
  // The shop's payment texts: Telegram Markdown (`tap to copy`, *bold*, _italic_), links and line breaks.
  function md(text) {
    var out = el("div", { class: "co-instr" }), re = /(https:\/\/[^\s<>"'`*]+)|`([^`]+)`|\*([^*]+)\*|_([^_]+)_|(\n)/g, at = 0, m;
    text = String(text || "");
    while ((m = re.exec(text))) {
      out.append(text.slice(at, m.index)); at = re.lastIndex;
      out.append(m[1] ? ext(m[1], [m[1]]) : m[2] ? copyBtn(m[2]) : m[3] ? el("strong", { text: m[3] }) : m[4] ? el("em", { text: m[4] }) : el("br"));
    }
    out.append(text.slice(at));
    return out;
  }
  function contactLinks(c, text) {
    var hi = text || "Hello, I want to buy a Medical Toolkit plan and pay with my local currency.";
    var out = [ext("https://t.me/" + encodeURIComponent(c.telegram), [el("b", { text: "Telegram" }), el("span", { text: "@" + c.telegram })])];
    if (c.whatsapp) {
      var w = String(c.whatsapp), shown = "+" + (w.indexOf("44") === 0 && w.length === 12 ? "44 " + w.slice(2, 6) + " " + w.slice(6) : w);
      out.push(ext("https://wa.me/" + encodeURIComponent(w) + "?text=" + encodeURIComponent(hi), [el("b", { text: "WhatsApp" }), el("span", { text: shown })]));
    }
    return out;
  }

  // ---- the orders of this device
  function saved() { try { var a = JSON.parse(localStorage.getItem(ORDERS_KEY) || "[]"); return Array.isArray(a) ? a.filter(function (o) { return o && o.id && o.token; }) : []; } catch (_) { return []; } }
  function save(list) { try { localStorage.setItem(ORDERS_KEY, JSON.stringify(list.slice(0, 6))); } catch (_) {} }
  function remember(id, t) { save([{ id: id, token: t }].concat(saved().filter(function (o) { return o.id !== id; }))); }
  function forget(id) { save(saved().filter(function (o) { return o.id !== id; })); }
  function showSaved() {
    var list = saved().filter(function (o) { return !order || o.id !== order.order_id; });
    fill($("co-orders"), list.length ? [el("span", { class: "muted", text: "Your orders: " })].concat(list.map(function (o) {
      return el("button", { type: "button", class: "co-link", style: "margin-right:12px", text: "#" + o.id, on: function () { open(o.id, o.token); } });
    })) : []);
    $("co-orders").hidden = !list.length;
  }

  // ---- step 1: the form
  function item(id) { return opts.items.filter(function (i) { return i.id === id; })[0]; }
  function method(id) { return opts.methods.international.concat(opts.methods.local).filter(function (m) { return m.id === id; })[0]; }
  function drawPlans() {
    var plans = opts.items.filter(function (i) { return i.kind === "plan"; }), packs = opts.items.filter(function (i) { return i.kind === "credits"; });
    var lengths = plans.map(function (i) { return i.days; }).filter(function (d, i, a) { return a.indexOf(d) === i; }).sort(function (a, b) { return a - b; });
    if (lengths.indexOf(pick.days) < 0) pick.days = lengths[0];
    fill($("co-days"), lengths.map(function (d) {
      return el("button", { type: "button", "aria-pressed": String(d === pick.days), text: d % 30 ? d + " days" : d === 30 ? "1 month" : d / 30 + " months", on: function () {
        var cur = item(pick.item); pick.days = d;
        if (cur && cur.kind === "plan") { var same = plans.filter(function (p) { return p.tier === cur.tier && p.days === d; })[0]; pick.item = same ? same.id : ""; }
        drawPlans();
      } });
    }));
    $("co-days").hidden = lengths.length < 2;
    function card(i, title, sub) {
      return el("button", { type: "button", class: "co-opt", "data-item": i.id, "aria-pressed": String(i.id === pick.item), on: function () { pick.item = i.id; drawPlans(); } },
        [el("b", { text: title }), el("span", { class: "p", text: money(i.price) }), sub]);
    }
    fill($("co-plans"), plans.filter(function (i) { return i.days === pick.days; }).map(function (i) { var t = TIERS[i.tier] || [i.tier, ""]; return card(i, t[0], t[1]); }));
    fill($("co-packs"), packs.map(function (i) { return card(i, i.credits + " credits", "Added to your account"); }));
    $("co-packs-box").hidden = !packs.length || noPlan();
    drawTotal();
  }
  function noPlan() { return !!opts.me && !opts.me.plan; }   // extra credits only count while a plan runs
  function drawWho() {
    var list = [];
    $("co-name").textContent = opts.signed_in; $("co-no-end").hidden = !!opts.me;
    if (opts.me) list.push(["me", "For my account"]);
    list.push(["renew", "For another account that already exists"]);
    if (!list.some(function (l) { return l[0] === pick.who; })) pick.who = list[0][0];
    fill($("co-who"), list.map(function (l) {
      var i = el("input", { type: "radio", name: "who", value: l[0] });
      i.checked = l[0] === pick.who;
      i.addEventListener("change", function () { pick.who = l[0]; whoFields(); });
      return el("label", {}, [i, l[1]]);
    }));
    whoFields();
  }
  function whoFields() { $("f-user").hidden = pick.who === "me"; }
  function logo(m) {
    if (m.flag) return el("span", { text: m.flag, "aria-hidden": "true" });
    var files = LOGOS[String(m.id).toLowerCase().replace(/[^a-z0-9]/g, "")];
    return el("span", { class: "co-logos", "aria-hidden": "true" }, files ? files.map(function (f) {
      return el("img", { class: "co-logo", src: "/site/img/pay/" + f + ".webp", alt: "", width: "32", height: "32" });
    }) : [el("span", { class: "co-logo txt", text: String(m.name).charAt(0) })]);
  }
  function tile(m, sub, chosen, on) {
    return el("button", { type: "button", class: "co-tile", "data-method": m.id, "aria-pressed": String(m.id === chosen), on: function () { on(m.id); } },
      [logo(m), el("span", {}, [m.name, sub ? el("small", { text: sub }) : null])]);
  }
  function drawMethods() {
    var on = function (id) { pick.method = id; drawMethods(); };
    fill($("co-inter"), opts.methods.international.map(function (m) { return tile(m, "", pick.method, on); }));
    fill($("co-local"), opts.methods.local.map(function (m) { return tile(m, m.currency, pick.method, on); }));
  }
  function drawTotal() { var i = item(pick.item); $("co-submit").textContent = "Continue to payment" + (i ? " · " + money(i.price) : ""); }
  $("co-notlisted").addEventListener("click", function () {
    var b = $("co-contact"); b.hidden = !b.hidden; this.setAttribute("aria-expanded", String(!b.hidden));
  });
  $("co-eye").addEventListener("click", function () {
    var p = $("co-pass"), show = p.type === "password"; p.type = show ? "text" : "password";
    this.textContent = show ? "Hide" : "Show"; this.setAttribute("aria-pressed", String(show));
  });
  $("co-form").addEventListener("submit", function (e) {
    e.preventDefault();
    var err = $("co-error"), user = pick.who === "me" ? opts.me.username : $("co-for").value.trim(), mail = $("co-email").value.trim();
    var bad = !item(pick.item) ? "Choose a plan first." : !user ? "Enter the username." :
      !/^\S+@\S+\.\S+$/.test(mail) ? "Enter your email: we send the news about your order there." :
      !method(pick.method) ? "Choose how you want to pay." : "";
    error(err, bad);
    if (bad) return;
    var btn = $("co-submit"); btn.disabled = true; btn.textContent = "Placing your order…";
    api("order", { item: pick.item, payment_method: pick.method, email: mail,
                   account: { account_type: "renew", username: user } })
      .then(function (d) { remember(d.order.order_id, d.token); showOrder(d.order, d.token); window.scrollTo(0, 0); })
      .catch(function (x) { if (x.status === 401) { keep = opts.signed_in; opts.signed_in = null; askLogin("old"); $("co-user").value = keep; return error($("co-login-error"), x.message); } error(err, x.message); })
      .then(function () { btn.disabled = false; drawTotal(); });
  });

  // ---- before it: an account (owner, 23 Dec 2026: "a signup or login should be required")
  var mode = "new", ticket = "", sent = null;      // ticket: a code was emailed, this browser's half of it; sent: the last one, {t, mail}
  function codeStep(t, mail) {
    ticket = t; if (t) sent = { t: t, mail: mail };
    $("co-code-box").hidden = $("co-code-links").hidden = !t; $("co-login-fields").hidden = !!t;
    $("co-login-title").textContent = t ? "Confirm your email" : "First, your account";
    $("co-login-intro").hidden = !!t; $("co-code").value = "";
    $("co-login-go").textContent = t ? "Confirm and continue" : mode === "new" ? "Create my account" : "Log in";
    $("co-login-note").hidden = !!t || mode !== "new"; $("co-forgot-link").hidden = mode === "new";
    if (t) { $("co-code-sent").textContent = "We sent a 6-digit code to " + mail + ". It works for 10 minutes. If it isn't there, look in the spam folder."; $("co-code").focus(); }
  }
  // forgot password: "" off, "ask" for the username or email, "set" with the code and a new password
  var lost = "", lostTicket = "";
  function forgot(step) {
    lost = step; if (step !== "set") lostTicket = "";
    $("co-login").classList.toggle("is-forgot", !!step); $("co-forgot").hidden = !step;
    $("co-forgot-ask").hidden = step === "set"; $("co-forgot-set").hidden = $("co-forgot-again").hidden = step !== "set";
    $("co-forgot-go").textContent = step === "set" ? "Save and log in" : "Email me a code";
    $("co-forgot-code").value = $("co-forgot-pass").value = ""; error($("co-forgot-error"), "");
    if (step) $("co-login-title").textContent = "Choose a new password";
    if (step) $(step === "set" ? "co-forgot-code" : "co-forgot-who").focus();
  }
  function forgotSubmit() {
    var err = $("co-forgot-error"), btn = $("co-forgot-go"), setting = lost === "set", code = $("co-forgot-code").value.replace(/\s/g, ""), pass = $("co-forgot-pass").value;
    if (btn.disabled) return;
    var bad = !setting ? ($("co-forgot-who").value.trim() ? "" : "Enter your username or email address.") : !/^\d{6}$/.test(code) ? "Enter the 6-digit code from the email." :
      pass.length < 8 ? "Choose a password of 8 characters or more." : "";
    error(err, bad);
    if (bad) return;
    btn.disabled = true;
    call("/api/web/forgot", setting ? { ticket: lostTicket, code: code, password: pass } : { who: $("co-forgot-who").value.trim() })
      .then(function (d) {
        if (!lost) return;      // went back meanwhile
        if (!setting) {
          forgot("set"); lostTicket = d.ticket;
          $("co-forgot-sent").textContent = "We sent a code to " + d.email + ". It works for 10 minutes. If it isn't there, look in the spam folder.";
          return;
        }
        setMode("old"); $("co-user").value = d.username; $("co-pass").value = pass; $("co-login-go").click();      // logs in with the new one
      })
      .catch(function (x) { error(err, x.message); })
      .then(function () { btn.disabled = false; });
  }
  function setMode(m) {
    mode = m; codeStep(""); forgot("");
    document.querySelectorAll("#co-login [data-mode]").forEach(function (b) { b.setAttribute("aria-pressed", String(b.getAttribute("data-mode") === m)); });
    $("co-pass-label").textContent = m === "new" ? "Password (8 characters or more)" : "Password";
    $("co-pass").setAttribute("autocomplete", m === "new" ? "new-password" : "current-password");
    $("f-mail").hidden = m !== "new";
    var guest = false;
    try { guest = !initData && localStorage.getItem("mtk_web_guest") === "1"; } catch (_) {}
    $("co-guest-note").hidden = m === "new" || !guest;
    error($("co-login-error"), "");
  }
  function askLogin(m) {
    setMode(m);
    $("co-loading").hidden = true; $("co-form").hidden = true; $("co-login").hidden = false;
    $("co-login-cancel").hidden = !(opts && opts.signed_in);
    if (opts) fill($("co-login-contact"), contactLinks(opts.contact, "Hello, I need help with my Medical Toolkit account."));
    $("co-other-ways").hidden = true;     // the app shows its login screen only to someone who isn't logged in
    if (!initData && !(opts && opts.signed_in)) fetch("/api/web/signin").then(function (r) { return r.json(); }).then(function (o) {
      $("co-other-ways").hidden = !(o.google || o.email);
      $("co-other-link").textContent = o.google && o.email ? "Use Google or an email code instead" : o.google ? "Use Google instead" : "Use an email code instead";
    }).catch(function () {});
  }
  document.querySelectorAll("#co-login [data-mode]").forEach(function (b) { b.addEventListener("click", function () { setMode(b.getAttribute("data-mode")); }); });
  $("co-other-link").addEventListener("click", function () { var plan = new URLSearchParams(location.search).get("plan"); try { sessionStorage.setItem("mtk_after_login", "/checkout" + (/^(basic|pro|max|credits)$/.test(plan || "") ? "?plan=" + plan : "")); } catch (_) {} });
  $("co-switch").addEventListener("click", function () { askLogin("old"); window.scrollTo(0, 0); });
  $("co-login-cancel").addEventListener("click", function () { $("co-login").hidden = true; $("co-form").hidden = false; });
  $("co-forgot-open").addEventListener("click", function () { $("co-forgot-who").value = $("co-user").value.trim(); forgot("ask"); });
  $("co-forgot-again").addEventListener("click", function () { forgot("ask"); });
  $("co-forgot-back").addEventListener("click", function () { setMode("old"); });
  $("co-code-back").addEventListener("click", function () { codeStep(""); error($("co-login-error"), ""); });
  function loggedIn(d) {
    setLogin(d.token); $("co-pass").value = ""; sent = null;
    if (!keep || keep !== d.username) { $("co-email").value = ""; $("co-for").value = ""; pick.who = "me"; }   // the same person: the order as it was
    keep = "";
    if ($("co-login").hidden) return;      // an order was opened meanwhile
    window.scrollTo(0, 0); return start();
  }
  $("co-code-again").addEventListener("click", function () {
    var b = this; if ($("co-login-go").disabled) return;
    b.disabled = $("co-login-go").disabled = true; error($("co-login-error"), "");
    call("/api/web/signup", { username: $("co-user").value.trim(), password: $("co-pass").value, email: $("co-mail").value.trim(), ticket: "" })
      .then(function (d) { if (!d.ticket) return loggedIn(d); codeStep(d.ticket, d.email); $("co-code-sent").textContent = "New code sent. " + $("co-code-sent").textContent; })
      .catch(function (x) { error($("co-login-error"), x.message); })
      .then(function () { b.disabled = $("co-login-go").disabled = false; });
  });
  $("co-login").addEventListener("submit", function (e) {
    e.preventDefault();
    if (lost) return forgotSubmit();
    var err = $("co-login-error"), user = $("co-user").value.trim(), pass = $("co-pass").value, mail = $("co-mail").value.trim(), btn = $("co-login-go"), was = btn.textContent;
    var bad = !user ? "Enter a username." : !pass ? "Enter a password." : mode === "new" && pass.length < 8 ? "Choose a password of 8 characters or more." :
      mode === "new" && !/^\S+@\S+\.\S+$/.test(mail) ? "Enter your email address." : ticket && !/\d{6}/.test($("co-code").value.replace(/\s/g, "")) ? "Enter the 6-digit code from the email." : "";
    error(err, bad);
    if (bad || btn.disabled) return;
    if (mode === "new" && !ticket && sent && sent.mail === mail.toLowerCase()) return codeStep(sent.t, sent.mail);   // back from a change of username: its code still works
    btn.disabled = true; btn.textContent = "One moment…";
    call(mode === "new" ? "/api/web/signup" : "/api/web/login", mode === "new" ? { username: user, password: pass, email: mail, ticket: ticket, code: $("co-code").value } : { username: user, password: pass })
      .then(function (d) {
        if (!d.ticket) return loggedIn(d);
        if (mode === "new") codeStep(d.ticket, d.email); else sent = { t: d.ticket, mail: d.email };      // switched to Log in meanwhile
      })
      .catch(function (x) { error(err, x.message); })
      .then(function () { btn.disabled = false; if (btn.textContent === "One moment…") btn.textContent = was; });
  });

  // ---- step 2: the order
  function open(id, t) {
    return api("status", { order_id: id, token: t }).then(function (d) { remember(id, t); showOrder(d.order, t); window.scrollTo(0, 0); })
      .catch(function (x) { if (x.status === 404) { forget(id); return start(); } showSaved(); if (order) say($("co-orders"), x.message); });
  }
  function refresh() { return api("status", { order_id: order.order_id, token: token }).then(function (d) { showOrder(d.order, token); }); }
  function watch() {   // while something is being checked or set up on our side: look again now and then
    clearTimeout(timer);
    if (!order || (order.status !== "awaiting_confirmation" && order.status !== "paid") || order.need_details) return;
    timer = setTimeout(function () { if (document.hidden) return watch(); refresh().catch(watch); }, 25000);
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) watch(); });

  function showOrder(o, t) {
    order = o; token = t; run++;
    $("co-form").hidden = true; $("co-login").hidden = true; $("co-loading").hidden = true; $("co-failed").hidden = true;
    var box = $("co-order"), kids = [], bad = o.status === "rejected" || o.status === "cancelled";
    var name = (o.items || []).map(function (i) { return i.name || i.label || i; }).filter(function (x) { return typeof x === "string"; }).join(", ");
    kids.push(el("h1", { text: "Order #" + o.order_id }));
    var dl = el("dl", { class: "co-sum" });
    [["Item", name], ["Account", o.username], ["Total", money(o.total)], ["Payment method", methodName(o.payment_method)], ["Email", o.email]].forEach(function (r) {
      if (r[1]) dl.append(el("dt", { text: r[0] }), el("dd", { text: r[1] }));
    });
    kids.push(el("section", { class: "co-card" }, [
      el("div", { class: "co-status" + (o.delivered ? " ok" : bad ? " bad" : ""), role: "status", text: (o.delivered ? "✅ " : "") + o.status_text })].concat(
      (o.messages || []).map(function (m) { return el("div", { class: "co-msg", text: m }); }), [dl],
      o.delivered && !o.login && o.username ? [el("p", { style: "margin:12px 0 0", text: "If the app asks you to log in, use the username " + o.username + " and its password." })] : [],
      o.login ? [el("h3", { text: "Your login" }), el("div", { class: "co-msg co-login", text: o.login })] : [],
      o.delivered ? [el("p", { style: "margin:16px 0 0" }, [el("a", { class: "btn btn-main btn-lg", style: "width:100%", href: tgHash ? "/webapp/#" + tgHash : getLogin() ? "/webapp/" : "/webapp/?login=1", text: "Open Medical Toolkit" })])] : [])));
    if (o.need_details) kids.push(detailsCard(o));
    if (o.can_pay && o.pay) kids.push(payCard(o), receiptCard(o));
    var links = el("div", { class: "co-links" });
    if (o.can_pay && !o.again) links.append(el("button", { type: "button", class: "co-link", text: "Cancel this order", on: function () {
      if (window.confirm("Cancel order #" + o.order_id + "?")) act("cancel", {}, links);
    } }));
    if (!o.can_pay) links.append(el("button", { type: "button", class: "co-link", text: "Refresh", on: function () { refresh().catch(function (x) { say(links, x.message); }); } }));
    links.append(el("button", { type: "button", class: "co-link", text: "Buy something else", on: start }));
    kids.push(links, el("section", { class: "co-card" }, [el("h3", { text: "Need help with this order?" }), el("div", { class: "co-contact-btns" }, contactLinks(o.contact))]));
    fill(box, kids); box.hidden = false;
    showSaved(); watch();
  }
  function local(id) { return !!opts && opts.methods.local.some(function (m) { return m.id === id; }); }
  function methodName(id) { var m = opts && method(id); return m ? m.name : id === "card" ? "Visa / Mastercard" : id; }
  function say(near, text) {
    var p = near.parentNode.querySelector(".co-error.dyn") || el("p", { class: "co-error dyn", role: "alert" });
    p.textContent = text; near.parentNode.insertBefore(p, near); p.scrollIntoView({ block: "center" });
  }
  function act(name, extra, near) {
    var body = Object.assign({ order_id: order.order_id, token: token }, extra);
    return api(name, body).then(function (d) { showOrder(d.order, token); window.scrollTo(0, 0); }).catch(function (x) {
      say(near, x.message);
      // the answer may have been lost on the way although it was done: look how the order is now
      if (!x.status || x.status === 409 || x.status >= 500) return api("status", { order_id: order.order_id, token: token }).then(function (d) {
        if (d.order.status !== order.status) showOrder(d.order, token);
      }).catch(function () {});
    });
  }
  function crypto(o) { return o.payment_method === "Cryptocurrency"; }
  function payCard(o) {
    var c = el("section", { class: "co-card" }, [el("h2", { text: (local(o.payment_method) ? "Pay in " : "Pay with ") + methodName(o.payment_method) })]);
    if (o.pay.unavailable) c.append(el("p", { text: "This payment method isn't available right now. Choose another one below. If you already paid, send your receipt." }));
    else {
      // with a button to the payment page, the text's own line with that address goes (owner, 24 Dec 2026)
      var text = !o.pay.link ? o.pay.text : String(o.pay.text || "").split("\n").filter(function (l) { return l.indexOf(o.pay.link) < 0; }).join("\n").replace(/\s+$/, "");
      c.append(el("p", { class: "co-shot", text: "Important: after you pay, take a screenshot of the " + (crypto(o) ? "transfer" : "receipt") +
        " and upload it at the bottom of this page. Without it we can't set up your plan." }),
        el("p", { class: "co-amount", text: "Amount: " + o.pay.amount }), md(text));
      if (o.pay.link) c.append(ext(o.pay.link, ["Open the payment page ↗"], "btn btn-main btn-lg"));
      if (o.pay.india_qr) c.append(el("img", { class: "co-qr", src: "/site/img/india-qr.jpg", alt: "QR code to pay in India" }));
    }
    if (o.can_change) {
      var box = el("div", { class: "co-change" }), btn = el("button", { type: "button", class: "co-link", text: "Choose another payment method", on: function () {
        withOptions().then(function () {
          var on = function (id) { act("method", { payment_method: id }, btn); }, contact = el("div", { class: "co-contact", hidden: true }, [el("p", { text: "Contact us to pay with your local currency:" }), el("div", { class: "co-contact-btns" }, contactLinks(o.contact))]);
          fill(box, [el("h3", { text: "International" }), el("div", { class: "co-tiles" }, opts.methods.international.map(function (m) { return tile(m, "", o.payment_method, on); })),
                     el("h3", { text: "Local methods by country" }), el("div", { class: "co-tiles" }, opts.methods.local.map(function (m) { return tile(m, m.currency, o.payment_method, on); })),
                     el("button", { type: "button", class: "co-notlisted", text: "🌍 Your country is not in the list?", on: function () { contact.hidden = !contact.hidden; } }), contact]);
        }).catch(function (x) { say(btn, x.message); });
      } });
      c.append(el("div", {}, [btn]), box);
    }
    return c;
  }
  function read(file) {
    return new Promise(function (ok, no) {
      var r = new FileReader();
      r.onload = function () { ok({ data: String(r.result).split(",")[1] || "" }); };
      r.onerror = function () { no(new Error("That file couldn't be read. Please choose it again.")); };
      r.readAsDataURL(file);
    });
  }
  function receiptCard(o) {
    // crypto: the transaction ID instead of a name; the shop shows it to the owner where the payer's name stands
    var tx = crypto(o), name = el("input", { type: "text", maxlength: tx ? "300" : "100", autocomplete: tx ? "off" : "name", autocapitalize: tx ? "off" : null, spellcheck: "false", id: "co-payer" });
    var files = el("input", { type: "file", accept: "image/*,application/pdf", multiple: true, id: "co-files" });
    var btn = el("button", { type: "submit", class: "btn btn-main btn-lg", text: "Send my receipt" });
    var f = el("form", { class: "co-form2", novalidate: true }, [
      el("label", {}, [tx ? "Transaction ID (TXID) of your transfer" : "Full name of the person who paid", name]),
      el("label", {}, ["Payment receipt (photo, screenshot or PDF, up to 5)", files]), btn]);
    f.addEventListener("submit", function (e) {
      e.preventDefault();
      var list = Array.prototype.slice.call(files.files), size = list.reduce(function (a, x) { return a + x.size; }, 0), mb = 1048576;
      var payer = name.value.trim();
      if (tx) payer = (payer.split("/").filter(Boolean).pop() || "").replace(/[?#].*$/, "").trim();      // a pasted explorer link: its ID
      var bad = tx && payer.replace(/\s/g, "").length < 6 ? "Enter the transaction ID (TXID). Your wallet or exchange shows it in the details of the transfer." : tx && payer.length > 90 ? "That is too long for a transaction ID. Paste only the ID." : payer.length < 2 ? "Enter the full name of the person who paid." : !list.length ? "Add a photo or PDF of your receipt." :
        list.length > 5 ? "Send at most 5 files." : list.some(function (x) { return x.size > 10 * mb; }) || size > 20 * mb ? "Those files are too big: at most 10 MB each, 20 MB together." : "";
      if (bad) return say(btn, bad);
      btn.disabled = true; btn.textContent = "Sending…";
      Promise.all(list.map(read)).then(function (r) { return act("receipt", { payer_name: tx ? "TXID: " + payer : payer, receipts: r }, btn); })
        .catch(function (x) { say(btn, x.message); }).then(function () { btn.disabled = false; btn.textContent = "Send my receipt"; });
    });
    return el("section", { class: "co-card" }, [el("h2", { text: o.again ? "Send your receipt again" : "After you paid" }),
      el("p", { class: "muted", text: "Send the receipt here. We check it, then your plan is set up and we email you." }), f]);
  }
  function detailsCard(o) {
    var isNew = o.need_details.new_account, user = el("input", { type: "text", maxlength: "32", autocapitalize: "off", spellcheck: "false" }), pass = el("input", { type: "password", maxlength: "128", autocomplete: "new-password" });
    var mail = el("input", { type: "email", maxlength: "200", autocomplete: "email" }); mail.value = o.email || "";
    var btn = el("button", { type: "submit", class: "btn btn-main btn-lg", text: "Send" });
    var f = el("form", { class: "co-form2", novalidate: true }, [el("label", {}, [isNew ? "Choose a username" : "Username of the account", user]), isNew ? el("label", {}, ["Password (8 characters or more)", pass]) : null,
      isNew ? el("label", {}, ["Email of the account", mail]) : null, btn]);
    f.addEventListener("submit", function (e) {
      e.preventDefault(); btn.disabled = true;
      act("details", { fulfilment_id: o.need_details.fulfilment_id, account_type: isNew ? "new" : "renew", fields: isNew ? { username: user.value.trim(), password: pass.value, email: mail.value.trim() } : { username: user.value.trim() } }, btn)
        .then(function () { btn.disabled = false; });
    });
    return el("section", { class: "co-card" }, [el("h2", { text: "We need your account details again" }),
      o.need_details.note ? el("div", { class: "co-msg", text: o.need_details.note }) : null, f]);
  }

  // ---- start
  function withOptions() { return opts ? Promise.resolve(opts) : api("options").then(function (d) { opts = d; return d; }); }
  function start() {
    var mine = ++run;
    clearTimeout(timer); order = null; opts = null;
    $("co-order").hidden = true; $("co-failed").hidden = true; $("co-form").hidden = true; $("co-login").hidden = true; $("co-loading").hidden = false;
    showSaved();
    return withOptions().then(function () {
      if (mine !== run) return;
      if (!opts.items.length) throw new Error("There is nothing on sale right now. Please try again later.");
      var q = new URLSearchParams(location.search), want = q.get("plan");
      if (!item(pick.item) || (item(pick.item).kind === "credits" && noPlan())) {
        var first = (want === "credits" && !noPlan() && opts.items.filter(function (i) { return i.kind === "credits"; })[0]) || opts.items.filter(function (i) { return i.kind === "plan" && i.tier === (TIERS[want] ? want : "pro"); })[0] || opts.items[0];
        pick.item = first.id; if (first.days) pick.days = first.days;
      }
      if (!opts.signed_in) return askLogin(getLogin() ? "old" : "new");     // had a login that ended: log in again
      if (opts.me && !$("co-email").value) $("co-email").value = opts.me.email;
      drawPlans(); drawWho(); drawMethods();
      document.querySelectorAll("[data-contact]").forEach(function (b) { fill(b, contactLinks(opts.contact)); });
      $("co-loading").hidden = true; $("co-form").hidden = false;
      if (want === "credits" && !$("co-packs-box").hidden) { $("co-packs-box").open = true; $("co-packs-box").scrollIntoView(); }
    }).catch(function (x) { if (mine === run) failed(x); });
  }
  function failed(x) { $("co-loading").hidden = true; $("co-login").hidden = true; $("co-form").hidden = true; $("co-order").hidden = true; $("co-failed-text").textContent = x.message; $("co-failed").hidden = false; }
  function boot() {
    run++;
    $("co-login").hidden = true; $("co-form").hidden = true; $("co-order").hidden = true; $("co-failed").hidden = true; $("co-loading").hidden = false;
    var m = /(?:^|&)order=(\d+)\.([A-Za-z0-9_-]{43})/.exec(location.hash.replace(/^#/, ""));
    if (m) { remember(+m[1], m[2]); history.replaceState(null, "", location.pathname); }
    var last = m ? { id: +m[1], token: m[2] } : saved()[0];   // the link's own order, also where nothing can be saved
    if (!last) return start();
    // the newest order opens by itself while it still needs something; a finished one only when its link was opened
    api("status", { order_id: last.id, token: last.token }).then(function (d) {
      if (m || d.order.can_pay || d.order.need_details || d.order.status === "awaiting_confirmation" || d.order.status === "paid")
        return withOptions().catch(function () {}).then(function () { showOrder(d.order, last.token); });
      return start();
    }).catch(function (x) {
      if (x.status !== 404) return failed(x);
      forget(last.id);
      if (m) return failed(new Error("That order wasn't found."));
      return saved().some(function (o) { return o.id === last.id; }) ? start() : boot();   // can't be forgotten: no loop
    });
  }
  $("co-retry").addEventListener("click", boot);
  window.addEventListener("hashchange", function () { if (/order=\d+\./.test(location.hash)) boot(); });
  boot();
})();
