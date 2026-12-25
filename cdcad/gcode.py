"""Reading G-code back: what a printer would really do, checked against the bed and the model."""
import math
import re
from pathlib import Path

import numpy as np

from ._common import CADError

WORD = re.compile(r"([A-Z])([-+]?(?:\d+\.?\d*|\.\d+))")
# Commands that have no place in a print: they write to the card or the settings, or update firmware.
UNWANTED = {"M28": "starts writing to the SD card", "M30": "deletes a file from the SD card", "M112": "is the emergency stop",
            "M500": "overwrites the saved settings", "M502": "resets the settings", "M997": "starts a firmware update"}
WAITS = {"M109", "M116", "M6"}  # wait for the nozzle (M6 on FlashForge machines)
AROUND = ("custom", "skirt", "brim", "prime tower", "wipe tower", "skirt/brim")


class Toolpath:
    """The moves of a G-code file in millimetres. ``moves`` has a row per straight piece: x0, y0,
    z0, x1, y1, z1, filament pushed out, speed (mm/s), and the index of its kind in ``kinds``."""

    def __init__(self, text):
        self.nozzle, self.bed, self.waited, self.unwanted, self.settings, self.said = [], [], False, {}, {}, {}
        self.kinds, self.cold = [""], False
        kind, moves = 0, []
        absolute, absolute_e, inch = True, True, 1.0
        x = y = z = e = 0.0
        speed = 0.0
        for line in text.splitlines():
            if not line:
                continue
            if line[0] == ";":
                kind = self._comment(line, kind)
                continue
            code = line.split(";", 1)[0].strip().upper()
            if code[:3] in ("G1 ", "G0 ", "G2 ", "G3 "):
                words = dict(WORD.findall(code[2:]))
                go = lambda key, now: now if key not in words else float(words[key])*inch + (0 if absolute else now)
                nx, ny, nz = go("X", x), go("Y", y), go("Z", z)
                pushed = 0.0
                if "E" in words:
                    amount = float(words["E"])*inch
                    pushed = amount - e if absolute_e else amount
                    e = amount if absolute_e else e + amount
                if "F" in words:
                    speed = float(words["F"])*inch/60
                if pushed > 0 and not any(t > 0 for t in self.nozzle):
                    self.cold = True
                if code[1] in "23" and ("I" in words or "J" in words):
                    points = _arc((x, y), (nx, ny), float(words.get("I", 0))*inch, float(words.get("J", 0))*inch, code[1] == "2")
                    share, heights = pushed/len(points), np.linspace(z, nz, len(points) + 1)
                    for (px, py), low, high in zip(points, heights, heights[1:]):
                        moves.append((x, y, low, px, py, high, share, speed, kind))
                        x, y = px, py
                else:
                    moves.append((x, y, z, nx, ny, nz, pushed, speed, kind))
                x, y, z = nx, ny, nz
                continue
            name = code.split(" ", 1)[0]
            if name in ("G90", "G91"):
                absolute = absolute_e = name == "G90"
            elif name in ("M82", "M83"):
                absolute_e = name == "M82"
            elif name in ("G20", "G21"):
                inch = 25.4 if name == "G20" else 1.0
            elif name in ("G92", "G28"):
                words = dict(WORD.findall(code[3:]))
                if name == "G92":
                    x, y, z, e = (float(words[k])*inch if k in words else now for k, now in zip("XYZE", (x, y, z, e)))
                elif "Z" in words or not {"X", "Y"} & set(re.findall("[XYZ]", code[3:])):
                    z = 0.0
            elif name in ("M104", "M109", "M140", "M190"):
                given = dict(WORD.findall(code[4:]))
                value = float(given.get("S", given.get("R", 0)))
                (self.nozzle if name in ("M104", "M109") else self.bed).append(value)
            elif name in UNWANTED:
                self.unwanted[name] = self.unwanted.get(name, 0) + 1
            self.waited |= name in WAITS
        self.moves = np.array(moves, dtype=float).reshape(-1, 9)

    def _comment(self, line, kind):
        body = line[1:].strip()
        if body.startswith(("TYPE:", "FEATURE:")):  # PrusaSlicer and OrcaSlicer, Bambu Studio
            name = body.split(":", 1)[1].strip()
            if name not in self.kinds:
                self.kinds.append(name)
            return self.kinds.index(name)
        for sign in (" = ", ": "):
            if sign in body:
                key, value = body.split(sign, 1)
                (self.settings if sign == " = " else self.said).setdefault(key.strip(), value.strip())
                break
        return kind

    @property
    def printing(self):
        """Rows that lay down plastic."""
        m = self.moves
        return (m[:, 6] > 0) & (np.abs(m[:, :2] - m[:, 3:5]).max(axis=1, initial=0) > 1e-6)

    @property
    def part(self):
        """Rows that belong to the part (or its supports), not to priming, skirt or brim."""
        around = np.array([k.lower() in AROUND or (not k and len(self.kinds) > 1) for k in self.kinds])
        return self.printing & ~around[self.moves[:, 8].astype(int)]

    @property
    def heights(self):
        """Z of every layer. Supports may have layers of their own, which don't count."""
        support = np.array(["support" in k.lower() for k in self.kinds])[self.moves[:, 8].astype(int)]
        for rows in (self.part & ~support, self.part, self.printing):
            if rows.any():
                return np.unique(self.moves[rows, 5].round(3))
        return np.zeros(0)


