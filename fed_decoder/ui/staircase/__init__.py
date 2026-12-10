"""The Rate Staircase: a small custom Streamlit component (plain HTML/SVG/JS, no build).

Hikes are red up-steps, cuts blue down-steps, holds flat gray runs. Click, drag or use
the arrow keys to choose a meeting; presets zoom to well-known periods. Returns
{"date": "YYYY-MM-DD", "n": counter} when the reader commits a selection.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import streamlit.components.v1 as components

_component = components.declare_component("staircase", path=str(Path(__file__).parent))


def presets(today: date) -> list[dict]:
    return [
        {"label": "2000s", "start": "2000-01-01", "end": "2009-12-31"},
        {"label": "2008", "start": "2007-06-01", "end": "2009-12-31"},
        {"label": "2020", "start": "2019-06-01", "end": "2021-12-31"},
        {"label": "2022 hikes", "start": "2021-12-01", "end": "2023-12-31"},
        {"label": "Now", "start": (today - timedelta(days=int(3 * 365.25))).isoformat(), "end": today.isoformat()},
    ]


def staircase(meetings: list[dict], selected: str | None, today: date, key: str = "staircase",
              bands: list[dict] | None = None, ghosts: list[dict] | None = None,
              view: dict | None = None, legend: str | None = None):
    """meetings: [{d, lo, hi, c, lab}] sorted by date. Returns the committed selection or None.

    Optional overlays (all default to none, so existing callers are unchanged):
    - bands:  [{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD", "label": str}], drawn as translucent ink
      stretches behind the line (a band ending at the last meeting runs on to today).
    - ghosts: [{"label": str, "points": [{"d": "YYYY-MM-DD", "v": float}, ...], "emphasis": bool}],
      drawn as dashed ink paths (projections); the x axis stretches up to 4 years to show them.
    - view:   {"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}; applied whenever it changes (no preset lit).
    - legend: short text (6 words at most) shown in the top bar in place of the "Drag or ← →" hint.
    """
    return _component(meetings=meetings, selected=selected, presets=presets(today), default_preset="Now",
                      today=today.isoformat(), bands=bands or [], ghosts=ghosts or [], view=view or None,
                      legend=legend or None, key=key, default=None)
