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


def fit(kind, points, normals, noise=0.0, settled=1e-9):
    """``kind`` fitted to the points, ignoring stray ones, or None when it makes no sense. It stops
    when a step improves the fit by less than the share ``settled``."""
    guess = _start(kind, points, normals)
    if guess is None or not np.isfinite(guess.point).all():
        return None
    size = float(np.linalg.norm(np.ptp(points, axis=0))) or 1.0
    if len(points) < {"plane": 3, "sphere": 4, "cylinder": 5, "cone": 6}[kind]:
        return None
    # Gauss-Newton with damping; points far off count less and less (the "soft L1" loss).
    scale, damping, result = max(noise, 1e-6*size), 1e-4, guess
    cost = lambda off: float(np.sqrt(1 + (off/scale)**2).sum())
    off, build = result.distance(points), None
    now = cost(off)
    for _ in range(60):
        if build is None:
            rows, build = _change(result, points, size)
            weight = 1/np.sqrt(1 + (off/scale)**2)
            square, slope = (rows*weight[:, None]).T @ rows, rows.T @ (weight*off)
        try:
            step = np.linalg.solve(square + damping*np.diag(np.diag(square) + 1e-12), -slope)
        except np.linalg.LinAlgError:
            return None
        tried = build(step)
        after = tried.distance(points)
        new = cost(after)
        if not new < now:
            damping *= 10
            if damping > 1e6:
                break
            continue
        done = now - new < settled*now
        result, off, now, damping, build = tried, after, new, max(damping/10, 1e-9), None
        if done:
            break
    return result if result.radius is None or 0 < result.radius < 1e4*size else None


def _change(s, points, size):
    """(how each point's distance to the surface changes with its parameters, surface for a step of them)."""
    if s.kind == "sphere":
        away = points - s.point
        away = away/np.maximum(np.linalg.norm(away, axis=1), 1e-12)[:, None]
        rows = np.column_stack([-away, -np.ones(len(points))])*size
        return rows, lambda x: Fitted("sphere", s.point + size*x[:3], radius=s.radius + size*x[3])
    # Turned about the middle of the points, so that turning and shifting stay apart.
    u, v = _basis(s.axis)
    point = s.point + ((points.mean(axis=0) - s.point) @ s.axis)*s.axis if s.kind == "cylinder" else s.point
    away = points - point
    if s.kind == "plane":
        rows = np.column_stack([away @ u, away @ v, np.full(len(points), -size)])
        return rows, lambda x: Fitted("plane", point + size*x[2]*s.axis, _unit(s.axis + x[0]*u + x[1]*v))
    height = away @ s.axis
    out = away - height[:, None]*s.axis
    reach = np.maximum(np.linalg.norm(out, axis=1), 1e-12)
    ou, ov = out @ u/reach, out @ v/reach
    if s.kind == "cylinder":
        rows = np.column_stack([-height*ou, -height*ov, -size*ou, -size*ov, np.full(len(points), -size)])
    else:
        k, long = s.slope, math.hypot(1, s.slope)
        au, av = away @ u, away @ v
        rows = np.column_stack([-height*ou - k*au, -height*ov - k*av, -size*ou, -size*ov, np.full(len(points), -size),
                                -height - (reach - s.radius - k*height)*k/long**2])/long
    return rows, lambda x: Fitted(s.kind, point + size*(x[2]*u + x[3]*v), _unit(s.axis + x[0]*u + x[1]*v), s.radius + size*x[4],
                                  s.slope + x[5] if s.kind == "cone" else 0.0)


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


# ---- measuring a cloud of points

def _slopes(surface, points):
    """Unit normals of a fitted surface at the points nearest to ``points``, pointing away from its middle."""
    if surface.kind == "plane":
        return np.broadcast_to(surface.axis, points.shape)
    away = points - surface.point
    if surface.kind != "sphere":
        away = away - (away @ surface.axis)[:, None]*surface.axis
        if surface.kind == "cone":
            away = away/np.maximum(np.linalg.norm(away, axis=1), 1e-12)[:, None] - surface.slope*surface.axis
    return away/np.maximum(np.linalg.norm(away, axis=1), 1e-12)[:, None]


