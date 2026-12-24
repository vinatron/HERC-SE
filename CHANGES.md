# What's new in HERC-SE

The Support Element and the Hardware Management Console show the section for
their own version under Console Actions → What's New.

## 1.2.0

### Console actions
- Users and Tasks: the users logged on to the console, since when, from where, and the task windows each has open; log off a session.
- Create Welcome Text: a message and a classification label on the logon window (Access Administrator).
- Console Messenger: chat with another user logged on to the same console, or broadcast to everyone logged on.
- View Console Information: the console's code level, host and versions; on the SE its CPC and Hercules build, on the HMC the Support Elements it manages.
- Network Diagnostic Information: ping another host, and the console's interfaces, addresses, routes, ARP cache and TCP connections.
- Password Profiles: password rules (length, characters, history, expiry) assigned to user IDs; the default user IDs are exempt.
- View Security Logs: logons, failed logons, user and password changes and refused requests, with the address each came from.
- Tip of the Day at logon, and this What's New window.
- Console Default User Settings, I/O Menus page: show or hide the central storage subsystems' menus (Storage Systems, Tape Libraries) and the original, distributed ones (Media Library, Shared I/O, Shared DASD Server), with Distributed / Central subsystems / Both presets.
- Backup Critical Console Data (HMC) and Configure 3270 Emulators (HMC).

### CPCs and images
- `examples/ctc-test/mkctcprog.py`: a test program pair for a CTC connection between partitions (one sends a block, the other receives it).
- Ferrite CPCs (HMC): Add Object Definition takes the Support Element of a Ferrite CPC, an S/370 emulator; CPC tasks, Load, messages, display, the integrated consoles, media and mounts, activation profiles, profile data, backups and the I/O configuration analyzer work as for the other CPCs; tasks such a CPC does not have are dimmed, and the Shared DASD Server and CTC Connections leave its CPC out.
- Ferrite CPCs (HMC): Input/Output (I/O) Configuration (the IOCDS slots: source files, Check, Build Data Set, Copy Configuration, Erase Data Set, write protection, the views), Stop on CP Address Match (an address compare of the SE, for an instruction or a storage reference), altering storage, Dumps, and Customize Scheduled Operations and Automatic Activation, which the HMC keeps and runs for the CPC.
- HMC: a CP Toolbox task list (Start, Stop, Alter/Display, Store Status, PSW Restart, Interrupt, Stop on CP Address Match, Dumps), and Input/Output (I/O) Configuration in the Configuration list.
- Alter/Display alters storage: bytes at a real or virtual address.
- Reset profiles, Power-on Reset, and Activate / Deactivate of a whole CPC.
- Processor types in the image profile: CPs, zAAPs, zIIPs, IFLs and ICFs, by partition mode.
- Automatic Activation and Customize Scheduled Operations.
- Export/Import Profile Data, and Backup / Restore Critical Data.
- Logical partition time offset (Clock type assignment and Time Offset page).
- Licensed mode (image profile, Hercules extension): PGMPRDOS LICENSED per partition, to run z/OS, z/VM, z/VSE or z/TPF.
- Load: store status and a time-out value; Load from Removable Media or Server.
- Change Removable Media: swap the software in an active image's virtual DVD drive (sclproot), for example to the z/VM RSU media when the installation asks for it, without loading again.
- Logical Processor Add, and Stop on CP Address Match in the CP Toolbox.
- Change Object Definition (HMC): a defined CPC's SE address, API token or name.
- Storage Information and Global OSA Status on the SE.

