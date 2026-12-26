# 0.7.0

CDCAD grows from a modelling tool into a pipeline, from sketch to printed part:

- **In:** drawings, logos, photos (`cutout`, `trace`), 3D scans (`scan`), and STL, 3MF and STEP files without a source (`features`, `adopt`).
- **Model:** recipes as before, and direct edits to any mesh by its holes, slots, bosses and faces (`modify`, `hollow`, `layers`).
- **Check:** a written spec with pass, fail or not measured on every line (`check`), walls and cavities (`inside`), and what changed between two versions (`diff`).
- **Out:** G-code through your installed slicer, read back and checked (`slice`, `gcode`).
- **Around it:** many commands in one process (`run`), and several agents on one project without getting in each other's way.

It is not meant as a replacement for OpenSCAD or a full CAD program. Modelling is one step here, and the aim is to make the whole way fast.

New:

- Several agents on one project: `project claim`, `wait`, `release` and `status` give each part one editor at a time with a fair queue, while separate parts never wait. Unused claims end by themselves, and a late agent can't overwrite newer work.
- `project watch`, `verify`, `report` and `ready`: follow edits live and keep check results, each tied to the version of the part and its spec. `watch --check` runs the specs after every change by itself.
- `clearances` and `no_collisions` in specs: gaps and collisions between the parts of an assembly, or of a 3MF or STEP file.
- `project features` and `project modify`: edit any part of a project by its features, as a step in its recipe. `project put --file` takes STL, 3MF, STEP and other model files. `project restore --part` undoes one part. MCP tool `cdcad_project`.
- Projects can be used by several commands at once: edits wait their turn instead of failing, readers never see half an edit, builds no longer hold the lock, and a crashed command leaves no lock behind.
- `cdcad run`: many commands in one process, one per line, with one line of JSON each. Loaded files and their features are reused, also by `serve` and `mcp`. MCP tool `cdcad_run`.
- `cdcad slice`: G-code from any model with an installed OrcaSlicer, Bambu Studio or PrusaSlicer, with the settings of a saved project, named presets or a plain printer. The result is read back and refused if it leaves the bed, never heats up or does not match the model.
- `cdcad gcode`: checks and draws any G-code file: layers, filament, time, temperatures, problems. MCP tools `cdcad_slice` and `cdcad_gcode`.
- `cdcad check`: a model against a written specification of sizes, walls, holes and their positions, distances, bed size, and a scan or another model, aligned if asked. Every line is pass, fail or not measured. `--make` writes such a spec from a model. MCP tool `cdcad_check`.
- `cdcad trace --regular` and `regular` on the `trace` profile: circles, slots and rounded rectangles in a picture come out exact, with their sizes in the report.
- `cdcad cutout`: takes an object out of a photo with any background, holes included, with its edge at full resolution. With `--sheet` it straightens the picture and leaves shadows out. Finding the object by itself uses a small neural network, downloaded only by `--get-model`. MCP tool `cdcad_cutout`.
- `cdcad scan`: a point cloud or scanned mesh becomes a closed solid, without the table it stood on, and its flat faces, holes and round bosses are measured. It says which areas were never scanned. MCP tool `cdcad_scan`.
- A command whose check does not pass exits with code 2 and still prints its report.
- `cdcad inside` measures walls 40 or more times faster, and large meshes get as many samples as small ones.
- `cdcad features`: finds and names the holes, hexes, slots, pockets, round bosses and flat faces of any mesh.
- `cdcad modify` and the `modify` operation: resize, move, deepen or remove those features and push faces, leaving the rest alone. `--within` refuses edits that reach outside a box.
- `modify` closes a hole on a cylinder, ball or cone with that surface instead of a flat patch.
- `modify` also adds features: holes (counterbored, countersunk, slanted), slots, pockets, bosses, text and SVG/DXF drawings on any flat face, singly, in rings or in grids, or as a copy of an existing one. Positions are the numbers `cdcad views` prints. "Through" stops after the first wall; anything that would hang over an edge or miss the part is refused.
- `modify` cuts channels: round passages along points through the inside of a part, with smooth bends, and reports the thinnest wall left beside them.
- `cdcad hollow` and the `hollow` operation: take the inside out of any solid, STL files included, with an even wall, open faces and an optional gyroid lattice.
- `cdcad inside`: closed cavities and the thinnest walls. `cdcad section` cuts along X, Y or Z and measures every outline and opening; the SVG is optional now.
- `cdcad layers`: one solid from an SVG or DXF with its own height or cut for each layer, shape or colour. The `svg` profile takes group ids, Inkscape layers, `colors` and `outlines`.
- MCP tools `cdcad_layers`, `cdcad_hollow` and `cdcad_inside`.
- `cdcad extrude` says when a DXF names another unit than the one it was read in.
- `cdcad modify --stretch` and the `stretch` operation: lengthen or shorten a part at a plane without distorting holes.
- `cdcad diff`: volume added and removed between two models, where, which features changed, and a coloured picture.
- `cdcad adopt`: a mesh file becomes a recipe with its hole and boss sizes as parameters.
- `cdcad trace` and the `trace` profile: outlines from logos, scans, and photos of flat objects on a sheet of paper.
- `import` reads STEP files with the B-rep kernel and keeps them exact.
- Parts: `inspect` lists the named parts of a 3MF or STEP file. `--part NAME` (inspect, render, features, modify, diff, adopt) and `part` on `import` pick one; `modify --part` keeps the others. `split` uses the file's own parts.
- Units: um, dm, km, mil, ft, yd, pt and pc besides mm, cm, m and in, with their long names. Lengths can carry a unit (`3/8in`, `"=2in + 3mm"`), `--units` sets what the commands for existing models read and report, and `cdcad units` converts sizes and corrects files made in the wrong unit. MCP tool `cdcad_units`.
- `cdcad views`: the six sides of a model as flat drawings with measurements, as JSON, plain text, character maps, SVG or PNG. MCP tool `cdcad_views`.
- `cdcad render --view sides` draws all six sides and `--cut` shows the inside. Files with several parts get a colour per part.
- `cdcad render --labels` writes feature names on the picture. MCP tools `cdcad_features`, `cdcad_modify` and `cdcad_diff`.
- `cdcad gui`: a local page on 127.0.0.1 where you edit a recipe, set its parameters, validate, build and preview it. It calls a JSON API that describes itself (`GET /api`, `GET /api/schema`); failures carry a stable `code` and a `hint`, and requests whose Host or Origin is not local are refused. `--no-browser` prints the address only; `--port 0` picks a free port.
- `revolve` (full or partial turn of a hole-free profile on the axis side) and `loft` (sections with increasing z; ruled or smooth) are exact on the B-rep kernel. Other profiles stay on meshes.

