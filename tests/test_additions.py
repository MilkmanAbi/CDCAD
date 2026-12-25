"""New features added to an existing solid by ``modify``."""
import json
import math

import numpy as np
import pytest
import trimesh

from cdcad._common import CADError
from cdcad.cli import main
from cdcad.engine import Engine
from cdcad.features import detect, modify
from cdcad.mesh import boolean, load_mesh
from cdcad.recipe import resolve_recipe
from cdcad.sides import Side

CIRCLE = 48*math.sin(math.tau/96)  # area of the 96-sided circle of radius 1


def block(x=60, y=40, z=20):
    mesh = trimesh.creation.box([x, y, z])
    mesh.apply_translation([x/2 + 7, y/2 - 11, z/2 + 3])  # nowhere near the origin
    return mesh


def tray():
    """60 x 40 x 20 outside, walls and floor 2, open at the top."""
    inside = trimesh.creation.box([56, 36, 18.5])
    inside.apply_translation([37, 9, 5 + 9.25])
    return boolean("difference", [block(), inside])


def removed(mesh, *edits, notes=None):
    return mesh.volume - modify(mesh, list(edits), notes).volume


def run(capsys, *argv):
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, json.loads(out.out or out.err)


def test_hole_through_and_blind():
    edit = {"add": "hole", "on": "top", "at": [20, 10], "diameter": 6}
    assert removed(block(), {**edit, "through": True}) == pytest.approx(CIRCLE*9*20, rel=1e-5)
    assert removed(block(), {**edit, "depth": 5}) == pytest.approx(CIRCLE*9*5, rel=1e-5)
    hole = next(f for f in detect(modify(block(), [{**edit, "depth": 5}])).features)
    assert np.allclose(hole.middle, [27, -1, 20.5], atol=1e-4) and hole.diameter == pytest.approx(6, abs=1e-3)


@pytest.mark.parametrize("side", ["top", "bottom", "left", "right", "front", "back"])
def test_place_is_what_views_prints(side):
    mesh = block()
    edited = modify(mesh, [{"add": "hole", "on": side, "at": [13, 6], "diameter": 4, "depth": 3}])
    seen = Side(side, detect(edited), True).report()["features"]
    assert [f["at"] for f in seen] == [[13, 6]] and seen[0]["depth"] == 3


def test_through_stops_after_the_first_wall():
    edit = {"add": "hole", "on": "front", "at": [30, 10], "diameter": 4}
    assert removed(tray(), {**edit, "through": True}) == pytest.approx(CIRCLE*4*2, rel=1e-4)
    assert removed(tray(), {**edit, "through": "all"}) == pytest.approx(CIRCLE*4*4, rel=1e-4)
    # Down the length of a side wall: from outside into the floor and wall together, the end is unclear.
    with pytest.raises(CADError, match="unclear"):
        modify(tray(), [{"add": "hole", "on": "front", "at": [2, 10], "diameter": 3, "through": True}])


def test_widened_holes():
    edit = {"add": "hole", "on": "top", "at": [30, 20], "diameter": 5, "through": True}
    assert removed(block(), {**edit, "counterbore": [10, 4]}) == pytest.approx(CIRCLE*(6.25*20 + (25 - 6.25)*4), rel=1e-5)
    cone = CIRCLE*2.5/3*(25 + 12.5 + 6.25) - CIRCLE*6.25*2.5
    assert removed(block(), {**edit, "countersink": 10}) == pytest.approx(CIRCLE*6.25*20 + cone, rel=1e-4)
    with pytest.raises(CADError, match="wider"):
        modify(block(), [{**edit, "countersink": 4}])


def test_patterns():
    ring = {"add": "hole", "on": "top", "at": "center", "circle": 24, "count": 6, "start": 30, "diameter": 3, "depth": 4}
    assert removed(block(), ring) == pytest.approx(6*CIRCLE*2.25*4, rel=1e-5)
    grid = {"add": "hole", "on": "top", "at": "center", "grid": [3, 2], "step": [15, 20], "diameter": 3, "depth": 4}
    found = detect(modify(block(), [grid])).features
    assert sorted(tuple(np.round(f.middle[:2] - [37, 9], 3)) for f in found) == [(x, y) for x in (-15, 0, 15) for y in (-10, 10)]
    with pytest.raises(CADError, match="overlap"):
        modify(block(), [{**ring, "circle": 4}])


