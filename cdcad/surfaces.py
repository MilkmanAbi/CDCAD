"""Planes, cylinders, spheres and cones fitted to points: to continue a curved surface over a filled
hole, and to measure scans."""
import math

import numpy as np

from .features import _basis


class Fitted:
    """A surface with its parameters. ``distance`` is signed; ``along`` finds where lines meet it."""

    def __init__(self, kind, point, axis=None, radius=None, slope=None):
        self.kind, self.point, self.axis, self.radius, self.slope = kind, np.asarray(point, dtype=float), axis, radius, slope

    def _polar(self, points):
        away = points - self.point
        height = away @ self.axis
        return height, np.linalg.norm(away - height[:, None]*self.axis, axis=1)

    def distance(self, points):
        if self.kind == "plane":
            return (points - self.point) @ self.axis
        if self.kind == "sphere":
            return np.linalg.norm(points - self.point, axis=1) - self.radius
        height, reach = self._polar(points)
        if self.kind == "cylinder":
            return reach - self.radius
        return (reach - self.radius - self.slope*height)/math.hypot(1, self.slope)

    def along(self, points, way, near):
        """t of points + t*way on the surface, the crossing closest to ``near``; NaN where there is none."""
        if self.kind == "plane":
            return -self.distance(points)/(self.axis @ way)
        p, d = points - self.point, np.asarray(way, dtype=float)
        if self.kind == "sphere":
            a, b, c = 1.0, p @ d, (p*p).sum(axis=1) - self.radius**2
        else:
            k = 0.0 if self.kind == "cylinder" else self.slope
            ph, dh = p @ self.axis, d @ self.axis
            pr, dr = p - ph[:, None]*self.axis, d - dh*self.axis
            size = self.radius + k*ph
            a = dr @ dr - (k*dh)**2
            b, c = pr @ dr - k*dh*size, (pr*pr).sum(axis=1) - size**2
        with np.errstate(invalid="ignore", divide="ignore"):
            root = np.sqrt(b*b - a*c)
            first, second = (-b - root)/a, (-b + root)/a
        return np.where(np.abs(first - near) < np.abs(second - near), first, second)


def _start(kind, points, normals):
    """A first guess from the normals, or None."""
    middle = points.mean(axis=0)
    if kind == "plane":
        return Fitted("plane", middle, np.linalg.svd(points - middle, full_matrices=False)[2][2])
    if kind == "sphere":
        size = np.ptp(points, axis=0).max() or 1.0
        p = (points - middle)/size
        x = np.linalg.lstsq(np.column_stack([2*p, np.ones(len(p))]), (p*p).sum(axis=1), rcond=None)[0]
        square = x[3] + x[:3] @ x[:3]
        return Fitted("sphere", middle + size*x[:3], radius=size*math.sqrt(square)) if square > 0 else None
    # The normals of a cylinder lie on a great circle, those of a cone on a smaller one.
    centred = normals if kind == "cylinder" else normals - normals.mean(axis=0)
    axis = np.linalg.svd(centred, full_matrices=False)[2][2]
    u, v = _basis(axis)
    flat, ways = np.column_stack([(points - middle) @ u, (points - middle) @ v]), np.column_stack([normals @ u, normals @ v])
    if kind == "cone":
        lean = float((normals @ axis).mean())
        if abs(lean) < 1e-3 or abs(lean) > 0.999:
            return None
        slope = -lean/math.sqrt(1 - lean*lean)
    else:
        slope = 0.0
    height = (points - middle) @ axis
    # flat = centre + ways/|ways| * (radius + slope*height), with the sign of the normals unknown.
    ways = ways/np.maximum(np.linalg.norm(ways, axis=1), 1e-12)[:, None]
    best = None
    for sign in (1, -1):
        k = slope*sign if kind == "cone" else 0.0
        rows = np.concatenate([np.column_stack([np.ones(len(flat)), np.zeros(len(flat)), sign*ways[:, 0]]),
                               np.column_stack([np.zeros(len(flat)), np.ones(len(flat)), sign*ways[:, 1]])])
        wanted = np.concatenate([flat[:, 0] - sign*ways[:, 0]*k*height, flat[:, 1] - sign*ways[:, 1]*k*height])
        x, *_ = np.linalg.lstsq(rows, wanted, rcond=None)
        if x[2] > 0:
            off = np.abs(rows @ x - wanted).mean()
            if best is None or off < best[0]:
                best = off, Fitted(kind, middle + x[0]*u + x[1]*v, axis, float(x[2]), k)
    return best[1] if best else None


