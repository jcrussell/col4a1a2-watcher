"""Adversarial peer review of extracted records.

Grounding proves a quote appears verbatim in what the model was shown. It cannot
say whether the quote supports the claim, whether proband counts are right, or
whether the same family is counted twice. This module asks a second call to try
to refute each record, and makes its answers checkable.

Design, and the reasons, because several are counter-intuitive:

**Every judgement carries a verbatim quote.** A `disputed` verdict must cite the
sentence that contradicts the record, and that sentence is string-matched against
the exact text the reviewer was shown, using the same grounding machinery as
evidence quotes. An ungrounded refutation is recorded as fabricated rather than
stored as a verdict. This is not a self-reported provenance field of the kind
`AGENTS.md` bans: it is a quote to be matched, the same kind of object as an
`evidence_quote`.

**Be precise about what that buys.** It catches a reviewer inventing a
contradiction. It does *not* catch one quoting a real sentence that does not
actually refute the claim, which is the dominant over-refutation mode for count
disputes. So the measurement is a **fabrication rate**, never "precision", and
the field is named accordingly.

**`missed_variants` is the highest-value output**, because grounding it makes
extraction *recall* computable: a verbatim variant string
that appears in the text with no record is a real miss, and one that does not
appear is an invention. It is also why zero-record papers are challenged rather
than skipped — a zero-record extraction is either an empty paper or a total
miss, and nothing else distinguishes them.

**No self-reported confidence, and proposals are proposals.** A confidence score
about a judgement is worth less than the grounded quote beside it. Count
corrections are named `proposed_*` because downstream code believes a word like
"corrected", and nothing here is ever written back into `extractions.jsonl`.

**Not a second conversational turn.** Continuing the extraction conversation
would let the paper text be read from cache and cut input cost by nearly half,
but the model would then be reviewing its own prior assistant output, which is
the worst available setup for an adversarial check. A fresh conversation
presenting the records as another analyst's work is far likelier to refute. The
saving is real and is deliberately declined.

**Fails closed.** Triage fails open, because losing a paper is worse than
keeping noise. This has the opposite polarity: a failed challenge must never be
recorded as "nothing to refute".
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from col4a1a2.digest import sha256_json, sha256_text
from col4a1a2.extract.cache import KeyedCache
from col4a1a2.extract.prompt import PROMPT_VERSION
from col4a1a2.extract.verify import find_quote, normalise

if TYPE_CHECKING:
    from col4a1a2.extract.llm import Reply

log = logging.getLogger("col4a1a2")

CHALLENGE_PROMPT_VERSION = "c3"
MAX_CHALLENGE_TOKENS = 32000

# Fields the reviewer needs to judge a record. Dropping the free-text phenotype
# prose roughly halves the records payload; everything a verdict depends on stays,
# including `n_tested`, since a count is only judgeable against its denominator.
SLIM_FIELDS = (
    "gene", "as_written", "hgvs_c", "hgvs_p", "transcript_if_stated", "variant_type",
    "n_probands", "n_families", "n_total_carriers", "n_tested",
    "inh_de_novo_confirmed", "inh_de_novo_assumed", "inh_inherited", "inh_unknown",
    "reported_classification", "same_family_as_prior_report", "confidence",
    "evidence_quotes", "notes",
)
# `confidence` should not be here: it is the extractor's self-rating, and the
# review is meant to judge the record unanchored by it (nothing downstream
# reads it any more; `rows.review_flags`). Dropping it changes what the reviewer
# is sent, so it needs a challenge prompt bump and a full re-review; drop it at
# the next bump that is load-bearing for another reason.

# The fields `record_key` hashes. Frozen: this is the identity of a record in
# every stored review, label and release row, so it must not move when the
# reviewer's payload (`SLIM_FIELDS`) does. Equal to `SLIM_FIELDS` as it stood
# when the two were separated, `confidence` included; a field a later prompt
# no longer asks for hashes as null. Never edit this tuple: changing it re-keys
# every record and makes every person's label stale.
KEY_FIELDS = (
    "gene", "as_written", "hgvs_c", "hgvs_p", "transcript_if_stated", "variant_type",
    "n_probands", "n_families", "n_total_carriers", "n_tested",
    "inh_de_novo_confirmed", "inh_de_novo_assumed", "inh_inherited", "inh_unknown",
    "reported_classification", "same_family_as_prior_report", "confidence",
    "evidence_quotes", "notes",
)


class Verdict(str, Enum):
    upheld = "upheld"
    disputed = "disputed"
    unverifiable = "unverifiable"


class ReviewedField(str, Enum):
    """The fields a verdict judges, as the reviewer names the ones at issue.

    Structured so the release can tell a record whose variant is in doubt from
    one whose variant is plain and only a count is unsettled, without reading
    `problem`, which is prose.
    """

    gene = "gene"
    variant = "variant"
    evidence_quote = "evidence_quote"
    n_probands = "n_probands"
    n_families = "n_families"
    n_tested = "n_tested"
    inheritance = "inheritance"


# A record whose fields at issue all lie here is still released, as partial:
# the paper plainly reports this variant in its own carriers (`rows.completeness`).
COUNT_FIELDS = frozenset({ReviewedField.n_probands, ReviewedField.n_families, ReviewedField.n_tested,
                          ReviewedField.inheritance})


class RecordVerdict(BaseModel):
    record_key: str = Field(description="The record_key given in the input, copied exactly")
    verdict: Verdict = Field(description="upheld if every field is stated in the text; disputed if the text contradicts any field; unverifiable otherwise")
    fields_at_issue: list[ReviewedField] = Field(default_factory=list, description="Every field that is contradicted or unsettled; empty when upheld")
    problem: str = Field(default="", description="For disputed or unverifiable: which field is wrong or unsettled, and why, in one sentence; empty when upheld")
    basis: str = Field(default="", description="For upheld: where the text states the gene, the variant and the counts, in one sentence; empty otherwise")
    refuting_quote: str = Field(default="", description="A sentence copied verbatim from the paper text that contradicts the record. Required for disputed. It will be string-matched, so copy it exactly and do not paraphrase.")
    proposed_n_probands: int | None = Field(default=None, description="What n_probands should be, if the text settles it; null otherwise")
    proposed_n_families: int | None = Field(default=None, description="What n_families should be, if the text settles it; null otherwise")


class PaperChallenge(BaseModel):
    pmid: str
    duplicate_record_keys: list[str] = Field(default_factory=list, description="record_keys that describe the same variant as another record")
    missed_variants: list[str] = Field(default_factory=list, description="Variant designations present verbatim in the paper text with no record. Copy each exactly as the paper writes it; they are string-matched.")
    verdicts: list[RecordVerdict] = Field(default_factory=list, description="Exactly one entry per record given, in any order")
    notes: str = Field(default="", description="Anything a curator should know about this paper's records as a whole")


class ChallengeFailed(RuntimeError):
    """The challenge produced nothing usable. Never treated as 'nothing to refute'."""


SYSTEM = """You are reviewing variant-evidence records that another analyst extracted from a scientific paper about the genes COL4A1 and COL4A2. Your job is to try to refute them.

