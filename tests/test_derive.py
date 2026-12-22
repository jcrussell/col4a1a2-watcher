"""Deterministic checks and the variant_type cross-check.

The predicate order is the whole correctness story: testing the glycine
pattern first would flag records the model classified correctly, because
p.(Gly423Trpfs*19) is a frameshift and p.(Gly2=) is synonymous. Seven such
records are pinned below.
"""


import pytest
from conftest import corpus_file

from col4a1a2 import jsonl
from col4a1a2.extract.derive import check_extraction, check_record, derive_variant_type


@pytest.mark.parametrize("hgvs_p,hgvs_c,expected", [
    # Seven that a glycine-first rule order would get wrong.
    ("p.(Gly423Trpfs*19)", "c.1265dupC", "frameshift"),
    ("p.(Gly1426Argfs*30)", "c.4275dup", "frameshift"),
    ("p.(Gly835Aspfs*19)", "c.2502del", "frameshift"),
    ("p.(Gly2=)", "c.6G>T", "other"),
    ("p.Gly1176del", "", "inframe_indel"),
    ("p.(Thr1313ArgfsTer38)", "c.3938_3939delCA", "frameshift"),
    ("p.(Pro1224=)", "c.3672G>A", "other"),
    # Straightforward cases.
    ("p.Gly513Ser", "c.1537G>A", "missense_glycine"),
    ("p.Thr1498Met", "c.4493C>T", "missense_other"),
    ("p.Arg1141Ter", "c.3421C>T", "nonsense"),
    ("p.Gln1283*", "", "nonsense"),
    # Decidable from the coding change alone.
    ("", "c.1234+5G>A", "splice"),
    ("", "c.145-1_150del", "splice"),
    ("", "c.2345-12_2346del", "splice"),
    # An intronic offset far from the exon is not a splice-site change.
    ("", "c.1340-458delC", "intronic"),
    # A range inside one intron: its end nearest the exon decides.
    ("", "c.1340-480_1340-458del", "intronic"),
    ("", "c.100+60_100+80dup", "intronic"),
    ("", "c.1340-480_1340-2del", "splice"),
    ("", "c.1120+2_1120+8del", "splice"),
    ("", "c.-12G>A", "utr"),
    ("", "c.*44G>A", "utr"),
])
def test_derivation(hgvs_p, hgvs_c, expected):
    assert derive_variant_type(hgvs_p, hgvs_c) == expected


@pytest.mark.parametrize("hgvs_p,hgvs_c", [
    ("", ""),
    ("", "c.164G>A"),          # missense, nonsense or synonymous: undecidable
    ("", "c.2502del"),         # in-frame or frameshift: undecidable
    ("", "c.4402+25G>A"),      # between splice region and deep intronic
    ("p.?", ""),
])
def test_no_opinion_is_none_not_other(hgvs_p, hgvs_c):
    """None means 'cannot decide'. Returning 'other' would manufacture a
    disagreement with the model on 59 of 177 real records."""
    assert derive_variant_type(hgvs_p, hgvs_c) is None


def _rec(**kw):
    base = dict(variant_as_written="c.1A>T", variant_hgvs_c="c.1A>T", variant_hgvs_p="", variant_type="other",
                n_probands=1, n_families=1, n_carriers=None, n_tested=None,
                n_probands_de_novo_confirmed=0, n_probands_de_novo_assumed=0, n_probands_inherited=1,
                phenotype_systems="", phenotype_details="",
                reported_family_before="")
    base.update(kw)
    return base


def test_each_check_fires_on_a_synthetic_failure():
    def fired(r):
        return {f.check for f in check_record("1", r)}

    assert "inheritance_sum" in fired(_rec(n_probands_inherited=2))
    assert "inheritance_sum" not in fired(_rec(n_probands=3)), "the route of two is not given"
    assert "unaffected_gt_carriers" in fired(_rec(n_carriers=2, n_carriers_unaffected=3))
    assert "cnv_loss_typed_as_duplication" in fired(_rec(variant_hgvs_c="", variant_type="duplication_cnv",
                                                         variant_as_written="1.9 Mb deletion of 13q34"))
    assert "families_gt_probands" in fired(_rec(n_probands=1, n_families=2))
    assert "carriers_lt_probands" in fired(_rec(n_carriers=0))
    assert "present_without_details" in fired(_rec(phenotype_systems="ocular"))
    assert "unknown_phenotype_system" in fired(
        _rec(phenotype_systems="kidney", phenotype_details="nephropathy"))
    # The two checks the denominator makes possible.
    assert "probands_gt_tested" in fired(_rec(n_probands=5, n_tested=3, n_probands_inherited=5))
    assert "many_families_from_a_cohort" in fired(
        _rec(n_probands=40, n_families=40, n_tested=500000, n_probands_inherited=40))
    assert "variant_type_disagreement" in fired(_rec(variant_hgvs_p="p.Gly513Ser", variant_type="nonsense"))
    assert "cnv_gain_typed_as_deletion" in fired(_rec(
        variant_hgvs_c="", variant_type="deletion_cnv",
        variant_as_written="41.7 Mb duplication of 13q (partial trisomy) including COL4A1"))
    # A deletion described as a deletion is fine, and so is a small c.dup,
    # which is a frameshift and never typed deletion_cnv in the first place.
    assert "cnv_gain_typed_as_deletion" not in fired(_rec(
        variant_hgvs_c="", variant_type="deletion_cnv", variant_as_written="1.9 Mb deletion of 13q34"))


def test_clean_record_produces_nothing():
    assert check_record("1", _rec()) == []


def test_families_equal_probands_fires_only_at_scale():
    """The corpus's worst record: 174 individuals from a population cohort
    recorded as 174 distinct families. Equality is normal for small numbers,
    so flag by magnitude."""
    small = {f.check for f in check_record("1", _rec(n_probands=2, n_families=2))}
    assert "families_equal_probands_at_scale" not in small
    big = {f.check for f in check_record("1", _rec(n_probands=174, n_families=174, n_carriers=174))}
    assert "families_equal_probands_at_scale" in big


def test_checks_are_quiet_on_the_real_corpus():
    """Measured: four findings over 233 records in 209 papers, before abstract-only papers were added;
    12 over 514 after the coverage fixes (2026-11-05), with no check changed.

    Two are the CNV gain typed as a deletion, which is real. Guards against a
    future check that floods the review queue, so the limit is a rate (the
    original 8 over 233), not a count the growing corpus would trip. If this
    fails, the new check needs its false-positive rate measured before it ships.
    """
    snap = corpus_file("data/curated/extractions.jsonl")
    rows = {}
    for r in jsonl.read(snap):
        if not r.get("error"):
            rows[r["pmid"]] = r
    findings = [f for r in rows.values() for f in check_extraction(r["extraction"])]
    n_records = sum(len(r["extraction"]["variants"]) for r in rows.values())
    assert n_records >= 233, "the corpus only grows"
    assert len(findings) <= max(8, 0.035 * n_records), f"{len(findings)} findings over {n_records} records: {findings}"
    # The real case the check was written for: prompt v1 had no type for a gain, and v2 does.
    old = next(r for r in jsonl.read(snap) if r["pmid"] == "33375380" and r["prompt_version"] == "v1")
    assert any(f.check == "cnv_gain_typed_as_deletion" for f in check_extraction(old["extraction"]))


def test_the_variant_type_glossary_covers_exactly_the_values_the_model_is_given():
    from col4a1a2.extract.schema import VARIANT_TYPES, VariantEvidence

    given = {t.strip() for t in VariantEvidence.model_fields["variant_type"].description.split(",")}
    assert set(VARIANT_TYPES) == given
