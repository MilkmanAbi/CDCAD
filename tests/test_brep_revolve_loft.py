"""Exact revolve and loft on the B-rep kernel, and when they are used."""
import math

import pytest
from shapely.geometry import Point, Polygon, box

from cdcad import brep, build_recipe, resolve_recipe
from cdcad.engine import Engine

needs_kernel = pytest.mark.skipif(not brep.available(), reason="cadquery-ocp (cdcad[brep]) is not installed")


@needs_kernel
def test_revolve_is_exact():
    solid = brep.revolved(box(0, 0, 5, 10), {"angle": 360})
    assert brep.volume(solid) == pytest.approx(math.pi*25*10, rel=1e-9)


@needs_kernel
def test_a_half_turn_revolve_is_half_the_volume():
    solid = brep.revolved(box(0, 0, 5, 10), {"angle": 180})
    assert brep.volume(solid) == pytest.approx(math.pi*25*10/2, rel=1e-6)


@needs_kernel
def test_ruled_loft_between_squares_is_a_frustum():
    solid = brep.lofted([(box(-10, -10, 10, 10), 0), (box(-15, -15, 15, 15), 10)])
    # A frustum of square sections: h/3 (A1 + A2 + sqrt(A1 A2)) with A1 = 400, A2 = 900.
    assert brep.volume(solid) == pytest.approx(10/3*(400 + 900 + 600), rel=1e-9)


@needs_kernel
def test_smooth_loft_through_three_sections_is_a_closed_solid():
    sections = [(box(-5, -5, 5, 5), 0), (box(-5, -5, 5, 5), 5), (box(-5, -5, 5, 5), 10)]
    solid = brep.lofted(sections, smooth=True)
    assert brep.volume(solid) == pytest.approx(1000, rel=1e-9)


def _engine(profiles, solids):
    return Engine(resolve_recipe({"version": 1, "profiles": profiles, "solids": solids, "exports": []}), ".")


@needs_kernel
def test_routing_uses_the_kernel_for_plain_outlines():
    engine = _engine({"p": {"op": "rectangle", "size": [10, 10], "center": [5, 5]}},
                     {"r": {"op": "revolve", "profile": "p"}})
    assert engine.brep_ok("solids", "r")


@needs_kernel
def test_routing_keeps_holed_or_off_axis_profiles_on_meshes():
    holed = _engine({"p": {"op": "difference", "inputs": ["big", "hole"]},
                     "big": {"op": "rectangle", "size": [20, 20]},
                     "hole": {"op": "circle", "radius": 3}},
                    {"r": {"op": "revolve", "profile": "p"}})
    assert not holed.brep_ok("solids", "r")
    off_axis = _engine({"p": {"op": "rectangle", "size": [4, 4], "center": [-10, 0]}},
                       {"r": {"op": "revolve", "profile": "p"}})
    assert not off_axis.brep_ok("solids", "r")


@needs_kernel
def test_routing_keeps_unordered_sections_on_meshes():
    engine = _engine({"a": {"op": "rectangle", "size": [10, 10]}, "b": {"op": "circle", "radius": 4}},
                     {"l": {"op": "loft", "sections": [{"profile": "a", "z": 5}, {"profile": "b", "z": 0}]}})
    assert not engine.brep_ok("solids", "l")


@needs_kernel
def test_a_revolve_recipe_is_exact_in_its_report(tmp_path):
    raw = {"version": 1, "profiles": {"p": {"op": "polygon",
                                            "points": [[0, 0], [18, 0], [18, 3], [12, 3], [12, 18], [0, 24]]}},
           "solids": {"part": {"op": "revolve", "profile": "p"}},
           "exports": [{"solid": "part", "path": "part.stl"}]}
    report = build_recipe(resolve_recipe(raw), tmp_path, tmp_path/"out", force=True)
    assert report["exports"][0]["is_volume"]
    assert report["exports"][0]["volume"] == pytest.approx(
        brep.volume(brep.revolved(Polygon([(0, 0), (18, 0), (18, 3), (12, 3), (12, 18), (0, 24)]),
                                  {"angle": 360})), rel=0.002)


@needs_kernel
def test_a_loft_recipe_builds_and_exports_step(tmp_path):
    raw = {"version": 1, "profiles": {"a": {"op": "rectangle", "size": [20, 20]},
                                      "b": {"op": "rectangle", "size": [30, 30]}},
           "solids": {"part": {"op": "loft", "sections": [{"profile": "a", "z": 0}, {"profile": "b", "z": 10}]}},
           "exports": [{"solid": "part", "path": "part.step"}, {"solid": "part", "path": "part.stl"}]}
    report = build_recipe(resolve_recipe(raw), tmp_path, tmp_path/"out", force=True)
    assert all(e["is_volume"] for e in report["exports"])
    assert report["exports"][0]["volume"] == pytest.approx(10/3*1900, rel=1e-6)
    assert "CONICAL_SURFACE" in (tmp_path/"out"/"part.step").read_text(encoding="ascii") or \
        "PLANE" in (tmp_path/"out"/"part.step").read_text(encoding="ascii")
