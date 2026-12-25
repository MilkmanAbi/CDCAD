"""The B-rep kernel and the mesh path make the same part, and broken shapes are never written."""
import math

import numpy as np
import pytest

from cdcad import brep, build_recipe, resolve_recipe
from cdcad._common import CADError
from cdcad.engine import Engine

needs_kernel = pytest.mark.skipif(not brep.available(), reason="cadquery-ocp (cdcad[brep]) is not installed")
KERNELS = [pytest.param(True, marks=needs_kernel, id="brep"), pytest.param(False, id="mesh")]


def use_kernel(monkeypatch, on):
    if not on:
        monkeypatch.setattr(brep, "available", lambda: False)


def recipe(solids, profiles=None, path="part.stl", **extra):
    return resolve_recipe({"version": 1, "profiles": profiles or {}, "solids": solids,
                           "exports": [{"solid": "part", "path": path}], **extra})


def mesh(solids, profiles=None):
    return Engine(recipe(solids, profiles), ".").get("solids", "part")


def moved_box(offset, cut):
    return {"b": {"op": "box", "size": [10, 10, 10]}, "t": {"op": "transform", "input": "b", "translate": offset},
            "part": {"op": "cut", "input": "t", **cut}}


@pytest.mark.parametrize("kernel", KERNELS)
@pytest.mark.parametrize("x", [0, 17, 22, 40, -500])
def test_cut_does_not_depend_on_where_the_origin_lies_on_the_plane(monkeypatch, kernel, x):
    use_kernel(monkeypatch, kernel)
    part = mesh(moved_box([x, 0, 0], {"origin": [0, 0, 0], "normal": [0, 0, 1]}))
    assert part.volume == pytest.approx(500, rel=1e-4)


@pytest.mark.parametrize("kernel", KERNELS)
def test_cut_with_a_tilted_plane_far_away(monkeypatch, kernel):
    use_kernel(monkeypatch, kernel)
    # The plane x + z = 60 passes through the centre of the box at (60, 0, 0).
    part = mesh(moved_box([60, 0, 0], {"origin": [0, 0, 60], "normal": [1, 0, 1]}))
    assert part.volume == pytest.approx(500, rel=1e-4)


@pytest.mark.parametrize("kernel", KERNELS)
def test_cut_that_misses_keeps_everything_or_nothing(monkeypatch, kernel):
    use_kernel(monkeypatch, kernel)
    assert mesh(moved_box([0, 0, 0], {"origin": [0, 0, -300], "normal": [0, 0, 1]})).volume == pytest.approx(1000, rel=1e-4)
    with pytest.raises(CADError):
        mesh(moved_box([0, 0, 0], {"origin": [0, 0, 300], "normal": [0, 0, 1]}))


PLATE = {"o": {"op": "rectangle", "size": [60, 40], "radius": 3}, "h": {"op": "circle", "radius": 4},
         "d": {"op": "difference", "inputs": ["o", "h"]}}


@needs_kernel
def test_a_fillet_that_comes_out_broken_is_retried_smaller(tmp_path):
    solids = {"e": {"op": "extrude", "profile": "d", "height": 6}, "part": {"op": "fillet", "input": "e", "radius": 1}}
    for path in ("part.stl", "part.step"):
        report = build_recipe(recipe(solids, PLATE, path), tmp_path, tmp_path/"out")
        assert report["exports"][0]["is_volume"]
        assert "used 0.5 instead" in report["notes"][0]


@needs_kernel
@pytest.mark.parametrize("radius", [2.5, 3, 5])
def test_a_fillet_too_large_for_the_box_still_gives_a_solid(tmp_path, radius):
    solids = {"b": {"op": "box", "size": [20, 20, 4]}, "part": {"op": "fillet", "input": "b", "radius": radius}}
    engine = Engine(recipe(solids), ".")
    assert engine.get("solids", "part").is_volume and brep.is_valid(engine.shape("solids", "part"))
    assert engine.notes


