"""CTC connections between partitions, over Hercules CTCE (a Hercules
extension of how a real CPC's channel-to-channel connections are defined).

A real CPC connects two partitions' CTC devices through channels (an FCTC
control unit on a FICON channel, through a switch or looped to the same
CPC).  Each partition here is its own Hercules process, so a connection is a
pair of CTCE devices, one in each partition, joined over TCP:

* Profile Mode: the CTC page of an image profile lists the image's
  connections (its device, the partner image and device, FICON or not).  A
  connection is kept once for the CPC and shown in both images' profiles.
* IOCP Mode: the active IOCDS pairs the CTC devices (iocp.ctc_partners).
* Between CPCs: the HMC's CTC Connections task names both ends
  (CPC.IMAGE.DEVICE).  The traffic goes through the Support Elements' links
  to the HMC (with their API tokens), as the HMC's Shared DASD Server does,
  so no port is opened on any host.

Each end of a connection listens on its own port and connects to the other
end's (ldevnum CTCE lport raddress rport [FICON]).  The SE (or for a
connection between CPCs, the HMC) chooses the ports and keeps them, so both
ends agree; an end whose partner is not active yet waits for it.  Hercules
built by build-hercules.sh listens on 127.0.0.1 only; stock Hercules listens
on every interface, which the SE reports (SE0081W).

Between CPCs each SE runs a relay for each of its ends.  It listens where
its partition connects, on a loopback address of that end (127.0.0.2 or
127.0.0.3) and the other end's port, only while the other end's partition
is active: Hercules takes an accepted connection for a partner that is up.
It tells the HMC of each connection (ctc_tunnel, sent to the HMC's API
connections only); the HMC joins it by websockets to the other SE, which
connects to its partition's port from that end's loopback address.
Hercules matches an incoming connection by the address it comes from and
the port the other end says it listens on, so both are kept as a direct
connection would have them.
"""

import asyncio
import re
import secrets
import socket
import time

import aiohttp
from aiohttp import web

from .media import profile_devices
from .shared_io import listen_addresses

SE_PORTS = range(30880, 31880)          # same CPC: chosen by the SE
HMC_PORTS = range(31880, 32760)         # between CPCs: chosen by the HMC (below Linux's ephemeral ports)
LOOP = "127.0.0.1"
RELAY_ADDRS = ("127.0.0.2", "127.0.0.3")
CLAIM_TIMEOUT = 15
MAX_PAIRS = 256
NAME_RE = re.compile(r"^[A-Z0-9@#$][A-Z0-9@#$_]{0,7}$")
END_RE = re.compile(r"^([A-Z0-9][A-Z0-9#@$_-]{0,15})\.([A-Z0-9@#$][A-Z0-9@#$_]{0,7})\.([0-9A-F]{4})$")


def devnum(v, what="Device number") -> str:
    t = str(v or "").strip().upper()
    if not re.match(r"^[0-9A-F]{1,4}$", t):
        raise ValueError(f"{what} {v or '(none)'} is not 1-4 hexadecimal digits")
    return t.zfill(4)


def bindable(port: int, host: str = LOOP) -> bool:
    """Whether a listening socket could be bound now (as Hercules binds it)."""
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def statement(dev: str, lport: int, addr: str, rport: int, ficon: bool) -> str:
    return f"{dev} CTCE {lport} {addr} {rport}" + (" FICON" if ficon else "")


def _closed(writer):
    try:
        writer.close()
    except Exception:
        pass


