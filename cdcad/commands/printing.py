"""Commands for the way to the printer: slice a model into G-code, and check G-code."""
from pathlib import Path

from .._common import CADError, atomic_bytes
from ..slicing import MATERIALS, NAMES
from .existing import _target
from .view import load_subject, with_notes

SLICE_HELP = """\
where the settings come from (one of these):
  --settings project.3mf         a project (or sliced file) saved in OrcaSlicer or Bambu Studio: its printer, process and
                                 filament are used for your model. With PrusaSlicer, an exported config.ini
  --bed 220 220 250              a plain Marlin printer of that size; add --nozzle and --material if needed
  --printer P --process Q --filament F      presets by name (OrcaSlicer, Bambu Studio); --list shows them
--layer, --infill, --walls, --supports, --brim, --temperature and --set change those settings.
The G-code is read back and checked against the bed and the model before it is written."""


def register(s):
    import argparse
    c = s.add_parser("slice", help="Turn a model into G-code with OrcaSlicer, Bambu Studio or PrusaSlicer, and check the result",
                     epilog=SLICE_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    c.set_defaults(handler=slice_command)
    c.add_argument("input", nargs="?", help="Mesh file, STEP file or recipe .json")
    c.add_argument("-o", "--output", help="G-code file to write (.gcode)")
    c.add_argument("--force", action="store_true", help="Replace existing files")
    c.add_argument("--image", help="Also draw the toolpaths: first, middle and last layer and a front view (.png)")
    c.add_argument("--list", action="store_true", help="List the slicers on this computer and your own presets")
    c.add_argument("--slicer", metavar="NAME", help="orca, bambu, prusa, or the path of the program (default: the first one found)")
    c.add_argument("--settings", metavar="FILE", help="Project .3mf, or config .ini for PrusaSlicer")
    c.add_argument("--bed", nargs=3, type=float, metavar=("X", "Y", "Z"), help="Size of a plain printer in mm")
    c.add_argument("--nozzle", type=float, help="Nozzle of the plain printer in mm (default 0.4)")
    c.add_argument("--printer", help="Printer preset")
    c.add_argument("--process", help="Process preset")
    c.add_argument("--filament", help="Filament preset")
    c.add_argument("--material", type=str.upper, choices=list(MATERIALS), help="Filament of the plain printer (default PLA)")
    c.add_argument("--layer", type=float, help="Layer height in mm")
    c.add_argument("--infill", type=float, metavar="PERCENT")
    c.add_argument("--walls", type=int, help="Number of walls")
    c.add_argument("--supports", action=argparse.BooleanOptionalAction, default=None, help="Print supports, or not")
    c.add_argument("--brim", type=float, metavar="WIDTH", help="Brim in mm")
    c.add_argument("--temperature", nargs=2, type=float, metavar=("NOZZLE", "BED"))
    c.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                   help='Any other setting of the slicer, by its own name, repeatable: --set "curr_bed_type=Textured PEI Plate"')
    c.add_argument("--part", help="Only this part of a 3MF or STEP file with several (cdcad inspect lists them)")
    c.add_argument("--solid", help="Recipe solid to use (default: the first export)")
    c.add_argument("--base-dir", help="Resolve recipe input paths here (default: the recipe's folder)")
    c.add_argument("--param", action="append", default=[], metavar="NAME=VALUE", help="Override a recipe parameter")

    g = s.add_parser("gcode", help="Check a G-code file: bed, temperatures, layers, filament, time, and whether it matches a model",
                     description="Reads .gcode, or the first plate of a sliced .3mf. Exits 2 when something is wrong.")
    g.set_defaults(handler=gcode_command)
    g.add_argument("input", help="G-code file")
    g.add_argument("--model", help="Mesh file or recipe the print should match, in the same orientation")
    g.add_argument("--bed", nargs=3, type=float, metavar=("X", "Y", "Z"), help="Bed size in mm, when the file doesn't say")
    g.add_argument("--image", help="Draw the toolpaths (.png)")
    g.add_argument("--layer", type=int, help="Draw only this layer, counted from 1")
    g.add_argument("--force", action="store_true", help="Replace an existing image")


