"""Exact solids from OpenCascade (the B-rep kernel behind FreeCAD and CadQuery).

The hybrid engine uses this module for solids whose whole history is made of the operations
below: primitives, extrusions of plain profiles, booleans, transforms, plain revolves
and lofts, and fillets and chamfers. Fillets here are exact rolling-ball surfaces on the
real edges, so they are fast even on unions. Anything else stays on the triangle-mesh path.

Shapes are built in the recipe's units. A shape becomes a mesh (for checks, STL and the
renders) by tessellation, and becomes a STEP file with its exact curved faces.

The OCP package (cadquery-ocp) is an optional install: ``pip install cdcad[brep]``.
"""
import math
import os
import tempfile

import numpy as np
import trimesh

from ._common import CADError

def _flush_c_streams():
    """Flush the C library's stdio buffers, which is where OpenCascade's C++ streams write."""
    import ctypes
    import sys
    try:
        library = ctypes.CDLL("msvcrt") if sys.platform == "win32" else ctypes.CDLL(None)
        library.fflush(None)
    except (OSError, AttributeError):
        pass


class _quiet:
    """Silence OpenCascade's own console messages: they are written to the process's
    standard output, which must carry only the command's JSON result."""

    def __enter__(self):
        import sys
        sys.stdout.flush()
        self.saved = os.dup(1)
        self.null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(self.null, 1)
        return self

    def __exit__(self, *exc):
        import sys
        sys.stdout.flush()
        _flush_c_streams()  # C++ output buffered during the block must go to the null device
        os.dup2(self.saved, 1)
        os.close(self.saved)
        os.close(self.null)
        return False

BREP_PRIMITIVES = ("box", "cylinder", "cone", "sphere", "torus")
BREP_OPS = BREP_PRIMITIVES + ("import", "extrude", "revolve", "loft", "union", "difference", "intersection", "transform",
                              "mirror", "cut", "fillet", "chamfer")


_silenced = False


def available():
    """True when the OpenCascade bindings can be imported. The first time it is true, OpenCascade's
    default message printers are removed: they write progress lines (such as "Write Done") to the
    process's standard output, which must carry only the command's JSON result."""
    global _silenced
    try:
        import OCP.BRepPrimAPI  # noqa: F401
    except ImportError:
        return False
    if not _silenced:
        from OCP.Message import Message
        Message.DefaultMessenger_s().Printers().Clear()
        _silenced = True
    return True


def _require():
    try:
        import OCP  # noqa: F401
    except ImportError as exc:
        raise CADError("This solid needs the OpenCascade B-rep kernel, which is not installed",
                       hint="pip install cdcad[brep]  (or set edges to concave/convex to use the mesh method)") from exc


def _pnt(x, y, z):
    from OCP.gp import gp_Pnt
    return gp_Pnt(float(x), float(y), float(z))


def _ax2(origin=(0, 0, 0), direction=(0, 0, 1)):
    from OCP.gp import gp_Ax2, gp_Dir
    return gp_Ax2(_pnt(*origin), gp_Dir(*[float(v) for v in direction]))


def _move(shape, x, y, z):
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    trsf = gp_Trsf()
    trsf.SetTranslation(gp_Vec(float(x), float(y), float(z)))
    return BRepBuilderAPI_Transform(shape, trsf, True).Shape()


def _polygon_face(points, z):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeFace
    poly = BRepBuilderAPI_MakePolygon()
    for x, y in points:
        poly.Add(_pnt(x, y, z))
    poly.Close()
    return BRepBuilderAPI_MakeFace(poly.Wire(), True).Face()


def _prism(face, height):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Vec
    return BRepPrimAPI_MakePrism(face, gp_Vec(0, 0, float(height)), True).Shape()


