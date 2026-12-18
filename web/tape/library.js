/* The physical tape library behind the cluster (TS7700T back end), after a
   TS4500 library GUI: System (the frames drawn with their slots, drives and
   I/O station), Cartridges, Drives, I/O Station, Settings and Events. State
   from /api/library/state, refreshed when the library says it changed
   (/api/events). Users of the tape library console log on; the library
   permission changes cartridges and drives, the settings permission the
   settings. The drawing is original. */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const when = (t) => (t ? new Date(t * 1000).toLocaleString() : "-");
const bytes = (n) => (n >= 1 << 30 ? `${(n / (1 << 30)).toFixed(2)} GiB` : n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MiB` : n >= 1024 ? `${(n / 1024).toFixed(1)} KiB` : `${n} B`);
let L = null, INFO = null, PAGE = "system", timer = null;
const SEL = new Set();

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
const can = (p) => L && L.me.can.includes(p);

// ------------------------------------------------------------ logon

async function start() {
  INFO = await api("/api/info", { anon: true });
  if (INFO.session && !INFO.session.must_change) return enter();
  logon();
}

function logon(message = "") {
  $("#shell").classList.add("hidden");
  const G = $("#logon");
  G.classList.remove("hidden");
  G.innerHTML = `<div class="box"><h1>Tape Library</h1><div class="s">The physical library behind ${esc(INFO.name)}</div>
    <form autocomplete="off"><label>User name</label><input type="text" name="user" autofocus><label>Password</label><input type="password" name="password">
    <button class="pri" type="submit">Log in</button><div class="err">${esc(message)}</div></form></div>`;
  const f = $("form", G);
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
  L = await api("/api/library/state");
  document.title = `${L.name} - Tape Library`;
  $("#logon").classList.add("hidden");
  $("#shell").classList.remove("hidden");
  listen();
  show(PAGE);
}
async function refresh() { L = await api("/api/library/state"); }

function listen() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/events`);
  ws.onmessage = () => {
    clearTimeout(timer);
    timer = setTimeout(async () => { if (!L || !$("#veil").classList.contains("hidden")) return; await refresh(); show(PAGE); }, 400);
  };
  ws.onclose = () => setTimeout(() => { if (L) listen(); }, 3000);
}

// ------------------------------------------------------------ chrome

const IC = (b) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6">${b}</svg>`;
const SIDE = [
  ["system", "System", IC(`<rect x="3" y="3" width="8" height="18"/><rect x="13" y="3" width="8" height="18"/><path d="M5 7h4M5 11h4M15 7h4M15 11h4"/>`)],
  ["cartridges", "Cartridges", IC(`<rect x="4" y="6" width="16" height="12" rx="1"/><path d="M8 6v12M4 10h4"/>`)],
  ["drives", "Drives", IC(`<rect x="3" y="7" width="18" height="10" rx="1"/><path d="M7 12h6"/><circle cx="17" cy="12" r="1"/>`)],
  ["io", "I/O Station", IC(`<path d="M4 4h16v16H4z"/><path d="M12 8v8M8 12l4 4 4-4"/>`)],
  ["settings", "Settings", IC(`<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1"/>`)],
  ["events", "Events", IC(`<path d="M5 4h14v16H5z"/><path d="M8 8h8M8 12h8M8 16h5"/>`)],
];

function show(page) {
  PAGE = page;
  const offline = L.drives.filter((d) => d.state !== "online").length;
  const health = !L.enabled ? ["off", "Back end off"] : offline === L.drives.length ? ["bad", "No drive online"] : offline ? ["warn", `${offline} drive(s) offline`] : ["", "Normal"];
  $("#side").innerHTML = SIDE.map(([k, t, i]) => `<div class="i ${k === page ? "on" : ""}" data-p="${k}" title="${t}">${i}<span>${t}</span></div>`).join("");
  $$("#side .i").forEach((el) => { el.onclick = () => { SEL.clear(); show(el.dataset.p); }; });
  $("#head").innerHTML = `<span class="n">${esc(L.name)}</span><span class="sub">serial ${esc(L.serial)} &middot; back end of cluster ${esc(L.cluster.name)} (${esc(L.cluster.library_id)})</span>
    <span class="sp"></span><span class="st"><span class="dot ${health[0]}"></span>${health[1]}</span><span class="sub">${esc(L.me.user)}</span><button id="out">Log out</button>`;
  $("#out").onclick = async () => { await api("/api/logout", { body: {}, anon: true }).catch(() => {}); L = null; logon("You are logged out."); };
  const sc = $("#body").scrollTop;
  PAGES[page]();
  $("#body").scrollTop = sc;
}

