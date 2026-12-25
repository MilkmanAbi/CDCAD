"""Commands for working on models that already exist: features, modify, diff, adopt and trace."""
import argparse
import os
import re
from pathlib import Path

from .._common import CADError, UNITS, atomic_bytes, json_bytes
from ..units import convert, length, millimetres, parse, shown, unit_name
from ._output import add_output, add_report_units
from .view import load_subject, note_naming, with_notes

EDIT_HELP = ("What to change, repeatable: 'hole1 diameter=5', 'hole1,hole2 remove', 'hole:3.2 diameter=4' (every 3.2 mm hole), "
             "'hole1 move=5,0,0', 'hole2 depth=8', 'boss1 height=12', 'top offset=2', '@10,5,0 diameter=4' (the one nearest "
             "to a point), or something new: 'add hole on=top at=10,20 diameter=5 through'. See the list below")

ADD_HELP = """\
adding something new (on=FACE as cdcad features names it; at=LEFT,BOTTOM as cdcad views gives it, at=X,Y,Z or at=center):
  add hole on=top at=10,20 diameter=5 through            through the first wall; through=all goes on to the other side
  add hole on=top at=10,20;40,20 diameter=5 depth=8      two holes, 8 deep
  add hole on=top at=10,20 diameter=5 through counterbore=9,5      or countersink=10
  add hole on=front at=30,30 circle=61 count=8 start=22.5 diameter=4.2 depth=15      a ring of holes
  add hole on=top at=center grid=2,2 step=80,40 diameter=4 through                   a grid of holes
  add hole at=0,5,60 direction=-1,0,-1 diameter=6 through          slanted: goes that way through the point
  add like=hole3 on=top at=30,20                         a copy of hole3
  add slot on=top at=center size=30,8 through            add pocket ... size=30,20 radius=3 depth=4
  add boss on=back at=20,24 diameter=16 height=6 hole=6 hole_depth=8        or size=20,10 radius=2
  add channel path=0,5,10;30,5,10;30,5,40 diameter=4 bend=6   a round passage inside the part, through model points;
                                                         an end on the surface opens, an end inside stays closed
  add shape on=top at=center text="REV B" letter=6 depth=0.5       height=0.5 raises it instead
  add shape on=top at=center file=logo.svg width=30 height=1       also .dxf, with layers=NAME
rotate=30 turns it. A feature that would hang over the edge is refused unless you add: overhang

changing what is there:
  hole1 diameter=5       hole1,hole2 remove       hole:3.2 diameter=4 (every 3.2 mm hole)       @10,5,0 depth=8 (nearest)
  hole1 move=5,0,0       hole1 to=10,20,0         boss1 height=12                               top offset=2
All names refer to the input file. Sizes may carry a unit: diameter=3/8in"""


def _subject_options(parser):
    add_report_units(parser)
    parser.add_argument("--part", help="Only this part of a 3MF or STEP file with several (cdcad inspect lists them)")
    parser.add_argument("--solid", help="Recipe solid to use (default: the first export)")
    parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="Override a recipe parameter")
    parser.add_argument("--base-dir", help="Resolve recipe input paths here (default: the recipe's folder)")


