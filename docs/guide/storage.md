# DS8884 storage system

*Hercules extension.* HERC-SE can hold the DASD of every CPC in one place: a
storage console modelled on an IBM DS8884 (machine type 2834, model 984). Its
volumes are DASD image files on the storage server. The partitions of any CPC
reach them through their Support Element, just as a real DS8884 is cabled to
the CPCs' FICON channels.

The storage system is an addition. The other ways of giving partitions DASD
are unchanged: image files in a profile or the device map, Shared I/O on one
CPC, and the HMC's Shared DASD Server.

<!-- Chapter outline: written as each part is built.
  1. Concepts (done)
  2. Starting the storage console (done)
  3. Logging on, the setup wizard (done)
  4-9. The Storage Management GUI (done; screenshots with step 10)
 10. The DSCLI: embedded, the dscli program, scripts, profile (done)
 11. Attaching a CPC: Storage Systems task; IOCP (2107, CUADD); profiles (done)
 12. Dynamic I/O (done)
 13. Messages and limits
 14. Checking shared volumes (done: examples/shared-volume-test)
 15. Storage system models: ESS 2105, RAMAC 2 (done)
-->

## Concepts

The storage system is configured in the same layers as a real DS8884. The
DS GUI's **Create Pool Pair** task builds the first three layers in one step.

| Layer | What it is here |
|---|---|
| Array sites S1-S8 | Eight drives of 1.2 TB each, on device adapter pairs 0 and 2. They are delivered with the storage system and cannot be changed. |
| Arrays (A0, A1, ...) | One array site in RAID 5, 6 or 10. On sites S1, S2, S5 and S6 an array keeps a spare drive (for example RAID 5 is 6+P+S there and 7+P elsewhere). |
| Ranks (R0, R1, ...) | An array formatted for CKD or FB volumes, giving its extent pool capacity in extents: 1113 cylinders for CKD, 1 GiB for FB. |
| Extent pools (P0, P1, ...) | **A directory on the storage server.** It holds the image files of the volumes created in the pool. Even-numbered pools belong to rank group 0 (server 0), odd ones to rank group 1. |
| LCUs and LSSs | Logical control units of CKD volumes (`mklcu`), and logical subsystems of FB volumes (made when the first FB volume of an LSS is created). An LCU's number is the first two digits of its volumes' IDs. **Each LCU and LSS has its own device server** (see below). |
| Volumes | CKD base volumes (3390, 3390-A, 3380), PAV alias volumes, and FB volumes. A volume ID is four hexadecimal digits, `LLVV`: LCU or LSS `LL`, volume `VV`. |
| Volume groups (V0, V1, ...) | The FB volumes an open-systems host may use. V10, *FICON/ESCON All*, holds every CKD volume and is used by FICON hosts. |
| Host connections | A host (a CPC's partitions, or an open-systems host) and its volume group. Each has an *attachment key*, which a Support Element uses to reach the volumes. |

The rules a real DS8000 enforces apply here too, with the same kind of
message:

* An address group (the first digit of the LSS: 0-F) holds either CKD LCUs or
  FB LSSs, never both.
* Volumes in an even LSS are created in a rank group 0 (even) extent pool,
  those in an odd LSS in a rank group 1 (odd) one.
* A volume takes whole extents from its pool, so a pool without enough
  available extents refuses it.
* Base and alias volumes of one LCU together are at most 256.

### Extent pools are directories

Each extent pool is a directory on the storage server. By default it is
`pools/P<n>` in the storage console's data directory. When the pool is
created, you can give an existing directory instead, such as a disk mounted
on the storage server:

```
dscli> mkextpool -rankgrp 0 -stgtype ckd -path /mnt/fastdisk ckd_prod
```

A CKD volume is the file `<volume ID>.cckd` in its pool's directory (a
compressed CCKD image). An FB volume is `<volume ID>.cfba` (a compressed FBA
image). The files hold only the tracks that have been written, so a new 3390-9
takes a few kilobytes, however many extents it takes from the pool. `lsextpool
-l` and `showextpool` show each pool's directory, the free space of the file
system it is on, and how much its files take.

Deleting a pool removes its directory only if it is the default one. A
directory you gave is left as it is.

### One device server per LCU

Each LCU, and each LSS of FB volumes, has its own Hercules process: a Shared
Device Server with no processors that serves that LCU's volumes under device
numbers equal to their volume IDs. It is started with the storage console, or
when the LCU is created. A volume created, expanded or deleted while it runs
is attached or detached at once.

The device servers listen on the storage server's loopback interface only, so
nothing reaches a volume except through an attachment. The Support Element of
a CPC with a host connection opens an authenticated tunnel to the storage
console. The storage console sends each of the CPC's connections to the device
server of its volume's LCU and checks every request against the host
connection's volume group.

### Volume sizes

| Volume | Sizes | Notes |
|---|---|---|
| 3390 | 1-65520 cylinders | `-cap` in cylinders, or `mod1`-`mod54` (multiples of 1113). 3339 cylinders is a 3390-3, 10017 a 3390-9. |
| 3390-A | 1-65520 cylinders | Extended address volumes are limited to 65520 cylinders, the most a Hercules CKD image holds. |
| 3380 | 2226 or 3339 cylinders | |
| FB | up to 16 TiB | `-type ds`: GiB; `-type ess`: 10^9 bytes; `-type blocks`: 512-byte blocks. Hercules partitions use FB volumes as 9336 FBA devices. |

A CKD volume is created unformatted, as on a real DS8884: initialize it with
ICKDSF from the partition that uses it. With `-volser` (a HERC-SE addition to
`mkckdvol`) it is created with a VOL1 label and that volume serial, ready to
use. With several volume IDs, or a `-volser` of one or two characters, the
`-volser` is a prefix: each volume's serial is its first two characters
followed by the volume ID (`-volser SY` gives SY8000, SY8001, ...).

## Starting the storage console

The storage console is a third kind of console, beside the SE and the HMC. Run it on the
machine that is to hold the volumes, with Hercules installed (it runs one
Hercules process for each LCU):

```sh
python3 -m hmcse.storage.server --port 9970 \
        --config ~/.hmcse/storage_config.json --data ~/.hmcse/storage_data
```

| Option | Default | What it is |
|---|---|---|
| `--port` | 9970 | The port of the Storage Management GUI, the DSCLI and the attachments. |
| `--config` | `~/.hmcse/storage_config.json` | The storage system's configuration: users, pools, volumes, host connections. |
| `--data` | `~/.hmcse/storage_data` | The default extent pool directories (`pools/`) and the device servers' working directories (`servers/`). |

