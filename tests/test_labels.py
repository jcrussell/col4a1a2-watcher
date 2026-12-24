"""A person's labels: sample once, export the page's data, import what the page saves, score it.

The review page is never run here. Its labels file is built the way the
page's contract says it saves one.
"""

import json

import pytest
from conftest import make_challenge_row, make_extraction_row, make_settings, make_snapshot, make_variant

from col4a1a2 import jsonl, labels, publish, schemas
from col4a1a2.check import Checker
from col4a1a2.dev import main
from col4a1a2.digest import sha256_text
from col4a1a2.extract.challenge import record_key
from col4a1a2.extract.rows import records_digest_for
from col4a1a2.ledger import Ledger
from col4a1a2.publish import funnel

TEXT_1 = ("TITLE: A family with \U0001d441 = 2 carriers\n\nBODY:\nWe found two unrelated probands carrying "
          "COL4A1 c.1537G>A (p.Gly513Ser). Both variants arose de novo, with both parents tested negative. "
          "A third patient carried c.2000C>T in COL4A2.")
TEXT_2 = "TITLE: A cohort\n\nBODY:\nNo pathogenic variants were found; p.Gly624Asp was seen in a control."


def _regions(text):
    body = text.index("BODY")
    return [{"kind": "title", "label": "", "start": 0, "end": body - 2},
            {"kind": "body", "label": "", "start": body, "end": len(text)}]


@pytest.fixture
def world(tmp_path):
    st = make_settings(tmp_path)
    variants = [make_variant(variant_as_written="c.1537G>A", variant_hgvs_c="c.1537G>A", variant_hgvs_p="p.Gly513Ser",
                             n_probands=2, n_families=2, n_probands_de_novo_confirmed=2,
                             n_probands_de_novo_assumed=0, n_probands_inherited=0,
                             phenotype_systems="cerebrovascular",
                             evidence_quotes=["We found two unrelated probands carrying COL4A1 c.1537G>A",
                                              "Both variants arose de novo"]),
                make_variant(variant_as_written="c.2000C>T", gene="COL4A2", variant_hgvs_c="c.2000C>T", variant_hgvs_p="",
                             n_probands_de_novo_confirmed=0, n_probands_de_novo_assumed=0, n_probands_inherited=0,
                             evidence_quotes=["A third patient carried c.2000C>T in COL4A2.", "not in the text"])]
    rows = [make_extraction_row("1", variants=variants, text_sha256=sha256_text(TEXT_1)),
            make_extraction_row("2", variants=[], text_sha256=sha256_text(TEXT_2))]
    make_snapshot(st, papers=[{"pmid": p, "text": t, "text_sha256": sha256_text(t), "regions": _regions(t)}
                              for p, t in (("1", TEXT_1), ("2", TEXT_2))], extractions=rows)
    keys = [record_key("1", i, v) for i, v in enumerate(variants)]
    jsonl.write(st.curated_dir / "challenges.jsonl", [make_challenge_row(
        "1", text_sha256=rows[0]["text_sha256"], records_digest=records_digest_for(rows[0]),
        challenge={"pmid": "1", "duplicate_record_keys": [], "missed_variants": [], "notes": "",
                   "verdicts": [{"record_key": k, "verdict": "upheld"} for k in keys]},
        report={"pmid": "1", "disputed": [], "fabricated": [], "duplicates": [], "missed_grounded": []})])
    led = Ledger(st.curated_dir / "ledger.jsonl")
    for r in rows:
        led.record_candidate(pmid=r["pmid"], doi=None, title="T", journal="J", first_pub_date="2026-01-01",
                             is_open_access=True, has_pmcid=True, found_by={"europepmc"}, dropped_at="")
    return st, keys


def _both_papers_in_recall(st):
    """Paper 1 is the largest, so the draw leaves it out of recall; put it in by hand."""
    s = labels.load_sample(st)
    s["recall_pmids"] = ["1", "2"]
    schemas.write_document(st.labels_dir / labels.SAMPLE, s)


def _ready(world, *, both=False):
    st, keys = world
    labels.sample(st, seed=1)
    if both:
        _both_papers_in_recall(st)
    return st, keys


def _record(key, **over):
    r = {"record_key": key, "judgment": "ok", "variant_ok": True, "hgvs_fix": "", "n_probands": 2,
         "n_families": 2, "inh_de_novo_confirmed": 2, "inh_inherited": 0, "phenotype_systems": ["cerebrovascular"],
         "same_family_as_prior_report": False, "note": "", "annotated_at": "2026-12-01T10:00:00Z"}
    r.update(over)
    return r


def _paper(pmid, found=(), **over):
    p = {"pmid": pmid, "complete": True, "note": "", "found": list(found), "annotated_at": "2026-12-01T11:00:00Z"}
    p.update(over)
    return p


def _file(tmp_path, records=(), papers=(), name="labels.json"):
    path = tmp_path / name
    path.write_text(json.dumps({"records": list(records), "papers": list(papers)}), encoding="utf-8")
    return path


# ------------------------------------------------------------------ sample


