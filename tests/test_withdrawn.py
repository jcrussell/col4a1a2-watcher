"""Retractions and removals: read from Europe PMC's own markers, recorded on change, honored by the release."""

from types import SimpleNamespace

import pytest

from col4a1a2 import withdrawn


@pytest.mark.parametrize(("pub_types", "corrections", "expected"), [
    (["Retracted Publication", "Journal Article"], [], "retracted"),
    (["Journal Article"], ["Retraction in 43122153"], "retracted"),
    (["retracted publication"], [], "retracted"),
    (["Retraction of Publication"], ["Retraction of 40016261"], "none"),
    (["Journal Article"], ["Expression of concern in 1234"], "concern"),
    (["Journal Article"], ["Expression of concern in 1", "Retraction in 2"], "retracted"),
    (["Journal Article", "Case Reports"], ["Erratum in 99"], "none"),
    ([], [], "none"),
])
def test_status_reads_europe_pmc_s_markers(pub_types, corrections, expected):
    """Either the paper's own type or its link to a notice marks a retraction; the notice itself is not retracted."""
    assert withdrawn.status(pub_types, corrections) == expected


def _meta(pub_types, corrections=()):
    return SimpleNamespace(extra={"pubType": list(pub_types), "corrections": list(corrections)})


def test_a_row_is_appended_on_first_sight_and_on_change_only():
    found = {"1": _meta(["Journal Article"]), "2": _meta(["Journal Article"], ["Retraction in 9"])}
    first = withdrawn.changes([], ["2", "1", "3"], found, now="2026-12-16T00:00:00+00:00")
    assert [(r["pmid"], r["status"]) for r in first] == [("1", "none"), ("2", "retracted"), ("3", "unresolved")]
    assert first[1]["corrections"] == ["Retraction in 9"]
    assert withdrawn.changes(first, ["1", "2", "3"], found, now="2026-12-17T00:00:00+00:00") == [], \
        "nothing changed, still unresolved: nothing appended"
    later = withdrawn.changes(first, ["1", "3"], {"1": _meta(["Retracted Publication"]), "3": _meta([])},
                              now="2026-12-18T00:00:00+00:00")
    assert [(r["pmid"], r["status"]) for r in later] == [("1", "retracted"), ("3", "none")]
    assert withdrawn.fold(first + later)["1"]["status"] == "retracted"


def test_a_miss_never_overwrites_a_status_europe_pmc_gave():
    """A record dropped or re-keyed for one run must not put a retracted paper back in the release."""
    first = withdrawn.changes([], ["1"], {"1": _meta(["Retracted Publication"])}, now="2026-12-16T00:00:00+00:00")
    assert withdrawn.changes(first, ["1"], {}, now="2026-12-17T00:00:00+00:00") == []
    assert withdrawn.fold(first)["1"]["status"] == "retracted"


def test_only_a_change_of_status_appends_a_row():
    first = withdrawn.changes([], ["1"], {"1": _meta(["Journal Article"])}, now="2026-12-16T00:00:00+00:00")
    assert withdrawn.changes(first, ["1"], {"1": _meta(["Case Reports", "Journal Article"], ["Comment in 5"])},
                             now="2026-12-17T00:00:00+00:00") == [], "a new comment link is not a new status"


def test_europe_pmc_s_correction_links_are_read_from_its_json():
    """Trimmed from Europe PMC's core result for PMID 42760965, a retracted case report (fetched 2026-12-16)."""
    from col4a1a2.sources.europepmc import _to_meta

    r = {"pmid": "42760965", "title": "T", "isOpenAccess": "N",
         "pubTypeList": {"pubType": ["Retracted Publication", "Journal Article", "Case Reports"]},
         "commentCorrectionList": {"commentCorrection": [
             {"source": "MED", "id": "43122153", "reference": "Front Allergy. 2026 Nov 17;7:2061569.",
              "type": "Retraction in", "orderIn": 1},
             {"source": "MED", "reference": "10.1016/j.biortech.2026.134435", "type": "Retraction in",
              "orderIn": 2}]}}
    m = _to_meta(r)
    assert m.extra["corrections"] == ["Retraction in 43122153", "Retraction in 10.1016/j.biortech.2026.134435"]
    assert withdrawn.status(m.extra["pubType"], m.extra["corrections"]) == "retracted"
    assert withdrawn.status(["Journal Article"], m.extra["corrections"]) == "retracted", "the link alone suffices"
    assert _to_meta({"pmid": "1", "title": "T"}).extra["corrections"] == []