In the containers of the `docker-dev` branch (and of `docker` once this code
is in `main`), the image's `storage` role runs it: `docker compose -f
container/compose.yaml up` starts one at port 9970, already set up with a few
volumes and attached to both CPCs (see `container/README.md`), and
`container/GNS3.md` describes a **HERC-SE Storage** node for GNS3.

The first time it starts, the storage system is as delivered: array sites
S1-S8, sixteen host ports (I0000-I0033 FICON, I0100-I0133 SCSI-FCP), no arrays,
pools or volumes, and the user ID `admin`. It is given a serial number of its
own (`75xxxxx`), so its storage image ID is `IBM.2107-75xxxxx`. With
`--model ess2105` or `--model ramac2` it is an ESS 2105 or a RAMAC 2 Array
instead (see [Storage system models](#storage-system-models-ess-2105-and-ramac-2)).

## Logging on

Open `http://`*storage-server*`:9970` in a browser, or use the `dscli` program.
The factory user ID is `admin` with the password `admin`. As on a real DS8884,
the first logon asks for a new password. The first time, it also asks for the
**setup key** printed where the storage console was started:

```
  DS8884 storage console: log on as admin (password admin) and enter setup key 3F9A21C7
```

This means that whoever reaches the port first cannot claim the storage system.

A password has at least 8 characters, with letters and at least one digit. A
user ID is locked after 15 failed logons; an administrator unlocks it with
`chuser -unlock`. A new user (`mkuser`) chooses a new password at the first
logon. A GUI session ends after 30 minutes without activity (see *Settings*).

![The logon page](screenshots/95-ds-logon.png)


## The Storage Management GUI

The GUI follows the layout of the DS8880 Storage Management GUI:

* **The title bar** shows the system's name, with a link to the System page,
  and where you are. It also has your user ID, with **Modify password** and
  **Log out**, and **?** for **About** and the DSCLI command list.
* **The icon menu on the left** opens a menu of pages for each area:
  **Monitoring**, **Pools**, **Volumes**, **Hosts**, **Access** and
  **Settings**.
* **The pods at the bottom** show the allocated and total pool capacity, the
  I/O rate, and the system's health. The health pod turns yellow for alerts
  of the last day and red when a device server is down. Click a pod for its
  page. The icon at the bottom right opens the **embedded DSCLI**.

**Every change the GUI makes is a DSCLI command.** A task opens a window with
a progress bar. **View more details** shows each command it ran, with its
output, so the GUI also shows how to do the same with the DSCLI. If a command
fails, the task stops there, and the details show the CMUN message.

Lists can be sorted (click a column heading) and filtered. Select a row
(Ctrl-click or Shift-click for several) and use **Actions**, or right-click
it. Actions the user's role does not allow are greyed out.

| System page | A task and its DSCLI commands |
|---|---|
| ![System page](screenshots/96-ds-system.png) | ![View more details](screenshots/102-ds-task-details.png) |


### The setup wizard

The first time an administrator logs on, after choosing a new password, the
**System Setup** wizard opens. It has four panes: **Welcome**, **System
Name** (the name in the title bar and on the logon page), **Licensed
Functions** (all are activated) and **Summary**. **Finish** saves the name
with `chsi`.

![System Setup](screenshots/97-ds-setup-wizard.png)


### Monitoring

* **System:** a performance graph of the last hour, with the I/O operations,
  bandwidth and open host connections (click one to graph it). Below it are
  the capacity and configuration totals. On the right are the **System Health
  Overview** (processor nodes, enclosures, the console, the LCU device
  servers, attached hosts) and a drawing of the frame. Point at a part of the
  frame to see what it is: the storage enclosures and their array sites, the
  processor nodes and their rank groups, and the I/O enclosures and their host
  ports.
* **Events:** the event log, newest first: logons, every DSCLI change (from
  the GUI, the embedded DSCLI or the dscli program), attachments, and refused
  requests. **Export** saves it as CSV.
* **Performance:** the three graphs at full width. The figures are counted on
  the attachment tunnels: each request of a host to a volume counts as one I/O
  operation.

### Pools

**Arrays by Pool** lists each extent pool with its node, capacity, allocation
and directory, then the pool's arrays and ranks, then what is unassigned
(arrays without a rank, and array sites without an array).

**Create Pool Pair** makes two pools, one for each node:

* **Open Systems** or **IBM Z** makes FB or CKD pools with RAID 6 arrays, the
  default of the DS8880.
* **Custom** chooses the RAID type (5, 6 or 10) and the storage type.
* **Name prefix:** the pools are named *prefix*\_*number*.
* **Arrays:** how many unassigned array sites to use. Each becomes an array
  and a rank, and they are given to the two pools in turn.
* **Directory (node 0)** and **(node 1):** existing directories on the storage
  server for the two pools. Leave them blank for the defaults.

The **Actions** are:

* **Assign to pool:** an unassigned rank, array or array site goes to a pool.
  An array site gets an array of the RAID type you choose.
* **Unassign from pool** and **Delete array**.
* **Rename pool**, **Delete pool** (a pool with no volumes), and
  **Properties**, which shows the pool's directory, the free space of its
  file system and the size of its volume files.

**Volumes by Pool** lists the volumes under their pools.

| Arrays by Pool | Create Pool Pair |
|---|---|
| ![Arrays by Pool](screenshots/98-ds-arrays-by-pool.png) | ![Create Pool Pair](screenshots/99-ds-create-pool-pair.png) |


### Volumes

**Volumes** lists every volume: its name, ID, type, capacity, pool, volume
serial, base volume (for an alias), volume groups, and the size of its file.
**Volumes by LSS** lists the LCUs and FB LSSs, with each one's SSID and
device server, then the volumes by LSS. **Volumes by Host** lists the volumes
each host connection may use.

**Create Volumes** has two quick choices:

* **IBM Z (CKD).** Choose the pool, the first volume ID, the quantity (the
  volumes must fit in one LCU), the volume type (3390, 3390-A or 3380), the
  capacity in cylinders or mod1 units, an optional name prefix and volume
  serial prefix, and the number of aliases for each volume. The dialog says
  whether the LCU exists; if not, it is created with SSID *LCU*00.
* **Open Systems (FB).** Choose the pool, the first volume ID, the quantity,
  the capacity in GiB, GB or blocks, an optional name prefix, and an
  optional volume group to put the volumes in.

