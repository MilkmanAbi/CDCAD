"""Several agents on one project: claims on parts, the queue for them, and the log of what happened.

Everything here lives in ``.cdcad/team.db``, which appears with the first claim. The sources stay
in the project's files: without the database only claims, the log and check results are lost.

Two locks, never confused: the *commit lock* (project_store.project_lock) is held for the
milliseconds of a write, a *claim* for the minutes an agent works on a part. Whoever needs both the
commit lock and the database takes the commit lock first.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import secrets
import sys
import time

from ._common import CADError
from .project_model import safe_name

METADATA = ".cdcad"
FILE = "team.db"
EVERYTHING = "*"
LEASE = 15*60      # a claim nobody uses for this long may be passed on
WAITER = 5*60      # someone in the queue who is not heard of for this long loses the place
RESERVED = 2*60    # time to answer when it is one's turn
LEASES = (30, 24*3600)
shared = False     # serve and mcp set this: they answer one request at a time, so they must not wait

TABLES = """
create table if not exists meta(key text primary key, value);
create table if not exists claims(id integer primary key autoincrement, name text, ticket text unique, who text, why text,
    state text, objects text, created real, seen real, lease real, start_event integer, news integer, ended text);
create table if not exists events(id integer primary key autoincrement, time real, kind text, who text, claim text,
    revision text, history text, data text);
create table if not exists results(part text, checker text, version text, spec text, result text, note text, revision text,
    time real, primary key(part, checker, version, spec));
