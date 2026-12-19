# TS7700 tape library

*Hercules extension.* HERC-SE can hold the tape volumes of every CPC in one
place: a tape library console modelled on an IBM TS7760 (machine type 3957,
model VEC), a virtual tape library. Its virtual volumes are Hercules HET files
in its tape volume cache. The partitions of any CPC mount them on virtual 3490E
drives through their Support Element, as a real TS7700 is cabled to the CPCs'
FICON channels. Behind the cluster there can be a physical library modelled on
a TS4500, to which the volumes are copied (a TS7700T).

The tape library is an addition. The other ways of giving partitions tapes are
unchanged: a tape file in a profile, the Media Library and Mount Media, and
serially shared tape on one CPC. An installation that uses only one way can
hide the other's menus: Console Default User Settings, I/O Menus page (Access
Administrator).

## Concepts

| Part | What it is here |
|---|---|
| Cluster | The tape library console: one TS7760 cluster, a grid of one cluster. It has a **distributed library** ID and a **composite library** ID (five hexadecimal digits each); hosts name the library by either. |
| Virtual volumes | Six-character VOLSERs, each a HET file in the **tape volume cache** (`<data>/cache/VOLSER.het`), made with a VOL1 label by Hercules' `hetinit`. Media type ECCST (a 3490E cartridge). |
| Virtual drives | 256 3490E drives, **VTD000-VTD0FF**, in 16 virtual control units of 16 drives: VTD000-VTD00F are CUADD=0, VTD010-VTD01F CUADD=1, and so on. |
| Categories | Four hexadecimal digits, as in z/OS's DEVSUPxx. **FF00** is insert and **FF20** damaged; **0002** (scratch, with private category 000F) and **000F** are made at installation. A scratch mount takes a volume of a scratch category, writes a new label on it and moves it to the category's private category. |
| Constructs | Storage groups, management classes, storage classes and data classes (1-8 characters), as the host's DFSMS names them. A storage class also chooses the volume's **tape partition** when there is a physical library: CP0 keeps it in the cache only, CP1-CP7 (CP1 by default) copies it to tape. |
| Host attachments | One for each CPC whose partitions use the library. Each has an **attachment key**: the CPC's SE attaches with it, and the library knows which CPC holds which volume. |
| Users and roles | The library's own user IDs: Administrator, Lead Operator, Operator, Read Only and Service Representative. |

A volume is used by one CPC at a time: while a drive of one host holds it, a
mount from another is refused (TL0505E). The host's SE downloads the volume
into its own cache (`<se data>/tapecache`) when it is mounted and gives it back
when the drive is unloaded, the partition is deactivated or the SE stops; the
library keeps the copy that was written last.

**A Support Element that stops without shutting down** (a crash, a kill)
gives back, when it starts again, every volume its partitions held: uploaded
when it was written, demounted at the library either way, also a volume
whose download was not finished. Copies in its cache that no mount names
are deleted. The Hercules processes of its partitions outlive such a stop
(nothing can control them any more): the SE ends them when it starts, and
says so in View Console Events. The storage console does the same with its
device servers, and the HMC with its Shared DASD Server.

## Starting the tape library console

```sh
./tape.sh --port 9980 --config ~/.hmcse/tape_config.json --data ~/.hmcse/tape_data
```

These are the defaults. The data directory holds the tape volume cache
(`cache/`) and the physical library's cartridges (`physical/`). The console
prints a **setup key** when it starts for the first time. Open
`http://SERVER:9980`, log on as **admin** with password **admin**, and give a
new password and the setup key. In the Docker lab (`container/compose.yaml`) the
setup service does this, with `TAPE_PASSWORD` (`passw0rd`).

The console has three pages, all with the same user IDs:

| Address | What it is |
|---|---|
| `/` | The **Management Interface** (MI) |
| `/tssc` | The **service console**, after a TS3000 System Console (TSSC) |
| `/library` | The **physical library** (a TS4500-style GUI) |

### Older models

`--model` makes the console an older tape system. The model is chosen when
the console is first started and kept: a library with volumes or host
attachments keeps its model.

```sh
./tape.sh --model vts  --port 9980 --config ~/.hmcse/vts.json  --data ~/.hmcse/vts
./tape.sh --model 3480 --port 9980 --config ~/.hmcse/3480.json --data ~/.hmcse/3480
```

