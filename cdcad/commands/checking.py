"""cdcad check: a model against a written specification, a scan or another model."""
import argparse
from pathlib import Path

from .._common import CADError, UNITS, atomic_bytes, json_bytes, read_json
from ..units import length, millimetres
from .existing import _subject_options, _target, load_subject, with_notes

CHECK_HELP = """\
A spec is a JSON file with only the lines you care about:
  {"units": "mm", "tolerance": 0.1, "size": [120, 70, null], "volume": {"min": 240000}, "pieces": 1, "cavities": 0,
   "wall": {"min": 1.2}, "fits": [220, 220, 250],
   "features": [{"name": "bolt holes", "kind": "hole", "diameter": 9, "axis": "z", "through": true, "at": [[-48, -24], [48, -24]]},
                {"kind": "hole", "diameter": [4.9, 5.1], "count": 6}],
   "distances": [{"between": ["hole1", "hole3"], "is": 48}],
   "matches": {"file": "scan.ply", "within": 0.3, "align": true, "allow_unscanned": 25}}
A size is a number (with the tolerance around it), [lowest, highest], {"min": 1}, {"max": 9} or {"is": 5, "tolerance": 0.02}.
Every line comes back as pass, fail or not measured. The exit code is 0 only when all of them pass.
  cdcad check part.stl --make spec.json                 write a spec from a model, to edit or to guard later changes
  cdcad check part.stl --against scan.ply --align       how far a model is from a scan, without a spec"""


def register(s):
    c = s.add_parser("check", help="Check a model against a specification, a scan or another model: pass, fail or not measured",
                     epilog=CHECK_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    c.set_defaults(handler=check)
    c.add_argument("input", help="Mesh file, STEP file or recipe .json (- for stdin)")
    c.add_argument("spec", nargs="?", help="Specification .json")
    c.add_argument("--against", metavar="FILE", help="Compare with this scan or model (in mm)")
    c.add_argument("--within", type=length, help="Allowed distance for --against (default 0.2 mm)")
    c.add_argument("--percent", type=float, help="Share that must be within it (default 95 for a scan, 100 for a model)")
    c.add_argument("--allow-unscanned", type=float, metavar="PERCENT", help="Share of the model a scan may have missed (default 5)")
    c.add_argument("--align", action="store_true", help="Move the --against file onto the model first")
    c.add_argument("--make", metavar="FILE", help="Write a spec that this model fulfils")
    c.add_argument("--image", help="Draw the model with the places that failed (.png)")
    c.add_argument("--force", action="store_true", help="Replace existing files")
    _subject_options(c)


def check(args):
    from ..spec import Named, describe, judge
    if args.make and (args.spec or args.against):
        raise CADError("--make writes a spec and goes with neither a spec nor --against")
    if not (args.make or args.spec or args.against):
        raise CADError("Nothing to check against", hint="give a spec.json, or --against FILE; --make spec.json writes one from the model")
    if not args.against and (args.within is not None or args.percent is not None or args.align or args.allow_unscanned is not None):
        raise CADError("--within, --percent, --align and --allow-unscanned go with --against", hint='in a spec: "matches": {"file": ..., "within": ..., "align": true}')
    made = _target(args.make, args.force, (".json",)) if args.make else None
    image = _target(args.image, args.force, (".png",)) if args.image else None
    if made and image:
        raise CADError("--image goes with a check, not with --make")
    # A wrong spec is reported before the model is built or loaded.
    spec, base = (read_json(args.spec), Path(args.spec).resolve().parent) if args.spec else ({"units": args.units}, Path.cwd())
    if not isinstance(spec, dict):
        raise CADError("A spec is a JSON object in braces", hint="cdcad check --help shows one")
    spec = {"units": args.units, **spec}
    mesh, label = load_subject(args.input, args.solid, args.set, args.base_dir, args.part)
    if made:
        written = describe(mesh, args.units)
        atomic_bytes(made, json_bytes(written))
        return with_notes({"ok": True, "subject": label, "path": str(made), "units": args.units, "features": sum(len(f["at"]) for f in written.get("features", [])),
                           "next": "delete what does not matter, set the tolerances, then cdcad check MODEL " + made.name}, mesh)
    if args.against:
        unit = spec["units"]
        if unit not in UNITS:
            raise CADError(f"Unknown unit {unit!r}")
        within = float(millimetres(args.within, args.units)) if args.within is not None else 0.2
        entry = {"file": str(Path(args.against).resolve()), "within": within/UNITS[unit], "align": args.align}
        entry |= {key: value for key, value in (("percent", args.percent), ("allow_unscanned", args.allow_unscanned)) if value is not None}
        earlier = spec.get("matches", [])
        spec = {**spec, "matches": [*(earlier if isinstance(earlier, list) else [earlier]), entry]}
    result = {"subject": label, **judge(mesh, spec, base, parts=Named(mesh.parts) if len(getattr(mesh, "parts", [])) > 1 else None)}
    if image:
        from ..render import render_png
        scale, labels = UNITS[result["units"]], []
        for line in result["results"]:
            if line["result"] != "pass":
                places = line.get("at") or [w["at"] for w in line.get("worst", [])]
                labels += [(line["check"].split(" at ")[0], [v*scale for v in place]) for place in places[:4] if len(place) == 3 and None not in place]
        atomic_bytes(image, render_png(mesh, title=f"{label}: {'pass' if result['ok'] else 'does not pass'}", labels=labels))
        result["image"] = str(image)
    return with_notes({"ok": result.pop("ok"), **result}, mesh)
