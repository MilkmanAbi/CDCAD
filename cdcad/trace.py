"""Outlines from pictures: a logo, a scan, or a photo of a flat object lying on a sheet of paper.

The picture is split into object and background by brightness (or by its transparency), and the
border is followed at sub-pixel positions. A picture has no size of its own, so the real size
must come from somewhere: the sheet the object lies on, a known width or height, or the size of
a pixel. Depth is never guessed: this gives a flat outline.
"""
import math
from pathlib import Path

import numpy as np

from ._common import CADError

MAX_PIXELS = 1600          # longer side worked on
SHEETS = {"a3": (297, 420), "a4": (210, 297), "a5": (148, 210), "letter": (215.9, 279.4), "card": (85.6, 53.98)}
SCALES = ("sheet", "width", "height", "pixel_size")


def read_picture(file):
    """(brightness in [0, 1], alpha mask or None), rows top to bottom, turned as the camera says."""
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        with Image.open(file) as opened:
            image = ImageOps.exif_transpose(opened)
            image.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise CADError(f"Cannot read picture {Path(file).name}: {exc}", hint="use PNG, JPEG, BMP, TIFF or WebP") from exc
    alpha = None
    if "A" in image.getbands() or "transparency" in image.info:
        image = image.convert("RGBA")
        alpha = np.asarray(image.getchannel("A"), dtype=float)/255
        if alpha.min() > 0.5 or alpha.max() < 0.5:
            alpha = None  # not used as a cut-out
        backdrop = Image.new("RGBA", image.size, "white")
        image = Image.alpha_composite(backdrop, image)
    if image.mode.startswith("I") or image.mode == "F":
        values = np.asarray(image, dtype=float)
        low, high = values.min(), values.max()
        grey = (values - low)/(high - low) if high > low else np.zeros_like(values)
    else:
        grey = np.asarray(image.convert("L"), dtype=float)/255
    if min(grey.shape) < 8:
        raise CADError("The picture is smaller than 8 x 8 pixels")
    return grey, alpha


def own_scale(file):
    """Millimetres per pixel that `cdcad cutout --sheet` wrote into its picture, or None."""
    from PIL import Image
    try:
        with Image.open(file) as picture:
            scale = float(picture.info.get("cdcad:pixel_size", "nan"))
    except (OSError, ValueError):
        return None
    return scale if 0 < scale < 1000 else None


def _shrink(values, limit):
    """(values with the longer side at most ``limit``, original pixels per new pixel as [x, y])."""
    from PIL import Image
    rows, cols = values.shape
    factor = limit/max(rows, cols)
    if factor >= 1:
        return values, np.ones(2)
    size = max(8, round(cols*factor)), max(8, round(rows*factor))
    small = Image.fromarray(values.astype(np.float32)).resize(size, Image.Resampling.BOX)
    return np.asarray(small, dtype=float), np.array([cols/size[0], rows/size[1]])


def split_level(values):
    """Otsu's threshold: the brightness that best separates two groups of pixels."""
    counts, edges = np.histogram(values, bins=256)
    middles = (edges[1:] + edges[:-1])/2
    below = np.cumsum(counts)
    above = below[-1] - below
    total = np.cumsum(counts*middles)
    with np.errstate(divide="ignore", invalid="ignore"):
        spread = below*above*(total/below - (total[-1] - total)/above)**2
    spread = np.nan_to_num(spread)
    best = np.flatnonzero(spread >= spread.max()*(1 - 1e-9))  # a two-tone picture has a whole range
    return float(edges[1:][best].mean())


