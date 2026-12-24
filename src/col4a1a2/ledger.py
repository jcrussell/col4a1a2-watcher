"""A durable record of every paper the project has considered.

The published table is a numerator. Without a denominator nobody can tell
"absent because nobody looked" from "looked and found nothing". The ledger
records every candidate, including the classes no other file sees: Europe PMC
hits with no PMID, anything cut by `--max-search`, and everything the
open-access filter drops before triage runs.

Design choices and why:

**Append-only, folded on read.** Every JSONL in this project works that way.
Three commands read-modify-rewriting one file loses rows on interleave, and a
rewrite is a migration, not an update (`col4a1a2 check` enforces that).

**Folded by `written_at`, not by position.** The file is tracked, and
`.gitattributes` gives it a union merge driver so an end-of-file conflict
resolves by concatenation. But git's union driver orders lines by which side is
"ours", so a position-based last-wins fold would give different state depending
on merge direction. The model-answer caches (`extract/cache.py`) fold by
`written_at` for the same reason.

**Identity has a fallback.** The class this exists for has no PMID, so "one row
per PMID" would be structurally unable to record it. Falls back to DOI, then to
a hash of the title, with `identity_kind` saying which.

**No article text.** Identity and metadata only -- no abstracts, no body, no
quotes -- for size and purpose rather than licence. This is the denominator,
one row per candidate over thousands of candidates, and the evidence lives in
the extraction and challenge files. Those are tracked too and do carry verbatim
quotes, because a single sentence with its citation is exactly what this
project publishes; what is never tracked is a whole article text, which is both
somebody else's bytes and three orders of magnitude larger.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from pathlib import Path

from col4a1a2 import jsonl
from col4a1a2.digest import sha256_text

log = logging.getLogger("col4a1a2")

LEDGER_VERSION = 1

# Where a candidate left the pipeline. Empty means it is still in play.
#
# `limit` is deliberately absent, as are `rank` and `limit_at`. `--limit` is
# which papers a *run* selected, not where a candidate left the pipeline; stored
# here, a later, narrower run would overwrite the dispositions of papers already
# extracted. Pending work is derivable instead: triage kept it and no
# extraction exists.
#
# `oa_filter` and `no_metadata` are separate so that a paper nobody looked up is
# never recorded as closed access: `oa_filter` means Europe PMC says the paper
# is not open access, `no_metadata` means its metadata was never retrieved, so
# nothing is known. Only `papers fetch --oa-only` sets `oa_filter`, and any
# later sighting by a fetch without that flag clears it: a paper still marked
# was found by a filtered fetch and by no search since. Closed-access papers
# are otherwise triaged and read from their abstracts like any other.
DROPPED_AT = ("", "no_pmid", "oa_filter", "no_metadata")

# Furthest point reached. Reporting only: a paper whose text later grows is
# still `extracted` yet needs re-extracting, so selection must key on the text
# hash and never on this.
STAGES = ("candidate", "triaged", "fetched", "extracted", "challenged")

_STAGE_RANK = {s: i for i, s in enumerate(STAGES)}


def has_extraction(state: dict) -> bool:
    """Reached extraction, whether or not a challenge has since run.

    Testing `stage == "extracted"` instead would read every challenged paper
    as never extracted, because the fold keeps the furthest stage, and a
    later snapshot would re-extract all of them at full price.
    """
    return _STAGE_RANK.get(state.get("stage") or "", -1) >= _STAGE_RANK["extracted"]


def identify(pmid: str | None, doi: str | None, title: str | None) -> tuple[str, str]:
    """A stable key for a candidate, and which kind of key it is."""
    if pmid:
        return str(pmid), "pmid"
    if doi:
        return str(doi).lower(), "doi"
    norm = " ".join((title or "").split()).casefold()
    if norm:
        return sha256_text(norm)[:16], "title_sha256"
    return "", "unknown"


def fold_rows(rows: list[dict]) -> dict[str, dict]:
    """Current state per identity: merge events in `written_at` order.

    Order-independent by construction, so a union merge in git cannot change
    the result. Later events overwrite the fields they carry and leave the
    rest, and `stage` only ever advances.
    """
    out: dict[str, dict] = {}
    for row in sorted(rows, key=lambda r: (r.get("written_at", ""), r.get("identity", ""))):
        if row.get("identity"):
            _merge_event(out.setdefault(row["identity"], {}), row)
    return out


TEXT_FACTS = ("abstract_only", "has_abstract")


def fetched_texts(rows: list[dict]) -> dict[tuple[str, str], dict]:
    """What each fetched text was, keyed on (identity, text hash): whether it
    was the title and abstract alone, and whether it had an abstract at all.

    Recorded by `papers fetch` from what it assembled. The model's own
    `input_was_abstract_only` is no substitute: it has claimed abstract-only
    for papers it read in full. The newest event wins per fact, so a later
    fetch can correct one; events from before a fact existed carry None and
    leave it unknown.
    """
    out: dict[tuple[str, str], dict] = {}
    for r in sorted(rows, key=lambda r: r.get("written_at", "")):
        if r.get("stage") == "fetched" and r.get("text_sha256"):
            facts = out.setdefault((r["identity"], r["text_sha256"]), dict.fromkeys(TEXT_FACTS))
            facts.update({k: r[k] for k in TEXT_FACTS if r.get(k) is not None})
    return out


READ_KINDS = ("full", "abstract", "title")


def read_kind(facts: dict | None) -> str:
    """What a fetched text was, as one word: `full`, `abstract` (title and
    abstract alone), `title` (a title with nothing under it), or `unknown` for a
    text fetched before those facts were recorded."""
    if not facts or facts.get("abstract_only") is None:
        return "unknown"
    if not facts["abstract_only"]:
        return "full"
    return "title" if facts.get("has_abstract") is False else "abstract"


# What each `paper_status` value means, for people reading the release.
STATUS_MEANINGS = {
    "extracted": "Read by the model, from the full text, the abstract or the title alone, and extracted",
    "kept_not_read": "Judged relevant; no open full text, so waiting to be read from its abstract",
    "kept_pending": "Judged relevant; open full text held, extraction pending",
    "not_relevant": "Judged not relevant, from title and abstract or from the open text's passages naming a gene",
    "not_triaged": "Not yet assessed",
    "dropped:no_pmid": "Found without a PubMed ID (mostly preprints); not assessed",
    "dropped:oa_filter": ("No open full text, and found only by an early fetch limited to papers that have one; "
                          "not assessed"),
    "dropped:no_metadata": "No metadata could be retrieved; not assessed",
}


def paper_status(state: dict, *, extracted: bool = False) -> str:
    """What became of a paper, as one word: the literature table's `status`.

    `kept_not_read` and `kept_pending` together are the backlog the ledger
    summary reports as `kept_not_extracted`: the first has no open full text
    and waits to be read from its abstract, the second has one and is waiting
    for `extractions run`.
    """
    triage = state.get("triage") or {}
    if state.get("dropped_at"):
        return f"dropped:{state['dropped_at']}"
    if extracted or has_extraction(state):
        return "extracted"
    if triage.get("keep"):
        return "kept_pending" if state.get("is_open_access") and state.get("has_pmcid") else "kept_not_read"
    return "not_relevant" if triage else "not_triaged"


def _merge_event(cur: dict, row: dict) -> None:
    """Fold one event into a paper's state: its fields overwrite, its stage only advances."""
    stage_old = cur.get("stage")
    # Failures are counted against one text. When a later event brings a
    # different text and no count of its own, the old count describes a text
    # the paper no longer has, and `needs_extraction` would try the new one.
    if row.get("text_sha256") and row["text_sha256"] != cur.get("text_sha256") and "attempts" not in row:
        cur.pop("attempts", None)
        cur.pop("last_error", None)
    cur.update({k: v for k, v in row.items() if k != "stage"})
    if row.get("stage") and _STAGE_RANK.get(row["stage"], -1) >= _STAGE_RANK.get(stage_old or "", -1):
        cur["stage"] = row["stage"]
    elif stage_old:
        cur["stage"] = stage_old


