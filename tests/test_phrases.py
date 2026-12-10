"""Word tracker tests, run against the real committed statement archive.

Every concrete fact below was checked by reading the statements themselves."""
import time

import pytest

from fed_decoder.analysis import phrases as P
from fed_decoder.data import store


# ---------------------------------------------------------------- normalization / matching rule
def test_normalize_ignores_spelling_but_keeps_numbers():
    assert P.normalize("4¼ to 4½ percent") == P.normalize("4-1/4 to 4-1/2 percent") == "4.25 to 4.5 percent"
    assert P.normalize("0 to ¼ percent") == P.normalize("0 to 1/4 percent")
    assert P.normalize("1 3/4 percent") == P.normalize("1-3/4 percent")
    assert P.normalize("The Committee’s “goal” — today") == P.normalize("The Committee's \"goal\" - today")
    # a rate change is never "essentially unchanged"
    assert P.normalize("4-1/4 to 4-1/2 percent") != P.normalize("4 to 4-1/4 percent")
    assert P.normalize("raise by 25 basis points") != P.normalize("raise by 50 basis points")


def test_rate_number_only_change_is_edited_not_unchanged():
    # 2023-02-01 raised the range from 4-1/4 to 4-1/2 percent to 4-1/2 to 4-3/4 percent; the
    # decision sentence is otherwise word-for-word identical to December 2022's.
    rows = P.sentence_ages("2023-02-01")
    decision = next(r for r in rows if "decided to raise the target range" in r["text"])
    assert decision["status"] == "edited"
    assert "4-1/2 to 4-3/4 percent" in decision["text"]
    assert "4-1/4 to 4-1/2 percent" in decision["previous_text"]
    assert decision["streak"] == 1 and decision["since"] == "2023-02-01"
    # same thing in the single-target era (2005-12-13: 4 -> 4-1/4 percent)
    rows = P.sentence_ages("2005-12-13")
    decision = next(r for r in rows if "decided today to raise its target" in r["text"])
    assert decision["status"] == "edited" and "4 percent" in decision["previous_text"]


# ---------------------------------------------------------------- sentence ages
def test_sentence_ages_2026_07_29():
    rows = P.sentence_ages("2026-07-29")
    assert rows[0]["kind"] == "vote" and "approved the following statement" in rows[0]["text"]
    assert rows[-1]["kind"] == "vote" and rows[-1]["text"].startswith("Voting against")
    policy = [r for r in rows if r["kind"] == "policy"]
    assert len(policy) == 7
    edited = [r for r in policy if r["status"] == "edited"]
    assert len(edited) == 1
    assert edited[0]["text"].startswith("The Committee is continuing its policy of maintaining ample reserves")
    assert edited[0]["previous_text"].startswith("The Committee reaffirmed its policy")
    for r in policy:
        if r["status"] == "unchanged":
            assert r["streak"] == 2 and r["since"] == "2026-06-17"


def test_sentence_ages_latest_meeting():
    latest = store.statements()["meeting_date"].max().date().isoformat()
    assert latest == "2026-12-09"
    rows = {r["text"]: r for r in P.sentence_ages(latest)}
    assert rows["Today's policy action will help support a timely return of inflation to the Committee's 2 percent goal."]["status"] == "new"
    infl = rows["Inflation remains elevated."]
    assert infl["status"] == "unchanged" and infl["streak"] == 3 and infl["since"] == "2026-09-16"
    assert infl["first_seen"] == "2023-03-22"  # used before, then dropped: first_seen predates the streak
    decision = next(r for t, r in rows.items() if t.startswith("The Committee decided to raise the target range"))
    assert decision["status"] == "edited"


def test_streak_and_since_are_consistent_with_consecutive_meetings():
    a = P._archive()
    for i, st in enumerate(a.stmts):
        for r in P.sentence_ages(st.iso):
            key = P.normalize(r["text"])
            assert r["first_seen"] <= r["since"] <= st.iso
            if r["status"] in ("new", "edited"):
                assert r["streak"] == 1 and r["since"] == st.iso
                continue
            assert r["streak"] >= 2
            j0 = a.index[r["since"]]
            span = a.stmts[j0:i + 1]
            # every scheduled meeting in the streak has the sentence; unscheduled ones may skip it
            assert all(key in s.keys for s in span if s.scheduled)
            assert sum(key in s.keys for s in span) == r["streak"]
            # and the streak really starts there
            prev = [j for j in a.chain[j0] if key in a.stmts[j].keys]
            assert not prev


def test_long_running_sentence():
    rows = P.sentence_ages("2025-09-17")
    r = next(r for r in rows if r["text"].startswith("The Committee seeks to achieve maximum employment"))
    assert r["status"] == "unchanged" and r["since"] == "2020-09-16" and r["streak"] == 41


def test_vote_and_boilerplate_are_flagged_not_dropped():
    rows = P.sentence_ages("2010-08-10")  # Hoenig dissent mentions "extended period"
    kinds = {r["kind"] for r in rows}
    assert kinds == {"policy", "vote", "boilerplate"}
    assert all(r["kind"] == "vote" for r in rows if "Hoenig" in r["text"] or r["text"].startswith("Accordingly, he"))
    assert any(r["kind"] == "boilerplate" and "technical note" in r["text"] for r in rows)
    for st in P._archive().stmts:
        for s in st.sents:
            if s.kind == "policy":
                assert not s.text.startswith("Voting") and "discount rate action" not in s.text


def test_unknown_date_raises():
    with pytest.raises(KeyError):
        P.sentence_ages("2026-12-25")


