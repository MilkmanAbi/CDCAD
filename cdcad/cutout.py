"""Taking an object out of its photo: where it is comes from a small neural network, a box or a few
marks; where exactly its edge runs comes from the colours of the full-size picture."""
import hashlib
import io
import math
import os
import sys
from pathlib import Path

import numpy as np

from ._common import CADError, atomic_bytes

WORK = 1400  # longer side the object is searched at
_SOURCE = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/"
MODELS = {
    "small": {"file": "u2netp.onnx", "size": 4_574_861, "side": 320, "mean": (0.485, 0.456, 0.406), "spread": (0.229, 0.224, 0.225),
              "sha256": "309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8", "about": "U²-Net small, 4.6 MB, under a second",
              "licence": "Apache-2.0, as stated by the U²-Net project"},
    "large": {"file": "isnet-general-use.onnx", "size": 178_648_008, "side": 1024, "mean": (0.5, 0.5, 0.5), "spread": (1.0, 1.0, 1.0),
              "sha256": "60920e99c45464f2ba57bee2ad08c919a52bbf852739e96947fbb4358c0d964a", "about": "IS-Net, 179 MB, a few seconds, for fine or crowded scenes",
              "licence": "the IS-Net project puts its code under Apache-2.0 and offers its training pictures for non-commercial use only; ask its authors before commercial use"},
}


def opencv():
    try:
        import cv2
    except ImportError as exc:
        raise CADError("Cutting an object out of a photo needs OpenCV", hint='pip install "cdcad[photo]"') from exc
    return cv2


def model_folder():
    if os.environ.get("CDCAD_MODELS"):
        return Path(os.environ["CDCAD_MODELS"])
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home()/"AppData"/"Local")/"cdcad"/"models"
    if sys.platform == "darwin":
        return Path.home()/"Library"/"Caches"/"cdcad"/"models"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home()/".cache")/"cdcad"/"models"


def installed():
    return [name for name, model in MODELS.items() if (model_folder()/model["file"]).is_file()]


def fetch(name):
    """Download a model once and check that it is the expected file. Nothing else here uses the network."""
    import urllib.request
    model, target = MODELS[name], model_folder()/MODELS[name]["file"]
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == model["sha256"]:
        return target, False
    try:
        with urllib.request.urlopen(_SOURCE + model["file"], timeout=60) as answer:  # noqa: S310  a fixed https address
            data = answer.read(model["size"] + 1)
    except OSError as exc:
        raise CADError(f"Cannot download {model['file']}: {exc}", hint=f"get it from {_SOURCE}{model['file']} and put it in {target.parent}") from exc
    if hashlib.sha256(data).hexdigest() != model["sha256"]:
        raise CADError(f"The downloaded {model['file']} is not the expected file; it was not kept")
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_bytes(target, data)
    return target, True


def likely(rgb, name, box=None):
    """How likely each pixel belongs to the main object, 0 to 1, by the network. With a ``box`` it
    sees only that part of the picture, in more detail."""
    from PIL import Image
    cv2 = opencv()
    model = MODELS[name]
    path = model_folder()/model["file"]
    if not path.is_file():
        raise CADError(f"The {name} model is not on this computer", hint=f"cdcad cutout --get-model {name}, or show where the object is with --box")
    if path.stat().st_size != model["size"]:
        raise CADError(f"{path} is damaged", hint=f"cdcad cutout --get-model {name} fetches it again")
    whole = rgb.shape[:2]
    x0, y0, x1, y1 = 0, 0, whole[1], whole[0]
    if box is not None:
        room = 0.12*max(box[2] - box[0], box[3] - box[1])
        x0, y0 = max(0, int(box[0] - room)), max(0, int(box[1] - room))
        x1, y1 = min(x1, math.ceil(box[2] + room)), min(y1, math.ceil(box[3] + room))
    rgb = rgb[y0:y1, x0:x1]
    side = model["side"]
    small = np.asarray(Image.fromarray(rgb).resize((side, side), Image.Resampling.LANCZOS), dtype=np.float32)
    small = (small/max(float(small.max()), 1.0) - np.array(model["mean"], np.float32))/np.array(model["spread"], np.float32)
    try:
        # OpenCV opens a file by its name only when the name is plain ASCII on Windows.
        net = cv2.dnn.readNetFromONNX(np.fromfile(path, dtype=np.uint8))
        net.setInput(small.transpose(2, 0, 1)[None])
        found = net.forward(net.getUnconnectedOutLayersNames())[0][0, 0]
    except cv2.error as exc:
        raise CADError(f"OpenCV {cv2.__version__} cannot run the model", hint="pip install --upgrade opencv-python-headless") from exc
    found = (found - found.min())/max(float(found.max() - found.min()), 1e-6)
    chance = np.zeros(whole, dtype=np.float32)
    chance[y0:y1, x0:x1] = np.clip(cv2.resize(found, rgb.shape[1::-1], interpolation=cv2.INTER_LINEAR), 0, 1)
    return chance


