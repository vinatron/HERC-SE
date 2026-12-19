# Tape library: progress marker

Kept up to date at each checkpoint, so work can be validated and resumed
from here. Branch: `dev`. The user chose this as the next step after the
storage system (docs/storage-progress.md, steps 1-16), on 2026-12-10.

## Where to pick up

**T1-T11 done; released**: PR #7 (dev to main) was merged on 2026-12-18.
The recommended additions R1-R15 in `docs/todo.md` are done too (released
with PRs #9, #10 and #11, 2026-12-18 and 2026-12-19). Nothing is pending
here; what the tests do not cover yet is listed in `tests/README.md`.
Done during the pause, at the user's request: Console Default User Settings,
I/O Menus page (the subsystem menus and the original distributed menus can
each be hidden; `val_iomenus.py` in the scratchpad).

**T1-T4 done.** The user asked (2026-12-10) for the real TS7700 consoles too:
the faithful MI, the host LI REQ console, the TSSC service console and the
physical tape library (T6-T9 below). (Then T5 came next; done since:) mounts from the operating system's side: Mount
Media listing library volumes, and mount message automation (IEF233A,
IEC501A, ...) on the integrated console.

* T6 validated by `val_tape_t6.py` + `val_tape_t6.js`: `LI REQ,lib,...` /
  `LIBRARY REQUEST,lib,...` on a partition's console (by distributed library
  ID, composite library ID, or the SE's name TL01; z/OS library names are 1-8
  characters) is answered in the partition's Operating System Messages as a
  multiline CBR1280I (STATUS,GRID; LVOL,volser; DRIVES; CACHE; an unknown
  library; an unsupported keyword); the SE's Tape Libraries > Library
  Request...; more than 4 keywords refused; the MI's Service > Library
  Request page (Chromium, no script errors); the library logs each request.
  Keywords: STATUS[,GRID], LVOL, CACHE, SETTING, DRIVES, CATS, PDRIVE and
  RECALLQ (no back-end tape until T9), HELP; the wording of the answers is
  HERC-SE's own. The SE ignores the lines it writes itself (an answer that
  quoted a command had been read as a new request).