MAX_ATTEMPTS = 3


def is_wedged(state: dict) -> bool:
    """Extraction has failed on this paper's current text as often as it will be tried."""
    return (state.get("attempts") or 0) >= MAX_ATTEMPTS


def extraction_key(r: dict) -> tuple | None:
    """(identity, text hash, prompt version, requested model): what resume asks about."""
    if not (r.get("identity") and r.get("text_sha256") and r.get("prompt_version")):
        return None
    return (r["identity"], r["text_sha256"], r["prompt_version"], r.get("requested_model") or "")


def is_extraction(r: dict) -> bool:
    """A successful extraction event: the only kind resume may treat as done."""
    return r.get("stage") == "extracted" and not r.get("last_error") and extraction_key(r) is not None


@dataclass
class Ledger:
    path: Path
    rows: list[dict] = field(default_factory=list)
    appended: int = 0
    skipped_unchanged: int = 0

    def __post_init__(self) -> None:
        # Tolerant: a tracked file can be hand-edited or merge-resolved badly,
        # and one bad line must not break every command that reads it.
        self.rows.extend(jsonl.read_tolerant(self.path, what="ledger"))
        # Folded once at load so writers can skip rows that would change
        # nothing; otherwise every fetch re-appends a row per candidate and the
        # tracked file grows by thousands of rows a run.
        self._state = self.fold()
        # Resume is answered from the extraction events themselves, never from
        # the fold. The fold merges every event into one row per paper, so a
        # later `fetched` event at a new text hash overwrites `text_sha256` while
        # the stage and prompt version stay from the old extraction, and a paper
        # whose text has grown would read as already extracted at the new hash.
        self._extracted: set[tuple] = set()
        self._failures: dict[tuple, int] = {}
        for r in sorted(self.rows, key=lambda r: r.get("written_at", "")):
            self._index_extraction(r)

    def state(self, identity: str) -> dict:
        """One paper's folded state as of load and this run's writes; empty for a paper never recorded."""
        return self._state.get(identity) or {}

    def _index_extraction(self, r: dict) -> None:
        key = extraction_key(r)
        if key is None:
            return
        if is_extraction(r):
            self._extracted.add(key)
        elif r.get("last_error"):
            self._failures[key] = self._failures.get(key, 0) + 1

    def is_extracted(self, identity: str, text_sha256: str, prompt_version: str, requested_model: str) -> bool:
        """This exact text has an extraction under this prompt for this model."""
        return (identity, text_sha256, prompt_version, requested_model) in self._extracted

    def was_extracted(self, identity: str) -> bool:
        """Some text of this paper has an extraction, under any prompt."""
        return any(k[0] == identity for k in self._extracted)

    def failures(self, identity: str, text_sha256: str, prompt_version: str,
                 requested_model: str) -> int:
        return self._failures.get((identity, text_sha256, prompt_version, requested_model), 0)

    # ---------------------------------------------------------------- writing

    def record(self, **fields) -> dict:
        """Append one event. Callers pass only what they know."""
        identity = fields.get("identity")
        if not identity:
            raise ValueError("a ledger row needs an identity")
        row = {"identity": identity, "ledger_version": LEDGER_VERSION,
               "written_at": dt.datetime.now(dt.UTC).isoformat()}
        row.update({k: v for k, v in fields.items() if v is not None})
        for banned in ("text", "abstract", "body", "evidence_quotes"):
            if banned in row:
                raise ValueError(f"ledger rows must not carry {banned!r}: the file is tracked")
        # Validated here rather than by filename, so a ledger at any path is
        # checked, tests included.
        from col4a1a2.schemas import LedgerEvent

        LedgerEvent.model_validate(row)
        jsonl.append(self.path, row, validate=False)
        self.rows.append(row)
        self._index_extraction(row)
        _merge_event(self._state.setdefault(row["identity"], {}), row)
        self.appended += 1
        return row

    def record_candidate(self, *, pmid, doi, title, journal, first_pub_date,
                         is_open_access, has_pmcid, found_by, dropped_at="",
                         snapshot=None, citation=None) -> dict:
        identity, kind = identify(pmid, doi, title)
        if not identity:
            return {}
        prev_state = self._state.get(identity) or {}
        # A disposition says where a candidate left the pipeline, so it cannot be
        # applied to one that has since gone further: a paper already triaged,
        # fetched or extracted was plainly not dropped before triage. Without
        # this guard a re-run with narrower arguments silently re-drops work it
        # has already done, and the ledger -- the project's denominator -- then
        # cannot tell "unexamined" from "examined", which is the one thing it
        # exists to do.
        if dropped_at and _STAGE_RANK.get(prev_state.get("stage") or "", 0) > 0:
            dropped_at = prev_state.get("dropped_at") or ""
        # Nothing new to say about this candidate: skip rather than append. The
        # fold is unchanged either way, and the file stays a log of changes
        # rather than of runs.
        # Sources accumulate: a paper one run found by search and the next by
        # ClinVar was found by both.
        found = sorted(set(prev_state.get("found_by") or []) | set(found_by or [])) or None
        prev = prev_state or None
        if prev is not None and all(
            prev.get(k) == v for k, v in (
                ("dropped_at", dropped_at),
                ("is_open_access", bool(is_open_access)), ("has_pmcid", bool(has_pmcid)),
                ("found_by", found),
            )
        ):
            self.skipped_unchanged += 1
            return {}
        return self.record(
            identity=identity, identity_kind=kind, pmid=pmid, doi=doi,
            title=(title or "")[:300] or None, journal=journal,
            first_pub_date=first_pub_date, citation=citation,
            is_open_access=bool(is_open_access), has_pmcid=bool(has_pmcid),
            found_by=found,
            dropped_at=dropped_at, stage="candidate",
            snapshot=snapshot,
        )

    def record_triage(self, identity: str, triage: dict) -> dict:
        """Record a triage verdict, unless it is the verdict already recorded.

        Without the check every run would append one row per candidate,
        whatever the decision cache said.
        """
        prev = self._state.get(identity) or {}
        if prev.get("triage") == triage and prev.get("stage") in ("triaged", "fetched",
                                                                  "extracted", "challenged"):
            self.skipped_unchanged += 1
            return {}
        return self.record(identity=identity, stage="triaged", triage=triage)

    # ---------------------------------------------------------------- reading

    def fold(self) -> dict[str, dict]:
        return fold_rows(self.rows)

    def summary(self) -> dict:
        return {**summarize(self.fold()), "events": len(self.rows)}

    def needs_extraction(self, identity: str, text_sha256: str, prompt_version: str,
                         requested_model: str, *, max_attempts: int = MAX_ATTEMPTS) -> bool:
        """Freshness, not stage.

        True unless this exact text has been extracted under this prompt for
        this model. A paper extracted last month whose bundle arrives this
        month has grown new text and needs re-extracting, whatever its stage
        says. A paper that fails deterministically must stop being first in
        the queue forever, so failures at the same key are counted and give up
        at `max_attempts`.
        """
        key = (identity, text_sha256, prompt_version, requested_model)
        if key in self._extracted:
            return False
        return self._failures.get(key, 0) < max_attempts


