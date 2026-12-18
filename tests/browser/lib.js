// Shared parts of the browser checks: a Chromium page that records script
// errors, check() that records failures, and done() that exits non-zero when
// a check failed or the page had script errors. Started by tests/test_browser.py.
const { chromium } = require("playwright");

const failures = [];
const pageErrors = [];

function check(what, ok, detail = "") {
  console.log(`${ok ? "ok  " : "FAIL"}  ${what}${detail === "" ? "" : `  [${detail}]`}`);
  if (!ok) failures.push(what);
}

async function browser() {
  return chromium.launch(process.env.PW_CHROMIUM ? { executablePath: process.env.PW_CHROMIUM } : {});
}

// A page whose script errors are recorded; HTTP errors the check expects
// (refused requests answer 4xx) are not errors.
function watch(page, name = "page") {
  page.on("pageerror", (e) => pageErrors.push(`${name}: ${e.message}`));
  page.on("console", (m) => { if (m.type() === "error" && !/status of (40\d|409|501|502)/.test(m.text())) pageErrors.push(`${name}: ${m.text()}`); });
  return page;
}

async function done(b) {
  if (b) await b.close();
  check("no script errors", pageErrors.length === 0, pageErrors.join(" | "));
  process.exit(failures.length ? 1 : 0);
}

function run(main) {
  let b = null;
  main((x) => { b = x; return x; }).then(() => done(b)).catch(async (e) => {
    console.log("FAIL  " + (e.stack || e.message));
    if (b) await b.close().catch(() => {});
    process.exit(1);
  });
}

module.exports = { check, browser, watch, run, failures };
