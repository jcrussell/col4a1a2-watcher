"""Which stored rows count as current: one definition, used by cli and check."""

import json

from conftest import make_challenge_row, make_extraction_row, make_settings, make_variant

from col4a1a2.extract.prompt import PROMPT_VERSION
from col4a1a2.extract.rows import challenge_for, current_challenges, latest_extractions, records_digest_for


def test_latest_extractions_supersedes_earlier_rows_and_drops_errors(tmp_path):

    st = make_settings()
    cur = {"prompt_version": PROMPT_VERSION, "requested_model": st.extract_model}
    p = tmp_path / "extractions.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in [
        {**cur, "pmid": "1", "text_sha256": "a", "written_at": "1", "extraction": {"variants": []}},
        {**cur, "pmid": "2", "text_sha256": "b", "written_at": "2", "error": "ExtractionRefused"},
        {**cur, "pmid": "1", "text_sha256": "c", "written_at": "3", "extraction": {"variants": [1, 2]}},
        # A comparison model's newer row must not displace the current one.
        {**cur, "requested_model": "other", "pmid": "1", "text_sha256": "d", "written_at": "4",
         "extraction": {"variants": []}},
        # Nor may a retired prompt's.
        {**cur, "prompt_version": "v0", "pmid": "3", "text_sha256": "e", "written_at": "5",
         "extraction": {"variants": []}},
    ]) + "\n")
    rows = latest_extractions(p, st.extract_model)
    assert [r["pmid"] for r in rows] == ["1"]
    assert rows[0]["text_sha256"] == "c", "the newer current row must win"


def test_a_challenge_is_attached_only_to_the_records_it_reviewed():
    """Matching on the PMID alone would attach a verdict about superseded records."""
    st = make_settings()
    row = make_extraction_row("1", variants=[make_variant()])
    exact = make_challenge_row("1", text_sha256=row["text_sha256"], records_digest=records_digest_for(row))
    stale = make_challenge_row("1", text_sha256=row["text_sha256"], records_digest="earlier",
                               written_at="2026-12-01T00:00:00+00:00")
    other_text = make_challenge_row("1", text_sha256="grown", records_digest=records_digest_for(row),
                                    written_at="2026-12-02T00:00:00+00:00")
    current = current_challenges([exact, stale, other_text], st.extract_model)
    assert challenge_for(row, current) == exact, "newer but non-matching challenges must not win"
    assert challenge_for(make_extraction_row("1", variants=[make_variant(n_probands=7)]), current) is None



def _verdict(key, verdict, wrong=(), open_=(), quote=""):
    from col4a1a2.extract.challenge import RecordVerdict

    return RecordVerdict(record_key=key, verdict=verdict, fields_contradicted=list(wrong), fields_unsettled=list(open_),
                         explanation="e", refuting_quote=quote)


def _stored(*verdicts, disputed=()):
    from col4a1a2.extract.challenge import PaperChallenge

    ch = PaperChallenge(pmid="1", verdicts=list(verdicts))
    return make_challenge_row("1", challenge=ch.model_dump(mode="json"),
                              report={"disputed": list(disputed), "fabricated": [], "duplicates": []})


