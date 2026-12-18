// Window manager and small widget helpers for the workplace desktop.

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "html") el.innerHTML = v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const c of children.flat(Infinity)) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

const WM = (() => {
  const desktop = () => document.getElementById("desktop");
  let z = 10;
  let cascade = 0;
  const windows = new Set();

  // Tell the Active Tasks view and the Window List that windows changed.
  function changed() {
    if (WM.onchange) WM.onchange();
    if (listWin) refreshList();
  }

  function focus(win) {
    for (const w of windows) w.el.classList.remove("active");
    win.el.classList.add("active");
    win.el.style.zIndex = ++z;
    if (win.icon) { win.icon.remove(); win.icon = null; win.el.style.display = ""; changed(); }
  }

  function create(opts) {
    const d = desktop().getBoundingClientRect();
    const width = Math.min(opts.width || 520, d.width - 20);
    const height = Math.min(opts.height || 360, d.height - 20);
    cascade = (cascade + 1) % 8;
    const x = opts.x ?? Math.max(4, (d.width - width) / 2 - 80 + cascade * 24);
    const y = opts.y ?? Math.max(4, (d.height - height) / 2 - 60 + cascade * 24);
    const titleEl = h("div", { class: "title" }, opts.title || "");
    const client = h("div", { class: "client" });
    const el = h("div", { class: "window", style: { left: x + "px", top: y + "px", width: width + "px", height: height + "px" } });
    const win = { el, client, opts, title: opts.title, icon: null };
    const bar = h("div", { class: "titlebar" },
      h("div", { class: "sysmenu", title: "Window menu", onclick: (e) => { e.stopPropagation(); sysMenu(win, e.currentTarget); } }),
      titleEl,
      opts.noMin ? null : h("div", { class: "tbtn min", title: "Minimize", onclick: (e) => { e.stopPropagation(); minimize(win); } }),
      opts.noMax ? null : h("div", { class: "tbtn max", title: "Maximize", onclick: (e) => { e.stopPropagation(); el.classList.toggle("maximized"); } }),
      opts.noClose ? null : h("div", { class: "tbtn close", title: "Close", onclick: (e) => { e.stopPropagation(); close(win); } }),
    );
    el.append(bar);
    if (opts.menu) el.append(menubar(opts.menu));
    el.append(client);
    if (opts.status) { win.statusEl = h("div", { class: "statusline" }); el.append(win.statusEl); }
    const grip = h("div", { class: "resize" });
    el.append(grip);
    el.addEventListener("mousedown", () => focus(win), true);
    bar.addEventListener("dblclick", () => { if (!opts.noMax) el.classList.toggle("maximized"); });
    drag(bar, (dx, dy, start) => { el.style.left = start.l + dx + "px"; el.style.top = Math.max(0, start.t + dy) + "px"; },
      () => ({ l: el.offsetLeft, t: el.offsetTop }));
    drag(grip, (dx, dy, start) => { el.style.width = Math.max(260, start.w + dx) + "px"; el.style.height = Math.max(120, start.h + dy) + "px"; },
      () => ({ w: el.offsetWidth, h: el.offsetHeight }));
    win.setTitle = (t) => { titleEl.textContent = t; win.title = t; changed(); };
    win.close = () => close(win);
    win.setStatus = (...parts) => { if (win.statusEl) win.statusEl.replaceChildren(...parts.map((p) => h("span", {}, p))); };
    if (opts.content) opts.content(client, win);
    desktop().append(el);
    windows.add(win);
    focus(win);
    const first = el.querySelector("input:not([type=hidden]), select, textarea");
    if (first && !opts.noAutofocus) setTimeout(() => first.focus(), 0);
    changed();
    return win;
  }

  function drag(handle, move, init) {
    handle.addEventListener("mousedown", (e) => {
      if (e.button !== 0 || e.target.closest(".tbtn, .sysmenu")) return;
      if (handle.closest(".window").classList.contains("maximized")) return;
      e.preventDefault();
      const sx = e.clientX, sy = e.clientY, start = init();
      const mm = (ev) => move(ev.clientX - sx, ev.clientY - sy, start);
      const mu = () => { document.removeEventListener("mousemove", mm); document.removeEventListener("mouseup", mu); };
      document.addEventListener("mousemove", mm);
      document.addEventListener("mouseup", mu);
    });
  }

  function close(win) {
    if (win.opts.onClose && win.opts.onClose(win) === false) return;
    const wasActive = win.el.classList.contains("active");
    win.el.remove();
    if (win.icon) win.icon.remove();
    windows.delete(win);
    // as on OS/2, the window below the closed one becomes the active window
    if (wasActive) {
      const next = [...windows].filter((w) => !w.icon).sort((a, b) => (Number(b.el.style.zIndex) || 0) - (Number(a.el.style.zIndex) || 0))[0];
      if (next) focus(next);
    }
    changed();
  }

  function minimize(win) {
    if (win.icon) return;
    win.el.style.display = "none";
    win.icon = h("div", { class: "icon deskicon", style: { position: "static", color: "#fff" }, ondblclick: () => focus(win) },
      h("div", { class: "pic", html: win.opts.icon || ICONS.active }), h("div", { class: "label" }, win.title));
    document.getElementById("minimized").append(win.icon);
    win.el.classList.remove("active");
    changed();
  }

  function sysMenu(win, anchor) {
    popup(anchor, [
      ["Restore", () => win.el.classList.remove("maximized")],
      ["Minimize", () => minimize(win)],
      ["Maximize", () => win.el.classList.add("maximized")],
      null,
      ["Close", () => close(win), { disabled: !!win.opts.noClose }],
      null,
      ["Window List", windowList],
    ]);
  }

  // ------------------------------------------------------------ window list
  // As on the OS/2 desktop: every open window, minimized or behind others.
  // Ctrl+Esc or "Window List" on a window's system menu opens it; double-click
  // or Enter shows a window; the pop-up menu shows, hides, closes, tiles and
  // cascades windows.
  let listWin = null, listBody = null, listSel = null;
  const listed = () => [...windows].filter((w) => w !== listWin);

  function windowList() {
    if (listWin) { focus(listWin); listBody.focus(); return; }
    listBody = h("div", { class: "listbox sunken winlist", tabindex: 0 });
    listBody.addEventListener("keydown", listKey);
    listWin = create({
      title: "Window List", width: 380, height: 300, icon: ICONS.active, status: true, noAutofocus: true,
      onClose: () => { listWin = null; listBody = null; listSel = null; },
      content: (c) => c.append(listBody),
    });
    listWin.isWindowList = true;
    listWin.setStatus("Double-click a window to show it; right-click for more");
    refreshList();
    setTimeout(() => listBody?.focus(), 0);
  }

  function refreshList() {
    const all = listed();
    if (!all.includes(listSel)) listSel = null;
    listBody.replaceChildren(...all.map((w) => {
      const row = h("div", { class: "winlist-row" + (w === listSel ? " selected" : "") + (w.icon ? " hidden" : "") },
        h("span", { class: "winlist-pic", html: w.opts.icon || ICONS.active }),
        h("span", { class: "winlist-title" }, String(w.title || "").trim() || "(untitled)"),
        w.icon ? h("span", { class: "winlist-state" }, "Hidden") : null);
      row.addEventListener("mousedown", () => selectRow(w));
      row.addEventListener("dblclick", () => show(w));
      row.addEventListener("contextmenu", (e) => {
        e.preventDefault(); selectRow(w);
        popup({ getBoundingClientRect: () => ({ left: e.clientX, bottom: e.clientY }) }, listMenu(w));
      });
      row.win = w;
      return row;
    }));
  }
  // Selecting only moves the highlight, so a double-click lands on the same row.
  function selectRow(w) {
    listSel = w;
    for (const row of listBody.children) row.classList.toggle("selected", row.win === w);
  }

  function listMenu(w) {
    return [
      ["Show", () => show(w)],
      ["Hide", () => minimize(w), { disabled: !!w.opts.noMin || !!w.icon }],
      ["Close", () => close(w), { disabled: !!w.opts.noClose }],
      null,
      ["Tile", tile],
      ["Cascade", cascadeAll],
    ];
  }

  function show(w) {
    restore(w);
    w.el.scrollIntoView?.({ block: "nearest" });
  }

  function listKey(e) {
    const all = listed();
    if (!all.length) return;
    let i = all.indexOf(listSel);
    if (e.key === "ArrowDown") i = Math.min(all.length - 1, i + 1);
    else if (e.key === "ArrowUp") i = Math.max(0, i - 1);
    else if (e.key === "Home") i = 0;
    else if (e.key === "End") i = all.length - 1;
    else if (e.key === "Enter" && listSel) { e.preventDefault(); show(listSel); return; }
    else if (e.key === "Delete" && listSel && !listSel.opts.noClose) { close(listSel); return; }
    else return;
    e.preventDefault();
    selectRow(all[Math.max(0, i)]);
  }

  // Tile and Cascade arrange the task windows (not the workplace, which
  // fills the desktop, nor the Window List itself).
  const arrangeable = () => listed().filter((w) => !w.opts.workplace && !w.icon);
  function tile() {
    const ws = arrangeable(), d = desktop().getBoundingClientRect();
    if (!ws.length) return;
    const cols = Math.ceil(Math.sqrt(ws.length)), rows = Math.ceil(ws.length / cols);
    const w = Math.floor(d.width / cols), hgt = Math.floor(d.height / rows);
    ws.forEach((win, i) => {
      win.el.classList.remove("maximized");
      Object.assign(win.el.style, { left: (i % cols) * w + "px", top: Math.floor(i / cols) * hgt + "px",
        width: w - 2 + "px", height: hgt - 2 + "px" });
      focus(win);
    });
  }
  function cascadeAll() {
    const ws = arrangeable(), d = desktop().getBoundingClientRect();
    ws.forEach((win, i) => {
      win.el.classList.remove("maximized");
      const w = Math.min(win.el.offsetWidth, d.width - 40), hgt = Math.min(win.el.offsetHeight, d.height - 40);
      Object.assign(win.el.style, { left: Math.min(i * 26, d.width - w) + "px", top: Math.min(i * 26, d.height - hgt) + "px" });
      focus(win);
    });
  }

  // Ctrl+Esc, as on OS/2.
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault(); e.stopPropagation();
      if (windows.size) windowList();
    }
  }, true);

  // Pop-up menu.  An item is [label, action] or [label, [sub-items]] for a
  // cascaded menu (shown with an arrow), with an optional third element
  // {disabled, checked}.  null is a separator.
  function popup(anchor, items) {
    closeMenus();
    const r = anchor.getBoundingClientRect();
    const m = buildMenu(items, 0);
    Object.assign(m.style, { position: "fixed", left: r.left + "px", top: r.bottom + "px" });
    document.body.append(m);
    fit(m);
    setTimeout(() => document.addEventListener("click", closeMenus, { once: true }), 0);
  }
  function fit(m) {
    const b = m.getBoundingClientRect();
    if (b.bottom > innerHeight) m.style.top = Math.max(0, innerHeight - b.height - 2) + "px";
    if (b.right > innerWidth) m.style.left = Math.max(0, innerWidth - b.width - 2) + "px";
  }
  function buildMenu(items, level) {
    const m = h("div", { class: "menu raised", "data-level": level });
    for (const it of items) {
      if (!it) { m.append(h("hr")); continue; }
      const [label, act, o = {}] = it;
      const cascade = Array.isArray(act);
      const el = h("div", { class: [o.disabled ? "disabled" : "", cascade ? "cascade" : ""].join(" ") },
        h("span", { class: "check" }, o.checked ? "\u2713" : ""), h("span", {}, label), h("span", { class: "arrow-r" }, cascade ? "\u25BA" : ""));
      el.addEventListener("mouseenter", () => {
        document.querySelectorAll("body > .menu").forEach((x) => { if (+x.dataset.level > level) x.remove(); });
        m.querySelectorAll(".open").forEach((x) => x.classList.remove("open"));
        if (cascade && !o.disabled && act.length) {
          el.classList.add("open");
          const sub = buildMenu(act, level + 1), rb = el.getBoundingClientRect();
          Object.assign(sub.style, { position: "fixed", left: rb.right - 2 + "px", top: rb.top - 3 + "px" });
          document.body.append(sub);
          fit(sub);
        }
      });
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        if (cascade || o.disabled) return;
        closeMenus(); act();
      });
      m.append(el);
    }
    return m;
  }
  function closeMenus() {
    document.querySelectorAll("body > .menu").forEach((m) => m.remove());
    document.querySelectorAll(".menubar > div.open").forEach((m) => m.classList.remove("open"));
  }

  function menubar(menus) {
    const bar = h("div", { class: "menubar" });
    for (const [name, items] of menus) {
      const item = h("div", { onclick: (e) => { e.stopPropagation(); popup(item, typeof items === "function" ? items() : items); item.classList.add("open"); } }, name);
      bar.append(item);
    }
    return bar;
  }

  function restore(win) {
    focus(win);
  }
  const isMinimized = (win) => !!win.icon;

  return { create, close, focus, popup, restore, minimize, isMinimized, windowList, windows, onchange: null };
})();

