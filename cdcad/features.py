"""Find the holes, bosses and flat faces of a mesh, and edit them by name.

An STL is a bag of triangles: nothing in it says "this is a 3.2 mm hole". This module works
that out from the triangles. A round wall is a ring of flat strips that meet at parallel
creases, so the creases give the axis and their positions give the circle. Everything found
is measured, and what does not fit a circle, slot or rounded pocket is left out rather than
guessed at.

``modify`` changes the named features and nothing else: it fills, drills and trims with small
exact tools, so the rest of the model keeps its shape. All names in one ``modify`` refer to
the mesh it was given, so removing hole1 does not renumber hole2 half way through.
"""
import copy
import math

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from ._common import CADError, suggest

FLAT = math.radians(0.3)         # faces meeting at less than this are one flat face
CREASE = math.radians(62)        # strips of a round (or hexagonal) wall meet at less than this
PARALLEL = math.cos(math.radians(1))
SIDES = {"top": (2, 1), "bottom": (2, -1), "right": (0, 1), "left": (0, -1), "back": (1, 1), "front": (1, -1)}
MAX_FACES_LISTED = 12


def _groups(count, a, b):
    """Label 0..count-1 by the connected components of the links a[i]-b[i]."""
    links = coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(count, count))
    return connected_components(links, directed=False)[1]


def _basis(axis):
    helper = np.eye(3)[int(np.argmin(np.abs(axis)))]
    u = np.cross(helper, axis)
    u /= np.linalg.norm(u)
    return u, np.cross(axis, u)


def _canonical(axis):
    axis = axis/np.linalg.norm(axis)
    axis = np.where(np.abs(axis) < 1e-6, 0, axis)
    axis /= np.linalg.norm(axis)
    return -axis if axis[int(np.argmax(np.abs(axis)))] < 0 else axis


def _number(value):
    value = round(float(value), 4)
    return 0.0 if value == 0 else value


def _numbers(values):
    return [_number(v) for v in values]


class _Lines:
    """Where lines parallel to one axis cross the mesh, for asking what lies beyond a hole's end."""

    def __init__(self, triangles, u, v, axis):
        self.uv = np.stack([triangles @ u, triangles @ v], axis=-1)
        self.t = triangles @ axis
        self.lo, self.hi = self.uv.min(axis=1), self.uv.max(axis=1)

    def around(self, low, high):
        """Only the triangles that a line within this rectangle can meet."""
        near = (self.lo <= high).all(axis=1) & (self.hi >= low).all(axis=1)
        part = object.__new__(_Lines)
        part.uv, part.t, part.lo, part.hi = self.uv[near], self.t[near], self.lo[near], self.hi[near]
        return part

    def hits(self, point):
        near = np.flatnonzero((self.lo <= point).all(axis=1) & (self.hi >= point).all(axis=1))
        a, b, c = self.uv[near].transpose(1, 0, 2)
        area = (b[:, 0]-a[:, 0])*(c[:, 1]-a[:, 1]) - (b[:, 1]-a[:, 1])*(c[:, 0]-a[:, 0])
        with np.errstate(divide="ignore", invalid="ignore"):  # triangles seen edge-on have no area
            wb = ((point[0]-a[:, 0])*(c[:, 1]-a[:, 1]) - (point[1]-a[:, 1])*(c[:, 0]-a[:, 0]))/area
            wc = ((b[:, 0]-a[:, 0])*(point[1]-a[:, 1]) - (b[:, 1]-a[:, 1])*(point[0]-a[:, 0]))/area
            ok = (area != 0) & (wb >= 0) & (wc >= 0) & (wb + wc <= 1)
        t = self.t[near][ok]
        return np.sort(t[:, 0] + wb[ok]*(t[:, 1]-t[:, 0]) + wc[ok]*(t[:, 2]-t[:, 0]))

    def inside(self, point, t):
        return int((self.hits(point) > t).sum()) % 2 == 1


class _End:
    """One end of a feature: the plane its rim lies on, t = c + slope . (p - centre)."""

    def __init__(self, points, t, centre):
        self.centre = centre
        matrix = np.column_stack([points - centre, np.ones(len(points))])
        fit = np.linalg.lstsq(matrix, t, rcond=None)[0]
        self.slope, self.c = fit[:2], float(fit[2])
        self.bend = float(np.abs(matrix @ fit - t).max())  # how far the rim is from flat
        run = np.linalg.norm(np.diff(points, axis=0, append=points[:1]), axis=1)
        rise = np.abs(np.diff(t, append=t[:1]))
        # A rim that jumps from one corner to the next runs over a step, not along a surface.
        self.stepped = bool(((rise > 2*run) & (rise > 0.1*np.ptp(points, axis=0).max()/2)).any())
        if np.abs(self.slope).max() < 1e-4:
            self.slope, self.c = np.zeros(2), float(t.mean()) if self.bend < 1e-3 else self.c
        self.open, self.tip = True, 0.0

    def at(self, points):
        return self.c + (np.atleast_2d(points) - self.centre) @ self.slope


