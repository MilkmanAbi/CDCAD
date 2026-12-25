"""A Model Context Protocol server over stdio, so MCP clients can call CDCAD as tools.

It speaks JSON-RPC 2.0, one message per line, and implements only what a tool server
needs: initialize, ping, tools/list and tools/call. Tools run the same code as the CLI,
one at a time, with their output captured so nothing but protocol messages reaches stdout.
Register it with your client as a stdio server: command "cdcad", arguments ["mcp"].
"""
import base64
import json
import os
import sys
import tempfile

from . import team
from ._common import UNITS, VERSION, CADError, error_report
from .catalog import FEATURE_EDIT
from .slicing import MATERIALS

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

RECIPE_INPUT = {
    "recipe": {"type": "object", "description": "A recipe as a JSON object (see cdcad_guide)"},
    "path": {"type": "string", "description": "Or a recipe .json file path (relative to the server's directory)"},
    "set": {"type": "object", "description": "Parameter overrides, e.g. {\"w\": 80}",
            "additionalProperties": {"type": ["number", "string"]}},
    "base_dir": {"type": "string", "description": "Folder that input files in the recipe are relative to "
                                                  "(default: the recipe file's folder, or the server's directory)"},
}

BOX = {"type": "array", "items": {"type": "number"}, "minItems": 6, "maxItems": 6}

UNIT = {"type": "string", "enum": list(UNITS), "description": "Unit of the numbers you give and get (default mm; files stay in mm)"}
EDIT = {**FEATURE_EDIT, "properties": {**FEATURE_EDIT["properties"],
    "text": {"type": "string", "description": "With add shape: this text, instead of a profile; letter is its height"},
    "letter": {"type": "number", "description": "Height of the capital letters of text"},
    "file": {"type": "string", "description": "With add shape: an SVG or DXF drawing, instead of a profile"},
    "width": {"type": "number", "description": "Scale the drawing to this width"},
    "layers": {"type": "array", "items": {"type": "string"}, "description": "Only these layers of a DXF"},
    "ids": {"type": "array", "items": {"type": "string"}, "description": "Only these shapes of an SVG"}}}
PART = {"type": "string", "description": "Only this part of a 3MF or STEP file with several (cdcad_inspect lists them)"}

