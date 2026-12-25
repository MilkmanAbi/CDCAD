"""What changed between two solids: where material was added and removed, and which features differ.

An edit is only useful if the rest of the part stayed the same. This measures that instead of
leaving it to a look at two pictures.
"""
import numpy as np
import trimesh

from ._common import CADError
from .features import detect

MAX_REGIONS = 20
SAME, ADDED, REMOVED = (150, 160, 175), (60, 165, 85), (215, 70, 60)


def _regions(body, other, tolerance):
    """The parts of ``body`` that reach further than ``tolerance`` out of ``other``, largest first.

    Two meshes of one flat face, triangulated differently, disagree by their rounding. The plain
    difference then holds skins of no thickness that join up changes lying far apart. So whatever
    a slight shift of ``other`` along any axis covers is taken off to tell the changes apart, and
    each change gets its lost edge back after."""
    import manifold3d
    difference = body - other
    if difference.is_empty():
        return [], 0.0
    shifts = (tolerance*np.vstack([np.eye(3), -np.eye(3)])).tolist()
    core = difference
    for shift in shifts:
        if core.is_empty():
            break
        core = core - other.translate(shift)
    pieces = []
    for part in core.decompose():
        if 2*part.volume() <= 0.01*tolerance*part.surface_area():
            continue  # rounding again
        grown = manifold3d.Manifold.batch_boolean([part, *(part.translate(s) for s in shifts)], manifold3d.OpType.Add)
        piece = difference ^ grown
        if piece.volume() > 0:
            pieces.append(piece)
    return sorted(pieces, key=lambda p: -p.volume()), difference.volume()


def _region_report(piece, change):
    box = piece.bounding_box()
    return {"change": change, "volume": round(piece.volume(), 4),
            "bounds": [[round(v, 4) for v in box[:3]], [round(v, 4) for v in box[3:]]]}


def _feature_changes(before, after, tolerance):
    """Pair up the features of two meshes: same place first, then same size elsewhere."""
    old, new = list(before.features), list(after.features)
    changes = []

    def sideways(f, g):
        offset = g.middle - f.middle
        return float(np.linalg.norm(offset - (offset @ f.axis)*f.axis))

    def alike(f, g):
        return f.kind == g.kind and abs(f.axis @ g.axis) > 0.9999

    def sizes(f):
        report = f.report()
        return {k: report[k] for k in ("diameter", "across_flats", "size", "depth", "height", "through") if k in report}

    def differences(f, g):
        a, b = sizes(f), sizes(g)
        return {k: [a.get(k), b.get(k)] for k in {**a, **b}
                if (np.abs(np.subtract(a[k], b[k])).max() > tolerance if k in a and k in b and k != "through"
                    else a.get(k) != b.get(k))}

    def pair(score, limit):
        options = sorted(((score(f, g), i, j) for i, f in enumerate(old) for j, g in enumerate(new) if alike(f, g)),
                         key=lambda o: o[0])
        used_old, used_new, pairs = set(), set(), []
        for value, i, j in options:
            if value <= limit and i not in used_old and j not in used_new:
                used_old.add(i)
                used_new.add(j)
                pairs.append((old[i], new[j]))
        old[:] = [f for i, f in enumerate(old) if i not in used_old]
        new[:] = [g for j, g in enumerate(new) if j not in used_new]
        return pairs

    near = 5*tolerance
    for f, g in pair(lambda f, g: sideways(f, g) + 1e-6*float(np.linalg.norm(g.middle - f.middle))
                     if sideways(f, g) <= near and abs((g.middle - f.middle) @ f.axis) <= (f.depth + g.depth)/2 + near
                     else np.inf, 2*near):
        differ = differences(f, g)
        if differ:
            changes.append({"change": "resized", "kind": f.kind, "before": f.name, "after": g.name,
                            "center": g.report()["center"], **differ})
    size = lambda f: f.diameter if f.diameter is not None else f.measures["size"][0]
    for f, g in pair(lambda f, g: float(np.linalg.norm(g.middle - f.middle)) if abs(size(f) - size(g)) <= tolerance
                     else np.inf, 1e300):
        changes.append({"change": "moved", "kind": f.kind, "before": f.name, "after": g.name,
                        "by": [round(float(v), 4) for v in g.middle - f.middle], **differences(f, g)})
    # What is left of a kind and lies fairly close is most likely one feature, moved and resized.
    for f, g in pair(lambda f, g: float(np.linalg.norm(g.middle - f.middle)), 0.25*max(before.scale, after.scale)):
        changes.append({"change": "moved and resized", "kind": f.kind, "before": f.name, "after": g.name,
                        "by": [round(float(v), 4) for v in g.middle - f.middle], **differences(f, g)})
    changes += [{"change": "removed", **f.report()} for f in old]
    changes += [{"change": "added", **g.report()} for g in new]
    return changes