@needs_kernel
def test_step_refuses_a_solid_that_is_not_closed(tmp_path, monkeypatch):
    good = brep.tessellate
    def torn(*args, **kwargs):
        result = good(*args, **kwargs)
        result.update_faces(np.arange(len(result.faces)) > 0)
        return result
    monkeypatch.setattr(brep, "tessellate", torn)
    with pytest.raises(CADError, match="watertight"):
        build_recipe(recipe({"part": {"op": "box", "size": [5, 5, 5]}}, path="part.step"), tmp_path, tmp_path/"out")
    assert not (tmp_path/"out"/"part.step").exists()


@needs_kernel
def test_notes_survive_the_cache(tmp_path):
    solids = {"b": {"op": "box", "size": [20, 20, 4]}, "part": {"op": "fillet", "input": "b", "radius": 3}}
    first, second = (build_recipe(recipe(solids), tmp_path, tmp_path/"out", force=True, cache_dir=tmp_path/"cache")
                     for _ in range(2))
    assert second["trace"][0]["cache_hit"]
    assert first["notes"] == second["notes"]


@pytest.mark.parametrize("node", [
    {"op": "cylinder", "radius": 10, "height": 5, "segments": 6},
    {"op": "cone", "radius": 10, "height": 5, "segments": 6},
    {"op": "cone", "radius": 10, "radius_top": 4, "height": 5, "segments": 5},
    {"op": "cone", "radius": 10, "radius_top": 10, "height": 5, "segments": 7},
    {"op": "torus", "major": 10, "minor": 3, "segments": 8, "minor_segments": 6},
    {"op": "sphere", "radius": 10, "subdivisions": 1},
    {"op": "revolve", "profile": "p", "segments": 6},
], ids=lambda n: n["op"] + str(n.get("radius_top", "")))
@needs_kernel
def test_a_given_number_of_sides_means_the_same_with_and_without_the_kernel(monkeypatch, node):
    profiles = {"p": {"op": "polygon", "points": [[0, 0], [10, 0], [6, 8], [0, 8]]}}
    exact = mesh({"part": node}, profiles)
    monkeypatch.setattr(brep, "available", lambda: False)
    plain = mesh({"part": node}, profiles)
    assert exact.volume == pytest.approx(plain.volume, rel=1e-6)
    assert np.allclose(exact.bounds, plain.bounds, atol=1e-5)


@needs_kernel
def test_a_hexagon_keeps_its_sides_through_a_boolean_and_a_fillet():
    hexagon = {"op": "cylinder", "radius": 10, "height": 5, "segments": 6}
    pocket = mesh({"b": {"op": "box", "size": [40, 40, 3]}, "h": hexagon,
                   "part": {"op": "difference", "inputs": ["b", "h"]}})
    assert pocket.volume == pytest.approx(4800 - 3*1.5*math.sqrt(3)*100, rel=1e-6)
    assert mesh({"h": hexagon, "part": {"op": "fillet", "input": "h", "radius": 0.5}}).is_volume


@needs_kernel
def test_without_segments_the_kernel_is_round():
    assert mesh({"part": {"op": "cylinder", "radius": 10, "height": 5}}).volume == pytest.approx(500*math.pi, rel=2e-3)
    assert mesh({"part": {"op": "cone", "radius": 5, "radius_top": 5, "height": 10}}).volume == pytest.approx(250*math.pi, rel=2e-3)


@needs_kernel
def test_installing_the_kernel_changes_the_cache_key(monkeypatch):
    made = recipe({"part": {"op": "cylinder", "radius": 10, "height": 5}})
    with_kernel = Engine(made, ".").node_key("solids", "part")
    monkeypatch.setattr(brep, "available", lambda: False)
    assert Engine(made, ".").node_key("solids", "part") != with_kernel


@needs_kernel
def test_projects_write_exact_step(tmp_path):
    from cdcad.project_build import project_build
    from cdcad.project_store import init_project, mutate, segment_recipe
    init_project(tmp_path/"p", "p", "blank")

    def add(state):
        state["project"]["segments"]["pin"] = {"path": "segments/structure/pin.json", "solid": "part", "layer": "structure"}
        state["segments"]["pin"] = segment_recipe({"op": "cylinder", "radius": 4, "height": 9})
    mutate(tmp_path/"p", "put", add)
    from pathlib import Path
    output = project_build(tmp_path/"p", format="step")["outputs"][0]
    assert "CYLINDRICAL_SURFACE" in Path(output["path"]).read_text(encoding="ascii")
