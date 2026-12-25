"""CLI for project folders and source edits."""
import argparse
import copy
import json
import os
from pathlib import Path

from ._output import add_units
from .. import team
from .._common import CADError, EXPORT_FORMATS, UNITS, atomic_bytes, document_path, json_bytes, parse_sets, read_json, read_stdin_json
from ..project_build import project_build
from ..project_model import compile_project, project_schema, safe_name, segment_file
from ..project_store import (
    METADATA_DIR, apply_patch, history_report, history_snapshot, init_project, load_state, mutate,
    pointer_parent, recover as recover_project, revision, restore_part, segment_recipe, snapshot, undo_parts,
)
from ..schema import ANCHOR

MODEL_FILES = tuple("."+f for f in EXPORT_FORMATS)


TEAM = """When several agents work on one project:
  cdcad project claim demo arch --as builder-1 --for "wider span" --wait 60     gives a ticket such as arch-7-3fa1c2
  cdcad project set demo /solids/part/depth 16 --segment arch --ticket arch-7-3fa1c2
  cdcad project release demo --ticket arch-7-3fa1c2
Agents on different parts never wait for each other. Claim all the parts you need in one command."""


def add_parser(subparsers):
    p = subparsers.add_parser("project", help="Editable project folders with layers, segments and assemblies")
    p.set_defaults(handler=execute)
    s = p.add_subparsers(dest="project_command", required=True)
    s.add_parser("schema", help="Print the project manifest schema")
    init = s.add_parser("init", help="Create an empty or working demo project")
    init.add_argument("directory")
    init.add_argument("--name")
    add_units(init)
    init.add_argument("--template", choices=["blank", "arch-demo"], default="blank")
    for name, help_text in (("info", "Show the project manifest and revision"),
                            ("check", "Validate project sources and references")):
        sp = s.add_parser(name, help=help_text)
        sp.add_argument("directory")
    for name in ("build", "plan"):
        sp = s.add_parser(name, help="Incremental build" if name == "build" else "Explain which outputs need rebuilding")
        sp.add_argument("directory")
        sp.add_argument("--segment", action="append")
        sp.add_argument("--assembly", action="append")
        sp.add_argument("--layer", action="append")
        sp.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                        help="Override a declared dimension; repeatable")
        sp.add_argument("--out-dir")
        sp.add_argument("--format", choices=EXPORT_FORMATS, default="stl")
        sp.add_argument("--rebuild", action="store_true", help="Rewrite selected outputs while still using geometry cache")
    history = s.add_parser("history", help="List the saved before-edit snapshots, newest first")
    history.add_argument("directory")
    history.add_argument("--limit", type=int, default=20, help="Newest entries to show (default: 20)")
    compile_p = s.add_parser("compile", help="Flatten the project into a standalone recipe")
    compile_p.add_argument("directory")
    compile_p.add_argument("-o", "--output", required=True)
    compile_p.add_argument("--force", action="store_true", help="Replace an existing output file")
    compile_p.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                           help="Override a declared dimension; repeatable")
    edits = {
        "layer": "Create, enable, or disable a layer",
        "put": "Add or replace a segment",
        "duplicate": "Copy a segment into a new part",
        "place": "Set a segment transform",
        "attach": "Align a segment to another part by bounds anchors",
        "detach": "Remove a bounds attachment",
        "stitch": "Define a named assembly",
        "set": "Edit a value by JSON pointer",
        "patch": "Apply and validate a group of source edits",
        "modify": "Edit a part's holes, bosses and faces by name, or add some, whatever it is made from",
        "remove": "Remove a segment or assembly from the manifest",
        "restore": "Return the project to the state saved before a history entry",
    }
    for name, help_text in edits.items():
        sp = s.add_parser(name, help=help_text)
        sp.add_argument("directory")
        sp.add_argument("--if-revision", help="Reject an edit unless this project revision is current")
        sp.add_argument("--ticket", help="Your ticket from project claim, when several agents work on the project")
        sp.add_argument("--as", dest="who", metavar="NAME", help="Your name for the history")
        if name in ("layer", "put", "place", "attach", "detach", "stitch", "remove"):
            sp.add_argument("name")
        if name == "layer":
            sp.add_argument("--enabled", choices=["true", "false"], default="true")
        elif name == "put":
            group = sp.add_mutually_exclusive_group(required=True)
            group.add_argument("--file", help="Segment recipe JSON (- reads stdin), or an STL, 3MF, STEP, ... file, which is copied into assets/")
            sp.add_argument("--file-part", metavar="NAME", help="Only this part of a 3MF or STEP file with several")
            group.add_argument("--spec", help="One solid operation as JSON; wrapped as a part recipe")
            sp.add_argument("--solid", default="part")
            sp.add_argument("--layer", default="structure")
            sp.add_argument("--replace", action="store_true")
            sp.add_argument("--translate", nargs=3, type=float)
        elif name == "duplicate":
            sp.add_argument("source")
            sp.add_argument("name")
            sp.add_argument("--layer")
            sp.add_argument("--translate", nargs=3, type=float)
        elif name == "place":
            for field in ("translate", "rotate", "scale"):
                sp.add_argument("--"+field, nargs=3, type=float)
        elif name == "attach":
            sp.add_argument("target")
            sp.add_argument("--anchor", choices=ANCHOR["enum"], default="bottom")
            sp.add_argument("--target-anchor", choices=ANCHOR["enum"], default="top")
            sp.add_argument("--offset", nargs=3, type=float, default=[0, 0, 0])
        elif name == "stitch":
            group = sp.add_mutually_exclusive_group(required=True)
            group.add_argument("--members", nargs="+")
            group.add_argument("--layers", nargs="+")
            sp.add_argument("--mode", choices=["union", "combine"], default="union")
        elif name == "set":
            sp.add_argument("pointer", help="JSON pointer into project.json, or a segment document with --segment")
            sp.add_argument("value", help="JSON literal; bare =expression is also accepted")
            sp.add_argument("--segment")
        elif name == "patch":
            sp.add_argument("--file", required=True, help="Patch array against {project: manifest, segments: documents}; - for stdin")
        elif name == "modify":
            sp.add_argument("part")
            sp.add_argument("--edit", action="append", default=[], metavar="EDIT", help="As in cdcad modify, for example \"hole1 diameter=5\"; names from project features")
            sp.add_argument("--stretch", nargs=3, metavar=("AXIS", "AT", "BY"), help="Afterwards lengthen the part by BY at the plane AXIS=AT")
        elif name == "remove":
            sp.add_argument("--cascade", action="store_true", help="Remove dependent assemblies/attachments too")
        elif name == "restore":
            sp.add_argument("entry", help="An id from project history, or 'last' to undo the newest edit")
            sp.add_argument("--part", action="append", metavar="NAME", help="Only this part or assembly; with 'last', to before its own newest change")
    f = s.add_parser("features", help="The holes, bosses and faces of a part, with the names project modify takes")
    f.add_argument("directory")
    f.add_argument("part")
    f.add_argument("--faces", type=int, default=6, help="Flat faces to list")
    add_team_parsers(s)
    recovery = s.add_parser("recover", help="Resolve a write interrupted by a crash")
    recovery.add_argument("directory")
    recovery.add_argument("--action", choices=["rollback", "commit"], required=True)
    return s


