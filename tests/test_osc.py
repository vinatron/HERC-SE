"""OSA-ICC (hercules tier): a partition's OSC channel with a configuration
validated and activated on the SE; a TN3270E client that asks for the
session's LU name gets the partition's 3270 device (Hercules's screen); an
LU name with no session is refused."""
import socket
import time

import pytest

from tests.helpers import free_port, until

pytestmark = pytest.mark.hercules

IAC, SB, SE, WILL, DO = 255, 250, 240, 251, 253
TN3270E = 40
DEVICE_TYPE, REQUEST, IS, REJECT, CONNECT, SEND, FUNCTIONS = 2, 7, 4, 6, 1, 8, 3


def tn3270e(port: str, lu: str, secs: float = 15) -> tuple[str, bytes]:
    """Negotiate TN3270E for an LU name: ("IS" | "REJECT" | "?", data that followed)."""
    s = socket.create_connection(("127.0.0.1", port), 10)
    s.settimeout(1)
    buf, state, data, end = b"", "?", b"", time.time() + secs
    try:
        while time.time() < end:
            try:
                chunk = s.recv(65536)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf += chunk
            if state == "IS":
                data += chunk
                if len(data) > 64:
                    break
                continue
            if bytes([IAC, DO, TN3270E]) in buf:
                s.sendall(bytes([IAC, WILL, TN3270E]))
                buf = buf.replace(bytes([IAC, DO, TN3270E]), b"")
            if bytes([IAC, SB, TN3270E, SEND, DEVICE_TYPE, IAC, SE]) in buf:
                s.sendall(bytes([IAC, SB, TN3270E, DEVICE_TYPE, REQUEST]) + b"IBM-3278-2-E" + bytes([CONNECT]) + lu.encode()
                          + bytes([IAC, SE]))
                buf = buf.replace(bytes([IAC, SB, TN3270E, SEND, DEVICE_TYPE, IAC, SE]), b"")
            if bytes([IAC, SB, TN3270E, DEVICE_TYPE, REJECT]) in buf:
                return "REJECT", b""
            i = buf.find(bytes([IAC, SB, TN3270E, DEVICE_TYPE, IS]))
            if i >= 0:
                state = "IS"
                s.sendall(bytes([IAC, SB, TN3270E, FUNCTIONS, REQUEST, IAC, SE]))      # no functions
                data = buf[i:]
        return state, data
    finally:
        s.close()


def test_osa_icc_session_by_lu_name(consoles):
    se = consoles("se")
    se.setup_se("0C0003")
    C, api = "/api/cpcs/0C0003", se.api
    api.put(C + "/images/GUEST/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1,
                                          "devices": ["0009 3215", "0700.2 3270"]})
    api.post(C + "/images/GUEST/actions/activate", {})
    assert until(lambda: next(i for i in api.get("/api/cpcs")[0]["images"] if i["name"] == "GUEST")["state"] == "active", 60)
    port = free_port()
    server = {"ports": {"0": {"name": "OSC_PORT_0", "host_ip": "127.0.0.1", "port": port, "subnet": "255.255.255.0",
                              "frame": "DIX", "mtu": 1492}}, "gateway": "0.0.0.0"}
    sessions = [{"index": 1, "css": 0, "iid": 1, "device": "0701", "lu": "TERM1", "type": 1}]
    r = api.put(C + "/images/GUEST/osa/07/config", {"server": server, "sessions": sessions, "validate": True})
    assert r.get("ok"), r
    r = api.post(C + "/images/GUEST/actions/osa_activate", {"chpid": "07"})
    assert "errors" in r and not r["errors"], r
    assert until(lambda: socket.create_connection(("127.0.0.1", port), 2).close() or True, 20)
    state, data = tn3270e(port, "TERM1")
    assert state == "IS" and b"TERM1" in data, (state, data[:80])
    assert len(data) > 64, "no 3270 data after the session was connected"
    assert tn3270e(port, "NOSUCH")[0] == "REJECT"
    api.post(C + "/images/GUEST/actions/deactivate", {})


def test_osa_icc_3215_session(consoles, tmp_path):
    """An OSC channel in 3215 mode: a telnet client is asked for a session
    name (OSAC1002I), refused for an unknown one (OSAC2003E), connected for a
    configured one (OSAC1001I), and gets what the guest writes on the 3215."""
    import re
    import subprocess
    import sys
    from tests.helpers import ROOT
    se = consoles("se")
    se.setup_se("0C0003")
    C, api = "/api/cpcs/0C0003", se.api
    api.put(C + "/images/GUEST/profile", {"archmode": "ESA/390", "lparnum": "01", "mainsize": 16, "numcpu": 1,
                                          "devices": ["0009 3215", "0D00.2 3215"], "osc3215": ["0D"]})
    api.post(C + "/images/GUEST/actions/activate", {})
    assert until(lambda: next(i for i in api.get("/api/cpcs")[0]["images"] if i["name"] == "GUEST")["state"] == "active", 60)
    port = free_port()
    server = {"name": "OSC3215", "host_ip": "127.0.0.1", "port": port, "gateway": "0.0.0.0", "subnet": "255.255.255.0",
              "frame": "DIX", "mtu": 576, "reconnect": 180, "noop": 180}
    sessions = [{"index": 1, "css": 0, "iid": 1, "device": "0D00", "name": "TPFCON", "attn": 3}]
    assert api.put(C + "/images/GUEST/osa/0D/config", {"server": server, "sessions": sessions, "validate": True})["ok"]
    assert not api.post(C + "/images/GUEST/actions/osa_activate", {"chpid": "0D"})["errors"]
    time.sleep(1)

    def session(name, then=None, secs=4):
        s = socket.create_connection(("127.0.0.1", port), 5)
        s.settimeout(1)
        data, sent, end = b"", False, time.time() + secs
        try:
            while time.time() < end:
                try:
                    c = s.recv(4096)
                    if not c:
                        break
                    data += c
                except socket.timeout:
                    pass
                if b"Send Session Name" in data and not sent:
                    s.sendall(name.encode() + b"\r\n")
                    sent = True
                    if then:
                        then()
            return data.decode("latin-1")
        finally:
            s.close()
    assert "OSAC2003E Session name not defined" in session("NOSUCH")
    prog = tmp_path / "prog"
    subprocess.run([sys.executable, f"{ROOT}/examples/ctc-test/mkctcprog.py", str(prog), "write", "0D00", "X" * 40], check=True)
    out = session("TPFCON", lambda: api.post(C + "/images/GUEST/actions/load",
                                             {"address": str(prog / "write.ins"), "clear": True, "timeout": 60}), secs=12)
    assert "OSAC1001I connected to OSA-ICC OSC3215" in out and "session name TPFCON" in out, out
    after = out.split("session index 1", 1)[1]
    assert len(re.sub(r"\s", "", after)) >= 40, repr(after)       # the guest's 80-byte line reached the client
    api.post(C + "/images/GUEST/actions/deactivate", {})
