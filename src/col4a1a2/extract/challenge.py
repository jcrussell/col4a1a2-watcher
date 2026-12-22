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

**An empty field is never a fault.** The extractor abstains by leaving a field
empty, and the reviewer abstains by calling a filled one unsettled. Neither
holds a record back: only a contradiction does, or a record that is not a
carrier finding at all. So the reviewer lists what is contradicted and what is
unsettled separately, and a verdict that disagrees with its own lists is not
believed (`findings`).

**No self-reported confidence.** A confidence score about a judgement is worth
less than the grounded quote beside it.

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
from col4a1a2.extract.schema import COUNTS, is_v1, upgrade
from col4a1a2.extract.verify import find_quote, normalise

if TYPE_CHECKING:
    from col4a1a2.extract.llm import Reply

log = logging.getLogger("col4a1a2")

CHALLENGE_PROMPT_VERSION = "c5"
MAX_CHALLENGE_TOKENS = 32000

# Fields the reviewer needs to judge a record. Dropping the free-text phenotype
# prose roughly halves the records payload; everything a verdict depends on stays,
# including `n_tested`, since a count is only judgeable against its denominator.
SLIM_FIELDS = (
    "gene", "variant_as_written", "variant_hgvs_c", "variant_hgvs_p", "variant_transcript", "variant_type",
    "variant_origin", "variant_zygosity", *COUNTS,
    "reported_classification", "reported_family_before", "evidence_quotes", "evidence_notes",
)

# The fields `record_key` hashes, by the shape a record was stored in. Frozen:
# a key is the identity of a record in every stored review, label and release
# row, so it must not move when the reviewer's payload (`SLIM_FIELDS`) does.
# Never edit either tuple: it re-keys every record of that shape. A field a
# later prompt no longer asks for hashes as null.
KEY_FIELDS_V1 = (
    "gene", "as_written", "hgvs_c", "hgvs_p", "transcript_if_stated", "variant_type",
    "n_probands", "n_families", "n_total_carriers", "n_tested",
    "inh_de_novo_confirmed", "inh_de_novo_assumed", "inh_inherited", "inh_unknown",
    "reported_classification", "same_family_as_prior_report", "confidence",
    "evidence_quotes", "notes",
)
KEY_FIELDS_V2 = (
    "gene", "variant_as_written", "variant_hgvs_c", "variant_hgvs_p", "variant_transcript", "variant_type",
    "variant_origin", "variant_zygosity",
    "n_tested", "n_families", "n_carriers", "n_carriers_unaffected", "n_probands",
    "n_probands_de_novo_confirmed", "n_probands_de_novo_assumed", "n_probands_inherited",
    "reported_classification", "reported_family_before", "evidence_quotes", "evidence_notes",
)


class Verdict(str, Enum):
    upheld = "upheld"
    disputed = "disputed"
    unverifiable = "unverifiable"
    not_a_carrier_finding = "not_a_carrier_finding"


class ReviewedField(str, Enum):
    """The fields a verdict judges, by the schema's own names, except `inheritance`: the three route counts,
    which are stated or not stated together (`schema.ROUTES`)."""

    gene = "gene"
    variant_as_written = "variant_as_written"
    variant_origin = "variant_origin"
    variant_zygosity = "variant_zygosity"
    n_tested = "n_tested"
    n_families = "n_families"
    n_carriers = "n_carriers"
    n_carriers_unaffected = "n_carriers_unaffected"
    n_probands = "n_probands"
    inheritance = "inheritance"
    evidence_quotes = "evidence_quotes"


# What says which variant a record is of, and that a person carries it. Unsettled, the record is released with a
# mark and stays out of the variants table (`rows.identity_unsettled`); it is never published empty.
IDENTITY_FIELDS = frozenset({"gene", "variant_as_written", "evidence_quotes"})
# Fields that never make a record wrong on their own: a denominator or a family count is a matter of definition,
# and a poor quote is not a false statement. Named as contradicted, they are read as unsettled (`findings`).
NEVER_DISPUTE = frozenset({"n_tested", "n_families", "evidence_quotes"})


def still_stands(row: dict) -> bool:
    """A c4 review that c5 would not answer differently, so its paper is not reviewed again.

    c5 changed one definition: a variant named as input to a burden test is a
    carrier finding when the paper says which of its own people carry it. That
    can only turn a `not_a_carrier_finding` into another verdict, so a c4 review
    with none of those is a c5 review in all but name.
    """
    verdicts = (row.get("challenge") or {}).get("verdicts") or []
    return (row.get("challenge_prompt_version") == "c4" and not row.get("error")
            and all(v.get("verdict") != "not_a_carrier_finding" for v in verdicts))


