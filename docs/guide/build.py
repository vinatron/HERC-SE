#!/usr/bin/env python3
"""Build the user's guide PDF (docs/HERC-SE-Guide.pdf).

    python3 docs/guide/build.py [OUT.pdf]

The guide is intro.md, the README (its screenshots made smaller, as JPEG),
storage.md (the DS8884 storage system), tape.md (the TS7700 tape library), a
task reference and a console action reference generated from the code (the
task lists in web/app.js, the roles in hmcse/common.py), and appendix.md.
Needs the Python packages markdown and Pillow, and Node.js with Playwright
(pdf.js prints the HTML with Chromium).
"""
import html
import os
import re
import subprocess
import sys
import tempfile

import markdown
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from hmcse import __version__                                    # noqa: E402
from hmcse.common import ROLE_NAMES, ROLES, TASK_ROLES           # noqa: E402

ROLE_SHORT = {"operator": "Operator", "advanced": "Advanced", "sysprog": "SysProg",
              "acsadmin": "AccessAdmin", "service": "Service"}

# Console actions: (label, server task or None for every user, where).
CONSOLE_ACTIONS = [
    ("View Console Events", None, "SE, HMC", "What users did on the console, newest last."),
    ("User Settings", None, "SE, HMC", "Controls, classic style and colors, kept per user."),
    ("Users and Tasks", "users_tasks", "SE, HMC", "Who is logged on, from where, with which task windows; log a session off."),
    ("Create Welcome Text", "welcome_text", "SE, HMC", "A message and classification label on the logon window."),
    ("Console Messenger", "messenger", "SE, HMC", "Chat with users logged on to the same console, or broadcast."),
    ("View Console Information", "console_info", "SE, HMC", "Code level, host, versions; the SE's CPC and Hercules build, the HMC's Support Elements."),
    ("Network Diagnostic Information", "network_diag", "SE, HMC", "Ping, interfaces, routes, ARP cache and TCP connections of the console's host."),
    ("View Security Logs", "security_log", "SE, HMC", "Logons, failed logons, user and password changes and refused requests."),
    ("Tip of the Day / What's New", "whats_new", "SE, HMC", "A tip at logon, and the changes of each version."),
    ("Change Password", None, "SE, HMC", "Change your own password (not in Single Object Operations)."),
    ("User Profiles", "user_profiles", "SE, HMC", "User IDs, their roles and passwords."),
    ("Password Profiles", "password_profiles", "SE, HMC", "Password rules assigned to user IDs."),
    ("Object Locking Settings", "object_locking", "SE, HMC", "Whether objects relock after a task (console settings folder)."),
    ("Workplace Background", None, "SE", "The SE workplace's watermark (console settings folder)."),
    ("SE API Token", "api_settings", "SE", "The token an HMC uses to manage this SE; make a new one."),
    ("Backup Critical Console Data", "backup_console", "HMC", "Back up the HMC's configuration, users and SE definitions."),
    ("Configure 3270 Emulators", "emulators", "HMC", "3270 sessions to hosts, opened in the browser."),
    ("Shared DASD Server", "shared_dasd", "HMC", "Hercules extension: volumes the HMC shares among partitions of several CPCs (changes: System Programmer)."),
    ("CTC Connections", "ctc_connections", "HMC", "Hercules extension: CTC connections between partitions of different CPCs (changes: System Programmer)."),
    ("I/O Subsystems", "storage_systems", "HMC", "Hercules extension: the storage systems and tape libraries of all CPCs, each with the CPCs attached to it, and their state."),
    ("Logoff", None, "SE, HMC", "End the session."),
]


