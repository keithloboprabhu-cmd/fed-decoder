"""SAID VS DID: two scorecards computed exactly from local data. No prose generation.

A. The Fed's dot plot versus reality
   * A projection is the SEP median participant's projection of the federal funds
     rate at the END of calendar year Y (data/sep_vintages.parquet). The SEP
     projects the midpoint of the target range, so it is comparable to the
     midpoint of the range.
   * Realized value for year Y = (DFEDTARU + DFEDTARL) / 2 on Dec 31 of Y, or the
     last observation on or before Dec 31 if that day is absent. A year has a
     realized value only if the series reaches Dec 31 of that year; otherwise
     realized is None (never filled with the latest value).
   * error = actual - projected, in percentage points. POSITIVE means rates
     ended HIGHER than the Fed projected; negative means LOWER.
   * horizon = target year - year of the vintage (0 = same year, 1 = next year...).
   * Within-tolerance = |error| <= 0.25 points. SEP medians are rounded to 0.1
     and midpoints move in 0.125 steps, so a perfect call can still show a small error.

   Data oddities handled explicitly (see data_notes()):
   * The parquet is a per-meeting grid of vintage dates, not only the four real
     SEP dates a year. Most dates just repeat the previous SEP. A vintage is
     counted as a real publication if (a) its projections differ from the
     previous vintage's (a changed median for a shared year, or a newly added
     year), or (b) it is the first vintage in a Mar/Jun/Sep/Dec month (the SEP
     cycle) and that month is not in SEP_SKIPPED. (b) keeps real SEPs whose
     numbers happened to equal the previous ones (e.g. Dec 2020, Mar 2021).
     SEP_SKIPPED = Mar 2020: the Fed cancelled that SEP (outside knowledge, not
     derivable from the file); its three March 2020 vintage dates only repeat
     Dec 2019. Repeats are dropped and listed in data_notes().
   * After a year ends, vintages still carry a row for that finished year (a
     stale value, not a projection). Those rows are excluded everywhere.
   * A vintage is "published on or before a meeting" if asof <= meeting + 1 day,
     because vintage dates are the day after the meeting (same rule as
     forecast.sep_median_for).

B. This app's forecast record (data/forecast_backtest.parquet, walk-forward and
   out of sample; produced by forecast.backtest, only consumed here)
   * hit = the model's top pick equals what happened. Baseline always says hold.
   * Brier = mean over forecasts of sum over the 3 classes of (p - outcome)^2,
     range 0 (perfect) to 2. The baseline is probability 1 on hold.
   * Only forecasts with a known outcome are "resolved"; the open one is separate.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Any

import numpy as np
import pandas as pd

from fed_decoder import config
from fed_decoder.analysis import forecast as fc
from fed_decoder.data import store

SEP_PATH = config.DATA_DIR / "sep_vintages.parquet"
WITHIN = 0.25
SEP_SKIPPED = {(2020, 3)}
CLASSES = ["cut", "hold", "hike"]
SCOPES = ("all", "december")
CALIBRATION_EDGES = [0.0, 0.5, 0.7, 0.9, 1.0001]


# ----------------------------------------------------------------- A: loading
@lru_cache(maxsize=1)
def _raw_sep() -> pd.DataFrame:
    df = pd.read_parquet(SEP_PATH)
    df["asof"] = pd.to_datetime(df["asof"])
    return df.sort_values(["asof", "year"]).reset_index(drop=True)


@lru_cache(maxsize=1)
def _mid_series() -> pd.Series:
    u, lo = store.series("DFEDTARU"), store.series("DFEDTARL")
    return ((u + lo) / 2).dropna().sort_index()


def _label(ts: pd.Timestamp) -> str:
    return ts.strftime("%b %Y")


def _realized(year: int) -> float | None:
    """Midpoint on Dec 31 of `year` (last obs on or before), None if year not over in the data."""
    mid = _mid_series()
    end = pd.Timestamp(year=year, month=12, day=31)
    if mid.empty or mid.index.max() < end:
        return None
    sub = mid[mid.index <= end]
    return float(sub.iloc[-1]) if len(sub) else None


def _mid_at(ts: pd.Timestamp) -> float | None:
    sub = _mid_series()[lambda s: s.index <= ts]
    return float(sub.iloc[-1]) if len(sub) else None


@lru_cache(maxsize=1)
def _vintages() -> tuple[dict, ...]:
    """All vintage dates with flags: stale rows removed, `publication` marks real changes."""
    raw = _raw_sep()
    out: list[dict] = []
    prev: dict[int, float] | None = None
    seen_months: set[tuple[int, int]] = set()
    for asof, g in raw.groupby("asof"):
        stale = g[g["year"] < asof.year]
        live = g[g["year"] >= asof.year]
        cur = {int(y): float(m) for y, m in zip(live["year"], live["median"])}
        if prev is None:
            changed = True
        else:
            changed = any(cur[y] != prev[y] for y in cur if y in prev) or any(y not in prev for y in cur)
        ym = (asof.year, asof.month)
        if not changed and asof.month in (3, 6, 9, 12) and ym not in seen_months and ym not in SEP_SKIPPED:
            changed = True
        seen_months.add(ym)
        out.append({"asof": asof, "points": cur, "n_stale": int(len(stale)), "publication": changed})
        prev = cur
    return tuple(out)


def _publications() -> list[dict]:
    return [v for v in _vintages() if v["publication"]]


def _select(scope: str) -> list[dict]:
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}")
    pubs = _publications()
    return [v for v in pubs if scope == "all" or v["asof"].month == 12]


def _point(vint_asof: pd.Timestamp, year: int, projected: float) -> dict[str, Any]:
    actual = _realized(year)
    err_raw = None if actual is None else actual - projected
    return {
        "year": year,
        "d": f"{year}-12-31",
        "projected": round(projected, 3),
        "actual": None if actual is None else round(actual, 4),
        "error": None if err_raw is None else round(err_raw, 3),
        "error_raw": err_raw,
        "actual_raw": actual,
        "projected_raw": projected,
        "horizon": year - vint_asof.year,
    }


def _vint_dict(v: dict) -> dict[str, Any]:
    return {
        "asof": v["asof"].date().isoformat(),
        "label": _label(v["asof"]),
        "points": [_point(v["asof"], y, m) for y, m in sorted(v["points"].items())],
    }


# ------------------------------------------------------------------ A: public
def dot_vintages(publications_only: bool = True) -> list[dict]:
    """One item per SEP vintage, sorted. By default only real publications (see module doc);
    publications_only=False returns every vintage date in the file."""
    src = _publications() if publications_only else list(_vintages())
    return [_vint_dict(v) for v in src]


def dot_errors(scope: str = "all") -> dict:
    """Projection accuracy by horizon.

    scope='all' (default): every real SEP publication (about four a year), so
    horizon-0 numbers include later-in-year SEPs that are mostly a read of the
    current rate. scope='december': only December SEPs, one per year, equal
    weight per year. Only resolved projections are scored; `n_unresolved` counts
    the rest. `no_change_mae` is the error of the naive rule 'rates stay where
    they were on the vintage date', for the same projections.
    """
    rows = []
    unresolved = 0
    for v in _select(scope):
        lab = _label(v["asof"])
        for y, m in sorted(v["points"].items()):
            p = _point(v["asof"], y, m)
            if p["actual_raw"] is None:
                unresolved += 1
                continue
            base = _mid_at(v["asof"])
            rows.append({**p, "vintage": lab, "asof": v["asof"].date().isoformat(),
                         "naive_err": abs(p["actual_raw"] - base) if base is not None else np.nan})
    df = pd.DataFrame(rows)
    horizons: dict[int, dict] = {}
    for h, g in df.groupby("horizon"):
        ae = g["error_raw"].abs()
        w = g.loc[ae.idxmax()]
        horizons[int(h)] = {
            "n": int(len(g)),
            "mean_abs_error": round(float(ae.mean()), 3),
            "mean_signed_error": round(float(g["error_raw"].mean()), 3),
            "share_within_0_25": round(float((ae <= WITHIN + 1e-9).mean()), 3),
            "no_change_mae": round(float(g["naive_err"].mean()), 3),
            "worst_miss": {
                "vintage": w["vintage"], "asof": w["asof"], "year": int(w["year"]),
                "projected": float(w["projected"]), "actual": float(w["actual"]), "error": float(w["error"]),
            },
            "raw": {
                "mean_abs_error": float(ae.mean()),
                "mean_signed_error": float(g["error_raw"].mean()),
                "share_within_0_25": float((ae <= WITHIN + 1e-9).mean()),
            },
        }
    return {
        "scope": scope,
        "error_definition": "error = actual - projected, percentage points; positive = rates ended higher than projected",
        "horizon_definition": "target year minus vintage year",
        "horizons": horizons,
        "n_scored": int(len(df)),
        "n_unresolved": unresolved,
    }


def data_notes() -> dict:
    vs = _vintages()
    drop = [v for v in vs if not v["publication"]]
    return {
        "n_vintage_dates": len(vs),
        "n_publications": len(vs) - len(drop),
        "n_repeat_vintages_dropped": len(drop),
        "repeat_vintage_dates": [v["asof"].date().isoformat() for v in drop],
        "n_stale_rows_excluded": int(sum(v["n_stale"] for v in vs)),
        "n_rows_total": int(len(_raw_sep())),
        "last_realized_date": _mid_series().index.max().date().isoformat(),
        "duplicate_asof_year_rows": int(_raw_sep().duplicated(["asof", "year"]).sum()),
    }


def _vintage_for(meeting_date, *, pubs: list[dict] | None = None) -> int | None:
    """Index into publications of the latest one published on/before the meeting (+1 day rule)."""
    pubs = pubs if pubs is not None else _publications()
    cutoff = pd.Timestamp(meeting_date) + pd.Timedelta(days=1)
    idx = [i for i, v in enumerate(pubs) if v["asof"] <= cutoff]
    return idx[-1] if idx else None


def dot_story(meeting_date) -> dict:
    """Card for one meeting: latest SEP at the time and one structured fact (no prose)."""
    pubs = _publications()
    i = _vintage_for(meeting_date, pubs=pubs)
    md = pd.Timestamp(meeting_date).date().isoformat()
    if i is None:
        return {"meeting_date": md, "vintage": None, "points": [], "fact": None}
    v = _vint_dict(pubs[i])
    vy = pubs[i]["asof"].year
    pts = v["points"]
    target = next((p for p in pts if p["year"] == vy + 1), None)
    resolved = [p for p in pts if p["actual"] is not None]
    if target is not None and target["actual"] is not None:
        pick, nxt = target, True
    elif resolved:
        pick, nxt = min(resolved, key=lambda p: (abs(p["year"] - (vy + 1)), p["year"])), False
    else:
        pick, nxt = target or (pts[0] if pts else None), target is not None
    fact = None
    if pick is not None:
        fact = {
            "vintage_label": v["label"], "vintage_asof": v["asof"], "year": pick["year"],
            "horizon": pick["horizon"], "projected": pick["projected"], "actual": pick["actual"],
            "error": pick["error"], "pending": pick["actual"] is None, "is_next_year": nxt,
        }
    return {"meeting_date": md, "vintage": {"asof": v["asof"], "label": v["label"]}, "points": pts, "fact": fact}


def ghosts_for(meeting_date, n_neighbors: int = 4) -> list[dict]:
    """Chart overlay: the meeting's vintage (emphasis=True) and the n previous publications, oldest first."""
    pubs = _publications()
    i = _vintage_for(meeting_date, pubs=pubs)
    if i is None:
        return []
    out = []
    for j in range(max(0, i - n_neighbors), i + 1):
        d = _vint_dict(pubs[j])
        out.append({
            "label": d["label"],
            "points": [{"d": p["d"], "v": p["projected"]} for p in d["points"]],
            "emphasis": j == i,
        })
    return out


