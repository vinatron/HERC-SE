# About this guide

This guide describes HERC-SE: a Support Element (SE) and a Hardware Management
Console (HMC) for the Hercules System z emulator. It covers installing and setting
up the consoles, every task list and console action, the Hercules extensions that
are not in the IBM operations guides, the hardware messages the consoles post, and
the user roles and security notes.

The chapters after this one are the project's README, with every screenshot. The
appendices are a reference built from the code itself, so they list every task:

* **Appendix A, Task reference:** each task list of the SE and of the HMC, with
  each task's purpose and the roles that may perform it.
* **Appendix B, Console actions:** the console actions of each console, and their
  roles.
* **Appendix C, Messages:** the hardware messages HERC-SE posts (SE*nnnn* on the
  SE, HMC*nnnn* on the HMC), with what to do about each.
* **Appendix D, Hercules extensions and patches:** what HERC-SE adds beyond the
  operations guides, and what it changes in Hercules.

The chapter *DS8884 storage system*, after the README's chapters, describes the
storage console: its GUI, the DSCLI, attaching CPCs and dynamic I/O. The
chapter *TS7700 tape library* describes the tape library console, and *Your
first lab* walks through the Docker lab with both of them attached to two
CPCs.

## Reading the screenshots

The screenshots show a documentation lab with two CPCs and one HMC:

| Console | Address | What it has |
|---|---|---|
| SE for CPC 03E5DE (a 2818-M05) | port 9950 | partitions LINUX01 (z/VM mode, CPs and a zIIP, OSA and OSA-ICC channels, a DASD with a shadow file, Automatic Operator rules, software zvm-base.tar in its virtual DVD drive) and TEST02; reset profile PRODRST with a Shared I/O device; IOCDS A1; activity profile LINUXONLY |
| SE for CPC 0714C7 (a 2828-H06) | port 9951 | IOCP Mode (IOCDS A0, reset profile SHRICC): partitions PRODA and PRODB sharing OSA-ICC channel E0 (port 3272) |
| HMC1 | port 9960 | both SEs defined; a Shared DASD Server whose volume SHR100 (device 0C00) is shared by LINUX01 and PRODA; the Web Services API on HTTPS port 6794, for SYSPROG |
| DS8884-LAB | port 9970 | a DS8884 storage console (user admin, password passw0rd): CKD and FB extent pools, LCUs 80 and 81, volumes 8000-8007 and 8100-8103 with aliases, FB volumes 1000-1001, a FICON host for each CPC; storage system DS01 on both SEs, and TEST02's device 0B80 is volume 8000; IOCDS A1 of 0714C7 is `examples/ds8884-storage.iocp` |

Every user ID has its default password (see *User IDs and roles*). The SE
screenshots show its workplace watermark; the HMC has none.

To build the same lab and take the screenshots again (from the repository root,
with Hercules installed and Playwright available to Node.js):

```sh
python3 docs/guide/doclab.py /tmp/doclab        # starts the two SEs and the HMC, sets them up
node docs/guide/capture.js                      # writes every screenshot to screenshots/
python3 docs/guide/build.py                     # writes docs/HERC-SE-Guide.pdf
python3 docs/guide/doclab.py /tmp/doclab --stop
```

`build.py` needs the Python `markdown` and `Pillow` packages, and Node.js with
Playwright.

## Conventions

* **Task names** are in bold, as they appear in the task lists, for example
  **Activate**. *SE:* or *HMC:* says on which console a task is; most tasks are on
  both.
* A window with a yellow *Hercules extension* banner is a task that HERC-SE adds:
  it is not in the IBM operations guides, and a real Support Element does not have
  it.
* Device numbers and channel path IDs are hexadecimal (0A80, CHPID F0).
