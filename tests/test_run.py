"""Several commands in one process, and the reuse of what they loaded."""
import json
import subprocess
import sys

import numpy as np
import pytest

from cdcad._common import CADError
from cdcad.features import detect, modify
from cdcad.mesh import load_mesh
from cdcad.worker import split_line

SAMPLE = "samples/enclosure.stl"


def cli(*argv, stdin=None):
    done = subprocess.run([sys.executable, "-m", "cdcad", *argv], capture_output=True, text=True, input=stdin, encoding="utf-8")
    return done.returncode, [json.loads(line) for line in done.stdout.splitlines()], done.stderr


def test_lines_keep_windows_paths_and_quotes():
    assert split_line(r'modify C:\a\b.stl --edit "hole1 diameter=5" -o "C:\my dir\c.stl"') == [
        "modify", r"C:\a\b.stl", "--edit", "hole1 diameter=5", "-o", r"C:\my dir\c.stl"]
    assert split_line('cdcad layers a.svg --layer #ff0000=5') == ["layers", "a.svg", "--layer", "#ff0000=5"]
    assert split_line('["features", "a b.stl"]') == ["features", "a b.stl"]
    with pytest.raises(CADError):
        split_line('features "a.stl')


def test_run_chains_commands(tmp_path):
    out = tmp_path/"new part.stl"
    code, steps, _ = cli("run", "-", stdin=f'# widen\n\nmodify {SAMPLE} -o "{out}" --edit "hole1 diameter=5"\ndiff {SAMPLE} "{out}"\n')
    assert code == 0 and [s["ok"] for s in steps] == [True, True]
    assert steps[1]["result"]["features"]


def test_run_stops_at_a_failure_and_says_what_was_left():
    lines = [f"features {SAMPLE}", "features missing.stl", f"inspect {SAMPLE}", f"inspect {SAMPLE}"]
    argv = [part for line in lines for part in ("-c", line)]
    code, steps, _ = cli("run", *argv)
    assert code == 2 and [s["ok"] for s in steps] == [True, False, False] and "2 commands not run" in steps[2]["error"]
    code, steps, _ = cli("run", "--keep-going", *argv)
    assert code == 2 and [s["ok"] for s in steps] == [True, False, True, True]
    assert cli("run")[0] == 2 and cli("run", "-c", "serve")[0] == 2


def test_a_loaded_file_is_reused_but_never_shared(tmp_path):
    first = load_mesh(SAMPLE)
    first.apply_translation([100, 0, 0])
    second = load_mesh(SAMPLE)
    assert second.bounds[0][0] < 0
    copy = tmp_path/"part.stl"
    copy.write_bytes(open(SAMPLE, "rb").read())
    before = load_mesh(copy).volume
    first.apply_scale(2)
    first.export(copy)
    assert load_mesh(copy).volume == pytest.approx(8*before, rel=1e-5)


def test_edits_do_not_leak_into_the_next_detection():
    mesh = load_mesh(SAMPLE)
    before = [f.report(1e-6) for f in detect(mesh).features]
    boss = next(f for f in detect(mesh).features if f.kind == "boss")
    modify(mesh, [{"feature": boss.name, "height": boss.depth + 2}])
    again = detect(mesh)
    assert [f.report(1e-6) for f in again.features] == before and again.mesh is mesh
    moved = mesh.copy()
    moved.apply_translation([5, 0, 0])
    assert np.allclose(detect(moved).features[0].middle - again.features[0].middle, [5, 0, 0], atol=1e-3)


def test_mcp_run():
    from cdcad.cli import execute, parser
    from cdcad.mcp import Server
    blocks = Server(parser(), execute).call("cdcad_run", {"commands": [f"features {SAMPLE}", ["inspect", SAMPLE]]})
    assert [json.loads(b["text"])["ok"] for b in blocks] == [True, True]
