"""cdcad scan: from a 3D scan to a clean solid and its measurements."""
import argparse
from pathlib import Path

import numpy as np

from .._common import CADError, UNITS, atomic_bytes
from ..units import convert, length, millimetres, unit_name
from ._output import add_report_units
from .existing import _target

SCAN_HELP = """\
start without -o: it lists what is in the scan (size, floor, separate things) and measures it.
  cdcad scan part.ply --from m                         sizes, flat faces, holes and round bosses with their distances
  cdcad scan part.ply --from m -o part.stl             a closed solid, upright on z = 0, without the table
  cdcad scan desk.pcd --from m --floor yes --pick 2 -o cup.stl       the second largest thing on the table
Scan files rarely say their unit; phones mostly use metres. The report's "placed" is the 4 x 4 transform from the
scan's own coordinates (in mm) to the result."""


def register(s):
    c = s.add_parser("scan", help="Turn a 3D scan (point cloud or phone mesh) into a clean closed solid, and measure it",
                     epilog=SCAN_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    c.set_defaults(handler=scan)
    c.add_argument("input", help="PLY, XYZ, PTS, CSV, PCD or LAS points, or a scanned mesh: OBJ, PLY, STL, GLB, 3MF")
    c.add_argument("-o", "--output", help="Solid to write (.stl, .3mf, ...)")
    c.add_argument("--points", metavar="FILE", help="Also write the cleaned points with normals (.ply or .xyz)")
    c.add_argument("--from", dest="source", type=unit_name, metavar="UNIT", help="Unit of the scan's numbers (m, mm, in, ...)")
    c.add_argument("--up", choices=["x", "y", "z", "-x", "-y", "-z"], help="The scan's own upward direction, used when no floor is found; write --up=-y for the negative ones (default z, for glTF y)")
    c.add_argument("--floor", choices=["auto", "yes", "no"], default="auto",
                   help="Remove the surface the part stands on: when it is clear (auto), the largest one with something on it (yes), or never (no)")
    c.add_argument("--pick", type=int, default=1, metavar="N", help="Which separate thing to keep, counted from the largest (default 1)")
    c.add_argument("--crop", nargs=6, type=length, metavar=("X0", "Y0", "Z0", "X1", "Y1", "Z1"), help="Keep only this box of the scan's own coordinates")
    c.add_argument("--detail", type=length, help="Size of the smallest detail to keep (default: from the spacing of the points)")
    c.add_argument("--keep-position", action="store_true", help="Leave the part where it was scanned instead of setting it upright at the origin")
    c.add_argument("--no-shapes", action="store_true", help="Skip measuring flat faces, holes and round bosses")
    c.add_argument("--image", help="Draw the solid (.png); needs -o")
    c.add_argument("--force", action="store_true", help="Replace existing files")
    add_report_units(c)


def _unit(args, points, suffix):
    """(millimetres per unit of the scan, remark)."""
    size = np.ptp(points, axis=0)
    if args.source:
        return UNITS[args.source], None
    if suffix in (".glb", ".gltf"):
        return 1000.0, "read as metres, which glTF files always use"
    if size.max() < 3 or size.max() > 5000:
        shown = " x ".join(f"{v:.3g}" for v in size)
        raise CADError(f"The scan is {shown} in its own numbers, which can't be millimetres", hint="say what they are, for example --from m or --from mm")
    return 1.0, "read as millimetres; if the sizes look wrong, give the unit with --from"


def scan(args):
    from .. import scan as scans
    if args.pick < 1:
        raise CADError("--pick counts from 1")
    if args.image and not args.output:
        raise CADError("--image goes with -o")
    output = _target(args.output, args.force) if args.output else None
    if output:
        from .._common import EXPORT_FORMATS
        if output.suffix.lower().lstrip(".") not in EXPORT_FORMATS:
            raise CADError(f"Cannot write {output.suffix or output.name}", hint=f"use {', '.join(EXPORT_FORMATS)}")
    kept = _target(args.points, args.force, (".ply", ".xyz")) if args.points else None
    image = _target(args.image, args.force, (".png",)) if args.image else None
    cloud, kind = scans.read(args.input)
    scale, remark = _unit(args, cloud.points, Path(args.input).suffix.lower())
    cloud.points = cloud.points*scale
    notes = [remark] if remark else []
    raw = [cloud.points.min(axis=0), cloud.points.max(axis=0)]
    first = np.eye(4)
    if not args.up and Path(args.input).suffix.lower() in (".glb", ".gltf"):
        args.up = "y"  # as fixed by the format, like its unit
    if args.up and args.up != "z":
        from trimesh.geometry import align_vectors
        way = np.eye(3)["xyz".index(args.up[-1])]*(-1 if args.up[0] == "-" else 1)
        first = np.round(align_vectors(way, [0, 0, 1]))
    crop = millimetres(args.crop, args.units) if args.crop else None
    if crop is not None:
        inside = ((cloud.points >= np.minimum(crop[:3], crop[3:])) & (cloud.points <= np.maximum(crop[:3], crop[3:]))).all(axis=1)
        if inside.sum() < 100:
            raise CADError(f"Only {int(inside.sum())} points lie in the crop box",
                           hint=f"the scan spans {raw[0].round(1).tolist()} to {raw[1].round(1).tolist()} mm")
        cloud = cloud.take(inside)
    cloud = cloud.moved(first)
    part, details = scans.clean(cloud, args.floor, args.pick, args.keep_position)
    rounded = lambda values, digits=3: (np.round(np.asarray(values, dtype=float), digits) + 0.0).tolist()
    result = {"ok": True, "units": "mm", "subject": Path(args.input).name, "read_as": kind, "scan_extents": rounded(raw[1] - raw[0]),
              "points": details["points"], "removed": {k: v for k, v in details["removed"].items() if v},
              "floor": details["floor"], "points_kept": details["kept"], "extents": rounded(np.ptp(part.points, axis=0)),
              "point_spacing": round(details["spacing"], 4), "noise": round(details["noise"], 4)}
    if details.get("things"):
        result["things"] = details["things"]
    result["placed"] = rounded(np.eye(4) if args.keep_position else details["placed"] @ first, 6)
    if output:
        from ..mesh import export_bytes
        detail = float(millimetres(args.detail, args.units)) if args.detail else None
        solid, made = scans.to_solid(part, details, detail)
        if args.keep_position:
            solid.apply_transform(np.linalg.inv(first))
        atomic_bytes(output, export_bytes(solid, output))
        result["path"], result["solid"] = str(output), {
            "extents": rounded(solid.extents), "bounds": rounded(solid.bounds), "volume": round(float(solid.volume), 3), "faces": len(solid.faces), **made}
        if made["not_scanned_percent"] > 5:
            notes.append(f"{made['not_scanned_percent']:g}% of the surface was never scanned and is a smooth guess; not_scanned says where")
        if image:
            from ..render import render_png
            atomic_bytes(image, render_png(solid, title=result["subject"]))
            result["image"] = str(image)
    if args.keep_position:
        part = part.moved(np.linalg.inv(first) @ details.get("back", np.eye(4)))
    if kept:
        atomic_bytes(kept, scans.write_points(part, kept))
        result["points_path"] = str(kept)
    if not args.no_shapes:
        from ..surfaces import describe_shapes, find_shapes
        shapes = find_shapes(part.points, part.normals, details["noise"], details["spacing"])
        result["shapes"], result["distances"] = describe_shapes(shapes, part.points, part.normals, details["spacing"])
    if notes:
        result["notes"] = notes
    if args.units != "mm":
        for shape in result.get("shapes", []):
            shape.pop("on", None)  # says a place in mm, which "offset" gives in the asked unit
    return convert(result, args.units)
