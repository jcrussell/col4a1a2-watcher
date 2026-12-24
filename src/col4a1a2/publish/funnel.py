"""The pipeline as counts: every filter a paper or a record passes, from tracked files alone.

One computation, several readers. The Pipeline page, `data/funnel.json` and the
`status` command's held-back table all read what `build` and `held_back`
return, so no two of them can disagree about how many papers triage kept or what
holds a record back. The stages' words are the site's one account of how the
data was made; no other page restates them.

Three units, never mixed: papers, records (one variant in one paper) and
variants (records grouped by variant key). The main stages count papers, all
over one base, papers found; the variant count is a note on the published step,
never a step of its own. Everything finer (triage, set-aside counts, the backlog, verdicts) is a breakdown, shown
only in the page's details. Examples are chosen
by a fixed rule, never by hand, and the model's triage reason is carried
verbatim: it is the model's words, so nothing here parses or categorizes it.
"""

from __future__ import annotations

from collections import Counter

from col4a1a2 import __version__
from col4a1a2.extract import rows as rows_mod
from col4a1a2.ledger import READ_KINDS, is_wedged, paper_status, read_kind
from col4a1a2.publish import variants as variants_mod

# Which way into the extracted set a paper came. `promoted_by` names only the
# first promoter by priority, so these partition the kept papers but understate
# each promoter's reach.
TRIAGE_BRANCHES = {
    "model": "Kept by the model",
    "keyword": "Kept by the keyword rule (no model verdict)",
    "clinvar": "Rescued by a ClinVar citation",
    "pubtator_snippet": "Rescued by a PubTator full-text sentence",
    "pubtator_linked_variant": "Rescued by a PubTator gene-linked variant",
    "body_scan": "Rescued by its full text naming a carrier variant",
    "supplement_scan": "Rescued by a supplementary table naming a carrier variant",
    "named": "Asked for by PubMed ID",
    "earlier_rule": "Kept only by an earlier triage rule",
}
# Why a published paper has no row in the variants table, first match first.
UNGROUPED = {"cnv": "A copy-number change, which has no single position",
             "unnamed": "The text we read does not settle which variant it is",
             "carrier": "The text we read does not settle that a person carries it",
             "pending": "Not yet normalized",
             "notation": "A notation we could not place on the reference sequence"}
READ_LABELS = {"full": "Full text", "abstract": "Abstract only", "title": "Title only", "unknown": "Not recorded"}
SOURCE_LABELS = {"europepmc": "Europe PMC", "pubtator": "PubTator", "clinvar": "ClinVar",
                 "fulltext": "Europe PMC full text", "named": "PubMed ID"}
VERDICT_LABELS = {"upheld": "Upheld", "unverifiable": "Could not verify", "disputed": "Disputed",
                  "not a carrier finding": "Not a carrier finding",
                  "dispute not grounded": "Dispute not grounded", "not reviewed": "Not reviewed"}
# Exactly this, before the model's own reason: the words are the model's, not ours.
MODEL_SAID = "The model's words:"


def triage_branch(state: dict) -> str | None:
    """How triage let a paper in, or None if it did not.

    A paper extracted while an earlier rule kept it, and dropped by the current one,
    is `earlier_rule`: it was read, so it is counted, but not as kept. A keep
    with no model verdict behind it came from the keyword rule (an offline run).
    """
    t = state.get("triage") or {}
    if t.get("keep"):
        if t.get("promoted_by"):
            return t["promoted_by"]
        return "keyword" if t.get("llm_keep") is None else "model"
    return "earlier_rule" if t and state.get("stage") in ("extracted", "challenged") else None


def paper_sets(fold: dict[str, dict], rel) -> dict[str, set[str]]:
    """The sets of PMIDs every count of papers is over, computed once for the funnel and the map."""
    return {
        "candidates": {s["pmid"] for s in fold.values() if s.get("pmid")},
        "kept": {s["pmid"] for s in fold.values() if s.get("pmid") and (s.get("triage") or {}).get("keep")},
        "extracted": set(rel.reads),
        "with_records": {r["pmid"] for r in rel.reviews},
        "published": {r["pmid"] for r in rel.reviews if released(r)},
    }


def released(review: dict) -> bool:
    """A record in the default release, complete or partial: the one rule every count here uses.

    `gather` stores each record's grade from `rows.completeness`, None for a
    record held back, so this reads the rule's answer rather than restating it.
    """
    return review.get("completeness") is not None


