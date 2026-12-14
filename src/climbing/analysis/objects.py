"""Tell what each SAM object is, and draw one boulder from them.

Usage::

    uv run climbing-objects --train   # train on the hand labels, print scores
    uv run climbing-objects           # classify every segmented photo

SAM (:mod:`climbing.analysis.segments`) cuts each photo into objects without
knowing what they are. Two classifiers, trained on objects labelled by hand
(:mod:`climbing.analysis.labelling`), name them:

- the **kind** (:data:`KINDS`): hold, start or finish arrow (``marker``, a
  small arrow of the boulder's colour pointing at a hold), volume, wall or
  other (ceiling, floor, mats, noise...). A logistic regression on simple measures of the object
  (:func:`object_features`: size, shape, colour, contrast with its
  surroundings) and on the DINOv2 vector of a zoom on it (:func:`object_crop`);
- the **colour** of a hold, with the names of ``boulders.hold_color``: a
  gradient boosting on the simple measures only (the DINOv2 vectors confuse
  colours).

Both are scored with cross-validation grouped by photo (``--train``). The
trained models are saved to :data:`MODEL_FILE`; each photo's objects to
``data/objects/<photo name>.json`` (``{object: [kind, colour]}``).

:func:`boulder_view` then draws one boulder without its hold colour, which
gives the level away: its holds light, the volumes (usable by every boulder)
mid grey, the rest dark. Arrows are left out; holds screwed onto volumes or
other holds, holds cut in two by SAM and holds too small for SAM are
recovered from the colour mask of :mod:`climbing.analysis.vision`
(:func:`boulder_masks`).
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from PIL import Image
from scipy import ndimage
from tqdm.auto import tqdm

from climbing.analysis import vision
from climbing.analysis.labelling import LABEL_FILE, load_labels
from climbing.analysis.segments import SEGMENT_DIR, shrunk
from climbing.analysis.segments import load_labels as load_label_map
from climbing.database.photos import PHOTO_DIR

#: Object kinds, as in the hand labels (``hold:<colour>`` counts as ``hold``).
KINDS = ("hold", "marker", "volume", "wall", "other")

#: Trained classifiers (git-ignored, like all of ``data/``).
MODEL_FILE = Path("data/models/objects.joblib")
#: Folder of the classified objects of each photo.
OBJECT_DIR = Path("data/objects")

#: Objects smaller than this (pixels of the label map) are not classified.
MIN_PIXELS = 10

#: Colour-mask pieces kept as small holds (:func:`boulder_masks`): size, as a
#: share of the photo. Smaller ones are noise or bolt holes.
SMALL_HOLD_MIN = 30e-6
SMALL_HOLD_MAX = 0.004
#: An object is "painted" in a colour (a wall panel, the ceiling...) when this
#: share of its pixels is of that colour: colour-mask pieces on it are not holds.
PAINTED_SHARE = 0.04
#: An object classified as a hold of another colour still counts when this
#: share of its pixels is of the boulder's colour (texture or lighting fooled
#: the colour classifier).
COLOUR_VOTE = 0.5
#: Same, for objects touching a hold of the boulder (a hold cut in two by SAM).
SPLIT_SHARE = 0.3
#: Start and finish arrows: colour-mask pieces at most this big (share of the
#: photo) and at most this far from a hold (share of the photo's long side).
ARROW_MAX = 400e-6
ARROW_GAP = 0.03
#: Small colour-mask pieces longer than this many times their width are seams,
#: panel edges or shadow lines, not holds.
PIECE_ELONGATION = 4.0
#: The black colour mask is only "dark": it also catches shadows and the dark
#: background. A small black piece is a hold when it is this much darker
#: (grey level, 0-1) than the ring of pixels around it; shadows fade out.
BLACK_CONTRAST = 0.2
#: Width of that ring, in pixels of the shrunk photo.
RING_WIDTH = 4


def object_features(
    rgb: np.ndarray, hsv: np.ndarray, labels: np.ndarray, segment: int
) -> dict:
    """Simple measures of one object.

    ``rgb`` and ``hsv`` are ``(height, width, 3)`` arrays in 0-1 of the photo
    the label map was made on. Size and position are shares of the photo, so
    the measures do not depend on its resolution.
    """
    mask = labels == segment
    area = mask.sum()
    ys, xs = np.nonzero(mask)
    height, width = ys.max() - ys.min() + 1, xs.max() - xs.min() + 1
    inner = ndimage.binary_erosion(mask)
    ring = ndimage.binary_dilation(mask, iterations=6) & ~mask
    f: dict[str, float] = {
        "log_area": float(np.log(area / mask.size)),
        "fill": area / (height * width),
        "aspect": float(np.log(height / width)),
        "compact": (area - inner.sum()) / np.sqrt(area),
        "cy": ys.mean() / mask.shape[0],
        "cx": xs.mean() / mask.shape[1],
        "touches_edge": float(
            ys.min() == 0
            or xs.min() == 0
            or ys.max() == mask.shape[0] - 1
            or xs.max() == mask.shape[1] - 1
        ),
        "n_parts": float(ndimage.label(mask)[1]),
    }
    hue = hsv[..., 0][mask] * 2 * np.pi
    f["hue_cos"], f["hue_sin"] = float(np.cos(hue).mean()), float(np.sin(hue).mean())
    f["hue_conc"] = float(np.hypot(f["hue_cos"], f["hue_sin"]))
    for name, channel in (("sat", 1), ("val", 2)):
        values = hsv[..., channel][mask]
        f[f"{name}_med"], f[f"{name}_std"] = (
            float(np.median(values)),
            float(values.std()),
        )
        f[f"{name}_p10"] = float(np.percentile(values, 10))
        f[f"{name}_p90"] = float(np.percentile(values, 90))
        around = hsv[..., channel][ring]
        f[f"{name}_ring"] = (
            float(np.median(around)) - f[f"{name}_med"] if ring.any() else 0.0
        )
    for i, c in enumerate("rgb"):
        f[f"{c}_mean"] = float(rgb[..., i][mask].mean())
        around = rgb[..., i][ring]
        f[f"{c}_ring"] = float(around.mean()) - f[f"{c}_mean"] if ring.any() else 0.0
    gy, gx = np.gradient(rgb.mean(axis=2))
    f["grad_in"] = float(np.hypot(gx, gy)[inner].mean()) if inner.any() else 0.0
    return f


#: Names of :func:`object_features`, in a fixed order.
FEATURES = list(
    object_features(
        np.zeros((3, 3, 3)),
        np.zeros((3, 3, 3)),
        np.array([[0, 0, 0], [0, 0, 0], [0, 0, 0]]),
        0,
    )
)


def object_crop(image: Image.Image, mask: np.ndarray) -> Image.Image:
    """A square zoom on the object, the rest dimmed (input of DINOv2)."""
    ys, xs = np.nonzero(mask)
    cy, cx = (ys.min() + ys.max()) // 2, (xs.min() + xs.max()) // 2
    half = max(int(max(np.ptp(ys), np.ptp(xs)) * 0.8), 24)
    pixels = np.asarray(image, dtype=float)
    pixels = np.where(mask[..., None], pixels, pixels * 0.35)
    return Image.fromarray(pixels.astype(np.uint8)).crop(
        (cx - half, cy - half, cx + half, cy + half)
    )


def photo_objects(
    image: Image.Image, labels: np.ndarray, segments: Sequence[int] | None = None
) -> tuple[list[int], pd.DataFrame, list[Image.Image]]:
    """``(objects, features, crops)`` of a photo's objects (all big enough
    ones by default)."""
    if segments is None:
        ids, counts = np.unique(labels[labels >= 0], return_counts=True)
        segments = [int(i) for i, n in zip(ids, counts, strict=True) if n >= MIN_PIXELS]
    rgb = np.asarray(image, dtype=float) / 255
    hsv = np.asarray(image.convert("HSV"), dtype=float) / 255
    rows = [object_features(rgb, hsv, labels, s) for s in segments]
    crops = [object_crop(image, labels == s) for s in segments]
    return list(segments), pd.DataFrame(rows, columns=FEATURES).fillna(0), crops


@dataclass
class ObjectModels:
    """The two trained classifiers (see the module documentation)."""

    kind: Any
    colour: Any

    def predict(
        self, features: pd.DataFrame, vectors: np.ndarray
    ) -> list[tuple[str, str]]:
        """``(kind, colour)`` of each object; colour is ``""`` for non-holds."""
        if not len(features):
            return []
        kinds = self.kind.predict(np.hstack([features[FEATURES].to_numpy(), vectors]))
        colours = self.colour.predict(features[FEATURES].to_numpy())
        return [
            (k, c if k == "hold" else "") for k, c in zip(kinds, colours, strict=True)
        ]

    def save(self, path: Path = MODEL_FILE) -> None:
        """Save the two models (a plain dict, so it loads from anywhere)."""
        import joblib

        path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({"kind": self.kind, "colour": self.colour}, path)

    @staticmethod
    def load(path: Path = MODEL_FILE) -> ObjectModels:
        import joblib

        saved = joblib.load(path)
        return ObjectModels(saved["kind"], saved["colour"])


def kind_model():
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    return make_pipeline(
        StandardScaler(),
        LogisticRegression(C=0.05, max_iter=5000, class_weight="balanced"),
    )


def colour_model():
    from sklearn.ensemble import HistGradientBoostingClassifier

    return HistGradientBoostingClassifier(
        max_iter=300, learning_rate=0.05, class_weight="balanced"
    )


def training_table(
    photo_dir: Path = PHOTO_DIR,
    segment_dir: Path = SEGMENT_DIR,
    label_file: Path = LABEL_FILE,
) -> tuple[pd.DataFrame, np.ndarray]:
    """Features (with ``photo``, ``label``, ``kind``) and DINOv2 vectors of
    every labelled object (``skip`` and ``mixed`` left out)."""
    by_photo: dict[str, list[tuple[int, str]]] = {}
    for (photo, segment), label in load_labels(label_file).items():
        if label not in ("skip", "mixed"):
            by_photo.setdefault(photo, []).append((segment, label))
    tables, crops = [], []
    for photo, items in tqdm(sorted(by_photo.items()), desc="labelled photos"):
        if not (segment_dir / f"{Path(photo).stem}.npz").exists():
            continue
        image = shrunk(vision.load_photo(photo_dir / photo))
        labels = load_label_map(photo, segment_dir)
        present = [(s, lab) for s, lab in items if (labels == s).any()]
        _, table, photo_crops = photo_objects(image, labels, [s for s, _ in present])
        table["photo"] = photo
        table["label"] = [lab for _, lab in present]
        tables.append(table)
        crops += photo_crops
    table = pd.concat(tables, ignore_index=True)
    table["kind"] = table["label"].str.split(":").str[0]
    return table, vision.embed(crops)


def train(table: pd.DataFrame, vectors: np.ndarray) -> ObjectModels:
    """Fit both classifiers on a :func:`training_table`."""
    holds = (table["kind"] == "hold").to_numpy()
    kind = kind_model().fit(
        np.hstack([table[FEATURES].to_numpy(), vectors]), table["kind"]
    )
    colour = colour_model().fit(
        table.loc[holds, FEATURES].to_numpy(), table.loc[holds, "label"].str[5:]
    )
    return ObjectModels(kind, colour)


def scores(
    table: pd.DataFrame, vectors: np.ndarray, folds: int = 5
) -> dict[str, float]:
    """Cross-validated accuracies, grouped by photo, and chance levels."""
    from sklearn.model_selection import GroupKFold, cross_val_predict

    cv = GroupKFold(folds)
    X = np.hstack([table[FEATURES].to_numpy(), vectors])
    kinds = cross_val_predict(
        kind_model(), X, table["kind"], cv=cv, groups=table["photo"]
    )
    holds = table[table["kind"] == "hold"]
    colours = cross_val_predict(
        colour_model(),
        holds[FEATURES].to_numpy(),
        holds["label"].str[5:],
        cv=cv,
        groups=holds["photo"],
    )
    volumes = (table["kind"] == "volume").to_numpy()
    arrows = (table["kind"] == "marker").to_numpy()
    return {
        "objects": len(table),
        "kind": float(np.mean(kinds == table["kind"])),
        "kind (chance)": float(table["kind"].value_counts(normalize=True).max()),
        "volumes found": float(np.mean(kinds[volumes] == "volume")),
        "arrows found": float(np.mean(kinds[arrows] == "marker"))
        if arrows.any()
        else 0.0,
        "hold colour": float(np.mean(colours == holds["label"].str[5:])),
        "hold colour (chance)": float(
            holds["label"].value_counts(normalize=True).max()
        ),
    }


def object_path(photo: str, object_dir: Path = OBJECT_DIR) -> Path:
    return object_dir / f"{Path(photo).stem}.json"


def load_objects(
    photo: str, object_dir: Path = OBJECT_DIR
) -> dict[int, tuple[str, str]]:
    """``{object: (kind, colour)}`` of a classified photo."""
    saved = json.loads(object_path(photo, object_dir).read_text(encoding="utf-8"))
    return {int(k): (v[0], v[1]) for k, v in saved.items()}


def classify_photos(
    models: ObjectModels,
    photo_dir: Path = PHOTO_DIR,
    segment_dir: Path = SEGMENT_DIR,
    object_dir: Path = OBJECT_DIR,
    redo: bool = False,
) -> int:
    """Classify the objects of every segmented photo; return how many photos."""
    object_dir.mkdir(parents=True, exist_ok=True)
    todo = [
        p.name
        for p in sorted(photo_dir.iterdir())
        if (segment_dir / f"{p.stem}.npz").exists()
        and (redo or not object_path(p.name, object_dir).exists())
    ]
    for photo in tqdm(todo, desc="photos"):
        image = shrunk(vision.load_photo(photo_dir / photo))
        labels = load_label_map(photo, segment_dir)
        ids, table, crops = photo_objects(image, labels)
        vectors = vision.embed(crops) if crops else np.zeros((0, 0))
        found = dict(zip(ids, models.predict(table, vectors), strict=True))
        object_path(photo, object_dir).write_text(json.dumps(found), encoding="utf-8")
    return len(todo)


def _shares(
    mask: np.ndarray, labels: np.ndarray, ids: Sequence[int]
) -> dict[int, float]:
    """``{object: share of its pixels in mask}``."""
    if not ids:
        return {}
    means = ndimage.mean(mask, labels, ids)
    return {int(i): float(m) for i, m in zip(ids, np.atleast_1d(means), strict=True)}


def boulder_masks(
    image: Image.Image,
    labels: np.ndarray,
    objects: dict[int, tuple[str, str]],
    hold_color: str,
) -> tuple[np.ndarray, np.ndarray]:
    """Boolean ``(holds, volumes)`` masks of one boulder on its photo.

    Holds are, in order:

    1. the objects classified as holds of ``hold_color``;
    2. objects classified as holds of another colour, or cut by SAM next to a
       hold of step 1 (a hold with two textures or two tones is often cut in
       two), when most of their pixels (:data:`COLOUR_VOTE`, or
       :data:`SPLIT_SHARE` next to a hold) are of ``hold_color`` in the
       colour mask (:func:`climbing.analysis.vision.colour_mask`);
    3. pieces of the colour mask too small for SAM: between
       :data:`SMALL_HOLD_MIN` and :data:`SMALL_HOLD_MAX` of the photo,
       wherever they lie (on the wall, a volume or a hold of another colour:
       holds are often screwed onto others), except on big objects painted
       in that colour (:data:`PAINTED_SHARE`: wall panels, ceiling) and
       except arrow-sized pieces (:data:`ARROW_MAX`) right next to a hold
       (:data:`ARROW_GAP`), which are start or finish arrows; and except
       pieces that are mostly on ``other`` objects (ceiling, floor, people),
       touch the photo's border, are long and thin (:data:`PIECE_ELONGATION`:
       seams, panel edges) or, for black, are not clearly darker than their
       surroundings (:data:`BLACK_CONTRAST`: shadows).

    Crumbs of holds smaller than :data:`SMALL_HOLD_MIN` are dropped at the end.

    Objects classified as arrows (``marker``) are never holds, nor are
    arrow-sized objects of steps 1-2 right next to a bigger hold. Volumes are
    every object classified as a volume.
    """
    by_kind: dict[str, list[int]] = {}
    for i, (kind, hold) in objects.items():
        by_kind.setdefault(f"hold:{hold}" if kind == "hold" else kind, []).append(i)
    markers = np.isin(labels, by_kind.get("marker", []))
    volumes = np.isin(labels, by_kind.get("volume", []))
    colour = vision.colour_mask(image, hold_color) & ~markers
    ids = [i for i in objects if objects[i][0] != "marker"]
    share = _shares(colour, labels, ids)
    counts = np.bincount(labels.ravel() + 1, minlength=max(objects, default=0) + 2)
    area = {i: counts[i + 1] / colour.size for i in ids}

    chosen = set(by_kind.get(f"hold:{hold_color}", []))
    chosen |= {
        i
        for i in ids
        if objects[i][0] == "hold"
        and share[i] > COLOUR_VOTE
        and area[i] <= SMALL_HOLD_MAX * 5
    }
    holds = np.isin(labels, list(chosen))
    near = ndimage.binary_dilation(holds, iterations=2)
    touching = set(np.unique(labels[near & ~holds]).tolist()) - {-1}
    chosen |= {
        i
        for i in touching & set(ids)
        if share[i] > SPLIT_SHARE and area[i] <= SMALL_HOLD_MAX * 5
    }
    # Arrow-sized objects right next to a bigger hold are arrows, not holds.
    big = np.isin(labels, [i for i in chosen if area[i] > ARROW_MAX])
    if big.any():
        gap = ndimage.distance_transform_edt(~big) / max(colour.shape)
        small = [i for i in chosen if area[i] <= ARROW_MAX]
        if small:
            closest = np.atleast_1d(ndimage.minimum(gap, labels, small))
            chosen -= {i for i, d in zip(small, closest, strict=True) if d <= ARROW_GAP}
    holds = np.isin(labels, list(chosen))

    painted = np.isin(
        labels,
        [i for i in ids if share[i] > PAINTED_SHARE and area[i] > SMALL_HOLD_MAX],
    )
    pieces, n = ndimage.label(colour & ~holds & ~painted)
    if n:
        index = range(1, n + 1)
        size = ndimage.sum_labels(np.ones_like(colour), pieces, index) / colour.size
        keep = (size >= SMALL_HOLD_MIN) & (size <= SMALL_HOLD_MAX)
        keep &= _piece_shapes_ok(pieces, n)
        elsewhere = np.isin(labels, by_kind.get("other", []))
        keep &= ndimage.mean(elsewhere, pieces, index) <= 0.5
        if hold_color == "noires":
            keep &= _contrast(image, pieces, n, holds) > BLACK_CONTRAST
        if holds.any():
            gap = ndimage.distance_transform_edt(~holds) / max(colour.shape)
            closest = ndimage.minimum(gap, pieces, index)
            keep &= ~((size <= ARROW_MAX) & (np.asarray(closest) <= ARROW_GAP))
        holds |= np.concatenate([[False], keep])[pieces]
    # crumbs: bits of a SAM object scattered away from the rest of it
    parts, n = ndimage.label(holds)
    if n:
        size = ndimage.sum_labels(holds, parts, range(1, n + 1)) / holds.size
        holds &= np.concatenate([[False], size >= SMALL_HOLD_MIN])[parts]
    return holds, volumes & ~holds


def _piece_shapes_ok(pieces: np.ndarray, n: int) -> np.ndarray:
    """For each piece ``1..n`` of a label map: neither touching the photo's
    border nor longer than :data:`PIECE_ELONGATION` times its width.

    >>> pieces = np.zeros((8, 12), dtype=int)
    >>> pieces[2:4, 2:4] = 1   # blob
    >>> pieces[6, 1:11] = 2    # line
    >>> pieces[0:2, 8:10] = 3  # on the border
    >>> _piece_shapes_ok(pieces, 3).tolist()
    [True, False, False]
    """
    index = np.arange(1, n + 1)
    ys, xs = np.indices(pieces.shape, dtype=float)
    ones = np.ones_like(ys)
    count = ndimage.sum_labels(ones, pieces, index)
    my = ndimage.sum_labels(ys, pieces, index) / count
    mx = ndimage.sum_labels(xs, pieces, index) / count
    # pixel extent (1/12) keeps one-pixel-wide pieces from dividing by zero
    vy = ndimage.sum_labels(ys**2, pieces, index) / count - my**2 + 1 / 12
    vx = ndimage.sum_labels(xs**2, pieces, index) / count - mx**2 + 1 / 12
    cxy = ndimage.sum_labels(ys * xs, pieces, index) / count - my * mx
    half_gap = np.sqrt(((vy - vx) / 2) ** 2 + cxy**2)
    long, short = (vy + vx) / 2 + half_gap, (vy + vx) / 2 - half_gap
    elongated = np.sqrt(long / np.maximum(short, 1e-6)) > PIECE_ELONGATION
    border = np.zeros_like(pieces, dtype=bool)
    border[[0, -1], :] = border[:, [0, -1]] = True
    on_border = np.zeros(n + 1, dtype=bool)
    on_border[np.unique(pieces[border])] = True
    return ~elongated & ~on_border[1:]


def _contrast(
    image: Image.Image, pieces: np.ndarray, n: int, holds: np.ndarray
) -> np.ndarray:
    """For each piece ``1..n``: mean grey of the ring around it (one pixel
    away, :data:`RING_WIDTH` wide, holds left out) minus its own mean grey.
    """
    grey = np.asarray(image.convert("L"), dtype=float) / 255
    index = np.arange(1, n + 1)
    size = 2 * RING_WIDTH + 1
    around = ndimage.grey_dilation(pieces, size=(size, size))
    ring = ~ndimage.binary_dilation(pieces > 0) & ~holds
    outside = np.atleast_1d(ndimage.mean(grey, np.where(ring, around, 0), index))
    inside = np.atleast_1d(ndimage.mean(grey, pieces, index))
    return np.nan_to_num(outside - inside, nan=0.0)


def boulder_view(
    image: Image.Image,
    labels: np.ndarray,
    objects: dict[int, tuple[str, str]],
    hold_color: str,
    dim: float = 0.3,
) -> Image.Image:
    """Grey image of one boulder: holds light, volumes mid grey, rest dark.

    Each part keeps its shading, rescaled to a fixed mean and spread, so the
    hold colour cannot be read from the brightness (as in
    :func:`climbing.analysis.vision.mono_view`).

    >>> img = Image.new("RGB", (4, 1), (190, 150, 110))
    >>> labels = np.array([[0, 1, -1, -1]])
    >>> view = boulder_view(img, labels, {0: ("hold", "rouges"), 1: ("volume", "")}, "rouges")
    >>> [view.getpixel((x, 0))[0] for x in range(3)]
    [166, 107, 47]
    """
    holds, volumes = boulder_masks(image, labels, objects, hold_color)
    grey = np.asarray(image.convert("L"), dtype=float) / 255
    out = grey * dim
    for mask, mean, spread in (
        (volumes, 0.42, 0.08),
        (holds, vision.MONO_MEAN, vision.MONO_SPREAD),
    ):
        if mask.any():
            values = grey[mask]
            std = values.std()
            z = (values - values.mean()) / std if std > 1e-6 else 0 * values
            out[mask] = np.clip(mean + spread * z, 0, 1)
    return Image.fromarray(np.round(out * 255).astype(np.uint8)).convert("RGB")


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--train", action="store_true", help="train on the hand labels")
    parser.add_argument(
        "--redo", action="store_true", help="classify every photo again"
    )
    args = parser.parse_args(argv)
    if args.train:
        table, vectors = training_table()
        for name, value in scores(table, vectors).items():
            print(
                f"{name:22s} {value:.3f}"
                if isinstance(value, float)
                else f"{name:22s} {value}"
            )
        train(table, vectors).save()
        print(f"saved to {MODEL_FILE}")
        return
    done = classify_photos(ObjectModels.load(), redo=args.redo)
    print(f"{done} photos classified")


if __name__ == "__main__":
    main()
