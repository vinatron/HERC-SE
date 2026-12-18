"""The HMC's connections to Support Elements.

SELink is what every kind of SE has in common: the object definition, and the
event stream that is opened again when it drops.  HercSELink is the link to a
HERC-SE Support Element (se_server.py), whose paths and events are the HMC's
own.  The link to a Ferrite Support Element, which has an API of its own, is
FerriteSELink in ferrite.py."""

import asyncio
import json
import re

import aiohttp


class Refused(Exception):
    """An answer the link gives itself, or the SE's problem (RFC 9457)."""

    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status


class SELink:
    """Connection from the HMC to one Support Element."""

    kind = ""

    def __init__(self, hmc, definition: dict):
        self.hmc = hmc
        self.d = definition
        self.reachable = False
        self.last_error = ""
        self.cpcs: list[dict] = []
        self.task = None
        self.lost = False       # a hardware message was logged for the lost link
        self.delay = 2          # seconds before the next attempt to connect

    @property
    def base(self) -> str:
        return self.d["url"].rstrip("/")

    def acting_user(self, user: str) -> str:
        return f"{self.hmc.config.data.get('console_name', 'HMC')}/{user}"

    # What each kind of SE does in its own way.

    async def request(self, method: str, path: str, user: str = "", **kw) -> tuple:
        """A request in HERC-SE's paths and bodies: (HTTP status, JSON data)."""
        raise NotImplementedError

    async def refresh(self):
        """Read the SE's CPCs; sets reachable and last_error."""
        raise NotImplementedError

    async def stream(self):
        """Follow the SE's events until the stream ends; calls connected()."""
        raise NotImplementedError

    async def console(self, ws, cpc: str, image: str, kind: str, user: str):
        """Relay an integrated console ("3270", "ascii") to the browser's ws."""
        raise NotImplementedError

    # What they share.

    async def connected(self):
        """The event stream is open and the CPCs are read."""
        await self.hmc.publish_inventory()
        if self.lost:
            self.lost = False
            await self.hmc.console.console_message(
                "HMC0002I", f"Communication with the Support Element {self.d['name']} ({self.base}) is restored")
        self.delay = 2

    async def run(self):
        """Keep an event stream open to the SE, reconnecting when it drops."""
        while True:
            try:
                await self.stream()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.last_error = str(e) or type(e).__name__
            was = self.reachable
            self.reachable = False
            if was:
                await self.hmc.publish_inventory()
                self.hmc.ctc.lost(self)
                asyncio.create_task(self.hmc.ctc.push())
            if not self.lost:
                self.lost = True
                await self.hmc.console.console_message(
                    "HMC0001E", f"Communication with the Support Element {self.d['name']} ({self.base}) is not active"
                    + (f": {self.last_error}" if self.last_error else ""))
            await asyncio.sleep(self.delay)
            self.delay = min(self.delay * 2, 30)


class HercSELink(SELink):
    """Connection to a HERC-SE Support Element, which runs Hercules."""

    kind = "hercules"

    def headers(self, user: str = "") -> dict:
        h = {"Authorization": f"Bearer {self.d['token']}"}
        if user:
            h["X-HMC-User"] = self.acting_user(user)
        return h

    async def request(self, method: str, path: str, user: str = "", **kw):
        async with self.hmc.http.request(method, self.base + path, headers=self.headers(user),
                                         timeout=aiohttp.ClientTimeout(total=30), **kw) as resp:
            try:
                data = await resp.json(content_type=None)
            except Exception:
                data = {"error": (await resp.text())[:300]}
            return resp.status, data

    async def refresh(self):
        try:
            status, data = await self.request("GET", "/api/cpcs")
            if status != 200:
                raise RuntimeError(data.get("error", f"HTTP {status}") if isinstance(data, dict) else f"HTTP {status}")
            self.cpcs = data
            self.reachable = True
            self.last_error = ""
        except Exception as e:
            self.reachable = False
            self.last_error = str(e) or type(e).__name__

    async def stream(self):
        ws_url = re.sub(r"^http", "ws", self.base) + "/api/events"
        async with self.hmc.http.ws_connect(ws_url, headers=self.headers(), heartbeat=30) as ws:
            await self.refresh()
            asyncio.create_task(self.hmc.shared.push(self))
            asyncio.create_task(self.hmc.ctc.push(force=True))
            await self.connected()
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                event = json.loads(msg.data)
                if event.get("type") == "messenger":
                    continue        # Console Messenger stays on its console
                if event.get("type") == "hmc_shared_tunnel":
                    asyncio.create_task(self.hmc.shared.tunnel(self, event))
                    continue
                if event.get("type") == "ctc_tunnel":
                    asyncio.create_task(self.hmc.ctc.tunnel(self, event))
                    continue
                event["se"] = self.d["id"]
                if event.get("type") in ("status", "inventory"):
                    self._apply(event)
                    if self.hmc.ctc.cfg["pairs"]:
                        asyncio.create_task(self.hmc.ctc.push())     # a CTC partner's state
                if event.get("type") == "inventory":
                    names = {c["name"] for c in self.cpcs}
                    await self.refresh()
                    if {c["name"] for c in self.cpcs} != names:
                        asyncio.create_task(self.hmc.shared.push(self))
                await self.hmc.console.hub.publish(event)

    def _apply(self, event: dict):
        if event.get("type") != "status":
            return
        for cpc in self.cpcs:
            if cpc["name"] == event.get("cpc"):
                for i, img in enumerate(cpc["images"]):
                    if img["name"] == event["image"]:
                        keep = {k: img.get(k) for k in ("description", "numcpu", "maxcpu", "mainsize", "archmode", "processors", "mode")}
                        cpc["images"][i] = dict(event["summary"], **keep)

    async def console(self, ws, cpc, image, kind, user):
        url = re.sub(r"^http", "ws", self.base) + f"/api/cpcs/{cpc}/images/{image}/console/{kind}"
        try:
            se_ws = await self.hmc.http.ws_connect(url, headers=self.headers(user), heartbeat=30, max_msg_size=1 << 20)
        except Exception as e:
            await ws.send_json({"type": "error", "text": f"Could not reach the Support Element: {e}"})
            await ws.close()
            return

        async def from_se():
            async for msg in se_ws:
                if msg.type == aiohttp.WSMsgType.BINARY:
                    await ws.send_bytes(msg.data)
                elif msg.type == aiohttp.WSMsgType.TEXT:
                    await ws.send_str(msg.data)
            if not ws.closed:
                await ws.close()

        pump = asyncio.create_task(from_se())
        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.BINARY:
                    await se_ws.send_bytes(msg.data)
        finally:
            pump.cancel()
            await se_ws.close()
