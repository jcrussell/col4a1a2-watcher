"""`release build`: built from tracked files alone, complete and partial records by default, deterministic."""

import csv
import json
import re

import pytest
from conftest import make_challenge_row, make_extraction_row, make_settings, make_triage_row, make_variant

from col4a1a2 import geo, jsonl, publish, schemas
from col4a1a2.extract.challenge import record_key
from col4a1a2.extract.rows import records_digest_for
from col4a1a2.ledger import Ledger


def _challenge(row, verdicts, *, disputed=(), digest=None, fields=None):
    return make_challenge_row(
        row["pmid"], text_sha256=row["text_sha256"], records_digest=digest or records_digest_for(row),
        challenge={"pmid": row["pmid"], "duplicate_record_keys": [], "missed_variants": [], "notes": "",
                   "verdicts": [{"record_key": k, "verdict": v, "explanation": f"problem with {k}",
                                 "fields_contradicted": ["n_probands"] if v == "disputed" else [],
                                 "fields_unsettled": (fields or {}).get(k, [])}
                                for k, v in verdicts.items()]},
        report={"pmid": row["pmid"], "disputed": list(disputed), "fabricated": [], "duplicates": []})


@pytest.fixture
def world(tmp_path):
    """Tracked files only -- no snapshot directory exists, exactly as in CI."""
    st = make_settings(tmp_path)
    led = Ledger(st.curated_dir / "ledger.jsonl")
    variants = [
        make_variant(variant_as_written="c.1G>A", evidence_quotes=["Quote, with a comma and \"marks\"."]),
        make_variant(variant_as_written="c.2G>A", n_probands_inherited=1),
        make_variant(variant_as_written="c.3G>A"),
        make_variant(variant_as_written="c.4G>A"),
    ]
    row = make_extraction_row("1", variants=variants)
    other = make_extraction_row("2", variants=[make_variant(variant_as_written="c.9G>A")])
    jsonl.write(st.extractions, [row, other])
    keys = [record_key("1", i, v) for i, v in enumerate(variants)]
    jsonl.write(st.curated_dir / "challenges.jsonl", [
        _challenge(row, {keys[0]: "upheld", keys[1]: "disputed", keys[2]: "unverifiable", keys[3]: "unverifiable"},
                   disputed=[keys[1]], fields={keys[2]: ["n_families"]}),
        # A challenge of earlier records for paper 2: stale, so paper 2 is not reviewed.
        _challenge(other, {record_key("2", 0, other["extraction"]["variants"][0]): "upheld"}, digest="earlier"),
    ])
    for pmid, keep, oa in (("1", True, True), ("2", True, True), ("3", True, False), ("4", False, True)):
        led.record_candidate(pmid=pmid, doi=None, title=f"Paper {pmid}", journal="J",
                             first_pub_date=f"2026-0{pmid}-01", is_open_access=oa, has_pmcid=oa,
                             found_by={"europepmc"}, dropped_at="")
        led.record_triage(pmid, {"keep": keep, "llm_keep": keep, "llm_reason": "r",
                                 "pubtator_gene_linked_variant": False})
    jsonl.append(st.curated_dir / "triage.jsonl", make_triage_row("1"))
    for r in (row, other):
        led.record(identity=r["pmid"], stage="extracted", text_sha256=r["text_sha256"],
                   prompt_version=r["prompt_version"], requested_model=r["requested_model"], attempts=0)
    assert not st.snapshot_root.exists()
    return st, keys


def test_the_default_release_is_complete_and_partial_records(world):
    st, keys = world
    rel = publish.gather(st)
    assert [e["record_key"] for e in rel.evidence] == [keys[0], keys[2]], \
        "disputed, unverifiable-naming-no-field (it contradicts itself) and stale-challenge records stay out"
    by = {e["record_key"]: e for e in rel.evidence}
    assert by[keys[0]]["completeness"] == "complete" and by[keys[0]]["review_flags"] == ""
    assert by[keys[2]]["completeness"] == "partial" and by[keys[2]]["unsettled"] == "n_families"
    assert by[keys[2]]["review_flags"] == ""
    assert by[keys[2]]["n_families"] is None and by[keys[2]]["n_probands"] == 1
    assert rel.n_extracted == 5
    assert "2 of 5 extracted records. 1 are complete" in rel.selection() and "1 are partial" in rel.selection()


def test_a_partial_record_publishes_its_unsettled_counts_empty_never_zero(world):
    st, keys = world
    row = jsonl.read(st.extractions)[0]
    verdicts = {keys[0]: "upheld", keys[1]: "unverifiable", keys[2]: "upheld", keys[3]: "unverifiable"}
    jsonl.append(st.curated_dir / "challenges.jsonl", _challenge(
        row, verdicts, fields={keys[1]: ["n_families", "inheritance"], keys[3]: ["variant_as_written", "n_probands"]}))
    rel = publish.gather(st)
    by = {e["record_key"]: e for e in rel.evidence}
    assert set(by) == set(keys), "an abstention holds nothing back"
    assert by[keys[2]]["completeness"] == "complete"
    p = by[keys[1]]
    assert p["completeness"] == "partial" and p["unsettled"] == "inheritance, n_families"
    assert p["n_families"] is None and p["n_probands_inherited"] is None
    assert p["n_probands"] == 1, "a settled count is kept"
    d = by[keys[3]]
    assert d["variant_as_written"] == "c.4G>A" and d["n_probands"] is None, "marked, and shown as the paper writes it"
    assert d["unsettled"] == "n_probands, variant_as_written" and d["clinvar"] is None
    assert not any(keys[3] in json.dumps(v) for v in rel.variants) and "could not settle the variant" in rel.selection()
    assert "whose variant, gene or carrier the review could not settle" in rel.unkeyed_note()


def test_a_count_the_paper_does_not_state_is_empty_and_named(world):
    st, _ = world
    v = make_variant(variant_as_written="c.7G>A", n_probands=3, n_families=None, n_tested=None, n_carriers=0)
    row = make_extraction_row("1", variants=[v])
    jsonl.append(st.extractions, {**row, "written_at": "2999-01-01T00:00:00+00:00"})
    jsonl.append(st.curated_dir / "challenges.jsonl", _challenge(row, {record_key("1", 0, v): "upheld"}))
    [e] = [e for e in publish.gather(st).evidence if e["pmid"] == "1"]
    assert e["completeness"] == "complete", "not stated is the paper's gap, not the review's"
    assert (e["n_families"], e["n_tested"], e["n_probands"], e["n_carriers"]) == (None, None, 3, 0)
    assert {"n_families", "n_tested"} < set(e["not_stated"].split(", ")) and e["unsettled"] == ""


