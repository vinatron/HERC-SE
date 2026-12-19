# Test containers

Two Support Elements, each with its own Hercules, one HMC, and a DS8884
storage console that holds DASD for both CPCs, on one Docker network. These files are kept on the `docker` branch (`main` plus this folder);
`docker-dev` is `dev` plus the same folder, to try the development branch.
GitHub Actions keep both in step: a push to `main` or `dev` is merged into
`docker` or `docker-dev`, and a change to this folder on `docker` is copied to
`docker-dev`. Change these files on `docker`.

## Start

From the repository root:

```sh
docker compose -f container/compose.yaml up -d --build
docker compose -f container/compose.yaml logs setup     # wait for "done"
```

The first build compiles Hercules (and its four helper libraries, from source,
so it also builds on Apple silicon Macs) and downloads the Ubuntu s390x installer
(about 20 MB), so it takes several minutes. If the Hercules step is "killed",
give Docker Desktop more memory (Settings > Resources) and run the build again.

| Console | Address | CPC |
|---|---|---|
| HMC | http://localhost:9960 | both |
| HMC Web Services API | https://localhost:6794 (once enabled in Customize API Settings) | both |
| SE 1 (S/390 watermark) | http://localhost:9950 | 03E5DE (2818-M05, serial 03E5DE) |
| SE 2 (zSeries watermark) | http://localhost:9951 | 0714C7 (2828-H06, serial 0714C7) |
| DS8884 storage console | http://localhost:9970 | both (storage system DS01) |
| TS7760 tape library console | http://localhost:9980 (service console /tssc, physical library /library) | both (tape library TL01) |

The default user IDs of the operations guides are set up on every console:

| User ID | Password | Use it for |
|---|---|---|
| OPERATOR | PASSWORD | daily and recovery tasks |
| ADVANCED | PASSWORD | also Start/Stop All, PSW Restart, CP Start/Stop |
| SYSPROG | PASSWORD | everything on the hardware, activation profiles |
| ACSADMIN | PASSWORD | users and object definitions only: it cannot operate the hardware |
| SERVICE | SERVMODE | service representative tasks |

Set `DEFAULT_PASSWORD` on the setup service before the first start to give all
five your own password.

The storage console has its own user IDs, as a DS8000 does: **admin**, whose
password is `STORAGE_PASSWORD` on the setup service (`passw0rd` unless you set
another; at least 8 characters with a digit). It needs the storage console from
the `dev` branch: build `docker-dev` (until `dev` is merged into `main`, an
image built from `docker` has no storage console, and the `storage` service
only says so).

The storage console is a DS8884 unless `x-storage-model` at the top of
`compose.yaml` names another model: `ess2105` (an ESS 2105-F20, S/390 era, with
an ESS Specialist-style console) or `ramac2` (a RAMAC 2 Array, S/370 era, with
a 3270-style operator console). The model is chosen when the `storage` volume
is first set up; to change it, remove the volumes (`docker compose -f
container/compose.yaml down -v`). On an ESS or a RAMAC the setup uses LCUs 00
and 01 instead of 80 and 81 (volumes 0000-0003 and 0100-0101; on a RAMAC the
four lab volumes are 3390-3), RAID 5, and an ESCON or S/370 channel host
connection for each CPC. The ESS Copy Services CLI is on the PATH in the
image: `docker compose -f container/compose.yaml exec storage rsList2105s.sh
-s localhost -u admin -p passw0rd`.

The tape library console has its own user IDs too: **admin**, whose password
is `TAPE_PASSWORD` on the setup service (`passw0rd` unless you set another). It
is in the `dev` branch as well: build `docker-dev` (an image built from
`docker` has no tape library console until `dev` is merged, and the `tape`
service only says so).

The CPCs come from `SES` on the setup service, one `host=NAME:TYPE:MODEL:SERIAL`
per SE. The name is left blank, so each CPC is named after its serial number;
serials shorter than six hex digits get leading zeros (3E5DE is 03E5DE), as
Hercules' CPU serial has six. Setup runs only on a console that is not yet set
up, so after changing `SES` remove the volumes
(`docker compose -f container/compose.yaml down -v`) and start again.

The setup service has already:
* set up both SEs and the HMC,
* defined both SEs on the HMC (Defined CPCs shows 03E5DE and 0714C7),
* created an image profile **LINUX01** (as SYSPROG) on each CPC: z/Arch, 2 CPs, 1 GB, devices
  3215 (0009), 3270 (0700, 0701), 3287 (0702), SYSG (0FFF) and 3215s 0D00-0D01
  on an OSA-ICC 3215 channel, with the Ubuntu
  20.04 installer as its load address (`/opt/guest/ubuntu/boot.ins`),
* given LINUX01's channel 07 (the 3270s and the printer, channel type OSC) an
  OSA-ICC configuration: TN3270E server on port 3270 of the SE container,
  published on the host as port 3270 (03E5DE) and 3271 (0714C7),
