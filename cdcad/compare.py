"""How far a model is from a scan, or from another model: alignment and deviation."""
import numpy as np

from ._common import CADError


def sampled(mesh, count, seed=0):
    """(points, normals, face of each) spread evenly over a surface."""
    triangles, areas = np.asarray(mesh.triangles), np.asarray(mesh.area_faces)
    rng = np.random.default_rng(seed)
    share = (np.arange(count) + rng.random(count))/count*areas.sum()
    face = np.minimum(np.searchsorted(np.cumsum(areas), share), len(areas) - 1)
    r1, r2 = rng.random((2, count))
    flip = r1 + r2 > 1
    r1, r2 = np.where(flip, 1 - r1, r1)[:, None], np.where(flip, 1 - r2, r2)[:, None]
    a, b, c = triangles[face].transpose(1, 0, 2)
    return a + r1*(b - a) + r2*(c - a), np.asarray(mesh.face_normals)[face], face


class Surface:
    """Exact distances to a mesh, positive outside it."""

    def __init__(self, mesh):
        from scipy.spatial import cKDTree
        from .inner import Surface as Spread
        self.triangles, self.normals = np.asarray(mesh.triangles), np.asarray(mesh.face_normals)
        self.step = float(np.sqrt(mesh.area/150_000))
        spread, self.owner = Spread._spread(self.triangles, self.step)
        self.tree = cKDTree(spread)

    def nearest(self, points):
        """(signed distance, normal of the surface there) for each point."""
        parts = [self._nearest(points[k:k + 50_000]) for k in range(0, len(points), 50_000)]
        return np.concatenate([p[0] for p in parts]), np.concatenate([p[1] for p in parts])

    def _nearest(self, points):
        from .inner import _point_triangle
        count = len(points)
        _, index = self.tree.query(points, min(4, len(self.owner)), workers=-1)
        first = self.owner[index.reshape(count, -1)]
        upper = _point_triangle(np.repeat(points, first.shape[1], axis=0), self.triangles[first.ravel()]).reshape(first.shape).min(axis=1)
        # The points of a triangle lie in rows one step apart, so no place on it is further than
        # hypot(1, 1/2) steps from one. Whatever triangle is nearer has a point in the ball. Far away
        # the ball would hold thousands, for nothing.
        balls = self.tree.query_ball_point(points, np.minimum(upper, 40*self.step) + 1.12*self.step, workers=-1, return_sorted=False)
        sizes = np.fromiter((len(b) for b in balls), dtype=np.int64, count=count)
        which = np.concatenate([np.repeat(np.arange(count), sizes), np.repeat(np.arange(count), first.shape[1])])
        faces = np.concatenate([self.owner[np.concatenate([np.asarray(b, dtype=np.int64) for b in balls])] if sizes.sum() else np.zeros(0, dtype=np.int64),
                                first.ravel()])
        pairs = np.unique(which*len(self.triangles) + faces)
        which, faces = np.divmod(pairs, len(self.triangles))
        off = _point_triangle(points[which], self.triangles[faces])
        starts = np.flatnonzero(np.diff(which, prepend=-1))
        least = np.minimum.reduceat(off, starts)
        # At an edge several faces are equally near; the one that faces the point most tells the side.
        height = ((points[which] - self.triangles[faces, 0])*self.normals[faces]).sum(axis=1)
        tie = off <= least[which]*(1 + 1e-6) + 1e-9
        lead = np.lexsort((-np.where(tie, np.abs(height), -1), which))[starts]
        side = np.where(height[lead] < 0, -1, 1)
        return least*side, self.normals[faces[lead]]


