"""Word tracker: how old is every sentence, and when did each phrase come and go?

Computed exactly from the full statement archive (no LLM, no network). One pass over
all statements is cached (``_archive``); every public function after that is a lookup.

Method
------
1. **Sentences and kinds.** Each statement is split with ``diff.sentences`` (plus a fix
   for "2 p.m. EST"), footnote markers ("securities.1 The") are removed, and every
   sentence gets a ``kind``:

   * ``vote``: the roll call ("Voting for/against ..."), every sentence in a paragraph
     that starts with one (dissent reasons), stray name lists, "Governor X preferred ...",
     and the 2026-style header "... approved the following statement for release by a
     9 - 3 vote:".
   * ``boilerplate``: discount-rate and Board-of-Governors actions, website / PDF /
     FAQ pointers, "Implementation Note" references, media/release lines, footnotes,
     and headline-like lines without sentence punctuation ("Statement Regarding ...").
   * ``policy``: everything else. Only policy text feeds phrase search and n-grams.

2. **Matching rule ("essentially identical").** Two sentences are identical when their
   *normalized keys* are equal. The key is built by: replacing dash/quote variants with
   ASCII, turning vulgar fractions into "1/4" form, rewriting every number to a
   canonical decimal ("4-1/4", "4 1/4", "4¼" -> ``4.25``; "1/4" and "¼" -> ``0.25``;
   "1,000" -> ``1000``), lower-casing, then keeping only word and number tokens
   (all other punctuation and whitespace dropped). Because numbers survive as
   tokens, "4-1/4 to 4-1/2 percent" (``4.25 to 4.5 percent``) can never equal
   "4 to 4-1/4 percent" (``4 to 4.25 percent``): any change to a rate, a count, a
   date or any word changes the key, so it is at best ``edited``. Only spelling of the
   same value, punctuation, case and spacing are ignored.

   A sentence that is not identical to any sentence in the previous statement is
   ``edited`` if its best token-level ``difflib`` ratio against a previous sentence of
   the same kind group (policy vs. non-policy) is >= ``EDIT_THRESHOLD`` (0.6), else
   ``new``.

3. **"Consecutive meetings" and unscheduled statements.** The archive mixes the 8
   scheduled meetings a year with unscheduled/intermeeting statements (Sept 2001,
   Aug 2007, the 2008 liquidity actions, the 2010 swap-line note, Oct 2019, March
   2020...). Those are short and topical; treating them as breaks would split every
   long run (e.g. "extended period" would break at the 2010-05-09 swap-line note).
   So an unscheduled statement is *transparent*: if it contains a sentence/phrase it
   counts toward the streak/span, if it does not, the run continues through it. The
   "previous statement" of a meeting is therefore the chain back to (and including)
   the most recent scheduled statement. Unscheduled dates are a hard-coded list for
   2000-2020, plus any archive date missing from ``data/calendar.json`` within that
   calendar's coverage (2021 onward).

4. **Phrases.** ``phrase_history`` matches the normalized phrase as a whole token
   sequence inside each normalized policy sentence (so it is case-, punctuation- and
   number-spelling-insensitive and word-boundary aware). Spans use the consecutive-
   meeting rule above. ``after`` reads the target-range upper bound from ground truth.

5. **Signature phrases.** ``notable_phrases`` takes all 1-4 word n-grams of policy
   text, never crossing a comma/semicolon/dash/bracket, that are "informative" (no
   digits, month names or number words like "percent"; no leading/trailing stopword;
   internal stopwords limited to "of"/"and"). It keeps those with a run of >= 4
   consecutive meetings (single words only if they recur in >= 3 separate eras),
   folds each into a longer informative n-gram that carries >= 90% of its uses, and
   ranks by::

       L**0.75 * sqrt(L/n) * log(N/n)**2 * guidance**2 * log(1+distinct) * brevity

   L = longest run, n = meetings used, N = archive size; ``guidance`` = share of uses
   in sentences about the policy rate/stance (1.0) or inflation (0.6); ``distinct`` =
   number of different sentences the phrase lived in (it survived rewording, so it
   was a deliberate word choice rather than a fragment of one frozen sentence);
   brevity favours 1-3 words. Near-duplicates (nested and sharing >= 80% of meetings)
   are shown once. This surfaces forward-guidance language ("considerable time",
   "extended period", "exceptionally low", "gradual increases") but is a heuristic:
   single words used across many sentence types ("transitory", "measured") rank low,
   and "patient" never held 4 meetings in a row (longest run 3), so use
   ``phrase_history`` / ``min_run`` for those.

Known limitations: a sentence that is split or merged between meetings shows as
``edited``/``new`` even if every word survived; ``first_seen`` needs an exact key match,
so a sentence that differs by a single word from an older one gets a new first_seen;
the edit threshold is a heuristic; n-gram ranking is a heuristic for "famous".
"""
from __future__ import annotations

