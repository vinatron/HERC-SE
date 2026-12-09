/* Enterprise Storage Server Specialist (HERC-SE): the console of a storage
   console set up as an ESS 2105 (storage.sh --model ess2105).
   Panels in the manner of the ESS Specialist of the 2105 E/F models: a
   navigation frame (Introduction, Status, Problem Notification,
   Communications, Storage Allocation, Users, Licensed Internal Code, Copy
   Services), S/390 Storage (LCUs, CKD disk groups, volumes, PAV) and Open
   System Storage (hosts, fixed block disk groups, volumes), and the ESS Copy
   Services panels (Volumes, Logical Subsystems, Paths, Tasks).
   Every change is made with DSCLI commands (POST /api/dscli), which the
   result windows show; Copy Services tasks are saved on the console
   (/api/cs/tasks) and run by the panels or by the ESS Copy Services CLI
   (rsExecuteTask.sh). The drawings are original. */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hex2 = (n) => n.toString(16).toUpperCase().padStart(2, "0");
let S = null, INFO = null, PAGE = "intro", TASKS = [], timer = null;
const SEL = { lcu: null, host: null, devs: new Set() };
const CS = { tab: "volumes", srcLss: null, tgtDev: "local", tgtLss: null, src: null, tgt: null };

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || (opts.body ? "POST" : "GET"), credentials: "same-origin",
    headers: opts.body ? { "Content-Type": "application/json" } : {}, body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let j = {};
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (r.status === 401 && !opts.anon) { logon("Your session ended. Sign on again."); throw new Error("Not signed on"); }
  if (!r.ok) throw Object.assign(new Error(j.error || `HTTP ${r.status}`), { data: j });
  return j;
}
const dscli = (command) => api("/api/dscli", { body: { command, confirmed: true } });
const clean = (t) => String(t || "").split("\n").filter((l) => !l.startsWith("Date/Time:")).join("\n").trim();
const can = (...g) => S && S.me.groups.some((x) => g.includes(x));
const CONFIG = ["admin", "op_storage", "op_volume"], COPY = ["admin", "op_copy_services"], USERS = ["admin", "secadmin"];
const LEVELS = [["View", "monitor"], ["Operation", "op_copy_services"], ["Configuration", "op_storage,op_volume"], ["Administration", "admin"]];
const level = (groups) => (groups.includes("admin") ? "Administration" : groups.includes("op_storage") || groups.includes("op_volume")
  ? "Configuration" : groups.includes("op_copy_services") ? "Operation" : groups.includes("secadmin") ? "Administration (security)" : "View");

// ------------------------------------------------------------- dialogs

function dialog(title, html, buttons = [["OK"]], onOpen) {
  return new Promise((resolve) => {
    const M = $("#modal");
    M.innerHTML = `<div class="dlg"><div class="cap">${esc(title)}</div><div class="body">${html}</div>
      <div class="bar">${buttons.map((b, i) => `<button class="btn" data-i="${i}">${esc(b[0])}</button>`).join("")}</div></div>`;
    M.classList.remove("hidden");
    const body = $(".body", M);
    if (onOpen) onOpen(body);
    $$(".bar .btn", M).forEach((btn) => {
      btn.onclick = async () => {
        const b = buttons[+btn.dataset.i];
        if (b[1]) {
          const r = await b[1](body);
          if (r === false) return;
        }
        M.classList.add("hidden");
        resolve(b[0]);
      };
    });
  });
}

/* Runs DSCLI commands one after another (fn gets run(cmd), which returns the
   output, or stops the job when a command fails) and shows what was done. */
