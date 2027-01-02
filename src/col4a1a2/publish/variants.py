"""The per-variant table: evidence records grouped by variant, with counts as ranges.

The same family is often reported in several papers, and papers carry no
patient identifiers, so summing probands across papers overstates the
evidence, and only ever in that direction. Nothing is merged here. Each count
is a range (`docs/methods.md`, Deduplication):

- `*_min` assumes every overlap that could exist does: the largest single
  paper's count, as if every other report re-described its patients.
- `*_max` assumes papers are independent, except records whose paper says the
  family was reported before. It is never below the minimum.

Three kinds of record do not count as clinical probands. Reviews are pointers:
their PMIDs are listed and they contribute no counts, since they are the
papers most likely to recycle published patients. Carriers found by screening
a population of at least `SCREEN_MIN` people go in `screened_carriers`, since
a biobank carrier is not a patient. Records with no variant key (structural
variants, mostly) cannot be grouped and appear only in the evidence table.

Inheritance is counted in papers, not probands: "three papers report a
confirmed de novo case" survives overlap; a summed proband count does not.

Records are grouped on the protein change when there is one, so a paper giving
only `p.Gly1239Arg` joins papers giving the coding change. A protein group can
hold different coding changes with the same consequence; `coding_keys` lists
them rather than hiding it.

The residual risk, stated wherever the table is published: a large cohort
reporting totals without per-patient detail can overlap earlier case reports
invisibly, and consortia reuse cohorts.
"""

from __future__ import annotations

import re
from collections import defaultdict

from col4a1a2.extract import rows as rows_mod
from col4a1a2.extract.schema import phenotype_tokens
from col4a1a2.schemas import SCREEN_MIN

# The reference proteins as the site draws them. The triple-helical region
# runs from the first to the last Gly-X-Y triplet (`REPEAT_RUNS`): Pfam's
# collagen repeats (PF01391) stop 96 residues short of it in COL4A2. NC1 is
# the two non-collagenous domains (PF01413) as Ensembl release 116 reports
# them for ENSP00000364979 (COL4A1) and ENSP00000353654 (COL4A2). Credited on the Sources page (`publish.sources`);
# EMBL-EBI's terms cover Pfam; Pfam's own statement is not yet read (`docs/sources.md`).
PROTEINS = {
    "COL4A1": {"length": 1669, "regions": [{"name": "triple-helical region", "start": 43, "end": 1440},
                                           {"name": "NC1 domain", "start": 1447, "end": 1667}]},
    "COL4A2": {"length": 1712, "regions": [{"name": "triple-helical region", "start": 58, "end": 1485},
                                           {"name": "NC1 domain", "start": 1491, "end": 1710}]},
}

# The unbroken runs of the Gly-X-Y repeat, as the residue numbers of each run's first and last glycine: every third
# residue between them is a glycine too. Read off the reference proteins (NP_001836.3, NP_001837.2), and tested
# against them: no run can be extended. Where a single residue interrupts (Gly-X-Gly), the next run starts at once;
# the gaps between runs are the repeat's natural interruptions, where a glycine is not one the helix needs.
REPEAT_RUNS = {
    "COL4A1": ((43, 160), (173, 221), (226, 244), (258, 273), (275, 332), (338, 374), (379, 400), (405, 426),
               (437, 464), (474, 531), (541, 607), (609, 639), (646, 688), (690, 735), (737, 800), (802, 835),
               (840, 936), (948, 1056), (1058, 1172), (1174, 1228), (1233, 1350), (1357, 1438)),
    "COL4A2": ((58, 169), (184, 232), (234, 252), (276, 288), (293, 347), (360, 390), (401, 416), (423, 447),
               (451, 481), (494, 548), (557, 593), (595, 622), (624, 657), (684, 774), (782, 977), (991, 1030),
               (1034, 1094), (1101, 1212), (1217, 1232), (1239, 1269), (1278, 1302), (1308, 1392), (1402, 1444),
               (1450, 1483)),
}