* T5 validated by `val_tape_t5.py` + `val_tape_t5.js` (a library and an SE;
  `msg *` puts mount requests on the partition's console): `IEF233A M
  0580,PRIVAT` gets a scratch volume (SE0090I) that the program writes
  (600D) and that moves to the private category; a second request for a
  drive that has a volume is ignored; after the unload `IEC501A M 0581,volser`
  mounts it on the other drive and the program reads it (600D); an unknown
  volume gives SE0091W with the library's reason; with Automatic Mounts off
  a request is ignored; Mount Media lists a library drive's volumes (a
  scratch volume per scratch category, and the volumes not in use) and
  mounts one (Chromium, no script errors).
* T4 validated by `val_tape_se.py` (a library and two SEs: CPC 1 in profile
  mode `0580 3490 tl:TL01/VTD000`, CPC 2 in IOCP mode with `CNTLUNIT
  UNIT=3490,CUADD=1` on CHPID 50 so 0590 = VTD010; guest programs from
  `examples/tape-library-test/mktapeprog.py`): scratch mount on CPC 1, the
  program writes the volume (600D); CPC 2 refused while CPC 1 holds it;
  Mount Media's Unload gives it back (uploaded: written); CPC 2 mounts it on
  VTD010 and reads it (600D); an Unmount at the library unloads CPC 2's
  drive; a Stand-alone Mount at the library onto a drive whose last unload
  left an interrupt the guest never took is refused with the reason (the
  volume goes back); after a System Reset it is loaded and CPC 1 reads it
  (600D); deactivation gives back what a partition held. And
  `val_tape_sewin.py` (Chromium): the SE's Tape Libraries window, Mount
  Volume (scratch) and Unload.
* Learned: the SE must not poll Hercules with queries while a partition
  runs (a query takes the partition's other messages, such as the disabled
  wait, while it waits); the SE follows drives from Hercules' messages
  (HHC00224I opened, HHC00201I closed) through a new line hook on the
  image. Hercules refuses devinit while an interrupt is pending
  (HHC02231E), so a mount onto a drive whose unload interrupt was not taken
  is refused and the volume given back.

* T2 validated by `val_tape_api.py` (scratchpad): logon with setup key;
  insert ranges and refusals; categories; constructs; hosts and keys; mount,
  download by the holder only, written volume given back, demount, the other
  host reads the same bytes; scratch mount (oldest volume of 0002, newly
  labelled, moved to 000F); delete refused while mounted; release of a
  host; library console mount and forced demount; roles.
* T3 validated by `val_tape_gui.py` + `val_tape_gui.js` (Chromium): first
  logon (new password, setup key); Host Attachments (add, attachment key);
  Storage Groups; Categories (add 0012 scratch, F000 refused); Virtual
  Volumes (insert ranges, existing refused, Modify Category, filter, delete
  of a private volume refused, details); Virtual Tape Drives (Stand-alone
  Mount specific and scratch, second mount of a volume refused, Assign Host
  Device Numbers to a shift-selected range VTD000-VTD00F -> 0580-058F,
  Unmount); Users (add an Operator); Events; Performance; Cluster Settings
  (login message shown on the logon page); Modify Cluster Identification;
  an Operator may not add a category. No script errors. Drives are named
  VTD000-VTD0FF as in the TS7700 MI.

## What it is

A **virtual tape library console**, a fourth console beside the SE, the HMC
and the storage console, modelled on an IBM TS7700 (TS7760, the DS8884's
contemporary): it holds the tape volumes of any number of CPCs, which reach
them through their Support Elements, as they reach the storage console's
DASD.

### Why it works with a cache, not a shared device

Hercules shares only DASD over its network protocol (shared.c); a tape drive
is a file opened by one Hercules process, and two processes that write one
tape file damage it (hmcse/tapelock.py already keeps one partition per tape
file on one CPC). So the library works as a real TS7700 does with its tape
volume cache: a **mount** gives the volume to one CPC's SE, which keeps a copy
in its own cache and mounts it on the drive (Hercules `devinit`); the
**demount** (Mount Media's Unload, the operating system rewinding and
unloading, or deactivation: Hercules clears the drive's file name) sends the
volume back if it was written, and frees it. A volume is mounted on one drive
of one CPC at a time; the library refuses a second mount.

### From the references (TS7700 R5.4/6.0 Guide SG24-8464, R4.2 SG24-8366, 3494 Practical Guide SG24-4632)

* Virtual drives are 3490E: 16 virtual control units of 16 drives each,
  `CNTLUNIT UNIT=3490,CUADD=0..F,UNITADD=((00,16))` and `IODEVICE UNIT=3490`
  (Appendix H). Up to 496 drives in the newest releases; 256 here.
* Virtual volumes: a VOLSER (six characters), a media type (here ECCST, 3490E),
  a category: 0x0001-0xEFFF user (scratch and private; z/OS defaults 0002
  scratch, 000F private), 0xFF00 insert (new volumes inserted at the MI),
  0xFF20 damaged. Volumes are inserted as ranges at the MI.
* Constructs: Storage Groups, Management Classes, Storage Classes, Data
  Classes (names assigned by the host at mount; kept as labels here).
* MI icons: Systems (Grid / Cluster Summary), Monitor (Events, Performance,
  Tasks), Virtual (Cache Partitions, Virtual Tape Drives, Virtual Volumes,
  Categories), Physical (not emulated: no back-end tape), Constructs, Access
  (Roles and Permissions, Security), Settings (Cluster Settings, Library Port
  Access Groups, Notifications), Service.
* Host side: z/OS reaches the library with library commands (Perform Library
  Function), which Hercules does not emulate. So mounts come from: the
  operating system's mount messages on the integrated console (IEF233A,
  IEC501A, IEF233D for z/OS; the SE's automatic operator already reads them),
  the SE's Mount Media task listing library volumes, or a mount at the
  library's console. Scratch mounts take a volume of the scratch category.

## Steps

| # | Step | State |
|---|---|---|
| T1 | Research and design (this file) | done |
| T2 | done, validated: Tape library console: server (`tape.sh`, port 9980), data model (library ID, cache directory, virtual volumes as AWS/HET files, categories, constructs, 256 virtual drives in 16 CUs, users and roles from common), mount/demount API with ownership, events (`hmcse/tape/`, `tape.sh`) | done |
| T3 | done, validated: Management Interface GUI (`web/tape/`): Systems, Monitor, Virtual (drives, volumes with insert/eject/modify category/delete, categories), Constructs, Access, Settings | done |
| T4 | done, validated: SE attachment: Tape Libraries task (address, attachment key, CHPIDs); IOCP `CNTLUNIT UNIT=3490,CUADD=n` on the library's CHPIDs -> virtual drives; profile lines `devnum 3490 tl:NAME/DRIVE`; mount (download to the SE's cache, devinit), demount detection and return (upload when written), release on deactivation; ownership kept by the library | done |
| T5 | done, validated: Mounts: Mount Media lists library volumes (specific and scratch); mount message automation (IEF233A/IEC501A/IEF233D, VM and VSE equivalents) on the integrated console; mounts from the library console | done |
| T6 | done, validated: Host console (asked by the user 2026-12-10): the TS7700's host console request function, z/OS `LIBRARY REQUEST` (LI REQ,library,keyword[,keyword]) commands answered with the library's text responses (STATUS, LVOL, CACHE, ...), and the library's CBR messages, from a partition's console | done |
| T7 | done, validated: Faithful Management Interface (asked by the user): rework `web/tape/` after the real TS7700 MI screens in the Redbook figures: banner breadcrumb (composite > cluster > page), event bell, bottom bar with Physical Cache / Copy Queue / Health gauges and the LI REQ Command panel; tables with Last Refresh, sortable columns, Customize Columns (kept in the browser) and Total/Filtered/Selected; Virtual Tape Drives columns as the MI (time on drive, cache mount cluster, mount type, previously mounted volume, Properties); Grid Summary; Cluster Summary with an original frame drawing whose parts show details, Actions (identification, Cluster State Service Prep/Online: Service Prep refuses mounts with TL0801E, CSV download). Test: `val_tape_t7.py`/`.js` in the scratchpad | done |
| T8 | done, validated: TSSC service console (asked by the user): `/tssc` (`web/tape/tssc.*`, `hmcse/tape/service.py`), its own look and logon; role Service Representative (Administrator also has the service permission; others are refused). Attached Systems (heartbeat, Service Prep / Online), Service Events (opened by error events, reference code TSnnnn from the TLnnnnE message, and by failed health checks; close, reopen, call home, notes), Health Check (cache directory and free space, utilization, volume files, orphan files, drive mounts, Hercules utilities, cluster state), Data Collection (.tar.gz download without passwords or attachment keys), Call Home settings and test, Remote Support allow/deny with log, Code Levels, Console Log. No outbound connection is made: call home and remote support are recorded only. The MI's Service menu opens it. Test: `val_tape_t8.py`/`.js` in the scratchpad | done |
| T9 | done, validated: Physical tape library (asked by the user): `hmcse/tape/physical.py`, GUI `/library` (`web/tape/library.*`: System with an original drawing of the frames, slots, drives and I/O station; Cartridges with eject and reclaim; Drives online/offline; I/O Station insert, close door (inventory), remove; Settings; Events). TS7700T back end, off until turned on: storage class tape partition (CP0 cache only, CP1-CP7 to tape), premigration (delay setting), migration when the tape partition in cache is over its size or by MI Virtual Volumes > Remove from Cache, recall on mount (MI, SE and automatic mounts), invalidation of the tape copy on rewrite, scratch mount or delete, reclamation (threshold or manual), cartridges as directories `<data>/physical/<VOLSER>`; errors TL10xxE open TSSC service events (no scratch cartridges, no drive online, cartridge missing); LI REQ PDRIVE, RECALLQ, PVOL and the back end in STATUS, LVOL, CACHE; MI: Physical Volume column, premigration queue gauge, Cluster Summary back-end line, Systems > Physical Library. Tests: `val_tape_t9api.py`, `val_tape_t9.py`/`.js`; regressions T5 (guest 600D), T7, T8, API pass | done |
| T10 | done, validated: End-to-end test `examples/tape-library-test/e2e.py` (self-contained: makes its guest programs with `mktapeprog.py`, starts the library and two SEs, exit 0 when all 16 checks pass): IEF233A scratch mount answered on CPC 1, guest writes (600D), unload gives the volume back, premigration to a cartridge, Remove from Cache, IEC501A on CPC 2 recalls it, guest reads (600D), CPC 1's mount refused (TL0505E), LI REQ LVOL and RECALLQ from CPC 2's console, deactivation releases, the volume stays premigrated, TSSC health check passes | done |
| T11 | done, validated: HMC (Tape Libraries, Mount Media's library volumes, mounts, LI REQ, Automatic Mounts forwarded with the SE's task checks; `val_tape_t11hmc.py`); container on `docker` 77bd21e (tape role, compose service, autosetup: L00000-L00019, physical library with JE0001-JE0008, a host and TL01 per CPC, LINUX01 drives 0580-0581 = VTDn00-n01; README.md, GNS3.md; built and run as compose project herc-tape: setup ran clean twice, mounts on both CPCs, TSSC health ok); guide chapter `docs/guide/tape.md` in the PDF, README section, CHANGES, screenshots 118-126 (`docs/guide/capture.js`, from the Docker lab); TL0510E split (TL0512E: volume file missing). PR: ask the user first | done (released with PR #7) |

## Design decisions

* A separate console (as the storage console), its own users and attachment
  keys per host (CPC), port 9980.
* Volumes are files in the library's cache directory; the SE's copy is a
  cache entry in `<se data>/tapecache`, never shared between processes.
* Nothing changes for tapes in an SE's own media library (Mount Media,
  serially shared tape on one CPC).
