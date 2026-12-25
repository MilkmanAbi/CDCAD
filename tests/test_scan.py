"""3D scans: reading them, taking the part off its table, closing it and measuring it."""
import json
import struct

import numpy as np
import pytest
import trimesh

from cdcad import scan as scans
from cdcad._common import CADError
from cdcad.cli import main
from cdcad.surfaces import _change, _unit, Fitted, find_shapes


def block():
    """60 x 40 x 20 with a 16 mm hole along z at (12, 5)."""
    body = trimesh.creation.box((60, 40, 20)).apply_translation((0, 0, 10))
    hole = trimesh.creation.cylinder(8, 60, sections=128).apply_translation((12, 5, 10))
    return trimesh.boolean.difference([body, hole], engine="manifold")


def sampled(count=40_000, noise=0.05, table=False):
    rng = np.random.default_rng(3)
    points, faces = trimesh.sample.sample_surface(block(), count, seed=3)
    points = np.asarray(points)
    if table:  # what a scanner sees: no underside, but the table around the part
        points = points[block().face_normals[faces][:, 2] > -0.9]
        floor = np.column_stack([rng.uniform(-70, 70, (count, 2)), np.zeros(count)])
        under = (np.abs(floor[:, 0]) < 30) & (np.abs(floor[:, 1]) < 20)
        points = np.vstack([points, floor[~under]])
    return points + rng.normal(0, noise, points.shape)


def tilted(points):
    turn = trimesh.transformations.euler_matrix(1.4, 0.9, 0.2)[:3, :3]
    return points @ turn.T + [30, 500, -70]


def run(capsys, *argv):
    code = main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, json.loads(out or err)


def test_a_part_on_a_table_comes_out_upright_closed_and_measured(tmp_path, capsys):
    np.savetxt(tmp_path/"desk.xyz", tilted(sampled(table=True))/1000, fmt="%.7f")
    code, report = run(capsys, "scan", tmp_path/"desk.xyz", "--from", "m", "-o", tmp_path/"part.stl", "--points", tmp_path/"clean.ply", "--image", tmp_path/"p.png")
    assert code == 0 and report["floor"] is True and report["read_as"] == "points"
    solid = trimesh.load(tmp_path/"part.stl")
    assert solid.is_watertight and solid.bounds[0][2] == pytest.approx(0, abs=1e-4)
    assert solid.volume == pytest.approx(block().volume, rel=0.02)
    assert sorted(solid.extents) == pytest.approx([20, 40, 60], abs=0.6)
    assert report["solid"]["points_to_surface"]["median"] < 0.12 and report["solid"]["not_scanned_percent"] < 2
    hole = next(s for s in report["shapes"] if s["kind"] == "cylinder")
    assert hole["diameter"] == pytest.approx(16, abs=0.06) and hole["seen_as"] == "hole" and hole["axis"] == "z"
    assert any(d["distance"] == pytest.approx(40, abs=0.05) for d in report["distances"])
    placed = np.array(report["placed"])
    clean, _ = scans.read(tmp_path/"clean.ply")
    raw = trimesh.transform_points(tilted(sampled(table=True)), placed)
    from scipy.spatial import cKDTree
    assert cKDTree(raw).query(clean.points)[0].max() < 0.01 and (tmp_path/"p.png").stat().st_size > 5000


def test_keep_position_leaves_the_part_where_it_was(tmp_path, capsys):
    points = tilted(sampled(table=True))
    np.savetxt(tmp_path/"desk.xyz", points, fmt="%.5f")
    code, report = run(capsys, "scan", tmp_path/"desk.xyz", "--from", "mm", "--keep-position", "-o", tmp_path/"part.stl", "--no-shapes")
    assert code == 0 and report["placed"] == np.eye(4).tolist() and "shapes" not in report
    solid = trimesh.load(tmp_path/"part.stl")
    middle = tilted(np.array([[0, 0, 10.0]]))[0]
    assert np.linalg.norm(solid.bounding_box_oriented.centroid - middle) < 0.4


def test_a_crowded_table_is_removed_when_asked(tmp_path, capsys):
    """Points below the table hide it from the automatic search."""
    legs = np.random.default_rng(5).uniform([-60, -60, -80], [60, 60, -5], (9000, 3))
    np.savetxt(tmp_path/"desk.xyz", np.vstack([sampled(table=True), legs]), fmt="%.5f")
    code, report = run(capsys, "scan", tmp_path/"desk.xyz", "--floor", "yes", "--no-shapes", "-o", tmp_path/"part.stl")
    assert code == 0 and report["floor"] is True and report["solid"]["volume"] == pytest.approx(block().volume, rel=0.02)


