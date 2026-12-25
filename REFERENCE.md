# CDCAD reference

Command details, the operation tables, and the rules for units, coordinates, expressions and file formats. The short version is in [README.md](README.md). Project folders are covered in [PROJECTS.md](PROJECTS.md), scripting and the Python builder in [SCRIPTING.md](SCRIPTING.md), and the workflow for coding assistants in [AGENTS.md](AGENTS.md).

## First model

```powershell
cdcad make box --size 40 25 6 -o block.stl
cdcad --pretty inspect block.stl --require-solid --density 1.24
cdcad render block.stl -o block.png
cdcad make --help
cdcad make cone --help
```

Dimensions default to millimeters. Pass `--units in` (or any other unit, see [Units](#units)) to model in other units, or give one number its own: `--size 2in 3/8in 10`. Exported coordinates use millimeters. `make` covers arch, wall, panel, frame, beam, box, cylinder, cone, sphere and torus; the flags come from the same operation table as recipes.

Check a part against a printer's build volume with `cdcad inspect block.stl --bed 150 150 150`. The report gains `bed_fit`: whether the part fits as modeled, whether it fits with the axes reassigned, and the clearance per axis in mm. `--require-fit` turns a part that fits in no axis-aligned orientation into an error, so a script can gate on it. `--density` (g/cm³; PLA is about 1.24) adds `mass_g`.

## Look before you print

```powershell
cdcad render part.stl -o part.png
cdcad render recipe.json -o part.png --solid lid --set width=90 --view iso --size 1200
```

`render` draws a PNG of the surfaces with their edges: by default a 2 x 2 sheet of the iso, front (from −Y), top (from +Z) and right (from +X) views, each with an axis triad, and the overall size in the corner. `--view sides` shows all six sides instead, and `--view` also picks one of `iso`, `front`, `back`, `left`, `right`, `top`, `bottom`. A `.json` input is a recipe: the solid (`--solid`, default the first export) is built in memory and nothing but the picture is written. It needs no OpenGL, so it works over SSH and in CI. Meshes over a million faces are simplified for the picture only.

`--cut y` takes away the half nearer to the viewer at the middle of the part and hatches the material that was cut; `--cut z=4.5` cuts at a position. A sheet of several views shows the same half in all of them, the one that iso shows, and the caption says which half is gone. It needs a closed model. `--labels` writes the names of the holes and bosses on the picture. The parts of a 3MF or STEP file get a colour each, and `--labels` then writes their names.

## The six sides as drawings

```powershell
cdcad views part.stl --text
cdcad views part.stl --side top --side front
cdcad views part.stl -o part.svg
cdcad views part.stl --text --map
```

`views` looks at each side straight on and reports its width and height, the flat levels that show with their depth, and the holes and bosses that show with their size and position. Take whichever form suits the reader:

| Form | For |
|---|---|
| JSON (default) | programs and agents |
| `--text` | plain sentences, one per level or feature |
| `--map [COLUMNS]` | adds each side as characters: a digit is a flat level, a letter a feature, `~` sloped or curved, `.` nothing |
| `-o part.svg` or `.png` | a dimensioned drawing; the SVG is true to size |

`at` counts from the lower-left corner of that side as you look at it, and depth inwards from the side. `right` and `up` say which model axes those are: on the back, right is -X. `model` is the centre in the file's own coordinates and `corner` is where the lower-left corner is in them. To edit, use the name; a position on a side is not a model coordinate.

A feature is listed only on the sides where its opening or top can be seen. Tilted features, and those whose ends are covered or internal, are listed by name at the end. `sloped_or_curved` is the share of a side that is not flat, so a high number means the levels don't tell the whole story: look at a picture.

## Units

The units are `um`, `mm`, `cm`, `dm`, `m`, `km`, `mil`, `in`, `ft`, `yd`, `pt` (1/72 in) and `pc` (12 pt). Longer names such as `inches`, `feet` or `thou` work too. Exported files are in millimetres whatever you type.

```powershell
cdcad units                                        # the list
cdcad units 3/8in                                  # in every unit
cdcad units 3/8in mm                               # in one
cdcad units part.stl                               # its size if the numbers are mm, in, cm...
cdcad units part.stl --from in -o fixed.stl        # it was drawn in inches: correct it
cdcad units part.stl --to in -o for-other-cad.stl  # write inches for a program that expects them
```

A length can carry its unit: `2in`, `2.5 mm`, `3/8in`, `1 3/8 in`. That works in the options of `make`, `extrude`, `modify`, `diff`, `edit`, `section`, `inspect --bed`, `render --cut` and `trace`, in `--set width=2in`, and as a parameter in a recipe. Elsewhere in a recipe write an expression: `"=2in + 3mm"`. A fraction of two whole numbers belongs to the unit after it, so `3/8in` is three eighths of an inch; to divide by a size, use parentheses: `12/(2in)`. Areas, volumes and angles have no such notation.

`--units in` on `inspect`, `features`, `views`, `render`, `modify`, `diff`, `edit` and `section` sets the unit of the plain numbers you type and of the report. `adopt --units in` writes a recipe in inches. A number with its own unit ignores `--units`.

STL, OBJ, PLY, OFF and GLB hold bare numbers, which CDCAD reads as mm. `cdcad units FILE` can't know what they were meant as; `plausible` lists the units that give a desktop-sized part. 3MF and STEP state their unit and are converted when read, so `--from` is only for one that states the wrong unit.

`--from` on a recipe changes what its plain numbers mean. Sizes with their own unit, imported models and DXF drawings stay as they are (`import` and `dxf` have a `units` field for the file's own unit). In a check, `fits` is always in mm. A recipe in `km` suits terrain, not small parts: a millimetre is 0.000001 km, too small to compute with.

## Files with several parts

`cdcad inspect assembly.3mf` lists the named parts of a 3MF or STEP file. `--part NAME` on `inspect`, `render`, `views`, `features`, `modify`, `diff` and `adopt` picks one, as does `"part"` on `import`. `modify --part lid` edits the lid and writes the other parts along unchanged, keeping their names if the output is 3MF or STEP. Without `--part`, `modify` makes one object of the file.

Features are numbered over what was loaded, so `hole1` of the whole file is not `hole1` of a part. Get the names with the same `--part` you edit with.

Support objects, objects marked as not printable and the modifier volumes of Bambu Studio and OrcaSlicer (negative parts, support blockers) in a 3MF are left out, and the report's `notes` say so. Modifiers written by other slicers are not recognised and count as material.

## Change an existing model

```powershell
cdcad features part.stl --image names.png
cdcad modify part.stl -o new.stl --edit "hole:3.2 diameter=4" --edit "boss1 height=12" --edit "top offset=2"
cdcad modify part.stl -o long.stl --stretch x 0 10
cdcad diff part.stl new.stl --image diff.png
cdcad adopt part.stl -o part.json
```

`features` finds round and hexagonal holes, slots, rounded pockets, round bosses and flat faces in a mesh file or recipe, in any direction, and names them (`hole1`, `slot1`, `boss1`, `top`). It reports measured sizes, centres, axes, depth, and whether a hole goes through. Rounded edges are summed up under `rounds`. Square pockets, cones and free-form surfaces are not listed; what doesn't fit is left out, not guessed.

Names are handed out by position, from low X to high X. They belong to one file: after an edit, run `features` again.

`modify` takes any number of edits, all naming features of the input file. An edit says who (`feature` with a name or list of names, `where` with `kind`, `diameter`, `tolerance` or `axis`, or `near` a point) and what:

| Feature | Changes |
|---|---|
| holes (`hole`, `hex`, `slot`, `pocket`) | `diameter` (round and hex), `depth` (blind holes), `move` or `to`, `remove` |
| `boss` | `diameter`, `height`, `move` or `to`, `remove` |
| flat face | `offset` along its normal; negative cuts in |

An edit can also add something: `add` with `hole`, `hex`, `slot`, `pocket`, `boss` or `shape` (a 2D profile, text or an SVG/DXF drawing).

```bash
cdcad modify part.stl -o new.stl --edit "add hole on=top at=10,20 diameter=5 through counterbore=9,5"
cdcad modify part.stl -o new.stl --edit "add hole on=front at=center circle=61 count=8 start=22.5 diameter=4.2 depth=15"
cdcad modify part.stl -o new.stl --edit "add hole at=0,5,60 direction=-1,0,-1 diameter=6 through"
cdcad modify part.stl -o new.stl --edit "add boss on=back at=20,24 diameter=16 height=6 hole=6 hole_depth=8"
cdcad modify part.stl -o new.stl --edit 'add shape on=top at=center text="REV B" letter=6 depth=0.5'
```

`on` is a flat face from `features`. `at` is the middle of the new feature: `[from left, from bottom]` of that side of the part, exactly the numbers `views` prints, or a model point `[x, y, z]`, or `center`. `circle` with `count` and `start`, or `grid` with `step`, make copies; `like=hole3` takes the size and depth of an existing hole or boss. `through` stops after the first wall, so a port in the front of a box leaves the back alone; `through=all` goes on. New features come after all other edits, in the order given. One that would hang over the edge of its face, miss the part, or come out where its depth says it shouldn't is refused; `overhang` allows the first. `cdcad modify --help` lists every form.

Short form on the command line: `hole1 diameter=5`, `hole1,hole2 remove`, `hole:3.2 diameter=4`, `hole1 move=5,0,0`, `@10,5,0 diameter=4`. JSON objects work too, and recipes use those in `edits`. The report's `changes` shows which features changed and by how much. `--within X0 Y0 Z0 X1 Y1 Z1` refuses the edit, writing nothing, when anything outside the box would change.

The order of the edits doesn't matter. A boss that moves takes the holes drilled into it along.

Limits: features marked `not_editable` (a boss on a curved surface, a hole that opens onto a step) are refused, and so is filling a hole whose wall has an opening that isn't a recognised hole; a hole that opens onto a cylinder, ball or cone is closed with that surface, on any other curved surface flat between its rim's points (a note says so), and a moved hole doesn't take its countersink along.

`stretch` cuts at a plane, moves the far side and fills the gap with the cross-section, so nothing is scaled. Choose a plane that misses the holes. `diff` compares two files or recipes where they stand and ignores differences thinner than `--tolerance` (0.01 mm). `adopt` writes a recipe that imports the file and has its hole and boss sizes and outer faces as parameters; until one changes, it builds the same shape.

STEP files can be imported when the B-rep kernel is installed. Transforms, booleans, cuts and fillets of them stay exact. `modify` and `stretch` work on meshes, so a STEP file written after them has flat faces.

## Change the inside

```bash
cdcad modify part.stl -o new.stl --edit "add channel path=-30,0,5;0,0,5;0,20,5 diameter=4 bend=6"
cdcad hollow part.stl -o shell.stl --wall 2 --open top
cdcad hollow part.stl -o light.stl --wall 2 --fill gyroid --cell 12 --thickness 1.2
cdcad inside light.stl --thinner-than 1
cdcad section light.stl --x 5
```

A channel is a round passage through model points, with bends of radius `bend` at its centre line (its diameter unless given, 0 for sharp corners). An end on the surface opens there, also on a slope; an end inside the material stays closed. If the channel would break out anywhere else it is refused, unless `overhang` says it may cross an opening. The report names the thinnest wall left around it.

`hollow` works on any closed solid, also an STL. Walls keep their thickness around every hole and pocket, not just the outside. It is computed on a grid of a third of the wall thickness: flat walls come out exact, curved ones within a few percent, and it refuses walls too thin for the size of the part. In a recipe, `"result": "core"` returns the space inside instead, so that you can intersect it with any `implicit` lattice and union that with the shell. Fine lattices make large files: a 120 x 70 x 95 mm part with 12 mm cells has a million triangles.

`inside` lists closed cavities, which trap resin or powder, and measures the wall straight in from evenly spread points of the surface. A thin spot smaller than the spacing of those points can be missed. After `hollow` it can also find thin webs between two parts of the hollow space, and places where the part was already thinner than the wall. `section` cuts at a plane and gives the size, centre and area of each piece of material and each opening, with the diameter of round ones.

## Start from a 3D scan

`cdcad scan part.ply` reads point clouds (PLY, XYZ, PTS, CSV, PCD; LAS with `pip install "cdcad[scan]"`) and scanned meshes (OBJ, PLY, STL, GLB, 3MF) as phone apps and scanners export them. On its own it reports what is there; `-o part.stl` writes a closed solid and `--points clean.ply` the cleaned points with their normals.

- Unit: scans rarely name theirs, and phones mostly use metres. Give it with `--from m`. Numbers that can't be millimetres are refused instead of guessed.
- Table: a flat surface with everything else on one side of it is taken as the floor and removed. The part then stands on z = 0, closed flat underneath. On a crowded table say `--floor yes`; `--floor no` leaves everything in. Without a floor, `--up y` gives the scan's upward direction (`--up=-y` for a negative one). GLB files have y up and metres by definition, and are read that way.
- Several things: `things` lists them with their size and place. `--pick 2` takes the second largest, `--crop X0 Y0 Z0 X1 Y1 Z1` a box of the scan's own coordinates.
- Place: the part is centred and turned square to the axes. `placed` is the 4 × 4 matrix that did it. `--keep-position` leaves the part where it was scanned.
- Detail: the grid follows the spacing of the points. `--detail 0.5` sets it.

`shapes` lists the planes, cylinders and balls the points lie on, largest first, with size, axis, centre and how far off the points are (`off_by`), and `distances` the gaps between parallel faces. An average over thousands of points is much finer than one point: with 0.05 mm of noise, bores of a test part came out within 0.02 mm. The list can miss features or split one in two, above all small and shallow ones: on that test part 19 to 25 of 26 round features were found, depending on the noise. A missing entry doesn't mean the feature is absent. Rounded edges with a small arc are far less certain; `arc_degrees` says how much of the circle was seen. Systematic errors of the scanner, such as a wrong scale, stay in.

Under `solid`, `points_to_surface` says how well the solid follows the points, `not_scanned_percent` how much of its surface no point supports, and `not_scanned` where. Those areas are smooth guesses. Edges come out slightly rounded, about as wide as the grid. Something thin that was seen from one side only has no inside, and is refused.

## Check against a specification

`cdcad check part.stl spec.json` compares a mesh, STEP file or recipe with what was asked for. A spec is a JSON object with any of:

| Entry | Meaning |
|---|---|
| `units`, `tolerance` | Unit of all numbers (default mm) and the allowance on each side of a plain number (default 0.1 mm) |
| `size` | `[x, y, z]`, `null` for a side that doesn't matter, or `{"z": 95}` |
| `volume`, `mass` | A plain number allows 0.1 %. `mass` in grams needs `density` in g/cm³ |
| `pieces`, `cavities` | Number of separate bodies and of closed hollows |
| `wall` | `{"min": 1.2}`: thickness measured straight in from 20,000 points of the surface. Sharp wedges run out to nothing; `"allow_percent": 0.5` forgives that share |
| `fits` | `[220, 220, 250]`, in any axis-aligned orientation |
| `features` | Holes, hexes, slots, pockets and round bosses: see below |
| `distances` | `{"between": ["hole1", "hole3"], "is": 48}`: between axes, or parallel faces, by the names of `cdcad features` |
| `clearances` | `{"between": ["lid", "box"], "gap": {"min": 0.2}}`: the narrowest gap between two parts of an assembly, or of a 3MF or STEP file |
| `no_collisions` | `true`: no two parts share space. `{"except": [["lid", "gasket"]]}` for pairs that are meant to |
| `matches` | `{"file": "scan.ply", "within": 0.3, "align": true, "units": "m"}`, also with `percent` and `allow_unscanned`: a scan or another model, relative to the spec's folder |

A value is a number, `[lowest, highest]`, `{"min": 1}`, `{"max": 9}` or `{"is": 5, "tolerance": 0.02}`. Unknown entries are refused, so that a typing mistake can't pass as a check.

A feature has a `kind` (default `hole`) and any of `diameter`, `across_flats`, `size`, `corner_radius`, `depth`, `height`, `through`, `axis`, `tolerance` and a `name` for the report. `"count": 4` asks for exactly four that fit the description; without a count there must be at least one. `at` lists positions, each of which needs its own feature: `[x, y, z]` of its centre with `null` for what doesn't matter, or two numbers with an `axis` of x, y or z. Positions count across the axis only, within `position_tolerance`.

Each line of the result is `pass`, `fail` or `not measured`, with the measured value and what was wanted. The command exits with 0 only when every line passes, so something that couldn't be measured never looks like success. `--image` marks the failed places.

`cdcad check part.stl --make spec.json` writes a spec that the model fulfils. Edit it into the requirements of the next version, or keep it to notice unwanted changes.

`cdcad check part.stl --against scan.ply --align --within 0.3` compares without a spec. The scan or model is moved onto the part first; only position and rotation change, never the scale. A part that looks the same from several sides can end up turned. `measured` is the percentage within the limit, `bias` is positive when the scan lies outside the model, and `worst` lists places.

- Against a scan, 95 % of the points must be within the limit (`--percent`), which leaves room for noise. A place where the points are off together, such as a hole of another size, fails the check however small its share is; `places_off` counts them. When more than 5 % of the model has no scan points near it, the line is `not measured`, and `not_scanned` says where. A part scanned on a table never shows its underside: if that is all that is missing, accept it with `--allow-unscanned 25`.
- Two models are compared both ways, so extra material counts too, and every bit must be within the limit.

## Slice into G-code

`cdcad slice part.stl -o part.gcode` drives a slicer that is installed on the computer: OrcaSlicer, Bambu Studio or PrusaSlicer. `--list` shows what it finds; `--slicer` takes a name or the path of the program. Meshes, STEP files and recipes all go in directly.

The settings come from exactly one place:

- `--settings project.3mf`: a project or sliced file saved in OrcaSlicer or Bambu Studio. Its printer, process and filament are used and its models are ignored, so one saved project serves every later part. PrusaSlicer takes an exported `config.ini` or one of its own G-code files.
- `--bed 220 220 250`: a plain Marlin printer with one nozzle. `--nozzle 0.6` and `--material PLA|PETG|ABS|ASA|TPU` refine it. The temperatures are common values, not those of your roll.
- `--printer P --process Q --filament F`: presets by name, for OrcaSlicer and Bambu Studio. OrcaSlicer 2.5 keeps its built-in presets in packed files, so presets that build on them need the project route.

`--layer`, `--infill`, `--walls`, `--supports` / `--no-supports`, `--brim` and `--temperature NOZZLE BED` change those settings, and `--set NAME=VALUE` reaches everything else by the slicer's own names. `--param` overrides a recipe parameter. The part is centred on the bed and keeps its orientation. Bed sizes and layer heights are in mm.

The slicer's exit code isn't trusted. The G-code is read back and refused, with nothing written, if it prints off the bed or above the printer, never sets a sensible nozzle temperature, contains commands that write to the SD card or the saved settings, has another size than the model, or lays down more plastic than the solid would hold. The report has layers, filament, time, temperatures and the share of each kind of line; `--image` draws the first, a middle and the last layer and a front view.

`cdcad gcode part.gcode` does the same for any G-code file or sliced 3MF, `--model part.stl` compares it with a model, `--bed X Y Z` gives the bed when the file doesn't say, and `--image p.png --layer 12` draws one layer. It exits with 2 when it lists `problems`. It can't tell whether a print will stick or succeed, and CDCAD never sends anything to a printer.

## Trace a picture

```powershell
cdcad trace photo.jpg --sheet a4 -o part.json --preview check.png
cdcad trace logo.png --width 40 --thickness 2 -o logo.stl
cdcad trace scan.png --dpi 300 -o gasket.svg
```

`trace` follows the outline of whatever stands out from the background and keeps its holes. The real size must come from one of `--sheet`, `--width`, `--height` or `--dpi`. With `--sheet`, lay the flat object on white paper on a darker surface, away from the paper's edge, and photograph it with all four corners in view; the slant is corrected. `--corners` gives the corners by hand. Look at `--preview`: it shows the straightened picture with the outline.

Traced curves are polygons that follow the pixels. For technical parts add `--regular`: every outline and opening that is a circle, a slot or a rectangle, with or without round corners, to within about a pixel becomes exactly that. The report lists them under `regular` with diameter or size, corner radius and centre, which is also a quick way to measure a part from its photo. Everything else stays as traced. The sizes are averages over the whole edge, but they are as good as the photo; round them to what was meant.

A photo sees the top edge of a thick object, which is nearer to the camera, so it traces slightly too large: about thickness / camera distance (a 10 mm part from 500 mm reads 2 % large). Shoot from further away, measure one side, and correct with `--offset`.

## Take an object out of its photo

`trace` needs an object that differs in brightness from an even background. For everything else, `cdcad cutout photo.jpg -o cut.png` first removes the background, and `cdcad trace cut.png --width 80 -o part.stl` goes on from there. It needs `pip install "cdcad[photo]"` (OpenCV).

The object is found by a small neural network, which you download once with `cdcad cutout --get-model small` (U²-Net small, 4.6 MB) or `large` (IS-Net, 179 MB, better in crowded pictures; its training pictures are offered for non-commercial use only, so stay with `small` for commercial work unless its authors agree). Nothing is downloaded without that command, the file is checked against a fixed SHA-256, and pictures never leave the computer. The files go to the user's cache folder, or to `CDCAD_MODELS`. Without a network, `--box X0 Y0 X1 Y1` around the object separates it by colour alone; that takes a dark shadow for part of it.

The network only says where the object is. Its edge, and the holes in it, come from the colours of the full-size picture, to a fraction of a pixel. `--preview check.png` shows the result: background dimmed, edge in red. To correct it:

- `--box X0 Y0 X1 Y1`: only this area.
- `--object X Y` and `--background X Y`: this pixel belongs to the object, or doesn't. Both can be repeated.
- `--no-holes`: keep the inside closed.

With `--sheet a4` the picture is straightened on the sheet the object lies on, as `trace` does, and the PNG carries its scale: `cdcad trace cut.png -o part.stl` needs no size. Shadows on the paper, which `trace --sheet` alone would add to the outline, are left out. Boxes and points are always pixels of the original photo.

`unclear_edge_percent` is the share of the edge where object and background have the same colour, so that its place is only estimated. The background's colours stay in the PNG, fully transparent; don't share it if they are private.

## Extrude a drawing

```powershell
cdcad extrude --path-data "M0 0 H40 V25 H0 Z M8 8 H16 V16 H8 Z" --height 6 -o plate.stl
cdcad inspect plate.stl --require-solid
```

The first path describes a 40 × 25 rectangle; the second path makes an 8 × 8 hole. The model is 6 mm tall. Literal paths default to even-odd fill, so nested contours become holes irrespective of direction.

Import a drawing:

```powershell
cdcad extrude examples/outline.svg --select plate --height 3 -o plate.stl
cdcad extrude examples/drawing.dxf --select OUTLINE --height 12 -o bracket.stl
```

Use `--force` to replace an existing output. Normal command results are compact JSON on stdout. Put `--pretty` before the command for indented JSON. Application errors are JSON on stderr with exit code 2: `{"ok": false, "error", "type", "hint"}`, where `hint` (when present) suggests the fix, such as the operation or property you probably meant. Argument usage errors are standard argparse text.

## Several heights from one drawing

```bash
cdcad layers drawing.dxf                      # what is in it: layers, sizes, areas
cdcad layers drawing.dxf -o part.stl --layer OUTLINE=5 --layer RIBS=5..12 --layer HOLES=cut --layer POCKET=cut:2
cdcad layers logo.svg -o logo.json --layer red=3 --layer "#0000ff=2"
```

Each `--layer` names a DXF layer, or an SVG id, group, Inkscape layer or colour. `5` is solid from 0 to 5, `5..12` from 5 to 12, `cut` goes through everything, and `cut:2` cuts from above and leaves a floor at height 2. Closed SVG shapes drawn as a line without a fill count too, as laser drawings have them. A DXF is read in the unit its header names, and the report says so. Writing to a `.json` file gives the recipe instead.

## Recipes

```powershell
cdcad build examples/svg-layers.json --out-dir models --report models/report.json
cdcad build examples/enclosure.json --out-dir models --set width=100 --set height=24
```

SVG shape IDs or DXF layers become named profiles. Extrude each profile with its own `height` and starting `z`, then fuse them. For engraved details, make a cutter and subtract it. The included SVG example creates a 3 mm plate and raises the badge to 7.5 mm.

Save this parametric plate as `recipe.json`, or pipe the document to CDCAD through stdin.

```json
{
  "version": 1,
  "units": "mm",
  "description": "A plate with one hole",
  "params": {"w": 60, "d": 40, "h": 6},
  "density": 1.24,
  "profiles": {
    "outline": {"op": "rectangle", "size": ["=w", "=d"], "radius": 3},
    "hole": {"op": "circle", "radius": 4, "center": [15, 0], "note": "M8 clearance"},
    "cut_outline": {"op": "difference", "inputs": ["outline", "hole"]}
  },
  "solids": {
    "part": {"op": "extrude", "profile": "cut_outline", "height": "=h"}
  },
  "exports": [{"solid": "part", "path": "part.stl"}],
  "checks": [{"solid": "part", "volume": {"min": 10000}, "size_z": {"approx": "=h"}, "fits": [220, 220, 250]}]
}
```

```powershell
cdcad validate recipe.json
cdcad --pretty resolve recipe.json --set h=10
cdcad build recipe.json --out-dir models --set h=10
Get-Content recipe.json -Raw | cdcad build - --out-dir models --force
```

Top-level fields: `version` (1), `units`, `description` (free text), `params`, `density` (g/cm³), `profiles`, `solids`, `exports` and `checks`. Every node may carry a `note`; notes are ignored by the geometry and by cache keys. `validate` also returns `warnings`: parameters no node uses, and nodes that no export or check reaches.

Input and default output paths are relative to the recipe file. For stdin they are relative to the current directory. `--base-dir` changes the input/default-output root. `--out-dir` sets the export root and rejects escaping paths; use it whenever you build a recipe you didn't write. `--target NAME` builds only exports of that solid and its dependencies; repeat the flag for multiple targets. Schema and graph checks still cover all nodes.

### Checks

`checks` is a list of assertions about solids, evaluated after meshing and before anything is written. A failing check stops the build with every failure listed. Each check names a `solid` and any of:

- `volume`, `area`, `size_x`, `size_y`, `size_z`: in recipe units (units³, units², units);
- `mass`: grams, using the recipe's `density`;
- `components`: number of separate pieces;

each as `{"min": a, "max": b}`, `{"approx": v}` (relative tolerance 0.001), `{"approx": v, "rel": r}` or `{"approx": v, "abs": a}`. Also `"is_volume": true` and `"fits": [x, y, z]` (mm; any axis-aligned orientation). Values may be `=expressions`. The build report lists every check with its measured value.

## Expressions

Values beginning `=` are arithmetic expressions with named parameters. Parameters can depend on one another in any order; a cycle is reported as `cycle a -> b -> a` and a missing name with a suggestion. Overrides apply to declared parameters and accept JSON numbers or strings beginning `=`.

- Operators: `+ - * / // % **` (powers are `**`; `^` is rejected with a hint), comparisons `< <= > >= == !=` (chains allowed), `a if cond else b`, `and`, `or`, `not`.
- Constants: `pi`, `tau`, `e`.
- Functions: `sin cos tan asin acos atan atan2 sinh cosh tanh sqrt cbrt exp log log10 log2 pow hypot abs sign min max clamp lerp smoothstep smin smax ceil floor round radians degrees`. Trigonometric functions use radians. `round` rounds half to even (`round(2.5)` is 2). `smin(a, b, k)` is a smooth minimum for blending implicit fields. `cdcad describe` lists them with one-line descriptions.

The parser accepts this list only, with no attributes, subscripts, strings, lambdas or keywords. Only after that check is the expression compiled, with no builtins available. An expression is at most 1024 characters, exponents written as numbers are at most 100, and results must be finite with magnitude at most 1e100.

**Field expressions** are properties that are formulas of variables rather than numbers: `f` of `implicit` (x, y, z) and `graph` (x, y), `f` and `base` of `function` (x or y), `x`/`y` of `curve` (t) and `x`/`y`/`z` of a sweep `curve` (t). They are written without `=` (a leading `=` is accepted), may use parameters, and are evaluated on whole grids with numpy. When a recipe is resolved, the parameters a field reads are written into it as numbers, so a resolved or compiled recipe is self-contained and a changed parameter changes the cache key.

Strings that are never expressions: `text` of `text`, `d` of `path`, SVG `ids`, DXF `layers` and notes, even when they begin with `=`.

## Edit STL files

```powershell
cdcad edit source.stl --scale 1 1 1.5 --rotate 0 0 90 --translate 10 0 0 --repair -o changed.stl
cdcad edit source.stl --cut-origin 0 0 12 --cut-normal 0 0 -1 -o shortened.stl
cdcad edit source.stl --faces 2000 -o simplified.stl
cdcad boolean difference body.stl cutter.stl -o drilled.stl
cdcad boolean union base.stl raised.stl -o fused.stl
cdcad split assembly.stl --out-dir components
cdcad section body.stl --z 5 -o section.svg   # or --x, --y; measures every outline and opening
```

`edit` applies scale → rotate → translate → repair → cut → simplify → convex hull, omitting steps you did not request. Use a recipe when another order is needed. The positive side of the cut plane is retained; normal `[0,0,-1]` retains the material below the plane. Capped cuts use Manifold and require solid inputs, including when the cut crosses a hollow region. `--no-cap` leaves the cut boundary open. Open mesh export needs `--allow-open`.

`split` writes one file per body. A hollow part (an outer shell with an inward-facing shell inside it) stays one body: each void goes with the smallest shell that contains it.

For a reproducible multi-step STL edit, see `examples/edit-mesh.json`, which imports the included `samples/enclosure.stl`. Rebuild that source with `cdcad build examples/enclosure.json --out-dir samples --force` if you change its parameters. Alternatively change the import path to the location of your own STL.

You can convert an existing mesh by changing the output extension, for example `cdcad edit part.stl -o part.3mf`. Mesh inputs support STL, 3MF, OBJ, PLY, OFF and GLB. Outputs support STL, 3MF, OBJ, PLY, OFF and GLB. Material, texture and scene hierarchy preservation is outside the scope of this geometry tool. OBJ files should contain their geometry inline; do not rely on material data.

## Operation reference

Run `cdcad describe` for the list and `cdcad describe OP` for one operation's properties, types, defaults and a working example. `cdcad schema` prints the exact, machine-readable JSON Schema (with descriptions); `recipe.schema.json` is a saved copy. The schema describes **resolved** recipes; expression strings are resolved by the CLI before validation. Unknown properties are rejected to catch misspellings, with a suggestion. The tables below are generated from the same catalog. Lengths are in recipe units and angles in degrees.

| 2D operation (profiles) | Required | Optional (default) |
|---|---|---|
| `rectangle` | `size` | `center` ([0, 0]), `radius` (0) |
| `circle` | `radius` | `center` ([0, 0]), `segments` (96) |
| `ellipse` | `radii` | `center` ([0, 0]), `segments` (96) |
| `regular_polygon` | `sides` | `radius`, `across_flats`, `center` ([0, 0]), `rotate` (0) |
| `polygon` | `points` | `holes` |
| `stroke` | `points`, `width` | `closed` (false), `cap` (round), `join` (round) |
| `slot` | `size` | `center` ([0, 0]) |
| `function` | `f`, `range` | `var` (x), `base` (0), `samples` (128) |
| `curve` | `x`, `y` | `t` ([0, tau]), `samples` (256) |
| `text` | `text` | `size` (10), `path`, `halign` (left), `valign` (baseline), `spacing` (1), `line_spacing` (1.2), `segments` (6) |
| `path` | `d` | `width`, `step` (0.5), `fill_rule` (evenodd) |
| `svg` | `path` | `ids`, `colors`, `outlines` (false), `step` (0.5), `flip_y` (true), `fill_rule` |
| `dxf` | `path` | `layers`, `tolerance` (0.05) |
| `trace` | `path`, and one of `sheet`, `width`, `height`, `pixel_size` | `corners`, `threshold` (automatic), `invert` (false), `holes` (true), `largest` (false), `regular` (false), `min_area`, `blur` (1), `tolerance`, `center` (true) |
| `union` | `inputs` | — |
| `difference` | `inputs` | — |
| `intersection` | `inputs` | — |
| `offset` | `input`, `distance` | `join` (round) |
| `transform` | `input` | `scale` ([1, 1]), `rotate` (0), `translate` ([0, 0]) |
| `hull` | — | `input`, `inputs` |
| `array` | `input`, `count` | `step` ([0, 0]), `rotate` (0), `center` ([0, 0]) |
| `grid` | `input`, `counts`, `step` | — |
| `arch_opening` | `span` | `rise` (span/2), `leg` (0), `segments` (64) |
| `arch` | `span`, `thickness` | `rise` (span/2), `leg` (0), `segments` (64) |
| `frame` | `size`, `border` | — |
| `spline` | `points` | `closed`, `width`, `cap` (round), `samples` (256) |
| `fillet` | `input`, `radius` | `corners` (all), `segments` (16) |
| `chamfer` | `input`, `distance` | `corners` (all) |

| 3D operation (solids) | Required | Optional (default) |
|---|---|---|
| `box` | `size` | — |
| `cylinder` | `radius`, `height` | `segments` (96) |
| `cone` | `radius`, `height` | `radius_top` (0), `segments` (96) |
| `sphere` | `radius` | `subdivisions` (3) |
| `torus` | `major`, `minor` | `segments` (96), `minor_segments` (48) |
| `polyhedron` | `points` | `faces` |
| `extrude` | `profile`, `height` | `z` (0), `twist` (0), `scale` (1), `slices` (auto) |
| `revolve` | `profile` | `angle` (360), `segments` (96) |
| `loft` | `sections` | `samples` (96) |
| `sweep` | `profile` | `points`, `curve`, `closed` (false), `frame` (rmf), `up` ([0, 0, 1]), `twist` (0), `scale` (1) |
| `implicit` | `f`, `bounds` | `resolution` (largest side/80), `level` (0) |
| `graph` | `f`, `x`, `y` | `base` (0), `samples` ([128, 128]) |
| `heightfield` | `path`, `size`, `height` | `base` (1), `max_samples` (256), `invert` (false), `flip_y` |
| `import` | `path` | `units` (recipe units; mm for STEP), `part`, `repair` (false) |
| `modify` | `input`, `edits` | see [Change an existing model](#change-an-existing-model) |
| `stretch` | `input`, `axis`, `at`, `by` | |
| `hollow` | `input`, `wall` | `open`, `fill` (`pattern`, `cell`, `thickness`), `resolution`, `result` (shell) |
| `union` | `inputs` | — |
| `difference` | `inputs` | — |
| `intersection` | `inputs` | — |
| `combine` | `inputs` | — |
| `transform` | `input` | `scale` ([1, 1, 1]), `rotate` ([0, 0, 0]), `translate` ([0, 0, 0]), `matrix` |
| `mirror` | `input` | `normal` ([1, 0, 0]), `origin` ([0, 0, 0]), `keep` (false) |
| `array` | `input`, `count` | `step` ([0, 0, 0]), `rotate` ([0, 0, 0]), `fuse` (true) |
| `repeat` | `input`, `counts`, `step` | `fuse` (true) |
| `hull` | — | `input`, `inputs` |
| `cut` | `input`, `origin`, `normal` | `cap` (true) |
| `repair` | `input` | `fill_holes` (true) |
| `simplify` | `input`, `faces` | — |
| `align` | `input`, `target` | `anchor` (bottom), `target_anchor` (top), `offset` ([0, 0, 0]) |
| `drill` | `input`, `positions`, `radius`, `depth` | `axis` (z), `segments` (64) |
| `panel` | `size`, `thickness` | `cutouts`, `plane` (xy), `center` ([0, 0, 0]), `radius` (0) |
| `wall` | `length`, `height`, `thickness` | `cutouts`, `origin` ([0, 0, 0]) |
| `frame` | `size`, `border`, `depth` | `plane` (xz), `center` ([0, 0, 0]) |
| `arch` | `span`, `thickness`, `depth` | `rise` (span/2), `leg` (0), `segments` (64), `origin` ([0, 0, 0]) |
| `beam` | `start`, `end`, `size` | `roll` (0) |
| `fillet` | `input`, `radius` | `edges` (all), `segments` (24) |
| `chamfer` | `input`, `distance` | `edges` (all) |
| `smooth` | `input` | `sharp_angle` (60), `smoothness` (0), `refine` (4), `edge_length` |

Each node also requires `op`. References point to nodes in the same namespace, except a solid's `profile` and loft sections which reference `profiles`. Forward references are allowed; cycles are rejected. Difference subtracts all later inputs from the first. Intersection keeps the overlap of all inputs. `hull` takes `input` or `inputs`.

### Notes on the maths-driven operations

- `function`: with `var` x the region lies between y = f(x) and y = `base` over `range`; with `var` y it lies between x = f(y) and x = `base`, the shape `revolve` needs. `base` may itself be a formula of the same variable. Where f crosses the base the region splits into lobes.
- `curve`: `samples` points of (x(t), y(t)) for t in `t` (default 0 to tau), joined into a closed outline. A self-intersecting curve is filled even-odd (the inner pentagon of a pentagram is empty).
- `graph`: the surface is sampled on a `samples` = [nx, ny] grid over the `x` and `y` ranges; the solid reaches down to the flat `base`, and the build stops if f touches or dips below it.
- `implicit`: inside is f < `level` (0). The field is meshed by Manifold's level set (marching tetrahedra on a body-centred cubic grid) with grid spacing `resolution` (default: the largest side of `bounds` / 80); the result is clipped and closed by `bounds`. At most 4 million grid cells. Features thinner than about two cells vanish.
- `sweep`: path from `points` or a parametric `curve` ({x, y, z, t, samples}). With `frame` rmf the profile follows rotation-minimising frames (the double reflection method of Wang, Jüttler, Zheng and Liu, 2008); a closed path spreads the leftover twist evenly so the ends meet. With `frame` up, profile Y stays as close to `up` as the path allows and profile X points outward along the path's normal, so on a helix around Z a profile drawn like a revolve profile (X radial, Y axial) stays radial; this suits threads and springs. `twist` adds roll; `scale` changes size linearly to the end (open paths only).
- `extrude` with `twist` or `scale`: the outline is stacked in `slices` layers (default one per 5° of twist), each rotated about and scaled from the origin.
- `revolve` with `angle` below 360 leaves flat end faces; profile points on the axis are merged.
- `text`: `size` is the height of capital letters (measured on the font's H). The bundled font is a subset of DejaVu Sans with Latin, Greek and common maths symbols; `path` uses any TrueType/OpenType file instead. No kerning is applied.
- `polyhedron`: faces may wind either way (they are made consistent); polygon faces are fanned into triangles, so give convex faces. Without `faces`, the convex hull of the points.
- `mirror`: reflects in the plane through `origin` with `normal`; `keep` unions the reflection with the original.
- `array`: copy i is rotated by i × `rotate` and then moved by i × `step`, so rotate [0, 0, 360/n] with no step is a polar pattern. Profiles take a single angle and a rotation `center`.

## Coordinates, units and source formats

- Recipe dimensions use `mm` by default, or any other [unit](#units). Exported coordinates are always **millimeters**. STL has no unit metadata; 3MF output declares millimeters. Mesh inspection and quick mesh editing assume their input coordinates are already mm; 3MF input is converted from the file's declared unit.
- Extrusions start at Z=0 by default and grow upward. Rectangles, circles and ellipses are centered on their `center` (default `[0,0]`). Primitive boxes, cylinders, cones, spheres and tori are centered on the origin. This differs deliberately from extrusion's Z origin.
- Coordinates are right-handed, and extrusion grows along +Z. Transforms use the origin as pivot and apply scale, then rotation, then translation. Rotation is fixed-axis XYZ Euler in degrees; a positive Z rotation turns +X toward +Y. Matrices act on homogeneous column vectors. A `cut` keeps the side its `normal` points toward.
- SVG physical dimensions and `viewBox` are respected at 96 PPI; a unitless pixel is 25.4/96 mm. SVG transforms are applied. The Y axis is flipped by default for right-handed CAD coordinates, which can produce negative Y positions. Use a profile transform to move it. Import precision is limited by SVG parsing and curve sampling.
- Only filled SVG geometric shapes are imported. A filled open path or polyline is closed the way SVG renderers fill it; subpaths that enclose no area are skipped. Stroke-only SVG, text, CSS clipping, masks and filter semantics are not modeled. Convert text/strokes to filled outlines first. Selection uses shape IDs, not group IDs. SVG elements are unioned; holes must be contours inside the same path with an appropriate fill rule. Literal `path` nodes still need `Z` (or a stroke `width`) on each subpath.
- DXF supports LINE, ARC, CIRCLE, ELLIPSE, SPLINE, LWPOLYLINE and planar POLYLINE contours. It reads modelspace at Z=0; nested closed contours use even-odd fill. Layer selection ignores case, as DXF does. Open/dangling segments and unsupported selected entities are rejected. Select clean layers or explode blocks/text first. Coordinates use recipe units; `$INSUNITS` is not automatically applied. Endpoint gaps are not automatically snapped closed. DXF bulges/curves are flattened with `tolerance`.
- Heightfields accept grayscale images (8- or 16-bit, or 32-bit float in [0,1]; colour images use their luminance) or a 2D `.npy` array of normalized values in `[0,1]`. Black is `base`; white is `base+height`. Base must be positive. The result includes a flat bottom and sidewalls. Pictures keep their on-screen orientation: the top row of the picture is the high-Y edge. Arrays follow numpy's meshgrid convention instead: row 0 is the Y=0 edge. `flip_y` overrides either. Images may be resampled to `max_samples` along the longer dimension. `relief.png` and `heightfield.json` are included.
- 3MF input reads the core specification: objects with meshes or components, build items and their transforms, components in other model parts (production extension `p:path`, as written by Bambu Studio and PrusaSlicer), and the model unit. Colours, materials and print settings are ignored. 3MF output is a single millimeter object, byte-identical for identical meshes.
- Loft takes one hole-free contour per strictly increasing Z section. It resamples boundaries and connects them with triangles; sharp corners can change and extreme changes can self-intersect. Matching contour shapes work best. Subtract holes afterward. Revolve takes a hole-free 2D polygon with X≥0, with X as radius and Y as height.

## Build planning and reports

```powershell
cdcad capabilities
cdcad build recipe.json --out-dir models --cache-dir .cad-cache --report models/build.json
cdcad build recipe.json --out-dir models --cache-dir .cad-cache --force --set h=8
cdcad build recipe.json --out-dir models --dry-run
```

The engine builds only exported dependency chains, memoizes shared nodes, and performs planar holes/offsets before triangulation when you model them that way. Native Manifold performs mesh booleans. Curves expose sampling controls rather than forcing huge meshes. Heightfields and graphs use indexed grid meshes built with numpy.

The optional disk cache stores profiles as WKB and meshes as compressed NumPy arrays with pickle disabled. Keys include the node, recursive dependencies, source-file bytes, recipe units, a hash of the package's code and bundled font, and dependency versions. Changed dimensions or source contents invalidate dependent nodes; notes do not. Corrupt cache entries are recomputed. Cache read/write and hashing have overhead; this is most useful for repeated builds with expensive shared subgraphs. No performance comparison to other CAD tools is claimed.

Reports include mesh bounds, extents, volume, surface area, center of mass, component count, watertightness, winding, output SHA-256, per-node inclusive timing/cache hits, `warnings`, and with a `density`, `mass_g`. A cache hit at a parent skips evaluating its children, so those children do not appear in that run's trace. Export reports use mm, mm² and mm³. Stdout is one JSON object; `--report` writes a pretty-printed copy.

`validate` and `--dry-run` check syntax, schema, expressions and graph references only. A real build evaluates source files, geometry and checks. Selected exports are all computed and checked before models are written. Each file is replaced atomically, but a multi-file build is not a filesystem transaction: a disk error can leave some exports written. Existing models require `--force`; a report file is overwritten when explicitly requested.

## Mesh validity and scope

Normal exports require a nonempty, finite, watertight, consistently wound positive-volume mesh. STL and 3MF bytes are also reloaded and checked after rounding and vertex merging, before writing. Boolean inputs require solid meshes. These checks do not certify freedom from self intersections, overlapping shells, adequate wall thickness, printer tolerance, or suitability for engineering use. `combine` can retain overlapping shells; use `union` to fuse solids. Prefer overlapping volumes over point/edge contact.

Repair merges vertices, removes duplicate/degenerate faces, fixes normals, and fills simple triangle/quad holes supported by Trimesh. It does not reconstruct arbitrary missing surfaces. Simplification is approximate and can change dimensions or topology; normal export validation still applies. This tool edits triangles, rather than recovering parametric CAD features from STL.

CDCAD uses polygonal profiles and triangle meshes, with an optional exact OpenCascade kernel (`pip install cdcad[brep]`) for solids built from primitives, plain extrusions, booleans, mirror, cut, transforms, fillets and chamfers. Other solids stay meshes. STEP export writes exact curved faces from the kernel and planar faces otherwise. A sketch constraint solver, a feature tree and STEP import are outside the model.

## Examples and tests

The editable project in `projects/arch-demo/` holds its source segments; `cdcad project build projects/arch-demo` generates its parts into the ignored `build/` folder. Structural recipes are `examples/structural-wall.json`, `examples/structural-bridge.json`, and `examples/structural-panel.json`. `examples/project-worker.py` demonstrates the persistent subprocess protocol.

- `enclosure.json`: parametric enclosure with mounting holes, raised walls and a boss.
- `svg-layers.json`, `dxf-layers.json`: drawing regions assigned different heights.
- `paths.json`: curved SVG paths with a hole and a buffered instruction path.
- `loft.json`: tapered adapter with a through bore. `revolve.json`: lathed knob.
- `heightfield.json`: raster relief with a solid base.
- `edit-mesh.json`: imported enclosure, side port, height cut and rotation.
- `function-vase.json`: a vase from a radius formula, without Python.
- `twisted-vase.json`: a lobed wall extruded with twist and taper.
- `spring.json`, `torus-knot.json`: sweeps along a helix and a closed knot.
- `gyroid.json`: a sheet-gyroid block from an implicit field.
- `surface-plot.json`: z = sin(r)/r as a printable plot.
- `nameplate.json`: engraved text, mounting holes, density and checks, exported as 3MF.
- `vase.py`, `ripple.py`, `design-sweep.py`, `wheel.py`: the same ideas from Python, the last one with the recipe builder.
- `samples/`: prebuilt STLs and build reports from the original examples.

```powershell
python -m pip install ".[test]"
python -m pytest tests -q
```

Tests check analytic volumes (extrusions, booleans, frustums, tori, partial revolves, sweeps, implicit spheres, graphs), the expression language and its sandbox, units, topology, SVG transforms/fill rules, DXF layers, 3MF round trips with units and components, heightfield orientation and precision, source-change cache invalidation, malformed inputs, output guards, checks, rendering, the MCP server, the Python builder, every catalog example and every example recipe. See [TEST_RESULTS.md](TEST_RESULTS.md) for the recorded runs.

The pytest configuration puts the source tree first on the import path, so both `pytest` and `python -m pytest` test the checkout even when another copy of CDCAD is installed in the environment. `python -m pip install .` installs a snapshot: after you change the source, reinstall it, or install once with `python -m pip install -e . --no-deps`, so that the `cdcad` command runs the code you are editing. `cdcad capabilities` reports the `package` directory that is running.

Geometry backends: [Trimesh](https://trimesh.org/trimesh.html), [Manifold](https://github.com/elalish/manifold) (booleans, cuts and level sets), [Shapely](https://shapely.readthedocs.io/en/stable/), [mapbox-earcut](https://pypi.org/project/mapbox-earcut/), [svgelements](https://pypi.org/project/svgelements/), [ezdxf](https://ezdxf.readthedocs.io/) and [fontTools](https://fonttools.readthedocs.io/).
