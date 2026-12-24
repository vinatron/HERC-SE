# Appendix C. Messages

HERC-SE posts these hardware messages (**Hardware Messages** on the SE, and on the
HMC for the CPC; HMC*nnnn* messages under the HMC's own icon). The last letter is
the severity: **I** information, **W** warning, **E** error. Messages from Hercules
itself (HHC*nnnnn*) appear too, under the image that issued them: see the Hercules
*Messages and Codes* manual.

## Support Element

| Message | Meaning | What to do |
|---|---|---|
| SE0001I | Activation of an image started. | |
| SE0002I | The image is activated: its Hercules process is running. | |
| SE0003I | The image was deactivated; *rc* is Hercules' return code. | If you did not deactivate it, rc shows how Hercules ended (a negative rc is a signal: -11 a crash). |
| SE0010I | A Hercules command was entered (Hercules task, Logical Processor Add). | |
| SE0020I | A channel path was configured on or off, with the number of devices on it. | |
| SE0021I | OSA/SF activated an OSA (OSE) channel's OSA Address Table. | |
| SE0022I | An OSA channel's port was enabled or disabled. | |
| SE0030I | A load (IPL) completed, or an OSA-ICC (OSC) channel accepted a connection. | |
| SE0031E | A load failed (the text says why: disabled wait, check-stop, time-out), or an OSA-ICC session's device cannot be reached. | For a load, check the load address and the operating system; for OSA-ICC, the session table and that the image defines the device. |
| SE0032I | A TN3270E or 3215 client connected to an OSA-ICC session. | |
| SE0033I | A client disconnected; host disconnect is deferred for the session's time. | |
| SE0034I | A client disconnected from an OSA-ICC session. | |
| SE0035I | An OSA-ICC configuration was activated. | |
| SE0036I | A user dropped an OSA-ICC session. | |
| SE0040I | A scheduled operation ran (and, for a backup, which backup it made). | |
| SE0041E | A scheduled operation failed, for example its reset profile no longer exists. | Correct the operation in **Customize Scheduled Operations**. |
| SE0042W | A scheduled operation was missed because the SE was not running at its time. | Run it by hand if it still matters. |
| SE0050I | Stop on CP Address Match was set. | |
| SE0051I | Stop on CP Address Match was reset. | |
| SE0052I | A CP reached the match address; all CPs are stopped. | Look at the PSW and storage, then **Start All**. |
| SE0060I | The Shared I/O device controller started for a reset profile. | |
| SE0061I | The Shared I/O device controller ended. | |
| SE0062E | The Shared I/O device controller ended on its own. | Start it in **Shared I/O** (activating a partition that uses it starts it too). |
| SE0063W | The Shared Device Server listens on a network address: anyone who reaches it can use the shared DASD. | Build Hercules with `build-hercules.sh`, or use the container. |
| SE0064W | An image was activated with a problem in its I/O configuration: a partition not in the IOCDS, a device number defined twice, an HMC shared device left out because its server could not serve it, or a CTC device that pairs with nothing (its partner image is not defined, or no device of the partner partition has its unit address on a control unit whose CUADD names it) or whose port is in use. | Read the text; correct the profile or IOCDS, or reactivate the image once the server is running. |
| SE0070W | Hercules did not take an Automatic Operator rule. | Correct the rule in **Automatic Operator**. |
| SE0071W | The loopback port the SE used for an HMC's Shared DASD Server is in use, so it took another. | Reactivate the partitions that use the HMC's devices. |
| SE0080I | The software in an image's virtual DVD drive (assigned for the operating system's use) was changed or removed with **Change Removable Media**. | |
| SE0081W | Hercules listens for an image's CTC connections on a network address: anyone who reaches it could take a connection. | Build Hercules with `build-hercules.sh`, or use the container. |
| SE0082W | The SE cannot listen for a CTC connection to another CPC: its loopback address and port are in use by another program. | Free the port, or change the connection on the HMC so that it gets other ports. |
| SE0083W | The SE could not join a shared OSA-Express channel's partitions on its port (a host bridge): it lacks the CAP_NET_ADMIN capability, the bridge or the uplink could not be set up, or a layer-3 partition cannot be routed because IP forwarding is off. | Start the SE with CAP_NET_ADMIN (the container does), correct the uplink in **Shared port settings**, or set `net.ipv4.ip_forward=1`. |
| SE0084W | A tape drive was attached with no tape at activation or Configure Channel Path On: its file is mounted on another partition's drive (or on another drive of this partition). A tape file is used by one partition at a time. | When the other partition unloads the tape (Mount Media, or its operating system's rewind and unload) or is deactivated, mount it with **Mount Media**. |
| SE0085I | Dynamic I/O (Hercules extension): a device was attached to or detached from a running partition, because a storage system volume was created, deleted, expanded or taken offline, or because an IOCDS was activated dynamically. The message says which and why. | The operating system sees a channel report: vary the device online or offline. |
| SE0086W | Dynamic I/O could not attach a device to a running partition; the message gives Hercules' error. | Check the device's volume on the storage system, or activate the partition again. |

