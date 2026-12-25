"""Finding, editing and comparing features of existing meshes. Expected volumes are computed by hand."""
import io
import json
import math

import numpy as np
import pytest
import trimesh

from cdcad import brep, resolve_recipe
from cdcad._common import CADError
from cdcad.diff import Comparison
from cdcad.engine import Engine
from cdcad.features import detect, modify, stretch
from cdcad.mesh import export_bytes, load_mesh

SAMPLE = "samples/enclosure.stl"
BOX = {"b": {"op": "box", "size": [40, 30, 20]}}


def disc(radius, sides=96):
    return sides/2*radius**2*math.sin(math.tau/sides)


def stl(mesh):
    """The mesh after a trip through an STL file: float32, and no memory of how it was made."""
    return trimesh.load_mesh(io.BytesIO(export_bytes(mesh, "a.stl")), file_type="stl", process=True)


def make(solids, profiles=None):
    recipe = resolve_recipe({"version": 1, "profiles": profiles or {}, "solids": solids, "exports": []})
    with pytest.MonkeyPatch.context() as patch:  # the kernel splits circles differently, and volumes are exact here
        patch.setattr(brep, "available", lambda: False)
        return stl(Engine(recipe, ".").get("solids", "part"))


@pytest.fixture(scope="module")
def plate():
    def circle(r, x, y): return {"op": "circle", "radius": r, "center": [x, y]}
    return make({"part": {"op": "extrude", "profile": "d", "height": 5}}, {
        "o": {"op": "rectangle", "size": [80, 50], "radius": 4}, "a": circle(1.6, -30, -15), "b": circle(1.6, 30, -15),
        "s": {"op": "slot", "size": [20, 6], "center": [0, 15]}, "c": circle(5, 0, 0),
        "x": {"op": "regular_polygon", "sides": 6, "across_flats": 5.5, "center": [-20, 10]},
        "r": {"op": "rectangle", "size": [12, 8], "radius": 2, "center": [25, 10]},
        "d": {"op": "difference", "inputs": ["o", "a", "b", "c", "s", "x", "r"]}})


def drilled(**transform):
    return make({**BOX, "c": {"op": "cylinder", "radius": 3, "height": 100}, "t": {"op": "transform", "input": "c", **transform},
                 "part": {"op": "difference", "inputs": ["b", "t"]}})


@pytest.fixture(scope="module")
def standoff():
    return make({**BOX, "c": {"op": "cylinder", "radius": 4, "height": 12}, "i": {"op": "cylinder", "radius": 1.5, "height": 13},
                 "p": {"op": "difference", "inputs": ["c", "i"]}, "t": {"op": "transform", "input": "p", "translate": [-8, 0, 15]},
                 "part": {"op": "union", "inputs": ["b", "t"]}})


def edited(mesh, *edits, volume):
    result = modify(mesh, list(edits))
    export_bytes(result, "a.stl")  # raises when it would not be solid in the file
    assert result.volume == pytest.approx(volume, rel=1e-6, abs=0.02)
    return result


def test_features_are_found_and_measured(plate):
    found = {f["name"]: f for f in detect(plate).report()["features"]}
    assert sorted(found) == ["hex1", "hole1", "hole2", "hole3", "pocket1", "slot1"]
    assert found["hex1"]["across_flats"] == pytest.approx(5.5, abs=1e-3)
    assert [found[f"hole{i}"]["diameter"] for i in (1, 2, 3)] == pytest.approx([3.2, 10, 3.2], abs=1e-3)
    assert found["hole1"]["center"] == pytest.approx([-30, -15, 2.5], abs=1e-3)
    assert found["slot1"]["size"] == pytest.approx([20, 6], abs=0.01)
    assert found["pocket1"]["corner_radius"] == pytest.approx(2, abs=0.02)
    assert all(f["through"] and f["depth"] == pytest.approx(5) for f in found.values())


def test_a_plain_box_and_a_sphere_have_no_holes():
    assert detect(make({"part": {"op": "box", "size": [5, 6, 7]}})).features == []
    assert not [f for f in detect(make({"part": {"op": "sphere", "radius": 5}})).features if f.kind != "boss"]