def find_sheet(grey):
    """Corners of the bright sheet in a photo, as pixel [x, y]: top left, top right, bottom right,
    bottom left."""
    from scipy import ndimage
    from shapely.geometry import MultiPoint
    small, step = _shrink(grey, 900)
    small = ndimage.gaussian_filter(small, 1.5)
    labels, count = ndimage.label(small > split_level(small))
    help_text = "photograph a white sheet on a darker surface with all four corners in view, or give corners"
    if not count:
        raise CADError("No sheet found in the picture", hint=help_text)
    sheet = ndimage.binary_fill_holes(labels == 1 + int(np.argmax(np.bincount(labels.ravel())[1:])))
    if sheet[0].any() or sheet[-1].any() or sheet[:, 0].any() or sheet[:, -1].any():
        raise CADError("The bright area reaches the edge of the picture, so the sheet's corners are not all visible", hint=help_text)
    if sheet.mean() < 0.05:
        raise CADError("The largest bright area is too small to be the sheet", hint=help_text)
    rim = np.argwhere(sheet & ~ndimage.binary_erosion(sheet))[:, ::-1].astype(float)
    hull = np.asarray(MultiPoint(rim).convex_hull.exterior.coords)[:-1]
    corners = [p for p in hull]
    while len(corners) > 4:  # drop the corner that cuts off the least area
        lost = [abs(np.linalg.det([corners[i] - corners[i-1], corners[(i+1) % len(corners)] - corners[i]]))
                for i in range(len(corners))]
        corners.pop(int(np.argmin(lost)))
    if len(corners) < 4:
        raise CADError("No sheet found in the picture", hint=help_text)
    # The middle of each side gives a better line than the (worn, blurred) corners themselves.
    lines = []
    for i in range(4):
        a, b = corners[i], corners[(i+1) % 4]
        along = (b - a)/np.linalg.norm(b - a)
        t = (rim - a) @ along/np.linalg.norm(b - a)
        off = np.abs((rim - a) @ np.array([-along[1], along[0]]))
        side = rim[(t > 0.1) & (t < 0.9) & (off < 0.02*max(small.shape))]
        if len(side) < 10:
            raise CADError("The sheet's sides are not straight enough to measure", hint=help_text)
        middle = side.mean(axis=0)
        direction = np.linalg.svd(side - middle)[2][0]
        outward = np.array([-direction[1], direction[0]])
        if outward @ (middle - rim.mean(axis=0)) < 0:
            outward = -outward
        # These are the centres of the outermost pixels; the paper ends half a pixel further.
        lines.append((middle + 0.5*outward, direction))
    found = []
    for i in range(4):
        (p, d), (q, e) = lines[i-1], lines[i]
        t = np.linalg.solve(np.column_stack([d, -e]), q - p)[0]
        found.append(p + t*d)
    return order_corners((np.array(found) + 0.5)*step - 0.5)


def order_corners(corners):
    corners = np.asarray(corners, dtype=float)
    middle = corners.mean(axis=0)
    corners = corners[np.argsort(np.arctan2(corners[:, 1]-middle[1], corners[:, 0]-middle[0]))]
    return np.roll(corners, -int(np.argmin(corners.sum(axis=1))), axis=0)


def flatten(grey, corners, size):
    """The sheet seen straight from above: (picture, size of one of its pixels)."""
    from scipy import ndimage
    corners = np.asarray(corners, dtype=float)
    across = np.linalg.norm(corners[1]-corners[0]) + np.linalg.norm(corners[2]-corners[3])
    down = np.linalg.norm(corners[3]-corners[0]) + np.linalg.norm(corners[2]-corners[1])
    w, h = size
    if (across > down) != (w > h):
        w, h = h, w
    pixel = max(w, h)/min(MAX_PIXELS, max(across, down)/2)
    cols, rows = round(w/pixel), round(h/pixel)
    target = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=float)
    matrix, right = [], []
    for (x, y), (u, v) in zip(target, corners):  # the projection that takes sheet to picture
        matrix += [[x, y, 1, 0, 0, 0, -u*x, -u*y], [0, 0, 0, x, y, 1, -v*x, -v*y]]
        right += [u, v]
    try:
        m = np.append(np.linalg.solve(np.array(matrix), np.array(right)), 1).reshape(3, 3)
    except np.linalg.LinAlgError as exc:
        raise CADError("The four corners do not form a sheet; give them as [x, y] pixels") from exc
    x, y = np.meshgrid((np.arange(cols) + 0.5)*pixel, (np.arange(rows) + 0.5)*pixel)
    u, v, s = np.tensordot(m, np.stack([x, y, np.ones_like(x)]), axes=1)
    return ndimage.map_coordinates(grey, [v/s, u/s], order=1, mode="nearest"), pixel