function dialog(title, html, buttons) {
  return new Promise((resolve) => {
    const V = $("#veil");
    V.innerHTML = `<div class="dlg"><div class="hd">${esc(title)}</div><div class="bd">${html}<div class="err"></div></div>
      <div class="ft">${buttons.map((b, i) => `<button data-i="${i}" class="${i === buttons.length - 1 && buttons.length > 1 ? "pri" : ""}">${esc(b[0])}</button>`).join("")}</div></div>`;
    V.classList.remove("hidden");
    const body = $(".bd", V);
    $$(".ft button", V).forEach((btn) => {
      btn.onclick = async () => {
        const b = buttons[+btn.dataset.i];
        if (b[1]) {
          try { await b[1](body); } catch (e) { $(".err", body).textContent = e.message; return; }
          await refresh();
        }
        V.classList.add("hidden");
        show(PAGE);
        resolve(b[0]);
      };
    });
  });
}
const denied = () => dialog("Not authorized", "<p>Your role does not allow this.</p>", [["Close"]]);
const row = (label, input) => `<div class="row"><label>${esc(label)}</label>${input}</div>`;

// ------------------------------------------------------------ the drawing

const COLOR = { empty: "#e4e6ea", scratch: "#8cbcf2", filling: "#1f6fd1", full: "#e0a100", drive: "#7b4fc9" };
function frames() {
  const per = L.slots_per_frame, cols = Math.ceil(per / 10);
  const bySlot = {};
  for (const c of L.cartridges) if (c.home) bySlot[c.home] = c;      // a cartridge in a drive keeps its home slot
  let out = "";
  for (let f = 0; f < L.frames; f++) {
    const w = 40 + cols * 26, base = f === 0;
    let s = `<rect x="2" y="2" width="${w - 4}" height="356" rx="3" fill="#2b2f36" stroke="#111"/>
      <text x="${w / 2}" y="18" fill="#cfd5dd" font-size="10" text-anchor="middle" font-family="Helvetica">${base ? "L" : "D"}-frame ${f + 1}</text>`;
    for (let c = 0; c < cols; c++) {
      for (let r = 0; r < 10; r++) {
        const k = c * 10 + r;
        if (k >= per) continue;
        const name = `F${f + 1}C${String(c + 1).padStart(2, "0")}R${String(r + 1).padStart(2, "0")}`;
        const cart = bySlot[name];
        const away = cart && cart.location.startsWith("Drive");
        const st = cart ? (away ? "drive" : cart.state) : "empty";
        s += `<rect class="s" x="${16 + c * 26}" y="${28 + r * 22}" width="22" height="18" fill="${COLOR[st] || COLOR.empty}" stroke="#555"
          data-tip="${esc(name)}: ${cart ? `${esc(cart.volser)} (${esc(cart.state)}, ${cart.volumes} volume(s)${away ? `, now in ${esc(cart.location)}` : ""})` : "empty"}"/>`;
      }
    }
    if (base) {
      // drives and the I/O station on the base frame
      L.drives.forEach((d, i) => {
        const fill = d.state !== "online" ? "#777" : d.cartridge ? COLOR.drive : "#4a525e";
        s += `<rect class="s" x="${16 + (i % 2) * ((w - 32) / 2)}" y="${258 + Math.floor(i / 2) * 22}" width="${(w - 40) / 2}" height="18" fill="${fill}" stroke="#111"
          data-tip="Drive ${i + 1}: ${esc(d.state)}${d.cartridge ? `, ${esc(d.cartridge)} loaded` : ", empty"}"/>`;
      });
      s += `<rect class="s" x="16" y="${258 + Math.ceil(L.drives.length / 2) * 22 + 4}" width="${w - 32}" height="20" fill="${L.io.length ? "#d97b2b" : "#3a4049"}" stroke="#111"
        data-tip="I/O station: ${L.io.length} of ${L.io_slots} slot(s) used"/>
        <text x="${w / 2}" y="${258 + Math.ceil(L.drives.length / 2) * 22 + 18}" fill="#fff" font-size="9" text-anchor="middle" font-family="Helvetica">I/O station</text>`;
    }
    out += `<svg width="${w}" height="360" viewBox="0 0 ${w} 360">${s}</svg>`;
  }
  return `<div class="frames">${out}</div><div class="legend">${Object.entries({ empty: "Empty slot", scratch: "Scratch", filling: "Filling", full: "Full", drive: "Loaded in a drive" })
    .map(([k, t]) => `<span style="--c:${COLOR[k]}">${t}</span>`).join("")}</div>`;
}
function tips() {
  const T = $("#tip");
  $$("[data-tip]").forEach((el) => {
    el.onmousemove = (e) => { T.textContent = el.dataset.tip; T.style.left = `${e.clientX + 12}px`; T.style.top = `${e.clientY + 12}px`; T.classList.remove("hidden"); };
    el.onmouseleave = () => T.classList.add("hidden");
  });
}

