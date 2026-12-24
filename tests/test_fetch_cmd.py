"""`papers fetch` end to end on fake sources: what ClinVar adds, and when."""

import json
import shutil

from conftest import cmd_args, make_settings

from col4a1a2 import cli, jsonl
from col4a1a2.ledger import Ledger, fold_rows
from col4a1a2.sources import clinvar, europepmc, ncbi, pubtator


class _Client:
    """Every source is faked, so the client only has to answer the manifest."""
    network_requests = cache_hits = 0

    class limiter:
        slept_total = 0.0

    def close(self):
        pass


def _meta(pmid, date, title="COL4A1 variant in a family", **over):
    return europepmc.PaperMeta(**{"pmid": pmid, "pmcid": None, "doi": None, "title": title, "journal": "J",
                                  "pub_year": date[:4], "first_pub_date": date, "is_open_access": False,
                                  "abstract": f"{title}. Patients.", **over})


def _fetch(tmp_path, monkeypatch, *, skip_clinvar=False, date_from="2026-01-01", date_to="2026-06-30", llm=False,
           search=None, no_body_scan=False, submissions=(), new_only=False, read=(), answer="no", fakes=()):
    st = make_settings(tmp_path, clinvar_terms=("COL4A1[gene]",), fulltext_query="")
    for pmid in read:
        Ledger(st.curated_dir / "ledger.jsonl").record(identity=pmid, stage="extracted", text_sha256="t", prompt_version="v1",
                                                       requested_model="m", attempts=0)
    if submissions:
        monkeypatch.setattr("col4a1a2.clinvar.fold", lambda rows: {"1": {"submissions": list(submissions)}})
    monkeypatch.setattr(cli, "make_client", lambda _st: _Client())
    monkeypatch.setattr(cli, "has_api_key", lambda: llm)
    # The model turns every paper down, so whatever is kept was promoted.
    monkeypatch.setattr(cli, "make_anthropic", lambda _st: None)
    monkeypatch.setattr(cli, "llm_verdict", lambda *a: {"read_full_text": False, "reason": "no variant"})
    monkeypatch.setattr(cli, "passages_verdict", lambda *a: {"own_carrier": answer, "reason": "r"})
    for name, fake in dict(fakes).items():
        monkeypatch.setattr(cli, name, fake)
    monkeypatch.setattr(europepmc, "search", lambda *a, **k: search or [_meta("10", "2026-03-01")])
    monkeypatch.setattr(europepmc, "hit_count", lambda *a, **k: 1)
    # 20 is in the window, 30 before it, and nothing is known about 40.
    monkeypatch.setattr(europepmc, "lookup_pmids", lambda _c, pmids: {
        p: m for p, m in {"20": _meta("20", "2026-04-01"), "30": _meta("30", "2019-01-01"),
                              **{x: _meta(x, "2026-04-01") for x in ("50", "60")}}.items() if p in pmids})
    monkeypatch.setattr(clinvar, "cited_pmids", lambda *a: ({"10", "20", "30", "40"},
                                                            {"clinvar_records": 2, "clinvar_cited_pmids": 4}))
    monkeypatch.setattr(pubtator, "export_biocjson", lambda *a, **k: {})
    snap = tmp_path / "snap"
    a = cmd_args(st, snap, date_from=date_from, date_to=date_to, limit=None, max_search=None, oa_only=False,
                 skip_pubtator=True, skip_clinvar=skip_clinvar, fetch_all_texts=False, no_body_scan=no_body_scan, no_supplements=True,
                 no_figures=True, figures=False, rediscover=False, no_llm_triage=not llm, new_only=new_only)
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


def test_a_paper_a_laboratory_names_is_a_candidate_and_kept_only_if_said_to_report_the_variant(tmp_path, monkeypatch):
    """Most papers a comment names are guidelines, so the model that turns them down is not overruled."""
    _st, _snap, manifest, ledger = _fetch(tmp_path, monkeypatch, date_from=None, date_to=None, llm=True, submissions=[
        {"pmids": ["10", "50", "60"], "observed": ["60"]}])
    assert set(ledger) == {"10", "20", "30", "40", "50", "60"} and ledger["50"]["found_by"] == ["clinvar"]
    kept = {p: ledger[p]["triage"]["keep"] for p in ("20", "50", "60")}
    assert kept == {"20": True, "50": False, "60": True}, "the model turned all three down"
    assert manifest["clinvar_comment_pmids"] == 2, "10 is linked already"


