"""Terrain: soft shaded relief under the vector layers.

Two sources, chosen by print scale:
- Small scales (coarser than about 1:4,000,000): Natural Earth SR_50M, a
  pre-shaded relief raster (public domain, ~11 MB, part of `tycho fetch`).
- Larger scales: Copernicus DEM GLO-90 elevation tiles (1°x1°, ~90 m), fetched
  per map with `tycho fetch dem <spec.yaml>...` and pinned like every other
  file. Hillshade is computed on the map's own projected pixel grid, so light
  and slope are true to the printed page.

Rendering never downloads. If tiles are missing the map renders without
relief and the audit says which command would fetch them.
"""
from __future__ import annotations

import io
import json
import math
import urllib.error
import urllib.request
import zipfile
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import data

COP_BASE = "https://copernicus-dem-90m.s3.amazonaws.com"
COP_DIR = data.DATA_DIR / "dem" / "copernicus90"
ABSENT = COP_DIR / "absent.json"  # tiles the bucket does not have (open ocean)
# The notice the Copernicus DEM licence asks for when the data have been adapted (here: shaded).
COP_CREDIT = ("produced using Copernicus WorldDEM-90 © DLR e.V. 2010–2014 and © Airbus Defence and Space GmbH "
              "2014–2018 provided under COPERNICUS by the European Union and ESA; all rights reserved")
SMALL_SCALE = 4.0e6  # coarser than this: use Natural Earth shaded relief
SR_FLAT = 206.0  # SR_50M grey value of flat ground and sea


def tile_name(lat: int, lon: int) -> str:
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"Copernicus_DSM_COG_30_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"


def tiles_for(bounds) -> list[tuple[int, int]]:
    w, s, e, n = bounds
    return [(lat, lon) for lat in range(math.floor(s), math.ceil(n)) for lon in range(math.floor(w), math.ceil(e))]


def _absent() -> set[str]:
    return set(json.loads(ABSENT.read_text())) if ABSENT.exists() else set()


def tile_path(lat: int, lon: int) -> Path:
    return COP_DIR / f"{tile_name(lat, lon)}.tif"


def fetch_tiles(bounds, log=print) -> dict:
    """Download the GLO-90 tiles covering ``bounds`` and pin them."""
    COP_DIR.mkdir(parents=True, exist_ok=True)
    absent = _absent()
    lock = data.read_lock()
    got = missing = 0
    for lat, lon in tiles_for(bounds):
        name = tile_name(lat, lon)
        path = tile_path(lat, lon)
        rel = str(path.relative_to(data.DATA_DIR))
        if name in absent:
            continue
        if not path.exists():
            url = f"{COP_BASE}/{name}/{name}.tif"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "tycho-map-renderer/0.1"})
                with urllib.request.urlopen(req, timeout=120) as r:
                    blob = r.read()
            except urllib.error.HTTPError as ex:
                if ex.code in (403, 404):  # no tile: all sea
                    absent.add(name)
                    missing += 1
                    continue
                raise
            tmp = path.with_suffix(".part")
            tmp.write_bytes(blob)
            tmp.rename(path)
            got += 1
            log(f"fetched {name}")
        digest = data._sha256(path)
        pinned = lock.get(rel)
        if pinned and pinned["sha256"] != digest:
            raise RuntimeError(f"{rel}: sha256 does not match its pin")
        if not pinned:
            lock[rel] = {"url": f"{COP_BASE}/{name}/{name}.tif", "sha256": digest, "source": "copernicus"}
    data.LOCK.write_text(json.dumps(dict(sorted(lock.items())), indent=2) + "\n")
    ABSENT.write_text(json.dumps(sorted(absent), indent=0) + "\n")
    return {"fetched": got, "sea_tiles": missing}


