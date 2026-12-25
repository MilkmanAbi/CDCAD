"""A local browser front end for CDCAD: write or open a recipe, set its parameters, validate,
build and preview it.

``cdcad gui`` serves one page on 127.0.0.1. The page calls a small JSON API, which uses the
same functions as the command line (resolve, validate, build, render), so the numbers match
``cdcad build`` and ``cdcad render``. Nothing leaves the machine. The standard library only.

Requests are accepted only from this page: the Host header must name the local address, and any
Origin header must match it, which stops other websites from driving the API through the browser.
"""
import base64
import json
import mimetypes
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ._common import CADError, json_bytes

EXAMPLES = Path(__file__).resolve().parent.parent/"examples"
MAX_BODY = 2_000_000


def error_code(exc):
    """A stable, machine-readable name for a failure, so a client can branch on it."""
    message = str(exc)
    if message.startswith("The recipe is not valid JSON") or message.startswith("The request body is not JSON"):
        return "invalid_json"
    if message.startswith("Check failed"):
        return "check_failed"
    if message.startswith("Schema at"):
        return "invalid_recipe"
    if message.startswith("Output exists"):
        return "output_exists"
    if message.startswith("Source folder not found"):
        return "source_folder_missing"
    return "cad_error"


def _resolve(recipe_text, params=None):
    """(resolved recipe, resolution info) of recipe text, with parameter values overridden."""
    from .graph import validate_graph
    from .recipe import resolve_details
    from .units import is_size
    if not isinstance(recipe_text, str) or not recipe_text.strip():
        raise CADError("The recipe is empty", hint="write a recipe, or open an example")
    try:
        raw = json.loads(recipe_text)
    except json.JSONDecodeError as exc:
        raise CADError(f"The recipe is not valid JSON: {exc.msg} at line {exc.lineno}, column {exc.colno}")
    overrides = {}
    for name, value in (params or {}).items():
        if not is_size(value) and (not isinstance(value, (int, float)) or isinstance(value, bool)):
            raise CADError(f"Parameter {name} must be a number or a size such as 3/8in")
        overrides[name] = value
    recipe, info = resolve_details(raw, overrides or None)
    validate_graph(recipe)
    return recipe, info


def _base(base_dir):
    """Folder that recipe source paths are read from: the one given, else the current folder."""
    path = Path(base_dir).expanduser() if base_dir else Path.cwd()
    if not path.is_dir():
        raise CADError(f"Source folder not found: {path}", hint="give the folder that holds the recipe's files")
    return path.resolve()


def api_validate(body):
    from .build import recipe_warnings
    recipe, info = _resolve(body.get("recipe"), body.get("params"))
    return {"ok": True, "warnings": recipe_warnings(recipe, info),
            "params": recipe.get("params", {}),
            "exports": [e["solid"] for e in recipe.get("exports", [])],
            "note": "Valid; geometry, files and checks are evaluated by build."}


def api_build(body, state):
    from .build import build, recipe_warnings
    recipe, info = _resolve(body.get("recipe"), body.get("params"))
    folder = Path(tempfile.mkdtemp(prefix="cdcad-gui-"))
    result = build(recipe, _base(body.get("base_dir")), folder, force=True,
                   warnings=recipe_warnings(recipe, info))
    state["folder"] = folder
    state["files"] = {Path(e["path"]).name for e in result["exports"]}
    for export in result["exports"]:
        export["download"] = "/files/" + Path(export["path"]).name
    return result


def api_render(body):
    from .engine import Engine
    from .render import render_png
    from ._common import UNITS
    recipe, _ = _resolve(body.get("recipe"), body.get("params"))
    names = [e["solid"] for e in recipe["exports"]]
    name = body.get("solid") or (names[0] if names else None)
    if name is None or name not in recipe["solids"]:
        raise CADError("Nothing to draw", hint="export a solid, or name one with solid")
    view = body.get("view", "grid")
    size = int(body.get("size", 640))
    if not 64 <= size <= 2048:
        raise CADError("size must be between 64 and 2048 pixels")
    mesh = Engine(recipe, _base(body.get("base_dir"))).get("solids", name).copy()
    mesh.apply_scale(UNITS[recipe.get("units", "mm")])
    png = render_png(mesh, view, size, title=name, unit=recipe.get("units", "mm"))
    return {"ok": True, "png": base64.b64encode(png).decode("ascii"), "faces": len(mesh.faces),
            "extents": mesh.extents.tolist(), "subject": name, "units": "mm"}