The first volume ID suggested is the first free one in an LSS that suits the
pool's node (even LSSs for node 0, odd for node 1).

The volume **Actions** are **Create aliases**, **Rename**, **Expand** (the
volume's device server detaches it while its file is copied to the new size,
then attaches it again), **Map to volume group** (FB volumes), **Delete** (it
deletes the volume files) and **Properties**. **Volumes by LSS** also has
**Create LCUs**, **Modify SSID** and **Delete** for empty LCUs.

| Volumes | Create Volumes |
|---|---|
| ![Volumes](screenshots/100-ds-volumes.png) | ![Create Volumes](screenshots/101-ds-create-volumes.png) |


### Hosts

**Hosts** lists the host connections: the host type, WWPN, volume group, how
many volumes the host may use, and whether a Support Element is attached
(with how many device connections are open).

**Add Host** has two choices:

* **IBM Z (FICON):** a CPC. It may use every CKD volume, through volume group
  V10.
* **Open Systems / FCP:** choose a host type (the port profile), the host
  port's WWPN and its volume group.

When the host is added, its **attachment key** is shown. Give it, with the
storage console's address, to the CPC's Support Element. **Show attachment
key** shows it again. **New attachment key** replaces it, and Support
Elements using the old key lose the volumes until they are given the new one.

The other actions are **Assign volume group**, **Rename**, **Remove** and
**Properties**. **Volume Groups** lists the volume groups, and creates and
deletes them.

![Attachment key](screenshots/103-ds-hosts-key.png)


### Access

* **Users** lists the user IDs with their role, state and last logon. It
  can **Create user** (the user chooses a new password at the first logon),
  **Modify role**, **Reset password**, **Lock**, **Unlock** and **Delete**.
* **Roles** lists the roles, with what each may do and how many users have
  it.

![Users](screenshots/104-ds-users.png)


### Settings

* **Network** lists the 16 Fibre Channel ports with their protocol and WWPN.
  **Modify Fibre Channel Port Protocols** sets FICON, SCSI FCP or FC-AL
  (`setioport`).
* **System** shows the system's properties (name, serial number, WWNN, code
  levels) with **Rename**, and the licensed functions.
* **Device Servers** lists the Hercules process of each LCU and LSS: its
  state, port and volumes. **Show log** shows its recent messages.
* **GUI Preferences** sets the login message on the logon page, and the
  number of minutes without activity after which a GUI session ends.

| Fibre Channel ports | Device Servers |
|---|---|
| ![Network](screenshots/105-ds-fc-ports.png) | ![Device Servers](screenshots/106-ds-device-servers.png) |


### The embedded DSCLI

The terminal icon at the bottom right opens a DSCLI window with a `dscli>`
prompt. It runs DSCLI commands as the logged-on user, with command history
on the arrow keys. A removal asks `[y/n]` there, as in the dscli program.
The window can be moved by its title and resized from its corner.

![The embedded DSCLI](screenshots/107-ds-dscli.png)


## Attaching a CPC

A CPC's partitions reach the storage system through the CPC's Support
Element. Three steps connect them:

1. **On the storage console**, add a host for the CPC (**Hosts > Add Host >
   IBM Z (FICON)**, or `mkhostconnect -profile "IBM System z - FICON" -host
   CPC1 cpc1`) and note its **attachment key**. For FB volumes, add an Open
   Systems host with a volume group of the FB volumes the CPC may use.
2. **On the Support Element**, open **Storage Systems** (CPC Configuration;
   a Hercules extension) and click **Add**. Give a name for the storage
   system (`DS01`), the storage console's address
   (`http://storage1:9970`), the attachment key, and the FICON CHPIDs cabled
   to it (leave them blank if only one storage system is defined; it is then
   cabled to every CHPID). The SE checks the address and key before it saves
   them.
3. **Give the partitions devices** for the volumes, in IOCP Mode or in the
   image profile (below), and activate them.

The **Storage Systems** window lists each storage system with its storage
image ID, address, CHPIDs, host connection, the number of volumes the CPC may
use, whether the SE is communicating with it, and the open device
connections. Select one to see its volumes, each with the device file that
names it (`ds8k:DS01/8000`), its type, size, volume serial, SSID and state.
**Change** gives a new address, key or CHPIDs (leave the key blank to keep
it), and **Remove** takes the storage system away. Partitions activated
before that keep its devices until they are deactivated.

On the HMC, **Storage Systems** is in the **Configuration** task list: it
opens the same window for each selected CPC, through the CPC's Support
Element. **Activate Dynamically** works through the HMC too, from the
IOCDS window. Viewing storage systems is for the System Programmer and
Service Representative roles; adding, changing and removing them is for the
System Programmer.

The SE keeps an event stream open to each storage system, so the list of
volumes follows every change made on the storage console. If the storage
console cannot be reached, the SE tries again every few seconds (up to every
30 seconds).

![Storage Systems](screenshots/108-se-storage-systems.png)


### In IOCP Mode

A DASD device on a storage control unit (`UNIT=2107`; 2105 and 1750 are
taken too) is a volume of the storage system cabled to the control unit's
CHPIDs. The control unit's `CUADD` is the LCU, and the device's unit address
is the volume number, so the volume ID is CUADD followed by UNITADD:

```
         CHPID PATH=(CSS(0),40),SHARED,PART=((P1,P2)),TYPE=FC
         CHPID PATH=(CSS(0),41),SHARED,PART=((P1,P2)),TYPE=FC
         CNTLUNIT CUNUMBR=8000,PATH=((CSS(0),40,41)),UNIT=2107,CUADD=80,UNITADD=((00,256))
         IODEVICE ADDRESS=(2000,4),CUNUMBR=8000,UNIT=3390B,UNITADD=00
         CNTLUNIT CUNUMBR=8100,PATH=((CSS(0),40,41)),UNIT=2107,CUADD=81,UNITADD=((00,256))
         IODEVICE ADDRESS=(2100,2),CUNUMBR=8100,UNIT=3390B,UNITADD=00
```

Devices 2000-2003 are volumes 8000-8003, and devices 2100-2101 are 8100-8101.
These devices need no entry in the device map. Both partitions use the same
volumes: the storage system shares them, as a real DS8884 does, and the
SE's shared I/O controller is not involved. `UNIT=3390A` (PAV alias) devices
are left out, as for any control unit: Hercules does not do PAV.

### In an image profile, or the device map

Any device can name a volume with the device file `ds8k:`*NAME*`/`*LLVV*:

```
0A80 3390 ds8k:DS01/8000
0A81 3390 ds8k:DS01/8001
0B00 9336 ds8k:DS01FB/1000
```

The device type must suit the volume: 3390 or 3380 for a CKD volume of that
type, and 9336 (FBA) for an FB volume. Here `DS01FB` is the same storage
console, defined a second time with the attachment key of the Open Systems
host whose volume group holds volume 1000. In IOCP Mode, the device map
takes the same files for devices on control units of other types.

### When a volume is missing

A device whose volume does not exist, is of another type, is not online, or
whose storage system cannot be reached when the partition is activated is
left out of the partition. Each such device gets an SE0064W hardware message
that says why, for example:

```
I/O configuration: Device 2101: storage system DS01 has no volume 8101 this CPC may use; the device is not defined
```

The device lists of the SE (Channel Problem Determination, Mount, and so on)
show a storage system volume by its device file, `ds8k:DS01/8000`. DASD
shadow files are not available for these volumes, because their files are on
the storage system.

### Checking that two CPCs share a volume

`examples/shared-volume-test/mkprog.py` makes two tiny standalone programs
that check, without an operating system, that partitions really share a
volume. One writes a record on cylinder 1 of device 0B80 with a CKD channel
program and reads it back; the other reads that record and compares it.
**The write program overwrites cylinder 1, head 0: use a scratch volume.**

```sh
python3 examples/shared-volume-test/mkprog.py /srv/test write
python3 examples/shared-volume-test/mkprog.py /srv/test read
```

1. On each CPC, activate an image with the architecture mode **ESA/390**
   that has the volume as device 0B80, for example `0B80 3390 ds8k:DS01/8000`.
2. On the first CPC, **Load** from `/srv/test/write.ins`. On the second,
   **Load** from `/srv/test/read.ins`.
3. Each program ends in a disabled wait, which the image's hardware messages
   show: `disabled wait state 000A0000 0000600D` is success. 0BA4 from the
   read program means the record is not there (it was not written, or the
   two devices are not the same volume); 0BA5 means its data differs.

### Security

The device servers listen only on the storage server's loopback interface.
The tunnel to them is authenticated by the attachment key, and the storage
console checks every request in it. A host may only use the volumes its host
connection may use: every CKD volume for a FICON host, its volume group for
an Open Systems host. A request for any other volume closes the connection,
and the storage console logs an event. Anyone with an attachment key can use
those volumes, so keep the key as you would a password, and replace it
(**New attachment key**, `chhostconnect -newkey`) if it may have been seen.

## Dynamic I/O

*Hercules extension.* The partitions of a running CPC can gain and lose
devices without being reactivated. Hercules attaches or detaches each device
and presents a channel report, so the operating system sees the change, and
the SE posts an SE0085I hardware message that says which device and why.
Each operating system then brings the device online in its own way, for
example `VARY 2004,ONLINE` on z/OS, or `VARY ON 2004` and `ATTACH` on z/VM.

### Storage volumes that come and go

A running partition follows the volumes of its storage systems:

* **A volume is created.** A partition whose I/O configuration already names
  it, through IOCP (a 2107 control unit's CUADD and UNITADD) or a `ds8k:`
  device file, gets the device attached. So an IOCDS can define a whole LCU
  of devices before the volumes exist, as is usual, and each device appears
  when its volume is created.
* **A volume is deleted.** Its device is detached from every partition.
* **A volume is expanded** (`chckdvol -cap`, `chfbvol -cap`, or **Expand**).
  The device is detached and attached again, because Hercules reads a
  device's geometry when it is attached, so the partition sees the new size.
* **The host connection loses the volume**, for example when a volume is
  removed from an Open Systems host's volume group. Its device is detached.

A device whose channel path is configured off is not attached.

### Activating an IOCDS dynamically

The **Input/Output (I/O) Configuration** task has **Options > Activate
Dynamically** (a Hercules extension). It makes the selected IOCDS the active
one while the CPC runs, as HCD's ACTIVATE does on a real system:

1. Build the new IOCDS (it can be the active one, edited and built again).
2. Select it and choose **Activate Dynamically**. The SE shows what would
   change in each running partition (the devices to attach and to detach)
   and asks before it does it.
3. Each running partition gets the new devices attached and the removed
   ones detached. A device whose statement changed (another volume file, for
   example) is detached and attached again. The IOCDS becomes the active
   IOCDS, as after a power-on reset with it.

Some changes cannot be made while the partitions run. Then the activation
is refused, with the reasons, and nothing is changed:

* **OSA, OSA-ICC and CTC devices** that would be added, removed or changed.
  Their channels and connections are set up at activation.
* **DASD shared through the SE's shared I/O controller** (devices of several
  partitions on control units other than storage systems). The controller is
  started at power-on reset.
* **A running partition that the new IOCDS does not define.**
* The CPC was not reset with an IOCDS, so its partitions' I/O comes from
  their image profiles.

Tape drives and unit record devices keep whatever is mounted on them.

![Activate Dynamically](screenshots/109-se-activate-dynamically.png)


### z/VM DEFINE and DELETE

z/VM's `DEFINE CHPID`, `DEFINE CNTLUNIT` and `DEFINE IODEVICE` commands (and
`DELETE`) cannot be used. They change the I/O configuration with dynamic I/O
CHSC commands, which Hercules does not have and whose formats are not
published. Make the change in an IOCDS and activate it dynamically instead.

## Copy services: FlashCopy

FlashCopy makes a point-in-time copy of volumes onto other volumes of the
storage system: `mkflash`, or **Copy Services > FlashCopy > Create
FlashCopy** in the GUI. The hosts using the source volumes keep working
while they are copied, and the copy is of one instant:

1. The attachment tunnels hold the hosts' requests for the source volumes
   for a moment, so that all the sources of one `mkflash` are copied at the
   same instant (a consistency group).
2. Each source's device server adds a Hercules shadow file to it (`sf+`).
   Hercules writes out its cached tracks, and from then on the volume's base
   file does not change: new writes go to the shadow file. The hosts'
   requests are let through again.
3. Each frozen base file is copied onto its target volume, at the target's
   size. The target is detached from its device server meanwhile.
4. Each source's shadow file is merged back into its base file
   (`sf- merge`), while the hosts go on using it.

No file that Hercules is writing is ever copied. The target then holds the
source's data as it was at step 2, whatever the hosts write to the source
afterwards. A CKD target also gets the source's volume label.