def test_the_sample_is_drawn_once_and_reproducibly(world):
    st, keys = world
    s = labels.sample(st, seed=7)
    assert sorted(s["published"]) == sorted(keys)
    assert s["unpublished"] == []
    assert s["eligible"] == {"1": sha256_text(TEXT_1), "2": sha256_text(TEXT_2)}
    with pytest.raises(labels.LabelsError, match="drawn once"):
        labels.sample(st, seed=7)
    (st.labels_dir / labels.SAMPLE).unlink()
    assert labels.sample(st, seed=7)["published"] == s["published"]


def test_the_paper_with_most_records_is_kept_out_of_recall(world):
    st, _ = world
    s = labels.sample(st, seed=1)
    assert s["recall_strata"] == {"with_records": [], "without_records": ["2"]}


# ------------------------------------------------------------------ export


def test_the_page_data_follows_the_contract(world, tmp_path):
    st, keys = _ready(world)
    c = labels.export(st, tmp_path / "page.json")
    doc = json.loads((tmp_path / "page.json").read_text())
    schemas.LabelsPage.model_validate(doc)
    assert set(doc) == {"_about", "generated_from", "judgments", "records", "papers"}
    assert "Machine-extracted" in doc["_about"] and "not clinical advice" in doc["_about"]
    assert doc["generated_from"] == labels.load_sample(st)["written_at"]
    assert doc["judgments"] == ["ok", "not_a_carrier_record", "duplicate", "unresolvable"]
    assert [r["record_key"] for r in doc["records"]] == labels.load_sample(st)["published"]
    assert [r["position"] for r in doc["records"]] == [0, 1]
    r = next(r for r in doc["records"] if r["record_key"] == keys[0])
    assert r["queue"] == "published" and r["pmid"] == "1" and r["gene"] == "COL4A1"
    assert r["pmc_url"] == "https://pmc.ncbi.nlm.nih.gov/articles/PMC1/"
    assert r["pubmed_url"] == "https://pubmed.ncbi.nlm.nih.gov/1/"
    assert (r["as_written"], r["hgvs_c"], r["hgvs_p"]) == ("c.1537G>A", "c.1537G>A", "p.Gly513Ser")
    assert r["figure_sourced"] is False and r["abstract_only"] is False
    # The context is the paragraph around the quote, from the paper's own text.
    q = r["quotes"][0]
    assert q["quote"] in q["context"] and q["context"] in TEXT_1 and not q["context"].startswith("TITLE")
    ungrounded = next(r for r in doc["records"] if r["record_key"] == keys[1])["quotes"][1]
    assert ungrounded == {"quote": "not in the text", "context": "", "table_caption": "", "table_header": "", "table_row": ""}
    assert c.records == 2 and c.quotes == 4 and c.ungrounded == 1 and c.papers == 1 and c.hidden == 0
    assert doc["papers"] == [{"pmid": "2", "citation": "", "pmc_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC2/",
                              "pubmed_url": "https://pubmed.ncbi.nlm.nih.gov/2/", "scope": "full_text"}]


def test_a_recall_paper_s_records_stay_off_the_page(world, tmp_path):
    """Reading a recall paper blind means not having seen Claude's records for it."""
    st, _ = _ready(world, both=True)
    c = labels.export(st, tmp_path / "page.json")
    doc = json.loads((tmp_path / "page.json").read_text())
    assert doc["records"] == [] and c.hidden == 2
    assert "c.1537G>A" not in json.dumps(doc["papers"])


def test_the_page_never_shows_claude_s_counts(world, tmp_path):
    st, _ = _ready(world, both=True)
    labels.export(st, tmp_path / "page.json")
    doc = json.loads((tmp_path / "page.json").read_text())
    for r in doc["records"]:
        assert not set(r) & {*labels.COUNTS, "inh_unknown", "inh_de_novo_assumed", "phenotype_systems",
                             "same_family_as_prior_report", "confidence", "n_tested"}
    shown = json.dumps(doc["records"])
    assert "cerebrovascular" not in shown


def test_the_default_export_goes_to_the_untracked_review_directory(world):
    st, _ = _ready(world)
    assert labels.export(st).path == st.review_dir / labels.PAGE
    assert (st.review_dir / labels.PAGE).exists()


def test_context_is_cut_around_a_long_paragraph():
    text = "x" * 3000 + " the quote " + "y" * 3000
    a = text.index("the quote")
    got = labels.context(text, a, a + 9, None)
    assert "the quote" in got and len(got) <= labels.CONTEXT_MAX


