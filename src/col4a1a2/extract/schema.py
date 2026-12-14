"""What we ask Claude to extract from a paper, and nothing more.

The schema is scoped to the three questions this project exists to answer:

1. **Is this paper new and relevant?** -- `paper_type`, `has_variant_level_data`.
2. **What variants exist?** -- gene, the variant as published, HGVS, the
   transcript that makes a `c.` number mean one thing, and the variant class.
3. **How many people are known to carry each?** -- probands, families, total
   carriers, and the denominator they came out of.

Everything else is deliberately out of scope (fill rates measured over 206
records). Co-segregation counts are filled 12%, 11% and 2% of the time and are
pure ACMG interpretation evidence, which this project does not produce.
Per-assay functional structure is filled in 16 of 206 records; "is there
functional work on this variant" is the awareness that matters and one string
carries it. Phenotypes are recorded as the systems affected, with no present /
absent_on_exam / not_assessed call per system: the three-way call is deep
curation, so the schema cannot record that an examination was done and
normal. That loss is real and intentional.

**The structured-output grammar has a hard ceiling, and it is structural.**
Measured with `col4a1a2-dev probe`: 45 properties accepted, 48 rejected, and
cutting 1,300 bytes of description from the 48-property version does not help.
Only removing properties does. This shape is about 30 properties with two
objects and one nullable union, which leaves room for the next field; a probe
takes about three minutes to find the wall.
"""

from __future__ import annotations

from enum import Enum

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


class Confidence(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"


# The closed vocabulary for `phenotype_systems`. A token list rather than six
# enum fields: it costs 1 property instead of 7 and stays machine-queryable.
# The meanings are the prompt's, worded the same, for people reading the
# release and for the review page; they are not sent to the model, whose
# definitions live in the prompt.
PHENOTYPE_SYSTEMS = {
    "cerebrovascular": "Porencephaly, intracerebral or intraventricular hemorrhage, schizencephaly, stroke, "
                       "hemiparesis attributed to perinatal injury, fetal intracranial hemorrhage",
    "small_vessel": "Leukoencephalopathy, white-matter hyperintensities, microbleeds, lacunar infarcts, PADMAL, "
                    "dilated perivascular spaces",
    "renal_hanac": "Hematuria, renal cysts, nephropathy, reduced kidney function attributed to the variant, "
                   "HANAC features",
    "ocular": "Cataract including congenital, anterior segment dysgenesis, Axenfeld-Rieger anomaly, retinal "
              "arterial tortuosity, glaucoma, microphthalmia",
    "muscle": "Muscle cramps, elevated creatine kinase, myopathy",
    "other": "Anything else, for example cardiac, Raynaud, developmental delay without an imaging correlate, "
             "prenatal findings not fitting the above",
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
    "deletion_cnv": "Copy-number change or larger rearrangement; despite the name, duplications and other gains too",
    "other": "None of the above",
}


class VariantEvidence(BaseModel):
    gene: Gene
    as_written: str = Field(description="The variant exactly as written in the paper (first occurrence)")
    hgvs_c: str = Field(default="", description="Coding HGVS if given or derivable, e.g. c.1537G>A; empty if not")
    hgvs_p: str = Field(default="", description="Protein HGVS if given, e.g. p.Gly513Ser; empty if not")
    transcript_if_stated: str = Field(default="", description="Reference transcript if stated, e.g. NM_001845.6")
    variant_type: str = Field(description="missense_glycine, missense_other, splice, nonsense, frameshift, inframe_indel, intronic, utr, deletion_cnv, other")
    n_probands: int = Field(description="Unrelated probands with this variant in THIS paper")
    n_families: int = Field(description="Families with this variant in THIS paper")
    n_total_carriers: int | None = Field(default=None, description="All carriers including relatives; null if not stated")
    n_tested: int = Field(default=0, description="Individuals the study screened in total, the denominator this variant came out of, e.g. cohort or biobank size; 0 if not stated")
    inh_de_novo_confirmed: int = Field(description="Probands with both parents tested negative")
    inh_de_novo_assumed: int = Field(description="Probands called de novo with no parental testing described")
    inh_inherited: int = Field(description="Probands with a carrier parent")
    inh_unknown: int = Field(description="Probands with no inheritance information")
    phenotype_systems: str = Field(default="", description="Comma-separated from exactly: cerebrovascular, small_vessel, renal_hanac, ocular, muscle, other. List only systems reported as affected in a carrier of THIS variant; empty if none reported")
    phenotype_details: str = Field(default="", description="Phenotype as reported, including age at onset if stated")
    functional_evidence: str = Field(default="", description="Functional work on this variant in this paper, one sentence, e.g. reduced collagen IV secretion in transfected cells; empty if none")
    reported_classification: str = Field(default="", description="The authors' own classification verbatim; never your own")
    same_family_as_prior_report: bool = Field(description="True if this family or proband was reported before")
    prior_report_reason: str = Field(default="", description="Why you think it is the same family")
    evidence_quotes: list[str] = Field(description="2-5 verbatim sentences supporting the counts and phenotypes")
    # Vestigial: nothing reads it. The checked review judges each count, and what it
    # cannot settle is its `fields_at_issue` (`extract.rows.completeness`). It stays
    # only because removing it changes the schema as sent, which needs a
    # PROMPT_VERSION bump and a re-extraction of every paper; drop it at the next
    # bump that is load-bearing for another reason.
    confidence: Confidence = Field(description="Your confidence that the counts are correct")
    notes: str = Field(default="", description="Ambiguities, e.g. numbering unclear, table only, abstract only")


class PaperExtraction(BaseModel):
    pmid: str
    pmcid: str = ""
    paper_type: PaperType
    input_was_abstract_only: bool = Field(description="True if only the title and abstract were available")
    has_variant_level_data: bool = Field(description="True if the paper reports specific COL4A1/COL4A2 variants in specific individuals")
    variants: list[VariantEvidence] = Field(default_factory=list)
    extraction_notes: str = Field(default="", description="Anything the reviewer should know: data referred to but not provided, supplementary rows filtered out, an illegible figure transcription, numbering issues")

