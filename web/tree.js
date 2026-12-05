// Tree style user interface: the second workplace style of the operations
// guides (User Settings > UI Style).  A task bar across the top; on the left a
// navigation pane (Welcome, the systems, the console's management tasks, the
// tasks index) with a status bar under it; on the right a work pane with a
// table of the resources selected in the navigation pane and a tasks pad of the
// tasks for the objects selected in the table.  It uses the classic
// workplace's objects, selection, task lists and task windows (app.js).

const T = {
  node: null,            // the navigation node shown in the work pane
  back: [], fwd: [],     // navigation history
  open: new Set(),       // expanded navigation nodes
  tab: {},               // node -> resource tab
  rows: new Set(),       // expanded table rows
  sort: null,            // {col, dir}: sorting flattens the table
  padOpen: new Set(),    // expanded task groups in the tasks pad
  navHidden: false,
  mgmt: { order: "categorized", style: "detail" },
  indexKind: "",         // Tasks Index: filter on permitted objects
};
let tw = {};             // the tree workplace's elements

const SE = () => S.session.mode === "se";
const treePad = () => Object.assign({ columns: 2, expand: true, alpha: false, vertical: false, hidden: false }, setting("treePad", {}));
const svgIcon = (pic) => h("span", { class: "ti", html: pic });
// replaceChildren, leaving out null and false as h() does.
const put = (el, ...kids) => el.replaceChildren(...kids.flat(Infinity).filter((k) => k != null && k !== false));

// ----------------------------------------------------------------- layout

function treeWorkplace(c) {
  c.classList.add("treeplace");
  if (!T.node) {
    T.node = setting("treeHome", "welcome");
    T.open = new Set(["sys", "cpcs"]);
    for (const cpc of S.cpcs) T.open.add("cpc|" + cpc.id);
  }
  tw = {};
  tw.taskbar = h("div", { class: "tw-taskbar" });
  tw.tree = h("div", { class: "tw-tree" });
  tw.status = h("div", { class: "tw-status" });
  const nb = (label, pic, fn) => h("button", { class: "tw-navbtn", title: label, onclick: fn }, pic);
  tw.navbar = h("div", { class: "tw-navbar" },
    nb("Back", "◄", () => navHistory(-1)), nb("Forward", "►", () => navHistory(1)),
    nb("Home", "⌂", () => navigate(setting("treeHome", "welcome"))),
    nb("Set home page", "⚑", () => { S.settings.treeHome = T.node; saveSettings(); setHint(`Home page: ${nodeLabel(T.node)}`); }),
    nb("Expand all", "⊞", () => { for (const n of allNodes(navTree())) T.open.add(n.id); render(); }),
    nb("Collapse all", "⊟", () => { T.open.clear(); render(); }));
  tw.nav = h("div", { class: "tw-nav sunken" }, tw.navbar, tw.tree, tw.status);
  tw.collapse = h("div", { class: "tw-collapse", title: "Hide the navigation pane", onclick: () => { T.navHidden = !T.navHidden; render(); } });
  // The work pane: title and breadcrumb trail, resource tabs, table toolbar,
  // the table or task list, its footer, and the tasks pad.
  tw.title = h("div", { class: "tw-title" });
  tw.tabs = h("div", { class: "tw-tabs" });
  tw.filter = h("input", { type: "text", class: "tw-filter", placeholder: "Filter", oninput: () => render() });
  tw.tools = h("span", { class: "tw-tools" });
  tw.toolbar = h("div", { class: "tw-toolbar" }, tw.tools, h("span", { style: { flex: 1 } }), tw.filter);
  tw.table = h("div", { class: "tw-tablewrap" + (SE() ? " watermarked" : "") });
  tw.footer = h("div", { class: "tw-footer" });
  tw.pad = h("div", { class: "tw-pad sunken" });
  tw.grid = h("div", { class: "tw-grid" }, tw.toolbar, tw.table, tw.footer);
  tw.body = h("div", { class: "tw-body" }, tw.grid, tw.pad);
  tw.work = h("div", { class: "tw-work sunken" }, tw.title, tw.tabs, tw.body);
  c.append(tw.taskbar, h("div", { class: "tw-main" }, tw.nav, tw.collapse, tw.work));
  tw.work.addEventListener("mouseenter", () => setHint("Select objects in the table, then a task in the tasks pad; click a name for its details, right-click it for its tasks."));
  tw.nav.addEventListener("mouseenter", () => setHint("Select a node to show its resources or tasks in the work pane."));
  setHint("Select a node in the navigation pane; select objects in the work pane's table, then a task in the tasks pad.");
}

function treeRender() {
  if (!tw.tree) return;
  tw.nav.style.display = T.navHidden ? "none" : "";
  tw.collapse.textContent = T.navHidden ? "»" : "«";
  tw.collapse.title = T.navHidden ? "Show the navigation pane" : "Hide the navigation pane";
  if (!findNode(T.node)) T.node = "welcome";
  renderTaskbar();
  renderNav();
  renderStatusBar();
  renderWorkPane();
}

// Task bar: the open task windows (click one to bring it forward), and the
// user ID (User Settings), Help and Logoff.
function renderTaskbar() {
  const wins = [...WM.windows].filter((w) => w !== S.workplace && !w.isWindowList);
  put(tw.taskbar, 
    ...wins.map((w) => h("button", { class: "tw-tb-task", title: w.title, onclick: () => WM.restore(w) },
      w.opts.icon ? svgIcon(w.opts.icon) : null, h("span", {}, w.title))),
    h("span", { class: "tw-tb-right" },
      h("a", { title: "User Settings", onclick: () => userSettings() }, S.session.user),
      h("a", { onclick: () => openHelp("tree") }, "Help"),
      h("a", { onclick: () => logoff() }, "Logoff")));
}

// ------------------------------------------------------- navigation pane

