"""The local GUI: the page, the JSON API, and the refusals that keep other sites out."""
import base64
import json
import threading
import urllib.error
import urllib.request

import pytest

from cdcad import gui

RECIPE = {"version": 1, "params": {"w": 20, "d": 10, "h": 4},
          "solids": {"plate": {"op": "box", "size": ["=w", "=d", "=h"]}},
          "exports": [{"solid": "plate", "path": "plate.stl"}],
          "checks": [{"solid": "plate", "volume": {"approx": 800, "rel": 0.001}}]}


@pytest.fixture
def server():
    srv = gui.make_server(0)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv, port
    srv.shutdown()
    srv.server_close()


def request(port, method, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    req.add_header("Host", f"127.0.0.1:{port}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, res.read(), res.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


def test_the_page_is_served(server):
    _, port = server
    status, body, headers = request(port, "GET", "/")
    assert status == 200 and b"<title>CDCAD</title>" in body
    assert headers["Content-Type"].startswith("text/html")


def test_validate_lists_parameters(server):
    _, port = server
    status, body, _ = request(port, "POST", "/api/validate", {"recipe": json.dumps(RECIPE), "params": {}})
    data = json.loads(body)
    assert status == 200 and data["ok"]
    assert data["params"] == {"w": 20, "d": 10, "h": 4}
    assert data["exports"] == ["plate"]


def test_parameter_overrides_change_the_build(server):
    _, port = server
    unchecked = {**RECIPE, "checks": []}  # the volume check is for the default size only
    status, body, _ = request(port, "POST", "/api/build",
                              {"recipe": json.dumps(unchecked), "params": {"w": 40}, "base_dir": ""})
    data = json.loads(body)
    assert status == 200 and data["ok"]
    assert data["exports"][0]["volume"] == pytest.approx(40*10*4)
    assert data["exports"][0]["download"] == "/files/plate.stl"


def test_a_build_file_can_be_downloaded_and_other_files_cannot(server):
    _, port = server
    request(port, "POST", "/api/build", {"recipe": json.dumps(RECIPE)})
    status, body, headers = request(port, "GET", "/files/plate.stl")
    assert status == 200 and body[:5] and "attachment" in headers["Content-Disposition"]
    status, body, _ = request(port, "GET", "/files/../../secret.stl")
    assert status == 404


def test_render_returns_a_png(server):
    _, port = server
    status, body, _ = request(port, "POST", "/api/render",
                              {"recipe": json.dumps(RECIPE), "view": "iso", "size": 128})
    data = json.loads(body)
    assert status == 200
    assert base64.b64decode(data["png"])[:4] == b"\x89PNG"


def test_errors_are_reported_with_hints(server):
    _, port = server
    status, body, _ = request(port, "POST", "/api/validate", {"recipe": "{not json", "params": {}})
    data = json.loads(body)
    assert status == 400 and data["ok"] is False and "not valid JSON" in data["error"]


def test_failing_checks_are_reported(server):
    _, port = server
    bad = {**RECIPE, "checks": [{"solid": "plate", "volume": {"approx": 1, "rel": 0.01}}]}
    status, body, _ = request(port, "POST", "/api/build", {"recipe": json.dumps(bad)})
    data = json.loads(body)
    assert status == 400 and "Check failed" in data["error"]


def test_a_foreign_origin_is_refused(server):
    _, port = server
    status, body, _ = request(port, "POST", "/api/validate", {"recipe": json.dumps(RECIPE)},
                              headers={"Origin": "https://evil.example"})
    assert status == 403


def test_a_foreign_host_name_is_refused(server):
    _, port = server
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/examples")
    req.add_header("Host", "attacker.example")
    try:
        with urllib.request.urlopen(req) as res:
            status = res.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    assert status == 403


def test_posts_must_be_json(server):
    _, port = server
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/validate", data=b"{}", method="POST")
    req.add_header("Host", f"127.0.0.1:{port}")
    req.add_header("Content-Type", "text/plain")
    try:
        with urllib.request.urlopen(req) as res:
            status = res.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    assert status == 415


def test_examples_are_listed_and_loaded(server):
    _, port = server
    status, body, _ = request(port, "GET", "/api/examples")
    names = json.loads(body)["examples"]
    assert status == 200
    if names:
        status, body, _ = request(port, "GET", "/api/example?name=" + names[0])
        assert status == 200 and json.loads(body)["recipe"].strip().startswith("{")
    status, _, _ = request(port, "GET", "/api/example?name=../secret.json")
    assert status == 400


def test_the_api_describes_itself(server):
    _, port = server
    status, body, _ = request(port, "GET", "/api")
    data = json.loads(body)
    paths = {(e["method"], e["path"]) for e in data["endpoints"]}
    assert status == 200 and ("POST", "/api/build") in paths and ("GET", "/api/schema") in paths
    assert "check_failed" in data["errors"]


def test_the_schema_endpoint_matches_the_cli_schema(server):
    from cdcad.schema import recipe_schema
    _, port = server
    status, body, _ = request(port, "GET", "/api/schema")
    assert status == 200
    assert json.loads(body)["schema"] == json.loads(json.dumps(recipe_schema()))


def test_errors_carry_a_stable_code(server):
    _, port = server
    _, body, _ = request(port, "POST", "/api/validate", {"recipe": "{not json"})
    assert json.loads(body)["code"] == "invalid_json"
    bad = {**RECIPE, "checks": [{"solid": "plate", "volume": {"approx": 1, "rel": 0.01}}]}
    _, body, _ = request(port, "POST", "/api/build", {"recipe": json.dumps(bad)})
    assert json.loads(body)["code"] == "check_failed"
    _, body, _ = request(port, "POST", "/api/validate", {"recipe": json.dumps({"version": 1, "solids": {"a": {"op": "boxx"}}, "exports": []})})
    assert json.loads(body)["code"] in ("invalid_recipe", "cad_error")
