/* TS7700-style Management Interface of the HERC-SE tape library console.
   Pages after the TS7700 MI's icons: Systems (Grid Summary, Cluster Summary), Monitor
   (Events, Performance), Virtual (Virtual Tape Drives, Virtual Volumes,
   Categories), Constructs, Access (Users, Roles), Settings (Cluster Settings,
   Host Attachments). State from /api/state, refreshed when the console says
   it changed (/api/events). The drawings are original. */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const when = (t) => (t ? new Date(t * 1000).toLocaleString() : "-");
const bytes = (n) => (n >= 1 << 30 ? `${(n / (1 << 30)).toFixed(2)} GiB` : n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MiB` : n >= 1024 ? `${(n / 1024).toFixed(1)} KiB` : `${n} B`);
let S = null, INFO = null, PAGE = "cluster", timer = null;
const SEL = { vols: new Set(), drives: new Set(), filter: "", ctab: "sg" };

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || (opts.body !== undefined ? "POST" : "GET"), credentials: "same-origin",
    headers: opts.body !== undefined ? { "Content-Type": "application/json" } : {},
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  let j = {};
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (r.status === 401 && !opts.anon) { logon("Your session ended. Log in again."); throw new Error("Not logged in"); }
  if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
  return j;
}
const can = (what) => S && S.me.can.includes(what);

// ------------------------------------------------------------ drawings

const ICON = (body) => `<svg viewBox="0 0 32 32" fill="none" stroke="#f4f4f4" stroke-width="1.6">${body}</svg>`;
const ICONS = {
  systems: ICON(`<rect x="6" y="4" width="20" height="24" rx="1"/><path d="M9 9h14M9 13h14M9 17h14"/><circle cx="22" cy="23" r="1.4" fill="#f4f4f4"/>`),
  monitor: ICON(`<rect x="4" y="6" width="24" height="16" rx="1"/><path d="M7 18l5-6 4 4 4-7 5 9M12 26h8"/>`),
  virtual: ICON(`<rect x="5" y="9" width="22" height="14" rx="2"/><circle cx="12" cy="16" r="3.5"/><circle cx="20" cy="16" r="3.5"/><path d="M12 12.5h8"/>`),
  constructs: ICON(`<path d="M16 4l11 6v12l-11 6-11-6V10z"/><path d="M5 10l11 6 11-6M16 16v12"/>`),
  access: ICON(`<rect x="8" y="14" width="16" height="13" rx="1"/><path d="M11 14v-4a5 5 0 0110 0v4"/><circle cx="16" cy="20" r="1.6" fill="#f4f4f4"/>`),
  service: ICON(`<path d="M20 5a6 6 0 00-6 8L5 22l3 3 9-9a6 6 0 008-6l-3 3-3-1-1-3z"/>`),
  settings: ICON(`<circle cx="16" cy="16" r="4"/><path d="M16 4v4M16 24v4M4 16h4M24 16h4M7.5 7.5l2.8 2.8M21.7 21.7l2.8 2.8M7.5 24.5l2.8-2.8M21.7 10.3l2.8-2.8"/>`),
};
// ------------------------------------------------------------ dialogs

function dialog(title, html, buttons = [["Close"]], onOpen) {
  return new Promise((resolve) => {
    const V = $("#veil");
    V.innerHTML = `<div class="dlg"><div class="hd">${esc(title)}</div><div class="bd">${html}</div>
      <div class="ft">${buttons.map((b, i) => `<button data-i="${i}" class="${i === buttons.length - 1 && buttons.length > 1 ? "pri" : ""}">${esc(b[0])}</button>`).join("")}</div></div>`;
    V.classList.remove("hidden");
    const body = $(".bd", V);
    if (onOpen) onOpen(body);
    $$(".ft button", V).forEach((btn) => {
      btn.onclick = async () => {
        const b = buttons[+btn.dataset.i];
        if (b[1]) {
          const r = await b[1](body);
          if (r === false) return;
        }
        V.classList.add("hidden");
        resolve(b[0]);
      };
    });
  });
}
const field = (label, input) => `<div class="row"><label class="f">${esc(label)}</label>${input}</div>`;

/* Runs one API request for a dialog: shows the error in the dialog and keeps
   it open, or closes it and refreshes. */
async function act(body, path, opts) {
  try {
    const r = await api(path, opts);
    await refresh();
    show(PAGE);
    return r;
  } catch (e) {
    $(".err", body).textContent = e.message;
    return false;
  }
}

// ------------------------------------------------------------ logon

async function start() {
  INFO = await api("/api/info", { anon: true });
  document.title = `${INFO.name} - ${brand()[1]}`;
  if (INFO.session && !INFO.session.must_change) return enter();
  logon();
}

function logon(message = "", ctx = null) {
  $("#shell").classList.add("hidden");
  const L = $("#logon");
  L.classList.remove("hidden");
  L.innerHTML = `<div class="card"><div><h1>${brand()[0]}</h1><h2>${esc(brand()[1].replace(/^\S+ /, ""))} &middot; ${esc(INFO.name)}</h2>
    <form autocomplete="off">${ctx ? `<div style="font-size:12px;color:#b28600">Your password has expired. Choose a new password.</div>
        <label>New password</label><input type="password" name="new">
        <label>Confirm new password</label><input type="password" name="confirm">
        ${ctx.needs_setup_key ? `<label>Setup key (shown where the tape library console was started)</label><input type="text" name="key">` : ""}`
      : `<label>Username</label><input type="text" name="user" autofocus><label>Password</label><input type="password" name="password">`}
      <button type="submit">${ctx ? "Change password" : "Log in"}</button><div class="err">${esc(message)}</div></form></div>
    <div>${clusterArt()}</div><div class="msg">${esc(INFO.login_message || "")}</div></div>`;
  const f = $("form", L);
  f.onsubmit = async (e) => {
    e.preventDefault();
    try {
      if (!ctx) {
        const j = await api("/api/login", { body: { user: f.user.value.trim(), password: f.password.value }, anon: true });
        if (j.must_change) return logon("", { old: f.password.value, needs_setup_key: j.needs_setup_key });
        return enter();
      }
      if (f.new.value !== f.confirm.value) throw new Error("The passwords do not match.");
      await api("/api/password", { body: { old: ctx.old, new: f.new.value, setup_key: f.key ? f.key.value : "" }, anon: true });
      enter();
    } catch (x) { $(".err", f).textContent = x.message; }
  };
}

async function enter() {
  $("#logon").classList.add("hidden");
  $("#shell").classList.remove("hidden");
  await refresh();
  chrome();
  listen();
  show(PAGE);
}

async function refresh() { S = await api("/api/state"); return S; }

function listen() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/events`);
  ws.onmessage = () => {
    clearTimeout(timer);
    timer = setTimeout(async () => { if (!$("#veil").classList.contains("hidden")) return; await refresh(); show(PAGE); }, 400);
  };
  ws.onclose = () => setTimeout(() => { if (S) listen(); }, 3000);
}

// ------------------------------------------------------------ chrome

const MENU = [
  ["systems", "Systems", [["grid", "Grid Summary"], ["cluster", "Cluster Summary"], ["library", "Physical Library"]]],
  ["monitor", "Monitor", [["events", "Events"], ["performance", "Performance"]]],
  ["virtual", "Virtual", [["drives", "Virtual Tape Drives"], ["volumes", "Virtual Volumes"], ["categories", "Categories"]]],
  ["constructs", "Constructs", [["sg", "Storage Groups"], ["mc", "Management Classes"], ["sc", "Storage Classes"], ["dc", "Data Classes"]]],
  ["access", "Access", [["users", "Users"], ["roles", "Roles and Permissions"]]],
  ["settings", "Settings", [["clusterset", "Cluster Settings"], ["hosts", "Host Attachments"]]],
  ["service", "Service", [["libreq", "Library Request"], ["tssc", "Service Console (TSSC)"]]],
];
const TITLE = Object.fromEntries(MENU.flatMap(([k, t, o]) => o.map(([p, n]) => [p, [k, t, n]])));
/* The model (tape.sh --model): a TS7760, a 3494 with a VTS B20 or a manual
   3480 subsystem have different pages. */
const NEED = { library: "physical", categories: "categories", sg: "constructs", mc: "constructs", sc: "constructs", dc: "constructs", libreq: "lireq" };
const feat = (f) => (S ? S.system.features : INFO.features || []).includes(f);
const BRAND = { ts7760: ["TS7700", "TS7700 Management Interface"], vts: ["3494 VTS", "TotalStorage ETL Specialist"],
  3480: ["3480", "3480 Tape Subsystem Console"] };
const brand = () => BRAND[(S ? S.system.model : INFO.model) || "ts7760"] || BRAND.ts7760;
const menu = () => MENU.map(([k, t, o]) => [k, t, o.filter(([p]) => !NEED[p] || feat(NEED[p]))]).filter(([, , o]) => o.length);

/* The banner after the TS7700 MI's: the composite library and cluster as a
   breadcrumb, the product name, the event bell, help and the user menu. The
   bottom bar: the LI REQ Command panel and the cluster's gauges. */
