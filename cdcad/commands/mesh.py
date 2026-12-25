"""Mesh inspection, editing, boolean, component, and section commands."""
from pathlib import Path

from ._output import add_output, add_report_units
from .._common import CADError, atomic_bytes
from ..schema import TRANSFORM
from ..units import convert, length, millimetres


def register(s):
    i = s.add_parser("inspect", help="Print mesh topology, bounds and volume; assumes coordinates are mm")
    i.set_defaults(handler=inspect)
    i.add_argument("input")
    i.add_argument("--part", help="Only this part of a 3MF or STEP file with several")
    add_report_units(i)
    i.add_argument("--require-solid", action="store_true")
    i.add_argument("--bed", nargs=3, type=length, metavar=("X", "Y", "Z"),
                   help="Build volume in mm; reports whether the part fits as modeled and in any axis-aligned orientation")
    i.add_argument("--require-fit", action="store_true", help="With --bed, fail unless the part fits in some axis-aligned orientation")
    i.add_argument("--density", type=float, metavar="G_PER_CM3",
                   help="Material density in g/cm^3 (PLA about 1.24, PETG 1.27, ABS 1.04); adds mass_g")
    edit = s.add_parser("edit", help="Transform/repair/cut/simplify an existing mesh in that order")
    edit.set_defaults(handler=edit_mesh)
    edit.add_argument("input")
    edit.add_argument("--scale", nargs=3, type=float, metavar=("X", "Y", "Z"))
    edit.add_argument("--rotate", nargs=3, type=float, metavar=("X", "Y", "Z"), help="Euler degrees")
    edit.add_argument("--translate", nargs=3, type=length, metavar=("X", "Y", "Z"))
    edit.add_argument("--repair", action="store_true")
    edit.add_argument("--cut-origin", nargs=3, type=length)
    edit.add_argument("--cut-normal", nargs=3, type=float)
    edit.add_argument("--no-cap", action="store_true")
    edit.add_argument("--faces", type=int)
    edit.add_argument("--hull", action="store_true")
    add_report_units(edit)
    add_output(edit)
    bo = s.add_parser("boolean", help="Solid mesh union/difference/intersection; first input is base for difference")
    bo.set_defaults(handler=boolean_meshes)
    bo.add_argument("operation", choices=["union", "difference", "intersection"])
    bo.add_argument("inputs", nargs="+")
    add_output(bo)
    sp = s.add_parser("split", help="Export disconnected components as separate STLs")
    sp.set_defaults(handler=split_mesh)
    sp.add_argument("input")
    sp.add_argument("--out-dir", required=True)
    sp.add_argument("--force", action="store_true")
    sp.add_argument("--allow-open", action="store_true")
    sec = s.add_parser("section", help="Export a horizontal cross section as SVG (coordinates assumed mm)")
    sec.set_defaults(handler=section_mesh)
    sec.add_argument("input")
    sec.add_argument("--z", required=True, type=length)
    add_report_units(sec)
    sec.add_argument("--output", "-o", required=True)
    sec.add_argument("--force", action="store_true")


def with_left_out(result, *notes):
    """The report, with what was left out of the files it was made from."""
    notes = list(dict.fromkeys(note for group in notes for note in group))
    return {**result, "notes": notes} if notes else result


def single_export(mesh, args, notes=()):
    from ..mesh import export_bytes, mesh_report

    unit = getattr(args, "units", "mm")
    path = Path(args.output).resolve()
    if path.exists() and not args.force:
        raise CADError(f"Output exists: {path}; use --force")
    data = export_bytes(mesh, path, args.allow_open)
    atomic_bytes(path, data)
    return with_left_out(convert({"ok": True, "path": str(path), "units": "mm", **mesh_report(mesh)}, unit), notes)