async function job(title, fn) {
  const log = [];
  let ok = true;
  const run = async (cmd) => {
    const j = await dscli(cmd);
    const out = clean(j.output);
    log.push({ cmd, out, rc: j.rc });
    if (j.rc) throw Object.assign(new Error(out), { logged: true });
    return out;
  };
  try { await fn(run); } catch (e) { ok = false; if (!e.logged) log.push({ cmd: "", out: e.message, rc: 1 }); }
  await refresh();
  show(PAGE);
  await dialog(title, `<p class="${ok ? "ok" : "err"}">${ok ? "The configuration update completed successfully."
    : "The configuration update did not complete."}</p>
    <pre>${log.map((l) => (l.cmd ? `dscli> ${esc(masked(l.cmd))}\n` : "") + esc(l.out)).join("\n")}</pre>`);
  return ok;
}
const masked = (cmd) => cmd.replace(/(-remotekey|-pw)\s+("[^"]*"|\S+)/g, "$1 ********");
const idOf = (out, re) => (out.match(re) || [])[1];

// --------------------------------------------------------------- logon

async function start() {
  INFO = await api("/api/info", { anon: true });
  if (INFO.session && !INFO.session.must_change) return enter();
  logon();
}

function logon(message = "", stage = "logon", ctx = {}) {
  $("#nav").innerHTML = "";
  const change = stage === "change";
  $("#main").innerHTML = `<div class="logon"><div class="dlg"><div class="cap">Enter Network Password</div><div class="body">
    <form autocomplete="off">
      <p>${change ? "Your password has expired. Type a new password." : "Please type your user name and password."}</p>
      <div class="row"><label class="f">Site:</label>${esc(location.host)}</div>
      <div class="row"><label class="f">Realm:</label>ESS Specialist (${esc(INFO.name)})</div>
      ${change ? `<div class="row"><label class="f">New password</label><input type="password" name="new"></div>
        <div class="row"><label class="f">Confirm new password</label><input type="password" name="confirm"></div>
        ${ctx.needs_setup_key ? `<div class="row"><label class="f">Setup key</label><input type="text" name="key"></div>` : ""}`
      : `<div class="row"><label class="f">User Name</label><input type="text" name="user" autofocus></div>
        <div class="row"><label class="f">Password</label><input type="password" name="password"></div>`}
      <div class="bar" style="justify-content:flex-end"><button class="btn" type="submit">OK</button></div>
      <div class="err">${esc(message)}</div></form></div></div>
    <p class="note">${esc(INFO.login_message || "")}</p></div>`;
  const f = $("#main form");
  f.onsubmit = async (e) => {
    e.preventDefault();
    try {
      if (!change) {
        const j = await api("/api/login", { body: { user: f.user.value.trim(), password: f.password.value }, anon: true });
        if (j.must_change) return logon("", "change", { old: f.password.value, needs_setup_key: j.needs_setup_key });
        return enter();
      }
      if (f.new.value !== f.confirm.value) throw new Error("The passwords do not match.");
      await api("/api/password", { body: { old: ctx.old, new: f.new.value, setup_key: f.key ? f.key.value : "" }, anon: true });
      enter();
    } catch (x) { $(".err", f).textContent = x.message; }
  };
}

async function enter() {
  await refresh();
  nav();
  listen();
  show(PAGE);
}

async function refresh() {
  S = await api("/api/state");
  TASKS = await api("/api/cs/tasks").catch(() => []);
  return S;
}

function listen() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/events`);
  ws.onmessage = () => {
    clearTimeout(timer);
    timer = setTimeout(async () => { if (!$("#modal").classList.contains("hidden")) return; await refresh(); show(PAGE); }, 500);
  };
  ws.onclose = () => setTimeout(() => { if (S) listen(); }, 3000);
}

const NAV = [["intro", "Introduction"], ["status", "Status"], ["problem", "Problem Notification"], ["comms", "Communications"],
  ["alloc", "Storage Allocation"], ["users", "Users"], ["lic", "Licensed Internal Code"], ["copy", "Copy Services"]];

function nav() {
  $("#nav").innerHTML = NAV.map(([k, t]) => `<button data-k="${k}">${t}</button>`).join("")
    + `<div class="who">Signed on as <b>${esc(S.me.user)}</b><br>(${esc(level(S.me.groups))})<br><a href="#" id="signoff">Sign off</a></div>`;
  $$("#nav button").forEach((b) => { b.onclick = () => show(b.dataset.k); });
  $("#signoff").onclick = async (e) => {
    e.preventDefault();
    await api("/api/logout", { body: {}, anon: true }).catch(() => {});
    S = null;
    INFO = await api("/api/info", { anon: true });
    logon("You are signed off.");
  };
}

function show(page) {
  PAGE = page;
  const top = { s390: "alloc", open: "alloc" }[page] || page;
  $$("#nav button").forEach((b) => b.classList.toggle("on", b.dataset.k === top));
  const sc = $("#main").scrollTop;
  (PAGES[page] || PAGES.intro)();
  $("#main").scrollTop = sc;
}

const title = (t, extra = "") => `<div class="titlebar"><h1 class="panel">${t}</h1>${extra}</div>`;

// ---------------------------------------------------------- drawings

function welcomeArt() {
  // an original drawing: a lattice of pipes with storage cubes and globes
  let s = `<svg viewBox="0 0 320 200" width="320" height="200" xmlns="http://www.w3.org/2000/svg">
    <defs><radialGradient id="gl" cx="35%" cy="30%"><stop offset="0" stop-color="#fff"/><stop offset=".5" stop-color="#e98a8a"/><stop offset="1" stop-color="#8c2525"/></radialGradient>
    <linearGradient id="cb" x1="0" x2="1"><stop offset="0" stop-color="#3c5fa8"/><stop offset="1" stop-color="#18306a"/></linearGradient></defs>
    <rect width="320" height="200" fill="#e8ecf6"/>`;
  for (let i = 0; i < 9; i++) s += `<line x1="${-40 + i * 45}" y1="200" x2="${40 + i * 45}" y2="0" stroke="#7b8fb8" stroke-width="4"/>`;
  for (let j = 0; j < 6; j++) s += `<line x1="0" y1="${20 + j * 34}" x2="320" y2="${4 + j * 34}" stroke="#93a6cc" stroke-width="3"/>`;
  [[60, 60], [150, 130], [240, 50], [270, 150], [110, 170]].forEach(([x, y]) => {
    s += `<circle cx="${x}" cy="${y}" r="16" fill="url(#gl)"/><rect x="${x - 7}" y="${y + 14}" width="14" height="8" fill="#556"/>`;
  });
  [[190, 85, 34], [40, 120, 26], [255, 105, 22]].forEach(([x, y, w]) => {
    s += `<polygon points="${x},${y} ${x + w},${y - w / 3} ${x + w},${y + w * 0.7} ${x},${y + w}" fill="url(#cb)"/>
      <polygon points="${x},${y} ${x - w * 0.6},${y - w / 3} ${x - w * 0.6 + w},${y - w * 0.66} ${x + w},${y - w / 3}" fill="#6d8ad0"/>
      <polygon points="${x},${y} ${x - w * 0.6},${y - w / 3} ${x - w * 0.6},${y + w * 0.66} ${x},${y + w}" fill="#26437e"/>`;
  });
  return s + `</svg>`;
}

// ------------------------------------------------------------- pages

const PAGES = {};

PAGES.intro = () => {
  const y = S.system;
  $("#main").innerHTML = `<div class="welcome"><div>${welcomeArt()}</div><div>
      <h1>Welcome to the<br>Enterprise Storage<br>Server Specialist</h1>
      <div class="mt"><div><span>Machine Type:</span><b>${esc(y.mtm.split("-")[0])}</b></div>
        <div><span>Machine Model:</span><b>${esc(y.mtm.split("-")[1] || "")}</b></div>
        <div><span>Serial Number:</span><b>${esc(y.serial)}</b></div>
        <div><span>WWNN:</span><b>${esc(y.wwnn)}</b></div>
        <div><span>Name:</span><b>${esc(y.name)}</b></div></div>
      <div class="bar" style="justify-content:center;margin-top:18px"><button class="btn" id="readme">View README</button></div></div></div>
    <p class="note">The navigation frame on the left side gives the tasks of the ESS Specialist. S/390 hosts reach the
      volumes of this storage server through a HERC-SE Support Element's Storage Systems task: in IOCP mode a
      <span class="mono">CNTLUNIT UNIT=2105,CUADD=<i>lcu</i></span> with <span class="mono">IODEVICE UNITADD=<i>nn</i></span>
      is device <i>nn</i> of LCU <i>lcu</i>.</p>`;
  $("#readme").onclick = () => dialog("README", `<pre>HERC-SE storage console, ESS 2105 model (${esc(y.mtm)})
Storage image ${esc(y.image_id)}

This console keeps its volumes as Hercules DASD image files, one
Hercules device server per logical control unit. The panels are in the
manner of the ESS Specialist; every configuration change is made with a
DSCLI command, shown in the window that reports it.

Limits of this model: LCUs 00-0F (3990-3, 3990-3 TPF, 3990-6 emulation),
3390 volumes up to 10017 cylinders (3390-9), 3380-track volumes of 2226 and
3339 cylinders, RAID-5 disk groups, PAV aliases, FlashCopy and PPRC
(synchronous and extended distance).

The DS8000 Storage Management GUI and the DSCLI also work with this
console: ${esc(location.origin)}/?gui=ds</pre>`);
};

PAGES.status = () => {
  const ev = (S.events || []).slice().reverse();
  const probs = ev.filter((e) => e.severity !== "info");
  const comp = (n, ok = true) => `<div class="box" style="background:${ok ? "#d6ebd6" : "#f4c2c2"}">${n}</div>`;
  $("#main").innerHTML = title("Status - Graphical View", `<button class="btn" id="rf">Refresh Data</button>`)
    + `<div class="alloc"><div class="lane"><span class="lbl">Host adapters</span>${[1, 2, 3, 4].map((b) => comp(`Bay ${b}`)).join("")}</div>
      <div class="lane"><div class="cl"><b>Cluster 1</b><div class="lane">${comp("Processor")}${comp("Cache")}${comp("NVS")}${comp("DA pair 1")}</div></div>
        <div class="cl"><b>Cluster 2</b><div class="lane">${comp("Processor")}${comp("Cache")}${comp("NVS")}${comp("DA pair 2")}</div></div></div>
      <div class="lane"><span class="lbl">Disk groups</span>${S.arraysites.map((a) => comp(a.id)).join("")}</div></div>
    <h2 class="sub">Problem Log</h2>
    <div class="scroll"><table class="t"><thead><tr><th>Date and time</th><th>Severity</th><th>Description</th></tr></thead><tbody>
    ${probs.length ? probs.map((e) => `<tr><td>${new Date(e.time * 1000).toLocaleString()}</td><td>${esc(e.severity)}</td><td>${esc(e.text)}</td></tr>`).join("")
    : `<tr><td colspan="3">No problems are logged.</td></tr>`}</tbody></table></div>
    <h2 class="sub">Event Log</h2>
    <div class="scroll"><table class="t"><thead><tr><th>Date and time</th><th>User</th><th>Event</th></tr></thead><tbody>
    ${ev.slice(0, 200).map((e) => `<tr><td>${new Date(e.time * 1000).toLocaleString()}</td><td>${esc(e.user || "")}</td><td>${esc(e.text)}</td></tr>`).join("")}</tbody></table></div>`;
  $("#rf").onclick = async () => { await refresh(); show("status"); };
};

PAGES.problem = () => {
  $("#main").innerHTML = title("Problem Notification") + `<p class="note">On a real ESS the problem notification panels
    send e-mail, pager calls and SNMP traps for problems. In HERC-SE the storage console keeps its problems in the
    Status panel's problem log, and the Support Elements that use its volumes show attachment problems in their own
    event logs.</p>
    <fieldset><legend>E-mail</legend><div class="row"><label class="f">Address</label><input type="text" disabled placeholder="not used in HERC-SE"></div></fieldset>
    <fieldset><legend>SNMP</legend><div class="row"><label class="f">Community</label><input type="text" disabled placeholder="not used in HERC-SE"></div></fieldset>`;
};

PAGES.comms = () => {
  const paths = S.pprc_paths || [];
  $("#main").innerHTML = title("Communications") + `<table class="t" style="max-width:700px"><tbody>
      <tr><th>Storage console address</th><td>${esc(location.origin)}</td></tr>
      <tr><th>Cluster 1</th><td>${esc(location.host)} (one console serves both clusters)</td></tr>
      <tr><th>Cluster 2</th><td>${esc(location.host)}</td></tr>
      <tr><th>Storage image</th><td>${esc(S.system.image_id)}</td></tr>
      <tr><th>World-wide node name</th><td>${esc(S.system.wwnn)}</td></tr>
      <tr><th>Remote service access</th><td>Disabled</td></tr></tbody></table>
    <h2 class="sub">Remote storage servers (PPRC paths)</h2>
    <table class="t" style="max-width:700px"><thead><tr><th>Remote storage server</th><th>Address</th><th>Source LSS</th><th>Target LSS</th></tr></thead><tbody>
    ${paths.length ? paths.map((p) => `<tr><td>${esc(p.remotedev)}</td><td>${esc(p.url)}</td><td>${esc(p.srclss)}</td><td>${esc(p.tgtlss)}</td></tr>`).join("")
    : `<tr><td colspan="4">None (Copy Services, Paths)</td></tr>`}</tbody></table>`;
};

// ------------------------------------------------------ storage allocation

const siteUse = (siteId) => {
  const a = S.arrays.find((x) => x.site === siteId);
  if (!a) return { kind: "", text: "Unassigned" };
  const r = S.ranks.find((x) => x.array === a.id);
  if (!r) return { kind: "", text: `Array ${a.id}`, array: a };
  const p = S.pools.find((x) => x.id === r.pool);
  return { kind: r.stgtype, text: p ? p.name : `Rank ${r.id}`, array: a, rank: r, pool: p };
};
const siteLoc = (siteId) => {
  const n = +siteId.slice(1);
  return `DA pair ${n <= 4 ? 1 : 2}, cluster ${n % 2 ? 1 : 2}, loop ${n <= 2 || (n > 4 && n <= 6) ? "A" : "B"}`;
};

