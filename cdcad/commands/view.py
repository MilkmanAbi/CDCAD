"""Preview pictures of meshes and recipes."""
from pathlib import Path

from .._common import CADError, atomic_bytes
from ..units import convert
from ._output import add_report_units
from .docs import Text


def register(s):
    r = s.add_parser("render", help="Draw a PNG preview of a mesh file or of a solid in a recipe (no OpenGL needed)",
                     description="Draw a PNG preview. A .json input is a recipe: the solid is built in memory and "
                                 "nothing else is written.")
    r.set_defaults(handler=render)
    r.add_argument("input", help="Mesh file (.stl .3mf .obj .ply .off .glb, .step with the B-rep kernel) or recipe .json (- for stdin)")
    r.add_argument("-o", "--output", required=True, help="PNG file to write")
    r.add_argument("--view", default="grid", help="grid (iso, front, top, right), sides (all six), iso, front, back, left, right, top or bottom")
    r.add_argument("--cut", metavar="AXIS[=MM]", help="Take away the nearer half at x, y or z (the middle, or a position such as z=4.5 or z=0.25in) and hatch the cut")
    r.add_argument("--size", type=int, default=900, help="Image width and height in pixels (default 900)")
    r.add_argument("--solid", help="Recipe solid to draw (default: the first export)")
    r.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="Override a recipe parameter")
    r.add_argument("--base-dir", help="Resolve recipe input paths here (default: the recipe's folder)")
    r.add_argument("--part", help="Draw only this part of a 3MF or STEP file with several")
    add_report_units(r)
    r.add_argument("--labels", action="store_true", help="Write the names of the detected holes and bosses on the picture, or of the parts if the file has several")
    r.add_argument("--force", action="store_true", help="Replace an existing image")

    v = s.add_parser("views", help="The six sides of a model as 2D drawings with measurements (JSON, text, SVG or PNG)",
                     description="Describe each side as seen straight on: its size, flat levels with their depth, and holes and "
                                 "bosses with their position from the lower-left corner. Names match cdcad features and modify.")
    v.set_defaults(handler=views)
    v.add_argument("input", help="Mesh file, STEP file or recipe .json (- for stdin)")
    v.add_argument("--side", action="append", metavar="NAME", help="Only this side: top, front, right, bottom, back or left; repeatable")
    v.add_argument("--text", action="store_true", help="Print plain sentences instead of JSON")
    v.add_argument("--map", type=int, nargs="?", const=64, default=0, metavar="COLUMNS",
                   help="Add each side as a map of characters, for readers that cannot see pictures (default 64 wide)")
    v.add_argument("-o", "--output", help="Also write a dimensioned drawing: .svg (true size) or .png")
    v.add_argument("--size", type=int, default=1400, help="Longest side of the PNG in pixels (default 1400)")
    add_report_units(v)
    v.add_argument("--part", help="Only this part of a 3MF or STEP file with several")
    v.add_argument("--solid", help="Recipe solid to use (default: the first export)")
    v.add_argument("--set", action="append", default=[], metavar="NAME=VALUE", help="Override a recipe parameter")
    v.add_argument("--base-dir", help="Resolve recipe input paths here (default: the recipe's folder)")
    v.add_argument("--force", action="store_true", help="Replace an existing drawing")


def load_subject(input_path, solid=None, sets=(), base_dir=None, part=None):
    """(mesh in mm, label) for a mesh file, one part of it, or a recipe's solid."""
    from .._common import UNITS
    from ..mesh import load_mesh
    if input_path == "-" or Path(input_path).suffix.lower() == ".json":
        if part is not None:
            raise CADError("--part applies to files with several parts; for a recipe use --solid")
        from ..engine import Engine
        from ..recipe import read_recipe
        recipe = read_recipe(input_path, sets)
        base = Path(base_dir).resolve() if base_dir else (Path.cwd() if input_path == "-" else Path(input_path).resolve().parent)
        names = [e["solid"] for e in recipe["exports"]]
        name = solid or (names[0] if names else None)
        if name is None:
            raise CADError("The recipe exports nothing; name a solid with --solid")
        if name not in recipe["solids"]:
            from .._common import suggest
            raise CADError(f"No solid named {name!r}", hint=suggest(name, recipe["solids"]))
        engine = Engine(recipe, base)
        mesh = engine.get("solids", name).copy()
        mesh.apply_scale(UNITS[recipe.get("units", "mm")])
        mesh.notes = engine.notes
        return mesh, name
    if sets or solid:
        raise CADError("--solid and --set apply to recipe (.json) inputs")
    name = Path(input_path).name
    return load_mesh(Path(input_path), part), name if part is None else f"{name}: {part}"


def with_notes(result, *meshes):
    """The report, with what was left out or changed while loading its meshes."""
    notes = list(dict.fromkeys(note for mesh in meshes for note in mesh.notes))
    return {**result, "notes": notes} if notes else result


def note_naming(mesh):
    """Feature names are numbered over what was loaded, so a part on its own has other names."""
    if getattr(mesh, "parts", []):
        mesh.notes = [*mesh.notes, f"these feature names are for the whole file ({len(mesh.parts)} parts); to edit one part, "
                                   "run this again with --part NAME and use the names it gives"]


def render(args):
    from ..render import part_colours, render_png
    output = Path(args.output).resolve()
    if output.suffix.lower() != ".png":
        raise CADError("render writes PNG files; give an output ending in .png")
    if output.exists() and not args.force:
        raise CADError(f"Output exists: {output}; use --force to replace")
    mesh, label = load_subject(args.input, args.solid, args.set, args.base_dir, args.part)
    labels, parts = [], getattr(mesh, "parts", [])
    if args.labels and not parts:
        from ..features import detect
        labels = [(f.name, f.middle) for f in detect(mesh).features]
    data = render_png(mesh, args.view, args.size, title=label, labels=labels, cut=args.cut, unit=args.units, parts=parts if args.labels else (),
                      colours=part_colours(parts) if parts else None)
    atomic_bytes(output, data)
    return with_notes(convert({"ok": True, "path": str(output), "view": args.view, "size": args.size, "subject": label,
                       "faces": len(mesh.faces), "extents": mesh.extents.tolist(), "units": "mm"}, args.units), mesh)


def views(args):
    from ..render import SIDES
    from ..sides import Views
    output = Path(args.output).resolve() if args.output else None
    if output and output.suffix.lower() not in (".svg", ".png"):
        raise CADError("The drawing must end in .svg or .png")
    if output and output.exists() and not args.force:
        raise CADError(f"Output exists: {output}; use --force to replace")
    if args.map and not 8 <= args.map <= 200:
        raise CADError("--map takes 8 to 200 columns")
    if not 200 <= args.size <= 6000:
        raise CADError("--size must be between 200 and 6000 pixels")
    mesh, label = load_subject(args.input, args.solid, args.set, args.base_dir, args.part)
    note_naming(mesh)
    shown = Views(mesh, list(dict.fromkeys(args.side)) if args.side else SIDES, unit=args.units)
    if output:
        atomic_bytes(output, shown.drawing(output.suffix.lower()[1:], args.size, label))
    if args.text:
        remarks = "".join(f"Note: {note}\n" for note in mesh.notes)
        return Text(shown.text(label, args.map) + remarks + (f"Drawing: {output}\n" if output else ""))
    result = {"ok": True, "units": args.units, "subject": label, **shown.report(args.map)}
    if output:
        result["path"] = str(output)
    return with_notes(result, mesh)
