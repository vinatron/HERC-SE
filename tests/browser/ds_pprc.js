// The DS8884 GUI's Remote Mirror page: Create Path between two LSSs of this
// storage system (no console or key), with a consistency group.
// Env: URL (the storage console, admin's password PASSWORD; LCUs 80 and 82).
const { check, browser, watch, run } = require("./lib");
const { URL, PASSWORD } = process.env;

run(async (keep) => {
  const b = keep(await browser());
  const p = watch(await b.newPage({ viewport: { width: 1400, height: 900 } }), "DS GUI");
  await p.goto(URL + "/");
  await p.waitForSelector(".logon-card");
  await p.fill("[name=user]", "admin"); await p.fill("[name=password]", PASSWORD); await p.click(".go");
  await p.waitForSelector("#shell:not(.hidden) .page", { timeout: 15000 });
  await p.evaluate(() => show("mirror"));
  await p.waitForTimeout(500);
  await p.evaluate(() => createPath());
  await p.waitForSelector(".dlg [name=dev]");
  const me = await p.evaluate(() => S.system.image_id);
  check("Create Path explains a path within this storage system", (await p.textContent(".dlg:has([name=dev])")).includes(me));
  await p.selectOption(".dlg [name=src]", "80"); await p.fill(".dlg [name=tgt]", "82"); await p.fill(".dlg [name=dev]", me);
  await p.check(".dlg [name=cg]");
  await p.click('.dlg:has([name=dev]) .ft button:has-text("Create")');
  await p.waitForSelector(".dlg.task .status", { timeout: 15000 });
  await p.waitForFunction(() => /finished|completed|successfully|failed/i.test(document.querySelector(".dlg.task .status")?.textContent || ""), null, { timeout: 30000 }).catch(() => {});
  const task = await p.textContent(".dlg.task");
  check("the task ran mkpprcpath -consistgrp without -remoteurl", /mkpprcpath -remotedev \S+ -srclss 80 -tgtlss 82 -consistgrp/.test(task) && !/remoteurl/.test(task), task.slice(0, 400));
  check("the path was made", /CMUC00149I/.test(task), task.slice(0, 400));
  await p.click('.dlg.task .ft button:has-text("Close")');
  await p.waitForTimeout(800);
  const paths = await p.evaluate(() => S.pprc_paths.map((x) => `${x.srclss}:${x.tgtlss}:${x.consistgrp}`));
  check("the path is listed, with its consistency group", paths.includes("80:82:true"), paths.join(","));
  check("the local remote mirror host connection was made", await p.evaluate(() => S.hosts.some((h) => h.name === "pprc_local")));
});
