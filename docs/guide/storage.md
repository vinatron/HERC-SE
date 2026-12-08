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
  3. Logging on (done); the setup wizard
  4. The System page
  5. Pools (arrays by pool, Create Pool Pair, directories)
  6. Volumes (CKD, FB, aliases, expand, delete)
  7. Hosts and volume groups (attachment key)
  8. Access (users and roles)
  9. Settings, Monitoring (events, performance)
 10. The DSCLI: embedded (GUI); the dscli program, scripts, profile (done)
 11. Attaching a CPC: Storage Systems task; IOCP (2107, CUADD); profiles
 12. Dynamic I/O
 13. Messages and limits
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
use.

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

The first time it starts, the storage system is as delivered: array sites
S1-S8, sixteen host ports (I0000-I0033 FICON, I0100-I0133 SCSI-FCP), no arrays,
pools or volumes, and the user ID `admin`. It is given a serial number of its
own (`75xxxxx`), so its storage image ID is `IBM.2107-75xxxxx`.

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
| Users | `mkuser`, `chuser`, `rmuser`, `lsuser`, `showuser`, `whoami`, `lsgroup` |
| Session | `setoutput`, `setenv`, `echo`, `help` |

`help` lists the commands, and `help` *command* shows its syntax.

What HERC-SE adds to the IBM commands:

* `mkextpool -path`: the pool's directory.
* `mkckdvol -volser`: create the volume with a VOL1 label.
* `mkhostconnect -profile "IBM System z - FICON"`: a CPC's FICON attachment.
  It needs no WWPN and always uses volume group V10.
* `chhostconnect -newkey`: give a host connection a new attachment key.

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