def js_string(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def parse_app():
    src = open(os.path.join(ROOT, "web", "app.js")).read()
    tasks = {}
    block = src[src.index("const TASKS = {"):]
    block = block[:block.index("\n};")]
    for m in re.finditer(r'^  (\w+): \{ label: "((?:[^"\\]|\\.)*)"(.*)$', block, re.M):
        help_ = re.search(r'help: "((?:[^"\\]|\\.)*)"', m.group(3))
        tasks[m.group(1)] = {"label": js_string(m.group(2)), "help": js_string(help_.group(1)) if help_ else "",
                             "hmc_only": "hmcOnly: true" in m.group(3)}
    perm = dict(re.findall(r'(\w+): "(\w+)"', re.search(r"const TASK_PERM = \{([^}]*)\}", src).group(1)))
    lists = {}
    block = src[src.index("const TASK_LISTS = {"):]
    block = block[:block.index("\n};")]
    for console in ("se", "hmc"):
        part = block[block.index(f"\n  {console}: {{"):]
        part = part[:part.index("\n  },")]
        lists[console] = [(name, re.findall(r'"(\w+)"', ts))
                          for name, ts in re.findall(r'\w+: \{ name: "([^"]+)", tasks: \[([^\]]*)\]', part)]
    return tasks, perm, lists


def roles_of(task):
    if task is None:
        return "Every user"
    roles = TASK_ROLES.get(task)
    if roles is None:
        return "-"
    if set(roles) >= set(ROLES) - {"acsadmin"} and "acsadmin" in roles:
        return "Every user"
    return ", ".join(ROLE_SHORT[r] for r in ROLES if r in roles)


def task_reference() -> str:
    tasks, perm, lists = parse_app()
    out = ["# Appendix A. Task reference", "",
           "Every task list of each console, generated from the console's own tables. Each list also starts with "
           "**Hardware Messages** and **Operating System Messages** (every user). Roles: Operator, Advanced (Advanced "
           "Operator), SysProg (System Programmer), AccessAdmin (Access Administrator), Service (Service "
           "Representative). A task a user's roles do not allow is not shown to that user.", ""]
    for console, title in (("se", "Support Element"), ("hmc", "Hardware Management Console")):
        for name, ids in lists[console]:
            ids = [i for i in ids if i not in ("hwmsg", "osmsg")]
            if not ids:
                continue
            out += [f"## {title}: {name}", "", "| Task | Purpose | Roles |", "|---|---|---|"]
            for i in ids:
                t = tasks.get(i, {"label": i, "help": ""})
                out.append(f"| **{t['label']}** | {t['help'].replace('|', '/')} | {roles_of(perm.get(i, i))} |")
            out.append("")
    return "\n".join(out)


def console_reference() -> str:
    out = ["# Appendix B. Console actions", "",
           "The Console Actions view of each console. Actions a user's roles do not allow are not shown.", "",
           "| Action | Console | Purpose | Roles |", "|---|---|---|---|"]
    for label, task, where, what in CONSOLE_ACTIONS:
        out.append(f"| **{label}** | {where} | {what} | {roles_of(task)} |")
    out += ["", "## Default user IDs", "", "| User ID | Role |", "|---|---|"]
    from hmcse.common import DEFAULT_USERS
    for user, (_, role) in DEFAULT_USERS.items():
        out.append(f"| {user} | {ROLE_NAMES[role]} |")
    return "\n".join(out) + "\n"


def readme_md() -> str:
    md = open(os.path.join(ROOT, "README.md")).read()
    md = md.replace("# Hercules SE / HMC console", "# Overview", 1)
    # README chapters (##) become the guide's chapters (#), sections (###) its sections (##).
    return re.sub(r"^(#{2,6}) ", lambda m: m.group(1)[1:] + " ", md, flags=re.M)


def shrink_images(page: str, build: str) -> str:
    def repl(m):
        src = m.group(1)
        path = os.path.join(ROOT, src)
        if not os.path.isfile(path):
            print(f"build: no image {src}", file=sys.stderr)
            return m.group(0)
        name = os.path.splitext(os.path.basename(src))[0] + ".jpg"
        dest = os.path.join(build, name)
        if not os.path.exists(dest):
            im = Image.open(path).convert("RGB")
            if im.width > 1600:
                im = im.resize((1600, round(im.height * 1600 / im.width)), Image.LANCZOS)
            im.save(dest, "JPEG", quality=82, optimize=True)
        return f'src="{name}"'
    return re.sub(r'src="([^"]+\.png)"', repl, page)


CSS = """
@page { size: A4; margin: 18mm 16mm 18mm 16mm; }
body { font: 10pt/1.45 "DejaVu Sans", "Liberation Sans", Arial, sans-serif; color: #111; }
h1 { font-size: 20pt; color: #0a2a66; border-bottom: 2px solid #0a2a66; padding-bottom: 4px; break-before: page; margin-top: 0; }
h2 { font-size: 13.5pt; color: #0a2a66; margin-top: 18px; break-after: avoid; }
h3 { font-size: 11pt; break-after: avoid; }
p, li { orphans: 3; widows: 3; }
code { font: 8.8pt "DejaVu Sans Mono", monospace; background: #f1f1ee; padding: 0 2px; }
pre { font: 8pt/1.35 "DejaVu Sans Mono", monospace; background: #f4f4f1; border: 1px solid #ddd; padding: 6px 8px; white-space: pre-wrap; break-inside: avoid; }
pre code { background: none; padding: 0; font-size: inherit; }
table { border-collapse: collapse; width: 100%; margin: 8px 0; font-size: 8.8pt; }
th, td { border: 1px solid #bbb; padding: 3px 5px; vertical-align: top; text-align: left; }
th { background: #e4e8f0; }
tr { break-inside: avoid; }
img { max-width: 100%; border: 1px solid #999; break-inside: avoid; }
td img { max-width: 100%; }
a { color: #0a3a8a; text-decoration: none; }
.title { break-after: page; text-align: center; padding-top: 70mm; }
.title h1 { break-before: avoid; border: none; font-size: 30pt; }
.title p { font-size: 13pt; color: #333; }
.toc { break-after: page; }
.toc h1 { break-before: avoid; }
.toc ul { list-style: none; padding-left: 0; }
.toc li.l1 { font-weight: bold; margin-top: 6px; }
.toc li.l2 { padding-left: 18px; font-size: 9pt; }
"""


def main():
    # the storage chapter's list of messages comes from the code
    subprocess.run([sys.executable, os.path.join(HERE, "storage_messages.py")], check=True)
    out = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "HERC-SE-Guide.pdf")
    parts = [open(os.path.join(HERE, "intro.md")).read(), readme_md(),
             open(os.path.join(HERE, "storage.md")).read(), open(os.path.join(HERE, "tape.md")).read(),
             open(os.path.join(HERE, "lab.md")).read(),
             task_reference(), console_reference(),
             open(os.path.join(HERE, "appendix.md")).read()]
    md = markdown.Markdown(extensions=["tables", "fenced_code", "toc"])
    body = md.convert("\n\n".join(parts))
    toc = []
    for level, ident, text in re.findall(r'<h([12]) id="([^"]+)">(.*?)</h\1>', body):
        toc.append(f'<li class="l{level}"><a href="#{ident}">{text}</a></li>')
    with tempfile.TemporaryDirectory() as build:
        body = shrink_images(body, build)
        page = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>HERC-SE User's Guide</title><style>{CSS}</style></head><body>
<div class="title"><h1>HERC-SE User's Guide</h1><p>Support Element and Hardware Management Console for Hercules</p>
<p>Version {html.escape(__version__)}</p></div>
<div class="toc"><h1>Contents</h1><ul>{''.join(toc)}</ul></div>
{body}</body></html>"""
        src = os.path.join(build, "guide.html")
        with open(src, "w") as f:
            f.write(page)
        subprocess.run(["node", os.path.join(HERE, "pdf.js"), src, out], check=True)
    print(f"build: {out} ({os.path.getsize(out) // 1024} KB)")


if __name__ == "__main__":
    main()