You are given the paper text and the records. Work only from the text provided.

Judge every record field by field, then give it the worst of its fields' outcomes. These are the fields that matter, under the names fields_at_issue uses:
- gene: printed in the text, a table, or a figure caption or panel label that names the gene; a deletion or duplication named only by its chromosome band states the gene only if the text says the gene lies within it.
- variant: the designation appears in the text as the record gives it and names a specific change: an HGVS name, a protein change, genomic coordinates, or a named deletion or duplication. A phrase such as "a COL4A1 mutation" or "a novel missense variant" names no variant, so the field is unsettled.
- n_probands, under this database's definitions (below).
- n_families, likewise.
- n_tested: stated if the text gives that number as a denominator for the study, or it is 1 for a report of a single patient; unsettled only when the number appears nowhere. It never makes a record disputed.
- inheritance: the four inheritance counts (de novo confirmed, de novo assumed, inherited, unknown).
- evidence_quote: at least one says this variant was found in these individuals, rather than merely mentioning it.

Each field is either stated (the text says it, or it follows by counting or simple arithmetic from what the text says), contradicted (the text says something incompatible with it), or unsettled (neither). A value that is plausible but not stated is unsettled: a count of 1 is not stated just because a figure or table shows one entry, unless the text makes clear the entries are unrelated individuals; a family count follows from context: 0 is stated for a carrier found by screening a cohort when the text describes no study of that carrier's family, and 1 is stated when the text describes the family or tests a relative (parents tested for a trio count) and for a report of a single patient; otherwise it is unsettled, and a family count alone never makes a record disputed; a count that the text says is in a supplement not given to you is unsettled. A field the record leaves empty or null where the paper is silent is not a fault. Three cases come up often:
- Inheritance is stated by the paper's own words or by the shorthand papers in this field use for it: trio sequencing, "absent in both parents", an ACMG PS2 code, a segregation column such as m or p, or a named carrier parent of the proband. Where the paper does not say how a proband got the variant, a count under unknown is stated and any other route is unsettled: abstain rather than infer beyond what the paper says.
- De novo is confirmed only when the paper or its shorthand says both parents were tested and found negative and parentage was not disputed. A de novo call without parental testing is de novo assumed, and so is one the paper qualifies: parentage or paternity not confirmed, or a variant called only "possibly", "probably" or "presumably" de novo. A record counting such a call as assumed has it stated; one counting it as confirmed has that count unsettled.
- When the paper never says which carrier is the proband and the route depends on it (a parent and a child both carry it), inheritance is unsettled.
- An evidence quote that is missing, garbled or not in the text leaves the evidence-quote field unsettled. It does not contradict the record, so it never makes a record disputed.