async def relay(ws, reader, writer, counts=None):
    """Join a TCP connection and a websocket until either side ends."""
    async def up():
        while True:
            data = await reader.read(65536)
            if not data:
                break
            if counts is not None:
                counts[0] += len(data)
            await ws.send_bytes(data)

    async def down():
        async for msg in ws:
            if msg.type != aiohttp.WSMsgType.BINARY:
                break
            if counts is not None:
                counts[1] += len(msg.data)
            writer.write(msg.data)
            await writer.drain()

    tasks = [asyncio.create_task(up()), asyncio.create_task(down())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        _closed(writer)


# ======================================================================
# Support Element
# ======================================================================

class CtcSE:
    def __init__(self, se):
        self.se = se
        self.servers: dict[tuple, asyncio.AbstractServer] = {}   # (hmc_id, key) -> relay listener
        self.failed: set = set()                                  # relays whose port was in use (reported)
        self.pending: dict[str, dict] = {}
        self.tunnels: dict[str, dict] = {}

    @property
    def store(self) -> dict:
        s = self.se.config.data.setdefault("ctc", {})
        s.setdefault("pairs", [])          # profile mode: {a: [image, devnum], b: [...], ficon, ports {"IMG.DEVN": port}}
        s.setdefault("iocp_ports", {})     # IOCP mode: "IMG.DEVN|IMG.DEVN" -> {"IMG.DEVN": port}
        return s

    @property
    def remote(self) -> dict:
        return self.se.config.data.setdefault("ctc_remote", {})

    # ------------------------------------------------------ the CTC page

    def rows(self, image: str) -> list:
        """An image's connections in profile mode, as its CTC page shows them."""
        out = []
        for p in self.store["pairs"]:
            for me, other in ((p["a"], p["b"]), (p["b"], p["a"])):
                if me[0] == image:
                    out.append({"devnum": me[1], "partner": other[0], "partner_devnum": other[1], "ficon": bool(p["ficon"])})
        return sorted(out, key=lambda r: r["devnum"])

    def remote_rows(self, image: str) -> list:
        """An image's connections to other CPCs, defined on an HMC."""
        return sorted(({"devnum": e["devnum"], "partner": e["partner"], "ficon": e["ficon"], "hmc": c.get("name", "")}
                       for c in self.remote.values() for e in c.get("ends", []) if e["image"] == image),
                      key=lambda r: r["devnum"])

    def check_rows(self, image: str, rows, own_devices: list) -> list:
        """The CPC's connections with an image's replaced by rows (from its
        CTC page); ValueError says what is wrong."""
        if not isinstance(rows, list):
            raise ValueError("The CTC connections are a list")
        images = self.se.config.data.get("images", {})
        keep = [p for p in self.store["pairs"] if image not in (p["a"][0], p["b"][0])]
        used = {(e[0], e[1]): p for p in keep for e in (p["a"], p["b"])}
        old = {self.key(p["a"], p["b"]): p for p in self.store["pairs"]}
        new = {}
        for r in rows:
            if not isinstance(r, dict):
                raise ValueError("A CTC connection is a set of values")
            dev = devnum(r.get("devnum"), "CTC device")
            partner = str(r.get("partner", "")).strip().upper()
            if not NAME_RE.match(partner):
                raise ValueError(f"CTC device {dev}: choose the partner image")
            if partner not in images and partner != image:
                raise ValueError(f"CTC device {dev}: there is no image profile {partner}")
            pdev = devnum(r.get("partner_devnum"), f"CTC device {dev}: the partner's device")
            if partner == image and pdev == dev:
                raise ValueError(f"CTC device {dev} cannot be connected to itself")
            a, b = [image, dev], [partner, pdev]
            k = self.key(a, b)
            if k in new:
                continue                    # a connection within the image, given from both ends
            for e in (a, b):
                o = used.get((e[0], e[1]))
                if o is True:
                    raise ValueError(f"{e[0]} device {e[1]} is in two connections")
                if o:
                    other = o["b"] if o["a"] == e else o["a"]
                    raise ValueError(f"{e[0]} device {e[1]} is already connected to {other[0]} {other[1]}")
            for e in (a, b):
                used[(e[0], e[1])] = True
            ports = old[k].get("ports", {}) if k in old else {}
            new[k] = {"a": a, "b": b, "ficon": bool(r.get("ficon")), "ports": dict(ports)}
        if len(keep) + len(new) > MAX_PAIRS:
            raise ValueError(f"A CPC has at most {MAX_PAIRS} CTC connections")
        for (img, dev) in [k for k in used if used[k] is True]:
            devs = own_devices if img == image else images.get(img, {}).get("devices", [])
            if dev in {d["devnum"] for d in profile_devices(devs)}:
                raise ValueError(f"{img} already defines device {dev} on its I/O page")
        return keep + list(new.values())

    def set_pairs(self, pairs: list):
        self.store["pairs"] = pairs
        self.se.config.save()

    @staticmethod
    def key(a, b) -> str:
        return "|".join(sorted([f"{a[0]}.{a[1]}", f"{b[0]}.{b[1]}"]))

    # --------------------------------------------------------- statements

    def _taken(self) -> set:
        out = set()
        for p in self.store["pairs"]:
            out |= set(p.get("ports", {}).values())
        for v in self.store["iocp_ports"].values():
            out |= set(v.values())
        for c in self.remote.values():
            for e in c.get("ends", []):
                out |= {e["lport"], e["rport"]}
        return out

    def _choose(self) -> int | None:
        taken = self._taken()
        return next((p for p in SE_PORTS if p not in taken and bindable(p)), None)

    def _ports(self, holder: dict, me: str, other: str, partner_running: bool) -> tuple:
        """(lport, rport, problem) of the end me; ports are chosen when
        missing, and me's chosen again when another program has it and the
        partner is not active (an active partner connects to the old one)."""
        changed = False
        lp = holder.get(me)
        if lp and not bindable(lp) and not partner_running:
            holder.pop(me)
            lp = None
        if not lp:
            lp = self._choose()
            if lp is None:
                return None, None, "no free port for the connection"
            holder[me] = lp
            changed = True
        if not holder.get(other):
            rp = self._choose_except(lp)
            if rp is None:
                return None, None, "no free port for the connection"
            holder[other] = rp
            changed = True
        if changed:
            self.se.config.save()
        if not bindable(lp):
            return lp, holder[other], (f"port {lp} is in use by another program, so the connection cannot be made; "
                                       "deactivate both partitions and activate them again")
        return lp, holder[other], None

    def _choose_except(self, lp):
        taken = self._taken() | {lp}
        return next((p for p in SE_PORTS if p not in taken and bindable(p)), None)

    def connections(self, image: str) -> tuple[list, list]:
        """An image's connections on this CPC, from its profile mode CTC page
        or the active IOCDS: ([{devnum, partner, partner_devnum, ficon,
        holder}], [problems])."""
        from . import iocp
        cfg = self.se.io_config.active()
        out, problems = [], []
        if cfg is None:
            images = self.se.config.data.get("images", {})
            for p in self.store["pairs"]:
                for me, other in ((p["a"], p["b"]), (p["b"], p["a"])):
                    if me[0] != image:
                        continue
                    if other[0] not in images:
                        problems.append(f"CTC device {me[1]}: the partner image {other[0]} is not defined; not defined")
                        continue
                    out.append({"devnum": me[1], "partner": other[0], "partner_devnum": other[1],
                                "ficon": bool(p["ficon"]), "holder": p.setdefault("ports", {})})
        elif image in cfg["partitions"]:
            found, problems = iocp.ctc_partners(cfg, image, self.se.osa.osc.lparnum, self.se.io_config.devmap)
            for dev, c in sorted(found.items()):
                k = self.key([image, dev], [c["partner"], c["partner_devnum"]])
                out.append(dict(c, devnum=dev, holder=self.store["iocp_ports"].setdefault(k, {})))
        return out, problems

    def lines(self, image: str, own: set, choose: bool = False) -> tuple[list, list]:
        """CTCE statements of an image's connections (own: device numbers it
        defines otherwise).  With choose (at activation), ports missing are
        chosen; otherwise a connection without ports yet is shown with the
        ports to come as 0."""
        lines, problems = [], []
        conns, problems = self.connections(image)
        for c in conns:
            me, other = f"{image}.{c['devnum']}", f"{c['partner']}.{c['partner_devnum']}"
            if c["devnum"] in own:
                problems.append(f"CTC device {c['devnum']}: {image} defines device {c['devnum']} otherwise; not defined")
                continue
            own.add(c["devnum"])
            if choose:
                partner = self.se.images.get(c["partner"])
                lp, rp, why = self._ports(c["holder"], me, other, bool(partner and partner.running and c["partner"] != image))
                if lp is None:
                    problems.append(f"CTC device {c['devnum']}: {why}; not defined")
                    continue
                if why:
                    problems.append(f"CTC device {c['devnum']}: {why}")
            else:
                lp, rp = c["holder"].get(me, 0), c["holder"].get(other, 0)
            lines.append(statement(c["devnum"], lp, LOOP, rp, c["ficon"]))
        for c in self.remote.values():
            for e in c.get("ends", []):
                if e["image"] != image:
                    continue
                if e["devnum"] in own:
                    problems.append(f"CTC device {e['devnum']} (to {e['partner']}, defined on {c.get('name') or 'an HMC'}): "
                                    f"{image} defines device {e['devnum']} otherwise; not defined")
                    continue
                own.add(e["devnum"])
                if choose and not bindable(e["lport"]):
                    problems.append(f"CTC device {e['devnum']} (to {e['partner']}): port {e['lport']} is in use by another "
                                    "program, so the connection cannot be made")
                lines.append(statement(e["devnum"], e["lport"], e["addr"], e["rport"], e["ficon"]))
        return lines, problems

    async def check_exposed(self, img, lines: list):
        """After activation: SE0081W if Hercules listens for the image's CTC
        connections on more than the loopback interface (stock Hercules)."""
        ports = [int(l.split()[2]) for l in lines if len(l.split()) > 4 and l.split()[1].upper() == "CTCE"]
        if not ports:
            return
        for _ in range(30):
            await asyncio.sleep(0.2)
            addrs = {a for p in ports for a in listen_addresses(p)}
            if addrs or not img.running:
                break
        exposed = sorted(a for a in addrs if not a.startswith("127.") and a != "::1")
        if exposed and img.running:
            await img._hw("SE0081W", f"CTC: Hercules listens for the CTC connections of {img.name} on "
                                     f"{', '.join(exposed)}, so any host that reaches this one can connect to its CTC "
                                     "devices. Build Hercules with build-hercules.sh, which patches it to listen on "
                                     "127.0.0.1 only.")

    # ---------------------------------------------- between CPCs (relay)

    def _machine(self, request):
        user, roles = self.se.console.identify(request)
        if not user or "machine" not in (roles or []):
            raise web.HTTPForbidden(text='{"error":"Only an HMC (with the API token) defines CTC connections between CPCs"}',
                                    content_type="application/json")
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
        return user

    async def put(self, request):
        """The HMC gives this CPC the ends of its connections between CPCs."""
        user = self._machine(request)
        hmc_id = request.match_info["hmc"]
        if not re.match(r"^[0-9a-f]{8,40}$", hmc_id):
            return web.json_response({"error": "Not an HMC identifier"}, status=400)
        body = await request.json()
        ends = []
        try:
            for e in body.get("ends") or []:
                img = str(e.get("image", "")).upper()
                if not NAME_RE.match(img):
                    raise ValueError(f"{img} is not an image name")
                lport, rport = int(e["lport"]), int(e["rport"])
                if not all(p in HMC_PORTS for p in (lport, rport)) or e.get("addr") not in RELAY_ADDRS:
                    raise ValueError("The ports or address of a connection are not valid")
                ends.append({"key": str(e["key"])[:80], "image": img, "devnum": devnum(e.get("devnum")),
                             "ficon": bool(e.get("ficon")), "lport": lport, "rport": rport, "addr": e["addr"],
                             "partner": str(e.get("partner", ""))[:40], "partner_active": bool(e.get("partner_active"))})
        except (ValueError, KeyError, TypeError, AttributeError) as ex:
            return web.json_response({"error": str(ex) or "The connections are not valid"}, status=400)
        name = str(body.get("name", ""))[:16]
        old = self.remote.get(hmc_id, {})
        defs = lambda es: [{k: v for k, v in x.items() if k != "partner_active"} for x in es]
        changed = defs(old.get("ends", [])) != defs(ends)
        if ends:
            self.remote[hmc_id] = {"name": name, "ends": ends}
        else:
            self.remote.pop(hmc_id, None)
        self.se.config.save()
        await self.reconcile()
        if changed:
            self.se.console.log_event(user, f"{name or 'An HMC'} gives this CPC {len(ends)} CTC connection"
                                            f"{'s' if len(ends) != 1 else ''} to other CPCs")
            await self.se._emit({"type": "inventory"})
        return web.json_response({"ok": True})

    def start(self):
        """The partners' state comes from the HMC when it connects again."""
        for c in self.remote.values():
            for e in c.get("ends", []):
                e["partner_active"] = False
        self._watch = asyncio.create_task(self._watcher())

    async def _watcher(self):
        while True:
            await asyncio.sleep(5)
            try:
                await self.reconcile()
            except Exception:
                pass

    def hmc_connected(self) -> bool:
        return any(getattr(ws, "hmcse_user", None) == "HMC:hmc" for ws in self.se.console.hub.clients)

    async def reconcile(self):
        """Listen for each end whose partner is active while an HMC is
        connected to carry the traffic; stop the others."""
        up = self.hmc_connected()
        want = {(h, e["key"]): e for h, c in self.remote.items() for e in c.get("ends", [])
                if e["partner_active"] and up}
        for k in list(self.servers):
            if k not in want:
                self.servers.pop(k).close()
        for k, e in want.items():
            if k in self.servers:
                continue

            async def accept(reader, writer, hk=k):
                await self._accept(hk, reader, writer)
            try:
                self.servers[k] = await asyncio.start_server(accept, e["addr"], e["rport"])
                self.failed.discard(k)
            except OSError as ex:
                if k not in self.failed:
                    self.failed.add(k)
                    await self.se.console.console_message(
                        "SE0082W", f"CTC: device {e['devnum']} of {e['image']} cannot reach {e['partner']}: "
                                   f"{e['addr']} port {e['rport']} is in use ({ex.strerror or ex})")
        for k in list(self.failed):
            if k not in want:
                self.failed.discard(k)

    async def stop(self):
        if getattr(self, "_watch", None):
            self._watch.cancel()
        for srv in self.servers.values():
            srv.close()
        self.servers.clear()

    async def _accept(self, hk, reader, writer):
        hmc_id, key = hk
        conn = secrets.token_hex(12)
        loop = asyncio.get_running_loop()
        entry = {"hmc_id": hmc_id, "key": key, "reader": reader, "writer": writer,
                 "claimed": loop.create_future(), "done": loop.create_future()}
        self.pending[conn] = entry
        await self.se.console.hub.publish(
            {"type": "ctc_tunnel", "hmc_id": hmc_id, "key": key, "conn": conn, "cpc": self.se.cpc.get("name")},
            users={"HMC:hmc"})
        try:
            await asyncio.wait_for(asyncio.shield(entry["claimed"]), CLAIM_TIMEOUT)
        except asyncio.TimeoutError:
            self.pending.pop(conn, None)
            _closed(writer)
            return
        await entry["done"]

    async def tunnel(self, request):
        """The HMC claims a connection a partition made to the relay."""
        self._machine(request)
        conn = request.match_info["conn"]
        entry = self.pending.pop(conn, None)
        if not entry or entry["hmc_id"] != request.query.get("hmc_id"):
            return web.json_response({"error": "No such connection"}, status=404)
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 22)
        await ws.prepare(request)
        entry["claimed"].set_result(True)
        self.tunnels[conn] = {"key": entry["key"], "since": time.time()}
        try:
            await relay(ws, entry["reader"], entry["writer"])
        finally:
            await ws.close()
            self.tunnels.pop(conn, None)
            if not entry["done"].done():
                entry["done"].set_result(True)
        return ws

    async def connect(self, request):
        """The HMC brings a connection from the other end: connect to this
        end's partition from the end's loopback address."""
        self._machine(request)
        hmc_id, key = request.query.get("hmc_id", ""), request.match_info["key"]
        e = next((x for x in self.remote.get(hmc_id, {}).get("ends", []) if x["key"] == key), None)
        if not e:
            return web.json_response({"error": "No such CTC connection"}, status=404)
        img = self.se.images.get(e["image"])
        if not img or not img.running:
            return web.json_response({"error": f"{e['image']} is not active"}, status=409)
        try:
            reader, writer = await asyncio.open_connection(LOOP, e["lport"], local_addr=(e["addr"], 0))
        except OSError as ex:
            return web.json_response({"error": f"{e['image']} does not listen on port {e['lport']}: {ex}"}, status=503)
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=1 << 22)
        await ws.prepare(request)
        conn = secrets.token_hex(12)
        self.tunnels[conn] = {"key": key, "since": time.time()}
        try:
            await relay(ws, reader, writer)
        finally:
            await ws.close()
            self.tunnels.pop(conn, None)
        return ws

    def routes(self, r):
        r.add_put("/api/cpcs/{cpc}/ctc/hmc/{hmc}", self.put)
        r.add_get("/api/cpcs/{cpc}/ctc/tunnel/{conn}", self.tunnel)
        r.add_get("/api/cpcs/{cpc}/ctc/connect/{key}", self.connect)


