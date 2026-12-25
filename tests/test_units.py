"""Units: sizes with their own unit, reports in another unit, and correcting files."""
import json
from pathlib import Path

import numpy as np
import pytest
import trimesh

from cdcad import CADError
from cdcad._common import UNITS
from cdcad.cli import execute, main, parser
from cdcad.engine import Engine
from cdcad.mesh import load_mesh, load_model
from cdcad.recipe import resolve_recipe
from cdcad.units import canonical, convert, expand, is_size, parse

SAMPLE = str(Path(__file__).parents[1]/"samples"/"enclosure.stl")


def run(capsys, *args):
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, json.loads(out.out or out.err)


def test_the_units_are_right():
    assert {u: UNITS[u] for u in ("um", "mm", "cm", "dm", "m", "km")} == {"um": .001, "mm": 1, "cm": 10, "dm": 100, "m": 1000, "km": 1e6}
    assert UNITS["ft"] == pytest.approx(12*25.4) and UNITS["yd"] == pytest.approx(36*25.4) and UNITS["mil"] == pytest.approx(.0254)
    assert 72*UNITS["pt"] == pytest.approx(25.4) and 6*UNITS["pc"] == pytest.approx(25.4)


@pytest.mark.parametrize("text, mm", [("2in", 50.8), ("3/8in", 9.525), ("1 3/8 in", 34.925), ("-3/8 inch", -9.525), (".5cm", 5),
                                      ("1e3um", 1), ("5", 5), ("-2.5", -2.5), ("1ft", 304.8), ('2"', 50.8), ("10 thou", .254), ("+2mm", 2)])
def test_sizes(text, mm):
    assert parse(text) == pytest.approx(mm)


@pytest.mark.parametrize("text", ["", "in", "2 parsec", "2in3", "nan", "inf", "1/0in", "2mm 3mm", "x2in", "--2in"])
def test_not_sizes(text):
    with pytest.raises(CADError):
        parse(text)


def test_names():
    assert [canonical(n) for n in ("Inches", "MM", "\u00b5m", "feet", "in")] == ["in", "mm", "um", "ft", "in"]
    with pytest.raises(CADError, match="Unknown unit"):
        canonical("furlong")
    assert not is_size("5") and not is_size(5) and is_size("5 mm")


@pytest.mark.parametrize("text, value", [("2in + 3mm", 53.8), ("w/2in", 2), ("w*3/8in", 967.74), ("12/(2mm)", 6), ("(1in)*2", 50.8),
                                         ("w1 + 1mm", 8), ("60mm/2in", 60/50.8), ("2*w", 203.2), ("1e1mm", 10)])
def test_expressions(text, value):
    from cdcad.expr import evaluate
    assert evaluate(expand(text), {"w": 101.6, "w1": 7}) == pytest.approx(value)


def recipe(units, **params):
    return {"version": 1, "units": units, "params": params, "solids": {"part": {"op": "box", "size": ["=w", "=10mm", "=1/4in + 1mm"]}},
            "exports": [{"solid": "part", "path": "p.stl"}]}


@pytest.mark.parametrize("unit", [u for u in UNITS if u != "km"])
def test_a_recipe_means_the_same_in_every_unit(unit, tmp_path, capsys):
    """The same part, with a hole and typed only with units, comes out the same whatever the recipe's unit."""
    raw = recipe(unit, w="2in")
    raw["solids"].update(tool={"op": "cylinder", "radius": "=3mm", "height": "=20mm"}, cut={"op": "difference", "inputs": ["part", "tool"]})
    raw["exports"][0]["solid"] = "cut"
    (tmp_path/"r.json").write_text(json.dumps(raw))
    code, report = run(capsys, "build", tmp_path/"r.json", "--out-dir", tmp_path)
    assert code == 0, report
    mesh = load_mesh(tmp_path/"p.stl")
    assert mesh.is_volume and mesh.extents == pytest.approx([50.8, 10, 7.35], rel=1e-5)
    assert mesh.volume == pytest.approx(50.8*10*7.35 - np.pi*9*7.35, rel=2e-3)


