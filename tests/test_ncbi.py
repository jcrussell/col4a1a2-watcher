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


def test_an_article_cut_from_a_batch_reads_as_the_single_lookup_would():
    """The body scan stores each article of a batch under the single-article request, and `_full_text`
    then reads that, so a promoted paper's text must not depend on which request fetched it."""
    from col4a1a2.sources import ncbi
    from col4a1a2.sources.fulltext import jats_to_text

    art = ('<article article-type="research-article"><front><article-meta>'
           '<article-id pub-id-type="pmcid">PMC7</article-id><title-group><article-title>A COL4A1 family'
           '</article-title></title-group><abstract><p>We report c.2263G&gt;A.</p></abstract></article-meta>'
           '</front><body><sec><title>Results</title><p>The proband carried p.Gly755Arg '
           '(<xref ref-type="fig" rid="f1">Fig. 1</xref>).</p>'
           '<table-wrap id="t1"><label>Table 1</label><table><tr><td>c.2263G&gt;A</td><td>de novo</td></tr>'
           '</table></table-wrap><fig id="f1"><label>Figure 1</label><caption><p>Pedigree.</p></caption>'
           '<graphic xlink:href="f1.jpg"/></fig></sec></body></article>')
    root = ('<pmc-articleset xmlns:xlink="http://www.w3.org/1999/xlink" '
            'xmlns:mml="http://www.w3.org/1998/Math/MathML">{}</pmc-articleset>')

    class Batch(_Client):
        def request(self, method, url, *, params, cacheable):
            from col4a1a2.http import Response

            return Response(url, 200, {}, root.format(art + _art(8)).encode(), False, 0.0)
    out = ncbi.pmc_full_texts(Batch(missing=()), ["PMC7", "PMC8"], "x@example.org")
    single = jats_to_text(root.format(art).encode())
    cut = jats_to_text(out["PMC7"])
    assert cut == single and "p.Gly755Arg" in cut.body and "de novo" in cut.body


def test_cached_front_matter_does_not_stand_in_for_a_full_text(monkeypatch):
    """A withheld article the body scan cached (front matter, no <body>) leaves Europe PMC to be asked."""
    from col4a1a2 import cli
    from col4a1a2.sources import europepmc, ncbi

    front = b"<article><front><article-meta/></front></article>"
    full = b"<article><front/><body><p>Text.</p></body></article>"
    monkeypatch.setattr(ncbi, "pmc_full_text_xml", lambda c, p, e, cached_only=False: front)
    monkeypatch.setattr(europepmc, "full_text_xml", lambda c, p, cached_only=False: None if cached_only else full)
    assert cli._full_text(None, "PMC7", "x@example.org") == (full, "europepmc", [])
    monkeypatch.setattr(ncbi, "pmc_full_text_xml", lambda c, p, e, cached_only=False: full)
    assert cli._full_text(None, "PMC7", "x@example.org") == (full, "ncbi", []), "a cached body is read from disk"