// ------------------------------------------------------------ pages

const PAGES = {};
const count = (st) => L.cartridges.filter((c) => c.state === st).length;

PAGES.system = () => {
  $("#body").innerHTML = `<h2>System</h2>
    ${L.enabled ? "" : `<div class="card warn">The back end is off: the cluster keeps every virtual volume in its cache. Turn it on in Settings.</div>`}
    <div class="tiles"><div class="tile"><div class="v">${L.frames}</div><div class="l">Frames</div></div>
      <div class="tile"><div class="v">${L.used_slots} / ${L.slots}</div><div class="l">Storage slots used</div></div>
      <div class="tile"><div class="v">${count("scratch")}</div><div class="l">Scratch cartridges</div></div>
      <div class="tile"><div class="v">${count("filling") + count("full")}</div><div class="l">Cartridges with data</div></div>
      <div class="tile"><div class="v">${L.drives.filter((d) => d.state === "online").length} / ${L.drives.length}</div><div class="l">Drives online</div></div>
      <div class="tile"><div class="v">${L.queue}</div><div class="l">Premigration queue</div></div>
      <div class="tile"><div class="v">${L.recalls}</div><div class="l">Recalls</div></div></div>
    <div class="card">${frames()}</div>
    <div class="card"><div class="kv"><span class="k">Tape partition in cache</span><span>${bytes(L.cache_in_partition)} of ${bytes(L.settings.partition_mib * 1048576)}
      <span class="meter"><i style="width:${Math.min(100, 100 * L.cache_in_partition / (L.settings.partition_mib * 1048576)).toFixed(1)}%"></i></span></span>
      <span class="k">Premigrations</span><span>${L.premigrations}</span><span class="k">Cartridge capacity</span><span>${L.settings.capacity_mib} MiB</span></div></div>`;
  tips();
};