def test_new_only_leaves_a_paper_already_read_where_it_is(tmp_path, monkeypatch):
    _st, snap, manifest, ledger = _fetch(tmp_path, monkeypatch, new_only=True, read=["10"])
    assert [r["pmid"] for r in jsonl.read(snap / "papers.jsonl")] == ["20"] and manifest["already_read"] == 1
    assert ledger["10"]["stage"] == "extracted", "nothing is recorded against it"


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


_BODY = ("<article><front><article-meta><title-group><article-title>T</article-title></title-group>"
         "</article-meta></front><body><sec><p>Exome sequencing of 300 patients with small vessel disease.</p>"
         "<p>{row}</p></sec></body></article>")


def test_the_body_scan_keeps_a_rejected_open_access_paper_whose_text_names_a_carrier(tmp_path, monkeypatch):
    rows = {"PMC50": "Patient 12 carried COL4A1 c.2263G>A (p.Gly755Arg).",
            "PMC60": "COL4A1 expression was higher in tumors than in normal tissue."}
    asked = []

    def full_texts(_client, pmcids, _email):
        asked.extend(pmcids)
        return {p: _BODY.format(row=rows[p]).encode() for p in pmcids if p in rows}

    monkeypatch.setattr(ncbi, "pmc_full_texts", full_texts)
    # A promoted paper is kept, so its text is then fetched as any kept paper's is.
    monkeypatch.setattr(cli, "_full_text", lambda _c, pmcid, _e: (_BODY.format(row=rows[pmcid]).encode(), "ncbi", []))
    search = [_meta("50", "2026-03-01", pmcid="PMC50", is_open_access=True),
              _meta("60", "2026-03-02", pmcid="PMC60", is_open_access=True),
              _meta("70", "2026-03-03", pmcid="PMC70", is_open_access=True),
              _meta("80", "2026-03-04", pmcid="PMC80")]   # closed: never asked
    _st, snap, manifest, ledger = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, search=search)
    assert "PMC80" not in asked, "closed access is not scanned"
    assert ledger["50"]["triage"]["keep"] and ledger["50"]["triage"]["promoted_by"] == "body_scan"
    assert not ledger["60"]["triage"]["keep"], "the gene without a variant is not a carrier"
    assert (manifest["body_scan_requested"], manifest["body_scan_resolved"], manifest["body_scan_promoted"]) == (3, 2, 1)
    papers = {r["pmid"]: r for r in jsonl.read(snap / "papers.jsonl")}
    assert papers["50"]["triage"]["body_carrier_units"] == 1 and not papers["50"]["abstract_only"]


def test_no_body_scan_reads_no_rejected_text(tmp_path, monkeypatch):
    monkeypatch.setattr(ncbi, "pmc_full_texts", lambda *a: (_ for _ in ()).throw(AssertionError("asked")))
    search = [_meta("50", "2026-03-01", pmcid="PMC50", is_open_access=True)]
    _st, _snap, manifest, ledger = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, search=search,
                                          no_body_scan=True)
    assert not ledger["50"]["triage"]["keep"] and manifest["body_scan_requested"] == 0


def test_a_body_scan_promotion_survives_a_run_that_does_not_scan(tmp_path, monkeypatch):
    """A run's selection is not a paper's fate: a later run with the scan off, or
    whose efetch chunk failed, must not record the promoted paper as rejected."""
    row = "Patient 12 carried COL4A1 c.2263G>A (p.Gly755Arg)."
    monkeypatch.setattr(ncbi, "pmc_full_texts", lambda _c, pmcids, _e: {p: _BODY.format(row=row).encode() for p in pmcids})
    monkeypatch.setattr(cli, "_full_text", lambda _c, pmcid, _e: (_BODY.format(row=row).encode(), "ncbi", []))
    search = [_meta("50", "2026-03-01", pmcid="PMC50", is_open_access=True)]
    st, snap, _m, ledger = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, search=search)
    assert ledger["50"]["triage"]["promoted_by"] == "body_scan"
    n_events = len(jsonl.read(st.curated_dir / "ledger.jsonl"))
    for second in ({"no_body_scan": True}, {}):
        if not second:   # the scan runs, and its chunk fails
            monkeypatch.setattr(ncbi, "pmc_full_texts", lambda *a: {})
        shutil.rmtree(snap)
        _st, _snap, _m, ledger = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, search=search, **second)
        assert ledger["50"]["triage"]["keep"] and ledger["50"]["triage"]["promoted_by"] == "body_scan", second
    triage_events = [r for r in jsonl.read(st.curated_dir / "ledger.jsonl")[n_events:] if "triage" in r]
    assert triage_events == [], "an unchanged verdict is not recorded again"


