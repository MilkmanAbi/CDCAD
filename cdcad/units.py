"""Units of length: names, conversion, and reading sizes such as ``2in`` or ``3/8 in``.

Files are always written in millimetres. A unit only decides how numbers are typed and shown,
so everything that reads or prints a length goes through this module.
"""
import argparse
import math
import re

from ._common import CADError, UNITS, suggest

ALIASES = {
    "um": ("\u00b5m", "\u03bcm", "micron", "microns", "micrometer", "micrometers", "micrometre", "micrometres"),
    "mm": ("millimeter", "millimeters", "millimetre", "millimetres"),
    "cm": ("centimeter", "centimeters", "centimetre", "centimetres"),
    "dm": ("decimeter", "decimeters", "decimetre", "decimetres"),
    "m": ("meter", "meters", "metre", "metres"),
    "km": ("kilometer", "kilometers", "kilometre", "kilometres"),
    "mil": ("mils", "thou"),
    "in": ("inch", "inches", '"', "\u2033"),
    "ft": ("foot", "feet", "'", "\u2032"),
    "yd": ("yard", "yards"),
    "pt": ("point", "points"),
    "pc": ("pica", "picas"),
}
NAMES = {name: unit for unit, names in ALIASES.items() for name in (unit, *names)}
DESCRIPTIONS = {"um": "micrometre", "mm": "millimetre", "cm": "centimetre", "dm": "decimetre", "m": "metre", "km": "kilometre",
                "mil": "thousandth of an inch", "in": "inch", "ft": "foot, 12 in", "yd": "yard, 3 ft",
                "pt": "point, 1/72 in", "pc": "pica, 12 pt"}

_WORDS = "|".join(sorted(map(re.escape, NAMES), key=len, reverse=True))
_DECIMAL = r"(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?"
# A size: 2in, 2.5 mm, 3/8in, 1 3/8 in. A fraction of two whole numbers belongs to the unit after it.
_SIZE = re.compile(rf"(?<![\w.])(?:(?:(?P<whole>\d+)\s+)?(?<!/)(?P<top>\d+)/(?P<bottom>\d+)|(?P<number>{_DECIMAL}))\s*(?P<unit>{_WORDS})(?!\w)")


def canonical(name):
    """The short name of a unit: 'inches' and '"' are 'in'."""
    text = str(name).strip()
    unit = NAMES.get(text) or NAMES.get(text.lower())
    if unit is None:
        raise CADError(f"Unknown unit {name!r}", hint=suggest(text.lower(), NAMES) or f"units: {', '.join(UNITS)}")
    return unit


def _millimetres(match):
    if match["number"] is not None:
        value = float(match["number"])
    else:
        if not int(match["bottom"]):
            raise CADError(f"{match[0]!r} divides by zero")
        value = int(match["whole"] or 0) + int(match["top"])/int(match["bottom"])
    return value*UNITS[NAMES[match["unit"]]]


def expand(text, unit="mm"):
    """An expression with every size in it written as a plain number of ``unit``."""
    # 15 digits, so that 3/8in in inches is 0.375 and not 0.37499999999999994.
    return _SIZE.sub(lambda match: f"({_millimetres(match)/UNITS[unit]:.15g})", text)


def parse(text, unit="mm"):
    """Millimetres of a size such as '2in', '-3/8 in' or '5'; a bare number is in ``unit``."""
    text = str(text).strip()
    sign, body = (-1, text[1:].lstrip()) if text.startswith("-") else (1, text.removeprefix("+"))
    match = _SIZE.fullmatch(body)
    if match:
        return sign*_millimetres(match)
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise CADError(f"{text!r} is not a length", hint=f"write a number, with a unit if you like: 5, 2in, 3/8in, 0.5cm ({', '.join(UNITS)})")
    return value*UNITS[unit]


def is_size(text):
    """True for text such as '2in' that is one size with its unit."""
    return isinstance(text, str) and bool(_SIZE.fullmatch(text.strip().lstrip("+-").lstrip()))


def digits(unit, power=1):
    """Decimals that keep a tenth of a micrometre, as the reports do in millimetres."""
    return max(4 + math.ceil(power*math.log10(UNITS[unit]) - 1e-9), 0)


def shown(value, unit, power=1):
    """A number of mm (mm^2, mm^3 for ``power`` 2, 3) in ``unit``, without needless decimals."""
    return round(float(value)/UNITS[unit]**power, digits(unit, power)) + 0.0


# What the numbers under each key of a report measure: 1 a length, 2 an area, 3 a volume.
MEASURES = {**dict.fromkeys((
    "extents", "bounds", "size", "center", "center_mass", "diameter", "across_flats", "depth", "height", "corner_radius",
    "radius", "at", "box", "corner", "starts", "model", "opens_at", "by", "tolerance", "changed_bounds", "bed", "clearance",
    "x", "y", "z", "thickness", "wall", "thinnest", "median", "limit", "floor",
    "scan_extents", "point_spacing", "noise", "off_by", "offset", "distance", "grid", "points_to_surface"), 1), "area": 2, "volume": 3, "volume_in_thinner_changes": 3}


def convert(report, unit):
    """A report made in millimetres with its lengths, areas and volumes in ``unit``."""
    if unit == "mm":
        return report

    def walk(value, power):
        if isinstance(value, dict):
            return {k: walk(v, MEASURES.get(k, power)) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [walk(v, power) for v in value]
        if power and isinstance(value, (int, float)) and not isinstance(value, bool):
            return shown(value, unit, power)
        return value
    result = walk(report, 0)
    if "units" in result:
        result["units"] = unit
    return result


# ---- command line options


class Length(float):
    """Millimetres that were typed with their own unit, so ``--units`` does not apply to them."""


def length(text):
    """argparse type: '2in' is fixed, a bare number waits for the command's --units."""
    try:
        return Length(parse(text)) if is_size(text) else float(text)
    except (ValueError, CADError) as exc:
        raise argparse.ArgumentTypeError(f"{text!r} is not a length; write for example 5, 2in or 3/8in") from exc


def dimension(text):
    """argparse type for a recipe value: a number, or a size as an expression."""
    return f"={text}" if is_size(text) else length(text)


def unit_name(text):
    """argparse type for a unit."""
    try:
        return canonical(text)
    except CADError as exc:
        raise argparse.ArgumentTypeError(f"{exc}. {exc.hint}") from exc


def millimetres(value, unit):
    """A parsed option (or list of them) in millimetres."""
    if isinstance(value, (list, tuple)):
        return [millimetres(v, unit) for v in value]
    return value if value is None or isinstance(value, Length) else value*UNITS[unit]
