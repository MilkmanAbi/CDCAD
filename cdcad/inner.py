"""The inside of a solid: hollowing it to a wall thickness, routing channels, and looking for
closed cavities and thin walls."""
import itertools
import math

import numpy as np

from ._common import CADError, suggest
from .features import _basis, _groups, _number, _numbers

MAX_NODES = 6_000_000
PAIRS = 4_000_000  # most point-triangle pairs held in memory at once


# ---- distance to a surface

def _point_triangle(p, tri):
    """Distances of points (n, 3) to triangles (n, 3, 3), pair by pair."""
    best = np.full(len(p), np.inf)
    for i in range(3):
        a, b = tri[:, i], tri[:, (i + 1) % 3]
        ab = b - a
        t = np.einsum("ij,ij->i", p - a, ab)/np.maximum(np.einsum("ij,ij->i", ab, ab), 1e-300)
        best = np.minimum(best, np.linalg.norm(p - a - np.clip(t, 0, 1)[:, None]*ab, axis=1))
    ab, ac, ap = tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0], p - tri[:, 0]
    normal = np.cross(ab, ac)
    size = np.einsum("ij,ij->i", normal, normal)
    safe = np.maximum(size, 1e-300)
    v = np.einsum("ij,ij->i", np.cross(ap, ac), normal)/safe
    w = np.einsum("ij,ij->i", np.cross(ab, ap), normal)/safe
    over = (size > 0) & (v >= 0) & (w >= 0) & (v + w <= 1)
    return np.where(over, np.minimum(best, np.abs(np.einsum("ij,ij->i", ap, normal))/np.sqrt(safe)), best)


class Surface:
    """Distances to a mesh: points spread over it find the nearest triangles, which are then
    measured exactly."""

    def __init__(self, triangles, spacing):
        from scipy.spatial import cKDTree
        self.triangles = triangles
        self.points, self.owner = self._spread(triangles, spacing)
        self.tree = cKDTree(self.points)

    @staticmethod
    def _spread(triangles, spacing):
        edges = np.linalg.norm(np.roll(triangles, -1, axis=1) - triangles, axis=2)
        first = np.argmax(edges, axis=1)
        take = lambda k: triangles[np.arange(len(triangles)), (first + k) % 3]
        a, b, c = take(0), take(1), take(2)
        base = np.maximum(edges.max(axis=1), 1e-300)
        height = np.linalg.norm(np.cross(b - a, c - a), axis=1)/base
        rows = np.ceil(height/spacing).astype(int) + 1
        row_face = np.repeat(np.arange(len(triangles)), rows)
        row = np.arange(len(row_face)) - np.repeat(np.cumsum(rows) - rows, rows)
        t = row/np.maximum(rows[row_face] - 1, 1)
        count = np.ceil((1 - t)*base[row_face]/spacing).astype(int) + 1
        if count.sum() > 20_000_000:
            raise CADError("The surface is too large for this wall thickness", hint="use a thicker wall, or a larger resolution")
        point_row = np.repeat(np.arange(len(count)), count)
        s = (np.arange(len(point_row)) - np.repeat(np.cumsum(count) - count, count))/np.maximum(count[point_row] - 1, 1)
        face, t = row_face[point_row], t[point_row]
        points = a[face] + ((1 - t)*s)[:, None]*(b - a)[face] + t[:, None]*(c - a)[face]
        return points, face

    def distance(self, points, near=8):
        result = np.empty(len(points))
        for start in range(0, len(points), 200_000):
            part = points[start:start + 200_000]
            _, index = self.tree.query(part, k=min(near, len(self.points)), workers=-1)
            index = index.reshape(len(part), -1)
            best = np.full(len(part), np.inf)
            for column in index.T:
                best = np.minimum(best, _point_triangle(part, self.triangles[self.owner[column]]))
            result[start:start + 200_000] = best
        return result


def _winding(triangles, point):
    """1 inside a solid, 0 outside."""
    a, b, c = (triangles - point).transpose(1, 0, 2)
    la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
    top = np.einsum("ij,ij->i", a, np.cross(b, c))
    under = la*lb*lc + np.einsum("ij,ij->i", a, b)*lc + np.einsum("ij,ij->i", b, c)*la + np.einsum("ij,ij->i", c, a)*lb
    return float(2*np.arctan2(top, under).sum()/(4*math.pi))


