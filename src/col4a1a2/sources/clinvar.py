"""ClinVar through E-utilities: the papers its records cite."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from col4a1a2.http import PoliteClient
from col4a1a2.sources.ncbi import EUTILS

log = logging.getLogger("col4a1a2")

# ClinVar's citations change slowly, so a month-old answer is as good as a new one.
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


# ---------------------------------------------------------------- bulk classifications
#
# The weekly bulk file, not per-variant queries (docs/sources.md). One file of
# every ClinVar variant, about 450 MB compressed; the rows for our genes are a
# few thousand. Public domain, as NCBI's databases are.

VARIANT_SUMMARY = "https://ftp.ncbi.nlm.nih.gov/pub/clinvar/tab_delimited/variant_summary.txt.gz"
SUMMARY_MAX_BYTES = 1 << 30
SUMMARY_DEADLINE_S = 3600.0
# What a whole bulk file holds, so a truncated or changed one is refused: about 9 million rows, and
# thousands for each of our genes.
MIN_ROWS_READ = 1_000_000
MIN_ROWS_PER_GENE = 100
# Below this share of the variants table matching ClinVar, the join is suspect (asked of at least
# MATCH_CHECK_MIN rows, so a small test table does not warn).
MIN_MATCHED_SHARE = 0.2
MATCH_CHECK_MIN = 50

# ClinVar's review status as the star rating its site shows.
STARS = {
    "practice guideline": 4,
    "reviewed by expert panel": 3,
    "criteria provided, multiple submitters, no conflicts": 2,
    "criteria provided, conflicting classifications": 1,
    "criteria provided, conflicting interpretations": 1,
    "criteria provided, single submitter": 1,
}

# Symbols ClinVar lists beside a gene for an element overlapping it, not a second gene: an antisense
# transcript (COL4A2-AS1) or an unnamed locus (LOC126861856). A variant of COL4A2 inside COL4A2-AS2 is
# filed "COL4A2;COL4A2-AS2", and is a variant of COL4A2.
_OVERLAPPING = re.compile(r"-AS\d*$|^LOC\d+$")
_NAME_C = re.compile(r"^(N[MR]_\d+(?:\.\d+)?)\([^)]*\):(c\.[^ ]+)")
_NAME_P = re.compile(r"\((p\.[^)]+)\)\s*$")


def _release(headers: dict) -> str:
    """The release a response's Last-Modified names, YYYY-MM-DD."""
    from email.utils import parsedate_to_datetime

    lm = next((v for k, v in headers.items() if k.lower() == "last-modified"), None)
    if not lm:
        raise RuntimeError("ClinVar variant_summary answered without Last-Modified")
    return parsedate_to_datetime(lm).date().isoformat()


def summary_release(client: PoliteClient) -> str:
    """The date the bulk file was last written, YYYY-MM-DD, from a HEAD request.

    The file carries no date of its own; its Last-Modified names the release
    and so the directory it is stored under.
    """
    return _release(client.request("HEAD", VARIANT_SUMMARY, cacheable=False)
                    .require_ok("ClinVar variant_summary HEAD").headers)


def fetch_variant_summary(client: PoliteClient, root: Path) -> tuple[Path, str, bool]:
    """The bulk file for the current release under `root/<release>/`, fetching it once.

    Returns (path, release, fetched). A release already on disk is never
    downloaded again: like a snapshot, the directory is immutable.
    """
    release = summary_release(client)
    dest = root / release / "variant_summary.txt.gz"
    if dest.is_file():
        return dest, release, False
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = client.download(VARIANT_SUMMARY, max_bytes=SUMMARY_MAX_BYTES, deadline_s=SUMMARY_DEADLINE_S, dest=dest)
    if not r.ok:
        raise RuntimeError(f"ClinVar variant_summary: HTTP {r.status}")
    # The release comes from the HEAD so a release on disk costs no download; the body must be that
    # release, or a file NCBI replaced in between would sit in the old release's directory for good.
    if (got := _release(r.headers)) != release:
        dest.unlink()
        raise RuntimeError(f"ClinVar variant_summary changed during the download ({release} -> {got}); run again")
    return dest, release, True


def gene_of(symbols: str, genes: tuple[str, ...]) -> str | None:
    """The one gene of `genes` a GeneSymbol cell names, setting aside overlapping elements (`_OVERLAPPING`);
    None if it names none of them, or more than one gene."""
    names = [s for s in symbols.split(";") if s and not _OVERLAPPING.search(s)]
    return names[0] if len(names) == 1 and names[0] in genes else None


def gene_rows(path: Path, genes: tuple[str, ...], release: str) -> tuple[list[dict], int]:
    """ClinVar's GRCh38 rows for `genes`, one per variation, and the rows read.

    A row naming several genes ("COL4A1;COL4A2", or a deletion spanning both)
    is kept for neither: it describes a region, not a variant of one gene. An
    antisense transcript or unnamed locus listed beside one gene is not a
    second gene (`gene_of`). Columns are found by header name, since NCBI adds
    columns over time.
    """
    import csv
    import gzip

    out: dict[str, dict] = {}
    repeated: set[str] = set()
    n = 0
    with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
        reader = csv.reader(f, delimiter="\t")
        header = [h.lstrip("#") for h in next(reader)]
        col = {h: i for i, h in enumerate(header)}
        need = ("VariationID", "AlleleID", "GeneSymbol", "Name", "Type", "ClinicalSignificance", "ReviewStatus",
                "NumberSubmitters", "LastEvaluated", "Assembly", "Chromosome", "PositionVCF",
                "ReferenceAlleleVCF", "AlternateAlleleVCF")
        missing = [h for h in need if h not in col]
        if missing:
            raise RuntimeError(f"ClinVar variant_summary lacks columns {missing}; the format has changed")
        for row in reader:
            n += 1
            if row[col["Assembly"]] != "GRCh38" or not (gene := gene_of(row[col["GeneSymbol"]], genes)):
                continue
            name = row[col["Name"]]
            mc, mp = _NAME_C.match(name), _NAME_P.search(name)
            review = row[col["ReviewStatus"]]
            pos, ref, alt = (row[col[h]] for h in ("PositionVCF", "ReferenceAlleleVCF", "AlternateAlleleVCF"))
            vid = row[col["VariationID"]]
            if vid in out:
                repeated.add(vid)
            out[vid] = {
                "clinvar_release": release, "variation_id": vid, "allele_id": row[col["AlleleID"]],
                "gene": gene, "name": name, "variant_type": row[col["Type"]],
                "classification": row[col["ClinicalSignificance"]], "review_status": review,
                "stars": STARS.get(review, 0),
                "n_submitters": int(row[col["NumberSubmitters"]] or 0),
                "last_evaluated": "" if row[col["LastEvaluated"]] in ("-", "") else row[col["LastEvaluated"]],
                "grch38": (f"{row[col['Chromosome']]}:{pos}:{ref}/{alt}"
                           if pos.isdigit() and ref not in ("", "na") and alt not in ("", "na") else ""),
                "hgvs_c": f"{mc.group(1)}:{mc.group(2)}" if mc else "",
                "hgvs_p": mp.group(1) if mp else "",
                "present": True,
            }
    if repeated:
        # One GRCh38 row per variation is the file's shape; the last row read is kept, and said so.
        log.warning("ClinVar %s: %d variations have more than one GRCh38 row, the last kept: %s",
                    release, len(repeated), ", ".join(sorted(repeated, key=int)[:10]))
    return [out[k] for k in sorted(out, key=int)], n
