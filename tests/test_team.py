"""Claims, the queue and what an edit may change when several agents share a project."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

import cdcad as cad
from cdcad import project_store as store, team
from cdcad.cli import execute, parser

HERE = str(Path(__file__).resolve().parent.parent)


def run(*argv):
    return execute(parser().parse_args(["project", *map(str, argv)]))


def python(code, *argv, **more):
    env = {**os.environ, "PYTHONPATH": HERE + os.pathsep + os.environ.get("PYTHONPATH", "")}
    return subprocess.Popen([sys.executable, "-c", code, *map(str, argv)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **more)


@pytest.fixture
def root(tmp_path):
    run("init", tmp_path/"demo", "--template", "arch-demo")
    return tmp_path/"demo"


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        ahead = 0.0
    real = time.time
    monkeypatch.setattr(team.time, "time", lambda: real() + Clock.ahead)
    return Clock


def deepen(root, part, value, *more):
    return run("set", root, "/solids/part/note", json.dumps(str(value)), "--segment", part, *more)


def test_a_part_is_held_and_passed_on_in_order(root):
    one = run("claim", root, "arch", "--as", "one", "--for", "wider span")
    two, three = run("claim", root, "arch", "--as", "two"), run("claim", root, "arch", "--as", "three")
    assert one["granted"] and not two["granted"] and (two["position"], three["position"]) == (1, 2)
    assert "one (arch-1) holds arch for 'wider span'" in two["before_you"][0]
    assert deepen(root, "arch", 1, "--ticket", one["ticket"])["parts"] == ["arch"]
    for args in ((), ("--ticket", two["ticket"])):
        with pytest.raises(cad.CADError):
            deepen(root, "arch", 2, *args)
    assert run("release", root, "--ticket", one["ticket"])["next_in_line"] == [two["claim"]]
    with pytest.raises(cad.CADError, match="over: released"):
        deepen(root, "arch", 3, "--ticket", one["ticket"])
    got = run("wait", root, "--ticket", two["ticket"], "--wait", "0")
    assert got["granted"] and got["changed_while_waiting"] == [{"who": "one", "action": "set", "parts": ["arch"]}]
    assert not run("wait", root, "--ticket", three["ticket"], "--wait", "0")["granted"]
    run("release", root, "--ticket", two["ticket"])
    assert run("wait", root, "--ticket", three["ticket"], "--wait", "0")["granted"]


def test_other_parts_never_wait(root):
    a, b = run("claim", root, "arch"), run("claim", root, "base", "brace")
    assert a["granted"] and b["granted"]
    assert deepen(root, "arch", 1, "--ticket", a["ticket"])["affected"] == ["demo"]
    assert deepen(root, "brace", 1, "--ticket", b["ticket"])["changed"]
    assert deepen(root, "panel", 1)["changed"]  # nobody holds it, so no ticket is needed
    moved = run("set", root, "/solids/part/thickness", "6", "--segment", "base", "--ticket", b["ticket"])
    assert moved["parts"] == ["base"] and set(moved["affected"]) == {"arch", "demo"}  # arch stands on base; its holder is not in the way


def test_shared_values_need_the_parts_that_use_them(root):
    mine, other = run("claim", root, "base"), run("claim", root, "arch", "--as", "builder")
    with pytest.raises(cad.CADError, match="builder .arch-2. holds arch") as refused:
        run("set", root, "/params/span", "70", "--ticket", mine["ticket"])
    assert "claim them together" in refused.value.hint and "base arch" in refused.value.hint
    assert store.snapshot(root)[0]["project"]["params"]["span"] == 60
    assert run("set", root, "/params/span", "70", "--ticket", other["ticket"])["parts"] == ["arch"]
    assert run("set", root, "/params/unused", "5")["parts"] == []
    with pytest.raises(cad.CADError, match="holds"):
        run("layer", root, "structure", "--enabled", "false")
    with pytest.raises(cad.CADError, match="holds"):
        run("remove", root, "arch", "--cascade")


def test_assemblies_and_new_names_are_objects_too(root):
    parts = run("claim", root, "arch", "brace")
    assert run("stitch", root, "pair", "--members", "arch", "brace")["parts"] == ["pair"] and parts["granted"]
    lid = run("claim", root, "lid", "--as", "one")
    assert lid["granted"] and lid["new"] == ["lid"] and not run("claim", root, "LID")["granted"]
    box = '{"op":"box","size":[1,2,3]}'
    with pytest.raises(cad.CADError, match="one .* holds lid"):
        run("put", root, "Lid", "--spec", box)
    assert run("put", root, "lid", "--spec", box, "--ticket", lid["ticket"])["parts"] == ["lid"]
    with pytest.raises(cad.CADError, match="Invalid name"):
        run("claim", root, "../x")


def test_the_whole_project(root):
    part = run("claim", root, "arch")
    everything = run("claim", root, "--all")
    assert not everything["granted"] and not run("claim", root, "base")["granted"]  # behind the one who wants all
    run("release", root, "--ticket", part["ticket"])
    assert run("wait", root, "--ticket", everything["ticket"], "--wait", "0")["parts"] == ["everything"]
    assert run("set", root, "/params/depth", "13", "--ticket", everything["ticket"])["changed"]
    for wrong in ((), ("--all", "arch")):
        with pytest.raises(cad.CADError, match="Name the parts"):
            run("claim", root, *wrong)


def test_several_parts_are_given_together_and_a_ticket_grows_only_into_free_ones(root):
    a = run("claim", root, "arch")
    both = run("claim", root, "base", "arch")
    assert not both["granted"]
    late = run("claim", root, "base")
    assert not late["granted"]  # base is free, but someone before has asked for it
    with pytest.raises(cad.CADError, match="Cannot add to arch-1") as refused:
        run("claim", root, "base", "--ticket", a["ticket"])
    assert "arch base" in refused.value.hint
    assert run("claim", root, "panel", "--ticket", a["ticket"])["parts"] == ["arch", "panel"]
    run("release", root, "--ticket", a["ticket"])
    assert run("wait", root, "--ticket", both["ticket"], "--wait", "0")["granted"]


def test_a_claim_nobody_uses(root, clock):
    lost = run("claim", root, "arch", "--as", "sleepy", "--lease", "1m")
    clock.ahead += 120
    assert deepen(root, "arch", 1, "--ticket", lost["ticket"])["changed"]  # late, but nobody was waiting
    waiting = run("claim", root, "arch")
    assert not waiting["granted"]
    clock.ahead += 120
    assert run("wait", root, "--ticket", waiting["ticket"], "--wait", "0")["granted"]
    with pytest.raises(cad.CADError, match="over: unused for longer than its lease, and others were waiting"):
        deepen(root, "arch", 2, "--ticket", lost["ticket"])


def test_an_edit_by_someone_else_ends_an_unused_claim(root, clock):
    lost = run("claim", root, "arch", "--lease", "1m")
    with pytest.raises(cad.CADError):
        deepen(root, "arch", 1)
    clock.ahead += 61
    assert deepen(root, "arch", 1)["changed"]
    with pytest.raises(cad.CADError, match="somebody else edited"):
        deepen(root, "arch", 2, "--ticket", lost["ticket"])


def test_who_vanishes_from_the_queue_does_not_hold_it_up(root, clock):
    holder, gone, alive = (run("claim", root, "arch") for _ in range(3))
    run("release", root, "--ticket", holder["ticket"])  # now it is the turn of someone who is gone
    assert not run("wait", root, "--ticket", alive["ticket"], "--wait", "0")["granted"]
    clock.ahead += 125
    assert run("wait", root, "--ticket", alive["ticket"], "--wait", "0")["granted"]
    with pytest.raises(cad.CADError, match="did not answer"):
        run("wait", root, "--ticket", gone["ticket"], "--wait", "0")
    quiet = run("claim", root, "arch")
    clock.ahead += 6*60
    run("status", root)
    with pytest.raises(cad.CADError, match="left the queue"):
        run("wait", root, "--ticket", quiet["ticket"], "--wait", "0")


def test_a_clock_that_is_set_back(root, clock):
    run("claim", root, "arch", "--lease", "2m")
    clock.ahead -= 7200
    waiting = run("claim", root, "arch")
    assert not waiting["granted"]
    clock.ahead += 60
    assert not run("wait", root, "--ticket", waiting["ticket"], "--wait", "0")["granted"]
    clock.ahead += 70
    assert run("wait", root, "--ticket", waiting["ticket"], "--wait", "0")["granted"]


def test_status_tells_who_and_what(root):
    assert run("status", root)["team"] is False and not team.active(root)
    a = run("claim", root, "arch", "--as", "one", "--for", "legs")
    run("claim", root, "arch", "--as", "two")
    shown = run("status", root)
    assert shown["held"][0] | {} == {"claim": a["claim"], "who": "one", "parts": ["arch"], "for": "legs", "last_active": "0 s ago", "lease_left": "15 min"}
    assert shown["queue"][0]["who"] == "two" and shown["free"] == ["base", "brace", "panel", "demo"] and "note" not in shown
    file = root/"segments/foundation/base.json"
    file.write_text(file.read_text().replace("110", "111"))
    assert "outside the log" in run("status", root)["note"]
    entry = deepen(root, "brace", 1, "--as", "three") and run("history", root)["entries"][0]
    assert entry["by"] == "three" and entry["parts"] == ["brace"] and "note" not in run("status", root)


def test_tickets_that_are_not(root):
    with pytest.raises(cad.CADError, match="No ticket"):
        deepen(root, "arch", 1, "--ticket", "arch-1")
    assert not team.active(root)
    run("claim", root, "arch")
    with pytest.raises(cad.CADError, match="No ticket"):
        deepen(root, "arch", 1, "--ticket", "arch-11")
    for wrong in ("soon", "1s", "9999h"):
        with pytest.raises(cad.CADError):
            run("claim", root, "base", "--lease", wrong)


def test_another_computer_and_a_damaged_database(root, monkeypatch):
    held = run("claim", root, "arch")
    monkeypatch.setattr(team, "_computer", lambda: "linux/elsewhere")
    with pytest.raises(cad.CADError, match="from another system") as refused:
        run("status", root)
    assert "WSL" in refused.value.hint
    monkeypatch.undo()
    run("release", root, "--ticket", held["ticket"])
    monkeypatch.setattr(team, "_computer", lambda: "linux/elsewhere")
    assert run("status", root)["held"] == []  # nobody at work: the folder has simply moved
    for file in (root/".cdcad").glob("team.db*"):
        file.unlink()
    (root/".cdcad/team.db").write_bytes(b"nonsense"*200)
    with pytest.raises(cad.CADError, match="damaged"):
        deepen(root, "arch", 1)


WORK = """
import sys, time, os
from pathlib import Path
from cdcad.cli import execute, parser
P = parser()
run = lambda *a: execute(P.parse_args(["project", *map(str, a)]))
root, part, me, rounds = Path(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4])
inside = root/"build"/("inside-"+part)
for i in range(rounds):
    t = run("claim", root, part, "--as", me, "--wait", "60")
    assert t["granted"], t
    os.close(os.open(inside, os.O_CREAT | os.O_EXCL))  # fails when two are inside
    for k in range(2):
        note = run("set", root, "/solids/part/note", '"%s %d %d"' % (me, i, k), "--segment", part, "--ticket", t["ticket"])
        assert note["ok"]
        time.sleep(0.005)
    inside.unlink()
    run("release", root, "--ticket", t["ticket"])