function chrome() {
  const role = S.roles.find((r) => r.id === S.me.groups[0])?.name || S.me.groups[0];
  $("#top").innerHTML = `<span class="brand">${brand()[0]}</span><span class="crumb"></span><span class="product">${brand()[1]}</span><span class="sp"></span>
    <span class="mono ident" style="color:#a8a8a8"></span>
    <span class="bell" title="Events">&#x1F514;<b class="hidden"></b></span><span class="help" title="Help">?</span>
    <span class="user">${esc(S.me.user)} (${esc(role)}) &#x25BE;</span>`;
  $("#top .user").onclick = (e) => popMenu(e, [["Change password", changePassword], ["Log out", logout]]);
  $("#top .bell").onclick = () => { localStorage.setItem("tl-seen", String(Date.now() / 1000)); show("events"); };
  $("#top .help").onclick = () => dialog("Help", `<p>This is the HERC-SE tape library console, after the TS7700 Management Interface.</p>
    <p>The icons on the left open the pages. <b>LI REQ Command</b> at the bottom issues LIBRARY REQUEST commands as a host would.
    The gauges show the tape volume cache, the copy queue (a one-cluster grid copies nothing) and the cluster's health.</p>
    <p>Messages: TL0xxxE are this console's errors; hosts get CBR1280I for LI REQ.</p>
    ${feat("rest") ? `<p><b>RESTful API</b>: POST <span class="mono">/api/v1/token</span> with a user ID and password gives a token (valid for the session
    timeout); then GET <span class="mono">/api/v1/clusters</span>, <span class="mono">categories</span>, <span class="mono">virtualVolumes</span>,
    <span class="mono">virtualDrives</span>, <span class="mono">storageGroups</span>, <span class="mono">managementClasses</span>,
    <span class="mono">storageClasses</span>, <span class="mono">dataClasses</span> and <span class="mono">events</span> with the token as a
    bearer token, and <span class="mono">/api/docs</span> for the description document.</p>` : ""}`);
  $("#rail").innerHTML = menu().map(([k, t]) => `<div class="ic" data-k="${k}" title="${t}">${ICONS[k]}</div>`).join("");
  $$("#rail .ic").forEach((el) => { el.onmouseenter = () => fly(el); el.onclick = () => fly(el); });
  $("#status").innerHTML = `<span class="lireq-b" id="lireq-b">LI REQ Command &#x25B4;</span><span class="sp" style="flex:1"></span>
    <span class="gauge" id="g-cache" title="Physical Cache"><i></i><span></span></span>
    <span class="gauge blue" id="g-copy" title="Copy Queue"><i></i><span></span></span>
    <span class="gauge" id="g-health" title="Health"><i style="width:100%"></i><span></span></span>`;
  $("#lireq-b").onclick = () => { $("#lireq").classList.toggle("hidden"); drawLireq(); };
  if (!feat("lireq")) $("#lireq-b").classList.add("hidden");
  $("#g-cache").onclick = () => show("cluster");
  $("#g-health").onclick = () => show("cluster");
}

function statusBar() {
  const m = S.summary, svc = S.system.state === "service";
  const pct = m.cache_size ? (100 * m.cache_used / m.cache_size) : 0;
  $("#g-cache i").style.width = `${Math.max(pct, 0.5).toFixed(1)}%`;
  $("#g-cache span").textContent = `Physical Cache: ${pct.toFixed(1)}% (${bytes(m.cache_used)})`;
  const q = m.premigration_queue || 0;
  $("#g-copy i").style.width = S.back.enabled ? `${Math.min(100, q * 10)}%` : "0%";
  $("#g-copy span").textContent = S.back.enabled ? `Premigration Queue: ${q} volume(s)` : "Copy Queue: 0 GiB";
  $("#g-health").classList.toggle("warn", svc);
  $("#g-health span").textContent = svc ? "Health: Service Prep" : "Health: Normal";
  const seen = +(localStorage.getItem("tl-seen") || 0);
  const n = S.events.filter((e) => e.severity !== "info" && e.time > seen).length;
  const b = $("#top .bell b");
  b.textContent = n > 99 ? "99+" : n;
  b.classList.toggle("hidden", !n);
}

/* LI REQ Command: LIBRARY REQUEST from the MI, as though from a host. The
   Library Request page shows the same history. */
const REQ = { history: [] };
async function issueRequest(kw) {
  const keywords = kw.split(",").map((k) => k.trim()).filter(Boolean);
  try {
    const r = await api("/api/request", { body: { keywords } });
    REQ.history.push(`LI REQ,${S.system.library_id},${keywords.join(",").toUpperCase()}`, ...r.lines.map((l, i) => (i ? "         " : "CBR1280I ") + l), "");
  } catch (e) { REQ.history.push(`LI REQ,${S.system.library_id},${kw.toUpperCase()}`, e.message, ""); }
  REQ.history = REQ.history.slice(-400);
  if (PAGE === "libreq") show("libreq");
  drawLireq();
}
function drawLireq() {
  const L = $("#lireq");
  if (L.classList.contains("hidden")) return;
  if (!$("#lq-kw", L)) {
    L.innerHTML = `<div class="hd"><b>LI REQ Command</b><span class="mono" id="lq-pre"></span><input class="mono" id="lq-kw" placeholder="STATUS,GRID" style="width:300px">
      <button class="btn pri" id="lq-go">Issue</button><button class="btn" id="lq-help">Keywords</button><button class="btn" id="lq-clr">Clear</button>
      <span class="sp" style="flex:1"></span><button class="btn" id="lq-x" title="Close">&#x2715;</button></div><pre id="lq-out"></pre>`;
    const go = () => issueRequest($("#lq-kw").value || "STATUS");
    $("#lq-go").onclick = go;
    $("#lq-kw").onkeydown = (e) => { if (e.key === "Enter") go(); };
    $("#lq-help").onclick = () => issueRequest("HELP");
    $("#lq-clr").onclick = () => { REQ.history = []; drawLireq(); if (PAGE === "libreq") show("libreq"); };
    $("#lq-x").onclick = () => L.classList.add("hidden");
  }
  $("#lq-pre").textContent = `LI REQ,${S.system.library_id},`;
  $("#lq-out").textContent = REQ.history.join("\n");
  $("#lq-out").scrollTop = 1e9;
  $("#lq-kw").focus();
}

function fly(el) {
  $$(".fly").forEach((f) => f.remove());
  $$("#rail .ic").forEach((x) => x.classList.remove("open"));
  const [, t, opts] = menu().find(([k]) => k === el.dataset.k);
  el.classList.add("open");
  const f = document.createElement("div");
  f.className = "fly";
  f.style.top = `${el.offsetTop}px`;
  f.innerHTML = `<div class="t">${t}</div>` + opts.map(([p, n]) => `<div class="o" data-p="${p}">${n}</div>`).join("");
  $("#rail").appendChild(f);
  $$(".o", f).forEach((o) => {
    o.onclick = () => {
      f.remove(); el.classList.remove("open");
      if (o.dataset.p === "tssc" || o.dataset.p === "library") window.open(`/${o.dataset.p}`, "_blank");    // their own pages
      else show(o.dataset.p);
    };
  });
  const away = (e) => { if (!f.contains(e.target) && e.target !== el && !el.contains(e.target)) { f.remove(); el.classList.remove("open"); document.removeEventListener("mousemove", away); } };
  setTimeout(() => document.addEventListener("mousemove", away), 50);
}

function popMenu(e, items) {
  $$(".menu").forEach((m) => m.remove());
  const m = document.createElement("div");
  m.className = "menu";
  const r = e.currentTarget.getBoundingClientRect();
  m.style.left = `${Math.min(r.left, innerWidth - 240)}px`;
  m.style.top = `${r.bottom + 2}px`;
  m.innerHTML = items.map(([t, , off], i) => `<div data-i="${i}" class="${off ? "off" : ""}">${esc(t)}</div>`).join("");
  document.body.appendChild(m);
  $$("div", m).forEach((d) => { d.onclick = () => { if (d.classList.contains("off")) return; m.remove(); items[+d.dataset.i][1](); }; });
  setTimeout(() => document.addEventListener("click", () => m.remove(), { once: true }), 0);
}

async function logout() {
  await api("/api/logout", { body: {}, anon: true }).catch(() => {});
  S = null;
  INFO = await api("/api/info", { anon: true });
  logon("You are logged out.");
}

async function changePassword() {
  await dialog("Change password", field("Current password", `<input type="password" name="old">`) + field("New password", `<input type="password" name="new">`)
    + field("Confirm new password", `<input type="password" name="c">`) + `<div class="err"></div>`,
  [["Cancel"], ["Change", async (b) => {
    if ($("[name=new]", b).value !== $("[name=c]", b).value) { $(".err", b).textContent = "The passwords do not match."; return false; }
    return act(b, "/api/password", { body: { old: $("[name=old]", b).value, new: $("[name=new]", b).value } });
  }]]);
}

function show(page) {
  const same = page === PAGE;     // a refresh of the page: an open Customize Columns panel stays
  PAGE = page;
  const [k, t, n] = TITLE[page] || TITLE.cluster;
  $$("#rail .ic").forEach((x) => x.classList.toggle("on", x.dataset.k === k));
  $("#top .crumb").innerHTML = `<a data-p="grid">${esc(S.system.composite_id)}</a> &rsaquo; <a data-p="cluster">${esc(S.system.name)}</a> &rsaquo; ${esc(t)} &rsaquo; <b>${esc(n)}</b>`;
  $$("#top .crumb a").forEach((a) => { a.onclick = () => show(a.dataset.p); });
  $("#top .ident").innerHTML = `${esc(S.system.mtm)} &middot; library ${esc(S.system.library_id)}`;
  const sc = $("#work").scrollTop;
  if (!same) $$(".cols").forEach((c) => c.remove());
  (PAGES[page] || PAGES.cluster)();
  $("#work").scrollTop = sc;
  statusBar();
  drawLireq();
}
const page = (title, sub, inner) => `<div class="page"><h3>${esc(title)}</h3><div class="sub">${sub}</div>${inner}</div>`;

// ------------------------------------------------------------ pages

const PAGES = {};

/* Grid Summary: the composite library and its clusters. A HERC-SE library
   is a one-cluster grid. */
