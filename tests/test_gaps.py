"""Papers ClinVar's record of a variant does not know: matching per record, and what counts as known."""

from col4a1a2 import gaps, schemas

SAYS = "This variant has not been reported in the literature in individuals affected with COL4A1-related conditions."


def _sub(lab="A Lab", evaluated="2024-06-20", pmids=(), named=(), unreported="", observed=(), review_status=""):
    return {"scv": f"SCV-{lab}", "submitter": lab, "classification": "Uncertain significance", "evaluated": evaluated,
            "review_status": review_status, "pmids": list(pmids), "observed": list(observed), "named": list(named), "unreported": unreported}


def _cv(vid="10", hgvs_c="NM_001845.6:c.2263G>A", cites=(), subs=(), **kw):
    r = {"clinvar_release": "2026-12-15", "variation_id": vid, "allele_id": vid, "gene": "COL4A1", "name": "n",
         "variant_type": "snv", "classification": "Uncertain significance", "review_status": "", "stars": 1,
         "n_submitters": 1, "last_evaluated": "", "grch38": "", "hgvs_c": hgvs_c, "hgvs_p": "p.Gly755Arg",
         "present": True, "citations": list(cites), "submissions": list(subs),
         "written_at": "2026-12-22T00:00:00+00:00"}
    r.update(kw)
    schemas.ClinvarRow.model_validate(r)
    return r


def _ev(pmid="1", key="NM_001845.6:c.2263G>A", **kw):
    e = {"pmid": pmid, "pmcid": "", "gene": "COL4A1", "variant_key": key, "key_level": "coding",
         "protein_key": "NP_001836.3:p.Gly755Arg", "grch38": "", "paper_type": "case_report", "year": "2020",
         "citation": f"van der Knaap MS, et al. Neurology. 2020. PMID:{pmid}", "n_probands": 1, "n_tested": None,
         "inh_de_novo_confirmed": 1, "inh_de_novo_assumed": 0, "inh_inherited": 0, "reported_classification": "",
         "phenotype_details": "", "evidence_quotes": ["A <child> with p.G755R."], "abstract_only": False}
    e.update(kw)
    return e


def _lit(pmid="1", likely=True, read="full"):
    return {pmid: {"published": "2020-05-01", "likely": likely, "read": read}}


def _one(cv, e=None, papers=None, records=()):
    e = e or _ev()
    gaps.annotate([e], [cv], _lit() | (papers or {}), [e, *records])
    if e["clinvar"]:
        schemas.ClinvarLink.model_validate(e["clinvar"])
    return e


def test_a_paper_is_known_by_pmid_pmcid_or_a_comment_naming_it():
    assert _one(_cv())["clinvar"]["knows_paper"] is False
    assert _one(_cv(cites=["PMID:1"]))["clinvar"]["knows_paper"] is True
    assert _one(_cv(cites=["PMC77"]), _ev(pmcid="PMC77"))["clinvar"]["knows_paper"] is True
    assert _one(_cv(subs=[_sub(pmids=["1"])]))["clinvar"]["knows_paper"] is True
    assert _one(_cv(subs=[_sub(named=["van der Knaap 2021"])]))["clinvar"]["knows_paper"] is True, "print year"
    assert _one(_cv(subs=[_sub(named=["van der Knaap 2006", "Knaap 2020"])]))["clinvar"]["knows_paper"] is False


def test_a_cited_paper_reports_the_variant_only_if_our_reading_of_it_does():
    cited = [f"PMID:{p}" for p in ("2", "3", "4", "5", "6")] + ["NBK7046"]
    papers = _lit("2") | _lit("3") | _lit("4", likely=False, read="abstract") | _lit("5", read="abstract")
    other = _ev("3", key="NM_001845.6:c.9G>A", protein_key="NP_001836.3:p.Lys3=")
    e = _one(_cv(cites=cited), papers=papers, records=[_ev("2"), other])
    # 2 has a record of it; 3, read in full, reports another variant; 4 was judged to report no carriers;
    # 5 was read from its abstract and 6 never seen, so neither is ruled out.
    assert (e["clinvar"]["reporting_papers"], e["clinvar"]["unchecked_papers"]) == (1, 2)


