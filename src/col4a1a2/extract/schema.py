"""What we ask Claude to extract from a paper, and nothing more.

The schema is scoped to the questions this project exists to answer: what
variants are published, how many people are known to carry each, and what the
paper says of them.

**One way to abstain.** Every field but `gene` and `variant_as_written` can be
left empty, and empty always means the same thing: the paper does not say.
Text is "" and a number is null. A value, 0 included, means the paper says it.
No field uses 0, `false`, `unknown` or `other` for "not stated", so nothing
downstream has to guess which zeros are counts.

**Names say what kind of field it is**: `variant_` the change, `n_` a count
(who is counted, then which of them), `phenotype_`, `reported_` what the
authors say, `evidence_` what supports the record. The review's field lists
and the published columns use the same names. Rows extracted under prompt v1
have other names and other empties; `upgrade` reads them in this shape, and is
the only place that knows the old one.

Phenotypes are recorded as the systems affected, with no present /
absent_on_exam / not_assessed call per system: one record can cover affected
and unaffected carriers, and every reader takes a listed system as affected.
That a system was examined and normal is in `phenotype_details` only.

**The structured-output grammar has a hard ceiling, and it is structural.**
Measured with `col4a1a2-dev probe`: 45 properties accepted, 48 rejected, and
cutting 1,300 bytes of description from the 48-property version does not help.
Only removing properties does. This shape is 28 properties with two objects
and eight nullable numbers, accepted in 23 seconds on 2026-12-22.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

# Not bumped when the shape changes. `PROMPT_VERSION` is the key that gates
# re-extraction and already moves whenever the shape does, so a second version
# alongside it would be decoration. Bump this only if something ever stores it
# and depends on it.
SCHEMA_VERSION = "1"


class PaperType(str, Enum):
    case_report = "case_report"
    case_series = "case_series"
    cohort = "cohort"
    review = "review"
    functional = "functional"
    other = "other"


class Gene(str, Enum):
    COL4A1 = "COL4A1"
    COL4A2 = "COL4A2"


# The closed vocabulary for `phenotype_systems`. A token list rather than six
# enum fields: it costs 1 property instead of 7 and stays machine-queryable.
# The meanings are the prompt's, worded the same, for people reading the
# release and for the review page; they are not sent to the model, whose
# definitions live in the prompt.
PHENOTYPE_SYSTEMS = {
    "cerebrovascular": "Porencephaly, intracerebral or intraventricular hemorrhage, schizencephaly, stroke, "
                       "hemiparesis attributed to perinatal injury, fetal intracranial hemorrhage, "
                       "intracranial aneurysm",
    "small_vessel": "Leukoencephalopathy, white-matter hyperintensities, microbleeds, lacunar infarcts, PADMAL, "
                    "dilated perivascular spaces",
    "renal_hanac": "Hematuria, renal cysts, nephropathy, reduced kidney function attributed to the variant, "
                   "HANAC features",
    "ocular": "Cataract including congenital, anterior segment dysgenesis, Axenfeld-Rieger anomaly, retinal "
              "arterial tortuosity, glaucoma, microphthalmia",
    "muscle": "Muscle cramps, elevated creatine kinase, myopathy",
    "epilepsy": "Epilepsy, seizures, infantile spasms",
    "developmental": "Developmental delay, intellectual disability, cerebral palsy, autism",
    "cardiac": "Arrhythmia, valve disease, cardiomyopathy, congenital heart disease",
    "other": "Anything else, for example Raynaud phenomenon, anemia, or prenatal findings not fitting the above",
}


def phenotype_tokens(written: str | None) -> list[str]:
    """The systems in a `phenotype_systems` string, in the order written.

    The model writes the list both as "a,b" and as "a, b"; every reader splits
    it here so that no two of them disagree on what a token is.
    """
    return [t.strip() for t in (written or "").split(",") if t.strip()]

# What each `variant_type` value means, for people reading the release. The
# values themselves are listed in the field description sent to the model; a
# test keeps the two sets equal.
VARIANT_TYPES = {
    "missense_glycine": "Substitution of a glycine, typically in the collagen triple helix",
    "missense_other": "Any other amino-acid substitution",
    "splice": "Changes splicing",
    "nonsense": "Creates a stop codon",
    "frameshift": "Shifts the reading frame",
    "inframe_indel": "Deletes or inserts whole codons",
    "intronic": "Intronic, away from the splice site",
    "utr": "In an untranslated region",
    "deletion_cnv": "Copy-number loss, or a larger rearrangement that is not a gain",
    "duplication_cnv": "Copy-number gain: a duplication, triplication or partial trisomy",
    "other": "None of the above",
}


class VariantEvidence(BaseModel):
    gene: Gene
    variant_as_written: str = Field(description="The variant exactly as written in the paper (first occurrence); if the paper never names it, the paper's own phrase for it")
    variant_hgvs_c: str = Field(default="", description="Coding HGVS if given or derivable, e.g. c.1537G>A; empty if not")
    variant_hgvs_p: str = Field(default="", description="Protein HGVS if given, e.g. p.Gly513Ser; empty if not")
    variant_transcript: str = Field(default="", description="Reference transcript, e.g. NM_001845.6; empty if not stated")
    variant_type: str = Field(default="", description="missense_glycine, missense_other, splice, nonsense, frameshift, inframe_indel, intronic, utr, deletion_cnv, duplication_cnv, other")
    variant_origin: Literal["germline", "somatic", ""] = Field(description="somatic only if the change was found in a tumor or lesion and not in the person's germline; germline if the person carries it, mosaic carriers included; empty if not stated")
    variant_zygosity: Literal["heterozygous", "homozygous", "compound_heterozygous", ""] = Field(description="Zygosity in the probands; empty if not stated or if they differ")
    n_tested: int | None = Field(description="Individuals the study screened in total, the denominator this variant came out of, e.g. cohort or biobank size; null if not stated")
    n_families: int | None = Field(description="Families with this variant in THIS paper; null if not stated")
    n_carriers: int | None = Field(description="All carriers including relatives; null if not stated")
    n_carriers_unaffected: int | None = Field(description="Carriers the paper says are unaffected or asymptomatic; null if it does not say")
    n_probands: int | None = Field(description="Unrelated probands with this variant in THIS paper; null if not stated")
    n_probands_de_novo_confirmed: int | None = Field(description="Probands with both parents tested negative; null if the paper says nothing of how any proband got the variant")
    n_probands_de_novo_assumed: int | None = Field(description="Probands called de novo with no parental testing described; null on the same terms")
    n_probands_inherited: int | None = Field(description="Probands with a carrier parent; null on the same terms")
    phenotype_systems: str = Field(default="", description="Comma-separated from exactly: cerebrovascular, small_vessel, renal_hanac, ocular, muscle, epilepsy, developmental, cardiac, other. List only systems reported as affected in a carrier of THIS variant; empty if none reported")
    phenotype_details: str = Field(default="", description="Phenotype as reported, including age at onset if stated; empty if none reported")
    reported_classification: str = Field(default="", description="The authors' own classification verbatim, never your own; empty if none")
    reported_function: str = Field(default="", description="Functional work on this variant in this paper, one sentence, e.g. reduced collagen IV secretion in transfected cells; empty if none")
    reported_family_before: Literal["yes", "no", ""] = Field(description="yes if the paper says this family or proband was reported before, no if it says they were not; empty if it does not say")
    evidence_quotes: list[str] = Field(description="2-5 verbatim sentences supporting the counts and phenotypes")
    evidence_notes: str = Field(default="", description="Ambiguities, e.g. numbering unclear, table only, abstract only; and why the family was reported before, if it was")


class PaperExtraction(BaseModel):
    pmid: str
    pmcid: str = ""
    paper_type: PaperType
    variants: list[VariantEvidence] = Field(default_factory=list)
    extraction_notes: str = Field(default="", description="Anything the reviewer should know: data referred to but not provided, supplementary rows filtered out, an illegible figure transcription, numbering issues")


# The three routes by which a proband got the variant. They are stated together or not at all; the probands left
# over are the ones whose route the paper does not give (`unstated_route`).
ROUTES = ("n_probands_de_novo_confirmed", "n_probands_de_novo_assumed", "n_probands_inherited")
# Every count, in the schema's order.
COUNTS = ("n_tested", "n_families", "n_carriers", "n_carriers_unaffected", "n_probands", *ROUTES)


def unstated_route(v: dict) -> int | None:
    """Probands whose route the paper does not give: those left once the stated routes are counted. None when
    the probands are not counted, or no route is stated."""
    routes = [v.get(k) for k in ROUTES]
    if v.get("n_probands") is None or all(r is None for r in routes):
        return None
    return v["n_probands"] - sum(r or 0 for r in routes)


# ------------------------------------------------------------------ prompt v1's shape

_V1_NAMES = {
    "as_written": "variant_as_written", "hgvs_c": "variant_hgvs_c", "hgvs_p": "variant_hgvs_p",
    "transcript_if_stated": "variant_transcript", "n_total_carriers": "n_carriers",
    "inh_de_novo_confirmed": "n_probands_de_novo_confirmed", "inh_de_novo_assumed": "n_probands_de_novo_assumed",
    "inh_inherited": "n_probands_inherited", "functional_evidence": "reported_function", "notes": "evidence_notes",
}
# Fields v1 had that this shape drops or folds into another.
_V1_ONLY = ("inh_unknown", "same_family_as_prior_report", "prior_report_reason", "confidence")


def is_v1(v: dict) -> bool:
    return "variant_as_written" not in v and "as_written" in v


def upgrade(v: dict) -> dict:
    """A stored record in the current shape; one already in it is returned as it is.

    v1 had no empty for most counts, so its zeros are read as v1 meant them: `n_tested` 0 was "not stated", and
    so was `n_families` 0 beside a proband count; when every proband's route was `inh_unknown`, no route was
    stated. Its `same_family_as_prior_report` could only say yes, or not say.

    A record's key and digests are computed from the row as stored, never from this (`challenge.record_key`).
    """
    if not is_v1(v):
        return v
    out = {_V1_NAMES.get(k, k): x for k, x in v.items() if k not in _V1_ONLY}
    out.update(variant_origin="", variant_zygosity="", n_carriers_unaffected=None,
               reported_family_before="yes" if v.get("same_family_as_prior_report") else "",
               evidence_notes=" ".join(x for x in (v.get("notes"), v.get("prior_report_reason")) if x))
    if not v.get("n_tested"):
        out["n_tested"] = None
    if v.get("n_families") == 0 and v.get("n_probands") != 0:
        out["n_families"] = None
    if not any(v.get(k) for k in ("inh_de_novo_confirmed", "inh_de_novo_assumed", "inh_inherited")):
        out.update(dict.fromkeys(ROUTES))
    return out