def test_a_glb_from_a_phone_needs_no_options(tmp_path, capsys):
    """glTF is in metres with y up, always."""
    body = block().copy()
    body.apply_transform(trimesh.transformations.rotation_matrix(-np.pi/2, [1, 0, 0]))
    body.apply_scale(0.001)
    body.export(tmp_path/"phone.glb")
    code, report = run(capsys, "scan", tmp_path/"phone.glb", "-o", tmp_path/"part.stl", "--no-shapes")
    assert code == 0 and report["read_as"] == "mesh" and report["extents"] == pytest.approx([60, 40, 20], abs=0.1)
    assert report["solid"]["volume"] == pytest.approx(block().volume, rel=0.02)
    code, report = run(capsys, "scan", tmp_path/"phone.glb", "--up=-x", "--no-shapes")
    assert code == 0 and report["extents"][2] == pytest.approx(60, abs=0.1)


def test_lengths_follow_the_unit_of_the_report(tmp_path, capsys):
    np.savetxt(tmp_path/"s.xyz", sampled(), fmt="%.5f")
    _, metric = run(capsys, "scan", tmp_path/"s.xyz", "--from", "mm")
    _, inches = run(capsys, "scan", tmp_path/"s.xyz", "--from", "mm", "--units", "in")
    for key in ("point_spacing", "noise"):
        assert inches[key]*25.4 == pytest.approx(metric[key], abs=2e-3)
    assert inches["distances"][0]["distance"]*25.4 == pytest.approx(metric["distances"][0]["distance"], abs=2e-3)


def test_things_are_listed_and_can_be_picked_or_cropped(tmp_path, capsys):
    ball = trimesh.sample.sample_surface(trimesh.creation.icosphere(4, 9), 8000, seed=1)[0] + [0, 80, 9]
    np.savetxt(tmp_path/"two.xyz", np.vstack([sampled(), ball]), fmt="%.5f")
    code, report = run(capsys, "scan", tmp_path/"two.xyz", "--no-shapes")
    assert code == 0 and [t["pick"] for t in report["things"]] == [1, 2] and "path" not in report
    code, report = run(capsys, "scan", tmp_path/"two.xyz", "--pick", 2)
    assert code == 0 and report["shapes"][0]["kind"] == "sphere" and report["shapes"][0]["diameter"] == pytest.approx(18, abs=0.02)
    code, report = run(capsys, "scan", tmp_path/"two.xyz", "--crop", -20, 60, -5, 20, 100, 30, "--no-shapes")
    assert code == 0 and report["extents"] == pytest.approx([18, 18, 18], abs=0.1)
    code, report = run(capsys, "scan", tmp_path/"two.xyz", "--pick", 3)
    assert code == 2 and "no thing 3" in report["error"]
    code, report = run(capsys, "scan", tmp_path/"two.xyz", "--crop", 500, 500, 500, 600, 600, 600)
    assert code == 2 and "crop box" in report["error"] and "spans" in report["hint"]


def test_unclear_units_and_wrong_requests_are_refused(tmp_path, capsys):
    np.savetxt(tmp_path/"small.xyz", sampled()/1000, fmt="%.7f")
    code, report = run(capsys, "scan", tmp_path/"small.xyz")
    assert code == 2 and "--from m" in report["hint"]
    for more, words in [(["--floor", "yes"], "No floor"), (["--image", tmp_path/"p.png"], "goes with -o"), (["-o", tmp_path/"a.xyz"], "Cannot write"),
                        (["--pick", 0], "counts from 1")]:
        code, report = run(capsys, "scan", tmp_path/"small.xyz", "--from", "m", *more)
        assert code == 2 and words in report["error"]
    (tmp_path/"few.xyz").write_text("1 2 3\n4 5 6\n")
    with pytest.raises(CADError, match="only 2 usable points"):
        scans.read(tmp_path/"few.xyz")
    with pytest.raises(CADError, match="not a scan"):
        scans.read(tmp_path/"scan.docx")


def test_an_existing_file_is_kept(tmp_path, capsys):
    np.savetxt(tmp_path/"s.xyz", sampled(), fmt="%.5f")
    (tmp_path/"part.stl").write_text("mine")
    code, _ = run(capsys, "scan", tmp_path/"s.xyz", "-o", tmp_path/"part.stl")
    assert code == 2 and (tmp_path/"part.stl").read_text() == "mine"


def test_a_scanned_sheet_seen_from_one_side_is_reported_as_open(tmp_path, capsys):
    """Half a ball: the solid is closed, and the report says how much of it is a guess."""
    ball = np.asarray(trimesh.sample.sample_surface(trimesh.creation.icosphere(5, 30), 60_000, seed=1)[0])
    np.savetxt(tmp_path/"half.xyz", ball[ball[:, 2] > 0], fmt="%.5f")
    code, report = run(capsys, "scan", tmp_path/"half.xyz", "--floor", "no", "-o", tmp_path/"half.stl")
    if code == 0:
        assert report["solid"]["not_scanned_percent"] > 15 and any("never scanned" in n for n in report["notes"])
    else:
        assert "No solid" in report["error"]