// Navigation nodes.  Ids: "welcome", "sys" (System/Systems Management),
// "cpcs" (HMC Systems), "cpc|<id>", "parts|<id>", "cps|<id>", "chans|<id>",
// "img|<cpc id>/<image>", "groups", "grp|<name>", "unmanaged", "mgmt",
// "service", "index", and the status bar's "st|exc", "st|hw", "st|os", "st|all".
function navTree() {
  const cpcNode = (cpc) => ({
    id: "cpc|" + cpc.id, label: cpc.name, pic: ICONS.cpc, obj: { kind: "cpc", cpc },
    children: [
      { id: "cps|" + cpc.id, label: "Processors", pic: ICONS.cp },
      { id: "chans|" + cpc.id, label: "Channels", pic: ICONS.chpid },
      { id: "parts|" + cpc.id, label: "Partitions", pic: ICONS.groupImg,
        children: cpc.images.map((image) => ({ id: "img|" + cpc.id + "/" + image.name, label: image.name, pic: ICONS.image, obj: { kind: "image", cpc, image } })) },
    ],
  });
  const sys = SE()
    ? { id: "sys", label: "System Management", pic: ICONS.groupCpc, children: S.cpcs.map(cpcNode) }
    : { id: "sys", label: "Systems Management", pic: ICONS.groupCpc, children: [
      { id: "cpcs", label: "Systems", pic: ICONS.groupCpc, children: S.cpcs.map(cpcNode) },
      { id: "groups", label: "Custom Groups", pic: ICONS.group,
        children: Object.keys(S.groups).sort().map((g) => ({ id: "grp|" + g, label: g, pic: ICONS.group })) },
      ...(can("add_object") ? [{ id: "unmanaged", label: "Unmanaged Resources", pic: ICONS.template }] : []),
    ] };
  return [
    { id: "welcome", label: "Welcome", pic: ICONS.welcome },
    sys,
    { id: "mgmt", label: SE() ? "SE Management" : "HMC Management", pic: ICONS.settings },
    { id: "service", label: "Service Management", pic: ICONS.events },
    { id: "index", label: "Tasks Index", pic: ICONS.tasklist },
  ];
}
function allNodes(nodes, out = []) {
  for (const n of nodes) { out.push(n); allNodes(n.children || [], out); }
  return out;
}
const STATUS_NODES = { "st|exc": "Exceptions", "st|hw": "Hardware Messages", "st|os": "Operating System Messages", "st|all": "Status Overview" };
function findNode(id) {
  if (STATUS_NODES[id]) return { id, label: STATUS_NODES[id] };
  return allNodes(navTree()).find((n) => n.id === id) || null;
}
const nodeLabel = (id) => findNode(id)?.label || id;
// The path from the top of the tree to a node (breadcrumb trail).
function nodePath(id, nodes = navTree(), path = []) {
  for (const n of nodes) {
    if (n.id === id) return [...path, n];
    const p = nodePath(id, n.children || [], [...path, n]);
    if (p) return p;
  }
  return STATUS_NODES[id] ? [{ id, label: STATUS_NODES[id] }] : null;
}

function navigate(id, history = true) {
  if (id === T.node) return;
  if (history) { T.back.push(T.node); T.fwd = []; }
  T.node = id;
  S.sel.clear();
  T.sort = null;
  if (tw.filter) tw.filter.value = "";
  for (const n of (nodePath(id) || []).slice(0, -1)) T.open.add(n.id);
  render();
}
function navHistory(d) {
  const from = d < 0 ? T.back : T.fwd, to = d < 0 ? T.fwd : T.back;
  if (!from.length) return;
  to.push(T.node);
  navigate(from.pop(), false);
}

function renderNav() {
  const scroll = tw.tree.scrollTop;
  const draw = (nodes) => nodes.map((n) => {
    const kids = n.children || [];
    const open = T.open.has(n.id);
    const st = n.obj ? markStyle([n.obj]) : "";
    const row = h("div", { class: "tw-node" + (n.id === T.node ? " sel" : ""), title: n.obj ? `${objName(n.obj)}: ${objStatus(n.obj)}` : n.label,
      onclick: () => navigate(n.id) },
      h("span", { class: "tog", onclick: (e) => { e.stopPropagation(); if (open) T.open.delete(n.id); else T.open.add(n.id); render(); } },
        kids.length ? (open ? "−" : "+") : ""),
      svgIcon(n.pic), st ? h("span", { class: "stmark", style: { background: st } }) : null, h("span", {}, n.label));
    if (n.obj) row.addEventListener("contextmenu", (e) => { e.preventDefault(); treeObjectMenu(e, n.obj, [n.obj]); });
    return [row, kids.length && open ? h("div", { class: "tw-children" }, draw(kids)) : null];
  });
  put(tw.tree, ...draw(navTree()).flat());
  tw.tree.scrollTop = scroll;
}

// Status bar: Exceptions, Hardware Messages and Operating System Messages
// indicators while there are any, and Status Overview.
function renderStatusBar() {
  const exc = allObjects().filter(isException).length;
  const hw = [...S.hwUnread.values()].reduce((a, b) => a + b, 0) + S.conUnread;
  const os = [...S.osUnread.values()].reduce((a, b) => a + b, 0);
  tw.status.className = "tw-status " + (exc ? "bad" : S.cpcs.length ? "good" : "");
  const ind = (id, pic, label, n) => h("span", { class: "tw-ind" + (T.node === id ? " sel" : ""), title: label, onclick: () => navigate(id) },
    svgIcon(pic), n === null ? null : h("span", {}, String(n)));
  put(tw.status, 
    exc ? ind("st|exc", ICONS.exceptions, `Exceptions: ${exc} object(s) with an unacceptable status`, exc) : null,
    hw ? ind("st|hw", ICONS.hwmsg, `Hardware messages: ${hw} new`, hw) : null,
    os ? ind("st|os", ICONS.osmsg, `Operating system messages: ${os} new`, os) : null,
    ind("st|all", ICONS.details, "Status Overview", null),
    h("span", { class: "tw-stext" }, exc ? "Exceptions" : "Status OK"));
}