def test_a_paper_a_submission_says_reports_it_is_never_ruled_out():
    e = _one(_cv(subs=[_sub(pmids=["3", "4"], observed=["3"])]), papers=_lit("3") | _lit("4"))
    assert (e["clinvar"]["reporting_papers"], e["clinvar"]["unchecked_papers"]) == (0, 1)


def test_a_statement_carries_its_scope():
    for text, scope in ((SAYS, "patients"),
                        ("To our knowledge, this variant has not been reported in the literature.", "literature"),
                        ("Has not been previously published as pathogenic or benign to our knowledge",
                         "as_pathogenic")):
        e = _one(_cv(subs=[_sub(unreported=text)]))
        assert e["clinvar"]["unreported"][0]["scope"] == scope, text


def test_a_flagged_submission_and_a_somatic_record_are_held_against_nobody():
    e = _one(_cv(subs=[_sub(unreported=SAYS, review_status="flagged submission")]))
    assert e["clinvar"]["unreported"] == []
    e = _one(_cv(subs=[_sub(unreported=SAYS)]), _ev(variant_origin="somatic"))
    assert e["clinvar"]["unreported"][0]["paper_was_out"] is None


def test_two_nucleotide_changes_with_one_protein_change_stay_apart():
    a, b = _ev("1"), _ev("2", key="NM_001845.6:c.2263G>C")
    gaps.annotate([a, b], [_cv("10", cites=["PMID:2"]), _cv("11", hgvs_c="NM_001845.6:c.2263G>C")],
                  _lit("1") | _lit("2"), [a, b])
    assert a["clinvar"]["variation_ids"] == ["10"] and b["clinvar"]["variation_ids"] == ["11"]
    assert b["clinvar"]["knows_paper"] is False, "the other variation's citation is not this one's"


def test_a_record_with_no_key_or_no_clinvar_record_has_none():
    assert _one(_cv(), _ev(key="", key_level="none", protein_key=""))["clinvar"] is None
    assert _one(_cv(), _ev(key="NM_001845.6:c.9G>A", protein_key="NP_001836.3:p.Lys3="))["clinvar"] is None


def test_a_record_in_doubt_is_compared_with_nothing():
    for f in ("variant_as_written", "gene", "evidence_quotes"):
        assert _one(_cv(), _ev(unsettled=f))["clinvar"] is None
    assert _one(_cv(), _ev(unsettled="n_probands"))["clinvar"]


def test_a_row_written_before_citations_were_read_claims_no_gap():
    e = _one(_cv(citations=None, submissions=None))
    assert e["clinvar"]["knows_paper"] is None and e["clinvar"]["reporting_papers"] is None


def test_a_statement_says_whether_the_paper_was_out():
    said = [_sub("Early", "2019-01-01", unreported=SAYS), _sub("Late", "2024-06-20", unreported=SAYS),
            _sub("Undated", "", unreported=SAYS), _sub("Silent")]
    e = _one(_cv(subs=said))
    assert {s["submitter"]: s["paper_was_out"] for s in e["clinvar"]["unreported"]} == {
        "Early": False, "Late": True, "Undated": None}
    assert [(s["submitter"], s["evaluated"]) for s in e["clinvar"]["submissions"]] == [
        ("Silent", "2024-06-20"), ("Late", "2024-06-20"), ("Early", "2019-01-01"), ("Undated", "")]
    protein = _one(_cv(subs=said), _ev(key="NP_001836.3:p.Gly755Arg", key_level="protein"))
    assert {s["paper_was_out"] for s in protein["clinvar"]["unreported"]} == {None}
    assert protein["clinvar"]["match"] == "protein", \
        "the submission may be about another nucleotide change"