def _part(id_: str, label: str, n: int, note: str = "") -> dict:
    return {"id": id_, "label": label, "n": n, "note": note}


def _example(ident: str, state: dict, branch: str, outcome: str, *, quote: bool) -> dict:
    t = state.get("triage") or {}
    return {"identity": ident, "pmid": state.get("pmid") or "", "title": state.get("title") or "",
            "citation": state.get("citation") or "", "branch": branch,
            "model_said": (t.get("llm_reason") or None) if quote else None, "outcome": outcome}


def _newest(idents, fold: dict, prefer: set[str] = frozenset()) -> list[str]:
    """The deterministic pick: papers in `prefer` first, then newest first, ties by identity."""
    out = sorted(idents)
    out.sort(key=lambda i: fold[i].get("first_pub_date") or "", reverse=True)  # stable: ties stay by identity
    out.sort(key=lambda i: i not in prefer)
    return out


def plural(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def build(fold: dict[str, dict], texts: dict[tuple[str, str], dict], rel, sets: dict[str, set[str]]) -> dict:
    """The funnel document for one release: `fold` and `texts` are the ledger's
    (`fold_rows`, `fetched_texts`), `rel` the `publish.Release` being built and
    `sets` its `paper_sets`."""
    from col4a1a2.publish import model_name

    by_pmid: dict[str, list[dict]] = {}
    for r in rel.reviews:
        by_pmid.setdefault(r["pmid"], []).append(r)
    published, with_records = sets["published"], sets["with_records"]

    def outcome(ident: str) -> str:
        """What came of one paper, in a phrase."""
        state = fold[ident]
        if state.get("dropped_at"):
            return {"no_pmid": "Set aside: no PubMed ID, so it was never assessed.",
                    "oa_filter": ("Set aside, never assessed: no open full text, and found only by an early fetch "
                                  "limited to papers that have one."),
                    "no_metadata": "Set aside: no metadata could be retrieved."}.get(state["dropped_at"], "Set aside.")
        pmid = state.get("pmid") or ""
        if pmid not in rel.reads:
            st = paper_status(state)
            return {"not_relevant": "Not read.", "kept_not_read": "Kept; waiting to be read from its abstract.",
                    "kept_pending": "Kept; extraction pending."}.get(st, "Not yet assessed.")
        how = {"full": "Read in full", "abstract": "Read from the abstract alone",
               "title": "Read from the title alone"}.get(rel.reads[pmid], "Read")
        rs = by_pmid.get(pmid, [])
        if not rs:
            return f"{how}; no carrier records."
        ok = sum(1 for r in rs if released(r))
        recs = plural(len(rs), "record", "records")
        return f"{how}; {recs}, {ok} published." if ok else f"{how}; {recs}, none published (held back)."

    candidates = list(fold)
    triaged = [i for i in candidates if fold[i].get("triage")]
    dropped_by = Counter(fold[i].get("dropped_at") for i in candidates if fold[i].get("dropped_at"))
    branch = {i: triage_branch(fold[i]) for i in candidates}
    kept = [i for i in triaged if fold[i]["triage"].get("keep")]
    not_relevant = [i for i in triaged if not fold[i]["triage"].get("keep")]
    extracted = sorted(rel.reads)
    pending = [i for i in kept if (fold[i].get("pmid") or "") not in rel.reads]
    # Papers extraction gave up on: kept, never extracted, failed three times.
    wedged = [i for i in pending if is_wedged(fold[i])]
    kind = {p: rel.reads[p] for p in extracted}
    kept_by = Counter(branch[i] for i in kept)
    read_by = Counter(branch.get(p) for p in extracted)

    sources = {i: set(fold[i].get("found_by") or []) for i in candidates}
    totals = Counter(src for v in sources.values() for src in v)
    clinvar_kept = sum(1 for i in kept if "clinvar" in sources[i])
    # A paper had only a title if every text fetched for it was title-only; one fetched again later with an
    # abstract or a full text is not counted.
    kinds_by: dict[str, set[str]] = {}
    for (i, _sha), facts in texts.items():
        kinds_by.setdefault(i, set()).add(read_kind(facts))
    titled_only = {i for i, k in kinds_by.items() if k == {"title"}}
    no_abstract = [i for i in triaged if i in titled_only]
    no_abstract_kept = sum(1 for i in no_abstract if fold[i]["triage"].get("keep"))

    reviews = rel.reviews
    n_records = len(reviews)
    is_ok = [released(r) for r in reviews]
    n_released = sum(is_ok)
    n_partial = sum(1 for r in reviews if r.get("completeness") == "partial")
    verdicts = Counter(r["verdict"] for r in reviews)
    upheld_flagged = sum(1 for r in reviews if r["verdict"] == "upheld" and not released(r))
    conf_reads = Counter(kind.get(r["pmid"], "unknown") for r, ok in zip(reviews, is_ok) if ok)
    # The published step counts released records whatever the release shows: under `--all`, `rel.evidence`
    # holds every record, so the variants this step names are rolled up from the released ones alone.
    shown = [e for e in rel.evidence if e["completeness"] != "held_back"]
    shown_variants = rel.variants if not rel.include_all else variants_mod.roll_up(shown)
    genes = Counter(v["gene"] for v in shown_variants)
    papers = len(candidates)
    rescued = sum(n for b, n in kept_by.items() if b not in ("model", "keyword"))

    def by_read(pmids) -> list[dict]:
        c = Counter(kind[p] for p in pmids)
        return [_part(k, READ_LABELS[k], c[k]) for k in (*READ_KINDS, "unknown") if c[k] or k != "unknown"]

    found_by = ", ".join(f"{SOURCE_LABELS[k]} {totals[k]:,}" for k in SOURCE_LABELS if totals[k])
    read_now = read_by.total() - read_by["earlier_rule"]
    keyword = f", {kept_by['keyword']:,} by the keyword rule" if kept_by["keyword"] else ""
    waiting = f" and {len(pending):,} {'is' if len(pending) == 1 else 'are'} waiting" if pending else ""
    rescues = (f", and rescued {rescued:,} the model would have dropped, because a ClinVar record cites the "
               "paper, or PubTator or the paper's own full text or tables show a variant in it") if rescued else ""
    n_earlier = read_by["earlier_rule"]
    earlier = (f"; another {n_earlier:,} {'was' if n_earlier == 1 else 'were'} read because an earlier version "
               f"of triage kept {'it' if n_earlier == 1 else 'them'}") if n_earlier else ""
    stages = [
        {"id": "found", "label": "Found", "unit": "papers", "n": papers, "base": papers,
         "what": "Every paper a search or a citation turned up, counted once.",
         "parts": [], "notes": [(f"Found by {found_by}; many by more than one. Europe PMC is a search of the "
                                 "literature; PubTator is NCBI's text-mining of gene and variant mentions; ClinVar "
                                 "is NCBI's database of variants, whose entries cite the papers that report them.")]},
        {"id": "read", "label": "Read by the model", "unit": "papers", "n": len(extracted), "base": papers,
         "what": ("The papers kept by the current triage or an earlier one, read from the full text, with its "
                  "supplementary tables and figure transcriptions where they could be fetched, or else from the "
                  "abstract, or from the title alone when there is none; each carrier is recorded with quotes checked to appear verbatim in the text."),
         "parts": [],
         "notes": [(f"Triage is a quick first pass: a smaller model, Anthropic's {model_name(rel.triage_model)}, "
                   f"reads each title and abstract, with the passages naming either gene for open papers triaged that way (from December 2026), and decides whether the paper might report a carrier. The current triage kept {len(kept):,}: "
                   f"{kept_by['model']:,} on the model's judgment{keyword}{rescues}. {read_now:,} of those {'has' if read_now == 1 else 'have'} been read{waiting}{earlier}.")]},
        {"id": "published", "label": "In the dataset", "unit": "papers", "n": len(published), "base": papers,
         "what": f"Papers with at least one record that survived review: {plural(n_released, 'record', 'records')} "
                 f"in all, {n_partial:,} of them partial.",
         "parts": [],
         "notes": [(f"{plural(len(with_records), 'paper', 'papers')} reported a carrier "
                   f"({plural(n_records, 'record', 'records')}). A second pass of {model_name(rel.model)} then tried to refute each "
                   "record against the same text, and review or a flag held back "
                   f"{plural(n_records - n_released, 'record', 'records')}, leaving "
                   f"{plural(len(with_records - published), 'paper', 'papers')} with nothing in the dataset. "
                   "A record is partial when the paper plainly reports the variant in its own carriers but the "
                   "review could not settle a count or the inheritance, left empty rather than given as 0."),
                   " ".join(x for x in (
                       f"Ensembl VEP puts each variant into one standard notation, and the records are grouped "
                       f"into {plural(len(shown_variants), 'distinct variant', 'distinct variants')}"
                       + (" (" + ", ".join(f"{g} {genes[g]:,}" for g in sorted(genes)) + ")" if genes else "")
                       + ", with proband counts as ranges.", variants_mod.unkeyed_note(shown)) if x)]},
    ]

    # Papers the evidence table holds and the variants table does not, each counted once, under the reason of its
    # most telling record.
    grouped = {e["pmid"] for e in shown if variants_mod.group_key(e)}
    why: dict[str, set[str]] = {}
    for e in shown:
        if e["pmid"] not in grouped:
            why.setdefault(e["pmid"], set()).add(
                "unnamed" if {"variant_as_written", "gene"} & set(e["unsettled"].split(", "))
                else "carrier" if rows_mod.identity_unsettled(e)
                else {"cnv": "cnv", "pending": "pending"}.get(variants_mod.why_ungrouped(e), "notation"))
    ungrouped = Counter(next(k for k in UNGROUPED if k in w) for w in why.values())
    not_full = sum(1 for p in why if kind[p] in ("abstract", "title"))

    breakdowns = [
        {"id": "set_aside", "label": "Set aside before triage", "parts": [
            _part("no_pmid", "No PubMed ID (mostly preprints)", dropped_by["no_pmid"]),
            _part("oa_filter", "Found only by an early open-access-only fetch", dropped_by["oa_filter"]),
            _part("no_metadata", "No metadata retrieved", dropped_by["no_metadata"])],
         "notes": [(f"These and the {plural(len(triaged), 'paper', 'papers')} triage assessed make up all "
                    f"{papers:,} found.")]},
        {"id": "triage", "label": "Triage", "parts": [
            _part("assessed", "Assessed", len(triaged)),
            _part("not_relevant", "Judged not relevant", len(not_relevant)),
            *[_part(b, TRIAGE_BRANCHES[b], kept_by[b]) for b in TRIAGE_BRANCHES
              if b != "earlier_rule" and (kept_by[b] or b != "keyword")]],
         "notes": [n for n in (
             (f"{plural(len(no_abstract), 'paper', 'papers')} had a title and no abstract: "
              f"{no_abstract_kept:,} kept and {len(no_abstract) - no_abstract_kept:,} judged not relevant.")
             if no_abstract else "",
             (f"A rescue records only the first rule that fired, so ClinVar's count understates it: ClinVar cites "
              f"{clinvar_kept:,} of the {len(kept):,} kept papers.")) if n]},
        {"id": "extraction", "label": "Extraction", "parts": [
            _part("kept", "Kept by the current triage", read_now),
            _part("earlier_rule", TRIAGE_BRANCHES["earlier_rule"], read_by["earlier_rule"]),
            _part("pending", "Kept, not yet extracted", len(pending)),
            _part("wedged", "Of those, failed three times and set aside", len(wedged))],
         "notes": []},
        {"id": "read_from", "label": "Papers read, by what was read", "parts": by_read(extracted), "notes": []},
        {"id": "verdicts", "label": "Review verdicts, records", "parts": [
            _part(v.replace(" ", "_"), VERDICT_LABELS.get(v, v), verdicts[v]) for v in VERDICT_LABELS if verdicts[v]],
         "notes": [(f"A second pass of {model_name(rel.model)} reviews each record against the paper: upheld means the text states every "
                    "field; disputed means the text contradicts one, with the sentence that does; could not verify "
                    "means nothing contradicts the record but the text does not settle every field; not a carrier "
                    "finding means the paper does not report the variant in a person of its own."),
                   (f"{plural(upheld_flagged, 'upheld record is', 'upheld records are')} held back by a flag, so "
                    f"{plural(verdicts['upheld'] - upheld_flagged, 'is', 'are')} published as complete. "
                    f"{plural(n_partial, 'record', 'records')} the review could not verify "
                    f"{'is' if n_partial == 1 else 'are'} published as partial, with what it could not settle left empty "
                    "or marked, since not being able to tell is not an error: "
                    f"{plural(n_released, 'record', 'records')} in all.")]},
        *([{"id": "ungrouped", "label": "Published papers not in the variants table, by why", "parts": [
            _part(k, UNGROUPED[k], ungrouped[k]) for k in UNGROUPED if ungrouped[k]],
            "notes": [(f"{plural(len(why), 'paper has', 'papers have')} only records that cannot be grouped by variant. "
                       f"{not_full:,} of them {'was' if not_full == 1 else 'were'} read from the abstract or title "
                       "alone, where a variant is often mentioned and not named; the full text may name it. Their "
                       "records are in the evidence table, marked.")]}] if why else []),
        {"id": "published_from", "label": "Published records, by what was read", "parts": [
            _part(k, READ_LABELS[k], conf_reads[k]) for k in (*READ_KINDS, "unknown") if conf_reads[k]],
         "notes": []},
    ]

    examples = []
    # A paper retracted or removed on request is never held up as an example of the pipeline at work.
    def shown(idents: list[str]) -> list[str]:
        return [i for i in idents if fold[i].get("pmid") not in rel.withdrawn]

    pool = {"not_relevant": shown(not_relevant), **{b: shown([i for i in kept if branch[i] == b]) for b in TRIAGE_BRANCHES},
            "earlier_rule": shown([i for i in candidates if branch[i] == "earlier_rule"])}
    for b in ("not_relevant", "model", "keyword", "clinvar", "pubtator_snippet", "pubtator_linked_variant",
              "body_scan", "supplement_scan", "named", "earlier_rule"):
        if pool.get(b):
            pick = _newest(pool[b], fold, prefer={i for i in pool[b] if fold[i].get("pmid") in published})[0]
            examples.append(_example(pick, fold[pick], b, outcome(pick), quote=b != "keyword"))
    set_aside = shown([i for i in candidates if fold[i].get("dropped_at")])
    if set_aside:
        pick = _newest(set_aside, fold)[0]
        examples.append(_example(pick, fold[pick], f"dropped:{fold[pick]['dropped_at']}", outcome(pick), quote=False))

    def yields(groups: dict[str, tuple[str, list[str]]]) -> list[dict]:
        return [{"id": k, "label": label, "extracted": len(ps), "with_records": len(set(ps) & with_records),
                 "with_published": len(set(ps) & published)} for k, (label, ps) in groups.items() if ps]

    return {
        "version": __version__, "data_as_of": rel.data_as_of, "notice": rel.notice(),
        "stages": stages,
        "breakdowns": breakdowns,
        "yield_by_branch": yields({b: (label, [p for p in extracted if branch.get(p) == b])
                                   for b, label in TRIAGE_BRANCHES.items()}),
        "yield_pending": len(pending),
        "yield_by_read": yields({k: (READ_LABELS[k], [p for p in extracted if kind[p] == k])
                                 for k in (*READ_KINDS, "unknown")}),
        "held_back": [{"reason": r, "records": n, "sole": sole} for r, n, sole in held_back(reviews)],
        "coverage_by_year": by_year(fold, rel, sets),
        "examples": examples,
    }


def by_year(fold: dict[str, dict], rel, sets: dict[str, set[str]]) -> list[dict]:
    """Papers and records by year of first publication, every year from the first to the last.

    Over the funnel's own sets, so the columns sum to its steps. A paper with
    no usable publication date, or one read that the ledger does not know, is
    counted in a last row whose year is empty, never dropped.
    """
    def year(ident: str) -> str:
        y = (fold.get(ident, {}).get("first_pub_date") or "")[:4]
        return y if len(y) == 4 and y.isdigit() else ""  # an odd date, or a paper the ledger lacks, is undated
    found = Counter(year(i) for i in fold)
    read = Counter((year(p), k) for p, k in rel.reads.items())
    published = Counter(year(p) for p in sets["published"] & set(rel.reads))
    records = Counter(year(r["pmid"]) for r in rel.reviews)
    ok = Counter(year(r["pmid"]) for r in rel.reviews if released(r))
    dated = sorted(y for y in found if y)
    years = [str(y) for y in range(int(dated[0]), int(dated[-1]) + 1)] if dated else []
    return [{"year": y, "found": found[y], "read": sum(n for (yy, _k), n in read.items() if yy == y),
             "read_full": read[(y, "full")], "read_abstract": read[(y, "abstract")],
             "read_title": read[(y, "title")], "papers_published": published[y],
             "records": records[y], "records_published": ok[y]}
            for y in (*years, *([""] if found[""] or records[""] or any(yy == "" for yy, _k in read) else []))]


def held_back(reviews: list[dict]) -> list[tuple[str, int, int]]:
    """Why records are out of the release: (reason, records, sole reason).

    A record can be held back for several reasons at once; "sole reason" is
    how many records clearing that one reason would release. Partial records
    are released, so they are not counted here.
    """
    held = [b for r in reviews if not released(r) and (b := rows_mod.blockers(r["verdict"], r["flags"]))]
    reasons = sorted({x for b in held for x in b})
    return sorted(((x, sum(1 for b in held if x in b), sum(1 for b in held if b == {x})) for x in reasons),
                  key=lambda t: (-t[1], t[0]))
