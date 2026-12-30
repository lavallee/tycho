"""CMYK print PDFs.

cairo writes RGB. For a printer, ``tycho render -f cmyk`` writes
``<id>.cmyk.pdf`` in two steps:

1. Colours the theme names in its ``cmyk`` table are rewritten to exact
   process values in the content streams: type in ``ink`` and ``muted`` becomes
   black-plate only (small type printed from four plates blurs when the plates
   are out of register), and ``paper`` becomes no ink at all (the paper is the
   stock).
2. Ghostscript converts every remaining RGB colour and image to DeviceCMYK
   through its default ICC profiles. Vectors and embedded fonts are kept.

The result is checked by ripping it back to CMYK pixels: the maximum total ink
(TAC) and the plates used by type are written to the audit. This is a CMYK
press file, not a validated PDF/X: a printer may still ask for their own output
intent profile.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from .theme import hexrgb

TAC_LIMIT = 300.0  # % total area coverage; coated stock commonly allows 300-340
_OP = re.compile(rb"(?<![\d.])(\d*\.?\d+) (\d*\.?\d+) (\d*\.?\d+) (rg|RG)\b")


def available() -> bool:
    return bool(shutil.which("gs") and shutil.which("qpdf") and shutil.which("fix-qdf"))


def _rewrite(qdf: bytes, table: dict[tuple, tuple]) -> tuple[bytes, dict]:
    hits: dict[str, int] = {}
    keys = list(table)

    def sub(m):
        rgb = tuple(float(m.group(i)) for i in (1, 2, 3))
        for k in keys:
            if all(abs(a - b) < 0.6 / 255 for a, b in zip(rgb, k)):
                c, mm, y, kk = table[k][1]
                hits[table[k][0]] = hits.get(table[k][0], 0) + 1
                op = b"k" if m.group(4) == b"rg" else b"K"
                return b"%.4g %.4g %.4g %.4g " % (c / 100, mm / 100, y / 100, kk / 100) + op
        return m.group(0)

    return _OP.sub(sub, qdf), hits


def to_cmyk(src: Path, dst: Path, theme: dict) -> dict:
    if not available():
        raise RuntimeError("CMYK output needs ghostscript (gs) and qpdf (with fix-qdf) on PATH")
    table = {hexrgb(theme[name]): (name, cmyk) for name, cmyk in (theme.get("cmyk") or {}).items()
             if isinstance(theme.get(name), str)}
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        subprocess.run(["qpdf", "--qdf", "--object-streams=disable", str(src), str(td / "a.qdf")], check=True)
        body, hits = _rewrite((td / "a.qdf").read_bytes(), table)
        (td / "b.qdf").write_bytes(body)
        with open(td / "c.pdf", "wb") as out:
            subprocess.run(["fix-qdf", str(td / "b.qdf")], check=True, stdout=out)
        subprocess.run(["gs", "-q", "-dBATCH", "-dNOPAUSE", "-dSAFER", "-sDEVICE=pdfwrite",
                        "-dCompatibilityLevel=1.6", "-sColorConversionStrategy=CMYK",
                        "-dProcessColorModel=/DeviceCMYK", "-dAutoRotatePages=/None",
                        "-dEmbedAllFonts=true", "-dSubsetFonts=true",
                        f"-sOutputFile={dst}", str(td / "c.pdf")], check=True)
    return {"file": str(dst), "theme_colours_mapped": hits, **check(dst)}


def check(pdf: Path, dpi: int = 100) -> dict:
    """Rip to CMYK and measure: max total ink, and whether near-black type is K only."""
    import tifffile

    with tempfile.TemporaryDirectory() as td:
        tif = Path(td) / "p.tif"
        subprocess.run(["gs", "-q", "-dBATCH", "-dNOPAUSE", "-dSAFER", "-sDEVICE=tiff32nc", f"-r{dpi}",
                        "-dFirstPage=1", "-dLastPage=1", f"-sOutputFile={tif}", str(pdf)], check=True)
        a = tifffile.imread(tif).astype(np.float32) / 255 * 100
    tac = a.sum(axis=2)
    dark = a[..., 3] > 60  # heavy black: type and frame lines
    cmy_under_black = float(np.percentile(a[dark][:, :3].sum(axis=1), 95)) if dark.any() else 0.0
    return {"tac_max": round(float(tac.max()), 1), "tac_p999": round(float(np.percentile(tac, 99.9)), 1),
            "tac_limit": TAC_LIMIT, "tac_ok": bool(tac.max() <= TAC_LIMIT),
            "black_type_cmy_p95": round(cmy_under_black, 1),
            "unprinted_fraction": round(float((tac < 0.5).mean()), 3)}
