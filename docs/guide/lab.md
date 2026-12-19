# Your first lab

This chapter walks through the Docker lab (`container/compose.yaml`) from start
to finish: two CPCs and an HMC, with the storage system and the tape library
attached to both CPCs. It takes about half an hour and needs a Linux machine
(or a Mac) with Docker, 8 GB of memory and 20 GB of disk.

## 1. Start the lab

From the repository's `docker-dev` branch (the container files are on the
`docker` branches; `docker-dev` has the newest code):

```sh
git clone -b docker-dev https://github.com/vinatron/HERC-SE.git && cd HERC-SE
docker compose -f container/compose.yaml up -d --build
docker compose -f container/compose.yaml logs -f setup
```

The first build compiles Hercules and downloads the Ubuntu s390x installer
(about 10 minutes). The **setup** service then sets every console up and
prints what it did, ending with the tape library:

```
autosetup: se1: Support Element set up for CPC 03E5DE (2818-M05, serial 03E5DE)
...
autosetup: storage: DS8884: CKD pools P0 and P1, LCUs 80 and 81, volumes 8000-8003 ...
autosetup: se1: storage system DS01 defined (6 volumes)
autosetup: tape: scratch volumes L00000-L00019 inserted
autosetup: se1: tape library TL01 defined
```

| Console | Address | Log on as |
|---|---|---|
| HMC | http://localhost:9960 | SYSPROG / PASSWORD |
| SE of CPC 03E5DE (2818-M05) | http://localhost:9950 | SYSPROG / PASSWORD |
| SE of CPC 0714C7 (2828-H06) | http://localhost:9951 | SYSPROG / PASSWORD |
| Storage system (DS8884) | http://localhost:9970 | admin / passw0rd |
| Tape library (TS7760) | http://localhost:9980 | admin / passw0rd |

Behind a proxy that re-signs HTTPS, build the image first with the proxy's
CA certificate (`container/README.md`), then `up -d --no-build`.

## 2. The HMC and its CPCs

Log on to the HMC as **SYSPROG**. **Systems Management** lists both CPCs;
they are not activated yet. **Console Actions > I/O Subsystems** shows the
storage system and the tape library once, with both CPCs attached to each:
the HMC asks each SE what it is attached to.

## 3. The storage system

Open http://localhost:9970 (the DS8884 Storage Management GUI) and log on as
**admin**. **Volumes** lists the setup's CKD volumes: 8000-8003 (LB8000-LB8003)
in pool P0 and 8100-8101 in P1. **Hosts** has a FICON host connection for each
CPC; each SE attached with its key (SE: CPC Configuration > **Storage
Systems**, storage system DS01).

The same from the DSCLI, inside the storage container:

```sh
docker compose -f container/compose.yaml exec storage /app/dscli -hmc1 localhost -user admin -passwd passw0rd lsckdvol
```

With the lab's TLS switch on (step 9), the console is
`-hmc1 https://localhost:9970`, and `dscli` also wants the certificate's
fingerprint, `-fingerprint AA:BB:...`: the storage console prints it when it
starts (`docker compose -f container/compose.yaml logs storage`), and the
SE's Storage Systems window shows it as the definition's Certificate.

## 4. The tape library

Open http://localhost:9980 (the TS7700 Management Interface) and log on as
**admin**. **Virtual > Virtual Volumes** lists L00000-L00019 in scratch
category 0002; **Settings > Host Attachments** has one attachment per CPC;
**Systems > Physical Library** opens the back-end library, with cartridges
JE0001-JE0008. Keep this tab open: its pages change as the CPCs use the
library.

## 5. Activate a partition

On the HMC, open CPC 03E5DE's partitions (**Groups > CPC Images**), select
**LINUX01** and run **Daily > Activate**. Its image profile (made by the
setup) has, besides the console, OSA and OSA-ICC devices:

