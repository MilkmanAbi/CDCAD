"""cdcad cutout: the object of a photo without its background, ready for cdcad trace."""
import argparse
from pathlib import Path

import numpy as np

from .._common import CADError, atomic_bytes
from .existing import _sheet, _target

CUTOUT_HELP = """\
Look at --preview before you use the result: it shows what was kept and where the edge runs.
  cdcad cutout photo.jpg -o cut.png --preview check.png            finds the main object by itself (needs the model, see below)
  cdcad cutout photo.jpg -o cut.png --box 210 80 900 760           the object inside this box; works without the model too
  cdcad cutout photo.jpg -o cut.png --object 400 300 --background 420 700       put right what it got wrong
  cdcad cutout photo.jpg -o cut.png --sheet a4                     straightened, with the real scale of the sheet it lies on
Then cdcad trace cut.png --width 80 -o part.stl; after --sheet the picture knows its own scale and needs no --width.
cdcad cutout --get-model small downloads the 4.6 MB network once (large: 179 MB). That is the only thing it downloads.
The large one was trained on pictures offered for non-commercial use only; use small for commercial work."""


def register(s):
    c = s.add_parser("cutout", help="Take an object out of its photo: background removed, edge at full resolution",
                     epilog=CUTOUT_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    c.set_defaults(handler=cutout)
    c.add_argument("input", nargs="?", help="PNG, JPEG or other picture")
    c.add_argument("-o", "--output", help="PNG to write, with a transparent background")
    c.add_argument("--model", choices=["auto", "small", "large", "none"], default="auto",
                   help="Network that finds the object (auto: the best one downloaded; none needs --box)")
    c.add_argument("--box", nargs=4, type=float, metavar=("X0", "Y0", "X1", "Y1"), help="The object is inside this box, in pixels from the top left")
    c.add_argument("--object", nargs=2, type=float, action="append", default=[], metavar=("X", "Y"), help="This pixel is on the object; repeatable")
    c.add_argument("--background", nargs=2, type=float, action="append", default=[], metavar=("X", "Y"), help="This pixel is background; repeatable")
    c.add_argument("--no-holes", action="store_true", help="Don't look for holes in the object")
    c.add_argument("--sheet", help="It lies on this sheet: a4, a3, a5, letter, card, or WIDTHxHEIGHT in mm. Straightens the picture")
    c.add_argument("--corners", nargs=8, type=float, metavar=("X", "Y")*4, help="The sheet's corners in pixels, if they are not found")
    c.add_argument("--preview", help="Also write a PNG with the background dimmed and the edge drawn")
    c.add_argument("--force", action="store_true", help="Replace existing files")
    c.add_argument("--get-model", choices=["small", "large"], help="Download this network and check it, then stop unless a picture is given")


def _load(path):
    from PIL import Image, ImageOps, UnidentifiedImageError
    try:
        with Image.open(path) as opened:
            image = ImageOps.exif_transpose(opened)
            seen = image.getchannel("A").getextrema() if "A" in image.getbands() else (255, 255)
            image = image.convert("RGBA")
    except (UnidentifiedImageError, OSError) as exc:
        raise CADError(f"Cannot read picture {path.name}: {exc}", hint="use PNG, JPEG, BMP, TIFF or WebP") from exc
    if seen[0] < 128 <= seen[1]:
        raise CADError(f"{path.name} already has a transparent background", hint="cdcad trace uses it as it is")
    if min(image.size) < 32:
        raise CADError("The picture is smaller than 32 x 32 pixels")
    return np.asarray(image.convert("RGB"))


def cutout(args):
    from .. import cutout as cut
    result = {"ok": True}
    if args.get_model:
        path, new = cut.fetch(args.get_model)
        result |= {"model": args.get_model, "model_path": str(path), "downloaded": new, "licence": cut.MODELS[args.get_model]["licence"]}
        if not args.input:
            return result
    if not args.input or not args.output:
        raise CADError("cutout needs a picture and -o cut.png", hint="or --get-model small to download the network")
    cv2 = cut.opencv()
    source = Path(args.input).resolve()
    output = _target(args.output, args.force, (".png",))
    shown = _target(args.preview, args.force, (".png",)) if args.preview else None
    if shown == output or output == source or shown == source:
        raise CADError("The picture, --output and --preview must be three different files")
    if not source.is_file():
        raise CADError(f"No such picture: {source}")
    if args.corners and not args.sheet:
        raise CADError("--corners goes with --sheet")
    rgb = _load(source)
    box, marks = args.box, {"--object": args.object, "--background": args.background}
    for name, places in [("--box", [box[:2], box[2:]] if box else []), *marks.items()]:
        for x, y in places:
            if not (0 <= x <= rgb.shape[1] and 0 <= y <= rgb.shape[0]):
                raise CADError(f"{name} {x:g} {y:g} is outside the picture", hint=f"it is {rgb.shape[1]} x {rgb.shape[0]} pixels")
    if box and not (box[2] - box[0] >= 8 and box[3] - box[1] >= 8):
        raise CADError("--box is X0 Y0 X1 Y1 with the top left corner first")
    result |= {"picture": [rgb.shape[1], rgb.shape[0]]}
    pixel = None
    if args.sheet:
        from ..trace import find_sheet, flatten, order_corners
        size = _sheet(args.sheet)
        grey = rgb @ np.array([0.299, 0.587, 0.114])/255
        corners = order_corners(np.reshape(args.corners, (4, 2))) if args.corners else find_sheet(grey)
        planes = [flatten(rgb[:, :, k].astype(float), corners, size) for k in range(3)]
        pixel = planes[0][1]
        rgb = np.clip(np.round(np.dstack([p[0] for p in planes])), 0, 255).astype(np.uint8)
        rows, cols = rgb.shape[:2]
        turn = cv2.getPerspectiveTransform(corners.astype(np.float32), np.float32([[0, 0], [cols, 0], [cols, rows], [0, rows]]))
        moved = lambda places: cv2.perspectiveTransform(np.float32(places).reshape(-1, 1, 2), turn).reshape(-1, 2).tolist() if len(places) else []
        if box:
            around = np.array(moved([[box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]]]))
            box = [*np.maximum(around.min(axis=0), 0), *np.minimum(around.max(axis=0), [cols, rows])]
        marks = {k: moved(v) for k, v in marks.items()}
        result |= {"corners": corners.round(1).tolist(), "straightened": [cols, rows]}
    model = args.model
    if model == "auto":
        ready = cut.installed()
        model = "large" if "large" in ready else "small" if "small" in ready else "none" if box else None
        if model is None:
            raise CADError("Finding the object by itself needs the network, which is not downloaded yet",
                           hint="cdcad cutout --get-model small (4.6 MB, once), or show where the object is with --box X0 Y0 X1 Y1")
    if model == "none" and not box:
        raise CADError("Without a model, show where the object is", hint="--box X0 Y0 X1 Y1 in pixels")
    chance = cut.likely(rgb, model, box) if model != "none" else None
    mask = cut.separate(rgb, chance, box, marks["--object"], marks["--background"], not args.no_holes)
    alpha, weak = cut.feather(rgb, mask)
    solid = alpha > 0.5
    if not solid.any():
        raise CADError("Nothing in the picture was recognised as an object", hint="draw a box around it with --box X0 Y0 X1 Y1")
    ys, xs = np.nonzero(solid)
    from scipy import ndimage
    dpi = 25.4/pixel if pixel else None
    atomic_bytes(output, cut.picture_bytes(rgb, alpha, dpi))
    result |= {"path": str(output), "model": model, "object": [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1],
               "covers_percent": round(100*float(solid.mean()), 1), "pieces": int(ndimage.label(solid)[1]), "holes": int(ndimage.label(np.pad(~solid, 1, constant_values=True), np.ones((3, 3)))[1]) - 1, "unclear_edge_percent": round(100*weak, 1)}
    if pixel:
        result |= {"dpi": round(dpi, 4), "size_mm": [round((int(np.ptp(xs)) + 1)*pixel, 2), round((int(np.ptp(ys)) + 1)*pixel, 2)]}
    notes = []
    if ys.min() == 0 or xs.min() == 0 or ys.max() == rgb.shape[0] - 1 or xs.max() == rgb.shape[1] - 1:
        notes.append("the object reaches the edge of the picture, so part of it may be missing")
    if model == "none":
        notes.append("found by colour alone, which takes a dark shadow for part of the object; look at --preview")
    if weak > 0.1:
        notes.append("part of the edge has the same colour as the background there and is only estimated; look at --preview")
    if result["pieces"] > 1:
        notes.append("more than one piece was kept; narrow it with --box, or mark the unwanted with --background X Y")
    if notes:
        result["notes"] = notes
    if shown:
        atomic_bytes(shown, cut.preview_bytes(rgb, alpha))
        result["preview"] = str(shown)
    result["next"] = f"cdcad trace {output.name} " + ("" if dpi else "--width MM ") + "--regular -o part.stl"
    return result
