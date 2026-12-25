"""A written specification and a model: what holds, what doesn't, and what could not be measured."""
import math
from pathlib import Path

import numpy as np

from ._common import CADError, UNITS, suggest
from .units import convert, shown

KINDS = ("hole", "hex", "slot", "pocket", "boss")
TOP = {"units", "tolerance", "note", "size", "volume", "mass", "density", "pieces", "cavities", "wall", "fits", "features", "distances", "matches", "clearances", "no_collisions"}
FEATURE = {"name", "kind", "count", "at", "axis", "diameter", "across_flats", "size", "corner_radius", "depth", "height", "through", "tolerance",
           "position_tolerance"}
AXES = {"x": (1, 0, 0), "y": (0, 1, 0), "z": (0, 0, 1)}


def _known(given, allowed, where):
    if not isinstance(given, dict):
        raise CADError(f"{where} must be an object in braces")
    for key in given:
        if key not in allowed:
            raise CADError(f"{where} has an unknown entry {key!r}", hint=suggest(key, allowed) or f"use {', '.join(sorted(allowed))}")


def _number(value, where):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise CADError(f"{where} must be a number, not {value!r}")
    return float(value)


def limits(value, tolerance, where):
    """(lowest, highest) from 12, [11.9, 12.1], {"min": 3}, or {"is": 12, "tolerance": 0.1}."""
    if isinstance(value, dict):
        if "is" in value:
            _known(value, {"is", "tolerance"}, where)
            middle, room = _number(value["is"], where), _number(value.get("tolerance", tolerance), where)
            return middle - room, middle + room
        _known(value, {"min", "max"}, where)
        if not value:
            raise CADError(f"{where} is empty", hint="for example {\"min\": 3}")
        low, high = _number(value.get("min", -1e300), where), _number(value.get("max", 1e300), where)
    elif isinstance(value, list):
        if len(value) != 2:
            raise CADError(f"{where} must be a number, or [lowest, highest]")
        low, high = _number(value[0], where), _number(value[1], where)
    else:
        middle = _number(value, where)
        low, high = middle - tolerance, middle + tolerance
    if low > high:
        raise CADError(f"{where}: the lowest value is above the highest")
    return low, high


def _wanted(low, high):
    if low <= -1e300:
        return f"at most {high:g}"
    if high >= 1e300:
        return f"at least {low:g}"
    return f"{low:g}" if low == high else f"{low:.6g} to {high:.6g}"


def _count(value, where):
    """(lowest, highest) whole number from 4, [3, 5] or {"min": 1}."""
    low, high = limits(value, 0, where)
    for v in (low, high):
        if abs(v) < 1e300 and v != int(v):
            raise CADError(f"{where} must be a whole number")
    return low, high


