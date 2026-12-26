# Cross-platform verification

## CDCAD 0.7.0 (local runs, 2026-12-26)

- Windows on ARM64, CPython 3.14: 758 passed. Linux under WSL, with the B-rep kernel: 817 passed. CPython 3.11 under WSL with the oldest supported OpenCV: 759 passed, 61 skipped.
- Several agents on one project were tested with scripted processes, up to eight at a time, not with real AI agents.
- Not run locally: macOS (CI covers it), projects on network drives, real phone LiDAR files, E57 files, and an actual print of the G-code.

## CDCAD 0.6.0 (local runs, 2026-11-30)

- Windows on ARM64, CPython 3.14.10, newest dependencies from PyPI (pip 26.3, numpy 2.5.5, scipy 1.18.1, trimesh 5.2.2, manifold3d 3.5.5, Pillow 13.0.0): 326 passed, 23 skipped. The skips are the 22 B-rep tests, because cadquery-ocp has no Windows ARM64 wheel, and the POSIX file-mode test. `pip check` found no conflicts.
- Before the mesh fillet fix, the same run failed `test_docs` on the README's exact-solids example, as CI did on every platform without the kernel. The new `test_concave_fillet_stays_solid_when_written` fails without the fix and passes with it.
- `python -m build` with setuptools 84 made a wheel and sdist that pass `twine check --strict`; the wheel holds the bundled font and both licence files. setuptools warns that `cdcad.fonts` is not a listed package, which is harmless because `package-data` ships the files.
- cadquery-ocp 8.0.1.1.0 has wheels for CPython 3.11, 3.13 and 3.14 on win_amd64, macOS x86_64 and arm64, and manylinux_2_28 x86_64, so every brep job in the CI matrix can install it.
- Not run locally: the B-rep kernel (CI covers it on every platform), macOS, Linux, and the dependency lower bounds. `manifold3d>=3.4` was checked against the manifold3d Python bindings source, not installed.

## CDCAD 0.5.0 (local runs, 2026-11-15)

- Windows x64, CPython 3.13.14, dependencies pinned by `requirements-tested.txt`: 286 passed, 1 skipped (the POSIX file-mode test) in about two minutes. New suites cover the regressions fixed in 0.5.0, the expression language, every new operation against analytic volumes, every catalog example, every example recipe and its checks, rendering, `describe`/`guide`, the Python builder, the MCP server (scripted JSON-RPC sessions) and the snippets in README, REFERENCE, PROJECTS and SCRIPTING.
- A wheel built with `pip wheel .` contains the bundled font and both licence files, and declares `License-Expression: GPL-3.0-only`. Installed with `--no-deps` into a fresh virtualenv beside the pinned dependencies, it ran `--version`, a text extrusion with the bundled font exported as 3MF, a render of that 3MF and `capabilities` from a directory outside the source tree.
- `project build --format 3mf` on the arch demo wrote five closed 3MF solids.
- All 3.11-incompatible f-string forms were searched for with a token scan (none found); Python 3.11 itself was not run locally. CI runs 3.11 and 3.13 on Linux, macOS and Windows.
- Not run: macOS and Linux locally, the dependency lower bounds in `pyproject.toml`, and the MCP server inside a real MCP client (it was exercised with scripted JSON-RPC only).

## Earlier runs

- Windows x64 with CPython 3.13.14: 62 tests passed.
- Ubuntu 24.04 x64 under WSL, on the Linux filesystem with CPython 3.12.3: 62 tests passed. The installed CLI generated and inspected a solid box from outside the source tree.
- macOS Apple Silicon and Intel are configured in the CI matrix. They had not run when this was written; see the 2026-11-14 entry below for the first run.

## 2026-11-14 audit run (local runs at `40c42f7`)

- Windows x64, CPython 3.13.14, pinned dependencies: 104 passed, 1 skipped (the POSIX file-mode test).
- Ubuntu 24.04 under WSL2 on the ext4 filesystem, CPython 3.12.3, dependencies from `requirements-tested.txt` installed into a scratch directory: 105 passed, 0 skipped. This run executes the POSIX file-mode test.
- A non-editable `pip install --no-deps .` into a clean Windows environment, then `cdcad --version`, `make box`, `inspect --require-solid --bed 150 150 150 --require-fit`, `capabilities` and `project init`, `set`, `history`, `restore` from outside the source tree: all behaved as expected.
- GitHub Actions, first run (commit `9228624`, which adds the README and examples): all 8 jobs passed. That is ubuntu-24.04, macos-15, macos-15-intel and windows-2025, each with Python 3.11 and 3.13. 108 tests passed on Linux and macOS; Windows passed 107 and skipped the POSIX file-mode test.
- A fresh virtualenv with `pip install git+https://github.com/MilkmanAbi/CDCAD.git` pulled the newest dependencies (numpy 2.5.4, scipy 1.18.1, trimesh 5.2.1, shapely 2.2.0, manifold3d 3.5.5), and `cdcad --version`, `make box`, `inspect` and `extrude --path-data` then worked from an empty directory.
- Not run: the dependency lower bounds declared in `pyproject.toml`.

