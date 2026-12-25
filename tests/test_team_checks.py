"""Live mode: events, news, checks tied to versions, and edits to the geometry of parts."""
import json
import threading
import time

import pytest
import trimesh

import cdcad as cad
from cdcad import project_store as store, team, verify
from test_team import deepen, python, run


@pytest.fixture
def root(tmp_path):
    root = tmp_path/"box"
    run("init", root)
    run("put", root, "box", "--spec", '{"op":"box","size":[40,30,20]}')
    run("put", root, "lid", "--spec", '{"op":"box","size":[40,30,3]}', "--translate", 0, 0, 11.7)
    run("stitch", root, "both", "--members", "box", "lid", "--mode", "combine")
    return root


def write(root, name, spec):
    (root/"specs").mkdir(exist_ok=True)
    (root/"specs"/f"{name}.json").write_text(json.dumps(spec))


def states(root):
    return {n: e["check"] for n, e in run("status", root)["checks"].items()}


def test_a_result_counts_only_for_what_was_checked(root):
    write(root, "box", {"size": [40, 30, 20]})
    assert not run("ready", root)["ready"]
    assert run("verify", root)["passed"] == 1 and states(root)["box"] == "pass"
    run("set", root, "/solids/part/size/0", 41, "--segment", "box")
    assert states(root)["box"] == "stale" == states(root)["box"] and states(root)["lid"] == "not checked"
    failed = run("verify", root)
    assert not failed["ok"] and failed["results"][0]["problems"][0]["measured"] == 41 and states(root)["box"] == "fail"
    write(root, "box", {"size": [41, 30, 20]})
    assert states(root)["box"] == "stale"  # another spec is another question
    run("verify", root)
    write(root, "box", {"size": [41, 30, 20], "tolerance": 50})
    assert states(root)["box"] == "stale"


def test_a_scan_in_a_spec_is_part_of_it(root):
    trimesh.creation.box((40, 30, 20)).export(root/"assets/ref.stl")
    write(root, "box", {"matches": {"file": "../assets/ref.stl", "within": 0.1}})
    assert run("verify", root)["ok"]
    trimesh.creation.box((44, 30, 20)).export(root/"assets/ref.stl")
    assert states(root)["box"] == "stale" and not run("verify", root)["ok"]


def test_ready_needs_everything_and_one_fail_is_enough(root):
    write(root, "box", {"size": [40, 30, 20]})
    write(root, "both", {"clearances": [{"between": ["box", "lid"], "gap": [0.15, 0.25]}], "no_collisions": True})
    assert run("verify", root)["passed"] == 2
    answer = run("ready", root)
    assert not answer["ok"] and list(answer["open"]) == ["lid"] and "no specs/lid.json" in answer["open"]["lid"]["note"]
    seen = run("build", root, "--segment", "lid")["outputs"][0]["version"]
    assert run("report", root, "lid", "--result", "pass", "--version", seen, "--as", "ann")["now"]["check"] == "pass"
    assert run("ready", root)["ready"]
    run("report", root, "lid", "--result", "fail", "--note", "too thin", "--version", verify.Project(root).version("lid"), "--as", "bob")
    assert run("ready", root)["open"]["lid"] | {"version": 0} == {"version": 0, "check": "fail", "by": ["bob"], "note": "too thin"}
    run("report", root, "lid", "--result", "pass", "--version", verify.Project(root).version("lid"), "--as", "bob")
    assert run("ready", root)["ready"]
    run("report", root, "box", "--result", "pass", "--version", verify.Project(root).version("box"), "--as", "ann")
    run("set", root, "/solids/part/size/0", 41, "--segment", "box")
    run("report", root, "box", "--result", "pass", "--version", verify.Project(root).version("box"), "--as", "ann")  # an opinion does not replace the written spec
    assert run("ready", root)["open"]["box"]["check"] == "stale"
    late = run("report", root, "lid", "--result", "pass", "--version", "0123456789ab", "--as", "bob")
    assert "stale already" in late["note"] and late["now"]["check"] == "pass"  # ann's still stands