def test_a_table_row_comes_with_its_caption_header_and_whole_row():
    rows = "\n".join(f"F{i} | GENE{i} | c.{i}A>G | Maternal" for i in range(200))
    text = "Intro.\n\nBODY:\n[TABLE] Table 3 Variants per family\nFamily | Gene | Mutation | Inheritance\n" + rows + "\n\nEnd."
    q = "GENE150 | c.150A>G"  # part of a row
    a = text.index(q)
    assert labels.table_head(text, a, a + len(q), None) == (
        "Table 3 Variants per family", "Family | Gene | Mutation | Inheritance", "F150 | GENE150 | c.150A>G | Maternal")
    two = "F150 | GENE150 | c.150A>G | Maternal\nF151"
    b = text.index(two)
    assert labels.table_head(text, b, b + len(two), None)[2].endswith("F151 | GENE151 | c.151A>G | Maternal")
    h = text.index("Family | Gene")
    assert labels.table_head(text, h, h + 13, None) == ("", "", ""), "a quote of the header carries its own"
    p = text.index("Intro")
    assert labels.table_head(text, p, p + 5, None) == ("", "", "")


def test_a_spreadsheet_title_row_is_not_taken_for_the_header():
    text = "[TABLE] Sheet1\neTable 2. Variants |  | \nCode | Gene | Change\nP1 | COL4A1 | c.1A>G"
    a = text.index("P1")
    assert labels.table_head(text, a, len(text), None)[1] == "Code | Gene | Change"


def test_a_caption_over_two_lines_and_a_section_line_still_find_the_header():
    text = ("[TABLE] Table 1. Mutations identified\nin twelve families.\nFamily | Change | Phenotype\n"
            "Pathogenic variants\nA1 | c.1A>G | VUR\nB2 | c.2C>T | MCDK")
    b = text.index("B2")
    assert labels.table_head(text, b, len(text), None) == (
        "Table 1. Mutations identified in twelve families.", "Family | Change | Phenotype", "B2 | c.2C>T | MCDK")


def test_a_wrapped_pdf_table_gets_its_header_but_no_alignment():
    # The page transposes only when cells match one to one; a wrapped row does not.
    text = "[TABLE] page 5\nlab | sex\n14 | male | <1 | cataract;\ninfarction\n16 | male | <1 | stroke"
    a = text.index("16 |")
    _, header, row = labels.table_head(text, a, len(text), None)
    assert header == "lab | sex" and len(row.split(" | ")) != len(header.split(" | "))


def test_no_mark_or_a_blank_line_means_no_header():
    fig = "A | exon 3 | c.164G>A\nA | exon 4 | c.300G>A"  # a figure transcript's labels
    assert labels.table_head(fig, fig.index("A | exon 4"), len(fig), None) == ("", "", "")
    gap = "[TABLE] T\nA | B\nx | y\n\nlater | row"
    assert labels.table_head(gap, gap.index("later"), len(gap), None) == ("", "", "")


def test_export_refuses_text_that_no_longer_matches(world):
    st, _ = _ready(world)
    snap = st.snapshot_root / "s1" / "papers.jsonl"
    rows = jsonl.read(snap)
    rows[0]["text"] += " edited"
    jsonl.write(snap, rows)
    with pytest.raises(labels.LabelsError, match="no longer matches"):
        labels.export(st)


# ------------------------------------------------------------------ import


def test_labels_round_trip_and_reimport_is_a_no_op(world, tmp_path):
    st, keys = _ready(world)
    path = _file(tmp_path, [_record(k) for k in keys], [_paper("2", ["p.Gly624Asp"])])
    got = labels.import_labels(st, path)
    assert len(got.records) == 2 and len(got.missed) == 1 and len(got.papers) == 1
    rows = jsonl.read(st.labels_dir / labels.RECORDS)
    assert {r["record_key"] for r in rows} == set(keys)
    x = next(r for r in jsonl.read(st.extractions) if r["pmid"] == "1")
    assert rows[0]["text_sha256"] == x["text_sha256"] and rows[0]["prompt_version"] == x["prompt_version"]
    assert labels.checked_keys(st) == set(keys)
    [miss] = jsonl.read(st.labels_dir / labels.MISSED)[0]["misses"]
    i = TEXT_2.index("p.Gly624Asp")
    assert miss == {"as_written": "p.Gly624Asp", "start": i, "end": i + 11, "region": "body",
                    "offered": True, "reported": False}
    before = {n: (st.labels_dir / n).read_bytes() for n in (labels.RECORDS, labels.MISSED, labels.PAPERS)}
    again = labels.import_labels(st, path)
    assert (again.records, again.missed, again.papers) == ([], [], []) and again.unchanged == 4
    assert before == {n: (st.labels_dir / n).read_bytes() for n in before}


def test_a_changed_label_is_appended_and_wins(world, tmp_path):
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [_record(keys[0])]))
    labels.import_labels(st, _file(tmp_path, [_record(keys[0], n_probands=1, annotated_at="2026-12-02T00:00:00Z")]))
    assert len(jsonl.read(st.labels_dir / labels.RECORDS)) == 2
    assert labels.current_verdicts(st)[keys[0]]["n_probands"] == 1


def test_an_older_label_is_refused(world, tmp_path):
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [_record(keys[0], annotated_at="2026-12-03T00:00:00Z")]))
    with pytest.raises(labels.LabelsError, match="older"):
        labels.import_labels(st, _file(tmp_path, [_record(keys[0], n_probands=1)]))


