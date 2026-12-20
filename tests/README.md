# Tests

```sh
pip install -r requirements.txt -r requirements-dev.txt
python3 -m pytest                       # every tier this machine can run
python3 -m pytest -m "not browser and not hercules"   # the fast tier only
```

The tests start the consoles they need as processes (tape library, storage
system, Support Element, HMC), each in the test's own temporary folder and on
free ports, and stop them at the end. They set the consoles up as at their
first logon (setup keys, admin passwords), so they need nothing prepared.

## Tiers

| Tier | Marker | Needs | Runs in CI |
|---|---|---|---|
| fast | (none) | Python and aiohttp; Node.js for the JavaScript syntax check | every push and pull request |
| browser | `browser` | Node.js with Playwright: `npm install --no-save playwright` and `npx playwright install chromium` | every push and pull request |
| hercules | `hercules` | Hercules built by `build-hercules.sh` in `/opt/hercules` (or `HERC_TEST_HERCULES=path/to/hercules`) | nightly, and Actions > Tests > Run workflow |

A test whose tier cannot run here is skipped, and says why. A test fails
when a console leaves processes running after it stopped.

**Stand-ins for the Hercules utilities.** Without Hercules (or with
`HERC_TEST_STUBS=1`), the fast and browser tiers use `tests/stubs/`: small
scripts named hetinit, dasdinit, dasdcopy, hetmap and hercules that make or
copy files instead of real volumes. The consoles only need the files; what a
guest reads from a volume is the hercules tier's business. CI runs the fast and
browser tiers with them.

## What is tested

