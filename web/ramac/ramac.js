/* RAMAC 2 Array Subsystem operator console (HERC-SE): the console of a
   storage console set up as a RAMAC 2 Array (storage.sh --model ramac2).
   A 3270-style display of 24 rows by 80 columns: menus with an option
   field, panels with input fields, a command line, Enter and the PF keys
   (F1 help, F3 end, F7/F8 scroll, F12 cancel). The panels are in the style
   of the period; they are not a copy of the RAMAC's own (whose manual,
   GC26-7005, could not be found). Every change is a DSCLI command, which
   the message line reports. */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const hex2 = (n) => n.toString(16).toUpperCase().padStart(2, "0");
const pad = (s, n) => String(s ?? "").slice(0, n).padEnd(n);
const lpad = (s, n) => String(s ?? "").slice(0, n).padStart(n);
let S = null, INFO = null, PANEL = "logon", MSG = "", MSGC = "hi", TOP = 0, CTX = {}, busy = false, timer = null;

async function api(path, opts = {}) {
  const r = await fetch(path, {
    method: opts.method || (opts.body ? "POST" : "GET"), credentials: "same-origin",
    headers: opts.body ? { "Content-Type": "application/json" } : {}, body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let j = {};
  try { j = await r.json(); } catch (e) { /* not JSON */ }
  if (r.status === 401 && !opts.anon) { S = null; go("logon", "SESSION ENDED - LOG ON AGAIN", "rd"); throw new Error("Not logged on"); }
  if (!r.ok) throw Object.assign(new Error(j.error || `HTTP ${r.status}`), { data: j });
  return j;
}
const dscli = (command) => api("/api/dscli", { body: { command, confirmed: true } });
const clean = (t) => String(t || "").split("\n").filter((l) => !l.startsWith("Date/Time:")).join(" ").replace(/\s+/g, " ").trim();
const can = (...g) => S && S.me.groups.some((x) => g.includes(x));

/* Runs commands in order; the message line gets the last message, or the
   first error. */
async function run(cmds) {
  let last = "";
  for (const c of cmds) {
    const j = await dscli(c);
    const out = clean(j.output);
    if (j.rc) { MSG = out.toUpperCase(); MSGC = "rd"; await refresh(); return false; }
    last = out;
  }
  MSG = last.toUpperCase();
  MSGC = "hi";
  await refresh();
  return true;
}
async function runSteps(fn) {
  const step = async (c) => {
    const j = await dscli(c);
    const out = clean(j.output);
    if (j.rc) throw new Error(out);
    MSG = out.toUpperCase();
    return out;
  };
  try { await fn(step); MSGC = "hi"; } catch (e) { MSG = e.message.toUpperCase(); MSGC = "rd"; }
  await refresh();
}
const idOf = (out, re) => (out.match(re) || [])[1];

async function refresh() { S = await api("/api/state"); return S; }

// ------------------------------------------------------------- screen

/* A row is a list of segments: "text", {t: "text", c: "class"}, or a field
   {f: "name", n: length, v: value, pw: true}. */
function render(rows) {
  const html = [];
  for (let i = 0; i < 24; i++) {
    const segs = rows[i] || [];
    html.push(`<div class="r">${segs.map((s) => {
      if (typeof s === "string") return esc(s);
      if (s.f) return `<input name="${s.f}" maxlength="${s.n}" style="width:${s.n}ch" value="${esc(s.v || "")}" class="${s.pw ? "pw" : ""}" autocomplete="off" spellcheck="false">`;
      return `<span class="${s.c || ""}">${esc(s.t)}</span>`;
    }).join("")}</div>`);
  }
  $("#screen").innerHTML = html.join("");
  const first = $$("#screen input").find((i) => !i.value) || $("#screen input");
  if (first) first.focus();
  const now = new Date();
  $("#oia").innerHTML = `<span>4B</span><span>${esc(S ? S.me.user : "")}</span><span>${busy ? "X SYSTEM" : ""}</span><span style="margin-left:auto">${now.toTimeString().slice(0, 5)}</span>`;
}
const fields = () => Object.fromEntries($$("#screen input").map((i) => [i.name, i.value.trim()]));

function header(title) {
  const id = S ? `${S.system.mtm} SERIAL ${S.system.serial}` : INFO ? INFO.image_id : "";
  const d = new Date();
  const stamp = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${d.toTimeString().slice(0, 5)}`;
  return [
    [{ t: pad(" RAMAC 2 ARRAY SUBSYSTEM", 50), c: "hi" }, { t: lpad(id, 29), c: "tq" }],
    [{ t: pad(` ${title}`, 50), c: "yl" }, { t: lpad(stamp, 29), c: "tq" }],
    [],
  ];
}
function footer(rows, cmd = true) {
  rows[21] = [{ t: ` ${MSG}`.slice(0, 80), c: MSGC }];
  rows[22] = cmd ? [{ t: " COMMAND ===> ", c: "hi" }, { f: "cmd", n: 60 }] : [];
  return rows;
}
function pfkeys(keys) {
  $("#pfkeys").innerHTML = keys.map(([k, t]) => `<span data-k="${k}">${k}=${t}</span>`).join("");
  $$("#pfkeys span").forEach((s) => { s.onclick = () => key(s.dataset.k); });
}

function go(panel, msg = "", c = "hi") {
  PANEL = panel;
  TOP = 0;
  MSG = msg;
  MSGC = c;
  draw();
}
function draw() {
  const P = PANELS[PANEL] || PANELS.main;
  render(P.rows());
  pfkeys(P.keys || [["F1", "HELP"], ["F3", "END"], ["F7", "UP"], ["F8", "DOWN"], ["F12", "CANCEL"]]);
}

async function key(k) {
  if (busy) return;
  const P = PANELS[PANEL] || PANELS.main;
  const f = fields();
  busy = true;
  try {
    if (k === "ENTER") {
      const cmd = (f.cmd || "").trim();
      if (/^=\d$/.test(cmd) && S) { busy = false; return menu(cmd.slice(1)); }
      if (P.enter) await P.enter(f, cmd);
    } else if (k === "F1") {
      MSG = (P.help || "PRESS F3 TO RETURN TO THE MENU").toUpperCase();
      MSGC = "tq";
    } else if (k === "F3" || k === "F12") {
      if (PANEL === "main" && k === "F3") { await logoff(); busy = false; return; }
      if (PANEL !== "logon") { busy = false; return go("main"); }
    } else if (k === "F7") TOP = Math.max(0, TOP - 12);
    else if (k === "F8") TOP += 12;
  } catch (e) { MSG = e.message.toUpperCase(); MSGC = "rd"; }
  busy = false;
  draw();
}

document.addEventListener("keydown", (e) => {
  const map = { Enter: "ENTER", F1: "F1", F3: "F3", F7: "F7", F8: "F8", F12: "F12", PageUp: "F7", PageDown: "F8", Escape: "F12" };
  if (map[e.key]) { e.preventDefault(); key(map[e.key]); }
});

// ------------------------------------------------------------- panels

const PANELS = {};

PANELS.logon = {
  keys: [["ENTER", "LOGON"], ["F1", "HELP"]],
  help: "TYPE YOUR USERID AND PASSWORD AND PRESS ENTER",
  rows() {
    const r = header("OPERATOR CONSOLE - LOGON");
    r[4] = [`   STORAGE SUBSYSTEM ${INFO ? INFO.name : ""}`];
    if (CTX.change) {
      r[6] = ["   YOUR PASSWORD HAS EXPIRED. TYPE A NEW PASSWORD."];
      r[8] = [{ t: "   NEW PASSWORD     ===> ", c: "hi" }, { f: "new", n: 16, pw: true }];
      r[9] = [{ t: "   CONFIRM PASSWORD ===> ", c: "hi" }, { f: "confirm", n: 16, pw: true }];
      if (CTX.needs_setup_key) r[11] = [{ t: "   SETUP KEY        ===> ", c: "hi" }, { f: "key", n: 8 }, "  (SHOWN WHERE THE CONSOLE WAS STARTED)"];
    } else {
      r[6] = [{ t: "   USERID   ===> ", c: "hi" }, { f: "user", n: 16 }];
      r[7] = [{ t: "   PASSWORD ===> ", c: "hi" }, { f: "pw", n: 16, pw: true }];
    }
    (INFO && INFO.login_message ? INFO.login_message.toUpperCase().split("\n") : []).slice(0, 6).forEach((l, i) => { r[14 + i] = [{ t: `   ${l}`.slice(0, 80), c: "tq" }]; });
    return footer(r, false);
  },
  async enter(f) {
    if (CTX.change) {
      if (f.new !== f.confirm) throw new Error("THE PASSWORDS DO NOT MATCH");
      await api("/api/password", { body: { old: CTX.old, new: f.new, setup_key: f.key || "" }, anon: true });
      CTX = {};
      return enter();
    }
    const j = await api("/api/login", { body: { user: f.user, password: f.pw }, anon: true });
    if (j.must_change) { CTX = { change: true, old: f.pw, needs_setup_key: j.needs_setup_key }; MSG = ""; return; }
    return enter();
  },
};

async function enter() {
  await refresh();
  listen();
  go("main", `LOGON ACCEPTED - USER ${S.me.user.toUpperCase()}`);
}
async function logoff() {
  await api("/api/logout", { body: {}, anon: true }).catch(() => {});
  S = null;
  INFO = await api("/api/info", { anon: true });
  go("logon", "LOGGED OFF");
}
function listen() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/events`);
  ws.onmessage = () => {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!S || busy || !["status", "log", "hosts"].includes(PANEL)) return;
      const keep = fields();
      await refresh();
      draw();
      $$("#screen input").forEach((i) => { if (keep[i.name]) i.value = keep[i.name]; });
    }, 600);
  };
  ws.onclose = () => setTimeout(() => { if (S) listen(); }, 3000);
}

