from conftest import make_variant

from col4a1a2.extract.schema import (
    PaperExtraction,
    PaperType,
    VariantEvidence,
)
from col4a1a2.extract.verify import ground, normalise, quote_in_text

TEXT = "The proband carried the c.1537G>A (p.Gly513Ser) variant — inherited from her mother. Renal ultrasound was normal."


def _variant(quotes, **kw):
    return VariantEvidence.model_validate(make_variant(
        variant_as_written="c.1537G>A", n_probands_inherited=1, phenotype_systems="cerebrovascular",
        phenotype_details="porencephaly", evidence_quotes=quotes, **kw))


def test_normalise_unifies_dashes_quotes_whitespace():
    assert normalise("a – b  “c”") == normalise("a - b \"c\"")


def test_quote_grounding_exact_and_trailing_punct():
    t = normalise(TEXT)
    assert quote_in_text("Renal ultrasound was normal", t)
    assert quote_in_text("Renal ultrasound was normal.", t)
    assert quote_in_text("inherited from her mother - inherited", t) is False


def test_ground_report_flags_ungrounded():
    ex = PaperExtraction(pmid="1", paper_type=PaperType.case_report,
                         variants=[_variant(["Renal ultrasound was normal.", "This sentence is invented."])])
    rep = ground(ex, TEXT)
    assert rep.total_quotes == 2 and rep.grounded_quotes == 1
    assert rep.ungrounded == [("c.1537G>A", "This sentence is invented.")]
    assert rep.needs_review


def test_every_field_but_the_gene_and_the_variant_can_be_left_empty():
    """Empty is the one way to say the paper does not: "" for text, null for a number, and no other sentinel."""
    blank = {"gene": "COL4A1", "variant_as_written": "a COL4A1 mutation", "evidence_quotes": []}
    for name, field in VariantEvidence.model_fields.items():
        if name not in blank:
            blank[name] = None if name.startswith("n_") else ""
            assert name.startswith("n_") == ("int" in str(field.annotation)), name
    v = VariantEvidence.model_validate(blank)
    assert v.model_dump(mode="json") == blank
    props = VariantEvidence.model_json_schema()["properties"]
    for name in ("confidence", "inh_unknown"):
        assert name not in props
    assert not [n for n, p in props.items() if "unknown" in str(p) or p.get("type") == "boolean"]


def test_a_v1_record_is_read_in_the_current_shape():
    from conftest import make_v1_variant

    from col4a1a2.extract.schema import ROUTES, unstated_route, upgrade

    v = upgrade(make_v1_variant(n_probands=3, n_families=0, n_tested=0, inh_unknown=3))
    VariantEvidence.model_validate(v)
    assert set(v) == set(VariantEvidence.model_fields)
    assert (v["n_families"], v["n_tested"], *(v[r] for r in ROUTES)) == (None,) * 5, "v1's zeros meant not stated"
    assert v["reported_family_before"] == "" and unstated_route(v) is None
    v = upgrade(make_v1_variant(n_probands=3, inh_inherited=1, inh_unknown=2, same_family_as_prior_report=True,
                                prior_report_reason="ref. 4", notes="table only"))
    assert [v[r] for r in ROUTES] == [0, 0, 1] and unstated_route(v) == 2
    assert v["reported_family_before"] == "yes" and v["evidence_notes"] == "table only ref. 4"
    assert upgrade(v) is v


def test_schema_roundtrip_and_json_schema():
    ex = PaperExtraction(pmid="2", paper_type=PaperType.review)
    assert PaperExtraction.model_validate_json(ex.model_dump_json()) == ex
    schema = PaperExtraction.model_json_schema()
    assert "variants" in schema["properties"]