def test_the_removal_list_takes_dates_and_one_entry_per_paper(tmp_path):
    from pydantic import ValidationError

    from col4a1a2 import schemas

    path = tmp_path / withdrawn.SUPPRESSED
    ok = {"pmid": "4", "reason": "an author's request", "written_at": "2026-12-03"}
    schemas.validate(path, {"papers": [ok]})
    for bad in ({**ok, "written_at": "16 Dec 2026"}, {**ok, "reason": ""}, {**ok, "pmid": "PMC1"}):
        with pytest.raises(ValidationError):
            schemas.validate(path, {"papers": [bad]})
    with pytest.raises(ValidationError, match="more than once"):
        schemas.validate(path, {"papers": [ok, ok]})


def test_withdrawn_joins_retractions_and_removals(tmp_path):
    from col4a1a2 import schemas

    rows = [{"pmid": "1", "status": "retracted", "pub_types": [], "corrections": [], "written_at": "2026-12-01"},
            {"pmid": "2", "status": "concern", "pub_types": [], "corrections": [], "written_at": "2026-12-01"},
            {"pmid": "3", "status": "retracted", "pub_types": [], "corrections": [], "written_at": "2026-12-01"},
            {"pmid": "3", "status": "none", "pub_types": [], "corrections": [], "written_at": "2026-12-02"}]
    assert withdrawn.withdrawn(tmp_path, rows) == {"1": "retracted"}, \
        "a concern is not a withdrawal; the newest row wins"
    schemas.write_document(tmp_path / withdrawn.SUPPRESSED, {"papers": [
        {"pmid": "4", "reason": "an author's request", "written_at": "2026-12-03"},
        {"pmid": "1", "reason": "also asked", "written_at": "2026-12-03"}]})
    assert withdrawn.withdrawn(tmp_path, rows) == {"1": "retracted", "4": "removed_on_request"}


def test_the_command_records_every_paper_with_records_and_says_what_it_found(tmp_path, monkeypatch, capsys):
    import argparse

    from conftest import make_extraction_row, make_settings, make_variant

    from col4a1a2 import cli, jsonl
    from col4a1a2.sources import europepmc

    st = make_settings(tmp_path)
    jsonl.write(st.extractions, [make_extraction_row(p, variants=[make_variant()]) for p in ("1", "2")])
    asked = []
    client = SimpleNamespace(network_requests=1, cache_hits=0)
    monkeypatch.setattr(cli, "make_client", lambda _st: client)
    monkeypatch.setattr(europepmc, "lookup_pmids", lambda c, pmids, ttl: asked.append((list(pmids), ttl))
                        or {"1": _meta(["Retracted Publication"])})
    assert cli.cmd_retractions(argparse.Namespace(settings=st)) == 0
    assert asked == [(["1", "2"], 3600)], "asked afresh, not replayed from the week-long search cache"
    rows = jsonl.read(st.curated_dir / withdrawn.RETRACTIONS)
    assert [(r["pmid"], r["status"]) for r in rows] == [("1", "retracted"), ("2", "unresolved")]
    out = capsys.readouterr().out
    assert "1 of 2 papers extracted resolved" in out and "retracted PMID 1" in out
    assert cli.cmd_retractions(argparse.Namespace(settings=st)) == 0
    assert len(jsonl.read(st.curated_dir / withdrawn.RETRACTIONS)) == 2, "a second run appends nothing"
    m = withdrawn.manifest(st.curated_dir)
    assert (m["requested"], m["resolved"], m["appended"]) == (2, 1, 0), "every run records asked against answered"
    assert m["statuses"] == {"retracted": 1, "unresolved": 1}