# ------------------------------------------------------------------ B: forecast
@lru_cache(maxsize=1)
def _bt() -> pd.DataFrame:
    df = pd.read_parquet(fc.BACKTEST_PATH)
    df["asof"] = pd.to_datetime(df["asof"])
    df["target_meeting"] = pd.to_datetime(df["target_meeting"])
    return df.sort_values("asof").reset_index(drop=True)


def _resolved() -> pd.DataFrame:
    return _bt().dropna(subset=["actual"]).reset_index(drop=True)


def _probs(df: pd.DataFrame) -> np.ndarray:
    return df[["p_cut", "p_hold", "p_hike"]].to_numpy(float)


def _onehot(actual: pd.Series) -> np.ndarray:
    return np.stack([(actual == c).to_numpy(float) for c in CLASSES], axis=1)


def _r(x: float | None, n: int = 3) -> float | None:
    return None if x is None or pd.isna(x) else round(float(x), n)


def _row_dict(r: pd.Series) -> dict:
    p = {"cut": float(r["p_cut"]), "hold": float(r["p_hold"]), "hike": float(r["p_hike"])}
    out = {
        "asof": r["asof"].date().isoformat(),
        "target_meeting": None if pd.isna(r["target_meeting"]) else r["target_meeting"].date().isoformat(),
        "p_cut": round(p["cut"], 3), "p_hold": round(p["hold"], 3), "p_hike": round(p["hike"], 3),
        "probs_raw": p,
        "pick": r["pred"],
        "pick_probability": round(p[r["pred"]], 3),
        "baseline": r["baseline"],
    }
    if isinstance(r["actual"], str):
        out.update(actual=r["actual"], hit=bool(r["pred"] == r["actual"]),
                   baseline_hit=bool(r["baseline"] == r["actual"]), p_actual=round(p[r["actual"]], 3))
    else:
        out.update(actual=None, hit=None, baseline_hit=None, p_actual=None)
    return out