def add_team_parsers(s):
    """Several agents on one project; alone, none of these are needed."""
    c = s.add_parser("claim", help="Reserve parts for your edits, or join the queue for them", epilog=TEAM,
                     formatter_class=argparse.RawDescriptionHelpFormatter)
    c.add_argument("directory")
    c.add_argument("parts", nargs="*", metavar="PART", help="Parts or assemblies, also ones you are about to create")
    c.add_argument("--all", action="store_true", help="The whole project")
    c.add_argument("--as", dest="who", metavar="NAME", help="Your name, for others to read")
    c.add_argument("--for", dest="why", metavar="TEXT", help="What you are going to do, for others to read")
    c.add_argument("--lease", default="15m", metavar="TIME", help="Unused for this long, the claim may go to someone who waits (default 15m)")
    c.add_argument("--ticket", help="Add the parts to this ticket instead, if they are free")
    c.add_argument("--wait", default="0", metavar="TIME", help="Wait up to this long for your turn (default: just join the queue)")
    w = s.add_parser("wait", help="Wait in the queue until the parts are yours")
    w.add_argument("directory")
    w.add_argument("--ticket", required=True)
    w.add_argument("--wait", default="60", metavar="TIME", help="Longest wait before answering (default 60s); you keep your place")
    r = s.add_parser("release", help="Give your parts to the next in line, or leave the queue")
    r.add_argument("directory")
    r.add_argument("--ticket")
    r.add_argument("--claim", metavar="NAME", help="End somebody else's stuck claim, by its name from status")
    r.add_argument("--force", action="store_true", help="Needed with --claim")
    o = s.add_parser("status", help="Who holds what, who waits, what is free, and which checks stand")
    o.add_argument("directory")
    l = s.add_parser("watch", help="Follow what others do: edits, claims and check results")
    l.add_argument("directory")
    l.add_argument("--since", type=int, metavar="N", help="Events after this one (last_event of the previous answer); without it, only new ones")
    l.add_argument("--part", metavar="NAME", help="Only what concerns this part or assembly")
    l.add_argument("--wait", default="60", metavar="TIME", help="Answer after this long at the latest (default 60s)")
    l.add_argument("--check", action="store_true", help="Run the specs of whatever changes, until the time is over (8h is fine)")
    v = s.add_parser("verify", help="Check parts and assemblies against specs/NAME.json and keep the results")
    v.add_argument("directory")
    v.add_argument("parts", nargs="*", metavar="PART", help="Default: everything that has a spec")
    v.add_argument("--make", action="store_true", help="Write specs that describe these parts as they are, to edit")
    v.add_argument("--force", action="store_true", help="Replace existing specs with --make")
    t = s.add_parser("report", help="Keep the result of your own check of a part")
    t.add_argument("directory")
    t.add_argument("part")
    t.add_argument("--result", required=True, choices=["pass", "fail"])
    t.add_argument("--version", metavar="KEY", required=True, help="The version you looked at, from project build, status or watch")
    t.add_argument("--note", metavar="TEXT", help="What you found; needed for a fail")
    t.add_argument("--as", dest="who", metavar="NAME", required=True, help="Your name; one result is kept for each name and part")
    y = s.add_parser("ready", help="Whether every enabled part and assembly passes its checks as it is now")
    y.add_argument("directory")


