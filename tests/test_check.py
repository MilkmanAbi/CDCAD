"""A model against a specification, a scan or another model."""
import json

import numpy as np
import pytest
import trimesh

from cdcad._common import CADError
from cdcad.cli import main
from cdcad.compare import Surface, align, sampled
from cdcad.spec import describe, judge, limits


def plate(hole=6.0, shift=0.0, extra=()):
    """80 x 50 x 8 on z = 0 with four holes at (+-30, +-15) and a boss."""
    body = trimesh.creation.box((80, 50, 8)).apply_translation((0, 0, 4))
    boss = trimesh.creation.cylinder(7, 12, sections=96).apply_translation((8, 0, 10))
    body = trimesh.boolean.union([body, boss], engine="manifold")
    drills = [trimesh.creation.cylinder(hole/2, 40, sections=96).apply_translation((x + (shift if x > 0 and y > 0 else 0), y, 0)) for x in (-30, 30) for y in (-15, 15)]
    return trimesh.boolean.difference([body, *drills, *extra], engine="manifold")


HOLES = {"name": "bolts", "kind": "hole", "diameter": 6, "axis": "z", "through": True, "at": [[-30, -15], [-30, 15], [30, -15], [30, 15]]}


def lines(report, result):
    return [r for r in report["results"] if r["result"] == result]


def run(capsys, *argv):
    code = main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, json.loads(out or err)


def test_a_part_as_specified_passes_every_line():
    spec = {"size": [80, 50, None], "volume": {"min": 30000, "max": 34000}, "mass": {"max": 45}, "density": 1.24, "pieces": 1, "cavities": 0, "wall": {"min": 3},
            "fits": [100, 60, 90], "features": [HOLES, {"kind": "hole", "diameter": [5.9, 6.1], "count": 4}, {"kind": "boss", "diameter": 14, "height": 8}],
            "distances": [{"between": ["hole1", "hole2"], "is": 30}, {"between": ["top", "bottom"], "min": 7.9, "max": 16.1}]}
    report = judge(plate(), spec)
    assert report["ok"], lines(report, "fail") + lines(report, "not measured")
    assert report["passed"] == len(report["results"]) == 17


@pytest.mark.parametrize("model, line, words", [
    (plate(hole=5.6), HOLES, {"what": "diameter", "measured": 5.6}),
    (plate(shift=0.8), HOLES, {"off_position": 0.8, "wanted": "within 0.1"}),
    (plate(), {**HOLES, "at": [[-30, -15], [-30, -15]]}, {"off_position": 30.0}),
    (plate(), {"kind": "hole", "diameter": 6, "count": 5}, {"measured": 4}),
    (plate(), {**HOLES, "through": False}, {"what": "through", "measured": True}),
    (plate(), {"kind": "slot"}, {"measured": 0})])
def test_what_is_wrong_with_features_is_named(model, line, words):
    report = judge(model, {"features": [line]})
    assert not report["ok"] and report["failed"] >= 1
    assert any(all(bad.get(k) == pytest.approx(v, abs=0.01) if isinstance(v, float) else bad.get(k) == v for k, v in words.items()) for bad in lines(report, "fail"))


def test_two_places_need_two_features_and_the_right_one_is_blamed():
    report = judge(plate(shift=0.8), {"features": [HOLES]})
    assert report["failed"] == 1 and "(30, 15, -)" in lines(report, "fail")[0]["check"]


def test_thin_walls_wrong_sizes_and_too_small_a_bed():
    slit = trimesh.creation.box((10, 1, 40)).apply_translation((0, 23.9, 0))  # leaves 0.6
    report = judge(plate(extra=[slit]), {"wall": {"min": 1}, "size": {"x": {"is": 81, "tolerance": 0.5}}, "fits": [70, 60, 60], "pieces": 2})
    bad = {r["check"]: r for r in lines(report, "fail")}
    assert set(bad) == {"wall", "size x", "fits", "pieces"} and bad["wall"]["measured"] == pytest.approx(0.6, abs=0.01)
    assert abs(bad["wall"]["at"][0][1]) > 24 and report["exit" if False else "ok"] is False
    assert judge(plate(extra=[slit]), {"wall": {"min": 1, "allow_percent": 5}})["ok"]