class Feature:
    """A round, hexagonal, slotted or rounded-rectangular hole, or a round boss."""

    def __init__(self, kind, axis, ring, lo, hi, centre, **measures):
        self.kind, self.axis, self.ring = kind, axis, ring      # ring: (n, 2) corners, counter-clockwise
        self.u, self.v = _basis(axis)
        self.lo, self.hi, self.centre = lo, hi, centre
        self.measures = measures
        self.name = ""
        self.gaps = np.zeros((0, 3))  # points where the wall is interrupted, as (u, v, t)

    @property
    def radius(self):
        """Centre to corner."""
        return self.measures.get("radius")

    @property
    def diameter(self):
        """What a person would call the size: across the flats for a hexagon."""
        if self.radius is None:
            return None
        return 2*self.radius*(math.cos(math.pi/6) if self.kind == "hex" else 1)

    @property
    def depth(self):
        return self.hi.c - self.lo.c

    def point(self, uv, t):
        uv = np.atleast_2d(uv)
        return uv[:, :1]*self.u + uv[:, 1:]*self.v + np.reshape(t, (-1, 1))*self.axis

    @property
    def middle(self):
        return self.point(self.centre, (self.lo.c + self.hi.c)/2)[0]

    def fixed(self, fine):
        """Why this feature can't be edited, or None. Its ends must be well defined."""
        bend = max(self.lo.bend, self.hi.bend)
        if self.kind == "boss":
            return "it meets a curved surface" if bend > fine else None
        return "it opens onto a step or an uneven surface" if self.lo.stepped or self.hi.stepped else None

    def report(self, fine=0.0):
        result = {"name": self.name, "kind": self.kind}
        if self.kind == "hex":
            result["across_flats"] = _number(self.diameter)
        elif self.radius is not None:
            result["diameter"] = _number(self.diameter)
            if len(self.ring) < 24:
                result["sides"] = len(self.ring)
        else:
            result["size"] = _numbers(self.measures["size"])
            result["corner_radius"] = _number(self.measures["corner_radius"])
        result.update(center=_numbers(self.middle), axis=_numbers(self.axis))
        if self.kind == "boss":
            result["height"] = _number(self.depth)
        else:
            result["depth"] = _number(self.depth)
            result["through"] = self.lo.open and self.hi.open
            if self.lo.open != self.hi.open:
                end, sign = (self.lo, -1) if self.lo.open else (self.hi, 1)
                result["opens_at"] = _numbers(self.point(self.centre, end.c)[0])
                result["opens_towards"] = _numbers(sign*self.axis)
        if fine and self.fixed(fine):
            result["not_editable"] = self.fixed(fine)
        return result


class Face:
    """A flat face: all connected triangles in one plane."""
    kind = "face"

    def __init__(self, normal, offset, faces, centre, area, bounds):
        self.normal, self.offset, self.faces = normal, offset, faces
        self.middle, self.area, self.bounds = centre, area, bounds
        self.name = ""

    def report(self):
        return {"name": self.name, "kind": "face", "normal": _numbers(self.normal), "center": _numbers(self.middle),
                "area": _number(self.area), "bounds": [_numbers(b) for b in self.bounds]}


def _circle(points):
    """Least-squares circle; returns centre, radius and the largest distance of a point from it."""
    middle = points.mean(axis=0)
    p = points - middle
    fit = np.linalg.lstsq(np.column_stack([2*p, np.ones(len(p))]), (p**2).sum(axis=1), rcond=None)[0]
    radius = math.sqrt(max(float(fit[2] + fit[:2] @ fit[:2]), 0))
    return middle + fit[:2], radius, float(np.abs(np.linalg.norm(p - fit[:2], axis=1) - radius).max())


def _rounded_rectangle(points):
    """(size, corner radius) when the points outline a slot or a rounded rectangle, else None."""
    from shapely import affinity
    from shapely.geometry import MultiPoint, Point, box
    hull = MultiPoint(points).convex_hull
    if hull.geom_type != "Polygon":
        return None
    corners = np.asarray(hull.minimum_rotated_rectangle.exterior.coords)[:3]
    sides = corners[1]-corners[0], corners[2]-corners[1]
    long, short = sorted(sides, key=np.linalg.norm, reverse=True)
    w, h = np.linalg.norm(long), np.linalg.norm(short)
    missing = w*h - hull.area
    if h <= 0 or missing <= 0:
        return None
    r = min(math.sqrt(missing/(4 - math.pi)), h/2)
    inner = box(-w/2 + r, -h/2 + r, w/2 - r, h/2 - r)
    centre = (corners[0] + corners[2])/2
    inner = affinity.rotate(inner, math.degrees(math.atan2(long[1], long[0])), origin=(0, 0))
    inner = affinity.translate(inner, *centre)
    off = max(abs(inner.distance(Point(p)) - r) for p in points)
    return ([w, h], h/2 if r > 0.47*h else r) if off <= 0.03*h else None