const MENU = [["1", "status", "SUBSYSTEM STATUS"], ["2", "arrays", "ARRAY DRAWER CONFIGURATION"], ["3", "lcus", "STORAGE CONTROL (LCU) DEFINITION"],
  ["4", "ckd", "CKD DEVICE DEFINITION (3390, 3380)"], ["5", "fba", "FBA DEVICE DEFINITION (9336 ON 6310)"], ["6", "hosts", "CHANNEL ATTACHMENTS"],
  ["7", "users", "OPERATOR USERIDS"], ["8", "log", "EVENT LOG"], ["9", "logoff", "LOG OFF"]];
function menu(opt) {
  const m = MENU.find((x) => x[0] === opt);
  if (!m) { MSG = `INVALID OPTION ${opt}`; MSGC = "rd"; return draw(); }
  if (m[1] === "logoff") return logoff();
  go(m[1]);
}

PANELS.main = {
  keys: [["ENTER", "SELECT"], ["F1", "HELP"], ["F3", "LOG OFF"]],
  help: "TYPE AN OPTION NUMBER AND PRESS ENTER; =N ON ANY COMMAND LINE JUMPS TO OPTION N",
  rows() {
    const r = header("SUBSYSTEM CONFIGURATION MENU");
    r[3] = ["  SELECT ONE OF THE FOLLOWING:"];
    MENU.forEach(([n, , t], i) => { r[5 + i] = [{ t: `    ${n}  `, c: "hi" }, t]; });
    r[16] = [{ t: `  ${S.system.name}  ${S.system.product.toUpperCase()}`, c: "tq" }];
    r[17] = [{ t: `  ${S.lcus.length} LCUS  ${S.volumes.filter((v) => v.kind === "ckd").length} CKD DEVICES  ${S.volumes.filter((v) => v.kind === "fb").length} FBA DEVICES  ${S.hosts.length} CHANNEL ATTACHMENTS`, c: "tq" }];
    r[19] = [{ t: "  OPTION ===> ", c: "hi" }, { f: "opt", n: 2 }];
    return footer(r, false);
  },
  async enter(f) { busy = false; menu(f.opt || ""); },
};