import difflib
import json
import math
import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass, field
from functools import lru_cache

import pandas as pd

from fed_decoder import config
from fed_decoder.analysis.diff import sentences as _split_sentences
from fed_decoder.data import store

EDIT_THRESHOLD = 0.6
MIN_RUN = 4
TRIM = 240

# Unscheduled / intermeeting statements in the archive (Fed calendar, 2000-2020).
# 2020-03-15 replaced the scheduled March 17-18 meeting, so it counts as scheduled.
UNSCHEDULED_DATES = frozenset({
    "2001-01-03", "2001-04-18", "2001-09-17",
    "2007-08-10", "2007-08-17",
    "2008-01-22", "2008-03-11", "2008-10-08",
    "2010-05-09",
    "2019-10-11",
    "2020-03-03", "2020-03-23",
})

STOPWORDS = frozenset("""
a about above after again against all also am an and any are as at be because been before being
below between both but by can could did do does doing down during each few for from further had
has have having he her here hers him his how i if in into is it its itself just may might more most
much must no nor not now of off on once only or other our out over own same shall she should so
some such than that the their them then there these they this those through to too under until
up upon very was we were what when where whether which while who whom why will with would you
your per via within without toward towards amid among around since also yet
across afterwards almost alone along already although always another anyone anything back became
become becomes becoming beforehand behind beside besides beyond cannot due either else elsewhere
enough etc even ever every everything except first former full get give go hence however indeed
keep last latter least less made many meanwhile moreover mostly move namely neither never
nevertheless next none nothing often one others otherwise part perhaps put rather see seem seemed
seems several show side something sometimes still take therefore thereby though thus together two
three well whereas whole
""".split())
# Sentences that talk about the policy rate / stance (weight 1) or inflation (weight 0.6):
# signature phrases live in forward guidance and in the inflation characterization.
_GUIDANCE = re.compile(
    r"federal funds rate|target range|policy accommodation|accommodative|firming|stance of monetary policy"
    r"|normaliz|remov"
)
INFLATION_WEIGHT = 0.6
ERA_GAP = 4  # runs separated by fewer than this many absent scheduled meetings form one era
_INTERNAL_OK = frozenset({"of", "and"})
_NUMERIC_WORDS = frozenset({"percent", "percentage", "point", "points", "basis", "bps", "billion", "trillion", "million"})
_MONTHS = frozenset("january february march april may june july august september october november december".split())

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—―−"), "-")
_QUOTES = {ord("‘"): "'", ord("’"): "'", ord("‛"): "'", ord("“"): '"', ord("”"): '"',
           ord(" "): " ", ord("⁄"): "/"}
_VULGAR = {"¼": "1/4", "½": "1/2", "¾": "3/4", "⅛": "1/8", "⅜": "3/8",
           "⅝": "5/8", "⅞": "7/8", "⅓": "1/3", "⅔": "2/3"}
_VULGAR_RE = re.compile(r"(\d?)\s*([" + "".join(_VULGAR) + "])")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")
_NUM = re.compile(r"(?<![\d/.])(?:(\d+(?:\.\d+)?)(?:[\s-]+(\d+)/(\d+))?|(\d+)/(\d+))(?![\d/])")
_TOKEN = re.compile(r"\d+(?:\.\d+)?|[a-z]+")
_FOOTNOTE = re.compile(r"(?<=[a-z]\.)\d{1,2}(?=\s|$)")

