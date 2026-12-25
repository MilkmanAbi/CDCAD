"""The six sides of a model as flat drawings with measurements.

Each side is described the way a person holding the part would: how wide and high it is, which
flat levels show and how deep they lie, and where the holes and bosses are, measured from the
lower-left corner. The same facts come as JSON, plain text, a character map, a PNG or an SVG,
so a reader can take the simplest one that answers its question.

Which way round a side is seen comes from ``render._basis`` and what is visible comes from
``raster.Raster``, the same sources as the pictures of ``cdcad render``.
"""
import io
import math

import numpy as np

from ._common import CADError, UNITS
from .features import _number, _numbers, detect
from .raster import Raster, smooth_surfaces
from .render import INK, SIDES, _basis, _font
from .units import convert, shown

PIXELS = 700          # longest side of the grid that decides what is visible
STRAIGHT = 0.99999    # a surface this square to the view is flat, a feature this parallel is seen straight on
MAX_LEVELS = 12


def _axis(direction):
    index = int(np.argmax(np.abs(direction)))
    return ("+" if direction[index] > 0 else "-") + "XYZ"[index]


class Side:
    """What one side shows. Lengths are millimetres; ``at`` positions count from the lower-left corner."""

    def __init__(self, name, found, culled, unit="mm"):
        mesh = found.mesh
        self.unit = unit  # of what is reported and written; everything kept here is mm
        self.name, self.found, self.culled = name, found, culled
        self.forward, self.right, self.up = _basis(name)
        points = mesh.vertices @ np.column_stack([self.right, self.up, self.forward])
        self.low, high = points.min(axis=0), points.max(axis=0)
        self.width, self.height, self.deep = high - self.low
        self.corner = np.column_stack([self.right, self.up, self.forward]) @ self.low
        self.raster = self.view(PIXELS/max(self.width, self.height, 1e-9))
        self.pixels = max(int(self.raster.solid.sum()), 1)
        self._levels()
        self._features()

    def view(self, scale):
        """This side drawn at ``scale`` pixels per millimetre with one empty pixel around it."""
        size = [max(int(math.ceil(length*scale)), 1) + 2 for length in (self.width, self.height)]
        mesh = self.found.mesh
        return Raster(mesh, self.forward, self.right, self.up, *size, mesh.bounds.mean(axis=0), scale, culled=self.culled)

    def flat(self, points):
        """Model points as (from left, from bottom, depth)."""
        return np.atleast_2d(points) @ np.column_stack([self.right, self.up, self.forward]) - self.low

    def _levels(self):
        mesh, raster = self.found.mesh, self.raster
        shown = np.bincount(raster.face[raster.solid], minlength=len(mesh.faces))
        square = np.flatnonzero((shown > 0) & (raster.facing < -STRAIGHT))
        self.levels, self.more_levels = [], 0
        self.level_of = np.full(len(mesh.faces), -1)
        if len(square):
            depth = self.flat(mesh.triangles_center[square])[:, 2]
            order = np.argsort(depth, kind="stable")
            steps = np.diff(depth[order]) > max(1e-4*self.found.scale, 1e-6)
            group = np.zeros(len(square), dtype=int)
            group[order] = np.concatenate([[0], np.cumsum(steps)])
            total = np.bincount(group, shown[square])
            keep = [g for g in range(len(total)) if total[g] >= max(5e-4*self.pixels, 4)]
            if len(keep) > MAX_LEVELS:
                largest = sorted(keep, key=lambda g: -total[g])[:MAX_LEVELS]
                keep = [g for g in keep if g in largest]
            self.more_levels = len(total) - len(keep)
            rows, columns = np.nonzero(raster.solid)
            owner = np.full(len(mesh.faces), -1)
            owner[square] = group
            pixel_group = owner[raster.face[rows, columns]]
            for number, g in enumerate(keep):
                faces = square[group == g]
                self.level_of[faces] = number
                mine = pixel_group == g
                x, y = columns[mine] - 1, raster.height - 2 - rows[mine]
                seen = np.array([x.min(), y.min(), x.max() + 1, y.max() + 1])/raster.scale
                corners = self.flat(mesh.triangles[faces].reshape(-1, 3))
                exact = np.concatenate([corners[:, :2].min(axis=0), corners[:, :2].max(axis=0)])
                box = np.where(np.abs(exact - seen) <= 2.5/raster.scale, exact, np.round(seen, 1))  # partly hidden: as seen
                names = [f.name for f in self.found.faces if f.normal @ self.forward < -STRAIGHT and np.isin(f.faces, faces).any()]
                self.levels.append({"depth": _number(np.average(depth[group == g], weights=shown[faces])), "faces": names,
                                    "box": _numbers(box), "percent": round(100*float(total[g])/self.pixels, 1)})
        rest = raster.solid & (self.level_of[raster.face] < 0)
        self.sloped = round(100*float(rest.sum())/self.pixels, 1)
        self.sloped_depth = self._range(np.unique(raster.face[rest])) if rest.any() else None

    def _range(self, faces):
        depth = self.flat(self.found.mesh.triangles[faces].reshape(-1, 3))[:, 2]
        return _numbers([depth.min(), depth.max()])

    def _features(self):
        self.features = []
        fine = max(1e-3*self.found.scale, 1.5/self.raster.scale)
        for f in self.found.features:
            along = float(f.axis @ self.forward)
            if abs(along) < STRAIGHT:
                continue
            near = f.lo if along > 0 else f.hi
            # Just inside the rim, nothing may stand in front of the end that faces the viewer.
            rim = f.centre + (f.ring - f.centre)*0.96
            rim = np.concatenate([rim, (rim + np.roll(rim, -1, axis=0))/2])
            start = self.flat(f.point(rim, near.at(rim)))
            x, y = (start[:, 0]*self.raster.scale + 1).astype(int), (self.raster.height - 1 - start[:, 1]*self.raster.scale).astype(int)
            x, y = np.clip(x, 0, self.raster.width - 1), np.clip(y, 0, self.raster.height - 1)
            free = self.raster.depth[y, x] - self.low[2] >= start[:, 2] - fine
            if free.mean() < 0.5:
                continue
            ring = self.flat(f.point(f.ring, near.c))
            item = {"name": f.name, "at": _numbers(self.flat(f.middle)[0, :2]), "starts": max(_number(start[:, 2].min()), 0.0)}
            if f.diameter is None:
                item["box"] = _numbers([*ring[:, :2].min(axis=0), *ring[:, :2].max(axis=0)])
            report = f.report()
            for key in ("diameter", "across_flats", "size", "corner_radius", "height", "depth", "through"):
                if key in report:
                    item[key] = report[key]
            item["model"] = report["center"]
            self.features.append((f, item))

    def report(self):
        result = {"side": self.name, "size": _numbers([self.width, self.height]), "right": _axis(self.right), "up": _axis(self.up),
                  "corner": _numbers(self.corner), "levels": self.levels}
        if self.more_levels:
            result["smaller_levels"] = self.more_levels
        if self.sloped:
            result["sloped_or_curved"] = {"percent": self.sloped, "depth": self.sloped_depth}
        result["features"] = [item for _, item in self.features]
        return convert(result, self.unit)

    # ---- text

    def text(self):
        show = lambda values: ", ".join(f"{v:g}" for v in values)
        facts = self.report()
        lines = [f"{self.name.upper()}: {facts['size'][0]:g} wide ({_axis(self.right)}), {facts['size'][1]:g} high ({_axis(self.up)}); "
                 f"its lower-left corner is model ({show(facts['corner'])})"]
        for level in facts["levels"]:
            names = f" ({', '.join(level['faces'])})" if level["faces"] else ""
            lines.append(f"  flat at depth {level['depth']:g}{names}: within [{show(level['box'][:2])}] to [{show(level['box'][2:])}], "
                         f"{level['percent']:g}% of this side")
        if self.more_levels:
            lines.append(f"  and {self.more_levels} smaller flat levels")
        if self.sloped:
            lines.append(f"  sloped or curved: {self.sloped:g}% of this side, depth "
                         f"{' to '.join(f'{v:g}' for v in facts['sloped_or_curved']['depth'])}")
        for f, item in zip([f for f, _ in self.features], facts["features"]):
            lines.append(f"  {f.name}: {_describe(f, item, self.unit)} at [{show(item['at'])}]"
                         + (f", starts at depth {item['starts']:g}" if item["starts"] else "") + f"; model ({show(item['model'])})")
        if not self.features:
            lines.append("  no holes or bosses recognised here")
        return "\n".join(lines)

    def map(self, columns=64):
        """The side as characters: a digit is a flat level, ~ sloped or curved, . nothing there."""
        cell = max(self.width/columns, self.height/80, 1e-9)
        columns, rows = max(round(self.width/cell), 1), max(round(self.height/(2*cell)), 1)  # characters are twice as high as wide
        raster, symbols = self.raster, "0123456789abcdef"
        x = (((np.arange(columns) + 0.5)*self.width/columns)*raster.scale + 1).astype(int)
        y = (((np.arange(rows) + 0.5)*self.height/rows)*raster.scale + 1).astype(int)
        faces = raster.face[np.ix_(np.clip(y, 0, raster.height - 1), np.clip(x, 0, raster.width - 1))]
        grid = [["." if face < 0 else symbols[self.level_of[face]] if self.level_of[face] >= 0 else "~" for face in row] for row in faces]
        legend = [f"{symbols[i]} = depth {shown(level['depth'], self.unit):g}" for i, level in enumerate(self.levels)]
        for (f, item), letter in zip(self.features, "ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
            column = min(int(item["at"][0]/self.width*columns), columns - 1)
            row = min(int((1 - item["at"][1]/self.height)*rows), rows - 1)
            while column < columns - 1 and grid[row][column].isupper():
                column += 1
            grid[row][column] = letter
            legend.append(f"{letter} = {f.name}")
        return "\n".join(["".join(row) for row in grid] + ["~ = sloped or curved, . = nothing; " + ", ".join(legend)])

    # ---- drawing

    def outline(self):
        """Visible edges as (n, 4) line pieces x0, y0, x1, y1 from the lower-left corner."""
        mesh, raster = self.found.mesh, self.raster
        pairs, facing = mesh.face_adjacency, raster.facing
        turns = (facing[pairs[:, 0]] < -1e-6) != (facing[pairs[:, 1]] < -1e-6)
        edges = mesh.face_adjacency_edges[(mesh.face_adjacency_angles >= math.radians(25)) | turns]
        if not mesh.is_watertight:
            from trimesh.grouping import group_rows
            edges = np.concatenate([edges, mesh.edges_sorted[group_rows(mesh.edges_sorted, require_count=1)]])
        flat = self.flat(mesh.vertices)
        a, b = flat[edges[:, 0]], flat[edges[:, 1]]
        length = np.linalg.norm((b - a)[:, :2], axis=1)
        seen = length > 1e-6
        a, b, length = a[seen], b[seen], length[seen]
        count = np.clip((length*raster.scale/3).astype(int), 1, 200)
        owner = np.repeat(np.arange(len(a)), count)
        step = np.arange(len(owner)) - np.repeat(np.cumsum(count) - count, count)
        middle = a[owner] + (b - a)[owner]*((step + 0.5)/count[owner])[:, None]
        padded = np.pad(raster.depth, 1, constant_values=np.inf)
        x, y = (middle[:, 0]*raster.scale + 2).astype(int), (raster.height - middle[:, 1]*raster.scale).astype(int)
        behind = np.full(len(middle), -np.inf)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                behind = np.maximum(behind, padded[np.clip(y + dy, 0, raster.height + 1), np.clip(x + dx, 0, raster.width + 1)])
        visible = behind - self.low[2] >= middle[:, 2] - max(1e-3*self.found.scale, 1e-6)
        # Neighbouring visible pieces of one edge become one line.
        starts = visible & ~(np.roll(visible, 1) & (step > 0))
        ends = visible & ~(np.roll(visible, -1) & (step < count[owner] - 1))
        s, e = np.flatnonzero(starts), np.flatnonzero(ends)
        lines = np.hstack([(a[owner[s]] + (b - a)[owner[s]]*(step[s]/count[owner[s]])[:, None])[:, :2],
                           (a[owner[e]] + (b - a)[owner[e]]*((step[e] + 1)/count[owner[e]])[:, None])[:, :2]])
        swap = (lines[:, 0] > lines[:, 2]) | ((lines[:, 0] == lines[:, 2]) & (lines[:, 1] > lines[:, 3]))
        lines[swap] = lines[swap][:, [2, 3, 0, 1]]
        return np.unique(np.round(lines, 3), axis=0)


def _describe(f, item, unit):
    if "diameter" in item:
        size = f"{item['diameter']:g} {unit}"
    elif "across_flats" in item:
        size = f"{item['across_flats']:g} {unit} across flats"
    else:
        size = f"{item['size'][0]:g} x {item['size'][1]:g} {unit}"
    if f.kind == "boss":
        return f"{size} boss, {item['height']:g} high"
    return f"{size} {f.kind}, " + (f"through ({item['depth']:g})" if item["through"] else f"{item['depth']:g} deep")


class Views:
    """The chosen sides of a mesh and what none of them shows."""

    def __init__(self, mesh, sides=SIDES, found=None, unit="mm"):
        unknown = [side for side in sides if side not in SIDES]
        if unknown:
            raise CADError(f"Unknown side {unknown[0]!r}", hint=f"sides: {', '.join(SIDES)}")
        if len(mesh.faces) == 0:
            raise CADError("Nothing to show: the mesh has no faces")
        self.mesh, self.found, self.unit = mesh, found or detect(mesh), unit
        culled = bool(mesh.is_watertight and mesh.is_winding_consistent)
        self.sides = [Side(name, self.found, culled, unit) for name in sides]
        seen = {f.name for side in self.sides for f, _ in side.features}
        self.tilted = [f.name for f in self.found.features if np.abs(f.axis).max() < STRAIGHT]
        self.hidden = [f.name for f in self.found.features if f.name not in seen and f.name not in self.tilted]
        self.all = set(sides) == set(SIDES)

    def report(self, columns=0):
        sides = [{**side.report(), **({"map": side.map(columns).split("\n")} if columns else {})} for side in self.sides]
        result = {"size": [shown(v, self.unit) for v in self.mesh.extents], "sides": sides}
        if self.tilted:
            result["tilted"] = self.tilted
        if self.hidden:
            result["covered" if self.all else "not_on_these_sides"] = self.hidden
        return result

    def text(self, label, columns=0):
        x, y, z = (shown(v, self.unit) for v in self.mesh.extents)
        lines = [f"{label}: {x:g} x {y:g} x {z:g} {self.unit} (X, Y, Z).",
                 "Positions are [from left, from bottom] of the side as you look at it. Depth is measured inwards from that side.",
                 "To change something, use its name (cdcad modify), not these positions; model (X, Y, Z) is where it is in the file."]
        for side in self.sides:
            lines += ["", side.text()] + ([side.map(columns)] if columns else [])
        if self.tilted:
            lines += ["", f"Tilted, so not straight on from any side: {', '.join(self.tilted)} (cdcad features has them)"]
        if self.hidden:
            lines += ["", f"{'End not visible from any side (covered or internal)' if self.all else 'Not on these sides'}: {', '.join(self.hidden)}"]
        return "\n".join(lines) + "\n"

    def drawing(self, kind, size=1400, title=""):
        """All the sides on one sheet with dimensions, as SVG (1 unit = 1 mm) or PNG bytes."""
        largest = max(max(side.width, side.height) for side in self.sides)
        columns = min(3, len(self.sides))
        letter = largest*(0.034 if columns > 1 else 0.022)
        margin = 6*letter
        rows = [self.sides[i:i+columns] for i in range(0, len(self.sides), columns)]
        widths = [max(row[c].width for row in rows if c < len(row)) + 2*margin for c in range(columns)]
        heights = [max(side.height for side in row) + 2*margin for row in rows]
        canvas = (_Svg if kind == "svg" else _Png)(sum(widths), sum(heights) + 2*letter, letter, size)
        top = 0.0
        for row, height in zip(rows, heights):
            left = 0.0
            for side, width in zip(row, widths):
                _draw(canvas, side, left + (width - side.width)/2, top + (height + side.height)/2, letter)
                left += width
            top += height
        x, y, z = (_short(v, self.unit) for v in self.mesh.extents)
        canvas.text(letter, top + letter, f"{title}   {x} x {y} x {z} {self.unit} (X, Y, Z)   depths and positions from each side's lower-left corner",
                    GREY, "start")
        return canvas.finish()


GREY, BLUE, RED = (96, 96, 100), (40, 90, 170), (176, 40, 36)


def _short(value, unit):
    """A length for a drawing: to about 0.01 mm, in ``unit``."""
    return f"{round(float(value)/UNITS[unit], max(round(2 + math.log10(UNITS[unit])), 0)):g}"


def _draw(canvas, side, left, bottom, letter):
    """One side with its lower-left corner at (left, bottom) on the sheet, whose y points down."""
    canvas.side(side, left, bottom)
    write = lambda value: _short(value, side.unit)
    at = lambda x, y: (left + x, bottom - y)
    canvas.text(left + side.width/2, bottom - side.height - 4.2*letter, side.name, INK, "middle", 1.4)
    # Positions of the features along the lower and left edge, then the overall size.
    for horizontal, length in ((True, side.width), (False, side.height)):
        ticks, last = sorted({round(item["at"][0 if horizontal else 1], 4) for _, item in side.features}), -np.inf
        for value in ticks:
            word = write(value)
            room = len(word)*0.62*letter if horizontal else 1.1*letter
            a, b = (at(value, 0), at(value, -0.8*letter)) if horizontal else (at(0, value), at(-0.8*letter, value))
            canvas.line(*a, *b, BLUE)
            if value - last < room:
                continue  # no space for this number; the reports have it
            last = value
            if horizontal:
                canvas.text(b[0], b[1] + 0.8*letter, word, BLUE, "middle")
            else:
                canvas.text(b[0] - 0.3*letter, b[1], word, BLUE, "end")
        far = -2.6*letter if horizontal else -4.2*letter
        a, b = (at(0, far), at(length, far)) if horizontal else (at(far, 0), at(far, length))
        canvas.line(*a, *b, INK)
        for end in (a, b):
            d = 0.35*letter
            canvas.line(*(end[0], end[1] - d, end[0], end[1] + d) if horizontal else (end[0] - d, end[1], end[0] + d, end[1]), INK)
        if horizontal:
            canvas.text((a[0] + b[0])/2, a[1] + 0.9*letter, f"{write(length)} ({_axis(side.right)})", INK, "middle")
        else:
            canvas.text(a[0] - 0.4*letter, b[1] - 0.9*letter, f"{write(length)} ({_axis(side.up)})", INK, "start")
    taken = []

    def place(x, y, word, colour, choices):
        """Write a word at the first of the choices that is free; otherwise leave it out."""
        width = len(word)*0.6*letter
        for dx, dy in choices:
            box = (x + dx, y + dy - 0.6*letter, x + dx + width, y + dy + 0.6*letter)
            if all(box[2] < t[0] or box[0] > t[2] or box[3] < t[1] or box[1] > t[3] for t in taken):
                taken.append(box)
                canvas.text(x + dx, y + dy, word, colour, "start")
                return
    for f, item in side.features:
        x, y = at(*item["at"])
        d = 0.3*letter
        canvas.line(x - d, y, x + d, y, RED)
        canvas.line(x, y - d, x, y + d, RED)
        taken.append((x - d, y - d, x + d, y + d))
    for f, item in sorted(side.features, key=lambda pair: pair[0].diameter or max(pair[1]["size"])):
        x, y = at(*item["at"])
        size = f"\u2300{write(item['diameter'])}" if "diameter" in item else f"\u2b21{write(item['across_flats'])}" \
            if "across_flats" in item else "x".join(map(write, item["size"]))
        word = f"{f.name} {size}" + (f" +{write(item['height'])}" if f.kind == "boss" else
                                     " thru" if item["through"] else f" \u2193{write(item['depth'])}")
        away, width = (item.get("diameter") or 0)/2 + 0.3*letter, len(word)*0.6*letter
        place(x, y, word, RED, [(away, 0), (-away - width, 0), (-width/2, -away - 0.6*letter), (-width/2, away + 0.6*letter)]
              + [(away, k*1.25*letter) for k in (-1, 1, -2, 2, -3, 3)])
    from scipy.ndimage import distance_transform_edt
    scale = side.raster.scale
    for number, level in enumerate(side.levels):
        if level["percent"] < 2 or len(side.levels) == 1:
            continue
        shown = side.raster.solid & (side.level_of[side.raster.face] == number)
        inside = distance_transform_edt(np.pad(shown, 1))[1:-1, 1:-1]
        word = f"depth {write(level['depth'])}"
        half = 0.3*len(word)*letter
        step = max(int(letter*scale/2), 1)
        rows, columns = np.nonzero(shown[::step, ::step])
        if not len(rows):
            continue
        rows, columns = rows*step, columns*step
        ends = [np.clip(columns + d, 0, shown.shape[1] - 1).astype(int) for d in (-half*scale, half*scale)]
        room = np.minimum(inside[rows, columns], np.minimum(inside[rows, ends[0]], inside[rows, ends[1]]))
        # The roomiest places first; a level too narrow for the word gets it across its widest spot.
        order = np.lexsort((-inside[rows, columns], -np.minimum(room, letter*scale)))[:60]
        place(left, bottom, word, GREY, [((columns[i] - 1)/scale - half, (rows[i] - 1)/scale - side.height) for i in order])


class _Svg:
    def __init__(self, width, height, letter, size):
        self.width, self.height, self.letter, self.out = width, height, letter, []
        self.stroke = letter*0.09

    def side(self, side, left, bottom):
        path = "".join(f"M{left+a:.6g} {bottom-b:.6g}L{left+c:.6g} {bottom-d:.6g}" for a, b, c, d in side.outline().tolist())
        self.out.append(f'<path d="{path}" fill="none" stroke="rgb{INK}" stroke-width="{1.6*self.stroke:.4g}" stroke-linecap="round"/>')

    def line(self, x0, y0, x1, y1, colour):
        self.out.append(f'<path d="M{x0:.6g} {y0:.6g}L{x1:.6g} {y1:.6g}" stroke="rgb{colour}" stroke-width="{self.stroke:.4g}"/>')

    def text(self, x, y, word, colour, anchor, factor=1.0):
        from xml.sax.saxutils import escape
        size = self.letter*factor
        self.out.append(f'<text x="{x:.6g}" y="{y + 0.35*size:.6g}" font-size="{size:.4g}" text-anchor="{anchor}" fill="rgb{colour}" '
                        f'stroke="white" stroke-width="{0.2*size:.3g}" stroke-linejoin="round" paint-order="stroke">{escape(word)}</text>')

    def finish(self):
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width:.6g}mm" height="{self.height:.6g}mm" '
                f'viewBox="0 0 {self.width:.6g} {self.height:.6g}" font-family="DejaVu Sans, Arial, sans-serif">'
                '<rect width="100%" height="100%" fill="white"/>\n' + "\n".join(self.out) + "\n</svg>\n").encode("utf-8")