PAGES.alloc = () => {
  const hosts = S.hosts;
  $("#main").innerHTML = title("Storage Allocation - Graphical View", `<button class="btn" id="rf">Refresh Data</button>`)
    + `<div class="alloc">
      <div class="lane"><span class="lbl">Host systems</span>${hosts.length ? hosts.map((h) => `<div class="box host" title="${esc(h.profile)}">${esc(h.name)}<br><small>${esc(h.hosttype)}</small></div>`).join("") : "<i>none defined</i>"}</div>
      <div class="lane"><span class="lbl">Host adapters</span>${S.ioports.map((p) => `<div class="box port">${esc(p.id)}<br><small>${esc(p.topo)}</small></div>`).join("")}</div>
      <div class="lane"><div class="cl"><b>Cluster 1</b><div class="lane">${S.arraysites.filter((a) => +a.id.slice(1) % 2).map(dgBox).join("")}</div></div>
        <div class="cl"><b>Cluster 2</b><div class="lane">${S.arraysites.filter((a) => !(+a.id.slice(1) % 2)).map(dgBox).join("")}</div></div></div>
      <div class="legend"><span style="background:#d6ebd6"></span>S/390 (CKD) disk group<span style="background:#f5e2c6"></span>Open systems (fixed block) disk group<span style="background:#fff"></span>Not configured</div>
    </div>
    <div class="bar bottom"><button class="btn" id="b390">S/390 Storage</button><button class="btn" id="bopen">Open System Storage</button></div>`;
  $("#rf").onclick = async () => { await refresh(); show("alloc"); };
  $("#b390").onclick = () => show("s390");
  $("#bopen").onclick = () => show("open");
};
function dgBox(a) {
  const u = siteUse(a.id);
  return `<div class="box dg ${u.kind}">${a.id}<br><small>${esc(u.text)}<br>${(8 * a.dkcap).toFixed(0)} GB raw</small></div>`;
}

// --------------------------------------------------------- S/390 storage

const lcuPool = (lcu) => S.pools.find((p) => p.stgtype === "ckd" && p.name === `LCU ${lcu}`);
const lcuRow = (lcu) => S.lcus.find((l) => l.id === lcu);
const lcuVols = (lcu) => S.volumes.filter((v) => v.id.slice(0, 2) === lcu && v.kind !== "fb");
const EMUL = { "3990-3": "3990-3", "3990-6": "3990-6", "3990-tpf": "3990-3 TPF" };

PAGES.s390 = () => {
  const max = S.system.rules.max_lcu;
  const rows = [];
  for (let n = 0; n <= max; n++) {
    const id = hex2(n), l = lcuRow(id), vols = lcuVols(id), p = lcuPool(id);
    const bases = vols.filter((v) => v.kind === "ckd").length, al = vols.filter((v) => v.kind === "alias").length;
    rows.push(`<tr data-l="${id}" class="${SEL.lcu === id ? "sel" : ""}"><td>${id}</td><td>Device Adapter Pair: ${(n >> 1) % 2 + 1}<br>Cluster: ${n % 2 + 1}</td>
      <td>${l ? EMUL[l.type] || l.type : "-"}</td><td>${l ? l.ss : "-"}</td><td>${l ? "FF" : "-"}</td>
      <td>${l ? `${bases} Base IDs<br>${al} Alias IDs` : "not configured"}</td>
      <td>${p ? `${p.numranks} RAID array(s) defined` : "0 disk groups"}</td><td>${p ? `${p.avail * 1113} Cylinders` : "-"}</td></tr>`);
  }
  const lcu = SEL.lcu, vols = lcu ? lcuVols(lcu) : [];
  $("#main").innerHTML = title("S/390 Storage", `<button class="btn" id="rf">Refresh Data</button>`)
    + `<h2 class="sub">Logical Control Units (LCUs)</h2><div class="scroll"><table class="t" id="lcus"><thead><tr><th>LCU</th><th>Location</th>
      <th>Emulation</th><th>SSID</th><th>PAV Start</th><th>Device IDs</th><th>Storage Summary</th><th>Free Space</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>
    <h2 class="sub">LCU Devices${lcu ? ` - LCU ${lcu}` : ""}</h2><div class="scroll"><table class="t" id="devs"><thead><tr><th></th><th>Device ID</th><th>Base/Alias</th><th>Storage Type</th>
      <th>Device Type</th><th>Cylinders</th><th>Capacity</th><th>Volume serial</th><th>Location</th></tr></thead><tbody>
      ${vols.length ? vols.map((v) => `<tr><td><input type="checkbox" data-v="${v.id}" ${SEL.devs.has(v.id) ? "checked" : ""}></td><td>${v.id.slice(2)} (${v.id})</td>
        <td>${v.kind === "alias" ? `Alias of ${v.base.slice(2)}` : "Base"}</td><td>RAID Array</td><td>${esc(v.mtm)}</td>
        <td>${v.cyl || "-"}</td><td>${v.gb ? v.gb.toFixed(2) + " GB" : "-"}</td><td>${esc(v.volser || "-")}</td><td>${esc(S.pools.find((p) => p.id === v.pool)?.name || "")}</td></tr>`).join("")
    : `<tr><td colspan="9">${lcu ? "No devices are defined in this LCU." : "Select an LCU in the table above."}</td></tr>`}</tbody></table></div>
    <div class="bar bottom"><button class="btn" id="cfglcu">Configure LCU</button><button class="btn" id="cfgdg">Configure CKD Disk Groups</button>
      <button class="btn" id="addv">Add CKD Volumes</button><button class="btn" id="pav">Modify PAV Assignments</button><button class="btn" id="rmv">Remove CKD Volumes</button></div>`;
  $("#rf").onclick = async () => { await refresh(); show("s390"); };
  $$("#lcus tbody tr").forEach((tr) => { tr.onclick = () => { SEL.lcu = tr.dataset.l; SEL.devs.clear(); show("s390"); }; });
  $$("#devs input[data-v]").forEach((c) => { c.onchange = () => (c.checked ? SEL.devs.add(c.dataset.v) : SEL.devs.delete(c.dataset.v)); });
  const need = (fn, needsLcu = true) => () => {
    if (!can(...CONFIG)) return dialog("ESS Specialist", "<p>Your access level does not allow configuration changes.</p>");
    if (!SEL.lcu) return dialog("ESS Specialist", "<p>Select an LCU first.</p>");
    if (needsLcu && !lcuRow(SEL.lcu)) return dialog("ESS Specialist", `<p>LCU ${SEL.lcu} is not configured yet: use Configure LCU first.</p>`);
    return fn(SEL.lcu);
  };
  $("#cfglcu").onclick = need(configureLcu, false);
  $("#cfgdg").onclick = need(configureCkdDiskGroups);
  $("#addv").onclick = need(addCkdVolumes);
  $("#pav").onclick = need(modifyPav);
  $("#rmv").onclick = need(removeCkdVolumes);
};

async function configureLcu(lcu) {
  const l = lcuRow(lcu);
  const ssid = l ? l.ss : `${S.system.serial.slice(-2).replace(/[^0-9A-F]/gi, "0").toUpperCase()}${lcu}`.slice(-4).padStart(4, "0");
  let v = null;
  const r = await dialog(`Configure LCU ${lcu}`, `
    <div class="row"><label class="f">Logical Control Unit Emulation Mode</label><select name="t">${S.system.rules.lcu_types.map((t) => `<option value="${t}" ${(l ? l.type : "3990-6") === t ? "selected" : ""}>${EMUL[t] || t}</option>`).join("")}</select></div>
    <div class="row"><label class="f">Subsystem Identifier (SSID)</label><input type="text" name="ss" maxlength="4" size="6" value="${ssid}"></div>
    <div class="row"><label class="f">Parallel Access Volumes (PAV)</label>Enabled: aliases are made with Modify PAV Assignments</div>
    <p class="note">The SSID is 4 hexadecimal digits, unique among the storage subsystems of the installation, and must not begin with FF.</p>
    <div class="err"></div>`, [["Perform Configuration Update", (b) => {
    const ss = $("[name=ss]", b).value.trim().toUpperCase();
    if (!/^[0-9A-F]{1,4}$/.test(ss) || ss.padStart(4, "0").startsWith("FF")) { $(".err", b).textContent = "Give an SSID of 4 hexadecimal digits that does not begin with FF."; return false; }
    v = { t: $("[name=t]", b).value, ss };
    return true;
  }], ...(l && !lcuVols(lcu).length ? [["Remove LCU", () => { v = { remove: true }; return true; }]] : []), ["Cancel Configuration Update"]]);
  if (!v) return;
  if (v.remove) return job(`Configure LCU ${lcu}`, (run) => run(`rmlcu -quiet ${lcu}`));
  return job(`Configure LCU ${lcu}`, (run) => run(l ? `chlcu -ss ${v.ss} -lcutype ${v.t} ${lcu}` : `mklcu -qty 1 -id ${lcu} -ss ${v.ss} -lcutype ${v.t}`));
}

