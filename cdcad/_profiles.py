"""Planar contours, drawing imports, and structural profiles."""
import math

import numpy as np
from shapely import affinity
from shapely.geometry import Polygon, MultiPolygon, GeometryCollection, LineString, Point, box
from shapely.ops import unary_union

from ._common import CADError, suggest


def polygonal(geom):
    if not geom.is_valid:
        raise CADError("Invalid 2D geometry; fix self intersections or hole boundaries")
    if isinstance(geom, Polygon):
        polys = [geom]
    elif isinstance(geom, (MultiPolygon, GeometryCollection)):
        polys = [p for p in geom.geoms if isinstance(p, Polygon) and p.area > 0]
    else:
        polys = []
    if not polys or sum(p.area for p in polys) <= 1e-12:
        raise CADError("Profile is empty or has zero area")
    return unary_union(polys)


def corner_radius(radius, width, height):
    """Validate a corner radius; within rounding of half the short side it becomes exactly half."""
    half = min(width, height)/2
    if radius > half*(1+1e-9)+1e-12:
        raise CADError(f"Corner radius {radius:g} exceeds half the smaller dimension ({half:g})")
    return min(radius, half)


def polygons(geom):
    return [geom] if isinstance(geom, Polygon) else list(geom.geoms)


def loops_fill(loops, rule="evenodd"):
    """Polygonize nested contours with even-odd or true winding-number fill."""
    from shapely.ops import polygonize
    rings = []
    for pts in loops:
        xy = np.asarray(pts, dtype=float)
        tolerance = max(float(np.ptp(xy, axis=0).max())*1e-12, 1e-12)
        # SVG curves often finish a few ulps away from their start. Do not let
        # the tiny closing edge turn into collapsed triangles after triangulation.
        keep = np.r_[True, np.linalg.norm(np.diff(xy, axis=0), axis=1) > tolerance]
        xy = xy[keep]
        while len(xy) > 1 and np.linalg.norm(xy[-1]-xy[0]) <= tolerance:
            xy = xy[:-1]
        if len(xy) < 3:
            raise CADError("Closed contour has fewer than three distinct points")
        p = Polygon(xy).simplify(tolerance, preserve_topology=True)
        if not p.is_valid or p.area <= 1e-12:
            raise CADError("Input contains a degenerate or self-intersecting closed contour")
        xy = np.asarray(p.exterior.coords)
        signed = np.sum(xy[:-1, 0]*xy[1:, 1] - xy[1:, 0]*xy[:-1, 1])
        rings.append((p, 1 if signed > 0 else -1))
    if not rings:
        raise CADError("No closed contours found")
    regions = polygonize(unary_union([p.boundary for p, _ in rings]))
    selected = []
    for region in regions:
        test = region.representative_point()
        winding = sum(sign if rule == "nonzero" else 1 for p, sign in rings if p.covers(test))
        if (winding != 0 if rule == "nonzero" else winding % 2):
            selected.append(region)
    return polygonal(unary_union(selected))


def svg_path_geometry(path, step=0.5, width=None, rule="evenodd", implicit_close=False):
    """Sample SVG path data into a filled region (or a stroked one with ``width``).

    With ``implicit_close`` an open subpath is filled as if closed, which is what SVG
    renderers do for filled shapes; subpaths that enclose no area are skipped. Literal
    path data keeps the stricter rule, where an open subpath needs Z or a width.
    """
    from svgelements import Close, Move
    loops, strokes = [], []
    for sub in path.as_subpaths():
        points = []
        closed = False
        for seg in sub:
            if isinstance(seg, Move):
                points.append([seg.end.x, seg.end.y])
                continue
            length = seg.length(error=1e-5)
            count = max(1, math.ceil(length / step))
            if count > 200000:
                raise CADError("SVG segment exceeds sampling limit; increase step")
            if not points:
                points.append([seg.start.x, seg.start.y])
            for i in range(1, count + 1):
                p = seg.point(i/count)
                points.append([p.x, p.y])
            closed = closed or isinstance(seg, Close)
        if len(points) < 2:
            continue
        if width is not None:
            strokes.append(LineString(points).buffer(width / 2, quad_segs=16))
        elif closed or np.allclose(points[0], points[-1], atol=1e-9, rtol=0):
            loops.append(points)
        elif implicit_close:
            xy = np.asarray(points, dtype=float)
            area = 0.5*abs(np.sum(xy[:, 0]*np.roll(xy[:, 1], -1) - np.roll(xy[:, 0], -1)*xy[:, 1]))
            span = float(np.ptp(xy, axis=0).max())
            if len(xy) >= 3 and area > max(span*span*1e-12, 1e-18):
                loops.append(points)
        else:
            raise CADError("Open SVG path; close it with Z or give the path profile a stroke width",
                           hint="an open subpath has no inside to fill; add Z at its end, or set width to stroke it")
    if width is not None:
        return polygonal(unary_union(strokes))
    if not loops and implicit_close:
        return None
    return loops_fill(loops, rule)


