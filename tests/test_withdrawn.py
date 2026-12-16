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
    monkeypatch.setattr(europepmc, "lookup_pmids",
                        lambda c, pmids: asked.append(list(pmids)) or {"1": _meta(["Retracted Publication"])})
    assert cli.cmd_retractions(argparse.Namespace(settings=st)) == 0
    assert asked == [["1", "2"]]
    rows = jsonl.read(st.curated_dir / withdrawn.RETRACTIONS)
    assert [(r["pmid"], r["status"]) for r in rows] == [("1", "retracted"), ("2", "unresolved")]
    out = capsys.readouterr().out
    assert "1 of 2 papers extracted resolved" in out and "retracted PMID 1" in out
    assert cli.cmd_retractions(argparse.Namespace(settings=st)) == 0
    assert len(jsonl.read(st.curated_dir / withdrawn.RETRACTIONS)) == 2, "a second run appends nothing"
