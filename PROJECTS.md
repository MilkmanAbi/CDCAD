# CDCAD project modeling

CDCAD supports editable projects for dimensioned demo models, structural mockups, enclosures, frames and assemblies. Use direct CLI commands for a part, or keep a project with one JSON source document per segment.

## Start with a working structure

```powershell
cdcad project init my-demo --template arch-demo
cdcad project build my-demo
cdcad project info my-demo
```

The template contains a drilled base, an arch, a sloping rectangular brace and a panel with a slot. All four segments export individually; `demo` fuses them into one assembly. The arch attaches to the base's top with 0.3 mm overlap, so base changes propagate to its placement. The default base is 110 × 42 × 5 mm. This is a demo mockup, not a structural analysis.

```text
my-demo/
  project.json                  Parameters, logical layers, placements and assemblies
  segments/
    foundation/base.json        Base geometry
    structure/arch.json         Arch geometry
    structure/brace.json        Beam between endpoints
    details/panel.json          Wall with a slot cutout
  assets/                       Drawings and imported mesh sources
  build/
    segments/<layer>/<name>.stl  Individual segment outputs
    assemblies/demo.stl         Fused structure
  .cdcad/
    cache/                      Geometry cache
    history/                    Before-edit snapshots
    build-state.json            Incremental fingerprints and output hashes
    last-build.json             Latest report
```

Source JSON is the editable model. STL files are generated outputs; editing their triangles does not update source dimensions.

## Make structures directly

```powershell
cdcad make arch --span 60 --rise 30 --leg 22 --thickness 6 --depth 12 -o arch.stl
cdcad make wall --length 100 --height 60 --thickness 4 -o wall.stl
cdcad make panel --size 80 50 --thickness 3 --plane xy -o plate.stl
cdcad make frame --size 80 50 --border 5 --depth 8 --plane xz -o frame.stl
cdcad make beam --start 0 0 0 --end 35 0 25 --size 4 6 -o brace.stl
```

`make` also supports `box`, `cylinder` and `sphere`. Dimensions are millimeters. Use `--help` after the shape for exact flags. Add `--force` for an intentional overwrite. These commands use the same geometry engine as recipes and projects.

For cutouts, pass a JSON array through `--cutouts`, or write a segment recipe. This creates a 100 × 60 wall with an arch doorway and a rounded rectangular window:

```json
{
  "version": 1,
  "solids": {
    "part": {
      "op": "wall", "length": 100, "height": 60, "thickness": 4,
      "cutouts": [
        {"shape": "arch", "span": 24, "rise": 12, "leg": 24, "center": [-20, 18]},
        {"shape": "rectangle", "size": [20, 15], "radius": 2, "center": [25, 35]}
      ]
    }
  },
  "exports": [{"solid": "part", "path": "wall.stl"}]
}
```

The doorway is 36 mm tall, so center height 18 places its bottom at zero. Every cutout `center` describes its bounding-box center in the local 2D plane. Shapes: `rectangle` (`size`, optional corner `radius`), `circle` (`radius`), `slot` (`size`), and `arch` (`span`, optional `rise`, `leg`). A cutout can have local `rotate` degrees. Cutouts are combined in 2D and subtracted before one extrusion, avoiding a 3D boolean per hole.

## Create and manipulate segments

```powershell
cdcad project init fixture
cdcad project put fixture deck --layer foundation --spec '{"op":"box","size":[100,50,5]}'
cdcad project put fixture entry --layer structure --spec '{"op":"arch","span":50,"leg":20,"thickness":5,"depth":10}'
cdcad project attach fixture entry deck --anchor bottom --target-anchor top --offset 0 0 -0.2
cdcad project stitch fixture fixture-body --members deck entry --mode union
cdcad project build fixture
```

`put --spec` wraps one solid operation in a recipe named `part`. For profiles or a longer operation chain, use `--file segment.json`. A project segment file may omit `exports`; the manifest's `solid` selects its output (default `part`). Segments support all recipe operations, including SVG/DXF extrusion, imported mesh edits, sweeps, implicit fields and text. References inside a segment are local; cross-segment assemblies and attachments belong in `project.json`. A segment document's own `checks` and `density` are validated but not carried into project builds; put such assertions in a standalone recipe or check the built files with `cdcad inspect`.

```powershell
cdcad project put fixture wall --file wall.json --solid part --layer structure
cdcad project duplicate fixture entry second-entry --translate 0 20 0
cdcad project detach fixture second-entry
cdcad project place fixture second-entry --rotate 0 0 90 --translate 0 20 2.3
cdcad project stitch fixture all-parts --layers foundation structure --mode union
```

