// The storage console as an ESS 2105 (ESS Specialist) and as a RAMAC 2
// (3270-style operator console): logon, what they show of the volumes.
// Env: ESS_URL, RAMAC_URL (admin's password already set to PASSWORD; each
// has LCU 00 with volumes 0000-0001).
const { check, browser, watch, run } = require("./lib");
const { ESS_URL, RAMAC_URL, PASSWORD } = process.env;

run(async (keep) => {
  const b = keep(await browser());
  const ctx = await b.newContext({ viewport: { width: 1400, height: 900 } });
  // ESS Specialist
  const e = watch(await ctx.newPage(), "ESS");
  await e.goto(ESS_URL + "/");
  await e.waitForSelector("[name=user]");
  check("ESS: Enter Network Password", /Enter Network Password/.test(await e.textContent("#main")));
  await e.fill("[name=user]", "admin"); await e.fill("[name=password]", PASSWORD); await e.click("button[type=submit]");
  await e.waitForSelector('#nav button[data-k="alloc"]');
  const nav = await e.$$eval("#nav button", (r) => r.map((x) => x.textContent));
  check("ESS: the Specialist's tasks", ["Status", "Storage Allocation", "Copy Services"].every((t) => nav.includes(t)), nav.join(","));
  await e.click('#nav button[data-k="alloc"]'); await e.waitForTimeout(500);
  check("ESS: Storage Allocation shows LCU 00's volumes", /0000[\s\S]*0001/.test(await e.textContent("#main")));
  // RAMAC 2 operator console
  const r = watch(await ctx.newPage(), "RAMAC");
  await r.goto(RAMAC_URL + "/");
  await r.waitForSelector("input[name=user]");
  check("RAMAC: logon panel", /OPERATOR CONSOLE - LOGON/.test(await r.textContent("body")));
  await r.fill("input[name=user]", "admin"); await r.fill("input[name=pw]", PASSWORD); await r.keyboard.press("Enter");
  await r.waitForFunction(() => /SUBSYSTEM CONFIGURATION MENU/.test(document.body.textContent), null, { timeout: 15000 });
  check("RAMAC: logged on, 1 LCU and 2 CKD devices", /1 LCUS\s+2 CKD DEVICES/.test(await r.textContent("body")));
  await r.keyboard.press("F3");
  await r.waitForFunction(() => /LOGGED OFF/.test(document.body.textContent), null, { timeout: 15000 });
  check("RAMAC: F3 logs off", true);
});
