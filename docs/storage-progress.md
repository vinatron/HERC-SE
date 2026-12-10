# DS8884 storage system: progress marker

Kept up to date at each checkpoint, so work can be validated and resumed
from here. Branch: `dev`. Design and user decisions are at the end.

## Where to pick up

**Steps 1-11 are done** (in PR #7). Step 11 (copy services) validated:
FlashCopy (`val_flash.py`, `val_gui_flash.py`) and remote mirror and copy
(`val_pprc.py`: two storage consoles, guest programs as hosts; Metro Mirror
live writes and Global Copy reach the secondary; the secondary's hosts
cannot use targets until failoverpprc; pause/resume; a failed secondary
suspends the pair and the primary's hosts carry on; `val_gui_pprc.py`:
the Remote Mirror page on both consoles; keys hidden in the event log).
**Step 16 done** (SE Storage Systems shows the model). **Step 15 done** (tidy-ups: message code, tracked .pyc). **Step 14 done** (container: storage model setting and ESS CLI). **Step 13 done** (guide: Messages and limits; step 12 revalidated on a fresh machine 2026-12-10: `val_models.py`, `val_ramac_se.py`, `val_cu.py ess2105`, `val_server.py`). **Step 12 done** (storage console models), in these parts:

* 12a done, validated (`val_models.py ess2105|ramac2`, DS8884 regressions
  `val_server.py`, `val_flash.py`): one back end, `storage.sh --model
  ds8884|ess2105|ramac2` (chosen at setup; refused once configured).
  `MODELS` in `model.py`: machine type (2107/2105/9394), CU type (cu=2107,
  cu=2105, RAMAC LCU type 3990-3/3990-6), LCU types and range (ESS and RAMAC
  00-0F), CKD types and sizes (ESS 3390/3380 up to 10017 cyl; RAMAC 3390-1/2/3
  and 3380 J/E/K), RAID 5 only, 9336 FB on RAMAC up to 1,672,881 blocks
  (9336-20), host profiles (ESS: S/390 ESCON + FICON + open; RAMAC: S/370
  channel, which sees CKD and 9336 volumes), no copy services on RAMAC.
  SE side: a RAMAC's 3990 / 6310 control units are its volumes (CUADD +
  UNITADD) when the console says so (`cu_types` in attach info, kept in the
  SE config); other 3990/6310 devices stay ordinary DASD.
* 12b done, validated (`val_ess.py` + `val_ess.js`: two ESS consoles; the
  Specialist panels in Chromium: Configure LCU, CKD disk group, Add Volumes
  (3390-3 x2, 3380-track), PAV aliases FF/FE, ESCON and AIX hosts, FB disk
  group and volume assigned through a volume group, attachment key,
  FlashCopy Do It, path saved as a task and run, PPRC pair saved as a task,
  user; then `esscli/rs*.sh`: rsTestConnection (ok, rc 40), rsExecuteTask
  (wrong password rc 2, no user rc 1, run, unknown task rc 80),
  rsQueryComplete 100 %, rsQuery (primary full duplex; rc 25 not found),
  rsList2105s, rsPrimeServer via backup server; key not in the event log).
  Server: `/api/cs/tasks` (saved tasks: DSCLI copy services lines or groups).
* 12c done, validated (`val_ramac.py` + `val_ramac.js`): the RAMAC 2 3270-style
  console: logon with first password change, LCUs (3990-3, 3990-6), drawers
  (LCU / FBA group / release, bad input refused), CKD ADD/DEL (3390-3 with
  VOLSER prefix, 3380-K; 3390-9 refused), FBA 9336-10/-20 (LSS 10-1F), channel
  attachments with KEY, users, help, log off; all volumes online.
* 12d done, validated: `val_ramac_se.py` (SE resolver: UNIT=3990 CUADD 00 ->
  volume 00uu, UNIT=6310 CUADD 10 -> 9336 volume 10uu, wrong type refused,
  3990 on other CHPIDs left to the device map, UNIT=2105 on a RAMAC CHPID
  refused; ds8k:RAMAC1/... lines; guest write/read 600D on 3390 and 3380 via
  the tunnel) and `val_cu.py ess2105|ds8884`. **Bug found and fixed:** the
  Hercules shared client checks the server's CU type, and takes its own from
  its device table (3390 -> 2107, 3380 -> 3880): attach info now gives each
  CKD volume's `cu` and the SE's client statement adds `cu=` (ESS volumes and
  DS8884 3380 volumes could not be used before). Also: device servers' CPU
  serial is now hex (from a hash of the serial).
* Regressions after the cu= fix: `val_server.py`, `val_guest.py`, `val_dynio.py` pass (dynamic I/O statements now carry cu=2107). ESS job and task-saved windows mask -pw and -remotekey (found by `val_ess.py`).

Research: ESS manuals from ps-2.kev009.com (SC26-7346 Web Interface, SC26-7295,
GC26-7294, Copy Services CLI SC26-7449 era, SG24-6424, SG24-5465); RAMAC only
from ICKDSF GC35-0033 (9394 = RAMAC Array Subsystem); "Using the IBM RAMAC
Array Subsystem" GC26-7005 could not be found, so the RAMAC console is in the
style of the period, not a copy of it.

To validate what is done before going on:

```sh
cd /home/user/herc-se
HERCULES_BIN=/opt/hercules/bin/hercules ./storage.sh --port 9970 \
    --config /tmp/st/c.json --data /tmp/st/data       # prints the setup key
./dscli -hmc1 127.0.0.1:9970 -user admin             # first logon: new password + setup key
```

Hercules must have the shared FBA fix (`build-hercules.sh`: sscanf `!= 1`)
or FB volumes cannot be reached from a client.

## Steps