def _arc(start, end, i, j, clockwise):
    centre = np.array([start[0] + i, start[1] + j])
    radius = math.hypot(i, j)
    first = math.atan2(start[1] - centre[1], start[0] - centre[0])
    turn = math.atan2(end[1] - centre[1], end[0] - centre[0]) - first
    if clockwise:
        turn = turn - math.tau if turn >= -1e-9 and turn != 0 else turn
        turn = turn or -math.tau
    else:
        turn = turn + math.tau if turn <= 1e-9 and turn != 0 else turn
        turn = turn or math.tau
    steps = max(2, math.ceil(abs(turn)/math.radians(6)))
    angles = first + turn*np.arange(1, steps)/steps
    return [*zip(centre[0] + radius*np.cos(angles), centre[1] + radius*np.sin(angles)), end]


def read(path):
    """The Toolpath of a .gcode file, or of the first plate in a sliced .3mf."""
    path = Path(path)
    try:
        if path.suffix.lower() == ".3mf":
            import zipfile
            with zipfile.ZipFile(path) as archive:
                names = sorted(n for n in archive.namelist() if n.endswith(".gcode"))
                if not names:
                    raise CADError(f"{path.name} holds no G-code", hint="slice it first: cdcad slice")
                data = archive.read(names[0])
        else:
            data = path.read_bytes()
    except OSError as exc:
        raise CADError(f"Cannot read {path}: {exc.strerror}") from exc
    except zipfile.BadZipFile as exc:
        raise CADError(f"{path.name} is not a 3MF file") from exc
    if data[:4] == b"GCDE":
        raise CADError("Binary G-code (.bgcode) can't be read", hint="turn off binary G-code in the slicer")
    found = Toolpath(data.decode("utf-8", "replace"))
    if not found.printing.any():
        raise CADError(f"{path.name} has no move that lays down plastic")
    return found


def printable_area(settings):
    """[x0, y0, x1, y1, height or None] from the settings that slicers append, or None."""
    corners = re.findall(r"(-?[\d.]+)x(-?[\d.]+)", settings.get("printable_area") or settings.get("bed_shape") or "")
    if len(corners) < 3:
        return None
    points = np.array(corners, dtype=float)
    height = settings.get("printable_height") or settings.get("max_print_height")
    try:
        height = float(height)
    except (TypeError, ValueError):
        height = None
    return [*points.min(axis=0).tolist(), *points.max(axis=0).tolist(), height or None]


def _seconds(text):
    units = {"d": 86400, "h": 3600, "m": 60, "s": 1}
    return sum(float(n)*units[u] for n, u in re.findall(r"([\d.]+)\s*([dhms])", text or "")) or None