## Hardware Management Console

| Message | Meaning | What to do |
|---|---|---|
| HMC0001E | Communication with a Support Element is not active. | Check that the SE runs, its address and its API token (**Change Object Definition**). |
| HMC0002I | Communication with the Support Element is restored. | |
| HMC0010I | The Shared DASD Server started. | |
| HMC0011I | The Shared DASD Server ended. | |
| HMC0012E | The Shared DASD Server did not start, or ended on its own. | Read its messages (**Shared DASD Server**, Messages page) and start it again. |
| HMC0013W | The Shared DASD Server listens on a network address. | Build Hercules with `build-hercules.sh`, or use the container. |
| HMC0040I | A scheduled operation (or the Automatic Activation) of a Ferrite CPC, which the HMC runs, completed. | |
| HMC0041E | A scheduled operation (or the Automatic Activation) of a Ferrite CPC failed: the reason is in the message. | Look at the CPC's Hardware Messages and the Support Element. |
| HMC0042W | A scheduled operation of a Ferrite CPC was missed: the HMC was not running at its time, or had no communication with the SE. | Schedule it again if it is still wanted. |
| HMC0043I | The Support Element of a Ferrite CPC started again (power restored), and the HMC activates the CPC (Automatic Activation). | |
| HMC0020E | The Web Services API did not start: its port is in use, or its certificate could not be made or read. | Free the port (or start the HMC with `--ws-api-port`), install `openssl`, or give `--ws-api-cert` and `--ws-api-key`. |

# Appendix D. Hercules extensions and patches

## Tasks that are not in the operations guides

These windows carry the yellow *Hercules extension* banner. They use facilities
Hercules has and real hardware does not.

| Task | Where | What it does |
|---|---|---|
| **DASD Shadow Files** | SE and HMC, image | Checkpoints a compressed DASD volume (Hercules `sf+`), then backs the changes out (`sf-`) or commits them, and compresses or checks the shadow files. |
| **Automatic Operator** | Operating System Messages window, image | Rules that answer operating system and Hercules messages (Hercules `hao`). |
| **Shared DASD Server** | HMC console action | Volumes the HMC keeps and serves to partitions of several CPCs. |
| **CTC Connections** | HMC console action | CTC connections between partitions of different CPCs (Hercules CTCE), carried through the SEs' links. |
| **CTC** page | Image profile | The image's CTC connections with other images of the CPC (Profile Mode). |
| **Shared port settings** | OSA Advanced Facilities, card-specific window of a shared OSD or OSE channel | The partitions on the channel's port (a host bridge), the host's address on it, and an uplink interface. |
| **Hercules** (CP Toolbox) | SE, image | Hercules commands, for System Programmer and Service Representative. |
| **Licensed mode** | Image profile, General page | Lets a partition run licensed operating systems (z/OS, z/VM, z/VSE, z/TPF): Hercules `PGMPRDOS LICENSED`. Off (restricted), Hercules stops the partition's processors when one starts. |
| System Activity **Peak** column | SE and HMC | The highest rates Hercules has seen in its current interval (`maxrates`). |
| **Storage Systems** | SE and HMC, CPC Configuration | The DS8884 storage systems the CPC is attached to: address, attachment key, FICON CHPIDs, and the volumes the CPC may use. |
| **Activate Dynamically** | IOCDS window (Input/Output Configuration), Options | Makes an IOCDS the active one while the CPC runs, attaching and detaching the devices that differ. |
| The DS8884 storage console | its own console (`storage.sh`) | Not in the HMC/SE operations guides at all: a storage system modelled on an IBM DS8884, with its own GUI and DSCLI. See the chapter *DS8884 storage system*. |