```
dscli> mkflash -record -persist -seqnum 42 8000:8002 8001:8003
CMUC00137I mkflash: FlashCopy pair 8000:8002 successfully created.
CMUC00137I mkflash: FlashCopy pair 8001:8003 successfully created.
```

The targets must exist, be of the same type as their sources (3390, 3380 or
FB) and be at least as large. A target cannot be a source or a target of
another relationship, and a source can have up to 12 relationships. A
host that uses a target while it is being copied gets I/O errors for that
moment, as with a real target that is online to a host; vary the targets
offline first.

| Option | Effect |
|---|---|
| (none) | The copy is complete when the command ends, so the relationship ends then, as a real FlashCopy does when its background copy completes. |
| `-persist` | Keep the relationship (listed by `lsflash`) until `rmflash`. |
| `-record` | An incremental relationship (and persistent): `resyncflash` copies the source again, to a new point in time; `reverseflash` copies the target back onto the source, and the pair becomes target:source. |
| `-nocp` | Recorded, and the relationship is kept, as with a real no-background-copy relationship. The copy itself is made in full, as with `-cp`. |
| `-tgtinhibit` | Hosts may not write to the target: a write closes the host's connection to it (and the storage console logs an event). |
| `-seqnum` *n* | A sequence number, shown by `lsflash`. |

`lsflash` lists the relationships, and `rmflash` removes them; the volumes
keep their data. A volume in a relationship cannot be deleted. The GUI's
FlashCopy page lists the persistent relationships, and its actions are
**Resynchronize**, **Reverse** and **Remove relationship**.

`examples/shared-volume-test/mkprog.py` can check a FlashCopy's point in
time: make write and read programs with two texts (`write:one ... "TEXT
ONE"`, `write:two ... "TEXT TWO"`); write one to the source, FlashCopy it,
write two to the source; the target then reads one (600D) and not two
(0BA5).

## Copy services: remote mirror and copy

Metro Mirror and Global Copy keep volumes of this storage system (the
primaries) copied to volumes of another storage console (the secondaries),
for disaster recovery. Use them from the DSCLI or **Copy Services > Remote
Mirror**.

### Setting up

1. **On the secondary storage console**, add a host connection for the
   primary: **Hosts > Add Host > Remote mirror peer**, or `mkhostconnect
   -profile "HERC-SE Remote Mirror" -host DS01 ds01_peer`. Its attachment
   key lets the primary read and write the secondary's volumes, and nothing
   else.
2. **On the primary**, make a path from a source LSS to a target LSS of the
   secondary. On a DS8000 a path names the remote storage image, its WWNN and
   the FC ports. HERC-SE adds the secondary console's address and the
   attachment key, which say how to reach it:

   ```
   dscli> mkpprcpath -remotedev IBM.2107-75DTH0Z -remotewwnn 5005076303FF1C2A -srclss 80 -tgtlss 80
          -remoteurl http://storage2:9970 -remotekey <key> I0100:I0100
   CMUC00149I mkpprcpath: Remote Mirror and Copy path 80:80 successfully established.
   ```

   The primary checks the address, the key, the storage image ID and the
   WWNN (when given) before it saves the path. The key is kept in the
   primary's configuration only: `lspprcpath` does not show it, and the
   event log and the GUI's task details hide it, as they hide passwords.
3. **Make the pairs** (the target volumes must exist on the secondary, be of
   the same type and at least as large):

   ```
   dscli> mkpprc -remotedev IBM.2107-75DTH0Z -type mmir 8000:8000 8001:8001
   ```

### How the copy is made

Establishing a pair (and resuming one) is like a FlashCopy whose target is
on another storage console:

1. The source is frozen for a moment, and its device server adds a shadow
   file to it (`sf+`), which freezes its base file. From then on, every
   write of a host to the source is queued for the secondary. The hosts go on.
2. The frozen base file is sent to the secondary console, which puts it in
   place of the target volume's file.
3. The queued writes are replayed to the target, then each new write is
   sent as it comes. The primary sends them through the secondary's
   attachment tunnel to its LCU device server, as Hercules shared-device
   write requests: the very requests the hosts send. Then the source's
   shadow file is merged back (`sf- merge`).

| Type | `-type` | Writes |
|---|---|---|
| Metro Mirror | `mmir` | Synchronous: a host's write reaches the primary only after the secondary has written it, so the secondary is always the same as the primary. |
| Global Copy | `gcp` | Asynchronous: writes are sent in the background, so the hosts do not wait for the secondary. `lspprc -l` shows the writes not yet sent (OutOfSync). |

While a volume is a target, the secondary's own hosts cannot use it.

### States and commands

| Command | Where | Effect |
|---|---|---|
| `lspprc` | either | The pairs: on the primary *Copy Pending*, *Full Duplex* or *Suspended* (with the reason), on the secondary *Target Full Duplex*. |
| `pausepprc` | primary | Suspends pairs: writes are no longer sent. |
| `resumepprc` | primary | Resumes suspended pairs. The volume is copied again (its writes while suspended are not tracked), then mirrored. |
| `rmpprc` | primary | Ends pairs; both volumes keep their data, and the target becomes usable on the secondary again. |
| `failoverpprc` | secondary | Makes targets usable by the secondary's hosts, when the primary is lost or to test the secondary: `failoverpprc -remotedev <primary> -type mmir 8000:8000` (pairs as target:source). |
| `lspprcpath`, `rmpprcpath` | primary | The paths. |

If the secondary cannot be reached or refuses a write, the pair is
**suspended** (the event log says why) and the primary's hosts carry on
undisturbed. Resume the pair once the secondary is back. When the primary
storage console restarts, its pairs are suspended until they are resumed.

The **Remote Mirror** page lists the paths and the pairs, including the
volumes that are targets of another storage system. It can create paths and
pairs (Metro Mirror or Global Copy, a range of sources onto targets in
order), and suspend, resume and remove pairs. On a secondary it can
**Failover** them.

What is not emulated: failback (`failbackpprc`: after a failover, make new
pairs in the other direction), Global Mirror sessions, consistency groups
across pairs (`-consistgrp`), and copy services between LSSs of one storage
system. Writes made while a pair is suspended are not tracked, so a resume
copies the whole volume.

## Storage system models: ESS 2105 and RAMAC 2

The storage console can also be an older storage system, for the S/390 and
S/370 eras. The model is chosen when the storage system is set up, with
`--model`, and kept: a storage system that has arrays, LCUs or volumes keeps
its model.