class RecordVerdict(BaseModel):
    record_key: str = Field(description="The record_key given in the input, copied exactly")
    verdict: Verdict = Field(description="disputed if any field is contradicted; unverifiable if none is contradicted but any is unsettled; upheld if neither; not_a_carrier_finding if this should not be a record at all")
    fields_contradicted: list[ReviewedField] = Field(default_factory=list, description="Every field the text says something incompatible with; only for disputed")
    fields_unsettled: list[ReviewedField] = Field(default_factory=list, description="Every filled field the text neither states nor contradicts; never a field the record leaves empty")
    explanation: str = Field(description="One sentence. Upheld: where the text states the gene, the variant and the counts. Otherwise: which field is wrong or unsettled and why, or why this is not a carrier finding")
    refuting_quote: str = Field(default="", description="A sentence copied verbatim from the paper text that contradicts the record. Required for disputed. It will be string-matched, so copy it exactly and do not paraphrase.")


def findings(v: dict) -> tuple[str, list[str], list[str]] | None:
    """A stored verdict as (verdict, contradicted, unsettled), or None if it contradicts itself.

    The verdict must be the one its two lists imply; one that is not says nothing we can rely on. A contradiction
    in `NEVER_DISPUTE` fields alone is read as those fields being unsettled.
    """
    verdict = v.get("verdict")
    wrong, open_ = set(v.get("fields_contradicted") or ()), set(v.get("fields_unsettled") or ())
    if verdict == "not_a_carrier_finding":
        return verdict, sorted(wrong), sorted(open_)
    if verdict != ("disputed" if wrong else "unverifiable" if open_ else "upheld"):
        return None
    if wrong and wrong <= NEVER_DISPUTE:
        return "unverifiable", [], sorted(wrong | open_)
    return verdict, sorted(wrong), sorted(open_ - wrong)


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

First decide whether the record is a carrier finding at all: this variant, reported in at least one person of this paper's own. It is `not_a_carrier_finding` when the paper names the variant only as a call that failed validation, or only from another paper or a database; or when the text never says that anyone here carries it, as when a variant is listed only as input to a gene-burden or association test with no carrier identified. **Being in such a list does not by itself disqualify a record:** if the paper identifies who among its own participants carries the variant, by a sample or patient ID, a row per person, or a count of carriers, it is a carrier finding, however little else is said of them; judge its fields. An unaffected carrier is still a carrier, and a variant the paper describes without naming it ("a novel COL4A1 mutation") is still a finding. Use this only when the text shows it; if you merely cannot tell, judge the fields.

Otherwise judge the record field by field, under these names:
- gene: printed in the text, a table, or a figure caption or panel label that names the gene; a deletion or duplication named only by its chromosome band states the gene only if the text says the gene lies within it.
- variant_as_written: the designation appears in the text as the record gives it and names a specific change: an HGVS name, a protein change, genomic coordinates, or a named deletion or duplication. A phrase such as "a COL4A1 mutation" or "a novel missense variant" names no variant, so the field is unsettled.
- variant_origin: germline if the person carries the change, mosaic carriers and ordinary diagnostic testing included; somatic if it was found in a tumor or lesion and not in the germline.
- variant_zygosity.
- n_probands, n_families, n_carriers, n_carriers_unaffected, under this database's definitions (below).
- n_tested: stated if the text gives that number as a denominator for the study, or it is 1 for a report of a single patient.
- inheritance: the three counts of how probands got the variant (de novo confirmed, de novo assumed, inherited), judged together.
- evidence_quotes: at least one says this variant was found in these individuals, rather than merely mentioning it.

**A field the record leaves empty (null or an empty string) is the analyst abstaining, and it is never a fault.** Do not list it, even if you think the text settles it; say so in explanation instead. Empty means "the paper does not say"; 0 is a claim that there were none.

Each filled field is stated (the text says it, or it follows by counting or simple arithmetic from what the text says), contradicted (the text says something incompatible with it), or unsettled (neither). A value that is plausible but not stated is unsettled: a count of 1 is not stated just because a figure or table shows one entry, unless the text makes clear the entries are unrelated individuals; a family count of 1 is stated when the text describes the family or tests a relative, and for a report of a single patient; a count that the text says is in a supplement not given to you is unsettled. Three cases come up often:
- Inheritance is stated by the paper's own words or by the shorthand papers in this field use for it: trio sequencing, "absent in both parents", an ACMG PS2 code, a segregation column such as m or p, or a named carrier parent of the proband. The three counts need not add up to n_probands: those left over are probands whose route the paper does not give.
- De novo is confirmed only when the paper or its shorthand says both parents were tested and found negative and parentage was not disputed. A de novo call without parental testing is de novo assumed, and so is one the paper qualifies: parentage or paternity not confirmed, or a variant called only "possibly", "probably" or "presumably" de novo. A record counting such a call as assumed has it stated; one counting it as confirmed has inheritance unsettled. A variant attributed to a parent's germline mosaicism is counted as inherited.
- When the paper never says which carrier is the proband and the route depends on it (a parent and a child both carry it), inheritance is unsettled.