PAGES.grid = () => {
  const y = S.system, m = S.summary, svc = y.state === "service", G = S.grid;
  const peers = G ? G.clusters.filter((c) => !c.self) : [];
  const n = 1 + peers.length;
  const card = (c) => `<div class="c" ${c.self ? 'id="c0"' : ""}>${clusterArt(150)}<div><span class="health ${c.self ? (svc ? "warn" : "") : (c.reachable ? "" : "bad")}"></span><b>${esc(c.name)}</b></div>
    <div style="font-size:12px;color:#525252">Cluster ${c.cluster_id} &middot; ${esc(c.library_id || "")} &middot; ${c.self ? (svc ? "Service Prep" : "Online") : (c.reachable ? "Online" : "Unreachable")}</div></div>`;
  $("#work").innerHTML = page("Grid Summary", `Composite library ${esc(y.composite_id)} &middot; ${n} cluster${n > 1 ? "s" : ""}`,
    `<div class="bar"><button class="btn" id="acts">Actions &#x25BE;</button>${lastRefresh()}</div>
    <div class="floor"><div class="comp"><b>Composite library</b> ${esc(y.composite_id)}<br>Grid network: ${n > 1 ? `${n} clusters` : "none (one cluster)"}<br>
      Copy queue: ${peers.reduce((t, c) => t + (c.queue || 0), 0)} volume(s)</div>
      <div class="clus">${(G ? G.clusters : [{ self: true, cluster_id: 0, name: y.name, library_id: y.library_id }]).map(card).join("")}</div></div>
    <table class="grid" style="margin-top:14px"><thead><tr><th>Cluster</th><th>Name</th><th>Distributed library</th><th>State</th>
      <th>Volumes owned</th><th>Copy queue</th><th>Ownership Takeover Mode</th></tr></thead><tbody>
      <tr id="gr0" style="cursor:pointer"><td>${G ? G.cluster_id : 0} (this cluster)</td><td>${esc(y.name)}</td><td class="mono">${esc(y.library_id)}</td>
        <td class="${svc ? "warn" : "ok"}">${svc ? "Service Prep" : "Online"}</td><td>${G ? G.clusters[0].owned : m.volumes}</td><td>-</td><td>-</td></tr>
      ${peers.map((c) => `<tr><td>${c.cluster_id}</td><td>${esc(c.name)}</td><td class="mono">${esc(c.library_id || "")}</td>
        <td class="${c.reachable ? "ok" : "bad"}" title="${esc(c.error || "")}">${c.reachable ? "Online" : "Unreachable"}</td><td>${c.owned}</td>
        <td>${c.queue === null ? "-" : `${c.queue} volume(s)`}</td><td class="${c.takeover ? "warn" : ""}">${c.takeover ? "Enabled" : "Disabled"}</td></tr>`).join("")}</tbody></table>
    ${n > 1 ? "" : `<p class="sub" style="margin-top:10px">HERC-SE: another tape library console joins this cluster's grid with Actions > Join Grid there, given this cluster's address and grid key (Actions > Grid Key).</p>`}`);
  $("#c0").onclick = $("#gr0").onclick = () => show("cluster");
  refreshWire();
  $("#acts").onclick = (e) => popMenu(e, [["Cluster Summary", () => show("cluster")],
    ...(feat("lireq") ? [["Library Request (LI REQ,STATUS,GRID)", () => { $("#lireq").classList.remove("hidden"); issueRequest("STATUS,GRID"); }]] : []),
    ["Join Grid...", joinGrid, !can("settings") || n > 1],
    ["Grid Key...", gridKey, !can("settings")],
    ...peers.map((c) => [`Ownership Takeover Mode: cluster ${c.cluster_id} ${c.takeover ? "(disable)" : "(enable)"}...`, () => takeoverMode(c), !can("settings")])]);
};

async function joinGrid() {
  await dialog("Join Grid", `<p>This cluster joins the grid of another tape library console. It must have no virtual volumes; it takes the grid's
    composite library ID, categories and constructs, and the volumes of the grid are copied to it.</p>
    ${field("Address of a cluster of the grid", `<input type="text" name="u" placeholder="https://tapelib1:9980">`)}
    ${field("That cluster's grid key (its Grid Summary > Actions > Grid Key)", `<input type="text" name="k">`)}
    ${field("This cluster's address, as the other clusters reach it", `<input type="text" name="m" value="${esc(location.origin)}">`)}
    ${field("That cluster's certificate (SHA-256), for https:// (blank: the one it shows)", `<input type="text" name="f">`)}<div class="err"></div>`,
  [["Cancel"], ["Join", (b) => act(b, "/api/grid/mi/join", { body: { url: $("[name=u]", b).value.trim(), key: $("[name=k]", b).value.trim(),
    my_url: $("[name=m]", b).value.trim(), fingerprint: $("[name=f]", b).value.trim() } })]]);
}

async function gridKey() {
  try {
    const r = await api("/api/grid/mi/key");
    await dialog("Grid Key", `<p>Cluster ${r.cluster_id}. Another cluster joins this cluster's grid with this key (Join Grid). Keep it as safely as a password:
      with it, a console can read and change this cluster's volumes.</p><p class="mono" style="word-break:break-all">${esc(r.key)}</p>`);
  } catch (e) { dialog("Grid Key", `<p>${esc(e.message)}</p>`); }
}

async function takeoverMode(c) {
  const on = !c.takeover;
  await dialog(`Ownership Takeover Mode - cluster ${c.cluster_id}`, on
    ? `<p>Enable it only when cluster ${c.cluster_id} (${esc(c.name)}) is down: this cluster then takes ownership of its volumes when a host mounts them,
      with the latest copy the grid still has. If that cluster is in fact running, both could write the same volume.</p><div class="err"></div>`
    : `<p>Disable Ownership Takeover Mode for cluster ${c.cluster_id} (${esc(c.name)}).</p><div class="err"></div>`,
  [["Cancel"], [on ? "Enable" : "Disable", (b) => act(b, "/api/grid/mi/takeover", { method: "PUT", body: { cluster: String(c.cluster_id), on } })]]);
}

/* Cluster Summary: an original drawing of the cluster's frame whose parts
   show their details, the Actions menu (identification, cluster state,
   the summary as CSV) and the cluster's figures. */
const PARTS = {
  node: ["Server (vNode / hNode)", (y, m) => `Virtualization node: ${y.drives} virtual 3490E drives, ${m.drives_in_use} in use.<br>Hierarchical storage node: manages the tape volume cache.<br>Machine type-model ${esc(y.mtm)}, serial ${esc(y.serial)}.`],
  ctl: ["Cache controller", (y, m) => `Tape volume cache: ${bytes(m.cache_used)} used of ${bytes(m.cache_size)}.<br>Directory: <span class="mono">${esc(y.cache)}</span>`],
  exp: ["Cache expansion drawers", (y, m) => `${m.volumes} virtual volumes held as HET files in the cache.`],
  tssc: ["System console", () => `The service console of the cluster: events and service tasks (Service menu).`],
  sw: ["Network switches", (y, m) => `${m.hosts} host attachment(s): each host's Support Element attaches over the network.`],
};
function clusterArt(w = 180, parts = false) {
  // an original drawing of a cluster frame: server, cache controller and drawers, console and switches
  const P = (k) => (parts ? `data-part="${k}"` : "");
  let d = "";
  for (let i = 0; i < 4; i++) d += `<rect ${P("exp")} x="24" y="${108 + i * 20}" width="112" height="15" fill="#3a3d42" stroke="#111"/><circle cx="128" cy="${115 + i * 20}" r="2" fill="#42be65"/>`;
  return `<svg viewBox="0 0 160 240" width="${w}"><rect x="14" y="6" width="132" height="228" rx="4" fill="#1f2124" stroke="#000"/>
    <rect x="24" y="14" width="112" height="18" fill="#0f62fe"/><text x="80" y="27" fill="#fff" font-size="10" text-anchor="middle" font-family="Helvetica">${esc(S ? S.system.label : INFO.label || "TS7760")}</text>
    <rect ${P("sw")} x="24" y="38" width="112" height="10" fill="#2d3035" stroke="#111"/>${[0, 1, 2, 3, 4, 5, 6, 7].map((i) => `<rect x="${30 + i * 12}" y="41" width="7" height="4" fill="#8d8d8d"/>`).join("")}
    <rect ${P("node")} x="24" y="54" width="112" height="22" fill="#33373c" stroke="#111"/><circle cx="128" cy="65" r="2.2" fill="${S && S.system.state === "service" ? "#f1c21b" : "#42be65"}"/>
    <rect ${P("tssc")} x="24" y="80" width="112" height="8" fill="#2a2c30" stroke="#111"/>
    <rect ${P("ctl")} x="24" y="92" width="112" height="13" fill="#454950" stroke="#111"/><circle cx="128" cy="98" r="2" fill="#4589ff"/>${d}
    <rect x="24" y="196" width="112" height="30" fill="#191b1e" stroke="#111"/></svg>`;
}
PAGES.cluster = () => {
  const y = S.system, m = S.summary, svc = y.state === "service";
  const pct = m.cache_size ? (100 * m.cache_used / m.cache_size) : 0;
  const part = SEL.part && PARTS[SEL.part];
  $("#work").innerHTML = page("Cluster Summary", `${esc(y.name)} &middot; distributed library ${esc(y.library_id)} &middot; composite library ${esc(y.composite_id)}`,
    `<div class="bar"><button class="btn" id="acts">Actions &#x25BE;</button>${lastRefresh()}</div>
    <div class="csum"><div class="cluster-art">${clusterArt(260, true)}<div style="font-size:12px;color:#525252;text-align:center">Select a part of the cluster for its details.</div></div><div>
      ${part ? `<div class="card2" id="part"><h4><span class="health"></span>${esc(part[0])}</h4><div>${part[1](y, m)}</div></div>` : ""}
      ${svc ? `<div class="card2" style="border-color:#f1c21b"><h4><span class="health warn"></span>Service Prep</h4>The cluster refuses new mounts; the mounted volumes stay until they are unloaded. Actions &gt; Cluster State &gt; Online ends it.</div>` : ""}
      <div class="tiles"><div class="tile"><div class="v">${m.volumes}</div><div class="l">Virtual volumes</div></div>
        <div class="tile"><div class="v">${m.scratch}</div><div class="l">Scratch volumes</div></div>
        <div class="tile"><div class="v">${m.drives_in_use} / ${y.drives}</div><div class="l">Virtual drives in use</div></div>
        <div class="tile"><div class="v">${m.hosts}</div><div class="l">Host attachments</div></div></div>
      <div><b>Tape volume cache</b> &middot; ${bytes(m.cache_used)} used of ${bytes(m.cache_size)}</div>
      <div class="tube"><div class="f" style="width:${Math.max(pct, 0.5).toFixed(1)}%"></div></div>
      <div class="kv" style="margin-top:14px">
        <span class="k">Cluster name</span><span>${esc(y.name)}</span><span class="k">Description</span><span>${esc(y.desc || "-")}</span>
        <span class="k">Machine type-model</span><span>${esc(y.mtm)}</span><span class="k">Serial number</span><span>${esc(y.serial)}</span>
        <span class="k">Virtual drives</span><span>${y.drives} (3490E, 16 virtual control units: IOCP CNTLUNIT UNIT=3490, CUADD 0-F)</span>
        <span class="k">Cache directory</span><span class="mono">${esc(y.cache)}</span><span class="k">Installed</span><span>${when(y.installed)}</span>
        <span class="k">Cluster state</span><span class="${svc ? "warn" : "ok"}" id="cstate">${svc ? "Service Prep" : "Online"}</span>
        <span class="k">Back-end tape</span><span id="backend">${S.back.enabled ? `<a href="/library" target="_blank">${esc(S.back.name)}</a> (TS7700T: ${S.back.cartridges} cartridge(s), ${S.back.drives} drives;
          ${m.premigrated} premigrated, ${m.migrated} migrated, ${S.back.recalls} recall(s))` : "None (disk only)"}</span></div></div></div>`);
  $$(".csum [data-part]").forEach((el) => { el.onclick = () => { SEL.part = el.dataset.part; show("cluster"); }; });
  refreshWire();
  const ident = () => (can("settings") ? dialog("Modify Cluster Identification",
    field("Cluster nickname", `<input type="text" name="n" maxlength="32" value="${esc(y.name)}">`) + field("Description", `<input type="text" name="d" maxlength="256" value="${esc(y.desc)}">`) + `<div class="err"></div>`,
    [["Cancel"], ["Modify", (b) => act(b, "/api/settings", { method: "PUT", body: { name: $("[name=n]", b).value.trim(), desc: $("[name=d]", b).value } })]]) : denied());
  const state = (to) => (can("settings") ? dialog(to === "service" ? "Service Prep" : "Online", to === "service"
    ? `<p>Place cluster <b>${esc(y.name)}</b> in service preparation? It refuses new mounts; ${m.drives_in_use} volume(s) mounted now stay until they are unloaded.</p><div class="err"></div>`
    : `<p>Bring cluster <b>${esc(y.name)}</b> online? It takes new mounts again.</p><div class="err"></div>`,
  [["Cancel"], [to === "service" ? "Service Prep" : "Online", (b) => act(b, "/api/cluster/state", { method: "PUT", body: { state: to } })]]) : denied());
  $("#acts").onclick = (e) => popMenu(e, [["Modify Cluster Identification...", ident],
    ["Cluster State > Service Prep...", () => state("service"), svc], ["Cluster State > Online...", () => state("online"), !svc],
    ["Download Cluster Summary (CSV)", () => { location.href = "/api/cluster/csv"; }],
    ["Grid Summary", () => show("grid")]]);
};
const denied = () => dialog("Not authorized", "<p>Your role does not allow this.</p>");