def inspect(args):
    from ..mesh import load_model, mesh_report, valid_mesh

    if args.require_fit and not args.bed:
        raise CADError("--require-fit needs --bed")
    if args.density is not None and not args.density > 0:
        raise CADError("--density must be positive (g/cm^3)")
    model = load_model(Path(args.input))
    mesh = model.mesh if args.part is None else model.part(args.part)
    if args.require_solid:
        valid_mesh(mesh)
    report = {"ok": True, "units": "mm", **mesh_report(mesh, args.density)}
    if len(model.parts) > 1 and args.part is None:
        report["parts"] = [{"name": name, "size": body.extents.round(4).tolist(), "volume": round(float(body.volume), 4),
                            "is_volume": bool(body.is_volume), "bounds": body.bounds.round(4).tolist()} for name, body in model.parts]
    if model.notes:
        report["notes"] = model.notes
    if args.bed:
        report["bed_fit"] = bed_fit(report["extents"], millimetres(args.bed, args.units))
        if args.require_fit and not report["bed_fit"]["fits_any_orientation"]:
            raise CADError(f"Part {[round(e, 3) for e in report['extents']]} mm does not fit a {millimetres(args.bed, args.units)} mm build volume "
                           "in any axis-aligned orientation")
    return convert(report, args.units)


FIT_TOLERANCE = 1e-4  # mm; STL stores float32, so a 140 mm part can read 140.00001


def bed_fit(extents, bed):
    """Compare part extents with a build volume, as modeled and with the axes reassigned freely."""
    if any(size <= 0 for size in bed):
        raise CADError("--bed sizes must be positive")
    as_modeled = all(e <= b + FIT_TOLERANCE for e, b in zip(extents, bed))
    # Axis-aligned orientations are permutations of the axes; the part fits in one
    # of them exactly when its sorted extents fit the sorted build volume.
    any_orientation = all(e <= b + FIT_TOLERANCE for e, b in zip(sorted(extents), sorted(bed)))
    return {"bed": list(bed), "fits": as_modeled, "fits_any_orientation": any_orientation,
            "clearance": [round(b - e, 6) for e, b in zip(extents, bed)]}


def boolean_meshes(args):
    from ..mesh import boolean, load_mesh

    if len(args.inputs) < 2:
        raise CADError("Boolean command requires at least two input files")
    meshes = [load_mesh(Path(x)) for x in args.inputs]
    return single_export(boolean(args.operation, meshes), args, [note for mesh in meshes for note in mesh.notes])


def edit_mesh(args):
    from ..mesh import clean_mesh, cut_mesh, load_mesh, transform_mesh

    mesh = load_mesh(Path(args.input))
    notes = mesh.notes
    args.translate, args.cut_origin = millimetres(args.translate, args.units), millimetres(args.cut_origin, args.units)
    mesh = transform_mesh(mesh, {k: getattr(args, k) for k in TRANSFORM if getattr(args, k, None) is not None})
    if args.repair:
        mesh = clean_mesh(mesh)
    if bool(args.cut_origin) != bool(args.cut_normal):
        raise CADError("Supply both --cut-origin and --cut-normal")
    if args.cut_origin:
        mesh = cut_mesh(mesh, args.cut_origin, args.cut_normal, cap=not args.no_cap)
    if args.faces is not None:
        if args.faces < 4:
            raise CADError("--faces must be >= 4")
        if args.faces < len(mesh.faces):
            mesh = mesh.simplify_quadric_decimation(face_count=args.faces)
    if args.hull:
        mesh = mesh.convex_hull
    return single_export(mesh, args, notes)


def winding_number(mesh, point):
    """Generalized winding number of a closed mesh around a point: about 1 inside, 0 outside.
    Sums the triangles' signed solid angles (Van Oosterom and Strackee, 1983)."""
    import numpy as np

    a, b, c = (mesh.triangles - np.asarray(point, dtype=float)).transpose(1, 0, 2)
    la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
    numerator = np.einsum("ij,ij->i", a, np.cross(b, c))
    denominator = (la*lb*lc + np.einsum("ij,ij->i", a, b)*lc + np.einsum("ij,ij->i", b, c)*la
                   + np.einsum("ij,ij->i", c, a)*lb)
    return float(np.sum(2*np.arctan2(numerator, denominator))/(4*np.pi))