def test_pocket_slot_hex_and_boss():
    at = {"on": "top", "at": [30, 20]}
    assert removed(block(), {"add": "pocket", "size": [20, 10], "depth": 4, **at}) == pytest.approx(800, rel=1e-5)
    assert removed(block(), {"add": "slot", "size": [20, 8], "depth": 4, **at}) == pytest.approx(4*(12*8 + CIRCLE*16), rel=1e-4)
    assert removed(block(), {"add": "hex", "diameter": 8, "depth": 4, **at}) == pytest.approx(4*32*math.sqrt(3), rel=1e-5)
    boss = {"add": "boss", "diameter": 12, "height": 6, "hole": 4, "hole_depth": 9, **at}
    assert -removed(block(), boss) == pytest.approx(CIRCLE*(36*6 - 4*9), rel=1e-4)


def test_like_copies_size_and_depth():
    start = modify(block(), [{"add": "hole", "on": "top", "at": [10, 10], "diameter": 5, "depth": 7}])
    assert removed(start, {"like": "hole1", "on": "top", "at": [40, 20]}) == pytest.approx(CIRCLE*6.25*7, rel=1e-4)


def test_slanted_hole():
    after = modify(block(), [{"add": "hole", "at": [37, 9, 23], "direction": [1, 0, -1], "diameter": 4, "through": True}])
    hole = detect(after).features[0]
    assert abs(hole.axis @ np.array([1, 0, -1])/math.sqrt(2)) == pytest.approx(1, abs=1e-6) and hole.lo.open and hole.hi.open
    assert block().volume - after.volume == pytest.approx(CIRCLE*4*20*math.sqrt(2), rel=1e-3)


def test_new_features_follow_a_pushed_face():
    after = modify(block(), [{"add": "hole", "on": "top", "at": [30, 20], "diameter": 6, "depth": 5}, {"feature": "top", "offset": 3}])
    assert after.volume == pytest.approx(60*40*23 - CIRCLE*9*5, rel=1e-5)


@pytest.mark.parametrize("edit, words", [
    ({"add": "hole", "on": "top", "at": [1, 10], "diameter": 6, "depth": 5}, "reaches over the edge"),
    ({"add": "hole", "on": "top", "at": [100, 10], "diameter": 6, "depth": 5}, "There is no top"),
    ({"add": "hole", "on": "top", "at": [20, 10], "diameter": 6}, "exactly one of depth"),
    ({"add": "hole", "on": "top", "at": [20, 10], "diameter": 6, "depth": 20}, "goes right through"),
    ({"add": "hole", "on": "top", "at": [20, 10], "depth": 5}, "needs diameter"),
    ({"add": "hole", "on": "top", "at": [20, 10], "diameter": 6, "depth": 5, "size": [2, 2]}, "does not take size"),
    ({"add": "hole", "at": [20, 10], "diameter": 6, "depth": 5}, "needs the face"),
    ({"add": "hole", "on": "top", "diameter": 6, "depth": 5}, "Where should"),
    ({"add": "hole", "at": [0, 0, 90], "direction": [1, 0, 0], "diameter": 6, "through": True}, "misses the part"),
])
def test_unclear_additions_are_refused(edit, words):
    with pytest.raises(CADError, match=words):
        modify(block(), [edit])


def test_overhang_is_allowed_when_asked():
    edit = {"add": "hole", "on": "top", "at": [0, 20], "diameter": 6, "depth": 5, "overhang": True}
    assert removed(block(), edit) == pytest.approx(CIRCLE*9*5/2, rel=1e-3)


def test_recipe_with_a_profile(tmp_path):
    def build(width):
        recipe = {"version": 1, "profiles": {"mark": {"op": "rectangle", "size": [width, 5]}},
                  "solids": {"base": {"op": "box", "size": [40, 30, 10]},
                             "part": {"op": "modify", "input": "base", "edits": [
                                 {"add": "shape", "profile": "mark", "on": "top", "at": "center", "height": 2}]}},
                  "exports": [{"solid": "part", "path": "part.stl"}]}
        return Engine(resolve_recipe(recipe), tmp_path, tmp_path/"cache").get("solids", "part").volume
    assert build(10) == pytest.approx(12100) and build(20) == pytest.approx(12200)  # the cache sees the profile change


