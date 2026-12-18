/* TSSC: the tape library cluster's service console, after the TS3000
   System Console. The service representative's tasks: attached systems,
   service events, health check, data collection, call home, remote support,
   code levels and the console log. Users with the Service Representative
   (or Administrator) role log on; state from /api/tssc/state, refreshed
   when the library says it changed (/api/events). HERC-SE makes no outbound
   connection: call home and remote support are recorded only. */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const when = (t) => (t ? new Date(t * 1000).toLocaleString() : "-");
const bytes = (n) => (n >= 1 << 30 ? `${(n / (1 << 30)).toFixed(2)} GiB` : n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MiB` : n >= 1024 ? `${(n / 1024).toFixed(1)} KiB` : `${n} B`);
let T = null, INFO = null, PAGE = "systems", timer = null;
const UI = { problem: null, filter: "open", msg: {} };

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || (opts.body !== undefined ? "POST" : "GET"), credentials: "same-origin",
    headers: opts.body !== undefined ? { "Content-Type": "application/json" } : {},
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  });
  let j = {};
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (r.status === 401 && !opts.anon) { logon("Your session ended. Log on again."); throw new Error("Not logged on"); }
  if (!r.ok) throw Object.assign(new Error(j.error || `HTTP ${r.status}`), { status: r.status, must_change: j.must_change });
  return j;
}

// ------------------------------------------------------------ logon

async function start() {
  INFO = await api("/api/info", { anon: true });
  document.title = `TS3000 System Console - ${INFO.name}`;
  if (INFO.session && !INFO.session.must_change) return enter();
  logon();
}

function logon(message = "") {
  $("#shell").classList.add("hidden");
  const L = $("#logon");
  L.classList.remove("hidden");
  L.innerHTML = `<div class="box"><div class="t">TS3000 System Console &middot; ${esc(INFO.name)}</div>
    <form autocomplete="off"><div class="note">Service representatives only. Log on with a user of the Service Representative or Administrator role
      (Management Interface: Access &gt; Users).</div>
      <label>User ID</label><input type="text" name="user" autofocus><label>Password</label><input type="password" name="password">
      <button type="submit" class="pri">Log on</button><div class="err">${esc(message)}</div></form></div>`;
  const f = $("form", L);
  f.onsubmit = async (e) => {
    e.preventDefault();
    try {
      const j = await api("/api/login", { body: { user: f.user.value.trim(), password: f.password.value }, anon: true });
      if (j.must_change) {
        await api("/api/logout", { body: {}, anon: true }).catch(() => {});
        throw new Error("Your password has expired. Change it at the Management Interface (/) first.");
      }
      await enter();
    } catch (x) { $(".err", f).textContent = x.message; }
  };
}

async function enter() {
  try {
    T = await api("/api/tssc/state");
  } catch (e) {
    if (e.status === 403) {
      await api("/api/logout", { body: {}, anon: true }).catch(() => {});
      return logon("This user's role has no access to the service console.");
    }
    throw e;
  }
  $("#logon").classList.add("hidden");
  $("#shell").classList.remove("hidden");
  listen();
  show(PAGE);
}

async function refresh() { T = await api("/api/tssc/state"); }

function listen() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/events`);
  ws.onmessage = () => {
    clearTimeout(timer);
    timer = setTimeout(async () => { if (!T) return; await refresh(); show(PAGE); }, 400);
  };
  ws.onclose = () => setTimeout(() => { if (T) listen(); }, 3000);
}

// ------------------------------------------------------------ chrome

const TREE = [
  ["Service", [["systems", "Attached Systems"], ["problems", "Service Events"], ["health", "Health Check"], ["collect", "Data Collection"]]],
  ["Remote Services", [["callhome", "Call Home"], ["remote", "Remote Support"]]],
  ["Console", [["levels", "Code Levels"], ["log", "Console Log"]]],
];

