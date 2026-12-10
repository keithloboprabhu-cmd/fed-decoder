"""Your Fed Bill: a private running ledger of what rate moves did to one person's monthly costs.

Pure, deterministic plain-Python math over the FOMC record. Nothing here reads
or writes anything personal: no files, no logging, no network. The only I/O is
`store`, which reads the repo's own data files. A Profile is used and forgotten.

Assumptions (all inherited from fed_decoder.analysis.personal / impact):
  * Each meeting's effect per product comes from personal._monthly_changes, the
    same code behind "For you", evaluated as of that meeting's date.
  * Credit cards, HELOCs, variable private student loans: ~1:1 with the Fed.
  * Adjustable-rate mortgage: ~1:1, as if it reset right after each meeting.
  * New car loan being shopped for: half of the move (PASS_THROUGH["auto_60m"]).
  * High-yield savings: 0.6 of the move. Regular bank savings: 0.
  * Fixed-rate mortgage, existing fixed car loan: exactly zero.
  * A home being bought follows the 10-year Treasury move on the meeting day
    (store.move_around "DGS10"), not the Fed. Planned purchases (car, home)
    are counted as quoted payments, not as money already paid.
  * Balances are constant over the window. Moves take effect on the meeting
    date; every day is prorated at days / 30.4375 months.
  * Sign convention: positive = costs more. Savings interest earned is a negative cost.
  * Window is inclusive of `since` and `until`. Default `until` is the last
    meeting in the archive (not today), which keeps results reproducible.
    `since` before the archive start is clamped to the first meeting.
  * Forecast: forecast_next() gives odds only, no move size; 25 bp is assumed.
    Forecast figures are not facts. For a home being bought, a Fed move itself
    implies no mortgage change (the 10-year Treasury is unknown), so it is 0.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pandas as pd

from fed_decoder.analysis import personal
from fed_decoder.analysis.personal import Profile
from fed_decoder.data import store

DAYS_PER_MONTH = 30.4375
FORECAST_MOVE_BPS = 25

ASSUMPTIONS = [
    "Balances are held constant at what you entered.",
    "Each move takes effect on the day of the meeting.",
    "Positive numbers cost you more; negative numbers save you money.",
    "Credit cards, HELOCs and variable loans follow the Fed about one for one.",
    "High-yield savings pass on about 60 percent of each move.",
    "Fixed-rate loans you already have do not change.",
    "A planned home purchase follows the 10-year Treasury, not the Fed.",
    "Planned loans are counted as quoted payments, not money already paid.",
]

# topic from personal._monthly_changes -> (key, label, kind)
_TOPICS = {
    "Credit card": ("card", "Credit card", "borrowing"),
    "Adjustable mortgage": ("arm", "Adjustable-rate mortgage", "borrowing"),
    "Home you're buying": ("buying_home", "Home you're buying", "borrowing"),
    "Home equity line": ("heloc", "Home equity line", "borrowing"),
    "Car loan": ("car_fixed", "Fixed-rate car loan", "borrowing"),
    "Car you're buying": ("car_new", "Car you're buying", "borrowing"),
    "Private student loan": ("student", "Private student loan", "borrowing"),
    "Savings": ("savings", "Savings", "savings"),
    "Mortgage": ("fixed_mortgage", "Fixed-rate mortgage", "borrowing"),
}
_NOTES = {
    "fixed_mortgage": "Fixed-rate payments do not change when the Fed moves, so this adds exactly $0.",
    "car_fixed": "Your existing fixed-rate car loan does not change, so this adds exactly $0.",
}


def is_flat(x: float) -> bool:
    """True when a dollar figure would display as $0.00 (abs < 0.005)."""
    return abs(x) < 0.005


def _ts(d: str | date | datetime | pd.Timestamp) -> pd.Timestamp:
    return pd.Timestamp(d).normalize()


def _iso(t: pd.Timestamp) -> str:
    return t.strftime("%Y-%m-%d")


def _signed_bps(direction: str, bps: int) -> int:
    b = abs(int(bps))
    return -b if direction == "cut" else (0 if direction == "hold" else b)


def _products(p: Profile, ref: pd.Timestamp) -> dict[str, dict]:
    """Products this person has (Rent and other non-products excluded), keyed."""
    out: dict[str, dict] = {}
    for it in personal._monthly_changes(p, 0, 0, ref):
        meta = _TOPICS.get(it["topic"])
        if not meta:
            continue
        key, label, kind = meta
        out[key] = {"label": label, "kind": kind, "note": _NOTES.get(key, "")}
    if "savings" in out and p.savings_kind != "high_yield":
        out["savings"]["note"] = "Regular bank accounts barely change their rates, so this adds about $0."
    return out


def _deltas(p: Profile, bps: int, when: pd.Timestamp) -> dict[str, float]:
    try:
        ten = int(store.move_around("DGS10", when) or 0)
    except Exception:
        ten = 0
    out: dict[str, float] = {}
    for it in personal._monthly_changes(p, bps, ten, when):
        meta = _TOPICS.get(it["topic"])
        if meta:
            out[meta[0]] = round(float(it["monthly"]), 2)
    return out


def _empty(since: pd.Timestamp, until: pd.Timestamp | None, products: dict, notes: list[str]) -> dict:
    return {
        "since": _iso(since), "until": _iso(until) if until is not None else None,
        "rows": [],
        "totals": {"net_monthly_now": 0.0, "cumulative_dollars": 0.0, "borrowing": 0.0, "savings": 0.0,
                   "n_hikes": 0, "n_cuts": 0, "n_holds": 0, "total_bps": 0,
                   "first_meeting": None, "last_meeting": None},
        "by_product": {k: {"label": v["label"], "kind": v["kind"], "monthly_at_start": 0.0, "monthly_change_now": 0.0,
                           "cumulative_dollars": 0.0, "note": v["note"]} for k, v in products.items()},
        "assumptions": list(ASSUMPTIONS), "notes": notes, "flat": True,
    }


def ledger(profile: Profile, since: str | date, until: str | date | None = None) -> dict:
    """Running ledger of what each rate-changing meeting did to the person's monthly costs."""
    gt = store.ground_truth()
    start_arch, last_arch = gt["meeting_date"].iloc[0], gt["meeting_date"].iloc[-1]
    notes: list[str] = []
    s = _ts(since)
    if s < start_arch:
        notes.append(f"The archive starts {_iso(start_arch)}; your start date was moved there.")
        s = start_arch
    u = _ts(until) if until is not None else last_arch
    products = _products(profile, last_arch)
    sensitive_keys = [k for k in products if not products[k]["note"]]
    if not sensitive_keys:
        notes.append("Nothing you entered moves with the Fed, so your Fed bill is flat.")
    win = gt[(gt["meeting_date"] >= s) & (gt["meeting_date"] <= u)]
    if win.empty:
        notes.append("No meetings fall in this window.")
        return _empty(s, u, products, notes)

    moves = win[win["direction"] != "hold"]
    rows: list[dict] = []
    running = 0.0
    prun = {k: 0.0 for k in products}
    pcum = {k: 0.0 for k in products}
    dates = list(moves["meeting_date"]) + [u]
    for i, (_, m) in enumerate(moves.iterrows()):
        bps = _signed_bps(m["direction"], m["change_bps"])
        brk = {k: 0.0 for k in products}
        brk.update(_deltas(profile, bps, m["meeting_date"]))
        delta = round(sum(brk.values()), 2)
        running = round(running + delta, 2)
        for k in products:
            prun[k] = round(prun[k] + brk[k], 2)
        days = max((dates[i + 1] - m["meeting_date"]).days, 0)
        frac = days / DAYS_PER_MONTH
        for k in products:
            pcum[k] += prun[k] * frac
        rows.append({"meeting_date": _iso(m["meeting_date"]), "direction": m["direction"], "change_bps": bps,
                     "monthly_delta": delta, "monthly_running": running,
                     "breakdown": brk, "days_held": days, "paid_since": round(running * frac, 2)})

    cum = round(sum(r["paid_since"] for r in rows), 2)
    by_product = {}
    for k, v in products.items():
        by_product[k] = {"label": v["label"], "kind": v["kind"], "monthly_at_start": 0.0,
                         "monthly_change_now": prun[k], "cumulative_dollars": round(pcum[k], 2), "note": v["note"]}
    borrowing = round(sum(b["cumulative_dollars"] for b in by_product.values() if b["kind"] == "borrowing"), 2)
    savings = round(sum(b["cumulative_dollars"] for b in by_product.values() if b["kind"] == "savings"), 2)
    flat = all(is_flat(r["monthly_delta"]) for r in rows)
    return {
        "since": _iso(s), "until": _iso(u), "rows": rows,
        "totals": {
            "net_monthly_now": running, "cumulative_dollars": cum, "borrowing": borrowing, "savings": savings,
            "n_hikes": int((win["direction"] == "hike").sum()), "n_cuts": int((win["direction"] == "cut").sum()),
            "n_holds": int((win["direction"] == "hold").sum()),
            "total_bps": int(sum(r["change_bps"] for r in rows)),
            "first_meeting": _iso(win["meeting_date"].iloc[0]), "last_meeting": _iso(win["meeting_date"].iloc[-1]),
        },
        "by_product": by_product, "assumptions": list(ASSUMPTIONS), "notes": notes, "flat": flat,
    }