# ======================================================================
# Hardware Management Console: connections between CPCs
# ======================================================================

class HmcCtc:
    def __init__(self, hmc):
        self.hmc = hmc
        self.sent: dict[str, object] = {}       # cpc -> the last ends given to its SE
        self.conns: dict[str, dict] = {}

    @property
    def cfg(self) -> dict:
        c = self.hmc.config.data.setdefault("ctc", {})
        c.setdefault("pairs", [])               # {a: "CPC.IMAGE.DEVN", b: ..., ficon, description, ports [pa, pb]}
        return c

    @property
    def hmc_id(self) -> str:
        return self.hmc.shared.cfg["hmc_id"]

    def _image(self, cpc: str, image: str):
        for link in self.hmc.links.values():
            if link.reachable:
                for c in link.cpcs:
                    if c["name"] == cpc:
                        return link, next((i for i in c.get("images", []) if i["name"] == image), None)
        return None, None

    def active(self, end: str) -> bool:
        cpc, image, _ = end.split(".")
        _, img = self._image(cpc, image)
        return bool(img and img.get("state") == "active")

    def ends_for(self, cpc: str) -> list:
        out = []
        for p in self.cfg["pairs"]:
            k = f"{p['a']}|{p['b']}"
            for i, (me, other) in enumerate(((p["a"], p["b"]), (p["b"], p["a"]))):
                c, image, dev = me.split(".")
                if c != cpc:
                    continue
                out.append({"key": k, "image": image, "devnum": dev, "ficon": p["ficon"],
                            "lport": p["ports"][i], "rport": p["ports"][1 - i], "addr": RELAY_ADDRS[i],
                            "partner": other, "partner_active": self.active(other)})
        return out

    async def push(self, link=None, force: bool = False):
        """Give each SE (or one) the ends of its CPCs, with whether each
        end's partner is active; only what changed, unless force."""
        results = {}
        for lk in ([link] if link else list(self.hmc.links.values())):
            if not lk.reachable or lk.kind != "hercules":    # a Ferrite SE has no such function
                continue
            for cpc in lk.cpcs:
                ends = self.ends_for(cpc["name"])
                if not force and self.sent.get(cpc["name"]) == ends:
                    continue
                if not ends and cpc["name"] not in self.sent and not force:
                    continue
                body = {"name": self.hmc.config.data.get("console_name", "HMC"), "ends": ends}
                try:
                    status, data = await lk.request("PUT", f"/api/cpcs/{cpc['name']}/ctc/hmc/{self.hmc_id}", json=body)
                    if status == 200:
                        self.sent[cpc["name"]] = ends
                        results[cpc["name"]] = ""
                    else:
                        results[cpc["name"]] = data.get("error", f"HTTP {status}")
                except Exception as e:
                    results[cpc["name"]] = str(e) or type(e).__name__
        return results

    def lost(self, link):
        """An SE's link went down: its CPCs' partitions are not reachable."""
        for c in link.cpcs:
            self.sent.pop(c["name"], None)

    async def withdraw(self, link):
        for cpc in link.cpcs if link.reachable and link.kind == "hercules" else []:
            try:
                await link.request("PUT", f"/api/cpcs/{cpc['name']}/ctc/hmc/{self.hmc_id}", json={"ends": []})
            except Exception:
                pass
            self.sent.pop(cpc["name"], None)

    async def tunnel(self, link, event: dict):
        """Join a connection a partition made to its SE's relay to the other
        end's partition, through the other end's SE."""
        if event.get("hmc_id") != self.hmc_id:
            return
        conn, key = str(event.get("conn", "")), str(event.get("key", ""))
        if not re.match(r"^[0-9a-f]{8,64}$", conn):
            return
        p = next((x for x in self.cfg["pairs"] if f"{x['a']}|{x['b']}" == key), None)
        if not p:
            return
        here = event.get("cpc")
        other = p["b"] if p["a"].split(".")[0] == here else p["a"]
        olink, _ = self._image(*other.split(".")[:2])
        if not olink:
            return
        src = re.sub(r"^http", "ws", link.base) + f"/api/cpcs/{here}/ctc/tunnel/{conn}"
        dst = re.sub(r"^http", "ws", olink.base) + f"/api/cpcs/{other.split('.')[0]}/ctc/connect/{key}"
        params = {"hmc_id": self.hmc_id}
        rec = {"key": key, "from": here, "since": time.time(), "bytes": [0, 0]}
        try:
            async with self.hmc.http.ws_connect(dst, headers=olink.headers(), params=params,
                                                heartbeat=30, max_msg_size=1 << 22) as b:
                async with self.hmc.http.ws_connect(src, headers=link.headers(), params=params,
                                                    heartbeat=30, max_msg_size=1 << 22) as a:
                    self.conns[conn] = rec

                    async def pipe(x, y, i):
                        async for msg in x:
                            if msg.type != aiohttp.WSMsgType.BINARY:
                                break
                            rec["bytes"][i] += len(msg.data)
                            await y.send_bytes(msg.data)

                    tasks = [asyncio.create_task(pipe(a, b, 0)), asyncio.create_task(pipe(b, a, 1))]
                    try:
                        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        for t in tasks:
                            t.cancel()
        except Exception:
            pass        # the other end's SE refused it (partition not listening): the relay closes the connection
        finally:
            self.conns.pop(conn, None)

    # ----------------------------------------------------------------- API

    def check(self, pairs) -> list:
        if not isinstance(pairs, list):
            raise ValueError("The connections are a list")
        if len(pairs) > MAX_PAIRS:
            raise ValueError(f"At most {MAX_PAIRS} connections")
        old = {(p["a"], p["b"]): p for p in self.cfg["pairs"]}
        out, used = [], {}
        for q in pairs:
            ends = []
            for side in ("a", "b"):
                v = str((q or {}).get(side, "")).strip().upper()
                parts = v.split(".")
                if len(parts) == 3 and re.match(r"^[0-9A-F]{1,4}$", parts[2]):
                    v = f"{parts[0]}.{parts[1]}.{parts[2].zfill(4)}"
                m = END_RE.match(v)
                if not m:
                    raise ValueError(f"{v or '(none)'} is not CPC.IMAGE.DEVICE (a device number of 4 hexadecimal digits)")
                ends.append(v)
            a, b = sorted(ends)
            if a.split(".")[0] == b.split(".")[0]:
                raise ValueError(f"{a} and {b} are on the same CPC: connect them on the CTC page of the image profile "
                                 "(or by the IOCDS in IOCP Mode)")
            for e in (a, b):
                if e in used:
                    raise ValueError(f"{e} is in two connections")
                used[e] = True
            o = old.get((a, b))
            out.append({"a": a, "b": b, "ficon": bool(q.get("ficon")), "description": str(q.get("description", ""))[:64],
                        "ports": list(o["ports"]) if o else None})
        taken = {pt for p in out if p["ports"] for pt in p["ports"]}
        free = (pt for pt in HMC_PORTS if pt not in taken)
        for p in out:
            if not p["ports"]:
                try:
                    p["ports"] = [next(free), next(free)]
                except StopIteration:
                    raise ValueError("No ports are left for another connection")
        return out

    def status(self) -> dict:
        cpcs = self.hmc.cpc_list()
        pairs = []
        for p in self.cfg["pairs"]:
            pairs.append(dict(p, active=[e for e in (p["a"], p["b"]) if self.active(e)],
                              connections=sum(1 for c in self.conns.values() if c["key"] == f"{p['a']}|{p['b']}")))
        return {"pairs": pairs,
                "cpcs": [{"name": c["name"], "images": [i["name"] for i in c.get("images", [])],
                          "reachable": c["se"]["reachable"]} for c in cpcs
                         if c["se"].get("kind", "hercules") == "hercules"]}      # not a Ferrite CPC

    def routes(self, r):
        r.add_get("/api/ctc", self.get)
        r.add_put("/api/ctc", self.put)

    async def get(self, request):
        self.hmc.console.require(request, "ctc_connections")
        return web.json_response(self.status())

    async def put(self, request):
        user, _ = self.hmc.console.require(request, "ctc_connections_change")
        body = await request.json()
        try:
            pairs = self.check(body.get("pairs"))
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        self.cfg["pairs"] = pairs
        self.hmc.config.save()
        self.hmc.console.log_event(user, f"Changed the CTC connections between CPCs ({len(pairs)})")
        problems = {c: e for c, e in (await self.push()).items() if e}
        await self.hmc.console.hub.publish({"type": "ctc"})
        return web.json_response(dict(self.status(), problems=problems))
