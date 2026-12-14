"""Triage cache and gene-linked-variant promoter (offline)."""

import json

from conftest import make_provenance

from col4a1a2.config import Prices
from col4a1a2.extract.llm import Policy, ResponseArchive, SpendMeter
from col4a1a2.extract.triage import TRIAGE_PROMPT_VERSION, TriageCache, TriageDecision, llm_verdict
from col4a1a2.sources.pubtator import gene_linked_variants


def test_cache_round_trips_and_keys_on_prompt_version(tmp_path):
    p = tmp_path / "triage.jsonl"
    c = TriageCache(p)
    assert c.get("111", "m") is None
    c.put("111", TriageDecision(read_full_text=True, reason="case report"), {"input": 10, "output": 2},
          make_provenance())

    reread = TriageCache(p)
    r = reread.get("111", "m")
    assert r is not None and r["read_full_text"] is True
    assert r["triage_prompt_version"] == TRIAGE_PROMPT_VERSION
    assert reread.hits == 1

    # A bumped prompt version must miss, so decisions are re-made rather than reused.
    stale = json.loads(p.read_text().split("\n")[0])
    stale["triage_prompt_version"] = "t0"
    p.write_text(json.dumps(stale) + "\n")
    assert TriageCache(p).get("111", "m") is None


def test_gene_linked_variants_filters_by_corresponding_gene():
    doc = {"passages": [{"annotations": [
        # COL4A1 (1282): kept
        {"text": "c.1537G>A", "infons": {"type": "Variant", "hgvs": "c.1537G>A", "gene_ids": [1282], "gene_id": 1282}},
        # COL3A1 (1281): dropped, even though it is a variant mention
        {"text": "p.Gly987Ser", "infons": {"type": "Variant", "hgvs": "p.G987S", "gene_ids": [1281], "gene_id": 1281}},
        # no gene link at all: dropped
        {"text": "p.G2019S", "infons": {"type": "Variant", "hgvs": "p.G2019S"}},
        # a gene mention is not a variant mention
        {"text": "COL4A1", "infons": {"type": "Gene", "identifier": "1282"}},
    ]}]}
    out = gene_linked_variants(doc, {"1282", "1284"})
    assert [v["hgvs"] for v in out] == ["c.1537G>A"]


def test_gene_linked_variants_deduplicates_repeated_mentions():
    ann = {"text": "c.1537G>A", "infons": {"type": "Variant", "hgvs": "c.1537G>A", "gene_id": 1282}}
    doc = {"passages": [{"annotations": [ann]}, {"annotations": [ann]}]}
    assert len(gene_linked_variants(doc, {"1282"})) == 1


def test_a_spent_budget_defers_new_verdicts_but_still_serves_cached_ones(fake_anthropic, tmp_path):
    """Deferred means no verdict at all, so the ledger shows the paper untriaged
    rather than recording a guess."""
    cache = TriageCache(tmp_path / "triage.jsonl")
    client = fake_anthropic(default_output=TriageDecision(read_full_text=True, reason="case report"))
    archive = ResponseArchive(None)
    meter = SpendMeter(lambda m: Prices(input=1.0, output=1.0), archive, budget_usd=1e-9)
    policy = Policy("m", "low", archive)
    first = llm_verdict(client, cache, meter, policy, "1", "T", "A")
    assert first["read_full_text"] is True and meter.over_budget()
    assert llm_verdict(client, cache, meter, policy, "2", "T", "A") is None
    assert len(client.calls) == 1, "no call once the budget is spent"
    assert llm_verdict(client, cache, meter, policy, "1", "T", "A")["read_full_text"] is True, \
        "a cached verdict costs nothing and is served whatever the budget"


SNIPPET_COHORT = (
    "we excluded pathogenic <m>variants</m> of other causative genes, including 3 pathogenic <m>variants</m> "
    "(@VARIANT_p.T1144R_COL4A1_human @VARIANT_tmVar:c|SUB|C|3431|G;HGVS:c.3431C>G;VariantGroup:6;"
    "CorrespondingGene:1282;RS#:769021800;CorrespondingSpecies:9606 @@@c.3431C>G@@@) in "
    "@<m>GENE_COL4A1</m> @GENE_1282 @@@COL4A1@@@.")


def test_a_snippet_naming_a_human_variant_in_our_gene_shows_a_carrier():
    from col4a1a2.sources.pubtator import snippet_carrier

    genes = {"1282", "1284"}
    assert snippet_carrier([SNIPPET_COHORT], genes)
    mouse = SNIPPET_COHORT.replace("CorrespondingSpecies:9606", "CorrespondingSpecies:10090")
    assert not snippet_carrier([mouse.replace("@GENE_1282", "@GENE_12826")], genes)
    words = "Two patients carried a de novo @GENE_COL4A2 @GENE_1284 @@@COL4A2@@@ <m>variant</m>."
    assert snippet_carrier([words], genes)
    assert not snippet_carrier([words.replace("patients", "mice")], genes)
    assert not snippet_carrier(["@GENE_COL4A1 @GENE_1282 @@@COL4A1@@@ expression rose in patients"], genes)
    assert snippet_carrier(["Two patients carried @GENE_1282 @@@COL4A1@@@ variants with variable expressivity"],
                           genes), "expressivity is about carriers, not expression"
    assert not snippet_carrier([], genes)
    # What PubTator annotates is still part of the sentence: an Alport gene, an
    # rs number or a species it recognized excludes as the plain word would.
    for other in ("@GENE_COL4A3 @GENE_1285 @@@COL4A3@@@", "@SPECIES_10090 @@@mice@@@",
                  "@VARIANT_tmVar:rs34004222;RS#:34004222 @@@rs34004222@@@"):
        assert not snippet_carrier([f"{words} Also seen with {other}."], genes), other
    # A carrier word starts a word.
    assert not snippet_carrier(["This showcases @GENE_COL4A1 @GENE_1282 @@@COL4A1@@@ biology."], genes)
    assert snippet_carrier(["Three children harbouring @GENE_COL4A1 @GENE_1282 @@@COL4A1@@@ variants."], genes)


