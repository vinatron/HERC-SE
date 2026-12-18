"""pytest configuration: markers, the Hercules utilities (real or stand-ins),
and the consoles fixture.

Tiers, chosen with markers (see tests/README.md):
  (none)    fast: no Hercules needed (stand-ins are used when it is missing)
  browser   drives the web interfaces with Playwright (Node.js)
  hercules  runs guest programs on a real Hercules
"""
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests import helpers  # noqa: E402

# Before the code under test is imported: it reads HERCULES_BIN at import.
os.environ["HERCULES_BIN"] = helpers.hercules_bin()
os.environ["PATH"] = os.path.dirname(helpers.hercules_bin()) + os.pathsep + os.environ.get("PATH", "")


def pytest_configure(config):
    config.addinivalue_line("markers", "browser: drives a web interface with Playwright (Node.js)")
    config.addinivalue_line("markers", "hercules: runs guest programs on a real Hercules")


def _node_playwright() -> bool:
    if not shutil.which("node"):
        return False
    return subprocess.run(["node", "-e", "require('playwright')"], cwd=helpers.ROOT,
                          capture_output=True).returncode == 0


def pytest_collection_modifyitems(config, items):
    no_herc = pytest.mark.skip(reason="needs a real Hercules (/opt/hercules/bin/hercules, or HERC_TEST_HERCULES)")
    no_pw = pytest.mark.skip(reason="needs Node.js with Playwright (npm install playwright; npx playwright install chromium)")
    pw = None
    for item in items:
        if "hercules" in item.keywords and not helpers.real_hercules():
            item.add_marker(no_herc)
        if "browser" in item.keywords:
            pw = _node_playwright() if pw is None else pw
            if not pw:
                item.add_marker(no_pw)


@pytest.fixture
def consoles(tmp_path):
    """Start consoles: consoles("tape"), consoles("se"), ...; all are stopped
    at the end of the test."""
    started = []

    def start(kind, *args):
        c = helpers.Console(kind, str(tmp_path), *args)
        started.append(c)
        return c

    yield start
    left = []
    for c in reversed(started):
        left += [f"{c.kind}: {cmd}" for _, cmd in c.stop()]
    if left:
        pytest.fail("processes left running after the consoles stopped:\n" + "\n".join(left))


def run_node(script: str, *args, env=None, timeout=300) -> str:
    """A Node.js browser check in tests/browser: its output; fails the test
    when it exits with an error."""
    p = subprocess.run(["node", os.path.join(helpers.ROOT, "tests", "browser", script), *args], cwd=helpers.ROOT,
                       capture_output=True, text=True, timeout=timeout, env=dict(os.environ, **(env or {})))
    out = p.stdout + p.stderr
    assert p.returncode == 0, f"{script} failed:\n{out[-4000:]}"
    return out
