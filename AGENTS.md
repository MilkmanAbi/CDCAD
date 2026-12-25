# Notes for coding agents

Two situations: using CDCAD to make a model for someone, and changing CDCAD itself.

## Making models with CDCAD

Start with `cdcad guide --text`: one page with the workflow, a recipe skeleton, the conventions and every operation. `cdcad describe OP --text` gives one operation's properties, defaults and an example that builds. Both come from the code, so they match the installed version.

The loop:

1. Write a recipe JSON file. Put every dimension someone might change in `params` and refer to it with `"=name"`; give nodes meaningful names; use `note` to say what a node is for.
2. `cdcad validate recipe.json`. Fix errors using their `hint` (misspellings, a profile operation used as a solid, a missing property). Read the `warnings`: an unused parameter or an unreachable node usually means a wrong reference.
3. `cdcad render recipe.json -o view.png` and look at the picture. The 2 x 2 sheet shows iso, front, top and right views with axis triads and the overall size. Check proportions, orientation and that holes go where they should.
4. Add `checks` for what the person asked for (a size, a volume, a mass with `density`, `"components": {"approx": 1}` for one piece, `"fits"` for a printer bed), then `cdcad build recipe.json --out-dir out`. Report the numbers from the build report, not your estimate.

To understand a model, start with the cheapest thing that answers the question: `cdcad inspect` for overall size and parts, `cdcad views part.stl --text` for the six sides with levels, holes and positions, `cdcad render` for a picture (`--view sides`, `--cut y` for the inside). If you can't see pictures, use `views --text --map`. `views` positions count from each side's lower-left corner; edit by feature name.

When the person already has a model, don't rebuild it. Run `cdcad features part.stl --image names.png` to get the names and sizes of its holes, bosses and faces, change those with `cdcad modify` (with `--within` around the place that may change), then run `cdcad diff old.stl new.stl --image diff.png`, look at the picture, and report the numbers. `modify` also adds holes, pockets, bosses, text, drawings and channels (`cdcad modify --help` has an example of each); `cdcad hollow` takes the inside out. After changing the inside, check it with `cdcad inside` and `cdcad section`, because no outside view shows it. If an existing feature isn't listed, say so; for anything `modify` can't do, start a recipe from `import`.

From a photo: `cdcad cutout photo.jpg -o cut.png --preview check.png` (with `--sheet a4` when the part lies on paper), look at check.png, correct with `--box`, `--object` or `--background`, then `cdcad trace cut.png --regular -o part.stl`. From a scan: `cdcad scan file.ply --from m` first, without `-o`, and read what it found; measured sizes are averages, so round them to what was meant and ask when it matters. Never call an area the report lists under `not_scanned` measured.

Turn what the person asked for into a spec and run `cdcad check part.stl spec.json` before you say it is done. "not measured" is not a pass: say so. For a print, `cdcad slice` makes G-code with a slicer on this computer and checks it; nothing is sent to a printer.

Several agents on one project folder (`project.json`):

1. `cdcad project status DIR`: what is free, what is held, what fails. `cdcad project features DIR PART` before you edit a part.
2. `cdcad project claim DIR PART [PART ...] --as NAME --for "what" --wait 60`. Name every part you will change, in this one command. Keep the `ticket`.
3. Not granted? `cdcad project wait DIR --ticket T`, again and again. You may work on a free part meanwhile, but ask at least every 5 minutes or you lose your place, and take up your turn within 2 minutes. Never edit the files by hand to get around it.
4. Edit with `--ticket T` on every command. Read `affected` and `news` in the answers. Read the part again after waiting: `changed_while_waiting`.
5. `cdcad project verify DIR PART`, then `cdcad project release DIR --ticket T`. Release as soon as you stop editing.
6. Checking for others: `cdcad project watch DIR --since N`, look at the part, `cdcad project report DIR PART --version V --result pass|fail --note "..." --as NAME`. No claim needed.
7. Done means `cdcad project ready DIR` exits with 0. Alone on a project, skip the claims.

Units: everything is mm unless told otherwise. Type the person's own numbers (`3/8in`, `--units in`) instead of converting them yourself. If a model's size looks absurd, run `cdcad units part.stl` and correct it with `--from`.

Things that commonly go wrong:

- Primitives (`box`, `cylinder`, `cone`, `sphere`, `torus`) are centred on the origin; `extrude` starts at z = 0. Translate deliberately.
- Booleans need overlapping volumes. Faces or edges that only touch can produce a mesh that fails the STL check; extend cutters past the surface (for example a hole cutter taller than the plate, starting below it).
- Angles in properties are degrees; inside expressions `sin`/`cos` take radians.
- Powers are `**`, not `^`.
- `difference` subtracts all later inputs from the first; to subtract several things, list them all.
- A profile is 2D. Make solids with `extrude`, `revolve`, `loft` or `sweep`.
- Field expressions (`implicit`, `graph`, `function`, `curve`, sweep `curve`) are formulas without `=`; inside `implicit` is where f < 0.
- `implicit` cost grows with (size / resolution)³; start coarse.