# ---- a solid from a field

_EVEN = [p for p in itertools.permutations(range(4)) if sum(p[i] > p[j] for i in range(4) for j in range(i + 1, 4)) % 2 == 0]


def _tetrahedra():
    """The six tetrahedra of a cube around its diagonal, as (6, 4, 3) corners, all right-handed."""
    result = []
    for order in itertools.permutations(range(3)):
        corners = np.zeros((4, 3), dtype=int)
        for k, axis in enumerate(order):
            corners[k + 1:, axis] = 1
        if np.linalg.det(corners[1:]) < 0:
            corners[[2, 3]] = corners[[3, 2]]
        result.append(corners)
    return np.array(result)


def solid_where_positive(field, origin, step):
    """Triangles (vertices, faces) around the part of a grid where ``field`` > 0, which must not
    reach the grid's border. Cubes are split into tetrahedra, so the surface is always closed."""
    inside = field > 0
    shape = field.shape
    count = np.zeros(tuple(n - 1 for n in shape), dtype=np.int8)
    for corner in itertools.product((0, 1), repeat=3):
        count += inside[tuple(slice(c, n - 1 + c) for c, n in zip(corner, shape))]
    cells = np.argwhere((count > 0) & (count < 8))
    if not len(cells):
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=int)
    strides = np.array([shape[1]*shape[2], shape[2], 1])
    nodes = ((cells[:, None, None] + _tetrahedra()) @ strides).reshape(-1, 4)
    values, wet = field.ravel(), inside.ravel()
    state = wet[nodes] @ np.array([1, 2, 4, 8])
    faces = []
    for case in range(1, 15):
        tets = nodes[state == case]
        if not len(tets):
            continue
        wanted = [k for k in range(4) if case >> k & 1]
        lead = wanted if len(wanted) < 3 else [k for k in range(4) if k not in wanted]
        i, j, k, m = next(p for p in _EVEN if list(p[:len(lead)]) == lead or (len(lead) == 2 and set(p[:2]) == set(lead)))
        cut = lambda x, y: np.sort(tets[:, [x, y]], axis=1)
        if len(wanted) == 1:
            faces.append([cut(i, j), cut(i, k), cut(i, m)])
        elif len(wanted) == 3:
            faces.append([cut(i, j), cut(i, m), cut(i, k)])
        else:
            ring = [cut(i, k), cut(i, m), cut(j, m), cut(j, k)]
            faces += [[ring[0], ring[1], ring[2]], [ring[0], ring[2], ring[3]]]
    ends = np.concatenate([np.stack(f, axis=1) for f in faces]).reshape(-1, 2).astype(np.int64)
    keys, index = np.unique(ends[:, 0]*field.size + ends[:, 1], return_inverse=True)
    low, high = keys//field.size, keys % field.size
    share = np.clip(values[low]/(values[low] - values[high]), 1e-3, 1 - 1e-3)  # never quite on a grid point
    place = lambda n: np.column_stack(np.unravel_index(n, shape)).astype(float)
    vertices = origin + step*(place(low) + share[:, None]*(place(high) - place(low)))
    return vertices, index.reshape(-1, 3)


# ---- hollowing

def _face_named(found, name):
    from .features import Face
    face = found.named(name)
    if not isinstance(face, Face):
        raise CADError(f"{face.name} is a {face.kind}, not a flat face", hint="cdcad features lists the faces")
    return face