PAGES.cartridges = () => {
  for (const v of [...SEL]) if (!L.cartridges.find((c) => c.volser === v)) SEL.delete(v);
  $("#body").innerHTML = `<h2>Cartridges</h2><div class="bar">
      <button id="ej" ${SEL.size ? "" : "disabled"}>Eject</button><button id="rc" ${SEL.size === 1 ? "" : "disabled"}>Reclaim</button>
      <span class="sp"></span><span class="sub">${L.cartridges.length} cartridge(s) &middot; ${SEL.size} selected</span></div>
    <table class="t" id="ct"><thead><tr><th>Volume serial</th><th>Media</th><th>Pool</th><th>State</th><th>Location</th><th>Virtual volumes</th>
      <th>Active data</th><th>Used</th><th>Mounts</th><th>Inserted</th></tr></thead><tbody>
    ${L.cartridges.map((c) => `<tr data-v="${c.volser}" class="${SEL.has(c.volser) ? "sel" : ""}"><td class="mono">${c.volser}</td><td>${c.media}</td><td>${c.pool}</td>
      <td class="${c.state === "full" ? "warn" : c.state === "ejected" ? "bad" : ""}">${c.state}</td><td>${esc(c.location)}</td><td>${c.volumes}</td>
      <td>${bytes(c.active)} (${c.active_pct}%)</td><td><span class="meter"><i class="${c.state === "full" ? "full" : ""}" style="width:${Math.min(100, c.used_pct)}%"></i></span> ${c.used_pct}%</td>
      <td>${c.mounts}</td><td>${when(c.inserted)}</td></tr>`).join("") || `<tr><td colspan="10">No cartridges. Insert some at the I/O station.</td></tr>`}</tbody></table>`;
  $$("#ct tbody tr[data-v]").forEach((tr) => {
    tr.onclick = (e) => { if (!e.ctrlKey && !e.metaKey) SEL.clear(); SEL.has(tr.dataset.v) && (e.ctrlKey || e.metaKey) ? SEL.delete(tr.dataset.v) : SEL.add(tr.dataset.v); show(PAGE); };
  });
  $("#ej").onclick = () => (can("library") ? dialog("Eject cartridges", `<p>Move ${SEL.size} cartridge(s) to the I/O station: ${[...SEL].map(esc).join(", ")}?
      Cartridges holding virtual volumes must be reclaimed first.</p>`, [["Cancel"], ["Eject", () => api("/api/library/eject", { body: { volsers: [...SEL] } })]]) : denied());
  $("#rc").onclick = () => (can("library") ? dialog("Reclaim cartridge", `<p>Copy the active virtual volumes of ${esc([...SEL][0])} to other cartridges and make it scratch?</p>`,
    [["Cancel"], ["Reclaim", () => api(`/api/library/cartridges/${[...SEL][0]}/reclaim`, { body: {} })]]) : denied());
};

PAGES.drives = () => {
  $("#body").innerHTML = `<h2>Drives</h2><table class="t" id="dt"><thead><tr><th>Drive</th><th>Location</th><th>Type</th><th>Serial</th><th>State</th>
      <th>Cartridge</th><th>Mounts</th><th>Last used</th><th></th></tr></thead><tbody>
    ${L.drives.map((d) => `<tr><td>${d.name}</td><td>${esc(d.location)}</td><td>${esc(d.type)}</td><td class="mono">${esc(d.serial)}</td>
      <td class="${d.state === "online" ? "ok" : "bad"}"><span class="dot ${d.state === "online" ? "" : "off"}"></span> ${d.state}</td>
      <td class="mono">${esc(d.cartridge || "")}</td><td>${d.mounts}</td><td>${when(d.last)}</td>
      <td><button data-d="${d.id}" data-s="${d.state === "online" ? "offline" : "online"}">${d.state === "online" ? "Take Offline" : "Bring Online"}</button></td></tr>`).join("")}</tbody></table>`;
  $$("#dt button[data-d]").forEach((b) => {
    b.onclick = () => (can("library") ? dialog(b.textContent, `<p>${b.dataset.s === "offline" ? "Take" : "Bring"} drive ${+b.dataset.d + 1} ${b.dataset.s}?
      ${b.dataset.s === "offline" ? "Its cartridge goes back to its slot; with no drive online, premigrations wait and recalls fail." : ""}</p>`,
    [["Cancel"], [b.textContent, () => api(`/api/library/drives/${b.dataset.d}`, { method: "PUT", body: { state: b.dataset.s } })]]) : denied());
  });
};