def _pcd_bytes(points, data):
    head = ("# .PCD v0.7\nVERSION 0.7\nFIELDS x y z rgb\nSIZE 4 4 4 4\nTYPE F F F U\nCOUNT 1 1 1 1\n"
            f"WIDTH {len(points)}\nHEIGHT 1\nVIEWPOINT 0 0 0 1 0 0 0\nPOINTS {len(points)}\nDATA {data}\n").encode()
    table = points.astype("<f4")
    if data == "ascii":
        return head + "".join("%.6f %.6f %.6f 7\n" % tuple(p) for p in points).encode()
    if data == "binary":
        rows = np.zeros(len(points), dtype=[("p", "<f4", 3), ("c", "<u4")])
        rows["p"] = table
        return head + rows.tobytes()
    body = table.T.tobytes() + bytes(4*len(points))
    # Literal runs only: valid LZF, just not smaller.
    packed = b"".join(bytes([len(body[i:i + 32]) - 1]) + body[i:i + 32] for i in range(0, len(body), 32))
    return head + struct.pack("<II", len(packed), len(body)) + packed


@pytest.mark.parametrize("name", ["a.pcd", "b.pcd", "c.pcd", "p.ply", "p.csv", "p.pts", "p.las"])
def test_every_format_gives_the_same_points(tmp_path, name):
    points, path = sampled(3000), tmp_path/name
    if name.endswith("pcd"):
        path.write_bytes(_pcd_bytes(points, {"a": "ascii", "b": "binary", "c": "binary_compressed"}[name[0]]))
    elif name == "p.ply":
        trimesh.PointCloud(points).export(path)
    elif name == "p.csv":
        path.write_text("x,y,z,r,g,b\n" + "\n".join("%.6f,%.6f,%.6f,10,20,30" % tuple(p) for p in points))
    elif name == "p.pts":
        path.write_text(f"{len(points)}\n" + "\n".join("%.6f %.6f %.6f 99" % tuple(p) for p in points))
    else:
        laspy = pytest.importorskip("laspy")
        file = laspy.LasData(laspy.LasHeader(point_format=0, version="1.2"))
        file.header.scales = [1e-5]*3
        file.x, file.y, file.z = points.T
        file.write(str(path))
    cloud, kind = scans.read(path)
    assert kind == "points" and cloud.normals is None
    np.testing.assert_allclose(cloud.points, points, atol=2e-5)


def test_repeats_in_compressed_pcd_are_unpacked():
    assert scans._lzf(bytes([2]) + b"abc" + bytes([(4 << 5), 2]), 9) == b"abcabcabc"
    assert scans._lzf(bytes([0]) + b"a" + bytes([(5 << 5), 0]), 8) == b"a"*8
    with pytest.raises(CADError, match="damaged"):
        scans._lzf(bytes([0]) + b"a", 5)


@pytest.mark.parametrize("kind", ["plane", "sphere", "cylinder", "cone"])
def test_the_fit_uses_the_right_derivatives(kind):
    rng = np.random.default_rng(1)
    points, axis = rng.normal(size=(40, 3))*5, _unit(np.array([0.3, 0.5, 0.8]))
    surface = Fitted(kind, [1, 2, 3], None if kind == "sphere" else axis, None if kind == "plane" else 3.0, 0.4 if kind == "cone" else 0.0)
    rows, build = _change(surface, points, 7.0)
    for column, step in zip(rows.T, np.eye(rows.shape[1])*1e-6):
        np.testing.assert_allclose(column, (build(step).distance(points) - build(-step).distance(points))/2e-6, atol=1e-6)


def test_noise_alone_has_no_shapes():
    rng = np.random.default_rng(0)
    points = rng.uniform(0, 50, (6000, 3))
    normals = rng.normal(size=(6000, 3))
    assert find_shapes(points, normals/np.linalg.norm(normals, axis=1)[:, None], 0.05, 1.5) == []


def test_the_tool_for_assistants_returns_a_picture(tmp_path):
    from cdcad.cli import execute, parser
    from cdcad.mcp import Server
    np.savetxt(tmp_path/"s.xyz", sampled(20_000), fmt="%.5f")
    picture, text = Server(parser(), execute).call("cdcad_scan", {"path": str(tmp_path/"s.xyz"), "output": str(tmp_path/"s.stl"), "crop": [-50, -50, -5, 50, 50, 50]})
    assert picture["type"] == "image" and json.loads(text["text"])["solid"]["volume"] == pytest.approx(block().volume, rel=0.02)
