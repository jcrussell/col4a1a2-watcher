"""Supplementary files and figure images from the PMC Article Datasets on AWS.

    https://pmc-oa-opendata.s3.amazonaws.com/README.txt

NLM publishes every PMC article version it may share for text mining under a
prefix named for it (`PMC10009416.1/`), holding the JATS XML, a plain-text
rendering, a JSON record and, where the license allows, the PDF, figure images
and supplementary data files. It is the replacement for the PMC OA web
service (`oa.fcgi`, now 404), and it is more reliable than Europe PMC's supplement bundle,
which fails for about one paper in five.

The first source for supplements and figure images, ahead of that bundle
(`supplements.fetch_bundle`); never for the article text, which Europe PMC and
NCBI efetch already serve. Terms: NLM
is acknowledged as the source (`docs/sources.md`); nothing fetched here is
redistributed, so the clause on redistribution does not arise.

One listing request per paper finds the newest version and its files, with
their sizes, so an oversized file is never requested.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET

from col4a1a2.http import DownloadTimeout, PoliteClient, ResponseTooLarge, TooManyFailures

log = logging.getLogger("col4a1a2")

BASE = "https://pmc-oa-opendata.s3.amazonaws.com"
_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
# A listing changes when a publisher deposits a new version, so it is cached
# like any other metadata call rather than forever. Only a listing that parsed
# is cached: a refusal or an unreadable answer is a failure to ask, asked again
# next run rather than replayed for a month.
LISTING_TTL_S = 30 * 86400
_PMCID = re.compile(r"^PMC\d+$")


# Listing pages followed at most: S3 returns 1,000 keys a page, in byte order,
# so PMC1.10/ sorts before PMC1.2/ and a cut listing can miss the newest version.
MAX_LISTING_PAGES = 10


class ListingUnreadable(RuntimeError):
    """A listing answered 200 with a body that is not S3's XML."""


class ListingRefused(RuntimeError):
    """A listing answered with an error status: a failure to ask, never evidence that PMC holds nothing.

    S3 answers a prefix with no objects with 200 and an empty listing, so only
    an empty 200 means absent.
    """

    def __init__(self, pmcid: str, status: int):
        super().__init__(f"{pmcid}: listing HTTP {status}")
        self.status = status


def listing(client: PoliteClient, pmcid: str) -> list[tuple[str, int]]:
    """Every object of the newest version of `pmcid`, as (key, size); empty if PMC holds none.

    Raises `ListingRefused` for an error status, so a refusal is never recorded as an absence.
    """
    if not _PMCID.match(pmcid):
        raise ValueError(f"not a PMCID: {pmcid!r}")
    objs: dict[int, list[tuple[str, int]]] = {}
    token = ""
    for _page in range(MAX_LISTING_PAGES):
        # The trailing dot keeps PMC123 from matching PMC1234's objects.
        params = {"list-type": "2", "prefix": f"{pmcid}."} | ({"continuation-token": token} if token else {})
        resp = client.peek(f"{BASE}/", params=params, ttl=LISTING_TTL_S)
        fresh = resp is None
        if fresh:
            resp = client.get(f"{BASE}/", params=params, cacheable=False)
        if not resp.ok:
            raise ListingRefused(pmcid, resp.status)
        try:
            root = ET.fromstring(resp.body)
        except ET.ParseError as e:
            raise ListingUnreadable(f"{pmcid}: {e}") from e
        if fresh:
            client.store(f"{BASE}/", resp.body, params=params, source_url=resp.url)
        for c in root.iter(f"{_NS}Contents"):
            key = c.findtext(f"{_NS}Key") or ""
            prefix, _, name = key.partition("/")
            version = prefix[len(pmcid) + 1:]
            if not name or "/" in name or not version.isdigit():
                continue
            objs.setdefault(int(version), []).append((key, int(c.findtext(f"{_NS}Size") or 0)))
        token = root.findtext(f"{_NS}NextContinuationToken") or ""
        if root.findtext(f"{_NS}IsTruncated") != "true" or not token:
            break
    else:
        log.warning("%s: PMC S3 listing still truncated after %d pages; what came back is used",
                    pmcid, MAX_LISTING_PAGES)
    return objs[max(objs)] if objs else []


def media(objects: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """The supplementary files and figure images: everything but the article's own renderings."""
    out = []
    for key, size in objects:
        prefix, _, name = key.partition("/")
        if name.startswith(prefix + "."):  # PMC123.1.xml / .txt / .json / .pdf: the article itself
            continue
        out.append((key, size))
    return out


def download(client: PoliteClient, key: str, *, max_bytes: int, deadline_s: float) -> tuple[bytes | None, str]:
    """One object's bytes, or None and why not. Never raises for an unusable file."""
    try:
        resp = client.download(f"{BASE}/{key}", max_bytes=max_bytes, deadline_s=deadline_s)
    except ResponseTooLarge as e:
        return None, f"too large: {e}"
    except DownloadTimeout as e:
        return None, f"download stalled: {e}"
    except TooManyFailures as e:
        return None, f"fetch failed: {e}"
    if not resp.ok:
        return None, f"HTTP {resp.status}"
    return resp.body, ""
