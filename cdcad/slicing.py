"""From a solid to G-code with a slicer that is installed: OrcaSlicer, Bambu Studio or PrusaSlicer.

They are separate programs, run without their window. CDCAD hands over the model and the settings
and then reads the G-code back (``gcode.py``): a slicer's exit code says little about the result.
Nothing is sent to a printer.
"""
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

import numpy as np

from ._common import CADError, suggest

PLACES = {
    "orca": ("OrcaSlicer/orca-slicer.exe", "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer", ("orca-slicer", "OrcaSlicer")),
    "bambu": ("Bambu Studio/bambu-studio.exe", "/Applications/BambuStudio.app/Contents/MacOS/BambuStudio", ("bambu-studio", "BambuStudio")),
    "prusa": ("Prusa3D/PrusaSlicer/prusa-slicer-console.exe", "/Applications/PrusaSlicer.app/Contents/MacOS/PrusaSlicer",
              ("prusa-slicer", "PrusaSlicer", "prusa-slicer-console")),
}
NAMES = {"orca": "OrcaSlicer", "bambu": "Bambu Studio", "prusa": "PrusaSlicer"}
CONFIG = "Metadata/project_settings.config"
# nozzle, bed, g/cm3, most mm3/s, slowest fan %, of a common roll of each
MATERIALS = {"PLA": (210, 60, 1.24, 12, 100), "PETG": (240, 75, 1.27, 8, 30), "ABS": (250, 100, 1.04, 12, 0),
             "ASA": (255, 100, 1.07, 12, 0), "TPU": (225, 45, 1.21, 3, 60)}
PLATES = ("cool_plate_temp", "eng_plate_temp", "hot_plate_temp", "textured_plate_temp", "textured_cool_plate_temp", "supertack_plate_temp")


def installed():
    """{kind: path} of the slicers on this computer."""
    found = {}
    folders = [os.environ[k] for k in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(k)]
    folders += [os.path.join(f, "Programs") for f in folders if f == os.environ.get("LOCALAPPDATA")]
    for kind, (windows, mac, names) in PLACES.items():
        paths = [Path(f)/windows for f in folders] if os.name == "nt" else [Path(mac)]
        path = next((str(p) for p in paths if p.is_file()), None) or next((p for p in map(shutil.which, names) if p), None)
        if path:
            found[kind] = path
    return found


def pick(name=None):
    """(kind, path) for --slicer: a name, the path of a program, or None for the first one found."""
    if name and (os.sep in name or "/" in name or Path(name).is_file()):
        if not Path(name).is_file():
            raise CADError(f"No slicer at {name}")
        plain = Path(name).name.lower()
        kind = next((k for k in PLACES if k in plain), None)
        if kind is None:
            raise CADError(f"{Path(name).name} is not a slicer CDCAD can drive", hint="OrcaSlicer, Bambu Studio or PrusaSlicer")
        return kind, name
    found = installed()
    if name:
        if name not in found:
            raise CADError(f"{NAMES[name]} was not found", hint=f"found: {', '.join(NAMES[k] for k in found) or 'no slicer'}; "
                           "--slicer also takes the path of the program")
        return name, found[name]
    if not found:
        raise CADError("No slicer found", hint="install OrcaSlicer, Bambu Studio or PrusaSlicer (free), or give its path with --slicer")
    return next(iter(found.items()))


# ---- settings of OrcaSlicer and Bambu Studio