def test_a_blind_hole_reports_its_open_side():
    hole = detect(drilled(translate=[0, 0, 55])).report()["features"][0]
    assert not hole["through"] and hole["depth"] == pytest.approx(5)
    assert hole["opens_towards"] == [0, 0, 1] and hole["opens_at"] == pytest.approx([0, 0, 10])


@pytest.mark.parametrize("diameter", [2, 5])
def test_resize_only_the_named_hole(plate, diameter):
    result = edited(plate, {"feature": "hole1", "diameter": diameter}, volume=plate.volume + 5*(disc(1.6) - disc(diameter/2)))
    changes = Comparison(plate, result).report()
    assert [(c["change"], c["before"]) for c in changes["features"]] == [("resized", "hole1")]
    reach = max(diameter, 3.2)/2
    assert np.allclose(changes["changed_bounds"], [[-30-reach, -15-reach, 0], [-30+reach, -15+reach, 5]], atol=0.01)


def test_remove_every_kind_of_hole(plate):
    names = [f.name for f in detect(plate).features]
    blank = make({"part": {"op": "extrude", "profile": "o", "height": 5}}, {"o": {"op": "rectangle", "size": [80, 50], "radius": 4}})
    assert detect(edited(plate, {"feature": names, "remove": True}, volume=blank.volume)).features == []


def test_names_refer_to_the_input_mesh(plate):
    # Removing hole1 must not make hole2 mean something else in the same call.
    result = edited(plate, {"feature": "hole1", "remove": True}, {"feature": "hole3", "diameter": 6},
                    volume=plate.volume + 5*(2*disc(1.6) - disc(3)))
    left = [(f.diameter, *f.middle[:2]) for f in detect(result).features if f.kind == "hole"]
    assert np.allclose(sorted(left), [(6, 30, -15), (10, 0, 0)], atol=1e-3)


def test_move_by_offset_and_to_a_point(plate):
    for edit in ({"move": [5, 2, 0]}, {"to": [-25, -13, 99]}):
        result = edited(plate, {"near": [-31, -15, 0], **edit}, volume=plate.volume)
        assert any(np.allclose(f.middle, [-25, -13, 2.5], atol=1e-3) for f in detect(result).features)


def both_orders(mesh, *edits, volume):
    """The order of the edits must not matter."""
    first = edited(mesh, *edits, volume=volume)
    second = edited(mesh, *edits[::-1], volume=volume)
    assert Comparison(first, second).report()["identical"]
    return sorted((f.kind, round(f.diameter, 3), *np.round(f.middle, 3).tolist(), round(f.depth, 3))
                  for f in detect(first).features if f.diameter)


def test_holes_shifted_onto_each_other():
    solids = {**BOX, "c": {"op": "cylinder", "radius": 2, "height": 30}}
    for i, x in enumerate((-10, 0)):
        solids[f"t{i}"] = {"op": "transform", "input": "c", "translate": [x, 0, 0]}
    mesh = make({**solids, "part": {"op": "difference", "inputs": ["b", "t0", "t1"]}})
    found = both_orders(mesh, {"feature": "hole1", "move": [10, 0, 0]}, {"feature": "hole2", "move": [10, 0, 0]}, volume=mesh.volume)
    assert [f[2] for f in found] == [0, 10]


def test_a_boss_and_its_hole_edited_together(standoff):
    ring = disc(4) - disc(1)
    assert both_orders(standoff, {"feature": "boss1", "move": [10, 0, 0]}, {"feature": "hole1", "diameter": 2},
                       volume=24000 + 11*ring) == [("boss", 8, 2, 0, 15.5, 11), ("hole", 2, 2, 0, 15.5, 11)]
    assert both_orders(standoff, {"feature": "boss1", "height": 15}, {"feature": "hole1", "diameter": 2},
                       volume=24000 + 15*ring) == [("boss", 8, -8, 0, 17.5, 15), ("hole", 2, -8, 0, 17.5, 15)]
    with pytest.raises(CADError, match="takes hole1 along"):
        modify(standoff, [{"feature": ["boss1", "hole1"], "move": [10, 0, 0]}])