def register(s):
    f = s.add_parser("features", help="List the holes, slots, bosses and flat faces of a mesh, with names, sizes and positions",
                     description="Find the features of a mesh file or of a recipe's solid. The names work in cdcad modify and "
                                 "in the modify operation.")
    f.set_defaults(handler=features)
    f.add_argument("input", help="Mesh file or recipe .json")
    f.add_argument("--faces", type=int, default=12, help="How many flat faces to list, largest first (default 12)")
    f.add_argument("--image", help="Also write a PNG with the names on it")
    f.add_argument("--force", action="store_true", help="Replace an existing image")
    _subject_options(f)

    m = s.add_parser("modify", help="Edit an existing model: resize, move, remove or add holes, bosses, pockets and drawings, push faces, stretch",
                     description="Edit named features, add new ones and report what changed. Nothing else is touched.",
                     epilog=ADD_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    m.set_defaults(handler=modify)
    m.add_argument("input", help="Mesh file or recipe .json")
    m.add_argument("--edit", action="append", default=[], metavar="EDIT", help=EDIT_HELP)
    m.add_argument("--stretch", nargs=3, metavar=("AXIS", "AT", "BY"),
                   help="Afterwards lengthen the part by BY at the plane AXIS=AT, without distorting either side")
    m.add_argument("--within", nargs=6, type=length, metavar=("X0", "Y0", "Z0", "X1", "Y1", "Z1"),
                   help="Fail, writing nothing, when anything outside this box changed")
    _subject_options(m)
    add_output(m)

    h = s.add_parser("hollow", help="Take out the inside of a model, leaving walls of an even thickness and, if you like, a lattice")
    h.set_defaults(handler=hollow)
    h.add_argument("input", help="Mesh file, STEP file or recipe .json (- for stdin)")
    h.add_argument("-o", "--output", required=True, help="File to write (.stl, .3mf, ...)")
    h.add_argument("--wall", type=length, required=True, help="Wall thickness")
    h.add_argument("--open", action="append", metavar="FACE", help="Leave this flat face open (a name from cdcad features, such as top); repeatable")
    h.add_argument("--fill", choices=["gyroid"], help="Leave this lattice inside; needs --cell and --thickness")
    h.add_argument("--cell", type=length, help="Size of one repeat of the lattice")
    h.add_argument("--thickness", type=length, help="Thickness of the lattice's walls")
    h.add_argument("--resolution", type=length, help="Grid step (default: a third of the thinnest wall)")
    _subject_options(h)
    h.add_argument("--force", action="store_true", help="Replace an existing output")
    h.add_argument("--allow-open", action="store_true", help="Permit export without positive-volume validation")

    n = s.add_parser("inside", help="Look inside a solid: closed cavities, and how thin its walls get")
    n.set_defaults(handler=inside)
    n.add_argument("input", help="Mesh file, STEP file or recipe .json (- for stdin)")
    n.add_argument("--thinner-than", type=length, metavar="SIZE", help="Also list where walls are thinner than this")
    _subject_options(n)

    d = s.add_parser("diff", help="Compare two models: volume added and removed, where, and which features changed",
                     description="Both inputs may be mesh files or recipes; they are compared where they stand.")
    d.set_defaults(handler=diff)
    d.add_argument("before")
    d.add_argument("after")
    add_report_units(d)
    d.add_argument("--part", help="Compare only this part of files with several")
    d.add_argument("--tolerance", type=length, default=length("0.01mm"), help="Ignore differences thinner than this (mm, default 0.01)")
    d.add_argument("--within", nargs=6, type=length, metavar=("X0", "Y0", "Z0", "X1", "Y1", "Z1"),
                   help="Fail when anything outside this box changed")
    d.add_argument("--image", help="Also write a PNG: green was added, red was removed")
    d.add_argument("--view", default="grid", help="View of the picture (see cdcad render)")
    d.add_argument("--force", action="store_true", help="Replace an existing image")

    a = s.add_parser("adopt", help="Turn a mesh file into a recipe whose hole and boss sizes are parameters",
                     description="The recipe imports the file and modifies its features. Until a parameter changes it builds "
                                 "the same shape.")
    a.set_defaults(handler=adopt)
    a.add_argument("input", help="Mesh file")
    a.add_argument("--units", type=unit_name, metavar="UNIT", default="mm", help="Unit of the recipe and its parameters (default mm)")
    a.add_argument("--part", help="Only this part of a 3MF or STEP file with several")
    a.add_argument("-o", "--output", required=True, help="Recipe .json to write")
    a.add_argument("--force", action="store_true", help="Replace an existing recipe")

    t = s.add_parser("trace", help="Trace a picture into a true-size outline: SVG, recipe or solid",
                     description="Outline of a logo, a scan, or a flat object photographed on a sheet of paper. The real size "
                                 "comes from exactly one of --sheet, --width, --height or --dpi; a picture from cdcad "
                                 "cutout --sheet brings its own.")
    t.set_defaults(handler=trace)
    t.add_argument("input", help="PNG, JPEG or other picture")
    t.add_argument("-o", "--output", required=True, help="outline.svg, recipe.json, or a model such as part.stl")
    t.add_argument("--sheet", help="The object lies on this sheet: a4, a3, a5, letter, card, or WIDTHxHEIGHT in mm")
    t.add_argument("--width", type=length, help="Real width in mm, or with a unit: 3.5in")
    t.add_argument("--height", type=length, help="Real height, like --width")
    t.add_argument("--dpi", type=float, help="Resolution of a scan")
    t.add_argument("--corners", nargs=8, type=float, metavar=("X", "Y")*4, help="The sheet's corners in pixels, if they are not found")
    t.add_argument("--thickness", type=length, default=3, help="Height of the solid in mm (default 3)")
    t.add_argument("--threshold", type=float, help="Brightness between object and background, 0 to 1 (default: automatic)")
    t.add_argument("--min-area", type=float, help="Ignore specks smaller than this (mm^2)")
    t.add_argument("--offset", type=length, default=0, help="Grow (or shrink) the outline by this much (mm)")
    t.add_argument("--invert", action="store_true", help="Trace the background's side instead")
    t.add_argument("--largest", action="store_true", help="Keep only the largest piece")
    t.add_argument("--no-holes", action="store_true", help="Fill the holes")
    t.add_argument("--regular", action="store_true",
                   help="Make outlines that are circles, slots or (rounded) rectangles to within a pixel exact, and report their sizes")
    t.add_argument("--preview", help="Also write a PNG of the picture with the outline on it")
    t.add_argument("--force", action="store_true", help="Replace existing files")


def _target(path, force, suffixes=None):
    path = Path(path).resolve()
    if suffixes and path.suffix.lower() not in suffixes:
        raise CADError(f"{path.name} must end in {' or '.join(suffixes)}")
    if path.exists() and not force:
        raise CADError(f"Output exists: {path}; use --force to replace")
    return path


def features(args):
    from ..features import detect
    from ..render import render_png
    image = _target(args.image, args.force, (".png",)) if args.image else None
    mesh, label = load_subject(args.input, args.solid, args.set, args.base_dir, args.part)
    found = detect(mesh)
    note_naming(mesh)
    result = {"ok": True, "units": "mm", "subject": label, "extents": mesh.extents.tolist(), "bounds": mesh.bounds.tolist(),
              **found.report(max(args.faces, 0))}
    result = convert(result, args.units)
    if image:
        atomic_bytes(image, render_png(mesh, title=label, labels=[(f.name, f.middle) for f in found.features], unit=args.units))
        result["image"] = str(image)
    return with_notes(result, mesh)


FLAGS = ("remove", "through", "overhang")


def _join_sizes(parts):
    """The words of an edit, with 'diameter=3/8 in' and 'diameter=1 3/8 in' kept as one word."""
    words = []
    for word in parts:
        if words and "=" in words[-1] and "=" not in word and word not in FLAGS:
            words[-1] += " " + word
        else:
            words.append(word)
    return words


# What the values of an edit are. Only lengths follow --units.
LENGTHS = {"diameter", "depth", "height", "offset", "radius", "countersink", "hole", "hole_depth", "circle", "letter", "width", "bend"}
LENGTH_LISTS = {"move": (3,), "to": (3,), "near": (3,), "at": (2, 3), "path": (3,), "size": (2,), "counterbore": (2,), "step": (2,)}
NUMBERS = {"start": 1, "rotate": 1, "angle": 1, "count": 1, "grid": 2, "direction": 3}
WORDS_ONLY = {"on", "like", "profile", "text", "file", "layers", "ids"}


def _edit_lengths(edit, unit, factor=None):
    """A JSON edit with its lengths in mm, or multiplied by ``factor``."""
    factor = UNITS[unit] if factor is None else factor

    def length(value):
        if isinstance(value, list):
            return [length(v) for v in value]
        if isinstance(value, str) and not value.startswith("="):
            return parse(value, unit)
        return value*factor if isinstance(value, (int, float)) and not isinstance(value, bool) else value
    result = {}
    for key, value in edit.items():
        if key == "where" and isinstance(value, dict):
            value = {k: length(v) if k in ("diameter", "tolerance") else v for k, v in value.items()}
        elif (key in LENGTHS or key in LENGTH_LISTS) and value != "center":
            value = length(value)
        result[key] = value
    return result


def _short_value(text, key, value, unit):
    """The value of KEY=VALUE in a short edit."""
    if key in WORDS_ONLY:
        return value.split(",") if key in ("layers", "ids") else value
    if key in FLAGS or key == "through":
        if key == "through" and value in ("all", "wall"):
            return value
        if value.lower() in ("true", "yes", "false", "no"):
            return value.lower() in ("true", "yes")
        raise CADError(f"--edit {text!r}: {key}={value} is not understood", hint=f"write just {key}" + (", or through=all" if key == "through" else ""))
    if key == "at" and value == "center":
        return value
    counts = (1,) if key in LENGTHS else LENGTH_LISTS.get(key) or (NUMBERS.get(key, 1),)

    def one(piece):
        try:
            if key in NUMBERS:
                values = [float(v) for v in piece.split(",")]
                values = [int(v) if v == int(v) else v for v in values]
            else:
                values = [parse(v, unit) for v in piece.split(",")]
        except (CADError, ValueError, OverflowError):
            values = []
        if len(values) not in counts:
            wanted = " or ".join({1: "a number", 2: "two numbers A,B", 3: "X,Y,Z"}[c] for c in counts)
            raise CADError(f"--edit {text!r}: {key}={piece} should be {wanted}")
        return values[0] if counts == (1,) else values
    if key in ("at", "path") and (";" in value or key == "path"):
        return [one(piece) for piece in value.split(";") if piece]
    return one(value)


def parse_edit(text, unit="mm"):
    """An edit object in mm from JSON or from the short form 'hole1 diameter=5'. Plain numbers are in ``unit``."""
    import shlex
    from .._common import parse_json
    if text.lstrip().startswith("{"):
        edit = parse_json(text, "--edit")
        return _edit_lengths(edit, unit)
    adding = text.split()[:1] == ["add"]
    if adding:
        try:
            words = _join_sizes(shlex.split(text))  # text="A 1" keeps its space
        except ValueError as exc:
            raise CADError(f"--edit {text!r}: a quote is not closed") from exc
    else:
        words = _join_sizes(text.split())
    if len(words) < 2:
        raise CADError(f"--edit {text!r} needs a feature and a change", hint="for example: hole1 diameter=5, or add hole on=top at=10,20 diameter=5 through")
    who, edit, rest = words[0], {}, words[1:]
    if adding:
        if "=" not in rest[0]:
            edit["add"] = rest.pop(0)
    elif who.startswith("@"):
        edit["near"] = _short_value(text, "near", who[1:], unit)
    elif ":" in who:
        kind, size = who.split(":", 1)
        edit["where"] = {"kind": kind, "diameter": _short_value(text, "diameter", size, unit)}
    else:
        names = who.split(",")
        edit["feature"] = names if len(names) > 1 else names[0]
    for word in rest:
        key, equals, value = word.partition("=")
        if key in FLAGS and not equals:
            edit[key] = True
        elif not equals:
            raise CADError(f"--edit {text!r}: write {key}=VALUE", hint="for example: hole1 diameter=5")
        else:
            edit[key] = _short_value(text, key, value, unit)
    return edit


def _drawings(edits):
    """Edits that bring their own drawing (``text`` or ``file``) turned into edits with a profile,
    and those profiles as {name: 2D shape} in mm."""
    from shapely import affinity
    from ..engine import Engine
    from ..recipe import resolve_recipe
    result, shapes = [], {}
    for number, edit in enumerate(edits, start=1):
        if not ("text" in edit or "file" in edit):
            for key in ("letter", "width", "layers", "ids"):
                if key in edit:
                    raise CADError(f"{key} belongs to a drawing", hint="give text and letter, or file with width, layers or ids")
            result.append(edit)
            continue
        if edit.get("add", "shape") != "shape" or "profile" in edit or ("text" in edit and "file" in edit):
            raise CADError("text and file each make a new shape", hint='for example: add shape on=top at=center text="A1" letter=6 depth=0.5')
        name = f"drawing{number}"
        if "text" in edit:
            if "letter" not in edit:
                raise CADError("text needs letter, the height of its capital letters", hint='for example: text="A1" letter=6')
            node = {"op": "text", "text": edit["text"], "size": edit["letter"]}
        else:
            suffix = Path(edit["file"]).suffix.lower()
            if suffix not in (".svg", ".dxf"):
                raise CADError(f"{edit['file']} is not an SVG or DXF drawing", hint="cdcad trace turns a picture into an SVG")
            node = {"op": suffix[1:], "path": str(Path(edit["file"]).resolve())}
            for key, wanted in (("layers", ".dxf"), ("ids", ".svg")):
                if key in edit:
                    if suffix != wanted:
                        raise CADError(f"{key} is for {wanted[1:].upper()} drawings")
                    node[key] = edit[key]
        recipe = resolve_recipe({"version": 1, "profiles": {name: node}, "solids": {"unused": {"op": "box", "size": [1, 1, 1]}},
                                 "exports": [{"solid": "unused", "path": "unused.stl"}]})
        shape = Engine(recipe, Path.cwd()).get("profiles", name)
        if "width" in edit:
            scale = edit["width"]/(shape.bounds[2] - shape.bounds[0])
            shape = affinity.scale(shape, scale, scale, origin=(0, 0))
        shapes[name] = shape
        result.append({**{k: v for k, v in edit.items() if k not in ("text", "file", "letter", "width", "layers", "ids")},
                       "add": "shape", "profile": name})
    return result, shapes


def _subject(args, advice):
    """(the file's parts or None, the solid to change, its label, notes)."""
    from ..mesh import load_model
    model = None
    if args.input != "-" and Path(args.input).suffix.lower() != ".json" and not args.set and not args.solid:
        model = load_model(Path(args.input))
        before = model.mesh if args.part is None else model.part(args.part)
        label = Path(args.input).name + ("" if args.part is None else f": {args.part}")
    else:
        before, label = load_subject(args.input, args.solid, args.set, args.base_dir, args.part)
    notes = [f"{note}; not in the new file either" for note in model.notes] if model else list(before.notes)
    if model and len(model.parts) > 1 and args.part is None:
        notes.append(f"{len(model.parts)} parts became one object; to edit one and keep them all, use --part NAME " + advice)
    return model, before, label, notes


def _write_changed(args, path, model, before, after, label, notes, changes=None):
    """Write the changed solid, with the file's other parts, and report what changed: ``changes``, or a comparison."""
    import trimesh
    from ..diff import Comparison
    from ..mesh import export_bytes, mesh_report
    comparison = None if changes else Comparison(before, after)
    if comparison and args.within:
        comparison.require_within(millimetres(args.within, args.units))
    parts, whole, carried = None, after, []
    if args.part is not None:  # the other parts go along unchanged
        parts = [(name, after if name == args.part else mesh) for name, mesh in model.parts]
        whole = trimesh.util.concatenate([mesh for _, mesh in parts])
        carried = [name for name, mesh in parts if name != args.part and not mesh.is_volume]
        if carried and path.suffix.lower() == ".3mf":
            notes.append(f"kept as they were, but not solid: {', '.join(carried[:8])}{' ...' if len(carried) > 8 else ''}")
    data = export_bytes(whole, path, args.allow_open, parts=parts, carried=carried)
    atomic_bytes(path, data)
    if comparison:
        changes = comparison.report()
        changes = {k: changes[k] for k in ("identical", "volume", "changed_bounds", "region_count", "features")}
    result = {"ok": True, "path": str(path), "units": "mm", "subject": label, **mesh_report(after),
              **({"part": args.part} if args.part is not None else {}),
              "changes": changes}
    result = convert(result, args.units)
    if notes:
        result["notes"] = notes
    return result


def modify(args):
    from .. import features as work
    from ..recipe import resolve_recipe
    if not args.edit and not args.stretch:
        raise CADError("Nothing to do: give --edit or --stretch", hint="cdcad features lists what can be edited")
    path = _target(args.output, args.force)
    solids = {"source": {"op": "box", "size": [1, 1, 1]}}
    last, shapes = "source", {}
    if args.edit:
        edits, shapes = _drawings([parse_edit(text, args.units) for text in args.edit])
        solids["edited"] = {"op": "modify", "input": last, "edits": edits}
        last = "edited"
    if args.stretch:
        try:
            at, by = (parse(v, args.units) for v in args.stretch[1:])
        except CADError as exc:
            raise CADError("--stretch needs AXIS AT BY, for example --stretch x 0 10") from exc
        solids["stretched"] = {"op": "stretch", "input": last, "axis": args.stretch[0], "at": at, "by": by}
        last = "stretched"
    # The recipe schema checks the edits, so the command and the operation accept the same things.
    checked = resolve_recipe({"version": 1, "solids": solids, "exports": [{"solid": last, "path": "part.stl"}]})["solids"]
    model, before, label, notes = _subject(args, "with the feature names that cdcad features --part NAME gives")
    after = before
    if args.edit:
        after = work.modify(after, checked["edited"]["edits"], notes, shapes)
    if args.stretch:
        node = checked["stretched"]
        after = work.stretch(after, node["axis"], node["at"], node["by"])
    return _write_changed(args, path, model, before, after, label, notes)


def hollow(args):
    from ..recipe import resolve_recipe
    path = _target(args.output, args.force)
    size = lambda value: float(millimetres(value, args.units))
    node = {"op": "hollow", "input": "source", "wall": size(args.wall)}
    if args.open:
        node["open"] = [name for names in args.open for name in names.split(",") if name]
    if args.fill:
        if args.cell is None or args.thickness is None:
            raise CADError("--fill needs --cell and --thickness", hint="for example --fill gyroid --cell 10 --thickness 1")
        node["fill"] = {"pattern": args.fill, "cell": size(args.cell), "thickness": size(args.thickness)}
    elif args.cell is not None or args.thickness is not None:
        raise CADError("--cell and --thickness describe the lattice of --fill")
    if args.resolution is not None:
        node["resolution"] = size(args.resolution)
    node = resolve_recipe({"version": 1, "solids": {"source": {"op": "box", "size": [1, 1, 1]}, "part": node},
                           "exports": [{"solid": "part", "path": "part.stl"}]})["solids"]["part"]
    from ..inner import hollow as work
    model, before, label, notes = _subject(args, "and the face names that cdcad features --part NAME gives")
    after = work(before, node["wall"], node.get("open", ()), node.get("fill"), node.get("resolution"), notes=notes)
    volume = {"before": float(before.volume), "after": float(after.volume), "removed": float(before.volume - after.volume)}
    return _write_changed(args, path, model, before, after, label, notes, {"volume": volume})


def inside(args):
    """What cannot be seen from outside: closed cavities and wall thickness."""
    import numpy as np
    from ..inner import cavities, thickness
    mesh, label = load_subject(args.input, args.solid, args.set, args.base_dir, args.part)
    if not mesh.is_volume:
        raise CADError("Only a closed solid has an inside", hint="cdcad inspect shows what is wrong with it")
    found = cavities(mesh)
    points, wall = thickness(mesh)
    rounded = lambda values: [round(float(v), 4) + 0.0 for v in values]
    least = int(np.argmin(wall))
    result = {"ok": True, "units": "mm", "subject": label, "cavities": found, "cavity_volume": round(sum(c["volume"] for c in found), 4),
              "walls": {"measured_at": len(wall), "thinnest": round(float(wall[least]), 4), "at": rounded(points[least]),
                        "median": round(float(np.median(wall)), 4)}}
    if args.thinner_than is not None:
        limit = float(millimetres(args.thinner_than, args.units))
        thin = np.flatnonzero(wall < limit)
        places = []
        for k in thin[np.argsort(wall[thin])]:  # the thinnest of each neighbourhood
            if all(np.linalg.norm(points[k] - points[j]) > 0.1*mesh.scale for j in places):
                places.append(k)
        result["walls"]["thinner"] = {"limit": limit, "percent": round(100*len(thin)/len(wall), 1),
                                      "places": [{"thickness": round(float(wall[k]), 4), "at": rounded(points[k])} for k in places[:12]]}
    return with_notes(convert(result, args.units), mesh)


def diff(args):
    from ..diff import Comparison
    image = _target(args.image, args.force, (".png",)) if args.image else None
    before, first = load_subject(args.before, part=args.part)
    after, second = load_subject(args.after, part=args.part)
    comparison = Comparison(before, after, float(millimetres(args.tolerance, args.units)))
    result = {"ok": True, "units": "mm", "before": first, "after": second, **comparison.report()}
    result = convert(result, args.units)
    if image:
        atomic_bytes(image, comparison.picture(args.view, title=f"{first} -> {second}"))
        result["image"] = str(image)
    if args.within:
        comparison.require_within(millimetres(args.within, args.units))
    return with_notes(result, before, after)


def _relative(file, folder):
    try:
        return Path(os.path.relpath(file, folder)).as_posix()
    except ValueError:  # another drive on Windows
        return Path(file).as_posix()


def adopt(args):
    from ..features import detect
    from ..mesh import load_mesh, valid_mesh
    output = _target(args.output, args.force, (".json",))
    source = Path(args.input).resolve()
    mesh = valid_mesh(load_mesh(source, args.part))
    found = detect(mesh)
    params, edits, groups = {}, [], []
    for f in sorted((f for f in found.features if f.diameter), key=lambda f: (f.kind, f.diameter)):
        if f.fixed(found.fine):
            continue  # modify can't change it
        if groups and groups[-1][0].kind == f.kind and f.diameter - groups[-1][0].diameter < 5e-5:
            groups[-1].append(f)
        else:
            groups.append([f])
    for group in groups:
        size = shown(group[0].diameter, args.units)
        name = base = f"{group[0].kind}_{size:g}".replace(".", "_")
        while name in params:
            name = f"{base}_{sum(p.startswith(base) for p in params) + 1}"
        params[name] = size
        names = [f.name for f in group]
        edits.append({"feature": names if len(names) > 1 else names[0], "diameter": f"={name}"})
    for face in found.faces:
        if face.name in ("top", "bottom", "left", "right", "front", "back"):
            params[f"{face.name}_offset"] = 0
            edits.append({"feature": face.name, "offset": f"={face.name}_offset"})
    recipe = {"version": 1, "units": args.units, "params": params,
              "solids": {"source": {"op": "import", "path": _relative(source, output.parent), "units": "mm"}}}
    if args.part is not None:
        recipe["solids"]["source"]["part"] = args.part
    if edits:
        recipe["solids"]["part"] = {"op": "modify", "input": "source", "edits": edits}
    stem = re.sub(r"[^\w-]+", "-", source.stem).strip("-") or "part"
    recipe["exports"] = [{"solid": "part" if edits else "source", "path": f"{stem}-edited.stl"}]
    atomic_bytes(output, json_bytes(recipe))
    return with_notes({"ok": True, "path": str(output), "units": args.units, "params": params, "features": len(found.features),
                       "next": f"change the params (or use --set NAME=VALUE), then cdcad build {output.name} --out-dir out"}, mesh)


def _sheet(text):
    from ..trace import SHEETS
    if text.lower() in SHEETS:
        return list(SHEETS[text.lower()])
    size = re.fullmatch(r"([\d.]+)[x,]([\d.]+)", text.lower())
    try:
        return [float(v) for v in size.groups()]
    except (AttributeError, ValueError) as exc:
        raise CADError(f"Unknown sheet {text!r}", hint=f"use {', '.join(SHEETS)} or WIDTHxHEIGHT in mm") from exc


def trace(args):
    from ..engine import Engine
    from ..mesh import EXPORT_FORMATS, export_bytes, mesh_report
    from ..recipe import resolve_recipe
    from ..trace import preview, trace as follow
    from .._profiles import polygons
    output = _target(args.output, args.force, (".svg", ".json", *("." + f for f in EXPORT_FORMATS)))
    picture = _target(args.preview, args.force, (".png",)) if args.preview else None
    if picture == output:
        raise CADError("--preview and --output are the same file")
    source = Path(args.input).resolve()
    if not source.is_file():
        raise CADError(f"No such picture: {source}")
    node = {"op": "trace", "path": _relative(source, output.parent)}
    if args.sheet:
        node["sheet"] = _sheet(args.sheet)
    if args.dpi is not None:
        if not args.dpi > 0:
            raise CADError("--dpi must be positive")
        node["pixel_size"] = 25.4/args.dpi
    if args.sheet is None and args.width is None and args.height is None and args.dpi is None:
        from ..trace import own_scale
        if own_scale(source):
            node["pixel_size"] = own_scale(source)
    if args.corners:
        node["corners"] = [args.corners[i:i+2] for i in range(0, 8, 2)]
    for key in ("width", "height", "threshold", "min_area"):
        if getattr(args, key) is not None:
            node[key] = getattr(args, key)
    node.update({key: True for key in ("invert", "largest", "regular") if getattr(args, key)})
    if args.no_holes:
        node["holes"] = False
    profiles, last = {"outline": node}, "outline"
    if args.offset:
        profiles["grown"] = {"op": "offset", "input": "outline", "distance": args.offset}
        last = "grown"
    recipe = {"version": 1, "units": "mm", "params": {"thickness": args.thickness}, "profiles": profiles,
              "solids": {"part": {"op": "extrude", "profile": last, "height": "=thickness"}},
              "exports": [{"solid": "part", "path": source.stem + ".stl"}]}
    resolved = resolve_recipe(recipe)
    outline, details = follow(source, resolved["profiles"]["outline"])
    engine = Engine(resolved, output.parent)
    shape = engine.get("profiles", last)
    x0, y0, x1, y1 = shape.bounds
    result = {"ok": True, "path": str(output), "units": "mm", "size": [round(x1-x0, 4), round(y1-y0, 4)],
              "area": shape.area, "pieces": len(polygons(shape)), "holes": sum(len(p.interiors) for p in polygons(shape)),
              "points": sum(len(r.coords) - 1 for p in polygons(shape) for r in [p.exterior, *p.interiors]),
              "object": details["object"], "threshold": details["threshold"], "pixel_size": details["pixel_size"]}
    if "regular" in details:
        result["regular"] = details["regular"]
    if "corners" in details:
        result["corners"] = details["corners"]
    suffix = output.suffix.lower()
    if suffix == ".json":
        data = json_bytes(recipe)
    elif suffix == ".svg":
        from .mesh import svg_bytes
        data = svg_bytes(shape)
    else:
        mesh = engine.get("solids", "part")
        data = export_bytes(mesh, output)
        result.update(mesh_report(mesh))
    atomic_bytes(output, data)
    if picture:
        atomic_bytes(picture, preview(details))
        result["preview"] = str(picture)
    if args.sheet:
        result["notes"] = ["A thick object traces slightly too large, because its top edge is nearer to the camera; measure one "
                           "side and correct with --offset."]
    return result
