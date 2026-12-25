"""Objects taken out of photos: where the edge runs, holes, shadows, sheets, and the model download."""
import hashlib
import io
import json

import numpy as np
import pytest
from PIL import Image

from cdcad import cutout as cut
from cdcad._common import CADError
from cdcad.cli import main

cv2 = pytest.importorskip("cv2")
K = 6.0  # pixels per mm


def inside(x, y):
    """A 60 x 36 mm plate with round corners and a 12 mm hole at (-15, 3), mm from the middle, y down."""
    corner = np.hypot(np.maximum(np.abs(x) - 24, 0), np.maximum(np.abs(y) - 12, 0)) < 6
    return corner & (np.hypot(x + 15, y - 3) > 6)


AREA = 60*36 - (4 - np.pi)*36 - np.pi*36


def cover(place, shape=(450, 600), fine=4):
    """Share of each pixel on the plate; ``place`` maps pixel to mm."""
    y, x = (np.mgrid[:shape[0]*fine, :shape[1]*fine] + 0.5)/fine
    return inside(*place(x, y)).reshape(shape[0], fine, shape[1], fine).mean(axis=(1, 3))[:, :, None]


def photo(seed=0, shadow=0.45):
    rng = np.random.default_rng(seed)
    grain = cv2.resize(rng.normal(0, 14, (60, 80, 3)).astype(np.float32), (600, 450), interpolation=cv2.INTER_CUBIC)
    plate = cover(lambda x, y: ((x - 300)/K, (y - 225)/K))
    dark = cv2.GaussianBlur(cover(lambda x, y: ((x - 306)/K, (y - 232)/K)), (0, 0), 4)[:, :, None]
    picture = (np.array([150, 110, 70]) + grain)*(1 - shadow*dark)*(1 - plate) + np.array([150, 160, 175])*plate
    return np.clip(picture + rng.normal(0, 3, picture.shape), 0, 255).astype(np.uint8)


def network(monkeypatch, tmp_path):
    """What the network gives: the right place, blurred, without holes."""
    monkeypatch.setenv("CDCAD_MODELS", str(tmp_path/"models"))
    (tmp_path/"models").mkdir()
    (tmp_path/"models"/cut.MODELS["small"]["file"]).write_bytes(b"")

    def likely(rgb, name, box=None):
        assert name == "small"
        blue = (rgb[:, :, 2] > 140).astype(np.uint8) if rgb[0, 0, 0] < 200 else (rgb[:, :, 0] < 150).astype(np.uint8)
        rough = cv2.morphologyEx(blue, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (91, 91)))
        rough = cv2.morphologyEx(rough, cv2.MORPH_OPEN, np.ones((25, 25), np.uint8))
        return cv2.GaussianBlur(rough.astype(np.float32), (0, 0), 5)
    monkeypatch.setattr(cut, "likely", likely)


def run(capsys, *argv):
    code = main([str(a) for a in argv])
    out, err = capsys.readouterr()
    return code, json.loads(out or err)


def test_edge_hole_and_shadow(tmp_path, capsys, monkeypatch):
    network(monkeypatch, tmp_path)
    Image.fromarray(photo()).save(tmp_path/"photo.png")
    code, report = run(capsys, "cutout", tmp_path/"photo.png", "-o", tmp_path/"cut.png", "--preview", tmp_path/"check.png")
    assert code == 0 and (report["pieces"], report["holes"], report["model"]) == (1, 1, "small") and report["unclear_edge_percent"] < 5
    assert np.abs(np.array(report["object"]) - [120, 117, 480, 333]).max() <= 1
    alpha = np.asarray(Image.open(tmp_path/"cut.png"))[:, :, 3]/255
    assert alpha.sum()/K**2 == pytest.approx(AREA, rel=0.01)
    code, report = run(capsys, "trace", tmp_path/"cut.png", "--width", 60, "-o", tmp_path/"part.svg")
    assert code == 0 and report["holes"] == 1 and report["size"] == pytest.approx([60, 36], abs=0.1) and report["area"] == pytest.approx(AREA, rel=0.01)
    code, report = run(capsys, "cutout", tmp_path/"photo.png", "-o", tmp_path/"cut.png", "--no-holes", "--force")
    assert code == 0 and report["holes"] == 0


def test_a_sheet_gives_the_scale_and_shadows_stay_out(tmp_path, capsys, monkeypatch):
    network(monkeypatch, tmp_path)
    to_mm = cv2.getPerspectiveTransform(np.float32([[90, 60], [520, 80], [560, 400], [50, 370]]), np.float32([[-74, -52.5], [74, -52.5], [74, 52.5], [-74, 52.5]]))

    def place(x, y):
        u, v, w = np.tensordot(to_mm, np.stack([x, y, np.ones_like(x)]), axes=1)
        return u/w, v/w
    y, x = np.mgrid[:450, :600] + 0.5
    u, v = place(x, y)
    paper = ((np.abs(u) < 74) & (np.abs(v) < 52.5))[:, :, None]
    plate = cover(place)
    dark = cv2.GaussianBlur(cover(lambda x, y: place(x - 4, y - 5)), (0, 0), 3)[:, :, None]
    picture = (np.where(paper, 240.0, 90.0)*(1 - 0.4*dark))*(1 - plate) + np.array([60, 130, 220])*plate
    Image.fromarray(np.clip(picture + np.random.default_rng(1).normal(0, 2, (450, 600, 3)), 0, 255).astype(np.uint8)).save(tmp_path/"photo.png")
    code, report = run(capsys, "cutout", tmp_path/"photo.png", "-o", tmp_path/"cut.png", "--sheet", "148x105")
    assert code == 0 and report["size_mm"] == pytest.approx([60, 36], abs=0.8) and len(report["corners"]) == 4
    code, report = run(capsys, "trace", tmp_path/"cut.png", "-o", tmp_path/"part.svg")
    assert code == 0 and report["size"] == pytest.approx([60, 36], abs=0.4) and report["area"] == pytest.approx(AREA, rel=0.02)