def hollow(mesh, wall, open_faces=(), fill=None, resolution=None, core=False, notes=None, unit="mm"):
    """``mesh`` with its inside taken out, leaving ``wall`` everywhere except at ``open_faces``.
    ``fill`` = {pattern, cell, thickness} leaves a lattice inside. ``core`` returns what is taken out."""
    import manifold3d
    import trimesh
    from scipy import ndimage
    from .features import _Editor, _tidy
    from .mesh import from_manifold, separate_corners, to_manifold
    notes = notes if notes is not None else []
    editor = _Editor(mesh)
    body = editor.body
    thin = min(wall, fill["thickness"]) if fill else wall
    if fill and fill["cell"] < 2.5*fill["thickness"]:
        raise CADError(f"A lattice with cells of {fill['cell']:g} and walls of {fill['thickness']:g} has almost no space left",
                       hint="make the cells at least four times the thickness")
    size = np.ptp(mesh.bounds, axis=0)
    finest = float((np.prod(size + 4*wall)/MAX_NODES)**(1/3))
    step = resolution or max(thin/(2.5 if fill else 3), finest)
    if step > thin/2:
        needed = f"the finest step for a part of this size is {finest:.3g} {unit}" if not resolution or finest > thin/2 else f"use resolution {thin/3:.3g}"
        raise CADError(f"A step of {step:.3g} {unit} is too coarse for walls of {thin:g} {unit}", hint=f"{needed}; thin walls in a large part need "
                       "a thicker wall, or a smaller piece at a time")
    if step < finest*0.999:
        raise CADError(f"A resolution of {resolution:g} is too fine for a part of this size", hint=f"use {finest:.3g} or more")
    # An open face is moved out first, so the cavity runs through where it was and out of the part.
    beyond = 2*wall + 4*step
    for name in open_faces:
        face = _face_named(editor.found, name)
        largest = face.faces[int(np.argmax(mesh.area_faces[face.faces]))]
        before = editor.body
        editor.push(face.normal, face.offset, mesh.triangles_center[largest], beyond)
        ahead, nudge = editor.body - before, 20*editor.fine
        # With material in front of the face or beside it, the cavity would run on into that.
        for side in (np.zeros(3), *_basis(face.normal), *(-v for v in _basis(face.normal))):
            if (ahead.translate((nudge*(face.normal + side)).tolist()) ^ body).volume() > 1e-9*abs(body.volume()):
                raise CADError(f"{name} cannot be left open: other material stands in front of it or beside it",
                               hint="open an outer face, or hollow the part closed and cut an opening with modify (add pocket or hole)")
    outer = from_manifold(editor.body)
    triangles = outer.triangles.view(np.ndarray)
    origin = outer.bounds[0] - 2.37*step
    shape = tuple(np.ceil((outer.bounds[1] + 2.4*step - origin)/step).astype(int) + 1)
    if np.prod(shape, dtype=float) > 3*MAX_NODES:
        raise CADError("The part with its open faces is too large for this wall thickness", hint="use a thicker wall")
    surface = Surface(triangles, step/2)
    occupied = np.ones(shape, dtype=bool)
    occupied[tuple(np.rint((surface.points - origin)/step).astype(int).T)] = False
    distance = ndimage.distance_transform_edt(occupied).astype(np.float32)*step
    del occupied
    clear = distance > 1.8*step
    label, number = ndimage.label(clear)
    first = np.full(number + 1, -1, dtype=np.int64)
    flat = label.ravel()
    spots = np.flatnonzero(flat)
    first[flat[spots[::-1]]] = spots[::-1]
    solid = np.zeros(number + 1, dtype=bool)
    solid[0] = True
    for k in range(1, number + 1):
        solid[k] = _winding(triangles, origin + step*np.array(np.unravel_index(first[k], shape))) > 0.5
    field = np.where(solid[label], distance - wall, -wall).astype(np.float64)
    band = np.flatnonzero((np.abs(field) < 2.5*step) & solid[label])
    if len(band):
        field.ravel()[band] = surface.distance(origin + step*np.column_stack(np.unravel_index(band, shape))) - wall
    del distance, clear, label, flat, spots
    if not (field > 0).any():
        raise CADError(f"There is no room inside for walls of {wall:g} {unit}", hint="use a thinner wall")
    if fill:
        room = np.argwhere(field > -2*step)
        value, slope = _gyroid(origin + step*room, fill["cell"])
        at = tuple(room.T)
        field[at] = np.minimum(field[at], np.abs(value)/np.maximum(slope, 1e-9) - fill["thickness"]/2)
    vertices, faces = solid_where_positive(field, origin, step)
    del field
    if not len(faces):
        raise CADError("The lattice fills the whole inside", hint="use larger cells or a smaller thickness")
    cavity = to_manifold(trimesh.Trimesh(vertices, faces, process=False)).simplify((0.04 if fill else 0.01)*thin)
    rooms = [p for p in cavity.decompose() if p.volume() > (2*step)**3]
    if not rooms:
        raise CADError(f"There is no room inside for walls of {wall:g} {unit}", hint="use a thinner wall")
    cavity = manifold3d.Manifold.compose(rooms)
    measured = float(surface.distance(np.asarray(cavity.to_mesh().vert_properties)[:, :3]).min())
    if measured < 0.95*wall:
        raise CADError(f"The wall would come out {measured:.3g} thick in places instead of {wall:g}", hint="give a smaller resolution")
    result = cavity ^ body if core else body - cavity
    if result.is_empty():
        raise CADError("Nothing is left")
    result = separate_corners(from_manifold(_tidy(result, 1e-6*editor.found.scale), "hollow solid"))
    if not core:
        shut = cavities(result)
        if shut:
            notes.append(f"{len(shut)} closed cavit{'y' if len(shut) == 1 else 'ies'}: resin or powder would stay inside; open a face or drill a hole into it")
        if pieces(body - cavity) > pieces(body):
            notes.append("the hollow solid is in more pieces than before")
    return result


