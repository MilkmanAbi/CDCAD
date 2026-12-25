"""Tracing pictures into outlines of a known size."""
import json

import numpy as np
import pytest
from PIL import Image, ImageDraw

from cdcad import build_recipe, resolve_recipe
from cdcad._common import CADError
from cdcad.trace import outlines, trace

PHOTO = "examples/bracket-photo.jpg"  # synthetic: an 80 x 50 mm bracket on A4, seen at a slant


def rings(path, deep=False):
    """A 20 mm square ring with a 4 mm square inside its 10 mm hole, 10 pixels to the mm."""
    image = Image.new("L", (300, 300), 255)
    draw = ImageDraw.Draw(image)
    for a, b, colour in ((50, 249, 0), (100, 199, 255), (130, 169, 0)):
        draw.rectangle([a, a, b, b], fill=colour)
    if deep:
        image = Image.fromarray(np.asarray(image).astype(np.uint16)*200)
    image.save(path)
    return path


def test_a_slanted_photo_gives_the_true_size():
    shape, details = trace(PHOTO, {"sheet": [210, 297]})
    x0, y0, x1, y1 = shape.bounds
    assert (x1-x0, y1-y0) == pytest.approx((80, 50), abs=0.4)
    assert shape.area == pytest.approx(3130.9, rel=0.01) and len(shape.interiors) == 3
    # The notch is at the top right, so the outline is neither mirrored nor upside down.
    assert not shape.contains(shape.centroid.__class__(35, 20)) and shape.contains(shape.centroid.__class__(-35, 20))
    assert details["object"] == "dark"


@pytest.mark.parametrize("options,area", [({}, 316), ({"largest": True}, 300), ({"holes": False}, 400), ({"min_area": 20}, 300)])
def test_nested_shapes_and_holes(tmp_path, options, area):
    shape, _ = trace(rings(tmp_path/"r.png"), {"pixel_size": 0.1, "blur": 0, **options})
    assert shape.area == pytest.approx(area, rel=1e-3)


@pytest.mark.parametrize("size", [{"width": 40}, {"height": 40}])
def test_a_known_width_or_height_sets_the_scale(tmp_path, size):
    shape, _ = trace(rings(tmp_path/"r.png", deep=True), size)
    assert np.ptp(np.reshape(shape.bounds, (2, 2)), axis=0) == pytest.approx([40, 40], rel=1e-3)


def test_a_cut_out_that_touches_the_edge(tmp_path):
    image = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    ImageDraw.Draw(image).ellipse([50, 0, 149, 99], fill="white")
    image.save(tmp_path/"a.png")
    shape, _ = trace(tmp_path/"a.png", {"width": 20})
    assert shape.area == pytest.approx(100*np.pi, rel=5e-3)


def test_outlines_survive_any_noise():
    rng = np.random.default_rng(3)
    for _ in range(20):
        field = rng.normal(size=(12, 17)).round(1)
        assert all(np.isfinite(loop).all() for loop in outlines(field))


@pytest.mark.parametrize("node,message", [({}, "real size"), ({"width": 1, "height": 1}, "real size"), ({"sheet": [210, 297]}, "sheet"),
                                          ({"width": 5, "corners": [[0, 0], [1, 0], [1, 1], [0, 1]]}, "corners go with")])
def test_unclear_requests_are_refused(tmp_path, node, message):
    with pytest.raises(CADError, match=message):
        trace(rings(tmp_path/"r.png"), node)


def test_unreadable_and_empty_pictures(tmp_path):
    (tmp_path/"x.png").write_text("nope")
    with pytest.raises(CADError, match="Cannot read"):
        trace(tmp_path/"x.png", {"width": 5})
    Image.new("L", (50, 50), 200).save(tmp_path/"flat.png")
    with pytest.raises(CADError, match="nothing to trace"):
        trace(tmp_path/"flat.png", {"width": 5})


def test_command_writes_a_recipe_that_builds(tmp_path, capsys):
    from cdcad.cli import main
    for name in ("out.json", "out.svg", "out.stl"):
        assert not main(["trace", PHOTO, "--sheet", "a4", "-o", str(tmp_path/name), "--offset", "-0.1", "--preview",
                         str(tmp_path/"p.png"), "--force"])
        report = json.loads(capsys.readouterr().out)
        assert report["holes"] == 3 and report["size"] == pytest.approx([80, 50], abs=0.4)
    recipe = resolve_recipe(json.loads((tmp_path/"out.json").read_text()))
    assert build_recipe(recipe, tmp_path, tmp_path/"o")["exports"][0]["is_volume"]