class Detected:
    """The features of a mesh: ``features`` (holes, bosses), ``faces`` and ``rounds``."""

    def __init__(self, mesh):
        self.mesh = mesh
        self.scale = float(np.linalg.norm(mesh.extents)) or 1.0
        self.fine = max(1e-5*self.scale, 1e-9)  # overlap that makes tools fuse cleanly
        self.features, self.rounds, self._lines = [], {}, {}
        pairs, angles = mesh.face_adjacency, mesh.face_adjacency_angles
        flat = angles < FLAT
        self.patch = _groups(len(mesh.faces), pairs[flat, 0], pairs[flat, 1])
        self._round_walls(pairs, angles)
        self.faces = self._flat_faces()
        self._name()

    # ---- detection

    def _round_walls(self, pairs, angles):
        mesh = self.mesh
        ends = mesh.vertices[mesh.face_adjacency_edges]
        vectors = ends[:, 1] - ends[:, 0]
        lengths = np.linalg.norm(vectors, axis=1)
        crease = np.flatnonzero((angles >= FLAT) & (angles <= CREASE) & (lengths > 1e-6*self.scale))
        if len(crease) < 3:
            return
        directions = vectors[crease]/lengths[crease, None]
        convex = np.asarray(mesh.face_adjacency_convex)[crease]
        # Two creases belong to one wall when they border the same flat strip, run parallel and
        # bend the same way.
        patches = self.patch[pairs[crease]]
        owner = np.concatenate([patches[:, 0], patches[:, 1]])
        which = np.tile(np.arange(len(crease)), 2)
        order = np.argsort(owner, kind="stable")
        owner, which = owner[order], which[order]
        starts = np.flatnonzero(np.r_[True, owner[1:] != owner[:-1]])
        a, b = [], []
        for members in np.split(which, starts[1:]):
            if len(members) < 2:
                continue
            for i in range(0, len(members), 1024):  # in blocks: a face can border very many strips
                block = members[i:i+1024]
                close = np.abs(directions[block] @ directions[members].T) > PARALLEL
                close &= convex[block][:, None] == convex[members][None, :]
                rows, cols = np.nonzero(close)
                a.append(block[rows])
                b.append(members[cols])
        if not a:
            return
        labels = _groups(len(crease), np.concatenate(a), np.concatenate(b))
        order = np.argsort(labels, kind="stable")
        for wall in np.split(order, np.flatnonzero(np.diff(labels[order])) + 1):
            if len(wall) >= 3:
                self._wall(ends[crease[wall]], directions[wall], lengths[crease[wall]], bool(convex[wall[0]]))

    def _wall(self, ends, directions, lengths, convex):
        signs = np.sign(directions @ directions[int(np.argmax(lengths))])
        axis = _canonical((directions*(signs*lengths)[:, None]).sum(axis=0))
        u, v = _basis(axis)
        points = np.column_stack([ends.mean(axis=1) @ u, ends.mean(axis=1) @ v])
        t = np.sort(ends @ axis, axis=1)
        # One corner of the outline can carry several creases (a cross hole interrupts it).
        close = 2e-5*self.scale
        keys = np.unique(np.round(points/close).astype(np.int64), axis=0, return_inverse=True)[1].ravel()
        count = keys.max() + 1
        weight = np.bincount(keys)
        ring = np.column_stack([np.bincount(keys, points[:, k])/weight for k in (0, 1)])
        low, high = np.full(count, np.inf), np.full(count, -np.inf)
        np.minimum.at(low, keys, t[:, 0])
        np.maximum.at(high, keys, t[:, 1])
        if count < 3:
            return
        centre, radius, off = _circle(ring)
        around = np.arctan2(*(ring - centre).T[::-1])
        order = np.argsort(around)
        ring, low, high, around = ring[order], low[order], high[order], around[order]
        measures, kind = None, "boss" if convex else "hole"
        if off <= max(0.01*radius, close) and radius < self.scale:
            gaps = np.diff(np.r_[around, around[0] + math.tau])
            # A rim point rounded to two places leaves a tiny gap; judge by the usual spacing.
            if gaps.max() > max(1.6*float(np.median(gaps)), math.radians(35)) or count < 5:
                if count >= 4:
                    key = (_number(radius), convex)
                    self.rounds[key] = self.rounds.get(key, 0) + 1
                return
            measures = {"radius": radius}
            if count == 6 and not convex:
                kind = "hex"
        elif not convex and count >= 6:
            outline = _rounded_rectangle(ring)
            if outline is None:
                return
            size, corner = outline
            kind = "slot" if corner >= 0.47*size[1] else "pocket"
            measures = {"size": size, "corner_radius": corner}
            centre = (ring.min(axis=0) + ring.max(axis=0))/2
        if measures is None:
            return
        feature = Feature(kind, axis, ring, _End(ring, low, centre), _End(ring, high, centre), centre, **measures)
        if feature.depth > 1e-4*self.scale:
            feature.gaps = self._gaps(keys, t, order, ring)
            self._look_beyond(feature)
            self.features.append(feature)

    def _gaps(self, keys, t, order, ring):
        """Middles of the stretches where a corner of the wall is missing."""
        by_corner = np.lexsort((t[:, 0], keys))
        k, low, high = keys[by_corner], t[by_corner, 0], t[by_corner, 1]
        gap = np.flatnonzero((k[1:] == k[:-1]) & (low[1:] - high[:-1] > 10*self.fine))
        place = np.argsort(order)
        return np.column_stack([ring[place[k[gap]]], (high[gap] + low[gap + 1])/2])

    def _look_beyond(self, feature):
        """Decide for each end whether it is open, closed by a floor, or closed by a drill point."""
        key = tuple(np.round(feature.axis, 6))
        if key not in self._lines:
            self._lines[key] = _Lines(self.mesh.triangles, feature.u, feature.v, feature.axis)
        ring, centre = feature.ring, feature.centre
        lines = self._lines[key].around(ring.min(axis=0), ring.max(axis=0))
        picks = ring[np.linspace(0, len(ring), 8, endpoint=False).astype(int)]
        # Slightly off the corners, so that a line rarely runs exactly along a triangle edge.
        probes = centre + (picks - centre)*0.9 + 0.0137*(np.roll(picks, 1, axis=0) - centre)
        reach = float(np.linalg.norm(ring - centre, axis=1).min())
        middle = centre + reach*np.array([0.0123, 0.0071])
        step = max(2e-3*reach, 2e-5*self.scale)
        for end, sign in ((feature.lo, -1), (feature.hi, 1)):
            def material(depth):
                return sum(lines.inside(p, float(end.at(p)[0]) + sign*(depth + end.bend)) for p in probes) >= 5
            end.open = not material(step)
            if end.open and feature.kind != "boss":
                start = float(end.at(middle)[0])
                ahead = [sign*(t - start) for t in lines.hits(middle) if sign*(t - start) > step/2]
                if ahead and min(ahead) <= 1.5*reach and material(min(ahead)/2):
                    end.open, end.tip = False, min(ahead)

    def _flat_faces(self):
        mesh = self.mesh
        # Taken out once: trimesh checks its arrays for changes on every access.
        face_areas, normals, centres = mesh.area_faces, mesh.face_normals, mesh.triangles_center
        vertices, corners = mesh.vertices.view(np.ndarray), mesh.faces.view(np.ndarray)
        areas = np.bincount(self.patch, face_areas)
        found = []
        for label in np.argsort(-areas, kind="stable")[:60]:
            faces = np.flatnonzero(self.patch == label)
            weights = face_areas[faces]
            if areas[label] <= 1e-6*self.scale**2:
                break
            normal = (normals[faces]*weights[:, None]).sum(axis=0)
            normal /= np.linalg.norm(normal)
            points = vertices[np.unique(corners[faces])]
            heights = points @ normal
            if np.ptp(heights) > 1e-4*self.scale:
                continue  # a gently curved surface, not a plane
            centre = (centres[faces]*weights[:, None]).sum(axis=0)/weights.sum()
            found.append(Face(np.where(np.abs(normal) < 1e-9, 0, normal), float(heights.mean()), faces, centre,
                              float(areas[label]), np.array([points.min(axis=0), points.max(axis=0)])))
        return found

    def _name(self):
        place = lambda f: tuple(np.round(f.middle/(1e-3*self.scale)).astype(int))
        counts = {}
        for feature in sorted(self.features, key=place):
            counts[feature.kind] = counts.get(feature.kind, 0) + 1
            feature.name = f"{feature.kind}{counts[feature.kind]}"
        self.features.sort(key=lambda f: (f.kind, int(f.name[len(f.kind):])))
        for side, (axis, sign) in SIDES.items():
            limit = sign*self.mesh.bounds[1 if sign > 0 else 0][axis]
            for face in self.faces:  # largest first
                if not face.name and sign*face.normal[axis] > 0.9999 and limit - face.offset < 1e-4*self.scale:
                    face.name = side
                    break
        number = 0
        for face in self.faces:
            if not face.name:
                number += 1
                face.name = f"face{number}"

    # ---- lookup

    @property
    def everything(self):
        return [*self.features, *self.faces]

    def named(self, name):
        for item in self.everything:
            if item.name == name:
                return item
        names = [item.name for item in self.everything]
        raise CADError(f"No feature named {name!r}", hint=suggest(name, names) or
                       f"this mesh has: {', '.join(names[:40]) or 'no recognised features'}")

    def select(self, edit):
        """The features an edit is about: by name, by ``where`` they match, or ``near`` a point."""
        given = [key for key in ("feature", "where", "near") if key in edit]
        if len(given) != 1:
            raise CADError("An edit needs exactly one of feature (a name), where (a match), near (a point) or add (something new)")
        if given[0] == "feature":
            names = edit["feature"] if isinstance(edit["feature"], list) else [edit["feature"]]
            return [self.named(name) for name in dict.fromkeys(names)]
        if given[0] == "where":
            rule = edit["where"]
            def matches(f):
                size = rule.get("diameter")
                axis = rule.get("axis")
                return (rule.get("kind", f.kind) == f.kind
                        and (size is None or (f.diameter is not None
                                              and abs(f.diameter - size) <= rule.get("tolerance", 0.02*size)))
                        and (axis is None or abs(f.axis["xyz".index(axis)]) > 0.9999))
            found = [f for f in self.features if matches(f)]
            if not found:
                have = sorted({f"{f.kind} {_number(f.diameter)}" for f in self.features if f.diameter})
                raise CADError(f"No feature matches {rule}", hint=f"found: {', '.join(have) or 'none'}")
            return found
        point = np.asarray(edit["near"], dtype=float)
        ranked = sorted((self._distance(f, point), i) for i, f in enumerate(self.features))
        if not ranked:
            raise CADError("This mesh has no recognised holes or bosses")
        if len(ranked) > 1 and ranked[1][0] - ranked[0][0] < 1e-3*self.scale:
            tied = [self.features[i].name for d, i in ranked if d - ranked[0][0] < 1e-3*self.scale]
            raise CADError(f"near {_numbers(point)} is as close to {' as to '.join(tied)}", hint="use feature with one of these names")
        return [self.features[ranked[0][1]]]

    @staticmethod
    def _distance(f, point):
        t = float(np.clip(point @ f.axis, f.lo.c, f.hi.c))
        return float(np.linalg.norm(point - f.point(f.centre, t)[0]))

    def report(self, face_limit=MAX_FACES_LISTED):
        result = {"features": [f.report(self.fine) for f in self.features], "faces": [f.report() for f in self.faces[:face_limit]]}
        if self.rounds:
            result["rounds"] = [{"radius": r, "edge": "convex" if convex else "concave", "count": n}
                                for (r, convex), n in sorted(self.rounds.items())]
        return result