function show(page) {
  PAGE = page;
  const open = T.system.open_problems;
  $("#banner").innerHTML = `<span class="name">TS3000 System Console</span><span class="sub">Service console of cluster ${esc(T.system.name)} &middot; ${esc(T.system.mtm)} serial ${esc(T.system.serial)}</span>
    <span class="sp"></span><span class="who">${esc(T.me.user)} (${esc(T.me.role)})</span><button id="mi">Management Interface</button><button id="off">Log off</button>`;
  $("#mi").onclick = () => window.open("/", "_blank");
  $("#off").onclick = async () => { await api("/api/logout", { body: {}, anon: true }).catch(() => {}); T = null; logon("You are logged off."); };
  $("#tree").innerHTML = TREE.map(([g, items]) => `<div class="grp">${esc(g)}</div>` + items.map(([k, n]) =>
    `<div class="it ${k === page ? "on" : ""}" data-p="${k}"><span>${esc(n)}</span>${k === "problems" && open ? `<b>${open}</b>` : ""}</div>`).join("")).join("");
  $$("#tree .it").forEach((el) => { el.onclick = () => { UI.msg = {}; show(el.dataset.p); }; });
  const sc = $("#main").scrollTop;
  PAGES[page]();
  $("#main").scrollTop = sc;
}

const panel = (title, body, tools = "") => `<div class="panel"><div class="h">${title}<span class="sp"></span>${tools}</div><div class="b">${body}</div></div>`;
const msg = (k) => (UI.msg[k] ? `<div class="msg ${UI.msg[k][0]}" id="msg-${k}">${esc(UI.msg[k][1])}</div>` : `<div class="msg" id="msg-${k}"></div>`);

/* Runs one request; the result or the error goes to the panel's message line. */
async function run(k, path, opts, good) {
  try {
    const r = await api(path, opts);
    UI.msg[k] = ["good", typeof good === "function" ? good(r) : good];
    await refresh();
  } catch (e) {
    // a refused request keeps what was typed: only the message line changes
    const el = $(`#msg-${k}`);
    if (el) { el.className = "msg err"; el.textContent = e.message; return; }
    UI.msg[k] = ["err", e.message];
  }
  show(PAGE);
}

const PAGES = {};

PAGES.systems = () => {
  const y = T.system, svc = y.state === "service";
  const pct = y.cache_size ? (100 * y.cache_used / y.cache_size).toFixed(1) : "0";
  $("#main").innerHTML = `<h2>Attached Systems</h2>` + panel("Systems this console services",
    `<table class="t"><thead><tr><th>System</th><th>Machine type-model</th><th>Serial</th><th>Distributed library</th><th>State</th><th>Heartbeat</th><th>Open service events</th></tr></thead><tbody>
      <tr><td><span class="dot ${y.open_problems ? "fail" : svc ? "warn" : ""}"></span>${esc(y.name)}</td><td>${esc(y.mtm)}</td><td class="mono">${esc(y.serial)}</td>
        <td class="mono">${esc(y.library_id)}</td><td class="${svc ? "warn" : "ok"}" id="st">${svc ? "Service Prep" : "Online"}</td>
        <td>${when(y.heartbeat)}</td><td>${y.open_problems}</td></tr></tbody></table>`)
    + panel("Cluster", `<div class="kv"><span class="k">Composite library</span><span class="mono">${esc(y.composite_id)}</span>
        <span class="k">Virtual drives in use</span><span>${y.drives_in_use} of ${y.drives}</span>
        <span class="k">Virtual volumes</span><span>${y.volumes}</span><span class="k">Host attachments</span><span>${y.hosts}</span>
        <span class="k">Tape volume cache</span><span>${bytes(y.cache_used)} of ${bytes(y.cache_size)} (${pct}%)</span>
        <span class="k">Installed</span><span>${when(y.installed)}</span></div>`)
    + panel("Service actions", `<p>Before a repair, place the cluster in service preparation: it takes no new mounts, and the volumes mounted now stay until the hosts unload them
        (${y.drives_in_use} mounted). Bring it online afterwards.</p>
      <div class="bar"><button id="prep" ${svc ? "disabled" : ""}>Service Prep</button><button id="online" ${svc ? "" : "disabled"}>Online</button></div>${msg("sys")}`);
  $("#prep").onclick = () => run("sys", "/api/tssc/cluster", { method: "PUT", body: { state: "service" } }, "The cluster is in service preparation.");
  $("#online").onclick = () => run("sys", "/api/tssc/cluster", { method: "PUT", body: { state: "online" } }, "The cluster is online.");
};

