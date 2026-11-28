"""Tests of the SAM label map and of the labelling tool (no model, no GPU)."""

import json
import random
import threading
import urllib.request
from http.server import ThreadingHTTPServer

import numpy as np
import pytest
from PIL import Image

from climbing.analysis import labelling, segments


def test_label_map_puts_small_objects_on_top():
    wall = np.ones((4, 4), dtype=bool)
    hold = np.zeros((4, 4), dtype=bool)
    hold[1:3, 1:3] = True
    labels = segments.label_map([hold, wall])
    assert labels[2, 2] == 0 and labels[0, 0] == 1


def test_todo_skips_segmented_photos(tmp_path):
    photos, out = tmp_path / "photos", tmp_path / "segments"
    photos.mkdir()
    out.mkdir()
    for name in ["b.jpg", "a.webp", "notes.txt"]:
        (photos / name).write_bytes(b"")
    np.savez_compressed(out / "b.npz", labels=np.zeros((1, 1), dtype=np.int16))
    assert segments.todo(photos, out) == ["a.webp"]
    assert segments.load_labels("b.jpg", out).shape == (1, 1)


def test_last_label_wins(tmp_path):
    path = tmp_path / "labels.jsonl"
    labelling.save_label("p.jpg", 3, "volume", path)
    labelling.save_label("p.jpg", 4, "wall", path)
    labelling.save_label("p.jpg", 3, "hold:rouges", path)
    assert labelling.load_labels(path) == {
        ("p.jpg", 3): "hold:rouges",
        ("p.jpg", 4): "wall",
    }


def test_pick_skips_done_and_specks():
    areas = {"p.jpg": {0: 0.5, 1: 0.01, 2: 1e-6}}
    rng = random.Random(0)
    picks = {labelling.pick(["p.jpg"], areas.get, set(), rng) for _ in range(50)}
    assert picks == {("p.jpg", 0), ("p.jpg", 1)}  # object 2 is a speck
    done = {("p.jpg", 0), ("p.jpg", 1)}
    assert labelling.pick(["p.jpg"], areas.get, done, rng) is None


def test_render_shows_zoom_and_photo():
    photo = Image.new("RGB", (200, 100), (190, 150, 110))
    labels = np.full((100, 200), -1, dtype=np.int16)
    labels[40:50, 40:50] = 0
    out = labelling.render(photo, labels, 0, side=120)
    assert out.height == 120 and out.width == 120 + 10 + 120


@pytest.fixture
def server(tmp_path):
    photos, out = tmp_path / "photos", tmp_path / "segments"
    photos.mkdir()
    out.mkdir()
    Image.new("RGB", (64, 48), (190, 150, 110)).save(photos / "p.jpg")
    labels = np.full((48, 64), -1, dtype=np.int16)
    labels[10:20, 10:20] = 0
    np.savez_compressed(out / "p.npz", labels=labels)
    labeller = labelling.Labeller(photos, out, tmp_path / "labels.jsonl", seed=0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), labelling.handler(labeller))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", tmp_path / "labels.jsonl"
    httpd.shutdown()


def test_server_round_trip(server):
    url, label_file = server
    assert b"Label SAM objects" in urllib.request.urlopen(url + "/").read()
    item = json.load(urllib.request.urlopen(url + "/next"))["item"]
    assert item == {"photo": "p.jpg", "segment": 0}
    png = urllib.request.urlopen(f"{url}/image?photo=p.jpg&segment=0").read()
    assert png.startswith(b"\x89PNG")
    body = json.dumps({**item, "label": "volume"}).encode()
    stats = json.load(urllib.request.urlopen(url + "/label", data=body))["stats"]
    assert stats == {"total": 1, "labels": {"volume": 1}}
    assert json.load(urllib.request.urlopen(url + "/next"))["item"] is None
    assert labelling.load_labels(label_file) == {("p.jpg", 0): "volume"}


def test_server_rejects_unknown_labels(server):
    url, _ = server
    body = json.dumps({"photo": "p.jpg", "segment": 0, "label": "nonsense"}).encode()
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(url + "/label", data=body)


def test_photos_of_excluded_boulders_are_not_shown():
    from climbing.database import db, exclude

    gym = {"slug": "arkose/test", "name": "Arkose Test", "routeTypes": []}
    conn = db.connect(":memory:")
    db.upsert_gym(conn, gym, "2026-11-28T00:00:00+00:00")
    for i in ["a", "b"]:
        doc = {"gym": "arkose/test", "picture": {"id": f"p_{i}", "format": "jpg"}}
        db.upsert_boulder(conn, i, doc, gym, "2026-11-28T00:00:00+00:00")
        conn.execute(
            "INSERT INTO photos VALUES (?, ?, 'shared.jpg', '', 'full', 0, '', '')",
            (i, f"p_{i}"),
        )
    exclude.exclude(conn, ["a"], "tape")
    assert labelling.excluded_photos(conn) == frozenset()  # b still uses it
    exclude.exclude(conn, ["b"], "tape")
    assert labelling.excluded_photos(conn) == {"shared.jpg"}
