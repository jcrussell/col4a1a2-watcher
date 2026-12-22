"""Which stored rows count as current, defined once.

`extractions.jsonl` and `challenges.jsonl` accumulate rows from retired
prompts, comparison models (`extractions run --model X`), superseded text and
`--no-llm-cache` re-runs. Every reader needs the same answer to "which of these
is the result", and two copies of one such rule drift apart. So `cli` and
`check` import these and restate nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from col4a1a2 import jsonl
from col4a1a2.extract.challenge import (
    CHALLENGE_PROMPT_VERSION,
    IDENTITY_FIELDS,
    findings,
    record_key,
    records_digest,
    slim_records,
    still_stands,
)
from col4a1a2.extract.prompt import PROMPT_VERSION
from col4a1a2.extract.schema import COUNTS, ROUTES, upgrade


def is_current_extraction(row: dict, model: str) -> bool:
    """This prompt, the requested model, and a result rather than a failure."""
    return (not row.get("error") and row.get("prompt_version") == PROMPT_VERSION
            and row.get("requested_model") == model)


def latest_extractions(path: Path, model: str, *, snapshot: str | None = None) -> list[dict]:
    """One current row per PMID, the newest by `written_at`; with `snapshot`, only
    those whose newest row came from that snapshot.

    A paper re-extracted after its text grew, or re-run with `--no-llm-cache`,
    has more than one row; readers want the newest current result. The
    snapshot filter applies after the newest is chosen: applied before, it
    hands back a row a later snapshot has superseded, and `challenges run`
    reviewed 136 such rows on 2026-12-14 (`docs/measurements.md`).
    """
    by_pmid: dict[str, dict] = {}
    for r in sorted(jsonl.read(path), key=lambda r: r.get("written_at", "")):
        if is_current_extraction(r, model):
            by_pmid[r["pmid"]] = r
    return [r for r in by_pmid.values() if snapshot is None or r.get("snapshot") == snapshot]


@dataclass(frozen=True)
class Record:
    """One record of an extraction row. `raw` is it as stored, which its key and any digest are computed from;
    `variant` is it in the schema's current shape (`schema.upgrade`), which everything else reads."""

    key: str
    raw: dict
    variant: dict


def records(row: dict) -> list[Record]:
    """A row's records, whatever prompt version wrote them. Read records through this, never from the row."""
    return [Record(record_key(row["pmid"], i, v), v, upgrade(v))
            for i, v in enumerate((row.get("extraction") or {}).get("variants") or [])]


def variants(row: dict) -> list[dict]:
    return [r.variant for r in records(row)]


def review_records(row: dict) -> list[dict]:
    """An extraction row's records as the reviewer sees them."""
    return slim_records(row["pmid"], (row.get("extraction") or {}).get("variants") or [],
                        (row.get("grounding") or {}).get("figure_sourced") or [])


def records_digest_for(row: dict) -> str:
    return records_digest(review_records(row))


def is_current_challenge(row: dict, model: str) -> bool:
    return ((row.get("challenge_prompt_version") == CHALLENGE_PROMPT_VERSION or still_stands(row))
            and row.get("requested_model") == model)


def current_challenges(rows: list[dict], model: str) -> dict[tuple[str, str, str], dict]:
    """The newest current challenge per (pmid, text hash, records digest)."""
    out: dict[tuple[str, str, str], dict] = {}
    for r in sorted(rows, key=lambda r: r.get("written_at", "")):
        if is_current_challenge(r, model):
            out[(r["pmid"], r["text_sha256"], r["records_digest"])] = r
    return out


def challenge_for(extraction: dict, challenges: dict[tuple[str, str, str], dict]) -> dict | None:
    """The challenge that reviewed exactly these records on exactly this text.

    Matching on the PMID alone would attach a verdict about superseded records
    to the current ones whenever a paper is re-extracted.
    """
    return challenges.get((extraction["pmid"], extraction["text_sha256"], records_digest_for(extraction)))