def test_a_text_on_disk_from_either_source_is_used_before_asking_either(monkeypatch):
    """A paper whose text came from NCBI once must not send Europe PMC five
    retried requests on every later fetch."""
    asked = []

    def epmc(_c, pmcid, *, cached_only=False):
        asked.append(("europepmc", cached_only))

    def ncbi_one(_c, pmcid, _e, *, cached_only=False):
        asked.append(("ncbi", cached_only))
        return b"<article><body/></article>" if cached_only else None

    monkeypatch.setattr(europepmc, "full_text_xml", epmc)
    monkeypatch.setattr(ncbi, "pmc_full_text_xml", ncbi_one)
    assert cli._full_text(object(), "PMC1", "x@example.org") == (b"<article><body/></article>", "ncbi", [])
    assert asked == [("europepmc", True), ("ncbi", True)], "no network request when the cache answers"


def _full_text_fetch(tmp_path, monkeypatch, texts, answer="no", **over):
    """A fetch whose full-text search alone finds 70 and 80; the model turns every paper down."""
    st = make_settings(tmp_path, clinvar_terms=(), fulltext_query="FT")
    monkeypatch.setattr(cli, "make_client", lambda _st: _Client())
    monkeypatch.setattr(cli, "has_api_key", lambda: True)
    monkeypatch.setattr(cli, "make_anthropic", lambda _st: None)
    monkeypatch.setattr(cli, "llm_verdict", lambda *a: {"read_full_text": False, "reason": "no variant"})
    monkeypatch.setattr(cli, "passages_verdict", lambda *a: {"own_carrier": answer, "reason": "r"})
    found = [_meta(p, "2026-04-01", title="Exome sequencing", pmcid=f"PMC{p}", is_open_access=True) for p in ("70", "80")]
    asked = []

    def search(_c, q, **k):
        asked.append((q, k.get("date_from"), k.get("date_to")))
        return list(found) if q == "FT" else [_meta("10", "2026-03-01")]

    monkeypatch.setattr(europepmc, "search", search)
    monkeypatch.setattr(europepmc, "hit_count", lambda *a, **k: 1)
    monkeypatch.setattr(europepmc, "lookup_pmids", lambda _c, pmids: {m.pmid: m for m in found if m.pmid in pmids})
    monkeypatch.setattr(pubtator, "export_biocjson", lambda *a, **k: {})
    monkeypatch.setattr(ncbi, "pmc_full_texts", lambda _c, ids, _e: {
        p: _BODY.format(row=texts[p]).encode() for p in ids if p in texts})
    monkeypatch.setattr(cli, "_full_text", lambda _c, pmcid, _e: (_BODY.format(row=texts[pmcid]).encode(), "ncbi", []))
    snap = tmp_path / over.pop("name", "snap")
    a = cmd_args(st, snap, **{**dict(date_from="2026-01-01", date_to="2026-06-30", max_search=None, oa_only=False,
                 skip_pubtator=True, skip_clinvar=True, fetch_all_texts=False, no_body_scan=False, no_supplements=False,
                 no_figures=True, figures=False, rediscover=False, no_llm_triage=False), **over})
    code = cli.cmd_fetch_papers(a)
    manifest = json.loads((snap / "manifest.json").read_text()) if code == 0 else None
    return st, asked, manifest, fold_rows(jsonl.read(st.curated_dir / "ledger.jsonl")), code


_TEXTS = {"PMC70": "Patient 3 | COL4A1 | c.2317G&gt;A", "PMC80": "Genes found: COL4A1, SCN1A. Variants are in Table S1."}


