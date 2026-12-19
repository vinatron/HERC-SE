/* DS8884 Storage Management GUI (HERC-SE).
   Every change is made with DSCLI commands (POST /api/dscli): each task
   dialog shows the commands it ran and their output ("View more details").
   The configuration is read from /api/state and refreshed when the console
   says it changed (/api/events). */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let S = null;            // /api/state
let INFO = null;         // /api/info
let PAGE = "system";
let PERF = "iops";
let refreshTimer = null;

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || (opts.body ? "POST" : "GET"), credentials: "same-origin",
    headers: opts.body ? { "Content-Type": "application/json" } : {}, body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let j = {};
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (r.status === 401 && !opts.anon) { showLogon("Your session ended. Log on again."); throw new Error("Not logged on"); }
  if (!r.ok) throw Object.assign(new Error(j.error || `HTTP ${r.status}`), { data: j, status: r.status });
  return j;
}
const dscli = (command) => api("/api/dscli", { body: { command, confirmed: true } });
const can = (...groups) => S && S.me.groups.some((g) => groups.includes(g));
const ADMIN = ["admin"], PHYS = ["admin", "op_storage"], LOGIC = ["admin", "op_storage", "op_volume"], USERS = ["admin", "secadmin"];
const gib = (v) => (v >= 1024 ? `${(v / 1024).toFixed(2)} TiB` : `${v.toFixed(1)} GiB`);
const when = (t) => (t ? new Date(t * 1000).toLocaleString() : "-");

// ------------------------------------------------------------------ logon

async function start() {
  INFO = await api("/api/info", { anon: true });
  document.title = `${INFO.name} - ${INFO.label || "DS8884"} Storage Management`;
  if (INFO.session && !INFO.session.must_change) return enterShell();
  showLogon();
}

function showLogon(message = "", stage = "logon", ctx = {}) {
  $("#shell").classList.add("hidden");
  const L = $("#logon");
  L.classList.remove("hidden");
  const change = stage === "change";
  L.innerHTML = `<div class="logon-card">
    <h1>${esc(INFO.label || "DS8884")}</h1><h2>Storage Management<span>(${esc(INFO.name)})</span></h2>
    <form autocomplete="off">
      ${change ? `<div style="font-size:12px;color:#fd8">Your password has expired. Choose a new password.</div>
        <label>New password:</label><input type="password" name="new" autofocus>
        <label>Confirm new password:</label><input type="password" name="confirm">
        ${ctx.needs_setup_key ? `<label>Setup key (shown where the storage console was started):</label><input type="text" name="key">` : ""}`
      : `<label>User name:</label><input type="text" name="user" autofocus>
        <label>Password:</label><input type="password" name="password">`}
      <div><button class="go" type="submit">${change ? "Change password" : "Log in"} <b>&#x2192;</b></button></div>
      <div class="err">${esc(message)}</div>
    </form>
    <div class="msg">${esc(INFO.login_message || "")}</div>
    <div class="frame">${DRAW.frame()}</div></div>`;
  const f = $("form", L);
  f.onsubmit = async (e) => {
    e.preventDefault();
    const err = $(".err", L);
    err.textContent = "";
    try {
      if (!change) {
        const j = await api("/api/login", { body: { user: f.user.value.trim(), password: f.password.value }, anon: true });
        if (j.must_change) return showLogon("", "change", { old: f.password.value, needs_setup_key: j.needs_setup_key });
        return enterShell();
      }
      if (f.new.value !== f.confirm.value) { err.textContent = "The passwords do not match."; return; }
      await api("/api/password", { body: { old: ctx.old, new: f.new.value, setup_key: f.key ? f.key.value : "" }, anon: true });
      enterShell();
    } catch (x) { err.textContent = x.message; }
  };
}

async function logout() {
  await api("/api/logout", { body: {}, anon: true }).catch(() => {});
  INFO = await api("/api/info", { anon: true });
  showLogon("You are logged off.");
}

// ------------------------------------------------------------------ shell

async function enterShell() {
  $("#logon").classList.add("hidden");
  $("#shell").classList.remove("hidden");
  await refresh();
  buildChrome();
  listen();
  if (!S.system.setup_done && can("admin")) setupWizard();
  else show(PAGE);
}

async function refresh() {
  S = await api("/api/state");
  return S;
}

function listen() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/events`);
  ws.onmessage = () => {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(async () => { await refresh(); show(PAGE, true); }, 400);
  };
  ws.onclose = () => setTimeout(() => { if (!$("#shell").classList.contains("hidden")) listen(); }, 3000);
  setInterval(async () => { if (PAGE === "system" || PAGE === "performance") { await refresh(); show(PAGE, true); } }, 10000);
}

const MENU = [
  ["monitoring", "Monitoring", [["system", "System"], ["events", "Events"], ["performance", "Performance"]]],
  ["pools", "Pools", [["arrays", "Arrays by Pool"], ["volbypool", "Volumes by Pool"]]],
  ["volumes", "Volumes", [["volumes", "Volumes"], ["vollss", "Volumes by LSS"], ["volbyhost", "Volumes by Host"]]],
  ["hosts", "Hosts", [["hosts", "Hosts"], ["volgrps", "Volume Groups"]]],
  ["copy", "Copy Services", [["flashcopy", "FlashCopy"], ["mirror", "Remote Mirror"]]],
  ["access", "Access", [["users", "Users"], ["roles", "Roles"]]],
  ["settings", "Settings", [["fcports", "Network"], ["sysset", "System"], ["devservers", "Device Servers"], ["prefs", "GUI Preferences"]]],
];
const TITLES = Object.fromEntries(MENU.flatMap(([, t, o]) => o.map(([k, n]) => [k, [t, n]])));

function buildChrome() {
  const me = S.me;
  const role = S.roles.find((r) => r.id === me.groups[0])?.name || me.groups[0];
  $("#titlebar").innerHTML = `<span class="home" title="System">${DRAW.icons.home}<span>${esc(S.system.name)}</span></span>
    <span class="crumb"></span><span class="center">${esc(S.system.image_id)} &middot; ${esc(S.system.label)} (${esc(S.system.mtm)})</span>
    <span class="user">${esc(me.user)} (${esc(role)}) &#x25BE;</span><span class="help" title="Help">?</span>`;
  $("#titlebar .home").onclick = () => show("system");
  $("#titlebar .user").onclick = (e) => popMenu(e, [["Modify password", modifyPassword], ["Log out", logout]]);
  $("#titlebar .help").onclick = (e) => popMenu(e, [["About", about], ["DSCLI commands (help -l)", () => openDscli("help -l")]]);
  const m = $("#menu");
  m.innerHTML = MENU.map(([k, t]) => `<div class="mi" data-k="${k}" title="${t}">${DRAW.icons[k]}</div>`).join("") + `<div class="spacer"></div>`;
  m.querySelectorAll(".mi").forEach((el) => {
    el.onmouseenter = () => flyout(el);
    el.onclick = () => flyout(el);
  });
  $("#pods").innerHTML = `<div class="pod" id="pod-cap"><div class="fill"></div><span></span></div>
    <div class="pod blue" id="pod-perf"><div class="fill"></div><span></span></div>
    <div class="pod" id="pod-health"><div class="fill" style="width:100%"></div><span></span></div>
    <div id="dsclibtn" title="DSCLI">${DRAW.icons.dscli}</div>`;
  $("#dsclibtn").onclick = () => openDscli();
  $("#pod-cap").onclick = () => show("volbypool");
  $("#pod-perf").onclick = () => show("performance");
  $("#pod-health").onclick = () => show("events");
}

function flyout(el) {
  closeFlyouts();
  const [k, title, opts] = MENU.find((x) => x[0] === el.dataset.k);
  el.classList.add("open");
  const f = document.createElement("div");
  f.className = "flyout";
  f.style.top = `${el.offsetTop}px`;
  f.innerHTML = `<div class="t">${title}</div>` + opts.map(([p, n]) => `<div class="o" data-p="${p}">${n}</div>`).join("");
  f.querySelectorAll(".o").forEach((o) => (o.onclick = () => { closeFlyouts(); show(o.dataset.p); }));
  $("#menu").appendChild(f);
  f.onmouseleave = closeFlyouts;
  el.onmouseleave = (e) => { if (!f.contains(e.relatedTarget)) setTimeout(() => { if (!f.matches(":hover") && !el.matches(":hover")) closeFlyouts(); }, 250); };
}
function closeFlyouts() {
  document.querySelectorAll(".flyout").forEach((f) => f.remove());
  document.querySelectorAll("#menu .mi.open").forEach((m) => m.classList.remove("open"));
}

function pods() {
  const sm = S.summary;
  const pct = sm.pool_gib ? (100 * sm.used_gib) / sm.pool_gib : 0;
  $("#pod-cap .fill").style.width = `${pct}%`;
  $("#pod-cap span").textContent = `${gib(sm.used_gib)} allocated / ${gib(sm.pool_gib)}`;
  const p = S.performance.at(-1) || { iops: 0, mbps: 0 };
  $("#pod-perf .fill").style.width = `${Math.min(100, p.iops / 50)}%`;
  $("#pod-perf span").textContent = `${p.iops.toFixed(0)} IOPS  ${p.mbps.toFixed(2)} MB/s`;
  const down = S.servers.filter((s) => !s.running).length;
  const warns = S.events.filter((e) => e.severity !== "info" && Date.now() / 1000 - e.time < 86400).length;
  const h = $("#pod-health");
  h.className = `pod${down ? " err" : warns ? " warn" : ""}`;
  $("#pod-health span").textContent = down ? `${down} device server${down > 1 ? "s" : ""} down` : warns ? `Online, ${warns} alert${warns > 1 ? "s" : ""}` : "Online";
}

function show(page, keep) {
  PAGE = page;
  const [area, name] = TITLES[page] || ["", "System"];
  $("#titlebar .crumb").innerHTML = page === "system" ? "" : `&#x203A; ${esc(area)} &#x203A; <b>${esc(name)}</b>`;
  const work = $("#work");
  const scroll = keep ? work.scrollTop : 0;
  const sel = keep ? currentSelection() : null;
  work.innerHTML = "";
  const div = document.createElement("div");
  div.className = "page";
  work.appendChild(div);
  (PAGES[page] || PAGES.system)(div);
  if (sel) restoreSelection(sel);
  work.scrollTop = scroll;
  pods();
}

// ------------------------------------------------------------------ helpers

function popMenu(ev, items) {
  document.querySelectorAll(".menu-pop").forEach((m) => m.remove());
  ev.stopPropagation();
  ev.preventDefault();
  const m = document.createElement("div");
  m.className = "menu-pop";
  for (const it of items) {
    if (it === "-") { m.appendChild(document.createElement("hr")); continue; }
    const [label, fn, enabled = true] = it;
    const d = document.createElement("div");
    d.textContent = label;
    if (!enabled) d.className = "dis";
    else d.onclick = () => { m.remove(); fn(); };
    m.appendChild(d);
  }
  document.body.appendChild(m);
  const x = Math.min(ev.clientX, innerWidth - 200), y = Math.min(ev.clientY + 4, innerHeight - m.offsetHeight - 8);
  m.style.left = `${x}px`;
  m.style.top = `${y}px`;
  setTimeout(() => document.addEventListener("click", () => m.remove(), { once: true }), 0);
}

function dialog(title, body, buttons, opts = {}) {
  const v = document.createElement("div");
  v.className = "veil";
  v.innerHTML = `<div class="dlg ${opts.cls || ""}"><div class="hd"><span>${esc(title)}</span><span class="x">&#x2715;</span></div>
    <div class="bd">${body}<div class="err"></div></div><div class="ft"></div></div>`;
  const close = () => v.remove();
  $(".x", v).onclick = close;
  for (const [label, fn, sec] of buttons) {
    const b = document.createElement("button");
    b.className = `btn${sec ? " sec" : ""}`;
    b.textContent = label;
    b.onclick = async () => {
      if (!fn) return close();
      $(".err", v).textContent = "";
      try {
        const r = await fn(v);
        if (r !== false) close();
      } catch (x) { $(".err", v).textContent = x.message; }
    };
    $(".ft", v).appendChild(b);
  }
  document.body.appendChild(v);
  const first = v.querySelector("input,select,textarea");
  if (first) first.focus();
  return v;
}
const val = (v, name) => { const e = v.querySelector(`[name="${name}"]`); return e ? (e.type === "checkbox" ? e.checked : e.value.trim()) : ""; };