| File | Tier | What |
|---|---|---|
| `test_tape_server.py` | fast | Tape library console: logon and setup key, volumes, categories, constructs, delete rules, two hosts sharing a volume (mount, download, write back, refusals, scratch mounts, release), operator mounts, roles, Service Prep, CSV, LIBRARY REQUEST, the service console (health check, service events, call home, data collection without secrets), the physical library (premigration, migration, recall, drives offline, eject, reclaim, CP0) |
| `test_storage.py` | fast | Storage console: DSCLI configuration on DS8884 and ESS 2105, model rules, errors and roles, password redaction, I/O port topologies, the console's API and a host's attachment |
| `test_hmc.py` | fast | HMC with an SE: object definitions, a storage system and a tape library defined and used through the HMC, OPERATOR's task checks; Ferrite links left out of the Shared DASD Server and CTC Connections |
| `test_web.py` | fast | Every JavaScript file parses; the tape console's pages are served |
| `test_browser.py` | browser | Tape Management Interface (also as a 3480 subsystem), the ESS Specialist and RAMAC 2 consoles, the DS8884 GUI's Remote Mirror page, service console, physical library GUI, the SE's and HMC's Tape Libraries windows, the DS GUI's import and thin volumes, the HMC's windows for a Ferrite CPC (CP Toolbox, Dumps, alter, address match, I/O configuration, scheduled operations) (`tests/browser/*.js`) |
| `test_ferrite_tasks.py` | fast | The HMC's tasks for a Ferrite CPC against a stand-in Ferrite SE (`tests/ferrite_fake.py`, the real SE's answers): the IOCDS slots (build with errors, check, write protection, copy, erase, the active one), Stop on CP Address Match and its match, altering storage, dumps and their parts, scheduled operations run by the HMC (and one missed), Automatic Activation when the SE's power is restored |
| `test_alter.py` | hercules | Alter/Display's alter on HERC-SE's SE: bytes stored at a real address (`r addr=data`) and displayed |
| `test_ferrite.py` | (needs a Ferrite SE) | The HMC with a Ferrite SE (`examples/ferrite-test/e2e.py`): runs when `FERRITE_SE_URL` (and `FERRITE_SE_TOKEN`) are set, skipped otherwise |
| `test_tape_recovery.py` | fast, hercules | A killed SE gives back its tape volumes when it starts again (written data uploaded; unfinished mounts; stale copies), and ends the Hercules processes the last run left |
| `test_backup.py` | fast | Backups: an SE's storage and tape definitions (without its tape mounts) restored and connected at once; the tape and storage consoles' own backups and --restore |
| `test_tls.py` | fast, hercules | HTTPS consoles (--tls): the SE pins their certificates, refuses a wrong or changed one, takes a new one when given; the dscli program's certificate pinning; a guest's DASD I/O through an HTTPS storage console |
| `test_import.py` | fast | DASD images as volumes: headers, lsimportfile, importvol and its refusals |
| `test_tape_media.py` | fast, hercules | Tapes between the Media Library and the tape library: import (VOL1 label, refusals) and export; guests read the exported copy and the re-imported volume |
| `test_tape_grid.py` | fast | Two tape consoles as a grid: joining, DEFERRED / RUN / NOCOPY copies, ownership between clusters, Ownership Takeover Mode once a cluster is killed, LI REQ and REST; the same over https (certificates pinned, a wrong one refused) |
| `test_tape_models.py` | fast, hercules | The 3494 VTS B20 and manual 3480 models: drives, media, what they refuse, the model kept; mount requests and the operator's mount; the SE's drive type and count checks; with guests (hercules): an ESA/390 program on the VTS's last drive, an S/370 program (`examples/tape-library-test/mk370tapeprog.py`) on a 3480 the operator mounts |
| `test_tape_restapi.py` | fast | The TS7700 RESTful API: tokens (bad password, must change, renew, expiry, locked user), endpoints, filters (nested too), sort, pagination, CSV, /api/docs, GET only |
| `test_tape_retention.py` | fast | Logical WORM (overwrite refused, append accepted), expire time and expire hold of scratch categories, Copy Export / Import between two tape consoles |
| `test_consistency.py` | fast, hercules | FlashCopy consistency groups (mkflash -freeze, unfreezeflash, timeout); Global Mirror sessions and consistency groups (drain, stop, journal refresh, failures); the secondary's journal refresh; a guest's write through Global Mirror to the journal, and not after pausegmir; a FlashCopy of a volume its device server could not attach fails at once (hercules) |
| `test_remote_mirror.py` | hercules | Metro Mirror and Global Copy with guests: a write on the secondary at once (Metro Mirror) or once sent (Global Copy), not after `pausepprc`; `failoverpprc` and `failbackpprc` both ways; `freezepprc` holding a guest's write until `unfreezepprc`; a pair within one storage system; a path to an https:// console |
| `test_pprc_groups.py` | fast | `-consistgrp`: an error freezes the path's pairs; a pause and a path without it do not |
| `test_shared_dasd.py` | hercules | The HMC's Shared DASD Server: a volume written by a guest on one CPC, read by a guest on another |
| `test_dynio.py` | hercules | Activate IOCDS on a running CPC: a new device attached and used at once, a removed one detached, an OSA change refused |
| `test_osc.py` | hercules | OSA-ICC: a TN3270E client gets the partition's 3270 by its LU name, an unknown LU is refused; in 3215 mode a telnet client is asked for a session name, refused for an unknown one, connected for its session, and gets the guest's line |
| `test_ctc.py` | hercules | A CTC connection between two partitions of a CPC, and between partitions of two CPCs through the HMC: a block sent by one guest, received by the other (`examples/ctc-test/mkctcprog.py`) |
| `test_osa.py` | hercules | QDIO (QETH) and LCS OSA channels: OSA status, card details, Display OAT, OSA/SF configuration and source; a shared OSE channel's port (both partitions on one host bridge, one OAT, the bridge removed after) (skipped without /dev/net/tun and root or a setuid hercifc) |
| `test_iocp.py` | fast | IOCP Mode: a deck builds, the device statements each partition gets, the errors of a bad deck |
| `test_thin.py` | fast | Thin (ESE) volumes: allocation as written, overprovisioning, releasespace, pool alerts |
| `test_hercules.py` | hercules | The tape library end to end with two CPCs (`examples/tape-library-test/e2e.py`), FlashCopy point in time with guest programs, the storage system's device servers refusing a volume to a host that may not use it, and an imported image keeping a guest's data |

The browser checks are Node.js scripts in `tests/browser/`: each prints
`ok` or `FAIL` per check and exits non-zero on a failure or a script error
in the page; `test_browser.py` starts the consoles and runs them.

## Not covered yet

A whole Linux installation in the Docker lab: it was checked up to the
installer's SSH session reaching its package mirror (a full installation
takes hours under emulation).

## Writing a test

Use the `consoles` fixture (`tests/conftest.py`) and the helpers in
`tests/helpers.py`:

```python
def test_something(consoles):
    tl = consoles("tape")
    api = tl.setup_admin()                 # admin's password, with the setup key
    api.post("/api/volumes/insert", {"first": "V00000", "count": 2})
    assert api.get("/api/state")["summary"]["volumes"] == 2
```

`Client` calls raise on an unexpected HTTP status; give `ok=(400,)` (or
`ok=None`) to check a refusal. Mark a test with `@pytest.mark.hercules` when
it runs guest programs, and `@pytest.mark.browser` when it drives a page.