def test_parts_that_pass_alone_but_collide(root):
    write(root, "both", {"clearances": [{"between": ["box", "lid"], "gap": {"min": 0.1}}], "no_collisions": True})
    assert run("verify", root, "both")["ok"]
    run("place", root, "lid", "--translate", 0, 0, 11)
    line = run("verify", root, "both")["results"][0]
    assert line["result"] == "fail" and [p["check"] for p in line["problems"]] == ["gap box to lid", "box and lid apart"]
    assert line["problems"][0]["overlap_volume"] == pytest.approx(40*30*0.5, rel=1e-3) and line["problems"][0]["at"] == pytest.approx([0, 0, 9.75])
    write(root, "both", {"no_collisions": {"except": [["lid", "box"]]}})
    assert run("verify", root, "both")["ok"]
    for wrong in ({"clearances": [{"between": ["box", "lit"], "gap": 1}]}, {"clearances": [{"between": ["box"], "gap": 1}]}, {"no_collisions": 5}):
        write(root, "both", wrong)
        assert run("verify", root, "both")["failed"] == 1
    write(root, "box", {"no_collisions": True})
    assert "single one" in run("verify", root, "box")["results"][0]["problems"][0]["why"]


def test_touching_is_no_collision_and_gap_zero(root):
    run("place", root, "lid", "--translate", 0, 0, 11.5)
    write(root, "both", {"clearances": [{"between": ["box", "lid"], "gap": {"max": 0.01}}], "no_collisions": True})
    assert run("verify", root, "both")["ok"]


def test_specs_made_from_the_parts(root):
    assert run("verify", root, "box", "both", "--make")["written"] == ["specs/box.json", "specs/both.json"]
    assert run("verify", root)["ok"]
    with pytest.raises(cad.CADError, match="exists"):
        run("verify", root, "box", "--make")
    with pytest.raises(cad.CADError, match="No spec for lid"):
        run("verify", root, "lid")
    run("place", root, "lid", "--translate", 0, 0, 11)
    run("verify", root, "both", "--make", "--force")
    assert json.loads((root/"specs/both.json").read_text())["no_collisions"] == {"except": [["box", "lid"]]}


def test_versions_do_not_depend_on_the_installation(root, monkeypatch):
    from cdcad import engine
    before = verify.Project(root).version("both")
    monkeypatch.setattr(engine, "geometry_cache_salt", lambda: "another version")
    monkeypatch.setattr(engine.brep, "available", lambda: "another kernel")
    assert verify.Project(root).version("both") == before
    run("place", root, "lid", "--translate", 0, 0, 12)
    assert verify.Project(root).version("both") != before


def test_watching(root):
    since = run("watch", root, "--wait", 0)["last_event"]
    run("set", root, "/solids/part/size/0", 41, "--segment", "box", "--as", "ann")
    got = run("watch", root, "--since", since)
    assert [(e["who"], e["parts"], e["affected"]) for e in got["events"]] == [("ann", ["box"], ["both"])]
    assert set(got["parts"]) == {"box", "both"} and got["parts"]["box"]["version"] == verify.Project(root).version("box")
    assert run("watch", root, "--since", got["last_event"], "--wait", 0)["events"] == []
    assert run("watch", root, "--since", since, "--part", "lid", "--wait", 0)["events"] == []
    assert len(run("watch", root, "--since", since, "--part", "both", "--wait", 0)["events"]) == 1
    with pytest.raises(cad.CADError, match="only"):
        run("watch", root, "--since", 999)


def test_a_watcher_hears_of_an_edit_at_once(root):
    run("watch", root, "--wait", 0)
    threading.Timer(0.6, lambda: deepen(root, "box", 1, "--as", "ann")).start()
    started = time.monotonic()
    got = run("watch", root, "--wait", 20)
    assert got["events"][0]["who"] == "ann" and 0.3 < time.monotonic() - started < 5