### DS8884 storage system (Hercules extension)
- A storage console (`storage.sh`, port 9970) modelled on an IBM DS8884: DASD for any number of CPCs. Array sites, RAID arrays and ranks give the extent pools their capacity; each extent pool is a directory on the storage server (or one you name), and each LCU (and FB LSS) has its own Hercules device server. CKD volumes (3390, 3390-A, 3380), PAV aliases and FB volumes; volume groups, host connections, I/O port protocols, users with the DS8000's roles.
- Storage Management GUI in the style of the DS8880's: System page with performance, health and a frame drawing; Pools, Volumes, Hosts, Access and Settings; Create Pool Pair and Create Volumes; every change runs DSCLI commands, shown under View more details.
- DSCLI: the ls/show/mk/ch/rm commands with DSCLI's report formats (default, delim, stanza, xml), banner, messages and return codes; embedded in the GUI, and the `dscli` program (interactive, single command, -script, profile).
- Storage Systems (SE and HMC): attach a CPC with a host connection's attachment key. IOCP Mode maps a 2107 control unit's CUADD and UNITADD to a volume; profiles name volumes as `ds8k:NAME/LLVV`.
- Dynamic I/O: running partitions get volumes attached and detached as they are created, deleted or expanded; Activate Dynamically makes an IOCDS active while the CPC runs (SE0085I, SE0086W).
- Copy services: FlashCopy (mkflash, lsflash, rmflash, resyncflash, reverseflash) makes point-in-time copies of volumes while their hosts work, from a base file frozen by a Hercules shadow file; Metro Mirror and Global Copy (mkpprcpath, mkpprc, lspprc, pausepprc, resumepprc, rmpprc, failoverpprc) mirror volumes to another storage console, sending the hosts' own write requests; Copy Services > FlashCopy and Remote Mirror pages in the GUI. Passwords and keys are hidden in the event log.
- Storage system models (`storage.sh --model`): an ESS 2105-F20 for the S/390 era, with an ESS Specialist-style console (S/390 Storage with LCUs, CKD disk groups, volumes and PAV; Open System Storage; Copy Services panels with saved tasks) and the ESS Copy Services CLI (`esscli/rsExecuteTask.sh`, `rsQuery.sh`, `rsQueryComplete.sh`, `rsList2105s.sh`, `rsPrimeServer.sh`, `rsTestConnection.sh`); and a RAMAC 2 Array for the S/370 era, with a 3270-style operator console, 3990-3/3990-6 LCUs, 3390 and 3380 devices, and 9336 FBA devices on 6310 control units. IOCP CNTLUNIT UNIT=2105, and UNIT=3990 / 6310 for a RAMAC, map to their volumes.
- `examples/shared-volume-test`: a standalone guest program that checks that two CPCs share a volume.
- A sixth Hercules patch: a shared FBA device given as host:port:devnum works.

### TS7700 tape library (Hercules extension)
- A tape library console (`tape.sh`, port 9980) modelled on a TS7760 (3957-VEC): virtual tape volumes (HET files in its tape volume cache) for any number of CPCs, 256 virtual 3490E drives in 16 virtual control units, categories (scratch and private), storage groups, management, storage and data classes, host attachments and users with roles.
- Management Interface after the TS7700 MI: Grid and Cluster Summary (Service Prep / Online, CSV), Events, Performance, Virtual Tape Drives (stand-alone mount, unmount, host device numbers), Virtual Volumes (insert, category, constructs, delete, remove from cache), Categories, Constructs, Users and Roles, Settings; sortable tables with Customize Columns; the LI REQ Command panel and the cache, queue and health gauges.
- Tape Libraries (SE and HMC): attach a CPC with its attachment key. IOCP Mode maps a 3490 control unit's CUADD and UNITADD on the library's CHPIDs to a virtual drive; profiles name drives as `tl:NAME/VTDnnn`. Mount Media lists the library's volumes (or a scratch volume of a category); a mounted volume goes back to the library when the drive is unloaded or the partition deactivated.
- Automatic mounts: the SE answers the operating system's mount requests (IEF233A, IEF233D, IEC501A, IEC501E) from the library (SE0090I, SE0091W).
- LIBRARY REQUEST: `LI REQ,library,keyword` on a partition's console is answered in CBR1280I (STATUS, LVOL, CACHE, SETTING, DRIVES, CATS, PDRIVE, RECALLQ, PVOL, HELP).
- Service console (`/tssc`, Service Representative role): attached systems, service events opened by errors and health checks, health check, data collection, call home and remote support settings (recorded only; nothing is sent), code levels.
- Physical library behind the cluster (`/library`, a TS4500-style GUI) and the TS7700T back end: cartridges, I/O station, physical drives; volumes of a tape partition are premigrated to cartridges, migrated out of the cache when the partition is full or on request, and recalled on mount; reclamation.
- `examples/tape-library-test`: a guest program that writes and reads a library volume, and `e2e.py`, an end-to-end check with two CPCs.

### Recovery
- An SE that stopped without shutting down gives back, when it starts again, the tape library volumes its partitions held (uploaded when they were written), also one whose mount was not finished, and deletes copies that no mount names.
- An SE, a storage console and an HMC end, when they start, the Hercules processes a run of theirs left when it stopped without shutting down (partitions, device servers, the Shared DASD Server): nothing could control them, and they kept their ports and files.
- The storage console and the HMC stop their Hercules processes first when they shut down, before they wait for open connections, so a service manager's time limit does not leave them running.

### HMC
- I/O Subsystems (HMC Console Actions): the storage systems and tape libraries of all CPCs, one row each with the CPCs attached to it and their state.

