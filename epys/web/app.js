(() => {
"use strict";
const jsLog = (lvl, m) => { try { window.pywebview?.api?.js_log?.(lvl, m); } catch {} };
window.addEventListener("error", e => jsLog("error", `${e.message} @ ${e.filename}:${e.lineno}`));
window.addEventListener("unhandledrejection", e => jsLog("error", "promise: " + (e.reason?.stack || e.reason)));
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let api = null, S = { settings: {}, accounts: [] }, lang = "en";
let view = { kind: "view", id: "inbox" }, items = [], selId = null, cur = null, done = false, loading = false;

// ------------------------------------------------------------------ lingua
const t = (k, vars = {}) => {
  let s = (I18N[lang] && I18N[lang][k]) ?? I18N.en[k] ?? k;
  for (const [a, b] of Object.entries(vars)) s = s.replaceAll(`{${a}}`, b);
  return s;
};
function pickLang() {
  const l = S.settings.lang || "auto";
  lang = l === "auto" ? ((navigator.language || "en").toLowerCase().startsWith("it") ? "it" : "en") : l;
}
function applyI18n() {
  document.documentElement.lang = lang;
  $$("[data-i18n]").forEach(e => e.innerHTML = t(e.dataset.i18n));
  $$("[data-i18n-ph]").forEach(e => e.placeholder = t(e.dataset.i18nPh));
  $$("[data-i18n-title]").forEach(e => e.title = t(e.dataset.i18nTitle));
}
function applyTheme() { document.documentElement.dataset.theme = S.settings.theme === "light" ? "light" : "dark"; }

// ------------------------------------------------------------------ date (componenti locali, mai toISOString)
const pad = n => String(n).padStart(2, "0");
function sameDay(a, b) { return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate(); }
function shortDate(ts) {
  const d = new Date(ts * 1000), now = new Date(), y = new Date(now); y.setDate(now.getDate() - 1);
  if (sameDay(d, now)) return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (sameDay(d, y)) return t("yesterday");
  if (d.getFullYear() === now.getFullYear()) return d.toLocaleDateString(lang, { day: "numeric", month: "short" });
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()}`;
}
function longDate(ts) {
  const d = new Date(ts * 1000);
  return d.toLocaleDateString(lang, { weekday: "short", day: "numeric", month: "long", year: "numeric" }) + ` · ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
// ------------------------------------------------------------------ loghi e foto dei mittenti
const AV = {};                              // indirizzo -> {u: data URI o "", k: "photo" | "logo" | ""}
const AV_PAL = ["#5b7fd6", "#d0644f", "#3f9e7a", "#a465c8", "#c9922f", "#3d9fb0", "#c8577d", "#7a7fcf", "#6f9a3c", "#b0703f"];
function avColor(s) { let h = 0; for (const c of String(s || "")) h = (h * 31 + c.charCodeAt(0)) >>> 0; return AV_PAL[h % AV_PAL.length]; }
function initial(s) { const m = String(s || "?").replace(/^["'\s]+/, "").match(/[\p{L}\p{N}]/u); return (m ? m[0] : "?").toUpperCase(); }
function avHtml(addr, name, cls = "") {
  const a = String(addr || "").toLowerCase(), got = AV[a];
  if (got && got.u) return `<i class="av ${got.k} ${cls}" data-a="${esc(a)}"><img src="${got.u}" alt=""></i>`;
  return `<i class="av ${cls}" data-a="${esc(a)}" style="--c:${avColor(a || name)}">${esc(initial(name || a))}</i>`;
}
const avWant = new Set(); let avTimer = null;
function wantAvatars(addrs) {
  for (let a of addrs) { a = String(a || "").toLowerCase(); if (a.includes("@") && !(a in AV)) avWant.add(a); }
  if (avWant.size) { clearTimeout(avTimer); avTimer = setTimeout(flushAvatars, 40); }
}
async function flushAvatars() {
  const list = [...avWant]; avWant.clear();
  if (!list.length || !api) return;
  const r = await api.avatars(list);
  if (r.ok) applyAvatars(r.map);
}
function applyAvatars(map) {
  Object.assign(AV, map);
  for (const [a, v] of Object.entries(map)) {
    if (!v.u) continue;
    $$(`.av[data-a="${CSS.escape(a)}"]`).forEach(el => { el.classList.add(v.k); el.style.removeProperty("--c"); el.innerHTML = `<img src="${v.u}" alt="">`; });
  }
}
function size(b) { return b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(0)} KB` : `${(b / 1048576).toFixed(1)} MB`; }

// ------------------------------------------------------------------ eventi dal programma
window.Epys = {
  on(kind, d) {
    switch (kind) {
      case "sync_state": { const a = S.accounts.find(x => x.id === d.account); if (a) { a.state = d.state; a.detail = d.detail; } if (d.state !== "syncing") delete prog[d.account]; paintSync(); paintAccounts(); break; }
      case "sync_progress": onProgress(d); break;
      case "avatars": applyAvatars(d); break;
      case "photos_status": onPhotosStatus(d); break;
      case "mail_changed": scheduleReload(); break;
      case "account_added": closeModal(); toast(t("added", { a: d.address })); reloadAccounts(); break;
      case "account_error": onGoogleError(d); break;
      case "maxstate": showMax(d.max); break;
    }
  }
};
let reloadTimer = null;
function scheduleReload() {
  clearTimeout(reloadTimer);
  reloadTimer = setTimeout(async () => { await reloadAccounts(); if (view.kind !== "search") loadList(true); }, 700);
}

// ------------------------------------------------------------------ barra sinistra
const ICON = {
  inbox: '<svg viewBox="0 0 24 24"><path d="M3 13h5l2 3h4l2-3h5"/><path d="M5 5h14l2 8v6H3v-6z"/></svg>',
  sent: '<svg viewBox="0 0 24 24"><path d="M22 2L11 13M22 2l-7 20-4-9-9-4z"/></svg>',
  all: '<svg viewBox="0 0 24 24"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/></svg>',
  folder: '<svg viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
  clip: '<svg viewBox="0 0 24 24"><path d="M21 11l-8.5 8.5a5 5 0 0 1-7-7L14 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L15 7"/></svg>',
  file: '<svg viewBox="0 0 24 24"><path d="M14 3H6v18h12V7z"/><path d="M14 3v4h4"/></svg>',
};
function paintViews() {
  const unread = S.accounts.reduce((n, a) => n + (a.unread || 0), 0);
  const v = [["inbox", "v_inbox", unread], ["sent", "v_sent", 0], ["all", "v_all", 0]];
  $("#views").innerHTML = v.map(([id, k, n]) => `<button class="nav ${view.kind === "view" && view.id === id ? "active" : ""}" data-view="${id}">${ICON[id]}<span class="lbl">${t(k)}</span>${n ? `<span class="n">${n}</span>` : ""}</button>`).join("");
  $$("#views .nav").forEach(b => b.onclick = () => go({ kind: "view", id: b.dataset.view }));
}
function folderName(f) { const k = "f_" + f.id; return I18N[lang][k] ? t(k) : f.name; }
function paintAccounts() {
  paintViews();
  $("#accs").innerHTML = S.accounts.map(a => {
    const on = view.kind === "folder" && view.account === a.id;
    const bad = a.state === "reconnect" ? `<span class="badge">${t("reconnect")}</span>` : a.state === "offline" ? `<span class="badge warn">${t("st_offline")}</span>` : "";
    const fl = on ? `<div class="folders">${(a.folders.length ? a.folders : [{ id: "INBOX", name: "Inbox" }]).map(f =>
      `<button class="nav ${view.folder === f.id ? "active" : ""}" data-acc="${a.id}" data-folder="${esc(f.id)}">${ICON.folder}<span class="lbl">${esc(folderName(f))}</span></button>`).join("")}</div>` : "";
    return `<div class="acc"><button class="nav ${on && !view.folder ? "active" : ""}" data-acc="${a.id}" title="${esc(a.address)}${a.detail ? "\n" + esc(a.detail) : ""}">
      ${a.photo ? `<i class="sw ph" style="--c:${esc(a.color)}"><img src="${a.photo}" alt=""></i>` : `<i class="sw" style="background:${esc(a.color)}"></i>`}<span class="lbl">${esc(a.name || a.address)}</span>${bad || (a.unread ? `<span class="n">${a.unread}</span>` : "")}</button>${fl}</div>`;
  }).join("");
  $$("#accs .nav").forEach(b => b.onclick = () => {
    const a = S.accounts.find(x => x.id === +b.dataset.acc);
    if (!b.dataset.folder && a.state === "reconnect") return reconnect(a);
    go({ kind: "folder", account: a.id, folder: b.dataset.folder || "INBOX" });
  });
}
// avanzamento degli scaricamenti lunghi: account -> {done, total, t0, d0}
const prog = {};
function onProgress(d) {
  const p = prog[d.account];
  if (!p || p.total !== d.total || d.done < p.done) prog[d.account] = { done: d.done, total: d.total, t0: Date.now(), d0: d.done };
  else p.done = d.done;
  paintSync();
}
function progText() {
  const ps = Object.values(prog).filter(p => p.done < p.total);
  if (!ps.length) return null;
  const done = ps.reduce((s, p) => s + p.done, 0), total = ps.reduce((s, p) => s + p.total, 0);
  // stima del tempo che manca: solo quando ci sono abbastanza dati per non sparare numeri a caso
  let eta = "", left = 0;
  for (const p of ps) {
    const secs = (Date.now() - p.t0) / 1000, got = p.done - p.d0;
    if (secs < 4 || got < 10) { left = -1; break; }
    left = Math.max(left, (p.total - p.done) / (got / secs));
  }
  if (left > 0) eta = " · " + (left < 60 ? t("eta_s") : t("eta_m", { n: Math.ceil(left / 60) }));
  return { txt: t("st_download", { d: done.toLocaleString(lang), n: total.toLocaleString(lang) }) + eta, frac: done / total };
}
function paintSync() {
  const st = S.accounts.map(a => a.state);
  const dot = $("#syncPill .dot");
  let cls = "ok", txt = t("st_all_ok");
  if (!st.length) { cls = ""; txt = t("st_none"); }
  else if (st.includes("syncing")) { cls = "syncing"; txt = t("st_syncing"); }
  const bad = st.filter(s => ["reconnect", "error", "offline"].includes(s)).length;
  if (bad && !st.includes("syncing")) { cls = st.includes("reconnect") || st.includes("error") ? "reconnect" : "offline"; txt = t("st_n_problems", { n: bad }); }
  const pr = st.includes("syncing") ? progText() : null;
  if (pr) txt = pr.txt;
  $("#syncPill").classList.toggle("busy", !!pr);
  $("#syncBar").style.width = pr ? (pr.frac * 100).toFixed(1) + "%" : "0";
  $("#syncPill").title = pr ? pr.txt : t("sync_now");
  dot.className = "dot " + cls; $("#syncText").textContent = txt;
}

// ------------------------------------------------------------------ elenco
function viewArgs() {
  if (view.kind === "view") return [null, { inbox: "INBOX", sent: "SENT", all: null }[view.id]];
  return [view.account, view.folder];
}
function viewTitle() {
  if (view.kind === "search") return t("results", { q: view.q });
  if (view.kind === "view") return t("v_" + view.id);
  const a = S.accounts.find(x => x.id === view.account);
  const f = a && a.folders.find(x => x.id === view.folder);
  return `${a ? (a.name || a.address) : ""} · ${f ? folderName(f) : t("f_" + view.folder)}`;
}
function go(v) { view = v; selId = null; paintAccounts(); loadList(false); }
async function loadList(keep) {
  if (loading) return;
  loading = true;
  try {
    const r = view.kind === "search" ? await api.search(view.q) : await api.messages(...viewArgs(), null);
    if (!r.ok) { toast(errText(r), true); return; }
    items = r.items; done = view.kind === "search" || r.items.length < 200;
    if (!keep) selId = null;
    paintList();
  } finally { loading = false; }
}
async function loadMore() {
  if (done || loading || !items.length) return;
  loading = true;
  const last = items[items.length - 1];
  const r = await api.messages(...viewArgs(), [last.date, last.id]);
  loading = false;
  if (r.ok) { items = items.concat(r.items); done = r.items.length < 200; paintList(); }
}
function paintList() {
  $("#listTitle").textContent = viewTitle();
  const keys = view.kind === "search" ? ["n_msgs", "n_more"] : ["n_conv", "n_conv_more"];
  $("#listCount").textContent = items.length ? t(done ? keys[0] : keys[1], { n: items.length }) : "";
  const rows = $("#rows");
  if (!items.length) {
    rows.innerHTML = `<div class="list-empty">${!S.accounts.length ? t("empty_none") : view.kind === "search" ? t("no_results") : t("empty_list")}</div>`;
    return;
  }
  rows.innerHTML = items.map(m => `<div class="row ${m.unread ? "unread" : ""} ${m.id === selId ? "sel" : ""}" data-id="${m.id}">
    <i class="bar" style="background:${esc(m.color)}"></i>${avHtml(m.from_addr, m.from_name)}
    <div class="from"><span class="nm">${esc(m.from_name || m.from_addr)}</span>${m.n > 1 ? `<span class="cnt">${m.n}</span>` : ""}</div><div class="date">${shortDate(m.date)}</div>
    <div class="subj">${esc(m.subject || t("no_subject"))}</div>
    <div class="snip">${m.has_att ? ICON.clip : ""}<span>${esc(m.snippet)}</span></div></div>`).join("")
    + (done ? "" : `<button class="more" id="more">${t("load_more")}</button>`);
  $$(".row", rows).forEach(r => r.onclick = () => openMsg(+r.dataset.id));
  wantAvatars(items.map(m => m.from_addr));
  const mb = $("#more"); if (mb) mb.onclick = loadMore;
}
$("#rows").addEventListener("scroll", e => { const el = e.target; if (el.scrollTop + el.clientHeight > el.scrollHeight - 300) loadMore(); });
$("#rows").addEventListener("keydown", e => {
  if (!["ArrowDown", "ArrowUp", "Enter"].includes(e.key) || !items.length) return;
  e.preventDefault();
  let i = items.findIndex(m => m.id === selId);
  if (e.key === "ArrowDown") i = Math.min(items.length - 1, i + 1);
  if (e.key === "ArrowUp") i = Math.max(0, i - 1);
  openMsg(items[Math.max(0, i)].id);
  $(`.row[data-id="${items[Math.max(0, i)].id}"]`)?.scrollIntoView({ block: "nearest" });
});

// ------------------------------------------------------------------ lettura
// Una riga dell'elenco è una conversazione: si apre l'ultima email (nella ricerca, quella trovata) e sopra
// compaiono le altre, una riga ciascuna; un clic le apre.
let conv = [];
async function openMsg(id) {
  selId = id;
  $$(".row").forEach(r => r.classList.toggle("sel", +r.dataset.id === id));
  const r = await api.conversation(id);
  if (!r.ok) return toast(errText(r), true);
  conv = r.items.length ? r.items : [{ id }];
  const it = items.find(x => x.id === id);
  if (it && it.unread) { it.unread = false; $(`.row[data-id="${id}"]`)?.classList.remove("unread"); }
  if (r.was_unread && r.was_unread.length) reloadAccounts();
  const focus = view.kind === "search" ? id : conv[conv.length - 1].id;
  await showMsg(focus);
}
function paintConv(openId) {
  const box = $("#conv"), head = $("#convHead");
  box.hidden = head.hidden = conv.length < 2;
  if (conv.length < 2) { box.innerHTML = ""; return; }
  head.textContent = t("conv_n", { n: conv.length });
  box.innerHTML = conv.map(c => `<button class="conv-row ${c.id === openId ? "on" : ""} ${c.unread ? "unread" : ""}" data-cid="${c.id}">
    ${avHtml(c.from_addr, c.from_name, "sm")}<span class="nm">${esc(c.from_name || c.from_addr)}</span><span class="sn">${esc(c.snippet)}</span><span class="dt">${shortDate(c.date)}</span></button>`).join("");
  $$(".conv-row", box).forEach(b => b.onclick = () => showMsg(+b.dataset.cid));
  wantAvatars(conv.map(c => c.from_addr));
}
async function showMsg(id, showImages = false) {
  const r = await api.message(id, showImages);
  if (!r.ok) return toast(errText(r), true);
  const m = cur = r.message;
  $("#readerEmpty").hidden = true; $("#msg").hidden = false;
  $("#mSubject").textContent = (conv[0] && conv.length > 1 ? conv[0].subject : m.subject) || t("no_subject");
  paintConv(id);
  const name = m.from_name || m.from_addr;
  $("#mAvatar").innerHTML = avHtml(m.from_addr, name, "big");
  wantAvatars([m.from_addr]);
  $("#mFrom").textContent = name; $("#mAddr").textContent = m.from_name ? `<${m.from_addr}>` : "";
  const fmt = l => l.map(([n, a]) => n || a).join(", ");
  $("#mTo").textContent = [m.to.length ? `${t("to")} ${fmt(m.to)}` : "", m.cc.length ? `${t("cc")} ${fmt(m.cc)}` : ""].filter(Boolean).join(" · ");
  $("#mTo").title = [...m.to, ...m.cc].map(([n, a]) => n ? `${n} <${a}>` : a).join("\n");
  $("#mDate").textContent = longDate(m.date);
  $("#mAcc").innerHTML = `<i style="background:${esc(m.color)}"></i>${esc(m.account_address)}`;
  $("#imgBar").hidden = !m.images_blocked;
  $("#atts").innerHTML = m.attachments.filter(a => !a.cid || !m.html_safe.includes("data:")).map(a => `<div class="att">${ICON.file}<span class="nm" title="${esc(a.name)}">${esc(a.name)}</span><span class="sz">${size(a.size)}</span>
    <button data-open="${a.id}">${t("open")}</button><button data-save="${a.id}">${t("save")}</button></div>`).join("");
  $$("[data-open]").forEach(b => b.onclick = async () => { const r = await api.open_attachment(+b.dataset.open); if (!r.ok) toast(errText(r), true); });
  $$("[data-save]").forEach(b => b.onclick = async () => { const r = await api.save_attachment(+b.dataset.save); if (r.ok) toast(t("saved", { p: r.path })); else if (r.code !== "cancelled") toast(errText(r), true); });
  $("#body").srcdoc = m.html_safe;
}
$("#showImgs").onclick = () => cur && showMsg(cur.id, true);
$("#body").addEventListener("load", () => {
  // i link del messaggio si aprono nel browser di sistema, passando dal controllo del programma
  try {
    const doc = $("#body").contentDocument;
    if (!doc) return;
    doc.addEventListener("click", e => {
      const a = e.target.closest && e.target.closest("a[href]");
      if (!a) return;
      e.preventDefault();
      api.open_link(a.getAttribute("href"));
    }, true);
  } catch {}
});

// ------------------------------------------------------------------ ricerca
let qTimer = null;
$("#q").addEventListener("input", e => {
  clearTimeout(qTimer);
  const q = e.target.value.trim();
  qTimer = setTimeout(() => { if (q) { view = { kind: "search", q, back: view.kind === "search" ? view.back : view }; paintAccounts(); loadList(false); } else if (view.kind === "search") go(view.back || { kind: "view", id: "inbox" }); }, 220);
});
$("#q").addEventListener("keydown", e => {
  if (e.key === "Escape") { e.target.value = ""; if (view.kind === "search") go(view.back || { kind: "view", id: "inbox" }); e.target.blur(); }
  if (e.key === "ArrowDown") { e.preventDefault(); $("#rows").focus(); if (items.length) openMsg(items[0].id); }
});
document.addEventListener("keydown", e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); $("#q").focus(); $("#q").select(); }
  if (e.key === "Escape" && !$("#modal").hidden) closeModal();
});

// ------------------------------------------------------------------ finestre di dialogo
function openModal(html) { $("#modalCard").innerHTML = html; $("#modal").hidden = false; }
function closeModal() { $("#modal").hidden = true; $("#modalCard").innerHTML = ""; }
$("#modal").addEventListener("mousedown", e => { if (e.target.id === "modal") closeModal(); });
function errText(r) { const k = "e_" + r.code; return I18N[lang][k] ? t(k) : t("e_generic", { d: r.detail || r.code }); }
function toast(msg, bad = false) {
  const el = document.createElement("div"); el.className = "toast" + (bad ? " bad" : ""); el.textContent = msg;
  $("#toasts").append(el); setTimeout(() => el.remove(), bad ? 7000 : 4000);
}

const SVG_G = '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 12h8M16 8a6 6 0 1 0 1 6"/></svg>';
const SVG_KEY = '<svg viewBox="0 0 24 24"><circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M17 6l3 3M15 8l2 2"/></svg>';
const SVG_SRV = '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/></svg>';
function addAccount() {
  openModal(`<h3>${t("add_title")}</h3><p class="sub">${t("add_sub")}</p><div class="choices">
    <button class="choice" data-c="google">${SVG_G}<div><b>${t("c_google")}</b><span>${t("c_google_d")}</span></div></button>
    <button class="choice" data-c="gapp">${SVG_KEY}<div><b>${t("c_gapp")}</b><span>${t("c_gapp_d")}</span></div></button>
    <button class="choice" data-c="imap">${SVG_SRV}<div><b>${t("c_imap")}</b><span>${t("c_imap_d")}</span></div></button></div>
    <div class="actions"><button class="btn" id="mCancel">${t("cancel")}</button></div>`);
  $("#mCancel").onclick = closeModal;
  $$(".choice").forEach(b => b.onclick = () => ({ google: googleForm, gapp: gappForm, imap: imapForm })[b.dataset.c]());
}
function googleForm() {
  openModal(`<h3>${t("g_title")}</h3>
    ${S.google_client ? `<p class="sub">${t("g_have")} <button class="link" id="gPick">${t("g_change")}</button></p>` : googleGuide()}
    <div class="wait" id="gWait" hidden><i class="spin"></i><span>${t("g_wait")}</span></div><div class="err" id="gErr"></div>
    <div class="actions"><button class="btn" id="mBack">${t("back")}</button><button class="btn primary" id="gGo" ${S.google_client ? "" : "disabled"}>${t("g_login")}</button></div>`);
  $("#mBack").onclick = addAccount;
  $$("[data-copy]").forEach(btn => btn.onclick = async () => { const r = await api.copy_text(btn.dataset.copy); if (r.ok) { btn.textContent = t("copied"); setTimeout(() => btn.textContent = t("copy"), 1500); } });
  $("#gPick").onclick = async () => {
    const r = await api.pick_client_json();
    if (r.ok) { S.google_client = true; googleForm(); } else if (r.code !== "cancelled") $("#gErr").textContent = errText(r);
  };
  $("#gGo").onclick = async () => {
    $("#gErr").textContent = ""; $("#gWait").hidden = false; $("#gGo").disabled = true;
    const r = await api.add_gmail_google(null);
    if (!r.ok) { $("#gWait").hidden = true; $("#gGo").disabled = false; $("#gErr").textContent = errText(r); }
  };
}
function googleGuide() {
  const p = S.pages || {};
  const row = (k, v) => `<div class="copyrow"><span>${t(k)}</span><code>${esc(v)}</code><button class="btn small" data-copy="${esc(v)}">${t("copy")}</button></div>`;
  return `<p class="sub">${t("g_intro")}</p><ol class="steps">
    <li>${t("g_s1")}</li><li>${t("g_s2")}</li><li>${t("g_s3")}</li>
    <li>${t("g_s4")}${row("g_home", p.home)}${row("g_privacy", p.privacy)}${row("g_domain", p.domain)}</li>
    <li>${t("g_s5")}<div class="ways"><div class="way rec">${t("g_pub")}</div><div class="way">${t("g_test")}</div></div></li>
    <li>${t("g_s6")}</li></ol><button class="btn" id="gPick">${t("g_pick")}</button>`;
}
function onGoogleError(d) {
  const w = $("#gWait"); if (w) { w.hidden = true; $("#gGo").disabled = false; $("#gErr").textContent = errText(d); } else toast(errText(d), true);
}
function pwForm(title, steps, fields, submit) {
  openModal(`<h3>${title}</h3>${steps ? `<ol class="steps">${steps}</ol>` : ""}${fields}
    <div class="wait" id="pWait" hidden><i class="spin"></i><span>${t("checking")}</span></div><div class="err" id="pErr"></div>
    <div class="actions"><button class="btn" id="mBack">${t("back")}</button><button class="btn primary" id="pGo">${t("connect")}</button></div>`);
  $("#mBack").onclick = addAccount;
  const go = async () => {
    $("#pErr").textContent = ""; $("#pWait").hidden = false; $("#pGo").disabled = true;
    const r = await submit();
    $("#pWait").hidden = true; $("#pGo").disabled = false;
    if (r.ok) { closeModal(); toast(t("added", { a: r.address || "" })); reloadAccounts(); } else $("#pErr").textContent = errText(r);
  };
  $("#pGo").onclick = go;
  $$("#modalCard input").forEach(i => i.addEventListener("keydown", e => { if (e.key === "Enter") go(); }));
  $("#modalCard input")?.focus();
}
const field = (id, k, type = "text", val = "") => `<div class="field"><label for="${id}">${t(k)}</label><input id="${id}" type="${type}" value="${esc(val)}" autocomplete="off" spellcheck="false"></div>`;
function gappForm() {
  pwForm(t("gapp_title"), t("gapp_steps"), field("fA", "f_address", "email") + field("fP", "f_apppw", "password"),
    async () => { const a = $("#fA").value.trim(); const r = await api.add_imap(a, $("#fP").value, "", 993, "", "gmail_imap", null); r.address = a; return r; });
}
function imapForm() {
  pwForm(t("imap_title"), "", field("fA", "f_address", "email") + `<div class="grid2">${field("fH", "f_host")}${field("fPo", "f_port", "number", "993")}</div>`
    + field("fU", "f_user") + field("fP", "f_password", "password") + `<p class="note">${esc(t("imap_note"))}</p>`,
    async () => { const a = $("#fA").value.trim(); const r = await api.add_imap(a, $("#fP").value, $("#fH").value.trim(), +$("#fPo").value || 993, $("#fU").value.trim(), "imap", null); r.address = a; return r; });
  $("#fA").addEventListener("change", e => { const d = e.target.value.split("@")[1]; if (d && !$("#fH").value) $("#fH").value = "imap." + d; });
}
async function reconnect(a) {
  if (a.kind === "gmail_api") { googleForm(); return; }
  pwForm(t("reconnect_pw", { a: a.address }), "", field("fP", "f_password", "password"),
    async () => { const r = await api.reconnect(a.id, $("#fP").value); r.address = a.address; return r; });
}

// ------------------------------------------------------------------ impostazioni
function settingsForm() {
  const s = S.settings, opt = (v, k, cur) => `<option value="${v}" ${String(cur) === String(v) ? "selected" : ""}>${t(k)}</option>`;
  openModal(`<h3>${t("set_title")}</h3><div style="height:12px"></div>
    <div class="grid2" style="grid-template-columns:1fr 1fr"><div class="field"><label>${t("s_lang")}</label><select id="sLang">${opt("auto", "s_lang_auto", s.lang)}<option value="it" ${s.lang === "it" ? "selected" : ""}>Italiano</option><option value="en" ${s.lang === "en" ? "selected" : ""}>English</option></select></div>
    <div class="field"><label>${t("s_theme")}</label><select id="sTheme">${opt("dark", "s_dark", s.theme)}${opt("light", "s_light", s.theme)}</select></div></div>
    <div class="field"><label>${t("s_images")}</label><select id="sImg">${opt("never", "s_img_never", s.show_images)}${opt("always", "s_img_always", s.show_images)}</select></div>
    <div class="field"><label>${t("s_pics")}</label><select id="sPics"><option value="1" ${s.sender_pics ? "selected" : ""}>${t("s_pics_on")}</option><option value="0" ${s.sender_pics ? "" : "selected"}>${t("s_pics_off")}</option></select></div>
    <div class="field"><label>${t("s_limit")}</label><select id="sLim">${[500, 1000, 2000, 5000].map(n => `<option ${+s.initial_limit === n ? "selected" : ""}>${n}</option>`).join("")}</select></div>
    <div class="side-sec" style="margin:18px 0 4px">${t("s_accounts")}</div>
    ${S.accounts.map(a => `<div class="set-acc" data-id="${a.id}"><input type="color" value="${esc(a.color)}"><div class="nm"><input value="${esc(a.name)}"><div class="ad">${esc(a.address)}</div>${photoNote(a)}</div>
      ${a.state === "reconnect" ? `<button class="btn" data-rc="${a.id}">${t("reconnect")}</button>` : ""}<button class="btn danger" data-rm="${a.id}">${t("remove")}</button></div>`).join("")}
    <div class="actions"><button class="btn primary" id="sClose">${t("close")}</button></div>`);
  const save = async (k, v) => { const r = await api.set(k, v); if (r.ok) S.settings = r.settings; };
  $("#sLang").onchange = async e => { await save("lang", e.target.value); pickLang(); applyI18n(); settingsForm(); paintAccounts(); paintList(); paintSync(); };
  $("#sTheme").onchange = async e => { await save("theme", e.target.value); applyTheme(); };
  $("#sImg").onchange = e => save("show_images", e.target.value);
  $("#sLim").onchange = e => save("initial_limit", +e.target.value);
  $("#sPics").onchange = async e => {
    await save("sender_pics", e.target.value === "1");
    for (const k of Object.keys(AV)) delete AV[k];
    await reloadAccounts(); paintList(); if (cur) showMsg(cur.id);
  };
  $$("[data-prc]").forEach(b => b.onclick = () => reconnect(S.accounts.find(x => x.id === +b.dataset.prc)));
  $$(".set-acc").forEach(row => {
    const id = +row.dataset.id, nm = $(".nm input", row), col = $("input[type=color]", row);
    const upd = async () => { await api.rename_account(id, nm.value.trim(), col.value); reloadAccounts(); };
    nm.onchange = upd; col.onchange = upd;
  });
  $$("[data-rm]").forEach(b => b.onclick = async () => {
    const a = S.accounts.find(x => x.id === +b.dataset.rm);
    if (!confirm(t("s_remove_q", { a: a.address }))) return;
    await api.remove_account(a.id); await reloadAccounts(); settingsForm(); go({ kind: "view", id: "inbox" });
  });
  $$("[data-rc]").forEach(b => b.onclick = () => reconnect(S.accounts.find(x => x.id === +b.dataset.rc)));
  $("#sClose").onclick = closeModal;
}

function photoNote(a) {
  if (a.kind !== "gmail_api" || !S.settings.sender_pics) return "";
  if (a.photos === "scope") return `<div class="photo-note">${t("ph_scope")} <button class="link" data-prc="${a.id}">${t("reconnect")}</button></div>`;
  if (a.photos === "api_off") return `<div class="photo-note">${t("ph_api")}</div>`;
  return "";
}
let photoToast = false;
function onPhotosStatus(d) {
  const a = S.accounts.find(x => x.id === d.account);
  if (a) a.photos = d.status;
  if ((d.status === "scope" || d.status === "api_off") && !photoToast) { photoToast = true; toast(d.status === "scope" ? t("ph_toast") : t("ph_api").replace(/<[^>]+>/g, "")); }
  if (d.status === "ok") reloadAccounts();
}

// ------------------------------------------------------------------ finestra
const MAX_ICON = { max: '<svg viewBox="0 0 12 12"><rect x="2" y="2" width="8" height="8"/></svg>',
  restore: '<svg viewBox="0 0 12 12"><rect x="2" y="4" width="6" height="6"/><path d="M4 4V2h6v6H8"/></svg>' };
function showMax(m) { document.documentElement.classList.toggle("is-maximized", !!m); $("#wMax").innerHTML = m ? MAX_ICON.restore : MAX_ICON.max; }
$("#wMin").onclick = () => api.win_minimize();
$("#wMax").onclick = async () => showMax(await api.win_toggle_max());
$("#wClose").onclick = () => api.win_close();
function buildGrips() {
  for (const edge of ["n", "s", "e", "w", "ne", "nw", "se", "sw"]) {
    const g = document.createElement("div");
    g.className = `win-grip win-grip-${edge}`;
    g.addEventListener("pointerdown", async e => {
      if (e.button !== 0) return;
      e.preventDefault();
      const sx = e.screenX, sy = e.screenY;
      if (await api.begin_resize(edge, screenX, screenY, outerWidth, outerHeight) === true) return;
      try { g.setPointerCapture(e.pointerId); } catch {}
      const mv = ev => api.resize_by(Math.round(ev.screenX - sx), Math.round(ev.screenY - sy));
      const up = () => { g.removeEventListener("pointermove", mv); g.removeEventListener("pointerup", up); api.end_resize(); };
      g.addEventListener("pointermove", mv); g.addEventListener("pointerup", up);
    });
    document.body.append(g);
  }
}
$("#themeBtn").onclick = async () => { const r = await api.set("theme", S.settings.theme === "light" ? "dark" : "light"); S.settings = r.settings; applyTheme(); };
$("#syncPill").onclick = () => api.sync_now(null);
$("#refresh").onclick = () => api.sync_now(view.kind === "folder" ? view.account : null);
$("#addAcc").onclick = addAccount;
$("#openSettings").onclick = settingsForm;

// ------------------------------------------------------------------ avvio
async function reloadAccounts() {
  const r = await api.accounts();
  if (r.ok) { S.accounts = r.accounts; paintAccounts(); paintSync(); }
}
async function boot() {
  api = window.pywebview.api;
  const r = await api.state();
  if (!r.ok) throw new Error(r.detail || r.code);
  S = r; pickLang(); applyTheme(); applyI18n();
  $("#ver").textContent = "v" + S.version;
  showMax(S.max); buildGrips();
  paintAccounts(); paintSync();
  await loadList(false);
  if (!S.accounts.length) addAccount();
}
let booted = false;
const tryBoot = () => { if (booted || !(window.pywebview && window.pywebview.api && window.pywebview.api.state)) return; booted = true; boot().catch(e => { booted = false; jsLog("error", "boot: " + (e.stack || e)); toast(String(e.message || e), true); }); };
window.addEventListener("pywebviewready", tryBoot);
for (const ms of [300, 1000, 2500, 5000]) setTimeout(tryBoot, ms);
})();
