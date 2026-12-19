"""dscli: the DS command-line interface program for the DS8884 storage console.

    dscli [-cfg profile] [-hmc1 host[:port] | -hmc1 https://host:port [-fingerprint fp]]
          [-user name] [-passwd pw | -pwfile file]
          [-fmt default|delim|xml|stanza] [-delim c] [-hdr on|off] [-bnr on|off]
          [-script file | command ...]

Modes, as with IBM's DSCLI:
  interactive     no command and no -script: a dscli> prompt (exit or quit ends it)
  single command  the command after the options: runs it, exit status = its return code
  script          -script file: runs each line; stops at the first command that fails

The profile (-cfg, $DSCLI_PROFILE, or ~/dscli/profile/dscli.profile) holds
"name: value" lines: hmc1, username, pwfile, devid, format, delim, header,
banner, echo (echo each script command), fingerprint.  A password file holds
the password on its first line and must be readable by its owner only.

An https:// console (storage.sh --tls) is trusted by its certificate's
SHA-256 fingerprint (-fingerprint, or fingerprint in the profile), the one
the console printed when it started: without it, dscli says which
fingerprint the console shows and stops.

Return codes: 0 success, 2 syntax error, 3 connection error, 5 authentication
error, 6 application error (the storage system refused the request).
"""

import getpass
import hashlib
import http.client
import json
import os
import shlex
import ssl
import stat
import sys
import urllib.error
import urllib.request

RC_OK, RC_SYNTAX, RC_CONN, RC_AUTH, RC_APP = 0, 2, 3, 5, 6
DEFAULT_PORT = 9970
OPTS = {"cfg", "hmc1", "hmc2", "user", "passwd", "pwfile", "script", "fmt", "delim", "hdr", "bnr", "port", "fingerprint"}


def _fp(hexdigest: str) -> str:
    h = hexdigest.replace(":", "").replace(" ", "").upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


class PinnedHTTPS(urllib.request.HTTPSHandler):
    """HTTPS to a console with a self-signed certificate: the certificate
    must have the given SHA-256 fingerprint, on every connection."""

    def __init__(self, fingerprint: str):
        ctx = ssl.create_default_context()
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE      # trusted by the fingerprint below
        super().__init__(context=ctx)
        self.want = _fp(fingerprint)
        self.ctx = ctx

    def https_open(self, req):
        want = self.want

        class Conn(http.client.HTTPSConnection):
            def connect(self):
                super().connect()
                seen = _fp(hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest())
                if seen != want:
                    self.close()
                    raise ssl.SSLError(f"the console's certificate has fingerprint {seen}, not {want}")
        return self.do_open(Conn, req, context=self.ctx)


def server_fingerprint(base: str) -> str:
    """The SHA-256 fingerprint of the certificate an https:// console shows."""
    import socket
    from urllib.parse import urlparse
    u = urlparse(base)
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    with socket.create_connection((u.hostname, u.port or 443), timeout=10) as raw:
        with ctx.wrap_socket(raw, server_hostname=u.hostname) as tls:
            return _fp(hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest())


class Fail(Exception):
    def __init__(self, text, rc):
        super().__init__(text)
        self.rc = rc


def read_profile(path: str) -> dict:
    out = {}
    try:
        with open(os.path.expanduser(path)) as f:
            for line in f:
                line = line.split("#", 1)[0].strip()
                if ":" in line:
                    k, v = line.split(":", 1)
                    out[k.strip().lower()] = v.strip()
    except OSError:
        pass
    return out


