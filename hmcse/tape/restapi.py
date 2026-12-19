"""The TS7700 RESTful API (IBM TS7700 Release 6.0 Guide, SG24-8464, chapter 17).

https://<console>/api/v<x>/<endpoint>: POST /api/v1/token gives a session token
(user ID and password of the console, or renew with a token that is still
valid); every other endpoint is GET only, with the token as a bearer token. A
response is {"metadata": {...}, "data": [...]}; a query takes filters
(attribute=value, joined with &; a nested attribute as parent.child), sort
(sort=attribute or sort=-attribute) and pagination (limit=x&offset=y, both).
A request with Content-Type: text/csv gets CSV. GET /api/docs gives the API
description document (YAML). An error is {"message": ..., "statusCode": n}.

The endpoint names the guide shows are used (clusters, categories, the
construct endpoints such as dataClasses); the attributes of the others follow
the same style. Like the real API it reads; changes are made in the
Management Interface, by the hosts, or with LIBRARY REQUEST."""
import csv
import io
import json
import secrets
import time

from aiohttp import web

from .model import CONSTRUCTS, DAMAGED, DRIVES, INSERT, MTM, drive_name

PRODUCT = "TS7760"


def _iso(t) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else None


def _fail(status: int, message: str):
    return web.json_response({"message": message, "statusCode": status}, status=status)


# endpoint -> (description, the attributes and their types): the API description
# document and the CSV columns are made from this.
ENDPOINTS = {
    "clusters": ("The clusters of the grid (one: this console).", {
        "id": "integer", "name": "string", "description": "string", "product": "string", "mtm": "string",
        "sn": "string", "distributedLibrarySeqNum": "string", "compositeLibrarySeqNum": "string",
        "state": "string", "fenced": "string", "clusterFamily": "string", "microcodeLevel": "string",
        "licensedVirtualDrives": "integer", "gridEnabled": "boolean", "physicalTapeEnabled": "boolean",
        "cloudEnabled": "boolean", "objectEnabled": "boolean", "installedCapacity": "number",
        "usedCapacity": "number", "premigrationQueue": "integer"}),
    "categories": ("Scratch, private and system categories with their volume counts.", {
        "category": "string", "name": "string", "type": "string", "privateCategory": "string",
        "expireTime": "integer", "expireHold": "boolean", "virtualVolumes": "integer",
        "virtualVolumesExpired": "integer", "owningClusters": "array"}),
    "virtualVolumes": ("The virtual volumes.", {
        "volser": "string", "mediaType": "string", "category": "string", "state": "string",
        "residency": "string", "sizeBytes": "integer", "mounted": "boolean", "virtualDrive": "string",
        "host": "string", "mounts": "integer", "lastMounted": "string", "lastWritten": "string", "created": "string",
        "storageGroup": "string", "managementClass": "string", "storageClass": "string", "dataClass": "string",
        "logicalWorm": "boolean", "wormId": "string", "expireHoldUntil": "string", "physicalVolume": "string",
        "owningCluster": "integer"}),
    "virtualDrives": ("The 256 virtual 3490E drives.", {
        "address": "string", "controlUnit": "string", "unitAddress": "string", "hostDeviceNumber": "string",
        "state": "string", "mountedVolume": "string", "host": "string", "mountType": "string",
        "mountedSince": "string", "previousVolume": "string"}),
    "storageGroups": ("Storage group constructs.", {"name": "string", "description": "string", "virtualVolumes": "integer"}),
    "managementClasses": ("Management class constructs.", {"name": "string", "description": "string", "virtualVolumes": "integer"}),
    "storageClasses": ("Storage class constructs.", {"name": "string", "description": "string", "tapePartition": "string",
                                                     "virtualVolumes": "integer"}),
    "dataClasses": ("Data class constructs.", {"name": "string", "description": "string", "logicalWorm": "boolean",
                                               "virtualVolumes": "integer"}),
    "events": ("The console's events, oldest first.", {"time": "string", "severity": "string", "text": "string",
                                                        "user": "string"}),
}
CONSTRUCT_ENDPOINTS = {"storageGroups": "sg", "managementClasses": "mc", "storageClasses": "sc", "dataClasses": "dc"}


