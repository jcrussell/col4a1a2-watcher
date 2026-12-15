"""Where the papers come from: first-author countries over four sets of papers.

Read from the tracked derived log (`affiliations.jsonl`) and nothing else, so
CI can build it. Each set says how many of its papers were asked about, placed,
not placed, had no affiliation, or were never looked up; the counts are one
country per paper, the first author's first affiliation. Countries are given
by what the affiliation text says, and the assignment is machine-derived and
not hand-checked: no spot-check rate exists for it, so none is claimed.
"""

from __future__ import annotations

import json
import math
from collections import Counter
from functools import cache
from pathlib import Path

from col4a1a2 import __version__, geo

# The funnel's paper steps, in its words and its order (the page opens on In the dataset). Found counts only papers with a
# PubMed ID: a paper without one has no Europe PMC record, so no affiliation.
SETS = (
    ("candidates", "Found via PubMed ID", ("Papers found with a PubMed ID ({n:,} of the {found:,} found; only these can have an "
                            "affiliation)")),
    ("extracted", "Read by the model", "Papers the model read"),
    ("published", "In the dataset", "Papers with at least one record in the dataset"),
)
ACCURACY = ("Countries are assigned by machine from the first author's first affiliation as Europe PMC gives it, "
            "and have not been checked by a person; no spot-check rate exists for them. Papers whose affiliation "
            "could not be placed are counted, not guessed.")
WORLD = Path(__file__).with_name("geo") / "world-110m.json"


@cache
def _drawn_names() -> dict[str, str]:
    return {c["iso"]: c["name"] for c in json.loads(WORLD.read_text(encoding="utf-8"))["countries"] if c["iso"]}


def display_name(code: str) -> str:
    """The map's own (Natural Earth) name for a country it draws, so the counts and the map agree;
    ISO's short name for one too small to draw."""
    return _drawn_names().get(code) or geo.name(code)


BORDERS = ("Boundaries follow Natural Earth's de facto depiction and imply no position. Map geometry: Natural Earth, "
           "public domain, through world-atlas, copyright 2013-2019 Michael Bostock, ISC license.")


def _nice(v: float) -> int:
    """The nearest of 1, 2, 5, 10, 20, 50, ... in log space."""
    if v <= 1:
        return 1
    k = math.floor(math.log10(v))
    return min((m * 10 ** k for m in (1, 2, 5, 10)), key=lambda c: abs(math.log(c) - math.log(v)))


def bins(top: int, n: int = 5) -> list[int]:
    """Lower bounds of up to `n` classes from 1 to `top`, evenly spaced in log, at round numbers."""
    out = [1]
    for i in range(1, n):
        b = _nice(top ** (i / n))
        if b > out[-1] and b <= top:
            out.append(b)
    return out


def build(members: dict[str, set[str]], rel, rows: dict[str, dict]) -> dict:
    """`members` is the release's `funnel.paper_sets`, so the map counts the
    funnel's papers; `rows` is the current derived row per PMID (`AffiliationLog.current()`)."""
    sets = []
    for key, label, what in SETS:
        pmids = members[key]
        what = what.format(n=len(pmids), found=len(rel.literature))
        status = Counter((rows.get(p) or {}).get("status", "not_looked_up") for p in pmids)
        counts = Counter(rows[p]["country"] for p in pmids if p in rows and rows[p]["status"] == "resolved")
        sets.append({
            "set": key, "label": label, "what": what, "n_papers": len(pmids),
            "n_asked": len(pmids) - status["not_looked_up"], "n_resolved": status["resolved"],
            "n_unresolved": status["unresolved"], "n_no_affiliation": status["no_affiliation"],
            "n_not_looked_up": status["not_looked_up"],
            "bins": bins(max(counts.values(), default=1)),
            "counts": dict(sorted(counts.items(), key=lambda kv: (-kv[1], display_name(kv[0])))),
        })
    present = sorted({c for s in sets for c in s["counts"]})
    return {
        "version": __version__, "data_as_of": rel.data_as_of, "notice": rel.notice(), "accuracy": ACCURACY,
        "borders": BORDERS, "geo_version": geo.GEO_RESOLVER_VERSION, "unit": "papers, by first author's country",
        "names": {c: display_name(c) for c in present},
        "sets": sets,
    }
