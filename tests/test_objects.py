"""Tests of the object classifiers and of the boulder view (no GPU)."""

import numpy as np
import pandas as pd
from PIL import Image

from climbing.analysis import objects, vision

RED, WALL = (200, 30, 30), (190, 150, 110)


def scene():
    """200x200 wall (object 0) with a red hold (1), a red painted panel (2),
    a volume (3), a small red hold SAM missed and a red bolt-hole speck."""
    img = Image.new("RGB", (200, 200), WALL)
    labels = np.zeros((200, 200), dtype=np.int16)
    img.paste(RED, (10, 10, 30, 30))
    labels[10:30, 10:30] = 1
    img.paste(RED, (100, 0, 200, 60))
    labels[0:60, 100:200] = 2
    img.paste((150, 150, 150), (20, 120, 80, 180))
    labels[120:180, 20:80] = 3
    img.paste(RED, (150, 150, 156, 156))  # small hold, on the wall object
    img.putpixel((120, 120), RED)  # speck
    found = {
        0: ("wall", ""),
        1: ("hold", "rouges"),
        2: ("other", ""),
        3: ("volume", ""),
    }
    return img, labels, found


def test_boulder_masks():
    img, labels, found = scene()
    holds, volumes = objects.boulder_masks(img, labels, found, "rouges")
    assert holds[20, 20] and holds[152, 152]  # SAM hold, small hold
    assert not holds[30, 150]  # painted panel
    assert not holds[120, 120]  # speck
    assert volumes[150, 50] and not volumes[20, 20]
    holds, _ = objects.boulder_masks(img, labels, found, "bleues")
    assert not holds.any()


def test_boulder_view_has_no_colour():
    img, labels, found = scene()
    view = objects.boulder_view(img, labels, found, "rouges")
    r, g, b = view.getpixel((20, 20))
    assert r == g == b > view.getpixel((50, 150))[0] > view.getpixel((60, 100))[0]


def test_features_do_not_depend_on_resolution():
    img, labels, _ = scene()
    big = img.resize((400, 400), Image.NEAREST)
    big_labels = np.kron(labels, np.ones((2, 2), dtype=np.int16))
    _, small_table, crops = objects.photo_objects(img, labels, [1, 3])
    _, big_table, _ = objects.photo_objects(big, big_labels, [1, 3])
    assert list(small_table.columns) == objects.FEATURES
    assert np.allclose(small_table["log_area"], big_table["log_area"])
    assert len(crops) == 2


def test_train_predict_save(tmp_path):
    rng = np.random.default_rng(0)
    n = 60
    table = pd.DataFrame(
        rng.normal(size=(n, len(objects.FEATURES))), columns=objects.FEATURES
    )
    table["kind"] = ["hold", "volume", "wall"] * (n // 3)
    table["label"] = [
        f"hold:{c}" if k == "hold" else k
        for k, c in zip(table["kind"], ["rouges", "bleues"] * n, strict=False)
    ]
    table["photo"] = [f"p{i % 7}.jpg" for i in range(n)]
    table.loc[table.kind == "volume", "log_area"] += 5  # something to learn
    vectors = rng.normal(size=(n, 4))
    models = objects.train(table, vectors)
    path = tmp_path / "m.joblib"
    models.save(path)
    predicted = objects.ObjectModels.load(path).predict(table, vectors)
    assert {k for k, _ in predicted} <= {"hold", "volume", "wall"}
    assert all(c == "" for k, c in predicted if k != "hold")
    assert objects.scores(table, vectors, folds=3)["objects"] == n


def test_classify_photos_saves_each_photo(tmp_path, monkeypatch):
    img, labels, _ = scene()
    photos, segs, out = tmp_path / "photos", tmp_path / "segments", tmp_path / "objects"
    photos.mkdir()
    segs.mkdir()
    img.save(photos / "a.png")
    np.savez_compressed(segs / "a.npz", labels=labels)
    monkeypatch.setattr(vision, "embed", lambda crops: np.zeros((len(crops), 4)))

    class Fixed:
        def predict(self, table, vectors):
            return [("hold", "rouges")] * len(table)

    assert objects.classify_photos(Fixed(), photos, segs, out) == 1
    assert objects.load_objects("a.png", out)[1] == ("hold", "rouges")
    assert objects.classify_photos(Fixed(), photos, segs, out) == 0  # already done


def test_arrows_are_not_holds():
    img, labels, found = scene()
    img.paste(RED, (14, 33, 17, 37))  # arrow just under the red hold
    img.paste(RED, (60, 10, 63, 14))  # same-size hold far from the others
    img.paste(RED, (90, 90, 96, 96))  # arrow cut by SAM as its own object
    labels[90:96, 90:96] = 4
    found[4] = ("marker", "")
    holds, _ = objects.boulder_masks(img, labels, found, "rouges")
    assert not holds[35, 15] and not holds[92, 92]
    assert holds[12, 62]


def test_holds_on_volumes_and_split_holds_are_kept():
    img, labels, found = scene()
    img.paste(RED, (40, 140, 46, 146))  # small red hold screwed onto the volume
    img.paste(RED, (30, 10, 40, 30))  # second half of the red hold, cut by SAM
    labels[10:30, 30:40] = 5
    found[5] = ("other", "")
    img.paste(RED, (150, 100, 170, 120))  # red hold the colour model got wrong
    labels[100:120, 150:170] = 6
    found[6] = ("hold", "bleues")
    holds, volumes = objects.boulder_masks(img, labels, found, "rouges")
    assert holds[142, 42] and not volumes[142, 42]
    assert holds[20, 35] and holds[110, 160]


def test_small_pieces_that_are_not_holds_are_dropped():
    img, labels, found = scene()
    img.paste((20, 20, 20), (150, 100, 158, 108))  # black hold on the bright wall
    img.paste((20, 20, 20), (60, 70, 100, 72))  # seam: long and thin
    img.paste((20, 20, 20), (130, 30, 136, 36))  # on the "other" object 2
    img.paste((20, 20, 20), (0, 90, 6, 96))  # on the photo's border
    img.paste((50, 50, 50), (160, 160, 200, 200))  # dark corner...
    img.paste((30, 30, 30), (170, 170, 176, 176))  # ...with a shadow in it
    holds, _ = objects.boulder_masks(img, labels, found, "noires")
    assert holds[104, 154]
    assert not holds[71, 80] and not holds[33, 133] and not holds[93, 3]
    assert not holds[173, 173]


def test_arrows_classified_as_holds_are_dropped():
    img, labels, found = scene()
    img.paste(RED, (14, 33, 17, 37))  # arrow under the red hold, cut by SAM
    labels[33:37, 14:17] = 7
    found[7] = ("hold", "rouges")
    holds, _ = objects.boulder_masks(img, labels, found, "rouges")
    assert not holds[35, 15] and holds[20, 20]