def test_what_cannot_be_measured_is_not_a_pass():
    whole = plate()
    opened = trimesh.Trimesh(whole.vertices, whole.faces[:-3], process=False)
    report = judge(opened, {"volume": 100, "wall": 1, "cavities": 0})
    assert not report["ok"] and report["not_measured"] == 3 and lines(report, "fail")[0]["check"] == "closed solid"
    ball = trimesh.creation.icosphere(4, 20)
    ball.vertices += np.random.default_rng(0).normal(0, 0.05, ball.vertices.shape)
    assert judge(ball, {"features": [{"kind": "hole"}]})["not_measured"] == 1
    assert lines(judge(whole, {"distances": [{"between": ["hole1", "hole99"], "is": 4}]}), "not measured")
    assert lines(judge(whole, {"distances": [{"between": ["left", "top"], "is": 4}]}), "not measured")


@pytest.mark.parametrize("spec, words", [
    ({}, "asks for nothing"), ({"sizes": [1, 2, 3]}, "unknown entry"), ({"size": [1, 2]}, "x, y, z"), ({"mass": 3}, "density"), ({"features": [{"kind": "hoel"}]}, "unknown kind"),
    ({"features": [{"diamter": 3}]}, "unknown entry"), ({"features": [{"at": [[1, 2]]}]}, "needs axis"), ({"size": {"x": [3, 1]}}, "above the highest"),
    ({"pieces": 1.5}, "whole number"), ({"volume": True}, "must be a number"), ({"matches": {"within": 1}}, "needs a file"), ({"units": "parsec", "pieces": 1}, "Unknown unit")])
def test_a_wrong_spec_is_refused(spec, words):
    with pytest.raises(CADError, match=words):
        judge(plate(), spec)


def test_limits():
    assert limits(5, 0.1, "") == (4.9, 5.1) and limits({"is": 5, "tolerance": 1}, 0.1, "") == (4, 6)
    assert limits([1, 2], 0, "") == (1, 2) and limits({"min": 1}, 0, "")[0] == 1


def test_units_of_the_spec():
    report = judge(plate(), {"units": "in", "tolerance": 0.005, "size": [80/25.4, 50/25.4, 16/25.4], "features": [{"diameter": 6/25.4, "count": 4}]})
    assert report["ok"] and report["units"] == "in" and report["results"][1]["measured"] == pytest.approx(3.1496, abs=1e-3)


@pytest.mark.parametrize("unit", ["mm", "in"])
def test_a_spec_made_from_a_model_holds_for_it_and_not_for_an_edited_one(unit):
    spec = json.loads(json.dumps(describe(plate(), unit)))
    assert judge(plate(), spec)["ok"] and sum(len(f["at"]) for f in spec["features"]) == 5
    assert not judge(plate(shift=0.8), spec)["ok"]


def test_distances_are_exact_and_signed():
    box = Surface(trimesh.creation.box((10, 10, 10)))
    off, _ = box.nearest(np.array([[0, 0, 7.0], [0, 0, 4.0], [8, 9, 0.0], [6, 6, 6.0], [1, 2, 5.0]]))
    np.testing.assert_allclose(off, [2, -1, 5, 3**0.5, 0], atol=1e-9)


def test_a_turned_scan_is_laid_on_the_model():
    model = plate(shift=3)
    points = sampled(model, 30_000, seed=4)[0]
    points = points[points[:, 2] > 0.5] + np.random.default_rng(1).normal(0, 0.05, (int((points[:, 2] > 0.5).sum()), 3))
    turn = trimesh.transformations.euler_matrix(2.5, -1.1, 0.7)
    turn[:3, 3] = 40, -300, 12
    back = align(trimesh.transform_points(points, turn), model, 0.05)
    np.testing.assert_allclose(back @ turn, np.eye(4), atol=0.03)


def test_against_a_scan_and_another_model(tmp_path, capsys):
    plate().export(tmp_path/"part.stl")
    plate(shift=2).export(tmp_path/"other.stl")
    turn = trimesh.transformations.euler_matrix(0.4, 0.2, 2.0)
    np.savetxt(tmp_path/"scan.xyz", trimesh.transform_points(sampled(plate(), 30_000)[0], turn)/1000, fmt="%.7f")
    code, report = run(capsys, "check", tmp_path/"part.stl", "--against", tmp_path/"part.stl", "--within", 0.01, "--percent", 100)
    assert code == 0 and report["results"][-1]["largest"] < 1e-6
    code, report = run(capsys, "check", tmp_path/"part.stl", "--against", tmp_path/"other.stl", "--within", 0.1, "--percent", 100, "--image", tmp_path/"p.png")
    worst = report["results"][-1]["worst"][0]
    assert code == 2 and np.hypot(worst["at"][0] - 31, worst["at"][1] - 15) < 5 and (tmp_path/"p.png").is_file()
    (tmp_path/"spec.json").write_text(json.dumps({"matches": {"file": "scan.xyz", "units": "m", "align": True, "within": 0.05}}))
    code, report = run(capsys, "check", tmp_path/"part.stl", tmp_path/"spec.json")
    assert code == 0 and report["results"][-1]["percent_not_scanned"] < 1
    code, report = run(capsys, "check", tmp_path/"part.stl", "--against", tmp_path/"scan.xyz")
    assert code == 2 and "units" in report["results"][-1]["why"]


