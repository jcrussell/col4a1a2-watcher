"""Europe PMC metadata lookup by PMID.

Europe PMC does not index `PMID`, so `PMID:11985779` returns hitCount 0 while
`EXT_ID:11985779` returns the paper. A query on the wrong field resolves almost
nothing, and a caller that fills in every miss would then record open-access
papers as closed without ever looking one up. These tests pin the query field,
what a miss returns, and the requested-versus-resolved count.
"""

import json

from col4a1a2.sources.europepmc import PaperMeta, lookup_pmids


class FakeResponse:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode()
        self.status = 200
        self.ok = True

    def json(self):
        return json.loads(self.body)

    def require_ok(self, what):
        return self


class FakeClient:
    """Answers an EXT_ID query from a table of records, as Europe PMC does."""

    def __init__(self, records):
        self.records = records
        self.queries: list[str] = []

    def get(self, url, params=None, **kw):
        q = (params or {}).get("query", "")
        self.queries.append(q)
        ids = {part.split(":", 1)[1] for part in q.split(" OR ") if ":" in part}
        hits = [r for r in self.records if r.get("id") in ids or r.get("pmid") in ids]
        return FakeResponse({"resultList": {"result": hits}, "hitCount": len(hits)})


def _med(pmid, **kw):
    r = {"id": pmid, "pmid": pmid, "source": "MED", "title": f"T{pmid}",
         "isOpenAccess": "Y", "pmcid": f"PMC{pmid}"}
    r.update(kw)
    return r


def test_lookup_uses_ext_id_not_pmid():
    """The query field is `EXT_ID`; a `PMID:` query matches nothing."""
    c = FakeClient([_med("11985779")])
    out = lookup_pmids(c, ["11985779"])
    assert "EXT_ID:11985779" in c.queries[0]
    assert "PMID:" not in c.queries[0]
    assert out["11985779"].pmcid == "PMC11985779"
    assert out["11985779"].is_open_access is True


def test_a_resolved_paper_carries_its_open_access_facts():
    c = FakeClient([_med("1"), _med("2", isOpenAccess="N", pmcid=None)])
    out = lookup_pmids(c, ["1", "2"], min_resolution=0.0)
    assert out["1"].is_open_access and out["1"].pmcid
    assert not out["2"].is_open_access and not out["2"].pmcid
    # Both were retrieved, so both are facts rather than assumptions.
    assert all(m.metadata_source == "europepmc" for m in out.values())


def test_an_unresolved_pmid_is_absent_rather_than_closed_access():
    """It must not come back as a record claiming `is_open_access=False`: that
    claim would be made on no evidence."""
    c = FakeClient([_med("1")])
    out = lookup_pmids(c, ["1", "2"], min_resolution=0.0)
    assert set(out) == {"1"}


def test_a_pmc_keyed_duplicate_does_not_displace_the_med_record():
    """`EXT_ID` matches PMC-sourced records too, which can come back
    `source=PMC, pmid=null` and would key a candidate under the wrong id."""
    pmc_only = {"id": "PMC999", "pmid": None, "source": "PMC", "title": "dup",
                "isOpenAccess": "N", "pmcid": "PMC999"}
    c = FakeClient([pmc_only, _med("999")])
    out = lookup_pmids(c, ["999", "PMC999"], min_resolution=0.0)
    assert set(out) == {"999"}
    assert out["999"].source == "europepmc"


def test_a_pmc_record_carrying_the_pmid_never_displaces_pubmed_s(caplog):
    """A PMC-sourced duplicate with the PMID but without PubMed's publication types and correction links,
    arriving first, would otherwise read a retracted paper as not retracted."""
    sparse = {"id": "PMC7", "pmid": "7", "source": "PMC", "title": "dup", "isOpenAccess": "Y", "pmcid": "PMC7"}
    med = _med("7", pubTypeList={"pubType": ["Retracted Publication"]})
    for order in ([sparse, med], [med, sparse]):
        out = lookup_pmids(FakeClient(order), ["7"])
        assert out["7"].extra["pubType"] == ["Retracted Publication"], order
    assert "resolved only" not in caplog.text, "two records of one paper are one paper resolved"


def test_a_low_resolution_chunk_warns(caplog):
    """A lookup that resolves little of its input is loud only if something
    compares what was asked for against what came back."""
    c = FakeClient([_med("1")])
    with caplog.at_level("WARNING"):
        lookup_pmids(c, ["1", "2", "3", "4"])
    assert any("resolved only 1 of 4" in r.getMessage() for r in caplog.records)


def test_chunks_are_batched_and_every_pmid_is_asked_for():
    ids = [str(i) for i in range(1, 121)]
    c = FakeClient([_med(i) for i in ids])
    out = lookup_pmids(c, ids, chunk=50)
    assert len(c.queries) == 3
    assert set(out) == set(ids)


def test_fabricated_metadata_is_marked():
    """The CLI's fallback builds this when a lookup misses; the flag is what
    stops the ledger calling it closed access."""
    m = PaperMeta(pmid="1", pmcid=None, doi=None, title="T", journal=None, pub_year=None,
                  first_pub_date=None, is_open_access=False, abstract=None,
                  source="pubtator", metadata_source="pubtator_only")
    assert m.metadata_source != "europepmc"


def test_to_meta_keeps_per_author_affiliations():
    """Synthetic strings: no real affiliation is ever a fixture."""
    from col4a1a2.sources.europepmc import _to_meta

    r = _med("9", affiliation="Dept A, Univ X, Testland.", authorList={"author": [
        {"lastName": "A", "authorAffiliationDetailsList": {"authorAffiliation": [
            {"affiliation": "Dept A, Univ X, Testland."}, {"affiliation": "Inst B, Testland."}]}},
        {"lastName": "B"},
        {"lastName": "C", "authorAffiliationDetailsList": {"authorAffiliation": [{"affiliation": ""}]}},
    ]})
    m = _to_meta(r)
    assert m.author_affiliations == [["Dept A, Univ X, Testland.", "Inst B, Testland."], [], []]
    assert m.affiliation == m.author_affiliations[0][0]
    assert _to_meta(_med("8")).author_affiliations == []


def _links(*pairs):
    return {"fullTextUrl": [{"site": s, "availabilityCode": a, "documentStyle": "pdf"} for s, a in pairs]}


def test_full_text_links_are_keyed_by_pmid_and_a_miss_is_absent():
    from col4a1a2.sources.europepmc import full_text_links

    client = FakeClient([
        {"id": "1", "pmid": "1", "fullTextUrlList": _links(("DOI", "S"), ("Unpaywall", "OA"))},
        {"id": "2", "pmid": "2"},
        {"id": "PMC9", "pmid": None, "fullTextUrlList": _links(("Europe_PMC", "OA"))},
    ])
    got = full_text_links(client, ["1", "2", "3"])
    assert set(got) == {"1", "2"}, "a paper Europe PMC does not return is absent, never filled in"
    assert got["1"] == [{"site": "DOI", "availability": "S"}, {"site": "Unpaywall", "availability": "OA"}]
    assert got["2"] == []
    assert client.queries == ["EXT_ID:1 OR EXT_ID:2 OR EXT_ID:3"]
