"""The per-variant table: counts are ranges, reviews are pointers, screens are apart."""

import json
from pathlib import Path

from col4a1a2.extract.schema import COUNTS, ROUTES
from col4a1a2.publish.variants import PROTEINS, REPEAT_RUNS, SCREEN_MIN, protein_position, roll_up


def _e(pmid, n=1, fam=1, unsettled=(), **kw):
    """An evidence row as the release publishes it: a count the paper does not state is empty and named in
    `not_stated`; one the review emptied (`unsettled`) is empty and is not."""
    e = {"pmid": pmid, "gene": "COL4A1", "year": "2020", "paper_type": "case_report",
         "variant_key": "NM_001845.6:c.1420G>A", "protein_key": "NP_001836.3:p.Gly474Arg", "key_level": "coding",
         "grch38": "13:110192875:G/A", "variant_type": "missense_glycine", "n_probands": n, "n_families": fam,
         **dict.fromkeys(("n_tested", "n_carriers", "n_carriers_unaffected", *ROUTES)),
         "reported_family_before": "", "reported_function": "", "unsettled": "", "phenotype_systems": "cerebrovascular",
         "normalization_flags": ""}
    e.update(kw)
    e["not_stated"] = ", ".join(c for c in COUNTS if e[c] is None and c not in unsettled)
    return {**e, **dict.fromkeys(unsettled)}


def test_counts_are_a_range_from_full_overlap_to_independence():
    [v] = roll_up([_e("1", 3, 2), _e("2", 1, 1), _e("3", 2, 1)])
    assert (v["probands_min"], v["probands_max"]) == (3, 6)
    assert (v["families_min"], v["families_max"]) == (2, 4)
    assert v["n_papers"] == 3 and v["pmids"] == ["1", "2", "3"]


def test_a_family_the_paper_says_was_reported_before_does_not_raise_the_maximum():
    [v] = roll_up([_e("1", 2), _e("2", 1, reported_family_before="yes")])
    assert (v["probands_min"], v["probands_max"]) == (2, 2)
    assert v["records_prior_report"] == 1


def test_the_maximum_is_never_below_the_minimum():
    [v] = roll_up([_e("1", 1), _e("2", 5, reported_family_before="yes")])
    assert (v["probands_min"], v["probands_max"]) == (5, 5)


def test_two_records_in_one_paper_add_up_within_it():
    [v] = roll_up([_e("1", 2), _e("1", 3), _e("2", 4)])
    assert (v["probands_min"], v["probands_max"]) == (5, 9)


def test_reviews_are_pointers_and_count_nothing():
    [v] = roll_up([_e("1", 2), _e("9", 7, paper_type="review", n_probands_de_novo_confirmed=1)])
    assert (v["probands_min"], v["probands_max"]) == (2, 2)
    assert v["pointer_pmids"] == ["9"] and v["n_papers"] == 2 and v["n_primary_papers"] == 1
    assert v["papers_de_novo_confirmed"] == 0


def test_population_screens_are_counted_apart_from_patients():
    [v] = roll_up([_e("1", 1), _e("2", 174, n_tested=SCREEN_MIN * 400)])
    assert (v["probands_min"], v["probands_max"]) == (1, 1)
    assert v["screened_carriers"] == 174


def test_a_count_unsettled_in_every_paper_is_empty_never_zero():
    [v] = roll_up([_e("1", 2, unsettled=["n_families"]), _e("2", 1, unsettled=["n_families"])])
    assert (v["families_min"], v["families_max"]) == (None, None)
    assert v["n_papers_unsettled_families"] == 2 and v["n_papers_unsettled"] == 0
    assert (v["probands_min"], v["probands_max"]) == (2, 3)


def test_a_family_count_left_out_is_counted_as_left_out():
    [v] = roll_up([_e("1", 2, 1), _e("2", 1, unsettled=["n_families"])])
    assert (v["families_min"], v["families_max"]) == (1, 1) and v["n_papers_unsettled_families"] == 1


def test_a_family_count_the_paper_does_not_state_is_left_out_and_a_stated_zero_is_not():
    [v] = roll_up([_e("1", 3, None, paper_type="cohort"), _e("2", 1, 1)])
    assert (v["families_min"], v["families_max"]) == (1, 1)
    assert v["n_papers_not_stated_families"] == 1 and v["n_papers_unsettled_families"] == 0
    [v] = roll_up([_e("1", 3, None, paper_type="cohort")])
    assert (v["families_min"], v["families_max"]) == (None, None)
    [v] = roll_up([_e("1", 3, 0)])
    assert (v["families_min"], v["families_max"]) == (0, 0), "a 0 is what the paper says"


