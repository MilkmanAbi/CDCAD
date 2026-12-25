"""From a 3D scan to something to model with: points in, a clean and closed solid out.

A scan is points on the surface of whatever the scanner saw: the part, the table, bits of the room.
``Cloud`` holds them with their normals; ``clean`` takes away the table and the strays and sets the
part upright; ``rebuild`` makes a closed solid by solving Poisson's equation on a grid (Kazhdan,
Bolitho and Hoppe, 2006), which averages noise out and closes gaps smoothly. What it had to invent
where nothing was scanned is measured and reported.
"""
import math
import struct
from pathlib import Path

import numpy as np

from ._common import CADError

POINT_INPUTS = {".ply", ".xyz", ".pts", ".txt", ".csv", ".asc", ".pcd", ".las", ".laz", ".e57"}
MESH_SCANS = {".ply", ".obj", ".stl", ".glb", ".gltf", ".off", ".3mf"}
MOST_POINTS = 150_000


class Cloud:
    """``points`` and, where known, their outward ``normals``."""

    def __init__(self, points, normals=None):
        self.points, self.normals = np.asarray(points, dtype=float), normals

    def __len__(self):
        return len(self.points)

    def take(self, which):
        return Cloud(self.points[which], None if self.normals is None else self.normals[which])

    def moved(self, matrix):
        turn = matrix[:3, :3]
        return Cloud(self.points @ turn.T + matrix[:3, 3], None if self.normals is None else self.normals @ (turn/np.cbrt(np.linalg.det(turn))).T)


# ---- reading

