// The SE's and HMC's windows for a tape library: Tape Libraries lists TL01,
// its scratch volumes and the partition's drive; the task is in the HMC's
// Configuration list and refused to OPERATOR; Mount Media's library list.
// Env: SE, HMC (consoles set up; CPC 0C0003 with tape library TL01 and image
// profile GUEST with 0580 = VTD000; the CPC defined on the HMC).
const { check, browser, watch, run } = require("./lib");
const { SE, HMC } = process.env;

async function logon(b, url, user = "SYSPROG") {
  const p = watch(await b.newPage({ viewport: { width: 1280, height: 800 } }), url === SE ? "SE" : "HMC");
  await p.goto(url + "/");
  await p.waitForSelector("input[type=password]");
  await (await p.$$("input"))[0].fill(user);
  await p.fill("input[type=password]", "PASSWORD");
  await p.keyboard.press("Enter");
  await p.waitForFunction("typeof S !== 'undefined' && S.cpcs && S.cpcs.length && S.workplace", null, { timeout: 20000 });
  await p.waitForTimeout(1000);
  await p.evaluate(() => { for (const w of [...WM.windows]) if (w !== S.workplace) w.close(); });
  return p;
}

run(async (keep) => {
  const b = keep(await browser());
  for (const url of [SE, HMC]) {
    const name = url === SE ? "SE" : "HMC";
    const p = await logon(b, url);
    if (url === HMC) check("Tape Libraries in the HMC's Configuration tasks", await p.evaluate("TASK_LISTS.hmc.config.tasks.includes('tape_libraries')"));
    await p.evaluate(`tapeLibrariesWindow([{ kind: "cpc", cpc: S.cpcs[0] }])`);
    await p.waitForTimeout(2500);
    await p.click("td:text-is('TL01')").catch(() => {});
    await p.waitForTimeout(800);
    const text = await p.evaluate(() => document.body.innerText);
    check(`${name}: Tape Libraries lists TL01 communicating`, /TL01[\s\S]*Communicating/.test(text));
    check(`${name}: the partition's drive`, /GUEST\s+0580\s+VTD000/.test(text));
    if (url === SE) {
      await p.click('button:has-text("Export...")');
      await p.waitForSelector('.window:last-of-type input[maxlength="6"]');
      await p.fill('.window:last-of-type input[maxlength="6"]', "L00001");
      await p.click('.window:last-of-type button:has-text("Export")');
      await p.waitForTimeout(1500);
      check("SE: Export copies a volume to the Media Library", /L00001 is in the Media Library as L00001\.het/.test(await p.evaluate(() => document.body.innerText)));
    }
    await p.close();
  }
  const hp = await logon(b, HMC);
  await hp.evaluate(() => ioSubsystems());
  await hp.waitForTimeout(2500);
  const io = await hp.$eval("#io-tape", (t) => t.innerText);
  check("HMC: I/O Subsystems lists the tape library and its CPC", /TS7760-\w+[\s\S]*TL01 on 0C0003[\s\S]*Communicating/.test(io), io.slice(0, 200));
  await hp.close();
  const op = await logon(b, HMC, "OPERATOR");
  const refused = await op.evaluate(async () => (await fetch(`/api/cpcs/${encodeURIComponent(S.cpcs[0].id)}/tape-libraries`)).status);
  check("OPERATOR may not open Tape Libraries", refused === 403, refused);
  const list = await op.evaluate(async () => (await fetch(`/api/cpcs/${encodeURIComponent(S.cpcs[0].id)}/tape-libraries/TL01/volumes`)).json());
  const vols = (Array.isArray(list) ? list : list.volumes || []).map((v) => v.volser).filter(Boolean);
  check("OPERATOR gets Mount Media's library list", vols.includes("L00000"), vols.join(","));
});