def test_kilometres_are_for_large_things(tmp_path, capsys):
    raw = recipe("km", w=2)
    raw["solids"]["part"]["size"] = ["=w", "=500m", "=1000ft"]
    (tmp_path/"r.json").write_text(json.dumps(raw))
    assert run(capsys, "build", tmp_path/"r.json", "--out-dir", tmp_path)[1]["exports"][0]["extents"] == pytest.approx([2e6, 5e5, 304800])
    raw["solids"]["part"] = {"op": "cylinder", "radius": "=3mm", "height": "=20mm"}
    (tmp_path/"r.json").write_text(json.dumps(raw))
    code, report = run(capsys, "build", tmp_path/"r.json", "--out-dir", tmp_path, "--force")
    assert code == 0 or "use units mm or m" in report["hint"]


def test_long_unit_names_and_overrides():
    raw = recipe("inches", w=2)
    resolved = resolve_recipe(raw, {"w": "5cm"})
    assert resolved["units"] == "in" and raw["units"] == "inches" and resolved["params"]["w"] == pytest.approx(50/25.4)
    with pytest.raises(CADError):
        resolve_recipe(recipe("furlong", w=2))


def test_a_printer_bed_is_in_mm_in_any_recipe():
    raw = {**recipe("in", w=2), "checks": [{"solid": "part", "fits": ["=10in", 200, 200], "size_x": {"approx": "=5cm"}}]}
    check = resolve_recipe(raw)["checks"][0]
    assert check["fits"][0] == pytest.approx(254) and check["size_x"]["approx"] == pytest.approx(50/25.4)


# ---- commands


@pytest.mark.parametrize("command", [["inspect"], ["features"], ["views"]])
@pytest.mark.parametrize("unit", ["in", "um", "m"])
def test_reports_are_converted_completely(command, unit, capsys):
    """Every number that changes when the model is scaled must change with the unit, and no other."""
    mm = run(capsys, *command, SAMPLE)[1]
    other = run(capsys, *command, SAMPLE, "--units", unit)[1]
    lengths = {"extents": 1, "bounds": 1, "area": 2, "volume": 3}
    assert other["units"] == unit
    seen = []

    def compare(a, b, path):
        assert type(a) is type(b) or {type(a), type(b)} <= {int, float}, path
        if isinstance(a, dict):
            assert a.keys() == b.keys()
            for k in a:
                compare(a[k], b[k], [*path, k])
        elif isinstance(a, list):
            assert len(a) == len(b)
            for x, y in zip(a, b):
                compare(x, y, path)
        elif isinstance(a, float):
            unitless = {"percent", "normal", "axis", "opens_towards"} & set(path)
            power = 0 if unitless else lengths.get(path[-1], 1)
            assert b == pytest.approx(a/UNITS[unit]**power, rel=1e-3, abs=2e-4/UNITS[unit]**max(power, 1)), path
            seen.append(path[-1])
    compare({k: v for k, v in mm.items() if k != "units"}, {k: v for k, v in other.items() if k != "units"}, [])
    assert seen


def test_modify_in_inches_equals_modify_in_mm(tmp_path, capsys):
    a, b, c = (tmp_path/f"{n}.stl" for n in "abc")
    assert run(capsys, "modify", SAMPLE, "-o", a, "--edit", "hole1 diameter=5.08 move=2.54,0,0", "--stretch", "x", "0", "25.4")[0] == 0
    assert run(capsys, "modify", SAMPLE, "-o", b, "--units", "in", "--edit", "hole1 diameter=0.2 move=0.1,0,0", "--stretch", "x", "0", "1")[0] == 0
    edit = json.dumps({"feature": "hole1", "diameter": "1/5 in", "move": [0.1, 0, 0]})
    code, report = run(capsys, "modify", SAMPLE, "-o", c, "--units", "in", "--edit", edit, "--stretch", "x", "0mm", "2.54cm")
    assert code == 0 and report["changes"]["volume"]["before"] == pytest.approx(load_mesh(SAMPLE).volume/25.4**3)
    for other in (b, c):
        assert run(capsys, "diff", a, other)[1]["identical"]
    assert run(capsys, "modify", SAMPLE, "-o", a, "--force", "--edit", "hole1 diameter=1 3/8 in depth=2")[0] == 2  # a through hole has no depth
    assert run(capsys, "modify", SAMPLE, "-o", a, "--force", "--units", "in", "--edit", "top offset=0.1", "--within", -2, -1, 0, 2, 1, "21mm")[0] == 0
    assert "outside the allowed box" in run(capsys, "modify", SAMPLE, "-o", a, "--force", "--units", "in", "--edit", "top offset=0.1",
                                            "--within", -2, -1, 0, 2, 1, "19mm")[1]["error"]


