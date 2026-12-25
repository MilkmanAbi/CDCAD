"""Documentation generated from the operation catalog: describe and guide."""
from .._common import CADError, VERSION, suggest


class Text(str):
    """A command result printed as plain text (only when the user asks with --text)."""


def register(s):
    d = s.add_parser("describe", help="Document recipe operations: list them all, or one in detail with an example")
    d.set_defaults(handler=describe)
    d.add_argument("op", nargs="?", help="Operation name, e.g. extrude; omit to list every operation")
    d.add_argument("--kind", choices=["profiles", "solids"], help="For names used by both (union, hull...)")
    d.add_argument("--text", action="store_true", help="Print readable text instead of JSON")
    g = s.add_parser("guide", help="A compact manual for writing recipes, for people and coding agents")
    g.set_defaults(handler=guide)
    g.add_argument("--text", action="store_true", help="Print Markdown instead of JSON")


def type_text(schema):
    """Short human description of a property schema."""
    if "x-cdcad-variables" in schema:
        return "expression of " + ", ".join(schema["x-cdcad-variables"])
    if "oneOf" in schema:
        return " or ".join(type_text(s) for s in schema["oneOf"])
    if "enum" in schema:
        return " | ".join(map(str, schema["enum"]))
    if "const" in schema:
        return repr(schema["const"])
    kind = schema.get("type")
    if kind == "array":
        item = schema.get("items", {})
        lo, hi = schema.get("minItems"), schema.get("maxItems")
        if lo is not None and lo == hi and item.get("type") == "number" and lo <= 3:
            return "[" + ", ".join("xyz"[:lo]) + "]"
        if lo is not None and lo == hi and item.get("type") == "array":
            return f"[{lo} x {type_text(item)}]"
        return f"list of {type_text(item)}" + (f" (at least {lo})" if lo and lo > 1 else "")
    if kind == "number":
        if "exclusiveMinimum" in schema:
            return "number > 0"
        return "number >= 0" if schema.get("minimum") == 0 else "number"
    if kind == "integer":
        lo, hi = schema.get("minimum"), schema.get("maximum")
        return f"integer {lo}..{hi}" if lo is not None and hi is not None else "integer" + (f" >= {lo}" if lo is not None else "")
    if kind == "object":
        return "object {" + ", ".join(schema.get("properties", {})) + "}"
    return kind or "value"


def entry(kind, name):
    from ..catalog import OPS
    spec = OPS[kind][name]
    example = spec["example"]
    return {
        "op": name, "kind": kind, "summary": spec["summary"], "group": spec["group"],
        "required": {k: {"type": type_text(s), "doc": doc} for k, (s, doc) in spec["required"].items()},
        "optional": {k: {"type": type_text(s), "doc": doc, "default": default}
                     for k, (s, doc, default) in spec["optional"].items() if k != "note"},
        "notes": spec["notes"],
        "example": {"version": 1, **{k: v for k, v in example.items() if v},
                    "exports": [{"solid": "part", "path": "part.stl"}]},
    }


def entry_text(item):
    import json
    lines = [f"## {item['op']} ({item['kind'][:-1]})", "", item["summary"], ""]
    if item["required"]:
        lines.append("Required:")
        lines += [f"  {k}: {v['type']} - {v['doc']}" for k, v in item["required"].items()]
    if item["optional"]:
        lines.append("Optional:")
        lines += [f"  {k}: {v['type']} - {v['doc']}" + (f" (default {v['default']})" if v["default"] is not None else "")
                  for k, v in item["optional"].items()]
    if item["notes"]:
        lines += ["", item["notes"]]
    lines += ["", "Example:", json.dumps(item["example"], indent=2), ""]
    return "\n".join(lines)