_FOUND = []  # (content of a mesh, what was found in it) of the last few, for processes that run many commands


def detect(mesh):
    content = hash(mesh.vertices), hash(mesh.faces)
    known = next((found for key, found in _FOUND if key == content), None)
    if known is None:
        known = Detected(mesh)
        known.mesh = None
        _FOUND.append((content, known))
        del _FOUND[:-8]
    # Editing moves the ends of features, so everyone gets features of their own.
    found = copy.copy(known)
    found.features = copy.deepcopy(known.features)
    found.faces, found.rounds, found._lines, found.mesh = list(known.faces), dict(known.rounds), dict(known._lines), mesh
    return found


# ---- editing ------------------------------------------------------------------------------

def _tidy(body, tolerance):
    """Merge the flat faces that tools left in pieces. Manifold keeps an edge between triangles
    that came from different inputs until they are declared one original.

    Its simplify can move a finely curved surface by far more than the tolerance, also far away from
    an edit, so a result is taken only if the volume stays; the extra edges do no harm."""
    volume, allowed = body.volume(), tolerance*body.surface_area()
    for result in (body.as_original().simplify(tolerance), body.simplify(1e-10)):
        if abs(result.volume() - volume) <= allowed:
            return result
    return body.as_original()


class _Editor:
    def __init__(self, mesh, unit="mm"):
        from .mesh import to_manifold
        self.found, self.unit = detect(mesh), unit
        self.start = self.body = to_manifold(mesh)
        self.fine = self.found.fine

    def tool(self, feature, outer, lo, hi, inner=None):
        """A straight solid along the feature's axis. ``outer``/``inner`` are 2D rings; ``lo`` and
        ``hi`` give the end height at each point."""
        from .generate import stack_solid
        from .mesh import to_manifold
        rings = [outer] if inner is None else [outer, inner[::-1]]
        flat = np.vstack(rings)
        layers = [feature.point(flat, np.broadcast_to(end(flat), len(flat))) for end in (lo, hi)]
        return to_manifold(stack_solid(rings, layers))

    def grown(self, feature, by):
        """The feature's own outline, moved outwards (or inwards) by a hair."""
        arms = feature.ring - feature.centre
        return feature.centre + arms*(1 + by/np.linalg.norm(arms, axis=1).min())

    def ring(self, feature, diameter, centre):
        count = len(feature.ring) if len(feature.ring) < 24 else max(len(feature.ring), 64)
        radius = diameter/2/(math.cos(math.pi/6) if feature.kind == "hex" else 1)
        first = feature.ring[0] - feature.centre
        angles = math.atan2(first[1], first[0]) + np.arange(count)*math.tau/count
        return centre + radius*np.column_stack([np.cos(angles), np.sin(angles)])

    def own_end(self, feature, end, by):
        """Heights that follow the feature's real rim, corner by corner, moved along the axis."""
        if end.bend < self.fine:
            return lambda p: end.at(p) + by
        heights = self.rims[id(end)]
        return lambda p: np.resize(heights, len(p)) + by

    @staticmethod
    def lines(holes):
        """(first, last) of the holes on one line. A hole that crosses a wider one is found as two
        pieces, and the stretch between them is open as well."""
        size = lambda f: f.diameter or f.measures["size"][0]
        runs = {}
        for hole in sorted(holes, key=lambda f: f.lo.c):
            for first in runs:
                if first.kind == hole.kind and abs(first.axis @ hole.axis) > 0.999999 and len(first.ring) == len(hole.ring) \
                        and np.abs(first.centre - hole.centre).max() < 1e-3*size(hole) and abs(size(first) - size(hole)) < 1e-3*size(hole):
                    runs[first] = max(runs[first], hole, key=lambda f: f.hi.c)
                    break
            else:
                runs[hole] = hole
        return runs.items()

    @staticmethod
    def same(size, feature):
        """Sizes are reported to four decimals, so a reported size must count as unchanged."""
        return abs(size - feature.diameter) <= max(6e-5, min(2e-4, 1e-4*feature.diameter))

    # ---- holes

    def require_editable(self, feature):
        reason = feature.fixed(self.fine)
        if reason:
            raise CADError(f"{feature.name} can't be edited: {reason}",
                           hint="add or cut material there with a recipe: import the file, then union or difference")

    def plan(self, feature, edit):
        """(fill it first, but leave this diameter open, what to cut after: (centre, size, depth))."""
        size, depth = edit.get("diameter"), edit.get("depth")
        if feature.diameter is None and size is not None:
            raise CADError(f"{feature.name} is a {feature.kind}; diameter applies to round and hexagonal holes",
                           hint="remove it and cut a new one, or move it")
        if edit.get("remove"):
            self.require_editable(feature)
            return True, None, None
        centre = self.moved(feature, edit)
        size = feature.diameter if size is None else size
        if depth is not None and feature.lo.open == feature.hi.open:
            raise CADError(f"{feature.name} is a through hole; depth applies to holes that end inside the part")
        same_place = np.allclose(centre, feature.centre, atol=self.fine)
        if feature.diameter is not None and same_place and depth is None and self.same(size, feature):
            return False, None, None  # already that size: leave the mesh exactly as it is
        self.require_editable(feature)
        shrinks = feature.diameter is not None and size < feature.diameter
        if same_place and depth is None:
            return (True, size, None) if shrinks else (False, None, (centre, size, None))
        if self.standing(feature):
            raise CADError(f"Something stands inside {feature.name}, so it can only be resized or removed",
                           hint="add or cut material there with a recipe: import the file, then union or difference")
        return not same_place or shrinks or depth < feature.depth, None, (centre, size, depth)

    def inside(self, feature, by=0.0):
        """The space inside a hole's wall, drawn out by ``by`` at its open ends."""
        lo, hi = feature.lo, feature.hi
        return self.tool(feature, self.grown(feature, -10*self.fine), lambda p: lo.at(p) - (by if lo.open else 0),
                         lambda p: hi.at(p) + (by if hi.open else 0))

    def standing(self, feature):
        """Does the part have material inside this hole, such as a post in a pocket?"""
        space = self.inside(feature)
        return (space ^ self.start).volume() > 1e-3*space.volume()

    def cut(self, feature, centre, size, depth, notes):
        lo, hi = feature.lo, feature.hi
        unchanged = feature.diameter is None or self.same(size, feature)
        ring = feature.ring + (centre - feature.centre) if unchanged else self.ring(feature, size, centre)
        ratio = 1 if feature.diameter is None else max(1, size/feature.diameter)
        margin = max(1e-3*float(np.linalg.norm(ring[0] - centre)), 5*self.fine)
        ends, longest = [], 0.0
        for end, sign in ((lo, -1), (hi, 1)):
            if end.open:
                extra = margin + 1.5*end.bend*ratio**2 + self.lip(feature, end, sign, ring, centre, notes)
                longest = max(longest, extra)
                ends.append(lambda p, end=end, by=sign*extra: end.at(p) + by)
            elif depth is not None:
                other = hi if end is lo else lo
                ends.append(lambda p, at=other.c + sign*depth: np.full(len(p), at))
            else:
                ends.append(lambda p, end=end: end.at(p))
        cutter = self.tool(feature, ring, *ends)
        if self.standing(feature):
            cutter = cutter - self.inside(feature, 2*longest)
        self.body = self.body - cutter

    def lip(self, feature, end, sign, ring, centre, notes):
        """Extra cutter length to clear a countersink or chamfer that a wider hole swallows."""
        from .mesh import from_manifold
        reach = float(np.linalg.norm(ring[0] - centre))
        if feature.diameter is None or reach <= feature.radius*(1 + 1e-6) or not np.allclose(centre, feature.centre):
            return 0.0
        now = from_manifold(self.body)
        lines = _Lines(now.triangles, feature.u, feature.v, feature.axis)
        longest = 0.0
        for p in centre + (ring[np.linspace(0, len(ring), 8, endpoint=False).astype(int)] - centre)*0.985:
            start = float(end.at(p)[0]) + sign*(end.bend + 10*self.fine)
            if lines.inside(p, start):
                ahead = [sign*(t - start) for t in lines.hits(p) if sign*(t - start) > 0]
                longest = max(longest, min(ahead, default=0.0))
        if longest > 1.5*reach:
            notes.append(f"{feature.name}: the wider hole meets a wall beside its opening; only the hole's own depth was cut")
            return 0.0
        return longest

    def crossings(self, feature, plans):
        """The holes that open into this one's wall, which filling it must not close: (the space
        of one, the edited features it belongs to)."""
        from shapely import points as as_points
        from shapely.geometry import Polygon
        others = [f for f in self.found.features if f.kind != "boss" and f is not feature]
        crossing, left, space = [], np.ones(len(feature.gaps), dtype=bool), self.inside(feature)
        places = np.array([feature.point(g[:2], g[2])[0] for g in feature.gaps]).reshape(-1, 3)
        for first, last in self.lines([f for f in others if abs(f.axis @ feature.axis) < 0.999]):
            t = places @ first.axis
            flat = as_points(places @ first.u, places @ first.v)
            inside = Polygon(first.ring).buffer(10*self.fine).covers(flat) & (t > first.lo.c - first.lo.bend) & (t < last.hi.c + last.hi.bend)
            void = self.tool(first, first.ring, first.lo.at, last.hi.at)
            shared = (void ^ space).volume()
            # Without a gap in the wall the other hole can only graze this one's end. A larger
            # overlap means this hole is in something that stands inside the other, like a post.
            if not inside.any() and not 0 < shared < 0.25*space.volume():
                continue
            if (void ^ self.start).volume() < 0.01*void.volume():
                left &= ~inside
                crossing.append((void, [f for f, *_ in plans if f is first or f is last]))
        if left.any():
            raise CADError(f"{feature.name} can't be filled: its wall is interrupted by an opening that isn't a recognised hole",
                           hint="add or cut material there with a recipe: import the file, then union or difference")
        return crossing

    def fill(self, feature, open_size, plans, notes):
        """Close a hole, or narrow it to ``open_size``. Holes that cross it stay open unless they
        are removed as well."""
        crossings = self.crossings(feature, plans)
        ring = self.grown(feature, 2*self.fine)
        ends = [self.own_end(feature, end, 0 if end.open else sign*2*self.fine)
                for end, sign in ((feature.lo, -1), (feature.hi, 1))]
        curved = [self.surface_beyond(feature, end) if end.open and end.bend >= self.fine else None for end in (feature.lo, feature.hi)]
        plug = self.domed(feature, ring, ends, curved) if any(curved) else self.tool(feature, ring, *ends)
        for end, sign in ((feature.lo, -1), (feature.hi, 1)):
            if end.tip:  # the conical bottom a drill leaves
                import manifold3d
                rim = feature.point(ring, end.at(ring))
                apex = feature.point(feature.centre, end.c + sign*(end.tip*1.02 + 2*self.fine))
                plug = plug + manifold3d.Manifold.hull_points(np.vstack([rim, rim - sign*feature.axis*self.fine, apex]))
        if open_size:
            by = 0.1*feature.radius + 2*max(end.bend for end in (feature.lo, feature.hi))
            plug = plug - self.tool(feature, self.ring(feature, open_size, feature.centre),
                                    lambda p: feature.lo.at(p) - (by if feature.lo.open else 0),
                                    lambda p: feature.hi.at(p) + (by if feature.hi.open else 0))
        resized = {f.name for f, _, size, cut in plans if size or cut}
        removed = {f.name for f, filled, size, cut in plans if filled and not size and not cut}
        for void, edited in crossings:
            names = {f.name for f in edited}
            if names & resized:
                raise CADError(f"{feature.name} and {min(names & resized)} cross each other, so they can't be changed together",
                               hint="edit one, then run features on the result and edit the other")
            if not names or names - removed:
                plug = plug - void
        self.body = self.body + plug
        if any(end.bend >= self.fine and not (end.open and surface) for end, surface in zip((feature.lo, feature.hi), curved)):
            notes.append(f"{feature.name}: opens onto a curved surface; the patch is flat between the rim's points")

    def surface_beyond(self, feature, end):
        """The curved surface this hole opens onto (a cylinder, sphere or cone), or None."""
        from .surfaces import continue_surface
        ring = self.grown(feature, 3*self.fine)
        rim = feature.point(ring, self.rims[id(end)])
        reach = float(np.linalg.norm(ring - feature.centre, axis=1).max())
        def inside(points):
            across = np.column_stack([points @ feature.u, points @ feature.v]) - feature.centre
            return np.linalg.norm(across, axis=1) < 0.999*reach
        surface = continue_surface(self.found.mesh, rim, inside, 0.03*end.bend + 10*self.fine, reach)
        if surface is None:
            return None
        spots = (ring + feature.centre)/2
        heights = surface.along(feature.point(spots, 0.0), feature.axis, end.at(spots)) - end.at(spots)
        # It must cross the whole opening, about where the opening is.
        return surface if np.isfinite(heights).all() and np.abs(heights).max() < 3*end.bend + 0.1*reach else None

    def domed(self, feature, ring, ends, surfaces):
        """Like ``tool``, but with ends that follow a curved surface between the rim's points."""
        import trimesh
        from .mesh import to_manifold
        steps, count = 12, len(ring)
        shares = np.arange(steps, 0, -1)/steps
        flat = np.vstack([*(feature.centre + share*(ring - feature.centre) for share in shares), feature.centre])
        sheets = []
        for end, own, surface in zip((feature.lo, feature.hi), ends, surfaces):
            rim = np.broadcast_to(own(ring), count).astype(float)
            if surface is None:  # straight from the rim to the middle
                heights = end.at(flat)
                heights[:-1] += (shares[:, None]*(rim - end.at(ring))).ravel()
            else:
                heights = surface.along(feature.point(flat, 0.0), feature.axis, end.at(flat))
                lift = rim - heights[:count]  # the rim lies on flat triangles, a hair below the true surface
                heights += np.concatenate([*(share**4*lift for share in shares), [0.0]])
                heights[:count] = rim
            sheets.append(feature.point(flat, heights))
        i = np.arange(count)
        j = (i + 1) % count
        faces = [np.concatenate([np.column_stack([k*count + i, k*count + j, (k + 1)*count + j]),
                                 np.column_stack([k*count + i, (k + 1)*count + j, (k + 1)*count + i])]) for k in range(steps - 1)]
        faces.append(np.column_stack([(steps - 1)*count + i, (steps - 1)*count + j, np.full(count, steps*count)]))
        cap, size = np.concatenate(faces), len(flat)
        wall = np.concatenate([np.column_stack([i, j, size + j]), np.column_stack([i, size + j, size + i])])
        solid = trimesh.Trimesh(np.vstack(sheets), np.concatenate([cap[:, ::-1], cap + size, wall]), process=False)
        return to_manifold(solid)

    # ---- bosses

    def boss(self, feature, edit, notes):
        """Change a boss where it stands; returns (its solid, the shift) when it has to move."""
        lo, hi = feature.lo, feature.hi  # open: a free end
        size, moved = edit.get("diameter"), self.moved(feature, edit)
        stays = np.allclose(moved, feature.centre, atol=self.fine)
        if not edit.get("remove") and stays and (size is None or self.same(size, feature)) and (
                edit.get("height") is None or abs(edit["height"] - feature.depth) <= 1e-4):
            return None
        self.require_editable(feature)
        clear = 10*self.fine
        def region(ring, inner=None, free=clear, fixed=0.0):
            return self.tool(feature, ring, lambda p: lo.at(p) - (free if lo.open else fixed),
                             lambda p: hi.at(p) + (free if hi.open else fixed), inner)
        own = self.grown(feature, 2*self.fine)
        if edit.get("remove"):
            self.body = self.body - region(own)
            return None
        if edit.get("height") is not None:
            free = [(end, sign) for end, sign in ((lo, -1), (hi, 1)) if end.open]
            if abs(edit["height"] - feature.depth) <= min(2e-4, 1e-4*feature.depth):
                free = []
            elif len(free) != 1:
                raise CADError(f"{feature.name} has no single free end, so height is ambiguous", hint="push a face instead")
            for end, sign in free:
                at = feature.centre + 0.96*(feature.ring[0] - feature.centre)
                self.push(sign*feature.axis, sign*end.c, feature.point(at, end.c)[0], edit["height"] - feature.depth)
                end.c += sign*(edit["height"] - feature.depth)
        if size is not None and not self.same(size, feature):
            new = self.ring(feature, size, feature.centre)
            if size > feature.diameter:
                self.body = self.body + region(new, self.grown(feature, -2*self.fine), free=0.0, fixed=2*self.fine)
            else:
                self.body = self.body - region(own, new)
        if stays:
            return None
        base = (lo, -1) if hi.open else (hi, 1)
        for hole in self.found.features:
            if self.carries(feature, hole):
                # The hole goes along; what it cuts below the boss does not.
                ends = [end.c if hole.axis @ feature.axis > 0 else -end.c for end in (hole.lo, hole.hi)]
                if max(base[1]*(t - base[0].c) for t in ends) > clear:
                    notes.append(f"{feature.name}: {hole.name} goes deeper than the boss; the part below stays where it was")
        wide = own if size is None or size <= feature.diameter else self.ring(feature, size + 4*self.fine, feature.centre)
        piece = self.body ^ region(wide, fixed=2*self.fine)
        return piece, region(wide), feature.point(moved - feature.centre, 0)[0]

    @staticmethod
    def carries(boss, hole):
        """Is this hole drilled into the boss, along it?"""
        if hole.kind == "boss" or abs(boss.axis @ hole.axis) < 0.9999:
            return False
        middle = hole.middle
        along = middle @ boss.axis
        across = np.linalg.norm(middle - boss.point(boss.centre, along)[0])
        overlap = min(boss.hi.c, along + hole.depth/2) - max(boss.lo.c, along - hole.depth/2)
        return across < boss.radius and overlap > 0

    def moved(self, feature, edit):
        if "move" in edit and "to" in edit:
            raise CADError("Give move (an offset) or to (a position), not both")
        if "move" in edit:
            offset = np.asarray(edit["move"], dtype=float)
        elif "to" in edit:
            offset = np.asarray(edit["to"], dtype=float) - feature.middle
        else:
            return feature.centre
        across = np.array([offset @ feature.u, offset @ feature.v])
        if "move" in edit and np.linalg.norm(offset) > self.fine and np.linalg.norm(across) <= self.fine:
            raise CADError(f"Moving {feature.name} along its own axis changes nothing",
                           hint="use depth or height, or move it sideways")
        return feature.centre + across

    # ---- faces

    def push(self, normal, offset, point, distance):
        """Move the flat face at ``point`` along its normal, taking its holes along."""
        import manifold3d
        from shapely.geometry import Point, Polygon
        from shapely.ops import unary_union
        from .generate import polygon_rings, stack_solid
        from .mesh import from_manifold, to_manifold
        from ._profiles import polygons
        now = from_manifold(self.body)
        tolerance = 20*self.fine
        flush = (now.face_normals @ normal > math.cos(FLAT)) & (np.abs(now.triangles @ normal - offset) < tolerance).all(axis=1)
        faces = np.flatnonzero(flush)
        if not len(faces):
            raise CADError("That face is no longer there after the earlier edits")
        pairs = now.face_adjacency
        inner = flush[pairs].all(axis=1)
        index = np.full(len(now.faces), -1)
        index[faces] = np.arange(len(faces))
        labels = _groups(len(faces), index[pairs[inner, 0]], index[pairs[inner, 1]])
        u, v = _basis(normal)
        flat = np.stack([now.triangles[faces] @ u, now.triangles[faces] @ v], axis=-1)
        spot = Point(point @ u, point @ v)
        areas = [unary_union([Polygon(t) for t in flat[labels == k]]) for k in range(labels.max() + 1)]
        region = min(areas, key=lambda area: area.distance(spot))
        if distance < 0:
            region = region.buffer(self.fine, join_style="mitre")
            span = (offset + distance, offset + 10*self.fine)
        else:
            span = (offset - 2*self.fine, offset + distance)
        tools = []
        for polygon in polygons(region):
            rings = polygon_rings(polygon)
            points = np.vstack(rings)
            base = points[:, :1]*u + points[:, 1:]*v
            tools.append(to_manifold(stack_solid(rings, [base + t*normal for t in span])))
        tool = manifold3d.Manifold.batch_boolean(tools, manifold3d.OpType.Add) if len(tools) > 1 else tools[0]
        self.body = self.body - tool if distance < 0 else self.body + tool

    def run(self, edits, profiles=None):
        notes, holes, faces, new = [], [], [], []
        used = {}
        for number, edit in enumerate(edits, start=1):
            if "add" in edit or "like" in edit:
                new.append(edit)
                continue
            for item in self.found.select(edit):
                if item.name in used:
                    raise CADError(f"{item.name} is changed by edit {used[item.name]} and edit {number}",
                                   hint="put everything about one feature in one edit")
                used[item.name] = number
                self.allowed(item, edit)
                (faces if isinstance(item, Face) else holes).append((item, edit))
        self.rims = {}
        for feature, _ in holes:
            self.rims.update(self._rims(feature))
        bosses = [(f, e) for f, e in holes if f.kind == "boss"]
        holes = [(f, e) for f, e in holes if f.kind != "boss"]
        for boss, edit in bosses:
            for hole, other in holes:
                if {"move", "to"} & set(edit) and {"move", "to"} & set(other) and self.carries(boss, hole):
                    raise CADError(f"{boss.name} takes {hole.name} along, so both cannot be moved",
                                   hint=f"leave the move of {hole.name} out")
        # In steps, so that the order of the edits never matters: a hole moved to where another
        # one was must not be plugged when that one moves on.
        plans = [(f, *self.plan(f, e)) for f, e in holes]
        for feature, fill, open_size, _ in plans:
            if fill:
                self.fill(feature, open_size, plans, notes)
        for feature, *_, cut in plans:
            if cut:
                self.cut(feature, *cut, notes)
        lifted = [piece for f, e in bosses if (piece := self.boss(f, e, notes))]
        for _, space, _ in lifted:
            self.body = self.body - space
        for piece, _, shift in lifted:
            self.body = self.body + piece.translate(shift.tolist())
        for face, edit in faces:  # last, and found again, so they carry the edited holes along
            if edit["offset"]:
                self.push(face.normal, face.offset, face.middle if len(face.faces) == 1 else
                          self.found.mesh.triangles_center[face.faces[int(np.argmax(self.found.mesh.area_faces[face.faces]))]],
                          edit["offset"])
        if new:  # after everything else, on the faces where they are by then
            from .additions import Adder
            adder = Adder(self, {face.name: edit["offset"] for face, edit in faces}, profiles)
            for edit in new:
                adder.add(edit, notes)
        if self.body.is_empty():
            raise CADError("The edits remove the whole solid")
        if self.body is self.start:
            return None, notes
        return _tidy(self.body, 1e-6*self.found.scale), notes

    def _rims(self, feature):
        """Rim height at each corner, for ends that are not flat."""
        if max(feature.lo.bend, feature.hi.bend) < self.fine:
            return {}
        lines = _Lines(self.found.mesh.triangles, feature.u, feature.v, feature.axis)
        rims = {}
        for end, sign in ((feature.lo, -1), (feature.hi, 1)):
            heights = []
            for p in self.grown(feature, 3*self.fine):  # just outside the wall, where the surface starts
                t = lines.hits(p)
                expected = float(end.at(p)[0])
                heights.append(float(t[np.argmin(np.abs(t - expected))]) if len(t) else expected)
            rims[id(end)] = np.asarray(heights)
        return rims

    @staticmethod
    def allowed(item, edit):
        actions = {"face": {"offset"}, "boss": {"diameter", "height", "move", "to", "remove"}}.get(
            item.kind, {"diameter", "depth", "move", "to", "remove"})
        given = set(edit) - {"feature", "where", "near", "note"}
        if not given or edit.get("remove") is False and given == {"remove"}:
            raise CADError(f"The edit of {item.name} changes nothing", hint=f"a {item.kind} takes {', '.join(sorted(actions))}")
        if given - actions:
            raise CADError(f"A {item.kind} ({item.name}) does not take {', '.join(sorted(given - actions))}",
                           hint=f"a {item.kind} takes {', '.join(sorted(actions))}")
        if edit.get("remove") and len(given) > 1:
            raise CADError(f"{item.name} is removed, so {', '.join(sorted(given - {'remove'}))} has no meaning")