def test_bosses_shifted_onto_each_other():
    solids = {**BOX, "c": {"op": "cylinder", "radius": 3, "height": 8}}
    for i, x in enumerate((-10, 0)):
        solids[f"t{i}"] = {"op": "transform", "input": "c", "translate": [x, 0, 12]}
    mesh = make({**solids, "part": {"op": "union", "inputs": ["b", "t0", "t1"]}})
    found = both_orders(mesh, {"feature": "boss1", "move": [10, 0, 0]}, {"feature": "boss2", "move": [10, 0, 0]}, volume=mesh.volume)
    assert [f[2] for f in found] == [0, 10]


def test_removing_a_hole_leaves_the_one_that_crosses_it():
    def crossed(radius):
        return make({**BOX, "c": {"op": "cylinder", "radius": 2, "height": 50}, "s": {"op": "cylinder", "radius": radius, "height": 50},
                     "x": {"op": "transform", "input": "s", "rotate": [0, 90, 0]}, "part": {"op": "difference", "inputs": ["b", "c", "x"]}})
    mesh = crossed(1.5)
    along = lambda axis: [f.name for f in detect(mesh).features if abs(f.axis[axis]) > 0.9]
    edited(mesh, {"feature": along(2), "remove": True}, volume=24000 - 40*disc(1.5))
    edited(mesh, {"feature": along(0), "remove": True}, volume=24000 - 20*disc(2))
    with pytest.raises(CADError, match="cross each other"):
        modify(mesh, [{"feature": along(2), "diameter": 3}, {"feature": along(0), "diameter": 2}])
    edited(mesh, {"feature": along(2) + along(0), "remove": True}, volume=24000)


def test_a_wall_interrupted_by_something_unknown_is_not_filled():
    mesh = make({**BOX, "c": {"op": "cylinder", "radius": 3, "height": 50}, "w": {"op": "box", "size": [60, 3, 4]},
                 "part": {"op": "difference", "inputs": ["b", "c", "w"]}})
    with pytest.raises(CADError, match="interrupted"):
        modify(mesh, [{"feature": "hole1", "remove": True}])
    assert modify(mesh, [{"feature": "hole1", "diameter": 8}]).is_volume


def test_a_post_inside_a_hole_stays():
    # A pocket of 20 mm across with a hollow post standing in it, a little taller than the pocket.
    mesh = make({**BOX, "p": {"op": "cylinder", "radius": 10, "height": 10}, "pt": {"op": "transform", "input": "p", "translate": [0, 0, 10]},
                 "a": {"op": "cylinder", "radius": 4, "height": 8}, "at": {"op": "transform", "input": "a", "translate": [0, 0, 8]},
                 "c": {"op": "cylinder", "radius": 1.5, "height": 5}, "ct": {"op": "transform", "input": "c", "translate": [0, 0, 10]},
                 "d": {"op": "difference", "inputs": ["b", "pt"]}, "u": {"op": "union", "inputs": ["d", "at"]},
                 "part": {"op": "difference", "inputs": ["u", "ct"]}})
    names = {round(f.diameter): f.name for f in detect(mesh).features}
    assert set(names) == {20, 8, 3}
    for size in (18, 22):
        edited(mesh, {"feature": names[20], "diameter": size}, volume=mesh.volume + 5*(disc(10) - disc(size/2)))
    for size in (2, 4):
        edited(mesh, {"feature": names[3], "diameter": size}, volume=mesh.volume + 4.5*(disc(1.5) - disc(size/2)))
    edited(mesh, {"feature": names[3], "remove": True}, volume=mesh.volume + 4.5*disc(1.5))
    both_orders(mesh, {"feature": names[20], "diameter": 18}, {"feature": names[3], "diameter": 4},
                volume=mesh.volume + 5*(disc(10) - disc(9)) + 4.5*(disc(1.5) - disc(2)))
    with pytest.raises(CADError, match="stands inside"):
        modify(mesh, [{"feature": names[20], "move": [2, 0, 0]}])