Then return exactly one verdict per record, copying its record_key exactly, and list in fields_at_issue every field that is contradicted or unsettled, by the names above:
- "disputed" if any field is contradicted. You MUST quote the sentence that contradicts it, copied verbatim from the text. The quote is string-matched against the text, so a paraphrase or a reconstruction counts as no quote at all, and a disputed verdict without a matching quote is discarded and counted against you. Say in problem which field is wrong and what it should be.
- "unverifiable" if no field is contradicted but any field is unsettled. Say in problem which field is unsettled and why. Use this freely; it is not a failure.
- "upheld" only if every field is stated, with fields_at_issue empty. Say in basis, in one sentence, where the text states the gene, the variant and the counts (for example "Table 2 row 3 and the sentence beginning 'Patient 4 carried'").

Every verdict needs its sentence: basis for upheld, problem otherwise; and a disputed or unverifiable verdict also names every field at issue in fields_at_issue. Judge each record on its own; do not give records a default verdict and then pick out exceptions.

Do not dispute a record because you would have phrased it differently or because you would have chosen a different variant_type. The variant_type values are coarse: deletion_cnv covers every copy-number change or larger rearrangement, gains such as duplications and triplications included. Dispute it when the text says something incompatible with it.

This database's definitions: n_probands counts unrelated index cases, so affected relatives in one family count ONCE, however many of them were enrolled or examined -- two affected sisters are one proband in one family. n_families is 0 when carriers were found by screening a cohort and no family was studied. n_tested is the denominator, 0 if not stated. A cohort of N individuals is not N families. Counts drawn from a figure or a supplementary table are the likeliest to be wrong.

Records whose details came from a transcribed figure are marked in the input as such. The transcription was made by a model, so treat it as weaker than author text: a label the transcription itself says it read with low confidence is unsettled, and a figure whose panels are not tied to a gene by the caption or a label cannot establish the gene. Also look for the same family appearing as more than one record. A copy-number change spanning both COL4A1 and COL4A2 is recorded once for each gene, so those two records are not duplicates of each other; when such a change has a record for only one gene, say so in notes rather than in missed_variants.