def _gyroid(points, cell):
    """Value and slope of the gyroid field; value/slope is close to the distance from its surface."""
    k = 2*math.pi/cell
    s, c = np.sin(k*points), np.cos(k*points)
    value = s[:, 0]*c[:, 1] + s[:, 1]*c[:, 2] + s[:, 2]*c[:, 0]
    slope = np.column_stack([c[:, 0]*c[:, 1] - s[:, 2]*s[:, 0], c[:, 1]*c[:, 2] - s[:, 0]*s[:, 1], c[:, 2]*c[:, 0] - s[:, 1]*s[:, 2]])
    return value, k*np.linalg.norm(slope, axis=1)


# ---- channels

def _route(points, bend, width, unit="mm"):
    """Centre points and directions along straight runs joined by arcs of radius ``bend``."""
    points = np.asarray(points, dtype=float)
    runs = np.diff(points, axis=0)
    lengths = np.linalg.norm(runs, axis=1)
    if (lengths < 1e-9).any():
        raise CADError("Two points of the path are the same")
    ways = runs/lengths[:, None]
    turns = np.arccos(np.clip((ways[:-1]*ways[1:]).sum(axis=1), -1, 1))
    if (turns > math.radians(175)).any():
        raise CADError("The path turns straight back on itself")
    used = np.zeros(len(points))
    used[1:-1] = bend*np.tan(turns/2)
    for i, length in enumerate(lengths):
        if used[i] + used[i + 1] > length + 1e-9:
            raise CADError(f"A bend of {bend:g} {unit} does not fit between points {i + 1} and {i + 2} of the path, which are {length:.4g} {unit} apart",
                           hint=f"use bend={bend*length/(used[i] + used[i + 1])*0.99:.3g} or less" +
                           (", or bend=0 for sharp corners" if bend*length/(used[i] + used[i + 1]) < width/2 else ""))
    centres, along = [points[0]], [ways[0]]
    for i, turn in enumerate(turns):
        if turn < 1e-6:
            continue
        start = points[i + 1] - used[i + 1]*ways[i]
        side = ways[i + 1] - ways[i]*math.cos(turn)
        side /= np.linalg.norm(side)
        for angle in np.linspace(0, turn, max(2, math.ceil(turn/math.radians(4))) + 1):
            centres.append(start + bend*(math.sin(angle)*ways[i] + (1 - math.cos(angle))*side))
            along.append(math.cos(angle)*ways[i] + math.sin(angle)*side)
    centres.append(points[-1])
    along.append(ways[-1])
    keep = [0] + [i for i in range(1, len(centres)) if np.linalg.norm(centres[i] - centres[i - 1]) > 1e-9]
    return np.array(centres)[keep], np.array(along)[keep]


def _tube(centres, along, diameter):
    from .additions import _ring
    from .generate import stack_solid
    from .mesh import to_manifold
    ring = _ring(diameter)
    u, _ = _basis(along[0])
    layers = []
    for centre, way in zip(centres, along):
        u = u - (u @ way)*way
        u /= np.linalg.norm(u)
        layers.append(centre + ring[:, :1]*u + ring[:, 1:]*np.cross(way, u))
    return to_manifold(stack_solid([ring], layers))