| Devices | What they are |
|---|---|
| 0B80, 0B81 | Storage system DS01, volumes 8000 and 8001 (`ds8k:DS01/8000`) |
| 0580, 0581 | Tape library TL01, drives VTD000 and VTD001 (`tl:TL01/VTD000`) |

On the SE, CPC Configuration > **Storage Systems** shows DS01 connected with
its 6 volumes, and **Tape Libraries** shows TL01 connected with the
partition's two drives. The partition opens its volumes when its operating
system first uses them.

## 6. Mount a tape

On the SE (http://localhost:9950), CPC Configuration > **Tape Libraries**:
select drive 0580 of LINUX01 and **Mount...** a scratch volume of category
0002. The library takes the least recently used scratch volume, gives it a
new label and moves it to the private category 000F; the SE loads it on the
partition's drive 0580. On the tape library's MI, **Virtual Tape Drives**
shows the volume on VTD000 for CPC 03E5DE.

An operating system asks for tapes itself: the SE answers its mount
messages (IEF233A, IEC501A, `M 0580,SCRTCH`) the same way (**Automatic
Mounts**). When the partition unloads the drive, or is deactivated, the SE
gives the volume back to the library (uploading it if it was written), and
the MI shows the drive free again.

## 7. A FlashCopy while the partition runs

Copy volume 8000, which LINUX01 has online, to 8002:

```sh
docker compose -f container/compose.yaml exec storage /app/dscli -hmc1 localhost -user admin -passwd passw0rd mkflash 8000:8002
```

The partition keeps working: its I/O to 8000 is held for a moment while the
volume's file is frozen and copied. The storage GUI's **Events** list the
FlashCopy. With `-freeze` and `unfreezeflash 80`, several volumes are copied
at one instant (chapter *DS8884 storage system*, Consistency groups).

## 8. Install Linux (optional)

LINUX01's load address is the Ubuntu 20.04 installer. **Recovery > Load**,
then answer its first questions in **Operating System Messages** (send each
answer as an operating system command):

| The installer asks | Answer |
|---|---|
| Network device type | `2` (qeth: OSA-Express in QDIO mode) |
| Device | `1` (0.0.0400-0.0.0401-0.0.0402: OSA channel F0) |
| Use this device in layer2 mode? | `1` (yes) |
| Auto-configure networking? | `2` (no) |
| IP address | `192.168.200.2/24` |
| Gateway | `192.168.200.1` (the SE container's end of the OSA network) |
| Name server addresses | a name server the Docker host can reach, for example `8.8.8.8` |
| Hostname, domain name | for example `linux01`, `lab` |
| Remote installation password | a password, twice |

The installer then starts an SSH server and goes on over SSH, as an s390x
installer does. Connect from the SE's container, which is on the partition's
OSA network:

```sh
docker compose -f container/compose.yaml exec se1 ssh installer@192.168.200.2
```

Choose **Start installer**. The SE container passes the partition's traffic
on to other networks (`GUEST_NAT` in compose.yaml), so the installer reaches
its package mirror, ports.ubuntu.com. Install onto DASD 0B80 and 0B81: the
installed system lives on the storage system's volumes, and a FlashCopy of
them is a backup of it. Under emulation a full installation takes a few
hours.

## 9. Variations

`container/compose.yaml` has three switches at its top, used when the lab
is first set up (`docker compose ... down -v` removes a lab to start again):

| Switch | Values |
|---|---|
| `x-storage-model` | `ds8884`, `ess2105` (ESS 2105, S/390 era), `ramac2` (RAMAC 2, S/370 era) |
| `x-tape-model` | `ts7760`, `vts` (3494 VTS B20), `3480` (a manual 3480 subsystem: mount requests wait on its console) |
| `x-tls` | `"1"`: the storage and tape library consoles serve HTTPS with self-signed certificates; the setup service defines them on the SEs with https:// addresses and the SEs pin the certificates |

## 10. Stop the lab

```sh
docker compose -f container/compose.yaml stop        # keeps everything
docker compose -f container/compose.yaml down -v     # removes it, with its volumes
```
