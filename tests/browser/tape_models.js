// The tape console as a manual 3480 subsystem (tape.sh --model 3480): its
// banner, the pages it has, a host's mount request answered with Mount.
// Env: URL (admin's password already set to PASSWORD; a host CPC370 asked
// for T00001 on drive 2).
const { check, browser, watch, run } = require("./lib");
const { URL, PASSWORD } = process.env;

run(async (keep) => {
  const b = keep(await browser());
  const p = watch(await (await b.newContext({ viewport: { width: 1440, height: 900 } })).newPage(), "3480");
  await p.goto(URL + "/");
  await p.waitForSelector(".card [name=user]");
  check("logon card names the 3480", /3480/.test(await p.textContent(".card h1")));
  await p.fill("[name=user]", "admin"); await p.fill("[name=password]", PASSWORD); await p.click(".card button");
  await p.waitForSelector("#shell:not(.hidden) .page");
  check("banner", (await p.textContent("#top .product")) === "3480 Tape Subsystem Console");
  const rail = await p.$$eval("#rail .ic", (r) => r.map((x) => x.dataset.k));
  check("no constructs icon", !rail.includes("constructs"), rail.join(","));
  check("no LI REQ panel", await p.$eval("#lireq-b", (x) => x.classList.contains("hidden")));
  await p.hover('#rail .ic[data-k="virtual"]');
  const opts = await p.$$eval(".fly .o", (r) => r.map((x) => x.dataset.p));
  check("no categories page", opts.includes("drives") && !opts.includes("categories"), opts.join(","));
  await p.click('.fly .o[data-p="drives"]'); await p.waitForTimeout(300);
  check("mount request listed", /VTD002[\s\S]*CPC370[\s\S]*T00001/.test(await p.textContent("#rq")));
  await p.click("#rq a[data-m]"); await p.waitForTimeout(300);
  check("Mount dialog filled in", (await p.inputValue("#veil [name=v]")) === "T00001");
  await p.click('#veil .ft button:has-text("Mount")'); await p.waitForTimeout(800);
  check("request answered", /No mount requests/.test(await p.textContent("#rq")));
  check("cartridge on the drive", (await p.$eval('#dt tr[data-i="2"]', (x) => x.innerText)).includes("T00001"));
});