class RestAPI:
    """The /api/v1 and /api/v2 routes of a tape library console (server.TapeServer)."""

    def __init__(self, server):
        self.server = server
        self.tokens: dict[str, dict] = {}       # token -> {"user", "expires"}

    @property
    def lib(self):
        return self.server.lib

    def add_routes(self, r):
        r.add_post("/api/v1/token", self.token)
        r.add_get("/api/docs", self.docs)
        for v in ("v1", "v2"):
            for ep in ENDPOINTS:
                r.add_get(f"/api/{v}/{ep}", self._endpoint(ep))

    # ------------------------------------------------------------ tokens

    def _lifetime(self) -> float:
        return self.lib.d.get("logout_minutes", 30) * 60     # the MI's session timeout, as on a TS7700

    def _user(self, request) -> str | None:
        auth = request.headers.get("Authorization", "")
        tok = auth[7:].strip() if auth.startswith("Bearer ") else ""
        t = self.tokens.get(tok)
        if not t:
            return None
        u = self.lib.d["users"].get(t["user"])
        if time.time() > t["expires"] or not u or u["state"] == "locked":
            self.tokens.pop(tok, None)
            return None
        return t["user"]

    def _issue(self, user: str):
        now = time.time()
        for k, t in list(self.tokens.items()):
            if now > t["expires"]:
                del self.tokens[k]
        tok = secrets.token_urlsafe(48)
        self.tokens[tok] = {"user": user, "expires": now + self._lifetime()}
        return tok, self.tokens[tok]["expires"]

    async def token(self, request):
        """A session token: from a user ID and password, or a renewal of a
        token that has not expired (no body needed)."""
        received = time.time()
        user = self._user(request)
        if user:
            how = "renewed"
        else:
            try:
                body = await request.json()
            except (ValueError, UnicodeDecodeError):
                body = {}
            name, pw = str((body or {}).get("username", "")).strip(), str((body or {}).get("password", ""))
            u, _ = self.lib.login(name, pw) if name else (None, "")
            if not u:
                self.lib.event("warning", f"Failed RESTful API logon for {name[:16] or '(none)'} from {request.remote}")
                self.lib.save()
                return _fail(401, "The user name or password is not valid.")
            if u.get("must_change"):
                return _fail(403, "The password of this user must be changed first: log on to the Management Interface.")
            user, how = name, "created"
        tok, expires = self._issue(user)
        self.lib.event("info", f"RESTful API token {how} for {user} from {request.remote}", user)
        self.lib.save()
        return self._respond(request, received, [{"expireTime": _iso(expires), "token": tok}])

    # --------------------------------------------------------- responses

    def _respond(self, request, received, data, endpoint=None):
        if endpoint and request.headers.get("Content-Type", "").split(";")[0].strip().lower() == "text/csv":
            cols = list(ENDPOINTS[endpoint][1])
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(cols)
            for row in data:
                w.writerow([json.dumps(row.get(c)) if isinstance(row.get(c), (list, dict))
                            else ("" if row.get(c) is None else str(row.get(c)).lower() if isinstance(row.get(c), bool)
                                  else row.get(c)) for c in cols])
            return web.Response(text=buf.getvalue(), content_type="text/csv")
        return web.json_response({"metadata": {"responseSent": _iso(time.time()),
                                               "request": f"{request.method} {request.url}",
                                               "resources": len(data), "requestReceived": _iso(received)},
                                  "data": data})

    def _endpoint(self, ep: str):
        async def handler(request):
            received = time.time()
            if not self._user(request):
                return _fail(401, "The token has expired, is invalid or missing.")
            rows = getattr(self, "_" + ep)() if ep not in CONSTRUCT_ENDPOINTS else self._constructs(ep)
            try:
                rows = query(rows, request.query, ENDPOINTS[ep][1])
            except ValueError as e:
                return _fail(400, str(e))
            return self._respond(request, received, rows, ep)
        return handler

    async def docs(self, request):
        """The API description document (OpenAPI, as YAML)."""
        if not self._user(request):
            return _fail(401, "The token has expired, is invalid or missing.")
        return web.Response(text=description(self.lib.d["name"]), content_type="application/yaml")

    # --------------------------------------------------------- resources

    def _clusters(self):
        lib, d = self.lib, self.lib.d
        s = lib.summary()
        return [{"id": 0, "name": d["name"], "description": d.get("desc", ""), "product": PRODUCT, "mtm": MTM.replace("-", ""),
                 "sn": d["serial"], "distributedLibrarySeqNum": d["library_id"], "compositeLibrarySeqNum": d["composite_id"],
                 "state": "online" if d.get("cluster_state", "online") == "online" else "servicePrep", "fenced": "no",
                 **({"id": self.server.grid.me} if getattr(self.server, "grid", None) else {}),
                 "clusterFamily": "TAPE" if lib.back.on else "DISK", "microcodeLevel": "8.60.0.0",
                 "licensedVirtualDrives": DRIVES, "gridEnabled": bool(self._peers()), "physicalTapeEnabled": bool(lib.back.on),
                 "cloudEnabled": False, "objectEnabled": False,
                 "installedCapacity": round(s["cache_size"] / 1e12, 2), "usedCapacity": round(s["cache_used"] / 1e12, 2),
                 "premigrationQueue": s["premigration_queue"]}] + self._peers()

    def _peers(self):
        """The other clusters of the grid (what this cluster knows of them)."""
        g = getattr(self.server, "grid", None)
        if g is None or not g.active:
            return []
        return [{"id": c["cluster_id"], "name": c["name"], "description": "", "product": PRODUCT, "mtm": MTM.replace("-", ""),
                 "sn": None, "distributedLibrarySeqNum": c.get("library_id"), "compositeLibrarySeqNum": self.lib.d["composite_id"],
                 "state": "online" if c["reachable"] else "unreachable", "fenced": "no", "clusterFamily": None,
                 "microcodeLevel": None, "licensedVirtualDrives": DRIVES, "gridEnabled": True, "physicalTapeEnabled": None,
                 "cloudEnabled": False, "objectEnabled": False, "installedCapacity": None, "usedCapacity": None,
                 "premigrationQueue": None} for c in g.view()["clusters"] if not c.get("self")]

    def _categories(self):
        lib, d = self.lib, self.lib.d
        out = []
        cats = [(c, x) for c, x in sorted(d["categories"].items())] + [(INSERT, {"name": "Insert", "system": True}),
                                                                       (DAMAGED, {"name": "Damaged", "system": True})]
        for c, x in cats:
            vols = [r for r in d["volumes"].values() if r["category"] == c]
            expired = sum(1 for r in vols if r.get("expired"))
            out.append({"category": c, "name": x.get("name", ""),
                        "type": "system" if x.get("system") else "scratch" if x.get("scratch") else "private",
                        "privateCategory": x.get("private") or None,
                        "expireTime": int(x["expire_hours"]) if x.get("expire_hours") else 0,
                        "expireHold": bool(x.get("expire_hold")), "virtualVolumes": len(vols),
                        "virtualVolumesExpired": expired,
                        "owningClusters": [{"cluster": 0, "virtualVolumes": len(vols), "virtualVolumesExpired": expired}]})
        return out

    def _virtualVolumes(self):
        lib = self.lib
        out = []
        for v in sorted(lib.d["volumes"]):
            r = lib.vol_row(v)
            out.append({"volser": v, "mediaType": r.get("media"), "category": r["category"], "state": r["state"],
                        "residency": r.get("storage"), "sizeBytes": r.get("size", 0), "mounted": bool(r.get("host")),
                        "virtualDrive": r.get("drive_name"), "host": r.get("host_name"), "mounts": r.get("mounts", 0),
                        "lastMounted": _iso(r.get("last_mounted")), "lastWritten": _iso(r.get("written")),
                        "created": _iso(r.get("created")), "storageGroup": r.get("sg") or None,
                        "managementClass": r.get("mc") or None, "storageClass": r.get("sc") or None,
                        "dataClass": r.get("dc") or None, "logicalWorm": bool(r.get("worm")), "wormId": r.get("worm_id"),
                        "expireHoldUntil": _iso(r.get("held_until")), "physicalVolume": r.get("pvol"), "owningCluster": 0})
        return out

    def _virtualDrives(self):
        out = []
        for x in self.lib.drive_rows():
            out.append({"address": drive_name(x["id"]), "controlUnit": x["cuadd"], "unitAddress": x["unitadd"],
                        "hostDeviceNumber": x["devnum"] or None, "state": x["state"].lower(),
                        "mountedVolume": x["volume"], "host": x["host_name"],
                        "mountType": ("scratch" if x["scratch"] else "specific") if x["volume"] else None,
                        "mountedSince": _iso(x["since"]), "previousVolume": x["previous"]})
        return out

    def _constructs(self, ep: str):
        k = CONSTRUCT_ENDPOINTS[ep]
        vols = self.lib.d["volumes"].values()
        out = []
        for n, c in sorted(self.lib.d["constructs"][k].items()):
            row = {"name": n, "description": c.get("desc", "")}
            if k == "sc":
                row["tapePartition"] = c.get("partition") or "CP1"
            if k == "dc":
                row["logicalWorm"] = bool(c.get("worm"))
            row["virtualVolumes"] = sum(1 for r in vols if r.get(k) == n)
            out.append(row)
        return out

    def _events(self):
        return [{"time": _iso(e.get("time")), "severity": e.get("severity"), "text": e.get("text"),
                 "user": e.get("user") or None} for e in self.lib.d.get("events", [])]


