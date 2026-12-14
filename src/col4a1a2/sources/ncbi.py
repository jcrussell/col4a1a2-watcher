"""NCBI E-utilities: fallback full text from PubMed Central."""

from __future__ import annotations

import logging

from col4a1a2.http import PoliteClient

log = logging.getLogger("col4a1a2")

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


def _single_params(pmcid: str, email: str) -> dict[str, str]:
    return {"db": "pmc", "id": pmcid.replace("PMC", ""), "rettype": "xml", "tool": "col4a1a2-watcher", "email": email}


def pmc_full_text_xml(client: PoliteClient, pmcid: str, email: str, *, cached_only: bool = False) -> bytes | None:
    """One PMC article's JATS, or None. With `cached_only`, only an answer
    already on disk, and never a request."""
    params = _single_params(pmcid, email)
    url = f"{EUTILS}/efetch.fcgi"
    resp = client.peek(url, params=params) if cached_only else client.get(url, params=params, ttl=None)
    if resp is None:
        return None
    if resp.ok and b"<article" in resp.body:
        return resp.body
    return None


# Articles per efetch request for the body scan. NCBI asks for batched
# requests over many single ones; 20 keeps a response near 5 MB.
EFETCH_CHUNK = 20


def pmc_full_texts(client: PoliteClient, pmcids: list[str], email: str, *,
                   chunk: int = EFETCH_CHUNK) -> dict[str, bytes]:
    """JATS XML for many PMCIDs, one efetch per `chunk`, as {pmcid: one <article>}.

    Each article is cached on its own, under the request that would fetch it
    alone (`pmc_full_text_xml`), and the batch response is not cached at all.
    Caching the batch keyed the answer on its members, so one new PMCID
    shifted every later chunk and a monthly run fetched the whole scan again;
    and a single lookup of a scanned paper missed it. Articles already on
    disk are not asked for again. An error answered with HTTP 200 (NCBI's
    `<eFetchResult><ERROR>` under load) parses to no article and, uncached, is
    asked again next run.

    A PMCID missing from the result had no article in the response; a
    publisher that withholds the text still returns front matter, whose empty
    body the caller sees. A chunk that keeps failing is logged and skipped,
    so the caller's requested-against-resolved count shows the loss.
    """
    from lxml import etree

    from col4a1a2.http import TooManyFailures
    from col4a1a2.sources.fulltext import _parse

    url = f"{EUTILS}/efetch.fcgi"
    out: dict[str, bytes] = {}
    for p in pmcids:
        cached = pmc_full_text_xml(client, p, email, cached_only=True)
        if cached is not None:
            out[p] = cached
    todo = [p for p in pmcids if p not in out]
    for i in range(0, len(todo), chunk):
        ids = [p.replace("PMC", "") for p in todo[i:i + chunk]]
        try:
            resp = client.request("GET", url, cacheable=False,
                                  params={"db": "pmc", "id": ",".join(ids), "rettype": "xml",
                                          "tool": "col4a1a2-watcher", "email": email})
        except TooManyFailures as e:
            log.warning("efetch of %d PMC articles kept failing (%s)", len(ids), e)
            continue
        root = _parse(resp.body) if resp.ok and resp.body.strip() else None
        if root is None:
            continue
        articles = [root] if etree.QName(root).localname == "article" else root.findall(".//article")
        for art in articles:
            pid = art.xpath("string(.//article-meta/article-id[@pub-id-type='pmcid'])").strip()
            if not pid:
                continue
            pid = pid if pid.startswith("PMC") else f"PMC{pid}"
            out[pid] = etree.tostring(art)
            client.store(url, out[pid], params=_single_params(pid, email), source_url=resp.url)
    return out