* given channel 0D (the 3215s 0D00-0D01) an OSA-ICC 3215 configuration: session
  names TPFCON and TPFCON2 on port 3215 of the SE container, published as 3215
  (03E5DE) and 3216 (0714C7),
* started the HMC's **Shared DASD Server** (HMC Console Actions) with volume
  SHR100 as device 0C00 for LINUX01 of both CPCs: activate LINUX01 on each CPC
  and both see the same volume (it is kept in the `hmc` volume, under
  `/data/shared-dasd`),
* set up the storage console: CKD extent pools P0 and P1 (RAID 6 arrays on
  array sites S1 and S2), LCUs 80 and 81, volumes 8000-8003 (3390-9, volume
  serials LB8000-LB8003) and 8100-8101 (3390-3, WK8100-WK8101), and a FICON host
  connection for each CPC,
* defined storage system **DS01** on each SE (CPC Configuration > **Storage
  Systems**) with its host connection's attachment key, and given LINUX01
  devices 0B80 and 0B81: volumes 8000 and 8001 (`ds8k:DS01/8000`). Both CPCs'
  LINUX01 use the same two volumes. The volume files are in the `storage`
  volume, under `/data/storage_data/pools`,
* set up the tape library console: virtual volumes L00000-L00019 in scratch
  category 0002, its physical library (TS7700T back end) on with cartridges
  JE0001-JE0008, and a host attachment for each CPC,
* defined tape library **TL01** on each SE (CPC Configuration > **Tape
  Libraries**) with its attachment key, and given LINUX01 devices 0580 and 0581:
  virtual drives VTD000-VTD001 on CPC 1 and VTD010-VTD011 on CPC 2
  (`tl:TL01/VTD000`). The volumes are in the `tape` volume, under
  `/data/tape_data/cache` (and their tape copies under `/data/tape_data/physical`).

## Try it

Log on to the HMC as **SYSPROG**.

1. Groups > CPC Images, select LINUX01 (03E5DE), Daily > **Activate**.
2. Recovery > **Load** (the load address is filled in), then
   **Operating System Messages** to answer the installer's network questions
   (qeth, device 0400, address 192.168.200.2/24, gateway 192.168.200.1, a name
   server such as 8.8.8.8, a remote installation password). It then goes on
   over SSH: `docker compose -f container/compose.yaml exec se1 ssh
   installer@192.168.200.2` (the SE container has an SSH client, and passes
   the partition's traffic on to other networks, `GUEST_NAT`, so the
   installer reaches its package mirror).
3. Recovery > **Integrated 3270 Console** or **Integrated ASCII Console**.
4. Select 03E5DE in Defined CPCs, Recovery > **Single Object Operations**.
5. Right-click LINUX01 > **CHPIDs**. It has two OSA channels:
   - CHPID 0.F0, QDIO (OSD, Hercules QETH, devices 0400-0402): its tap interface
     (qeth0) in the container is 192.168.200.1; give the installer an address such as
     192.168.200.2/24 on device 0400.
   - CHPID 0.0E, non-QDIO (OSE, Hercules LCS, devices 0E20-0E21): guest address
     192.168.201.2.

   Operational Customization > **OSA Advanced Facilities** lists them once the image is
   active. Card specific advanced facilities of 0.0E has the OSA/SF functions: edit
   the OAT (Panel configuration options) or the source file (Manual configuration
   options), validate, then Activate configuration. The SE containers get
   `/dev/net/tun` and the NET_ADMIN capability for this. The SE keeps NET_ADMIN
   (as an ambient capability of the hercules user) to join the partitions of a
   shared OSD or OSE channel (IOCP Mode) on a bridge inside its container, and
   compose.yaml turns IP forwarding on there for layer-3 QDIO partitions.
6. CHPID 0.07 is an OSC (OSA-ICC) channel. With LINUX01 active, connect a TN3270E
   client (x3270, c3270, wc3270) to the host's port 3270 with LU name LNXTERM
   (`c3270 LNXTERM@localhost:3270`) for device 0701, LNXCONS for 0700, or a 3287
   printer emulator with LNXPRT for 0702. OSA Advanced Facilities on 0.07 shows
   the client connections and the session and server configuration, and has the
   debug utilities (drop session, logo controls, ping, query).
7. Open the storage console (http://localhost:9970, admin): **Volumes** lists
   the volumes, **Hosts** the two CPCs, attached once LINUX01 is active.
   Create a volume (Volumes > **Create Volumes**, IBM Z, first volume ID 8004)
   and the SEs list it in **Storage Systems** at once. The DSCLI is there too:
   the terminal icon at the bottom right, or from the host
   `docker compose -f container/compose.yaml exec storage /app/dscli -hmc1 localhost -user admin`.
8. Tape: with LINUX01 active, Recovery > **Mount Media** on 0580 lists the
   library's volumes (or a scratch volume of category 0002); CPC Configuration >
   **Tape Libraries** shows the drives and has Library Request (LI REQ). The
   library's Management Interface is http://localhost:9980 (admin): Virtual
   Volumes shows each volume's storage (resident, premigrated to a cartridge,
   migrated) and the physical volume, and the LI REQ Command panel is at the
   bottom. http://localhost:9980/library is the physical library (frames,
   cartridges, drives, I/O station) and http://localhost:9980/tssc the service
   console (a user with the Service Representative role, or admin). An operating
   system's mount messages (IEF233A, IEC501A, ...) on the console are answered
   by the SE (Tape Libraries > Automatic Mounts).
