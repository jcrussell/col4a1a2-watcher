"""An overview of the database as tables, from tracked files alone.

    uv run col4a1a2 status [--json]

Read-only and offline. Nothing here decides anything: the paper counts are
`Ledger.summary`, and each record's verdict, flags and variant key come from
`publish.gather`, so the overview cannot disagree with what a release holds.
"""

from __future__ import annotations

from col4a1a2 import jsonl, publish
from col4a1a2.config import Settings
from col4a1a2.extract import rows as rows_mod
from col4a1a2.ledger import Ledger
from col4a1a2.publish import funnel
from col4a1a2.publish import variants as variants_mod

Table = tuple[list[str], list[list]]


def _blockers(e: dict) -> set[str]:
    """Why an evidence row is out of the confident set, by the rule `release build` applies."""
    return rows_mod.blockers(e["reviewer_verdict"], [f for f in e["review_flags"].split(", ") if f])


def _tier(rows: list[dict], verdict: str | None) -> list[int]:
    sel = [r for r in rows if verdict is None or r["reviewer_verdict"] == verdict]
    return [len(sel), len({r["pmid"] for r in sel}),
            len({r["protein_key"] or r["variant_key"] for r in sel if r["variant_key"]})]


def tables(st: Settings) -> dict[str, Table]:
    s = Ledger(st.curated_dir / "ledger.jsonl").summary()
    rel = publish.gather(st, include_all=True)
    ev = rel.evidence
    conf = [e for e in ev if not _blockers(e)]
    out: dict[str, Table] = {}

    out["papers"] = (["papers", "count"], [
        ["candidates", s["identities"]], ["kept by the gate", s["kept_by_gate"]],
        ["kept but not extracted", s["kept_not_extracted"]], ["with records", s["with_records"]],
        ["with confident records", len({e["pmid"] for e in conf})],
        ["with attested records only", len({a["pmid"] for a in rel.attestations} - {e["pmid"] for e in conf})],
        ["needing review", s["needs_review"]], ["wedged", s["wedged"]]])
    out["stage"] = (["stage", "papers"], sorted([k, v] for k, v in s["by_stage"].items()))
    out["disposition"] = (["disposition", "papers"], sorted([k, v] for k, v in s["by_disposition"].items()))

    def gene_row(gene: str, sel) -> list:
        mine, ok = [e for e in ev if sel(e)], [e for e in conf if sel(e)]
        return [gene, len({e["pmid"] for e in mine}), len(mine), len(ok),
                len(variants_mod.roll_up(mine)), len(variants_mod.roll_up(ok))]
    genes = sorted({e["gene"] for e in ev})
    out["genes"] = (["gene", "papers", "records", "confident", "variants", "confident variants"],
                    [gene_row(g, lambda e, g=g: e["gene"] == g) for g in genes]
                    + [gene_row("all", lambda e: True)])

    verdicts = sorted({e["reviewer_verdict"] for e in ev})
    out["verdicts"] = (["verdict", "records", "confident"], [
        [v, sum(1 for e in ev if e["reviewer_verdict"] == v),
         sum(1 for e in conf if e["reviewer_verdict"] == v)] for v in verdicts])

    out["held back"] = (["reason", "records", "sole reason"], [list(t) for t in funnel.held_back(rel.reviews)])
    # Held back, but the variant is plainly stated (`rows.is_attested`): the attestations table.
    out["attested"] = (["attested", "records", "papers", "variants"], [
        ["upheld, low confidence", *_tier(rel.attestations, "upheld")],
        ["counts unsettled", *_tier(rel.attestations, "unverifiable")],
        ["all", *_tier(rel.attestations, None)]])

    labels: dict[str, list[int]] = {}
    for i, name in enumerate((st.extractions, st.curated_dir / "challenges.jsonl")):
        for r in jsonl.read_tolerant(name, what=name.stem):
            if r.get("requested_model") != st.extract_model:
                labels.setdefault(r.get("requested_model") or "?", [0, 0])[i] += 1
    # Rows from `extractions run --model X`; answers from outside the API live in the
    # gitignored data/validation/ and are not counted here at all.
    if labels:
        out["comparison rows, never counted"] = (["requested model", "extractions", "challenges"],
                                                 [[k, *v] for k, v in sorted(labels.items())])
    out["data as of"] = (["data as of"], [[rel.data_as_of]])
    return out


def render(ts: dict[str, Table]) -> str:
    """Each table with right-aligned numbers, separated by blank lines."""
    blocks = []
    for title, (head, rows) in ts.items():
        cells = [head, *[[str(c) for c in r] for r in rows]]
        width = [max(len(r[i]) for r in cells) for i in range(len(head))]
        lines = []
        for n, r in enumerate(cells):
            lines.append("  ".join(c.ljust(w) if i == 0 else c.rjust(w) for i, (c, w) in enumerate(zip(r, width))))
            if n == 0:
                lines.append("  ".join("-" * w for w in width))
        blocks.append("\n".join(lines) if title == head[0] else f"{title}\n" + "\n".join(lines))
    return "\n\n".join(blocks)