def test_a_variant_whose_every_proband_count_is_unsettled_is_variant_only():
    from col4a1a2.publish.variants import roll_up

    base = {"gene": "COL4A1", "protein_key": "NP_001836.3:p.Gly1Arg", "variant_key": "NM_001845.6:c.1G>A",
            "key_level": "coding", "grch38": "", "variant_type": "missense_glycine", "paper_type": "case_report",
            "n_families": None, "n_tested": None, "n_probands_de_novo_confirmed": None,
            "n_probands_de_novo_assumed": None, "n_probands_inherited": None, "reported_function": "",
            "reported_family_before": "",
            "phenotype_systems": "", "year": "2020", "normalization_flags": "", "completeness": "partial"}
    [v] = roll_up([{**base, "pmid": "1", "n_probands": None}, {**base, "pmid": "2", "n_probands": None}])
    assert v["completeness"] == "variant_only" and v["n_papers_unsettled"] == 2
    assert (v["probands_min"], v["probands_max"], v["screened_carriers"]) == (None, None, 0), \
        "no settled count is published empty, never 0; no screen is a true 0"
    assert (v["families_min"], v["families_max"]) == (None, None)
    [v] = roll_up([{**base, "pmid": "1", "n_probands": None}, {**base, "pmid": "2", "n_probands": 3}])
    assert v["completeness"] == "partial" and v["n_papers_unsettled"] == 1 and v["probands_min"] == 3
    [v] = roll_up([{**base, "pmid": "1", "n_probands": 2, "n_families": None, "completeness": "complete"},
                   {**base, "pmid": "2", "n_probands": 3, "n_families": 1, "completeness": "complete"}])
    assert v["completeness"] == "complete" and (v["families_min"], v["families_max"]) == (1, 1), \
        "an unsettled count is left out of the range, not read as 0"


def test_all_releases_everything_with_the_reasons(world):
    st, _keys = world
    rel = publish.gather(st, include_all=True)
    by = {e["variant_as_written"]: e for e in rel.evidence}
    assert len(by) == 5
    assert by["c.2G>A"]["reviewer_verdict"] == "disputed" and "disputed" in by["c.2G>A"]["review_flags"]
    assert by["c.2G>A"]["reviewer_problem"].startswith("problem with")
    assert by["c.3G>A"]["review_flags"] == ""
    assert by["c.4G>A"]["reviewer_verdict"] == "not reviewed", "unverifiable, and names nothing it could not verify"
    assert by["c.9G>A"]["reviewer_verdict"] == "not reviewed", "a stale challenge must not attach"
    assert "including those the adversarial review disputed" in rel.selection()


def test_literature_status_for_each_class(world):
    st, _ = world
    status = {r["pmid"]: r["status"] for r in publish.gather(st).literature}
    assert status == {"1": "extracted", "2": "extracted", "3": "kept_not_read", "4": "not_relevant"}
    assert Ledger(st.curated_dir / "ledger.jsonl").summary()["kept_not_extracted"] == 1, \
        "the ledger's backlog and the release's statuses come from one rule"
    n = {r["pmid"]: r["n_records"] for r in publish.gather(st).literature}
    assert n["1"] == 2 and n["2"] == 0, "n_records counts this release's rows"


def test_the_release_validates_round_trips_and_is_byte_identical(world, tmp_path):
    st, _ = world
    out1, out2 = tmp_path / "a", tmp_path / "b"
    publish.write(publish.gather(st), out1)
    publish.write(publish.gather(st), out2)
    for p in sorted(out1.rglob("*")):
        if p.is_file():
            assert p.read_bytes() == (out2 / p.relative_to(out1)).read_bytes(), f"{p.name} differs between runs"
    for name in ("evidence.jsonl", "attestations.jsonl", "literature.jsonl"):
        for r in jsonl.read(out1 / "data" / name):
            schemas.validate(out1 / "data" / name, r)
    rows = list(csv.DictReader((out1 / "data" / "evidence.csv").open()))
    assert rows[0]["evidence_quotes"] == 'Quote, with a comma and "marks".'
    schemas.validate(out1 / "data" / "datapackage.json", json.loads((out1 / "data" / "datapackage.json").read_text()))


def test_every_output_carries_the_notice(world, tmp_path):
    st, _ = world
    rel = publish.gather(st)
    written = publish.write(rel, tmp_path / "s")
    pkg = json.loads((tmp_path / "s" / "data" / "datapackage.json").read_text())
    pages = [(tmp_path / "s" / n).read_text() for n in ("index.html", "data.html", "pipeline.html",
                                                         "downloads.html", "sources.html")]
    readme = (tmp_path / "s" / "data" / "README.txt").read_text()
    # Every table is shipped beside the README that carries the notice.
    assert all(p.parent == tmp_path / "s" / "data" for p in written if p.suffix in (".csv", ".jsonl"))
    for text in (pkg["description"], *pages, readme, *[r["description"] for r in pkg["resources"]]):
        assert "Machine-extracted" in text and "not clinical advice" in text
        assert "No person has yet read these records" in text and "accuracy has not been measured" in text
    # CC BY covers our fields; the quotes stay under each article's copyright.
    for text in (pkg["licenses"][0]["description"], *pages, readme):
        assert "CC BY 4.0" in text and "does not cover the quotes" in text
    fields = schemas.flat_fields(schemas.EvidenceRow)
    assert set(publish.EXCERPT_COLUMNS) == {c for c, f in fields.items() if "not CC BY" in (f.description or "")}
    assert [f["name"] for f in pkg["resources"][0]["schema"]["fields"]] == list(schemas.flat_fields(schemas.EvidenceRow))


def test_the_page_makes_no_requests_elsewhere(world, tmp_path):
    st, _ = world
    publish.write(publish.gather(st), tmp_path / "s")
    from col4a1a2.publish.sources import SOURCES

    credited = {re.match(r"https?://[^/]+", s.url).group(0) for s in SOURCES}
    for name in ("index.html", "data.html", "pipeline.html", "sources.html"):
        html = (tmp_path / "s" / name).read_text()
        hosts = set(re.findall(r'(?:src|href)="(https?://[^/"]+)', html))
        assert not re.findall(r'src="https?://', html), name
        # Links, not requests: the license, the repository, PubMed, and on the Sources page the sources it
        # credits. Nothing is loaded from elsewhere.
        assert hosts <= {"https://creativecommons.org", "https://github.com", "https://pubmed.ncbi.nlm.nih.gov"} \
            | (credited if name == "sources.html" else set()), (name, hosts)
        assert "<script src" not in html and "<link" not in html, name
        assert "@@" not in html.split('id="data-json">')[0], f"{name}: an unfilled placeholder"


def test_a_labels_file_without_a_schema_stops_the_release(world):
    """The notice must never state a spot-check rate nothing validates."""
    st, _ = world
    st.labels_dir.mkdir()
    (st.labels_dir / "checks.jsonl").write_text("{}\n")
    with pytest.raises(RuntimeError, match="no schema"):
        publish.gather(st)


