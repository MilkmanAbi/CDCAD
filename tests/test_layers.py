"""A drawing with several layers or colours becomes one solid."""
import json
import math

import ezdxf
import pytest

from cdcad.cli import main

SVG = """<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="80mm" height="50mm" viewBox="0 0 80 50">
<g id="g1" inkscape:label="Base" fill="#cccccc"><rect id="plate" width="80" height="50"/></g>
<g id="g2" inkscape:label="Ribs" fill="blue"><rect x="10" y="5" width="4" height="40"/><rect x="60" y="5" width="4" height="40"/></g>
<rect id="window" x="30" y="20" width="10" height="10" fill="none" stroke="red"/><path d="M0 0 L5 5" fill="none" stroke="red"/></svg>"""


@pytest.fixture
def run(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path/"a.svg").write_text(SVG)
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = 1
    for layer, points in (("OUTLINE", [(0, 0), (4, 0), (4, 2), (0, 2)]), ("Rib", [(1, .5), (2, .5), (2, 1.5), (1, 1.5)])):
        doc.modelspace().add_lwpolyline(points, close=True, dxfattribs={"layer": layer})
    doc.modelspace().add_circle((3, 1), .25, dxfattribs={"layer": "HOLES"})
    doc.saveas(tmp_path/"a.dxf")

    def go(*argv):
        code = main([str(a) for a in argv])
        out = capsys.readouterr()
        return code, json.loads(out.out or out.err)
    return go


def test_listing(run):
    found = {item["name"]: item for item in run("layers", "a.svg")[1]["layers"]}
    assert found["Ribs"]["area"] == pytest.approx(320, abs=0.01) and found["#0000ff"]["area"] == found["Ribs"]["area"]
    assert found["window"]["size"] == pytest.approx([10, 10], abs=1e-3)
    code, result = run("layers", "a.dxf")
    assert result["drawing_units"] == "in" and {i["name"] for i in result["layers"]} == {"OUTLINE", "Rib", "HOLES"}


def test_svg_by_layer_colour_and_id(run):
    code, result = run("layers", "a.svg", "-o", "a.stl", "--layer", "Base=5", "--layer", "blue=5..9", "--layer", "window=cut:2")
    assert code == 0 and result["exports"][0]["volume"] == pytest.approx(80*50*5 + 320*4 - 100*3, rel=1e-4)


def test_dxf_in_its_own_unit(run):
    code, result = run("layers", "a.dxf", "-o", "a.stl", "--layer", "outline=5", "--layer", "Rib=1/2in", "--layer", "HOLES=cut")
    volume = 25.4**2*(8*5 + 1*7.7 - math.pi/16*5)
    assert code == 0 and result["exports"][0]["volume"] == pytest.approx(volume, rel=1e-3) and "in" in result["notes"][0]


def test_recipe_output_builds_the_same(run):
    assert run("layers", "a.svg", "-o", "a.json", "--layer", "Base=5", "--layer", "window=cut")[0] == 0
    code, result = run("build", "a.json")
    assert code == 0 and result["exports"][0]["volume"] == pytest.approx(80*50*5 - 500, rel=1e-4)


def test_mistakes(run):
    for layers, words in [(["Bse=5"], "no layer"), (["Base"], "NAME=HEIGHT"), (["Base=cut"], "cut away"), (["Base=5", "window=cut:7"], "floor"), (["Base=5..3"], "above")]:
        code, result = run("layers", "a.svg", "-o", "x.stl", *(v for layer in layers for v in ("--layer", layer)))
        assert code and words in result["error"], result


def test_extrude_says_when_the_unit_disagrees(run):
    assert "in" in run("extrude", "a.dxf", "--select", "OUTLINE", "--height", 3, "-o", "b.stl")[1]["notes"][0]


def test_nested_lines_are_holes_and_open_ones_are_reported(run, tmp_path):
    (tmp_path/"l.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" width="80mm" height="50mm" viewBox="0 0 80 50"><g fill="none" stroke="red">'
                                  '<rect width="80" height="50"/><circle cx="20" cy="20" r="8"/><path d="M1 1 L4 4"/></g></svg>')
    code, result = run("layers", "l.svg", "-o", "l.stl", "--layer", "red=3")
    assert result["exports"][0]["volume"] == pytest.approx(3*(4000 - math.pi*64), rel=1e-3) and "1 open line" in result["notes"][0]


def test_svg_use_is_followed(run, tmp_path):
    (tmp_path/"u.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="80mm" height="50mm" '
                                  'viewBox="0 0 80 50"><defs><rect id="d" width="10" height="10"/></defs><use xlink:href="#d" x="5" y="5"/><use xlink:href="#d" x="30" y="5"/></svg>')
    assert run("extrude", "u.svg", "--height", 1, "-o", "u.stl")[1]["exports"][0]["volume"] == pytest.approx(200, rel=1e-4)