TOOLS = [
    {"name": "cdcad_guide", "title": "CDCAD guide",
     "description": "The one-page manual: workflow, recipe skeleton, conventions, expressions and every operation. "
                    "Read it first.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "cdcad_describe", "title": "Describe an operation",
     "description": "Properties, defaults and a working example for one recipe operation, or the list of all "
                    "operations and expression functions when op is omitted.",
     "inputSchema": {"type": "object", "properties": {"op": {"type": "string"},
                                                      "kind": {"type": "string", "enum": ["profiles", "solids"]}}}},
    {"name": "cdcad_validate", "title": "Validate a recipe",
     "description": "Check a recipe's schema, references and expressions without meshing; returns warnings about "
                    "unused parameters and nodes. Errors include a hint about the fix.",
     "inputSchema": {"type": "object", "properties": dict(RECIPE_INPUT)}},
    {"name": "cdcad_build", "title": "Build a recipe",
     "description": "Mesh a recipe and write its exports into out_dir. Returns the report: per export volume, area, "
                    "bounds, extents, centre of mass, is_volume (closed solid), and check results.",
     "inputSchema": {"type": "object", "required": ["out_dir"], "properties": {
         **RECIPE_INPUT, "out_dir": {"type": "string", "description": "Folder for the exported files"},
         "force": {"type": "boolean", "description": "Replace existing files"},
         "target": {"type": "array", "items": {"type": "string"}, "description": "Only these exported solids"}}}},
    {"name": "cdcad_render", "title": "Render a preview",
     "description": "A PNG picture of a recipe solid (built in memory) or of a mesh file: iso, front, top and right "
                    "views by default. Use it to see what a recipe makes.",
     "inputSchema": {"type": "object", "properties": {
         **RECIPE_INPUT, "mesh": {"type": "string", "description": "A mesh file to draw instead of a recipe"}, "part": PART, "units": UNIT,
         "solid": {"type": "string", "description": "Recipe solid (default: the first export)"},
         "view": {"type": "string", "enum": ["grid", "sides", "iso", "front", "back", "left", "right", "top", "bottom"]},
         "cut": {"type": "string", "description": "Cut open at x, y or z (the middle, or e.g. z=4.5) to see inside"},
         "size": {"type": "integer", "minimum": 64, "maximum": 2048},
         "save_to": {"type": "string", "description": "Also keep the PNG at this path"}}}},
    {"name": "cdcad_inspect", "title": "Inspect a mesh file",
     "description": "Topology and measurements of an STL/3MF/OBJ/PLY/OFF/GLB file in mm; density (g/cm^3) adds "
                    "mass, bed [x, y, z] reports printer fit.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string"}, "part": PART, "units": UNIT, "density": {"type": "number", "exclusiveMinimum": 0},
         "bed": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}}}},
    {"name": "cdcad_features", "title": "Find the features of a model",
     "description": "Holes, hexes, slots, pockets, bosses and flat faces of a mesh file or recipe, each with a name, size, "
                    "position, axis, depth and whether it goes through. Start here when changing an existing model.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "A mesh file, or a recipe .json"}, "part": PART, "units": UNIT, "solid": {"type": "string", "description": "Recipe solid (default: the first export)"}}}},
    {"name": "cdcad_views", "title": "The six sides as 2D drawings",
     "description": "Each side of a model seen straight on, in plain sentences: width, height, flat levels with their depth, and every "
                    "hole and boss with its size and position from the lower-left corner. The easiest way to understand a part's "
                    "shape and dimensions. Names match cdcad_modify.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "A mesh file, or a recipe .json"}, "part": PART, "units": UNIT,
         "solid": {"type": "string", "description": "Recipe solid (default: the first export)"},
         "sides": {"type": "array", "items": {"type": "string", "enum": ["top", "front", "right", "bottom", "back", "left"]},
                   "description": "Default: all six"},
         "format": {"type": "string", "enum": ["text", "json"], "description": "Default text"},
         "map": {"type": "boolean", "description": "Add each side as a map of characters; use it if you cannot see pictures"},
         "image": {"type": "boolean", "description": "Add a dimensioned drawing (default false)"}}}},
    {"name": "cdcad_modify", "title": "Edit an existing model",
     "description": "Resize, move, deepen or remove named features, add new holes, pockets, slots, bosses, text and drawings on a "
                    "face, push flat faces, and stretch a part without distorting its holes. Writes a new file and reports what changed. Names come from cdcad_features and refer to the input.",
     "inputSchema": {"type": "object", "required": ["path", "output"], "properties": {
         "path": {"type": "string", "description": "A mesh file, or a recipe .json"},
         "part": {**PART, "description": "Edit only this part of the file; the others are kept"}, "units": UNIT,
         "output": {"type": "string", "description": "File to write (.stl, .3mf, ...)"},
         "edits": {"type": "array", "items": EDIT},
         "stretch": {"type": "object", "required": ["axis", "at", "by"], "properties": {
             "axis": {"type": "string", "enum": ["x", "y", "z"]}, "at": {"type": "number"}, "by": {"type": "number"}}},
         "within": {**BOX, "description": "Fail, writing nothing, if anything outside [x0, y0, z0, x1, y1, z1] changed"},
         "force": {"type": "boolean", "description": "Replace an existing file"}}}},
    {"name": "cdcad_layers", "title": "Drawing to solid",
     "description": "Turn an SVG or DXF into a solid with its own height for every layer, shape or colour. Without layers it lists "
                    "what the drawing contains. Write to a .json file to get a recipe you can change further.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "An .svg or .dxf file"}, "units": UNIT,
         "layers": {"type": "object", "additionalProperties": {"type": "string"},
                    "description": "Name of a layer, id, group or colour: 5 (solid up to 5), 5..12 (from 5 to 12), cut (through), cut:2 (down to 2)"},
         "output": {"type": "string", "description": "File to write (.stl, .3mf, .json, ...)"},
         "force": {"type": "boolean", "description": "Replace an existing file"}}}},
    {"name": "cdcad_hollow", "title": "Hollow a model",
     "description": "Take out the inside of a model and leave walls of an even thickness, with chosen faces open and optionally a gyroid lattice.",
     "inputSchema": {"type": "object", "required": ["path", "output", "wall"], "properties": {
         "path": {"type": "string", "description": "A mesh file, or a recipe .json"}, "part": PART, "units": UNIT,
         "output": {"type": "string", "description": "File to write (.stl, .3mf, ...)"}, "wall": {"type": "number", "exclusiveMinimum": 0},
         "open": {"type": "array", "items": {"type": "string"}, "description": "Faces to leave open, from cdcad_features, such as top"},
         "cell": {"type": "number", "description": "Leave a gyroid lattice with this repeat"},
         "thickness": {"type": "number", "description": "Wall thickness of the lattice"},
         "force": {"type": "boolean", "description": "Replace an existing file"}}}},
    {"name": "cdcad_inside", "title": "Look inside a model",
     "description": "Closed cavities and the thinnest walls of a solid: what no outside view shows.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "A mesh file, or a recipe .json"}, "part": PART, "units": UNIT,
         "thinner_than": {"type": "number", "description": "Also list where walls are thinner than this"}}}},
    {"name": "cdcad_diff", "title": "Compare two models",
     "description": "Volume added and removed, where, and which features changed, with a picture (green added, red removed). "
                    "Use it to check that an edit did what was asked and nothing else.",
     "inputSchema": {"type": "object", "required": ["before", "after"], "properties": {
         "before": {"type": "string", "description": "A mesh file, or a recipe .json"}, "after": {"type": "string", "description": "A mesh file, or a recipe .json"}, "part": PART, "units": UNIT, "within": {**BOX, "description": "Fail if anything outside this box changed"},
         "tolerance": {"type": "number", "exclusiveMinimum": 0}, "image": {"type": "boolean", "description": "Default true"}}}},
    {"name": "cdcad_units", "title": "Convert and correct units",
     "description": "Convert a size (size \"3/8in\", optionally to one unit), or show how big a model file is if its numbers are "
                    "each unit (path), or correct a file made in the wrong unit (path, from, output).",
     "inputSchema": {"type": "object", "properties": {
         "size": {"type": "string", "description": "A size with its unit: 2in, 3/8in, 5mm"},
         "path": {"type": "string", "description": "A model file or recipe .json, instead of size"},
         "to": {"type": "string", "enum": list(UNITS), "description": "Unit for the size, or for the numbers written to an STL/OBJ/PLY/OFF/GLB"},
         "from": {"type": "string", "enum": list(UNITS), "description": "What the file's numbers were really meant in"},
         "output": {"type": "string", "description": "File to write"},
         "force": {"type": "boolean", "description": "Replace an existing file"}}}},
    {"name": "cdcad_slice", "title": "Slice a model into G-code",
     "description": "G-code from a model with an installed OrcaSlicer, Bambu Studio or PrusaSlicer. Settings come from one of: settings "
                    "(a project saved in that slicer), bed (a plain printer) or printer, process and filament (preset names). The result is "
                    "read back and checked against the bed and the model; with a picture of the layers. Never prints anything.",
     "inputSchema": {"type": "object", "required": ["path", "output"], "properties": {
         "path": {"type": "string", "description": "A mesh file, or a recipe .json"}, "output": {"type": "string", "description": "The .gcode to write"},
         "settings": {"type": "string", "description": "Project .3mf of OrcaSlicer or Bambu Studio, or config .ini for PrusaSlicer"},
         "bed": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3, "description": "Printer size in mm"},
         "nozzle": {"type": "number"}, "material": {"type": "string", "enum": list(MATERIALS)},
         "printer": {"type": "string"}, "process": {"type": "string"}, "filament": {"type": "string"},
         "slicer": {"type": "string", "description": "orca, bambu, prusa or a path"},
         "layer": {"type": "number", "description": "Layer height in mm"}, "infill": {"type": "number", "description": "Percent"},
         "walls": {"type": "integer"}, "supports": {"type": "boolean"}, "brim": {"type": "number"},
         "temperature": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2, "description": "Nozzle and bed"},
         "set": {"type": "object", "description": "Other settings by the slicer's own names", "additionalProperties": {"type": ["string", "number"]}},
         "part": PART, "force": {"type": "boolean", "description": "Replace an existing file"}, "image": {"type": "boolean", "description": "Default true"}}}},
    {"name": "cdcad_gcode", "title": "Check G-code",
     "description": "What a G-code file would really print: size, layers, filament, time, temperatures, and problems such as moves off the bed "
                    "or a mismatch with a model; with a picture of the layers.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "A .gcode file or sliced .3mf"}, "model": {"type": "string", "description": "The model it should match"},
         "bed": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}, "layer": {"type": "integer", "description": "Draw only this layer"},
         "image": {"type": "boolean", "description": "Default true"}}}},
    {"name": "cdcad_cutout", "title": "Take an object out of its photo",
     "description": "Removes the background of a photo and returns the check picture: background dimmed, edge in red. Look at it, and call again "
                    "with box, object or background points when something is wrong. Then trace the result with cdcad_cli.",
     "inputSchema": {"type": "object", "required": ["path", "output"], "properties": {
         "path": {"type": "string", "description": "PNG, JPEG or other picture"}, "output": {"type": "string", "description": "The PNG to write"},
         "model": {"type": "string", "enum": ["auto", "small", "large", "none"]},
         "box": {"type": "array", "items": {"type": "number"}, "minItems": 4, "maxItems": 4, "description": "x0 y0 x1 y1 around the object, in pixels"},
         "object": {"type": "array", "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}, "description": "[x, y] pixels on the object"},
         "background": {"type": "array", "items": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2}, "description": "[x, y] pixels beside it"},
         "sheet": {"type": "string", "description": "It lies on this sheet: a4, letter, ... Gives the real scale"},
         "holes": {"type": "boolean", "description": "Look for holes in it (default true)"},
         "force": {"type": "boolean", "description": "Replace an existing file"}}}},
    {"name": "cdcad_scan", "title": "Clean up and measure a 3D scan",
     "description": "Turns a point cloud or scanned mesh into a closed solid without the table, and measures its flat faces, holes and round "
                    "bosses. Without output it only reports what is in the scan. Look at that first: it lists separate things to pick from.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "PLY, XYZ, PTS, CSV, PCD, LAS, OBJ, STL, GLB or 3MF"},
         "output": {"type": "string", "description": "The solid to write, such as part.stl"},
         "points": {"type": "string", "description": "Also write the cleaned points (.ply or .xyz)"},
         "from": {"type": "string", "description": "Unit of the scan's numbers; phones mostly use m"},
         "up": {"type": "string", "enum": ["x", "y", "z", "-x", "-y", "-z"], "description": "The scan's upward direction, used when no floor is found"},
         "floor": {"type": "string", "enum": ["auto", "yes", "no"], "description": "Remove the surface it stands on; yes for a cluttered table"},
         "pick": {"type": "integer", "minimum": 1, "description": "Which separate thing, counted from the largest"},
         "crop": {"type": "array", "items": {"type": ["number", "string"]}, "minItems": 6, "maxItems": 6, "description": "x0 y0 z0 x1 y1 z1 in the scan's coordinates, in mm"},
         "detail": {"type": ["number", "string"], "description": "Smallest detail to keep, in mm"},
         "keep_position": {"type": "boolean"}, "force": {"type": "boolean", "description": "Replace existing files"},
         "image": {"type": "boolean", "description": "Default true; needs output"}}}},
    {"name": "cdcad_check", "title": "Check a model against a specification",
     "description": "Every line of the spec comes back as pass, fail or not measured, with the measured value. The spec is an object: size, volume, "
                    "pieces, cavities, wall, fits, features, distances, matches (a scan or model file). Or give only against. See cdcad_guide.",
     "inputSchema": {"type": "object", "required": ["path"], "properties": {
         "path": {"type": "string", "description": "A mesh file, or a recipe .json"},
         "spec": {"type": ["object", "string"], "description": "The spec itself, or the path of its .json"},
         "against": {"type": "string", "description": "A scan or model it should match"}, "within": {"type": ["number", "string"], "description": "Allowed distance, default 0.2 mm"},
         "percent": {"type": "number"}, "allow_unscanned": {"type": "number", "description": "Percent of the model a scan may have missed, default 5"}, "align": {"type": "boolean", "description": "Move the against file onto the model first"},
         "part": PART, "image": {"type": "boolean", "description": "Also draw the places that failed (default false)"}}}},
    {"name": "cdcad_project", "title": "Work on a project folder with others",
     "description": "One project folder, several agents. status: who holds what, what is free, which checks stand. claim parts before a series of "
                    "edits: granted, or a place in the queue; then wait (answers at once: if not granted, do something else for retry_after seconds and "
                    "wait again). Agents on different parts never wait for each other. features and modify: a part's holes, bosses and faces by name. "
                    "release when done. watch: what others did since event N. verify: run specs/PART.json. report: your own finding about a "
                    "version of a part. ready: does everything pass as it is now? Other edits: cdcad_cli with [\"project\", \"set\", ..., \"--ticket\", T].",
     "inputSchema": {"type": "object", "required": ["action", "directory"], "properties": {
         "action": {"enum": ["status", "claim", "wait", "release", "features", "modify", "verify", "report", "watch", "ready"]},
         "directory": {"type": "string", "description": "The folder with project.json"},
         "parts": {"type": "array", "items": {"type": "string"}, "description": "Parts or assemblies; claim all you need together"},
         "ticket": {"type": "string", "description": "From claim; for wait, release, modify, or to add free parts with claim"},
         "as": {"type": "string", "description": "Your name, for others to read"}, "for": {"type": "string", "description": "claim: what you are going to do"},
         "all": {"type": "boolean", "description": "claim: the whole project"},
         "edits": {"type": "array", "items": {"type": "string"}, "description": "modify: for example hole1 diameter=5, or add hole on=top at=10,20 diameter=4 through"},
         "since": {"type": "integer", "description": "watch: last_event of the previous answer"},
         "make": {"type": "boolean", "description": "verify: write specs that describe the parts as they are, to edit"},
         "result": {"enum": ["pass", "fail"]}, "version": {"type": "string", "description": "report: the version you looked at"},
         "note": {"type": "string", "description": "report: what you found"}}}},
    {"name": "cdcad_run", "title": "Run several commands",
     "description": "Run cdcad command lines one after another and get every result in one answer. Stops at the first failure. "
                    "Use it for a sequence you already know, such as modify, diff and inspect.",
     "inputSchema": {"type": "object", "required": ["commands"], "properties": {
         "commands": {"type": "array", "minItems": 1, "items": {"anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
                      "description": "Each a command line without the program name, as a string or an array of arguments"},
         "keep_going": {"type": "boolean", "description": "Go on after a failure"}}}},
    {"name": "cdcad_cli", "title": "Run any cdcad command",
     "description": "Run a cdcad command line (without the program name), e.g. [\"project\", \"build\", \"demo\"]. "
                    "stdin supplies input for arguments given as -.",
     "inputSchema": {"type": "object", "required": ["args"], "properties": {
         "args": {"type": "array", "items": {"type": "string"}}, "stdin": {"type": "string"}}}},
]


