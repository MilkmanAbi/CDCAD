"""Several processes working on one project folder at the same time."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

import cdcad as cad
from cdcad import project_build, project_store as store
from cdcad.cli import execute, parser

HERE = str(Path(__file__).resolve().parent.parent)


def run(*argv):
    return execute(parser().parse_args([str(x) for x in argv]))


def python(code, *argv):
    env = {**os.environ, "PYTHONPATH": HERE + os.pathsep + os.environ.get("PYTHONPATH", "")}
    return subprocess.Popen([sys.executable, "-c", code, *map(str, argv)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


@pytest.fixture
def root(tmp_path):
    run("project", "init", tmp_path/"demo", "--template", "arch-demo")
    return tmp_path/"demo"


EDITS = """
import pathlib, sys, time
from cdcad import project_store as s
root, part, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
for i in range(1, count+1):
    while i == count//2 and not pathlib.Path(root, "../read").exists():
        time.sleep(0.005)  # until somebody has read in between, however fast this computer is
    def change(state):
        # the note in the part and the one in the manifest always agree
        state["segments"][part]["params"] = {"n": i, "m": i}
        state["project"]["segments"][part]["params"] = {"k": i}
    s.mutate(root, "count", change)
"""


def test_agents_on_different_parts_lose_nothing_and_readers_see_whole_edits(root):
    workers = [python(EDITS, root, part, 25) for part in ("base", "brace", "panel")]
    seen = {}
    while any(w.poll() is None for w in workers):
        state, order = store.snapshot(root)
        edits = 0
        for part in ("base", "brace", "panel"):
            inner = state["segments"][part].get("params", {})
            assert inner.get("n") == inner.get("m") == state["project"]["segments"][part].get("params", {}).get("k")
            edits += inner.get("n", 0)
        assert seen.setdefault(edits, order) == order
        if edits:
            (root/"../read").touch()
    assert [(w.returncode, w.stderr.read()) for w in workers] == [(0, "")]*3
    state, _ = store.snapshot(root)
    assert [state["segments"][p]["params"]["n"] for p in ("base", "brace", "panel")] == [25]*3
    ids = store.history_ids(root)
    assert len(ids) == 75 and any(0 < edits < 75 for edits in seen)
    assert all(order == (ids[edits-1] if edits else "") for edits, order in seen.items())  # never the id of another edit


def test_edits_go_on_while_a_build_computes(root, monkeypatch):
    from cdcad.engine import Engine
    real, edited = Engine.get, []

    def slow(self, kind, name):
        if not edited:
            edited.append(run("project", "set", root, "/params/span", "70"))  # would wait for ever if the build held the lock
        return real(self, kind, name)
    monkeypatch.setattr(Engine, "get", slow)
    assert run("project", "build", root)["built"] == 5 and edited[0]["changed"]


def test_a_slow_build_of_an_old_edit_does_not_replace_a_newer_one(root, monkeypatch):
    run("project", "set", root, "/params/span", "65")
    real, again = project_build.staged_bytes, []

    def staged(path, data):
        if not again:
            again.append(None)
            run("project", "set", root, "/params/span", "80")
            again.append(run("project", "build", root))
        return real(path, data)
    monkeypatch.setattr(project_build, "staged_bytes", staged)
    late = run("project", "build", root)
    status = {o["name"]: o["status"] for o in late["outputs"]}
    assert status["arch"] == status["demo"] == "superseded" and "arch" in late["warnings"][0]
    assert again[1]["built"] == 5
    monkeypatch.undo()
    assert run("project", "build", root)["built"] == 0  # the newer files are still there and right
    assert not list((root/"build").rglob(".cdcad-*"))


def test_an_unchanged_output_belongs_to_the_newest_edit(root, monkeypatch):
    """Span 60, 70 (built slowly), 60 again: the file for 60 must stay."""
    run("project", "build", root)
    run("project", "set", root, "/params/span", "70")
    real, again = project_build.staged_bytes, []

    def staged(path, data):
        if not again:
            again.append(None)
            run("project", "set", root, "/params/span", "60")
            again.append(run("project", "build", root)["built"])
        return real(path, data)
    monkeypatch.setattr(project_build, "staged_bytes", staged)
    late = run("project", "build", root)
    assert again[1] == 0 and late["built"] == 0
    monkeypatch.undo()
    assert run("project", "build", root)["built"] == 0


def test_two_builds_at_once(root):
    code = "import sys; from cdcad.cli import main; sys.exit(main(['project', 'build', sys.argv[1], '--rebuild']))"
    builds = [python(code, root) for _ in range(3)]
    results = [(b.communicate(timeout=120), b.returncode) for b in builds]
    assert [code for _, code in results] == [0]*3, results
    assert run("project", "build", root)["unchanged"] == 5


HOLD = """
import sys, time
from cdcad import project_store as s
with s.project_lock(sys.argv[1]):
    print("held", flush=True)
    time.sleep(float(sys.argv[2]))
