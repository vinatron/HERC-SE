"""The browser code parses (node --check), every page the consoles serve
exists, and the tape consoles' pages are served."""
import glob
import os
import shutil
import subprocess

import pytest

from tests.helpers import ROOT, Client

JS = sorted(glob.glob(os.path.join(ROOT, "web", "**", "*.js"), recursive=True))


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js")
@pytest.mark.parametrize("path", JS, ids=[os.path.relpath(p, ROOT) for p in JS])
def test_javascript_parses(path):
    if "/icons/custom/" in path:
        pytest.skip("user's own files")
    p = subprocess.run(["node", "--check", path], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr


def test_tape_console_pages(consoles):
    c = consoles("tape")
    anon = Client(c.url)
    for page, title in (("/", "TS7700 Management Interface"), ("/tssc", "TS3000 System Console"), ("/library", "Tape Library")):
        html = anon.get(page).decode()
        assert f"<title>{title}</title>" in html, page
    for asset in ("/tape/tape.js", "/tape/tssc.js", "/tape/library.js", "/tape/tape.css"):
        assert anon.get(asset)
