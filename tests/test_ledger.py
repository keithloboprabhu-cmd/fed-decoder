"""Tests for the Your Fed Bill ledger, on the real FOMC record."""
from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from fed_decoder.analysis import ledger as L
from fed_decoder.analysis import personal
from fed_decoder.analysis.personal import Profile

CARD = Profile(card_balance=5000)
SAVER = Profile(savings=10000)
BOTH = Profile(card_balance=5000, savings=10000)
SINCE = "2022-01-01"


def test_additivity():
    led = L.ledger(BOTH, SINCE)
    rows = led["rows"]
    assert rows
    run = 0.0
    for r in rows:
        run += r["monthly_delta"]
        assert r["monthly_running"] == pytest.approx(run, abs=0.01)
        assert sum(r["breakdown"].values()) == pytest.approx(r["monthly_delta"], abs=0.01)
    t = led["totals"]
    assert t["net_monthly_now"] == pytest.approx(sum(r["monthly_delta"] for r in rows), abs=0.01)
    assert t["cumulative_dollars"] == pytest.approx(sum(r["paid_since"] for r in rows), abs=0.01)
    assert t["borrowing"] + t["savings"] == pytest.approx(t["cumulative_dollars"], abs=0.02)
    assert t["total_bps"] == sum(r["change_bps"] for r in rows)
    assert t["n_hikes"] + t["n_cuts"] == len(rows)
    assert t["n_holds"] > 0


def test_signs():
    assert all(r["monthly_delta"] > 0 for r in L.ledger(CARD, SINCE)["rows"] if r["direction"] == "hike")
    assert all(r["monthly_delta"] < 0 for r in L.ledger(CARD, SINCE)["rows"] if r["direction"] == "cut")
    assert all(r["monthly_delta"] < 0 for r in L.ledger(SAVER, SINCE)["rows"] if r["direction"] == "hike")
    nm = L.next_meeting_cost(CARD)
    assert nm["is_forecast"] and nm["if_hike"] > 0 > nm["if_cut"] and nm["if_hold"] == 0


def test_linearity():
    a = L.ledger(Profile(card_balance=5000, savings=10000), SINCE)
    b = L.ledger(Profile(card_balance=10000, savings=20000), SINCE)
    for k in ("card", "savings"):
        assert b["by_product"][k]["cumulative_dollars"] == pytest.approx(2 * a["by_product"][k]["cumulative_dollars"], abs=2.0)
        assert b["by_product"][k]["monthly_change_now"] == pytest.approx(2 * a["by_product"][k]["monthly_change_now"], abs=0.1)


def test_fixed_debt_is_zero_and_listed():
    led = L.ledger(Profile(housing="fixed", car_loan="have_fixed"), SINCE)
    assert led["totals"]["cumulative_dollars"] == 0 and led["totals"]["net_monthly_now"] == 0
    for k in ("fixed_mortgage", "car_fixed"):
        assert k in led["by_product"] and led["by_product"][k]["note"]
        assert L.is_flat(led["by_product"][k]["cumulative_dollars"])
    assert led["flat"] and led["notes"]


def test_empty_window():
    led = L.ledger(BOTH, "2030-01-01")
    assert led["rows"] == []
    t = led["totals"]
    assert t["cumulative_dollars"] == 0 and t["net_monthly_now"] == 0 and t["n_hikes"] == 0
    assert L.milestones(BOTH, "2030-01-01") == []


def test_nothing_sensitive_and_clamp():
    led = L.ledger(Profile(), SINCE)
    assert led["totals"]["cumulative_dollars"] == 0 and any("Fed" in n for n in led["notes"])
    early = L.ledger(CARD, "1990-01-01")
    assert early["since"] == "2000-02-02" and any("archive starts" in n for n in early["notes"])


def test_assumptions_short():
    for a in L.ledger(CARD, SINCE)["assumptions"]:
        assert len(a.split()) < 20


def test_consistent_with_personal_impact():
    p = Profile(card_balance=5000, savings=10000, heloc_balance=40000)
    led = L.ledger(p, "2022-03-16", "2022-03-20")
    row = led["rows"][0]
    imp = personal.personal_impact(p, 25, 0, pd.Timestamp("2022-03-16"))
    assert row["monthly_delta"] == pytest.approx(imp.monthly_total, abs=0.01)


def test_hand_computed_card_and_savings():
    # Card: 5000 * bps/10000 / 12 ; savings: 10000 * bps/10000 * 0.6 / 12 (earned, so negative cost)
    rows = L.ledger(BOTH, SINCE)["rows"]
    hand = [("2022-03-16", 25, 49, -0.21, -0.34), ("2022-05-04", 50, 42, -0.42, -0.87), ("2022-06-15", 75, 42, -0.63, -1.74)]
    for r, (d, bps, days, delta, paid) in zip(rows, hand):
        assert (r["meeting_date"], r["change_bps"], r["days_held"]) == (d, bps, days)
        assert r["monthly_delta"] == pytest.approx(5000 * bps / 1e4 / 12 - 10000 * bps / 1e4 * 0.6 / 12, abs=0.011)
        assert r["monthly_delta"] == pytest.approx(delta, abs=0.001)
        assert r["paid_since"] == pytest.approx(paid, abs=0.001)
    # first-principles total from the meeting record
    gt = L.store.ground_truth()
    mv = gt[(gt.meeting_date >= SINCE) & (gt.direction != "hold")]
    end = gt.meeting_date.iloc[-1]
    ds = list(mv.meeting_date) + [end]
    bps = [(-1 if d == "cut" else 1) * abs(b) for d, b in zip(mv.direction, mv.change_bps)]
    run, total = 0.0, 0.0
    for i, b in enumerate(bps):
        run += 5000 * b / 1e4 / 12 - 10000 * b / 1e4 * 0.6 / 12  # exact; ledger rounds each step to cents
        total += run * (ds[i + 1] - ds[i]).days / 30.4375
    assert L.ledger(BOTH, SINCE)["totals"]["cumulative_dollars"] == pytest.approx(total, abs=1.0)
    assert L.ledger(BOTH, SINCE)["totals"]["cumulative_dollars"] == pytest.approx(-191.42, abs=0.01)
    assert total == pytest.approx(-190.89, abs=0.01)


def test_next_meeting_and_milestones_and_options():
    nm = L.next_meeting_cost(BOTH)
    o = nm["odds"]
    assert o["p_hold"] + o["p_cut"] + o["p_hike"] == pytest.approx(1, abs=0.01)
    assert nm["expected_monthly"] == pytest.approx(o["p_hike"] * nm["if_hike"] + o["p_cut"] * nm["if_cut"], abs=0.01)
    assert nm["expected_annual"] == pytest.approx(nm["expected_monthly"] * 12, abs=0.13)
    ms = L.milestones(BOTH, SINCE)
    assert 1 <= len(ms) <= 3 and ms[-1]["kind"] == "cumulative_total"
    opts = {o["label"]: o for o in L.default_since_options()}
    assert opts["Since 2022"]["since"] == "2022-01-01" and opts["Since 2020"]["since"] == "2020-01-01"
    assert opts["Since the peak"]["peak_meeting"] == "2023-07-26"
    assert opts["This year"]["since"].endswith("-01-01")
    assert L.ledger(BOTH, date(2022, 1, 1))["since"] == SINCE


def test_is_flat():
    assert L.is_flat(0.004) and L.is_flat(-0.004) and not L.is_flat(0.01)
