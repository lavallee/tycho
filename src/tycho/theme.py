"""Themes: every colour, stroke and type decision in one place.

Widths and sizes are in points at final print size. Hairlines never go under
0.25 pt and labels never under 5.5 pt so they survive offset and laser print.
Status is encoded by symbol form (filled / hollow / dashed), never colour alone,
so a map still reads in greyscale.
"""
from __future__ import annotations

from copy import deepcopy


def hexrgb(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


HEIRLOOM = {
    "name": "heirloom",
    "paper": "#fbf8f2",
    "water": "#dbe5e7",
    "water_ripple": "#9fb6bd",
    "land": "#f2ede1",
    "land_outside": "#ece6d8",
    "coast": "#7f9599",
    "coast_width": 0.4,
    "lake_stroke": "#93a8ad",
    "river": "#8fb0bd",
    "river_width": [0.9, 0.7, 0.55, 0.45, 0.35],  # by importance rank
    "state_line": "#b2a48c",
    "state_width": 0.35,
    "state_dash": [2.2, 1.4],
    "country_line": "#857660",
    "country_width": 0.55,
    "country_dash": [4.0, 1.4, 0.8, 1.4],
    "country_ribbon": "#e4d8c3",
    "country_ribbon_width": 2.6,
    "graticule": "#c9d3d4",
    "graticule_width": 0.25,
    "frame": "#3b3a36",
    "frame_width": 0.6,
    "ink": "#2a2723",
    "muted": "#6e685e",
    "area_text": "#978b77",
    "water_text": "#4f7385",
    "region_text": "#8a7a62",
    "accent": "#962d1f",  # oxblood: the family's places
    "accent_soft": "#e9d3c4",
    "highlight_fill": "#eadcc3",
    "highlight_line": "#962d1f",
    "journey": "#962d1f",
    "context_dot": "#7d776c",
    "halo": "#fbf8f2",
    "dim_alpha": 0.4,
    "relief_shadow": "#4a4136",
    "relief_shadow_alpha": 0.34,
    "relief_light": "#fffdf6",
    "relief_light_alpha": 0.45,
    "ripples": [(1.2, 0.55), (2.6, 0.35), (4.3, 0.2)],  # (distance pt, alpha)
    # Press values (C, M, Y, K %) for `-f cmyk`. Type is black-plate only; paper is the stock.
    # Colours not listed are converted by ICC profile.
    "cmyk": {
        "paper": (0, 0, 0, 0),
        "ink": (0, 0, 0, 88),
        "muted": (0, 0, 0, 62),
        "frame": (0, 0, 0, 82),
        "context_dot": (0, 0, 0, 55),
        "accent": (12, 90, 95, 38),
        "water_text": (62, 25, 15, 28),
    },
    "fonts": {
        "title": ("display-bold", 20.0),
        "subtitle": ("display-italic", 11.0),
        "caption": ("text", 8.6),
        "credit": ("sans", 6.0),
        "legend": ("sans", 7.0),
        "poi": ("label-bold", 8.6),
        "poi_secondary": ("label", 7.6),
        "poi_note": ("label-italic", 6.6),
        "place": ("sans", 6.6),
        "place_major": ("sans-bold", 7.2),
        "country": ("sans", 9.0),
        "state": ("sans", 6.8),
        "marine": ("label-italic", 8.0),
        "lake": ("label-italic", 6.6),
        "river": ("label-italic", 6.4),
        "region": ("label-italic", 7.0),
        "tick": ("sans", 5.6),
    },
}

ARCHIVE = deepcopy(HEIRLOOM)
ARCHIVE.update({
    # Near-monochrome: for laser printers and photocopied research binders.
    "name": "archive",
    "paper": "#ffffff",
    "water": "#e9eef0",
    "land": "#ffffff",
    "land_outside": "#f3f3f1",
    "accent": "#1f1f1f",
    "accent_soft": "#dddddd",
    "highlight_fill": "#ececea",
    "highlight_line": "#1f1f1f",
    "journey": "#1f1f1f",
    "halo": "#ffffff",
    "country_ribbon": "#ebebeb",
})
ARCHIVE["cmyk"] = {**HEIRLOOM["cmyk"], "accent": (0, 0, 0, 92)}

THEMES = {"heirloom": HEIRLOOM, "archive": ARCHIVE}


def get_theme(name: str, overrides: dict | None = None) -> dict:
    t = deepcopy(THEMES[name])
    for k, v in (overrides or {}).items():
        if k == "fonts":
            t["fonts"].update(v)
        else:
            t[k] = v
    return t