def test_make_edit_section_bed_and_cut_take_sizes(tmp_path, capsys):
    out = tmp_path/"a.stl"
    assert run(capsys, "make", "box", "--size", "2in", "3/8in", "1", "--units", "cm", "-o", out)[1]["exports"][0]["extents"] == pytest.approx([50.8, 9.525, 10])
    moved = run(capsys, "edit", out, "--translate", "-1in", 0, 1, "--units", "cm", "-o", tmp_path/"b.stl")[1]
    assert moved["bounds"][0] == pytest.approx([-5.08, -.47625, .5]) and load_mesh(tmp_path/"b.stl").bounds[0] == pytest.approx([-50.8, -4.7625, 5], abs=1e-4)
    assert run(capsys, "section", out, "--z", "0.1", "--units", "in", "-o", tmp_path/"s.svg")[1]["area"] == pytest.approx(.75)
    fit = run(capsys, "inspect", out, "--bed", 3, 3, "100mm", "--units", "in")[1]["bed_fit"]
    assert fit["fits"] and fit["clearance"][0] == pytest.approx(1) and fit["bed"][2] == pytest.approx(100/25.4, abs=1e-5)
    assert run(capsys, "render", SAMPLE, "--cut", "z=1/4in", "-o", tmp_path/"r.png", "--size", 100)[0] == 0
    assert run(capsys, "render", SAMPLE, "--cut", "z=2", "--units", "in", "-o", tmp_path/"q.png")[0] == 2


def test_adopt_in_inches_builds_the_same_part(tmp_path, capsys):
    code, report = run(capsys, "adopt", SAMPLE, "--units", "in", "-o", tmp_path/"r.json")
    assert code == 0 and report["params"]["hole_0_15748"] == pytest.approx(4/25.4, abs=1e-6)
    assert run(capsys, "build", tmp_path/"r.json", "--out-dir", tmp_path)[0] == 0
    assert run(capsys, "diff", SAMPLE, tmp_path/"enclosure-edited.stl")[1]["identical"]


def test_units_command_converts_and_checks(capsys):
    assert set(run(capsys, "units")[1]["units"]) == set(UNITS)
    assert run(capsys, "units", "3/8in", "millimetres")[1]["mm"] == 9.525
    assert run(capsys, "units", "-2in")[1]["cm"] == -5.08
    report = run(capsys, "units", SAMPLE)[1]
    assert report["plausible"] == ["mm"] and report["size_mm_if_numbers_are"]["in"][0] == 2032
    for wrong in (["12"], ["2in", "--from", "mm"], [SAMPLE, "in"], [SAMPLE, "--from", "in"], ["nothing.stl"]):
        assert run(capsys, "units", *wrong)[0] == 2


def test_a_file_made_in_inches_is_corrected(tmp_path, capsys):
    wrong, fixed, back = tmp_path/"w.stl", tmp_path/"f.stl", tmp_path/"b.stl"
    trimesh.creation.box([2, 1, .5]).export(wrong)
    assert "in" in run(capsys, "units", wrong)[1]["plausible"]
    code, report = run(capsys, "units", wrong, "--from", "in", "-o", fixed)
    assert code == 0 and report["scale"] == 25.4 and load_mesh(fixed).extents == pytest.approx([50.8, 25.4, 12.7])
    assert "numbers in this file are in" in run(capsys, "units", fixed, "--to", "in", "-o", back)[1]["notes"][0]
    assert load_mesh(back).extents == pytest.approx([2, 1, .5])
    assert run(capsys, "units", wrong, "--from", "in", "-o", fixed)[0] == 2  # exists
    assert run(capsys, "units", wrong, "--to", "in", "-o", tmp_path/"x.3mf")[0] == 2