// -------------------------------------------------------------- work pane

function renderWorkPane() {
  const path = nodePath(T.node) || [];
  put(tw.title, ...path.flatMap((n, i) => [i ? " > " : "",
    i === path.length - 1 ? h("b", {}, n.label) : h("a", { onclick: () => navigate(n.id) }, n.label)]));
  const tabs = nodeTabs(T.node);
  const tab = tabs.find((t) => t.id === T.tab[T.node]) || tabs[0];
  put(tw.tabs, ...tabs.map((t) => h("div", { class: "tw-tab" + (t === tab ? " active" : ""),
    onclick: () => { T.tab[T.node] = t.id; S.sel.clear(); T.sort = null; render(); } }, t.label)));
  tw.tabs.style.display = tabs.length > 1 ? "" : "none";
  const pad = treePad();
  tw.body.classList.toggle("vertical", !!pad.vertical);
  if (T.node === "welcome") return showPage(welcomePage(), false);
  if (T.node === "mgmt" || T.node === "service") return showPage(consoleTasksPage(T.node), true);
  if (T.node === "index") return tasksIndexPage();
  if (T.node === "st|all") return showPage(statusOverview(), false);
  objectTable(tab);
}

// A page without the resource table (Welcome, the management tasks): the
// toolbar and footer are hidden, and so is the tasks pad.
function showPage(el, toolbar) {
  tw.toolbar.style.display = toolbar ? "" : "none";
  tw.filter.style.display = "none";
  tw.footer.style.display = "none";
  tw.pad.style.display = "none";
  put(tw.table, el);
}

function welcomePage() {
  const product = SE() ? "Support Element" : "Hardware Management Console";
  const link = (label, fn) => h("li", {}, h("a", { onclick: fn }, label));
  const books = BOOKS();
  return h("div", { class: "tw-page" },
    h("h2", {}, `Welcome to the ${product}`),
    h("p", { title: `Version ${S.session.version || ""}` }, `${SE() ? "SE" : "HMC"} Version ${S.session.version || ""}`,
      S.session.console_name ? ` - ${S.session.console_name}` : ""),
    h("p", {}, `Select ${SE() ? "System Management" : "Systems Management"} in the navigation pane to work with your ${SE() ? "CPC and its partitions" : "systems and their partitions"}: select objects in the table, then a task in the tasks pad. ` +
      `${SE() ? "SE" : "HMC"} Management and Service Management hold the console's own tasks, and Tasks Index lists every task you can perform.`),
    h("h3", {}, "Additional resources"),
    h("ul", {},
      can("whats_new") ? link("What's New", whatsNew) : null,
      can("whats_new") ? link("Tip of the Day", () => tipOfTheDay(false)) : null,
      link("User Settings (the classic style is on the UI Style page)", userSettings)),
    h("h3", {}, "Library"),
    h("ul", {}, ...books.map(([label, url]) => link(label, () => window.open(url, "_blank", "noopener")))));
}

function statusOverview() {
  const objs = allObjects();
  const exc = objs.filter(isException), hw = objs.filter((o) => unreadHw(o) && o.kind !== "cpc"), os = objs.filter((o) => unreadOs(o) && o.kind === "image");
  const line = (label, n, id) => h("tr", {}, h("td", {}, label), h("td", { class: "num" }, String(n)),
    h("td", {}, n ? h("a", { onclick: () => navigate(id) }, "Show") : ""));
  return h("div", { class: "tw-page" }, h("h2", {}, "Status Overview"),
    h("table", { class: "details", style: { width: "auto" } },
      h("thead", {}, h("tr", {}, h("th", {}, "Status"), h("th", {}, "Objects"), h("th", {}, ""))),
      h("tbody", {},
        line("Exceptions (unacceptable status)", exc.length, "st|exc"),
        line("Hardware messages", hw.length + (S.conUnread ? 1 : 0), "st|hw"),
        line("Operating system messages", os.length, "st|os"))));
}

// --------------------------------------------------------- resource table

// The resource tabs of a node: each a set of rows and columns.
function nodeTabs(id) {
  const [kind, rest] = id.includes("|") ? [id.slice(0, id.indexOf("|")), id.slice(id.indexOf("|") + 1)] : [id, ""];
  const cpc = S.cpcs.find((c) => c.id === rest);
  const imgs = (c) => c.images.map((image) => ({ kind: "image", cpc: c, image }));
  const all = () => S.cpcs.flatMap(imgs);
  const cps = (list) => list.flatMap(cpObjects), chans = (list) => list.flatMap(chpidObjects);
  if (kind === "sys" || kind === "cpcs") {
    const sys = { id: "systems", label: SE() ? "System" : "Systems", rows: () => S.cpcs.map((c) => ({ kind: "cpc", cpc: c })), cols: COLS.system };
    return SE() ? [sys, { id: "images", label: "Partitions", rows: all, cols: COLS.image }]
      : [sys, { id: "images", label: "Images", rows: all, cols: COLS.image }];
  }
  if (kind === "cpc" && cpc) return [
    { id: "images", label: "Partitions", rows: () => imgs(cpc), cols: COLS.image },
    { id: "cps", label: "Processors", rows: () => cps(imgs(cpc)), cols: COLS.cp },
    { id: "chans", label: "Channels", rows: () => chans(imgs(cpc)), cols: COLS.chpid }];
  if (kind === "parts" && cpc) return [{ id: "images", label: "Partitions", rows: () => imgs(cpc), cols: COLS.image }];
  if (kind === "cps" && cpc) return [{ id: "cps", label: "Processors", rows: () => cps(imgs(cpc)), cols: COLS.cp }];
  if (kind === "chans" && cpc) return [{ id: "chans", label: "Channels", rows: () => chans(imgs(cpc)), cols: COLS.chpid }];
  if (kind === "img") {
    const o = allObjects().find((x) => x.kind === "image" && imgKey(x) === rest);
    return o ? [
      { id: "cps", label: "Processors", rows: () => cpObjects(o), cols: COLS.cp },
      { id: "chans", label: "Channels", rows: () => chpidObjects(o), cols: COLS.chpid }] : [];
  }
  if (kind === "groups") return [{ id: "groups", label: "Custom Groups", rows: () => [], groups: true, cols: COLS.group }];
  if (kind === "grp") return [{ id: "grp", label: rest, rows: () => groupObjects("user:" + rest), cols: COLS.system }];
  if (kind === "unmanaged") return [{ id: "unmanaged", label: "Systems", rows: () => [TEMPLATE_OBJ], cols: COLS.unmanaged }];
  if (kind === "st") {
    const pick = { exc: isException, hw: (o) => unreadHw(o) > 0, os: (o) => o.kind === "image" && unreadOs(o) > 0 }[rest];
    const extra = rest === "hw" && S.conUnread ? [CONSOLE_OBJ] : [];
    return [{ id: rest, label: STATUS_NODES[id], rows: () => [...allObjects().filter((o) => o.kind !== "cpc" || rest !== "hw").filter(pick), ...extra], cols: COLS.status }];
  }
  return [];
}