_VOTE_RE = re.compile(
    r"^(voting\b|governor\s+[A-Z]|president\s+[A-Z]|(mr|ms|mrs)\.\s+[A-Z])"
    r"|\bvoting (for|against|in favor|\(by notation\))\b"
    r"|approved the following statement for release by a",
    re.I,
)
_NAME_LIST = re.compile(r"(?:[A-Z]\.\s[A-Z][a-z]+(?:,\s(?:Jr|Sr)\.)?[;,]\s.*){3}")
_BOILER_RE = re.compile(
    r"discount rate|board of governors (\w+ )?(approved|also decided|voted)|federal reserve board approved"
    r"|boards? of directors of|in taking (this|the discount rate) action"
    r"|website|\bfollowing websites?\b|\bpdf\b|frequently asked questions|\bfaqs?\b|return to text"
    r"|implementation note|media inquiries|for (immediate )?release|release date|press release"
    r"|more information (can|may|about|regarding)|further details on these arrangements"
    r"|^the board (also )?(established|approved|voted)",
    re.I,
)


# --------------------------------------------------------------------------- text helpers
def normalize(text: str) -> str:
    """Matching key: lower-case word/number tokens with numbers in canonical decimal form."""
    return " ".join(tokens(text))


def tokens(text: str) -> list[str]:
    t = text.translate(_DASHES).translate(_QUOTES)
    t = _VULGAR_RE.sub(lambda m: (m.group(1) + "-" if m.group(1) else " ") + _VULGAR[m.group(2)], t)
    t = unicodedata.normalize("NFKC", t)
    t = _THOUSANDS.sub("", t)

    def canon(m: re.Match) -> str:
        if m.group(4):
            v = int(m.group(4)) / int(m.group(5))
        else:
            v = float(m.group(1))
            if m.group(2):
                v += int(m.group(2)) / int(m.group(3))
        return f" {v:g} "

    t = _NUM.sub(canon, t).lower()
    return _TOKEN.findall(t)


def _sentences(text: str) -> list[str]:
    raw = _split_sentences(_FOOTNOTE.sub("", text))
    out: list[str] = []
    for s in raw:
        if out and re.search(r"\b[ap]\.m\.$", out[-1]):
            out[-1] = out[-1] + " " + s
        else:
            out.append(s)
    return out


def _classify(sentence: str, paragraph_kind: str | None) -> str:
    if paragraph_kind in ("vote", "boilerplate"):
        return paragraph_kind
    if _VOTE_RE.search(sentence) or _NAME_LIST.search(sentence):
        return "vote"
    if _BOILER_RE.search(sentence):
        return "boilerplate"
    s = sentence.rstrip()
    if not s.endswith((".", "?", "!", ":", '"', "'", "”")) or not tokens(s):
        return "boilerplate"  # headings, link labels, truncated fragments
    if re.match(r"^\d+\.\s", s):
        return "boilerplate"  # footnote body
    return "policy"


def _trim(text: str, n: int = TRIM) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def _informative(gram: tuple[str, ...]) -> bool:
    if gram[0] in STOPWORDS or gram[-1] in STOPWORDS:
        return False
    for w in gram:
        if w[0].isdigit() or w in _MONTHS or w in _NUMERIC_WORDS:
            return False
        if len(w) < 2:
            return False
    if any(w in STOPWORDS and w not in _INTERNAL_OK for w in gram[1:-1]):
        return False
    if len(gram) == 1 and len(gram[0]) < 4:
        return False
    return True


_CLAUSE = re.compile(r"[,;:()\[\]\"]|\s[-\u2013\u2014]+\s|\u2014|--")


def _clauses(text: str) -> list[tuple[str, ...]]:
    """Token tuples per clause: n-grams never straddle a comma, semicolon, dash or bracket."""
    text = _THOUSANDS.sub("", text)
    return [t for t in (tuple(tokens(c)) for c in _CLAUSE.split(text)) if t]


def _grams(text: str) -> list[tuple[str, ...]]:
    out = []
    for t in _clauses(text):
        for n in range(1, 5):
            out.extend(t[i:i + n] for i in range(len(t) - n + 1))
    return out


def _contains(big: tuple[str, ...], small: tuple[str, ...]) -> bool:
    n = len(small)
    return n < len(big) and any(big[i:i + n] == small for i in range(len(big) - n + 1))


# --------------------------------------------------------------------------- archive
@dataclass(frozen=True)
class _Sent:
    text: str
    kind: str
    key: str
    toks: tuple[str, ...]


@dataclass
class _Stmt:
    date: pd.Timestamp
    iso: str
    scheduled: bool
    sents: list[_Sent]
    keys: set[str] = field(default_factory=set)
    grams: set[tuple[str, ...]] = field(default_factory=set)
    streak: dict[str, tuple[int, int]] = field(default_factory=dict)  # key -> (streak, since_idx)