def fit(kind, points, normals, noise=0.0):
    """``kind`` fitted to the points, ignoring stray ones, or None when it makes no sense."""
    from scipy.optimize import least_squares
    guess = _start(kind, points, normals)
    if guess is None or not np.isfinite(guess.point).all():
        return None
    size = float(np.linalg.norm(np.ptp(points, axis=0))) or 1.0
    if kind == "plane":
        u, v = _basis(guess.axis)
        build = lambda x: Fitted("plane", guess.point + size*x[2]*guess.axis, _unit(guess.axis + x[0]*u + x[1]*v))
        start = np.zeros(3)
    elif kind == "sphere":
        build = lambda x: Fitted("sphere", guess.point + size*x[:3], radius=guess.radius + size*x[3])
        start = np.zeros(4)
    else:
        u, v = _basis(guess.axis)
        def build(x):
            return Fitted(kind, guess.point + size*(x[2]*u + x[3]*v), _unit(guess.axis + x[0]*u + x[1]*v), guess.radius + size*x[4],
                          guess.slope + x[5] if kind == "cone" else 0.0)
        start = np.zeros(6 if kind == "cone" else 5)
    if len(points) < len(start):
        return None
    try:
        found = least_squares(lambda x: build(x).distance(points)/size, start, loss="soft_l1", f_scale=max(noise/size, 1e-6), max_nfev=60)
    except (ValueError, np.linalg.LinAlgError):
        return None
    result = build(found.x)
    return result if result.radius is None or 0 < result.radius < 1e4*size else None


def _unit(v):
    return v/np.linalg.norm(v)


def continue_surface(mesh, rim, inside, allowed, reach):
    """The surface around an opening, to close it with, or None if it is none of the simple ones.

    ``rim`` are points just outside the opening, ``inside(points)`` tells what belongs to the opening
    itself, ``allowed`` is how far off the surface may be at the rim and ``reach`` how far out to look."""
    from .features import _groups
    from .inner import _point_triangle
    triangles = mesh.triangles.view(np.ndarray)
    low, high = rim.min(axis=0) - reach, rim.max(axis=0) + reach
    near = np.flatnonzero(((triangles.min(axis=1) <= high) & (triangles.max(axis=1) >= low)).all(axis=1))
    if not len(near):
        return None
    index = np.full(len(triangles), -1)
    index[near] = np.arange(len(near))
    pairs = mesh.face_adjacency
    both = (index[pairs] >= 0).all(axis=1) & (mesh.face_adjacency_angles < math.radians(20))
    label = _groups(len(near), *index[pairs[both]].T)
    # The smooth stretch of surface that most of the rim lies on.
    some = rim[np.linspace(0, len(rim), min(len(rim), 24), endpoint=False).astype(int)]
    owner = []
    for point in some:
        off = _point_triangle(np.repeat(point[None], len(near), axis=0), triangles[near])
        owner.append(label[int(np.argmin(off))])
    kinds, counts = np.unique(owner, return_counts=True)
    chosen = near[label == kinds[np.argmax(counts)]]
    corners = triangles[chosen].reshape(-1, 3)
    normals = np.repeat(mesh.face_normals[chosen], 3, axis=0)
    keep = ~inside(corners)
    corners, normals = corners[keep], normals[keep]
    corners, first = np.unique(corners.round(9), axis=0, return_index=True)
    normals = normals[first]
    if len(corners) < 6:
        return None
    middles = mesh.triangles_center[chosen]
    for kind in ("cylinder", "sphere", "cone"):
        surface = fit(kind, corners, normals, noise=allowed/4)
        if surface is None:
            continue
        # A curved surface made of flat triangles lies this far inside the true one.
        facets = float(np.percentile(np.abs(surface.distance(middles)), 90))
        off = np.abs(surface.distance(rim))
        if np.median(np.abs(surface.distance(corners))) <= allowed and off.max() <= allowed + 1.5*facets and facets < 0.5*reach:
            return surface
    return None
