"""Project source files, cooperative locking, revisions, and recovery."""
from contextlib import contextmanager
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import random
import re
import sys
import time
from pathlib import Path

from . import team
from ._common import CADError, atomic_bytes, document_path, json_bytes, read_json, suggest
from .project_model import check_manifest, compile_project, inside, segment_file

METADATA_DIR = ".cdcad"
LOCK_WAIT = 10.0  # seconds to wait for other commands, which hold the lock for milliseconds
IGNORED = (".cdcad/cache/", ".cdcad/project.lock", ".cdcad/commit.lock", ".cdcad/team.db*", ".cdcad/pending.json",
           ".cdcad/build-state.json", ".cdcad/last-build.json", "build/")
_held = {}
if sys.platform == "win32":
    import msvcrt

    def _take(fd):
        os.lseek(fd, 1 << 30, os.SEEK_SET)  # far behind the text, which stays readable
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _release(fd):
        os.lseek(fd, 1 << 30, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _take(fd):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _release(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)
LEGACY_METADATA_DIR = ".agentcad"  # metadata directory of projects created before the CDCAD rename


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def revision(state):
    return digest(state)


def load_state(root, allow_pending=False):
    root = Path(root).resolve()
    if not allow_pending and (root/METADATA_DIR/"pending.json").exists():
        raise CADError("Unfinished project write; use project recover DIR --action rollback or commit")
    manifest = read_json(root/"project.json")
    check_manifest(manifest)
    documents = {}
    for name, entry in manifest["segments"].items():
        path = segment_file(root, entry["path"])
        if not path.is_file():
            raise CADError(f"Segment {name} source file is missing: {entry['path']}",
                           hint="restore the file, fix its path with project set, or remove the segment")
        documents[name] = read_json(path)
    return {"project": manifest, "segments": documents}


@contextmanager
def project_lock(root):
    root = Path(root).resolve()
    if not (root/"project.json").is_file() and not (root/METADATA_DIR/"pending.json").is_file():
        raise CADError(f"No project.json at {root}; initialize a project first")
    if (root/LEGACY_METADATA_DIR/"pending.json").exists():
        raise CADError(f"Unfinished write from AgentCAD in {LEGACY_METADATA_DIR}/pending.json; with the project idle, "
                       f"rename {LEGACY_METADATA_DIR} to {METADATA_DIR} and run project recover")
    lock = root/METADATA_DIR/"commit.lock"
    if root in _held:  # waiting for ourselves would never end
        raise CADError(f"Project is locked by another command (process {os.getpid()})")
    if not lock.exists():
        lock.parent.mkdir(parents=True, exist_ok=True)
        keep_out_of_git(root)
    # The file stays; the system frees the lock on it when the process ends, however it ends.
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o666)
    try:
        end = time.monotonic() + LOCK_WAIT
        while not _take(fd):
            if time.monotonic() > end:
                raise CADError(f"Project is locked by another command{_holder(lock)} for more than {LOCK_WAIT:g} s",
                               hint="try again; commands hold the lock for milliseconds, so that one may be stuck")
            time.sleep(random.uniform(0.001, 0.008))
        _held[root] = held = Held(fd)
        try:
            old = root/METADATA_DIR/"project.lock"  # how versions before 0.7 lock
            if old.exists():
                raise CADError(f"Project is locked by another command{_holder(old)}; after a crashed process "
                               "remove .cdcad/project.lock manually")
            held.write()
            yield
        finally:
            _held.pop(root, None)
            _release(fd)
    finally:
        os.close(fd)


class Held:
    """The lock's file while it is ours: who has it, for those who wait in vain, and the id of the
    newest edit, which saves listing the history."""

    def __init__(self, fd):
        self.fd = fd
        os.lseek(fd, 0, os.SEEK_SET)
        words = os.read(fd, 100).decode("ascii", "replace").split()
        self.owner = words[0] if words else ""
        self.newest = words[1] if len(words) > 1 and HISTORY_ID.fullmatch(words[1]) else None

    def write(self, newest=None):
        me = str(os.getpid())
        if self.owner == me and newest in (None, self.newest):
            return
        self.owner, self.newest = me, newest or self.newest
        os.ftruncate(self.fd, 0)
        os.lseek(self.fd, 0, os.SEEK_SET)
        os.write(self.fd, f"{me} {self.newest or ''}".encode())