def _part(arguments):
    """The options that every tool for existing models shares."""
    return [text for key in ("part", "units") if arguments.get(key) for text in (f"--{key}", str(arguments[key]))]


def _recipe_args(arguments, argv):
    """argv and stdin for a tool that takes a recipe object or path."""
    stdin = ""
    if ("recipe" in arguments) == ("path" in arguments):
        raise CADError("Give either recipe (an object) or path (a file)")
    if "recipe" in arguments:
        argv.append("-")
        stdin = json.dumps(arguments["recipe"])
    else:
        argv.append(str(arguments["path"]))
    for name, value in (arguments.get("set") or {}).items():
        argv += ["--set", f"{name}={json.dumps(value) if not isinstance(value, str) else value}"]
    if arguments.get("base_dir"):
        argv += ["--base-dir", str(arguments["base_dir"])]
    return argv, stdin


class Server:
    def __init__(self, command_parser, execute):
        from .worker import run_command, run_lines
        self.run = lambda argv, stdin="": run_command(command_parser, execute, argv, stdin)
        self.run_lines = lambda lines, keep_going: run_lines(command_parser, execute, lines, keep_going)

    def call(self, name, arguments):
        """Content blocks for a tool call."""
        if name == "cdcad_guide":
            return [{"type": "text", "text": self.run(["guide", "--text"])}]
        if name == "cdcad_describe":
            argv = ["describe"] + ([arguments["op"]] if arguments.get("op") else [])
            argv += ["--kind", arguments["kind"]] if arguments.get("kind") else []
            return [{"type": "text", "text": self.run(argv + ["--text"])}]
        if name == "cdcad_validate":
            argv, stdin = _recipe_args(arguments, ["validate"])
            return [{"type": "text", "text": json.dumps(self.run(argv, stdin))}]
        if name == "cdcad_build":
            argv, stdin = _recipe_args(arguments, ["build"])
            argv += ["--out-dir", str(arguments["out_dir"])]
            argv += ["--force"] if arguments.get("force") else []
            for target in arguments.get("target") or []:
                argv += ["--target", target]
            report = self.run(argv, stdin)
            report.pop("trace", None)
            return [{"type": "text", "text": json.dumps(report)}]
        if name == "cdcad_render":
            return self.render(arguments)
        if name == "cdcad_inspect":
            argv = ["inspect", str(arguments["path"]), *_part(arguments)]
            if arguments.get("density"):
                argv += ["--density", str(arguments["density"])]
            if arguments.get("bed"):
                argv += ["--bed", *map(str, arguments["bed"])]
            return [{"type": "text", "text": json.dumps(self.run(argv))}]
        if name == "cdcad_features":
            argv = ["features", str(arguments["path"]), *_part(arguments)]
            argv += ["--solid", str(arguments["solid"])] if arguments.get("solid") else []
            return [{"type": "text", "text": json.dumps(self.run(argv))}]
        if name == "cdcad_units":
            if bool(arguments.get("size")) == bool(arguments.get("path")):
                raise CADError("cdcad_units needs a size or a path")
            if arguments.get("size"):
                argv = ["units", str(arguments["size"]), *([str(arguments["to"])] if arguments.get("to") else [])]
            else:
                argv = ["units", str(arguments["path"])]
                for key, option in (("from", "--from"), ("to", "--to"), ("output", "-o")):
                    argv += [option, str(arguments[key])] if arguments.get(key) else []
                argv += ["--force"] if arguments.get("force") else []
            return [{"type": "text", "text": json.dumps(self.run(argv))}]
        if name == "cdcad_project":
            return [{"type": "text", "text": json.dumps(self.project(arguments))}]
        if name == "cdcad_views":
            return self.views(arguments)
        if name == "cdcad_modify":
            argv = ["modify", str(arguments["path"]), "-o", str(arguments["output"]), *_part(arguments)]
            for edit in arguments.get("edits") or []:
                argv += ["--edit", json.dumps(edit)]
            if arguments.get("stretch"):
                argv += ["--stretch", *(str(arguments["stretch"][k]) for k in ("axis", "at", "by"))]
            argv += ["--within", *map(str, arguments["within"])] if arguments.get("within") else []
            argv += ["--force"] if arguments.get("force") else []
            return [{"type": "text", "text": json.dumps(self.run(argv))}]
        if name == "cdcad_layers":
            argv = ["layers", str(arguments["path"])]
            for layer, role in (arguments.get("layers") or {}).items():
                argv += ["--layer", f"{layer}={role}"]
            argv += ["-o", str(arguments["output"])] if arguments.get("output") else []
            argv += ["--units", str(arguments["units"])] if arguments.get("units") else []
            argv += ["--force"] if arguments.get("force") else []
            return [{"type": "text", "text": json.dumps(self.run(argv))}]
        if name == "cdcad_hollow":
            argv = ["hollow", str(arguments["path"]), "-o", str(arguments["output"]), "--wall", str(arguments["wall"]), *_part(arguments)]
            for face in arguments.get("open") or []:
                argv += ["--open", str(face)]
            if arguments.get("cell") or arguments.get("thickness"):
                argv += ["--fill", "gyroid"]
                for key in ("cell", "thickness"):
                    argv += [f"--{key}", str(arguments[key])] if arguments.get(key) else []
            argv += ["--force"] if arguments.get("force") else []
            return [{"type": "text", "text": json.dumps(self.run(argv))}]
        if name == "cdcad_inside":
            argv = ["inside", str(arguments["path"]), *_part(arguments)]
            argv += ["--thinner-than", str(arguments["thinner_than"])] if arguments.get("thinner_than") else []
            return [{"type": "text", "text": json.dumps(self.run(argv))}]
        if name == "cdcad_diff":
            return self.diff(arguments)
        if name == "cdcad_slice":
            argv = ["slice", str(arguments["path"]), "-o", str(arguments["output"])]
            for key in ("settings", "nozzle", "material", "printer", "process", "filament", "slicer", "layer", "infill", "walls", "brim", "part"):
                argv += [f"--{key}", str(arguments[key])] if arguments.get(key) is not None else []
            for key in ("bed", "temperature"):
                argv += [f"--{key}", *map(str, arguments[key])] if arguments.get(key) else []
            if arguments.get("supports") is not None:
                argv += ["--supports" if arguments["supports"] else "--no-supports"]
            for key, value in (arguments.get("set") or {}).items():
                argv += ["--set", f"{key}={value}"]
            return self.pictured(argv + (["--force"] if arguments.get("force") else []), arguments.get("image") is not False)
        if name == "cdcad_gcode":
            argv = ["gcode", str(arguments["path"])]
            argv += ["--model", str(arguments["model"])] if arguments.get("model") else []
            argv += ["--bed", *map(str, arguments["bed"])] if arguments.get("bed") else []
            wanted = arguments.get("image") is not False
            argv += ["--layer", str(arguments["layer"])] if arguments.get("layer") and wanted else []
            return self.pictured(argv, wanted)
        if name == "cdcad_cutout":
            argv = ["cutout", str(arguments["path"]), "-o", str(arguments["output"])]
            for key in ("model", "sheet"):
                argv += [f"--{key}", str(arguments[key])] if arguments.get(key) else []
            argv += ["--box", *map(str, arguments["box"])] if arguments.get("box") else []
            for key in ("object", "background"):
                for place in arguments.get(key) or []:
                    argv += [f"--{key}", *map(str, place)]
            argv += ["--no-holes"] if arguments.get("holes") is False else []
            return self.pictured(argv + (["--force"] if arguments.get("force") else []), flag="--preview")
        if name == "cdcad_scan":
            argv = ["scan", str(arguments["path"])]
            for key in ("output", "points", "from", "up", "floor", "pick", "detail"):
                argv += [f"--{key}={arguments[key]}"] if arguments.get(key) is not None else []
            argv += ["--crop", *map(str, arguments["crop"])] if arguments.get("crop") else []
            for key in ("keep_position", "force"):
                argv += ["--" + key.replace("_", "-")] if arguments.get(key) else []
            return self.pictured(argv, bool(arguments.get("output")) and arguments.get("image") is not False)
        if name == "cdcad_check":
            return self.check(arguments)
        if name == "cdcad_run":
            return [{"type": "text", "text": json.dumps(report)}
                    for report in self.run_lines(arguments["commands"], bool(arguments.get("keep_going")))]
        if name == "cdcad_cli":
            result = self.run(list(arguments.get("args", [])), arguments.get("stdin", ""))
            return [{"type": "text", "text": result if isinstance(result, str) else json.dumps(result)}]
        raise KeyError(name)

    def check(self, arguments):
        argv, folder = ["check", str(arguments["path"])], None
        spec = arguments.get("spec")
        if isinstance(spec, dict):  # beside the files it names, which are relative to the server's folder
            folder = tempfile.TemporaryDirectory()
            matches = spec.get("matches")
            if matches is not None:
                entries = [{"file": m} if isinstance(m, str) else m for m in (matches if isinstance(matches, list) else [matches])]
                spec = {**spec, "matches": [{**m, "file": os.path.abspath(m["file"])} if isinstance(m, dict) and isinstance(m.get("file"), str) else m for m in entries]}
            spec, given = os.path.join(folder.name, "spec.json"), spec
            with open(spec, "w", encoding="utf-8") as f:
                json.dump(given, f)
        try:
            argv += [str(spec)] if spec else []
            for key in ("against", "within", "percent", "allow_unscanned"):
                argv += ["--" + key.replace("_", "-"), str(arguments[key])] if arguments.get(key) is not None else []
            argv += ["--align"] if arguments.get("align") else []
            return self.pictured(argv + _part(arguments), bool(arguments.get("image")))
        finally:
            if folder:
                folder.cleanup()

    def project(self, arguments):
        action, parts = arguments["action"], [str(p) for p in arguments.get("parts") or []]
        takes = {"claim": ("ticket", "as", "for", "all"), "wait": ("ticket",), "release": ("ticket",), "modify": ("ticket", "as"), "watch": ("since",),
                 "verify": ("make",), "report": ("result", "version", "note", "as")}.get(action, ())
        if action in ("features", "modify", "report") and len(parts) != 1:
            raise CADError(f"{action} takes one part")
        argv = ["project", action, str(arguments["directory"])]
        if action == "watch" and parts:
            argv += ["--part", parts[0]]
        elif action in ("claim", "verify", "features", "modify", "report"):
            argv += parts
        for edit in (arguments.get("edits") or []) if action == "modify" else []:
            argv.append(f"--edit={edit}")
        for key in takes:
            value = arguments.get(key)
            if value is not None and value is not False:
                argv.append(f"--{key}" if value is True else f"--{key}={value}")
        return self.run(argv)

    def diff(self, arguments):
        argv = ["diff", str(arguments["before"]), str(arguments["after"]), *_part(arguments)]
        argv += ["--within", *map(str, arguments["within"])] if arguments.get("within") else []
        argv += ["--tolerance", str(arguments["tolerance"])] if arguments.get("tolerance") else []
        return self.pictured(argv, arguments.get("image") is not False)

    def pictured(self, argv, wanted=True, flag="--image"):
        """Run a command that draws a picture with ``flag``, and return its picture along with its report."""
        if not wanted:
            return [{"type": "text", "text": json.dumps(self.run(argv))}]
        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, "picture.png")
            summary = self.run([*argv, flag, target])
            with open(target, "rb") as f:
                data = base64.b64encode(f.read()).decode("ascii")
        summary.pop(flag[2:], None)
        return [{"type": "image", "data": data, "mimeType": "image/png"}, {"type": "text", "text": json.dumps(summary)}]

    def views(self, arguments):
        argv = ["views", str(arguments["path"]), *_part(arguments)]
        argv += ["--solid", str(arguments["solid"])] if arguments.get("solid") else []
        for side in arguments.get("sides") or []:
            argv += ["--side", str(side)]
        argv += ["--map"] if arguments.get("map") else []
        argv += ["--text"] if arguments.get("format", "text") == "text" else []
        with tempfile.TemporaryDirectory() as folder:
            target, content = os.path.join(folder, "views.png"), []
            answer = self.run(argv + (["-o", target] if arguments.get("image") else []))
            if arguments.get("image"):
                with open(target, "rb") as f:
                    content.append({"type": "image", "data": base64.b64encode(f.read()).decode("ascii"), "mimeType": "image/png"})
        if isinstance(answer, dict):
            answer.pop("path", None)
            answer = json.dumps(answer)
        else:
            answer = "\n".join(line for line in answer.splitlines() if not line.startswith("Drawing: "))
        return [*content, {"type": "text", "text": answer}]

    def render(self, arguments):
        if "mesh" in arguments:
            argv, stdin = ["render", str(arguments["mesh"])], ""
        else:
            argv, stdin = _recipe_args(arguments, ["render"])
        if arguments.get("solid"):
            argv += ["--solid", arguments["solid"]]
        argv += _part(arguments)
        argv += ["--cut", str(arguments["cut"])] if arguments.get("cut") else []
        argv += ["--view", arguments.get("view", "grid"), "--size", str(arguments.get("size", 800))]
        with tempfile.TemporaryDirectory() as folder:
            target = arguments.get("save_to") or os.path.join(folder, "preview.png")
            summary = self.run(argv + ["-o", str(target), "--force"], stdin)
            with open(target, "rb") as f:
                data = base64.b64encode(f.read()).decode("ascii")
        if not arguments.get("save_to"):
            summary.pop("path", None)
        return [{"type": "image", "data": data, "mimeType": "image/png"}, {"type": "text", "text": json.dumps(summary)}]

    def handle(self, message):
        """The response to one JSON-RPC message, or None for a notification."""
        try:
            return self._handle(message)
        except Exception as exc:  # noqa: BLE001  one bad message must never stop the server
            if "id" not in message:
                return None
            return _error(message.get("id"), -32603, f"Internal error: {type(exc).__name__}: {exc}")

    def _handle(self, message):
        method, ident, params = message.get("method"), message.get("id"), message.get("params") or {}
        if "id" not in message:
            return None  # notifications (initialized, cancelled) need no answer
        if not isinstance(params, dict):
            return _error(ident, -32602, "params must be an object")
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
            result = {"protocolVersion": version, "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "cdcad", "title": "CDCAD", "version": VERSION},
                      "instructions": "CDCAD edits existing meshes and builds new ones from JSON recipes. Call cdcad_guide first; "
                                      "to understand a model use cdcad_views; to change it use cdcad_features, cdcad_modify and cdcad_diff; "
                                      "use cdcad_render to look at a recipe before building it."}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            name = params.get("name")
            if name not in {tool["name"] for tool in TOOLS}:
                return _error(ident, -32602, f"Unknown tool: {name}")
            arguments = params.get("arguments") or {}
            if not isinstance(arguments, dict):
                return _error(ident, -32602, "Tool arguments must be an object")
            tool = next(t for t in TOOLS if t["name"] == name)
            missing = [key for key in tool["inputSchema"].get("required", []) if key not in arguments]
            if missing:
                result = {"content": [{"type": "text", "text": json.dumps(
                    {"ok": False, "error": f"{name} needs {', '.join(missing)}", "type": "CADError"})}], "isError": True}
                return {"jsonrpc": "2.0", "id": ident, "result": result}
            try:
                result = {"content": self.call(name, arguments), "isError": False}
            except Exception as exc:  # tool failures are results the model can read and act on
                result = {"content": [{"type": "text", "text": json.dumps(error_report(exc))}], "isError": True}
        else:
            return _error(ident, -32601, f"Method not found: {method}")
        return {"jsonrpc": "2.0", "id": ident, "result": result}


def _error(ident, code, message):
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def serve(command_parser, execute):
    team.shared = True
    server = Server(command_parser, execute)
    out = sys.stdout
    for line in getattr(sys.stdin, "buffer", sys.stdin):
        if isinstance(line, bytes):
            line = line.decode("utf-8-sig")
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response = _error(None, -32700, "Parse error")
        else:
            if isinstance(message, list):  # JSON-RPC batches are not part of current MCP
                response = _error(None, -32600, "Batches are not supported")
            elif not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                response = _error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid request")
            else:
                response = server.handle(message)
        if response is not None:
            out.write(json.dumps(response, separators=(",", ":")) + "\n")
            out.flush()
    return 0