def test_command_line(tmp_path, capsys):
    source, out = tmp_path/"block.stl", tmp_path/"out.stl"
    block().export(source)
    code, result = run(capsys, "modify", source, "-o", out, "--edit", "add hole on=top at=10,10;50,10 diameter=5 through",
                       "--edit", 'add shape on=front at=center text="A 1" letter=5 depth=1')
    assert code == 0 and result["is_volume"] and sum(f["change"] == "added" for f in result["changes"]["features"]) >= 2
    assert load_mesh(out).is_volume
    code, result = run(capsys, "--pretty", "modify", source, "-o", out, "--force", "--units", "in", "--edit",
                       json.dumps({"add": "hole", "on": "top", "at": "center", "circle": 1, "count": 4, "start": 45, "diameter": "1/8in", "depth": 0.25}))
    assert code == 0 and result["changes"]["volume"]["removed"] == pytest.approx(4*CIRCLE/16**2/4, rel=1e-3)
    (tmp_path/"mark.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"><rect id="a" width="20" height="10"/></svg>')
    code, result = run(capsys, "modify", source, "-o", out, "--force", "--edit", f'add shape on=top at=center file="{(tmp_path/"mark.svg").as_posix()}" width=30 height=2')
    assert code == 0 and result["changes"]["volume"]["added"] == pytest.approx(30*15*2, rel=1e-4)


def test_command_line_mistakes(tmp_path, capsys):
    source = tmp_path/"block.stl"
    block().export(source)
    for text, words in [("add hole on=top at=1 diameter=5 through", "A,B"), ("add hole on=top at=10,10 diameter=5 through=maybe", "through=maybe"),
                        ("add shape on=top at=center text=A depth=1", "letter"), ('add shape on=top text="A', "quote"),
                        ("add shape on=top at=center file=x.png depth=1", "SVG or DXF")]:
        code, result = run(capsys, "modify", source, "-o", tmp_path/"o.stl", "--edit", text)
        assert code and words in result["error"], result
    assert not (tmp_path/"o.stl").exists()


def test_a_profile_in_an_edit_survives_projects_and_the_builder(tmp_path, capsys):
    from cdcad.builder import Recipe
    recipe = Recipe()
    mark = recipe.rectangle([10, 5])
    base = recipe.box([40, 30, 10])
    part = recipe.modify(base, [{"add": "shape", "profile": mark, "on": "top", "at": "center", "height": 2}])
    recipe.export(part, "part.stl")
    recipe.save(tmp_path/"part.json")
    assert run(capsys, "build", tmp_path/"part.json")[1]["exports"][0]["volume"] == pytest.approx(12100)
    mark.rename("mark")
    assert recipe.data["solids"][part.name]["edits"][0]["profile"] == "mark"

    from cdcad.project_model import compile_project
    document = {k: v for k, v in recipe.data.items() if v}
    manifest = {"project_version": 1, "assemblies": {}, "name": "p", "units": "mm", "layers": {"l": {}}, "segments": {"a": {"path": "segments/part.json", "solid": part.name, "layer": "l"}}}
    compiled = compile_project(tmp_path, {"project": manifest, "segments": {"a": document}})
    compiled = compiled[0] if isinstance(compiled, tuple) else compiled
    assert compiled["solids"][f"a::{part.name}"]["edits"][0]["profile"] == "a::mark"


def test_clean_up_that_moves_a_surface_is_not_used():
    from cdcad.features import _tidy

    class Body:
        def __init__(self, volume):
            self.size = volume
        def volume(self):
            return self.size
        def surface_area(self):
            return 600.0
        def as_original(self):
            return self
        def simplify(self, tolerance):
            return Body(self.size - (0.4 if tolerance > 1e-9 else 0))
    assert _tidy(Body(490.0), 2e-5).volume() == 490.0