Separately, list in missed_variants each COL4A1 or COL4A2 variant that the paper reports in specific individuals of its own, or in individuals it adds to earlier reports, and that has no record. Leave out variants listed only as input to a gene-burden test, calls the paper says failed validation, anything you cannot see because a table was cut short, variants cited only from other papers, and polymorphisms studied for association (reported with allele frequencies, odds ratios or p-values across a cohort, or compared between cases and controls); the records deliberately leave those out too. Copy each exactly as the paper writes it; these are string-matched, and an entry that does not appear in the text is counted as an invention. If the records look complete, return an empty list. If a paper has no records at all, this list is the entire point of reviewing it."""


def record_key(pmid: str, index: int, variant: dict) -> str:
    """A stable join key.

    Not a list position: `latest_extractions` can supersede a paper's records, so
    an index handed to a human could point into a list that has been replaced.
    Not `as_written` alone either: it is free text the model retypes. Both,
    plus a short content hash.
    """
    blob = json.dumps({k: variant.get(k) for k in KEY_FIELDS}, sort_keys=True, ensure_ascii=False)
    return f"{pmid}:{index}:{sha256_text(blob)[:8]}"


def slim_records(pmid: str, variants: list[dict], figure_sourced: list[str]) -> list[dict]:
    """The records as the reviewer sees them, with provenance attached.

    Provenance is passed *in*, computed by grounding, rather than asked for.
    """
    fs = set(figure_sourced or ())
    out = []
    for i, v in enumerate(variants):
        rec = {"record_key": record_key(pmid, i, v)}
        rec.update({k: v.get(k) for k in SLIM_FIELDS})
        if v.get("as_written") in fs:
            rec["provenance_note"] = "details came from a model transcription of a figure, not from author text"
        out.append(rec)
    return out


def records_digest(records: list[dict]) -> str:
    return sha256_json(records)


def effort_for(n_records: int) -> str:
    """Scale thinking with the amount to review.

    Effort is the only thinking control on these models; a token budget is
    rejected. Measured over this corpus the scaling barely engages -- record
    counts are [38, 11, 8, 8, 8, 6, 4, ...], so most papers land on the model's
    own default -- which is why it is three lines and not a centrepiece.
    """
    if n_records > 12:
        return "xhigh"
    if n_records > 3:
        return "high"
    return "medium"


@dataclass
class ChallengeReport:
    """What survived checking. Computed, not reported by the model."""

    pmid: str
    n_records: int = 0
    upheld: list[str] = field(default_factory=list)
    disputed: list[str] = field(default_factory=list)
    unverifiable: list[str] = field(default_factory=list)
    fabricated: list[tuple[str, str]] = field(default_factory=list)   # (record_key, ungrounded quote)
    duplicates: list[str] = field(default_factory=list)
    missed_grounded: list[str] = field(default_factory=list)
    missed_invented: list[str] = field(default_factory=list)
    incomplete: bool = False
    notes: str = ""

    @property
    def fabrication_rate(self) -> float:
        """Share of dispute attempts whose refuting quote was not in the text.

        Deliberately not called precision: a real sentence that does not
        actually refute the claim grounds perfectly and is counted as upheld
        here, so this bounds invention only.
        """
        attempts = len(self.disputed) + len(self.fabricated)
        return 0.0 if attempts == 0 else len(self.fabricated) / attempts

    def as_dict(self) -> dict:
        return {
            "pmid": self.pmid, "n_records": self.n_records,
            "n_upheld": len(self.upheld), "n_disputed": len(self.disputed),
            "n_unverifiable": len(self.unverifiable), "n_fabricated": len(self.fabricated),
            "disputed": self.disputed, "fabricated": self.fabricated,
            "duplicates": self.duplicates,
            "missed_grounded": self.missed_grounded, "missed_invented": self.missed_invented,
            "incomplete": self.incomplete,
            "fabrication_rate": round(self.fabrication_rate, 4),
            "notes": self.notes,
        }


def check(challenge: PaperChallenge, records: list[dict], source_text: str) -> ChallengeReport:
    """Verify the reviewer's own output before believing any of it."""
    rep = ChallengeReport(pmid=challenge.pmid, n_records=len(records), notes=challenge.notes)
    text_norm = normalise(source_text)
    keys = [r["record_key"] for r in records]

    returned = {v.record_key for v in challenge.verdicts}
    # A verdict list has no minimum, so a reviewer handed 38 records can return
    # five and still satisfy the schema. That would store a partial audit as a
    # complete one.
    if returned != set(keys) or len(challenge.verdicts) != len(keys):
        rep.incomplete = True

    for v in challenge.verdicts:
        if v.record_key not in keys:
            continue
        if v.verdict is Verdict.disputed:
            if v.refuting_quote and find_quote(v.refuting_quote, text_norm) is not None:
                rep.disputed.append(v.record_key)
            else:
                rep.fabricated.append((v.record_key, v.refuting_quote[:200]))
        elif v.verdict is Verdict.unverifiable or v.fields_at_issue:
            # Upheld means nothing is at issue; one naming fields is unverifiable on them (`rows.reviewer_verdict`).
            rep.unverifiable.append(v.record_key)
        else:
            rep.upheld.append(v.record_key)

    rep.duplicates = [k for k in challenge.duplicate_record_keys if k in keys]

    for m in challenge.missed_variants:
        if m and find_quote(m, text_norm) is not None:
            rep.missed_grounded.append(m)
        else:
            rep.missed_invented.append(m)
    return rep