class Check:
    """Runs a spec on a mesh in mm. Everything it says is in the spec's own unit."""

    def __init__(self, mesh, spec, base, unit=None, parts=None):
        _known(spec, TOP, "The spec")
        self.mesh, self.spec, self.base, self.results, self.features = mesh, spec, base, [], None
        self.parts = parts  # of an assembly: parts[name] is a mesh, parts.names all of them, parts.direct the outermost
        self.unit = unit or spec.get("units", "mm")
        if self.unit not in UNITS:
            raise CADError(f"Unknown unit {self.unit!r}", hint=suggest(self.unit, UNITS))
        self.room = _number(spec.get("tolerance", shown(0.1, self.unit)), "tolerance")
        if self.room < 0:
            raise CADError("tolerance must not be negative")

    def say(self, name, result, **more):
        self.results.append({"check": name, "result": result, **{k: v for k, v in more.items() if v is not None}})

    def judge(self, name, measured, limit, slack=1e-6, **more):
        low, high = limit
        edge = slack*max(1.0, abs(measured))
        self.say(name, "pass" if low - edge <= measured <= high + edge else "fail", measured=measured, wanted=_wanted(low, high), **more)

    def run(self):
        spec, mesh = self.spec, self.mesh
        if not set(spec) & (TOP - {"units", "tolerance", "note", "density"}):
            raise CADError("The spec asks for nothing", hint="add for example \"size\": [120, 70, 95]; cdcad check MODEL --make spec.json writes one from a model")
        closed = bool(mesh.is_volume)
        self.say("closed solid", "pass" if closed else "fail", why=None if closed else "the surface has gaps or crosses itself")
        needs = "only a closed solid has one"
        self.sizes()
        for key, power in (("volume", 3), ("mass", 0)):
            if key not in spec:
                continue
            limit = limits(spec[key], 0.001*abs(_number(spec[key], key)) if not isinstance(spec[key], (dict, list)) else self.room, key)
            if key == "mass":
                if "density" not in spec:
                    raise CADError("mass needs the density in g/cm3", hint='for example "density": 1.24 for PLA')
                value = round(mesh.volume/1000*_number(spec["density"], "density"), 4)
            else:
                value = shown(mesh.volume, self.unit, power)
            if closed:
                self.judge(key, value, limit)
            else:
                self.say(key, "not measured", wanted=_wanted(*limit), why=needs)
        if "pieces" in spec:
            self.judge("pieces", len(mesh.split(only_watertight=False)), _count(spec["pieces"], "pieces"))
        if "cavities" in spec:
            limit = _count(spec["cavities"], "cavities")
            if closed:
                from .inner import cavities
                found = cavities(mesh)
                self.judge("cavities", len(found), limit, at=[convert(c, self.unit)["center"] for c in found[:5] if "center" in c] or None)
            else:
                self.say("cavities", "not measured", wanted=_wanted(*limit), why=needs)
        if "wall" in spec:
            given = spec["wall"] if isinstance(spec["wall"], (dict, list)) else {"min": spec["wall"]}
            spare = 0.0
            if isinstance(given, dict) and "allow_percent" in given:
                spare = _number(given["allow_percent"], "wall allow_percent")
                given = {k: v for k, v in given.items() if k != "allow_percent"}
            self.wall(limits(given, 0, "wall"), spare, closed, needs)
        if "fits" in spec:
            bed = [_number(v, "fits") for v in spec["fits"]] if isinstance(spec["fits"], list) and len(spec["fits"]) == 3 else None
            if bed is None:
                raise CADError("fits is the room there is: [220, 220, 250]")
            size = [shown(v, self.unit) for v in mesh.extents]
            fits = all(a <= b + 1e-6 for a, b in zip(sorted(size), sorted(bed)))
            self.say("fits", "pass" if fits else "fail", measured=size, wanted=bed)
        for number, item in enumerate(spec.get("features", [])):
            self.feature(item, f"features[{number}]")
        for number, item in enumerate(spec.get("distances", [])):
            self.distance(item, f"distances[{number}]")
        for key in ("features", "distances", "clearances"):
            if not isinstance(spec.get(key, []), list):
                raise CADError(f"{key} is a list in square brackets")
        for number, item in enumerate(spec.get("clearances", [])):
            self.clearance(item, f"clearances[{number}]")
        if "no_collisions" in spec:
            self.collisions(spec["no_collisions"])
        if "matches" in spec:
            for number, item in enumerate(spec["matches"] if isinstance(spec["matches"], list) else [spec["matches"]]):
                self.matches(item, f"matches[{number}]")
        return self.results

    def sizes(self):
        size = self.spec.get("size")
        if size is None:
            return
        if isinstance(size, list):
            if len(size) != 3:
                raise CADError("size is [x, y, z]; use null for a side that does not matter")
            size = {a: v for a, v in zip("xyz", size) if v is not None}
        _known(size, {"x", "y", "z"}, "size")
        for axis, value in size.items():
            self.judge(f"size {axis}", shown(self.mesh.extents["xyz".index(axis)], self.unit), limits(value, self.room, f"size {axis}"))

    def wall(self, limit, spare, closed, needs):
        if not closed:
            self.say("wall", "not measured", wanted=_wanted(*limit), why=needs)
            return
        from .inner import thickness
        points, wall = thickness(self.mesh, 20_000)
        low, high = limit
        values = wall/UNITS[self.unit]
        bad = np.flatnonzero((values < low - 1e-6) | (values > high + 1e-6))
        least = int(np.argmin(values))
        places = []
        for k in bad[np.argsort(values[bad])]:
            if all(np.linalg.norm(points[k] - points[j]) > 0.1*self.mesh.scale for j in places):
                places.append(k)
        at = [[shown(v, self.unit) for v in points[k]] for k in places[:8]] or [[shown(v, self.unit) for v in points[least]]]
        self.say("wall", "fail" if 100*len(bad) > spare*len(wall) else "pass", measured=shown(wall[least], self.unit), wanted=_wanted(low, high), at=at,
                 measured_at=len(wall), percent_outside=round(100*len(bad)/len(wall), 2) if len(bad) else None)

    # ---- features

    def found(self):
        if self.features is None:
            from .features import detect
            seen = detect(self.mesh)
            self.features = [convert(f.report(), self.unit) for f in seen.features]
            # On a rough surface, such as a scan, only crumbs are flat.
            self.readable = bool(seen.features) or sum(f.area for f in seen.faces) > 0.1*self.mesh.area
            self.faces = [convert(f.report(), self.unit) for f in seen.faces]
        return self.features

    def feature(self, item, where):
        _known(item, FEATURE, where)
        kind = item.get("kind", "hole")
        if kind not in KINDS:
            raise CADError(f"{where}: unknown kind {kind!r}", hint=suggest(kind, KINDS) or f"use {', '.join(KINDS)}")
        name = item.get("name") or kind + (f" {item['diameter']}" if isinstance(item.get("diameter"), (int, float)) else "")
        room = _number(item.get("tolerance", self.room), f"{where} tolerance")
        measures = {k: limits(item[k], room, f"{where} {k}") for k in ("diameter", "across_flats", "corner_radius", "depth", "height") if k in item}
        if "size" in item:
            if not isinstance(item["size"], list) or len(item["size"]) != 2:
                raise CADError(f"{where} size is [length, width]")
            measures["size"] = [limits(v, room, f"{where} size") for v in sorted(item["size"], key=lambda v: -limits(v, 0, where)[1])]
        axis = item.get("axis")
        if axis is not None:
            axis = np.array(AXES[axis] if isinstance(axis, str) and axis in AXES else axis, dtype=float) if isinstance(axis, list) or axis in AXES else None
            if axis is None or axis.shape != (3,) or not np.linalg.norm(axis) > 0:
                raise CADError(f"{where} axis is x, y, z or [x, y, z]")
            axis = axis/np.linalg.norm(axis)
        places = self.places(item, axis, where)
        found = self.found()
        if not self.readable:
            self.say(name, "not measured", why="no flat faces or features can be told apart on this surface; for a scan, compare with \"matches\" instead")
            return
        same = [f for f in found if f["kind"] == kind and (axis is None or abs(np.dot(f["axis"], axis)) > 0.9998)]

        def wrong(f):
            """What about a feature is not as asked, as (what, measured, wanted)."""
            faults = []
            for key, limit in measures.items():
                if key not in f:
                    faults.append((key, None, None))
                    continue
                pairs = zip(sorted(f[key], reverse=True), limit) if key == "size" else [(f[key], limit)]
                for value, (low, high) in pairs:
                    if not low - 1e-6 <= value <= high + 1e-6:
                        faults.append((key, value, _wanted(low, high)))
            if "through" in item and bool(item["through"]) != f.get("through"):
                faults.append(("through", f.get("through"), item["through"]))
            return faults
        if places is None:
            good = [f for f in same if not wrong(f)]
            low, high = _count(item["count"], f"{where} count") if "count" in item else (1, 1e300)
            passed = low <= len(good) <= high
            near = None
            if not passed:
                rest = sorted((f for f in same if wrong(f)), key=lambda f: len(wrong(f)))
                near = [{"name": f["name"], "center": f["center"], **{k: v for k, v, _ in wrong(f)}} for f in rest[:4]] or None
            self.say(name, "pass" if passed else "fail", measured=len(good), wanted=_wanted(low, high) + " of them", found=[f["name"] for f in good[:20]] or None, others=near)
            return
        reach = _number(item.get("position_tolerance", room), f"{where} position_tolerance")
        free = list(same)
        for number, (place, kept) in enumerate(places, 1):
            shown_at = ", ".join(f"{v:g}" if k else "-" for v, k in zip(place, kept))
            label = f"{name} at ({shown_at})"

            def away(f):
                gap = np.where(kept, np.subtract(f["center"], place), 0.0)
                along = np.array(f["axis"])
                # Without a depth in the spec the position counts across the axis only.
                return float(np.linalg.norm(gap - (gap @ along)*along))
            fitting = sorted(free, key=lambda f: (away(f) > reach, len(wrong(f)), away(f)))
            if not fitting:
                self.say(label, "fail", why=f"there is no other {kind} like this in the model")
                continue
            best = fitting[0]
            off = away(best)
            faults = wrong(best)
            if off > reach:
                best = min(free, key=away)
                off, faults = away(best), wrong(best)
            else:
                free.remove(best)
            result = {"found": best["name"], "off_position": round(off, 4)}
            if off > reach:
                self.say(label, "fail", **result, wanted=f"within {reach:g}", at=[best["center"]])
            elif faults:
                key, value, wanted = faults[0]
                self.say(label, "fail", **result, what=", ".join(k for k, _, _ in faults), measured=value, wanted=wanted, at=[best["center"]])
            else:
                self.say(label, "pass", **result, **{k: best[k] for k in measures if k in best})
        if "count" in item:
            low, high = _count(item["count"], f"{where} count")
            self.judge(f"{name} count", sum(not wrong(f) for f in same), (low, high))

    @staticmethod
    def places(item, axis, where):
        """[(position, which of its three numbers count)] of ``at``, or None."""
        given = item.get("at")
        if given is None:
            return None
        if not isinstance(given, list) or not given:
            raise CADError(f"{where} at is a list of positions: [[10, 20, null], [30, 20, null]]")
        given = given if isinstance(given[0], list) else [given]
        result = []
        for place in given:
            if not isinstance(place, list):
                raise CADError(f"{where} at mixes positions and numbers")
            if len(place) == 2:
                main = int(np.argmax(np.abs(axis))) if axis is not None and np.abs(axis).max() > 0.9998 else None
                if main is None:
                    raise CADError(f"{where}: a position of two numbers needs axis x, y or z", hint="or write three numbers, with null for one that does not matter")
                place = [*place[:main], None, *place[main:]]
            if len(place) != 3 or all(v is None for v in place):
                raise CADError(f"{where}: a position is [x, y, z], with null for a number that does not matter")
            result.append((np.array([0.0 if v is None else _number(v, f"{where} at") for v in place]), np.array([v is not None for v in place])))
        return result

    def distance(self, item, where):
        """Between two features or faces, by the names `cdcad features` gives them."""
        _known(item, {"name", "between", "is", "min", "max", "tolerance"}, where)
        between = item.get("between")
        if not isinstance(between, list) or len(between) != 2:
            raise CADError(f"{where} needs between: [\"hole1\", \"hole2\"]")
        known = {f["name"]: f for f in [*self.found(), *self.faces]}
        name = item.get("name") or f"{between[0]} to {between[1]}"
        limit = limits({k: item[k] for k in ("is", "min", "max") if k in item} | ({"tolerance": item.get("tolerance", self.room)} if "is" in item else {}), self.room, where)
        missing = [b for b in between if b not in known]
        if missing:
            self.say(name, "not measured", wanted=_wanted(*limit), why=f"the model has no {missing[0]}; cdcad features lists the names")
            return
        a, b = (known[n] for n in between)
        gap = np.subtract(b["center"], a["center"])
        ways = [np.array(f.get("axis", f.get("normal"))) for f in (a, b)]
        flat = [f["kind"] == "face" for f in (a, b)]
        parallel = abs(ways[0] @ ways[1]) > 0.9998
        if any(flat):
            if all(flat) and not parallel or not all(flat) and abs(ways[0] @ ways[1]) > 0.02:
                self.say(name, "not measured", wanted=_wanted(*limit), why="they are not parallel, so there is no one distance")
                return
            value = abs(gap @ ways[flat.index(True)])
        elif parallel:
            value = float(np.linalg.norm(gap - (gap @ ways[0])*ways[0]))
        else:
            value = float(np.linalg.norm(gap))
        self.judge(name, round(float(value), 4), limit, slack=2e-4)

    def _solid(self, name, where):
        from .mesh import to_manifold
        if self.parts is None:
            raise CADError(f"{where} compares parts, and this is a single one", hint="put it in the spec of an assembly, or check a 3MF or STEP file with several parts")
        if name not in self.parts.names:
            raise CADError(f"{where}: no part named {name!r} in it", hint=suggest(name, self.parts.names) or f"it has: {', '.join(self.parts.names[:40])}")
        try:
            return to_manifold(self.parts[name])
        except CADError:
            return None

    def clearance(self, item, where):
        """The narrowest gap between two parts of an assembly."""
        _known(item, {"between", "gap"}, where)
        pair = item.get("between")
        if not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1] or "gap" not in item:
            raise CADError(f'{where} looks like {{"between": ["lid", "box"], "gap": {{"min": 0.2}}}}')
        limit, name = limits(item["gap"], self.room, f"{where} gap"), f"gap {pair[0]} to {pair[1]}"
        a, b = (self._solid(n, where) for n in pair)
        if a is None or b is None:
            self.say(name, "not measured", wanted=_wanted(*limit), why="only closed solids can be compared")
            return
        shared = _overlap(a, b)
        if shared is not None:
            self.say(name, "fail", wanted=_wanted(*limit), why="they run into each other", **self._shared(shared))
            return
        reach = float(np.linalg.norm(np.ptp(np.vstack([self.parts[n].bounds for n in pair]), axis=0)))
        self.judge(name, shown(a.min_gap(b, reach), self.unit), limit)

    def _shared(self, solid):
        box = np.reshape(solid.bounding_box(), (2, 3))
        return {"overlap_volume": shown(solid.volume(), self.unit, 3), "at": [shown(v, self.unit) for v in box.mean(axis=0)],
                "overlap_size": [shown(v, self.unit) for v in np.ptp(box, axis=0)]}

    def collisions(self, item):
        """No two parts of an assembly may share space, except the pairs that are meant to."""
        from itertools import combinations
        item = {} if item is True else item
        _known(item, {"except"}, "no_collisions")
        meant = item.get("except", [])
        if not isinstance(meant, list) or not all(isinstance(p, list) and len(p) == 2 for p in meant):
            raise CADError('no_collisions is true, or {"except": [["lid", "box"]]}')
        for name in {n for p in meant for n in p}:
            self._solid(name, "no_collisions")
        if self.parts is None:
            self._solid("", "no_collisions")
        solids = {n: self._solid(n, "no_collisions") for n in self.parts.direct}
        closed = [n for n in solids if solids[n] is not None]
        if len(closed) < len(solids):
            self.say("no collisions", "not measured", why=f"only closed solids can be compared; not closed: {', '.join(n for n in solids if solids[n] is None)}")
        pairs = [p for p in combinations(closed, 2) if sorted(p) not in [sorted(m) for m in meant]]
        hits = [(p, s) for p in pairs if (s := _overlap(solids[p[0]], solids[p[1]])) is not None]
        for (a, b), shared in hits:
            self.say(f"{a} and {b} apart", "fail", why="they run into each other", **self._shared(shared))
        if not hits and len(closed) == len(solids):
            self.say("no collisions", "pass", measured=0, wanted="0", pairs=len(pairs))

    def matches(self, item, where):
        """Against a scan or another model."""
        from .compare import deviation, read_reference
        item = {"file": item} if isinstance(item, str) else item
        _known(item, {"file", "within", "percent", "align", "units", "allow_unscanned"}, where)
        if not isinstance(item.get("file"), str):
            raise CADError(f"{where} needs a file")
        within = _number(item.get("within", self.room), f"{where} within")
        path = Path(self.base)/item["file"]
        reference, kind = read_reference(path)
        # Two models have no noise, so there every bit must fit.
        percent = _number(item.get("percent", 95 if kind == "points" else 100), f"{where} percent")
        spare = _number(item.get("allow_unscanned", 5), f"{where} allow_unscanned")
        if not within > 0 or not 0 < percent <= 100:
            raise CADError(f"{where}: within must be positive and percent at most 100")
        scale = UNITS.get(item.get("units", "mm"))
        if scale is None:
            raise CADError(f"{where}: unknown unit {item['units']!r}", hint=suggest(item["units"], UNITS))
        if scale != 1 and kind == "mesh":
            reference.apply_scale(scale)
        elif scale != 1:
            reference.points = reference.points*scale
        size = np.ptp(reference.points, axis=0) if kind == "points" else reference.extents
        ratio = float(np.linalg.norm(size)/np.linalg.norm(self.mesh.extents))
        if not 0.1 < ratio < 10:
            self.say(f"matches {path.name}", "fail", why=f"it is {ratio:.3g} times the size of the model; if that is only its unit, add \"units\"")
            return
        report = deviation(self.mesh, reference, kind, within*UNITS[self.unit], bool(item.get("align")))
        measured = report.pop("percent_within")
        length = lambda v: shown(v, self.unit)
        for key in ("median", "p95", "largest", "bias"):
            report[key] = length(report[key])
        for place in [*report.get("worst", []), *report.get("not_scanned", [])]:
            place["at"] = [length(v) for v in place["at"]]
            if "off" in place:
                place["off"] = length(place["off"])
        passed = measured >= percent and not report.get("places_off")
        hint = None
        if passed and report.get("percent_not_scanned", 0) > spare:
            self.say(f"matches {path.name}", "not measured", measured=measured, wanted=f"at least {percent:g}% within {within:g}", **report,
                     why=f"what was scanned fits, but {report['percent_not_scanned']:g}% of the model has no scan points near it",
                     hint="if those areas don't matter, or were checked another way, set \"allow_unscanned\" to the percentage you accept")
            return
        if not passed and not item.get("align"):
            hint = "if it only lies in another place, add \"align\": true"
        self.say(f"matches {path.name}", "pass" if passed else "fail", measured=measured, wanted=f"at least {percent:g}% within {within:g}", **report, hint=hint)