const siteUse = (siteId) => {
  const a = S.arrays.find((x) => x.site === siteId);
  if (!a) return { use: "", text: "NOT CONFIGURED" };
  const r = S.ranks.find((x) => x.array === a.id);
  const p = r && S.pools.find((x) => x.id === r.pool);
  if (!p) return { use: "", text: `ARRAY ${a.id}`, array: a, rank: r };
  const m = p.name.match(/^LCU ([0-9A-F]{2})$/), g = p.name.match(/^FBA GROUP ([01])$/);
  return { use: m ? m[1] : g ? `F${g[1]}` : "??", text: m ? `CKD FOR LCU ${m[1]}` : g ? `FBA GROUP ${g[1]}` : p.name.toUpperCase(), array: a, rank: r, pool: p };
};

PANELS.status = {
  help: "THE STATUS OF THE SUBSYSTEM; F3 RETURNS TO THE MENU",
  rows() {
    const r = header("SUBSYSTEM STATUS");
    const y = S.system;
    r[3] = [` NAME ${pad(y.name, 18)} IMAGE ${y.image_id}`];
    r[4] = [` STATUS `, { t: "ONLINE", c: "hi" }, `   CACHE AND NVS ACTIVE   STORAGE CONTROL 3990 EMULATION`];
    r[6] = [{ t: " DRAWER  ARRAY  RAID        CAPACITY  USE", c: "hi" }];
    S.arraysites.forEach((a, i) => {
      const u = siteUse(a.id);
      r[7 + i] = [` ${pad(a.id, 7)} ${pad(u.array ? u.array.id : "-", 6)} ${pad(u.array ? "RAID-5" : "-", 11)} ${lpad((a.dkcap * (a.spare ? 6 : 7)).toFixed(1) + " GB", 9)}  ${u.text}`];
    });
    const tunnels = S.hosts.reduce((t, h) => t + (h.tunnels || 0), 0);
    r[16] = [` LCUS DEFINED ${S.lcus.length}   CKD DEVICES ${S.volumes.filter((v) => v.kind === "ckd").length}   FBA DEVICES ${S.volumes.filter((v) => v.kind === "fb").length}`];
    r[17] = [` CHANNEL ATTACHMENTS ${S.hosts.length}   ATTACHED SUPPORT ELEMENTS ${S.hosts.reduce((t, h) => t + h.attached, 0)}   ACTIVE DEVICE PATHS ${tunnels}`];
    return footer(r);
  },
};

