"""What is visible from where, and the six sides described as flat drawings."""
import io
import json
from pathlib import Path

import numpy as np
import pytest
import trimesh
from PIL import Image

from cdcad._common import CADError
from cdcad.cli import main
from cdcad.engine import Engine
from cdcad.features import _Lines, detect
from cdcad.raster import Raster
from cdcad.render import SIDES, VIEWS, _basis, render_png
from cdcad.sides import Views

SAMPLE = str(Path(__file__).parents[1]/"samples"/"enclosure.stl")


def turned(name, rotate, at, radius, height):
    return {f"{name}0": {"op": "cylinder", "radius": radius, "height": height},
            name: {"op": "transform", "input": f"{name}0", "rotate": rotate, "translate": at}}


def lopsided():
    """A block away from the origin with a different pattern on each side, so nothing can be
    mirrored or measured from the wrong corner without a test noticing."""
    solids = {"b": {"op": "box", "size": [60, 40, 24]}, "body": {"op": "transform", "input": "b", "translate": [130, 70, 52]},
              "s": {"op": "box", "size": [20, 10, 8]}, "step": {"op": "transform", "input": "s", "translate": [150, 55, 64]},
              **turned("thru", [0, 0, 0], [110, 60, 52], 2.5, 40), **turned("front", [90, 0, 0], [145, 50, 46], 3, 16),
              **turned("right", [0, 90, 0], [160, 78, 58], 4, 12), **turned("left", [0, 90, 0], [100, 56, 46], 1.5, 10),
              **turned("back", [90, 0, 0], [112, 90, 58], 2, 10), **turned("bottom", [0, 0, 0], [140, 80, 40], 5, 8),
              **turned("post", [0, 0, 0], [125, 82, 66], 4, 6),
              "cut": {"op": "difference", "inputs": ["body", "thru", "front", "right", "left", "back", "bottom", "step"]},
              "part": {"op": "union", "inputs": ["cut", "post"]}}
    recipe = {"version": 1, "solids": solids, "exports": [{"solid": "part", "path": "p.stl"}]}
    return Engine(recipe, Path(".")).get("solids", "part")


@pytest.fixture(scope="module")
def block():
    return lopsided()


def run(capsys, *args):
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out or out.err


@pytest.mark.parametrize("view", ["top", "left", "iso"])
def test_the_depth_buffer_agrees_with_exact_lines(view):
    mesh = trimesh.load_mesh(SAMPLE)
    forward, right, up = _basis(view)
    centre = mesh.bounds.mean(axis=0)
    raster = Raster(mesh, forward, right, up, 300, 300, centre, 3.07, culled=True)  # no pixel centre on an edge
    lines = _Lines(mesh.triangles, right, up, forward)
    pixels = np.argwhere(raster.solid)
    for y, x in pixels[np.random.default_rng(2).integers(0, len(pixels), 60)]:
        point = np.array([(x + 0.5 - 150)/3.07 + centre @ right, -(y + 0.5 - 150)/3.07 + centre @ up])
        assert abs(lines.around(point, point).hits(point).min() - raster.depth[y, x]) < 1e-6


def test_no_pixel_falls_between_two_triangles():
    from scipy.ndimage import binary_fill_holes
    random = np.random.default_rng(0)
    for _ in range(40):
        box = trimesh.creation.box(random.uniform(5, 60, 3)).subdivide()
        solid = Raster(box, *_basis("iso"), 200, 200, box.bounds.mean(axis=0), random.uniform(1.5, 2.5), culled=True).solid
        assert not (binary_fill_holes(solid) & ~solid).any()


def test_a_cut_shows_material_where_there_is_some():
    tube = trimesh.creation.annulus(r_min=5, r_max=10, height=20)
    raster = Raster(tube, *_basis("front"), 240, 240, (0, 0, 0), 10.0, cut=((0, -1, 0), 0.0), culled=True)
    assert raster.section.sum()/100 == pytest.approx(2*5*20, rel=0.02)
    picture = np.asarray(Image.open(io.BytesIO(render_png(tube, "front", 300, cut="y"))))
    assert not np.array_equal(picture, np.asarray(Image.open(io.BytesIO(render_png(tube, "front", 300)))))
    with pytest.raises(CADError, match="misses"):
        render_png(tube, cut="z=40")
    with pytest.raises(CADError, match="Cannot cut"):
        render_png(tube, cut="w")
    tube.update_faces(np.arange(len(tube.faces)) > 3)
    with pytest.raises(CADError, match="closed"):
        render_png(tube, cut="x")