`duplicate` copies the recipe and placement/attachment settings. An attached duplicate stays attached to the same target until detached or reattached. Translation is absolute, not an incremental move. `place` updates only supplied components. Transforms apply scale → XYZ Euler rotation → translation, about the origin; attachment runs afterward. While attached, use its `offset` for final displacement.

Attachment aligns axis-aligned bounds after placement. Anchors are `center`, `left` (−X), `right` (+X), `front` (−Y), `back` (+Y), `bottom` (−Z), and `top` (+Z). Face anchors are centers of bounds faces, not points on curved surfaces. This does not infer CAD mating faces or solve general constraints. Target and source geometry are dependencies, so changes propagate. Cycles are rejected.

`stitch --mode union` performs solid fusion. Nonintersecting members remain disconnected; check component count. Prefer positive volume overlap. Point/edge contact can produce invalid topology. `combine` concatenates independent meshes without a boolean; it does not weld arbitrary open mesh boundaries. Assemblies may reference other assemblies. Part and layer names use letters, digits, `_` and `-`, beginning with a letter, and must be unique ignoring case. Segment-local node names may also begin with `_`.

Asset paths are relative to the segment file. Use forward slashes and match the filename case on disk so the same source works on case-sensitive filesystems. `put --file` rewrites imported recipe paths relative to its new location, preserving their original meaning, but does not copy external assets. For a portable project, copy drawings/meshes into `assets/` and reference `../../assets/drawing.svg` from a two-level segment folder. `put --file -` and `--spec` interpret paths relative to the destination segment folder.

## Edit dimensions and layers

```powershell
cdcad project set my-demo /params/span 72
cdcad project set my-demo /solids/part/depth 16 --segment arch
cdcad project set my-demo /solids/part/size/0 125 --segment base
cdcad project plan my-demo
cdcad project build my-demo
```

`set` uses a JSON pointer into `project.json` by default, or the selected source recipe with `--segment`. Values are JSON literals; strings beginning `=` can express arithmetic. Dictionary keys can be added. Existing array indices are replaced; `/-` appends. Parameter precedence: segment defaults → project params → per-segment entry params → build CLI overrides. A literal node dimension is not linked automatically to a same-named parameter; write `"=depth"` where parameter control is needed.

```powershell
cdcad project layer my-demo details --enabled false
cdcad project build my-demo --layer structure
cdcad project build my-demo --segment arch
cdcad project build my-demo --assembly demo --set span=68
cdcad project build my-demo --assembly demo --format glb
```

Selectors repeat and combine by union. A layer selector exports its enabled segments, not assemblies using that layer. An assembly selector evaluates dependencies but exports only that assembly. Layer-based assemblies collect enabled members dynamically; empty assemblies are excluded. An attachment to a disabled target is rejected. Disabled source documents are still checked for schema and local reference errors.

Default builds export every enabled segment and nonempty enabled assembly, replacing managed outputs as needed. `--out-dir` changes the build location; it cannot target the project root, segments, assets or metadata. Project formats: STL, 3MF, OBJ, PLY, OFF and GLB (`--format`). All coordinates, including GLB, are millimeters; viewers assuming meter-based glTF units need scale adjustment. 3MF records the unit, so slicers import it at the right size.

Old output files remain when a part is disabled, removed, renamed or built in another format. They are derived artifacts; the source manifest and latest report define active outputs. A partial build's latest report covers its selection. The builder never silently cleans a directory or deletes source files.

## Incremental builds

`project plan` compares content fingerprints and actual output SHA-256 values without meshing. `project build` skips geometry generation, serialization and output writes when both match. Changing the arch span rebuilds the arch and assembly; unrelated segments stay untouched. Deleted/tampered outputs regenerate. Changed asset bytes invalidate dependent geometry.

Geometry keys depend on resolved dimensions and child geometry rather than arbitrary reference names. Identical renamed subgraphs can reuse cached geometry. Only needed dependency chains are evaluated. A parameter unused by a model does not invalidate it. Script/dependency version changes invalidate geometry caches. `--rebuild` rewrites selected outputs while still allowing geometry-cache reuse.

For repeated commands, keep one subprocess:

```powershell
cdcad serve
```

Write one JSON request per stdin line; read one JSON response per stdout line:

```jsonl
{"id":"resize","args":["project","set","my-demo","/params/span","70"]}
{"id":"plan","args":["project","plan","my-demo"]}
{"id":"build","args":["project","build","my-demo","--assembly","demo"]}
```

Responses contain `id`, `ok`, `result` (or `error`/`type`), and command seconds. Errors do not stop the worker. A request can supply a string `stdin` for commands accepting `-`, isolating them from subsequent protocol lines. Close stdin to stop. Commands run sequentially; there is no network service or Python execution endpoint. This avoids repeated geometry-library imports. See `examples/project-worker.py` for a complete client. Batch related edits with one `patch` to validate the result once.