def test_a_checker_without_a_model_tells_the_editor(root):
    write(root, "box", {"size": [40, 30, 20]})
    ticket = run("claim", root, "box", "--as", "ann")["ticket"]
    checker = python("import sys, json; from cdcad.cli import main; sys.exit(main(['project', 'watch', sys.argv[1], '--check', '--wait', '60']))", root)

    def until(state):
        end = time.monotonic() + 20
        while states(root)["box"] != state:
            assert time.monotonic() < end
            time.sleep(0.05)
    until("pass")
    run("set", root, "/solids/part/size/0", 41, "--segment", "box", "--ticket", ticket)
    until("fail")
    told = run("set", root, "/solids/part/size/0", 40, "--segment", "box", "--ticket", ticket)
    assert told["news"][0]["result"] == "fail" and "wanted" in told["news"][0]["note"]
    until("pass")
    checker.kill()
    checker.wait()
    run("set", root, "/solids/part/size/0", 40.2, "--segment", "box", "--ticket", ticket)
    report = run("watch", root, "--check", "--wait", 0)
    assert not report["ok"] and report["checks_run"] == 1 and list(report["failing"]) == ["box"]
    assert run("set", root, "/solids/part/size/0", 40, "--segment", "box", "--ticket", ticket)["news"]
    assert "news" not in run("set", root, "/solids/part/size/0", 40.5, "--segment", "box", "--ticket", ticket)


def test_undo_one_part_and_leave_the_work_of_others(root):
    run("set", root, "/solids/part/size/0", 41, "--segment", "box")
    run("set", root, "/solids/part/size/0", 39, "--segment", "lid")
    run("restore", root, "last", "--part", "box")
    state = store.snapshot(root)[0]["segments"]
    assert state["box"]["solids"]["part"]["size"][0] == 40 and state["lid"]["solids"]["part"]["size"][0] == 39
    first = store.history_ids(root)[3]
    run("restore", root, first, "--part", "lid", "--part", "both")
    assert store.snapshot(root)[0]["segments"]["lid"]["solids"]["part"]["size"][0] == 40
    with pytest.raises(cad.CADError, match="Unknown part"):
        run("restore", root, "last", "--part", "lit")
    with pytest.raises(cad.CADError, match="did not exist then"):
        run("restore", root, store.history_ids(root)[0], "--part", "box")


def test_a_mesh_file_as_a_part(root, tmp_path):
    body = trimesh.creation.box((60, 40, 10))
    drill = trimesh.creation.cylinder(3, 40, sections=64).apply_translation((20, 10, 0))
    trimesh.boolean.difference([body, drill], engine="manifold").export(tmp_path/"plate.stl")
    run("put", root, "plate", "--file", tmp_path/"plate.stl", "--translate", 0, 0, 50)
    (tmp_path/"plate.stl").unlink()  # the project has its own copy
    found = run("features", root, "plate")
    assert [f["name"] for f in found["features"]] == ["hole1"] and found["features"][0]["diameter"] == pytest.approx(6, abs=0.01)
    done = run("modify", root, "plate", "--edit", "hole1 diameter=8", "--edit", "add boss on=top at=15,20 diameter=12 height=5")
    assert done["extents"] == pytest.approx([60, 40, 15], abs=1e-3) and done["steps"] == ["edit1"]
    again = run("modify", root, "plate", "--edit", "hole1 diameter=9", "--stretch", "x", 0, 10)
    assert again["steps"] == ["edit2", "edit3"] and again["extents"][0] == pytest.approx(70, abs=1e-3)
    run("set", root, "/solids/edit1/edits/1/height", 7, "--segment", "plate")
    assert run("features", root, "plate")["extents"][2] == pytest.approx(17, abs=1e-3)
    before = store.snapshot(root)
    with pytest.raises(cad.CADError):
        run("modify", root, "plate", "--edit", "hole7 diameter=8")
    assert store.snapshot(root) == before
    assert run("modify", root, "box", "--edit", 'add shape on=top at=center text="A1" letter=6 depth=0.5')["changed"]  # any part, not only files
    for wrong in (("both", "--edit", "hole1 diameter=8"), ("box",)):
        with pytest.raises(cad.CADError):
            run("modify", root, *wrong)
    broken = tmp_path/"broken.stl"
    broken.write_bytes(b"solid nothing")
    with pytest.raises(cad.CADError):
        run("put", root, "broken", "--file", broken)


