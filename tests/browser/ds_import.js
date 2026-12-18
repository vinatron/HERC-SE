// The DS8884 GUI's Import Volume dialog (HERC-SE extension): it lists the
// import directory, refuses a broken image, and imports one as a volume.
// Env: URL (the storage console, admin's password PASSWORD; a CKD pool P0,
// LCU 80; sysres.cckd and broken.img in its import directory).
const { check, browser, watch, run } = require("./lib");
const { URL, PASSWORD } = process.env;

run(async (keep) => {
  const b = keep(await browser());
  const p = watch(await b.newPage({ viewport: { width: 1400, height: 900 } }), "DS GUI");
  await p.goto(URL + "/");
  await p.waitForSelector(".logon-card");
  await p.fill("[name=user]", "admin"); await p.fill("[name=password]", PASSWORD); await p.click(".go");
  await p.waitForSelector("#shell:not(.hidden) .page", { timeout: 15000 });
  await p.evaluate(() => show("volumes"));
  await p.waitForTimeout(500);
  await p.evaluate(() => importVolume());
  await p.waitForSelector(".dlg select[name=file]");
  const text = await p.textContent(".dlg:has(select[name=file])");        // the setup wizard may be open behind it
  check("the image is listed with its type and size", /sysres\.cckd \(3390, 50 cylinders, compressed\)/.test(text), text.slice(0, 300));
  check("a broken image is listed with the reason", /broken\.img: The file is not a DASD image/.test(text));
  check("only CKD pools for a CKD image", (await p.$$eval(".dlg select[name=pool] option", (o) => o.map((x) => x.textContent))).join() === "P0");
  await p.fill(".dlg [name=id]", "8010"); await p.fill(".dlg [name=volser]", "SYSRES");
  await p.click('.dlg .ft button:has-text("Import")');
  await p.waitForSelector(".dlg.task .status", { timeout: 15000 });
  await p.waitForFunction(() => /finished|completed|successfully/i.test(document.querySelector(".dlg.task .status")?.textContent || ""), null, { timeout: 30000 }).catch(() => {});
  check("the task succeeded", /success|finished|completed/i.test(await p.textContent(".dlg.task")), (await p.textContent(".dlg.task")).slice(0, 300));
  await p.click('.dlg.task .ft button:has-text("Close")');
  await p.waitForTimeout(800);
  const vols = await p.evaluate(() => S.volumes.map((v) => `${v.id}:${v.volser}:${v.cyl}`));
  check("the volume is in the storage system", vols.includes("8010:SYSRES:50"), vols.join(" "));
});
