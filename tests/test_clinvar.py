"""ClinVar discovery against a fake E-utilities host."""

import json
import logging

from col4a1a2.http import Response
from col4a1a2.sources import clinvar


class EUtils:
    def __init__(self, ids, links):
        self.ids, self.links, self.calls = ids, links, []

    def get(self, url, params=None, ttl=None):
        self.calls.append((url.rsplit("/", 1)[-1], dict(params or {})))
        if url.endswith("esearch.fcgi"):
            body = {"esearchresult": {"count": str(len(self.ids)), "idlist": self.ids}}
        else:
            asked = params["id"].split(",")
            body = {"linksets": [{"linksetdbs": [{"linkname": "clinvar_pubmed",
                                                  "links": [p for i in asked for p in self.links.get(i, [])]}]}]}
        return Response(url=url, status=200, headers={}, body=json.dumps(body).encode(),
                        from_cache=False, fetched_at=0.0)


def test_cited_papers_are_collected_in_chunks_and_counted(monkeypatch):
    monkeypatch.setattr(clinvar, "ELINK_CHUNK", 2)
    host = EUtils(["1", "2", "3"], {"1": ["100", "101"], "3": [101, "102"]})
    pmids, counts = clinvar.cited_pmids(host, ["COL4A1[gene]"], "x@example.org")
    assert pmids == {"100", "101", "102"}
    assert counts == {"clinvar_records": 3, "clinvar_cited_pmids": 3}
    assert [c for c, _ in host.calls] == ["esearch.fcgi", "elink.fcgi", "elink.fcgi"]
    assert all(p["email"] == "x@example.org" for _, p in host.calls)


def test_records_that_cite_nothing_are_reported(caplog):
    with caplog.at_level(logging.WARNING, logger="col4a1a2"):
        pmids, _ = clinvar.cited_pmids(EUtils(["1"], {}), ["COL4A2[gene]"], "x@example.org")
    assert pmids == set() and "no cited paper" in caplog.text
