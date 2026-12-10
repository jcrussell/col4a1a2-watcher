"""Where each paper's first author is, as a derived row: `data/curated/affiliations.jsonl`.

    uv run col4a1a2 papers affiliations

The raw affiliation strings are never tracked: they are personal-adjacent text
(departments, sometimes an email address) that the release does not need. What
is tracked is what `geo.resolve` made of the first author's first affiliation:
the country, the words that named it, and how they were matched. Rows are keyed
by (pmid, `GEO_RESOLVER_VERSION`), so a resolver change appends a new set of
rows beside the old ones and needs no migration; the newest `written_at` per
key wins, as in every cache (`extract.cache.KeyedCache`).

Three outcomes are kept apart, because they mean different things on the page:
`resolved`; `unresolved` (a string we could not place); and `no_affiliation`
(Europe PMC's record has none). A paper whose metadata was filled in because
the Europe PMC lookup missed has nothing to say either way: it gets no row and
is counted as not looked up, never as having no affiliation.

Two writers: `papers fetch` records every PMID candidate it looked up, and
`papers affiliations` backfills offline from the newest snapshot holding each
ledger PMID. Neither makes a request.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from pathlib import Path

from col4a1a2 import geo, jsonl
from col4a1a2.extract.cache import KeyedCache

FILE = "affiliations.jsonl"
CONTENT = ("country", "matched", "method", "status")


class AffiliationLog(KeyedCache):
    KEY = ("pmid", "geo_version")
    WHAT = "affiliations"

    def current(self) -> dict[str, dict]:
        """The newest row per PMID under this resolver version."""
        return {k[0]: r for k, r in self.entries.items() if k[1] == geo.GEO_RESOLVER_VERSION}


def row_for(pmid: str, affiliation: str | None) -> dict:
    """One derived row; the affiliation string itself is not in it."""
    if not (affiliation or "").strip():
        r, status = geo.NONE, "no_affiliation"
    else:
        r = geo.resolve(affiliation)
        status = "resolved" if r.country else "unresolved"
    return {"pmid": pmid, "written_at": dt.datetime.now(dt.UTC).isoformat(), "geo_version": geo.GEO_RESOLVER_VERSION,
            "country": r.country, "matched": r.matched, "method": r.method, "status": status}


def looked_up(metadata_source: str | None) -> bool:
    return metadata_source == "europepmc"


def record(log: AffiliationLog, papers: Iterable[tuple[str, str | None, str | None]], *, what: str) -> dict:
    """Append a row per (pmid, affiliation, metadata_source) whose outcome changed.

    Returns the counts a manifest records: asked against resolved, as
    every batch lookup must report them.
    """
    counts = dict.fromkeys(("asked", "resolved", "unresolved", "no_affiliation", "not_looked_up",
                            "appended", "unchanged", "kept_resolved"), 0)
    seen: set[str] = set()
    for pmid, affiliation, source in papers:
        if not pmid or pmid in seen:
            continue
        seen.add(pmid)
        if not looked_up(source):
            counts["not_looked_up"] += 1
            continue
        row = row_for(pmid, affiliation)
        counts["asked"] += 1
        counts[row["status"]] += 1
        held = log.entries.get((pmid, geo.GEO_RESOLVER_VERSION))
        if held and all(held.get(k) == row[k] for k in CONTENT):
            counts["unchanged"] += 1
            continue
        # A record that has lost its affiliation does not erase what we knew.
        if held and held["status"] != "no_affiliation" and row["status"] == "no_affiliation":
            counts["kept_resolved"] += 1
            continue
        log.store(row)
        counts["appended"] += 1
    geo.warn_on_collapse(counts["asked"] - counts["no_affiliation"], counts["resolved"], what)
    return counts


def snapshot_papers(root: Path, pmids: set[str]) -> dict[str, tuple[str | None, str | None]]:
    """(affiliation, metadata_source) per PMID from the newest snapshot holding it, read-only,
    preferring the newest Europe PMC record over a newer filled-in one.

    Snapshots from before `metadata_source` was recorded lack it. There, a
    Europe PMC record is told from a filled-in one by its publication year,
    which every Europe PMC record carries and a fill-in never does. A torn or
    malformed line is skipped, as a live fetch may be appending to the newest.
    """
    out: dict[str, tuple[str | None, str | None]] = {}
    for path in sorted(root.glob("*/papers.jsonl")):  # dated names: later directories win
        for r in jsonl.read_tolerant(path, what="snapshot"):
            if r.get("pmid") not in pmids:
                continue
            source = r.get("metadata_source") or ("europepmc" if r.get("pub_year") else None)
            held = out.get(r["pmid"])
            if held and held[1] == "europepmc" and source != "europepmc":
                continue  # a later fill-in never hides the record Europe PMC gave
            out[r["pmid"]] = (r.get("affiliation"), source)
    return out