def test_a_record_the_reviewer_calls_a_duplicate_is_not_released(world):
    """It would count the same carriers twice."""
    st, keys = world
    rows = jsonl.read(st.curated_dir / "challenges.jsonl")
    rows[0]["report"]["duplicates"] = [keys[0]]
    jsonl.write(st.curated_dir / "challenges.jsonl", rows)
    assert [e["record_key"] for e in publish.gather(st).evidence] == [keys[2]]
    flags = {e["record_key"]: e["review_flags"] for e in publish.gather(st, include_all=True).evidence}
    assert flags[keys[0]] == "duplicate"


def test_the_data_date_moves_when_only_challenges_change(world):
    """New challenges change which records are released, so they date the release."""
    st, _ = world
    before = publish.gather(st).data_as_of
    rows = jsonl.read(st.curated_dir / "challenges.jsonl")
    rows[0]["written_at"] = "2999-01-01T00:00:00+00:00"
    jsonl.write(st.curated_dir / "challenges.jsonl", rows)
    assert publish.gather(st).data_as_of == "2999-01-01" != before


def test_the_data_date_moves_when_only_clinvar_changes(world):
    """ClinVar's rows change the variants table, so they date the release too."""
    st, _ = world
    before = publish.gather(st).data_as_of
    jsonl.append(st.curated_dir / "clinvar.jsonl", {
        "clinvar_release": "2999-02-01", "variation_id": "1", "allele_id": "1", "gene": "COL4A1",
        "name": "NM_001845.6(COL4A1):c.1G>A", "variant_type": "single nucleotide variant",
        "classification": "Pathogenic", "review_status": "reviewed by expert panel", "stars": 3,
        "n_submitters": 1, "last_evaluated": "", "grch38": "", "hgvs_c": "NM_001845.6:c.1G>A", "hgvs_p": "",
        "present": True, "written_at": "2999-02-02T00:00:00+00:00"})
    assert publish.gather(st).data_as_of == "2999-02-02" != before


def test_an_object_is_columns_in_the_csv_and_the_jsonl_says_so(world, tmp_path):
    st, _ = world
    publish.write(publish.gather(st), tmp_path / "s")
    data = tmp_path / "s" / "data"
    with (data / "variants.csv").open(newline="") as f:
        assert [c for c in next(csv.reader(f)) if c.startswith("clinvar")] == [
            "clinvar_match", "clinvar_variation_ids", "clinvar_classification", "clinvar_stars"], "as before the object"
    with (data / "evidence.csv").open(newline="") as f:
        row = next(csv.DictReader(f))
    assert row["clinvar_match"] == "" and row["clinvar_unreported"] == "", "no ClinVar record is empty cells"
    assert jsonl.read(data / "evidence.jsonl")[0]["clinvar"] is None
    pkg = {r["name"]: r for r in json.loads((data / "datapackage.json").read_text())["resources"]}
    for name in ("evidence", "variants"):
        with (data / f"{name}.csv").open(newline="") as f:
            assert next(csv.reader(f)) == [c["name"] for c in pkg[name]["schema"]["fields"]]
        assert "one object, clinvar" in pkg[name]["notes"]
    assert "notes" not in pkg["literature"]


def _retraction(pmid, status, written_at="2999-03-01T00:00:00+00:00"):
    return {"pmid": pmid, "status": status, "pub_types": ["Retracted Publication"] if status == "retracted" else [],
            "corrections": [], "written_at": written_at}


def test_a_retracted_paper_leaves_the_release_and_says_so(world, tmp_path):
    st, keys = world
    before = publish.gather(st)
    assert "Retraction status has not been checked" in before.selection()
    jsonl.append(st.curated_dir / "retractions.jsonl", _retraction("1", "retracted"))
    jsonl.append(st.curated_dir / "retractions.jsonl", _retraction("2", "none"))
    rel = publish.gather(st)
    assert rel.evidence == [], "paper 1's complete and partial records are both held back"
    assert rel.data_as_of == "2999-03-01", "a retraction changes the release, so it dates it"
    lit = {r["pmid"]: r for r in rel.literature}
    assert lit["1"]["withdrawn"] == "retracted" and lit["1"]["n_records"] == 0 and lit["1"]["status"] == "extracted"
    assert lit["2"]["withdrawn"] == ""
    assert "checked against Europe PMC for 2 of the 2 papers read; 1 is retracted" in rel.selection()
    schemas.write_document(st.curated_dir / "retractions_manifest.json", {
        "requested": 2, "resolved": 2, "statuses": {"none": 1, "retracted": 1}, "appended": 0,
        "network_requests": 1, "cache_hits": 0, "written_at": "2999-03-02T00:00:00+00:00"})
    assert "checked against Europe PMC on 2999-03-02 for 2 of the 2" in publish.gather(st).selection(), \
        "the note says when the check ran"
    jsonl.append(st.curated_dir / "retractions.jsonl", _retraction("2", "concern"))
    assert "1 carries a journal's expression of concern" in publish.gather(st).selection()
    flags = {e["record_key"]: e["review_flags"] for e in publish.gather(st, include_all=True).evidence}
    assert all("retracted" in flags[k] for k in keys)
    from col4a1a2.publish import funnel

    assert ("retracted", 4, 1) in funnel.held_back(rel.reviews), "named among the reasons; sole for the complete one"
    publish.write(rel, tmp_path / "s")
    assert "1 is retracted" in (tmp_path / "s" / "data" / "README.txt").read_text()


def test_a_paper_removed_on_request_leaves_the_release(world):
    st, _ = world
    schemas.write_document(st.curated_dir / "suppressed.json", {"papers": [
        {"pmid": "1", "reason": "an author's request", "written_at": "2999-04-01T00:00:00+00:00"}]})
    rel = publish.gather(st)
    assert rel.evidence == [] and rel.data_as_of == "2999-04-01"
    assert {r["pmid"]: r["withdrawn"] for r in rel.literature}["1"] == "removed_on_request"
    assert "1 paper was removed on request." in rel.selection()