def separate(rgb, chance=None, box=None, inside=(), outside=(), holes=True):
    """Boolean mask of the object at the picture's size. ``chance`` is the network's opinion, ``box``
    encloses the object as (x0, y0, x1, y1), ``inside`` and ``outside`` are pixels known to be
    object or background. The network sees a part as a whole and overlooks its holes; with ``holes``
    the places inside that look like the background are opened again."""
    cv2 = opencv()
    rows, cols = rgb.shape[:2]
    factor = min(1.0, WORK/max(rows, cols))
    size = max(8, round(cols*factor)), max(8, round(rows*factor))
    small = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA)[:, :, ::-1].copy()
    reach = max(size)/100
    marks = np.full(small.shape[:2], cv2.GC_PR_BGD, np.uint8)
    disc = lambda r: cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*max(1, round(r)) + 1,)*2)
    if chance is not None:
        chance = cv2.resize(chance.astype(np.float32), size, interpolation=cv2.INTER_LINEAR)
        marks[chance > 0.5] = cv2.GC_PR_FGD
        marks[cv2.erode((chance > 0.8).astype(np.uint8), disc(reach)) > 0] = cv2.GC_FGD
        marks[cv2.dilate((chance > 0.2).astype(np.uint8), disc(1.5*reach)) == 0] = cv2.GC_BGD
    else:
        marks[:] = cv2.GC_PR_FGD
    if box is not None:
        x0, y0, x1, y1 = (v*factor for v in box)
        out = np.ones(marks.shape, dtype=bool)
        out[max(0, round(y0)):max(0, round(y1)), max(0, round(x0)):max(0, round(x1))] = False
        marks[out] = cv2.GC_BGD
    for places, value in ((inside, cv2.GC_FGD), (outside, cv2.GC_BGD)):
        for x, y in places:
            cv2.circle(marks, (round(x*factor), round(y*factor)), max(2, round(reach)), value, -1)
    if not (marks & 1).any() or (marks & 1).all():
        raise CADError("The object can't be told from the background", hint="draw a box around it with --box X0 Y0 X1 Y1, with some background left inside")
    cv2.setRNGSeed(1)
    try:
        cv2.grabCut(small, marks, None, np.zeros((1, 65)), np.zeros((1, 65)), 6, cv2.GC_INIT_WITH_MASK)
        if holes and chance is not None:
            again = _background_inside(small, marks & 1, marks)
            for x, y in inside:
                cv2.circle(again, (round(x*factor), round(y*factor)), max(2, round(reach)), cv2.GC_FGD, -1)
            cv2.grabCut(small, again, None, np.zeros((1, 65)), np.zeros((1, 65)), 2, cv2.GC_INIT_WITH_MASK)
            marks = np.where(_openings(marks & 1, again & 1), cv2.GC_BGD, marks)
    except cv2.error as exc:
        raise CADError("The object can't be told from the background", hint="mark a place on it with --object X Y and one beside it with --background X Y") from exc
    mask = cv2.resize((marks & 1).astype(np.float32), (cols, rows), interpolation=cv2.INTER_LINEAR) > 0.5
    return _kept(mask, inside)


def _background_inside(picture, whole, marks):
    """Marks for a second look, with the parts of the object whose colours are much more common right
    around it than on it taken for background."""
    cv2 = opencv()
    from scipy import ndimage
    ys, xs = np.nonzero(whole)
    reach = max(3, round(0.15*max(np.ptp(xs), np.ptp(ys))))
    around = (cv2.dilate(whole, np.ones((2*reach + 1,)*2, np.uint8)) == 1) & (whole == 0)
    bins = cv2.cvtColor(cv2.GaussianBlur(picture, (0, 0), 1.0), cv2.COLOR_BGR2Lab).astype(int)//8
    cell = bins[:, :, 0]*1024 + bins[:, :, 1]*32 + bins[:, :, 2]
    common = []
    for part in (around, whole == 1):
        counts = np.bincount(cell[part], minlength=32**3).reshape(32, 32, 32).astype(float)
        common.append(ndimage.gaussian_filter(counts/max(counts.sum(), 1), 0.7).ravel())
    paper = (common[0] > 3*common[1] + 1e-6)[cell].astype(np.float32)
    share = lambda size: cv2.boxFilter(paper, -1, (size, size))
    again = marks.copy()
    again[again == cv2.GC_FGD] = cv2.GC_PR_FGD
    again[(share(5) > 0.5) & (whole == 1)] = cv2.GC_PR_BGD
    # Whole patches of it are certain; single pixels may be a print or a reflection.
    again[(share(11) > 0.9) & (whole == 1)] = cv2.GC_BGD
    return again