def modify(mesh, edits, notes=None, profiles=None, unit="mm"):
    """The mesh with ``edits`` applied (see the ``modify`` operation). ``profiles`` holds the 2D
    shapes that new features refer to by name."""
    from .mesh import from_manifold, separate_corners
    body, remarks = _Editor(mesh, unit).run(edits, profiles)
    if notes is not None:
        notes.extend(remarks)
    return mesh.copy() if body is None else separate_corners(from_manifold(body, "edited solid"))


def stretch(mesh, axis, at, by):
    """Lengthen (or shorten) a solid at one plane: both sides keep their shape, and the
    cross-section at the plane fills the gap."""
    from .mesh import from_manifold, separate_corners, to_manifold
    order = {"x": [1, 2, 0], "y": [2, 0, 1], "z": [0, 1, 2]}[axis]  # a rotation that puts the axis on Z
    matrix = np.zeros((3, 4))
    matrix[[0, 1, 2], order] = 1
    back = np.zeros((3, 4))
    back[order, [0, 1, 2]] = 1
    body = to_manifold(mesh).transform(matrix)
    low, high = body.bounding_box()[2], body.bounding_box()[5]
    if not low < at < high:
        raise CADError(f"stretch at {axis}={at:g} misses the solid", hint=f"it spans {axis} from {low:.4g} to {high:.4g}")
    if by < 0 and not at - by < high:
        raise CADError(f"Shortening by {-by:g} at {axis}={at:g} removes everything beyond the plane",
                       hint=f"only {high - at:.4g} is left above the plane")
    fine = 1e-6*(high - low)
    below = body.trim_by_plane((0, 0, -1), -at)
    above = body.trim_by_plane((0, 0, 1), at - min(by, 0)).translate((0, 0, by))
    section = body.slice(at)
    if by < 0:
        other = body.slice(at - by)
        difference = (section - other).area() + (other - section).area()
        if difference > 1e-3*max(section.area(), other.area()):
            raise CADError(f"The cross-sections at {axis}={at:g} and {axis}={at-by:g} differ, so the halves would not meet",
                           hint="shorten where the part has the same cross-section on both sides")
        filler = section.extrude(2*fine).translate((0, 0, at - fine))
    elif by > 0:
        filler = section.extrude(by + 2*fine).translate((0, 0, at - fine))
    else:
        return mesh.copy()
    return separate_corners(from_manifold(_tidy(below + filler + above, 2*fine).transform(back), "stretched solid"))