def test_a_withdrawn_paper_is_marked_on_the_page_and_never_an_example(world, tmp_path):
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    for pmid, date in (("7", "2026-09-01"), ("8", "2026-08-01")):
        led.record_candidate(pmid=pmid, doi=None, title=f"Paper {pmid}", journal="J", first_pub_date=date,
                             is_open_access=True, has_pmcid=True, found_by={"pubtator"})
        led.record_triage(pmid, {"keep": False, "llm_keep": False, "llm_reason": "no",
                                 "pubtator_gene_linked_variant": False})
    assert next(e for e in publish.gather(st).funnel["examples"] if e["branch"] == "not_relevant")["pmid"] == "7"
    schemas.write_document(st.curated_dir / "suppressed.json", {"papers": [
        {"pmid": "7", "reason": "an author's request", "written_at": "2999-04-01T00:00:00+00:00"}]})
    rel = publish.gather(st)
    assert next(e for e in rel.funnel["examples"] if e["branch"] == "not_relevant")["pmid"] == "8", \
        "a paper removed on request is not shown as the pipeline's example"
    publish.write(rel, tmp_path / "s")
    html = (tmp_path / "s" / "data.html").read_text()
    assert '"withdrawn":"removed_on_request"' in html, "the Literature table carries withdrawn, as the Sources page says"


def test_a_protein_only_clinvar_match_is_marked_on_the_page(world, tmp_path):
    st, _ = world
    publish.write(publish.gather(st), tmp_path / "s")
    html = (tmp_path / "s" / "data.html").read_text()
    assert '(protein ? "† " : "")' in html and "A dagger (†)" in html


def test_a_rows_details_carry_clinvars_side(world, tmp_path):
    st, _ = world
    publish.write(publish.gather(st), tmp_path / "s")
    html = (tmp_path / "s" / "data.html").read_text()
    assert html.count("clinvarSection(r.clinvar, ") == 2, "one section, on both tables' rows"
    used = set(re.findall(r"\bE\.(clinvar_\w+)", html))
    assert used and used <= set(schemas.flat_fields(schemas.EvidenceRow)), "each label's hint is a published column's"


def test_the_sources_page_says_where_to_report_an_error_or_ask_for_removal(world, tmp_path):
    from col4a1a2 import __repository__

    st, _ = world
    publish.write(publish.gather(st), tmp_path / "s")
    html = (tmp_path / "s" / "sources.html").read_text()
    assert 'id="removal"' in html and f'href="{__repository__}/issues"' in html
    assert "ask for a paper's records to be removed" in html
    footer = (tmp_path / "s" / "index.html").read_text().split("<footer>")[1]
    assert "/issues" not in footer, "the footer is the license and the version alone"


def test_a_placeholder_inside_the_data_is_left_alone(world, tmp_path):
    st, _ = world
    rows = jsonl.read(st.extractions)
    rows[0]["extraction"]["variants"][0]["phenotype_details"] = "@@NOTICE@@ <b>x</b>"
    jsonl.write(st.extractions, rows)
    publish.write(publish.gather(st), tmp_path / "s")
    html = (tmp_path / "s" / "data.html").read_text()
    assert "@@NOTICE@@ \\u003cb\\u003ex" in html, "data must be embedded verbatim and escaped"


def test_normalization_columns_come_from_the_tracked_answers(world):
    """`release build` reads Ensembl's stored answers and never asks Ensembl itself."""
    from col4a1a2 import normalize

    st, _ = world
    v = publish.gather(st, include_all=True).evidence[0]
    assert v["normalization_flags"] == "not-normalized" and v["variant_key"] == ""
    rec = next(r for r in jsonl.read(st.extractions) if r["pmid"] == "1")["extraction"]["variants"][0]
    q = normalize.query_for(rec)
    jsonl.append(st.normalized, {
        "query_key": normalize.query_key(q), **q, "ensembl_release": 116, "status": "ok", "error": "",
        "build_inferred": None, "chrom": "13", "start": 5, "end": 5, "allele_string": "G/A",
        "hgvs_c": q["notation"], "hgvs_p": "", "consequence": ["start_lost"],
        "written_at": "2999-01-01T00:00:00+00:00"})
    rel = publish.gather(st, include_all=True)
    row = next(e for e in rel.evidence if e["record_key"] == v["record_key"])
    assert row["variant_key"] == q["notation"] and row["grch38"] == "13:5:C/T" and row["key_level"] == "coding"
    assert rel.data_as_of == "2999-01-01", "a new answer dates the release"


def test_the_variants_table_ships_with_its_residual_risk(world, tmp_path):
    st, _ = world
    rel = publish.gather(st)
    written = publish.write(rel, tmp_path / "s")
    assert tmp_path / "s" / "data" / "variants.csv" in written
    for r in jsonl.read(tmp_path / "s" / "data" / "variants.jsonl"):
        schemas.validate(tmp_path / "s" / "data" / "variants.jsonl", r)
    readme = (tmp_path / "s" / "data" / "README.txt").read_text()
    pkg = json.loads((tmp_path / "s" / "data" / "datapackage.json").read_text())
    res = next(r for r in pkg["resources"] if r["name"] == "variants")
    for text in (readme, res["description"], (tmp_path / "s" / "data.html").read_text()):
        assert "overlap earlier case reports invisibly" in text


def test_every_column_on_the_page_carries_its_published_description(world, tmp_path):
    st, _ = world
    publish.write(publish.gather(st), tmp_path / "s")
    html = (tmp_path / "s" / "data.html").read_text()
    payload = json.loads(re.search(r'id="data-json">(.*?)</script>', html, re.DOTALL).group(1))
    for name, model in (("variants", schemas.VariantRow), ("evidence", schemas.EvidenceRow),
                        ("literature", schemas.LiteratureRow)):
        assert payload["columns"][name] == {f: i.description for f, i in schemas.flat_fields(model).items()}
    assert "renal_hanac" in payload["glossary"]["phenotype_systems"]
    assert 'id="va-complete"' in html and 'id="ev-complete"' in html, "both tables filter by completeness"
    assert {e["completeness"] for e in payload["evidence"]} == {"complete", "partial"}
    home = (tmp_path / "s" / "index.html").read_text()
    home_payload = json.loads(re.search(r'id="data-json">(.*?)</script>', home, re.DOTALL).group(1))
    assert set(home_payload["proteins"]) == {"COL4A1", "COL4A2"}, "the protein map draws both genes"
    assert "evidence" not in home_payload, "the About page carries only what the map needs"
    assert set(payload["statuses"]) >= {r["status"] for r in payload["literature"]}
    assert 'href="https://github.com/jcrussell/col4a1a2-watcher"' in html


def test_the_downloads_page_explains_every_file_and_column(world, tmp_path):
    st, _ = world
    rel = publish.gather(st)
    written = publish.write(rel, tmp_path / "s")
    page = (tmp_path / "s" / "downloads.html").read_text()
    assert tmp_path / "s" / "downloads.html" in written
    assert "Machine-extracted" in page and "not clinical advice" in page and "does not cover the quotes" in page
    for model in (schemas.VariantRow, schemas.EvidenceRow, schemas.LiteratureRow):
        for name in schemas.flat_fields(model):
            assert f"<td>{name}</td>" in page, name
    # Every local link points at a file the release contains.
    for href in re.findall(r'href="(data/[^"#]+)"', page):
        assert (tmp_path / "s" / href).exists(), href
    assert "<script src" not in page and "<link" not in page
    assert 'aria-current="page">Downloads' in page
    assert 'href="downloads.html"' in (tmp_path / "s" / "index.html").read_text()


