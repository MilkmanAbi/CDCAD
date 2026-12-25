"""Files with several parts, and what slicers and CAD programs put beside the model."""
import io
import json
import zipfile

import numpy as np
import pytest
import trimesh

from cdcad import brep
from cdcad._common import CADError
from cdcad.cli import main
from cdcad.mesh import Model, NS_3MF, export_bytes, load_mesh, load_model, read_3mf_model
from cdcad.step import _string, export_step

kernel = pytest.mark.skipif(not brep.available(), reason="needs the B-rep kernel")


def box(size, at=(0, 0, 0)):
    mesh = trimesh.creation.box(size)
    mesh.apply_translation(at)
    return mesh


def two_parts():
    return [("base", box([20, 10, 4])), ("lid & cover", box([20, 10, 2], (0, 0, 3)))]


def cube_xml(number, attributes=""):
    mesh = trimesh.creation.box([10, 10, 10])
    vertices = "".join(f'<vertex x="{x}" y="{y}" z="{z}"/>' for x, y, z in mesh.vertices)
    triangles = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in mesh.faces)
    return (f'<object id="{number}" {attributes}><mesh><vertices>{vertices}</vertices>'
            f"<triangles>{triangles}</triangles></mesh></object>")


def three_mf(resources, items, settings=None):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("3D/3dmodel.model", f'<model unit="millimeter" xmlns="{NS_3MF}"><resources>{resources}</resources>'
                                       f"<build>{items}</build></model>")
        if settings:
            z.writestr("Metadata/model_settings.config", settings)
    out.seek(0)
    return out


def run(capsys, *args):
    code = main([str(a) for a in args])
    return code, json.loads(capsys.readouterr().out)


def test_3mf_keeps_part_names_and_touching_parts_apart(tmp_path):
    parts = two_parts()
    whole = trimesh.util.concatenate([m for _, m in parts])
    path = tmp_path/"two.3mf"
    path.write_bytes(export_bytes(whole, path, parts=parts))
    model = load_model(path)
    assert model.names == ["base", "lid & cover"]
    assert [m.volume for _, m in model.parts] == pytest.approx([800, 400])
    assert load_mesh(path, "base").volume == pytest.approx(800)
    with pytest.raises(CADError, match="No part named"):
        load_mesh(path, "bas")


def test_repeated_and_missing_names_become_unique():
    model = Model([("a", None), ("a", None), (None, None), (" b  c ", None)])
    assert model.names == ["a", "a_2", "part3", "b c"]


def test_support_and_unprintable_objects_are_left_out_and_reported():
    model = read_3mf_model(three_mf(cube_xml(1) + cube_xml(2, 'type="support"') + cube_xml(3),
                                    '<item objectid="1"/><item objectid="2"/><item objectid="3" printable="0"/>'))
    assert model.mesh.volume == pytest.approx(1000)
    assert len(model.notes) == 2 and "support" in model.notes[0] and "not printable" in model.notes[1]


def test_slicer_modifiers_are_not_material():
    settings = ('<config><object id="9"><metadata key="name" value="whole"/><part id="1" subtype="normal_part">'
                '<metadata key="name" value="body"/></part><part id="2" subtype="negative_part">'
                '<metadata key="name" value="slot"/></part></object></config>')
    group = '<object id="9"><components><component objectid="1"/><component objectid="2"/></components></object>'
    model = read_3mf_model(three_mf(cube_xml(1) + cube_xml(2) + group, '<item objectid="9"/>', settings))
    assert model.names == ["body"] and model.mesh.volume == pytest.approx(1000)
    assert "negative part slot" in model.notes[0]


def test_editing_one_part_keeps_the_others(tmp_path, capsys):
    path, out = tmp_path/"two.3mf", tmp_path/"new.3mf"
    parts = two_parts()
    path.write_bytes(export_bytes(trimesh.util.concatenate([m for _, m in parts]), path, parts=parts))
    code, report = run(capsys, "inspect", path)
    assert code == 0 and [p["name"] for p in report["parts"]] == ["base", "lid & cover"]
    code, report = run(capsys, "modify", path, "--part", "base", "--stretch", "x", "0", "5", "-o", out)
    assert code == 0, report
    model = load_model(out)
    assert model.names == ["base", "lid & cover"]
    assert model.part("base").extents == pytest.approx([25, 10, 4])
    assert model.part("lid & cover").extents == pytest.approx([20, 10, 2])


def test_step_text_escapes_quotes_backslashes_and_other_alphabets():
    assert _string("it's a\\b") == "'it''s a\\\\b'"
    assert _string("\u00e9") == "'\\X2\\00E9\\X0\\'"
    export_step(trimesh.creation.box([1, 1, 1]), "\u90e8\u54c1").decode("ascii")


def test_step_neighbours_share_their_side_points():
    """A straight side that one face splits and its neighbour does not would leave the shell open."""
    from cdcad.step import planar_faces
    outline = trimesh.creation.box([10, 10, 10]).subdivide()
    sides = {}
    for _, loops in planar_faces(outline):
        for loop in loops:
            for a, b in zip(loop, loop[1:] + loop[:1]):
                sides[(a, b)] = sides.get((a, b), 0) + 1
    assert all(count == 1 and (b, a) in sides for (a, b), count in sides.items())