def _colour(value):
    """A fill or stroke as #rrggbb, or None when there is none."""
    return None if getattr(value, "value", None) is None else f"#{value.red:02x}{value.green:02x}{value.blue:02x}"


def svg_shapes(file, outlines=False, left_out=None):
    """(names, colour, element) of the visible shapes that enclose an area. The names are the shape's
    own id and the ids and Inkscape layer names of the groups around it. Shapes drawn only as a line
    count when ``outlines`` is set and they are closed; the open ones are added to ``left_out``."""
    from svgelements import SVG, Group, Shape, Use, Path as SVGPath
    label = "{http://www.inkscape.org/namespaces/inkscape}label"

    def walk(element, names):
        values = element.values
        # Values are inherited, so an id or label counts only where it is the element's own.
        own = [v for v in (values.get("attributes", {}).get("id"), values.get("attributes", {}).get(label)) if v]
        names = names + [v for v in own if v not in names]
        if isinstance(element, (Group, Use)):
            for child in element:
                yield from walk(child, names)
        elif isinstance(element, Shape):
            # Hidden and unfilled shapes aren't treated as filled CAD outlines.
            if values.get("visibility") == "hidden" or values.get("display") == "none":
                return
            colour = _colour(element.fill)
            if colour is None and outlines:
                path = SVGPath(element)
                if all(abs(sub.first_point - sub.current_point) < 1e-6 for sub in map(SVGPath, path.as_subpaths())):
                    colour = _colour(element.stroke)
                elif left_out is not None and _colour(element.stroke):
                    left_out.append(names)
            if colour is not None:
                yield names, colour, element
    yield from walk(SVG.parse(str(file), reify=True, ppi=96), [])


def read_svg(file, node):
    from svgelements import Color, Path as SVGPath
    selected = set(node.get("ids", []))
    try:
        colours = {_colour(Color(c)) for c in node.get("colors", [])}
    except ValueError:
        colours = {None}
    if None in colours:
        raise CADError(f"Unknown colour in {node['colors']}", hint="write #ff0000 or a name such as red")
    found, seen, ids, geometries, lines = set(), set(), set(), [], []
    for names, colour, element in svg_shapes(file, node.get("outlines", False)):
        ids.update(names)
        seen.add(colour)
        if (selected and not selected & set(names)) or (colours and colour not in colours):
            continue
        found.update(names)
        rule = node.get("fill_rule", element.values.get("fill-rule", "nonzero"))
        if rule not in ("evenodd", "nonzero"):
            raise CADError(f"Unsupported SVG fill rule: {rule}")
        geometry = svg_path_geometry(SVGPath(element), node.get("step", .5), rule=rule, implicit_close=True)
        if geometry is not None:
            (geometries if _colour(element.fill) else lines).append(geometry)
    # A line inside another line is the edge of a hole, as in a DXF; filled shapes simply add up.
    if lines:
        nested = None
        for line in lines:
            nested = line if nested is None else nested.symmetric_difference(line)
        geometries.append(nested)
    if selected - ids:
        missing, ids = sorted(selected-ids), sorted(ids)
        raise CADError(f"SVG filled shape IDs not found: {missing}",
                       hint=suggest(missing[0], ids) or (f"filled shape IDs in the file: {ids[:20]}" if ids else
                                                         "the file has no filled shapes with an id"))
    if colours - seen:
        raise CADError(f"The SVG has no filled shapes in {', '.join(sorted(colours - seen))}", hint=f"colours in the file: {', '.join(sorted(seen)[:20])}")
    if not geometries:
        raise CADError("The SVG has no filled shapes with area", hint="strokes and text are not imported; convert them to filled paths, "
                       "or set outlines to use closed shapes that are drawn as a line")
    geom = polygonal(unary_union(geometries))
    if node.get("flip_y", True):
        geom = affinity.scale(geom, yfact=-1, origin=(0, 0))
    return geom


DXF_UNITS = {1: "in", 2: "ft", 4: "mm", 5: "cm", 6: "m", 7: "km", 9: "mil", 10: "yd", 13: "um", 14: "dm"}


def dxf_info(file):
    """(the unit the drawing says it is in, or None; the names of the layers that hold anything)."""
    import ezdxf
    doc = ezdxf.readfile(str(file))
    layers = {}
    for entity in doc.modelspace():
        layers.setdefault(entity.dxf.layer.casefold(), entity.dxf.layer)
    return DXF_UNITS.get(doc.header.get("$INSUNITS", 0)), sorted(layers.values())