PAGES.problems = () => {
  const rows = T.problems.filter((p) => UI.filter === "all" || p.status === UI.filter);
  const p = T.problems.find((x) => x.id === UI.problem);
  $("#main").innerHTML = `<h2>Service Events</h2>` + panel("Service events",
    `<div class="bar"><label><input type="radio" name="f" value="open" ${UI.filter === "open" ? "checked" : ""}> Open</label>
      <label><input type="radio" name="f" value="closed" ${UI.filter === "closed" ? "checked" : ""}> Closed</label>
      <label><input type="radio" name="f" value="all" ${UI.filter === "all" ? "checked" : ""}> All</label>
      <span class="note">Errors of the cluster and failed health checks open service events. Select one for its details.</span></div>
    <table class="t pick" id="pt"><thead><tr><th>Number</th><th>Reference code</th><th>First seen</th><th>Last seen</th><th>Count</th><th>Description</th><th>Source</th><th>Status</th><th>Called home</th></tr></thead><tbody>
    ${rows.map((x) => `<tr data-id="${x.id}" class="${x.id === UI.problem ? "sel" : ""}"><td class="mono">${x.id}</td><td class="mono">${esc(x.ref)}</td><td>${when(x.time)}</td><td>${when(x.last)}</td>
      <td>${x.count}</td><td>${esc(x.text)}</td><td>${esc(x.source)}</td><td class="${x.status === "open" ? "fail" : "ok"}">${x.status === "open" ? "Open" : "Closed"}</td>
      <td>${x.called_home ? when(x.called_home.time) : "-"}</td></tr>`).join("") || `<tr><td colspan="9">No ${UI.filter === "all" ? "" : UI.filter + " "}service events.</td></tr>`}</tbody></table>`)
    + (p ? panel(`Service event ${p.id}`, `<div class="kv"><span class="k">Reference code</span><span class="mono">${esc(p.ref)}</span>
        <span class="k">Description</span><span>${esc(p.text)}</span><span class="k">Severity</span><span>${esc(p.severity)}</span>
        <span class="k">First seen / last seen</span><span>${when(p.time)} / ${when(p.last)} (${p.count} time(s))</span>
        <span class="k">Status</span><span>${p.status === "open" ? "Open" : `Closed ${when(p.closed?.time)} by ${esc(p.closed?.user || "")}`}</span>
        <span class="k">Call home</span><span>${p.called_home ? `${when(p.called_home.time)}: ${esc(p.called_home.result)}` : "Not called home"}</span></div>
      <p><b>Notes</b></p>${p.notes.map((n) => `<div class="note">${when(n.time)} ${esc(n.user)}: ${esc(n.text)}</div>`).join("") || `<div class="note">None.</div>`}
      <p><textarea id="note" rows="2" placeholder="Note (what was found or done)"></textarea></p>
      <div class="bar"><button id="pclose" class="pri" ${p.status === "open" ? "" : "disabled"}>Close</button><button id="preopen" ${p.status === "closed" ? "" : "disabled"}>Reopen</button>
        <button id="pcall">Call Home</button><button id="pnote">Add Note</button></div>${msg("p")}`) : "");
  $$("[name=f]").forEach((r) => { r.onchange = () => { UI.filter = r.value; show(PAGE); }; });
  $$("#pt tbody tr[data-id]").forEach((tr) => { tr.onclick = () => { UI.problem = tr.dataset.id; UI.msg = {}; show(PAGE); }; });
  if (p) {
    const act = (action, good) => run("p", `/api/tssc/problems/${p.id}`, { body: { action, note: $("#note").value } }, good);
    $("#pclose").onclick = () => act("close", `Service event ${p.id} is closed.`);
    $("#preopen").onclick = () => act("reopen", `Service event ${p.id} is open again.`);
    $("#pcall").onclick = () => act("callhome", "Recorded. HERC-SE makes no outbound call: nothing was sent.");
    $("#pnote").onclick = () => act("note", "Note added.");
  }
};