PAGES.io = () => {
  $("#body").innerHTML = `<h2>I/O Station</h2>
    <div class="card"><p>Insert: put cartridges in the I/O station, then close the door; the library inventories them into free slots as scratch cartridges.
      Eject (Cartridges page) moves cartridges here; remove them to take them out of the library.</p>
    <div class="bar"><button class="pri" id="ins">Insert Cartridges...</button><button id="close" ${L.io.some((x) => x.state === "new") ? "" : "disabled"}>Close Door (Inventory)</button>
      <button id="rem" ${L.io.length ? "" : "disabled"}>Remove from I/O Station</button></div></div>
    <table class="t" id="it"><thead><tr><th>Slot</th><th>Cartridge</th><th>State</th></tr></thead><tbody>
    ${Array.from({ length: L.io_slots }, (_, i) => L.io[i]).map((x, i) => `<tr><td>I/O ${i + 1}</td><td class="mono">${esc(x ? x.volser : "")}</td>
      <td>${x ? (x.state === "new" ? "Inserted, not inventoried" : x.state === "ejected" ? "Ejected" : esc(x.state)) : "Empty"}</td></tr>`).join("")}</tbody></table>`;
  $("#ins").onclick = () => (can("library") ? dialog("Insert Cartridges", `${row("First volume serial", `<input name="f" maxlength="6" placeholder="JE0001">`)}
      ${row("Number of cartridges", `<input name="n" type="number" min="1" value="1">`)}
      ${row("Media", `<select name="m">${Object.entries(L.media).map(([k, t]) => `<option value="${k}">${esc(t)}</option>`).join("")}</select>`)}`,
  [["Cancel"], ["Insert", (b) => api("/api/library/io/insert", { body: { first: $("[name=f]", b).value.trim(), count: +$("[name=n]", b).value, media: $("[name=m]", b).value } })]]) : denied());
  $("#close").onclick = async () => { if (!can("library")) return denied(); try { await api("/api/library/io/close", { body: {} }); } catch (e) { alert(e.message); } await refresh(); show(PAGE); };
  $("#rem").onclick = () => (can("library") ? dialog("Remove from I/O Station", `<p>Take the ${L.io.length} cartridge(s) out of the I/O station? Ejected cartridges leave the library.</p>`,
    [["Cancel"], ["Remove", () => api("/api/library/io/remove", { body: {} })]]) : denied());
};

PAGES.settings = () => {
  const s = L.settings;
  $("#body").innerHTML = `<h2>Settings</h2><div class="card">
    ${row("Back end (TS7700T tape attach)", `<label><input type="checkbox" name="en" ${L.enabled ? "checked" : ""}> On</label>`)}
    ${row("Frames", `<input type="number" name="fr" min="1" max="18" value="${L.frames}">`)}
    ${row("Cartridge capacity (MiB)", `<input type="number" name="cap" min="1" value="${s.capacity_mib}">`)}
    ${row("Tape partition size in cache (MiB)", `<input type="number" name="part" min="1" value="${s.partition_mib}">`)}
    ${row("Premigration delay (seconds)", `<input type="number" name="del" min="0" value="${s.premigrate_delay}">`)}
    ${row("Reclaim threshold (% active data)", `<input type="number" name="rec" min="0" max="95" value="${L.pools[0].reclaim_pct}">`)}
    <p class="sub">Volumes premigrate to cartridges when their storage class's tape partition is CP1-CP7 (the default); CP0 keeps them in the cache only.
      When the tape partition holds more than its size, the least recently used premigrated volumes are migrated (removed from the cache);
      a mount recalls them. Full cartridges whose active data is under the reclaim threshold are reclaimed.</p>
    <div class="bar"><button class="pri" id="save">Save</button></div><div class="err" id="serr"></div></div>`;
  $("#save").onclick = async () => {
    if (!can("settings")) return denied();
    try {
      await api("/api/library/settings", { method: "PUT", body: { enabled: $("[name=en]").checked, frames: +$("[name=fr]").value, capacity_mib: +$("[name=cap]").value,
        partition_mib: +$("[name=part]").value, premigrate_delay: +$("[name=del]").value, reclaim_pct: +$("[name=rec]").value } });
      await refresh();
      show(PAGE);
      $("#serr").className = "ok";
      $("#serr").textContent = "Saved.";
    } catch (e) { $("#serr").className = "err"; $("#serr").textContent = e.message; }
  };
};

PAGES.events = () => {
  $("#body").innerHTML = `<h2>Events</h2><table class="t"><thead><tr><th>Time</th><th>Severity</th><th>User</th><th>Event</th></tr></thead><tbody>
    ${L.events.slice().reverse().map((e) => `<tr><td>${when(e.time)}</td><td class="${e.severity === "info" ? "" : e.severity === "warning" ? "warn" : "bad"}">${esc(e.severity)}</td>
      <td>${esc(e.user || "")}</td><td style="white-space:normal">${esc(e.text)}</td></tr>`).join("") || `<tr><td colspan="4">None.</td></tr>`}</tbody></table>`;
};

start().catch((e) => { document.body.textContent = e.message; });
