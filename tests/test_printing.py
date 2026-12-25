"""G-code: reading it back, finding what is wrong with it, and driving the slicers that are installed."""
import json
import math
import zipfile

import numpy as np
import pytest
import trimesh

from cdcad import slicing
from cdcad._common import CADError
from cdcad.cli import main
from cdcad.gcode import Toolpath, examine, picture, printable_area, read

BEAD = math.pi*1.75**2/4


def square(size=20, layers=10, height=0.2, at=(100, 100), start="M104 S210\nM109 S210\nM140 S60\nG28\n", flow=1.0, end=""):
    """A solid block printed as one line back and forth."""
    lines, e = [start + "G90\nM82\nG92 E0"], 0.0
    x0, y0 = at[0] - size/2, at[1] - size/2
    for k in range(layers):
        lines += [";TYPE:Outer wall", f"G1 Z{(k + 1)*height:.3f} F600", f"G0 X{x0} Y{y0} F6000"]
        for n in range(int(size/0.4) + 1):
            y = y0 + min(n*0.4, size)
            e += flow*0.4*height*size/BEAD
            lines += [f"G1 X{x0 + (size if n % 2 == 0 else 0)} Y{y:.3f} E{e:.5f} F1800", f"G0 Y{min(y + 0.4, y0 + size):.3f}"]
    return "\n".join(lines) + "\n" + end


BOX = trimesh.creation.box((20, 20, 2))
AREA = [0, 0, 220, 220, 250]


def test_a_sound_print_has_no_problems():
    report, problems, _ = examine(Toolpath(square()), AREA, BOX)
    assert problems == [] and report["layers"] == 10 and report["layer_height"] == 0.2
    assert report["print_bounds"] == [[90, 90, 0.2], [110, 110, 2.0]]
    assert report["plastic_to_model_volume"] == pytest.approx(1.02, abs=0.01)
    assert report["filament_cm3"] == pytest.approx(0.816, abs=0.002)
    assert (report["nozzle_temperature"], report["bed_temperature"]) == (210, 60)


@pytest.mark.parametrize("text, words", [
    (square(at=(215, 100)), "outside the bed"),
    (square(start="G28\n"), "never heated"),
    (square(start="M104 T0 S0\nG28\n"), "never heated"),
    (square(start="M104 S900\n"), "900 degrees"),
    (square(start="G28\nG1 X5 Y5 E3 F600\nM104 S210\n"), "before any nozzle temperature"),
    (square(end="M28 P0 S120\n"), "SD card"),
    (square(end="M500\n"), "saved settings"),
    (square(layers=12), "mm tall"),
    (square(size=22), "measures"),
    (square(flow=2.4), "times the volume"),
])
def test_what_is_wrong_is_found(text, words):
    assert any(words in p for p in examine(Toolpath(text), AREA, BOX)[1])


def test_relative_moves_arcs_and_inches():
    ring = "M104 S200\nG28\nG91\nG21\nG1 X100 Y100 Z0.2 F6000\nG2 I10 J0 E5 F1200\n"
    found = Toolpath(ring)
    ends = found.moves[found.printing][:, 3:5]
    assert np.allclose(np.linalg.norm(ends - [110, 100], axis=1), 10, atol=1e-6) and found.moves[:, 6].sum() == pytest.approx(5)
    assert np.ptp(ends, axis=0) == pytest.approx([20, 20], abs=0.2)
    assert Toolpath("M104 S200\nG20\nG1 X1 Y1 E1 F60\n").moves[-1, 3] == pytest.approx(25.4)


def test_settings_and_times_that_slicers_append():
    text = square() + "; estimated printing time (normal mode) = 1h 2m 30s\n; printable_area = -75x-75,75x-75,75x75,-75x75\n; printable_height = 150\n; filament_density = 1.27\n"
    found = Toolpath(text)
    assert printable_area(found.settings) == [-75, -75, 75, 75, 150]
    report, problems, _ = examine(found)
    assert report["minutes"] == 62.5 and report["filament_g"] == pytest.approx(0.816*1.27, abs=0.01)
    assert any("outside the bed" in p for p in problems)


def test_purging_is_not_the_part_and_supports_have_their_own_layers():
    text = square().replace(";TYPE:Outer wall", "; FEATURE: Outer wall")
    text = text.replace("G92 E0", "G92 E0\n;TYPE:Custom\nG1 Z0.3 F600\nG1 X200 Y3 E9 F1000\nG92 E0") + ";TYPE:Support\nM83\nG1 Z0.33\nG1 X120 Y90 E1\n"
    found = Toolpath(text)
    assert len(found.heights) == 10 and examine(found, AREA, BOX)[1] == []


