# To do: recommended additions

Added 2026-12-10, at the user's request, while the tape library work is at
step T5 (see docs/tape-progress.md). Nothing here is started. Order is a
suggestion: the first group protects what already exists.

## 1. Keep what is built safe

| # | Addition | Why |
|---|---|---|
| R1 | ~~done 2026-12-18: `tests/` (pytest, three tiers, `tests/README.md`; what is not covered yet is listed there)~~ **Tests in the repository**: move the validation scripts (`val_server`, `val_guest`, `val_dynio`, `val_flash`, `val_pprc`, `val_models`, `val_ess`, `val_ramac`, `val_ramac_se`, `val_cu`, `val_tape_api`, `val_tape_gui`, `val_tape_se`, `val_tape_sewin` ...) from the session's scratch folder into `tests/`, with a runner and a README; the progress files name them as evidence, but they are not in git | Every "validated" step depends on scripts that can be lost |
| R2 | ~~done 2026-12-18: `.github/workflows/tests.yml` (fast and browser tiers on every push and PR, hercules tier nightly and on demand)~~ **CI**: a GitHub Actions workflow that runs the tests that need no Hercules (DSCLI and model rules, tape API, JS syntax, message list stable), and a nightly or manual job with Hercules | Catches regressions in PRs |
| R3 | ~~done 2026-12-18: given back at restart (also unfinished mounts), stale copies deleted; orphaned Hercules processes of SEs, storage consoles and HMCs ended at start; `tests/test_tape_recovery.py`~~ **SE restart recovery for tape**: on SE start, give back (upload when changed) the volumes left in `tapecache` by an SE that stopped without shutting down, and tell the library | A crash today leaves the volume mounted at the library until an operator unmounts it |
| R4 | ~~done 2026-12-18: --tls / --tls-cert / --tls-key; the SE pins the console's certificate by SHA-256 fingerprint; `tests/test_tls.py` (guest DASD I/O over wss included)~~ **HTTPS for the storage and tape consoles** (as the HMC's Web Services API has), so attachment keys and passwords do not cross the network in clear | Security |
| R5 | ~~done 2026-12-18: definitions were already in the SE's backup; now without the tape mounts, applied at once after a restore, and the tape and storage consoles have their own backups and --restore; `tests/test_backup.py`~~ **Backup / Restore Critical Data** to include the SE's storage system and tape library definitions (and a way to back up the consoles' own configurations) | They are not in the backup yet |

## 2. Tape library (after T5-T11)

| # | Addition |
|---|---|
| R6 | ~~done 2026-12-18: Tape Libraries > Import... / Export...; `tests/test_tape_media.py` (guests read the exported and re-imported tapes)~~ **Import and export between the media library and the tape library**: insert an existing AWS/HET file as a virtual volume, and copy a virtual volume out to an SE's media library |
| R7 | ~~done 2026-12-19: Join Grid, copy modes RUN / DEFERRED / NOCOPY, ownership and Ownership Takeover Mode; `tests/test_tape_grid.py`~~ **Grid**: two tape library consoles as a TS7700 grid (copy of volumes between clusters, copy consistency points, ownership takeover when a cluster fails), like the storage console's remote mirror |
| R8 | ~~done 2026-12-19: --model vts (3494 VTS B20) and 3480 (manual subsystem, operator mount requests); `tests/test_tape_models.py`, the 3480 console in the browser tier~~ **Older tape models**, as the storage console has: an IBM 3494 with VTS (B10/B20, S/390 era, 3490E emulation) and a 3495 / manual 3480-3490 setup for the S/370 era, chosen with `tape.sh --model` |
| R9 | ~~done 2026-12-19: POST /api/v1/token, GET endpoints with filter, sort, pagination and CSV, /api/docs; `tests/test_tape_restapi.py`~~ **TS7700 RESTful API** (Redbook chapter 17): the volume, drive and category operations for automation |
| R10 | ~~done 2026-12-19: data class Logical WORM, category expire time and hold, Copy Export / Import; `tests/test_tape_retention.py`~~ **Logical WORM, Expire Hold and retention** for virtual volumes; Copy Export of a set of volumes |

## 3. Storage system

| # | Addition |
|---|---|
| R11 | ~~done 2026-12-18: ESE allocation as written, releasespace, pool alerts, GUI; `tests/test_thin.py`, a live volume erased and reused (hercules tier)~~ **Space-efficient (thin) volumes and extent space release**, and a pool usage alert from the threshold already kept |
| R12 | ~~done 2026-12-19: mkflash -freeze / unfreezeflash, Global Mirror sessions and consistency groups on the secondaries' journals; `tests/test_consistency.py` (a guest's write through Global Mirror, hercules tier)~~ **FlashCopy consistency groups** across volumes (`-freeze` for a set, then `unfreezeflash`) and Global Mirror (Global Copy plus FlashCopy) for the remote mirror |
| R13 | ~~done 2026-12-18: `importvol`, `lsimportfile`, Volumes > Import volume...; `tests/test_import.py`, a guest's data survives the import (hercules tier)~~ **Volume import**: give an existing DASD image file to the storage system as a volume (today volumes are made empty) |

## 4. Consoles

| # | Addition |
|---|---|
| R14 | ~~done 2026-12-18: HMC Console Actions > I/O Subsystems (GET /api/io-overview); tests in `test_hmc.py` and the browser tier~~ **HMC overviews**: one HMC window listing the storage systems and tape libraries of all CPCs and their state (today each SE shows its own) |
| R15 | ~~done 2026-12-19: `docs/guide/lab.md`; steps 1-7 checked in the Docker lab with TLS on; step 8 checked up to the installer's SSH session reaching the package mirror (the full install, hours under emulation, not run)~~ **Guide**: ~~a chapter for the tape library~~ (done in T11: `docs/guide/tape.md`), and a "first lab" walkthrough using the compose lab with storage and tape together |
