"""Label placement: a collision index plus point, area and line placers.

Placement is greedy in priority order (family places first, then water,
administrative areas, modern towns, rivers). A lower-priority label that
cannot find a free position is dropped and reported, never overlapped.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import shapely
import shapely.ops
from shapely.geometry import LineString, Polygon, box

from . import typeset as ts


@dataclass
class Obstacle:
    bounds: tuple[float, float, float, float]
    geom: object | None  # None means the bounds rectangle itself
    kind: str
    owner: str = ""


class Index:
    def __init__(self, frame_rect: tuple[float, float, float, float], inner: float = 2.0):
        self.items: list[Obstacle] = []
        x0, y0, x1, y1 = frame_rect
        self.frame = (x0 + inner, y0 + inner, x1 - inner, y1 - inner)

    def add(self, geom, kind: str, owner: str = "", pad: float = 0.0):
        if pad:
            geom = geom.buffer(pad, join_style="mitre")
        b = geom.bounds
        is_rect = isinstance(geom, Polygon) and len(geom.exterior.coords) == 5 and geom.area >= 0.999 * box(*b).area
        self.items.append(Obstacle(b, None if is_rect else geom, kind, owner))

    def add_rect(self, b, kind: str, owner: str = ""):
        self.items.append(Obstacle(tuple(b), None, kind, owner))

    def inside_frame(self, b) -> bool:
        x0, y0, x1, y1 = self.frame
        return b[0] >= x0 and b[1] >= y0 and b[2] <= x1 and b[3] <= y1

    def hits(self, geom, *, ignore_owner: str = "", kinds: set | None = None) -> bool:
        b = geom.bounds
        g_is_rect = None
        for o in self.items:
            ob = o.bounds
            if ob[0] > b[2] or ob[2] < b[0] or ob[1] > b[3] or ob[3] < b[1]:
                continue
            if ignore_owner and o.owner == ignore_owner:
                continue
            if kinds is not None and o.kind not in kinds:
                continue
            if o.geom is None:
                if g_is_rect is None:
                    g_is_rect = isinstance(geom, Polygon) and len(geom.exterior.coords) == 5 and \
                        geom.area >= 0.999 * box(*b).area
                if g_is_rect:
                    return True
                if geom.intersects(box(*ob)):
                    return True
            elif geom.intersects(o.geom):
                return True
        return False


# ---------------------------------------------------------------------------
@dataclass
class TextBlock:
    """Stacked lines, each a shaped Run, with a common alignment."""

    lines: list[ts.Run]
    leading: float = 1.12
    align: str = "left"  # left | center | right

    @property
    def width(self) -> float:
        return max(r.width for r in self.lines)

    def line_step(self, i: int) -> float:
        return self.lines[i].size * self.leading

    @property
    def height(self) -> float:
        h = self.lines[0].ascent
        for i in range(1, len(self.lines)):
            h += self.line_step(i)
        return h + self.lines[-1].descent

    def baselines(self, left: float, top: float) -> list[tuple[float, float]]:
        """Per-line baseline origins for a block whose box starts at (left, top)."""
        out = []
        y = top + self.lines[0].ascent
        for i, r in enumerate(self.lines):
            if i:
                y += self.line_step(i)
            if self.align == "left":
                x = left
            elif self.align == "right":
                x = left + self.width - r.width
            else:
                x = left + (self.width - r.width) / 2
            out.append((x, y))
        return out


@dataclass
class Placed:
    kind: str
    owner: str
    block: TextBlock | None
    box: tuple[float, float, float, float] | None
    origins: list[tuple[float, float]] = field(default_factory=list)
    leader: tuple[tuple[float, float], tuple[float, float]] | None = None
    path: list | None = None  # for line labels: (run, pts, start, offset)
    style: dict = field(default_factory=dict)


# Imhof's preference order for point labels: upper right first.
POSITIONS = [("NE", 1, -1), ("SE", 1, 1), ("NW", -1, -1), ("SW", -1, 1), ("E", 1, 0), ("W", -1, 0),
             ("N", 0, -1), ("S", 0, 1)]


def _block_box(ax, ay, gap, dx, dy, w, h):
    diag = 0.72
    if dx and dy:
        left = ax + gap * diag if dx > 0 else ax - gap * diag - w
        top = ay - gap * diag - h if dy < 0 else ay + gap * diag
    elif dx:
        left = ax + gap if dx > 0 else ax - gap - w
        top = ay - h / 2
    else:
        left = ax - w / 2
        top = ay - gap - h if dy < 0 else ay + gap
    return left, top


def place_point(index: Index, owner: str, kind: str, anchor, marker_r: float, block: TextBlock, *,
                hint: str | None = None, leader: bool = False, pad: float = 0.8,
                avoid: set | None = None, max_leader: float = 60.0) -> Placed | None:
    ax, ay = anchor
    w, h = block.width, block.height
    gap = marker_r + 1.6
    order = POSITIONS
    if hint and hint.upper() in {p[0] for p in POSITIONS}:
        order = sorted(POSITIONS, key=lambda p: p[0] != hint.upper())
    for name, dx, dy in order:
        left, top = _block_box(ax, ay, gap, dx, dy, w, h)
        b = (left, top, left + w, top + h)
        cand = box(b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad)
        if not index.inside_frame(b) or index.hits(cand, ignore_owner=owner, kinds=avoid):
            continue
        block.align = "right" if dx < 0 else ("center" if dx == 0 else "left")
        return Placed(kind, owner, block, b, block.baselines(left, top))
    if not leader:
        return None
    # Leader-line positions on rings around the marker.
    for radius in [r for r in (16, 24, 34, 46, 60) if r <= max_leader]:
        for k in range(16):
            ang = -math.pi / 4 + k * math.pi / 8  # start upper-right, sweep
            ex, ey = ax + math.cos(ang) * radius, ay + math.sin(ang) * radius
            dx = 1 if math.cos(ang) > 0.2 else (-1 if math.cos(ang) < -0.2 else 0)
            dy = 1 if math.sin(ang) > 0.2 else (-1 if math.sin(ang) < -0.2 else 0)
            left = ex if dx > 0 else (ex - w if dx < 0 else ex - w / 2)
            top = ey if dy > 0 else (ey - h if dy < 0 else ey - h / 2)
            b = (left, top, left + w, top + h)
            cand = box(b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad)
            if not index.inside_frame(b) or index.hits(cand, ignore_owner=owner, kinds=avoid):
                continue
            # Leader from marker edge to the nearest point of the label box.
            near = shapely.ops.nearest_points(box(*b), shapely.Point(ax, ay))[0]
            vx, vy = near.x - ax, near.y - ay
            dist = math.hypot(vx, vy) or 1
            start = (ax + vx / dist * (marker_r + 0.8), ay + vy / dist * (marker_r + 0.8))
            end = (near.x - vx / dist * 0.8, near.y - vy / dist * 0.8)
            line = LineString([start, end])
            if index.hits(line.buffer(0.5), ignore_owner=owner, kinds={"label", "marker"}):
                continue
            block.align = "right" if dx < 0 else ("center" if dx == 0 else "left")
            return Placed(kind, owner, block, b, block.baselines(left, top), leader=(start, end))
    return None


def commit(index: Index, p: Placed, pad: float = 1.0):
    if p.box is not None:
        b = p.box
        index.add_rect((b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad), "label", p.owner)
    if p.leader is not None:
        index.add(LineString(p.leader).buffer(0.6), "leader", p.owner)
    if p.path is not None:
        run, pts, start, offset = p.path
        for poly in glyph_boxes(run, pts, start, offset, pad=pad):
            index.add(poly, "label", p.owner)


# ---------------------------------------------------------------------------
def interior_candidates(poly, k: int = 12, step: float | None = None):
    """Points inside ``poly`` ordered by distance from its boundary (roomiest
    first), spread out so alternatives differ."""
    if poly.is_empty:
        return []
    x0, y0, x1, y1 = poly.bounds
    step = step or max(4.0, min(x1 - x0, y1 - y0) / 14)
    xs = np.arange(x0 + step / 2, x1, step)
    ys = np.arange(y0 + step / 2, y1, step)
    if len(xs) == 0 or len(ys) == 0:
        return []
    gx, gy = np.meshgrid(xs, ys)
    pts = shapely.points(gx.ravel(), gy.ravel())
    shapely.prepare(poly)
    inside = shapely.contains(poly, pts)
    pts = pts[inside]
    if len(pts) == 0:
        return []
    d = shapely.distance(poly.boundary, pts)
    order = np.argsort(-d)
    chosen = []
    for i in order:
        p = pts[i]
        if all(p.distance(c) > step * 2.5 for c, _ in chosen):
            chosen.append((p, float(d[i])))
        if len(chosen) >= k:
            break
    try:
        pl = shapely.ops.polylabel(poly if poly.geom_type == "Polygon" else max(poly.geoms, key=lambda g: g.area), 0.5)
        chosen.insert(0, (pl, float(poly.boundary.distance(pl))))
    except Exception:
        pass
    return chosen


def place_area(index: Index, owner: str, kind: str, container, blocks: list[TextBlock], *, inset: float = 1.5,
               pad: float = 1.2, avoid: set | None = None) -> Placed | None:
    """Centre one of ``blocks`` (alternatives, best first) inside ``container``."""
    if container is None or container.is_empty:
        return None
    shrunk = container.buffer(-inset)
    if shrunk.is_empty:
        return None
    cands = interior_candidates(shrunk)
    shapely.prepare(shrunk)
    for block in blocks:
        w, h = block.width, block.height
        for pt, room in cands:
            if room * 2 < min(w, h) * 0.5:
                continue
            left, top = pt.x - w / 2, pt.y - h / 2
            b = (left, top, left + w, top + h)
            if not index.inside_frame(b):
                continue
            r = box(*b)
            if not shrunk.contains(r):
                continue
            if index.hits(r.buffer(pad, join_style="mitre"), kinds=avoid):
                continue
            block.align = "center"
            return Placed(kind, owner, block, b, block.baselines(left, top))
    return None


# ---------------------------------------------------------------------------
def glyph_boxes(run: ts.Run, pts, start: float, offset: float, pad: float = 0.6):
    polys = []
    for (gid, gx, gy, adv), (ox, oy, ang) in zip(run.glyphs, ts.glyph_placements(run, pts, start, offset)):
        c, s = math.cos(ang), math.sin(ang)
        # glyph box in its own frame: x 0..adv, y -ascent..descent
        corners = [(-pad, -run.ascent - pad), (adv + pad, -run.ascent - pad), (adv + pad, run.descent + pad),
                   (-pad, run.descent + pad)]
        polys.append(Polygon([(ox + x * c - y * s, oy + x * s + y * c) for x, y in corners]))
    return polys


def _smooth(pts, iterations: int = 3):
    """Chaikin corner cutting, keeping the end points."""
    for _ in range(iterations):
        if len(pts) < 3:
            return pts
        out = [pts[0]]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            out += [(0.75 * x0 + 0.25 * x1, 0.75 * y0 + 0.25 * y1), (0.25 * x0 + 0.75 * x1, 0.25 * y0 + 0.75 * y1)]
        out.append(pts[-1])
        pts = out
    return pts


def place_line(index: Index, owner: str, kind: str, line, run: ts.Run, *, max_bend: float = 0.35,
               avoid: set | None = None) -> Placed | None:
    """Place ``run`` along the gentlest stretch of ``line`` (page coords)."""
    if line is None or line.is_empty:
        return None
    if line.geom_type == "MultiLineString":
        merged = shapely.line_merge(line)
        parts = list(getattr(merged, "geoms", [merged]))
        line = max(parts, key=lambda g: g.length)
    L = line.length
    need = run.width + 6
    if L < need:
        return None
    candidates = []
    n = max(1, int((L - need) / 6))
    for i in range(n + 1):
        s0 = (L - need) / 2 if n == 0 else i * (L - need) / n
        seg = shapely.ops.substring(line, s0, s0 + need)
        coords = list(seg.coords)
        if len(coords) < 2:
            continue
        a, b = coords[0], coords[-1]
        chord = math.hypot(b[0] - a[0], b[1] - a[1])
        if chord < need * 0.85:
            continue  # too curvy
        ang = abs(math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])))
        ang = min(ang, 180 - ang)
        if ang > 55:
            continue  # near-vertical lettering is hard to read
        dev = max(LineString([a, b]).distance(shapely.Point(c)) for c in coords)
        if dev > run.size * max_bend * 2:
            continue
        mid_penalty = abs((s0 + need / 2) - L / 2) / L
        candidates.append((dev / run.size + mid_penalty + ang / 90, coords))
    for _, coords in sorted(candidates, key=lambda c: c[0]):
        # Read left-to-right, on a smoothed baseline (lettering should not
        # follow every wiggle of the river).
        if coords[-1][0] < coords[0][0]:
            coords = coords[::-1]
        pts = _smooth([(float(x), float(y)) for x, y in LineString(coords).simplify(run.size * 0.4).coords])
        offset = run.size * 0.35
        pl = ts.glyph_placements(run, pts, 3, offset)
        turns = [abs((b[2] - a[2] + math.pi) % (2 * math.pi) - math.pi) for a, b in zip(pl, pl[1:])]
        if turns and max(turns) > math.radians(22):
            continue  # letters would crowd on the inside of a bend
        polys = glyph_boxes(run, pts, 3, offset, pad=0.4)
        bad = False
        for p in polys:
            if not index.inside_frame(p.bounds) or index.hits(p, kinds=avoid):
                bad = True
                break
        if bad:
            continue
        return Placed(kind, owner, None, None, path=(run, pts, 3, offset))
    return None
