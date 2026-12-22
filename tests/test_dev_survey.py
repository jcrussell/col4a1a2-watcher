"""`col4a1a2-dev survey`: survey pairs matched to records by the shared keys, and classified."""

from conftest import make_extraction_row, make_variant

from col4a1a2 import schemas
from col4a1a2.dev import survey

TABLE = """<article><body>
<table-wrap id="DDS346TB2"><table><tbody>
<tr><td>COL4A1 mutations</td><td></td></tr>
<tr><td>p.G749S</td><td><xref ref-type="bibr" rid="B1"/></td><td>2</td></tr>
<tr><td>p.R1069fs</td><td><xref ref-type="bibr" rid="B2"/></td><td>1</td></tr>
<tr><td><xref ref-type="bibr" rid="B3"/></td></tr>
</tbody></table></table-wrap>
<table-wrap id="OTHER"><table><tbody><tr><td>p.G1S</td><td><xref ref-type="bibr" rid="B1"/></td></tr></tbody></table></table-wrap>
</body><back><ref-list>
<ref id="B1"><label>1</label><element-citation><article-title>Full text paper</article-title>
<pub-id pub-id-type="pmid">101</pub-id></element-citation></ref>
<ref id="B2"><label>2</label><element-citation><article-title>Abstract paper</article-title>
<pub-id pub-id-type="pmid">102</pub-id></element-citation></ref>
<ref id="B3"><label>3</label><element-citation><article-title>A paper we never found</article-title>
</element-citation></ref>
</ref-list></back></article>"""


def test_a_survey_table_is_read_and_its_pairs_classified(tmp_path):
    xml = tmp_path / "survey.xml"
    xml.write_text(TABLE)
    entries = survey.parse_22914737(xml)
    assert [(e["gene"], e["as_written"], e["cites"]) for e in entries] == [
        ("COL4A1", "p.G749S", [("id", "B1")]), ("COL4A1", "p.R1069fs", [("id", "B2"), ("id", "B3")])]
    fold = {"101": {"title": "Full text paper"}, "102": {"title": "Abstract paper"}}
    pairs, unresolved = survey.resolve("22914737", entries, survey.jats_refs(xml), fold)
    assert [(p["pmid"], p["as_written"]) for p in pairs] == [("101", "p.G749S"), ("102", "p.R1069fs")]
    assert [u["as_written"] for u in unresolved] == ["p.R1069fs"], "no PMID, DOI or title the ledger knows"

    # 101: full text, a record in three-letter form. 102: abstract only, a record in the other gene.
    ex = {"101": make_extraction_row("101", [make_variant(variant_as_written="p.Gly749Ser", variant_hgvs_c="", variant_hgvs_p="p.Gly749Ser")],
                                     text_sha256="a"),
          "102": make_extraction_row("102", [make_variant(gene="COL4A2", variant_as_written="p.Arg1069GlyfsTer12",
                                                          variant_hgvs_c="", variant_hgvs_p="p.Arg1069GlyfsTer12")],
                                     text_sha256="b")}
    texts = {("101", "a"): {"abstract_only": False}, ("102", "b"): {"abstract_only": True, "has_abstract": True}}
    papers = {("102", "b"): {"text": "A frameshift, R1069fs, in COL4A1.", "regions": []}}
    survey.classify(pairs, fold=fold, texts=texts, extractions=ex, answers={}, papers=papers)
    by = {p["pmid"]: p for p in pairs}
    assert by["101"]["category"] == "covered" and by["101"]["matched_record"] == "p.Gly749Ser"
    assert by["102"]["category"] == "abstract_only", "a COL4A2 record never covers a COL4A1 variant"
    assert by["102"]["found_in_extracted_text"] == ["text"], "the miss is checked against the text we read"

    doc = survey.summarize(pairs, unresolved, fold, {"22914737": len(entries)})
    assert doc["surveys"]["22914737"]["categories"] == {"abstract_only": 1, "covered": 1}
    assert doc["pooled"]["coverage_by_text_kind"] == {"abstract_only": {"not covered": 1},
                                                      "full_text": {"covered": 1}}
    for p in pairs:
        schemas.SurveyPair.model_validate({k: p[k] for k in schemas.SurveyPair.model_fields})


def test_the_survey_loosenings_are_survey_only():
    keys = survey.survey_keys({"gene": "COL4A2", "c": None, "p": "p.R1069fs"}, {})
    assert keys & survey.record_match_keys({"gene": "COL4A2", "variant_as_written": "p.Arg1069GlyfsTer12"}, {})
    assert survey.survey_keys({"gene": "COL4A1", "c": None, "p": "p.Prp654Gln"}, {}) & \
        survey.record_match_keys({"gene": "COL4A1", "variant_as_written": "p.Pro654Gln"}, {}), "the survey's typo"
    eq = survey.survey_keys({"gene": "COL4A1", "c": "c.1A>T", "p": None}, {})
    assert eq & survey.record_match_keys({"gene": "COL4A1", "variant_as_written": "p.M1L"}, {})
    from col4a1a2.normalize import designation_keys
    assert not designation_keys("p.R1069fs", "COL4A2") & designation_keys("p.Arg1069GlyfsTer12", "COL4A2"), \
        "the shared rule stays strict"