def test_an_edit_that_someone_overtook_is_not_written(root, monkeypatch):
    from cdcad import project_parts
    real = project_parts.mutate

    def late(*args):
        monkeypatch.setattr(project_parts, "mutate", real)
        run("set", root, "/solids/part/size/0", 50, "--segment", "box")
        return real(*args)
    monkeypatch.setattr(project_parts, "mutate", late)
    with pytest.raises(cad.CADError, match="changed by someone else"):
        run("modify", root, "box", "--edit", "top offset=2")
    assert store.snapshot(root)[0]["segments"]["box"]["solids"]["part"]["size"][0] == 50


def test_modify_in_inches(tmp_path):
    run("init", tmp_path/"inch", "--units", "in")
    run("put", tmp_path/"inch", "block", "--spec", '{"op":"box","size":[2,1,1]}')
    done = run("modify", tmp_path/"inch", "block", "--edit", "add hole on=top at=1.5,0.8 diameter=1/4in through", "--edit", "right offset=0.5", "--stretch", "y", 0, "25.4mm")
    assert done["extents"] == pytest.approx([2.5, 2, 1], abs=1e-4)
    hole = run("features", tmp_path/"inch", "block")["features"][0]
    assert hole["diameter"] == pytest.approx(0.25, abs=1e-3)


def test_a_held_part_cannot_be_modified(root):
    run("claim", root, "box", "--as", "ann")
    with pytest.raises(cad.CADError, match="ann .* holds box"):
        run("modify", root, "box", "--edit", "top offset=2")


def test_check_between_the_parts_of_a_file(tmp_path, capsys):
    from cdcad.cli import main
    a, b = trimesh.creation.box((10, 10, 10)), trimesh.creation.box((10, 10, 10)).apply_translation((10.4, 0, 0))
    from cdcad.mesh import export_bytes
    (tmp_path/"two.3mf").write_bytes(export_bytes(trimesh.util.concatenate([a, b]), tmp_path/"two.3mf", parts=[("a", a), ("b", b)]))
    (tmp_path/"s.json").write_text('{"clearances": [{"between": ["a", "b"], "gap": 0.4}], "no_collisions": true}')
    assert main(["check", str(tmp_path/"two.3mf"), str(tmp_path/"s.json")]) == 0
    capsys.readouterr()
    a.export(tmp_path/"one.stl")
    assert main(["check", str(tmp_path/"one.stl"), str(tmp_path/"s.json")]) == 2


def test_the_mcp_tool(root):
    from cdcad.cli import execute, parser
    from cdcad.mcp import TOOLS, Server
    server = Server(parser(), execute)
    ask = lambda action, **more: json.loads(server.call("cdcad_project", {"action": action, "directory": str(root), **more})[0]["text"])
    assert "cdcad_project" in {t["name"] for t in TOOLS}
    ticket = ask("claim", parts=["box"], **{"as": "ann", "for": "a hole"})["ticket"]
    assert ask("status")["held"][0]["for"] == "a hole" and not ask("claim", parts=["box", "lid"])["granted"]
    done = ask("modify", parts=["box"], edits=["add hole on=top at=10,10 diameter=4 through"], ticket=ticket)
    assert done["parts"] == ["box"] and ask("features", parts=["box"])["features"][0]["kind"] == "hole"
    assert ask("verify", parts=["box"], make=True)["ok"] and ask("verify")["ok"]
    assert ask("report", parts=["lid"], result="pass", version=ask("status")["checks"]["lid"]["version"], **{"as": "bob"})["ok"]
    assert list(ask("ready")["open"]) == ["both"] and ask("watch", since=1, parts=["box"])["events"]
    assert ask("release", ticket=ticket)["released"]
    with pytest.raises(cad.CADError, match="one part"):
        ask("modify", parts=["box", "lid"])