def _step(points, targets, normals, weight):
    """The small rigid motion that brings the points closest to the planes at their targets."""
    middle = points.mean(axis=0)
    rows = np.column_stack([np.cross(points - middle, normals), normals])
    gap = ((targets - points)*normals).sum(axis=1)
    square = (rows*weight[:, None]).T @ rows
    x = np.linalg.solve(square + 1e-9*np.trace(square)*np.eye(6), rows.T @ (weight*gap))
    from scipy.spatial.transform import Rotation
    move = np.eye(4)
    move[:3, :3] = Rotation.from_rotvec(x[:3]).as_matrix()
    move[:3, 3] = middle + x[3:] - move[:3, :3] @ middle
    return move


def _moved(points, matrix):
    return points @ matrix[:3, :3].T + matrix[:3, 3]


def align(points, mesh, spread=0.0):
    """4 x 4 matrix that lays the points on the mesh. It tries where they are now and all ways round
    that swap the main axes, and ignores the worst tenth of the points: strays and missing parts."""
    from scipy.spatial import cKDTree
    rng = np.random.default_rng(2)
    some = points[rng.choice(len(points), min(len(points), 3000), replace=False)]
    model, normals, _ = sampled(mesh, 40_000, seed=2)
    tree = cKDTree(model)

    def improve(matrix, sample, rounds, keep=0.9):
        for _ in range(rounds):
            now = _moved(sample, matrix)
            off, index = tree.query(now, workers=-1)
            good = off <= np.quantile(off, keep)
            scale = max(float(np.median(off[good])), 1e-9)
            step = _step(now[good], model[index[good]], normals[index[good]], 1/(1 + (off[good]/(3*scale))**2))
            matrix = step @ matrix
            if np.abs(step - np.eye(4)).max() < 1e-7:
                break
        off = np.sort(tree.query(_moved(sample, matrix), workers=-1)[0])
        return float(off[:int(0.9*len(off))].mean()), matrix

    def frame(cloud):
        middle = (cloud.max(axis=0) + cloud.min(axis=0))/2
        return cloud.mean(axis=0), middle, np.linalg.svd(cloud - cloud.mean(axis=0), full_matrices=False)[2]
    (centre, box, axes), (centre2, box2, axes2) = frame(some), frame(model)
    starts = [np.eye(4)]
    orders = [np.eye(3)[list(p)] for p in ((0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0))]
    for order in orders:
        for signs in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            for mine, theirs, a, b in ((axes, axes2, centre, centre2), (np.eye(3), np.eye(3), box, box2)):
                turn = np.diag([*signs, 1.0]) @ order
                turn[2] *= np.sign(np.linalg.det(turn)*np.linalg.det(mine)*np.linalg.det(theirs))
                matrix = np.eye(4)
                matrix[:3, :3] = theirs.T @ turn @ mine
                matrix[:3, 3] = b - matrix[:3, :3] @ a
                starts.append(matrix)
    few = some[:400]
    rough = sorted((improve(m, few, 6) for m in starts), key=lambda r: r[0])[:5]
    close = sorted((improve(m, some, 30) for _, m in rough), key=lambda r: r[0])
    matrix, surface = close[0][1], Surface(mesh)
    for _ in range(25):  # the last bit against the surface itself, not points on it
        now = _moved(some, matrix)
        off, normal = surface.nearest(now)
        size = np.abs(off)
        good = size <= np.quantile(size, 0.9)
        scale = max(float(np.median(size[good])), spread, 1e-9)
        step = _step(now[good], now[good] - off[good, None]*normal[good], normal[good], 1/(1 + (off[good]/(2*scale))**2))
        matrix = step @ matrix
        if np.abs(step - np.eye(4)).max() < 1e-8:
            break
    return matrix


def _places(points, chosen, reach):
    """How many separate places, of at least 15 points, the chosen points form."""
    from .scan import clusters
    if chosen.sum() < 15:
        return 0
    return (np.bincount(clusters(points[chosen], reach)) >= 15).sum()