def test_the_full_text_search_adds_candidates_and_the_two_scans_decide_them(tmp_path, monkeypatch):
    from col4a1a2 import supplement_scan

    scanned = []
    monkeypatch.setattr(supplement_scan, "scan", lambda _c, _cache, pmcid, _st: scanned.append(pmcid) or {"n_units": 2})
    monkeypatch.setattr(cli, "_enrich", lambda *a, **k: cli._Enrichment())
    _st, asked, manifest, ledger, _ = _full_text_fetch(tmp_path, monkeypatch, _TEXTS)
    assert ("FT", "2026-01-01", "2026-06-30") in asked, "the whole window, in one search"
    assert ledger["70"]["found_by"] == ledger["80"]["found_by"] == ["fulltext"] and ledger["10"]["found_by"] == ["europepmc"]
    assert scanned == ["PMC80"], "only the paper whose body names a gene and no variant"
    assert {p: ledger[p]["triage"].get("promoted_by") for p in ("70", "80")} == {"70": "body_scan", "80": "supplement_scan"}
    assert (manifest["fulltext_hits"], manifest["fulltext_only"]) == (2, 2)
    assert (manifest["supplement_scan_requested"], manifest["supplement_scan_promoted"]) == (1, 1)

    # A later run whose supplements cannot be asked for leaves the promotion standing.
    monkeypatch.setattr(supplement_scan, "scan", lambda *a: None)
    *_, ledger, _ = _full_text_fetch(tmp_path, monkeypatch, _TEXTS, name="again")
    assert ledger["80"]["triage"]["keep"] is True


def test_named_papers_are_fetched_alone_kept_and_stay_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_enrich", lambda *a, **k: cli._Enrichment())
    texts = {"PMC70": "Nothing here.", "PMC80": "Nothing here."}
    _st, asked, manifest, ledger, _ = _full_text_fetch(tmp_path, monkeypatch, texts, pmid=["70"])
    assert asked == [] and set(ledger) == {"70"} and manifest["named_pmids"] == ["70"]
    assert ledger["70"]["triage"]["promoted_by"] == "named" and ledger["70"]["found_by"] == ["named"]
    *_, ledger, _ = _full_text_fetch(tmp_path, monkeypatch, texts, name="monthly")
    assert ledger["70"]["triage"]["keep"] is True and ledger["70"]["found_by"] == ["fulltext", "named"]
    assert ledger["80"]["triage"]["keep"] is False


def test_an_unknown_named_paper_stops_the_run_before_it_writes(tmp_path, monkeypatch, capsys):
    *_, ledger, code = _full_text_fetch(tmp_path, monkeypatch, _TEXTS, pmid=["70", "999"])
    assert code == 2 and ledger == {} and "999" in capsys.readouterr().err
    assert not (tmp_path / "snap").exists()


def _open(pmid):
    return _meta(pmid, "2026-03-01", title="Exome sequencing", pmcid=f"PMC{pmid}", is_open_access=True)


def _bodies(monkeypatch, rows):
    monkeypatch.setattr(ncbi, "pmc_full_texts", lambda _c, ids, _e: {p: _BODY.format(row=rows[p]).encode() for p in ids if p in rows})
    monkeypatch.setattr(cli, "_full_text", lambda _c, pmcid, _e: (_BODY.format(row=rows[pmcid]).encode(), "ncbi", []))


def test_an_open_paper_is_judged_on_its_passages_and_a_doubtful_keep_goes_last(tmp_path, monkeypatch):
    rows = {"PMC50": "One patient had a COL4A1 mutation.", "PMC60": "Patient 2 carried COL4A1 c.2263G&gt;A.",
            "PMC70": "Only TSC2 was sequenced.", "PMC80": "COL4A1 was on the panel."}
    _bodies(monkeypatch, rows)
    answers, abstracts = {"50": "yes", "60": "no", "80": "no"}, []
    search = [_open(p) for p in ("50", "60", "70", "80")] + [_meta("90", "2026-03-01")]
    fakes = {"passages_verdict": lambda _c, _t, _m, _p, pmid, *_: {"own_carrier": answers[pmid], "reason": "r"},
             "llm_verdict": lambda _c, _t, _m, _p, pmid, *_: abstracts.append(pmid) or {"read_full_text": True, "reason": "r"}}
    _st, snap, manifest, ledger = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, search=search, fakes=fakes)
    assert abstracts == ["90"], "only the paper with no open text is asked about on its abstract"
    got = {p: (s["triage"]["keep"], s["triage"].get("extract_last"), s["triage"].get("promoted_by")) for p, s in ledger.items()}
    assert got == {"50": (True, None, None), "60": (True, True, "body_scan"), "70": (False, None, None),
                   "80": (False, None, None), "90": (True, None, None)}
    assert manifest["passages_answers"] == {"no": 2, "no gene": 1, "yes": 1} and manifest["extract_last"] == 1
    assert [p.pmid for p in cli._paper_inputs(snap)][-1] == "60"