def test_a_stale_record_is_refused_by_name(world, tmp_path):
    st, keys = _ready(world)
    rows = jsonl.read(st.extractions)
    rows[0]["extraction"]["variants"][0]["n_probands"] = 5  # re-extracted: the record's key changes
    jsonl.write(st.extractions, rows)
    with pytest.raises(labels.LabelsError, match=f"{keys[0]} is no longer a current record"):
        labels.import_labels(st, _file(tmp_path, [_record(k) for k in keys]))
    assert not (st.labels_dir / labels.RECORDS).exists()


def test_a_record_outside_the_sample_is_refused(world, tmp_path):
    st, _ = _ready(world)
    with pytest.raises(labels.LabelsError, match="nope is not in the sample"):
        labels.import_labels(st, _file(tmp_path, [_record("nope")]))


def test_an_unlocatable_miss_is_refused(world, tmp_path):
    st, keys = _ready(world)
    path = _file(tmp_path, [_record(keys[0])], [_paper("2", ["p.Gly624Asp", "c.9999G>A"])])
    with pytest.raises(labels.LabelsError, match="'c.9999G>A' does not occur"):
        labels.import_labels(st, path)
    # One bad entry refuses the whole file.
    assert not (st.labels_dir / labels.RECORDS).exists() and not (st.labels_dir / labels.MISSED).exists()


@pytest.mark.parametrize("over,message", [
    ({"n_families": None}, "`n_families` needs a whole number"),
    ({"n_families": -1}, "greater than or equal to 0"),
    ({"variant_ok": False}, "give the right one"),
    ({"phenotype_systems": ["elbows"]}, "unknown phenotype systems"),
    ({"same_family_as_prior_report": None}, "unanswered"),
    ({"judgment": "maybe"}, "judgment"),
    ({"note": "x" * 201}, "at most 200"),
    ({"annotated_at": "2026-12-01T10:00:00"}, "time zone"),
    ({"n_proband": 1}, "Extra inputs"),
])
def test_an_incomplete_or_unknown_answer_refuses_the_whole_file(world, tmp_path, over, message):
    st, keys = _ready(world)
    with pytest.raises(labels.LabelsError, match=message):
        labels.import_labels(st, _file(tmp_path, [_record(keys[0]), _record(keys[1], **over)]))
    assert not (st.labels_dir / labels.RECORDS).exists()


def test_a_judgment_other_than_ok_needs_and_keeps_no_counts(world, tmp_path):
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [{"record_key": k, "judgment": "not_a_carrier_record",
                                                "variant_ok": True, "n_probands": 3,
                                                "annotated_at": "2026-12-01T10:00:00+00:00"} for k in keys]))
    rows = jsonl.read(st.labels_dir / labels.RECORDS)
    assert {r["judgment"] for r in rows} == {"not_a_carrier_record"} and rows[0].get("n_probands") is None
    pub = labels.score(st)["records"]["published"]
    assert pub["precision"] == 0.0 and pub["field_correct"] == {}


def test_an_abstained_answer_is_stored_and_left_out_of_the_score(world, tmp_path):
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [
        _record(keys[0]),
        _record(keys[1], variant_ok=None, n_probands=1, n_families=None, inh_de_novo_confirmed=0, inh_inherited=0,
                phenotype_systems=None,
                abstained=["phenotype_systems", "variant", "n_families"])]))
    rows = {r["record_key"]: r for r in jsonl.read(st.labels_dir / labels.RECORDS)}
    assert "abstained" not in rows[keys[0]]
    assert rows[keys[1]]["abstained"] == ["variant", "n_families"]
    assert rows[keys[1]]["variant_ok"] is None and rows[keys[1]]["phenotype_systems"] is None
    pub = labels.score(st)["records"]["published"]
    # The record with abstentions is neither all right nor all wrong: out of the rate, in the fields it answered.
    assert pub["with_abstentions"] == 1 and pub["all_fields_correct"] == 1 and pub["precision"] == 1.0
    assert pub["field_correct"]["n_probands"] == "2 of 2" and pub["field_correct"]["n_families"] == "1 of 1"
    assert pub["field_correct"]["variant"] == "1 of 1"
    assert pub["field_abstained"] == {"variant": 1, "n_families": 1}, "organ systems are no longer asked"
    assert "phenotype_systems" not in pub["field_correct"]


def test_organ_systems_are_neither_required_nor_scored(world, tmp_path):
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [_record(keys[0], phenotype_systems=None),
                                              _record(keys[1], phenotype_systems=["muscle"])]))
    rows = {r["record_key"]: r for r in jsonl.read(st.labels_dir / labels.RECORDS)}
    assert rows[keys[0]]["phenotype_systems"] is None and rows[keys[1]]["phenotype_systems"] == ["muscle"]
    assert all(f != "phenotype_systems" for _, f in labels.score(st)["disagreements"])



