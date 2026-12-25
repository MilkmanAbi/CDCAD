"""Traced outlines that are really circles, slots or rectangles."""
import json
import math

import numpy as np
import pytest
from PIL import Image

from cdcad.cli import main
from cdcad.trace import Regular, regular, trace


def drawn(shapes, size=(400, 500), fine=5):
    """Black where one of the shapes is; later ones cut out of the first."""
    y, x = (np.mgrid[:size[0]*fine, :size[1]*fine] + 0.5)/fine
    points = np.column_stack([x.ravel(), y.ravel()])
    solid = shapes[0].off(points) < 0
    for hole in shapes[1:]:
        solid &= hole.off(points) > 0
    solid = solid.reshape(size[0], fine, size[1], fine).mean(axis=(1, 3))
    return np.uint8(255*(1 - solid))


PLATE = Regular([250, 200, 0.2, 360, 240, 25])
CIRCLE = Regular([180, 190, 0, 70, 70, 35])
SLOT = Regular([320, 240, 0.9, 90, 30, 15])


def test_shapes_come_out_exact(tmp_path, capsys):
    Image.fromarray(drawn([PLATE, CIRCLE, SLOT])).save(tmp_path/"p.png")
    code = main(["trace", str(tmp_path/"p.png"), "--dpi", "254", "--regular", "-o", str(tmp_path/"p.svg")])  # 0.1 mm a pixel
    report = json.loads(capsys.readouterr().out)
    found = {s["shape"]: s for s in report["regular"]}
    assert code == 0 and [s["is"] for s in report["regular"]] == ["outline", "opening", "opening"]
    assert found["rectangle"]["size"] == pytest.approx([36, 24], abs=0.02) and found["rectangle"]["corner_radius"] == pytest.approx(2.5, abs=0.05)
    assert found["rectangle"]["angle"] == pytest.approx(-math.degrees(0.2), abs=0.05)
    assert found["circle"]["diameter"] == pytest.approx(7, abs=0.015) and found["circle"]["center"] == pytest.approx([-7, 1], abs=0.02)
    assert found["slot"]["size"] == pytest.approx([9, 3], abs=0.02) and found["slot"]["angle"] == pytest.approx(-math.degrees(0.9), abs=0.1)
    true = 36*24 - (4 - math.pi)*2.5**2 - math.pi*3.5**2 - (6*3 + math.pi*1.5**2)
    assert report["area"] == pytest.approx(true, rel=0.002)


def test_other_outlines_stay_as_traced(tmp_path):
    a = np.linspace(0, math.tau, 300, endpoint=False)
    for ring in (np.column_stack([(80 + 8*np.cos(5*a))*np.cos(a), (80 + 8*np.cos(5*a))*np.sin(a)]),  # a flower
                 np.column_stack([80*np.cos(a), 60*np.sin(a)]),  # an ellipse
                 np.array([[0, 0], [100, 0], [100, 40], [40, 40], [40, 90], [0, 90.0]]).repeat(3, axis=0)):  # an L
        assert regular(ring) is None
    picture = drawn([PLATE, CIRCLE])
    picture[60:120, 60:330] = 0  # a tab on the plate
    Image.fromarray(picture).save(tmp_path/"p.png")
    plain, _ = trace(tmp_path/"p.png", {"pixel_size": 0.1})
    exact, details = trace(tmp_path/"p.png", {"pixel_size": 0.1, "regular": True})
    assert [s["shape"] for s in details["regular"]] == ["circle"] and exact.symmetric_difference(plain).area < 0.01*plain.area


def test_the_ring_has_the_area_of_the_true_shape():
    from shapely.geometry import Polygon
    assert Polygon(CIRCLE.ring()).area == pytest.approx(math.pi*35**2, rel=1e-6)
    assert Polygon(SLOT.ring()).area == pytest.approx(60*30 + math.pi*15**2, rel=3e-4)
    assert np.abs(PLATE.off(PLATE.ring())).max() < 0.02


def test_it_is_a_recipe_property_too(tmp_path, capsys):
    Image.fromarray(drawn([PLATE, CIRCLE])).save(tmp_path/"p.png")
    assert main(["trace", str(tmp_path/"p.png"), "--width", "40", "--regular", "-o", str(tmp_path/"p.json")]) == 0
    assert json.loads((tmp_path/"p.json").read_text())["profiles"]["outline"]["regular"] is True
    capsys.readouterr()
    assert main(["build", str(tmp_path/"p.json"), "--out-dir", str(tmp_path/"o")]) == 0