def _signals(**kw):
    from col4a1a2.extract.triage import keyword_signals

    return keyword_signals(kw.pop("title", "T"), kw.pop("abstract", ""), hints=[], gene_ids={"1282"},
                           search_hit=False, **{"linked": [], **kw})


def test_evidence_beyond_the_abstract_overrides_a_negative_answer():
    from col4a1a2.extract.triage import decide

    tr = {**_signals(snippet_carrier=True), "llm_keep": False}
    assert decide(tr) and tr["promoted_by"] == "pubtator_snippet"
    tr = {**_signals(clinvar_cited=True, abstract="Exome sequencing of 200 families found pathogenic variants."), "llm_keep": False}
    assert decide(tr) and tr["promoted_by"] == "clinvar"
    tr = {**_signals(clinvar_cited=True, abstract="Standards for the interpretation of sequence data."),
          "llm_keep": False}
    assert not decide(tr), "a ClinVar citation needs a clinical abstract: guidelines are cited for every gene"


def test_an_abstract_linked_variant_no_longer_overrides_the_model():
    """Measured: 0 of 47 papers it kept against the model yielded a variant."""
    from col4a1a2.extract.triage import decide

    linked = [{"text": "G498V", "hgvs": "p.G498V", "gene_id": "1282", "rsid": None}]
    tr = {**_signals(linked=linked), "llm_keep": False}
    assert not decide(tr) and "promoted_by" not in tr
    assert decide({**_signals(linked=linked), "llm_keep": True})
    deferred = {**_signals(linked=linked), "deferred": True}
    assert decide(deferred) and deferred["promoted_by"] == "pubtator_linked_variant"
    rs_only = [{"text": "rs3742207", "hgvs": None, "gene_id": "1282", "rsid": "rs3742207"}]
    assert not decide({**_signals(linked=rs_only), "deferred": True})


def test_the_body_scan_counts_units_naming_a_gene_beside_a_variant():
    from col4a1a2.extract.triage import body_carrier_units, promote_on_body

    body = ("We screened 300 patients.\nCOL4A1\tc.2263G>A\tp.Gly755Arg\theterozygous\n"
            "HTRA1 c.1108C>T was found in two. A COL4A2 G1389R carrier was also seen. "
            "COL4A1 expression rose 2.3-fold; col4a1 c.123G>A mice were used.")
    assert body_carrier_units(body) == 2, "a table row and a sentence; expression and a mouse allele are not"
    assert body_carrier_units("COL4A1 and p53 were measured in 12 tumours.") == 0
    tr = {"keep": False, "promote": False}
    assert promote_on_body(tr, 1) and tr["promoted_by"] == "body_scan" and tr["keep"]
    kept = {"keep": True, "promote": False}
    assert not promote_on_body(kept, 5) and "promoted_by" not in kept, "a kept paper needs no promoting"
    assert not promote_on_body({"keep": False, "promote": False}, 0)


def test_the_body_scan_reads_stops_frameshifts_and_genomic_forms():
    from col4a1a2.extract.triage import body_carrier_units

    for v in ("p.R538*", "p.Arg538*", "p.(Arg538*)", "p.Gln1334X", "R538X", "R538*", "Arg538Ter", "p.Pro352fs",
              "p.P352fs", "g.110150367G>A", "chr13:110150367G>A", "chr13:g.110150367G>A"):
        assert body_carrier_units(f"One patient carried COL4A1 {v} in exon 20.") == 1, v
    for not_one in ("COL4A1 was reduced to 538 units.", "cg19252199 | COL4A1 | chr13:110960924-110961143",
                    "rs4773144 | chr13:110960711 | COL4A2 | Intron 3", "COL4A1 and the G-protein were measured (grant 2X).",
                    "COL4A1 levels rose; p.R was not studied."):
        assert body_carrier_units(not_one) == 0, not_one


def test_a_unit_is_not_cut_at_a_mid_sentence_abbreviation():
    from col4a1a2.extract.triage import body_carrier_units

    assert body_carrier_units("In COL4A1 (Fig. 2) we found p.G1580R in two siblings.") == 1
    assert body_carrier_units("COL4A1 carriers were reported by Smith et al. who found c.2263G>A.") == 1
    assert body_carrier_units("COL4A1 was sequenced. Another gene carried c.2263G>A.") == 0, "a sentence end still cuts"