// ---------------------------------------------------------------- dialogs

function messageBox(title, text, buttons = [["OK", null]], opts = {}) {
  return new Promise((resolve) => {
    const win = WM.create({
      title, width: opts.width || 420, height: opts.height || 190, noMax: true, noMin: true,
      onClose: () => resolve(null),
      content: (c) => {
        c.append(h("div", { style: { display: "flex", gap: "12px", flex: 1 } },
          h("div", { html: opts.icon || (opts.error ? ICONS.exceptions : ICONS.help), style: { flex: "none" } }),
          h("div", { style: { whiteSpace: "pre-wrap", userSelect: "text", overflow: "auto" } }, text)));
        c.append(h("div", { class: "buttons right" }, buttons.map(([label, value], i) =>
          h("button", { class: i === 0 ? "default" : "", onclick: () => { resolve(value ?? label); win.opts.onClose = null; win.close(); } }, label))));
        setTimeout(() => c.querySelector("button")?.focus(), 0);
      },
    });
  });
}
const showError = (text, title = "Error") => messageBox(title, text, [["OK", null]], { error: true });

// A notebook: tabs down the right-hand side, "Page n of m" and arrows at the bottom right.
function notebook(pages) {
  pages = pages.filter(Boolean);     // a page may be left out (null)
  let current = 0;
  const head = h("div", { class: "nb-head" });
  const body = h("div", { class: "nb-body" });
  const pageNo = h("span");
  const tabs = h("div", { class: "nb-tabs" });
  const show = (i) => {
    current = (i + pages.length) % pages.length;
    head.replaceChildren(h("span", {}, pages[current].title));
    body.replaceChildren(pages[current].el);
    pageNo.textContent = `Page ${current + 1} of ${pages.length}`;
    [...tabs.children].forEach((t, j) => t.classList.toggle("active", j === current));
  };
  pages.forEach((p, i) => tabs.append(h("div", { class: "nb-tab", onclick: () => show(i) }, p.tab || p.title)));
  const el = h("div", { class: "notebook" },
    h("div", { class: "nb-page" }, head, body,
      h("div", { class: "nb-foot" }, pageNo,
        h("button", { class: "arrow", title: "Previous page", onclick: () => show(current - 1) }, "◄"),
        h("button", { class: "arrow", title: "Next page", onclick: () => show(current + 1) }, "►"))),
    tabs);
  show(0);
  return { el, show };
}

function field(label, input, hint) {
  return [h("label", { for: input.id }, label), hint ? h("div", {}, input, " ", h("span", { class: "hint" }, hint)) : input];
}

function fmtTime(t) {
  const d = new Date(t * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getMonth() + 1)}/${p(d.getDate())}/${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