class Presets:
    """Named presets in the slicer's folders: the user's own, and the built-in ones that are plain JSON."""

    def __init__(self, kind, path):
        home = {"nt": os.environ.get("APPDATA", "")}.get(os.name) or os.path.expanduser(
            "~/Library/Application Support" if Path("/Applications").is_dir() else "~/.config")
        name = {"orca": "OrcaSlicer", "bambu": "BambuStudio"}[kind]
        own, built_in = Path(home)/name, Path(path).parent/"resources"/"profiles"
        self.files = {}  # kind of preset: {name: file}; later folders win
        for folder in (built_in, Path(path).parent.parent/"Resources"/"profiles", own/"system", own/"user"):
            for file in folder.glob("**/*.json") if folder.is_dir() else ():
                if file.parent.name in ("base",) or file.parts[-2:-1]:
                    what = next((p for p in reversed(file.parts[:-1]) if p in ("machine", "process", "filament")), None)
                    if what:
                        self.files.setdefault(what, {})[file.stem] = file
        self.own = {what: sorted(n for n, f in files.items() if (own/"user") in f.parents) for what, files in self.files.items()}

    def get(self, what, name):
        """All settings of a preset, with those it inherits."""
        files, settings, chain = self.files.get(what, {}), {}, []
        wanted = name
        while wanted:
            if wanted in chain:
                raise CADError(f"The {what} preset {name!r} inherits from itself")
            if wanted not in files:
                label = "printer" if what == "machine" else what
                if chain:
                    raise CADError(f"The {label} preset {name!r} builds on {wanted!r}, which this slicer keeps in a packed file",
                                   hint="in the slicer, pick your printer and presets, save a project (.3mf), and use --settings project.3mf")
                raise CADError(f"No {label} preset {name!r}", hint=suggest(name, files) or "cdcad slice --list shows your own presets; "
                               "or save a project in the slicer and use --settings project.3mf")
            try:
                data = json.loads(files[wanted].read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise CADError(f"Cannot read preset {files[wanted]}: {exc}") from exc
            settings = {**data, **settings}
            chain.append(wanted)
            wanted = data.get("inherits")
        for key in ("inherits", "from", "type", "name", "instantiation", "setting_id", "include"):
            settings.pop(key, None)
        return settings


def project_settings(path):
    """The complete settings stored in a project or sliced file of OrcaSlicer or Bambu Studio."""
    try:
        with zipfile.ZipFile(path) as archive:
            return json.loads(archive.read(CONFIG))
    except KeyError as exc:
        raise CADError(f"{Path(path).name} has no slicer settings in it", hint="save it as a project in OrcaSlicer or Bambu Studio") from exc
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise CADError(f"Cannot read settings from {path}: {exc}", hint="give a project saved by OrcaSlicer or Bambu Studio (.3mf)") from exc


def plain_settings(bed, nozzle, material):
    """Settings for a printer that is only known by its size: Marlin, one nozzle."""
    x, y, z = (f"{v:g}" for v in bed)
    heat, plate, density, flow, fan = MATERIALS[material]
    settings = {
        "printer_settings_id": "CDCAD plain printer", "print_settings_id": "CDCAD plain process", "filament_settings_id": ["CDCAD " + material],
        "printer_technology": "FFF", "gcode_flavor": "marlin", "printable_area": ["0x0", f"{x}x0", f"{x}x{y}", f"0x{y}"],
        "printable_height": z, "nozzle_diameter": [f"{nozzle:g}"], "use_relative_e_distances": "0",
        "machine_start_gcode": "M140 S[bed_temperature_initial_layer_single]\nM104 S[nozzle_temperature_initial_layer]\nG28 ; home\n"
                               "M190 S[bed_temperature_initial_layer_single]\nM109 S[nozzle_temperature_initial_layer]\nG1 Z5 F3000",
        "machine_end_gcode": "M104 S0\nM140 S0\nG91\nG1 Z5 F3000\nG90\nG28 X\nM84",
        "curr_bed_type": "High Temp Plate", "layer_height": f"{nozzle/2:g}", "initial_layer_print_height": f"{nozzle/2:g}",
        "filament_type": [material], "filament_diameter": ["1.75"], "filament_density": [f"{density:g}"],
        "filament_max_volumetric_speed": [f"{flow:g}"], "fan_min_speed": [f"{fan:g}"], "fan_max_speed": [f"{max(fan, 30 if fan else 0):g}"],
        "nozzle_temperature_range_low": ["180"], "nozzle_temperature_range_high": ["300"],
        "brim_type": "no_brim"}
    _heat(settings, heat, plate)
    return settings


def _heat(settings, nozzle=None, bed=None):
    count = len(settings.get("filament_settings_id") or [0]) if isinstance(settings.get("filament_settings_id"), list) else 1
    if nozzle is not None:
        for key in ("nozzle_temperature", "nozzle_temperature_initial_layer"):
            settings[key] = [f"{nozzle:g}"]*max(count, len(settings.get(key) or []))
    if bed is not None:
        for key in PLATES:
            for name in (key, key + "_initial_layer"):
                settings[name] = [f"{bed:g}"]*max(count, len(settings.get(name) or []))


def orca_choices(settings, choices):
    """The options of ``cdcad slice`` as settings of OrcaSlicer."""
    material = choices.get("material")
    if material and settings.get("printer_settings_id") != "CDCAD plain printer":
        raise CADError("--material goes with --bed; named presets and projects bring their own filament", hint="use --filament, or --temperature")
    _heat(settings, *(choices.get("temperature") or (None, None)))
    if choices.get("layer"):
        settings["layer_height"] = f"{choices['layer']:g}"
    if choices.get("infill") is not None:
        settings["sparse_infill_density"] = f"{choices['infill']:g}%"
    if choices.get("walls"):
        settings["wall_loops"] = str(choices["walls"])
    if choices.get("supports") is not None:
        settings["enable_support"] = "1" if choices["supports"] else "0"
    if choices.get("brim"):
        settings["brim_type"], settings["brim_width"] = "outer_only", f"{choices['brim']:g}"
    for key, value in choices.get("set", {}).items():
        now = settings.get(key)
        settings[key] = [value]*max(1, len(now)) if isinstance(now, list) else value


def _area(settings):
    corners = np.array([[float(v) for v in c.split("x")] for c in settings.get("printable_area") or []], dtype=float).reshape(-1, 2)
    if len(corners) < 3:
        raise CADError("These settings don't say how big the bed is", hint="use a project or presets with a printer in them")
    height = settings.get("printable_height")
    return [*corners.min(axis=0).tolist(), *corners.max(axis=0).tolist(), float(height) if height else None]


def _run(argv, folder):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=folder,
                              timeout=1800, stdin=subprocess.DEVNULL)
    except OSError as exc:
        raise CADError(f"Cannot start {argv[0]}: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CADError("The slicer did not finish within 30 minutes") from exc
    text = (done.stdout + "\n" + done.stderr).strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    telling = [line for line in lines if re.search(r"error|invalid|cannot|can't|failed|outside|empty|must|require", line, re.I)
               and "found error, exit" not in line]
    return done.returncode, " | ".join((telling or lines)[-3:])[:600]


def orca(path, mesh, settings, folder):
    """Slice with OrcaSlicer or Bambu Studio: a project with this model and these settings goes in."""
    from .mesh import export_3mf
    source, project = io.BytesIO(export_3mf(mesh)), Path(folder)/"model.3mf"
    with zipfile.ZipFile(source) as archive, zipfile.ZipFile(project, "w", zipfile.ZIP_DEFLATED) as out:
        for name in archive.namelist():
            data = archive.read(name)
            if name.endswith(".model"):  # only files that claim to come from the slicer have their settings read
                data = data.replace(b'<metadata name="Application">CDCAD</metadata>',
                                    b'<metadata name="Application">BambuStudio-02.05.00.00</metadata>'
                                    b'<metadata name="BambuStudio:3mfVersion">1</metadata>', 1)
                data = data.replace(b' xmlns="http', b' xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns="http', 1)
            out.writestr(name, data)
        out.writestr(CONFIG, json.dumps({**settings, "from": "project", "name": "project_settings", "version": settings.get("version", "02.05.00.00")}))
    state = Path(folder)/"state"
    state.mkdir()
    code, said = _run([path, "--datadir", str(state), "--slice", "0", "--outputdir", str(folder), str(project)], folder)
    made = sorted(Path(folder).glob("plate_*.gcode"))
    if not made:
        raise CADError(f"The slicer made no G-code: {said or f'exit code {code}'}", hint="open the model with these settings in the slicer to see why")
    return made[0]


def prusa(path, mesh, config, choices, bed, nozzle, folder):
    """Slice with PrusaSlicer. ``config`` is a settings file it can load, or None for a plain printer."""
    from .mesh import export_bytes
    lines = {}
    if config is None:
        x, y, z = bed
        heat, plate, density, flow, fan = MATERIALS[choices.get("material") or "PLA"]
        lines = {"bed_shape": f"0x0,{x:g}x0,{x:g}x{y:g},0x{y:g}", "max_print_height": f"{z:g}", "nozzle_diameter": f"{nozzle:g}",
                 "gcode_flavor": "marlin2", "filament_diameter": "1.75", "filament_density": f"{density:g}",
                 "filament_type": choices.get("material") or "PLA", "filament_max_volumetric_speed": f"{flow:g}",
                 "layer_height": f"{nozzle/2:g}", "first_layer_height": f"{nozzle/2:g}", "min_fan_speed": f"{fan:g}",
                 "temperature": f"{heat:g}", "first_layer_temperature": f"{heat:g}", "bed_temperature": f"{plate:g}",
                 "first_layer_bed_temperature": f"{plate:g}",
                 "start_gcode": r"M140 S[first_layer_bed_temperature]\nM104 S[first_layer_temperature]\nG28 ; home\n"
                                r"M190 S[first_layer_bed_temperature]\nM109 S[first_layer_temperature]\nG1 Z5 F3000",
                 "end_gcode": r"M104 S0\nM140 S0\nG91\nG1 Z5 F3000\nG90\nG28 X\nM84"}
    elif choices.get("material"):
        raise CADError("--material goes with --bed; a settings file brings its own filament", hint="use --temperature")
    if choices.get("temperature"):
        heat, plate = choices["temperature"]
        lines |= {"temperature": f"{heat:g}", "first_layer_temperature": f"{heat:g}", "bed_temperature": f"{plate:g}",
                  "first_layer_bed_temperature": f"{plate:g}"}
    for key, name, form in (("layer", "layer_height", "{:g}"), ("infill", "fill_density", "{:g}%"), ("walls", "perimeters", "{}"), ("brim", "brim_width", "{:g}")):
        if choices.get(key) is not None:
            lines[name] = form.format(choices[key])
    if choices.get("supports") is not None:
        lines["support_material"] = "1" if choices["supports"] else "0"
    lines |= {key: value.replace("\n", r"\n") for key, value in choices.get("set", {}).items()}
    own, model, made = Path(folder)/"cdcad.ini", Path(folder)/"model.stl", Path(folder)/"model.gcode"
    own.write_text("".join(f"{k} = {v}\n" for k, v in lines.items()), encoding="utf-8")
    model.write_bytes(export_bytes(mesh, model))
    argv = [path, "--export-gcode", "--datadir", str(Path(folder)/"state")]
    argv += ["--load", str(Path(config).resolve())] if config else []
    code, said = _run([*argv, "--load", str(own), "--output", str(made), str(model)], folder)
    if not made.is_file():
        raise CADError(f"PrusaSlicer made no G-code: {said or f'exit code {code}'}", hint="open the model with these settings in the slicer to see why")
    return made


def slice_solid(mesh, output, slicer=None, project=None, presets=None, bed=None, nozzle=None, choices=None):
    """G-code bytes for a mesh, the Toolpath read back, the bed, and the name of the slicer.
    Settings come from exactly one of ``project`` (a file), ``presets`` ((printer, process,
    filament) names) and ``bed`` (x, y, z)."""
    from .gcode import read
    choices = {k: v for k, v in (choices or {}).items() if v is not None}
    kind, path = pick(slicer)
    nozzle = nozzle or 0.4
    if not mesh.is_volume:
        raise CADError("Only a closed solid can be sliced", hint="cdcad inspect shows what is wrong; cdcad edit --repair may fix it")
    mesh = mesh.copy()
    size = mesh.extents
    with tempfile.TemporaryDirectory(prefix="cdcad-", ignore_cleanup_errors=True) as folder:
        if kind == "prusa":
            if presets:
                raise CADError("PrusaSlicer presets can't be named here", hint="export them in PrusaSlicer (File > Export > Export Config) and use --settings config.ini")
            area = [0, 0, bed[0], bed[1], bed[2]] if bed else None
            _fits(size, area)
            made = prusa(path, mesh, project, choices, bed, nozzle, folder)
        else:
            if project:
                if Path(project).suffix.lower() != ".3mf":
                    raise CADError(f"{NAMES[kind]} settings come from a project saved as .3mf", hint="or name presets with --printer, --process and --filament")
                settings = project_settings(project)
            elif presets:
                known = Presets(kind, path)
                settings = {}
                for what, key, name in zip(("machine", "process", "filament"), ("printer_settings_id", "print_settings_id", "filament_settings_id"), presets):
                    settings |= known.get(what, name)
                    settings[key] = [name] if what == "filament" else name
                if settings.get("default_bed_type"):  # else the slicer takes its cool plate, with a colder bed
                    settings.setdefault("curr_bed_type", settings["default_bed_type"])
            else:
                settings = plain_settings(bed, nozzle, choices.get("material") or "PLA")
            orca_choices(settings, choices)
            area = _area(settings)
            _fits(size, area)
            low, high = mesh.bounds
            mesh.apply_translation([(area[0] + area[2] - low[0] - high[0])/2, (area[1] + area[3] - low[1] - high[1])/2, -low[2]])
            made = orca(path, mesh, settings, folder)
        data = made.read_bytes()
        found = read(made)
    unknown = [k for k, v in choices.get("set", {}).items() if k not in found.settings]
    if unknown and found.settings:
        raise CADError(f"{NAMES[kind]} has no setting {unknown[0]!r}", hint=suggest(unknown[0], found.settings) or "names are those in its G-code files")
    return data, found, area, NAMES[kind], mesh


def _fits(size, area):
    if area is None:
        return
    wide, deep = area[2] - area[0], area[3] - area[1]
    if size[0] > wide + 1e-3 or size[1] > deep + 1e-3 or (area[4] and size[2] > area[4] + 1e-3):
        room = f"{wide:g} x {deep:g}" + (f" x {area[4]:g}" if area[4] else "")
        raise CADError(f"The model ({size[0]:.1f} x {size[1]:.1f} x {size[2]:.1f} mm) does not fit the printer ({room} mm)",
                       hint="turn it with cdcad edit --rotate, or cut it with --cut")
