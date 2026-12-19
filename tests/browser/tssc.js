// The tape library's service console (TSSC): role checks at logon, Service
// Prep, the health check finding a missing volume file, service events
// (call home, close, reopen), call home settings, remote support, data
// collection, code levels.
// Env: URL, PASSWORD (admin's), CACHE (the tape volume cache directory);
// users ssr1 (Service Representative) and oper1 (Operator), both Start123x.
const fs = require("fs");
const { check, browser, watch, run } = require("./lib");
const { URL, PASSWORD, CACHE } = process.env;

run(async (keep) => {
  const b = keep(await browser());
  const ctx = await b.newContext({ viewport: { width: 1400, height: 880 }, acceptDownloads: true });
  // first logons change the passwords (at the API, as the MI would)
  for (const u of ["ssr1", "oper1"]) {
    const r = ctx.request;
    await r.post(URL + "/api/login", { data: { user: u, password: "Start123x" } });
    await r.post(URL + "/api/password", { data: { old: "Start123x", new: "Start456y" } });
    await r.post(URL + "/api/logout", { data: {} });
  }
  const p = watch(await ctx.newPage(), "TSSC");
  const logon = async (u, pw) => {
    await p.goto(URL + "/tssc"); await p.waitForSelector("#logon [name=user]");
    await p.fill("[name=user]", u); await p.fill("[name=password]", pw); await p.click("#logon button"); await p.waitForTimeout(800);
  };
  const nav = async (k) => { await p.click(`#tree .it[data-p="${k}"]`); await p.waitForTimeout(300); };
  const msg = async (k) => (await p.textContent(`#msg-${k}`)).trim();

  await logon("oper1", "Start456y");
  check("operator refused", /no access/.test(await p.textContent("#logon .err")));
  await logon("ssr1", "Start456y");
  check("service representative logged on", /Service Representative/.test(await p.textContent("#banner")));
  await p.click("#prep"); await p.waitForTimeout(400);
  check("Service Prep", (await p.textContent("#st")) === "Service Prep");
  await p.click("#online"); await p.waitForTimeout(400);
  check("Online", (await p.textContent("#st")) === "Online");

  await nav("health"); await p.click("#runhc"); await p.waitForTimeout(800);
  check("health check passes", (await p.textContent("#hcsum")) === "all checks passed");
  fs.unlinkSync(`${CACHE}/V00002.het`);
  await p.click("#runhc"); await p.waitForTimeout(800);
  check("health check finds the missing file", (await p.textContent("#hcsum")) === "failures");
  await nav("problems");
  const rows = await p.$$eval("#pt tbody tr[data-id]", (r) => r.map((x) => x.cells[1].innerText));
  check("service event TS0301 opened", rows.includes("TS0301"), rows.join(","));
  await p.click('#pt tbody tr:has-text("TS0301")');
  await p.fill("#note", "volume file restored"); await p.click("#pcall"); await p.waitForTimeout(400);
  check("call home recorded, nothing sent", /nothing was sent/.test(await msg("p")));
  await p.click("#pclose"); await p.waitForTimeout(400);
  check("closed", /is closed/.test(await msg("p")));
  await p.check('[name=f][value="closed"]'); await p.waitForTimeout(200);
  await p.click('#pt tbody tr:has-text("TS0301")'); await p.click("#preopen"); await p.waitForTimeout(400);
  check("reopened", /open again/.test(await msg("p")));

  await nav("callhome");
  await p.check("[name=enabled]"); await p.click("#save"); await p.waitForTimeout(300);
  check("call home needs contact details", /TL0912E/.test(await msg("ch")));
  await p.fill("[name=company]", "Lab"); await p.fill("[name=contact]", "Ops"); await p.fill("[name=phone]", "555-0100");
  await p.fill("[name=country]", "usa"); await p.click("#save"); await p.waitForTimeout(300);
  check("a refused save keeps what was typed", /TL0911E/.test(await msg("ch")) && (await p.inputValue("[name=company]")) === "Lab");
  await p.fill("[name=country]", "US"); await p.click("#save");
  // the page is drawn again once saved: Test Call Home is enabled then
  await p.waitForFunction(() => /Saved/.test(document.querySelector("#msg-ch")?.textContent || "") && !document.querySelector("#test")?.disabled, null, { timeout: 15000 });
  await p.click("#test");
  await p.waitForFunction(() => /nothing was sent|TL09/.test(document.querySelector("#msg-ch")?.textContent || ""), null, { timeout: 15000 }).catch(() => {});
  check("call home test", /nothing was sent/.test(await msg("ch")), await msg("ch"));
  await nav("remote"); await p.click("#allow"); await p.waitForTimeout(300);
  check("remote support allowed", (await p.textContent("#rs")) === "Allowed");

  await nav("collect");
  const [dl] = await Promise.all([p.waitForEvent("download"), p.click("#col")]);
  check("data collection downloads a .tar.gz", /\.tar\.gz$/.test(dl.suggestedFilename()), dl.suggestedFilename());
  await nav("levels");
  check("code levels", /HERC-SE/.test(await p.textContent("#lv")));
});