def reviewer_verdict(key: str, challenge: dict | None, variant: dict | None = None) -> str:
    """What survived checking the reviewer's judgement of one record.

    A dispute counts only if its refuting quote grounds in the text (the
    report's `disputed`); one that does not is `dispute not grounded`. The
    others need no grounding, so they come from the verdict itself, as
    `challenge.findings` reads it. A record the reviewer skipped is `not
    reviewed`, and so is one whose verdict disagrees with its own lists or that
    was judged more than once, differently: no rule says which to believe
    (`challenge.check` marks the report `incomplete`).
    """
    if not challenge:
        return "not reviewed"
    found = _finding(key, challenge, variant)
    if found is None:
        return "not reviewed"
    if found[0] == "disputed":
        rep = challenge.get("report") or {}
        return "disputed" if key in (rep.get("disputed") or []) else "dispute not grounded"
    return found[0].replace("_", " ")


def _finding(key: str, challenge: dict | None, variant: dict | None) -> tuple[str, list[str], list[str]] | None:
    """The one finding on a record (`challenge.findings`), or None if there is none or they differ.

    A field the record leaves empty is not a fault, so a reviewer who calls one unsettled is not listened to on it:
    with nothing else at issue, the record is upheld.
    """
    mine = [findings(v) for v in _verdicts_for(key, challenge)]
    if not mine or mine[0] is None or any(m != mine[0] for m in mine):
        return None
    verdict, wrong, open_ = mine[0]
    if variant is not None:
        open_ = [f for f in open_ if any(variant.get(c) not in (None, "", []) for c in UNSETTLED_COLUMNS.get(f, (f,)))]
        if verdict == "unverifiable" and not open_:
            verdict = "upheld"
    return verdict, wrong, open_


def _verdicts_for(key: str, challenge: dict | None) -> list[dict]:
    return [v for v in ((challenge or {}).get("challenge") or {}).get("verdicts") or [] if v.get("record_key") == key]


def is_figure_sourced(variant: dict, grounding: dict) -> bool:
    """Supported by a model's transcription of a figure, or named nowhere else (`verify.ground`)."""
    return variant["variant_as_written"] in (grounding.get("figure_sourced") or [])


def review_flags(variant: dict, grounding: dict, verdict: str, *, duplicate: bool = False) -> list[str]:
    """Why a record needs a human, or nothing. The review queue and the release share this.

    What the review could not settle is not among them: an abstention holds
    nothing back (`completeness`).
    """
    flags = []
    if is_figure_sourced(variant, grounding):
        flags.append("figure-sourced")
    if any(u[0] == variant["variant_as_written"] for u in grounding.get("ungrounded") or []):
        flags.append("ungrounded-quote")
    if verdict == "disputed":
        flags.append("disputed")
    if verdict == NOT_A_CARRIER:
        flags.append(NOT_A_CARRIER)
    # A record the reviewer says duplicates another in the same paper would
    # count the same carriers twice.
    if duplicate:
        flags.append("duplicate")
    return flags


# The reviewer's verdict that a record should not exist, as a reader sees it.
NOT_A_CARRIER = "not a carrier finding"
# A person's judgments that say a record should not exist (`schemas.JUDGMENTS`).
# `unresolvable` is the person abstaining: it neither holds a record back nor
# counts as a check of it.
PERSON_REJECTS = frozenset({"not_a_carrier_record", "duplicate"})


def is_somatic(variant: dict) -> bool:
    """The change was found in a tumor or a lesion and is not in the person's germline, so nobody carries it."""
    return variant.get("variant_origin") == "somatic"


def record_review(key: str, variant: dict, grounding: dict, challenge: dict | None, *,
                  title_only: bool = False, judgment: str | None = None,
                  withdrawn: str | None = None) -> tuple[str, list[str]]:
    """A record's checked review verdict and its flags, as `status` and `release build` both see them.

    `title_only` is a paper with neither full text nor abstract. Its quotes
    ground against the title, which proves nothing, so the record is flagged
    whatever the review found.

    `judgment` is a person's current label on the record, if it has one
    (`labels.current_verdicts`). A person who read the paper and found no
    carrier record there outranks both models, so the record is held back.

    `withdrawn` is `retracted` or `removed_on_request` for a paper the release
    leaves out (`col4a1a2.withdrawn`); it becomes the record's flag, so the
    record is held back and says why.

    A somatic change (`is_somatic`) is flagged too: the paper reports it, and nobody carries it.
    """
    verdict = reviewer_verdict(key, challenge, variant)
    duplicate = key in (((challenge or {}).get("report") or {}).get("duplicates") or [])
    flags = review_flags(variant, grounding, verdict, duplicate=duplicate)
    if title_only:
        flags.append("title_only")
    if is_somatic(variant):
        flags.append("somatic")
    if judgment in PERSON_REJECTS:
        flags.append("person-rejected")
    if withdrawn:
        flags.append(withdrawn)
    return verdict, flags