def overview():
    from ..catalog import OPS, RECIPE_FIELDS
    from ..expr import FUNCTIONS
    groups = {}
    for kind, ops in OPS.items():
        for name, spec in ops.items():
            groups.setdefault(kind, {}).setdefault(spec["group"], {})[name] = spec["summary"]
    return {"ok": True, "version": VERSION, "recipe_fields": RECIPE_FIELDS, "operations": groups,
            "functions": {name: doc for name, (_, _, _, doc) in FUNCTIONS.items()},
            "constants": ["pi", "tau", "e"],
            "next": "cdcad describe OP for properties and an example"}


def describe(args):
    from ..catalog import OPS
    if not args.op:
        result = overview()
        if args.text:
            lines = [f"CDCAD {VERSION} operations (cdcad describe OP for details)", ""]
            for kind, groups in result["operations"].items():
                lines.append(kind.upper())
                for group, ops in groups.items():
                    lines.append(f"  {group}")
                    lines += [f"    {name:16} {summary}" for name, summary in ops.items()]
                lines.append("")
            lines.append("Expression functions: " + ", ".join(result["functions"]) + "; constants pi, tau, e")
            return Text("\n".join(lines) + "\n")
        return result
    kinds = [args.kind] if args.kind else [k for k in OPS if args.op in OPS[k]]
    kinds = [k for k in kinds if args.op in OPS[k]]
    if not kinds:
        names = sorted({n for ops in OPS.values() for n in ops})
        raise CADError(f"No operation named {args.op!r}", hint=suggest(args.op, names) or "run cdcad describe to list them")
    items = [entry(k, args.op) for k in kinds]
    if args.text:
        return Text("\n".join(entry_text(item) for item in items))
    return {"ok": True, "operations": items}