Changed:

- `cdcad split` follows the parts of a 3MF or STEP file instead of its loose bodies when the file has several.
- `cdcad render` draws edges and no longer misdraws surfaces that overlap in depth.
- A `segments` count on `cylinder`, `cone`, `torus` or `revolve` (and `subdivisions` on `sphere`) gives exactly that many flat sides with the B-rep kernel too. `segments: 6` was a hexagon on meshes and round on the kernel, so a nut pocket depended on what was installed. Leave the count out for a true curve.

Fixed:

- 3MF: support objects, objects marked as not printable, and modifier volumes of Bambu Studio and OrcaSlicer were counted as material. They are left out and the `notes` of a report say so.
- 3MF files that repeat a few points were taken for open meshes.
- STEP files with solids that touch could be read but not built. Each solid is now its own body.
- Faceted STEP files of some meshes, and of any mesh with several bodies, read back as open shells.
- STEP names with characters outside ASCII stopped the export.
- A boolean whose surfaces crossed exactly at each other's corners, such as a countersink standing proud of its plate, could not be exported.

Fixed (B-rep kernel):

- `cut` removed part of the kept side, or everything, when the plane's `origin` was far from the solid.
- A fillet or chamfer that OpenCascade finished but that came out broken was accepted, and written to STEP. It is now checked and retried smaller, and STEP export refuses a solid that is not closed.
- Cached geometry did not depend on whether the kernel was installed.
- The note about a reduced fillet disappeared when the solid came from the cache.
- A cone with equal radii failed. Projects wrote faceted STEP for exact solids.