def test_the_release_carries_the_package_version_from_git(world, tmp_path):
    from col4a1a2 import __version__

    st, _ = world
    publish.write(publish.gather(st), tmp_path / "s")
    pkg = json.loads((tmp_path / "s" / "data" / "datapackage.json").read_text())
    assert pkg["version"] == __version__ and pkg["data_as_of"]
    readme = (tmp_path / "s" / "data" / "README.txt").read_text()
    assert f"version {__version__}, data as of {pkg['data_as_of']}" in readme
    assert f"Version {__version__}, data as of" in (tmp_path / "s" / "index.html").read_text()


def test_abstract_only_comes_from_the_fetched_text_not_the_model(world):
    """The ledger records what fetch assembled; the model has claimed abstract-only for full texts."""
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    rows = {r["pmid"]: r for r in jsonl.read(st.extractions)}
    led.record(identity="1", stage="fetched", text_sha256=rows["1"]["text_sha256"], abstract_only=True)
    led.record(identity="2", stage="fetched", text_sha256="an earlier text", abstract_only=True)
    by = {e["pmid"]: e["abstract_only"] for e in publish.gather(st, include_all=True).evidence}
    assert by == {"1": True, "2": None}, "only the text that was extracted counts"


def test_a_title_with_nothing_under_it_never_publishes(world):
    """Its quotes ground against the title, which proves nothing; the newest fetched event decides."""
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    sha = next(r["text_sha256"] for r in jsonl.read(st.extractions) if r["pmid"] == "1")
    before = {e["record_key"] for e in publish.gather(st).evidence if e["pmid"] == "1"}
    assert before, "the fixture publishes something from paper 1"
    led.record(identity="1", stage="fetched", text_sha256=sha, abstract_only=True, has_abstract=False)
    assert not [e for e in publish.gather(st).evidence if e["pmid"] == "1"]
    flagged = [e for e in publish.gather(st, include_all=True).evidence if e["pmid"] == "1"]
    assert flagged and all("title_only" in e["review_flags"] for e in flagged)
    led.record(identity="1", stage="fetched", text_sha256=sha, abstract_only=True, has_abstract=True)
    assert {e["record_key"] for e in publish.gather(st).evidence if e["pmid"] == "1"} == before


def test_status_agrees_with_the_release_and_counts_what_holds_records_back(world):
    from col4a1a2 import status

    st, _keys = world
    ts = status.tables(st)
    genes = {r[0]: r for r in ts["genes"][1]}
    assert genes["all"][2:4] == [5, sum(e["completeness"] == "complete" for e in publish.gather(st).evidence)]
    held = {r[0]: r[1:] for r in ts["held back"][1]}
    assert held["not reviewed"] == [2, 2], "one never reviewed, one whose verdict disagrees with its own lists"
    assert held["disputed"] == [1, 1] and "unverifiable" not in held
    assert {r[0]: r[1] for r in ts["verdicts"][1]} == {
        "upheld": 1, "disputed": 1, "unverifiable": 1, "not reviewed": 2}
    text = status.render(ts)
    assert "held back" in text and "sole reason" in text
    assert "comparison rows, never counted" not in ts, "no second model, no empty table"

    jsonl.append(st.extractions, {**jsonl.read(st.extractions)[0], "requested_model": "other-model"})
    assert status.tables(st)["comparison rows, never counted"][1] == [["other-model", 1, 0]]


# ---------------------------------------------------------------- the funnel

def _stage(rel, id_):
    return next(s for s in rel.funnel["stages"] if s["id"] == id_)


def _parts(stage):
    return {p["id"]: p["n"] for p in stage["parts"]}


def _breakdown(rel, id_):
    return {p["id"]: p["n"] for p in next(b for b in rel.funnel["breakdowns"] if b["id"] == id_)["parts"]}


def test_funnel_counts_match_the_release(world):
    st, _ = world
    rel = publish.gather(st)
    assert _stage(rel, "found")["n"] == len(rel.literature) == 4
    assert [s["id"] for s in rel.funnel["stages"]] == ["found", "read", "published"]
    triage = _breakdown(rel, "triage")
    assert triage["assessed"] - triage["not_relevant"] == sum(1 for r in rel.literature if r["gate_kept"]) == 3
    assert triage["not_relevant"] == 1
    assert _stage(rel, "read")["n"] == 2 and _breakdown(rel, "extraction")["pending"] == 1
    assert _stage(rel, "published")["n"] == len({e["pmid"] for e in rel.evidence}) == 1
    assert _stage(rel, "published")["what"] == ("Papers with at least one record that survived review: 2 records "
                                                "in all, 1 of them partial.")
    assert "reported a carrier (5 records)" in _stage(rel, "published")["notes"][0]
    assert f"grouped into {len(rel.variants)} distinct variant" in _stage(rel, "published")["notes"][1]
    assert {s["base"] for s in rel.funnel["stages"]} == {4}, "one base for papers"
    for s in rel.funnel["stages"]:
        if s["parts"]:
            assert sum(p["n"] for p in s["parts"]) == s["n"], f"{s['id']}: parts partition the stage"
    held = {h["reason"]: (h["records"], h["sole"]) for h in rel.funnel["held_back"]}
    assert held == {"disputed": (1, 1), "not reviewed": (2, 2)}, \
        "a partial record is released, so nothing holds it back"
    assert publish.gather(st, include_all=True).funnel["held_back"] == rel.funnel["held_back"], \
        "what holds records back does not depend on what the release shows"


def test_the_extracted_branch_is_not_nested_in_kept(world):
    """A paper read under an earlier rule, which today's rule drops, is extracted but not kept."""
    st, _ = world
    row = make_extraction_row("5", variants=[make_variant(variant_as_written="c.5G>A")])
    jsonl.append(st.extractions, row)
    led = Ledger(st.curated_dir / "ledger.jsonl")
    led.record_candidate(pmid="5", doi=None, title="Paper 5", journal="J", first_pub_date="2026-05-01",
                         is_open_access=True, has_pmcid=True, found_by={"europepmc"})
    led.record_triage("5", {"keep": False, "llm_keep": False, "llm_reason": "r",
                            "pubtator_gene_linked_variant": False})
    led.record(identity="5", stage="extracted", text_sha256=row["text_sha256"],
               prompt_version=row["prompt_version"], requested_model=row["requested_model"], attempts=0)
    rel = publish.gather(st)
    assert _stage(rel, "read")["n"] == 3, "read can exceed what today's rule keeps"
    assert _breakdown(rel, "extraction") == {"kept": 2, "earlier_rule": 1, "pending": 1, "wedged": 0}
    assert ("2 of those have been read and 1 is waiting; another 1 was read because an earlier version of triage "
            "kept it.") in _stage(rel, "read")["notes"][0]
    assert {y["id"]: y["extracted"] for y in rel.funnel["yield_by_branch"]} == {"model": 2, "earlier_rule": 1}
    assert rel.funnel["yield_pending"] == 1
    assert [e["identity"] for e in rel.funnel["examples"] if e["branch"] == "earlier_rule"] == ["5"]


