"""The units command: list, convert, check and correct."""
from pathlib import Path

from .._common import CADError, UNITS, atomic_bytes, json_bytes


def register(s):
    from ..units import unit_name
    u = s.add_parser("units", help="Convert lengths, check what unit a file is in, and correct a file made in the wrong one",
                     description="With nothing: list the units. With a size (2in, 3/8in, 5mm): convert it. With a model file: show how "
                                 "big it is if its numbers are each unit; add --from and -o to correct it.")
    u.set_defaults(handler=units)
    u.add_argument("subject", nargs="?", help="A size such as 2in, or a model file or recipe .json")
    u.add_argument("to_unit", nargs="?", type=unit_name, metavar="UNIT", help="Convert the size to this unit only")
    u.add_argument("--from", dest="source", type=unit_name, metavar="UNIT", help="The unit the file's numbers were really meant in")
    u.add_argument("--to", type=unit_name, metavar="UNIT", default=None,
                   help="Write the numbers in this unit instead of mm (STL, OBJ, PLY, OFF and GLB, for programs that expect it)")
    u.add_argument("-o", "--output", help="File to write")
    u.add_argument("--force", action="store_true", help="Replace an existing output")


def units(args):
    from .. import units as work
    if args.subject is None:
        if args.source or args.to or args.output:
            raise CADError("Name the file to correct", hint="cdcad units part.stl --from in -o fixed.stl")
        return {"ok": True, "units": {unit: {"mm": UNITS[unit], "name": work.DESCRIPTIONS[unit], "also": list(work.ALIASES[unit])}
                                      for unit in UNITS},
                "write": "2in, 3/8in, 1 3/8 in, 0.5cm; in a recipe \"=2in + 3mm\""}
    path = Path(args.subject)
    if work.is_size(args.subject) or not (path.suffix or path.exists()):
        if args.source or args.to or args.output:
            raise CADError("--from, --to and -o are for files", hint="cdcad units 2in mm converts a size")
        if not work.is_size(args.subject):
            raise CADError(f"{args.subject!r} is neither a size with a unit nor a file", hint="cdcad units 2in, or cdcad units part.stl")
        value = work.parse(args.subject)
        wanted = [args.to_unit] if args.to_unit else UNITS
        return {"ok": True, "input": args.subject, **{unit: float(f"{value/UNITS[unit]:.10g}") for unit in wanted}}
    if args.to_unit:
        raise CADError("A file is corrected with options", hint=f"cdcad units {path.name} --from {args.to_unit} -o fixed{path.suffix}")
    if (args.source or args.to) and not args.output:
        raise CADError("Name the file to write with -o")
    if args.output and not (args.source or args.to):
        raise CADError("Say what the numbers are with --from, or what to write with --to")
    output = Path(args.output).resolve() if args.output else None
    if output and output.exists() and not args.force:
        raise CADError(f"Output exists: {output}; use --force to replace")
    return (_recipe if path.suffix.lower() == ".json" else _model)(path, output, args.source, args.to)


def _recipe(path, output, source, to):
    """Say, or set, what the plain numbers of a recipe are."""
    from ..recipe import read_raw, resolve_recipe
    from ..units import canonical
    recipe = read_raw(path)
    if not isinstance(recipe, dict) or "solids" not in recipe:
        raise CADError(f"{path.name} is not a recipe")
    old = canonical(recipe.get("units", "mm"))
    if output is None:
        return {"ok": True, "path": str(path), "recipe_units": old,
                "next": "cdcad units recipe.json --from UNIT -o new.json says that its plain numbers are UNIT"}
    if to:
        raise CADError("A recipe can't be rewritten in another unit, because its expressions may mix lengths with angles and counts",
                       hint="its exports are mm anyway; --from UNIT corrects what its numbers mean, and \"=2in\" works in any recipe")
    changed = {**recipe, "units": source}
    pinned = []
    for kind, op in (("solids", "import"), ("profiles", "dxf")):
        for name, node in recipe.get(kind, {}).items():
            # A file does not change size because the recipe that reads it was mislabelled.
            if isinstance(node, dict) and node.get("op") == op and "units" not in node \
                    and Path(str(node.get("path"))).suffix.lower() not in (".step", ".stp"):
                changed[kind] = {**changed[kind], name: {**node, "units": old}}
                pinned.append(name)
    resolve_recipe(changed)
    atomic_bytes(output, json_bytes(changed))
    result = {"ok": True, "path": str(output), "from": old, "recipe_units": source, "scale": UNITS[source]/UNITS[old]}
    if pinned:
        result["notes"] = [f"imported files keep their size, in {old}: {', '.join(pinned)}"]
    if output.parent != path.resolve().parent and any("path" in n for k in ("solids", "profiles") for n in recipe.get(k, {}).values()
                                                      if isinstance(n, dict)):
        result.setdefault("notes", []).append("files the recipe reads are looked up from its new folder")
    return result


DECLARED = (".3mf", ".step", ".stp")


def _model(path, output, source, to):
    from ..mesh import export_bytes, load_model, mesh_report
    from .view import with_notes
    model = load_model(path)
    mesh = model.mesh
    mesh.notes = list(model.notes)
    declared = path.suffix.lower() in DECLARED
    size = mesh.extents
    if output is None:
        longest = float(size.max())
        return with_notes({
            "ok": True, "path": str(path), "declares_unit": declared, "size_mm": [round(float(v), 4) for v in size],
            "size_mm_if_numbers_are": {unit: [float(f"{v*UNITS[unit]:.6g}") for v in size] for unit in UNITS},
            # A desktop-sized part; only a hint, since the numbers alone can't tell.
            "plausible": [unit for unit in ("mm", "in", "cm", "m", "mil", "um") if 5 <= longest*UNITS[unit] <= 500],
            "next": f"cdcad units {path.name} --from UNIT -o fixed{path.suffix}"}, mesh)
    if to not in (None, "mm") and output.suffix.lower() in DECLARED:
        raise CADError(f"{output.suffix[1:].upper()} files say what unit they are in, and CDCAD writes them in mm",
                       hint="leave out --to; any program reads the size correctly")
    scale = UNITS[source or "mm"]/UNITS[to or "mm"]
    parts = [(name, body.copy().apply_scale(scale)) for name, body in model.parts]
    mesh = mesh.copy().apply_scale(scale)
    mesh.notes = list(model.notes)
    if to not in (None, "mm"):
        mesh.notes.append(f"the numbers in this file are {to}; CDCAD and slicers read them as mm unless told otherwise")
    carried = [name for name, body in parts if not body.is_volume] if len(parts) > 1 else []
    atomic_bytes(output, export_bytes(mesh, output, allow_open=not model.mesh.is_volume, parts=parts if len(parts) > 1 else None, carried=carried))
    report = mesh_report(mesh)
    return with_notes({"ok": True, "path": str(output), "scale": scale, "file_units": to or "mm", "size_before": size.tolist(),
                       "size": report["extents"], "is_volume": report["is_volume"]}, mesh)