// A task: runs DSCLI commands one after the other, with a progress bar and
// the commands and their output under "View more details".
function runTask(title, commands, after) {
  return new Promise((resolve) => {
    let result;     // after(ok) runs when the finished task's dialog is closed
    const v = dialog(title, `<div>Running task: <b>${esc(title)}</b></div><div class="progress"><i style="width:0"></i></div>
      <div class="status">Starting...</div><div style="margin-top:8px"><a class="more">View more details</a></div><pre class="hidden"></pre>`,
      [["Close", () => { if (after && result !== undefined) setTimeout(() => after(result)); }]], { cls: "task" });
    const pre = $("pre", v);
    $(".more", v).onclick = () => pre.classList.toggle("hidden");
    (async () => {
      let ok = true;
      for (let i = 0; i < commands.length; i++) {
        const c = commands[i];
        $(".status", v).textContent = `Running command ${i + 1} of ${commands.length}`;
        pre.textContent += `dscli> ${c.replace(/(-(?:pw|remotekey))\s+("[^"]*"|\S+)/gi, "$1 ********")}\n`;
        let r;
        try { r = await dscli(c); } catch (x) { r = { output: x.message, rc: 6 }; }
        pre.textContent += (r.output || "").split("\n").filter((l) => !l.startsWith("Date/Time:")).join("\n") + "\n";
        $(".progress i", v).style.width = `${(100 * (i + 1)) / commands.length}%`;
        if (r.rc) { ok = false; break; }
      }
      $(".status", v).innerHTML = ok ? `<span class="ok">&#x2714; The task completed.</span>`
        : `<span class="bad">&#x2716; The task failed. The commands before the failed one were completed.</span>`;
      if (!ok) pre.classList.remove("hidden");
      await refresh();
      show(PAGE, true);
      result = ok;
      resolve(ok);
    })();
  });
}

// A table with sorting, a filter, selection and a context menu.
function grid(container, { cols, rows, key, actions, toolbar = [], filter = true, multi = true, groupBy, empty = "No items" }) {
  const wrap = document.createElement("div");
  wrap.className = "gridwrap";
  container.appendChild(wrap);
  let sortCol = null, sortDir = 1, text = "";
  const selected = new Set();
  wrap._selected = selected;
  wrap._key = key;
  const tb = document.createElement("div");
  tb.className = "toolbar";
  wrap.appendChild(tb);
  for (const [label, fn, enabled] of toolbar) {
    const b = document.createElement("span");
    b.className = "tb";
    b.innerHTML = label;
    if (enabled === false) b.setAttribute("disabled", "");
    else b.onclick = (e) => fn(e, rowsSelected());
    tb.appendChild(b);
  }
  if (actions) {
    const b = document.createElement("span");
    b.className = "tb";
    b.innerHTML = "&#x2630; Actions";
    b.onclick = (e) => popMenu(e, actions(rowsSelected()));
    tb.appendChild(b);
  }
  if (filter) {
    const f = document.createElement("input");
    f.className = "filter";
    f.placeholder = "Filter";
    f.oninput = () => { text = f.value.toLowerCase(); draw(); };
    tb.appendChild(f);
  }
  const count = document.createElement("span");
  count.className = "count";
  tb.appendChild(count);
  const table = document.createElement("table");
  table.className = "grid";
  wrap.appendChild(table);
  const rowsSelected = () => rows.filter((r) => selected.has(key(r)));
  function draw() {
    let list = rows.filter((r) => !text || cols.some((c) => String(c.text ? c.text(r) : r[c.k] ?? "").toLowerCase().includes(text)));
    if (sortCol) {
      const c = sortCol;
      const v = (r) => (c.sort ? c.sort(r) : c.text ? c.text(r) : r[c.k]);
      list = [...list].sort((a, b) => (v(a) > v(b) ? 1 : v(a) < v(b) ? -1 : 0) * sortDir);
    }
    count.textContent = `Showing ${list.length} item${list.length === 1 ? "" : "s"}${selected.size ? ` | Selected ${selected.size}` : ""}`;
    let html = `<thead><tr>${cols.map((c, i) => `<th data-i="${i}">${esc(c.h)}${sortCol === c ? (sortDir > 0 ? " &#x25B2;" : " &#x25BC;") : ""}</th>`).join("")}</tr></thead><tbody>`;
    let lastGroup = null;
    for (const r of list) {
      if (groupBy) {
        const g = groupBy(r);
        if (g !== lastGroup) { html += `<tr class="group"><td colspan="${cols.length}">${g}</td></tr>`; lastGroup = g; }
      }
      html += `<tr data-k="${esc(key(r))}" class="${selected.has(key(r)) ? "sel" : ""}">${cols.map((c) => `<td class="${c.num ? "num" : ""}">${c.html ? c.html(r) : esc(c.text ? c.text(r) : r[c.k] ?? "-")}</td>`).join("")}</tr>`;
    }
    if (!list.length) html += `<tr><td colspan="${cols.length}" class="muted">${esc(empty)}</td></tr>`;
    table.innerHTML = html + "</tbody>";
    table.querySelectorAll("th").forEach((th) => (th.onclick = () => {
      const c = cols[th.dataset.i];
      sortDir = sortCol === c ? -sortDir : 1;
      sortCol = c;
      draw();
    }));
    table.querySelectorAll("tbody tr[data-k]").forEach((tr) => {
      tr.onclick = (e) => {
        const k = tr.dataset.k;
        if (!(multi && (e.ctrlKey || e.metaKey || e.shiftKey))) selected.clear();
        selected.has(k) && (e.ctrlKey || e.metaKey) ? selected.delete(k) : selected.add(k);
        draw();
      };
      tr.oncontextmenu = (e) => {
        if (!selected.has(tr.dataset.k)) { selected.clear(); selected.add(tr.dataset.k); draw(); }
        if (actions) popMenu(e, actions(rowsSelected()));
      };
    });
  }
  wrap._draw = draw;
  draw();
  return wrap;
}
function currentSelection() {
  return [...document.querySelectorAll(".gridwrap")].map((w) => [...w._selected]);
}
function restoreSelection(sel) {
  document.querySelectorAll(".gridwrap").forEach((w, i) => { (sel[i] || []).forEach((k) => w._selected.add(k)); w._draw(); });
}

function propsDialog(title, pairs, extra = "") {
  dialog(title, `<dl class="props">${pairs.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v === undefined ? "-" : typeof v === "string" && v.startsWith("<") ? v : esc(v)}</dd>`).join("")}</dl>${extra}`,
    [["Close", null]]);
}

// ------------------------------------------------------------------ pages

const PAGES = {};

PAGES.system = (p) => {
  const sm = S.summary;
  const perf = S.performance;
  const last = perf.at(-1) || { iops: 0, mbps: 0, conns: 0 };
  const nodes = S.servers;
  p.innerHTML = `<div class="sysgrid"><div>
      <div class="perfbox"><div style="display:flex;justify-content:space-between"><b>Performance</b><span class="muted">last hour, every 10 seconds</span></div>
        <div class="tabs">
          <div class="tab ${PERF === "iops" ? "on" : ""}" data-m="iops"><small>I/O operations</small><b>${last.iops.toFixed(0)} IOPS</b></div>
          <div class="tab ${PERF === "mbps" ? "on" : ""}" data-m="mbps"><small>Bandwidth</small><b>${last.mbps.toFixed(2)} MB/s</b></div>
          <div class="tab ${PERF === "conns" ? "on" : ""}" data-m="conns"><small>Host connections</small><b>${last.conns} open</b></div>
        </div>${chart(perf, PERF, 640, 230)}</div>
      <div style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-top:12px">
        ${tile("Raw capacity", gib(sm.raw_gib))}${tile("Pool capacity", gib(sm.pool_gib))}${tile("Allocated", gib(sm.used_gib))}
        ${tile("Volumes", sm.volumes)}${tile("Extent pools", sm.pools)}${tile("Host connections", sm.hosts)}
        ${tile("Unassigned array sites", S.arraysites.filter((a) => !a.array).length)}${tile("LCUs / LSSs", `${S.lcus.length} / ${S.lss_fb.length}`)}
      </div></div>
    <div><div class="health"><h4>System Health Overview</h4>
      <div class="muted" style="font-size:11px">${esc(S.system.image_id)}<br>Release 8.5 &middot; bundle ${esc(S.system.bundle)}<br>MTM ${esc(S.system.mtm)}</div>
      ${hrow("Processor nodes", "2 online", "")}
      ${hrow("Storage enclosures", "4 online", "")}
      ${hrow("I/O enclosures", "2 online", "")}
      ${hrow("Management console", "Online", "")}
      ${hrow("LCU device servers", `${nodes.filter((s) => s.running).length} of ${nodes.length} running`, nodes.some((s) => !s.running) ? "e" : "")}
      ${hrow("Attached hosts", `${S.hosts.filter((h) => h.attached).length} of ${S.hosts.length}`, "")}
      </div><div style="text-align:center;margin-top:10px" class="framebox">${DRAW.frame({ busy: last.iops > 0 })}</div></div></div>`;
  p.querySelectorAll(".tab").forEach((t) => (t.onclick = () => { PERF = t.dataset.m; show("system", true); }));
  const tips = {
    encl1: ["Storage enclosure 1", "Array sites S1, S2", "24 drives, 1.2 TB, 10K rpm"],
    encl2: ["Storage enclosure 2", "Array sites S3, S4", "24 drives, 1.2 TB, 10K rpm"],
    encl3: ["Storage enclosure 3", "Array sites S5, S6", "24 drives, 1.2 TB, 10K rpm"],
    encl4: ["Storage enclosure 4", "Array sites S7, S8", "24 drives, 1.2 TB, 10K rpm"],
    hmc: ["Management console", "This storage console", `DSCLI ${S.system.dscli}`],
    node0: ["Processor node 0", "Rank group 0 (even LSSs)", "6-core, online"],
    node1: ["Processor node 1", "Rank group 1 (odd LSSs)", "6-core, online"],
    io1: ["I/O enclosure 1", "Host adapters: I0000-I0003, I0030-I0033", ""],
    io2: ["I/O enclosure 2", "Host adapters: I0100-I0103, I0130-I0133", ""],
    power: ["DC-UPS", "Two units", "Online"],
  };
  frameTips(p.querySelector(".framebox"), tips);
};
const tile = (k, v) => `<div style="border:1px solid #ddd;border-radius:3px;padding:6px 10px"><div class="muted" style="font-size:11px">${esc(k)}</div><div style="font-size:16px">${esc(v)}</div></div>`;
const hrow = (k, v, c) => `<div class="row ${c}"><div>${esc(k)}<small>${esc(v)}</small></div></div>`;

function frameTips(box, tips) {
  let tip = null;
  box.querySelectorAll(".fpart").forEach((g) => {
    g.style.cursor = "default";
    g.onmousemove = (e) => {
      const t = tips[g.dataset.part];
      if (!t) return;
      if (!tip) { tip = document.createElement("div"); tip.className = "frametip"; document.body.appendChild(tip); }
      tip.innerHTML = `<b>${esc(t[0])}</b>${t.slice(1).filter(Boolean).map(esc).join("<br>")}<br><span class="ok">&#x2714; Online</span>`;
      tip.style.left = `${e.clientX - 230}px`;
      tip.style.top = `${e.clientY - 10}px`;
    };
    g.onmouseleave = () => { if (tip) { tip.remove(); tip = null; } };
  });
}

function chart(samples, m, w, h) {
  const pts = samples.slice(-360);
  const vals = pts.map((s) => s[m] || 0);
  const max = Math.max(1, ...vals) * 1.15;
  const x = (i) => 40 + (i * (w - 50)) / Math.max(1, pts.length - 1);
  const y = (v) => h - 22 - (v * (h - 34)) / max;
  const line = vals.map((v, i) => `${x(i)},${y(v)}`).join(" ");
  const grid = [0, 0.25, 0.5, 0.75, 1].map((f) => `<line x1="40" x2="${w - 10}" y1="${y(max * f)}" y2="${y(max * f)}" stroke="#e5e5e5"/>
     <text x="35" y="${y(max * f) + 3}" font-size="9" text-anchor="end" fill="#777">${(max * f).toFixed(m === "mbps" || max < 10 ? 2 : 0)}</text>`).join("");
  return `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}">${grid}
    ${pts.length > 1 ? `<polyline points="${line}" fill="none" stroke="#4a90d9" stroke-width="1.6"/>` : `<text x="${w / 2}" y="${h / 2}" text-anchor="middle" fill="#999" font-size="12">Collecting data...</text>`}
    <text x="40" y="${h - 6}" font-size="9" fill="#777">${pts.length ? new Date(pts[0].t * 1000).toLocaleTimeString() : ""}</text>
    <text x="${w - 10}" y="${h - 6}" font-size="9" fill="#777" text-anchor="end">now</text></svg>`;
}

