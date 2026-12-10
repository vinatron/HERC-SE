# Running HERC-SE in GNS3

These steps put the Support Elements, the HMC, the storage console (DS8884, ESS 2105 or RAMAC 2) and the tape library console (TS7760) of
this image into a GNS3 project as Docker nodes, so they can sit on a GNS3 network with routers, switches and other
hosts. They work from the `docker` branch (the released code) and the `docker-dev`
branch (the development code); only the branch you build from and the image tag
differ. The storage console and the tape library console are in the development
code until `dev` is merged into `main`: use an image built from `docker-dev` for them.

How GNS3 runs a Docker node, and what that means here:

* GNS3 runs the container on the **GNS3 VM** (or on a Linux GNS3 server), from an
  image in that machine's Docker. So the image is built (or loaded) there.
* The container gets **no Docker network**: its interfaces (`eth0`, `eth1`, ...)
  are the node's GNS3 links, configured from the node's network configuration.
* It runs **privileged, with every capability**, so the SE has what `compose.yaml`
  gives it (`/dev/net/tun` and NET_ADMIN, for OSA channels and shared OSA ports)
  without any setting.
* The image's `/data` volume, which holds the console's configuration, profiles
  and media, is kept in the GNS3 project. Closing the project removes the
  containers; opening it again creates them from the image, with `/data` as it
  was.
* There is no `setup` service, as in `compose.yaml`: each console's first-run
  setup, and defining the SEs on the HMC, are done by hand (step 5).

## 1. Put the image where GNS3 runs containers

On the GNS3 VM: open its console and choose **Shell** (or `ssh gns3@<VM address>`,
password `gns3`). Then download a ready-made image (quicker), or build one.

### Download a ready-made image