def _cut(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    op = BRepAlgoAPI_Cut(a, b)
    if not op.IsDone():
        raise CADError("OpenCascade could not subtract these solids", hint="check that they overlap properly")
    return op.Shape()


def _fuse(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Fuse
    op = BRepAlgoAPI_Fuse(a, b)
    if not op.IsDone():
        raise CADError("OpenCascade could not fuse these solids")
    return op.Shape()


def _common(a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
    op = BRepAlgoAPI_Common(a, b)
    if not op.IsDone():
        raise CADError("OpenCascade could not intersect these solids")
    return op.Shape()


def _faceted_cone(node):
    """A cylinder or cone with an explicit number of flat sides, placed as the mesh path places it."""
    count, half = node["segments"], node["height"]/2
    angles = np.arange(count)*math.tau/count
    ring = np.column_stack([np.cos(angles), np.sin(angles)])
    bottom = ring*node["radius"]
    top_radius = node["radius"] if node["op"] == "cylinder" else node.get("radius_top", 0)
    if top_radius == node["radius"]:
        return _prism(_polygon_face(bottom, -half), node["height"])
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    maker = BRepOffsetAPI_ThruSections(True, True)
    maker.AddWire(_planar_wire(bottom, lambda q: _pnt(q[0], q[1], -half)))
    if top_radius > 0:
        maker.AddWire(_planar_wire(ring*top_radius, lambda q: _pnt(q[0], q[1], half)))
    else:
        maker.AddVertex(BRepBuilderAPI_MakeVertex(_pnt(0, 0, half)).Vertex())
    maker.Build()
    if not maker.IsDone():
        raise CADError("OpenCascade could not build this cone")
    return maker.Shape()


def primitive(node):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeCone, \
        BRepPrimAPI_MakeSphere, BRepPrimAPI_MakeTorus
    op = node["op"]
    if "segments" in node and op in ("cylinder", "cone"):
        return _faceted_cone(node)
    if op == "cone" and node.get("radius_top", 0) == node["radius"]:
        op = "cylinder"  # OpenCascade's cone needs two different radii
    if op == "box":
        x, y, z = node["size"]
        return _move(BRepPrimAPI_MakeBox(float(x), float(y), float(z)).Shape(), -x/2, -y/2, -z/2)
    if op == "cylinder":
        h = node["height"]
        return BRepPrimAPI_MakeCylinder(_ax2((0, 0, -h/2)), float(node["radius"]), float(h)).Shape()
    if op == "cone":
        h = node["height"]
        return BRepPrimAPI_MakeCone(_ax2((0, 0, -h/2)), float(node["radius"]), float(node.get("radius_top", 0)),
                                    float(h)).Shape()
    if op == "sphere":
        return BRepPrimAPI_MakeSphere(_pnt(0, 0, 0), float(node["radius"])).Shape()
    if op == "torus":
        if node["minor"] >= node["major"]:
            raise CADError("torus minor radius must be less than the major radius")
        return BRepPrimAPI_MakeTorus(_ax2(), float(node["major"]), float(node["minor"])).Shape()
    raise CADError(f"Not a B-rep primitive: {op}")


def extruded(geom, node):
    """Prism of a shapely (multi)polygon from z = node['z'] up by node['height']."""
    z0 = float(node.get("z", 0))
    polygons = [geom] if geom.geom_type == "Polygon" else list(geom.geoms)
    result = None
    for poly in polygons:
        solid = _prism(_polygon_face(list(poly.exterior.coords)[:-1], z0), node["height"])
        for hole in poly.interiors:
            solid = _cut(solid, _prism(_polygon_face(list(hole.coords)[:-1], z0), node["height"]))
        result = solid if result is None else _fuse(result, solid)
    return result


def mirrored(shape, node):
    """Reflection in the plane through ``origin`` with ``normal``; ``keep`` also fuses the original."""
    from OCP.gp import gp_Trsf, gp_Ax2, gp_Dir
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    normal = np.asarray(node.get("normal", [1, 0, 0]), dtype=float)
    normal = normal/np.linalg.norm(normal)
    origin = node.get("origin", [0, 0, 0])
    trsf = gp_Trsf()
    trsf.SetMirror(gp_Ax2(_pnt(*origin), gp_Dir(*normal.tolist())))
    reflected = BRepBuilderAPI_Transform(shape, trsf, True).Shape()
    return _fuse(shape, reflected) if node.get("keep", False) else reflected


def cut_by_plane(shape, node):
    """Keep the side of the plane through ``origin`` that ``normal`` points to (a cap is always closed)."""
    from OCP.gp import gp_Trsf, gp_Ax3, gp_Dir
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    normal = np.asarray(node["normal"], dtype=float)
    normal = normal/np.linalg.norm(normal)
    # Centre the half-space on the shape, not on the given origin: the origin may be anywhere on
    # the plane, and a box around a distant one would cut away parts of the kept side.
    lo, hi = bounds(shape)
    centre, diagonal = (lo + hi)/2, float(np.linalg.norm(hi - lo))
    distance = float(np.dot(centre - np.asarray(node["origin"], dtype=float), normal))
    origin = centre - distance*normal
    size = 4*(diagonal + abs(distance)) + 1.0
    half_space = BRepPrimAPI_MakeBox(_pnt(-size/2, -size/2, 0), size, size, size).Shape()
    placement = gp_Trsf()
    placement.SetTransformation(gp_Ax3(_pnt(*origin), gp_Dir(*normal.tolist())))
    placement.Invert()
    half_space = BRepBuilderAPI_Transform(half_space, placement, True).Shape()
    result = _common(shape, half_space)
    if not _faces(result):
        raise CADError("The cut removes the whole solid", hint="normal points to the side that is kept; flip it or move origin")
    return result


def _planar_wire(points, to_3d):
    """A closed wire through 2D points mapped to 3D by ``to_3d``."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon
    poly = BRepBuilderAPI_MakePolygon()
    for point in points:
        poly.Add(to_3d(point))
    poly.Close()
    return poly.Wire()


def revolved(geom, node):
    """Solid of revolution about the Z axis; the profile's X is the radius and its Y is Z."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeRevol
    from OCP.gp import gp_Ax1, gp_Dir
    ring = list(geom.exterior.coords)[:-1]
    wire = _planar_wire(ring, lambda q: _pnt(q[0], 0, q[1]))
    face = BRepBuilderAPI_MakeFace(wire, True).Face()
    angle = math.radians(float(node.get("angle", 360)))
    axis = gp_Ax1(_pnt(0, 0, 0), gp_Dir(0, 0, 1))
    maker = BRepPrimAPI_MakeRevol(face, axis, angle, True)
    if not maker.IsDone():
        raise CADError("OpenCascade could not revolve this profile",
                       hint="keep the profile on the X >= 0 side and away from self-intersections")
    return maker.Shape()


def lofted(sections, smooth=False):
    """Solid through polygon sections at increasing z: ruled faces between them, or curved ones
    when ``smooth``. Each section is (shapely polygon, z)."""
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    maker = BRepOffsetAPI_ThruSections(True, not smooth)
    for geom, z in sections:
        ring = list(geom.exterior.coords)[:-1]
        maker.AddWire(_planar_wire(ring, lambda q, z=z: _pnt(q[0], q[1], z)))
    maker.Build()
    if not maker.IsDone():
        raise CADError("OpenCascade could not loft these sections",
                       hint="use sections with the same number of corners, or add an intermediate section")
    return maker.Shape()


def transformed(shape, node):
    from OCP.gp import gp_Trsf, gp_Pnt, gp_Dir, gp_Ax1, gp_GTrsf
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform, BRepBuilderAPI_GTransform
    scale = [float(v) for v in node.get("scale", [1, 1, 1])]
    if scale[0] == scale[1] == scale[2]:
        trsf_scale = gp_Trsf()
        trsf_scale.SetScale(gp_Pnt(0, 0, 0), scale[0])
        shape = BRepBuilderAPI_Transform(shape, trsf_scale, True).Shape()
    else:
        # Different factors per axis give a general affine surface, which OpenCascade's
        # generalised transform handles (the result has B-spline faces).
        general = gp_GTrsf()
        for k, factor in enumerate(scale, start=1):
            general.SetValue(k, k, factor)
        shape = BRepBuilderAPI_GTransform(shape, general, True).Shape()
    rx, ry, rz = (math.radians(a) for a in node.get("rotate", [0, 0, 0]))
    trsf_rotation = gp_Trsf()
    # Same convention as the mesh path: euler_matrix(sxyz) applies x, then y, then z.
    for angle, axis in ((rx, (1, 0, 0)), (ry, (0, 1, 0)), (rz, (0, 0, 1))):
        step = gp_Trsf()
        step.SetRotation(gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(*axis)), angle)
        trsf_rotation = step.Multiplied(trsf_rotation)
    tx, ty, tz = node.get("translate", [0, 0, 0])
    from OCP.gp import gp_Vec
    trsf_move = gp_Trsf()
    trsf_move.SetTranslation(gp_Vec(float(tx), float(ty), float(tz)))
    total = trsf_move.Multiplied(trsf_rotation)
    return BRepBuilderAPI_Transform(shape, total, True).Shape()


def _unique_edges(shape):
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS
    edges, explorer = [], TopExp_Explorer(shape, TopAbs_EDGE)
    while explorer.More():
        edge = TopoDS.Edge(explorer.Current())
        if not any(edge.IsSame(seen) for seen in edges):
            edges.append(edge)
        explorer.Next()
    return edges


def _faces(shape):
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS
    result, explorer = [], TopExp_Explorer(shape, TopAbs_FACE)
    while explorer.More():
        result.append(TopoDS.Face(explorer.Current()))
        explorer.Next()
    return result


def _normal_at(face, point):
    """Outward unit normal of ``face`` at a point on it (None where undefined)."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface
    from OCP.TopAbs import TopAbs_REVERSED
    from OCP.TopLoc import TopLoc_Location
    location = TopLoc_Location()
    surface = BRep_Tool.Surface_s(face, location)
    local = point.Transformed(location.Transformation().Inverted())
    uv = ShapeAnalysis_Surface(surface).ValueOfUV(local, 1e-7)
    props = BRepLProp_SLProps(BRepAdaptor_Surface(face), uv.X(), uv.Y(), 1, 1e-9)
    if not props.IsNormalDefined():
        return None
    normal = props.Normal()
    if face.Orientation() == TopAbs_REVERSED:
        normal.Reverse()
    return np.array([normal.X(), normal.Y(), normal.Z()], dtype=float)


def edge_convexity(shape, faces, edge, size):
    """'convex', 'concave' or None (flat, or undecided) for an edge of ``shape``.

    The two faces meeting at the edge are sampled at its midpoint. Stepping from the midpoint
    along the difference of their outward normals leaves a solid whose edge is convex, and
    enters one whose edge is concave."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN, TopAbs_OUT
    from OCP.gp import gp_Pnt
    owners = [f for f in faces if any(edge.IsSame(e) for e in _unique_edges(f))]
    if len(owners) != 2:
        return None
    curve = BRepAdaptor_Curve(edge)
    mid = 0.5*(curve.FirstParameter() + curve.LastParameter())
    p = curve.Value(mid)
    origin = np.array([p.X(), p.Y(), p.Z()])
    n1, n2 = (_normal_at(f, p) for f in owners)
    if n1 is None or n2 is None:
        return None
    difference = n1 - n2
    if np.linalg.norm(difference) < 1e-6:
        return None  # flat join: the two faces continue each other
    step = origin + 1e-3*size*difference/np.linalg.norm(difference)
    classifier = BRepClass3d_SolidClassifier(shape, gp_Pnt(*step), 1e-7)
    state = classifier.State()
    if state == TopAbs_OUT:
        return "convex"
    if state == TopAbs_IN:
        return "concave"
    return None


def selected_edges(shape, which, size):
    """Edges of ``shape`` whose convexity matches ``which`` ('all', 'convex' or 'concave')."""
    edges = _unique_edges(shape)
    if which == "all":
        return edges
    faces = _faces(shape)
    extent = max(size, 1e-6)
    return [e for e in edges if edge_convexity(shape, faces, e, extent) == which]


def _edge_attempt(shape, size, kind, which):
    """One attempt at rounding or bevelling the selected edges by ``size``."""
    if kind == "fillet":
        from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
        maker = BRepFilletAPI_MakeFillet(shape)
    else:
        from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer
        maker = BRepFilletAPI_MakeChamfer(shape)
    edges = selected_edges(shape, which, size)
    if not edges:
        return shape  # nothing of this kind to round, as on the mesh path
    for edge in edges:
        maker.Add(float(size), edge)
    refused = CADError(f"OpenCascade could not {kind} every edge at size {size:g}",
                       hint="the size may be too large for the thinnest part, or a face may be too narrow; "
                            "try a smaller size")
    try:
        maker.Build()
        result = maker.Shape() if maker.IsDone() else None
    except Exception as exc:  # OCP turns OpenCascade's C++ failures into its own exception types
        raise refused from exc
    # IsDone only says that OpenCascade finished: with a size that does not fit it can still
    # return faces that pass through each other.
    if result is None or not is_valid(result):
        raise refused
    return result


def is_valid(shape):
    """True when OpenCascade's checker finds no fault in a shape and it has a positive volume."""
    from OCP.BRepCheck import BRepCheck_Analyzer
    return bool(BRepCheck_Analyzer(shape).IsValid()) and volume(shape) > 0


def edge_operation(shape, size, kind, which="all", notes=None):
    """Round (fillet) or bevel (chamfer) the edges of a solid by ``size``. ``which`` is 'all',
    'convex' or 'concave': the edges whose solid angle is that kind.

    OpenCascade sometimes refuses a radius that is too large for a narrow face. Then the size is
    halved, up to three times, and the size used is appended to ``notes``."""
    failure = None
    for step in range(4):
        candidate = size/2**step
        try:
            result = _edge_attempt(shape, candidate, kind, which)
        except CADError as exc:
            failure = exc
            continue
        if step and notes is not None:
            notes.append(f"{kind} of {size:g} {which} edges was refused by OpenCascade; used {candidate:g} instead")
        return result
    raise failure


def build(node, children, notes=None):
    """The shape of a B-rep solid node. ``children`` are shapes of its inputs, in order;
    ``notes`` collects remarks about what was done differently from the recipe."""
    op = node["op"]
    if op in BREP_PRIMITIVES:
        return primitive(node)
    if op == "import":
        return read_step(node["_file"], node["_scale"], node.get("part"))
    if op == "extrude":
        return extruded(node["_profile"], node)
    if op in ("union", "difference", "intersection"):
        result = children[0]
        for other in children[1:]:
            result = {"union": _fuse, "difference": _cut, "intersection": _common}[op](result, other)
        return result
    if op == "transform":
        return transformed(children[0], node)
    if op == "revolve":
        return revolved(node["_profile"], node)
    if op == "loft":
        return lofted(node["_sections"], node.get("smooth", False))
    if op == "mirror":
        return mirrored(children[0], node)
    if op == "cut":
        return cut_by_plane(children[0], node)
    if op in ("fillet", "chamfer"):
        return edge_operation(children[0], node["radius" if op == "fillet" else "distance"], op,
                              node.get("edges", "all"), notes)
    raise CADError(f"Not a B-rep operation: {op}")


def tessellate(shape, extent, angle=0.1, deflection=None):
    """Triangle mesh of a shape, with coordinates in its own units. ``deflection`` is the largest
    sag between a facet and the true surface; by default it is 0.1% of ``extent``, the largest
    size of the shape. ``angle`` (radians) is the largest turn allowed between neighbouring
    facets on curved faces."""
    _require()
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    if deflection is None:
        deflection = max(extent, 1e-6)*1e-3
    with _quiet():
        BRepMesh_IncrementalMesh(shape, deflection, False, angle, True)
    # One mesh per solid: parts of an assembly that touch must not fuse where they meet.
    meshes = [_triangles(solid) for solid in _bodies(shape)]
    meshes = [mesh for mesh in meshes if len(mesh.faces)]
    if not meshes:
        raise CADError("OpenCascade produced no triangles for the solid")
    return meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)


def _bodies(shape):
    """The solids of a shape, then shells outside any solid, then loose faces as one compound.
    Together they hold every face, so nothing in a file is dropped."""
    from OCP.BRep import BRep_Builder
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopoDS import TopoDS_Compound

    def find(*kinds):
        result, explorer = [], TopExp_Explorer(shape, *kinds)
        while explorer.More():
            result.append(explorer.Current())
            explorer.Next()
        return result
    bodies = find(TopAbs_SOLID) + find(TopAbs_SHELL, TopAbs_SOLID)
    loose = find(TopAbs_FACE, TopAbs_SHELL)
    if loose:
        compound, builder = TopoDS_Compound(), BRep_Builder()
        builder.MakeCompound(compound)
        for face in loose:
            builder.Add(compound, face)
        bodies.append(compound)
    return bodies


class _Numbers:
    """A number for each distinct edge or vertex, whichever way round it is used."""

    def __init__(self):
        self.seen, self.count = {}, 0

    def of(self, shape):
        same = self.seen.setdefault(hash(shape), [])
        for other, number in same:
            if other.IsSame(shape):
                return number
        self.count += 1
        same.append((shape, self.count))
        return self.count


def _triangles(shape):
    """The mesh of an already triangulated shape. Faces are joined along the edges they share, not
    where points happen to coincide, so tiny faces cannot tear it."""
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_REVERSED
    from OCP.TopExp import TopExp, TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    edges, corners = _Numbers(), _Numbers()
    points, faces, links, shared, offset = [], [], [], {}, 0
    for face in _faces(shape):
        location = TopLoc_Location()
        triangulation = BRep_Tool.Triangulation_s(face, location)
        if triangulation is None:
            continue
        transform = location.Transformation()
        for i in range(1, triangulation.NbNodes()+1):
            p = triangulation.Node(i).Transformed(transform)
            points.append((p.X(), p.Y(), p.Z()))
        reverse = face.Orientation() == TopAbs_REVERSED
        for i in range(1, triangulation.NbTriangles()+1):
            a, b, c = triangulation.Triangle(i).Get()
            faces.append((c-1+offset, b-1+offset, a-1+offset) if reverse else (a-1+offset, b-1+offset, c-1+offset))
        explorer = TopExp_Explorer(face, TopAbs_EDGE)
        while explorer.More():
            edge = TopoDS.Edge(explorer.Current())
            explorer.Next()
            polygon = BRep_Tool.PolygonOnTriangulation_s(edge, triangulation, location)
            if polygon is None:
                continue
            index, count = edges.of(edge), polygon.NbNodes()
            ends = [corners.of(v) for v in (TopExp.FirstVertex_s(edge), TopExp.LastVertex_s(edge))]
            for k in range(1, count+1):
                key = ("corner", ends[0]) if k == 1 else ("corner", ends[1]) if k == count else (index, k)
                node = polygon.Node(k)-1+offset
                links.append((shared.setdefault(key, node), node))
        offset += triangulation.NbNodes()
    points, faces = np.asarray(points, dtype=float).reshape(-1, 3), np.asarray(faces, dtype=np.int64).reshape(-1, 3)
    if len(links):
        a, b = np.asarray(links).T
        joined = connected_components(coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(offset, offset)), directed=False)[1]
        first = np.unique(joined, return_index=True)[1]
        whole = joined[faces]
        whole = whole[(whole[:, 0] != whole[:, 1]) & (whole[:, 1] != whole[:, 2]) & (whole[:, 2] != whole[:, 0])]
        mesh = trimesh.Trimesh(vertices=points[first], faces=whole, process=False)
        mesh.remove_unreferenced_vertices()
        if mesh.is_volume:
            from .mesh import separate_corners
            return separate_corners(mesh)
    # Faces that share no edges (a poorly sewn file): join them by position instead.
    mesh = trimesh.Trimesh(vertices=points, faces=faces, process=True)
    mesh.update_faces(mesh.nondegenerate_faces())
    mesh.remove_unreferenced_vertices()
    return mesh