def forecast_record(n_misses: int = 10, edges: list[float] | None = None) -> dict:
    """Scorecard of the model's resolved forecasts (see module doc for definitions)."""
    df = _resolved()
    hit = (df["pred"] == df["actual"]).to_numpy()
    bhit = (df["baseline"] == df["actual"]).to_numpy()
    oh = _onehot(df["actual"])
    brier_m = float(((_probs(df) - oh) ** 2).sum(axis=1).mean())
    base_p = np.tile([0.0, 1.0, 0.0], (len(df), 1))
    brier_b = float(((base_p - oh) ** 2).sum(axis=1).mean())
    moved = (df["actual"] != "hold").to_numpy()

    def rate(mask: np.ndarray, h: np.ndarray) -> dict:
        n = int(mask.sum())
        return {"n": n, "hits": int(h[mask].sum()), "rate": _r(h[mask].mean()) if n else None}

    conf = _probs(df)[np.arange(len(df)), [CLASSES.index(p) for p in df["pred"]]]
    e = edges or CALIBRATION_EDGES
    cal = []
    for lo, hi in zip(e[:-1], e[1:]):
        m = (conf >= lo) & (conf < hi)
        if m.any():
            cal.append({"bin": f"{lo:.0%}-{min(hi, 1.0):.0%}", "lo": lo, "hi": min(hi, 1.0), "n": int(m.sum()),
                        "avg_stated": _r(conf[m].mean()), "observed": _r(hit[m].mean())})
        else:
            cal.append({"bin": f"{lo:.0%}-{min(hi, 1.0):.0%}", "lo": lo, "hi": min(hi, 1.0), "n": 0,
                        "avg_stated": None, "observed": None})
    kind = hit[-1]
    length = 0
    for h in hit[::-1]:
        if h != kind:
            break
        length += 1
    miss_df = df[~hit].sort_values("asof", ascending=False).head(n_misses)
    return {
        "n": int(len(df)),
        "start": df["asof"].min().date().isoformat(),
        "end": df["asof"].max().date().isoformat(),
        "model_hit_rate": _r(hit.mean()),
        "baseline_hit_rate": _r(bhit.mean()),
        "model_hits": int(hit.sum()), "baseline_hits": int(bhit.sum()),
        "on_moves": {"model": rate(moved, hit), "baseline": rate(moved, bhit)},
        "on_holds": {"model": rate(~moved, hit), "baseline": rate(~moved, bhit)},
        "brier_model": _r(brier_m, 4), "brier_baseline": _r(brier_b, 4),
        "raw": {"model_hit_rate": float(hit.mean()), "baseline_hit_rate": float(bhit.mean()),
                "brier_model": brier_m, "brier_baseline": brier_b},
        "calibration": cal,
        "streak": {"kind": "hit" if kind else "miss", "length": length},
        "n_misses": int((~hit).sum()),
        "misses": [_row_dict(r) for _, r in miss_df.iterrows()],
    }


def forecast_for(meeting_date) -> dict | None:
    """The forecast made BEFORE this meeting (row whose target_meeting is the meeting)."""
    t = pd.Timestamp(meeting_date).normalize()
    m = _bt()[_bt()["target_meeting"] == t]
    return _row_dict(m.iloc[-1]) if len(m) else None


def open_forecast() -> dict | None:
    """The still-unresolved forecast for the next meeting (target_meeting is NaT)."""
    o = _bt()[_bt()["target_meeting"].isna() | _bt()["actual"].isna()]
    if o.empty:
        return None
    d = _row_dict(o.iloc[-1])
    d["status"] = "open"
    return d
