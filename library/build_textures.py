"""Procedural, seamless (tileable) colour textures: wood, concrete, stucco, cement, brick. Textures are not made with Profiler or Modeller.

Every texture is 1024 x 1024 px and wraps in both directions: noise is filtered in the frequency domain (periodic by construction) and the brick pattern is an
exact integer number of bricks and courses. The real-world size one tile covers is stored in ``textures.json`` so a renderer can scale it. Reproducible: the seed is fixed.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image

N = 1024


def _noise(seed: int, sx: float, sy: float, power: float = 1.0) -> np.ndarray:
    """Periodic noise in 0..1. ``sx``, ``sy`` are the feature sizes in px along x and y (anisotropic when they differ); a lower ``power`` keeps finer detail."""
    rng = np.random.default_rng(seed)
    f = np.fft.fft2(rng.standard_normal((N, N)))
    fy = np.fft.fftfreq(N)[:, None]
    fx = np.fft.fftfreq(N)[None, :]
    r = np.sqrt((fx * sx) ** 2 + (fy * sy) ** 2)
    f *= np.exp(-(r ** 2)) / (1.0 + r) ** power
    a = np.real(np.fft.ifft2(f))
    a -= a.min()
    return a / max(a.max(), 1e-9)


def _fbm(seed: int, size: float, octaves: int = 5, ratio: float = 0.5, stretch: float = 1.0) -> np.ndarray:
    total, amp, norm = np.zeros((N, N)), 1.0, 0.0
    for o in range(octaves):
        total += amp * _noise(seed + o, size / 2 ** o * stretch, size / 2 ** o, 0.0)
        norm += amp
        amp *= ratio
    return total / norm


def _mix(c0: tuple[int, int, int], c1: tuple[int, int, int], t: np.ndarray) -> np.ndarray:
    t = np.clip(t, 0, 1)[..., None]
    return np.array(c0)[None, None, :] * (1 - t) + np.array(c1)[None, None, :] * t


def wood() -> np.ndarray:
    """Plain-sawn oak: straight growth rings with a gentle wander, long fibre streaks and small dark pores. The grain runs along y."""
    x = np.arange(N)[None, :] / N
    wander = (_fbm(10, 500, 3, 0.5, stretch=0.2) - 0.5) * 0.55          # slow bend of the rings along the board
    rings = np.sin(2 * np.pi * (x * 7 + wander + (_fbm(11, 260, 3, 0.5, stretch=0.1) - 0.5) * 0.30)) * 0.5 + 0.5
    fibre = _fbm(12, 70, 5, 0.65, stretch=0.035)
    streak = _fbm(15, 20, 3, 0.7, stretch=0.02)
    pores = np.clip((_fbm(13, 26, 3, 0.5, stretch=0.03) - 0.64) * 7, 0, 1)
    t = 0.36 * rings ** 1.6 + 0.30 * fibre + 0.22 * streak + 0.12 * _fbm(14, 500, 2)
    img = _mix((204, 160, 108), (132, 88, 50), t)
    return img * (1 - 0.30 * pores[..., None])


def concrete() -> np.ndarray:
    """Cast concrete: cloudy grey, sand and aggregate speckle, small air pockets and faint formwork joints every 512 px."""
    t = 0.45 * _fbm(20, 380, 5) + 0.30 * _fbm(21, 20, 3, 0.7) + 0.25 * _noise(22, 2.4, 2.4, 0.0)
    img = _mix((120, 120, 116), (184, 183, 178), t)
    agg = np.clip((_noise(24, 3.0, 3.0, 0.0) - 0.78) * 9, 0, 1)
    img *= (1 - 0.22 * agg)[..., None]
    voids = np.clip((_fbm(23, 12, 2, 0.8) - 0.82) * 16, 0, 1)
    img *= (1 - 0.55 * voids)[..., None]
    for row in (0, 512):
        d = np.abs(((np.arange(N) - row + N / 2) % N) - N / 2)
        img *= (1 - 0.22 * np.exp(-(d / 1.6) ** 2))[:, None, None]
    return img


def stucco() -> np.ndarray:
    """Hand-troweled lime stucco: warm off-white, short swirls from the trowel and a rough sand grain."""
    swirl = _fbm(30, 70, 4, 0.5)
    grain = _noise(31, 2.2, 2.2, 0.0)
    t = 0.45 * swirl + 0.40 * grain + 0.15 * _fbm(32, 300, 3)
    gx, gy = np.gradient(swirl)
    shade = np.clip(0.5 + (gx - gy) * 60, 0, 1)
    img = _mix((214, 200, 176), (238, 228, 208), t * 0.7 + shade * 0.3)
    return img


def cement() -> np.ndarray:
    """Smooth cement render: an even mid-grey with soft trowel mottling and a very fine surface grain."""
    t = 0.55 * _fbm(40, 300, 4) + 0.30 * _fbm(41, 46, 3, 0.6) + 0.15 * _noise(42, 1.8, 1.8, 0.0)
    return _mix((148, 148, 144), (190, 190, 184), t)


def brick() -> np.ndarray:
    """Running-bond clay brick, 215 x 65 mm with 10 mm joints: a tile is exactly 4 bricks wide and 12 courses high (900 x 900 mm)."""
    bw, bh = N / 4, N / 12
    jw, jh = 10 / 225 * bw, 10 / 75 * bh
    yy, xx = np.mgrid[0:N, 0:N].astype(float)
    row = np.floor(yy / bh).astype(int)
    xs = (xx + np.where(row % 2 == 1, bw / 2, 0)) % N
    col = np.floor(xs / bw).astype(int)
    u, v = xs - col * bw, yy - row * bh
    mortar = (u < jw / 2) | (u > bw - jw / 2) | (v < jh / 2) | (v > bh - jh / 2)
    rng = np.random.default_rng(50)
    tone = rng.random((12, 4))
    ident = tone[row % 12, col % 4]
    tone_img = np.where(row % 2 == 1, tone[row % 12, (np.floor((xx + bw / 2) % N / bw)).astype(int) % 4], ident)
    clay = _mix((168, 78, 56), (128, 52, 38), tone_img * 0.8 + _fbm(51, 60, 4) * 0.4 - 0.2)
    clay *= (0.88 + 0.24 * _noise(52, 2.5, 2.5, 0.0))[..., None]
    mort = _mix((176, 170, 158), (150, 144, 134), _fbm(53, 8, 3))
    edge = np.minimum.reduce([u - jw / 2, bw - jw / 2 - u, v - jh / 2, bh - jh / 2 - v])
    clay *= (0.75 + 0.25 * np.clip(edge / 5.0, 0, 1))[..., None]
    return np.where(mortar[..., None], mort, clay)


TEXTURES = {
    "wood": (wood, 600, "Oak, plain-sawn; the grain runs vertically.", "wood"),
    "concrete": (concrete, 1200, "Cast concrete with formwork joints every half tile.", "concrete"),
    "stucco": (stucco, 800, "Hand-troweled lime stucco.", "stucco"),
    "cement": (cement, 1000, "Smooth cement render.", "cement"),
    "brick": (brick, 900, "Running-bond clay brick (215 x 65 mm, 10 mm joints): 4 bricks by 12 courses.", "brick"),
}


def build(folder: Path) -> list[dict]:
    folder.mkdir(parents=True, exist_ok=True)
    index = []
    for name, (fn, size_mm, desc, _tag) in TEXTURES.items():
        a = np.clip(fn(), 0, 255).astype(np.uint8)
        Image.fromarray(a, "RGB").save(folder / ("%s.png" % name), optimize=True)
        mean = a.reshape(-1, 3).mean(axis=0)
        index.append({"name": name, "file": "%s.png" % name, "pixels": [N, N], "tile_size_mm": [size_mm, size_mm], "seamless": True, "average_colour": "#%02X%02X%02X" % tuple(int(round(c)) for c in mean), "description": desc})
    (folder / "textures.json").write_text(json.dumps({"textures": index}, indent=2), encoding="utf-8")
    return index
