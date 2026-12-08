# DS8884 storage system: progress marker

Kept up to date at each checkpoint, so work can be validated and resumed
from here. Branch: `dev`. Design and user decisions are at the end.

## Where to pick up

**Current step: 8, container.** Done on a local branch `docker-st`
(worktree `/tmp/claude-0/dockerwt-st`, based on origin/docker; commit
"Container: DS8884 storage console role (to be tested)", not pushed yet):
Dockerfile (FBA sscanf patch, `storage.s[h] dscl[i]` copied when present,
EXPOSE 9970), entrypoint `storage` role (says so and sleeps when the image
has no storage code, as on `docker` until dev is merged), compose `storage`
service + volume, autosetup (admin password STORAGE_PASSWORD, CKD pools,
LCUs 80/81, volumes 8000-8003, 8100-8101, FICON host per CPC, DS01 on each
SE, LINUX01 devices 0B80-0B81), container README and GNS3.md (Storage
template, node 10.0.0.20, setup and attach steps). The test image is built
from a `docker-dev` worktree (`/tmp/claude-0/dockerdev-st`) with these
container files copied in. **Next:** finish the build, `docker compose up`,
check the setup log, the attachments and a LINUX01 activation, then push
`docker-st` to `origin/docker` (the Action copies container/ to docker-dev).
If the worktrees are gone: recreate them and redo the container edits from
this description.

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
| 8 | **in progress:** Container (`docker` branch): storage role, compose service, GNS3 template and symbol; **add the shared FBA sscanf patch to `container/Dockerfile`** | to do |
| 9 | End-to-end test: two CPCs sharing volumes of one storage system | to do |
| 10 | Docs: finish `docs/guide/storage.md` (GUI, attaching, dynamic I/O, messages), README, CHANGES, screenshots; PR dev -> main | to do |
| 11 | Copy services: FlashCopy (freeze via tunnel + `sf+`, copy frozen base, `sf- vol merge`), Metro Mirror / Global Copy to a second storage console (forward SHRD_WRITE frames); `mkflash`/`mkpprc`...; never rsync a file Hercules has open | to do |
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
