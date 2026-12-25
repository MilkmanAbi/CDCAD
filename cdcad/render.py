"""Headless preview pictures of a mesh: shaded surfaces with their edges, whole or cut open.

There is no OpenGL, so it works on servers, in CI and over SSH. What is visible where comes
from ``raster.Raster``.
"""
import io

import numpy as np

from ._common import CADError, UNITS
from .units import parse

# name: (camera direction the viewer looks along, screen-up direction)
VIEWS = {
    "front": ((0, 1, 0), (0, 0, 1)), "back": ((0, -1, 0), (0, 0, 1)),
    "right": ((-1, 0, 0), (0, 0, 1)), "left": ((1, 0, 0), (0, 0, 1)),
    "top": ((0, 0, -1), (0, 1, 0)), "bottom": ((0, 0, 1), (0, -1, 0)),
    "iso": ((-1, 1, -0.8), (0, 0, 1)),
}
GRID = ("iso", "front", "top", "right")
SIDES = ("top", "front", "right", "bottom", "back", "left")
BACKGROUND, INK, FAINT = (250, 250, 248), (40, 40, 44), (150, 150, 150)
BASE = np.array([86, 132, 196], dtype=float)
CUT, CUT_STRIPE = (238, 196, 120), (206, 150, 70)
PARTS = np.array([[86, 132, 196], [214, 132, 60], [92, 160, 96], [190, 84, 96], [138, 112, 184], [150, 120, 92],
                  [204, 122, 176], [120, 126, 134], [170, 164, 60], [70, 160, 172]], dtype=float)
AXIS_COLOURS = {"X": (210, 60, 50), "Y": (60, 150, 60), "Z": (50, 90, 210)}


def _font(size):
    from PIL import ImageFont
    from .generate import FONT
    try:
        return ImageFont.truetype(str(FONT), size)
    except OSError:
        return ImageFont.load_default()


def _basis(view):
    forward, up = (np.asarray(v, dtype=float) for v in VIEWS[view])
    forward /= np.linalg.norm(forward)
    right = np.cross(forward, up)
    right /= np.linalg.norm(right)
    return forward, right, np.cross(right, forward)


