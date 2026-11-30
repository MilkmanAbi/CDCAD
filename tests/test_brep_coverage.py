"""B-rep coverage: edge selection by convexity, mirror, half-space cut and non-uniform scale."""
import math

import pytest

from cdcad import brep, build_recipe, resolve_recipe

needs_kernel = pytest.mark.skipif(not brep.available(), reason="cadquery-ocp (cdcad[brep]) is not installed")


def box(size):
    return brep.primitive({"op": "box", "size": size})


@needs_kernel
def test_union_edges_split_into_convex_and_concave():
    union = brep.build({"op": "union"}, [box([30, 20, 8]), brep._move(brep.primitive(
        {"op": "cylinder", "radius": 5, "height": 10}), 0, 0, 9)])
    faces = brep._faces(union)
    kinds = [brep.edge_convexity(union, faces, edge, 30) for edge in brep._unique_edges(union)]
    assert kinds.count("convex") == 13   # twelve box edges and the cylinder's top rim
    assert kinds.count("concave") == 1   # where the cylinder meets the top face


@needs_kernel
def test_concave_fillet_adds_material_and_convex_removes_it():
    union = brep.build({"op": "union"}, [box([30, 20, 8]), brep._move(brep.primitive(
        {"op": "cylinder", "radius": 5, "height": 10}), 0, 0, 9)])
    before = brep.volume(union)
    concave = brep.build({"op": "fillet", "radius": 1, "edges": "concave"}, [union])
    convex = brep.build({"op": "fillet", "radius": 1, "edges": "convex"}, [union])
    assert brep.volume(concave) > before
    assert brep.volume(convex) < before


@needs_kernel
def test_convex_fillet_of_a_box_matches_the_rounded_box_volume():
    rounded = brep.build({"op": "fillet", "radius": 1, "edges": "convex"}, [box([10, 10, 10])])
    expected = 1000 - 12*(1 - math.pi/4)*10
    assert brep.volume(rounded) == pytest.approx(expected, rel=0.01)


@needs_kernel
def test_mirror_reflects_across_the_plane():
    shape = brep._move(box([10, 10, 10]), 5, 0, 0)   # x from 0 to 10
    mirrored = brep.mirrored(shape, {"normal": [1, 0, 0], "origin": [0, 0, 0]})
    assert brep.volume(mirrored) == pytest.approx(1000, rel=1e-9)
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    bound = Bnd_Box()
    BRepBndLib.Add_s(mirrored, bound)
    assert bound.CornerMin().X() == pytest.approx(-10, abs=1e-6)
    assert bound.CornerMax().X() == pytest.approx(0, abs=1e-6)


@needs_kernel
def test_mirror_with_keep_fuses_both_halves():
    shape = brep._move(box([10, 10, 10]), 5, 0, 0)
    both = brep.mirrored(shape, {"normal": [1, 0, 0], "origin": [0, 0, 0], "keep": True})
    assert brep.volume(both) == pytest.approx(2000, rel=1e-9)


@needs_kernel
def test_cut_keeps_the_side_the_normal_points_to():
    upper = brep.cut_by_plane(box([10, 10, 10]), {"origin": [0, 0, 0], "normal": [0, 0, 1]})
    assert brep.volume(upper) == pytest.approx(500, rel=1e-6)
    lower = brep.cut_by_plane(box([10, 10, 10]), {"origin": [0, 0, 0], "normal": [0, 0, -1]})
    assert brep.volume(lower) == pytest.approx(500, rel=1e-6)


@needs_kernel
def test_non_uniform_scale_multiplies_the_volume():
    scaled = brep.transformed(box([10, 10, 10]), {"scale": [2, 1, 0.5]})
    assert brep.volume(scaled) == pytest.approx(1000, rel=1e-6)


@needs_kernel
def test_routing_accepts_the_new_operations(tmp_path):
    from cdcad.engine import Engine
    recipe = resolve_recipe({"version": 1, "solids": {
        "b": {"op": "box", "size": [10, 10, 10]},
        "m": {"op": "mirror", "input": "b", "normal": [1, 0, 0]},
        "c": {"op": "cut", "input": "m", "origin": [0, 0, 0], "normal": [0, 0, 1]},
        "s": {"op": "transform", "input": "c", "scale": [1, 2, 1]},
        "f": {"op": "fillet", "input": "s", "radius": 0.5, "edges": "convex"}}, "exports": []})
    engine = Engine(recipe, base=".")
    assert all(engine.brep_ok("solids", name) for name in ("m", "c", "s", "f"))


@needs_kernel
def test_open_cut_stays_on_the_mesh_path():
    from cdcad.engine import Engine
    recipe = resolve_recipe({"version": 1, "solids": {
        "b": {"op": "box", "size": [10, 10, 10]},
        "c": {"op": "cut", "input": "b", "origin": [0, 0, 0], "normal": [0, 0, 1], "cap": False}},
        "exports": []})
    assert not Engine(recipe, base=".").brep_ok("solids", "c")


@needs_kernel
def test_a_build_with_new_operations_is_valid(tmp_path):
    raw = {"version": 1, "solids": {
        "b": {"op": "box", "size": [30, 20, 8]},
        "p": {"op": "cylinder", "radius": 4, "height": 12},
        "pu": {"op": "transform", "input": "p", "translate": [0, 0, 6]},
        "u": {"op": "union", "inputs": ["b", "pu"]},
        "m": {"op": "mirror", "input": "u", "normal": [1, 0, 0], "keep": True},
        "part": {"op": "fillet", "input": "m", "radius": 1, "edges": "concave"}},
        "exports": [{"solid": "part", "path": "part.stl"}]}
    report = build_recipe(resolve_recipe(raw), tmp_path, tmp_path/"out", force=True)
    assert report["exports"][0]["is_volume"]