def read_dxf(file, node):
    import ezdxf
    from ezdxf.path import make_path
    from shapely.ops import polygonize_full
    doc = ezdxf.readfile(str(file))
    layer_filter = {layer.casefold() for layer in node.get("layers", [])}  # DXF layer names ignore case
    lines = []
    allowed = {"LWPOLYLINE", "POLYLINE", "LINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE"}
    for entity in doc.modelspace():
        if layer_filter and entity.dxf.layer.casefold() not in layer_filter:
            continue
        if entity.dxftype() not in allowed:
            raise CADError(f"Unsupported DXF entity {entity.dxftype()}; select contour layers or explode it first")
        pts = np.asarray([tuple(p) for p in make_path(entity).flattening(node.get("tolerance", .05))])
        if len(pts) < 2:
            continue
        if np.max(np.abs(pts[:, 2])) > 1e-7:
            raise CADError("DXF must lie in the XY plane at Z=0")
        lines.append(LineString(pts[:, :2]))
    if not lines:
        layers = sorted({entity.dxf.layer for entity in doc.modelspace()})
        raise CADError("No supported DXF contours in selected layers", hint=f"layers with entities: {layers[:30]}")
    # polygonize accepts line chains; reject dangling/open geometry instead of losing it.
    result, cuts, dangles, invalid = polygonize_full(unary_union(lines))
    if any(not g.is_empty for g in (cuts, dangles, invalid)):
        raise CADError("DXF has open, dangling or invalid contour segments")
    rings = {}
    for p in result.geoms:
        for ring in [p.exterior, *p.interiors]:
            poly = Polygon(ring)
            rings[poly.normalize().wkb_hex] = list(ring.coords)
    return loops_fill(list(rings.values()))


def arch_opening(node):
    span = node["span"]
    rise, leg = node.get("rise", span/2), node.get("leg", 0)
    angles = np.unique(np.r_[np.linspace(0, np.pi, int(node.get("segments", 64))+1), np.pi/2])[::-1]
    curve = np.column_stack([span/2*np.cos(angles), leg+rise*np.sin(angles)])
    curve[0], curve[-1] = [-span/2, leg], [span/2, leg]
    return polygonal(Polygon([[-span/2, 0], *curve.tolist(), [span/2, 0]]))


def arch_profile(node):
    opening = arch_opening(node)
    t = node["thickness"]
    # Explicit outer ellipse gives predictable overall dimensions. Thickness
    # adds to the horizontal/vertical radii; elliptical normal thickness varies.
    outer = arch_opening({**node, "span": node["span"]+2*t,
                          "rise": node.get("rise", node["span"]/2)+t})
    return polygonal(outer.difference(opening))


def frame_profile(size, border):
    w, h = size
    if border*2 >= min(w, h):
        raise CADError("Frame border must be less than half its smaller dimension")
    return box(-w/2, -h/2, w/2, h/2).difference(box(-w/2+border, -h/2+border, w/2-border, h/2-border))


def slot_profile(size, center=(0, 0)):
    w, h = size
    r = min(w, h)/2
    a, b = ([-w/2+r, 0], [w/2-r, 0]) if w >= h else ([0, -h/2+r], [0, h/2-r])
    geom = Point(0, 0).buffer(r, quad_segs=24) if w == h else LineString([a, b]).buffer(r, quad_segs=24)
    return affinity.translate(geom, *center)


def panel_cutouts(geom, cutouts):
    holes = []
    for cut in cutouts:
        shape = cut["shape"]
        if shape == "rectangle":
            if "size" not in cut:
                raise CADError("Rectangle cutout requires size")
            w, h = cut["size"]
            r = corner_radius(cut.get("radius", 0), w, h)
            hole = slot_profile([w, h]) if r == min(w, h)/2 else box(-w/2+r, -h/2+r, w/2-r, h/2-r).buffer(r) if r else box(-w/2, -h/2, w/2, h/2)
        elif shape == "circle":
            if "radius" not in cut:
                raise CADError("Circle cutout requires radius")
            hole = Point(0, 0).buffer(cut["radius"], quad_segs=24)
        elif shape == "slot":
            if "size" not in cut:
                raise CADError("Slot cutout requires size")
            hole = slot_profile(cut["size"])
        else:
            if "span" not in cut:
                raise CADError("Arch cutout requires span")
            hole = arch_opening(cut)
            h = cut.get("leg", 0)+cut.get("rise", cut["span"]/2)
            hole = affinity.translate(hole, yoff=-h/2)
        hole = affinity.rotate(hole, cut.get("rotate", 0), origin=(0, 0))
        holes.append(affinity.translate(hole, *cut.get("center", [0, 0])))
    return polygonal(geom.difference(unary_union(holes))) if holes else polygonal(geom)
