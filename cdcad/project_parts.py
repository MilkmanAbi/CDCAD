"""Work on the geometry of one part of a project: its features by name, edits to them, and files
brought in as parts. Edits become steps of the part's recipe, so it stays editable and every number
in it can be changed later."""
import copy
import hashlib
from pathlib import Path

from ._common import CADError, UNITS, atomic_bytes
from .engine import Engine
from .project_model import compile_project, segment_file
from .project_store import METADATA_DIR, mutate
from .units import convert
from .verify import Project


def _part(project, name):
    project.known([name])
    if project.selection[name]["kind"] != "segment":
        raise CADError(f"{name} is an assembly; name one of its parts")
    entry = project.state["project"]["segments"][name]
    return entry, f"{name}::{entry['solid']}"


def _mesh(engine, node, unit):
    mesh = engine.get("solids", node).copy()
    mesh.apply_scale(UNITS[unit])
    return mesh


def features(root, name, faces=6):
    """What ``cdcad features`` says about a part, where its recipe puts it (before placement)."""
    from .features import detect
    project = Project(root)
    _, node = _part(project, name)
    unit = project.recipe["units"]
    mesh = _mesh(project._engine, node, unit)
    result = {"ok": True, "units": "mm", "part": name, "version": project.version(name), "extents": mesh.extents.tolist(),
              "bounds": mesh.bounds.tolist(), **detect(mesh).report(faces)}
    result = convert(result, unit)
    if project.engine_notes():
        result["notes"] = project.engine_notes()
    return result | {"next": f"cdcad project modify DIR {name} --edit \"hole1 diameter=5\""}


def modify(root, name, edits=(), stretch=None, ticket=None, who=None, expected=None):
    """Add edits to a part. The new geometry is computed first, without holding anybody up; an edit
    that doesn't work changes nothing."""
    from .diff import Comparison
    if not edits and not stretch:
        raise CADError("Nothing to do: give --edit or --stretch", hint="cdcad project features DIR PART lists what can be edited")
    project = Project(root)
    entry, node = _part(project, name)
    unit = project.recipe["units"]
    after = copy.deepcopy(project.state)
    recipe, last, steps = after["segments"][name], entry["solid"], []

    def step(content):
        nonlocal last
        number = 1
        while (label := f"edit{number}") in recipe["solids"]:
            number += 1
        recipe["solids"][label] = {**content, "input": last}
        steps.append(label)
        last = label
    if edits:
        step({"op": "modify", "input": last, "edits": [_with_text(recipe, edit) for edit in edits]})
    if stretch:
        step({"op": "stretch", "input": last, **stretch})
    after["project"]["segments"][name]["solid"] = last
    compiled = compile_project(project.root, after)[0]
    engine = Engine(compiled, project.root, cache_dir=project.root/METADATA_DIR/"cache")
    new = _mesh(engine, f"{name}::{last}", unit)
    changes = Comparison(_mesh(project._engine, node, unit), new).report()

    def change(state):
        same = lambda s: (s["project"]["segments"].get(name), s["segments"].get(name), s["project"].get("params"))
        if same(state) != same(project.state):
            raise CADError(f"{name} was changed by someone else just now; nothing written", hint="look at it again, then repeat the edit. A claim keeps others off")
        state["segments"][name] = after["segments"][name]
        state["project"]["segments"][name] = after["project"]["segments"][name]
    result = mutate(project.root, "modify", change, expected, ticket, who)
    result |= convert({"units": "mm", "extents": new.extents.tolist(), "volume": float(new.volume),
                       "changes": {k: changes[k] for k in ("identical", "volume", "changed_bounds", "region_count", "features")}}, unit)
    if engine.notes:
        result["notes"] = list(engine.notes)
    return result | {"steps": steps, "later": f"cdcad project set DIR /solids/{steps[0]}/... VALUE --segment {name} changes a number of it"}


def _with_text(recipe, edit):
    """Text in an edit becomes a profile of the part's recipe."""
    if "file" in edit:
        raise CADError("Drawings in files belong to the part's recipe", hint="add an svg or dxf profile with project patch, then use add shape profile=NAME")
    if "text" not in edit:
        return edit
    if "letter" not in edit or "profile" in edit or edit.get("add", "shape") != "shape":
        raise CADError("text makes a new shape and needs letter, the height of its capital letters", hint='for example: add shape on=top at=center text="A1" letter=6 depth=0.5')
    profiles, number = recipe.setdefault("profiles", {}), 1
    while f"text{number}" in profiles:
        number += 1
    profiles[f"text{number}"] = {"op": "text", "text": edit["text"], "size": edit["letter"]}
    return {**{k: v for k, v in edit.items() if k not in ("text", "letter")}, "add": "shape", "profile": f"text{number}"}


def bring_in(root, name, file, layer, file_part=None):
    """Copy a model file into the project's assets, named by its content, and return a recipe
    that imports it. Edits and new versions of the file never change it for anybody else."""
    from .mesh import load_mesh
    file = Path(file)
    load_mesh(file, file_part)  # says what is wrong with it before anything is written
    data = file.read_bytes()
    suffix = file.suffix.lower()
    asset = Path(root).resolve()/"assets"/f"{name}-{hashlib.sha256(data).hexdigest()[:10]}{suffix}"
    if not asset.exists():
        atomic_bytes(asset, data)
    folder = segment_file(Path(root).resolve(), f"segments/{layer}/{name}.json").parent
    node = {"op": "import", "path": Path(*[".."]*len(folder.relative_to(Path(root).resolve()).parts), "assets", asset.name).as_posix()}
    if suffix not in (".step", ".stp"):
        node["units"] = "mm"
    if file_part:
        node["part"] = file_part
    return {"version": 1, "profiles": {}, "solids": {"part": node}, "exports": [{"solid": "part", "path": "part.stl"}]}