PAGES.events = () => {
  const ev = S.events.slice().reverse();
  $("#work").innerHTML = page("Events", "The cluster's events, newest first.",
    `<div class="scroll"><table class="grid"><thead><tr><th>Date and time</th><th>Severity</th><th>User</th><th>Description</th></tr></thead><tbody>
    ${ev.map((e) => `<tr><td>${when(e.time)}</td><td class="${e.severity === "info" ? "" : e.severity === "warning" ? "warn" : "bad"}">${esc(e.severity)}</td><td>${esc(e.user || "")}</td><td style="white-space:normal">${esc(e.text)}</td></tr>`).join("")}</tbody></table></div>`);
};

PAGES.performance = () => {
  const m = S.summary;
  const mounts = S.events.filter((e) => /mounted on drive/.test(e.text));
  const byHost = {};
  for (const e of mounts) { const h = (e.text.match(/ for (.+?)( \(|$)/) || [])[1] || "?"; byHost[h] = (byHost[h] || 0) + 1; }
  $("#work").innerHTML = page("Performance", "Virtual mounts and cache utilization.",
    `<div class="tiles"><div class="tile"><div class="v">${mounts.length}</div><div class="l">Virtual mounts (event log)</div></div>
      <div class="tile"><div class="v">${S.volumes.reduce((t, v) => t + (v.mounts || 0), 0)}</div><div class="l">Mounts of present volumes</div></div>
      <div class="tile"><div class="v">${m.drives_in_use}</div><div class="l">Drives in use now</div></div>
      <div class="tile"><div class="v">${bytes(m.cache_used)}</div><div class="l">Cache used</div></div></div>
    <b>Virtual mounts by host</b><table class="grid" style="max-width:520px;margin-top:6px"><thead><tr><th>Host</th><th>Mounts</th></tr></thead><tbody>
    ${Object.entries(byHost).map(([h, n]) => `<tr><td>${esc(h)}</td><td>${n}</td></tr>`).join("") || `<tr><td colspan="2">No mounts yet.</td></tr>`}</tbody></table>
    <p style="margin-top:16px"><b>Volumes by category</b></p><table class="grid" style="max-width:520px"><thead><tr><th>Category</th><th>Name</th><th>Volumes</th></tr></thead><tbody>
    ${Object.entries(m.by_category).map(([c, n]) => `<tr><td class="mono">${c}</td><td>${esc(catName(c))}</td><td>${n}</td></tr>`).join("")}</tbody></table>`);
};
const catName = (c) => (c === "FF00" ? "Insert" : c === "FF20" ? "Damaged" : (S.categories.find((x) => x.id === c)?.name || "-"));

// --------------------------------------------------- virtual tape drives

const DRIVE_COLS = [
  { k: "name", t: "Address", c: () => "mono", s: (d) => d.id },
  { k: "devnum", t: "Host Device Number", c: () => "mono", v: (d) => esc(d.devnum || "-") },
  { k: "volume", t: "Mounted Volume", c: () => "mono", v: (d) => esc(d.volume || "") },
  { k: "state", t: "State", c: (d) => (d.volume ? "ok" : "") },
  { k: "time", t: "Time On Drive", s: (d) => d.since || 0, v: (d) => (d.since ? dur(S.system.refreshed - d.since) : "") },
  { k: "cluster", t: "Cache Mount Cluster", s: (d) => (d.volume ? S.system.name : ""), v: (d) => (d.volume ? esc(S.system.name) : "") },
  { k: "type", t: "Mount Type", s: (d) => (d.volume ? (d.scratch ? 1 : 2) : 0), v: (d) => (d.volume ? (d.scratch ? "Scratch" : "Specific") : "") },
  { k: "previous", t: "Previously Mounted Volume", c: () => "mono", v: (d) => esc(d.previous || "") },
  { k: "host_name", t: "Host", off: true },
  { k: "cuadd", t: "CUADD", off: true },
  { k: "unitadd", t: "Unit Address", off: true, c: () => "mono" },
  { k: "since", t: "Mounted Since", off: true, s: (d) => d.since || 0, v: (d) => (d.since ? when(d.since) : "") },
];
PAGES.drives = () => {
  const f = SEL.filter.toLowerCase();
  const rows = S.drives.filter((d) => !f || JSON.stringify(d).toLowerCase().includes(f));
  const manual = !S.system.automated, reqs = S.requests || [];
  $("#work").innerHTML = page(manual ? "Tape Drives" : "Virtual Tape Drives", manual
    ? `${S.drives.length} ${S.system.device} drives (control unit ${S.system.mtm}). There is no library: a host's mount request waits here until you mount a cartridge on the drive (Mount).`
    : `${S.drives.length} virtual 3490E drives in ${S.drives.length / 16} virtual control units. VTD000-VTD00F are CUADD=0, VTD010-VTD01F CUADD=1, and so on.`,
    (manual ? `<h4>Mount requests</h4><table class="grid" id="rq" style="max-width:820px"><thead><tr><th>Drive</th><th>Host</th><th>Volume</th><th>Since</th><th></th></tr></thead><tbody>
      ${reqs.map((r) => `<tr><td class="mono">${r.drive_name}</td><td>${esc(r.host_name || "?")}</td><td class="mono">${esc(r.volser)}</td><td>${when(r.time)}</td>
        <td><a data-m="${r.id}">Mount</a> &nbsp; <a data-c="${r.id}">Cancel</a></td></tr>`).join("") || `<tr><td colspan="5">No mount requests.</td></tr>`}</tbody></table>` : "")
    + `<div class="bar"><button class="btn" id="acts">Actions &#x25BE;</button><input class="filter" placeholder="Filter" value="${esc(SEL.filter)}">
      <span class="count">${S.drives.filter((d) => d.volume).length} mounted</span>${lastRefresh()}</div>
    ${table("dt", DRIVE_COLS, rows, { sel: SEL.drives, key: (d) => d.id, attr: "data-i", total: S.drives.length, empty: "No drives match the filter." })}`);
  tableSelect("#dt", SEL.drives, (tr) => +tr.dataset.i);
  tableWire("dt", DRIVE_COLS);
  $$("#rq a[data-m]").forEach((a) => { a.onclick = () => { const r = reqs.find((x) => x.id === a.dataset.m); can("drives") ? standaloneMount(S.drives[r.drive], r) : denied(); }; });
  $$("#rq a[data-c]").forEach((a) => {
    a.onclick = async () => {
      if (!can("drives")) return denied();
      try { await api(`/api/requests/${a.dataset.c}`, { method: "DELETE" }); await refresh(); show(PAGE); } catch (e) { dialog("Cancel", `<p>${esc(e.message)}</p>`); }
    };
  });
  refreshWire();
  filterBox();
  $("#acts").onclick = (e) => {
    const sel = [...SEL.drives], one = sel.length === 1 ? S.drives[sel[0]] : null;
    popMenu(e, [["Stand-alone Mount...", () => standaloneMount(one), !one || !!one.volume || !can("drives")],
      ["Unmount", () => unmount(one), !one || !one.volume || !can("drives")],
      ["Assign Host Device Numbers...", () => assignDevnums(sel), !sel.length || !can("drives")],
      ["Properties", () => driveProps(one), !one],
      ["Customize Columns...", () => customizeColumns(e, "dt", DRIVE_COLS)]]);
  };
};
function driveProps(d) {
  dialog(`Properties - ${d.name}`, `<div class="kv">
    <span class="k">Address</span><span class="mono">${d.name}</span><span class="k">Virtual control unit</span><span>CUADD=${d.cuadd}, unit address ${d.unitadd}</span>
    <span class="k">Device type</span><span>${S.system.device === "3480" ? "3480 (IOCP UNIT=3480)" : "3490E (IOCP UNIT=3490)"}</span><span class="k">Host device number</span><span class="mono">${esc(d.devnum || "-")}</span>
    <span class="k">State</span><span>${d.state}</span><span class="k">Mounted volume</span><span class="mono">${esc(d.volume || "-")}</span>
    <span class="k">Host</span><span>${esc(d.host_name || "-")}</span><span class="k">Mounted since</span><span>${d.since ? when(d.since) : "-"}</span>
    <span class="k">Time on drive</span><span>${d.since ? dur(S.system.refreshed - d.since) : "-"}</span><span class="k">Mount type</span><span>${d.volume ? (d.scratch ? "Scratch" : "Specific") : "-"}</span>
    <span class="k">Previously mounted volume</span><span class="mono">${esc(d.previous || "-")}</span></div>`);
}

/* Click selects a row, Ctrl+click adds or removes one, Shift+click selects
   the rows from the last one clicked. */
function tableSelect(sel, set, key) {
  const rows = $$(`${sel} tbody tr`).filter((tr) => !tr.classList.contains("none"));
  rows.forEach((tr, idx) => {
    tr.onclick = (e) => {
      const k = key(tr);
      if (e.shiftKey && SEL.last && SEL.last.table === sel) {
        const a = Math.min(idx, SEL.last.idx), b = Math.max(idx, SEL.last.idx);
        if (!e.ctrlKey && !e.metaKey) set.clear();
        rows.slice(a, b + 1).forEach((r) => set.add(key(r)));
      } else {
        if (!e.ctrlKey && !e.metaKey) set.clear();
        if (set.has(k) && (e.ctrlKey || e.metaKey)) set.delete(k);
        else set.add(k);
        SEL.last = { table: sel, idx };
      }
      show(PAGE);
    };
  });
}

/* The MI's tables: sortable columns (click a heading; again to reverse),
   Customize Columns (which columns show, remembered in the browser), the
   Total and Selected counts under the table and the Last Refresh time.
   cols: {k: key, t: heading, v(row): cell HTML, s(row): sort value,
   c(row): cell class, off: hidden until chosen}. */
const TBL = {};
function tblState(id, cols) {
  if (!TBL[id]) {
    let hide;
    try { hide = JSON.parse(localStorage.getItem(`tl-cols-${id}`)); } catch (e) { hide = null; }
    TBL[id] = { sort: null, hide: new Set(hide || cols.filter((c) => c.off).map((c) => c.k)) };
  }
  return TBL[id];
}
function table(id, cols, rows, o) {
  const st = tblState(id, cols), vis = cols.filter((c) => !st.hide.has(c.k));
  if (st.sort) {
    const c = cols.find((x) => x.k === st.sort[0]);
    if (c) {
      const f = c.s || ((r) => r[c.k] ?? "");
      rows = rows.slice().sort((a, b) => { const x = f(a), y = f(b); return (x < y ? -1 : x > y ? 1 : 0) * st.sort[1]; });
    }
  }
  const nsel = rows.filter((r) => o.sel.has(o.key(r))).length;
  const cell = (c, r) => `<td class="${c.c ? c.c(r) : ""}">${c.v ? c.v(r) : esc(r[c.k] ?? "")}</td>`;
  return `<div class="scroll"><table class="grid" id="${id}"><thead><tr>${vis.map((c) => `<th class="sort" data-k="${c.k}">${esc(c.t)}${st.sort && st.sort[0] === c.k ? `<span class="arr">${st.sort[1] > 0 ? "&#x25B2;" : "&#x25BC;"}</span>` : ""}</th>`).join("")}</tr></thead><tbody>
    ${rows.slice(0, 2000).map((r) => `<tr ${o.attr}="${esc(o.key(r))}" class="${o.sel.has(o.key(r)) ? "sel" : ""}">${vis.map((c) => cell(c, r)).join("")}</tr>`).join("")
      || `<tr class="none"><td colspan="${vis.length}">${o.empty}</td></tr>`}</tbody></table></div>
    <div class="tfoot">Total: ${o.total ?? rows.length} &nbsp; Filtered: ${rows.length} &nbsp; Selected: ${nsel}</div>`;
}
function tableWire(id, cols) {
  const st = tblState(id, cols);
  $$(`#${id} th.sort`).forEach((th) => {
    th.onclick = () => {
      st.sort = st.sort && st.sort[0] === th.dataset.k ? (st.sort[1] > 0 ? [th.dataset.k, -1] : null) : [th.dataset.k, 1];
      show(PAGE);
    };
  });
}
function customizeColumns(e, id, cols) {
  const st = tblState(id, cols);
  $$(".cols").forEach((c) => c.remove());
  const m = document.createElement("div");
  m.className = "cols";
  m.innerHTML = `<div style="padding:2px 12px 6px;font-weight:600">Customize Columns</div>` + cols.map((c) => `<label><input type="checkbox" data-k="${c.k}" ${st.hide.has(c.k) ? "" : "checked"}> ${esc(c.t)}</label>`).join("");
  const r = $("#acts").getBoundingClientRect();
  m.style.left = `${r.left}px`;
  m.style.top = `${r.bottom + 2}px`;
  document.body.appendChild(m);
  $$("input", m).forEach((i) => {
    i.onchange = () => {
      if (i.checked) st.hide.delete(i.dataset.k); else st.hide.add(i.dataset.k);
      if (st.hide.size >= cols.length) { st.hide.delete(i.dataset.k); i.checked = true; return; }
      localStorage.setItem(`tl-cols-${id}`, JSON.stringify([...st.hide]));
      const keep = m;
      show(PAGE);
      document.body.appendChild(keep);
    };
  });
  const away = (ev) => { if (!m.contains(ev.target)) { m.remove(); document.removeEventListener("mousedown", away); } };
  setTimeout(() => document.addEventListener("mousedown", away), 0);
}
const lastRefresh = () => `<span class="refresh">Last Refresh: ${when(S.system.refreshed)}<button id="rf" title="Refresh">&#x27F3;</button></span>`;
function refreshWire() { const b = $("#rf"); if (b) b.onclick = async () => { await refresh(); show(PAGE); }; }
const dur = (secs) => { secs = Math.max(0, Math.floor(secs)); return `${String(Math.floor(secs / 3600)).padStart(2, "0")}:${String(Math.floor(secs / 60) % 60).padStart(2, "0")}:${String(secs % 60).padStart(2, "0")}`; };

function filterBox() {
  const f = $(".bar .filter");
  if (!f) return;
  f.oninput = () => { SEL.filter = f.value; const p = f.selectionStart; show(PAGE); const g = $(".bar .filter"); g.focus(); g.setSelectionRange(p, p); };
}

async function standaloneMount(d, req) {
  if (!S.hosts.length) return dialog("Stand-alone Mount", "<p>Define a host attachment first (Settings > Host Attachments): the mounted volume goes to that host's Support Element.</p>");
  const scratchCats = S.categories.filter((c) => c.scratch), manual = !S.system.automated;
  const want = req && req.volser !== "SCRTCH" ? req.volser : "";
  await dialog(`${manual ? "Mount" : "Stand-alone Mount"} - ${d.name}`, (manual
    ? `<p>Mounts a cartridge on ${d.name} for a host${req ? `, which asked for ${esc(req.volser)}${req.volser === "SCRTCH" ? " (any scratch cartridge: give its VOLSER)" : ""}` : ""}.</p>`
    : `<p>Mounts a virtual volume on ${d.name} for a host, for example to IPL stand-alone services from it. The host's Support Element takes the volume for the device it defines on this drive.</p>`)
    + `${field("Host", `<select name="h">${S.hosts.map((h) => `<option value="${h.id}" ${req && req.host === h.id ? "selected" : ""}>${esc(h.name)}</option>`).join("")}</select>`)}
    ${field("Volume (VOLSER)", `<input type="text" name="v" maxlength="6" value="${esc(want)}" placeholder="${manual ? "the cartridge's VOLSER" : "or leave blank for a scratch volume"}">`)}
    ${manual ? "" : field("Scratch category (when no VOLSER)", `<select name="c">${scratchCats.map((c) => `<option>${c.id}</option>`).join("")}</select>`)}<div class="err"></div>`,
  [["Cancel"], ["Mount", (b) => {
    const v = $("[name=v]", b).value.trim().toUpperCase();
    if (manual && !v) { $(".err", b).textContent = "Give the cartridge's VOLSER."; return false; }
    return act(b, `/api/drives/${d.id.toString(16).padStart(2, "0")}/mount`, { body: { host: $("[name=h]", b).value, ...(v ? { volser: v } : { scratch: $("[name=c]", b).value }) } });
  }]]);
}

async function unmount(d) {
  await dialog(`Unmount - ${d.name}`, `<p>Unmount volume <b>${esc(d.volume)}</b> from ${d.name} (${esc(d.host_name)})?</p>
    <p class="warn">What the host wrote since the mount and has not given back is lost: unload the drive from the host instead when it can.</p><div class="err"></div>`,
  [["Cancel"], ["Unmount", (b) => act(b, `/api/drives/${d.id.toString(16).padStart(2, "0")}/demount`, { body: {} })]]);
}

async function assignDevnums(sel) {
  await dialog("Assign Host Device Numbers", `<p>${sel.length} drive(s) selected. The host device number of the first selected drive; the others count up. Blank removes the numbers. They are labels: they do not change how the drives work.</p>
    ${field("Host device number of the first drive", `<input type="text" name="n" maxlength="4" placeholder="for example 0580">`)}<div class="err"></div>`,
  [["Cancel"], ["Assign", (b) => act(b, "/api/drives/assign", { body: { drives: sel, devnum: $("[name=n]", b).value.trim() } })]]);
}

// --------------------------------------------------- virtual volumes

const VOL_COLS = [
  { k: "volser", t: "VOLSER", c: () => "mono" },
  { k: "media", t: "Media Type" },
  { k: "category", t: "Category", v: (v) => `<span class="mono">${v.category}</span> ${esc(v.category_name)}` },
  { k: "state", t: "State", c: (v) => (v.state === "Mounted" ? "ok" : v.state === "Damaged" ? "bad" : v.state === "Migrated" ? "warn" : "") },
  { k: "drive_name", t: "Drive", c: () => "mono" },
  { k: "host_name", t: "Host" },
  { k: "size", t: "Size", v: (v) => bytes(v.size) },
  { k: "mounts", t: "Mounts" },
  { k: "last_mounted", t: "Last Mounted", s: (v) => v.last_mounted || 0, v: (v) => (v.last_mounted ? when(v.last_mounted) : "-") },
  { k: "pvol", t: "Physical Volume", c: () => "mono", v: (v) => esc(v.pvol || "") },
  { k: "sg", t: "Storage Group", v: (v) => esc(v.sg || "-") },
  { k: "mc", t: "Management Class", v: (v) => esc(v.mc || "-") },
  { k: "sc", t: "Storage Class", off: true, v: (v) => esc(v.sc || "-") },
  { k: "dc", t: "Data Class", off: true, v: (v) => esc(v.dc || "-") },
  { k: "worm", t: "WORM", off: true, v: (v) => (v.worm ? "Yes" : "-") },
  { k: "owner", t: "Owner Cluster", off: true, v: (v) => (S.grid && S.grid.active ? String(v.owner ?? S.grid.cluster_id) : "-") },
  { k: "have", t: "Copy", off: true, v: (v) => (!S.grid || !S.grid.active ? "-" : (v.have || 0) >= (v.ver || 0) ? "Consistent" : "Behind (no copy here yet)") },
  { k: "held_until", t: "Expire Hold Until", off: true, s: (v) => v.held_until || 0, v: (v) => (v.held_until ? when(v.held_until) : "-") },
  { k: "created", t: "Created", v: (v) => when(v.created) },
];
PAGES.volumes = () => {
  const f = SEL.filter.toLowerCase();
  const rows = S.volumes.filter((v) => !f || `${v.volser} ${v.category} ${v.category_name} ${v.state} ${v.host_name || ""} ${v.sg} ${v.mc} ${v.sc} ${v.dc}`.toLowerCase().includes(f));
  for (const v of [...SEL.vols]) if (!S.volumes.find((x) => x.volser === v)) SEL.vols.delete(v);
  $("#work").innerHTML = page("Virtual Volumes", "The virtual volumes in the tape volume cache.",
    `<div class="bar"><button class="btn pri" id="ins">Insert Virtual Volumes</button><button class="btn" id="acts">Actions &#x25BE;</button>${feat("copyexport") ? `<button class="btn" id="cimp">Copy Export Import...</button>` : ""}
      <input class="filter" placeholder="Filter (VOLSER, category, host...)" value="${esc(SEL.filter)}">
      <span class="count">${rows.length} of ${S.volumes.length} volumes &middot; ${SEL.vols.size} selected</span>${lastRefresh()}</div>
    ${table("vt", VOL_COLS, rows, { sel: SEL.vols, key: (v) => v.volser, attr: "data-v", total: S.volumes.length, empty: S.volumes.length ? "No volumes match the filter." : "No virtual volumes. Insert a range of them." })}`);
  tableSelect("#vt", SEL.vols, (tr) => tr.dataset.v);
  tableWire("vt", VOL_COLS);
  refreshWire();
  filterBox();
  $("#ins").onclick = () => (can("volumes") ? insertVolumes() : denied());
  if ($("#cimp")) $("#cimp").onclick = () => (can("volumes") ? copyImport() : denied());
  $("#acts").onclick = (e) => {
    const sel = [...SEL.vols], none = !sel.length || !can("volumes");
    popMenu(e, [["Modify Category...", () => modifyCategory(sel), none], ["Modify Constructs...", () => modifyConstructs(sel), none],
      ["Delete Virtual Volumes...", () => deleteVolumes(sel), none], ["Virtual Volume Details", () => details(sel[0]), sel.length !== 1],
      ["Remove from Cache...", () => removeFromCache(sel), none || !S.back.enabled],
      ...(feat("copyexport") ? [["Copy Export...", () => copyExport(sel), none]] : []),
      ["Customize Columns...", () => customizeColumns(e, "vt", VOL_COLS)]]);
  };
};

const catOptions = (sel, withInsert) => (withInsert ? `<option value="FF00" ${sel === "FF00" ? "selected" : ""}>FF00 Insert</option>` : "")
  + S.categories.map((c) => `<option value="${c.id}" ${sel === c.id ? "selected" : ""}>${c.id} ${esc(c.name)}${c.scratch ? " (scratch)" : ""}</option>`).join("");
const conOptions = (k) => `<option value="">(none)</option>` + S.constructs[k].map((c) => `<option>${esc(c.name)}</option>`).join("");

async function copyExport(sel) {
  await dialog("Copy Export", `<p>Copy ${sel.length} volume(s) with their categories and constructs into one archive, to take to another
    library (Copy Export Import there). The volumes stay in this library.</p><div class="err"></div>`,
  [["Cancel"], ["Export", async (b) => {
    try {
      const r = await fetch("/api/copyexport", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ volsers: sel }) });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
      const name = (/filename="([^"]+)"/.exec(r.headers.get("Content-Disposition") || "") || [])[1] || "copy-export.tar.gz";
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await r.blob());
      a.download = name;
      document.body.appendChild(a); a.click(); a.remove();
      await refresh(); show(PAGE);
      return true;
    } catch (e) { $(".err", b).textContent = e.message; return false; }
  }]]);
}

async function copyImport() {
  await dialog("Copy Export Import", `<p>The volumes of a Copy Export archive of another library, with their categories and constructs
    (the ones this library does not have are left out). Volumes this library has already are skipped.</p>
    ${field("Copy Export archive", `<input type="file" name="f" accept=".gz,.tgz">`)}<div class="err"></div>`,
  [["Cancel"], ["Import", async (b) => {
    const f = $("[name=f]", b).files[0];
    if (!f) { $(".err", b).textContent = "Choose an archive."; return false; }
    try {
      const r = await fetch("/api/copyexport/import", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/octet-stream" }, body: f });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
      await refresh(); show(PAGE);
      await dialog("Copy Export Import", `<p>Imported ${j.imported.length} volume(s) from ${esc(j.from || "?")}${j.imported.length ? `: ${esc(j.imported.slice(0, 10).join(", "))}` : ""}.</p>`
        + (j.skipped.length ? `<p>Skipped ${j.skipped.length}: ${esc(j.skipped.slice(0, 10).join(", "))} (already here, or not a tape).</p>` : ""));
      return true;
    } catch (e) { $(".err", b).textContent = e.message; return false; }
  }]]);
}

async function removeFromCache(sel) {
  await dialog("Remove from Cache", `<p>Remove ${sel.length} volume(s) from the tape volume cache? They stay on their physical volumes (cartridges)
    of ${esc(S.back.name)}, and a mount recalls them. Only premigrated volumes can be removed.</p><div class="err"></div>`,
  [["Cancel"], ["Remove", (b) => act(b, "/api/volumes/removecache", { body: { volsers: sel } })]]);
}

async function insertVolumes() {
  await dialog("Insert Virtual Volumes", `<p>A range of new virtual volumes: each is a standard-labelled volume in the tape volume cache.</p>
    <div class="two">${field("Starting VOLSER", `<input type="text" name="f" maxlength="6" placeholder="L00000">`)}
      ${field("Ending VOLSER, or", `<input type="text" name="l" maxlength="6" placeholder="L00099">`)}
      ${field("Quantity", `<input type="number" name="n" min="1" max="100000" value="10">`)}
      ${field("Category", `<select name="c">${catOptions("FF00", true)}</select>`)}
      ${field("Storage group", `<select name="sg">${conOptions("sg")}</select>`)}${field("Management class", `<select name="mc">${conOptions("mc")}</select>`)}</div>
    <p style="font-size:12px;color:#6f6f6f">z/OS (OAM) takes volumes from the insert category FF00 into its scratch or private categories; other systems can use them in a scratch category at once.</p><div class="err"></div>`,
  [["Cancel"], ["Insert", (b) => {
    const l = $("[name=l]", b).value.trim();
    return act(b, "/api/volumes/insert", { body: { first: $("[name=f]", b).value.trim(), last: l, count: l ? 0 : +$("[name=n]", b).value,
      category: $("[name=c]", b).value, constructs: { sg: $("[name=sg]", b).value, mc: $("[name=mc]", b).value } } });
  }]]);
}

async function modifyCategory(sel) {
  await dialog("Modify Category", `<p>${sel.length} volume(s): ${esc(sel.slice(0, 8).join(", "))}${sel.length > 8 ? "..." : ""}</p>
    ${field("New category", `<select name="c">${catOptions("", false)}<option value="FF20">FF20 Damaged</option></select>`)}<div class="err"></div>`,
  [["Cancel"], ["Modify", (b) => act(b, "/api/volumes/category", { body: { volsers: sel, category: $("[name=c]", b).value } })]]);
}

async function modifyConstructs(sel) {
  await dialog("Modify Constructs", `<p>${sel.length} volume(s). The hosts give constructs at mount on a real TS7700; here they are labels.</p>
    <div class="two">${Object.entries(S.construct_names).map(([k, n]) => field(n, `<select name="${k}"><option value="-">(keep)</option>${conOptions(k)}</select>`)).join("")}</div><div class="err"></div>`,
  [["Cancel"], ["Modify", (b) => {
    const c = {};
    for (const k of Object.keys(S.construct_names)) { const v = $(`[name=${k}]`, b).value; if (v !== "-") c[k] = v; }
    return act(b, "/api/volumes/constructs", { body: { volsers: sel, constructs: c } });
  }]]);
}

async function deleteVolumes(sel) {
  await dialog("Delete Virtual Volumes", `<p>Delete ${sel.length} volume(s) and their data: ${esc(sel.slice(0, 10).join(", "))}${sel.length > 10 ? "..." : ""}?</p>
    <p>Only volumes in the insert category or a scratch category are deleted, unless you tick the box. A mounted volume is never deleted.</p>
    <label><input type="checkbox" name="force"> Delete volumes of private categories too (their data is lost)</label><div class="err"></div>`,
  [["Cancel"], ["Delete", async (b) => {
    const r = await act(b, "/api/volumes/delete", { body: { volsers: sel, force: $("[name=force]", b).checked } });
    if (r) { SEL.vols.clear(); show(PAGE); }
    return r;
  }]]);
}

async function details(v) {
  const x = S.volumes.find((y) => y.volser === v);
  if (!x) return;
  const kv = [["VOLSER", x.volser], ["Media type", `${x.media} (3490E)`], ["Category", `${x.category} ${x.category_name}`], ["State", x.state],
    ["Mounted on", x.drive_name ? `${x.drive_name} for ${x.host_name}` : "-"], ["Size in cache", bytes(x.size)], ["Mounts", x.mounts],
    ["Last mounted", when(x.last_mounted)], ["Write once (WORM)", x.worm ? `Yes (${x.worm_id || ""})` : "No"],
    ["Expire hold until", x.held_until ? when(x.held_until) : "-"], ["Last written by a host", when(x.written)], ["Created", when(x.created)],
    ...Object.entries(S.construct_names).map(([k, n]) => [n, x[k] || "-"])];
  await dialog(`Virtual Volume Details - ${v}`, `<div class="kv">${kv.map(([k, val]) => `<span class="k">${esc(k)}</span><span>${esc(val)}</span>`).join("")}</div>`);
}

// --------------------------------------------------- categories

PAGES.categories = () => {
  const sys = [{ id: "FF00", name: "Insert", system: true, volumes: S.summary.by_category.FF00 || 0 }, { id: "FF20", name: "Damaged", system: true, volumes: S.summary.by_category.FF20 || 0 }];
  $("#work").innerHTML = page("Categories", "User categories (0001-EFFF) for scratch and private volumes, and the system categories.",
    `<div class="bar"><button class="btn pri" id="add">Add Category</button></div>
    <table class="grid" id="ct" style="max-width:900px"><thead><tr><th>Category</th><th>Name</th><th>Type</th><th>Private category after a scratch mount</th><th>Expire time</th><th>Volumes</th><th></th></tr></thead><tbody>
    ${[...S.categories, ...sys].map((c) => `<tr><td class="mono">${c.id}</td><td>${esc(c.name)}</td><td>${c.system ? "System" : c.scratch ? "Scratch" : "Private"}</td>
      <td class="mono">${esc(c.private || "")}</td><td>${c.expire_hours ? `${c.expire_hours} h${c.expire_hold ? ", hold" : ""}` : ""}</td><td>${c.volumes}</td>
      <td>${c.system ? "" : `<a data-m="${c.id}">Modify</a> &nbsp; <a data-d="${c.id}">Delete</a>`}</td></tr>`).join("")}</tbody></table>
    <p style="font-size:12px;color:#6f6f6f;max-width:900px">A scratch mount takes the least recently used volume of a scratch category (not one held by an expire hold), gives it a new label (its old data is not kept, as a TS7700 does not recall a scratch volume) and moves it to the category's private category. z/OS uses 0002 for scratch 3490E volumes and 000F for private ones by default.</p>`);
  const editCat = (c) => (can("categories") ? dialog(c ? `Modify Category ${c.id}` : "Add Category",
    `<div class="two">${field("Category (0001-EFFF)", `<input type="text" name="id" maxlength="4" value="${c ? c.id : ""}" ${c ? "disabled" : ""}>`)}
      ${field("Name", `<input type="text" name="n" maxlength="16" value="${esc(c ? c.name : "")}">`)}</div>
    <label><input type="checkbox" name="s" ${c && c.scratch ? "checked" : ""}> Scratch category</label>
    ${field("Private category after a scratch mount", `<input type="text" name="p" maxlength="4" value="${esc(c ? c.private || "" : "000F")}">`)}
    ${feat("expire") ? `${field("Expire time in hours (scratch category; 0: the data is not kept)", `<input type="number" name="eh" min="0" max="32767" value="${c ? c.expire_hours || 0 : 0}">`)}
    <label><input type="checkbox" name="hold" ${c && c.expire_hold ? "checked" : ""}> Expire hold: until the expire time passes, the volume is not mounted, moved or deleted</label>` : ""}<div class="err"></div>`,
    [["Cancel"], [c ? "Modify" : "Add", (b) => act(b, `/api/categories/${(c ? c.id : $("[name=id]", b).value.trim()).toUpperCase()}`,
      { method: "PUT", body: { name: $("[name=n]", b).value, scratch: $("[name=s]", b).checked, private: $("[name=p]", b).value.trim(),
        ...(feat("expire") ? { expire_hours: +$("[name=eh]", b).value || 0, expire_hold: $("[name=hold]", b).checked } : {}) } })]]) : denied());
  $("#add").onclick = () => editCat(null);
  $$("#ct a[data-m]").forEach((a) => { a.onclick = () => editCat(S.categories.find((c) => c.id === a.dataset.m)); });
  $$("#ct a[data-d]").forEach((a) => {
    a.onclick = () => (can("categories") ? dialog(`Delete Category ${a.dataset.d}`, `<p>Delete category ${a.dataset.d}?</p><div class="err"></div>`,
      [["Cancel"], ["Delete", (b) => act(b, `/api/categories/${a.dataset.d}`, { method: "DELETE" })]]) : denied());
  });
};

// --------------------------------------------------- constructs

for (const k of ["sg", "mc", "sc", "dc"]) {
  PAGES[k] = () => {
    const n = S.construct_names[k], list = S.constructs[k];
    const used = (name) => S.volumes.filter((v) => v[k] === name).length;
    $("#work").innerHTML = page(`${n}s`, `The ${n.toLowerCase()} names hosts use (1-8 characters). In HERC-SE they are labels of the volumes.`,
      `<div class="bar"><button class="btn pri" id="add">Add ${n}</button></div>
      <table class="grid" id="cn" style="max-width:820px"><thead><tr><th>Name</th><th>Description</th>${k === "sc" ? "<th>Tape partition</th>" : ""}${k === "dc" ? "<th>Logical WORM</th>" : ""}${k === "mc" && feat("grid") ? "<th>Copy mode (grid)</th>" : ""}<th>Volumes</th><th></th></tr></thead><tbody>
      ${list.map((c) => `<tr><td class="mono">${esc(c.name)}</td><td>${esc(c.desc || "")}</td>${k === "sc" ? `<td>${esc(c.partition || "CP1")}</td>` : ""}${k === "dc" ? `<td>${c.worm ? "Yes" : "No"}</td>` : ""}${k === "mc" && feat("grid") ? `<td>${esc(c.copy || "DEFERRED")}</td>` : ""}<td>${used(c.name)}</td><td><a data-m="${esc(c.name)}">Modify</a> &nbsp; <a data-d="${esc(c.name)}">Delete</a></td></tr>`).join("")
      || `<tr><td colspan="5">None defined.</td></tr>`}</tbody></table>`);
    const edit = (c) => (can("constructs") ? dialog(c ? `Modify ${n} ${c.name}` : `Add ${n}`,
      field("Name", `<input type="text" name="n" maxlength="8" value="${esc(c ? c.name : "")}" ${c ? "disabled" : ""}>`) + field("Description", `<input type="text" name="d" maxlength="70" value="${esc(c ? c.desc : "")}">`)
      + (k === "sc" ? field("Tape partition", `<select name="p">${["CP0", "CP1", "CP2", "CP3", "CP4", "CP5", "CP6", "CP7"].map((x) => `<option value="${x}" ${(c?.partition || "CP1") === x ? "selected" : ""}>${x}${x === "CP0" ? " (cache only)" : " (premigrated to tape)"}</option>`).join("")}</select>`) : "")
      + (k === "mc" && feat("grid") ? field("Copy mode in a grid", `<select name="cp">${["DEFERRED", "RUN", "NOCOPY"].map((x) => `<option ${(c?.copy || "DEFERRED") === x ? "selected" : ""}>${x}</option>`).join("")}</select>`) : "")
      + (k === "dc" && feat("worm") ? `<label><input type="checkbox" name="w" ${c && c.worm ? "checked" : ""}> Logical WORM: a volume scratch-mounted with this data class is written once; its data cannot be overwritten, only appended to</label>` : "") + `<div class="err"></div>`,
      [["Cancel"], [c ? "Modify" : "Add", (b) => act(b, `/api/constructs/${k}/${encodeURIComponent(c ? c.name : $("[name=n]", b).value.trim())}`, { method: "PUT", body: { desc: $("[name=d]", b).value, ...(k === "sc" ? { partition: $("[name=p]", b).value } : {}), ...(k === "dc" && feat("worm") ? { worm: $("[name=w]", b).checked } : {}), ...(k === "mc" && feat("grid") ? { copy: $("[name=cp]", b).value } : {}) } })]]) : denied());
    $("#add").onclick = () => edit(null);
    $$("#cn a[data-m]").forEach((a) => { a.onclick = () => edit(list.find((c) => c.name === a.dataset.m)); });
    $$("#cn a[data-d]").forEach((a) => {
      a.onclick = () => (can("constructs") ? dialog(`Delete ${n} ${a.dataset.d}`, `<p>Delete ${n.toLowerCase()} ${esc(a.dataset.d)}?</p><div class="err"></div>`,
        [["Cancel"], ["Delete", (b) => act(b, `/api/constructs/${k}/${encodeURIComponent(a.dataset.d)}`, { method: "DELETE" })]]) : denied());
    });
  };
}

// --------------------------------------------------- access

PAGES.users = () => {
  if (!can("users")) { $("#work").innerHTML = page("Users", "", "<p>Your role does not allow user administration.</p>"); return; }
  const roleName = (g) => S.roles.find((r) => r.id === g[0])?.name || g[0];
  $("#work").innerHTML = page("Users", "The Management Interface's users. A new user changes the password at the first login.",
    `<div class="bar"><button class="btn pri" id="add">Add User</button></div>
    <table class="grid" id="ut" style="max-width:900px"><thead><tr><th>Username</th><th>Role</th><th>State</th><th>Last login</th><th></th></tr></thead><tbody>
    ${S.users.map((u) => `<tr><td>${esc(u.name)}</td><td>${esc(roleName(u.groups))}</td><td class="${u.state === "locked" ? "bad" : ""}">${esc(u.state)}</td>
      <td>${when(u.last_login)}</td><td><a data-m="${esc(u.name)}">Modify</a> &nbsp; <a data-d="${esc(u.name)}">Delete</a></td></tr>`).join("")}</tbody></table>`);
  const roles = (sel) => S.roles.map((r) => `<option value="${r.id}" ${sel === r.id ? "selected" : ""}>${esc(r.name)}</option>`).join("");
  $("#add").onclick = () => dialog("Add User", field("Username", `<input type="text" name="n" maxlength="16">`) + field("Password", `<input type="password" name="p">`)
    + field("Role", `<select name="r">${roles("operator")}</select>`) + `<div class="err"></div>`,
  [["Cancel"], ["Add", (b) => act(b, "/api/users", { body: { name: $("[name=n]", b).value.trim(), password: $("[name=p]", b).value, role: $("[name=r]", b).value } })]]);
  $$("#ut a[data-m]").forEach((a) => {
    const u = S.users.find((x) => x.name === a.dataset.m);
    a.onclick = () => dialog(`Modify User ${u.name}`, field("Role", `<select name="r">${roles(u.groups[0])}</select>`)
      + field("New password (blank: unchanged)", `<input type="password" name="p">`)
      + `<label><input type="checkbox" name="l" ${u.state === "locked" ? "checked" : ""}> Locked</label><div class="err"></div>`,
    [["Cancel"], ["Modify", (b) => act(b, `/api/users/${encodeURIComponent(u.name)}`, { method: "PUT", body: { role: $("[name=r]", b).value, password: $("[name=p]", b).value, lock: $("[name=l]", b).checked } })]]);
  });
  $$("#ut a[data-d]").forEach((a) => {
    a.onclick = () => dialog(`Delete User ${a.dataset.d}`, `<p>Delete user ${esc(a.dataset.d)}?</p><div class="err"></div>`,
      [["Cancel"], ["Delete", (b) => act(b, `/api/users/${encodeURIComponent(a.dataset.d)}`, { method: "DELETE" })]]);
  });
};

PAGES.roles = () => {
  const perms = [["volumes", "Insert, modify and delete virtual volumes"], ["drives", "Stand-alone mounts, unmounts, host device numbers"],
    ["categories", "Define categories"], ["constructs", "Define constructs"], ["hosts", "Define host attachments and keys"],
    ["users", "Manage users"], ["settings", "Cluster settings and identification"], ["service", "Service console (TSSC, /tssc)"]];
  const has = { admin: ["volumes", "drives", "categories", "constructs", "hosts", "users", "settings", "service"], lead: ["volumes", "drives", "categories", "constructs", "hosts"], operator: ["volumes", "drives"], monitor: [], service: ["service"] };
  $("#work").innerHTML = page("Roles and Permissions", "What each role may change. Every role may look at every page.",
    `<table class="grid" style="max-width:1000px"><thead><tr><th>Permission</th>${S.roles.map((r) => `<th>${esc(r.name)}</th>`).join("")}</tr></thead><tbody>
    ${perms.map(([p, t]) => `<tr><td>${esc(t)}</td>${S.roles.map((r) => `<td>${(has[r.id] || []).includes(p) ? "&#x2714;" : ""}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
};

// --------------------------------------------------- settings

PAGES.clusterset = () => {
  const y = S.system;
  $("#work").innerHTML = page("Cluster Settings", "", `<div class="kv" style="max-width:760px">
      <span class="k">Log out after inactivity</span><span>${y.logout_minutes} minutes</span>
      <span class="k">Tape volume cache size</span><span>${bytes(S.summary.cache_size)} (shown in Cluster Summary; the directory can hold what its file system holds)</span>
      <span class="k">Login message</span><span style="white-space:pre-wrap">${esc(y.login_message || "-")}</span></div>
    <div class="bar" style="margin-top:12px"><button class="btn pri" id="m">Modify</button>
      <button class="btn" id="bk" title="The console's configuration: users, hosts and their attachment keys, categories, constructs, the volume definitions and the physical library (not the volumes' contents). Restore it with tape.sh --restore FILE while the console is stopped.">Download Backup</button></div>
    <p class="sub" style="margin-top:8px">A backup holds password hashes and attachment keys: keep it as safely as the console itself.</p>`);
  $("#bk").onclick = () => (can("settings") ? (location.href = "/api/backup") : denied());
  $("#m").onclick = () => (can("settings") ? dialog("Cluster Settings", field("Log out after inactivity (minutes)", `<input type="number" name="t" min="5" max="1440" value="${y.logout_minutes}">`)
    + field("Tape volume cache size (GiB)", `<input type="number" name="c" min="1" value="${Math.round(S.summary.cache_size / (1 << 30))}">`)
    + field("Login message", `<textarea name="m" rows="4">${esc(y.login_message)}</textarea>`) + `<div class="err"></div>`,
  [["Cancel"], ["Modify", (b) => act(b, "/api/settings", { method: "PUT", body: { logout_minutes: +$("[name=t]", b).value, cache_gib: +$("[name=c]", b).value, login_message: $("[name=m]", b).value } })]]) : denied());
};

PAGES.hosts = () => {
  $("#work").innerHTML = page("Host Attachments", "HERC-SE: each CPC whose partitions use the library has a host attachment. Its Support Element attaches with this console's address and the attachment's key (SE: Tape Libraries task).",
    `<div class="bar"><button class="btn pri" id="add">Add Host</button></div>
    <table class="grid" id="ht" style="max-width:960px"><thead><tr><th>Host</th><th>Description</th><th>Attached</th><th>Volumes mounted</th><th>Defined</th><th></th></tr></thead><tbody>
    ${S.hosts.map((h) => `<tr><td>${esc(h.name)}</td><td>${esc(h.desc)}</td><td class="${h.attached ? "ok" : ""}">${h.attached ? "Yes" : "No"}</td><td>${h.mounted}</td>
      <td>${when(h.created)}</td><td><a data-k="${h.id}">Attachment key</a> &nbsp; <a data-n="${h.id}">New key</a> &nbsp; <a data-d="${h.id}">Delete</a></td></tr>`).join("")
    || `<tr><td colspan="6">No host attachments.</td></tr>`}</tbody></table>`);
  $("#add").onclick = () => (can("hosts") ? dialog("Add Host", field("Host name (for example the CPC's name)", `<input type="text" name="n" maxlength="16">`)
    + field("Description", `<input type="text" name="d" maxlength="64">`) + `<div class="err"></div>`,
  [["Cancel"], ["Add", (b) => act(b, "/api/hosts", { body: { name: $("[name=n]", b).value.trim(), desc: $("[name=d]", b).value } })]]) : denied());
  $$("#ht a[data-k]").forEach((a) => {
    a.onclick = async () => {
      if (!can("hosts")) return denied();
      const h = S.hosts.find((x) => x.id === a.dataset.k);
      const j = await api(`/api/hosts/${h.id}/key`);
      dialog(`Attachment key - ${h.name}`, `<p>Give the CPC's Support Element (Tape Libraries task) this console's address and key:</p><pre>${esc(location.origin)}\n${esc(j.key)}</pre>`);
    };
  });
  $$("#ht a[data-n]").forEach((a) => {
    a.onclick = () => (can("hosts") ? dialog("New attachment key", "<p>Give this host a new key? Its Support Element must then be given the new key.</p><div class=\"err\"></div>",
      [["Cancel"], ["New key", (b) => act(b, `/api/hosts/${a.dataset.n}/newkey`, { body: {} })]]) : denied());
  });
  $$("#ht a[data-d]").forEach((a) => {
    a.onclick = () => (can("hosts") ? dialog("Delete host", "<p>Delete this host attachment? Its Support Element can no longer use the library.</p><div class=\"err\"></div>",
      [["Cancel"], ["Delete", (b) => act(b, `/api/hosts/${a.dataset.d}`, { method: "DELETE" })]]) : denied());
  });
};

// --------------------------------------------------- service

PAGES.libreq = () => {
  $("#work").innerHTML = page("Library Request", "Issue a LIBRARY REQUEST host console command (LI REQ) as though from a host; the answer is what a host gets in message CBR1280I. The LI REQ Command panel at the bottom does the same from any page.",
    `<div class="bar"><span class="mono">LI REQ,${esc(S.system.library_id)},</span><input class="filter mono" id="kw" placeholder="STATUS,GRID" style="width:280px">
      <button class="btn pri" id="go">Issue</button><button class="btn" id="help">Keywords</button></div>
    <pre class="mono" id="out" style="background:#161616;color:#d0e2ff;padding:12px;min-height:320px;white-space:pre-wrap;margin:0">${esc(REQ.history.join("\n"))}</pre>`);
  const go = async (kw) => { await issueRequest(kw); $("#kw").focus(); };
  $("#go").onclick = () => go($("#kw").value || "STATUS");
  $("#kw").onkeydown = (e) => { if (e.key === "Enter") go($("#kw").value || "STATUS"); };
  $("#help").onclick = () => go("HELP");
  $("#out").scrollTop = 1e9;
};

start().catch((e) => { document.body.textContent = e.message; });
