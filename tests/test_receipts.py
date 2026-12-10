"""Tests for fed_decoder.analysis.receipts, on the real committed data.

Hand-checked facts (raw parquet / FRED target bounds):
  Dec 2021 SEP (asof 2021-12-16): end-2022 median 0.9; target range on 2022-12-31
  is 4.25-4.50, midpoint 4.375, so error = +3.475 (rates ended higher).
  Dec 2017 SEP: end-2020 median 3.1; actual 0.00-0.25 -> 0.125, error -2.975.
  Mar 2021 SEP: end-2023 median 0.1; actual 5.25-5.50 -> 5.375, error +5.275.
  Dec 2018 SEP: end-2019 median 2.9; actual 1.50-1.75 -> 1.625, error -1.275.
"""
import math

import pandas as pd
import pytest

from fed_decoder import config
from fed_decoder.analysis import receipts as r


def _pt(asof, year):
    v = next(v for v in r.dot_vintages() if v["asof"] == asof)
    return next(p for p in v["points"] if p["year"] == year)


def test_dec2021_end2022():
    raw = pd.read_parquet(config.DATA_DIR / "sep_vintages.parquet")
    row = raw[(raw["asof"] == "2021-12-16") & (raw["year"] == 2022)]
    assert float(row["median"].iloc[0]) == 0.9
    p = _pt("2021-12-16", 2022)
    assert p["d"] == "2022-12-31" and p["projected"] == 0.9
    assert p["actual"] == 4.375
    assert p["error"] == pytest.approx(3.475)


@pytest.mark.parametrize("asof,year,proj,act,err", [
    ("2017-12-14", 2020, 3.1, 0.125, -2.975),
    ("2021-03-18", 2023, 0.1, 5.375, 5.275),
    ("2018-12-20", 2019, 2.9, 1.625, -1.275),
])
def test_hand_checked_points(asof, year, proj, act, err):
    p = _pt(asof, year)
    assert (p["projected"], p["actual"]) == (proj, act)
    assert p["error"] == pytest.approx(err)
    assert p["error"] == pytest.approx(p["actual"] - p["projected"])  # sign: actual - projected


def test_unresolved_years_have_no_actual():
    last = r.dot_vintages()[-1]
    for p in last["points"]:
        if p["year"] >= 2026:  # data ends 2026-12-09, so 2026 has not ended
            assert p["actual"] is None and p["error"] is None
    assert _pt("2021-12-16", 2021)["actual"] is not None


def test_no_stale_rows_and_sorted():
    vs = r.dot_vintages()
    assert [v["asof"] for v in vs] == sorted(v["asof"] for v in vs)
    for v in vs:
        assert all(p["year"] >= int(v["asof"][:4]) for p in v["points"])
    assert len(r.dot_vintages(publications_only=False)) == r.data_notes()["n_vintage_dates"]


def test_dot_errors_recompute():
    e = r.dot_errors()
    errs = {h: [] for h in range(4)}
    for v in r.dot_vintages():
        for p in v["points"]:
            if p["actual"] is not None:
                errs[p["horizon"]].append(p["error_raw"])
    for h, d in e["horizons"].items():
        xs = errs[h]
        assert d["n"] == len(xs)
        assert d["mean_abs_error"] == pytest.approx(sum(map(abs, xs)) / len(xs), abs=1e-3)
        assert d["mean_signed_error"] == pytest.approx(sum(xs) / len(xs), abs=1e-3)
        assert d["share_within_0_25"] == pytest.approx(sum(abs(x) <= 0.25 + 1e-9 for x in xs) / len(xs), abs=1e-3)
        assert abs(d["worst_miss"]["error"]) == pytest.approx(max(map(abs, xs)), abs=1e-3)
    assert e["horizons"][1]["worst_miss"]["year"] == 2022  # rates ended ~4.4 vs ~0.1 projected
    assert e["horizons"][1]["worst_miss"]["error"] > 4
    assert e["n_scored"] + e["n_unresolved"] == sum(len(v["points"]) for v in r.dot_vintages())
    dec = r.dot_errors("december")
    assert dec["horizons"][0]["n"] < e["horizons"][0]["n"]
    with pytest.raises(ValueError):
        r.dot_errors("bogus")