### Tape library
- Management Interface: an open Customize Columns panel stays open when the page refreshes for an event of the library.
- `examples/tape-library-test/mk370tapeprog.py`: an S/370 tape test program (SIO, TIO, CSW) for partitions in S/370 mode, as on a 3480 subsystem.
- Grid (HERC-SE extension): tape library consoles join a grid (Grid Summary > Join Grid, the other cluster's grid key) and share the composite library ID, categories, constructs and volumes. A management class's copy mode (RUN, DEFERRED, NOCOPY) says when a volume's data is copied; a cluster takes ownership of a volume before it mounts it, and with Ownership Takeover Mode when the owner is gone. LI REQ STATUS,GRID and the RESTful API list the clusters.
- Older models (`tape.sh --model`): an IBM 3494 with a Virtual Tape Server B20 (S/390 era: 128 virtual 3490E drives, categories and constructs) and a manual IBM 3480 Magnetic Tape Subsystem (S/370 era: 8 3480 drives; a host's mount request waits for the operator on the Tape Drives page, SE0092I). The Management Interface shows each model's name and pages; the SE checks its drives' device type and number.
- Tape Libraries > Import... and Export...: a Media Library tape file (AWS or HET, checked block by block; VOLSER from its VOL1 label) becomes a virtual volume, and a virtual volume is copied into the Media Library.
- TS7700 RESTful API: POST /api/v1/token (user ID and password, or renew), then GET clusters, categories, virtualVolumes, virtualDrives, storageGroups, managementClasses, storageClasses, dataClasses and events, with filters, sort, limit/offset and CSV; GET /api/docs for the description document.
- Logical WORM (a data class attribute): a volume scratch-mounted with it keeps its first write; a write that changes that data is refused (TL0130E), an append is accepted. Scratch categories take an expire time (the data of a returned volume is kept that long, then deleted) and an expire hold (until then the volume is not mounted, moved or deleted). Copy Export of selected volumes into one archive, with their categories and constructs, and Copy Export Import on another library.

### Storage system
- Remote mirror and copy: `failbackpprc` (after a failover, the pairs in the other direction; at the first site again, the first direction back), `freezepprc` / `unfreezepprc` and paths with `-consistgrp` (consistency groups of Metro Mirror pairs), paths between two LSSs of one storage system (`-remotedev` itself, no console or key), and paths to https:// storage consoles (the certificate pinned, `-remotefingerprint`). After `failoverpprc` the primary's writes to the volume are refused, so its pair is suspended. The DS8884 GUI's Remote Mirror page has Failback, Freeze and Unfreeze.
- FlashCopy consistency groups across commands: `mkflash -freeze` keeps the sources' hosts' I/O held until `unfreezeflash LSS` (or the 60-second extended long busy timeout).
- Global Mirror: sessions (`mksession`, `chsession`, `rmsession`, `lssession`) and `mkgmir`, `showgmir`, `pausegmir`, `resumegmir`, `rmgmir`. Consistency groups of Global Copy pairs on the secondaries' FlashCopy journals, the hosts held only while the queued writes are sent.
- Thin volumes: `-sam ese` volumes take extents as they are written (a pool can be overprovisioned); `initckdvol` / `initfbvol -action releasespace` gives their extents back (their data is erased); Allocation: Thin and Release space... in the DS8884 GUI. Pools alert when their use crosses the threshold (CMUN02262W) and when full (CMUN02263E).
- Volumes made of existing DASD images (HERC-SE extension): `lsimportfile` and `importvol -extpool P -file NAME [-volser V] [-move] ID`, and Volumes > Import volume... in the DS8884 GUI. CKD (3390, 3380) and FBA images, compressed or not, from the storage server's import directory; type and size from the image's header; stored compressed.

### HTTPS
- The `dscli` program connects to an https:// storage console by the certificate's SHA-256 fingerprint (`-fingerprint`, or `fingerprint:` in the profile); without one it shows the console's fingerprint and stops.
- Docker lab: the SE containers have an SSH client and pass the partitions' OSA network (192.168.200.0/24, `GUEST_NAT`) on to other networks, so the Ubuntu installer, which goes on over SSH, reaches its package mirror.
- Docker lab: `x-tls: "1"` in `container/compose.yaml` makes the storage and tape library consoles serve HTTPS, and the setup service defines them on the SEs at https:// addresses (the SEs pin the certificates); `x-tape-model` chooses the tape library's model.
- The storage and tape library consoles serve HTTPS with `--tls` (a self-signed certificate made in the data directory) or `--tls-cert` / `--tls-key`, and print the certificate's SHA-256 fingerprint. An SE attaching to them at an https:// address pins the certificate (given in the new Certificate field, or the one the console shows) and refuses another one; the storage volumes' tunnels use wss://.

### Backups
- Backup Critical Data of an SE holds its storage system and tape library definitions; the tape volumes its partitions hold are left out (they are state), and a restore keeps the SE's current ones. After a restore the SE connects to the restored storage systems and tape libraries at once.
- The tape library console (Cluster Settings > Download Backup) and the storage console (GUI Preferences > Download Backup) back up their own configuration; `tape.sh --restore FILE` and `storage.sh --restore FILE` restore it.

### Tests
- A test suite in `tests/` (`python3 -m pytest`): a fast tier that needs no Hercules, a browser tier (Playwright) and a tier that runs guest programs on Hercules; GitHub Actions runs the first two on every push and pull request, and all three nightly. With `FERRITE_SE_URL` set it also tests the HMC with a Ferrite SE.

### Channels, I/O and media
- Channel paths (CHPIDs), Configure Channel Path On/Off and Channel Problem Determination.
- OSA Advanced Facilities, OSA/SF and OSC (OSA-ICC) channels, with 3215 mode.
- Shared OSC (OSA-ICC) channels in IOCP Mode: one configuration and one port for a channel the partitions share, each session going to the partition its CSS and MIFID name.
- Shared OSA-Express (OSD, OSE) channels in IOCP Mode: the partitions' interfaces are joined on a host bridge, the channel's port (layer-3 QDIO interfaces are routed); one OSA/SF configuration for a shared OSE channel; Shared port settings for the host's address on the port and an uplink interface. Needs CAP_NET_ADMIN in the SE (SE0083W warns when it is missing). A fifth Hercules patch (tuntap.c) keeps a Hercules that runs as a normal user from failing to open its network interfaces.
- Tree style user interface (User Settings → UI Style), as in the operations guides: a task bar, a navigation pane (Welcome, System(s) Management with each CPC's processors, channels and partitions, Custom Groups, SE/HMC Management, Service Management, Tasks Index) with a status bar, and a work pane with resource tabs, a sortable and filterable table and a tasks pad. The classic style stays the default; the Access Administrator's Console Default User Settings task sets the console's default style and whether users may change theirs.
- HMC Web Services API (HMC 2.14.1, API version 2.37) for classic-mode CPCs, on HTTPS port 6794: logon sessions, CPC and logical partition properties, reset, image and load activation profiles, Activate and Deactivate of CPCs and partitions, Load, Start, Stop, Reset Normal/Clear and PSW Restart as asynchronous jobs, OS commands and messages, hardware messages. Customize API Settings (HMC) enables it and lists the users and client addresses allowed. Tested with IBM's zhmcclient.
- Serially shared tape: a tape file is used by one partition of the CPC at a time. Activation and Configure Channel Path On attach a drive whose file another partition holds with no tape (SE0084W); Mount Media refuses it, names the partition that has it, and can mount a drive's configured file (image profile or IOCDS device map).
- The Media Library, Mount Media and Add Device.
- DASD Shadow Files (Hercules extension): checkpoint a compressed DASD volume, then back the changes out or commit them.
- Automatic Operator (Hercules extension): rules in the image profile that answer operating system and Hercules messages with a reply, a priority message or a Hercules command.
- System I/O Configuration Analyzer, Monitors Dashboard and a reworked System Activity.
- Customize Activity Profiles: system activity profiles choose the partitions, processors and channel paths System Activity shows, with high-usage thresholds; System Activity shows each partition's peak rates from Hercules (maxrates).
- Integrated 3270 and ASCII Consoles (HMC).
- IOCP Mode: Input/Output (I/O) Configuration with IOCDSs A0-A3 built from IOCP statements, a device map, and the IOCDS chosen in the reset profile defining every partition's I/O.
- Shared I/O: DASD shared by several partitions through a device controller (a Hercules shared device server), from the reset profile's Shared I/O page.
- Shared DASD Server (HMC, Hercules extension): volumes kept by the HMC and shared by partitions of different CPCs, reached through each SE's existing link (API token), with no new network port.
- CTC connections between partitions (Hercules CTCE): the image profile's CTC page in Profile Mode, FCTC control units paired by CUADD and unit address in IOCP Mode, and CTC Connections (HMC) between partitions of different CPCs, carried through each SE's link. A fourth Hercules patch makes CTCE listen on 127.0.0.1 only (SE0081W warns when it does not).

### Workplace
- The classic style interface of the SE and HMC operations guides: Views, Work and Tasks areas, task ring, Books and Help.
- Default user IDs and user roles; task lists and console actions show only what a user's roles allow.
- Single Object Operations: the SE workplace inside the HMC.
- Window List (Ctrl+Esc), User Settings, object locking and acceptable status.