def test_push_a_face_takes_the_holes_along(plate):
    edited(plate, {"feature": "top", "offset": 3}, volume=plate.volume*8/5)
    edited(plate, {"feature": "top", "offset": -2}, volume=plate.volume*3/5)


@pytest.mark.parametrize("transform", [{"rotate": [90, 0, 0], "translate": [5, 0, 2]}, {"rotate": [0, 25, 0]}],
                         ids=["sideways", "slanted"])
def test_holes_in_any_direction(transform):
    mesh = drilled(**transform)
    length = 30 if "translate" in transform else 20/math.cos(math.radians(25))
    edited(mesh, {"feature": "hole1", "remove": True}, volume=24000)
    edited(mesh, {"feature": "hole1", "diameter": 8}, volume=24000 - length*disc(4))


def test_depth_of_a_blind_hole():
    mesh = drilled(translate=[0, 0, 55])
    for depth in (2, 8):
        edited(mesh, {"feature": "hole1", "depth": depth}, volume=24000 - depth*disc(3))


def test_filling_a_drilled_hole_fills_its_point_too():
    mesh = make({**BOX, "c": {"op": "cylinder", "radius": 3, "height": 10}, "k": {"op": "cone", "radius": 3, "radius_top": 0, "height": 1.8},
                 "ct": {"op": "transform", "input": "c", "translate": [0, 0, 10]},
                 "kt": {"op": "transform", "input": "k", "rotate": [180, 0, 0], "translate": [0, 0, 4.1]},
                 "part": {"op": "difference", "inputs": ["b", "ct", "kt"]}})
    assert mesh.volume < 24000 - 5*disc(3)
    assert not detect(mesh).features[0].report()["through"]
    edited(mesh, {"feature": "hole1", "remove": True}, volume=24000)


def test_a_wider_hole_clears_the_countersink():
    mesh = make({**BOX, "c": {"op": "cylinder", "radius": 2, "height": 30}, "k": {"op": "cone", "radius": 1, "radius_top": 4, "height": 4},
                 "t": {"op": "transform", "input": "k", "translate": [0, 0, 8]}, "part": {"op": "difference", "inputs": ["b", "c", "t"]}})
    edited(mesh, {"feature": "hole1", "diameter": 9}, volume=24000 - 20*disc(4.5))


def test_bosses_keep_their_inner_hole(standoff):
    ring = lambda r: disc(r) - disc(1.5)
    base = 24000
    for edit, volume in (({"diameter": 10}, base + 11*ring(5)), ({"diameter": 6}, base + 11*ring(3)),
                         ({"height": 15}, base + 15*ring(4)), ({"height": 5}, base + 5*ring(4)),
                         ({"move": [10, 3, 0]}, base + 11*ring(4)), ({"remove": True}, base)):
        edited(standoff, {"feature": "boss1", **edit}, volume=volume)


def test_a_radial_hole_in_a_tube_does_not_cut_the_far_wall():
    mesh = make({"o": {"op": "cylinder", "radius": 15, "height": 40}, "i": {"op": "cylinder", "radius": 12, "height": 41},
                 "t": {"op": "difference", "inputs": ["o", "i"]}, "c": {"op": "cylinder", "radius": 2, "height": 20},
                 "r": {"op": "transform", "input": "c", "rotate": [0, 90, 0], "translate": [14, 0, 5]},
                 "part": {"op": "difference", "inputs": ["t", "r"]}})
    wider = modify(mesh, [{"where": {"kind": "hole", "diameter": 4}, "diameter": 6}])
    assert Comparison(mesh, wider).bounds()[0][0] > 10
    notes = []
    filled = modify(mesh, [{"where": {"kind": "hole", "diameter": 4}, "remove": True}], notes)
    assert filled.volume == pytest.approx(40*(disc(15) - disc(12)), rel=1e-4) and "curved" in notes[0]


def test_edits_that_change_nothing_leave_the_mesh_alone(plate):
    result = modify(plate, [{"feature": "hole1", "diameter": 3.2}, {"feature": "top", "offset": 0}])
    assert np.array_equal(result.vertices, plate.vertices) and np.array_equal(result.faces, plate.faces)


