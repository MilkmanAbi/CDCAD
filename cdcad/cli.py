"""CDCAD command discovery, dispatch, and output."""
import argparse
import json
from pathlib import Path
import re
import sys

from ._common import CADError, EXPORT_FORMATS, UNITS, VERSION, dependency_versions, error_report
from .commands import checking, docs, drawing, existing, mesh, model, photo, printing, project, recipe, scanning, units, view
from .schema import PROFILE_OPS, SOLID_OPS


class ArgumentParser(argparse.ArgumentParser):
    """Use full option names so adding a flag cannot break existing scripts."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)
        self._negative_number_matcher = re.compile(r"-\.?\d")  # -2in is a value, not an option
        self._mixing = False

    def parse_known_args(self, args=None, namespace=None):
        """Before Python 3.12 optional file names were only found in front of the options."""
        if self._mixing or not any(a.nargs in ("?", "*") and not a.option_strings for a in self._actions):
            return super().parse_known_args(args, namespace)
        self._mixing = True
        try:
            return self.parse_known_intermixed_args(args, namespace)
        finally:
            self._mixing = False


def parser():
    application = ArgumentParser(
        prog="cdcad",
        description="CDCAD | Command-line driven CAD for parametric models, assemblies, and mesh editing.",
        epilog="Run cdcad COMMAND --help for options and examples.",
    )
    application.add_argument("--version", action="version", version=f"CDCAD {VERSION}")
    application.add_argument("--debug", action="store_true", help="Show Python traceback on errors")
    application.add_argument("--pretty", action="store_true", help="Indent JSON output for reading")
    commands = application.add_subparsers(dest="command", required=True, metavar="COMMAND")
    model.register(commands)
    recipe.register(commands)
    mesh.register(commands)
    drawing.register(commands)
    existing.register(commands)
    view.register(commands)
    printing.register(commands)
    scanning.register(commands)
    checking.register(commands)
    photo.register(commands)
    units.register(commands)
    docs.register(commands)
    project_commands = project.add_parser(commands)
    discovery = commands.add_parser("capabilities", help="List commands, modeling operations, and supported formats")
    discovery.set_defaults(handler=capabilities, command_choices=commands.choices,
                           project_choices=project_commands.choices)
    gui = commands.add_parser("gui", help="Open a local browser page to edit, build and preview recipes (127.0.0.1 only)")
    gui.add_argument("--port", type=int, default=8765, help="Port on 127.0.0.1 (default 8765; 0 picks a free one)")
    gui.add_argument("--no-browser", action="store_true", help="Print the address without opening a browser")
    run = commands.add_parser("run", help="Run several commands in one process, which is much faster than one by one",
                              description="Run cdcad commands one per line, from a file, stdin or -c. Every command prints one line of JSON "
                                          "with step, ok, command, result (or error) and seconds. Empty lines and lines starting with # are skipped.")
    run.add_argument("file", nargs="?", help="File with one command per line (- for stdin)")
    run.add_argument("-c", dest="command_line", action="append", default=[], metavar="COMMAND", help='A command, repeatable: -c "features part.stl"')
    run.add_argument("--keep-going", action="store_true", help="Go on after a failed command")
    commands.add_parser("serve", help="Run a persistent JSON-lines process on stdin/stdout")
    commands.add_parser("mcp", help="Run a Model Context Protocol tool server on stdin/stdout (for MCP clients)")
    return application


def _brep_available():
    from .brep import available
    return available()


def capabilities(args):
    from .expr import FUNCTIONS
    from .render import VIEWS
    return {
        "ok": True, "version": VERSION, "package": str(Path(__file__).resolve().parent),
        "recipe_version": 1, "project_version": 1,
        "profiles": list(PROFILE_OPS), "solids": list(SOLID_OPS),
        "commands": list(args.command_choices), "project_commands": list(args.project_choices),
        "units": dict(UNITS), "export_formats": list(EXPORT_FORMATS),
        "views": ["grid", "sides", *VIEWS], "functions": list(FUNCTIONS),
        "dependencies": dependency_versions(), "brep_kernel": _brep_available(),
    }


def execute(args):
    if args.command in ("run", "serve", "mcp", "gui"):
        raise CADError(f"{args.command} is a top-level process mode and cannot be nested")
    return args.handler(args)


def main(argv=None):
    application = parser()
    args = application.parse_args(argv)
    try:
        if args.command == "run":
            from .worker import run_file
            return run_file(application, execute, args)
        if args.command == "serve":
            from .worker import serve
            return serve(application, execute)
        if args.command == "mcp":
            from .mcp import serve
            return serve(application, execute)
        if args.command == "gui":
            from .gui import run
            return run(args.port, not args.no_browser)
        indent = 2 if args.pretty else None
        separators = None if args.pretty else (",", ":")
        result = execute(args)
        if isinstance(result, docs.Text):
            sys.stdout.write(result)
        else:
            print(json.dumps(result, indent=indent, separators=separators, allow_nan=False))
        return 0 if isinstance(result, str) or result.get("ok", True) else 2  # a check that did not pass
    except KeyboardInterrupt:
        print(json.dumps({"ok": False, "error": "Interrupted", "type": "KeyboardInterrupt"}), file=sys.stderr)
        return 130
    except Exception as exc:
        if args.debug:
            raise
        print(json.dumps(error_report(exc)), file=sys.stderr)
        return 2
