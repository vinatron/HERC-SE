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
**Step 12 in progress** (storage console models), split into:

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
* 12b next: ESS Specialist-style console (`web/ess/`: Welcome, Status,
  Storage Allocation, S/390 Storage with Configure LCU / Configure CKD Disk
  Group / Add CKD Volumes, Open Systems Storage, Users, Copy Services with
  Volumes, Paths, Tasks) and the ESS Copy Services CLI (`rsExecuteTask.sh`,
  `rsQuery.sh`, `rsQueryComplete.sh`, `rsList2105s.sh`, `rsTestConnection.sh`,
  `rsPrimeServer.sh`) running saved tasks (stored DSCLI lines).
* 12c: RAMAC 2 console (`web/ramac/`, 3270-style operator panels).
* 12d: SE end-to-end test (IOCP 2105 and 3990/6310), docs, screenshots.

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
| 5 | done, validated: SE attachment: Storage Systems task (URL, attachment key, FICON CHPIDs); IOCP `CNTLUNIT UNIT=2107,CUADD=LL` + `IODEVICE UNITADD=VV` -> volume LLVV; profile lines `devnum 3390 ds8k:NAME/LLVV`; FB as 9336; activation warnings; SE side keeps `/api/attach/events` open and opens `/api/attach/tunnel` per Hercules connection (see `val_server.py`-style proxy) | to do |
| 6 | done, validated: Dynamic I/O: activate an IOCDS on a running CPC (attach/detach the difference, like HCD ACTIVATE); storage volume create/delete attaches/detaches live in partitions whose IOCDS defines them. z/VM DEFINE via CHSC cannot be emulated | to do |
| 7 | HMC: Storage Systems through the HMC (Configuration list), Activate Dynamically through the HMC | done, validated |
| 8 | done, validated: Container (`docker` branch): storage role, compose service, GNS3 template and symbol; **add the shared FBA sscanf patch to `container/Dockerfile`** | to do |
| 9 | End-to-end test: two CPCs sharing volumes of one storage system | done, validated with a guest program (`examples/shared-volume-test`) |
| 10 | done: Docs: finish `docs/guide/storage.md` (GUI, attaching, dynamic I/O, messages), README, CHANGES, screenshots; PR dev -> main | to do |
| 11 | done, validated: Copy services: FlashCopy (freeze via tunnel + `sf+`, copy frozen base, `sf- vol merge`), Metro Mirror / Global Copy to a second storage console (forward SHRD_WRITE frames); `mkflash`/`mkpprc`...; never rsync a file Hercules has open | to do |
| 12 | Storage console modes (asked by the user): IBM ESS 2105 "Shark" in S/390 mode (ESS Specialist-style interface, ESS CLI of its era, 3990-6 LCUs, 3390/3380, ESCON/FICON, CU type 2105) and RAMAC 2 Array for the S/370 era (3990-3 / 3880 emulation, 3380 volumes, and 9336 FBA volumes as the user asked (9336 attaches through a 6310 control unit), operator-panel / 3270-style configuration). Same back end; mode chosen at setup (e.g. `--model`). Research period manuals first | to do |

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