@kernel
def test_step_parts_round_trip(tmp_path):
    parts = [("base", box([20, 10, 4])), ("d\u00e9cor", box([20, 10, 2], (0, 0, 3)))]
    path = tmp_path/"two.step"
    path.write_bytes(export_bytes(trimesh.util.concatenate([m for _, m in parts]), path, parts=parts))
    model = load_model(path)
    assert model.names == [name for name, _ in parts]
    assert all(m.is_volume for _, m in model.parts)
    assert model.mesh.volume == pytest.approx(1200)


@kernel
def test_step_of_several_bodies_and_of_a_hollow_reads_back_solid(tmp_path):
    inner = trimesh.creation.box([4, 4, 4])
    inner.invert()
    hollow = trimesh.util.concatenate([box([10, 10, 10]), inner])
    path = tmp_path/"a.step"
    for mesh in (hollow, trimesh.util.concatenate([box([5, 5, 5]), box([5, 5, 5], (20, 0, 0))])):
        path.write_bytes(export_bytes(mesh, path))
        back = load_mesh(path)
        assert back.is_volume and back.volume == pytest.approx(mesh.volume)


@kernel
def test_touching_step_solids_build(tmp_path):
    path = tmp_path/"touch.step"
    parts = [("a", box([10, 10, 10])), ("b", box([10, 10, 10], (10, 0, 0)))]
    path.write_bytes(export_bytes(trimesh.util.concatenate([m for _, m in parts]), path, parts=parts))
    mesh = load_mesh(path)
    assert mesh.is_volume and np.isclose(mesh.volume, 2000) and mesh.body_count == 2


def test_an_open_neighbour_does_not_stop_an_edit_but_the_edited_part_must_be_solid(tmp_path, capsys):
    open_box = box([10, 10, 10], (40, 0, 0))
    open_box.update_faces(np.arange(len(open_box.faces)) > 0)
    parts = [("good", box([20, 10, 4])), ("torn", open_box)]
    path, out = tmp_path/"two.3mf", tmp_path/"new.3mf"
    path.write_bytes(export_bytes(trimesh.util.concatenate([m for _, m in parts]), path, allow_open=True, parts=parts))
    code, report = run(capsys, "modify", path, "--part", "good", "--stretch", "x", "0", "5", "-o", out)
    assert code == 0 and "torn" in report["notes"][0]
    assert load_mesh(out, "good").is_volume and not load_mesh(out, "torn").is_volume
    with pytest.raises(CADError, match="not a watertight"):
        export_bytes(None, out, parts=parts, carried=["good"])


def test_every_report_says_what_was_left_out(tmp_path, capsys):
    path = tmp_path/"s.3mf"
    path.write_bytes(three_mf(cube_xml(1) + cube_xml(2, 'type="support"'), '<item objectid="1"/><item objectid="2"/>').getvalue())
    recipe = tmp_path/"r.json"
    recipe.write_text(json.dumps({"version": 1, "solids": {"a": {"op": "import", "path": "s.3mf", "units": "mm"}},
                                  "exports": [{"solid": "a", "path": "a.stl"}]}))
    for command in (["inspect", path], ["features", path], ["features", recipe], ["diff", path, path],
                    ["render", path, "-o", tmp_path/"a.png", "--size", "64"], ["adopt", path, "-o", tmp_path/"b.json"],
                    ["modify", path, "--stretch", "x", "0", "1", "-o", tmp_path/"c.3mf"], ["views", path],
                    ["split", path, "--out-dir", tmp_path/"s"], ["edit", path, "--translate", 1, 0, 0, "-o", tmp_path/"e.stl"],
                    ["boolean", "union", path, path, "-o", tmp_path/"u.stl"], ["section", path, "--z", 0, "-o", tmp_path/"z.svg"],
                    ["build", recipe, "--out-dir", tmp_path/"o"]):
        code, report = run(capsys, *command)
        assert code == 0 and "support object" in report["notes"][0], command


def test_reports_say_that_names_belong_to_the_whole_file(tmp_path, capsys):
    path = tmp_path/"two.3mf"
    parts = two_parts()
    path.write_bytes(export_bytes(trimesh.util.concatenate([m for _, m in parts]), path, parts=parts))
    for command in ("features", "views"):
        assert "whole file (2 parts)" in run(capsys, command, path)[1]["notes"][0]
        assert "notes" not in run(capsys, command, path, "--part", "base")[1]
    main(["views", str(path), "--text"])
    assert "whole file (2 parts)" in capsys.readouterr().out


def test_mcp_tools_take_a_part(tmp_path):
    from cdcad.mcp import TOOLS
    tools = {t["name"]: t["inputSchema"]["properties"] for t in TOOLS}
    assert all("part" in tools[f"cdcad_{n}"] for n in ("render", "inspect", "features", "modify", "diff"))