def read(path):
    """(Cloud in the file's own numbers, what the file is: "points" or "mesh")."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in POINT_INPUTS | MESH_SCANS:
        raise CADError(f"{path.name} is not a scan CDCAD reads", hint="PLY, XYZ, PTS, CSV, PCD, LAS, or a mesh: OBJ, STL, GLB, PLY, 3MF")
    if not path.is_file():
        raise CADError(f"Scan not found: {path}")
    kind = "points"
    if suffix == ".pcd":
        cloud = _pcd(path.read_bytes(), path.name)
    elif suffix in (".las", ".laz"):
        cloud = _las(path)
    elif suffix == ".e57":
        cloud = _e57(path)
    elif suffix in MESH_SCANS:
        cloud, kind = _mesh(path)
    else:
        cloud = _text(path)
    good = np.isfinite(cloud.points).all(axis=1)
    if cloud.normals is not None:
        length = np.linalg.norm(cloud.normals, axis=1)
        if (length[good] > 0.5).mean() > 0.99:
            good &= length > 0.5
            cloud.normals = cloud.normals/np.maximum(length, 1e-12)[:, None]
        else:
            cloud.normals = None
    cloud = cloud.take(good)
    if len(cloud) < 100:
        raise CADError(f"{path.name} has only {len(cloud)} usable points", hint="a scan needs hundreds at the least, better tens of thousands")
    return cloud, kind


def _text(path):
    rows, width = [], None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        words = line.replace(",", " ").replace(";", " ").split()
        try:
            values = [float(w) for w in words]
        except ValueError:
            continue  # a heading
        if len(values) < 3:
            continue  # the number of points
        width = width or len(values)
        if len(values) == width:
            rows.append(values)
    table = np.array(rows, dtype=float).reshape(-1, width or 3)
    normals = None
    if table.shape[1] in (6, 9, 10):  # x y z nx ny nz, or colours in the same place
        for first in (3, table.shape[1] - 3):
            tail = table[:, first:first + 3]
            if len(tail) and np.abs(np.linalg.norm(tail, axis=1) - 1).max() < 0.02:
                normals = tail
    return Cloud(table[:, :3], normals)


def _pcd(data, name):
    """Point Cloud Library files: ascii, binary and binary_compressed."""
    head, at = {}, 0
    while "DATA" not in head:
        end = data.find(b"\n", at)
        if end < 0:
            raise CADError(f"{name} is not a PCD file")
        words = data[at:end].decode("ascii", "replace").split()
        at = end + 1
        if words and words[0][0] != "#":
            head[words[0]] = words[1:]
    fields, sizes, types = head["FIELDS"], [int(v) for v in head["SIZE"]], head["TYPE"]
    counts = [int(v) for v in head.get("COUNT", ["1"]*len(fields))]
    number = int(head["POINTS"][0])
    code = {("F", 4): "<f4", ("F", 8): "<f8", ("U", 1): "u1", ("U", 2): "<u2", ("U", 4): "<u4", ("I", 1): "i1", ("I", 2): "<i2", ("I", 4): "<i4"}
    columns = {}
    if head["DATA"][0] == "ascii":
        table = np.array([[float(w) for w in line.split()] for line in data[at:].decode("ascii", "replace").splitlines() if line.strip()])
        start = 0
        for field, count in zip(fields, counts):
            columns[field] = table[:, start]
            start += count
    else:
        kinds = [(f"{f}{i}", code[t, s], (c,)) for i, (f, t, s, c) in enumerate(zip(fields, types, sizes, counts))]
        if head["DATA"][0] == "binary":
            table = np.frombuffer(data, np.dtype(kinds), number, at)
            columns = {f: table[f"{f}{i}"][:, 0] for i, f in enumerate(fields)}
        else:
            packed, full = struct.unpack_from("<II", data, at)
            body, start = _lzf(data[at + 8:at + 8 + packed], full), 0
            for field, (_, kind, (count,)) in zip(fields, kinds):  # one field after the other
                columns[field] = np.frombuffer(body, kind, number*count, start)[::count]
                start += np.dtype(kind).itemsize*number*count
    pick = lambda names: np.column_stack([columns[n] for n in names]).astype(float) if all(n in columns for n in names) else None
    points = pick("xyz")
    if points is None:
        raise CADError(f"{name} has no x, y and z")
    return Cloud(points, pick(("normal_x", "normal_y", "normal_z")))


def _lzf(data, full):
    """LibLZF decompression, which PCD files use."""
    out, i = bytearray(), 0
    while i < len(data):
        control = data[i]
        i += 1
        if control < 32:
            out += data[i:i + control + 1]
            i += control + 1
        else:
            length = control >> 5
            if length == 7:
                length += data[i]
                i += 1
            back = ((control & 31) << 8) + data[i] + 1
            i += 1
            for _ in range(length + 2) if back < length + 2 else ():
                out.append(out[-back])
            if back >= length + 2:
                start = len(out) - back
                out += out[start:start + length + 2]
    if len(out) != full:
        raise CADError("The compressed PCD data is damaged")
    return bytes(out)


def _las(path):
    try:
        import laspy
    except ImportError as exc:
        raise CADError("Reading LAS needs the laspy package", hint='pip install "cdcad[scan]", or export PLY or XYZ from the scanner app') from exc
    try:
        return Cloud(np.asarray(laspy.read(str(path)).xyz))
    except Exception as exc:  # noqa: BLE001  laspy raises many kinds, also when a LAZ decompressor is missing
        raise CADError(f"Cannot read {path.name}: {exc}", hint="for .laz also install lazrs, or save it uncompressed as .las") from exc


def _e57(path):
    try:
        import pye57
    except ImportError as exc:
        raise CADError("Reading E57 needs the pye57 package", hint="pip install pye57 (Windows and Linux on x64), or export PLY or XYZ") from exc
    file = pye57.E57(str(path))
    scans = [file.read_scan(i, ignore_missing_fields=True) for i in range(file.scan_count)]
    return Cloud(np.concatenate([np.column_stack([s[f"cartesian{a}"] for a in "XYZ"]) for s in scans]))


def _mesh(path):
    import trimesh
    try:
        loaded = trimesh.load_scene(str(path), process=False)
    except Exception as exc:  # noqa: BLE001  whatever the reader for that format raises
        raise CADError(f"Cannot read {path.name}: {exc}") from exc
    meshes = [g for g in loaded.dump() if isinstance(g, trimesh.Trimesh) and len(g.faces)]
    if not meshes:
        clouds = [g for g in loaded.dump() if hasattr(g, "vertices") and len(g.vertices)]
        if not clouds:
            raise CADError(f"{path.name} holds no points")
        points = np.concatenate([np.asarray(g.vertices) for g in clouds])
        normals = _ply_normals(path, len(points)) if path.suffix.lower() == ".ply" else None
        return Cloud(points, normals), "points"
    mesh = trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0]
    # Evenly over the area, so that dense and coarse patches count the same.
    areas = mesh.area_faces
    count = int(np.clip(3*len(mesh.faces), 20_000, MOST_POINTS))
    face = np.minimum(np.searchsorted(np.cumsum(areas), (np.arange(count) + 0.5)/count*areas.sum()), len(areas) - 1)
    r = np.column_stack([(np.arange(count)*k + 0.5) % 1 for k in (0.7548776662466927, 0.5698402909980532)])
    r = np.where(r.sum(axis=1)[:, None] > 1, 1 - r, r)
    a, b, c = mesh.triangles[face].transpose(1, 0, 2)
    return Cloud(a + r[:, :1]*(b - a) + r[:, 1:]*(c - a), np.array(mesh.face_normals[face])), "mesh"


def _ply_normals(path, count):
    """The normals of a PLY of points, which trimesh leaves out."""
    import trimesh
    with open(path, "rb") as f:
        data = trimesh.exchange.ply.load_ply(f)
    raw = data.get("metadata", {}).get("_ply_raw", {}).get("vertex", {}).get("data")
    try:
        normals = np.column_stack([np.asarray(raw[k]).reshape(-1) for k in ("nx", "ny", "nz")]).astype(float)
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    return normals if len(normals) == count else None


# ---- cleaning

def thinned(cloud, step):
    """One averaged point per cube of size ``step``."""
    cells = np.floor((cloud.points - cloud.points.min(axis=0))/step).astype(np.int64)
    shape = cells.max(axis=0) + 1
    _, index, counts = np.unique(np.ravel_multi_index(cells.T, shape), return_inverse=True, return_counts=True)
    mean = lambda values: np.column_stack([np.bincount(index, values[:, k]) for k in range(3)])/counts[:, None]
    normals = None
    if cloud.normals is not None:
        normals = mean(cloud.normals)
        length = np.linalg.norm(normals, axis=1)
        keep = length > 0.3  # both sides of a thin sheet in one cube say nothing
        return Cloud(mean(cloud.points)[keep], normals[keep]/length[keep, None])
    return Cloud(mean(cloud.points), normals)


def limited(cloud):
    """At most about MOST_POINTS points."""
    if len(cloud) <= MOST_POINTS:
        return cloud
    size = np.ptp(cloud.points, axis=0)
    step = float(np.sqrt((size[0]*size[1] + size[1]*size[2] + size[0]*size[2])/MOST_POINTS)) or 1e-9
    for _ in range(12):
        found = thinned(cloud, step)
        if 0.5*MOST_POINTS <= len(found) <= MOST_POINTS:
            break
        step *= math.sqrt(len(found)/(0.75*MOST_POINTS))
    return found


def spacing_of(points):
    """Typical distance between neighbours."""
    from scipy.spatial import cKDTree
    some = points[::max(1, len(points)//5000)]
    return float(np.median(cKDTree(points).query(some, 2, workers=-1)[0][:, 1])) or 1e-9


def neighbourhoods(points, count=16):
    """(tree, neighbour indices, unsigned normals, how far each point is off its neighbours' plane)."""
    from scipy.spatial import cKDTree
    tree = cKDTree(points)
    near = tree.query(points, count, workers=-1)[1]
    away = points[near] - points[near].mean(axis=1, keepdims=True)
    sizes, ways = np.linalg.eigh(np.einsum("nki,nkj->nij", away, away))
    return tree, near, ways[:, :, 0], np.sqrt(np.maximum(sizes[:, 0], 0)/count)


def without_strays(cloud):
    """Points with neighbours at a normal distance: (cloud, how many were dropped)."""
    from scipy.spatial import cKDTree
    away = cKDTree(cloud.points).query(cloud.points, 9, workers=-1)[0][:, 1:].mean(axis=1)
    middle = np.median(away)
    keep = away <= middle + 6*max(np.median(np.abs(away - middle)), 0.1*middle)
    return cloud.take(keep), int((~keep).sum())


def clusters(points, reach):
    """Label of the clump each point belongs to, largest first; clumps are ``reach`` apart."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    cells = np.floor((points - points.min(axis=0))/reach).astype(np.int64)
    shape = cells.max(axis=0) + 3
    keys, index = np.unique(np.ravel_multi_index((cells + 1).T, shape), return_inverse=True)
    pairs = []
    for step in np.ndindex(3, 3, 3):
        step = np.array(step) - 1
        if tuple(step) > (0, 0, 0):
            other = keys + int(step @ np.array([shape[1]*shape[2], shape[2], 1]))
            at = np.minimum(np.searchsorted(keys, other), len(keys) - 1)
            hit = keys[at] == other
            pairs.append(np.column_stack([np.flatnonzero(hit), at[hit]]))
    pairs = np.concatenate(pairs)
    label = connected_components(coo_matrix((np.ones(len(pairs)), pairs.T), (len(keys), len(keys))), directed=False)[1][index]
    order = np.argsort(-np.bincount(label), kind="stable")
    rank = np.empty(len(order), dtype=int)
    rank[order] = np.arange(len(order))
    return rank[label]


def find_floor(points, noise, spacing, sure=False):
    """(normal towards the part, offset) of the surface the part stands on, or None. A floor is a
    plane that has everything else on one side and reaches out beyond it. When you are ``sure``
    there is one, it is the largest plane with things standing on it, whatever else was scanned."""
    from shapely.geometry import MultiPoint
    from .features import _basis
    rng = np.random.default_rng(1)
    some = points[rng.choice(len(points), min(len(points), 6000), replace=False)]
    allowed = max(3*noise, 0.75*spacing)
    corners = some[rng.integers(0, len(some), (600, 3))]
    normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    length = np.linalg.norm(normals, axis=1)
    normals, corners = normals[length > 0]/length[length > 0, None], corners[length > 0]
    offsets = (normals*corners[:, 0]).sum(axis=1)
    for _ in range(4):  # the largest plane may be a wall or the top of the part
        heights = some @ normals.T - offsets
        scores = (np.abs(heights) < allowed).sum(axis=0)
        if not len(scores) or scores.max() < 0.08*len(some):
            return None
        best = int(np.argmax(scores))
        on = np.abs(points @ normals[best] - offsets[best]) < 2*allowed
        for _ in range(3):
            middle = points[on].mean(axis=0)
            normal = np.linalg.svd(points[on][:: max(1, on.sum()//20000)] - middle, full_matrices=False)[2][2]
            on = np.abs((points - middle) @ normal) < allowed
        heights = (points - middle) @ normal
        clear = np.abs(heights) > 2*allowed
        side = 1 if (heights[clear] > 0).sum() >= (heights[clear] < 0).sum() else -1
        above = clear & (side*heights > 0)
        if sure:
            floor, inside = _footprint(points, on, normal)
            things = [clear & inside & (s*heights > 0) for s in (1, -1)]
            side = 1 if things[0].sum() >= things[1].sum() else -1
            over = things[0] if side == 1 else things[1]
            # A table is bare in places. A face of the part has the rest of the part above it.
            u, v = _basis(normal)
            cell = lambda p: np.floor(np.column_stack([p @ u, p @ v])/(4*spacing)).astype(np.int64) @ (1, 1 << 32)
            bare = ~np.isin(cell(points[on]), cell(points[over]))
            if over.sum() > max(50, 0.002*len(points)) and bare.mean() > 0.2:
                return side*normal, float(side*(middle @ normal))
        elif above.sum() > 50 and (clear & (side*heights < 0)).sum() < 0.02*max(above.sum(), 1):
            u, v = _basis(normal)
            flat = lambda p: MultiPoint(np.column_stack([p @ u, p @ v])[:: max(1, len(p)//5000)]).convex_hull
            floor, part = flat(points[on]), flat(points[above])
            if floor.area > 1.25*part.area and floor.intersection(part).area > 0.8*part.area:
                return side*normal, float(side*(middle @ normal))
        keep = np.abs(normals @ normal) < 0.98  # try planes in other directions
        normals, offsets = normals[keep], offsets[keep]
    return None


def _footprint(points, on, normal):
    """(outline of the points ``on`` a plane, which of all points lie over it)."""
    import shapely
    from shapely.geometry import MultiPoint
    from .features import _basis
    u, v = _basis(normal)
    flat = np.column_stack([points @ u, points @ v])
    outline = MultiPoint(flat[on][:: max(1, int(on.sum())//5000)]).convex_hull
    shapely.prepare(outline)
    return outline, shapely.contains_xy(outline, flat[:, 0], flat[:, 1])


def upright(normal, offset):
    """The transform that puts a floor at z = 0 with its normal up."""
    from trimesh.geometry import align_vectors
    matrix = align_vectors(normal, [0, 0, 1])
    matrix[2, 3] = -offset
    return matrix


def squared(points):
    """The turn about Z that lines the part's outline up with X and Y, and centres it."""
    from shapely.geometry import MultiPoint
    corners = np.asarray(MultiPoint(points[:, :2][:: max(1, len(points)//20000)]).minimum_rotated_rectangle.exterior.coords)
    sides = np.diff(corners[:3], axis=0)
    long = sides[np.argmax(np.linalg.norm(sides, axis=1))]
    angle = -math.atan2(long[1], long[0])
    angle = (angle + math.pi/2) % math.pi - math.pi/2
    middle = corners[:4].mean(axis=0)
    c, s = math.cos(angle), math.sin(angle)
    matrix = np.eye(4)
    matrix[:2, :2] = [[c, -s], [s, c]]
    matrix[:2, 3] = -matrix[:2, :2] @ middle
    return matrix


# ---- normals

def outward(cloud, near, normals, floor=False):
    """Turn normals so that neighbours agree and they point out of the part."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import breadth_first_order, connected_components, minimum_spanning_tree
    points, count = cloud.points, len(cloud)
    a, b = np.repeat(np.arange(count), near.shape[1] - 1), near[:, 1:].ravel()
    # Prefer steps between points whose normals agree and that lie in each other's plane.
    step = points[b] - points[a]
    step /= np.maximum(np.linalg.norm(step, axis=1), 1e-12)[:, None]
    bend = np.maximum(np.abs((step*normals[a]).sum(axis=1)), np.abs((step*normals[b]).sum(axis=1)))
    cost = 1 - np.abs((normals[a]*normals[b]).sum(axis=1)) + 0.5*bend + 1e-6
    graph = coo_matrix((cost, (a, b)), (count, count)).tocsr()
    tree = minimum_spanning_tree(graph.maximum(graph.T))
    tree = tree + tree.T
    pieces, label = connected_components(tree, directed=False)
    normals, middle = normals.copy(), (points.min(axis=0) + points.max(axis=0))/2
    order_of = np.argsort(-np.bincount(label), kind="stable")
    for piece in order_of:
        own = np.flatnonzero(label == piece)
        # The outermost point faces away from the middle; with a floor, the highest one faces up.
        way = np.array([0, 0, 1.0]) if floor else points[own].mean(axis=0) - middle
        if not np.linalg.norm(way) > 0 or len(order_of) == 1 and not floor:
            way = np.array([0, 0, 1.0])
        start = own[np.argmax(points[own] @ way)]
        if normals[start] @ way < 0:
            normals[start] *= -1
        order, before = breadth_first_order(tree, start, directed=False)
        flips = (normals[order[1:]]*normals[before[order[1:]]]).sum(axis=1) < 0
        turned = np.zeros(count, dtype=bool)
        for point, parent, flip in zip(order[1:].tolist(), before[order[1:]].tolist(), flips.tolist()):
            turned[point] = turned[parent] ^ flip
        normals[turned] *= -1
        # Seen from inside a closed space the enclosed volume comes out negative.
        away = points[own] - points[own].mean(axis=0)
        if piece == order_of[0] and not floor and (away*normals[own]).sum() < 0:
            normals[own] *= -1
    return normals, label


# ---- rebuilding

def poisson(points, normals, weights, step, floor=False):
    """(field, origin): the grid function that is positive inside. With ``floor`` the plane z = 0
    is a mirror, so an underside that was never seen neither bulges nor sags."""
    from scipy import fft, ndimage
    low, high = points.min(axis=0), points.max(axis=0)
    pad = max(6, int(0.06*(high - low).max()/step))
    origin = low - pad*step
    size = np.ceil((high - low)/step).astype(int) + 2*pad + 1
    if floor:
        origin[2] = step/2
        size[2] = int(math.ceil(high[2]/step)) + pad + 1
    shape = tuple(fft.next_fast_len(int(n), real=True) for n in size)
    place = (points - origin)/step
    base = np.floor(place).astype(int)
    share = place - base
    # The divergence of the normals, spread over the neighbouring grid points of every point.
    cells, amounts = [], []
    for corner in np.ndindex(2, 2, 2):
        weight = np.prod(np.where(corner, share, 1 - share), axis=1)*weights/(2*step**2)
        for axis in range(3):
            for side in (-1, 1):
                cell = base + corner
                cell[:, axis] += side
                if floor:  # what falls below the mirror comes back up
                    cell[:, 2] = np.where(cell[:, 2] < 0, -1 - cell[:, 2], cell[:, 2])
                cells.append(np.ravel_multi_index(cell.T, shape))
                amounts.append(-side*weight*normals[:, axis])
    spread = np.bincount(np.concatenate(cells), np.concatenate(amounts), math.prod(shape)).reshape(shape).astype(np.float32)
    del cells, amounts
    wave = fft.dctn(spread, type=2, norm="ortho", workers=-1, overwrite_x=True)
    turns = [np.reshape((np.pi*np.arange(n)/n).astype(np.float32), [-1 if j == axis else 1 for j in range(3)]) for axis, n in enumerate(shape)]
    for turn in turns:  # smooth over one step
        wave *= np.exp(-turn**2/2)
    size = sum(2*np.cos(turn) - 2 for turn in turns)
    size[0, 0, 0] = 1
    wave /= size
    wave[0, 0, 0] = 0
    solution = fft.idctn(wave, type=2, norm="ortho", workers=-1, overwrite_x=True)
    values = ndimage.map_coordinates(solution, place.T, order=1, mode="nearest")
    order = np.argsort(values)
    along = np.cumsum(weights[order])
    level = values[order][np.searchsorted(along, along[-1]/2)]  # half of the surface on either side
    field = level - solution
    for axis in range(3):  # nothing touches the border
        for end in (0, -1):
            if not (floor and axis == 2 and end == 0):
                edge = np.moveaxis(field, axis, 0)[end]
                edge[...] = np.minimum(edge, -1e-9)
    if floor:  # carry on straight down a little; rebuild cuts it off at z = 0
        field = np.concatenate([np.full_like(field[:, :, :1], -1), field[:, :, :1], field], axis=2)
        origin = origin - [0, 0, 2*step]
    return field, origin


def rebuild(cloud, step=None, floor=False, noise=0.0, spacing=None):
    """(solid, details) from a cleaned cloud with outward normals."""
    import manifold3d
    from scipy.spatial import cKDTree
    from .inner import solid_where_positive
    from .mesh import from_manifold
    points = cloud.points
    spacing = spacing or spacing_of(points)
    size = np.ptp(points, axis=0)
    finest = float((np.prod(size + 0.12*size.max())/(40e6 if step else 10e6))**(1/3))  # what memory and patience allow
    step = float(np.clip(step or spacing, finest, size.max()/24))
    tree = cKDTree(points)
    away = tree.query(points, 9, workers=-1)[0][:, 8]
    weights = np.minimum(math.pi*away**2/8, math.pi*(4*spacing)**2)  # the area each point stands for
    field, origin = poisson(points, cloud.normals, weights, step, floor)
    vertices, faces = solid_where_positive(field, origin, step)
    if not len(faces):
        raise CADError("No solid came out of this scan", hint="the points may be too sparse; look at them with --points out.ply")
    body = manifold3d.Manifold(manifold3d.Mesh64(vertices, faces.astype(np.uint64)))
    if floor:
        body = body.trim_by_plane((0, 0, 1), 0)
    # Bubbles away from any point are left-overs of the grid.
    pieces = body.decompose()
    if len(pieces) > 1:
        largest, kept = max(p.volume() for p in pieces), []
        for piece in pieces:
            corners = np.asarray(piece.to_mesh64().vert_properties)[:, :3] if abs(piece.volume()) > 1e-3*largest else None
            if corners is not None and (tree.query(corners[:: max(1, len(corners)//2000)])[0] < 2*max(step, spacing)).mean() > 0.3:
                kept.append(piece)
        body = manifold3d.Manifold.compose(kept)
    if body.is_empty() or not body.volume() > 0:
        raise CADError("No solid came out of this scan", hint="its normals may point the wrong way, or it shows a room, or something thin seen from one side only; crop to one solid thing with --crop")
    lighter = body.simplify(max(0.04*step, 0.35*noise))
    if abs(lighter.volume() - body.volume()) < 2e-3*body.volume() and lighter.num_tri():
        body = lighter
    return from_manifold(body, "scan"), {"step": step, "spacing": spacing}


def clean(cloud, floor="auto", pick=1, keep_position=False):
    """The part alone, upright and centred: (Cloud, details). ``floor`` is auto, yes or no, and
    ``pick`` counts the separate things from the largest."""
    total = np.eye(4)
    details = {"points": len(cloud), "removed": {}}
    cloud = limited(cloud)
    cloud, strays = without_strays(cloud)
    details["removed"]["strays"] = strays
    spacing = spacing_of(cloud.points)
    noise = float(np.median(neighbourhoods(cloud.points)[3]))
    found = find_floor(cloud.points, noise, spacing, floor == "yes") if floor != "no" else None
    if floor == "yes" and found is None:
        raise CADError("No floor found: no large flat surface has something standing on it", hint="crop the scan to the part and a bit of the table, or use --floor no")
    if found:
        on = np.abs(cloud.points @ found[0] - found[1]) < max(4*noise, spacing)
        over = _footprint(cloud.points, on, found[0])[1] if floor == "yes" else np.ones(len(cloud), dtype=bool)
        total = upright(*found) @ total
        cloud = cloud.moved(total)
        keep = over & (cloud.points[:, 2] > max(4*noise, spacing))
        details["removed"]["floor"] = int((~keep).sum())
        cloud = cloud.take(keep)
    label = clusters(cloud.points, 4*spacing) if len(cloud) else np.zeros(0, dtype=int)
    sizes = np.bincount(label) if len(label) else np.zeros(0, dtype=int)
    things = np.flatnonzero(sizes >= max(50, 0.02*sizes.max(initial=0)))
    if pick > len(things):
        raise CADError(f"There is no thing {pick} in this scan", hint=f"{len(things)} found")
    if len(things) > 1:
        details["things"] = [{"pick": int(k) + 1, "points": int(sizes[k]), "extents": np.ptp(cloud.points[label == k], axis=0).round(3).tolist(),
                              "center": cloud.points[label == k].mean(axis=0).round(3).tolist()} for k in things[:12]]
    details["removed"]["other_things"] = int((label != pick - 1).sum())
    cloud = cloud.take(label == pick - 1)
    if len(cloud) < 100:
        raise CADError(f"Only {len(cloud)} points are left of the part", hint="pick another thing, or try --floor no")
    if not keep_position:
        turn = squared(cloud.points)
        if not found:
            turn = turn.copy()
            turn[2, 3] = -np.percentile(cloud.points[:, 2], 0.1)
        total, cloud = turn @ total, cloud.moved(turn)
    elif found:
        back = np.linalg.inv(total)
        details["back"] = back
    details |= {"kept": len(cloud), "spacing": spacing, "noise": noise, "floor": bool(found), "placed": total}
    if cloud.normals is None:
        _, near, normals, _ = neighbourhoods(cloud.points)
        cloud.normals = outward(cloud, near, normals, bool(found))[0]
    return cloud, details


def to_solid(cloud, details, step=None):
    """The closed solid of a cleaned cloud, and how well it fits."""
    solid, made = rebuild(cloud, step, details["floor"], details["noise"], details["spacing"])
    report = fit_report(solid, cloud, details["spacing"], made["step"], details["floor"])
    if details.get("back") is not None:
        solid.apply_transform(details["back"])
    return solid, {"grid": round(made["step"], 4), **report}


def write_points(cloud, path):
    """The cleaned points with their normals, as binary PLY or as text."""
    table = np.column_stack([cloud.points, cloud.normals]).astype("<f4")
    if Path(path).suffix.lower() == ".ply":
        head = "ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(table)
        head += "".join(f"property float {name}\n" for name in ("x", "y", "z", "nx", "ny", "nz")) + "end_header\n"
        return head.encode("ascii") + table.tobytes()
    return "".join(" ".join(f"{v:.6g}" for v in row) + "\n" for row in table.tolist()).encode("ascii")


def fit_report(solid, cloud, spacing, step, floor=False):
    """How close the solid is to the points, and how much of it no point supports."""
    from scipy.spatial import cKDTree
    from .inner import Surface
    some = cloud.points[:: max(1, len(cloud)//20000)]
    off = np.abs(Surface(solid.triangles.view(np.ndarray), max(step, solid.scale/200)).distance(some))
    # Spread points over the solid and look for the nearest measured one.
    areas = solid.area_faces
    count = 20000
    face = np.minimum(np.searchsorted(np.cumsum(areas), (np.arange(count) + 0.5)/count*areas.sum()), len(areas) - 1)
    r = np.column_stack([(np.arange(count)*k + 0.5) % 1 for k in (0.7548776662466927, 0.5698402909980532)])
    r = np.where(r.sum(axis=1)[:, None] > 1, 1 - r, r)
    a, b, c = solid.triangles.view(np.ndarray)[face].transpose(1, 0, 2)
    places = a + r[:, :1]*(b - a) + r[:, 1:]*(c - a)
    gap = cKDTree(cloud.points).query(places, workers=-1)[0]
    empty = gap > max(4*spacing, 2.5*step)
    if floor:  # the underside is known to be flat: it stood on the floor
        empty &= places[:, 2] > max(step, 2*spacing)
    report = {"points_to_surface": {"median": round(float(np.median(off)), 4), "p95": round(float(np.percentile(off, 95)), 4),
                                    "largest": round(float(off.max()), 4)},
              "not_scanned_percent": round(100*float(empty.mean()), 1)}
    if empty.any():
        label = clusters(places[empty], max(6*spacing, 4*step, solid.scale/60))
        report["not_scanned"] = [{"percent": round(100*float((label == k).sum()/count), 1), "at": places[empty][label == k].mean(axis=0).round(3).tolist(),
                                  "bounds": [places[empty][label == k].min(axis=0).round(3).tolist(), places[empty][label == k].max(axis=0).round(3).tolist()]}
                                 for k in range(min(8, label.max() + 1)) if (label == k).sum() >= 0.002*count]
    return report
