"""NCBI E-utilities: full texts from PubMed Central."""


def _art(n):
    return (f"<article><front><article-meta><article-id pub-id-type='pmcid'>PMC{n}</article-id>"
            f"</article-meta></front><body><p>Body {n}.</p></body></article>")


class _Client:
    """The three calls `pmc_full_texts` makes, over a dict keyed by the single-article id."""

    def __init__(self, missing=("3",), error=False):
        self.cache, self.calls, self.missing, self.error = {}, [], set(missing), error

    def peek(self, url, *, params=None, ttl=None):
        from col4a1a2.http import Response

        body = self.cache.get(params["id"])
        return Response(url, 200, {}, body, True, 0.0) if body is not None else None

    def request(self, method, url, *, params, cacheable):
        from col4a1a2.http import Response

        assert not cacheable, "the batch answer is never cached under its members"
        self.calls.append(params["id"])
        body = ("<eFetchResult><ERROR>Unable to obtain query</ERROR></eFetchResult>" if self.error else
                "<pmc-articleset>" + "".join(_art(i) for i in params["id"].split(",") if i not in self.missing)
                + "</pmc-articleset>")
        return Response(url, 200, {}, body.encode(), False, 0.0)

    def store(self, url, body, *, params, source_url=""):
        self.cache[params["id"]] = body


def test_pmc_full_texts_splits_one_efetch_into_articles():
    from col4a1a2.sources import ncbi

    c = _Client()
    out = ncbi.pmc_full_texts(c, ["PMC1", "PMC2", "PMC3", "PMC4", "PMC5"], "x@example.org", chunk=2)
    assert c.calls == ["1,2", "3,4", "5"]
    assert sorted(out) == ["PMC1", "PMC2", "PMC4", "PMC5"], "an article missing from the response is absent"
    assert b"Body 4." in out["PMC4"] and b"Body 5." not in out["PMC4"]


def test_each_article_is_cached_alone_so_a_changed_batch_asks_only_for_the_new_ones():
    from col4a1a2.sources import ncbi

    c = _Client(missing=())
    ncbi.pmc_full_texts(c, ["PMC1", "PMC2", "PMC4"], "x@example.org", chunk=2)
    assert sorted(c.cache) == ["1", "2", "4"], "stored where a single lookup would find it"
    c.calls.clear()
    out = ncbi.pmc_full_texts(c, ["PMC1", "PMC2", "PMC3", "PMC4"], "x@example.org", chunk=2)
    assert c.calls == ["3"] and sorted(out) == ["PMC1", "PMC2", "PMC3", "PMC4"]
    assert ncbi.pmc_full_text_xml(c, "PMC3", "x@example.org", cached_only=True) == out["PMC3"]


def test_an_error_answered_with_200_is_not_cached():
    from col4a1a2.sources import ncbi

    c = _Client(error=True)
    assert ncbi.pmc_full_texts(c, ["PMC1", "PMC2"], "x@example.org") == {} and c.cache == {}
