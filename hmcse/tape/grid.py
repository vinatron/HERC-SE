"""A TS7700 grid of tape library consoles (clusters), as a HERC-SE extension.

Clusters join a grid (Grid Summary > Join Grid: another cluster's address and
grid key); a cluster that joins must have no volumes, takes the grid's
composite library ID, and all clusters learn of each other. Every second each
cluster compares its volumes with what each peer was last sent and sends the
differences (POST /api/grid/...):

  * categories and constructs: the grid's definitions are the same everywhere;
  * a volume's metadata (category, constructs, WORM, owner, version) always;
  * a volume's data according to its management class's copy mode: RUN
    (copied before the host's demount completes), DEFERRED (copied from a
    queue, the default) or NOCOPY (the cluster keeps the metadata only).

Each volume has an **owner**, the cluster that may mount it, and a data
version, raised by the owner whenever the volume's file changes. A cluster
that is asked to mount a volume it does not own takes ownership from the
owner first (the owner refuses while the volume is mounted there) and, if its
copy is older, fetches the latest copy. If the owner cannot be reached, the
mount is refused unless the operator has put this cluster in **Ownership
Takeover Mode** for it (Grid Summary): then the cluster takes ownership
itself, with the latest copy it can get.
"""

import asyncio
import hashlib
import json
import os
import secrets
import time

import aiohttp

from .. import tls
from .model import CONSTRUCTS, TLError

SYNC_FIELDS = ("category", "media", "created", "written", "imported", "worm", "worm_id", "scratched", "expired",
               "owner", "owner_seq", "ver", *CONSTRUCTS)
COPY_MODES = ("RUN", "DEFERRED", "NOCOPY")
MAX_CLUSTERS = 8