async function configureCkdDiskGroups(lcu) {
  const p = lcuPool(lcu);
  const rows = S.arraysites.map((a) => {
    const u = siteUse(a.id);
    const mine = p && u.pool && u.pool.id === p.id;
    const opts = !u.array ? `<option value="">-</option><option value="add">Define as RAID array for LCU ${lcu}</option>`
      : mine && !p.numvols ? `<option value="">-</option><option value="rm">Undefine (no volumes)</option>` : "";
    const cap = (a.dkcap * (a.spare ? 6 : 7)).toFixed(1);
    return `<tr><td>${a.id}</td><td>${siteLoc(a.id)}</td><td>${u.array ? "RAID Array" : "Undefined"}</td><td>${u.kind === "ckd" ? esc(u.text) : u.kind === "fb" ? "Open systems" : "-"}</td>
      <td>${cap} GB</td><td>${opts ? `<select data-s="${a.id}">${opts}</select>` : mine ? "in use" : "-"}</td></tr>`;
  }).join("");
  let picks = null;
  await dialog(`Configure CKD Disk Groups - LCU ${lcu}`, `<table class="t"><thead><tr><th>Disk Group</th><th>Location</th><th>Storage Type</th>
    <th>Assigned to</th><th>Capacity</th><th>Modification</th></tr></thead><tbody>${rows}</tbody></table>
    <p class="note">A disk group is defined as a RAID-5 array (6+P+S on the groups that hold the spares, 7+P on the others)
    and formatted for this LCU's CKD volumes: in this console, a rank in extent pool "LCU ${lcu}".</p>`,
  [["Perform Configuration Update", (b) => { picks = $$("select[data-s]", b).filter((s) => s.value).map((s) => [s.dataset.s, s.value]); return true; }],
    ["Cancel Configuration Update"]]);
  if (!picks || !picks.length) return;
  return job(`Configure CKD Disk Groups - LCU ${lcu}`, async (run) => {
    let pool = lcuPool(lcu)?.id;
    for (const [site, act] of picks) {
      if (act === "add") {
        const aid = idOf(await run(`mkarray -raidtype 5 -arsite ${site}`), /Array (A\d+)/);
        const rid = idOf(await run(`mkrank -array ${aid} -stgtype ckd`), /Rank (R\d+)/);
        if (!pool) pool = idOf(await run(`mkextpool -rankgrp ${parseInt(lcu, 16) % 2} -stgtype ckd "LCU ${lcu}"`), /pool (P\d+)/);
        await run(`chrank -extpool ${pool} ${rid}`);
      } else {
        const u = siteUse(site);
        await run(`chrank -unassign ${u.rank.id}`);
        await run(`rmrank -quiet ${u.rank.id}`);
        await run(`rmarray -quiet ${u.array.id}`);
      }
    }
    await refresh();
    const pp = lcuPool(lcu);
    if (pp && !pp.numranks) await run(`rmextpool -quiet ${pp.id}`);
  });
}

const CKD_SIZES = { 3390: [[1113, "3390-1"], [2226, "3390-2"], [3339, "3390-3"], [10017, "3390-9"]], 3380: [[2226, "3390-2 (3380-track mode)"], [3339, "3390-3 (3380-track mode)"]] };

async function addCkdVolumes(lcu) {
  const p = lcuPool(lcu);
  if (!p) return dialog("Add CKD Volumes", `<p>LCU ${lcu} has no disk groups: use Configure CKD Disk Groups first.</p>`);
  const free = p.avail * 1113;
  const list = [];
  let vs = "";
  await dialog(`Add Volumes for LCU ${lcu}`, `
    <b>Available Capacity, per Volume Type</b>
    <table class="t"><thead><tr><th>Storage Type</th><th>Track Format</th><th>Max Available Capacity</th><th>Max Contiguous Capacity</th></tr></thead><tbody>
      <tr><td>RAID Array</td><td>3390</td><td>${free} Cylinders</td><td>${Math.min(free, S.system.rules.max_cyl)} Cylinders</td></tr>
      <tr><td></td><td>3380</td><td>${free} Cylinders</td><td>${Math.min(free, 3339)} Cylinders</td></tr></tbody></table>
    <div style="display:grid;grid-template-columns:260px 80px 1fr;gap:10px;margin-top:10px">
      <fieldset><legend>Volume Attributes</legend>
        <div class="row"><select name="st"><option>RAID Array</option></select> Storage Type</div>
        <div class="row"><select name="tf"><option>3390</option><option>3380</option></select> Track Format</div>
        <div class="row"><select name="cyl"></select> Cylinders</div>
        <div class="row"><input type="number" name="cust" min="1" max="${S.system.rules.max_cyl}" style="width:70px" placeholder="custom"> Custom cylinders</div>
        <div class="row"><input type="number" name="n" value="1" min="1" max="256" style="width:70px"> Number of Volumes</div>
        <div class="row"><input type="text" name="vs" maxlength="2" size="3"> Volume serial prefix (HERC-SE, optional)</div></fieldset>
      <div style="display:flex;flex-direction:column;gap:8px;justify-content:center"><button class="btn" id="add">Add &gt;&gt;</button><button class="btn" id="rem">&lt;&lt; Remove</button></div>
      <fieldset><legend>New Volumes</legend><table class="t" id="nv"><thead><tr><th>Number</th><th>Storage Type</th><th>Volume Type</th><th>Cylinders</th></tr></thead><tbody></tbody></table></fieldset></div>
    <div class="err"></div>`,
  [["Perform Configuration Update", (b) => { vs = $("[name=vs]", b).value.trim().toUpperCase(); return true; }], ["Cancel Configuration Update", () => { list.length = 0; return true; }]],
  (b) => {
    const tf = $("[name=tf]", b), cyl = $("[name=cyl]", b);
    const fill = () => { cyl.innerHTML = CKD_SIZES[tf.value].map(([c, n]) => `<option value="${c}">${c} (${n})</option>`).join(""); };
    tf.onchange = fill; fill();
    let sel = -1;
    const draw = () => {
      $("#nv tbody", b).innerHTML = list.map((x, i) => `<tr data-i="${i}" class="${i === sel ? "sel" : ""}"><td>${x.n}</td><td>RAID Array</td><td>${x.tf}</td><td>${x.cyl}</td></tr>`).join("");
      $$("#nv tbody tr", b).forEach((tr) => { tr.onclick = () => { sel = +tr.dataset.i; draw(); }; });
    };
    $("#add", b).onclick = () => {
      const cust = +$("[name=cust]", b).value;
      const c = tf.value === "3390" && cust ? cust : +cyl.value, n = +$("[name=n]", b).value || 1;
      const used = list.reduce((t, x) => t + Math.ceil(x.cyl / 1113) * 1113 * x.n, 0);
      if (used + Math.ceil(c / 1113) * 1113 * n > free) { $(".err", b).textContent = "There is not enough free capacity in this LCU's disk groups."; return; }
      $(".err", b).textContent = "";
      list.push({ tf: tf.value, cyl: c, n });
      draw();
    };
    $("#rem", b).onclick = () => { if (sel >= 0) { list.splice(sel, 1); sel = -1; draw(); } };
  });
  if (!list.length) return;
  const used = new Set(lcuVols(lcu).map((v) => v.id));
  let next = 0;
  const take = () => { while (used.has(lcu + hex2(next))) next++; const id = lcu + hex2(next); used.add(id); return id; };
  return job(`Add Volumes for LCU ${lcu}`, async (run) => {
    for (const x of list) {
      const ids = Array.from({ length: x.n }, take);
      await run(`mkckdvol -extpool ${p.id} -cap ${x.cyl} -datatype ${x.tf}${vs ? ` -volser ${vs}` : ""} ${ids.join(" ")}`);
    }
  });
}

async function modifyPav(lcu) {
  const vols = lcuVols(lcu), bases = vols.filter((v) => v.kind === "ckd"), al = vols.filter((v) => v.kind === "alias");
  if (!bases.length) return dialog("Modify PAV Assignments", `<p>LCU ${lcu} has no base volumes.</p>`);
  let pick = null;
  await dialog(`Modify PAV Assignments - LCU ${lcu}`, `<table class="t"><thead><tr><th>Base</th><th>Device Type</th><th>Aliases</th><th>Add aliases</th></tr></thead><tbody>
    ${bases.map((v) => `<tr><td>${v.id.slice(2)}</td><td>${esc(v.mtm)}</td><td>${al.filter((a) => a.base === v.id).map((a) => a.id.slice(2)).join(" ") || "-"}</td>
      <td><input type="number" min="0" max="16" value="0" style="width:50px" data-b="${v.id}"></td></tr>`).join("")}</tbody></table>
    ${al.length ? `<div class="row"><label><input type="checkbox" name="rmall"> Remove all alias assignments of this LCU</label></div>` : ""}
    <p class="note">Alias addresses are taken from the top of the LCU (FF) downward, as the ESS assigns them.</p>`,
  [["Perform Configuration Update", (b) => {
    pick = { add: $$("input[data-b]", b).map((i) => [i.dataset.b, +i.value]).filter(([, n]) => n > 0), rmall: $("[name=rmall]", b)?.checked };
    return true;
  }], ["Cancel Configuration Update"]]);
  if (!pick || (!pick.add.length && !pick.rmall)) return;
  const used = new Set(vols.map((v) => v.id));
  if (pick.rmall) al.forEach((a) => used.delete(a.id));
  return job(`Modify PAV Assignments - LCU ${lcu}`, async (run) => {
    if (pick.rmall) await run(`rmckdvol -quiet ${al.map((a) => a.id).join(" ")}`);
    for (const [base, n] of pick.add) {
      let top = 255;
      for (;;) {
        let ok = true;
        for (let k = 0; k < n; k++) if (used.has(lcu + hex2(top - k)) || top - k < 0) { ok = false; break; }
        if (ok) break;
        top--;
        if (top < n - 1) throw new Error(`LCU ${lcu} has no ${n} free addresses for aliases.`);
      }
      for (let k = 0; k < n; k++) used.add(lcu + hex2(top - k));
      await run(`mkaliasvol -base ${base} -order decrement -qty ${n} ${lcu}${hex2(top)}`);
    }
  });
}