class _Png:
    def __init__(self, width, height, letter, size):
        from PIL import Image, ImageDraw
        self.scale = size/max(width, height)
        self.letter, self.smooth = letter, None
        self.image = Image.new("RGB", (max(round(width*self.scale), 1), max(round(height*self.scale), 1)), "white")
        self.draw = ImageDraw.Draw(self.image)

    def side(self, side, left, bottom):
        """The visible surfaces, darker the deeper they lie, with their edges."""
        from PIL import Image
        raster = side.view(2*self.scale)
        if self.smooth is None:
            self.smooth = smooth_surfaces(side.found.mesh)
        solid = raster.solid
        near = np.where(solid, 1 - (np.where(solid, raster.depth, 0) - side.low[2])/max(side.deep, 1e-9), 0)
        light = 0.72 + 0.28*np.abs(raster.facing)[raster.face]
        shade = (0.66 + 0.34*np.clip(near, 0, 1))*light
        pixels = np.full((*solid.shape, 3), 255, dtype=np.uint8)
        pixels[solid] = (shade[solid][:, None]*np.array([214, 228, 246])).astype(np.uint8)
        lines = raster.lines(self.smooth)
        lines[1:] |= lines[:-1].copy()
        lines[:, 1:] |= lines[:, :-1].copy()
        pixels[lines] = INK
        image = Image.fromarray(pixels)
        image = image.resize((max(image.width//2, 1), max(image.height//2, 1)), Image.Resampling.LANCZOS)
        self.image.paste(image, (round(left*self.scale), round((bottom - side.height)*self.scale)))

    def line(self, x0, y0, x1, y1, colour):
        self.draw.line([x0*self.scale, y0*self.scale, x1*self.scale, y1*self.scale], fill=colour, width=1)

    def text(self, x, y, word, colour, anchor, factor=1.0):
        font = _font(max(round(self.letter*factor*self.scale), 7))
        self.draw.text((x*self.scale, y*self.scale), word, fill=colour, font=font, anchor={"start": "l", "middle": "m", "end": "r"}[anchor] + "m",
                       stroke_width=2, stroke_fill="white")

    def finish(self):
        buffer = io.BytesIO()
        self.image.save(buffer, format="PNG")
        return buffer.getvalue()
