// Screenshots of the documentation lab (doclab.py) for the README and the guide.
//
//   node docs/guide/capture.js [OUTDIR] [NAME...]
//
// Needs Playwright (require("playwright") with its Chromium).  OUTDIR defaults
// to screenshots/; give names to take only those.  Each shot logs on to the SE
// (9950) or the HMC (9960) as SYSPROG, opens a window and saves NAME.png at
// 1280x800, scale 2, as the README's screenshots are.
const { chromium } = require("playwright");
const path = require("path");

const SE = "http://127.0.0.1:9950/", SE2 = "http://127.0.0.1:9951/", HMC = "http://127.0.0.1:9960/";
const DS = "http://127.0.0.1:9970/";      // the DS8884 storage console (its own logon: admin / passw0rd)
// The tape library console (its own logon: admin / passw0rd): Management Interface,
// physical library and service console. Its shots (118-126) are taken from the
// Docker lab (container/compose.yaml on the docker-dev branch), which has the same ports.
const TL = "http://127.0.0.1:9980/", TLLIB = "http://127.0.0.1:9980/library", TSSC = "http://127.0.0.1:9980/tssc";
const net = require("net");
const last = ".window:last-of-type";
const cpc = (name) => `S.cpcs.find((c) => c.name === "${name}")`;
const image = (c, n) => `({ kind: "image", cpc: ${cpc(c)}, image: ${cpc(c)}.images.find((i) => i.name === "${n}") })`;

const chan = (c, n, chpid) => `({ kind: "chpid", cpc: ${cpc(c)}, image: ${cpc(c)}.images.find((i) => i.name === "${n}"), chpid: "${chpid}" })`;

// A TN3270 client for an OSA-ICC port: answers the negotiation with the LU
// name in the terminal type (IBM-3278-2@LU), then stays connected.
function tn3270(port, lu) {
  return new Promise((resolve) => {
    const s = net.connect(port, "127.0.0.1");
    s.on("data", (b) => {
      for (let i = 0; i + 2 < b.length; i++) {
        if (b[i] !== 255) continue;
        if (b[i + 1] === 253 && b[i + 2] === 40) s.write(Buffer.from([255, 252, 40]));
        else if (b[i + 1] === 253 && b[i + 2] === 24) s.write(Buffer.from([255, 251, 24]));
        else if (b[i + 1] === 253) s.write(Buffer.from([255, 251, b[i + 2]]));
        else if (b[i + 1] === 250 && b[i + 2] === 24 && b[i + 3] === 1)
          s.write(Buffer.concat([Buffer.from([255, 250, 24, 0]), Buffer.from(`IBM-3278-2@${lu}`), Buffer.from([255, 240])]));
      }
    });
    s.on("error", () => {});
    setTimeout(() => resolve(s), 2500);
  });
}