def _holder(lock):
    try:
        owner = lock.read_text(encoding="ascii").split()[0]
    except (OSError, UnicodeDecodeError, IndexError):
        owner = ""
    return f" (process {owner})" if owner.isdigit() else ""


def keep_out_of_git(root):
    """Add what only concerns this computer to the ignore file that project init wrote."""
    file = Path(root)/".gitignore"
    try:
        text = file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    missing = [line for line in IGNORED if line not in text.splitlines()]
    if ".cdcad/project.lock" in text.splitlines() and missing:
        atomic_bytes(file, (text.rstrip("\n") + "\n" + "\n".join(missing) + "\n").encode())


def snapshot(root):
    """The project's state and the id of its newest edit, read while nobody writes. The lock is
    only held for that; what takes long works on the snapshot."""
    with project_lock(root):
        return read_snapshot(root)


def read_snapshot(root):
    """What ``snapshot`` returns, for callers that hold the lock."""
    held = _held.get(Path(root).resolve())
    newest = held.newest if held else None
    if newest is None:
        ids = history_ids(root)
        newest = ids[-1] if ids else ""
        if held and newest:
            held.write(newest)
    return load_state(root), newest


def state_files(state):
    m = state["project"]
    return {"project.json": m, **{document_path(e["path"]).as_posix(): state["segments"][n] for n, e in m["segments"].items()}}


def commit(root, before, after, action, ticket=None, who=None):
    """Write an edit, holding the lock. When a team works here, only if nobody else holds the
    parts it changes."""
    compiled = compile_project(root, after)[0]
    if not team.active(root):
        if ticket:
            raise CADError(f"No ticket {ticket} in this project", hint="cdcad project claim DIR PART gives one")
        return write_edit(root, before, after, action, {"by": who} if who else {})
    try:
        old = compile_project(root, before)[0]
    except CADError:
        old = None  # repaired by this edit
    parts = team.touched(before, after, old, compiled)
    along = team.affected(compiled, parts)
    with team.editing(root, ticket, who) as gate:
        gate.check(parts, root)
        who = who or (gate.claim or {}).get("who")
        result = write_edit(root, before, after, action, {**({"by": who} if who else {}), "parts": parts})
        if result["changed"]:
            gate.record(action, result["revision"], Path(result["history"]).stem, parts, along)
        news = gate.news(parts + along)
    return {**result, "parts": parts, **({"affected": along} if along else {}), **({"news": news} if news else {})}


def write_edit(root, before, after, action, about):
    old, new = state_files(before), state_files(after)
    writes = {p: value for p, value in new.items() if p not in old or old[p] != value}
    if not writes:
        return {"ok": True, "changed": False, "revision": revision(before)}
    for relative, value in writes.items():
        path = inside(root, relative)
        if relative not in old and path.exists() and untracked_value(path) != value:
            raise CADError(f"Untracked source file exists and differs: {relative}; move it aside or choose another part name")
    # Keep removed segment source files for recovery/reuse. Removal edits the manifest.
    stamp = history_stamp(root)
    history = root/METADATA_DIR/"history"/f"{stamp}-{revision(before)[:12]}.json"
    if Path(root).resolve() in _held:
        _held[Path(root).resolve()].write(history.stem)
    atomic_bytes(history, json_bytes({"action": action, **about, "before": before, "after_revision": revision(after)}))
    backups = {p: old[p] if p in old else untracked_value(inside(root, p)) if inside(root, p).is_file() else None for p in writes}
    journal = {"action": action, "before": backups, "after": writes}
    journal_path = root/METADATA_DIR/"pending.json"
    atomic_bytes(journal_path, json_bytes(journal))
    for relative in sorted(writes, key=lambda p: p == "project.json"):
        atomic_bytes(inside(root, relative), json_bytes(writes[relative]))
    journal_path.unlink()
    return {"ok": True, "changed": True, "revision": revision(after), "written": list(writes),
            "history": str(history.relative_to(root))}


