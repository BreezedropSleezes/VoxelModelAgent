import numpy as np

from svox.stylize.wu import rare_slots, wu_palette


def test_wu_returns_exact_when_few_colors() -> None:
    pix = np.array([[200, 40, 40], [200, 40, 40], [40, 160, 50]], dtype=np.uint8)
    pal = wu_palette(pix, 8)
    assert len(pal) == 2
    assert (200, 40, 40) in pal
    assert (40, 160, 50) in pal


def test_wu_caps_at_k() -> None:
    rng = np.random.default_rng(0)
    pix = rng.integers(0, 256, size=(2000, 3), dtype=np.uint8)
    pal = wu_palette(pix, 8)
    assert 1 <= len(pal) <= 8


def test_rare_slots_keeps_leaf_green() -> None:
    red = np.tile(np.array([220, 40, 40], dtype=np.uint8), (900, 1))
    green = np.tile(np.array([40, 180, 50], dtype=np.uint8), (80, 1))
    pix = np.concatenate([red, green], axis=0)
    out = rare_slots(pix, [(220, 40, 40), (210, 50, 35)], max_extra=2, min_ratio=0.01, min_de=20.0)
    assert any(c[1] >= 140 and c[0] < 120 for c in out)
