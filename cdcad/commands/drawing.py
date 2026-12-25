"""``cdcad layers``: a drawing with several layers or colours becomes one solid with several heights."""
import argparse
import re
from pathlib import Path

from .._common import CADError, atomic_bytes, json_bytes, suggest
from ..units import convert, parse, unit_name
from ._output import add_output, add_report_units

LISTED = 80

HELP = """\
what a layer does (NAME is a DXF layer, an SVG id, group or Inkscape layer, or a colour such as #ff0000 or red):
  --layer OUTLINE=5          solid from 0 up to 5
  --layer RIBS=5..12         solid from 5 up to 12
  --layer HOLES=cut          cut through everything
  --layer POCKET=cut:2       cut from above, leaving a floor at height 2

Without --layer it lists what is in the drawing. Write -o part.json to get a recipe to change further.
example: cdcad layers plate.dxf -o plate.stl --layer OUTLINE=5 --layer RIBS=5..12 --layer HOLES=cut"""


def register(s):
    p = s.add_parser("layers", help="Turn an SVG or DXF into a solid with its own height for each layer, shape or colour",
                     description="Give each layer of a drawing its own height, or cut it out.", epilog=HELP,
                     formatter_class=argparse.RawDescriptionHelpFormatter)
    p.set_defaults(handler=layers)
    p.add_argument("input", help=".svg or .dxf")
    p.add_argument("--layer", action="append", default=[], metavar="NAME=HEIGHT", help="What one layer becomes; repeatable")
    add_report_units(p)
    p.add_argument("--drawing-units", type=unit_name, metavar="UNIT", help="Unit of a DXF's numbers (default: what the file says, otherwise mm)")
    p.add_argument("--no-outlines", action="store_true", help="Leave out SVG shapes drawn as a line without a fill")
    add_output(p, required=False)


def _role(text, unit):
    """(name, low, high, is a cut) of NAME=HEIGHT, in mm. A cut without a floor has low None."""
    name, equals, value = text.rpartition("=")
    if not equals or not name or not value:
        raise CADError(f"--layer {text!r} should be NAME=HEIGHT", hint="for example OUTLINE=5, RIBS=5..12, HOLES=cut or POCKET=cut:2")
    if value == "cut":
        return name, None, None, True
    if value.startswith("cut:"):
        return name, float(parse(value[4:], unit)), None, True
    low, dots, high = value.rpartition("..")
    low, high = float(parse(low, unit)) if dots else 0.0, float(parse(high, unit))
    if high <= low:
        raise CADError(f"--layer {text!r}: the top must be above {low:g}")
    return name, low, high, False