async function removeCkdVolumes(lcu) {
  const ids = [...SEL.devs].filter((v) => v.startsWith(lcu));
  if (!ids.length) return dialog("Remove CKD Volumes", "<p>Tick the devices to remove in the LCU Devices table.</p>");
  const r = await dialog("Remove CKD Volumes", `<p>Remove ${ids.length} device(s) of LCU ${lcu}: ${ids.map((i) => i.slice(2)).join(", ")}?</p>
    <p class="note">The volumes' data is deleted. (The ESS of the period removed volumes only by reformatting their disk group; HERC-SE removes single volumes.)</p>`,
  [["Remove"], ["Cancel"]]);
  if (r !== "Remove") return;
  SEL.devs.clear();
  return job("Remove CKD Volumes", (run) => run(`rmckdvol -quiet ${ids.join(" ")}`));
}

// ------------------------------------------------------ open system storage

const MAINFRAME = ["FICON", "ESCON", "S370", "PPRC"];
const fbPool = (grp) => S.pools.find((p) => p.stgtype === "fb" && p.name === `FB cluster ${grp + 1}`);

PAGES.open = () => {
  const h = S.hosts.find((x) => x.id === SEL.host);
  const vg = h && h.volgrp ? S.volgrps.find((g) => g.id === h.volgrp) : null;
  const vols = vg ? S.volumes.filter((v) => vg.vols.includes(v.id)) : [];
  $("#main").innerHTML = title("Open System Storage", `<button class="btn" id="rf">Refresh Data</button>`)
    + `<h2 class="sub">Host Systems</h2><div class="scroll"><table class="t" id="hosts"><thead><tr><th>Nickname</th><th>Host Type</th><th>Attachment</th>
      <th>WWPN</th><th>Hostname/IP Address</th><th>Volumes</th><th>Attached SEs</th></tr></thead><tbody>
      ${S.hosts.map((x) => `<tr data-h="${x.id}" class="${x.id === SEL.host ? "sel" : ""}"><td>${esc(x.name)}</td><td>${esc(x.profile)}</td>
        <td>${{ FICON: "FICON", ESCON: "ESCON", PPRC: "PPRC peer" }[x.hosttype] || "Fibre Channel"}</td><td class="mono">${esc(x.wwpn)}</td>
        <td>${esc(x.host || "")}</td><td>${x.volumes}</td><td>${x.attached}</td></tr>`).join("") || `<tr><td colspan="7">No host systems are defined.</td></tr>`}</tbody></table></div>
    <h2 class="sub">Assigned Volumes${h ? ` - ${esc(h.name)}` : ""}</h2><div class="scroll"><table class="t"><thead><tr><th>Volume</th><th>Vol Type</th><th>Size</th>
      <th>Storage Type</th><th>Location</th><th>LSS</th></tr></thead><tbody>
      ${h && MAINFRAME.includes(h.hosttype) ? `<tr><td colspan="6">An S/390 host reaches every CKD volume of the LCUs (S/390 Storage).</td></tr>`
    : vols.map((v) => `<tr><td>${v.id}</td><td>${esc(v.mtm)}</td><td>${v.gb.toFixed(2)} GB</td><td>RAID Array</td><td>${esc(S.pools.find((p) => p.id === v.pool)?.name || v.pool)}</td><td>${v.id.slice(0, 2)}</td></tr>`).join("")
      || `<tr><td colspan="6">${h ? "No volumes are assigned to this host." : "Select a host system."}</td></tr>`}</tbody></table></div>
    <div class="bar bottom"><button class="btn" id="mh">Modify Host Systems</button><button class="btn" id="key">Attachment Key</button>
      <button class="btn" id="ports">Configure Host Adapter Ports</button><button class="btn" id="fbdg">Configure Fixed Block Disk Groups</button>
      <button class="btn" id="addfb">Add Volumes</button></div>`;
  $("#rf").onclick = async () => { await refresh(); show("open"); };
  $$("#hosts tbody tr[data-h]").forEach((tr) => { tr.onclick = () => { SEL.host = tr.dataset.h; show("open"); }; });
  const guard = (fn) => () => (can(...CONFIG) ? fn() : dialog("ESS Specialist", "<p>Your access level does not allow configuration changes.</p>"));
  $("#mh").onclick = guard(modifyHosts);
  $("#key").onclick = guard(showKey);
  $("#ports").onclick = guard(configurePorts);
  $("#fbdg").onclick = guard(configureFbDiskGroups);
  $("#addfb").onclick = guard(addFbVolumes);
};

async function modifyHosts() {
  let act = null;
  await dialog("Modify Host Systems", `
    <fieldset><legend>Host Attributes</legend>
      <div class="row"><label class="f">Nickname</label><input type="text" name="nm" maxlength="16"></div>
      <div class="row"><label class="f">Host Type</label><select name="pf">${S.profiles.map((p) => `<option>${esc(p)}</option>`).join("")}</select></div>
      <div class="row"><label class="f">World-Wide Port-Name</label><input type="text" name="ww" maxlength="16" size="20" placeholder="Fibre Channel hosts"></div>
      <div class="row"><label class="f">Hostname/IP Address</label><input type="text" name="hn" maxlength="32"></div></fieldset>
    <fieldset><legend>Host Systems List</legend><select name="rm" size="6" style="width:100%">${S.hosts.map((h) => `<option value="${h.id}">${esc(h.name)} (${esc(h.profile)})</option>`).join("")}</select></fieldset>
    <p class="note">S/390 hosts (ESCON, FICON) need no WWPN: the HERC-SE Support Element attaches with the host's attachment key
      (Attachment Key button). A "HERC-SE Remote Mirror" host is another storage console using this one as a PPRC secondary.</p><div class="err"></div>`,
  [["Add", (b) => {
    const nm = $("[name=nm]", b).value.trim(), pf = $("[name=pf]", b).value, ww = $("[name=ww]", b).value.trim();
    if (!nm) { $(".err", b).textContent = "Give the host a nickname."; return false; }
    act = { add: true, nm, pf, ww, hn: $("[name=hn]", b).value.trim() };
    return true;
  }], ["Remove", (b) => {
    const id = $("[name=rm]", b).value;
    if (!id) { $(".err", b).textContent = "Select the host to remove in the list."; return false; }
    act = { rm: id };
    return true;
  }], ["Cancel"]]);
  if (!act) return;
  if (act.rm) return job("Modify Host Systems", (run) => run(`rmhostconnect -quiet ${act.rm}`));
  return job("Modify Host Systems", (run) => run(`mkhostconnect -profile "${act.pf}"${act.ww ? ` -wwname ${act.ww}` : ""}${act.hn ? ` -host ${act.hn}` : ""} "${act.nm}"`));
}

async function showKey() {
  const h = S.hosts.find((x) => x.id === SEL.host);
  if (!h) return dialog("Attachment Key", "<p>Select a host system first.</p>");
  const j = await api(`/api/hosts/${h.id}/key`);
  await dialog(`Attachment Key - ${h.name}`, `<p>Give this key, and this console's address, to the HERC-SE Support Element
    (Storage Systems task) of the CPC that is host ${esc(h.name)}:</p><pre>${esc(location.origin)}\n${esc(j.key)}</pre>`);
}

async function configurePorts() {
  let picks = null;
  await dialog("Configure Host Adapter Ports", `<table class="t"><thead><tr><th>Port</th><th>WWPN</th><th>Topology</th></tr></thead><tbody>
    ${S.ioports.map((p) => `<tr><td>${p.id}</td><td class="mono">${p.wwpn}</td><td><select data-p="${p.id}">${[["ficon", "FICON"], ["scsifcp", "SCSI-FCP"], ["fcal", "FC-AL"]]
    .map(([k, n]) => `<option value="${k}" ${p.topo === n ? "selected" : ""}>${n}</option>`).join("")}</select></td></tr>`).join("")}</tbody></table>`,
  [["Perform Configuration Update", (b) => {
    picks = $$("select[data-p]", b).filter((s) => S.ioports.find((p) => p.id === s.dataset.p).topo !== s.selectedOptions[0].text).map((s) => [s.dataset.p, s.value]);
    return true;
  }], ["Cancel Configuration Update"]]);
  if (!picks || !picks.length) return;
  return job("Configure Host Adapter Ports", async (run) => { for (const [p, t] of picks) await run(`setioport -topology ${t} ${p}`); });
}