def untracked_value(path):
    """A stray file's JSON value, or its raw text when it is not JSON (it still differs)."""
    try:
        return read_json(path)
    except CADError:
        return {"$unreadable": path.read_text(encoding="utf-8", errors="replace")}


HISTORY_ID = re.compile(r"[0-9]{8}T[0-9]{12}Z-[0-9a-f]{12}")
STAMP_FORMAT = "%Y%m%dT%H%M%S%fZ"


def history_stamp(root):
    """A UTC timestamp later than every saved entry, so ids sort in edit order.

    Two edits can read the same clock value (the Windows clock before Python 3.13
    ticks every ~15 ms) and a clock can step backwards; ids would then tie or
    reorder, and the revision hash that follows the stamp is not an ordering.
    Called with the project lock held.
    """
    now = datetime.now(timezone.utc)
    ids = history_ids(root)
    if ids:
        try:
            newest = datetime.strptime(ids[-1].split("-")[0], STAMP_FORMAT).replace(tzinfo=timezone.utc)
        except ValueError:
            newest = None
        if newest is not None and now <= newest:
            now = newest + timedelta(microseconds=1)
    return now.strftime(STAMP_FORMAT)


def history_ids(root):
    """Ids of the saved before-edit snapshots, oldest first (ids start with a UTC timestamp)."""
    folder = Path(root).resolve()/METADATA_DIR/"history"
    if not folder.is_dir():
        return []
    return sorted(name[:-5] for name in os.listdir(folder) if name.endswith(".json") and HISTORY_ID.fullmatch(name[:-5]))


def history_entry(root, entry_id, current):
    try:
        record = read_json(Path(root).resolve()/METADATA_DIR/"history"/f"{entry_id}.json")
        stamp = datetime.strptime(entry_id.split("-")[0], STAMP_FORMAT)
        entry = {"id": entry_id, "time": stamp.isoformat(timespec="microseconds")+"Z", "action": record["action"],
                 "before_revision": revision(record["before"]), "after_revision": record["after_revision"], **{k: record[k] for k in ("by", "parts") if k in record}}
    except (CADError, OSError, ValueError, KeyError, TypeError):
        return {"id": entry_id, "damaged": True}
    return entry


def history_report(root, state, limit):
    if limit < 1:
        raise CADError("--limit must be at least 1")
    current, ids = revision(state), history_ids(root)
    entries = [history_entry(root, entry_id, current) for entry_id in reversed(ids[-limit:])]
    # A restore can bring back a revision an older edit also produced; "current" marks
    # only the newest edit that led to the present state.
    marked = False
    for entry in entries:
        if "damaged" in entry:
            continue
        entry["current"] = not marked and entry["after_revision"] == current
        marked = marked or entry["current"]
    return {"ok": True, "revision": current, "total": len(ids), "entries": entries}


def history_snapshot(root, entry):
    """Return (id, state) for the project as it was before an edit; entry is an id or 'last'."""
    root = Path(root).resolve()
    if entry == "last":
        ids = history_ids(root)
        if not ids:
            raise CADError("No history to restore")
        entry = ids[-1]
    elif not HISTORY_ID.fullmatch(entry):
        raise CADError("A history entry is an id shown by project history, or 'last'")
    path = root/METADATA_DIR/"history"/f"{entry}.json"
    if not path.is_file():
        raise CADError(f"No history entry: {entry}")
    try:
        before = read_json(path)["before"]
        intact = isinstance(before["project"], dict) and isinstance(before["segments"], dict)
    except (CADError, ValueError, KeyError, TypeError):
        intact = False
    if not intact:
        raise CADError(f"History entry is damaged: {entry}")
    return entry, before