def test_all_panels_of_a_cut_sheet_show_the_same_half(block, monkeypatch):
    from cdcad import raster
    planes = []
    original = raster.Raster.__init__

    def spy(self, *args, cut=None, **more):
        planes.append((tuple(cut[0]), cut[1]))
        original(self, *args, cut=cut, **more)
    monkeypatch.setattr(raster.Raster, "__init__", spy)
    for sheet, count in (("grid", 4), ("sides", 6)):
        for axis, normal in (("x=120", (1, 0, 0)), ("y=60", (0, -1, 0)), ("z=50", (0, 0, 1))):
            planes.clear()
            render_png(block, sheet, 128, cut=axis)
            assert len(planes) == count and set(planes) == {(normal, sum(normal)*float(axis[2:]))}
    planes.clear()
    render_png(block, "back", 128, cut="y=60")  # one view: its own nearer half
    assert planes[0][0] == (0, 1, 0)


def test_a_cut_through_touching_and_overlapping_parts_is_all_material():
    for shift in (10, 7):
        pair = trimesh.util.concatenate([trimesh.creation.box([10, 10, 10]), trimesh.creation.box([10, 10, 10]).apply_translation([0, shift, 0])])
        raster = Raster(pair, *_basis("front"), 200, 200, pair.bounds.mean(axis=0), 10.0, cut=((0, -1, 0), 0.0), culled=True)
        assert raster.section.sum() == 100*100


def test_every_side_shows_its_own_features_only(block):
    shown = {side.name: {(f.kind, round(f.diameter, 1)) for f, _ in side.features} for side in Views(block).sides}
    assert shown == {"top": {("hole", 5), ("boss", 8)}, "bottom": {("hole", 5), ("hole", 10)}, "front": {("hole", 6)},
                     "back": {("hole", 4)}, "right": {("hole", 8)}, "left": {("hole", 3)}}


def test_positions_count_from_the_lower_left_corner_as_seen(block):
    at = {(side.name, round(f.diameter)): item["at"] for side in Views(block).sides for f, item in side.features}
    expected = {("top", 5): [10, 10], ("bottom", 5): [10, 30], ("bottom", 10): [40, 10], ("front", 6): [45, 6],
                ("back", 4): [48, 18], ("right", 8): [28, 18], ("left", 3): [34, 6], ("top", 8): [25, 32]}
    assert at.keys() == expected.keys()
    for key, value in expected.items():
        assert at[key] == pytest.approx(value, abs=0.01), key


def test_side_positions_lead_back_to_the_model(block):
    axes = {sign + axis: s*np.eye(3)["XYZ".index(axis)] for axis in "XYZ" for sign, s in (("+", 1), ("-", -1))}
    centres = {f.name: f.middle for f in detect(block).features}
    for side in Views(block).report()["sides"]:
        right, up = axes[side["right"]], axes[side["up"]]
        for item in side["features"]:
            point = np.array(side["corner"]) + item["at"][0]*right + item["at"][1]*up
            for way in (right, up):
                assert point @ way == pytest.approx(centres[item["name"]] @ way, abs=1e-3)
            assert item["model"] == pytest.approx(centres[item["name"]], abs=1e-3)


def test_levels_have_the_right_depth_and_box(block):
    top = Views(block, ["top"]).sides[0]
    assert [level["depth"] for level in top.levels] == pytest.approx([0, 5, 9])
    assert top.levels[2]["box"] == pytest.approx([40, 0, 60, 10])
    assert top.levels[0]["faces"] == ["top"]