def _openings(whole, carved):
    """What was carved out of the inside of an object, without crumbs and without its outer edge."""
    from scipy import ndimage
    label, count = ndimage.label((whole == 1) & (carved == 0))
    rim = ndimage.binary_dilation(whole == 0, iterations=2)
    sizes = np.bincount(label.ravel(), minlength=count + 1)
    keep = sizes > 2e-3*whole.sum()
    keep[np.unique(label[rim])] = False
    keep[0] = False
    return keep[label]


def _kept(mask, inside):
    """Without crumbs: the largest piece, others of a tenth of its size or marked as object, and
    no pinholes."""
    from scipy import ndimage
    label, count = ndimage.label(mask)
    if not count:
        raise CADError("Nothing in the picture was recognised as an object", hint="draw a box around it with --box X0 Y0 X1 Y1")
    sizes = np.bincount(label.ravel())
    sizes[0] = 0
    keep = sizes >= 0.1*sizes.max()
    for x, y in inside:
        keep[label[min(max(int(y), 0), mask.shape[0] - 1), min(max(int(x), 0), mask.shape[1] - 1)]] = True
    keep[0] = False
    mask = keep[label]
    holes, count = ndimage.label(~mask)
    if count:
        sizes = np.bincount(holes.ravel())
        sizes[0] = mask.size
        mask |= (sizes < 5e-4*mask.sum())[holes]
    return mask


def feather(rgb, mask, reach=None):
    """(how much of each pixel the object covers, share of its edge without contrast). Near the edge
    every pixel is compared with the colours of the object and of the background right next to it."""
    cv2 = opencv()
    reach = reach or max(2, round(max(mask.shape)/500))
    solid = mask.astype(np.uint8)
    disc = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*reach + 1,)*2)
    core, shell = cv2.erode(solid, disc, borderValue=1), cv2.dilate(solid, disc)
    band = (core == 0) & (shell == 1)
    window = (6*reach + 1,)*2
    picture = rgb.astype(np.float32)/255
    means = []
    for sure in (core == 1, shell == 0):
        share = cv2.boxFilter(sure.astype(np.float32), -1, window)
        means.append((cv2.boxFilter(picture*sure[:, :, None], -1, window)/np.maximum(share, 1e-6)[:, :, None], share > 1e-3))
    (front, has_front), (back, has_back) = means
    apart = front - back
    size = (apart**2).sum(axis=2)
    cover = ((picture - back)*apart).sum(axis=2)/np.maximum(size, 1e-6)
    clear = has_front & has_back & (size > 0.08**2)
    plain = cv2.GaussianBlur(solid.astype(np.float32), (0, 0), max(1.0, reach/3))
    alpha = np.where(band, np.where(clear, np.clip(cover, 0, 1), plain), solid)
    rim = band & (cv2.morphologyEx(solid, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8)) > 0)
    weak = float((~clear)[rim].mean()) if rim.any() else 0.0
    # What the colours call object outside the piece itself is texture of the background.
    joined = cv2.connectedComponents((alpha > 0.5).astype(np.uint8), connectivity=4)[1]
    own = np.unique(joined[(core == 1) & (joined > 0)])
    alpha = np.where((alpha > 0.5) & ~np.isin(joined, own) & (core == 0), 0, alpha)
    gaps = cv2.connectedComponents((alpha <= 0.5).astype(np.uint8), connectivity=8)[1]
    own = np.unique(gaps[(shell == 0) & (gaps > 0)])
    return np.where((alpha <= 0.5) & ~np.isin(gaps, own) & (shell == 1), 1, alpha).astype(np.float32), weak


def picture_bytes(rgb, alpha, dpi=None):
    """PNG with the background transparent; its colours stay in the file."""
    from PIL import Image, PngImagePlugin
    notes = PngImagePlugin.PngInfo()
    if dpi:  # exact, and different from the resolution any camera writes; cdcad trace reads it
        notes.add_text("cdcad:pixel_size", repr(float(25.4/dpi)))
    image = Image.fromarray(np.dstack([rgb, np.round(alpha*255).astype(np.uint8)]))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", pnginfo=notes, **({"dpi": (dpi, dpi)} if dpi else {}))
    return buffer.getvalue()


def preview_bytes(rgb, alpha):
    """PNG to judge the cut by: the background dimmed, the edge drawn in red."""
    from PIL import Image
    cv2 = opencv()
    shown = rgb*(0.25 + 0.75*alpha[:, :, None]) + 255*0.45*(1 - alpha[:, :, None])
    shown = np.clip(shown, 0, 255).astype(np.uint8).copy()
    lines = cv2.findContours((alpha > 0.5).astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)[0]
    cv2.drawContours(shown, lines, -1, (230, 30, 30), max(1, math.ceil(max(rgb.shape)/700)))
    image = Image.fromarray(shown)
    image.thumbnail((1400, 1400))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