def next_meeting_cost(profile: Profile) -> dict:
    """Forecast only: monthly change for a 25 bp hike, 25 bp cut or hold, plus the odds-weighted mean."""
    ref = store.ground_truth()["meeting_date"].iloc[-1]
    hike = round(sum(_deltas_no_ten(profile, FORECAST_MOVE_BPS, ref)), 2)
    cut = round(sum(_deltas_no_ten(profile, -FORECAST_MOVE_BPS, ref)), 2)
    odds: dict | None
    try:
        from fed_decoder.analysis import forecast
        f = forecast.forecast_next()
        odds = {"p_hold": float(f.p_hold), "p_cut": float(f.p_cut), "p_hike": float(f.p_hike), "asof": f.asof}
    except Exception:
        odds = None
    out = {"is_forecast": True, "move_bps": FORECAST_MOVE_BPS, "odds": odds,
           "if_hike": hike, "if_cut": cut, "if_hold": 0.0,
           "note": "Forecast, not a fact. Assumes a 25 bp move; the model gives odds only."}
    if odds is None:
        out.update(expected_monthly=None, expected_annual=None, available=False)
    else:
        exp = round(odds["p_hike"] * hike + odds["p_cut"] * cut, 2)
        out.update(expected_monthly=exp, expected_annual=round(exp * 12, 2), available=True)
    return out