class Client:
    def __init__(self, base: str, fingerprint: str = ""):
        self.base = base
        self.token = ""
        self.open = urllib.request.build_opener(PinnedHTTPS(fingerprint)).open if fingerprint else urllib.request.urlopen

    def call(self, path: str, body: dict):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json",
                                              **({"Authorization": f"Bearer {self.token}"} if self.token else {})})
        try:
            with self.open(req, timeout=600) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except ValueError:
                return e.code, {"error": f"HTTP {e.code}"}
        except (urllib.error.URLError, OSError) as e:
            raise Fail(f"CMUN00034E Unable to connect to the storage management console server {self.base}: "
                       f"{getattr(e, 'reason', e)}", RC_CONN)

    def login(self, user: str, password: str, interactive: bool):
        st, j = self.call("/api/login", {"user": user, "password": password, "client": "dscli"})
        if st != 200:
            raise Fail(j.get("error", f"CMUN00018E Logon failed (HTTP {st})."), RC_AUTH)
        self.token = j["token"]
        if j.get("must_change"):
            if not interactive or not sys.stdin.isatty():
                raise Fail("CMUN00020E The password of this user ID has expired: log on interactively to change it.",
                           RC_AUTH)
            print("Your password has expired; choose a new one.")
            while True:
                new = getpass.getpass("New password: ")
                if getpass.getpass("Confirm new password: ") != new:
                    print("The passwords do not match.")
                    continue
                body = {"old": password, "new": new}
                if j.get("needs_setup_key"):
                    body["setup_key"] = input("Setup key (printed where the storage console was started): ").strip()
                st2, j2 = self.call("/api/password", body)
                if st2 == 200:
                    print("CMUC00069I chpass: The password was successfully changed.")
                    return
                print(j2.get("error", f"HTTP {st2}"))


def parse_args(argv):
    opts, cmd, i = {}, [], 0
    while i < len(argv):
        a = argv[i]
        if not cmd and a.startswith("-") and a[1:].lower() in OPTS:
            if i + 1 >= len(argv):
                raise Fail(f"CMUN00011E dscli: {a} needs a value.", RC_SYNTAX)
            opts[a[1:].lower()] = argv[i + 1]
            i += 2
            continue
        if not cmd and a.lower() in ("-help", "-h", "--help"):
            print(__doc__)
            sys.exit(0)
        if not cmd and a.lower() == "-ver":
            cmd = ["ver"]
            i += 1
            continue
        cmd.append(a)
        i += 1
    return opts, cmd


def main(argv=None) -> int:
    try:
        return _main(sys.argv[1:] if argv is None else argv)
    except Fail as e:
        print(str(e), file=sys.stderr)
        return e.rc
    except KeyboardInterrupt:
        return RC_OK


