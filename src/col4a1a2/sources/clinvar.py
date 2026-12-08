"""ClinVar through E-utilities: the papers its records cite."""

from __future__ import annotations

import logging

from col4a1a2.http import PoliteClient
from col4a1a2.sources.ncbi import EUTILS

log = logging.getLogger("col4a1a2")

# ClinVar is revised monthly, so a month-old answer is as good as a new one.
TTL_S = 30 * 86400
# Record ids per elink request. Joined with commas they return one link set for
# the union, which is all discovery needs, and keep the URL short.
ELINK_CHUNK = 200
MAX_RECORDS = 10_000


def cited_pmids(client: PoliteClient, terms: list[str] | tuple[str, ...], email: str) -> tuple[set[str], dict]:
    """PMIDs cited by the ClinVar records each term matches, and the counts.

    The counts go in the snapshot manifest: records found against PMIDs
    linked, so a search or link that quietly returns nothing is visible
    rather than reading as a quiet month.
    """
    base = {"tool": "col4a1a2-watcher", "email": email, "retmode": "json"}
    pmids: set[str] = set()
    n_records = 0
    for term in terms:
        r = client.get(f"{EUTILS}/esearch.fcgi", params={**base, "db": "clinvar", "term": term,
                                                         "retmax": str(MAX_RECORDS)}, ttl=TTL_S)
        res = r.require_ok("ClinVar search").json()["esearchresult"]
        ids = res.get("idlist", [])
        if int(res.get("count", 0)) > len(ids):
            log.warning("ClinVar %r: %s records, only %d read", term, res.get("count"), len(ids))
        n_records += len(ids)
        found: set[str] = set()
        for i in range(0, len(ids), ELINK_CHUNK):
            r = client.get(f"{EUTILS}/elink.fcgi", params={
                **base, "dbfrom": "clinvar", "db": "pubmed", "linkname": "clinvar_pubmed",
                "id": ",".join(ids[i:i + ELINK_CHUNK])}, ttl=TTL_S)
            for ls in r.require_ok("ClinVar links").json().get("linksets", []):
                for db in ls.get("linksetdbs", []):
                    found.update(str(p) for p in db.get("links", []))
        if ids and not found:
            log.warning("ClinVar %r: %d records and no cited paper; check the link name", term, len(ids))
        log.info("ClinVar %r: %d records citing %d papers", term, len(ids), len(found))
        pmids |= found
    return pmids, {"clinvar_records": n_records, "clinvar_cited_pmids": len(pmids)}