def outlines(values):
    """Closed loops around the area where ``values`` > 0, as arrays of [column, row] positions
    (marching squares with linear interpolation). Loops around an area and around a hole in it
    run in opposite directions."""
    values = np.pad(np.where(values == 0, -1e-12, values), 1, constant_values=-1e-6)
    rows, cols = values.shape
    inside = values > 0
    a, b, c, d = inside[:-1, :-1], inside[:-1, 1:], inside[1:, 1:], inside[1:, :-1]
    code = a + 2*b + 4*c + 8*d
    middle = (values[:-1, :-1] + values[:-1, 1:] + values[1:, 1:] + values[1:, :-1]) > 0
    code = np.where(((code == 5) | (code == 10)) & middle, code + 16, code)
    i, j = np.nonzero((code > 0) & (code != 15))
    code = code[i, j]
    offset = rows*cols
    # An id for each grid edge: T(op) and B(ottom) lie along a row, L(eft) and R(ight) along a column.
    edge = {"T": i*cols + j, "B": (i+1)*cols + j, "L": offset + i*cols + j, "R": offset + i*cols + j + 1}
    steps = {1: ["LT"], 2: ["TR"], 3: ["LR"], 4: ["RB"], 5: ["LT", "RB"], 6: ["TB"], 7: ["LB"], 8: ["BL"], 9: ["BT"],
             10: ["TR", "BL"], 11: ["BR"], 12: ["RL"], 13: ["RT"], 14: ["TL"], 21: ["RT", "LB"], 26: ["TL", "BR"]}
    following = {}
    for value, moves in steps.items():
        cells = np.flatnonzero(code == value)
        for start, end in moves:
            following.update(zip(edge[start][cells].tolist(), edge[end][cells].tolist()))
    loops = []
    while following:
        start, current = following.popitem()
        loop = [start]
        while current != start:
            loop.append(current)
            current = following.pop(current)
        ids = np.array(loop)
        upright = ids >= offset
        r, k = np.divmod(np.where(upright, ids - offset, ids), cols)
        first, second = values[r, k], values[r + upright, k + ~upright]
        t = first/(first - second)
        loops.append(np.column_stack([k + np.where(upright, 0, t), r + np.where(upright, t, 0)]) - 1)
    return loops


class Regular:
    """A rounded rectangle; a circle and a slot are the ones without straight sides."""

    def __init__(self, x):
        self.centre, self.turn = np.array(x[:2]), float(x[2])
        self.size = np.abs(x[3:5])
        self.radius = float(np.clip(abs(x[5]), 0, self.size.min()/2))

    def off(self, points):
        """Signed distance of points from the outline."""
        c, s = math.cos(self.turn), math.sin(self.turn)
        x, y = (points - self.centre).T
        q = np.abs(np.column_stack([c*x + s*y, c*y - s*x])) - self.size/2 + self.radius
        return np.hypot(*np.maximum(q, 0).T) + np.minimum(q.max(axis=1), 0) - self.radius

    def ring(self):
        """Corner points, 32 to a quarter turn, which hold the same area as the true arcs."""
        a = np.linspace(0, math.pi/2, 33)
        quarter = self.radius*np.column_stack([np.cos(a), np.sin(a)])*math.sqrt(a[1]/math.sin(a[1]))
        w, h = self.size/2 - self.radius
        parts = [np.array([[c, -s], [s, c]]) @ quarter.T for c, s in ((1, 0), (0, 1), (-1, 0), (0, -1))]
        points = np.vstack([p.T + m for p, m in zip(parts, ((w, h), (-w, h), (-w, -h), (w, -h)))])
        c, s = math.cos(self.turn), math.sin(self.turn)
        return points @ np.array([[c, s], [-s, c]]) + self.centre

    def report(self, scale, shift):
        long, short = sorted(self.size*scale, reverse=True)
        turn = math.degrees(self.turn) + (0 if self.size[0] >= self.size[1] else 90)
        place = {"center": (self.centre*scale + shift).round(4).tolist()}
        if long - short < 1e-9:
            if self.radius > short/scale/2 - 1e-9:
                return {"shape": "circle", "diameter": round(short, 4), **place}
        kind = "slot" if self.radius > 0.4999*short/scale else "rectangle"
        return {"shape": kind, "size": [round(long, 4), round(short, 4)], **({} if kind == "slot" else {"corner_radius": round(self.radius*scale, 4)}),
                **place, "angle": round((turn + 90) % 180 - 90, 3)}