def blockers(verdict: str, flags: list[str]) -> set[str]:
    """Everything keeping a record from being complete: each flag, and the
    verdict unless it is `upheld`. Empty for a complete record."""
    return set(flags) | ({verdict} if verdict != "upheld" else set())


def is_complete(verdict: str, flags: list[str]) -> bool:
    """Upheld by the checked review and nothing flags it: every field stated, every number shown checked."""
    return not blockers(verdict, flags)


def fields_unsettled(key: str, challenge: dict | None, variant: dict | None = None) -> list[str]:
    """The filled fields the reviewer could not settle for one record; none for one without a usable finding."""
    found = _finding(key, challenge, variant)
    return found[2] if found else []


def completeness(verdict: str, flags: list[str]) -> str | None:
    """How much of a record the release can stand behind: `complete`, `partial`, or None (held back).

    Complete: upheld, nothing flagged (`is_complete`). Partial: unflagged, and
    the review found nothing wrong but could not settle every field. Those are
    named in `unsettled`, and a reviewer's abstention holds nothing back. Held
    back: anything flagged, and a record whose review is missing, is not
    believed, or contradicts itself, since then nothing was checked.
    """
    if is_complete(verdict, flags):
        return "complete"
    return "partial" if verdict == "unverifiable" and not flags else None


def identity_unsettled(row: dict) -> bool:
    """A published record whose gene, variant or supporting quote the review could not settle: shown with a mark
    and the paper's words, and left out of the variants table, which counts who carries which variant."""
    return bool(IDENTITY_FIELDS & set((row.get("unsettled") or "").split(", ")))


# The published columns a field the review left unsettled empties: its own, except inheritance, whose three route
# counts are one question. What identifies the record is marked and never emptied (`identity_unsettled`).
UNSETTLED_COLUMNS = {**{f: (f,) for f in ("variant_origin", "variant_zygosity", *(c for c in COUNTS if c not in ROUTES))},
                     "inheritance": ROUTES}


def withhold(row: dict, unsettled_fields: list[str]) -> list[str]:
    """Empty, in place, every column of `row` the review could not settle; return the counts the paper does not state.

    The two never overlap: a count the extractor left empty is not stated, and
    one the review emptied is unsettled. The release and the spot-check score
    both read a record through this, so a field the release publishes empty is
    never scored as the extractor's number.
    """
    absent = [c for c in COUNTS if row.get(c) is None]
    for f in unsettled_fields:
        for col in UNSETTLED_COLUMNS.get(f, ()):
            if col not in absent:
                row[col] = None
    return absent


def count_gap(row: dict, column: str) -> str | None:
    """Why a published evidence row's count column is empty: `not_stated` (the
    paper does not give it), `unsettled` (the review could not settle it), or
    None when it holds a count."""
    if column in (row.get("not_stated") or "").split(", "):
        return "not_stated"
    return "unsettled" if row.get(column) is None else None


# Aggregating published rows. An empty count is neither 0 nor "none": anything
# that sums, counts or tests a count column reads only `settled` rows and
# reports the rest through `gaps`, so a total over rows with an empty count is
# read as "at least". Never test a count column for truth directly.

def settled(rows: list[dict], column: str) -> list[dict]:
    """The rows whose `column` holds a count, 0 included."""
    return [r for r in rows if r[column] is not None]


def gaps(rows: list[dict], column: str) -> tuple[set[str], set[str]]:
    """The PMIDs of rows whose `column` is empty, as (unsettled, not stated).

    A paper with rows of both kinds is in both.
    """
    found = [(r["pmid"], count_gap(r, column)) for r in rows]
    return {p for p, g in found if g == "unsettled"}, {p for p, g in found if g == "not_stated"}