# 0.6.0

New:

- STEP export: `.step` and `.stp` files hold the mesh as planar faces (coplanar triangles are merged, so a box is six faces and holes are inner loops). Output is deterministic and reads in CAD programs.
- `fillet` and `chamfer` on solids: any closed solid is rounded or bevelled by Minkowski morphology in Manifold. On convex solids every edge is done; on non-convex solids `edges: concave` fills the seams and rounding convex edges is rejected with a hint (fillet the simple parts before the union).
- `fillet` and `chamfer` on profiles: exact corner radii and bevels for 2D outlines.
- `extrude` takes `top` and `bottom` edge fillets or chamfers (exact, holes included); they cannot be combined with twist or scale.
- `spline` profile: a smooth closed outline or a drawn curve through points.
- `loft` takes `smooth`, which curves the sides through all sections with a spline.
- `sweep` takes `smooth`, which runs the profile along a spline through the path points.
- `smooth` solid: a smooth, subdivided surface (Manifold's smooth constructor). Edges sharper than `sharp_angle` stay creased; a faceted sphere becomes a sphere.
- `REFERENCE.md` tables and `recipe.schema.json` list the new operations.
- `fillet` and `chamfer` select `edges: convex` or `edges: concave` on the B-rep kernel, by the normals of the two faces at each edge. `mirror`, `cut` (capped half-space) and non-uniform `transform` scale are exact on the kernel too.
- A refused fillet or chamfer retries at half size, up to three times, and the build report's `notes` say which size was used.
- Recipe `tessellation: {deflection, angle}` sets how exact solids are meshed for checks, STL and renders. It is part of the cache key.
- Mesh-path STEP files name the product after the solid and carry the recipe description in their header.
- CI runs every platform twice: with `pip install ".[test]"` (the mesh path, as a plain install gets it) and with `".[test,brep]"` (the B-rep tests run; cadquery-ocp has wheels on every CI platform). Python 3.14 joins 3.11 and 3.13, pip is upgraded first, and the actions are on their Node 24 releases.
- Pillow 13 is allowed (`Pillow>=11,<14`).
- README: fillets, splines, exact solids and a tested example. The scope section now describes what the kernel covers.
- Hybrid B-rep kernel (optional, `pip install cdcad[brep]`, OpenCascade via cadquery-ocp): primitives, extrusions of plain profiles, booleans, uniform scale/rotate/translate, and all-edge fillets and chamfers are built as exact B-rep solids. Their STEP export keeps true curved faces, and fillets take milliseconds. Tessellation sets the mesh that checks, STL and renders use. Solids that need mesh-only operations, and concave/convex edge selection, stay on the mesh path, which also runs when the kernel is absent. `capabilities` reports `brep_kernel`.

Fixed:

- A `fillet` or `chamfer` on the mesh path could write an STL or 3MF that was not solid: the Minkowski morphology left edges around 1e-11 mm long, which collapse when the file rounds coordinates. They are now merged before export. The README's exact-solids example now builds without the kernel, as it says.
- `manifold3d>=3.4`: solid fillets and chamfers use its Minkowski operations, which 3.4 added. With 3.0 to 3.3 already installed, they failed with an AttributeError.

# 0.5.0

Changes that can alter existing results:

- Image heightfields were mirrored top to bottom: the picture's top row landed at Y=0. Pictures now keep the orientation you see on screen (top row at the high-Y edge), like SVG import. `.npy` arrays keep row 0 at Y=0 (numpy's meshgrid convention). The new `flip_y` overrides either. `samples/relief.stl` is rebuilt.
- 16-bit PNG heightmaps were clipped to two levels; they now keep their precision, and 32-bit float images are read as values in [0, 1].
- A filled SVG path or polyline without a closing Z is filled as SVG viewers fill it, instead of being rejected; filled subpaths with no area are skipped. Literal `path` data still needs Z or a stroke width.
- DXF layer selection ignores case, as DXF does.
- `text`, `d`, SVG `ids`, DXF `layers` and notes are never evaluated as expressions, even when they start with `=`.
- `project compile` refuses to replace an existing file unless you pass `--force`.