def test_reviewer_verdict_agrees_with_challenge_check():
    """The verdict is re-derived from the stored review; it must sort every record exactly as `check` does."""
    from col4a1a2.extract.challenge import PaperChallenge, check, slim_records
    from col4a1a2.extract.rows import reviewer_verdict

    text = "The proband carried c.1G>A. Nothing else."
    variants = [make_variant(variant_as_written=f"c.{i}G>A") for i in range(1, 9)]
    recs = slim_records("1", variants, [])
    keys = [r["record_key"] for r in recs]
    ch = PaperChallenge(pmid="1", verdicts=[
        _verdict(keys[0], "upheld"),
        _verdict(keys[1], "disputed", ["n_probands"], quote="Nothing else."),
        _verdict(keys[2], "disputed", ["n_probands"], quote="not in the text"),
        _verdict(keys[3], "unverifiable", open_=["n_probands"]),
        _verdict(keys[4], "upheld", open_=["n_probands"]),
        _verdict(keys[5], "not_a_carrier_finding"),
        _verdict(keys[6], "disputed", ["n_tested"], quote="not in the text"),
        _verdict(keys[7], "disputed"),
    ])
    rep = check(ch, recs, text)
    stored = make_challenge_row("1", challenge=ch.model_dump(mode="json"), report=rep.as_dict())
    expected = {k: "upheld" for k in rep.upheld} | {k: "disputed" for k in rep.disputed} \
        | {k: "unverifiable" for k in rep.unverifiable} | {k: "dispute not grounded" for k, _ in rep.fabricated} \
        | {k: "not a carrier finding" for k in rep.not_carrier}
    for k in keys:
        assert reviewer_verdict(k, stored) == expected.get(k, "not reviewed"), k
    assert [reviewer_verdict(k, stored) for k in keys] == [
        "upheld", "disputed", "dispute not grounded", "unverifiable", "not reviewed", "not a carrier finding",
        "unverifiable", "not reviewed"], "a denominator alone never makes a record wrong"
    assert rep.incomplete, "a verdict that disagrees with its own lists is not one"


def test_a_self_contradicting_verdict_list_fails_closed():
    from col4a1a2.extract.rows import completeness, fields_unsettled, reviewer_verdict

    twice = _stored(_verdict("k", "upheld"), _verdict("k", "unverifiable", open_=["variant_as_written"]))
    assert reviewer_verdict("k", twice) == "not reviewed" and fields_unsettled("k", twice) == []
    same = _stored(_verdict("k", "upheld"), _verdict("k", "upheld"))
    assert reviewer_verdict("k", same) == "upheld", "the same verdict twice is no contradiction"
    named = _stored(_verdict("k", "upheld", open_=["n_probands"]))
    assert completeness(reviewer_verdict("k", named), []) is None


def test_only_something_incorrect_holds_a_record_back():
    from col4a1a2.extract.challenge import ReviewedField
    from col4a1a2.extract.rows import completeness, record_review

    v = make_variant(**{k: 1 for k in ("n_tested", "n_carriers", "n_carriers_unaffected", "n_probands_inherited")},
                     variant_zygosity="heterozygous")
    for f in ReviewedField:
        verdict, flags = record_review("k", v, {}, _stored(_verdict("k", "unverifiable", open_=[f.value])))
        assert (completeness(verdict, flags), flags) == ("partial", []), f"abstaining on {f.value} holds nothing back"
    assert completeness("upheld", []) == "complete"
    for flag in ("figure-sourced", "ungrounded-quote", "duplicate", "title_only", "person-rejected"):
        assert completeness("upheld", [flag]) is None and completeness("unverifiable", [flag]) is None, flag
    for verdict in ("disputed", "dispute not grounded", "not reviewed", "not a carrier finding"):
        assert completeness(verdict, []) is None, verdict


def test_a_field_the_extractor_left_empty_is_never_a_fault():
    from col4a1a2.extract.rows import fields_unsettled, record_review

    v = make_variant(n_families=None)
    ch = _stored(_verdict("k", "unverifiable", open_=["n_families", "inheritance", "variant_zygosity"]))
    assert record_review("k", v, {}, ch) == ("upheld", []) and fields_unsettled("k", ch, v) == []
    ch = _stored(_verdict("k", "unverifiable", open_=["n_families", "n_probands"]))
    assert record_review("k", v, {}, ch)[0] == "unverifiable" and fields_unsettled("k", ch, v) == ["n_probands"]


def test_a_record_that_is_no_carrier_finding_is_held_back_and_says_so():
    from col4a1a2.extract.rows import completeness, record_review

    verdict, flags = record_review("k", make_variant(), {}, _stored(_verdict("k", "not_a_carrier_finding")))
    assert (verdict, flags) == ("not a carrier finding", ["not a carrier finding"])
    assert completeness(verdict, flags) is None


def test_every_reviewed_field_is_in_the_prompt():
    from col4a1a2.extract.challenge import SYSTEM, ReviewedField

    listed = SYSTEM[SYSTEM.index("under these names:"):SYSTEM.index("**A field the record leaves empty")]
    for f in ReviewedField:
        assert f.value in listed, f"{f.value} is not named in the prompt"