@dataclass
class _Archive:
    stmts: list[_Stmt]
    index: dict[str, int]
    chain: list[list[int]]          # previous statements to compare with, newest first
    sched_prefix: list[int]         # number of scheduled statements before position i
    first_seen: dict[str, int]
    gram_index: dict[tuple[str, ...], list[int]]


def _unscheduled_dates(dates: list[str]) -> set[str]:
    out = {d for d in dates if d in UNSCHEDULED_DATES}
    try:
        cal = {m["date"] for m in json.loads((config.DATA_DIR / "calendar.json").read_text())["meetings"]}
    except Exception:
        cal = set()
    if cal:
        lo, hi = min(cal), max(cal)
        out |= {d for d in dates if lo <= d <= hi and d not in cal}
    return out


def _parse(text: str) -> list[_Sent]:
    out: list[_Sent] = []
    for para in text.split("\n"):
        if not para.strip():
            continue
        # footnote paragraphs ("1. The Open Market Desk will ... Return to text")
        pkind: str | None = "boilerplate" if re.match(r"^\s*\d{1,2}\.\s", para) else None
        for j, s in enumerate(_sentences(para)):
            kind = _classify(s, pkind)
            if j == 0 and kind == "vote":
                pkind = "vote"
            toks = tuple(tokens(s))
            out.append(_Sent(s, kind, " ".join(toks), toks))
    return out


@lru_cache(maxsize=1)
def _archive() -> _Archive:
    df = store.statements()
    isos = [d.date().isoformat() for d in df["meeting_date"]]
    unsched = _unscheduled_dates(isos)
    stmts: list[_Stmt] = []
    for d, iso, text in zip(df["meeting_date"], isos, df["statement_text"]):
        st = _Stmt(pd.Timestamp(d), iso, iso not in unsched, _parse(str(text or "")))
        st.keys = {s.key for s in st.sents if s.key}
        for s in st.sents:
            if s.kind == "policy":
                st.grams.update(_grams(s.text))
        stmts.append(st)

    chain: list[list[int]] = []
    for i in range(len(stmts)):
        c: list[int] = []
        for j in range(i - 1, -1, -1):
            c.append(j)
            if stmts[j].scheduled:
                break
        chain.append(c)

    first_seen: dict[str, int] = {}
    for i, st in enumerate(stmts):
        for k in st.keys:
            first_seen.setdefault(k, i)
            prev = next((j for j in chain[i] if k in stmts[j].keys), None)
            if prev is None:
                st.streak[k] = (1, i)
            else:
                n, since = stmts[prev].streak[k]
                st.streak[k] = (n + 1, since)

    sched_prefix = [0]
    for st in stmts:
        sched_prefix.append(sched_prefix[-1] + int(st.scheduled))

    gram_index: dict[tuple[str, ...], list[int]] = {}
    for i, st in enumerate(stmts):
        for g in st.grams:
            gram_index.setdefault(g, []).append(i)

    return _Archive(stmts, {s.iso: i for i, s in enumerate(stmts)}, chain, sched_prefix, first_seen, gram_index)


def _idx(meeting_date) -> int:
    a = _archive()
    iso = pd.Timestamp(meeting_date).date().isoformat()
    if iso not in a.index:
        raise KeyError(f"no statement for {iso}")
    return a.index[iso]


def _runs(present: list[int]) -> list[tuple[int, int, int]]:
    """Maximal runs (start_idx, end_idx, n_present); unscheduled gaps don't break a run."""
    a = _archive()
    runs: list[tuple[int, int, int]] = []
    for i in present:
        if runs:
            s, e, n = runs[-1]
            if a.sched_prefix[i] - a.sched_prefix[e + 1] == 0:  # only unscheduled in between
                runs[-1] = (s, i, n + 1)
                continue
        runs.append((i, i, 1))
    return runs


def _next_scheduled(i: int) -> int | None:
    stmts = _archive().stmts
    return next((j for j in range(i + 1, len(stmts)) if stmts[j].scheduled), None)