def regular(ring):
    """The circle, slot or (rounded) rectangle that a ring of pixel positions is, or None. It must
    fit everywhere to about a pixel."""
    from scipy.optimize import least_squares
    from shapely.geometry import Polygon
    area = Polygon(ring).area
    if len(ring) < 12 or area < 40:
        return None
    around = np.vstack([ring, ring[:1]])
    long = np.linalg.norm(np.diff(around, axis=0), axis=1)
    at = np.linspace(0, long.sum(), 400, endpoint=False)
    points = np.column_stack([np.interp(at, np.r_[0, np.cumsum(long)], around[:, k]) for k in (0, 1)])
    corners = np.asarray(Polygon(points).minimum_rotated_rectangle.exterior.coords)[:4]
    side, other = corners[1] - corners[0], corners[2] - corners[1]
    w, h = np.linalg.norm(side), np.linalg.norm(other)
    middle, turn = corners.mean(axis=0), math.atan2(side[1], side[0])
    if area < 0.7*w*h:
        return None
    radius = math.sqrt(max(w*h - area, 0)/(4 - math.pi))
    # The simplest shape that fits: a circle, a slot, then a rectangle with its own corners.
    d = math.sqrt(4*area/math.pi)
    ways = [(lambda x: Regular([x[0], x[1], 0, x[2], x[2], x[2]/2]), [*middle, d]),
            (lambda x: Regular([*x[:5], min(abs(x[3]), abs(x[4]))/2]), [*middle, turn, w, h]),
            (lambda x: Regular(x), [*middle, turn, w, h, min(radius, 0.49*min(w, h))])]
    for build, start in ways:
        fit = build(least_squares(lambda x: build(x).off(points), start, loss="soft_l1", f_scale=0.3, x_scale=np.maximum(np.abs(start), 0.01), max_nfev=60).x)
        off = np.abs(fit.off(points))
        if off.max() < 1.2 and np.sqrt((off**2).mean()) < 0.4 and fit.size.min() > 4:
            return fit
    return None