def examine(found, area=None, model=None, diameter=None, density=None):
    """(report, problems, remarks). ``area`` is the bed as printable_area gives it, ``model`` a mesh
    the print should match."""
    m, printing, part = found.moves, found.printing, found.part
    if not part.any():
        part = printing
    problems, remarks = [], []
    number = lambda *keys: next((float(v) for k in keys for v in re.findall(r"^[\d.]+", found.settings.get(k) or found.said.get(k) or "")), None)
    diameter = diameter or number("filament_diameter") or 1.75
    density = density or number("filament_density") or None
    ends = np.concatenate([m[part, :3], m[part, 3:6]])
    everything = np.concatenate([m[printing, :3], m[printing, 3:6]])
    low, high = ends.min(axis=0), ends.max(axis=0)
    heights = found.heights
    pushed = float(m[:, 6].sum())  # retractions cancel out
    on_part = float(m[part, 6].sum())
    bead = math.pi*diameter**2/4
    length = np.linalg.norm(m[:, 3:6] - m[:, :3], axis=1)
    length = np.where(length > 0, length, np.abs(m[:, 6]))
    moving = float((length/np.maximum(m[:, 7], 1e-3))[m[:, 7] > 0].sum())
    said = next((s for k, v in {**found.settings, **found.said}.items() if k.startswith(("estimated printing time", "model printing time", "total estimated time"))
                 for s in [_seconds(v)] if s), None)
    report = {"layers": len(heights), "first_layer": round(float(heights[0]), 3),
              "layer_height": round(float(np.median(np.diff(heights))), 3) if len(heights) > 1 else round(float(heights[0]), 3),
              "print_bounds": [low.round(2).tolist(), high.round(2).tolist()],
              "filament_mm": round(pushed, 1), "filament_cm3": round(pushed*bead/1000, 3)}
    if density:
        report["filament_g"] = round(pushed*bead/1000*density, 2)
    report["minutes"] = round((said or moving)/60, 1)
    report["minutes_from"] = "slicer" if said else "moves alone, without acceleration, so it takes longer"
    report["nozzle_temperature"], report["bed_temperature"] = max(found.nozzle, default=None), max(found.bed, default=None)
    if found.settings.get("curr_bed_type"):
        report["bed_plate"] = found.settings["curr_bed_type"]
    kinds = np.bincount(m[printing, 8].astype(int), m[printing, 6], len(found.kinds))
    if len(found.kinds) > 1:
        report["share_of_filament"] = {(k or "other"): round(float(v/kinds.sum()), 3) for k, v in zip(found.kinds, kinds) if v > 0}

    area = area or printable_area(found.settings)
    if area is None:
        remarks.append("the bed size is not in the file, so the fit was not checked; give --bed")
    else:
        report["bed"] = area
        (x0, y0), (x1, y1) = everything[:, :2].min(axis=0), everything[:, :2].max(axis=0)
        if x0 < area[0] - 0.01 or y0 < area[1] - 0.01 or x1 > area[2] + 0.01 or y1 > area[3] + 0.01:
            problems.append(f"it prints outside the bed: X {x0:.1f} to {x1:.1f}, Y {y0:.1f} to {y1:.1f} on a bed from "
                            f"{area[0]:g},{area[1]:g} to {area[2]:g},{area[3]:g}")
        if area[4] and high[2] > area[4] + 0.01:
            problems.append(f"it prints up to Z {high[2]:.1f}, above the {area[4]:g} mm the printer can reach")
    if everything[:, 2].min() < 0:
        problems.append(f"it prints at Z {everything[:, 2].min():.2f}, below the bed")
    hottest = report["nozzle_temperature"]
    if not hottest:
        problems.append("the nozzle is never heated")
    elif not 150 <= hottest <= 450:
        problems.append(f"the nozzle is set to {hottest:g} degrees")
    elif found.cold:
        problems.append("it pushes filament before any nozzle temperature is set")
    elif not found.waited:
        remarks.append("nothing waits for the nozzle to heat up (M109); check the printer's start G-code")
    problems += [f"it contains {name}, which {what}" for name, what in UNWANTED.items() if name in found.unwanted]
    if model is not None:
        size, printed = model.extents, high - low
        share = on_part*bead/float(model.volume) if model.is_volume else None
        if share is not None:
            report["plastic_to_model_volume"] = round(share, 3)
        support = any("support" in k.lower() for k, v in zip(found.kinds, kinds) if v > 0)
        # Lines run half a width inside the outline; supports may stick out.
        off = printed[:2] - size[:2]
        if (off < -1.5).any() or ((off > 0.5).any() and not support):
            problems.append(f"the print measures {printed[0]:.1f} x {printed[1]:.1f} mm, the model {size[0]:.1f} x {size[1]:.1f} mm")
        if abs(high[2] - size[2]) > max(report["layer_height"], report["first_layer"]) + 0.02:
            problems.append(f"the print is {high[2]:.2f} mm tall, the model {size[2]:.2f} mm")
        if share is not None and share > 1.25 and not support:
            problems.append(f"it lays down {share:.2f} times the volume of the solid model")
    return report, problems, remarks