def channel(body, edit, fine, notes, unit="mm"):
    """The tool that cuts a round passage along ``edit['path']`` through ``body``."""
    import manifold3d
    from .mesh import from_manifold
    width, points = edit["diameter"], np.asarray(edit["path"], dtype=float)
    bend = edit.get("bend", width)
    if 0 < bend < width/2:
        raise CADError(f"A channel {width:g} wide cannot follow a bend of {bend:g}", hint=f"use at least {width/2:g}, or 0 for sharp corners")
    centres, along = _route(points, bend, width, unit)  # checks the path as it was given
    mesh = from_manifold(body)
    triangles = mesh.triangles.view(np.ndarray)
    # An end on the surface is drawn out, so that it opens fully on a slope or a curve as well,
    # but not into anything that stands further along.
    drawn, ends = points.copy(), []
    for index, way in ((0, -along[0]), (-1, along[-1])):
        point = points[index]
        is_open = _winding(triangles, point + 20*fine*way) < 0.5 or _pokes_out(body, point, way, width)
        ends.append((point, is_open))
        if is_open:
            reach = _tube(np.array([point, point + 2*width*way]), np.array([way, way]), width)
            begins = [((np.asarray(piece.to_mesh().vert_properties)[:, :3] - point) @ way).min() for piece in (reach ^ body).decompose()]
            drawn[index] = point + min([2*width, *(0.9*h for h in begins if h > 20*fine)])*way
    if bend:
        tool = _tube(*_route(drawn, bend, width), width)
    else:
        ways = np.diff(drawn, axis=0)
        ways /= np.linalg.norm(ways, axis=1)[:, None]
        tools = [_tube(drawn[i:i + 2], ways[[i, i]], width) for i in range(len(ways))]
        tools += [manifold3d.Manifold.sphere(width/2, 96).translate(p.tolist()) for p in points[1:-1]]
        tool = manifold3d.Manifold.batch_boolean(tools, manifold3d.OpType.Add)
    if (tool ^ body).volume() < 1e-6*tool.volume():
        raise CADError("The channel meets no material", hint="path takes model points, X,Y,Z")
    crossed = False
    for piece in (tool - body).decompose():
        corners = np.asarray(piece.to_mesh().vert_properties)[:, :3]
        if piece.volume() < 1e-6*width**3:
            continue
        if not any(is_open and np.linalg.norm(corners - point, axis=1).min() < 0.75*width for point, is_open in ends):
            crossed = True
            if not edit.get("overhang"):
                raise CADError(f"The channel breaks out of the material around {_numbers((corners.min(axis=0) + corners.max(axis=0))/2)} {unit}, away from its ends",
                               hint="move the path or make the channel thinner; if it is meant to cross an opening there, add overhang")
    if crossed:
        notes.append("the channel crosses another opening on its way")
    else:
        _beside(triangles, mesh, centres, ends, width, notes, unit)
    return tool


def _pokes_out(body, point, way, width):
    """Whether the flat end of a channel that stops at ``point`` already leaves the material somewhere."""
    tip = _tube(np.array([point - 0.01*width*way, point]), np.array([way, way]), width)
    return (tip - body).volume() > 1e-3*tip.volume()


def pieces(body):
    """How many separate pieces of material there are; closed cavities and specks are not pieces."""
    return sum(part.volume() > 1e-9*abs(body.volume()) for part in body.decompose())


