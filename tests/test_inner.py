"""Hollowing, channels and looking inside."""
import json
import math

import numpy as np
import pytest
import trimesh

from cdcad._common import CADError
from cdcad.cli import main
from cdcad.engine import Engine
from cdcad.features import modify
from cdcad.inner import cavities, hollow, thickness
from cdcad.mesh import boolean, load_mesh
from cdcad.recipe import resolve_recipe

CIRCLE = 48*math.sin(math.tau/96)


def block():
    return trimesh.creation.box([60, 40, 20])


def run(capsys, *argv):
    code = main([str(a) for a in argv])
    out = capsys.readouterr()
    return code, json.loads(out.out or out.err)


@pytest.mark.parametrize("faces, space", [([], 56*36*16), (["top"], 56*36*18), (["left", "right"], 60*36*16)])
def test_hollow_box(faces, space):
    notes = []
    shell = hollow(block(), 2, faces, notes=notes)
    assert shell.is_volume and np.allclose(shell.bounds, block().bounds)
    assert block().volume - shell.volume == pytest.approx(space, rel=2e-3)
    assert thickness(shell)[1].min() == pytest.approx(2, abs=0.02)
    assert bool(notes) == (not faces) and len(cavities(shell)) == (not faces)


def test_hollow_keeps_a_wall_around_holes():
    drilled = boolean("difference", [block(), trimesh.creation.cylinder(5, 30, sections=96)])
    shell = hollow(drilled, 2, ["top"])
    expected = 18*(56*36 - CIRCLE*49)
    assert drilled.volume - shell.volume == pytest.approx(expected, rel=5e-3)


def test_lattice_and_core():
    fill = {"pattern": "gyroid", "cell": 12, "thickness": 1.5}
    small = trimesh.creation.box([30, 26, 20])
    filled, shell, core = hollow(small, 2, fill=fill), hollow(small, 2), hollow(small, 2, core=True)
    share = (filled.volume - shell.volume)/core.volume
    assert filled.is_volume and share == pytest.approx(3.09*1.5/12, abs=0.04)  # a gyroid has 3.09 area per cell
    assert shell.volume + core.volume == pytest.approx(small.volume)


def test_hollow_refuses_what_it_cannot_do():
    for arguments, words in [((11,), "no room"), ((2, ["hole9"]), "No feature"), ((2, [], {"cell": 2, "thickness": 1}), "no space")]:
        with pytest.raises(CADError, match=words):
            hollow(block(), *arguments)
    with pytest.raises(CADError, match="coarse"):
        hollow(trimesh.creation.box([600, 600, 600]), 0.5)


def channel(mesh, **edit):
    notes = []
    after = modify(mesh, [{"add": "channel", **edit}], notes)
    return mesh.volume - after.volume, after, notes


def test_channel_straight_bent_and_blind():
    assert channel(block(), path=[[-30, 0, 0], [30, 0, 0]], diameter=4)[0] == pytest.approx(CIRCLE*4*60, rel=1e-5)
    assert channel(block(), path=[[-30, 0, 0], [0, 0, 0], [0, 20, 0]], diameter=4, bend=6)[0] == pytest.approx(CIRCLE*4*(38 + 3*math.pi), rel=1e-3)
    volume, _, notes = channel(block(), path=[[-30, 0, 0], [29, 0, 0]], diameter=4)
    assert volume == pytest.approx(CIRCLE*4*59, rel=1e-5) and "1 mm" in notes[0]
    _, after, _ = channel(block(), path=[[-10, 0, 0], [10, 0, 0]], diameter=4)
    assert cavities(after)[0]["volume"] == pytest.approx(CIRCLE*4*20, rel=1e-4)


def test_channel_into_a_bore_leaves_the_far_side_alone():
    bored = boolean("difference", [block(), trimesh.creation.cylinder(2, 30, sections=96)])
    _, after, _ = channel(bored, path=[[-30, 0, 0], [-2, 0, 0]], diameter=2)
    removed = boolean("difference", [bored, after])
    assert removed.bounds[1][0] < 0