@pytest.mark.parametrize("edits,message", [
    ([{"feature": "hole9", "diameter": 3}], "No feature named"),
    ([{"feature": "hole1", "depth": 3}], "through hole"),
    ([{"feature": "slot1", "diameter": 3}], "applies to round"),
    ([{"feature": "hole1", "height": 3}], "does not take height"),
    ([{"feature": "top", "diameter": 3}], "does not take diameter"),
    ([{"feature": "hole1", "diameter": 3}, {"near": [-30, -15, 0], "diameter": 4}], "edit 1 and edit 2"),
    ([{"where": {"diameter": 77}, "diameter": 3}], "No feature matches"),
    ([{"near": [0, -15, 2.5], "diameter": 3}], None),
    ([{"feature": "hole1", "near": [0, 0, 0], "diameter": 3}], "exactly one of"),
    ([{"feature": "hole1", "remove": True, "diameter": 3}], "no meaning"),
    ([{"feature": "hole1", "move": [0, 0, 4]}], "along its own axis"),
])
def test_unclear_edits_are_refused(plate, edits, message):
    if message is None:  # between hole1 and hole3, but hole2 is nearer: allowed
        modify(plate, edits)
        return
    with pytest.raises(CADError, match=message):
        modify(plate, edits)


def test_near_refuses_a_tie(plate):
    lone = modify(plate, [{"feature": ["hole2", "slot1", "hex1", "pocket1"], "remove": True}])
    with pytest.raises(CADError, match="as close to"):
        modify(lone, [{"near": [0, -15, 2.5], "diameter": 3}])


def test_stretch_keeps_holes_round(plate):
    longer = stretch(plate, "x", -12, 10)
    assert longer.volume == pytest.approx(plate.volume + 10*50*5, rel=1e-5)
    assert longer.extents == pytest.approx([90, 50, 5], abs=1e-4)
    size = lambda m: sorted(round(f.diameter, 3) for f in detect(m).features if f.diameter)
    assert size(longer) == size(plate)
    assert stretch(longer, "x", -12, -10).volume == pytest.approx(plate.volume, rel=1e-5)
    with pytest.raises(CADError, match="misses"):
        stretch(plate, "x", 400, 1)
    with pytest.raises(CADError, match="differ"):
        stretch(plate, "x", -38, -15)


def test_diff_of_equal_and_of_moved_features(plate, standoff):
    same = Comparison(plate, plate.copy()).report()
    assert same["identical"] and same["volume"]["added"] == 0 and same["features"] == []
    moved = Comparison(standoff, modify(standoff, [{"feature": "boss1", "move": [10, 0, 0], "diameter": 9}])).report()
    assert {(c["change"], c["kind"]) for c in moved["features"]} == {("moved and resized", "boss"), ("moved", "hole")}


def test_diff_is_not_fooled_by_rounding_of_flat_faces(plate):
    # Tilted, so that no flat face is exactly flat in float32 and re-triangulating it leaves skins.
    from cdcad.mesh import transform_mesh
    tilted = stl(transform_mesh(plate, {"rotate": [20, 35, 50], "translate": [100, 7, 3]}))
    hole = next(f for f in detect(tilted).features if f.kind == "hole" and f.diameter < 4)
    wider = stl(modify(tilted, [{"feature": hole.name, "diameter": 4}]))
    report = Comparison(tilted, wider).report()
    assert report["region_count"] == 1 and report["regions"][0]["change"] == "removed"
    assert report["regions"][0]["volume"] == pytest.approx(5*(disc(2) - disc(1.6)), rel=1e-3)
    assert np.abs(np.array(report["changed_bounds"]) - hole.middle).max() < 4
    assert Comparison(tilted, stl(tilted)).report()["identical"]


def test_diff_sees_a_change_just_above_the_tolerance(plate):
    result = modify(plate, [{"feature": "top", "offset": 0.03}])
    assert Comparison(plate, result).report()["region_count"] == 1
    below = Comparison(plate, result, tolerance=0.1).report()
    assert below["identical"] and below["volume_in_thinner_changes"] == pytest.approx(0.03*plate.volume/5, rel=1e-3)