const cpType = (o) => ptOfCode((o.image.engines || [])[parseInt(o.cp.slice(2), 16)] || "CP");
const C = (label, get) => ({ label, get });
const COLS = {
  system: [C("Status", objStatus), C("Type", (o) => o.kind === "cpc" ? [o.cpc.type, o.cpc.model].filter(Boolean).join("-") : o.kind === "image" ? "Partition" : ""),
    C("Serial", (o) => o.kind === "cpc" ? o.cpc.serial || "" : ""),
    C("Activation Profile", (o) => o.kind === "cpc" ? o.cpc.activation_profile || "" : o.kind === "image" ? o.image.name : ""),
    C("Last Used Profile", (o) => o.kind === "cpc" ? o.cpc.last_reset_profile || "" : ""),
    C("IOCDS", (o) => o.kind === "cpc" ? o.cpc.iocds || "" : ""),
    C("Description", (o) => o.kind === "image" ? o.image.description || "" : "")],
  image: [C("Status", objStatus), C("System", (o) => o.cpc.name), C("Mode", (o) => o.image.mode || ""),
    C("Processors", (o) => String(o.image.numcpu ?? "")), C("Storage (MB)", (o) => String(o.image.mainsize ?? "")),
    C("Architecture", (o) => o.image.archmode || ""), C("Description", (o) => o.image.description || "")],
  cp: [C("Status", objStatus), C("Partition", (o) => o.image.name), C("Type", cpType),
    C("Utilization", (o) => { const u = (o.image.cpus || {})[o.cp]?.util; return u == null ? "" : u + "%"; })],
  chpid: [C("Status", objStatus), C("Partition", (o) => o.image.name), C("Type", (o) => (o.image.chpids || []).find((c) => c.id === o.chpid)?.type || ""),
    C("Devices", (o) => String(((o.image.chpids || []).find((c) => c.id === o.chpid)?.devices || []).length))],
  status: [C("Status", (o) => objStatus(o) || ""), C("Description", (o) => [
    isException(o) ? "Unacceptable status" : "", unreadHw(o) ? `${unreadHw(o)} new hardware message(s)` : "",
    o.kind === "image" && unreadOs(o) ? `${unreadOs(o)} new operating system message(s)` : ""].filter(Boolean).join("; "))],
  group: [C("Objects", () => "")],
  unmanaged: [C("Description", () => "Define a CPC by the address of its Support Element (Add Object Definition)")],
};

const rowName = (o) => ({ cpc: () => o.cpc.name, image: () => o.image.name, cp: () => o.cp, chpid: () => "0." + o.chpid,
  console: () => objName(o), template: () => "CPC Manual Definition" }[o.kind])();
const rowPic = (o) => ({ cpc: ICONS.cpc, image: ICONS.image, cp: ICONS.cp, chpid: ICONS.chpid, console: ICONS.hmc, template: ICONS.template }[o.kind]);
// A table row's children: a CPC's partitions, a partition's processors and channels.
const rowKids = (o, tab) => (o.kind === "cpc" && tab.cols === COLS.system ? o.cpc.images.map((image) => ({ kind: "image", cpc: o.cpc, image })) : []);