## Project units

Set units when you create a blank project, for example `cdcad project init inch-fixture --units in`. Any [unit](REFERENCE.md#units) works, and an expression can name another: `"=5mm"`. Segments inherit the project units when their recipe omits `units`. Exports use millimeters.

## Revisions, editing and recovery

```powershell
cdcad project info my-demo
cdcad project set my-demo /params/span 75 --if-revision <revision-from-info>
cdcad project patch my-demo --file changes.json
cdcad project history my-demo
cdcad project restore my-demo last
```

Patch operations are `add`, `replace`, `remove`, `test` against `{project: manifest, segments: source_documents}`:

```json
[
  {"op":"test","path":"/project/params/span","value":60},
  {"op":"replace","path":"/project/params/span","value":70},
  {"op":"replace","path":"/segments/arch/solids/part/depth","value":14}
]
```

Mutations check schema, expressions and references before writing; a build checks geometry. Each edit saves a full before-state snapshot in `.cdcad/history/`. Several commands can work on one project at the same time: each takes its turn for the few milliseconds of reading or writing the sources, and builds compute without holding anybody up. When two builds overlap, the output of the newer edit stays. `--if-revision` rejects an edit based on a stale revision. Direct file edits do not participate in locking; finish them before invoking commands.

Each file is replaced atomically and multi-file mutations have a recovery journal; they are not one filesystem transaction. After an interrupted mutation use `project recover DIR --action rollback` or `--action commit`. The lock on `.cdcad/commit.lock` ends with the process that holds it, so a crash leaves nothing to clean up; the file itself stays. (Versions before 0.7 used `.cdcad/project.lock`; one left by a crash is still respected until you remove it.) Recovery keeps its journal until writes complete. A project created before the CDCAD rename that still has an unfinished `.agentcad/pending.json` is refused until you rename `.agentcad` to `.cdcad` while the project is idle.

`project history DIR [--limit N]` lists the saved snapshots, newest first (20 by default). Each entry has an `id`, the `action` that made it, the project revision before and after it, and `current` on the edit that produced the present state. `project restore DIR ENTRY` returns the project to the state saved before that entry, which undoes that edit and every later one; `last` means the newest entry. A restore is checked before anything is written, honours `--if-revision`, uses the recovery journal, and is added to history itself, so `restore last` twice returns to where you started. A segment source file that `remove` left on disk is never overwritten silently: if restoring would replace it with different content, move the file aside first. History is source snapshots, not a CAD undo solver; generated outputs are rebuilt by `project build`.

`project remove DIR NAME` rejects referenced parts. `--cascade` removes dependent assemblies and detaches dependents. Source files are retained. Changing a segment's logical `layer` does not move its source file; update its `path` in the same batch patch if desired. The new file is written and the old retained.

## Several agents on one project

Agents, people and scripts can work on one project folder together. Nobody has to: without a claim, nothing below exists and edits work as before.

```powershell
cdcad project status demo                                               # who holds what, what is free, which checks stand
cdcad project claim demo arch --as builder-1 --for "wider span" --wait 60   # gives a ticket, here arch-7-3fa1c2
cdcad project set demo /solids/part/depth 16 --segment arch --ticket arch-7-3fa1c2
cdcad project modify demo arch --edit "add hole on=front at=3,10 diameter=3 through" --ticket arch-7-3fa1c2
cdcad project release demo --ticket arch-7-3fa1c2                              # the next in line gets it
```

- **Different parts never wait for each other.** Only the milliseconds of a write are taken in turns.
- **The same part has a queue.** `claim` gives the part or a place in line; `wait` blocks until it is your turn (`--wait 60` answers after a minute at the latest). First come, first served. Two limits keep the queue moving: ask again within 5 minutes or lose your place, and take up your turn within 2 minutes when it comes. The answer lists what changed while you waited.
- **Claim everything you need in one command.** You get all of it or none, so two agents can't block each other for ever. `--ticket T` adds parts to a ticket only while they are free. `--all` takes the project. A part that doesn't exist yet can be claimed too, and assemblies are objects of their own.
- **What an edit touches is worked out from the edit.** Changing `/params/span` needs every part that uses `span`. If somebody holds one of them, nothing is written, and the error names the holder and the command that claims it all. Parts that merely move along, because they are attached, don't hold you up; they are listed as `affected`.
- **An edit without a ticket works while nobody holds the part.**
- **Claims end by themselves** when they are unused for longer than `--lease` (15 minutes) *and* somebody waits for the part or edits it. The old ticket is refused from then on, so an agent that comes back late can't overwrite newer work. Every command with the ticket, `wait` included, renews the lease. To free a stuck claim sooner: `project release demo --claim arch-7 --force`.
- Everybody sees the claim's name (`arch-7`); only its owner gets the ticket (`arch-7-3fa1c2`), which gives the right to edit. This prevents accidents, it is not access control.

### Checks while others edit

Put what a part must be into `specs/PART.json`, in the format of [`cdcad check`](REFERENCE.md); `project verify DIR PART --make` writes a first version from the part as it is. Positions are those of the placed part.

```powershell
cdcad project verify demo                          # runs the specs, keeps the results
cdcad project watch demo --check --wait 8h         # does so after every change; no model needed
cdcad project watch demo --since 41 --wait 60      # events after number 41: edits, claims, results
cdcad project report demo arch --result fail --note "legs too thin" --version 3f9c21ab04d1 --as checker-1
cdcad project ready demo                           # exit code 0 only when everything passes as it is now
```

Every result belongs to one version of the part and of its spec. After any change to the part, its values, its files or what it is attached to, the result is `stale`, which never counts as a pass. One `fail` for the current version outweighs any pass, until the same checker takes it back. `ready` wants a current pass for every enabled part **and assembly**, because parts that are right on their own can still collide: `clearances` and `no_collisions` in an assembly's spec check that. The version to report on comes with `build`, `status` and `watch`.

An edit made with a ticket brings `news`: what others found or changed around your parts since your last one. Checkers need no claim; `build --segment arch --out-dir checks` gives them the part to look at while the editor goes on.

### Undo and history

`history` shows who made each edit and which parts it touched. `restore DIR last --part arch` takes back the newest change to that part only, and leaves everybody else's work.

### Limits

All agents have to be on one computer and one operating system: the locks don't work across a network drive, or between Windows and WSL on the same folder. `.cdcad/team.db` holds claims, events and results, never geometry; deleting it loses nothing else. Two agents can't edit one part at the same moment. In `cdcad serve` and `cdcad mcp`, `wait` and `watch` answer at once with `retry_after`, because agents may share that process.

## Parts from existing files

```powershell
cdcad project put demo bracket --file bracket.stl
cdcad project features demo bracket
cdcad project modify demo bracket --edit "hole1 diameter=5" --edit "top offset=2"
```

`put --file` with a model file copies it into `assets/`, named by its content. `modify` takes the edits of `cdcad modify` for any part, whatever it is made from, and adds them to the part's recipe as a step (`edit1`, `edit2`, ...), so each number can still be changed with `project set`. Geometry is computed before anything is written; an edit that doesn't work leaves the project as it was. `--file-part NAME` picks one part of a 3MF or STEP file.

## Structural conventions

| Operation | Dimensions and origin |
|---|---|
| `arch` | `span` is clear opening width. `rise` defaults to span/2; `leg` defaults to 0. `thickness` adds to outer horizontal/vertical radii and sets post width. Overall width = span + 2×thickness; top Z = leg + rise + thickness. `depth` is along Y. `origin` offsets bottom-center. Elliptical arches have varying normal thickness. |
| `wall` | Length along X, height above Z=0, thickness centered on Y=0. `origin` offsets bottom-center. Cutouts use local X/Z coordinates. |
| `panel` | Local width/height `size` centered on the origin, thickness centered on its normal. `plane` defaults XY, optionally XZ/YZ. `center` places it in 3D. |
| `frame` | Centered rectangular frame; `size`, inset `border`, extrusion `depth`. Defaults to XZ. Border must leave a positive opening. |
| `beam` | Rectangular `size` about the centerline from `start` to `end`. `roll` rotates its cross section in degrees. End faces are normal to the line. |
| `drill` | Existing `input`, 3D `positions`, `radius`, `depth`, `axis` X/Y/Z (default Z). Positions are cylinder centers; extend cutters through the part. |
| `repeat` | Existing `input`, integer XYZ `counts`, XYZ `step`, `fuse` (true). At most 10,000 instances. |
| Profile `grid` | Existing 2D `input`, XY `counts`, XY `step`. Unions repeated profiles before extrusion. |

YZ panels map width→Y, height→Z, normal→+X. XZ panels map width→X, height→Z, normal→−Y. Curves are sampled. `schema` documents all recipe operations; `project schema` documents the manifest.

## Flatten for ordinary recipe builds

```powershell
cdcad project compile my-demo --set span=72 -o compiled.json
cdcad build compiled.json --out-dir exported
cdcad render compiled.json --solid @demo -o demo.png
```

The result is a regular namespaced recipe with placement, attachment and assembly graph nodes: segment `arch` becomes solid `@arch`, and its local nodes are `arch::name`. External asset paths in compiled recipes are absolute, and field expressions carry their parameter values. `compile` refuses to replace an existing file unless you pass `--force`. Existing mesh inspection, conversion, rendering and editing commands remain available.