# ---------------------------------------------------------------- phrase history
def test_phrase_history_extended_period():
    h = P.phrase_history("Extended   PERIOD")
    assert h["phrase"] == "Extended PERIOD"
    assert h["n_meetings"] == 19
    # one run, straight through the 2010-05-09 unscheduled swap-line statement
    assert h["spans"] == [{"start": "2009-03-18", "end": "2011-06-22", "n_meetings": 19}]
    assert "extended period" not in P.normalize(store.statements().set_index("meeting_date").loc["2010-05-09", "statement_text"])
    # Aug 2011 replaced it with "at least through mid-2013"; only the dissent (vote text) still says it
    dropped = [x for x in h["after"] if x["event"] == "dropped"]
    assert dropped == [{"event": "dropped", "date": "2011-08-09", "target_high": 0.25, "change_6m": 0.0, "change_12m": 0.0}]
    assert h["example"].endswith("for an extended period.")


def test_phrase_history_considerable_period():
    h = P.phrase_history("considerable period")
    assert h["spans"] == [{"start": "2003-08-12", "end": "2003-12-09", "n_meetings": 4}]
    assert h["first"] == "2003-08-12" and h["last"] == "2003-12-09"
    entered, dropped = h["after"]
    assert entered["event"] == "entered" and entered["change_6m"] == 0.0 and entered["change_12m"] == 0.5
    # dropped for "patient" in Jan 2004; tightening began June 2004 (1% -> 2.25% by Jan 2005)
    assert dropped["date"] == "2004-01-28" and dropped["change_6m"] == 0.25 and dropped["change_12m"] == 1.25


def test_phrase_history_transitory():
    h = P.phrase_history("transitory")
    assert h["n_meetings"] == 30 and h["total_meetings"] == 228
    assert (h["first"], h["last"]) == ("2004-06-30", "2021-11-03")
    assert {"start": "2021-04-28", "end": "2021-11-03", "n_meetings": 5} in h["spans"]
    assert {"start": "2014-12-17", "end": "2016-12-14", "n_meetings": 17} in h["spans"]
    assert sum(s["n_meetings"] for s in h["spans"]) == 30
    last_drop = [x for x in h["after"] if x["event"] == "dropped"][-1]
    assert last_drop["date"] == "2021-12-15" and last_drop["change_12m"] == 4.25
    assert "transitory" in h["last_example"]


def test_phrase_history_whole_words_and_future_none():
    assert P.phrase_history("transitor")["n_meetings"] == 0  # word-boundary aware
    h = P.phrase_history("deliver price stability")  # 2026 language, still running
    assert h["spans"] == [{"start": "2026-06-17", "end": "2026-12-09", "n_meetings": 5}]
    entered = h["after"][0]
    assert entered["change_6m"] is None and entered["change_12m"] is None
    assert not any(x["event"] == "dropped" for x in h["after"])


def test_phrase_history_empty_and_invalid():
    h = P.phrase_history("zebra crossing")
    assert h["n_meetings"] == 0 and h["spans"] == [] and h["first"] is None and h["after"] == []
    with pytest.raises(ValueError):
        P.phrase_history("ab")
    with pytest.raises(ValueError):
        P.phrase_history("  a  ")
    with pytest.raises(ValueError):
        P.phrase_history("!!!")


# ---------------------------------------------------------------- notable phrases / changes
def test_notable_phrases():
    items = P.notable_phrases(12)
    assert len(items) == 12
    names = [x["phrase"] for x in items]
    assert "extended period" in names and "considerable time" in names
    assert not {"extended", "an extended period", "for an extended period"} & set(names)
    for x in items:
        assert set(x) >= {"phrase", "spans", "first", "last", "n_meetings", "still_in_use"}
        assert max(s["n_meetings"] for s in x["spans"]) >= 4
        assert not any(ch.isdigit() for ch in x["phrase"])
        assert x["still_in_use"] == (x["last"] == "2026-12-09")
    ext = next(x for x in items if x["phrase"] == "extended period")
    assert ext["spans"] == [{"start": "2009-03-18", "end": "2011-06-22", "n_meetings": 19}]
    longer = [x["phrase"] for x in P.notable_phrases(80)]
    assert "considerable period" in longer


def test_phrases_changed_at_famous_swaps():
    jan04 = P.phrases_changed_at("2004-01-28")
    assert jan04["previous"] == "2003-12-09"
    assert "patient" in jan04["entered"] and "considerable period" in jan04["dropped"]
    assert "extended period" in P.phrases_changed_at("2009-03-18")["entered"]
    assert "extended period" in P.phrases_changed_at("2011-08-09")["dropped"]
    jul26 = P.phrases_changed_at("2026-07-29")
    assert jul26 == {"meeting_date": "2026-07-29", "previous": "2026-06-17",
                     "entered": ["continuing"], "dropped": ["committee reaffirmed"]}
    for d in ("2009-03-18", "2025-09-17"):
        r = P.phrases_changed_at(d)
        assert len(r["entered"]) <= 8 and len(r["dropped"]) <= 8


def test_summary_for():
    s = P.summary_for("2026-07-29")
    assert (s["n_sentences"], s["new"], s["edited"], s["unchanged"]) == (7, 0, 1, 6)
    assert s["share_unchanged"] == pytest.approx(6 / 7, abs=1e-3)
    s = P.summary_for("2025-09-17")
    assert s["longest_running"]["streak"] == 41 and s["longest_running"]["since"] == "2020-09-16"
    assert s["new"] + s["edited"] + s["unchanged"] == s["n_sentences"]


def test_warm_calls_are_fast():
    P.notable_phrases(12)
    P.summary_for("2026-12-09")
    t = time.perf_counter()
    for _ in range(50):
        P.summary_for("2026-12-09")
        P.sentence_ages("2026-12-09")
        P.phrase_history("transitory")
        P.notable_phrases(12)
        P.phrases_changed_at("2026-12-09")
    assert time.perf_counter() - t < 0.5