| # | Step | State |
|---|---|---|
| 1 | DSCLI commands (`hmcse/storage/dscli.py`) | done, validated (887c021) |
| 2 | Storage console server (`hmcse/storage/server.py`), LCU device servers (`devices.py`), attachment tunnel | done, validated end to end with Hercules clients (8020686) |
| 3 | `dscli` program (`hmcse/storage/dscli_client.py`, `./dscli`), `storage.sh` | done, validated (c0b7385) |
| - | Volumes attached with `sf=` shadow names (for copy services) | done, sf+/sf- tested (e52595c) |
| 4 | Storage Management GUI (`web/ds/`) | done, validated in Chromium |
| 5 | done, validated: SE attachment: Storage Systems task (URL, attachment key, FICON CHPIDs); IOCP `CNTLUNIT UNIT=2107,CUADD=LL` + `IODEVICE UNITADD=VV` -> volume LLVV; profile lines `devnum 3390 ds8k:NAME/LLVV`; FB as 9336; activation warnings; SE side keeps `/api/attach/events` open and opens `/api/attach/tunnel` per Hercules connection (see `val_server.py`-style proxy) | done |
| 6 | done, validated: Dynamic I/O: activate an IOCDS on a running CPC (attach/detach the difference, like HCD ACTIVATE); storage volume create/delete attaches/detaches live in partitions whose IOCDS defines them. z/VM DEFINE via CHSC cannot be emulated | done |
| 7 | HMC: Storage Systems through the HMC (Configuration list), Activate Dynamically through the HMC | done, validated |
| 8 | done, validated: Container (`docker` branch): storage role, compose service, GNS3 template and symbol; **add the shared FBA sscanf patch to `container/Dockerfile`** | done |
| 9 | End-to-end test: two CPCs sharing volumes of one storage system | done, validated with a guest program (`examples/shared-volume-test`) |
| 10 | done: Docs: finish `docs/guide/storage.md` (GUI, attaching, dynamic I/O, messages), README, CHANGES, screenshots; PR dev -> main | done |
| 11 | done, validated: Copy services: FlashCopy (freeze via tunnel + `sf+`, copy frozen base, `sf- vol merge`), Metro Mirror / Global Copy to a second storage console (forward SHRD_WRITE frames); `mkflash`/`mkpprc`...; never rsync a file Hercules has open | done |
| 12 | done, validated: Storage console modes (asked by the user): IBM ESS 2105 "Shark" in S/390 mode (ESS Specialist-style interface, ESS CLI of its era, 3990-6 LCUs, 3390/3380, ESCON/FICON, CU type 2105) and RAMAC 2 Array for the S/370 era (3990-3 / 3880 emulation, 3380 volumes, and 9336 FBA volumes as the user asked (9336 attaches through a 6310 control unit), operator-panel / 3270-style configuration). Same back end; mode chosen at setup (e.g. `--model`). Research period manuals first | done |
| 13 | done: guide section "Messages and limits" (where messages appear, message ranges and what to do, SE messages, limits per model) and the full list of DSCLI messages, generated from the code by `docs/guide/storage_messages.py` (run by `build.py`) | done |
| 14 | done, validated: container (`docker` 4a524a1): `x-storage-model` in compose.yaml (storage `--model` and the setup), autosetup layouts per model (LCUs 00/01, RAID 5, ESCON / S/370 hosts on ESS and RAMAC), `rs*.sh` on the image PATH. Built from dev + these files; the full lab set itself up as ess2105, ramac2 and ds8884, and LINUX01 on both CPCs got DS01 volumes 0B80-0B81 with cu 2105, 3990-6 and 2107; `rsTestConnection.sh` and `rsList2105s.sh` ran in the container. Also: `storage_messages.py` output made stable (same on every run) | done |
| 15 | done, validated: tidy-ups. `CMUN02221E` for a volume in a FlashCopy relationship (CMUN02219E was used for it and for the FB size limit; `val_flash.py` shows the new code, message list and PDF regenerated). `docker` 93eb939: a compiled `container/__pycache__/autosetup.cpython-313.pyc` no longer tracked (mirrored to `docker-dev`) | done |
| 16 | done, validated: the SE Storage Systems task knows the model: Model column (label and IOCP UNIT types, from attach info `label` / the SE's remembered `cu_types`), host connection by profile (ESCON / S/370 were shown as "FICON"), Control unit column (`cu=`), model-neutral help and Add text, window 1040 wide. Checked in the Docker lab as ramac2 (screenshot 117) and ds8884 (screenshot 108 retaken). GNS3.md (`docker`): STORAGE_MODEL for the storage template. Steps table: stale "to do" cells set to done | done |

## Design and decisions (from the user)

* A separate console ("its own console"), port 9970, its own users (DS8000
  groups; factory admin/admin, first change needs the setup key).
* Scope: CKD plus Open Systems (FB). FB volumes are 9336 FBA devices in
  Hercules.
* Attachment: a tunnel from each SE, authenticated by a host connection's
  attachment key. FICON hosts (`-profile "IBM System z - FICON"`) see every
  CKD volume (volume group V10); FB hosts see their volume group.
* Extent pools are directories on the storage server (default
  `<data>/pools/P<n>`, or `mkextpool -path DIR`).
* Each LCU (and FB LSS) is its own Hercules shared device server, volumes
  under device numbers = volume IDs, attached/detached live.
* IOCP mode must map correctly (2107 control units, CUADD = LCU).
* The old ways of giving DASD (profiles, device map, Shared I/O, HMC Shared
  DASD Server) stay as they are.
* Docs are written as each step is finished.
* The operations manual at the user's iCloud link could not be downloaded
  (proxy blocks icloud.com); references used: DSCLI guide GC27-4212-08,
  Redbook SG24-8323 (ch. 11, GUI).
