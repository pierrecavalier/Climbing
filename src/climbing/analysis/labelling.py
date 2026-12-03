"""Label SAM objects by hand, in a small local web page.

Usage::

    uv run climbing-label            # then open http://127.0.0.1:8770

The page shows one object cut by SAM (:mod:`climbing.analysis.segments`),
outlined on a zoom of its photo, next to the whole photo. Press a key (or
click) to say what it is (:data:`LABELS`): a hold of a given colour, a
volume, the wall, something else, or skip it. ``Backspace`` goes back to the
previous object to correct it.

Objects are drawn at random from the photos already segmented, mostly among
the hold- and volume-sized ones (:func:`pick`). Labels are appended to
``data/labels/segments.jsonl``, one JSON object per line; when an object is
labelled twice, the last label counts (:func:`load_labels`). They will train
a classifier telling holds, volumes and wall apart.

Photos whose boulders are all excluded (:mod:`climbing.database.exclude`)
are not shown. The server only listens on this computer (``127.0.0.1``).
"""

from __future__ import annotations

import argparse
import io
import json
import random
import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

from climbing.analysis import vision
from climbing.analysis.segments import SEGMENT_DIR, shrunk
from climbing.analysis.segments import load_labels as load_label_map
from climbing.database import db
from climbing.database.photos import PHOTO_DIR

#: File of the labels (git-ignored, like all of ``data/``).
LABEL_FILE = Path("data/labels/segments.jsonl")

#: ``(key, label, text shown)``. Hold labels use the colour names of
#: ``boulders.hold_color``.
LABELS = [
    ("1", "hold:jaunes", "prise jaune"),
    ("2", "hold:oranges", "prise orange"),
    ("3", "hold:vertes", "prise verte"),
    ("4", "hold:bleues", "prise bleue"),
    ("5", "hold:rouges", "prise rouge"),
    ("6", "hold:noires", "prise noire"),
    ("7", "hold:violettes", "prise violette"),
    ("8", "hold:blanches", "prise blanche"),
    ("9", "hold:other", "prise autre couleur"),
    ("v", "volume", "volume"),
    ("m", "wall", "mur / pan"),
    ("a", "other", "autre (plafond, sol, tapis, bruit...)"),
    ("f", "marker", "flèche de départ / d'arrivée"),
    ("x", "mixed", "mélange (plusieurs objets)"),
    (" ", "skip", "passer"),
]

#: Objects smaller than this share of the photo are never shown (specks).
MIN_AREA = 30e-6
#: Objects up to this share of the photo are hold- or volume-sized.
SMALL_AREA = 0.03
#: Share of the drawn objects taken among the hold- and volume-sized ones.
SMALL_SHARE = 0.85


def objects(labels: np.ndarray) -> dict[int, float]:
    """``{object index: share of the photo}`` of a label map.

    >>> objects(np.array([[0, 0, 1, -1]]))
    {0: 0.5, 1: 0.25}
    """
    ids, counts = np.unique(labels[labels >= 0], return_counts=True)
    return {int(i): float(c) / labels.size for i, c in zip(ids, counts, strict=True)}