# --------------------------------------------------------------------------- 1. sentence ages
@lru_cache(maxsize=512)
def _sentence_ages(i: int) -> tuple[dict, ...]:
    a = _archive()
    st = a.stmts[i]
    prev_keys: set[str] = set().union(*(a.stmts[j].keys for j in a.chain[i])) if a.chain[i] else set()
    out = []
    for s in st.sents:
        n, since = st.streak.get(s.key, (1, i))
        row = {"text": s.text, "kind": s.kind, "status": "new", "streak": n, "since": a.stmts[since].iso,
               "first_seen": a.stmts[a.first_seen.get(s.key, i)].iso}
        if s.key and s.key in prev_keys:
            row["status"] = "unchanged"
        elif a.chain[i]:
            group = s.kind == "policy"
            best, best_r = None, 0.0
            sm = difflib.SequenceMatcher(None, autojunk=False)
            sm.set_seq2(s.toks)
            for j in a.chain[i]:
                for p in a.stmts[j].sents:
                    if (p.kind == "policy") != group:
                        continue
                    sm.set_seq1(p.toks)
                    if sm.real_quick_ratio() <= best_r or sm.quick_ratio() <= best_r:
                        continue
                    r = sm.ratio()
                    if r > best_r:
                        best, best_r = p, r
            if best is not None and best_r >= EDIT_THRESHOLD:
                row["status"] = "edited"
                row["previous_text"] = best.text
        out.append(row)
    return tuple(out)


def sentence_ages(meeting_date) -> list[dict]:
    """Every sentence of that meeting's statement, in order, with its age.

    Keys: text, kind ('policy'|'vote'|'boilerplate'), status ('new'|'edited'|'unchanged'),
    streak (consecutive meetings, incl. this one, with an essentially identical sentence),
    since (ISO date the streak began), first_seen (earliest ISO date anywhere in the
    archive), and previous_text for 'edited'. Raises KeyError for an unknown date.
    """
    return [dict(r) for r in _sentence_ages(_idx(meeting_date))]


# --------------------------------------------------------------------------- 2. phrase history
def _target_high_asof(when: pd.Timestamp) -> float | None:
    gt = _gt()
    pos = bisect_right(gt[0], when) - 1
    return None if pos < 0 else gt[1][pos]


@lru_cache(maxsize=1)
def _gt() -> tuple[list[pd.Timestamp], list[float]]:
    g = store.ground_truth()
    return list(g["meeting_date"]), [float(x) for x in g["target_high"]]


def _rate_after(i: int, event: str) -> dict:
    a = _archive()
    d = a.stmts[i].date
    last = _gt()[0][-1]
    base = _target_high_asof(d)
    row: dict = {"event": event, "date": a.stmts[i].iso, "target_high": base}
    for months in (6, 12):
        fut = d + pd.DateOffset(months=months)
        if base is None or fut > last:
            row[f"change_{months}m"] = None
        else:
            row[f"change_{months}m"] = round(_target_high_asof(fut) - base, 2)
    return row


def _find_sentence(st: _Stmt, pat: str) -> str | None:
    for s in st.sents:
        if s.kind == "policy" and pat in f" {s.key} ":
            return s.text
    return None


@lru_cache(maxsize=256)
def _phrase_history(key: str) -> dict:
    a = _archive()
    pat = f" {key} "
    present = [i for i, st in enumerate(a.stmts) if any(s.kind == "policy" and pat in f" {s.key} " for s in st.sents)]
    res: dict = {"phrase": key, "n_meetings": len(present), "first": None, "last": None, "spans": [],
                 "total_meetings": len(a.stmts), "example": None, "last_example": None, "after": []}
    if not present:
        return res
    runs = _runs(present)
    res.update(
        first=a.stmts[present[0]].iso,
        last=a.stmts[present[-1]].iso,
        spans=[{"start": a.stmts[s].iso, "end": a.stmts[e].iso, "n_meetings": n} for s, e, n in runs],
        example=_trim(_find_sentence(a.stmts[present[0]], pat) or ""),
        last_example=_trim(_find_sentence(a.stmts[present[-1]], pat) or ""),
    )
    after = []
    for s, e, _ in runs:
        after.append(_rate_after(s, "entered"))
        nxt = _next_scheduled(e)
        if nxt is not None:
            after.append(_rate_after(nxt, "dropped"))
    res["after"] = after
    return res