class Grid:
    def __init__(self, lib):
        self.lib = lib
        self.http = None
        self.task = None
        self.state: dict[str, dict] = {}        # peer cluster id -> {"reachable", "checked", "error"}
        self.sent: dict[str, dict] = {}         # peer -> volser -> hash of what it was sent
        self.sent_defs: dict[str, str] = {}
        self.lock = asyncio.Lock()
        g = self.g
        if not g.get("key"):
            g.update(key=secrets.token_urlsafe(24), cluster_id=0, peers={}, takeover={}, peer_have={})
            lib.save()

    @property
    def g(self) -> dict:
        return self.lib.d.setdefault("grid", {})

    @property
    def me(self) -> int:
        return int(self.g.get("cluster_id", 0))

    @property
    def peers(self) -> dict:
        return self.g.setdefault("peers", {})

    @property
    def active(self) -> bool:
        return bool(self.peers)

    # --------------------------------------------------------- the loop

    async def start(self):
        self.http = aiohttp.ClientSession()
        self.task = asyncio.create_task(self._loop())

    async def stop(self):
        if self.task:
            self.task.cancel()
        if self.http:
            await self.http.close()

    async def _loop(self):
        n = 0
        while True:
            await asyncio.sleep(1)
            n += 1
            if not self.active:
                continue
            try:
                self.mark_versions()
                if n % 5 == 1:
                    await self.heartbeat()
                await self.sync_all()
            except asyncio.CancelledError:
                raise
            except Exception as e:      # noqa: BLE001 - the loop goes on
                self.lib.event("warning", f"Grid: {e}")

    async def _call(self, cid: str, method: str, path: str, timeout: float = 30, **kw):
        p = self.peers[cid]
        headers = {"Authorization": f"Bearer {p['key']}", **kw.pop("headers", {})}
        async with self.http.request(method, p["url"].rstrip("/") + path, headers=headers, ssl=tls.client_ssl(p),
                                     timeout=aiohttp.ClientTimeout(total=timeout), **kw) as r:
            body = await r.read()
            if r.status >= 400:
                try:
                    msg = json.loads(body).get("error", r.status)
                except ValueError:
                    msg = r.status
                raise TLError("TL0603E", f"Cluster {cid} ({p.get('name', '?')}) answered: {msg}")
            if r.content_type == "application/json":
                return json.loads(body)
            return body, dict(r.headers)

    async def heartbeat(self):
        for cid in list(self.peers):
            st = self.state.setdefault(cid, {})
            try:
                await self._call(cid, "GET", "/api/grid/hello", timeout=5)
                if not st.get("reachable", True) or "reachable" not in st:
                    if st.get("reachable") is False:
                        self.lib.event("info", f"Grid: cluster {cid} ({self.peers[cid].get('name')}) can be reached again")
                st.update(reachable=True, checked=time.time(), error=None)
            except Exception as e:      # noqa: BLE001
                if st.get("reachable", True):
                    self.lib.event("warning", f"Grid: cluster {cid} ({self.peers[cid].get('name')}) cannot be reached: "
                                              f"{getattr(e, 'text', e)}")
                st.update(reachable=False, checked=time.time(), error=str(getattr(e, "text", e)))
            self.lib.save()

    def reachable(self, cid: str) -> bool:
        return self.state.get(cid, {}).get("reachable", True)

    # ----------------------------------------------------- versions, copies

    def _sig(self, v: str):
        try:
            s = os.stat(self.lib.vol_file(v))
            return [s.st_size, s.st_mtime_ns]
        except OSError:
            return None

    def mark_versions(self):
        """A volume this cluster owns whose file changed gets a new version."""
        for v, r in self.lib.d["volumes"].items():
            r.setdefault("owner", self.me)
            r.setdefault("owner_seq", 0)
            if r["owner"] != self.me:
                continue
            sig = self._sig(v)
            if sig != r.get("sig"):
                if "ver" not in r or r.get("sig") is not None:
                    r["ver"] = r.get("ver", 0) + 1
                r["have"] = r["ver"]
                r["sig"] = sig

    def mode(self, r: dict) -> str:
        mc = self.lib.d["constructs"]["mc"].get(r.get("mc") or "", {})
        return mc.get("copy") or "DEFERRED"

    @staticmethod
    def meta(r: dict) -> dict:
        return {k: r.get(k) for k in SYNC_FIELDS}

    @staticmethod
    def _hash(x) -> str:
        return hashlib.sha1(json.dumps(x, sort_keys=True).encode()).hexdigest()

    def defs(self) -> dict:
        return {"categories": self.lib.d["categories"], "constructs": self.lib.d["constructs"]}

    def queue(self, cid: str) -> list:
        """The volumes that peer cid is behind on (metadata or data)."""
        sent, have = self.sent.setdefault(cid, {}), self.g["peer_have"].setdefault(cid, {})
        out = []
        for v, r in self.lib.d["volumes"].items():
            if sent.get(v) != self._hash(self.meta(r)):
                out.append(v)
            elif self.mode(r) != "NOCOPY" and r.get("have", 0) >= r.get("ver", 0) and have.get(v, 0) < r.get("ver", 0):
                out.append(v)
        out += [v for v in sent if v not in self.lib.d["volumes"]]     # deleted here
        return out

    def defs_version(self) -> list:
        """The definitions' version: [counter, cluster]; a local change raises it."""
        dv = self.g.setdefault("defs", {"ver": 0, "by": self.me, "hash": ""})
        h = self._hash(self.defs())
        if h != dv["hash"]:
            dv.update(ver=dv["ver"] + 1, by=self.me, hash=h)
            self.lib.save()
        return [dv["ver"], dv["by"]]

    async def sync_all(self):
        dv = self.defs_version()
        for cid in list(self.peers):
            if not self.reachable(cid):
                continue
            try:
                if self.sent_defs.get(cid) != dv:
                    await self._call(cid, "POST", "/api/grid/defs", json={**self.defs(), "version": dv},
                                     headers={"X-Grid-From": str(self.me)})
                    self.sent_defs[cid] = dv
                for v in self.queue(cid)[:50]:
                    await self.sync(cid, v)
            except Exception as e:      # noqa: BLE001 - tried again next second
                self.state.setdefault(cid, {}).update(error=str(getattr(e, "text", e)))

    async def sync(self, cid: str, v: str, data: bool | None = None):
        """Send volume v (its metadata, and its data when the peer needs it) to cluster cid."""
        r = self.lib.d["volumes"].get(v)
        sent, have = self.sent.setdefault(cid, {}), self.g["peer_have"].setdefault(cid, {})
        if r is None:
            await self._call(cid, "PUT", f"/api/grid/volume/{v}", headers={"X-Grid-Meta": json.dumps({"deleted": True})})
            sent.pop(v, None)
            have.pop(v, None)
            return
        m = self.meta(r)
        if data is None:
            data = self.mode(r) != "NOCOPY" and have.get(v, 0) < r.get("ver", 0) and r.get("have", 0) >= r.get("ver", 0)
        body = b""
        if data:
            with open(self.lib.vol_file(v), "rb") as f:
                body = f.read()
        await self._call(cid, "PUT", f"/api/grid/volume/{v}", data=body,
                         headers={"X-Grid-Meta": json.dumps(m), "X-Grid-Data": "1" if data else "0",
                                  "X-Grid-From": str(self.me)})
        sent[v] = self._hash(m)
        if data:
            have[v] = r["ver"]
            self.lib.save()

    async def run_copies(self, v: str):
        """A host wrote v: RUN copies are made now (before the demount completes)."""
        r = self.lib.d["volumes"].get(v)
        if not self.active or not r or self.mode(r) != "RUN":
            return
        self.mark_versions()
        for cid in list(self.peers):
            try:
                await self.sync(cid, v, data=True)
            except Exception as e:      # noqa: BLE001 - left to the deferred copy
                self.lib.event("warning", f"Grid: the RUN copy of {v} to cluster {cid} failed ({getattr(e, 'text', e)}); "
                                          "it is copied when the cluster can be reached")

    # --------------------------------------------------- a peer's requests

    def apply(self, v: str, m: dict, data_path: str | None, sender: str | None = None):
        """A peer sent volume v: its metadata, and its data (data_path) or none."""
        vols = self.lib.d["volumes"]
        r = vols.get(v)
        if m.get("deleted"):
            if r and not r.get("host"):
                vols.pop(v)
                try:
                    os.remove(self.lib.vol_file(v))
                except OSError:
                    pass
            self.lib.save()
            return
        if r is None:
            r = vols[v] = {"mounts": 0, "last_mounted": None, "host": None, "drive": None, "have": 0}
        if r.get("host") and m.get("owner") != self.me:
            pass                                # mounted here: its owner is this cluster; ignore a stale owner
        elif m.get("owner_seq", 0) >= r.get("owner_seq", 0):
            r["owner"], r["owner_seq"] = m.get("owner"), m.get("owner_seq", 0)
        for k in SYNC_FIELDS:
            if k not in ("owner", "owner_seq", "ver"):
                r[k] = m.get(k)
        r["ver"] = max(r.get("ver", 0), m.get("ver") or 0)
        if data_path:
            if (m.get("ver") or 0) >= r.get("have", 0):
                os.replace(data_path, self.lib.vol_file(v))
                r["have"] = m.get("ver") or 0
                r["sig"] = self._sig(v)
            else:
                os.remove(data_path)
        if sender is not None:
            self.sent.setdefault(sender, {})[v] = self._hash(self.meta(r))      # no echo back to the sender
            if r.get("have", 0) >= r.get("ver", 0):
                self.g["peer_have"].setdefault(sender, {})[v] = r["ver"]
        self.lib.save()

    def apply_defs(self, body: dict, sender: str | None = None, force: bool = False):
        """The grid's categories and constructs from a peer: applied when newer."""
        theirs = list(body.get("version") or [0, -1])
        if not force and theirs <= self.defs_version():
            return
        if isinstance(body.get("categories"), dict):
            self.lib.d["categories"] = body["categories"]
        if isinstance(body.get("constructs"), dict):
            self.lib.d["constructs"] = {k: body["constructs"].get(k, {}) for k in CONSTRUCTS}
        self.g["defs"] = {"ver": theirs[0], "by": theirs[1], "hash": self._hash(self.defs())}
        if sender is not None:
            self.sent_defs[sender] = theirs
        self.lib.save()

    def give(self, v: str, to: int) -> dict:
        """Another cluster takes ownership of v (refused while it is mounted here)."""
        r = self.lib.d["volumes"].get(v)
        if not r:
            raise TLError("TL0601E", f"Cluster {self.me} has no volume {v}.")
        if r.get("host"):
            raise TLError("TL0505E", f"Volume {v} is mounted on cluster {self.me}.")
        self.mark_versions()
        r["owner"], r["owner_seq"] = to, r.get("owner_seq", 0) + 1
        self.sent = {c: {k: x for k, x in s.items() if k != v} for c, s in self.sent.items()}
        self.lib.save()
        return {**self.meta(r), "have": r.get("have", 0)}

    # ----------------------------------------------------------- mounting

    async def prepare_mount(self, volser: str = "", scratch: str = ""):
        """Before a mount on this cluster: own the volume (and have its latest
        data). For a scratch mount, own at least one free scratch volume."""
        if not self.active:
            return
        vols = self.lib.d["volumes"]
        if volser:
            r = vols.get(volser.upper())
            if r and r.get("owner", self.me) != self.me:
                await self.take(volser.upper())
            elif r and r.get("have", 0) < r.get("ver", 0):
                await self._fetch(volser.upper())
            return
        cat = (scratch or "").upper()
        free = sorted((r.get("last_mounted") or 0, r.get("created") or 0, v) for v, r in vols.items()
                      if r["category"] == cat and not r.get("host") and not self.lib.held(r))
        if any(vols[v].get("owner", self.me) == self.me for *_, v in free):
            return
        for *_, v in free:
            try:
                await self.take(v)
                return
            except TLError:
                continue

    async def take(self, v: str):
        async with self.lock:
            r = self.lib.d["volumes"][v]
            owner = str(r.get("owner"))
            if int(owner) == self.me:
                return
            m = None
            if owner in self.peers and self.reachable(owner):
                try:
                    m = await self._call(owner, "POST", "/api/grid/takeover", json={"volser": v, "cluster": self.me}, timeout=10)
                except TLError as e:
                    if "TL0505E" in e.text:
                        raise TLError("TL0505E", f"Volume {v} is mounted on cluster {owner}.")
                    raise
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                    self.state.setdefault(owner, {}).update(reachable=False, checked=time.time(), error=str(e))
                    self.lib.event("warning", f"Grid: cluster {owner} ({self.peers[owner].get('name')}) cannot be reached: {e}")
            if m is not None:
                r["owner"], r["owner_seq"] = self.me, m["owner_seq"]
                r["ver"] = max(r.get("ver", 0), m.get("ver") or 0)
                self.lib.event("info", f"Grid: ownership of {v} taken from cluster {owner}")
            elif self.g.get("takeover", {}).get(owner):
                r["owner"], r["owner_seq"] = self.me, r.get("owner_seq", 0) + 1
                self.lib.event("warning", f"Grid: ownership of {v} taken over from cluster {owner}, which cannot be reached "
                                          "(Ownership Takeover Mode)")
            else:
                raise TLError("TL0602E", f"Volume {v} is owned by cluster {owner}, which cannot be reached; mount it there, "
                                         "or put this cluster in Ownership Takeover Mode for that cluster (Grid Summary).")
            self.lib.save()
            if r.get("have", 0) < r.get("ver", 0):
                await self._fetch(v)
            r["sig"] = self._sig(v)

    async def _fetch(self, v: str):
        """The latest copy of v from a cluster that has it."""
        r = self.lib.d["volumes"][v]
        for cid in list(self.peers):
            if not self.reachable(cid):
                continue
            try:
                body, headers = await self._call(cid, "GET", f"/api/grid/volume/{v}")
            except Exception:       # noqa: BLE001 - another cluster may have it
                continue
            if int(headers.get("X-Grid-Have", "0")) >= r.get("ver", 0):
                tmp = self.lib.vol_file(v) + ".grid"
                with open(tmp, "wb") as f:
                    f.write(body)
                os.replace(tmp, self.lib.vol_file(v))
                r["have"] = r["ver"]
                r["sig"] = self._sig(v)
                self.lib.save()
                return
        raise TLError("TL0604E", f"No cluster that can be reached has the latest copy of {v} (version {r.get('ver')}).")

    # --------------------------------------------------- joining, settings

    async def join(self, url: str, key: str, my_url: str, fingerprint: str = ""):
        """Join the grid of the cluster at url (its grid key; for https://, its
        certificate is pinned: the fingerprint given, or the one it shows)."""
        if self.lib.d["volumes"]:
            raise TLError("TL0605E", "A cluster joins a grid with no volumes: delete them first.")
        if self.active:
            raise TLError("TL0606E", "This cluster is in a grid already.")
        url = url.rstrip("/")
        try:
            fp = await tls.pin(url, fingerprint)
        except (ValueError, OSError, asyncio.TimeoutError) as e:
            raise TLError("TL0609E", f"The cluster at {url}: {e}")
        self.peers["?"] = {"url": url, "key": key, "name": "?", "fingerprint": fp}
        try:
            me = {"url": my_url.rstrip("/"), "key": self.g["key"], "name": self.lib.d["name"],
                  "library_id": self.lib.d["library_id"], "your_fingerprint": fp}
            res = await self._call("?", "POST", "/api/grid/join", json=me)
        finally:
            self.peers.pop("?", None)
        self.g["cluster_id"] = res["cluster_id"]
        self.lib.d["composite_id"] = res["composite_id"]
        self.set_peers(res["peers"])
        self.apply_defs(res["defs"], str(res["defs"]["from"]), force=True)    # the grid's definitions replace this cluster's
        self.lib.event("info", f"Joined the grid of composite library {res['composite_id']} as cluster {res['cluster_id']}")
        self.lib.save()

    def set_peers(self, peers: list):
        old = self.peers
        self.g["peers"] = {str(p["cluster_id"]): {**{k: p.get(k, "") for k in ("url", "key", "name", "library_id")},
                                                  "fingerprint": p.get("fingerprint") or old.get(str(p["cluster_id"]), {}).get("fingerprint", "")}
                           for p in peers if int(p["cluster_id"]) != self.me}
        self.lib.save()

    def all_clusters(self) -> list:
        return [{"cluster_id": self.me, "url": self.g.get("url", ""), "key": self.g["key"], "name": self.lib.d["name"],
                 "library_id": self.lib.d["library_id"], "fingerprint": self.g.get("fingerprint", "")}] + [
            {"cluster_id": int(c), **p} for c, p in self.peers.items()]

    async def accept(self, body: dict, url_used: str) -> dict:
        """A cluster joins this one's grid."""
        ids = {self.me, *map(int, self.peers)}
        if len(ids) >= MAX_CLUSTERS:
            raise TLError("TL0607E", f"A grid has at most {MAX_CLUSTERS} clusters.")
        cid = min(i for i in range(MAX_CLUSTERS) if i not in ids)
        try:
            fp = await tls.pin(str(body["url"]))
        except (ValueError, OSError, asyncio.TimeoutError) as e:
            raise TLError("TL0609E", f"This cluster cannot reach the joining cluster at {body['url']}: {e}")
        self.g["url"] = self.g.get("url") or url_used
        if body.get("your_fingerprint") and not self.g.get("fingerprint"):
            self.g["fingerprint"] = str(body["your_fingerprint"])        # as the joining cluster saw it
        self.peers[str(cid)] = {"url": str(body["url"]), "key": str(body["key"]), "name": str(body.get("name", "?")),
                                "library_id": str(body.get("library_id", "")), "fingerprint": fp}
        self.lib.event("info", f"Grid: cluster {cid} ({body.get('name')}) joined")
        self.lib.save()
        allc = self.all_clusters()
        for other in list(self.peers):
            if other != str(cid):
                try:
                    await self._call(other, "POST", "/api/grid/peers", json={"clusters": allc})
                except Exception:       # noqa: BLE001 - it learns at its next join
                    pass
        return {"cluster_id": cid, "composite_id": self.lib.d["composite_id"], "peers": allc,
                "defs": {**self.defs(), "version": self.defs_version(), "from": self.me}}

    def set_takeover(self, cid: str, on: bool, user: str = ""):
        if cid not in self.peers:
            raise TLError("TL0608E", f"There is no cluster {cid} in the grid.")
        self.g.setdefault("takeover", {})[cid] = bool(on)
        self.lib.event("warning" if on else "info", f"Ownership Takeover Mode for cluster {cid} "
                                                    f"{'enabled' if on else 'disabled'}", user)
        self.lib.save()

    def view(self) -> dict:
        vols = self.lib.d["volumes"]
        return {"cluster_id": self.me, "active": self.active, "clusters": [
            {"cluster_id": self.me, "name": self.lib.d["name"], "library_id": self.lib.d["library_id"], "self": True,
             "reachable": True, "owned": sum(1 for r in vols.values() if r.get("owner", self.me) == self.me)}] + [
            {"cluster_id": int(c), "name": p.get("name"), "library_id": p.get("library_id"), "url": p["url"],
             "reachable": self.reachable(c), "error": self.state.get(c, {}).get("error"),
             "takeover": bool(self.g.get("takeover", {}).get(c)), "queue": len(self.queue(c)) if self.reachable(c) else None,
             "owned": sum(1 for r in vols.values() if str(r.get("owner")) == c)}
            for c, p in sorted(self.peers.items())]}