"""


def test_a_command_waits_its_turn_and_gives_up_with_the_holder(root, monkeypatch):
    holder = python(HOLD, root, 0.6)
    assert holder.stdout.readline().strip() == "held"
    started = time.monotonic()
    assert run("project", "set", root, "/params/span", "70")["changed"] and time.monotonic() - started > 0.2
    holder.wait()
    holder = python(HOLD, root, 60)
    holder.stdout.readline()
    monkeypatch.setattr(store, "LOCK_WAIT", 0.2)
    with pytest.raises(cad.CADError, match="locked by another command \\(process [0-9]+\\) for more"):
        run("project", "info", root)
    holder.kill()  # a killed process leaves nothing to clean up
    holder.wait()
    monkeypatch.undo()
    assert run("project", "info", root)["ok"]


KILLED = """
import os, sys
from cdcad import _common, project_store as s
step, real, count = int(sys.argv[2]), _common.replace_file, [0]
def replace(tmp, path):
    if count[0] == step:
        os._exit(9)
    count[0] += 1
    return real(tmp, path)
_common.replace_file = replace
def change(state):
    state["project"]["params"]["span"] = 77
    state["segments"]["arch"]["params"] = {"n": 1}
    state["segments"]["base"]["params"] = {"n": 1}
s.mutate(sys.argv[1], "big", change)
"""


@pytest.mark.parametrize("step", range(6))
def test_a_process_killed_during_an_edit(root, step):
    """Files are replaced in the order history, journal, two parts, manifest."""
    before = store.snapshot(root)[0]
    process = python(KILLED, root, step)
    process.wait(timeout=60)
    assert process.returncode == (9 if step < 5 else 0)
    if step in (0, 1):
        assert store.snapshot(root)[0] == before
    elif step < 5:
        with pytest.raises(cad.CADError, match="Unfinished project write"):
            run("project", "info", root)
        assert run("project", "recover", root, "--action", "rollback")["ok"]
        assert store.snapshot(root)[0] == before
    else:
        assert store.snapshot(root)[0]["project"]["params"]["span"] == 77


def test_a_file_that_somebody_reads_can_be_replaced(root):
    """Windows refuses to replace an open file; the reader is done in a moment."""
    segment = root/"segments/structure/arch.json"
    file = segment.open("rb")
    threading.Timer(0.3, file.close).start()
    assert run("project", "set", root, "/solids/part/depth", "14", "--segment", "arch")["changed"]
    assert json.loads(segment.read_text())["solids"]["part"]["depth"] == 14


def test_older_projects_ignore_the_new_files_too(root):
    (root/".cdcad/commit.lock").unlink(missing_ok=True)
    (root/".gitignore").write_text(".cdcad/cache/\n.cdcad/project.lock\nmine.txt\n")
    run("project", "info", root)
    lines = (root/".gitignore").read_text().splitlines()
    assert ".cdcad/commit.lock" in lines and "mine.txt" in lines and len(lines) == len(set(lines))
    (root/".cdcad/commit.lock").unlink()
    (root/".gitignore").write_text("only mine\n")
    run("project", "info", root)
    assert (root/".gitignore").read_text() == "only mine\n"


def test_edits_stay_quick_with_a_long_history(root):
    folder = root/".cdcad/history"
    folder.mkdir(exist_ok=True)
    for i in range(2000):
        (folder/f"20200101T{i:012d}Z-0123456789ab.json").write_text("{}")
    started = time.perf_counter()
    for span in range(61, 71):
        run("project", "set", root, "/params/span", span)
    assert (time.perf_counter() - started)/10 < 0.25


def test_no_database_is_loaded_for_work_alone(root):
    code = """
import sys, json
from cdcad.cli import main
main(['project', 'set', sys.argv[1], '/params/span', '71']); main(['project', 'info', sys.argv[1]])
sys.exit('sqlite3' in sys.modules)"""
    process = python(code, root)
    process.communicate(timeout=60)
    assert process.returncode == 0 and not (root/".cdcad/team.db").exists()
    assert json.loads((root/"project.json").read_text())["params"]["span"] == 71


def test_the_newest_edit_is_known_without_listing_the_history(root, monkeypatch):
    run("project", "set", root, "/params/span", "70")
    newest = store.history_ids(root)[-1]
    listed = []
    monkeypatch.setattr(store, "history_ids", lambda r, real=store.history_ids: listed.append(1) or real(r))
    assert store.snapshot(root)[1] == newest and not listed
    (root/".cdcad/commit.lock").write_bytes(b"\xff nonsense")  # damaged, or a project copied without it
    assert store.snapshot(root)[1] == newest and listed == [1]
    assert store.snapshot(root)[1] == newest and listed == [1]