def test_an_unclear_answer_keeps_a_paper_for_last(tmp_path, monkeypatch):
    _bodies(monkeypatch, {"PMC50": "COL4A1 was altered in one tumor-bearing man."})
    *_, ledger = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, search=[_open("50")], answer="unclear")
    assert ledger["50"]["triage"]["keep"] and ledger["50"]["triage"]["extract_last"]


def test_a_paper_already_extracted_is_not_asked_again(tmp_path, monkeypatch):
    _bodies(monkeypatch, {"PMC50": "One patient had a COL4A1 mutation."})
    _st, _snap, manifest, _l = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, search=[_open("50")], read=["50"])
    assert manifest["passages_answers"] == {}


def test_with_no_credit_papers_wait_instead_of_being_kept(tmp_path, monkeypatch):
    """Every call fails: keeping each paper on no evidence would send the whole pool to extraction."""
    from col4a1a2.extract import passages, triage

    _bodies(monkeypatch, {f"PMC{p}": "One patient had a COL4A1 mutation." for p in ("50", "60")})
    calls = []

    def refuse(*a, **k):
        calls.append(1)
        raise RuntimeError("Your credit balance is too low to access the Anthropic API.")

    class Client:
        class messages:
            create = staticmethod(refuse)

    fakes = {"passages_verdict": passages.passages_verdict, "llm_verdict": triage.llm_verdict,
             "make_anthropic": lambda _st: Client()}
    _st, _snap, manifest, ledger = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, fakes=fakes,
                                          search=[_open("50"), _open("60"), _meta("90", "2026-03-01")])
    assert len(calls) == 1, "one refusal is enough"
    assert manifest["triage_deferred_by_budget"] == 3 and all("triage" not in s for s in ledger.values())


def test_a_gene_named_only_in_a_caption_falls_back_to_the_abstract(tmp_path, monkeypatch):
    """There is no passage to show, and waiting for one would leave the paper untriaged for ever."""
    from col4a1a2.extract import passages

    row = ("Exomes.</p><table-wrap><caption><p>COL4A1 panel</p></caption><table><tr><th>Gene</th></tr>"
           "<tr><td>TSC2</td></tr></table></table-wrap><p>End.")
    _bodies(monkeypatch, {"PMC50": row})
    _st, _snap, manifest, ledger = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, search=[_open("50")],
                                          fakes={"passages_verdict": passages.passages_verdict})
    assert manifest["triage_deferred_by_budget"] == 0 and ledger["50"]["triage"]["llm_reason"] == "no variant"


def test_a_gene_named_only_in_an_appendix_is_not_a_paper_that_names_none(tmp_path, monkeypatch):
    """The text we parse leaves appendices out, so its silence alone must not reject a paper unasked."""
    xml = _BODY.format(row="A panel was sequenced.")
    app = xml.replace("</article>", "<back><app-group><app><p>Genes: COL4 A1, TSC2.</p></app></app-group></back></article>")
    ref = xml.replace("</article>", "<back><ref-list><ref><p>COL4A1 disease.</p></ref></ref-list></back></article>")
    assert app != xml
    monkeypatch.setattr(ncbi, "pmc_full_texts", lambda _c, ids, _e: {p: x.encode() for p, x in (("PMC50", app), ("PMC60", ref)) if p in ids})
    _st, _snap, manifest, ledger = _fetch(tmp_path, monkeypatch, llm=True, skip_clinvar=True, search=[_open("50"), _open("60")])
    assert manifest["passages_answers"] == {"no gene": 1} and ledger["60"]["triage"]["own_carrier"] == "no gene"
    assert ledger["50"]["triage"]["llm_reason"] == "no variant", "asked about on its abstract"
