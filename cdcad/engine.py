"""Evaluate a recipe dependency graph and cache geometry by content."""
import functools
import hashlib
import io
import json
import math
from pathlib import Path
import platform
import time

import numpy as np
import trimesh
from shapely import affinity
from shapely.geometry import Polygon, LineString, Point, box
from shapely.ops import unary_union

from ._common import CADError, UNITS, atomic_bytes, dependency_versions, document_path
from ._profiles import (
    arch_opening, arch_profile, corner_radius, frame_profile, panel_cutouts, polygonal,
    read_dxf, read_svg, slot_profile, svg_path_geometry,
)
from . import brep, features, generate
from .graph import validate_graph
from .mesh import (
    STEP_INPUTS,     boolean, bounds_anchor, clean_mesh, cut_mesh, heightfield, load_mesh,
    loft, planar_solid, transform_mesh, valid_mesh,
)


@functools.lru_cache(maxsize=1)
def geometry_cache_salt():
    """Everything besides the recipe that can change geometry: the package's own code and
    bundled data, dependency versions and the platform."""
    package = Path(__file__).parent
    digest = hashlib.sha256()
    for file in sorted(package.rglob("*")):
        if file.is_file() and file.suffix in (".py", ".ttf", ".otf") and "__pycache__" not in file.parts:
            digest.update(file.relative_to(package).as_posix().encode() + b"\0" + file.read_bytes())
    return {"code": digest.hexdigest(), "versions": dependency_versions(),
            "platform": [platform.system(), platform.machine()]}


# Properties that set how many flat sides a curved solid has. Given explicitly, the solid has that
# many sides whichever kernel is installed. (Cylinders and cones do too, as exact flat faces.)
FACET_COUNTS = {"torus": ("segments", "minor_segments"), "sphere": ("subdivisions",), "revolve": ("segments",)}