# What each `variant_class` means, for people reading the release. It says where a change falls and what it does to
# the protein, from the variant's key; it says nothing of harm.
VARIANT_CLASSES = {
    "repeat_glycine": "Replaces a glycine of the triple helix's Gly-X-Y repeat",
    "helix_missense": "Any other amino-acid substitution between the repeat's first and last glycine, a glycine in "
                      "one of its natural interruptions included",
    "nc1_missense": "Amino-acid substitution in the NC1 domain",
    "truncating": "Nonsense or frameshift: a premature stop codon",
    "splice": "Reported as changing splicing, or within two bases of an exon's edge in the intron. The product can be a shortened chain or none",
    "utr": "In an untranslated region",
    "other": "Everything else: in-frame insertions and deletions, other intronic changes, silent changes, the "
             "start or stop codon, and substitutions outside the helix and NC1",
}

_RESIDUE = re.compile(r":p\.[A-Z][a-z]{2}(\d+)")
_CODING = re.compile(r":c\.(\d+)")


def protein_position(key: str) -> int | None:
    """The residue a key falls at: its protein change, else its coding position over three; None in a UTR."""
    m = _RESIDUE.search(key)
    if m:
        return int(m.group(1))
    m = _CODING.search(key)
    return (int(m.group(1)) + 2) // 3 if m else None


_MISSENSE = re.compile(r":p\.([A-Z][a-z]{2})(\d+)([A-Z][a-z]{2})$")


def is_repeat_glycine(gene: str, residue: int) -> bool:
    return any(a <= residue <= b and (residue - a) % 3 == 0 for a, b in REPEAT_RUNS[gene])


def variant_class(gene: str, key: str, types: list[str]) -> str:
    """One of `VARIANT_CLASSES`, from the variant's key where it settles the question.

    The extraction's `variant_type` calls every replaced glycine `missense_glycine`, repeat or not, so it is read
    only for what a key cannot show: that a change alters splicing.
    """
    if types == ["splice"] or re.search(r":c\.\d+[+-][12](?!\d)", key):
        return "splice"
    protein = key.partition(":p.")[2]
    if "ext" not in protein and re.search(r"fs|Ter\d*$", protein):  # an extension ends in "extTer17" and loses a stop
        return "truncating"
    if re.search(r":c\.[*-]", key):
        return "utr"
    m = _MISSENSE.search(key)
    if not m or m.group(2) == "1":
        return "other"
    residue = int(m.group(2))
    if m.group(1) == "Gly" and is_repeat_glycine(gene, residue):
        return "repeat_glycine"
    helix, nc1 = PROTEINS[gene]["regions"]
    if helix["start"] <= residue <= helix["end"]:
        return "helix_missense"
    return "nc1_missense" if nc1["start"] <= residue <= nc1["end"] else "other"


RESIDUAL_RISK = ("Proband counts are ranges: probands_min if every possible overlap between papers is real, "
                 "probands_max if the papers are independent. A cohort reporting only totals can still overlap "
                 "earlier case reports invisibly.")


def group_key(e: dict) -> str:
    """What the variants table groups a record on; "" for one it leaves out: no key, or the review could not settle
    which variant it is or that a person carries it."""
    return "" if rows_mod.identity_unsettled(e) else e.get("protein_key") or e.get("variant_key") or ""


def why_ungrouped(e: dict) -> str:
    """Why a record `group_key` leaves out has no row, as one of `unkeyed_note`'s reasons."""
    flags = set((e.get("normalization_flags") or "").split(", "))
    if rows_mod.identity_unsettled(e):
        return "doubtful"
    if "not-normalized" in flags:
        return "pending"
    if e.get("variant_type") in ("deletion_cnv", "duplication_cnv"):
        return "cnv"
    if flags & {"vep-rejected", "reference-mismatch", "build-ambiguous"}:
        return "rejected"
    # Nothing normalization reads: a fusion, an insertion of another element, a change written only in
    # prose, or a genomic position `normalize.parse_genomic` does not read (counted by `variants normalize`).
    return "unplaced" if e.get("variant_hgvs_c") or e.get("variant_hgvs_p") else "unwritten"