def test_correcting_keeps_parts(tmp_path, capsys):
    from cdcad.mesh import export_bytes
    parts = [("a", trimesh.creation.box([1, 1, 1])), ("b", trimesh.creation.box([1, 1, 1]).apply_translation([1, 0, 0]))]
    path = tmp_path/"p.3mf"
    path.write_bytes(export_bytes(trimesh.util.concatenate([m for _, m in parts]), path, parts=parts))
    assert run(capsys, "units", path, "--from", "cm", "-o", tmp_path/"q.3mf")[0] == 0
    model = load_model(tmp_path/"q.3mf")
    assert model.names == ["a", "b"] and model.part("b").bounds[1] == pytest.approx([15, 5, 5])


def test_correcting_a_recipe_leaves_imports_and_sizes_alone(tmp_path, capsys):
    trimesh.creation.box([3, 3, 3]).export(tmp_path/"i.stl")
    raw = {"version": 1, "solids": {"plain": {"op": "box", "size": [1, "=1in", 1]}, "file": {"op": "import", "path": "i.stl"}},
           "exports": [{"solid": "plain", "path": "p.stl"}]}
    (tmp_path/"r.json").write_text(json.dumps(raw))
    code, report = run(capsys, "units", tmp_path/"r.json", "--from", "in", "-o", tmp_path/"n.json")
    assert code == 0 and "file" in report["notes"][0]
    new = resolve_recipe(json.loads((tmp_path/"n.json").read_text()))
    engine = Engine(new, tmp_path)
    assert engine.get("solids", "plain").extents*25.4 == pytest.approx([25.4]*3)
    assert engine.get("solids", "file").extents*25.4 == pytest.approx([3]*3)
    assert run(capsys, "units", tmp_path/"r.json", "--to", "in", "-o", tmp_path/"z.json")[0] == 2


def test_projects_take_sizes(tmp_path, capsys):
    root = tmp_path/"p"
    assert run(capsys, "project", "init", root, "--units", "feet")[0] == 0
    manifest = json.loads((root/"project.json").read_text())
    assert manifest["units"] == "ft"
    manifest.update(params={"w": "6in"}, layers={"a": {}}, segments={"s": {"path": "segments/s.json", "solid": "b", "layer": "a",
                    "placement": {"translate": ["=1yd", 0, 0]}}})
    (root/"project.json").write_text(json.dumps(manifest))
    (root/"segments").mkdir(exist_ok=True)
    (root/"segments"/"s.json").write_text(json.dumps({"version": 1, "units": "feet", "params": {"w": 1}, "solids": {"b": {"op": "box", "size": ["=w", 1, 1]}},
                                                      "exports": []}))
    code, report = run(capsys, "project", "build", root, "--out-dir", tmp_path/"out")
    assert code == 0, report
    mesh = load_mesh(next((tmp_path/"out").rglob("*.stl")))
    assert mesh.extents[0] == pytest.approx(152.4) and mesh.bounds.mean(axis=0)[0] == pytest.approx(914.4)


def test_mcp_units():
    from cdcad.mcp import TOOLS, Server
    server = Server(parser(), execute)
    call = lambda name, **arguments: json.loads(server.call(name, arguments)[-1]["text"])
    assert call("cdcad_units", size="3/8in", to="mm")["mm"] == 9.525
    assert call("cdcad_units", path=SAMPLE)["plausible"] == ["mm"]
    assert call("cdcad_features", path=SAMPLE, units="in")["extents"][0] == pytest.approx(80/25.4, abs=1e-5)
    assert call("cdcad_diff", before=SAMPLE, after=SAMPLE, units="cm", image=False)["units"] == "cm"
    assert "3.14961 x" in server.call("cdcad_views", {"path": SAMPLE, "units": "in"})[0]["text"]
    assert server.call("cdcad_render", {"mesh": SAMPLE, "units": "in"})
    tools = {t["name"]: t["inputSchema"]["properties"] for t in TOOLS}
    assert all("units" in tools[f"cdcad_{n}"] for n in ("render", "inspect", "features", "views", "modify", "diff"))


def test_convert_leaves_counts_and_flags():
    report = {"units": "mm", "faces": 12, "through": True, "extents": [25.4], "volume": {"added": 25.4**3}, "axis": [0.0, 1.0]}
    assert convert(report, "in") == {"units": "in", "faces": 12, "through": True, "extents": [1.0], "volume": {"added": 1.0}, "axis": [0.0, 1.0]}