def solid_bodies(mesh):
    """Connected shells grouped into bodies: an inward-facing shell (a void) stays with the
    smallest outward-facing shell that contains it, so a hollow part splits as one body."""
    import numpy as np
    import trimesh

    shells = mesh.split(only_watertight=False)
    outer = [s for s in shells if not (s.is_watertight and s.volume < 0)]
    voids = [s for s in shells if s.is_watertight and s.volume < 0]
    members = {i: [shell] for i, shell in enumerate(outer)}
    for void in voids:
        probe = void.vertices[:1]
        hosts = [i for i, shell in enumerate(outer) if shell.is_watertight and shell.volume > 0
                 and winding_number(shell, probe[0]) > 0.5]
        if hosts:
            members[min(hosts, key=lambda i: outer[i].volume)].append(void)
        else:
            members[len(members)] = [void]
            outer.append(void)
    bodies = [trimesh.util.concatenate(group) for group in members.values()]
    return sorted(bodies, key=lambda m: (-abs(m.volume), *np.round(m.centroid, 9)))


def split_mesh(args):
    from ..mesh import export_bytes, load_model

    model = load_model(Path(args.input))
    named = len(model.parts) > 1
    parts = [mesh for _, mesh in model.parts] if named else solid_bodies(model.mesh)
    pending = []
    for i, part in enumerate(parts):
        path = Path(args.out_dir).resolve()/f"part_{i:03d}.stl"
        if path.exists() and not args.force:
            raise CADError(f"Output exists: {path}; use --force")
        pending.append((path, export_bytes(part, path, args.allow_open)))
    for path, data in pending:
        atomic_bytes(path, data)
    result = {"ok": True, "parts": [str(p) for p, _ in pending]}
    if named:
        result["names"] = model.names
    return with_left_out(result, model.notes)


def svg_bytes(geom):
    """A profile as an SVG file in millimetres."""
    from shapely import affinity

    from .._profiles import polygons

    # SVG's Y axis points down while the mesh's points up. Write -Y so the drawing
    # looks like the part seen from +Z, and so the SVG importer (flip_y by default)
    # restores the original handedness instead of returning a mirror image.
    drawing = affinity.scale(geom, yfact=-1, origin=(0, 0))
    xmin, ymin, xmax, ymax = drawing.bounds
    paths = []
    for p in polygons(drawing):
        for ring in [p.exterior, *p.interiors]:
            xy = list(ring.coords)
            paths.append("M " + " L ".join(f"{x:.10g},{y:.10g}" for x, y in xy) + " Z")
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{xmax-xmin}mm" height="{ymax-ymin}mm" '
           f'viewBox="{xmin} {ymin} {xmax-xmin} {ymax-ymin}">'
           f'<path fill-rule="evenodd" d="{" ".join(paths)}"/></svg>\n')
    return svg.encode()


def section_mesh(args):
    from .._profiles import loops_fill
    from ..mesh import load_mesh

    if Path(args.output).exists() and not args.force:
        raise CADError("Section output exists; use --force")
    z = millimetres(args.z, args.units)
    mesh = load_mesh(Path(args.input))
    section = mesh.section(plane_origin=[0, 0, z], plane_normal=[0, 0, 1])
    if section is None:
        raise CADError("Plane does not intersect mesh")
    xy_loops = [loop[:, :2] for loop in section.discrete]
    geom = loops_fill(xy_loops)
    atomic_bytes(args.output, svg_bytes(geom))
    return with_left_out(convert({"ok": True, "units": "mm", "path": str(Path(args.output).resolve()), "z": z, "area": geom.area}, args.units), mesh.notes)