def _main(argv) -> int:
    opts, cmd = parse_args(argv)
    prof = read_profile(opts.get("cfg") or os.environ.get("DSCLI_PROFILE") or "~/dscli/profile/dscli.profile")
    host = opts.get("hmc1") or prof.get("hmc1")
    interactive = not cmd and not opts.get("script")
    if not host:
        if not interactive:
            raise Fail("CMUN00011E dscli: give -hmc1 (the storage console's address) or put hmc1 in the profile.",
                       RC_SYNTAX)
        host = input("Enter the primary management console IP address: ").strip()
    port = opts.get("port") or prof.get("port") or DEFAULT_PORT
    base = host if host.startswith("http") else f"http://{host if ':' in host else f'{host}:{port}'}"
    user = opts.get("user") or prof.get("username")
    if not user:
        if not interactive:
            raise Fail("CMUN00011E dscli: give -user or put username in the profile.", RC_SYNTAX)
        user = input("Enter your username: ").strip()
    pw = opts.get("passwd")
    pwfile = opts.get("pwfile") or prof.get("pwfile")
    if pw is None and pwfile:
        path = os.path.expanduser(pwfile)
        try:
            if os.stat(path).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
                raise Fail(f"CMUN00035E dscli: the password file {pwfile} may be read by others; "
                           f"make it readable by its owner only (chmod 600).", RC_AUTH)
            with open(path) as f:
                pw = f.readline().rstrip("\n")
        except OSError as e:
            raise Fail(f"CMUN00035E dscli: cannot read the password file {pwfile}: {e.strerror}.", RC_AUTH)
    if pw is None:
        if not sys.stdin.isatty() and not interactive:
            raise Fail("CMUN00011E dscli: give -passwd or -pwfile.", RC_SYNTAX)
        pw = getpass.getpass("Enter your password: ")
    fingerprint = opts.get("fingerprint") or prof.get("fingerprint") or ""
    if base.startswith("https://") and not fingerprint:
        try:
            seen = server_fingerprint(base)
        except OSError as e:
            raise Fail(f"CMUN00034E Unable to connect to the storage management console server {base}: {e}", RC_CONN)
        raise Fail(f"CMUN00036E The storage console at {base} shows a certificate with SHA-256 fingerprint {seen}. "
                   "If it is the one the console printed when it started, give it with -fingerprint (or fingerprint: "
                   "in the profile).", RC_CONN)
    client = Client(base.rstrip("/"), fingerprint)
    client.login(user, pw, interactive or bool(cmd))
    settings = []
    for k, flag in (("format", "fmt"), ("delim", "delim"), ("header", "hdr"), ("banner", "bnr")):
        v = opts.get(flag) or prof.get(k)
        if v:
            settings.append(f"-{flag} {shlex.quote(v)}")
    if settings:
        run_line(client, "setoutput " + " ".join(settings), False)
    devid = prof.get("devid")
    if devid:
        run_line(client, f"setenv -dev {devid}", False, quiet=True)
    try:
        if cmd:
            return run_line(client, " ".join(shlex.quote(c) for c in cmd), True)
        if opts.get("script"):
            return run_script(client, opts["script"], prof.get("echo", "off").lower() == "on")
        return interactive_loop(client)
    finally:
        try:
            client.call("/api/logout", {})
        except Fail:
            pass


def run_line(client: Client, line: str, confirm_tty: bool, quiet: bool = False) -> int:
    st, j = client.call("/api/dscli", {"command": line})
    if st == 401:
        raise Fail("CMUN00030E The session ended (logged off after a time without activity); log on again.", RC_AUTH)
    if st != 200:
        print(j.get("error", f"HTTP {st}"), file=sys.stderr)
        return RC_AUTH if st in (401, 403) else RC_APP
    if j.get("confirm"):
        q = j["confirm"]
        if confirm_tty and sys.stdin.isatty():
            ans = input(q + " ").strip().lower()
        else:
            print(q, end=" ", flush=True)
            ans = (sys.stdin.readline() or "").strip().lower()
            print(ans)
        if ans not in ("y", "yes"):
            return RC_OK
        st, j = client.call("/api/dscli", {"command": line, "confirmed": True})
    out = j.get("output", "")
    if out and not quiet:
        print(out, file=sys.stderr if j.get("rc") else sys.stdout)
    return j.get("rc", RC_APP)


def run_script(client: Client, path: str, echo: bool) -> int:
    try:
        with open(os.path.expanduser(path)) as f:
            lines = f.read().splitlines()
    except OSError as e:
        raise Fail(f"CMUN00036E dscli: cannot read the script {path}: {e.strerror}.", RC_SYNTAX)
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower() in ("exit", "quit"):
            break
        if echo:
            print(f"dscli> {line}")
        rc = run_line(client, line, False)
        if rc:
            print(f"CMUN00037E dscli: the script stopped at line {n}: {line}", file=sys.stderr)
            return rc
    return RC_OK


def interactive_loop(client: Client) -> int:
    try:
        import readline  # noqa: F401 - command history and editing
    except ImportError:
        pass
    rc = RC_OK
    tty = sys.stdin.isatty()
    while True:
        try:
            line = input("dscli> " if tty else "")
        except EOFError:
            if tty:
                print()
            break
        if not tty:
            print(f"dscli> {line}")     # commands piped in: show each, as typed
        if line.strip().lower() in ("exit", "quit"):
            break
        if line.strip():
            rc = run_line(client, line, True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