# ---------------------------------------------------------- query, filter, sort

def _value(row, key):
    """The values of key in row: a nested key (parent.child) gives one per
    child of a list."""
    if "." not in key:
        return [row.get(key)]
    parent, child = key.split(".", 1)
    p = row.get(parent)
    items = p if isinstance(p, list) else [p] if isinstance(p, dict) else []
    return [v for it in items for v in _value(it, child)]


def _matches(v, want: str) -> bool:
    if isinstance(v, bool):
        return want.lower() == ("true" if v else "false")
    if v is None:
        return want == ""
    if isinstance(v, (int, float)):
        try:
            return float(want) == float(v)
        except ValueError:
            return False
    return str(v).lower() == want.lower()


def query(rows: list, params, attrs: dict) -> list:
    """Filter (attribute=value, all of them), sort and paginate, as the TS7700
    API: limit and offset go together; sort=attr or sort=-attr."""
    for k, want in params.items():
        if k in ("sort", "limit", "offset"):
            continue
        if k.split(".", 1)[0] not in attrs:
            raise ValueError(f"The attribute {k} is not valid for this endpoint.")
        rows = [r for r in rows if any(_matches(v, want) for v in _value(r, k))]
    if "sort" in params:
        key = params["sort"]
        rev = key.startswith("-")
        key = key.lstrip("-")
        if key not in attrs:
            raise ValueError(f"The sort attribute {key} is not valid for this endpoint.")
        has = [r for r in rows if r.get(key) is not None and not isinstance(r.get(key), (list, dict))]
        rows = sorted(has, key=lambda r: r[key], reverse=rev) + [r for r in rows if r not in has]   # without it: last
    if ("limit" in params) != ("offset" in params):
        raise ValueError("limit and offset are used together.")
    if "limit" in params:
        try:
            limit, offset = int(params["limit"]), int(params["offset"])
        except ValueError:
            raise ValueError("limit and offset are whole numbers.") from None
        if limit < 1 or offset < 0:
            raise ValueError("limit is 1 or more and offset 0 or more.")
        rows = rows[offset:offset + limit]
    return rows