async function configureFbDiskGroups() {
  const rows = S.arraysites.map((a) => {
    const u = siteUse(a.id), grp = +a.id.slice(1) % 2 ? 0 : 1;
    const opts = !u.array ? `<option value="">-</option><option value="add">Define as fixed block RAID array</option>`
      : u.kind === "fb" && u.pool && !u.pool.numvols ? `<option value="">-</option><option value="rm">Undefine (no volumes)</option>` : "";
    return `<tr><td>${a.id}</td><td>${siteLoc(a.id)}</td><td>${u.kind === "fb" ? "Fixed block" : u.kind === "ckd" ? "S/390 (" + esc(u.text) + ")" : "-"}</td>
      <td>Cluster ${grp + 1}</td><td>${opts ? `<select data-s="${a.id}">${opts}</select>` : "-"}</td></tr>`;
  }).join("");
  let picks = null;
  await dialog("Configure Fixed Block Disk Groups", `<table class="t"><thead><tr><th>Disk Group</th><th>Location</th><th>Storage Type</th><th>Cluster</th><th>Modification</th></tr></thead>
    <tbody>${rows}</tbody></table>`,
  [["Perform Configuration Update", (b) => { picks = $$("select[data-s]", b).filter((s) => s.value).map((s) => [s.dataset.s, s.value]); return true; }],
    ["Cancel Configuration Update"]]);
  if (!picks || !picks.length) return;
  return job("Configure Fixed Block Disk Groups", async (run) => {
    for (const [site, act] of picks) {
      const grp = +site.slice(1) % 2 ? 0 : 1;
      if (act === "add") {
        const aid = idOf(await run(`mkarray -raidtype 5 -arsite ${site}`), /Array (A\d+)/);
        const rid = idOf(await run(`mkrank -array ${aid} -stgtype fb`), /Rank (R\d+)/);
        let pool = fbPool(grp)?.id;
        if (!pool) { pool = idOf(await run(`mkextpool -rankgrp ${grp} -stgtype fb "FB cluster ${grp + 1}"`), /pool (P\d+)/); await refresh(); }
        await run(`chrank -extpool ${pool} ${rid}`);
      } else {
        const u = siteUse(site);
        await run(`chrank -unassign ${u.rank.id}`);
        await run(`rmrank -quiet ${u.rank.id}`);
        await run(`rmarray -quiet ${u.array.id}`);
        await refresh();
        if (u.pool && !S.pools.find((p) => p.id === u.pool.id)?.numranks) await run(`rmextpool -quiet ${u.pool.id}`);
      }
    }
  });
}

async function addFbVolumes() {
  const open = S.hosts.filter((h) => !MAINFRAME.includes(h.hosttype));
  const pools = [0, 1].map(fbPool).filter(Boolean);
  if (!pools.length) return dialog("Add Volumes", "<p>There are no fixed block disk groups: use Configure Fixed Block Disk Groups first.</p>");
  let v = null;
  await dialog("Add Volumes", `
    <div class="row"><label class="f">Host system</label><select name="h"><option value="">(not assigned)</option>${open.map((h) => `<option value="${h.id}" ${h.id === SEL.host ? "selected" : ""}>${esc(h.name)}</option>`).join("")}</select></div>
    <div class="row"><label class="f">Disk groups</label><select name="p">${pools.map((p) => `<option value="${p.id}">${esc(p.name)} (${p.avail} GB free)</option>`).join("")}</select></div>
    <div class="row"><label class="f">Volume size (GB)</label><input type="number" name="gb" value="8" min="0.1" step="0.1" style="width:80px"></div>
    <div class="row"><label class="f">Number of volumes</label><input type="number" name="n" value="1" min="1" max="64" style="width:80px"></div>
    <p class="note">The volumes are made in LSS 10 (cluster 1) or 11 (cluster 2). HERC-SE attaches fixed block volumes to S/390 partitions as 9336 devices.</p>`,
  [["Perform Configuration Update", (b) => {
    v = { h: $("[name=h]", b).value, p: $("[name=p]", b).value, gb: +$("[name=gb]", b).value, n: +$("[name=n]", b).value || 1 };
    return true;
  }], ["Cancel Configuration Update"]]);
  if (!v || !(v.gb > 0)) return;
  const pool = S.pools.find((p) => p.id === v.p);
  const used = new Set(S.volumes.map((x) => x.id));
  const ids = [];
  for (let lss = 0x10 + pool.rankgrp; ids.length < v.n && lss <= 0x1F; lss += 2) {
    for (let k = 0; k < 256 && ids.length < v.n; k++) { const id = hex2(lss) + hex2(k); if (!used.has(id) && !S.lcus.find((l) => l.id === hex2(lss))) ids.push(id); }
  }
  const host = S.hosts.find((h) => h.id === v.h);
  return job("Add Volumes", async (run) => {
    await run(`mkfbvol -extpool ${pool.id} -cap ${v.gb} -type ess ${ids.join(" ")}`);
    if (host) {
      let vg = host.volgrp;
      if (!vg) {
        vg = idOf(await run(`mkvolgrp -type scsimask "${host.name.slice(0, 16)}"`), /group (V\d+)/);
        await run(`chhostconnect -volgrp ${vg} ${host.id}`);
      }
      await run(`chvolgrp -action add -volume ${ids.join(" ")} ${vg}`);
    }
  });
}

// ------------------------------------------------------------------ users

