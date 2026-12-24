"""Customize Scheduled Operations: CPC operations run at a set time.

After the HMC Operations Guide (SC28-6919, "Customize Scheduled Operations",
server tasks) and the SE Operations Guide (SC28-6920, p. 86).  An operation
is scheduled to run once, or to repeat: on chosen days of the week
(optional), with an interval between occurrences, a given number of times.
The window lists each operation's object (the CPC), date, time, operation
and remaining repetitions.

Of the guides' operations, three act on something here: Activate selected
CPC (with its activation profile, or a chosen reset profile), Deactivate
(Power off) selected CPC, and Backup critical hard disk information (a
Backup Critical Data backup, kept on the SE's disk).  The code change, LPAR
weight, time source and service data operations have nothing to act on.  The SE keeps and runs the
schedule, so it runs while no HMC is connected; the HMC's task works on the
schedules of the SEs of the selected CPCs.

Dates and times are wall-clock times in the time zone of the browser that
set the operation up, so a daily operation stays at the same time of day
across daylight saving changes.  An occurrence missed while the SE was not
running is skipped (the console's hardware messages say so).
"""

import asyncio
import datetime as dt
import re
import secrets
import time
import zoneinfo

from aiohttp import web

OPERATIONS = {
    "activate": "Activate selected CPC",
    "deactivate": "Deactivate (Power off) selected CPC",
    "backup": "Backup critical hard disk information",
}
MAX_OPERATIONS = 100
MAX_REPETITIONS = 999
MAX_INTERVAL = 365
TICK = 10                       # seconds between checks
LATE = 120                      # an occurrence this late is still run, not missed
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _error(status, text):
    return web.json_response({"error": text}, status=status)


def _zone(name):
    try:
        return zoneinfo.ZoneInfo(name)
    except Exception:
        return dt.timezone.utc


def _epoch(op) -> float:
    """When an operation's next occurrence is, as a time stamp."""
    when = dt.datetime.fromisoformat(op["next"])
    return when.replace(tzinfo=_zone(op["tz"])).timestamp()


def first(start: dt.datetime, rep: dict | None) -> dt.datetime:
    """The first occurrence at or after start: start itself, unless the
    operation repeats on days of the week and start is not one of them."""
    if rep and rep.get("weekdays"):
        d = start
        for _ in range(7 * rep["interval"] + 7):
            if _fits(d, start, rep):
                return d
            d += dt.timedelta(days=1)
    return start