def deviation(mesh, reference, kind, within, aligned=False):
    """Report on the distance between a model and reference points (mm). ``reference`` is a scan's
    cloud ("points") or another mesh ("mesh"); with a mesh the model is also compared with it the
    other way round, so that nothing extra goes unnoticed."""
    if kind == "mesh":
        points = sampled(reference, 60_000, seed=1)[0]
    else:
        points = reference.points
        if len(points) > 100_000:
            points = points[np.random.default_rng(1).choice(len(points), 100_000, replace=False)]
    report = {}
    if aligned:
        matrix = align(points, mesh)
        points = _moved(points, matrix)
        report["aligned_by"] = (np.round(matrix, 6) + 0.0).tolist()
    off, _ = Surface(mesh).nearest(points)
    where = points
    from scipy.spatial import cKDTree
    from .scan import clusters
    own = sampled(mesh, 20_000, seed=3)[0]
    if kind == "mesh":
        moved = reference.copy()
        if aligned:
            moved.apply_transform(matrix)
        extra = -Surface(moved).nearest(own)[0]
        report["percent_within"] = round(100*min(float((np.abs(off) <= within).mean()), float((np.abs(extra) <= within).mean())), 2)
        off, where = np.concatenate([off, extra]), np.concatenate([points, own])
    else:
        gap = cKDTree(points).query(own, workers=-1)[0]
        typical = float(np.median(cKDTree(points).query(points[:: max(1, len(points)//5000)], 2)[0][:, 1]))
        report["percent_within"] = round(100*float((np.abs(off) <= within).mean()), 2)
        report["percent_not_scanned"] = round(100*float((gap > within + 4*typical).mean()), 1)
    size = np.abs(off)
    patch = np.zeros(len(size), dtype=bool)
    if kind == "points":
        # Noise is off to both sides. Where a whole neighbourhood is off to one side the shape differs,
        # however small its share of the part.
        near = cKDTree(points).query(points, min(30, len(points)), workers=-1)[1]
        together = np.median(off[near], axis=1)
        patch = np.abs(together) > within
        report["places_off"] = int(_places(points, patch, 4*typical))
        bare = own[gap > within + 4*typical]
        if report["percent_not_scanned"] > 0.5:
            label = clusters(bare, 0.03*float(np.linalg.norm(mesh.extents)))
            report["not_scanned"] = [{"percent": round(100*float((label == k).sum())/len(own), 1), "at": (np.median(bare[label == k], axis=0).round(3) + 0.0).tolist()}
                                     for k in range(min(6, int(label.max()) + 1)) if (label == k).sum() > 0.003*len(own)]
    report |= {"median": round(float(np.median(size)), 4), "p95": round(float(np.quantile(size, 0.95)), 4), "largest": round(float(size.max()), 4),
               "bias": round(float(np.median(off)), 4)}
    places, room = [], 0.08*float(np.linalg.norm(mesh.extents))
    # Places that are off as a whole come before single stray points.
    for k in np.lexsort((-size, ~patch))[:20_000]:
        if size[k] <= within or len(places) == 8:
            break
        if all(np.linalg.norm(where[k] - where[j]) > room for j in places):
            places.append(k)
    if places:
        report["worst"] = [{"off": round(float(off[k]), 4), "at": (np.round(where[k], 3) + 0.0).tolist()} for k in places]
    return report


def read_reference(path, part=None):
    """(what to compare with, "mesh" or "points") from a model file or a scan, in mm."""
    from pathlib import Path
    from .mesh import load_mesh
    from .scan import MESH_SCANS, POINT_INPUTS, read
    path = Path(path)
    if not path.is_file():
        raise CADError(f"No such file: {path}")
    suffix = path.suffix.lower()
    if suffix in POINT_INPUTS and suffix != ".ply":
        return read(path)[0], "points"
    if suffix == ".ply":
        cloud, kind = read(path)
        if kind == "points":
            return cloud, kind
    try:
        return load_mesh(path, part), "mesh"
    except CADError:
        if suffix not in MESH_SCANS:
            raise
        return read(path)[0], "points"