PAGES.users = () => {
  $("#main").innerHTML = title("Modify Users") + (can(...USERS) ? `<table class="t" id="ul" style="max-width:760px"><thead><tr><th>Name</th><th>Access Level</th><th>State</th><th>Last sign on</th></tr></thead><tbody>
    ${S.users.map((u) => `<tr data-u="${esc(u.name)}"><td>${esc(u.name)}</td><td>${level(u.groups)}</td><td>${esc(u.state)}</td><td>${u.last_login ? new Date(u.last_login * 1000).toLocaleString() : "-"}</td></tr>`).join("")}</tbody></table>
    <fieldset style="max-width:760px"><legend>User Account</legend>
      <div class="row"><label class="f">Name</label><input type="text" name="nm" maxlength="16"></div>
      <div class="row"><label class="f">Password</label><input type="password" name="pw"></div>
      <div class="row"><label class="f">Access Level</label><select name="lv">${LEVELS.map(([n, g]) => `<option value="${g}">${n}</option>`).join("")}</select></div>
      <div class="bar"><button class="btn" id="add">Add</button><button class="btn" id="chg">Modify</button><button class="btn" id="rm">Remove</button></div>
      <p class="note">View: look only. Operation: run copy services. Configuration: configure storage. Administration: everything,
        including users. A new user changes the password at first sign on.</p></fieldset>`
    : `<p>Your access level does not allow user administration.</p>`);
  if (!can(...USERS)) return;
  const f = (n) => $(`[name=${n}]`);
  $$("#ul tbody tr").forEach((tr) => { tr.onclick = () => { $$("#ul tr").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel"); f("nm").value = tr.dataset.u; }; });
  $("#add").onclick = () => job("Modify Users", (run) => run(`mkuser -pw "${f("pw").value}" -group ${f("lv").value} ${f("nm").value.trim()}`));
  $("#chg").onclick = () => job("Modify Users", (run) => run(`chuser ${f("pw").value ? `-pw "${f("pw").value}" ` : ""}-group ${f("lv").value} ${f("nm").value.trim()}`));
  $("#rm").onclick = () => job("Modify Users", (run) => run(`rmuser -quiet ${f("nm").value.trim()}`));
};

PAGES.lic = () => {
  $("#main").innerHTML = title("Licensed Internal Code") + `<table class="t" style="max-width:700px"><tbody>
    <tr><th>Machine</th><td>${esc(S.system.mtm)} ${esc(S.system.serial)}</td></tr>
    <tr><th>Licensed internal code level</th><td>HERC-SE ${esc(S.system.lmc)} (ESS model)</td></tr>
    <tr><th>Cluster 1</th><td>Active</td></tr><tr><th>Cluster 2</th><td>Active</td></tr></tbody></table>
    <h2 class="sub">Licensed functions</h2><table class="t" style="max-width:700px"><tbody>
    ${S.system.licensed.map((l) => `<tr><td>${esc(l)}</td><td>Activated</td></tr>`).join("")}</tbody></table>
    <p class="note">Code updates are not part of HERC-SE: the storage console is updated with HERC-SE itself.</p>`;
};

// ---------------------------------------------------------- copy services

const lssList = () => [...S.lcus.map((l) => ({ id: l.id, kind: "CKD", ss: l.ss })), ...S.lss_fb.map((l) => ({ id: l.id, kind: "FB", ss: l.ss }))].sort((a, b) => a.id.localeCompare(b.id));
function volState(id) {
  const f = (S.flash || []).find((r) => r.source === id || r.target === id);
  const p = (S.pprc || []).find((r) => r.source === id);
  const s = (S.pprc_secondary || []).find((r) => r.id === id);
  if (p) return { cls: /Susp/.test(p.state) ? "susp" : "ppri", text: `PPRC primary (${p.state}) to ${p.target}` };
  if (s) return { cls: "psec", text: `PPRC secondary of ${s.primary} (${s.state})` };
  if (f) return { cls: f.source === id ? "fsrc" : "ftgt", text: `FlashCopy ${f.source === id ? "source" : "target"} (${f.source}:${f.target})` };
  return { cls: "simplex", text: "simplex" };
}

PAGES.copy = () => {
  const tabs = [["volumes", "Volumes"], ["lss", "Logical Subsystems"], ["paths", "Paths"], ["tasks", "Tasks"], ["config", "Configuration"]];
  $("#main").innerHTML = title("ESS Copy Services") + `<div class="cstabs">${tabs.map(([k, n]) => `<button data-t="${k}" class="${CS.tab === k ? "on" : ""}">${n}</button>`).join("")}</div><div id="cs"></div>`;
  $$(".cstabs button").forEach((b) => { b.onclick = () => { CS.tab = b.dataset.t; show("copy"); }; });
  ({ volumes: csVolumes, lss: csLss, paths: csPaths, tasks: csTasks, config: csConfig })[CS.tab]();
};

const ACTIONS = [
  ["flash", "Establish FlashCopy pair"], ["flashnc", "Establish FlashCopy pair (no background copy)"], ["rmflash", "Withdraw FlashCopy pair"],
  ["mmir", "Establish synchronous PPRC copy pair"], ["gcp", "Establish PPRC Extended Distance copy pair"],
  ["pause", "Suspend PPRC copy pair"], ["resume", "Re-establish (resume) PPRC copy pair"], ["rmpprc", "Terminate PPRC copy pair"]];
function actionCommand(act, src, tgt, dev) {
  const pair = `${src}:${tgt}`, rd = `-remotedev ${dev}`;
  return { flash: `mkflash ${pair}`, flashnc: `mkflash -nocp ${pair}`, rmflash: `rmflash -quiet ${pair}`, mmir: `mkpprc ${rd} -type mmir ${pair}`,
    gcp: `mkpprc ${rd} -type gcp ${pair}`, pause: `pausepprc ${rd} ${pair}`, resume: `resumepprc ${rd} -type mmir ${pair}`, rmpprc: `rmpprc ${rd} -quiet ${pair}` }[act];
}

function csVolumes() {
  const lsss = lssList();
  if (!CS.srcLss && lsss.length) CS.srcLss = lsss[0].id;
  const remotes = [...new Set((S.pprc_paths || []).map((p) => p.remotedev))];
  if (CS.tgtDev !== "local" && !remotes.includes(CS.tgtDev)) CS.tgtDev = "local";
  const tgtLsss = CS.tgtDev === "local" ? lsss.map((l) => l.id) : [...new Set(S.pprc_paths.filter((p) => p.remotedev === CS.tgtDev).map((p) => p.tgtlss))];
  if (!tgtLsss.includes(CS.tgtLss)) CS.tgtLss = tgtLsss[0] || null;
  const vlist = (lss, role) => S.volumes.filter((v) => v.id.slice(0, 2) === lss && v.kind !== "alias").map((v) => {
    const st = volState(v.id);
    return `<div data-v="${v.id}" data-r="${role}" class="${CS[role] === v.id ? role : ""}" title="${esc(st.text)}"><span class="vicon ${st.cls}"></span>${v.id} ${esc(v.mtm)} ${esc(v.volser || "")}</div>`;
  }).join("") || "<div>(no volumes)</div>";
  const remoteVols = CS.tgtDev === "local" ? "" : (S.pprc || []).filter((p) => p.remotedev === CS.tgtDev && p.target.slice(0, 2) === CS.tgtLss)
    .map((p) => `<div data-v="${p.target}" data-r="tgt" class="${CS.tgt === p.target ? "tgt" : ""}"><span class="vicon psec"></span>${p.target} (secondary of ${p.source})</div>`).join("");
  $("#cs").innerHTML = `<div class="volpanes">
    <div><b>Source</b><div class="row">Storage server <select disabled><option>${esc(S.system.image_id)}</option></select>
      LSS <select id="slss">${lsss.map((l) => `<option ${l.id === CS.srcLss ? "selected" : ""}>${l.id}</option>`).join("")}</select></div>
      <div class="vlist" id="sl">${CS.srcLss ? vlist(CS.srcLss, "src") : ""}</div></div>
    <div><b>Target</b><div class="row">Storage server <select id="tdev"><option value="local">${esc(S.system.image_id)}</option>${remotes.map((r) => `<option ${r === CS.tgtDev ? "selected" : ""}>${esc(r)}</option>`).join("")}</select>
      LSS <select id="tlss">${tgtLsss.map((l) => `<option ${l === CS.tgtLss ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="vlist" id="tl">${CS.tgtDev === "local" ? (CS.tgtLss ? vlist(CS.tgtLss, "tgt") : "") : remoteVols
        + `<div style="cursor:default">Volume number on ${esc(CS.tgtDev)}: <input type="text" id="tnum" size="3" maxlength="2" value="${CS.tgt && CS.tgt.slice(0, 2) === CS.tgtLss ? CS.tgt.slice(2) : ""}"></div>`}</div></div></div>
    <div class="legend" style="margin:6px 0"><span class="vicon simplex"></span>simplex<span class="vicon fsrc"></span>FlashCopy source<span class="vicon ftgt"></span>FlashCopy target
      <span class="vicon ppri"></span>PPRC primary<span class="vicon psec"></span>PPRC secondary<span class="vicon susp"></span>suspended</div>
    <p class="note">Click a source volume (left) and a target volume (right), then choose the task. "Do It" runs it now; "Save" keeps it as a
      task for the Tasks panel and the Copy Services CLI (rsExecuteTask.sh).</p>
    <div class="bar"><button class="btn" id="go">Select Task Type...</button><span>Source: <b>${CS.src || "-"}</b> &nbsp; Target: <b>${CS.tgt || "-"}</b>${CS.tgtDev !== "local" ? ` on ${esc(CS.tgtDev)}` : ""}</span></div>`;
  $("#slss").onchange = (e) => { CS.srcLss = e.target.value; CS.src = null; show("copy"); };
  $("#tdev").onchange = (e) => { CS.tgtDev = e.target.value; CS.tgt = null; CS.tgtLss = null; show("copy"); };
  $("#tlss").onchange = (e) => { CS.tgtLss = e.target.value; CS.tgt = null; show("copy"); };
  $$(".vlist div[data-v]").forEach((d) => { d.onclick = () => { CS[d.dataset.r] = d.dataset.v; show("copy"); }; });
  if ($("#tnum")) $("#tnum").onchange = (e) => { const n = e.target.value.trim().toUpperCase(); CS.tgt = /^[0-9A-F]{2}$/.test(n) ? CS.tgtLss + n : null; show("copy"); };
  $("#go").onclick = taskType;
}

async function taskType() {
  if (!can(...COPY, ...CONFIG)) return dialog("ESS Copy Services", "<p>Your access level does not allow copy services.</p>");
  if (!CS.src || !CS.tgt) return dialog("ESS Copy Services", "<p>Select a source volume and a target volume first.</p>");
  const remote = CS.tgtDev !== "local";
  const acts = ACTIONS.filter(([k]) => (remote ? !k.includes("flash") : k.includes("flash")));
  let v = null;
  const r = await dialog("Select Task Type", `<p>Source <b>${CS.src}</b> &nbsp; Target <b>${CS.tgt}</b>${remote ? ` on ${esc(CS.tgtDev)}` : ""}</p>
    ${acts.map(([k, n], i) => `<div class="row"><label><input type="radio" name="a" value="${k}" ${i ? "" : "checked"}> ${n}</label></div>`).join("")}
    <fieldset><legend>Save as a task</legend><div class="row"><label class="f">Task name</label><input type="text" name="tn" maxlength="16"></div>
      <div class="row"><label class="f">Description</label><input type="text" name="td" maxlength="64" size="40"></div></fieldset><div class="err"></div>`,
  [["Do It", (b) => { v = { a: $("[name=a]:checked", b).value }; return true; }],
    ["Save", (b) => {
      const tn = $("[name=tn]", b).value.trim();
      if (!tn) { $(".err", b).textContent = "Give the task a name."; return false; }
      v = { a: $("[name=a]:checked", b).value, save: tn, desc: $("[name=td]", b).value };
      return true;
    }], ["Cancel"]]);
  if (!v) return;
  const cmd = actionCommand(v.a, CS.src, CS.tgt, remote ? CS.tgtDev : "");
  if (v.save) return saveTask(v.save, v.desc, [cmd]);
  return job("ESS Copy Services", (run) => run(cmd));
}

async function saveTask(name, desc, commands, group) {
  try {
    await api(`/api/cs/tasks/${encodeURIComponent(name)}`, { method: "PUT", body: group ? { desc, group } : { desc, commands } });
    await refresh();
    show("copy");
    await dialog("ESS Copy Services", `<p class="ok">Task ${esc(name)} was saved.</p><pre>${esc((commands || group).join("\n").split("\n").map(masked).join("\n"))}</pre>`);
  } catch (e) { await dialog("ESS Copy Services", `<p class="err">${esc(e.message)}</p>`); }
}

function csLss() {
  $("#cs").innerHTML = `<table class="t"><thead><tr><th>LSS</th><th>Type</th><th>SSID</th><th>Volumes</th><th>FlashCopy pairs</th><th>PPRC pairs</th><th>Paths</th></tr></thead><tbody>
    ${lssList().map((l) => `<tr><td>${l.id}</td><td>${l.kind}</td><td>${l.ss}</td><td>${S.volumes.filter((v) => v.id.slice(0, 2) === l.id && v.kind !== "alias").length}</td>
      <td>${(S.flash || []).filter((f) => f.source.slice(0, 2) === l.id).length}</td><td>${(S.pprc || []).filter((f) => f.source.slice(0, 2) === l.id).length}</td>
      <td>${(S.pprc_paths || []).filter((p) => p.srclss === l.id).map((p) => `${p.tgtlss} on ${esc(p.remotedev)}`).join(", ") || "-"}</td></tr>`).join("")}</tbody></table>`;
}

function csPaths() {
  const paths = S.pprc_paths || [];
  $("#cs").innerHTML = `<table class="t" id="pt"><thead><tr><th></th><th>Source LSS</th><th>Target storage server</th><th>Target LSS</th><th>Address</th><th>Ports</th></tr></thead><tbody>
    ${paths.map((p, i) => `<tr><td><input type="radio" name="p" value="${i}"></td><td>${p.srclss}</td><td>${esc(p.remotedev)}</td><td>${p.tgtlss}</td><td>${esc(p.url)}</td><td>${esc((p.ports || []).join(" "))}</td></tr>`).join("")
    || `<tr><td colspan="6">No paths are established.</td></tr>`}</tbody></table>
    <div class="bar"><button class="btn" id="est">Establish Paths...</button><button class="btn" id="rmp">Remove Path</button></div>`;
  $("#est").onclick = establishPath;
  $("#rmp").onclick = async () => {
    const i = $("input[name=p]:checked");
    if (!i) return dialog("Paths", "<p>Select a path.</p>");
    const p = paths[+i.value];
    return job("Remove Path", (run) => run(`rmpprcpath -remotedev ${p.remotedev} -quiet ${p.srclss}:${p.tgtlss}`));
  };
}

async function establishPath() {
  if (!can(...COPY, ...CONFIG)) return dialog("ESS Copy Services", "<p>Your access level does not allow copy services.</p>");
  let v = null;
  await dialog("Establish Paths", `
    <div class="row"><label class="f">Source LSS</label><select name="s">${lssList().map((l) => `<option>${l.id}</option>`).join("")}</select></div>
    <div class="row"><label class="f">Target storage console</label><input type="text" name="u" size="34" placeholder="http://host:9970"></div>
    <div class="row"><label class="f">Target storage image</label><input type="text" name="d" size="24" placeholder="IBM.2105-FCxxxxx"></div>
    <div class="row"><label class="f">Target WWNN (optional)</label><input type="text" name="w" size="20"></div>
    <div class="row"><label class="f">Target LSS</label><input type="text" name="t" size="3" maxlength="2"></div>
    <div class="row"><label class="f">Attachment key</label><input type="password" name="k" size="34"></div>
    <p class="note">The key is the attachment key of a "HERC-SE Remote Mirror" host system defined on the target storage console.</p>
    <fieldset><legend>Save as a task (optional)</legend><div class="row"><label class="f">Task name</label><input type="text" name="tn" maxlength="16"></div></fieldset><div class="err"></div>`,
  [["Do It", (b) => { v = read(b); return !!v; }], ["Save", (b) => { v = read(b); if (v && !v.tn) { $(".err", b).textContent = "Give the task a name."; return false; } if (v) v.save = true; return !!v; }], ["Cancel"]]);
  function read(b) {
    const g = (n) => $(`[name=${n}]`, b).value.trim();
    if (!g("u") || !g("d") || !/^[0-9A-Fa-f]{2}$/.test(g("t")) || !g("k")) { $(".err", b).textContent = "Give the target console, image, LSS and key."; return null; }
    return { s: g("s"), u: g("u"), d: g("d"), w: g("w"), t: g("t").toUpperCase(), k: g("k"), tn: g("tn") };
  }
  if (!v) return;
  const cmd = `mkpprcpath -remotedev ${v.d} ${v.w ? `-remotewwnn ${v.w} ` : ""}-srclss ${v.s} -tgtlss ${v.t} -remoteurl ${v.u} -remotekey ${v.k} I0000:I0000`;
  if (v.save) return saveTask(v.tn, `Establish path ${v.s}:${v.t}`, [cmd]);
  return job("Establish Paths", (run) => run(cmd));
}

function csTasks() {
  $("#cs").innerHTML = `<table class="t" id="tt"><thead><tr><th></th><th>Task name</th><th>Description</th><th>Contents</th><th>Last run</th></tr></thead><tbody>
    ${TASKS.map((t) => `<tr><td><input type="checkbox" value="${esc(t.name)}"></td><td>${esc(t.name)}</td><td>${esc(t.desc)}</td>
      <td class="mono">${t.group ? `Group: ${esc(t.group.join(", "))}` : esc(t.commands.join("; "))}</td>
      <td>${t.last_run ? `${new Date(t.last_run * 1000).toLocaleString()} (${t.last_rc ? "failed" : "completed"})` : "-"}</td></tr>`).join("")
    || `<tr><td colspan="5">No tasks are saved. Save tasks in the Volumes and Paths panels.</td></tr>`}</tbody></table>
    <div class="bar"><button class="btn" id="run">Run</button><button class="btn" id="grp">Group</button><button class="btn" id="rmt">Remove</button></div>
    <p class="note">From a host: <span class="mono">rsExecuteTask.sh -u user -p password -s ${esc(location.host)} <i>taskname</i></span></p>`;
  const picked = () => $$("#tt input:checked").map((i) => i.value);
  $("#run").onclick = async () => {
    const names = picked();
    if (!names.length) return dialog("Tasks", "<p>Select the tasks to run.</p>");
    const out = [];
    for (const n of names) {
      try {
        const j = await api(`/api/cs/tasks/${encodeURIComponent(n)}/run`, { body: {} });
        out.push(`Task ${n} ${j.ok ? "completed successfully" : "failed"}`, ...j.results.map((r) => `dscli> ${r.command}\n${clean(r.output)}`));
        if (!j.ok) break;
      } catch (e) { out.push(`Task ${n}: ${e.message}`); break; }
    }
    await refresh();
    show("copy");
    await dialog("Tasks", `<pre>${esc(out.join("\n"))}</pre>`);
  };
  $("#grp").onclick = async () => {
    const names = picked();
    if (names.length < 2) return dialog("Tasks", "<p>Select two or more tasks to group.</p>");
    let tn = null;
    await dialog("Group Tasks", `<div class="row"><label class="f">Group task name</label><input type="text" name="tn" maxlength="16"></div>`,
      [["Save", (b) => { tn = $("[name=tn]", b).value.trim(); return !!tn; }], ["Cancel"]]);
    if (tn) await saveTask(tn, `Group of ${names.join(", ")}`, null, names);
  };
  $("#rmt").onclick = async () => {
    for (const n of picked()) await api(`/api/cs/tasks/${encodeURIComponent(n)}`, { method: "DELETE" }).catch((e) => dialog("Tasks", `<p class="err">${esc(e.message)}</p>`));
    await refresh();
    show("copy");
  };
}

function csConfig() {
  $("#cs").innerHTML = `<table class="t" style="max-width:700px"><tbody>
    <tr><th>Primary Copy Services server</th><td>${esc(location.host)} (this storage console)</td></tr>
    <tr><th>Backup Copy Services server</th><td>none</td></tr>
    <tr><th>Storage servers</th><td>${esc(S.system.image_id)}${[...new Set((S.pprc_paths || []).map((p) => p.remotedev))].map((r) => `, ${esc(r)}`).join("")}</td></tr>
    <tr><th>CLI password protection</th><td>Enabled: the CLI commands sign on with -u and -p as a user of this console</td></tr>
    <tr><th>FlashCopy relationships</th><td>${(S.flash || []).length}</td></tr><tr><th>PPRC pairs</th><td>${(S.pprc || []).length} primary, ${(S.pprc_secondary || []).length} secondary</td></tr>
    </tbody></table>`;
}

start().catch((e) => { $("#main").textContent = e.message; });