def user_content(pmid: str, source_text: str, records: list[dict]) -> str:
    payload = json.dumps(records, ensure_ascii=False, indent=1)
    return (
        f"PMID: {pmid}\n\n=== PAPER TEXT START ===\n{source_text}\n=== PAPER TEXT END ===\n\n"
        f"=== RECORDS TO REVIEW ({len(records)}) ===\n{payload}\n=== RECORDS END ===\n\n"
        f"Return exactly {len(records)} verdicts, one per record_key above."
    )


def challenge_paper(client, *, pmid: str, source_text: str, records: list[dict],
                    model: str, effort: str | None = None,
                    max_tokens: int = MAX_CHALLENGE_TOKENS, archive=None,
                    refresh: bool = False) -> tuple[PaperChallenge, Reply]:
    """One call per paper. Raises ChallengeFailed rather than returning nothing.

    `effort` defaults to one scaled by the number of records. Returns the
    challenge and the reply, whose usage and provenance its cached row carries.
    """
    from col4a1a2.extract.llm import call, system_block

    eff = effort or effort_for(len(records))
    user = user_content(pmid, source_text, records)
    reply = call(
        client, site="challenge", model=model, effort=eff, max_tokens=max_tokens,
        system=system_block(SYSTEM), messages=[{"role": "user", "content": user}],
        output_format=PaperChallenge, archive=archive, refresh=refresh,
        request={"prompt_version": CHALLENGE_PROMPT_VERSION, "pmid": pmid,
                 "input_sha256": sha256_text(source_text), "records_digest": records_digest(records)},
    )
    return reply.require(ChallengeFailed), reply


class ChallengeCache(KeyedCache):
    """Keyed on the text *and* the records, plus the prompt version.

    Both halves are load-bearing. The reviewer's quotes are grounded against the
    paper text, so a verdict produced against pre-supplement text must not be
    served for post-supplement text, where that quote may no longer appear. And
    identical text can in principle yield different records, so the records are
    keyed too. Records alone are not enough: a paper is re-extracted when its
    text grows, so the text hash is what usually changes between rows.
    """

    KEY = ("text_sha256", "records_digest", "challenge_prompt_version", "requested_model")
    WHAT = "challenge cache"

    def get(self, text_sha256: str, records_digest: str, requested_model: str, *,
            refresh: bool = False) -> dict | None:
        return self.lookup((text_sha256, records_digest, CHALLENGE_PROMPT_VERSION, requested_model),
                           refresh=refresh)

    def put(self, *, pmid: str, text_sha256: str, records_digest: str,
            challenge: PaperChallenge, report: ChallengeReport, usage: dict | None,
            provenance: dict) -> dict:
        return self.store({
            "pmid": pmid,
            "text_sha256": text_sha256,
            "records_digest": records_digest,
            "challenge_prompt_version": CHALLENGE_PROMPT_VERSION,
            "extract_prompt_version": PROMPT_VERSION,
            **provenance,
            "usage": usage,
            "challenge": challenge.model_dump(mode="json"),
            "report": report.as_dict(),
        })
