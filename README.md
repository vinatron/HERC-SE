# Hercules SE / HMC console

A Support Element (SE) and Hardware Management Console (HMC) for the
[Hercules](https://github.com/SDL-Hercules-390/hyperion) System z emulator. It has
a 1990s workplace-desktop look: gray 3D windows, notebook dialogs with tabs on the
right, and a Views / Work Area / Tasks layout.

```
 browser ──► HMC (hmc.sh, port 9960) ──API token──► SE on server A (se.sh, 9950) ──► Hercules processes (one per image)
                     │                                               
                     └──────────────API token──► SE on server B ──► Hercules processes
 browser ──► SE console directly (same interface, one CPC)
 browser, dscli ──► DS8884 storage console (storage.sh, 9970) ◄──attachment key── each SE: the CPCs' DASD
```

* **SE**: runs on the Linux server that has Hercules. It owns one **CPC**. Each
  **image** (LPAR) is its own Hercules process, built from the image's
  activation profile.
* **HMC**: runs no partitions. It connects to any number of SEs through each SE's
  API token, shows all their CPCs, and relays their status and messages live. It
  needs Hercules only for its optional Shared DASD Server, which shares volumes
  among partitions of different CPCs.
* **Storage console** (optional, a Hercules extension): a DS8884 storage system
  that holds DASD for any number of CPCs, with a Storage Management GUI and the
  DSCLI. See [DS8884 storage system](#ds8884-storage-system-hercules-extension).
  It can also be an ESS 2105 "Shark" for the S/390 era (ESS Specialist-style
  console, ESS Copy Services CLI) or a RAMAC 2 Array for the S/370 era (3270-style
  operator console, 3990 LCUs, 3380/3390 and 9336 devices): `--model`.

The [user's guide](docs/HERC-SE-Guide.pdf) (PDF) has this README with every
screenshot, a chapter on the DS8884 storage system, and a reference of every
task, console action and message.

## Install

```sh
./build-hercules.sh                 # builds Hercules into /opt/hercules
pip install -r requirements.txt     # aiohttp
```

Set `HERCULES_BIN` if Hercules is installed somewhere else. `build-hercules.sh`
(and the container's Dockerfile) patch three things in Hercules' shared device
support: the server listens on 127.0.0.1 only, a shared CKD device whose server
cannot be reached does not crash its partition, and a restarted server numbers
its clients so that partitions reconnecting to it keep their own identity. A
fourth patch makes CTCE devices ([CTC connections](#ctc-connections-hercules-ctce))
listen on 127.0.0.1 only, and a fifth lets a Hercules that runs as a normal user
create its network interfaces reliably (the wait for `hercifc` no longer fails when
a signal interrupts it). A sixth
lets a shared FBA device name a device number on its server
(`host:port:devnum`), as the DS8884 storage system's FB volumes need. The
HMC needs Hercules too if you use its [Shared DASD Server](#shared-dasd-server-hmc-hercules-extension),
and so does the [storage console](#ds8884-storage-system-hercules-extension).

Shared OSA-Express channels (IOCP Mode) join the partitions' interfaces on a
host bridge, which needs `ip` (iproute2) and the CAP_NET_ADMIN capability in
the SE. The container gives it to the SE as an ambient capability; on a host
of your own, start the SE with it (it drops the capability for the Hercules
processes it starts), for example:

```sh
sudo setpriv --reuid="$USER" --regid="$(id -g)" --init-groups \
     --inh-caps=+net_admin --ambient-caps=+net_admin ./se.sh
```

or with `AmbientCapabilities=CAP_NET_ADMIN` in a systemd unit.

## Initial setup

1. **On each Hercules server**, run `./se.sh` (options: `--port 9950`,
   `--config ~/.hmcse/se_config.json`, `--data ~/.hmcse/se_data`). On first start
   it prints a **setup key**. Open `http://server:9950/`, enter the key, and name
   the CPC (name, machine type, model, serial; the name defaults to the serial
   number, which Hercules reports as `CPUSERIAL`). Setup creates the default user
   IDs (see *User IDs and roles* below). The last page shows the SE's **API token**.
2. **On the HMC machine**, run `./hmc.sh`, open `http://hmc:9960/`, and enter the
   setup key it printed.
3. On the HMC, log on as ACSADMIN: Task List → **Object Definition → Add Object Definition** (or drag
   the *CPC Manual Definition* template from the Undefined CPCs group onto it).
   Give the SE address (`http://server:9950`) and its API token. Repeat for each SE.
   If an SE later moves or gets a new API token, select its CPC and use **Change
   Object Definition** (ACSADMIN or SERVICE; also *Change...* in Remove Object
   Definition's list). The new address must reach the same CPC, and the CPC
   stays in its groups.

   ![Change Object Definition](screenshots/53-change-object.png)
   The HMC also takes the Support Element of a **Ferrite** CPC (an S/370 emulator;
   `ferrite se`, by default `http://127.0.0.1:9950`), see [Ferrite CPCs](#ferrite-cpcs).
4. Define images on the SE or the HMC: Task List → **Operational
   Customization**, select the CPC, then **New Image Profile**. The notebook has
   pages for Processor (CPs, architecture), Storage, Load (address, load
   parameter, load during activation) and I/O (Hercules device statements).

## Using it

The workplace follows the classic style user interface of the Support Element and
HMC operations guides: Views (upper left), the work area (lower left) and the tasks
area (right), with resizable borders. The guides' tree style user interface is the
other choice (User Settings → UI Style), described [below](#tree-style-user-interface).

* **Starting tasks:** select objects (or a whole group), then double-click a task,
  select it and press Enter, drag the objects onto the task, or drag the task onto
  an object. Right-click an object for Details, Toggle lock and every task list as
  a cascaded menu; right-click an empty spot for Select all, Lock all, shortcuts to
  the views, and Style Settings.
* **Groups:** on the SE, *CPC* and *Images*; right-click an image and choose
  **CPs** to see its processors. On the HMC, *Defined CPCs*, *CPC Images*,
  *Undefined CPCs* and your own groups (Daily → Grouping). An icon for the HMC
  itself appears while it has hardware messages, for example a lost SE link.
* **Views:** Groups, Exceptions, Active Tasks, Console Actions, Task List, Books
  (this guide and the Hercules manuals, when they are installed on the server)
  and Help (double-click it, or drag it onto any icon).

| Task list | Tasks | Hercules command used |
|---|---|---|
| Daily | Activate, Reset Normal, Deactivate, Start All, Stop All, Details (HMC: also Grouping) | starts/ends Hercules (for a CPC, per its reset profile), `sysreset`, `startall`, `stopall` |
| CPC Recovery (HMC: Recovery) | Start All, Stop All, Reset Normal, Reset Clear, Load, Load from Removable Media or Server, Change Removable Media, Power-on Reset, PSW Restart, Interrupt (HMC: also the integrated consoles, Single Object Operations) | `sysclear`, `iplc`/`ipl`, `store`, `sclproot`, `restart`, `ext` |
| CPC Operational Customization | Customize Activation Profiles, New Image Profile, Logical Processor Add, Automatic Activation, Customize Scheduled Operations, Export/Import Profile Data | generates `hercules.cnf`; `maxcpu`, `engines`, `cf` |
| CPC Configuration (HMC: Configuration) | Details (SE), System I/O Configuration Analyzer, Input/Output (I/O) Configuration | `devlist` |
| CP Toolbox | Start, Stop (single CPs), Alter/Display (display, and alter storage), Store Status, PSW Restart, Interrupt, Stop on CP Address Match, Hercules Command (SE); HMC: also Dumps, for a Ferrite CPC | `cpu`, `start`, `stop`, `psw`, `gpr`, `cr`, `r`, `v`, `r addr=data`, `store`, `b`, `s-` |
| Object Definition (HMC) | Add Object Definition, Change Object Definition, Remove Object Definition | |
| Monitor | Monitors Dashboard, System Activity, Customize Activity Profiles | `qproc`, `devlist`, `maxrates` |
| Service | Backup Critical Data, Restore Critical Data (HMC console action: Backup Critical Console Data) | |

Every task list also has Hardware Messages and Operating System Messages.

* **Reset profiles and CPC activation** (SE Operations Guide, appendix A).
  Customize Activation Profiles on a CPC lists its reset and image profiles; the
  CPC's activation profile is in bold. A reset profile's Partitions page gives
  each image an order number (no number: not activated with the CPC), and its
  General page a *load delay for power sequencing* (0-59 seconds or 1-100
  minutes). Type a new name on the General page to save a copy; *Assign
  profile* makes it the CPC's activation profile. Profile names are unique
  across reset and image profiles. `DEFAULT` lists every image until it is
  customized, and cannot be deleted.
  * **Activate** on a CPC (not its images) uses the activation profile: a
    power-on reset if the CPC is not operating or was last reset with another
    profile, then the profile's partitions in order, then, after the load delay,
    the loads their image profiles ask for (*Load during activation*). If no
    power-on reset is needed, only the partitions not yet active are activated.
    **Deactivate** on a CPC ends every image.
  * **Power-on Reset** (System Programmer, Service; CPC Recovery) takes a reset
    profile and ends every image: each image is a Hercules process, and the
    image profiles stand in for the IOCDS. Activate the CPC afterwards to
    activate its partitions.
  * **Automatic Activation** (System Programmer, Service; CPC Operational
    Customization) is a CPC setting: select the CPC, then *Options > Enable
    automatic activation* (or *Disable*), and *Save*. The guide's "power is
    restored" is the SE starting: if the setting is enabled and the CPC was
    operating when the SE stopped (activated or power-on reset, and not since
    deactivated with Deactivate on the CPC), the SE activates the CPC with the
    reset profile it was last reset with, loading the images whose profiles
    say *Load during activation*. The event log and CPC Details show it.
  * **Customize Scheduled Operations** (System Programmer, Service; CPC
    Operational Customization) runs *Activate selected CPC* (with its
    activation profile or a chosen reset profile) or *Deactivate (Power off)
    selected CPC* at a set date and time, once or repeated: every few days or
    weeks, or on chosen days of the week every week or every few weeks, a
    given number of times. The window lists object, date, time, operation and
    remaining repetitions; *Options* has New, Delete and Exit, *View* has
    Schedule Details and New Time Range (show a range of dates only), and
    *Sort* sorts by date, operation or object. The SE keeps and runs the
    schedule, so it runs with no HMC connected; times are in the time zone of
    the browser that scheduled the operation. The outcome is a hardware
    message of the console (SE0040I, or SE0041E on failure); an occurrence
    missed while the SE was not running is skipped with SE0042W. The guides'
    code change, LPAR weight, time source and service data operations have
    nothing to act on here; Backup critical hard disk information makes a
    Backup Critical Data backup on the SE's hard drive.
  * **Export/Import Profile Data** (System Programmer, Service; CPC Operational
    Customization) exports the CPC's reset and image profiles, and which one
    is its activation profile, to the hard drive (saved copies on the SE,
    listed by date; the 20 newest are kept) or to removable media (a file
    downloaded by the browser), and imports them from either. An import is
    checked whole first, by the same rules as Customize Activation Profiles
    (names, processor types for this machine type, partitions, statements
    not allowed in a profile): either every profile in it is imported or
    none. Profiles in the data replace those of the same name; the others are
    kept. *Assign the activation profile* also makes the data's activation
    profile the CPC's.
* **Backup Critical Data** (System Programmer, Service; Service task list)
  backs up the critical data of the CPC's Support Element to its hard drive:
  its configuration file (users, image and reset profiles, scheduled
  operations, settings) and its OSA/SF and OSA-ICC configurations and saved
  profile data, as one `.tgz` archive. The 10 newest are kept; *Copy to Media*
  downloads one (the removable media). Media Library volumes are not critical
  data and are not included. **Backup Critical Console Data**, an HMC console
  action, does the same for the HMC's configuration (its Support Element
  definitions, users, groups and emulators). Backups can also be scheduled
  with Customize Scheduled Operations.
* **Restore Critical Data** (Service Representative only) restores a backup
  from the SE's hard drive or from removable media (an uploaded file). The
  backup must be of the same CPC, and every image must be deactivated first.
  The SE keeps its current API token, so the HMCs stay connected. A console
  whose disk was replaced is restored before it is started:
  `python3 -m hmcse.se_server --restore FILE --config ... --data ...` (or
  `hmcse.hmc_server --restore FILE --config ...`) restores and exits.

  | | |
  |---|---|
  | ![Reset profile, Partitions page](screenshots/43-reset-profile.png) | ![Power-on Reset](screenshots/44-power-on-reset.png) |
  | ![Customize Automatic Activation](screenshots/46-auto-activation.png) | ![Set up a Scheduled Operation](screenshots/47-scheduled-operations.png) |
  | ![Export/Import Profiles](screenshots/48-profile-data.png) | ![Backup Critical Data](screenshots/49-backup-critical.png) |
  | ![Restore Critical Data](screenshots/50-restore-critical.png) | |

* **Logical partition time offset** (image profile: *Clock type assignment* on
  the General page, and the Time Offset page) sets the partition's clock ahead
  of or behind the CPC's time by hours and quarter hours, written to the
  image's `hercules.cnf` as `TZOFFSET`. Hercules cannot offset the clock by
  days, so in place of the guide's days the page offers whole years
  (`YROFFSET`, a Hercules extension) in multiples of 4: Hercules 4.x sets other
  year offsets wrongly (months off ahead, a day off behind). 28 years behind
  keeps the days of the week and leap days as they are now. The offset takes
  effect at the next activation.

  ![Time Offset page](screenshots/51-time-offset.png)

* **Licensed mode** (image profile, General page; a Hercules extension). By
  default Hercules runs a partition in restricted mode (`PGMPRDOS RESTRICTED`):
  when a licensed IBM operating system (z/OS or OS/390, z/VM, z/VSE, z/TPF)
  starts, Hercules stops all its processors (HHC00131). *Licensed mode* writes
  `PGMPRDOS LICENSED` to the image's `hercules.cnf`, so that partition may run
  them; each partition has its own setting, and it takes effect at the next
  activation. Turn it on only if you hold a license to run the operating
  system on this machine. Linux and other free systems run in either mode.

* **Stop on CP Address Match** (System Programmer; CP Toolbox) stops all CPs
  of the image when a CP is about to run an instruction at a main storage
  address, with Hercules' instruction break (`b`). Hercules stops only the CP
  that reached the address, so the SE then stops the others (`stopall`), as
  the guide describes. The window shows the condition, the CP that matched,
  its instruction and PSW; Start or Start All resumes, *Reset* removes the
  condition (`s-`). A last address matches a range (a Hercules extension).
  Hercules watches instruction addresses only, not data accesses. The image's
  Details show the condition as *Test mode*.

  ![Stop on CP Address Match](screenshots/52-address-match.png)

* **Load** has the guide's *Store status* option (Normal load only: Hercules
  `store` before the `ipl`) and a *Time-out value* of 60-600 seconds, also on the
  Load page of the image profile. The load ends when the processor leaves the IPL
  sequence: once Hercules reports that it is running instructions and is not in a
  wait state. It fails if Hercules reports an error, the processor enters a
  disabled wait or a check-stop, or the time-out passes; the window shows the
  result and Hardware Messages records it (SE0030I / SE0031E).
* **Processor types.** As in the SE guide (appendix A), an image profile gives the
  partition a *Mode* (General page) and, on the Processor page, an initial and a
  reserved number of each processor type the mode allows:

  | Mode | Processor types |
  |---|---|
  | ESA/390 | CP, zAAP, zIIP (zAAPs and zIIPs need an initial CP) |
  | ESA/390 TPF | CP |
  | Coupling facility | CP, ICF |
  | LINUX Only | CP or IFL (not both) |
  | z/VM | CP, zAAP, zIIP, IFL, ICF |

  zAAPs are offered only on machine types that had them (up to the zEC12 and
  zBC12, types 2094-2828); a 3906 has none. Up to 64 processors in all. The
  profile becomes Hercules' `ENGINES` statement (CP, AP, IP, IL, CF), with the
  initial processors at the first CPU addresses. A processor is named by its
  type and address, as Hercules names it: IP02 is a zIIP at address 2, and its
  Details show the type. Image details, CPC details, System Information and the
  Monitors Dashboard show the processors by type. Older profiles are read as
  general CPs in ESA/390 mode.
* **Logical Processor Add** (System Programmer; Operational Customization) shows an
  image's running and profile numbers of initial and reserved processors of each
  type, and takes new ones, which may only go up. *Change Running System* raises
  Hercules' `maxcpu`, gives the reserved CPU addresses their types (`engines`)
  and configures the new initial ones online (`cpu nn cf on`), without
  reactivating; processors already online keep their address and type. Hercules
  changes `maxcpu` only while all the image's CPs are stopped, so on a running
  system use Stop All first (the task says so). *Save to Profiles* writes the
  numbers to the image profile; *Save and Change* does both.
* **Monitors Dashboard** (everyone; Monitor) shows each active image's processor
  use and channel activity as bars, with **System Activity** under it. System
  Activity has a summary view (processors, channels, or both, by CPC or by image)
  and an Activity Details notebook with a Processors page and a Channels page.
  Hercules does not measure channel busy time, so channel activity is the I/O
  rate (I/O operations per second, from `devlist`) against the highest rate seen.
  The details also show each partition's peak MIPS and I/O rate, from Hercules'
  own `maxrates` (the highest it observed in its current reporting interval).
* **Customize Activity Profiles** (Monitor; viewing is open to everyone who can
  use System Activity, changing takes Customize Activation Profiles) keeps the
  CPC's system activity profiles. A profile chooses which partitions System
  Activity shows (none checked: all), whether it lists their logical processors,
  which channel paths it shows (none checked: all), and the processor (%) and
  channel (SIO/s) thresholds above which a bar turns orange. DEFAULT cannot be
  deleted; the assigned profile is the one System Activity opens with, and its
  Activity profile list switches to any other. Export/Import Profile Data and
  Backup Critical Data include them.

| | |
|---|---|
| ![Load with store status and time-out](screenshots/37-load.png) | ![Logical Processor Add](screenshots/38-lp-add.png) |
| ![Processor types in the image profile](screenshots/45-processor-types.png) | |
| ![Monitors Dashboard](screenshots/40-monitors-dashboard.png) | ![System Activity](screenshots/41-system-activity.png) |
| ![System Activity details with an activity profile](screenshots/72-activity-details.png) | ![Customize Activity Profiles](screenshots/73-activity-profiles.png) |

* **Integrated 3270 Console** and **Integrated ASCII Console** (HMC only, in the
  Recovery task list): one console of each kind per image. The browser connects to
  the HMC, the HMC to the image's SE, and the SE to the image's Hercules console
  port, which listens only on 127.0.0.1. The SE accepts these sessions only from an
  HMC holding its API token. As the Operations Guide says, the window stays blank
  (the 3270 status line shows X SYSTEM) until the operating system writes to it:
  Hercules' own logo screen and greeting lines are not shown.
  * 3270: the integrated 3270 console interface (SCLP 3270), Hercules' SYSG
    device: a 3278 model 2 (24 x 80) display. The image needs a SYSG device
    (`0FFF SYSG`; one per image); channel-attached 3270s are not used, as on the
    HMC (they are reached with an OSC channel instead). The operating system
    must support the interface (Linux: the `3270` driver's SCLP console). Keys:
    F1-F12 = PF1-12, Shift+F1-F12 = PF13-24, Page Up/Down = PA1/PA2, Shift+Esc
    or Pause = Clear, Esc = Reset, End = Erase EOF, or use the on-screen keypad.
  * ASCII: the integrated ASCII console interface (SCLP ASCII, VT220), here a
    SYSC device. Hercules does not provide one yet (its SCLP VT220 code is a
    stub), so the task uses a 3215 or 1052 device as a line-mode terminal in its
    place and says so in its status line: the one named on the profile's I/O page,
    or the first. Devices defined as `3215-C` or `1052-C` belong to the Hercules
    panel and can't be used here. A SYSC device that Hercules lists is used first.
* **Configure 3270 Emulators** (HMC console action, System Programmer): as in
  the *HMC Operations Guide* (SC28-6919), a list of host TCP/IP addresses (or
  host names) and TCP ports, with Add, Delete and Start; OK saves it. Start opens
  a 3270 emulator session to the selected host; sessions marked *Start
  automatically* open when the HMC workplace starts (once per logon). The HMC is
  the TN3270 client (a 3278 model 2) and the browser shows the screen, as for the
  integrated 3270 console. Only the configured addresses can be reached. A real
  HMC allows this task only at the console itself, not remotely; here every
  session is through a browser, so it is allowed to the System Programmer.

  ![3270 emulator session](screenshots/36-3270-emulator.png)

* **Operating System Messages** is the SCLP console (Linux `ttysclp0`). Commands
  are sent as SCP commands; tick *Priority* for priority messages.
* **Automatic Operator** (*Automatic Operator...* in Operating System Messages; a
  Hercules extension, not a task of the guides) keeps rules that answer the
  image's messages, operating system console output included, with Hercules'
  `hao`. A rule has a regular expression to match and an answer: a reply to the
  operating system (an SCP command), a priority message, or a Hercules command;
  `$1`-`$9` in the answer stand for the expression's groups (e.g. match
  `^IEE800D REPLY ([0-9]+)`, reply `R $1,U`). Every enabled rule that matches
  answers, in order; the Hits column counts the matches, and Hardware Messages
  shows each one (HHC00081I). Paste a message into *Test* to see which rules
  would answer it. The rules are kept in the image profile (so Export/Import
  Profile Data and backups keep them) and given to Hercules when the image is
  activated, or at once when they are saved while it is active; a rule Hercules
  refuses is reported as SE0070W. Hercules uses POSIX extended expressions: the
  SE turns `\d` and `\D` into `[0-9]` and `[^0-9]` for it. Everyone who can read
  the messages can see the rules; System Programmer and Service change them.

  ![Automatic Operator](screenshots/75-automatic-operator.png)

* **Status:** each object's acceptable statuses are set on the Acceptable Status
  page of its Details (default: Operating; *Save as default* applies to every
  object of that type). The Views area turns red when an object goes to an
  unacceptable status, and green again once you open the Exceptions view; the
  Exceptions icon stays red until the exceptions clear. An object's icon shows
  its status colour, blue for hardware messages and cyan for operating system
  messages (top and bottom halves when both). The message tasks flash.
* **Object locking:** lock an object (Toggle lock, Lock all, or Lock out
  disruptive tasks in its Details) to stop Activate, Deactivate, Load, the
  resets, PSW Restart and Stop being performed on it. Console Actions → Support
  Element (or Hardware Management Console) Settings → Object Locking Settings can
  lock everything automatically and relock after each task.
* **User Settings** (Console Actions): UI style (tree or classic), single object
  selection (on by default), hover help, console actions order, and the status
  colours or gray patterns. Settings and locks are kept for each user.
* **Users and Tasks** (Console Actions, all users) lists the users logged on
  to the console: roles, logon time, last activity, address, and the task
  windows each has open. *Log Off* ends a session: your own, or anyone's for
  the Access Administrator.
* **Create Welcome Text** (Console Actions, Access Administrator): a message
  and a classification label (for example *INTERNAL USE ONLY*) shown on the
  logon window, the label at its top and bottom.
* **Password Profiles** (Console Actions, Access Administrator): the password
  rules assigned to user IDs in User Profiles: minimum and maximum length,
  digits, special characters and upper- and lowercase letters required, the
  most repeated characters in a row, previous passwords not to reuse, and
  expiration in days. Three rules are predefined, *basic* (6 characters, no
  expiry; the default for new user IDs), *standard* and *strict* (the guide
  names them but does not give their values; these are HERC-SE's). Copy one
  under a new name to make your own; *Verify* checks a password against the
  properties shown. A password is checked against its user's rule when it is
  set or changed; an expired password must be changed at the logon window. The
  five default user IDs are exempt (their passwords need 6 characters).

* **Console Messenger** (Console Actions, all users): chat with another user
  logged on to the same console (a chat window opens on both sides), or
  broadcast a message to everyone logged on to it. Chat messages go only to
  the two users' browsers; nothing is kept, and messages stay on the console
  they were sent on (an HMC does not pass on its SEs' messages).
* **View Console Information** (Console Actions, all users): the console's
  name, type and HERC-SE code level, its host, Python and aiohttp versions and
  start time; on the SE also its CPC's machine type, model and serial number
  and the Hercules build, and on the HMC the Support Elements it manages with
  their status and code level.
* **Network Diagnostic Information** (Console Actions, all users): ping
  another host from the console, and see the console's network interfaces and
  addresses, routing table, ARP cache and TCP connections, read from Linux's
  `/proc/net` (no network tools need to be installed). Ping uses the host's
  `ping` command; give a TCP port, or have no `ping` installed, and it times
  four TCP connections to that port (80 by default) instead.
* **View Security Logs** (Console Actions, System Programmer, Access
  Administrator and Service Representative): logons, failed logons, logoffs,
  user profile and password changes, refused requests (a task the user is not
  authorized for, or an API request with a wrong SE API token, recorded once a
  minute for each address) and security settings, with the address each came
  from. Show one kind, or find a user, address or text. The log is kept in
  `<config>-security.log` beside the console's configuration file (for example
  `~/.hmcse/se_config-security.log`), so it outlives a restart; at 1 MB it is
  moved to `.1` and a new one started. It is not part of a backup, and a
  restore leaves it as it is.
* **Tip of the Day** (Console Actions, all users): a tip about the console
  when you log on (a different one each day), with Previous and Next Tip.
  Clear *Show tips at logon* to stop it; it is kept with your user settings.
* **What's New** (Console Actions, all users): the changes in this console's
  version, from `CHANGES.md`.

  | | |
  |---|---|
  | ![Users and Tasks](screenshots/54-users-tasks.png) | ![Welcome text on the logon window](screenshots/55-welcome-text.png) |
  | ![Console Messenger](screenshots/56-console-messenger.png) | ![View Console Information](screenshots/57-console-info.png) |
  | ![Network Diagnostic Information](screenshots/58-network-diag.png) | ![View Security Logs](screenshots/59-security-logs.png) |
  | ![Tip of the Day](screenshots/60-tip-of-the-day.png) | ![What's New](screenshots/61-whats-new.png) |
  | ![Password Profiles](screenshots/64-password-profiles.png) | |

* You cannot log off while task windows are open. Closing the workplace window
  logs off too, back to the logon window.
* **Window List** (Ctrl+Esc, or Window List on any window's system menu), as on
  OS/2: every open window, including minimized (hidden) ones and windows behind
  the workplace. Double-click or Enter shows a window; right-click for Show, Hide,
  Close, Tile and Cascade. (On Windows, Ctrl+Esc opens the Start menu instead, so
  use the system menu.)
* **Single Object Operations** (HMC, Recovery task list or a CPC's right-click
  menu): opens the selected CPC's Support Element workplace in a window on the
  HMC. The HMC opens the session on the SE with the SE's API token, as your HMC
  user and with your HMC user roles, so no SE password is needed and the browser only
  talks to the HMC. Logoff in that window ends the session.

### Tree style user interface

User Settings → UI Style → *Tree style* switches your workplace to the tree style
of the operations guides; switch back the same way. Both styles use the same
tasks, task windows, selections, locks and settings.

As on a real console, the Access Administrator decides: **Console Default User
Settings** (Console Actions, or SE/HMC Management in the tree style), UI Style page,
sets the console's default style (classic unless changed) and *Allow user to change
the UI style*. When users may not change it, User Settings has no UI Style page and
everyone gets the default. The change reaches users who are logged on at once.

![Console Default User Settings: UI Style](screenshots/93-console-default-settings.png)

Its **I/O Menus** page decides which ways of giving partitions DASD and tapes
the console's menus show: the central storage subsystems (Storage Systems,
Tape Libraries) and the original, distributed menus (Media Library, Shared I/O
and the HMC's Shared DASD Server). *Distributed*, *Central subsystems* and
*Both* set them in one click. Hiding a menu only hides it, for every user of the
console: what is defined keeps working, and at least one way of giving DASD
stays in the menus.

* **Task bar** (top): a button for each open task window, then your user ID
  (User Settings), Help and Logoff.
* **Navigation pane** (left): *Welcome* (version, What's New, the library);
  *System Management* on the SE or *Systems Management* on the HMC, with each CPC
  and its *Processors*, *Channels* and *Partitions* (on the HMC under *Systems*,
  with *Custom Groups* and, for the Access Administrator, *Unmanaged Resources*);
  *SE Management* or *HMC Management* and *Service Management*, the console
  actions by category (View: Categorized or Alphabetical, Detail, Icon or Tile);
  and *Tasks Index*, every task you may perform with the objects it is permitted
  on, how often you have opened it and its description. A task opened from the
  Tasks Index asks for its targets. The toolbar goes back and forward, returns to
  your home page or sets it, and expands or collapses every node; the « bar hides
  the pane.
* **Status bar** (under the navigation pane): green or red as the Views area is,
  with the Exceptions, Hardware Messages and Operating System Messages indicators
  while there are any, and Status Overview. Each shows its objects in the work pane.
* **Work pane** (right): a breadcrumb trail, resource tabs (for a CPC:
  Partitions, Processors and Channels; on the HMC's Systems Management: Systems
  and Images) and a table: Select column, the name (click for Details; + and −
  show a CPC's partitions; » or right-click for Details, Toggle Lock and the task
  groups), status with the hardware and operating system message indicators, and
  the object's properties. Click a heading to sort, type in *Filter* to filter,
  Select All and Deselect All (with multiple selection), the Tasks menu, and
  Export Data to a CSV file.
* **Tasks pad** (under the table): the task groups (the classic task lists) with
  the tasks for the selected objects, or for the object selected in the navigation
  pane. Its title bar expands or collapses the groups, opens its settings (number
  of columns, expand groups by default, sort tasks alphabetically, position it
  vertically) and closes it; User Settings → UI Style shows it again.

Not included: the Topology tab, custom table views (Manage Views) and dragging
columns.

| | |
|---|---|
| ![Tree style: Systems Management on the HMC](screenshots/86-tree-systems.png) | ![Tree style: a CPC's partitions on the SE](screenshots/87-tree-partitions.png) |
| ![Tree style: Tasks Index](screenshots/88-tree-tasks-index.png) | |

### HMC Web Services API

The HMC serves the **Web Services API** of the *Hardware Management Console Web
Services API* reference (HMC 2.14.1, API version 2.37) for its CPCs, which run in
classic (PR/SM) mode, so programs and tools written for an HMC can manage them.
It is off until **Customize API Settings** (HMC console action, System Programmer
or Access Administrator) enables it:

* **Web Services:** enable it. It listens on HTTPS port 6794, as an HMC does
  (`--ws-api-port` changes it). Without `--ws-api-cert` and `--ws-api-key`, the
  HMC makes a self-signed certificate next to its configuration file (this needs
  `openssl`), so clients must trust it or skip verification.
* **Connections:** any address, or only the addresses and networks listed.
* **User Access:** the users allowed to log on to the API. What each may do is
  set by its user roles, as for the console's tasks; others get 403, reason 1.

What it provides:

| Area | Operations |
|---|---|
| General | Query API Version, Logon, Logoff, Get Notification Topics, Query Job Status, Delete Completed Job Status |
| Console | Get Console Properties, List Permitted Logical Partitions, hardware messages |
| CPC | List CPC Objects, Get CPC Properties, Activate CPC (with a reset profile), Deactivate CPC; list and get reset, image and load activation profiles |
| Logical partition | List Logical Partitions of CPC, Get Logical Partition Properties, Activate, Deactivate, Load, Start, Stop, Reset Normal, Reset Clear, PSW Restart, Send OS Command, List OS Messages, hardware messages |

It follows the reference's conventions: the `X-API-Session` header, JSON bodies
checked field by field, the standard error body (`http-status`, `reason`,
`message`, `request-method`, `request-uri`), and long operations returning a job
(`202` with `job-uri`) that Query Job Status reports on. The operations that need
`force` on an operating partition (Deactivate, Load, the resets) fail their job
with 500, reason 263 without it, as on an HMC. Object ids are UUIDs that stay the
same across restarts.

For example, with IBM's Python client `zhmcclient`:

```python
import zhmcclient
session = zhmcclient.Session("hmc.example", "SYSPROG", "PASSWORD", verify_cert=False)
cpc = zhmcclient.Client(session).cpcs.find(name="03E5DE")
lpar = cpc.lpars.find(name="TEST02")
lpar.activate(wait_for_completion=True)
lpar.load(load_address="0A80", wait_for_completion=True)
```

Not provided: JMS notifications (the topic names are returned, but there is no
message broker), the metrics and inventory services, changing properties and
profiles, DPM, ensembles, zBX, and the console's user management. Partitions
report no operating system name, type or level, and Load needs a load address
(the HMC does not keep the last one used).

![Customize API Settings](screenshots/94-customize-api-settings.png)

## Ferrite CPCs

An HMC can manage CPCs of Ferrite, an S/370 emulator with a Support Element of its
own, beside those of HERC-SE. Add Object Definition recognizes a Ferrite SE by its
address. The HMC translates its tasks to Ferrite's SE API (`/api/v1`).

* **The CPC** runs in basic mode: it has one image, named as the CPC, and Activate
  and Deactivate of the image are those of the CPC. Deactivate and Power-on Reset
  end a running system after the HMC's own confirmation.
* **Available**: Activate, Deactivate, Power-on Reset, Load, Start / Stop (All and
  one CP), PSW Restart, Interrupt, Reset Normal / Clear, Store Status, Details,
  System Information, Hardware Messages, MIPS, Channel Problem Determination, System
  I/O Configuration Analyzer, and the tasks below. The HMC's **CP Toolbox** list has
  the tasks of a CPC's CP Toolbox, as a Ferrite SE has no workplace of its own.
* **Alter/Display** displays the PSW, the registers and storage, and alters storage
  (real or virtual addresses, up to 4096 bytes): the Ferrite SE alters it while every
  CP is stopped.
* **Stop on CP Address Match** sets an address compare of the SE that stops every CP
  when a CP runs an instruction at the address, or fetches or stores there (the
  window's Reference). It compares one address, not a range. The SE keeps several
  compares: setting another address replaces only the HMC's own, and Reset deletes
  only that one, so compares set at the CPC's console or with `ferritectl` stay. The
  image's details show the match.
* **Dumps** (CP Toolbox): the image's storage, storage keys and CPUs (and the compare
  trace) written to a dump that the SE keeps in the CPC's `dumps/`, as a running
  system goes on; the dumps listed, with those of a disabled wait, and their parts
  downloaded.
* **Input/Output (I/O) Configuration** (the HMC's Configuration list) has the CPC's
  IOCDS slots (A0-A3 and those its directory names): open, import, export and save
  a slot's IOCP source, Check it, Build Data Set (with the IOCP messages by line),
  Copy Configuration, Erase Data Set, write protection, and the channel paths,
  devices and image an IOCDS defines. A power-on reset uses the slot its reset
  profile names. The Ferrite SE checks a slot's saved source, so save the statements
  before Check; it keeps a source file once saved.
* **Customize Scheduled Operations** and **Automatic Activation**: a Ferrite SE has
  neither, so the HMC keeps and runs them, in `ferrite/` beside its configuration.
  Activate, Deactivate and Backup Critical Data run at their time while the HMC runs
  (an occurrence missed while it did not, or had no connection to the SE, is said
  with HMC0042W). With Automatic Activation, a new run of the SE (its power
  restored) with the CPC powered off is activated by the HMC (HMC0043I), with the
  reset profile it was last activated with, if it was operating when the SE ended.
* **Media Library** shows the files of the CPC's directory, and of the SE's shared
  library as `shared:...`; upload, download, delete, new disk volumes and new tapes.
  It needs an SE that was started with the full path of the CPC's directory: one
  started as `ferrite se .` cannot list its files (0.9.0-beta.3).
* **Mount Media** mounts tapes (option `ro`) and card decks (`binary`, `noeof`) on the
  running CPC. The file of a disk is in the CPC's device map (`emio.toml`), which is
  read at a power-on reset.
* **Customize Activation Profiles** has the CPC's reset profiles (the IOCDS, and the
  load profile that Activate loads with) and load profiles. *Save these values* in the
  Load window changes the load profile in use. A power-on reset alone does not load:
  use Activate, or Load afterwards.
* **Export/Import Profile Data** and **Backup / Restore Critical Data** (the
  configuration, device map, IOCP source files, profiles and settings; not the disk
  and tape images). A Ferrite SE keeps no such copies, so the HMC does, in `ferrite/`
  beside its configuration, per object definition. Restore needs a deactivated CPC,
  and keeps profiles that are not in the backup.
* **Operating System Messages** and the **Integrated ASCII Console** are the CPC's
  integrated 3215 console. The **Integrated 3270 Console** is a session with the
  CPC's TN3270 server, through the SE.
* **Load** with the load profile's own address loads by that profile, with its
  script; another address loads from that device. An S/370 has no load parameter.
* **Not available**, and dimmed for a Ferrite CPC: tasks that an S/370 in basic mode or
  Ferrite does not have (image profiles, Logical Processor Add, OSA, Load from
  Removable Media, Single Object Operations, the storage and tape subsystems,
  activity profiles, Activate Dynamically and the IOCDS's device map), and those the
  Ferrite SE has no function for yet: Configure Channel Path On/Off (it cannot vary
  a channel path) and DASD Shadow Files (its disks' shadow files are in the device
  map, `emio.toml`, read at a power-on reset; it adds, merges and removes none while
  the CPC runs). Processor and channel activity are not measured. Dumps are a task
  of a Ferrite SE only.
* **API token**: a Ferrite SE makes its token at its first start and keeps it in the
  file `se.token` of the CPC's directory. `ferrite se --new-token` replaces it; give
  the HMC the new one with Change Object Definition. A Ferrite version without
  tokens is open to whoever reaches its port: leave the API token blank.
* A Ferrite SE listens on the loopback address unless its `cpc.toml` says otherwise,
  and has no TLS. For an SE on another host, use an SSH port forward
  (`ssh -N -L 19950:127.0.0.1:9950 user@host`).

`examples/ferrite-test/e2e.py` tests the HMC with a Ferrite SE. It activates, loads
and deactivates the CPC, so give it one made for tests: it also alters storage (the
bytes that were there), stops the CPs on an address match, takes a dump, and builds
and erases IOCDS slots A2 and A3, whose source files it leaves in the CPC's
`iocds/`. Set `FERRITE_SE_TOKEN` to the SE's API token. It was run with Ferrite
0.9.0-beta.3 (SE API 1.0.0-draft.13) and MVS/CE 4.1.2 (`ferrite cpc new MVSCE --from mvsce`).
`tests/test_ferrite_tasks.py` tests the same tasks in the fast tier, against a
stand-in SE (`tests/ferrite_fake.py`).

## User IDs and roles

As in the operations guides (Appendix A, *Tasks and default user IDs*), first-run
setup creates five default user IDs, each with the user role of the same name:

| User ID | Password | User role | Can do |
|---|---|---|---|
| OPERATOR | PASSWORD | Operator | Messages, Activate, Deactivate, Reset Normal/Clear, Load, Mount Media, Storage Information, integrated consoles, view activation profiles |
| ADVANCED | PASSWORD | Advanced Operator | Operator tasks, plus Start/Stop All, PSW Restart, Interrupt, CP Start/Stop, Object Locking Settings |
| SYSPROG | PASSWORD | System Programmer | Advanced Operator tasks, plus Customize/Delete Activation Profiles (with the partition time offset), Media Library, Store Status, Power-on Reset, Automatic Activation, Customize Scheduled Operations, Export/Import Profile Data, Backup Critical Data (and Console Data, HMC), Alter/Display, Stop on CP Address Match, Logical Processor Add, Load from Removable Media or Server, Change Removable Media, System I/O Configuration Analyzer, Hercules commands, OSA Advanced Facilities (with OSA/SF and OSA-ICC), Grouping, SE API token, View Security Logs, Configure 3270 Emulators (HMC) |
| ACSADMIN | PASSWORD | Access Administrator | User Profiles, Password Profiles, Create Welcome Text, View Security Logs, Add/Change/Remove Object Definition, Grouping, SE API token. It cannot operate the hardware. |
| SERVICE | SERVMODE | Service Representative | Hardware tasks as the system programmer, except customizing profiles and Grouping; Add and Change Object Definition, Restore Critical Data, View Security Logs |

Everyone can view messages, details, console events and System Activity, use
Single Object Operations, User Settings and Change Password. Letter case is not
significant in the default user IDs or their default passwords. To set your own
password for all five at setup, enter one on the setup page; change them later with
**Change Password** (each user) or **User Profiles** (ACSADMIN), where a user can
be given several roles. Tasks a user's roles do not allow are not shown in the
task lists, and the servers refuse them.

Consoles set up by an earlier version keep their users: an `admin` user becomes an
Access Administrator, so log on as it and use User Profiles to define a System
Programmer to operate the hardware.

## Channels and hardware

* **CHPIDs** (right-click an image > CHPIDs): the image's channel paths, labelled
  CSS.CHPID (`0.05`). Hercules puts each device on the channel path of its device
  number's high byte, so device 0580 is on CHPID 05. A path's status is Operating,
  Stopped (configured off) or Not activated, with the usual exception colours and
  Acceptable Status.
* **CHPID Operations** task list:
  * **Configure Channel Path On/Off** (Advanced Operator, System Programmer): select
    paths, Toggle, Apply. Off detaches the path's devices from the image; on attaches
    them again from the profile, with any media mounted since. The operating system
    is told of both, as for a real channel path. It is a disruptive task, so object
    locks apply.
  * **Channel Problem Determination**: the devices on a path with their status,
    mounted media, I/O count and Hercules' own device information.
* **OSA channels.** Hercules emulates the OSA-Express in two modes. A QETH device
  group is an OSD channel (QDIO), e.g. `0400.3 QETH chpid F0 ifname qeth0`; an LCS
  device group is an OSE channel (non-QDIO), e.g. `0E20.2 LCS -n /dev/net/tun
  192.168.201.2`. **Add Device** on a profile's I/O page writes either. The host
  needs `/dev/net/tun` and the right to create tap interfaces.
  * **OSA Advanced Facilities** (System Programmer, Service; Operational
    Customization or CHPID Operations, or the Advanced Facilities button in a
    channel path's Details). The windows follow *Open Systems Adapter/Support
    Facility on the Hardware Management Console* (SC14-7580) and the
    OSA-Express Implementation Guide (SG24-5948); see
    [docs/REFERENCES.md](docs/REFERENCES.md). Channels that are not online are
    reported first; then "Select a channel ID and click OK" lists the others.
    The Advanced Facilities window has:
    * View code level.
    * Card trace/log/dump facilities: Display or alter trace mask (Hercules
      `qeth`/`ctc debug`, records in Hardware Messages) and Read trace buffer,
      which collects the records in a file on the SE. Read log buffer and Read
      MIB buffer are greyed out.
    * Card specific advanced facilities: Query port status, View port
      parameters, Display or alter MAC address, Enable or disable ports (detaches
      or re-attaches the card's devices), Run port diagnostics (on a disabled
      port), Display OAT entries and, for an OSE channel, Set card mode and the
      OSA/SF functions below. Debug utilities is greyed out.
    * Reset to defaults: removes the MAC address, card mode and OAT set here.

    The MAC address is kept in the device statement and used from the next
    activation, or after Configure Channel Path Off and On.
  * **OSA/SF** is part of the card specific facilities of an OSE channel, as on
    the HMC; it configures the OSA Address Table (OAT):
    * Panel configuration options: Edit OAT entries (one row per unit address;
      Select Action edits a row as a TCP/IP entry, which takes an even/odd pair,
      default entry indicator and up to eight home IP addresses, or as an SNA
      entry), Edit SNA timers, Validate panel values and Display validate panel
      errors.
    * Manual configuration options: import, export, create, edit and validate
      the configuration source file in the manual's format (`<OSE>`,
      `<OSE_PORTn>`, `<OAT_TABLE>`, `<CSS_IID>`, `<OATENTRY>`). Validation puts its
      messages in the file before the statements they are about; codes 1-999 are
      warnings and 1000 and up errors, with the manual's numbers and texts.
      `HERCULES_ROUTE= <net> <mask>` in a port section adds a route for Hercules'
      host interface.
    * Activate configuration loads the last validated configuration: it writes
      `<data>/oat/<image>-<chpid>.oat`, points the LCS statement's `-o` option at
      it and restarts the card. Display activate configuration errors shows what
      Hercules reported. Every device of the channel must be in exactly one entry
      (code 3990): Hercules does not start the card otherwise.

    An OSD channel builds its OAT as the operating system registers addresses,
    so Display OAT entries shows those (QDIO CONTROL and QDIO DATA) and they
    cannot be edited.

    | | |
    |---|---|
    | ![Card specific advanced facilities](screenshots/27-osa-advanced-facilities.png) | ![Edit OAT entry (as TCP/IP)](screenshots/28-osa-sf.png) |
    | ![Source file with validation messages](screenshots/29-osa-sf-source-file.png) | |

* **OSC channels (OSA-ICC).** A channel path whose devices are all 3270 displays
  and 3287 printers (`0700.2 3270`, `0702 3287`) is an OSC channel: the OSA-ICC
  console controller, a TN3270E server. The Support Element is the card: while the
  image is active and the channel online, it listens on each configured physical
  port (host IP address and TCP port, which must be an address of the SE's host)
  for TN3270E (RFC 2355) clients, and plain TN3270 ones. A client is given a
  session of the session table by the guide's rules: with an LU name, the first
  available session with that LU name (and, if the session has a client IP
  address, a matching address under its IP filter); without one, the first
  available session with no LU name whose client IP matches. The session is
  relayed to its device on Hercules' console port, which listens only on the
  loopback interface. The windows follow the *OSA-Express3 Integrated Console
  Controller Dual-Port User's Guide* (SA23-2266-02):
  * Advanced Facilities, as for OSA (Card trace sets Hercules' device trace,
    `t+`/`t-`, on the channel's devices); Card specific advanced facilities has
    View port parameters, Run port diagnostics (drops the port's sessions) and
    Set card mode for physical port 0 or 1; Display client connections (status,
    port, client address, TCP port, socket, connect rule, logo); Display active
    sessions and server configuration; Panel configuration options; Manual
    configuration options; Activate configuration; Display activate
    configuration errors; and Debug utilities.
  * Panel configuration options: Edit sessions configuration (the 120 sessions;
    Change opens Edit Session Configuration: CSS, MIFID, device, LU name, client
    IP and filter, session type, defer host disconnect, response mode, read
    timeout; Delete Session), Edit server configuration (two physical ports and
    the default gateway), Validate panel values and Display validate panel errors.
  * Manual configuration options: import, export, edit and validate the source
    file (`<OSC_SERVER>`, `<OSC_PHYSICAL_PORTn>`, `<CONFIG_SESSION>`,
    `<SESSIONn>`; tags may be shortened to four characters). Validation stops at
    the first error and puts `// @@@ error:` and `// @@@ warning:` comments in the
    file, with the guide's codes and texts.
  * A session's partition is its CSS (0) and MIFID (the image's LPAR number); its
    device must be on the channel, otherwise it is in Definition Error state
    (warnings 506, 507 and 509). The guide's connection rules for LU names and
    IP addresses are errors 1221-1225.
  * The card shows the OSA-ICC logo (server, session, partition, device, LU name
    and processor) instead of Hercules' own; Logo controls turns it off per
    session. Defer host disconnect keeps a session's device when its client
    leaves, shows it as DHD pending, and replays the screen to the client that
    reconnects. Response mode and read timeout are kept and shown, not enforced.
    Drop session ends a session; Query command answers `arp`, `route`,
    `sessions` and `server`; Ping needs `ping` on the SE's host; Trace route is
    greyed out.
  * A channel never configured here has no server and no sessions, as a new card.
    The integrated 3270 console (HMC) uses the image's SYSG device, never an OSC
    channel's devices.

  | | |
  |---|---|
  | ![OSC card specific advanced facilities](screenshots/30-osc-advanced-facilities.png) | ![Display client connections](screenshots/31-osc-client-connections.png) |
  | ![Edit session configuration](screenshots/32-osc-edit-session.png) | ![OSA-ICC source file](screenshots/33-osc-source-file.png) |

* **OSC channels in 3215 mode (OSA-ICC 3215 support).** A channel path of 3215
  consoles that the activation profile names under *OSA-ICC 3215 channels* (on
  the I/O page; CHPARM=40 on a real machine) is an OSC channel in 3215 mode, for
  the z/TPF master console. A 3215 on a channel that is not named there (such as
  `0009 3215`) stays an ordinary console, and 3215s do not mix with 3270s on one
  OSC channel. The windows follow *Open Systems Adapter-Express Integrated
  Console Controller 3215 Support* (SA23-2247-00):
  * The card has one physical port (Set card mode shows port identifier 0, "not
    used"); its Lan port type is "OSC-ICC 3215 for TPF". Display client
    connections shows session index, status (Available, Connected, Active,
    Definition error), MAC, client IP, port, socket and connect rule.
  * Up to 32 sessions, each with CSS, MIFID, device, a session name (1-25
    characters, unique), an optional client IP address and an attention delay
    timer (3-60 seconds). The server configuration has server name, host IP
    address, TCP port, default gateway, subnet mask, session reconnect time
    (0-86400 seconds), Telnet non-operational time interval (0-180 seconds),
    frame type and MTU (default 576).
  * The source file has the server tags directly in `<OSC_SERVER>`
    (`SESSION_RECONNECTION_TIMEOUT=`, `TELNET_NOOP_TIME_INTERVAL=`, ...) and
    `SESSION_NAME=` and `ATTN_DELAY=` in each `<SESSIONn>`; validation uses the
    guide's codes (1240-1281 among them).
  * A client (any telnet client) is sent `OSAC1002I Send Session Name +`, answers
    with a session name, gets `OSAC1001I connected to OSA-ICC ...` and is relayed
    to the session's 3215. Otherwise the card sends OSAC2001E (bad syntax), 2002E
    (IP not matching), 2003E (name not defined), 2004E (no name in 60 seconds),
    2005E (name in use) or 2010E (definition error) and disconnects; 2011E when
    the card is reset. A session stays on its device for the session reconnect
    time after its client leaves; the card sends a Telnet NOP every Telnet
    non-operational interval. The attention delay timer is kept and shown.
    Debug utilities: Ping, Trace route (greyed out), Drop session.
  * The integrated ASCII console never uses an OSA-ICC 3215 channel's devices.

  | | |
  |---|---|
  | ![3215 mode: Display client connections](screenshots/34-osc3215-client-connections.png) | ![3215 mode: Edit session configuration](screenshots/35-osc3215-edit-session.png) |

* **Shared OSC channels (IOCP Mode).** In IOCP Mode, an OSC channel path that
  more than one partition of its channel subsystem can use (`CHPID PATH=(CSS(0),E0),SHARED,TYPE=OSC`
  with two or more partitions in its access or candidate list) is one OSA-ICC
  card for the CPC, as on a real machine, in 3270 or 3215 mode:
  * There is one configuration for the channel: one server (one TCP port per
    physical port) and one session table. OSA Advanced Facilities opens the
    same configuration from any of the sharing partitions, and Activate
    configuration from any of them restarts the card for all.
  * Each session names its partition with its CSS and MIFID: the MIF image ID
    the IOCDS's RESOURCE statement gives the partition (or, without one, its
    partition number). A session for a partition that cannot use the channel
    is in Definition Error (message 507), and one for a device that partition
    does not have on the channel too (509). Edit sessions configuration lists
    the sharing partitions and their devices; Display client connections adds
    a Partition column.
  * The card listens while at least one of the partitions is active with the
    channel online. A client is relayed to the device of the partition its
    session names; a session whose partition is not active cannot be taken.
    Deactivating a partition, or configuring the channel off in it, ends its
    sessions only; the others go on.
  * In profile mode (no IOCDS) each image's OSC channels stay its own. The
    example `examples/shared-osc.iocp` defines partitions PRODA and PRODB
    sharing channel E0.

  | | |
  |---|---|
  | ![Shared OSC channel: Edit sessions configuration](screenshots/78-shared-osc-sessions.png) | ![Shared OSC channel: Display client connections](screenshots/79-shared-osc-clients.png) |

* **Shared OSA-Express channels (IOCP Mode).** An OSD or OSE channel path that
  more than one partition of its channel subsystem can use
  (`CHPID PATH=(CSS(0),D0),SHARED,TYPE=OSE`) has one port for all of them, as
  on a real machine: each partition reaches the LAN through it, and the
  partitions reach each other through it. Each partition here is its own
  Hercules process with its own host interface, so the SE joins them:
  * **The port** is a Linux bridge on the SE host (`hsb...`), made while at
    least one of the partitions is active with the channel online and the port
    enabled, and removed after. A layer-2 interface joins it: an LCS (OSE)
    card's tap, and a QETH (OSD) card's tap when the operating system chooses
    layer 2. A layer-3 QETH interface (a tun) cannot join a bridge: the SE
    routes the IP addresses the operating system registers on the card to it,
    and answers ARP for them on the port, which needs IP forwarding on in the
    host (`net.ipv4.ip_forward=1`).
  * **Device statements.** The SE names each partition's QETH interface
    (`ifname hso...`) and takes the host-side options (`ipaddr`, `netmask`,
    `hwaddr`, `ifname`) out of the statement: the port has the host's address.
    Hercules names an LCS card's tap itself (it takes `-x` for a preconfigured
    tap, which rules out the OAT and MAC address options); the SE finds the
    name in Hercules' messages, and takes out the host routes LCS gives the
    tap, as the port has the address.
  * **Shared port settings** (a new function of the card-specific Advanced
    Facilities window of a shared channel): the partitions with their host
    interface, layer, state and registered IP addresses; the host's IP address
    on the port (by default the `ipaddr`/`netmask` of the channel's device map
    entry), and an uplink: a host interface joined to the port, to reach a LAN.
    The interface that carries the host's default route is refused, as joining
    it would cut the host off: use a second interface, or a veth or macvlan
    made for this.
  * **OSA/SF (OSE).** The channel has one configuration, as a shared OSA-ICC
    channel has: Edit OAT entries lists the unit addresses of every partition
    (by CSS and image ID), validation checks each entry against the partition
    its CSS and IID name (506, 507, 508), and Activate configuration writes
    each partition's part to its own Hercules OAT file and restarts the card
    in every partition that uses it. Display OAT entries lists every
    partition's entries, for OSD too (with the addresses each registered).
  * **Per partition and per channel.** Each partition has its own MAC address
    (Display or alter MAC address refuses one another partition has). Enable
    or disable ports, Set card mode and Reset to defaults act on the channel,
    in every partition that uses it. Global OSA Status gives a shared channel
    one PCHID (F, its CSS and the CHPID) in every partition.
  * Changing the host's network needs the CAP_NET_ADMIN capability (the
    container gives it to the SE; see [Install](#install)). Without it each
    partition keeps its own unconnected interface and the SE says so
    (SE0083W). In profile mode (no IOCDS) each image's OSA channels stay its
    own. The example `examples/shared-osa.iocp` defines partitions PRODA and
    PRODB sharing OSA-ICC channel E0, OSE channel D0 and OSD channel D1, and
    tape drives 0580-0581 on channel 06.

  | | |
  |---|---|
  | ![Shared port settings](screenshots/83-shared-osa-port.png) | ![Shared OSE channel: Edit OAT entries](screenshots/84-shared-osa-oat.png) |

* **System I/O Configuration Analyzer** (System Programmer, Service; CPC
  Configuration): the I/O configuration of the CPC's active images as a table,
  with the guide's views: PCHID Control Unit, PCHID Partition, Control Unit, Link
  Load and Node ID (the last two are empty: there are no FICON switches or node
  descriptors). Each row
  has the PCHID, CSS.CHPID, channel type, partition and its LPAR number, status,
  control unit and type, device types, device numbers and count. Hercules has no
  physical channels or control units, so the PCHID is made from the LPAR number
  and the CHPID, and a control unit is each run of consecutive devices of one
  type, given the IOCP control unit type for it (3990 for 3390 DASD, 3490 for
  3490 tape, OSC for 3270 displays, OSA for QETH and LCS, ...). The View, Filter and Sort menus work
  as in the guide; File > Save writes the view as a CSV file.

  ![System I/O Configuration Analyzer](screenshots/42-sioc.png)

* **Change Management > System Information** (everyone): the CPC's machine type,
  model and serial number, the Hercules build that emulates it, the host machine
  (processor, cores, memory, load, data disk) and each image's CPs, storage,
  devices and CHPIDs.
* **CPC Configuration > Storage Information** (SE; Operator, Advanced Operator,
  System Programmer, Service Representative): the storage installed (the host's
  memory), what is still available on the host, defined in the image profiles
  and allocated to active partitions; and for each partition its initial
  storage from the profile and, while it is active, its main and expanded
  storage and lock as Hercules reports them (`qstor`) and the memory its
  Hercules process uses. From the HMC, use Single Object Operations.

  ![Storage Information](screenshots/62-storage-info.png)

* **Service > Global OSA Status** (SE; System Programmer, Service
  Representative): every networking OSA channel on the CPC (OSD and OSE; OSC
  channels are consoles) with its PCHID, status, CSS.CHPID, partition, card,
  devices, port state and MAC address. *Details...* shows one channel's card,
  port and counters while it is operating. PCHIDs are numbered from the
  partition number and the CHPID, as in the I/O Configuration Analyzer.

  ![Global OSA Status](screenshots/63-global-osa.png)

## Tapes, DASD and other media

Each CPC has a **media library**: the tape, DASD and card image files its images
use, kept on its Support Element (in `<data>/media`, e.g. `~/.hmcse/se_data/media`).
The HMC passes everything through to the right SE, streaming large files.

* **Media Library** (SE: CPC Configuration; HMC: Operational Customization; select
  a CPC or image): **Upload** files from your computer (or drop them on the list),
  **New DASD** (3390 models 1, 2, 3, 9, 27 or 3380 J, E, K, compressed `.cckd` by
  default, optionally formatted for Linux), **New Tape** (a standard-labelled
  scratch tape, or an empty unlabelled one), **Download** (for example a tape a job
  wrote) and **Delete**. A file mounted on an active image cannot be deleted.
  File types follow the extension: `.cckd .ckd .fba ...` DASD, `.aws .het .fkt` tape,
  `.txt .jcl .ebc` cards, `.prt .lst` printer output.
* **Add Device...** on the I/O page of an activation profile: device number, type
  (3390/3380 DASD, 3490/3480/3420/3590 tape, 3505 reader, 3525 punch, 1403 printer,
  consoles) and a file from the media library. It writes the device statement, e.g.
  `0580 3490 *` for a tape drive with no tape mounted.
* **Mount Media** (Recovery, on an active image): the image's devices and what is
  mounted on each. Select a device and a file, then **Mount**; **Unload** empties a
  tape drive. Options are passed to Hercules (e.g. `ro`, or `ascii eof` for a card
  reader). This uses Hercules' `devinit`, so the operating system sees the volume
  change as it would on real hardware. For a tape drive whose own file is not
  in the media library, the Media list also offers *the device's configured
  file* (from its image profile or the IOCDS's device map).
* **Serially shared tape.** A tape file is used by one partition at a time, as a
  tape drive on a shared channel is assigned to one partition at a time on a real
  machine (Hercules' ASSIGN works only inside one Hercules process, and two that
  write one tape file damage it). The SE asks the active images which files
  their tape drives hold now:
  * Activation and Configure Channel Path On attach a tape drive whose file
    another image holds with no tape, and say so (SE0084W). In IOCP Mode, give a
    tape drive on a shared channel a file in the device map: the first partition
    activated has it.
  * Mount Media refuses a tape file another partition's drive holds, and names
    the partition and device; its *In use elsewhere* column shows them too.
  * The tape is free again once it is unloaded: by Mount Media, by the operating
    system rewinding and unloading it (Hercules then closes the file), or by
    deactivating the partition. Then mount it in the other partition.

  This covers the partitions of one CPC; a tape file kept where two SEs can
  reach it is not locked between them.

  ![Mount Media: a tape drive whose file another partition holds](screenshots/85-shared-tape.png)

* **Load from Removable Media or Server** (System Programmer, Service; Recovery,
  on an active image): the guide's task for loading an operating system or
  installer from a DVD or server, here from the media library. Upload a
  *software* file (`.iso`, `.tar`, `.tgz`, `.tar.gz`, `.tar.xz` or `.zip`), select
  it, and choose *Load from media library*, or *...and assign for operating
  system use*. The SE unpacks it once into `<data>/software/<name>` (an ISO needs
  `bsdtar`, from libarchive-tools; symbolic links are dropped), lists its `.ins`
  files, and does a list-directed load (`ipl <file>.ins`, clear) of the one you
  select, with a time-out of 600 seconds. With *assign*, the files stay
  available to the operating system through the SCLP (`sclproot`, as an
  installer reads the DVD on the HMC); otherwise access is removed after the
  load. There is no FTP source: put the files in the media library instead.

  ![Load from Removable Media or Server](screenshots/39-load-media.png)

* **Change Removable Media** (System Programmer, Service; Recovery, on an active
  image; SE and HMC): changes the disc in an image's virtual DVD drive while it
  runs, as an operator does when an installer asks for the next DVD. For
  example, a z/VM installation loaded from the base product media asks for the
  RSU media: select the RSU's ISO image in the media library and click
  *Change*. The SE unpacks it as for a load and points the image's SCLP disk I/O
  at it (`sclproot <data>/software/<name>`); the image is not loaded again, and
  the operating system reads the new media the next time it reads the drive.
  *Remove* takes the media out (`sclproot NONE`). The window shows which media
  is in the drive: the one Load from Removable Media or Server assigned, or
  the last one changed to. The media stays assigned until it is removed, the
  image is deactivated, or it is loaded from removable media without
  *assign*. Each change is a hardware message (SE0080I) and a console event.

  ![Change Removable Media](screenshots/80-change-removable-media.png)

Who can do what follows Access Removable Media in the guide: System Programmer and
Service Representative manage the library; the Operator roles can also mount and
unload media. Files can be anywhere the SE's user can read, but only files in the
media library are offered in these windows.

### DASD shadow files (Hercules extension)

**DASD Shadow Files** (System Programmer, Service; SE: CPC Configuration, HMC:
Operational Customization; on an image) is not a task of the operations guides:
it uses Hercules' shadow files to checkpoint a DASD volume before a risky change.
Once a shadow file is added, the volume (and any older shadow file) is only read,
and every write goes to the newest shadow file.

* **Checkpoint** adds a shadow file (`sf+`). Several can be stacked.
* **Back Out** removes the newest shadow file without merging it (`sf- nomerge`):
  the changes made since that checkpoint are gone.
* **Commit** merges the newest shadow file into the one below it, and the last
  one into the volume (`sf- merge`).
* **Compress** and **Check** (Shadow File menu) run Hercules' `sfc` and `sfk`.

The volume must be compressed (`.cckd`, CCKD or CFBA; New DASD makes compressed
volumes by default). When an image is activated, the SE names the shadow files of
each such volume (Hercules' `sf=` option): they are kept in
`<data>/shadows/<image>/<volume>-<devnum>_<n>.<ext>` and opened again the next
time the image is activated, so a checkpoint survives deactivation. While the
image is not active, only Back Out can be done (it deletes the newest file).
Shared devices (on the shared I/O controller), volumes mounted with Mount Media
since activation, and device statements that already name `sf=` get no shadow
files from the SE. Do not change a volume outside the image while it has shadow
files: they hold only the tracks changed since the checkpoint.

![DASD Shadow Files](screenshots/74-shadow-files.png)

### Shared I/O

A reset profile's **Shared I/O** page (Customize Activation Profiles) lists DASD
that more than one partition can use, each with its candidate list (all
partitions, or the ones you tick), as a device in the IOCDS can be given to more
than one partition. Give a device number, a DASD type, the image file's full path
and any options (`ro`, `sf=...`, `cu=...`). Only DASD can be shared, one device
number per statement, and not a device number a candidate's own image profile
defines.

A power-on reset (or Activate) with the profile starts a **device controller**: a
Hercules process with no CPs that owns the image files and runs Hercules' Shared
Device Server (`SHRDPORT`, on the port the page gives, 3990 by default). Each
partition in a device's candidate list gets a client statement for it
(`0A80 3390 localhost:3990:0A80`), so its I/O and its RESERVE and RELEASE go
through the controller, and two systems can share a volume as they would on real
hardware. Like an IOCDS, a changed Shared I/O page takes effect at the next
power-on reset. The controller ends with Deactivate of the CPC; if it ends on its
own the SE posts a hardware message, and activating a partition that uses it
starts it again.

**Shared I/O** (SE: CPC Configuration) shows the controller, its devices, the
active partitions using each and its Hercules messages, and starts or stops it
(Stop is refused while a partition uses it).

| Shared I/O page | Shared I/O task |
|---|---|
| ![Shared I/O page](screenshots/65-reset-shared-io.png) | ![Shared I/O](screenshots/66-shared-io.png) |

Stock Hercules' Shared Device Server listens on every interface and asks no
password: anyone who reaches the port can read and write the DASD.
`build-hercules.sh` (and the container's Dockerfile) patch it to listen on
127.0.0.1 only; partitions on the same machine connect through its Unix socket.
After starting the controller the SE checks where it listens and posts a warning
hardware message (SE0063W) if it is reachable from the network.

### Shared DASD Server (HMC, Hercules extension)

Shared I/O shares volumes among the partitions of one CPC. The HMC's **Shared
DASD Server** (Console Actions, System Programmer; Service Representative can
look) shares them among partitions of *different* CPCs, as a DASD control unit
cabled to several CPCs would. It is not in the operations guides.

The HMC runs its own device controller (a Hercules process with no CPs, like the
SE's) for volumes it keeps in its `shared-dasd` folder, next to its configuration.
**Volumes** creates them (dasdinit: 3390 or 3380, compressed or not) and deletes
unused ones. **Devices** gives each volume a device number, a DASD type, an
optional `cu=` and a candidate list of `CPC.IMAGE` names (or every partition of
every CPC). **Server** starts and stops the controller (by default it starts with
the HMC) and shows the connections from each CPC.

No new network port is opened, and nothing is reachable without an SE's API
token. The HMC gives each SE the devices its partitions may use; the SE listens
on a loopback port for them, and a candidate partition is activated with a client
statement (`0C00 3390 127.0.0.1:port:0C00`). When Hercules connects, the SE asks
the HMC over its event stream, and the HMC opens a websocket back to the SE (with
the token) and joins it to its controller. So the HMC needs no route *to* the
partitions, only the one it already has to each SE.

Like the IOCDS, a changed candidate list reaches a partition when it is next
activated. A partition activated while the server is stopped, or while its SE has
no connection to the HMC, is activated without those devices (hardware message
SE0064W says so): activate it again once the server is running. Stopping or
restarting the server (or the HMC) under active partitions is allowed, but I/O
they start to its devices meanwhile ends in an equipment check, which the
operating system sees as a device error; once the server is back the devices
work again without reactivating the partitions. The SE's **Shared I/O** task
has an HMC page listing what each HMC gives the CPC.

| Shared DASD Server | Shared device |
|---|---|
| ![Shared DASD Server](screenshots/76-shared-dasd-server.png) | ![Shared device](screenshots/77-shared-dasd-device.png) |

### DS8884 storage system (Hercules extension)

The storage console (`./storage.sh`, port 9970) is a third kind of console,
modelled on an IBM DS8884 (2834-984): it holds the DASD of any number of CPCs.
Its volumes are Hercules DASD images on the storage server; **each extent pool
is a directory** there, and **each LCU has its own Hercules device server**. It
has its own user IDs (the factory `admin`/`admin`, changed at the first logon
with the setup key it prints), a **Storage Management GUI** in the style of the
DS8880's, and the **DSCLI** (embedded in the GUI, and the `./dscli` program for
interactive use, single commands and scripts). The other ways of giving
partitions DASD stay as they are.

| Storage Management GUI | Creating CKD volumes |
|---|---|
| ![System page](screenshots/96-ds-system.png) | ![Create Volumes](screenshots/101-ds-create-volumes.png) |

A CPC's partitions reach the volumes through its SE: add a host for the CPC
on the storage console (**Hosts > Add Host**, IBM Z (FICON)), and give its
**attachment key** and the console's address to the SE's **Storage Systems**
task (CPC Configuration; also on the HMC). In IOCP Mode, a DASD device on a
`CNTLUNIT UNIT=2107` over the storage system's CHPIDs is the volume CUADD +
UNITADD (`examples/ds8884-storage.iocp`); in an image profile, a device names a
volume as `0A80 3390 ds8k:DS01/8000`, and an FB volume as a 9336.

![Storage Systems on the SE](screenshots/108-se-storage-systems.png)

Running partitions follow the storage system: a volume that is created,
deleted or expanded is attached or detached at once (**dynamic I/O**), and an
IOCDS can be made active while the CPC runs (**Options > Activate
Dynamically** in the IOCDS window). The guide's chapter *DS8884 storage
system* describes all of it: pools, volumes, hosts, users, the DSCLI commands
and formats, attaching CPCs, dynamic I/O, and
`examples/shared-volume-test`, a check that two CPCs really share a volume.
The storage console also has **copy services**: FlashCopy (point-in-time
copies, while the hosts keep working) and Metro Mirror / Global Copy to
another storage console, with failover; copies are made from a frozen file
(a Hercules shadow file), never from a file Hercules is writing.

**Older models.** `./storage.sh --model ess2105` makes the storage console an
ESS 2105-F20 (S/390 era): an ESS Specialist-style console (S/390 Storage with
LCUs, CKD disk groups and PAV; Open System Storage; Copy Services panels with
saved tasks) and the ESS Copy Services CLI in `esscli/` (`rsExecuteTask.sh`,
`rsQuery.sh`, `rsQueryComplete.sh`, ...); IOCP `CNTLUNIT UNIT=2105`.
`--model ramac2` makes it a RAMAC 2 Array (S/370 era) with a 3270-style
operator console: 3990-3/3990-6 LCUs (`UNIT=3990`), 3390 and 3380 devices, and
9336 FBA devices on 6310 control units (`UNIT=6310`).

| ESS Specialist | RAMAC 2 operator console |
|---|---|
| ![ESS Specialist](screenshots/111-ess-s390.png) | ![RAMAC 2](screenshots/115-ramac-ckd.png) |

### TS7700 tape library (Hercules extension)

The tape library console (`./tape.sh`, port 9980) is a fourth kind of console,
modelled on an IBM TS7760 (3957-VEC): it holds the tape volumes of any number
of CPCs. Its **virtual volumes** are Hercules HET files in its tape volume
cache; it has **256 virtual 3490E drives** in 16 virtual control units,
categories, constructs, host attachments, and its own user IDs (`admin`/`admin`,
changed at the first logon with the setup key it prints). Its **Management
Interface** follows the TS7700 MI, with the LI REQ Command panel at the bottom.

| Management Interface | Physical library |
|---|---|
| ![Virtual Volumes](screenshots/119-tl-virtual-volumes.png) | ![Physical library](screenshots/121-tl-library-system.png) |

A CPC attaches with a host's **attachment key** (Settings > Host Attachments)
in the SE's **Tape Libraries** task (CPC Configuration; also on the HMC). In
IOCP Mode a `CNTLUNIT UNIT=3490,CUADD=n` on the library's CHPIDs gives a
partition drives VTDn00-VTDn0F; in an image profile a drive is
`0580 3490 tl:TL01/VTD000`. **Mount Media** lists the library's volumes, and
the SE answers the operating system's mount messages (IEF233A, IEC501A, ...)
from the library. A volume is used by one CPC at a time and goes back to the
library when the drive is unloaded. `LI REQ,library,STATUS` and the other
LIBRARY REQUEST keywords are answered on the partition's console.

![Tape Libraries on the SE](screenshots/124-se-tape-libraries.png)

Behind the cluster there is a **physical library** (`/library`, a TS4500-style
GUI: frames, cartridges, drives, I/O station). With its back end on
(TS7700T), volumes are premigrated to cartridges, removed from the cache when
the tape partition is full or on request, and recalled when they are mounted.
The **service console** (`/tssc`) has service events, a health check and data
collection. The guide's chapter *TS7700 tape library* describes all of it;
`examples/tape-library-test/e2e.py` checks the whole path with two CPCs.

### IOCP Mode

The CPC's I/O can also be defined as on a real mainframe, from IOCP statements
instead of each image profile's I/O page. **Input/Output (I/O) Configuration**
(SE: CPC Configuration; System Programmer and Service) lists the four IOCDSs,
A0-A3. Its **Options** menu follows the SE guide: *Open Source File* (an editor
with *Check*, which builds without writing, and *Build Data Set*), *Import* and
*Export Source File*, *Delete Source File*, *Build Data Set*, *Copy
Configuration*, *Erase Data Set*, and *Enable/Disable Write Protection*.
**View** shows what an IOCDS defines: *Channel Path Configuration*, *Partition
Images Configured* (and creates image profiles for partitions that have none,
copied from another profile), *Devices* and the last build's messages.

| IOCDS list | Source file |
|---|---|
| ![Input/Output Configuration](screenshots/67-io-config.png) | ![IOCP source](screenshots/68-iocp-source.png) |

The statements HERC-SE uses:

* `ID MSG1= MSG2=`: the IOCDS name (first word of MSG1) and description.
* `RESOURCE PARTITION=((CSS(0),(T1,1),(T2,2)))`: the partitions. Each runs with
  the image profile of the same name.
* `CHPID PATH=(CSS(0),10),TYPE=FC,SHARED,PART=((T1),(T2))`: channel paths with
  access and candidate lists. The SE shows each device on the IOCDS's channel
  path and type.
* `CNTLUNIT CUNUMBR= PATH= UNIT=` and `IODEVICE ADDRESS=(0A80,4) UNIT=3390B
  CUNUMBR= PARTITION=/NOTPART=`: control units and devices. DASD (3390, 3380,
  FBA), tape, 3270 and 3287 (OSC), 3215, readers, punches and printers, OSA
  (QETH on OSD paths in groups of three, LCS on OSE in pairs) and CTCs (FCTC,
  SCTC, BCTC), which the control units' `CUADD=` pair between partitions (see
  [CTC connections](#ctc-connections-hercules-ctce)).

Fixed-format input works as in IOCP (column 72 continues a statement, 73-80
are sequence numbers); a statement also continues after a line ending in a
comma. What HERC-SE does not emulate (HiperSockets, coupling links, FCP, PAV
aliases, OSA diagnostic devices, SWITCH) is reported as information and left
out, without failing the build. See `examples/two-partitions.iocp`.

IOCP does not say which file a device uses, so the **Device Map** menu keeps
that for the CPC by device number: a DASD's image file (required), a tape or
card deck (optional), an OSA's Hercules options (`ifname`, `ipaddr` and so on)
or a CTC's (only for a CTC to something other than a partition of the CPC: a CTC
with options in the map is defined with them instead of being paired). OSA Advanced Facilities' MAC address and OAT changes go
into the map too, except on a [shared OSD or OSE channel](#channels-and-hardware), whose partitions
share the map's entry: those are kept for each partition.

![Device Map](screenshots/70-iocp-devmap.png)

To use an IOCDS, select it as the reset profile's **Input/Output Configuration
Data Set** (General page): an IOCDS, *the active IOCDS* (the one of the last
power-on reset), or *None* for the image profiles' I/O pages. A power-on reset
(or Activate) with the profile makes it the active IOCDS. Every partition is
then activated with the IOCDS's devices; its image profile's I/O page is not
used, except for a SYSG integrated console. A partition the IOCDS does not
define cannot be activated. DASD that more than one partition can use becomes
a shared device of the [Shared I/O](#shared-io) controller automatically. A
rebuilt IOCDS takes effect at the next power-on reset.

| Reset profile | Channel paths |
|---|---|
| ![Reset profile IOCDS](screenshots/71-reset-iocds.png) | ![Channel Path Configuration](screenshots/69-iocds-chpids.png) |

### CTC connections (Hercules CTCE)

A channel-to-channel (CTC) connection joins a CTC device of one partition to a
CTC device of another, for VTAM, XCF, TCP/IP or RSCS traffic between them. On a
real CPC the two devices are on FICON (or ESCON) channels through a switch; here
each partition is its own Hercules process, so the SE defines each end as a
Hercules CTCE device and joins the pair over TCP. The SE chooses the ports and
keeps them, so both ends always agree. A connection reaches a partition when it
is next activated, and an end whose partner is not active yet waits for it.

* **Profile Mode**: the image profile's **CTC** page lists the image's
  connections, one row each: its device number, the partner image and its device
  number, and whether the devices are FICON CTCs (FCTC). A connection is kept once
  for the CPC and appears in both images' profiles; a connection within one image
  (two of its devices joined) is allowed. A device number the image's I/O page
  already uses is refused.
* **IOCP Mode**: the IOCDS pairs the CTC devices, as a FICON CTC through a switch
  does. Each partition has an FCTC (or SCTC, BCTC) control unit whose `CUADD=` is
  the MIF image ID of the partition at the other end (two digits, CSS then MIF
  image ID, for a partition of another CSS), and its devices pair with the
  partner's devices that have the same unit address (`UNITADD=`, by default the
  last two digits of the device number) on a control unit whose `CUADD=` names
  this partition. A device that pairs with nothing is left out, with hardware
  message SE0064W saying why. See `examples/fctc.iocp`:

  ```
           CNTLUNIT CUNUMBR=4000,PATH=((CSS(0),40)),UNIT=FCTC,CUADD=2
           IODEVICE ADDRESS=(4000,4),CUNUMBR=4000,UNIT=FCTC,PART=(PRODA)
           CNTLUNIT CUNUMBR=4100,PATH=((CSS(0),40)),UNIT=FCTC,CUADD=1
           IODEVICE ADDRESS=(4100,4),CUNUMBR=4100,UNIT=FCTC,UNITADD=00,PART=(PRODB)
  ```

  An IOCDS built with an earlier version of HERC-SE has no `CUADD=` values: build
  it again.
* **Between CPCs** (HMC, Hercules extension): the HMC's **CTC Connections**
  (Console Actions; changes by System Programmer, Service Representative can look)
  names both ends as `CPC.IMAGE.DEVICE`. As with the [Shared DASD
  Server](#shared-dasd-server-hmc-hercules-extension), the traffic goes through the
  links the HMC already has to each SE (with their API tokens), and no port is
  opened on any host. Each SE runs a relay on a loopback address for its end
  (127.0.0.2 or 127.0.0.3, so the two ends can tell each other apart), listening
  only while the partition at the other end is active; when its partition connects,
  the SE asks the HMC, which joins the connection by websockets to the other SE,
  and that SE connects to its own partition. The window shows which ends are active
  and the connections each pair has.

| CTC page | CTC Connections (HMC) |
|---|---|
| ![CTC page](screenshots/81-ctc-page.png) | ![CTC Connections](screenshots/82-ctc-connections.png) |

Each end of a CTCE pair listens for the other. Stock Hercules listens on every
interface, with no authentication, so anyone who reaches the port could take the
connection; `build-hercules.sh` (and the container's Dockerfile) patch it to listen
on 127.0.0.1 only. After an activation the SE checks where the image's CTC ports
listen and posts hardware message SE0081W if one is reachable from the network.
When two partitions' devices have the same device number on one CPC, Hercules
cannot tell which end wins when both start a command at once; give the two ends
different device numbers if the operating system uses the CTC in both directions
at the same time.

## Tests

`python3 -m pytest` runs the test suite in `tests/` (see `tests/README.md`): a
fast tier that needs no Hercules, a browser tier (Playwright), and a tier that
runs guest programs on Hercules. GitHub Actions runs the first two on every push
and pull request, and all three nightly.

## Testing with Linux

`make-ubuntu-ins.py` writes a `.ins` file for an s390x kernel and initrd. Use its
path as the image's load address. The Ubuntu 20.04 s390x netboot installer
(`ports.ubuntu.com/ubuntu-ports/dists/focal/main/installer-s390x/current/legacy-images/generic/`)
boots under Hercules and runs interactively in Operating System Messages.

## Colours and icons

* **Colours:** the palette is the 16-colour VGA system colours (silver window faces,
  navy title bars, teal desktop). It's set by the CSS variables at the top of
  `web/os2.css`; change them to retheme everything.
* **Background:** on the SE, the work area and the tasks area show a tiled
  watermark. The HMC has none, because it manages several machines. Start the SE with `--background zseries|s390|s370|none|auto`. The
  default, `auto`, follows the images' architecture mode: any z/Arch image gives
  zSeries, then ESA/390 gives S/390, then S/370. Each browser can override it on
  the SE with Console Actions → Support Element Settings → Workplace Background.

  | | |
  |---|---|
  | ![Background: zSeries](screenshots/89-background-zseries.png) | ![Background: S/390](screenshots/90-background-s390.png) |
  | ![Background: S/370](screenshots/91-background-s370.png) | ![Background: none](screenshots/92-background-none.png) |

* **Icons:** the built-in icons are original drawings. To use your own images, put
  them in `web/icons/custom/` and list them in `manifest.json` there, for example
  `{"cpc": "cpc.png", "hwmsg": "hwmsg.png"}`. The icon names are listed in that
  folder's README. Only use images you have the right to use. The folder is
  git-ignored, so they aren't committed with the project.

## Security notes

* Bind to a private network or put HTTPS in front (for example nginx). The SE ↔
  HMC link sends the API token as a bearer token, so use HTTPS between them
  across untrusted networks.
* A system programmer can write Hercules device statements, and those can name
  files on the SE server. Give the System Programmer role only to people you would
  give shell access to the Hercules user. The Service Representative role can enter
  Hercules commands, so treat it the same way. Shell, script and module-loading statements are
  refused.
* A backup (Backup Critical Data or Console Data) holds the console's password
  hashes and API tokens. Keep downloaded backups as safely as the console.
* Run the SE as an ordinary user, not root.
* Shared I/O: build Hercules with `build-hercules.sh` (or use the container), so
  the Shared Device Server listens on 127.0.0.1 only. The SE warns (SE0063W) when
  it does not.
* The HMC's Shared DASD Server listens on 127.0.0.1 too (HMC0013W warns when it
  does not), and each SE's listener for it is on 127.0.0.1. As with Shared I/O,
  any local user of the SE or HMC host who can open those ports can reach the
  shared volumes: run them on hosts whose users you trust with the DASD.
* CTC connections: build Hercules with `build-hercules.sh` (or use the container),
  so CTCE devices listen on 127.0.0.1 only; the SE warns (SE0081W) when they do
  not. As with Shared I/O, a local user of the SE host can connect to those ports.
* Shared OSA-Express ports: the SE with CAP_NET_ADMIN can change the host's
  network. It changes only its own bridges (`hsb...`) and the interfaces of
  the channel's partitions, plus the uplink a system programmer names in
  Shared port settings; give the System Programmer and Service roles only to
  people you would trust with the host's network. An uplink puts the
  partitions on that LAN, with no filtering between them and it.
* An OSC channel's physical ports accept TN3270E clients from anywhere that can
  reach the address they listen on, with no logon of their own: what a client sees
  is the operating system's console or terminal. Use client IP addresses and IP
  filters in the session table, or a host address on a private network, to limit
  who can connect.
* The default passwords are published in the guides. Enter your own password at
  setup, or change all five default user IDs' passwords before the console is
  reachable from a network.