PAGES.health = () => {
  const h = T.health;
  $("#main").innerHTML = `<h2>Health Check</h2>` + panel("Cluster health check",
    `<p>Checks the tape volume cache, the volume files, the virtual drive mounts and the Hercules utilities. Each failure opens a service event.</p>
    <div class="bar"><button class="pri" id="runhc">Run Health Check</button>${h ? `<span class="note">Last run ${when(h.time)} by ${esc(h.user)}:
      <span class="${h.summary === "ok" ? "ok" : h.summary === "warn" ? "warn" : "fail"}" id="hcsum">${h.summary === "ok" ? "all checks passed" : h.summary === "warn" ? "warnings" : "failures"}</span></span>` : ""}</div>
    ${h ? `<table class="t" id="hct"><thead><tr><th>Check</th><th>Result</th><th>Detail</th></tr></thead><tbody>
      ${h.results.map((r) => `<tr><td>${esc(r.check)}</td><td class="${r.result === "ok" ? "ok" : r.result === "warn" ? "warn" : "fail"}"><span class="dot ${r.result === "ok" ? "" : r.result}"></span>${r.result === "ok" ? "Passed" : r.result === "warn" ? "Warning" : "Failed"}</td>
        <td>${esc(r.detail)}</td></tr>`).join("")}</tbody></table>` : `<p class="note">Not run yet.</p>`}${msg("hc")}`);
  $("#runhc").onclick = () => run("hc", "/api/tssc/health", { body: {} }, (r) => `Health check done: ${r.result.summary === "ok" ? "all checks passed" : r.result.summary === "warn" ? "warnings" : "failures (see Service Events)"}.`);
};

PAGES.collect = () => {
  $("#main").innerHTML = `<h2>Data Collection</h2>` + panel("Collect data for problem determination",
    `<p>Collects the cluster's configuration (without passwords and attachment keys), the event log, the service events, the volume and drive lists,
      the last health check and the code levels into one .tar.gz file, and downloads it.</p>
    <div class="bar"><button class="pri" id="col">Collect and Download</button></div>${msg("col")}`)
    + panel("Earlier collections", `<table class="t" id="ct"><thead><tr><th>File</th><th>Collected</th><th>By</th><th>Size</th></tr></thead><tbody>
      ${T.collections.map((c) => `<tr><td class="mono">${esc(c.name)}</td><td>${when(c.time)}</td><td>${esc(c.user)}</td><td>${bytes(c.size)}</td></tr>`).join("") || `<tr><td colspan="4">None.</td></tr>`}</tbody></table>
      <p class="note">The files are not kept on the console: collect again to download.</p>`);
  $("#col").onclick = async () => {
    try {
      const r = await fetch("/api/tssc/collect", { credentials: "same-origin" });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
      const name = (r.headers.get("Content-Disposition") || "").match(/filename="(.+)"/)?.[1] || "collection.tar.gz";
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await r.blob());
      a.download = name;
      document.body.appendChild(a);
      a.click();
      a.remove();
      UI.msg.col = ["good", `Collected ${name}.`];
      await refresh();
    } catch (e) { UI.msg.col = ["err", e.message]; }
    show(PAGE);
  };
};