def test_wedged_counts_only_papers_never_extracted(world):
    """A paper that failed three times and was later extracted is not set aside."""
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    for r in jsonl.read(st.extractions):
        led.record(identity=r["pmid"], stage="extracted", text_sha256=r["text_sha256"],
                   prompt_version=r["prompt_version"], requested_model=r["requested_model"], attempts=3)
    assert _breakdown(publish.gather(st), "extraction")["wedged"] == 0
    led.record(identity="3", stage="fetched", text_sha256="0" * 64, last_error="ValueError", attempts=3)
    assert _breakdown(publish.gather(st), "extraction")["wedged"] == 1


def test_a_keep_with_no_model_verdict_is_the_keyword_rule(world):
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    led.record_candidate(pmid="6", doi=None, title="Paper 6", journal="J", first_pub_date="2026-05-01",
                         is_open_access=True, has_pmcid=True, found_by={"europepmc"})
    led.record_triage("6", {"keep": True, "llm_keep": None, "llm_reason": None,
                            "pubtator_gene_linked_variant": False})
    rel = publish.gather(st)
    assert _breakdown(rel, "triage")["keyword"] == 1
    assert "kept 4: 3 on the model's judgment, 1 by the keyword rule" in _stage(rel, "read")["notes"][0]
    ex = next(e for e in rel.funnel["examples"] if e["branch"] == "keyword")
    assert ex["identity"] == "6" and ex["model_said"] is None


def test_examples_are_deterministic_and_quote_the_model_verbatim(world, tmp_path):
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    said = 'Not about carriers <script>alert("x")</script> & so on'
    for pmid, date in (("7", "2026-09-01"), ("8", "2026-09-01"), ("9", "2025-01-01")):
        led.record_candidate(pmid=pmid, doi=None, title=f"Paper {pmid}", journal="J", first_pub_date=date,
                             is_open_access=True, has_pmcid=True, found_by={"pubtator"})
        led.record_triage(pmid, {"keep": False, "llm_keep": False, "llm_reason": said,
                                 "pubtator_gene_linked_variant": False})
    rel = publish.gather(st)
    drop = next(e for e in rel.funnel["examples"] if e["branch"] == "not_relevant")
    assert drop["identity"] == "7", "newest first, ties by identity"
    assert drop["model_said"] == said, "the model's words, untouched"
    assert publish.gather(st).funnel == rel.funnel


def test_the_funnel_names_every_source_and_what_was_read(world):
    st, _ = world
    rel = publish.gather(st)
    found = _stage(rel, "found")["notes"][0]
    assert all(name in found for name in ("Europe PMC", "PubTator", "ClinVar"))
    assert _breakdown(rel, "read_from") == {"full": 0, "abstract": 0, "title": 0, "unknown": 2}
    led = Ledger(st.curated_dir / "ledger.jsonl")
    for r in jsonl.read(st.extractions):
        led.record(identity=r["pmid"], stage="fetched", text_sha256=r["text_sha256"],
                   abstract_only=r["pmid"] == "2", has_abstract=True)
    assert _breakdown(publish.gather(st), "read_from") == {"full": 1, "abstract": 1, "title": 0}


def test_ungrouped_records_are_explained_by_what_they_are():
    """The reason given for records the variants table leaves out is read from the records, never assumed:
    a record VEP was never asked about is not described as one it could not place."""
    from col4a1a2.publish.variants import unkeyed_note

    def rec(t="missense_glycine", key="", flags="", hgvs=""):
        return {"variant_type": t, "variant_key": key, "protein_key": "", "normalization_flags": flags,
                "variant_hgvs_c": hgvs, "variant_hgvs_p": ""}

    assert unkeyed_note([rec(key="NM_001845.6:c.1G>A")]) == ""
    note = unkeyed_note([rec(flags="not-normalized"), rec(flags="not-normalized"), rec("deletion_cnv"),
                         rec(), rec(flags="reference-mismatch", hgvs="c.1G>A"), rec(hgvs="c.1G>A"),
                         rec(key="NM_001845.6:c.1G>A")])
    assert note.startswith("6 records cannot be grouped by variant")
    assert ("(1 copy-number change, 1 in a form normalization does not read, 1 that Ensembl VEP "
            "rejected, 1 that Ensembl VEP could not place, 2 not yet normalized)") in note
    assert unkeyed_note([rec("deletion_cnv")]).endswith("(1 copy-number change); it is in the evidence table only.")


def test_every_grouped_evidence_row_joins_to_its_variant_as_downloads_says(world, tmp_path):
    """Downloads tells readers to join on variant_id; the built files must agree."""
    st, _ = world
    for every in (False, True):
        rel = publish.gather(st, include_all=every)
        ids = {v["variant_id"] for v in rel.variants}
        assert {e["variant_id"] for e in rel.evidence} - {""} == ids


def test_literature_not_relevant_differs_from_triage_by_the_papers_an_earlier_rule_kept(world):
    st, _ = world
    rel = publish.gather(st)
    lit = sum(1 for r in rel.literature if r["status"] == "not_relevant")
    assert lit + _breakdown(rel, "extraction")["earlier_rule"] == _breakdown(rel, "triage")["not_relevant"]


def test_held_back_reasons_are_named_and_explained_for_a_reader():
    from col4a1a2.publish.funnel import VERDICT_LABELS
    from col4a1a2.publish.pipeline import HELD_BACK, REASON_LABELS

    assert set(VERDICT_LABELS) - {"upheld"} <= set(HELD_BACK), "every verdict that holds a record back is explained"
    assert set(HELD_BACK) <= set(REASON_LABELS)


def test_title_only_papers_are_those_never_fetched_with_more(world):
    """A paper fetched once as a title and again with its full text did not lack an abstract."""
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    for pmid, sha in (("3", "3" * 64), ("4", "4" * 64), ("1", "a" * 64)):
        led.record(identity=pmid, stage="fetched", text_sha256=sha, abstract_only=True, has_abstract=False)
    led.record(identity="1", stage="fetched", text_sha256="b" * 64, abstract_only=False, has_abstract=True)
    notes = next(b for b in publish.gather(st).funnel["breakdowns"] if b["id"] == "triage")["notes"]
    assert "2 papers had a title and no abstract: 1 kept and 1 judged not relevant." in notes


