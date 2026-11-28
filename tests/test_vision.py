"""Tests of the photo views (no model, no GPU)."""

from types import SimpleNamespace

from PIL import Image

from climbing.analysis import vision

RED, BLUE, WALL = (200, 30, 30), (30, 110, 200), (190, 150, 110)


def wall_with_two_holds():
    img = Image.new("RGB", (100, 100), WALL)
    img.paste(RED, (10, 10, 20, 20))
    img.paste(BLUE, (70, 70, 80, 80))
    return img


def test_colour_view_keeps_only_the_boulder_colour():
    view = vision.colour_view(wall_with_two_holds(), "rouges", grow=1)
    assert view.getpixel((15, 15)) == RED
    r, g, b = view.getpixel((75, 75))  # blue hold: grey and dim
    assert r == g == b and r < 60
    r, g, b = view.getpixel((50, 50))  # wall: grey and dim
    assert r == g == b and r < 60


def test_black_holds_stand_out_on_a_light_background():
    img = wall_with_two_holds()
    img.paste((5, 5, 5), (40, 40, 50, 50))
    view = vision.colour_view(img, "noires", grow=1)
    assert view.getpixel((45, 45)) == (5, 5, 5)
    assert min(view.getpixel((50, 80))) > 180  # wall: light grey


def test_black_white_and_unknown_colours():
    img = Image.new("RGB", (3, 1), (10, 10, 10))
    img.putpixel((1, 0), (250, 250, 250))
    img.putpixel((2, 0), WALL)
    assert vision.colour_mask(img, "noires").tolist() == [[True, False, False]]
    assert vision.colour_mask(img, "blanches").tolist() == [[False, True, False]]
    assert not vision.colour_mask(img, "roses").any()


def test_wall_colour_is_not_taken_for_a_hold():
    img = Image.new("RGB", (1, 1), WALL)  # plywood: orange hue, low saturation
    for colour in vision.HOLD_HUES:
        assert not vision.colour_mask(img, colour).any(), colour


def test_frame_view_is_a_square_around_the_frame():
    img = wall_with_two_holds()
    row = SimpleNamespace(crop_x=5, crop_y=5, crop_width=20, crop_height=20)
    view = vision.frame_view(img, row, scale=2)
    assert view.size == (40, 40)
    assert view.getpixel((15, 15)) == RED  # the red hold is inside


def test_frame_never_leaves_the_photo():
    box = vision.frame_box(100, 50, crop_x=90, crop_y=90, crop_width=20, crop_height=20)
    left, top, right, bottom = box
    assert 0 <= left < right <= 100 and 0 <= top < bottom <= 50
    assert right - left == bottom - top == 50


def hold_brightness(hold_rgb, hold_color):
    img = Image.new("RGB", (100, 100), WALL)
    img.paste(hold_rgb, (10, 10, 30, 30))
    img.paste(tuple(int(c * 0.7) for c in hold_rgb), (30, 10, 40, 30))  # shaded side
    view = vision.mono_view(img, hold_color, grow=1)
    pixels = [view.getpixel((x, 20)) for x in range(10, 40)]
    assert all(r == g == b for r, g, b in pixels)  # grey: no colour left
    return sum(p[0] for p in pixels) / len(pixels), view


def test_mono_view_hides_the_hold_colour():
    yellow, view = hold_brightness((230, 200, 30), "jaunes")
    violet, _ = hold_brightness((90, 60, 170), "violettes")
    assert abs(yellow - violet) < 3  # light and dark colours look the same
    assert view.getpixel((60, 60))[0] < 60  # wall: dark
    assert view.getpixel((15, 20))[0] > view.getpixel((35, 20))[0]  # shading kept


def test_mono_view_without_holds_is_the_dim_wall():
    view = vision.mono_view(Image.new("RGB", (4, 4), WALL), "rouges")
    r, g, b = view.getpixel((1, 1))
    assert r == g == b and r < 60


def test_cached_embeddings_computes_only_missing_views(tmp_path, monkeypatch):
    import pandas as pd

    wall_with_two_holds().save(tmp_path / "a.jpg")
    calls = []

    def fake_embed(images, model_name, on_batch=None):
        calls.append(len(images))
        return [[float(len(calls))] * 2 for _ in images]

    monkeypatch.setattr(vision, "embed", fake_embed)
    df = pd.DataFrame({"id": ["x", "y"], "photo_path": ["a.jpg", "a.jpg"]})
    whole = {"photo": lambda photo, small, row: small}
    first = vision.cached_embeddings(df, whole, tmp_path, tmp_path / "cache")
    again = vision.cached_embeddings(df, whole, tmp_path, tmp_path / "cache")
    assert calls == [2] and (first["photo"] == again["photo"]).all()
    more = {
        **whole,
        "grey": lambda photo, small, row: small.convert("L").convert("RGB"),
    }
    vision.cached_embeddings(df, more, tmp_path, tmp_path / "cache")
    assert calls == [2, 2]  # only the new view
