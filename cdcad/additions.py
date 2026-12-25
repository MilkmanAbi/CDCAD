"""New features on an existing solid: holes, pockets, slots, bosses and drawings, placed on a face.

A place on a face is ``[from left, from bottom]`` of the side as you look at it, the same numbers
``cdcad views`` prints, or a model point. The solid itself answers what a tool would run into: the
part of it inside the tool's outline is cut out and looked at, so "through" ends where the wall
really ends, and a tool that would leave its face or miss the material is refused.
"""
import math

import numpy as np

from ._common import CADError
from .features import Face, _basis, _numbers
from .inner import pieces

SEGMENTS = 96
# What each kind takes besides the placement: (required, optional).
KINDS = {
    "hole": (("diameter",), ("depth", "through", "counterbore", "countersink", "angle", "direction")),
    "hex": (("diameter",), ("depth", "through")),
    "slot": (("size",), ("depth", "through")),
    "pocket": (("size",), ("depth", "through", "radius")),
    "boss": (("height",), ("diameter", "size", "radius", "hole", "hole_depth")),
    "shape": (("profile",), ("depth", "through", "height")),
    "channel": (("diameter", "path"), ("bend",)),
}
PLACING = ("add", "like", "on", "at", "circle", "count", "start", "grid", "step", "rotate", "overhang", "note")


def _ring(diameter, segments=SEGMENTS, start=0.0):
    angles = start + np.arange(segments)*math.tau/segments
    return diameter/2*np.column_stack([np.cos(angles), np.sin(angles)])


class Frame:
    """2D coordinates on a plane: ``right`` and ``up`` as seen looking at it from outside."""

    def __init__(self, normal, offset, vertices=None):
        self.normal, self.offset = normal, offset
        side = int(np.argmax(np.abs(normal)))
        self.flat = abs(normal[side]) > 0.9999
        if self.flat:
            from .features import SIDES
            from .render import _basis as view
            name = next(n for n, (axis, sign) in SIDES.items() if axis == side and sign*normal[side] > 0)
            _, self.right, self.up = view(name)
            corner = np.array([(vertices @ self.right).min(), (vertices @ self.up).min()])
        else:
            self.right, self.up = _basis(normal)
            corner = np.zeros(2)
        self.corner = corner

    def model(self, points, height=0.0):
        """Model points of (n, 2) frame points, ``height`` above the plane."""
        points = np.atleast_2d(points) + self.corner
        return points[:, :1]*self.right + points[:, 1:]*self.up + (self.offset + height)*self.normal

    def local(self, points):
        points = np.atleast_2d(points)
        return np.column_stack([points @ self.right, points @ self.up]) - self.corner