def _beside(triangles, mesh, centres, ends, width, notes, unit):
    """Note the thinnest wall around a channel, measured from its own wall."""
    run = np.concatenate([[0], np.cumsum(np.linalg.norm(np.diff(centres, axis=0), axis=1))])
    at = np.linspace(0, run[-1], 200)
    middle = np.column_stack([np.interp(at, run, centres[:, k]) for k in range(3)])
    ways = np.diff(centres, axis=0)[np.clip(np.searchsorted(run, at, side="right") - 1, 0, len(run) - 2)]
    ways = ways/np.linalg.norm(ways, axis=1)[:, None]
    angles = np.arange(24)*math.tau/24
    points, owner = [], []
    for k, (centre, way) in enumerate(zip(middle, ways)):
        u, v = _basis(way)
        ring = np.cos(angles)[:, None]*u + np.sin(angles)[:, None]*v
        sizes = [1, 0.5, 0] if (k == 0 and not ends[0][1]) or (k == len(at) - 1 and not ends[1][1]) else [1]  # a closed end is a wall too
        for size in sizes:
            points.append(centre + size*width/2*ring)
            owner.append(np.full(len(ring), k))
    points, owner = np.concatenate(points), np.concatenate(owner)
    wall = Surface(triangles, max(width/4, np.ptp(mesh.bounds, axis=0).max()/300)).distance(points, near=16)
    keep = np.ones(len(points), dtype=bool)
    # Near an opening the nearest surface is the one the channel opens onto, which is no wall.
    for (_, is_open), away in zip(ends, (at[owner], run[-1] - at[owner])):
        if is_open:
            keep &= (away > width) & (wall < 0.9*away)
    if keep.any():
        least = np.flatnonzero(keep)[int(np.argmin(wall[keep]))]
        notes.append(f"thinnest wall around the channel: {wall[least]:.3g} {unit}, at {_numbers(points[least])}")


# ---- looking inside

def cavities(mesh):
    """Closed spaces inside a solid: shells of the mesh that face inwards."""
    label = _groups(len(mesh.faces), *mesh.face_adjacency.T)
    triangles = mesh.triangles.view(np.ndarray)
    volumes = np.bincount(label, np.einsum("ij,ij->i", triangles[:, 0], np.cross(triangles[:, 1], triangles[:, 2]))/6)
    found = []
    for k in np.flatnonzero(volumes < -1e-9*max(abs(mesh.volume), 1e-12)):
        corners = triangles[label == k].reshape(-1, 3)
        found.append({"volume": _number(-volumes[k]), "center": _numbers((corners.min(axis=0) + corners.max(axis=0))/2),
                      "bounds": [_numbers(corners.min(axis=0)), _numbers(corners.max(axis=0))]})
    return sorted(found, key=lambda c: -c["volume"])


def thickness(mesh, budget=60_000_000):
    """(points, thickness) measured straight in from evenly spread points of the surface."""
    triangles, areas = mesh.triangles.view(np.ndarray), mesh.area_faces
    count = int(np.clip(budget/len(triangles), 200, 4000))
    # One point per equal share of the area, at a place in its triangle that does not repeat.
    share = (np.arange(count) + 0.5)/count*areas.sum()
    face = np.minimum(np.searchsorted(np.cumsum(areas), share), len(areas) - 1)
    r1, r2 = (np.arange(count)*0.7548776662466927 + 0.5) % 1, (np.arange(count)*0.5698402909980532 + 0.5) % 1
    flip = r1 + r2 > 1
    r1, r2 = np.where(flip, 1 - r1, r1), np.where(flip, 1 - r2, r2)
    a, b, c = triangles[face].transpose(1, 0, 2)
    points = a + r1[:, None]*(b - a) + r2[:, None]*(c - a)
    ways = -mesh.face_normals[face]
    v0, e1, e2 = triangles[:, 0], triangles[:, 1] - triangles[:, 0], triangles[:, 2] - triangles[:, 0]
    fine = 1e-6*np.linalg.norm(np.ptp(mesh.bounds, axis=0))
    result = np.full(count, np.inf)
    chunk = max(1, PAIRS//len(triangles))
    for start in range(0, count, chunk):
        o, d = points[start:start + chunk, None], ways[start:start + chunk, None]
        h = np.cross(d, e2)
        det = (e1*h).sum(axis=2)
        with np.errstate(divide="ignore", invalid="ignore"):
            s = o - v0
            u = (s*h).sum(axis=2)/det
            q = np.cross(s, e1)
            v = (d*q).sum(axis=2)/det
            t = (e2*q).sum(axis=2)/det
            hit = (det < 0) & (u >= -1e-9) & (v >= -1e-9) & (u + v <= 1 + 1e-9) & (t > fine)
        result[start:start + chunk] = np.where(hit, t, np.inf).min(axis=1)
    good = np.isfinite(result)
    return points[good], result[good]
