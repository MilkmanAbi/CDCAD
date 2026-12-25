"""Sequential JSON-lines command transport."""
import contextlib
import io
import json
import shlex
import sys
import time

from . import team
from ._common import CADError, error_report


def run_command(command_parser, execute, argv, stdin=""):
    """Run one CLI command in this process with its own stdin, capturing anything it prints
    so that the transport's stdout stays clean. Returns the command's result; raises on error."""
    if not isinstance(argv, list) or not all(isinstance(x, str) for x in argv):
        raise CADError("args must be an array of command-line strings")
    if not isinstance(stdin, str):
        raise CADError("stdin must be a string")
    capture = io.StringIO()
    old_stdin = sys.stdin
    try:
        sys.stdin = io.StringIO(stdin)
        with contextlib.redirect_stdout(capture), contextlib.redirect_stderr(capture):
            try:
                args = command_parser.parse_args(argv)
            except SystemExit as exc:
                if exc.code == 0:
                    return {"ok": True, "text": capture.getvalue()}
                raise CADError(capture.getvalue().strip()) from exc
            result = execute(args)
    finally:
        sys.stdin = old_stdin
    json.dumps(result, allow_nan=False)
    return result


def split_line(line):
    """The arguments of a command line. Quotes group words; a backslash is just a character, as
    in Windows paths. A line that starts with [ is a JSON array."""
    line = line.strip()
    if line.startswith("["):
        try:
            words = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CADError(f"Not a JSON array of strings: {exc}") from exc
    else:
        reader = shlex.shlex(line, posix=True, punctuation_chars=False)
        reader.whitespace_split, reader.escape, reader.commenters = True, "", ""
        try:
            words = list(reader)
        except ValueError as exc:
            raise CADError(f"{exc}: {line}", hint="close the quotes, or write the command as a JSON array of strings") from exc
    return words[1:] if words[:1] == ["cdcad"] else words


def run_lines(command_parser, execute, lines, keep_going=False):
    """Run command lines one after another in this process, yielding a report for each. The
    first failure ends it unless ``keep_going``."""
    for number, line in enumerate(lines, start=1):
        started, shown = time.perf_counter(), line
        try:
            argv = split_line(line) if isinstance(line, str) else line
            shown = argv if isinstance(line, str) and line.strip().startswith("[") else line
            result = run_command(command_parser, execute, argv)
            report = {"step": number, "ok": bool(isinstance(result, str) or result.get("ok", True)), "command": shown, "result": result}
        except Exception as exc:  # noqa: BLE001  reported like any failed command
            report = {"step": number, "command": shown, **error_report(exc)}
        report["seconds"] = round(time.perf_counter() - started, 3)
        yield report
        if not report["ok"] and not keep_going:
            left = len(lines) - number
            if left:
                yield {"step": number + 1, "ok": False, "error": f"{left} command{'s' if left > 1 else ''} not run", "type": "CADError"}
            return


def run_file(command_parser, execute, args):
    """cdcad run: one report per line on stdout, and exit code 2 if a command failed."""
    lines = list(args.command_line)
    if args.file == "-":
        lines += sys.stdin.read().splitlines()
    elif args.file:
        try:
            with open(args.file, encoding="utf-8-sig") as f:
                lines += f.read().splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            raise CADError(f"Cannot read {args.file}: {exc}") from exc
    lines = [line for line in lines if line.strip() and not line.lstrip().startswith("#")]
    if not lines:
        raise CADError("Nothing to run", hint='give a file with one command per line, - for stdin, or -c "features part.stl"')
    failed = False
    for report in run_lines(command_parser, execute, lines, args.keep_going):
        failed |= not report["ok"]
        print(json.dumps(report, indent=2 if args.pretty else None, allow_nan=False, separators=None if args.pretty else (",", ":")), flush=True)
    return 2 if failed else 0


def serve(command_parser, execute):
    team.shared = True
    source = getattr(sys.stdin, 'buffer', sys.stdin)
    for line in source:
        if not line.strip():
            continue
        request_id = None
        started = time.perf_counter()
        try:
            if len(line) > 16*1024*1024:
                raise CADError("Request exceeds 16 MiB")

            def reject_constant(value):
                raise CADError(f"Invalid JSON number: {value}")
            if isinstance(line, bytes):
                line = line.decode("utf-8-sig")
            request = json.loads(line, parse_constant=reject_constant)
            if not isinstance(request, dict):
                raise CADError("Request must be an object with id and args")
            candidate = request.get("id")
            # Validate that the request ID can be echoed as strict JSON.
            json.dumps(candidate, allow_nan=False)
            request_id = candidate
            result = run_command(command_parser, execute, request.get("args"), request.get("stdin", ""))
            response = {"id": request_id, "ok": True, "result": result}
        except Exception as exc:
            response = {"id": request_id, **error_report(exc)}
        response["seconds"] = round(time.perf_counter()-started, 6)
        print(json.dumps(response, allow_nan=False, separators=(",", ":")), flush=True)
    return 0