def test_region_attribution_separates_supplement_from_figure_evidence():
    from col4a1a2.sources.fulltext import PaperText

    pt = PaperText(pmid="1", pmcid="PMC1", title="T", abstract="", body="The proband carried c.1A>T.",
                   n_tables=0,
                   supplements=[("eTable 2", "=== SUPPLEMENTARY FILE: eTable 2 ===\nP1 | COL4A1 | c.2G>C")],
                   figures=[("Figure 4", "=== FIGURE TRANSCRIPTION (MODEL-GENERATED, NOT AUTHOR TEXT): Figure 4 ===\nexon 3 | c.3T>A")])
    text, regions = pt.as_prompt_text(), pt.regions()

    def extraction(quote):
        return PaperExtraction(pmid="1", paper_type=PaperType.cohort, variants=[_variant([quote])])

    body = ground(extraction("The proband carried c.1A>T."), text, regions)
    assert body.region_counts == {"body": 1} and body.model_transcribed_only == []

    supp = ground(extraction("P1 | COL4A1 | c.2G>C"), text, regions)
    assert supp.region_counts == {"supplement": 1}
    assert supp.model_transcribed_only == [], "a deterministic parse is verifiable; no review needed"

    fig = ground(extraction("exon 3 | c.3T>A"), text, regions)
    assert fig.region_counts == {"figure_transcript": 1}
    assert fig.figure_sourced == ["c.1537G>A"]
    assert fig.model_transcribed_only == ["c.1537G>A"] and fig.needs_review
    assert fig.quote_regions[0][2] == "figure_transcript:Figure 4"


def test_a_body_quote_does_not_launder_figure_sourced_evidence():
    """Pairing a figure quote with a generic body sentence must not hide the
    figure provenance, or figure-derived records pass as body text."""
    from col4a1a2.sources.fulltext import PaperText

    pt = PaperText(pmid="1", pmcid=None, title="T", abstract="",
                   body="Variant positions are depicted in Figure 4.", n_tables=0,
                   figures=[("Figure 4", "=== FIGURE TRANSCRIPTION (MODEL-GENERATED, NOT AUTHOR TEXT): Figure 4 ===\nexon 3 | c.3T>A")])
    text, regions = pt.as_prompt_text(), pt.regions()
    ex = PaperExtraction(pmid="1", paper_type=PaperType.cohort,
                         variants=[_variant(["Variant positions are depicted in Figure 4.", "exon 3 | c.3T>A"])])
    rep = ground(ex, text, regions)
    assert rep.figure_sourced == ["c.1537G>A"], "any figure support must be flagged"
    assert rep.model_transcribed_only == [], "it is not figure-only; it also has a body quote"
    assert rep.needs_review


def test_a_variant_named_only_in_a_figure_is_figure_sourced_whatever_its_quotes():
    from col4a1a2.sources.fulltext import PaperText

    def flagged(body, **kw):
        pt = PaperText(pmid="1", pmcid=None, title="T", abstract="", body=body, n_tables=0,
                       figures=[("Figure 3", "=== FIGURE TRANSCRIPTION (MODEL-GENERATED, NOT AUTHOR TEXT): Figure 3 ===\nP1 | c.1537G>A")])
        ex = PaperExtraction(pmid="1", paper_type=PaperType.cohort,
                             variants=[_variant(["Two patients had initiation-site mutations."], **kw)])
        return ground(ex, pt.as_prompt_text(), pt.regions()).figure_sourced == ["c.1537G>A"]

    assert flagged("Two patients had initiation-site mutations.")
    assert not flagged("Two patients had initiation-site mutations. One was c.1537G>A.")
    assert not flagged("Two patients had initiation-site mutations. One was p.Gly513Ser.", variant_hgvs_p="p.Gly513Ser")


def test_quote_spanning_two_regions_does_not_ground():
    from col4a1a2.sources.fulltext import PaperText

    pt = PaperText(pmid="1", pmcid=None, title="T", abstract="", body="ends here", n_tables=0,
                   supplements=[("eTable", "starts there")])
    text, regions = pt.as_prompt_text(), pt.regions()
    ex = PaperExtraction(pmid="1", paper_type=PaperType.cohort, variants=[_variant(["ends here starts there"])])
    assert ground(ex, text, regions).grounded_quotes == 0
    # Without regions the same quote still matches, so the stricter behaviour is opt-in.
    assert ground(ex, text).grounded_quotes == 1


def test_as_prompt_text_is_unchanged_when_nothing_is_appended():
    from col4a1a2.sources.fulltext import PaperText

    pt = PaperText(pmid="1", pmcid=None, title="T", abstract="A", body="B", n_tables=0)
    assert pt.as_prompt_text() == "TITLE: T\n\nABSTRACT:\nA\n\nBODY:\nB"
    assert [r.kind for r in pt.regions()] == ["title", "abstract", "body"]
