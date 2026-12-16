"""Papers whose records leave the release: retracted upstream, or removed on request.

Two tracked inputs, one rule (`withdrawn`), read by `release build` offline:

- `data/curated/retractions.jsonl`: each paper with extraction records, as
  Europe PMC recorded it when `papers retractions` last looked. A row is
  appended the first time a paper is checked and whenever its status changes,
  so the newest row per PMID is its status and a paper with no row was never
  checked.
- `data/curated/suppressed.json`: papers a person took out on request, with
  a reason. Hand-written and schema-checked.

A retracted or suppressed paper's records are held back like any other
(`extract.rows.record_review` flags them), so `--all`, the funnel's held-back
table and `status` all show them and say why. The literature table keeps the
paper, with `withdrawn` saying which, so the denominator stays whole.

An expression of concern is recorded and not acted on: it is a journal's
warning, not a withdrawal, and the record still cites the paper.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from col4a1a2 import schemas

RETRACTIONS = "retractions.jsonl"
SUPPRESSED = "suppressed.json"
# What `withdrawn` returns for a paper, which is also the flag on its records.
RETRACTED, SUPPRESSED_FLAG = "retracted", "removed_on_request"


def status(pub_types: list[str], corrections: list[str]) -> str:
    """retracted, concern or none, from Europe PMC's publication types and comment-correction links.

    Either signal is enough for a retraction: PubMed tags the paper itself
    "Retracted Publication", and links it to the notice ("Retraction in").
    A paper that is itself a retraction notice ("Retraction of") is not the
    retracted paper, and is not marked.
    """
    types = {t.strip().lower() for t in pub_types or []}
    links = [c.lower() for c in corrections or []]
    if "retracted publication" in types or any(c.startswith("retraction in") for c in links):
        return "retracted"
    if any(c.startswith("expression of concern in") for c in links):
        return "concern"
    return "none"


def fold(rows: list[dict]) -> dict[str, dict]:
    """The newest row per PMID."""
    out: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: r["written_at"]):
        out[r["pmid"]] = r
    return out


def changes(old: list[dict], pmids: list[str], found: dict, *, now: str | None = None) -> list[dict]:
    """The rows to append: every PMID asked about whose status is new or changed.

    `found` is `europepmc.lookup_pmids`'s answer. A PMID it did not return is
    `unresolved`; a later run that resolves it appends its real status.
    """
    now = now or dt.datetime.now(dt.UTC).isoformat()
    current = fold(old)
    out = []
    for pmid in sorted(set(pmids), key=lambda p: (len(p), p)):
        m = found.get(pmid)
        if m is None:
            row = {"pmid": pmid, "status": "unresolved", "pub_types": [], "corrections": []}
        else:
            extra = m.extra or {}
            pub_types, corrections = list(extra.get("pubType") or []), list(extra.get("corrections") or [])
            row = {"pmid": pmid, "status": status(pub_types, corrections), "pub_types": pub_types,
                   "corrections": corrections}
        prev = current.get(pmid)
        if prev and all(prev[k] == row[k] for k in ("status", "pub_types", "corrections")):
            continue
        out.append({**row, "written_at": now})
    return out


def suppressed(curated: Path) -> list[dict]:
    path = curated / SUPPRESSED
    if not path.exists():
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    schemas.validate(path, doc)
    return doc["papers"]


def withdrawn(curated: Path, retraction_rows: list[dict]) -> dict[str, str]:
    """PMID -> `retracted` or `removed_on_request`, for every paper whose records the release leaves out."""
    out = {pmid: RETRACTED for pmid, r in fold(retraction_rows).items() if r["status"] == "retracted"}
    for p in suppressed(curated):
        out.setdefault(p["pmid"], SUPPRESSED_FLAG)
    return out
