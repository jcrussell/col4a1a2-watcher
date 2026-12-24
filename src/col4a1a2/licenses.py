"""The license each extracted paper is under, as Europe PMC records it.

`papers licenses` asks and appends to `data/curated/licenses.jsonl`; `release
build` reads it offline and publishes `article_license` beside every quote, so
a reader can tell which excerpts come from an article that permits reuse. It
holds nothing back: a short quote with its citation is published whatever the
license (`docs/sources.md`).

A paper Europe PMC has no license for is not an open one we failed to look up:
its row says so (`resolved`, with an empty `license`), and a paper with no row
was never asked about.
"""

from __future__ import annotations

import datetime as dt

LICENSES = "licenses.jsonl"
# What the last `papers licenses` run asked and got back, rewritten by each run.
MANIFEST = "licenses_manifest.json"


def fold(rows: list[dict]) -> dict[str, dict]:
    """The newest row per PMID."""
    return {r["pmid"]: r for r in sorted(rows, key=lambda r: r["written_at"])}


def changes(old: list[dict], pmids: list[str], found: dict, *, now: str | None = None) -> list[dict]:
    """The rows to append: every PMID asked about whose answer is new or changed.

    `found` is `europepmc.lookup_pmids`'s answer. A PMID it did not return is
    recorded as unresolved once, and never overwrites an earlier answer.
    """
    now = now or dt.datetime.now(dt.UTC).isoformat()
    current, out = fold(old), []
    for pmid in sorted(set(pmids), key=lambda p: (len(p), p)):
        m, prev = found.get(pmid), current.get(pmid)
        row = {"pmid": pmid, "resolved": m is not None,
               "license": str((m.extra or {}).get("license") or "").strip() if m else ""}
        if prev and (m is None or (prev["resolved"], prev["license"]) == (True, row["license"])):
            continue
        out.append({**row, "written_at": now})
    return out