def test_about_counts_the_papers_its_variants_come_from_and_what_waits(world):
    st, _ = world
    rel = publish.gather(st)
    papers = len({p for v in rel.variants for p in v["pmids"]})
    waiting = sum(1 for r in rel.literature if r["status"] in ("kept_not_read", "kept_pending"))
    assert waiting == 1
    others = len({e["pmid"] for e in rel.evidence}) - papers
    assert others == 1, "the fixture's published record has no variant key"
    assert publish.summary(rel) == (f"{len(rel.variants)} distinct variants from {papers} papers, out of "
                                    f"{len(rel.literature)} papers considered. 1 more paper has only records that "
                                    "cannot be grouped by variant. 1 more judged relevant is waiting to be read.")


def test_downloads_under_all_does_not_say_title_only_papers_release_nothing(world, tmp_path):
    st, _ = world
    out = tmp_path / "site"
    publish.write(publish.gather(st, include_all=True), out)
    assert "releases nothing" not in (out / "downloads.html").read_text(encoding="utf-8")


def test_the_published_step_counts_published_records_even_under_all(world):
    """Under --all the tables hold every record, but "In the dataset" still means the released ones."""
    st, _ = world
    rel, every = publish.gather(st), publish.gather(st, include_all=True)
    assert len(every.evidence) > len(rel.evidence) and every.unkeyed() > rel.unkeyed()
    assert _stage(every, "published")["notes"][1] == _stage(rel, "published")["notes"][1]
    assert rel.unkeyed_note() in _stage(every, "published")["notes"][1]


def test_about_sends_readers_to_the_pipeline_not_the_developer_docs(world, tmp_path):
    st, _ = world
    out = tmp_path / "site"
    publish.write(publish.gather(st), out)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert 'href="pipeline.html"' in page and "docs/methods.md" not in page


def test_funnel_json_validates_and_carries_the_notice(world, tmp_path):
    st, _ = world
    rel = publish.gather(st)
    written = publish.write(rel, tmp_path / "s")
    path = tmp_path / "s" / "data" / "funnel.json"
    assert path in written
    doc = json.loads(path.read_text())
    schemas.validate(path, doc)
    assert doc == rel.funnel and "Machine-extracted" in doc["notice"] and "not clinical advice" in doc["notice"]
    pkg = json.loads((tmp_path / "s" / "data" / "datapackage.json").read_text())
    assert pkg["profile"] == "data-package"
    assert all(r.get("profile") == "tabular-data-resource" for r in pkg["resources"] if r["format"] == "csv")
    assert all("profile" not in r for r in pkg["resources"] if r["format"] == "json")
    res = next(r for r in pkg["resources"] if r["name"] == "funnel")
    assert res["path"] == "funnel.json" and "not clinical advice" in res["description"]
    assert any("ClinVar" in s["title"] for s in pkg["sources"])
    assert "funnel.json" in (tmp_path / "s" / "data" / "README.txt").read_text()


def test_the_pipeline_page_carries_no_model_words_or_titles(world, tmp_path):
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    said = 'Not about carriers <script>alert("x")</script> & so on'
    led.record_candidate(pmid="7", doi=None, title="A <b>bold</b> title", journal="J", first_pub_date="2026-09-01",
                         is_open_access=True, has_pmcid=True, found_by={"pubtator"})
    led.record_triage("7", {"keep": False, "llm_keep": False, "llm_reason": said,
                            "pubtator_gene_linked_variant": False})
    publish.write(publish.gather(st), tmp_path / "s")
    html = (tmp_path / "s" / "pipeline.html").read_text()
    assert "<script>alert" not in html and "A <b>bold" not in html
    assert "Not about carriers" not in html and "bold</b> title" not in html, \
        "examples live in funnel.json; the page prints counts only"
    assert 'aria-current="page">Pipeline' in html and 'href="pipeline.html"' in (tmp_path / "s" / "index.html").read_text()
    for stage in ("found", "read", "published"):
        assert f'id="stage-{stage}"' in html
    assert 'id="stage-variants"' not in html, "variants are a note on Published, not a step"
    assert '<details class="details" id="details"><summary>The details</summary>' in html
    terms = re.findall(r"<dt>(\w+)</dt>", html)
    assert terms == ["Paper", "Carrier", "Proband", "Record", "Variant"], "the terms are a table, as on Downloads"
    assert html.count('class="stack funnel-stack"') == 1 and html.count('class="stack') == 1, \
        "the funnel is one stacked bar, drawn once"
    segs = re.findall(r'data-step="(\w+)" data-rank="(\d)" style="width:', html)
    assert segs == [("published", "2"), ("read", "1"), ("found", "0")], "segments run innermost first"
    buttons = re.findall(r'data-set="(\w+)" aria-pressed="(\w+)"', html)
    assert buttons == [("published", "true"), ("extracted", "false"), ("candidates", "false")], \
        "the map's buttons run little to big, as the bar does, opening on Published"
    assert "<table class=\"stacked\"" not in html, "no per-country table"


def test_a_country_label_carries_its_whole_funnel():
    from col4a1a2.publish.pipeline import country_line
    assert country_line("China", 800, 84, 24) == "China: 800 found, 84 read by the model, 24 in the dataset"
    assert country_line("Fiji", 0, 0, 0) == "Fiji: no papers placed here"


def test_geography_counts_first_author_countries_and_what_was_not_placed(world, tmp_path):
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    led.record_candidate(pmid="6", doi=None, title="Paper 6", journal="J", first_pub_date="2026-06-01",
                         is_open_access=True, has_pmcid=True, found_by={"europepmc"})
    for pmid, country, status in (("1", "SG", "resolved"), ("2", "DE", "resolved"), ("3", None, "unresolved"),
                                  ("4", None, "no_affiliation")):
        jsonl.append(st.affiliations, {"pmid": pmid, "written_at": "2999-01-01T00:00:00+00:00", "geo_version": geo.GEO_RESOLVER_VERSION,
                                       "country": country, "matched": "x" if country else "",
                                       "method": "alias" if country else "none", "status": status})
    rel = publish.gather(st)
    sets = {s["set"]: s for s in rel.geography["sets"]}
    assert sets["published"]["counts"] == {"SG": 1} and sets["published"]["n_papers"] == 1
    assert sets["extracted"]["counts"] == {"DE": 1, "SG": 1}
    assert list(sets) == ["candidates", "extracted", "published"], "the funnel's paper steps in its order"
    assert sets["extracted"]["label"] == "Read by the model"
    c = sets["candidates"]
    assert f"(5 of the {len(rel.literature)} found; only these can have an affiliation)" in c["what"]
    assert (c["n_papers"], c["n_resolved"], c["n_unresolved"], c["n_no_affiliation"], c["n_not_looked_up"]) == \
        (5, 2, 1, 1, 1), "a paper with no row was not looked up, never 'no affiliation'"
    assert rel.data_as_of == "2999-01-01", "the derived log dates the release"
    written = publish.write(rel, tmp_path / "s")
    path = tmp_path / "s" / "data" / "geography.json"
    assert path in written
    doc = json.loads(path.read_text())
    schemas.validate(path, doc)
    assert "not been checked by a person" in doc["accuracy"] and "not clinical advice" in doc["notice"]
    html = (tmp_path / "s" / "pipeline.html").read_text()
    assert "Where the papers come from" in html and "imply no position" in html
    assert "Too small to draw at this scale, papers found: Singapore" in html, "Singapore has no shape at 110m and is listed, not lost"
    assert 'data-iso="DE" data-name="Germany" class="b0"' in html and 'data-iso="SG"' not in html, "published draws SG's count only"
    pkg = json.loads((tmp_path / "s" / "data" / "datapackage.json").read_text())
    assert {"funnel", "geography"} <= {r["name"] for r in pkg["resources"]}