@pytest.mark.parametrize("noise", [None, 0.03, 0.1])
@pytest.mark.parametrize("wrong", ["hole", "boss", None])
def test_small_differences_fail_at_the_default_settings(tmp_path, capsys, noise, wrong):
    """One hole 1 mm too large, or a missing boss, is a small share of the surface."""
    plate().export(tmp_path/"part.stl")
    other = plate()
    if wrong == "hole":
        drill = trimesh.creation.cylinder(3.5, 40, sections=96).apply_translation((30, 15, 0))
        other = trimesh.boolean.difference([other, drill], engine="manifold")
    elif wrong == "boss":
        other = other.slice_plane([0, 0, 8], [0, 0, -1], cap=True)
    file = tmp_path/"other.stl"
    if noise is None:
        other.export(file)
    else:
        file = tmp_path/"other.xyz"
        points = sampled(other, 60_000, seed=9)[0]
        np.savetxt(file, points + np.random.default_rng(3).normal(0, noise, points.shape), fmt="%.5f")
    code, report = run(capsys, "check", tmp_path/"part.stl", "--against", file)
    assert code == (2 if wrong else 0) and report["failed"] == (1 if wrong else 0)
    if wrong == "hole":
        assert np.hypot(*np.subtract(report["results"][-1]["worst"][0]["at"][:2], [30, 15])) == pytest.approx(3.4, abs=0.8)


def test_a_scan_that_missed_part_of_the_model_is_not_a_pass(tmp_path, capsys):
    plate().export(tmp_path/"part.stl")
    points = sampled(plate(), 40_000)[0]
    np.savetxt(tmp_path/"scan.xyz", points[points[:, 2] > 0.01], fmt="%.5f")
    code, report = run(capsys, "check", tmp_path/"part.stl", "--against", tmp_path/"scan.xyz")
    line = report["results"][-1]
    assert code == 2 and line["result"] == "not measured" and line["percent_not_scanned"] > 20 and line["not_scanned"][0]["at"][2] == pytest.approx(0, abs=0.01)
    assert run(capsys, "check", tmp_path/"part.stl", "--against", tmp_path/"scan.xyz", "--allow-unscanned", 45)[0] == 0


def test_the_command_makes_a_spec_and_checks_a_recipe(tmp_path, capsys):
    recipe = {"version": 1, "params": {"d": 6}, "solids": {
        "block": {"op": "box", "size": [40, 30, 10]}, "drill": {"op": "cylinder", "radius": "=d/2", "height": 30},
        "part": {"op": "difference", "inputs": ["block", "drill"]}}, "exports": [{"solid": "part", "path": "part.stl"}]}
    (tmp_path/"part.json").write_text(json.dumps(recipe))
    code, report = run(capsys, "check", tmp_path/"part.json", "--make", tmp_path/"spec.json")
    assert code == 0 and report["features"] == 1
    assert run(capsys, "check", tmp_path/"part.json", tmp_path/"spec.json")[0] == 0
    code, report = run(capsys, "check", tmp_path/"part.json", tmp_path/"spec.json", "--set", "d=8")
    assert code == 2 and report["ok"] is False and any(r.get("measured") == 8 for r in report["results"])
    for more, words in [([], "Nothing to check"), (["--within", 1, tmp_path/"spec.json"], "go with --against"), (["--make", tmp_path/"spec.json"], "exists")]:
        code, report = run(capsys, "check", tmp_path/"part.json", *more)
        assert code == 2 and words in report["error"]


def test_the_tool_for_assistants_takes_the_spec_itself(tmp_path, monkeypatch):
    from cdcad.cli import execute, parser
    from cdcad.mcp import Server
    monkeypatch.chdir(tmp_path)
    plate().export("part.stl")
    server = Server(parser(), execute)
    [text] = server.call("cdcad_check", {"path": "part.stl", "spec": {"features": [HOLES], "matches": "part.stl"}})
    assert json.loads(text["text"])["ok"]
    picture, text = server.call("cdcad_check", {"path": "part.stl", "spec": {"size": [81, None, None]}, "image": True})
    assert picture["type"] == "image" and json.loads(text["text"])["failed"] == 1