def bounds(shape):
    """Lower and upper corners of a shape's bounding box, as numpy arrays."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    if box.IsVoid():
        raise CADError("The solid is empty")
    lo, hi = box.CornerMin(), box.CornerMax()
    return np.array([lo.X(), lo.Y(), lo.Z()]), np.array([hi.X(), hi.Y(), hi.Z()])


def extent(shape):
    """Largest side of a shape's bounding box."""
    lo, hi = bounds(shape)
    return float((hi - lo).max())


def step_bytes(shape, scale, name):
    """STEP (AP214) bytes of a shape, with its coordinates multiplied by ``scale`` (to millimetres)."""
    _require()
    from OCP.gp import gp_Trsf, gp_Pnt
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
    from OCP.IFSelect import IFSelect_RetDone
    if scale != 1:
        trsf = gp_Trsf()
        trsf.SetScale(gp_Pnt(0, 0, 0), float(scale))
        shape = BRepBuilderAPI_Transform(shape, trsf, True).Shape()
    writer = STEPControl_Writer()
    with _quiet():
        transferred = writer.Transfer(shape, STEPControl_AsIs)
    if transferred != IFSelect_RetDone:
        raise CADError("OpenCascade could not transfer the solid to STEP")
    handle, path = tempfile.mkstemp(suffix=".step", prefix="cdcad-")
    os.close(handle)
    try:
        with _quiet():
            written = writer.Write(path)
        if written != IFSelect_RetDone:
            raise CADError("OpenCascade could not write the STEP file")
        with open(path, "rb") as f:
            data = f.read()
    finally:
        os.remove(path)
    return data