def test_a_snapshot_filter_never_returns_a_superseded_row(tmp_path):
    st = make_settings()
    cur = {"prompt_version": PROMPT_VERSION, "requested_model": st.extract_model, "extraction": {"variants": []}}
    p = tmp_path / "extractions.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in [
        {**cur, "pmid": "1", "text_sha256": "a", "written_at": "1", "snapshot": "old"},
        {**cur, "pmid": "1", "text_sha256": "b", "written_at": "2", "snapshot": "new"},
        {**cur, "pmid": "2", "text_sha256": "c", "written_at": "1", "snapshot": "old"},
    ]) + "\n")
    assert [r["pmid"] for r in latest_extractions(p, st.extract_model, snapshot="old")] == ["2"]
    assert [r["text_sha256"] for r in latest_extractions(p, st.extract_model, snapshot="new")] == ["b"]


def test_an_empty_count_says_whose_gap_it_is():
    from col4a1a2.extract.rows import count_gap, withhold

    row = make_variant(n_probands=4, n_families=2, n_tested=None, n_carriers=0, n_probands_inherited=1,
                       n_probands_de_novo_confirmed=0, n_probands_de_novo_assumed=0)
    absent = withhold(row, ["n_families", "n_tested", "inheritance"])
    assert absent == ["n_tested", "n_carriers_unaffected"], "the review cannot unsettle what was never stated"
    row["not_stated"] = ", ".join(absent)
    assert [count_gap(row, c) for c in ("n_tested", "n_families", "n_probands_inherited", "n_probands", "n_carriers")] \
        == ["not_stated", "unsettled", "unsettled", None, None]
    assert row["n_carriers"] == 0, "a 0 is what the paper says"


def test_what_identifies_a_record_is_marked_and_never_emptied():
    from col4a1a2.extract.challenge import IDENTITY_FIELDS, ReviewedField
    from col4a1a2.extract.rows import UNSETTLED_COLUMNS, identity_unsettled, withhold

    assert set(UNSETTLED_COLUMNS) | IDENTITY_FIELDS == {f.value for f in ReviewedField}
    assert not set(UNSETTLED_COLUMNS) & IDENTITY_FIELDS
    row = make_variant()
    withhold(row, sorted(IDENTITY_FIELDS))
    assert row == make_variant()
    assert identity_unsettled({"unsettled": "n_probands, variant_as_written"})
    assert not identity_unsettled({"unsettled": "n_probands"}) and not identity_unsettled({})


def test_a_somatic_change_is_held_back_by_its_origin_never_by_its_prose():
    from col4a1a2.extract.rows import completeness, is_somatic, record_review

    verdict, flags = record_review("k", make_variant(variant_origin="somatic", n_probands=None), {},
                                   _stored(_verdict("k", "unverifiable", open_=["variant_origin"])))
    assert "somatic" in flags and completeness(verdict, flags) is None, "whatever else is empty or unsettled"
    for origin in ("germline", ""):
        assert not is_somatic(make_variant(variant_origin=origin, phenotype_details="No somatic mutation was found"))


def test_a_c4_review_stands_unless_it_gave_the_one_verdict_c5_redefines(tmp_path):
    from col4a1a2.extract.challenge import ChallengeCache

    st = make_settings()
    row = make_extraction_row("1", variants=[make_variant()])
    at = dict(text_sha256=row["text_sha256"], records_digest=records_digest_for(row), challenge_prompt_version="c4")
    kept = {**_stored(_verdict("k", "unverifiable", open_=["n_probands"])), **at}
    redo = {**_stored(_verdict("k", "upheld"), _verdict("j", "not_a_carrier_finding")), **at}
    for review, stands in ((kept, True), (redo, False)):
        assert bool(current_challenges([review], st.extract_model)) == stands
        path = tmp_path / f"{stands}.jsonl"
        path.write_text(json.dumps(review) + "\n")
        got = ChallengeCache(path).get(at["text_sha256"], at["records_digest"], review["requested_model"])
        assert (got == review) if stands else (got is None), "a run asks again only where the answer could change"
    assert not current_challenges([{**kept, "challenge_prompt_version": "c3"}], st.extract_model)