function objectTable(tab) {
  tw.toolbar.style.display = "";
  tw.filter.style.display = "";
  tw.footer.style.display = "";
  const pad = treePad();
  if (!tab) { put(tw.table, h("div", { class: "tw-page" }, "Nothing to show.")); tw.pad.style.display = "none"; put(tw.tools, ); return; }
  if (tab.groups) return groupsTable();
  const q = tw.filter.value.trim().toLowerCase();
  const flat = !!(q || T.sort);
  // Rows, with their children when expanded (not while filtering or sorting).
  let rows = [];
  const add = (o, depth) => {
    const kids = rowKids(o, tab);
    rows.push({ o, depth, kids: kids.length });
    if (kids.length && (flat || T.rows.has(objKey(o)))) for (const k of kids) add(k, flat ? 0 : depth + 1);
  };
  for (const o of tab.rows()) add(o, 0);
  const text = (r) => [rowName(r.o), ...tab.cols.map((c) => c.get(r.o))].join(" ").toLowerCase();
  const total = rows.length;
  if (q) rows = rows.filter((r) => text(r).includes(q));
  if (T.sort) {
    const get = T.sort.col < 0 ? (r) => rowName(r.o) : (r) => tab.cols[T.sort.col].get(r.o);
    rows.sort((a, b) => T.sort.dir * String(get(a)).localeCompare(String(get(b)), undefined, { numeric: true }));
  }
  const shown = rows.map((r) => r.o);
  const multi = !singleSelect();
  const th = (label, col) => h("th", { onclick: () => {
    T.sort = T.sort && T.sort.col === col ? (T.sort.dir > 0 ? { col, dir: -1 } : null) : { col, dir: 1 };
    render();
  } }, label, T.sort && T.sort.col === col ? (T.sort.dir > 0 ? " ▲" : " ▼") : "");
  const body = h("tbody", {}, ...rows.map((r) => tableRow(r, tab, multi)));
  const table = h("table", { class: "details tw-table" },
    h("thead", {}, h("tr", {}, h("th", { class: "tw-selcol" }, "Select"), th("Name", -1), ...tab.cols.map((c, i) => th(c.label, i)))), body);
  const scroll = tw.table.scrollTop;
  put(tw.table, table);
  tw.table.scrollTop = scroll;
  // Toolbar: select, expand and collapse, the Tasks menu, export.
  const tb = (label, pic, fn, disabled) => h("button", { class: "tw-tbtn", title: label, disabled: disabled || null, onclick: fn }, pic);
  const hasKids = rows.some((r) => r.kids);
  put(tw.tools, 
    multi ? tb("Select All", "☑", () => { for (const o of shown) if (o.kind !== "template") S.sel.add(objKey(o)); render(); }) : null,
    multi ? tb("Deselect All", "☐", () => { S.sel.clear(); render(); }) : null,
    tb("Expand All", "⊞", () => { for (const r of rows) if (r.kids) T.rows.add(objKey(r.o)); for (const o of tab.rows()) if (rowKids(o, tab).length) T.rows.add(objKey(o)); render(); }, flat || !hasKids),
    tb("Collapse All", "⊟", () => { T.rows.clear(); render(); }, flat || !hasKids),
    tb("Clear sort", "↕", () => { T.sort = null; render(); }, !T.sort),
    tb("Export Data (CSV)", "⇩", () => exportCsv(tab, rows)),
    h("button", { class: "tw-menubtn", onclick: (e) => tasksMenu(e.currentTarget) }, "Tasks ▾"));
  tw.footer.textContent = `Total: ${total}` + (q ? `   Filtered: ${rows.length}` : "") + `   Selected: ${selected().length}`;
  renderPad();
}

function tableRow(r, tab, multi) {
  const o = r.o, key = objKey(o), sel = S.sel.has(key);
  const box = o.kind === "template" ? h("span") : h("input", { type: multi ? "checkbox" : "radio", checked: sel,
    onclick: (e) => { e.stopPropagation(); selectRow(key); } });
  const open = T.rows.has(key);
  const st = markStyle([o]);
  const unread = unreadHw(o), unreadO = o.kind === "image" ? unreadOs(o) : 0;
  const name = h("td", { class: "tw-name", style: { paddingLeft: 6 + r.depth * 18 + "px" } },
    h("span", { class: "tog", title: r.kids ? (open ? "Collapse" : "Expand") : "",
      onclick: (e) => { e.stopPropagation(); if (r.kids) { if (open) T.rows.delete(key); else T.rows.add(key); render(); } } }, r.kids ? (open ? "−" : "+") : ""),
    svgIcon(rowPic(o)),
    h("a", { class: "objlink", title: "Details", onclick: (e) => { e.stopPropagation(); if (o.kind === "template") addObject(); else if (o.kind === "console") runTask("hwmsg", [o]); else openDetails([o]); } }, rowName(o)),
    LOCKABLE(o) && isLocked(o) ? h("span", { class: "tw-lock", title: "Locked for disruptive tasks", html: ICONS.locking }) : null,
    sel ? h("span", { class: "ctxbtn", title: "Tasks", onclick: (e) => { e.stopPropagation(); treeObjectMenu(e, o, selected()); } }, "»") : null);
  name.addEventListener("contextmenu", (e) => { e.preventDefault(); e.stopPropagation(); if (!sel) { S.sel.clear(); S.sel.add(key); render(); } treeObjectMenu(e, o, sel ? selected() : [o]); });
  const cells = tab.cols.map((c, i) => {
    const v = c.get(o);
    if (c.label !== "Status") return h("td", {}, v);
    return h("td", {}, st ? h("span", { class: "stmark", style: { background: st } }) : null, v,
      unread ? h("span", { class: "msgicon", title: `${unread} new hardware message(s)`, html: ICONS.hwmsg, onclick: (e) => { e.stopPropagation(); runTask("hwmsg", [o]); } }) : null,
      unreadO ? h("span", { class: "msgicon", title: `${unreadO} new operating system message(s)`, html: ICONS.osmsg, onclick: (e) => { e.stopPropagation(); runTask("osmsg", [o]); } }) : null);
  });
  return h("tr", { class: sel ? "sel" : "", onclick: () => { if (o.kind !== "template") selectRow(key); } }, h("td", { class: "tw-selcol" }, box), name, ...cells);
}

function selectRow(key) {
  if (singleSelect()) {
    const only = S.sel.has(key) && S.sel.size === 1;
    S.sel.clear();
    if (!only) S.sel.add(key);
  } else if (S.sel.has(key)) S.sel.delete(key);
  else S.sel.add(key);
  render();
}

function groupsTable() {
  const names = Object.keys(S.groups).sort();
  put(tw.tools, can("grouping") ? h("button", { onclick: () => groupingTask(selected()) }, "Grouping...") : null);
  put(tw.table, h("table", { class: "details tw-table" },
    h("thead", {}, h("tr", {}, h("th", {}, "Group"), h("th", {}, "Objects"), h("th", {}, "Status"))),
    h("tbody", {}, ...names.map((g) => {
      const objs = groupObjects("user:" + g), st = markStyle(objs, true);
      return h("tr", {}, h("td", { class: "tw-name" }, svgIcon(ICONS.group), h("a", { class: "objlink", onclick: () => navigate("grp|" + g) }, g)),
        h("td", { class: "num" }, String(objs.length)),
        h("td", {}, st ? h("span", { class: "stmark", style: { background: st } }) : null, objs.some(isException) ? "Exceptions" : "Acceptable"));
    }))));
  if (!names.length) tw.table.append(h("p", { class: "tw-page hint" }, "No user-defined groups. Select objects, then Grouping in the Daily tasks to create one."));
  tw.footer.textContent = `Total: ${names.length}`;
  tw.pad.style.display = "none";
}

