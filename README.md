# CDCAD

> Installing CDCAD from pip
```sh
pip install cdcad
```

CDCAD is a small command-line tool that changes existing STL files and builds new ones from numbers, formulas, drawings, photos and 3D scans. You describe the part in a JSON file, an SVG, a picture or a bit of Python, and it writes the mesh and tells you whether that mesh is a closed solid. The name is short for CLI-driven CAD.

```sh
cdcad make box --size 40 25 6 -o block.stl
cdcad build examples/spring.json --out-dir models     # a formula in, a spring out
cdcad render examples/gyroid.json -o gyroid.png       # look at it first, no viewer needed
```

![Example recipes rendered by cdcad render](https://raw.githubusercontent.com/MilkmanAbi/CDCAD/main/gallery.png)

**CDCAD isn't trying to be another OpenSCAD, so please don't compare the two.** OpenSCAD is for writing a part as code, and it's great at that. CDCAD is a whole design pipeline: a sketch, photo, scan or existing model goes in, and a checked, printable part comes out, with as much of the work in between automated as possible. The CAD is just one step of it.

## From a photo or a scan to G-code

Most of the work on a part happens before and after the modelling: getting the thing off a photo or out of a scan, cleaning it up, checking that it is what was asked for, and preparing the print. CDCAD does that part in one go. This takes a photo of a plate lying on a sheet of paper (a rendered one, so that the true sizes are known), straightens it, cuts the plate out without its shadow, turns the outline into exact circles and slots, resizes a hole, adds a boss, checks the result against a written spec, draws it, and slices it:

```sh
cd examples/photo-to-print
cdcad run steps.txt        # about five seconds
```

The lines in `steps.txt` are ordinary commands, and each one works on its own:

```sh
cdcad cutout photo.jpg -o cut.png --sheet a4 --preview check.png     # background and shadow gone, true scale
cdcad trace cut.png --thickness 6 --regular -o blank.stl             # reports a circle 11.70 across (12 in truth), and so on
cdcad modify blank.stl --edit "hole1 diameter=10" -o part.stl
cdcad check part.stl spec.json                                       # every line: pass, fail or not measured
cdcad slice part.stl --bed 220 220 250 --material PETG -o part.gcode
```

A 3D scan starts like this instead:

```sh
cdcad scan desk.ply --from m                                         # what's in it, and the sizes of its faces and holes
cdcad scan desk.ply --from m -o part.stl --points clean.ply          # a closed solid, upright, without the table
cdcad check model.stl --against clean.ply --align --within 0.3 --allow-unscanned 25
                                                                     # how well a model you made fits; the underside wasn't scanned
```

`cutout` needs `pip install "cdcad[photo]"` and, to find the object by itself, one download with `cdcad cutout --get-model small`. `slice` drives an OrcaSlicer, Bambu Studio or PrusaSlicer you have installed, then reads the G-code back and refuses it when it leaves the bed or doesn't match the model. Nothing is ever sent to a printer.

## What it's for

Automating the dull part of making models. In practice that's parts that come out of maths (a vase whose radius follows a sine wave, a spring, a gyroid, holes on a computed circle, a plot of z = f(x, y)), parts you want to regenerate with a different number, and images you want to turn into relief or outlines you want to extrude.

You can type all of it by hand. For a one-off that works, but it's a lot of typing, and the commands are really there so that scripts, Makefiles and other programs can do the typing for you. That includes coding assistants: every command speaks JSON and explains its errors, so an assistant can write a recipe, look at a render of it and fix it.

I built it to kinda just accelerate making STLs for school projects. That's it. I write a function - it makes a STL.

## Changing a model you already have

Someone hands you an STL and wants the screw holes bigger and the box 10 mm longer. There's no sketch to go back to, so:

```sh
cdcad features samples/enclosure.stl --image names.png       # what's in there: hole1, boss1, top...
cdcad modify samples/enclosure.stl -o new.stl --edit "hole:4 diameter=5" --edit "top offset=4" --stretch x -20 10
cdcad modify samples/enclosure.stl -o port.stl --edit "add hole on=front at=40,9 diameter=6 through"
cdcad diff samples/enclosure.stl new.stl --image diff.png    # green was added, red was removed
```

The holes, slots, bosses and flat faces are found by measuring the mesh. An edit touches only the features it names, and stretching doesn't scale anything, so holes stay round and walls keep their thickness. `diff` tells you what really changed, and `--within` refuses an edit that reaches outside a box you give. `cdcad adopt part.stl -o part.json` turns the file into a recipe with its hole sizes as parameters.

The inside works the same way. These cut a bent cooling channel through a solid part, hollow it to 2 mm walls with a lattice, and then check what no outside view shows:

```sh
cdcad modify part.stl -o cooled.stl --edit "add channel path=-30,0,5;0,0,5;0,20,5 diameter=4 bend=6"
cdcad hollow part.stl -o light.stl --wall 2 --open bottom --fill gyroid --cell 12 --thickness 1.2
cdcad inside light.stl --thinner-than 1      # closed cavities and thin walls
```

To understand a part before touching it, `cdcad views part.stl --text` describes its six sides in plain words: how big, what's flat and how deep, which holes sit where. `-o part.svg` draws the same thing with dimensions, and `cdcad render part.stl --cut y -o cut.png` shows the inside.

## What it isn't

It isn't a CAD system and doesn't try to compete with one. If you want parametric CAD in Python, look at CadQuery or build123d. CDCAD has no sketch constraints, no feature tree, and only a small preview page as a GUI. It has fillets and chamfers, on profiles and on solids, and an optional exact kernel for the solids a recipe builds from primitives. Everything else works on triangle meshes, where a curve is a polygon with as many sides as you ask for. It writes STEP so that a result can be opened in another CAD program, and with the exact kernel it reads STEP too.

It doesn't design anything for you either. There's no "describe what you want" mode: it does what the recipe says. The one place with machine learning is `cdcad cutout`, where a small network finds the object in a photo. It runs on your computer, and `--get-model` is the only thing in CDCAD that downloads anything.

It doesn't promise that a print will work. It checks that a mesh is watertight and has a positive volume, `cdcad check` compares sizes, holes, walls and the fit on the build plate with a spec, and `cdcad gcode` finds G-code that can't be right. Overhangs, supports and whether it sticks are for you to look at.

## Install

You need Python 3.11 or newer. Install it from PyPI, ideally inside a virtualenv:

```sh
python -m pip install cdcad
cdcad --version
```

The dependencies (numpy, scipy, trimesh, shapely, manifold3d and a few more) come along automatically. For the development version, install from GitHub instead: `python -m pip install git+https://github.com/MilkmanAbi/CDCAD.git`. To work on it, clone the repo and run `python -m pip install -e ".[test]"`.

## Things to try

The examples are in the repo, so run these from a clone.

By hand:

```sh
cdcad make box --size 40 25 6 -o block.stl
cdcad inspect block.stl --density 1.24
cdcad extrude --path-data "M0 0 H40 V25 H0 Z M8 8 H16 V16 H8 Z" --height 6 -o plate.stl
```

Every command prints one JSON object on stdout (put `--pretty` before the command to indent it). The report for the box says `"is_volume": true`, `"volume": 6000.0` and, with the density of PLA, `"mass_g": 7.44`. The plate is a 40 x 25 rectangle with an 8 mm square hole, because a contour inside another one counts as a hole.

With a recipe. This is a JSON file of named profiles and solids, where any value starting with `=` is arithmetic on the parameters:

```json
{
  "version": 1,
  "params": {"w": 60, "d": 40, "h": 6},
  "profiles": {
    "outline": {"op": "rectangle", "size": ["=w", "=d"], "radius": 3},
    "hole": {"op": "circle", "radius": 4, "center": ["=w/4", 0]},
    "plate": {"op": "difference", "inputs": ["outline", "hole"]}
  },
  "solids": {"part": {"op": "extrude", "profile": "plate", "height": "=h"}},
  "exports": [{"solid": "part", "path": "part.stl"}],
  "checks": [{"solid": "part", "size_z": {"approx": "=h"}, "fits": [220, 220, 250]}]
}
```

```sh
cdcad validate recipe.json
cdcad render recipe.json -o plate.png
cdcad build recipe.json --out-dir out
cdcad build recipe.json --out-dir out --set w=90 --set h=10 --force
```

The first build makes a 60 x 40 x 6 plate, the second a 90 x 40 x 10 one. `checks` are assertions about the result: a failing one stops the build before anything is written. Expressions have the usual maths functions (`sin`, `atan2`, `sqrt`, `hypot`, `exp`, `log`, `min`, `clamp`, `smoothstep` and more), comparisons and `a if c else b`, and nothing else: a recipe has no way to reach Python.

`cdcad describe` lists every operation, and `cdcad describe sweep` (or any other) shows its properties with a working example.

## Shapes from formulas

These need no Python, just a recipe:

- `function` is the area under y = f(x), or between x = f(y) and the axis, which `revolve` turns into a vase or a knob. `examples/function-vase.json` is the vase below without a script.
- `curve` is a closed outline (x(t), y(t)): gears, cams, roses, lobed shapes.
- `graph` is the solid under z = f(x, y). `examples/surface-plot.json` prints sin(r)/r.
- `implicit` is the solid where f(x, y, z) < 0, which gives spheres, blobs (`smin` blends them) and gyroids. `examples/gyroid.json` is a block of gyroid lattice.
- `sweep` runs a profile along a 3D path or a parametric curve, for springs, threads, pipes and knots. `examples/spring.json` and `examples/torus-knot.json` use it.
- `extrude` can `twist` and `scale` as it rises (`examples/twisted-vase.json`), and `text` makes labels from a bundled font (`examples/nameplate.json`).

## Fillets, chamfers and exact solids

Fillets and chamfers work on profiles (`fillet`, `chamfer`) and on solids (`fillet`, `chamfer` with `edges`: `all`, `convex` or `concave`). A concave fillet fills the seam where two parts meet, which is what turns a union into one piece. Splines (`spline`), smooth lofts and smooth sweeps curve through their points. `smooth` turns a faceted solid into a curved one.

With the optional OpenCascade kernel, solids built from primitives, plain extrusions, booleans, mirror, cut and transforms are exact. Their fillets sit on the real edges, and their STEP files keep the true curved faces:

```sh
python -m pip install "cdcad[brep]"
```

```json
{
  "version": 1,
  "description": "A block with a pin through its top, rounded where they meet",
  "params": {"w": 30, "d": 20, "h": 8, "pin": 5, "round": 1},
  "solids": {
    "block": {"op": "box", "size": ["=w", "=d", "=h"]},
    "pin": {"op": "cylinder", "radius": "=pin", "height": 10},
    "raised": {"op": "transform", "input": "pin", "translate": [0, 0, 2]},
    "body": {"op": "union", "inputs": ["block", "raised"]},
    "part": {"op": "fillet", "input": "body", "radius": "=round", "edges": "concave"}
  },
  "exports": [{"solid": "part", "path": "bracket.step"}, {"solid": "part", "path": "bracket.stl"}],
  "checks": [{"solid": "part", "is_volume": true, "size_z": {"approx": 11, "abs": 0.01}}]
}
```

If OpenCascade refuses a radius where a face is too narrow, the build halves it and says so in the report's `notes`. Without the extra, the same recipe still builds, on meshes.

## A local page

`cdcad gui` opens a page on 127.0.0.1 where you edit a recipe, set its parameters, validate, build and preview it. It calls the same JSON API that scripts and coding assistants can use (`GET /api` describes it). Nothing leaves your machine. Use `--no-browser` to print the address only, or `--port 0` for a free port.

## From Python

`examples/vase.py` samples a radius formula every 1.5 mm and revolves the outline. `examples/ripple.py` saves a numpy height map and turns it into a relief. `examples/design-sweep.py` builds one plate at three thicknesses and checks each volume against the formula. The recipe builder writes the same JSON recipes with less typing:

```python
from cdcad import Recipe

r = Recipe(params={"w": 60, "d": 40, "h": 6}, density=1.24)
p = r.p
plate = r.rectangle([p.w, p.d], radius=3) - r.circle(4, center=[p.w/4, 0])
part = plate.extrude(p.h).rename("plate")
r.export(part, "plate.stl")
report = r.build("out")            # the same report as cdcad build
mesh = r.mesh(part, w=90)          # a trimesh mesh, with an override
r.render(part, "plate.png")
```

`examples/wheel.py` builds a spoked wheel with 3, 5 and 8 spokes this way and prints each one's mass.

## From an image or a drawing

```sh
cdcad build examples/heightfield.json --out-dir models
cdcad extrude examples/outline.svg --select plate --height 3 -o plate.stl
cdcad layers drawing.dxf -o part.stl --layer OUTLINE=5 --layer RIBS=5..12 --layer HOLES=cut
```

A grayscale image becomes a relief. Black is the base thickness and white is the base plus the height you set, and the picture keeps the orientation you see on screen. 16-bit PNGs keep their precision, so a slow gradient doesn't show steps. SVG and DXF outlines get extruded. From an SVG only filled shapes are read, so strokes and text are ignored. 

A photo of a flat part becomes an outline at its true size. Lay the part on a sheet of paper, get all four corners in the picture, and run:

```sh
cdcad trace examples/bracket-photo.jpg --sheet a4 -o bracket.json --preview check.png
```

The paper gives the scale and corrects the slant. Logos and scans work with `--width` or `--dpi`. When the background is anything but plain, or the part throws a shadow, run `cdcad cutout` first. CDCAD doesn't guess depth from photos; for that, scan the part.

## Projects

For something made of several parts there are project folders. Each part is its own small recipe, and the project holds the shared parameters, layers, placements and named assemblies. Builds are incremental: in the arch demo, changing the span rebuilds the two outputs that depend on it and leaves the other three alone.

```sh
cdcad project init demo --template arch-demo
cdcad project build demo
cdcad project set demo /params/span 70
cdcad project build demo          # rebuilds arch and demo, skips the rest
cdcad project restore demo last   # takes that edit back
```

Every edit saves a snapshot, so `project history` lists them and `project restore` goes back to one. [PROJECTS.md](https://github.com/MilkmanAbi/CDCAD/blob/main/PROJECTS.md) has the rest.

### Several agents at once

A project can have many hands on it. Agents on different parts work side by side; for the same part there's a queue:

```sh
cdcad project claim demo arch --as builder-1 --wait 60    # the part, or a place in line; gives a ticket
cdcad project modify demo arch --edit "add hole on=front at=3,10 diameter=3 through" --ticket arch-1-3fa1c2
cdcad project release demo --ticket arch-1-3fa1c2                # next, please
cdcad project watch demo --check --wait 8h                # meanwhile: re-check every change against its spec
cdcad project ready demo                                  # does every part and assembly pass, as it is right now?
```

A crashed or forgotten agent loses its claim after 15 quiet minutes when somebody else needs the part, and can't overwrite newer work afterwards. A check result counts only for the exact version it was made on, and an assembly's spec can demand that no two parts collide. Working alone, you never see any of this and it costs nothing.

## From scripts and coding assistants

Commands exit 0 on success, or 2 with a JSON error on stderr that usually carries a `hint` ("Did you mean 'cylinder'?"), so any language can drive it. A recipe can come in on stdin (`cdcad build -`). Each `cdcad` call imports numpy, scipy and the rest, which takes half a second or more, so put a sequence of commands into one call:

```sh
cdcad run -c "modify part.stl -o new.stl --edit 'hole1 diameter=5'" -c "diff part.stl new.stl" -c "inside new.stl"
```

`cdcad run steps.txt` takes the same lines from a file. The Python API and `cdcad serve`, which keeps one process running and takes one JSON request per line, avoid the start-up time too. See [SCRIPTING.md](https://github.com/MilkmanAbi/CDCAD/blob/main/SCRIPTING.md).

For assistants, `cdcad guide` prints a one-page manual, and the loop that works is: write the recipe, `validate`, `render` and look at the picture, then `build`. [AGENTS.md](https://github.com/MilkmanAbi/CDCAD/blob/main/AGENTS.md) spells it out. `cdcad mcp` runs a Model Context Protocol server, so an MCP client can call CDCAD as tools and see the renders; register it as a stdio server with command `cdcad` and argument `mcp`.

## Limits

- Booleans need closed solids. CDCAD won't write a mesh that isn't one unless you pass `--allow-open`.
- Curves are polygons, 96 sides by default. Raise `segments` where it shows.
- `loft` and `sweep` can self-intersect when the shape changes a lot or a path bends tighter than the profile, and nothing checks for it beyond the closed-solid test.
- `implicit` meshes on a grid, so features smaller than its `resolution` disappear.
- STL has no units, so everything is written in millimetres. 3MF records millimetres. You can type and read `in`, `cm`, `mil` and others (`--units in`, or `3/8in` in an option and `"=3/8in"` in a recipe), and `cdcad units part.stl --from in -o fixed.stl` rescues a file made in the wrong unit.
- DXF input handles lines, arcs, circles, ellipses, splines and polylines in the XY plane. Open or dangling contours are rejected rather than repaired.
- The exact kernel is optional (`pip install cdcad[brep]`). It covers primitives, extrusions of plain profiles, booleans, mirror, cut, transforms, and fillets and chamfers. Any other solid is a mesh, and its fillets are morphed facets, not exact faces.
- The tests run in CI on Linux, macOS (Intel and Apple Silicon) and Windows, with Python 3.11, 3.13 and 3.14, both with and without the optional kernel. [TEST_RESULTS.md](https://github.com/MilkmanAbi/CDCAD/blob/main/TEST_RESULTS.md) has the notes from local runs.
- A scan knows only what the scanner saw. `cdcad scan` closes the rest smoothly and says where, and its edges come out slightly rounded. For an exact part, rebuild it from the measured sizes.
- A valid mesh isn't a good print. The checks are about the mesh, not about any printer.

## More

[REFERENCE.md](https://github.com/MilkmanAbi/CDCAD/blob/main/REFERENCE.md) covers every command, flag and file format. `cdcad describe`, `cdcad schema` and `cdcad capabilities` print the supported operations straight from the code. Changes are in [CHANGELOG.md](https://github.com/MilkmanAbi/CDCAD/blob/main/CHANGELOG.md). Tests are `python -m pytest` and take a couple of minutes.

CDCAD is licensed under the GPL v3. See [LICENSE](https://github.com/MilkmanAbi/CDCAD/blob/main/LICENSE). The bundled DejaVu Sans font (a subset, in `cdcad/fonts`) has its own permissive licence next to it.

## Credits

CDCAD stands on other people's work. None of the code below is copied into this repository; pip installs it, or you do.

| Used for | Project | Licence |
|---|---|---|
| Numbers, geometry, fitting | [NumPy](https://numpy.org), [SciPy](https://scipy.org), [Shapely](https://github.com/shapely/shapely) (with GEOS, LGPL-2.1), [NetworkX](https://networkx.org) | BSD-3-Clause |
| Meshes | [trimesh](https://github.com/mikedh/trimesh), [fast-simplification](https://github.com/pyvista/fast-simplification) | MIT |
| Solid booleans | [Manifold](https://github.com/elalish/manifold) | Apache-2.0 |
| Triangulation | [mapbox-earcut](https://github.com/skogler/mapbox_earcut_python) | ISC |
| Drawings, fonts, schemas | [ezdxf](https://ezdxf.mozman.at), [svgelements](https://github.com/meerk40t/svgelements), [fontTools](https://github.com/fonttools/fonttools), [jsonschema](https://github.com/python-jsonschema/jsonschema) | MIT |
| Pictures | [Pillow](https://python-pillow.org) | MIT-CMU |
| Exact solids, optional | [Open CASCADE](https://dev.opencascade.org) through [cadquery-ocp](https://github.com/CadQuery/OCP) | LGPL-2.1 with exception; Apache-2.0 |
| Photos, optional | [OpenCV](https://opencv.org), with its GrabCut | Apache-2.0 |
| LAS scans, optional | [laspy](https://github.com/laspy/laspy) | BSD-2-Clause |

The networks that `cdcad cutout --get-model` downloads, which are not part of CDCAD:

| Model | From | Terms |
|---|---|---|
| `small` | U²-Net (u2netp), [Qin et al. 2020](https://github.com/xuebinqin/U-2-Net) | Apache-2.0, the licence of the project |
| `large` | IS-Net, [Qin et al. 2022](https://github.com/xuebinqin/DIS) | The code is Apache-2.0. The training pictures (DIS5K) are for non-commercial research and education only, and the project doesn't say what that means for the network. Ask the authors before commercial use |

Both come as the ONNX files published by [rembg](https://github.com/danielgatis/rembg) (MIT), whose way of preparing pictures for them CDCAD follows. The slicers are separate programs that CDCAD starts: [OrcaSlicer](https://github.com/SoftFever/OrcaSlicer), [Bambu Studio](https://github.com/bambulab/BambuStudio) and [PrusaSlicer](https://github.com/prusa3d/PrusaSlicer), all AGPL-3.0. The idea of closing scans with a Poisson equation is from [Kazhdan, Bolitho and Hoppe 2006](https://hhoppe.com/proj/poissonrecon/).
