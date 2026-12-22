"""ClinVar through E-utilities: the papers its records cite."""

from __future__ import annotations

import datetime as dt
import logging
import os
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
# The weekly bulk files, not per-variant queries (docs/sources.md): one row per
# variant, per cited paper and per laboratory's submission, for all of ClinVar.
# About 1.1 GB together; the rows for our genes are a few thousand.

TAB_DELIMITED = "https://ftp.ncbi.nlm.nih.gov/pub/clinvar/tab_delimited"
VARIANT_SUMMARY = f"{TAB_DELIMITED}/variant_summary.txt.gz"
# Read beside the summary, from the same directory: the papers ClinVar links to each variation, and what
# each laboratory submitted.
CITATIONS = "var_citations.txt"
SUBMISSIONS = "submission_summary.txt.gz"
COMPANIONS = (CITATIONS, SUBMISSIONS)
# NCBI writes the files hours apart. Further apart than this they are not one release, and it is said so.
MAX_DAYS_APART = 2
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
# Every variation is in ClinVar because somebody submitted it, so nearly all of ours must have a submission.
MIN_SUBMITTED_SHARE = 0.9
# And most cite something, if only the guidelines (77% on 2026-12-15). Far fewer means the ids no longer join, which
# would read as ClinVar citing none of our papers.
MIN_CITED_SHARE = 0.5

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


def fetch_companions(client: PoliteClient, directory: Path) -> dict[str, str]:
    """The citation and submission files beside a release's summary, each downloaded once; their dates by name.

    A file's date is kept as its modification time, so a release read again from disk still knows it.
    """
    for name in COMPANIONS:
        dest = directory / name
        if dest.is_file():
            continue
        r = client.download(f"{TAB_DELIMITED}/{name}", max_bytes=SUMMARY_MAX_BYTES, deadline_s=SUMMARY_DEADLINE_S,
                            dest=dest)
        if not r.ok:
            raise RuntimeError(f"ClinVar {name}: HTTP {r.status}")
        written = dt.datetime.fromisoformat(_release(r.headers)).replace(tzinfo=dt.UTC).timestamp()
        os.utime(dest, (written, written))
    return companion_dates(directory)


def companion_dates(directory: Path) -> dict[str, str]:
    """The date of each companion file on disk; a missing file is absent."""
    return {name: dt.datetime.fromtimestamp((directory / name).stat().st_mtime, dt.UTC).date().isoformat()
            for name in COMPANIONS if (directory / name).is_file()}


# How each source of a citation writes its id, once.
_CITED_AS = {"PubMed": "PMID:{}", "PubMedCentral": "PMC{}", "NCBIBookShelf": "{}"}


def _table(path: Path, need: tuple[str, ...]):
    """A tab-delimited ClinVar file as (columns by name, rows). Its header is the last line opening with #."""
    import csv
    import gzip

    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8", newline="") as f:
        header: list[str] = []
        # No quoting: a submitter's comment may open with a quotation mark and never close it.
        for row in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            if row and row[0].startswith("#"):
                header = [h.lstrip("#") for h in row]
                continue
            if missing := [h for h in need if h not in header]:
                raise RuntimeError(f"ClinVar {path.name} lacks columns {missing}; the format has changed")
            yield {h: row[header.index(h)] for h in need} if len(row) >= len(header) else None


def citations(path: Path, variations: set[str]) -> tuple[dict[str, list[str]], int]:
    """The papers ClinVar links to each of `variations` (`PMID:...`, `PMC...`, `NBK...`), and the rows read."""
    out: dict[str, set[str]] = {}
    n = 0
    for r in _table(path, ("VariationID", "citation_source", "citation_id")):
        n += 1
        if r and r["VariationID"] in variations:
            how = _CITED_AS.get(r["citation_source"], r["citation_source"] + ":{}")
            out.setdefault(r["VariationID"], set()).add(how.format(r["citation_id"]))
    return {k: sorted(v) for k, v in out.items()}, n


# Submitters whose text is under a copyright of their own (docs/sources.md): that they submitted is a fact and is
# kept, and none of their words are.
OWN_COPYRIGHT = ("OMIM", "GeneReviews")
# A list of PMIDs, going on past a paper named by author and year: "31857254, Kiss2019, 22914737".
_PMIDS = re.compile(r"(?:PMIDs?|PubMed(?: IDs?)?)[:\s#]*(\d{5,8}(?:\s*(?:,|;|and|&|/)\s*"
                    r"(?:[A-Z][\w’'-]*\d{4}(?:\[article\])?\s*[,;]\s*)*(?:PMIDs?:?\s*)?\d{5,8})*)", re.IGNORECASE)