PANELS.arrays = {
  help: "USE: LCU NUMBER (00-0F) FOR CKD, F0 OR F1 FOR AN FBA GROUP, -- TO RELEASE AN UNUSED DRAWER",
  rows() {
    const r = header("ARRAY DRAWER CONFIGURATION");
    r[3] = [" EACH DRAWER IS A RAID-5 ARRAY. TYPE ITS USE AND PRESS ENTER:"];
    r[4] = ["   00-0F = CKD CAPACITY OF THAT LCU   F0/F1 = FBA GROUP 0/1   -- = RELEASE"];
    r[6] = [{ t: " DRAWER  RAID-5      CAPACITY  CURRENT USE            USE", c: "hi" }];
    S.arraysites.forEach((a, i) => {
      const u = siteUse(a.id);
      r[7 + i] = [` ${pad(a.id, 7)} ${pad(a.spare ? "6+P+S" : "7+P", 11)} ${lpad((a.dkcap * (a.spare ? 6 : 7)).toFixed(1) + " GB", 8)}  ${pad(u.text, 22)} `, { f: `u_${a.id}`, n: 2, v: u.use }];
    });
    r[16] = [{ t: " FBA GROUP 0 HOLDS DEVICES OF LSS 10, 12, ...  GROUP 1 OF LSS 11, 13, ...", c: "tq" }];
    return footer(r);
  },
  async enter(f) {
    if (!can("admin", "op_storage")) throw new Error("YOUR USERID IS NOT AUTHORIZED TO CONFIGURE ARRAYS");
    const changes = S.arraysites.map((a) => [a.id, (f[`u_${a.id}`] || "").toUpperCase(), siteUse(a.id)]).filter(([, v, u]) => v !== u.use && !(v === "" && !u.array));
    if (!changes.length) { MSG = "NO CHANGES"; MSGC = "hi"; return; }
    await runSteps(async (step) => {
      for (const [site, v, u] of changes) {
        if (u.array) {
          if (u.pool && u.pool.numvols) throw new Error(`DRAWER ${site} HOLDS DEVICES; DELETE THEM FIRST`);
          if (u.rank) {
            if (u.rank.pool) await step(`chrank -unassign ${u.rank.id}`);
            await step(`rmrank -quiet ${u.rank.id}`);
          }
          await step(`rmarray -quiet ${u.array.id}`);
          await refresh();
          if (u.pool && !S.pools.find((p) => p.id === u.pool.id)?.numranks) await step(`rmextpool -quiet ${u.pool.id}`);
        }
        if (v === "" || v === "--") continue;
        let name, stg, grp;
        if (/^[0-9A-F]{2}$/.test(v) && parseInt(v, 16) <= S.system.rules.max_lcu) { name = `LCU ${v}`; stg = "ckd"; grp = parseInt(v, 16) % 2; }
        else if (/^F[01]$/.test(v)) { name = `FBA GROUP ${v[1]}`; stg = "fb"; grp = +v[1]; }
        else throw new Error(`INVALID USE ${v} FOR DRAWER ${site}`);
        await refresh();
        const aid = idOf(await step(`mkarray -raidtype 5 -arsite ${site}`), /Array (A\d+)/);
        const rid = idOf(await step(`mkrank -array ${aid} -stgtype ${stg}`), /Rank (R\d+)/);
        let pool = S.pools.find((p) => p.name === name)?.id;
        if (!pool) pool = idOf(await step(`mkextpool -rankgrp ${grp} -stgtype ${stg} "${name}"`), /pool (P\d+)/);
        await step(`chrank -extpool ${pool} ${rid}`);
      }
    });
  },
};