def test_an_old_abstention_on_organ_systems_does_not_exclude_the_record(world, tmp_path):
    st, keys = _ready(world)
    path = _file(tmp_path, [_record(keys[0])])
    labels.import_labels(st, path)
    rows = jsonl.read(st.labels_dir / labels.RECORDS)
    rows[0].update(phenotype_systems=None, abstained=["phenotype_systems"])  # as a label from before 2026-12-05
    jsonl.write(st.labels_dir / labels.RECORDS, rows)
    pub = labels.score(st)["records"]["published"]
    assert pub["with_abstentions"] == 0 and pub["all_fields_correct"] == 1 and pub["field_abstained"] == {}


@pytest.mark.parametrize("over,message", [
    ({"abstained": ["n_families"]}, "both answered and abstained"),
    ({"n_families": None}, "needs a whole number, or abstain"),
    ({"variant_ok": None}, "say whether the variant is right, or abstain"),
    ({"abstained": ["elbows"]}, "abstained"),
])
def test_an_abstention_must_replace_the_answer(world, tmp_path, over, message):
    st, keys = _ready(world)
    with pytest.raises(labels.LabelsError, match=message):
        labels.import_labels(st, _file(tmp_path, [_record(keys[0], **over)]))


def test_abstaining_on_counts_of_a_non_carrier_record_is_dropped(world, tmp_path):
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [{"record_key": keys[0], "judgment": "duplicate", "variant_ok": True,
                                                "abstained": ["n_probands"], "annotated_at": "2026-12-01T10:00:00Z"}]))
    assert "abstained" not in jsonl.read(st.labels_dir / labels.RECORDS)[0]


def test_a_record_listed_twice_is_refused(world, tmp_path):
    st, keys = _ready(world)
    with pytest.raises(labels.LabelsError, match="appears twice"):
        labels.import_labels(st, _file(tmp_path, [_record(keys[0]), _record(keys[0])]))


# ------------------------------------------------------------------ score and publish


def test_a_count_the_release_publishes_empty_is_neither_right_nor_wrong():
    shown = make_variant(n_probands=3, n_families=None, n_probands_de_novo_confirmed=0, n_probands_inherited=0)
    cmp = labels.compare(shown, _record("k", n_probands=3, n_families=1, inh_de_novo_confirmed=0, inh_inherited=0))
    assert "n_families" not in cmp and all(cmp.values()), "an empty field claims nothing"
    assert labels.withheld(shown) == ["n_families"]


def test_the_score_reads_a_record_as_the_release_publishes_it():
    v = make_variant(n_probands=3, n_families=None, n_probands_de_novo_confirmed=1, n_probands_inherited=0)
    x = make_extraction_row("7", variants=[v])
    key = record_key("7", 0, v)
    rec = labels.Record(key=key, pmid="7", raw=v, variant=v, extraction=x)
    shown = labels.published(rec, {})
    assert shown["n_families"] is None and shown["n_probands_de_novo_confirmed"] == 1
    ch = make_challenge_row("7", text_sha256=x["text_sha256"], records_digest=records_digest_for(x),
                            challenge={"pmid": "7", "duplicate_record_keys": [], "missed_variants": [], "notes": "",
                                       "verdicts": [{"record_key": key, "verdict": "unverifiable",
                                                     "fields_unsettled": ["inheritance"]}]})
    shown = labels.published(rec, {("7", x["text_sha256"], records_digest_for(x)): ch})
    assert shown["n_probands_de_novo_confirmed"] is None and shown["n_probands_inherited"] is None, "unsettled: published empty"
    assert shown["n_probands"] == 3


def test_score_derives_errors_field_by_field(world, tmp_path):
    st, keys = _ready(world)
    # The second record really has one proband and is inherited: Claude said unknown.
    records = [_record(keys[0]), _record(keys[1], n_probands=1, n_families=1, inh_de_novo_confirmed=0,
                                         inh_inherited=1, phenotype_systems=[])]
    labels.import_labels(st, _file(tmp_path, records, [_paper("2", ["p.Gly624Asp"])]))
    res = labels.score(st)
    pub = res["records"]["published"]
    assert pub["reviewed"] == 2 and pub["all_fields_correct"] == 1 and pub["precision"] == 0.5
    assert pub["field_correct"]["inh_inherited"] == "1 of 2" and pub["field_correct"]["n_probands"] == "2 of 2"
    assert (keys[1], "inh_inherited") in [tuple(d) for d in res["disagreements"]]
    rc = res["recall"]
    assert rc["papers_done"] == 1 and rc["found"] == 0 and rc["missed_in_candidates"] == 1


def test_a_found_variant_is_matched_to_its_record_in_any_spelling(world, tmp_path):
    st, keys = _ready(world, both=True)
    # Paper 1's records: c.1537G>A (p.Gly513Ser) and c.2000C>T. The person, blind to
    # them, writes the first in one-letter protein form and misses the second.
    labels.import_labels(st, _file(tmp_path, [_record(k) for k in keys], [_paper("1", ["p.G513S"]), _paper("2")]))
    row = next(r for r in jsonl.read(st.labels_dir / labels.MISSED) if r["pmid"] == "1")
    assert row["misses"] == [] and row["found_records"] == [keys[0]]
    rc = labels.score(st)["recall"]
    assert rc["reader_found_records"] == "1 of 2" and rc["misses"] == []