def _guesses(points, normals, tree, rng, size, axes, count):
    """Planes, cylinders and spheres through a few neighbouring points. ``axes`` are directions
    that cylinders are likely to have, such as those of the flat faces found so far."""
    seeds = rng.integers(0, len(points), count)
    near = tree.query(points[seeds], size, workers=-1)[1]
    other = near[np.arange(count), rng.integers(near.shape[1]//3, near.shape[1], count)]
    p, n, q, m = points[seeds], normals[seeds], points[other], normals[other]
    found = [Fitted("plane", a, b) for a, b in zip(p[::3], n[::3])]
    axis = np.cross(n, m)
    turn = np.linalg.norm(axis, axis=1)
    reach = float(np.linalg.norm(np.ptp(points, axis=0)))
    for k in np.flatnonzero(turn > 0.12):
        a = axis[k]/turn[k]
        gap = q[k] - p[k]
        across = gap - (gap @ a)*a
        # p - r*n and q - r*m meet on the axis (in the plane across it).
        change = n[k] - m[k]
        r = -(across @ change)/max(change @ change, 1e-12)
        if 0 < abs(r) < reach:
            found.append(Fitted("cylinder", p[k] + r*n[k], a, abs(float(r))))
    third = points[near[np.arange(count), rng.integers(near.shape[1]//3, near.shape[1], count)]]
    for a in axes:  # seen along a known axis, three points give a circle
        u, v = _basis(a)
        (x0, y0), (x1, y1), (x2, y2) = ((w @ u, w @ v) for w in (p, q, third))
        x1, y1, x2, y2 = x1 - x0, y1 - y0, x2 - x0, y2 - y0
        cross = 2*(x1*y2 - x2*y1)
        with np.errstate(divide="ignore", invalid="ignore"):
            cx = (y2*(x1*x1 + y1*y1) - y1*(x2*x2 + y2*y2))/cross
            cy = (x1*(x2*x2 + y2*y2) - x2*(x1*x1 + y1*y1))/cross
            r = np.hypot(cx, cy)
            facing = np.abs(cx*(n @ u) + cy*(n @ v))/r
        for k in np.flatnonzero(np.isfinite(r) & (r < reach) & (facing > 0.9)):
            found.append(Fitted("cylinder", p[k] + cx[k]*u + cy[k]*v, a, float(r[k])))
    bend = n - m
    r = -((q - p)*bend).sum(axis=1)/np.maximum((bend*bend).sum(axis=1), 1e-12)
    for k in np.flatnonzero((np.linalg.norm(bend, axis=1) > 0.15) & (np.abs(r) < reach) & (r != 0)):
        if np.linalg.norm((p[k] + r[k]*n[k]) - (q[k] + r[k]*m[k])) < 0.1*abs(r[k]):
            found.append(Fitted("sphere", p[k] + r[k]*n[k], radius=abs(float(r[k]))))
    return found


def _score(surface, points, normals, allowed, turn=0.94):
    return (np.abs(surface.distance(points)) < allowed) & (np.abs((_slopes(surface, points)*normals).sum(axis=1)) > turn)


def _counts(surfaces, points, normals, allowed, turn=0.94):
    """How many points lie on each of many planes, cylinders and spheres, all at once."""
    middle = points.mean(axis=0)
    x = points - middle
    p = np.array([s.point for s in surfaces]) - middle
    a = np.array([np.zeros(3) if s.kind == "sphere" else s.axis for s in surfaces])
    flat = np.array([s.kind == "plane" for s in surfaces])
    r = np.array([s.radius or 0.0 for s in surfaces])
    height, lean = x @ a.T - (p*a).sum(axis=1), normals @ a.T
    away = np.sqrt(np.maximum((x*x).sum(axis=1)[:, None] - 2*x @ p.T + (p*p).sum(axis=1) - height**2, 1e-24))
    facing = ((normals*x).sum(axis=1)[:, None] - normals @ p.T - height*lean)/away
    off, facing = np.where(flat, height, away - r), np.where(flat, lean, facing)
    return ((np.abs(off) < allowed) & (np.abs(facing) > turn)).sum(axis=0)


def smoothed(points, normals, count=24):
    """Normals averaged with those of neighbours that point about the same way, so edges stay sharp."""
    from scipy.spatial import cKDTree
    near = cKDTree(points).query(points, min(count, len(points)), workers=-1)[1]
    for _ in range(2):
        around = normals[near]
        same = np.einsum("nkj,nj->nk", around, normals) > 0.85
        normals = np.einsum("nkj,nk->nj", around, same)
        normals = normals/np.maximum(np.linalg.norm(normals, axis=1), 1e-12)[:, None]
    return normals


def find_shapes(points, normals, noise, spacing, most=60):
    """The planes, cylinders and spheres a cloud is made of, largest first: (Fitted, indices of
    its points). What fits none of them is left out."""
    from scipy.spatial import cKDTree
    from .scan import clusters
    rng = np.random.default_rng(5)
    chosen = np.arange(len(points)) if len(points) <= 50_000 else np.sort(rng.choice(len(points), 50_000, replace=False))
    spacing = spacing*math.sqrt(len(points)/len(chosen))
    points, normals = np.asarray(points)[chosen], smoothed(np.asarray(points)[chosen], np.asarray(normals)[chosen])
    allowed, least = max(3*noise, 0.02*spacing), max(50, len(points)//500)
    found, axes = [], []

    def largest(pool, tries):
        """The best shape among some of the points, and what is left of them."""
        some = pool[rng.choice(len(pool), min(len(pool), 4000), replace=False)]
        tree = cKDTree(points[pool])
        guesses = [g for size in (60, 400, 2500) if size < 2*len(pool) or size == 60
                   for g in _guesses(points[pool], normals[pool], tree, rng, min(len(pool), size), axes, 120)]
        if len(pool) < 3000:  # perhaps it is all one shape
            guesses += [g for g in (fit(kind, points[some], normals[some], noise) for kind in ("cylinder", "sphere")) if g]
        counts = _counts(guesses, points[some], normals[some], 1.5*allowed)
        # The best by number of points, and the most complete circles for their size.
        radii, best = np.array([g.radius or np.inf for g in guesses]), None
        for k in dict.fromkeys([*np.argsort(-counts)[:tries], *np.argsort(-counts/(radii + 4*spacing))[:tries]]):
            surface, own = guesses[k], None
            for loose in (3, 2, 1, 1):  # a rough guess first has to find the rest of its points
                own = pool[_score(surface, points[pool], normals[pool], loose*allowed)]
                if len(own) < least or best is not None and len(own) < (0.7 if loose == 1 else 0.5)*best[0]:
                    own = None
                    break
                if best is not None and loose == 3 and surface.kind == best[1].kind and np.isin(own[::7], best[2]).mean() > 0.8:
                    own = None  # the same shape again
                    break
                own = own[clusters(points[own], 5*spacing) == 0]
                sample = own[:: max(1, len(own)//(500 if loose > 1 else 2000))]
                better = fit(surface.kind, points[sample], normals[sample], max(noise, 1e-3*spacing), 1e-3 if loose > 1 else 1e-6)
                if better is None or len(own) < least:
                    break
                surface = better
            if own is None or len(own) < least:
                continue
            if surface.radius and surface.radius > 3*np.linalg.norm(np.ptp(points[own], axis=0)):
                continue  # a sliver of something huge measures nothing
            # A plane explains nearly as much as the huge cylinder next to it.
            worth = len(own)*(1.1 if surface.kind == "plane" else 1.0 if surface.kind == "cylinder" else 0.95)
            if best is None or worth > best[0]:
                best = worth, surface, own
        if best is None:
            return None, pool
        _, surface, own = best
        around = pool[_score(surface, points[pool], normals[pool], 1.7*allowed, 0.8)]
        close = cKDTree(points[own]).query(points[around], distance_upper_bound=4*spacing)[0]
        if surface.axis is not None and all(abs(surface.axis @ a) < 0.999 for a in axes) and len(axes) < 6:
            axes.append(surface.axis)
        return (surface, chosen[own]), np.setdiff1d(pool, np.union1d(own, around[np.isfinite(close)]))

    # Without its large faces the rest falls apart into islands, such as single holes.
    pools = [np.arange(len(points))]
    while pools and len(found) < most:
        pool = pools.pop(int(np.argmax([len(p) for p in pools])))
        for tries in (3, 8, 8):
            shape, rest = largest(pool, tries)
            if shape is not None:
                found.append(shape)
                if len(rest) > least:
                    label = clusters(points[rest], 2.5*spacing)
                    pools += [rest[label == k] for k in np.flatnonzero(np.bincount(label) > least)]
                break
    found.sort(key=lambda f: -len(f[1]))
    return found


def _arc(surface, points):
    """How much of the circle around its axis a cylinder's points cover, in degrees."""
    u, v = _basis(surface.axis)
    around = points - surface.point
    angles = np.sort(np.arctan2(around @ v, around @ u))
    return 360 - math.degrees(max(np.diff(angles).max(initial=0), angles[0] + math.tau - angles[-1]))


def _snapped(axis):
    """(axis with its largest part positive, name if it is within half a degree of X, Y or Z)."""
    axis = axis*np.sign(axis[np.argmax(np.abs(axis))])
    k = int(np.argmax(np.abs(axis)))
    return axis, "xyz"[k] if abs(axis[k]) > math.cos(math.radians(0.5)) else None


def describe_shapes(shapes, points, normals, spacing):
    """Measurements of find_shapes' result, and the distances between parallel planes."""
    items, planes, counts = [], [], {}
    for surface, own in shapes:
        kind, p = surface.kind, points[own]
        if kind == "cylinder" and _arc(surface, p) < 20:
            continue  # too little of the circle to tell its size
        name = {"plane": "flat", "cylinder": "round", "sphere": "ball"}[kind]
        counts[name] = counts.get(name, 0) + 1
        entry = {"name": f"{name}{counts[name]}", "kind": kind}
        facing = float((_slopes(surface, p)*normals[own]).sum(axis=1).mean())
        if kind == "plane":
            way = surface.axis*np.sign(facing or 1)
            height = float(surface.point @ way)
            k = int(np.argmax(np.abs(way)))
            entry |= {"normal": (np.round(way, 4) + 0.0).tolist(), "offset": round(height, 3)}
            if abs(way[k]) > math.cos(math.radians(0.5)):
                entry["on"] = f"{'xyz'[k]} = {height*np.sign(way[k]):.2f}"
            planes.append((entry["name"], way, height, p))
        else:
            entry |= {"diameter": round(2*float(surface.radius), 3), "seen_as": "outside" if facing > 0 else "hole"}
            if kind == "cylinder":
                axis, along = _snapped(surface.axis)
                t = (p - surface.point) @ axis
                low, high = np.percentile(t, [0.5, 99.5])
                entry |= {"axis": along or (np.round(axis, 4) + 0.0).tolist(), "center": (surface.point + axis*(low + high)/2).round(3).tolist(),
                          "height": round(float(high - low), 3), "arc_degrees": round(_arc(surface, p))}
            else:
                entry["center"] = surface.point.round(3).tolist()
        entry |= {"off_by": round(float(np.sqrt(np.mean(np.clip(surface.distance(p), -1e9, 1e9)**2))), 4), "points": len(own),
                  "bounds": [p.min(axis=0).round(2).tolist(), p.max(axis=0).round(2).tolist()]}
        items.append(entry)
    gaps = []
    for i, (first, way, height, p) in enumerate(planes):
        for second, other, far, q in planes[i + 1:]:
            if abs(way @ other) > math.cos(math.radians(1)):
                gap = abs(height - far*np.sign(way @ other))
                if gap > 3*spacing/4:
                    # Measured between the planes at the middle of both.
                    middle = (p.mean(axis=0) + q.mean(axis=0))/2
                    gap = abs((height - middle @ way) - (far*np.sign(way @ other) - middle @ (other*np.sign(way @ other))))
                    gaps.append({"between": [first, second], "distance": round(float(gap), 3)})
    return items, gaps