Then return exactly one verdict per record, copying its record_key exactly. Name every contradicted field in fields_contradicted and every unsettled one in fields_unsettled; the verdict must agree with the two lists:
- "disputed" if fields_contradicted is not empty. You MUST quote the sentence that contradicts the record, copied verbatim from the text. The quote is string-matched against the text, so a paraphrase or a reconstruction counts as no quote at all, and a disputed verdict without a matching quote is discarded and counted against you. n_tested, n_families and evidence_quotes are never contradicted, only unsettled.
- "unverifiable" if fields_contradicted is empty and fields_unsettled is not. Use this freely; it is not a failure.
- "upheld" only if both are empty.
- "not_a_carrier_finding" as defined above; leave both lists empty.

Every verdict needs its one-sentence explanation. Judge each record on its own; do not give records a default verdict and then pick out exceptions.

Do not dispute a record because you would have phrased it differently or because you would have chosen a different variant_type. The variant_type values are coarse: deletion_cnv covers a copy-number loss or a rearrangement that is not a gain, and duplication_cnv a copy-number gain such as a duplication, triplication or partial trisomy.

This database's definitions: n_probands counts unrelated index cases, so affected relatives in one family count ONCE, however many of them were enrolled or examined -- two affected sisters are one proband in one family. n_families counts kindreds; carriers found by screening a cohort are not documented families unless the paper studied their families. n_carriers counts everyone in the paper who carries the variant, relatives included, and n_carriers_unaffected those of them the paper says are unaffected. n_tested is the denominator. A cohort of N individuals is not N families. Counts drawn from a figure or a supplementary table are the likeliest to be wrong.

Records whose details came from a transcribed figure are marked in the input as such. The transcription was made by a model, so treat it as weaker than author text: a label the transcription itself says it read with low confidence is unsettled, and a figure whose panels are not tied to a gene by the caption or a label cannot establish the gene. Also look for the same family appearing as more than one record. A copy-number change spanning both COL4A1 and COL4A2 is recorded once for each gene, so those two records are not duplicates of each other; when such a change has a record for only one gene, say so in notes rather than in missed_variants.

Separately, list in missed_variants each COL4A1 or COL4A2 variant that the paper reports in specific individuals of its own, or in individuals it adds to earlier reports, and that has no record. Leave out variants listed only as input to a gene-burden test, calls the paper says failed validation, anything you cannot see because a table was cut short, variants cited only from other papers, and polymorphisms studied for association (reported with allele frequencies, odds ratios or p-values across a cohort, or compared between cases and controls); the records deliberately leave those out too. Copy each exactly as the paper writes it; these are string-matched, and an entry that does not appear in the text is counted as an invention. If the records look complete, return an empty list. If a paper has no records at all, this list is the entire point of reviewing it."""


def record_key(pmid: str, index: int, variant: dict) -> str:
    """A stable join key.

    Not a list position: `latest_extractions` can supersede a paper's records, so
    an index handed to a human could point into a list that has been replaced.
    Not `as_written` alone either: it is free text the model retypes. Both,
    plus a short content hash. `variant` is the record as stored: hashed after
    `schema.upgrade`, a v1 record would get another key than its reviews and
    labels have.
    """
    fields = KEY_FIELDS_V1 if is_v1(variant) else KEY_FIELDS_V2
    blob = json.dumps({k: variant.get(k) for k in fields}, sort_keys=True, ensure_ascii=False)
    return f"{pmid}:{index}:{sha256_text(blob)[:8]}"


def slim_records(pmid: str, variants: list[dict], figure_sourced: list[str]) -> list[dict]:
    """The records as the reviewer sees them, with provenance attached.

    Provenance is passed *in*, computed by grounding, rather than asked for.
    `variants` are the records as stored, which their keys are computed from.
    """
    fs = set(figure_sourced or ())
    out = []
    for i, v in enumerate(variants):
        rec = {"record_key": record_key(pmid, i, v)}
        now = upgrade(v)
        rec.update({k: now.get(k) for k in SLIM_FIELDS})
        if now["variant_as_written"] in fs:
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
    not_carrier: list[str] = field(default_factory=list)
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
            "n_not_carrier": len(self.not_carrier), "not_carrier": self.not_carrier,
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
        found = findings(v.model_dump(mode="json"))
        if found is None:
            rep.incomplete = True  # says one thing and lists another: the record counts as not reviewed
        elif found[0] == "disputed":
            if v.refuting_quote and find_quote(v.refuting_quote, text_norm) is not None:
                rep.disputed.append(v.record_key)
            else:
                rep.fabricated.append((v.record_key, v.refuting_quote[:200]))
        elif found[0] == "not_a_carrier_finding":
            rep.not_carrier.append(v.record_key)
        elif found[0] == "unverifiable":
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
    A c4 review that still stands answers for c5 (`still_stands`).
    """

    KEY = ("text_sha256", "records_digest", "challenge_prompt_version", "requested_model")
    WHAT = "challenge cache"

    def get(self, text_sha256: str, records_digest: str, requested_model: str, *,
            refresh: bool = False) -> dict | None:
        found = self.lookup((text_sha256, records_digest, CHALLENGE_PROMPT_VERSION, requested_model), refresh=refresh)
        if found is None and not refresh:
            older = self.entries.get((text_sha256, records_digest, "c4", requested_model))
            if older is not None and still_stands(older):
                self.hits += 1
                return older
        return found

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