def test_a_report_says_who_and_about_what(root):
    version = run("status", root)["parts"] and verify.Project(root).version("lid")
    for missing in (("--as", "bob"), ("--version", version)):
        with pytest.raises(SystemExit):
            run("report", root, "lid", "--result", "pass", *missing)


def test_a_late_result_does_not_push_out_the_current_one(root):
    old = verify.Project(root).version("lid")
    run("set", root, "/solids/part/size/2", 2, "--segment", "lid")
    new = verify.Project(root).version("lid")
    run("report", root, "lid", "--result", "pass", "--version", new, "--as", "ann")
    run("report", root, "lid", "--result", "fail", "--note", "thin", "--version", new, "--as", "bob")
    run("report", root, "lid", "--result", "pass", "--version", old, "--as", "bob")
    assert states(root)["lid"] == "fail"
    run("set", root, "/solids/part/size/2", 3, "--segment", "lid")
    assert states(root)["lid"] == "pass"  # as it was then, and as bob found it


def test_a_slow_check_of_an_old_version(root, monkeypatch):
    write(root, "box", {"size": [40, 30, 20]})
    real, inside = verify.store, []

    def late(*args, **kw):
        if not inside:
            inside.append(1)
            args[0].db.execute("commit")
            run("set", root, "/solids/part/size/0", 41, "--segment", "box")
            assert run("verify", root)["failed"] == 1
            args[0].db.execute("begin immediate")
        return real(*args, **kw)
    monkeypatch.setattr(verify, "store", late)
    assert run("verify", root)["passed"] == 1
    assert states(root)["box"] == "fail"


def test_one_broken_part_does_not_hide_the_others(root, tmp_path):
    trimesh.creation.box((5, 5, 5)).export(tmp_path/"c.stl")
    run("put", root, "cube", "--file", tmp_path/"c.stl")
    for name, spec in (("cube", {"pieces": 1}), ("box", {"size": [40, 30, 20]}), ("lid", {"clearances": 5}), ("both", {"no_collisions": {}})):
        write(root, name, spec)
    assert run("verify", root)["passed"] == 3 and states(root)["lid"] == "fail"
    next((root/"assets").glob("cube-*")).unlink()
    results = {r["part"]: r["result"] for r in run("verify", root)["results"]}
    assert results == {"box": "pass", "lid": "fail", "both": "pass", "cube": "fail"}
    shown = run("status", root)["checks"]
    assert shown["box"]["check"] == "pass" and "not found" in shown["cube"]["note"] and shown["cube"]["check"] == "fail"
    assert set(run("ready", root)["open"]) == {"lid", "cube"} and not run("watch", root, "--check", "--wait", 0)["ok"]


def test_modify_respects_the_revision(root, monkeypatch):
    from cdcad import project_parts
    now = run("info", root)["revision"]
    real = project_parts.mutate

    def late(*args):
        monkeypatch.setattr(project_parts, "mutate", real)
        run("set", root, "/solids/part/size/0", 39, "--segment", "lid")
        return real(*args)
    monkeypatch.setattr(project_parts, "mutate", late)
    with pytest.raises(cad.CADError, match="Revision conflict"):
        run("modify", root, "box", "--edit", "top offset=2", "--if-revision", now)
