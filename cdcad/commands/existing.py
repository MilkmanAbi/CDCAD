"""Commands for working on models that already exist: features, modify, diff, adopt and trace."""
import os
import re
from pathlib import Path

from .._common import CADError, UNITS, atomic_bytes, json_bytes
from ..units import convert, length, millimetres, parse, shown, unit_name
from ._output import add_output, add_report_units
from .view import load_subject, note_naming, with_notes

EDIT_HELP = ("What to change, repeatable: 'hole1 diameter=5', 'hole1,hole2 remove', 'hole:3.2 diameter=4' (every 3.2 mm hole), "
             "'hole1 move=5,0,0', 'hole2 depth=8', 'boss1 height=12', 'top offset=2', '@10,5,0 diameter=4' (the one nearest "
             "to a point), or the same as a JSON object. Sizes may carry a unit: 'hole1 diameter=3/8in'")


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

    m = s.add_parser("modify", help="Resize, move, deepen or remove holes and bosses of an existing mesh, push faces, stretch",
                     description="Edit named features and report what changed. All names refer to the input file.")
    m.set_defaults(handler=modify)
    m.add_argument("input", help="Mesh file or recipe .json")
    m.add_argument("--edit", action="append", default=[], metavar="EDIT", help=EDIT_HELP)
    m.add_argument("--stretch", nargs=3, metavar=("AXIS", "AT", "BY"),
                   help="Afterwards lengthen the part by BY at the plane AXIS=AT, without distorting either side")
    m.add_argument("--within", nargs=6, type=length, metavar=("X0", "Y0", "Z0", "X1", "Y1", "Z1"),
                   help="Fail, writing nothing, when anything outside this box changed")
    _subject_options(m)
    add_output(m)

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
                                 "comes from exactly one of --sheet, --width, --height or --dpi.")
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


VECTORS, FLAGS = ("move", "to"), ("remove",)


def _join_sizes(text):
    """The words of an edit, with 'diameter=3/8 in' and 'diameter=1 3/8 in' kept as one word."""
    words = []
    for word in text.split():
        if words and "=" in words[-1] and "=" not in word and word not in FLAGS:
            words[-1] += " " + word
        else:
            words.append(word)
    return words


def _edit_lengths(value, unit):
    """A JSON edit with its lengths in mm. Names, kinds and axes are text and stay."""
    if isinstance(value, dict):
        return {k: v if k in ("feature", "kind", "axis", "note") else _edit_lengths(v, unit) for k, v in value.items()}
    if isinstance(value, list):
        return [_edit_lengths(v, unit) for v in value]
    if isinstance(value, str) and not value.startswith("="):
        return parse(value, unit)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value*UNITS[unit]
    return value


def parse_edit(text, unit="mm"):
    """An edit object in mm from JSON or from the short form 'hole1 diameter=5'. Plain numbers are in ``unit``."""
    from .._common import parse_json
    if text.lstrip().startswith("{"):
        return _edit_lengths(parse_json(text, "--edit"), unit)
    words = _join_sizes(text)
    if len(words) < 2:
        raise CADError(f"--edit {text!r} needs a feature and a change", hint="for example: hole1 diameter=5")
    who, edit = words[0], {}

    def numbers(value, count):
        try:
            values = [parse(v, unit) for v in value.split(",")]
        except CADError:
            values = []
        if len(values) != count:
            raise CADError(f"--edit {text!r}: {value!r} should be {'a number' if count == 1 else 'X,Y,Z'}")
        return values
    if who.startswith("@"):
        edit["near"] = numbers(who[1:], 3)
    elif ":" in who:
        kind, size = who.split(":", 1)
        edit["where"] = {"kind": kind, "diameter": numbers(size, 1)[0]}
    else:
        names = who.split(",")
        edit["feature"] = names if len(names) > 1 else names[0]
    for word in words[1:]:
        key, equals, value = word.partition("=")
        if key in FLAGS and not equals:
            edit[key] = True
        elif not equals:
            raise CADError(f"--edit {text!r}: write {key}=VALUE", hint="for example: hole1 diameter=5")
        else:
            edit[key] = numbers(value, 3) if key in VECTORS else numbers(value, 1)[0]
    return edit


def modify(args):
    import trimesh
    from .. import features as work
    from ..diff import Comparison
    from ..mesh import export_bytes, load_model, mesh_report
    from ..recipe import resolve_recipe
    if not args.edit and not args.stretch:
        raise CADError("Nothing to do: give --edit or --stretch", hint="cdcad features lists what can be edited")
    path = _target(args.output, args.force)
    solids = {"source": {"op": "box", "size": [1, 1, 1]}}
    last = "source"
    if args.edit:
        solids["edited"] = {"op": "modify", "input": last, "edits": [parse_edit(text, args.units) for text in args.edit]}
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
    model = None
    if args.input != "-" and Path(args.input).suffix.lower() != ".json" and not args.set and not args.solid:
        model = load_model(Path(args.input))
        before = model.mesh if args.part is None else model.part(args.part)
        label = Path(args.input).name + ("" if args.part is None else f": {args.part}")
    else:
        before, label = load_subject(args.input, args.solid, args.set, args.base_dir, args.part)
    notes, after = [f"{note}; not in the new file either" for note in model.notes] if model else list(before.notes), before
    if model and len(model.parts) > 1 and args.part is None:
        notes.append(f"{len(model.parts)} parts became one object; to edit one and keep them all, use --part NAME "
                     "with the feature names that cdcad features --part NAME gives")
    if args.edit:
        after = work.modify(after, checked["edited"]["edits"], notes)
    if args.stretch:
        node = checked["stretched"]
        after = work.stretch(after, node["axis"], node["at"], node["by"])
    comparison = Comparison(before, after)
    if args.within:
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
    changes = comparison.report()
    result = {"ok": True, "path": str(path), "units": "mm", "subject": label, **mesh_report(after),
              **({"part": args.part} if args.part is not None else {}),
              "changes": {k: changes[k] for k in ("identical", "volume", "changed_bounds", "region_count", "features")}}
    result = convert(result, args.units)
    if notes:
        result["notes"] = notes
    return result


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
    if args.corners:
        node["corners"] = [args.corners[i:i+2] for i in range(0, 8, 2)]
    for key in ("width", "height", "threshold", "min_area"):
        if getattr(args, key) is not None:
            node[key] = getattr(args, key)
    node.update({key: True for key in ("invert", "largest") if getattr(args, key)})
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