def needs_review(state: dict) -> bool:
    """An ungrounded quote or a figure-sourced record (`verify.GroundingReport.needs_review`).

    Read from the counts, not the stored `needs_review`: events written before
    2026-12-14 folded the extractor's low confidence into that flag.
    """
    if "n_ungrounded" in state or "n_figure_sourced" in state:
        return bool(state.get("n_ungrounded") or state.get("n_figure_sourced"))
    return bool(state.get("needs_review"))


def summarize(state: dict[str, dict]) -> dict:
    """Paper counts over a folded ledger: what `col4a1a2 ledger`, `status` and the release all report."""
    by_stage: dict[str, int] = {}
    by_drop: dict[str, int] = {}
    for r in state.values():
        by_stage[r.get("stage", "candidate")] = by_stage.get(r.get("stage", "candidate"), 0) + 1
        d = r.get("dropped_at") or ""
        by_drop[d or "in_play"] = by_drop.get(d or "in_play", 0) + 1
    return {
        "identities": len(state),
        "by_stage": by_stage,
        "by_disposition": by_drop,
        "kept_by_gate": sum(1 for r in state.values() if (r.get("triage") or {}).get("keep")),
        "with_records": sum(1 for r in state.values() if (r.get("n_variants") or 0) > 0),
        "needs_review": sum(1 for r in state.values() if needs_review(r)),
        # The backlog: the gate wanted the paper and no extraction exists,
        # whether or not an open full text does. Reported so it cannot go
        # unnoticed.
        "kept_not_extracted": sum(
            1 for r in state.values() if paper_status(r) in ("kept_not_read", "kept_pending")),
        "wedged": sum(1 for r in state.values() if is_wedged(r)),
    }
