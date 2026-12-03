import pytest

pytest.importorskip("PIL")
from PIL import Image, ImageDraw  # noqa: E402

from gemini_tradingagents import autocrop  # noqa: E402

PITCH, TOP = 15, 64


def fake_map(path, n=92, spot_row=46, cols=13, yellow_rows=(), purple_rows=()):
    """A Skylit-like grid: title line, expiry header, one text line per strike in the left column, a white price box."""
    W, H = 64 + cols * 96, TOP + n * PITCH + 20
    im = Image.new("RGB", (W, H), (10, 10, 10))
    d = ImageDraw.Draw(im)
    d.rectangle((15, 15, 55, 25), fill=(255, 255, 255))                              # title
    d.rectangle((8, 46, 50, 52), fill=(209, 209, 209))                               # "Strike" header
    for c in range(cols):
        d.rectangle((80 + c * 96, 46, 140 + c * 96, 52), fill=(200, 200, 200))        # expiry labels
    d.rectangle((64, TOP - 5, W, H - 20), fill=(55, 87, 137))                       # cell background
    for i in range(n):
        y = TOP + i * PITCH
        if i == spot_row:
            d.rectangle((4, y, 58, y + 13), fill=(255, 255, 255))
        else:
            d.rectangle((10, y + 3, 40, y + 9), fill=(220, 220, 220))
        if i in yellow_rows:
            d.rectangle((70, y + 1, 150, y + 13), fill=(253, 231, 37))
        if i in purple_rows:
            d.rectangle((300, y + 1, 380, y + 13), fill=(68, 1, 84))
    im.save(path)
    return path


def test_grid_and_crop_to_the_window(tmp_path):
    p = fake_map(tmp_path / "aapl-gex.png")
    im = Image.open(p).convert("RGB")
    top, centers, s, pitch = autocrop.grid(im)
    assert len(centers) == 92 and s == 46 and abs(pitch - 15) < 0.5 and autocrop.columns(im) == 13
    q, notes = autocrop.crop(p, tmp_path / "out.png", "AAPL", 350.0, 5.0)
    assert q.endswith("out.png") and "cropped to 31 of 92 strikes x 13 expiries" in notes[-1]
    out = Image.open(q)
    assert out.size[0] == im.size[0] and out.size[1] < im.size[1] / 2


def test_big_nodes_inside_the_window_are_kept_outside_reported(tmp_path):
    # QQQ-like: $1 strikes, 19 expiries -> the cell budget narrows the crop inside the 5% window (+/-34 rows)
    p = fake_map(tmp_path / "qqq-gex.png", cols=19, yellow_rows=(46 - 30,), purple_rows=(46 + 40,))
    q, notes = autocrop.crop(p, tmp_path / "out.png", "QQQ", 666.0, 5.0)
    txt = " ".join(notes)
    assert "inside the read window" in txt and "beyond the read window (about -40 points" in txt
    assert "cropped to 56 of 92 strikes" in txt                                        # +/-25, widened to keep +30


def test_unrecognised_or_small_maps_are_left_alone(tmp_path, monkeypatch):
    blank = tmp_path / "x.png"
    Image.new("RGB", (400, 300), (10, 10, 10)).save(blank)
    assert autocrop.crop(blank, tmp_path / "o.png", "SPX", 7400, 5)[0] == str(blank)
    small = fake_map(tmp_path / "spx-gex.png", n=40, spot_row=20, cols=4)            # SPX: the window spans every row
    assert autocrop.crop(small, tmp_path / "o2.png", "SPX", 7400, 5)[0] == str(small)
    monkeypatch.setenv("GD_AUTOCROP", "0")
    assert autocrop.prepare("AAPL", [str(blank)], 350, 5, tmp_path) == ([str(blank)], [])