PANELS.lcus = {
  help: "TYPE 3990-3 OR 3990-6 TO DEFINE AN LCU, BLANK TO DELETE AN EMPTY ONE; SSID IS 4 HEX DIGITS",
  rows() {
    const r = header("STORAGE CONTROL (LCU) DEFINITION");
    r[3] = [{ t: " LCU  TYPE      SSID   DEVICES   CAPACITY       IOCP: CNTLUNIT UNIT=3990,CUADD=", c: "hi" }];
    for (let n = 0; n <= S.system.rules.max_lcu; n++) {
      const id = hex2(n), l = S.lcus.find((x) => x.id === id);
      const devs = S.volumes.filter((v) => v.id.slice(0, 2) === id).length;
      const p = S.pools.find((x) => x.name === `LCU ${id}`);
      r[4 + n] = [` ${id}   `, { f: `t_${id}`, n: 7, v: l ? l.type : "" }, "   ", { f: `s_${id}`, n: 4, v: l ? l.ss : "" },
        `   ${lpad(devs, 4)}      ${pad(p ? `${p.avail * 1113} CYL FREE` : "NO DRAWERS", 15)} ${l ? id : ""}`];
    }
    return footer(r);
  },
  async enter(f) {
    if (!can("admin", "op_storage", "op_volume")) throw new Error("YOUR USERID IS NOT AUTHORIZED TO DEFINE LCUS");
    const cmds = [];
    for (let n = 0; n <= S.system.rules.max_lcu; n++) {
      const id = hex2(n), l = S.lcus.find((x) => x.id === id);
      const t = (f[`t_${id}`] || "").toLowerCase(), ss = (f[`s_${id}`] || "").toUpperCase();
      if (!l && t) cmds.push(`mklcu -qty 1 -id ${id} -ss ${ss || (0x0100 + n).toString(16).toUpperCase().padStart(4, "0")} -lcutype ${t}`);
      else if (l && !t) cmds.push(`rmlcu -quiet ${id}`);
      else if (l && (t !== l.type || (ss && ss.padStart(4, "0") !== l.ss))) cmds.push(`chlcu${ss && ss.padStart(4, "0") !== l.ss ? ` -ss ${ss}` : ""}${t !== l.type ? ` -lcutype ${t}` : ""} ${id}`);
    }
    if (!cmds.length) { MSG = "NO CHANGES"; MSGC = "hi"; return; }
    await run(cmds);
  },
};

const CKD_TYPES = { "3390-1": ["3390", 1113], "3390-2": ["3390", 2226], "3390-3": ["3390", 3339], "3380-J": ["3380", 885], "3380-E": ["3380", 1770], "3380-K": ["3380", 2655] };