def test_map_bins_are_round_and_increasing():
    from col4a1a2.publish.geography import bins

    assert bins(1) == [1]
    assert bins(30) == [1, 2, 5, 10, 20]
    assert bins(800) == [1, 5, 20, 50, 200]


def test_phenotype_systems_publish_in_one_written_form(tmp_path):
    """The model writes the list as "a,b" and as "a, b", in either order; the tables carry one form."""
    st = make_settings(tmp_path)
    variants = [make_variant(variant_as_written="c.1G>A", phenotype_systems="ocular,cerebrovascular"),
                make_variant(variant_as_written="c.2G>A", phenotype_systems="cerebrovascular, ocular"),
                make_variant(variant_as_written="c.3G>A", phenotype_systems="")]
    jsonl.write(st.extractions, [make_extraction_row("1", variants=variants)])
    rel = publish.gather(st, include_all=True)
    by = {e["variant_as_written"]: e["phenotype_systems"] for e in rel.evidence}
    assert by == {"c.1G>A": "cerebrovascular, ocular", "c.2G>A": "cerebrovascular, ocular", "c.3G>A": ""}


def test_coverage_by_year_sums_to_the_funnel_and_keeps_undated_papers(world, tmp_path):
    st, _ = world
    led = Ledger(st.curated_dir / "ledger.jsonl")
    for pmid, date in (("8", "2023-05-01"), ("9", "")):
        led.record_candidate(pmid=pmid, doi=None, title=f"Paper {pmid}", journal="J", first_pub_date=date,
                             is_open_access=True, has_pmcid=True, found_by={"europepmc"}, dropped_at="")
    rel = publish.gather(st)
    rows = rel.funnel["coverage_by_year"]
    assert [r["year"] for r in rows] == ["2023", "2024", "2025", "2026", ""], \
        "every year in the span, empty ones too, and the undated papers last"
    by = {r["year"]: r for r in rows}
    assert by["2024"]["found"] == 0 and by[""]["found"] == 1 and by["2026"]["found"] == 4
    for step, field in (("found", "found"), ("read", "read"), ("published", "papers_published")):
        assert sum(r[field] for r in rows) == _stage(rel, step)["n"], step
    assert all(r["read"] >= r["read_full"] + r["read_abstract"] + r["read_title"] for r in rows)
    assert sum(r["records"] for r in rows) == rel.n_extracted
    assert sum(r["records_published"] for r in rows) == len(rel.evidence) == 2
    publish.write(rel, tmp_path / "s")
    html = (tmp_path / "s" / "pipeline.html").read_text()
    assert '<th scope="row">Not dated</th>' in html
    years, rule, geo = (html.index(x) for x in ('<section id="years"><h2>Coverage by year</h2>', "<hr>", '<section id="geo">'))
    details = html.index('<details class="details"')
    assert details < years < rule < geo and html.count("</details>", details, years) == html.count("<details", details, years), \
        "above the map with a rule between them, and outside the details"
    assert '<th scope="row">2023–2025</th>' in html, "the years before the first record are one row of the table"
    assert "Not drawn: 0 papers read from 2023–2025" in html, "and no column, since several years are not one"
    assert html.count('<div class="yc"') == 2, "one column for 2026 and one for the undated papers"
    assert '<details class="year-numbers">' in html


def test_a_model_id_is_named_as_a_reader_would_name_it():
    from col4a1a2.publish import model_name

    assert model_name("claude-opus-5-5") == "Opus 5.5"
    assert model_name("claude-haiku-4-5-20251001") == "Haiku 4.5"
    assert model_name("claude-opus-4-20250514") == "Opus 4"
    assert model_name("something-else") == "something-else"


def test_a_record_carries_its_article_s_license(world):
    from types import SimpleNamespace

    from col4a1a2 import licenses

    st, _ = world
    assert {e["article_license"] for e in publish.gather(st).evidence} == {""}, "never asked is empty, not a guess"
    found = {"1": SimpleNamespace(extra={"license": "cc by-nc"})}
    rows = licenses.changes([], ["1", "2"], found, now="2999-03-01T00:00:00+00:00")
    assert [(r["pmid"], r["resolved"], r["license"]) for r in rows] == [("1", True, "cc by-nc"), ("2", False, "")]
    for r in rows:
        jsonl.append(st.curated_dir / "licenses.jsonl", r)
    rel = publish.gather(st)
    assert {e["article_license"] for e in rel.evidence if e["pmid"] == "1"} == {"cc by-nc"}
    assert rel.data_as_of == "2999-03-01"
    # Asked again: nothing new to say, and a miss never overwrites an answer.
    assert licenses.changes(rows, ["1", "2"], found) == [] == licenses.changes(rows, ["1"], {})
    assert [r["license"] for r in licenses.changes(rows, ["1", "2"], {**found, "2": SimpleNamespace(extra={})})] == [""]


def test_published_papers_with_no_variant_row_are_counted_by_why(world):
    """Every one is counted once, so the parts sum to the papers the About page says cannot be grouped."""
    from col4a1a2.publish import funnel

    st, _ = world
    rel = publish.gather(st)
    for e in rel.evidence:
        e["unsettled"], e["variant_id"] = "variant_as_written", ""
    ledger = jsonl.read(st.curated_dir / "ledger.jsonl")
    from col4a1a2.ledger import fetched_texts, fold_rows

    fold = fold_rows(ledger)
    doc = funnel.build(fold, fetched_texts(ledger), rel, funnel.paper_sets(fold, rel))
    [b] = [b for b in doc["breakdowns"] if b["id"] == "ungrouped"]
    assert {p["id"]: p["n"] for p in b["parts"]} == {"unnamed": len({e["pmid"] for e in rel.evidence})}