def unkeyed_note(evidence: list[dict]) -> str:
    """The records no variant row counts, and why, counted from the records themselves.

    A record waiting for `variants normalize` is said to be waiting, not
    described as a copy-number change: the reason is read from the data, never
    assumed.
    """
    why_n = dict.fromkeys(("doubtful", "cnv", "unwritten", "rejected", "unplaced", "pending"), 0)
    for e in evidence:
        if not group_key(e):
            why_n[why_ungrouped(e)] += 1
    n = sum(why_n.values())
    if not n:
        return ""
    words = {"doubtful": lambda k: "whose variant, gene or carrier the review could not settle",
             "cnv": lambda k: f"copy-number {'change' if k == 1 else 'changes'}",
             "unwritten": lambda k: "in a form normalization does not read",
             "rejected": lambda k: "that Ensembl VEP rejected",
             "unplaced": lambda k: "that Ensembl VEP could not place",
             "pending": lambda k: "not yet normalized"}
    why = [f"{k:,} {words[c](k)}" for c, k in why_n.items() if k]
    return (f"{n:,} {'record' if n == 1 else 'records'} cannot be grouped by variant "
            f"({', '.join(why)}); {'it is' if n == 1 else 'they are'} in the evidence table only.")


def _range(records: list[dict], field: str) -> tuple[int | None, int | None]:
    """The low and high count over `records`, leaving out every empty count.

    A count is empty where the review could not settle it or the paper does
    not state it (`rows.count_gap`), and is never read as 0. With no settled
    count, including no clinical record at all (a variant seen only in screens,
    reviews or a possible screen), the range is (None, None), published empty:
    no clinical paper counted anyone, which is not a count of 0.
    """
    settled = rows_mod.settled(records, field)
    if not settled:
        return None, None
    per_paper: dict[str, int] = defaultdict(int)
    for r in settled:
        per_paper[r["pmid"]] += r[field]
    low = max(per_paper.values())
    independent = sum(r[field] for r in settled if r["reported_family_before"] != "yes")
    return low, max(independent, low)


# A case report or series is never a screen of SCREEN_MIN people, so an
# unsettled n_tested there does not make its carriers' standing unknown.
_NEVER_SCREENS = ("case_report", "case_series")


def _screened(r: dict) -> bool:
    return r["n_tested"] is not None and r["n_tested"] >= SCREEN_MIN


def _screen_unknown(r: dict) -> bool:
    """n_tested unsettled where it could be a screen: neither clinical nor screened, so counted in neither.

    A paper that does not state n_tested is clinical, as it was when that
    read as 0: nothing says it screened anyone.
    """
    return rows_mod.count_gap(r, "n_tested") == "unsettled" and r["paper_type"] not in _NEVER_SCREENS