```sh
./storage.sh --model ess2105 --port 9970 --config ~/.hmcse/ess.json --data ~/.hmcse/ess
./storage.sh --model ramac2  --port 9970 --config ~/.hmcse/ramac.json --data ~/.hmcse/ramac
```

| | DS8884 (`ds8884`, default) | ESS 2105-F20 (`ess2105`) | RAMAC 2 Array (`ramac2`) |
|---|---|---|---|
| Storage image | `IBM.2107-75xxxxx` | `IBM.2105-FCxxxxx` | `IBM.9394-02xxxxx` |
| Console | Storage Management GUI | ESS Specialist | Operator console (3270 style) |
| Command line | DSCLI | DSCLI, and the ESS Copy Services CLI (`esscli/rs*.sh`) | DSCLI |
| LCUs | 00-FE: 3990-3, 3990-TPF, 3990-6, BS2000 | 00-0F: 3990-3, 3990-3 TPF, 3990-6 | 00-0F: 3990-3, 3990-6 |
| IOCP control unit | `UNIT=2107` | `UNIT=2105` | `UNIT=3990` (CKD), `UNIT=6310` (9336) |
| Hercules `cu=` | 2107 | 2105 | the LCU's type: 3990-3 or 3990-6 |
| CKD volumes | 3390, 3390-A up to 65520 cylinders; 3380 (2226, 3339) | 3390 up to 10017 cylinders (3390-9); 3380-track (2226, 3339) | 3390-1/2/3 (up to 3339 cylinders); 3380-J, -E, -K (885, 1770, 2655) |
| FB volumes | FB 512, up to 16 TiB (9336 to Hercules) | FB 512 (9336 to Hercules) | 9336-10 (920,115 blocks) and 9336-20 (1,672,881 blocks) |
| RAID | 5, 6, 10 | 5 | 5 |
| Copy services | FlashCopy, Metro Mirror, Global Copy | FlashCopy, PPRC, PPRC Extended Distance | none |
| Host profiles | FICON, open systems, remote mirror peer | S/390 ESCON, FICON, open systems, remote mirror peer | S/370 channel (sees CKD and 9336 volumes) |

The DS8000 Storage Management GUI is still there for every model, at
`http://host:9970/?gui=ds`, and the DSCLI works with every model, with that
model's rules.

### The ESS Specialist (ess2105)

The ESS console is in the manner of the ESS Specialist of the 2105 E and F
models: a navigation frame (Introduction, Status, Problem Notification,
Communications, Storage Allocation, Users, Licensed Internal Code, Copy
Services) beside the panels. Each change is made with DSCLI commands, which
the window that reports the change shows.

| | |
|---|---|
| ![ESS Specialist Welcome](screenshots/110-ess-welcome.png) | ![S/390 Storage](screenshots/111-ess-s390.png) |

* **Storage Allocation** draws the host systems, the host adapter ports and
  the disk groups of the two clusters; its buttons open **S/390 Storage** and
  **Open System Storage**.
* **S/390 Storage** lists the 16 LCUs (location, emulation, SSID, device IDs,
  disk groups, free cylinders) and the devices of the LCU selected.
  *Configure LCU* sets the emulation mode and SSID (`mklcu`, `chlcu`).
  *Configure CKD Disk Groups* makes an array site a RAID-5 array for that
  LCU: an array, a rank and the extent pool `LCU nn`. *Add CKD Volumes* takes
  the volume types and counts of the Add Volumes panel (3390-1, -2, -3, -9, a
  custom size, or 3380-track volumes) and makes them in the LCU's next free
  unit addresses. *Modify PAV Assignments* gives base volumes alias addresses
  from FF downward.
* **Open System Storage** lists the host systems (S/390 ESCON and FICON hosts
  as well as open hosts); *Modify Host Systems* adds and removes them,
  *Attachment Key* shows what a Support Element needs, *Configure Host Adapter
  Ports* sets the port protocols, *Configure Fixed Block Disk Groups* and *Add
  Volumes* make FB volumes (LSS 10 and 11) and assign them to an open host.
* **Users** has the ESS access levels: View, Operation (copy services),
  Configuration and Administration.
* **Copy Services** has the ESS Copy Services panels. *Volumes*: choose a
  source LSS and volume and a target storage server, LSS and volume (a
  remote one is any storage system a path leads to), then *Select Task Type*:
  establish or withdraw a FlashCopy pair, establish a synchronous PPRC or a
  PPRC Extended Distance pair, suspend, re-establish or terminate a PPRC
  pair. *Do It* runs it; *Save* keeps it as a named task. *Paths* establishes
  PPRC paths to another storage console (its address, image, target LSS and
  the attachment key of its "HERC-SE Remote Mirror" host). *Tasks* runs,
  groups and removes saved tasks. *Logical Subsystems* and *Configuration*
  show the LSSs, pairs and servers.

![Copy Services tasks](screenshots/113-ess-copy-tasks.png)

In IOCP mode an ESS LCU is `CNTLUNIT ... UNIT=2105,CUADD=nn`, and its devices
`IODEVICE ... UNIT=3390,UNITADD=uu` are volumes `nnuu`, over the CHPIDs given
in the SE's Storage Systems task, as for the DS8884.

### The ESS Copy Services CLI

`esscli/` holds the commands of the ESS Copy Services command-line
interface. They sign on to the storage console as one of its users and run
the tasks saved in the Copy Services panels:

```sh
esscli/rsTestConnection.sh -v -s ess01:9970
esscli/rsExecuteTask.sh -v -u admin -p secret -s ess01:9970 flash_db2 pprc_db2
esscli/rsQueryComplete.sh -v -a ~/ess.sec -m 1 -t 100 -s ess01:9970 pprc_db2
esscli/rsQuery.sh -v -a ~/ess.sec -q 0000F2A1 -s ess01:9970
esscli/rsList2105s.sh -s ess01:9970 -u admin -p secret
esscli/rsPrimeServer.sh -a ~/ess.sec -s ess01:9970 -b ess02:9970
```

| Flag | Meaning |
|---|---|
| `-s`, `-b` | The primary and backup Copy Services server (a host name or host:port; port 9970 when none is given). The backup is tried when the primary cannot be reached. |
| `-u`, `-p`, `-a` | A user and password of the storage console, or a file holding `user password`. |
| `-v` | Show every response of the server; otherwise only the results. |
| `-q`, `-f` (rsQuery) | One volume, or a file of volumes (one or two per line). A volume is its serial (volume ID and the last four characters of the storage serial, as rsList2105s shows) or the volume ID. |
| `-m`, `-t` (rsQueryComplete) | Minutes between samples (default 1) and the percentage of the task's PPRC pairs in full duplex to wait for (default 100). |

