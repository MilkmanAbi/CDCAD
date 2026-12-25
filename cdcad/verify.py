"""Checks of a project's parts and assemblies, each tied to the version of the geometry and of the
specification it was made with. A result for anything else is stale and never counts as a pass."""
import hashlib
import json
from pathlib import Path
import time

from . import team
from ._common import CADError, atomic_bytes, json_bytes, read_json, suggest
from .engine import Engine
from .project_model import compile_project
from .project_store import METADATA_DIR, revision, snapshot

SPECS = "specs"
MACHINE = "cdcad verify"  # the name under which results of the written specs are kept
SHORT = 12


class Versions(Engine):
    """Fingerprints of parts: their recipe, values, files and what they are attached to. Unlike the
    geometry cache's keys they are the same for every installation of CDCAD."""
    cache_salt = "part-version-1"
    kernel = None


class Project:
    """One state of a project, with everything the checks need of it."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.state, self.history = snapshot(self.root)
        self.recipe, self.selection, _ = compile_project(self.root, self.state)
        self.revision = revision(self.state)
        self._keys = Versions(self.recipe, self.root)
        self._engine = Engine(self.recipe, self.root, cache_dir=self.root/METADATA_DIR/"cache")

    def version(self, name):
        return self._keys.node_key("solids", f"@{name}")[:SHORT]

    def mesh(self, name):
        from ._common import UNITS
        mesh = self._engine.get("solids", f"@{name}").copy()
        mesh.apply_scale(UNITS[self.recipe["units"]])
        return mesh

    def engine_notes(self):
        return list(self._engine.notes)

    def members(self, name):
        """Meshes of the parts inside an assembly, by name, made when asked for."""
        entry = self.recipe["solids"][f"@{name}"]
        if self.selection[name]["kind"] != "assembly":
            return None
        names, queue = [], [r[1:] for r in entry["inputs"]]
        direct = list(queue)
        while queue:
            n = queue.pop(0)
            names.append(n)
            if self.selection[n]["kind"] == "assembly":
                queue += [r[1:] for r in self.recipe["solids"][f"@{n}"]["inputs"]]
        return Members(self, direct, names)

    def spec_file(self, name):
        return self.root/SPECS/f"{name}.json"

    def spec(self, name):
        """(the specification, its fingerprint with the files it names), or (None, None)."""
        file = self.spec_file(name)
        if not file.is_file():
            return None, None
        spec = read_json(file)
        if not isinstance(spec, dict):
            raise CADError(f"{SPECS}/{name}.json: a spec is a JSON object in braces", hint="cdcad check --help shows one")
        mark = hashlib.sha256(json.dumps(spec, sort_keys=True).encode())
        items = spec.get("matches", [])
        for item in items if isinstance(items, list) else [items]:
            path = file.parent/str(item.get("file", "") if isinstance(item, dict) else item)
            if path.is_file():
                with path.open("rb") as f:
                    mark.update(hashlib.file_digest(f, "sha256").digest())
        return spec, mark.hexdigest()[:SHORT]

    def known(self, names):
        for name in names:
            if name not in self.selection:
                raise CADError(f"No enabled part or assembly: {name}", hint=suggest(name, self.selection))
        return list(names)


class Members:
    def __init__(self, project, direct, names):
        self.project, self.direct, self.names, self.meshes = project, direct, names, {}

    def __getitem__(self, name):
        if name not in self.meshes:
            self.meshes[name] = self.project.mesh(name)
        return self.meshes[name]


# ---- results

def store(t, project, name, checker, result, note, spec, version):
    """Keep a result: the newest of each checker for each version of a part and its spec, so that a
    late one about an old version replaces nothing. Said in the log when it is news."""
    spec = spec or ""
    old = t.db.execute("select * from results where part=? and checker=? and version=? and spec=?", (name, checker, version, spec)).fetchone()
    if old is None or (old["result"], old["note"]) != (result, note):
        t.log("result", who=checker, parts=[name], result=result, version=version, note=note or None)
    t.db.execute("insert or replace into results values(?,?,?,?,?,?,?,?)", (name, checker, version, spec, result, note, project.revision, t.now()))
    t.db.execute("delete from results where part=?1 and rowid not in (select rowid from results where part=?1 order by time desc limit 200)", (name,))


def standing(t, project, names=None):
    """What is known about each part as it is now: pass, fail, not measured, stale or not checked."""
    rows, shown = {}, {}
    for row in t.db.execute("select * from results order by time desc"):
        rows.setdefault(row["part"], []).append(dict(row))
    for name in names or project.selection:
        entry = {}
        try:
            version = project.version(name)
        except CADError as exc:
            shown[name] = {"check": "fail", "note": str(exc)}  # for example a missing file
            continue
        try:
            wanted, mark = project.spec(name)
            broken = None
        except CADError as exc:
            wanted, mark, broken = None, "unreadable", str(exc)
        mine = rows.get(name, [])
        valid = [r for r in mine if r["version"] == version and r["spec"] == (mark or "")]
        fails = [r for r in valid if r["result"] == "fail"]
        machine = [r for r in valid if r["checker"] == MACHINE]
        if broken:
            state, entry["note"] = "not checked", broken
        elif fails:
            state = "fail"
            entry["by"], entry["note"] = [r["checker"] for r in fails], "; ".join(r["note"] for r in fails if r["note"]) or None
        elif any(r["result"] != "pass" for r in valid):
            state, entry["note"] = "not measured", "; ".join(r["note"] for r in valid if r["result"] != "pass" and r["note"]) or None
        elif valid and (machine or mark is None):
            state, entry["by"] = "pass", [r["checker"] for r in valid]
        elif mine:
            state = "stale"
            entry["note"] = f"{mine[0]['result']} for an earlier version of the {'part' if mine[0]['version'] != version else 'spec'}"
        else:
            state = "not checked"
            entry["note"] = None if mark else f"no {SPECS}/{name}.json, and nobody reported on it"
        shown[name] = {"version": version, "check": state, **{k: v for k, v in entry.items() if v}}
    return shown


def report(root, name, version, result, note, who):
    project = Project(root)
    project.known([name])
    current = project.version(name)
    if len(version) < 8:
        raise CADError(f"Not a version: {version}", hint="take it from project build, status or watch, whichever showed you the part")
    fresh = version.startswith(current) or current.startswith(version)
    version = current if fresh else version
    if who == MACHINE:
        raise CADError(f"'{MACHINE}' is the name for results of the written specs", hint="cdcad project verify runs them")
    with team.opened(root, create=True) as t, t.writing():
        try:
            mark = project.spec(name)[1]
        except CADError:
            mark = "unreadable"
        store(t, project, name, who, result, note, mark, version[:SHORT])
        shown = standing(t, project, [name])[name]
    answer = {"ok": True, "part": name, "stored": result, "for_version": version[:SHORT], "now": shown}
    if not fresh:
        answer["note"] = "The part has changed since the version you looked at, so this result is stale already; look again"
    return answer


def verify(root, names=(), make=False, force=False, only_changed=False):
    """Run the written specs on the current geometry and keep the results."""
    from .spec import describe, judge
    project = Project(root)
    chosen = project.known(names) or [n for n in project.selection if project.spec_file(n).is_file()]
    if make:
        return _make(project, project.known(names), force, describe, judge)
    lines, without = [], [n for n in chosen if not project.spec_file(n).is_file()]
    if without:
        raise CADError(f"No spec for {', '.join(without)}", hint=f"write {SPECS}/{without[0]}.json, or start from cdcad project verify DIR {without[0]} --make")
    if only_changed and team.active(root):
        with team.opened(root) as t:
            known = {(r["part"], r["version"], r["spec"]) for r in t.db.execute("select * from results where checker=?", (MACHINE,))}
        chosen = [n for n in chosen if (n, _version(project, n), _mark(project, n)) not in known]
    for name in chosen:
        started = time.perf_counter()
        line, mark = {"part": name}, "unreadable"
        try:
            line["version"] = project.version(name)
            spec, mark = project.spec(name)
            found = judge(project.mesh(name), {"units": project.recipe["units"], **spec}, project.root/SPECS, parts=project.members(name))
            wrong = [r for r in found["results"] if r["result"] != "pass"]
            line |= {"result": "pass" if found["ok"] else "fail" if found["failed"] else "not measured", "checks": len(found["results"])}
            if wrong:
                line["problems"] = wrong[:10]
        except Exception as exc:  # noqa: BLE001  geometry that cannot be built, or a spec that makes no sense: the others go on
            line |= {"result": "fail", "checks": 0, "problems": [{"check": "build", "result": "fail", "why": str(exc)}]}
        lines.append((line, mark))
        line["seconds"] = round(time.perf_counter() - started, 3)
    if lines:
        with team.opened(root, create=True) as t, t.writing():
            for line, mark in lines:
                if "version" not in line:
                    continue  # its files are missing, which every overview says by itself
                store(t, project, line["part"], MACHINE, line["result"], "; ".join(map(said, line.get("problems", [])[:3])) or None, mark, line["version"])
    lines = [line for line, _ in lines]
    count = lambda what: sum(line["result"] == what for line in lines)
    result = {"ok": count("pass") == len(lines), "revision": project.revision, "passed": count("pass"), "failed": count("fail"),
              "not_measured": count("not measured"), "results": lines}
    if not lines and not only_changed:
        result |= {"ok": False, "note": f"There are no specs. Write {SPECS}/PART.json, or start from cdcad project verify DIR PART --make"}
    return result


def _version(project, name):
    try:
        return project.version(name)
    except CADError:
        return None


def _mark(project, name):
    try:
        return project.spec(name)[1]
    except CADError:
        return "unreadable"


def said(problem):
    wanted = f", wanted {problem['wanted']}" if "wanted" in problem else ""
    measured = f" is {problem['measured']}" if "measured" in problem else ""
    why = f": {problem['why']}" if problem.get("why") and not measured else ""
    return f"{problem['check']}{measured}{wanted}{why}"


def _make(project, names, force, describe, judge):
    if not names:
        raise CADError("Name the parts to write specs for")
    for name in names:
        if project.spec_file(name).exists() and not force:
            raise CADError(f"{SPECS}/{name}.json exists; use --force to replace it")
    written = []
    for name in names:
        spec = describe(project.mesh(name), project.recipe["units"])
        if project.selection[name]["kind"] == "assembly":
            spec["no_collisions"] = True
            parts = project.members(name)
            joined = [r["check"].removesuffix(" apart").split(" and ") for r in judge(project.mesh(name), {"no_collisions": True}, parts=parts)["results"]
                      if r["check"].endswith(" apart")]
            if joined:  # as for parts that are fused; whoever reads the spec sees them
                spec["no_collisions"] = {"except": joined}
        atomic_bytes(project.spec_file(name), json_bytes(spec))
        written.append(f"{SPECS}/{name}.json")
    return {"ok": True, "written": written, "next": "These describe the parts as they are. Delete what does not matter and set what was asked for, then cdcad project verify DIR"}


def ready(root):
    """Whether every enabled part and assembly passes as it is now."""
    project = Project(root)
    if not project.selection:
        raise CADError("The project has no enabled parts")
    if not team.active(root):
        shown = {n: {"version": _version(project, n), "check": "not checked"} for n in project.selection}
        held = []
    else:
        with team.opened(root) as t:
            with t.writing():
                held = [c for c in t.advance(t.now()) if c["state"] == "active"]
                shown = standing(t, project)
    open_ = {n: e for n, e in shown.items() if e["check"] != "pass"}
    result = {"ok": not open_, "ready": not open_, "revision": project.revision, "passing": [n for n in shown if n not in open_], "open": open_}
    if held:
        result["note"] = "Still being worked on: " + "; ".join(team.described(c, time.time()) for c in held)
    if any(e["check"] in ("stale", "not checked") for e in open_.values()):
        result["next"] = "cdcad project verify DIR"
    return result


# ---- live

def watch(root, since=None, part=None, wait=0, check=False):
    """Events after ``since``; waits for one if there is none. With ``check``, runs the specs of
    whatever changes until the time is over."""
    root = Path(root).resolve()
    end = time.monotonic() + (0 if team.shared else wait)
    with team.opened(root, create=True) as t:
        if since is None:
            since = 0 if check else t.last_event()
        elif since > t.last_event():
            raise CADError(f"There are only {t.last_event()} events so far", hint="take last_event from status or from the last watch")
        runs, latest = 0, {}
        seen, looked, pause = None, None, 0.05
        while True:
            newest = t.last_event()
            if check and looked != (looked := (newest, time.monotonic()//2)):  # files can also change without an event
                state = (snapshot(root)[1], _stamps(root))
                if state != seen:
                    for line in verify(root, only_changed=True)["results"]:
                        runs, latest[line["part"]] = runs + 1, line
                    seen, pause = state, 0.05
                    continue
            if not check and newest > since:
                found = [e for e in team.events(t, since, limit=200) if part is None or team.clash(e.get("parts", []) + e.get("affected", []), [part])]
                if found:
                    break
                since = newest if newest <= since + 200 else since + 200
            if time.monotonic() >= end:
                found = team.events(t, since, limit=200) if check else []
                break
            time.sleep(min(pause, max(0, end - time.monotonic())))
            pause = min(pause*1.3, 0.25)
        last = found[-1]["id"] if found else since
        result = {"ok": True, "last_event": last}
        if check:
            shown = standing(t, Project(root))
            bad = {n: e for n, e in shown.items() if e["check"] == "fail"}
            return result | {"ok": not bad, "checks_run": runs, "parts": {n: e["check"] for n, e in shown.items()}, "failing": bad}
        now = time.time()
        result["events"] = [{k: v for k, v in e.items() if k not in ("time", "history", "revision")} | {"ago": team.spoken(now - e["time"])} for e in found]
        result["next"] = f"cdcad project watch DIR --since {last}"
        if team.shared and not found:
            result["retry_after"] = 5
        if part is None or any(e["kind"] == "edit" for e in found):
            result["parts"] = {n: {k: v[k] for k in ("version", "check") if k in v} for n, v in standing(t, Project(root)).items()
                               if any(n in e.get("parts", []) + e.get("affected", []) for e in found)}
        return result


def _stamps(root):
    """Changes when a spec or an asset does."""
    found = []
    for folder in (SPECS, "assets"):
        if (root/folder).is_dir():
            found += [(str(p), p.stat().st_mtime_ns) for p in sorted((root/folder).rglob("*")) if p.is_file()]
    return found