@pytest.mark.parametrize("edit, words", [
    ({"path": [[-30, 0, 0], [0, 0, 9.5], [30, 0, 0]], "diameter": 4}, "breaks out"),
    ({"path": [[-30, 0, 0], [0, 0, 0], [0, 20, 0]], "diameter": 4, "bend": 25}, "does not fit"),
    ({"path": [[-30, 0, 0], [0, 0, 0], [0, 20, 0]], "diameter": 4, "bend": 1}, "cannot follow"),
    ({"path": [[-30, 0, 50], [0, 0, 50]], "diameter": 4}, "meets no material"),
    ({"path": [[-30, 0, 0], [0, 0, 0]], "diameter": 4, "on": "top"}, "placed by its path"),
])
def test_unclear_channels_are_refused(edit, words):
    with pytest.raises(CADError, match=words):
        channel(block(), **edit)


def test_hollow_in_a_recipe(tmp_path):
    recipe = {"version": 1, "units": "cm", "solids": {
        "block": {"op": "box", "size": [6, 4, 2]}, "part": {"op": "hollow", "input": "block", "wall": 0.2, "open": ["top"]}},
        "exports": [{"solid": "part", "path": "part.stl"}]}
    assert 48 - Engine(resolve_recipe(recipe), tmp_path).get("solids", "part").volume == pytest.approx(5.6*3.6*1.8, rel=2e-3)


def test_commands(tmp_path, capsys):
    source, out = tmp_path/"block.stl", tmp_path/"out.stl"
    block().export(source)
    code, result = run(capsys, "hollow", source, "-o", out, "--wall", 2)
    assert code == 0 and result["notes"] and load_mesh(out).is_volume
    code, result = run(capsys, "inside", out, "--thinner-than", "2.5mm")
    assert code == 0 and result["cavity_volume"] == pytest.approx(56*36*16, rel=2e-3)
    assert result["walls"]["thinnest"] == pytest.approx(2, abs=0.02) and result["walls"]["thinner"]["percent"] > 50
    code, result = run(capsys, "section", out, "--x", 0, "--units", "in")
    piece = result["pieces"][0]
    assert result["across"] == "y" and piece["size"] == pytest.approx([40/25.4, 20/25.4], abs=1e-3)
    assert piece["openings"][0]["size"] == pytest.approx([36/25.4, 16/25.4], abs=1e-3)
    code, result = run(capsys, "modify", source, "-o", out, "--force", "--edit", "add channel path=-30,0,0;0,0,0;0,20,0 diameter=4 bend=6")
    assert code == 0 and "thinnest wall" in result["notes"][0]
    code, result = run(capsys, "hollow", source, "-o", out, "--force", "--wall", 2, "--fill", "gyroid")
    assert code and "--cell" in result["error"]
    code, result = run(capsys, "section", source, "--z", 40)
    assert code and "spans z" in result["hint"]


def test_open_face_must_look_into_the_open():
    slot = trimesh.creation.box([3, 50, 14])
    slot.apply_translation([0, 0, 5])
    slotted = boolean("difference", [block(), slot])
    from cdcad.features import detect
    inner = next(f.name for f in detect(slotted).faces if f.normal[0] > 0.9 and abs(f.middle[0] + 1.5) < 1e-6)
    with pytest.raises(CADError, match="stands in front"):
        hollow(slotted, 2, [inner])
    assert hollow(slotted, 2, ["bottom"]).is_volume


def test_messages_use_the_unit_of_the_recipe(tmp_path):
    recipe = {"version": 1, "units": "cm", "solids": {"block": {"op": "box", "size": [6, 4, 2]}, "part": {"op": "modify", "input": "block", "edits": [
        {"add": "channel", "path": [[-3, 1.6, 0], [3, 1.6, 0]], "diameter": 0.4}]}}, "exports": [{"solid": "part", "path": "part.stl"}]}
    engine = Engine(resolve_recipe(recipe), tmp_path)
    engine.get("solids", "part")
    assert "0.2 cm" in engine.notes[0]


@pytest.mark.parametrize("axis, at, area", [("x", 5, 40*20 - 36*16), ("y", 5, 60*20 - 56*16), ("z", 5, 60*40 - 56*36)])
def test_section_of_a_hollow_part(tmp_path, capsys, axis, at, area):
    hollow(block(), 2).export(tmp_path/"h.stl")
    result = run(capsys, "section", tmp_path/"h.stl", f"--{axis}", at)[1]
    assert result["area"] == pytest.approx(area, rel=2e-3) and len(result["pieces"][0]["openings"]) == 1