function exportCsv(tab, rows) {
  const q = (v) => `"${String(v).replace(/"/g, '""')}"`;
  const lines = [["Name", ...tab.cols.map((c) => c.label)].map(q).join(","),
    ...rows.map((r) => [objName(r.o), ...tab.cols.map((c) => c.get(r.o))].map(q).join(","))];
  saveText(`${nodeLabel(T.node).replace(/\W+/g, "_")}.csv`, lines.join("\n") + "\n", "text/csv");
}

// ------------------------------------------------------------ tasks pad

// The objects the tasks are for: those selected in the table, else the
// object selected in the navigation pane.
function padTargets() {
  const sel = selected();
  if (sel.length) return sel;
  const n = findNode(T.node);
  return n && n.obj ? [n.obj] : [];
}
// Task groups with the tasks that apply to the targets.
function padGroups(targets) {
  // The message tasks are in every classic task list; here only in the first.
  return taskLists().map(([id, tl], i) => [id, tl.name, tl.tasks.filter((t) => TASKS[t] && taskApplies(TASKS[t], targets) && (i === 0 || !MSG.includes(t)))])
    .filter(([, , tasks]) => tasks.length);
}

function renderPad() {
  const pad = treePad();
  const targets = padTargets();
  tw.pad.style.display = pad.hidden ? "none" : "";
  if (pad.hidden) return;
  const groups = padGroups(targets);
  const title = targets.length ? `Tasks: ${targets.length > 3 ? targets.length + " objects" : targets.map(objName).join(", ")}` : "Tasks";
  const tbtn = (label, pic, fn) => h("button", { class: "tw-tbtn", title: label, onclick: fn }, pic);
  const head = h("div", { class: "tw-pad-title" }, h("span", { class: "tw-pad-name" }, title),
    tbtn("Expand All", "⊞", () => { for (const [id] of groups) T.padOpen.add(id); S.settings.treePadClosed = []; render(); }),
    tbtn("Collapse All", "⊟", () => { T.padOpen.clear(); S.settings.treePadClosed = groups.map(([id]) => id); render(); }),
    tbtn("Settings", "⚙", padSettings),
    tbtn("Close Tasks Pad", "✕", () => { S.settings.treePad = Object.assign({}, setting("treePad", {}), { hidden: true }); saveSettings(); render(); }));
  const closed = new Set(setting("treePadClosed", []));
  const isOpen = (id) => T.padOpen.has(id) || (pad.expand && !closed.has(id));
  const task = (t) => h("div", { class: "tw-task", title: TASKS[t].help, onclick: () => runTask(t, targets) }, svgIcon(TASKS[t].icon), h("a", {}, TASKS[t].label));
  let body;
  if (!targets.length) body = [h("div", { class: "hint" }, "Select one or more objects in the table to see their tasks.")];
  else if (pad.alpha) {
    const all = [...new Set(groups.flatMap(([, , ts]) => ts))].sort((a, b) => TASKS[a].label.localeCompare(TASKS[b].label));
    body = all.map(task);
  } else body = groups.map(([id, name, tasks]) => h("div", { class: "tw-group" },
    h("div", { class: "tw-group-h", onclick: () => {
      const c = new Set(setting("treePadClosed", []));
      if (isOpen(id)) { T.padOpen.delete(id); c.add(id); } else { T.padOpen.add(id); c.delete(id); }
      S.settings.treePadClosed = [...c]; saveSettings(); render();
    } }, isOpen(id) ? "− " : "+ ", name),
    isOpen(id) ? h("div", { class: "tw-group-b" }, ...tasks.map(task)) : null));
  const content = h("div", { class: "tw-pad-body", style: { gridTemplateColumns: pad.vertical ? "1fr" : `repeat(${Math.max(1, Math.min(6, pad.columns || 2))}, minmax(0, 1fr))` } }, ...body);
  const scroll = tw.pad.lastChild ? tw.pad.lastChild.scrollTop : 0;
  put(tw.pad, head, content);
  content.scrollTop = scroll;
}

