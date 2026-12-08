# DS8884 storage system: progress marker

Kept up to date at each checkpoint, so work can be validated and resumed
from here. Branch: `dev`. Design and user decisions are at the end.

## Where to pick up

**Current step: 6, Dynamic I/O.** Written (to be tested): `hmcse/dynio.py`
(DynamicIO: `storage_changed` -> `sync_storage` attaches/detaches storage
devices of running partitions; `plan`/`activate` for activating an IOCDS
dynamically, refusing OSA/OSC/CTC changes, shared I/O changes and active
partitions missing from the IOCDS; routes GET/POST
`/api/cpcs/{cpc}/iocds/{slot}/dynamic`; messages SE0085I, SE0086W),
wired in `se_server.py` (`img.dyn_lines` at activation, cleared at
deactivation), and Options > Activate Dynamically in the IOCDS window
(`web/app.js`). **Next: test** (scratchpad `val_dynio.py`: create/delete a
volume on the storage console -> device attached/detached in running
partitions; build a changed IOCDS and activate it dynamically; a refused
plan), then document (chapter section + appendix SE0085I/SE0086W), commit.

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
| 6 | **in progress:** Dynamic I/O: activate an IOCDS on a running CPC (attach/detach the difference, like HCD ACTIVATE); storage volume create/delete attaches/detaches live in partitions whose IOCDS defines them. z/VM DEFINE via CHSC cannot be emulated | to do |
| 7 | HMC: list storage systems and status (optional) | to do |
| 8 | Container (`docker` branch): storage role, compose service, GNS3 template and symbol; **add the shared FBA sscanf patch to `container/Dockerfile`** | to do |
| 9 | End-to-end test: two CPCs sharing volumes of one storage system | to do |
| 10 | Docs: finish `docs/guide/storage.md` (GUI, attaching, dynamic I/O, messages), README, CHANGES, screenshots; PR dev -> main | to do |
| 11 | Copy services: FlashCopy (freeze via tunnel + `sf+`, copy frozen base, `sf- vol merge`), Metro Mirror / Global Copy to a second storage console (forward SHRD_WRITE frames); `mkflash`/`mkpprc`...; never rsync a file Hercules has open | to do |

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