def test_a_complete_variant_whose_papers_do_not_state_families_stays_complete():
    [v] = roll_up([_e("1", 3, None, paper_type="cohort", completeness="complete"), _e("2", 1, 1, completeness="complete")])
    assert v["completeness"] == "complete", "the pill is the review's; the paper not stating a count is not a review gap"
    assert v["n_papers_not_stated_families"] == 1 and v["n_papers_unsettled_families"] == 0


def test_a_variant_record_with_no_grade_is_not_complete():
    [v] = roll_up([_e("1", 1, completeness="complete"), _e("2", 1)])
    assert v["completeness"] == "partial", "a missing grade fails closed"


def test_an_unstated_n_tested_is_a_clinical_paper_not_a_possible_screen():
    [v] = roll_up([_e("1", 1), _e("2", 4, paper_type="cohort")])
    assert (v["probands_min"], v["probands_max"]) == (4, 5)
    assert v["n_papers_unsettled"] == 0 and v["n_papers_not_stated"] == 0


def test_a_screen_whose_carriers_are_unsettled_is_not_summed_as_zero():
    [v] = roll_up([_e("1", 1), _e("2", n_tested=SCREEN_MIN * 400, unsettled=["n_probands", "n_families"])])
    assert v["screened_carriers"] is None and v["n_screens_uncounted"] == 1
    assert v["n_papers_unsettled"] == 0, "a screen is not a clinical paper the proband range left out"
    [v] = roll_up([_e("1", 1), _e("2", n_tested=SCREEN_MIN * 400, unsettled=["n_probands", "n_families"]), _e("3", 5, n_tested=SCREEN_MIN * 2)])
    assert v["screened_carriers"] == 5 and v["n_screens_uncounted"] == 1
    [v] = roll_up([_e("1", 1)])
    assert v["screened_carriers"] == 0 and v["n_screens_uncounted"] == 0


def test_an_unsettled_n_tested_keeps_a_possible_screen_out_of_the_clinical_range():
    [v] = roll_up([_e("1", 1), _e("2", 40, paper_type="cohort", unsettled=["n_tested"])])
    assert (v["probands_min"], v["probands_max"]) == (1, 1), "40 carriers that may be a biobank's are not probands"
    assert v["n_papers_unsettled"] == 1 and v["n_papers_unsettled_families"] == 1
    [v] = roll_up([_e("1", 1), _e("2", 1, paper_type="case_report", unsettled=["n_tested"])])
    assert (v["probands_min"], v["probands_max"]) == (1, 2), "a case report is never a screen"


def test_a_variant_no_clinical_paper_counted_has_empty_ranges_never_zero():
    [v] = roll_up([_e("1", 1, 1, paper_type="functional", unsettled=["n_tested"])])
    assert (v["probands_min"], v["probands_max"], v["families_min"]) == (None, None, None), "a possible screen only"
    assert v["n_papers_unsettled"] == 1
    [v] = roll_up([_e("1", 174, n_tested=SCREEN_MIN * 400)])
    assert (v["probands_min"], v["probands_max"]) == (None, None) and v["screened_carriers"] == 174
    assert v["n_papers_unsettled"] == 0 and v["n_papers_not_stated"] == 0
    [v] = roll_up([_e("9", 7, paper_type="review")])
    assert (v["probands_min"], v["probands_max"]) == (None, None)


def test_inheritance_counts_papers_not_probands():
    [v] = roll_up([_e("1", 3, n_probands_de_novo_confirmed=3), _e("2", 1, n_probands_de_novo_assumed=1),
                   _e("3", 2, n_probands_inherited=2)])
    assert (v["papers_de_novo_confirmed"], v["papers_de_novo_assumed"], v["papers_inherited"]) == (1, 1, 1)


def test_protein_groups_list_every_coding_change_and_join_protein_only_records():
    rows = roll_up([_e("1"), _e("2", variant_key="NM_001845.6:c.1420G>C", grch38="13:110192875:G/C"),
                    _e("3", variant_key="NP_001836.3:p.Gly474Arg", key_level="protein", grch38="")])
    [v] = rows
    assert v["grouped_by"] == "protein" and v["variant_id"] == "NP_001836.3:p.Gly474Arg"
    assert v["coding_keys"] == ["NM_001845.6:c.1420G>A", "NM_001845.6:c.1420G>C"]
    assert v["n_papers"] == 3


