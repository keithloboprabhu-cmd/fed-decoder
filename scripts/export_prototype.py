"""Export the real data behind the static prototype (prototype/index.html) to prototype/data.json.

Everything the page shows is computed here by the analysis modules; the page only draws it
(plus phrase search and the ledger, which it computes in the browser from these records).
    python scripts/export_prototype.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from fed_decoder.analysis import phrases, receipts  # noqa: E402
from fed_decoder.data import store  # noqa: E402

OUT = ROOT / "prototype" / "data.json"
FAMOUS = ["transitory", "extended period", "considerable period", "patient", "measured", "exceptionally low",
          "considerable time", "ongoing increases", "gradual increases", "data dependent", "soft landing", "maximum employment"]


def _next_meeting(after: str) -> dict | None:
    try:
        cal = json.loads((ROOT / "data" / "calendar.json").read_text())["meetings"]
        return next(({"d": m["date"], "sep": bool(m.get("sep"))} for m in cal if m["date"] > after), None)
    except Exception:
        return None


def _readable(items: list[str], text: str, cap: int = 6) -> list[str]:
    """Keep only phrases a person can read: two or more words that appear verbatim in the
    statement they are attributed to (the engine's n-grams drop stopwords, which can leave
    fragments like "committee determine")."""
    low = " ".join(text.lower().split())
    out = []
    for p in items:
        q = " ".join(p.lower().split())
        if len(q.split()) >= 2 and q in low and q not in out:
            out.append(q)
    return out[:cap]


def main() -> None:
    gt = store.ground_truth().sort_values("meeting_date")
    meetings = []
    prev_text = ""
    for r in gt.itertuples():
        d = str(r.meeting_date.date())
        ages = phrases.sentence_ages(d)
        policy_text = " ".join(a["text"] for a in ages if a["kind"] == "policy")
        ch = phrases.phrases_changed_at(d)
        fc = receipts.forecast_for(d)
        meetings.append({
            "d": d, "lo": float(r.target_low), "hi": float(r.target_high), "bps": int(r.change_bps), "dir": r.direction,
            "vf": None if pd.isna(r.votes_for) else int(r.votes_for), "va": None if pd.isna(r.votes_against) else int(r.votes_against),
            "dis": list(r.dissenters),
            "s": [{"t": a["text"], "k": a["kind"], "st": a["status"], "n": a["streak"], "since": a["since"], "first": a["first_seen"],
                   **({"prev": a["previous_text"]} if a.get("previous_text") else {})} for a in ages],
            "entered": _readable(ch.get("entered", []), policy_text), "dropped": _readable(ch.get("dropped", []), prev_text),
            "fc": None if not fc else {k: fc.get(k) for k in ("asof", "p_cut", "p_hold", "p_hike", "pick", "actual", "hit")},
        })
        prev_text = policy_text
    notable = phrases.notable_phrases(14)
    have = {n["phrase"] for n in notable}
    famous = []
    for p in FAMOUS:
        h = phrases.phrase_history(p)
        if h["n_meetings"] and p not in have:
            famous.append({"phrase": p, "first": h["first"], "last": h["last"], "n_meetings": h["n_meetings"]})
    rec = receipts.forecast_record()
    data = {
        "generated": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d"),
        "next_meeting": _next_meeting(str(gt["meeting_date"].max().date())),
        "meetings": meetings,
        "phrases": {"famous": famous, "notable": [{k: n[k] for k in ("phrase", "first", "last", "n_meetings", "still_in_use") if k in n} for n in notable]},
        "dots": {"vintages": receipts.dot_vintages(), "errors_all": receipts.dot_errors("all"), "errors_december": receipts.dot_errors("december")},
        "forecast": {"record": rec, "open": receipts.open_forecast()},
        "ledger": {"pass_through": {"card": 1.0, "heloc": 1.0, "savings": 0.6, "fixed_mortgage": 0.0},
                   "note": "Monthly change = balance x rate change x pass-through / 12. Balances held constant."},
        "sources": {"statements": "federalreserve.gov FOMC statements", "rates": "FRED DFEDTARU / DFEDTARL",
                    "projections": "FOMC Summary of Economic Projections medians (FRED FEDTARMD vintages)"},
    }
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data, separators=(",", ":"), default=str, ensure_ascii=False))
    print(f"wrote {OUT} ({OUT.stat().st_size / 1024:.0f} KB), {len(meetings)} meetings")


if __name__ == "__main__":
    main()