API = {
    "version": 1,
    "about": "CDCAD local API. Every response is JSON with ok (bool). Failures add code, error and hint.",
    "auth": "none; the server listens on 127.0.0.1 and refuses foreign Host and Origin headers",
    "endpoints": [
        {"method": "GET", "path": "/api", "returns": "this description"},
        {"method": "GET", "path": "/api/schema", "returns": "the JSON Schema of resolved recipes (cdcad schema)"},
        {"method": "GET", "path": "/api/examples", "returns": {"examples": "file names of the bundled recipes"}},
        {"method": "GET", "path": "/api/example?name=NAME", "returns": {"name": "str", "recipe": "recipe JSON text"}},
        {"method": "POST", "path": "/api/validate",
         "request": {"recipe": "recipe JSON text", "params": "optional {name: number or size such as 3/8in} overrides"},
         "returns": {"warnings": "list", "params": "resolved parameters", "exports": "exported solid names"}},
        {"method": "POST", "path": "/api/build",
         "request": {"recipe": "recipe JSON text", "params": "optional overrides", "base_dir": "folder for source files"},
         "returns": {"exports": "one entry per file: path, sha256, volume, faces, download (a GET path)",
                     "checks": "results when the recipe has checks", "notes": "present when a radius was changed"}},
        {"method": "POST", "path": "/api/render",
         "request": {"recipe": "recipe JSON text", "params": "optional", "solid": "optional name",
                     "view": "grid, iso, front, back, left, right, top or bottom", "size": "64 to 2048",
                     "base_dir": "optional"},
         "returns": {"png": "base64 PNG", "faces": "int", "extents": "[x, y, z] in mm"}},
        {"method": "GET", "path": "/files/NAME", "returns": "a file of the last build (attachment)"},
    ],
    "errors": {"invalid_json": "the body or recipe is not JSON", "invalid_recipe": "schema or reference error",
               "check_failed": "a check in the recipe failed; nothing was written",
               "output_exists": "an output file exists", "source_folder_missing": "base_dir does not exist",
               "cad_error": "any other failure the recipe can fix; see hint"},
}


def api_index():
    return {"ok": True, **API}


def api_schema():
    from .schema import recipe_schema
    return {"ok": True, "schema": recipe_schema()}


def api_examples():
    if not EXAMPLES.is_dir():
        return {"ok": True, "examples": []}
    return {"ok": True, "examples": sorted(p.name for p in EXAMPLES.glob("*.json"))}


def api_example(name):
    path = EXAMPLES/Path(name).name
    if path.suffix != ".json" or not path.is_file():
        raise CADError(f"No example named {name}")
    return {"ok": True, "name": path.name, "recipe": path.read_text(encoding="utf-8")}