def _overlap(a, b):
    """What two solids share, or None. Faces that only touch share nothing."""
    one, two = np.reshape(a.bounding_box(), (2, 3)), np.reshape(b.bounding_box(), (2, 3))
    if (one[1] <= two[0]).any() or (two[1] <= one[0]).any():
        return None
    shared = a ^ b
    return shared if shared.volume() > max(1e-3, 1e-7*min(a.volume(), b.volume())) else None


class Named:
    """The parts of a loaded file, whose faces lie one part after the other in its mesh."""

    def __init__(self, mesh):
        self.mesh, self.ranges, start = mesh, {}, 0
        for name, count in mesh.parts:
            self.ranges[name] = (start, start := start + count)
        self.names = self.direct = list(self.ranges)

    def __getitem__(self, name):
        import trimesh
        used, faces = np.unique(self.mesh.faces[slice(*self.ranges[name])], return_inverse=True)
        return trimesh.Trimesh(vertices=self.mesh.vertices[used], faces=faces.reshape(-1, 3), process=False)


def judge(mesh, spec, base=".", unit=None, parts=None):
    """{"ok", counts, "results"}: ok only when everything was measured and holds."""
    check = Check(mesh, spec, base, unit, parts)
    results = check.run()
    count = lambda what: sum(r["result"] == what for r in results)
    return {"ok": count("pass") == len(results), "units": check.unit, "passed": count("pass"), "failed": count("fail"),
            "not_measured": count("not measured"), "results": results}