def description(name: str) -> str:
    """The API description document: OpenAPI 3, written as YAML."""
    y = ["openapi: 3.0.3", "info:", f"  title: TS7700 RESTful API ({name}, HERC-SE)", "  version: '1'",
         "servers:", "  - url: /api", "components:", "  securitySchemes:", "    token:", "      type: http",
         "      scheme: bearer", "security:", "  - token: []", "paths:",
         "  /v1/token:", "    post:", "      summary: Create a session token (username, password) or renew a valid one",
         "      security: []", "      responses:", "        '200': {description: data[0].token and data[0].expireTime}",
         "        '401': {description: The user name or password is not valid}"]
    for ep, (desc, attrs) in ENDPOINTS.items():
        y += [f"  /v1/{ep}:", "    get:", f"      summary: {desc}", "      parameters:"]
        for a, t in attrs.items():
            y += [f"        - {{name: {a}, in: query, required: false, schema: {{type: {'string' if t == 'array' else t}}}}}"]
        y += ["        - {name: sort, in: query, required: false, schema: {type: string}}",
              "        - {name: limit, in: query, required: false, schema: {type: integer}}",
              "        - {name: offset, in: query, required: false, schema: {type: integer}}",
              "      responses:", "        '200':", "          description: metadata and data", "          content:",
              "            application/json:", "              schema:", "                type: object", "                properties:",
              "                  metadata: {type: object}", "                  data:", "                    type: array",
              "                    items:", "                      type: object", "                      properties:"]
        y += [f"                        {a}: {{type: {t}}}" for a, t in attrs.items()]
        y += ["            text/csv: {schema: {type: string}}",
              "        '400': {description: An attribute, sort or pagination is not valid}",
              "        '401': {description: The token has expired, is invalid or missing}"]
    return "\n".join(y) + "\n"