"""


@pytest.mark.parametrize("same", [True, False])
def test_eight_agents(root, same):
    for i in range(8):
        run("put", root, f"p{i}", "--spec", '{"op":"box","size":[1,2,3]}')
    before = len(store.history_ids(root))
    agents = [python(WORK, root, "p0" if same else f"p{i}", f"agent{i}", 3) for i in range(8)]
    results = [(a.communicate(timeout=100)[1], a.returncode) for a in agents]
    assert [r for r in results if r[1]] == []
    assert len(store.history_ids(root)) - before == 48
    log = run_log(root)
    order = [e["claim"] for e in log if e["kind"] == "claimed"]
    assert len(order) == 24 and len(set(order)) == 24
    if same:
        assert order == sorted(order, key=lambda t: int(t.split("-")[1]))  # first come, first served


def run_log(root):
    with team.opened(root) as t:
        return team.events(t)


def test_claims_in_opposite_order_do_not_block_each_other(root):
    code = WORK.replace('"claim", root, part,', '"claim", root, *part.split(","),').replace('"inside-"+part', '"inside"').replace('"--segment", part', '"--segment", part.split(",")[0]')
    agents = [python(code, root, parts, "x", 5) for parts in ("arch,base", "base,arch", "arch,base,brace")]
    assert [(a.communicate(timeout=60)[1], a.returncode) for a in agents] == [("", 0)]*3


def test_a_waiter_is_served_soon_after_a_release_or_a_killed_holder(root):
    held = run("claim", root, "arch")
    code = "import sys, time\nfrom cdcad import team\nt = team.claim(sys.argv[1], ['arch'], wait=30)\nprint(t['granted'], time.time())"
    waiter = python(code, root)
    while not run("status", root)["queue"]:
        time.sleep(0.02)
    time.sleep(0.5)
    released = time.time()
    run("release", root, "--ticket", held["ticket"])
    granted, when = waiter.communicate(timeout=30)[0].split()
    assert granted == "True" and float(when) - released < 1.5


@pytest.mark.parametrize("mode", ["serve", "mcp"])
def test_one_server_for_a_waiter_and_a_holder(root, mode):
    """Subagents can share a server; a wait must not keep the holder from releasing."""
    process = python("import sys; from cdcad.cli import main; sys.exit(main([sys.argv[1]]))", mode, stdin=subprocess.PIPE)

    def ask(*argv):
        argv = ["project", *map(str, argv)]
        message = {"id": 1, "args": argv} if mode == "serve" else {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "cdcad_cli", "arguments": {"args": argv}}}
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()
        answer = json.loads(process.stdout.readline())
        return answer["result"] if mode == "serve" else json.loads(answer["result"]["content"][0]["text"])
    held = ask("claim", root, "arch")
    started = time.monotonic()
    waiting = ask("claim", root, "arch", "--wait", "30")
    again = ask("wait", root, "--ticket", waiting["ticket"], "--wait", "30")
    assert time.monotonic() - started < 5 and not again["granted"] and again["retry_after"]
    ask("release", root, "--ticket", held["ticket"])
    assert ask("wait", root, "--ticket", waiting["ticket"])["granted"]
    process.stdin.close()
    process.wait(timeout=20)


def test_a_command_killed_after_its_write_is_noticed(root):
    run("claim", root, "base")
    code = """
