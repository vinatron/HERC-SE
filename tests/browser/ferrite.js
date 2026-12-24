// The HMC's windows for a Ferrite CPC (against tests/ferrite_fake.py): the CP
// Toolbox list, Dumps, Alter/Display's alter, Stop on CP Address Match's
// reference, the I/O configuration without what basic mode has not, and the
// scheduled operations and Automatic Activation the HMC keeps.
// Env: HMC (set up, the stand-in SE defined, the CPC activated, its CPs stopped).
const { check, browser, watch, run } = require("./lib");
const { HMC } = process.env;

run(async (keep) => {
  const b = keep(await browser());
  const p = watch(await b.newPage({ viewport: { width: 1280, height: 800 } }), "HMC");
  await p.goto(HMC + "/");
  await p.waitForSelector("input[type=password]");
  await (await p.$$("input"))[0].fill("SYSPROG");
  await p.fill("input[type=password]", "PASSWORD");
  await p.keyboard.press("Enter");
  await p.waitForFunction("typeof S !== 'undefined' && S.cpcs && S.cpcs.length && S.workplace", null, { timeout: 20000 });
  await p.waitForTimeout(1000);
  await p.evaluate(() => { for (const w of [...WM.windows]) if (w !== S.workplace) w.close(); });
  const img = `[{ kind: "image", cpc: S.cpcs[0], image: S.cpcs[0].images[0] }]`;
  const cpc = `[{ kind: "cpc", cpc: S.cpcs[0] }]`;
  const top = ".window:last-of-type";

  check("the HMC's CP Toolbox list has Dumps", await p.evaluate("TASK_LISTS.hmc.toolbox.tasks.includes('dumps') && TASK_LISTS.hmc.config.tasks.includes('io_config')"));
  const refusals = await p.evaluate(`["scheduled_operations", "auto_activation", "dumps", "configure_chpid"].map((t) => ferriteRefusal(TASKS[t], ${img}))`);
  check("scheduled operations, Automatic Activation and Dumps are available; Configure Channel Path is not",
    !refusals[0] && !refusals[1] && !refusals[2] && /no function/.test(refusals[3]), refusals.join(" | "));

  // Dumps
  await p.evaluate(`openDumps(${img})`);
  await p.click(`${top} button:has-text("Dump")`);
  await p.click('.window:last-of-type button:text-is("Dump")');
  await p.waitForFunction(() => /dump-001 written/.test(document.body.innerText), null, { timeout: 10000 }).catch(() => {});
  check("Dumps: a dump is taken and listed", /dump-001[\s\S]*Operator/.test(await p.evaluate(() => document.body.innerText)));
  await p.evaluate(() => { for (const w of [...WM.windows]) if (w !== S.workplace) w.close(); });

  // Alter/Display
  await p.evaluate(`openDisplay(${img})`);
  await p.fill(`${top} input[type=text] >> nth=0`, "300");
  await p.fill(`${top} input[placeholder^="hexadecimal bytes"]`, "0A0B0C0D");
  await p.click(`${top} button:has-text("Alter")`);
  await p.click('.window:last-of-type button:text-is("Alter")');
  await p.waitForTimeout(1000);
  const out = await p.evaluate(() => document.querySelector(".console-out")?.textContent || "");
  check("Alter/Display alters storage and shows it", /R:000300\s+0A0B0C0D/.test(out), out.slice(0, 120));
  await p.evaluate(() => { for (const w of [...WM.windows]) if (w !== S.workplace) w.close(); });

  // Stop on CP Address Match
  await p.evaluate(`addressMatch(${img})`);
  await p.waitForTimeout(500);
  const am = await p.evaluate(() => document.querySelector(".window:last-of-type").innerText);
  check("Stop on CP Address Match asks for the reference, not a range", /Reference/.test(am) && !/Last address/.test(am));
  await p.evaluate(() => { for (const w of [...WM.windows]) if (w !== S.workplace) w.close(); });

  // Input/Output Configuration
  await p.evaluate(`ioConfigWindow(${cpc})`);
  await p.waitForFunction(() => /A0[\s\S]*Basic[\s\S]*Valid/.test(document.body.innerText), null, { timeout: 10000 }).catch(() => {});
  const io = await p.evaluate(() => document.querySelector(".window:last-of-type").innerText);
  check("I/O Configuration lists the slots", /A0[\s\S]*Basic[\s\S]*Valid/.test(io) && /A3/.test(io), io.slice(0, 200));
  check("without the device map menu", !/Device Map/.test(io));
  await p.evaluate(() => { for (const w of [...WM.windows]) if (w !== S.workplace) w.close(); });

  // scheduled operations, Automatic Activation
  await p.evaluate(`scheduledOperations(${cpc})`);
  await p.waitForTimeout(1500);
  check("Customize Scheduled Operations opens", /Customize Scheduled Operations/.test(await p.evaluate(() => document.body.innerText)));
  await p.evaluate(() => { for (const w of [...WM.windows]) if (w !== S.workplace) w.close(); });
  await p.evaluate(`autoActivation(${cpc})`);
  await p.waitForTimeout(1500);
  check("Automatic Activation opens", /FAKE/.test(await p.evaluate(() => document.querySelector(".window:last-of-type").innerText)));
});