def test_corners_that_round_together_are_kept_apart():
    from cdcad.mesh import separate_corners
    box = trimesh.creation.box([80, 60, 40])
    edge = box.edges_unique[0]
    # Split one edge at two points a billionth apart, as crossing cutters can.
    a, b = box.vertices[edge]
    middle, close = (a + b)/2, (a + b)/2 + (b - a)*1e-11
    faces = []
    for face in box.faces:
        if set(edge) <= set(face):
            k = next(k for k in range(3) if {face[k], face[(k+1) % 3]} == set(edge))
            start, end, top = face[k], face[(k+1) % 3], face[(k+2) % 3]
            first, second = (8, 9) if start == edge[0] else (9, 8)
            faces += [[start, first, top], [first, second, top], [second, end, top]]
        else:
            faces.append(face)
    split = trimesh.Trimesh(np.vstack([box.vertices, middle, close]), faces, process=False)
    result = separate_corners(split)
    assert len(np.unique(result.vertices.astype(np.float32), axis=0)) == 10
    assert np.abs(result.vertices - split.vertices).max() < 1e-4
    export_bytes(result, "a.stl")


def test_a_countersink_standing_proud_of_its_plate_exports():
    make({**BOX, "c": {"op": "cylinder", "radius": 2, "height": 30}, "k": {"op": "cone", "radius": 1, "radius_top": 4.5, "height": 5},
          "t": {"op": "transform", "input": "k", "translate": [0, 0, 8.5]}, "part": {"op": "difference", "inputs": ["b", "c", "t"]}})


# ---- commands

def run(capsys, *argv, code=0):
    from cdcad.cli import main
    status = main([str(a) for a in argv])
    out = capsys.readouterr()
    assert (status or 0) == code, out.err
    return json.loads(out.err if code else out.out)


def test_modify_command_reports_and_guards(tmp_path, capsys):
    out = tmp_path/"new.stl"
    refused = run(capsys, "modify", SAMPLE, "-o", out, "--edit", "boss1 diameter=16", "--within", -35, -20, -1, -25, -10, 5, code=2)
    assert "outside the allowed box" in refused["error"] and not out.exists()
    report = run(capsys, "modify", SAMPLE, "-o", out, "--edit", "hole:4 diameter=5", "--edit", "top offset=4", "--stretch", "x", -20, 12)
    assert report["is_volume"] and report["extents"] == pytest.approx([92, 50, 22], abs=1e-4)
    assert sum(abs(f.diameter - 5) < 1e-3 for f in detect(load_mesh(out)).features if f.kind == "hole") == 4
    run(capsys, "modify", SAMPLE, "-o", out, "--force", "--edit", "hole3 diameter=3", "--edit", "boss1 move=10,0,0")
    screw = next(f for f in detect(load_mesh(out)).features if f.name == "hole3")
    assert (screw.diameter, *screw.middle[:2]) == pytest.approx((3, 10, 0), abs=1e-3)
    assert "Did you mean" in run(capsys, "modify", SAMPLE, "-o", out, "--force", "--edit", "hole9 diameter=4", code=2)["hint"]
    assert "diamter" in run(capsys, "modify", SAMPLE, "-o", out, "--force", "--edit", "hole1 diamter=4", code=2)["error"]


def test_adopted_recipe_is_identical_until_a_parameter_changes(tmp_path, capsys):
    recipe = tmp_path/"part.json"
    adopted = run(capsys, "adopt", SAMPLE, "-o", recipe)
    assert adopted["params"]["hole_4"] == 4
    assert run(capsys, "diff", SAMPLE, recipe)["identical"]
    built = run(capsys, "build", recipe, "--out-dir", tmp_path, "--set", "hole_4=5", "--set", "top_offset=2")
    assert built["exports"][0]["is_volume"] and built["exports"][0]["extents"][2] == pytest.approx(20)


