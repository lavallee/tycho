"""Projection and the map frame: lon/lat -> projected metres -> page points."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import shapely
from pyproj import CRS, Geod, Transformer
from shapely.geometry import box

GEOD = Geod(ellps="WGS84")


def make_crs(kind: str, west: float, south: float, east: float, north: float) -> CRS:
    lon0 = (west + east) / 2
    lat0 = (south + north) / 2
    if kind.startswith("+proj") or kind.upper().startswith("EPSG:"):
        return CRS.from_user_input(kind)
    if kind == "auto":
        # Conformal conic for mid-latitude regions that are wider than tall;
        # equal-area azimuthal otherwise. Both are centred on the region.
        kind = "lcc" if (abs(lat0) > 20 and (north - south) > 3) else "laea"
    if kind == "laea":
        return CRS.from_proj4(f"+proj=laea +lat_0={lat0:.4f} +lon_0={lon0:.4f} +datum=WGS84 +units=m +no_defs")
    if kind == "lcc":
        span = north - south
        p1, p2 = south + span / 6, north - span / 6
        return CRS.from_proj4(
            f"+proj=lcc +lat_1={p1:.4f} +lat_2={p2:.4f} +lat_0={lat0:.4f} +lon_0={lon0:.4f} +datum=WGS84 +units=m +no_defs")
    if kind == "ortho":
        return CRS.from_proj4(f"+proj=ortho +lat_0={lat0:.4f} +lon_0={lon0:.4f} +datum=WGS84 +units=m +no_defs")
    raise ValueError(f"unknown projection {kind!r}")


@dataclass
class Frame:
    """A rectangle on the page showing a projected extent at a uniform scale."""

    crs: CRS
    x: float  # page rect, points
    y: float
    w: float
    h: float
    ext: tuple[float, float, float, float]  # projected (minx, miny, maxx, maxy), metres

    def __post_init__(self):
        self.fwd = Transformer.from_crs("EPSG:4326", self.crs, always_xy=True)
        self.inv = Transformer.from_crs(self.crs, "EPSG:4326", always_xy=True)
        self.m_per_pt = (self.ext[2] - self.ext[0]) / self.w

    # -- coordinate conversions -------------------------------------------
    def proj_to_page(self, X, Y):
        X = np.asarray(X, dtype=float)
        Y = np.asarray(Y, dtype=float)
        return self.x + (X - self.ext[0]) / self.m_per_pt, self.y + (self.ext[3] - Y) / self.m_per_pt

    def page_to_proj(self, px, py):
        return self.ext[0] + (np.asarray(px) - self.x) * self.m_per_pt, self.ext[3] - (np.asarray(py) - self.y) * self.m_per_pt

    def ll_to_page(self, lon, lat):
        X, Y = self.fwd.transform(lon, lat)
        return self.proj_to_page(X, Y)

    def page_to_ll(self, px, py):
        X, Y = self.page_to_proj(px, py)
        return self.inv.transform(X, Y)

    @property
    def rect(self):
        return box(self.x, self.y, self.x + self.w, self.y + self.h)

    def geo_bounds(self, pad: float = 0.02) -> tuple[float, float, float, float]:
        """lon/lat bbox covering the frame (densified edges), with padding."""
        cache = self.__dict__.setdefault("_gb", {})
        if pad not in cache:
            cache[pad] = self._geo_bounds(pad)
        return cache[pad]

    def _geo_bounds(self, pad: float) -> tuple[float, float, float, float]:
        n = 64
        xs = np.concatenate([np.linspace(self.x, self.x + self.w, n), np.full(n, self.x + self.w),
                             np.linspace(self.x, self.x + self.w, n), np.full(n, self.x)])
        ys = np.concatenate([np.full(n, self.y), np.linspace(self.y, self.y + self.h, n), np.full(n, self.y + self.h),
                             np.linspace(self.y, self.y + self.h, n)])
        lon, lat = self.page_to_ll(xs, ys)
        w, e, s, nn = float(np.min(lon)), float(np.max(lon)), float(np.min(lat)), float(np.max(lat))
        dx, dy = (e - w) * pad + 0.05, (nn - s) * pad + 0.05
        # A pole inside the frame widens the box to all longitudes.
        return max(-180, w - dx), max(-90, s - dy), min(180, e + dx), min(90, nn + dy)

    # -- geometry ------------------------------------------------------------
    def _limb(self, lon, lat):
        """Projected points on the horizon of an orthographic frame, in the direction of (lon, lat)."""
        lon0, lat0 = (float(v) for v in self.inv.transform(0.0, 0.0))  # the projection's centre
        az, _, _ = Geod(ellps="WGS84").inv(np.full(len(lon), lon0), np.full(len(lon), lat0), lon, lat)
        a = np.radians(az)
        r = 6371008.8 * 0.9995  # just inside the limb, so the point projects back onto the globe
        return r * np.sin(a), r * np.cos(a)

    def to_page(self, geom, *, clip: bool = True, bleed: float = 3.0, simplify: float = 0.12):
        """Project a lon/lat shapely geometry onto the page, clipped to the frame."""
        if geom is None or geom.is_empty:
            return None
        gb = self.geo_bounds()
        geom = shapely.clip_by_rect(geom, *gb)
        if geom.is_empty:
            return None

        def tf(coords):
            X, Y = self.fwd.transform(coords[:, 0], coords[:, 1])
            bad = ~(np.isfinite(X) & np.isfinite(Y))
            if bad.any():  # orthographic: beyond the horizon. Pin to the limb along the azimuth, as a globe shows it.
                X, Y = np.array(X, dtype=float), np.array(Y, dtype=float)
                X[bad], Y[bad] = self._limb(coords[bad, 0], coords[bad, 1])
            px, py = self.proj_to_page(X, Y)
            return np.column_stack([px, py])

        g = shapely.transform(geom, tf)
        if not g.is_valid:
            g = shapely.make_valid(g)
        if clip:
            g = shapely.clip_by_rect(g, self.x - bleed, self.y - bleed, self.x + self.w + bleed, self.y + self.h + bleed)
        if g.is_empty:
            return None
        if simplify:
            g = g.simplify(simplify, preserve_topology=True)
        return None if g.is_empty else g

    # -- measures --------------------------------------------------------------
    def scale_denominator(self) -> float:
        """Nominal scale (1:n) at the frame centre along the horizontal."""
        cx, cy = self.x + self.w / 2, self.y + self.h / 2
        d = self.ground_distance((cx - 36, cy), (cx + 36, cy))  # 1 inch
        return d / 0.0254

    def ground_distance(self, a, b) -> float:
        (lon1, lat1), (lon2, lat2) = [self.page_to_ll(*p) for p in (a, b)]
        return GEOD.inv(float(lon1), float(lat1), float(lon2), float(lat2))[2]

    def north_angle(self, px, py) -> float:
        """Angle (radians, page coords, y down) of geographic north at a page point."""
        lon, lat = self.page_to_ll(px, py)
        lon2, lat2, _ = GEOD.fwd(float(lon), float(lat), 0, 1000 * self.m_per_pt)
        x2, y2 = self.ll_to_page(lon2, lat2)
        return math.atan2(float(y2) - py, float(x2) - px)


def fit_frame(crs: CRS, region_lonlat: list[tuple[float, float]], x: float, y: float, w: float, h: float,
              pad: float = 0.08) -> Frame:
    """Fit a projected region into a page rect of fixed aspect, expanding the
    short side so the whole rect is filled with real geography."""
    fwd = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    lons, lats = zip(*region_lonlat)
    X, Y = fwd.transform(lons, lats)
    minx, maxx, miny, maxy = min(X), max(X), min(Y), max(Y)
    dx, dy = max(maxx - minx, 1000.0), max(maxy - miny, 1000.0)
    minx -= dx * pad
    maxx += dx * pad
    miny -= dy * pad
    maxy += dy * pad
    cx, cy = (minx + maxx) / 2, (miny + maxy) / 2
    rw, rh = maxx - minx, maxy - miny
    if rw / rh > w / h:
        rh = rw * h / w
    else:
        rw = rh * w / h
    return Frame(crs, x, y, w, h, (cx - rw / 2, cy - rh / 2, cx + rw / 2, cy + rh / 2))


def densify_bounds(west, south, east, north, n: int = 24):
    pts = []
    for i in range(n + 1):
        t = i / n
        lon = west + (east - west) * t
        lat = south + (north - south) * t
        pts += [(lon, south), (lon, north), (west, lat), (east, lat)]
    return pts


def nice_number(x: float) -> float:
    """Largest 1/2/2.5/5 x 10^k not exceeding x."""
    if x <= 0:
        return 0
    k = 10 ** math.floor(math.log10(x))
    for m in (5, 2.5, 2, 1):
        if m * k <= x:
            return m * k
    return k