PAGES.performance = (p) => {
  p.innerHTML = `<h3>Performance</h3><p class="muted">Counted on the attachment tunnels: every request of a host to a volume. Samples every 10 seconds, for the last hour.</p>
    ${["iops", "mbps", "conns"].map((m) => `<div class="perfbox" style="margin-bottom:10px"><b>${{ iops: "I/O operations per second", mbps: "Bandwidth (MB/s)", conns: "Open host connections" }[m]}</b>${chart(S.performance, m, 900, 180)}</div>`).join("")}`;
};

PAGES.events = (p) => {
  p.innerHTML = `<h3>Events</h3>`;
  const sev = { info: "&#x2139; Informational", warning: `<span class="warn">&#x26A0; Warning</span>`, error: `<span class="bad">&#x2716; Error</span>` };
  grid(p, {
    cols: [{ h: "Date and time", text: (e) => when(e.time), sort: (e) => e.time }, { h: "Severity", html: (e) => sev[e.severity] || esc(e.severity), k: "severity" },
      { h: "User", k: "user", text: (e) => e.user || "-" }, { h: "Description", k: "text" }],
    rows: [...S.events].reverse(), key: (e) => e.id, multi: false,
    toolbar: [["&#x21E9; Export", () => download("events.csv", ["time,severity,user,description",
      ...S.events.map((e) => [when(e.time), e.severity, e.user, `"${String(e.text).replace(/"/g, '""')}"`].join(","))].join("\n"))]],
  });
};
function download(name, text) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type: "text/csv" }));
  a.download = name;
  a.click();
}

// --- pools

PAGES.arrays = (p) => {
  p.innerHTML = `<h3>Arrays by Pool</h3>`;
  const rows = [];
  for (const pool of S.pools) {
    for (const r of S.ranks.filter((x) => x.pool === pool.id)) {
      const a = S.arrays.find((x) => x.id === r.array);
      rows.push({ id: `${pool.id}/${r.id}`, group: pool, rank: r, array: a, site: S.arraysites.find((s) => s.id === a.site) });
    }
    if (!S.ranks.some((x) => x.pool === pool.id)) rows.push({ id: `${pool.id}/-`, group: pool });
  }
  for (const r of S.ranks.filter((x) => !x.pool)) {
    const a = S.arrays.find((x) => x.id === r.array);
    rows.push({ id: `R/${r.id}`, group: null, rank: r, array: a, site: S.arraysites.find((s) => s.id === a.site) });
  }
  for (const a of S.arrays.filter((x) => !x.rank)) rows.push({ id: `A/${a.id}`, group: null, array: a, site: S.arraysites.find((s) => s.id === a.site) });
  for (const s of S.arraysites.filter((x) => !x.array)) rows.push({ id: `S/${s.id}`, group: null, site: s });
  grid(p, {
    cols: [
      { h: "Array", text: (r) => r.array ? r.array.id : r.site ? `${r.site.id} (array site)` : "(no arrays)" },
      { h: "Rank", text: (r) => r.rank?.id || "-" },
      { h: "RAID", text: (r) => r.array?.raid || "-" },
      { h: "Storage type", text: (r) => r.rank ? (r.rank.stgtype === "ckd" ? "IBM Z (CKD)" : "Open Systems (FB)") : "-" },
      { h: "Drives", text: (r) => r.site ? `8 x 1.2 TB, DA pair ${r.site.da}` : "-" },
      { h: "Extents", num: true, text: (r) => r.rank ? r.rank.extents : "-" },
    ],
    rows, key: (r) => r.id, filter: false,
    groupBy: (r) => r.group ? `${esc(r.group.name)} (${r.group.id}, ${r.group.stgtype === "ckd" ? "IBM Z (CKD)" : "Open Systems (FB)"}, node ${r.group.rankgrp}) &mdash; ${gib(r.group.capgib)}, ${r.group.pct}% allocated &mdash; <span class="muted">${esc(r.group.path)}</span>`
      : "Unassigned",
    toolbar: [["&#x2795; Create Pool Pair", createPoolPair, can(...PHYS)]],
    actions: (sel) => {
      const r = sel[0];
      const pool = r?.group;
      return [
        ["Create Pool Pair", createPoolPair, can(...PHYS)],
        "-",
        ["Assign to pool...", () => assignArrays(sel), can(...PHYS) && sel.length > 0 && sel.every((x) => !x.group && (x.site || x.array))],
        ["Unassign from pool", () => runTask("Unassign rank", sel.filter((x) => x.rank).map((x) => `chrank -unassign ${x.rank.id}`)), can(...PHYS) && sel.some((x) => x.group && x.rank)],
        ["Delete array", () => confirmTask(`Delete ${sel.length} array(s)?`, "Delete arrays", sel.flatMap((x) => [x.rank ? `rmrank -quiet ${x.rank.id}` : null, `rmarray -quiet ${x.array.id}`].filter(Boolean))),
          can(...PHYS) && sel.length > 0 && sel.every((x) => x.array && !x.group)],
        "-",
        ["Rename pool...", () => renamePool(pool), can(...PHYS) && !!pool],
        ["Delete pool", () => confirmTask(`Delete pool ${pool.name} (${pool.id})? Its ranks are unassigned.${pool.custom_path ? "" : " Its directory is removed."}`, "Delete pool", [`rmextpool -quiet ${pool.id}`]),
          can(...PHYS) && !!pool && pool.numvols === 0],
        ["Properties", () => poolProps(pool), !!pool],
      ];
    },
  });
};

function poolProps(pool) {
  propsDialog(`Pool ${pool.name}`, [["ID", pool.id], ["Name", pool.name], ["Storage type", pool.stgtype === "ckd" ? "IBM Z (CKD)" : "Open Systems (FB)"],
    ["Node (rank group)", pool.rankgrp], ["Ranks", pool.ranks.join(", ") || "-"], ["Extents", `${pool.extents} (${pool.used} allocated, ${pool.avail} available)`],
    ["Capacity", gib(pool.capgib)], ["Available", gib(pool.availgib)], ["Volumes", pool.numvols], ["Threshold", `${pool.threshold}%`],
    ["Directory", `<span class="mono">${esc(pool.path)}</span>`], ["Directory", pool.custom_path ? "given when the pool was created" : "the storage console's default"],
    ["File system free", gib(pool.fs_free / 2 ** 30)], ["Volume files", `${(pool.file_bytes / 1e6).toFixed(1)} MB`]]);
}

function renamePool(pool) {
  dialog(`Rename pool ${pool.id}`, `<div class="form"><label>Name:</label><input type="text" name="name" value="${esc(pool.name)}" maxlength="16"></div>`,
    [["Rename", (v) => { runTask("Rename pool", [`chextpool -name "${val(v, "name")}" ${pool.id}`]); }], ["Cancel", null, true]]);
}

function confirmTask(question, title, commands) {
  dialog(title, `<p>${esc(question)}</p>`, [["Yes", () => { runTask(title, commands); }], ["No", null, true]]);
}

function createPoolPair() {
  const free = S.arraysites.filter((s) => !s.array);
  let kind = "fb";
  const v = dialog("Create Pool Pair", `<div class="tiles"><fieldset><legend>Quick Pool Pair Creation</legend>
      <div class="tile on" data-k="fb">${DRAW.tiles.fb}Open Systems</div><div class="tile" data-k="ckd">${DRAW.tiles.ckd}IBM Z</div></fieldset>
      <fieldset><legend>Advanced</legend><div class="tile" data-k="custom">${DRAW.tiles.custom}Custom</div></fieldset></div>
    <div class="form">
      <label>Name prefix:</label><input type="text" name="prefix" value="pool" maxlength="13">
      <label>Arrays:</label><span><input type="range" name="n" min="0" max="${free.length}" value="${Math.min(2, free.length)}" style="width:200px"> <b class="nn"></b> of ${free.length} unassigned array sites</span>
      <span class="hint">Each array site becomes a RAID array and rank, assigned to the two pools in turn.</span>
      <label class="adv hidden">RAID type:</label><select class="adv hidden" name="raid"><option value="5">RAID 5</option><option value="6">RAID 6</option><option value="10">RAID 10</option></select>
      <label class="adv hidden">Storage type:</label><select class="adv hidden" name="stg"><option value="fb">Open Systems (FB)</option><option value="ckd">IBM Z (CKD)</option></select>
      <label>Directory (node 0):</label><input type="text" name="dir0" placeholder="default: the storage console's pools directory">
      <label>Directory (node 1):</label><input type="text" name="dir1" placeholder="default">
      <span class="hint">An extent pool is a directory on the storage server; give an existing one (a mounted disk, say) or leave it blank.</span>
    </div><div class="pp muted" style="margin-top:10px"></div>`,
    [["Create", async (v) => {
      const raid = kind === "custom" ? val(v, "raid") : "6";
      const stg = kind === "custom" ? val(v, "stg") : kind;
      const pre = val(v, "prefix") || "pool";
      const n = +val(v, "n");
      const d0 = val(v, "dir0"), d1 = val(v, "dir1");
      const p0 = nextPool(0), p1 = nextPool(1, p0);
      const cmds = [`mkextpool -rankgrp 0 -stgtype ${stg}${d0 ? ` -path "${d0}"` : ""} ${pre}_${p0.slice(1)}`,
        `mkextpool -rankgrp 1 -stgtype ${stg}${d1 ? ` -path "${d1}"` : ""} ${pre}_${p1.slice(1)}`];
      const arrays = freeIds(S.arrays.map((x) => x.id), "A");
      free.slice(0, n).forEach((s, i) => {
        cmds.push(`mkarray -raidtype ${raid} -arsite ${s.id}`, `mkrank -array ${arrays.next().value} -stgtype ${stg} -extpool ${i % 2 ? p1 : p0}`);
      });
      runTask("Create Pool Pair", cmds);
    }], ["Cancel", null, true]]);
  const upd = () => {
    $(".nn", v).textContent = val(v, "n");
    v.querySelectorAll(".adv").forEach((e) => e.classList.toggle("hidden", kind !== "custom"));
    const raid = kind === "custom" ? val(v, "raid") : "6";
    $(".pp", v).textContent = `${kind === "custom" ? "" : "RAID 6 (the default). "}Pools ${nextPool(0)} (node 0) and ${nextPool(1)} (node 1) of ${(kind === "custom" ? val(v, "stg") : kind) === "ckd" ? "CKD" : "FB"} storage, RAID ${raid}.`;
  };
  v.querySelectorAll(".tile").forEach((t) => (t.onclick = () => {
    v.querySelectorAll(".tile").forEach((x) => x.classList.remove("on"));
    t.classList.add("on");
    kind = t.dataset.k;
    upd();
  }));
  v.querySelectorAll("input,select").forEach((e) => (e.oninput = upd));
  upd();
}
function nextPool(rg, also) {
  let n = rg;
  while (S.pools.some((p) => p.id === `P${n}`) || `P${n}` === also) n += 2;
  return `P${n}`;
}
// The IDs the storage system gives new objects: the lowest numbers not in use.
function* freeIds(ids, prefix) {
  for (let n = 0; ; n++) if (!ids.includes(`${prefix}${n}`)) yield `${prefix}${n}`;
}
function nextNum(ids, prefix) {
  let n = 0;
  while (ids.includes(`${prefix}${n}`)) n++;
  return n;
}

function assignArrays(sel) {
  dialog("Assign to pool", `<div class="form"><label>Pool:</label><select name="pool">${S.pools.map((p) => `<option value="${p.id}">${esc(p.name)} (${p.id}, ${p.stgtype.toUpperCase()})</option>`).join("")}</select>
     <label>RAID type:</label><select name="raid"><option value="6">RAID 6</option><option value="5">RAID 5</option><option value="10">RAID 10</option></select>
     <span class="hint">For array sites without an array.</span></div>`,
    [["Assign", (v) => {
      const pool = S.pools.find((p) => p.id === val(v, "pool"));
      if (!pool) throw new Error("Create a pool first.");
      const cmds = [];
      const arrays = freeIds(S.arrays.map((x) => x.id), "A");
      for (const x of sel) {
        if (x.rank) cmds.push(`chrank -extpool ${pool.id} ${x.rank.id}`);
        else if (x.array) cmds.push(`mkrank -array ${x.array.id} -stgtype ${pool.stgtype} -extpool ${pool.id}`);
        else cmds.push(`mkarray -raidtype ${val(v, "raid")} -arsite ${x.site.id}`, `mkrank -array ${arrays.next().value} -stgtype ${pool.stgtype} -extpool ${pool.id}`);
      }
      runTask("Assign arrays", cmds);
    }], ["Cancel", null, true]]);
}

