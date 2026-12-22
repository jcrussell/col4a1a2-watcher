"""Which stored rows count as current, defined once.

`extractions.jsonl` and `challenges.jsonl` accumulate rows from retired
prompts, comparison models (`extractions run --model X`), superseded text and
`--no-llm-cache` re-runs. Every reader needs the same answer to "which of these
is the result", and two copies of one such rule drift apart. So `cli` and
`check` import these and restate nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

from col4a1a2 import jsonl
from col4a1a2.extract.challenge import CHALLENGE_PROMPT_VERSION, COUNT_FIELDS, records_digest, slim_records
from col4a1a2.extract.prompt import PROMPT_VERSION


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


def review_records(row: dict) -> list[dict]:
    """An extraction row's records as the reviewer sees them."""
    return slim_records(row["pmid"], (row.get("extraction") or {}).get("variants") or [],
                        (row.get("grounding") or {}).get("figure_sourced") or [])


def records_digest_for(row: dict) -> str:
    return records_digest(review_records(row))


def is_current_challenge(row: dict, model: str) -> bool:
    return (row.get("challenge_prompt_version") == CHALLENGE_PROMPT_VERSION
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


def reviewer_verdict(key: str, challenge: dict | None) -> str:
    """What survived checking the reviewer's judgement of one record.

    A dispute counts only if its refuting quote grounds in the text (the
    report's `disputed`); one that does not is `dispute not grounded`. Upheld
    and unverifiable need no grounding, so they come from the verdict itself,
    exactly as `challenge.check` sorts them. A record the reviewer skipped is
    `not reviewed`.

    Two ways a verdict list can contradict itself fail closed. A record judged
    more than once, differently, is `not reviewed`: no rule says which of the
    two to believe (`challenge.check` marks the report `incomplete`). An
    upheld verdict that names fields at issue is `unverifiable` on them, since
    upheld means nothing is at issue and the named fields must not be
    published as checked.
    """
    if not challenge:
        return "not reviewed"
    rep = challenge.get("report") or {}
    if key in (rep.get("disputed") or []):
        return "disputed"
    if any(f[0] == key for f in rep.get("fabricated") or []):
        return "dispute not grounded"
    mine = _verdicts_for(key, challenge)
    if not mine or not _consistent(mine):
        return "not reviewed"
    v = mine[0]
    if v.get("verdict") == "unverifiable":
        return "unverifiable"
    if v.get("verdict") == "disputed":
        return "dispute not grounded"
    return "unverifiable" if v.get("fields_at_issue") else "upheld"


def _verdicts_for(key: str, challenge: dict | None) -> list[dict]:
    return [v for v in ((challenge or {}).get("challenge") or {}).get("verdicts") or [] if v.get("record_key") == key]


def _consistent(mine: list[dict]) -> bool:
    """One record's verdicts agree: exactly one (verdict, fields at issue) among them."""
    return len({(v.get("verdict"), tuple(sorted(v.get("fields_at_issue") or []))) for v in mine}) == 1


def is_figure_sourced(variant: dict, grounding: dict) -> bool:
    """Grounded only in a model's transcription of a figure, never in text."""
    return variant["as_written"] in (grounding.get("figure_sourced") or [])


def review_flags(variant: dict, grounding: dict, verdict: str, *, duplicate: bool = False) -> list[str]:
    """Why a record needs a human, or nothing. The review queue and the release share this.

    The extractor's own `confidence` is not among them: it is self-reported,
    and the checked review judges every field the rating was about. What the
    review could not settle is in its `fields_at_issue` (`completeness`).
    """
    flags = []
    if is_figure_sourced(variant, grounding):
        flags.append("figure-sourced")
    if any(u[0] == variant["as_written"] for u in grounding.get("ungrounded") or []):
        flags.append("ungrounded-quote")
    if verdict == "disputed":
        flags.append("disputed")
    # A record the reviewer says duplicates another in the same paper would
    # count the same carriers twice.
    if duplicate:
        flags.append("duplicate")
    return flags


# A person's judgments that say a record should not exist (`schemas.JUDGMENTS`).
# `unresolvable` is the person abstaining: it neither holds a record back nor
# counts as a check of it.
PERSON_REJECTS = frozenset({"not_a_carrier_record", "duplicate"})


# "No somatic variant was found" says the opposite, so a negated mention is not one.
_SOMATIC = re.compile(r"(?<!\bno )(?<!\bnot )(?<!\bnot a )\bsomatic (?:variant|mutation|tumou?r)", re.IGNORECASE)


def is_somatic(variant: dict) -> bool:
    """The record's own account of its carrier says the change is somatic: found in a tumor or a lesion, not carried.

    Read from what the extractor wrote of the carrier (`phenotype_details`), never from the quotes, which can
    mention somatic changes in other genes. A tumor-only record worded another way is missed; the extraction prompt
    should say such a change is no carrier record at its next bump, and this stays as the backstop.
    """
    return bool(_SOMATIC.search(variant.get("phenotype_details") or ""))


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
    verdict = reviewer_verdict(key, challenge)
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


def fields_at_issue(key: str, challenge: dict | None) -> list[str]:
    """The fields the reviewer named as contradicted or unsettled for one record, as it named them.

    A record judged more than once with different verdicts has none: its
    verdict is `not reviewed` (`reviewer_verdict`), which holds it back anyway.
    """
    mine = _verdicts_for(key, challenge)
    if not _consistent(mine):
        return []
    return list(mine[0].get("fields_at_issue") or [])


def completeness(verdict: str, flags: list[str], fields: list[str]) -> str | None:
    """How much of a record the release can stand behind: `complete`, `partial`, or None (held back).

    Complete: upheld, nothing flagged (`is_complete`). Partial: unflagged and
    unverifiable, and every field the review names as unsettled is a count or
    the inheritance (`challenge.COUNT_FIELDS`), so the paper plainly reports
    this variant in its own carriers and only those fields, published empty
    (`unsettled`), are in doubt. An unverifiable verdict naming no field fails
    closed: nothing says the variant was not the problem.
    """
    if is_complete(verdict, flags):
        return "complete"
    if flags:
        return None
    if verdict == "unverifiable" and fields and set(fields) <= {f.value for f in COUNT_FIELDS}:
        return "partial"
    return None


def unsettled(verdict: str, flags: list[str], fields: list[str]) -> list[str]:
    """The fields a partial record publishes empty: those the review could not settle. None for any other record."""
    return sorted(fields) if completeness(verdict, flags, fields) == "partial" else []


# The published count columns each field the review can leave unsettled empties (`COUNT_FIELDS`).
UNSETTLED_COLUMNS = {"n_probands": ("n_probands", "n_total_carriers"), "n_families": ("n_families",),
                     "n_tested": ("n_tested",),
                     "inheritance": ("inh_de_novo_confirmed", "inh_de_novo_assumed", "inh_inherited", "inh_unknown")}


def not_stated(record: dict) -> list[str]:
    """The count columns where a record's 0 means the paper did not state the count.

    The extraction schema has no empty value for most counts, so a count the
    paper does not give comes back as 0. Two columns read that way:

    - `n_tested`: the extraction schema defines 0 as "not stated"; no study
      screens nobody.
    - `n_families`: 0 beside a proband count that is not 0. A proband is a
      family, so a cohort listing carriers without kindreds did not state
      them; and a 0 beside a proband count the review left unsettled cannot
      say there were no families.

    Read `record` after the unsettled columns are emptied. On 2026-12-15 no
    other count column showed the pattern in the released records: the
    inheritance counts always sum to the proband count, `n_total_carriers`
    already has an empty value, and no record has 0 probands
    (`docs/measurements.md`).
    """
    out = []
    if record.get("n_families") == 0 and record.get("n_probands") != 0:
        out.append("n_families")
    if record.get("n_tested") == 0:
        out.append("n_tested")
    return out


def withhold(row: dict, unsettled_fields: list[str]) -> list[str]:
    """Empty, in place, every count column of `row` the release does not stand behind; return the not-stated ones.

    First the columns of each field the review left unsettled (`unsettled`),
    then each 0 that means the paper did not state the count (`not_stated`,
    read after the first step). The release and the spot-check score both read
    a record through this, so a field the release publishes empty is never
    scored as the extractor's number.
    """
    for f in unsettled_fields:
        for col in UNSETTLED_COLUMNS[f]:
            row[col] = None
    absent = not_stated(row)
    for col in absent:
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
