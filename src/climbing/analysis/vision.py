"""Photo inputs for vision models: show the model *one* boulder.

Arkose often uses one photo of a wall for all the boulders set on it (see
:mod:`climbing.database.photos`). A boulder is then told apart only by:

- its **hold colour** (``hold_color``): every level has its own colour;
- its **hold frame** (``crop_*``): a frame, in % of the photo, around one of
  its holds, chosen by the setter.

So the photo alone is not an input: the same image would get every grade of
the wall. This module builds **views** of a boulder:

- :func:`colour_view`: the whole photo, with every pixel that is not of the
  boulder's hold colour turned grey and dimmed (:func:`colour_mask`);
- :func:`mono_view`: the same, but the boulder's holds are also painted in
  one fixed colour. The hold colour gives away the level, so this is the view
  to use when the level must be predicted too (grade 1 to 30);
- :func:`frame_view`: a square crop centred on the hold frame
  (:func:`frame_box`), a few times larger than the frame.

:func:`embed` turns images into vectors with a pretrained model (DINOv2 by
default), to be used as inputs of a simple model, like in the notebooks
``examples/grade_model_photos*.ipynb``; :func:`cached_embeddings` keeps them
on disk.

The colour mask is a hand-tuned threshold in HSV space: it misses holds in
shadow and keeps some wall or volume pixels of a similar colour. It is a
first, rough way to point the model at the boulder.

PyTorch and timm are only imported by :func:`embed` (``vision`` dependency
group), so the rest works without them.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from PIL import Image, ImageFilter, ImageOps
from tqdm.auto import tqdm

#: Each hold colour (as named in ``boulders.hold_color``): ``(hue in degrees,
#: hue tolerance, minimum saturation)``. Measured on Arkose photos: the
#: plywood walls have an orange hue (about 20 degrees) with a saturation
#: mostly below 0.4, hence the stricter settings near orange; holds in
#: camera light look bluer than their name (violet about 255, green 155).
#: ``noires`` and ``blanches`` have no hue: they are found by brightness.
HOLD_HUES = {
    "rouges": (350, 15, 0.45),
    "oranges": (30, 10, 0.65),
    "jaunes": (50, 12, 0.5),
    "vertes": (155, 25, 0.35),
    "bleues": (208, 18, 0.4),
    "violettes": (255, 22, 0.3),
}

#: Other thresholds of :func:`colour_mask` (0-1).
MIN_VALUE = 0.2
BLACK_MAX_VALUE = 0.16
WHITE_MAX_SATURATION = 0.12
WHITE_MIN_VALUE = 0.8

#: Brightness (0-1) of the holds in :func:`mono_view`: mean and spread.
MONO_MEAN = 0.65
MONO_SPREAD = 0.12

#: Default pretrained model of :func:`embed` (timm name, DINOv2 ViT-B/14).
EMBED_MODEL = "vit_base_patch14_dinov2.lvd142m"
#: Image side, in pixels, given to the model.
EMBED_SIZE = 224


def load_photo(path: Path | str) -> Image.Image:
    """Open a photo as RGB, upright (EXIF orientation applied)."""
    with Image.open(path) as image:
        return ImageOps.exif_transpose(image).convert("RGB")


def colour_mask(image: Image.Image, hold_color: str) -> np.ndarray:
    """Boolean ``(height, width)`` array: pixels of the given hold colour.

    An unknown colour name gives an empty mask.

    >>> img = Image.new("RGB", (2, 1), (200, 30, 30))   # red
    >>> img.putpixel((1, 0), (30, 110, 200))            # blue
    >>> colour_mask(img, "rouges").tolist(), colour_mask(img, "bleues").tolist()
    ([[True, False]], [[False, True]])
    """
    hsv = np.asarray(image.convert("HSV"), dtype=float) / 255
    hue, sat, val = hsv[..., 0] * 360, hsv[..., 1], hsv[..., 2]
    if hold_color == "noires":
        return val < BLACK_MAX_VALUE
    if hold_color == "blanches":
        return (sat < WHITE_MAX_SATURATION) & (val > WHITE_MIN_VALUE)
    if hold_color not in HOLD_HUES:
        return np.zeros(hue.shape, dtype=bool)
    centre, tolerance, min_sat = HOLD_HUES[hold_color]
    distance = np.abs((hue - centre + 180) % 360 - 180)
    return (distance < tolerance) & (sat > min_sat) & (val > MIN_VALUE)


def colour_view(
    image: Image.Image, hold_color: str, dim: float = 0.3, grow: int = 5
) -> Image.Image:
    """The photo with only the boulder's hold colour kept.

    Other pixels become grey, at ``dim`` times their brightness, so the
    wall's shape stays visible. For black holds the grey is faded towards
    white instead, so they stand out. The mask is first grown by ``grow``
    pixels (odd number) to keep hold edges.
    """
    mask = _grown_mask(image, hold_color, grow)
    if hold_color == "noires":
        fade = lambda v: int(255 - (255 - v) * dim)
    else:
        fade = lambda v: int(v * dim)
    grey = ImageOps.grayscale(image).point(fade).convert("RGB")
    return Image.composite(image, grey, mask)


def _grown_mask(image: Image.Image, hold_color: str, grow: int) -> Image.Image:
    mask = Image.fromarray(colour_mask(image, hold_color).astype(np.uint8) * 255)
    return mask.filter(ImageFilter.MaxFilter(grow)) if grow > 1 else mask


def mono_view(
    image: Image.Image, hold_color: str, dim: float = 0.3, grow: int = 5
) -> Image.Image:
    """Grey image: the boulder's holds light, all the rest dark.

    Like :func:`colour_view`, but without the hold colour, which gives away
    the level. The rest of the photo is grey at ``dim`` times its
    brightness. The holds keep their shading, rescaled to the same mean and
    spread (:data:`MONO_MEAN`, :data:`MONO_SPREAD`) whatever their colour, so
    yellow holds do not look lighter than violet ones.

    >>> img = Image.new("RGB", (2, 1), (190, 150, 110))   # wall
    >>> img.putpixel((0, 0), (200, 30, 30))               # red hold
    >>> mono_view(img, "rouges", grow=1).getpixel((0, 0))
    (166, 166, 166)
    """
    mask = np.asarray(_grown_mask(image, hold_color, grow)) > 0
    grey = np.asarray(ImageOps.grayscale(image), dtype=float) / 255
    out = grey * dim
    if mask.any():
        holds = grey[mask]
        spread = holds.std()
        scaled = (holds - holds.mean()) / spread if spread > 1e-6 else 0 * holds
        out[mask] = np.clip(MONO_MEAN + MONO_SPREAD * scaled, 0, 1)
    return Image.fromarray(np.round(out * 255).astype(np.uint8)).convert("RGB")


def frame_box(
    width: int,
    height: int,
    crop_x: float,
    crop_y: float,
    crop_width: float,
    crop_height: float,
    scale: float = 3.0,
) -> tuple[int, int, int, int]:
    """``(left, top, right, bottom)`` in pixels of a square around the frame.

    The square is centred on the hold frame (given in % of the photo) and its
    side is ``scale`` times the frame's width, moved inside the photo if
    needed (and cut to the photo's smaller side).

    >>> frame_box(1000, 1200, crop_x=40, crop_y=50, crop_width=20, crop_height=15)
    (200, 390, 800, 990)
    >>> frame_box(1000, 1200, crop_x=0, crop_y=0, crop_width=20, crop_height=15)
    (0, 0, 600, 600)
    """
    side = min(round(scale * crop_width / 100 * width), width, height)
    cx = (crop_x + crop_width / 2) / 100 * width
    cy = (crop_y + crop_height / 2) / 100 * height
    left = min(max(round(cx - side / 2), 0), width - side)
    top = min(max(round(cy - side / 2), 0), height - side)
    return left, top, left + side, top + side


def frame_view(image: Image.Image, row, scale: float = 3.0) -> Image.Image:
    """Square crop around the boulder's hold frame (see :func:`frame_box`).

    ``row`` is anything with ``crop_x``, ``crop_y``, ``crop_width`` and
    ``crop_height`` attributes, e.g. a row of ``training_set``.
    """
    box = frame_box(
        image.width,
        image.height,
        row.crop_x,
        row.crop_y,
        row.crop_width,
        row.crop_height,
        scale,
    )
    return image.crop(box)


def square(image: Image.Image, size: int = EMBED_SIZE) -> Image.Image:
    """Resize to ``size`` x ``size``, padding with black instead of cutting.

    >>> square(Image.new("RGB", (300, 400)), 100).size
    (100, 100)
    """
    return ImageOps.pad(image, (size, size), color=(0, 0, 0))


def embed(
    images: Iterable[Image.Image],
    model_name: str = EMBED_MODEL,
    size: int = EMBED_SIZE,
    batch_size: int = 32,
    on_batch: Callable[[int], object] | None = None,
) -> np.ndarray:
    """One vector per image, from a pretrained model (on the GPU if any).

    Images are padded to a square (:func:`square`) and normalised like
    ImageNet. The model's weights are downloaded once by timm (Hugging Face
    cache). ``on_batch(n)`` is called after each batch of ``n`` images.
    """
    import timm
    import torch

    device = "cuda" if torch.cuda.is_available() else "cpu"
    model = timm.create_model(model_name, pretrained=True, num_classes=0, img_size=size)
    model = model.eval().to(device)
    mean = torch.tensor([0.485, 0.456, 0.406], device=device).view(1, 3, 1, 1)
    std = torch.tensor([0.229, 0.224, 0.225], device=device).view(1, 3, 1, 1)

    def run(batch: Sequence[Image.Image]) -> np.ndarray:
        x = torch.from_numpy(np.stack([np.asarray(square(i, size)) for i in batch]))
        x = x.to(device).permute(0, 3, 1, 2).float().div(255).sub(mean).div(std)
        with torch.inference_mode(), torch.autocast(device, enabled=device == "cuda"):
            out = model(x)
        if on_batch is not None:
            on_batch(len(batch))
        return out.float().cpu().numpy()

    vectors, batch = [], []
    for image in images:
        batch.append(image)
        if len(batch) == batch_size:
            vectors.append(run(batch))
            batch = []
    if batch:
        vectors.append(run(batch))
    return np.concatenate(vectors)


#: A view: ``(photo, small, row) -> image``, where ``photo`` is the full
#: photo, ``small`` the same at most ``2 * EMBED_SIZE`` pixels wide, and
#: ``row`` the boulder (a row of ``training_set``).
View = Callable[[Image.Image, Image.Image, Any], Image.Image]


def cached_embeddings(
    df: pd.DataFrame,
    views: Mapping[str, View],
    photo_dir: Path,
    cache_dir: Path,
    model_name: str = EMBED_MODEL,
) -> dict[str, np.ndarray]:
    """``{view: array (len(df), dim)}``: :func:`embed` of each view.

    ``df`` needs ``id``, ``photo_path`` and what the views use. Vectors are
    saved to ``cache_dir/<view>_<model>.npz``, keyed by ``id:photo_path``,
    and only boulders missing from the cache are computed.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    keys = (df["id"] + ":" + df["photo_path"]).to_numpy()
    cache: dict[str, dict[str, np.ndarray]] = {}
    for view in views:
        path = cache_dir / f"{view}_{model_name}.npz"
        if path.exists():
            saved = np.load(path)
            cache[view] = dict(zip(saved["keys"], saved["vectors"], strict=True))
        else:
            cache[view] = {}
    missing = {
        view: [i for i, k in enumerate(keys) if k not in cache[view]] for view in views
    }
    todo = sorted(set().union(*missing.values()))
    if todo:
        images: dict[str, list[Image.Image]] = {view: [] for view in views}
        rows = df.iloc[todo]
        for i, row in zip(
            todo, tqdm(rows.itertuples(), total=len(rows), desc="views"), strict=True
        ):
            photo = load_photo(photo_dir / str(row.photo_path))
            small = photo.copy()
            small.thumbnail((2 * EMBED_SIZE, 2 * EMBED_SIZE))
            for view, make in views.items():
                if keys[i] not in cache[view]:
                    images[view].append(square(make(photo, small, row)))
        for view in views:
            if not missing[view]:
                continue
            with tqdm(total=len(missing[view]), desc=f"embed {view}") as bar:
                vectors = embed(images[view], model_name, on_batch=bar.update)
            cache[view].update(zip(keys[missing[view]], vectors, strict=True))
            np.savez(
                cache_dir / f"{view}_{model_name}.npz",
                keys=np.array(list(cache[view])),
                vectors=np.stack(list(cache[view].values())),
            )
    return {view: np.stack([cache[view][k] for k in keys]) for view in views}
