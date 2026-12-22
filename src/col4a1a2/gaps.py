"""Published papers that ClinVar's record of a variant does not know about.

A laboratory classifying a variant cites what it found. Case reports of
COL4A1 and COL4A2 are spread over many journals, so a paper reporting a
variant is often missing from ClinVar's record of it, and some submissions
say outright that the variant is not in the literature. This sets each
evidence record beside ClinVar's record of the same variant and says whether
ClinVar knows the paper (`schemas.ClinvarLink`).

- Matching is per record, on the record's own coding change, not per
  variants-table row: a row can group two nucleotide changes with one protein
  change, and a paper on one says nothing about ClinVar's record of the other.
- ClinVar knows a paper if it links the PMID or the PMCID, or a submission's
  comment names it, by PMID or by first author and year.
- A citation is not a report. Submissions cite the classification guidelines,
  papers on collagen in general and papers on other variants of the gene, so
  the papers ClinVar knows are sorted by our own reading of them: one with an
  extracted record of this variant, in any extraction we hold, reports it; one
  read in full without such a record, or that triage's model judged to report
  no carriers, is taken not to, unless a submission says it does; any other is
  unchecked, and said to be. Our reading misses variants, so the site says
  what we found and never that a paper reports nothing.
- "Not reported" has a scope. Most submissions mean not reported in people
  with a related condition, and some not published as pathogenic or benign
  (`scope`), which a paper calling the variant uncertain does not contradict.
- A gap is a missing citation. It is not evidence for or against the variant,
  and nothing here derives a classification.
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

from col4a1a2 import clinvar
from col4a1a2.extract.rows import identity_unsettled, is_somatic
from col4a1a2.patterns import CLINVAR_AS_PATHOGENIC, CLINVAR_IN_PEOPLE


def scope(sentence: str) -> str:
    """What a submission says it did not find (`schemas.ClinvarStatement.scope`)."""
    if CLINVAR_AS_PATHOGENIC.search(sentence):
        return "as_pathogenic"
    return "patients" if CLINVAR_IN_PEOPLE.search(sentence) else "literature"


def _plain(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().casefold()


def _named(e: dict, named: set[str]) -> bool:
    """A comment names the record's paper by first author and year. A year either side counts: online and print
    dates differ, and a wrong match only hides a gap."""
    # "van der Knaap MS, et al. Journal. 2006. ...": the surname is what precedes the initials.
    first = re.match(r"(.+?)\s+[A-Z]{1,4}(?:,|\.)", e["citation"] or "")
    if not first or not (e["year"] or "").isdigit():
        return False
    years = {str(int(e["year"]) + d) for d in (-1, 0, 1)}
    return any(_plain(n.rsplit(" ", 1)[0]) == _plain(first.group(1)) and n.rsplit(" ", 1)[1] in years for n in named)


def _matcher(rows: list[dict]):
    """How a record matches ClinVar, on its own keys: `clinvar.match`, each distinct key asked once."""
    current = clinvar.fold(rows)
    seen: dict[tuple, tuple[str, list[dict]]] = {}

    def match(e: dict) -> tuple[str, list[dict]]:
        coding = [e["variant_key"]] if e["key_level"] == "coding" else []
        ident = e["protein_key"] or e["variant_key"]
        if not ident:
            return "", []
        key = (e["gene"], ident, *coding, e["grch38"])
        if key not in seen:
            seen[key] = clinvar.match(
                {"gene": e["gene"], "variant_id": ident, "coding_keys": coding,
                 "grouped_by": "protein" if e["protein_key"] else "coding",
                 "grch38": [e["grch38"]] if e["grch38"] else []}, current)
        return seen[key]
    return match


def _link(e: dict, how: str, hits: list[dict], papers: dict[str, dict], reports: dict[str, set[str]]) -> dict:
    subs = [s for r in hits for s in r.get("submissions") or []]
    cites = {c for r in hits for c in r.get("citations") or []}
    read = all(r.get("citations") is not None and r.get("submissions") is not None for r in hits)
    pmids = {c.removeprefix("PMID:") for c in cites if c.startswith("PMID:")} | {p for s in subs for p in s["pmids"]}
    knows = (e["pmid"] in pmids or bool(e["pmcid"]) and e["pmcid"] in cites
             or _named(e, {n for s in subs for n in s["named"]}))
    ids = {r["variation_id"] for r in hits}
    reporting = {p for p in pmids if reports[p] & ids}
    unchecked = {p for p in pmids - reporting if (q := papers.get(p) or {}).get("read") != "full"
                 and q.get("likely") is not False}
    # Our reading ruled these out and a submission says otherwise: neither is taken over the other.
    unchecked |= {p for s in subs for p in s.get("observed") or []} - reporting
    out = (papers.get(e["pmid"]) or {}).get("published") or ""
    # A statement about another nucleotide change, or about inherited variants, is not one this paper bears on.
    comparable = how != "protein" and not is_somatic(e)
    # ClinVar flags a submission it finds wanting; its statement is not held up as anyone's.
    said = {(s["submitter"], s["evaluated"], s["scv"], s["unreported"], r["variation_id"]) for r in hits
            for s in r.get("submissions") or [] if s["unreported"] and "flagged" not in s["review_status"]}
    return {**clinvar.matched(how, hits),
            "knows_paper": knows if read else None,
            "reporting_papers": len(reporting) if read else None,
            "unchecked_papers": len(unchecked) if read else None,
            "submissions": sorted(({"variation_id": r["variation_id"]}
                                   | {k: s[k] for k in ("scv", "submitter", "classification", "evaluated")}
                                   for r in hits for s in r.get("submissions") or []),
                                  key=lambda s: (s["evaluated"], s["submitter"], s["scv"]), reverse=True),
            "unreported": [{"scv": scv, "variation_id": vid, "submitter": lab, "evaluated": when, "sentence": text,
                            "scope": scope(text),
                            "paper_was_out": out < when if comparable and out and when else None}
                           for lab, when, scv, text, vid in sorted(said)]}


def annotate(evidence: list[dict], rows: list[dict], papers: dict[str, dict], records: list[dict]) -> None:
    """Set `clinvar` on each evidence record, in place: ClinVar's record of its variant, or None.

    `papers` says of each PMID when it was `published`, how it was `read` ("full" or less; absent if never) and
    whether triage's model thought it `likely` to report carriers. `records` is every extracted record's PMID and
    variant keys, current or earlier, held back or not: what a cited paper turned out to report.
    """
    match = _matcher(rows)
    reports: dict[str, set[str]] = defaultdict(set)
    for r in records:
        reports[r["pmid"]] |= {h["variation_id"] for h in match(r)[1]}
    for e in evidence:
        # A record whose variant or carrier is in doubt bears on no other record of that variant.
        how, hits = ("", []) if identity_unsettled(e) else match(e)
        e["clinvar"] = _link(e, how, hits, papers, reports) if hits else None