COLOURS = {"outer wall": "#d9480f", "external perimeter": "#d9480f", "inner wall": "#f2a33a", "perimeter": "#f2a33a",
           "overhang wall": "#1c5fa8", "overhang perimeter": "#1c5fa8", "sparse infill": "#a33b3b", "internal infill": "#a33b3b",
           "internal solid infill": "#8a4fbf", "solid infill": "#8a4fbf", "top surface": "#c2255c", "top solid infill": "#c2255c",
           "bottom surface": "#5b6ad0", "bridge": "#2f7fd6", "internal bridge": "#5c9be0", "bridge infill": "#2f7fd6",
           "support": "#2f9e44", "support interface": "#1b6e2e", "support material": "#2f9e44", "support material interface": "#1b6e2e",
           "gap infill": "#777777", "gap fill": "#777777"}


def picture(found, layer=None, size=900):
    """PNG bytes: the first, a middle and the last layer from above and everything from the front,
    or one layer (counted from 1)."""
    import io
    from PIL import Image, ImageDraw
    from .render import _font
    m, part = found.moves, found.printing
    own = found.part if found.part.any() else part
    heights = found.heights
    if layer is not None and not 1 <= layer <= len(heights):
        raise CADError(f"There is no layer {layer}", hint=f"layers run from 1 to {len(heights)}")
    chosen = [layer - 1] if layer else sorted({0, len(heights)//2, len(heights) - 1})
    low = np.minimum(m[own, :3], m[own, 3:6]).min(axis=0)
    high = np.maximum(m[own, :3], m[own, 3:6]).max(axis=0)
    panels = [("layer", k) for k in chosen] + ([] if layer else [("front", None)])
    columns = 1 if len(panels) == 1 else 2
    side = size//columns
    image = Image.new("RGB", (side*columns, side*math.ceil(len(panels)/columns)), "white")
    draw = ImageDraw.Draw(image)
    label = _font(max(11, side//32))
    for n, (what, k) in enumerate(panels):
        left, top = side*(n % columns), side*(n//columns)
        a, b = (0, 1) if what == "layer" else (0, 2)
        scale = 0.84*side/max(high[a] - low[a], high[b] - low[b], 1e-6)
        rows = np.flatnonzero(part & (np.abs(m[:, 5] - heights[k]) < 5e-4)) if what == "layer" else np.flatnonzero(own)
        if len(rows) > 60000:
            rows = rows[::len(rows)//60000 + 1]
        middle = (low + high)/2
        place = lambda p: (left + side/2 + (p[:, a] - middle[a])*scale, top + side*0.52 - (p[:, b] - middle[b])*scale)
        (px, py), (qx, qy) = place(m[rows, :3]), place(m[rows, 3:6])
        width = max(1, round(0.4*scale*0.8)) if what == "layer" else 1
        inside = (np.minimum(px, qx) >= left) & (np.maximum(px, qx) < left + side) & (np.minimum(py, qy) >= top) & (np.maximum(py, qy) < top + side)
        for x0, y0, x1, y1, kind in zip(px[inside], py[inside], qx[inside], qy[inside], m[rows[inside], 8].astype(int)):
            draw.line((x0, y0, x1, y1), fill=COLOURS.get(found.kinds[kind].lower(), "#999999"), width=width)
        text = f"layer {k + 1} of {len(heights)}, Z {heights[k]:g}" if what == "layer" else "all layers, from the front"
        draw.text((left + 10, top + 8), text, fill="black", font=label)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()