const SHOTS = {
  // The workplace: classic style, the views and menus.
  "3-activate": [HMC, async (p) => {
    await p.evaluate(`(() => { progress("Activate", [${image("03E5DE", "TEST02")}], async () => {}); })()`);
    await p.waitForTimeout(1200);
  }],
  "5-osmsg": [HMC, async (p) => {
    await p.evaluate(`(() => { osWindow(${image("03E5DE", "LINUX01")}); })()`);
    await p.waitForTimeout(1500);
  }],
  "7-profile": [HMC, async (p) => {
    await p.evaluate(`(() => { profileWindow(${cpc("03E5DE")}, "LINUX01", false); })()`);
    await p.waitForTimeout(1200);
  }],
  "8-toolbox": [SE, async (p) => {
    await p.evaluate(`(() => { openDisplay([${image("03E5DE", "LINUX01")}]); })()`);
    await p.waitForTimeout(1500);
  }],
  "9-vga-palette": [HMC, async (p) => {
    await p.evaluate(`(() => { openGroup("images"); imageDetails(${image("03E5DE", "LINUX01")}); })()`);
    await p.waitForTimeout(1200);
  }],
  "10-status-green": [HMC, async (p) => {
    // every status acceptable (in this page only): the Views area turns green
    await p.evaluate(() => { const all = [...new Set([...IMAGE_STATUSES, ...CPC_STATUSES, ...CP_STATUSES, ...CHPID_STATUSES])];
      for (const k of ["cpc", "image", "cp", "chpid"]) S.acceptable["default:" + k] = all; openGroup("cpcs"); });
    await p.waitForTimeout(800);
  }],
  "11-status-red": [HMC, async (p) => {
    await p.evaluate(() => { openGroup("cpcs"); });
    await p.waitForTimeout(800);
  }],
  "12-se-s390": [SE, async (p) => {
    await p.evaluate(() => { localStorage.setItem("workplaceBackground", "s390"); currentBackground = null; S.taskList = "recovery"; setView("tasklist"); });
    await p.waitForTimeout(800);
  }],
  "13-hmc-plain": [HMC, async (p) => {
    await p.evaluate(() => { S.taskList = "recovery"; setView("tasklist"); });
    await p.waitForTimeout(800);
  }],
  "15-hmc-3270-console": [HMC, async (p) => {
    await p.evaluate(`(() => { openGroup("images"); openConsoles([${image("03E5DE", "LINUX01")}], "3270"); })()`);
    await p.waitForTimeout(4000);
  }],
  "16-hmc-classic-workplace": [HMC, async (p) => {
    await p.evaluate(() => { openGroup("images"); });
    await p.waitForTimeout(800);
  }],
  "17-se-classic-workplace": [SE, async (p) => {
    await p.evaluate(() => { openGroup("images"); });
    await p.waitForTimeout(800);
  }],
  "18-hmc-groups-classic": [HMC, async (p) => {
    await p.waitForTimeout(500);
  }],
  "19-hmc-workarea-menu": [HMC, async (p) => {
    await p.click(".workplace .area.work .area-body", { button: "right", position: { x: 400, y: 300 } });
    await p.waitForTimeout(300);
    await p.hover("body > .menu >> text=Groups");
    await p.waitForTimeout(500);
  }],
  "20-se-image-menu": [SE, async (p) => {
    await p.evaluate(() => { openGroup("images"); });
    await p.waitForTimeout(500);
    await p.click(".workplace .area.work .icon >> text=LINUX01", { button: "right" });
    await p.waitForTimeout(300);
    await p.hover("body > .menu >> text=CP Toolbox");
    await p.waitForTimeout(500);
  }],
  "21-se-cps-help": [SE, async (p) => {
    await p.evaluate(() => { openHelp("workplace"); });
    await p.waitForTimeout(800);
  }],
  "22-hmc-single-object-operations": [HMC, async (p) => {
    await p.evaluate(`(() => { singleObject([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(6000);
  }],
  "23-window-list": [HMC, async (p) => {
    await p.evaluate(() => { userSettings(); viewEvents(); });
    await p.waitForTimeout(800);
    await p.evaluate(() => { WM.windowList(); });
    await p.waitForTimeout(800);
  }],
  "24-mount-media": [SE, async (p) => {
    await p.evaluate(`(() => { mediaWindow(${cpc("03E5DE")}); mountWindow(${image("03E5DE", "LINUX01")}); })()`);
    await p.waitForTimeout(3000);
  }],
  "25-channel-problem-determination": [SE, async (p) => {
    await p.evaluate(`(() => { openGroup("chpids:" + imgKey(${image("03E5DE", "LINUX01")})); chpidDetails(${chan("03E5DE", "LINUX01", "05")}, true); })()`);
    await p.waitForTimeout(2500);
  }],
  "26-system-information": [SE, async (p) => {
    await p.evaluate(`(() => { systemInfo([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(2000);
  }],
  // OSA-Express and OSA-ICC (LINUX01: OSE 0E, OSD F0, OSC 07, OSC 3215 mode 0D).
  "27-osa-advanced-facilities": [HMC, async (p) => {
    await p.evaluate(`(async () => { const o = ${chan("03E5DE", "LINUX01", "0E")}; osaCardSpecific(o, await api("GET", osaPath(o))); })()`);
    await p.waitForTimeout(1500);
  }],
  "28-osa-sf": [HMC, async (p) => {
    await p.evaluate(`(() => { osaEditOat(${chan("03E5DE", "LINUX01", "0E")}); })()`);
    await p.waitForTimeout(1500);
    await p.selectOption(`${last} select`, { label: "Edit as TCP/IP Entry" });
    await p.waitForTimeout(1200);
  }],
  "29-osa-sf-source-file": [HMC, async (p) => {
    await p.evaluate(`(() => { osaEditSource(${chan("03E5DE", "LINUX01", "0E")}); })()`);
    await p.waitForTimeout(1500);
    await p.click(`${last} button >> text=Save and Validate`);
    await p.waitForTimeout(1500);
  }],
  "30-osc-advanced-facilities": [HMC, async (p) => {
    await p.evaluate(`(async () => { const o = ${chan("03E5DE", "LINUX01", "07")}; oscCardSpecific(o, await api("GET", osaPath(o))); })()`);
    await p.waitForTimeout(1500);
  }],
  "31-osc-client-connections": [HMC, async (p) => {
    await p.evaluate(`(() => { oscClients(${chan("03E5DE", "LINUX01", "07")}); })()`);
    await p.waitForTimeout(1500);
  }],
  "32-osc-edit-session": [HMC, async (p) => {
    await p.evaluate(`(() => { oscEditSessions(${chan("03E5DE", "LINUX01", "07")}); })()`);
    await p.waitForTimeout(1500);
    await p.click(`${last} tbody tr:nth-child(2)`);
    await p.click(`${last} button >> text=Change`);
    await p.waitForTimeout(1200);
  }],
  "33-osc-source-file": [HMC, async (p) => {
    await p.evaluate(`(() => { osaEditSource(${chan("03E5DE", "LINUX01", "07")}); })()`);
    await p.waitForTimeout(1500);
  }],
  "34-osc3215-client-connections": [HMC, async (p) => {
    await p.evaluate(`(() => { oscClients(${chan("03E5DE", "LINUX01", "0D")}); })()`);
    await p.waitForTimeout(1500);
  }],
  "35-osc3215-edit-session": [HMC, async (p) => {
    await p.evaluate(`(() => { oscEditSessions(${chan("03E5DE", "LINUX01", "0D")}); })()`);
    await p.waitForTimeout(1500);
    await p.click(`${last} tbody tr:nth-child(1)`);
    await p.click(`${last} button >> text=Change`);
    await p.waitForTimeout(1200);
  }],
  "36-3270-emulator": [HMC, async (p) => {
    await p.evaluate(async () => { const r = await api("GET", "/api/emulators"); startEmulator(r.emulators[0], 0); });
    await p.waitForTimeout(4000);
  }],
  // Loading, processors, monitoring.
  "37-load": [HMC, async (p) => {
    await p.evaluate(`(() => { openLoad([${image("03E5DE", "LINUX01")}]); })()`);
    await p.waitForTimeout(1200);
  }],
  "38-lp-add": [HMC, async (p) => {
    await p.evaluate(`(() => { openLpAdd([${image("03E5DE", "LINUX01")}]); })()`);
    await p.waitForTimeout(1500);
  }],
  "39-load-media": [HMC, async (p) => {
    await p.evaluate(`(() => { openLoadMedia([${image("03E5DE", "LINUX01")}]); })()`);
    await p.waitForTimeout(1500);
  }],
  "40-monitors-dashboard": [HMC, async (p) => {
    await p.evaluate(() => { monitorsDashboard([]); });
    await p.waitForTimeout(4000);
  }],
  "41-system-activity": [HMC, async (p) => {
    await p.evaluate(`(() => { openActivity([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(5000);
  }],
  "42-sioc": [HMC, async (p) => {
    await p.evaluate(`(() => { siocAnalyzer(${cpc("03E5DE")}); })()`);
    await p.waitForTimeout(2000);
  }],
  // Profiles and CPC tasks.
  "43-reset-profile": [HMC, async (p) => {
    await p.evaluate(`(() => { openProfiles([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(1500);
    await p.click(`${last} >> text=PRODRST`);
    await p.click(`${last} button >> text=Customize profile`);
    await p.waitForTimeout(1500);
    await p.click(`${last} .nb-tab >> text=Partitions`);
    await p.waitForTimeout(500);
  }],
  "44-power-on-reset": [HMC, async (p) => {
    await p.evaluate(`(() => { porWindow([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(1500);
  }],
  "45-processor-types": [HMC, async (p) => {
    await p.evaluate(`(() => { profileWindow(${cpc("03E5DE")}, "LINUX01", false); })()`);
    await p.waitForTimeout(1200);
    await p.click(`${last} .nb-tab >> text=Processor`);
    await p.waitForTimeout(500);
  }],
  "46-auto-activation": [HMC, async (p) => {
    await p.evaluate(`(() => { autoActivation([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(1500);
  }],
  "47-scheduled-operations": [HMC, async (p) => {
    await p.evaluate(`(() => { scheduledOperations([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(1500);
  }],
  "48-profile-data": [HMC, async (p) => {
    await p.evaluate(`(() => { profileData(${cpc("03E5DE")}); })()`);
    await p.waitForTimeout(1500);
  }],
  "49-backup-critical": [HMC, async (p) => {
    await p.evaluate(`(() => { backupWindow(${cpc("03E5DE")}, false); })()`);
    await p.waitForTimeout(1500);
  }],
  "50-restore-critical": [HMC, async (p) => {
    await p.evaluate(`(() => { backupWindow(${cpc("03E5DE")}, true); })()`);
    await p.waitForTimeout(1500);
  }, { user: "SERVICE", password: "SERVMODE" }],
  "51-time-offset": [HMC, async (p) => {
    await p.evaluate(`(() => { profileWindow(${cpc("03E5DE")}, "LINUX01", false); })()`);
    await p.waitForTimeout(1200);
    await p.click(`${last} .nb-tab >> text=Time Offset`);
    await p.waitForTimeout(500);
  }],
  "52-address-match": [HMC, async (p) => {
    await p.evaluate(`(() => { addressMatch([${image("03E5DE", "LINUX01")}]); })()`);
    await p.waitForTimeout(1500);
  }],
  "53-change-object": [HMC, async (p) => {
    await p.evaluate(`(() => { changeObject(${cpc("03E5DE")}.id.split(":")[0]); })()`);
    await p.waitForTimeout(1500);
  }, { user: "ACSADMIN" }],
  // Console actions.
  "54-users-tasks": [HMC, async (p) => {
    await p.evaluate(() => { usersAndTasks(); });
    await p.waitForTimeout(1500);
  }],
  "55-welcome-text": [HMC, async (p) => {
    await p.context().clearCookies();
    await p.goto(HMC);
    await p.waitForSelector("input[type=password]");
    await p.waitForTimeout(800);
  }],
  "56-console-messenger": [HMC, async (p) => {
    await p.evaluate(() => { consoleMessenger(); });
    await p.waitForTimeout(1200);
  }],
  "57-console-info": [HMC, async (p) => {
    await p.evaluate(() => { viewConsoleInfo(); });
    await p.waitForTimeout(1500);
  }],
  "58-network-diag": [HMC, async (p) => {
    await p.evaluate(() => { networkDiag(); });
    await p.waitForTimeout(2000);
  }],
  "59-security-logs": [HMC, async (p) => {
    await p.evaluate(() => { viewSecurityLogs(); });
    await p.waitForTimeout(1500);
  }],
  "60-tip-of-the-day": [HMC, async (p) => {
    await p.evaluate(() => { tipOfTheDay(false); });
    await p.waitForTimeout(800);
  }],
  "61-whats-new": [HMC, async (p) => {
    await p.evaluate(() => { whatsNew(); });
    await p.waitForTimeout(1200);
  }],
  "62-storage-info": [SE, async (p) => {
    await p.evaluate(`(() => { storageInfo([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(1500);
  }],
  "63-global-osa": [SE, async (p) => {
    await p.evaluate(`(() => { globalOsaStatus([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(2500);
  }],
  "64-password-profiles": [HMC, async (p) => {
    await p.evaluate(() => { passwordProfiles(); });
    await p.waitForTimeout(1500);
  }, { user: "ACSADMIN" }],
  // Shared I/O and IOCP Mode.
  "65-reset-shared-io": [SE, async (p) => {
    await p.evaluate(`(() => { openProfiles([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(1500);
    await p.click(`${last} >> text=PRODRST`);
    await p.click(`${last} button >> text=Customize profile`);
    await p.waitForTimeout(1500);
    await p.click(`${last} .nb-tab >> text=Shared I/O`);
    await p.waitForTimeout(500);
  }],
  "66-shared-io": [SE, async (p) => {
    await p.evaluate(`(() => { sharedIoWindow([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(2000);
  }],
  "67-io-config": [SE, async (p) => {
    await p.evaluate(`(() => { ioConfigWindow([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(1500);
  }],
  "68-iocp-source": [SE, async (p) => {
    await p.evaluate(`(() => { iocpEditor(${cpc("03E5DE")}, "A1", () => {}); })()`);
    await p.waitForTimeout(1500);
  }],
  "69-iocds-chpids": [SE, async (p) => {
    await p.evaluate(`(() => { iocdsView(${cpc("03E5DE")}, "A1", "chpids"); })()`);
    await p.waitForTimeout(1500);
  }],
  "70-iocp-devmap": [SE, async (p) => {
    await p.evaluate(`(() => { iocpDeviceMap(${cpc("03E5DE")}, "A1"); })()`);
    await p.waitForTimeout(1500);
  }],
  "71-reset-iocds": [SE2, async (p) => {
    await p.evaluate(`(() => { openProfiles([{ kind: "cpc", cpc: ${cpc("0714C7")} }]); })()`);
    await p.waitForTimeout(1500);
    await p.click(`${last} >> text=SHRICC`);
    await p.click(`${last} button >> text=Customize profile`);
    await p.waitForTimeout(1500);
  }],
  "72-activity-details": [SE, async (p) => {
    await p.evaluate(`activityDetails(${cpc("03E5DE")})`);
    await p.waitForTimeout(6000);
  }],
  "73-activity-profiles": [SE, async (p) => {
    await p.evaluate(`activityProfiles(${cpc("03E5DE")})`);
    await p.waitForTimeout(1200);
  }],
  "74-shadow-files": [SE, async (p) => {
    await p.evaluate(`shadowFiles(${cpc("03E5DE")}, "LINUX01")`);
    await p.waitForTimeout(1500);
  }],
  "75-automatic-operator": [SE, async (p) => {
    await p.evaluate(`automaticOperator(${image("03E5DE", "LINUX01")})`);
    await p.waitForTimeout(1200);
    await p.fill(`${last} input[placeholder^='Paste']`, "IEE800D REPLY 01 IPL DONE?");
    await p.waitForTimeout(300);
  }],
  "76-shared-dasd-server": [HMC, async (p) => {
    await p.evaluate("sharedDasdServer()");
    await p.waitForTimeout(1200);
    await p.click(`${last} .nb-tab >> text=Devices`);
    await p.waitForTimeout(300);
  }],
  "77-shared-dasd-device": [HMC, async (p) => {
    await p.evaluate("sharedDasdServer()");
    await p.waitForTimeout(1200);
    await p.click(`${last} .nb-tab >> text=Devices`);
    await p.click(`${last} tbody tr`);
    await p.click(`${last} button >> text=Change...`);
    await p.waitForTimeout(400);
  }],
  "78-shared-osc-sessions": [SE2, async (p) => {
    await p.evaluate(`oscEditSessions(${chan("0714C7", "PRODB", "E0")})`);
    await p.waitForTimeout(1500);
  }],
  "79-shared-osc-clients": [SE2, async (p) => {
    const a = await tn3270(3272, "PRODACON"), b = await tn3270(3272, "PRODBCON");
    await p.evaluate(`oscClients(${chan("0714C7", "PRODA", "E0")})`);
    await p.waitForTimeout(1500);
    p.done = () => { a.destroy(); b.destroy(); };
  }],
  "80-change-removable-media": [SE, async (p) => {
    await p.evaluate(`openChangeMedia([${image("03E5DE", "LINUX01")}])`);
    await p.waitForTimeout(1200);
    await p.selectOption(`${last} select`, "zvm-rsu.tar");
    await p.waitForTimeout(300);
  }],
  "81-ctc-page": [SE, async (p) => {
    await p.evaluate(`profileWindow(${cpc("03E5DE")}, "LINUX01", false)`);
    await p.waitForTimeout(1200);
    await p.click(`${last} .nb-tab >> text=CTC`);
    await p.waitForTimeout(300);
  }],
  "82-ctc-connections": [HMC, async (p) => {
    await p.evaluate("ctcConnections()");
    await p.waitForTimeout(1500);
    await p.click(`${last} tbody tr`);
    await p.waitForTimeout(200);
  }],
  "83-shared-osa-port": [SE2, async (p) => {
    await p.evaluate(`osaSharedPort(${chan("0714C7", "PRODA", "D0")})`);
    await p.waitForTimeout(1500);
  }],
  "84-shared-osa-oat": [SE2, async (p) => {
    await p.evaluate(`osaEditOat(${chan("0714C7", "PRODB", "D0")})`);
    await p.waitForTimeout(1500);
  }],
  // Tree style user interface: switched for this page only (not saved).
  "86-tree-systems": [HMC, async (p) => {
    await p.evaluate(() => { S.settings.style = "tree"; rebuildWorkplace(); navigate("sys"); T.rows.add("C:" + S.cpcs[0].id); S.sel.add("C:" + S.cpcs[0].id); render(); });
    await p.waitForTimeout(800);
  }],
  "87-tree-partitions": [SE, async (p) => {
    await p.evaluate(() => { S.settings.style = "tree"; rebuildWorkplace(); navigate("cpc|" + S.cpcs[0].id); S.sel.add("I:" + S.cpcs[0].id + "/LINUX01"); render(); });
    await p.waitForTimeout(800);
  }],
  "88-tree-tasks-index": [HMC, async (p) => {
    await p.evaluate(() => { S.settings.style = "tree"; rebuildWorkplace(); navigate("index"); });
    await p.waitForTimeout(800);
  }],
  // The SE workplace backgrounds (Workplace Background, or --background).
  ...Object.fromEntries([["89-background-zseries", "zseries"], ["90-background-s390", "s390"], ["91-background-s370", "s370"], ["92-background-none", "none"]]
    .map(([name, bg]) => [name, [SE, async (p) => {
      await p.evaluate((v) => { localStorage.setItem("workplaceBackground", v); currentBackground = null; openGroup("images"); }, bg);
      await p.waitForTimeout(800);
    }]])),
  "93-console-default-settings": [HMC, async (p) => {
    await p.evaluate(() => { consoleDefaultSettings(); });
    await p.waitForTimeout(800);
  }, { user: "ACSADMIN" }],
  // The DS8884 storage console (Hercules extension) and its attachment to the SEs.
  "95-ds-logon": [DS, async (p) => { await p.waitForTimeout(500); }, { noLogon: true }],
  "96-ds-system": [DS, async (p) => {
    await p.hover(".framebox [data-part=io1]");
    await p.waitForTimeout(800);
  }],
  "97-ds-setup-wizard": [DS, async (p) => {
    await p.evaluate(() => setupWizard());
    await p.click(".dlg .ft .btn:nth-child(2)");
    await p.waitForTimeout(600);
  }],
  "98-ds-arrays-by-pool": [DS, async (p) => { await p.evaluate(() => show("arrays")); await p.waitForTimeout(600); }],
  "99-ds-create-pool-pair": [DS, async (p) => {
    await p.evaluate(() => show("arrays"));
    await p.click("text=Create Pool Pair");
    await p.click('.tile[data-k="custom"]');
    await p.fill("[name=prefix]", "zpool");
    await p.fill("[name=dir0]", "/mnt/fastdisk/pool");
    await p.waitForTimeout(600);
  }],
  "100-ds-volumes": [DS, async (p) => { await p.evaluate(() => show("volumes")); await p.waitForTimeout(600); }],
  "101-ds-create-volumes": [DS, async (p) => {
    await p.evaluate(() => show("volumes"));
    await p.click("text=Create Volumes");
    await p.click('.tile[data-k="ckd"]');
    await p.fill("[name=qty]", "4");
    await p.fill("[name=name]", "test");
    await p.fill("[name=volser]", "TS");
    await p.dispatchEvent("[name=first]", "input");
    await p.waitForTimeout(600);
  }],
  "102-ds-task-details": [DS, async (p) => {
    await p.evaluate(() => show("vollss"));
    await p.evaluate(() => runTask("Create Volumes", ["mkckdvol -extpool P1 -cap 3339 -name work_#h -volser WK 8104-8105"]));
    await p.waitForSelector(".task .status .ok");
    await p.click(".task .more");
    await p.waitForTimeout(500);
  }],
  "103-ds-hosts-key": [DS, async (p) => {
    await p.evaluate(() => show("hosts"));
    await p.evaluate(() => showKey(S.hosts[0]));
    await p.waitForTimeout(800);
  }],
  "104-ds-users": [DS, async (p) => { await p.evaluate(() => show("users")); await p.waitForTimeout(600); }],
  "105-ds-fc-ports": [DS, async (p) => { await p.evaluate(() => show("fcports")); await p.waitForTimeout(600); }],
  "106-ds-device-servers": [DS, async (p) => { await p.evaluate(() => show("devservers")); await p.waitForTimeout(600); }],
  "107-ds-dscli": [DS, async (p) => {
    await p.evaluate(() => show("volumes"));
    await p.click("#dsclibtn");
    for (const c of ["lsextpool", "lsckdvol -lcu 80", "showlcu 80"]) {
      await p.fill("#dsclipane input", c);
      await p.press("#dsclipane input", "Enter");
      await p.waitForTimeout(700);
    }
  }],
  "108-se-storage-systems": [SE, async (p) => {
    await p.evaluate(`(() => { storageSystemsWindow([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(1500);
    await p.click("td:text-is('DS01')");
    await p.waitForTimeout(600);
  }],
  "109-se-activate-dynamically": [SE2, async (p) => {
    await p.evaluate(`(() => { ioConfigWindow([{ kind: "cpc", cpc: ${cpc("0714C7")} }]); })()`);
    await p.waitForTimeout(1500);
    await p.click("td:text-is('A1')");
    await p.click("text=Options");
    await p.click("text=Activate Dynamically...");
    await p.waitForTimeout(1500);
  }],
  "94-customize-api-settings": [HMC, async (p) => {
    await p.evaluate(() => { customizeApiSettings(); });
    await p.waitForTimeout(1200);
  }],
  // The tape library (Hercules extension).
  "118-tl-cluster-summary": [TL, async (p) => {
    await p.evaluate(() => { SEL.part = "node"; show("cluster"); });
    await p.waitForTimeout(800);
  }],
  "119-tl-virtual-volumes": [TL, async (p) => { await p.evaluate(() => show("volumes")); await p.waitForTimeout(800); }],
  "120-tl-lireq": [TL, async (p) => {
    await p.evaluate(() => show("drives"));
    await p.click("#lireq-b");
    await p.fill("#lq-kw", "STATUS,GRID");
    await p.press("#lq-kw", "Enter");
    await p.waitForTimeout(1000);
  }],
  "121-tl-library-system": [TLLIB, async (p) => { await p.waitForTimeout(800); }],
  "122-tl-library-cartridges": [TLLIB, async (p) => { await p.click('#side .i[data-p="cartridges"]'); await p.waitForTimeout(800); }],
  "123-tl-tssc-health": [TSSC, async (p) => { await p.click('#tree .it[data-p="health"]'); await p.waitForTimeout(800); }],
  "124-se-tape-libraries": [SE, async (p) => {
    await p.evaluate(`(() => { tapeLibrariesWindow([{ kind: "cpc", cpc: ${cpc("03E5DE")} }]); })()`);
    await p.waitForTimeout(2000);
    await p.click("td:text-is('TL01')");
    await p.waitForTimeout(800);
  }],
  "125-se-mount-media-library": [SE, async (p) => {
    await p.evaluate(`mountWindow(${image("03E5DE", "LINUX01")})`);
    await p.waitForTimeout(2500);
    await p.click(`${last} td:text-is('0581')`).catch(() => {});
    await p.waitForTimeout(1500);
  }],
  "126-hmc-tape-libraries": [HMC, async (p) => {
    await p.evaluate(`(() => { tapeLibrariesWindow([{ kind: "cpc", cpc: ${cpc("0714C7")} }]); })()`);
    await p.waitForTimeout(2000);
    await p.click("td:text-is('TL01')");
    await p.waitForTimeout(800);
  }],
  "85-shared-tape": [SE2, async (p) => {
    await p.evaluate(`mountWindow(${image("0714C7", "PRODB")})`);
    await p.waitForTimeout(3000);
  }],
};

// The storage console's own logon page (admin / passw0rd in the lab).
async function dsLogon(browser, noLogon) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 });
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  await page.goto(DS);
  await page.waitForSelector(".logon-card");
  if (noLogon) return page;
  await page.fill("[name=user]", "admin");
  await page.fill("[name=password]", "passw0rd");
  await page.click(".go");
  await page.waitForSelector("#shell:not(.hidden) .page", { timeout: 15000 });
  await page.waitForTimeout(1200);
  return page;
}

// The tape library console's pages (Management Interface, physical library,
// service console) share its logon: admin / passw0rd in the lab.
async function tlLogon(browser, url) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 });
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  await page.goto(url);
  await page.waitForSelector("[name=user]", { timeout: 15000 });
  await page.fill("[name=user]", "admin");
  await page.fill("[name=password]", "passw0rd");
  await page.press("[name=password]", "Enter");
  await page.waitForSelector("#shell:not(.hidden)", { timeout: 15000 });
  await page.waitForTimeout(1200);
  return page;
}

async function logon(browser, url, user = "SYSPROG", password = "PASSWORD") {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 });
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(e.message));
  await page.goto(url);
  await page.waitForSelector("input[type=password]", { timeout: 15000 });
  await (await page.$$("input"))[0].fill(user);
  await page.fill("input[type=password]", password);
  await page.keyboard.press("Enter");
  await page.waitForFunction("typeof S !== \"undefined\" && S.cpcs && S.cpcs.length && S.workplace", null, { timeout: 15000 });
  await page.waitForTimeout(1500);
  return page;
}

(async () => {
  const [out = path.join(__dirname, "..", "..", "screenshots"), ...names] = process.argv.slice(2);
  const browser = await chromium.launch();
  let failed = 0;
  for (const [name, [url, steps, opts = {}]] of Object.entries(SHOTS)) {
    if (names.length && !names.includes(name)) continue;
    let page;
    try {
      if (url === DS) {
        page = await dsLogon(browser, opts.noLogon);
      } else if (url.startsWith(TL)) {
        page = await tlLogon(browser, url);
      } else {
        page = await logon(browser, url, opts.user, opts.password);
        // Close what opens at logon (Tip of the Day and the like).
        await page.evaluate(() => { for (const w of [...WM.windows]) if (w !== S.workplace) w.close(); });
      }
      await Promise.race([steps(page), new Promise((_, no) => setTimeout(() => no(new Error("timed out")), 60000))]);
      await page.screenshot({ path: path.join(out, `${name}.png`) });
      if (page.done) page.done();
      console.log(page.errors.length ? `${name}: page errors: ${page.errors.join("; ")}` : `${name}.png`);
      failed += page.errors.length ? 1 : 0;
    } catch (e) {
      console.log(`${name}: FAILED: ${e.message}`);
      failed++;
    }
    if (page) await page.close();
  }
  await browser.close();
  process.exit(failed ? 1 : 0);
})();