def phrase_history(phrase: str) -> dict:
    """Where a phrase appears in policy text across all statements.

    Returns phrase, n_meetings, first, last, spans [{start, end, n_meetings}],
    total_meetings, example, last_example, and after: for each span's first meeting
    ("entered") and the first scheduled meeting after it ended ("dropped"), the change in
    the target-range upper bound over the next 6 and 12 months (percentage points; None
    when that future is not in the data yet). Raises ValueError for phrases under 3
    characters or with no word/number content.
    """
    if not isinstance(phrase, str) or len(phrase.strip()) < 3:
        raise ValueError("phrase must be at least 3 characters")
    key = normalize(phrase)
    if not key:
        raise ValueError("phrase has no words or numbers")
    out = dict(_phrase_history(key))
    out["phrase"] = " ".join(phrase.split())
    out["spans"] = [dict(s) for s in out["spans"]]
    out["after"] = [dict(x) for x in out["after"]]
    return out


# --------------------------------------------------------------------------- 3. notable phrases
def _eras(runs: list[tuple[int, int, int]]) -> list[tuple[int, int, int]]:
    a = _archive()
    out: list[tuple[int, int, int]] = []
    for s, e, k in runs:
        if out and a.sched_prefix[s] - a.sched_prefix[out[-1][1] + 1] < ERA_GAP:
            out[-1] = (out[-1][0], e, out[-1][2] + k)
        else:
            out.append((s, e, k))
    return out


def _contexts(g: tuple[str, ...], present: list[int]) -> tuple[float, int]:
    """(guidance share, number of distinct sentences) over the phrase's policy uses."""
    a = _archive()
    pat = f" {' '.join(g)} "
    total, weight, keys = 0, 0.0, set()
    for i in present:
        for s in a.stmts[i].sents:
            if s.kind == "policy" and pat in f" {s.key} ":
                total += 1
                keys.add(s.key)
                weight += 1.0 if _GUIDANCE.search(s.key) else (INFLATION_WEIGHT if "inflation" in s.toks else 0.0)
    return (weight / total if total else 0.0), len(keys)


@lru_cache(maxsize=8)
def _notable(min_run: int = MIN_RUN) -> tuple[dict, ...]:
    a = _archive()
    N = len(a.stmts)
    cand: dict[tuple[str, ...], tuple[list[int], list[tuple[int, int, int]]]] = {}
    for g, present in a.gram_index.items():
        if len(present) < min_run or not _informative(g):
            continue
        runs = _runs(present)
        if max(r[2] for r in runs) < min_run:
            continue
        if len(g) == 1 and len(_eras(runs)) < 3:
            continue  # single words only when the Fed kept coming back to them
        cand[g] = (present, runs)

    # Collapse a phrase into a longer informative one that carries >= 90% of its uses.
    by_len = sorted(cand, key=len, reverse=True)
    absorbed: set[tuple[str, ...]] = set()
    for g in by_len:
        n = len(cand[g][0])
        for big in by_len:
            if len(big) <= len(g):
                break
            if big not in absorbed and _contains(big, g) and len(cand[big][0]) >= 0.9 * n:
                absorbed.add(g)
                break

    brevity = (0.0, 1.0, 1.0, 0.6, 0.4)
    scored = []
    for g, (present, runs) in cand.items():
        if g in absorbed:
            continue
        n = len(present)
        L = max(r[2] for r in runs)
        guidance, distinct = _contexts(g, present)
        score = (L ** 0.75 * (L / n) ** 0.5 * math.log(N / n) ** 2 * guidance ** 2
                 * math.log(1 + distinct) * brevity[len(g)])
        if score > 0:
            scored.append((score, g, present, runs))
    scored.sort(key=lambda x: (-x[0], x[1]))

    chosen: list[dict] = []
    picked: list[tuple[tuple[str, ...], set[int]]] = []
    for score, g, present, runs in scored:
        ps = set(present)
        if any((_contains(h, g) or _contains(g, h)) and len(ps & hs) >= 0.8 * min(len(ps), len(hs))
               for h, hs in picked):
            continue
        picked.append((g, ps))
        last = present[-1]
        chosen.append({
            "phrase": " ".join(g),
            "spans": [{"start": a.stmts[s].iso, "end": a.stmts[e].iso, "n_meetings": k} for s, e, k in runs],
            "first": a.stmts[present[0]].iso,
            "last": a.stmts[last].iso,
            "n_meetings": len(present),
            "still_in_use": _next_scheduled(last) is None,
            "score": round(score, 2),
        })
        if len(chosen) >= 200:
            break
    return tuple(chosen)