The [releases](https://github.com/vinatron/HERC-SE/releases) have the image built
for x86-64 GNS3 VMs (amd64), as a file for `docker load`:

| Branch | Release | File | Loads as |
|---|---|---|---|
| `docker` (released code) | [docker-image-20261205](https://github.com/vinatron/HERC-SE/releases/tag/docker-image-20261205) | [herc-se.tar.gz](https://github.com/vinatron/HERC-SE/releases/download/docker-image-20261205/herc-se.tar.gz) (91 MB) | `herc-se:latest` |
| `docker-dev` (development code) | [docker-dev-image-20261205](https://github.com/vinatron/HERC-SE/releases/tag/docker-dev-image-20261205) | [herc-se-dev.tar.gz](https://github.com/vinatron/HERC-SE/releases/download/docker-dev-image-20261205/herc-se-dev.tar.gz) (91 MB) | `herc-se:dev` |

On the GNS3 VM (it needs internet access):

```sh
curl -fLO https://github.com/vinatron/HERC-SE/releases/download/docker-image-20261205/herc-se.tar.gz
curl -fLO https://github.com/vinatron/HERC-SE/releases/download/docker-image-20261205/SHA256SUMS
sha256sum -c --ignore-missing SHA256SUMS
gunzip -c herc-se.tar.gz | docker load
```

For the development code, use the `docker-dev-image-20261205` release and
`herc-se-dev.tar.gz` instead; it loads as `herc-se:dev`, so use that tag in the
templates of step 2. Without internet access on the VM, download the file on your
PC and copy it over (`scp herc-se.tar.gz gns3@<VM address>:`). Newer releases,
when there are some, are on the releases page.

### Or build it

Build it yourself for an ARM64 GNS3 VM, or for code newer than the releases.
Give the VM at least 4 GB of memory and 20 GB of free disk first: the build
compiles Hercules, and the Hercules step is "killed" with less. The VM needs
internet access for the build.

```sh
git clone --depth 1 --branch docker https://github.com/vinatron/HERC-SE.git herc-se
cd herc-se
docker build -f container/Dockerfile -t herc-se:latest .
```

For the development code, clone `--branch docker-dev` instead and tag the image
`herc-se:dev`. Both can be on the VM at once, each with its own templates.

To build on another machine instead, build there with the same command, then copy
the image over:

```sh
docker save herc-se:latest | gzip > herc-se.tar.gz
scp herc-se.tar.gz gns3@<VM address>:
ssh gns3@<VM address> 'gunzip -c herc-se.tar.gz | docker load'
```

The image is built for the machine's architecture (x86-64 or ARM64), so build it
on, or for, the same kind of machine as the GNS3 VM. `docker images herc-se` on the
VM should list it.

## 2. Create the templates: SE, HMC, Storage and Tape

In the GNS3 GUI (2.2): **Edit > Preferences > Docker > Docker containers > New**
(in GNS3 3.0, create a new Docker container template the same way from the
templates list). Create one template for the Support Element, one for the HMC,
one for the storage console (only if you want a storage system) and one for the
tape library console (only if you want a tape library):

| Field | Support Element | HMC | Storage | Tape |
|---|---|---|---|---|
| Server | the GNS3 VM (or your Linux server) | the same | the same | the same |
| Image | existing image `herc-se:latest` | `herc-se:latest` | `herc-se:latest` | `herc-se:latest` |
| Name | `HERC-SE SE` | `HERC-SE HMC` | `HERC-SE Storage` | `HERC-SE Tape` |
| Network adapters | 2 (eth0: management, eth1: OSA uplink; see step 6) | 1 | 1 | 1 |
| Start command | `se` | `hmc` | `storage` | `tape` |
| Console type | `http` | `http` | `http` | `http` |
| Environment | `BACKGROUND=s390` (or `zseries`, `s370`, `none`, `auto`) | nothing | nothing, or `STORAGE_MODEL=ess2105` or `ramac2` (default `ds8884`) | nothing |

Then edit each template (**Configure template**) and set:

* **HTTP port in the container:** `9950` for the SE, `9960` for the HMC, `9970`
  for the storage console, `9980` for the tape library console.
* **HTTP path:** `/`
* **Category:** End devices, and a symbol of your choice.

Leave *Additional directories to make persistent* empty: `/data` is kept already.

## 3. Draw the topology

1. Drag two **HERC-SE SE** nodes and one **HERC-SE HMC** node into the project,
   and an **Ethernet switch**. Rename them, for example SE1, SE2 and HMC1. For a
   storage system, add a **HERC-SE Storage** node too, for example DS01, and for
   a tape library a **HERC-SE Tape** node, for example TL01.
2. Link `eth0` of each to the switch. The HMC reaches the SEs over this network,
   and the SEs reach the storage console, so they must be on the same link (or
   routed to each other).
3. To use the consoles from your own browser and 3270 emulators (not only through
   GNS3's web console), connect the switch to a **Cloud** node bound to a network
   interface of the GNS3 VM that your PC can reach. A **NAT** node gives the
   nodes internet access and DHCP addresses, but those addresses are reachable
   only from the GNS3 VM itself.

## 4. Give each node an address

Each node's network settings are its `/etc/network/interfaces`, which GNS3
applies when the node **starts**: set them with the node stopped, or stop and start
it after a change.

* GNS3 GUI (2.2): right-click the node > **Edit config**.
* GNS3 web UI: right-click the node > **Edit config** too; if your version does not
  have it, change the file from the VM instead (below).

Replace the file's contents with a static address, for example for SE1:

```
auto eth0
iface eth0 inet static
    address 10.0.0.11
    netmask 255.255.255.0
    gateway 10.0.0.1
    up echo 1 > /proc/sys/net/ipv4/ip_forward
```

Use 10.0.0.12 for SE2, 10.0.0.10 for HMC1 and 10.0.0.20 for DS01 (the HMC and
the storage console do not need the `up` line). The `up` line turns IP forwarding on in the SE, as `compose.yaml` does,
for layer-3 QDIO partitions on a shared OSA port. With a NAT node, `iface eth0
inet dhcp` takes an address from it instead; a static address is easier to find
again for the HMC's object definitions.

From the VM, the file is in the project, under the node's folder; for SE1 of a
project, with the node stopped:

```sh
ls /opt/gns3/projects/<project id>/project-files/docker/                  # one folder per node (its node id)
nano /opt/gns3/projects/<project id>/project-files/docker/<node id>/etc/network/interfaces
```

(The project id is in the web UI's address bar, `.../project/<project id>`; the
node id is in the node's information, right-click > **Show node information**.)

Check it once the node runs, on the VM:

```sh
docker exec GNS3.SE1.<project id> ip -br addr        # eth0 should have 10.0.0.11/24
```

GNS3 names each node's container `GNS3.<node name>.<project id>`; `docker ps`
lists them.

## 5. Start the nodes and set the consoles up

1. **Open the consoles.** Start the nodes and double-click one (or right-click >
   **Console**): GNS3 opens the console's web page through its HTTP console
   port, `http://<VM address>:<console port>`. With a Cloud node,
   `http://10.0.0.11:9950` (SE1), `http://10.0.0.12:9950` (SE2) and
   `http://10.0.0.10:9960` (HMC1) also work.
2. **Find each setup key.** Each console starts with first-run setup, which asks
   for a setup key that the console printed to its log. GNS3's web UI opens the
   web page for **Auxiliary console** too, so read the key from the VM's shell
   (the VM's console menu > **Shell**, or `ssh gns3@<VM address>`, password
   `gns3`):

   ```sh
   docker exec GNS3.SE1.<project id> grep "setup key" /data/console.log
   ```

   Or all of them at once:

   ```sh
   for c in $(docker ps --format '{{.Names}}' | grep '^GNS3\.'); do echo "$c: $(docker exec $c grep -h 'setup key' /data/console.log 2>/dev/null | tail -1 | awk '{print $NF}')"; done
   ```

   (In the GNS3 GUI, right-click > **Auxiliary console** opens a shell in the
   container, where `grep "setup key" /data/console.log` works too.)
3. **Set up each SE.** Enter the key and the CPC. Leave the CPC name blank to name
   it after its serial number. The **serial number is six hexadecimal digits**:
   the CPCs of `compose.yaml` are

   | Node | Machine type | Model | Serial number |
   |---|---|---|---|
   | SE1 | 2818 | M05 | `03E5DE` |
   | SE2 | 2828 | H06 | `0714C7` |

   Leave the password blank for the operations guides' default user IDs
   (SYSPROG / PASSWORD and the others; see README.md). **Setup Complete** then
   shows the SE's **API token**: copy it for step 5. (SYSPROG or ACSADMIN can
   show it again later: Console Actions > **SE API Token**.)
4. **Set up the HMC** with its key (the console name defaults to HMC1).
5. **Define the SEs on the HMC.** Log on to the HMC as **ACSADMIN**; in the Task
   List view, open **Object Definition** > **Add Object Definition**, and enter
   the SE's address (`http://10.0.0.11:9950`) and its API token. The HMC answers
   "CPC 03E5DE was added", and Defined CPCs shows the CPC. Do the same for SE2
   (`http://10.0.0.12:9950`). Then log on as SYSPROG to operate the CPCs.

6. **Set up the storage console** (if you added one). Open it
   (`http://10.0.0.20:9970`, or double-click the node) and log on as **admin**,
   password **admin**. It asks for a new password (at least 8 characters, with
   a digit) and its setup key, which you read as in item 2:

   ```sh
   docker exec GNS3.DS01.<project id> grep "setup key" /data/console.log
   ```

   On a DS8884 the setup wizard follows. Then create pools (Pools > Arrays by Pool > **Create
   Pool Pair**, IBM Z), volumes (Volumes > **Create Volumes**, IBM Z, for example
   first volume ID 8000), and a host for each CPC (Hosts > **Add Host**, IBM Z
   (FICON), named after the CPC). Each host shows its **attachment key**.
   With `STORAGE_MODEL=ess2105` the console is an ESS Specialist: S/390 Storage
   (Configure LCU 00, Configure CKD Disk Groups, Add CKD Volumes) and Open
   System Storage (Modify Host Systems: an IBM S/390 - ESCON host for each CPC,
   then **Attachment Key**). With `ramac2` it is a 3270-style operator console:
   option 3 (LCU 00 as 3990-6), option 2 (a drawer for LCU 00), option 4
   (`ADD 00 3390-3 COUNT 4`) and option 6 (`ADD CPC1`, then `KEY 0`). The
   model is chosen when the node's storage is first set up.
7. **Attach each CPC.** On each SE, as SYSPROG: CPC Configuration > **Storage
   Systems** > **Add**: name `DS01`, storage console `http://10.0.0.20:9970`, the
   CPC's attachment key, and the CHPIDs cabled to it (blank: any). The
   window then lists the volumes the CPC may use, with the device file for each
   (`ds8k:DS01/8000`) for its image profiles; in IOCP Mode, a `CNTLUNIT
   UNIT=2107,CUADD=80` gives its devices volumes 80xx by unit address
   (`UNIT=2105` for an ESS, `UNIT=3990` and `UNIT=6310` for a RAMAC).
8. **Set up the tape library console** (if you added one). Open it
   (`http://10.0.0.30:9980`) and log on as **admin**, password **admin**; it asks
   for a new password and its setup key (`docker exec GNS3.TL01.<project id> grep
   "setup key" /data/console.log`). Insert virtual volumes (Virtual > Virtual
   Volumes > **Insert Virtual Volumes**, for example L00000, 20 volumes, category
   0002) and add a host for each CPC (Settings > Host Attachments > **Add Host**);
   each host shows its **attachment key**. For the physical library (TS7700T back
   end) open `http://10.0.0.30:9980/library`: Settings, turn the back end on, then
   I/O Station > **Insert Cartridges** and **Close Door**.
9. **Attach each CPC to the tape library.** On each SE, as SYSPROG: CPC
   Configuration > **Tape Libraries** > **Add**: name `TL01`, the console's address
   `http://10.0.0.30:9980` and the CPC's attachment key. Give an image profile
   drives such as `0580 3490 tl:TL01/VTD000` (each CPC its own drives), or in IOCP
   Mode a `CNTLUNIT UNIT=3490,CUADD=n` on the library's CHPIDs (drives VTDn00-VTDn0F).

Unlike `compose.yaml`, nothing else is prepared: create image profiles with the
SE's Customize Activation Profiles (Operational Customization). The Ubuntu 20.04
s390x installer is in the image, for a profile's load address:
`/opt/guest/ubuntu/boot.ins`.

## 6. Networking the guests

The consoles' own ports are on each node's `eth0` address: an SE's OSA-ICC (OSC)
TN3270E and 3215 ports (as set in OSA Advanced Facilities, for example 3270 and
3215), and the HMC's Web Services API on HTTPS port 6794 once it is enabled in
Customize API Settings.

A partition's OSA-Express interfaces (Hercules QETH and LCS) are tap interfaces
inside the SE's container, not GNS3 links. To put a guest on a GNS3 network, use
a **shared OSA-Express channel** (IOCP Mode; see README.md, "Shared OSA-Express
channels"): its port is a bridge in the SE container, and **Shared port
settings** can name an uplink interface. Name the SE node's second adapter,
`eth1`, as the uplink and link `eth1` to a GNS3 switch or router: the partitions
on that channel are then on that GNS3 network. (The uplink must not be the
interface that carries the container's default route, so it is not `eth0`.)

## Updating

Rebuild the image on the GNS3 VM with the same tag (`git pull`, then the `docker
build` command of step 1). GNS3 makes a node's container when the project opens,
so close the project and open it again: the nodes run the new image and keep
their `/data`.

## Moving a project

A GNS3 portable project (File > Export portable project) carries each node's
`/data` but not the Docker image. On the other GNS3 VM, build or load the image
(step 1) and create the templates (step 2) with the same image tag before you
import the project.

## When something does not work

* **The node does not start, "image not found":** the image is not in the Docker
  of the machine that runs the node (step 1), or the template names another tag.
* **Activating an image ends at once, "Hercules ended, rc=-4":** Hercules stopped
  on an illegal instruction: the image was built for a newer CPU than the GNS3
  VM's. Images built before 5 December 2026 (and any built with
  `HERCULES_OPTIMIZATION=yes`) use the building machine's CPU features; download
  the image again, or rebuild it from the current branch.
* **The status line says "No connection to the console server - retrying":** GNS3's
  HTTP console closes connections that are quiet for 2 seconds; images from 5
  December 2026 on keep them open. With an older image, use a Cloud node and the
  nodes' own addresses (step 3).
* **"Tini is not running as PID 1" in the log:** GNS3's own start script runs
  first. It is harmless.
* **First-run setup refuses the key:** use the latest key in `/data/console.log`;
  a new one is printed each time the console starts unconfigured.
* **"Serial number must be 6 hexadecimal digits":** give all six, with leading
  zeros (`03E5DE`, not `3E5DE`).
* **Auxiliary console shows the web page:** the GNS3 web UI opens the HTTP console
  for it. Use `docker exec -it GNS3.<node name>.<project id> bash` on the VM for a
  shell in the container (add `-u hercules` for the user the consoles run as).
* **A node has no address:** its network settings apply when it starts; stop and
  start it after Edit config, and check with `docker exec GNS3.<node name>.<project
  id> ip -br addr`.
* **The HMC shows the CPC as "No communication":** check that the HMC can reach
  the SE: on the VM, `docker exec GNS3.HMC1.<project id> python3 -c "import
  urllib.request; print(urllib.request.urlopen('http://10.0.0.11:9950/api/session').status)"`
  prints 200. Then check the SE address in Change Object Definition, and the token.
* **Start again from first-run setup:** on the VM, `docker exec GNS3.<node
  name>.<project id> sh -c 'rm -rf /data/*'`, then stop and start the node (it
  prints a new setup key). On an SE, removing only `/data/se_config.json` keeps the
  media. An SE set up again has a new API token: update it on the HMC with Change
  Object Definition.
* **The web console loses its live updates:** GNS3's HTTP console relays each
  connection through `docker exec`; if it is unreliable for you, use a Cloud node
  and the nodes' own addresses (step 3).
