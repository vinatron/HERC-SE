// The tape library's Management Interface: logon, pages, sortable tables and
// Customize Columns, drives (stand-alone mount, unmount, previous volume),
// volumes, Service Prep, the LI REQ Command panel, Grid Summary, roles.
// Env: URL (the tape console, admin's password already set to PASSWORD).
const { check, browser, watch, run } = require("./lib");
const { URL, PASSWORD } = process.env;

run(async (keep) => {
  const b = keep(await browser());
  const ctx = await b.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
  const p = watch(await ctx.newPage(), "MI");
  await p.goto(URL + "/");
  await p.waitForSelector(".card [name=user]");
  await p.fill("[name=user]", "admin"); await p.fill("[name=password]", "wrong"); await p.click(".card button");
  await p.waitForTimeout(1500);
  check("wrong password refused", /not valid/i.test(await p.textContent(".card .err")));
  await p.fill("[name=password]", PASSWORD); await p.click(".card button");
  await p.waitForSelector("#shell:not(.hidden) .page");
  const go = async (k, page) => { await p.hover(`#rail .ic[data-k="${k}"]`); await p.click(`.fly .o[data-p="${page}"]`); await p.waitForTimeout(300); };
  // a dialog's button: wait until the dialog closed (its action and the page's refresh are done) or shows an error
  const btn = async (t) => {
    await p.click(`#veil .ft button:has-text("${t}")`);
    await p.waitForFunction(() => { const v = document.querySelector("#veil"); return !v || v.classList.contains("hidden") || (v.querySelector(".err")?.textContent || "").trim(); },
      null, { timeout: 8000 }).catch(() => {});
    await p.waitForTimeout(200);
  };
  const menu = async (t) => {
    await p.click("#acts");
    const item = p.locator(`.menu div:has-text("${t}")`).first();
    await item.waitFor({ state: "visible", timeout: 5000 });
    await item.click(); await p.waitForTimeout(300);
  };
  const heads = async (id) => p.$$eval(`#${id} thead th`, (r) => r.map((x) => x.innerText.replace(/[▲▼]/g, "").trim()));
  const err = async () => ((await p.textContent("#veil .err").catch(() => "")) || "").trim();

  check("breadcrumb", /Systems › Cluster Summary/.test(await p.textContent("#top .crumb")));
  await go("settings", "hosts");
  await p.click("#add"); await p.fill("#veil [name=n]", "CPC1"); await btn("Add");
  check("host added", (await p.$$eval("#ht tbody tr", (r) => r.map((x) => x.cells[0].innerText))).includes("CPC1"));
  await go("virtual", "volumes");
  await p.click("#ins"); await p.fill("#veil [name=f]", "P00000"); await p.fill("#veil [name=l]", "P00004"); await btn("Insert");
  // the table is drawn again once the insert is done (later on a slow machine)
  await p.waitForFunction(() => /Total: 5/.test(document.querySelector(".tfoot")?.textContent || ""), null, { timeout: 15000 }).catch(() => {});
  check("volumes inserted", /Total: 5/.test(await p.textContent(".tfoot")));
  await p.click("#ins"); await p.fill("#veil [name=f]", "P00003"); await p.fill("#veil [name=n]", "1"); await btn("Insert");
  check("insert of an existing volume refused", /TL0106E/.test(await err())); await btn("Cancel");

  await go("virtual", "drives");
  check("drive columns as the MI", (await heads("dt")).join(",") === "Address,Host Device Number,Mounted Volume,State,Time On Drive,Cache Mount Cluster,Mount Type,Previously Mounted Volume");
  await p.click('#dt tr[data-i="0"]'); await menu("Stand-alone Mount"); await p.fill("#veil [name=v]", "P00002"); await btn("Mount");
  await p.click('#dt tr[data-i="0"]'); await menu("Unmount"); await btn("Unmount");
  await p.click('#dt tr[data-i="0"]'); await menu("Stand-alone Mount"); await p.fill("#veil [name=v]", "P00003"); await btn("Mount");
  const row0 = await p.$eval('#dt tr[data-i="0"]', (x) => [...x.cells].map((c) => c.innerText));
  check("mounted volume and previous volume", row0[2] === "P00003" && row0[7] === "P00002", row0.join("|"));
  await p.click('#dt th[data-k="name"]'); await p.click('#dt th[data-k="name"]');
  check("sorted descending", (await p.$eval("#dt tbody tr", (x) => x.cells[0].innerText)) === "VTD0FF");
  await p.click('#dt th[data-k="name"]');
  await menu("Customize Columns");
  await p.check('.cols input[data-k="host_name"]'); await p.uncheck('.cols input[data-k="time"]');
  await p.mouse.click(1300, 860); await p.waitForTimeout(200);
  const h = await heads("dt");
  check("Customize Columns", h.includes("Host") && !h.includes("Time On Drive"), h.join(","));
  await p.reload(); await p.waitForSelector("#shell:not(.hidden) .page"); await go("virtual", "drives");
  check("columns kept after a reload", (await heads("dt")).includes("Host"));

  // Service Prep refuses mounts
  await go("systems", "cluster");
  await p.click('.csum [data-part="node"]'); await p.waitForTimeout(200);
  check("cluster part details", /Server/.test(await p.textContent("#part h4")));
  await menu("Service Prep"); await btn("Service Prep");
  check("Service Prep", (await p.textContent("#cstate")) === "Service Prep" && /Service Prep/.test(await p.textContent("#g-health span")));
  await go("virtual", "drives");
  await p.click('#dt tr[data-i="1"]'); await menu("Stand-alone Mount"); await p.fill("#veil [name=v]", "P00004"); await btn("Mount");
  check("mount refused in Service Prep", /TL0801E/.test(await err())); await btn("Cancel");
  // LI REQ panel
  await p.click("#lireq-b"); await p.fill("#lq-kw", "STATUS"); await p.press("#lq-kw", "Enter"); await p.waitForTimeout(600);
  check("LI REQ panel", /CBR1280I[\s\S]*CLUSTER STATE: SERVICE PREP/.test(await p.textContent("#lq-out")));
  await p.click("#lq-x");
  await go("systems", "cluster"); await menu("Cluster State > Online"); await btn("Online");
  check("Online again", (await p.textContent("#cstate")) === "Online");
  await p.click("#top .bell"); await p.waitForTimeout(300);
  check("event bell opens Events", (await p.textContent(".page h3")).trim() === "Events");
  await p.click('#top .crumb a[data-p="grid"]'); await p.waitForTimeout(300);
  check("Grid Summary", /Online/.test(await p.$eval("#gr0", (x) => x.innerText)));
  await menu("Grid Key");
  check("grid key shown", /[A-Za-z0-9_-]{30,}/.test(await p.textContent("#veil .bd")));
  await btn("Close");
  await menu("Join Grid"); await p.fill("#veil [name=u]", "http://127.0.0.1:1"); await p.fill("#veil [name=k]", "x"); await btn("Join");
  check("Join Grid refused while this cluster has volumes", /TL0605E/.test(await err()), await err()); await btn("Cancel");

  await go("settings", "clusterset");
  const [dl] = await Promise.all([p.waitForEvent("download"), p.click("#bk")]);
  check("Download Backup", /\.tar\.gz$/.test(dl.suggestedFilename()), dl.suggestedFilename());

  // R10: expire hold, logical WORM, Copy Export
  await go("virtual", "categories"); await p.click("#add");
  await p.fill("#veil [name=id]", "0012"); await p.fill("#veil [name=n]", "HELD"); await p.check("#veil [name=s]");
  await p.fill("#veil [name=eh]", "24"); await p.check("#veil [name=hold]"); await btn("Add");
  check("category with an expire hold", /24 h, hold/.test(await p.textContent("#ct")));
  await go("constructs", "dc"); await p.click("#add");
  await p.fill("#veil [name=n]", "WORMDC"); await p.check("#veil [name=w]"); await btn("Add");
  check("data class with logical WORM", /WORMDC[\s\S]*Yes/.test(await p.textContent("#cn")));
  await go("virtual", "volumes");
  await p.click('#vt tr[data-v="P00000"]'); await p.click('#vt tr[data-v="P00001"]', { modifiers: ["Control"] });
  await menu("Copy Export"); 
  const [ce] = await Promise.all([p.waitForEvent("download"), btn("Export")]);
  check("Copy Export download", /-export-.*\.tar\.gz$/.test(ce.suggestedFilename()), ce.suggestedFilename());
  const cePath = require("path").join(require("os").tmpdir(), `ce-${process.pid}.tar.gz`); await ce.saveAs(cePath);
  await p.click("#cimp"); await p.setInputFiles("#veil [name=f]", cePath); await btn("Import"); await p.waitForTimeout(500);
  check("Copy Export Import skips volumes it has", /Skipped 2/.test(await p.textContent("#veil .bd")), await p.textContent("#veil .bd"));
  await p.click("#veil .ft button"); await p.waitForTimeout(300);
  require("fs").unlinkSync(cePath);

  // a read-only user may look, not change
  await go("access", "users");
  await p.click("#add"); await p.fill("#veil [name=n]", "viewer"); await p.fill("#veil [name=p]", "Start123x");
  await p.selectOption("#veil [name=r]", "monitor"); await btn("Add");
  await p.click("#top .user"); await p.click('.menu div:has-text("Log out")');
  await p.waitForSelector(".card [name=user]");
  await p.fill("[name=user]", "viewer"); await p.fill("[name=password]", "Start123x"); await p.click(".card button");
  await p.waitForSelector("[name=new]"); await p.fill("[name=new]", "Start456y"); await p.fill("[name=confirm]", "Start456y"); await p.click(".card button");
  await p.waitForSelector("#shell:not(.hidden) .page");
  await go("virtual", "categories"); await p.click("#add"); await p.waitForTimeout(300);
  check("read-only user refused", /not allow/i.test(await p.textContent("#veil .bd"))); await btn("Close");
});