PANELS.ckd = {
  help: "ADD UA TYPE [COUNT N] [VOLSER XX] - TYPES 3390-1/2/3, 3380-J/E/K;  DEL UA [UA2];  LCU FIELD SELECTS THE LCU",
  rows() {
    const lcu = CTX.lcu || (S.lcus[0] && S.lcus[0].id) || "00";
    CTX.lcu = lcu;
    const r = header("CKD DEVICE DEFINITION");
    const vols = S.volumes.filter((v) => v.id.slice(0, 2) === lcu && v.kind === "ckd");
    const l = S.lcus.find((x) => x.id === lcu), p = S.pools.find((x) => x.name === `LCU ${lcu}`);
    r[3] = [" LCU ===> ", { f: "lcu", n: 2, v: lcu }, `   ${l ? `${l.type.toUpperCase()}  SSID ${l.ss}` : "NOT DEFINED (OPTION 3)"}   ${p ? `${p.avail * 1113} CYLINDERS FREE` : "NO DRAWERS (OPTION 2)"}`];
    r[5] = [{ t: " UA  DEVICE  TYPE     CYLINDERS  VOLSER   STATUS", c: "hi" }];
    vols.slice(TOP, TOP + 13).forEach((v, i) => {
      r[6 + i] = [` ${v.id.slice(2)}  ${v.id}    ${pad(v.mtm, 8)} ${lpad(v.cyl, 9)}  ${pad(v.volser || "-", 7)}  ${v.file_bytes ? "ONLINE" : "FORMATTED"}`];
    });
    if (!vols.length) r[6] = ["  NO DEVICES ARE DEFINED IN THIS LCU"];
    r[20] = [{ t: ` ${vols.length} DEVICES${vols.length > 13 ? `  ROWS ${TOP + 1}-${Math.min(TOP + 13, vols.length)} (F7/F8)` : ""}`, c: "tq" }];
    return footer(r);
  },
  async enter(f, cmd) {
    const lcu = (f.lcu || "").toUpperCase();
    if (lcu !== CTX.lcu) { CTX.lcu = lcu; TOP = 0; MSG = ""; if (!cmd) return; }
    if (!cmd) return;
    if (!can("admin", "op_storage", "op_volume")) throw new Error("YOUR USERID IS NOT AUTHORIZED TO DEFINE DEVICES");
    const w = cmd.toUpperCase().split(/\s+/);
    if (w[0] === "ADD") {
      const ua = w[1], t = CKD_TYPES[w[2]];
      if (!/^[0-9A-F]{2}$/.test(ua || "") || !t) throw new Error("ADD UA TYPE [COUNT N] [VOLSER XX]");
      const n = w.includes("COUNT") ? +w[w.indexOf("COUNT") + 1] : 1, vs = w.includes("VOLSER") ? w[w.indexOf("VOLSER") + 1] : "";
      const p = S.pools.find((x) => x.name === `LCU ${CTX.lcu}`);
      if (!p) throw new Error(`NO DRAWER IS CONFIGURED FOR LCU ${CTX.lcu} - USE OPTION 2`);
      if (!(n >= 1 && n <= 256)) throw new Error("COUNT IS 1-256");
      const last = parseInt(ua, 16) + n - 1;
      if (last > 255) throw new Error("THE DEVICES GO PAST UNIT ADDRESS FF");
      const ids = `${CTX.lcu}${ua}` + (n > 1 ? `-${CTX.lcu}${hex2(last)}` : "");
      await run([`mkckdvol -extpool ${p.id} -cap ${t[1]} -datatype ${t[0]}${vs ? ` -volser ${vs}` : ""} ${ids}`]);
    } else if (w[0] === "DEL") {
      if (!/^[0-9A-F]{2}$/.test(w[1] || "")) throw new Error("DEL UA [UA2]");
      const ids = `${CTX.lcu}${w[1]}` + (w[2] ? `-${CTX.lcu}${w[2]}` : "");
      await run([`rmckdvol -quiet ${ids}`]);
    } else throw new Error(`UNKNOWN COMMAND ${w[0]}`);
  },
};

const FBA_TYPES = { "9336-10": 920115, "9336-20": 1672881 };