Shared I/O (the reset profile's Shared I/O page) uses Hercules' Shared Device
Server too; it stands in for what an IOCDS candidate list does on real hardware.

## What HERC-SE changes in Hercules

`build-hercules.sh` and the container's Dockerfile build SDL Hercules Hyperion with
four small patches to its shared device support, one to its CTCE devices and one
to its network interfaces.
Stock Hercules works with HERC-SE, but without these Shared I/O, the Shared DASD
Server and CTC connections are less safe.

| File | Change | Why |
|---|---|---|
| shared.c | The Shared Device Server listens on 127.0.0.1, not every interface. | Stock Hercules serves the shared DASD to anyone who can reach the port, with no password. HERC-SE warns (SE0063W, HMC0013W) when it finds a server listening on the network. |
| ckddasd.c | The device query no longer crashes for a shared CKD device whose server cannot be reached yet. | Without it, a partition activated while its shared device's server is down ends at once (rc -11). |
| shared.c | A restarted server numbers its clients from a different starting point. | Clients keep their number across reconnections; without it, after a server restart a reconnecting partition can collide with one that connected first, and its I/O fails. |
| ctcadpt.c | A CTCE device listens for the other end on 127.0.0.1, not every interface. | Stock Hercules accepts the other end of a CTC connection from anyone who can reach the port. HERC-SE warns (SE0081W) when it finds one listening on the network. |
| shared.c | A shared FBA device given as `host:port:devnum` is accepted (the check of the device number was inverted). | The DS8884 storage system's FB volumes are FBA devices on its servers, named by their volume IDs: without it, no partition could reach one. |
| tuntap.c | The wait for `hercifc` to create a network interface is retried when a signal interrupts it. | A Hercules that runs as a normal user (as in the container) sometimes failed to open an LCS or QDIO interface at activation ("Interrupted system call"). |

## Network and security summary

* The HMC reaches each SE over HTTP(S) with the SE's API token; nothing else
  connects to an SE from outside, except browsers and OSA-ICC clients.
* Shared I/O, the Shared DASD Server, CTC connections and the DS8884 storage
  system's device servers use loopback ports only. A Support Element reaches a
  storage system's volumes through an authenticated tunnel (the host
  connection's attachment key), and the storage console checks every request in
  it against the volumes that host may use.
  The HMC reaches its partitions' shared devices, and joins CTC connections between
  CPCs, through each SE's link, not a new port.
* OSA-ICC session ports accept TN3270E clients from wherever their address is
  reachable; use the session table's client addresses and IP filters.
* A shared OSA-Express channel's port is a bridge on the SE host. It reaches
  a LAN only through the uplink a system programmer names in Shared port
  settings, and the SE changes the host's network (with CAP_NET_ADMIN) only
  for its own bridges, the channel's partitions' interfaces and that uplink.
* The HMC Web Services API, when it is enabled (Customize API Settings), listens
  on HTTPS port 6794 for the users listed there and, if addresses are listed,
  only for those clients. Each API user's roles limit what it can do, as on the
  console.
