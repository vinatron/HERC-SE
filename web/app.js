// Workplace console: the same page serves the Support Element (one CPC) and
// the Hardware Management Console (many CPCs through their SEs).

const S = {
  session: null,
  cpcs: [],
  sel: new Set(),       // selected object keys, and group keys ("G:...")
  view: "groups", viewSel: "groups",
  group: null,
  taskList: "daily", taskListSel: null, taskSel: null,
  focusArea: "work",    // area that Enter acts on: views, work or tasks
  consoleFolder: null,
  hw: new Map(), hwLoaded: new Set(), hwUnread: new Map(),
  os: new Map(), osLoaded: new Set(), osUnread: new Map(),
  conMsgs: [], conUnread: 0,   // hardware messages about this console
  acceptable: {},       // object key -> statuses that count as acceptable (default: Operating)
  settings: {},         // this user's settings (User Settings, object locks)
  excAck: new Set(),    // exceptions already seen in the Exceptions view
  groups: {},           // user-defined groups: name -> object keys
  listeners: new Set(),
  ws: null, wsOk: false,
  workplace: null,
};

// ------------------------------------------------------------------ server

async function api(method, path, body) {
  const resp = await fetch(ROOT + path, {
    method,
    headers: body !== undefined ? { "Content-Type": "application/json" } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
    credentials: "same-origin",
  });
  let data = null;
  try { data = await resp.json(); } catch { data = {}; }
  if (resp.status === 401 && S.workplace) { location.reload(); throw new Error("Not logged on"); }
  if (!resp.ok) throw Object.assign(new Error((data && data.error) || `Request failed (HTTP ${resp.status})`), { data });
  return data;
}

const imgPath = (cpcId, name, rest) =>
  `/api/cpcs/${encodeURIComponent(cpcId)}/images/${encodeURIComponent(name)}/${rest}`;

function connectEvents() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + ROOT + "/api/events");
  S.ws = ws;
  ws.onopen = () => { S.wsOk = true; updateStatusLine(); refreshCpcs(); };
  ws.onclose = () => { S.wsOk = false; updateStatusLine(); setTimeout(connectEvents, 3000); };
  ws.onmessage = (m) => handleEvent(JSON.parse(m.data));
}

function evCpcId(ev) { return ev.se ? `${ev.se}:${ev.cpc}` : ev.cpc; }

function handleEvent(ev) {
  if (ev.type === "messenger") { messengerEvent(ev); return; }
  if (ev.type === "inventory") { refreshCpcs(); }
  else if (ev.type === "groups") { loadGroups(); }
  else if (ev.type === "io_menus") {
    S.session.io_menus = ev.io_menus;
    S.session.hidden_tasks = ev.hidden_tasks;
    rebuildWorkplace();
  }
  else if (ev.type === "ui_style") {
    const before = uiStyle();
    S.session.ui_style = ev.ui_style;
    if (uiStyle() !== before) rebuildWorkplace();
  }
  else if (ev.type === "conmsg") { S.conMsgs.push(ev.msg); if (S.conMsgs.length > 500) S.conMsgs.shift(); S.conUnread++; scheduleRender(); }
  else if (ev.type === "status") {
    const cpc = S.cpcs.find((c) => c.id === evCpcId(ev));
    if (cpc) {
      const i = cpc.images.findIndex((x) => x.name === ev.image);
      if (i >= 0) {
        const keep = { description: cpc.images[i].description, numcpu: cpc.images[i].numcpu, maxcpu: cpc.images[i].maxcpu, mainsize: cpc.images[i].mainsize, archmode: cpc.images[i].archmode, processors: cpc.images[i].processors, mode: cpc.images[i].mode, chpids: cpc.images[i].chpids };
        cpc.images[i] = Object.assign({}, ev.summary, keep);
      }
      cpc.status = cpcStatus(cpc);
    }
    scheduleRender();
  } else if (ev.type === "hwmsg") {
    const key = evCpcId(ev) + "/" + ev.image;
    if (!S.hw.has(key)) S.hw.set(key, []);
    S.hw.get(key).push(ev.msg);
    S.hwUnread.set(key, (S.hwUnread.get(key) || 0) + 1);
    scheduleRender();
  } else if (ev.type === "osmsg") {
    const key = evCpcId(ev) + "/" + ev.image;
    if (!S.os.has(key)) S.os.set(key, []);
    const arr = S.os.get(key);
    arr.push(ev.msg);
    if (arr.length > 5000) arr.splice(0, arr.length - 5000);
    if (!ev.msg.echo && !openOsWindows.has(key)) { S.osUnread.set(key, (S.osUnread.get(key) || 0) + 1); scheduleRender(); }
  }
  for (const fn of S.listeners) { try { fn(ev); } catch (e) { console.error(e); } }
}

function cpcStatus(cpc) {
  if (cpc.se && cpc.se.reachable === false) return "No communication";
  const st = cpc.images.map((i) => i.status);
  if (st.some((s) => ["Disabled wait", "Check stopped", "Status check"].includes(s))) return "Exceptions";
  if (st.some((s) => s === "Operating")) return "Operating";
  return "Not operating";
}

async function refreshCpcs() {
  try {
    S.cpcs = await api("GET", "/api/cpcs");
    for (const c of S.cpcs) c.status = cpcStatus(c);
    const keys = new Set(allObjects().map(objKey));
    for (const k of [...S.sel]) if (!keys.has(k)) S.sel.delete(k);
    scheduleRender();
  } catch (e) { console.warn(e); }
}

// ------------------------------------------------------------------ objects

// Object kinds: "cpc", "image", "cp" (an image's logical processor, SE only),
// "chpid" (an image's channel path, CSS.CHPID),
// "console" (this HMC, shown while it has hardware messages) and "template"
// (CPC Manual Definition, in the HMC's Undefined CPCs group).
const CONSOLE_OBJ = { kind: "console" };
const TEMPLATE_OBJ = { kind: "template" };

const objKey = (o) => ({
  cpc: () => "C:" + o.cpc.id,
  image: () => "I:" + o.cpc.id + "/" + o.image.name,
  cp: () => "P:" + o.cpc.id + "/" + o.image.name + "/" + o.cp,
  chpid: () => "K:" + o.cpc.id + "/" + o.image.name + "/" + o.chpid,
  console: () => "H:console",
  template: () => "T:manual",
}[o.kind])();
const objName = (o) => ({
  cpc: () => o.cpc.name,
  image: () => `${o.cpc.name}.${o.image.name}`,
  cp: () => `${o.cpc.name}.${o.image.name} ${o.cp}`,
  chpid: () => `${o.cpc.name}.${o.image.name} CHPID 0.${o.chpid}`,
  console: () => S.session.console_name || "HMC",
  template: () => "CPC Manual Definition",
}[o.kind])();
const imgKey = (o) => o.cpc.id + "/" + o.image.name;
const LOCKABLE = (o) => o.kind === "cpc" || o.kind === "image";

function allObjects() {
  const out = [];
  for (const cpc of S.cpcs) {
    out.push({ kind: "cpc", cpc });
    for (const image of cpc.images) out.push({ kind: "image", cpc, image });
  }
  return out;
}
function cpObjects(o) {
  return Object.keys(o.image.cpus || {}).sort().map((cp) => ({ kind: "cp", cpc: o.cpc, image: o.image, cp }));
}
// Channel paths (CHPIDs) of an image, from its I/O configuration.  Hercules
// puts each device on the channel path of its device number's high byte.
function chpidObjects(o) {
  return (o.image.chpids || []).map((c) => ({ kind: "chpid", cpc: o.cpc, image: o.image, chpid: c.id }));
}
function anyObjects() {
  const out = allObjects();
  for (const o of out.filter((x) => x.kind === "image")) out.push(...cpObjects(o), ...chpidObjects(o));
  out.push(CONSOLE_OBJ, TEMPLATE_OBJ);
  return out;
}
const findObj = (key) => anyObjects().find((o) => objKey(o) === key);
// The selection holds object keys and group keys ("G:<group id>"); a selected
// group stands for its objects.
function selected() {
  const out = [], seen = new Set();
  for (const k of S.sel) {
    const objs = k.startsWith("G:") ? groupObjects(k.slice(2)) : [findObj(k)];
    for (const o of objs) if (o && !seen.has(objKey(o))) { seen.add(objKey(o)); out.push(o); }
  }
  return out;
}

function objStatus(o) {
  if (o.kind === "cpc") return o.cpc.status;
  if (o.kind === "image") return o.image.status;
  if (o.kind === "cp") {
    const st = (o.image.cpus || {})[o.cp]?.state;
    return { operating: "Operating", stopping: "Stopping", stopped: "Stopped" }[st] || "Not operating";
  }
  if (o.kind === "chpid") return (o.image.chpids || []).find((c) => c.id === o.chpid)?.status || "Not activated";
  return "";
}
// Statuses an object can have, for the Acceptable Status settings.  Transient
// states (activating, loading...) never count as exceptions.
const IMAGE_STATUSES = ["Operating", "Not operating", "Not activated", "Stopped CPs", "Disabled wait", "Check stopped", "Status check"];
const CPC_STATUSES = ["Operating", "Not operating", "Exceptions", "No communication"];
const CP_STATUSES = ["Operating", "Stopped", "Not operating"];
const CHPID_STATUSES = ["Operating", "Stopped", "Not activated"];
const STATUSES = { cpc: CPC_STATUSES, image: IMAGE_STATUSES, cp: CP_STATUSES, chpid: CHPID_STATUSES };
const TRANSIENT = ["Activating", "Deactivating", "Loading", "Stopping"];

function acceptableFor(o) { return S.acceptable[objKey(o)] || S.acceptable["default:" + o.kind] || ["Operating"]; }
function isException(o) {
  if (!STATUSES[o.kind]) return false;
  const s = objStatus(o);
  if (TRANSIENT.includes(s)) return false;
  return !acceptableFor(o).includes(s);
}
function unreadHw(o) {
  if (o.kind === "console") return S.conUnread;
  return expandImages([o]).reduce((n, x) => n + (S.hwUnread.get(imgKey(x)) || 0), 0);
}
function unreadOs(o) { return expandImages([o]).reduce((n, x) => n + (S.osUnread.get(imgKey(x)) || 0), 0); }

// ---------------------------------------------------------- user settings

// Each user's workplace settings (User Settings task), kept by the console.
const DEFAULT_COLORS = { good: "#00ff00", bad: "#ff0000", hw: "#0000ff", os: "#00ffff" };
const STATUS_COLORS = {
  "Not operating": "#ff0000", "Not activated": "#ff0000", "Exceptions": "#ff0000", "No communication": "#ff0000",
  "Stopped CPs": "#ffff00", "Stopped": "#ffff00", "Disabled wait": "#ff00ff", "Check stopped": "#ff00ff", "Status check": "#ff00ff",
};
// Gray patterns, for consoles set to show patterns instead of colours.
const GRAY = {
  good: "#e0e0e0", bad: "repeating-linear-gradient(45deg,#404040 0 4px,#a0a0a0 4px 8px)",
  status: "repeating-linear-gradient(45deg,#606060 0 3px,#c0c0c0 3px 6px)",
  hw: "repeating-linear-gradient(0deg,#303030 0 2px,#b0b0b0 2px 4px)",
  os: "repeating-linear-gradient(90deg,#606060 0 2px,#e0e0e0 2px 4px)",
};
const setting = (name, dflt) => S.settings[name] ?? dflt;
const singleSelect = () => setting("single", true);
const colors = () => Object.assign({}, DEFAULT_COLORS, S.settings.colors || {});
function paint(kind, status) {
  if (setting("gray", false)) return GRAY[kind];
  if (kind === "status") return (S.settings.statusColors || {})[status] || STATUS_COLORS[status] || colors().bad;
  return colors()[kind];
}
let saveTimer = null;
function saveSettings() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(() => api("PUT", "/api/user-settings", S.settings).catch((e) => showError(e.message, "User Settings")), 300);
}
function applyColors() {
  const r = document.documentElement.style;
  r.setProperty("--status-good", paint("good"));
  r.setProperty("--status-bad", paint("bad"));
}

// Background of an object or group icon.  An unacceptable status shows its
// colour (a group shows the exceptions colour); hardware messages show blue
// and operating system messages cyan.  With both, the status takes the top
// half and the messages the bottom half.
function markStyle(objs, group = false) {
  const exc = objs.find(isException);
  const top = exc ? (group ? paint("bad") : paint("status", objStatus(exc))) : null;
  const msg = objs.some((o) => unreadHw(o)) ? paint("hw") : objs.some((o) => unreadOs(o)) ? paint("os") : null;
  const layer = (p) => (p.startsWith("#") ? `linear-gradient(${p},${p})` : p);
  if (top && msg) return `${layer(top)} top / 100% 50% no-repeat, ${layer(msg)} bottom / 100% 50% no-repeat`;
  return top || msg || "";
}

// Object locking for disruptive tasks.  Each user has their own locks.
const DISRUPTIVE = new Set(["activate", "deactivate", "power_on_reset", "load", "load_media", "reset_normal", "reset_clear", "psw_restart", "stop_all", "stop_cp", "configure_chpid"]);
function isLocked(o) {
  if (o.kind === "cp" || o.kind === "chpid") return isLocked({ kind: "image", cpc: o.cpc, image: o.image });
  if (!LOCKABLE(o)) return false;
  const locks = S.settings.locks || {};
  return objKey(o) in locks ? locks[objKey(o)] : !!S.settings.autoLock;
}
function setLock(objs, on) {
  S.settings.locks = S.settings.locks || {};
  for (const o of objs) if (LOCKABLE(o)) S.settings.locks[objKey(o)] = on;
  saveSettings();
  render();
}

// ------------------------------------------------------------------ setup / logon

async function boot() {
  S.session = await api("GET", "/api/session");
  const product = S.session.mode === "hmc" ? "Hardware Management Console" : "Support Element";
  document.title = `${product}${S.session.console_name ? " - " + S.session.console_name : ""}`;
  if (!S.session.configured) return setupWindow(product);
  if (!S.session.user) return logonWindow(product);
  startWorkplace(product);
}

function brand(product) {
  return h("div", { class: "logo-panel" },
    h("div", { class: "mark", html: S.session.mode === "hmc" ? ICONS.hmc : ICONS.cpc }),
    h("div", { class: "big" }, product),
    h("div", { class: "hint" }, "Hercules System z Emulator Console"));
}

function setupWindow(product) {
  const se = S.session.mode === "se";
  const inp = (id, val = "", type = "text") => h("input", { id, type, value: val, autocomplete: "off" });
  const f = {
    key: inp("su-key"), console: inp("su-console", se ? "" : "HMC1"),
    cpc: inp("su-cpc", ""), type: inp("su-type", "3906"), model: inp("su-model", "M01"), serial: inp("su-serial", ""),
    pw: inp("su-pw", "", "password"), pw2: inp("su-pw2", "", "password"),
  };
  // The CPC name defaults to the serial number (Hercules' CPUSERIAL).
  const nameHint = () => { f.cpc.placeholder = f.serial.value.trim().toUpperCase() || "the serial number"; };
  f.serial.addEventListener("input", nameHint); nameHint();
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: `${product} Initial Setup`, width: 560, height: se ? 640 : 510, noClose: true, noMin: true,
    content: (c) => {
      c.append(brand(product),
        h("p", {}, se
          ? "Set up this Support Element and the CPC it runs. The setup key is printed where the SE server was started."
          : "Set up this Hardware Management Console. The setup key is printed where the HMC server was started."),
        h("div", { class: "form" },
          ...field("Setup key", f.key),
          ...field("Console name", f.console, se ? "e.g. CPC1SE" : "e.g. HMC1"),
          ...(se ? [
            h("div", { class: "full" }, h("b", {}, "Central Processor Complex")),
            ...field("CPC name", f.cpc, "1-8 characters; blank for the serial number"),
            ...field("Machine type", f.type, "reported in the CPU ID, e.g. 3906"),
            ...field("Model", f.model),
            ...field("Serial number", f.serial, "6 hex digits; blank for random"),
          ] : []),
          h("div", { class: "full" }, h("b", {}, "Default user IDs")),
          h("div", { class: "full" }, "OPERATOR, ADVANCED, SYSPROG, ACSADMIN (access administrator: users only) and SERVICE. " +
            "Leave the password blank for the guides' defaults: PASSWORD, and SERVMODE for SERVICE."),
          ...field("Password", f.pw, "for all five; blank for the defaults"),
          ...field("Confirm password", f.pw2)),
        err,
        h("div", { class: "buttons right" }, h("button", { class: "default", onclick: submit }, "Finish setup")));
    },
  });
  async function submit() {
    err.textContent = "";
    if (f.pw.value !== f.pw2.value) { err.textContent = "The passwords do not match."; return; }
    if (f.pw.value && f.pw.value.length < 6) { err.textContent = "Use a password of at least 6 characters."; return; }
    try {
      const body = { setup_key: f.key.value, console_name: f.console.value, password: f.pw.value };
      if (se) body.cpc = { name: f.cpc.value, type: f.type.value, model: f.model.value, serial: f.serial.value };
      const r = await api("POST", "/api/setup", body);
      win.opts.onClose = null; win.close();
      if (se) {
        await messageBox("Setup Complete",
          "The Support Element is set up.\n\nTo manage this CPC from an HMC, use Add Object Definition there with this SE's address and its API token:\n\n" +
          r.api_token + "\n\nSYSPROG or ACSADMIN can show the token again with Console Actions > SE API Token.", [["OK"]], { width: 520, height: 300 });
      }
      location.reload();
    } catch (e) { err.textContent = e.message; }
  }
}

// Create Welcome Text: the message and classification label on the logon
// window (the label at its top and bottom).
const welcomeLabel = (t) => h("div", { class: "classification" }, t);
function welcomeParts() {
  const w = S.session.welcome || {};
  return [w.label ? welcomeLabel(w.label) : null,
    w.text ? h("div", { class: "welcome-text sunken" }, w.text) : null].filter(Boolean);
}
function createWelcomeText() {
  const T = "Create Welcome Text";
  const w = S.session.welcome || {};
  const text = h("textarea", { rows: 10, maxlength: 4000, style: { width: "100%" } }, w.text || "");
  const label = h("input", { type: "text", value: w.label || "", maxlength: 60, style: { width: "100%" } });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: T, width: 600, height: 440, icon: ICONS.welcome,
    content: (c) => c.append(
      h("p", {}, "The message and classification label are shown on the logon window, before anyone logs on. Leave both blank to show none."),
      h("div", { class: "form" }, ...field("Classification label", label, "e.g. CONFIDENTIAL; shown at the top and bottom")),
      h("div", {}, "Message:"), text, err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: save }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function save() {
    try {
      await api("PUT", "/api/welcome-text", { text: text.value, label: label.value });
      S.session.welcome = label.value.trim() || text.value.trim() ? { text: text.value, label: label.value.trim() } : {};
      win.close(); messageBox(T, "The welcome text was saved. It is shown at the next logon.");
    } catch (e) { err.textContent = e.message; }
  }
}

function logonWindow(product) {
  const user = h("input", { id: "lo-user", type: "text", autocomplete: "username" });
  const pw = h("input", { id: "lo-pw", type: "password", autocomplete: "current-password" });
  const err = h("div", { class: "error" });
  const go = async () => {
    err.textContent = "";
    try { await api("POST", "/api/logon", { user: user.value, password: pw.value }); location.reload(); }
    catch (e) {
      if (e.data?.expired) return expiredPassword(user.value, pw.value);
      err.textContent = e.message; pw.value = ""; pw.focus();
    }
  };
  pw.addEventListener("keydown", (e) => e.key === "Enter" && go());
  user.addEventListener("keydown", (e) => e.key === "Enter" && pw.focus());
  WM.create({
    title: `${product} Logon${S.session.console_name ? " - " + S.session.console_name : ""}`,
    width: S.session.welcome?.text ? 560 : 440, height: 360 + (S.session.welcome?.text ? 190 : 0) + (S.session.welcome?.label ? 20 : 0),
    noClose: true, noMin: true, noMax: true,
    content: (c) => c.append(...welcomeParts(), brand(product),
      h("div", { class: "form" }, ...field("User ID", user), ...field("Password", pw)),
      err,
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: go }, "Logon")),
      ...(S.session.welcome?.label ? [h("div", { style: { flex: 1 } }), welcomeLabel(S.session.welcome.label)] : [])),
  });
}

// ------------------------------------------------------------------ workplace

const VIEWS = [
  ["groups", "Groups", ICONS.views],
  ["exceptions", "Exceptions", ICONS.exceptions],
  ["active", "Active Tasks", ICONS.active],
  ["console", "Console Actions", ICONS.console],
  ["tasklist", "Task List", ICONS.tasklist],
  ["books", "Books", ICONS.books],
  ["help", "Help", ICONS.help],
];

let areas = {};

// The workplace window's contents in the user's style (User Settings > UI
// Style): the classic workplace, or the tree style (tree.js).  The Access
// Administrator sets the console's default style and whether users may change
// theirs (Console Default User Settings).
const consoleStyle = () => Object.assign({ default: "classic", allow: true }, S.session.ui_style || {});
const uiStyle = () => {
  const c = consoleStyle();
  const mine = c.allow ? S.settings.style : null;
  return (mine || c.default) === "tree" ? "tree" : "classic";
};
function buildWorkplace(c) {
  c.replaceChildren();
  c.className = "client";
  if (uiStyle() === "tree") treeWorkplace(c);
  else classicWorkplace(c);
}
function rebuildWorkplace() {
  if (!S.workplace) return;
  S.sel.clear();
  buildWorkplace(S.workplace.client);
  render();
}

function classicWorkplace(c) {
  const saved = JSON.parse(localStorage.getItem("workplaceLayout") || "{}");
    c.classList.add("workplace");
    areas.views = h("div", { class: "area-body", onclick: () => { S.focusArea = "views"; } });
    areas.workTitle = h("span");
    areas.work = h("div", { class: "area-body watermarked", onclick: (e) => {
      S.focusArea = "work";
      if (e.target === areas.work && S.sel.size) { S.sel.clear(); render(); }
    } });
    areas.work.addEventListener("contextmenu", (e) => { e.preventDefault(); workMenu(e); });
    areas.taskTitle = h("span");
    areas.tasks = h("div", { class: "area-body watermarked", onclick: () => { S.focusArea = "tasks"; } });
    areas.tasks.addEventListener("contextmenu", (e) => { e.preventDefault(); taskListMenu(e); });
    const ring = h("div", { class: "task-ring" },
      h("button", { class: "arrow", title: "Task ring backward", onclick: () => ringStep(-1) }, "◄"),
      h("button", { class: "arrow", title: "Task ring forward", onclick: () => ringStep(1) }, "►"));
    const left = h("div", { class: "wp-left" },
      h("div", { class: "area views sunken", style: { height: (saved.views || 190) + "px" } },
        h("div", { class: "area-title" }, h("span", {}, "Views")), areas.views),
      h("div", { class: "splitter h" }),
      h("div", { class: "area work sunken" }, h("div", { class: "area-title" }, areas.workTitle), areas.work));
    const tasks = h("div", { class: "area tasks sunken", style: { width: (saved.tasks || 380) + "px" } },
      h("div", { class: "area-title" }, areas.taskTitle), areas.tasks, ring);
    c.append(left, h("div", { class: "splitter v" }), tasks);
    // The borders between the three areas can be dragged.
    const viewsArea = left.firstChild;
    dragSplit(left.querySelector(".splitter.h"), (dx, dy, st) => { viewsArea.style.height = Math.max(90, st.h + dy) + "px"; },
      () => ({ h: viewsArea.offsetHeight }));
    dragSplit(c.querySelector(".splitter.v"), (dx, dy, st) => { tasks.style.width = Math.max(180, st.w - dx) + "px"; },
      () => ({ w: tasks.offsetWidth }));
    // Hints in the status line.
    viewsArea.addEventListener("mouseenter", () => setHint("Change the contents of the work area by double-clicking on a view icon."));
    left.lastChild.addEventListener("mouseenter", () => setHint(workHint()));
    tasks.addEventListener("mouseenter", () => setHint("Select objects in the work area, then double-click a task or drag the objects onto it. Right-click for other task lists."));
    function dragSplit(el, move, init) {
      el.addEventListener("mousedown", (e) => {
        e.preventDefault();
        const sx = e.clientX, sy = e.clientY, st = init();
        const mm = (ev) => move(ev.clientX - sx, ev.clientY - sy, st);
        const mu = () => {
          document.removeEventListener("mousemove", mm); document.removeEventListener("mouseup", mu);
          localStorage.setItem("workplaceLayout", JSON.stringify({ views: viewsArea.offsetHeight, tasks: tasks.offsetWidth }));
        };
        document.addEventListener("mousemove", mm); document.addEventListener("mouseup", mu);
      });
    }
}

async function startWorkplace(product) {
  // The user's settings come first: they choose the workplace's style.
  try { S.settings = (await api("GET", "/api/user-settings")) || {}; } catch { /* the defaults */ }
  const v = S.session.version ? ` (Version ${S.session.version})` : "";
  const title = S.session.mode === "se"
    ? `${S.session.console_name || "SE"}: Support Element Workplace${v}`
    : `${S.session.console_name || "HMC"}: Hardware Management Console Workplace${v}`;
  S.workplace = WM.create({
    title, status: true, x: 0, y: 0, width: 4000, height: 4000, icon: ICONS.hmc, workplace: true,
    // Closing the workplace logs off (back to the logon window), with the
    // same checks as Logoff.
    onClose: () => { logoff(); return false; },
    content: (c) => buildWorkplace(c),
  });
  S.workplace.el.classList.add("maximized");
  // Users and Tasks: tell the console which task windows are open.
  let tasksTimer = null;
  const reportTasks = () => api("POST", "/api/users-tasks/mine",
    { tasks: [...WM.windows].filter((w) => w !== S.workplace && !w.isWindowList).map((w) => String(w.title || "")) }).catch(() => {});
  WM.onchange = () => {
    if (S.view === "active" || uiStyle() === "tree") scheduleRender();
    clearTimeout(tasksTimer); tasksTimer = setTimeout(reportTasks, 500);
  };
  setInterval(updateStatusLine, 1000);
  api("GET", "/api/acceptable-status").then((a) => { S.acceptable = a || {}; scheduleRender(); }).catch(() => {});
  // Tip of the Day at logon, unless the user turned it off.
  if (!S.session.soo && !S.tipShown && can("whats_new") && setting("tips", true)) { S.tipShown = true; setTimeout(() => tipOfTheDay(true), 600); }
  loadGroups();
  api("GET", "/api/console/messages").then((m) => { S.conMsgs = m || []; scheduleRender(); }).catch(() => {});
  document.addEventListener("keydown", workplaceKey);
  document.addEventListener("mouseover", hoverHelp);
  setHint(workHint());
  connectEvents();
  render();
  autoStartEmulators();
}

function loadGroups() {
  api("GET", "/api/groups").then((g) => { S.groups = g || {}; scheduleRender(); }).catch(() => {});
}

// Enter opens the selected view, starts the selected task, or opens the
// selected task list, as on the classic workplace.
function workplaceKey(e) {
  if (e.key !== "Enter" || !S.workplace || !S.workplace.el.classList.contains("active")) return;
  if (e.target.closest("input, textarea, select, button")) return;
  if (S.focusArea === "views") setView(S.viewSel);
  else if (S.focusArea === "tasks" && S.taskSel) runTask(S.taskSel);
  else if (S.focusArea === "work" && S.view === "tasklist" && S.taskListSel) { S.taskList = S.taskListSel; render(); }
  else return;
  e.preventDefault();
}

// Hover help (User Settings > Controls): a short description shown after the
// pointer rests on an icon for a few seconds.  Off unless the user turns it on.
// The work area is redrawn on every status change, so the icon under the
// pointer is followed by its text, not by its element.
let hoverKey = null, hoverTimer = null, hoverAt = [0, 0];
function hoverHelp(e) {
  const icon = e.target.closest ? e.target.closest(".workplace .icon") : null;
  const key = icon && setting("hover", false) ? icon.dataset.hint || null : null;
  hoverAt = [e.clientX, e.clientY];
  if (key === hoverKey) return;
  hoverKey = key;
  clearTimeout(hoverTimer);
  document.querySelectorAll(".hoverhelp").forEach((x) => x.remove());
  if (!key) return;
  hoverTimer = setTimeout(() => {
    const now = document.elementFromPoint(...hoverAt)?.closest(".icon");
    if (!now || now.dataset.hint !== key) return;
    const r = now.getBoundingClientRect();
    const tip = h("div", { class: "hoverhelp raised" }, key);
    Object.assign(tip.style, { left: r.left + "px", top: r.bottom + 2 + "px" });
    document.body.append(tip);
    const b = tip.getBoundingClientRect();
    if (b.right > innerWidth) tip.style.left = Math.max(0, innerWidth - b.width - 4) + "px";
    if (b.bottom > innerHeight) tip.style.top = Math.max(0, r.top - b.height - 2) + "px";
  }, 2000);
}

let hint = "";
function setHint(text) { hint = text; updateStatusLine(); }
function workHint() {
  return {
    groups: "Open a group by double-clicking on it; select objects, then start a task. Right-click for more choices.",
    exceptions: "Objects whose status is not acceptable. Double-click an object for its details.",
    active: "Double-click a task to bring its window back.",
    console: "Double-click a console action to start it.",
    tasklist: "Change the contents of the tasks area by double-clicking on a task list icon.",
    books: "Double-click a book to open it.",
  }[S.view] || "";
}

function updateStatusLine() {
  if (!S.workplace) return;
  S.workplace.setStatus(
    h("span", { class: "hintline" }, hint),
    `User: ${S.session.user} (${S.session.role})`,
    S.wsOk ? "Connected" : "No connection to the console server - retrying",
    `${S.cpcs.length} CPC(s)`,
    new Date().toLocaleString());
}

let renderPending = false;
function scheduleRender() {
  if (renderPending) return;
  renderPending = true;
  requestAnimationFrame(() => { renderPending = false; render(); });
}

// One workplace icon.  Options:
//   key        object key: the icon is selectable and drags the selection
//   drag()     what dragging the icon carries instead: {type, ...}
//   accept     {type: fn(dragged)} drops the icon takes; acceptAll takes any
//   help       help topic: dropping the Help icon here opens it
//   hint       hover help text
//   bg         icon background (status / message colours)
let dragging = null;
function iconEl(o) {
  const { key, label, sub, pic, classes = [], onclick, ondblclick, help, hint: hintText, bg, locked, oncontextmenu } = o;
  const el = h("div", { class: ["icon", ...classes].join(" "), onclick, ondblclick, draggable: key || o.drag ? "true" : null },
    h("div", { class: "pic", html: pic }), h("div", { class: "label" }, label), sub ? h("div", { class: "sub" }, sub) : null);
  if (bg) el.firstChild.style.background = bg;
  if (locked) el.firstChild.append(h("span", { class: "lockmark", title: "Locked for disruptive tasks", html: ICONS.locking }));
  if (hintText) el.dataset.hint = hintText;
  if (oncontextmenu) el.addEventListener("contextmenu", (e) => { e.preventDefault(); e.stopPropagation(); oncontextmenu(e); });
  el.addEventListener("dragstart", (e) => {
    if (o.drag) dragging = Object.assign({ help }, o.drag());
    else {
      if (!S.sel.has(key)) { S.sel.clear(); S.sel.add(key); scheduleRender(); }
      dragging = { type: "objects", help };
    }
    dragging.source = el;
    e.dataTransfer.setData("text/plain", dragging.type);
  });
  el.addEventListener("dragend", () => { dragging = null; });
  const accept = Object.assign({}, o.accept || {});
  if (help && !accept.help) accept.help = () => openHelp(help);
  const takes = () => dragging && dragging.source !== el && (o.acceptAll || accept[dragging.type]);
  el.addEventListener("dragover", (e) => { if (takes()) { e.preventDefault(); el.classList.add("dragover"); } });
  el.addEventListener("dragleave", () => el.classList.remove("dragover"));
  el.addEventListener("drop", (e) => {
    e.preventDefault(); el.classList.remove("dragover");
    const d = dragging; dragging = null;
    if (d) (o.acceptAll || accept[d.type])(d);
  });
  return el;
}

function render() {
  if (!S.workplace) return;
  applyBackground();
  applyColors();
  if (uiStyle() === "tree") { treeRender(); updateStatusLine(); return; }
  const unread = {
    hw: [...S.hwUnread.values()].reduce((a, b) => a + b, 0) + S.conUnread,
    os: [...S.osUnread.values()].reduce((a, b) => a + b, 0),
  };
  // Exceptions: the Views area turns red for an exception that has not been
  // seen in the Exceptions view yet; the Exceptions icon stays red while any
  // exception remains.
  const excs = allObjects().filter(isException).map(objKey);
  for (const k of [...S.excAck]) if (!excs.includes(k)) S.excAck.delete(k);
  const newExc = excs.some((k) => !S.excAck.has(k));
  areas.views.classList.toggle("status-bad", newExc);
  areas.views.classList.toggle("status-good", !newExc && S.cpcs.length > 0);
  areas.views.title = newExc ? "One or more objects have an unacceptable status: open the Exceptions view"
    : S.cpcs.length ? "No new exceptions" : "";
  areas.views.replaceChildren(...VIEWS.map(([id, label, pic]) => iconEl({
    label, pic, help: "view:" + id, hint: HELP["view:" + id]?.[1].split("\n")[0],
    classes: [S.viewSel === id ? "selected" : ""],
    bg: id === "exceptions" && excs.length ? paint("bad") : "",
    onclick: () => { S.viewSel = id; S.focusArea = "views"; render(); },
    ondblclick: () => setView(id),
    drag: id === "help" ? () => ({ type: "help" }) : () => ({ type: "view" }),
    acceptAll: id === "help" ? (d) => openHelp(d.help || "workplace") : null,
  })));
  renderWork();
  renderTasks(unread);
  updateStatusLine();
}

function setView(id) {
  S.viewSel = id;
  if (id === "help") { openHelp("workplace"); render(); return; }
  S.view = id;
  if (id === "groups") S.group = null;
  if (id === "console") S.consoleFolder = null;
  if (id === "exceptions") for (const o of allObjects().filter(isException)) S.excAck.add(objKey(o));
  setHint(workHint());
  render();
}

function selectObj(key) {
  if (singleSelect()) {
    const only = S.sel.has(key) && S.sel.size === 1;
    S.sel.clear();
    if (!only) S.sel.add(key);
  } else if (S.sel.has(key)) S.sel.delete(key);
  else S.sel.add(key);
  S.focusArea = "work";
  render();
}

// Drop a task on an object: run it on the selection if the object is part of
// it, otherwise on that object alone.
function taskDrop(o) {
  return (d) => {
    const key = objKey(o);
    if (!S.sel.has(key)) { S.sel.clear(); S.sel.add(key); render(); }
    runTask(d.id, selected());
  };
}

function objectIcon(o) {
  const key = objKey(o);
  const st = objStatus(o);
  const unread = unreadHw(o), unreadO = unreadOs(o);
  const label = { cpc: () => o.cpc.name, image: () => o.image.name, cp: () => o.cp, chpid: () => "0." + o.chpid, console: () => objName(o), template: () => "CPC Manual Definition" }[o.kind]();
  const sub = o.kind === "image" ? `${o.cpc.name} - ${st}` : o.kind === "console" ? `${S.conMsgs.length} message(s)` : st;
  const pic = { cpc: ICONS.cpc, image: ICONS.image, cp: ICONS.cp, chpid: ICONS.chpid, console: ICONS.hmc, template: ICONS.template }[o.kind];
  return iconEl({
    key, label, sub, pic, help: "obj:" + o.kind,
    hint: `${objName(o)}${st ? `\nStatus: ${st}` : ""}${unread ? `\n${unread} new hardware message(s)` : ""}${unreadO ? `\n${unreadO} new operating system message(s)` : ""}`,
    bg: markStyle([o]), locked: LOCKABLE(o) && isLocked(o),
    classes: [S.sel.has(key) ? "selected" : "", st === "Not activated" || st === "No communication" ? "notact" : ""],
    onclick: () => selectObj(key),
    ondblclick: () => {
      if (o.kind === "console") runTask("hwmsg", [o]);
      else if (o.kind === "template") addObject();
      else openDetails([o]);
    },
    oncontextmenu: (e) => objectMenu(e, o),
    accept: { task: taskDrop(o) },
  });
}

// Groups in the Groups view.  The SE has the CPC and Images groups; the HMC
// has the system-defined groups, user-defined groups (Grouping task) and,
// while it has hardware messages, an icon for the HMC itself.
function groupsList() {
  const all = allObjects();
  const cpcs = all.filter((o) => o.kind === "cpc"), imgs = all.filter((o) => o.kind === "image");
  if (S.session.mode === "se") return [
    { id: "cpc", label: "CPC", pic: ICONS.groupCpc, objs: cpcs },
    { id: "images", label: "Images", pic: ICONS.groupImg, objs: imgs },
  ];
  const out = [
    { id: "cpcs", label: "Defined CPCs", pic: ICONS.groupCpc, objs: cpcs },
    { id: "images", label: "CPC Images", pic: ICONS.groupImg, objs: imgs },
    { id: "undefined", label: "Undefined CPCs", pic: ICONS.group, objs: [], extra: [TEMPLATE_OBJ] },
  ];
  for (const name of Object.keys(S.groups).sort()) out.push({ id: "user:" + name, label: name, pic: ICONS.group, objs: groupObjects("user:" + name), user: true });
  return out;
}
function groupObjects(id) {
  if (id.startsWith("cps:")) {
    const img = allObjects().find((o) => o.kind === "image" && imgKey(o) === id.slice(4));
    return img ? cpObjects(img) : [];
  }
  if (id.startsWith("chpids:")) {
    const img = allObjects().find((o) => o.kind === "image" && imgKey(o) === id.slice(7));
    return img ? chpidObjects(img) : [];
  }
  if (id.startsWith("user:")) return (S.groups[id.slice(5)] || []).map(findObj).filter(Boolean);
  return groupsList().find((g) => g.id === id)?.objs || [];
}
function openGroup(id) { S.view = "groups"; S.viewSel = "groups"; S.group = id; S.sel.clear(); setHint(workHint()); render(); }

function groupIcon(g) {
  const key = "G:" + g.id;
  return iconEl({
    label: g.label, pic: g.pic, help: "group", hint: `${g.label}: ${g.objs.length} object(s)`,
    bg: markStyle(g.objs, true),
    classes: [S.sel.has(key) ? "selected" : ""],
    onclick: () => selectObj(key),
    ondblclick: () => openGroup(g.id),
    oncontextmenu: (e) => groupMenu(e, g),
    drag: () => { if (!S.sel.has(key)) { S.sel.clear(); S.sel.add(key); scheduleRender(); } return { type: "objects" }; },
    accept: { task: (d) => runTask(d.id, groupObjects(g.id)) },
  });
}

let shownObjects = [];   // the objects in the work area now (Select all, Lock all)
function renderWork() {
  let title = "", items = [];
  shownObjects = [];
  const crumb = (label, fn) => h("a", { onclick: fn }, label);
  if (S.view === "groups") {
    if (!S.group) {
      title = "Groups Work Area";
      items = groupsList().map(groupIcon);
      if (S.session.mode === "hmc" && S.conMsgs.length) { items.push(objectIcon(CONSOLE_OBJ)); shownObjects.push(CONSOLE_OBJ); }
    } else {
      let objs = groupObjects(S.group), label;
      const trail = [crumb("Groups", () => openGroup(null))];
      if (S.group.startsWith("cps:")) {
        const img = allObjects().find((o) => o.kind === "image" && imgKey(o) === S.group.slice(4));
        trail.push(" > ", crumb(S.session.mode === "se" ? "Images" : "CPC Images", () => openGroup("images")));
        label = img ? `${img.image.name} CPs` : "CPs";
      } else if (S.group.startsWith("chpids:")) {
        const img = allObjects().find((o) => o.kind === "image" && imgKey(o) === S.group.slice(7));
        trail.push(" > ", crumb(S.session.mode === "se" ? "Images" : "CPC Images", () => openGroup("images")));
        label = img ? `${img.image.name} CHPIDs` : "CHPIDs";
      } else label = groupsList().find((g) => g.id === S.group)?.label || S.group.replace(/^user:/, "");
      if (S.group === "undefined") objs = [TEMPLATE_OBJ];
      title = h("span", { class: "breadcrumb" }, ...trail, " > ", h("b", {}, label));
      shownObjects = objs;
      items = objs.map(objectIcon);
      if (!objs.length) items = [h("div", { class: "hint" }, {
        cpc: "No CPC.", cpcs: "No CPCs are defined. Use the Object Definition task list > Add Object Definition.",
        images: "No images. Select the CPC, then use the Operational Customization task list > New Image Profile.",
      }[S.group] || (S.group.startsWith("cps:") ? "The image has no CPs: it is not activated."
        : S.group.startsWith("chpids:") ? "The image has no channel paths: its activation profile defines no devices." : "This group is empty."))];
    }
  } else if (S.view === "exceptions") {
    title = "Exceptions Work Area";
    shownObjects = allObjects().filter(isException);
    items = shownObjects.map(objectIcon);
    if (!items.length) items = [h("div", { class: "hint" }, "No objects have an unacceptable status.")];
  } else if (S.view === "active") {
    title = "Active Tasks Work Area";
    items = [...WM.windows].filter((w) => w !== S.workplace && !w.isWindowList).map((w) =>
      iconEl({ label: w.title, pic: w.opts.icon || ICONS.active, hint: "Double-click to bring this window back", ondblclick: () => WM.restore(w) }));
    if (!items.length) items = [h("div", { class: "hint" }, "No tasks are running.")];
  } else if (S.view === "console") {
    const folder = S.consoleFolder;
    title = folder ? h("span", { class: "breadcrumb" }, crumb("Console Actions", () => { S.consoleFolder = null; render(); }), " > ", h("b", {}, settingsFolderName()))
      : "Console Actions Work Area";
    items = (folder ? settingsActions() : consoleActions()).map(([label, pic, fn]) =>
      iconEl({ label, pic, ondblclick: fn, help: "console", hint: label }));
  } else if (S.view === "tasklist") {
    title = "Task List Work Area";
    items = taskLists().map(([id, tl]) => iconEl({
      label: tl.name, pic: ICONS.tasklist, help: "view:tasklist", hint: `${tl.name}: ${tl.tasks.length} tasks`,
      classes: [S.taskListSel === id ? "selected" : "", S.taskList === id ? "current" : ""],
      onclick: () => { S.taskListSel = id; S.focusArea = "work"; render(); },
      ondblclick: () => { S.taskList = id; S.taskListSel = id; render(); },
    }));
  } else if (S.view === "books") {
    title = "Books Work Area";
    items = BOOKS().map(([label, url]) => iconEl({ label, pic: ICONS.book, help: "view:books", hint: label,
      ondblclick: () => window.open(url, "_blank", "noopener") }));
  }
  areas.workTitle.replaceChildren(title);
  areas.work.replaceChildren(...items);
}

// Online books: this console's guide, and the Hercules manuals when the
// server has them installed.
function BOOKS() {
  const b = [["Console Operations Guide", ROOT + "/books/console-guide"]];
  if (S.session.books) b.push(
    ["Hercules: Installation and Operation", ROOT + "/books/hercules/hercinst.html"],
    ["Hercules: Configuration File", ROOT + "/books/hercules/hercconf.html"],
    ["Hercules: System Messages", ROOT + "/books/hercules/hercmsg.html"],
    ["Hercules: Creating DASD", ROOT + "/books/hercules/hercload.html"],
    ["Hercules: Compressed DASD", ROOT + "/books/hercules/cckddasd.html"],
    ["Hercules: Frequently Asked Questions", ROOT + "/books/hercules/hercfaq.html"]);
  return b;
}

// Right-click on an empty spot of the work area.
function workMenu(e) {
  const at = { getBoundingClientRect: () => ({ left: e.clientX, bottom: e.clientY }) };
  const objs = shownObjects;
  const sort = setting("sort", "default");
  const setSort = (v) => () => { S.settings.sort = v; saveSettings(); render(); };
  WM.popup(at, [
    ["Select all", () => { for (const o of objs) S.sel.add(objKey(o)); render(); }, { disabled: singleSelect() || !objs.length }],
    ["Deselect all", () => { S.sel.clear(); render(); }, { disabled: !S.sel.size }],
    ["Lock all", () => setLock(objs, true), { disabled: !objs.some(LOCKABLE) }],
    ["Unlock all", () => setLock(objs, false), { disabled: !objs.some(LOCKABLE) }],
    null,
    ["Groups", groupsList().map((g) => [g.label, () => openGroup(g.id)])],
    ["Exceptions", () => setView("exceptions")],
    ["Active Tasks", () => setView("active")],
    ["Console Actions", consoleActions().map(([label, , fn]) => [label, fn])],
    ["Task List", () => setView("tasklist")],
    ["Books", () => setView("books")],
    ["Style Settings", [
      ["Console actions in default order", setSort("default"), { checked: sort !== "name" }],
      ["Console actions in ascending order by name", setSort("name"), { checked: sort === "name" }],
    ]],
  ]);
}

// The task lists as cascaded menus, with the tasks that apply to the targets.
function taskListCascades(targets) {
  return taskLists().map(([, tl]) => [tl.name,
    tl.tasks.filter((t) => taskApplies(TASKS[t], targets)).map((t) => [TASKS[t].label, () => runTask(t, targets)])])
    .filter(([, sub]) => sub.length);
}

function objectMenu(e, o) {
  const key = objKey(o);
  if (!S.sel.has(key)) { S.sel.clear(); S.sel.add(key); render(); }
  const targets = selected();
  const at = { getBoundingClientRect: () => ({ left: e.clientX, bottom: e.clientY }) };
  const items = [];
  const details = { cpc: "CPC Details", image: "Image Details", cp: "CP Details", chpid: "Channel Path Details" }[o.kind];
  if (details) items.push([details, () => openDetails([o])]);
  if (LOCKABLE(o)) items.push(["Toggle lock", () => setLock([o], !isLocked(o)), { checked: isLocked(o) }]);
  if (o.kind === "image" && S.session.mode === "se")
    items.push(["CPs", () => openGroup("cps:" + imgKey(o)), { disabled: !Object.keys(o.image.cpus || {}).length }]);
  if (o.kind === "image")
    items.push(["CHPIDs", () => openGroup("chpids:" + imgKey(o)), { disabled: !(o.image.chpids || []).length }]);
  if (o.kind === "template") items.push(["Add Object Definition", () => addObject()]);
  items.push(null, ...taskListCascades(targets));
  WM.popup(at, items);
}

function groupMenu(e, g) {
  const at = { getBoundingClientRect: () => ({ left: e.clientX, bottom: e.clientY }) };
  WM.popup(at, [["Open", () => openGroup(g.id)], null, ...taskListCascades(g.objs)]);
}

// The tasks the logged-on user's roles allow (the server's list).  Task
// lists show only those; a list with nothing but the message tasks is left out.
const TASK_PERM = { new_profile: "customize_profiles", mount: "mount_media", activity_profiles: "activity" };
const can = (id) => (S.session.tasks || []).includes(TASK_PERM[id] || id);
// Console Default User Settings, I/O Menus: tasks this console hides from its
// menus (the central storage subsystems, or the original distributed ways).
const hiddenTask = (id) => (S.session.hidden_tasks || []).includes(id);

function taskLists() {
  return Object.entries(TASK_LISTS[S.session.mode] || TASK_LISTS.se)
    .map(([id, tl]) => [id, { ...tl, tasks: tl.tasks.filter((t) => can(t) && !hiddenTask(t)) }])
    .filter(([, tl]) => tl.tasks.some((t) => !MSG.includes(t)));
}

function renderTasks(unread) {
  const lists = taskLists();
  if (!lists.some(([id]) => id === S.taskList)) S.taskList = lists[0][0];
  const tl = Object.fromEntries(lists)[S.taskList];
  areas.taskTitle.textContent = tl.name;
  const sel = selected();
  areas.tasks.replaceChildren(...tl.tasks.map((id) => {
    const t = TASKS[id];
    const ok = taskApplies(t, sel);
    return iconEl({
      label: t.label, pic: t.icon, help: "task:" + id, hint: ferriteRefusal(t, sel) || t.help,
      classes: [ok ? "" : "disabled", S.taskSel === id ? "selected" : "",
        id === "hwmsg" && unread.hw ? "flash" : "", id === "osmsg" && unread.os ? "flash-os" : ""],
      onclick: () => { S.taskSel = id; S.focusArea = "tasks"; render(); },
      ondblclick: () => runTask(id),
      drag: () => ({ type: "task", id }),
      accept: { objects: () => runTask(id) },
    });
  }));
}

function ringStep(d) {
  const ids = taskLists().map(([id]) => id);
  S.taskList = ids[(ids.indexOf(S.taskList) + d + ids.length) % ids.length];
  render();
}

function taskListMenu(e) {
  const anchor = { getBoundingClientRect: () => ({ left: e.clientX, bottom: e.clientY }) };
  WM.popup(anchor, taskLists().map(([id, tl]) => [tl.name, () => { S.taskList = id; render(); }, { checked: S.taskList === id }]));
}

function taskApplies(t, sel) {
  if (ferriteRefusal(t, sel)) return false;
  if (t.target === "none" || t.target === "any") return true;
  if (!sel.length) return false;
  const kinds = t.target === "both" ? ["cpc", "image"] : [].concat(t.target);
  return sel.every((o) => kinds.includes(o.kind));
}

// ------------------------------------------------------------------ tasks

// Task lists, laid out after the classic workplace.  Every list starts with
// the two message tasks.
const MSG = ["hwmsg", "osmsg"];
const TASK_LISTS = {
  se: {
    daily: { name: "Daily", tasks: [...MSG, "activate", "reset_normal", "deactivate", "start_all", "stop_all", "details"] },
    recovery: { name: "CPC Recovery", tasks: [...MSG, "start_all", "stop_all", "reset_normal", "reset_clear", "load", "load_media", "change_media", "mount", "power_on_reset", "psw_restart", "interrupt"] },
    custom: { name: "CPC Operational Customization", tasks: [...MSG, "profiles", "new_profile", "lp_add", "auto_activation", "scheduled_operations", "profile_data", "osa_facilities"] },
    config: { name: "CPC Configuration", tasks: [...MSG, "details", "media_library", "shadow_files", "sioc", "storage_info", "shared_io", "storage_systems", "tape_libraries", "io_config"] },
    chpid: { name: "CHPID Operations", tasks: [...MSG, "configure_chpid", "chpid_pd", "osa_facilities", "details"] },
    change: { name: "Change Management", tasks: [...MSG, "system_info"] },
    toolbox: { name: "CP Toolbox", tasks: [...MSG, "start_cp", "stop_cp", "display", "store_status", "psw_restart", "interrupt", "address_match", "hercules"] },
    monitor: { name: "Monitor", tasks: [...MSG, "monitors_dashboard", "activity", "activity_profiles"] },
    service: { name: "Service", tasks: [...MSG, "backup_critical", "restore_critical", "global_osa"] },
  },
  hmc: {
    daily: { name: "Daily", tasks: [...MSG, "activate", "reset_normal", "deactivate", "start_all", "stop_all", "grouping", "details"] },
    recovery: { name: "Recovery", tasks: [...MSG, "console3270", "consoleAscii", "load", "load_media", "change_media", "mount", "power_on_reset", "psw_restart", "reset_clear", "reset_normal", "single_object", "start_all", "stop_all", "interrupt"] },
    custom: { name: "Operational Customization", tasks: [...MSG, "profiles", "new_profile", "lp_add", "auto_activation", "scheduled_operations", "profile_data", "media_library", "shadow_files", "osa_facilities"] },
    chpid: { name: "CHPID Operations", tasks: [...MSG, "configure_chpid", "chpid_pd", "osa_facilities", "details"] },
    change: { name: "Change Management", tasks: [...MSG, "system_info"] },
    objdef: { name: "Object Definition", tasks: [...MSG, "add_object", "change_object", "remove_object"] },
    config: { name: "Configuration", tasks: [...MSG, "sioc", "io_config", "storage_systems", "tape_libraries"] },
    toolbox: { name: "CP Toolbox", tasks: [...MSG, "start_cp", "stop_cp", "display", "store_status", "psw_restart", "interrupt", "address_match", "dumps"] },
    monitor: { name: "Monitor", tasks: [...MSG, "monitors_dashboard", "activity", "activity_profiles"] },
    service: { name: "Service", tasks: [...MSG, "backup_critical", "restore_critical"] },
  },
};

const TASKS = {
  hwmsg: { label: "Hardware Messages", icon: ICONS.hwmsg, target: "any", help: "Messages from the hardware (Hercules) about the selected objects, or all objects" },
  osmsg: { label: "Operating System Messages", icon: ICONS.osmsg, target: ["image", "cpc"], help: "The operating system's console (SCLP), with a command line" },
  activate: { label: "Activate", icon: ICONS.power, target: "both", action: "activate", help: "Activate the selected images from their image profiles, or a CPC from its activation (reset) profile: a power-on reset if one is needed, then the profile's partitions in order, loaded as their image profiles say" },
  deactivate: { label: "Deactivate", icon: ICONS.powerOff, target: "both", action: "deactivate", confirm: true, help: "End the selected images, or every image of a CPC" },
  auto_activation: { label: "Automatic Activation", icon: ICONS.autoAct, target: "cpc", help: "Whether the CPC is activated automatically when power is restored (here: when its Support Element starts), with the reset profile it was last activated with" },
  scheduled_operations: { label: "Customize Scheduled Operations", icon: ICONS.schedule, target: "cpc", help: "Schedule Activate, Deactivate or Backup Critical Data of the selected CPCs to run at a later time, once or repeated; view, delete and sort the scheduled operations" },
  profile_data: { label: "Export/Import Profile Data", icon: ICONS.profileData, target: "cpc", help: "Export the CPC's activation profiles to the Support Element's hard drive or to removable media (a file), or import them from there" },
  backup_critical: { label: "Backup Critical Data", icon: ICONS.backup, target: "cpc", help: "Back up the critical data of the CPC's Support Element (its configuration, profiles, schedules and OSA configurations) to its hard drive, and copy a backup to removable media (a file)" },
  restore_critical: { label: "Restore Critical Data", icon: ICONS.restore, target: "cpc", help: "Restore the critical data of the CPC's Support Element from a backup on its hard drive or on removable media; the CPC must be deactivated" },
  power_on_reset: { label: "Power-on Reset", icon: ICONS.por, target: "cpc", help: "Initialize the CPC with a reset profile: every image is ended. Activate the CPC afterwards to activate its partitions." },
  reset_normal: { label: "Reset Normal", icon: ICONS.reset, target: "both", action: "reset_normal", confirm: true, help: "System reset" },
  reset_clear: { label: "Reset Clear", icon: ICONS.resetClear, target: "both", action: "reset_clear", confirm: true, help: "System reset with storage cleared" },
  load: { label: "Load", icon: ICONS.load, target: "image", help: "IPL from a device number or a .ins file" },
  configure_chpid: { label: "Configure Channel Path On/Off", icon: ICONS.chpidOnOff, target: "chpid", help: "Configure the selected channel paths on or off. Off detaches their devices from the image; the operating system is told, as for a real channel path." },
  chpid_pd: { label: "Channel Problem Determination", icon: ICONS.chpidPd, target: "chpid", help: "The devices on the selected channel paths: status, what is mounted and the I/O count" },
  osa_facilities: { label: "OSA Advanced Facilities", icon: ICONS.osa, target: ["chpid", "image", "cpc"], help: "Advanced facilities of an OSA channel (Hercules QETH or LCS, or a channel of 3270 devices): code level, card trace, port status and parameters, MAC address; for an OSE channel, OSA/SF configuration of the OSA Address Table (OAT); for an OSC channel, the OSA-ICC TN3270E server and session configuration, client connections and debug utilities" },
  global_osa: { label: "Global OSA Status", icon: ICONS.globalOsa, target: ["cpc"], help: "Every networking OSA channel (OSD, OSE) on the CPC with its PCHID, status, CHPID and port; Details for one" },
  io_config: { label: "Input/Output (I/O) Configuration", icon: ICONS.ioConfig, target: ["cpc"], help: "The CPC's IOCDSs (A0-A3): open, import and build IOCP source files, write protection, the channel paths, partitions and devices an IOCDS defines, and the device map of the files its devices use. A reset profile that names an IOCDS defines each partition's I/O from it (IOCP Mode)" },
  tape_libraries: { label: "Tape Libraries", icon: ICONS.tapeLib, target: ["cpc"], help: "Hercules extension: the virtual tape libraries (TS7700-style) cabled to the CPC's channels: their address, attachment key and CHPIDs, the virtual drives the partitions have, and the volumes mounted on them" },
  storage_systems: { label: "Storage Systems", icon: ICONS.storageSys, target: ["cpc"], help: "Hercules extension: the storage systems (DS8884, ESS 2105, RAMAC 2) cabled to the CPC's channels: their address, attachment key and CHPIDs, and the volumes the CPC may use" },
  shared_io: { label: "Shared I/O", icon: ICONS.sharedIo, target: ["cpc"], help: "The device controller of the DASD that partitions share (the reset profile's Shared I/O page): its devices, the partitions using them, start and stop" },
  storage_info: { label: "Storage Information", icon: ICONS.storageInfo, target: ["cpc"], help: "The storage installed for the CPC (the host's memory), and each partition's storage: in its profile, and while it is active, as Hercules has it" },
  system_info: { label: "System Information", icon: ICONS.sysinfo, target: ["cpc", "image"], help: "The CPC's machine type, model and serial number, the Hercules build, the host machine's processors and storage, and each image's resources" },
  mount: { label: "Mount Media", icon: ICONS.mount, target: "image", help: "Mount a tape, DASD or card file from the media library on a device of an active image, or unload a tape" },
  media_library: { label: "Media Library", icon: ICONS.media, target: ["cpc", "image"], help: "Upload, create, download and delete the tape, DASD and card image files kept on the CPC's Support Element" },
  start_all: { label: "Start All", icon: ICONS.start, target: "both", action: "start_all", help: "Start all CPs" },
  stop_all: { label: "Stop All", icon: ICONS.stop, target: "both", action: "stop_all", confirm: true, help: "Stop all CPs" },
  start_cp: { label: "Start", icon: ICONS.start, target: "cp", action: "start_cp", help: "Start the selected CPs (open an image's CPs from its right-click menu)" },
  stop_cp: { label: "Stop", icon: ICONS.stop, target: "cp", action: "stop_cp", confirm: true, help: "Stop the selected CPs" },
  psw_restart: { label: "PSW Restart", icon: ICONS.restart, target: ["image", "cp"], action: "psw_restart", confirm: true, help: "Restart interruption on the image's target CP, or on the selected CP" },
  interrupt: { label: "Interrupt", icon: ICONS.interrupt, target: ["image", "cp"], action: "interrupt", help: "External (interrupt key) interruption" },
  single_object: { label: "Single Object Operations", icon: ICONS.console, target: "cpc", help: "Work on the selected CPC's Support Element workplace from this HMC, as your HMC user" },
  add_object: { label: "Add Object Definition", icon: ICONS.addobj, target: "none", help: "Define a CPC by the address of its Support Element" },
  change_object: { label: "Change Object Definition", icon: ICONS.changeobj, target: "cpc", help: "Change the Support Element address, API token or name of the selected CPC's definition, for example after its SE moved; the CPC stays in its groups" },
  remove_object: { label: "Remove Object Definition", icon: ICONS.removeobj, target: "none", help: "Show or remove the defined Support Elements" },
  grouping: { label: "Grouping", icon: ICONS.grouping, target: "both", help: "Create, change or delete user-defined groups of CPCs and images" },
  console3270: { label: "Integrated 3270 Console", icon: ICONS.console3270, target: "image", hmcOnly: true, help: "The image's integrated 3270 console (the SCLP 3270 interface, Hercules' SYSG device), through the SE (one per image)" },
  consoleAscii: { label: "Integrated ASCII Console", icon: ICONS.consoleAscii, target: "image", hmcOnly: true, help: "The image's integrated ASCII console (the SCLP ASCII interface, SYSC), through the SE (one per image). Hercules has no SYSC device yet, so a 3215 or 1052 line-mode console stands in for it" },
  change_media: { label: "Change Removable Media", icon: ICONS.loadMedia, target: "image", help: "Put other software of the media library in the virtual DVD drive of an active image (the media assigned for the operating system's use), for example the z/VM RSU when the installation asks for it, or take the media out. The image is not loaded again." },
  load_media: { label: "Load from Removable Media or Server", icon: ICONS.loadMedia, target: "image", help: "Load system software or a utility program from software in the media library: an ISO image of a CD/DVD, or an archive, with .ins files. Optionally assign the media for the operating system's use (SCLP disk I/O)." },
  lp_add: { label: "Logical Processor Add", icon: ICONS.cpAdd, target: "image", help: "Add initial or reserved processors (CPs, zIIPs, IFLs, ICFs, and zAAPs where the machine has them) to an image: on the running system without reactivating it, in its activation profile, or both" },
  store_status: { label: "Store Status", icon: ICONS.store, target: ["image", "cp"], action: "store_status", help: "Store CP status at the save areas" },
  details: { label: "Details", icon: ICONS.details, target: ["cpc", "image", "cp", "chpid"], help: "Status and properties of the selected objects" },
  activity: { label: "System Activity", icon: ICONS.activity, target: "any", help: "Processor and channel activity of the selected CPCs (or all): a summary line per CPC, and for one CPC the activity of each partition, CP and channel path" },
  sioc: { label: "System Input/Output Configuration Analyzer", icon: ICONS.sioc, target: "cpc", help: "The CPC's I/O configuration (channel paths, partitions, control units and devices) in several views, filtered and sorted; File, Save Data writes it as a CSV file" },
  shadow_files: { label: "DASD Shadow Files", icon: ICONS.shadowFiles, target: "image", help: "Hercules extension: checkpoints of the selected images' compressed DASD volumes. Add a shadow file before a risky change, then back the change out or commit it" },
  activity_profiles: { label: "Customize Activity Profiles", icon: ICONS.activityProfiles, target: "cpc", help: "The CPC's system activity profiles: which partitions, processors and channel paths System Activity shows, and the thresholds above which activity is shown as high usage; assign the profile System Activity opens with" },
  monitors_dashboard: { label: "Monitors Dashboard", icon: ICONS.dashboard, target: "any", help: "An overview of the selected CPCs (or all): processor usage, channel activity and MIPS, with the details of each partition; Open Activity shows their system activity" },
  profiles: { label: "Customize Activation Profiles", icon: ICONS.profile, target: "both", help: "For a CPC, its reset and image profiles, and which reset profile is assigned as its activation profile; for an image, its image profile: processors, storage, load, I/O" },
  new_profile: { label: "New Image Profile", icon: ICONS.addobj, target: "cpc", help: "Define a new image on the selected CPC" },
  address_match: { label: "Stop on CP Address Match", icon: ICONS.addrMatch, target: ["image", "cp"], help: "Stop all CPs of the image when a CP is about to run an instruction at a given main storage address (or range); Reset removes the condition" },
  display: { label: "Alter/Display", icon: ICONS.display, target: ["image", "cp"], help: "Display PSW, registers and storage, and alter storage" },
  dumps: { label: "Dumps", icon: ICONS.dump, target: "image", help: "Ferrite: dump the image's storage, storage keys and CPUs to the Support Element, list the dumps it keeps, and download their parts" },
  hercules: { label: "Hercules Command", icon: ICONS.command, target: "image", help: "Enter a Hercules panel command (system programmer)" },
};

// Tasks that a CPC of a Ferrite Support Element does not have, and why.
const isFerrite = (cpc) => cpc?.se?.kind === "ferrite";
const FERRITE_BASIC = "a Ferrite CPC runs one S/370 image in basic mode, without partitions. Its processors and storage are in the CPC's cpc.toml.";
const FERRITE_NOT_YET = "the Support Element of a Ferrite CPC has no function for it yet.";
const FERRITE_ONLY = "it is a task of a Ferrite Support Element. HERC-SE's Support Element has no dumps: use the Hercules command, or the operating system's stand-alone dump.";
const FERRITE_HERC = "it belongs to HERC-SE's own Support Element.";
const FERRITE_S370 = "a System/370 does not have it.";
for (const [id, why] of Object.entries({
  new_profile: FERRITE_BASIC, lp_add: FERRITE_BASIC,
  osa_facilities: FERRITE_S370, load_media: FERRITE_S370, change_media: FERRITE_S370,
  storage_systems: FERRITE_HERC, tape_libraries: FERRITE_HERC, single_object: FERRITE_HERC, activity_profiles: FERRITE_HERC,
  configure_chpid: FERRITE_NOT_YET, shadow_files: FERRITE_NOT_YET,
})) TASKS[id].notFerrite = why;
TASKS.dumps.onlyFerrite = FERRITE_ONLY;
const ferriteRefusal = (t, sel) => (t.notFerrite && sel.some((o) => isFerrite(o.cpc)) ? `Not available for a Ferrite CPC: ${t.notFerrite}`
  : t.onlyFerrite && sel.some((o) => o.cpc && !isFerrite(o.cpc)) ? `Not available for a CPC of HERC-SE: ${t.onlyFerrite}` : "");

// Images that tasks act on: a CPC stands for its images; a CP stands for its
// image (with .cp naming the CP).
function expandImages(objs, pred = () => true) {
  const out = [], seen = new Set();
  for (const o of objs) {
    const list = o.kind === "cpc" ? o.cpc.images.map((image) => ({ kind: "image", cpc: o.cpc, image }))
      : o.kind === "image" ? [o] : o.kind === "cp" ? [{ kind: "image", cpc: o.cpc, image: o.image, cp: o.cp }] : [];
    for (const x of list) if (!seen.has(objKey(x)) && pred(x)) { seen.add(objKey(x)); out.push(x); }
  }
  return out;
}

async function runTask(id, sel = selected()) {
  const t = TASKS[id];
  if (!can(id)) return showError(`Your user ID is not authorized to perform ${t.label}.`, t.label);
  countLaunch(id);
  if (!taskApplies(t, sel)) {
    if (ferriteRefusal(t, sel)) return showError(ferriteRefusal(t, sel), t.label);
    const kinds = t.target === "both" ? ["cpc", "image"] : [].concat(t.target);
    const what = kinds.map((k) => ({ cpc: "CPCs", image: "images", cp: "CPs" }[k])).join(" or ");
    return showError(sel.length
      ? `${t.label} cannot be performed on the selected objects. It can be performed on ${what} only.`
      : `Select one or more ${what} in the work area before starting ${t.label}.`, t.label);
  }
  if (DISRUPTIVE.has(id) || id === "load") {
    const locked = sel.filter(isLocked);
    if (locked.length) return messageBox(t.label,
      `${t.label} is a disruptive task, and these objects are locked:\n\n${locked.map(objName).join("\n")}\n\n` +
      "To unlock an object, right-click it and select Toggle lock, or set Lock out disruptive tasks to No in its Details.",
      [["OK"]], { error: true, width: 520, height: 280 });
  }
  if (t.action) {
    // Activate and Deactivate of a CPC: the whole CPC, with its activation
    // (reset) profile, on its Support Element.
    const cpcs = (t.action === "activate" || t.action === "deactivate") ? sel.filter((o) => o.kind === "cpc") : [];
    const cpcIds = new Set(cpcs.map((o) => o.cpc.id));
    let objs;
    if (sel.every((o) => o.kind === "cp")) objs = sel;
    else {
      objs = expandImages(sel.filter((o) => !cpcs.includes(o))).filter((o) => !cpcIds.has(o.cpc.id));
      if (t.action === "activate") objs = objs.filter((o) => o.image.state === "not_activated");
      else objs = objs.filter((o) => o.image.state !== "not_activated");
    }
    if (!objs.length && !cpcs.length) return showError(t.action === "activate" ? "The selected images are already active." : "None of the selected images are active.", t.label);
    if (t.confirm || cpcs.length) {
      const ok = await confirmTask(t.label, [...cpcs, ...objs]);
      if (!ok) return;
    }
    relock(id, sel);
    return progress(t.label, [...cpcs, ...objs], (o, step) => o.kind === "cpc" ? runCpcTask(o.cpc, t.action, {}, step)
      : api("POST", imgPath(o.cpc.id, o.image.name, "actions/" + t.action), o.kind === "cp" ? { cpu: o.cp.slice(2) } : {}));
  }
  ({ single_object: singleObject, add_object: addObject, change_object: (sel) => sel.filter((o) => o.kind === "cpc").forEach((o) => changeObject(o.cpc.id.split(":")[0])), remove_object: objectDefs, hwmsg: openHwMessages, osmsg: openOsMessages,
     console3270: (s) => openConsoles(s, "3270"), consoleAscii: (s) => openConsoles(s, "ascii"), grouping: groupingTask,
     load: openLoad, load_media: openLoadMedia, change_media: openChangeMedia, lp_add: openLpAdd, details: openDetails, mount: mountMedia, media_library: mediaLibrary,
     configure_chpid: configureChpids, osa_facilities: (s) => osaFacilities(s), chpid_pd: (s) => s.forEach((o) => chpidDetails(o, true)), system_info: systemInfo, storage_info: storageInfo, shared_io: sharedIoWindow, storage_systems: storageSystemsWindow, tape_libraries: tapeLibrariesWindow, io_config: ioConfigWindow, global_osa: globalOsaStatus, shadow_files: (sel) => sel.filter((o) => o.kind === "image").forEach((o) => shadowFiles(o.cpc, o.image.name)), activity: openActivity, activity_profiles: (sel) => sel.filter((o) => o.kind === "cpc").forEach((o) => activityProfiles(o.cpc)), monitors_dashboard: monitorsDashboard, sioc: (sel) => sel.forEach((o) => siocAnalyzer(o.cpc)),
     power_on_reset: porWindow, auto_activation: autoActivation, scheduled_operations: scheduledOperations, profile_data: (sel) => sel.filter((o) => o.kind === "cpc").forEach((o) => profileData(o.cpc)),
     backup_critical: (sel) => sel.filter((o) => o.kind === "cpc").forEach((o) => backupWindow(o.cpc, false)),
     restore_critical: (sel) => sel.filter((o) => o.kind === "cpc").forEach((o) => backupWindow(o.cpc, true)), profiles: openProfiles, new_profile: newProfile, display: openDisplay, address_match: addressMatch, dumps: openDumps, hercules: openHercules })[id](sel);
}

// How many times the user has opened each task (Tasks Index, tree style).
function countLaunch(id) {
  const n = S.settings.taskCounts || (S.settings.taskCounts = {});
  n[id] = (n[id] || 0) + 1;
  saveSettings();
}

// Object Locking Settings > Relock after a task has been run.
function relock(id, sel) {
  if (!DISRUPTIVE.has(id) || !setting("relock", false)) return;
  setLock(sel.map((o) => (o.kind === "cp" || o.kind === "chpid" ? { kind: "image", cpc: o.cpc, image: o.image } : o)), true);
}

// Single Object Operations (HMC): the selected CPC's Support Element workplace,
// in a window on the HMC.  The HMC opens the session on the SE as this user.
const sooWindows = new Map();   // SE id -> window
function singleObject(sel) {
  for (const o of sel) {
    const se = o.cpc.se;
    if (!se?.id) { showError(`The Support Element of ${o.cpc.name} is not known.`, "Single Object Operations"); continue; }
    if (!se.reachable) { showError(`There is no communication with the Support Element of ${o.cpc.name}.`, "Single Object Operations"); continue; }
    if (se.kind === "ferrite") { showError(`The Support Element of ${o.cpc.name} is a Ferrite SE, which has no workplace of its own: use the HMC's tasks.`, "Single Object Operations"); continue; }
    if (sooWindows.has(se.id)) { WM.restore(sooWindows.get(se.id)); continue; }
    const frame = h("iframe", { class: "soo-frame", src: `${ROOT}/soo/${encodeURIComponent(se.id)}/`, title: `${o.cpc.name} Support Element` });
    const win = WM.create({
      title: `${o.cpc.name}: Single Object Operations`, width: 1180, height: 760, icon: ICONS.console,
      onClose: () => { sooWindows.delete(se.id); },
      content: (c) => { c.classList.add("soo"); c.append(frame); },
    });
    win.frame = frame;
    sooWindows.set(se.id, win);
  }
}
// Logoff in a Single Object Operations window ends that session: close it.
window.addEventListener("message", (e) => {
  if (e.origin !== location.origin || e.data?.type !== "soo-logoff") return;
  for (const w of sooWindows.values()) if (w.frame.contentWindow === e.source) w.close();
});

function confirmTask(label, objs) {
  return new Promise((resolve) => {
    const win = WM.create({
      title: `${label} Task Confirmation`, width: 460, height: 300, noMin: true, onClose: () => resolve(false),
      content: (c) => c.append(
        h("div", { style: { display: "flex", gap: "10px" } }, h("div", { html: ICONS.exceptions }),
          h("div", {}, h("p", {}, `Do you want to perform ${label} on the following objects?`),
            h("p", { class: "hint" }, "This may disrupt work in progress on these images."))),
        h("div", { class: "listbox sunken" }, h("table", { class: "details" },
          h("tr", {}, h("th", {}, "Object"), h("th", {}, "Status"), objs.some((o) => o.kind === "cpc") ? h("th", {}, "Profile") : null),
          objs.map((o) => h("tr", {}, h("td", {}, objName(o)), h("td", {}, objStatus(o)),
            objs.some((x) => x.kind === "cpc") ? h("td", {}, o.kind === "cpc" ? (o.profile || o.cpc.activation_profile || "DEFAULT") : "") : null)))),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: () => { win.opts.onClose = null; win.close(); resolve(true); } }, "Yes"),
          h("button", { onclick: () => win.close() }, "No"))),
    });
  });
}

function progress(label, objs, fn) {
  const rows = new Map();
  const win = WM.create({
    title: `${label} Progress`, width: 560, height: 280, icon: ICONS.active,
    content: (c) => c.append(
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("tr", {}, h("th", {}, "Object"), h("th", {}, "Status"), h("th", {}, "Time")),
        objs.map((o) => { const st = h("td", {}, "Function in progress"), tm = h("td", {}, ""); rows.set(objKey(o), [st, tm]); return h("tr", {}, h("td", {}, objName(o)), st, tm); }))),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
  Promise.all(objs.map(async (o) => {
    const [st, tm] = rows.get(objKey(o));
    const t0 = Date.now();
    try { const r = await fn(o, (text) => { st.textContent = text; }); st.textContent = typeof r === "string" ? r : "Success"; }
    catch (e) { st.textContent = "Failed: " + e.message; st.style.color = "#a00000"; }
    tm.textContent = ((Date.now() - t0) / 1000).toFixed(1) + " s";
  })).then(() => {
    win.setTitle(`${label} Progress - Completed`);
    if (WM.isMinimized(win)) WM.restore(win);    // show the final status
  });
  return win;
}

// ---------------------------------------------------------- hardware messages

async function loadHw(o) {
  const key = imgKey(o);
  if (S.hwLoaded.has(key)) return;
  const msgs = await api("GET", imgPath(o.cpc.id, o.image.name, "messages?kind=hw"));
  const have = new Set((S.hw.get(key) || []).map((m) => m.seq));
  S.hw.set(key, [...msgs.filter((m) => !have.has(m.seq)), ...(S.hw.get(key) || [])].sort((a, b) => a.seq - b.seq));
  S.hwLoaded.add(key);
}

// Hardware Messages: one page per selected object (a notebook tab each when
// there are several), oldest message first.  Deleted messages are removed
// from the console's message log.
async function openHwMessages(sel) {
  let objs = sel.filter((o) => o.kind !== "template").map((o) => (o.kind === "cp" ? { kind: "image", cpc: o.cpc, image: o.image } : o));
  if (!objs.length) objs = [...allObjects().filter((o) => o.kind === "cpc"), ...(S.conMsgs.length || S.session.mode === "hmc" ? [CONSOLE_OBJ] : [])];
  const seen = new Set();
  objs = objs.filter((o) => !seen.has(objKey(o)) && seen.add(objKey(o)));
  for (const o of objs) for (const x of expandImages([o])) { try { await loadHw(x); } catch (e) { console.warn(e); } }

  // Messages of one object: [{m, img}] where img is the image they came from.
  const messagesOf = (o) => o.kind === "console" ? S.conMsgs.map((m) => ({ m, img: null }))
    : expandImages([o]).flatMap((x) => (S.hw.get(imgKey(x)) || []).map((m) => ({ m, img: x })));
  const pages = objs.map((o) => {
    const body = h("tbody");
    const box = h("div", { class: "listbox sunken" }, h("table", { class: "details" },
      h("thead", {}, h("tr", {}, h("th", {}, "Date / Time"), o.kind === "cpc" ? h("th", {}, "Image") : null, h("th", {}, "Message"))), body));
    return { o, body, box, chosen: new Set(), rows: [] };
  });
  let current = pages[0];
  const nb = pages.length > 1 ? notebook(pages.map((p) => ({ title: `Hardware messages for ${objName(p.o)}`, tab: objName(p.o), el: p.box }))) : null;
  if (nb) {
    // Track the page shown, for the buttons.
    nb.el.querySelectorAll(".nb-tab").forEach((t, i) => t.addEventListener("click", () => { current = pages[i]; }));
    nb.el.querySelectorAll(".nb-foot .arrow").forEach((b) => b.addEventListener("click", () => {
      const i = [...nb.el.querySelectorAll(".nb-tab")].findIndex((t) => t.classList.contains("active"));
      current = pages[Math.max(0, i)];
    }));
  }
  const win = WM.create({
    title: "Hardware Messages", width: 860, height: 460, icon: ICONS.hwmsg,
    onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(nb ? nb.el : pages[0].box, h("div", { class: "buttons" },
      h("button", { onclick: details }, "Details..."),
      h("button", { onclick: () => del(false) }, "Delete"),
      h("button", { onclick: () => del(true) }, "Delete All"),
      h("button", { onclick: () => win.close() }, "Close"))),
  });
  function fill() {
    for (const p of pages) {
      if (p.o.kind === "console") S.conUnread = 0;
      for (const x of expandImages([p.o])) S.hwUnread.delete(imgKey(x));
      p.rows = messagesOf(p.o).sort((a, b) => a.m.time - b.m.time);
      const atBottom = p.box.scrollTop + p.box.clientHeight >= p.box.scrollHeight - 30;
      p.body.replaceChildren(...p.rows.map((r) => {
        const id = (r.img ? imgKey(r.img) : "") + "#" + r.m.seq;
        const tr = h("tr", { class: `sev-${r.m.severity}${p.chosen.has(id) ? " sel" : ""}`, onclick: (e) => {
          if (!(e.ctrlKey || e.metaKey)) { p.chosen.clear(); p.body.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel")); }
          if (p.chosen.has(id)) { p.chosen.delete(id); tr.classList.remove("sel"); } else { p.chosen.add(id); tr.classList.add("sel"); }
        } },
          h("td", {}, fmtTime(r.m.time)), p.o.kind === "cpc" ? h("td", {}, r.img.image.name) : null, h("td", { class: "mono" }, `${r.m.id} ${r.m.text}`));
        return tr;
      }));
      if (atBottom) p.box.scrollTop = p.box.scrollHeight;
    }
    scheduleRender();
  }
  const rowId = (r) => (r.img ? imgKey(r.img) : "") + "#" + r.m.seq;
  function details() {
    const rows = current.rows.filter((r) => current.chosen.has(rowId(r)));
    if (!rows.length) return showError("Select a message first.", "Hardware Messages");
    for (const r of rows) messageBox("Message Details", `${fmtTime(r.m.time)}  ${r.img ? objName(r.img) : objName(current.o)}\n\n${r.m.id} ${r.m.text}`, [["OK"]], { width: 600, height: 240 });
  }
  async function del(all) {
    const rows = all ? current.rows : current.rows.filter((r) => current.chosen.has(rowId(r)));
    if (!rows.length) return showError("Select the messages to delete first.", "Hardware Messages");
    if (!(await messageBox("Delete Messages", `Delete ${rows.length} message(s) for ${objName(current.o)}? Deleted messages cannot be shown again.`,
      [["Yes", true], ["No", false]]))) return;
    try {
      if (current.o.kind === "console") {
        const seq = rows.map((r) => r.m.seq);
        await api("POST", "/api/console/messages/delete", { seq });
        S.conMsgs = S.conMsgs.filter((m) => !seq.includes(m.seq));
      } else {
        const byImg = new Map();
        for (const r of rows) { const k = imgKey(r.img); if (!byImg.has(k)) byImg.set(k, [r.img, []]); byImg.get(k)[1].push(r.m.seq); }
        for (const [k, [img, seq]] of byImg) {
          await api("POST", imgPath(img.cpc.id, img.image.name, "messages/delete"), { seq });
          S.hw.set(k, (S.hw.get(k) || []).filter((m) => !seq.includes(m.seq)));
        }
      }
      current.chosen.clear();
      fill();
    } catch (e) { showError(e.message, "Hardware Messages"); }
  }
  let timer = null;
  const listener = (ev) => {
    if ((ev.type === "hwmsg" || ev.type === "conmsg") && win) { clearTimeout(timer); timer = setTimeout(fill, 150); }
  };
  S.listeners.add(listener);
  fill();
  for (const p of pages) p.box.scrollTop = p.box.scrollHeight;
}

// ---------------------------------------------------- operating system messages

const openOsWindows = new Map();   // image key -> window

function openOsMessages(sel) {
  for (const o of expandImages(sel)) osWindow(o);
}

async function osWindow(o) {
  const key = imgKey(o);
  if (openOsWindows.has(key)) { WM.focus(openOsWindows.get(key)); return; }
  S.osUnread.delete(key);
  scheduleRender();
  const out = h("div", { class: "console-out" });
  const cmd = h("input", { type: "text", style: { flex: 1 }, placeholder: "Command to the operating system" });
  const prio = h("input", { type: "checkbox" });
  const history = [];
  let hpos = 0;
  const send = async () => {
    const text = cmd.value;
    if (!text) return;
    history.push(text); hpos = history.length;
    cmd.value = "";
    try { await api("POST", imgPath(o.cpc.id, o.image.name, "actions/os_command"), { text, priority: prio.checked }); }
    catch (e) { showError(e.message, "Send Command"); }
  };
  cmd.addEventListener("keydown", (e) => {
    if (e.key === "Enter") send();
    else if (e.key === "ArrowUp" && hpos > 0) { cmd.value = history[--hpos]; e.preventDefault(); }
    else if (e.key === "ArrowDown") { hpos = Math.min(history.length, hpos + 1); cmd.value = history[hpos] || ""; e.preventDefault(); }
  });
  const append = (m) => {
    const atBottom = out.scrollTop + out.clientHeight >= out.scrollHeight - 30;
    out.append(h("div", { class: m.echo ? "echo" : "" }, m.text || " "));
    while (out.childElementCount > 3000) out.firstChild.remove();
    if (atBottom) out.scrollTop = out.scrollHeight;
  };
  const listener = (ev) => { if (ev.type === "osmsg" && evCpcId(ev) + "/" + ev.image === key) append(ev.msg); };
  const win = WM.create({
    title: `Operating System Messages - ${objName(o)}`, width: 760, height: 480, icon: ICONS.osmsg,
    onClose: () => { S.listeners.delete(listener); openOsWindows.delete(key); },
    content: (c) => c.append(out,
      h("div", { style: { display: "flex", gap: "6px", alignItems: "center", paddingTop: "6px" } },
        h("label", {}, "Command:"), cmd, isFerrite(o.cpc) ? null : h("label", {}, prio, "Priority"),
        h("button", { class: "default", onclick: send }, "Send"),
        isFerrite(o.cpc) ? null : h("button", { title: "Hercules extension: rules that answer messages", onclick: () => automaticOperator(o) }, "Automatic Operator..."),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  if (!S.osLoaded.has(key)) {
    try {
      const msgs = await api("GET", imgPath(o.cpc.id, o.image.name, "messages?kind=os"));
      const have = new Set((S.os.get(key) || []).map((m) => m.seq));
      S.os.set(key, [...msgs.filter((m) => !have.has(m.seq)), ...(S.os.get(key) || [])].sort((a, b) => a.seq - b.seq));
      S.osLoaded.add(key);
    } catch (e) { append({ text: "Could not read messages: " + e.message, echo: true }); }
  }
  for (const m of (S.os.get(key) || []).slice(-3000)) append(m);
  out.scrollTop = out.scrollHeight;
  S.listeners.add(listener);
  openOsWindows.set(key, win);
  cmd.focus();
}

// Automatic Operator (Hercules extension): rules that watch the image's
// messages, operating system console output included, and answer one with a
// reply to the operating system, a priority message or a Hercules command.
// Hercules matches POSIX extended regular expressions; $1-$9 in the answer
// stand for the target's groups.  The rules are kept in the image profile.
const HAO_ACTIONS = { reply: "Reply to the operating system", priority: "Priority message", command: "Hercules command" };
async function automaticOperator(o) {
  const T = `Automatic Operator - ${objName(o)}`;
  const path = imgPath(o.cpc.id, o.image.name, "hao");
  let data;
  try { data = await api("GET", path); } catch (e) { return showError(e.message, T); }
  let rules = data.rules.map((r) => ({ ...r })), chosen = rules.length ? 0 : -1, dirty = false;
  const edit = can("automatic_operator");
  const body = h("tbody"), note = h("span", { class: "hint" });
  const sample = h("input", { type: "text", style: { flex: 1 }, placeholder: "Paste a message here to see which rule answers it" });
  const result = h("div", { class: "hint", style: { minHeight: "1.2em" } });
  function fill() {
    body.replaceChildren(...rules.map((r, i) => h("tr", { class: (i === chosen ? "sel" : "") + (r.enabled ? "" : " dim"), onclick: () => { chosen = i; fill(); }, ondblclick: () => edit && ruleDialog(i) },
      h("td", {}, String(i + 1)), h("td", {}, r.enabled ? "Yes" : "No"), h("td", { class: "mono" }, r.target),
      h("td", {}, HAO_ACTIONS[r.action]), h("td", { class: "mono" }, r.text), h("td", {}, r.description || ""),
      h("td", { class: "num" }, r.hits == null ? "-" : String(r.hits)))));
    note.textContent = dirty ? "Changed: Save to keep the rules" + (data.active ? " and give them to Hercules." : ".")
      : data.active ? "The image is active: Hercules has these rules." : "The rules are given to Hercules when the image is activated.";
    test();
  }
  function test() {
    const msg = sample.value;
    if (!msg) { result.textContent = ""; return; }
    const hits = [];
    for (const [i, r] of rules.entries()) {
      if (!r.enabled) continue;
      let m;
      try { m = new RegExp(r.target).exec(msg); } catch { continue; }
      if (m) hits.push(`rule ${i + 1}: ${HAO_ACTIONS[r.action].toLowerCase()} "${r.text.replace(/\$(\d)/g, (_, g) => m[+g] ?? "")}"`);
    }
    result.textContent = hits.length ? "Answered by " + hits.join("; ") : "No enabled rule matches this message.";
  }
  sample.oninput = test;
  function ruleDialog(i) {
    const r = i == null ? { target: "", action: "reply", text: "", enabled: true, description: "" } : rules[i];
    const target = h("input", { type: "text", value: r.target, class: "mono", style: { width: "100%" } });
    const action = h("select", {}, Object.entries(HAO_ACTIONS).map(([v, t]) => h("option", { value: v, selected: v === r.action }, t)));
    const text = h("input", { type: "text", value: r.text, class: "mono", style: { width: "100%" } });
    const desc = h("input", { type: "text", value: r.description || "", maxlength: 64, style: { width: "100%" } });
    const on = h("input", { type: "checkbox", checked: r.enabled });
    const w = WM.create({
      title: i == null ? "Add Rule" : `Change Rule ${i + 1}`, width: 560, height: 300, noMin: true,
      content: (c) => c.append(h("div", { class: "form" },
        ...field("Description", desc),
        ...field("Message to match", target), h("div", {}), h("div", { class: "hint" }, "A regular expression, e.g. ^IEE800D REPLY (\\d+) "),
        ...field("Answer with", action),
        ...field("Answer", text), h("div", {}), h("div", { class: "hint" }, "$1-$9: the expression's groups, e.g. R $1,U"),
        h("div", {}), h("label", {}, on, " Enabled")),
        h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: () => {
            if (!target.value.trim() || !text.value.trim()) return showError("Give the message to match and the answer.", w.title);
            try { new RegExp(target.value); } catch (e) { return showError("The message to match is not a valid regular expression: " + e.message, w.title); }
            const nr = { ...r, target: target.value, action: action.value, text: text.value, description: desc.value, enabled: on.checked, hits: i == null ? null : r.hits };
            if (i == null) { rules.push(nr); chosen = rules.length - 1; } else rules[i] = nr;
            dirty = true; w.close(); fill();
          } }, "OK"),
          h("button", { onclick: () => w.close() }, "Cancel"))),
    });
  }
  const move = (d) => { const j = chosen + d; if (chosen < 0 || j < 0 || j >= rules.length) return; [rules[chosen], rules[j]] = [rules[j], rules[chosen]]; chosen = j; dirty = true; fill(); };
  async function save() {
    try {
      data = await api("PUT", path, { rules: rules.map(({ hits, ...r }) => r) });
      rules = data.rules.map((r) => ({ ...r })); dirty = false; fill();
      if (data.errors?.length) showError("Hercules did not take every rule:\n\n" + data.errors.join("\n"), T);
    } catch (e) { showError(e.message, T); }
  }
  async function refresh() { try { data = await api("GET", path); if (!dirty) rules = data.rules.map((r) => ({ ...r })); fill(); } catch (e) { showError(e.message, T); } }
  const win = WM.create({
    title: T, width: 980, height: 440, icon: ICONS.osmsg,
    menu: [["Rule", () => [
      ["Add...", () => ruleDialog(null), { disabled: !edit }],
      ["Change...", () => chosen >= 0 && ruleDialog(chosen), { disabled: !edit || chosen < 0 }],
      ["Delete", () => { rules.splice(chosen, 1); chosen = Math.min(chosen, rules.length - 1); dirty = true; fill(); }, { disabled: !edit || chosen < 0 }],
      null,
      ["Move Up", () => move(-1), { disabled: !edit || chosen < 1 }],
      ["Move Down", () => move(1), { disabled: !edit || chosen < 0 || chosen >= rules.length - 1 }]]],
      ["View", () => [["Refresh", refresh]]]],
    content: (c) => c.append(
      h("div", { class: "ext-banner" }, "Hercules extension: this task is not in the operations guides."),
      h("p", {}, "Each rule watches this image's messages, operating system console output included. Every enabled rule whose expression matches a message answers it, in order. Hits count the matches since the rules were given to Hercules."),
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["#", "Enabled", "Message to match", "Answer with", "Answer", "Description", "Hits"].map((x) => h("th", {}, x)))), body)),
      h("div", { style: { display: "flex", gap: "6px", alignItems: "center", marginTop: "6px" } }, h("label", {}, "Test:"), sample),
      result,
      h("div", { class: "buttons right" }, ...[note, h("span", { style: { flex: 1 } }),
        edit && h("button", { onclick: () => ruleDialog(null) }, "Add..."),
        edit && h("button", { class: "default", onclick: save }, "Save"),
        h("button", { onclick: () => win.close() }, "Close")].filter(Boolean))),
  });
  fill();
  return win;
}

// ------------------------------------------------------------------ load

function openLoad(sel) {
  const objs = expandImages(sel);
  if (objs.length !== 1) return showError("Select one image to load.", "Load");
  const o = objs[0];
  api("GET", imgPath(o.cpc.id, o.image.name, "profile")).then((prof) => {
    const ld = prof.load || {};
    const clear = h("input", { type: "radio", name: "ltype", checked: ld.clear !== false });
    const normal = h("input", { type: "radio", name: "ltype", checked: ld.clear === false });
    const addr = h("input", { id: "ld-addr", type: "text", value: ld.address || "", style: { width: "100%" } });
    const lp = h("input", { id: "ld-lp", type: "text", value: ld.loadparm || "", maxlength: 8, style: { width: "9em" } });
    const parm = h("input", { id: "ld-parm", type: "text", value: ld.parm || "", style: { width: "100%" } });
    const store = h("input", { type: "checkbox", checked: !!ld.store_status });
    const tmo = h("input", { id: "ld-tmo", type: "number", min: 60, max: 600, value: ld.timeout || 60, style: { width: "6em" } });
    const save = h("input", { type: "checkbox" });
    // Store status applies to a Normal load only.
    const sync = () => { store.disabled = clear.checked; if (clear.checked) store.checked = false; };
    clear.onchange = normal.onchange = sync;
    sync();
    const win = WM.create({
      title: `Load - ${objName(o)}`, width: 560, height: 430, icon: ICONS.load,
      content: (c) => c.append(
        h("fieldset", {}, h("legend", {}, "Load type"), h("label", {}, clear, "Clear"), "   ", h("label", {}, normal, "Normal")),
        h("div", { class: "form" },
          ...field("Load address", addr),
          h("div", {}), h("div", { class: "hint" }, "A device number (e.g. 0A80) or the path of a .ins file on the SE"),
          ...field("Load parameter", lp),
          ...field("OS parameter", parm),
          ...field("Time-out value", tmo, "60 to 600 seconds"),
          h("div", {}), h("label", {}, store, "Store status (Normal load only)"),
          h("div", {}), h("label", {}, save, "Save these values in the activation profile")),
        h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: go }, "OK"),
          h("button", { onclick: () => win.close() }, "Cancel"))),
    });
    async function go() {
      const t = +tmo.value;
      if (!(t >= 60 && t <= 600)) return showError("The time-out value is 60 to 600 seconds.", "Load");
      const body = { address: addr.value, loadparm: lp.value, parm: parm.value, clear: clear.checked,
        store_status: store.checked, timeout: t, save: save.checked };
      if (!(await confirmTask("Load", [o]))) return;
      win.close();
      relock("load", [o]);
      progress("Load", [o], () => runLoad(o, "load", body, t));
    }
  }).catch((e) => showError(e.message, "Load"));
}

// Load from Removable Media or Server (HMC and SE Operations Guides): first
// the source, then the software on it.  The sources here are the media
// library's software files (ISO images of a CD/DVD, or archives), with or
// without assigning the media for the operating system's use.
function openLoadMedia(sel) {
  const objs = expandImages(sel);
  const T = "Load from Removable Media or Server";
  if (objs.length !== 1) return showError("Select one image to load.", T);
  const o = objs[0];
  api("GET", `/api/cpcs/${encodeURIComponent(o.cpc.id)}/media`).then((lib) => {
    const soft = lib.files.filter((f) => f.kind === "software");
    const lib1 = h("input", { type: "radio", name: "lmsrc", checked: true });
    const lib2 = h("input", { type: "radio", name: "lmsrc" });
    const pick = h("select", { size: 6, style: { width: "100%" } }, soft.map((f, i) => h("option", { value: f.name, selected: i === 0 }, `${f.name}  (${fmtSize(f.size)})`)));
    const win = WM.create({
      title: T, width: 560, height: 400, icon: ICONS.loadMedia,
      content: (c) => c.append(
        h("p", {}, "Select the source of the software to load."),
        h("fieldset", {}, h("legend", {}, "Source"),
          h("div", {}, h("label", {}, lib1, "Media library")),
          h("div", {}, h("label", {}, lib2, "Media library and assign for operating system use"))),
        h("p", {}, "Software in the media library (ISO images and archives):"),
        soft.length ? pick : h("p", { class: "hint" }, "There is no software in the media library. Upload an ISO image or an archive with the Media Library task."),
        h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: next, disabled: !soft.length }, "OK"),
          h("button", { onclick: () => win.close() }, "Cancel"))),
    });
    async function next() {
      const media = pick.value;
      if (!media) return;
      let r;
      try { r = await api("GET", `/api/cpcs/${encodeURIComponent(o.cpc.id)}/media/${encodeURIComponent(media)}/ins`); }
      catch (e) { return showError(e.message, T); }
      win.close();
      const rows = r.ins.map((p, i) => ({ p, b: h("input", { type: "radio", name: "lmins", checked: i === 0 }) }));
      const w2 = WM.create({
        title: `${T} - ${objName(o)}`, width: 560, height: 360, icon: ICONS.loadMedia,
        content: (c) => c.append(
          h("p", {}, `Select the software or utility program to load from ${media}:`),
          h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
            h("thead", {}, h("tr", {}, h("th", {}, ""), h("th", {}, "Software"))),
            h("tbody", {}, rows.map((x) => h("tr", {}, h("td", {}, x.b), h("td", {}, x.p)))))),
          h("div", { class: "buttons right" },
            h("button", { class: "default", onclick: go }, "OK"),
            h("button", { onclick: () => w2.close() }, "Cancel"))),
      });
      async function go() {
        const ins = rows.find((x) => x.b.checked)?.p;
        if (!ins) return;
        if (!(await confirmTask(T, [o]))) return;
        w2.close();
        relock("load_media", [o]);
        progress(T, [o], () => runLoad(o, "load_media", { media, ins, assign: lib2.checked }, 600));
      }
    }
  }).catch((e) => showError(e.message, T));
}

// Change Removable Media: the virtual DVD drive of an active image.  The
// media assigned for the operating system's use (Load from Removable Media
// or Server, or this task) is changed to other software of the media
// library, or taken out, while the image runs: as an operator changes the
// disc in the drive when the operating system asks for the next one.
function openChangeMedia(sel) {
  const objs = expandImages(sel);
  const T = "Change Removable Media";
  if (objs.length !== 1) return showError("Select one image.", T);
  const o = objs[0];
  const live = () => S.cpcs.find((c) => c.id === o.cpc.id)?.images.find((i) => i.name === o.image.name) || o.image;
  if (live().state !== "active")
    return showError(`Image ${o.image.name} is not active: activate it, then use Load from Removable Media or Server.`, T);
  api("GET", `/api/cpcs/${encodeURIComponent(o.cpc.id)}/media`).then((lib) => {
    const soft = lib.files.filter((f) => f.kind === "software");
    const cur = live().removable_media || "";
    const pick = h("select", { size: 8, style: { width: "100%" } },
      soft.map((f, i) => h("option", { value: f.name, selected: cur ? f.name === cur : i === 0 }, `${f.name}  (${fmtSize(f.size)})${f.name === cur ? "  - in the drive" : ""}`)));
    const win = WM.create({
      title: `${T} - ${objName(o)}`, width: 560, height: 420, icon: ICONS.loadMedia,
      content: (c) => c.append(
        kv([["Image:", objName(o)], ["Media in the drive:", cur || "None"]]),
        h("p", {}, "Select the media to put in the image's drive (software in the media library):"),
        soft.length ? pick : h("p", { class: "hint" }, "There is no software in the media library. Upload an ISO image or an archive with the Media Library task."),
        h("p", { class: "hint" }, "The operating system reads the new media the next time it reads the drive; the image is not loaded again. " +
          "The media stays assigned for the operating system's use until it is removed, the image is deactivated, or it is loaded without assigning media."),
        h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: () => go(pick.value), disabled: !soft.length }, "Change"),
          h("button", { onclick: () => go(""), disabled: !cur }, "Remove"),
          h("button", { onclick: () => win.close() }, "Cancel"))),
    });
    async function go(media) {
      if (media === undefined || (media && media === cur && !(await messageBox(T, `${media} is already in the drive. Put it in again?`, [["Yes", true], ["No", false]])))) return;
      win.close();
      progress(T, [o], async (x, say) => {
        if (media) say(`Reading ${media}...`);
        const r = await api("POST", imgPath(o.cpc.id, o.image.name, "actions/change_media"), { media });
        return r.media ? `${r.media} is in the drive` : "The drive is empty";
      });
    }
  }).catch((e) => showError(e.message, T));
}

// Logical Processor Add (SE Operations Guide, CPC Operational Customization):
// raise an image's initial or reserved CPs on the running system, in its
// image profile, or both.  Values only go up.
// Processor types (SE Operations Guide, appendix A): general purpose CPs and
// the specialty engines, each with initial and reserved numbers.  The
// partition's mode decides which it can have; zAAPs exist only up to the
// zEC12/zBC12.  Hercules names a processor by its engine type: IP02 is a
// zIIP at CPU address 2.
const PTYPES = [["CP", "CP", "Central processors"], ["zAAP", "AP", "zSeries application assist processors"],
  ["zIIP", "IP", "System z integrated information processors"], ["IFL", "IL", "Integrated facilities for Linux"],
  ["ICF", "CF", "Internal coupling facility processors"]];
const PMODES = { "ESA/390": ["CP", "zAAP", "zIIP"], "ESA/390 TPF": ["CP"], "Coupling facility": ["CP", "ICF"],
  "LINUX Only": ["CP", "IFL"], "z/VM": ["CP", "zAAP", "zIIP", "IFL", "ICF"] };
const ZAAP_MACHINES = new Set(["2094", "2096", "2097", "2098", "2817", "2818", "2827", "2828"]);
const ptAllowed = (mode, machine) => (PMODES[mode] || PMODES["ESA/390"]).filter((t) => t !== "zAAP" || ZAAP_MACHINES.has(String(machine)));
const ptOfCode = (code) => (PTYPES.find((x) => x[1] === code) || ["CP"])[0];
const ptEmpty = () => Object.fromEntries(PTYPES.map(([t]) => [t, [0, 0]]));
const ptProfile = (im) => im.processors || Object.assign(ptEmpty(), { CP: [im.numcpu || 1, Math.max((im.maxcpu || 0) - (im.numcpu || 1), 0)] });
function ptRunning(im) {
  const out = ptEmpty();
  const online = new Set(Object.keys(im.cpus || {}).map((k) => parseInt(k.slice(2), 16)));
  for (let a = 0; a < (im.run_maxcpu || 0); a++) out[ptOfCode((im.engines || [])[a] || "CP")][online.has(a) ? 0 : 1]++;
  return out;
}
const ptDescribe = (procs, k = 0) => PTYPES.map(([t]) => (procs[t]?.[k] ? `${procs[t][k]} ${t}` : "")).filter(Boolean).join(", ") || "none";

function openLpAdd(sel) {
  const objs = expandImages(sel);
  if (objs.length !== 1) return showError("Select one image.", "Logical Processor Add");
  const o = objs[0];
  const im = () => (S.cpcs.find((c) => c.id === o.cpc.id)?.images || []).find((x) => x.name === o.image.name) || o.image;
  const types = ptAllowed(im().mode || "ESA/390", o.cpc.type);
  const N = () => h("input", { type: "number", min: 0, max: 64, style: { width: "4.5em" } });
  const inputs = Object.fromEntries(types.map((t) => [t, [N(), N()]]));
  const cells = Object.fromEntries(types.map((t) => [t, [0, 1, 2, 3].map(() => h("td", { class: "num" }))]));
  const err = h("div", { class: "hint", style: { color: "#a00000", minHeight: "1.2em" } });
  function fill() {
    const i = im();
    const active = !!i.run_maxcpu;
    const run = ptRunning(i), prof = ptProfile(i);
    for (const t of types) {
      const [ri, rr, pi, pr] = cells[t];
      ri.textContent = active ? run[t][0] : "-"; rr.textContent = active ? run[t][1] : "-";
      pi.textContent = prof[t][0]; pr.textContent = prof[t][1];
    }
    chg.disabled = both.disabled = !active;
    return { active, run, prof };
  }
  const chg = h("button", { onclick: () => go("change") }, "Change Running System");
  const sav = h("button", { onclick: () => go("save") }, "Save to Profiles");
  const both = h("button", { onclick: () => go("both") }, "Save and Change");
  const win = WM.create({
    title: `Logical Processor Add - ${objName(o)}`, width: 720, height: 400, icon: ICONS.cpAdd, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(
      h("p", {}, `Increase the initial or reserved processors of the partition (mode ${im().mode || "ESA/390"}). Initial processors are online; reserved processors can be configured online later by the operating system.`),
      h("div", { class: "listbox sunken", style: { flex: 1, minHeight: "150px" } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, h("th", {}, "Processor type"), h("th", {}, "Running initial"), h("th", {}, "Running reserved"),
          h("th", {}, "Profile initial"), h("th", {}, "Profile reserved"), h("th", {}, "New initial"), h("th", {}, "New reserved"))),
        h("tbody", {}, types.map((t) => h("tr", {}, h("td", { title: PTYPES.find((x) => x[0] === t)[2] }, t), ...cells[t],
          h("td", {}, inputs[t][0]), h("td", {}, inputs[t][1])))))),
      h("p", { class: "hint" }, "Initial and reserved processors together at most 64. Reserved processors can be added to the running system only while its CPs are stopped (Hercules MAXCPU)."),
      err,
      h("div", { class: "buttons right" }, chg, sav, both, h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  const v = fill();
  for (const t of types) { const src = v.active ? v.run : v.prof; inputs[t][0].value = src[t][0]; inputs[t][1].value = src[t][1]; }
  const listener = (ev) => { if ((ev.type === "status" && evCpcId(ev) + "/" + ev.image === imgKey(o)) || ev.type === "inventory") fill(); };
  S.listeners.add(listener);
  async function go(mode) {
    err.textContent = "";
    const processors = ptEmpty();
    for (const t of types) processors[t] = [+inputs[t][0].value || 0, +inputs[t][1].value || 0];
    try {
      await api("POST", imgPath(o.cpc.id, o.image.name, "actions/lp_add"), { processors, mode });
      win.close();
      messageBox("Logical Processor Add", { change: "The running system was changed.", save: "The image profile was saved; the change takes effect at the next activation.", both: "The running system was changed and the image profile saved." }[mode], [["OK", null]]);
    } catch (e) { err.textContent = e.message; }
  }
}

// A load runs on in the SE after the request returns: its outcome comes as
// a "load" event.  Events are collected from before the request is sent, so
// an outcome that arrives first is not missed.
function runLoad(o, action, body, timeout) {
  const key = imgKey(o);
  const seen = [];
  let wake = null;
  const listener = (ev) => { if (ev.type === "load" && evCpcId(ev) + "/" + ev.image === key) { seen.push(ev); if (wake) wake(); } };
  S.listeners.add(listener);
  return api("POST", imgPath(o.cpc.id, o.image.name, "actions/" + action), body).then((r) => new Promise((resolve, reject) => {
    const limit = setTimeout(() => finish(null), (timeout + 30) * 1000);
    function finish(ev) {
      clearTimeout(limit);
      S.listeners.delete(listener);
      if (!ev) reject(new Error("The Support Element did not report the outcome of the load"));
      else if (ev.ok) resolve(ev);
      else reject(new Error(ev.text));
    }
    wake = () => { const ev = seen.find((e) => e.id === r.load); if (ev) finish(ev); };
    wake();
  }), (e) => { S.listeners.delete(listener); throw e; });
}

// A CPC task (Activate, Deactivate, Power-on reset) runs on the SE, which
// reports its steps and outcome as cpctask events.
function runCpcTask(cpc, action, body, step = () => {}) {
  const seen = [];
  let wake = null;
  const listener = (ev) => { if (ev.type === "cpctask" && evCpcId(ev) === cpc.id) { seen.push(ev); if (wake) wake(); } };
  S.listeners.add(listener);
  return api("POST", `/api/cpcs/${encodeURIComponent(cpc.id)}/actions/${action}`, body).then((r) => new Promise((resolve, reject) => {
    let n = 0;
    wake = () => {
      for (; n < seen.length; n++) {
        const ev = seen[n];
        if (ev.id !== r.task) continue;
        if (ev.step) step(ev.step + "...");
        if (ev.done) { S.listeners.delete(listener); return ev.ok ? resolve(ev.text) : reject(new Error(ev.text)); }
      }
    };
    wake();
  }), (e) => { S.listeners.delete(listener); throw e; });
}

// ------------------------------------------------------------------ details

function openDetails(sel) {
  for (const o of sel) ({ cpc: cpcDetails, image: imageDetails, cp: cpDetails, chpid: (x) => chpidDetails(x, false) }[o.kind] || (() => {}))(o);
}

function kv(rows) {
  return h("table", { class: "details" }, rows.map(([k, v]) => h("tr", {}, h("td", { style: { width: "40%" } }, k), h("td", { class: "mono" }, v ?? ""))));
}

// "Lock out disruptive tasks: Yes / No" on an object's Instance Information page.
function lockoutField(o) {
  const name = "lock-" + Math.random().toString(36).slice(2);
  const yes = h("input", { type: "radio", name, checked: isLocked(o) });
  const no = h("input", { type: "radio", name, checked: !isLocked(o) });
  return h("fieldset", {}, h("legend", {}, "Lock out disruptive tasks"),
    h("label", {}, yes, "Yes"), "   ", h("label", {}, no, "No"), "   ",
    h("button", { onclick: () => setLock([o], yes.checked) }, "Apply"));
}

function imageDetails(o) {
  const inst = h("div"), procs = h("div");
  const key = imgKey(o);
  const lock = lockoutField(o);
  const fill = () => {
    const cpc = S.cpcs.find((c) => c.id === o.cpc.id);
    const im = cpc && cpc.images.find((x) => x.name === o.image.name);
    if (!im) return;
    inst.replaceChildren(kv([
      ["Image name", im.name], ["CPC", cpc.name], ["Description", im.description],
      ["Status", im.status], ["Acceptable status", acceptableFor(o).join(", ") || "(none)"], ["Activation profile", im.name],
      ["Mode", im.mode || "ESA/390"], ["Initial processors", ptDescribe(ptProfile(im), 0)], ["Reserved processors", ptDescribe(ptProfile(im), 1)],
      ...(im.run_maxcpu ? [["Running processors", `${ptDescribe(ptRunning(im), 0)} online; ${ptDescribe(ptRunning(im), 1)} reserved`]] : []),
      ["Main storage", `${im.mainsize} MB`],
      ["PSW (" + (im.target_cpu || "-") + ")", im.psw || "-"],
      ["Disabled wait PSW", im.disabled_wait || "-"],
      ["Test mode", im.address_match ? `Stop on CP address match ${im.address_match.from}${im.address_match.to !== im.address_match.from ? "-" + im.address_match.to : ""}` : "-"],
      ["MIPS", im.mips?.toFixed?.(2)], ["SIO rate", im.sios],
      ["Activated", im.activated_at ? fmtTime(im.activated_at) : "-"],
      ["Unread hardware messages", S.hwUnread.get(key) || 0],
    ]), lock);
    procs.replaceChildren(h("table", { class: "details" },
      h("tr", {}, h("th", {}, "CP"), h("th", {}, "State"), h("th", {}, "Utilization")),
      Object.entries(im.cpus || {}).map(([cp, v]) => h("tr", {}, h("td", {}, cp), h("td", {}, v.state),
        h("td", {}, h("div", { class: "bar sunken" }, h("div", { style: { width: (v.util || 0) + "%" } }), h("span", {}, v.util == null ? "-" : v.util + "%")))))));
  };
  const listener = (ev) => { if (ev.type === "status" && evCpcId(ev) + "/" + ev.image === key) fill(); };
  const nb = notebook([{ title: "Instance Information", tab: "Instance", el: inst }, { title: "Processors", tab: "Processors", el: procs },
    { title: "Acceptable Status", tab: "Acceptable Status", el: acceptablePage(o) }]);
  const win = WM.create({
    title: `${objName(o)} Details`, width: 620, height: 500, icon: ICONS.details, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(nb.el, h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
  S.listeners.add(listener);
  fill();
}

function cpDetails(o) {
  const inst = h("div");
  const fill = () => {
    const cpc = S.cpcs.find((c) => c.id === o.cpc.id);
    const im = cpc && cpc.images.find((x) => x.name === o.image.name);
    const v = (im?.cpus || {})[o.cp];
    const cur = im ? { kind: "cp", cpc, image: im, cp: o.cp } : o;
    const pt = PTYPES.find((x) => x[1] === o.cp.slice(0, 2));
    inst.replaceChildren(kv([["CP", o.cp], ["Processor type", pt ? `${pt[0]} (${pt[2]})` : o.cp.slice(0, 2)], ["CPU address", o.cp.slice(2)], ["Image", `${o.cpc.name}.${o.image.name}`], ["Status", objStatus(cur)],
      ["Utilization", v && v.util != null ? v.util + "%" : "-"], ["Target CP for PSW display", im?.target_cpu === o.cp.slice(2) ? "Yes" : "No"]]));
  };
  const listener = (ev) => { if (ev.type === "status" && evCpcId(ev) + "/" + ev.image === imgKey(o)) fill(); };
  const nb = notebook([{ title: "CP Information", tab: "Instance", el: inst }, { title: "Acceptable Status", tab: "Acceptable Status", el: acceptablePage(o) }]);
  const win = WM.create({
    title: `${objName(o)} Details`, width: 560, height: 420, icon: ICONS.details, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(nb.el, h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
  S.listeners.add(listener);
  fill();
}

// Channel path details; with devicesFirst, the Channel Problem Determination
// view: the devices on the path, their status, media and I/O count.
function chpidDetails(o, devicesFirst) {
  const inst = h("div"), devBody = h("tbody"), devHint = h("p", { class: "hint" });
  const fillInst = () => {
    const cpc = S.cpcs.find((c) => c.id === o.cpc.id);
    const im = cpc && cpc.images.find((x) => x.name === o.image.name);
    const c = (im?.chpids || []).find((x) => x.id === o.chpid);
    inst.replaceChildren(kv([["Channel path (CSS.CHPID)", "0." + o.chpid], ["Image", `${o.cpc.name}.${o.image.name}`],
      ["Status", c?.status || "Not defined"], ["Configured", c?.status === "Stopped" ? "Off" : c?.status === "Operating" ? "On" : "-"],
      ["Channel type", ({ OSD: "OSD (OSA-Express, QDIO: Hercules QETH)", OSE: "OSE (OSA-Express, non-QDIO: Hercules LCS)", CTC: "CTC (channel-to-channel)", FC: "Hercules emulated" })[c?.type] || "Hercules emulated"],
      ["Devices", (c?.devices || []).join(" ")]]));
  };
  const loadDevices = async () => {
    try {
      const r = await api("GET", imgPath(o.cpc.id, o.image.name, "devices"));
      const devs = r.devices.filter((d) => d.chpid === o.chpid);
      devHint.textContent = r.live ? "From the running image (Hercules device list)." : "The image is not active: devices as defined in its activation profile.";
      devBody.replaceChildren(...devs.map((d) => h("tr", { class: d.offline ? "sev-W" : "" },
        h("td", {}, d.devnum), h("td", {}, d.type),
        h("td", {}, d.offline ? "Offline (path off)" : r.live ? (/\bbusy\b/.test(d.info) ? "Busy" : "Online") : "Defined"),
        h("td", {}, d.media || d.file || d.storage || ""), h("td", { class: "num" }, d.io ?? ""), h("td", { class: "mono" }, d.info))));
    } catch (e) { devHint.textContent = e.message; }
  };
  const devPage = h("div", {}, devHint, h("div", { class: "listbox sunken" }, h("table", { class: "details" },
    h("thead", {}, h("tr", {}, ...["Device", "Type", "Status", "Media", "I/O count", "Hercules"].map((t) => h("th", {}, t)))), devBody)),
    h("div", { class: "buttons" }, h("button", { onclick: loadDevices }, "Refresh")));
  const pages = [{ title: "Channel Path Information", tab: "Instance", el: inst },
    { title: "Devices", tab: "Devices", el: devPage },
    { title: "Acceptable Status", tab: "Acceptable Status", el: acceptablePage(o) }];
  if (devicesFirst) pages.unshift(pages.splice(1, 1)[0]);
  const nb = notebook(pages);
  const listener = (ev) => { if (ev.type === "status" || ev.type === "inventory") fillInst(); };
  const win = WM.create({
    title: devicesFirst ? `Channel Problem Determination - ${objName(o)}` : `${objName(o)} Details`,
    width: 720, height: 440, icon: devicesFirst ? ICONS.chpidPd : ICONS.details, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(nb.el, h("div", { class: "buttons right" },
      ...(OSA_TYPES.includes(chpidRecord(o)?.type) && can("osa_facilities")
        ? [h("button", { onclick: () => osaFacilities([o]) }, "Advanced Facilities...")] : []),
      h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
  S.listeners.add(listener);
  fillInst(); loadDevices();
}

// Configure Channel Path On/Off: the selected paths with their state; Toggle
// marks a path to change, Apply changes them.
function configureChpids(sel) {
  const rows = sel.map((o) => ({ o, status: objStatus(o), toggle: false }));
  const body = h("tbody");
  let cur = 0;
  const target = (r) => (r.status === "Stopped") !== r.toggle ? "Off" : "On";
  const fill = () => body.replaceChildren(...rows.map((r, i) => h("tr", { class: i === cur ? "sel" : "", onclick: () => { cur = i; fill(); } },
    h("td", {}, "0." + r.o.chpid), h("td", {}, `${r.o.cpc.name}.${r.o.image.name}`), h("td", {}, r.status),
    h("td", {}, r.status === "Not activated" ? "-" : r.status === "Stopped" ? "Off" : "On"),
    h("td", { style: { fontWeight: r.toggle ? "bold" : "" } }, r.status === "Not activated" ? "-" : target(r)))));
  const toggle = (rs) => { rs.forEach((r) => { if (r.status !== "Not activated") r.toggle = !r.toggle; }); fill(); };
  const win = WM.create({
    title: "Configure Channel Path On/Off", width: 640, height: 380, icon: ICONS.chpidOnOff,
    content: (c) => c.append(
      h("p", {}, "Select a channel path and Toggle it, then Apply. Configuring a path off detaches its devices from the image."),
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["CHPID", "Image", "Status", "Current state", "Desired state"].map((t) => h("th", {}, t)))), body)),
      h("div", { class: "buttons right" },
        h("button", { onclick: () => toggle([rows[cur]]) }, "Toggle"),
        h("button", { onclick: () => { rows.forEach((r) => { r.toggle = r.status === "Stopped"; }); fill(); } }, "Toggle All On"),
        h("button", { onclick: () => { rows.forEach((r) => { r.toggle = r.status === "Operating"; }); fill(); } }, "Toggle All Off"),
        h("button", { class: "default", onclick: apply }, "Apply"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  fill();
  async function apply() {
    const changes = rows.filter((r) => r.toggle && r.status !== "Not activated");
    if (!changes.length) return showError("No channel path is marked to change. Select one and click Toggle.", "Configure Channel Path On/Off");
    const off = changes.filter((r) => target(r) === "Off");
    if (off.length && !(await messageBox("Configure Channel Path On/Off",
      `Configuring these channel paths off detaches their devices from the image, and the operating system loses access to them:\n\n${off.map((r) => objName(r.o)).join("\n")}\n\nContinue?`,
      [["Yes", true], ["No", false]], { width: 520, height: 280 }))) return;
    win.close();
    progress("Configure Channel Path On/Off", changes.map((r) => r.o),
      (o) => api("POST", imgPath(o.cpc.id, o.image.name, "actions/configure_chpid"),
        { chpid: o.chpid, online: target(changes.find((r) => r.o === o)) === "On" }));
  }
}

// ------------------------------------------------- OSA Advanced Facilities
// After "OSA/SF on the Hardware Management Console" (SC14-7580-02, HMC 2.13.0)
// and the OSA-Express Implementation Guide (SG24-5948, appendix C).  OSA
// channels are Hercules QETH devices (OSD) and LCS devices (OSE).  OSA/SF is
// part of the task: Card specific advanced facilities has the panel and manual
// configuration of an OSE channel, Activate configuration and Display OAT entries.
const OSA_TYPES = ["OSD", "OSE", "OSC"];
function chpidRecord(o) {
  const cpc = S.cpcs.find((c) => c.id === o.cpc.id);
  const im = cpc && cpc.images.find((x) => x.name === o.image.name);
  return (im?.chpids || []).find((x) => x.id === o.chpid);
}
function osaChannels(sel) {
  const out = [], seen = new Set();
  const add = (o) => { const k = objKey(o); if (!seen.has(k)) { seen.add(k); out.push(o); } };
  for (const o of sel) {
    if (o.kind === "chpid") add(o);
    else for (const im of expandImages([o])) chpidObjects(im).forEach(add);
  }
  return out.map((o) => ({ o, c: chpidRecord(o) })).filter((x) => x.c && OSA_TYPES.includes(x.c.type));
}
const osaPath = (o, rest = "") => imgPath(o.cpc.id, o.image.name, `osa/${o.chpid}${rest}`);
const osaAction = (o, action, body = {}) => api("POST", imgPath(o.cpc.id, o.image.name, "actions/" + action), { chpid: o.chpid, ...body });
const osaTitle = (name, o) => `${name} - ${o.cpc.name}`;
const osaChan = (o) => (S.cpcs.find((c) => c.id === o.cpc.id)?.images.length > 1 ? `${o.chpid} (${o.image.name})` : o.chpid);
function saveText(name, text, type = "text/plain") {
  const a = h("a", { href: URL.createObjectURL(new Blob([text], { type })), download: name });
  document.body.append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}
const osaFail = (title) => (e) => showError(e.message, title);

// The task: the OSA channels of the selected CPCs, images or channel paths.
// Channels that are not available are listed first, as on the HMC.
async function osaFacilities(sel) {
  const chans = osaChannels(sel);
  const cpcName = chans[0]?.o.cpc.name || sel[0]?.cpc?.name || "";
  const title = osaTitle("OSA Advanced Facilities", { cpc: { name: cpcName } });
  if (!chans.length) return showError("The selected objects have no OSA channels. An OSA channel is a QETH device group (channel type OSD), " +
    "an LCS device group (channel type OSE), or a channel path of 3270 and 3287 devices (channel type OSC, OSA-ICC) in an image's activation profile.", "OSA Advanced Facilities");
  const ok = chans.filter((x) => x.c.status === "Operating");
  const off = chans.filter((x) => x.c.status !== "Operating");
  if (off.length) await messageBox(title, "The following channels are not available:\n\n" +
    off.map((x) => `${osaChan(x.o)}  ${x.c.type}  ${x.c.status === "Stopped" ? "configured off" : "image not active"}`).join("\n") +
    "\n\nOSA advanced facilities can be used only on channels that are online.", [["OK"]], { width: 480, height: 200 + off.length * 16 });
  if (!ok.length) return;
  if (ok.length === 1 && sel.length === 1 && sel[0].kind === "chpid") return osaMain(ok[0].o);
  const name = "osach-" + Math.random().toString(36).slice(2);
  const radios = ok.map((x, i) => h("input", { type: "radio", name, checked: i === 0 }));
  const win = WM.create({
    title, width: 420, height: 200 + ok.length * 24, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(h("p", {}, 'Select a channel ID and click "OK".'),
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, h("th", {}, "Select"), h("th", {}, "Channel ID"), h("th", {}, "Channel Type"))),
        h("tbody", {}, ...ok.map((x, i) => h("tr", { ondblclick: () => { radios[i].checked = true; go(); } },
          h("td", {}, radios[i]), h("td", {}, osaChan(x.o)), h("td", {}, x.c.type)))))),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: go }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function go() { const i = radios.findIndex((r) => r.checked); win.close(); osaMain(ok[i].o); }
}

// "Select a function and click OK": a header, radio choices, OK / Cancel.
// Choices that Hercules cannot emulate are shown, greyed out.
function functionWindow(title, header, choices, { keep = false, intro = 'Select a function and click "OK".', legend = "" } = {}) {
  const name = "fn-" + Math.random().toString(36).slice(2);
  const first = choices.findIndex((x) => !x.disabled);
  const radios = choices.map((c, i) => h("input", { type: "radio", name, disabled: !!c.disabled, checked: i === first }));
  const list = choices.map((c, i) => h("label", { class: c.disabled ? "disabled" : "", style: { display: "block", margin: "3px 0" },
    title: c.disabled ? c.disabled : "", ondblclick: () => !c.disabled && ok() }, radios[i], " " + c.label));
  const win = WM.create({
    title, width: 520, height: 170 + header.length * 20 + choices.length * 24, icon: ICONS.osa, noMin: true,
    content: (cnt) => cnt.append(kv(header), h("p", { style: { margin: "6px 0 2px" } }, intro),
      legend ? h("fieldset", {}, h("legend", {}, legend), ...list) : h("div", {}, ...list),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: ok }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function ok() { const i = radios.findIndex((r) => r.checked); if (i < 0) return; if (!keep) win.close(); choices[i].run(); }
  return win;
}
const NOT_EMULATED = "Not emulated by Hercules";

async function osaCard(o, title) {
  try { return await api("GET", osaPath(o)); } catch (e) { showError(e.message, title); return null; }
}

// The standard channel Advanced Facilities window (SC14-7580 figure 2).
async function osaMain(o) {
  const title = osaTitle("Advanced Facilities", o);
  const r = await osaCard(o, title); if (!r) return;
  functionWindow(title, [["Channel ID:", osaChan(o)], ["Channel type:", r.type], ["Card description:", r.description]], [
    { label: "View code level", run: () => osaCodeLevel(o, r) },
    { label: "Card trace/log/dump facilities...", run: () => osaTraceFacilities(o, r) },
    { label: "Card specific advanced facilities...", run: () => osaCardSpecific(o, r) },
    { label: "Reset to defaults...", run: () => osaReset(o, r) },
  ], { keep: true });
}

function okWindow(title, el, width = 520, height = 300, extra = []) {
  const win = WM.create({ title, width, height, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(el, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: () => win.close() }, "OK"), ...extra)) });
  return win;
}

function osaCodeLevel(o, r) {
  okWindow(osaTitle("View Code Level", o), h("div", {},
    kv([["Channel ID:", osaChan(o)], ["Channel type:", r.type], ["Card description:", r.description], ["Code level:", r.code_level[0] || "-"]]),
    h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", userSelect: "text", whiteSpace: "pre-wrap" } }, r.code_level.join("\n"))));
}

async function osaReset(o, r) {
  if (!(await messageBox(osaTitle("Reset to Defaults", o),
    `Reset channel ${osaChan(o)} to its default settings?\n\nThis removes the customized settings of the card: ` +
    (r.type === "OSE" ? "the OSA address table (OAT) configured with OSA/SF, " : "") +
    (r.type === "OSC" ? "the OSA-ICC server and session configuration (every session is dropped), the logo settings, " : "") +
    "the MAC address set with Display or alter MAC address, and the card mode. An online card is restarted.",
    [["Yes", true], ["No", false]], { width: 500, height: 250 }))) return;
  osaAction(o, "osa_reset").then(() => messageBox(osaTitle("Reset to Defaults", o), `Channel ${osaChan(o)} was reset to its default settings.`, [["OK"]]))
    .catch(osaFail("Reset to Defaults"));
}

// Card Trace/Log/Dump Facilities (SG24-5948 figure C-5).
function osaTraceFacilities(o, r) {
  const title = osaTitle("Card Trace/Log/Dump Facilities", o);
  functionWindow(title, [["Channel ID:", osaChan(o)], ["Channel type:", r.type], ["Card description:", r.description]], [
    { label: "Display or alter trace mask...", run: () => osaTraceMask(o) },
    { label: "Read trace buffer", run: () => osaReadTrace(o) },
    { label: "Read log buffer", disabled: NOT_EMULATED },
    { label: "Read MIB buffer", disabled: NOT_EMULATED },
  ], { keep: true });
}

async function osaTraceMask(o) {
  const title = osaTitle("Display or Alter Trace Mask", o);
  const r = await osaCard(o, title); if (!r) return;
  const name = "tm-" + Math.random().toString(36).slice(2);
  const on = h("input", { type: "radio", name, checked: r.trace }), off = h("input", { type: "radio", name, checked: !r.trace });
  const win = WM.create({
    title, width: 500, height: 280, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], ["Channel type:", r.type], ["Current trace mask:", r.trace ? "All (Hercules device trace on)" : "None (trace off)"]]),
      h("fieldset", {}, h("legend", {}, "Trace mask"), h("label", { style: { display: "block" } }, on, " All: trace every frame and command (Hercules debug on)"),
        h("label", { style: { display: "block" } }, off, " None: trace off")),
      h("p", { class: "hint" }, "Trace records go to the image's Hardware Messages; Read trace buffer collects them in a file."),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: apply }, "Apply"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function apply() {
    osaAction(o, "osa_trace", { on: on.checked }).then(() => { win.close(); messageBox(title, `The trace mask of channel ${osaChan(o)} is set.`, [["OK"]]); })
      .catch(osaFail(title));
  }
}

async function osaReadTrace(o) {
  const title = osaTitle("Read Trace Buffer", o);
  if (!(await messageBox(title, `Read the trace buffer of channel ${osaChan(o)}?\n\nThe trace data is written to a file on the Support Element.`,
    [["Yes", true], ["No", false]], { width: 460, height: 210 }))) return;
  osaAction(o, "osa_read_trace").then(async (r) => {
    const b = await messageBox(title, `Command completed.\n\n${r.records} trace records were written to ${r.file} on the Support Element.`,
      [["OK", false], ["Save to this computer", true]], { width: 500, height: 220 });
    if (b) saveText(r.file, r.text);
  }).catch(osaFail(title));
}

// Advanced Facilities card-specific window (SC14-7580 figures 3 and 4).
function osaCardSpecific(o, r) {
  if (r.type === "OSC") return oscCardSpecific(o, r);
  const ose = r.type === "OSE";
  functionWindow(osaTitle("Advanced Facilities", o), [["Channel ID:", osaChan(o)], ["LAN port type:", r.lan_port_type]], [
    { label: "Query port status...", run: () => osaPortStatus(o) },
    { label: "View port parameters...", run: () => osaPortParams(o) },
    { label: "Display or alter MAC address...", run: () => osaMac(o) },
    { label: "Enable or disable ports...", run: () => osaEnablePorts(o) },
    { label: "Run port diagnostics", run: () => osaDiagnostics(o) },
    ...(ose ? [
      { label: "Set card mode...", run: () => osaCardMode(o) },
      { label: "Panel configuration options...", run: () => osaPanelOptions(o, r) },
      { label: "Manual configuration options...", run: () => osaManualOptions(o, r) },
      { label: "Activate configuration", run: () => osaActivate(o) },
      { label: "Display activate configuration errors...", run: () => osaActivateErrors(o) },
    ] : []),
    { label: "Debug utilities...", disabled: NOT_EMULATED },
    { label: "Display OAT entries...", run: () => osaDisplayOat(o) },
    ...(r.shared ? [{ label: "Shared port settings...", run: () => osaSharedPort(o) }] : []),
  ], { keep: true });
}

// Shared port settings (a HERC-SE extension): the port of an OSD or OSE
// channel that several partitions share is a bridge on the host, with each
// partition's interface on it.
async function osaSharedPort(o) {
  const title = osaTitle("Shared Port Settings", o);
  let r;
  try { r = await api("GET", osaPath(o, "/shared")); } catch (e) { return showError(e.message, title); }
  const ip = h("input", { type: "text", value: r.ip, placeholder: "192.168.200.1/24", style: { width: "14em" } });
  const up = h("input", { type: "text", value: r.uplink, placeholder: "none", style: { width: "10em" } });
  const body = h("tbody"), info = h("div"), probs = h("div", { class: "error" }), err = h("div", { class: "error" });
  const n = (v) => (v == null ? "-" : String(v));
  function draw() {
    info.replaceChildren(kv([["Channel ID:", `${r.css}.${r.chpid} (${r.type}), shared`], ["Port:", `host bridge ${r.bridge} (${r.up ? "up" : "not made: no partition uses the port"})`],
      ["Packets through the port:", `${n(r.stats.rx_packets)} received, ${n(r.stats.tx_packets)} sent by the host`]]));
    body.replaceChildren(...r.rows.map((x) => h("tr", {}, h("td", {}, x.partition), h("td", {}, x.mif), h("td", {}, x.iface || "-"),
      h("td", {}, x.layer ? `Layer ${x.layer}` : "-"), h("td", {}, x.state), h("td", {}, x.ips.join(", ") || "-"))));
    probs.replaceChildren(...r.problems.map((p) => h("div", {}, p)));
  }
  const win = WM.create({
    title, width: 720, height: 530, icon: ICONS.osa,
    content: (c) => c.append(h("div", { class: "ext-banner" }, "Hercules extension: this task is not in the operations guides."), info,
      h("div", { class: "listbox sunken", style: { flex: 1, minHeight: "7em" } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["Partition", "MIF ID", "Host interface", "Mode", "State", "Registered IP addresses"].map((t) => h("th", {}, t)))), body)),
      probs,
      h("div", { class: "form" }, ...field("Host IP address", ip, "the host's address on the port, with the prefix length; empty: none"),
        ...field("Uplink interface", up, "a host interface joined to the port, to reach a LAN; empty: none")),
      h("p", { class: "hint" }, "A layer-2 interface (LCS, or QDIO when the operating system chooses layer 2) joins the port. A layer-3 QDIO interface cannot: " +
        "the host routes the addresses the operating system registers to it. The settings are kept for the channel and used by every partition that shares it."),
      err,
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: apply }, "Apply"), h("button", { onclick: refresh }, "Refresh"),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  draw();
  async function refresh() { try { r = await api("GET", osaPath(o, "/shared")); err.textContent = ""; draw(); } catch (e) { err.textContent = e.message; } }
  async function apply() {
    try { r = await osaAction(o, "osa_shared", { ip: ip.value.trim(), uplink: up.value.trim() }); err.textContent = ""; draw(); }
    catch (e) { err.textContent = e.message; }
  }
}

async function osaPortStatus(o) {
  const title = osaTitle("Query Port Status", o);
  const r = await osaCard(o, title); if (!r) return;
  const p = r.port;
  const table = (cols, row) => h("table", { class: "details" }, h("thead", {}, h("tr", {}, ...cols.map((c) => h("th", {}, c)))),
    h("tbody", {}, h("tr", {}, ...row.map((v) => h("td", {}, String(v))))));
  okWindow(title, h("div", {}, kv([["Channel ID:", osaChan(o)], ["LAN port type:", r.lan_port_type]]),
    table(["Port ID", "Type", "Port State", "Disabled", "External Disable", "Port Host Program Disabled"], [p.id, p.type, p.state, p.disabled, p.external_disable, p.host_disabled]),
    table(["Port ID", "SE Control Mode", "Port Configuration Change", "Port Failure", "Link Threshold Exceeded", "Link Monitor Definition Error Code"],
      [p.id, p.se_control, p.config_change, p.failure, p.link_threshold, p.link_monitor_error])), 760, 280);
}

async function osaPortParams(o) {
  const title = osaTitle("View Port Parameters", o);
  const r = await osaCard(o, title); if (!r) return;
  const p = r.params, n = (v) => (v == null ? "Not available" : String(v));
  okWindow(title, h("div", { style: { overflow: "auto" } }, kv([["Channel path:", osaChan(o)], ["LAN port type:", r.lan_port_type],
    ["Local MAC address:", p.local_mac], ["Universal MAC address:", p.universal_mac], ["Configured speed, mode:", p.configured_mode],
    ["Active speed, mode:", p.active_mode], ["TCP port name:", p.tcp_port_name], ["Exclusive owner ID:", p.owner_id],
    ["Exclusive owner MAC address:", p.owner_mac], ["Total packets transmitted:", n(p.tx_packets)], ["Total packets received:", n(p.rx_packets)],
    ["Total octets transmitted:", n(p.tx_octets)], ["Total octets received:", n(p.rx_octets)],
    ["Host interface:", p.iface || "-"], ["Device statement:", p.statement]])), 600, 440);
}

async function osaMac(o) {
  const title = osaTitle("Display or Alter MAC Address", o);
  const r = await osaCard(o, title); if (!r) return;
  const mac = h("input", { type: "text", value: r.mac_override, style: { width: "14em" }, placeholder: "02:00:00:00:00:01" });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: 560, height: 330, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], ["LAN port type:", r.lan_port_type], ["Port number:", "0"],
      ["Local MAC address:", r.params.local_mac], ["Universal MAC address:", r.params.universal_mac]]),
      h("div", { class: "form" }, ...field("New local MAC address", mac, "locally administered (first byte 02, 06, 0A, ...); empty: the universal address")),
      h("p", { class: "hint" }, "The address is kept in the image's activation profile. It is used from the next activation of the image, or after Configure Channel Path Off and On."),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: apply }, "Apply"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function apply() {
    osaAction(o, "osa_mac", { hwaddr: mac.value.trim() }).then(() => { win.close();
      messageBox(title, `The MAC address of channel ${osaChan(o)} is set to ${mac.value.trim() || "the universal address"}.`, [["OK"]]); })
      .catch((e) => { err.textContent = e.message; });
  }
}

// Enable Disable Port (SG24-5948 figure C-10).
async function osaEnablePorts(o) {
  const title = osaTitle("Enable Disable Port", o);
  const r = await osaCard(o, title); if (!r) return;
  const n1 = "ps-" + Math.random().toString(36).slice(2), n2 = n1 + "c";
  const en = h("input", { type: "radio", name: n1, checked: r.port.disabled !== "Yes" }), dis = h("input", { type: "radio", name: n1, checked: r.port.disabled === "Yes" });
  const con = h("input", { type: "radio", name: n2, checked: r.port.se_control === "Yes" }), coff = h("input", { type: "radio", name: n2, checked: r.port.se_control !== "Yes" });
  const win = WM.create({
    title, width: 540, height: 340, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], ["LAN port type:", r.lan_port_type]]),
      h("p", {}, h("b", {}, "Attention: "), "Make sure the port is not being used by other partitions before it is disabled."),
      h("div", { class: "form" }, ...field("Port number", h("select", {}, h("option", {}, "0")))),
      h("fieldset", {}, h("legend", {}, "Port status command"), h("label", {}, en, " Enable port  "), h("label", {}, dis, " Disable port")),
      h("fieldset", {}, h("legend", {}, "Support element control mode command"), h("label", {}, con, " Set control on  "), h("label", {}, coff, " Set control off")),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: go }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function go() {
    osaAction(o, "osa_port", { enable: en.checked, se_control: con.checked }).then((x) => { win.close();
      messageBox(title, `Port 0 of channel ${osaChan(o)} is ${en.checked ? "enabled" : "disabled"}` +
        (x.partitions ? ` in ${x.partitions.join(", ")} (a shared port).` : ".") +
        (dis.checked ? ` The card's devices are detached ${x.partitions ? "from those partitions" : "from the image"} until the port is enabled.` : ""), [["OK"]], { width: 460, height: 210 }); })
      .catch(osaFail(title));
  }
}

function osaDiagnostics(o) {
  const title = osaTitle("Run Port Diagnostics", o);
  osaAction(o, "osa_diag").then((r) => messageBox(title, r.passed ? `Port diagnostics for channel ${osaChan(o)} completed successfully.`
    : `Port diagnostics for channel ${osaChan(o)} found problems:\n\n${r.problems.join("\n")}`, [["OK"]], { width: 480, height: 220, error: !r.passed }))
    .catch(osaFail(title));
}

async function osaCardMode(o) {
  const title = osaTitle("Set Card Mode or Speed", o);
  const r = await osaCard(o, title); if (!r) return;
  const sel = h("select", {}, ...r.card_modes.map((m) => h("option", { selected: m === r.card_mode }, m)));
  const win = WM.create({
    title, width: 500, height: 260, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], ["LAN port type:", r.lan_port_type], ["Port number:", "0"]]),
      h("div", { class: "form" }, ...field("Speed/Mode", sel)),
      h("p", { class: "hint" }, "These settings override auto-negotiation. Hercules' host interface has no line speed, so the setting is kept and shown, and does not change the card."),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: apply }, "Apply"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function apply() { osaAction(o, "osa_mode", { mode: sel.value }).then(() => win.close()).catch(osaFail(title)); }
}

// ------------------------------------------------------------- OSA/SF
async function osaConfig(o, title) {
  try { return await api("GET", osaPath(o, "/config")); } catch (e) { showError(e.message, title); return null; }
}

// Panel Configuration Options (SC14-7580 figure 5).
function osaPanelOptions(o, r) {
  const title = osaTitle("Panel Configuration Options", o);
  const win = functionWindow(title, [["Channel ID:", osaChan(o)], ["LAN port type:", r.lan_port_type]], [
    { label: "Edit OAT entries", run: () => osaEditOat(o) },
    { label: "Edit SNA timers", run: () => osaSnaTimers(o) },
    { label: "Validate panel values", run: () => osaValidatePanel(o) },
    { label: "Display validate panel errors", run: () => osaPanelErrors(o) },
  ], { keep: true, intro: "", legend: "Configuration file options" });
  win.client.append(h("p", { class: "hint" }, "Note: After the panel values have been validated, you must use the Activate Configuration function on the Advanced Facilities panel to make them active, or your present changes will be lost."));
}

const ROUTER_LABEL = { PRIMARY: "PRI", SECONDARY: "SEC", NONE: "None" };

// Edit OAT Entries (SC14-7580 figure 6): one row per unit address of the
// channel, entries of other images below; Select Action edits a row.
async function osaEditOat(o) {
  const title = osaTitle("Edit OAT Entries", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  let entries = cfg.panel.entries.map((e) => ({ ...e, ips: [...(e.ips || [])] }));
  // a shared channel lists the unit addresses of every partition that uses it
  const parts = cfg.parts || [{ css: parseInt(cfg.css, 16), iid: parseInt(cfg.iid, 16), lpar: cfg.lpar, units: cfg.units }];
  const partOf = (e) => parts.find((p) => p.css === e.css && p.iid === e.iid && p.units.some((u) => u.ua === e.ua));
  const body = h("tbody"), name = "oat-" + Math.random().toString(36).slice(2);
  let rows = [], cur = 0;
  const devOf = (p, ua) => p.units.find((u) => u.ua === ua)?.device;
  const ua2 = (ua) => (parseInt(ua, 16) + 1).toString(16).toUpperCase().padStart(2, "0");
  function build() {
    rows = [];
    for (const p of parts) {
      const covered = new Set();
      for (const u of p.units) {
        if (covered.has(u.ua)) continue;
        const e = entries.find((x) => x.css === p.css && x.iid === p.iid && x.ua === u.ua);
        if (e && e.type === "TCPIP") covered.add(ua2(u.ua));
        rows.push({ ua: u.ua, css: p.css, iid: p.iid, e, part: p });
      }
    }
    for (const e of entries) if (!partOf(e)) rows.push({ ua: e.ua, css: e.css, iid: e.iid, e });
    cur = Math.min(cur, rows.length - 1);
    body.replaceChildren(...rows.map((r, i) => {
      const e = r.e, mine = !!r.part;
      const uas = e?.type === "TCPIP" ? `${r.ua}, ${ua2(r.ua)}` : r.ua;
      const devs = mine ? (e?.type === "TCPIP" ? [devOf(r.part, r.ua), devOf(r.part, ua2(r.ua)) || "----"] : [devOf(r.part, r.ua)]).join(", ") : "----";
      const radio = h("input", { type: "radio", name, checked: i === cur, onchange: () => { cur = i; } });
      return h("tr", { onclick: () => { cur = i; radio.checked = true; } },
        h("td", {}, radio), h("td", {}, r.css.toString(16).toUpperCase().padStart(2, "0")), h("td", {}, r.iid.toString(16).toUpperCase().padStart(2, "0")),
        h("td", {}, uas), h("td", {}, devs), h("td", {}, mine ? r.part.lpar : "UNKNOWN"), h("td", {}, e ? String(e.port) : ""),
        h("td", {}, e ? (e.type === "TCPIP" ? "TCP/IP" : "SNA") : ""),
        h("td", {}, !e ? "" : e.type === "SNA" ? "N/A" : !e.ips.length ? "NONE" : e.ips.length === 1 ? e.ips[0] : "MULTIPLE"),
        h("td", {}, !e ? "" : e.type === "SNA" ? "N/A" : ROUTER_LABEL[e.router] || "None"));
    }));
  }
  const action = h("select", {}, h("option", { value: "" }, "--- Select Action ---"),
    ...["Edit as SNA Entry", "Edit as TCP/IP Entry", "Invalidate Entry", "Invalidate all Entries", "Export Data"].map((a) => h("option", {}, a)));
  action.addEventListener("change", () => { const a = action.value; action.value = ""; doAction(a); });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: 860, height: 470, icon: ICONS.osaSf,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], ["LAN port type:", "OSE"]]),
      h("div", { class: "buttons" }, action),
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["Select", "CSS", "IID", "Unit Address", "Device Number", "LPAR Name", "Port Number", "Session Type", "IP Address", "Router Indicator"].map((t) => h("th", {}, t)))), body)),
      err,
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: save }, "Save"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  build();
  function doAction(a) {
    const r = rows[cur];
    if (a === "Invalidate all Entries") { entries = []; build(); return; }
    if (a === "Export Data") {
      const lines = [["CSS", "IID", "Unit Address", "Device Number", "LPAR Name", "Port Number", "Session Type", "IP Address", "Router Indicator"].join(","),
        ...[...body.children].map((tr) => [...tr.children].slice(1).map((td) => `"${td.textContent}"`).join(","))];
      return saveText(`oat-${o.image.name}-${o.chpid}.csv`, lines.join("\n") + "\n", "text/csv");
    }
    if (!r) return;
    if (a === "Invalidate Entry") { entries = entries.filter((e) => e !== r.e); build(); return; }
    if (a === "Edit as SNA Entry" || a === "Edit as TCP/IP Entry") osaEditEntry(o, cfg, r, a === "Edit as SNA Entry" ? "SNA" : "TCPIP", (e) => {
      entries = entries.filter((x) => x !== r.e && !(x.css === e.css && x.iid === e.iid && x.ua === e.ua));
      entries.push(e); build();
    });
  }
  async function save() {
    try { await api("PUT", osaPath(o, "/config"), { entries }); win.close(); }
    catch (e) { err.textContent = e.message; }
  }
}

// Edit OAT Entry (as TCP/IP) and (as SNA) (SC14-7580 figures 7 and 8).
function osaEditEntry(o, cfg, row, type, done) {
  const e = row.e && row.e.type === type ? row.e : null;
  const hex2 = (n) => n.toString(16).toUpperCase().padStart(2, "0");
  const port = h("input", { type: "number", min: 0, max: 1, value: e ? e.port : 0, style: { width: "4em" } });
  const css = h("select", {}, ...[0, 1, 2, 3].map((n) => h("option", { value: n, selected: n === row.css }, hex2(n))));
  const iid = h("select", {}, ...[...Array(16).keys()].map((n) => h("option", { value: n, selected: n === row.iid }, hex2(n))));
  const uas = [...new Set([...(row.part || cfg).units.map((u) => u.ua), row.ua])].sort();
  const ua = h("select", {}, ...uas.map((u) => h("option", { selected: u === row.ua }, u)));
  const fields = [...field("Port Number", port), ...field("CSS", css), ...field("Image Number", iid), ...field("Unit Address", ua)];
  let router, ips = [];
  if (type === "TCPIP") {
    const name = "rt-" + Math.random().toString(36).slice(2);
    router = ["PRIMARY", "SECONDARY", "NONE"].map((v) => h("input", { type: "radio", name, value: v, checked: (e?.router || "NONE") === v }));
    ips = [...Array(8).keys()].map((i) => h("input", { type: "text", value: e?.ips[i] || "", style: { width: "11em" } }));
  }
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: osaTitle(type === "TCPIP" ? "Edit OAT Entry (as TCP/IP)" : "Edit OAT Entry (as SNA)", o), width: 520, height: type === "TCPIP" ? 520 : 300,
    icon: ICONS.osaSf, noMin: true,
    content: (c) => c.append(h("div", { class: "form" }, ...fields),
      ...(type === "TCPIP" ? [
        h("fieldset", {}, h("legend", {}, "Default entry indicator"),
          ...["Primary", "Secondary", "Not primary or secondary"].map((l, i) => h("label", { style: { display: "block" } }, router[i], " " + l))),
        h("fieldset", {}, h("legend", {}, "Home IP addresses"), h("div", { style: { display: "grid", gridTemplateColumns: "1fr 1fr", gap: "4px" } }, ...ips),
          h("p", { class: "hint" }, "Up to eight IPv4 addresses. Hercules uses the first.")),
      ] : []),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: ok }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function ok() {
    const p = Number(port.value);
    if (![0, 1].includes(p)) { err.textContent = "The port number is 0 or 1."; return; }
    if (type === "TCPIP" && parseInt(ua.value, 16) % 2) { err.textContent = "For a TCP/IP session the unit address must be even: it takes two unit addresses."; return; }
    win.close();
    done({ css: Number(css.value), iid: Number(iid.value), ua: ua.value, port: p, type,
      router: type === "TCPIP" ? router.find((x) => x.checked).value : "",
      ips: type === "TCPIP" ? ips.map((x) => x.value.trim()).filter(Boolean) : [] });
  }
}

// Edit SNA Timers (SC14-7580 figure 9); the panel shows milliseconds.
async function osaSnaTimers(o) {
  const title = osaTitle("Edit SNA Timers", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  const ports = JSON.parse(JSON.stringify(cfg.panel.ports || {}));
  const d = cfg.timer_defaults, name = "sp-" + Math.random().toString(36).slice(2), name2 = name + "e";
  const p0 = h("input", { type: "radio", name, checked: true }), p1 = h("input", { type: "radio", name });
  const en = h("input", { type: "radio", name: name2 }), dis = h("input", { type: "radio", name: name2 });
  const ms = (v) => h("input", { type: "number", value: v, style: { width: "8em" } });
  const ina = ms(0), rsp = ms(0), ack = ms(0), n3 = h("input", { type: "number", min: 1, max: 4, style: { width: "5em" } }), tw = h("input", { type: "number", min: 1, max: 16, style: { width: "5em" } });
  let port = "0";
  const load = () => {
    const t = { ...d, ...(ports[port] || {}) };
    en.checked = t.inactivity !== 0; dis.checked = !en.checked;
    ina.value = Math.round((t.inactivity || d.inactivity) * 1000); rsp.value = Math.round(t.response * 1000); ack.value = Math.round(t.ack * 1000);
    n3.value = t.max_i_frame; tw.value = t.max_xmit_win;
  };
  const store = () => {
    ports[port] = { inactivity: en.checked ? Number(ina.value) / 1000 : 0, response: Number(rsp.value) / 1000, ack: Number(ack.value) / 1000,
      max_i_frame: Number(n3.value), max_xmit_win: Number(tw.value) };
  };
  p0.addEventListener("change", () => { store(); port = "0"; load(); });
  p1.addEventListener("change", () => { store(); port = "1"; load(); });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: 560, height: 440, icon: ICONS.osaSf, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)]]),
      h("fieldset", {}, h("legend", {}, "Port Number"), h("label", {}, p0, " 0  "), h("label", {}, p1, " 1")),
      h("div", { class: "form" },
        ...field("Inactivity Timer/Ti (ms)", h("span", {}, ina, " ", h("label", {}, en, " Enabled "), h("label", {}, dis, " Disabled")), ".24 - 90.0 seconds, in .12 second steps"),
        ...field("Response Timer/T1 (ms)", rsp, ".20 - 51 seconds"), ...field("Acknowledgment Timer/T2 (ms)", ack, ".08 - 20.40 seconds"),
        ...field("Maximum I Frames Before Transmit Window/N3", n3, "1 - 4"), ...field("Maximum Transmit Window/TW", tw, "1 - 16")),
      h("p", { class: "hint" }, "Defaults: Inactivity Timer 90000 ms, Response Timer 10000 ms, Acknowledgment Timer 1040 ms. Hercules' LCS card keeps these values; it does not use them."),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: ok }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  load();
  async function ok() {
    store();
    try { await api("PUT", osaPath(o, "/config"), { ports }); win.close(); } catch (e) { err.textContent = e.message; }
  }
}

// Errors and warnings (SC14-7580 chapter 4): codes 1-999 are warnings,
// 1000 and up errors that must be corrected before activation.
function osaMessages(title, msgs, intro) {
  const rows = msgs.map((m) => h("tr", { class: m.severity === "E" ? "sev-E" : "sev-W" }, h("td", { class: "num" }, String(m.code)),
    h("td", {}, m.severity === "E" ? "Error" : "Warning"), h("td", {}, m.where || ""), h("td", { style: { whiteSpace: "normal" } }, m.text)));
  okWindow(title, h("div", { style: { display: "flex", flexDirection: "column", flex: 1, minHeight: 0 } }, h("p", {}, intro),
    h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
      h("thead", {}, h("tr", {}, ...["Code", "Type", "Where", "Text"].map((t) => h("th", {}, t)))),
      h("tbody", {}, ...(rows.length ? rows : [h("tr", {}, h("td", { colspan: 4 }, "No errors or warnings."))]))))), 760, 380);
}
const summary = (msgs) => {
  const e = msgs.filter((m) => m.severity === "E").length, w = msgs.length - e;
  return `${e} error${e === 1 ? "" : "s"}, ${w} warning${w === 1 ? "" : "s"}`;
};

async function osaValidatePanel(o) {
  const title = osaTitle("Validate Panel Values", o);
  try {
    const r = await api("PUT", osaPath(o, "/config"), { validate: true });
    const b = await messageBox(title, r.ok ? `The panel values are valid (${summary(r.messages)}).\n\nUse Activate configuration on the Advanced Facilities window to make them active.`
      : `The panel values are not valid (${summary(r.messages)}). Correct the errors and validate again.`,
      r.messages.length ? [["OK", false], ["Display Errors", true]] : [["OK", false]], { width: 500, height: 220, error: !r.ok });
    if (b) osaMessages(osaTitle("Display Validate Panel Errors", o), r.messages, "Errors and warnings from the last validation of the panel values:");
  } catch (e) { showError(e.message, title); }
}

async function osaPanelErrors(o) {
  const title = osaTitle("Display Validate Panel Errors", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  if (!cfg.panel_messages) return messageBox(title, "The panel values have not been validated since they were last changed. Select Validate panel values.", [["OK"]], { width: 460, height: 200 });
  osaMessages(title, cfg.panel_messages, "Errors and warnings from the last validation of the panel values:");
}

// Manual Configuration Options (SC14-7580 figure 10).  The source file is
// imported from and exported to this computer (the HMC's USB port).
function osaManualOptions(o, r) {
  const title = osaTitle("Manual Configuration Options", o);
  functionWindow(title, [["Channel ID:", osaChan(o)], ["LAN port type:", r.lan_port_type]], [
    { label: "Import source file", run: () => osaImportSource(o) },
    { label: "Export source file", run: () => api("GET", osaPath(o, "/source")).then((s) => saveText(s.file, s.text)).catch(osaFail(title)) },
    { label: "Import source file by FTP", disabled: "Not available: use Import source file" },
    { label: "Export source file by FTP", disabled: "Not available: use Export source file" },
    { label: "Create new configuration file", run: () => osaNewSource(o) },
    { label: "Edit source file", run: () => osaEditSource(o) },
    { label: "Validate source file", run: () => osaValidateSource(o) },
  ], { keep: true, intro: "", legend: "Configuration file options" });
}

function osaImportSource(o) {
  const title = osaTitle("Import Source File", o);
  const input = h("input", { type: "file", accept: ".txt,.cfg,.trm,text/plain" });
  input.addEventListener("change", async () => {
    const f = input.files[0]; if (!f) return;
    if (f.size > 200000) return showError("The file is too large for a configuration file.", title);
    try {
      await api("PUT", osaPath(o, "/source"), { text: await f.text() });
      const b = await messageBox(title, `${f.name} was imported as the source file of channel ${osaChan(o)}. Validate it before activating it.`,
        [["OK", false], ["Edit source file", true]], { width: 480, height: 200 });
      if (b) osaEditSource(o);
    } catch (e) { showError(e.message, title); }
  });
  input.click();
}

async function osaNewSource(o) {
  const title = osaTitle("Create New Configuration File", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  if (!(await messageBox(title, "Replace the source file with a sample configuration? Every line of the sample is a comment: uncomment and customize it, then validate and activate it.",
    [["Yes", true], ["No", false]], { width: 480, height: 210 }))) return;
  const u = cfg.units;
  const sample = ["// Sample OSE configuration file for channel " + o.chpid + " of " + o.cpc.name + "." + o.image.name,
    "// Remove the // in front of the lines you want, then Validate source file.",
    "// <OSE>", "//   <OSE_PORT0>", "//     INACTIVITY_TIMER= 90.0", "//     RESPONSE_TIMER= 10.0", "//     ACK_TIMER= 1.04", "//     MAX_I_FRAME= 1", "//     MAX_XMIT_WIN= 8", "//   </OSE_PORT0>",
    "// <OAT_TABLE>", "// <CSS_IID>", "// CSS= 00", `// IID= ${cfg.iid}`,
    "//    <OATENTRY>", "//     RECORD_TYPE= TCPIP", "//     PORT_NUM= 0", `//     UNIT_ADDR= ${u[0]?.ua || "00"}`, "//     ROUTER_PARM= NONE", "//     IP_ADDRESS= 192.168.201.2", "//    </OATENTRY>",
    ...(u[2] ? ["//    <OATENTRY>", "//     RECORD_TYPE= SNA", "//     PORT_NUM= 0", `//     UNIT_ADDR= ${u[2].ua}`, "//    </OATENTRY>"] : []),
    "// </CSS_IID>", "// </OAT_TABLE>", "// </OSE>", ""].join("\n");
  try { await api("PUT", osaPath(o, "/source"), { text: sample }); osaEditSource(o); } catch (e) { showError(e.message, title); }
}

async function osaEditSource(o) {
  const title = osaTitle("Edit Configuration", o);
  let s;
  try { s = await api("GET", osaPath(o, "/source")); } catch (e) { return showError(e.message, title); }
  const ta = h("textarea", { class: "mono", spellcheck: false, style: { flex: 1, width: "100%", resize: "none", whiteSpace: "pre", fontSize: "13px" } });
  ta.value = s.text;
  const status = h("span", { class: "hint" }, s.messages ? `Last validation: ${summary(s.messages)}.` : "");
  const win = WM.create({
    title, width: 760, height: 560, icon: ICONS.osaSf,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], ["File:", s.file]]), ta, status,
      h("div", { class: "buttons" },
        h("button", { class: "default", onclick: () => save(false) }, "Save"),
        h("button", { onclick: () => save(true) }, "Save and Validate"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function save(validate) {
    try {
      const r = await api("PUT", osaPath(o, "/source"), { text: ta.value, validate });
      if (!validate) return win.close();
      ta.value = r.text;
      status.textContent = `Validation: ${summary(r.messages)}.` + (r.ok ? " Use Activate configuration to make it active." : " The messages are in the file, before the statements they are about.");
    } catch (e) { showError(e.message, title); }
  }
}

async function osaValidateSource(o) {
  const title = osaTitle("Validate Source File", o);
  try {
    const s = await api("GET", osaPath(o, "/source"));
    const r = await api("PUT", osaPath(o, "/source"), { text: s.text, validate: true });
    const b = await messageBox(title, r.ok ? `The source file is valid (${summary(r.messages)}).\n\nUse Activate configuration on the Advanced Facilities window to make it active.`
      : `The source file is not valid (${summary(r.messages)}). The messages were put in the file before the statements they are about: any with a code greater than 999 must be corrected, and the file validated again.`,
      [["OK", false], ["Edit source file", true]], { width: 520, height: 240, error: !r.ok });
    if (b) osaEditSource(o);
  } catch (e) { showError(e.message, title); }
}

async function osaActivate(o) {
  const title = osaTitle("Activate Configuration", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  if (!cfg.validated_from) return showError("There is no validated configuration to activate. Validate the panel values (Panel configuration options) or the source file (Manual configuration options) first.", title);
  if (!(await messageBox(title, `Activate the configuration validated from the ${cfg.validated_from === "panel" ? "panel values" : "source file"} on channel ${osaChan(o)}?\n\n` +
    "The card is restarted with its new OSA address table: the operating system loses its sessions through this channel for a moment.",
    [["Yes", true], ["No", false]], { width: 500, height: 240 }))) return;
  try {
    const r = await osaAction(o, "osa_activate");
    const b = await messageBox(title, r.errors.length ? `The configuration was activated, but the card did not start. Select Display activate configuration errors.`
      : `The configuration of channel ${osaChan(o)} is active.${r.partitions?.length ? ` The card was restarted in ${r.partitions.join(", ")}.` : r.restarted ? "" : " The card uses it when the image is activated or the channel is configured on."}`,
      r.errors.length ? [["OK", false], ["Display Errors", true]] : [["OK", false]], { width: 480, height: 210, error: r.errors.length > 0 });
    if (b) osaActivateErrors(o);
  } catch (e) { showError(e.message, title); }
}

async function osaActivateErrors(o) {
  const title = osaTitle("Display Activate Configuration Errors", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  okWindow(title, h("div", {}, kv([["Channel ID:", osaChan(o)], ["Configuration:", cfg.default ? "Default (never activated with OSA/SF)" : "Activated with OSA/SF"]]),
    h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", whiteSpace: "pre-wrap", userSelect: "text", minHeight: "6em" } },
      cfg.activate_errors.length ? cfg.activate_errors.join("\n") : "No errors were reported by the last activation.")), 640, 330);
}

// Display OSA Address Table (OAT) Entries (SC14-7580 figures 13 and 14).
async function osaDisplayOat(o) {
  const title = osaTitle("Display OSA Address Table (OAT) Entries", o);
  let r;
  try { r = await api("GET", osaPath(o, "/oat")); } catch (e) { return showError(e.message, title); }
  const name = "doat-" + Math.random().toString(36).slice(2);
  const radios = r.rows.map((x, i) => h("input", { type: "radio", name, checked: i === 0 }));
  const cols = ["CSS", "IID", "Unit Address", "Device Number", "LPAR Name", "Port Number", "Session Type", "IP Address", "Router Indicator", "Entry"];
  const keys = ["css", "iid", "ua", "device", "lpar", "port", "session", "ip", "router", "entry"];
  const action = h("select", {}, h("option", { value: "" }, "--- Select Action ---"), h("option", {}, "View OAT Entry"), h("option", {}, "Export Data"));
  action.addEventListener("change", () => {
    const a = action.value; action.value = "";
    if (a === "Export Data") saveText(`oat-${o.image.name}-${o.chpid}.csv`, [cols.join(","), ...r.rows.map((x) => keys.map((k) => `"${x[k]}"`).join(","))].join("\n") + "\n", "text/csv");
    if (a === "View OAT Entry") { const i = radios.findIndex((x) => x.checked); if (i >= 0) osaViewEntry(o, r, r.rows[i]); }
  });
  okWindow(title, h("div", { style: { display: "flex", flexDirection: "column", flex: 1, minHeight: 0 } },
    kv([["Channel ID:", osaChan(o)], ["LAN port type:", r.type]]), h("div", { class: "buttons" }, action),
    h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
      h("thead", {}, h("tr", {}, h("th", {}, "Select"), ...cols.map((t) => h("th", {}, t)))),
      h("tbody", {}, ...(r.rows.length ? r.rows.map((x, i) => h("tr", { ondblclick: () => osaViewEntry(o, r, x) }, h("td", {}, radios[i]), ...keys.map((k) => h("td", {}, String(x[k])))))
        : [h("tr", {}, h("td", { colspan: 11 }, "No OAT entries."))])))),
    h("p", { class: "hint" }, "Entry: S, defined; SIU, defined and started by the operating system.")), 960, 420);
}

function osaViewEntry(o, r, x) {
  const table = (cols, rows) => h("table", { class: "details" }, h("thead", {}, h("tr", {}, ...cols.map((c) => h("th", {}, c)))),
    h("tbody", {}, ...rows.map((row) => h("tr", {}, ...row.map((v) => h("td", {}, String(v)))))));
  const ips = [...Array(8).keys()].map((i) => [x.ips[i] || "0.0.0.0", x.vmacs[i] || "NONE"]);
  okWindow(osaTitle("View OAT Entry", o), h("div", {},
    kv([["Channel ID:", osaChan(o)], ["Mode:", x.session], ["LAN Port Number:", String(x.port)], ["LAN Port Type:", r.type]]),
    table(["CSS", "IID", "Unit Address", "Device Number", "Port Number", "Session Type", "Router Indicator", "Entry"],
      [[x.css, x.iid, x.ua, x.device, x.port, x.session, x.router, x.entry]]),
    table(["IP Address", "VMAC"], ips), table(["Group Address", "Multicast Address"], [])), 640, 520);
}

// ------------------------------------------------------------- OSA-ICC
// After the "OSA-Express3 Integrated Console Controller Dual-Port User's
// Guide" (SA23-2266-02, HMC 2.13).  An OSC channel is a group of an image's
// 3270 and 3287 devices; the Support Element is its TN3270E server.
const OSC_TYPES = { 1: "TN3270", 2: "Operator Console", 3: "Printer" };
const oscTable = (cols, rows, empty = "None.") => h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
  h("thead", {}, h("tr", {}, ...cols.map((c) => h("th", {}, c)))),
  h("tbody", {}, ...(rows.length ? rows : [h("tr", {}, h("td", { colspan: cols.length }, empty))]))));
const oscDhd = (v) => (v == null ? "Disabled" : v === 0 ? "No timeout" : `${v} s`);
const oscRto = (v) => (v == null ? "Disabled" : `${v} s`);
const fill = (el) => h("div", { style: { display: "flex", flexDirection: "column", flex: 1, minHeight: 0 } }, ...el);

// Advanced Facilities for an OSC channel (SA23-2266 figure 7).
function oscCardSpecific(o, r) {
  o.mode = r.mode;
  // The 3215 mode has one physical port ("This field is not used"): no port to choose.
  const port = (name, then) => (r.mode === "3215" ? then(0) : oscSelectPort(o, name, then));
  functionWindow(osaTitle("Advanced Facilities", o), [["Channel ID:", osaChan(o)], ["Lan port type:", r.lan_port_type]], [
    { label: "View port parameters...", run: () => port("View Port Parameters", (p) => oscPortParams(o, p)) },
    { label: "Run port diagnostics", run: () => port("Run Port Diagnostics", (p) => oscDiagnostics(o, p)) },
    { label: "Set card mode...", run: () => port("Set Card Mode or Speed", (p) => oscCardMode(o, p)) },
    { label: "Display client connections...", run: () => oscClients(o) },
    { label: "Display active sessions configuration...", run: () => oscActiveSessions(o) },
    { label: "Display active server configuration...", run: () => oscActiveServer(o) },
    { label: "Panel configuration options...", run: () => oscPanelOptions(o, r) },
    { label: "Manual configuration options...", run: () => oscManualOptions(o, r) },
    { label: "Activate configuration", run: () => oscActivate(o) },
    { label: "Display activate configuration errors...", run: () => oscActivateErrors(o) },
    { label: "Debug utilities...", run: () => oscDebug(o, r) },
  ], { keep: true });
}

// "Enter the physical port identifier (0 or 1)".
function oscSelectPort(o, name, then) {
  const title = osaTitle(name, o);
  const sel = h("select", {}, h("option", {}, "0"), h("option", {}, "1"));
  const win = WM.create({
    title, width: 420, height: 200, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)]]), h("div", { class: "form" }, ...field("Physical port", sel)),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: () => { win.close(); then(Number(sel.value)); } }, "OK"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

async function oscPortParams(o, port) {
  const title = osaTitle("View Port Parameters", o);
  const r = await osaCard(o, title); if (!r) return;
  const p = r.osc_ports[port], n = (v) => (v == null ? "Not available" : String(v));
  okWindow(title, h("div", { style: { overflow: "auto" } }, kv([["Channel path:", osaChan(o)], ["Physical port:", String(port)],
    ["Port state:", p.state], ["Server address:", p.address || "Not configured"], ["Server name:", p.tcp_port_name || "-"],
    ["Local MAC address:", p.local_mac], ["Universal MAC address:", p.universal_mac], ["Configured speed, mode:", p.configured_mode],
    ["Active speed, mode:", p.active_mode], ["Total packets transmitted:", n(p.tx_packets)], ["Total packets received:", n(p.rx_packets)],
    ["Total octets transmitted:", n(p.tx_octets)], ["Total octets received:", n(p.rx_octets)], ["Host interface:", p.iface || "-"]])), 560, 430);
}

async function oscDiagnostics(o, port) {
  const title = osaTitle("Run Port Diagnostics", o);
  if (!(await messageBox(title, "You are about to run a port diagnostic which will cause all the sessions on that port to be dropped. Click OK to continue, or Cancel.",
    [["OK", true], ["Cancel", false]], { width: 480, height: 200 }))) return;
  osaAction(o, "osa_diag", { port }).then((r) => messageBox(title, (r.passed ? `Port diagnostics for physical port ${port} of channel ${osaChan(o)} completed successfully.`
    : `Port diagnostics for physical port ${port} of channel ${osaChan(o)} found problems:\n\n${r.problems.join("\n")}`) +
    (r.dropped ? `\n\n${r.dropped} session(s) were dropped.` : ""), [["OK"]], { width: 500, height: 240, error: !r.passed }))
    .catch(osaFail(title));
}

async function oscCardMode(o, port) {
  const title = osaTitle("Set Card Mode or Speed", o);
  const r = await osaCard(o, title); if (!r) return;
  const cur = r.osc_ports[port].configured_mode;
  const name = "cm-" + Math.random().toString(36).slice(2);
  const radios = r.card_modes.map((m) => h("input", { type: "radio", name, checked: m === cur }));
  const win = WM.create({
    title, width: 460, height: 330, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], [r.mode === "3215" ? "Port identifier:" : "Physical port:", String(port)]]),
      h("fieldset", {}, h("legend", {}, "Speed/Mode"), ...r.card_modes.map((m, i) => h("label", { style: { display: "block" } }, radios[i], " " + m))),
      h("p", { class: "hint" }, (r.mode === "3215" ? "Since there is only one port, the port identifier is 0; this field is not used. " : "") +
        "The SE's network interface has no line speed of its own: the setting is kept and shown."),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: apply }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function apply() {
    const mode = r.card_modes[radios.findIndex((x) => x.checked)];
    osaAction(o, "osa_mode", { port, mode }).then(() => win.close()).catch(osaFail(title));
  }
}

// Display Client Connections: every session of the active configuration.
async function oscClients(o) {
  const title = osaTitle("Display Client Connections", o);
  if (o.mode === "3215") return oscClients3215(o, title);
  const cols = ["Session Index", "Status", "Physical Port Number", "MAC", "Clients IP", "TCP Port", "Socket Number", "LT Index", "Connect Rule", "Disable Logo"];
  const body = h("div", { style: { display: "flex", flexDirection: "column", flex: 1, minHeight: 0 } });
  async function load() {
    let r;
    try { r = await api("GET", osaPath(o, "/clients")); } catch (e) { return showError(e.message, title); }
    body.replaceChildren(oscTable(r.shared ? [...cols, "Partition"] : cols, r.rows.map((x) => h("tr", { class: x.status === "Connected" ? "" : x.status === "Definition error" ? "sev-E" : "" },
      ...[x.index, x.status, x.port, x.mac, x.client_ip, x.tcp_port, x.socket, x.lt_index, x.rule, x.logo_disabled, ...(r.shared ? [x.partition] : [])].map((v) => h("td", {}, String(v))))),
      "No sessions are configured. Use Panel configuration options or Manual configuration options, then Activate configuration."));
  }
  await load();
  okWindow(title, fill([kv([["Channel ID:", osaChan(o)]]), body]), 980, 420, [h("button", { onclick: load }, "Refresh")]);
}

// Display Client Connections, 3215 mode (SA23-2247 figure 8).
async function oscClients3215(o, title) {
  const cols = ["Session Index", "Status", "MAC", "Clients IP", "Port", "Socket Number", "Connect Rule"];
  const body = h("div", { style: { display: "flex", flexDirection: "column", flex: 1, minHeight: 0 } });
  async function load() {
    let r;
    try { r = await api("GET", osaPath(o, "/clients")); } catch (e) { return showError(e.message, title); }
    body.replaceChildren(oscTable(r.shared ? [...cols, "Partition"] : cols, r.rows.map((x) => h("tr", { class: x.status === "Definition error" ? "sev-E" : "" },
      ...[x.index, x.status, x.mac, x.client_ip, x.tcp_port, x.socket, x.rule, ...(r.shared ? [x.partition] : [])].map((v) => h("td", {}, String(v))))),
      "No sessions are configured. Use Panel configuration options or Manual configuration options, then Activate configuration."));
  }
  await load();
  okWindow(title, fill([kv([["Channel ID:", osaChan(o)]]), body,
    h("p", { class: "hint" }, "Status: Available - no client; Connected - a client gave the session name; Active - the client is connected to the host.")]),
    820, 420, [h("button", { onclick: load }, "Refresh")]);
}

async function oscActiveSessions(o) {
  const title = osaTitle("Display Active Sessions Configuration", o);
  let r;
  try { r = await api("GET", osaPath(o, "/active")); } catch (e) { return showError(e.message, title); }
  okWindow(title, fill([kv([["Channel ID:", osaChan(o)]]), oscSessionTable(r.sessions_active, null, r.mode)]), r.mode === "3215" ? 860 : 1000, 420);
}

// The partition (or, for a channel shared in IOCP Mode, every partition) a
// session can name with its CSS and MIFID, and its devices on the channel.
function oscPartitionRows(cfg) {
  if (!cfg.shared) return [["Partition:", `CSS ${cfg.css}, MIFID ${cfg.iid} (${cfg.lpar})`],
    ["Devices:", cfg.devices.map((d) => `${d.device} (${d.type})`).join("  ")]];
  return [["Shared by:", h("div", {}, ...cfg.shared.map((p) => h("div", {},
    `CSS ${p.css}, MIFID ${p.iid}: ${p.name}${p.active ? "" : " (not active)"} - devices ${p.devices.join(" ") || "none"}`)))]];
}

// The 3215 session table (SA23-2247 figures 9 and 12).
function oscSessionTable3215(rows, radios) {
  const cols = ["Index", "State", "CSS", "MIFID", "Device Number", "Session Name", "Client's IP", "Attention Delay Timer"];
  const hex = (v, n) => (v == null || v === "" ? "" : Number(v).toString(16).toUpperCase().padStart(n, "0"));
  return oscTable(radios ? ["Select", ...cols] : cols, rows.map((s, i) => {
    const set = s.device !== undefined && s.device !== "";
    return h("tr", { class: s.state === "Definition error" ? "sev-E" : "", ondblclick: radios ? () => { radios[i].checked = true; radios.onpick?.(); } : null },
      ...(radios ? [h("td", {}, radios[i])] : []),
      ...[s.index, s.state || (set ? "Available" : "Not configured"), set ? hex(s.css, 2) : "", set ? hex(s.iid, 2) : "", s.device || "", s.name || "",
        set ? s.client_ip || "0.0.0.0" : "", set ? s.attn ?? 3 : ""].map((v) => h("td", {}, String(v))));
  }), "No sessions are configured.");
}

function oscSessionTable(rows, radios, mode) {
  if (mode === "3215") return oscSessionTable3215(rows, radios);
  const cols = ["Session Index", "State", "CSS", "MIFID", "Device Number", "LU Name", "Client's IP", "IP Filter (Net Mask)", "Session Type", "DHD", "RSP", "RTO"];
  const hex = (v, n) => (v == null || v === "" ? "" : Number(v).toString(16).toUpperCase().padStart(n, "0"));
  return oscTable(radios ? ["Select", ...cols] : cols, rows.map((s, i) => {
    const set = s.device !== undefined && s.device !== "";
    return h("tr", { class: s.state === "Definition error" ? "sev-E" : "", ondblclick: radios ? () => { radios[i].checked = true; radios.onpick?.(); } : null },
      ...(radios ? [h("td", {}, radios[i])] : []),
      ...[s.index, s.state || (set ? "Available" : "Not configured"), set ? hex(s.css, 2) : "", set ? hex(s.iid, 2) : "", s.device || "", s.lu || "",
        set ? s.client_ip || "0.0.0.0" : "", set ? s.ip_filter || "255.255.255.255" : "", set ? OSC_TYPES[s.type] || "" : "",
        set ? oscDhd(s.dhd) : "", set ? (s.rsp ? "Enabled" : "Disabled") : "", set ? oscRto(s.rto) : ""].map((v) => h("td", {}, String(v))));
  }), "No sessions are configured.");
}

async function oscActiveServer(o) {
  const title = osaTitle("Display Active Server Configuration", o);
  let r;
  try { r = await api("GET", osaPath(o, "/active")); } catch (e) { return showError(e.message, title); }
  if (r.mode === "3215") {
    // SA23-2247 figure 10
    const s = r.active?.server || {};
    return okWindow(title, h("div", { style: { overflow: "auto" } }, kv([["Channel ID:", osaChan(o)], ["Server name:", s.name || ""],
      ["Host IP address:", s.host_ip || "0.0.0.0"], ["TCP port:", String(s.port ?? 0)], ["Default Gateway:", s.gateway || "0.0.0.0"],
      ["Subnet Mask:", s.subnet || "0.0.0.0"], ["Session reconnect time:", `${s.reconnect ?? 180} seconds`],
      ["Telnet non-operational time interval:", `${s.noop ?? 180} seconds`], ["Frame type:", s.frame || "DIX"], ["MTU Size(B):", String(s.mtu ?? 576)]])), 560, 420);
  }
  const srv = r.active?.server || { ports: {}, gateway: "0.0.0.0" };
  okWindow(title, h("div", { style: { overflow: "auto" } }, kv([["Channel ID:", osaChan(o)]]), ...oscServerView(srv)), 560, 470);
}

function oscServerView(srv) {
  return [...["0", "1"].map((id) => {
    const p = srv.ports[id] || {};
    return h("fieldset", {}, h("legend", {}, `Physical Port ${id}`), kv([["Server name:", p.name || ""], ["Host IP address:", p.host_ip || "0.0.0.0"],
      ["TCP port:", String(p.port ?? 0)], ["Subnet Mask:", p.subnet || "0.0.0.0"], ["Frame type:", p.frame || "DIX"], ["MTU Size(B):", String(p.mtu ?? 1492)]]));
  }), kv([["Default Gateway:", srv.gateway || "0.0.0.0"]])];
}

// Panel Configuration Options (SA23-2266 figure 11).
function oscPanelOptions(o, r) {
  const title = osaTitle("Panel Configuration Options", o);
  const win = functionWindow(title, [["Channel ID:", osaChan(o)], ["Lan port type:", r.lan_port_type]], [
    { label: "Edit sessions configuration", run: () => oscEditSessions(o) },
    { label: "Edit server configuration", run: () => oscEditServer(o) },
    { label: "Validate panel values", run: () => oscValidatePanel(o) },
    { label: "Display validate panel errors", run: () => osaPanelErrors(o) },
  ], { keep: true, intro: "", legend: "Configuration file options" });
  win.client.append(h("p", { class: "hint" }, "Note: After the panel values have been validated, you must use the Activate Configuration function on the Advanced Facilities panel to make them active, or your present changes will be lost."));
}

// Edit Sessions Configuration: the 120 sessions of the card; Change edits the
// selected one.  Save keeps the panel values.
async function oscEditSessions(o) {
  const title = osaTitle("Edit Sessions Configuration", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  const m3215 = cfg.mode === "3215", max = m3215 ? 32 : 120;
  const sessions = new Map(cfg.panel.sessions.map((s) => [s.index, { ...s }]));
  const name = "es-" + Math.random().toString(36).slice(2);
  const holder = h("div", { style: { display: "flex", flexDirection: "column", flex: 1, minHeight: 0 } });
  let radios;
  function draw(keep = 0) {
    const rows = [...Array(max).keys()].map((i) => sessions.get(i + 1) || { index: i + 1 });
    radios = rows.map((_, i) => h("input", { type: "radio", name, checked: i === keep }));
    radios.onpick = change;
    holder.replaceChildren(oscSessionTable(rows, radios, cfg.mode));
  }
  draw();
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: m3215 ? 900 : 1060, height: 520, icon: ICONS.osa,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], ...oscPartitionRows(cfg)]),
      ...(m3215 ? [h("p", { class: "hint" }, 'To change session data, select a line and click "Change". To save session data, click "Save".')] : []), holder, err,
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: save }, "Save"), h("button", { onclick: change }, "Change"),
        h("button", { onclick: () => win.close() }, "Cancel"),
        h("button", { onclick: () => messageBox("Help", "Select a session and click Change to define, change or delete it. Save keeps the session table " +
          "as the panel values; Validate panel values checks them and Activate configuration makes them active.", [["OK"]], { width: 460, height: 210 }) }, "Help"))),
  });
  function change() {
    const i = radios.findIndex((x) => x.checked); if (i < 0) return;
    const put = (s) => { if (s) sessions.set(i + 1, s); else sessions.delete(i + 1); draw(i); };
    if (m3215) return oscEditSession3215(o, cfg, sessions.get(i + 1) || { index: i + 1, css: parseInt(cfg.css, 16), iid: parseInt(cfg.iid, 16), device: "", name: "", client_ip: "", attn: 3 },
      !sessions.has(i + 1), put);
    oscEditSession(o, cfg, sessions.get(i + 1) || { index: i + 1, css: parseInt(cfg.css, 16), iid: parseInt(cfg.iid, 16), device: "", lu: "", client_ip: "",
      ip_filter: "255.255.255.255", type: 1, dhd: null, rsp: false, rto: 60 }, !sessions.has(i + 1), (s) => {
      if (s) sessions.set(i + 1, s); else sessions.delete(i + 1);
      draw(i);
    });
  }
  async function save() {
    try { await api("PUT", osaPath(o, "/config"), { sessions: [...sessions.values()] }); win.close(); } catch (e) { err.textContent = e.message; }
  }
}

// Edit Session Configuration (SA23-2266 figure 13).
function oscEditSession(o, cfg, s, isNew, done) {
  const title = osaTitle("Edit Session Configuration", o);
  const uid = Math.random().toString(36).slice(2);
  const hex = (v) => (v == null ? "" : Number(v).toString(16).toUpperCase());
  const css = h("input", { type: "text", value: hex(s.css), style: { width: "3em" } });
  const iid = h("input", { type: "text", value: hex(s.iid), style: { width: "3em" } });
  const dl = h("datalist", { id: "osc-dev-" + uid }, ...cfg.devices.map((d) => h("option", { value: d.device }, `${d.device} (${d.type})`)));
  const devText = h("input", { type: "text", value: s.device || cfg.devices[0]?.device || "", list: "osc-dev-" + uid, style: { width: "6em" } });
  const lu = h("input", { type: "text", value: s.lu || "", maxlength: 8, style: { width: "8em" } });
  const ip = h("input", { type: "text", value: s.client_ip || "0.0.0.0", style: { width: "10em" } });
  const filt = h("input", { type: "text", value: s.ip_filter || "255.255.255.255", style: { width: "10em" } });
  const radio = (group, checked, label, extra) => { const r = h("input", { type: "radio", name: group + uid, checked }); return [r, h("label", { style: { display: "block" } }, r, " " + label, ...(extra ? [" ", extra] : []))]; };
  const [tTn, tTnL] = radio("t", s.type === 1, "TN3270"), [tOp, tOpL] = radio("t", s.type === 2, "Operator Console"), [tPr, tPrL] = radio("t", s.type === 3, "Printer");
  const dhdUser = h("input", { type: "text", value: s.dhd > 0 && s.dhd !== 60 ? s.dhd : "", style: { width: "6em" } });
  const [dOff, dOffL] = radio("d", s.dhd == null, "Disable"), [d60, d60L] = radio("d", s.dhd === 60, "Enable with defaulted deferment of 60 seconds");
  const [dInf, dInfL] = radio("d", s.dhd === 0, "Enable with no timeout for deferment");
  const [dUser, dUserL] = radio("d", s.dhd > 0 && s.dhd !== 60, "Enable with user specified (1-86400 seconds)", dhdUser);
  const [rOn, rOnL] = radio("r", !!s.rsp, "Enable"), [rOff, rOffL] = radio("r", !s.rsp, "Disable");
  const rtoUser = h("input", { type: "text", value: [5, 10, 60, null].includes(s.rto) ? "" : s.rto, style: { width: "6em" } });
  const [oOff, oOffL] = radio("o", s.rto == null, "Disable"), [oLow, oLowL] = radio("o", s.rto === 5, "Low (5 seconds)");
  const [oMed, oMedL] = radio("o", s.rto === 10, "Medium (10 seconds)"), [oHigh, oHighL] = radio("o", s.rto === 60, "High (60 seconds)");
  const [oUser, oUserL] = radio("o", ![5, 10, 60, null].includes(s.rto), "User specified (5-300 seconds)", rtoUser);
  const err = h("div", { class: "error" });
  const col = (...el) => h("div", { style: { flex: 1, minWidth: 0 } }, ...el);
  const win = WM.create({
    title, width: 760, height: 560, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], ["Session Index:", String(s.index)], ["State:", isNew ? "Not configured" : (s.state || "Configured")]]),
      h("div", { style: { display: "flex", gap: "10px" } },
        col(h("div", { class: "form" }, ...field("CSS Value (0-3)", css), ...field("MIFID (1-F)", iid), ...field("Device number", h("span", {}, devText, dl), "the channel's devices: " + cfg.devices.map((d) => d.device).join(", ")),
          ...field("LU name", lu, "1-8 characters"), ...field("Client's IP address", ip), ...field("IP Filter", filt)),
          h("fieldset", {}, h("legend", {}, "Session type"), tTnL, tOpL, tPrL),
          h("fieldset", {}, h("legend", {}, "Response mode"), rOnL, rOffL)),
        col(h("fieldset", {}, h("legend", {}, "Defer host disconnect"), dOffL, d60L, dInfL, dUserL),
          h("fieldset", {}, h("legend", {}, "Read Timeout"), oOffL, oLowL, oMedL, oHighL, oUserL))),
      h("p", { class: "hint" }, "Note: If this session is active, then changing configurations can cause client connection to drop."), err,
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: ok }, "OK"),
        h("button", { disabled: isNew, onclick: () => { win.close(); done(null); } }, "Delete Session"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function ok() {
    const n = (v) => Number.parseInt(String(v).trim(), 10);
    const out = { index: s.index, css: css.value.trim(), iid: iid.value.trim(), device: devText.value.trim().toUpperCase(), lu: lu.value.trim(),
      client_ip: ip.value.trim() === "0.0.0.0" ? "" : ip.value.trim(), ip_filter: filt.value.trim() || "255.255.255.255",
      type: tTn.checked ? 1 : tOp.checked ? 2 : 3, rsp: rOn.checked,
      dhd: dOff.checked ? null : d60.checked ? 60 : dInf.checked ? 0 : n(dhdUser.value),
      rto: oOff.checked ? null : oLow.checked ? 5 : oMed.checked ? 10 : oHigh.checked ? 60 : n(rtoUser.value) };
    if (!/^[0-3]$/.test(out.css)) return (err.textContent = "The CSS value is 0 to 3.");
    if (!/^[1-9A-Fa-f]$/.test(out.iid)) return (err.textContent = "The MIFID is 1 to F.");
    if (!/^[0-9A-F]{1,4}$/.test(out.device)) return (err.textContent = "The device number is 1 to 4 hexadecimal digits.");
    if (dUser.checked && !(out.dhd >= 1 && out.dhd <= 86400)) return (err.textContent = "The deferment is 1 to 86400 seconds.");
    if (oUser.checked && !(out.rto >= 5 && out.rto <= 300)) return (err.textContent = "The read timeout is 5 to 300 seconds.");
    if (!out.lu && !out.client_ip) return (err.textContent = "Give an LU name, a client's IP address, or both.");
    out.css = parseInt(out.css, 16); out.iid = parseInt(out.iid, 16); out.device = out.device.padStart(4, "0");
    win.close(); done(out);
  }
}

// Edit Session Configuration, 3215 mode (SA23-2247 figure 13).
function oscEditSession3215(o, cfg, s, isNew, done) {
  const title = osaTitle("Edit Session Configuration", o);
  const uid = Math.random().toString(36).slice(2);
  const opts = (vals, cur) => vals.map((v) => h("option", { value: v, selected: v === cur }, v));
  const css = h("select", {}, ...opts(["0", "1", "2", "3"], Number(s.css ?? 0).toString(16).toUpperCase()));
  const iid = h("select", {}, ...opts([..."123456789ABCDEF"], Number(s.iid ?? 1).toString(16).toUpperCase()));
  const dl = h("datalist", { id: "osc-dev-" + uid }, ...cfg.devices.map((d) => h("option", { value: d.device }, `${d.device} (${d.type})`)));
  const dev = h("input", { type: "text", value: s.device || cfg.devices[0]?.device || "", list: "osc-dev-" + uid, style: { width: "6em" } });
  const nm = h("input", { type: "text", value: s.name || "", maxlength: 25, style: { width: "16em" } });
  const ip = h("input", { type: "text", value: s.client_ip || "0.0.0.0", style: { width: "10em" } });
  const attn = h("input", { type: "text", value: String(s.attn ?? 3), style: { width: "4em" } });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: 560, height: 470, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)], ["Lan port type:", "OSC-ICC 3215 for TPF"], ["Session Index:", String(s.index)],
      ["Session state:", isNew ? "Not configured" : (s.state || "Configured")]]),
      h("div", { class: "form" }, ...field("CSS Value", css), ...field("MIFID", iid),
        ...field("Device number", h("span", {}, dev, dl), "the channel's devices: " + cfg.devices.map((d) => d.device).join(", ")),
        ...field("Session Name", nm, "1-25 characters, unique"), ...field("Client's IP address", ip, "0.0.0.0: any client"),
        ...field("Attention delay timer", attn, "3-60 seconds")),
      h("p", { class: "hint" }, "Note: If this session is active, then changing configurations can cause client connection to drop."), err,
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: ok }, "OK"),
        h("button", { disabled: isNew, onclick: () => { win.close(); done(null); } }, "Delete Session"),
        h("button", { onclick: () => win.close() }, "Cancel"),
        h("button", { onclick: () => messageBox("Help", "The session name is what the client sends when the card asks for it (OSAC1002I Send Session Name). " +
          "With a client's IP address, only that client may use the session. The attention delay timer is how long the card waits before it presents an attention " +
          "to the host after a line from the client.", [["OK"]], { width: 480, height: 230 }) }, "Help"))),
  });
  function ok() {
    const out = { index: s.index, css: parseInt(css.value, 16), iid: parseInt(iid.value, 16), device: dev.value.trim().toUpperCase(), name: nm.value.trim(),
      client_ip: ip.value.trim() === "0.0.0.0" ? "" : ip.value.trim(), attn: Number.parseInt(attn.value.trim(), 10) };
    if (!/^[0-9A-F]{1,4}$/.test(out.device)) return (err.textContent = "The device number is 1 to 4 hexadecimal digits.");
    if (!/^[\x21-\x7E]{1,25}$/.test(out.name)) return (err.textContent = "The session name is 1 to 25 printable characters, without blanks.");
    if (!(out.attn >= 3 && out.attn <= 60)) return (err.textContent = "The attention delay timer is 3 to 60 seconds.");
    out.device = out.device.padStart(4, "0");
    win.close(); done(out);
  }
}

// Edit Server Configuration, 3215 mode (SA23-2247 figure 14).
function oscEditServer3215(o, cfg, title) {
  const s = cfg.panel.server;
  const t = (v, w = "10em") => h("input", { type: "text", value: v, style: { width: w } });
  const f = { name: t(s.name || "", "12em"), host_ip: t(s.host_ip || "0.0.0.0"), port: t(String(s.port ?? 0), "6em"), gateway: t(s.gateway || "0.0.0.0"),
    subnet: t(s.subnet || "0.0.0.0"), reconnect: t(String(s.reconnect ?? 180), "7em"), noop: t(String(s.noop ?? 180), "5em"),
    frame: h("select", {}, ...["DIX", "SNAP"].map((x) => h("option", { selected: (s.frame || "DIX") === x }, x))), mtu: t(String(s.mtu ?? 576), "6em") };
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: 620, height: 520, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)]]),
      h("div", { class: "form" }, ...field("Server name", f.name), ...field("Host IP address", f.host_ip), ...field("TCP port", f.port, "0-65535"),
        ...field("Default Gateway", f.gateway), ...field("Subnet Mask", f.subnet), ...field("Session reconnect time", f.reconnect, "0-86400 seconds"),
        ...field("Telnet non-operational time interval", f.noop, "0-180 seconds"), ...field("Frame type", f.frame), ...field("MTU Size(B)", f.mtu, "256-1492")),
      h("p", { class: "hint" }, "The recommended frame type for OSA-ICC is DIX. Changing the frame type to another mode without checking with your Network Administrator could cause a loss of connectivity to your sessions."),
      h("p", { class: "hint" }, "Changing host IP address or port will cause dropping of any currently connected sessions."),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: ok }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"),
        h("button", { onclick: () => messageBox("Help", "The host IP address is an address of the Support Element's host, where the card listens for clients. " +
          "Session reconnect time: how long a session stays connected to the host after its client goes (0: not at all). Telnet non-operational time interval: " +
          "how often the card sends a Telnet NOP to find clients that have gone (0: never).", [["OK"]], { width: 500, height: 240 }) }, "Help"))),
  });
  async function ok() {
    const server = Object.fromEntries(Object.entries(f).map(([k, x]) => [k, x.value.trim()]));
    try { await api("PUT", osaPath(o, "/config"), { server }); win.close(); } catch (e) { err.textContent = e.message; }
  }
}

// Edit Server Configuration (SA23-2266 figure 14).
async function oscEditServer(o) {
  const title = osaTitle("Edit Server Configuration", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  if (cfg.mode === "3215") return oscEditServer3215(o, cfg, title);
  const srv = cfg.panel.server;
  const inputs = ["0", "1"].map((id) => {
    const p = srv.ports[id] || {};
    const t = (v, w = "10em") => h("input", { type: "text", value: v, style: { width: w } });
    const frame = h("select", {}, ...["DIX", "SNAP"].map((f) => h("option", { selected: (p.frame || "DIX") === f }, f)));
    return { id, name: t(p.name || "", "12em"), host_ip: t(p.host_ip || "0.0.0.0"), port: t(String(p.port ?? 0), "6em"), subnet: t(p.subnet || "0.0.0.0"), frame, mtu: t(String(p.mtu ?? 1492), "6em") };
  });
  const gw = h("input", { type: "text", value: srv.gateway || "0.0.0.0", style: { width: "10em" } });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: 720, height: 430, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)]]),
      h("div", { style: { display: "flex", gap: "10px" } }, ...inputs.map((x) => h("fieldset", { style: { flex: 1 } }, h("legend", {}, `Physical Port ${x.id}`),
        h("div", { class: "form" }, ...field("Server name", x.name), ...field("Host IP address", x.host_ip), ...field("TCP port", x.port),
          ...field("Subnet Mask", x.subnet), ...field("Frame type", x.frame), ...field("MTU Size(B)", x.mtu, "256-1492"))))),
      h("div", { class: "form" }, ...field("Default Gateway", gw)),
      h("p", { class: "hint" }, "A physical port whose host IP address and TCP port are zero is not used. At least one port must be defined. " +
        "The host IP address is an address of the Support Element's host, where the port listens for TN3270E clients."),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: ok }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function ok() {
    const ports = {};
    for (const x of inputs) ports[x.id] = { name: x.name.value.trim(), host_ip: x.host_ip.value.trim(), port: x.port.value.trim(), subnet: x.subnet.value.trim(), frame: x.frame.value, mtu: x.mtu.value.trim() };
    try { await api("PUT", osaPath(o, "/config"), { server: { ports, gateway: gw.value.trim() } }); win.close(); } catch (e) { err.textContent = e.message; }
  }
}

async function oscValidatePanel(o) {
  const title = osaTitle("Validate Panel Values", o);
  try {
    const r = await api("PUT", osaPath(o, "/config"), { validate: true });
    if (!r.messages.length) return messageBox(title, "The command completed.", [["OK"]]);
    const b = await messageBox(title, `The configuration data contains warnings(s)/error(s). The return code is ${r.rc}. Please use the Display Validate Panel Errors to see them.` +
      (r.ok ? "\n\nThere are warnings only: the panel values can be activated." : ""),
      [["OK", false], ["Display Validate Panel Errors", true]], { width: 520, height: 220, error: !r.ok });
    if (b) osaMessages(osaTitle("Display Validate Panel Errors", o), r.messages, "Errors and warnings from the last validation of the panel values:");
  } catch (e) { showError(e.message, title); }
}

// Manual Configuration Options (SA23-2266 figure 16).
function oscManualOptions(o, r) {
  const title = osaTitle("Manual Configuration Options", o);
  const win = functionWindow(title, [["Channel ID:", osaChan(o)], ["Lan port type:", r.lan_port_type]], [
    { label: "Import source file", run: () => osaImportSource(o) },
    { label: "Export source file", run: () => api("GET", osaPath(o, "/source")).then((s) => saveText(s.file, s.text)).catch(osaFail(title)) },
    { label: "Import source file by FTP", disabled: "Not available: use Import source file" },
    { label: "Export source file by FTP", disabled: "Not available: use Export source file" },
    { label: "Edit source file", run: () => osaEditSource(o) },
    { label: "Validate source file", run: () => oscValidateSource(o) },
  ], { keep: true, intro: "", legend: "Configuration file options" });
  win.client.append(h("p", { class: "hint" }, "Note: After the source file has been validated, you must use the Activate Configuration function on the Advanced Facilities panel to make it active, or your present changes will be lost."));
}

async function oscValidateSource(o) {
  const title = osaTitle("Validate Source File", o);
  try {
    const s = await api("GET", osaPath(o, "/source"));
    const r = await api("PUT", osaPath(o, "/source"), { text: s.text, validate: true });
    if (!r.messages.length) return messageBox(title, "The command completed.", [["OK"]]);
    const b = await messageBox(title, (r.ok ? `The validate completed with warnings. The return code is ${r.rc}.` : `The validate failed. The return code is ${r.rc}.`) +
      " Please use the Edit Source File to see the warning/error messages.", [["OK", false], ["Edit Source File", true]], { width: 520, height: 210, error: !r.ok });
    if (b) osaEditSource(o);
  } catch (e) { showError(e.message, title); }
}

async function oscActivate(o) {
  const title = osaTitle("Activate Configuration", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  if (!cfg.validated_from) return showError("There is no validated configuration to activate. Validate the panel values (Panel configuration options) or the source file (Manual configuration options) first.", title);
  if (!(await messageBox(title, "This function makes any configuration changes active immediately. This could result in active sessions being dropped. " +
    "Do you want to continue with the activate configuration?", [["Yes", true], ["No", false]], { width: 500, height: 210 }))) return;
  try {
    const r = await osaAction(o, "osa_activate");
    const b = await messageBox(title, r.errors.length ? `The configuration was activated with errors. Use Display activate configuration errors to see them.`
      : `The command completed.${r.restarted ? "" : " The card uses the configuration when the image is activated or the channel is configured on."}`,
      r.errors.length ? [["OK", false], ["Display Errors", true]] : [["OK", false]], { width: 480, height: 200, error: r.errors.length > 0 });
    if (b) oscActivateErrors(o);
  } catch (e) { showError(e.message, title); }
}

async function oscActivateErrors(o) {
  const title = osaTitle("Display Activate Configuration Errors", o);
  const cfg = await osaConfig(o, title); if (!cfg) return;
  okWindow(title, h("div", {}, kv([["Channel ID:", osaChan(o)], ["Configuration:", cfg.active ? "Activated" : "Default (no server, no sessions)"]]),
    h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", whiteSpace: "pre-wrap", userSelect: "text", minHeight: "6em" } },
      cfg.activate_errors.length ? cfg.activate_errors.join("\n") : "No errors were reported by the last activation.")), 680, 340);
}

// Debug Utilities (SA23-2266 figure 20).
function oscDebug(o, r) {
  functionWindow(osaTitle("Debug Utilities", o), [["Channel ID:", osaChan(o)], ["Lan port type:", r.lan_port_type]], [
    { label: "Ping", run: () => oscPing(o) },
    { label: "Trace route", disabled: "Not available on the Support Element's host" },
    { label: "Drop session", run: () => oscSessionDialog(o, "Drop Session", false) },
    ...(r.mode === "3215" ? [] : [{ label: "Logo controls", run: () => oscSessionDialog(o, "Logo Controls", true) },
      { label: "Query command", run: () => oscQuery(o) }]),
  ], { keep: true });
}

function oscOutput(title, text) {
  okWindow(title, h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", whiteSpace: "pre", overflow: "auto", userSelect: "text", flex: 1, margin: 0 } }, text), 640, 380);
}

function oscPing(o) {
  const title = osaTitle("Ping", o);
  const t = (v, w = "6em") => h("input", { type: "text", value: v, style: { width: w } });
  const ip = t("", "10em"), len = t("256"), cnt = t("1"), tmo = t("10");
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: 460, height: 300, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)]]),
      h("div", { class: "form" }, ...field("Client's IP", ip), ...field("Length", len, "8-32000 bytes"), ...field("Count", cnt, "1-10"), ...field("Timeout", tmo, "1-60 seconds")),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: go }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function go() {
    osaAction(o, "osc_ping", { ip: ip.value.trim(), length: len.value, count: cnt.value, timeout: tmo.value })
      .then((r) => { win.close(); oscOutput(title, r.output); }).catch((e) => { err.textContent = e.message; });
  }
}

// Drop session and Logo controls: a session index.
function oscSessionDialog(o, name, logo) {
  const title = osaTitle(name, o);
  const idx = h("input", { type: "text", style: { width: "5em" } });
  const uid = "lg-" + Math.random().toString(36).slice(2);
  const en = h("input", { type: "radio", name: uid, checked: true }), dis = h("input", { type: "radio", name: uid });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: 440, height: logo ? 290 : 220, icon: ICONS.osa, noMin: true,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)]]), h("div", { class: "form" }, ...field("Session index", idx, o.mode === "3215" ? "1-32" : "1-120")),
      ...(logo ? [h("fieldset", {}, h("legend", {}, "Logo"), h("label", { style: { display: "block" } }, en, " Enable logo"), h("label", { style: { display: "block" } }, dis, " Disable logo"))] : []),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: go }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function go() {
    const session = Number.parseInt(idx.value, 10);
    osaAction(o, logo ? "osc_logo" : "osc_drop", logo ? { session, enable: en.checked } : { session })
      .then(() => { win.close(); messageBox(title, "The command completed.", [["OK"]]); }).catch((e) => { err.textContent = e.message; });
  }
}

function oscQuery(o) {
  const title = osaTitle("Query Command", o);
  const cmd = h("input", { type: "text", value: "help", style: { width: "20em" } });
  const out = h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", whiteSpace: "pre", overflow: "auto", userSelect: "text", flex: 1, margin: 0 } });
  const run = () => osaAction(o, "osc_query", { command: cmd.value }).then((r) => { out.textContent = r.output; }).catch(osaFail(title));
  cmd.addEventListener("keydown", (e) => { if (e.key === "Enter") run(); });
  const win = WM.create({
    title, width: 640, height: 420, icon: ICONS.osa,
    content: (c) => c.append(kv([["Channel ID:", osaChan(o)]]), h("div", { class: "form" }, ...field("Command", cmd, "help, arp, route, sessions, server")), out,
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: run }, "Send"), h("button", { onclick: () => win.close() }, "Close"))),
  });
  run();
}

// System Information: the CPC and the machine that emulates it.
// Global OSA Status (SE, Service): every networking OSA channel on the CPC.
async function globalOsaStatus(sel) {
  for (const cpc of uniqueCpcs(sel)) {
    const T = `Global OSA Status - ${cpc.name}`;
    const body = h("tbody"), err = h("div", { class: "error" });
    let rows = [], cur = null;
    const COLS = [["PCHID", "pchid"], ["Status", "status"], ["CSS.CHPID", "css_chpid"], ["Partition", "partition"], ["Type", "type"],
      ["Card", "card"], ["Devices", "devices"], ["Port 0", "port"], ["MAC address", "mac"], ["Shared", "shared_by"]];
    const draw = () => body.replaceChildren(...(rows.length ? rows.map((r) => {
      const tr = h("tr", { class: cur === r ? "sel" : "", onclick: () => { cur = r; draw(); }, ondblclick: () => { cur = r; details(); } },
        ...COLS.map(([, k]) => h("td", {}, r[k] || "-")));
      return tr;
    }) : [h("tr", {}, h("td", { colspan: COLS.length }, "This CPC has no networking OSA channels."))]));
    const fill = async () => {
      try { rows = (await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/osa-status`)).rows; } catch (e) { return showError(e.message, T); }
      for (const r of rows) r.shared_by = r.shared ? `${r.shared} partitions` : "No";
      cur = rows.find((r) => cur && r.partition === cur.partition && r.chpid === cur.chpid) || rows[0] || null;
      draw();
    };
    const details = async () => {
      err.textContent = "";
      if (!cur) { err.textContent = "Select a channel."; return; }
      let d;
      try { d = await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/osa-status/${encodeURIComponent(cur.partition)}/${cur.chpid}`); }
      catch (e) { err.textContent = e.message; return; }
      const kvs = [["PCHID", d.pchid], ["CSS.CHPID", `${cur.css_chpid || "0." + d.chpid}`], ["Partition", d.partition], ["Channel status", d.status],
        ["Type", d.type], ["Devices", d.devices.join(", ")]];
      if (d.port) {
        kvs.push(["Card description", d.description], ["LAN port type", d.lan_port_type], ["Code level", [].concat(d.code_level || [])[0] || "-"],
          ["Port 0 state", d.port.state], ["Port disabled", d.port.disabled], ["Local MAC address", d.params.local_mac],
          ["Universal MAC address", d.params.universal_mac], ["Active speed/mode", d.params.active_mode],
          ["Packets transmitted", String(d.params.tx_packets ?? "-")], ["Packets received", String(d.params.rx_packets ?? "-")],
          ["Device statement", d.params.statement]);
        if (d.shared) kvs.push(["Shared port", `host bridge ${d.shared.bridge}, for ${d.shared.partitions.join(", ")}`]);
      } else kvs.push(["Device statement", d.statement], ["Note", "More is shown while the channel is operating."]);
      const dw = WM.create({
        title: `Global OSA Status Details - ${d.partition} CHPID ${d.chpid}`, width: 680, height: d.port ? 520 : 320, icon: ICONS.globalOsa,
        content: (c) => c.append(kv(kvs), h("div", { style: { flex: 1 } }),
          h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => dw.close() }, "OK"))),
      });
    };
    const win = WM.create({
      title: T, width: 900, height: 420, icon: ICONS.globalOsa,
      content: (c) => c.append(
        h("p", { class: "hint", style: { margin: "0 0 6px" } }, "PCHIDs are numbered from the partition number and the CHPID, as in the I/O Configuration Analyzer; a shared channel's PCHID is F, its CSS and the CHPID, the same in every partition."),
        h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, ...COLS.map(([t]) => h("th", {}, t)))), body)), err,
        h("div", { class: "buttons right" }, h("button", { onclick: details }, "Details..."), h("button", { onclick: fill }, "Refresh"),
          h("button", { class: "default", onclick: () => win.close() }, "OK"))),
    });
    fill();
  }
}

// Storage Information (SE): the storage installed and each partition's.
async function storageInfo(sel) {
  for (const cpc of uniqueCpcs(sel)) {
    const T = `Storage Information - ${cpc.name}`;
    const base = h("div"), body = h("tbody");
    const mbs = (n) => (n == null ? "-" : n >= 1024 && n % 1024 === 0 ? `${n / 1024} GB` : `${n} MB`);
    const fill = async () => {
      let r;
      try { r = await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/storage`); } catch (e) { return showError(e.message, T); }
      base.replaceChildren(kv([["Installed storage", mbs(r.installed) + " (the host's memory)"], ["Available on the host", mbs(r.available)],
        ["Defined in image profiles", mbs(r.defined)], ["Allocated to active partitions", mbs(r.allocated)]]));
      body.replaceChildren(...r.partitions.map((p) => h("tr", {}, h("td", {}, p.name), h("td", {}, p.status), h("td", {}, mbs(p.initial)),
        h("td", {}, mbs(p.main)), h("td", {}, mbs(p.expanded)), h("td", {}, p.locked == null ? "-" : p.locked ? "Yes" : "No"), h("td", {}, mbs(p.host_memory)))));
    };
    const parts = h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
      h("thead", {}, h("tr", {}, ...["Partition", "Status", "Initial (profile)", "Main storage", "Expanded", "Locked", "Host memory used"].map((x) => h("th", {}, x)))), body));
    const nb = notebook([{ title: "Base System Storage Allocation", tab: "Base", el: base },
      { title: "Logical Partition Storage Allocation", tab: "Partitions", el: h("div", { class: "nd-page" }, parts,
        h("p", { class: "hint", style: { margin: "6px 0 0" } }, "Main and expanded storage are as Hercules reports them (qstor) while the partition is active; host memory used is the resident size of its Hercules process.")) }]);
    const win = WM.create({
      title: T, width: 760, height: 440, icon: ICONS.storageInfo,
      content: (c) => c.append(nb.el, h("div", { class: "buttons right" }, h("button", { onclick: fill }, "Refresh"),
        h("button", { class: "default", onclick: () => win.close() }, "OK"))),
    });
    fill();
  }
}

async function systemInfo(sel) {
  for (const cpc of uniqueCpcs(sel)) {
    let r;
    try { r = await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/sysinfo`); } catch (e) { showError(e.message, "System Information"); continue; }
    const gb = (n) => (n / 1073741824).toFixed(1) + " GB";
    const up = (s) => `${Math.floor(s / 86400)}d ${Math.floor(s % 86400 / 3600)}h ${Math.floor(s % 3600 / 60)}m`;
    const cps = r.images.filter((i) => !/^Not activated/.test(i.status)).reduce((a, i) => a + i.numcpu, 0);
    const stor = r.images.filter((i) => !/^Not activated/.test(i.status)).reduce((a, i) => a + i.mainsize, 0);
    const nb = notebook([
      { title: "System", tab: "System", el: kv([["CPC name", r.cpc.name], ["Machine type", r.cpc.type], ["Model", r.cpc.model],
        ["Serial number", r.cpc.serial], ["Support Element", r.se.name], ["Console version", r.se.version],
        ["Images defined", String(r.images.length)], ["Active images: processors", String(cps)], ["Active images: storage", stor + " MB"]]) },
      { title: "Processor Emulation", tab: cpc.se?.kind === "ferrite" ? "Ferrite" : "Hercules", el: h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", margin: 0, userSelect: "text", whiteSpace: "pre-wrap" } }, r.hercules.join("\n")) },
      { title: "Host Hardware", tab: "Host", el: kv([["Operating system", r.host.system], ["Architecture", r.host.machine],
        ["Processor", r.host.processor || "-"], ["Processors (cores)", String(r.host.processors)],
        ["Memory", r.host.memory ? `${gb(r.host.memory)} (${gb(r.host.memory_free)} available)` : "-"],
        ["Load average", r.host.load.map((x) => x.toFixed(2)).join("  ")], ["Up", r.host.uptime ? up(r.host.uptime) : "-"],
        ["Data disk", r.disk.total ? `${gb(r.disk.free)} free of ${gb(r.disk.total)}` : "-"]]) },
      { title: "Images", tab: "Images", el: h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["Image", "Status", "Mode", "Architecture", "Processors", "Storage", "Devices", "CHPIDs"].map((t) => h("th", {}, t)))),
        h("tbody", {}, ...r.images.map((i) => h("tr", {}, h("td", {}, i.name), h("td", {}, i.status), h("td", {}, i.mode), h("td", {}, i.archmode),
          h("td", {}, i.processors), h("td", { class: "num" }, i.mainsize + " MB"), h("td", { class: "num" }, i.devices),
          h("td", {}, i.chpids.map((c) => "0." + c).join(" "))))))) },
    ]);
    const win = WM.create({
      title: `System Information - ${cpc.name}`, width: 640, height: 440, icon: ICONS.sysinfo,
      content: (c) => c.append(nb.el, h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
    });
  }
}

// Notebook page: which statuses count as acceptable for this object, with the
// colour each unacceptable status is shown in.  "Save as default" applies the
// setting to every object of the same type.
function acceptablePage(o) {
  const statuses = STATUSES[o.kind];
  const current = acceptableFor(o);
  const now = objStatus(o);
  const boxes = statuses.map((st) => [st, h("input", { type: "checkbox", checked: current.includes(st) })]);
  const msg = h("span", { class: "hint" });
  const put = (object, statuses) => api("PUT", "/api/acceptable-status", { object, name: object.startsWith("default:") ? `all ${o.kind} objects` : objName(o), statuses });
  const store = (key, chosen) => { if (chosen.length === 1 && chosen[0] === "Operating") delete S.acceptable[key]; else S.acceptable[key] = chosen; };
  const chosen = () => boxes.filter(([, cb]) => cb.checked).map(([st]) => st);
  return h("div", {},
    h("p", {}, `Select the statuses that are acceptable for ${objName(o)}. Any other status is an exception, shown in its colour.`),
    h("fieldset", {}, h("legend", {}, "Acceptable status"), ...boxes.map(([st, cb]) =>
      h("div", { class: "status-row" }, h("label", {}, cb, h("span", { class: "swatch", style: { background: paint("status", st) } }), st,
        st === now ? h("b", {}, "  (current status)") : null)))),
    h("div", { class: "buttons" },
      h("button", { onclick: async () => {
        try { await put(objKey(o), chosen()); store(objKey(o), chosen()); msg.textContent = "Saved."; scheduleRender(); }
        catch (e) { showError(e.message, "Acceptable Status"); }
      } }, "Save"),
      h("button", { onclick: async () => {
        try {
          await put("default:" + o.kind, chosen()); store("default:" + o.kind, chosen());
          // Objects of this type that had their own setting now follow the default.
          for (const k of Object.keys(S.acceptable).filter((k) => k[0] === objKey(o)[0] && k[1] === ":")) {
            await put(k, ["Operating"]); delete S.acceptable[k];
          }
          msg.textContent = `Saved for all ${({ cpc: "CPCs", image: "images", cp: "CPs" })[o.kind]}.`; scheduleRender();
        } catch (e) { showError(e.message, "Acceptable Status"); }
      } }, "Save as default"),
      h("button", { onclick: () => boxes.forEach(([st, cb]) => { cb.checked = st === "Operating"; }) }, "Default"), msg));
}

function cpcDetails(o) {
  const c = o.cpc;
  const gen = h("div", {}, kv([["CPC name", c.name], ["Machine type", c.type], ["Model", c.model], ["Serial number", c.serial],
    ["Status", c.status], ["Acceptable status", acceptableFor(o).join(", ") || "(none)"],
    ["Activation profile", c.activation_profile || "DEFAULT"], ["Last power-on reset", c.last_reset_profile ? `with ${c.last_reset_profile}` : "-"],
    ["Automatic activation", c.auto_activation ? "Enabled" : "Disabled"],
    ["Support Element", c.se?.name], ...(c.se?.url ? [["SE address", c.se.url]] : []),
    ...(c.se?.error ? [["Communication error", c.se.error]] : [])]), lockoutField(o));
  const imgs = h("table", { class: "details" }, h("tr", {}, h("th", {}, "Image"), h("th", {}, "Status"), h("th", {}, "Mode"), h("th", {}, "Processors"), h("th", {}, "Storage")),
    c.images.map((i) => h("tr", {}, h("td", {}, i.name), h("td", {}, i.status), h("td", {}, i.mode || "ESA/390"), h("td", {}, ptDescribe(ptProfile(i))), h("td", {}, i.mainsize + " MB"))));
  const nb = notebook([{ title: "Instance Information", tab: "Instance", el: gen }, { title: "Images", tab: "Images", el: imgs },
    { title: "Acceptable Status", tab: "Acceptable Status", el: acceptablePage(o) }]);
  const win = WM.create({
    title: `${c.name} Details`, width: 600, height: 480, icon: ICONS.details,
    content: (cl) => cl.append(nb.el, h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
}

// ------------------------------------------------------------- system activity
// Monitors Dashboard and System Activity (HMC and SE Operations Guides,
// Monitor).  Processor activity is Hercules' own CP utilization (blue).
// Hercules does not measure how busy a channel is, so channel activity
// (green) is the I/O rate: start subchannel operations per second, from each
// device's I/O count, shown against the busiest channel or CPC seen while
// the window is open.  Power and air temperature are not shown: there is
// nothing to measure them on.

const activeImages = (cpc) => cpc.images.filter((i) => i.state !== "not_activated" && i.state !== "deactivating");
// A Ferrite SE does not measure utilization: null, shown as not available.
const unmeasured = (cps) => cps.length > 0 && cps.every((c) => c.util == null);
const cpUtil = (cpus) => { if (unmeasured(Object.values(cpus || {}))) return null; const v = Object.values(cpus || {}).filter((c) => c.state !== "stopped").map((c) => c.util || 0); return v.length ? v.reduce((a, b) => a + b, 0) / Object.keys(cpus).length : 0; };

function cpcActivity(cpc) {
  const imgs = activeImages(cpc);
  if (!imgs.length) return null;
  const cps = imgs.flatMap((i) => Object.values(i.cpus || {}));
  return {
    cpu: unmeasured(cps) ? null : cps.length ? cps.reduce((a, c) => a + (c.state === "stopped" ? 0 : c.util || 0), 0) / cps.length : 0,
    mips: imgs.reduce((a, i) => a + (i.mips || 0), 0),
    sios: imgs.reduce((a, i) => a + (i.sios || 0), 0),
    images: imgs.length, cps: cps.length,
  };
}

function actBar(pct, label, chan, high) {
  if (pct == null) return h("div", { class: "bar sunken nodata" }, h("span", {}, "Not available"));
  const w = Math.max(0, Math.min(100, pct));
  return h("div", { class: "bar sunken" + (chan ? " chan" : "") + (high ? " high" : ""), title: high ? "Above the activity profile's threshold" : "" }, h("div", { style: { width: w + "%" } }), h("span", {}, label ?? Math.round(pct) + "%"));
}

// Peaks of I/O rates while activity windows are open, so a green bar has a
// scale: key -> highest rate seen.
const ioPeak = new Map();
const ioScale = (key, rate) => { const p = Math.max(ioPeak.get(key) || 0, rate, 1); ioPeak.set(key, p); return (100 * rate) / p; };

function monitorsDashboard(sel) {
  const want = sel.filter((o) => o.kind === "cpc").map((o) => o.cpc.id);
  const cpcs = () => S.cpcs.filter((c) => !want.length || want.includes(c.id));
  const checks = new Map();
  const table = h("tbody"), details = h("div");
  const open = new Set();
  function fill() {
    table.replaceChildren(...cpcs().map((c) => {
      const a = cpcActivity(c);
      if (!checks.has(c.id)) checks.set(c.id, h("input", { type: "checkbox", checked: cpcs().length === 1 }));
      return h("tr", { ondblclick: () => systemActivity([c]) },
        h("td", {}, checks.get(c.id)), h("td", {}, c.name), h("td", {}, c.status || ""),
        h("td", { style: { width: "150px" } }, actBar(a ? a.cpu : null)),
        h("td", { style: { width: "150px" } }, actBar(a && !isFerrite(c) ? ioScale("cpc:" + c.id, a.sios) : null, a ? `${a.sios} SIO/s` : null, true)),
        h("td", { class: "num" }, a ? a.mips.toFixed(1) : "-"),
        h("td", { class: "num" }, a ? `${a.images} / ${c.images.length}` : `0 / ${c.images.length}`));
    }));
    details.replaceChildren(...cpcs().map((c) => {
      const d = h("details", { class: "dash", open: open.has(c.id) },
        h("summary", {}, `${c.name} details`),
        h("table", { class: "details" },
          h("tr", {}, h("th", {}, "Partition"), h("th", {}, "Status"), h("th", {}, "Processors"), h("th", {}, "Processor activity"), h("th", {}, "MIPS"), h("th", {}, "SIO/s")),
          c.images.map((i) => {
            const on = i.state !== "not_activated";
            return h("tr", {}, h("td", {}, i.name), h("td", {}, i.status || ""),
              h("td", {}, on ? ptDescribe(ptRunning(i)) : "-"),
              h("td", { style: { width: "150px" } }, on ? actBar(cpUtil(i.cpus)) : actBar(null)),
              h("td", { class: "num" }, on ? (i.mips || 0).toFixed(1) : "-"), h("td", { class: "num" }, on ? i.sios || 0 : "-"));
          })));
      d.addEventListener("toggle", () => (d.open ? open.add(c.id) : open.delete(c.id)));
      return d;
    }));
  }
  let timer = null;
  const listener = (ev) => { if (ev.type === "status" || ev.type === "inventory") { clearTimeout(timer); timer = setTimeout(fill, 300); } };
  const win = WM.create({
    title: "Monitors Dashboard", width: 760, height: 500, icon: ICONS.dashboard, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(
      h("div", { class: "buttons" },
        h("button", { onclick: () => { const pick = cpcs().filter((x) => checks.get(x.id)?.checked); if (!pick.length) return showError("Select one or more CPCs.", "Monitors Dashboard"); systemActivity(pick); } }, "Open Activity")),
      h("p", { class: "hint" }, "Overview. Processor activity is the average of the CPs of the CPC's active partitions; channel activity is the I/O rate, against the highest seen while this window is open. Double-click a CPC for its system activity."),
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, h("th", {}, ""), h("th", {}, "CPC"), h("th", {}, "Status"), h("th", {}, "Processor usage"), h("th", {}, "Channel activity"), h("th", {}, "MIPS"), h("th", {}, "Active partitions"))),
        table)),
      h("div", { class: "listbox sunken", style: { flex: 1, marginTop: "6px", padding: "4px" } }, details),
      h("div", { class: "buttons right" }, h("button", { onclick: () => win.close() }, "Close"))),
  });
  S.listeners.add(listener);
  fill();
}

// System Activity: the summary (one line per CPC) and, for one CPC, the
// detail window.  With several CPCs, double-click a line for its details.
function systemActivity(cpcList) {
  const ids = cpcList.map((c) => c.id);
  const view = h("select", {}, [["both", "Processor and channel activity (graphics)"], ["proc", "Processor activity only"], ["text", "Processor and channel activity (text)"], ["chan", "Channel activity only"]]
    .map(([v, t]) => h("option", { value: v }, t)));
  const body = h("tbody");
  function fill() {
    const v = view.value;
    body.replaceChildren(...S.cpcs.filter((c) => ids.includes(c.id)).map((c) => {
      const a = cpcActivity(c);
      const io = a && !isFerrite(c);
      const proc = actBar(a ? a.cpu : null), chan = actBar(io ? ioScale("cpc:" + c.id, a.sios) : null, io ? `${a.sios} SIO/s` : null, true);
      const text = a && !io ? `${a.mips.toFixed(1)} MIPS; processor and channel activity are not measured` : a ? `Processors ${Math.round(a.cpu)}%, channels ${a.sios} SIO/s` : "Activity data is not available";
      return h("tr", { ondblclick: () => activityDetails(c) }, h("td", { style: { width: "100px" } }, c.name),
        v === "text" ? h("td", { colspan: 2 }, text) : v === "proc" ? h("td", { colspan: 2 }, proc) : v === "chan" ? h("td", { colspan: 2 }, chan)
          : [h("td", {}, proc), h("td", {}, chan)]);
    }));
  }
  view.onchange = fill;
  let timer = null;
  const listener = (ev) => { if (ev.type === "status" || ev.type === "inventory") { clearTimeout(timer); timer = setTimeout(fill, 300); } };
  const win = WM.create({
    title: "System Activity Summary", width: 620, height: 260, icon: ICONS.activity, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(h("div", { class: "form" }, ...field("View", view)),
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" }, body)),
      h("p", { class: "hint" }, "Blue: processor activity. Green: channel activity (I/O rate). Red: no activity data (no active partition). Double-click a CPC for its details.")),
  });
  S.listeners.add(listener);
  fill();
  if (ids.length === 1) activityDetails(cpcList[0]);
  return win;
}

// System Activity details for one CPC: its partitions, their CPs, and the
// I/O rate of each channel path, from the devices' I/O counts (polled), as
// the chosen system activity profile selects them.  Bars above the profile's
// thresholds are shown as high usage; each partition's peak MIPS and I/O rate
// come from Hercules (maxrates).
function activityDetails(cpcIn) {
  const procs = h("div"), chans = h("div");
  const last = new Map();      // image -> {t, io: {chpid: count}}
  const rates = new Map();     // "image chpid" -> SIO/s
  let peaks = {};              // image -> current maxrates interval
  let profs = { profiles: { DEFAULT: { partitions: [], chpids: [], cps: true, proc_threshold: 90, chan_threshold: 0 } }, assigned: "DEFAULT" };
  const pick = h("select", { onchange: () => fill() });
  const cpc = () => S.cpcs.find((c) => c.id === cpcIn.id) || cpcIn;
  const base = `/api/cpcs/${encodeURIComponent(cpcIn.id)}`;
  const prof = () => profs.profiles[pick.value] || profs.profiles[profs.assigned] || Object.values(profs.profiles)[0];
  const wanted = (list, x) => !list.length || list.includes(x);
  async function loadProfiles(keep) {
    try { profs = await api("GET", base + "/activity_profiles"); } catch { /* the DEFAULT above */ }
    const cur = keep && profs.profiles[pick.value] ? pick.value : profs.assigned;
    pick.replaceChildren(...Object.keys(profs.profiles).sort().map((n) => h("option", { value: n, selected: n === cur }, n + (n === profs.assigned ? " (assigned)" : ""))));
    fill();
  }
  function fill() {
    const c = cpc(), p = prof();
    const rows = [];
    for (const i of activeImages(c).filter((x) => wanted(p.partitions, x.name))) {
      const u = cpUtil(i.cpus), pk = peaks[i.name];
      rows.push(h("tr", {}, h("td", {}, h("b", {}, i.name)), h("td", {}, actBar(u, null, false, p.proc_threshold && u >= p.proc_threshold)),
        h("td", {}, `${(i.mips || 0).toFixed(1)} MIPS` + (isFerrite(c) ? "" : `, ${i.sios || 0} SIO/s`)),
        h("td", { title: pk && pk.from ? `Since ${pk.from}` : "" }, pk ? `${pk.mips.toFixed(1)} MIPS, ${pk.sios} SIO/s` : "")));
      if (p.cps) for (const [cp, v] of Object.entries(i.cpus || {})) {
        const cu = v.util == null && isFerrite(c) ? null : v.state === "stopped" ? 0 : v.util || 0;
        rows.push(h("tr", {}, h("td", { style: { paddingLeft: "18px" } }, `${cp} (${v.state})`), h("td", {}, actBar(cu, null, false, p.proc_threshold && cu >= p.proc_threshold)), h("td", {}), h("td", {})));
      }
    }
    procs.replaceChildren(rows.length ? h("table", { class: "details" }, h("tr", {}, h("th", { style: { width: "150px" } }, "Partition / CP"), h("th", { style: { width: "200px" } }, "Processor activity"), h("th", {}, "Now"), h("th", {}, "Peak (Hercules)")), rows)
      : h("p", { class: "hint" }, activeImages(c).length ? "No active partition is in this activity profile." : "No partition is active: activity data is not available."));
    const crow = [...rates.entries()].filter(([k]) => { const [img, ch] = k.split(" "); return wanted(p.partitions, img) && wanted(p.chpids, ch); }).sort();
    const top = Math.max(1, ...crow.map(([, r]) => r));
    chans.replaceChildren(crow.length ? h("table", { class: "details" }, h("tr", {}, h("th", { style: { width: "150px" } }, "Partition / CHPID"), h("th", { style: { width: "200px" } }, "Channel activity"), h("th", {}, "")),
      crow.map(([k, r]) => h("tr", {}, h("td", {}, k), h("td", {}, actBar((100 * r) / top, `${r.toFixed(1)} SIO/s`, true, p.chan_threshold && r >= p.chan_threshold)), h("td", {}))))
      : h("p", { class: "hint" }, isFerrite(c) ? "A Ferrite CPC does not measure channel activity." : rates.size ? "No channel path of this activity profile is in use." : "Measuring channel activity..."));
  }
  let tick = 0;
  async function poll() {
    for (const i of activeImages(cpc())) {
      let r;
      try { r = await api("GET", imgPath(cpc().id, i.name, "devices")); } catch { continue; }
      if (!r.live) continue;
      const io = {};
      for (const d of r.devices) if (d.io != null) io[d.chpid] = (io[d.chpid] || 0) + d.io;
      const t = Date.now(), prev = last.get(i.name);
      if (prev) for (const [ch, n] of Object.entries(io)) rates.set(`${i.name} ${ch}`, Math.max(0, (n - (prev.io[ch] || 0)) / ((t - prev.t) / 1000)));
      last.set(i.name, { t, io });
    }
    for (const k of [...rates.keys()]) if (!activeImages(cpc()).some((i) => k.startsWith(i.name + " "))) rates.delete(k);
    if (tick++ % 5 === 0) {
      try {
        const m = await api("GET", base + "/maxrates");
        peaks = Object.fromEntries(Object.entries(m.partitions).map(([n, v]) => [n, v.intervals[v.intervals.length - 1]]).filter(([, v]) => v));
      } catch { peaks = {}; }
    }
    fill();
  }
  const iv = setInterval(poll, 3000);
  let timer = null;
  const listener = (ev) => { if (ev.type === "status" || ev.type === "inventory") { clearTimeout(timer); timer = setTimeout(fill, 300); } };
  const nb = notebook([{ title: "Processor Activity", tab: "Processors", el: procs }, { title: "Channel Activity", tab: "Channels", el: chans }]);
  const win = WM.create({
    title: `System Activity - ${cpcIn.name}`, width: 700, height: 500, icon: ICONS.activity,
    onClose: () => { clearInterval(iv); S.listeners.delete(listener); },
    content: (c) => c.append(
      h("div", { class: "form" }, ...field("Activity profile", h("div", {}, ...[pick, " ",
        can("activity_profiles") && !isFerrite(cpcIn) && h("button", { onclick: () => activityProfiles(cpcIn, () => loadProfiles(true)) }, "Customize...")].filter(Boolean)))),
      nb.el,
      h("p", { class: "hint" }, "Channel activity is the I/O rate of each channel path, against the busiest one; Hercules does not measure channel busy time. Orange: above the activity profile's threshold. Peak: the highest rates Hercules observed in its current interval.")),
  });
  S.listeners.add(listener);
  loadProfiles(false);
  poll();
  return win;
}

// DASD Shadow Files (Hercules extension): checkpoints of an image's
// compressed DASD volumes.  Hercules' sf+ adds a shadow file that takes every
// write from then on; sf- backs the newest out (nomerge) or commits it
// (merge).  With the image not active, only a back-out (deleting the newest
// file) can be done.
async function shadowFiles(cpc, name) {
  const T = `DASD Shadow Files - ${name}`;
  const base = imgPath(cpc.id, name, "shadow");
  let data = null, chosen = null;
  const body = h("tbody"), state = h("p", { class: "hint" });
  const kb = (n) => (n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.ceil(n / 1024) + " KB");
  async function fill() {
    try { data = await api("GET", base); } catch (e) { return showError(e.message, T); }
    if (!data.devices.some((d) => d.devnum === chosen)) chosen = data.devices.find((d) => d.eligible)?.devnum || null;
    body.replaceChildren(...data.devices.map((d) => {
      const tr = h("tr", { class: (d.devnum === chosen ? "sel" : "") + (d.eligible ? "" : " dim"), onclick: () => { chosen = d.devnum; fill(); } },
        h("td", {}, d.devnum), h("td", {}, d.type), h("td", { title: d.file }, d.file ? d.file.split("/").pop() : "-"),
        h("td", {}, d.eligible ? (d.shadows.length ? `${d.shadows.length} (${d.shadows.map((x) => `${x.n}: ${kb(x.size)}${x.mode ? " " + x.mode : ""}`).join(", ")})` : "None") : "Not available"),
        h("td", {}, d.eligible ? (d.shadows.length ? `Writes go to shadow file ${d.shadows.length}` : "Writes go to the volume") : d.reason));
      return tr;
    }));
    state.textContent = data.active ? "The image is active: every operation is done by Hercules at once."
      : "The image is not active: shadow files are opened again when it is activated. Only Back Out (delete the newest shadow file) can be done now.";
  }
  async function op(o, confirmText) {
    const d = data?.devices.find((x) => x.devnum === chosen);
    if (!d) return showError("Select a device.", T);
    if (!d.eligible) return showError(`Device ${d.devnum} cannot have shadow files: ${d.reason}.`, T);
    if (confirmText && !(await messageBox(T, confirmText(d), [["Yes", true], ["No", false]]))) return;
    try {
      const r = await api("POST", `${base}/${d.devnum}/${o}`);
      await fill();
      const out = (r.output || []).filter((l) => !/HHC0033[3-9]I|HHC0034[01]I/.test(l)).map((l) => l.replace(/^\S+ /, ""));
      messageBox(T, r.text + (out.length ? "\n\n" + out.slice(0, 12).join("\n") : ""), [["OK", null]], { width: 560, height: out.length ? 320 : 190 });
    } catch (e) { await fill(); showError(e.message, T); }
  }
  const win = WM.create({
    title: T, width: 760, height: 400, icon: ICONS.shadowFiles,
    menu: [["Shadow File", () => [
      ["Checkpoint (add a shadow file)", () => op("checkpoint"), { disabled: !data?.active }],
      ["Back Out newest...", () => op("backout", (d) => `Back out shadow file ${d.shadows.length} of device ${d.devnum}? Every change made to the volume since that checkpoint is lost.`)],
      ["Commit newest...", () => op("commit", (d) => `Commit shadow file ${d.shadows.length} of device ${d.devnum}: merge it into ${d.shadows.length > 1 ? "shadow file " + (d.shadows.length - 1) : "the volume"}?`), { disabled: !data?.active }],
      null,
      ["Compress", () => op("compress"), { disabled: !data?.active }],
      ["Check", () => op("check"), { disabled: !data?.active }]]],
      ["View", () => [["Refresh", fill]]]],
    content: (c) => c.append(
      h("div", { class: "ext-banner" }, "Hercules extension: this task is not in the operations guides."),
      h("p", {}, "A shadow file is a checkpoint of a compressed DASD volume: once one is added, the volume (and any older shadow file) is only read, and every change goes to the newest shadow file. Back Out removes the newest shadow file and its changes; Commit merges it into the one below, and the last one into the volume."),
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["Device", "Type", "Volume", "Shadow files", "Status"].map((x) => h("th", {}, x)))), body)),
      state,
      h("div", { class: "buttons right" },
        h("button", { onclick: () => op("checkpoint") }, "Checkpoint"),
        h("button", { onclick: () => op("backout", (d) => `Back out shadow file ${d.shadows.length} of device ${d.devnum}? Every change made to the volume since that checkpoint is lost.`) }, "Back Out"),
        h("button", { onclick: () => op("commit", (d) => `Commit shadow file ${d.shadows.length} of device ${d.devnum}: merge it into ${d.shadows.length > 1 ? "shadow file " + (d.shadows.length - 1) : "the volume"}?`) }, "Commit"),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  fill();
  return win;
}

// Customize Activity Profiles: the CPC's system activity profiles (SE
// Operations Guide, Monitor).  Viewing is open to every user who can run
// System Activity; changing them takes Customize Activation Profiles.
async function activityProfiles(cpc, changed) {
  const T = `Customize Activity Profiles - ${cpc.name}`;
  const base = `/api/cpcs/${encodeURIComponent(cpc.id)}/activity_profiles`;
  let info;
  try { info = await api("GET", base); } catch (e) { return showError(e.message, T); }
  const edit = can("customize_profiles");
  const list = h("select", { size: 8, style: { width: "170px" }, onchange: () => show(list.value) });
  const name = h("input", { maxlength: 16, style: { width: "150px" } });
  const desc = h("input", { maxlength: 50, style: { width: "240px" } });
  const cps = h("input", { type: "checkbox" });
  const pth = h("input", { type: "number", min: 0, max: 100, style: { width: "70px" } });
  const cth = h("input", { type: "number", min: 0, style: { width: "90px" } });
  const parts = h("div", { class: "listbox sunken checks", style: { height: "110px", width: "200px" } });
  const chps = h("div", { class: "listbox sunken checks", style: { height: "110px", width: "200px" } });
  const checks = (box, all, sel, label) => box.replaceChildren(...all.map((x) => h("label", { style: { display: "block" } }, h("input", { type: "checkbox", value: x, checked: sel.includes(x), disabled: !edit }), " " + label(x))));
  const picked = (box) => [...box.querySelectorAll("input:checked")].map((x) => x.value);
  function fillList(cur) {
    list.replaceChildren(...Object.keys(info.profiles).sort().map((n) => h("option", { value: n, selected: n === cur }, n + (n === info.assigned ? " (assigned)" : ""))));
    show(list.value || "DEFAULT");
  }
  function show(n) {
    const p = info.profiles[n] || info.profiles.DEFAULT;
    name.value = n; desc.value = p.description || ""; cps.checked = p.cps; pth.value = p.proc_threshold; cth.value = p.chan_threshold;
    const allParts = [...new Set([...info.partitions, ...p.partitions])].sort(), allCh = [...new Set([...info.chpids, ...p.chpids])].sort();
    checks(parts, allParts, p.partitions, (x) => x);
    checks(chps, allCh, p.chpids, (x) => "CHPID " + x);
  }
  async function run(method, path, body, done) {
    try { info = await api(method, base + path, body); fillList(done); changed?.(); } catch (e) { showError(e.message, T); }
  }
  const save = () => run("PUT", "/" + encodeURIComponent(name.value.trim().toUpperCase()), {
    description: desc.value, cps: cps.checked, proc_threshold: Number(pth.value) || 0, chan_threshold: Number(cth.value) || 0,
    partitions: picked(parts), chpids: picked(chps) }, name.value.trim().toUpperCase());
  const del = async () => {
    const n = list.value;
    if ((await messageBox(T, `Delete system activity profile ${n}?`, [["Delete", true], ["Cancel", false]])) === true) run("DELETE", "/" + encodeURIComponent(n), undefined, "DEFAULT");
  };
  const win = WM.create({
    title: T, width: 620, height: 470, icon: ICONS.activityProfiles,
    content: (c) => {
      for (const el of [name, desc, cps, pth, cth]) el.disabled = !edit;
      c.append(
        h("p", {}, "A system activity profile chooses what System Activity shows: the partitions (none checked: all), whether their logical processors are listed, the channel paths (none checked: all), and the thresholds above which activity is shown as high usage (0: none). The assigned profile is the one System Activity opens with."),
        h("div", { style: { display: "flex", gap: "10px", flex: 1, minHeight: 0 } },
          h("div", {}, h("div", {}, "Profiles"), list),
          h("div", { class: "form", style: { flex: 1 } },
            ...field("Profile name", name), ...field("Description", desc),
            ...field("Logical processors", h("label", {}, cps, " List each partition's processors")),
            ...field("Processor threshold (%)", pth), ...field("Channel threshold (SIO/s)", cth),
            h("div", { style: { display: "flex", gap: "10px", gridColumn: "1 / -1" } },
              h("div", {}, h("div", {}, "Partitions"), parts), h("div", {}, h("div", {}, "Channel paths"), chps)))),
        h("div", { class: "buttons right" }, ...[
          edit && h("button", { class: "default", onclick: save }, "Save"),
          edit && h("button", { onclick: () => run("POST", "/assign", { name: list.value }, list.value) }, "Assign"),
          edit && h("button", { onclick: del }, "Delete"),
          h("button", { onclick: () => win.close() }, "Close")].filter(Boolean)));
    },
  });
  fillList(info.assigned);
  return win;
}

// The System Activity task: the CPCs of the selection (or all), as the guides
// describe: one object, the summary and the details; several, the summary.
function openActivity(sel) {
  const ids = new Set();
  const list = [];
  for (const o of sel.length ? sel : allObjects().filter((x) => x.kind === "cpc")) if (o.cpc && !ids.has(o.cpc.id)) { ids.add(o.cpc.id); list.push(o.cpc); }
  if (!list.length) return showError("There is no CPC to monitor.", "System Activity");
  systemActivity(list);
}

// ------------------------------------- System I/O Configuration Analyzer
// HMC Operations Guide: the CPC's I/O configuration in several views, with
// File (Save Data, Refresh, Exit), View, Filter and Sort menus.  The SE
// numbers each channel path's PCHID from the partition number and CHPID,
// since Hercules has no physical channels.  The Link Load and Node ID views
// have no data: Hercules channels are not connected through FICON switches.
const SIOC_VIEWS = {
  pchid_cu: { name: "PCHID Control Unit", cols: [["pchid", "PCHID"], ["css_chpid", "CSS.CHPID"], ["chpid_type", "CHPID type"], ["partition", "Partition"], ["cu", "Control unit"], ["cu_type", "CU type"], ["devices", "Devices"], ["count", "Count"], ["status", "Status"]] },
  pchid_part: { name: "PCHID Partition", cols: [["pchid", "PCHID"], ["css_chpid", "CSS.CHPID"], ["chpid_type", "CHPID type"], ["partition", "Partition"], ["lparnum", "Partition number"], ["cus", "Control units"], ["count", "Devices"], ["status", "Status"]] },
  cu: { name: "Control Unit", cols: [["cu", "Control unit"], ["cu_type", "CU type"], ["devtypes", "Device types"], ["devices", "Devices"], ["count", "Count"], ["partition", "Partition"], ["css_chpid", "CSS.CHPID"], ["pchid", "PCHID"]] },
  link: { name: "Link Load", cols: [], none: "There is no link load data: the CPC's channels are not connected through FICON switches." },
  node: { name: "Node ID", cols: [], none: "There is no node ID data: Hercules devices report no node descriptors." },
};

function siocAnalyzer(cpc) {
  let data = [], view = "pchid_cu", filter = null, sort = null;
  const table = h("div", { class: "listbox sunken", style: { flex: 1 } });
  const status = h("div", { class: "hint" });
  const rowsFor = () => {
    let rows = data;
    if (view === "pchid_part") {
      const m = new Map();
      for (const r of data) {
        const k = r.pchid;
        if (!m.has(k)) m.set(k, { ...r, cus: [], count: 0 });
        const x = m.get(k); x.cus.push(r.cu); x.count += r.count;
      }
      rows = [...m.values()].map((x) => ({ ...x, cus: x.cus.join(", ") }));
    }
    if (filter) rows = rows.filter((r) => String(r[filter.key]) === filter.value);
    if (sort) {
      const { key, dir } = sort;
      rows = [...rows].sort((a, b) => (typeof a[key] === "number" ? a[key] - b[key] : String(a[key]).localeCompare(String(b[key]))) * dir);
    }
    return rows;
  };
  function fill() {
    const v = SIOC_VIEWS[view];
    win.setTitle(`System Input/Output Configuration Analyzer - ${cpc.name} - ${v.name} View`);
    if (!v.cols.length) { table.replaceChildren(h("p", { class: "hint", style: { padding: "8px" } }, v.none)); status.textContent = ""; return; }
    const rows = rowsFor();
    table.replaceChildren(h("table", { class: "details" },
      h("thead", {}, h("tr", {}, v.cols.map(([k, t]) => h("th", { style: { cursor: "pointer" }, title: "Sort", onclick: () => { sort = { key: k, dir: sort && sort.key === k ? -sort.dir : 1 }; fill(); } },
        t + (sort && sort.key === k ? (sort.dir > 0 ? " ▲" : " ▼") : ""))))),
      h("tbody", {}, rows.map((r) => h("tr", {}, v.cols.map(([k]) => h("td", { class: typeof r[k] === "number" ? "num" : "" }, Array.isArray(r[k]) ? r[k].join(", ") : r[k])))))));
    status.textContent = `${rows.length} row(s)` + (filter ? `; filter: ${filter.label} ${filter.value}` : "") +
      (isFerrite(cpc) ? ". A System/370 has no PCHIDs: the channel path is shown for them."
        : ". PCHIDs are numbered by the Support Element from the partition number and CHPID; Hercules has no physical channels.");
  }
  async function refresh() {
    try { data = (await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/sioc`)).rows; }
    catch (e) { return showError(e.message, "System Input/Output Configuration Analyzer"); }
    fill();
  }
  function save() {
    const v = SIOC_VIEWS[view];
    if (!v.cols.length) return showError("This view has no data to save.", "Save Data");
    const q = (x) => `"${String(Array.isArray(x) ? x.join(" ") : x).replace(/"/g, '""')}"`;
    const csv = [v.cols.map(([, t]) => q(t)).join(","), ...rowsFor().map((r) => v.cols.map(([k]) => q(r[k])).join(","))].join("\r\n") + "\r\n";
    const a = h("a", { href: URL.createObjectURL(new Blob([csv], { type: "text/csv" })), download: `sioc-${cpc.name}-${view}.csv` });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }
  async function pickFilter(key, label) {
    const prev = filter;
    filter = null;
    const vals = [...new Set(rowsFor().map((r) => String(r[key])))].sort();
    filter = prev;
    const sel = h("select", { size: 8, style: { width: "100%" } }, vals.map((x, i) => h("option", { selected: i === 0 }, x)));
    const w = WM.create({
      title: `Filter by ${label}`, width: 320, height: 300, noMin: true,
      content: (c) => c.append(sel, h("div", { style: { flex: 1 } }), h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => { if (sel.value) filter = { key, label, value: sel.value }; w.close(); fill(); } }, "OK"),
        h("button", { onclick: () => { w.close(); fill(); } }, "Cancel"))),
    });
  }
  const sortMenu = () => SIOC_VIEWS[view].cols.flatMap(([k, t]) => [[`${t}, ascending`, () => { sort = { key: k, dir: 1 }; fill(); }, { checked: sort?.key === k && sort.dir > 0 }],
    [`${t}, descending`, () => { sort = { key: k, dir: -1 }; fill(); }, { checked: sort?.key === k && sort.dir < 0 }]]);
  const win = WM.create({
    title: "System Input/Output Configuration Analyzer", width: 860, height: 520, icon: ICONS.sioc,
    menu: [
      ["File", [["Save Data...", save], ["Refresh", refresh], null, ["Exit", () => win.close()]]],
      ["View", () => Object.entries(SIOC_VIEWS).map(([k, v]) => [v.name, () => { view = k; sort = null; fill(); }, { checked: view === k }])],
      ["Filter", () => [["PCHID...", () => pickFilter("pchid", "PCHID")], ["CSS.CHPID...", () => pickFilter("css_chpid", "CSS.CHPID")],
        ["Partition...", () => pickFilter("partition", "Partition")], ["Control Unit...", () => pickFilter("cu", "Control unit")],
        null, ["Show All", () => { filter = null; fill(); }, { checked: !filter }]]],
      ["Sort", sortMenu],
    ],
    content: (c) => c.append(table, status),
  });
  refresh();
}

// ----------------------------------------------------- activation profiles

function openProfiles(sel) {
  for (const o of sel.filter((x) => x.kind === "cpc")) profileList(o.cpc);
  const images = expandImages(sel.filter((x) => x.kind !== "cpc"));
  // a Ferrite CPC has no image profiles: its image's are the CPC's
  for (const cpc of new Set(images.map((o) => o.cpc).filter(isFerrite))) if (!sel.some((x) => x.kind === "cpc" && x.cpc === cpc)) profileList(cpc);
  for (const o of images.filter((x) => !isFerrite(x.cpc))) profileWindow(o.cpc, o.image.name, false);
}

// ------------------------------------------------------------ reset profiles
// SE Operations Guide, appendix A: a reset profile activates the CPC and
// its images.  Its Partitions page gives each partition an order number;
// a partition without one is not activated.  The CPC is activated with the
// reset profile assigned to it as its activation profile.

const profPath = (cpc, rest = "") => `/api/cpcs/${encodeURIComponent(cpc.id)}/profiles${rest}`;

async function profileList(cpc) {
  const T = "Customize Activation Profiles";
  let data;
  const list = h("div", { class: "listbox sunken", style: { flex: 1 } });
  let chosen = null;
  async function fill() {
    try { data = await api("GET", profPath(cpc)); } catch (e) { showError(e.message, T); return false; }
    const rows = [...data.reset.map((p) => ({ name: p.name, type: "Reset", desc: p.description })),
      ...(data.load || []).map((p) => ({ name: p.name, type: "Load", desc: p.description })),
      ...data.images.map((p) => ({ name: p.name, type: "Image", desc: p.description }))];
    // a Ferrite CPC's reset and load profiles can have the same name
    const at = (r) => r.type + "/" + r.name;
    if (!chosen || !rows.some((r) => at(r) === chosen)) chosen = "Reset/" + data.assigned;
    list.replaceChildren(h("table", { class: "details" },
      h("thead", {}, h("tr", {}, h("th", {}, "Profile name"), h("th", {}, "Type"), h("th", {}, "Description"))),
      h("tbody", {}, rows.map((r) => {
        const assigned = r.type === "Reset" && r.name === data.assigned;
        const tr = h("tr", { class: at(r) === chosen ? "sel" : "", style: { fontWeight: assigned ? "bold" : "" },
          onclick: () => { chosen = at(r); list.querySelectorAll("tr.sel").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel"); },
          ondblclick: customize },
          h("td", {}, r.name + (assigned ? " (assigned)" : "")), h("td", {}, r.type), h("td", {}, r.desc));
        return tr;
      }))));
    return true;
  }
  if (!(await fill())) return;
  const edit = can("new_profile");
  const win = WM.create({
    title: `${T} List - ${cpc.name}`, width: 600, height: 400, icon: ICONS.profile,
    content: (c) => c.append(
      h("p", {}, "Select a profile, then Customize (or View). The assigned profile, in bold, is the CPC's activation profile."),
      list,
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: customize }, edit ? "Customize profile" : "View profile"),
        edit ? h("button", { onclick: assign }, "Assign profile") : null,
        edit ? h("button", { onclick: del }, "Delete") : null,
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  const kind = () => chosen.split("/")[0].toLowerCase();
  const name = () => chosen.slice(chosen.indexOf("/") + 1);
  function customize() {
    if (!chosen) return;
    if (kind() === "image") profileWindow(cpc, name(), false);
    else if (isFerrite(cpc)) ferriteProfileWindow(cpc, data, kind(), name(), fill);
    else resetProfileWindow(cpc, data, name(), fill);
  }
  async function assign() {
    if (kind() !== "reset") return showError("Only a reset profile can be assigned to the CPC as its activation profile.", T);
    try { await api("POST", profPath(cpc, "/assign"), { name: name() }); await fill(); refreshCpcs(); }
    catch (e) { showError(e.message, T); }
  }
  async function del() {
    if (kind() === "image") return showError("Delete an image profile from its own window (Customize profile, then Delete).", T);
    if (!(await messageBox(T, `Delete the ${kind()} profile ${name()}?`, [["Yes", true], ["No", false]]))) return;
    try { await api("DELETE", profPath(cpc, `/${kind()}/` + encodeURIComponent(name()))); chosen = null; await fill(); }
    catch (e) { showError(e.message, T); }
  }
}

// A reset or load profile of a Ferrite CPC (profiles/<kind>/<name>.toml of
// its directory).  Saving under another name makes a new profile.
function ferriteProfileWindow(cpc, data, kind, name, onSaved) {
  const T = kind === "reset" ? "Customize Reset Profile" : "Customize Load Profile";
  const edit = can("new_profile");
  const p = data[kind].find((x) => x.name === name);
  const input = (value, width) => h("input", { type: "text", value: value || "", style: { width }, disabled: !edit });
  const check = (on) => h("input", { type: "checkbox", checked: !!on, disabled: !edit });
  const nameIn = input(name, "14em"), desc = input(p.description, "100%");
  let rows, value;
  if (kind === "reset") {
    const iocds = h("select", { disabled: !edit }, data.slots.map((s) => h("option", { value: s.slot, selected: s.slot === p.iocds }, `${s.slot}  ${s.name || "(blank)"}`)));
    const names = [...new Set([...data.load.map((x) => x.name), ...(p.load ? [p.load] : [])])];
    const load = h("select", { disabled: !edit }, h("option", { value: "" }, "None: the CPC is not loaded"),
      names.map((n) => h("option", { value: n, selected: n === p.load }, n)));
    rows = [...field("Input/Output Configuration Data Set", iocds),
      ...field("Load during activation", load, "the load profile that Activate loads with; a power-on reset alone does not load")];
    value = () => ({ iocds: iocds.value, load: load.value });
  } else {
    const address = input(p.address, "6em"), script = input(p.script, "100%");
    const clear = check(p.clear), stop = check(p.stop);
    rows = [...field("Load address", address, p.ldipl ? `blank: the control file ${p.ldipl}` : "a device number, e.g. 6A1"),
      h("div", {}), h("label", {}, clear, "Clear storage before the load"),
      h("div", {}), h("label", {}, stop, "Stop the CPU after the load"),
      ...field("Script", script, "a file in the CPC's directory that answers the questions of the load")];
    value = () => ({ address: address.value, ldipl: p.ldipl, clear: clear.checked, stop: stop.checked, script: script.value });
  }
  const win = WM.create({
    title: `${T} - ${cpc.name}.${name}`, width: 600, height: 360, icon: ICONS.profile,
    content: (c) => c.append(h("div", { class: "form" }, ...field("Profile name", nameIn, "enter a new name to save a copy"), ...field("Description", desc), ...rows),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" }, edit ? h("button", { class: "default", onclick: save }, "Save") : null,
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function save() {
    const n = nameIn.value.trim();
    if (!n) return showError("Enter a profile name.", T);
    if (n !== name && data[kind].some((x) => x.name === n) && !(await messageBox(T, `Replace the ${kind} profile ${n}?`, [["Yes", true], ["No", false]]))) return;
    try {
      await api("PUT", profPath(cpc, `/${kind}/` + encodeURIComponent(n)), { description: desc.value, ...value() });
      win.close(); onSaved?.(); refreshCpcs();
    } catch (e) { showError(e.message, T); }
  }
}

function resetProfileWindow(cpc, data, name, onSaved) {
  const T = "Customize Reset Profile";
  const edit = can("new_profile");
  const nameIn = h("input", { type: "text", value: name, maxlength: 8, style: { width: "9em" }, disabled: !edit });
  const tmpl = h("select", { disabled: !edit }, data.reset.map((p) => h("option", { selected: p.name === name }, p.name)));
  const desc = h("input", { type: "text", maxlength: 64, style: { width: "100%" }, disabled: !edit });
  const delay = h("input", { type: "number", min: 0, max: 100, style: { width: "5em" }, disabled: !edit });
  const unit = h("select", { disabled: !edit }, h("option", { value: "s" }, "seconds"), h("option", { value: "m" }, "minutes"));
  const orders = new Map(data.images.map((i) => [i.name, h("input", { type: "number", min: 1, max: 99, style: { width: "4em" }, disabled: !edit })]));
  const shared = sharedIoPage(data, edit);
  // Input/Output Configuration Data Set: an IOCDS (IOCP Mode), the active
  // one, or HERC-SE's own way, each image profile's I/O page
  const iocds = h("select", { disabled: !edit }, h("option", { value: "" }, "None: each image profile's I/O page"),
    ...["A0", "A1", "A2", "A3"].map((x) => h("option", { value: x }, x)), h("option", { value: "ACTIVE" }, "The active IOCDS"));
  const iocdsInfo = h("span", { class: "hint" });
  api("GET", iocdsPath(cpc)).then((r) => {
    for (const o of iocds.options) {
      const sl = r.slots.find((x) => x.slot === o.value);
      if (sl) o.textContent = `${sl.slot}  ${sl.name || "(blank)"}  ${sl.status}${sl.partitions.length ? "  Partitions: " + sl.partitions.join(", ") : ""}`;
      if (o.value === "ACTIVE") o.textContent = `The active IOCDS (currently ${r.active || "none"})`;
    }
  }).catch(() => {});
  iocds.onchange = () => { iocdsInfo.textContent = iocds.value ? "IOCP Mode: the IOCDS defines every partition's I/O at power-on reset; DASD that several partitions can use is shared automatically." : ""; };
  function load(pname) {
    const p = data.reset.find((x) => x.name === pname);
    desc.value = p.description;
    const d = p.load_delay || 0;
    if (d >= 60 && d % 60 === 0) { delay.value = d / 60; unit.value = "m"; } else { delay.value = d; unit.value = "s"; }
    for (const [n, inp] of orders) { const i = p.partitions.indexOf(n); inp.value = i >= 0 ? i + 1 : ""; }
    shared.load(p.shared_io);
    iocds.value = p.iocds || ""; iocds.onchange();
  }
  load(name);
  tmpl.onchange = () => { load(tmpl.value); nameIn.value = tmpl.value; };
  const nb = notebook([
    { title: "General", el: h("div", { class: "form" },
        ...field("Profile name", h("span", {}, nameIn, " ", tmpl), "enter a new name to save a copy; the list opens another profile as a template"),
        ...field("Description", desc),
        ...field("Mode", h("span", {}, "Logically partitioned")),
        ...field("Input/Output Configuration Data Set", iocds), h("div", {}), iocdsInfo,
        ...field("Load delay for power sequencing", h("span", {}, delay, " ", unit), "0 to 59 seconds or 1 to 100 minutes, before the partitions are loaded")) },
    { title: "Partitions", el: h("div", {},
        h("p", { class: "hint" }, "Partitions are activated in the order of their numbers. Delete a partition's number not to activate it with the CPC."),
        h("div", { class: "listbox sunken" }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, h("th", {}, "Partition"), h("th", {}, "Order"), h("th", {}, "Partition number"), h("th", {}, "Description"))),
          h("tbody", {}, data.images.map((i) => h("tr", {}, h("td", {}, i.name), h("td", {}, orders.get(i.name)), h("td", {}, i.lparnum), h("td", {}, i.description))))))) },
    { title: "Shared I/O", el: shared.el },
  ]);
  const win = WM.create({
    title: `${T} - ${cpc.name}.${name}`, width: 680, height: 560, icon: ICONS.profile,
    content: (c) => c.append(nb.el, h("div", { class: "buttons right" },
      edit ? h("button", { class: "default", onclick: () => save(false) }, "Save") : null,
      edit ? h("button", { onclick: () => save(true) }, "Assign profile") : null,
      h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function save(andAssign) {
    const pname = nameIn.value.trim().toUpperCase();
    if (!/^[A-Z0-9][A-Z0-9_]{0,7}$/.test(pname)) return showError("A profile name is 1-8 letters or digits.", T);
    const nums = [];
    for (const [n, inp] of orders) {
      const v = inp.value.trim();
      if (!v) continue;
      if (!/^\d+$/.test(v) || +v < 1) return showError(`The order of partition ${n} must be a number from 1.`, T);
      nums.push([+v, n]);
    }
    nums.sort((a, b) => a[0] - b[0] || a[1].localeCompare(b[1]));
    let d = +delay.value || 0;
    if (unit.value === "m") { if (d > 100) return showError("The load delay is at most 100 minutes.", T); d *= 60; }
    else if (d > 59) return showError("Enter 0 to 59 seconds, or select minutes.", T);
    const exists = data.reset.some((p) => p.name === pname);
    if (exists && pname !== name && !(await messageBox(T, `Replace the reset profile ${pname}?`, [["Yes", true], ["No", false]]))) return;
    try {
      await api("PUT", profPath(cpc, "/reset/" + encodeURIComponent(pname)), { description: desc.value, partitions: nums.map((x) => x[1]), load_delay: d, shared_io: shared.value(), iocds: iocds.value || null });
      if (andAssign) await api("POST", profPath(cpc, "/assign"), { name: pname });
      win.close();
      messageBox(T, `Reset profile ${pname} was saved${andAssign ? " and assigned to the CPC as its activation profile" : ""}.`);
      onSaved?.();
      refreshCpcs();
    } catch (e) { showError(e.message, T); }
  }
}

// The reset profile's Shared I/O page: DASD that more than one partition can
// use, each with its candidate list (like a device in the IOCDS that more
// than one partition can access).  A device controller (a Hercules shared
// device server) owns the image files; the partitions reach them through it.
const SHARED_DASD = ["3390", "3380", "3375", "3350", "3340", "3330", "9345", "2314", "2311", "2305", "3370", "3310", "9336", "9335", "9332", "9313", "0671"];
function sharedIoPage(data, edit) {
  let devs = [], chosen = -1;
  const port = h("input", { type: "number", min: 1024, max: 65535, style: { width: "6em" }, disabled: !edit });
  const body = h("tbody");
  const devnum = h("input", { type: "text", maxlength: 4, style: { width: "5em" }, disabled: !edit });
  const type = h("select", { disabled: !edit }, SHARED_DASD.map((t) => h("option", {}, t)));
  const file = h("input", { type: "text", style: { width: "100%" }, placeholder: "/path/to/image.cckd", disabled: !edit });
  const opts = h("input", { type: "text", style: { width: "100%" }, placeholder: "e.g. ro, sf=..., cu=3990", disabled: !edit });
  const all = h("input", { type: "checkbox", checked: true, disabled: !edit });
  const cands = new Map(data.images.map((i) => [i.name, h("input", { type: "checkbox", disabled: !edit })]));
  const syncAll = () => cands.forEach((cb) => { cb.disabled = !edit || all.checked; });
  all.onchange = syncAll;
  function show() {
    body.replaceChildren(...devs.map((d, k) => {
      const [n, t, f, ...o] = d.statement.split(/\s+/);
      return h("tr", { class: k === chosen ? "sel" : "", onclick: () => pick(k) }, h("td", {}, n), h("td", {}, t), h("td", { title: f }, f.split("/").pop()),
        h("td", {}, o.join(" ")), h("td", {}, d.partitions === null ? "All partitions" : d.partitions.join(", ")));
    }));
  }
  function pick(k) {
    chosen = k;
    const d = devs[k];
    const [n, t, f, ...o] = d.statement.split(/\s+/);
    devnum.value = n; type.value = t; file.value = f; opts.value = o.join(" ");
    all.checked = d.partitions === null;
    cands.forEach((cb, name) => { cb.checked = d.partitions !== null && d.partitions.includes(name); });
    syncAll(); show();
  }
  function entry() {
    const n = devnum.value.trim().toUpperCase();
    if (!/^[0-9A-F]{1,4}$/.test(n)) { showError("Enter a device number of 1-4 hexadecimal digits.", "Shared I/O"); return null; }
    if (!file.value.trim().startsWith("/")) { showError("Enter the image file's full path.", "Shared I/O"); return null; }
    const parts = all.checked ? null : [...cands].filter(([, cb]) => cb.checked).map(([name]) => name);
    if (parts && !parts.length) { showError("Select the partitions that may use the device, or All partitions.", "Shared I/O"); return null; }
    return { statement: [n.padStart(4, "0"), type.value, file.value.trim(), ...opts.value.trim().split(/\s+/).filter(Boolean)].join(" "), partitions: parts };
  }
  const add = () => { const e = entry(); if (!e) return; devs.push(e); chosen = devs.length - 1; show(); };
  const change = () => { if (chosen < 0) return; const e = entry(); if (!e) return; devs[chosen] = e; show(); };
  const remove = () => { if (chosen < 0) return; devs.splice(chosen, 1); chosen = -1; show(); };
  const el = h("div", { class: "nd-page" },
    h("p", { class: "hint", style: { margin: "0 0 6px" } }, "DASD that more than one partition can use. A device controller owns the image files; each partition in a device's candidate list reaches it through the controller, which serializes RESERVE and RELEASE. Changes take effect at the next power-on reset with this profile."),
    h("div", { class: "form" }, ...field("Shared device server port", port, "on 127.0.0.1")),
    h("div", { class: "listbox sunken", style: { height: "120px", margin: "6px 0" } }, h("table", { class: "details" },
      h("thead", {}, h("tr", {}, ...["Device", "Type", "Image file", "Options", "Candidate partitions"].map((x) => h("th", {}, x)))), body)),
    h("fieldset", {}, h("legend", {}, "Shared device"),
      h("div", { class: "form" },
        ...field("Device number", h("span", {}, devnum, "  Type ", type)),
        ...field("Image file", file),
        ...field("Options", opts, "passed to the controller; cu= is repeated for the partitions"),
        ...field("Candidate list", h("div", {}, h("label", {}, all, " All partitions"), " ",
          ...[...cands].map(([name, cb]) => h("label", { style: { marginLeft: "10px" } }, cb, " " + name))))),
      edit ? h("div", { class: "buttons" }, h("button", { onclick: add }, "Add"), h("button", { onclick: change }, "Change"), h("button", { onclick: remove }, "Remove")) : null));
  return {
    el,
    load(cfg) {
      devs = (cfg?.devices || []).map((d) => ({ statement: d.statement, partitions: d.partitions ?? null }));
      port.value = cfg?.port || 3990; chosen = -1; show();
    },
    value: () => (devs.length ? { port: +port.value || 3990, devices: devs } : null),
  };
}

// Shared I/O (SE, CPC Configuration): the device controller of the CPC's
// shared DASD, as the reset profile it was last reset with defines them.
async function sharedIoWindow(sel) {
  for (const cpc of uniqueCpcs(sel)) {
    const T = `Shared I/O - ${cpc.name}`;
    const path = `/api/cpcs/${encodeURIComponent(cpc.id)}/shared-io`;
    const info = h("div"), body = h("tbody"), log = h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", margin: 0, userSelect: "text", whiteSpace: "pre-wrap", flex: 1, overflow: "auto" } });
    const startB = h("button", { onclick: () => act("start") }, "Start"), stopB = h("button", { onclick: () => act("stop") }, "Stop");
    const show = (r) => {
      info.replaceChildren(...[kv([["Device controller", r.running ? "Operating" : "Not operating"],
        ["Reset profile", r.profile || "-"], ["Shared device server", r.port ? `127.0.0.1 port ${r.port}` : "-"],
        ["Started", r.started ? fmtTime(r.started) : "-"]]),
        r.exposed.length ? h("p", { class: "error" }, `The server listens on ${r.exposed.join(", ")}: any host that reaches this one can use the shared DASD. Build Hercules with build-hercules.sh, which patches it to listen on 127.0.0.1 only.`) : null,
        r.pending ? h("p", { class: "hint" }, "The reset profile's Shared I/O page was changed: the change takes effect at the next power-on reset.") : null,
        !r.devices.length ? h("p", { class: "hint" }, "The reset profile the CPC was last reset with has no shared devices (its Shared I/O page, in Customize Activation Profiles).") : null].filter(Boolean));
      body.replaceChildren(...r.devices.map((d) => h("tr", {}, h("td", {}, d.devnum), h("td", {}, d.type), h("td", { title: d.file }, d.file.split("/").pop()), h("td", {}, d.options),
        h("td", {}, d.partitions === null ? "All partitions" : d.partitions.join(", ")), h("td", {}, d.using.join(", ") || "-"))));
      log.textContent = r.log.join("\n") || "(no messages)";
      startB.disabled = r.running || !r.devices.length || !can("shared_io"); stopB.disabled = !r.running;
    };
    const hmcBody = h("tbody");
    const fill = async () => {
      try { show(await api("GET", path)); } catch (e) { return showError(e.message, T); }
      try {
        const hs = await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/hmc-shared`);
        const rows = hs.flatMap((x) => x.devices.map((d) => h("tr", {}, h("td", {}, x.name), h("td", {}, d.devnum), h("td", {}, d.type), h("td", {}, d.options),
          h("td", {}, d.partitions === null ? "All partitions" : d.partitions.join(", ")), h("td", {}, x.running ? "Running" : "Not running"), h("td", { class: "num" }, String(x.connections)))));
        hmcBody.replaceChildren(...(rows.length ? rows : [h("tr", {}, h("td", { colspan: 7 }, "No HMC gives this CPC shared DASD."))]));
      } catch (e) { hmcBody.replaceChildren(h("tr", {}, h("td", { colspan: 7 }, e.message))); }
    };
    async function act(what) {
      try { show(await api("POST", `${path}/${what}`)); } catch (e) { showError(e.message, T); }
    }
    const nb = notebook([
      { title: "Device Controller", tab: "Controller", el: h("div", { class: "nd-page" }, info,
        h("div", { class: "listbox sunken", style: { flex: 1, marginTop: "6px" } }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, ...["Device", "Type", "Image file", "Options", "Candidate partitions", "Active partitions"].map((x) => h("th", {}, x)))), body))) },
      { title: "Controller Messages", tab: "Messages", el: h("div", { class: "nd-page" }, log) },
      { title: "Shared DASD Servers of HMCs (Hercules extension)", tab: "HMC", el: h("div", { class: "nd-page" },
        h("p", { class: "hint" }, "Volumes an HMC's Shared DASD Server gives this CPC's partitions, shared with other CPCs. A partition gets them when it is activated while the server is running; the HMC reaches them through this SE (API token)."),
        h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, ...["HMC", "Device", "Type", "Options", "Candidate partitions", "Server", "Connections"].map((x) => h("th", {}, x)))), hmcBody))) },
    ]);
    const win = WM.create({
      title: T, width: 720, height: 460, icon: ICONS.sharedIo,
      content: (c) => c.append(nb.el, h("div", { class: "buttons right" }, startB, stopB, h("button", { onclick: fill }, "Refresh"),
        h("button", { class: "default", onclick: () => win.close() }, "OK"))),
    });
    fill();
  }
}

// Storage Systems (SE, CPC Configuration; Hercules extension): the storage
// systems (DS8884, ESS 2105, RAMAC 2) the CPC is attached to (see
// hmcse/storage/attach.py).
async function storageSystemsWindow(sel) {
  for (const cpc of uniqueCpcs(sel)) {
    const T = `Storage Systems - ${cpc.name}`;
    const path = `/api/cpcs/${encodeURIComponent(cpc.id)}/storage-systems`;
    let list = [], chosen = null;
    const sysBody = h("tbody"), volBody = h("tbody"), volTitle = h("span");
    const addB = h("button", { onclick: () => edit(null) }, "Add..."), chgB = h("button", { onclick: () => edit(chosen) }, "Change...");
    const rmB = h("button", { onclick: remove }, "Remove");
    const st = (x) => (x.connected ? "Communicating" : "No communication" + (x.error ? `: ${x.error}` : ""));
    const show = () => {
      sysBody.replaceChildren(...(list.length ? list.map((x) => {
        const tr = h("tr", { class: chosen && chosen.name === x.name ? "selected" : "", onclick: () => { chosen = x; show(); } },
          h("td", {}, x.name), h("td", {}, x.image_id || "-"), h("td", {}, x.label ? `${x.label}${x.cu_types.length ? ` (UNIT=${x.cu_types.join("/")})` : ""}` : "-"), h("td", {}, x.url), h("td", {}, x.chpids.length ? x.chpids.join(", ") : "Any"),
          h("td", {}, x.host ? `${x.host.name} (${x.host.profile})` : "-"), h("td", { class: "num" }, String(x.volumes.length)),
          h("td", { class: x.connected ? "" : "error" }, st(x)), h("td", { class: "num" }, String(x.tunnels)));
        return tr;
      }) : [h("tr", {}, h("td", { colspan: 9 }, "No storage system is defined for this CPC."))]));
      const x = chosen && list.find((y) => y.name === chosen.name);
      chosen = x || null;
      volTitle.textContent = x ? `Volumes of ${x.name} this CPC may use` : "Select a storage system to see its volumes";
      volBody.replaceChildren(...(x ? x.volumes.map((v) => h("tr", {}, h("td", {}, v.id), h("td", {}, `ds8k:${x.name}/${v.id}`), h("td", {}, v.devtype),
        h("td", {}, v.kind === "ckd" ? `${v.cyl} cyl` : `${v.blocks} blocks`), h("td", {}, v.volser || "-"), h("td", {}, v.name || "-"),
        h("td", {}, v.kind === "ckd" ? (x.lcus.find((l) => l.id === v.id.slice(0, 2))?.ss || "-") : "-"),
        h("td", {}, v.cu ? `cu=${v.cu}` : "-"), h("td", {}, v.online ? "Online" : "Offline"))) : []));
      chgB.disabled = rmB.disabled = !x || !can("storage_systems_change");
      addB.disabled = !can("storage_systems_change");
    };
    const fill = async () => {
      try { list = await api("GET", path); } catch (e) { return showError(e.message, T); }
      show();
    };
    async function edit(x) {
      const name = h("input", { type: "text", maxlength: 8, value: x ? x.name : "DS01", disabled: !!x });
      const url = h("input", { type: "text", value: x ? x.url : "http://", style: { width: "100%" } });
      const key = h("input", { type: "password", placeholder: x ? "(unchanged)" : "", style: { width: "100%" } });
      const chpids = h("input", { type: "text", value: x ? x.chpids.join(" ") : "", placeholder: "for example 40 41 (blank: any)" });
      // an https:// console's certificate: blank takes the one it shows (compare it with the one the console printed)
      const fp = h("input", { type: "text", value: "", placeholder: x && x.fingerprint ? `kept: ${x.fingerprint.slice(0, 23)}...` : "https:// only; blank: the console's own", style: { width: "100%", fontFamily: "monospace" } });
      const err = h("div", { class: "error" });
      const w = WM.create({
        title: x ? `Change Storage System ${x.name}` : "Add Storage System", width: 580, height: 370, icon: ICONS.storageSys,
        content: (c) => c.append(
          h("p", {}, "The storage console's address, and the attachment key of a host connection for this CPC (the storage system's Hosts page, mkhostconnect, or its console's host or channel attachment panel). The CHPIDs are the channels cabled to it: in IOCP Mode, DASD devices reached over them on its control units (2107 for a DS8884, 2105 for an ESS 2105, 3990 and 6310 for a RAMAC 2) are its volumes (CUADD + UNITADD)."),
          h("div", { class: "form" }, ...field("Name", name, "used in device files: ds8k:NAME/LLVV"), ...field("Storage console", url),
            ...field("Attachment key", key), ...field("CHPIDs", chpids), ...field("Certificate (SHA-256)", fp)),
          err, h("div", { style: { flex: 1 } }),
          h("div", { class: "buttons right" }, h("button", { class: "default", onclick: go }, x ? "Change" : "Add"), h("button", { onclick: () => w.close() }, "Cancel"))),
      });
      async function go() {
        err.textContent = "Contacting the storage system...";
        try {
          const r = await api("PUT", `${path}/${encodeURIComponent(name.value.trim().toUpperCase())}`, { url: url.value, key: key.value, chpids: chpids.value, fingerprint: fp.value });
          w.close();
          messageBox(T, `Storage system ${name.value.trim().toUpperCase()} (${r.image_id}) gives this CPC ${r.volumes} volume${r.volumes === 1 ? "" : "s"}. Partitions get them when they are activated.`
            + (r.fingerprint ? `\n\nIts certificate is pinned: SHA-256 ${r.fingerprint}. Compare it with the one the storage console printed when it started.` : ""));
          chosen = { name: name.value.trim().toUpperCase() };
          fill();
        } catch (e) { err.textContent = e.message; }
      }
    }
    async function remove() {
      if (!chosen || !(await messageBox(T, `Remove storage system ${chosen.name}? Active partitions keep its devices until they are deactivated; partitions activated afterwards do not get them.`, [["Yes", true], ["No", false]]))) return;
      try { await api("DELETE", `${path}/${encodeURIComponent(chosen.name)}`); chosen = null; fill(); } catch (e) { showError(e.message, T); }
    }
    const win = WM.create({
      title: T, width: 1040, height: 520, icon: ICONS.storageSys,
      content: (c) => c.append(h("div", { class: "ext-banner" }, "Hercules extension: this task is not in the operations guides."),
        h("div", { class: "listbox sunken", style: { height: "130px", marginTop: "6px" } }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, ...["Name", "Storage image", "Model", "Storage console", "CHPIDs", "Host connection", "Volumes", "Status", "Connections"].map((t) => h("th", {}, t)))), sysBody)),
        h("p", { style: { margin: "8px 0 4px" } }, volTitle),
        h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, ...["Volume", "Device file", "Type", "Size", "Volume serial", "Name", "SSID", "Control unit", "State"].map((t) => h("th", {}, t)))), volBody)),
        h("div", { class: "buttons right" }, addB, chgB, rmB, h("button", { onclick: fill }, "Refresh"), h("button", { class: "default", onclick: () => win.close() }, "OK"))),
    });
    const handler = (ev) => { if (ev.type === "storage_systems") fill(); };
    S.listeners.add(handler);
    win.opts.onClose = () => S.listeners.delete(handler);
    fill();
  }
}

// Tape Libraries (SE, CPC Configuration; Hercules extension): TS7700-style
// virtual tape libraries the CPC is attached to (see hmcse/tape/attach.py).
// Partitions get a library's virtual drives from IOCP (CNTLUNIT UNIT=3490,
// CUADD on the library's CHPIDs) or profile lines (0580 3490 tl:TL01/VTD000).
// HMC console action (Hercules extension): the storage systems and tape
// libraries of all CPCs, one row per subsystem, with the CPCs attached to it.
async function ioSubsystems() {
  const T = "I/O Subsystems";
  const stBody = h("tbody"), tlBody = h("tbody"), notes = h("div", { class: "hint" });
  const status = (a) => (a.connected ? "Communicating" : `Not communicating${a.error ? `: ${a.error}` : ""}`);
  const cpcs = (rows) => rows.map((a) => `${a.name} on ${a.cpc}`).join(", ");
  const fill = async () => {
    let r;
    try { r = await api("GET", "/api/io-overview"); } catch (e) { return showError(e.message, T); }
    stBody.replaceChildren(...(r.storage.length ? r.storage.map((x) => h("tr", {},
      h("td", {}, x.image_id || "-"), h("td", {}, x.label || "-"), h("td", {}, x.url), h("td", {}, cpcs(x.attached)),
      h("td", { class: "num" }, String(Math.max(0, ...x.attached.map((a) => a.volumes)))),
      h("td", {}, x.attached.every((a) => a.connected) ? "Communicating" : x.attached.filter((a) => !a.connected).map((a) => `${a.cpc}: ${status(a)}`).join("; "))))
      : [h("tr", {}, h("td", { colspan: 6 }, "No CPC has a storage system."))]));
    tlBody.replaceChildren(...(r.tape.length ? r.tape.map((x) => h("tr", {},
      h("td", {}, x.library || "-"), h("td", {}, x.library_id || "-"), h("td", {}, x.url), h("td", {}, cpcs(x.attached)),
      h("td", { class: "num" }, x.scratch == null ? "-" : String(x.scratch)), h("td", { class: "num" }, String(x.attached.reduce((n, a) => n + a.mounted, 0))),
      h("td", {}, x.attached.every((a) => a.connected) ? "Communicating" : x.attached.filter((a) => !a.connected).map((a) => `${a.cpc}: ${status(a)}`).join("; "))))
      : [h("tr", {}, h("td", { colspan: 7 }, "No CPC has a tape library."))]));
    notes.textContent = r.notes.join(" \u2022 ");
  };
  const listener = (ev) => { if (["storage_systems", "tape_libraries", "inventory"].includes(ev.type)) fill(); };
  S.listeners.add(listener);
  const win = WM.create({
    title: T, width: 1000, height: 520, icon: ICONS.storageSys, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(h("div", { class: "ext-banner" }, "Hercules extension: this task is not in the operations guides."),
      h("p", { style: { margin: "6px 0 4px" } }, "Storage systems"),
      h("div", { class: "listbox sunken", style: { height: "150px" } }, h("table", { class: "details", id: "io-storage" },
        h("thead", {}, h("tr", {}, ...["Storage image", "Model", "Storage console", "Attached CPCs", "Volumes", "Status"].map((t) => h("th", {}, t)))), stBody)),
      h("p", { style: { margin: "8px 0 4px" } }, "Tape libraries"),
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details", id: "io-tape" },
        h("thead", {}, h("tr", {}, ...["Library", "Library ID", "Tape library console", "Attached CPCs", "Scratch volumes", "Mounted", "Status"].map((t) => h("th", {}, t)))), tlBody)),
      notes,
      h("div", { class: "buttons right" }, h("button", { onclick: fill }, "Refresh"), h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
  fill();
}

async function tapeLibrariesWindow(sel) {
  for (const cpc of uniqueCpcs(sel)) {
    const T = `Tape Libraries - ${cpc.name}`;
    const path = `/api/cpcs/${encodeURIComponent(cpc.id)}/tape-libraries`;
    let list = [], chosen = null, drive = null;
    const libBody = h("tbody"), drvBody = h("tbody"), drvTitle = h("span");
    const addB = h("button", { onclick: () => edit(null) }, "Add..."), chgB = h("button", { onclick: () => edit(chosen) }, "Change...");
    const rmB = h("button", { onclick: remove }, "Remove");
    const mountB = h("button", { onclick: mount }, "Mount Volume..."), unloadB = h("button", { onclick: unload }, "Unload");
    const autoB = h("button", { onclick: automount }, "Automatic Mounts...");
    const reqB = h("button", { onclick: libRequest }, "Library Request...");
    const impB = h("button", { onclick: importTape, title: "A tape file (AWS or HET) of the Media Library becomes a virtual volume" }, "Import...");
    const expB = h("button", { onclick: exportTape, title: "A copy of a virtual volume in the Media Library" }, "Export...");
    async function importTape() {
      if (!chosen) return showError("Select a tape library first.", T);
      let files = [];
      try { files = (await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/media`)).files.filter((f) => f.kind === "tape"); } catch (e) { return showError(e.message, T); }
      if (!files.length) return showError("The Media Library has no tape files (.aws, .het).", T);
      const file = h("select", {}, ...files.map((f) => h("option", { value: f.name }, `${f.name} (${(f.size / 1e6).toFixed(2)} MB)`)));
      const volser = h("input", { type: "text", maxlength: 6, placeholder: "blank: its VOL1 label's", style: { textTransform: "uppercase" } });
      const cat = h("input", { type: "text", maxlength: 4, value: "FF00", style: { width: "6em" } });
      const err = h("div", { class: "error" });
      const w = WM.create({
        title: `Import into ${chosen.name}`, width: 560, height: 300, icon: ICONS.tapeLib,
        content: (c) => c.append(h("p", {}, `A copy of a Media Library tape file becomes a virtual volume of ${chosen.name}. Its VOLSER is the one given, or its VOL1 label's. Category FF00 is insert; 000F private; a scratch category makes it scratch.`),
          h("div", { class: "form" }, ...field("Tape file", file), ...field("VOLSER", volser), ...field("Category", cat)), err, h("div", { style: { flex: 1 } }),
          h("div", { class: "buttons right" }, h("button", { class: "default", onclick: async () => {
            err.textContent = "Copying the file to the library...";
            try {
              const r = await api("POST", `${path}/${encodeURIComponent(chosen.name)}/import`, { file: file.value, volser: volser.value, category: cat.value });
              w.close();
              messageBox(T, `${file.value} is volume ${r.volser} (category ${r.category}) of tape library ${chosen.name}.`);
              fill();
            } catch (e) { err.textContent = e.message; }
          } }, "Import"), h("button", { onclick: () => w.close() }, "Cancel"))),
      });
    }
    async function exportTape() {
      if (!chosen) return showError("Select a tape library first.", T);
      const volser = h("input", { type: "text", maxlength: 6, style: { textTransform: "uppercase" } });
      const file = h("input", { type: "text", maxlength: 100, placeholder: "blank: VOLSER.het" });
      const err = h("div", { class: "error" });
      const w = WM.create({
        title: `Export from ${chosen.name}`, width: 560, height: 280, icon: ICONS.tapeLib,
        content: (c) => c.append(h("p", {}, `A copy of a virtual volume of ${chosen.name} as a new Media Library file (the volume stays in the library). A volume another CPC has mounted cannot be copied until it is given back.`),
          h("div", { class: "form" }, ...field("VOLSER", volser), ...field("File name", file)), err, h("div", { style: { flex: 1 } }),
          h("div", { class: "buttons right" }, h("button", { class: "default", onclick: async () => {
            err.textContent = "Copying the volume...";
            try {
              const r = await api("POST", `${path}/${encodeURIComponent(chosen.name)}/export`, { volser: volser.value.toUpperCase(), file: file.value });
              w.close();
              messageBox(T, `Volume ${volser.value.toUpperCase()} is in the Media Library as ${r.file} (${(r.size / 1e6).toFixed(2)} MB).`);
            } catch (e) { err.textContent = e.message; }
          } }, "Export"), h("button", { onclick: () => w.close() }, "Cancel"))),
      });
    }
    async function libRequest() {
      if (!chosen) return showError("Select a tape library first.", T);
      const kw = h("input", { type: "text", value: "STATUS", style: { width: "100%", textTransform: "uppercase" } });
      const out = h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", margin: 0, flex: 1, overflow: "auto", whiteSpace: "pre-wrap", userSelect: "text" } });
      const go = async () => {
        try {
          const r = await api("POST", `${path}/${encodeURIComponent(chosen.name)}/request`, { keywords: kw.value.split(",").map((k) => k.trim()).filter(Boolean) });
          out.textContent += `LI REQ,${chosen.library_id},${kw.value.toUpperCase()}\n` + r.lines.map((l, i) => (i ? "         " : "CBR1280I ") + l).join("\n") + "\n\n";
        } catch (e) { out.textContent += e.message + "\n\n"; }
        out.scrollTop = out.scrollHeight;
      };
      kw.addEventListener("keydown", (e) => { if (e.key === "Enter") go(); });
      WM.create({
        title: `Library Request - ${chosen.name}`, width: 760, height: 460, icon: ICONS.tapeLib,
        content: (c) => c.append(h("p", {}, `A LIBRARY REQUEST host console command for ${chosen.name} (library ID ${chosen.library_id}): keywords separated by commas, for example STATUS,GRID, LVOL,volser, CACHE, HELP. Partitions can also issue it on their console: LI REQ,${chosen.library_id},STATUS.`),
          h("div", { class: "form" }, ...field("Keywords", kw)), out,
          h("div", { class: "buttons right" }, h("button", { class: "default", onclick: go }, "Issue"))),
      });
      go();
    }
    async function automount() {
      let a;
      try { a = await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/tape-automount`); } catch (e) { return showError(e.message, T); }
      const on = h("input", { type: "checkbox", checked: a.enabled, disabled: !can("tape_libraries_change") });
      const cat = h("input", { type: "text", maxlength: 4, value: a.scratch, style: { width: "6em" }, disabled: !can("tape_libraries_change") });
      const err = h("div", { class: "error" });
      const w = WM.create({
        title: `Automatic Mounts - ${cpc.name}`, width: 560, height: 330, icon: ICONS.tapeLib,
        content: (c) => c.append(
          h("p", {}, "The SE answers the operating systems' mount requests for tape library drives: z/OS IEF233A, IEF233D, IEC501A and IEC501E (\"M devnum,volser\") on a console the SE receives (the integrated console, a 3215). A request for SCRTCH or PRIVAT gets a scratch volume of the category below. The result is a hardware message of the partition (SE0090I mounted, SE0091W not answered)."),
          h("div", {}, h("label", {}, on, "Answer mount requests automatically")),
          h("div", { class: "form" }, ...field("Scratch category", cat, "for SCRTCH and PRIVAT requests")),
          err, h("div", { style: { flex: 1 } }),
          h("div", { class: "buttons right" }, h("button", { class: "default", disabled: !can("tape_libraries_change"), onclick: async () => {
            try { await api("PUT", `/api/cpcs/${encodeURIComponent(cpc.id)}/tape-automount`, { enabled: on.checked, scratch: cat.value.trim() }); w.close(); fill(); }
            catch (e) { err.textContent = e.message; }
          } }, "OK"), h("button", { onclick: () => w.close() }, "Cancel"))),
      });
    }
    const st = (x) => (x.connected ? "Communicating" : "No communication" + (x.error ? `: ${x.error}` : ""));
    const show = () => {
      libBody.replaceChildren(...(list.length ? list.map((x) => h("tr", { class: chosen && chosen.name === x.name ? "selected" : "", onclick: () => { chosen = x; drive = null; show(); } },
        h("td", {}, x.name), h("td", {}, x.library || "-"), h("td", {}, x.library_id || "-"), h("td", {}, x.url),
        h("td", {}, x.chpids.length ? x.chpids.join(", ") : "Any"), h("td", {}, x.host ? x.host.name : "-"),
        h("td", { class: "num" }, String(Object.values(x.categories || {}).filter((c) => c.scratch).reduce((t, c) => t + c.free, 0))),
        h("td", { class: "num" }, String(x.mounted.length)), h("td", { class: x.connected ? "" : "error" }, st(x))))
        : [h("tr", {}, h("td", { colspan: 9 }, "No tape library is defined for this CPC."))]));
      const x = chosen && list.find((y) => y.name === chosen.name);
      chosen = x || null;
      drvTitle.textContent = x ? `Virtual drives of ${x.name} defined in this CPC's partitions` : "Select a tape library to see its drives";
      const rows = x ? x.drives.map((d) => ({ ...d, m: x.mounted.find((m) => m.image === d.image && m.devnum === d.devnum) })) : [];
      drive = drive && rows.find((r) => r.image === drive.image && r.devnum === drive.devnum) || null;
      drvBody.replaceChildren(...(x ? (rows.length ? rows.map((d) => h("tr", { class: drive && drive.image === d.image && drive.devnum === d.devnum ? "selected" : "", onclick: () => { drive = d; show(); } },
        h("td", {}, d.image), h("td", {}, d.devnum), h("td", {}, d.drive), h("td", {}, `tl:${x.name}/${d.drive}`),
        h("td", {}, d.m ? d.m.volser : "-"), h("td", {}, d.m ? fmtTime(d.m.since) : "-")))
        : [h("tr", {}, h("td", { colspan: 6 }, "No partition defines a drive of this library (IOCP: CNTLUNIT UNIT=3490 on its CHPIDs; profile: devnum 3490 tl:NAME/VTDnnn)."))]) : []));
      chgB.disabled = rmB.disabled = impB.disabled = expB.disabled = !x || !can("tape_libraries_change");
      addB.disabled = !can("tape_libraries_change");
      mountB.disabled = !drive || !!drive.m || !can("mount_media") || !x || !x.connected;
      unloadB.disabled = !drive || !drive.m || !can("mount_media");
    };
    const fill = async () => {
      try { list = await api("GET", path); } catch (e) { return showError(e.message, T); }
      show();
    };
    async function edit(x) {
      const name = h("input", { type: "text", maxlength: 8, value: x ? x.name : "TL01", disabled: !!x });
      const url = h("input", { type: "text", value: x ? x.url : "http://", style: { width: "100%" } });
      const key = h("input", { type: "password", placeholder: x ? "(unchanged)" : "", style: { width: "100%" } });
      const chpids = h("input", { type: "text", value: x ? x.chpids.join(" ") : "", placeholder: "for example 50 51 (blank: any)" });
      // an https:// console's certificate: blank takes the one it shows (compare it with the one the console printed)
      const fp = h("input", { type: "text", value: "", placeholder: x && x.fingerprint ? `kept: ${x.fingerprint.slice(0, 23)}...` : "https:// only; blank: the console's own", style: { width: "100%", fontFamily: "monospace" } });
      const err = h("div", { class: "error" });
      const w = WM.create({
        title: x ? `Change Tape Library ${x.name}` : "Add Tape Library", width: 580, height: 370, icon: ICONS.tapeLib,
        content: (c) => c.append(
          h("p", {}, "The tape library console's address, and the attachment key of a host attachment for this CPC (the library's Settings > Host Attachments). The CHPIDs are the channels cabled to it: in IOCP Mode, tape devices on a 3490 control unit reached over them are its virtual drives (CUADD x 16 + UNITADD: VTD000-VTD0FF)."),
          h("div", { class: "form" }, ...field("Name", name, "used in device files: tl:NAME/VTDnnn"), ...field("Tape library console", url),
            ...field("Attachment key", key), ...field("CHPIDs", chpids), ...field("Certificate (SHA-256)", fp)),
          err, h("div", { style: { flex: 1 } }),
          h("div", { class: "buttons right" }, h("button", { class: "default", onclick: go }, x ? "Change" : "Add"), h("button", { onclick: () => w.close() }, "Cancel"))),
      });
      async function go() {
        err.textContent = "Contacting the tape library...";
        try {
          const r = await api("PUT", `${path}/${encodeURIComponent(name.value.trim().toUpperCase())}`, { url: url.value, key: key.value, chpids: chpids.value, fingerprint: fp.value });
          w.close();
          messageBox(T, `Tape library ${name.value.trim().toUpperCase()} (${r.library}, library ID ${r.library_id}) is attached.`
            + (r.fingerprint ? `\n\nIts certificate is pinned: SHA-256 ${r.fingerprint}. Compare it with the one the tape library console printed when it started.` : ""));
          chosen = { name: name.value.trim().toUpperCase() };
          fill();
        } catch (e) { err.textContent = e.message; }
      }
    }
    async function remove() {
      if (!chosen || !(await messageBox(T, `Remove tape library ${chosen.name}? Partitions activated afterwards do not get its drives.`, [["Yes", true], ["No", false]]))) return;
      try { await api("DELETE", `${path}/${encodeURIComponent(chosen.name)}`); chosen = null; fill(); } catch (e) { showError(e.message, T); }
    }
    async function mount() {
      if (!drive || !chosen) return;
      const scratchCats = Object.entries(chosen.categories || {}).filter(([, c]) => c.scratch);
      const vol = h("input", { type: "text", maxlength: 6, placeholder: "VOLSER, or blank for a scratch volume", style: { width: "100%" } });
      const cat = h("select", {}, ...scratchCats.map(([id, c]) => h("option", { value: id }, `${id} ${c.name || ""} (${c.free} free)`)));
      const err = h("div", { class: "error" });
      const w = WM.create({
        title: `Mount Volume - ${drive.image} ${drive.devnum}`, width: 520, height: 300, icon: ICONS.tapeLib,
        content: (c) => c.append(
          h("p", {}, `Mount a volume of ${chosen.name} on ${drive.drive} (device ${drive.devnum} of ${drive.image}). The SE takes the volume from the library and gives it back when the drive is unloaded or the partition is deactivated.`),
          h("div", { class: "form" }, ...field("Volume", vol), ...field("Scratch category", cat, "used when no VOLSER is given")),
          err, h("div", { style: { flex: 1 } }),
          h("div", { class: "buttons right" }, h("button", { class: "default", onclick: go }, "Mount"), h("button", { onclick: () => w.close() }, "Cancel"))),
      });
      async function go() {
        err.textContent = "Mounting...";
        const v = vol.value.trim().toUpperCase();
        try {
          const r = await api("POST", `/api/cpcs/${encodeURIComponent(cpc.id)}/tape-libraries-mount`, { image: drive.image, devnum: drive.devnum, ...(v ? { volser: v } : { scratch: cat.value }) });
          w.close();
          messageBox(T, r.pending ? `The mount request for ${r.volser} on ${r.drive} (${drive.image} ${drive.devnum}) waits for the operator at the tape subsystem's console.`
            : `Volume ${r.volser} is mounted on ${r.drive} (${drive.image} ${drive.devnum}).`);
          fill();
        } catch (e) { err.textContent = e.message; }
      }
    }
    async function unload() {
      if (!drive || !drive.m) return;
      try {
        await api("POST", `/api/cpcs/${encodeURIComponent(cpc.id)}/images/${encodeURIComponent(drive.image)}/actions/mount`, { devnum: drive.devnum });
        messageBox(T, `The tape on ${drive.image} ${drive.devnum} is unloaded; volume ${drive.m.volser} goes back to ${chosen.name}.`);
        setTimeout(fill, 1500);
      } catch (e) { showError(e.message, T); }
    }
    const win = WM.create({
      title: T, width: 1180, height: 520, icon: ICONS.tapeLib,
      content: (c) => c.append(h("div", { class: "ext-banner" }, "Hercules extension: this task is not in the operations guides."),
        h("div", { class: "listbox sunken", style: { height: "130px", marginTop: "6px" } }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, ...["Name", "Library", "Library ID", "Tape library console", "CHPIDs", "Host attachment", "Scratch volumes", "Mounted here", "Status"].map((t) => h("th", {}, t)))), libBody)),
        h("p", { style: { margin: "8px 0 4px" } }, drvTitle),
        h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, ...["Partition", "Device", "Virtual drive", "Device file", "Volume", "Mounted since"].map((t) => h("th", {}, t)))), drvBody)),
        h("div", { class: "buttons right" }, mountB, unloadB, reqB, autoB, impB, expB, addB, chgB, rmB, h("button", { onclick: fill }, "Refresh"), h("button", { class: "default", onclick: () => win.close() }, "OK"))),
    });
    const handler = (ev) => { if (ev.type === "tape_libraries" || ev.type === "media") fill(); };
    S.listeners.add(handler);
    win.opts.onClose = () => S.listeners.delete(handler);
    fill();
  }
}

// Shared DASD Server (HMC console action; Hercules extension): the HMC's
// device controller, whose volumes partitions of several CPCs share.  The
// partitions reach it through their Support Elements (see hmc_shared.py).
async function sharedDasdServer() {
  const T = "Shared DASD Server";
  const path = "/api/shared-dasd";
  const edit = can("shared_dasd_change");
  let data = null, devChosen = -1, volChosen = -1;
  const info = h("div"), conns = h("div", { class: "hint" });
  const devBody = h("tbody"), volBody = h("tbody");
  const log = h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", margin: 0, userSelect: "text", whiteSpace: "pre-wrap", flex: 1, overflow: "auto" } });
  const autostart = h("input", { type: "checkbox", disabled: !edit, onchange: () => put({ autostart: autostart.checked }) });
  const startB = h("button", { onclick: () => act("start") }, "Start"), stopB = h("button", { onclick: () => act("stop") }, "Stop");
  const cands = (d) => (d.partitions === null ? "All partitions of every CPC" : d.partitions.join(", "));
  function show(r) {
    data = r;
    info.replaceChildren(...[kv([["Device controller", r.running ? "Operating" : "Not operating"],
      ["Shared device server", `127.0.0.1 port ${r.port} (on this HMC)`], ["Started", r.started ? fmtTime(r.started) : "-"],
      ["Volume folder", r.folder]]),
      h("label", { style: { display: "block", margin: "6px 0" } }, autostart, " Start the server when the HMC starts"),
      r.exposed.length ? h("p", { class: "error" }, `The server listens on ${r.exposed.join(", ")}: any host that reaches this one can use the shared DASD. Build Hercules with build-hercules.sh, which patches it to listen on 127.0.0.1 only.`) : null,
      r.pending ? h("p", { class: "hint" }, "The devices were changed since the server started: stop and start it to serve the change.") : null,
      h("p", { class: "hint" }, "Partitions reach the server through their Support Element (with its API token); no other port is opened. A partition gets a device when it is next activated.")].filter(Boolean));
    autostart.checked = r.autostart;
    conns.textContent = "Connections: " + (r.connections.length ? r.connections.map((c) => `${c.cpc} ${c.count}`).join(", ") : "none");
    devChosen = Math.min(devChosen, r.devices.length - 1); volChosen = Math.min(volChosen, r.volumes.length - 1);
    devBody.replaceChildren(...r.devices.map((d, i) => {
      const tr = h("tr", { class: i === devChosen ? "sel" : "", onclick: () => { devChosen = i; show(data); }, ondblclick: () => edit && devDialog(i) },
        h("td", {}, d.devnum), h("td", {}, d.type), h("td", {}, d.file), h("td", {}, d.options), h("td", {}, cands(d)),
        h("td", {}, d.using.join(", ") || "-"), h("td", {}, d.description || ""));
      return tr;
    }));
    volBody.replaceChildren(...r.volumes.map((v, i) => h("tr", { class: i === volChosen ? "sel" : "", onclick: () => { volChosen = i; show(data); } },
      h("td", {}, v.name), h("td", { class: "num" }, fmtSize(v.size)), h("td", {}, fmtTime(v.modified)), h("td", {}, v.devices.join(", ") || "-"))));
    log.textContent = r.log.join("\n") || "(no messages)";
    startB.disabled = !edit || r.running || !r.devices.length; stopB.disabled = !edit || !r.running;
  }
  const fill = async () => { try { show(await api("GET", path)); } catch (e) { showError(e.message, T); } };
  async function act(what) {
    if (what === "stop" && data.devices.some((d) => d.using.length)
      && await messageBox(T, "Active partitions use the shared devices. I/O they start to them while the server is stopped ends in an equipment check (a device error for the operating system); the devices work again when it is started.\n\nStop the server?", [["Stop", "yes"], ["Cancel", null]]) !== "yes") return;
    try { show(await api("POST", `${path}/${what}`)); } catch (e) { showError(e.message, T); }
  }
  async function put(body) {
    try {
      const r = await api("PUT", path, body);
      show(r);
      const bad = Object.entries(r.problems || {});
      if (bad.length) showError("Some Support Elements did not take the change:\n\n" + bad.map(([c, e]) => `${c}: ${e}`).join("\n"), T);
      return true;
    } catch (e) { showError(e.message, T); return false; }
  }
  const strip = (d) => ({ devnum: d.devnum, type: d.type, file: d.file, options: d.options, partitions: d.partitions, description: d.description });
  function devDialog(i) {
    const d = i == null ? { devnum: "", type: "3390", file: data.volumes[0]?.name || "", options: "", partitions: [], description: "" } : data.devices[i];
    const devnum = h("input", { type: "text", value: d.devnum, maxlength: 4, class: "mono", style: { width: "60px" } });
    const type = h("select", {}, SHARED_DASD.map((t) => h("option", { selected: t === d.type }, t)));
    const vol = h("select", {}, data.volumes.map((v) => h("option", { selected: v.name === d.file }, v.name)));
    const opts = h("input", { type: "text", value: d.options, class: "mono", placeholder: "cu=3990", style: { width: "120px" } });
    const desc = h("input", { type: "text", value: d.description || "", maxlength: 64, style: { width: "100%" } });
    const all = h("input", { type: "checkbox", checked: d.partitions === null, onchange: () => list.querySelectorAll("input").forEach((x) => { x.disabled = all.checked; }) });
    const chosen = new Set(d.partitions || []);
    const list = h("div", { class: "listbox sunken", style: { flex: 1, minHeight: "110px", overflow: "auto", padding: "2px 4px" } },
      ...data.cpcs.flatMap((c) => [h("div", { style: { fontWeight: "bold", marginTop: "2px" } }, c.name + (c.reachable ? "" : " (no communication)")),
        ...c.images.map((n) => h("label", { style: { display: "block", marginLeft: "14px" } },
          h("input", { type: "checkbox", value: `${c.name}.${n}`, checked: chosen.has(`${c.name}.${n}`), disabled: d.partitions === null }), " " + n))]),
      ...[...chosen].filter((p) => !data.cpcs.some((c) => c.images.some((n) => `${c.name}.${n}` === p)))
        .map((p) => h("label", { style: { display: "block" } }, h("input", { type: "checkbox", value: p, checked: true }), ` ${p} (not defined now)`)));
    const w = WM.create({
      title: i == null ? "Add Shared Device" : `Change Shared Device ${d.devnum}`, width: 520, height: 500, noMin: true,
      content: (c) => c.append(h("div", { class: "form" },
        ...field("Device number", devnum, "the same on every partition"),
        ...field("Device type", type),
        ...field("Volume", vol),
        ...field("Options", opts, "control unit, e.g. cu=3990"),
        ...field("Description", desc),
        h("label", {}, "Candidate partitions"), h("label", {}, all, " All partitions of every CPC")),
        list,
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: async () => {
            const parts = all.checked ? null : [...list.querySelectorAll("input:checked")].map((x) => x.value);
            if (parts && !parts.length) return showError("Choose the partitions that may use the device.", w.title);
            if (!vol.value) return showError("Create a volume first (Volumes page).", w.title);
            const nd = { devnum: devnum.value.trim().toUpperCase(), type: type.value, file: vol.value, options: opts.value.trim(), partitions: parts, description: desc.value };
            const devs = data.devices.map(strip);
            if (i == null) devs.push(nd); else devs[i] = nd;
            if (await put({ devices: devs })) w.close();
          } }, "OK"),
          h("button", { onclick: () => w.close() }, "Cancel"))),
    });
  }
  async function removeDev() {
    const d = data.devices[devChosen];
    if (!d || await messageBox(T, `Remove shared device ${d.devnum} (${d.file})?\n\nPartitions keep it until they are next activated; the volume is kept.`, [["Remove", "yes"], ["Cancel", null]]) !== "yes") return;
    put({ devices: data.devices.filter((_, j) => j !== devChosen).map(strip) });
  }
  function volDialog() {
    const name = h("input", { type: "text", value: "", placeholder: "vol001.cckd", style: { width: "160px" } });
    const devtype = h("select", {}, h("option", {}, "3390"), h("option", {}, "3380"));
    const MODELS = { 3390: ["1", "2", "3", "9", "27"], 3380: ["J", "E", "K"] };
    const model = h("select");
    const setModels = () => model.replaceChildren(...MODELS[devtype.value].map((m) => h("option", { selected: m === "3" }, m)));
    devtype.onchange = setModels; setModels();
    const volser = h("input", { type: "text", maxlength: 6, class: "mono", style: { width: "70px" } });
    const comp = h("input", { type: "checkbox", checked: true });
    const w = WM.create({
      title: "New Shared Volume", width: 440, height: 270, noMin: true,
      content: (c) => c.append(h("div", { class: "form" },
        ...field("File name", name), ...field("Device type", devtype), ...field("Model", model), ...field("Volume serial", volser),
        h("div", {}), h("label", {}, comp, " Compressed (CCKD)")),
        h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: async (e) => {
            e.target.disabled = true;
            try { show(await api("POST", `${path}/volumes`, { name: name.value.trim(), devtype: devtype.value, model: model.value, volser: volser.value.trim(), compressed: comp.checked })); w.close(); }
            catch (err) { showError(err.message, w.title); e.target.disabled = false; }
          } }, "Create"),
          h("button", { onclick: () => w.close() }, "Cancel"))),
    });
  }
  async function deleteVol() {
    const v = data.volumes[volChosen];
    if (!v || await messageBox(T, `Delete the volume ${v.name}? Its data is lost.`, [["Delete", "yes"], ["Cancel", null]], { error: true }) !== "yes") return;
    try { show(await api("DELETE", `${path}/volumes/${encodeURIComponent(v.name)}`)); } catch (e) { showError(e.message, T); }
  }
  const table = (heads, body) => h("div", { class: "listbox sunken", style: { flex: 1, marginTop: "6px" } },
    h("table", { class: "details" }, h("thead", {}, h("tr", {}, ...heads.map((x) => h("th", {}, x)))), body));
  const nb = notebook([
    { title: "Device Controller", tab: "Server", el: h("div", { class: "nd-page" }, info, conns,
      h("div", { class: "buttons" }, startB, stopB)) },
    { title: "Shared Devices", tab: "Devices", el: h("div", { class: "nd-page" },
      table(["Device", "Type", "Volume", "Options", "Candidate partitions", "Active partitions", "Description"], devBody),
      edit ? h("div", { class: "buttons" }, h("button", { onclick: () => devDialog(null) }, "Add..."),
        h("button", { onclick: () => devChosen >= 0 && devDialog(devChosen) }, "Change..."), h("button", { onclick: removeDev }, "Remove")) : null) },
    { title: "Volumes", tab: "Volumes", el: h("div", { class: "nd-page" },
      table(["File", "Size", "Changed", "Devices"], volBody),
      edit ? h("div", { class: "buttons" }, h("button", { onclick: volDialog }, "New Volume..."), h("button", { onclick: deleteVol }, "Delete")) : null) },
    { title: "Controller Messages", tab: "Messages", el: h("div", { class: "nd-page" }, log) },
  ]);
  const listener = (ev) => { if (ev.type === "shared_dasd" || ev.type === "inventory") fill(); };
  S.listeners.add(listener);
  const win = WM.create({
    title: T, width: 860, height: 500, icon: ICONS.sharedDasd, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(h("div", { class: "ext-banner" }, "Hercules extension: this task is not in the operations guides."),
      nb.el, h("div", { class: "buttons right" }, h("button", { onclick: fill }, "Refresh"),
        h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
  fill();
  return win;
}

// CTC Connections (HMC, Hercules extension): CTC connections between
// partitions of different CPCs, carried through the Support Elements' links.
async function ctcConnections() {
  const T = "CTC Connections";
  const edit = can("ctc_connections_change");
  let data = null, chosen = -1;
  const body = h("tbody");
  const strip = (p) => ({ a: p.a, b: p.b, ficon: p.ficon, description: p.description });
  function show(r) {
    data = r;
    chosen = Math.min(chosen, r.pairs.length - 1);
    body.replaceChildren(...r.pairs.map((p, i) => h("tr", { class: i === chosen ? "sel" : "", onclick: () => { chosen = i; show(data); }, ondblclick: () => edit && dialog(i) },
      h("td", {}, p.a), h("td", {}, p.b), h("td", {}, p.ficon ? "Yes" : "No"),
      h("td", {}, p.active.length === 2 ? "Both" : p.active.join(", ") || "None"), h("td", { class: "num" }, String(p.connections)),
      h("td", {}, p.description || ""))));
  }
  const fill = async () => { try { show(await api("GET", "/api/ctc")); } catch (e) { showError(e.message, T); } };
  async function put(pairs) {
    try {
      const r = await api("PUT", "/api/ctc", { pairs });
      show(r);
      const bad = Object.entries(r.problems || {});
      if (bad.length) showError("Some Support Elements did not take the change:\n\n" + bad.map(([c, e]) => `${c}: ${e}`).join("\n"), T);
      return true;
    } catch (e) { showError(e.message, T); return false; }
  }
  function endPicker(v) {
    const [c0, i0, d0] = (v || "..").split(".");
    const cpcSel = h("select"), imgSel = h("select");
    const dev = h("input", { type: "text", value: d0 || "", maxlength: 4, class: "mono", style: { width: "5em" } });
    const imgs = () => {
      const c = data.cpcs.find((x) => x.name === cpcSel.value);
      const names = [...(c ? c.images : [])];
      if (i0 && cpcSel.value === c0 && !names.includes(i0)) names.push(i0);
      imgSel.replaceChildren(...names.map((n) => h("option", { selected: n === i0 }, n)));
    };
    const cpcs = data.cpcs.map((c) => c.name);
    if (c0 && !cpcs.includes(c0)) cpcs.push(c0);
    cpcSel.replaceChildren(...cpcs.map((n) => h("option", { selected: n === c0 }, n)));
    cpcSel.onchange = imgs;
    imgs();
    return { el: h("span", {}, cpcSel, " ", imgSel, " device ", dev),
      value: () => `${cpcSel.value}.${imgSel.value}.${dev.value.trim().toUpperCase().padStart(4, "0")}` };
  }
  function dialog(i) {
    const p = i == null ? { a: "", b: "", ficon: true, description: "" } : data.pairs[i];
    const a = endPicker(p.a), b = endPicker(p.b);
    const ficon = h("input", { type: "checkbox", checked: !!p.ficon });
    const desc = h("input", { type: "text", value: p.description || "", maxlength: 64, style: { width: "100%" } });
    const w = WM.create({
      title: i == null ? "Add CTC Connection" : "Change CTC Connection", width: 560, height: 260, noMin: true,
      content: (c) => c.append(h("div", { class: "form" },
        ...field("End 1", a.el), ...field("End 2", b.el, "a partition of another CPC"),
        h("div", {}), h("label", {}, ficon, " FICON CTC (FCTC)"), ...field("Description", desc)),
        h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: async () => {
            const pairs = data.pairs.map(strip);
            const np = { a: a.value(), b: b.value(), ficon: ficon.checked, description: desc.value };
            if (i == null) pairs.push(np); else pairs[i] = np;
            if (await put(pairs)) w.close();
          } }, "OK"),
          h("button", { onclick: () => w.close() }, "Cancel"))),
    });
  }
  async function remove() {
    const p = data.pairs[chosen];
    if (!p || await messageBox(T, `Remove the CTC connection ${p.a} - ${p.b}?\n\nActive partitions keep the devices until they are next activated.`, [["Remove", "yes"], ["Cancel", null]]) !== "yes") return;
    put(data.pairs.filter((_, j) => j !== chosen).map(strip));
  }
  let soon = null;
  const listener = (ev) => {
    if (ev.type === "ctc" || ev.type === "inventory" || ev.type === "status") { clearTimeout(soon); soon = setTimeout(fill, 1000); }
  };
  S.listeners.add(listener);
  const win = WM.create({
    title: T, width: 820, height: 420, icon: ICONS.ctc, onClose: () => S.listeners.delete(listener),
    content: (c) => c.append(h("div", { class: "ext-banner" }, "Hercules extension: this task is not in the operations guides."),
      h("p", { class: "hint" }, "Channel-to-channel connections between partitions of different CPCs (Hercules CTCE). Each partition gets its CTC device when it is next activated; the traffic goes through the Support Elements' links to this HMC, so no other port is opened. Connections within one CPC are defined on the CTC page of its image profiles, or by its IOCDS."),
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["End 1", "End 2", "FICON", "Active partitions", "Connections", "Description"].map((x) => h("th", {}, x)))), body)),
      h("div", { class: "buttons" }, ...(edit ? [h("button", { onclick: () => dialog(null) }, "Add..."),
        h("button", { onclick: () => chosen >= 0 && dialog(chosen) }, "Change..."), h("button", { onclick: remove }, "Remove")] : []),
        h("div", { style: { flex: 1 } }), h("button", { onclick: fill }, "Refresh"), h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
  fill();
  return win;
}

// Input/Output (I/O) Configuration (SE, CPC Configuration): the IOCDS slots
// A0-A3 and their IOCP source files (SE guide, CPC Configuration; IOCP User's
// Guide).  A reset profile that names an IOCDS defines every partition's I/O
// from it at power-on reset (IOCP Mode); the device map gives the files.
const iocdsPath = (cpc, rest = "") => `/api/cpcs/${encodeURIComponent(cpc.id)}/iocds${rest}`;
const IOCP_SEV = { E: "Error", W: "Warning", I: "Information" };

function iocpMessages(msgs) {
  return h("div", { class: "listbox sunken", style: { flex: 1, minHeight: "80px" } }, h("table", { class: "details" },
    h("thead", {}, h("tr", {}, ...["Severity", "Line", "Message"].map((x) => h("th", {}, x)))),
    h("tbody", {}, msgs.map((m) => h("tr", { class: m.severity === "E" ? "sec-bad" : "" },
      h("td", {}, IOCP_SEV[m.severity] || m.severity), h("td", { class: "num" }, m.line || "-"), h("td", {}, m.text))))));
}

async function ioConfigWindow(sel) {
  for (const cpc of uniqueCpcs(sel)) {
    const T = `Input/Output Configuration - ${cpc.name}`;
    const ferrite = isFerrite(cpc);     // an S/370 in basic mode: no partitions, no dynamic I/O
    let data = null, chosen = "A0";
    const body = h("tbody"), status = h("div", { class: "hint", style: { marginTop: "4px" } });
    async function fill() {
      try { data = await api("GET", iocdsPath(cpc)); } catch (e) { return showError(e.message, T); }
      body.replaceChildren(...data.slots.map((s) => {
        const tr = h("tr", { class: s.slot === chosen ? "sel" : "", onclick: () => { chosen = s.slot; body.querySelectorAll("tr.sel").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel"); },
          ondblclick: () => openSource(chosen) },
          h("td", {}, s.slot), h("td", {}, s.name), h("td", {}, s.type), h("td", {}, s.status + (s.active ? " (active)" : "")),
          h("td", {}, s.write_protected ? "Yes" : "No"), h("td", {}, s.built ? fmtTime(s.built) : ""),
          h("td", {}, s.source ? (s.source_newer ? "Changed since build" : "Yes") : "No"),
          h("td", {}, s.partitions.join(", ")), h("td", {}, s.description));
        return tr;
      }));
      status.textContent = ferrite ? (data.active ? `Active IOCDS: ${data.active}, of the last power-on reset. ` : "")
        + "A power-on reset uses the IOCDS its reset profile names, built from its source file where it has none. The disks' files are in the CPC's device map (emio.toml)."
        : data.active ? `Active IOCDS: ${data.active} (power-on reset with a reset profile that names it). The image profiles' I/O pages are not used while it is active.`
        : "No IOCDS is active: the image profiles' I/O pages define each partition's devices. Choose an IOCDS on a reset profile's General page to use IOCP Mode.";
    }
    const row = () => data?.slots.find((s) => s.slot === chosen);
    async function act(method, rest, payload, done) {
      try { const r = await api(method, iocdsPath(cpc, `/${chosen}${rest}`), payload); await fill(); done?.(r); } catch (e) { showError(e.message, T); }
    }
    async function buildDataSet() {
      const s = row();
      if (!s.source) return showError(`IOCDS ${chosen} has no source file. Open or import one first.`, T);
      if (s.active && !(await messageBox(T, `IOCDS ${chosen} is the active IOCDS. Its new data set is used at the next power-on reset. Build it?`, [["Yes", true], ["No", false]]))) return;
      try {
        const r = await api("POST", iocdsPath(cpc, `/${chosen}/build`));
        await fill();
        buildResult(chosen, r);
      } catch (e) { showError(e.message, T); }
    }
    function buildResult(slot, r) {
      const n = (sev) => r.messages.filter((m) => m.severity === sev).length;
      const w = WM.create({
        title: `Build Data Set - ${cpc.name} IOCDS ${slot}`, width: 680, height: 380, icon: ICONS.ioConfig,
        content: (c) => c.append(h("p", { class: r.ok ? "" : "error" }, r.written ? `IOCDS ${slot} was built and written: ${n("W")} warnings, ${n("I")} informational messages.`
          : `IOCDS ${slot} was not written: ${n("E")} errors.`), iocpMessages(r.messages),
          h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => w.close() }, "OK"))),
      });
    }
    function importSource() {
      const input = h("input", { type: "file", accept: ".txt,.iocp,.ioc,.jcl,text/plain" });
      input.addEventListener("change", async () => {
        const f = input.files[0]; if (!f) return;
        if (f.size > 512 * 1024) return showError("The file is larger than 512 KB.", T);
        await act("PUT", "/source", { source: await f.text(), imported: true }, () => messageBox(T, `${f.name} was imported as the source file of IOCDS ${chosen}. Build the data set to use it.`));
      });
      input.click();
    }
    async function exportSource() {
      try { const r = await api("GET", iocdsPath(cpc, `/${chosen}`)); if (!r.text) return showError(`IOCDS ${chosen} has no source file.`, T); saveText(`${cpc.name}-IOCDS-${chosen}.txt`, r.text); }
      catch (e) { showError(e.message, T); }
    }
    async function copyTo() {
      const to = h("select", {}, data.slots.filter((s) => s.slot !== chosen).map((s) => h("option", { value: s.slot }, `${s.slot} ${s.name}`)));
      const w = WM.create({
        title: "Copy Configuration", width: 380, height: 180, noMin: true,
        content: (c) => c.append(h("div", { class: "form" }, ...field(`Copy IOCDS ${chosen} to`, to)), h("div", { style: { flex: 1 } }),
          h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => { w.close(); act("POST", "/copy", { to: to.value }); } }, "Copy"),
            h("button", { onclick: () => w.close() }, "Cancel"))),
      });
    }
    async function confirmDo(text, fn) { if (await messageBox(T, text, [["Yes", true], ["No", false]])) fn(); }
    const openSource = (slot) => iocpEditor(cpc, slot, fill);
    // Activate Dynamically (Hercules extension): make the IOCDS the active one
    // while the partitions run, attaching and detaching the devices that differ.
    async function activateDynamic() {
      const slot = chosen, P = iocdsPath(cpc, `/${slot}/dynamic`);
      let plan;
      try { plan = await api("GET", P); } catch (e) { return showError(e.message, T); }
      const parts = Object.entries(plan.partitions);
      const lines = parts.map(([n, p]) => `${n}: ${p.attach.length ? "attach " + p.attach.map((l) => l.split(" ")[0]).join(", ") : "nothing to attach"}; ${p.detach.length ? "detach " + p.detach.join(", ") : "nothing to detach"}`);
      if (plan.problems.length)
        return messageBox(T, `IOCDS ${slot} cannot be activated dynamically:\n\n${plan.problems.map((x) => "- " + x).join("\n")}\n\nUse a power-on reset with a reset profile that names IOCDS ${slot}.`, [["OK", null]], { error: true, width: 600, height: 300 });
      const changes = parts.some(([, p]) => p.attach.length || p.detach.length);
      if (!(await messageBox(T, `Activate IOCDS ${slot} dynamically (Hercules extension)?\n\n${lines.join("\n") || "No partition is active."}\n\n${changes ? "The operating systems see the devices come and go (channel reports)." : "No device changes."}`,
        [["Activate", true], ["Cancel", false]], { width: 600, height: 320 }))) return;
      try {
        const r = await api("POST", P);
        messageBox(T, `IOCDS ${slot} is the active IOCDS.\n\n` + (Object.entries(r.partitions).map(([n, d]) => `${n}: attached ${d.attached.join(", ") || "none"}; detached ${d.detached.join(", ") || "none"}`).join("\n") || "No partition is active."), [["OK", null]], { width: 560, height: 260 });
      } catch (e) { showError(e.data?.problems?.join("\n") || e.message, T); }
      fill();
    }
    const win = WM.create({
      title: T, width: 860, height: 400, icon: ICONS.ioConfig,
      menu: [
        ["Options", [["Open Source File", () => openSource(chosen)], ["Import Source File...", importSource], ["Export Source File", exportSource],
          ...(ferrite ? [] : [["Delete Source File", () => confirmDo(`Delete the source file of IOCDS ${chosen}? Its data set is kept.`, () => act("DELETE", "/source"))]]),
          null, ["Build Data Set", buildDataSet], ...(ferrite ? [] : [["Activate Dynamically...", activateDynamic]]), ["Copy Configuration...", copyTo],
          ["Erase Data Set", () => confirmDo(`Erase the data set of IOCDS ${chosen}?`, () => act("POST", "/erase"))],
          null, ["Enable Write Protection", () => act("POST", "/protect", { on: true })], ["Disable Write Protection", () => act("POST", "/protect", { on: false })],
          null, ["Exit", () => win.close()]]],
        ["View", [["Channel Path Configuration", () => iocdsView(cpc, chosen, "chpids")], ["Partition Images Configured", () => iocdsView(cpc, chosen, "partitions")],
          ["Devices", () => iocdsView(cpc, chosen, "devices")], ["Build Messages", async () => {
            try { const r = await api("GET", iocdsPath(cpc, `/${chosen}`)); buildResult(chosen, { ok: r.status === "Valid", written: r.status === "Valid", messages: r.messages }); } catch (e) { showError(e.message, T); }
          }]]],
        ferrite ? null : ["Device Map", [["Edit Device Map...", () => iocpDeviceMap(cpc, chosen)]]],
      ].filter(Boolean),
      content: (c) => c.append(
        h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, ...["Data set", "Name", "Type", "Status", "Write protected", "Date and time", "Source file", "Partitions", "Description"].map((x) => h("th", {}, x)))), body)),
        status),
    });
    fill();
  }
}

// Open Source File: edit a slot's IOCP statements; Check builds them without
// writing, Build Data Set saves, builds and writes.
async function iocpEditor(cpc, slot, onChange) {
  const T = `IOCP Source File - ${cpc.name} IOCDS ${slot}`;
  let r;
  try { r = await api("GET", iocdsPath(cpc, `/${slot}`)); } catch (e) { return showError(e.message, T); }
  const text = h("textarea", { class: "mono", spellcheck: "false", wrap: "off", style: { flex: 2, width: "100%", resize: "none", whiteSpace: "pre" } });
  text.value = r.text || IOCP_TEMPLATE;
  const pos = h("span", { class: "hint" });
  const where = () => { const before = text.value.slice(0, text.selectionStart).split("\n"); pos.textContent = `Line ${before.length}, column ${before.at(-1).length + 1}`; };
  ["keyup", "click", "input"].forEach((ev) => text.addEventListener(ev, where));
  const msgs = h("div", { style: { flex: 1, display: "flex", flexDirection: "column", minHeight: 0 } });
  let dirty = !r.text;
  text.addEventListener("input", () => { dirty = true; });
  const showMsgs = (m, ok, head) => msgs.replaceChildren(h("div", { class: ok ? "hint" : "error" }, head), iocpMessages(m));
  async function save() {
    await api("PUT", iocdsPath(cpc, `/${slot}/source`), { source: text.value });
    dirty = false; onChange?.();
  }
  async function checkIt() {
    try { const c = await api("POST", iocdsPath(cpc, `/${slot}/check`), { source: text.value }); showMsgs(c.messages, c.ok, c.ok ? "The statements build without errors (nothing was written)." : "The statements have errors."); }
    catch (e) { showError(e.message, T); }
  }
  async function build() {
    try {
      await save();
      const b = await api("POST", iocdsPath(cpc, `/${slot}/build`));
      showMsgs(b.messages, b.ok, b.written ? `IOCDS ${slot} was built and written.` : `IOCDS ${slot} was not written.`);
      onChange?.();
    } catch (e) { showError(e.message, T); }
  }
  const win = WM.create({
    title: T, width: 820, height: 600, icon: ICONS.ioConfig,
    onClose: () => !dirty || confirm("Close without saving the source file?"),
    content: (c) => c.append(text, h("div", { class: "buttons", style: { justifyContent: "space-between" } }, pos,
      h("span", { class: "hint" }, "Columns 72 (continuation) and 73-80 (sequence numbers) follow IOCP's rules; a statement also continues after a line ending in a comma.")),
      msgs, h("div", { class: "buttons right" },
        h("button", { onclick: async () => { try { await save(); } catch (e) { showError(e.message, T); } } }, "Save"),
        h("button", { onclick: checkIt }, "Check"), h("button", { class: "default", onclick: build }, "Build Data Set"),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  if (r.messages?.length) showMsgs(r.messages, r.status === "Valid", "Messages of the last build:");
  where();
}

const IOCP_TEMPLATE = `*  IOCP statements for HERC-SE.  Each partition named in RESOURCE runs
*  with the image profile of the same name; DASD that more than one
*  partition can use is shared through the shared I/O device controller.
         ID    MSG1='NEWIOCDS',MSG2='New I/O configuration'
         RESOURCE PARTITION=((CSS(0),(LP1,1),(LP2,2)))
         CHPID PATH=(CSS(0),10),SHARED,TYPE=FC
         CNTLUNIT CUNUMBR=0A80,PATH=((CSS(0),10)),UNIT=2107
         IODEVICE ADDRESS=(0A80,4),CUNUMBR=0A80,UNIT=3390B
`;

// View menu: what an IOCDS defines.
async function iocdsView(cpc, slot, what) {
  let r;
  try { r = await api("GET", iocdsPath(cpc, `/${slot}`)); } catch (e) { return showError(e.message, "Input/Output Configuration"); }
  if (!r.summary) return showError(`IOCDS ${slot} has no data set. Build it first.`, "Input/Output Configuration");
  const s = r.summary;
  const table = (cols, rows) => h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
    h("thead", {}, h("tr", {}, ...cols.map((x) => h("th", {}, x)))), h("tbody", {}, rows.map((cells) => h("tr", {}, ...cells.map((x) => h("td", {}, x)))))));
  let title, content, extra = null;
  if (what === "chpids") {
    title = "Channel Path Configuration";
    content = table(["CSS.CHPID", "Type", "Shared", "Access list", "Candidate list", "PCHID"],
      s.chpids.map((c) => [c.id, c.type, c.shared ? "Yes" : "No", c.access.join(", "), c.candidate.join(", "), c.pchid]));
  } else if (what === "devices") {
    title = "Devices";
    content = table(["Device", "Unit", "Class", "Control units", "Channel path type", "Partitions"],
      s.devices.map((d) => [d.devnum, d.unit, d.class, d.cus.join(", "), d.chpid_type, d.partitions.join(", ") + (d.class === "dasd" && d.partitions.length > 1 ? " (shared)" : "")]));
  } else {
    title = "Partition Images Configured";
    const images = (await api("GET", iocdsPath(cpc))).images;
    const missing = s.partitions.filter((p) => !images.includes(p.name)).map((p) => p.name);
    content = table(["Partition", "CSS", "MIF image ID", "Devices", "Image profile"],
      s.partitions.map((p) => [p.name, String(p.css), p.mif, String(p.devices), images.includes(p.name) ? "Yes" : "None: cannot be activated"]));
    if (missing.length && can("customize_profiles")) {
      const from = h("select", {}, h("option", { value: "" }, "(defaults)"), images.map((n) => h("option", {}, n)));
      extra = h("div", { class: "form", style: { marginTop: "6px" } }, ...field("Copy new image profiles from", from),
        h("div", {}), h("button", { onclick: async () => {
          try { const c = await api("POST", iocdsPath(cpc, `/${slot}/images`), { copy_from: from.value }); w.close(); messageBox("Image Profile Configuration", `Image profiles created: ${c.created.join(", ") || "none"}.`); refreshCpcs(); }
          catch (e) { showError(e.message, "Image Profile Configuration"); }
        } }, `Create image profiles for ${missing.join(", ")}`));
    }
  }
  const w = WM.create({
    title: `${title} - ${cpc.name} IOCDS ${slot}`, width: 760, height: 420, icon: ICONS.ioConfig,
    content: (c) => c.append(...[h("p", { class: "hint", style: { margin: "0 0 6px" } }, `${r.name}: ${r.description || ""}`), content, extra].filter(Boolean),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => w.close() }, "OK"))),
  });
}

// The device map: what IOCP does not say (a DASD's image file, a tape or
// card deck, an OSA's or CTC's Hercules options), by device number.
async function iocpDeviceMap(cpc, slot) {
  const T = `Device Map - ${cpc.name}`;
  let r, m, lib = { dir: "", files: [] };
  try { [r, m] = await Promise.all([api("GET", iocdsPath(cpc, `/${slot}`)), api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/iocp-devmap`)]); }
  catch (e) { return showError(e.message, T); }
  try { lib = await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/media`); } catch { /* no media library access */ }
  const map = m.map;
  const devs = r.summary ? r.summary.devices.filter((d) => ["dasd", "tape", "reader", "punch", "printer", "osa", "ctc"].includes(d.class)) : [];
  // an OSA interface is a group of devices (three for OSD, two for OSE);
  // its options belong to the first
  let osaLead = null, osaLeft = 0;
  for (const d of devs) {
    if (d.class !== "osa") { osaLeft = 0; continue; }
    if (osaLeft > 0 && parseInt(d.devnum, 16) === parseInt(osaLead.devnum, 16) + (osaLead.size - osaLeft)) { d.partOf = osaLead.devnum; osaLeft--; continue; }
    osaLead = d; d.size = d.chpid_type === "OSE" ? 2 : 3; osaLeft = d.size - 1;
  }
  const known = new Set(devs.map((d) => d.devnum));
  const others = Object.keys(map).filter((k) => !known.has(k)).sort();
  const list = h("datalist", { id: "iocp-media" }, lib.files.map((f) => h("option", { value: `${lib.dir}/${f.name}` })));
  const rows = [];
  const row = (devnum, unit, cls, parts) => {
    const file = h("input", { type: "text", value: map[devnum]?.file || "", list: "iocp-media", style: { width: "100%" },
      placeholder: cls === "dasd" ? "required: the image file" : cls === "osa" || cls === "ctc" ? "" : "optional" });
    const opts = h("input", { type: "text", value: map[devnum]?.options || "", style: { width: "100%" },
      placeholder: cls === "osa" ? "e.g. ifname tap0 ipaddr ..." : cls === "ctc" ? "required: e.g. 31880 otherhost 31890" : "" });
    rows.push([devnum, file, opts]);
    return h("tr", {}, h("td", {}, devnum), h("td", {}, unit), h("td", {}, parts), h("td", { style: { width: "45%" } }, file), h("td", { style: { width: "25%" } }, opts));
  };
  const body = h("tbody", {}, ...devs.map((d) => d.partOf
      ? h("tr", {}, h("td", {}, d.devnum), h("td", {}, d.unit), h("td", {}, d.partitions.join(", ")), h("td", { colspan: 2, class: "hint" }, `Part of the OSA interface of ${d.partOf}`))
      : row(d.devnum, d.unit, d.class, d.partitions.join(", "))),
    ...others.map((k) => row(k, "(not in this IOCDS)", "", "")));
  async function save() {
    const out = {};
    for (const [devnum, file, opts] of rows) if (file.value.trim() || opts.value.trim()) out[devnum] = { file: file.value.trim(), options: opts.value.trim() };
    try { await api("PUT", `/api/cpcs/${encodeURIComponent(cpc.id)}/iocp-devmap`, { map: out }); win.close(); }
    catch (e) { showError(e.message, T); }
  }
  const win = WM.create({
    title: T, width: 900, height: 520, icon: ICONS.ioConfig,
    content: (c) => c.append(list,
      h("p", { class: "hint", style: { margin: "0 0 6px" } }, `The devices of IOCDS ${slot} that need a file or Hercules options. The map is kept for the CPC, by device number; changes take effect when a partition is next activated (shared DASD: at the next power-on reset). Pick a file from the media library or give a full path.`),
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["Device", "Unit", "Partitions", "File", "Options"].map((x) => h("th", {}, x)))), body)),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: save }, "Save"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

// Power-on reset (SE Operations Guide, CPC Recovery): initializes the CPC.
// Here every image (Hercules process) is ended; Activate then activates the
// reset profile's partitions.
async function porWindow(sel) {
  const T = "Power-on Reset";
  for (const o of sel.filter((x) => x.kind === "cpc")) {
    let data;
    try { data = await api("GET", profPath(o.cpc)); } catch (e) { showError(e.message, T); continue; }
    const pick = h("select", {}, data.reset.map((p) => h("option", { selected: p.name === (data.last_reset || data.assigned) }, p.name)));
    const info = h("div", { class: "hint" });
    const show = () => { const p = data.reset.find((x) => x.name === pick.value); info.textContent = `${p.description || ""}${p.description ? ". " : ""}Partitions: ${p.partitions.join(", ") || "none"}.`; };
    pick.onchange = show; show();
    const perform = h("input", { type: "checkbox" });
    const btn = h("button", { class: "default", disabled: true, onclick: go }, "Power-on reset");
    perform.onchange = () => { btn.disabled = !perform.checked; };
    const active = o.cpc.images.filter((i) => i.state !== "not_activated").map((i) => i.name);
    const win = WM.create({
      title: `${T} - ${o.cpc.name}`, width: 560, height: 360, icon: ICONS.por,
      content: (c) => c.append(notebook([{ title: "General", el: h("div", { class: "form" },
          ...field("Reset profile", pick), h("div", {}), info,
          ...field("Mode", h("span", {}, isFerrite(o.cpc) ? "Basic (S/370)" : "Logically partitioned")),
          ...field("Active images", h("span", {}, active.join(", ") || "none"), active.length ? "(ended by the power-on reset)" : "")) }]).el,
        h("label", { style: { margin: "8px 0" } }, perform, " Perform power-on reset"),
        h("div", { class: "buttons right" }, btn, h("button", { onclick: () => win.close() }, "Cancel"))),
    });
    async function go() {
      if (!(await confirmTask(T, [Object.assign({}, o, { profile: pick.value })]))) return;
      win.close();
      relock("power_on_reset", [o]);
      progress(T, [o], (x, step) => runCpcTask(o.cpc, "power_on_reset", { profile: pick.value }, step));
    }
  }
}

// Automatic Activation (SE Operations Guide, CPC Operational Customization):
// a CPC setting; when it is enabled the CPC is activated when power is
// restored, with the reset profile it was last activated with.  The
// Customize Automatic Activation window lists the CPCs; Options enables or
// disables the selected one, and Save keeps the change.
async function autoActivation(sel) {
  const T = "Customize Automatic Activation";
  const cpcs = sel.filter((x) => x.kind === "cpc").map((o) => o.cpc);
  const rows = [];
  for (const cpc of cpcs) {
    try { rows.push({ cpc, info: await api("GET", `/api/cpcs/${encodeURIComponent(cpc.id)}/auto_activation`) }); }
    catch (e) { showError(`${cpc.name}: ${e.message}`, T); }
  }
  if (!rows.length) return;
  for (const r of rows) r.enabled = r.info.enabled;
  let chosen = rows[0];
  const body = h("tbody");
  const table = h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
    h("thead", {}, h("tr", {}, h("th", {}, "CPC"), h("th", {}, "Automatic activation"), h("th", {}, "Reset profile"), h("th", {}, "CPC operating"))), body));
  const fill = () => body.replaceChildren(...rows.map((r) => {
    const tr = h("tr", { class: r === chosen ? "sel" : "", onclick: () => { chosen = r; fill(); } },
      h("td", {}, r.cpc.name), h("td", {}, (r.enabled ? "Enabled" : "Disabled") + (r.enabled !== r.info.enabled ? " *" : "")),
      h("td", {}, r.info.profile), h("td", {}, r.info.operating ? "Yes" : "No"));
    return tr;
  }));
  fill();
  const set = (v) => () => { if (chosen) { chosen.enabled = v; fill(); } };
  const win = WM.create({
    title: T, width: 600, height: 320, icon: ICONS.autoAct,
    menu: [["Options", () => [
      ["Enable automatic activation", set(true), { disabled: !chosen || chosen.enabled }],
      ["Disable automatic activation", set(false), { disabled: !chosen || !chosen.enabled }]]]],
    content: (c) => c.append(
      h("p", {}, "Select a CPC, then use Options to enable or disable automatic activation, and Save. When it is enabled, the CPC is activated when power is restored (when its Support Element starts) if it was operating when power was lost, with the reset profile it was last activated with."),
      table,
      h("div", { class: "hint" }, "* changed, not saved yet"),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: save }, "Save"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function save() {
    for (const r of rows.filter((x) => x.enabled !== x.info.enabled)) {
      try { r.info = await api("PUT", `/api/cpcs/${encodeURIComponent(r.cpc.id)}/auto_activation`, { enabled: r.enabled }); }
      catch (e) { showError(`${r.cpc.name}: ${e.message}`, T); fill(); return; }
    }
    win.close();
    refreshCpcs();
  }
}

// Customize Scheduled Operations (HMC guide, server tasks; SE guide p. 86).
// Lists the scheduled operations of the selected CPCs (each kept and run by
// its SE): Options > New, Delete, Exit; View > Schedule Details, New Time
// Range; Sort by date, operation or object.
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const schedPath = (cpc, rest = "") => `/api/cpcs/${encodeURIComponent(cpc.id)}/schedule${rest}`;
const soDate = (t) => new Date(t * 1000).toLocaleDateString();
const soTime = (t) => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

async function scheduledOperations(sel) {
  const T = "Customize Scheduled Operations";
  const cpcs = sel.filter((x) => x.kind === "cpc").map((o) => o.cpc);
  let rows = [], info = new Map(), chosen = null, sort = "date", range = null;
  const body = h("tbody");
  const status = h("div", { class: "hint" });
  async function fill() {
    const all = [];
    for (const cpc of cpcs) {
      try { const d = await api("GET", schedPath(cpc)); info.set(cpc.id, d); all.push(...d.scheduled.map((x) => Object.assign(x, { cpc }))); }
      catch (e) { showError(`${cpc.name}: ${e.message}`, T); }
    }
    rows = all;
    if (chosen && !rows.some((r) => r.id === chosen.id)) chosen = null;
    show();
  }
  function show() {
    const key = { date: (r) => r.at, operation: (r) => r.label, object: (r) => r.object }[sort];
    const list = rows.filter((r) => !range || (r.at >= range[0] && r.at < range[1]))
      .sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : a.at - b.at));
    body.replaceChildren(...list.map((r) => h("tr", { class: chosen && r.id === chosen.id ? "sel" : "",
      onclick: () => { chosen = r; show(); }, ondblclick: () => { chosen = r; details(); } },
      h("td", {}, r.object), h("td", {}, soDate(r.at)), h("td", {}, soTime(r.at)), h("td", {}, r.label),
      h("td", {}, String(r.remaining)))));
    status.textContent = (range ? `Showing operations from ${soDate(range[0])} to ${soDate(range[1] - 1)}` : "Showing all scheduled operations")
      + ` (${list.length} of ${rows.length}).`;
  }
  const listener = (ev) => { if (ev.type === "schedule") fill(); };
  const win = WM.create({
    title: T, width: 720, height: 400, icon: ICONS.schedule, onClose: () => S.listeners.delete(listener),
    menu: [
      ["Options", () => [["New...", addOp], ["Delete", del, { disabled: !chosen }], null, ["Exit", () => win.close()]]],
      ["View", () => [["Schedule Details...", details, { disabled: !chosen }], ["New Time Range...", newRange]]],
      ["Sort", () => [["By Date", () => { sort = "date"; show(); }, { checked: sort === "date" }],
        ["By Operation", () => { sort = "operation"; show(); }, { checked: sort === "operation" }],
        ["By Object", () => { sort = "object"; show(); }, { checked: sort === "object" }]]],
    ],
    content: (c) => c.append(
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["Object", "Date", "Time", "Operation", "Remaining repetitions"].map((t) => h("th", {}, t)))), body)),
      status),
  });
  S.listeners.add(listener);
  await fill();

  async function del() {
    if (!chosen) return;
    const r = chosen;
    if (!(await messageBox(T, `Remove the scheduled operation "${r.label}" of ${r.object} at ${soDate(r.at)} ${soTime(r.at)}?`, [["OK", true], ["Cancel", false]]))) return;
    try { await api("DELETE", schedPath(r.cpc, "/" + r.id)); await fill(); } catch (e) { showError(e.message, T); }
  }

  function details() {
    if (!chosen) return;
    const r = chosen;
    const lines = [["Object", r.object], ["Operation", r.label], ...(r.operation === "activate" ? [["Reset profile", r.profile_text]] : []),
      ["Next date", soDate(r.at)], ["Next time", soTime(r.at)], ["Time zone", r.tz], ["Repetition", r.repeat_text],
      ["Remaining repetitions", String(r.remaining)], ["Scheduled by", r.created_by], ["Scheduled on", new Date(r.created * 1000).toLocaleString()]];
    const w = WM.create({
      title: `Schedule Details - ${r.object}`, width: 460, height: 340, icon: ICONS.schedule, noMin: true,
      content: (c) => c.append(h("table", { class: "details" }, h("tbody", {}, lines.map(([k, v]) => h("tr", {}, h("th", {}, k), h("td", {}, v))))),
        h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => w.close() }, "OK"))),
    });
  }

  function newRange() {
    const iso = (t) => { const d = new Date(t); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
    const from = h("input", { type: "date", value: iso(range ? range[0] * 1000 : Date.now()) });
    const to = h("input", { type: "date", value: iso(range ? (range[1] - 1) * 1000 : Date.now() + 30 * 86400000) });
    const err = h("div", { class: "error" });
    const w = WM.create({
      title: "Change the Time Range", width: 420, height: 220, icon: ICONS.schedule, noMin: true,
      content: (c) => c.append(h("p", {}, "Show the scheduled operations from one date to another (both included)."),
        h("div", { class: "form" }, ...field("From", from), ...field("To", to)), err,
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: ok }, "OK"),
          h("button", { onclick: () => { range = null; show(); w.close(); } }, "Show all"),
          h("button", { onclick: () => w.close() }, "Cancel"))),
    });
    function ok() {
      const a = new Date(from.value + "T00:00"), b = new Date(to.value + "T00:00");
      if (isNaN(a) || isNaN(b) || b < a) { err.textContent = "Enter two dates, the second not before the first."; return; }
      b.setDate(b.getDate() + 1);
      range = [a.getTime() / 1000, b.getTime() / 1000];
      show(); w.close();
    }
  }

  function addOp() {
    const any = info.get(cpcs[0].id);
    if (!any) return;
    const ops = any.operations.map((o, i) => ({ o, b: h("input", { type: "radio", name: "so-op", checked: i === 0 }) }));
    const obj = h("select", {}, cpcs.filter((c) => info.has(c.id)).map((c) => h("option", { value: c.id }, c.name)));
    const w = WM.create({
      title: "Add a Scheduled Operation", width: 460, height: 260, icon: ICONS.schedule, noMin: true,
      content: (c) => c.append(h("p", {}, "Select the operation to schedule" + (cpcs.length > 1 ? ", and the object to perform it on." : ".")),
        h("div", { class: "listbox sunken" }, ops.map(({ o, b }) => h("label", { style: { display: "block", padding: "2px 4px" } }, b, " ", o.label))),
        ...(cpcs.length > 1 ? [h("div", { class: "form" }, ...field("Object", obj))] : []),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: () => { const op = ops.find((x) => x.b.checked).o; const cpc = cpcs.find((x) => x.id === obj.value); w.close(); setUp(cpc, op); } }, "OK"),
          h("button", { onclick: () => w.close() }, "Cancel"))),
    });
  }

  function setUp(cpc, op) {
    const d = info.get(cpc.id);
    const soon = new Date(Date.now() + 3600000);
    const date = h("input", { type: "date", value: `${soon.getFullYear()}-${String(soon.getMonth() + 1).padStart(2, "0")}-${String(soon.getDate()).padStart(2, "0")}` });
    const time = h("input", { type: "time", value: `${String(soon.getHours()).padStart(2, "0")}:00` });
    const prof = h("select", {}, h("option", { value: "" }, `Activation profile (${d.assigned})`), d.profiles.map((p) => h("option", { value: p }, p)));
    const once = h("input", { type: "radio", name: "so-rep", checked: true });
    const rep = h("input", { type: "radio", name: "so-rep" });
    const days = WEEKDAYS.map((n) => h("input", { type: "checkbox", title: n }));
    const interval = h("input", { type: "number", min: 1, max: 365, value: 1, style: { width: "5em" } });
    const unit = h("select", {}, h("option", { value: "days" }, "days"), h("option", { value: "weeks" }, "weeks"));
    const count = h("input", { type: "number", min: 2, max: 999, value: 2, style: { width: "5em" } });
    const hint = h("div", { class: "hint" });
    const err = h("div", { class: "error" });
    const sync = () => {
      const on = rep.checked, wk = days.some((x) => x.checked);
      for (const x of [...days, interval, unit, count]) x.disabled = !on;
      if (wk) unit.value = "weeks";
      unit.disabled = !on || wk;
      hint.textContent = !on ? "The operation runs once." : wk ? "It runs on the checked days, in every week or every few weeks (interval), as many times as the repetitions."
        : "It runs every interval days or weeks, as many times as the repetitions.";
    };
    for (const x of [once, rep, ...days]) x.onchange = sync;
    sync();
    const w = WM.create({
      title: `Set up a Scheduled Operation - ${cpc.name}`, width: 560, height: 400, icon: ICONS.schedule,
      content: (c) => c.append(
        h("p", {}, h("b", {}, op.label)),
        notebook([
          { title: "Date and Time", el: h("div", { class: "form" }, ...field("Date", date), ...field("Time", time),
            ...(op.id === "activate" ? field("Reset profile", prof) : []),
            ...field("Time zone", h("span", {}, Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC"))) },
          { title: "Repeat", el: h("div", {},
            h("label", { style: { display: "block" } }, once, " Schedule this operation one time only"),
            h("label", { style: { display: "block" } }, rep, " Schedule this operation to repeat"),
            h("div", { class: "form", style: { marginLeft: "20px" } },
              ...field("Days of week", h("span", {}, ...days.map((x, i) => h("label", { style: { marginRight: "6px" } }, x, WEEKDAYS[i].slice(0, 3)))), "(optional)"),
              ...field("Interval", h("span", {}, interval, " ", unit)),
              ...field("Repetitions", count, "(the total number of times it runs)")),
            hint) },
        ]).el,
        err,
        h("div", { class: "buttons right" }, h("button", { class: "default", onclick: save }, "Save"), h("button", { onclick: () => w.close() }, "Cancel"))),
    });
    async function save() {
      err.textContent = "";
      const b = { operation: op.id, date: date.value, time: time.value, tz: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
        profile: op.id === "activate" ? prof.value : "",
        repeat: rep.checked ? { weekdays: days.flatMap((x, i) => (x.checked ? [i] : [])), interval: +interval.value, unit: unit.value, count: +count.value } : null };
      try { await api("POST", schedPath(cpc), b); w.close(); await fill(); } catch (e) { err.textContent = e.message; }
    }
  }
}

// Export/Import Profile Data (SE Operations Guide, p. 88): the CPC's
// activation profiles to or from the SE's hard drive (saved copies) or
// removable media (a file on this computer).  An import is checked whole
// first: either every profile in it is imported or none.
async function profileData(cpc) {
  const T = "Export/Import Profiles";
  const path = (rest = "") => `/api/cpcs/${encodeURIComponent(cpc.id)}/profile_data${rest}`;
  const count = (x) => (isFerrite(cpc) ? `${x.reset.length} reset, ${(x.load || []).length} load`
    : `${x.reset.length} reset, ${x.images.length} image, ${(x.activity || []).length} activity`);
  let data;
  try { data = await api("GET", path()); } catch (e) { showError(e.message, T); return; }
  const opts = [["exp_disk", "Export profiles to hard drive"], ["exp_media", "Export profiles to removable media"],
    ["imp_disk", "Import profiles from hard drive"], ["imp_media", "Import profiles from removable media"]];
  const radios = opts.map(([v, t], i) => ({ v, b: h("input", { type: "radio", name: "pd-opt", value: v, checked: i === 0 }), t }));
  let chosen = null;
  const saved = h("tbody");
  const file = h("input", { type: "file", accept: ".json,application/json" });
  const assign = h("input", { type: "checkbox", checked: true });
  const err = h("div", { class: "error" });
  const when = (t) => new Date(t * 1000).toLocaleString();
  const fillSaved = () => {
    if (chosen && !data.saved.some((x) => x.id === chosen)) chosen = null;
    chosen = chosen || data.saved[0]?.id || null;
    saved.replaceChildren(...(data.saved.length ? data.saved.map((x) => h("tr", { class: x.id === chosen ? "sel" : "", onclick: () => { chosen = x.id; fillSaved(); } },
      h("td", {}, when(x.exported)), h("td", {}, x.exported_by), h("td", {}, x.cpc), h("td", {}, count(x))))
      : [h("tr", {}, h("td", { colspan: 4 }, "No profile data has been exported to the hard drive."))]));
  };
  fillSaved();
  const del = h("button", { onclick: delSaved }, "Delete");
  const savedBox = h("div", {}, h("div", { class: "listbox sunken", style: { height: "120px" } }, h("table", { class: "details" },
    h("thead", {}, h("tr", {}, ...["Exported", "By", "CPC", "Profiles"].map((x) => h("th", {}, x)))), saved)),
    h("div", { class: "buttons" }, del));
  const fileBox = h("div", { class: "form" }, ...field("File", file));
  const sync = () => {
    const v = radios.find((r) => r.b.checked).v;
    savedBox.style.display = v === "imp_disk" ? "" : "none";
    fileBox.style.display = v === "imp_media" ? "" : "none";
    assignRow.style.display = v.startsWith("imp") ? "" : "none";
    err.textContent = "";
  };
  const assignRow = h("label", { style: { display: "block", margin: "6px 0" } }, assign, " Assign the activation profile named in the data to the CPC");
  for (const r of radios) r.b.onchange = sync;
  const win = WM.create({
    title: `${T} - ${cpc.name}`, width: 600, height: 470, icon: ICONS.profileData,
    content: (c) => c.append(
      h("p", {}, `The CPC has these profiles: ${count(data.current)}. Select an option, then click OK. An import replaces profiles of the same name and keeps the others.`),
      h("div", {}, radios.map((r) => h("label", { style: { display: "block", padding: "2px 0" } }, r.b, " ", r.t))),
      savedBox, fileBox, assignRow, err,
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: ok }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  sync();
  async function refresh() { data = await api("GET", path()); fillSaved(); }
  async function delSaved() {
    if (!chosen) return;
    if (!(await messageBox(T, "Delete the selected saved profile data?", [["Yes", true], ["No", false]]))) return;
    try { await api("DELETE", path("/" + chosen)); await refresh(); } catch (e) { err.textContent = e.message; }
  }
  async function ok() {
    err.textContent = "";
    const v = radios.find((r) => r.b.checked).v;
    try {
      if (v === "exp_disk") {
        const r = await api("POST", path("/export"), { target: "disk" });
        await refresh();
        messageBox(T, `The profiles were exported to the hard drive: ${count(r)}.`, [["OK", null]]);
      } else if (v === "exp_media") {
        const r = await api("POST", path("/export"), { target: "media" });
        const a = h("a", { href: URL.createObjectURL(new Blob([JSON.stringify(r.data, null, 1)], { type: "application/json" })), download: r.filename });
        document.body.append(a); a.click(); a.remove();
        messageBox(T, `The profiles were exported to ${r.filename}.`, [["OK", null]]);
      } else {
        let body, about;
        if (v === "imp_disk") {
          const x = data.saved.find((s) => s.id === chosen);
          if (!x) { err.textContent = "Select a saved copy."; return; }
          body = { source: "disk", id: chosen }; about = x;
        } else {
          const f = file.files[0];
          if (!f) { err.textContent = "Select a file."; return; }
          let d;
          try { d = JSON.parse(await f.text()); } catch { err.textContent = "The file is not profile data."; return; }
          body = { source: "media", data: d };
          about = { reset: Object.keys(d.reset_profiles || {}), load: Object.keys(d.load_profiles || {}), activity: Object.keys(d.activity_profiles || {}), images: Object.keys(d.image_profiles || {}), cpc: d.cpc?.name || "?", exported: d.exported || 0 };
        }
        body.assign = assign.checked;
        const have = (kind) => (about[kind] || []).filter((n) => (data.current[kind] || []).includes(n));
        const replaced = [...new Set([...have("reset"), ...have("images"), ...have("load")])];
        if (!(await messageBox(T, `Import the profiles (${count(about)}) exported from ${about.cpc} on ${when(about.exported)}?`
          + (replaced.length ? `\n\nThese profiles will be replaced: ${replaced.join(", ")}.` : ""), [["OK", true], ["Cancel", false]]))) return;
        const r = await api("POST", path("/import"), body);
        await refresh(); refreshCpcs();
        messageBox(T, r.text + ".", [["OK", null]]);
      }
    } catch (e) { err.textContent = e.message; }
  }
}

// Backup Critical Data and Restore Critical Data of a CPC's Support Element,
// and Backup Critical Console Data of the HMC (cpc null).  Backups are kept on
// the console's hard drive; a download is the copy on removable media.
async function backupWindow(cpc, restore) {
  const T = restore ? "Restore Critical Data" : cpc ? "Backup Critical Data" : "Backup Critical Console Data";
  const base = cpc ? `/api/cpcs/${encodeURIComponent(cpc.id)}` : "/api/console";
  let data;
  try { data = await api("GET", base + "/backups"); } catch (e) { showError(e.message, T); return; }
  let chosen = null;
  const rows = h("tbody");
  const err = h("div", { class: "error" });
  const file = h("input", { type: "file", accept: ".tgz,.gz,application/gzip" });
  const when = (t) => new Date(t * 1000).toLocaleString();
  const size = (n) => (n < 1024 ? `${n} bytes` : `${(n / 1024).toFixed(1)} KB`);
  const fill = () => {
    if (chosen && !data.backups.some((x) => x.id === chosen)) chosen = null;
    chosen = chosen || data.backups[0]?.id || null;
    rows.replaceChildren(...(data.backups.length ? data.backups.map((x) => h("tr", { class: x.id === chosen ? "sel" : "", onclick: () => { chosen = x.id; fill(); } },
      h("td", {}, when(x.created)), h("td", {}, x.by), h("td", {}, x.console_name), h("td", {}, size(x.size))))
      : [h("tr", {}, h("td", { colspan: 4 }, "There are no backups on the hard drive."))]));
  };
  fill();
  const what = cpc ? `the Support Element of ${cpc.name}` : "this Hardware Management Console";
  const intro = cpc && isFerrite(cpc) ? (restore
    ? `Restore puts back the configuration (cpc.toml), device map, IOCP source files, profiles and settings of ${cpc.name} from a backup of the same CPC. The CPC must be deactivated first. Profiles that are not in the backup stay. Select a backup kept on this HMC, or restore from removable media.`
    : `Back up the configuration (cpc.toml), device map, IOCP source files, profiles and settings of ${cpc.name} to the hard drive of this HMC. Disk and tape images are not in it. Select a backup and click Copy to Media to save it as a file.`)
    : restore
    ? `Restore replaces the configuration, profiles, scheduled operations and OSA configurations of ${what} with those of a backup of the same CPC. Every image must be deactivated first. Select a backup on the hard drive, or restore from removable media.`
    : `Back up the critical data of ${what} to its hard drive. Select a backup and click Copy to Media to save it as a file. A backup holds password hashes: keep the file safe.`;
  const list = h("div", { class: "listbox sunken", style: { height: "150px" } }, h("table", { class: "details" },
    h("thead", {}, h("tr", {}, ...["Backed up", "By", "Console", "Size"].map((x) => h("th", {}, x)))), rows));
  const btn = (label, fn, cls) => h("button", { class: cls || "", onclick: fn }, label);
  const win = WM.create({
    title: cpc ? `${T} - ${cpc.name}` : T, width: 600, height: restore ? 440 : 400, icon: restore ? ICONS.restore : ICONS.backup,
    content: (c) => c.append(h("p", {}, intro), list,
      ...(restore
        ? [h("div", { class: "buttons" }, btn("Restore", () => doRestore(false), "default")),
          h("div", { class: "form" }, ...field("Removable media", file)),
          h("div", { class: "buttons" }, btn("Restore from Media", () => doRestore(true)))]
        : [h("div", { class: "buttons" }, btn("Back Up Now", doBackup, "default"), btn("Copy to Media", copy), btn("Delete", del))]),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" }, btn("Close", () => win.close()))),
  });
  async function refresh() { data = await api("GET", base + "/backups"); fill(); }
  async function doBackup() {
    err.textContent = "";
    try {
      const r = await api("POST", base + "/backups");
      chosen = r.id; await refresh();
      messageBox(T, `The critical data of ${what} was backed up (${r.id}).`, [["OK", null]]);
    } catch (e) { err.textContent = e.message; }
  }
  function copy() {
    if (!chosen) return (err.textContent = "Select a backup.");
    const a = h("a", { href: ROOT + base + "/backups/" + chosen, download: "" });
    document.body.append(a); a.click(); a.remove();
  }
  async function del() {
    if (!chosen) return (err.textContent = "Select a backup.");
    if (!(await messageBox(T, "Delete the selected backup from the hard drive?", [["Yes", true], ["No", false]]))) return;
    try { await api("DELETE", base + "/backups/" + chosen); await refresh(); } catch (e) { err.textContent = e.message; }
  }
  async function doRestore(media) {
    err.textContent = "";
    let body, about;
    if (media) {
      body = file.files[0];
      if (!body) return (err.textContent = "Select a backup file.");
      about = body.name;
    } else {
      const x = data.backups.find((b) => b.id === chosen);
      if (!x) return (err.textContent = "Select a backup.");
      about = `the backup of ${when(x.created)}`;
    }
    if (!(await messageBox(T, `Restore the critical data of ${cpc.name} from ${about}?\n\nThe current configuration, profiles and scheduled operations are replaced.`,
      [["Restore", true], ["Cancel", false]]))) return;
    try {
      const resp = await fetch(ROOT + base + "/restore" + (media ? "" : "?id=" + encodeURIComponent(chosen)), {
        method: "POST", credentials: "same-origin", body: media ? body : undefined,
        headers: media ? { "Content-Type": "application/gzip" } : {} });
      const r = await resp.json().catch(() => ({}));
      if (!resp.ok) throw new Error(r.error || `Request failed (HTTP ${resp.status})`);
      refreshCpcs();
      messageBox(T, r.text + ".", [["OK", null]]);
    } catch (e) { err.textContent = e.message; }
  }
}

function newProfile(sel) {
  const cpc = sel[0].cpc;
  const name = h("input", { id: "np-name", type: "text", maxlength: 8 });
  const win = WM.create({
    title: `New Image Profile - ${cpc.name}`, width: 400, height: 200, noMin: true,
    content: (c) => c.append(h("div", { class: "form" }, ...field("Image name", name, "1-8 letters/digits")),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => {
          const n = name.value.toUpperCase().trim();
          if (!/^[A-Z0-9][A-Z0-9_]{0,7}$/.test(n)) return showError("Use 1-8 letters or digits.");
          win.close(); profileWindow(cpc, n, true);
        } }, "OK"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

async function profileWindow(cpc, name, isNew) {
  let prof = {
    description: "", archmode: "z/Arch", mainsize: 1024, numcpu: 1, cpumodel: cpc.type || "3906", lparnum: "01", ostailor: "LINUX",
    devices: ["# devnum devtype arguments", "# 0120 3390 /path/to/disk.cckd", "# 0009 3215-C / noprompt"],
    statements: [], load: { address: "", loadparm: "", parm: "", clear: true, store_status: false, timeout: 60 }, auto_load: false,
    mode: "ESA/390",
  };
  if (!isNew) {
    try { prof = await api("GET", imgPath(cpc.id, name, "profile")); }
    catch (e) { return showError(e.message, "Customize Activation Profiles"); }
  }
  const T = (id, v, attrs = {}) => h("input", Object.assign({ id, type: "text", value: v ?? "" }, attrs));
  const f = {
    desc: T("p-desc", prof.description, { style: { width: "100%" }, maxlength: 64 }),
    lparnum: T("p-lparnum", prof.lparnum, { maxlength: 2, style: { width: "4em" } }),
    licensed: h("input", { id: "p-lic", type: "checkbox", checked: prof.pgmprdos === "LICENSED" }),
    ostailor: h("select", { id: "p-ost" }, ["LINUX", "OS/390", "Z/OS", "VSE", "VM", "Z/VM", "QUIET", "NULL"].map((v) => h("option", { selected: v === prof.ostailor }, v))),
    arch: h("select", { id: "p-arch" }, ["z/Arch", "ESA/390", "S/370"].map((v) => h("option", { selected: v === prof.archmode }, v))),
    pmode: h("select", { id: "p-mode" }, Object.keys(PMODES).map((v) => h("option", { selected: v === (prof.mode || "ESA/390") }, v))),
    model: T("p-model", prof.cpumodel, { maxlength: 4, style: { width: "6em" } }),
    mainsize: T("p-main", prof.mainsize, { type: "number", min: 16, max: 65536, style: { width: "8em" } }),
    ldaddr: T("p-ldaddr", prof.load?.address, { style: { width: "100%" } }),
    ldlp: T("p-ldlp", prof.load?.loadparm, { maxlength: 8, style: { width: "9em" } }),
    ldparm: T("p-ldparm", prof.load?.parm, { style: { width: "100%" } }),
    ldclear: h("input", { type: "checkbox", checked: prof.load?.clear !== false }),
    ldstore: h("input", { type: "checkbox", checked: !!prof.load?.store_status }),
    ldtmo: T("p-ldtmo", prof.load?.timeout || 60, { type: "number", min: 60, max: 600, style: { width: "6em" } }),
    autoload: h("input", { type: "checkbox", checked: !!prof.auto_load }),
    devices: h("textarea", { rows: 11, style: { width: "100%" } }, (prof.devices || []).join("\n")),
    conAscii: T("p-cascii", prof.console_ascii, { maxlength: 4, style: { width: "6em" } }),
    osc3215: T("p-osc3215", (prof.osc3215 || []).join(" "), { style: { width: "12em" } }),
    stmts: h("textarea", { rows: 6, style: { width: "100%" } }, (prof.statements || []).join("\n")),
  };
  // Clock type assignment (General page) and the Time Offset page
  const off = prof.time_offset || null;
  const clockStd = h("input", { type: "radio", name: "p-clock", checked: !off });
  const clockOff = h("input", { type: "radio", name: "p-clock", checked: !!off });
  const tz = {
    years: T("p-toyears", off?.years || 0, { type: "number", min: 0, max: 96, step: 4, style: { width: "5em" } }),
    hours: T("p-tohours", off?.hours || 0, { type: "number", min: 0, max: 23, style: { width: "5em" } }),
    minutes: h("select", { id: "p-tominutes", style: { width: "6em" } }, [0, 15, 30, 45].map((m) => h("option", { value: m, selected: m === (off?.minutes || 0) }, String(m)))),
    ahead: h("input", { type: "radio", name: "p-todir", checked: off?.direction !== "behind" }),
    behind: h("input", { type: "radio", name: "p-todir", checked: off?.direction === "behind" }),
  };
  const tzNote = h("p", { class: "hint" });
  const tzSync = () => {
    for (const el of Object.values(tz)) el.disabled = !clockOff.checked;
    tzNote.textContent = clockOff.checked
      ? "The partition's clock is set this far ahead of or behind the CPC's time when it is activated (Hercules TZOFFSET and YROFFSET)."
      : "Select Logical partition time offset on the General page to use an offset.";
  };
  clockStd.onchange = clockOff.onchange = tzSync;
  tzSync();
  // processor table: the types the partition's mode allows
  const procVals = Object.assign(ptEmpty(), prof.processors || { CP: [prof.numcpu || 1, Math.max((prof.maxcpu || 0) - (prof.numcpu || 1), 0)] });
  const procBody = h("tbody"), procHint = h("p", { class: "hint" });
  const procIn = {};
  function procRows() {
    for (const [t, [a, b]] of Object.entries(procIn)) procVals[t] = [+a.value || 0, +b.value || 0];
    const types = ptAllowed(f.pmode.value, cpc.type);
    for (const k of Object.keys(procIn)) delete procIn[k];
    procBody.replaceChildren(...types.map((t) => {
      const N = (v) => h("input", { type: "number", min: 0, max: 64, value: v, style: { width: "5em" } });
      procIn[t] = [N(procVals[t][0]), N(procVals[t][1])];
      return h("tr", {}, h("td", {}, `${t} - ${PTYPES.find((x) => x[0] === t)[2]}`), h("td", {}, procIn[t][0]), h("td", {}, procIn[t][1]));
    }));
    procHint.textContent = (f.pmode.value === "LINUX Only" ? "A LINUX Only partition has either CPs or IFLs, not both. " : "") +
      (PMODES[f.pmode.value].includes("zAAP") && !types.includes("zAAP") ? `Machine type ${cpc.type} has no zAAPs. ` : "") +
      "Initial and reserved processors together are at most 64.";
  }
  f.pmode.onchange = procRows;
  procRows();
  const preview = h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", margin: 0, maxHeight: "220px", overflow: "auto", userSelect: "text" } }, prof.generated_config || "(shown after the profile is saved)");
  // CTC page: the image's CTC connections (CTCE) on this CPC, one row each,
  // kept once for the CPC and shown in both images' profiles
  const ctcBody = h("tbody"), ctcRows = [];
  const imageNames = [...new Set([...(cpc.images || []).map((i) => i.name), name])].sort();
  function ctcRow(r) {
    const row = {
      devnum: T("", r.devnum || "", { maxlength: 4, class: "mono", style: { width: "5em" } }),
      partner: h("select", {}, imageNames.map((n) => h("option", { selected: n === (r.partner || "") }, n)),
        r.partner && !imageNames.includes(r.partner) ? h("option", { selected: true }, r.partner) : null),
      pdev: T("", r.partner_devnum || "", { maxlength: 4, class: "mono", style: { width: "5em" } }),
      ficon: h("input", { type: "checkbox", checked: !!r.ficon }),
    };
    row.tr = h("tr", {}, h("td", {}, row.devnum), h("td", {}, row.partner), h("td", {}, row.pdev), h("td", {}, row.ficon),
      h("td", {}, h("button", { onclick: () => { ctcRows.splice(ctcRows.indexOf(row), 1); row.tr.remove(); } }, "Remove")));
    ctcRows.push(row);
    ctcBody.append(row.tr);
  }
  (prof.ctc || []).forEach(ctcRow);
  const ctcRemote = prof.ctc_remote || [];
  const ctcPage = h("div", {},
    h("p", { class: "hint" }, "Channel-to-channel connections of this image with other images of the CPC (Hercules CTCE). Each row is one connection: this image's CTC device and the device at the other end. A connection is shown in both images' profiles; the Support Element chooses the ports. It takes effect when the images are next activated."),
    prof.ctc_iocp || cpc.iocds ? h("p", { class: "error" }, "IOCP Mode: the active IOCDS connects the CTC devices (FCTC control units, by CUADD and unit address), so these connections are not used.") : null,
    h("div", { class: "listbox sunken", style: { maxHeight: "200px", overflow: "auto" } }, h("table", { class: "details" },
      h("thead", {}, h("tr", {}, h("th", {}, "Device"), h("th", {}, "Partner image"), h("th", {}, "Partner device"), h("th", {}, "FICON"), h("th", {}, ""))), ctcBody)),
    h("div", { class: "buttons" }, h("button", { onclick: () => ctcRow({ partner: imageNames.find((n) => n !== name) || name }) }, "Add Connection")),
    ctcRemote.length ? h("div", {}, h("p", {}, "Connections to other CPCs (defined on the HMC):"),
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, h("th", {}, "Device"), h("th", {}, "Partner"), h("th", {}, "FICON"), h("th", {}, "Defined on"))),
        h("tbody", {}, ...ctcRemote.map((r) => h("tr", {}, h("td", {}, r.devnum), h("td", {}, r.partner), h("td", {}, r.ficon ? "Yes" : "No"), h("td", {}, r.hmc))))))) : null);
  const nb = notebook([
    { title: "General", el: h("div", { class: "form" }, ...field("Profile name", h("b", {}, name)), ...field("Description", f.desc),
        ...field("Partition number", f.lparnum, "hex, 01-7F"), ...field("Mode", f.pmode, "decides the processor types"),
        ...field("Operating system", f.ostailor, "tailors Hercules tracing"),
        ...field("Licensed mode", h("label", {}, f.licensed, " Run licensed operating systems (z/OS, z/VM, z/VSE, z/TPF)"),
          "Hercules extension (PGMPRDOS LICENSED). Off, Hercules stops the partition's processors when such a system starts. Turn it on only if you hold a license to run that system here; it takes effect at the next activation."),
        h("div", {}, "Clock type assignment"), h("div", {},
          h("label", { style: { display: "block" } }, clockStd, " Standard time of day"),
          h("label", { style: { display: "block" } }, clockOff, " Logical partition time offset"))) },
    { title: "Processor", el: h("div", {}, h("div", { class: "form" }, ...field("Architecture mode", f.arch),
        ...field("CPU model", f.model, "machine type in the CPU ID")),
        h("p", {}, "Logical processor assignment: initial processors are online at activation; reserved ones can be configured online later."),
        h("div", { class: "listbox sunken" }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, h("th", {}, "Processor type"), h("th", {}, "Initial"), h("th", {}, "Reserved"))), procBody)),
        procHint) },
    { title: "Storage", el: h("div", { class: "form" }, ...field("Central storage (MB)", f.mainsize)) },
    { title: "Time Offset", el: h("div", {}, tzNote,
        h("div", { class: "form" }, ...field("Hours", tz.hours, "0-23"), ...field("Minutes", tz.minutes),
          ...field("Years", tz.years, "Hercules extension, in place of the guide's days, which Hercules cannot offset by; a multiple of 4")),
        h("div", { style: { marginTop: "8px" } },
          h("label", { style: { display: "block" } }, tz.ahead, " Increase system time value by the amount shown"),
          h("label", { style: { display: "block" } }, tz.behind, " Decrease system time value by the amount shown"))) },
    { title: "Load", el: h("div", { class: "form" }, ...field("Load address", f.ldaddr), h("div", {}), h("div", { class: "hint" }, "Device number or path of a .ins file on the SE"),
        ...field("Load parameter", f.ldlp), ...field("OS parameter", f.ldparm),
        h("div", {}), h("label", {}, f.ldclear, "Clear storage on load"),
        h("div", {}), h("label", {}, f.ldstore, "Store status before a normal load"),
        ...field("Time-out value", f.ldtmo, "60 to 600 seconds"),
        h("div", {}), h("label", {}, f.autoload, "Load during activation")) },
    { title: "I/O Configuration", tab: "I/O", el: h("div", {}, h("p", { class: "hint" }, "Hercules device statements, one per line: device number, device type, arguments."),
        cpc.iocds ? h("p", { class: "error" }, `IOCP Mode: IOCDS ${cpc.iocds} is active, so its devices are used, not these (except a SYSG integrated console). Use the Input/Output (I/O) Configuration task to change the I/O.`) : null,
        f.devices,
        h("div", { class: "buttons" }, h("button", { onclick: () => addDevice(cpc, f.devices) }, "Add Device...")),
        h("div", { class: "form", style: { marginTop: "8px" } },
          ...field("Integrated ASCII console substitute", f.conAscii, "a 3215 or 1052 (not -C) used while Hercules has no SYSC; blank: the first one"),
          ...field("OSA-ICC 3215 channels", f.osc3215, "CHPIDs whose 3215s are OSC channels in 3215 mode (CHPARM=40), e.g. 0E"))) },
    { title: "CTC Connections", tab: "CTC", el: ctcPage },
    { title: "Advanced", el: h("div", {}, h("p", { class: "hint" }, "Extra Hercules configuration statements."), f.stmts, h("p", {}, "Generated configuration:"), preview) },
  ]);
  const win = WM.create({
    title: `Customize Image Profile - ${cpc.name}.${name}${isNew ? " (new)" : ""}`, width: 700, height: 540, icon: ICONS.profile,
    content: (c) => c.append(nb.el, h("div", { class: "buttons right" },
      can("new_profile") ? h("button", { class: "default", onclick: save }, "Save") : null,
      isNew || !can("new_profile") ? null : h("button", { onclick: del }, "Delete"),
      h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function save() {
    const body = {
      description: f.desc.value, lparnum: f.lparnum.value, ostailor: f.ostailor.value, archmode: f.arch.value,
      pgmprdos: f.licensed.checked ? "LICENSED" : "RESTRICTED",
      mode: f.pmode.value, processors: Object.assign(ptEmpty(), Object.fromEntries(Object.entries(procIn).map(([t, [a, b]]) => [t, [+a.value || 0, +b.value || 0]]))),
      cpumodel: f.model.value, mainsize: +f.mainsize.value,
      load: { address: f.ldaddr.value, loadparm: f.ldlp.value, parm: f.ldparm.value, clear: f.ldclear.checked,
        store_status: f.ldstore.checked && !f.ldclear.checked, timeout: +f.ldtmo.value },
      auto_load: f.autoload.checked,
      time_offset: clockOff.checked ? { direction: tz.behind.checked ? "behind" : "ahead", years: +tz.years.value || 0,
        hours: +tz.hours.value || 0, minutes: +tz.minutes.value || 0 } : null,
      console_ascii: f.conAscii.value,
      osc3215: f.osc3215.value.replace(/,/g, " ").split(/\s+/).filter(Boolean),
      devices: f.devices.value.split("\n").filter((l) => l.trim() && !l.trim().startsWith("#")),
      statements: f.stmts.value.split("\n").filter((l) => l.trim()),
      ctc: ctcRows.map((r) => ({ devnum: r.devnum.value.trim(), partner: r.partner.value, partner_devnum: r.pdev.value.trim(), ficon: r.ficon.checked })),
    };
    try {
      await api("PUT", imgPath(cpc.id, name, "profile"), body);
      win.close();
      messageBox("Customize Activation Profiles", `Profile ${name} was saved.${isNew ? "" : "\nChanges take effect at the next activation."}`);
      refreshCpcs();
    } catch (e) { showError(e.message, "Save Profile"); }
  }
  async function del() {
    const r = await messageBox("Delete Profile", `Delete the image profile ${name}? The image will no longer be defined.`, [["Yes", true], ["No", false]]);
    if (!r) return;
    try { await api("DELETE", imgPath(cpc.id, name, "profile")); win.close(); refreshCpcs(); }
    catch (e) { showError(e.message, "Delete Profile"); }
  }
}

// ------------------------------------------------------------ media library
// Each CPC's tape, DASD and card image files are kept on its Support Element.

const mediaPath = (cpc, name) => `/api/cpcs/${encodeURIComponent(cpc.id)}/media` + (name ? "/" + encodeURIComponent(name) : "");
const KIND_NAMES = { dasd: "DASD", tape: "Tape", card: "Card", print: "Printer", software: "Software", shadow: "Shadow file", other: "Other" };

function fmtSize(n) {
  if (n < 1024) return n + " bytes";
  const u = ["KB", "MB", "GB", "TB"];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
  return n.toFixed(n < 10 ? 1 : 0) + " " + u[i];
}

const uniqueCpcs = (sel) => [...new Map(sel.filter((o) => o.cpc).map((o) => [o.cpc.id, o.cpc])).values()];

const mediaWindows = new Map();
function mediaLibrary(sel) {
  for (const cpc of uniqueCpcs(sel)) {
    if (mediaWindows.has(cpc.id)) { WM.restore(mediaWindows.get(cpc.id)); continue; }
    mediaWindow(cpc);
  }
}

function mediaWindow(cpc) {
  let lib = { files: [] }, sel = null;
  const body = h("tbody");
  const free = h("span");
  const manage = can("media_library");
  const fileInput = h("input", { type: "file", multiple: true, style: { display: "none" } });
  const bar = h("div", { class: "progressbar sunken", style: { display: "none" } }, h("div"));
  const fill = () => {
    body.replaceChildren(...lib.files.map((m) => h("tr", {
      class: m === sel ? "sel" : "",
      onclick: () => { sel = m; fill(); },
      ondblclick: () => { sel = m; if (manage) download(); },
    }, h("td", {}, m.name), h("td", {}, KIND_NAMES[m.kind]), h("td", { class: "num" }, fmtSize(m.size)),
      h("td", {}, fmtTime(m.modified)), h("td", {}, m.in_use.join(", ")))));
    free.textContent = `${lib.files.length} files.` + (lib.free == null ? "" : ` ${fmtSize(lib.free)} free on the Support Element.`);
  };
  const reload = async () => {
    try { lib = await api("GET", mediaPath(cpc)); } catch (e) { return showError(e.message, "Media Library"); }
    sel = lib.files.find((m) => m.name === sel?.name) || null;
    fill();
  };
  const need = () => { if (!sel) showError("Select a file first.", "Media Library"); return sel; };
  async function download() {
    if (!need()) return;
    const a = h("a", { href: ROOT + mediaPath(cpc, sel.name), download: sel.name });
    document.body.append(a); a.click(); a.remove();
  }
  async function remove() {
    if (!need()) return;
    if (!(await messageBox("Delete", `Delete ${sel.name} from the media library of ${cpc.name}?`, [["Yes", true], ["No", false]]))) return;
    try { await api("DELETE", mediaPath(cpc, sel.name)); sel = null; reload(); } catch (e) { showError(e.message, "Delete"); }
  }
  async function upload(files) {
    for (const file of files) {
      let replace = false;
      if (lib.files.some((m) => m.name === file.name)) {
        if (!(await messageBox("Upload", `${file.name} is already in the media library. Replace it?`, [["Yes", true], ["No", false]]))) continue;
        replace = true;
      }
      try { await uploadFile(cpc, file, replace, bar); } catch (e) { showError(`${file.name}: ${e.message}`, "Upload"); }
    }
    reload();
  }
  fileInput.addEventListener("change", () => { const fs = [...fileInput.files]; fileInput.value = ""; upload(fs); });
  const win = WM.create({
    title: `Media Library - ${cpc.name}`, width: 760, height: 460, icon: ICONS.media, status: true,
    onClose: () => { mediaWindows.delete(cpc.id); },
    content: (c) => {
      const list = h("div", { class: "listbox sunken" },
        h("table", { class: "details" }, h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", {}, "Type"), h("th", {}, "Size"), h("th", {}, "Changed"), h("th", {}, "In use by"))), body));
      // Drop files from the desktop to upload them.
      list.addEventListener("dragover", (e) => { if (manage && e.dataTransfer.types.includes("Files")) { e.preventDefault(); list.classList.add("droptarget"); } });
      list.addEventListener("dragleave", () => list.classList.remove("droptarget"));
      list.addEventListener("drop", (e) => { list.classList.remove("droptarget"); if (!manage || !e.dataTransfer.files.length) return; e.preventDefault(); upload([...e.dataTransfer.files]); });
      c.append(list, bar, fileInput, h("div", { class: "buttons right" },
        manage ? h("button", { onclick: () => fileInput.click() }, "Upload...") : null,
        manage ? h("button", { onclick: () => newMedia(cpc, "dasd", lib, reload) }, "New DASD...") : null,
        manage ? h("button", { onclick: () => newMedia(cpc, "tape", lib, reload) }, "New Tape...") : null,
        manage ? h("button", { onclick: download }, "Download") : null,
        manage ? h("button", { onclick: remove }, "Delete") : null,
        h("button", { onclick: reload }, "Refresh"),
        h("button", { class: "default", onclick: () => win.close() }, "Close")));
    },
  });
  win.setStatus(free, manage ? "Drop files here to upload them" : "");
  mediaWindows.set(cpc.id, win);
  reload();
}

// The file is sent as the request body, so the SE (and the HMC relaying it)
// stream it to disk.  XMLHttpRequest reports the upload's progress.
function uploadFile(cpc, file, replace, bar) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open("PUT", ROOT + mediaPath(cpc, file.name) + (replace ? "?replace=1" : ""));
    x.setRequestHeader("Content-Type", "application/octet-stream");
    bar.style.display = ""; bar.firstChild.style.width = "0%";
    bar.title = file.name;
    x.upload.onprogress = (e) => { if (e.lengthComputable) bar.firstChild.style.width = (100 * e.loaded / e.total).toFixed(1) + "%"; };
    x.onload = () => {
      bar.style.display = "none";
      let d = {};
      try { d = JSON.parse(x.responseText); } catch { }
      if (x.status >= 200 && x.status < 300) resolve(d); else reject(new Error(d.error || `HTTP ${x.status}`));
    };
    x.onerror = () => { bar.style.display = "none"; reject(new Error("The upload was interrupted")); };
    x.send(file);
  });
}

function newMedia(cpc, type, lib, done) {
  const dasd = type === "dasd";
  const name = h("input", { type: "text", maxlength: 100, value: dasd ? "VOL001.cckd" : "SCRTCH.aws" });
  const volser = h("input", { type: "text", maxlength: 6, value: dasd ? "VOL001" : "SCRTCH", style: { width: "8em", textTransform: "uppercase" } });
  const devtype = h("select", {}, ...Object.keys(lib.dasd_models || { 3390: [] }).sort().reverse().map((t) => h("option", { selected: t === (lib.dasd_default || "3390") }, t)));
  const model = h("select");
  const fillModels = () => model.replaceChildren(...(lib.dasd_models?.[devtype.value] || []).map((m) => h("option", { selected: m === "3" }, m)));
  devtype.addEventListener("change", fillModels); fillModels();
  const compressed = h("input", { type: "checkbox", checked: true });
  const linux = h("input", { type: "checkbox" });
  const labels = h("input", { type: "checkbox", checked: true });
  volser.addEventListener("input", () => {
    const v = volser.value.toUpperCase();
    if (/^[A-Z0-9#@$]*\.(cckd|ckd|aws|het)$/i.test(name.value)) name.value = v + name.value.slice(name.value.lastIndexOf("."));
  });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: dasd ? `New DASD Volume - ${cpc.name}` : `New Tape - ${cpc.name}`, width: 460, height: dasd ? 360 : 300, icon: ICONS.media, noMin: true,
    content: (c) => c.append(
      h("div", { class: "form" },
        ...field("File name", name, dasd ? ".cckd (compressed) or .ckd" : ".aws or .het"),
        ...field("Volume serial", volser),
        ...(dasd ? [...field("Device type", devtype), ...field("Model", model, isFerrite(cpc) ? "" : "3390-3: 2.8 GB, -9: 8.5 GB, -27: 26 GB when full"),
          h("div", {}), h("label", {}, compressed, "Compressed (the file grows as it is written)"),
          ...(isFerrite(cpc) ? [] : [h("div", {}), h("label", {}, linux, "Formatted for Linux (dasdfmt)")])]
          : [h("div", {}), h("label", {}, labels, "Standard labels (IEHINITT); clear for an empty, unlabelled tape")])),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: create }, "Create"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function create(e) {
    err.textContent = "";
    const btn = e.currentTarget; btn.disabled = true;
    win.setTitle(win.title.replace(/ \(creating\)$/, "") + " (creating)");
    try {
      await api("POST", mediaPath(cpc), dasd
        ? { type: "dasd", name: name.value.trim(), volser: volser.value, devtype: devtype.value, model: model.value, compressed: compressed.checked, linux: linux.checked }
        : { type: "tape", name: name.value.trim(), volser: volser.value, labels: labels.checked });
      win.close(); done();
    } catch (ex) { err.textContent = ex.message; btn.disabled = false; win.setTitle(win.title.replace(/ \(creating\)$/, "")); }
  }
}

// Mount Media: the devices of an active image and what is on them.
function mountMedia(sel) {
  const imgs = expandImages(sel, (o) => o.image.state !== "not_activated");
  if (!imgs.length) return showError("Mount Media needs an active image. Activate the image first.", "Mount Media");
  for (const o of imgs) mountWindow(o);
}

const CONFIGURED = "\u0000configured";
function mountWindow(o) {
  let devs = [], lib = { files: [] }, sel = null, tlVols = null;
  const tlName = (d) => (d && d.tape_library ? d.tape_library.slice(3).split("/")[0] : "");
  const body = h("tbody");
  const media = h("select", { style: { width: "100%" } });
  const options = h("input", { type: "text", placeholder: isFerrite(o.cpc) ? "tape: ro; cards: binary, noeof" : "e.g. ro, or ascii eof for a card reader" });
  const fill = () => {
    body.replaceChildren(...devs.filter((d) => d.class !== "other" && !(isFerrite(o.cpc) && d.class === "print")).map((d) => h("tr", {
      class: d.devnum === sel?.devnum ? "sel" : "", onclick: () => { sel = d; fill(); fillMedia(); },
    }, h("td", {}, d.devnum), h("td", {}, d.type), h("td", {}, KIND_NAMES[d.class]),
      h("td", {}, d.media || (d.file ? (d.tape_library ? `${d.file.split("/").pop().replace(/\.het$/, "")} (${d.tape_library})` : d.file)
        : d.storage ? d.storage : d.tape_library ? `(no tape) ${d.tape_library}` : d.class === "tape" ? "(no tape)" : "")),
      h("td", {}, d.held_by ? `${d.configured.split("/").pop()} on ${d.held_by}` : ""))));
  };
  const fillMedia = async () => {
    if (sel && sel.tape_library) {
      // a virtual drive of a tape library: its volumes, or a scratch volume
      media.replaceChildren(h("option", { value: "" }, "(reading the library's volumes...)"));
      options.disabled = true;
      try { tlVols = await api("GET", `/api/cpcs/${encodeURIComponent(o.cpc.id)}/tape-libraries/${encodeURIComponent(tlName(sel))}/volumes`); }
      catch (e) { media.replaceChildren(h("option", { value: "" }, e.message)); return; }
      const scratch = Object.entries(tlVols.categories || {}).filter(([, c]) => c.scratch);
      media.replaceChildren(
        ...scratch.map(([id, c]) => h("option", { value: `scratch:${id}` }, `Scratch volume, category ${id} ${c.name || ""} (${c.free} free)`)),
        ...tlVols.volumes.filter((v) => !v.mounted).map((v) => h("option", { value: `volser:${v.volser}` }, `${v.volser}  (${v.category} ${v.category_name})`)));
      return;
    }
    options.disabled = false;
    const kind = sel?.class;
    const files = lib.files.filter((m) => !kind || m.kind === kind || m.kind === "other");
    // A tape's own file (image profile or IOCDS device map) when it is not in the library.
    const own = kind === "tape" && sel.configured && !lib.files.some((m) => m.path === sel.configured)
      ? [h("option", { value: CONFIGURED, selected: sel.file === sel.configured }, `${sel.configured.split("/").pop()}  (the device's configured file)`)] : [];
    media.replaceChildren(...own, ...files.map((m) => h("option", { value: m.name, selected: m.name === sel?.media }, `${m.name}  (${fmtSize(m.size)})`)));
    options.value = sel?.options || "";
  };
  const reload = async () => {
    try {
      [{ devices: devs }, lib] = await Promise.all([api("GET", imgPath(o.cpc.id, o.image.name, "devices?holders=1")), api("GET", mediaPath(o.cpc))]);
    } catch (e) { return showError(e.message, "Mount Media"); }
    sel = devs.find((d) => d.devnum === sel?.devnum) || devs.find((d) => d.class === "tape") || null;
    fill(); fillMedia();
  };
  const act = async (unload) => {
    if (!sel) return showError("Select a device first.", "Mount Media");
    if (!unload && !media.value) return showError("The media library has no file for this device. Use the Media Library task to upload or create one.", "Mount Media");
    if (!unload && sel.tape_library) {
      const [k, v] = media.value.split(":");
      try {
        const r = await api("POST", `/api/cpcs/${encodeURIComponent(o.cpc.id)}/tape-libraries-mount`,
          { image: o.image.name, devnum: sel.devnum, ...(k === "scratch" ? { scratch: v } : { volser: v }) });
        messageBox("Mount Media", r.pending ? `The mount request for ${r.volser} on ${sel.devnum} (${r.drive}) waits for the operator of tape library ${r.library}.`
          : `Volume ${r.volser} of tape library ${r.library} is mounted on ${sel.devnum} (${r.drive}).`);
        setTimeout(reload, 600);
      } catch (e) { showError(e.message, "Mount Media"); }
      return;
    }
    try {
      await api("POST", imgPath(o.cpc.id, o.image.name, "actions/mount"),
        unload ? { devnum: sel.devnum } : media.value === CONFIGURED ? { devnum: sel.devnum, configured: true, options: options.value }
          : { devnum: sel.devnum, media: media.value, options: options.value });
      setTimeout(reload, 600);
    } catch (e) { showError(e.message, "Mount Media"); }
  };
  const win = WM.create({
    title: `Mount Media - ${o.cpc.name}.${o.image.name}`, width: 640, height: 440, icon: ICONS.mount,
    content: (c) => c.append(
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, h("th", {}, "Device"), h("th", {}, "Type"), h("th", {}, "Class"), h("th", {}, "Mounted"), h("th", {}, "In use elsewhere"))), body)),
      h("div", { class: "form", style: { marginTop: "8px" } }, ...field("Media", media), ...field("Options", options, isFerrite(o.cpc) ? "" : "Hercules device options")),
      h("p", { class: "hint" }, isFerrite(o.cpc) ? "Tapes and card decks are mounted on the running CPC. The file of a disk is in the CPC's device map, read at a power-on reset." : "A tape file is used by one partition at a time: one that another partition's drive holds cannot be mounted until it is unloaded there. For a tape library's drive, the list has the library's volumes: the volume goes back to the library when the drive is unloaded."),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => act(false) }, "Mount"),
        h("button", { onclick: () => act(true) }, "Unload"),
        h("button", { onclick: reload }, "Refresh"),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  reload();
}

// Profile I/O page: build a device statement from a device type and a file
// in the CPC's media library.
const DEVICE_TYPES = [
  ["3390", "3390 DASD", "dasd"], ["3380", "3380 DASD", "dasd"],
  ["3490", "3490 tape", "tape"], ["3480", "3480 tape", "tape"], ["3420", "3420 tape", "tape"], ["3590", "3590 tape", "tape"],
  ["3505", "3505 card reader", "card"], ["3525", "3525 card punch", "print"], ["1403", "1403 printer", "print"],
  ["3215", "3215 console", ""], ["3270", "3270 terminal", ""], ["SYSG", "SYSG integrated 3270", ""],
  ["QETH", "OSA-Express, QDIO (OSD): QETH, 3 devices", ""], ["LCS", "OSA-Express, non-QDIO (OSE): LCS, 2 devices", ""],
];
const DEVICE_GROUPS = { QETH: 3, LCS: 2 };
async function addDevice(cpc, textarea) {
  let lib = { files: [] };
  try { lib = await api("GET", mediaPath(cpc)); } catch { /* the device can still be added without a file */ }
  const devnum = h("input", { type: "text", maxlength: 4, style: { width: "6em", textTransform: "uppercase" } });
  const type = h("select", {}, ...DEVICE_TYPES.map(([v, l]) => h("option", { value: v }, l)));
  const media = h("select", { style: { width: "100%" } });
  const newFile = h("input", { type: "text", placeholder: "for a punch or printer: a new file name" });
  const options = h("input", { type: "text" });
  const defaults = { "3490": "0580", "3480": "0580", "3420": "0580", "3590": "0580", "3390": "0120", "3380": "0120", "3505": "000C", "3525": "000D", "1403": "000E", "3215": "0009", "3270": "0700", "SYSG": "0FFF", "QETH": "0400", "LCS": "0E20" };
  const fillMedia = () => {
    const kind = DEVICE_TYPES.find(([v]) => v === type.value)[2];
    const files = lib.files.filter((m) => kind && (m.kind === kind || m.kind === "other"));
    media.replaceChildren(h("option", { value: "" }, kind === "tape" ? "(no tape mounted)" : kind ? "(none)" : "(not used)"),
      ...files.map((m, i) => h("option", { value: m.path, selected: kind === "dasd" && i === 0 }, m.name)));
    media.disabled = !kind;
    newFile.disabled = !["print"].includes(kind);
    options.value = type.value === "3505" ? "ascii eof" : type.value === "3215" ? "noprompt"
      : type.value === "QETH" ? "chpid F0 ifname qeth0 ipaddr 192.168.200.1 netmask 255.255.255.0"
      : type.value === "LCS" ? "-n /dev/net/tun 192.168.201.2" : "";
    if (!devnum.dataset.edited) devnum.value = defaults[type.value] || "";
  };
  devnum.addEventListener("input", () => { devnum.dataset.edited = "1"; });
  type.addEventListener("change", fillMedia); fillMedia();
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: `Add Device - ${cpc.name}`, width: 480, height: 330, noMin: true,
    content: (c) => c.append(
      h("div", { class: "form" }, ...field("Device number", devnum), ...field("Device type", type),
        ...field("Media", media, "from the CPC's media library"), ...field("New output file", newFile), ...field("Options", options)),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: add }, "Add"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  function add() {
    const d = devnum.value.trim().toUpperCase();
    if (!/^[0-9A-F]{3,4}$/.test(d)) { err.textContent = "Give a device number of 3 or 4 hexadecimal digits."; return; }
    const kind = DEVICE_TYPES.find(([v]) => v === type.value)[2];
    let file = media.value;
    if (!file && newFile.value.trim()) {
      if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$/.test(newFile.value.trim())) { err.textContent = "A file name is letters, digits, dots, dashes or underscores."; return; }
      file = (lib.dir ? lib.dir + "/" : "") + newFile.value.trim();
    }
    if (!file && kind === "tape") file = "*";
    if (!file && kind === "dasd") { err.textContent = "Choose a DASD volume, or create one with the Media Library task."; return; }
    const n = DEVICE_GROUPS[type.value];
    const line = [d.padStart(4, "0") + (n ? "." + n : ""), type.value, file, options.value.trim()].filter(Boolean).join(" ");
    textarea.value = textarea.value.replace(/\s*$/, "") + (textarea.value.trim() ? "\n" : "") + line;
    win.close();
  }
}

// ------------------------------------------------------- integrated consoles
// HMC only.  The browser talks to the HMC, the HMC to the image's SE, and the
// SE to the Hercules console port.  One console of each kind per image.

const openConsoleWindows = new Map();

function openConsoles(sel, kind) {
  for (const o of expandImages(sel)) {
    const key = `${kind}|${imgKey(o)}`;
    if (openConsoleWindows.has(key)) { WM.focus(openConsoleWindows.get(key)); continue; }
    consoleWindow(o, kind, key);
  }
}

// emu: a 3270 emulator session of Configure 3270 Emulators, {title, url}.
function consoleWindow(o, kind, key, emu) {
  const is3270 = kind === "3270";
  const label = emu ? "3270 Emulator" : is3270 ? "Integrated 3270 Console" : "Integrated ASCII Console";
  const host = h("div", { class: is3270 ? "t3270" : "tascii" });
  const status = h("span", {}, "Connecting...");
  let ws = null, term = null;
  const sendBytes = (bytes) => { if (ws && ws.readyState === 1) ws.send(bytes); };

  const keypad = is3270 ? (() => {
    let shift = false;
    const pfRow = h("div", { class: "keypad" });
    const drawPf = () => pfRow.replaceChildren(...Array.from({ length: 12 }, (_, i) =>
      h("button", { class: "pf", onclick: () => { term.aid(AID.PF[i + (shift ? 12 : 0)]); term.screen.focus(); } }, `PF${i + 1 + (shift ? 12 : 0)}`)),
      h("button", { class: "pf", onclick: () => { shift = !shift; drawPf(); } }, shift ? "PF1-12" : "PF13-24"));
    drawPf();
    const k = (lbl, fn) => h("button", { class: "pf", onclick: () => { fn(); term.screen.focus(); } }, lbl);
    return h("div", {},
      h("div", { class: "keypad" },
        k("Enter", () => term.aid(AID.ENTER)), k("Clear", () => term.aid(AID.CLEAR)),
        k("PA1", () => term.aid(AID.PA1)), k("PA2", () => term.aid(AID.PA2)), k("PA3", () => term.aid(AID.PA3)),
        k("Reset", () => { term.locked = false; term.insert = false; term.message = ""; term.render(); }),
        k("Erase EOF", () => term.eraseEOF())),
      pfRow,
      h("div", { class: "hint" }, "Keys: Enter; F1-F12 = PF1-12, Shift+F1-F12 = PF13-24; Page Up/Down = PA1/PA2; Shift+Esc or Pause = Clear; Esc = Reset; End = Erase EOF; Insert toggles insert mode."));
  })() : null;

  const asciiInput = !is3270 ? h("input", { type: "text", style: { flex: 1 }, placeholder: "Input line (Enter sends it)" }) : null;
  if (asciiInput) asciiInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { term.input(asciiInput.value); asciiInput.value = ""; } });

  const win = WM.create({
    title: emu ? emu.title : `${label} - ${objName(o)}`, width: is3270 ? 760 : 720, height: is3270 ? 620 : 480,
    icon: is3270 ? ICONS.console3270 : ICONS.consoleAscii, status: true,
    onClose: () => { openConsoleWindows.delete(key); if (ws) ws.close(); },
    content: (c) => {
      c.append(host);
      if (keypad) c.append(keypad);
      if (asciiInput) c.append(h("div", { style: { display: "flex", gap: "6px", paddingTop: "6px" } }, h("label", {}, "Input:"), asciiInput,
        h("button", { class: "default", onclick: () => { term.input(asciiInput.value); asciiInput.value = ""; asciiInput.focus(); } }, "Send")));
    },
  });
  openConsoleWindows.set(key, win);
  win.setStatus(status);
  term = is3270 ? new Term3270(host, sendBytes) : new TermAscii(host, sendBytes);
  if (is3270) term.screen.focus(); else asciiInput.focus();

  const url = (location.protocol === "https:" ? "wss://" : "ws://") + location.host + ROOT + (emu ? emu.url : imgPath(o.cpc.id, o.image.name, "console/" + kind));
  ws = new WebSocket(url);
  ws.binaryType = "arraybuffer";
  ws.onmessage = (m) => {
    if (typeof m.data === "string") {
      const ev = JSON.parse(m.data);
      if (ev.type === "connected") status.textContent = emu ? `Connected to ${ev.host}, port ${ev.port}` : `Connected: ${ev.interface}, device ${ev.device}`;
      else { status.textContent = ev.text; if (ev.type === "error") showError(ev.text, label); }
      return;
    }
    const bytes = new Uint8Array(m.data);
    if (is3270) term.process(bytes); else term.write(bytes);
  };
  ws.onclose = () => { if (!/^(The |Could|One|A )/.test(status.textContent)) status.textContent = "Disconnected"; if (is3270) { term.locked = true; term.render(); } };
}

// ------------------------------------------------------------ alter/display

// Stop on CP Address Match (CP Toolbox): all CPs of the image stop when a CP
// is about to run an instruction at the address (Hercules instruction break;
// Hercules cannot watch data accesses).  The SE stops the other CPs.
function addressMatch(sel) {
  for (const o of expandImages(sel)) {
    const T = "Stop on CP Address Match";
    const cur = () => S.cpcs.find((c) => c.id === o.cpc.id)?.images.find((x) => x.name === o.image.name) || o.image;
    const am0 = cur().address_match;
    const addr = h("input", { type: "text", value: am0?.from || "", maxlength: 16, style: { width: "12em" } });
    const to = h("input", { type: "text", value: am0 && am0.to !== am0.from ? am0.to : "", maxlength: 16, style: { width: "12em" } });
    // A Ferrite CPC compares one address, for an instruction or a storage reference
    const ferrite = isFerrite(o.cpc);
    const kind = h("select", {}, [["instruction", "Instruction fetch"], ["store", "Store"], ["fetch", "Fetch"], ["any", "Any reference"]]
      .map(([v, l]) => h("option", { value: v }, l)));
    if (am0?.kind) kind.value = am0.kind;
    const state = h("div"), err = h("div", { class: "error" });
    const fill = () => {
      const im = cur(), am = im.address_match;
      state.replaceChildren(kv([
        ["Image", `${o.cpc.name}.${o.image.name} (${im.status})`],
        ["Address match", am ? `Set for ${am.from}${am.to !== am.from ? "-" + am.to : ""} by ${am.set_by}` : "Not set"],
        ["Last match", am?.hit ? `${am.hit.cpu} at ${fmtTime(am.hit.time)}: ${am.hit.instruction}` : "-"],
        ["Stopped PSW", am?.hit ? am.hit.psw : "-"],
      ]));
    };
    const listener = (ev) => { if ((ev.type === "status" && evCpcId(ev) + "/" + ev.image === imgKey(o)) || ev.type === "inventory") fill(); };
    S.listeners.add(listener);
    const send = async (body) => {
      err.textContent = "";
      try { await api("POST", imgPath(o.cpc.id, o.image.name, "actions/address_match"), body); await refreshCpcs(); fill(); }
      catch (e) { err.textContent = e.message; }
    };
    const win = WM.create({
      title: `${T} - ${objName(o)}`, width: 560, height: 400, icon: ICONS.addrMatch, onClose: () => S.listeners.delete(listener),
      content: (c) => c.append(state,
        h("p", {}, ferrite ? "When a CP of the image refers to the address (an instruction it runs, or the storage it fetches or stores), all CPs are stopped. "
          + "Start or Start All resumes them; the condition stays set until it is reset. Compares set at the CPC's console or with ferritectl are left as they are."
          : "When a CP of the image is about to run an instruction at the address, all CPs are stopped. Start or Start All resumes them; the condition stays set until it is reset."),
        h("div", { class: "form" }, ...field("Address", addr, ferrite ? "hexadecimal logical address" : "hexadecimal instruction address"),
          ...(ferrite ? field("Reference", kind) : field("Last address", to, "optional: match a range (Hercules extension)"))),
        err, h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: () => send(ferrite ? { address: addr.value.trim(), kind: kind.value } : { address: addr.value.trim(), to: to.value.trim() }) }, "Set"),
          h("button", { onclick: () => send({ reset: true }) }, "Reset"),
          h("button", { onclick: () => win.close() }, "Close"))),
    });
    fill();
  }
}

function openDisplay(sel) {
  for (const o of expandImages(sel)) {
    const cpus = Object.keys(o.image.cpus || {});
    const cpu = h("select", {}, cpus.length ? cpus.map((c) => h("option", { value: c.slice(2) }, c)) : h("option", { value: "" }, "CP00"));
    if (o.cp) cpu.value = o.cp.slice(2);
    const what = h("select", {}, [["psw", "PSW"], ["gpr", "General registers"], ["cr", "Control registers"], ["ar", "Access registers"], ["fpr", "Floating-point registers"], ["storage", "Storage"]]
      .map(([v, l]) => h("option", { value: v }, l)));
    const addr = h("input", { type: "text", value: "0", style: { width: "12em" } });
    const len = h("input", { type: "number", value: 256, min: 1, max: 4096, style: { width: "6em" } });
    const virt = h("input", { type: "checkbox" });
    const data = h("input", { type: "text", placeholder: "hexadecimal bytes, e.g. 47F0C010", style: { width: "22em" } });
    const out = h("pre", { class: "console-out", style: { margin: 0 } });
    // Alter: store the bytes at the address, and show them as they are now
    const alter = async () => {
      if (!(await messageBox("Alter/Display", `Store ${data.value.replace(/\s/g, "").length >> 1} bytes at ${virt.checked ? "virtual" : "real"} address ${addr.value} of ${objName(o)}?`
        + (isFerrite(o.cpc) ? "\n\nA Ferrite CPC alters storage while every CP is stopped." : ""), [["Alter", true], ["Cancel", false]]))) return;
      out.textContent = "Working...";
      try {
        const r = await api("POST", imgPath(o.cpc.id, o.image.name, "actions/alter_storage"),
          { cpu: cpu.value, address: addr.value, data: data.value, virtual: virt.checked });
        out.textContent = r.lines.map((l) => l.replace(/^HHC\d{5}[A-Z] /, "")).join("\n") || "(stored)";
      } catch (e) { out.textContent = e.message; }
    };
    const go = async () => {
      out.textContent = "Working...";
      try {
        const r = await api("POST", imgPath(o.cpc.id, o.image.name, "actions/display"),
          { cpu: cpu.value, what: what.value, address: addr.value, length: +len.value, virtual: virt.checked });
        out.textContent = r.lines.map((l) => l.replace(/^HHC\d{5}[A-Z] /, "")).join("\n") || "(no output)";
      } catch (e) { out.textContent = e.message; }
    };
    WM.create({
      title: `Alter/Display - ${objName(o)}`, width: 760, height: 480, icon: ICONS.display,
      content: (c) => c.append(
        h("div", { style: { display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap", paddingBottom: "6px" } },
          h("label", {}, "CP", cpu), h("label", {}, "Display", what), h("label", {}, "Address", addr), h("label", {}, "Length", len),
          h("label", {}, virt, "Virtual"), h("button", { class: "default", onclick: go }, "Display")),
        can("display") ? h("div", { style: { display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap", paddingBottom: "6px" } },
          h("label", {}, "Alter storage at the address:", data), h("button", { onclick: alter }, "Alter")) : null,
        out),
    });
  }
}

// ------------------------------------------------------------------ dumps

// Dumps (Ferrite): the image's storage, storage keys, CPUs and compare trace
// written to a dump that the Support Element keeps, and downloaded in parts.
function openDumps(sel) {
  for (const o of expandImages(sel)) {
    const T = `Dumps - ${objName(o)}`, P = imgPath(o.cpc.id, o.image.name, "dumps");
    let chosen = null;
    const body = h("tbody"), status = h("div", { class: "hint" });
    const fill = async () => {
      let r;
      try { r = await api("GET", P); } catch (e) { status.textContent = e.message; return; }
      body.replaceChildren(...r.dumps.map((d) => {
        const tr = h("tr", { class: d.id === chosen ? "sel" : "", onclick: () => { chosen = d.id; body.querySelectorAll("tr.sel").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel"); } },
          h("td", {}, d.id), h("td", {}, d.time ? fmtTime(d.time) : ""), h("td", {}, d.reason === "disabled-wait" ? "Disabled wait" : "Operator"),
          h("td", { class: "num" }, `${Math.round((d.size || 0) / 1024)} KB`));
        return tr;
      }));
      status.textContent = `${r.dumps.length} dumps on the Support Element of ${o.cpc.name}.`;
    };
    const take = async () => {
      if (!(await messageBox(T, `Dump the storage, storage keys and CPUs of ${objName(o)} to its Support Element? The system keeps running.`, [["Dump", true], ["Cancel", false]]))) return;
      status.textContent = "Dumping...";
      try { const r = await api("POST", P); chosen = r.dump; await fill(); status.textContent = `Dump ${r.dump} written.`; }
      catch (e) { showError(e.message, T); fill(); }
    };
    const get = (part) => {
      if (!chosen) return showError("Select a dump first.", T);
      const a = h("a", { href: ROOT + `${P}/${encodeURIComponent(chosen)}/${part}`, download: "" });
      document.body.append(a); a.click(); a.remove();
    };
    const win = WM.create({
      title: T, width: 620, height: 380, icon: ICONS.dump,
      content: (c) => c.append(
        h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
          h("thead", {}, h("tr", {}, ...["Dump", "Date and time", "Reason", "Storage"].map((x) => h("th", {}, x)))), body)),
        status,
        h("div", { class: "buttons right" },
          h("button", { class: "default", onclick: take }, "Dump"),
          h("button", { onclick: () => get("storage") }, "Storage"), h("button", { onclick: () => get("keys") }, "Keys"),
          h("button", { onclick: () => get("cpus") }, "CPUs"), h("button", { onclick: () => get("trace") }, "Trace"),
          h("button", { onclick: fill }, "Refresh"), h("button", { onclick: () => win.close() }, "Close"))),
    });
    fill();
  }
}

// --------------------------------------------------------- hercules command

function openHercules(sel) {
  for (const o of expandImages(sel)) {
    const key = imgKey(o);
    const out = h("div", { class: "console-out" });
    const cmd = h("input", { type: "text", style: { flex: 1 }, placeholder: "Hercules command, e.g. devlist" });
    const history = []; let hpos = 0;
    const append = (m) => {
      const atBottom = out.scrollTop + out.clientHeight >= out.scrollHeight - 30;
      out.append(h("div", { class: "hw" }, `${m.id} ${m.text}`));
      while (out.childElementCount > 3000) out.firstChild.remove();
      if (atBottom) out.scrollTop = out.scrollHeight;
    };
    const send = async () => {
      const text = cmd.value.trim(); if (!text) return;
      history.push(text); hpos = history.length; cmd.value = "";
      try { await api("POST", imgPath(o.cpc.id, o.image.name, "actions/hercules_command"), { command: text }); }
      catch (e) { append({ id: "", text: "Error: " + e.message }); }
    };
    cmd.addEventListener("keydown", (e) => {
      if (e.key === "Enter") send();
      else if (e.key === "ArrowUp" && hpos > 0) { cmd.value = history[--hpos]; e.preventDefault(); }
      else if (e.key === "ArrowDown") { hpos = Math.min(history.length, hpos + 1); cmd.value = history[hpos] || ""; e.preventDefault(); }
    });
    const listener = (ev) => { if (ev.type === "hwmsg" && evCpcId(ev) + "/" + ev.image === key) append(ev.msg); };
    const win = WM.create({
      title: `Hercules Command - ${objName(o)}`, width: 760, height: 460, icon: ICONS.command, onClose: () => S.listeners.delete(listener),
      content: (c) => c.append(out, h("div", { style: { display: "flex", gap: "6px", alignItems: "center", paddingTop: "6px" } },
        h("label", {}, "Command:"), cmd, h("button", { class: "default", onclick: send }, "Send"), h("button", { onclick: () => win.close() }, "Close"))),
    });
    (async () => { try { await loadHw(o); } catch {} for (const m of (S.hw.get(key) || []).slice(-200)) append(m); S.listeners.add(listener); })();
  }
}

// ------------------------------------------------------------ background

// Tiled watermark text for the work and task areas, chosen when the server is
// started (--background) and overridable per browser.
const BACKGROUNDS = { zseries: "zSeries", s390: "S/390", s370: "S/370" };
let currentBackground = null;

function backgroundChoice() {
  if (S.session.mode === "hmc") return "none";  // the HMC manages several machines: no watermark
  const choice = localStorage.getItem("workplaceBackground") || S.session.background || "auto";
  if (choice !== "auto") return choice;
  const modes = S.cpcs.flatMap((c) => c.images.map((i) => i.archmode));
  if (modes.includes("z/Arch") || !modes.length) return "zseries";
  if (modes.includes("ESA/390")) return "s390";
  return "s370";
}

function watermarkUrl(text) {
  // Two copies per tile, offset like brickwork; each is centred in its own
  // half-tile and rotated about its centre so nothing crosses a tile edge.
  const t = (x, y) => `<text x="${x}" y="${y}" text-anchor="middle" dominant-baseline="middle" transform="rotate(-28 ${x} ${y})">${text}</text>`;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="140" height="104">` +
    `<g font-family="Helvetica, Arial, sans-serif" font-size="17" font-style="italic" fill="none" stroke="#c4c4c4" stroke-width="0.9">` +
    t(35, 26) + t(105, 78) + `</g></svg>`;
  return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
}

function applyBackground() {
  const choice = backgroundChoice();
  if (choice === currentBackground) return;
  currentBackground = choice;
  const img = BACKGROUNDS[choice] ? watermarkUrl(BACKGROUNDS[choice]) : "none";
  document.documentElement.style.setProperty("--watermark", img);
}

function chooseBackground() {
  const stored = localStorage.getItem("workplaceBackground") || "";
  const opts = [["", `As started (${S.session.background || "auto"})`], ["auto", "Automatic: follow the images' architecture mode"],
    ["zseries", "zSeries"], ["s390", "S/390"], ["s370", "S/370"], ["none", "None"]];
  const radios = opts.map(([v, l]) => [v, h("input", { type: "radio", name: "wpbg", value: v, checked: v === stored }), l]);
  const win = WM.create({
    title: "Workplace Background", width: 440, height: 330, icon: ICONS.views, noMin: true,
    content: (c) => c.append(
      h("fieldset", {}, h("legend", {}, "Background for this browser"),
        ...radios.map(([, r, l]) => h("div", {}, h("label", {}, r, l)))),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => {
          const v = radios.find(([, r]) => r.checked)?.[0] || "";
          if (v) localStorage.setItem("workplaceBackground", v); else localStorage.removeItem("workplaceBackground");
          currentBackground = null; render(); win.close();
        } }, "OK"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

// ------------------------------------------------- configure 3270 emulators
// HMC Operations Guide (SC28-6919): "This task configures the Hardware
// Management Console to automatically start one or more 3270 emulator sessions
// when the Hardware Management Console application starts. ... From this
// window you can add a new host address, delete an existing host address, or
// start a 3270 host emulator session.  Click OK to save your changes."

function startEmulator(e, index) {
  const key = `emu|${index}|${e.host}:${e.port}`;
  if (openConsoleWindows.has(key)) return WM.focus(openConsoleWindows.get(key));
  consoleWindow(null, "3270", key, { title: `3270 Emulator - ${e.host}${e.port === 23 ? "" : ":" + e.port}`, url: `/api/emulators/${index}/session` });
}

// The sessions marked to start do so when the HMC workplace starts (once for
// each logon in this browser).
async function autoStartEmulators() {
  if (S.session.mode !== "hmc" || S.session.soo || !can("emulators")) return;
  const flag = "emulatorsStarted:" + S.session.user;
  if (sessionStorage.getItem(flag)) return;
  sessionStorage.setItem(flag, "1");
  try {
    const r = await api("GET", "/api/emulators");
    r.emulators.forEach((e, i) => { if (e.auto) startEmulator(e, i); });
  } catch (e) { /* the task list shows the error when it is opened */ }
}

async function configureEmulators() {
  const title = "Configure 3270 Emulators";
  let saved;
  try { saved = (await api("GET", "/api/emulators")).emulators; } catch (e) { return showError(e.message, title); }
  let list = saved.map((e) => ({ ...e }));
  const name = "emu-" + Math.random().toString(36).slice(2);
  const holder = h("div", { style: { display: "flex", flexDirection: "column", flex: 1, minHeight: 0 } });
  let radios = [];
  function draw(keep = 0) {
    radios = list.map((_, i) => h("input", { type: "radio", name, checked: i === Math.min(keep, list.length - 1) }));
    const autos = list.map((e) => { const c = h("input", { type: "checkbox", checked: e.auto }); c.onchange = () => { e.auto = c.checked; }; return c; });
    holder.replaceChildren(h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
      h("thead", {}, h("tr", {}, ...["Select", "Host address", "TCP port", "Start automatically"].map((c) => h("th", {}, c)))),
      h("tbody", {}, ...(list.length ? list.map((e, i) => h("tr", { onclick: () => { radios[i].checked = true; }, ondblclick: start },
        h("td", {}, radios[i]), h("td", {}, e.host), h("td", {}, String(e.port)), h("td", {}, autos[i])))
        : [h("tr", {}, h("td", { colspan: 4 }, "No host addresses are configured. Click Add to add one."))])))));
  }
  draw();
  const err = h("div", { class: "error" });
  const win = WM.create({
    title, width: 620, height: 420, icon: ICONS.console3270,
    content: (c) => c.append(h("p", {}, "3270 emulator sessions to host operating systems. A session marked Start automatically is started when the Hardware Management Console starts."),
      holder, err,
      h("div", { class: "buttons" }, h("button", { class: "default", onclick: ok }, "OK"), h("button", { onclick: add }, "Add..."),
        h("button", { onclick: del }, "Delete"), h("button", { onclick: start }, "Start"), h("button", { onclick: () => win.close() }, "Cancel"),
        h("button", { onclick: () => messageBox("Help", "Add a host's TCP/IP address (or host name) and the TCP port of its TN3270 server (23 if not given). " +
          "Start opens a 3270 emulator session to the selected host; the Hardware Management Console is the TN3270 client. Sessions marked Start automatically " +
          "open when the console starts. Click OK to save your changes.", [["OK"]], { width: 480, height: 230 }) }, "Help"))),
  });
  const selected = () => radios.findIndex((x) => x.checked);
  function add() {
    const host = h("input", { type: "text", style: { width: "16em" } }), port = h("input", { type: "text", value: "23", style: { width: "6em" } });
    const auto = h("input", { type: "checkbox" });
    const e2 = h("div", { class: "error" });
    const dlg = WM.create({
      title: "Add Host Address", width: 440, height: 250, icon: ICONS.console3270, noMin: true,
      content: (c) => c.append(h("div", { class: "form" }, ...field("TCP/IP address", host, "or host name"), ...field("TCP port", port, "1-65535"),
        h("div", {}), h("label", {}, auto, "Start automatically")), e2, h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons" }, h("button", { class: "default", onclick: () => {
          const p = Number.parseInt(port.value.trim() || "23", 10);
          if (!host.value.trim()) return (e2.textContent = "Enter the TCP/IP address of the target system.");
          if (!(p >= 1 && p <= 65535)) return (e2.textContent = "The TCP port is 1 to 65535.");
          list.push({ host: host.value.trim(), port: p, auto: auto.checked }); draw(list.length - 1); dlg.close();
        } }, "OK"), h("button", { onclick: () => dlg.close() }, "Cancel"))),
    });
    host.focus();
  }
  function del() { const i = selected(); if (i < 0) return; list.splice(i, 1); draw(i); }
  async function save() { await api("PUT", "/api/emulators", { emulators: list }); saved = list.map((e) => ({ ...e })); }
  async function start() {
    const i = selected(); if (i < 0) return;
    // a session runs to a saved address: save first if the list was changed
    try { if (JSON.stringify(list) !== JSON.stringify(saved)) await save(); err.textContent = ""; } catch (e) { return (err.textContent = e.message); }
    startEmulator(list[i], i);
  }
  async function ok() { try { await save(); win.close(); } catch (e) { err.textContent = e.message; } }
}

// Users and Tasks: the users logged on to this console, since when and from
// where, and the task windows each has open.  A user can log off their own
// sessions; the access administrator can log off any.
async function usersAndTasks() {
  const T = "Users and Tasks";
  let data, chosen = null;
  const rows = h("tbody"), tasks = h("tbody"), err = h("div", { class: "error" });
  const fill = () => {
    if (chosen && !data.sessions.some((s) => s.id === chosen)) chosen = null;
    chosen = chosen || data.sessions.find((s) => s.current)?.id || data.sessions[0]?.id || null;
    rows.replaceChildren(...data.sessions.map((s) => h("tr", { class: s.id === chosen ? "sel" : "", onclick: () => { chosen = s.id; fill(); } },
      h("td", {}, s.user + (s.current ? " (this session)" : "")), h("td", {}, s.role), h("td", {}, fmtTime(s.since)),
      h("td", {}, fmtTime(s.last)), h("td", {}, s.address || "-"))));
    const s = data.sessions.find((x) => x.id === chosen);
    tasks.replaceChildren(...(s && s.tasks.length ? s.tasks.map((t) => h("tr", {}, h("td", {}, t)))
      : [h("tr", {}, h("td", {}, s ? "No tasks are running." : ""))]));
  };
  const load = async () => { try { data = await api("GET", "/api/users-tasks"); fill(); err.textContent = ""; } catch (e) { err.textContent = e.message; } };
  await load();
  if (!data) return showError(err.textContent, T);
  const win = WM.create({
    title: T, width: 720, height: 480, icon: ICONS.usersTasks,
    content: (c) => c.append(
      h("p", {}, "Users logged on to this console. Select a user to see the tasks it is running."),
      h("div", { class: "listbox sunken", style: { height: "150px" } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["User", "Roles", "Logged on", "Last activity", "Address"].map((x) => h("th", {}, x)))), rows)),
      h("p", {}, "Running tasks:"),
      h("div", { class: "listbox sunken", style: { height: "120px" } }, h("table", { class: "details" }, tasks)),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { onclick: logoffSession }, "Log Off"),
        h("button", { onclick: load }, "Refresh"),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  async function logoffSession() {
    const s = data.sessions.find((x) => x.id === chosen);
    if (!s) return;
    if (!(await messageBox(T, s.current ? "Log off this session?" : `Log off the session of ${s.user} logged on at ${fmtTime(s.since)}?`,
      [["Yes", true], ["No", false]]))) return;
    try {
      const r = await api("DELETE", "/api/users-tasks/" + s.id);
      if (r.self) return location.reload();
      await load();
    } catch (e) { err.textContent = e.message; }
  }
}

// Console Messenger: broadcast a message to everyone logged on to this
// console, or chat with one user.  Messages are delivered to the browsers that
// are connected; nothing is kept.
const chats = new Map();            // peer -> chat window
async function consoleMessenger() {
  const T = "Console Messenger";
  let users = [];
  try { users = [...new Set((await api("GET", "/api/users-tasks")).sessions.filter((s) => s.user !== S.session.user).map((s) => s.user))].sort(); }
  catch (e) { return showError(e.message, T); }
  let chosen = users[0] || null;
  const body = h("tbody");
  const fill = () => body.replaceChildren(...(users.length ? users.map((u) => h("tr", { class: u === chosen ? "sel" : "", onclick: () => { chosen = u; fill(); },
    ondblclick: () => chatWindow(u) }, h("td", {}, u)))
    : [h("tr", {}, h("td", {}, "No other user is logged on to this console."))]));
  fill();
  const win = WM.create({
    title: T, width: 420, height: 360, icon: ICONS.messenger,
    content: (c) => c.append(h("p", {}, "Users logged on to this console. Chat with one of them, or broadcast a message to all."),
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" }, body)),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => chosen && chatWindow(chosen) }, "Chat..."),
        h("button", { onclick: broadcast }, "Broadcast..."),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  function broadcast() {
    const text = h("textarea", { rows: 5, maxlength: 2000, style: { width: "100%" } });
    const err = h("div", { class: "error" });
    const w = WM.create({
      title: "Broadcast Message", width: 460, height: 280, icon: ICONS.messenger, noMax: true,
      content: (c) => c.append(h("p", {}, "Send this message to every user logged on to this console:"), text, err, h("div", { style: { flex: 1 } }),
        h("div", { class: "buttons right" }, h("button", { class: "default", onclick: async () => {
          try { await api("POST", "/api/messenger", { to: "*", text: text.value }); w.close(); } catch (e) { err.textContent = e.message; }
        } }, "Send"), h("button", { onclick: () => w.close() }, "Cancel"))),
    });
  }
}
function chatWindow(peer) {
  const open = chats.get(peer);
  if (open) { WM.focus(open.win); return open; }
  const log = h("div", { class: "chat-log sunken" });
  const input = h("input", { type: "text", maxlength: 2000, style: { flex: 1 } });
  const err = h("div", { class: "error" });
  const add = (from, text, time) => {
    log.append(h("div", { class: from === S.session.user ? "chat-me" : "chat-them" },
      h("span", { class: "chat-who" }, `${from} ${new Date(time * 1000).toLocaleTimeString()}`), h("div", {}, text)));
    log.scrollTop = log.scrollHeight;
  };
  const send = async () => {
    const text = input.value.trim(); if (!text) return;
    err.textContent = "";
    try { await api("POST", "/api/messenger", { to: peer, text }); input.value = ""; } catch (e) { err.textContent = e.message; }
  };
  input.addEventListener("keydown", (e) => e.key === "Enter" && send());
  const win = WM.create({
    title: `Console Messenger - ${peer}`, width: 460, height: 360, icon: ICONS.messenger,
    onClose: () => chats.delete(peer),
    content: (c) => c.append(log, err, h("div", { style: { display: "flex", gap: "6px", marginTop: "6px" } }, input,
      h("button", { class: "default", onclick: send }, "Send"))),
  });
  const chat = { win, add };
  chats.set(peer, chat);
  input.focus();
  return chat;
}
function messengerEvent(ev) {
  if (ev.to === "*") {
    if (ev.from !== S.session.user) messageBox(`Broadcast Message from ${ev.from}`, `${new Date(ev.time * 1000).toLocaleString()}\n\n${ev.text}`, [["OK", null]], { width: 460, height: 240 });
    return;
  }
  const peer = ev.from === S.session.user ? ev.to : ev.from;
  chatWindow(peer).add(ev.from, ev.text, ev.time);
}

// View Console Information: this console's code level and machine; on the
// SE, its CPC and the Hercules build; on the HMC, the SEs it manages.
async function viewConsoleInfo() {
  const T = "View Console Information";
  let i;
  try { i = await api("GET", "/api/console-info"); } catch (e) { return showError(e.message, T); }
  const rows = [["Console name", i.console_name], ["Console type", i.console_type], ["Code level", `HERC-SE ${i.version}`],
    ...(i.cpc ? [["CPC", i.cpc.name], ["Machine type", i.cpc.type], ["Model", i.cpc.model], ["Serial number", i.cpc.serial]] : []),
    ["Host name", i.host], ["Operating system", `${i.system} (${i.machine})`], ["Python", i.python], ["aiohttp", i.aiohttp],
    ["Console started", fmtTime(i.started)]];
  const extra = i.hercules
    ? [h("p", {}, "Hercules:"), h("pre", { class: "mono sunken", style: { background: "#fff", padding: "6px", margin: 0, userSelect: "text" } }, i.hercules.join("\n"))]
    : i.support_elements ? [h("p", {}, "Support Elements managed by this console:"),
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["Name", "CPC", "Address", "Status", "Code level"].map((x) => h("th", {}, x)))),
        h("tbody", {}, ...(i.support_elements.length ? i.support_elements.map((s) => h("tr", {}, h("td", {}, s.name), h("td", {}, s.cpc), h("td", {}, s.url),
          h("td", {}, s.communicating ? "Communicating" : "No communication"), h("td", {}, s.version || "-")))
          : [h("tr", {}, h("td", { colspan: 5 }, "None defined."))]))))] : [];
  const win = WM.create({
    title: T, width: 620, height: i.hercules ? 520 : 480, icon: ICONS.consoleInfo,
    content: (c) => c.append(kv(rows), ...extra, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
}

// Network Diagnostic Information: ping another host, and this console's
// interfaces, addresses, routes, ARP cache and TCP connections.
async function networkDiag() {
  const T = "Network Diagnostic Information";
  const table = (cols, rows) => h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
    h("thead", {}, h("tr", {}, ...cols.map(([t]) => h("th", {}, t)))),
    h("tbody", {}, ...(rows.length ? rows.map((r) => h("tr", {}, ...cols.map(([, k]) => h("td", {}, String(r[k] ?? "")))))
      : [h("tr", {}, h("td", { colspan: cols.length }, "None."))]))));
  const pages = { interfaces: h("div", { class: "nd-page" }), routes: h("div", { class: "nd-page" }), arp: h("div", { class: "nd-page" }), tcp: h("div", { class: "nd-page" }) };
  const kb = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : n >= 1024 ? `${(n / 1024).toFixed(1)} KB` : `${n} B`);
  const fill = async () => {
    let i;
    try { i = await api("GET", "/api/network-diag"); } catch (e) { return showError(e.message, T); }
    const addrs = (n) => i.addresses.filter((a) => a.interface === n).map((a) => a.address).join(", ") || "-";
    pages.interfaces.replaceChildren(table([["Interface", "name"], ["State", "state"], ["Addresses", "addr"], ["MAC address", "mac"], ["MTU", "mtu"],
      ["Received", "rx"], ["Sent", "tx"], ["Errors", "err"]],
      i.interfaces.map((x) => ({ ...x, addr: addrs(x.name), rx: `${kb(x.rx_bytes)} (${x.rx_packets})`, tx: `${kb(x.tx_bytes)} (${x.tx_packets})`, err: x.rx_errors + x.tx_errors }))));
    pages.routes.replaceChildren(table([["Destination", "destination"], ["Gateway", "gateway"], ["Interface", "interface"], ["Metric", "metric"]], i.routes));
    pages.arp.replaceChildren(table([["IP address", "address"], ["MAC address", "mac"], ["Interface", "interface"], ["State", "state"]], i.arp));
    pages.tcp.replaceChildren(table([["Local address", "local"], ["Remote address", "remote"], ["State", "state"]], i.tcp));
    host.textContent = `Host name: ${i.host}`;
  };
  const target = h("input", { type: "text", maxlength: 253, style: { width: "220px" } });
  const port = h("input", { type: "text", maxlength: 5, style: { width: "60px" }, placeholder: "" });
  const out = h("pre", { class: "mono sunken", style: { flex: 1, background: "#fff", padding: "6px", margin: 0, overflow: "auto", userSelect: "text" } });
  const pingBtn = h("button", { class: "default" }, "Ping");
  const doPing = async () => {
    if (!target.value.trim()) return;
    pingBtn.disabled = true; out.textContent = `Pinging ${target.value.trim()}...`;
    try { out.textContent = (await api("POST", "/api/network-diag/ping", { host: target.value.trim(), port: port.value.trim() })).output; }
    catch (e) { out.textContent = e.message; }
    pingBtn.disabled = false;
  };
  pingBtn.onclick = doPing;
  target.addEventListener("keydown", (e) => e.key === "Enter" && doPing());
  const pingPage = h("div", { class: "nd-page" },
    h("div", { style: { display: "flex", gap: "8px", alignItems: "center", marginBottom: "6px" } },
      h("label", {}, "Host name or IP address: "), target, h("label", {}, "TCP port: "), port, pingBtn),
    h("p", { class: "hint", style: { margin: "0 0 6px" } }, "Leave the port empty to send ICMP echo requests; give one to time TCP connections to it."),
    out);
  const host = h("p", { style: { margin: "0 0 6px" } });
  const nb = notebook([{ title: "Ping", tab: "Ping", el: pingPage }, { title: "Interfaces and addresses", tab: "Interfaces", el: pages.interfaces },
    { title: "Routing table", tab: "Routes", el: pages.routes }, { title: "ARP cache", tab: "ARP", el: pages.arp },
    { title: "TCP connections", tab: "TCP/IP", el: pages.tcp }]);
  const win = WM.create({
    title: T, width: 800, height: 520, icon: ICONS.netDiag,
    content: (c) => c.append(host, nb.el, h("div", { class: "buttons right" },
      h("button", { onclick: fill }, "Refresh"), h("button", { onclick: () => win.close() }, "Close"))),
  });
  target.focus();
  fill();
}

// ------------------------------------------------------------ console actions

function consoleActions() {
  const se = S.session.mode === "se";
  const a = [
    ["View Console Events", ICONS.events, viewEvents],
    ["User Settings", ICONS.usersettings, userSettings],
  ];
  if (can("users_tasks")) a.push(["Users and Tasks", ICONS.usersTasks, usersAndTasks]);
  if (can("welcome_text")) a.push(["Create Welcome Text", ICONS.welcome, createWelcomeText]);
  if (can("messenger")) a.push(["Console Messenger", ICONS.messenger, consoleMessenger]);
  if (can("console_info")) a.push(["View Console Information", ICONS.consoleInfo, viewConsoleInfo]);
  if (can("network_diag")) a.push(["Network Diagnostic Information", ICONS.netDiag, networkDiag]);
  if (can("security_log")) a.push(["View Security Logs", ICONS.securityLog, viewSecurityLogs]);
  if (can("whats_new")) a.push(["Tip of the Day", ICONS.tip, () => tipOfTheDay(false)], ["What's New", ICONS.whatsNew, whatsNew]);
  if (!S.session.soo) a.push(["Change Password", ICONS.key, changePassword]);
  if (can("user_profiles")) a.push(["User Profiles", ICONS.users, users]);
  if (can("password_profiles")) a.push(["Password Profiles", ICONS.passwordRules, passwordProfiles]);
  if (can("console_defaults")) a.push(["Console Default User Settings", ICONS.usersettings, consoleDefaultSettings]);
  if (settingsActions().length) a.push([settingsFolderName(), ICONS.settings, () => { S.consoleFolder = "settings"; render(); }]);
  if (se && can("api_settings")) a.push(["SE API Token", ICONS.key, seToken]);
  if (!se && can("api_settings")) a.push(["Customize API Settings", ICONS.key, customizeApiSettings]);
  if (!se && can("backup_console")) a.push(["Backup Critical Console Data", ICONS.backup, () => backupWindow(null, false)]);
  if (!se && can("shared_dasd") && !hiddenTask("shared_dasd")) a.push(["Shared DASD Server", ICONS.sharedDasd, sharedDasdServer]);
  if (!se && can("ctc_connections")) a.push(["CTC Connections", ICONS.ctc, ctcConnections]);
  if (!se && (can("storage_systems") || can("tape_libraries")) && !(hiddenTask("storage_systems") && hiddenTask("tape_libraries")))
    a.push(["I/O Subsystems", ICONS.storageSys, ioSubsystems]);
  if (!se && !S.session.soo && can("emulators")) a.push(["Configure 3270 Emulators", ICONS.console3270, configureEmulators]);
  a.push(["Logoff", ICONS.logoff, logoff]);
  return sortActions(a);
}
const settingsFolderName = () => (S.session.mode === "se" ? "Support Element Settings" : "Hardware Management Console Settings");
function settingsActions() {
  const a = can("object_locking") ? [["Object Locking Settings", ICONS.locking, lockingSettings]] : [];
  if (S.session.mode === "se") a.push(["Workplace Background", ICONS.views, chooseBackground]);
  return sortActions(a);
}
// Style Settings: console actions in their default order or by name.
function sortActions(a) {
  return setting("sort", "default") === "name" ? a.slice().sort((x, y) => x[0].localeCompare(y[0])) : a;
}

// User Settings: Controls, Classic Style and Colors pages.  Settings belong to
// the user and are kept by the console.
function userSettings() {
  const single = h("input", { type: "checkbox", checked: singleSelect() });
  const hover = h("input", { type: "checkbox", checked: setting("hover", false) });
  const sortDefault = h("input", { type: "radio", name: "us-sort", checked: setting("sort", "default") !== "name" });
  const sortName = h("input", { type: "radio", name: "us-sort", checked: setting("sort", "default") === "name" });
  const gray = h("input", { type: "checkbox", checked: setting("gray", false) });
  const tree = h("input", { type: "radio", name: "us-style", checked: uiStyle() === "tree" });
  const classic = h("input", { type: "radio", name: "us-style", checked: uiStyle() !== "tree" });
  const pad = h("input", { type: "checkbox", checked: setting("treePad", {}).hidden !== true });
  const c = colors();
  const pick = (v) => h("input", { type: "color", value: v });
  const main = { good: pick(c.good), bad: pick(c.bad), hw: pick(c.hw), os: pick(c.os) };
  const allStatuses = [...new Set([...CPC_STATUSES, ...IMAGE_STATUSES, ...CP_STATUSES, ...CHPID_STATUSES])].filter((s) => s !== "Operating");
  const sc = Object.fromEntries(allStatuses.map((s) => [s, pick((S.settings.statusColors || {})[s] || STATUS_COLORS[s] || c.bad)]));
  const nb = notebook([
    { title: "Controls", tab: "Controls", el: h("div", {},
      h("div", {}, h("label", {}, single, "Single object selection")),
      h("p", { class: "hint" }, "When this is not checked, clicking objects adds them to the selection, and Select all is available on the work area's pop-up menu."),
      h("div", {}, h("label", {}, hover, "Show hover help")),
      h("p", { class: "hint" }, "Hover help is a short description shown when the pointer rests on an icon for a few seconds.")) },
    consoleStyle().allow ? { title: "UI Style", tab: "UI Style", el: h("div", {},
      h("fieldset", {}, h("legend", {}, "User interface style"),
        h("div", {}, h("label", {}, tree, "Tree style")),
        h("div", {}, h("label", {}, classic, "Classic style"))),
      h("p", { class: "hint" }, "The tree style has a navigation pane of your systems and the console's tasks, a work pane with a table of the selected resources, and a tasks pad of the tasks for the objects you select. The classic style has the Views, work and tasks areas."),
      h("div", {}, h("label", {}, pad, "Show the tasks pad (tree style)"))) } : null,
    { title: "Classic Style", tab: "Classic Style", el: h("div", {},
      h("fieldset", {}, h("legend", {}, "Console actions order"),
        h("div", {}, h("label", {}, sortDefault, "Default order")),
        h("div", {}, h("label", {}, sortName, "Ascending order by name"))),
      h("p", { class: "hint" }, "The same choice is on the work area's pop-up menu under Style Settings.")) },
    { title: "Colors", tab: "Colors", el: h("div", {},
      h("div", { class: "form" },
        ...field("Acceptable status (Views area)", main.good), ...field("Exceptions (Views area, groups)", main.bad),
        ...field("Hardware messages", main.hw), ...field("Operating system messages", main.os)),
      h("fieldset", {}, h("legend", {}, "Unacceptable status colors"),
        h("div", { class: "form" }, ...allStatuses.flatMap((s) => field(s, sc[s])))),
      h("div", {}, h("label", {}, gray, "Use gray patterns instead of colors")),
      h("div", { class: "buttons" }, h("button", { onclick: () => {
        for (const [k, el] of Object.entries(main)) el.value = DEFAULT_COLORS[k];
        for (const s of allStatuses) sc[s].value = STATUS_COLORS[s] || DEFAULT_COLORS.bad;
        gray.checked = false;
      } }, "Default colors"))) },
  ]);
  const apply = () => {
    Object.assign(S.settings, {
      single: single.checked, hover: hover.checked, sort: sortName.checked ? "name" : "default", gray: gray.checked,
      colors: Object.fromEntries(Object.entries(main).map(([k, el]) => [k, el.value])),
      statusColors: Object.fromEntries(allStatuses.map((s) => [s, sc[s].value])),
    });
    if (single.checked && S.sel.size > 1) S.sel.clear();
    S.settings.treePad = Object.assign({}, setting("treePad", {}), { hidden: !pad.checked });
    const before = uiStyle();
    if (consoleStyle().allow) S.settings.style = tree.checked ? "tree" : "classic";
    const changed = uiStyle() !== before;
    saveSettings();
    if (changed) rebuildWorkplace(); else render();
  };
  const win = WM.create({
    title: "User Settings", width: 600, height: 520, icon: ICONS.usersettings,
    content: (cl) => cl.append(nb.el, h("div", { class: "buttons right" },
      h("button", { class: "default", onclick: () => { apply(); win.close(); } }, "OK"),
      h("button", { onclick: apply }, "Apply"),
      h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

// Customize API Settings (HMC): the Web Services API (HMC 2.14.1, API version
// 2.37) on its HTTPS port, the client addresses that may connect, and the
// users who may use it.
async function customizeApiSettings() {
  const T = "Customize API Settings";
  let r;
  try { r = await api("GET", "/api/ws-api-settings"); } catch (e) { return showError(e.message, T); }
  const enable = h("input", { type: "checkbox", checked: r.enabled });
  const anyAddr = h("input", { type: "radio", name: "wsapi-addr", checked: !r.addresses.length });
  const someAddr = h("input", { type: "radio", name: "wsapi-addr", checked: !!r.addresses.length });
  const addrs = h("textarea", { rows: 4, style: { width: "100%" }, placeholder: "One address or network per line, e.g. 10.1.2.3 or 10.1.0.0/16" });
  addrs.value = r.addresses.join("\n");
  const boxes = r.all_users.map((u) => [u, h("input", { type: "checkbox", checked: r.users.includes(u) })]);
  const state = h("p", { class: "hint" });
  const show = (x) => state.replaceChildren(x.running ? `Running: HTTPS on port ${x.port}, ${x.sessions.length} API session(s).`
    : x.enabled ? `Not running: ${x.error || "see the console's hardware messages"}` : `Disabled. When enabled, the API listens on HTTPS port ${x.port}.`);
  show(r);
  const nb = notebook([
    { title: "Web Services", tab: "Web Services", el: h("div", {},
      h("div", {}, h("label", {}, enable, "Enable the Web Services API")),
      h("p", { class: "hint" }, "Programs manage the HMC's CPCs and partitions through the HMC Web Services API (as described for HMC 2.14.1, API version 2.37): " +
        "logon sessions, CPC and partition properties, activation profiles, Activate, Deactivate, Load, Start, Stop, the resets and PSW Restart as jobs, " +
        "and operating system commands and messages. It uses HTTPS; without a certificate of your own (--ws-api-cert), the HMC makes a self-signed one."),
      state) },
    { title: "Connection Rules", tab: "Connections", el: h("div", {},
      h("div", {}, h("label", {}, anyAddr, "Accept connections from any address")),
      h("div", {}, h("label", {}, someAddr, "Accept connections only from these addresses:")), addrs) },
    { title: "User Access Administration", tab: "User Access", el: h("div", {},
      h("p", {}, "Users allowed to use the Web Services API. What each may do is set by its user roles, as for its tasks on the console."),
      h("div", { class: "listbox sunken", style: { padding: "4px" } }, ...boxes.map(([u, b]) => h("div", {}, h("label", {}, b, u))))) },
  ]);
  const save = async () => {
    try {
      const x = await api("PUT", "/api/ws-api-settings", { enabled: enable.checked, users: boxes.filter(([, b]) => b.checked).map(([u]) => u),
        addresses: someAddr.checked ? addrs.value.split(/[\s,]+/).filter(Boolean) : [] });
      show(x);
      return true;
    } catch (e) { showError(e.message, T); return false; }
  };
  const win = WM.create({
    title: T, width: 620, height: 470, icon: ICONS.key,
    content: (c) => c.append(nb.el, h("div", { class: "buttons right" },
      h("button", { class: "default", onclick: async () => { if (await save()) win.close(); } }, "OK"),
      h("button", { onclick: save }, "Apply"),
      h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

// Console Default User Settings (Access Administrator), UI Style page: the
// style users get unless they choose their own, and whether they may.
function consoleDefaultSettings() {
  const c = consoleStyle();
  const io = Object.assign({ storage_systems: true, tape_libraries: true, media_library: true, shared_dasd: true }, S.session.io_menus || {});
  const box = (k) => h("input", { type: "checkbox", checked: io[k] });
  const ioBox = { storage_systems: box("storage_systems"), tape_libraries: box("tape_libraries"), media_library: box("media_library"), shared_dasd: box("shared_dasd") };
  const preset = (central, original) => () => {
    ioBox.storage_systems.checked = ioBox.tape_libraries.checked = central;
    ioBox.media_library.checked = ioBox.shared_dasd.checked = original;
  };
  const allow = h("input", { type: "checkbox", checked: c.allow });
  const tree = h("input", { type: "radio", name: "cd-style", checked: c.default === "tree" });
  const classic = h("input", { type: "radio", name: "cd-style", checked: c.default !== "tree" });
  const save = async () => {
    try {
      const before = uiStyle();
      S.session.ui_style = await api("PUT", "/api/ui-style", { default: tree.checked ? "tree" : "classic", allow: allow.checked });
      const r = await api("PUT", "/api/io-menus", Object.fromEntries(Object.entries(ioBox).map(([k, b]) => [k, b.checked])));
      S.session.io_menus = r.io_menus; S.session.hidden_tasks = r.hidden_tasks;
      rebuildWorkplace();
      return true;
    } catch (e) { showError(e.message, "Console Default User Settings"); return false; }
  };
  const nb = notebook([{ title: "UI Style", tab: "UI Style", el: h("div", {},
    h("div", {}, h("label", {}, allow, "Allow user to change the UI style")),
    h("p", { class: "hint" }, "When this is checked, User Settings has a UI Style page where each user chooses the tree or the classic style. When it is not, every user has the default style."),
    h("fieldset", {}, h("legend", {}, "Default UI style"),
      h("div", {}, h("label", {}, tree, "Tree style")),
      h("div", {}, h("label", {}, classic, "Classic style"))),
    h("p", { class: "hint" }, "The style of users who have not chosen one. Users who chose a style keep it while they are allowed to change it.")) },
  { title: "I/O Menus", tab: "I/O Menus", el: h("div", {},
    h("p", {}, "Partitions can get their DASD and tapes in two ways: from central storage subsystems (a storage console's storage systems, a tape library), or in the original, distributed way (each CPC's media library and device map, Shared I/O, the HMC's Shared DASD Server). Show the menus of the way this installation uses."),
    h("div", { class: "buttons" }, h("button", { onclick: preset(false, true) }, "Distributed"), h("button", { onclick: preset(true, false) }, "Central subsystems"), h("button", { onclick: preset(true, true) }, "Both")),
    h("fieldset", {}, h("legend", {}, "Central storage subsystems (Hercules extension)"),
      h("div", {}, h("label", {}, ioBox.storage_systems, "Storage Systems (DS8884, ESS 2105, RAMAC 2)")),
      h("div", {}, h("label", {}, ioBox.tape_libraries, "Tape Libraries (TS7700)"))),
    h("fieldset", {}, h("legend", {}, "Original, distributed menus"),
      h("div", {}, h("label", {}, ioBox.media_library, "Media Library")),
      h("div", {}, h("label", {}, ioBox.shared_dasd, "Shared I/O and Shared DASD Server"))),
    h("p", { class: "hint" }, "This only shows or hides the menus, for every user of this console: what is defined keeps working (storage systems stay attached, device files stay in the profiles, Mount Media and Load from Removable Media keep using the media library).")) }]);
  const win = WM.create({
    title: "Console Default User Settings", width: 600, height: 470, icon: ICONS.usersettings,
    content: (cl) => cl.append(nb.el, h("div", { class: "buttons right" },
      h("button", { class: "default", onclick: async () => { if (await save()) win.close(); } }, "OK"),
      h("button", { onclick: save }, "Apply"),
      h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

function lockingSettings() {
  const auto = h("input", { type: "checkbox", checked: !!S.settings.autoLock });
  const re = h("input", { type: "checkbox", checked: !!S.settings.relock });
  const win = WM.create({
    title: "Object Locking Settings", width: 520, height: 280, icon: ICONS.locking,
    content: (c) => c.append(
      h("p", {}, "Locked objects show a small lock, and disruptive tasks (such as Activate, Load and the resets) cannot be performed on them from your workplace. These settings are yours alone."),
      h("div", {}, h("label", {}, auto, "Automatically lock all managed objects")),
      h("div", {}, h("label", {}, re, "Relock after a task has been run")),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => {
          if (auto.checked && !S.settings.autoLock) S.settings.locks = {};   // lock everything now
          S.settings.autoLock = auto.checked; S.settings.relock = re.checked;
          saveSettings(); render(); win.close();
        } }, "OK"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

// Grouping (HMC): user-defined groups of CPCs and images.
function groupingTask(sel) {
  const targets = sel.filter(LOCKABLE);
  let chosen = null;
  const list = h("tbody");
  const name = h("input", { type: "text", maxlength: 32 });
  const fill = () => list.replaceChildren(...Object.keys(S.groups).sort().map((g) => {
    const tr = h("tr", { class: g === chosen ? "sel" : "", onclick: () => { chosen = g; fill(); } },
      h("td", {}, g), h("td", {}, String(S.groups[g].length)),
      h("td", {}, targets.filter((o) => S.groups[g].includes(objKey(o))).length + " of " + targets.length));
    return tr;
  }));
  const save = async (groups) => {
    try { await api("PUT", "/api/groups", groups); S.groups = groups; fill(); render(); }
    catch (e) { showError(e.message, "Grouping"); }
  };
  const need = () => { if (!chosen) { showError("Select a group first.", "Grouping"); return false; } return true; };
  const win = WM.create({
    title: "Manage Groups", width: 620, height: 440, icon: ICONS.grouping,
    content: (c) => c.append(
      h("p", {}, `Selected objects: ${targets.map(objName).join(", ") || "none"}`),
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, h("th", {}, "Group"), h("th", {}, "Objects"), h("th", {}, "Selected objects in it"))), list)),
      h("div", { class: "form" }, ...field("New group name", name)),
      h("div", { class: "buttons" },
        h("button", { onclick: () => {
          const n = name.value.trim();
          if (!n) return showError("Type a name for the new group.", "Grouping");
          if (S.groups[n]) return showError(`A group named ${n} already exists.`, "Grouping");
          chosen = n; name.value = "";
          save(Object.assign({}, S.groups, { [n]: targets.map(objKey) }));
        } }, "Create New Group"),
        h("button", { onclick: () => { if (need()) save(Object.assign({}, S.groups, { [chosen]: [...new Set([...S.groups[chosen], ...targets.map(objKey)])] })); } }, "Add to Group"),
        h("button", { onclick: () => { if (need()) save(Object.assign({}, S.groups, { [chosen]: S.groups[chosen].filter((k) => !targets.some((o) => objKey(o) === k)) })); } }, "Remove from Group"),
        h("button", { onclick: async () => {
          if (!need()) return;
          if (!(await messageBox("Remove Group", `Remove the group ${chosen}? The objects in it are not changed.`, [["Yes", true], ["No", false]]))) return;
          const g = Object.assign({}, S.groups); delete g[chosen]; chosen = null; save(g);
        } }, "Remove Group"),
        h("button", { class: "default", onclick: () => win.close() }, "Close"))),
  });
  fill();
}

// Tip of the Day: a tip at logon (unless turned off) and from Console Actions.
const TIPS = [
  "Double-click a view in the Views area to change what the work area shows, or select it and press Enter.",
  "Drag objects from the work area onto a task in the Tasks area to start the task on all of them.",
  "Right-click an object for its details, a lock toggle and its task lists; right-click the work area to select or lock everything.",
  "The task ring arrows at the bottom of the Tasks area step through the task lists.",
  "Press Ctrl+Esc, or choose Window List from any window's system menu, to see every open window, minimized and hidden ones too.",
  "User Settings (Console Actions) turns single object selection and hover help on or off, and sets the status colours or gray patterns.",
  "Lock an object (Toggle lock, or Lock out disruptive tasks in its Details) so Activate, Deactivate, Load and the resets cannot be performed on it by mistake.",
  "Set an object's acceptable status in its Details; Save as default applies it to every object of its kind.",
  "The Exceptions view lists the objects whose status is not acceptable. The Views area turns red when a new exception appears.",
  "Drag Help onto any icon to read about that object or task.",
  "Books holds this console's guide and the Hercules manuals installed with it.",
  "On the HMC, Single Object Operations opens the CPC's Support Element workplace in a window, with your HMC user roles.",
  "Customize Scheduled Operations activates or deactivates a CPC at a set time, once or repeated.",
  "Export/Import Profile Data saves a CPC's activation profiles to the SE's hard drive or a file, to restore them later or copy them to another CPC.",
  "Users and Tasks shows who is logged on to this console, from where, and which task windows each has open.",
  "Console Messenger chats with another user logged on to the same console, or broadcasts a message to all of them.",
  "Network Diagnostic Information pings another host and shows this console's interfaces, routes and connections.",
  "Mount Media mounts a tape or disk from the media library on a running image; upload files to the library by dragging them onto it.",
  "System Activity and the Monitors Dashboard show each image's processor use and channel activity as it happens.",
  "Closing the workplace window logs off, the same as Logoff in Console Actions.",
];
function tipOfTheDay(atLogon) {
  if (WM.windows && [...WM.windows].some((w) => w.title === "Tip of the Day")) return;
  let n = Math.floor(Date.now() / 86400000) % TIPS.length;
  const text = h("p", { class: "tip-text" });
  const num = h("span", { class: "hint" });
  const show = () => { text.textContent = TIPS[n]; num.textContent = `Tip ${n + 1} of ${TIPS.length}`; };
  const again = h("input", { type: "checkbox", id: "tip-again" });
  again.checked = setting("tips", true);
  again.onchange = () => { S.settings.tips = again.checked; saveSettings(); };
  const win = WM.create({
    title: "Tip of the Day", width: 480, height: 280, icon: ICONS.tip,
    content: (c) => c.append(
      h("div", { style: { display: "flex", gap: "12px", flex: 1 } }, h("div", { class: "tip-icon", html: ICONS.tip }),
        h("div", { style: { flex: 1 } }, h("p", { style: { fontWeight: "bold", margin: "0 0 8px" } }, "Did you know..."), text, num)),
      h("div", { style: { display: "flex", alignItems: "center", gap: "6px" } }, again, h("label", { for: "tip-again" }, "Show tips at logon")),
      h("div", { class: "buttons right" },
        h("button", { onclick: () => { n = (n + TIPS.length - 1) % TIPS.length; show(); } }, "Previous Tip"),
        h("button", { onclick: () => { n = (n + 1) % TIPS.length; show(); } }, "Next Tip"),
        h("button", { class: "default", onclick: () => win.close() }, "Close"))),
  });
  show();
}

// What's New: the changes in this console's version, from CHANGES.md.
async function whatsNew() {
  const T = "What's New";
  let r;
  try { r = await api("GET", "/api/whats-new"); } catch (e) { return showError(e.message, T); }
  const rel = r.releases.find((x) => x.version.split(" ")[0] === r.version) || r.releases[0];
  const body = rel
    ? rel.groups.flatMap((g) => [g.title ? h("h4", { class: "wn-head" }, g.title) : null, h("ul", { class: "wn-list" }, ...g.items.map((i) => h("li", {}, i)))]).filter(Boolean)
    : [h("p", {}, "No list of changes is installed with this console.")];
  const win = WM.create({
    title: T, width: 640, height: 500, icon: ICONS.whatsNew,
    content: (c) => c.append(h("p", { style: { margin: "0 0 6px" } }, `New in HERC-SE ${r.version}:`),
      h("div", { class: "listbox sunken wn-body" }, ...body),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: () => win.close() }, "OK"))),
  });
}

// View Security Logs: logons, failed logons and security changes on this
// console, kept apart from the other console events.
async function viewSecurityLogs() {
  const T = "View Security Logs";
  const KINDS = [["", "All security events"], ["logon", "Logons"], ["logon_failed", "Failed logons"], ["logoff", "Logoffs"],
    ["user", "User profile changes"], ["password", "Password changes"], ["authorization", "Refused requests"], ["setting", "Security settings"]];
  const kindName = { logon: "Logon", logon_failed: "Failed logon", logoff: "Logoff", user: "User profile", password: "Password",
    authorization: "Refused request", setting: "Security setting" };
  const show = h("select", {}, ...KINDS.map(([v, t]) => h("option", { value: v }, t)));
  const find = h("input", { type: "text", maxlength: 60, style: { width: "160px" } });
  const body = h("tbody"), count = h("span");
  let log = [];
  const fill = () => {
    const q = find.value.trim().toLowerCase();
    const rows = log.filter((e) => (!show.value || e.kind === show.value)
      && (!q || [e.user, e.text, e.address].some((x) => String(x || "").toLowerCase().includes(q)))).reverse();
    body.replaceChildren(...(rows.length ? rows.map((e) => h("tr", { class: e.kind === "logon_failed" || e.kind === "authorization" ? "sec-bad" : "" },
      h("td", {}, fmtTime(e.time)), h("td", {}, e.user), h("td", {}, kindName[e.kind] || e.kind), h("td", {}, e.address || "-"), h("td", {}, e.text)))
      : [h("tr", {}, h("td", { colspan: 5 }, "No security events."))]));
    count.textContent = `${rows.length} of ${log.length} events`;
  };
  const load = async () => {
    try { log = await api("GET", "/api/security-log"); } catch (e) { return showError(e.message, T); }
    fill();
  };
  show.onchange = fill; find.oninput = fill;
  const win = WM.create({
    title: T, width: 820, height: 480, icon: ICONS.securityLog,
    content: (c) => c.append(
      h("div", { style: { display: "flex", gap: "8px", alignItems: "center", marginBottom: "6px" } },
        h("label", {}, "Show: "), show, h("label", {}, "Find: "), find, h("span", { style: { flex: 1 } }), count),
      h("div", { class: "listbox sunken", style: { flex: 1 } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, ...["Date / Time", "User", "Event type", "Address", "Event"].map((x) => h("th", {}, x)))), body)),
      h("div", { class: "buttons right" }, h("button", { onclick: load }, "Refresh"), h("button", { class: "default", onclick: () => win.close() }, "Close"))),
  });
  load();
}

async function viewEvents() {
  try {
    const ev = await api("GET", "/api/console-events");
    const win = WM.create({
      title: "View Console Events", width: 640, height: 400, icon: ICONS.events,
      content: (c) => c.append(h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("tr", {}, h("th", {}, "Date / Time"), h("th", {}, "User"), h("th", {}, "Event")),
        ev.slice().reverse().map((e) => h("tr", {}, h("td", {}, fmtTime(e.time)), h("td", {}, e.user), h("td", {}, e.text))))),
        h("div", { class: "buttons right" }, h("button", { onclick: () => win.close() }, "Close"))),
    });
  } catch (e) { showError(e.message); }
}

function addObject() {
  const name = h("input", { id: "ao-name", type: "text", maxlength: 16 });
  const url = h("input", { id: "ao-url", type: "text", value: "http://", style: { width: "100%" } });
  const token = h("input", { id: "ao-token", type: "password", style: { width: "100%" } });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: "Add Object Definition", width: 560, height: 300, icon: ICONS.addobj,
    content: (c) => c.append(
      h("p", {}, "Define a CPC by the address of its Support Element. A HERC-SE Support Element shows its API token under Console Actions > SE API Token; a Ferrite SE keeps it in the file se.token of the CPC's directory (leave it blank for a Ferrite SE that has none)."),
      h("div", { class: "form" }, ...field("SE address", url, ""), ...field("API token", token), ...field("Name (optional)", name)),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: go }, "Add"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function go() {
    err.textContent = "Contacting the Support Element...";
    try {
      const r = await api("POST", "/api/se-definitions", { url: url.value, token: token.value, name: name.value });
      win.close();
      messageBox("Add Object Definition", `CPC ${r.cpc || ""} was added.`);
      refreshCpcs();
    } catch (e) { err.textContent = e.message; }
  }
}

// Change Object Definition: a defined CPC's SE address, API token or name.
async function changeObject(defId, onDone) {
  const T = "Change Object Definition";
  let d;
  try { d = (await api("GET", "/api/se-definitions")).find((x) => x.id === defId); } catch (e) { return showError(e.message, T); }
  if (!d) return showError("The CPC's object definition was not found.", T);
  const name = h("input", { type: "text", value: d.name, maxlength: 16 });
  const url = h("input", { type: "text", value: d.url, style: { width: "100%" } });
  const token = h("input", { type: "password", placeholder: "(unchanged)", style: { width: "100%" } });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: `${T} - ${d.cpc_name || d.name}`, width: 560, height: 330, icon: ICONS.changeobj,
    content: (c) => c.append(
      kv([["CPC", d.cpc_name || "-"], ["Status", d.reachable ? "Communicating" : "No communication" + (d.error ? `: ${d.error}` : "")]]),
      h("p", {}, "Change the address or API token of the CPC's Support Element, or the name it is shown by. The new address must reach the same CPC; leave the API token blank to keep it."),
      h("div", { class: "form" }, ...field("SE address", url), ...field("API token", token), ...field("Name", name)),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: go }, "Change"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  async function go() {
    err.textContent = url.value.trim().replace(/\/$/, "") !== d.url || token.value ? "Contacting the Support Element..." : "";
    try {
      const r = await api("PUT", "/api/se-definitions/" + d.id, { url: url.value, token: token.value, name: name.value });
      win.close();
      messageBox(T, r.changed.length ? `The object definition of ${d.cpc_name || d.name} was changed: ${r.changed.join(", ")}.` : "Nothing was changed.");
      refreshCpcs(); if (onDone) onDone();
    } catch (e) { err.textContent = e.message; }
  }
}
async function objectDefs() {
  let defs;
  try { defs = await api("GET", "/api/se-definitions"); } catch (e) { return showError(e.message); }
  let chosen = null;
  const body = h("tbody");
  const fill = () => body.replaceChildren(...defs.map((d) => {
    const tr = h("tr", { onclick: () => { chosen = d; body.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel")); tr.classList.add("sel"); } },
      h("td", {}, d.name), h("td", {}, d.cpc_name), h("td", {}, d.url), h("td", {}, d.reachable ? "Communicating" : "No communication" + (d.error ? `: ${d.error}` : "")));
    return tr;
  }));
  const win = WM.create({
    title: "Object Definitions", width: 700, height: 360, icon: ICONS.removeobj,
    content: (c) => c.append(h("div", { class: "listbox sunken" }, h("table", { class: "details" },
      h("thead", {}, h("tr", {}, h("th", {}, "Name"), h("th", {}, "CPC"), h("th", {}, "SE address"), h("th", {}, "Status"))), body)),
      h("div", { class: "buttons right" },
        can("change_object") ? h("button", { onclick: () => chosen && changeObject(chosen.id, async () => { defs = await api("GET", "/api/se-definitions"); chosen = null; fill(); }) }, "Change...") : null,
        h("button", { onclick: async () => {
          if (!chosen) return;
          if (!(await messageBox("Remove Object Definition", `Remove ${chosen.name} (${chosen.url}) from this HMC? The CPC keeps running.`, [["Yes", true], ["No", false]]))) return;
          try { await api("DELETE", "/api/se-definitions/" + chosen.id); defs = defs.filter((d) => d !== chosen); chosen = null; fill(); refreshCpcs(); }
          catch (e) { showError(e.message); }
        } }, "Remove"),
        h("button", { onclick: () => win.close() }, "Close"))),
  });
  fill();
}

async function seToken() {
  let tok;
  try { tok = (await api("GET", "/api/se/token")).api_token; } catch (e) { return showError(e.message, "SE API Token"); }
  const field_ = h("input", { type: "text", value: tok, readonly: true, style: { width: "100%" }, class: "mono" });
  const win = WM.create({
    title: "SE API Token", width: 560, height: 230, icon: ICONS.key,
    content: (c) => c.append(h("p", {}, "An HMC uses this token to manage this CPC (Add Object Definition). Keep it secret."), field_,
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { onclick: () => { field_.select(); navigator.clipboard?.writeText(field_.value); } }, "Copy"),
        h("button", { onclick: async () => {
          if (!(await messageBox("New Token", "Generate a new token? HMCs using the old token lose contact until they are given the new one.", [["Yes", true], ["No", false]]))) return;
          try { field_.value = (await api("POST", "/api/se/token")).api_token; } catch (e) { showError(e.message); }
        } }, "Generate New"),
        h("button", { class: "default", onclick: () => win.close() }, "Close"))),
  });
}

// User Profiles (access administrator): user IDs and the user roles each holds.
async function users() {
  let data;
  try { data = await api("GET", "/api/users"); } catch (e) { return showError(e.message, "User Profiles"); }
  const roleName = Object.fromEntries(data.roles.map((r) => [r.id, r.name]));
  const body = h("tbody");
  const uid = h("input", { id: "us-id", type: "text", maxlength: 16 });
  const pw = h("input", { id: "us-pw", type: "password" });
  const boxes = data.roles.map((r) => [r.id, h("input", { type: "checkbox", id: "us-role-" + r.id })]);
  const rule = h("select", { id: "us-rule" });
  const DEFAULT_IDS = ["OPERATOR", "ADVANCED", "SYSPROG", "ACSADMIN", "SERVICE"];
  const setRules = () => rule.replaceChildren(...data.password_rules.map((r) => h("option", { value: r }, r)));
  const syncRule = () => { const ex = DEFAULT_IDS.includes(uid.value.trim().toUpperCase()); rule.disabled = ex; rule.title = ex ? "The default user IDs are exempt from password rules" : ""; };
  uid.addEventListener("input", syncRule);
  const pick = (u) => {
    uid.value = u.user; pw.value = "";
    for (const [id, b] of boxes) b.checked = u.roles.includes(id);
    rule.value = u.password_rule || "basic"; syncRule();
  };
  const fill = () => { setRules(); body.replaceChildren(...data.users.map((u) => h("tr", { onclick: () => pick(u) },
    h("td", {}, u.user), h("td", {}, u.roles.map((r) => roleName[r]).join(", ")), h("td", {}, u.password_rule || "Exempt"),
    h("td", {}, u.expires ? fmtTime(u.expires) : "-")))); };
  const reload = async () => { data = await api("GET", "/api/users"); fill(); };
  const save = async () => {
    try {
      await api("POST", "/api/users", { user: uid.value, password: pw.value, roles: boxes.filter(([, b]) => b.checked).map(([id]) => id),
        password_rule: rule.disabled ? "" : rule.value });
      pw.value = ""; reload();
    } catch (e) { showError(e.message, "User Profiles"); }
  };
  const win = WM.create({
    title: "User Profiles", width: 720, height: 560, icon: ICONS.users,
    content: (c) => c.append(
      h("div", { class: "listbox sunken" }, h("table", { class: "details" }, h("thead", {}, h("tr", {}, h("th", {}, "User ID"), h("th", {}, "User roles"), h("th", {}, "Password rule"), h("th", {}, "Password expires"))), body)),
      h("fieldset", {}, h("legend", {}, "Add or change a user"),
        h("div", { class: "form" }, ...field("User ID", uid), ...field("Password", pw, "blank keeps the current one"), ...field("Password rule", rule, "see Password Profiles")),
        h("div", { class: "rolebox" }, h("b", {}, "User roles"),
          ...boxes.map(([id, b]) => h("div", {}, h("label", {}, b, roleName[id]))))),
      h("div", { class: "buttons right" },
        h("button", { onclick: save }, "Add/Change"),
        h("button", { onclick: async () => { if (!uid.value) return; try { await api("DELETE", "/api/users/" + encodeURIComponent(uid.value)); reload(); } catch (e) { showError(e.message); } } }, "Remove"),
        h("button", { class: "default", onclick: () => win.close() }, "Close"))),
  });
  fill();
}

// An expired password, changed before logging on.
function expiredPassword(userId, oldPw) {
  const pw = h("input", { type: "password" }), pw2 = h("input", { type: "password" });
  const err = h("div", { class: "error" });
  const ok = async () => {
    err.textContent = "";
    if (pw.value !== pw2.value) { err.textContent = "The new passwords do not match."; return; }
    try {
      await api("POST", "/api/password/expired", { user: userId, old: oldPw, new: pw.value });
      await api("POST", "/api/logon", { user: userId, password: pw.value });
      location.reload();
    } catch (e) { err.textContent = e.message; }
  };
  pw2.addEventListener("keydown", (e) => e.key === "Enter" && ok());
  const win = WM.create({
    title: "Password Expired", width: 460, height: 260, icon: ICONS.key, noMin: true,
    content: (c) => c.append(
      h("p", {}, `The password of ${userId.toUpperCase()} has expired. Enter a new password to log on.`),
      h("div", { class: "form" }, ...field("New password", pw), ...field("Confirm new password", pw2)),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" }, h("button", { class: "default", onclick: ok }, "OK"), h("button", { onclick: () => win.close() }, "Cancel"))),
  });
  pw.focus();
}

// Password Profiles (access administrator): the password rules.
async function passwordProfiles() {
  const T = "Password Profiles";
  let data, cur = null;
  const body = h("tbody"), err = h("div", { class: "error" }), result = h("span");
  const name = h("input", { type: "text", maxlength: 32, style: { width: "160px" } });
  const desc = h("input", { type: "text", maxlength: 200, style: { width: "100%" } });
  const nums = {};
  const test = h("input", { type: "password", style: { width: "160px" } });
  const load = async () => {
    try { data = await api("GET", "/api/password-rules"); } catch (e) { return showError(e.message, T); }
    if (!cur || !data.rules[cur]) cur = Object.keys(data.rules)[0];
    draw(); pick(cur);
  };
  const draw = () => body.replaceChildren(...Object.entries(data.rules).map(([k, r]) => h("tr", { class: k === cur ? "sel" : "", onclick: () => pick(k) },
    h("td", {}, k), h("td", {}, r.builtin ? "Predefined" : "Defined here"), h("td", {}, (data.used[k] || []).join(", ") || "-"))));
  const pick = (k) => {
    cur = k; const r = data.rules[k]; err.textContent = ""; result.textContent = "";
    name.value = k; desc.value = r.description || "";
    for (const [f] of data.fields) nums[f].value = r[f];
    draw();
  };
  const form = () => Object.fromEntries([["description", desc.value], ...Object.entries(nums).map(([f, el]) => [f, el.value])]);
  const save = async () => {
    err.textContent = "";
    const n = name.value.trim().toLowerCase();
    if (!n) { err.textContent = "Enter a rule name."; return; }
    try { await api("PUT", "/api/password-rules/" + encodeURIComponent(n), form()); cur = n; await load(); result.textContent = `Rule ${n} saved.`; }
    catch (e) { err.textContent = e.message; }
  };
  const del = async () => {
    err.textContent = "";
    if (!(await messageBox(T, `Delete the password rule ${cur}?`, [["Yes", true], ["No", false]]))) return;
    try { await api("DELETE", "/api/password-rules/" + encodeURIComponent(cur)); cur = null; await load(); } catch (e) { err.textContent = e.message; }
  };
  const verify = async () => {
    err.textContent = ""; result.textContent = "";
    try {
      const r = await api("POST", "/api/password-rules/verify", { rule: form(), password: test.value });
      result.textContent = r.ok ? "The password meets the rule." : "The rule needs " + r.missing.join(", ") + ".";
    } catch (e) { err.textContent = e.message; }
  };
  try { data = await api("GET", "/api/password-rules"); } catch (e) { return showError(e.message, T); }
  for (const [f, , lo, hi] of data.fields) nums[f] = h("input", { type: "number", min: lo, max: hi, style: { width: "70px" } });
  const win = WM.create({
    title: T, width: 760, height: 700, icon: ICONS.passwordRules,
    content: (c) => c.append(
      h("p", { style: { margin: "0 0 6px" } }, "Password rules for the user IDs defined in User Profiles. The default user IDs (OPERATOR, ADVANCED, SYSPROG, ACSADMIN, SERVICE) are exempt; their passwords need 6 characters."),
      h("div", { class: "listbox sunken", style: { height: "150px", flex: "none" } }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, h("th", {}, "Rule"), h("th", {}, "Kind"), h("th", {}, "Assigned to"))), body)),
      h("fieldset", {}, h("legend", {}, "Properties"),
        h("div", { class: "form" }, ...field("Rule name", name, "a predefined rule is saved as a copy under a new name"), ...field("Description", desc),
          ...data.fields.flatMap(([f, label]) => field(label, nums[f])))),
      h("div", { style: { display: "flex", gap: "8px", alignItems: "center", margin: "6px 0" } },
        h("label", {}, "Verify a password against these properties: "), test, h("button", { onclick: verify }, "Verify")),
      result, err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" }, h("button", { onclick: save }, "Save"), h("button", { onclick: del }, "Delete"),
        h("button", { class: "default", onclick: () => win.close() }, "Close"))),
  });
  load();
}

// Change Password: your own user ID's password.
function changePassword() {
  const old = h("input", { id: "cp-old", type: "password" });
  const pw = h("input", { id: "cp-new", type: "password" });
  const pw2 = h("input", { id: "cp-new2", type: "password" });
  const err = h("div", { class: "error" });
  const win = WM.create({
    title: "Change Password", width: 440, height: 260, icon: ICONS.key, noMin: true,
    content: (c) => c.append(
      h("p", {}, `User ID: ${S.session.user}`),
      h("div", { class: "form" }, ...field("Current password", old), ...field("New password", pw), ...field("Confirm new password", pw2)),
      err, h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: async () => {
          err.textContent = "";
          if (pw.value !== pw2.value) { err.textContent = "The new passwords do not match."; return; }
          try { await api("POST", "/api/password", { old: old.value, new: pw.value }); win.close(); messageBox("Change Password", "The password is changed."); }
          catch (e) { err.textContent = e.message; }
        } }, "OK"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

// You cannot log off while tasks are active or windows are open.
async function logoff() {
  if (S.session.soo) {
    // This SE workplace is shown on an HMC: logging off closes it there.
    if (!(await messageBox("Logoff", "End this Single Object Operations session?", [["Yes", true], ["No", false]]))) return;
    if (window.parent !== window) window.parent.postMessage({ type: "soo-logoff" }, location.origin);
    else window.close();
    return;
  }
  const open = [...WM.windows].filter((w) => w !== S.workplace && !w.isWindowList);
  if (open.length) return messageBox("Logoff",
    "You cannot log off while tasks are active or windows are open. Complete or cancel these tasks and close these windows first:\n\n" +
    open.map((w) => w.title).join("\n"), [["OK"]], { width: 520, height: 300 });
  const r = await messageBox("Logoff", "Log off this console?", [["Yes", true], ["No", false]]);
  if (!r) return;
  await api("POST", "/api/logoff", {});
  location.reload();     // back to the logon window
}

// ------------------------------------------------------------------ help

// Online help: topics on the left, text on the right.  Drop the Help icon on
// any icon (or any icon on Help) for help about it.
const HELP = {
  tree: ["The tree style user interface",
    "The task bar, across the top, has a button for each open task window: click one to bring it forward. At its right are your user ID (User Settings), Help and Logoff.\n\nThe navigation pane (left) holds the nodes: Welcome; System Management (Systems Management on the HMC) with each CPC, its processors, channels and partitions, and on the HMC the custom groups; SE or HMC Management and Service Management, the console's own tasks; and Tasks Index, every task you can perform. Its toolbar goes back and forward, returns to your home page or sets it, and expands or collapses every node. The status bar under it shows the Exceptions, Hardware Messages and Operating System Messages indicators while there are any, and Status Overview.\n\nThe work pane (right) shows a table of the resources of the selected node, on resource tabs. Select objects in the Select column, then a task in the tasks pad under the table; or right-click an object's name, or use the Tasks menu, for its task groups. Click a name for the object's details. Click a column heading to sort, type in Filter to filter, and use + and - to show a CPC's partitions.\n\nUser Settings > UI Style switches between the tree style and the classic style."],
  workplace: ["The workplace",
    "The workplace has three areas.\n\nViews (upper left) holds the views of your objects. Its background shows the status of the system: green when there are no new exceptions, red when an object has gone to a status that is not acceptable.\n\nThe work area (lower left) shows the contents of the view you open: groups and objects, exceptions, active tasks, console actions, task lists or books.\n\nThe tasks area (right) shows the tasks of the current task list. Use the ring buttons in its lower right corner, or right-click it, to change task lists.\n\nDrag the borders between the areas to resize them."],
  "view:groups": ["Groups",
    "Groups are collections of objects. Double-click a group to open it; double-click an object for its details.\n\nSelect objects, or a whole group, and start a task by double-clicking it, by dragging the objects onto the task, or by dragging the task onto an object. Right-click an object for its menu of task lists."],
  "view:exceptions": ["Exceptions",
    "Objects whose status is not acceptable. Opening this view turns the Views area green again, so that a new exception can be seen; the Exceptions icon stays red until every exception has returned to an acceptable status."],
  "view:active": ["Active Tasks", "The windows of tasks that are running or whose results have not been reviewed. Double-click one to bring it back, for example after minimizing it."],
  "view:console": ["Console Actions", "Actions that set up and look after this console: console events, user settings, change password, user profiles, the console settings (object locking), and logoff. Closing the workplace window also logs off."],
  "view:tasklist": ["Task List", "Double-click a task list to show its tasks in the tasks area. Each list starts with Hardware Messages and Operating System Messages."],
  "view:books": ["Books", "Online books: this console's guide and, when they are installed on the server, the Hercules manuals."],
  "view:help": ["Help", "Double-click Help for online help. Drag the Help icon onto any icon, or any icon onto Help, for help about that icon."],
  group: ["Groups of objects", "A group's background shows the colour for exceptions when any object in it has an unacceptable status, and blue or cyan when its objects have hardware or operating system messages."],
  "obj:cpc": ["CPC", "The central processor complex. On a Support Element it is the machine the SE owns; on the HMC, each defined Support Element contributes its CPC."],
  "obj:image": ["Image", "A logical partition: on this console, one Hercules process built from the image's activation profile. Right-click an image for its CPs (Support Element)."],
  "obj:cp": ["CP", "A central processor of an image. Use the CP Toolbox task list to start or stop a single CP, or to display its registers."],
  "osa": ["OSA channels and OSA/SF", "An OSA channel is a network card of the image. Hercules emulates two kinds: QETH devices are OSA-Express in QDIO mode (channel type OSD), and LCS devices are OSA-Express in non-QDIO mode (channel type OSE). Define one in the image's activation profile with Add Device on the I/O page: QETH takes 3 devices (e.g. 0400.3 QETH chpid F0 ifname qeth0), LCS 2 per TCP/IP entry (e.g. 0E20.2 LCS -n /dev/net/tun 192.168.201.2). The host needs /dev/net/tun and the rights to create a tap interface.\n\nOSA Advanced Facilities is in Operational Customization (and CHPID Operations). It works on OSA channels that are online; select a channel ID and click OK. The Advanced Facilities window offers View code level, Card trace/log/dump facilities (trace mask and Read trace buffer), Card specific advanced facilities and Reset to defaults. Card specific advanced facilities has Query port status, View port parameters, Display or alter MAC address, Enable or disable ports, Run port diagnostics and Display OAT entries; an OSE channel adds Set card mode and the OSA/SF configuration functions.\n\nOSA/SF configures the OSA Address Table (OAT) of an OSE channel. Panel configuration options: Edit OAT entries (TCP/IP entries take an even/odd unit address pair, SNA entries one), Edit SNA timers, Validate panel values and Display validate panel errors. Manual configuration options: import, export, create, edit and validate the configuration source file; validation messages are put in the file before the statements they are about, and messages numbered 1000 and up are errors. After validating, Activate configuration loads the table into the card (the channel is restarted); Display activate configuration errors shows what the card reported. The OAT of an OSD channel is built by the operating system as it registers addresses, so it can only be displayed."],
  "obj:chpid": ["Channel path (CHPID)", "A channel path of an image, labelled CSS.CHPID. Right-click an image and select CHPIDs to see them. Hercules puts each device on the channel path given by the high byte of its device number: device 0580 is on CHPID 05.\n\nStatus: Operating, Stopped (configured off) or Not activated (the image is not active). Use the CHPID Operations task list to configure a path on or off, or to see its devices (Channel Problem Determination)."],
  "obj:console": ["Hardware Management Console", "This console. It is shown in the Groups work area only while hardware messages are logged for it, for example when communication with a Support Element is lost. Drag it onto Hardware Messages to read them."],
  "obj:template": ["CPC Manual Definition", "Drag this template onto Add Object Definition (Object Definition task list) to define a CPC by the address of its Support Element."],
  console: ["Console actions", "Double-click a console action to start it."],
  colours: ["Status colours",
    "Each object has acceptable statuses (by default only Operating); set them on the Acceptable Status page of its Details. An object in any other status is an exception and its icon shows that status's colour. Hardware messages show blue and operating system messages cyan; with both an exception and messages, the status takes the top half of the icon. Change the colours, or use gray patterns, with User Settings."],
  locking: ["Object locking",
    "Lock an object to stop disruptive tasks (Activate, Deactivate, Load, the resets, PSW Restart, Stop) being performed on it by mistake. A locked object shows a small yellow lock. Use Toggle lock on the object's menu, Lock out disruptive tasks in its Details, Lock all on the work area's menu, or Object Locking Settings. Locks are kept for each user."],
};
function buildTaskHelp() {
  for (const [id, t] of Object.entries(TASKS)) {
  const lists = Object.values(TASK_LISTS[S.session.mode] || {}).filter((l) => l.tasks.includes(id)).map((l) => l.name);
  HELP["task:" + id] = [t.label, `${t.help}.${DISRUPTIVE.has(id) || id === "load" ? "\n\nThis is a disruptive task: it cannot be performed on locked objects." : ""}${lists.length ? "\n\nTask lists: " + lists.join(", ") : ""}`];
  }
}

let helpWin = null;
function openHelp(topic) {
  buildTaskHelp();
  if (!HELP[topic]) topic = "workplace";
  if (helpWin && WM.windows.has(helpWin)) { helpWin.show(topic); WM.restore(helpWin); return; }
  const text = h("div", { class: "help-text" });
  const list = h("div", { class: "listbox sunken help-list" });
  const show = (t) => {
    list.querySelectorAll(".sel").forEach((x) => x.classList.remove("sel"));
    list.querySelector(`[data-topic="${CSS.escape(t)}"]`)?.classList.add("sel");
    text.replaceChildren(h("h3", {}, HELP[t][0]), ...HELP[t][1].split("\n\n").map((p) => h("p", {}, p)));
  };
  const section = (name, keys) => [h("div", { class: "help-head" }, name), ...keys.map((k) =>
    h("div", { class: "help-item", "data-topic": k, onclick: () => show(k) }, HELP[k][0]))];
  const tasks = [...new Set(taskLists().flatMap(([, tl]) => tl.tasks))].map((id) => "task:" + id);
  list.append(...section("Workplace", ["workplace", "colours", "locking"]),
    ...section("Views", VIEWS.map(([id]) => "view:" + id)),
    ...section("Objects", ["group", "obj:cpc", "obj:image", "obj:chpid", "osa", ...(S.session.mode === "se" ? ["obj:cp"] : ["obj:console", "obj:template"])]),
    ...section("Tasks", tasks));
  helpWin = WM.create({
    title: "Help", width: 760, height: 480, icon: ICONS.help,
    content: (c) => c.append(h("div", { class: "help-body" }, list, h("div", { class: "sunken help-pane" }, text)),
      h("div", { class: "buttons right" }, h("button", { onclick: about }, "Product Information"), h("button", { class: "default", onclick: () => helpWin.close() }, "Close"))),
  });
  helpWin.show = show;
  show(topic);
}

function about() {
  messageBox("Help - Product Information",
    `${S.session.mode === "hmc" ? "Hardware Management Console" : "Support Element"} for the Hercules emulator` +
    (S.session.version ? `, version ${S.session.version}` : "") +
    "\n\nThis console is an independent project. It is not an IBM product and has no IBM code or artwork.",
    [["OK"]], { width: 520, height: 230 });
}

loadIconPack.then(boot).catch((e) => showError("The console could not start: " + e.message));