PANELS.fba = {
  help: "ADD LLUU 9336-10|9336-20 [COUNT N] (LSS LL 10-1F);  DEL LLUU [LLUU2];  IOCP: CNTLUNIT UNIT=6310,CUADD=LL",
  rows() {
    const r = header("FBA DEVICE DEFINITION (9336 ON 6310)");
    const vols = S.volumes.filter((v) => v.kind === "fb");
    const g = [0, 1].map((n) => S.pools.find((p) => p.name === `FBA GROUP ${n}`));
    r[3] = [` FBA GROUP 0: ${g[0] ? `${(g[0].availgib).toFixed(1)} GB FREE` : "NO DRAWERS"}    FBA GROUP 1: ${g[1] ? `${(g[1].availgib).toFixed(1)} GB FREE` : "NO DRAWERS"}`];
    r[5] = [{ t: " DEVICE  LSS  TYPE      BLOCKS     6310 CUADD  UNITADD  STATUS", c: "hi" }];
    vols.slice(TOP, TOP + 13).forEach((v, i) => {
      r[6 + i] = [` ${v.id}    ${v.id.slice(0, 2)}   ${pad(v.mtm, 8)}  ${lpad(v.blocks, 9)}  ${v.id.slice(0, 2)}          ${v.id.slice(2)}       ${v.file_bytes ? "ONLINE" : "FORMATTED"}`];
    });
    if (!vols.length) r[6] = ["  NO FBA DEVICES ARE DEFINED"];
    r[20] = [{ t: ` ${vols.length} DEVICES${vols.length > 13 ? `  ROWS ${TOP + 1}-${Math.min(TOP + 13, vols.length)} (F7/F8)` : ""}`, c: "tq" }];
    return footer(r);
  },
  async enter(f, cmd) {
    if (!cmd) return;
    if (!can("admin", "op_storage", "op_volume")) throw new Error("YOUR USERID IS NOT AUTHORIZED TO DEFINE DEVICES");
    const w = cmd.toUpperCase().split(/\s+/);
    if (w[0] === "ADD") {
      const id = w[1], blocks = FBA_TYPES[w[2]];
      if (!/^[0-9A-F]{4}$/.test(id || "") || !blocks) throw new Error("ADD LLUU 9336-10|9336-20 [COUNT N]");
      const lss = parseInt(id.slice(0, 2), 16);
      if (lss < 0x10 || lss > 0x1F) throw new Error("FBA DEVICES ARE IN LSS 10-1F");
      const p = S.pools.find((x) => x.name === `FBA GROUP ${lss % 2}`);
      if (!p) throw new Error(`NO DRAWER IS CONFIGURED FOR FBA GROUP ${lss % 2} - USE OPTION 2`);
      const n = w.includes("COUNT") ? +w[w.indexOf("COUNT") + 1] : 1;
      const last = parseInt(id.slice(2), 16) + n - 1;
      if (!(n >= 1) || last > 255) throw new Error("COUNT TAKES THE DEVICES PAST UNIT ADDRESS FF");
      await run([`mkfbvol -extpool ${p.id} -cap ${blocks} -type blocks ${id}${n > 1 ? `-${id.slice(0, 2)}${hex2(last)}` : ""}`]);
    } else if (w[0] === "DEL") {
      if (!/^[0-9A-F]{4}$/.test(w[1] || "")) throw new Error("DEL LLUU [LLUU2]");
      await run([`rmfbvol -quiet ${w[1]}${w[2] ? `-${w[2]}` : ""}`]);
    } else throw new Error(`UNKNOWN COMMAND ${w[0]}`);
  },
};

PANELS.hosts = {
  help: "ADD NAME;  DEL ID;  KEY ID SHOWS THE ATTACHMENT KEY FOR THE SUPPORT ELEMENT (STORAGE SYSTEMS TASK)",
  rows() {
    const r = header("CHANNEL ATTACHMENTS");
    r[3] = [" EACH CPC (SUPPORT ELEMENT) THAT USES THE SUBSYSTEM HAS A CHANNEL ATTACHMENT."];
    r[4] = [" ITS SUPPORT ELEMENT ATTACHES WITH THIS CONSOLE'S ADDRESS AND THE ATTACHMENT KEY."];
    r[6] = [{ t: " ID  NAME              TYPE                  DEVICES  SES  PATHS", c: "hi" }];
    S.hosts.slice(TOP, TOP + 10).forEach((h, i) => {
      r[7 + i] = [` ${pad(h.id, 3)} ${pad(h.name, 17)} ${pad(h.profile.toUpperCase(), 21)} ${lpad(h.volumes, 7)}  ${lpad(h.attached, 3)}  ${lpad(h.tunnels, 5)}`];
    });
    if (!S.hosts.length) r[7] = ["  NO CHANNEL ATTACHMENTS ARE DEFINED"];
    if (CTX.key) {
      r[18] = [{ t: ` CONSOLE ${location.origin}`, c: "yl" }];
      r[19] = [{ t: ` KEY     ${CTX.key}`, c: "yl" }];
    }
    return footer(r);
  },
  async enter(f, cmd) {
    CTX.key = "";
    if (!cmd) return;
    if (!can("admin", "op_storage", "op_volume")) throw new Error("YOUR USERID IS NOT AUTHORIZED TO DEFINE ATTACHMENTS");
    const w = cmd.split(/\s+/), op = w[0].toUpperCase();
    if (op === "ADD" && w[1]) await run([`mkhostconnect -profile "IBM S/370 - Channel" -host "${w[1]}" "${w[1].toUpperCase()}"`]);
    else if (op === "DEL" && w[1]) await run([`rmhostconnect -quiet ${w[1]}`]);
    else if (op === "KEY" && w[1]) {
      const j = await api(`/api/hosts/${encodeURIComponent(w[1])}/key`);
      CTX.key = j.key;
      MSG = `ATTACHMENT KEY OF CHANNEL ATTACHMENT ${w[1]}`;
      MSGC = "hi";
    } else throw new Error("ADD NAME | DEL ID | KEY ID");
  },
};