def undo_parts(root, state, names):
    """Put parts back to before their own newest change, leaving everything else. Returns the ids
    of the history entries used."""
    used = {}
    place = lambda s, n: ((s["project"]["segments"].get(n), s["segments"].get(n)), s["project"]["assemblies"].get(n))
    for name in names:
        now = place(state, name)
        if now == ((None, None), None):
            raise CADError(f"Unknown part: {name}", hint=suggest(name, [*state["project"]["segments"], *state["project"]["assemblies"]]))
        for entry in reversed(history_ids(root)):
            try:
                before = history_snapshot(root, entry)[1]
            except CADError:
                continue  # a damaged one says nothing about this part
            if place(before, name) != now:
                break
        else:
            raise CADError(f"{name} has no earlier version in the history")
        restore_part(state, before, name)
        used[name] = entry
    return used


def restore_part(state, before, name):
    m, old = state["project"], before["project"]
    if name in old["segments"]:
        m["segments"][name] = copy.deepcopy(old["segments"][name])
        state["segments"][name] = copy.deepcopy(before["segments"][name])
        layer = old["segments"][name]["layer"]
        m["layers"].setdefault(layer, copy.deepcopy(old["layers"].get(layer, {"enabled": True})))
    elif name in old["assemblies"]:
        m["assemblies"][name] = copy.deepcopy(old["assemblies"][name])
    else:
        raise CADError(f"{name} did not exist then", hint="project remove takes it out")


def mutate(root, operation, change, expected=None, ticket=None, who=None):
    root = Path(root).resolve()
    with project_lock(root):
        before = load_state(root)
        if expected and expected != revision(before):
            raise CADError("Revision conflict: project changed since it was read")
        after = copy.deepcopy(before)
        change(after)
        return commit(root, before, after, operation, ticket, who)