def read_step_parts(file):
    """The solids of a STEP file as (name, shape) pairs, placed as in the assembly, in millimetres."""
    if not available():
        raise CADError("Reading STEP files needs the OpenCascade B-rep kernel, which is not installed",
                       hint="pip install cdcad[brep]")
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.TDF import TDF_ChildIterator, TDF_Label
    from OCP.TDataStd import TDataStd_Name
    from OCP.TDocStd import TDocStd_Document
    from OCP.TopLoc import TopLoc_Location
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool
    document = TDocStd_Document(TCollection_ExtendedString("cdcad"))
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    with _quiet():
        done = reader.ReadFile(str(file)) == IFSelect_RetDone and reader.Transfer(document)
    if not done:
        raise CADError(f"{file} has no solid that OpenCascade can read")

    def label_name(label):
        name = TDataStd_Name()
        if label.FindAttribute(TDataStd_Name.GetID_s(), name):
            return name.Get().ToExtString()
        return None

    def children(label):
        result, iterator = [], TDF_ChildIterator(label)
        while iterator.More():
            result.append(iterator.Value())
            iterator.Next()
        return result

    parts = []

    def walk(label, location, name):
        target = TDF_Label()
        if XCAFDoc_ShapeTool.IsReference_s(label) and XCAFDoc_ShapeTool.GetReferredShape_s(label, target):
            walk(target, location.Multiplied(XCAFDoc_ShapeTool.GetLocation_s(label)), label_name(target) or label_name(label) or name)
        elif XCAFDoc_ShapeTool.IsAssembly_s(label):
            for child in children(label):
                if XCAFDoc_ShapeTool.IsComponent_s(child):
                    walk(child, location, label_name(label) or name)
        else:
            shape = XCAFDoc_ShapeTool.GetShape_s(label)
            if shape is None or shape.IsNull() or not _faces(shape):
                return
            shape = shape.Moved(location)
            for solid in _bodies(shape):
                parts.append((label_name(label) or name, solid))

    for label in children(XCAFDoc_DocumentTool.ShapesLabel_s(document.Main())):
        if XCAFDoc_ShapeTool.IsShape_s(label) and XCAFDoc_ShapeTool.IsFree_s(label):
            walk(label, TopLoc_Location(), None)
    if not parts:
        raise CADError(f"{file} has no solid that OpenCascade can read")
    return parts


def read_step(file, scale=1.0, part=None):
    """The shape in a STEP file, or one of its parts, in millimetres times ``scale``."""
    from .mesh import Model
    model = Model(read_step_parts(file))
    if part is not None:
        shape = model.part(part)
    elif len(model.parts) == 1:
        shape = model.parts[0][1]
    else:
        from OCP.BRep import BRep_Builder
        from OCP.TopoDS import TopoDS_Compound
        shape, builder = TopoDS_Compound(), BRep_Builder()
        builder.MakeCompound(shape)
        for _, solid in model.parts:
            builder.Add(shape, solid)
    if scale != 1:
        from OCP.gp import gp_Trsf, gp_Pnt
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
        trsf = gp_Trsf()
        trsf.SetScale(gp_Pnt(0, 0, 0), float(scale))
        shape = BRepBuilderAPI_Transform(shape, trsf, True).Shape()
    return shape


def volume(shape):
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp
    props = GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, props)
    return props.Mass()