_NAMED = re.compile(r"((?:(?:van|von|de|der|den|di|la|le)\s+)*[A-Z][\w'’-]+)\s+(?:et al\.?|and [A-Z][\w'’-]+),?\s*\(?(\d{4})")
# As laboratories also write them: Tan_2019, Kiss2019, (Gould 2005).
_SURNAME = r"([A-Z][^\W\d_]+(?:['’-][^\W\d_]+)*)"
_NAMED_SHORT = re.compile(rf"\b{_SURNAME}_?((?:19|20)\d\d)\b|\({_SURNAME},? ((?:19|20)\d\d)\)")
# A sentence saying this variant, not another at its residue, was seen in people.
_OBSERVED = re.compile(r"\b(?:observed|reported|identified|described|detected|found|seen|published)\b", re.IGNORECASE)
_ANOTHER = re.compile(r"\b(?:other|different|another|comparable) (?:\w+ )?(?:variant|change|substitution)", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.;])\s+(?=[A-Z])")
_BEEN = r"\b(?:not|never)\s+(?:been\s+)?(?:previously\s+)?(?:been\s+)?"
# A sentence saying the variant is not in the literature. Absence from a population database, from HGMD or from
# functional work is a different statement, and none of these match one.
_UNREPORTED = re.compile("|".join((
    _BEEN + r"(?:reported|published|described|identified)\b[^.;]{0,60}\bin the (?:[\w-]+ ){0,2}literature",
    _BEEN + r"(?:reported|published|described)\b[^.;]{0,60}\bas (?:a )?pathogenic",
    _BEEN + r"(?:reported|published|described)(?: previously)? in (?:affected )?(?:individuals|patients)\b"
            r"(?![^.;]*\bdatabases?\b)",
    _BEEN + r"(?:reported|published|described)(?: previously)? in association with",
    r"\bno occurrence of\b[^;]{0,120}\bin individuals affected",
)), re.IGNORECASE)


# Sentences that match and say something else: about the gene or a study, about one zygosity, or going on to report it.
_NOT_THE_VARIANT = re.compile(r"^(?:this|the) gene\b|\bstudies (?:have|has|were)\b|\bin the (?:homo|hemi)zygous", re.IGNORECASE)
_BUT_REPORTED = re.compile(r"^(?!.*\bno occurrence of\b).*\b(?:has|have|was|were) (?:also )?(?:been )?(?:previously )?(?:reported|published|described|"
                           r"observed)\b", re.IGNORECASE)


def unreported(comment: str) -> str:
    """The sentence of a submission's comment saying the variant is not in the literature, verbatim, or empty.

    One that also says it was reported is not one, unless the report is ClinVar's own.
    """
    return next((s.strip().rstrip(";") for s in _SENTENCE.split(comment)
                 if _UNREPORTED.search(s) and not _NOT_THE_VARIANT.search(s.strip())
                 and ("ClinVar" in s or not _BUT_REPORTED.search(s))), "")


def _pmids(text: str) -> list[str]:
    return sorted({p for m in _PMIDS.findall(text) for p in re.findall(r"\d{5,8}", m)})


def observed(comment: str) -> list[str]:
    """The PMIDs a comment names in a sentence saying the variant was seen in people."""
    return sorted({p for s in _SENTENCE.split(comment)
                   if _OBSERVED.search(s) and not _ANOTHER.search(s) and "guideline" not in s for p in _pmids(s)})


def named(comment: str) -> list[str]:
    """The papers a comment names by first author and year, as `Gould 2005`."""
    short = ((a or b, y or z) for a, y, b, z in _NAMED_SHORT.findall(comment))
    return sorted({f"{a} {y}" for a, y in [*_NAMED.findall(comment), *short]})


def _iso(date: str) -> str:
    """ClinVar's `Jun 20, 2024` as 2024-06-20; empty for none."""
    return "" if date in ("", "-") else dt.datetime.strptime(date, "%b %d, %Y").date().isoformat()


def submissions(path: Path, variations: set[str]) -> tuple[dict[str, list[dict]], int]:
    """What each laboratory submitted on each of `variations`, and the rows read.

    The comment itself is not kept: only the papers it names, by PMID and by
    author and year, and the one sentence saying the variant is unreported.
    """
    out: dict[str, list[dict]] = {}
    n = 0
    for r in _table(path, ("VariationID", "ClinicalSignificance", "DateLastEvaluated", "Description", "ReviewStatus",
                           "Submitter", "SCV")):
        n += 1
        if not r or r["VariationID"] not in variations:
            continue
        comment = r["Description"]
        out.setdefault(r["VariationID"], []).append({
            "scv": r["SCV"].split(".")[0], "submitter": r["Submitter"],
            "classification": r["ClinicalSignificance"], "evaluated": _iso(r["DateLastEvaluated"]),
            "review_status": r["ReviewStatus"],
            "pmids": _pmids(comment), "observed": observed(comment), "named": named(comment),
            "unreported": "" if r["Submitter"] in OWN_COPYRIGHT else unreported(comment)})
    return {k: sorted(v, key=lambda s: s["scv"]) for k, v in out.items()}, n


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