const LEVELS = { VIEW: "monitor", OPER: "op_copy_services", CONFIG: "op_storage,op_volume", ADMIN: "admin" };
const levelOf = (g) => (g.includes("admin") ? "ADMIN" : g.includes("op_storage") || g.includes("op_volume") ? "CONFIG" : g.includes("op_copy_services") ? "OPER" : "VIEW");

PANELS.users = {
  help: "ADD USERID VIEW|OPER|CONFIG|ADMIN;  DEL USERID;  PW USERID (PASSWORD FIELD); NEW USERS CHANGE IT AT LOGON",
  rows() {
    const r = header("OPERATOR USERIDS");
    r[3] = [{ t: " USERID            LEVEL    STATE     LAST LOGON", c: "hi" }];
    (can("admin", "secadmin") ? S.users : []).slice(TOP, TOP + 12).forEach((u, i) => {
      r[4 + i] = [` ${pad(u.name, 17)} ${pad(levelOf(u.groups), 8)} ${pad(u.state.toUpperCase(), 9)} ${u.last_login ? new Date(u.last_login * 1000).toISOString().slice(0, 16).replace("T", " ") : "-"}`];
    });
    if (!can("admin", "secadmin")) r[4] = ["  YOUR USERID IS NOT AUTHORIZED TO LIST USERIDS"];
    r[18] = [{ t: " PASSWORD ===> ", c: "hi" }, { f: "upw", n: 16, pw: true }, "  (FOR ADD AND PW)"];
    return footer(r);
  },
  async enter(f, cmd) {
    if (!cmd) return;
    if (!can("admin", "secadmin")) throw new Error("YOUR USERID IS NOT AUTHORIZED TO CHANGE USERIDS");
    const w = cmd.split(/\s+/), op = w[0].toUpperCase();
    if (op === "ADD" && w[1] && LEVELS[(w[2] || "").toUpperCase()]) {
      if (!f.upw) throw new Error("TYPE THE NEW USER'S PASSWORD IN THE PASSWORD FIELD");
      await run([`mkuser -pw "${f.upw}" -group ${LEVELS[w[2].toUpperCase()]} ${w[1]}`]);
    } else if (op === "DEL" && w[1]) await run([`rmuser -quiet ${w[1]}`]);
    else if (op === "PW" && w[1]) {
      if (!f.upw) throw new Error("TYPE THE NEW PASSWORD IN THE PASSWORD FIELD");
      await run([`chuser -pw "${f.upw}" ${w[1]}`]);
    } else throw new Error("ADD USERID LEVEL | DEL USERID | PW USERID");
  },
};

PANELS.log = {
  help: "THE SUBSYSTEM'S EVENTS, NEWEST FIRST; F7/F8 SCROLL",
  rows() {
    const r = header("EVENT LOG");
    const ev = (S.events || []).slice().reverse();
    r[3] = [{ t: " DATE       TIME   USERID    EVENT", c: "hi" }];
    ev.slice(TOP, TOP + 16).forEach((e, i) => {
      const d = new Date(e.time * 1000).toISOString();
      r[4 + i] = [{ t: ` ${d.slice(0, 10)} ${d.slice(11, 16)}  ${pad(e.user || "", 8)}  ${e.text.toUpperCase()}`.slice(0, 80), c: e.severity === "info" ? "" : "rd" }];
    });
    r[20] = [{ t: ` ${ev.length} EVENTS  ROWS ${Math.min(TOP + 1, ev.length)}-${Math.min(TOP + 16, ev.length)}`, c: "tq" }];
    return footer(r);
  },
};

(async () => {
  INFO = await api("/api/info", { anon: true });
  if (INFO.session && !INFO.session.must_change) return enter();
  go("logon");
})().catch((e) => { $("#screen").textContent = e.message; });
