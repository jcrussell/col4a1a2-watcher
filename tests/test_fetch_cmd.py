"""`papers fetch` end to end on fake sources: what ClinVar adds, and when."""

import json

from conftest import cmd_args, make_settings

from col4a1a2 import cli, jsonl
from col4a1a2.ledger import fold_rows
from col4a1a2.sources import clinvar, europepmc, pubtator


class _Client:
    """Every source is faked, so the client only has to answer the manifest."""
    network_requests = cache_hits = 0

    class limiter:
        slept_total = 0.0

    def close(self):
        pass


def _meta(pmid, date, title="COL4A1 variant in a family", **over):
    return europepmc.PaperMeta(pmid=pmid, pmcid=None, doi=None, title=title, journal="J", pub_year=date[:4],
                               first_pub_date=date, is_open_access=False, abstract=f"{title}. Patients.",
                               **over)


def _fetch(tmp_path, monkeypatch, *, skip_clinvar=False, date_from="2026-01-01", date_to="2026-06-30", llm=False):
    st = make_settings(tmp_path, clinvar_terms=("COL4A1[gene]",))
    monkeypatch.setattr(cli, "make_client", lambda _st: _Client())
    monkeypatch.setattr(cli, "has_api_key", lambda: llm)
    # The model turns every paper down, so whatever is kept was promoted.
    monkeypatch.setattr(cli, "make_anthropic", lambda _st: None)
    monkeypatch.setattr(cli, "llm_verdict", lambda *a: {"read_full_text": False, "reason": "no variant"})
    monkeypatch.setattr(europepmc, "search", lambda *a, **k: [_meta("10", "2026-03-01")])
    monkeypatch.setattr(europepmc, "hit_count", lambda *a, **k: 1)
    # 20 is in the window, 30 before it, and nothing is known about 40.
    monkeypatch.setattr(europepmc, "lookup_pmids", lambda _c, pmids: {
        p: m for p, m in {"20": _meta("20", "2026-04-01"), "30": _meta("30", "2019-01-01")}.items() if p in pmids})
    monkeypatch.setattr(clinvar, "cited_pmids", lambda *a: ({"10", "20", "30", "40"},
                                                            {"clinvar_records": 2, "clinvar_cited_pmids": 4}))
    monkeypatch.setattr(pubtator, "export_biocjson", lambda *a, **k: {})
    snap = tmp_path / "snap"
    a = cmd_args(st, snap, date_from=date_from, date_to=date_to, limit=None, max_search=None, oa_only=False,
                 skip_pubtator=True, skip_clinvar=skip_clinvar, fetch_all_texts=False, no_supplements=True,
                 no_figures=True, figures=False, rediscover=False, no_llm_triage=not llm)
    assert cli.cmd_fetch_papers(a) == 0
    manifest = json.loads((snap / "manifest.json").read_text())
    return st, snap, manifest, fold_rows(jsonl.read(st.curated_dir / "ledger.jsonl"))


def test_clinvar_adds_cited_papers_inside_the_window_and_says_what_it_left_out(tmp_path, monkeypatch):
    _st, snap, manifest, ledger = _fetch(tmp_path, monkeypatch)
    assert sorted(r["pmid"] for r in jsonl.read(snap / "papers.jsonl")) == ["10", "20"]
    assert set(ledger) == {"10", "20"}, "out of window and undated papers never enter the ledger"
    assert set(ledger["10"]["found_by"]) == {"europepmc", "clinvar"}
    assert set(ledger["20"]["found_by"]) == {"clinvar"}
    assert manifest["clinvar_terms"] == ["COL4A1[gene]"]
    assert (manifest["clinvar_out_of_window"], manifest["clinvar_undated"]) == (1, 1)
    assert (manifest["pmid_lookup_requested"], manifest["pmid_lookup_resolved"]) == (3, 2)


def test_a_run_with_no_window_takes_an_undated_clinvar_paper(tmp_path, monkeypatch):
    _st, snap, manifest, ledger = _fetch(tmp_path, monkeypatch, date_from=None, date_to=None)
    papers = {r["pmid"]: r for r in jsonl.read(snap / "papers.jsonl")}
    assert set(papers) == {"10", "20", "30", "40"}
    assert papers["40"]["source"] == "clinvar" and manifest["clinvar_undated"] == 0
    assert ledger["40"]["found_by"] == ["clinvar"]


def test_skip_clinvar_asks_nothing_of_it(tmp_path, monkeypatch):
    _st, snap, manifest, ledger = _fetch(tmp_path, monkeypatch, skip_clinvar=True)
    assert [r["pmid"] for r in jsonl.read(snap / "papers.jsonl")] == ["10"]
    assert manifest["clinvar_terms"] == [] and ledger["10"]["found_by"] == ["europepmc"]
    assert "clinvar_records" not in manifest


def test_a_clinvar_citation_promotes_a_paper_the_model_turned_down_and_the_ledger_says_so(tmp_path, monkeypatch):
    _st, _snap, _manifest, ledger = _fetch(tmp_path, monkeypatch, llm=True)
    assert {p: ledger[p]["triage"]["keep"] for p in ledger} == {"10": True, "20": True}
    assert {p: ledger[p]["triage"].get("promoted_by") for p in ledger} == {"10": "clinvar", "20": "clinvar"}


def test_the_snapshot_rows_land_before_the_ledger_events_that_point_at_them(tmp_path, monkeypatch):
    """Data before index: a run killed between the two must leave rows the
    ledger does not know, never a ledger recording texts no snapshot holds."""
    from col4a1a2.ledger import Ledger

    record, held = Ledger.record, []

    def watching(self, **fields):
        if fields.get("stage") == "fetched":
            held.append((tmp_path / "snap" / "papers.jsonl").is_file())
        return record(self, **fields)

    monkeypatch.setattr(Ledger, "record", watching)
    _fetch(tmp_path, monkeypatch)
    assert held and all(held)