def test_a_change_with_no_protein_consequence_groups_on_its_coding_key():
    [v] = roll_up([_e("1", variant_key="NM_001845.6:c.*34G>T", protein_key="", variant_type="utr")])
    assert v["grouped_by"] == "coding" and v["variant_id"] == "NM_001845.6:c.*34G>T"


def test_records_without_a_key_stay_out_and_genes_stay_apart():
    rows = roll_up([_e("1", variant_key="", protein_key=""), _e("2"), _e("3", gene="COL4A2")])
    assert [(r["gene"], r["n_papers"]) for r in rows] == [("COL4A1", 1), ("COL4A2", 1)]


def test_rows_run_along_the_protein_with_utr_changes_last():
    rows = roll_up([_e("1", protein_key="NP_001836.3:p.Gly1239Arg", variant_key="NM_001845.6:c.3715G>A"),
                    _e("2", protein_key="", variant_key="NM_001845.6:c.*34G>T"),
                    _e("3", protein_key="NP_001836.3:p.Gly474Arg"),
                    _e("4", protein_key="", variant_key="NM_001845.6:c.4756-9G>A")])
    assert [r["protein_position"] for r in rows] == [474, 1239, 1586, None]


def test_positions_fall_inside_the_drawn_proteins():
    assert protein_position("NM_001845.6:c.1G>A") == 1 and protein_position("NM_001845.6:c.3G>A") == 1
    assert protein_position("NM_001845.6:c.4G>A") == 2
    for gene, p in PROTEINS.items():
        assert all(1 <= r["start"] < r["end"] <= p["length"] for r in p["regions"]), gene
        helix, nc1 = p["regions"]
        runs = REPEAT_RUNS[gene]
        assert (helix["start"], helix["end"]) == (runs[0][0], runs[-1][1] + 2) and helix["end"] < nc1["start"]


def test_an_unsettled_inheritance_is_not_counted_as_no_case():
    [v] = roll_up([_e("1", 1, n_probands_inherited=1), _e("2", 1, unsettled=ROUTES)])
    assert v["papers_inherited"] == 1 and v["n_papers_unsettled_inheritance"] == 1


# Every int aggregate of a variant row, sorted by how emptying one record's count may change it. An aggregate
# a count feeds is paired with the counters that say what it left out; one no count feeds never changes. A new
# aggregate is in none of these, and fails the test below until someone decides which it is.
_LEFT_OUT = {
    "probands_min": {"n_papers_unsettled", "n_papers_not_stated"},
    "probands_max": {"n_papers_unsettled", "n_papers_not_stated"},
    "families_min": {"n_papers_unsettled_families", "n_papers_not_stated_families"},
    "families_max": {"n_papers_unsettled_families", "n_papers_not_stated_families"},
    # A screen whose n_tested is emptied may not be a screen: it leaves both counts, said in n_papers_unsettled.
    "screened_carriers": {"n_screens_uncounted", "n_papers_unsettled"},
    "papers_de_novo_confirmed": {"n_papers_unsettled_inheritance"},
    "papers_de_novo_assumed": {"n_papers_unsettled_inheritance"},
    "papers_inherited": {"n_papers_unsettled_inheritance"},
}
_COUNTERS = set().union(*_LEFT_OUT.values())
_FIXED = {"n_records", "n_papers", "n_primary_papers", "records_prior_report", "papers_functional", "protein_position"}


def _emptied(e: dict, cols: tuple[str, ...], why: str) -> dict:
    if not set(cols) <= set(COUNTS):
        return {**e, **dict.fromkeys(cols, "")}  # origin and zygosity: text, which no aggregate counts
    out = {**e, **dict.fromkeys(cols)}
    if why == "not_stated":
        out["not_stated"] = ", ".join(cols)
    return out