## CDCAD 0.3.0 verification

Verified on Windows x64 with CPython 3.13.14 and the pinned dependencies.

- 60 tests passed, including 56 existing modeling and project cases.
- Built all 11 standalone example recipes, producing 12 valid solid exports.
- Reloaded all 17 archived STLs and verified that each is a closed, consistently wound, positive-volume mesh.
- Installed the package wheel and ran the command outside the source directory.
- Built three plate variants from computed hole centers and checked each mesh volume against its analytical polygonal volume.
- Ran the project worker through an initial build, a dimensional edit and an unchanged rebuild. Those passes rebuilt 5, 2 and 0 outputs.

## 0.2.0 historical verification

Full suite on Windows x64, CPython 3.13.14:

```text
python -m pytest tests -q
56 passed in 40.93s
```

The 24 additional test cases cover arch dimensions (including odd curve sampling counts), wall/panel cutouts in all planes, frames, oriented beams, drilling, 2D grids, 3D repeats, expression-derived integer counts, required cutout properties, content-cache reuse across renamed subgraphs, project creation/duplication/placement/fusion, unchanged rebuilds and source edits, layer selection, dynamic assembly membership, output tampering, revision conflicts, batch patch failure isolation, array-index assignment, attachment propagation/cycles, source-path protection, locks, removal and recovery, flattened recipe equivalence, CLI primitives, imported recipe asset paths, and persistent-worker error/stdin isolation.

The complete package contained **17 saved STL files** at the time, including the original nine, three structural examples and five outputs from the editable arch project (those five are generated into the project's ignored `build/` folder and are not in the repository). Every file was reloaded from disk and checked as a watertight, consistently wound positive volume. See `samples/all-stl-verification.json`.

The arch demo's measured in-process build was 0.334 seconds for five outputs. An unchanged build took 0.173 seconds with **zero geometry evaluations and zero model output writes**. Changing only the arch span rebuilt the arch and fused assembly while retaining the other three outputs (0.235 seconds). See `samples/project-benchmark.json`. These are illustrative local measurements, exclude interpreter startup/imports, and are not performance guarantees. The persistent worker example was also run successfully through init, build, edit, rebuild and unchanged rebuild.

`projects/arch-demo/` contains the editable source and all generated parts. `structural-preview.png` is a direct triangle rendering of the saved models. Project source edits validate schema/parameters/dependencies before writing; builds validate geometry. The tool does not perform self-intersection certification, tolerance analysis, general CAD constraint solving or structural engineering analysis.

## Prior 0.1 verification

Environment: Windows x64, CPython 3.13.14. Exact installed dependency versions are recorded in `requirements-tested.txt`.

```text
python -m pytest tests -q
32 passed in 25.91s
```

The suite exercises analytic volumes for holes, extrusions, unions, differences, intersections, lofts, revolves and heightfields; physical SVG units, inherited transforms and fill rules; SVG circle closure precision; DXF layers, circles and chained LINE contours; capped cuts through both solid and hollow regions; mesh repair, simplification, sections, split components, unit conversion and reflection transforms; safe arithmetic expressions, schema errors, cyclic/missing references, stdin JSON and error exit codes; lazy target selection and in-memory memoization; disk cache hits, source/parameter invalidation and corrupt-cache recovery; overwrite/path guards and validation before multi-export writes; and serialized STL rejection of coincident edge contacts.

All eight included recipe workflows were built successfully, producing nine STL files. Every saved STL was independently reloaded from disk and checked as a watertight, consistently wound positive volume. Full results are in `samples/stl-roundtrip-verification.json`; build reports and SHA-256 output hashes are in `samples/*-report.json`.

The sample workflows completed in roughly 0.09–0.57 seconds each inside an already running Python interpreter in this environment. These measurements include the content-addressed cache's writes and STL serialization checks; they exclude Python startup and importing packages. They are example measurements, not performance guarantees or comparisons to other CAD tools. Reports retain the paths from the original verification workspace.

The preview is a simple orthographic triangle rendering of the actual exported meshes. It is illustrative and does not establish dimensional tolerances, self-intersection freedom, printability or engineering suitability. Geometry checks do not replace design review. See REFERENCE.md for supported formats and limitations.
