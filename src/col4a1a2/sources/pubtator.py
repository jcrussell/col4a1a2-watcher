"""PubTator 3 API: entity-aware search and BioC annotations."""

from __future__ import annotations

import logging
import re

from col4a1a2.http import PoliteClient
from col4a1a2.patterns import (
    SNIPPET_ANNOTATION,
    SNIPPET_CARRIER,
    SNIPPET_ELSEWHERE,
    SNIPPET_MENTION,
    SNIPPET_TMVAR,
)

log = logging.getLogger("col4a1a2")

BASE = "https://www.ncbi.nlm.nih.gov/research/pubtator3-api"

ANNOTATION_TYPES = {"Gene", "Variant", "Mutation", "Disease", "Species"}


def search(
    client: PoliteClient,
    text: str,
    *,
    page_size: int = 100,
    max_results: int | None = None,
    ttl: float | None = 7 * 86400,
) -> list[dict]:
    out: list[dict] = []
    page = 1
    while True:
        resp = client.get(
            f"{BASE}/search/",
            # `size`, not `page_size`: measured 2026-11-04, the API ignores
            # `page_size` and serves 10 per page, ten times the requests.
            params={"text": text, "size": str(page_size), "page": str(page)},
            ttl=ttl,
        )
        data = resp.require_ok("PubTator search").json()
        results = data.get("results", [])
        out.extend(results)
        if max_results is not None and len(out) >= max_results:
            return out[:max_results]
        total_pages = int(data.get("total_pages", 1))
        if not results or page >= total_pages:
            return out
        page += 1


def export_biocjson(client: PoliteClient, pmids: list[str], chunk: int = 100) -> dict[str, dict]:
    """Return {pmid: BioC document} for the given PMIDs.

    A failed chunk is skipped so one bad response cannot abort a fetch, but it
    is logged, and the caller records requested against resolved in the
    manifest: a chunk dropped silently would cost up to 100 papers their
    PubTator triage signals with nothing to show for it.
    """
    docs: dict[str, dict] = {}
    for i in range(0, len(pmids), chunk):
        batch = pmids[i : i + chunk]
        resp = client.get(
            f"{BASE}/publications/export/biocjson",
            params={"pmids": ",".join(batch)},
            ttl=None,
        )
        if not resp.ok:
            log.warning("PubTator export failed for %d PMIDs (HTTP %d); their annotations are missing",
                        len(batch), resp.status)
            continue
        data = resp.json()
        items = data.get("PubTator3", data) if isinstance(data, dict) else data
        for doc in items:
            pmid = str(doc.get("pmid") or doc.get("id") or "")
            if pmid:
                docs[pmid] = doc
    return docs


def annotations(doc: dict) -> list[dict]:
    """Flatten a BioC document to unique (type, text, identifier) mentions."""
    seen: set[tuple] = set()
    out: list[dict] = []
    for passage in doc.get("passages", []):
        for a in passage.get("annotations", []):
            infons = a.get("infons", {})
            t = infons.get("type")
            if t not in ANNOTATION_TYPES:
                continue
            key = (t, a.get("text"), infons.get("identifier"))
            if key in seen:
                continue
            seen.add(key)
            out.append({"type": t, "text": a.get("text"), "identifier": infons.get("identifier")})
    return out


VARIANT_TYPES = {"Variant", "Mutation", "ProteinMutation", "DNAMutation"}


def gene_linked_variants(doc: dict, gene_ids: set[str] | set[int]) -> list[dict]:
    """Variant mentions that PubTator normalised to one of `gene_ids`.

    PubTator's tmVar annotations carry `CorrespondingGene`, surfaced as the
    `gene_ids` infon. A variant mention tied to COL4A1 (1282) or COL4A2 (1284)
    is near-proof that the paper discusses a variant *in* that gene, rather
    than merely mentioning the gene somewhere. Measured on a 20-paper
    snapshot: precision 1.00, recall 0.20 (PubTator usually annotates the
    title/abstract only), so this is a promoter, never a gate.
    """
    want = {str(g) for g in gene_ids}
    out: list[dict] = []
    seen: set[tuple] = set()
    for passage in doc.get("passages", []):
        for a in passage.get("annotations", []):
            inf = a.get("infons", {})
            if inf.get("type") not in VARIANT_TYPES:
                continue
            ids = inf.get("gene_ids") or ([inf["gene_id"]] if inf.get("gene_id") else [])
            if not {str(g) for g in ids} & want:
                continue
            key = (a.get("text"), inf.get("hgvs"))
            if key in seen:
                continue
            seen.add(key)
            out.append({"text": a.get("text"), "hgvs": inf.get("hgvs"),
                        "gene_id": str(inf.get("gene_id") or ""), "rsid": inf.get("rsid")})
    return out


def snippet_carrier(snippets: list[str], gene_ids: set[str] | set[int]) -> bool:
    """Does a search snippet show a person carrying a COL4A1/COL4A2 variant?

    Either a variant tmVar tied to one of `gene_ids` in a human, written as
    HGVS rather than an rs number; or a sentence that annotates the gene, talks
    about patients or carriers, and is not about expression, association,
    animals, tumours or the Alport genes.

    Measured on the 2,797 papers triage had rejected: it flags 71, among them
    15 of the 20 verified false negatives (11 of the 13 with an explicit
    carrier). The 20 are cohort and diagnostic screens built around another
    gene, whose abstracts never name ours, so no abstract-level rule could.
    """
    want = {str(g) for g in gene_ids}
    gene = re.compile(r"@GENE_(" + "|".join(sorted(want)) + r")\b") if want else None
    for t in snippets:
        for m in SNIPPET_TMVAR.finditer(t):
            fields = dict(kv.split(":", 1) for kv in m.group(1).split(";") if ":" in kv)
            if (fields.get("CorrespondingGene") in want and fields.get("CorrespondingSpecies", "9606") == "9606"
                    and "HGVS" in fields):
                return True
        if gene is None or not gene.search(t):
            continue
        # Two readings of one sentence. The carrier words are looked for in the
        # sentence's own prose, as the rule was measured. The exclusions are
        # also looked for in what PubTator annotated: stripped with its tags,
        # "@@@COL4A3@@@", "@@@rs123@@@" and "@@@mice@@@" could never exclude.
        prose = SNIPPET_ANNOTATION.sub("", t)
        mentioned = SNIPPET_ANNOTATION.sub("", SNIPPET_MENTION.sub(r" \1 ", t))
        if SNIPPET_CARRIER.search(prose) and not SNIPPET_ELSEWHERE.search(mentioned):
            return True
    return False

