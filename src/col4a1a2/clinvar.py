"""ClinVar's own classifications beside our variants.

`data/curated/clinvar.jsonl` holds ClinVar's GRCh38 rows for COL4A1 and
COL4A2, one per variation, appended only when a variation is new, changes, or
leaves the file (`present` false). Folded newest-first it is ClinVar as of the
latest release fetched; read in order it is the diff between fetched releases the watcher
reports. The rows are ClinVar's, public domain, and carry no classification of
ours: the release shows ClinVar's label beside the literature's counts and
never derives one.

A variant row is matched to ClinVar in order of precision, and says how:

- `coding`: one of its coding changes is a ClinVar variation's, on the same
  transcript (version aside). The same variant.
- `position`: a single-base substitution at the same GRCh38 position with the
  same alleles, forward strand. The same variant, for records keyed from
  coordinates or a coding change on another version.
- `protein`: only for a variant grouped on a protein change with no coding
  change of its own; every ClinVar variation with that protein change. The same
  consequence, possibly a different nucleotide change, and said so.
"""

from __future__ import annotations

import datetime as dt

from col4a1a2.normalize import reference_keys
from col4a1a2.patterns import GRCH38_SNV

# The fields whose change makes a new row: what ClinVar says, not when it said it.
TRACKED = ("gene", "name", "variant_type", "classification", "review_status", "stars", "n_submitters",
           "last_evaluated", "grch38", "hgvs_c", "hgvs_p", "present")


def fold(rows: list[dict]) -> dict[str, dict]:
    """ClinVar as of the newest release on file, by variation; vanished variations excluded."""
    cur: dict[str, dict] = {}
    for r in sorted(rows, key=lambda r: (r["clinvar_release"], r["written_at"])):
        cur[r["variation_id"]] = r
    return {k: r for k, r in cur.items() if r["present"]}


def diff(old: list[dict], new: list[dict], release: str) -> tuple[list[dict], dict[str, int]]:
    """The rows to append for one release: new, changed and vanished variations, and the counts."""
    before: dict[str, dict] = {}
    for r in sorted(old, key=lambda r: (r["clinvar_release"], r["written_at"])):
        before[r["variation_id"]] = r
    now = dt.datetime.now(dt.UTC).isoformat()
    out, counts = [], {"new": 0, "changed": 0, "unchanged": 0, "removed": 0}
    seen = set()
    for r in new:
        seen.add(r["variation_id"])
        prev = before.get(r["variation_id"])
        if prev and prev["present"] and all(prev[f] == r[f] for f in TRACKED):
            counts["unchanged"] += 1
            continue
        counts["new" if not prev or not prev["present"] else "changed"] += 1
        out.append({**r, "written_at": now})
    for vid, prev in sorted(before.items(), key=lambda kv: int(kv[0])):
        if vid not in seen and prev["present"]:
            counts["removed"] += 1
            out.append({**prev, "clinvar_release": release, "present": False, "written_at": now})
    return out, counts


def match(variant: dict, current: dict[str, dict]) -> tuple[str, list[dict]]:
    """How a variants-table row matches ClinVar, and the ClinVar rows it matches.

    Both sides are compared as `normalize` compares any two spellings of a
    change (`normalize.reference_keys`), so ClinVar's spelling and a paper's
    meet in one form, and a change on a transcript with other numbering
    matches nothing.
    """
    gene = variant["gene"]
    mine = [r for r in current.values() if r["gene"] == gene]
    ours = list(variant["coding_keys"]) + ([variant["variant_id"]] if variant["grouped_by"] == "coding" else [])
    coding = {k for c in ours for k in reference_keys(c, gene, "c")}
    hits = [r for r in mine if reference_keys(r["hgvs_c"], gene, "c") & coding]
    if hits:
        return "coding", hits
    snv = {g for g in variant["grch38"] if GRCH38_SNV.fullmatch(g)}
    hits = [r for r in mine if r["grch38"] in snv]
    if hits:
        return "position", hits
    if variant["grouped_by"] == "protein" and not variant["coding_keys"]:
        protein = reference_keys(variant["variant_id"], gene, "p")
        # ClinVar's protein change is on its coding change's transcript, so that must have the reference's numbering.
        hits = [r for r in mine if reference_keys(r["hgvs_c"], gene, "c")
                and reference_keys(r["hgvs_p"], gene, "p") & protein]
        if hits:
            return "protein", hits
    return "", []


def annotate(variants: list[dict], rows: list[dict]) -> str:
    """Add ClinVar's columns to each variants-table row, in place; the release they come from."""
    current = fold(rows)
    release = max((r["clinvar_release"] for r in rows), default="")
    for v in variants:
        how, hits = match(v, current)
        hits.sort(key=lambda r: int(r["variation_id"]))
        v["clinvar_match"] = how
        v["clinvar_variation_ids"] = [r["variation_id"] for r in hits]
        v["clinvar_classification"] = "; ".join(dict.fromkeys(r["classification"] for r in hits))
        v["clinvar_stars"] = max((r["stars"] for r in hits), default=None)
    return release