def describe(mesh, unit="mm", tolerance=None):
    """A spec that the model fulfils, to be edited or to guard later changes with."""
    from .features import detect
    seen = detect(mesh)
    spec = {"units": unit, "tolerance": tolerance if tolerance is not None else shown(0.1, unit), "size": [shown(v, unit) for v in mesh.extents]}
    if mesh.is_volume:
        from .inner import cavities
        spec["volume"] = {"is": shown(mesh.volume, unit, 3), "tolerance": shown(0.01*mesh.volume, unit, 3)}
        spec["pieces"], spec["cavities"] = len(mesh.split(only_watertight=False)), len(cavities(mesh))
    groups = {}
    for found in seen.features:
        f = convert(found.report(), unit)
        axis = next((n for n, v in AXES.items() if abs(np.dot(v, f["axis"])) > 0.99999), None) or [round(v, 6) for v in f["axis"]]
        entry = {"kind": f["kind"], "axis": axis, **{k: f[k] for k in ("diameter", "across_flats", "size", "corner_radius", "depth", "height") if k in f}}
        if "through" in f:
            entry["through"] = f["through"]
        groups.setdefault(repr(entry), (entry, []))[1].append(f["center"])
    spec["features"] = [{**entry, "at": places} for entry, places in groups.values()]
    if not spec["features"]:
        del spec["features"]
    return spec