PAGES.callhome = () => {
  const c = T.callhome;
  const f = (k, label, ph = "") => `<div class="row"><label>${esc(label)}</label><input type="text" name="${k}" value="${esc(c[k])}" placeholder="${esc(ph)}"></div>`;
  $("#main").innerHTML = `<h2>Call Home</h2>` + panel("Call home settings",
    `<p class="note">On a real console, call home reports service events to the support center. HERC-SE makes no outbound connection: with call home
      enabled, service events and tests are recorded as called home, and nothing is sent.</p>
    <div class="row"><label>Call home</label><label><input type="checkbox" name="enabled" ${c.enabled ? "checked" : ""}> Enabled</label></div>
    ${f("company", "Company")}${f("contact", "Contact name")}${f("phone", "Contact phone")}${f("email", "Contact e-mail")}${f("country", "Country (two letters)", "US")}
    ${f("server", "Support server (recorded only)", "for example support.example.com")}
    <div class="bar"><button class="pri" id="save">Save</button><button id="test" ${c.enabled ? "" : "disabled"}>Test Call Home</button></div>${msg("ch")}`)
    + panel("Tests", `<table class="t"><thead><tr><th>Time</th><th>By</th><th>Result</th></tr></thead><tbody>
      ${(c.tests || []).slice().reverse().map((t) => `<tr><td>${when(t.time)}</td><td>${esc(t.user)}</td><td>${esc(t.result)}</td></tr>`).join("") || `<tr><td colspan="3">None.</td></tr>`}</tbody></table>`);
  $("#save").onclick = () => {
    const b = { enabled: $("[name=enabled]").checked };
    for (const k of ["company", "contact", "phone", "email", "country", "server"]) b[k] = $(`[name=${k}]`).value;
    run("ch", "/api/tssc/callhome", { method: "PUT", body: b }, "Saved.");
  };
  $("#test").onclick = () => run("ch", "/api/tssc/callhome/test", { body: {} }, (r) => r.result.result);
};

PAGES.remote = () => {
  const r = T.remote;
  $("#main").innerHTML = `<h2>Remote Support</h2>` + panel("Remote support access",
    `<p>Whether the support center may open a remote support session to this console. HERC-SE records the setting; no session is ever opened.</p>
    <div class="kv"><span class="k">Remote support</span><span class="${r.allowed ? "warn" : "ok"}" id="rs">${r.allowed ? "Allowed" : "Not allowed"}</span></div>
    <div class="bar" style="margin-top:10px"><button id="allow" ${r.allowed ? "disabled" : ""}>Allow</button><button id="deny" ${r.allowed ? "" : "disabled"}>Do Not Allow</button></div>${msg("rs")}`)
    + panel("Log", `<table class="t"><thead><tr><th>Time</th><th>By</th><th>Change</th></tr></thead><tbody>
      ${(r.log || []).slice().reverse().map((l) => `<tr><td>${when(l.time)}</td><td>${esc(l.user)}</td><td>${esc(l.text)}</td></tr>`).join("") || `<tr><td colspan="3">None.</td></tr>`}</tbody></table>`);
  $("#allow").onclick = () => run("rs", "/api/tssc/remote", { method: "PUT", body: { allowed: true } }, "Remote support is allowed.");
  $("#deny").onclick = () => run("rs", "/api/tssc/remote", { method: "PUT", body: { allowed: false } }, "Remote support is not allowed.");
};

PAGES.levels = () => {
  $("#main").innerHTML = `<h2>Code Levels</h2>` + panel("Installed code", `<table class="t" id="lv"><thead><tr><th>Component</th><th>Level</th></tr></thead><tbody>
    ${T.levels.map((l) => `<tr><td>${esc(l.component)}</td><td class="mono">${esc(l.level)}</td></tr>`).join("")}</tbody></table>`);
};

PAGES.log = () => {
  $("#main").innerHTML = `<h2>Console Log</h2>` + panel("Events of the cluster, newest first", `<table class="t"><thead><tr><th>Time</th><th>Severity</th><th>User</th><th>Event</th></tr></thead><tbody>
    ${T.events.slice().reverse().map((e) => `<tr><td>${when(e.time)}</td><td class="${e.severity === "info" ? "" : e.severity === "warning" ? "warn" : "fail"}">${esc(e.severity)}</td><td>${esc(e.user || "")}</td><td>${esc(e.text)}</td></tr>`).join("")}</tbody></table>`);
};

start().catch((e) => { document.body.textContent = e.message; });
