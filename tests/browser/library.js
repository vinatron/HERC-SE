// The physical library's GUI (/library) and the MI's back-end parts: turn
// the back end on, insert cartridges at the I/O station, premigration, a
// write that overflows the tape partition, Remove from Cache, recall on a
// stand-alone mount, drives offline, eject refused, reclaim, eject.
// Env: URL, PASSWORD (admin's), KEY (host CPC1's attachment key);
// virtual volumes V00000-V00003 in the insert category.
const crypto = require("crypto");
const { check, browser, watch, run } = require("./lib");
const { URL, PASSWORD, KEY } = process.env;

run(async (keep) => {
  const b = keep(await browser());
  const ctx = await b.newContext({ viewport: { width: 1400, height: 900 } });
  const R = ctx.request;
  await R.post(URL + "/api/login", { data: { user: "admin", password: PASSWORD } });
  const p = watch(await ctx.newPage(), "library");
  const nav = async (k) => { await p.click(`#side .i[data-p="${k}"]`); await p.waitForTimeout(300); };
  const btn = async (t) => { await p.click(`#veil .ft button:has-text("${t}")`); await p.waitForTimeout(500); };
  const dlgErr = async () => p.$eval("#veil", (v) => (v.classList.contains("hidden") ? "" : v.querySelector(".err").textContent));
  await p.goto(URL + "/library"); await p.waitForSelector("#shell:not(.hidden)");
  check("back end off at first", /back end is off/.test(await p.textContent("#body")));
  await nav("settings");
  await p.check("[name=en]"); await p.fill("[name=cap]", "2"); await p.fill("[name=part]", "1"); await p.click("#save");
  await p.waitForFunction(() => document.querySelector("#serr")?.textContent, null, { timeout: 15000 }).catch(() => {});
  check("settings saved", (await p.textContent("#serr")) === "Saved.", await p.textContent("#serr"));
  await nav("io");
  await p.click("#ins"); await p.fill("#veil [name=f]", "JE0001"); await p.fill("#veil [name=n]", "3"); await btn("Insert");
  check("cartridges in the I/O station", /JE0001 Inserted, not inventoried/.test(await p.$eval("#it tbody tr", (x) => x.innerText.replace(/\s+/g, " "))));
  await p.click("#close"); await p.waitForTimeout(4000);
  await nav("cartridges");
  const carts = await p.$$eval("#ct tbody tr", (r) => r.map((x) => x.cells[0].innerText + ":" + x.cells[3].innerText));
  check("inventoried, one filling by premigration", carts.length === 3 && carts.some((c) => c.endsWith("filling")), carts.join(" "));

  const blob = crypto.randomBytes(700 * 1024);
  const H = { Authorization: `Bearer ${KEY}` };
  for (const [i, v] of [[0, "V00001"], [1, "V00002"]]) {
    await R.post(URL + "/api/attach/mount", { headers: H, data: { drive: i, volser: v } });
    await R.put(URL + `/api/attach/volume/${v}`, { headers: H, data: blob });
    await R.post(URL + "/api/attach/demount", { headers: H, data: { drive: i, volser: v } });
  }
  await p.waitForTimeout(6000);
  await nav("system");
  check("slot drawing with a tooltip", /F1C01R01: JE0001/.test(await p.getAttribute('svg rect.s[data-tip^="F1C01R01"]', "data-tip")));

  const mi = watch(await ctx.newPage(), "MI");
  await mi.goto(URL + "/"); await mi.waitForSelector("#shell:not(.hidden) .page");
  const go = async (k, page) => { await mi.hover(`#rail .ic[data-k="${k}"]`); await mi.click(`.fly .o[data-p="${page}"]`); await mi.waitForTimeout(300); };
  check("MI back-end line", /TS4500-\w+ \(TS7700T/.test(await mi.textContent("#backend")));
  await go("virtual", "volumes");
  const states = async () => mi.$$eval("#vt tbody tr", (r) => Object.fromEntries(r.map((x) => [x.dataset.v, x.innerText])));
  let s = await states();
  check("a volume migrated when the partition overflowed", Object.values(s).some((t) => /Migrated/.test(t)), JSON.stringify(s));
  const pre = Object.keys(s).find((v) => /Premigrated/.test(s[v]));
  await mi.click(`#vt tr[data-v="${pre}"]`); await mi.click("#acts"); await mi.click('.menu div:has-text("Remove from Cache")');
  await mi.click('#veil .ft button:has-text("Remove")'); await mi.waitForTimeout(600);
  s = await states();
  check("Remove from Cache", /Migrated/.test(s[pre]), s[pre]);
  await go("virtual", "drives");
  await mi.click('#dt tr[data-i="9"]'); await mi.click("#acts"); await mi.click('.menu div:has-text("Stand-alone Mount")');
  await mi.fill("#veil [name=v]", pre); await mi.click('#veil .ft button:has-text("Mount")'); await mi.waitForTimeout(800);
  check("stand-alone mount recalls the volume", (await mi.$eval('#dt tr[data-i="9"]', (x) => x.cells[2].innerText)) === pre);

  await p.bringToFront(); await nav("drives");
  await p.click('#dt button[data-d="0"]'); await btn("Take Offline");
  check("drive offline", /offline/.test(await p.$eval("#dt tbody tr", (x) => x.cells[4].innerText)) && /1 drive\(s\) offline/.test(await p.textContent("#head .st")));
  await p.click('#dt button[data-d="0"]'); await btn("Bring Online");
  await nav("cartridges");
  const filling = (await p.$$eval("#ct tbody tr", (r) => r.filter((x) => x.cells[3].innerText === "filling").map((x) => x.dataset.v)))[0];
  await p.click(`#ct tr[data-v="${filling}"]`); await p.click("#ej"); await btn("Eject");
  check("eject of a cartridge with data refused", /TL1006E/.test(await dlgErr()));
  if (await dlgErr()) await btn("Cancel");
  // the back end's own work (premigration of rewritten volumes) must be done first:
  // it would otherwise refill the reclaimed cartridge at once
  for (let i = 0; i < 60 && (await (await R.get(URL + "/api/library/state")).json()).queue; i++) await p.waitForTimeout(500);
  await p.click(`#ct tr[data-v="${filling}"]`); await p.click("#rc"); await btn("Reclaim");
  const lib = await (await R.get(URL + "/api/library/state")).json();
  const c = lib.cartridges.find((x) => x.volser === filling);
  check("reclaimed cartridge is scratch", c.state === "scratch" && c.volumes === 0, JSON.stringify(c));
  await p.click(`#ct tr[data-v="${filling}"]`); await p.click("#ej"); await btn("Eject");
  await nav("io"); await p.click("#rem"); await btn("Remove");
  await nav("cartridges");
  check("ejected and removed", !(await p.$$eval("#ct tbody tr", (r) => r.map((x) => x.dataset.v))).includes(filling));
  await nav("events");
  check("events listed", (await p.$$eval("tbody tr", (r) => r.length)) > 5);
});
