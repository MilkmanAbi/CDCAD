"""Recipe-level tessellation options and STEP product names and descriptions."""
import pytest

from cdcad import build_recipe, brep, resolve_recipe
from cdcad._common import CADError

needs_kernel = pytest.mark.skipif(not brep.available(), reason="cadquery-ocp (cdcad[brep]) is not installed")


def build(raw, tmp_path, exports):
    recipe = {"version": 1, **raw, "exports": exports}
    return build_recipe(resolve_recipe(recipe), tmp_path, tmp_path/"out", force=True)


@needs_kernel
def test_a_coarser_deflection_gives_fewer_triangles(tmp_path):
    solids = {"part": {"op": "sphere", "radius": 10}}
    fine = build({"solids": solids, "tessellation": {"deflection": 0.001}}, tmp_path/"fine",
                 [{"solid": "part", "path": "p.stl"}])
    coarse = build({"solids": solids, "tessellation": {"deflection": 0.5}}, tmp_path/"coarse",
                   [{"solid": "part", "path": "p.stl"}])
    assert coarse["exports"][0]["faces"] < fine["exports"][0]["faces"]
    assert coarse["exports"][0]["is_volume"] and fine["exports"][0]["is_volume"]


@needs_kernel
def test_a_smaller_angle_gives_more_triangles(tmp_path):
    solids = {"part": {"op": "cylinder", "radius": 10, "height": 10, "segments": 16}}
    default = build({"solids": solids}, tmp_path/"d", [{"solid": "part", "path": "p.stl"}])
    finer = build({"solids": solids, "tessellation": {"angle": 2}}, tmp_path/"f",
                  [{"solid": "part", "path": "p.stl"}])
    assert finer["exports"][0]["faces"] > default["exports"][0]["faces"]


def test_unknown_tessellation_keys_are_rejected():
    with pytest.raises(CADError):
        resolve_recipe({"version": 1, "solids": {"a": {"op": "box", "size": [1, 1, 1]}},
                        "tessellation": {"speed": 3}, "exports": []})


def test_step_header_carries_the_recipe_description_and_solid_name(tmp_path):
    raw = {"description": "Bracket for the printer", "solids": {
        "bracket": {"op": "repair", "input": "block"}, "block": {"op": "box", "size": [10, 10, 4]}}}
    build(raw, tmp_path, [{"solid": "bracket", "path": "b.step"}])
    text = (tmp_path/"out"/"b.step").read_text(encoding="ascii")
    assert "FILE_DESCRIPTION(('Bracket for the printer')" in text
    assert "PRODUCT('bracket','bracket'" in text


def test_tessellation_is_part_of_the_cache_key(tmp_path):
    from cdcad.engine import Engine
    base = {"version": 1, "solids": {"a": {"op": "box", "size": [5, 5, 5]}}, "exports": []}
    one = Engine(resolve_recipe({**base}), base=".").node_key("solids", "a")
    two = Engine(resolve_recipe({**base, "tessellation": {"angle": 5}}), base=".").node_key("solids", "a")
    assert one != two