class Adder:
    def __init__(self, editor, pushed, profiles):
        self.editor, self.found, self.fine = editor, editor.found, editor.fine
        self.pushed, self.profiles, self.unit = pushed, profiles or {}, editor.unit
        self.vertices = self.found.mesh.vertices.view(np.ndarray)
        self.reach = 2.5*self.found.scale

    # ---- what was asked for

    def add(self, edit, notes):
        edit = self.complete(edit)
        kind = edit["add"]
        if kind == "channel":
            from .inner import channel
            if set(edit) & {"on", "at", "circle", "count", "grid", "step", "start", "rotate"}:
                raise CADError("A channel is placed by its path alone", hint="path=X,Y,Z;X,Y,Z;... in model coordinates")
            self.subtract(edit, [channel(self.editor.body, edit, self.fine, notes, self.unit)], notes)
            return
        if edit.get("direction") is not None:
            for point in self.model_points(edit):
                self.drill(edit, point, notes)
            return
        if "on" not in edit:
            raise CADError(f"Adding a {kind} needs the face it goes on",
                           hint="on=top, or another face name from cdcad features; a slanted hole takes direction=X,Y,Z instead")
        face = self.found.named(edit["on"])
        if not isinstance(face, Face):
            raise CADError(f"{face.name} is a {face.kind}, not a flat face", hint="cdcad features lists the faces")
        frame = Frame(face.normal, face.offset + self.pushed.get(face.name, 0.0), self.vertices)
        spots = self.spots(edit, face, frame)
        outline, widest = self.outline(edit)
        region = self.region(frame)
        self.require_on_face(edit, face, frame, region, widest, spots)
        for spot in spots:
            if "height" in edit:
                self.raise_up(edit, frame, outline, spot, notes)
            else:
                self.cut(edit, frame, outline, spot, notes)

    def complete(self, edit):
        """The edit with what ``like`` stands for filled in, and nothing in it that has no meaning."""
        if "like" in edit:
            model = self.found.named(edit["like"])
            if model.kind not in ("hole", "hex", "boss"):
                raise CADError(f"like takes a round or hexagonal hole or a round boss; {model.name} is a {model.kind}")
            if edit.get("add", model.kind) != model.kind:
                raise CADError(f"{model.name} is a {model.kind}, not a {edit['add']}", hint="leave add out when like is given")
            same = {"add": model.kind, "diameter": round(model.diameter, 4)}
            if model.kind == "boss":
                same["height"] = round(model.depth, 4)
            elif model.lo.open and model.hi.open:
                if "depth" not in edit:
                    same["through"] = "wall"
            elif "through" not in edit:
                same["depth"] = round(model.depth, 4)
            edit = {**same, **{k: v for k, v in edit.items() if k != "like"}}
        kind = edit["add"]
        required, optional = KINDS[kind]
        extra = sorted(set(edit) - set(required) - set(optional) - set(PLACING))
        takes = ", ".join([*required, *optional])
        if extra:
            raise CADError(f"A new {kind} does not take {', '.join(extra)}", hint=f"a new {kind} takes {takes}, and on, at, rotate, "
                           "circle with count, or grid with step")
        missing = [key for key in required if key not in edit]
        if missing:
            raise CADError(f"A new {kind} needs {', '.join(missing)}", hint=f"a new {kind} takes {takes}")
        if kind == "boss" and ("diameter" in edit) == ("size" in edit):
            raise CADError("A new boss needs either diameter or size")
        if kind not in ("boss", "channel"):
            ends = [key for key in ("depth", "through", "height") if edit.get(key)]
            if len(ends) != 1:
                raise CADError(f"A new {kind} needs exactly one of depth{', height' if kind == 'shape' else ''} or through",
                               hint="through stops after the first wall; through=all goes on through the whole part")
        for widening in ("counterbore", "countersink"):
            size = edit.get(widening)
            size = size[0] if isinstance(size, list) else size
            if size is not None and size <= edit["diameter"]:
                raise CADError(f"The {widening} must be wider than the hole ({edit['diameter']:g})")
        if "counterbore" in edit and "countersink" in edit:
            raise CADError("Give a counterbore or a countersink, not both")
        if "hole_depth" in edit and "hole" not in edit:
            raise CADError("hole_depth needs hole, the diameter of the hole in the boss")
        return edit

    def points_given(self, edit):
        at = edit.get("at")
        if at is None:
            raise CADError(f"Where should the new {edit['add']} go?", hint="at=LEFT,BOTTOM as cdcad views gives them, at=X,Y,Z, or at=center")
        if at == "center":
            return "center"
        return [np.asarray(p, dtype=float) for p in (at if isinstance(at[0], (list, tuple)) else [at])]

    def model_points(self, edit):
        points = self.points_given(edit)
        if points == "center" or any(len(p) != 3 for p in points) or {"circle", "count", "grid", "step", "rotate"} & set(edit):
            raise CADError("A hole with a direction needs at=X,Y,Z, a model point on its axis", hint="give several points for several holes")
        return points

    def spots(self, edit, face, frame):
        """Where the copies go, in frame coordinates."""
        points = self.points_given(edit)
        if points == "center":
            box = frame.local(self.vertices[np.unique(self.found.mesh.faces[face.faces])])
            points = [(box.min(axis=0) + box.max(axis=0))/2]
        elif any(len(p) == 2 for p in points) and not frame.flat:
            raise CADError(f"{face.name} is slanted, so it has no left and bottom", hint="give at=X,Y,Z, a model point")
        points = [p if len(p) == 2 else frame.local(p)[0] for p in points]
        turn = math.radians(edit.get("rotate", 0))
        if "circle" in edit or "count" in edit:
            if "circle" not in edit or "count" not in edit or "grid" in edit:
                raise CADError("A ring needs circle (its diameter) and count, and no grid", hint="for example circle=40 count=6 start=30")
            offsets = _ring(edit["circle"], edit["count"], math.radians(edit.get("start", 0)))
        elif "grid" in edit or "step" in edit:
            if "grid" not in edit or "step" not in edit:
                raise CADError("A grid needs grid (columns, rows) and step (across, up)", hint="for example grid=3,2 step=20,15")
            across, rows = edit["grid"]
            i, j = np.meshgrid(np.arange(across) - (across - 1)/2, np.arange(rows) - (rows - 1)/2)
            offsets = np.column_stack([i.ravel()*edit["step"][0], j.ravel()*edit["step"][1]])
            offsets = offsets @ np.array([[math.cos(turn), math.sin(turn)], [-math.sin(turn), math.cos(turn)]])
        elif "start" in edit:
            raise CADError("start belongs to a ring: circle=40 count=6 start=30")
        else:
            offsets = np.zeros((1, 2))
        return [p + o for p in points for o in offsets]

    def outline(self, edit):
        """The tool's outline around (0, 0), and the widest outline it has at the face."""
        from shapely import affinity
        from shapely.geometry import Polygon, box
        kind = edit["add"]
        if kind == "shape":
            shape = self.profiles.get(edit["profile"])
            if shape is None:
                raise CADError(f"Unknown profile {edit['profile']!r}")
            x0, y0, x1, y1 = shape.bounds
            shape = affinity.translate(shape, -(x0 + x1)/2, -(y0 + y1)/2)
        elif kind == "hex":
            shape = Polygon(_ring(edit["diameter"]/math.cos(math.pi/6), 6))
        elif "size" in edit:
            w, h = edit["size"]
            radius = min(w, h)/2 if kind == "slot" else edit.get("radius", 0)
            if radius > min(w, h)/2 + 1e-9:
                raise CADError(f"A corner radius of {radius:g} does not fit a size of {w:g} x {h:g}")
            inset = min(radius, min(w, h)/2*(1 - 1e-9))
            shape = box(-w/2 + inset, -h/2 + inset, w/2 - inset, h/2 - inset)
            shape = shape.buffer(inset, quad_segs=SEGMENTS//4) if inset else shape
        else:
            shape = Polygon(_ring(edit["diameter"]))
        shape = affinity.rotate(shape, edit.get("rotate", 0), origin=(0, 0))
        wide = edit.get("counterbore", [None])[0] or edit.get("countersink")
        return shape, Polygon(_ring(wide)) if wide else shape

    # ---- the face

    def region(self, frame):
        """All of the solid's surface that lies in the frame's plane, in frame coordinates."""
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
        from .mesh import from_manifold
        now = from_manifold(self.editor.body)
        flush = (now.face_normals @ frame.normal > 0.99999) & (np.abs(now.triangles @ frame.normal - frame.offset) < 20*self.fine).all(axis=1)
        triangles = frame.local(now.triangles[flush].reshape(-1, 3)).reshape(-1, 3, 2)
        return unary_union([Polygon(t) for t in triangles]).buffer(2*self.fine, join_style="mitre")

    def require_on_face(self, edit, face, frame, region, widest, spots):
        from shapely import affinity
        from shapely.ops import unary_union
        placed = [affinity.translate(widest, *spot) for spot in spots]
        if len(placed) > 1 and unary_union(placed).area < (1 - 1e-6)*sum(p.area for p in placed):
            raise CADError(f"The new {edit['add']}s overlap each other", hint="use a larger circle or step, or fewer of them")
        if edit.get("overhang"):
            if not all(region.intersects(p) for p in placed):
                raise CADError(f"A new {edit['add']} does not touch {face.name} at all")
            return
        for shape, spot in zip(placed, spots):
            if region.covers(shape):
                continue
            where = f"{_numbers(spot)} {self.unit} (left, bottom)" if frame.flat else f"{_numbers(frame.model(spot)[0])} {self.unit}"
            if not region.intersects(shape):
                x0, y0, x1, y1 = region.bounds if not region.is_empty else (0, 0, 0, 0)
                raise CADError(f"There is no {face.name} at {where}", hint=f"{face.name} lies within {_numbers([x0, y0])} to "
                               f"{_numbers([x1, y1])} {self.unit} (left, bottom)" if frame.flat else "pick a point on the face")
            outside = 100*(1 - region.intersection(shape).area/shape.area)
            raise CADError(f"The new {edit['add']} at {where} reaches over the edge of {face.name} or into an opening in it "
                           f"({outside:.2g}% of it)", hint="move it or make it smaller, or allow it with overhang")

    # ---- tools

    def prism(self, shape, place, low, high):
        """``shape`` drawn out between two heights; ``place(points, height)`` gives model points."""
        import manifold3d
        from ._profiles import polygons
        from .generate import polygon_rings, stack_solid
        from .mesh import to_manifold
        tools = []
        for polygon in polygons(shape):
            rings = polygon_rings(polygon)
            flat = np.vstack(rings)
            tools.append(to_manifold(stack_solid(rings, [place(flat, low), place(flat, high)])))
        return manifold3d.Manifold.batch_boolean(tools, manifold3d.OpType.Add) if len(tools) > 1 else tools[0]

    def spans(self, tool, axis):
        """(low, high) along ``axis`` of each piece of the solid inside ``tool``, highest first."""
        inside = self.editor.body ^ tool
        found = []
        for piece in inside.decompose():
            if piece.volume() > 1e-9*max(tool.volume(), 1e-12):
                heights = np.asarray(piece.to_mesh().vert_properties)[:, :3] @ axis
                found.append((float(heights.min()), float(heights.max())))
        return sorted(found, key=lambda s: -s[1])

    def bottom(self, edit, shape, place, axis, top, depth):
        """How far down a cut goes from the height ``top``; ``place`` takes heights above ``top``."""
        if edit.get("through") == "all":
            return -self.reach
        spans = [(low - top, high - top) for low, high in self.spans(self.prism(shape, place, -self.reach, 10*self.fine), axis)]
        if not spans:
            raise CADError(f"The new {edit['add']} meets no material")
        if depth is None:
            low = spans[0][0]
            others = [s for s in spans[1:] if s[1] > low - 10*self.fine]
            if any(s[0] < low - 100*self.fine for s in others):
                raise CADError(f"The new {edit['add']} would leave the first wall in one place and enter another in the next, so where it ends is unclear",
                               hint="give depth, or through=all to go through everything")
            # Partly over the edge of a wall behind this one, it would run on along that wall.
            whole = self.prism(shape, place, low, 0.0)
            if (self.editor.body ^ whole).volume() < 0.6*whole.volume():
                raise CADError(f"The new {edit['add']} would end {-low:.4g} {self.unit} down in one place and much sooner in another, so where the wall ends is unclear",
                               hint="give depth, or through=all to go through everything")
            return low - 10*self.fine
        under = self.prism(shape, place, -depth - 20*self.fine, -depth - 10*self.fine)
        left = (self.editor.body ^ under).volume()/under.volume()
        if left < 1e-3:
            raise CADError(f"A depth of {depth:g} {self.unit} goes right through: the material ends {-spans[0][0]:.4g} {self.unit} below the surface",
                           hint="use through, or a smaller depth")
        return -depth

    def cut(self, edit, frame, outline, spot, notes):
        place = lambda flat, height: frame.model(flat + spot, height)
        low = self.bottom(edit, outline, place, frame.normal, frame.offset, edit.get("depth"))
        tools = [self.prism(outline, place, low, 10*self.fine)]
        tools += self.widened(edit, place, 10*self.fine, -low)
        self.subtract(edit, tools, notes)

    def widened(self, edit, place, above, depth):
        """The counterbore or countersink of a hole, as extra tools."""
        from shapely.geometry import Polygon
        from .generate import stack_solid
        from .mesh import to_manifold
        if "counterbore" in edit:
            wide, deep = edit["counterbore"]
            if deep >= depth:
                raise CADError(f"The counterbore is {deep:g} {self.unit} deep, but the hole ends at {depth:.4g} {self.unit}")
            return [self.prism(Polygon(_ring(wide)), place, -deep, above)]
        if "countersink" in edit:
            slope = math.tan(math.radians(edit.get("angle", 90)/2))
            wide, narrow = edit["countersink"], edit["diameter"]
            deep = (wide - narrow)/2/slope
            if deep >= depth:
                raise CADError(f"The countersink is {deep:.4g} {self.unit} deep, but the hole ends at {depth:.4g} {self.unit}")
            rings = [_ring(wide)]
            layers = [place(_ring(size), height) for size, height in ((narrow, -deep), (wide, 0.0), (wide, above))]
            return [to_manifold(stack_solid(rings, layers))]
        return []

    def subtract(self, edit, tools, notes):
        body = self.editor.body
        after = body
        for tool in tools:
            after = after - tool
        removed = body.volume() - after.volume()
        if removed <= 1e-9*max(body.volume(), 1e-12):
            raise CADError(f"The new {edit['add']} removes nothing")
        if "depth" in edit:
            whole = tools[0].volume()*edit["depth"]/(edit["depth"] + 10*self.fine)
            if (body ^ tools[0]).volume() < 0.999*whole and not edit.get("overhang"):
                notes.append(f"the new {edit['add']} runs into an opening that was already there")
        if pieces(after) > pieces(body):
            notes.append(f"the new {edit['add']} cuts the part into separate pieces")
        self.editor.body = after

    def raise_up(self, edit, frame, outline, spot, notes):
        from shapely.geometry import Polygon
        place = lambda flat, height: frame.model(flat + spot, height)
        height, body = edit["height"], self.editor.body
        piece = self.prism(outline, place, -2*self.fine, height)
        if (self.prism(outline, place, 10*self.fine, height) ^ body).volume() > 1e-6*piece.volume():
            notes.append(f"the new {edit['add']} runs into material that already stands there")
        self.editor.body = body + piece
        if "hole" in edit:
            bore = Polygon(_ring(edit["hole"]))
            if not outline.buffer(-self.fine).covers(bore):
                raise CADError(f"A hole of {edit['hole']:g} does not fit in the boss")
            deep = edit.get("hole_depth", height)
            on_top = lambda flat, above: place(flat, height + above)
            low = self.bottom({"add": "hole in the boss"}, bore, on_top, frame.normal, frame.offset + height, deep)
            self.subtract({"add": "hole in the boss", "depth": deep}, [self.prism(bore, on_top, low, 10*self.fine)], notes)

    def drill(self, edit, point, notes):
        """A hole along any direction, starting where that line first meets the part."""
        from shapely.geometry import Polygon
        axis = -np.asarray(edit["direction"], dtype=float)
        length = np.linalg.norm(axis)
        if length < 1e-12:
            raise CADError("direction must not be zero")
        axis /= length
        right, up = _basis(axis)
        base = lambda flat, height: point + flat[:, :1]*right + flat[:, 1:]*up + height*axis
        thin = Polygon(_ring(edit["diameter"]*1e-3, 8))
        centre = self.spans(self.prism(thin, base, -self.reach, self.reach), axis)
        if not centre:
            raise CADError(f"A line through {_numbers(point)} in the direction {_numbers(-axis)} misses the part")
        if "on" in edit:
            raise CADError("Give either on or direction", hint="a hole with a direction starts where it first meets the part")
        start = centre[0][1] - point @ axis
        place = lambda flat, height: base(flat, start + height)
        outline = Polygon(_ring(edit["diameter"]))
        wide = Polygon(_ring(edit.get("counterbore", [None])[0] or edit.get("countersink") or edit["diameter"]))
        # The mouth is uneven on a slope: the tool reaches out to the highest point of the wall it enters.
        column = self.spans(self.prism(wide, place, -self.reach, self.reach), axis)
        above = max(high for low, high in column if low < centre[0][1]) - centre[0][1] + 10*self.fine
        if edit.get("through") == "all":
            low = -self.reach
        else:
            under = self.spans(self.prism(outline, place, -self.reach, self.reach), axis)
            wall = next(s for s in under if s[0] < centre[0][1])
            low = wall[0] - centre[0][1] - 10*self.fine
            if "depth" in edit:
                if edit["depth"] > centre[0][1] - centre[0][0]:
                    raise CADError(f"A depth of {edit['depth']:g} {self.unit} goes right through: the wall is {centre[0][1] - centre[0][0]:.4g} {self.unit} thick there",
                                   hint="use through, or a smaller depth")
                low = -edit["depth"]
            elif any(high > wall[0] - 10*self.fine and lowest < wall[0] - 100*self.fine for lowest, high in under if (lowest, high) != wall):
                raise CADError("The new hole would leave the first wall in one place and enter another in the next, so where it ends is unclear",
                               hint="give depth, or through=all to go through everything")
        plain = {k: v for k, v in edit.items() if k != "depth"}
        self.subtract(plain, [self.prism(outline, place, low, above), *self.widened(edit, place, above, -low)], notes)