import os, sys
from cdcad import team
team.Gate.record = lambda *a, **k: os._exit(9)
from cdcad.cli import main
main(["project", "set", sys.argv[1], "/solids/part/note", '"x"', "--segment", "arch"])"""
    process = python(code, root)
    assert process.wait(timeout=60) == 9
    assert "outside the log" in run("status", root)["note"]
    assert deepen(root, "arch", 2)["changed"] and "note" not in run("status", root)


def test_nobody_sees_the_ticket_of_another(root):
    one = run("claim", root, "arch", "--as", "one")
    two = run("claim", root, "arch", "--as", "two")
    seen = [json.dumps(two), json.dumps(run("status", root)), json.dumps(run("watch", root, "--since", 0, "--wait", 0))]
    for wrong in ((), ("--ticket", two["ticket"]), ("--ticket", one["claim"]), ("--ticket", one["ticket"][:-1])):
        with pytest.raises(cad.CADError) as refused:
            deepen(root, "arch", 1, *wrong)
        seen.append(f"{refused.value} {refused.value.hint}")
    seen.append(json.dumps(run("release", root, "--ticket", two["ticket"])))
    assert not any(one["ticket"] in text for text in seen) and one["claim"] == "arch-1" and one["ticket"].startswith("arch-1-")


def test_a_person_can_end_a_stuck_claim(root):
    held = run("claim", root, "arch", "--as", "stuck")
    with pytest.raises(cad.CADError, match="Ending it stops"):
        run("release", root, "--claim", held["claim"])
    assert run("release", root, "--claim", held["claim"], "--force")["released"]
    with pytest.raises(cad.CADError, match="ended by someone else"):
        deepen(root, "arch", 1, "--ticket", held["ticket"])
    with pytest.raises(cad.CADError):
        run("release", root)


def test_the_whole_project_means_every_edit(root):
    everything = run("claim", root, "--all")
    for edit in (("set", "/params/unused", "5"), ("layer", "extra")):
        with pytest.raises(cad.CADError, match="holds the whole project"):
            run(edit[0], root, *edit[1:])
        assert run(edit[0], root, *edit[1:], "--ticket", everything["ticket"])["changed"]


def test_waiting_with_a_granted_ticket_renews_it(root, clock):
    held = run("claim", root, "arch", "--lease", "10m")
    clock.ahead += 500
    assert run("wait", root, "--ticket", held["ticket"], "--wait", 0)["granted"]
    clock.ahead += 500
    assert not run("claim", root, "arch")["granted"]