GUIDE = """# CDCAD in one page

CDCAD builds meshes (STL, 3MF, OBJ, PLY, OFF, GLB) from JSON recipes. A recipe names 2D
profiles and 3D solids; nodes refer to each other by name, in any order.

## Workflow
1. Write recipe.json (skeleton below). `cdcad describe` lists operations; `cdcad describe OP`
   shows one with an example you can copy.
2. `cdcad validate recipe.json` checks schema, names and expressions without meshing; it
   also warns about unused parameters and nodes that no export reaches.
3. `cdcad render recipe.json -o view.png` draws the first exported solid (iso, front, top and
   right views) without writing a model. Look at it.
4. `cdcad build recipe.json --out-dir out` writes the exports and prints a JSON report with
   volume, area, bounds, extents, centre of mass and whether each mesh is a closed solid.
5. Add `checks` to the recipe so the build itself verifies what matters (a volume, a size, a
   fit on the printer bed); a failing check stops the build before any file is written.

Every command prints one JSON object. On failure it exits 2 and prints {"ok": false, "error",
"type", "hint"} to stderr; the hint usually names the fix (a misspelling, the right place).

## Understanding a model
- `cdcad views part.stl --text` describes the six sides as flat drawings: size, flat levels with
  depth, holes and bosses with positions from the lower-left corner. `--side top` for one side,
  `--map` adds character maps (no eyes needed), `-o part.png` or `.svg` a dimensioned drawing.
- `cdcad render part.stl -o p.png --view sides` shows all sides, `--cut y` or `--cut z=4.5` the inside.
- `cdcad inspect a.3mf` lists the parts of a file; `--part NAME` works on one of them.

## Changing an existing model
1. `cdcad features part.stl --image names.png` lists holes, slots, pockets, bosses and flat faces
   with names, sizes and positions.
2. `cdcad modify part.stl -o new.stl --edit "hole:3.2 diameter=4" --edit "top offset=2"` edits
   them and nothing else. New features go in the same way:
   `--edit "add hole on=top at=10,20 diameter=5 through"`, also slot, pocket, boss, text and drawings,
   in rings and grids, counterbored or slanted. `at` is [from left, from bottom] as `views` prints it.
   `add channel path=X,Y,Z;X,Y,Z;... diameter=4` runs a passage through the inside.
   `cdcad modify --help` lists every form with an example. `--stretch x 0 10` lengthens the part at a plane; holes stay round.
   `--within X0 Y0 Z0 X1 Y1 Z1` refuses the edit when anything outside that box would change.
3. `cdcad diff part.stl new.stl --image diff.png` shows what was added and removed. Check it.
`cdcad hollow part.stl -o new.stl --wall 2 --open top` takes the inside out; `--fill gyroid --cell 10
--thickness 1` leaves a lattice. `cdcad inside new.stl --thinner-than 1` lists closed cavities and thin
walls, `cdcad section new.stl --y 0` measures a cut.
In a recipe the same is import, then modify and stretch, then any boolean. `cdcad adopt part.stl
-o part.json` writes such a recipe with the hole and boss sizes as parameters.
`cdcad trace photo.jpg --sheet a4 -o part.json` turns a photo of a flat object into an outline.
`cdcad layers drawing.dxf -o part.stl --layer OUTLINE=5 --layer RIBS=5..12 --layer HOLES=cut` gives each
layer, shape id or colour of a DXF or SVG its own height; without --layer it lists them.

For a photo with any other background, take the object out first: `cdcad cutout photo.jpg -o cut.png --preview check.png`, look at
check.png, correct it with `--box X0 Y0 X1 Y1`, `--object X Y` or `--background X Y`, then trace cut.png. With `--sheet a4` it also
leaves out shadows on the paper, and the picture carries its scale, so `cdcad trace cut.png -o part.stl` needs no size.
For technical parts add `--regular`: circles, slots and rounded rectangles come out exact, with their sizes in the report.

## From a 3D scan

`cdcad scan part.ply --from m` says what a scan holds before you make anything of it: its size, the table it stands on, separate
things, and the flat faces, holes and round bosses with their sizes and distances. `-o part.stl` makes a closed solid of it, upright
on z = 0 without the table. For an exact part, take the measured sizes, round them to what was meant, and write a recipe; use the
solid itself for organic shapes or as something to compare with. `not_scanned` lists the areas the scanner never saw.

## Check against what was asked

Write the requirements down as a spec before you model or edit, and let `cdcad check part.stl spec.json` compare:

    {"tolerance": 0.1, "size": [120, 70, null], "wall": {"min": 1.2}, "pieces": 1, "fits": [220, 220, 250],
     "features": [{"name": "bolt holes", "kind": "hole", "diameter": 9, "axis": "z", "at": [[-48, -24], [48, -24]]}],
     "matches": {"file": "scan.ply", "within": 0.3, "align": true}}

Every line is pass, fail or "not measured", with the measured value. The exit code is 0 only when all pass. Before editing an
existing part, `cdcad check part.stl --make spec.json` writes down how it is now; change the lines your edit should change and check
the result against it. `cdcad check part.stl --against scan.ply --align` compares with a scan or another model.
A line is also "not measured" when the scan missed more than 5 % of the model; `--allow-unscanned 25` accepts that, for example for the
underside of a part that stood on a table.

## To the printer
`cdcad slice part.stl -o part.gcode --settings project.3mf --image p.png` slices with the OrcaSlicer, Bambu Studio
or PrusaSlicer on this computer, using the printer and presets of a project saved there. Without one, `--bed 220 220 250
--material PETG` describes a plain printer. The G-code is read back and refused if it leaves the bed or doesn't match the
model. `cdcad gcode part.gcode --model part.stl` checks any G-code. Nothing is ever sent to a printer.

## With other agents
Several agents on one project folder: `cdcad project claim DIR PART --as NAME --wait 60` gives a ticket or a place in the queue; edit with
`--ticket T`, then `cdcad project release DIR --ticket T`. Different parts never wait. `project status` shows who holds what, `project verify`
runs specs/PART.json, `project ready` says whether everything passes as it is now. `project features` and `project modify` edit a part by name.
Alone, no claim is needed.

## Many commands at once
`cdcad run -c "modify a.stl -o b.stl --edit 'hole1 diameter=5'" -c "diff a.stl b.stl"` starts up once, so it is much
faster than separate calls; `cdcad run steps.txt` reads one command per line.

## Skeleton
{
  "version": 1,
  "units": "mm",
  "params": {"w": 60, "d": 40, "h": 6, "r": 4},
  "profiles": {
    "outline": {"op": "rectangle", "size": ["=w", "=d"], "radius": 3},
    "hole": {"op": "circle", "radius": "=r", "center": ["=w/4", 0]},
    "plate": {"op": "difference", "inputs": ["outline", "hole"]}
  },
  "solids": {"part": {"op": "extrude", "profile": "plate", "height": "=h"}},
  "exports": [{"solid": "part", "path": "part.stl"}],
  "checks": [{"solid": "part", "volume": {"min": 1000}, "size_z": {"approx": "=h"}}]
}

## Conventions
- Lengths are in `units` (mm by default; um cm dm m km mil in ft yd pt pc); exported files are always in mm.
- A length may name its unit: params and options take "3/8in", expressions "=2in + 3mm". `--units in` on the
  commands for existing models sets what you type and read. `cdcad units 3/8in mm` converts;
  `cdcad units part.stl --from in -o fixed.stl` corrects a file made in the wrong unit.
- Right-handed axes, Z up. Angles in node properties are degrees; inside expressions
  sin/cos/tan take radians (use radians(deg)).
- box, cylinder, cone, sphere and torus are centred on the origin. extrude starts at z
  (default 0) and grows up. revolve turns profile X (radius, >= 0) and Y (height) about Z.
- A profile is 2D; turn it into a solid with extrude, revolve, loft or sweep.
- difference subtracts every later input from the first. union fuses; combine just collects.
- Booleans need closed solids; overlap parts slightly instead of touching faces or edges.
- transform applies scale, then rotate (XYZ degrees), then translate, about the origin.

## Expressions
- Any string value starting with = is arithmetic on params: "=w/2 + 3".
- Field properties (implicit f, graph f, function f, curve x/y, sweep curve x/y/z) are
  formulas of their variables (x, y, z or t) and may use params too: "x**2 + y**2 - r**2".
- Operators + - * / // % ** (not ^), comparisons, `a if cond else b`, and/or/not.
- Functions: FUNCTIONS. Constants: pi, tau, e.

## Maths-driven shapes
- function: area under y = f(x), or between x = f(y) and an axis for a revolve (vase, knob).
- curve: closed parametric outline (x(t), y(t)): gears, cams, roses, superellipses.
- graph: solid under z = f(x, y). implicit: solid where f(x, y, z) < 0 (gyroids, blobs;
  smin(a, b, k) blends fields). sweep: profile along a 3D path or curve (springs, threads,
  knots, pipes). extrude twist/scale: twisted vases, tapers. text: embossed labels.

## Checking a model
- `cdcad inspect part.stl --density 1.24 --bed 220 220 250` reports mass and printer fit.
- Report fields: is_volume (closed, consistently wound, positive volume), volume, area,
  extents, bounds, center_mass, components (separate pieces), mass_g with a density.

## Operations
OPERATIONS
"""


def guide_text():
    from ..catalog import OPS
    from ..expr import FUNCTIONS
    lines = []
    for kind, ops in OPS.items():
        lines.append(f"{kind}:")
        for name, spec in ops.items():
            required = ", ".join(spec["required"])
            lines.append(f"- {name}({required}): {spec['summary']}")
    return (GUIDE.replace("FUNCTIONS", ", ".join(FUNCTIONS)).replace("OPERATIONS", "\n".join(lines))
            .replace("CDCAD in one page", f"CDCAD {VERSION} in one page"))


def guide(args):
    text = guide_text()
    return Text(text) if args.text else {"ok": True, "version": VERSION, "format": "markdown", "text": text}
