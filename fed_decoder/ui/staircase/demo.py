"""Demo page for the Rate Staircase overlays (used only by tests/e2e/staircase_overlays.js).

Run from the repo root:  streamlit run fed_decoder/ui/staircase/demo.py --server.port 8599
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from fed_decoder.data import store  # noqa: E402
from fed_decoder.ui import components as ui  # noqa: E402
from fed_decoder.ui.staircase import staircase  # noqa: E402
from fed_decoder.ui.theme import CSS  # noqa: E402

st.set_page_config(page_title="Staircase demo", layout="wide")
st.markdown(CSS, unsafe_allow_html=True)


@st.cache_data(show_spinner=False)
def stair_data() -> list[dict]:  # same logic as app.py's stair_data()
    m = store.ground_truth()[["meeting_date", "direction", "change_bps", "target_low", "target_high"]]
    return [{"d": r.meeting_date.strftime("%Y-%m-%d"), "lo": float(r.target_low), "hi": float(r.target_high), "c": int(r.change_bps),
             "lab": f"{ui.short_move(r.direction, r.change_bps)} · {ui.fmt_range(r.target_low, r.target_high)}"}
            for r in m.itertuples()]


@st.cache_data(show_spinner=False)
def ghost_paths() -> list[dict]:
    """SEP median fed funds paths: Dec 2021 emphasized, neighbouring SEP meetings faint."""
    sep = pd.read_parquet(ROOT / "data" / "sep_vintages.parquet")
    out = []
    for asof, emph in [("2021-09-23", False), ("2021-12-16", True), ("2022-03-17", False), ("2022-06-16", False), ("2022-09-22", False)]:
        g = sep[sep["asof"] == pd.Timestamp(asof)].sort_values("year")
        out.append({"label": f"{pd.Timestamp(asof):%b %Y}", "emphasis": emph,
                    "points": [{"d": f"{int(y)}-12-31", "v": float(v)} for y, v in zip(g["year"], g["median"])]})
    return out


M = stair_data()
today = date.today()


def show(name: str, v) -> None:
    st.markdown(f'<div class="mono" data-sel="{name}">sel-{name}: {json.dumps(v)}</div>', unsafe_allow_html=True)


v1 = staircase(M, M[-1]["d"], today, key="demo_plain")
show("plain", v1)

v2 = staircase(M, None, today, key="demo_bands",
               bands=[{"start": "2009-03-18", "end": "2011-08-09", "label": "“extended period”"},
                      {"start": "2021-04-28", "end": "2021-11-03", "label": "“transitory”"}],
               view={"start": "2008-01-01", "end": "2022-12-31"},
               legend="▒ the statement’s promise words")
show("bands", v2)

v3 = staircase(M, None, today, key="demo_ghosts", ghosts=ghost_paths(),
               view={"start": "2020-01-01", "end": "2025-12-31"},
               legend="- - what the Fed projected")
show("ghosts", v3)