def test_adopt_keeps_odd_sizes_and_skips_what_cannot_be_edited(tmp_path, capsys):
    mesh = make({"t": {"op": "cylinder", "radius": 15, "height": 40}, "c": {"op": "cylinder", "radius": 2, "height": 10},
                 "r": {"op": "transform", "input": "c", "rotate": [0, 90, 0], "translate": [17, 0, 0]},
                 "h": {"op": "cylinder", "radius": 2.5527, "height": 50}, "u": {"op": "union", "inputs": ["t", "r"]},
                 "part": {"op": "difference", "inputs": ["u", "h"]}})
    (tmp_path/"a.stl").write_bytes(export_bytes(mesh, "a.stl"))
    params = run(capsys, "adopt", tmp_path/"a.stl", "-o", tmp_path/"a.json")["params"]
    assert params["hole_5_1054"] == 5.1054 and "boss_4" not in params
    recipe = resolve_recipe(json.loads((tmp_path/"a.json").read_text()))
    engine = Engine(recipe, tmp_path)
    source, part = engine.get("solids", "source"), engine.get("solids", "part")
    assert np.array_equal(source.vertices, part.vertices) and np.array_equal(source.faces, part.faces)


def test_features_and_diff_pictures(tmp_path, capsys):
    run(capsys, "features", SAMPLE, "--image", tmp_path/"f.png")
    run(capsys, "diff", SAMPLE, "examples/edit-mesh.json", "--image", tmp_path/"d.png")
    assert all((tmp_path/n).read_bytes().startswith(b"\x89PNG") for n in ("f.png", "d.png"))


def test_mcp_tools_edit_and_compare(tmp_path):
    from cdcad.cli import execute, parser
    from cdcad.mcp import Server
    server = Server(parser(), execute)
    names = json.loads(server.call("cdcad_features", {"path": SAMPLE})[0]["text"])["features"]
    assert names[0]["name"] == "boss1"
    out = str(tmp_path/"m.stl")
    done = json.loads(server.call("cdcad_modify", {"path": SAMPLE, "output": out, "edits": [{"feature": "hole1", "diameter": 5}],
                                                  "stretch": {"axis": "x", "at": -20, "by": 5}})[0]["text"])
    assert done["ok"] and done["extents"][0] == pytest.approx(85)
    picture, text = server.call("cdcad_diff", {"before": SAMPLE, "after": out})
    assert picture["type"] == "image" and not json.loads(text["text"])["identical"]


@pytest.mark.skipif(not brep.available(), reason="cadquery-ocp (cdcad[brep]) is not installed")
def test_step_files_can_be_imported_and_stay_exact(tmp_path):
    from cdcad import build_recipe
    made = resolve_recipe({"version": 1, "solids": {**BOX, "c": {"op": "cylinder", "radius": 3, "height": 100},
                                                    "part": {"op": "difference", "inputs": ["b", "c"]}},
                           "exports": [{"solid": "part", "path": "a.step"}]})
    build_recipe(made, tmp_path, tmp_path)
    for units, factor in (("mm", 1), ("in", 1/25.4)):
        recipe = resolve_recipe({"version": 1, "units": units, "solids": {
            "old": {"op": "import", "path": "a.step"}, "tool": {"op": "box", "size": [10*factor]*3},
            "t": {"op": "transform", "input": "tool", "translate": [20*factor, 0, 0]},
            "part": {"op": "difference", "inputs": ["old", "t"]}}, "exports": [{"solid": "part", "path": f"{units}.step"}]})
        export = build_recipe(recipe, tmp_path, tmp_path)["exports"][0]
        assert export["volume"] == pytest.approx(24000 - 180*math.pi - 500, rel=1e-3)
        assert "CYLINDRICAL_SURFACE" in (tmp_path/f"{units}.step").read_text()
    assert detect(load_mesh(tmp_path/"a.step")).features[0].diameter == pytest.approx(6, abs=1e-2)


def test_a_file_that_is_not_step_is_refused(tmp_path):
    (tmp_path/"bad.step").write_text("nonsense")
    with pytest.raises(CADError):
        load_mesh(tmp_path/"bad.step")
