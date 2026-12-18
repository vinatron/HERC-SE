"""The HMC with a Ferrite Support Element (an S/370 emulator with its own SE
API): runs examples/ferrite-test/e2e.py against the SE whose address is in
FERRITE_SE_URL (and its token in FERRITE_SE_TOKEN, if it has one). Skipped
without it: CI has no Ferrite SE. Use a CPC made for tests; the test
activates, loads and deactivates it."""
import os
import subprocess
import sys

import pytest

from tests.helpers import ROOT

URL = os.environ.get("FERRITE_SE_URL", "")


@pytest.mark.skipif(not URL, reason="needs a Ferrite SE: set FERRITE_SE_URL (and FERRITE_SE_TOKEN)")
def test_hmc_with_a_ferrite_se():
    p = subprocess.run([sys.executable, os.path.join(ROOT, "examples", "ferrite-test", "e2e.py"), URL],
                       capture_output=True, text=True, timeout=1800, cwd=ROOT)
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