def test_dot_story():
    assert r.dot_story("2015-06-17")["vintage"] is None
    # the SEP is released on the meeting day (vintage asof = meeting + 1 day), so it counts
    assert r.dot_story("2022-06-15")["vintage"]["label"] == "Jun 2022"
    assert r.dot_story("2022-06-14")["vintage"]["label"] == "Mar 2022"
    s = r.dot_story("2022-06-16")
    assert s["fact"]["year"] == 2023 and s["fact"]["pending"] is False
    s = r.dot_story("2022-01-26")
    assert s["vintage"]["label"] == "Dec 2021"
    f = s["fact"]
    assert (f["year"], f["projected"], f["actual"]) == (2022, 0.9, 4.375)
    assert f["error"] == pytest.approx(3.475)
    s = r.dot_story("2026-07-29")
    assert s["vintage"]["label"] == "Jun 2026"
    assert s["fact"]["pending"] is True and s["fact"]["actual"] is None


def test_ghosts_shape():
    g = r.ghosts_for("2022-06-16")
    assert len(g) == 5 and [x["emphasis"] for x in g] == [False] * 4 + [True]
    assert g[-1]["label"] == "Jun 2022" and g[-2]["label"] == "Mar 2022"
    assert set(g[0]) == {"label", "points", "emphasis"}
    assert set(g[0]["points"][0]) == {"d", "v"}
    assert len(r.ghosts_for("2022-06-16", n_neighbors=1)) == 2
    assert r.ghosts_for("2015-01-01") == []


def _bt():
    df = pd.read_parquet(config.DATA_DIR / "forecast_backtest.parquet")
    return df.dropna(subset=["actual"])


def test_forecast_record_matches_parquet():
    df = _bt()
    rec = r.forecast_record()
    assert rec["n"] == len(df)
    assert rec["model_hit_rate"] == pytest.approx((df["pred"] == df["actual"]).mean(), abs=5e-4)
    assert rec["baseline_hit_rate"] == pytest.approx((df["actual"] == "hold").mean(), abs=5e-4)
    mv = df[df["actual"] != "hold"]
    assert rec["on_moves"]["model"]["n"] == len(mv) and rec["on_moves"]["baseline"]["hits"] == 0
    assert rec["on_moves"]["model"]["hits"] == int((mv["pred"] == mv["actual"]).sum())
    assert rec["on_holds"]["baseline"]["rate"] == 1.0
    tot = 0.0
    for _, x in df.iterrows():
        for c in ("cut", "hold", "hike"):
            tot += (x[f"p_{c}"] - (x["actual"] == c)) ** 2
    assert rec["raw"]["brier_model"] == pytest.approx(tot / len(df))
    base = sum((0 - (a == "cut")) ** 2 + (1 - (a == "hold")) ** 2 + (0 - (a == "hike")) ** 2 for a in df["actual"])
    assert rec["raw"]["brier_baseline"] == pytest.approx(base / len(df))
    assert sum(b["n"] for b in rec["calibration"]) == len(df)
    assert rec["n_misses"] == int((df["pred"] != df["actual"]).sum())
    assert len(rec["misses"]) == 10
    assert [m["asof"] for m in rec["misses"]] == sorted((m["asof"] for m in rec["misses"]), reverse=True)
    assert all(m["pick"] != m["actual"] for m in rec["misses"])


def test_streak():
    df = _bt().sort_values("asof")
    hits = list(df["pred"] == df["actual"])
    n = 0
    for h in reversed(hits):
        if h != hits[-1]:
            break
        n += 1
    s = r.forecast_record()["streak"]
    assert s["length"] == n and s["kind"] == ("hit" if hits[-1] else "miss")


def test_forecast_for_and_open():
    f = r.forecast_for("2026-09-16")
    assert f["asof"] == "2026-07-29" and f["actual"] == "hike" and f["pick"] == "hold"
    assert f["hit"] is False and f["baseline_hit"] is False
    assert f["p_actual"] == pytest.approx(f["probs_raw"]["hike"], abs=1e-3)
    assert r.forecast_for("1999-01-01") is None
    o = r.open_forecast()
    assert o["status"] == "open" and o["actual"] is None and o["target_meeting"] is None
    assert o["pick"] == max(o["probs_raw"], key=o["probs_raw"].get)


def test_probabilities_sum_to_one():
    for _, x in pd.read_parquet(config.DATA_DIR / "forecast_backtest.parquet").iterrows():
        assert math.isclose(x["p_cut"] + x["p_hold"] + x["p_hike"], 1.0, abs_tol=1e-6)
    for d in ("2026-09-16", "2026-10-28", "2026-12-09"):
        f = r.forecast_for(d)
        assert sum(f["probs_raw"].values()) == pytest.approx(1.0, abs=1e-6)