def _panel(mesh, view, size, scale, centre, culled, base=BASE, smooth=None, cut=None, parts=()):
    """One view as an RGB image of size x size (supersampled by the caller), and for each of
    ``parts`` a (name, x, y) on a pixel where it shows."""
    from PIL import Image
    from .raster import Raster
    forward, right, up = _basis(view)
    raster = Raster(mesh, forward, right, up, size, size, centre, scale, cut=cut, culled=culled)
    normals = mesh.face_normals
    light = -forward*0.75 + up*0.55 - right*0.35
    light /= np.linalg.norm(light)
    lambert = np.abs(normals @ light) if not culled else np.clip(normals @ light, 0, None)
    shade = 0.32 + 0.48*lambert + 0.2*np.abs(raster.facing)
    colours = np.clip(np.atleast_2d(base)*shade[:, None] + 40*shade[:, None], 0, 255).astype(np.uint8)
    pixels = np.full((size, size, 3), BACKGROUND, dtype=np.uint8)
    pixels[raster.solid] = colours[raster.face[raster.solid]]
    if cut is not None:
        section = raster.section
        stripes = (np.add.outer(np.arange(size), np.arange(size))//max(size//160, 2)) % 4 == 0
        pixels[section] = CUT
        pixels[section & stripes] = CUT_STRIPE
    if smooth is not None:
        lines = raster.lines(smooth)
        for _ in range(max(1, round(size/900)) - 1):
            lines[1:] |= lines[:-1].copy()
            lines[:, 1:] |= lines[:, :-1].copy()
        pixels[lines] = pixels[lines]*0.25 + np.array(INK)*0.75
    spots = []
    if parts:
        owner = np.repeat(np.arange(len(parts)), [count for _, count in parts])
        shown = np.where(raster.solid, owner[raster.face], -1)
        for i, (name, _) in enumerate(parts):
            y, x = np.nonzero(shown == i)
            if len(x):
                nearest = np.argmin((x - x.mean())**2 + (y - y.mean())**2)
                spots.append((name, x[nearest]/size, y[nearest]/size))
    return Image.fromarray(pixels), spots


def parse_cut(text, bounds, unit="mm"):
    """'x', 'y' or 'z', optionally with =POSITION, as (normal, offset). The default is the middle.
    A position without its own unit is in ``unit``."""
    axis, equals, position = str(text).partition("=")
    if axis not in ("x", "y", "z"):
        raise CADError(f"Cannot cut at {text!r}", hint="use x, y or z, with a position if not the middle: z=4.5")
    index = "xyz".index(axis)
    try:
        at = parse(position, unit) if equals else float(bounds[:, index].mean())
    except CADError as exc:
        raise CADError(f"Cannot cut at {text!r}", hint="the position is a length: z=4.5 or z=0.25in") from exc
    lo, hi = bounds[:, index]
    if not lo < at < hi:
        raise CADError(f"The cut {axis}={at:g} mm misses the model", hint=f"it spans {axis} from {lo:g} to {hi:g} mm")
    return np.eye(3)[index], at


def part_colours(parts):
    """A colour per triangle that tells the parts of a file apart."""
    return np.repeat([PARTS[i % len(PARTS)] for i in range(len(parts))], [count for _, count in parts], axis=0)


def render_png(mesh, view="grid", size=900, title=None, max_faces=1_000_000, colours=None, labels=(), cut=None, parts=(), unit="mm"):
    """PNG bytes of the mesh. ``view`` is one of VIEWS, "grid" (iso, front, top, right) or "sides"
    (all six). ``colours`` gives each face an RGB colour; ``labels`` are (text, point) pairs to
    write on it. ``cut`` ('x', 'z=4.5') takes away the nearer half and shows the material cut.
    ``parts``, (name, number of faces) pairs, writes each part's name where it can be seen.
    The size in the corner, and a cut without its own unit, are in ``unit``."""
    from PIL import Image, ImageDraw
    from .raster import smooth_surfaces
    sheets = {"grid": (GRID, 2), "sides": (SIDES, 3)}
    if view not in sheets and view not in VIEWS:
        raise CADError(f"Unknown view {view!r}", hint=f"views: {', '.join([*sheets, *VIEWS])}")
    if not 64 <= size <= 4096:
        raise CADError("Image size must be between 64 and 4096 pixels")
    if len(mesh.faces) == 0:
        raise CADError("Nothing to draw: the mesh has no faces")
    culled = bool(mesh.is_watertight and mesh.is_winding_consistent)
    if cut is not None:
        if not culled:
            raise CADError("A cut needs a closed model; this one has holes in its surface", hint="cdcad edit --repair may close it")
        axis, at = parse_cut(cut, mesh.bounds, unit)
        # The half nearer to the viewer goes. All panels of a sheet show the same half: the one the
        # iso view shows, which is also right for front, right and top.
        toward = axis @ _basis("iso" if view in sheets or abs(axis @ _basis(view)[0]) < 1e-9 else view)[0]
        sign = 1.0 if toward < 0 else -1.0
        cut = (sign*axis, sign*at)
        cut_text = f"cut at {'xyz'[int(np.argmax(axis))]}={at/UNITS[unit]:g}, {'above' if sign > 0 else 'below'} it removed"
    note = None
    if len(mesh.faces) > max_faces and colours is None:
        mesh = mesh.simplify_quadric_decimation(face_count=max_faces)
        note = f"preview simplified to {len(mesh.faces):,} faces"
    views, columns = sheets.get(view, ((view,), 1))
    rows = len(views)//columns
    panel = size//columns
    supersample = 2 if panel <= 1500 else 1
    inner = panel*supersample
    centre = mesh.bounds.mean(axis=0)
    radius = float(np.linalg.norm(mesh.extents))/2 or 1.0
    scale = inner*0.4/(float(mesh.extents.max())/2 or 1.0) if view == "sides" else inner*0.45/radius
    smooth = smooth_surfaces(mesh)
    sheet = Image.new("RGB", (panel*columns, panel*rows), BACKGROUND)
    label_font = _font(max(11, panel//28))
    for index, name in enumerate(views):
        image, spots = _panel(mesh, name, inner, scale, centre, culled,
                       BASE if colours is None else np.asarray(colours, dtype=float), smooth, cut, parts)
        if supersample > 1:
            image = image.resize((panel, panel), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(image)
        draw.text((10, 8), name, fill=INK, font=label_font)
        _axes(draw, name, panel, label_font)
        places = [(name_, *(panel/2 + ((np.asarray(point, dtype=float) - centre) @ way)*sign*scale/supersample
                            for way, sign in zip(_basis(name)[1:], (1, -1)))) for name_, point in labels]
        _labels(draw, panel, places + [(part, x*panel, y*panel) for part, x, y in spots], _font(max(10, panel//34)))
        sheet.paste(image, ((index % columns)*panel, (index//columns)*panel))
    draw = ImageDraw.Draw(sheet)
    for i in range(1, columns):
        draw.line([(i*panel, 0), (i*panel, sheet.height)], fill=(220, 220, 216), width=1)
    for i in range(1, rows):
        draw.line([(0, i*panel), (sheet.width, i*panel)], fill=(220, 220, 216), width=1)
    x, y, z = mesh.extents/UNITS[unit]
    caption = f"{x:.3g} x {y:.3g} x {z:.3g} {unit}" + (f" | {title}" if title else "") + (f" | {note}" if note else "")
    if cut is not None:
        caption += f" | {cut_text}"
    small = _font(max(10, size//60))
    width = draw.textlength(caption, font=small)
    draw.text((sheet.width - width - 10, sheet.height - small.size - 8), caption, fill=FAINT, font=small)
    buffer = io.BytesIO()
    sheet.save(buffer, format="PNG", compress_level=6)
    return buffer.getvalue()


def _labels(draw, panel, places, font):
    """Names next to a dot at each (text, x, y), spread out where they would overlap."""
    taken = []
    for text, x, y in places:
        draw.ellipse([x-2, y-2, x+2, y+2], fill=(200, 40, 40))
        width, height = draw.textlength(text, font=font), font.size + 3
        left, top = min(x + 5, panel - width - 2), y - height/2
        while any(left < b[2] and left + width > b[0] and top < b[3] and top + height > b[1] for b in taken) \
                and top + height < panel:
            top += height
        taken.append((left, top, left + width, top + height))
        draw.rectangle([left-1, top, left + width + 1, top + height], fill=(255, 255, 235))
        draw.text((left, top), text, fill=(120, 20, 20), font=font)


def _axes(draw, view, panel, font):
    """A small XYZ triad in the lower-left corner, as the axes appear in this view."""
    _, right, up = _basis(view)
    origin = np.array([34.0, panel - 34.0])
    for label, axis in zip("XYZ", np.eye(3)):
        d = np.array([axis @ right, -(axis @ up)])
        if np.linalg.norm(d) < 0.15:
            draw.text(tuple(origin + [-4, -7]), label, fill=AXIS_COLOURS[label], font=font)
            continue
        end = origin + d*22
        draw.line([tuple(origin), tuple(end)], fill=AXIS_COLOURS[label], width=2)
        draw.text(tuple(end + d*6 + [-4, -7]), label, fill=AXIS_COLOURS[label], font=font)


def describe_view(view):
    if view == "grid":
        return "2x2: iso, front (from -Y), top (from +Z), right (from +X)"
    if view == "sides":
        return "top, front, right above bottom, back, left; all at one scale"
    forward, right, up = _basis(view)
    return f"looking along {np.round(forward, 2).tolist()}, right {np.round(right, 2).tolist()}, up {np.round(up, 2).tolist()}"

