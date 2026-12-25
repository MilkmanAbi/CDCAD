"""Incremental project output planning and export."""
import hashlib
from pathlib import Path
import time

from . import team
from ._common import CADError, EXPORT_FORMATS, UNITS, VERSION, atomic_bytes, json_bytes, read_json, replace_file, staged_bytes
from .project_model import compile_project
from .project_store import METADATA_DIR, digest, project_lock, read_snapshot, revision


def build_state(path, warnings=None):
    """What the outputs were built from. It only lets unchanged ones be skipped; losing it means
    building everything again."""
    if not path.exists():
        return {"outputs": {}}
    try:
        state = read_json(path)
        if not isinstance(state, dict) or not isinstance(state.get("outputs", {}), dict):
            raise CADError("unexpected structure")
    except CADError:
        if warnings is not None:
            warnings.append(f"{METADATA_DIR}/build-state.json was unreadable; rebuilding every selected output")
        return {"outputs": {}}
    return {"outputs": state.get("outputs", {})}


def project_build(root, *, segments=(), assemblies=(), layers=(), overrides=None,
                  out_dir=None, format="stl", rebuild=False, plan=False):
    """Plan or build selected project outputs using the workspace cache."""
    from .build import recipe_source_paths, solid_bytes
    from .engine import Engine
    from .mesh import mesh_report

    if format not in EXPORT_FORMATS:
        raise CADError(f"Unsupported project export format: {format}")
    root = Path(root).resolve()
    started = time.perf_counter()
    state_path, warnings = root/METADATA_DIR/"build-state.json", []
    with project_lock(root):
        (state, order), previous = read_snapshot(root), build_state(state_path, warnings)
    recipe, selection, params = compile_project(root, state, overrides)
    requested = set(segments) | set(assemblies)
    for name in segments:
        if name not in selection or selection[name]["kind"] != "segment":
            raise CADError(f"No enabled segment: {name}")
    for name in assemblies:
        if name not in selection or selection[name]["kind"] != "assembly":
            raise CADError(f"No enabled assembly: {name}")
    for layer in layers:
        if layer not in state["project"]["layers"]:
            raise CADError(f"Unknown layer: {layer}")
        requested.update(n for n, e in selection.items() if e.get("layer") == layer)
    if segments or assemblies or layers:
        selection = {n: e for n, e in selection.items() if n in requested}
    if not selection:
        raise CADError("No enabled outputs selected; add segments or enable the relevant layers")
    output_root = Path(out_dir).resolve() if out_dir else (root/"build").resolve()
    # Managed build output must never overwrite source or workspace metadata.
    protected = [(root/folder).resolve() for folder in ("segments", "assets", METADATA_DIR)]
    sources = recipe_source_paths(recipe, root)
    if output_root == root or any(output_root.is_relative_to(p) for p in protected):
        raise CADError("Use build/ or a separate output directory, not project source/metadata folders")
    engine = Engine(recipe, root, cache_dir=root/METADATA_DIR/"cache")
    jobs, outputs, pending = [], [], []
    for name, entry in selection.items():
        relative = str(Path(entry["path"]).with_suffix("."+format))
        path = (output_root/relative).resolve()
        if not path.is_relative_to(output_root):
            raise CADError("Output path escapes build directory")
        if path in sources or any(path.is_relative_to(folder) for folder in protected):
            raise CADError(f"Export would overwrite or enter project source/metadata: {path}")
        key = digest({"node": engine.node_key("solids", entry["solid"]), "format": format,
                      "mm_factor": UNITS[recipe["units"]]})
        old = previous.get("outputs", {}).get(str(path))
        status = "build"
        if not rebuild and isinstance(old, dict) and old.get("key") == key and isinstance(old.get("sha256"), str) and path.is_file():
            try:
                with path.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() == old["sha256"]:
                        status = "unchanged"
            except OSError:  # somebody is replacing it right now
                pass
        jobs.append({"name": name, **entry, "path": str(path), "key": key, "status": status})
    if plan:
        return {"ok": True, "plan": True, "revision": revision(state), "units": "mm", "outputs": jobs,
                "warnings": warnings,
                "note": "Geometry not evaluated. Source-file bytes and output hashes checked."}
    for job in jobs:
        path = Path(job["path"])
        if job["status"] == "unchanged":
            outputs.append({k: v for k, v in previous["outputs"][str(path)].items() if k != "order"} | {"status": "unchanged"})
            continue
        mesh = engine.get("solids", job["solid"]).copy()
        mesh.apply_scale(UNITS[recipe["units"]])
        data = solid_bytes(engine, job["solid"], mesh, path, label=job["name"])
        report = {**job, "status": "built", "sha256": hashlib.sha256(data).hexdigest(), **mesh_report(mesh)}
        pending.append((path, data))
        outputs.append(report)
    # Others may have built meanwhile. Files are written beside their place first, so that the
    # lock is only held for the renaming, and nothing built from a later edit is replaced.
    staged = []
    try:
        for (path, data) in pending:
            staged.append((path, staged_bytes(path, data)))
        reports = {r["path"]: r for r in outputs}
        with project_lock(root):
            next_outputs = build_state(state_path)["outputs"]
            for path, tmp in staged:
                theirs = next_outputs.get(str(path))
                if isinstance(theirs, dict) and str(theirs.get("order", "")) > order and path.is_file():
                    reports[str(path)]["status"] = "superseded"
                    continue
                replace_file(tmp, path)
                next_outputs[str(path)] = {**reports[str(path)], "order": order}
            # What is still right for this edit counts as built from it, or a slow build of an
            # earlier edit could replace it.
            confirmed = [e for r in outputs if r["status"] == "unchanged" and isinstance(e := next_outputs.get(r["path"]), dict)
                         and e.get("key") == r["key"] and str(e.get("order", "")) < order]
            for entry in confirmed:
                entry["order"] = order
            if staged or confirmed:
                atomic_bytes(state_path, json_bytes({"outputs": next_outputs}))
    finally:
        for _, tmp in staged:
            tmp.unlink(missing_ok=True)
    superseded = [r["name"] for r in outputs if r["status"] == "superseded"]
    if superseded:
        warnings.append(f"The project was edited and built again meanwhile; kept the newer files of: {', '.join(superseded)}")
    report = {"ok": True, "version": VERSION, "revision": revision(state), "units": "mm",
              "parameters": params, "outputs": outputs, "trace": engine.trace,
              "built": len(pending)-len(superseded), "unchanged": len(outputs)-len(pending), "warnings": warnings,
              "seconds": round(time.perf_counter()-started, 6)}
    if engine.notes:
        report["notes"] = list(engine.notes)
    if team.active(root):  # for project report: what exactly was looked at
        from .verify import Versions
        keys = Versions(recipe, root)
        for output in outputs:
            output["version"] = keys.node_key("solids", output["solid"])[:12]
    atomic_bytes(root/METADATA_DIR/"last-build.json", json_bytes(report))
    return report