9. CHPID 0.0D is an OSC channel in 3215 mode. Connect a telnet client to the
   host's port 3215 (`telnet localhost 3215`); at `OSAC1002I Send Session Name +`
   type TPFCON for device 0D00 (TPFCON2 for 0D01).

## GNS3

To put the consoles into a GNS3 project as Docker nodes (on the GNS3 VM), see
[GNS3.md](GNS3.md): building the image there, SE and HMC templates, addresses,
first-run setup, and putting partitions on a GNS3 network through a shared OSA
port's uplink.

## Code changes

The image holds a copy of the code. After changing it, rebuild and restart:

```sh
docker compose -f container/compose.yaml up -d --build se1 se2 hmc
```

Configuration (users, profiles, settings) is kept in the `se1`, `se2` and `hmc`
volumes, so it survives rebuilds.

## Host storage

To run a real workload, give each SE (each CPC) folders of the host with bind
mounts. They go next to the named volume, which keeps the SE's configuration.
`compose.yaml` has them commented out under `se1` and `se2`: uncomment them, or
put them in a `compose.override.yaml` beside it, which compose reads by itself.

| Mount at | What it is |
|---|---|
| `/data/se_data/media` | The CPC's Media Library: DASD volumes (`.cckd`, `.cckd64`, `.3390`, ...), tapes (`.aws`, `.het`), card decks and software (`.iso`, `.tar`, `.zip`, ...) for Mount Media and Load from Removable Media or Server. One flat folder; file names are 1-100 letters, digits, dots, dashes or underscores, and the extension says what a file is. Files created or uploaded in the Media Library task land here. |
| `/data/se_data/software` | Where the SE unpacks an ISO or archive before loading from it or putting it in an image's drive (Change Removable Media). An ISO is unpacked whole: a z/VM ISO takes several GB, kept off the named volume this way. |
| any other path, e.g. `/volumes` | Files named by their full path in the image profile's I/O page (`0A80 3390 /volumes/630RES.cckd`), or in IOCP Mode in the IOCDS's device map. They are not listed in the Media Library. |

Before starting the containers:

1. Create the folders, then give them to the `hercules` user, who runs the SE
   and Hercules in the container (not root). Find its UID and group with
   `docker compose -f container/compose.yaml run --rm --no-deps se1 id hercules`
   (with the `ubuntu:24.04` base it is usually 1001), then, for example,
   `sudo chown -R 1001:1001 /srv/zlab`. DASD and tape files must be writable;
   ISOs can be read-only.
2. On a host with SELinux (Fedora, RHEL), add `:z` to each mount
   (`/srv/zlab/cpc1-media:/data/se_data/media:z`), or Hercules cannot open
   the files.
3. Files already in a Media Library are hidden by the mount: copy them out
   first if you want them, e.g.
   `docker compose -f container/compose.yaml cp se1:/data/se_data/media/. /srv/zlab/cpc1-media/`.
4. Restart the SE: `docker compose -f container/compose.yaml up -d se1 se2`.

Then:

* Never mount the same DASD file into two SEs: two Hercules processes
  writing to one volume corrupt it. To share a volume between CPCs use the
  HMC's Shared DASD Server; between partitions of one CPC, the reset
  profile's Shared I/O page (or, in IOCP Mode, a device in more than one
  partition).
* For z/VM, z/OS or z/VSE, check *Licensed mode* in the image profile
  (General page), or Hercules stops the processors when the system starts.
* Give the partition enough storage (Storage page) and processors, and the
  host enough memory for it: Hercules allocates the partition's storage.
* To install z/VM from DVD images: put the base product ISO and the RSU ISO
  in the Media Library, load from the base ISO with *Load from Removable
  Media or Server*, assigned for operating system use, and when the
  installation asks for the RSU, use *Change Removable Media* to put the RSU
  ISO in the drive.

## Other commands

```sh
docker compose -f container/compose.yaml logs -f se1    # an SE's console output
docker compose -f container/compose.yaml stop           # stop (keeps everything)
docker compose -f container/compose.yaml down -v        # remove, including the volumes
```

Behind a proxy that re-signs HTTPS (the Hercules download fails with a
certificate error), give the build the proxy's CA certificate:

```sh
docker build -f container/Dockerfile -t herc-se:test --secret id=extra_ca,src=/path/to/proxy-ca.pem .
docker compose -f container/compose.yaml up -d --no-build
```

Build without the Ubuntu guest: `docker compose -f container/compose.yaml build --build-arg WITH_UBUNTU_GUEST=0`.

The ports are published on all interfaces of the Docker host, and the password
are well-known defaults: use this on a private machine or network only.