@pytest.mark.parametrize("edit, same", [
    ("@1.1811,0.5906,0 diameter=5mm", "@30,15,0 diameter=5"), ("@30mm,15mm,0 diameter=5mm", "@30,15,0 diameter=5"),
    ("hole:0.15748 diameter=5mm", "hole:4 diameter=5"), ("hole:4mm diameter=5mm", "hole:4 diameter=5"),
    ({"near": [1.1811, 0.5906, 0], "diameter": "5mm", "note": "wider"}, "@30,15,0 diameter=5"),
    ({"where": {"kind": "hole", "diameter": 0.15748}, "diameter": "5mm"}, "hole:4 diameter=5")])
def test_selectors_follow_the_unit(edit, same, tmp_path, capsys):
    a, b = tmp_path/"a.stl", tmp_path/"b.stl"
    assert run(capsys, "modify", SAMPLE, "-o", a, "--edit", same)[0] == 0
    code, report = run(capsys, "modify", SAMPLE, "-o", b, "--units", "in", "--edit", edit if isinstance(edit, str) else json.dumps(edit))
    assert code == 0, report
    assert not run(capsys, "diff", SAMPLE, b)[1]["identical"] and run(capsys, "diff", a, b)[1]["identical"]


def test_set_takes_a_size_everywhere(tmp_path, capsys):
    path = tmp_path/"r.json"
    path.write_text(json.dumps(recipe("in", w=1)))
    assert run(capsys, "build", path, "--out-dir", tmp_path, "--set", "w=5cm")[1]["exports"][0]["extents"][0] == pytest.approx(50)
    assert run(capsys, "features", path, "--set", "w=5cm")[1]["extents"][0] == pytest.approx(50)
    assert run(capsys, "views", path, "--set", "w=3/8in", "--units", "in")[1]["size"][0] == .375


def test_a_bare_size_in_a_field_says_how_to_write_it():
    raw = recipe("mm", w=1)
    raw["solids"]["part"]["size"][0] = "3/8in"
    with pytest.raises(CADError) as caught:
        resolve_recipe(raw)
    assert '"=3/8in"' in caught.value.hint


def test_drawings_have_a_unit(tmp_path, capsys):
    import shutil
    shutil.copy(Path(SAMPLE).parents[1]/"examples"/"drawing.dxf", tmp_path/"d.dxf")
    raw = {"version": 1, "profiles": {"p": {"op": "dxf", "path": "d.dxf"}}, "solids": {"s": {"op": "extrude", "profile": "p", "height": 1}},
           "exports": [{"solid": "s", "path": "p.stl"}]}
    (tmp_path/"r.json").write_text(json.dumps(raw))
    code, report = run(capsys, "units", tmp_path/"r.json", "--from", "in", "-o", tmp_path/"n.json")
    assert code == 0 and "p" in report["notes"][0]
    size = lambda name: run(capsys, "build", tmp_path/name, "--out-dir", tmp_path, "--force")[1]["exports"][0]["extents"]
    before, after = size("r.json"), size("n.json")
    assert after[:2] == pytest.approx(before[:2]) and after[2] == pytest.approx(25.4)
    raw["profiles"]["p"]["units"] = "inch"
    (tmp_path/"r.json").write_text(json.dumps(raw))
    assert size("r.json") == pytest.approx([before[0]*25.4, before[1]*25.4, 1], rel=1e-3)


def test_builder_and_gui_take_sizes():
    from cdcad.builder import Recipe
    from cdcad.gui import api_render, api_validate
    r = Recipe(units="inches", params={"w": "2in"})
    r.param("h", "5mm")
    part = r.box(size=[r.p.w, r.p.h, "=1cm"])
    r.export(part, "p.stl")
    assert r.data["units"] == "in" and r.mesh(part).extents == pytest.approx([50.8, 5, 10])
    with pytest.raises(CADError):
        Recipe(units="furlong")
    text = json.dumps(r.to_dict())
    assert api_validate({"recipe": text, "params": {"w": "3/8in", "h": 2}})["params"] == {"w": .375, "h": 2}
    assert api_render({"recipe": text, "params": {"w": "10cm"}})["extents"][0] == pytest.approx(100)
    with pytest.raises(CADError, match="number or a size"):
        api_validate({"recipe": text, "params": {"w": "=1+1"}})