def test_a_verdict_follows_its_record_through_a_re_extraction(world, tmp_path):
    """A key hashes the quotes and notes, so every key changes; the verdict was on neither."""
    from conftest import make_v1_variant

    st, _ = world
    old = [make_v1_variant(as_written="c.1537G>A", hgvs_c="c.1537G>A", hgvs_p="p.Gly513Ser", n_probands=2, n_families=2,
                           inh_de_novo_confirmed=2, inh_unknown=0),
           make_v1_variant(as_written="c.2000C>T", gene="COL4A2", hgvs_c="c.2000C>T", hgvs_p="", n_families=0),
           make_v1_variant(as_written="c.3000C>T", hgvs_c="c.3000C>T", hgvs_p="", n_probands=4)]
    first = make_extraction_row("1", variants=old, text_sha256=sha256_text(TEXT_1), prompt_version="v1",
                                written_at="2026-01-01T00:00:00+00:00")
    now = [make_variant(variant_as_written="p.Gly513Ser", variant_hgvs_c="c.1537G>A", variant_hgvs_p="p.Gly513Ser", n_probands=2,
                        n_families=2, n_probands_de_novo_confirmed=2, n_probands_de_novo_assumed=0, n_probands_inherited=0),
           make_variant(variant_as_written="c.2000C>T", gene="COL4A2", variant_hgvs_c="c.2000C>T", variant_hgvs_p="", n_families=None),
           make_variant(variant_as_written="c.3000C>T", variant_hgvs_c="c.3000C>T", variant_hgvs_p="", n_probands=5)]
    second = make_extraction_row("1", variants=now, text_sha256=sha256_text(TEXT_1))
    jsonl.write(st.extractions, [first, second])
    was, new = ([record_key("1", i, v) for i, v in enumerate(vs)] for vs in (old, now))
    assert labels.successors(st) == {was[0]: new[0], was[1]: new[1]}, "a count that changed ends the third's verdict"

    given = [{**_label(k, v, first), "judgment": j} for k, v, j in
             zip(was, old, ("ok", "not_a_carrier_record", "ok"))]
    jsonl.write(st.labels_dir / labels.RECORDS, given)
    got = labels.current_verdicts(st)
    assert {k: g["judgment"] for k, g in got.items()} == {new[0]: "ok", new[1]: "not_a_carrier_record"}
    # A text that changed is another reading: nothing carries.
    jsonl.write(st.extractions, [first, {**second, "text_sha256": "other"}])
    assert labels.successors(st) == {} and labels.current_verdicts(st) == {}


def _label(key, raw, row):
    return {"pmid": row["pmid"], "record_key": key, "text_sha256": row["text_sha256"], "prompt_version": "v1",
            "fields_digest": labels.fields_digest(raw), "variant_ok": True, "judgment": "ok",
            "annotated_at": "2026-12-01T10:00:00+00:00", "written_at": "2026-12-01T10:00:00+00:00"}


def test_designation_keys_compare_spellings():
    from col4a1a2.normalize import designation_keys as k
    assert k("c.3715G>A, p.G1239R") & k("c.3715 G > A") and k("G1239R") & k("p.(Gly1239Arg)")
    assert k("c.4582–4586dupCCCATG") & k("c.4582_4586dupCCCATG")
    # An intronic indel's offset is not the end of a range.
    for s in ("c.1340-2del", "c.2194-5dup", "c.1340-2_1340-1del"):
        assert k(s, "COL4A1") == {f"COL4A1:={s}", f"COL4A1:{s}"}, s
    assert k("c.3635-3C>T") & k("NM_001846.4:c.3635−3C>T") and not k("c.3635-3C>T") & k("c.3635_3C>T")
    assert not k("c.3715G>A") & k("c.3715G>C")
    assert k("c.4150+1(IVS46)G>T") & k("（NM_001845）c.4150+1（IVS46）G＞T") & k("c.4150+1G>T")


def test_designation_keys_carry_the_gene():
    from col4a1a2.normalize import designation_keys as k
    assert not k("p.G1239R", "COL4A1") & k("p.G1239R", "COL4A2"), "one change in two genes is two variants"
    assert k("COL4A2 p.G1239R") & k("p.Gly1239Arg", "COL4A2") and not k("COL4A2 p.G1239R") & k("p.G1239R", "COL4A1")
    assert k("p.G1239R") & k("p.Gly1239Arg") and not k("p.G1239R") & k("p.G1239R", "COL4A1"), "no gene: '?' only"


def test_designation_keys_read_unprefixed_and_bracketed_forms():
    from col4a1a2.normalize import designation_keys as k
    assert k("3715G>A") & k("c.3715G>A") and k("Gly1239Arg") & k("p.G1239R")
    both = k("c.2662G>A (p.Gly888Arg)")
    assert both & k("c.2662G>A") and both & k("p.G888R")