def _fits(d: dt.datetime, start: dt.datetime, rep: dict) -> bool:
    """Whether a date is an occurrence day of an operation repeating on days
    of the week, every interval weeks counted from the start's week."""
    if d.weekday() not in rep["weekdays"]:
        return False
    week0 = start.date() - dt.timedelta(days=start.weekday())
    week = d.date() - dt.timedelta(days=d.weekday())
    return ((week - week0).days // 7) % rep["interval"] == 0


def following(cur: dt.datetime, start: dt.datetime, rep: dict) -> dt.datetime:
    """The occurrence after cur."""
    if rep.get("weekdays"):
        d = cur + dt.timedelta(days=1)
        for _ in range(7 * rep["interval"] + 7):
            if _fits(d, start, rep):
                return d
            d += dt.timedelta(days=1)
        raise ValueError("no next occurrence")
    step = rep["interval"] * (7 if rep.get("unit") == "weeks" else 1)
    return cur + dt.timedelta(days=step)


def describe(rep: dict | None) -> str:
    if not rep:
        return "One time only"
    n = rep["interval"]
    if rep.get("weekdays"):
        days = ", ".join(DAYS[d] for d in sorted(rep["weekdays"]))
        every = "every week" if n == 1 else f"every {n} weeks"
        return f"On {days}, {every}; {rep['count']} times"
    unit = rep.get("unit", "days")
    every = f"every {unit[:-1]}" if n == 1 else f"every {n} {unit}"
    return f"{every[0].upper()}{every[1:]}; {rep['count']} times"


class Invalid(Exception):
    """A request to schedule an operation that is refused: (status, text)."""

    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status = status


def new_operation(body: dict, profiles, user: str, scheduled: int) -> dict:
    """The entry of an operation to schedule, from the task's request: its
    operation, reset profile (activate), date, time, time zone and repetition.
    profiles are the CPC's reset profiles' names, scheduled the number of
    operations already scheduled."""
    op = str(body.get("operation", ""))
    if op not in OPERATIONS:
        raise Invalid(400, "Select an operation")
    profile = ""
    if op == "activate":
        profile = str(body.get("profile") or "").upper()
        if profile and profile not in {p.upper() for p in profiles}:
            raise Invalid(400, f"There is no reset profile {profile}")
        profile = next((p for p in profiles if p.upper() == profile), profile)
    tzname = str(body.get("tz") or "UTC")
    if not re.match(r"^[A-Za-z0-9_+\-/]{1,64}$", tzname):
        raise Invalid(400, "Bad time zone")
    try:
        zoneinfo.ZoneInfo(tzname)
    except Exception:
        tzname = "UTC"
    try:
        start = dt.datetime.strptime(f"{body.get('date', '')} {body.get('time', '')}", "%Y-%m-%d %H:%M")
    except ValueError:
        raise Invalid(400, "Enter the date (yyyy-mm-dd) and time (hh:mm) of the operation")
    rep = body.get("repeat")
    if rep:
        try:
            rep = {"weekdays": sorted({int(d) for d in rep.get("weekdays") or []}),
                   "interval": int(rep.get("interval") or 0), "unit": str(rep.get("unit") or "days"),
                   "count": int(rep.get("count") or 0)}
        except (TypeError, ValueError, AttributeError):
            raise Invalid(400, "The interval and repetitions are numbers")
        if any(d not in range(7) for d in rep["weekdays"]):
            raise Invalid(400, "Bad day of the week")
        if rep["weekdays"]:
            rep["unit"] = "weeks"
        if rep["unit"] not in ("days", "weeks"):
            raise Invalid(400, "The interval is in days or weeks")
        if not 1 <= rep["interval"] <= MAX_INTERVAL:
            raise Invalid(400, f"The interval is 1 to {MAX_INTERVAL}")
        if not 2 <= rep["count"] <= MAX_REPETITIONS:
            raise Invalid(400, f"An operation that repeats runs 2 to {MAX_REPETITIONS} times")
    else:
        rep = None
    nxt = first(start, rep)
    if nxt.replace(tzinfo=_zone(tzname)).timestamp() <= time.time():
        raise Invalid(400, "The date and time must be in the future")
    if scheduled >= MAX_OPERATIONS:
        raise Invalid(409, f"At most {MAX_OPERATIONS} operations can be scheduled")
    return {"id": secrets.token_hex(4), "operation": op, "profile": profile, "tz": tzname,
            "start": start.isoformat(timespec="minutes"), "next": nxt.isoformat(timespec="minutes"),
            "repeat": rep, "remaining": rep["count"] if rep else 1,
            "created_by": user, "created": time.time()}


def view(op: dict, obj: str, assigned: str) -> dict:
    """An operation as the task's window shows it; obj is the CPC's name and
    assigned its activation profile."""
    prof = op.get("profile") or ""
    return {
        "id": op["id"], "object": obj, "operation": op["operation"],
        "label": OPERATIONS[op["operation"]], "profile": prof,
        "profile_text": (prof or f"Activation profile ({assigned})") if op["operation"] == "activate" else "",
        "next": op["next"], "tz": op["tz"], "at": _epoch(op), "remaining": op["remaining"],
        "repeat": op.get("repeat"), "repeat_text": describe(op.get("repeat")),
        "created_by": op.get("created_by", ""), "created": op.get("created", 0),
        "last": op.get("last", ""),
    }


def advance(ops: list, op: dict) -> bool:
    """Move an operation to its next occurrence; False when it has none left
    (it is then removed from ops)."""
    op["remaining"] -= 1
    if op["remaining"] <= 0 or not op.get("repeat"):
        ops.remove(op)
        return False
    cur = dt.datetime.fromisoformat(op["next"])
    op["next"] = following(cur, dt.datetime.fromisoformat(op["start"]), op["repeat"]).isoformat(timespec="minutes")
    return True


def due(op: dict, now: float) -> str:
    """Whether an operation is due: "" (not yet), "run" or "missed"."""
    at = _epoch(op)
    if at > now:
        return ""
    return "missed" if now - at > LATE else "run"


class Scheduler:
    def __init__(self, se):
        self.se = se
        self.task = None

    @property
    def ops(self) -> list:
        return self.se.config.data.setdefault("scheduled_operations", [])

    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/schedule", self.get)
        r.add_post("/api/cpcs/{cpc}/schedule", self.add)
        r.add_delete("/api/cpcs/{cpc}/schedule/{id}", self.delete)

    def _cpc(self, request):
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")

    def view(self, op) -> dict:
        return view(op, self.se.cpc.get("name", ""), self.se.reset.assigned)

    async def get(self, request):
        self.se.console.require(request, "scheduled_operations")
        self._cpc(request)
        return web.json_response({
            "object": self.se.cpc.get("name", ""),
            "operations": [{"id": k, "label": v} for k, v in OPERATIONS.items()],
            "profiles": [p["name"] for p in self.se.reset.summary()["reset"]],
            "assigned": self.se.reset.assigned,
            "scheduled": sorted((self.view(op) for op in self.ops), key=lambda v: v["at"]),
        })

    async def add(self, request):
        user, _ = self.se.console.require(request, "scheduled_operations")
        self._cpc(request)
        body = await request.json()
        try:
            entry = new_operation(body, self.se.reset.profiles(), user, len(self.ops))
        except Invalid as e:
            return _error(e.status, str(e))
        op, tzname, rep = entry["operation"], entry["tz"], entry["repeat"]
        self.ops.append(entry)
        self.se.config.save()
        self.se.console.log_event(user, f"Scheduled {OPERATIONS[op]} of {self.se.cpc.get('name')} at "
                                        f"{entry['next'].replace('T', ' ')} ({tzname}): {describe(rep)}")
        await self.se._emit({"type": "schedule"})
        return web.json_response(self.view(entry))

    async def delete(self, request):
        user, _ = self.se.console.require(request, "scheduled_operations")
        self._cpc(request)
        oid = request.match_info["id"]
        op = next((o for o in self.ops if o["id"] == oid), None)
        if not op:
            return _error(404, "No such scheduled operation")
        self.ops.remove(op)
        self.se.config.save()
        self.se.console.log_event(user, f"Deleted the scheduled {OPERATIONS[op['operation']]} at "
                                        f"{op['next'].replace('T', ' ')}")
        await self.se._emit({"type": "schedule"})
        return web.json_response({"ok": True})

    # -------------------------------------------------------------- running

    def start(self):
        self.task = asyncio.create_task(self._loop())

    async def stop(self):
        if self.task:
            self.task.cancel()

    async def _loop(self):
        while True:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception as e:      # keep the scheduler alive
                self.se.console.log_event("SCHEDULE", f"Scheduler error: {e}")
            await asyncio.sleep(TICK)

    def _advance(self, op) -> bool:
        return advance(self.ops, op)

    async def check(self, now: float | None = None):
        now = now or time.time()
        changed = False
        for op in list(self.ops):
            when = due(op, now)
            if not when:
                continue
            what = f"{OPERATIONS[op['operation']]} of {self.se.cpc.get('name')} scheduled for {op['next'].replace('T', ' ')}"
            if when == "missed":
                await self.se.console.console_message("SE0042W", f"{what} was missed: the Support Element was not running")
                self._advance(op)
                changed = True
                continue
            if self.se.reset.busy and op["operation"] != "backup":
                continue                # try again on the next check
            await self._run(op, what)
            op["last"] = what
            self._advance(op)
            changed = True
        if changed:
            self.se.config.save()
            await self.se._emit({"type": "schedule"})

    async def _run(self, op, what):
        reset = self.se.reset
        action = op["operation"]
        if action == "backup":
            self.se.console.log_event("SCHEDULE", f"Running {what}")
            try:
                bid, _ = self.se.backup.make("SCHEDULE")
                await self.se.console.console_message("SE0040I", f"{what}: backup {bid} made")
            except OSError as e:
                await self.se.console.console_message("SE0041E", f"{what}: {e}")
            return
        name = ""
        if action == "activate":
            name = op.get("profile") or reset.assigned
            if name not in reset.profiles():
                await self.se.console.console_message("SE0041E", f"{what} not run: there is no reset profile {name}")
                return
        self.se.console.log_event("SCHEDULE", f"Running {what}")

        async def done(ok, text):
            await self.se.console.console_message("SE0040I" if ok else "SE0041E", f"{what}: {text}")

        reset.start(action, name, "SCHEDULE", done=done)