PAGES.volbypool = (p) => {
  p.innerHTML = `<h3>Volumes by Pool</h3>`;
  const rows = S.volumes.map((v) => ({ ...v, poolid: v.pool || S.volumes.find((b) => b.id === v.base)?.pool }));
  volumeGrid(p, rows, (r) => {
    const pool = S.pools.find((x) => x.id === r.poolid);
    return pool ? `${esc(pool.name)} (${pool.id}) &mdash; ${gib(pool.capgib)}, <span class="bar"><i style="width:${pool.pct}%"></i></span>${pool.pct}% allocated &mdash; ${pool.numvols} volumes` : "-";
  }, (a, b) => (a.poolid > b.poolid ? 1 : -1));
};

// --- volumes

function volType(v) {
  if (v.kind === "fb") return "FB";
  if (v.kind === "alias") return "CKD alias";
  return v.datatype === "3390-A" ? "3390-A (EAV)" : v.datatype;
}
function volCap(v) {
  if (v.kind === "fb") return v.captype === "ess" ? `${v.gb.toFixed(1)} GB` : `${v.gib.toFixed(1)} GiB`;
  if (v.kind === "alias") return "-";
  return `${v.cyl} cyl (${v.gib.toFixed(1)} GiB)`;
}

function volumeGrid(p, rows, groupBy, order) {
  if (order) rows = [...rows].sort(order);
  return grid(p, {
    cols: [{ h: "Name", text: (v) => v.name || "-" }, { h: "ID", k: "id" }, { h: "Type", text: volType },
      { h: "Capacity", text: volCap, sort: (v) => v.cyl || v.blocks || 0 }, { h: "Pool", text: (v) => v.pool || S.volumes.find((b) => b.id === v.base)?.pool || "-" },
      { h: "Volser", text: (v) => v.volser || "-" }, { h: "Base", text: (v) => v.base || "-" }, { h: "Hosts / volume groups", text: (v) => v.volgrps.join(", ") || "-" },
      { h: "File", text: (v) => (v.file_bytes !== undefined ? `${(v.file_bytes / 1e6).toFixed(2)} MB` : "-"), sort: (v) => v.file_bytes || 0 }],
    rows, key: (v) => v.id, groupBy,
    toolbar: [["&#x2795; Create Volumes", createVolumes, can(...LOGIC) && S.pools.length > 0]],
    actions: (sel) => [
      ["Create volumes", createVolumes, can(...LOGIC) && S.pools.length > 0],
      ["Create aliases...", () => createAliases(sel), can(...LOGIC) && sel.length > 0 && sel.every((v) => v.kind === "ckd")],
      ["Import volume...", importVolume, can(...LOGIC) && S.pools.length > 0],
      "-",
      ["Rename...", () => renameVolume(sel[0]), can(...LOGIC) && sel.length === 1],
      ["Expand...", () => expandVolume(sel), can(...LOGIC) && sel.length > 0 && sel.every((v) => v.kind === sel[0].kind && v.kind !== "alias")],
      ["Map to volume group...", () => mapVolumes(sel), can(...LOGIC) && sel.length > 0 && sel.every((v) => v.kind === "fb")],
      ["Release space...", () => releaseSpace(sel), can(...LOGIC) && sel.length > 0 && sel.every((v) => v.sam === "ese")],
      ["Delete", () => deleteVolumes(sel), can(...LOGIC) && sel.length > 0],
      "-",
      ["Properties", () => volumeProps(sel[0]), sel.length === 1],
    ],
  });
}

// Thin (ESE) volumes give their extents back; their data is erased.
function releaseSpace(sel) {
  dialog("Release Space", `<p>Release the space of ${sel.length} thin volume(s): ${sel.map((v) => esc(v.id)).join(", ")}?</p>
    <p class="bad">Their data is erased: the volumes are empty afterwards, and their extents go back to the pool.</p>`,
  [["Release", () => {
    const byKind = (k) => sel.filter((v) => v.kind === k).map((v) => v.id);
    const cmds = [...(byKind("ckd").length ? [`initckdvol -action releasespace -quiet ${byKind("ckd").join(" ")}`] : []),
      ...(byKind("fb").length ? [`initfbvol -action releasespace -quiet ${byKind("fb").join(" ")}`] : [])];
    runTask("Release Space", cmds, () => refresh().then(() => show(PAGE)));
  }], ["Cancel", null, true]]);
}

// HERC-SE extension: a volume made of an existing DASD image (importvol)
async function importVolume() {
  let r;
  try { r = await api("/api/import"); } catch (x) { return dialog("Import Volume", `<p class="bad">${esc(x.message)}</p>`, [["Close", null]]); }
  const ok = r.files.filter((f) => !f.error);
  const desc = (f) => (f.kind === "ckd" ? `${f.devtype}, ${f.cyl} cylinders` : `9336, ${f.blocks} blocks`) + (f.compressed ? ", compressed" : "");
  const pools = (kind) => S.pools.filter((x) => x.stgtype === kind).map((x) => `<option>${esc(x.id)}</option>`).join("");
  const v = dialog("Import Volume", `<p class="muted">HERC-SE extension: an existing DASD image (CKD, CCKD, FBA or CFBA), put in the
      storage server's import directory <span class="mono">${esc(r.folder)}</span>, becomes a volume. Its type and size come from the image.</p>
    ${ok.length ? `<div class="form">
      <label>Image:</label><select name="file">${ok.map((f) => `<option value="${esc(f.file)}" data-kind="${f.kind}">${esc(f.file)} (${esc(desc(f))})</option>`).join("")}</select>
      <label>Pool:</label><select name="pool">${pools(ok[0].kind)}</select>
      <label>Volume ID:</label><input name="id" maxlength="4" placeholder="for example 8010">
      <label>Volser:</label><input name="volser" maxlength="6" placeholder="(CKD; blank: none)">
      <label></label><label><input type="checkbox" name="move"> Move the file (instead of copying it)</label></div>`
      : `<p>There are no DASD images in the import directory.</p>`}
    ${r.files.filter((f) => f.error).map((f) => `<p class="muted">${esc(f.file)}: ${esc(f.error)}</p>`).join("")}`,
  ok.length ? [["Import", async (d) => {
    const cmd = `importvol -extpool ${val(d, "pool")} -file "${val(d, "file")}"` + (val(d, "volser") ? ` -volser ${val(d, "volser")}` : "")
      + (val(d, "move") ? " -move" : "") + ` ${val(d, "id")}`;
    runTask("Import Volume", [cmd], () => refresh().then(() => show(PAGE)));
  }], ["Cancel", null, true]] : [["Close", null]]);
  const file = v.querySelector("[name=file]");
  if (file) file.onchange = () => { v.querySelector("[name=pool]").innerHTML = pools(file.selectedOptions[0].dataset.kind); };
}

PAGES.volumes = (p) => {
  p.innerHTML = `<h3>Volumes</h3>`;
  volumeGrid(p, S.volumes);
};
PAGES.vollss = (p) => {
  p.innerHTML = `<h3>Volumes by LSS</h3>`;
  const lcus = S.lcus.map((l) => ({ ...l, kind: "ckd" })).concat(S.lss_fb.map((l) => ({ ...l, kind: "fb" })));
  grid(p, {
    cols: [{ h: "LSS", k: "id" }, { h: "Type", text: (l) => (l.kind === "ckd" ? `CKD LCU (${l.type})` : "FB LSS") }, { h: "SSID", k: "ss" },
      { h: "Node", text: (l) => l.group }, { h: "Volumes", num: true, k: "confgvols" },
      { h: "Device server", html: (l) => { const s = S.servers.find((x) => x.lss === l.id); return s ? (s.running ? `<span class="ok">&#x2714; Running</span>` : `<span class="bad">&#x2716; Stopped</span>`) : "-"; } }],
    rows: lcus, key: (l) => l.id, filter: false,
    toolbar: [["&#x2795; Create LCUs", createLcus, can(...LOGIC)]],
    actions: (sel) => [["Create LCUs", createLcus, can(...LOGIC)],
      ["Modify SSID...", () => modifySsid(sel[0]), can(...LOGIC) && sel.length === 1 && sel[0].kind === "ckd"],
      ["Delete", () => confirmTask(`Delete LCU ${sel.map((l) => l.id).join(", ")}?`, "Delete LCUs", [`rmlcu -quiet ${sel.map((l) => l.id).join(" ")}`]),
        can(...LOGIC) && sel.length > 0 && sel.every((l) => l.kind === "ckd" && l.confgvols === 0)]],
  });
  const h = document.createElement("h3");
  h.textContent = "Volumes";
  h.style.marginTop = "18px";
  p.appendChild(h);
  volumeGrid(p, S.volumes, (v) => `LSS ${v.id.slice(0, 2)}`, (a, b) => (a.id > b.id ? 1 : -1));
};
PAGES.volbyhost = (p) => {
  p.innerHTML = `<h3>Volumes by Host</h3>`;
  const rows = [];
  for (const h of S.hosts) {
    const g = S.volgrps.find((x) => x.id === h.volgrp);
    for (const id of g ? g.vols : []) {
      const v = S.volumes.find((x) => x.id === id);
      if (v) rows.push({ ...v, rowid: `${h.id}/${v.id}`, host: h });
    }
  }
  grid(p, {
    cols: [{ h: "Volume", k: "id" }, { h: "Name", text: (v) => v.name || "-" }, { h: "Type", text: volType }, { h: "Capacity", text: volCap }, { h: "Volser", text: (v) => v.volser || "-" }],
    rows, key: (v) => v.rowid, groupBy: (v) => `${esc(v.host.name)} (${esc(v.host.hosttype)}, volume group ${v.host.volgrp || "-"})`, empty: "No host has volumes",
  });
};

function createLcus() {
  dialog("Create LCUs", `<div class="form"><label>First LCU:</label><input type="text" name="id" value="${firstFreeLcu()}" maxlength="2">
     <label>Number of LCUs:</label><input type="number" name="qty" value="2" min="1" max="255">
     <label>First SSID:</label><input type="text" name="ss" value="${firstFreeLcu()}00" maxlength="4">
     <label>LCU type:</label><select name="type"><option>3990-6</option><option>3990-3</option><option>3990-tpf</option><option>bs2000</option></select>
     <span class="hint">Each LCU gets its own Hercules device server. Even LCUs use node 0 pools, odd ones node 1.</span></div>`,
    [["Create", (v) => { runTask("Create LCUs", [`mklcu -qty ${val(v, "qty")} -id ${val(v, "id")} -ss ${val(v, "ss")} -lcutype ${val(v, "type")}`]); }], ["Cancel", null, true]]);
}
function firstFreeLcu() {
  const used = new Set([...S.lcus, ...S.lss_fb].map((l) => l.id));
  const fbGroups = new Set(S.lss_fb.map((l) => l.id[0]));
  for (let i = 0x80; i < 0xff; i++) {
    const id = i.toString(16).toUpperCase().padStart(2, "0");
    if (!used.has(id) && !fbGroups.has(id[0])) return id;
  }
  return "80";
}
function modifySsid(l) {
  dialog(`Modify SSID of LCU ${l.id}`, `<div class="form"><label>SSID:</label><input type="text" name="ss" value="${esc(l.ss)}" maxlength="4"></div>`,
    [["Modify", (v) => { runTask("Modify SSID", [`chlcu -ss ${val(v, "ss")} ${l.id}`]); }], ["Cancel", null, true]]);
}