def _split(recs: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Primary records as (clinical, screened, unknown): see `_screen_unknown`."""
    primary = [r for r in recs if r["paper_type"] != "review"]
    unknown = [r for r in primary if _screen_unknown(r)]
    screened = [r for r in primary if _screened(r)]
    clinical = [r for r in primary if not _screened(r) and not _screen_unknown(r)]
    return clinical, screened, unknown


def _left_out(records: list[dict], field: str, unknown: list[dict]) -> tuple[int, int]:
    """Papers a range leaves out, as (unsettled, not stated).

    Unsettled: the review could not settle the count, or the record may be a
    screen (`_screen_unknown`). Not stated: the paper does not give the count
    (`rows.not_stated`). A paper with records of both kinds counts in both.
    """
    unsettled, absent = rows_mod.gaps(records, field)
    return len(unsettled | {r["pmid"] for r in unknown}), len(absent)


def completeness(recs: list[dict]) -> str:
    """A variant's pill.

    complete: every record is. variant_only: no primary paper has a settled
    proband count, so the ranges carry nothing. partial: anything between,
    including, under `--all`, a variant with held-back records. A record with
    no grade is not complete: the pill fails closed.

    The pill is the review's: a count the paper does not state leaves a
    complete record complete (`n_papers_not_stated`).
    """
    primary = [r for r in recs if r["paper_type"] != "review"]
    if all(r.get("completeness") == "complete" for r in recs):
        return "complete"
    if primary and not rows_mod.settled(primary, "n_probands"):
        return "variant_only"
    return "partial"


# The inheritance columns are emptied together (`rows.UNSETTLED_COLUMNS`).
INHERITANCE = rows_mod.UNSETTLED_COLUMNS["inheritance"]


def _papers(records: list[dict], field: str) -> int:
    """Papers with at least one case of `field`, read from settled records only: an empty count is not "none"."""
    return len({r["pmid"] for r in rows_mod.settled(records, field) if r[field]})


def _papers_unsettled_inheritance(records: list[dict]) -> int:
    """Papers left out of the inheritance counts because a record's inheritance is empty."""
    return len(set().union(*(rows_mod.gaps(records, c)[0] for c in INHERITANCE)))


def roll_up(evidence: list[dict]) -> list[dict]:
    """One row per variant key, in protein order within each gene."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for e in evidence:
        if group_key(e):
            groups[(e["gene"], group_key(e))].append(e)
    out = []
    for (gene, key), recs in groups.items():
        primary = [r for r in recs if r["paper_type"] != "review"]
        clinical, screens, unknown = _split(recs)
        probands, families = _range(clinical, "n_probands"), _range(clinical, "n_families")
        unsettled_p, absent_p = _left_out(clinical, "n_probands", unknown)
        unsettled_f, absent_f = _left_out(clinical, "n_families", unknown)
        carriers = [r["n_probands"] for r in rows_mod.settled(screens, "n_probands")]
        years = sorted(r["year"] for r in recs if r["year"])
        types = sorted({r["variant_type"] for r in recs if r["variant_type"]})
        out.append({
            "variant_id": key, "gene": gene, "protein_position": protein_position(key),
            "grouped_by": "protein" if recs[0].get("protein_key") else "coding",
            "coding_keys": sorted({r["variant_key"] for r in recs if r["key_level"] == "coding"}),
            "grch38": sorted({r["grch38"] for r in recs if r["grch38"]}),
            "variant_class": variant_class(gene, key, types), "variant_types": types,
            "n_records": len(recs), "n_papers": len({r["pmid"] for r in recs}),
            "n_primary_papers": len({r["pmid"] for r in primary}),
            "completeness": completeness(recs),
            "n_papers_unsettled": unsettled_p, "n_papers_not_stated": absent_p,
            "n_papers_unsettled_families": unsettled_f, "n_papers_not_stated_families": absent_f,
            "probands_min": probands[0], "probands_max": probands[1],
            "families_min": families[0], "families_max": families[1],
            "screened_carriers": sum(carriers) if carriers or not screens else None,
            "n_screens_uncounted": len(rows_mod.gaps(screens, "n_probands")[0]),
            "papers_de_novo_confirmed": _papers(primary, "n_probands_de_novo_confirmed"),
            "papers_de_novo_assumed": _papers(primary, "n_probands_de_novo_assumed"),
            "papers_inherited": _papers(primary, "n_probands_inherited"),
            "n_papers_unsettled_inheritance": _papers_unsettled_inheritance(primary),
            "records_prior_report": sum(1 for r in primary if r["reported_family_before"] == "yes"),
            "papers_functional": _papers(primary, "reported_function"),
            "phenotype_systems": ", ".join(sorted({p for r in recs for p in phenotype_tokens(r["phenotype_systems"])})),
            "first_year": years[0] if years else "", "last_year": years[-1] if years else "",
            "pmids": sorted({r["pmid"] for r in recs}),
            "pointer_pmids": sorted({r["pmid"] for r in recs if r["paper_type"] == "review"}),
            "normalization_flags": ", ".join(sorted({f.strip() for r in recs
                                                     for f in r["normalization_flags"].split(",") if f.strip()})),
        })
    # Along the protein, as the variants are read; UTR changes last.
    out.sort(key=lambda r: (r["gene"], r["protein_position"] is None, r["protein_position"] or 0, r["variant_id"]))
    return out