Fixes:

- 3MF input failed with "No module named 'lxml'". 3MF is now read and written with the standard library: units, components, build-item transforms and production-extension parts are read; output is a millimetre 3MF that slicers import at the right size.
- `split` of a hollow solid failed; a void now stays with the body that contains it.
- `project history` could mark two entries as current after a restore; only the newest one is.
- A missing segment file, a corrupt `build-state.json` (now a warning and a full rebuild), an unreadable or malformed JSON file, and `Engine.node_key` without a cache directory raised raw Python errors; they are `CADError`s with a clear message.
- A corner radius computed as exactly half a side could fail by a rounding error.
- Heightfield faces are built with numpy instead of Python loops: a 512 x 512 field took 5.1 s and now takes 3.0 s on the development machine; most of the rest is the closed-solid check every mesh gets.
- The disk cache key covers every module of the package and the bundled font, so any code change invalidates old cache entries.
- Package metadata declares the licence (GPL-3.0-only, with the DejaVu font licence) and `fonttools`.

New:

- Maths-driven operations: `function` (area under or beside a formula), `curve` (closed parametric outline), `graph` (solid under z = f(x, y)), `implicit` (solid where f(x, y, z) < 0, meshed with Manifold's level set; gyroids, blobs), `sweep` (a profile along a 3D path or parametric curve, with rotation-minimising or up-vector frames, twist, scale and closed loops).
- `extrude` gains `twist`, `scale` and `slices`; `revolve` gains `angle` for partial turns.
- New shapes: `regular_polygon` (radius or across-flats), `text` (bundled DejaVu Sans subset, or any TrueType/OpenType file), `cone` (and frustum), `torus`, `polyhedron` (faces, or the hull of points). New modifiers: `mirror`, profile `array` and `hull`, `rotate` on solid `array` (polar patterns), `hull` of several inputs.
- Expressions: `atan2`, `asin`, `acos`, `atan`, `sinh`, `cosh`, `tanh`, `exp`, `log`, `log10`, `log2`, `cbrt`, `hypot`, `pow`, `sign`, `clamp`, `lerp`, `smoothstep`, `smin`, `smax`, the constant `e`, `//`, comparisons, `a if c else b` and `and`/`or`/`not`. Parameters resolve in dependency order with clear messages for unknown names and cycles. `^` is rejected with a hint to use `**`.
- Field expressions (formulas of x, y, z or t) may use parameters, which are written into them when the recipe is resolved.
- Recipe `checks` (volume, area, mass, components, size, is_volume, bed fit) stop a build before anything is written; recipe `density` adds `mass_g` to reports; reports include the centre of mass. Top-level `description` and per-node `note` document a recipe.
- `cdcad render` draws PNG previews of mesh files or recipe solids (iso, front, top, right, or one view) without OpenGL.
- `cdcad describe` and `cdcad guide` document every operation and property from the code, with examples that the tests build. The JSON Schema carries descriptions and defaults.
- Errors carry a `hint` ("Did you mean 'cylinder'?", "circle is a profile operation", "write powers with **"); `validate` and `build` report `warnings` for unused parameters and unreachable nodes.
- `cdcad.Recipe`: a Python builder with operators (`a - b`), parameter arithmetic and `build`/`mesh`/`render`/`save`.
- `cdcad mcp`: a Model Context Protocol tool server, so MCP clients can validate, build and see renders of recipes.
- `inspect --density`; `make cone` and `make torus`; 3MF in `project build --format`.
- Examples: `spring.json`, `torus-knot.json`, `gyroid.json`, `function-vase.json`, `twisted-vase.json`, `surface-plot.json`, `nameplate.json` and `wheel.py`; `gallery.png` is rendered from them. `AGENTS.md` describes the workflow for coding agents.

# 0.4.0

First release on PyPI.

- The README is now a short introduction. The operation tables, flags and format rules moved to `REFERENCE.md`.
- Added `examples/vase.py` (a vase lathed from a formula) and `examples/ripple.py` (a numpy height map built as a relief), with tests that run them.
- Added `publish.yml`, which builds the package and uploads it to PyPI from a GitHub release once PyPI trusts the workflow, and added project URLs and classifiers to the package metadata.
- Added `project history` and `project restore` to read back the before-edit snapshots every edit already saved. A restore is validated, journaled and itself recorded, so it can be undone.
- Added `inspect --bed X Y Z` and `--require-fit` to check a part against a build volume, as modeled and in any axis-aligned orientation.
- Fixed `section` writing a vertically mirrored SVG; the drawing now matches the part and survives an SVG import round trip.
- Fixed exported models and project files being created owner-only (`0600`) on Linux and macOS. Writes now follow the umask and are synced before they replace the target.
- Unknown segment names, malformed patch operations, invalid `--spec` JSON and arithmetic errors in expressions (`=1/0`, `=sqrt(-1)`) now raise `CADError` instead of `KeyError`, `ZeroDivisionError` and similar.
- The project lock error names the holding process, and an unfinished write left in `.agentcad` is reported with the rename instruction instead of being ignored.
- `capabilities` reports the running `package` directory, and pytest imports the source tree even when another copy is installed.
- Added macOS, Linux, and Windows installation and testing instructions.
- Standardized UTF-8 JSON pipes and made relative paths in saved projects portable across operating systems.
- Added CI for Linux x64, macOS Apple Silicon and Intel, and Windows x64 on Python 3.11 and 3.13.

# 0.3.0

- Rebranded the command, package, documentation, and bundled project metadata to CDCAD.
- Separated the CLI, recipe validation, project storage and compilation, geometry evaluation, and export code.
- Added `resolve`, `--pretty`, primitive/project units, DXF tolerance, project compile overrides, and a Python API with a math-driven example.
- Added source-overwrite protection, strict parameter override names, project pointer validation, and asset rebasing when duplicating segments.
- Kept version-1 recipe and project source formats. You can rename the previous metadata directory to `.cdcad` while the project is idle to retain history and recovery state.

# 0.2.0

- Added editable project folders with separate segment recipes, logical layers, shared parameters and named assemblies.
- Added source manipulation commands: put, duplicate, place, attach/detach, layer, set, patch, stitch and remove.
- Added arch/opening, wall, panel, rectangular frame, oriented beam, drill pattern, slot, profile grid, 3D repeat and bounds alignment operations.
- Added `make` CLI shortcuts with shape-specific dimension flags.
- Added output-level incremental builds, selective segment/layer/assembly exports and build plans. Unchanged outputs skip geometry, serialization and writes, with file-hash verification.
- Made geometry content keys independent of local reference names, allowing identical duplicated subgraphs to share cached geometry.
- Added persistent JSON-lines workers for repeated commands without repeated Python startup, with per-command error/stdin isolation.
- Added discriminated operation validation to avoid testing every schema alternative for each node, and normalized expression-derived integer counts.
- Added project revisions, history snapshots, cooperative locks and recovery journals for source mutations.
- Preserved version-1 recipe and existing mesh-editing workflows.
- Expanded verification from 32 to 56 test cases and shipped an editable structural project plus 17 verified model files.