@lru_cache(maxsize=64)
def _tile(lat: int, lon: int, step: int):
    """Tile elevations decimated by block-averaging ``step`` x ``step`` cells."""
    import tifffile

    a = tifffile.imread(tile_path(lat, lon)).astype(np.float32)
    a[a < -1000] = 0
    if step > 1:
        h, w = (a.shape[0] // step) * step, (a.shape[1] // step) * step
        a = a[:h, :w].reshape(h // step, step, w // step, step).mean(axis=(1, 3))
    return a


@lru_cache(maxsize=1)
def _relief_50m():
    import tifffile

    with zipfile.ZipFile(data.LAYERS["relief_50m"].path) as z:
        return tifffile.imread(io.BytesIO(z.read("SR_50M.tif"))).astype(np.float32)


def _sample_relief(lon, lat):
    """Bilinear: SR_50M pixels are ~3.7 km, about a millimetre at 1:4,000,000, so nearest-neighbour shows blocks."""
    a = _relief_50m()
    h, w = a.shape
    fx = np.clip((lon + 180.0) / 360.0 * w - 0.5, 0, w - 1.001)
    fy = np.clip((90.0 - lat) / 180.0 * h - 0.5, 0, h - 1.001)
    c0, r0 = fx.astype(int), fy.astype(int)
    tx, ty = fx - c0, fy - r0
    top = a[r0, c0] * (1 - tx) + a[r0, c0 + 1] * tx
    bot = a[r0 + 1, c0] * (1 - tx) + a[r0 + 1, c0 + 1] * tx
    return top * (1 - ty) + bot * ty


def plan(frame, bounds) -> dict:
    """Which source a frame needs, and whether it is on disk."""
    scale = frame.scale_denominator()
    if scale > SMALL_SCALE:
        ok = data.available("relief_50m")
        return {"source": "naturalearth-sr50m", "ready": ok, "missing": [] if ok else ["relief_50m"],
                "hint": "" if ok else "tycho fetch"}
    absent = _absent()
    need = [(la, lo) for la, lo in tiles_for(bounds) if tile_name(la, lo) not in absent]
    missing = [tile_name(la, lo) for la, lo in need if not tile_path(la, lo).exists()]
    # Ocean tiles never probed yet look "missing"; treat the plan as ready if
    # most land tiles are present and none has been probed as absent wrongly.
    return {"source": "copernicus-glo90", "ready": not missing, "missing": missing,
            "tiles": [tile_name(la, lo) for la, lo in need], "hint": "tycho fetch dem <spec>" if missing else ""}


def shade(frame, dpi: float, *, exaggeration: float | None = None):
    """Return (shadow_alpha, light_alpha) uint8 arrays over the frame, at
    ``dpi`` on the page, plus info. Flat ground is 0 in both."""
    k = dpi / 72.0
    W, H = max(2, int(frame.w * k)), max(2, int(frame.h * k))
    xs = frame.x + (np.arange(W) + 0.5) / k
    ys = frame.y + (np.arange(H) + 0.5) / k
    gx, gy = np.meshgrid(xs, ys)
    lon, lat = frame.page_to_ll(gx.ravel(), gy.ravel())
    lon = np.asarray(lon).reshape(H, W)
    lat = np.asarray(lat).reshape(H, W)
    scale = frame.scale_denominator()
    if scale > SMALL_SCALE:
        g = _sample_relief(lon, lat)
        rel = (g - SR_FLAT) / 60.0  # SR_50M: dark = shadow, light = sunlit
        info = {"source": "naturalearth-sr50m"}
    else:
        px_m = frame.m_per_pt / k
        step = max(1, int(px_m / 90.0 / 1.5))
        z = np.zeros((H, W), np.float32)
        used = 0
        absent = _absent()
        for la, lo in tiles_for((float(lon.min()), float(lat.min()), float(lon.max()), float(lat.max()))):
            if tile_name(la, lo) in absent or not tile_path(la, lo).exists():
                continue
            m = (lat >= la) & (lat < la + 1) & (lon >= lo) & (lon < lo + 1)
            if not m.any():
                continue
            t = _tile(la, lo, step)
            th, tw = t.shape
            r = np.clip(((la + 1 - lat[m]) * th).astype(int), 0, th - 1)
            c = np.clip(((lon[m] - lo) * tw).astype(int), 0, tw - 1)
            z[m] = t[r, c]
            used += 1
        # Slope in page-pixel metres; exaggerate gently as scale shrinks.
        ex = exaggeration or float(np.clip(1.0 + math.log10(max(scale, 1e5) / 1e5) * 1.6, 1.0, 4.5))
        dz_e = np.gradient(z, axis=1) / px_m * ex  # page x = east
        dz_n = -np.gradient(z, axis=0) / px_m * ex  # page y grows south
        norm = np.sqrt(dz_e ** 2 + dz_n ** 2 + 1.0)
        nx, ny, nz = -dz_e / norm, -dz_n / norm, 1.0 / norm
        alt = math.radians(45)
        hs = np.zeros_like(z)
        for az, wgt in ((315, 0.55), (270, 0.2), (0, 0.15), (225, 0.10)):  # soft multi-directional light
            a = math.radians(az)
            hs += wgt * (nx * math.sin(a) * math.cos(alt) + ny * math.cos(a) * math.cos(alt) + nz * math.sin(alt))
        rel = (hs - math.sin(alt)) / 0.35
        info = {"source": "copernicus-glo90", "tiles_used": used, "exaggeration": round(ex, 2),
                "dem_step": step}
    rel = _blur(rel.astype(np.float32), radius=1)
    shadow = np.clip(-rel, 0, 1) ** 0.9
    light = np.clip(rel, 0, 1) ** 1.1
    info["size_px"] = [W, H]
    return (shadow * 255).astype(np.uint8), (light * 255).astype(np.uint8), info


def _blur(a, radius: int = 1):
    if radius <= 0:
        return a
    out = a.copy()
    for axis in (0, 1):
        acc = np.zeros_like(out)
        for d in range(-radius, radius + 1):
            acc += np.roll(out, d, axis=axis)
        out = acc / (2 * radius + 1)
    return out