def test_designation_keys_skip_forms_that_name_no_change():
    from col4a1a2.normalize import designation_keys as k
    for s in ("p.?", "p.(=)", "p.Met1?"):
        assert {x for x in k(s) if ":=" not in x} == set(), s
    assert not k("c.1A>G, p.?") & k("c.2T>C, p.?"), "two start-loss changes are not one variant"
    assert {x for x in k("G1580A") if ":=" not in x} == set(), "a base change or a protein change: unkeyed"
    assert k("G1580R") & k("p.Gly1580Arg")


def test_variants_named_twice_are_counted_once():
    from col4a1a2.normalize import designation_keys as k
    from col4a1a2.normalize import same_variant_groups
    groups = same_variant_groups([k("c.3715G>A"), k("p.G1239R"), k("c.3715G>A, p.G1239R"), k("c.100C>T")])
    assert sorted(map(sorted, groups)) == [[0, 1, 2], [3]]


def test_a_blind_paper_scores_without_record_labels(world, tmp_path):
    st, _ = _ready(world, both=True)
    labels.import_labels(st, _file(tmp_path, [], [_paper("1", ["c.2000C>T"]), _paper("2", [], complete=False)]))
    rc = labels.score(st)["recall"]
    assert rc["papers_done"] == 1 and rc["papers_waiting"] == 1 and rc["found"] == 1 and rc["recall"] == 1.0
    assert rc["reader_found_records"] == "1 of 2" and rc["papers_by_scope"] == {"full_text": 1}
    # Re-extracted from a text the reader never saw, the paper is set apart, not scored as all missed.
    rows = jsonl.read(st.extractions)
    for r in rows:
        if r["pmid"] == "1":
            r["text_sha256"] = "f" * 64
    jsonl.write(st.extractions, rows)
    rc = labels.score(st)["recall"]
    assert (rc["papers_done"], rc["papers_changed"], rc["found"]) == (0, 1, 0) and rc["recall"] is None


def test_recall_counts_variants_not_mentions(world, tmp_path):
    st, keys = _ready(world, both=True)
    # The challenge of paper 2, which has no records, reported the variant as missed.
    row2 = next(r for r in jsonl.read(st.extractions) if r["pmid"] == "2")
    jsonl.append(st.curated_dir / "challenges.jsonl", make_challenge_row(
        "2", text_sha256=row2["text_sha256"], records_digest=records_digest_for(row2),
        challenge={"pmid": "2", "duplicate_record_keys": [], "missed_variants": ["p.Gly624Asp"], "notes": "",
                   "verdicts": []},
        report={"pmid": "2", "disputed": [], "fabricated": [], "duplicates": [], "missed_grounded": ["p.Gly624Asp"]}))
    # Paper 1's two records are each listed, one of them twice in two spellings.
    labels.import_labels(st, _file(tmp_path, [_record(k) for k in keys],
                                   [_paper("1", ["c.1537G>A", "p.Gly513Ser", "c.2000C>T"]),
                                    _paper("2", ["p.Gly624Asp", "P.GLY624ASP"])]))
    rc = labels.score(st)["recall"]
    assert rc["papers_done"] == 2 and rc["found"] == 2 and rc["missed_in_candidates"] == 1
    assert rc["challenge_reports_real"] == "1 of 1"


def test_publish_states_how_many_published_records_a_person_checked(world, tmp_path):
    st, keys = _ready(world)
    assert "No person has yet read" in publish.gather(st).notice()
    assert "Anthropic's " in publish.gather(st).notice() and "Claude" not in publish.gather(st).notice()
    labels.import_labels(st, _file(tmp_path, [_record(keys[0])]))
    rel = publish.gather(st)
    assert rel.n_spot_checked == 1 and "has read 1 of these 2 records" in rel.notice()


def test_the_notice_states_the_agreement_score_derives(world, tmp_path):
    """The figure is `labels score`'s, from tracked files: never typed into a page."""
    st, keys = _ready(world)
    assert "accuracy has not been measured" in publish.gather(st).notice(), "no labels: no figure"
    labels.import_labels(st, _file(tmp_path, [_record(keys[0]), _record(keys[1], n_probands=1)]))
    pub = labels.score(st)["records"]["published"]
    rel = publish.gather(st)
    drawn = labels.load_sample(st)["written_at"][:10]
    assert rel.agreement == (pub["all_fields_correct"], 0, pub["judged_whole"], drawn) and rel.agreement[:3] == (1, 0, 2)
    notice = rel.notice()
    assert (f"Of 2 records drawn at random on {drawn} from the records published that day and judged in full, "
            "1 matched what the developer read on every field this release publishes") in notice, \
        "the figure names the set it describes, which is not today's release"
    assert "is not accuracy, which has not been measured. For research use only; not clinical advice." in notice
    assert "leaves empty" not in notice


