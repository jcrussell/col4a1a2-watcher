"""Deterministic checks and derivations over extracted records.

Pure functions, no network, no model. Two caveats bound what this module can
do (measured over the current corpus of 233 records; docs/measurements.md):

**The consistency checks rarely fire.** Inheritance sums, families against
probands and tested, carriers against probands, phenotype vocabulary, a
prior-report flag with no reason, and a copy-number gain typed as a deletion
together produce 4 findings over 233 records. They are kept because they are
free, not because they shrink what a human or the adversarial reviewer has
to look at.

**Deriving `variant_type` is worse than asking the model, not better.** 71 of
233 records carry no `hgvs_p`, and `hgvs_c` alone cannot separate missense from
nonsense from synonymous: `c.164G>A` is any of the three without the
transcript. The derivation has no opinion on 69 records, so it is a
*cross-check on the subset where the protein change is unambiguous*, never the
primary, and the model's value is what gets published. Predicate order
matters: a glycine pattern tested first would call `p.(Gly423Trpfs*19)`, a
frameshift, and `p.(Gly2=)`, synonymous, `missense_glycine`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from col4a1a2.extract.schema import PHENOTYPE_SYSTEMS, ROUTES, phenotype_tokens, upgrade

_CNV_GAIN = re.compile(r"\b(duplicat\w*|trisomy|triplicat\w*|copy[- ]number gain|gain)\b|\bx3\b", re.IGNORECASE)
_CNV_LOSS = re.compile(r"\b(delet\w*|loss|monosomy)\b", re.IGNORECASE)

# Ordered most-specific first. Order is the whole correctness story here.
_FRAMESHIFT = re.compile(r"fs(\*|Ter|\d|$)", re.IGNORECASE)
_SYNONYMOUS = re.compile(r"=\)?\s*$")
_NONSENSE = re.compile(r"(Ter\d*|\*\d*)\s*\)?\s*$", re.IGNORECASE)
_INDEL = re.compile(r"(del|dup|ins|delins)", re.IGNORECASE)
_GLYCINE = re.compile(r"^p\.\(?Gly\d+(?!\d)(?!.*fs)", re.IGNORECASE)
_MISSENSE = re.compile(r"^p\.\(?[A-Z][a-z]{2}\d+[A-Z][a-z]{2}\)?$")
# A coding position with an optional intronic offset, then optionally a range
# end: c.1340-458, c.2345-12_2346, c.1340-480_1340-458.
_C_POSITIONS = re.compile(r"c\.\d+([+-]\d+)?(?:_\d+([+-]\d+)?)?")
# Within this many bases of the exon is a splice-site call; beyond the second
# limit is deep intronic. Between them (c.1340+25) nomenclature cannot decide.
SPLICE_MAX_OFFSET = 10
DEEP_INTRONIC_MIN_OFFSET = 50
_UTR_C = re.compile(r"c\.[*-]\d+")


@dataclass(frozen=True)
class Finding:
    """One deterministic problem with one record."""

    pmid: str
    as_written: str
    check: str
    detail: str


def derive_variant_type(hgvs_p: str, hgvs_c: str) -> str | None:
    """Classify from nomenclature, or None when the inputs cannot decide.

    Returning None is the common case and the point: it means "no opinion",
    not "other". Only a non-None result is worth comparing with the model.
    """
    p = (hgvs_p or "").strip()
    c = (hgvs_c or "").strip()

    if p:
        # Frameshift before glycine: p.(Gly423Trpfs*19) is a frameshift.
        if _FRAMESHIFT.search(p):
            return "frameshift"
        # Synonymous before glycine: p.(Gly2=) changes nothing.
        if _SYNONYMOUS.search(p):
            return "other"
        if _NONSENSE.search(p):
            return "nonsense"
        if _INDEL.search(p):
            return "inframe_indel"
        if _GLYCINE.match(p) and _MISSENSE.match(p):
            return "missense_glycine"
        if _MISSENSE.match(p):
            return "missense_other"
        return None

    # Without a protein change, only the structural cases are decidable.
    if c:
        m = _C_POSITIONS.search(c)
        if m and (m.group(1) or m.group(2)):
            ends = [m.group(1)] + ([m.group(2)] if "_" in m.group(0) else [])
            # A range with one end in the exon (c.2345-12_2346del) removes the
            # splice site whatever the offset; otherwise the end nearest the
            # exon decides (c.1340-480_1340-2del reaches the splice site).
            if None in ends:
                return "splice"
            offset = min(abs(int(e)) for e in ends)
            if offset <= SPLICE_MAX_OFFSET:
                return "splice"
            return "intronic" if offset >= DEEP_INTRONIC_MIN_OFFSET else None
        if _UTR_C.search(c):
            return "utr"
        if _INDEL.search(c):
            return None  # del/dup may be in-frame or frameshift; cannot tell
    return None




def check_record(pmid: str, v: dict) -> list[Finding]:
    """Deterministic consistency checks on one variant record."""
    out: list[Finding] = []
    v = upgrade(v)
    w = v.get("variant_as_written", "")

    def add(check: str, detail: str) -> None:
        out.append(Finding(pmid=pmid, as_written=w, check=check, detail=detail))

    probands, families = v.get("n_probands"), v.get("n_families")
    # The probands left over are those whose route the paper does not give (`schema.unstated_route`), so the
    # stated routes may fall short of the probands and never exceed them.
    stated = sum(v.get(k) or 0 for k in ROUTES)
    if isinstance(probands, int) and stated > probands:
        add("inheritance_sum", f"{stated} probands have a stated route, n_probands is {probands}")
    if isinstance(probands, int) and isinstance(families, int):
        if families > probands:
            add("families_gt_probands", f"{families} families for {probands} probands")
        # The corpus's worst record is 174 probands in 174 families for a
        # population-cohort variant. Equality is normal for small numbers and
        # implausible in bulk, so flag it by magnitude rather than by ratio.
        elif families == probands >= 20:
            add("families_equal_probands_at_scale",
                f"{probands} probands recorded as {families} distinct families")

    tested = v.get("n_tested")
    if isinstance(tested, int) and tested > 0 and isinstance(probands, int) and probands > tested:
        add("probands_gt_tested", f"{probands} probands out of {tested} tested")
    # The error this field exists for: carriers found by screening a large
    # cohort are not that many independent families.
    if isinstance(tested, int) and tested >= 1000 and isinstance(families, int) and families >= 20:
        add("many_families_from_a_cohort",
            f"{families} families claimed from a {tested}-person screen")

    carriers = v.get("n_carriers")
    if isinstance(carriers, int) and isinstance(probands, int) and carriers < probands:
        add("carriers_lt_probands", f"{carriers} total carriers below {probands} probands")
    unaffected = v.get("n_carriers_unaffected")
    if isinstance(carriers, int) and isinstance(unaffected, int) and unaffected > carriers:
        add("unaffected_gt_carriers", f"{unaffected} unaffected of {carriers} carriers")

    systems = phenotype_tokens(v.get("phenotype_systems"))
    if systems and not (v.get("phenotype_details") or "").strip():
        add("present_without_details", "a phenotype system is listed with no details")
    unknown = [t for t in systems if t not in PHENOTYPE_SYSTEMS]
    if unknown:
        # A token list buys a property back from the grammar budget at the cost
        # of free-text drift, so the vocabulary is checked here instead.
        add("unknown_phenotype_system", f"not in the vocabulary: {', '.join(unknown)}")

    # Prompt v1 had deletion_cnv and nothing for a gain, so a duplication or partial trisomy had nowhere to go but
    # there. v2 has duplication_cnv; the check stays, both ways, since a record can be typed against its own wording.
    said = f"{w} {v.get('evidence_notes', '')}"
    gain, loss = bool(_CNV_GAIN.search(said)), bool(_CNV_LOSS.search(said))
    if v.get("variant_type") == "deletion_cnv" and gain and not loss:
        add("cnv_gain_typed_as_deletion", "described as a duplication or gain but typed deletion_cnv")
    elif v.get("variant_type") == "duplication_cnv" and loss and not gain:
        add("cnv_loss_typed_as_duplication", "described as a deletion or loss but typed duplication_cnv")

    derived = derive_variant_type(v.get("variant_hgvs_p", ""), v.get("variant_hgvs_c", ""))
    if derived is not None and v.get("variant_type") and derived != v["variant_type"]:
        add("variant_type_disagreement",
            f"nomenclature implies {derived}, record says {v.get('variant_type')}")

    return out


def check_extraction(extraction: dict) -> list[Finding]:
    pmid = extraction.get("pmid", "")
    return [f for v in extraction.get("variants") or [] for f in check_record(pmid, v)]
