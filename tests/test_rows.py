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



def test_reviewer_verdict_agrees_with_challenge_check():
    """The stored report keeps only disputed and fabricated lists, so the verdict
    is re-derived; it must sort every record exactly as `check` does."""
    from col4a1a2.extract.challenge import PaperChallenge, RecordVerdict, Verdict, check, slim_records
    from col4a1a2.extract.rows import reviewer_verdict

    text = "The proband carried c.1G>A. Nothing else."
    variants = [make_variant(as_written=f"c.{i}G>A") for i in range(1, 6)]
    recs = slim_records("1", variants, [])
    keys = [r["record_key"] for r in recs]
    ch = PaperChallenge(pmid="1", duplicate_record_keys=[], missed_variants=[], notes="", verdicts=[
        RecordVerdict(record_key=keys[0], verdict=Verdict.upheld),
        RecordVerdict(record_key=keys[1], verdict=Verdict.disputed, refuting_quote="Nothing else.", problem="p"),
        RecordVerdict(record_key=keys[2], verdict=Verdict.disputed, refuting_quote="not in the text", problem="p"),
        RecordVerdict(record_key=keys[3], verdict=Verdict.unverifiable),
        RecordVerdict(record_key=keys[4], verdict=Verdict.upheld, fields_at_issue=["n_probands"]),
    ])
    rep = check(ch, recs, text)
    stored = make_challenge_row("1", challenge=ch.model_dump(mode="json"), report=rep.as_dict())
    expected = {k: "upheld" for k in rep.upheld} | {k: "disputed" for k in rep.disputed} \
        | {k: "unverifiable" for k in rep.unverifiable} | {k: "dispute not grounded" for k, _ in rep.fabricated}
    for k in keys:
        assert reviewer_verdict(k, stored) == expected.get(k, "not reviewed"), k


def test_a_self_contradicting_verdict_list_fails_closed():
    from col4a1a2.extract.challenge import PaperChallenge, RecordVerdict, Verdict
    from col4a1a2.extract.rows import completeness, fields_at_issue, reviewer_verdict

    def stored(*verdicts):
        ch = PaperChallenge(pmid="1", duplicate_record_keys=[], missed_variants=[], notes="", verdicts=list(verdicts))
        return make_challenge_row("1", challenge=ch.model_dump(mode="json"), report={"disputed": [], "fabricated": []})

    twice = stored(RecordVerdict(record_key="k", verdict=Verdict.upheld),
                   RecordVerdict(record_key="k", verdict=Verdict.unverifiable, fields_at_issue=["variant"]))
    assert reviewer_verdict("k", twice) == "not reviewed" and fields_at_issue("k", twice) == []
    same = stored(RecordVerdict(record_key="k", verdict=Verdict.upheld), RecordVerdict(record_key="k", verdict=Verdict.upheld))
    assert reviewer_verdict("k", same) == "upheld", "the same verdict twice is no contradiction"
    named = stored(RecordVerdict(record_key="k", verdict=Verdict.upheld, fields_at_issue=["n_probands"]))
    assert reviewer_verdict("k", named) == "unverifiable"
    assert completeness(reviewer_verdict("k", named), [], fields_at_issue("k", named)) == "partial", \
        "an upheld verdict naming a count publishes that count empty"


def test_partial_means_the_variant_is_plain_and_only_counts_are_at_issue():
    from col4a1a2.extract.rows import completeness, unsettled

    assert completeness("upheld", [], []) == "complete"
    assert completeness("unverifiable", [], ["n_probands", "inheritance"]) == "partial"
    assert unsettled("unverifiable", [], ["n_probands", "inheritance"]) == ["inheritance", "n_probands"]
    assert completeness("unverifiable", [], []) is None, "no field named fails closed"
    for f in ("variant", "gene", "evidence_quote"):
        assert completeness("unverifiable", [], ["n_probands", f]) is None, f
        assert unsettled("unverifiable", [], ["n_probands", f]) == [], "a held-back record blanks nothing"
    for flag in ("figure-sourced", "ungrounded-quote", "duplicate", "title_only", "person-rejected"):
        assert completeness("upheld", [flag], []) is None, flag
        assert completeness("unverifiable", [flag], ["n_tested"]) is None, f"{flag}: any flag holds a partial back"
    for verdict in ("disputed", "dispute not grounded", "not reviewed"):
        assert completeness(verdict, [], ["n_probands"]) is None, verdict


def test_every_reviewed_field_is_in_the_prompt_and_counts_are_a_subset():
    from col4a1a2.extract.challenge import COUNT_FIELDS, SYSTEM, ReviewedField

    assert COUNT_FIELDS < set(ReviewedField)
    for f in ReviewedField:
        assert f"\n- {f.value}:" in SYSTEM or f"\n- {f.value}," in SYSTEM, f"{f.value} is not named in the prompt"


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


def test_the_extractors_own_confidence_never_flags_or_grades_a_record():
    from col4a1a2.extract.rows import completeness, record_review

    v = {"as_written": "c.1G>A", "confidence": "low"}
    ch = {"challenge": {"verdicts": [{"record_key": "k", "verdict": "upheld", "fields_at_issue": []}]},
          "report": {"disputed": [], "fabricated": [], "duplicates": []}}
    verdict, flags = record_review("k", v, {}, ch)
    assert (verdict, flags) == ("upheld", []), "self-rated confidence is not a flag"
    assert completeness(verdict, flags, []) == "complete", "the checked review settles the counts"


def test_a_zero_that_means_not_stated_is_named_and_nothing_else_is():
    from col4a1a2.extract.rows import count_gap, not_stated

    assert not_stated({"n_probands": 3, "n_families": 0, "n_tested": 0}) == ["n_families", "n_tested"]
    assert not_stated({"n_probands": None, "n_families": 0, "n_tested": 12}) == ["n_families"], \
        "0 families beside an unsettled proband count cannot say there were none"
    assert not_stated({"n_probands": 0, "n_families": 0, "n_tested": 500}) == [], "no probands, no families"
    assert not_stated({"n_probands": 2, "n_families": None, "n_tested": None}) == [], "unsettled is not not-stated"
    row = {"n_families": None, "n_tested": None, "n_probands": 4, "not_stated": "n_families"}
    assert (count_gap(row, "n_families"), count_gap(row, "n_tested"), count_gap(row, "n_probands")) == \
        ("not_stated", "unsettled", None)


def test_the_unsettled_columns_cover_exactly_the_count_fields():
    from col4a1a2.extract.challenge import COUNT_FIELDS
    from col4a1a2.extract.rows import UNSETTLED_COLUMNS

    assert set(UNSETTLED_COLUMNS) == {f.value for f in COUNT_FIELDS}


def test_a_somatic_change_is_held_back_and_a_passing_mention_is_not():
    from col4a1a2.extract.rows import completeness, is_somatic, record_review

    v = make_variant(as_written="c.1G>A")
    for text in ("Somatic mutation in breast cancer", "Aneurysm; somatic variant detected in the wall at 3%",
                 "Somatic tumour fusion in myofibroma"):
        verdict, flags = record_review("k", {**v, "phenotype_details": text}, {}, None)
        assert "somatic" in flags and completeness(verdict, flags, []) is None, text
    for text in ("", None, "No somatic mutation was found; stroke at 40", "Somatic growth was normal",
                 "Germline variant in a boy with porencephaly"):
        assert not is_somatic({**v, "phenotype_details": text}), text
    quoted = {**v, "phenotype_details": "stroke", "evidence_quotes": ["Somatic mutations in KRAS were common."]}
    assert not is_somatic(quoted), "a quote can be about another gene"