class Handler(BaseHTTPRequestHandler):
    server_version = "CDCAD"

    def log_message(self, format, *args):  # keep the terminal quiet; the page shows results
        pass

    def _local(self):
        host = self.headers.get("Host", "")
        port = self.server.server_address[1]
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

    def _send(self, status, body, content_type="application/json"):
        if isinstance(body, (dict, list)):
            body = json_bytes(body)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, exc):
        self._send(status, {"ok": False, "code": error_code(exc), "error": str(exc),
                            "hint": getattr(exc, "hint", None)})

    def do_GET(self):
        if not self._local():
            return self._send(403, {"ok": False, "error": "Requests must come from the local CDCAD page"})
        path = self.path.split("?", 1)[0]
        try:
            if path == "/":
                return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            if path == "/api":
                return self._send(200, api_index())
            if path == "/api/schema":
                return self._send(200, api_schema())
            if path == "/api/examples":
                return self._send(200, api_examples())
            if path == "/api/example":
                from urllib.parse import parse_qs, urlparse
                name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
                return self._send(200, api_example(name))
            if path.startswith("/files/"):
                return self._file(Path(path[len("/files/"):]).name)
        except CADError as exc:
            return self._error(400, exc)
        return self._send(404, {"ok": False, "error": "Not found"})

    def _file(self, name):
        folder = self.server.state.get("folder")
        if folder is None or name not in self.server.state.get("files", ()):
            return self._send(404, {"ok": False, "error": "That file is not part of the last build"})
        data = (folder/name).read_bytes()
        kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if not self._local():
            return self._send(403, {"ok": False, "error": "Requests must come from the local CDCAD page"})
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self._send(415, {"ok": False, "error": "Send JSON with Content-Type application/json"})
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > MAX_BODY:
            return self._send(413, {"ok": False, "error": "The request is too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._send(400, {"ok": False, "error": "The request body is not JSON"})
        routes = {"/api/validate": lambda: api_validate(body),
                  "/api/build": lambda: api_build(body, self.server.state),
                  "/api/render": lambda: api_render(body)}
        handler = routes.get(self.path.split("?", 1)[0])
        if handler is None:
            return self._send(404, {"ok": False, "error": "Not found"})
        try:
            with self.server.lock:
                result = handler()
        except CADError as exc:
            return self._error(400, exc)
        except Exception as exc:  # noqa: BLE001  report, do not crash the page
            return self._send(500, {"ok": False, "error": f"Unexpected error: {exc}"})
        self._send(200, result)


def make_server(port=8765):
    """A server on 127.0.0.1 (port 0 picks a free one). Not started."""
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.state, server.lock = {}, threading.Lock()
    return server


def run(port=8765, open_browser=True):
    """Serve until interrupted. Prints one JSON line with the address first."""
    import sys
    import webbrowser
    server = make_server(port)
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    line = {"ok": True, "url": url, "api": url + "api", "note": "Press Ctrl+C to stop",
            "endpoints": [f'{e["method"]} {e["path"]}' for e in API["endpoints"]]}
    sys.stdout.write(json.dumps(line) + "\n")
    sys.stdout.flush()
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CDCAD</title>
<style>
:root { --ink:#1d2330; --muted:#5b6475; --line:#d7dce5; --accent:#2d6cdf; --bg:#f6f7f9; --panel:#fff; }
@media (prefers-color-scheme: dark) { :root { --ink:#e8ebf1; --muted:#9aa3b5; --line:#2e3542; --accent:#6d9cff; --bg:#15181f; --panel:#1d222c; } }
body { margin:0; font:15px/1.45 system-ui, sans-serif; color:var(--ink); background:var(--bg); }
header { padding:12px 16px; border-bottom:1px solid var(--line); background:var(--panel); display:flex; gap:12px; align-items:center; flex-wrap:wrap; }
header h1 { font-size:18px; margin:0; }
main { display:grid; grid-template-columns:minmax(260px,1fr) minmax(260px,1fr); gap:16px; padding:16px; }
@media (max-width: 760px) { main { grid-template-columns:1fr; } }
section { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:12px; min-width:0; }
h2 { font-size:14px; margin:0 0 8px; color:var(--muted); text-transform:uppercase; letter-spacing:.04em; }
textarea { width:100%; min-height:360px; box-sizing:border-box; font:13px/1.4 ui-monospace, Consolas, monospace; color:var(--ink); background:var(--bg); border:1px solid var(--line); border-radius:6px; padding:8px; }
button, select, input { font:inherit; color:var(--ink); }
button { background:var(--accent); color:#fff; border:0; border-radius:6px; padding:7px 12px; cursor:pointer; }
button.secondary { background:transparent; color:var(--ink); border:1px solid var(--line); }
button:disabled { opacity:.5; cursor:wait; }
.row { display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin:8px 0; }
label.param { display:grid; grid-template-columns:1fr 110px; gap:8px; align-items:center; margin:4px 0; }
label.param input { width:100%; box-sizing:border-box; padding:4px 6px; border:1px solid var(--line); border-radius:6px; background:var(--bg); }
pre { white-space:pre-wrap; word-break:break-word; background:var(--bg); border:1px solid var(--line); border-radius:6px; padding:8px; max-height:340px; overflow:auto; font:12.5px/1.4 ui-monospace, Consolas, monospace; }
img { max-width:100%; border:1px solid var(--line); border-radius:6px; background:#fff; }
.error { color:#c0392b; }
a.file { margin-right:10px; }
</style></head>
<body>
<header>
  <h1>CDCAD</h1>
  <label>Example <select id="examples"><option value="">(none)</option></select></label>
  <button class="secondary" id="open">Open a recipe file</button>
  <input type="file" id="file" accept=".json,application/json" hidden>
  <span id="status" class="row" style="margin-left:auto;color:var(--muted)"></span>
</header>
<main>
  <section>
    <h2>Recipe</h2>
    <textarea id="recipe" spellcheck="false" aria-label="Recipe JSON"></textarea>
    <div class="row">
      <label>Source folder <input id="base" placeholder="folder for recipe files (optional)" style="min-width:220px"></label>
    </div>
    <div class="row">
      <button id="validate">Validate</button>
      <button id="build">Build</button>
      <select id="view" aria-label="Preview view">
        <option value="grid">Grid</option><option value="iso">Iso</option><option value="front">Front</option>
        <option value="top">Top</option><option value="right">Right</option>
      </select>
      <button class="secondary" id="preview">Preview</button>
    </div>
    <h2>Parameters</h2>
    <div id="params" class="muted" style="color:var(--muted)">Validate to list the recipe's parameters.</div>
  </section>
  <section>
    <h2>Result</h2>
    <div id="picture"></div>
    <div id="links"></div>
    <pre id="output" aria-live="polite">Validate, build or preview to see results here.</pre>
  </section>
</main>
<script>
const $ = (id) => document.getElementById(id);
let params = {};
let busy = false;

function setStatus(text, isError) {
  const el = $("status"); el.textContent = text; el.className = "row " + (isError ? "error" : "");
}
function show(data) { $("output").textContent = JSON.stringify(data, null, 2); $("output").className = data.ok === false ? "error" : ""; }

async function post(path, body) {
  const res = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await res.json();
  if (!res.ok || data.ok === false) {
    const hint = data.hint ? "\\nHint: " + data.hint : "";
    throw new Error((data.error || "Request failed") + hint);
  }
  return data;
}

function recipeText() { return $("recipe").value; }
function collectParams() {
  const out = {};
  for (const name of Object.keys(params)) {
    const text = document.querySelector('[data-param="' + name + '"]').value.trim();
    if (text) out[name] = isFinite(Number(text)) ? Number(text) : text;  // the server reads sizes such as 3/8in
  }
  return out;
}
function renderParams(values) {
  params = values || {};
  const box = $("params");
  box.textContent = "";
  const names = Object.keys(params);
  if (!names.length) { box.textContent = "This recipe has no parameters."; return; }
  for (const name of names) {
    const label = document.createElement("label"); label.className = "param";
    label.textContent = name;
    const input = document.createElement("input");
    input.type = "text"; input.title = "A number in the recipe's unit, or a size such as 3/8in"; input.value = params[name]; input.dataset.param = name;
    label.appendChild(input); box.appendChild(label);
  }
}

async function guarded(fn, message) {
  if (busy) return;
  busy = true; setStatus(message);
  for (const b of document.querySelectorAll("button")) b.disabled = true;
  try { await fn(); setStatus("Done"); }
  catch (err) { $("output").textContent = String(err.message || err); $("output").className = "error"; setStatus("Failed", true); }
  finally { busy = false; for (const b of document.querySelectorAll("button")) b.disabled = false; }
}

$("validate").onclick = () => guarded(async () => {
  const data = await post("/api/validate", {recipe: recipeText(), params: {}});
  renderParams(data.params);
  show(data);
}, "Validating…");

$("build").onclick = () => guarded(async () => {
  const data = await post("/api/build", {recipe: recipeText(), params: collectParams(), base_dir: $("base").value});
  show(data);
  $("links").textContent = "";
  for (const e of data.exports) {
    const a = document.createElement("a"); a.className = "file"; a.href = e.download; a.textContent = "Download " + e.path.split(/[\\\\/]/).pop();
    $("links").appendChild(a);
  }
}, "Building…");

$("preview").onclick = () => guarded(async () => {
  const data = await post("/api/render", {recipe: recipeText(), params: collectParams(), view: $("view").value, base_dir: $("base").value});
  const img = new Image(); img.alt = "Preview of " + data.subject;
  img.src = "data:image/png;base64," + data.png;
  $("picture").textContent = ""; $("picture").appendChild(img);
  show({ok: true, subject: data.subject, faces: data.faces, extents_mm: data.extents});
}, "Rendering…");

$("open").onclick = () => $("file").click();
$("file").onchange = async () => {
  const file = $("file").files[0]; if (!file) return;
  $("recipe").value = await file.text();
  setStatus("Opened " + file.name);
};

(async () => {
  const data = await (await fetch("/api/examples")).json();
  for (const name of data.examples) {
    const option = document.createElement("option"); option.value = name; option.textContent = name;
    $("examples").appendChild(option);
  }
})();
$("examples").onchange = () => guarded(async () => {
  if (!$("examples").value) return;
  const res = await fetch("/api/example?name=" + encodeURIComponent($("examples").value));
  const data = await res.json();
  if (data.ok === false) throw new Error(data.error);
  $("recipe").value = data.recipe;
  renderParams({});
}, "Loading example…");
</script>
</body></html>
"""