def load_labels(path: Path = LABEL_FILE) -> dict[tuple[str, int], str]:
    """``{(photo, object): label}``, the last label of each object."""
    labels: dict[tuple[str, int], str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                labels[(row["photo"], row["segment"])] = row["label"]
    return labels


def save_label(
    photo: str, segment: int, label: str, path: Path = LABEL_FILE, by: str = "user"
) -> None:
    """Append one label to the label file; ``by`` says who gave it ("user",
    or "claude" for labels given by Claude from contact sheets)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "photo": photo,
        "segment": segment,
        "label": label,
        "by": by,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def pick(
    photos: Sequence[str],
    areas: Callable[[str], dict[int, float]],
    done: set[tuple[str, int]],
    rng: random.Random,
    tries: int = 50,
) -> tuple[str, int] | None:
    """A random ``(photo, object)`` not labelled yet.

    ``areas(photo)`` gives :func:`objects` of the photo. Most draws
    (:data:`SMALL_SHARE`) are among objects between :data:`MIN_AREA` and
    :data:`SMALL_AREA`, the rest among the bigger ones.
    """
    for _ in range(tries):
        photo = rng.choice(photos)
        sizes = {i: a for i, a in areas(photo).items() if a >= MIN_AREA}
        small = rng.random() < SMALL_SHARE
        pool = [i for i, a in sizes.items() if (a <= SMALL_AREA) == small]
        pool = [i for i in pool if (photo, i) not in done]
        if pool:
            return photo, rng.choice(pool)
    return None


def render(
    photo: Image.Image, labels: np.ndarray, segment: int, side: int = 480
) -> Image.Image:
    """Zoom on the object, outlined, next to the whole photo with a box."""
    mask = labels == segment
    ys, xs = np.nonzero(mask)
    top, bottom, left, right = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    size = max(bottom - top, right - left)
    half = max(int(size * 1.4), 60)
    cy, cx = (top + bottom) // 2, (left + right) // 2
    box = (cx - half, cy - half, cx + half, cy + half)

    rgb = np.asarray(photo, dtype=float)
    edge = mask & ~ndimage.binary_erosion(mask, iterations=2)
    shown = np.where(mask[..., None], rgb, rgb * 0.55)
    shown[edge] = (255, 0, 255)
    zoom = Image.fromarray(shown.astype(np.uint8)).crop(box).resize((side, side))

    whole = photo.copy()
    whole.thumbnail((side, side))
    scale = whole.width / photo.width
    draw = ImageDraw.Draw(whole)
    draw.rectangle([round(v * scale) for v in box], outline=(255, 0, 255), width=3)

    out = Image.new("RGB", (side + whole.width + 10, side), "white")
    out.paste(zoom, (0, 0))
    out.paste(whole, (side + 10, (side - whole.height) // 2))
    return out


PAGE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><title>Label SAM objects</title>
<style>
body { font-family: system-ui, sans-serif; margin: 16px; background: #f4f4f4; }
#img { max-width: 100%; border: 1px solid #ccc; background: white; }
.keys { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0; }
button { font-size: 15px; padding: 6px 10px; cursor: pointer; }
kbd { font-weight: bold; color: #a0a; }
#stats { color: #555; font-size: 14px; }
</style></head><body>
<div id="info">...</div>
<img id="img" alt="object">
<div class="keys" id="keys"></div>
<div><button id="back"><kbd>⌫</kbd> précédent</button></div>
<p id="stats"></p>
<script>
const LABELS = __LABELS__;
let current = null, history = [];
const keys = document.getElementById("keys");
for (const [key, label, text] of LABELS) {
  const b = document.createElement("button");
  b.innerHTML = `<kbd>${key === " " ? "espace" : key}</kbd> ${text}`;
  b.onclick = () => send(label);
  keys.appendChild(b);
}
function show(item) {
  current = item;
  if (!item) { document.getElementById("info").textContent = "Plus rien à étiqueter."; return; }
  document.getElementById("img").src =
    `/image?photo=${encodeURIComponent(item.photo)}&segment=${item.segment}`;
  document.getElementById("info").textContent =
    `Objet entouré en magenta (photo ${item.photo}, objet ${item.segment})` +
    (item.label ? ` – déjà : ${item.label}` : "");
}
async function next() {
  const r = await fetch("/next"); const data = await r.json();
  stats(data.stats); show(data.item);
}
function stats(s) {
  document.getElementById("stats").textContent = `${s.total} étiquetés : ` +
    Object.entries(s.labels).map(([k, v]) => `${k} ${v}`).join(", ");
}
async function send(label) {
  if (!current) return;
  const r = await fetch("/label", {method: "POST",
    body: JSON.stringify({photo: current.photo, segment: current.segment, label})});
  stats((await r.json()).stats);
  history.push(current); next();
}
document.getElementById("back").onclick = back;
function back() { if (history.length) show(history.pop()); }
document.addEventListener("keydown", e => {
  if (e.key === "Backspace") { e.preventDefault(); back(); return; }
  const hit = LABELS.find(([key]) => key === e.key.toLowerCase());
  if (hit) { e.preventDefault(); send(hit[1]); }
});
next();
</script></body></html>"""


class Labeller:
    """State of the labelling server: photos, labels, random draws."""

    def __init__(
        self,
        photo_dir: Path = PHOTO_DIR,
        segment_dir: Path = SEGMENT_DIR,
        label_file: Path = LABEL_FILE,
        seed: int | None = None,
        skip_photos: frozenset[str] = frozenset(),
    ) -> None:
        self.photo_dir, self.segment_dir, self.label_file = (
            photo_dir,
            segment_dir,
            label_file,
        )
        self.rng = random.Random(seed)
        self.labels = load_labels(label_file)
        self.skip_photos = skip_photos

    def photos(self) -> list[str]:
        """Photo files whose label map is ready."""
        stems = {
            p.stem
            for p in self.segment_dir.glob("*.npz")
            if not p.stem.endswith(".part")
        }
        return sorted(
            p.name
            for p in self.photo_dir.iterdir()
            if p.stem in stems and p.name not in self.skip_photos
        )

    @lru_cache(maxsize=32)  # noqa: B019 (one Labeller per server)
    def label_map(self, photo: str) -> np.ndarray:
        return load_label_map(photo, self.segment_dir)

    @lru_cache(maxsize=8)  # noqa: B019
    def photo(self, photo: str) -> Image.Image:
        return shrunk(vision.load_photo(self.photo_dir / photo))

    def areas(self, photo: str) -> dict[int, float]:
        return objects(self.label_map(photo))

    def next(self) -> tuple[str, int] | None:
        return pick(self.photos(), self.areas, set(self.labels), self.rng)

    def image(self, photo: str, segment: int) -> bytes:
        buffer = io.BytesIO()
        render(self.photo(photo), self.label_map(photo), segment).save(buffer, "PNG")
        return buffer.getvalue()

    def label(self, photo: str, segment: int, label: str) -> None:
        if label not in {name for _, name, _ in LABELS}:
            raise ValueError(f"unknown label {label!r}")
        save_label(photo, segment, label, self.label_file)
        self.labels[(photo, segment)] = label

    def stats(self) -> dict:
        counts = Counter(self.labels.values())
        return {"total": len(self.labels), "labels": dict(counts.most_common())}


def excluded_photos(conn: sqlite3.Connection) -> frozenset[str]:
    """Photo files whose boulders are all excluded (see
    :mod:`climbing.database.exclude`), e.g. walls marked with tape."""
    rows = conn.execute(
        """
        SELECT p.path FROM photos p
        LEFT JOIN excluded_boulders e ON e.boulder_id = p.boulder_id
        GROUP BY p.path
        HAVING COUNT(e.boulder_id) = COUNT(*)
        """
    )
    return frozenset(r[0] for r in rows)


def handler(labeller: Labeller) -> type[BaseHTTPRequestHandler]:
    """Request handler class serving the page of ``labeller``."""

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body: bytes, kind: str, status: int = HTTPStatus.OK) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def json(self, data: object) -> None:
            self.reply(json.dumps(data).encode(), "application/json")

        def do_GET(self) -> None:
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if url.path == "/":
                page = PAGE.replace("__LABELS__", json.dumps(LABELS))
                self.reply(page.encode(), "text/html; charset=utf-8")
            elif url.path == "/next":
                item = labeller.next()
                self.json(
                    {
                        "item": item and {"photo": item[0], "segment": item[1]},
                        "stats": labeller.stats(),
                    }
                )
            elif url.path == "/image":
                photo = Path(query["photo"][0]).name  # no path tricks
                self.reply(labeller.image(photo, int(query["segment"][0])), "image/png")
            else:
                self.reply(b"not found", "text/plain", HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            if urlparse(self.path).path != "/label":
                self.reply(b"not found", "text/plain", HTTPStatus.NOT_FOUND)
                return
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            try:
                labeller.label(
                    Path(data["photo"]).name, int(data["segment"]), data["label"]
                )
            except ValueError as error:
                self.reply(str(error).encode(), "text/plain", HTTPStatus.BAD_REQUEST)
                return
            self.json({"stats": labeller.stats()})

        def log_message(self, format: str, *args: object) -> None:
            pass  # quiet console

    return Handler


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--labels", type=Path, default=LABEL_FILE)
    parser.add_argument("--db", type=Path, default=db.DEFAULT_DB)
    args = parser.parse_args(argv)
    skip = excluded_photos(db.connect(args.db))
    labeller = Labeller(label_file=args.labels, skip_photos=skip)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler(labeller))
    print(
        f"{len(labeller.photos())} photos segmented, {len(labeller.labels)} objects labelled"
    )
    print(f"Open http://127.0.0.1:{args.port} (Ctrl+C to stop)")
    server.serve_forever()


if __name__ == "__main__":
    main()