def test_a_box_works_without_the_network(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CDCAD_MODELS", str(tmp_path/"none"))
    Image.fromarray(photo(shadow=0)).save(tmp_path/"photo.png")
    code, report = run(capsys, "cutout", tmp_path/"photo.png", "-o", tmp_path/"cut.png")
    assert code == 2 and "--get-model small" in report["hint"] and "--box" in report["hint"]
    code, report = run(capsys, "cutout", tmp_path/"photo.png", "-o", tmp_path/"cut.png", "--box", 90, 90, 510, 360, "--background", 210, 243)
    assert code == 0 and report["model"] == "none" and report["pieces"] == 1 and report["holes"] == 1
    assert np.abs(np.array(report["object"]) - [120, 117, 480, 333]).max() <= 2


@pytest.mark.parametrize("more, words", [
    (["--object", 900, 10], "outside the picture"), (["--box", 50, 50, 40, 90], "top left corner first"),
    (["--corners", *range(8)], "goes with --sheet"), (["--model", "none"], "show where the object is"), (["--preview", "cut.png"], "three different files")])
def test_wrong_requests_say_what_is_wrong(tmp_path, capsys, monkeypatch, more, words):
    monkeypatch.chdir(tmp_path)
    Image.fromarray(photo()).save("photo.png")
    code, report = run(capsys, "cutout", "photo.png", "-o", "cut.png", *more)
    assert code == 2 and words in report["error"] + report.get("hint", "")
    assert not (tmp_path/"cut.png").exists()


def test_a_picture_that_is_cut_out_already_is_named(tmp_path, capsys):
    Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(tmp_path/"a.png")
    image = np.zeros((64, 64, 4), np.uint8)
    image[20:40, 20:40] = 255
    Image.fromarray(image).save(tmp_path/"a.png")
    code, report = run(capsys, "cutout", tmp_path/"a.png", "-o", tmp_path/"b.png")
    assert code == 2 and "already" in report["error"]


def test_the_shipped_example_up_to_the_slicer(tmp_path, monkeypatch, capsys):
    from pathlib import Path
    import shutil
    folder = Path(__file__).resolve().parent.parent/"examples"/"photo-to-print"
    shutil.copytree(folder, tmp_path/"e")
    monkeypatch.chdir(tmp_path/"e")
    (tmp_path/"models").mkdir()
    (tmp_path/"models"/"u2netp.onnx").write_bytes(b"")
    monkeypatch.setenv("CDCAD_MODELS", str(tmp_path/"models"))

    def likely(rgb, name, box=None):  # the plate is orange; the network sees no holes
        orange = (rgb[:, :, 0].astype(int) - rgb[:, :, 2] > 90).astype(np.uint8)
        return cv2.GaussianBlur(cv2.morphologyEx(orange, cv2.MORPH_CLOSE, np.ones((61, 61), np.uint8)).astype(np.float32), (0, 0), 4)
    monkeypatch.setattr(cut, "likely", likely)
    lines = [line for line in Path("steps.txt").read_text().splitlines() if not line.startswith("slice")]
    assert len(lines) == 6
    Path("steps.txt").write_text("\n".join(lines))
    code = main(["run", "steps.txt"])
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert code == 0 and [r["ok"] for r in reports] == [True]*5
    shapes = {s["shape"]: s for s in reports[1]["result"]["regular"]}
    assert shapes["rectangle"]["size"] == pytest.approx([80, 45], abs=0.3) and shapes["circle"]["diameter"] == pytest.approx(12, abs=0.4)
    assert reports[3]["result"]["failed"] == 0


def test_the_download_is_checked_and_kept(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CDCAD_MODELS", str(tmp_path))
    asked = []

    def answer(url, timeout):
        asked.append(url)
        return io.BytesIO(b"model")
    monkeypatch.setattr("urllib.request.urlopen", answer)
    with pytest.raises(CADError, match="not the expected file"):
        cut.fetch("small")
    assert list(tmp_path.iterdir()) == [] and asked[0].startswith("https://github.com/")
    monkeypatch.setitem(cut.MODELS["small"], "sha256", hashlib.sha256(b"model").hexdigest())
    code, report = run(capsys, "cutout", "--get-model", "small")
    assert code == 0 and report["downloaded"] and (tmp_path/"u2netp.onnx").read_bytes() == b"model"
    code, report = run(capsys, "cutout", "--get-model", "small")
    assert code == 0 and not report["downloaded"] and len(asked) == 2
    with pytest.raises(CADError, match="damaged"):
        cut.likely(photo(), "small")


def test_the_real_network_when_it_is_here():
    if "small" not in cut.installed():
        pytest.skip("cdcad cutout --get-model small was not run")
    chance = cut.likely(photo(), "small")
    mask = cut.separate(photo(), chance)
    alpha, _ = cut.feather(photo(), mask)
    assert alpha.sum()/K**2 == pytest.approx(AREA, rel=0.015)


def test_the_tool_for_assistants_shows_the_check_picture(tmp_path):
    from cdcad.cli import execute, parser
    from cdcad.mcp import Server
    Image.fromarray(photo(shadow=0)).save(tmp_path/"photo.png")
    picture, text = Server(parser(), execute).call("cdcad_cutout", {"path": str(tmp_path/"photo.png"), "output": str(tmp_path/"cut.png"), "model": "none",
                                                                    "box": [90, 90, 510, 360], "background": [[210, 243]]})
    assert picture["type"] == "image" and json.loads(text["text"])["pieces"] == 1