def trace(file, node):
    """(outline as a shapely geometry in the recipe's units, details for a report and a preview)."""
    from scipy import ndimage
    from shapely import affinity
    from shapely.geometry import Point, Polygon
    from shapely.validation import make_valid
    from ._profiles import polygonal, polygons
    given = [key for key in SCALES if key in node]
    if len(given) != 1:
        raise CADError("trace needs the real size: exactly one of " + ", ".join(SCALES),
                       hint="for example width: 40, or sheet: [210, 297] for a photo of an object on A4 paper")
    if "corners" in node and "sheet" not in node:
        raise CADError("corners go with sheet: they are where the sheet's corners are in the picture")
    grey, alpha = read_picture(file)
    details = {"picture": [grey.shape[1], grey.shape[0]]}
    pixel, step = 1.0, np.ones(2)
    if "sheet" in node:
        corners = order_corners(node["corners"]) if "corners" in node else find_sheet(grey)
        details["corners"] = corners.round(1).tolist()
        values, pixel = flatten(grey, corners, node["sheet"])
        alpha = None
    elif alpha is not None:
        margin = 4 + math.ceil(4*node.get("blur", 1.0))  # a cut-out often touches the picture's edge
        values, step = _shrink(np.pad(1 - alpha, margin, constant_values=1.0), MAX_PIXELS)
    else:
        values, step = _shrink(grey, MAX_PIXELS)
    values = ndimage.gaussian_filter(values, node.get("blur", 1.0)) if node.get("blur", 1.0) else values
    if np.ptp(values) < 0.02:
        raise CADError("The picture is one even colour; there is nothing to trace")
    edge = max(1, round(0.015*min(values.shape))) if "sheet" in node else 0
    level = node.get("threshold", 0.5 if alpha is not None else
                     split_level(values[edge:values.shape[0]-edge, edge:values.shape[1]-edge]))
    frame = np.concatenate([values[edge], values[-1-edge], values[:, edge], values[:, -1-edge]])
    dark = bool(np.median(frame) > level) != node.get("invert", False)  # the object is whatever the frame is not
    field = level - values if dark else values - level
    if edge:  # the rim of the sheet is shadow and table, not object
        field[:edge], field[-edge:], field[:, :edge], field[:, -edge:] = (-1e-6,)*4
    shapes = []
    for loop in outlines(field):
        if len(loop) < 4:
            continue
        x, y = ((loop + 0.5)*step).T
        turn = float(np.sum(x*np.roll(y, -1) - np.roll(x, -1)*y))/2
        shapes.append((abs(turn), turn, np.column_stack([x, -y])))
    if not shapes:
        raise CADError("Nothing stands out from the background", hint="set threshold (0 to 1), or invert")
    shapes.sort(key=lambda s: -s[0])
    outer = shapes[0][1] > 0
    points = np.vstack([s[2] for s in shapes[:200]])
    extent = np.ptp(points, axis=0)
    scale = {"sheet": pixel, "pixel_size": node.get("pixel_size"), "width": node.get("width", 0)/extent[0],
             "height": node.get("height", 0)/extent[1]}[given[0]]
    speck = node["min_area"]/scale**2 if "min_area" in node else 2e-4*shapes[0][0]
    geometry, fitted, slack = None, [], node["tolerance"]/scale if "tolerance" in node else 0.35*float(step.max())
    for area, turn, ring in shapes:  # largest first, so a hole comes after its outline
        if area < max(speck, 4):
            break
        if (turn > 0) != outer and not node.get("holes", True):
            continue
        exact = regular(ring/step[0]) if node.get("regular", False) and abs(step[0]/step[1] - 1) < 0.01 else None
        if exact:
            exact.centre, exact.size, exact.radius = exact.centre*step[0], exact.size*step[0], exact.radius*step[0]
            fitted.append((exact, (turn > 0) == outer))
        ring = Polygon(exact.ring() if exact else ring)
        ring = ring if exact or not node.get("regular", False) else ring.simplify(slack)
        ring = ring if ring.is_valid else make_valid(ring)
        geometry = ring if geometry is None else geometry.union(ring) if (turn > 0) == outer else geometry.difference(ring)
    if geometry is None:
        raise CADError("Everything found is smaller than min_area")
    geometry = geometry if node.get("regular", False) else geometry.simplify(slack)
    geometry = polygonal(geometry if geometry.is_valid else make_valid(geometry))
    if node.get("largest", False):
        geometry = max(polygons(geometry), key=lambda p: p.area)
        fitted = [f for f in fitted if Polygon(geometry.exterior).contains(Point(f[0].centre))]
    details.update(threshold=round(level, 4), object="dark" if dark else "light", flat=values, step=step)
    details["pixel_outline"] = geometry
    if given[0] in ("width", "height"):  # measure what is kept, not the specks that were dropped
        x0, y0, x1, y1 = geometry.bounds
        scale = node[given[0]]/((x1-x0) if given[0] == "width" else (y1-y0))
    geometry = affinity.scale(geometry, scale, scale, origin=(0, 0))
    if node.get("center", True):
        x0, y0, x1, y1 = geometry.bounds
        geometry = affinity.translate(geometry, -(x0+x1)/2, -(y0+y1)/2)
    details["pixel_size"] = scale
    if node.get("regular", False):
        shift = np.array([-(x0+x1)/2, -(y0+y1)/2]) if node.get("center", True) else np.zeros(2)
        details["regular"] = [{**s.report(scale, shift), "is": "outline" if solid else "opening"} for s, solid in fitted]
    return geometry, details


def preview(details):
    """PNG of the (straightened) picture with the traced outline drawn on it."""
    import io
    from PIL import Image, ImageDraw
    from ._profiles import polygons
    image = Image.fromarray((np.clip(details["flat"], 0, 1)*255).astype(np.uint8)).convert("RGB")
    draw = ImageDraw.Draw(image)
    for polygon in polygons(details["pixel_outline"]):
        for ring in [polygon.exterior, *polygon.interiors]:
            draw.line([(x/details["step"][0], -y/details["step"][1]) for x, y in ring.coords], fill=(230, 40, 40), width=2)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