def pointer_parent(document, pointer):
    if not pointer.startswith("/") or pointer == "/":
        raise CADError("Use a non-root JSON pointer, e.g. /params/span")
    if re.search(r"~(?![01])", pointer):
        raise CADError("JSON pointer escapes must use ~0 or ~1")
    keys = [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]
    parent = document
    for key in keys[:-1]:
        if isinstance(parent, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", key) or int(key) >= len(parent):
                raise CADError(f"Invalid array pointer index: {key}")
            parent = parent[int(key)]
        elif isinstance(parent, dict) and key in parent:
            parent = parent[key]
        else:
            raise CADError(f"JSON pointer parent does not exist: {pointer}")
    return parent, keys[-1]


def apply_patch(document, operations):
    if not isinstance(operations, list):
        raise CADError("Patch must be a JSON array of add/replace/remove/test operations")
    for index, change in enumerate(operations):
        if not isinstance(change, dict) or change.get("op") not in {"add", "replace", "remove", "test"}:
            raise CADError(f"Unsupported JSON patch operation at index {index}")
        if not isinstance(change.get("path"), str):
            raise CADError(f"Patch operation {index} needs a string path")
        if change["op"] != "remove" and "value" not in change:
            raise CADError(f"Patch operation {index} ({change['op']}) needs a value")
        parent, key = pointer_parent(document, change["path"])
        op = change["op"]
        if isinstance(parent, list):
            if key == "-" and op == "add":
                parent.append(copy.deepcopy(change["value"]))
                continue
            if not re.fullmatch(r"0|[1-9][0-9]*", key):
                raise CADError("Array pointer indices must be canonical nonnegative integers")
            key = int(key)
            if key >= len(parent) and not (op == "add" and key == len(parent)):
                raise CADError("Array patch index out of bounds")
        elif not isinstance(parent, dict):
            raise CADError("Patch parent must be an object or array")
        elif op != "add" and key not in parent:
            raise CADError(f"Patch target does not exist: {change['path']}")
        if op == "test":
            if parent[key] != change["value"]:
                raise CADError(f"Patch test failed: {change['path']}")
        elif op == "remove":
            del parent[key]
        elif isinstance(parent, list) and op == "add":
            parent.insert(key, copy.deepcopy(change["value"]))
        else:
            parent[key] = copy.deepcopy(change["value"])


def segment_recipe(node):
    return {"version": 1, "profiles": {}, "solids": {"part": node},
            "exports": [{"solid": "part", "path": "part.stl"}]}


def init_project(root, name, template, units="mm"):
    root = Path(root).resolve()
    if root.exists() and any(root.iterdir()):
        raise CADError("Project init requires an empty or nonexistent directory")
    if template == "arch-demo" and units != "mm":
        raise CADError("The arch-demo template uses millimeters; use --template blank for other units")
    manifest = {"project_version": 1, "name": name or root.name, "units": units, "params": {},
                "layers": {"structure": {"enabled": True}}, "segments": {}, "assemblies": {}}
    state = {"project": manifest, "segments": {}}
    if template == "arch-demo":
        manifest["params"] = {"span": 60, "rise": 30, "leg": 22, "rib": 6, "depth": 12}
        manifest["layers"] = {"foundation": {"enabled": True}, "structure": {"enabled": True}, "details": {"enabled": True}}
        nodes = {
            "base": {"op": "panel", "size": [110, 42], "thickness": 5, "center": [0, 0, 2.5],
                     "cutouts": [{"shape": "circle", "radius": 2.2, "center": [-45, 12]},
                                 {"shape": "circle", "radius": 2.2, "center": [45, 12]}]},
            "arch": {"op": "arch", "span": "=span", "rise": "=rise", "leg": "=leg", "thickness": "=rib", "depth": "=depth"},
            "brace": {"op": "beam", "start": [-36, 0, 8], "end": [-43, 16, 31], "size": [4, 4]},
            "panel": {"op": "wall", "length": 28, "height": 20, "thickness": 3,
                      "origin": [0, 0, 0], "cutouts": [{"shape": "slot", "size": [16, 5], "center": [0, 11]}]}}
        for n, node in nodes.items():
            layer = "foundation" if n == "base" else "details" if n == "panel" else "structure"
            manifest["segments"][n] = {"path": f"segments/{layer}/{n}.json", "solid": "part", "layer": layer}
            state["segments"][n] = segment_recipe(node)
        manifest["segments"]["arch"]["attach"] = {"target": "base", "anchor": "bottom", "target_anchor": "top", "offset": [0, 0, -0.3]}
        manifest["segments"]["panel"]["placement"] = {"translate": [0, -16, 4.7]}
        manifest["assemblies"]["demo"] = {"members": ["base", "arch", "brace", "panel"], "mode": "union"}
    compile_project(root, state)
    for folder in ("segments/structure", "assets", "build", ".cdcad/history"):
        (root/folder).mkdir(parents=True, exist_ok=True)
    for relative, value in state_files(state).items():
        atomic_bytes(inside(root, relative), json_bytes(value))
    # Build reports and state record absolute paths of this machine, so keep them out of version control.
    atomic_bytes(root/".gitignore", ("\n".join(IGNORED)+"\n").encode())
    atomic_bytes(root/"README.md", (f"# {manifest['name']}\n\nEditable CDCAD project. Source units: {units}. Export coordinates use millimeters.\n\n"
        "- project.json: parameters, layers, placements, attachments and assemblies.\n"
        "- segments/<layer>/<name>.json: local parametric geometry for each part.\n"
        "- assets/: drawings and imported meshes. Paths inside segments are relative to the segment file.\n"
        "- build/: managed STL/GLB outputs, one file per segment and assembly.\n"
        "- .cdcad/: content cache, build reports, revision history and recovery journal.\n\n"
        "Run `cdcad project build .`, then `cdcad project info .`.\n"
        "Use `cdcad project set . /params/span 70` to resize an arch-demo project.\n").encode())
    return {"ok": True, "path": str(root), "revision": revision(state), "template": template}

def recover(root, action):
    with project_lock(root):
        journal_path = root/METADATA_DIR/"pending.json"
        if not journal_path.is_file():
            raise CADError("No unfinished project write to recover")
        journal = read_json(journal_path)
        for relative, value in journal["before" if action == "rollback" else "after"].items():
            path = inside(root, relative)
            if value is None:
                path.unlink(missing_ok=True)
            else:
                atomic_bytes(path, json_bytes(value))
        state = load_state(root, allow_pending=True)
        compile_project(root, state)
        journal_path.unlink()
        return {"ok": True, "recovered": action, "revision": revision(state)}