The return codes are those of the ESS CLI: 0 successful; 1 and 2 no user or
password (or a wrong one); 3 no server; 4 no task; 10-27 errors in the
command line or files (25: a volume was not found); 40-45 the server cannot
be reached; 50 the heartbeat failed; 80 the command failed (a task that is
not saved, or one whose commands failed).

### The RAMAC 2 operator console (ramac2)

The RAMAC console is a 3270-style display of 24 rows and 80 columns, in the
style of the operator panels of the period (the RAMAC's own manual, *Using
the IBM RAMAC Array Subsystem*, GC26-7005, was not available, so the panels
are not a copy of the subsystem's). Type in the fields and press Enter; F1
is help, F3 ends a panel (on the menu, logs off), F7 and F8 scroll, F12
cancels. On any command line, `=n` jumps to option *n* of the menu.

| | |
|---|---|
| ![RAMAC menu](screenshots/114-ramac-menu.png) | ![CKD devices](screenshots/115-ramac-ckd.png) |

| Option | Panel | What it does |
|---|---|---|
| 1 | Subsystem status | The drawers, LCUs, devices, channel attachments and active paths. |
| 2 | Array drawer configuration | Each drawer (array site) becomes a RAID-5 array for an LCU's CKD devices (type the LCU number) or for FBA group 0 or 1 (`F0`, `F1`); `--` releases an unused drawer. |
| 3 | Storage control (LCU) definition | LCUs 00-0F, as 3990-3 or 3990-6 storage controls, with their SSIDs. |
| 4 | CKD device definition | `ADD ua type [COUNT n] [VOLSER xx]` with type 3390-1, -2, -3, 3380-J, -E, -K; `DEL ua [ua2]`. |
| 5 | FBA device definition | 9336 devices for a 6310 control unit: `ADD lluu 9336-10|9336-20 [COUNT n]` in LSS 10-1F (even LSSs in FBA group 0, odd in group 1); `DEL lluu`. |
| 6 | Channel attachments | One for each CPC: `ADD name`, `DEL id`, and `KEY id` shows the attachment key its Support Element needs. |
| 7 | Operator user IDs | `ADD userid VIEW|OPER|CONFIG|ADMIN` with the password field, `DEL userid`, `PW userid`. |
| 8 | Event log | The subsystem's events. |

![Array drawers](screenshots/116-ramac-arrays.png)

A RAMAC's devices reach S/370 and S/390 partitions through the SE's Storage
Systems task like any storage system's. In IOCP mode an LCU is a 3990 storage
control and the FBA devices sit on a 6310:

```
CNTLUNIT CUNUMBR=0300,PATH=((CSS(0),20)),UNIT=3990,CUADD=00,UNITADD=((00,16))
IODEVICE ADDRESS=(300,16),CUNUMBR=0300,UNIT=3390,UNITADD=00
CNTLUNIT CUNUMBR=0310,PATH=((CSS(0),20)),UNIT=6310,CUADD=10,UNITADD=((00,8))
IODEVICE ADDRESS=(310,8),CUNUMBR=0310,UNIT=9336,UNITADD=00
```

Device 0300 is volume 0000 and device 0310 is the 9336 volume 1000. A 3990 or
6310 control unit is the RAMAC's only when its CHPIDs are those of a RAMAC
storage system in the Storage Systems task (or no CHPIDs are listed there);
the SE learns that from the console and remembers it. Other 3990 and 6310
devices are ordinary DASD from the device map, as before. In an image profile,
`0300 3390 ds8k:RAMAC1/0000` and `0310 9336 ds8k:RAMAC1/1000` name the same
volumes.

## The DSCLI

The storage console has a DS command-line interface whose commands, parameters,
reports and messages follow the *IBM DS8000 Series Command-Line Interface
User's Guide*. It can be used from the DS GUI's embedded DSCLI or from the
`dscli` program.

### Output

List commands (`ls...`) print a table: a header row underlined with `=`, then
one row per object. `-s` prints only the IDs, and `-l` adds columns. Show
commands (`show...`) print one object's properties. Commands that make,
change or remove objects print a message for each object:

```
dscli> mkckdvol -extpool P0 -cap 3339 -name sys_#h 8000-8003
Date/Time: December 8, 2026 12:59:45 AM UTC IBM DSCLI Version: 7.8.50.0 DS: IBM.2107-75RFG84
CMUC00021I mkckdvol: CKD volume 8000 successfully created.
CMUC00021I mkckdvol: CKD volume 8001 successfully created.
CMUC00021I mkckdvol: CKD volume 8002 successfully created.
CMUC00021I mkckdvol: CKD volume 8003 successfully created.
dscli> lsckdvol
Date/Time: December 8, 2026 12:59:45 AM UTC IBM DSCLI Version: 7.8.50.0 DS: IBM.2107-75RFG84
Name     ID   accstate datastate configstate deviceMTM voltype   orgbvols extpool cap (cyl)
===========================================================================================
sys_8000 8000 Online   Normal    Normal      3390-3    CKD Base  -        P0      3339
sys_8001 8001 Online   Normal    Normal      3390-3    CKD Base  -        P0      3339
sys_8002 8002 Online   Normal    Normal      3390-3    CKD Base  -        P0      3339
sys_8003 8003 Online   Normal    Normal      3390-3    CKD Base  -        P0      3339
```

The output can be changed for one command with its parameters, or for the
rest of the session with `setoutput`:

| Parameter | Effect |
|---|---|
| `-fmt default` | Columns, as above. |
| `-fmt delim -delim c` | Values separated by the character *c* (default a comma). |
| `-fmt stanza` | One property per line, a blank line between objects. |
| `-fmt xml` | `<IRETURNVALUE>` with an `<INSTANCE>` per object. |
| `-hdr on\|off` | The header row and its underline. |
| `-bnr on\|off` | The `Date/Time` banner line. |

`setenv -banner -header -format` sets the same for the session.

### The dscli program

`dscli`, in the repository's top directory, is the DS command-line interface
for a storage console reached over the network. It needs only Python 3, so
it can be copied, with the `hmcse/storage/dscli_client.py` it runs, to any
machine. It works in the three modes of IBM's DSCLI:

```sh
./dscli -hmc1 storage1 -user admin                         # interactive: a dscli> prompt
./dscli -hmc1 storage1 -user admin -passwd Secret123 lsckdvol -l   # one command
./dscli -cfg ~/ds01.profile -script setup.cli              # a script of commands
```

| Option | What it is |
|---|---|
| `-hmc1` *host*[`:`*port*] | The storage console (port 9970 unless given). |
| `-user` *name* | The user ID. |
| `-passwd` *password* | The password. Without it (and `-pwfile`), dscli asks for it. |
| `-pwfile` *file* | A file whose first line is the password. It must be readable by its owner only (`chmod 600`), or dscli refuses it. |
| `-cfg` *profile* | The profile to use (default: `$DSCLI_PROFILE`, else `~/dscli/profile/dscli.profile`). |
| `-script` *file* | Run the commands in the file, one per line (`#` starts a comment). The script stops at the first command that fails, and dscli ends with that command's return code. |
| `-fmt`, `-delim`, `-hdr`, `-bnr` | The output format of every command (as `setoutput`). |

In interactive mode, `exit` or `quit` ends the session. In every mode, a user
whose password has expired (such as `admin` at the first logon, or a new user)
is asked for a new one. This only works on a terminal; a single command or a
script is refused with return code 5. A removal asks `[y/n]` on the terminal,
and in a script or a pipe it reads the answer from standard input. `-quiet`
skips the question.

The profile has one `name: value` per line:

```
# ~/ds01.profile
hmc1:     storage1:9970
username: admin
pwfile:   /home/me/.ds01.pw
devid:    IBM.2107-75RFG84
format:   delim
delim:    |
banner:   off
header:   on
echo:     on          # print each script command before its output
```

If dscli cannot reach the storage console, it ends with return code 3.

### Confirmation and return codes

`rm...` commands ask `Are you sure you want to delete ...? [y/n]:`. So does
expanding a volume with `chckdvol -cap` or `chfbvol -cap`. `-quiet` skips the
question.

Errors are `CMUN` messages. The return code of a command (the exit status of
`dscli` running one command or a script) is DSCLI's:

| Code | Meaning |
|---|---|
| 0 | Success |
| 2 | Syntax error: an unknown command or parameter, or a parameter missing |
| 3 | Connection error: `dscli` could not reach the storage console |
| 5 | Authentication error: not logged on, or the user's groups may not run the command |
| 6 | Application error: the storage system refused the request (the CMUN message says why) |

### User groups

A user belongs to one or more groups, which decide what the user may do. The
DS GUI calls them roles.

| Group | DS GUI role | May |
|---|---|---|
| admin | Administrator | Everything, including users and the storage image's name |
| op_storage | Physical operator | Arrays, ranks, extent pools, I/O ports, and everything a logical operator may |
| op_volume | Logical operator | LCUs, volumes, volume groups, host connections |
| op_copy_services | Copy services operator | Look at the configuration |
| service | Service | Look at the configuration |
| monitor | Monitor | Look at the configuration and the users |
| secadmin | Security administrator | Users, and look at the configuration |
| no_access | No access | Nothing |

### Commands

| Area | Commands |
|---|---|
| Storage image | `lssi`, `showsi`, `chsi`, `lsserver`, `lsframe`, `lskey`, `ver` |
| Array sites, arrays, ranks | `lsarraysite`, `mkarray`, `rmarray`, `lsarray`, `mkrank`, `chrank`, `rmrank`, `lsrank`, `showrank` |
| Extent pools | `mkextpool`, `chextpool`, `rmextpool`, `lsextpool`, `showextpool` |
| LCUs, LSSs, address groups | `mklcu`, `chlcu`, `rmlcu`, `lslcu`, `showlcu`, `lslss`, `showlss`, `lsaddressgrp` |
| CKD volumes | `mkckdvol`, `mkaliasvol`, `chckdvol`, `rmckdvol`, `lsckdvol`, `showckdvol` |
| FB volumes | `mkfbvol`, `chfbvol`, `rmfbvol`, `lsfbvol`, `showfbvol` |
| Volume groups | `mkvolgrp`, `chvolgrp`, `rmvolgrp`, `lsvolgrp`, `showvolgrp` |
| Hosts and ports | `mkhostconnect`, `chhostconnect`, `rmhostconnect`, `lshostconnect`, `showhostconnect`, `lsportprof`, `lshosttype`, `lsioport`, `showioport`, `setioport` |
| FlashCopy | `mkflash`, `lsflash`, `rmflash`, `resyncflash`, `reverseflash` |
| Remote mirror and copy | `mkpprcpath`, `lspprcpath`, `rmpprcpath`, `mkpprc`, `lspprc`, `pausepprc`, `resumepprc`, `rmpprc`, `failoverpprc` |
| Users | `mkuser`, `chuser`, `rmuser`, `lsuser`, `showuser`, `whoami`, `lsgroup` |
| Session | `setoutput`, `setenv`, `echo`, `help` |

`help` lists the commands, and `help` *command* shows its syntax.

What HERC-SE adds to the IBM commands:

* `mkextpool -path`: the pool's directory.
* `mkckdvol -volser`: create the volume with a VOL1 label.
* `mkhostconnect -profile "IBM System z - FICON"`: a CPC's FICON attachment.
  It needs no WWPN and always uses volume group V10.
* `chhostconnect -newkey`: give a host connection a new attachment key.
* `mkhostconnect -profile "HERC-SE Remote Mirror"`: a peer storage console
  that mirrors volumes to this one.
* `mkpprcpath -remoteurl -remotekey`: how to reach the secondary storage
  console of a remote mirror and copy path.

### Example: a CKD configuration from scratch

```
mkarray -raidtype 5 -arsite S1
mkarray -raidtype 5 -arsite S2
mkextpool -rankgrp 0 -stgtype ckd ckd_pool0
mkextpool -rankgrp 1 -stgtype ckd ckd_pool1
mkrank -array A0 -stgtype ckd -extpool P0
mkrank -array A1 -stgtype ckd -extpool P1
mklcu -qty 2 -id 80 -ss 8080 -lcutype 3990-6
mkckdvol -extpool P0 -cap 10017 -name sys_#h -volser SYS 8000-800F
mkckdvol -extpool P1 -cap 3339 -name work_#h 8100-811F
mkaliasvol -base 8000-800F -order decrement -qty 2 80FF
mkhostconnect -profile "IBM System z - FICON" -host CPC1 cpc1
```

LCU 80's volumes are in pool P0 (even), LCU 81's in P1 (odd). Each base volume
of LCU 80 gets two aliases, numbered down from 80FF.
