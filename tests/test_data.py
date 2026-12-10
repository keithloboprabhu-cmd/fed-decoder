

def test_meeting_day_decision_is_read_from_the_statement():
    """FRED's target series changes the day after a meeting. Until it does, the statement's own
    sentence decides; and on every past meeting where it parses, it agrees with FRED."""
    import pandas as pd

    from fed_decoder.data import ground_truth as G
    from fed_decoder.data import store

    tg = G.target_series(store.fred_long())
    gt = store.ground_truth().set_index("meeting_date")
    checked = 0
    for _, r in store.statements().iterrows():
        d = pd.Timestamp(r["meeting_date"])
        if d < G.RANGE_START or d > tg.attrs["last_observed"] - pd.Timedelta(days=2):
            continue
        t = G.decision_from_text(r["statement_text"], tg.loc[d - pd.Timedelta(days=1)])
        if t:
            checked += 1
            assert (t["direction"], t["change_bps"], t["target_high"]) == (gt.loc[d, "direction"], int(gt.loc[d, "change_bps"]), gt.loc[d, "target_high"]), d
    assert checked > 90
    before = pd.Series({"low": 3.75, "high": 4.0})
    hike = "The Committee decided to raise the target range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent."
    assert G.decision_from_text(hike, before)["change_bps"] == 25
    assert G.decision_from_text(hike.replace("raise", "lower"), before) is None  # words and numbers disagree