def test_a_blind_hole_is_not_seen_from_behind_and_hidden_features_are_named():
    shell = trimesh.boolean.difference([trimesh.creation.box([40, 40, 40]), trimesh.creation.box([30, 30, 30])])
    post = trimesh.creation.cylinder(4, 10, sections=48)
    post.apply_translation([0, 0, -10.5])
    hollow = trimesh.boolean.union([shell, post])
    views = Views(hollow)
    assert views.report()["covered"] == ["boss1"]
    assert "End not visible from any side (covered or internal): boss1" in views.text("x")


def test_tilted_features_are_named():
    tool = trimesh.creation.cylinder(3, 60, sections=48)
    tool.apply_transform(trimesh.transformations.rotation_matrix(0.5, [1, 0, 0]))
    part = trimesh.boolean.difference([trimesh.creation.box([30, 30, 10]), tool])
    assert Views(part).report()["tilted"] == ["hole1"]


def test_command_forms(tmp_path, capsys):
    code, out = run(capsys, "views", SAMPLE)
    report = json.loads(out)
    assert code == 0 and [s["side"] for s in report["sides"]] == list(SIDES) and len(out) < 3200
    code, out = run(capsys, "views", SAMPLE, "--side", "top", "--text", "--map", "40", "-o", tmp_path/"a.svg")
    assert code == 0 and "hole1: 4 mm hole, through (3) at [10, 10]" in out and "BOTTOM" not in out
    rows = [line for line in out.splitlines() if len(line) == 40 and set(line) <= set("0123456789~.ABCDEFG")]
    assert len(rows) == 12
    import xml.etree.ElementTree as ET
    root = ET.fromstring((tmp_path/"a.svg").read_text(encoding="utf-8"))
    assert root.get("width").endswith("mm") and "hole1" in "".join(root.itertext())
    assert run(capsys, "views", SAMPLE, "-o", tmp_path/"a.svg")[0] == 2
    assert run(capsys, "views", SAMPLE, "-o", tmp_path/"a.png", "--size", "500")[0] == 0
    assert max(Image.open(tmp_path/"a.png").size) == 500
    assert "sides:" in run(capsys, "views", SAMPLE, "--side", "under")[1]


def test_a_sheet_of_six_sides_and_part_colours(tmp_path, capsys):
    sheet = Image.open(io.BytesIO(render_png(trimesh.load_mesh(SAMPLE), "sides", 900)))
    assert sheet.size == (900, 600)
    from cdcad.mesh import export_bytes
    parts = [("a", trimesh.creation.box([10, 10, 10])), ("b", trimesh.creation.box([10, 10, 10]).apply_translation([20, 0, 0]))]
    path = tmp_path/"p.3mf"
    path.write_bytes(export_bytes(trimesh.util.concatenate([m for _, m in parts]), path, parts=parts))
    assert run(capsys, "render", path, "-o", tmp_path/"p.png", "--view", "front", "--labels")[0] == 0
    pixels = np.asarray(Image.open(tmp_path/"p.png")).astype(int)
    assert (pixels[..., 2] > pixels[..., 0] + 40).any() and (pixels[..., 0] > pixels[..., 2] + 40).any()


def test_an_open_mesh_can_be_drawn_and_described():
    sheet = trimesh.Trimesh(vertices=[[0, 0, 0], [10, 0, 0], [10, 5, 0], [0, 5, 0]], faces=[[0, 1, 2], [0, 2, 3]])
    assert Views(sheet).sides[0].width == 10
    for view in VIEWS:
        render_png(sheet, view, 128)
    for kind in ("svg", "png"):
        Views(sheet).drawing(kind, 300, "flat")


def test_mcp_views():
    from cdcad.cli import execute, parser
    from cdcad.mcp import Server
    server = Server(parser(), execute)
    content = server.call("cdcad_views", {"path": SAMPLE, "sides": ["top"], "map": True, "image": True})
    assert content[0]["type"] == "image" and content[1]["text"].startswith("enclosure.stl") and "Drawing" not in content[1]["text"]
    content = server.call("cdcad_views", {"path": SAMPLE, "format": "json"})
    assert json.loads(content[0]["text"])["sides"][0]["side"] == "top"
