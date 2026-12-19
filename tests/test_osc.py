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