function createVolumes() {
  let kind = S.pools.some((p) => p.stgtype === "ckd") ? "ckd" : "fb";
  const v = dialog("Create Volumes", `<div class="tiles"><fieldset><legend>Quick Volume Creation</legend>
      <div class="tile" data-k="fb">${DRAW.tiles.fb}Open Systems (FB)</div><div class="tile" data-k="ckd">${DRAW.tiles.ckd}IBM Z (CKD)</div></fieldset></div>
    <div class="form">
      <label>Pool:</label><select name="pool"></select>
      <label>First volume ID:</label><input type="text" name="first" maxlength="4">
      <span class="hint lsshint"></span>
      <label>Quantity:</label><input type="number" name="qty" value="4" min="1" max="256">
      <label class="ckd">Volume type:</label><select class="ckd" name="dt"><option value="3390">3390</option><option value="3390-A">3390-A (EAV)</option><option value="3380">3380</option></select>
      <label>Capacity:</label><span><input type="number" name="cap" value="3339" min="1" style="min-width:120px"> <select name="unit"></select></span>
      <label>Allocation:</label><select name="sam"><option value="standard">Standard (fully allocated)</option><option value="ese">Thin (extent space-efficient): extents as written</option></select>
      <label>Name prefix:</label><input type="text" name="name" maxlength="11" placeholder="optional; the volume ID is appended">
      <label class="ckd">Volume serial prefix:</label><input class="ckd" type="text" name="volser" maxlength="2" placeholder="optional: 2 characters">
      <span class="hint ckd">With a prefix, each volume gets a VOL1 label: prefix + volume ID (for example SY8000). Without it, initialize the volumes with ICKDSF.</span>
      <label class="ckd">Aliases per volume:</label><input class="ckd" type="number" name="alias" value="0" min="0" max="8">
      <label class="fb">Volume group:</label><select class="fb" name="vg"></select>
    </div><div class="sum muted" style="margin-top:10px"></div>`,
    [["Create", () => {
      const cmds = volumeCommands(v, kind);
      runTask("Create Volumes", cmds);
    }], ["Cancel", null, true]]);
  const upd = (changedKind) => {
    v.querySelectorAll(".tile").forEach((t) => t.classList.toggle("on", t.dataset.k === kind));
    v.querySelectorAll(".ckd").forEach((e) => e.classList.toggle("hidden", kind !== "ckd"));
    v.querySelectorAll(".fb").forEach((e) => e.classList.toggle("hidden", kind !== "fb"));
    const pools = S.pools.filter((p) => p.stgtype === kind);
    const ps = v.querySelector("[name=pool]");
    if (changedKind) {
      ps.innerHTML = pools.map((p) => `<option value="${p.id}">${esc(p.name)} (${p.id}, node ${p.rankgrp}) - ${gib(p.availgib)} available</option>`).join("") || `<option value="">(no ${kind.toUpperCase()} pool)</option>`;
      v.querySelector("[name=unit]").innerHTML = kind === "ckd" ? `<option value="cyl">cylinders</option><option value="mod">mod1 units (1113 cyl)</option>` : `<option value="ds">GiB</option><option value="ess">GB (10^9)</option><option value="blocks">blocks</option>`;
      v.querySelector("[name=cap]").value = kind === "ckd" ? 3339 : 20;
      v.querySelector("[name=vg]").innerHTML = `<option value="">(none)</option>` + S.volgrps.filter((g) => g.type !== "ficonall").map((g) => `<option value="${g.id}">${esc(g.name)} (${g.id})</option>`).join("");
      v.querySelector("[name=first]").value = suggestFirst(kind, pools[0]);
    }
    const pool = S.pools.find((p) => p.id === val(v, "pool"));
    const first = val(v, "first").toUpperCase();
    const lss = first.slice(0, 2);
    const lcu = S.lcus.find((l) => l.id === lss);
    $(".lsshint", v).textContent = kind === "ckd"
      ? (lcu ? `LCU ${lss} (SSID ${lcu.ss})` : `LCU ${lss} does not exist yet: it is created (SSID ${lss}00).`)
      : `LSS ${lss}`;
    $(".sum", v).textContent = pool ? `${val(v, "qty")} volume(s) from ${first} in ${pool.name} (${pool.id}).` : "Create a pool for these volumes first (Pools, Arrays by Pool).";
  };
  v.querySelectorAll(".tile").forEach((t) => (t.onclick = () => { kind = t.dataset.k; upd(true); }));
  v.querySelectorAll("input,select").forEach((e) => (e.oninput = () => upd(e.name === "pool" ? false : false)));
  v.querySelector("[name=pool]").onchange = () => { v.querySelector("[name=first]").value = suggestFirst(kind, S.pools.find((p) => p.id === val(v, "pool"))); upd(); };
  upd(true);
}
function suggestFirst(kind, pool) {
  const rg = pool ? pool.rankgrp : 0;
  const used = new Set(S.volumes.map((v) => v.id));
  const lsss = kind === "ckd" ? S.lcus.map((l) => l.id) : S.lss_fb.map((l) => l.id);
  for (const l of lsss.filter((x) => parseInt(x, 16) % 2 === rg)) {
    for (let n = 0; n < 256; n++) {
      const id = l + n.toString(16).toUpperCase().padStart(2, "0");
      if (!used.has(id)) return id;
    }
  }
  if (kind === "ckd") { const l = firstFreeLcu(); return (parseInt(l, 16) % 2 === rg ? l : (parseInt(l, 16) + 1).toString(16).toUpperCase().padStart(2, "0")) + "00"; }
  const ckdGroups = new Set(S.lcus.map((l) => l.id[0]));
  for (let i = 0x10 + rg; i < 0x80; i += 2) {
    const l = i.toString(16).toUpperCase().padStart(2, "0");
    if (!ckdGroups.has(l[0]) && !S.lss_fb.some((x) => x.id === l)) return `${l}00`;
  }
  return "1000";
}
function volumeCommands(v, kind) {
  const pool = val(v, "pool");
  if (!pool) throw new Error("Choose a pool.");
  const first = val(v, "first").toUpperCase();
  if (!/^[0-9A-F]{4}$/.test(first)) throw new Error("The first volume ID is four hexadecimal digits, LLVV.");
  const qty = +val(v, "qty");
  const lastN = parseInt(first.slice(2), 16) + qty - 1;
  if (qty < 1 || lastN > 255) throw new Error("The volumes must fit in one LSS (volume numbers 00-FF).");
  const range = qty === 1 ? first : `${first}-${first.slice(0, 2)}${lastN.toString(16).toUpperCase().padStart(2, "0")}`;
  const name = val(v, "name");
  const cmds = [];
  if (kind === "ckd") {
    const lss = first.slice(0, 2);
    if (!S.lcus.some((l) => l.id === lss)) cmds.push(`mklcu -qty 1 -id ${lss} -ss ${lss}00 -lcutype 3990-6`);
    const cap = val(v, "unit") === "mod" ? `mod${val(v, "cap")}` : val(v, "cap");
    const vs = val(v, "volser");
    cmds.push(`mkckdvol -extpool ${pool} -cap ${cap} -datatype ${val(v, "dt")}${val(v, "sam") === "ese" ? " -sam ese" : ""}${name ? ` -name ${name}_#h` : ""}${vs ? ` -volser ${vs}` : ""} ${range}`);
    const per = +val(v, "alias");
    if (per > 0) {
      const top = 255;
      cmds.push(`mkaliasvol -base ${range} -order decrement -qty ${per} ${lss}${top.toString(16).toUpperCase()}`);
    }
  } else {
    const vg = val(v, "vg");
    cmds.push(`mkfbvol -extpool ${pool} -cap ${val(v, "cap")} -type ${val(v, "unit")}${val(v, "sam") === "ese" ? " -sam ese" : ""}${name ? ` -name ${name}_#h` : ""}${vg ? ` -volgrp ${vg}` : ""} ${range}`);
  }
  return cmds;
}
function createAliases(sel) {
  const lss = sel[0].id.slice(0, 2);
  dialog("Create Aliases", `<div class="form"><label>Aliases per volume:</label><input type="number" name="qty" value="1" min="1" max="8">
     <label>Alias numbering:</label><select name="order"><option value="decrement">down from the highest free number</option><option value="increment">up from a number</option></select>
     <label>Start at:</label><input type="text" name="start" value="${lss}FF" maxlength="4"></div>`,
    [["Create", (v) => {
      if (sel.some((x) => x.id.slice(0, 2) !== lss)) throw new Error("Choose base volumes of one LCU.");
      runTask("Create Aliases", [`mkaliasvol -base ${sel.map((x) => x.id).join(",")} -order ${val(v, "order")} -qty ${val(v, "qty")} ${val(v, "start")}`]);
    }], ["Cancel", null, true]]);
}
function renameVolume(vol) {
  dialog(`Rename volume ${vol.id}`, `<div class="form"><label>Name:</label><input type="text" name="name" value="${esc(vol.name)}" maxlength="16"></div>`,
    [["Rename", (v) => { runTask("Rename volume", [`ch${vol.kind === "fb" ? "fb" : "ckd"}vol -name "${val(v, "name")}" ${vol.id}`]); }], ["Cancel", null, true]]);
}
function expandVolume(sel) {
  const ckd = sel[0].kind === "ckd";
  dialog(`Expand ${sel.length} volume(s)`, `<div class="form"><label>New capacity:</label><span><input type="number" name="cap" value="${ckd ? sel[0].cyl : sel[0].gib.toFixed(0)}"> ${ckd ? "cylinders" : sel[0].captype === "ess" ? "GB" : sel[0].captype === "blocks" ? "blocks" : "GiB"}</span>
     <span class="hint">A volume can only grow. Its device server detaches it while its file is copied to the new size, then attaches it again.</span></div>`,
    [["Expand", (v) => { runTask("Expand volumes", [`ch${ckd ? "ckd" : "fb"}vol -quiet -cap ${val(v, "cap")} ${sel.map((x) => x.id).join(" ")}`]); }], ["Cancel", null, true]]);
}
function deleteVolumes(sel) {
  const ckd = sel.filter((v) => v.kind !== "fb"), fb = sel.filter((v) => v.kind === "fb");
  const aliasesFirst = [...ckd].sort((a, b) => (a.kind === "alias" ? -1 : 1) - (b.kind === "alias" ? -1 : 1));
  const cmds = [];
  if (aliasesFirst.length) cmds.push(`rmckdvol -quiet ${aliasesFirst.map((v) => v.id).join(" ")}`);
  if (fb.length) cmds.push(`rmfbvol -quiet ${fb.map((v) => v.id).join(" ")}`);
  dialog("Delete volumes", `<p>Delete ${sel.length} volume(s): ${esc(sel.map((v) => v.id).join(", "))}?</p><p class="bad">Their files are deleted, with all the data on them.</p>`,
    [["Delete", () => { runTask("Delete volumes", cmds); }], ["Cancel", null, true]]);
}
function volumeProps(v) {
  const pairs = [["ID", v.id], ["Name", v.name || "-"], ["Type", volType(v)], ["Device", v.mtm], ["LSS", v.id.slice(0, 2)]];
  if (v.kind === "ckd") pairs.push(["Capacity", `${v.cyl} cylinders, ${v.gib.toFixed(2)} GiB, ${v.mod1.toFixed(2)} mod1`], ["Volume serial", v.volser || "(unformatted)"],
    ["Aliases", S.volumes.filter((x) => x.base === v.id).map((x) => x.id).join(", ") || "-"]);
  if (v.kind === "fb") pairs.push(["Capacity", `${v.blocks} blocks, ${v.gib.toFixed(2)} GiB`], ["Hercules device", "9336 (FBA)"]);
  if (v.kind === "alias") pairs.push(["Base volume", v.base]);
  pairs.push(["Pool", v.pool || "-"], ["Extents", v.extents], ["Volume groups", v.volgrps.join(", ") || "-"], ["Created", when(v.created)]);
  if (v.file) pairs.push(["File", `<span class="mono">${esc(v.file)}</span>`], ["File size", `${(v.file_bytes / 1e6).toFixed(2)} MB`]);
  propsDialog(`Volume ${v.id}`, pairs);
}
function mapVolumes(sel) {
  const groups = S.volgrps.filter((g) => g.type !== "ficonall");
  dialog("Map volumes", `<div class="form"><label>Volume group:</label><select name="vg">${groups.map((g) => `<option value="${g.id}">${esc(g.name)} (${g.id})</option>`).join("")}<option value="new">New volume group...</option></select>
     <label>New group name:</label><input type="text" name="name" maxlength="16"></div>`,
    [["Map", (v) => {
      const ids = sel.map((x) => x.id).join(",");
      runTask("Map volumes", [val(v, "vg") === "new" ? `mkvolgrp -type scsimask -volume ${ids} ${val(v, "name") || "volgrp"}` : `chvolgrp -action add -volume ${ids} ${val(v, "vg")}`]);
    }], ["Cancel", null, true]]);
}

// --- hosts

PAGES.hosts = (p) => {
  p.innerHTML = `<h3>Hosts</h3><p class="muted" style="margin-top:-4px">A host connection's attachment key lets a Support Element reach its volumes: give the key and this console's address to the SE's Storage Systems task.</p>`;
  grid(p, {
    cols: [{ h: "Name", k: "name" }, { h: "ID", k: "id" }, { h: "Host type", k: "hosttype" }, { h: "WWPN", text: (h) => (h.hosttype === "FICON" ? "-" : h.wwpn) },
      { h: "Volume group", text: (h) => h.volgrp || "-" }, { h: "Volumes", num: true, k: "volumes" },
      { h: "Ports", text: (h) => (h.ioports === "all" ? "All" : h.ioports.join(", ")) },
      { h: "Attached", html: (h) => (h.attached ? `<span class="ok">&#x2714; ${h.attached} SE${h.attached > 1 ? "s" : ""}, ${h.tunnels} device connection${h.tunnels === 1 ? "" : "s"}</span>` : `<span class="muted">No</span>`) }],
    rows: S.hosts, key: (h) => h.id,
    toolbar: [["&#x2795; Add Host", addHost, can(...LOGIC)]],
    actions: (sel) => [["Add host", addHost, can(...LOGIC)], "-",
      ["Show attachment key...", () => showKey(sel[0]), can(...LOGIC) && sel.length === 1],
      ["New attachment key", () => confirmTask(`Give ${sel[0].name} a new attachment key? Support Elements using the old one lose their volumes until they are given the new key.`, "New attachment key", [`chhostconnect -newkey ${sel[0].id}`]), can(...LOGIC) && sel.length === 1],
      ["Assign volume group...", () => assignVolgrp(sel[0]), can(...LOGIC) && sel.length === 1 && sel[0].hosttype !== "FICON"],
      ["Rename...", () => dialog("Rename host", `<div class="form"><label>Name:</label><input type="text" name="name" value="${esc(sel[0].name)}" maxlength="16"></div>`,
        [["Rename", (v) => { runTask("Rename host", [`chhostconnect -name "${val(v, "name")}" ${sel[0].id}`]); }], ["Cancel", null, true]]), can(...LOGIC) && sel.length === 1],
      ["Remove", () => confirmTask(`Remove host ${sel.map((h) => h.name).join(", ")}? Its Support Elements lose its volumes.`, "Remove host", [`rmhostconnect -quiet ${sel.map((h) => h.id).join(" ")}`]), can(...LOGIC) && sel.length > 0],
      "-", ["Properties", () => hostProps(sel[0]), sel.length === 1]],
  });
};
function addHost() {
  let kind = "ficon";
  const v = dialog("Add Host", `<div class="tiles"><fieldset><legend>Host type</legend>
      <div class="tile on" data-k="ficon">${DRAW.tiles.zhost}IBM Z (FICON)</div><div class="tile" data-k="fcp">${DRAW.tiles.ohost}Open Systems / FCP</div>
      <div class="tile" data-k="pprc">${DRAW.tiles.custom}Remote mirror peer</div></fieldset></div>
    <div class="form"><label>Name:</label><input type="text" name="name" maxlength="16" placeholder="for example the CPC's name">
      <label class="fcp hidden">Host type:</label><select class="fcp hidden" name="profile">${S.profiles.filter((p) => !p.includes("FICON")).map((p) => `<option>${esc(p)}</option>`).join("")}</select>
      <label class="fcp hidden">Host port WWPN:</label><input class="fcp hidden" type="text" name="wwpn" maxlength="16" placeholder="16 hexadecimal digits">
      <label class="fcp hidden">Volume group:</label><select class="fcp hidden" name="vg"><option value="">(none yet)</option>${S.volgrps.filter((g) => g.type !== "ficonall").map((g) => `<option value="${g.id}">${esc(g.name)} (${g.id})</option>`).join("")}</select>
      <span class="hint ficon">A FICON host may use every CKD volume (volume group V10, FICON/ESCON All). Its partitions see the volumes through the Support Element's FICON channels.</span>
    </div>`,
    [["Add", (v) => {
      const name = val(v, "name");
      if (!name) throw new Error("Give the host a name.");
      const cmd = kind === "ficon" ? `mkhostconnect -profile "IBM System z - FICON" -host "${name}" "${name}"`
        : kind === "pprc" ? `mkhostconnect -profile "HERC-SE Remote Mirror" -host "${name}" "${name}"`
        : `mkhostconnect -wwname ${val(v, "wwpn")} -profile "${val(v, "profile")}"${val(v, "vg") ? ` -volgrp ${val(v, "vg")}` : ""} "${name}"`;
      runTask("Add Host", [cmd], (ok) => { if (ok) { const h = S.hosts.find((x) => x.name === name); if (h) showKey(h); } });
    }], ["Cancel", null, true]]);
  v.querySelectorAll(".tile").forEach((t) => (t.onclick = () => {
    kind = t.dataset.k;
    v.querySelectorAll(".tile").forEach((x) => x.classList.toggle("on", x === t));
    v.querySelectorAll(".fcp").forEach((e) => e.classList.toggle("hidden", kind !== "fcp"));
    v.querySelectorAll(".ficon").forEach((e) => e.classList.toggle("hidden", kind !== "ficon"));
  }));
}
async function showKey(h) {
  const { key } = await api(`/api/hosts/${h.id}/key`);
  dialog(`Attachment key of ${h.name}`, `<p>Give this key and the address <b>${esc(location.origin)}</b> to the Support Element of the CPC (its <b>Storage Systems</b> task).</p>
    <div class="keybox">${esc(key)}</div><p class="muted">Anyone with the key can use ${h.hosttype === "FICON" ? "every CKD volume" : "the host's volume group"}: keep it as you would a password.</p>`, [["Close", null]]);
}
function assignVolgrp(h) {
  dialog(`Volume group of ${h.name}`, `<div class="form"><label>Volume group:</label><select name="vg"><option value="none">(none)</option>${S.volgrps.filter((g) => g.type !== "ficonall").map((g) => `<option value="${g.id}" ${g.id === h.volgrp ? "selected" : ""}>${esc(g.name)} (${g.id})</option>`).join("")}</select></div>`,
    [["Assign", (v) => { runTask("Assign volume group", [`chhostconnect -volgrp ${val(v, "vg")} ${h.id}`]); }], ["Cancel", null, true]]);
}
function hostProps(h) {
  propsDialog(`Host ${h.name}`, [["ID", h.id], ["Name", h.name], ["Host type", h.hosttype], ["Profile", h.profile], ["WWPN", h.hosttype === "FICON" ? "-" : h.wwpn],
    ["Volume group", h.volgrp || "-"], ["Volumes", h.volumes], ["I/O ports", h.ioports === "all" ? "All" : h.ioports.join(", ")],
    ["Attached Support Elements", h.attached], ["Open device connections", h.tunnels]]);
}

PAGES.volgrps = (p) => {
  p.innerHTML = `<h3>Volume Groups</h3>`;
  grid(p, {
    cols: [{ h: "Name", k: "name" }, { h: "ID", k: "id" }, { h: "Type", k: "type_name" }, { h: "Volumes", num: true, text: (g) => g.vols.length },
      { h: "Hosts", text: (g) => S.hosts.filter((h) => h.volgrp === g.id).map((h) => h.name).join(", ") || "-" }],
    rows: S.volgrps, key: (g) => g.id,
    toolbar: [["&#x2795; Create Volume Group", () => dialog("Create Volume Group", `<div class="form"><label>Name:</label><input type="text" name="name" maxlength="16">
        <label>Type:</label><select name="type"><option value="scsimask">SCSI Mask</option><option value="scsimap256">SCSI Map 256</option><option value="os400mask">OS400 Mask</option><option value="os400map">OS400 Map 256</option></select></div>`,
      [["Create", (v) => { runTask("Create Volume Group", [`mkvolgrp -type ${val(v, "type")} "${val(v, "name")}"`]); }], ["Cancel", null, true]]), can(...LOGIC)]],
    actions: (sel) => [["Show volumes", () => propsDialog(`Volume group ${sel[0].id}`, [["Name", sel[0].name], ["Type", sel[0].type_name], ["Volumes", sel[0].vols.join(" ") || "-"]]), sel.length === 1],
      ["Delete", () => confirmTask(`Delete volume group ${sel[0].id}?`, "Delete volume group", [`rmvolgrp -quiet ${sel[0].id}`]), can(...LOGIC) && sel.length === 1 && sel[0].type !== "ficonall"]],
  });
};

// --- copy services

PAGES.flashcopy = (p) => {
  p.innerHTML = `<h3>FlashCopy</h3><p class="muted" style="margin-top:-4px">Point-in-time copies. The sources of one Create FlashCopy are copied at the same instant, while their hosts keep working. A FlashCopy that is not persistent ends when its copy is complete, so only persistent (or no-copy) relationships are listed.</p>`;
  const en = (b) => (b ? "Yes" : "No");
  grid(p, {
    cols: [{ h: "Source", k: "source" }, { h: "Target", k: "target" }, { h: "Sequence", k: "seq" },
      { h: "Incremental (record)", text: (r) => en(r.record) }, { h: "Persistent", text: (r) => en(r.persist) },
      { h: "Background copy", text: (r) => en(!r.nocp) }, { h: "Target writes", text: (r) => (r.tgtinhibit ? "Inhibited" : "Allowed") },
      { h: "Created", text: (r) => when(r.created), sort: (r) => r.created }, { h: "Last copied", text: (r) => when(r.synced), sort: (r) => r.synced }],
    rows: S.flash, key: (r) => r.id, empty: "No persistent FlashCopy relationships",
    toolbar: [["&#x2795; Create FlashCopy", createFlash, can(...LOGIC)]],
    actions: (sel) => [["Create FlashCopy", createFlash, can(...LOGIC)], "-",
      ["Resynchronize (copy again)", () => runTask("Resynchronize FlashCopy", [`resyncflash ${sel.map((r) => r.id).join(" ")}`]),
        can(...LOGIC) && sel.length > 0 && sel.every((r) => r.record)],
      ["Reverse (target onto source)", () => confirmTask(`Copy the target of ${sel.map((r) => r.id).join(", ")} back onto the source? The source's data is replaced.`,
        "Reverse FlashCopy", [`reverseflash ${sel.map((r) => r.id).join(" ")}`]), can(...LOGIC) && sel.length > 0 && sel.every((r) => r.record)],
      ["Remove relationship", () => confirmTask(`Remove FlashCopy relationship ${sel.map((r) => r.id).join(", ")}? The volumes keep their data.`,
        "Remove FlashCopy", [`rmflash -quiet ${sel.map((r) => r.id).join(" ")}`]), can(...LOGIC) && sel.length > 0]],
  });
};

function createFlash() {
  const vols = S.volumes.filter((v) => v.kind !== "alias");
  const opt = (v) => `<option value="${v.id}">${v.id} ${esc(v.name || "")} (${volType(v)}, ${esc(volCap(v))})</option>`;
  const v = dialog("Create FlashCopy", `<div class="form">
      <label>Source volumes:</label><span><select name="src">${vols.map(opt).join("")}</select> to <select name="srcend">${vols.map(opt).join("")}</select></span>
      <label>First target volume:</label><select name="tgt">${vols.map(opt).join("")}</select>
      <span class="hint">Each source in the range is copied to the next target in order (the targets must exist, be of the same type and at least as large).</span>
      <label>Options:</label><span>
        <label style="font-weight:normal"><input type="checkbox" name="record"> Incremental (record changes; allows Resynchronize and Reverse)</label><br>
        <label style="font-weight:normal"><input type="checkbox" name="persist"> Persistent (keep the relationship after the copy)</label><br>
        <label style="font-weight:normal"><input type="checkbox" name="tgtinhibit"> Inhibit writes to the targets</label></span>
      <label>Sequence number:</label><input type="text" name="seq" placeholder="optional" maxlength="8">
    </div><div class="pv muted" style="margin-top:8px"></div>`,
    [["Create", () => {
      const pairs = flashPairs(v);
      if (!pairs.length) throw new Error("Choose the source and target volumes.");
      const flags = ["record", "persist", "tgtinhibit"].filter((f) => val(v, f)).map((f) => `-${f}`).join(" ");
      runTask("Create FlashCopy", [`mkflash ${flags}${val(v, "seq") ? ` -seqnum ${val(v, "seq")}` : ""} ${pairs.join(" ")}`]);
    }], ["Cancel", null, true]]);
  const upd = () => {
    const pairs = flashPairs(v);
    $(".pv", v).textContent = pairs.length ? `Pairs: ${pairs.join(", ")}` : "The last source comes before the first.";
  };
  v.querySelectorAll("select,input").forEach((e) => (e.onchange = upd));
  upd();
}
function flashPairs(v) {
  const ids = S.volumes.filter((x) => x.kind !== "alias").map((x) => x.id);
  const a = ids.indexOf(val(v, "src")), b = ids.indexOf(val(v, "srcend")), t = ids.indexOf(val(v, "tgt"));
  if (a < 0 || b < a || t < 0) return [];
  return ids.slice(a, b + 1).map((s, i) => `${s}:${ids[t + i] || "?"}`);
}

PAGES.mirror = (p) => {
  p.innerHTML = `<h3>Remote Mirror and Copy</h3><p class="muted" style="margin-top:-4px">Metro Mirror (synchronous) and Global Copy to another storage console. A path says how to reach it: its address and the key of a <b>HERC-SE Remote Mirror</b> host connection made there for this storage system.</p><h4>Paths</h4>`;
  grid(p, {
    cols: [{ h: "Source LSS", k: "srclss" }, { h: "Target LSS", k: "tgtlss" }, { h: "Remote storage system", k: "remotedev" },
      { h: "Remote WWNN", k: "wwnn" }, { h: "Ports", text: (x) => x.ports.join(", ") }, { h: "Remote console", k: "url" }],
    rows: S.pprc_paths, key: (x) => x.id, filter: false, empty: "No paths",
    toolbar: [["&#x2795; Create Path", createPath, can(...LOGIC)]],
    actions: (sel) => [["Create path", createPath, can(...LOGIC)],
      ["Remove", () => confirmTask(`Remove path ${sel[0].srclss}:${sel[0].tgtlss} to ${sel[0].remotedev}?`, "Remove path",
        [`rmpprcpath -quiet -remotedev ${sel[0].remotedev} ${sel[0].srclss}:${sel[0].tgtlss}`]), can(...LOGIC) && sel.length === 1]],
  });
  const h = document.createElement("h4");
  h.textContent = "Volume pairs";
  p.appendChild(h);
  const rows = S.pprc.map((x) => ({ ...x, role: "Primary" })).concat(S.pprc_secondary.map((x) => ({
    id: `${String(x.primary).split("/").pop()}:${x.id}`, source: String(x.primary).split("/").pop(), target: x.id, role: "Secondary",
    state: x.state, reason: "-", type: x.type, remotedev: String(x.primary).split("/")[0] })));
  const tname = { mmir: "Metro Mirror", gcp: "Global Copy" };
  grid(p, {
    cols: [{ h: "Pair", k: "id" }, { h: "This system is", k: "role" }, { h: "Type", text: (x) => tname[x.type] || "-" },
      { h: "State", html: (x) => (/Full Duplex/.test(x.state) ? `<span class="ok">${esc(x.state)}</span>` : /Suspended/.test(x.state) ? `<span class="warn">${esc(x.state)}</span>` : esc(x.state)) },
      { h: "Reason", text: (x) => x.reason || "-" }, { h: "Remote storage system", k: "remotedev" }],
    rows, key: (x) => x.id, empty: "No pairs",
    toolbar: [["&#x2795; Create Pairs", createPairs, can(...LOGIC) && S.pprc_paths.length > 0]],
    actions: (sel) => {
      const prim = sel.filter((x) => x.role === "Primary"), sec = sel.filter((x) => x.role === "Secondary");
      const dev = sel[0]?.remotedev;
      return [["Create pairs", createPairs, can(...LOGIC) && S.pprc_paths.length > 0], "-",
        ["Suspend", () => runTask("Suspend pairs", [`pausepprc -remotedev ${dev} ${prim.map((x) => x.id).join(" ")}`]),
          can(...LOGIC) && prim.length === sel.length && sel.length > 0 && prim.every((x) => x.state === "Full Duplex")],
        ["Resume (copy again)", () => runTask("Resume pairs", [`resumepprc -remotedev ${dev} ${prim.map((x) => x.id).join(" ")}`]),
          can(...LOGIC) && prim.length === sel.length && sel.length > 0 && prim.every((x) => x.state === "Suspended")],
        ["Remove pairs", () => confirmTask(`Remove pairs ${prim.map((x) => x.id).join(", ")}? Both volumes keep their data.`, "Remove pairs",
          [`rmpprc -quiet -remotedev ${dev} ${prim.map((x) => x.id).join(" ")}`]), can(...LOGIC) && prim.length === sel.length && sel.length > 0],
        "-",
        ["Freeze (consistency group)", () => confirmTask(`Suspend the pairs of LSS pair(s) ${[...new Set(prim.map((x) => `${x.source.slice(0, 2)}:${x.target.slice(0, 2)}`))].join(", ")} and hold their hosts' I/O until Unfreeze (or 60 seconds)?`,
          "Freeze", [`freezepprc -remotedev ${dev} ${[...new Set(prim.map((x) => `${x.source.slice(0, 2)}:${x.target.slice(0, 2)}`))].join(" ")}`]),
          can(...LOGIC) && prim.length === sel.length && sel.length > 0],
        ["Unfreeze", () => runTask("Unfreeze", [`unfreezepprc -remotedev ${dev} ${[...new Set(prim.map((x) => `${x.source.slice(0, 2)}:${x.target.slice(0, 2)}`))].join(" ")}`]),
          can(...LOGIC) && prim.length === sel.length && sel.length > 0 && prim.some((x) => x.reason === "Freeze")],
        "-",
        ["Failover (make the targets usable here)", () => confirmTask(`Make ${sec.map((x) => x.target).join(", ")} usable by this storage system's hosts? Do it when the primary is lost, or to test the secondary.`,
          "Failover", [`failoverpprc -remotedev ${dev} -type ${sec[0].type || "mmir"} ${sec.map((x) => `${x.target}:${x.source}`).join(" ")}`]),
          can(...LOGIC) && sec.length === sel.length && sel.length > 0 && sec.every((x) => x.state === "Target Full Duplex")],
        ["Failback (copy these volumes to the other storage system)", () => confirmTask(`Make ${sec.map((x) => x.target).join(", ")} primaries again and copy them onto ${sec.map((x) => x.source).join(", ")} of ${dev}? This storage system needs a path to it.`,
          "Failback", [`failbackpprc -remotedev ${dev} -type ${sec[0].type || "mmir"} ${sec.map((x) => `${x.target}:${x.source}`).join(" ")}`]),
          can(...LOGIC) && sec.length === sel.length && sel.length > 0 && sec.every((x) => /Suspended \(Host Source\)/.test(x.state))]];
    },
  });
};

function createPath() {
  const lss = S.lcus.map((l) => l.id).concat(S.lss_fb.map((l) => l.id));
  dialog("Create Path", `<div class="form">
      <label>Source LSS:</label><select name="src">${lss.map((l) => `<option>${l}</option>`).join("")}</select>
      <label>Target LSS:</label><input type="text" name="tgt" maxlength="2" placeholder="for example 80">
      <label>Remote storage image:</label><input type="text" name="dev" placeholder="IBM.2107-75xxxxx" value="">
      <span class="hint">This storage image (${esc(S.system.image_id)}) for a path between two of its own LSSs: then no console or key is needed.</span>
      <label>Remote WWNN:</label><input type="text" name="wwnn" placeholder="optional, checked when given">
      <label>Remote console:</label><input type="text" name="url" value="http://">
      <label>Attachment key:</label><input type="password" name="key">
      <span class="hint">The key of a host connection of type HERC-SE Remote Mirror on the remote storage console.</span>
      <label>Certificate (SHA-256):</label><input type="text" name="fp" placeholder="for https://: blank takes the one it shows">
      <label>Consistency group:</label><label><input type="checkbox" name="cg"> Freeze all of the path's pairs when one is suspended by an error</label>
      <label>Ports:</label><input type="text" name="ports" value="I0100:I0100"></div>`,
    [["Create", (v) => {
      const local = val(v, "dev").toUpperCase() === S.system.image_id.toUpperCase();
      const remote = local ? "" : ` -remoteurl ${val(v, "url")} -remotekey ${val(v, "key")}${val(v, "fp") ? ` -remotefingerprint ${val(v, "fp")}` : ""}`;
      const cg = val(v, "cg") ? " -consistgrp" : "";
      runTask("Create Path", [`mkpprcpath -remotedev ${val(v, "dev")}${val(v, "wwnn") ? ` -remotewwnn ${val(v, "wwnn")}` : ""} -srclss ${val(v, "src")} -tgtlss ${val(v, "tgt") || val(v, "src")}${remote}${cg} ${val(v, "ports")}`]);
    }], ["Cancel", null, true]]);
}

function createPairs() {
  const vols = S.volumes.filter((v) => v.kind !== "alias");
  const devs = [...new Set(S.pprc_paths.map((x) => x.remotedev))];
  dialog("Create Pairs", `<div class="tiles"><fieldset><legend>Type</legend>
      <label class="tile on" style="height:auto;padding:8px"><input type="radio" name="type" value="mmir" checked> Metro Mirror<br><small class="muted">synchronous</small></label>
      <label class="tile" style="height:auto;padding:8px"><input type="radio" name="type" value="gcp"> Global Copy<br><small class="muted">asynchronous</small></label></fieldset></div>
    <div class="form"><label>Remote storage image:</label><select name="dev">${devs.map((d) => `<option>${d}</option>`).join("")}</select>
      <label>Source volumes:</label><span><select name="src">${vols.map((v) => `<option>${v.id}</option>`).join("")}</select> to <select name="srcend">${vols.map((v) => `<option>${v.id}</option>`).join("")}</select></span>
      <label>First target volume:</label><input type="text" name="tgt" maxlength="4" placeholder="the remote volume ID, for example 8000">
      <span class="hint">Each source is paired with the next remote volume in order. The remote volumes must exist and be at least as large; while they are targets, the remote system's hosts cannot use them.</span></div>`,
    [["Create", (v) => {
      const ids = vols.map((x) => x.id), a = ids.indexOf(val(v, "src")), b = ids.indexOf(val(v, "srcend"));
      const t0 = parseInt(val(v, "tgt"), 16);
      if (a < 0 || b < a || Number.isNaN(t0)) throw new Error("Choose the source volumes and the first target volume.");
      const pairs = ids.slice(a, b + 1).map((s, i) => `${s}:${(t0 + i).toString(16).toUpperCase().padStart(4, "0")}`);
      const type = v.querySelector("[name=type]:checked").value;
      runTask("Create Pairs", [`mkpprc -remotedev ${val(v, "dev")} -type ${type} ${pairs.join(" ")}`]);
    }], ["Cancel", null, true]]);
}

// --- access

PAGES.users = (p) => {
  p.innerHTML = `<h3>Users</h3>`;
  if (!S.users.length) { p.innerHTML += `<p class="muted">Your role does not show the users.</p>`; return; }
  const roleName = (g) => S.roles.find((r) => r.id === g)?.name || g;
  grid(p, {
    cols: [{ h: "Name", k: "name" }, { h: "Role", text: (u) => u.groups.map(roleName).join(", ") }, { h: "State", html: (u) => (u.state === "locked" ? `<span class="bad">Locked</span>` : "Active") },
      { h: "Last logon", text: (u) => when(u.last_login), sort: (u) => u.last_login || 0 }],
    rows: S.users, key: (u) => u.name,
    toolbar: [["&#x2795; Create User", createUser, can(...USERS)]],
    actions: (sel) => [["Create user", createUser, can(...USERS)], "-",
      ["Modify role...", () => modifyRole(sel[0]), can(...USERS) && sel.length === 1],
      ["Reset password...", () => resetPassword(sel[0]), can(...USERS) && sel.length === 1],
      ["Lock", () => runTask("Lock user", [`chuser -lock ${sel[0].name}`]), can(...USERS) && sel.length === 1 && sel[0].state !== "locked" && sel[0].name !== S.me.user],
      ["Unlock", () => runTask("Unlock user", [`chuser -unlock ${sel[0].name}`]), can(...USERS) && sel.length === 1 && sel[0].state === "locked"],
      ["Delete", () => confirmTask(`Delete user ${sel[0].name}?`, "Delete user", [`rmuser -quiet ${sel[0].name}`]), can(...USERS) && sel.length === 1 && sel[0].name !== S.me.user]],
  });
};
const roleSelect = (cur) => `<select name="role">${S.roles.map((r) => `<option value="${r.id}" ${r.id === cur ? "selected" : ""}>${esc(r.name)}</option>`).join("")}</select>`;
function createUser() {
  dialog("Create User", `<div class="form"><label>User name:</label><input type="text" name="name" maxlength="16"><label>Role:</label>${roleSelect("monitor")}
     <label>Password:</label><input type="password" name="pw"><label>Confirm password:</label><input type="password" name="pw2">
     <span class="hint">At least 8 characters, with letters and a digit. The user chooses a new password at the first logon.</span></div>`,
    [["Create", (v) => {
      if (val(v, "pw") !== val(v, "pw2")) throw new Error("The passwords do not match.");
      runTask("Create User", [`mkuser -pw "${val(v, "pw")}" -group ${val(v, "role")} ${val(v, "name")}`]);
    }], ["Cancel", null, true]]);
}
function modifyRole(u) {
  dialog(`Modify role of ${u.name}`, `<div class="form"><label>Role:</label>${roleSelect(u.groups[0])}</div>`,
    [["Modify", (v) => { runTask("Modify role", [`chuser -group ${val(v, "role")} ${u.name}`]); }], ["Cancel", null, true]]);
}
function resetPassword(u) {
  dialog(`Reset password of ${u.name}`, `<div class="form"><label>New password:</label><input type="password" name="pw"><label>Confirm:</label><input type="password" name="pw2">
     <span class="hint">The user chooses a new password at the next logon.</span></div>`,
    [["Reset", (v) => {
      if (val(v, "pw") !== val(v, "pw2")) throw new Error("The passwords do not match.");
      runTask("Reset password", [`chuser -pw "${val(v, "pw")}" ${u.name}`]);
    }], ["Cancel", null, true]]);
}
function modifyPassword() {
  dialog("Modify password", `<div class="form"><label>Current password:</label><input type="password" name="old"><label>New password:</label><input type="password" name="new">
     <label>Confirm:</label><input type="password" name="new2"></div>`,
    [["Modify", async (v) => {
      if (val(v, "new") !== val(v, "new2")) throw new Error("The passwords do not match.");
      await api("/api/password", { body: { old: val(v, "old"), new: val(v, "new") } });
      dialog("Modify password", "<p>Your password was changed.</p>", [["Close", null]]);
    }], ["Cancel", null, true]]);
}
PAGES.roles = (p) => {
  p.innerHTML = `<h3>Roles</h3>`;
  const what = { admin: "Everything, including users and the system's name", op_storage: "Arrays, pools, FC ports, and what a logical operator may do",
    op_volume: "LCUs, volumes, volume groups and hosts", op_copy_services: "Look at the configuration", service: "Look at the configuration",
    monitor: "Look at the configuration and the users", secadmin: "Users; look at the configuration", no_access: "Nothing (cannot log on)" };
  grid(p, { cols: [{ h: "Role", k: "name" }, { h: "DSCLI group", k: "id" }, { h: "May", text: (r) => what[r.id] },
    { h: "Users", num: true, text: (r) => S.users.filter((u) => u.groups.includes(r.id)).length }], rows: S.roles, key: (r) => r.id, filter: false, multi: false });
};

// --- settings

PAGES.fcports = (p) => {
  p.innerHTML = `<h3>Network &#x203A; Fibre Channel Ports</h3>`;
  grid(p, {
    cols: [{ h: "ID", k: "id" }, { h: "State", html: (x) => `<span class="ok">&#x2714;</span> ${esc(x.state)}` }, { h: "Protocol", k: "topo" }, { h: "WWPN", k: "wwpn" },
      { h: "Location", text: (x) => `I/O enclosure ${+x.id[2] + 1}, adapter ${x.id[3]}, port ${x.id[4]}` }],
    rows: S.ioports, key: (x) => x.id,
    actions: (sel) => [["Modify Fibre Channel Port Protocols...", () => modifyProtocol(sel), can(...PHYS) && sel.length > 0], ["Properties", () => propsDialog(`Port ${sel[0].id}`,
      [["ID", sel[0].id], ["WWPN", sel[0].wwpn], ["Protocol", sel[0].topo], ["Speed", "16 Gb/s"], ["State", sel[0].state]]), sel.length === 1]],
  });
};
function modifyProtocol(sel) {
  dialog(`Modify protocol of ${sel.length} port(s)`, `<div class="form"><label>Protocol:</label><select name="t"><option value="ficon">FICON</option><option value="scsifcp">SCSI FCP</option><option value="fcal">FC-AL</option></select></div>`,
    [["Modify", (v) => { runTask("Modify Fibre Channel Port Protocols", [`setioport -topology ${val(v, "t")} ${sel.map((x) => x.id).join(" ")}`]); }], ["Cancel", null, true]]);
}
PAGES.sysset = (p) => {
  const s = S.system;
  p.innerHTML = `<h3>System</h3><div style="display:grid;grid-template-columns:1fr 1fr;gap:20px">
    <div><h4>Properties</h4><dl class="props">${[["Name", s.name], ["Description", s.desc || "-"], ["Storage image", s.image_id], ["Machine type-model", s.mtm],
      ["Serial number", s.serial], ["WWNN", s.wwnn], ["Signature", s.signature], ["Code level (LMC)", s.lmc], ["Bundle", s.bundle], ["DSCLI", s.dscli], ["Installed", when(s.installed)]]
      .map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("")}</dl>
      <p><button class="btn rn" ${can(...ADMIN) ? "" : "disabled"}>Rename...</button></p></div>
    <div><h4>Licensed Functions</h4><table class="grid"><thead><tr><th>Function</th><th>State</th></tr></thead><tbody>
      ${s.licensed.map((f) => `<tr><td>${esc(f)}</td><td class="ok">&#x2714; Activated</td></tr>`).join("")}</tbody></table></div></div>`;
  $(".rn", p).onclick = () => dialog("Rename the storage system", `<div class="form"><label>Name:</label><input type="text" name="name" value="${esc(s.name)}" maxlength="16">
      <label>Description:</label><input type="text" name="desc" value="${esc(s.desc)}"></div>`,
    [["Rename", (v) => { runTask("Rename", [`chsi -name "${val(v, "name")}" -desc "${val(v, "desc")}" ${s.image_id}`], () => buildChrome()); }], ["Cancel", null, true]]);
};
PAGES.devservers = (p) => {
  p.innerHTML = `<h3>Device Servers</h3><p class="muted" style="margin-top:-4px">Each LCU (and each LSS of FB volumes) is served by its own Hercules process, which owns its volumes' files. It listens on this server's loopback interface only; hosts reach it through the attachment tunnels.</p>`;
  grid(p, {
    cols: [{ h: "LSS", k: "lss" }, { h: "State", html: (s) => (s.running ? `<span class="ok">&#x2714; Running</span>` : `<span class="bad">&#x2716; Stopped</span>`) },
      { h: "Port", text: (s) => s.port || "-" }, { h: "Volumes", num: true, text: (s) => s.volumes.length }, { h: "Started", text: (s) => when(s.started) }],
    rows: S.servers, key: (s) => s.lss, filter: false,
    actions: (sel) => [["Show log", () => dialog(`Device server of LSS ${sel[0].lss}`, `<pre class="mono" style="max-height:360px;overflow:auto;background:#fff;border:1px solid #ccc;padding:6px">${esc(sel[0].log.join("\n"))}</pre>`, [["Close", null]]), sel.length === 1]],
  });
};
PAGES.prefs = (p) => {
  const s = S.system;
  p.innerHTML = `<h3>GUI Preferences</h3><div class="form" style="max-width:640px">
    <label>Login message:</label><textarea name="msg" rows="4" ${can(...ADMIN) ? "" : "disabled"}>${esc(s.login_message)}</textarea>
    <span class="hint">Shown on the logon page.</span>
    <label>Log out after:</label><span><input type="number" name="min" min="5" max="1440" value="${s.logout_minutes}" style="min-width:90px" ${can(...ADMIN) ? "" : "disabled"}> minutes without activity</span>
    <span></span><span><button class="btn sv" ${can(...ADMIN) ? "" : "disabled"}>Save</button> <span class="res"></span></span>
    <label>Backup:</label><span><button class="btn bk" ${can(...ADMIN) ? "" : "disabled"}>Download Backup</button></span>
    <span></span><span class="hint">The console's configuration: users, pools, volume definitions, hosts and their attachment keys (not the volumes' contents). Restore it with storage.sh --restore FILE while the console is stopped. It holds password hashes and keys: keep it safe.</span></div>`;
  $(".bk", p).onclick = () => { location.href = "/api/backup"; };
  $(".sv", p).onclick = async () => {
    try {
      await api("/api/settings", { method: "PUT", body: { login_message: $("[name=msg]", p).value, logout_minutes: +$("[name=min]", p).value } });
      $(".res", p).innerHTML = `<span class="ok">Saved.</span>`;
    } catch (x) { $(".res", p).innerHTML = `<span class="bad">${esc(x.message)}</span>`; }
  };
};

// ------------------------------------------------------------- setup wizard

function setupWizard() {
  let step = 0;
  const steps = ["Welcome", "System Name", "Licensed Functions", "Summary"];
  const data = { name: S.system.name };
  const v = dialog("System Setup", `<div style="display:flex;gap:18px"><ol class="steps" style="margin:0;padding-left:18px;min-width:150px;color:#777"></ol><div class="pane" style="min-width:420px"></div></div>`,
    [["Back", () => { if (step > 0) step--; draw(); return false; }, true], ["Next", async () => {
      if (step === 1) {
        data.name = val(v, "name");
        if (!data.name) throw new Error("Give the system a name.");
      }
      if (step < steps.length - 1) { step++; draw(); return false; }
      const cmds = data.name !== S.system.name ? [`chsi -name "${data.name}" ${S.system.image_id}`] : [];
      await api("/api/settings", { method: "PUT", body: { setup_done: true } });
      if (cmds.length) await runTask("System Setup", cmds);
      await refresh();
      buildChrome();
      show("system");
    }]]);
  const nextBtn = v.querySelectorAll(".ft .btn")[1];
  function draw() {
    $(".steps", v).innerHTML = steps.map((s, i) => `<li style="${i === step ? "color:#000;font-weight:bold" : ""}">${s}</li>`).join("");
    nextBtn.textContent = step === steps.length - 1 ? "Finish" : "Next";
    const pane = $(".pane", v);
    if (step === 0) pane.innerHTML = `<h3>Welcome</h3><p>This wizard sets up the storage system <b>${esc(S.system.image_id)}</b>.</p>
      <p>Then create pools (<b>Pools &#x203A; Arrays by Pool &#x203A; Create Pool Pair</b>), volumes, and the hosts that may use them.</p>`;
    if (step === 1) pane.innerHTML = `<h3>System Name</h3><div class="form"><label>System name:</label><input type="text" name="name" value="${esc(data.name)}" maxlength="16"></div>
      <p class="muted">The serial number is ${esc(S.system.serial)}; the name is shown in the title bar and on the logon page.</p>`;
    if (step === 2) pane.innerHTML = `<h3>Licensed Functions</h3><p>These functions are activated on this storage system:</p>
      <ul>${S.system.licensed.map((f) => `<li>${esc(f)}</li>`).join("")}</ul>`;
    if (step === 3) pane.innerHTML = `<h3>Summary</h3><dl class="props"><dt>System name</dt><dd>${esc(data.name)}</dd><dt>Storage image</dt><dd>${esc(S.system.image_id)}</dd>
      <dt>Licensed functions</dt><dd>${S.system.licensed.length} activated</dd></dl>`;
  }
  draw();
}

function about() {
  propsDialog("About", [["Product", `${S.system.label} Storage Management (HERC-SE)`], ["Storage image", S.system.image_id], ["Machine type-model", S.system.mtm],
    ["Code level", S.system.lmc], ["DSCLI", S.system.dscli]],
  `<p class="muted" style="margin-top:12px">A HERC-SE console modelled on the DS8880 Storage Management GUI. Volumes are Hercules DASD images; each extent pool is a directory on the storage server.</p>`);
}

// ------------------------------------------------------------- embedded DSCLI

function openDscli(initial) {
  let pane = $("#dsclipane");
  if (!pane) {
    pane = document.createElement("div");
    pane.id = "dsclipane";
    pane.innerHTML = `<div class="hd"><b>DSCLI</b><span title="Close">&#x2715;</span></div><pre></pre><div class="in"><b>dscli&gt;</b><input spellcheck="false" autocomplete="off"></div>`;
    document.body.appendChild(pane);
    const pre = $("pre", pane), inp = $("input", pane);
    const hist = [];
    let hi = 0, pending = null;
    pre.textContent = `DS CLI ${S.system.dscli} on ${S.system.image_id}. Enter help for the commands.\n`;
    $(".hd span", pane).onclick = () => pane.remove();
    const say = (t) => { pre.textContent += t + (t.endsWith("\n") ? "" : "\n"); pre.scrollTop = pre.scrollHeight; };
    pane._run = async (line) => {
      if (pending) {
        const q = pending;
        pending = null;
        say(`${line}`);
        if (/^y(es)?$/i.test(line.trim())) {
          const r = await api("/api/dscli", { body: { command: q, confirmed: true } });
          say(r.output || "");
        }
        return;
      }
      say(`dscli> ${line}`);
      if (!line.trim()) return;
      if (/^(exit|quit)$/i.test(line.trim())) { pane.remove(); return; }
      hist.push(line);
      hi = hist.length;
      try {
        const r = await api("/api/dscli", { body: { command: line } });
        if (r.confirm) { pending = line; pre.textContent += r.confirm + " "; return; }
        say(r.output || "");
      } catch (x) { say(x.message); }
    };
    inp.onkeydown = (e) => {
      if (e.key === "Enter") { const l = inp.value; inp.value = ""; pane._run(l); }
      if (e.key === "ArrowUp" && hi > 0) { inp.value = hist[--hi]; e.preventDefault(); }
      if (e.key === "ArrowDown") { inp.value = hi < hist.length - 1 ? hist[++hi] : ""; hi = Math.min(hi + 1, hist.length); e.preventDefault(); }
    };
    let drag = null;
    $(".hd", pane).onmousedown = (e) => { drag = [e.clientX - pane.offsetLeft, e.clientY - pane.offsetTop]; };
    document.addEventListener("mousemove", (e) => { if (drag) { pane.style.left = `${e.clientX - drag[0]}px`; pane.style.top = `${e.clientY - drag[1]}px`; pane.style.right = "auto"; pane.style.bottom = "auto"; } });
    document.addEventListener("mouseup", () => (drag = null));
  }
  $("input", pane).focus();
  if (initial) pane._run(initial);
}

document.addEventListener("click", (e) => { if (!e.target.closest("#menu")) closeFlyouts(); });
start();
