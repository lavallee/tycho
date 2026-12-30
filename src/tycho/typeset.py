"""Typesetting: HarfBuzz shaping, cairo drawing.

Text is shaped with HarfBuzz (kerning, ligatures, small caps, tracking) and
drawn with cairo ``show_glyphs`` so the PDF keeps real, searchable, embedded
text. Cairo resolves fonts through a private fontconfig that only sees the
bundled ``fonts/`` directory, so the glyph IDs HarfBuzz produces always refer
to the same file cairo draws from.
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FONT_DIR = ROOT / "fonts"


def _install_fontconfig() -> None:
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "tycho"
    cache.mkdir(parents=True, exist_ok=True)
    conf = cache / "fonts.conf"
    body = (
        '<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n'
        f"<fontconfig><dir>{FONT_DIR}</dir><cachedir>{cache / 'fc'}</cachedir></fontconfig>\n"
    )
    if not conf.exists() or conf.read_text() != body:
        conf.write_text(body)
    os.environ["FONTCONFIG_FILE"] = str(conf)


_install_fontconfig()

import cairo  # noqa: E402  (fontconfig must be configured first)
import uharfbuzz as hb  # noqa: E402


@dataclass(frozen=True)
class FontDef:
    file: str
    family: str  # fontconfig family cairo will resolve to ``file``
    slant: int = cairo.FONT_SLANT_NORMAL


FONTS: dict[str, FontDef] = {
    # Caption optical size: sturdy at 5.5-9 pt, built for small labels.
    "label": FontDef("SourceSerif4Caption-Regular.ttf", "Source Serif 4 Caption"),
    "label-italic": FontDef("SourceSerif4Caption-It.ttf", "Source Serif 4 Caption", cairo.FONT_SLANT_ITALIC),
    "label-bold": FontDef("SourceSerif4Caption-Semibold.ttf", "Source Serif 4 Caption Semibold"),
    "label-bold-italic": FontDef("SourceSerif4Caption-SemiboldIt.ttf", "Source Serif 4 Caption Semibold",
                                 cairo.FONT_SLANT_ITALIC),
    # Small text: captions and running notes at 8-11 pt.
    "text": FontDef("SourceSerif4SmText-Regular.ttf", "Source Serif 4 SmText"),
    "text-italic": FontDef("SourceSerif4SmText-It.ttf", "Source Serif 4 SmText", cairo.FONT_SLANT_ITALIC),
    "text-bold": FontDef("SourceSerif4SmText-Semibold.ttf", "Source Serif 4 SmText Semibold"),
    # Display: titles.
    "display": FontDef("SourceSerif4Display-Regular.ttf", "Source Serif 4 Display"),
    "display-italic": FontDef("SourceSerif4Display-It.ttf", "Source Serif 4 Display", cairo.FONT_SLANT_ITALIC),
    "display-bold": FontDef("SourceSerif4Display-Semibold.ttf", "Source Serif 4 Display Semibold"),
    # Sans: modern context (present-day places, administrative names, furniture).
    "sans": FontDef("SourceSans3-Regular.ttf", "Source Sans 3"),
    "sans-italic": FontDef("SourceSans3-It.ttf", "Source Sans 3", cairo.FONT_SLANT_ITALIC),
    "sans-bold": FontDef("SourceSans3-Semibold.ttf", "Source Sans 3 Semibold"),
}


@lru_cache(maxsize=None)
def _hb_font(key: str):
    fd = FONTS[key]
    blob = hb.Blob.from_file_path(str(FONT_DIR / fd.file))
    face = hb.Face(blob)
    font = hb.Font(face)
    upem = face.upem
    ext = font.get_font_extents("ltr")
    return font, upem, ext.ascender / upem, -ext.descender / upem


@lru_cache(maxsize=None)
def _cairo_face(key: str):
    fd = FONTS[key]
    return cairo.ToyFontFace(fd.family, fd.slant, cairo.FONT_WEIGHT_NORMAL)


@dataclass
class Run:
    """A shaped line of text. Glyph positions are in points, origin at the
    left end of the baseline."""

    text: str
    font: str
    size: float
    glyphs: list[tuple[int, float, float, float]]  # (gid, x, y, advance)
    width: float
    ascent: float  # cap-ish height above baseline used for layout boxes
    descent: float

    @property
    def height(self) -> float:
        return self.ascent + self.descent


def shape(text: str, font: str, size: float, *, tracking: float = 0.0, smallcaps: bool = False,
          features: dict | None = None) -> Run:
    """Shape ``text``. ``tracking`` is in thousandths of an em, added between
    glyphs (not after the last one)."""
    hbfont, upem, asc, desc = _hb_font(font)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    feats = {"kern": True, "liga": True, "onum": False}
    if smallcaps:
        feats["smcp"] = True
    feats.update(features or {})
    hb.shape(hbfont, buf, feats)
    k = size / upem
    track = tracking / 1000.0 * size
    x = 0.0
    glyphs = []
    n = len(buf.glyph_infos)
    for i, (info, pos) in enumerate(zip(buf.glyph_infos, buf.glyph_positions)):
        adv = pos.x_advance * k + (track if i < n - 1 else 0.0)
        glyphs.append((info.codepoint, x + pos.x_offset * k, -pos.y_offset * k, adv))
        x += adv
    # Layout box: use ~cap height for all-caps/small caps, ascender otherwise.
    has_lower = any(c.islower() for c in text) and not smallcaps
    ascent = size * (asc if has_lower else 0.70)
    descent = size * (desc * 0.85 if any(c in "gjpqyQ,;" for c in text) else 0.06)
    return Run(text, font, size, glyphs, x, ascent, descent)


def _set_font(ctx: cairo.Context, run: Run) -> None:
    ctx.set_font_face(_cairo_face(run.font))
    ctx.set_font_size(run.size)


def _cairo_glyphs(run: Run, x: float, y: float) -> list[cairo.Glyph]:
    return [cairo.Glyph(g, x + gx, y + gy) for g, gx, gy, _ in run.glyphs]


def draw(ctx: cairo.Context, run: Run, x: float, y: float, color, *, halo=None, halo_width: float = 1.6,
         alpha: float = 1.0) -> None:
    """Draw a run with its baseline origin at (x, y)."""
    _set_font(ctx, run)
    glyphs = _cairo_glyphs(run, x, y)
    if halo is not None and halo_width > 0:
        ctx.save()
        ctx.new_path()
        ctx.glyph_path(glyphs)
        ctx.set_source_rgba(*halo[:3], halo[3] if len(halo) > 3 else 1.0)
        ctx.set_line_width(halo_width)
        ctx.set_line_join(cairo.LINE_JOIN_ROUND)
        ctx.stroke()
        ctx.restore()
    ctx.set_source_rgba(*color[:3], alpha)
    ctx.show_glyphs(glyphs)


def draw_on_path(ctx: cairo.Context, run: Run, pts: list[tuple[float, float]], start: float, color, *,
                 halo=None, halo_width: float = 1.4, offset: float = 0.0) -> list:
    """Draw ``run`` along a polyline (page coordinates) starting ``start``
    points along it. ``offset`` shifts the baseline perpendicular to the path
    (positive = to the left of travel, i.e. above a left-to-right line).
    Returns the per-glyph placements (cx, cy, angle) for the caller."""
    placements = glyph_placements(run, pts, start, offset)
    _set_font(ctx, run)
    for pass_halo in ([True, False] if halo is not None else [False]):
        for (gid, gx, gy, adv), (px, py, ang) in zip(run.glyphs, placements):
            ctx.save()
            ctx.translate(px, py)
            ctx.rotate(ang)
            g = [cairo.Glyph(gid, 0.0, gy)]
            if pass_halo:
                ctx.new_path()
                ctx.glyph_path(g)
                ctx.set_source_rgba(*halo[:3], halo[3] if len(halo) > 3 else 1.0)
                ctx.set_line_width(halo_width)
                ctx.set_line_join(cairo.LINE_JOIN_ROUND)
                ctx.stroke()
            else:
                ctx.set_source_rgb(*color[:3])
                ctx.show_glyphs(g)
            ctx.restore()
    return placements


def _cumlen(pts):
    d = [0.0]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        d.append(d[-1] + math.hypot(x1 - x0, y1 - y0))
    return d


def point_at(pts, cum, s):
    """Position and tangent angle ``s`` points along the polyline."""
    s = max(0.0, min(s, cum[-1]))
    for i in range(1, len(cum)):
        if cum[i] >= s:
            seg = cum[i] - cum[i - 1] or 1e-9
            t = (s - cum[i - 1]) / seg
            (x0, y0), (x1, y1) = pts[i - 1], pts[i]
            return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, math.atan2(y1 - y0, x1 - x0)
    (x0, y0), (x1, y1) = pts[-2], pts[-1]
    return x1, y1, math.atan2(y1 - y0, x1 - x0)


def glyph_placements(run: Run, pts, start: float, offset: float = 0.0):
    cum = _cumlen(pts)
    out = []
    for gid, gx, gy, adv in run.glyphs:
        mid = start + gx + adv / 2
        cx, cy, ang = point_at(pts, cum, mid)
        # Smooth the angle over the glyph's own width to avoid kinks.
        ax, ay, _ = point_at(pts, cum, mid - adv / 2)
        bx, by, _ = point_at(pts, cum, mid + adv / 2)
        if (ax, ay) != (bx, by):
            ang = math.atan2(by - ay, bx - ax)
        # Glyph origin is its left baseline end; step back half an advance.
        ox = cx - math.cos(ang) * adv / 2 + math.sin(ang) * offset
        oy = cy - math.sin(ang) * adv / 2 - math.cos(ang) * offset
        out.append((ox, oy, ang))
    return out


def wrap(text: str, font: str, size: float, width: float, **kw) -> list[Run]:
    """Greedy line breaking on shaped word widths."""
    lines: list[Run] = []
    for para in text.split("\n"):
        words = para.split()
        cur: list[str] = []
        for w in words:
            trial = " ".join(cur + [w])
            if cur and shape(trial, font, size, **kw).width > width:
                lines.append(shape(" ".join(cur), font, size, **kw))
                cur = [w]
            else:
                cur.append(w)
        if cur:
            lines.append(shape(" ".join(cur), font, size, **kw))
    return lines