def test_no_aggregate_reads_an_empty_count_as_zero():
    """Empty each count the release can publish empty, in one of two records, and every aggregate either keeps its
    value, or says what it left out, or is itself empty. None may quietly move as if the count were 0."""
    from col4a1a2.extract.rows import UNSETTLED_COLUMNS

    full = dict(n_tested=5, n_carriers=3, n_probands_de_novo_confirmed=1, n_probands_de_novo_assumed=1, n_probands_inherited=1,
                n_carriers_unaffected=1, reported_function="yes")
    screen = dict(full, n_tested=SCREEN_MIN * 10, paper_type="cohort")
    cases = [(cols, "unsettled") for cols in UNSETTLED_COLUMNS.values()]
    cases += [(("n_families",), "not_stated"), (("n_tested",), "not_stated")]
    for kind in (full, screen):
        base_recs = [_e("1", 3, 2, **kind), _e("2", 2, 1, **kind)]
        [base] = roll_up(base_recs)
        ints = {k for k, x in base.items() if isinstance(x, int) and not isinstance(x, bool)}
        assert ints <= set(_LEFT_OUT) | _COUNTERS | _FIXED, f"classify {ints - set(_LEFT_OUT) - _COUNTERS - _FIXED}"
        for cols, why in cases:
            if kind is screen and (cols, why) == (("n_tested",), "not_stated"):
                # The one designed move: a paper that does not say how many it tested screened nobody, so its
                # carriers are clinical (`test_an_unstated_n_tested_is_a_clinical_paper_not_a_possible_screen`).
                continue
            [after] = roll_up([base_recs[0], _emptied(base_recs[1], cols, why)])
            for k in _FIXED & ints:
                assert after[k] == base[k], (cols, why, k)
            for k, counters in _LEFT_OUT.items():
                if after[k] == base[k] or after[k] is None:
                    continue
                assert any(after[c] > base[c] for c in counters), \
                    f"{k} moved {base[k]} -> {after[k]} when {cols} was {why}, and nothing says what it left out"


def test_a_record_whose_variant_or_carrier_is_in_doubt_is_in_no_group():
    for f in ("variant_as_written", "gene", "evidence_quotes"):
        assert roll_up([{**_e("1"), "unsettled": f"n_probands, {f}"}]) == [], f
    [v] = roll_up([{**_e("1"), "unsettled": "n_probands"}])
    assert v["n_records"] == 1


def test_only_a_glycine_of_the_repeat_is_called_one():
    """The papers' wording calls every replaced glycine the same; ten released ones are outside the repeat."""
    from col4a1a2.publish.variants import VARIANT_CLASSES, variant_class

    def cls(change, gene="COL4A1", types=("missense_glycine",)):
        return variant_class(gene, f"{'NP_001836.3' if change[0] == 'p' else 'NM_001845.6'}:{change}", list(types))

    assert cls("p.Gly498Val") == cls("p.Gly1239Arg") == "repeat_glycine"
    assert cls("p.Gly609Asp") == "repeat_glycine", "a run starting straight after a one-residue interruption"
    assert cls("p.Gly671Ser", "COL4A2") == "helix_missense", "a glycine in an interruption"
    assert cls("p.Gly35Asp") == "other" and cls("p.Gly1580Arg") == "nc1_missense"
    assert cls("p.Pro304Leu", types=["missense_other"]) == "helix_missense"
    assert cls("p.Arg161Ter", types=["nonsense"]) == cls("p.Gly10ValfsTer3", types=["frameshift"]) == "truncating"
    assert cls("c.*32G>A", types=["utr"]) == "utr" and cls("c.1121-1G>A", types=["splice"]) == "splice"
    assert cls("c.3207+1del", types=["frameshift"]) == "splice" and cls("c.3326-7dup", types=["intronic"]) == "other"
    assert cls("c.903+15G>C", types=["intronic"]) == "other"
    assert cls("p.Ter1670GlnextTer17", types=["other"]) == "other", "a lost stop is not a premature one"
    assert cls("p.Met1?", types=["other"]) == cls("p.Gly5_Pro7del", types=["inframe_indel"]) == "other"
    assert {g: sum((b - a) // 3 + 1 for a, b in runs) for g, runs in REPEAT_RUNS.items()} == {"COL4A1": 444, "COL4A2": 429}
    assert all(c in VARIANT_CLASSES for c in ("repeat_glycine", "other"))


def test_the_repeat_runs_are_the_reference_proteins_own():
    """Each run is glycine at every third residue and cannot be extended; every run of 3 or more is listed."""
    proteins = json.loads((Path(__file__).parent / "fixtures" / "reference_proteins.json").read_text())
    for gene, runs in REPEAT_RUNS.items():
        seq = proteins[gene]
        assert len(seq) == PROTEINS[gene]["length"]
        gly = {i for i, aa in enumerate(seq, 1) if aa == "G"}
        found = []
        for start in sorted(g for g in gly if g - 3 not in gly):
            end = start
            while end + 3 in gly:
                end += 3
            found.append((start, end))
        assert tuple(r for r in found if r[1] - r[0] >= 6) == runs