def test_the_notice_says_when_a_match_leaves_a_count_empty(world, tmp_path, monkeypatch):
    """A count the person read and the release withholds is not scored, so it must not pass for agreement in silence."""
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [_record(keys[0], n_families=1), _record(keys[1], n_probands=1)]))
    whole = labels.published
    monkeypatch.setattr(labels, "published", lambda r, ch: {**whole(r, ch), "n_families": None})
    pub = labels.record_strata(st)[0]["published"]
    assert (pub["all_fields_correct"], pub["correct_but_left_empty"], pub["judged_whole"]) == (1, 1, 2)
    assert ("1 matched what the developer read on every field this release publishes, though in 1 of those it leaves "
            "empty a count the developer read") in publish.gather(st).notice()


def test_the_notice_says_how_many_partial_records_the_sample_could_not_have_drawn(world, tmp_path):
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [_record(keys[0]), _record(keys[1], n_probands=1)]))
    rel = publish.gather(st)
    rel.evidence[0]["completeness"] = "partial"
    rel.sampled = frozenset()
    assert "; none of this release's partial record was among them." in rel.notice()
    rel.sampled = frozenset({rel.evidence[0]["record_key"]})
    assert "; 1 of this release's partial record was among them." in rel.notice()
    # A sample older than partial records says so, rather than leaving a reader to wonder at the small number.
    rel.agreement = (*rel.agreement[:3], "2026-12-04")
    assert ("drawn before partial records were published, so it does not describe this release's partial record "
            "(1 of them was in it, published as complete then). Agreement with") in rel.notice()


def test_a_record_a_person_rejects_is_held_back_everywhere(world, tmp_path):
    st, keys = _ready(world)
    before = publish.gather(st)
    assert {e["record_key"] for e in before.evidence} == set(keys)
    labels.import_labels(st, _file(tmp_path, [_record(keys[0], judgment="not_a_carrier_record"), _record(keys[1])]))
    rel = publish.gather(st)
    assert [e["record_key"] for e in rel.evidence] == [keys[1]]
    assert rel.n_spot_checked == 1 and "has read 1 of these 1 record " in rel.notice()
    # Every page and table is built from the evidence that is left.
    assert keys[0] in publish.site(before) and keys[0] not in publish.site(rel)
    assert ("person-rejected", 1, 1) in funnel.held_back(rel.reviews)
    # Under --all the record is shown, with the reason beside it.
    [shown] = [e for e in publish.gather(st, include_all=True).evidence if e["record_key"] == keys[0]]
    assert "person-rejected" in shown["review_flags"]
    # The label is current, so `check` does not call it stale.
    assert not [f for f in Checker(st, repo=tmp_path).run() if f.code == "stale-label"]


def test_a_record_a_person_abstains_on_is_published_and_not_counted(world, tmp_path):
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [_record(keys[0], judgment="unresolvable")]))
    rel = publish.gather(st)
    assert {e["record_key"] for e in rel.evidence} == set(keys)
    assert rel.n_spot_checked == 0 and labels.checked_keys(st) == set()


def test_a_label_on_a_record_that_changed_no_longer_counts(world, tmp_path):
    st, keys = _ready(world)
    labels.import_labels(st, _file(tmp_path, [_record(k) for k in keys]))
    assert labels.checked_keys(st) == set(keys)
    rows = jsonl.read(st.extractions)
    rows[0]["extraction"]["variants"][0]["phenotype_systems"] = "ocular"  # outside record_key's fields
    jsonl.write(st.extractions, rows)
    assert labels.checked_keys(st) == {keys[1]}


def test_wilson_interval():
    assert labels.wilson(0, 0) == (0.0, 1.0)
    lo, hi = labels.wilson(24, 24)
    assert 0.85 < lo < 0.87 and hi == 1.0


# ------------------------------------------------------------------ the command line


def test_the_labels_verbs_end_to_end(world, tmp_path, capsys, monkeypatch):
    st, keys = world
    monkeypatch.setattr("col4a1a2.dev.labels.load_settings", lambda *a, **k: st)
    assert main(["labels", "sample", "--seed", "3"]) == 0
    assert main(["labels", "export", "--out", str(tmp_path / "page.json")]) == 0
    assert (tmp_path / "page.json").exists()
    path = _file(tmp_path, [_record(k) for k in keys])
    assert main(["labels", "import", str(path)]) == 0
    assert main(["labels", "score", "--json"]) == 0
    assert '"precision": 0.5' in capsys.readouterr().out


def test_an_entry_matches_only_records_of_its_gene_and_is_kept_as_typed(world, tmp_path):
    """Paper 1 has COL4A1 c.1537G>A and COL4A2 c.2000C>T. An entry without a gene
    finds whichever gene's record it matches; one naming the other gene finds none."""
    st, keys = _ready(world, both=True)
    labels.import_labels(st, _file(tmp_path, [], [_paper("1", ["c.2000C>T"]), _paper("2")]))
    row = next(r for r in jsonl.read(st.labels_dir / labels.MISSED) if r["pmid"] == "1")
    assert row["found_records"] == [keys[1]] and row["found_as_written"] == ["c.2000C>T"]
    with pytest.raises(labels.LabelsError, match="does not occur"):
        labels.import_labels(st, _file(tmp_path, [], [_paper("1", ["COL4A1 c.2000C>T"],
                                                             annotated_at="2026-12-02T11:00:00Z")]))