| | TS7760 (`ts7760`, default) | 3494 VTS B20 (`vts`) | 3480 Tape Subsystem (`3480`) |
|---|---|---|---|
| Era | z/OS | S/390 (OS/390, MVS/ESA) | S/370 (MVS 3.8, VM/370) |
| Machine type-model | 3957-VEC | 3494-B20 | 3480-A22 |
| Drives | 256 virtual 3490E, 16 control units | 128 virtual 3490E, 8 control units | 8 3480 drives, one control unit (IOCP `UNIT=3480`) |
| Media | ECCST | ECCST | CST |
| Mounts | automated, from the hosts' requests | automated | **manual**: the operator mounts each cartridge |
| Categories, constructs | yes | yes (Advanced Policy Management) | no |
| Physical library (back end) | optional | optional (the 3494's 3590 drives) | no |
| LIBRARY REQUEST, RESTful API, logical WORM, expire hold, Copy Export | yes | no | no |

The Management Interface shows the model's name and only the pages it has. A
request for what a model does not have is refused with **TL0013E**.

**A manual 3480 subsystem** has no library: when a host asks for a mount (the
SE's Automatic Mounts, or a Mount from the SE), the request waits on the
console's **Tape Drives** page under **Mount requests**, as the operator's
console message would. **Mount** opens the mount dialog with the drive, the
host and the VOLSER asked for filled in (for SCRTCH, give any free
cartridge's VOLSER); once mounted, the SE loads it on the guest's drive as it
does any stand-alone mount. **Cancel** drops a request. The SE tells the
partition **SE0092I** (the request waits for the operator).

On the SE, a library's drives must have the model's device type: 3480
devices (a `CNTLUNIT UNIT=3480` in IOCP Mode, or `0480 3480 tl:TL01/VTD000`)
for a 3480 subsystem, 3490 for the others, and only as many drives as the
model has.

## The Management Interface

The MI follows the TS7700's. The icons on the left open the pages; the banner
shows the composite library, the cluster and the page as a breadcrumb, with the
event bell (new warnings and errors). At the bottom are the **LI REQ Command**
panel and three gauges: physical cache, copy or premigration queue, and health.

![Cluster Summary](screenshots/118-tl-cluster-summary.png)

| Menu | Pages |
|---|---|
| Systems | **Grid Summary**; **Cluster Summary**: a drawing of the cluster whose parts show their details, Actions > Modify Cluster Identification, **Cluster State > Service Prep / Online**, Download Cluster Summary (CSV); **Physical Library** (opens `/library`) |
| Monitor | **Events**; **Performance**: virtual mounts by host, volumes by category |
| Virtual | **Virtual Tape Drives**: stand-alone mount, unmount, Assign Host Device Numbers, Properties; **Virtual Volumes**: insert a range, modify category or constructs, delete, details, Remove from Cache; **Categories** |
| Constructs | Storage groups, management classes, storage classes (with the tape partition), data classes |
| Access | **Users**, **Roles and Permissions** |
| Settings | **Cluster Settings** (logout time, cache size, login message), **Host Attachments** (add a host, its attachment key, a new key) |
| Service | **Library Request**, **Service Console (TSSC)** |

The tables sort by a column (click its heading; again to reverse), choose
their columns (Actions > **Customize Columns**, kept in the browser), and show
the total, filtered and selected counts and the time of the last refresh.

![Virtual Volumes](screenshots/119-tl-virtual-volumes.png)

**Service Prep.** Before work on the cluster, Cluster State > Service Prep
stops new mounts (TL0801E); the volumes mounted stay until the hosts unload
them. Online ends it.

**Delete.** Only volumes of the insert category or of a scratch category can be
deleted, and never a mounted one: move a private volume to a scratch category
first.

**Stand-alone Mount.** A volume mounted from the MI goes to a host, for example
to IPL stand-alone services from it: the host's SE takes it for the device its
partition defines on that drive.

## Attaching a CPC

Add a host for the CPC on the MI (Settings > Host Attachments > **Add Host**)
and show its **attachment key**. On the CPC's SE, as SYSPROG: CPC Configuration
> **Tape Libraries** > **Add**: a name for the library (for example TL01), the
console's address, the key, and the CHPIDs cabled to it (blank: any). The HMC
has the same task. The window shows the library, its scratch volumes, the
virtual drives the CPC's partitions define and what is mounted on them.

![Tape Libraries on the SE](screenshots/124-se-tape-libraries.png)

A partition gets drives in one of two ways:

* **Image profile** (profile mode): a device names a drive,
  `0580 3490 tl:TL01/VTD000` (or with the drive's number alone,
  `tl:TL01/00` to `tl:TL01/FF`).
* **IOCP Mode**: a 3490 control unit on the library's CHPIDs gives the
  partition the drives of one virtual control unit:

  ```
  CNTLUNIT CUNUMBR=0590,PATH=((CSS(0),50)),UNIT=3490,CUADD=1,UNITADD=((00,16))
  IODEVICE ADDRESS=(0590,16),CUNUMBR=0590,UNIT=3490,UNITADD=00
  ```

  Devices 0590-059F are VTD010-VTD01F.

Give each CPC its own drives: a drive holds one host's volume at a time.

## Mounting volumes

**Mount Media** (Recovery) on a library drive lists the library's volumes and
a scratch volume of each scratch category. Mount takes the volume from the
library; Unload gives it back. The Tape Libraries window has **Mount Volume**
and **Unload** too.

![Mount Media on a library drive](screenshots/125-se-mount-media-library.png)

**Automatic mounts.** The SE answers the operating system's mount requests on
the partition's console from the library: IEF233A and IEF233D (z/OS), IEC501A
and IEC501E, `M devnum,volser`. A request for SCRTCH or PRIVAT takes a scratch
volume of the category chosen in Tape Libraries > **Automatic Mounts...**
(0002 unless changed); a VOLSER is mounted by name. The result is a hardware
message: **SE0090I** (mounted), **SE0091W** (not mounted, with the reason) or
**SE0092I** (a manual 3480 subsystem: the request waits for its operator).
Automatic Mounts can be turned off.

**Unloading.** When the guest unloads the drive (Hercules HHC00201I, tape
closed), the SE gives the volume back, uploading it when it was written. An
unload leaves an interrupt pending on the device: until the guest takes it,
Hercules refuses a new mount on that drive (HHC02231E), and the SE says so and
gives the volume back. A System Reset clears it.

## Tapes from and to the Media Library

The Tape Libraries window moves tapes between the CPC's Media Library and the
library (System Programmer):

* **Import...** copies a Media Library tape file (AWS or HET) into the library
  as a new virtual volume. Its VOLSER is its VOL1 label's, or the one given (a
  given one must match the label, when there is one). The file is checked to
  be a whole tape: its block headers must chain from the first byte to the
  last. It goes to the category given: FF00 (insert) unless another is chosen.
* **Export...** copies a virtual volume into the Media Library as a new file
  (VOLSER.het unless named); the volume stays in the library. A volume that
  another CPC has mounted is refused until it is given back (what that CPC
  writes is not in the library yet); a migrated volume is copied from its
  cartridge.

## Retention: logical WORM, expire hold, Copy Export

* **Logical WORM** is an attribute of a data class (Constructs > Data Classes,
  Logical WORM). A volume scratch-mounted with that data class becomes a WORM
  volume with a new WORM identifier. Its first write is kept; a later write
  that changes any of the data already on it is refused (the volume keeps its
  old data, an error event TL0130E opens a TSSC service event) and the SE
  reports the refusal. A write that keeps all the data and adds blocks after
  it (an append) is accepted. A WORM volume is written again only after a new
  scratch mount, which gives it a new identifier.
* **Expire time** of a scratch category (Categories, Expire time in hours):
  a volume returned to the category keeps its data that long; then the data is
  deleted and the volume is an empty, standard-labelled one again. Without an
  expire time the data stays until the volume is scratch-mounted.
* **Expire hold**: until the expire time passes, the volume is not taken for a
  scratch mount, moved to another category or deleted (TL0131E): its data
  cannot be lost or brought back before then. The hold ends on its own when
  the expire time passes. The Virtual Volumes page shows it (column Expire
  Hold Until, and Details).
* **Copy Export** (Virtual Volumes > Actions > Copy Export...) writes the
  selected volumes, with their categories, constructs and WORM attribute, into
  one archive (manifest.json and VOLSER.het each) that the browser downloads.
  The volumes stay in this library. **Copy Export Import...** on another
  library inserts the archive's volumes: categories and constructs that
  library does not have are left out (the volume goes to FF00 Insert, or has no
  construct), volumes it has already, or that are not whole tapes, are
  skipped. A file that is not such an archive is refused (TL0140E).

## Grid

Two or more tape library consoles (TS7760 model) can form a **grid**, as
TS7700 clusters do: each holds a copy of the grid's volumes, and a host
attached to any of them can mount any volume.

**Joining.** A cluster joins with no virtual volumes. On the cluster that is
in the grid already, **Grid Summary > Actions > Grid Key** shows its key. On
the joining cluster, **Grid Summary > Actions > Join Grid...** takes that
cluster's address and key, and the joining cluster's own address as the
others reach it (for https://, the other cluster's certificate is pinned: the
fingerprint given, or the one it shows). The joining cluster gets the next
cluster number (0-7), the grid's composite library ID, categories and
constructs, and copies of the volumes. Every cluster learns of the others.

**Copies.** Every second each cluster sends the others what changed:
categories and constructs (the newest wins), each volume's metadata
(category, constructs, WORM, owner), and its data according to its
management class's **copy mode** (Constructs > Management Classes):

| Copy mode | The volume's data on the other clusters |
|---|---|
| DEFERRED (default) | Copied from a queue, a moment after the host gave the volume back |
| RUN | Copied before the host's demount completes (if a cluster cannot be reached then, the copy is deferred) |
| NOCOPY | Not copied: the other clusters keep the metadata only |

**Ownership.** Each volume has an owning cluster, the only one that mounts
it. A cluster asked to mount a volume it does not own takes ownership from
the owner first (refused while the volume is mounted there, TL0505E) and, if
its copy is older or it has none (NOCOPY), gets the latest copy from a
cluster that has it. A scratch mount takes a free scratch volume this
cluster owns, or takes over a free one of another cluster.

**A cluster is gone.** Grid Summary shows the clusters and whether they can
be reached. A volume owned by a cluster that cannot be reached is not
mounted (TL0602E) until the operator puts this cluster in **Ownership
Takeover Mode** for that cluster (Grid Summary > Actions). Then this cluster
takes ownership of such volumes when they are mounted, with the latest copy
the reachable clusters have (TL0604E if none has it). Enable it only when
the other cluster is really down, or both could write the same volume.

`LI REQ,STATUS,GRID` lists the clusters, and the RESTful API's `clusters`
endpoint returns all of them. The Virtual Volumes page has the columns
**Owner Cluster** and **Copy** (Customize Columns).

## RESTful API

The console serves the TS7700 RESTful API (IBM TS7700 Release 6.0 Guide,
SG24-8464, chapter 17), for automation. As on a TS7700 it reads: changes are
made in the Management Interface, by the hosts or with LIBRARY REQUEST.

Get a token with a console user ID and password (any role; a user who must
change the password is refused until it is changed in the MI). It is valid for
the MI's session timeout (Cluster Settings); a POST with a token that is still
valid renews it:

```
$ url=https://tapelib:9980
$ tok=$(curl -s -k -X POST -H "Content-Type: application/json" \
    -d '{"username":"admin","password":"..."}' $url/api/v1/token | jq -r '.data[0].token')
$ curl -s -k -H "Authorization: Bearer $tok" "$url/api/v1/categories?type=scratch" | jq
```

A response is `{"metadata": {...}, "data": [...]}`. The endpoints, under
`/api/v1/` and `/api/v2/`: `clusters`, `categories` (with `expireTime`,
`expireHold` and the volume counts), `virtualVolumes`, `virtualDrives`,
`storageGroups`, `managementClasses`, `storageClasses`, `dataClasses` (with
`logicalWorm`) and `events`. A query takes:

* filters: `attribute=value`, joined with `&`; a nested attribute as
  `parent.child` (`owningClusters.virtualVolumes=5`);
* `sort=attribute`, or `sort=-attribute` for descending;
* `limit=x&offset=y` (both, offset counting from 0).

With `Content-Type: text/csv` the answer is CSV. `GET /api/docs` gives the API
description document (OpenAPI, YAML). Errors are
`{"message": ..., "statusCode": n}`: 401 for a missing or expired token or a
bad password, 400 for an unknown attribute or bad pagination, 405 for any
method but GET. The console logs each token it gives out and each failed
logon in its events.

## LIBRARY REQUEST

`LI REQ,library,keyword[,keyword...]` (or `LIBRARY REQUEST`) on a partition's
operating system console is answered in a multi-line **CBR1280I** message, as
z/OS shows the TS7700's answer. The library is named by its distributed or
composite library ID or by its name on the SE (TL01). The Tape Libraries
window (**Library Request...**), the MI's LI REQ Command panel and the MI's
Library Request page send the same requests.

| Keyword | Answer |
|---|---|
| STATUS[,GRID] | Cluster state, drives in use, volumes, cache, copy and recall queues, the back end |
| LVOL,volser | One virtual volume: category, state, size, residency (resident, premigrated, migrated), physical volume, constructs |
| CACHE | Cache size and use, volumes in the cache, premigrated, migrated, premigration queue |
| SETTING | Logout time, cache size, scratch categories, host attachments |
| DRIVES | The virtual drives in use |
| CATS | The categories and their volumes |
| PDRIVE | The physical drives |
| RECALLQ | The recall queue and the recalls made |
| PVOL,volser | One physical volume (cartridge) |
| HELP | The keywords |

![LI REQ Command panel](screenshots/120-tl-lireq.png)

## The physical library (TS7700T)

`/library` is the physical library behind the cluster, after a TS4500 GUI:
frames of storage slots (40 a frame), four physical drives and an I/O station
of 16 slots. The **System** page draws the frames with each slot's cartridge
(scratch, filling, full, or loaded in a drive).

![Physical library](screenshots/121-tl-library-system.png)

The back end is off until it is turned on in **Settings**. Then:

* **Cartridges** are inserted at the **I/O Station** (Insert Cartridges, then
  Close Door: the library inventories them into free slots as scratch
  cartridges). Each cartridge is a directory, `<data>/physical/VOLSER`.
* **Premigration.** A virtual volume of a tape partition (its storage class's
  CP1-CP7) is copied to a cartridge by a physical drive, after the
  premigration delay: it is then in the cache and on tape (**Premigrated**).
* **Migration.** When the tape partition's volumes in the cache are more than
  its size, the least recently used premigrated volumes are removed from the
  cache (**Migrated**). The MI's Virtual Volumes > **Remove from Cache** does
  the same for chosen volumes.
* **Recall.** A mount of a migrated volume copies it back from its cartridge
  first, from the MI, the SE, Mount Media and automatic mounts alike.
* A volume written again, mounted as scratch or deleted loses its tape copy (it
  is premigrated again). **Reclamation** copies the active volumes of a
  cartridge to another and makes it scratch: automatically for full cartridges
  under the reclaim threshold, or Cartridges > **Reclaim**.
* **Eject** (Cartridges) moves empty cartridges to the I/O station; Remove from
  I/O Station takes them out of the library. A cartridge that holds volumes must
  be reclaimed first.
* **Drives** can be taken offline. With no drive online, premigration waits and
  a recall fails (TL1008E).

![Cartridges](screenshots/122-tl-library-cartridges.png)

| Setting | Default |
|---|---|
| Back end | off |
| Frames | 2 |
| Cartridge capacity | 1024 MiB |
| Tape partition size in cache | 1 TiB |
| Premigration delay | 0 seconds |
| Reclaim threshold | 10% active data |

## The service console (TSSC)

`/tssc` is for the service representative: a user with the **Service
Representative** role (or an Administrator).

| Page | What it does |
|---|---|
| Attached Systems | The cluster, its heartbeat and open service events; Service Prep and Online |
| Service Events | Problems with a reference code (TSnnnn, after the TLnnnnE message), first and last seen and a count; close, reopen, call home, notes. The cluster's errors and failed health checks open them. |
| Health Check | The cache directory and its free space, the volume files, files without a volume, the drive mounts, the tape copies, the physical drives and scratch cartridges, the Hercules utilities, the cluster state |
| Data Collection | A .tar.gz of the configuration (without passwords and attachment keys), the events, service events, volumes, drives, health check and code levels |
| Call Home, Remote Support | Settings and tests, **recorded only**: HERC-SE makes no outbound connection |
| Code Levels, Console Log | Versions; the events |

![Health Check](screenshots/123-tl-tssc-health.png)

## Through the HMC

The HMC has **Tape Libraries** (Configuration) for each CPC, and Mount Media,
library requests and Automatic Mounts. It sends them to the CPC's SE, with the
SE's task checks: Tape Libraries for System Programmers, Mount Media for
operators too.

**I/O Subsystems** (HMC Console Actions, System Programmer) lists the storage
systems and tape libraries of all CPCs: one row per subsystem (by its
console's address) with the CPCs attached to it, its volumes or scratch
volumes and mounts, and whether every CPC communicates with it.

![Tape Libraries on the HMC](screenshots/126-hmc-tape-libraries.png)

## Checking it end to end

`examples/tape-library-test/mktapeprog.py` makes a small ESA/390 guest program
that writes a block on a drive or reads it back and compares it; it ends in a
disabled wait whose PSW address is 600D on success (0BA4: an I/O error or no
tape, 0BA5: the data differs). `examples/tape-library-test/e2e.py` starts a
library with its physical library and two SEs on one machine and checks the
whole path: a scratch mount request on CPC 1, the write, the unload,
premigration, removal from the cache, a specific mount request on CPC 2 that
recalls the volume, the read, a refused second mount, LI REQ, and release on
deactivation.

```sh
HERCULES_BIN=/opt/hercules/bin/hercules python3 examples/tape-library-test/e2e.py
```

## HTTPS

`--tls` serves the console over HTTPS, with a self-signed certificate it makes
in its data directory (`https-cert.pem`, `https-key.pem`), or with your own:
`--tls-cert FILE --tls-key FILE`. When it starts it prints the certificate's
SHA-256 fingerprint. On the SE, give the console's address as `https://host:port`:
the SE pins the certificate. Leave **Certificate (SHA-256)** blank to take the
one the console shows (compare it with the one it printed), or give it to have
any other certificate refused at once. The SE checks the fingerprint on every
connection; if the console's certificate changes, the SE cannot connect until
the definition is changed with the new fingerprint. Over HTTPS the attachment
keys, the logon passwords and the volumes' data are encrypted.

## Backing up the console

**Cluster Settings > Download Backup** (Administrator), or `GET /api/backup`,
gives a `.tar.gz` of the console's configuration: users, hosts and their
attachment keys, categories, constructs, the volume definitions and the
physical library (not the volumes' contents, which are in the cache and
cartridge directories). To restore it, stop the console and run

```sh
./tape.sh --restore BACKUP.tar.gz --config ~/.hmcse/tape_config.json
```

then start it as usual. Keep the backup as safely as the console: it holds
password hashes and attachment keys. A CPC's tape library definitions are in
the SE's own Backup Critical Data; the volumes its partitions hold at the time
are not (they are state, not configuration), and a restore keeps the SE's
current ones.

## Messages

The tape library console's messages are **TLnnnnE**; the SE's automatic mounts
give **SE0090I**, **SE0091W** and **SE0092I**.

| Range | About |
|---|---|
| TL0001E-TL0013E | Logon, passwords, users and roles, settings; TL0013E: the model has no such function |
| TL0101E-TL0112E | Virtual volumes (VOLSERs, ranges, insert, delete) |
| TL0120E-TL0140E | Imported tapes (TL0120E-TL0122E), logical WORM (TL0130E write refused), expire hold (TL0131E), Copy Export (TL0140E) |
| TL0201E-TL0208E | Categories (TL0207E-TL0208E expire time and hold) |
| TL0301E-TL0305E | Constructs, the storage class's tape partition, logical WORM (data classes only), copy mode (management classes only) |
| TL0401E-TL0404E | Host attachments |
| TL0501E-TL0513E | Virtual drives and mounts (TL0502E drive in use, TL0504E no scratch volume, TL0505E volume mounted elsewhere, TL0512E volume file missing, TL0513E no such mount request) |
| TL0601E-TL0609E | Grid: ownership (TL0601E owned by another cluster, TL0602E its owner cannot be reached), copies (TL0603E a cluster's answer, TL0604E no latest copy), joining (TL0605E-TL0609E) |
| TL0701E-TL0702E | Library requests |
| TL0801E-TL0802E | Cluster state (TL0801E: Service Prep, no new mounts) |
| TL0901E-TL0913E | Service console (service events, call home) |
| TL1001E-TL1017E | Physical library: cartridges, I/O station, drives, premigration, recall (TL1008E no drive online, TL1009E no scratch cartridges, TL1013E cartridge not in the library) |

An error event (for example TL1009E or TL1013E) also opens a service event in
the TSSC, reference code TS and the same four digits.