def _checked(found, area, model, image, layer=None):
    from ..gcode import examine, picture
    report, problems, remarks = examine(found, area, model)
    if image:
        atomic_bytes(image, picture(found, layer))
        report["image"] = str(image)
    if remarks:
        report["remarks"] = remarks
    return report, problems


def listing(args):
    from ..slicing import Presets, installed
    result = {"ok": True, "slicers": {}}
    for kind, path in installed().items():
        entry = {"name": NAMES[kind], "path": path}
        if kind != "prusa":
            known = Presets(kind, path)
            entry["your_presets"] = {label: known.own.get(what, []) for what, label in
                                     (("machine", "printer"), ("process", "process"), ("filament", "filament"))}
            entry["built_in"] = {label: len(known.files.get(what, {})) - len(known.own.get(what, [])) for what, label in
                                 (("machine", "printer"), ("process", "process"), ("filament", "filament"))}
        result["slicers"][kind] = entry
    return result


def slice_command(args):
    from ..slicing import slice_solid
    if args.list:
        return listing(args)
    if not args.input or not args.output:
        raise CADError("slice needs a model and -o FILE.gcode", hint="cdcad slice --help shows where the settings come from")
    names = args.printer, args.process, args.filament
    given = [bool(args.settings), bool(args.bed), any(names)]
    if sum(given) != 1:
        raise CADError("Say where the settings come from: one of --settings FILE, --bed X Y Z, or --printer, --process and --filament",
                       hint="for a real printer, save a project in your slicer once and use --settings project.3mf")
    if any(names) and not all(names):
        raise CADError("Presets need all three: --printer, --process and --filament")
    if args.nozzle and not args.bed:
        raise CADError("--nozzle goes with --bed; other settings bring their own")
    if args.settings and not Path(args.settings).is_file():
        raise CADError(f"Settings file not found: {args.settings}")
    sizes = [*(args.bed or []), *(v for v in (args.nozzle, args.layer) if v is not None)]
    if any(not v > 0 for v in sizes) or (args.infill is not None and not 0 <= args.infill <= 100):
        raise CADError("--bed, --nozzle and --layer must be positive and --infill between 0 and 100")
    settings = {}
    for text in args.set:
        key, sign, value = text.partition("=")
        if not sign or not key.strip():
            raise CADError(f"--set needs NAME=VALUE, not {text!r}")
        settings[key.strip()] = value.strip()
    output = _target(args.output, args.force, (".gcode",))
    image = _target(args.image, args.force, (".png",)) if args.image else None
    mesh, label = load_subject(args.input, args.solid, args.param, args.base_dir, args.part)
    data, found, area, slicer, placed = slice_solid(
        mesh, output, args.slicer, args.settings, names if any(names) else None, args.bed, args.nozzle,
        {"layer": args.layer, "infill": args.infill, "walls": args.walls, "supports": args.supports, "brim": args.brim,
         "temperature": args.temperature, "material": args.material, "set": settings})
    report, problems = _checked(found, area, placed, image)
    if problems:
        raise CADError("The G-code is not right: " + "; ".join(problems), hint="nothing was written; change the settings, or look at the model in the slicer")
    atomic_bytes(output, data)
    return with_notes({"ok": True, "path": str(output), "subject": label, "slicer": slicer, **report}, mesh)


def gcode_command(args):
    from ..gcode import read
    image = _target(args.image, args.force, (".png",)) if args.image else None
    if args.layer and not image:
        raise CADError("--layer goes with --image")
    model = load_subject(args.model)[0] if args.model else None
    report, problems = _checked(read(args.input), [0, 0, *args.bed] if args.bed else None, model, image, args.layer)
    return {"ok": not problems, "path": str(args.input), **({"problems": problems} if problems else {}), **report}