def notable_phrases(limit: int = 12, min_run: int = MIN_RUN) -> list[dict]:
    """The Fed's signature phrases, discovered automatically (see module docstring).

    Each item: phrase, spans [{start, end, n_meetings}], first, last, n_meetings,
    still_in_use (in the latest scheduled statement), score.
    """
    return [{**d, "spans": [dict(s) for s in d["spans"]]} for d in _notable(max(1, int(min_run)))[: max(0, int(limit))]]


def _run_len(g: tuple[str, ...], i: int) -> int:
    """Length of the phrase's run (consecutive-meeting rule) that contains statement i."""
    for s, e, k in _runs(_archive().gram_index.get(g, [])):
        if s <= i <= e:
            return k
    return 0


def _dedupe_ranked(grams: set[tuple[str, ...]], cap: int, at: int, order: dict[tuple[str, ...], int]) -> list[str]:
    """Most salient first (length of the run it starts/ends x rarity in the archive),
    then longest, then text order; a phrase nested in (or containing) a chosen one is
    skipped."""
    a = _archive()
    N = len(a.stmts)

    def salience(g: tuple[str, ...]) -> float:  # long-lived but rare in the archive
        return _run_len(g, at) * math.log(N / max(1, len(a.gram_index.get(g, ()))))

    ranked = sorted(grams, key=lambda g: (-salience(g), -len(g), order.get(g, 0), g))
    out: list[tuple[str, ...]] = []
    for g in ranked:
        if any(_contains(h, g) or _contains(g, h) for h in out):
            continue
        out.append(g)
        if len(out) >= cap:
            break
    return [" ".join(g) for g in out]


def _order(st: _Stmt) -> dict[tuple[str, ...], int]:
    pos: dict[tuple[str, ...], int] = {}
    k = 0
    for s in st.sents:
        if s.kind == "policy":
            for g in _grams(s.text):
                pos.setdefault(g, k)
                k += 1
    return pos


@lru_cache(maxsize=512)
def _changed(i: int, cap: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
    a = _archive()
    st = a.stmts[i]
    cur = {g for g in st.grams if _informative(g)}
    if not a.chain[i]:
        return (), ()
    union = set().union(*(a.stmts[j].grams for j in a.chain[i]))
    ref_i = a.chain[i][0] if not st.scheduled else a.chain[i][-1]
    ref = {g for g in a.stmts[ref_i].grams if _informative(g)}
    entered = _dedupe_ranked(cur - union, cap, i, _order(st))
    dropped = _dedupe_ranked(ref - st.grams, cap, ref_i, _order(a.stmts[ref_i]))
    return tuple(entered), tuple(dropped)


def phrases_changed_at(meeting_date, cap: int = 8) -> dict:
    """Informative n-grams (same filters as ``notable_phrases``) that entered (in this
    statement, absent from the previous one) and dropped (in the previous statement,
    absent now). Ordered by how long the phrase went on to last (entered) or had lasted
    (dropped) times its rarity in the archive, then longest first; nested duplicates removed; at most ``cap`` each."""
    i = _idx(meeting_date)
    a = _archive()
    entered, dropped = _changed(i, cap)
    prev = (a.chain[i][0] if not a.stmts[i].scheduled else a.chain[i][-1]) if a.chain[i] else None
    return {"meeting_date": a.stmts[i].iso, "previous": a.stmts[prev].iso if prev is not None else None,
            "entered": list(entered), "dropped": list(dropped)}


# --------------------------------------------------------------------------- 4. summary
def summary_for(meeting_date) -> dict:
    """Headline numbers for a card (policy sentences only)."""
    rows = [r for r in _sentence_ages(_idx(meeting_date)) if r["kind"] == "policy"]
    counts = {k: sum(r["status"] == k for r in rows) for k in ("new", "edited", "unchanged")}
    longest = None
    if rows:
        top = max(rows, key=lambda r: (r["streak"], -rows.index(r)))
        longest = {"text": _trim(top["text"], 160), "streak": top["streak"], "since": top["since"]}
    return {
        "meeting_date": pd.Timestamp(meeting_date).date().isoformat(),
        "n_sentences": len(rows),
        **counts,
        "longest_running": longest,
        "share_unchanged": round(counts["unchanged"] / len(rows), 3) if rows else 0.0,
    }


__all__ = ["sentence_ages", "phrase_history", "notable_phrases", "phrases_changed_at", "summary_for", "normalize",
           "tokens", "EDIT_THRESHOLD", "UNSCHEDULED_DATES"]