def _deltas_no_ten(p: Profile, bps: int, when: pd.Timestamp) -> list[float]:
    items = personal._monthly_changes(p, bps, 0, when)
    return [float(i["monthly"]) for i in items if i["topic"] in _TOPICS]


def milestones(profile: Profile, since: str | date) -> list[dict]:
    """Up to three structured facts (no prose). Empty when the ledger is flat."""
    led = ledger(profile, since)
    rows = led["rows"]
    if not rows or led["flat"]:
        return []
    out: list[dict] = []
    big = max(rows, key=lambda r: abs(r["monthly_delta"]))
    out.append({"kind": "biggest_single_meeting", "meeting_date": big["meeting_date"], "change_bps": big["change_bps"],
                "monthly_delta": big["monthly_delta"]})
    ext = max(rows, key=lambda r: abs(r["monthly_running"]))
    out.append({"kind": "peak_monthly_running", "meeting_date": ext["meeting_date"],
                "monthly_running": ext["monthly_running"], "sign": "more" if ext["monthly_running"] > 0 else "less"})
    out.append({"kind": "cumulative_total", "cumulative_dollars": led["totals"]["cumulative_dollars"],
                "since": led["since"], "until": led["until"]})
    return out


def default_since_options() -> list[dict]:
    """Start dates for pills; the peak and this-year dates come from the meeting record."""
    gt = store.ground_truth()
    last = gt["meeting_date"].iloc[-1]
    recent = gt[gt["meeting_date"] >= last - pd.DateOffset(years=5)].reset_index(drop=True)
    top = recent["target_high"].max()
    idx = int(recent.index[recent["target_high"] == top][-1])
    while idx > 0 and recent["target_high"].iloc[idx - 1] == top:
        idx -= 1
    peak = recent["meeting_date"].iloc[idx]
    return [
        {"label": "Since 2022", "since": "2022-01-01", "basis": "start of the hiking cycle"},
        {"label": "Since 2020", "since": "2020-01-01", "basis": "calendar year"},
        {"label": "Since the peak", "since": _iso(peak + timedelta(days=1)), "basis": "target range reached its 5-year high",
         "peak_meeting": _iso(peak), "target_high": float(top)},
        {"label": "This year", "since": f"{last.year}-01-01", "basis": "latest meeting's year"},
    ]