create index if not exists live on claims(state) where state != 'ended';
"""


def active(root):
    """Whether anybody ever claimed something here. All that work alone costs."""
    return (Path(root)/".cdcad"/FILE).exists()


def seconds(text):
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*(s|m|min|h)?\s*", str(text))
    if not match:
        raise CADError(f"Not a time: {text}", hint="for example 90s, 15m or 1h")
    return float(match[1])*{"s": 1, None: 1, "m": 60, "min": 60, "h": 3600}[match[2]]


def spoken(duration):
    duration = max(0, round(duration))
    return f"{duration} s" if duration < 100 else f"{round(duration/60)} min" if duration < 6000 else f"{duration/3600:.1f} h"


class Team:
    """An open team database. Use ``opened``."""

    def __init__(self, root, create):
        import sqlite3
        self.root = Path(root).resolve()
        self.file = self.root/".cdcad"/FILE
        if not (self.root/"project.json").is_file():
            raise CADError(f"No project.json at {self.root}; initialize a project first")
        fresh = not self.file.exists()
        if fresh and not create:
            raise CADError("Nobody works on this project as a team yet", hint="cdcad project claim DIR PART starts it")
        self.db = sqlite3.connect(self.file, timeout=10, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        try:
            if fresh or not self._ready():
                self._create()
            self.db.execute("pragma synchronous=normal")
            self._same_computer()
        except BaseException:
            self.db.close()
            raise

    def _ready(self):
        return self.db.execute("select 1 from sqlite_master where name='results'").fetchone() is not None

    def _create(self):
        import sqlite3
        end = time.monotonic() + 10
        while True:  # changing the journal mode does not wait for others by itself
            try:
                self.db.execute("pragma journal_mode=wal")
                break
            except sqlite3.OperationalError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.02)
        self.db.execute("begin immediate")
        for statement in TABLES.split(";"):
            if statement.strip():
                self.db.execute(statement)
        self.db.execute("insert or ignore into meta values('computer', ?)", (_computer(),))
        self.db.execute("commit")

    def _same_computer(self):
        where = self.get("computer")
        if where == _computer():
            return
        if self.db.execute("select 1 from claims where state != 'ended'").fetchone():
            raise CADError(f"A team is at work on this project from another system ({where}); this is {_computer()}",
                           hint="locks don't work between computers, or between Windows and WSL: use one of them for all agents. If that "
                                "team is gone, delete .cdcad/team.db; the project itself is not in it")
        self.db.execute("insert or replace into meta values('computer', ?)", (_computer(),))

    def get(self, key, default=None):
        row = self.db.execute("select value from meta where key=?", (key,)).fetchone()
        return row[0] if row else default

    # ---- time

    def now(self):
        """The time, inside a write. When the clock was set back, no time has passed for claims."""
        real, last = time.time(), self.get("now", 0)
        if real < last - 1:
            self.db.execute("update claims set seen=seen-?, created=created-? where state!='ended'", (last - real, last - real))
        self.db.execute("insert or replace into meta values('now', ?)", (real,))
        return real

    @contextmanager
    def writing(self):
        """One transaction, alone. Everything inside happens or nothing does."""
        self.db.execute("begin immediate")
        try:
            yield
        except BaseException:
            self.db.execute("rollback")
            raise
        self.db.execute("commit")

    # ---- the queue

    def live(self):
        rows = self.db.execute("select * from claims where state!='ended' order by id").fetchall()
        return [{**row, "objects": json.loads(row["objects"])} for row in map(dict, rows)]

    def advance(self, now, live=None):
        """Drop who is gone and give what is free to the next in line. First come, first served for
        every part; a claim on several parts gets all of them at once or none."""
        claims = self.live() if live is None else live
        for c in claims:
            if c["state"] == "waiting" and now - c["seen"] > WAITER:
                self.end(c, "left the queue without a word")
            elif c["state"] == "reserved" and now - c["seen"] > RESERVED:
                self.end(c, "did not answer when it was their turn")
        claims = [c for c in claims if c["state"] != "ended"]
        for c in claims:
            if c["state"] != "waiting":
                continue
            blocking = [o for o in claims if o is not c and o["state"] != "ended" and clash(o["objects"], c["objects"])
                        and (o["state"] != "waiting" or o["id"] < c["id"])]
            if all(o["state"] == "active" and expired(o, now) for o in blocking):
                for o in blocking:
                    self.end(o, "unused for longer than its lease, and others were waiting")
                c["state"], c["seen"] = "reserved", now
                self.db.execute("update claims set state='reserved', seen=? where id=?", (now, c["id"]))
        return [c for c in claims if c["state"] != "ended"]

    def end(self, claim, why):
        claim["state"], claim["ended"] = "ended", why
        self.db.execute("update claims set state='ended', ended=? where id=?", (why, claim["id"]))
        self.log("released" if why == "released" else "lost", who=claim["who"], claim=claim["name"], parts=claim["objects"], why=why)

    def log(self, kind, who=None, claim=None, revision=None, history=None, **data):
        return self.db.execute("insert into events(time, kind, who, claim, revision, history, data) values(?,?,?,?,?,?,?)",
                               (time.time(), kind, who, claim, revision, history, json.dumps(data))).lastrowid

    def last_event(self):
        return self.db.execute("select coalesce(max(id), 0) from events").fetchone()[0]

    def find(self, ticket):
        row = self.db.execute("select * from claims where ticket=?", (ticket,)).fetchone()
        if row is None:
            named = self.db.execute("select 1 from claims where name=?", (ticket,)).fetchone()
            raise CADError(f"{ticket} is the name of a claim, not its ticket" if named else f"No ticket {ticket} in this project",
                           hint="only who made the claim has the ticket; to edit the part, claim it yourself: cdcad project claim DIR PART --wait 60")
        return {**dict(row), "objects": json.loads(row["objects"])}

    def use(self, ticket, now):
        """The claim of a ticket, its lease renewed. It must still be good."""
        claim = self.find(ticket)
        if claim["state"] == "ended":
            raise CADError(f"Ticket {ticket} is over: {claim['ended']}",
                           hint="claim the part again, and look at it again before you edit: it may have changed")
        if claim["state"] == "reserved":
            claim["state"] = "active"
        self.db.execute("update claims set seen=?, state=? where id=?", (now, claim["state"], claim["id"]))
        claim["seen"] = now
        return claim


def _computer():
    import platform
    return f"{sys.platform}/{platform.node()}"


def expired(claim, now):
    return now - claim["seen"] > claim["lease"]


def clash(a, b):
    if EVERYTHING in a or EVERYTHING in b:
        return True
    return bool({x.casefold() for x in a} & {x.casefold() for x in b})


@contextmanager
def opened(root, create=False):
    import sqlite3
    team = None
    try:
        team = Team(root, create)
        yield team
    except sqlite3.OperationalError as exc:
        raise CADError(f"The team's database is busy or cannot be used: {exc}",
                       hint="try again; it must be on a disk of this computer, not a network drive") from exc
    except sqlite3.DatabaseError as exc:
        raise CADError(f"{METADATA}/{FILE} is damaged: {exc}", hint=f"delete {METADATA}/{FILE}*; claims and check results are lost, the project is not") from exc
    finally:
        if team is not None:
            team.db.close()


# ---- commands

def claim(root, parts, everything=False, who=None, why=None, lease=LEASE, ticket=None, wait=0):
    from .project_store import revision, snapshot
    if everything == bool(parts):
        raise CADError("Name the parts to claim, or use --all for the whole project")
    if not LEASES[0] <= lease <= LEASES[1]:
        raise CADError(f"A lease lasts from {LEASES[0]} s to {LEASES[1]//3600} h")
    state, history = snapshot(root)
    known = [*state["project"]["segments"], *state["project"]["assemblies"]]
    exact = {n.casefold(): n for n in known}
    objects = [EVERYTHING] if everything else list(dict.fromkeys(exact.get(p.casefold(), p) for p in parts))
    new = [] if everything else [safe_name(p) for p in objects if p.casefold() not in exact]
    with opened(root, create=True) as team:
        with team.writing():
            now = team.now()
            if not team.last_event():
                team.log("started", who=who, revision=revision(state), history=history)
            if ticket:
                mine = _extend(team, ticket, objects, now)
            else:
                start = team.last_event()
                ident = team.db.execute("insert into claims(who, why, state, objects, created, seen, lease, start_event, news) "
                                        "values(?,?,'waiting',?,?,?,?,?,?)", (who, why, json.dumps(objects), now, now, lease, start, start)).lastrowid
                name = f"{'all' if everything else objects[0]}-{ident}"  # for everybody to read; the ticket is for its owner
                ticket = f"{name}-{secrets.token_hex(3)}"
                team.db.execute("update claims set name=?, ticket=? where id=?", (name, ticket, ident))
                team.advance(now)
                mine = team.find(ticket)
                if mine["state"] == "reserved":
                    mine = _begin(team, ticket, now)
        if mine["state"] == "waiting" and wait:
            return _wait(team, ticket, wait, new)
        return _answer(team, ticket, new)


def _extend(team, ticket, objects, now):
    """More parts for a ticket, only if they are free: who holds something never waits."""
    mine = team.use(ticket, now)
    if mine["state"] != "active":
        raise CADError(f"Ticket {ticket} is still in the queue", hint="release it and claim all the parts together")
    others = [c for c in team.advance(now) if c["id"] != mine["id"] and clash(c["objects"], objects)]
    if others:
        raise CADError(f"Cannot add to {mine['name']}: " + "; ".join(described(c, now) for c in others),
                       hint=f"to wait for them, release yours and claim all of it together: {' '.join(dict.fromkeys(mine['objects'] + objects))}")
    merged = list(dict.fromkeys(mine["objects"] + objects))
    team.db.execute("update claims set objects=? where id=?", (json.dumps(merged), mine["id"]))
    team.log("claimed", who=mine["who"], claim=mine["name"], parts=objects)
    return team.find(ticket)


def _begin(team, ticket, now):
    mine = team.use(ticket, now)
    team.log("claimed", who=mine["who"], claim=mine["name"], parts=mine["objects"], why=mine["why"])
    return mine


def described(c, now):
    who = f"{c['who']} ({c['name']})" if c["who"] else c["name"]
    parts = "the whole project" if EVERYTHING in c["objects"] else " and ".join(c["objects"])
    purpose = f" for '{c['why']}'" if c["why"] else ""
    if c["state"] == "waiting":
        return f"{who} is in the queue for {parts}{purpose}"
    left = c["lease"] - (now - c["seen"]) if c["state"] == "active" else RESERVED - (now - c["seen"])
    return f"{who} holds {parts}{purpose}, last active {spoken(now - c['seen'])} ago, " + (f"lease ends in {spoken(left)}" if left > 0 else "lease over")


def wait(root, ticket, longest=0):
    with opened(root) as team:
        return _wait(team, ticket, longest)


def _wait(team, ticket, longest, new=()):
    end = time.monotonic() + (0 if shared else longest)
    pause, beat = 0.03, 0.0
    while True:
        if time.monotonic() >= beat:  # a sign of life now and then, not a write per look
            with team.writing():
                now = team.now()
                mine = team.find(ticket)
                if mine["state"] in ("ended", "active"):
                    team.use(ticket, now)  # says why it is over, or renews the lease
                if mine["state"] == "waiting":
                    team.db.execute("update claims set seen=? where id=?", (now, mine["id"]))
                    team.advance(now)
            beat = time.monotonic() + 1
        mine = team.find(ticket)
        if mine["state"] == "reserved":
            with team.writing():
                now = team.now()
                if team.find(ticket)["state"] == "reserved":
                    _begin(team, ticket, now)
            mine = team.find(ticket)
        if mine["state"] == "active" or time.monotonic() >= end:
            return _answer(team, ticket, new)
        if mine["state"] != "ended":
            time.sleep(min(pause, max(0, end - time.monotonic())))
            pause = min(pause*1.3, 0.25)


def _answer(team, ticket, new=()):
    """What an agent needs to know about its ticket."""
    now, mine, live = time.time(), team.find(ticket), team.live()
    parts = ["everything"] if EVERYTHING in mine["objects"] else mine["objects"]
    result = {"ok": True, "granted": mine["state"] == "active", "claim": mine["name"], "ticket": ticket, "parts": parts}
    if new:
        result["new"] = list(new)  # no such part yet, or a misspelt one
    if result["granted"]:
        result["lease"] = spoken(mine["lease"])
        changed = [e for e in events(team, mine["start_event"], kinds=("edit",)) if EVERYTHING in mine["objects"]
                   or clash(e.get("parts", []) + e.get("affected", []), mine["objects"])]
        if changed:
            result["changed_while_waiting"] = [{k: e[k] for k in ("who", "action", "parts") if e.get(k)} for e in changed[-5:]]
        result["next"] = f"edit with --ticket {ticket}, then cdcad project release DIR --ticket {ticket}"
    else:
        ahead = [c for c in live if c["id"] != mine["id"] and clash(c["objects"], mine["objects"])
                 and (c["state"] != "waiting" or c["id"] < mine["id"])]
        result |= {"position": len(ahead), "before_you": [described(c, now) for c in ahead],
                   "next": f"cdcad project wait DIR --ticket {ticket}",
                   "keep_your_place": f"ask again within {spoken(WAITER)}; when it is your turn you have {spoken(RESERVED)} to take it up"}
        if shared:
            result["retry_after"] = 5
    return result


def release(root, ticket=None, name=None, force=False):
    """End a claim, by its ticket, or, for a person who frees a stuck one, by its name."""
    if bool(ticket) == bool(name):
        raise CADError("Give --ticket with your ticket, or --claim NAME --force to end somebody else's claim")
    with opened(root) as team, team.writing():
        now = team.now()
        if name:
            row = team.db.execute("select ticket from claims where name=?", (name,)).fetchone()
            if row is None:
                raise CADError(f"No claim {name}", hint="cdcad project status DIR lists them")
            if not force:
                raise CADError(f"{described(team.find(row[0]), now)}. Ending it stops that agent's work", hint="if it is stuck or gone, add --force")
        mine = team.find(ticket or row[0])
        if mine["state"] == "ended":
            return {"ok": True, "released": False, "claim": mine["name"], "note": f"it was over already: {mine['ended']}"}
        team.end(mine, "ended by someone else, with --force" if name else "released")
        following = [c for c in team.advance(now) if c["state"] == "reserved" and clash(c["objects"], mine["objects"])]
        result = {"ok": True, "released": True, "claim": mine["name"], "parts": mine["objects"]}
        if following:
            result["next_in_line"] = [c["name"] for c in following]
        return result


def events(team, since=0, kinds=None, limit=1000):
    where = "" if kinds is None else f" and kind in ({','.join('?'*len(kinds))})"
    rows = team.db.execute(f"select * from events where id>?{where} order by id limit ?", (since, *(kinds or ()), limit)).fetchall()
    result = []
    for row in map(dict, rows):
        data = json.loads(row.pop("data"))
        result.append({k: v for k, v in {**row, **data}.items() if v is not None})
    return result


# ---- edits

def touched(before, after, plain_before, plain_after):
    """The parts and assemblies an edit changes itself: their source, their entry, or a shared
    value they use. ``plain_*`` are the compiled recipes (None if it does not compile)."""
    old, new = before["project"], after["project"]
    found = []
    for name in dict.fromkeys([*old["segments"], *new["segments"]]):
        same = (old["segments"].get(name) == new["segments"].get(name) and before["segments"].get(name) == after["segments"].get(name)
                and (plain_before is None or _nodes(plain_before, name) == _nodes(plain_after, name)))
        if not same:
            found.append(name)
    return found + [n for n in dict.fromkeys([*old["assemblies"], *new["assemblies"]]) if old["assemblies"].get(n) != new["assemblies"].get(n)]


def _nodes(recipe, name):
    prefix = f"{name}::"
    return [recipe["units"], recipe["solids"].get(f"@{name}")] + [{k: v for k, v in recipe[kind].items() if k.startswith(prefix)} for kind in ("profiles", "solids")]


def affected(recipe, names):
    """Parts and assemblies that change along, because they are attached to these or contain them."""
    uses = {}
    for name, node in recipe["solids"].items():
        if name.startswith("@"):
            uses[name[1:]] = [r[1:] for r in [node.get("target"), *node.get("inputs", [])] if isinstance(r, str) and r.startswith("@")]
    found, grown = set(names), True
    while grown:
        more = {n for n, refs in uses.items() if n not in found and found.intersection(refs)}
        found |= more
        grown = bool(more)
    return [n for n in uses if n in found and n not in names]


class Gate:
    """Lets an edit through only when nobody else holds what it changes."""

    def __init__(self, team, ticket, who):
        self.team, self.ticket, self.who, self.claim = team, ticket, who, None

    def check(self, parts, project=""):
        now = self.team.now()
        if self.ticket:
            self.claim = self.team.use(self.ticket, now)
            if self.claim["state"] != "active":
                raise CADError(f"Ticket {self.ticket} is still in the queue", hint=f"cdcad project wait {project or 'DIR'} --ticket {self.ticket}")
        mine = self.claim["objects"] if self.claim else []
        rest = parts if EVERYTHING not in mine else []
        rest = [p for p in rest if not clash([p], mine)]
        others = [c for c in self.team.advance(now) if (self.claim is None or c["id"] != self.claim["id"]) and c["state"] != "waiting" and (EVERYTHING in c["objects"] or rest and clash(c["objects"], rest))]
        holding = [c for c in others if c["state"] == "reserved" or not expired(c, now)]
        if holding:
            needed = " ".join(dict.fromkeys([*mine, *parts])) or "--all"
            hint = f"cdcad project claim {project or 'DIR'} {needed} --wait 60"
            if self.claim:
                hint = f"this edit changes {', '.join(parts)}. Release yours, then claim them together: {hint}"
            raise CADError("Not changed: " + "; ".join(described(c, now) for c in holding), hint=hint)
        for c in others:  # an unused claim ends here, so its owner cannot come back and overwrite this
            self.team.end(c, "unused for longer than its lease, and somebody else edited the part")

    def record(self, action, revision, history, parts, along):
        who = self.who or (self.claim or {}).get("who")
        self.team.log("edit", who=who, claim=(self.claim or {}).get("name"), revision=revision, history=history, action=action, parts=parts,
                      **({"affected": along} if along else {}))

    def news(self, parts):
        """What others did or found about these parts since this ticket last heard of it."""
        if not self.claim:
            return []
        around, latest = [*self.claim["objects"], *parts], {}
        for e in events(self.team, self.claim["news"], kinds=("edit", "result")):
            if e.get("claim") != self.claim["name"] and clash(e.get("parts", []) + e.get("affected", []), around):
                latest[e["kind"], e.get("who"), *e["parts"]] = {k: e[k] for k in ("kind", "who", "action", "parts", "result", "version", "note") if k in e}
        self.team.db.execute("update claims set news=? where id=?", (self.team.last_event(), self.claim["id"]))
        return [e for e in latest.values() if e["kind"] == "edit" or e["result"] != "pass"][-8:]


@contextmanager
def editing(root, ticket, who):
    """Wraps the write of an edit whose caller holds the commit lock. No claim changes hands
    between the check and the end of the write."""
    with opened(root) as team, team.writing():
        yield Gate(team, ticket, who)


# ---- overview

def status(root):
    from .project_store import revision, snapshot
    state, _ = snapshot(root)
    current = revision(state)
    m = state["project"]
    result = {"ok": True, "project": m["name"], "revision": current,
              "parts": list(m["segments"]), "assemblies": list(m["assemblies"])}
    if not active(root):
        return result | {"team": False, "note": "Nobody claimed anything yet; edits need no ticket"}
    with opened(root) as team:
        with team.writing():
            now = team.now()
            live = team.advance(now)
        entry = lambda c: {k: v for k, v in {"claim": c["name"], "who": c["who"], "parts": ["everything"] if EVERYTHING in c["objects"] else c["objects"],
                                             "for": c["why"]}.items() if v}
        result["held"] = [entry(c) | {"last_active": spoken(now - c["seen"]) + " ago",
                                      "lease_left": spoken((c["lease"] if c["state"] == "active" else RESERVED) - now + c["seen"])}
                          | ({"state": "reserved, not taken up yet"} if c["state"] == "reserved" else {}) for c in live if c["state"] != "waiting"]
        result["queue"] = [entry(c) | {"waiting": spoken(now - c["created"])} for c in live if c["state"] == "waiting"]
        held = [c["objects"] for c in live]
        result["free"] = [n for n in [*m["segments"], *m["assemblies"]] if not any(clash(o, [n]) for o in held)]
        result["last_event"] = team.last_event()
        from .verify import Project, standing
        result["checks"] = standing(team, Project(root))
        outside = changed_outside(team, current)
        if outside:
            result["note"] = outside
    return result


def changed_outside(team, current):
    row = team.db.execute("select revision from events where revision is not null order by id desc limit 1").fetchone()
    if row and row[0] != current:
        return ("The sources changed outside the log: somebody edited the files by hand, or a command was killed right after its write. "
                "Look at the parts again before you rely on what you read earlier")
    return None
