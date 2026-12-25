"""What a straight-on or tilted view of a mesh shows, pixel by pixel, without OpenGL.

``Raster`` keeps, for each pixel, the nearest triangle and how far away it is. Pictures, outlines,
cutaways and the measurements of ``cdcad views`` are all read from those two arrays, so a picture
and the numbers next to it cannot disagree.
"""
import math

import numpy as np

CREASE = math.radians(25)      # neighbouring triangles that turn less than this are one smooth surface
CHUNK = 1_000_000              # most pixel candidates held in memory at once
FAR = np.inf


class Raster:
    """One view of a mesh on a ``width`` x ``height`` grid. ``centre`` is the model point in the
    middle of the picture and ``scale`` is pixels per millimetre. ``face`` is -1 where there is
    nothing. ``cut``, a (normal, offset) plane, removes everything on the side its normal points to."""

    def __init__(self, mesh, forward, right, up, width, height, centre, scale, cut=None, culled=False):
        self.mesh, self.forward, self.right, self.up = mesh, forward, right, up
        self.width, self.height, self.centre, self.scale, self.cut = width, height, np.asarray(centre, dtype=float), scale, cut
        self.x0, self.y0 = width/2, height/2
        v = mesh.vertices - self.centre
        self.px = self.x0 + (v @ right)*scale
        self.py = self.y0 - (v @ up)*scale
        self.pz = v @ forward + self.centre @ forward
        self.facing = mesh.face_normals @ forward
        use = np.flatnonzero(self.facing < 0) if culled and cut is None else np.arange(len(mesh.faces))
        if cut is not None:
            normal, offset = np.asarray(cut[0], dtype=float), float(cut[1])
            use = use[(mesh.vertices @ normal)[mesh.faces[use]].min(axis=1) < offset]
            # Height above the plane as a function of column, row and depth.
            gx, gy, gz = normal @ right/scale, -(normal @ up)/scale, normal @ forward
            self.above = (gx, gy, gz, normal @ self.centre - offset - gx*self.x0 - gy*self.y0 - gz*(self.centre @ forward))
        self.depth = np.full(width*height, FAR)
        self.face = np.full(width*height, -1, dtype=np.int32)
        # Surfaces left behind the cut minus surfaces entered: positive where the cut is in material.
        self.inside = np.zeros(width*height, dtype=np.int32) if cut is not None else None
        self._fill(use)
        self.depth, self.face = self.depth.reshape(height, width), self.face.reshape(height, width)

    def _fill(self, use):
        x, y, z = (values[self.mesh.faces[use]] for values in (self.px, self.py, self.pz))
        area = (x[:, 1]-x[:, 0])*(y[:, 2]-y[:, 0]) - (x[:, 2]-x[:, 0])*(y[:, 1]-y[:, 0])
        # Pixel centres are at .5. A triangle has the centres from its upper and left side up to, but
        # not on, its lower and right side, so triangles that share a side never both have a pixel.
        top = np.clip(np.ceil(y.min(axis=1) - 0.5), 0, self.height).astype(np.int64)
        end = np.clip(np.ceil(y.max(axis=1) - 0.5), 0, self.height).astype(np.int64)
        keep = (np.abs(area) > 1e-9) & (end > top)
        use, x, y, z, area, top, end = (a[keep] for a in (use, x, y, z, area, top, end))
        if not len(use):
            return
        # The plane of each triangle: z = z0 + gx*(px - x0) + gy*(py - y0)
        gx = ((z[:, 1]-z[:, 0])*(y[:, 2]-y[:, 0]) - (z[:, 2]-z[:, 0])*(y[:, 1]-y[:, 0]))/area
        gy = ((z[:, 2]-z[:, 0])*(x[:, 1]-x[:, 0]) - (z[:, 1]-z[:, 0])*(x[:, 2]-x[:, 0]))/area
        rows = end - top
        low, high = z.min(axis=1), z.max(axis=1)
        for first, last in _chunks(rows, CHUNK//8):
            part = slice(first, last)
            owner = np.repeat(np.arange(first, last), rows[part])
            row = _count_up(rows[part]) + top[owner]
            cy = row + 0.5
            left, right = np.full(len(owner), np.inf), np.full(len(owner), -np.inf)
            for a, b in ((0, 1), (1, 2), (2, 0)):
                # Always from the upper end: two triangles then get the same crossing on the side
                # they share, and no pixel falls between them.
                down = (y[owner, a] < y[owner, b]) | ((y[owner, a] == y[owner, b]) & (x[owner, a] < x[owner, b]))
                a, b = np.where(down, a, b), np.where(down, b, a)
                ya, yb, xa, xb = y[owner, a], y[owner, b], x[owner, a], x[owner, b]
                crosses = (ya <= cy) & (yb > cy)
                with np.errstate(divide="ignore", invalid="ignore"):
                    at = xa + (cy - ya)*(xb - xa)/(yb - ya)
                left = np.where(crosses & (at < left), at, left)
                right = np.where(crosses & (at > right), at, right)
            begin = np.clip(np.ceil(np.where(np.isfinite(left), left, 0) - 0.5), 0, self.width).astype(np.int64)
            stop = np.clip(np.ceil(np.where(np.isfinite(right), right, 0) - 0.5), 0, self.width).astype(np.int64)
            count = np.maximum(stop - begin, 0)
            for s, e in _chunks(count, CHUNK):
                span = np.repeat(np.arange(s, e), count[s:e])
                if not len(span):
                    continue
                column = _count_up(count[s:e]) + begin[span]
                tri = owner[span]
                depth = z[tri, 0] + gx[tri]*(column + 0.5 - x[tri, 0]) + gy[tri]*(cy[span] - y[tri, 0])
                depth = np.clip(depth, low[tri], high[tri])
                self._keep_nearest(row[span]*self.width + column, depth, use[tri])

    def _keep_nearest(self, pixel, depth, face):
        if self.cut is not None:
            gx, gy, gz, rest = self.above
            beyond = gx*(pixel % self.width + 0.5) + gy*(pixel//self.width + 0.5) + gz*depth + rest <= 0
            pixel, depth, face = pixel[beyond], depth[beyond], face[beyond]
            self.inside += np.bincount(pixel, np.sign(self.facing[face]), minlength=len(self.inside)).astype(np.int32)
        better = depth < self.depth[pixel]
        pixel, depth, face = pixel[better], depth[better], face[better]
        order = np.argsort(-depth, kind="stable")  # the last write to a pixel wins, so write the nearest last
        pixel = pixel[order]
        self.depth[pixel], self.face[pixel] = depth[order], face[order]

    @property
    def solid(self):
        """Pixels where something is drawn."""
        return self.face >= 0

    @property
    def section(self):
        """Pixels where the cut goes through material. Counting surfaces, rather than looking at the
        nearest one, keeps this right where parts touch or overlap."""
        return self.inside.reshape(self.depth.shape) > 0 if self.cut is not None else np.zeros_like(self.solid)

    def pixel(self, points):
        """(x, y) picture positions of model points."""
        offset = np.asarray(points, dtype=float) - self.centre
        return np.stack([self.x0 + (offset @ self.right)*self.scale, self.y0 - (offset @ self.up)*self.scale], axis=-1)

    def lines(self, smooth):
        """Pixels on an edge: where the outline ends, the surface turns sharply, or one part of the
        model stands in front of another. ``smooth`` numbers each triangle's smooth surface."""
        section = self.section
        label = np.where(self.solid, smooth[self.face], -1)
        label[section] = -2
        depth = np.where(self.solid & ~section, self.depth, 0)
        # How much depth may change from one pixel to the next on the surface itself.
        slope = np.sqrt(np.clip(1 - self.facing**2, 0, 1))/np.maximum(np.abs(self.facing), 0.02)
        steep = np.where(self.solid & ~section, slope[self.face], 0)/self.scale
        found = np.zeros(label.shape, dtype=bool)
        for here, there in (((slice(None), slice(None, -1)), (slice(None), slice(1, None))),
                            ((slice(None, -1), slice(None)), (slice(1, None), slice(None)))):
            jump = np.abs(depth[here] - depth[there]) > 2*np.maximum(steep[here], steep[there]) + 1.5/self.scale
            edge = (label[here] != label[there]) | (jump & (label[here] >= 0))
            found[here] |= edge
        return found


def _count_up(counts):
    """0..n-1 for each n in counts, one after the other."""
    total = int(counts.sum())
    return np.arange(total) - np.repeat(np.cumsum(counts) - counts, counts)


def _chunks(counts, limit):
    """Slices of ``counts`` that add up to about ``limit`` each."""
    if not len(counts):
        return
    group = np.cumsum(counts)//limit
    cuts = np.flatnonzero(np.diff(group)) + 1
    yield from zip([0, *cuts.tolist()], [*cuts.tolist(), len(counts)])


def smooth_surfaces(mesh, crease=CREASE):
    """A number per triangle: the same for triangles joined without a sharp edge."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    pairs = mesh.face_adjacency[mesh.face_adjacency_angles < crease]
    count = len(mesh.faces)
    links = coo_matrix((np.ones(len(pairs), dtype=np.int8), (pairs[:, 0], pairs[:, 1])), shape=(count, count))
    return connected_components(links, directed=False)[1]