def test_the_command_reports_and_draws(tmp_path, capsys):
    file, image, model = tmp_path/"a.gcode", tmp_path/"a.png", tmp_path/"box.stl"
    file.write_text(square(), encoding="utf-8")
    BOX.export(model)
    assert main(["gcode", str(file), "--model", str(model), "--bed", "220", "220", "250", "--image", str(image)]) == 0
    assert image.read_bytes()[:4] == b"\x89PNG" and json.loads(capsys.readouterr().out)["ok"]
    assert main(["gcode", str(file), "--bed", "100", "100", "100"]) == 2
    assert "outside" in json.loads(capsys.readouterr().out)["problems"][0]
    with zipfile.ZipFile(tmp_path/"a.3mf", "w") as archive:
        archive.write(file, "Metadata/plate_1.gcode")
    assert read(tmp_path/"a.3mf").printing.sum() == read(file).printing.sum()
    with pytest.raises(CADError):
        picture(read(file), layer=11)
    (tmp_path/"empty.gcode").write_text("G28\n")
    with pytest.raises(CADError):
        read(tmp_path/"empty.gcode")


def test_presets_inherit_and_say_what_is_missing(tmp_path, monkeypatch):
    home, program = tmp_path/"home", tmp_path/"OrcaSlicer"/"orca-slicer"
    built_in, own = program.parent/"resources"/"profiles"/"Acme"/"machine", home/"OrcaSlicer"/"user"/"default"/"machine"
    for folder in (built_in, own):
        folder.mkdir(parents=True)
    (built_in/"base.json").write_text(json.dumps({"name": "base", "printable_height": "200", "nozzle_diameter": ["0.4"]}))
    (own/"Mine.json").write_text(json.dumps({"name": "Mine", "inherits": "base", "printable_height": "180"}))
    (own/"Lost.json").write_text(json.dumps({"name": "Lost", "inherits": "packed"}))
    monkeypatch.setenv("APPDATA", str(home))
    monkeypatch.setattr(slicing.os.path, "expanduser", lambda path: str(home))
    known = slicing.Presets("orca", str(program))
    assert known.get("machine", "Mine") == {"printable_height": "180", "nozzle_diameter": ["0.4"]} and known.own["machine"] == ["Lost", "Mine"]
    with pytest.raises(CADError) as error:
        known.get("machine", "Lost")
    assert "project" in error.value.hint
    with pytest.raises(CADError):
        known.get("machine", "Mien")


@pytest.mark.parametrize("argv, words", [
    (["box.stl", "-o", "a.gcode"], "where the settings come from"),
    (["box.stl", "-o", "a.gcode", "--bed", "1", "1", "1", "--settings", "x.3mf"], "where the settings come from"),
    (["box.stl", "-o", "a.gcode", "--printer", "P"], "all three"),
    (["box.stl", "-o", "a.gcode", "--bed", "100", "100", "-5"], "positive"),
    (["box.stl", "-o", "a.gcode", "--bed", "9", "9", "9", "--set", "x"], "NAME=VALUE"),
    (["box.stl", "-o", "a.stl", "--bed", "9", "9", "9"], "must end in .gcode"),
])
def test_unclear_requests_are_refused(argv, words, capsys):
    assert main(["slice", *argv]) == 2 and words in json.loads(capsys.readouterr().err)["error"]


@pytest.mark.skipif(not slicing.installed(), reason="no slicer installed")
@pytest.mark.parametrize("kind", list(slicing.PLACES))
def test_slicing_for_real(kind, tmp_path, capsys):
    if kind not in slicing.installed():
        pytest.skip(f"{kind} is not installed")
    model, made = tmp_path/"box.stl", tmp_path/"box.gcode"
    trimesh.creation.box((30, 20, 10)).export(model)
    slice_it = ["slice", str(model), "-o", str(made), "--slicer", kind, "--force"]
    assert main([*slice_it, "--bed", "180", "180", "180", "--material", "PETG", "--layer", "0.25", "--infill", "30"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["layers"] in (40, 41) and report["nozzle_temperature"] == 240 and 0.3 < report["plastic_to_model_volume"] < 0.8
    assert np.allclose(np.mean(report["print_bounds"], axis=0)[:2], 90, atol=0.3)
    assert main([*slice_it, "--bed", "180", "180", "180", "--set", "no_such_setting=1"]) == 2
    assert main([*slice_it, "--bed", "25", "25", "25"]) == 2
    assert "does not fit" in capsys.readouterr().err