class Comparison:
    def __init__(self, before, after, tolerance=0.01):
        from .mesh import to_manifold
        if not tolerance > 0:
            raise CADError("tolerance must be positive")
        self.before, self.after, self.tolerance = before, after, tolerance
        a, b = to_manifold(before), to_manifold(after)
        self.common = a ^ b
        self.added, self.volume_added = _regions(b, a, tolerance)
        self.removed, self.volume_removed = _regions(a, b, tolerance)

    def report(self):
        regions = [(p, "added") for p in self.added] + [(p, "removed") for p in self.removed]
        regions.sort(key=lambda r: -r[0].volume())
        result = {"identical": not regions, "tolerance": self.tolerance,
                  "volume": {"before": float(self.before.volume), "after": float(self.after.volume),
                             "added": self.volume_added, "removed": self.volume_removed},
                  "extents": {"before": self.before.extents.tolist(), "after": self.after.extents.tolist()},
                  "changed_bounds": self.bounds(), "region_count": len(regions),
                  "regions": [_region_report(p, change) for p, change in regions[:MAX_REGIONS]],
                  "features": _feature_changes(detect(self.before), detect(self.after), self.tolerance) if regions else []}
        ignored = self.volume_added + self.volume_removed - sum(p.volume() for p, _ in regions)
        if ignored > max(1e-3, 1e-7*abs(self.before.volume)):
            result["volume_in_thinner_changes"] = ignored
        return result

    def bounds(self):
        """The box around everything that changed, or None."""
        boxes = np.array([p.bounding_box() for p in self.added + self.removed])
        if not len(boxes):
            return None
        return [boxes[:, :3].min(axis=0).round(4).tolist(), boxes[:, 3:].max(axis=0).round(4).tolist()]

    def require_within(self, box):
        """Fail when anything changed outside ``box`` (x0 y0 z0 x1 y1 z1)."""
        low, high = np.minimum(box[:3], box[3:]), np.maximum(box[:3], box[3:])
        slack = self.tolerance
        outside = []
        for change, pieces in (("added", self.added), ("removed", self.removed)):
            for piece in pieces:
                b = np.asarray(piece.bounding_box())
                if (b[:3] < low - slack).any() or (b[3:] > high + slack).any():
                    outside.append(f"{piece.volume():.4g} mm^3 {change} in {b[:3].round(2).tolist()} to {b[3:].round(2).tolist()} (mm)")
        if outside:
            raise CADError(f"{len(outside)} change(s) reach outside the allowed box: " + "; ".join(outside[:5]),
                           hint="the edit touched more than it should; look at cdcad diff --image")

    def picture(self, view="grid", size=900, title=None):
        """PNG of the result: green was added, red was removed."""
        from .mesh import from_manifold
        from .render import render_png
        parts = [] if self.common.is_empty() else [(from_manifold(self.common), SAME)]
        parts += [(from_manifold(p), ADDED) for p in self.added] + [(from_manifold(p), REMOVED) for p in self.removed]
        colours = np.concatenate([np.tile(colour, (len(m.faces), 1)) for m, colour in parts])
        return render_png(trimesh.util.concatenate([m for m, _ in parts]), view, size, title=title, colours=colours)