When you can run Python, `cdcad.Recipe` builds the same JSON with operators (`a - b`) and parameter arithmetic; see SCRIPTING.md. Where an assistant can only call tools, `cdcad mcp` serves the same features over the Model Context Protocol, and `cdcad gui` serves a local page and JSON API (see below).

Three ways to drive CDCAD without typing commands:

- The command line: every command prints one JSON object (`cdcad --pretty` to read it). `cdcad guide --text` and `cdcad describe OP --text` explain the recipe format.
- `cdcad mcp`: the same features as Model Context Protocol tools.
- `cdcad gui`: a local page on 127.0.0.1 with a JSON API. Its first line of output is JSON and lists the endpoints. `GET /api` describes every endpoint, its request and response fields and the error codes; `GET /api/schema` is the recipe JSON Schema. Failures carry a `code` (`invalid_json`, `invalid_recipe`, `check_failed`, `output_exists`, `source_folder_missing`, `cad_error`) and a `hint`, so branch on the code, not the text. The API refuses requests whose Host or Origin is not local.

## Working on CDCAD

- Setup: `python -m pip install -e ".[test]"`; tests: `python -m pytest -q` (a couple of minutes). CI runs Linux, macOS and Windows on Python 3.11, 3.13 and 3.14, each with and without the B-rep kernel, so keep to 3.11 syntax (no nested same-quote f-strings, no `itertools.batched`).
- Layout: `cli.py` and `commands/` (argument parsing, one JSON result per command); `recipe.py` and `expr.py` (parameters and the expression sandbox); `catalog.py` (every operation's properties, docs and example) and `schema.py` (JSON Schema and validation built from it); `graph.py`; `engine.py` (evaluation, caching and the choice of kernel); `_profiles.py`, `generate.py`, `mesh.py` (mesh geometry); `brep.py` (the optional OpenCascade kernel: exact primitives, booleans, edge operations, tessellation and B-rep STEP); `step.py` (faceted STEP writer); `build.py` (exports, checks, warnings); `render.py`; `builder.py`; `mcp.py` and `worker.py` (long-running modes); `project_*.py` (project folders).
- Existing models: `features.py` (find features of a mesh, `modify`, `stretch`), `diff.py`, `trace.py`; their commands are in `commands/existing.py`. New features on a face are in `additions.py`; hollowing, channels, cavities and wall thickness in `inner.py`; `cdcad layers` (drawing to solid) in `commands/drawing.py`. Before and after modelling: `scan.py` (read, clean and close scans), `surfaces.py` (planes, cylinders, spheres and cones fitted to points), `cutout.py` (objects out of photos), `spec.py` and `compare.py` (`cdcad check`, alignment, deviation), `slicing.py` and `gcode.py`. Projects: `project_store.py` (files, commit lock, history), `project_model.py` (manifest to recipe), `project_build.py`, `project_parts.py` (edits to parts), `team.py` (claims, queue, events in `.cdcad/team.db`), `verify.py` (versions, results, watch). Take the commit lock before the database, never the other way round, and hold neither while computing geometry. Detection leaves out what it can't measure. Edits must not change anything but the named features: test new ones by volume against a hand-computed value, after a trip through STL.
- Kernel routing: `Engine.brep_ok` decides per solid. A solid uses the B-rep kernel only when its operation and every input are in `brep.BREP_OPS` and the kernel imports; anything else stays on meshes. A new B-rep operation needs its routing rule in `brep_ok`, a branch in `brep.build`, and a test that checks the mesh result against the mesh path. The B-rep tests skip when `cadquery-ocp` is missing, so run them with `.[test,brep]`.
- Adding an operation: add it to `catalog.py` with docs and an example (the tests build every example), implement it in `engine.py` (usually calling `generate.py`), and regenerate `recipe.schema.json` with `cdcad --pretty schema > recipe.schema.json` (a test compares them).
- References between nodes only work through `input`, `inputs`, `profile`, `target`, `sections[].profile` and `edits[].profile`: dependency checks, cache keys and project namespacing all rely on those names. Source files only work through `path`, which is hashed into cache keys, protected from overwriting and rebased in projects.
- Every command prints exactly one JSON object; raise `CADError(message, hint=...)` for anything the user can fix.
- The cache key includes a hash of the package's code and bundled font, so geometry changes invalidate old caches automatically.