def modify_part(root, args):
    from ..project_parts import modify
    from ..units import parse
    from .existing import _edit_lengths, parse_edit
    if args.if_revision and args.if_revision != revision(snapshot(root)[0]):
        raise CADError("Revision conflict: project changed since it was read")
    unit = snapshot(root)[0]["project"]["units"]
    edits = [parse_edit(text, unit) for text in args.edit]
    if unit != "mm":  # a recipe's numbers are in the project's unit
        edits = [_edit_lengths(edit, unit, 1/UNITS[unit]) for edit in edits]
    stretch = None
    if args.stretch:
        try:
            at, by = (parse(v, unit)/UNITS[unit] for v in args.stretch[1:])
        except CADError as exc:
            raise CADError("--stretch needs AXIS AT BY, for example --stretch x 0 10") from exc
        stretch = {"axis": args.stretch[0], "at": at, "by": by}
    return modify(root, args.part, edits, stretch, args.ticket, args.who, args.if_revision)


def known_segment(manifest, name):
    """Return a segment entry, or raise a CADError rather than a bare KeyError."""
    if name not in manifest["segments"]:
        raise CADError(f"Unknown segment: {name}")
    return manifest["segments"][name]


def execute(args):
    command = args.project_command
    if command == "schema":
        return project_schema()
    root = Path(args.directory).resolve()
    if command == "init":
        return init_project(root, args.name, args.template, args.units)
    if command == "features":
        from ..project_parts import features
        return features(root, args.part, max(args.faces, 0))
    if command == "modify":
        return modify_part(root, args)
    if command == "claim":
        return team.claim(root, args.parts, args.all, args.who, args.why, team.seconds(args.lease), args.ticket, team.seconds(args.wait))
    if command == "wait":
        return team.wait(root, args.ticket, team.seconds(args.wait))
    if command == "release":
        return team.release(root, args.ticket, args.claim, args.force)
    if command == "status":
        return team.status(root)
    if command in ("watch", "verify", "report", "ready"):
        from .. import verify
        if command == "watch":
            return verify.watch(root, args.since, args.part, team.seconds(args.wait), args.check)
        if command == "verify":
            return verify.verify(root, args.parts, args.make, args.force)
        if command == "ready":
            return verify.ready(root)
        if args.result == "fail" and not args.note:
            raise CADError("A fail needs a --note that says what is wrong")
        return verify.report(root, args.part, args.version, args.result, args.note, args.who)
    if command == "recover":
        return recover_project(root, args.action)
    if command == "history":
        return history_report(root, snapshot(root)[0], args.limit)
    if command in ("build", "plan"):
        return project_build(
            root, segments=args.segment or (), assemblies=args.assembly or (), layers=args.layer or (),
            overrides=parse_sets(args.set), out_dir=args.out_dir, format=args.format,
            rebuild=args.rebuild, plan=command == "plan",
        )
    if command in ("info", "check", "compile"):
        state = snapshot(root)[0]
        recipe, selection, params = compile_project(root, state, parse_sets(getattr(args, "set", None)))
        if command == "compile":
            if not recipe["exports"]:
                raise CADError("Project has no enabled outputs")
            output = Path(args.output).resolve()
            if output == root/"project.json" or any(output.is_relative_to((root/p).resolve()) for p in ("segments", METADATA_DIR, "assets")):
                raise CADError("Compiled recipe cannot overwrite project source or metadata")
            if output.exists() and not args.force:
                raise CADError(f"Output exists: {output}; use --force to replace")
            atomic_bytes(output, json_bytes(recipe))
            return {"ok": True, "path": str(output), "note": "External asset paths are absolute"}
        return {"ok": True, "revision": revision(state), "project": state["project"],
                "parameters": params, "enabled_outputs": selection,
                "note": "Schema and dependencies valid; geometry not evaluated"}

    restored, brought = {}, None
    if command == "put" and args.file and Path(args.file).suffix.lower() in MODEL_FILES:
        from ..project_parts import bring_in
        brought = bring_in(root, safe_name(args.name), args.file, safe_name(args.layer), args.file_part)
    elif command == "put" and args.file_part:
        raise CADError("--file-part goes with a 3MF or STEP file")

    def change(state):
        m, documents = state["project"], state["segments"]
        if command == "restore":
            if args.part and args.entry == "last":
                restored["entry"] = undo_parts(root, state, args.part)
                return
            restored["entry"], earlier = history_snapshot(root, args.entry)
            if args.part:
                for name in args.part:
                    restore_part(state, earlier, name)
                return
            state["project"] = copy.deepcopy(earlier["project"])
            state["segments"] = copy.deepcopy(earlier["segments"])
        elif command == "layer":
            m["layers"][safe_name(args.name)] = {"enabled": args.enabled == "true"}
        elif command == "put":
            safe_name(args.name)
            safe_name(args.layer)
            if args.name in m["assemblies"]:
                raise CADError("Name is already an assembly")
            if args.name in m["segments"] and not args.replace:
                raise CADError("Segment exists; use --replace")
            if brought is not None:
                raw = brought
            elif args.spec is not None:
                try:
                    raw = segment_recipe(json.loads(args.spec))
                except json.JSONDecodeError as exc:
                    raise CADError(f"--spec is not valid JSON: {exc}") from exc
            else:
                raw = read_stdin_json() if args.file == "-" else read_json(args.file)
            m["layers"].setdefault(args.layer, {"enabled": True})
            entry = {"path": f"segments/{args.layer}/{args.name}.json", "solid": args.solid, "layer": args.layer}
            if args.name in m["segments"]:
                entry = {**m["segments"][args.name], **entry}
            if args.file and args.file != "-" and brought is None:
                # Imported recipe paths belong to its original directory. Keep
                # their meaning when moving the document into this project.
                source_dir = Path(args.file).resolve().parent
                destination_dir = segment_file(root, entry["path"]).parent
                rebase_assets(raw, source_dir, destination_dir)
            if args.translate:
                entry.setdefault("placement", {})["translate"] = args.translate
            m["segments"][args.name] = entry
            documents[args.name] = raw
        elif command == "duplicate":
            safe_name(args.name)
            if args.name in m["segments"] or args.name in m["assemblies"]:
                raise CADError("Duplicate destination name already exists")
            entry = copy.deepcopy(known_segment(m, args.source))
            layer = safe_name(args.layer or entry["layer"])
            m["layers"].setdefault(layer, {"enabled": True})
            entry.update(layer=layer, path=f"segments/{layer}/{args.name}.json")
            if args.translate:
                entry.setdefault("placement", {})["translate"] = args.translate
            m["segments"][args.name] = entry
            raw = copy.deepcopy(documents[args.source])
            source_dir = segment_file(root, m["segments"][args.source]["path"]).parent
            destination_dir = segment_file(root, entry["path"]).parent
            rebase_assets(raw, source_dir, destination_dir)
            documents[args.name] = raw
        elif command == "place":
            entry = known_segment(m, args.name)
            for field in ("translate", "rotate", "scale"):
                if getattr(args, field) is not None:
                    entry.setdefault("placement", {})[field] = getattr(args, field)
        elif command == "attach":
            known_segment(m, args.name)["attach"] = {"target": args.target, "anchor": args.anchor,
                "target_anchor": args.target_anchor, "offset": args.offset}
        elif command == "detach":
            known_segment(m, args.name).pop("attach", None)
        elif command == "stitch":
            safe_name(args.name)
            if args.name in m["segments"]:
                raise CADError("Assembly name is already a segment")
            m["assemblies"][args.name] = {"mode": args.mode,
                **({"members": args.members} if args.members else {"layers": args.layers})}
        elif command == "set":
            try:
                value = json.loads(args.value)
            except json.JSONDecodeError:
                if not args.value.startswith("="):
                    raise CADError("Value must be JSON, or an =expression")
                value = args.value
            if args.segment:
                known_segment(m, args.segment)
            document = documents[args.segment] if args.segment else m
            parent, key = pointer_parent(document, args.pointer)
            op = "replace" if isinstance(parent, list) and key != "-" else "add"
            apply_patch(document, [{"op": op, "path": args.pointer, "value": value}])
        elif command == "patch":
            operations = read_stdin_json() if args.file == "-" else read_json(args.file)
            apply_patch(state, operations)
        elif command == "remove":
            name = args.name
            if name not in m["segments"] and name not in m["assemblies"]:
                raise CADError(f"Unknown part: {name}")
            queue = [name]
            while queue:
                current = queue.pop()
                dependent_assemblies = [n for n, e in m["assemblies"].items() if current in e.get("members", [])]
                attached = [n for n, e in m["segments"].items() if e.get("attach", {}).get("target") == current]
                if (dependent_assemblies or attached) and not args.cascade:
                    raise CADError(f"Dependent assemblies/attachments exist: {dependent_assemblies+attached}; use --cascade")
                queue.extend(dependent_assemblies)
                for n in attached:
                    m["segments"][n].pop("attach")
                m["segments"].pop(current, None)
                documents.pop(current, None)
                m["assemblies"].pop(current, None)
    result = mutate(root, command, change, args.if_revision, args.ticket, args.who)
    if restored:
        result["restored_before"] = restored["entry"]
    return result


def rebase_assets(recipe, source_dir, destination_dir):
    if source_dir == destination_dir or not isinstance(recipe, dict):
        return
    for kind in ("profiles", "solids"):
        nodes = recipe.get(kind)
        if not isinstance(nodes, dict):
            continue
        for node in nodes.values():
            if not isinstance(node, dict) or not isinstance(node.get("path"), str):
                continue
            path = (source_dir/document_path(node["path"])).resolve()
            try:
                node["path"] = Path(os.path.relpath(path, destination_dir)).as_posix()
            except ValueError:
                # Windows cannot express a relative path between drives.
                node["path"] = path.as_posix()