function padSettings() {
  const pad = treePad();
  const cols = h("input", { type: "number", min: 1, max: 6, value: pad.columns, style: { width: "5em" } });
  const expand = h("input", { type: "checkbox", checked: pad.expand });
  const alpha = h("input", { type: "checkbox", checked: pad.alpha });
  const vert = h("input", { type: "checkbox", checked: pad.vertical });
  const win = WM.create({
    title: "Tasks Pad Settings", width: 420, height: 260, icon: ICONS.settings, noMin: true,
    content: (c) => c.append(
      h("div", { class: "form" }, ...field("Number of task columns", cols)),
      h("div", {}, h("label", {}, expand, "Expand task groups by default")),
      h("div", {}, h("label", {}, alpha, "Sort tasks alphabetically")),
      h("div", {}, h("label", {}, vert, "Position tasks pad vertically")),
      h("div", { style: { flex: 1 } }),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => {
          S.settings.treePad = Object.assign({}, pad, { columns: Math.max(1, Math.min(6, parseInt(cols.value, 10) || 2)),
            expand: expand.checked, alpha: alpha.checked, vertical: vert.checked });
          saveSettings(); render(); win.close();
        } }, "OK"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}

// The context menu of an object (table name cell or navigation node), and
// the toolbar's Tasks menu: details, lock, and the task groups.
function treeObjectMenu(e, o, targets) {
  const at = { getBoundingClientRect: () => ({ left: e.clientX, bottom: e.clientY }) };
  const items = [];
  const details = { cpc: "CPC Details", image: "Image Details", cp: "Processor Details", chpid: "Channel Path Details" }[o.kind];
  if (details) items.push([details, () => openDetails([o])]);
  if (LOCKABLE(o)) items.push(["Toggle Lock", () => setLock([o], !isLocked(o)), { checked: isLocked(o) }]);
  if (o.kind === "template") items.push(["Add Object Definition", () => addObject()]);
  items.push(null, ...padGroups(targets).map(([, name, tasks]) => [name, tasks.map((t) => [TASKS[t].label, () => runTask(t, targets)])]));
  WM.popup(at, items);
}
function tasksMenu(btn) {
  const targets = padTargets();
  const groups = padGroups(targets);
  WM.popup(btn, groups.length ? groups.map(([, name, tasks]) => [name, tasks.map((t) => [TASKS[t].label, () => runTask(t, targets)])])
    : [["Select objects first", () => {}, { disabled: true }]]);
}

// ------------------------------------------------ console management tasks

// The console's own tasks (Console Actions in the classic style), in the
// guides' SE/HMC Management and Service Management nodes, by category.
const CONSOLE_TASKS = {
  "View Console Events": ["service", "Console Logs", "The console's events: logons, tasks started and their results"],
  "View Console Information": ["service", "Configuration", "The console's version, the Hercules build and the host it runs on"],
  "Network Diagnostic Information": ["service", "Configuration", "The console's network interfaces and routes, with ping and trace route"],
  "User Settings": ["mgmt", "Configuration", "Your settings: UI style, object selection, hover help, colors"],
  "Users and Tasks": ["mgmt", "Security", "Who is logged on and the tasks they have open; disconnect or log off a user"],
  "Create Welcome Text": ["mgmt", "Configuration", "The text shown on the logon window"],
  "Console Messenger": ["mgmt", "Configuration", "Send a message to the other users of the console"],
  "View Security Logs": ["mgmt", "Security", "Logons, failed logons and changes to users and settings"],
  "Tip of the Day": ["mgmt", "Configuration", "A tip about using the console"],
  "What's New": ["mgmt", "Configuration", "The features new in this version of the console"],
  "Change Password": ["mgmt", "Security", "Change your password"],
  "User Profiles": ["mgmt", "Security", "Add, change and remove users and their roles"],
  "Password Profiles": ["mgmt", "Security", "Rules for passwords: length, characters, expiry"],
  "Console Default User Settings": ["mgmt", "Configuration", "The console's default UI style, and whether users may change theirs"],
  "Object Locking Settings": ["mgmt", "Configuration", "Lock all managed objects, and relock them after a disruptive task"],
  "Workplace Background": ["mgmt", "Configuration", "The Support Element's workplace background for this browser"],
  "SE API Token": ["mgmt", "Security", "The token an HMC uses to manage this Support Element"],
  "Customize API Settings": ["mgmt", "Security", "The Web Services API: enable it, the client addresses and the users allowed to use it"],
  "Backup Critical Console Data": ["mgmt", "Configuration", "Back up the HMC's critical data (its configuration, users and definitions)"],
  "Shared DASD Server": ["mgmt", "Configuration", "Volumes the HMC keeps and serves to partitions of several CPCs (Hercules extension)"],
  "CTC Connections": ["mgmt", "Configuration", "CTC connections between partitions of different CPCs (Hercules extension)"],
  "Configure 3270 Emulators": ["mgmt", "Configuration", "3270 emulator sessions the HMC starts at logon"],
};
function consoleTaskList() {
  const out = [];
  for (const [label, pic, fn] of [...consoleActions(), ...settingsActions()]) {
    if (label === "Logoff" || label === settingsFolderName()) continue;
    const [node, cat, desc] = CONSOLE_TASKS[label] || ["mgmt", "Configuration", ""];
    out.push({ label, pic, fn, node, cat, desc });
  }
  return out;
}

function consoleTasksPage(node) {
  const tasks = consoleTaskList().filter((t) => t.node === node);
  const { order, style } = T.mgmt;
  const v = (o, s) => () => { T.mgmt = { order: o ?? T.mgmt.order, style: s ?? T.mgmt.style }; render(); };
  put(tw.tools, h("button", { class: "tw-menubtn", onclick: (e) => WM.popup(e.currentTarget, [
    ["Categorized", v("categorized"), { checked: order === "categorized" }],
    ["Alphabetical", v("alphabetical"), { checked: order === "alphabetical" }], null,
    ["Detail", v(null, "detail"), { checked: style === "detail" }],
    ["Icon", v(null, "icon"), { checked: style === "icon" }],
    ["Tile", v(null, "tile"), { checked: style === "tile" }]]) }, "View ▾"),
    h("span", { class: "hint", title: `Version ${S.session.version || ""}` }, ` ${SE() ? "SE" : "HMC"} Version ${S.session.version || ""}`));
  const launch = (t) => () => { const n = S.settings.taskCounts || (S.settings.taskCounts = {}); n["c:" + t.label] = (n["c:" + t.label] || 0) + 1; saveSettings(); t.fn(); };
  const item = (t) => style === "detail"
    ? h("tr", {}, h("td", { class: "tw-name" }, svgIcon(t.pic), h("a", { class: "objlink", onclick: launch(t) }, t.label)), h("td", {}, t.desc))
    : h("div", { class: "tw-ticon " + style, title: t.desc, onclick: launch(t) }, h("div", { class: "pic", html: t.pic }),
      h("div", {}, h("a", { class: "objlink" }, t.label), style === "tile" ? h("div", { class: "hint" }, t.desc) : null));
  const block = (list) => style === "detail"
    ? h("table", { class: "details tw-table" }, h("tbody", {}, ...list.map(item)))
    : h("div", { class: "tw-icons" }, ...list.map(item));
  const sorted = tasks.slice().sort((a, b) => a.label.localeCompare(b.label));
  if (order === "alphabetical") return h("div", { class: "tw-page" }, block(sorted));
  const cats = [...new Set(sorted.map((t) => t.cat))].sort();
  return h("div", { class: "tw-page" }, ...cats.flatMap((c) => [h("h3", {}, c), block(sorted.filter((t) => t.cat === c))]));
}

// ------------------------------------------------------------ tasks index

function permitted(t) {
  if (t.target === "none") return "";
  if (t.target === "any") return "All objects";
  const kinds = t.target === "both" ? ["cpc", "image"] : [].concat(t.target);
  return kinds.map((k) => ({ cpc: SE() ? "System" : "Systems", image: "Partitions", cp: "Processors", chpid: "Channels" }[k])).join(", ");
}

function tasksIndexPage() {
  tw.toolbar.style.display = "";
  tw.filter.style.display = "";
  tw.footer.style.display = "";
  tw.pad.style.display = "none";
  const ids = [...new Set(taskLists().flatMap(([, tl]) => tl.tasks))].filter((id) => TASKS[id]);
  const counts = setting("taskCounts", {});
  let rows = [
    ...ids.map((id) => ({ label: TASKS[id].label, pic: TASKS[id].icon, perm: permitted(TASKS[id]), count: counts[id] || 0, desc: TASKS[id].help, id })),
    ...consoleTaskList().map((t) => ({ label: t.label, pic: t.pic, perm: "", count: counts["c:" + t.label] || 0, desc: t.desc, con: t })),
  ];
  const total = rows.length;
  const kinds = ["", ...new Set(rows.map((r) => r.perm).filter(Boolean).flatMap((p) => p.split(", ")))];
  const kindSel = h("select", { onchange: (e) => { T.indexKind = e.target.value; render(); } },
    ...kinds.map((k) => h("option", { value: k, selected: k === T.indexKind }, k ? `Permitted: ${k}` : "All permitted objects")));
  const q = tw.filter.value.trim().toLowerCase();
  if (q) rows = rows.filter((r) => `${r.label} ${r.perm} ${r.desc}`.toLowerCase().includes(q));
  if (T.indexKind) rows = rows.filter((r) => r.perm.split(", ").includes(T.indexKind) || r.perm === "All objects");
  const key = T.sort ? ["label", "perm", "count", "desc"][T.sort.col + 1] : "label";
  rows.sort((a, b) => (T.sort ? T.sort.dir : 1) * String(a[key]).localeCompare(String(b[key]), undefined, { numeric: true }));
  const th = (label, col) => h("th", { onclick: () => { T.sort = T.sort && T.sort.col === col ? (T.sort.dir > 0 ? { col, dir: -1 } : null) : { col, dir: 1 }; render(); } },
    label, T.sort && T.sort.col === col ? (T.sort.dir > 0 ? " ▲" : " ▼") : "");
  const open = (r) => () => {
    if (r.con) { const n = S.settings.taskCounts || (S.settings.taskCounts = {}); n["c:" + r.label] = (n["c:" + r.label] || 0) + 1; saveSettings(); return r.con.fn(); }
    const t = TASKS[r.id];
    if (t.target === "none" || t.target === "any") return runTask(r.id, []);
    chooseTargets(r.id);
  };
  const scroll = tw.table.scrollTop;
  put(tw.table, h("table", { class: "details tw-table" },
    h("thead", {}, h("tr", {}, th("Name", -1), th("Permitted Objects", 0), th("Count", 1), th("Description", 2))),
    h("tbody", {}, ...rows.map((r) => h("tr", {},
      h("td", { class: "tw-name" }, svgIcon(r.pic), h("a", { class: "objlink", onclick: open(r) }, r.label)),
      h("td", {}, r.perm), h("td", { class: "num" }, String(r.count)), h("td", { class: "tw-desc" }, r.desc))))));
  tw.table.scrollTop = scroll;
  put(tw.tools, kindSel, h("button", { onclick: () => { S.settings.taskCounts = {}; saveSettings(); render(); } }, "Reset Task Launch Count"));
  tw.footer.textContent = `Total: ${total}` + (q || T.indexKind ? `   Filtered: ${rows.length}` : "");
}

// A task opened from the Tasks Index asks for its targets.
function chooseTargets(id) {
  const t = TASKS[id];
  const kinds = t.target === "both" ? ["cpc", "image"] : [].concat(t.target);
  const objs = anyObjects().filter((o) => kinds.includes(o.kind));
  if (!objs.length) return showError(`There are no objects that ${t.label} can be performed on.`, t.label);
  const multi = !singleSelect();
  const boxes = objs.map((o) => h("input", { type: multi ? "checkbox" : "radio", name: "tw-targets" }));
  const win = WM.create({
    title: `${t.label} - Target Selection`, width: 520, height: 420, icon: t.icon, noMin: true,
    content: (c) => c.append(
      h("p", {}, `Select the objects to perform ${t.label} on.`),
      h("div", { class: "listbox sunken" }, h("table", { class: "details" },
        h("thead", {}, h("tr", {}, h("th", {}, "Select"), h("th", {}, "Name"), h("th", {}, "Status"))),
        h("tbody", {}, ...objs.map((o, i) => h("tr", { onclick: (e) => { if (e.target !== boxes[i]) boxes[i].checked = multi ? !boxes[i].checked : true; } },
          h("td", {}, boxes[i]), h("td", {}, objName(o)), h("td", {}, objStatus(o))))))),
      h("div", { class: "buttons right" },
        h("button", { class: "default", onclick: () => {
          const chosen = objs.filter((o, i) => boxes[i].checked);
          if (!chosen.length) return showError("Select one or more objects.", t.label);
          win.close(); runTask(id, chosen);
        } }, "OK"),
        h("button", { onclick: () => win.close() }, "Cancel"))),
  });
}
