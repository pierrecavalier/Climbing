"""Cut the photos into objects (holds, volumes, wall panels) with SAM.

Usage::

    uv run climbing-segments              # every photo not segmented yet
    uv run climbing-segments --limit 20   # just a few

The colour masks of :mod:`climbing.analysis.vision` keep every pixel of a
hue, so they also catch painted wall panels, the ceiling or bolt holes, and
never see the volumes. **SAM 2.1** (Segment Anything, Meta, through Hugging
Face ``transformers``) instead cuts each photo into objects without knowing
what they are: each hold, volume, wall panel, the ceiling... Telling these
objects apart is left to a small classifier trained on objects labelled by
hand (:mod:`climbing.analysis.labelling`).

Each photo of ``data/photos/`` is shrunk to :data:`SEGMENT_SIZE` pixels on its
long side and segmented once; the result is saved to
``data/segments/<photo name>.npz`` as a **label map**: an ``int16`` array the
size of the shrunk photo giving, for each pixel, the index of the smallest
object covering it (``-1``: none). Objects are numbered from 0, so object
``i`` is ``labels == i`` (minus the smaller objects lying on it, such as the
holds of a volume).

About 9 s per photo on a GPU: the 1707 photos take about 4 hours. The model's
weights (about 180 MB) are downloaded once to the Hugging Face cache.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

import numpy as np
from PIL import Image
from tqdm.auto import tqdm

from climbing.analysis import vision
from climbing.database.photos import PHOTO_DIR

#: Folder of the label maps (git-ignored, like all of ``data/``).
SEGMENT_DIR = Path("data/segments")

#: Hugging Face name of the SAM model.
SAM_MODEL = "facebook/sam2.1-hiera-small"

#: Long side, in pixels, of the photos given to SAM (and of the label maps).
SEGMENT_SIZE = 1024

#: Settings of the automatic mask generation (``transformers`` pipeline).
SAM_SETTINGS = {
    "points_per_batch": 256,
    "pred_iou_thresh": 0.7,
    "stability_score_thresh": 0.85,
}


def shrunk(image: Image.Image, size: int = SEGMENT_SIZE) -> Image.Image:
    """The photo at most ``size`` pixels on its long side.

    >>> shrunk(Image.new("RGB", (3000, 4000))).size
    (768, 1024)
    """
    small = image.copy()
    small.thumbnail((size, size))
    return small


def label_map(masks: Sequence[np.ndarray]) -> np.ndarray:
    """``int16`` map: index of the smallest mask covering each pixel, or -1.

    >>> big = np.array([[1, 1, 1]], dtype=bool)
    >>> small = np.array([[0, 1, 0]], dtype=bool)
    >>> label_map([big, small]).tolist()
    [[0, 1, 0]]
    >>> label_map([small]).tolist()
    [[-1, 0, -1]]
    """
    labels = np.full(masks[0].shape, -1, dtype=np.int16)
    for i in np.argsort([-int(m.sum()) for m in masks], kind="stable"):
        labels[masks[i]] = i
    return labels


def segment_path(photo_path: str, segment_dir: Path = SEGMENT_DIR) -> Path:
    """Where the label map of a photo file is saved."""
    return segment_dir / f"{Path(photo_path).stem}.npz"


def load_labels(photo_path: str, segment_dir: Path = SEGMENT_DIR) -> np.ndarray:
    """The saved label map of a photo file (see the module documentation)."""
    with np.load(segment_path(photo_path, segment_dir)) as saved:
        return saved["labels"]


def todo(photo_dir: Path = PHOTO_DIR, segment_dir: Path = SEGMENT_DIR) -> list[str]:
    """Photo files without a label map, in name order (a random order, since
    names are checksums)."""
    return sorted(
        p.name
        for p in photo_dir.iterdir()
        if p.suffix in {".jpg", ".jpeg", ".png", ".webp"}
        and not segment_path(p.name, segment_dir).exists()
    )


def segment_photos(
    names: Sequence[str],
    photo_dir: Path = PHOTO_DIR,
    segment_dir: Path = SEGMENT_DIR,
    model: str = SAM_MODEL,
) -> None:
    """Segment each photo file and save its label map, one at a time."""
    from transformers import pipeline

    segment_dir.mkdir(parents=True, exist_ok=True)
    import torch

    device = 0 if torch.cuda.is_available() else -1
    generator = pipeline("mask-generation", model=model, device=device)
    for name in tqdm(names, desc="segments"):
        image = shrunk(vision.load_photo(photo_dir / name))
        result = generator(image, **SAM_SETTINGS)
        masks = [np.asarray(m, dtype=bool) for m in result["masks"]]
        if masks:
            labels = label_map(masks)
        else:
            labels = np.full((image.height, image.width), -1, dtype=np.int16)
        part = segment_path(name, segment_dir).with_suffix(".part.npz")
        np.savez_compressed(part, labels=labels)
        part.replace(segment_path(name, segment_dir))


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--photos", type=Path, default=PHOTO_DIR)
    parser.add_argument("--out", type=Path, default=SEGMENT_DIR)
    parser.add_argument("--limit", type=int, help="segment at most this many photos")
    args = parser.parse_args(argv)
    names = todo(args.photos, args.out)[: args.limit]
    print(f"{len(names)} photos to segment")
    if names:
        segment_photos(names, args.photos, args.out)


if __name__ == "__main__":
    main()