def layers(args):
    from ..build import build
    from ..recipe import resolve_recipe
    file = Path(args.input)
    kind = file.suffix.lower()[1:]
    if kind not in ("svg", "dxf"):
        raise CADError("layers reads SVG and DXF drawings", hint="cdcad trace turns a picture into a drawing")
    if not file.is_file():
        raise CADError(f"File not found: {file}")
    base, notes = {"op": kind, "path": str(file.resolve())}, []
    if kind == "dxf":
        from .._profiles import dxf_info
        declared, names = dxf_info(file)
        unit = args.drawing_units or declared or "mm"
        base["units"] = unit
        if unit != "mm" and not args.drawing_units:
            notes.append(f"the drawing says its numbers are in {unit}; use --drawing-units if they are not")
        find = lambda name: next(({"layers": [n]} for n in names if n.casefold() == name.casefold()), None)
        known = names
    else:
        from svgelements import Color
        from .._profiles import _colour, svg_shapes
        if args.drawing_units:
            raise CADError("--drawing-units is for DXF; an SVG carries its own size")
        if not args.no_outlines:
            base["outlines"] = True
        left_out = []
        shapes = list(svg_shapes(file, not args.no_outlines, left_out))
        if left_out:
            notes.append(f"{len(left_out)} open line{'s' if len(left_out) > 1 else ''} left out; only closed shapes can become solid")
        colours = list(dict.fromkeys(colour for _, colour, _ in shapes))
        names = list(dict.fromkeys(name for found, _, _ in shapes for name in found))
        known = names + colours

        def find(name):
            if name in names:
                return {"ids": [name]}
            try:
                colour = _colour(Color(name))
            except ValueError:
                return None
            return {"colors": [colour]} if colour in colours else None
    if not args.layer:
        if args.output:
            raise CADError("Say what each layer becomes with --layer NAME=HEIGHT", hint=f"the drawing has {', '.join(known[:30])}")
        return _listing(args, file, base, known, find, notes)
    if not args.output:
        raise CADError("Say where to write the result with -o")
    profiles, solids, raised, cuts, taken = {}, {}, [], [], {}
    for text in args.layer:
        name, low, high, cut = _role(text, args.units)
        chosen = find(name)
        if chosen is None:
            raise CADError(f"The drawing has no layer, shape or colour {name!r}", hint=suggest(name, known) or f"it has {', '.join(known[:30])}")
        key = re.sub(r"\W+", "_", name).strip("_") or "layer"
        while key in taken:
            key += "_"
        taken[key] = True
        profiles[key] = {**base, **chosen, "note": f"{name} in {file.name}"}
        (cuts if cut else raised).append((key, low, high))
    if not raised:
        raise CADError("Every layer is cut away", hint="give at least one layer a height, for example OUTLINE=5")
    bottom, top = min(low for _, low, _ in raised), max(high for *_, high in raised)
    for key, low, high in raised:
        solids[f"{key}_solid"] = {"op": "extrude", "profile": key, "height": round(high - low, 9), "z": low}
    last = f"{raised[0][0]}_solid"
    if len(raised) > 1:
        solids["raised"] = {"op": "union", "inputs": [f"{key}_solid" for key, *_ in raised]}
        last = "raised"
    for key, floor, _ in cuts:
        if floor is not None and not bottom < floor < top:
            raise CADError(f"A floor at {floor:g} mm for {key} is not between the bottom ({bottom:g}) and the top ({top:g})", hint="use cut to go all the way through")
        start = bottom - 1 if floor is None else floor
        solids[f"{key}_cut"] = {"op": "extrude", "profile": key, "height": round(top + 1 - start, 9), "z": start}
    if cuts:
        solids["part"] = {"op": "difference", "inputs": [last, *(f"{key}_cut" for key, *_ in cuts)]}
        last = "part"
    unused = [name for name in known if find(name) not in [{k: v for k, v in p.items() if k in ("ids", "layers", "colors")} for p in profiles.values()]]
    if kind == "dxf" and unused:
        notes.append(f"not used: {', '.join(unused[:20])}")
    output = Path(args.output).resolve()
    recipe = {"version": 1, "units": "mm", "profiles": profiles, "solids": solids,
              "exports": [{"solid": last, "path": f"{file.stem}.stl" if output.suffix.lower() == ".json" else str(output),
                           "allow_open": args.allow_open}]}
    if output.suffix.lower() == ".json":
        from .existing import _relative
        for profile in profiles.values():
            profile["path"] = _relative(file.resolve(), output.parent)
        resolve_recipe(recipe)
        if output.exists() and not args.force:
            raise CADError(f"Output exists: {output}; use --force to replace")
        atomic_bytes(output, json_bytes(recipe))
        result = {"ok": True, "path": str(output), "solids": list(solids)}
    else:
        result = build(resolve_recipe(recipe), Path.cwd(), force=args.force)
    if notes:
        result["notes"] = [*result.get("notes", []), *notes]
    return result


def _listing(args, file, base, known, find, notes):
    """What is in the drawing: every name with the size and place of what it covers."""
    from ..engine import Engine
    from ..recipe import resolve_recipe
    found = []
    for name in known[:LISTED]:
        item = {"name": name}
        try:
            recipe = resolve_recipe({"version": 1, "profiles": {"p": {**base, **find(name)}}, "solids": {"s": {"op": "box", "size": [1, 1, 1]}},
                                     "exports": [{"solid": "s", "path": "s.stl"}]})
            shape = Engine(recipe, Path.cwd()).get("profiles", "p")
            x0, y0, x1, y1 = (round(v, 4) for v in shape.bounds)
            item.update(size=[round(x1 - x0, 4), round(y1 - y0, 4)], corner=[x0, y0], area=round(shape.area, 4))
        except CADError as exc:
            item["unusable"] = str(exc).partition("): ")[2] or str(exc)
        found.append(item)
    result = convert({"ok": True, "path": str(file.resolve()), "units": "mm", "layers": found}, args.units)
    if "units" in base:
        result["drawing_units"] = base["units"]
    if len(known) > LISTED:
        notes.append(f"{len(known) - LISTED} more names are not listed")
    if notes:
        result["notes"] = notes
    return result