class Engine:
    def __init__(self, recipe, base=None, cache_dir=None):
        self.recipe, self.base = recipe, Path(base) if base is not None else Path.cwd()
        self.memo, self.content_memo, self.trace = {}, {}, []
        self.unit = recipe.get("units", "mm")
        self.cache_dir = Path(cache_dir).resolve() if cache_dir else None
        self.keys, self.file_hashes = {}, {}
        self.shapes, self.brep_flags, self.notes = {}, {}, []
        self.tessellation = recipe.get("tessellation", {})
        validate_graph(recipe)

    @property
    def cache_salt(self):
        return geometry_cache_salt()

    @property
    def kernel(self):
        return brep.available()

    def source(self, value):
        return (self.base / document_path(value)).resolve()

    def get(self, kind, name):
        key = (kind, name)
        if key in self.memo:
            return self.memo[key]
        start = time.perf_counter()
        node = self.recipe[kind][name]
        hit = False
        try:
            cache_file = None
            content_key = None
            value = None
            if self.cache_dir:
                content_key = self.node_key(kind, name)
                cache_file = self.cache_dir/(content_key + (".wkb" if kind == "profiles" else ".npz"))
                if content_key in self.content_memo:
                    value = self.content_memo[content_key]
                    hit = True
                elif cache_file.exists():
                    try:
                        if kind == "profiles":
                            from shapely import from_wkb
                            value = polygonal(from_wkb(cache_file.read_bytes()))
                        else:
                            with np.load(cache_file, allow_pickle=False) as archive:
                                value = valid_mesh(trimesh.Trimesh(vertices=archive["vertices"], faces=archive["faces"], process=False), solid=False)
                                self.add_notes(json.loads(str(archive["notes"])) if "notes" in archive else [])
                        hit = True
                    except Exception:
                        value = None  # Damaged cache entries are recomputed, never unpickled.
            if value is None:
                remarks = len(self.notes)
                if kind == "solids" and self.brep_ok(kind, name):
                    shape = self.shape(kind, name)
                    # On a fillet, segments sets the facet angle, as in the mesh path (full turn / segments).
                    angle = 2*math.pi/node["segments"] if node.get("segments") else 0.1
                    if "angle" in self.tessellation:
                        angle = math.radians(self.tessellation["angle"])
                    value = brep.tessellate(shape, brep.extent(shape), angle,
                                            self.tessellation.get("deflection"))
                else:
                    value = self.profile(node) if kind == "profiles" else self.solid(node)
                if cache_file:
                    if kind == "profiles":
                        data = value.wkb
                    else:
                        buffer = io.BytesIO()
                        np.savez_compressed(buffer, vertices=value.vertices, faces=value.faces,
                                            notes=json.dumps(self.notes[remarks:]))
                        data = buffer.getvalue()
                    atomic_bytes(cache_file, data)
        except Exception as exc:
            raise CADError(f"{kind}/{name} ({node['op']}): {exc}", hint=getattr(exc, "hint", None) or self._too_small_hint()) from exc
        self.memo[key] = value
        if content_key:
            self.content_memo[content_key] = value
        self.trace.append({"kind": kind, "name": name, "op": node["op"],
                           "cache_hit": hit, "seconds": round(time.perf_counter()-start, 6)})
        return value

    def _too_small_hint(self):
        if self.unit == "km":
            return "in km a millimetre is 0.000001, too small to compute with; use units mm or m and write \"=2km\" for the long sizes"
        return None

    def add_notes(self, notes):
        self.notes += [note for note in notes if note not in self.notes]

    def brep_ok(self, kind, name):
        """True when this solid can be built exactly with OpenCascade: its operation and every
        input are B-rep operations. Other solids stay on the triangle-mesh path."""
        if kind != "solids":
            return False
        key = name
        if key in self.brep_flags:
            return self.brep_flags[key]
        self.brep_flags[key] = False  # guards against cycles while checking inputs
        node = self.recipe["solids"][name]
        op = node["op"]
        if not brep.available() or op not in brep.BREP_OPS:
            ok = False
        elif any(key in node for key in FACET_COUNTS.get(op, ())):
            ok = False  # an explicit number of facets asks for flat sides, which only the mesh has
        elif op in brep.BREP_PRIMITIVES:
            ok = True
        elif op == "import":  # a STEP file holds exact faces; a mesh file does not
            ok = Path(node["path"]).suffix.lower() in STEP_INPUTS and not node.get("repair", False)
        elif op == "extrude":
            ok = not node.get("twist") and node.get("scale", 1) == 1 \
                and not node.get("top") and not node.get("bottom")
        elif op == "revolve":
            ok = self.exact_outline(node["profile"], x_only=True)
        elif op == "loft":
            ok = self.exact_sections(node["sections"]) and not node.get("samples") and not node.get("steps")
        elif op in ("union", "difference", "intersection"):
            ok = all(self.brep_ok("solids", ref) for ref in node["inputs"])
        elif op in ("transform", "mirror", "fillet", "chamfer"):
            ok = "matrix" not in node and self.brep_ok("solids", node["input"])
        elif op == "cut":
            # A cut always closes its cap on the B-rep path; an open cut stays on meshes.
            ok = node.get("cap", True) and self.brep_ok("solids", node["input"])
        else:
            ok = False
        self.brep_flags[key] = ok
        return ok

    def exact_outline(self, profile, x_only=False):
        """True when a profile is one polygon without holes (and, for a revolve, X >= 0)."""
        from shapely.geometry import Polygon
        geom = self.get("profiles", profile)
        if not isinstance(geom, Polygon) or len(geom.interiors):
            return False
        return not x_only or geom.bounds[0] >= 0

    def exact_sections(self, sections):
        """True when every loft section is an exact outline at increasing heights."""
        zs = [section["z"] for section in sections]
        if any(b <= a for a, b in zip(zs, zs[1:])):
            return False
        return all(self.exact_outline(section["profile"]) for section in sections)

    def shape(self, kind, name):
        """The OpenCascade shape of a B-rep solid (see brep_ok), built from its inputs."""
        if (kind, name) in self.shapes:
            return self.shapes[(kind, name)]
        node = dict(self.recipe[kind][name])
        if node["op"] in ("extrude", "revolve"):
            node["_profile"] = self.get("profiles", node["profile"])
            children = []
        elif node["op"] == "loft":
            node["_sections"] = [(self.get("profiles", section["profile"]), section["z"])
                                 for section in node["sections"]]
            children = []
        elif node["op"] in ("union", "difference", "intersection"):
            children = [self.shape(kind, ref) for ref in node["inputs"]]
        elif node["op"] == "import":
            node["_file"], node["_scale"] = self.source(node["path"]), self.import_scale(node)
            children = []
        elif node["op"] in brep.BREP_PRIMITIVES:
            children = []
        else:
            children = [self.shape(kind, node["input"])]
        result = brep.build(node, children, self.notes)
        self.shapes[(kind, name)] = result
        return result

    def import_scale(self, node):
        """From the file's coordinates to recipe units. STEP files are read in millimetres."""
        own = "mm" if Path(node["path"]).suffix.lower() in STEP_INPUTS else self.unit
        return UNITS[node.get("units", own)]/UNITS[self.unit]

    def node_key(self, kind, name):
        key = (kind, name)
        if key in self.keys:
            return self.keys[key]
        node = self.recipe[kind][name]
        normalized = dict(node)
        normalized.pop("note", None)  # notes describe a node; they never change its geometry
        for field in ("input", "target"):
            if field in node:
                normalized[field] = self.node_key(kind, node[field])
        if "inputs" in node:
            normalized["inputs"] = [self.node_key(kind, ref) for ref in node["inputs"]]
        if "profile" in node:
            normalized["profile"] = self.node_key("profiles", node["profile"])
        if "sections" in node:
            normalized["sections"] = [{**s, "profile": self.node_key("profiles", s["profile"])} for s in node["sections"]]
        if node["op"] == "modify":
            normalized["edits"] = [{**e, "profile": self.node_key("profiles", e["profile"])} if "profile" in e else e for e in node["edits"]]
        content = {"kind": kind, "node": normalized, "units": self.unit, "runtime": self.cache_salt,
                   "tessellation": self.tessellation, "kernel": self.kernel}
        if "path" in node:
            path = self.source(node["path"])
            if not path.is_file():
                raise CADError(f"{kind}/{name}: source file not found: {node['path']} (looked for {path})")
            if path not in self.file_hashes:
                with path.open("rb") as f:
                    self.file_hashes[path] = hashlib.file_digest(f, "sha256").hexdigest()
            content["source_hash"] = self.file_hashes[path]
            content["source_suffix"] = path.suffix.lower()
            normalized["path"] = "<source-bytes>"
        result = hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
        self.keys[key] = result
        return result

    @staticmethod
    def refs(n):
        """The node's input or inputs (for operations that take either)."""
        if ("input" in n) == ("inputs" in n):
            raise CADError(f"{n['op']} needs exactly one of input or inputs")
        return [n["input"]] if "input" in n else n["inputs"]

    def profile(self, n):
        op = n["op"]
        get = lambda name: self.get("profiles", name)
        if op == "arch_opening":
            geom = arch_opening(n)
        elif op == "arch":
            geom = arch_profile(n)
        elif op == "frame":
            geom = frame_profile(n["size"], n["border"])
        elif op == "slot":
            geom = slot_profile(n["size"], n.get("center", [0, 0]))
        elif op == "grid":
            if math.prod(n["counts"]) > 10000:
                raise CADError("Profile grid exceeds 10000 instances")
            source = get(n["input"])
            geom = unary_union([affinity.translate(source, i*n["step"][0], j*n["step"][1])
                                for i in range(n["counts"][0]) for j in range(n["counts"][1])])
        elif op == "rectangle":
            w, h = n["size"]
            cx, cy = n.get("center", [0, 0])
            r = corner_radius(n.get("radius", 0), w, h)
            if r:
                geom = box(cx-w/2+r, cy-h/2+r, cx+w/2-r, cy+h/2-r).buffer(r, quad_segs=16)
                # A zero-width inset box degenerates; use a line or point instead.
                if w == 2*r and h == 2*r:
                    geom = Point(cx, cy).buffer(r, quad_segs=16)
                elif w == 2*r or h == 2*r:
                    geom = LineString([(cx-w/2+r, cy-h/2+r), (cx+w/2-r, cy+h/2-r)]).buffer(r)
            else:
                geom = box(cx-w/2, cy-h/2, cx+w/2, cy+h/2)
        elif op in ("circle", "ellipse"):
            seg = n.get("segments", 96)
            angles = np.arange(seg) * (2*np.pi/seg)
            radii = [n["radius"]]*2 if op == "circle" else n["radii"]
            xy = np.column_stack([np.cos(angles), np.sin(angles)])*radii + n.get("center", [0, 0])
            geom = Polygon(xy)
        elif op == "polygon":
            geom = Polygon(n["points"], n.get("holes", []))
        elif op == "stroke":
            pts = list(n["points"])
            if n.get("closed"):
                pts.append(pts[0])
            geom = LineString(pts).buffer(n["width"]/2, cap_style=n.get("cap", "round"),
                                          join_style=n.get("join", "round"), quad_segs=16)
        elif op == "path":
            from svgelements import Path as SVGPath
            geom = svg_path_geometry(SVGPath(n["d"]), n.get("step", .5), n.get("width"), n.get("fill_rule", "evenodd"))
        elif op == "svg":
            geom = read_svg(self.source(n["path"]), n)
            factor = 25.4/96/UNITS[self.unit]
            geom = affinity.scale(geom, xfact=factor, yfact=factor, origin=(0, 0))
        elif op == "dxf":
            # The drawing's numbers are in its own unit; the tolerance, like all others, in the recipe's.
            factor = UNITS[n.get("units", self.unit)]/UNITS[self.unit]
            geom = read_dxf(self.source(n["path"]), {**n, "tolerance": n.get("tolerance", .05)/factor})
            if factor != 1:
                geom = affinity.scale(geom, xfact=factor, yfact=factor, origin=(0, 0))
        elif op in ("union", "difference", "intersection"):
            shapes = [get(ref) for ref in n["inputs"]]
            geom = unary_union(shapes) if op == "union" else shapes[0]
            if op != "union":
                for shape in shapes[1:]:
                    geom = getattr(geom, op)(shape)
        elif op == "offset":
            geom = get(n["input"]).buffer(n["distance"], join_style=n.get("join", "round"), quad_segs=16)
        elif op == "function":
            geom = generate.function_profile(n)
        elif op == "trace":
            from .trace import trace
            geom, _ = trace(self.source(n["path"]), n)
        elif op == "curve":
            geom = generate.curve_profile(n)
        elif op == "regular_polygon":
            geom = generate.regular_polygon(n)
        elif op == "spline":
            geom = generate.spline_profile(n)
        elif op == "fillet":
            geom = generate.round_corners(get(n["input"]), n)
        elif op == "chamfer":
            geom = generate.chamfer_corners(get(n["input"]), n)
        elif op == "text":
            geom = generate.text_profile(n, self.source(n["path"]) if "path" in n else None)
        elif op == "array":
            geom = generate.profile_array(get(n["input"]), n)
        elif op == "hull":
            geom = unary_union([get(ref) for ref in self.refs(n)]).convex_hull
        elif op == "transform":
            geom = get(n["input"])
            sx, sy = n.get("scale", [1, 1])
            if sx == 0 or sy == 0:
                raise CADError("Profile scale must be nonzero")
            geom = affinity.scale(geom, xfact=sx, yfact=sy, origin=(0, 0))
            geom = affinity.rotate(geom, n.get("rotate", 0), origin=(0, 0))
            tx, ty = n.get("translate", [0, 0])
            geom = affinity.translate(geom, tx, ty)
        else:
            raise CADError(f"Unknown profile operation: {op}")
        return polygonal(geom)

    def solid(self, n):
        op = n["op"]
        get = lambda name: self.get("solids", name)
        if op == "arch":
            mesh = planar_solid(arch_profile(n), n["depth"], "xz", n.get("origin", [0, 0, 0]))
        elif op == "wall":
            w, h = n["length"], n["height"]
            geom = panel_cutouts(box(-w/2, 0, w/2, h), n.get("cutouts", []))
            mesh = planar_solid(geom, n["thickness"], "xz", n.get("origin", [0, 0, 0]))
        elif op == "panel":
            geom = self.profile({"op": "rectangle", "size": n["size"], "radius": n.get("radius", 0)})
            mesh = planar_solid(panel_cutouts(geom, n.get("cutouts", [])), n["thickness"],
                                n.get("plane", "xy"), n.get("center", [0, 0, 0]))
        elif op == "frame":
            mesh = planar_solid(frame_profile(n["size"], n["border"]), n["depth"],
                                n.get("plane", "xz"), n.get("center", [0, 0, 0]))
        elif op == "beam":
            start, end = np.asarray(n["start"], dtype=float), np.asarray(n["end"], dtype=float)
            direction = end-start
            length = np.linalg.norm(direction)
            if length <= 1e-12:
                raise CADError("Beam start and end must differ")
            mesh = trimesh.creation.box([*n["size"], length])
            rotation = trimesh.geometry.align_vectors([0, 0, 1], direction/length)
            roll = trimesh.transformations.rotation_matrix(math.radians(n.get("roll", 0)), [0, 0, 1])
            mesh.apply_transform(rotation @ roll)
            mesh.apply_translation((start+end)/2)
        elif op == "align":
            mesh = get(n["input"]).copy()
            target = get(n["target"])
            shift = bounds_anchor(target, n.get("target_anchor", "top"))-bounds_anchor(mesh, n.get("anchor", "bottom"))
            mesh.apply_translation(shift + np.asarray(n.get("offset", [0, 0, 0])))
        elif op == "drill":
            tool = trimesh.creation.cylinder(n["radius"], n["depth"], sections=n.get("segments", 64))
            axis = {"x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}[n.get("axis", "z")]
            tool.apply_transform(trimesh.geometry.align_vectors([0, 0, 1], axis))
            cutters = []
            for position in n["positions"]:
                cut = tool.copy()
                cut.apply_translation(position)
                cutters.append(cut)
            mesh = boolean("difference", [get(n["input"]), *cutters])
        elif op == "repeat":
            if math.prod(n["counts"]) > 10000:
                raise CADError("Repeat exceeds 10000 instances")
            source = get(n["input"])
            meshes = []
            for index in np.ndindex(*n["counts"]):
                part = source.copy()
                part.apply_translation(np.asarray(index)*n["step"])
                meshes.append(part)
            mesh = boolean("union", meshes) if n.get("fuse", True) else trimesh.util.concatenate(meshes)
        elif op == "extrude":
            mesh = generate.extrude(self.get("profiles", n["profile"]), n)
        elif op == "sweep":
            mesh = generate.sweep(self.get("profiles", n["profile"]), n)
        elif op == "implicit":
            mesh = generate.implicit(n)
        elif op == "graph":
            mesh = generate.graph(n)
        elif op == "polyhedron":
            mesh = generate.polyhedron(n)
        elif op == "cone":
            mesh = generate.cone(n)
        elif op == "torus":
            mesh = generate.torus(n)
        elif op in ("fillet", "chamfer"):
            mesh = generate.morph(get(n["input"]), n, op)
        elif op == "modify":
            remarks = []
            mesh = features.modify(get(n["input"]), n["edits"], remarks,
                                   {e["profile"]: self.get("profiles", e["profile"]) for e in n["edits"] if "profile" in e}, self.unit)
            self.add_notes(remarks)
        elif op == "hollow":
            from .inner import hollow
            remarks = []
            mesh = hollow(get(n["input"]), n["wall"], n.get("open", ()), n.get("fill"), n.get("resolution"), n.get("result") == "core", remarks, self.unit)
            self.add_notes(remarks)
        elif op == "stretch":
            mesh = features.stretch(get(n["input"]), n["axis"], n["at"], n["by"])
        elif op == "smooth":
            mesh = generate.smooth(get(n["input"]), n)
        elif op == "mirror":
            source = get(n["input"])
            mesh = source.copy()
            mesh.apply_transform(generate.mirror_matrix(n.get("normal", [1, 0, 0]), n.get("origin", [0, 0, 0])))
            if n.get("keep", False):
                mesh = boolean("union", [source, mesh])
        elif op == "loft":
            mesh = loft([self.get("profiles", s["profile"]) for s in n["sections"]],
                        [s["z"] for s in n["sections"]], n.get("samples", 96), n.get("smooth", False), n.get("steps", 8))
        elif op == "revolve":
            mesh = generate.revolve(self.get("profiles", n["profile"]), n)
        elif op == "box":
            mesh = trimesh.creation.box(n["size"])
        elif op == "cylinder":
            mesh = trimesh.creation.cylinder(n["radius"], n["height"], sections=n.get("segments", 96))
        elif op == "sphere":
            mesh = trimesh.creation.icosphere(subdivisions=n.get("subdivisions", 3), radius=n["radius"])
        elif op == "import":
            mesh = load_mesh(self.source(n["path"]), n.get("part"))
            self.add_notes(mesh.notes)
            mesh.apply_scale(self.import_scale(n))
            if n.get("repair", False):
                mesh = clean_mesh(mesh)
        elif op == "heightfield":
            mesh = heightfield(self.source(n["path"]), n)
        elif op in ("union", "difference", "intersection", "combine"):
            meshes = [get(name) for name in n["inputs"]]
            mesh = trimesh.util.concatenate(meshes) if op == "combine" else boolean(op, meshes)
        elif op == "transform":
            mesh = transform_mesh(get(n["input"]), n)
        elif op == "array":
            source = get(n["input"])
            meshes = []
            step = np.asarray(n.get("step", [0, 0, 0]), dtype=float)
            rotate = np.radians(n.get("rotate", [0, 0, 0]))
            for i in range(n["count"]):
                m = source.copy()
                if rotate.any():
                    m.apply_transform(trimesh.transformations.euler_matrix(*(rotate*i), axes="sxyz"))
                m.apply_translation(step*i)
                meshes.append(m)
            mesh = boolean("union", meshes) if n.get("fuse", True) else trimesh.util.concatenate(meshes)
        elif op == "repair":
            mesh = clean_mesh(get(n["input"]), n.get("fill_holes", True))
        elif op == "hull":
            meshes = [get(ref) for ref in self.refs(n)]
            mesh = (meshes[0] if len(meshes) == 1 else trimesh.util.concatenate(meshes)).convex_hull
        elif op == "simplify":
            source = get(n["input"])
            mesh = source.copy() if n["faces"] >= len(source.faces) else source.simplify_quadric_decimation(face_count=n["faces"])
        elif op == "cut":
            mesh = cut_mesh(get(n["input"]), n["origin"], n["normal"], n.get("cap", True))
        else:
            raise CADError(f"Unknown solid operation: {op}")
        return valid_mesh(mesh, solid=False)
