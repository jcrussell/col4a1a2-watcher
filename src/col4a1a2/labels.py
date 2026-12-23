"""A person's labels of Claude's records: the reference precision and recall are measured against.

    uv run col4a1a2-dev labels sample --seed N    # draw the review queues, once
    uv run col4a1a2-dev labels export             # the review page's data, into data/review/
    uv run col4a1a2-dev labels import <file>      # what the page saved, appended to data/curated/labels/
    uv run col4a1a2-dev labels score              # precision and recall, printed

The review page is hosted elsewhere and is never a dependency: this module
talks to it through two files. The page data (`export`) carries evidence quotes
with a short paragraph of context each, never a whole article, and is written
to data/review/, which is gitignored. The labels file it hands back carries
verdicts, counts and variant designations, never a sentence of the paper, and
is turned into the tracked rows in data/curated/labels/.

Two queues, because they answer different questions:

- **Records**, for precision. Every published record in a seeded random order,
  then the unpublished ones. The person enters what the paper says without
  seeing Claude's counts, inheritance or phenotypes; `score` derives every
  error by comparison. A queue stopped part way is still a random sample of
  the published table, so its interval is honest at any length.
- **Papers**, for recall. A stratified sample, each read as far as Claude read
  it (the abstract, or the article without supplements), listing every variant
  in the paper's own patients without seeing Claude's list. Import matches each
  entry to a record (`normalize.designation_keys`); the rest are misses. Misses
  are also checked against candidate strings (`patterns.HGVS_LIKE` and the
  challenge's grounded missed-variant reports, never shown to the person), so
  `score` reports misses inside and outside them separately.

Offsets are Python string indices, which are code points.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from col4a1a2 import jsonl, schemas
from col4a1a2.config import Settings
from col4a1a2.digest import sha256_json, sha256_text
from col4a1a2.extract import rows as rows_mod
from col4a1a2.extract.schema import PHENOTYPE_SYSTEMS, is_v1
from col4a1a2.extract.verify import locate, locate_all, normalise
from col4a1a2.normalize import (
    designation_keys,
    load_answers,
    paper_build,
    record_keys,
    same_variant_groups,
    written_gene,
)
from col4a1a2.patterns import HGVS_LIKE
from col4a1a2.sources.fulltext import TextRegion

SAMPLE = "sample.json"
RECORDS = "record_labels.jsonl"
MISSED = "missed_labels.jsonl"
PAPERS = "paper_labels.jsonl"
PAGE = "labels-page.json"

# What the person checks, in the words the page and the labels files use. They keep these names: the logs are
# append-only, and a label is read against a record through `AS_NAMED`.
IDENTITY = ("gene", "as_written", "hgvs_c", "hgvs_p")
COUNTS = ("n_probands", "n_families", "inh_de_novo_confirmed", "inh_inherited")
FIELDS = (*COUNTS, "phenotype_systems", "same_family_as_prior_report")  # asked only of an `ok` record
JUDGED = (*IDENTITY, *FIELDS)
# Each question's field in the extraction schema.
AS_NAMED = {"gene": "gene", "as_written": "variant_as_written", "hgvs_c": "variant_hgvs_c", "hgvs_p": "variant_hgvs_p",
            "n_probands": "n_probands", "n_families": "n_families",
            "inh_de_novo_confirmed": "n_probands_de_novo_confirmed", "inh_inherited": "n_probands_inherited",
            "phenotype_systems": "phenotype_systems", "same_family_as_prior_report": "reported_family_before"}
# Questions no longer put to the person, nor scored. `phenotype_systems`, since
# 2026-12-05: the quotes are chosen to support the variant and the counts, so
# the symptoms are mostly not on the page, and the vocabulary is specialist.
# Labels given earlier keep their answers; `fields_digest` still covers the field.
NOT_ASKED = frozenset({"phenotype_systems"})
# Regions that mean Claude read more than the title and abstract.
FULL_TEXT = frozenset({"body", "supplement", "figure_transcript"})

RECALL_WITH = 13     # papers with records, read in full
RECALL_WITHOUT = 7   # extracted papers with no record
MIN_CANDIDATE = 5    # shorter matches ("c.1") are truncations, not designations
CONTEXT_MAX = 1200   # characters of paragraph shown around a quote

ABOUT = ("Machine-extracted records, extracted from published papers by Claude, laid out for a person to "
         "spot-check; the spot-check rate is what this review measures. Each quote is shown with a short passage "
         "of its paper for context, never the whole article. For research use only; not clinical advice.")


class LabelsError(RuntimeError):
    """Refused: nothing was written."""


# ------------------------------------------------------------------ shared


@dataclass
class Record:
    key: str
    pmid: str
    raw: dict        # as stored, which the key and the digest are computed from
    variant: dict    # in the schema's current shape
    extraction: dict

    @property
    def digest(self) -> str:
        return fields_digest(self.raw)


def fields_digest(raw: dict) -> str:
    """The judged fields of a record as stored, `phenotype_systems` included, which `record_key` leaves out."""
    return sha256_json({k: raw.get(k if is_v1(raw) else AS_NAMED[k]) for k in JUDGED})


def _records_of(x: dict) -> dict[str, Record]:
    return {r.key: Record(key=r.key, pmid=x["pmid"], raw=r.raw, variant=r.variant, extraction=x)
            for r in rows_mod.records(x)}


def current_records(st: Settings) -> dict[str, Record]:
    """Every current record by key, by the shared rule for what is current."""
    out: dict[str, Record] = {}
    for x in rows_mod.latest_extractions(st.extractions, st.extract_model):
        out.update(_records_of(x))
    return out


def _asked(variant: dict) -> dict:
    """What a person was asked of a record, as it answers: 0 and "does not say" are one answer here, since prompt
    v1 could not tell them apart."""
    return {**{k: variant.get(AS_NAMED[k]) or 0 for k in COUNTS},
            "same_family_as_prior_report": variant.get("reported_family_before") == "yes"}


def successors(st: Settings, records: dict[str, Record] | None = None) -> dict[str, str]:
    """Each superseded record that a current one restates, as old key to new.

    A key hashes the quotes and the notes, so re-extracting a paper re-keys every record in it, and a person's
    verdict was on neither. A record is restated when the paper's text is the same, exactly one current record of the
    paper is the same variant of the same gene (`normalize.record_keys`), it is the only old one of that extraction
    that is, and every field a person is asked about has the same answer. Anything less, and the verdict is on a
    record that no longer exists.
    """
    records = current_records(st) if records is None else records
    answers = load_answers(st.normalized)
    now: dict[str, list[Record]] = {}
    for r in records.values():
        now.setdefault(r.pmid, []).append(r)

    def keyed(rs: list[Record]) -> list[tuple[Record, set[str]]]:
        build = paper_build([r.variant for r in rs], answers)
        return [(r, record_keys(r.variant, answers, build)) for r in rs]

    new = {pmid: keyed(rs) for pmid, rs in now.items()}
    out: dict[str, str] = {}
    for x in sorted(jsonl.read(st.extractions), key=lambda x: x.get("written_at", "")):
        if x.get("error") or x.get("requested_model") != st.extract_model or x["pmid"] not in new:
            continue
        old = keyed([r for r in _records_of(x).values()])
        for r, ks in old:
            if r.key in records:
                continue
            hits = [n for n, nks in new[x["pmid"]] if n.variant["gene"] == r.variant["gene"] and ks & nks]
            if (len(hits) == 1 and hits[0].extraction["text_sha256"] == x["text_sha256"]
                    and sum(bool(ks & oks) and o.variant["gene"] == r.variant["gene"] for o, oks in old) == 1
                    and _asked(hits[0].variant) == _asked(r.variant)):
                out[r.key] = hits[0].key
    return out


def _when(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp)


def _newest(rows: Iterable[dict], key) -> dict:
    out: dict = {}
    for r in sorted(rows, key=lambda r: (_when(r["annotated_at"]), r["written_at"])):
        out[key(r)] = r
    return out


def record_labels(st: Settings) -> dict[tuple[str, str, str], dict]:
    return _newest(jsonl.read(st.labels_dir / RECORDS),
                   lambda r: (r["record_key"], r["text_sha256"], r["prompt_version"]))


def _paper_key(r: dict) -> tuple[str, str]:
    return r["pmid"], r["text_sha256"]


def current_verdicts(st: Settings, records: dict[str, Record] | None = None) -> dict[str, dict]:
    """The person's verdict on each record as it now stands, by its current key: one given on this very record (same
    key, text, prompt and judged fields), else one given on a record it restates (`successors`). A verdict on
    anything else counts for nothing."""
    records = current_records(st) if records is None else records
    given = record_labels(st)
    moved = successors(st, records) if any(k not in records for k, _, _ in given) else {}
    out, carried = {}, {}
    for (key, sha, pv), g in given.items():
        r = records.get(key)
        if r and r.extraction["text_sha256"] == sha and r.extraction["prompt_version"] == pv \
                and r.digest == g["fields_digest"]:
            out[key] = g
        elif (n := records.get(moved.get(key, ""))) and n.extraction["text_sha256"] == sha:
            carried[n.key] = g
    return {**carried, **out}


def checked_keys(st: Settings, records: dict[str, Record] | None = None) -> set[str]:
    """Records a person read and judged to be a carrier record, as they now stand:
    what the release may count as checked. A record the person rejected is held
    back (`rows.PERSON_REJECTS`), and one they abstained on was not checked."""
    return {k for k, g in current_verdicts(st, records).items() if g["judgment"] == "ok"}


def _paper(st: Settings, extraction: dict, cache: dict) -> dict:
    """The paper's text and regions from its own snapshot, checked against the
    hash the extraction was made from."""
    snap = extraction.get("snapshot") or ""
    if snap not in cache:
        cache[snap] = {r["pmid"]: r for r in jsonl.read(st.snapshot_root / snap / "papers.jsonl")}
    p = cache[snap].get(extraction["pmid"])
    if p is None:
        raise LabelsError(f"{extraction['pmid']}: not in snapshot {snap!r}; its text is needed to review it")
    if sha256_text(p["text"]) != extraction["text_sha256"]:
        raise LabelsError(f"{extraction['pmid']}: snapshot {snap!r} text no longer matches the extraction's hash")
    return p


def _regions(paper: dict) -> list[TextRegion]:
    return [TextRegion(**d) for d in paper.get("regions") or []]


def _challenge(st: Settings) -> dict:
    return rows_mod.current_challenges(
        jsonl.read_tolerant(st.curated_dir / "challenges.jsonl", what="challenges"), st.extract_model)


def reported_misses(extraction: dict, challenges: dict) -> list[str]:
    """What the current challenge of these records says they missed."""
    ch = rows_mod.challenge_for(extraction, challenges) or {}
    return list((ch.get("challenge") or {}).get("missed_variants") or [])


# ------------------------------------------------------------------ sample


def sample(st: Settings, *, seed: int) -> dict:
    """Draw both queues once. Refuses if a sample exists: redrawing after
    seeing results would make the sample a choice, and `check` refuses an
    edit to one already committed."""
    from col4a1a2.publish import gather

    path = st.labels_dir / SAMPLE
    if path.exists():
        raise LabelsError(f"{path} exists; a sample is drawn once")
    rnd = random.Random(seed)
    records = current_records(st)

    extractions = sorted(rows_mod.latest_extractions(st.extractions, st.extract_model), key=lambda x: x["pmid"])
    n = {x["pmid"]: len(rows_mod.records(x)) for x in extractions}
    largest = max(n, key=lambda p: (n[p], p)) if n else None
    with_records = sorted(p for p, k in n.items() if k and p != largest)
    without = sorted(p for p, k in n.items() if not k)
    strata = {"with_records": sorted(rnd.sample(with_records, min(RECALL_WITH, len(with_records)))),
              "without_records": sorted(rnd.sample(without, min(RECALL_WITHOUT, len(without))))}
    recall = strata["with_records"] + strata["without_records"]

    published = sorted(e["record_key"] for e in gather(st).evidence)
    rnd.shuffle(published)

    def figure_sourced(r: Record) -> bool:
        return rows_mod.is_figure_sourced(r.variant, r.extraction.get("grounding") or {})

    rest = sorted(k for k in records if k not in set(published))
    groups = [[k for k in rest if records[k].pmid in recall],
              [k for k in rest if records[k].pmid not in recall and figure_sourced(records[k])],
              [k for k in rest if records[k].pmid not in recall and not figure_sourced(records[k])]]
    for g in groups:
        rnd.shuffle(g)
    doc = {
        "_about": (f"Drawn once with seed {seed}. Records: every published record in random order, then the "
                   "unpublished: the recall papers' first, then figure-sourced, then the rest. Papers for recall: "
                   f"a stratified sample read in full; the paper with the most records ({largest}, "
                   f"{n.get(largest, 0)}) is left out of the recall strata so one paper cannot dominate them."),
        "seed": seed,
        "published": published,
        "unpublished": [k for g in groups for k in g],
        "recall_pmids": recall,
        "recall_strata": strata,
        "eligible": {x["pmid"]: x["text_sha256"] for x in extractions},
        "written_at": dt.datetime.now(dt.UTC).isoformat(),
    }
    schemas.write_document(path, doc)
    return doc


def load_sample(st: Settings) -> dict:
    path = st.labels_dir / SAMPLE
    if not path.exists():
        raise LabelsError(f"no sample yet; run `col4a1a2-dev labels sample --seed N` first ({path})")
    doc = json.loads(path.read_text(encoding="utf-8"))
    schemas.validate(path, doc)
    return doc


# ------------------------------------------------------------------ export


def _token_end(text: str, start: int, i: int) -> int:
    """Extend a pattern's prefix match to the end of the designation it starts,
    leaving off trailing punctuation and a closing bracket it did not open.
    A colon or slash ends it: "c.424delG:p.(...)" is two designations."""
    while i < len(text) and not text[i].isspace() and text[i] not in ",;:/":
        i += 1
    while i > start + 1 and (text[i - 1] in ".-_" or
                             (text[i - 1] == ")" and text[start:i].count(")") > text[start:i].count("("))):
        i -= 1
    return i


def candidates(text: str, regions: list[TextRegion], variants: list[dict], reported: list[str]) -> list[str]:
    """Strings a person should look at: variant-like strings outside every
    mention of every record, plus the challenge's reported misses that occur
    in the text. Distinct, in order of first appearance. Offered, never counted."""
    # Every mention of every record, so a later mention of a recorded variant
    # is not taken for a variant nobody recorded.
    names = sorted({v[AS_NAMED[f]] for v in variants for f in IDENTITY[1:] if v.get(AS_NAMED[f])})
    covered = [(a, b) for name in names for a, b, _ in locate_all(name, text, regions)]
    found: list[tuple[int, str]] = []
    end_of_last = -1
    for m in HGVS_LIKE.finditer(text):
        start = m.start()
        if start < end_of_last:
            continue  # the pattern matching again inside the designation just taken
        end = _token_end(text, start, m.end())
        end_of_last = end
        if end - start < MIN_CANDIDATE or any(a < end and start < b for a, b in covered):
            continue
        found.append((start, text[start:end]))
    for r in reported:
        if hits := locate_all(r, text, regions):
            found.append((hits[0][0], text[hits[0][0]:hits[0][1]]))
    out: dict[str, str] = {}
    for _, s in sorted(found):
        out.setdefault(normalise(s), s)
    return list(out.values())


TABLE_MARK = "[TABLE]"  # how `sources/fulltext.py` opens a table: caption line, then the header row
CELL = " | "           # how a parsed table, a spreadsheet or a figure transcript separates cells


def context(text: str, start: int, end: int, region: TextRegion | None) -> str:
    """The paragraph holding text[start:end], within its region, cut to about
    CONTEXT_MAX characters centred on the quote when it is longer."""
    lo, hi = (region.start, region.end) if region else (0, len(text))
    a = text.rfind("\n\n", lo, start)
    a = lo if a < 0 else a + 2
    b = text.find("\n\n", end, hi)
    b = hi if b < 0 else b
    width = max(CONTEXT_MAX, end - start)
    if b - a > width:
        a0 = min(max(a, start - (width - (end - start)) // 2), b - width)
        a, b = _snap(text, a0, start, a), _snap(text, a0 + width, end, b, back=True)
    return text[a:b].strip()


def table_head(text: str, start: int, end: int, region: TextRegion | None) -> tuple[str, str, str]:
    """For a quote inside a parsed table: the caption, the header row, and the
    whole source row(s) the quote falls in. ("", "", "") otherwise.

    A row means nothing without its columns, and a quote may hold only part
    of one, so the page lines up the whole row against the header, and only
    when their cells match one to one. The table is the nearest `TABLE_MARK`
    above the quote with no blank line between: a caption may run over
    several lines, and a section line or a wrapped cell may sit between the
    header and the row. The header is the first `CELL`-separated line after
    the caption with two or more filled cells, which skips a spreadsheet's
    title rows. A figure transcript has no mark, and its "rows" are printed
    labels, so it gets nothing. A quote that starts on the header line gets
    nothing either: it carries its own."""
    lo, hi = (region.start, region.end) if region else (0, len(text))
    at = max(lo, text.rfind("\n", lo, start) + 1)
    stop = text.find("\n", max(at, end - 1), hi)
    row = text[at:hi if stop < 0 else stop]
    mark = text.rfind(TABLE_MARK, lo, at)
    if CELL not in row or mark < 0 or (mark > lo and text[mark - 1] != "\n") or "\n\n" in text[mark:at]:
        return "", "", ""
    lines = text[mark:at].split("\n")[:-1]
    caption = [lines[0][len(TABLE_MARK):].strip()]
    for line in lines[1:]:
        if CELL not in line:
            caption.append(line.strip())
        elif sum(bool(c.strip()) for c in line.split(CELL)) >= 2:
            return " ".join(c for c in caption if c), line, row
    return "", "", ""


def _snap(text: str, cut: int, keep: int, edge: int, *, back: bool = False) -> int:
    """Move a cut inward to the nearest line break, or else space, so the
    context does not open or close mid-word or mid-row; never past the quote."""
    if cut == edge:
        return cut
    for sep in ("\n", " "):
        i = text.rfind(sep, keep, cut) if back else text.find(sep, cut, keep)
        if i >= 0 and abs(i - cut) <= CONTEXT_MAX // 4:
            return i if back else i + 1
    return cut


def _urls(pmid: str, pmcid: str) -> tuple[str, str]:
    pmc = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmcid}/" if pmcid else ""
    return pmc, f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"


@dataclass
class Exported:
    path: Path
    records: int = 0
    stale: int = 0
    quotes: int = 0
    ungrounded: int = 0
    papers: int = 0
    hidden: int = 0  # records of recall papers, kept off the Records tab so the papers stay blind


def page(st: Settings) -> tuple[dict, Exported]:
    """The review page's data. Claude's counts, inheritance and phenotypes are
    never in it: the person enters them blind. Nor is anything that shows
    Claude's list for a recall paper: its records stay off the Records tab
    (their queue positions are kept, so labels already given still line up),
    and the paper carries no record keys or candidate strings."""
    from col4a1a2.publish import gather

    s = load_sample(st)
    records = current_records(st)
    # Citation, PMCID, figure-sourcing and abstract-only as the release computes them.
    evidence = {e["record_key"]: e for e in gather(st, include_all=True).evidence}
    cache: dict = {}
    out = Exported(path=Path())

    page_records = []
    moved = successors(st, records)
    queue = [(name, moved.get(k, k)) for name in ("published", "unpublished") for k in s[name]]
    recall = set(s["recall_pmids"])
    for position, (stratum, key) in enumerate(queue):
        r, e = records.get(key), evidence.get(key)
        if r is None or e is None:
            out.stale += 1
            continue
        if r.pmid in recall:
            out.hidden += 1
            continue
        p = _paper(st, r.extraction, cache)
        regions = _regions(p)
        quotes = []
        for q in r.variant.get("evidence_quotes") or []:
            out.quotes += 1
            hit = locate(q, p["text"], regions)
            out.ungrounded += hit is None
            caption, header, row = table_head(p["text"], *hit) if hit else ("", "", "")
            quotes.append({"quote": q, "context": context(p["text"], *hit) if hit else "",
                           "table_caption": caption, "table_header": header, "table_row": row})
        pmc, pubmed = _urls(r.pmid, e.get("pmcid") or "")
        page_records.append({
            "record_key": key, "queue": stratum, "position": position, "pmid": r.pmid,
            "citation": e.get("citation") or "", "pmc_url": pmc, "pubmed_url": pubmed,
            **{k: r.variant.get(AS_NAMED[k]) or "" for k in IDENTITY},
            "figure_sourced": bool(e.get("figure_sourced")), "abstract_only": bool(e.get("abstract_only")),
            "quotes": quotes,
        })
        out.records += 1

    by_pmid = {x["pmid"]: x for x in rows_mod.latest_extractions(st.extractions, st.extract_model)}
    by_paper: dict[str, dict] = {}
    for e in evidence.values():
        by_paper.setdefault(e["pmid"], e)
    page_papers = []
    for pmid in s["recall_pmids"]:
        x = by_pmid.get(pmid)
        if x is None or x["text_sha256"] != s["eligible"].get(pmid):
            out.stale += 1
            continue
        p = _paper(st, x, cache)
        pmc, pubmed = _urls(pmid, x.get("pmcid") or "")
        page_papers.append({
            "pmid": pmid, "citation": (by_paper.get(pmid) or {}).get("citation") or p.get("citation") or "",
            "pmc_url": pmc, "pubmed_url": pubmed,
            "scope": "full_text" if FULL_TEXT & {r.kind for r in _regions(p)} else "abstract",
        })
        out.papers += 1

    doc = {"_about": ABOUT, "generated_from": s["written_at"],
           "judgments": list(schemas.JUDGMENTS), "records": page_records, "papers": page_papers}
    return doc, out


def export(st: Settings, out: Path | None = None) -> Exported:
    path = out or st.review_dir / PAGE
    doc, counts = page(st)
    # Validated here whatever the file is called; write_document validates only known names.
    schemas.LabelsPage.model_validate(doc)
    path.parent.mkdir(parents=True, exist_ok=True)
    schemas.write_document(path, doc)
    counts.path = path
    return counts


# ------------------------------------------------------------------ import


@dataclass
class Imported:
    records: list[dict] = field(default_factory=list)
    missed: list[dict] = field(default_factory=list)
    papers: list[dict] = field(default_factory=list)
    unchanged: int = 0


def _same(a: dict, b: dict) -> bool:
    return {k: v for k, v in a.items() if k != "written_at"} == {k: v for k, v in b.items() if k != "written_at"}


def _record_row(g: schemas.LabelsFileRecord, r: Record, now: str, errors: list[str]) -> dict | None:
    where = f"record {g.record_key}"
    n_errors = len(errors)
    # The fields describe a carrier record; for any other judgment there is none,
    # so they are neither required nor stored nor scored, and nor is abstaining on them.
    asked = set(schemas.ABSTAINABLE) - NOT_ASKED if g.judgment == "ok" else {"variant"}
    abstained = set(g.abstained) & asked
    answers = {"variant": g.variant_ok, **{k: getattr(g, k) for k in FIELDS}}
    for k in sorted(asked, key=schemas.ABSTAINABLE.index):
        if k in abstained and answers[k] is not None:
            errors.append(f"{where}: `{k}` is both answered and abstained on")
        elif k not in abstained and answers[k] is None:
            need = {"variant": "say whether the variant is right"}.get(
                k, "needs a whole number" if k in COUNTS else "unanswered")
            errors.append(f"{where}: `{k}` {need}, or abstain on it")
    if g.variant_ok is False and not g.hgvs_fix.strip():
        errors.append(f"{where}: the variant is marked wrong; give the right one in `hgvs_fix`")
    if unknown := set(g.phenotype_systems or []) - set(PHENOTYPE_SYSTEMS):
        errors.append(f"{where}: unknown phenotype systems {sorted(unknown)}")
    row = {"pmid": r.pmid, "record_key": r.key, "text_sha256": r.extraction["text_sha256"],
           "prompt_version": r.extraction["prompt_version"], "fields_digest": r.digest,
           "variant_ok": g.variant_ok, "hgvs_fix": g.hgvs_fix.strip() if g.variant_ok is False else "",
           "judgment": g.judgment, "note": g.note.strip(), "annotated_at": g.annotated_at, "written_at": now}
    if abstained:
        row["abstained"] = sorted(abstained, key=schemas.ABSTAINABLE.index)
    if g.judgment == "ok":
        row.update({k: getattr(g, k) for k in COUNTS},
                   phenotype_systems=None if g.phenotype_systems is None else sorted(set(g.phenotype_systems)),
                   same_family_as_prior_report=g.same_family_as_prior_report)
    return row if len(errors) == n_errors else None


def _miss_rows(g: schemas.LabelsFilePaper, x: dict, paper: dict, offered: list[str], reported: list[str],
               keys: dict[str, set[str]], genes: set[str], now: str, errors: list[str]) -> tuple[dict, dict] | None:
    """Sort what the person found into records they also found and misses.
    `keys` maps each of the paper's record keys to what it can be matched on
    (`normalize.record_keys`); an entry matching none is a miss, and a miss must
    occur in the text as written. An entry that names no gene is read as the
    gene of the paper's records; in a paper with records in both, as whichever
    gene's records it matches, and it must name the gene if it matches both."""
    where = f"paper {g.pmid}"
    n_errors = len(errors)
    text, regions = paper["text"], _regions(paper)
    default = next(iter(genes)) if len(genes) == 1 else None

    def readings(c: str) -> list[set[str]]:
        """A designation's keys under each gene it could be: the one it names,
        the paper's one gene, or, in a paper with records in both, either."""
        if default is None and genes and written_gene(c) is None:
            return [designation_keys(c, gn) for gn in sorted(genes)]
        return [designation_keys(c, default)]
    offered_k = [set().union(*readings(c)) for c in offered]
    reported_k = [set().union(*readings(c)) for c in reported]
    misses: dict[str, dict] = {}
    found: set[str] = set()
    found_as_written: list[str] = []
    for m in g.found:
        name = normalise(m)
        if not name or name in misses:
            continue
        if len(m) > schemas.MISS_MAX:
            errors.append(f"{where}: an entry is {len(m)} characters; give the designation, not the sentence")
            continue
        read = readings(m)
        matched = [[k for k, ks in keys.items() if ks & mine] for mine in read]
        if sum(bool(h) for h in matched) > 1:
            errors.append(f"{where}: {m!r} matches records in both genes; name the gene, as in 'COL4A1 {m}'")
            continue
        mine = set().union(*read)
        if hits := [k for h in matched for k in h]:
            found.update(hits)
            found_as_written.append(m)
            continue
        hits = locate_all(m, text, regions)
        if not hits:
            errors.append(f"{where}: {m!r} does not occur in the paper's text; copy it as the paper writes it")
            continue
        start, end, region = hits[0]
        misses[name] = {"as_written": text[start:end], "start": start, "end": end,
                        "region": (f"{region.kind}:{region.label}" if region.label else region.kind) if region else "",
                        "offered": any(ks & mine for ks in offered_k),
                        "reported": any(ks & mine for ks in reported_k)}
    if len(errors) > n_errors:
        return None
    # The challenge's reports that a person could have found: in the text, one per variant.
    grounded = [ks for c, ks in zip(reported, reported_k) if locate_all(c, text, regions)]
    sha = x["text_sha256"]
    return ({"pmid": g.pmid, "text_sha256": sha, "misses": sorted(misses.values(), key=lambda m: m["start"]),
             "found_records": sorted(found), "found_as_written": found_as_written,
             "n_reported": len(same_variant_groups(grounded)),
             "annotated_at": g.annotated_at, "written_at": now},
            {"pmid": g.pmid, "text_sha256": sha, "complete": g.complete, "note": g.note.strip(),
             "annotated_at": g.annotated_at, "written_at": now})


def import_labels(st: Settings, path: Path) -> Imported:
    """Turn the page's labels file into rows. Every entry is checked before
    anything is written: one bad answer refuses the whole file."""
    try:
        got = schemas.LabelsFile.model_validate_json(path.read_bytes())
    except ValidationError as e:
        first = e.errors()[0]
        raise LabelsError(f"{path}: not a labels file ({'.'.join(map(str, first['loc']))}: {first['msg']})") from None
    s = load_sample(st)
    records = current_records(st)
    moved = successors(st, records)
    queued = {moved.get(k, k) for name in ("published", "unpublished") for k in s[name]}
    now = dt.datetime.now(dt.UTC).isoformat()
    errors: list[str] = []
    out = Imported()
    have_records = record_labels(st)
    have_missed = _newest(jsonl.read(st.labels_dir / MISSED), _paper_key)
    have_papers = _newest(jsonl.read(st.labels_dir / PAPERS), _paper_key)

    def fresh(row: dict, have: dict, key: tuple, what: str) -> bool:
        old = have.get(key)
        if old is None:
            return True
        if _when(old["annotated_at"]) > _when(row["annotated_at"]):
            errors.append(f"{what}: this file's label ({row['annotated_at']}) is older than the one "
                          f"imported already ({old['annotated_at']}); save the labels again")
            return False
        if _same(old, row):
            out.unchanged += 1
            return False
        return True

    seen: set[str] = set()
    for g in got.records:
        where = f"record {g.record_key}"
        if g.record_key in seen:
            errors.append(f"{where} appears twice in this file")
            continue
        seen.add(g.record_key)
        if g.record_key not in queued:
            errors.append(f"{where} is not in the sample")
            continue
        r = records.get(g.record_key)
        if r is None:
            errors.append(f"{where} is no longer a current record (re-extracted since the page was made); "
                          "its label cannot be tied to what was reviewed")
            continue
        row = _record_row(g, r, now, errors)
        if row and fresh(row, have_records, (row["record_key"], row["text_sha256"], row["prompt_version"]), where):
            out.records.append(row)

    challenges = _challenge(st)
    by_pmid = {x["pmid"]: x for x in rows_mod.latest_extractions(st.extractions, st.extract_model)}
    answers = load_answers(st.normalized)
    cache: dict = {}
    seen = set()
    for g in got.papers:
        where = f"paper {g.pmid}"
        if g.pmid in seen:
            errors.append(f"{where} appears twice in this file")
            continue
        seen.add(g.pmid)
        if g.pmid not in s["recall_pmids"]:
            errors.append(f"{where} is not in the sample")
            continue
        x = by_pmid.get(g.pmid)
        if x is None or x["text_sha256"] != s["eligible"].get(g.pmid):
            errors.append(f"{where} no longer has a current extraction of the text it was sampled with")
            continue
        p = _paper(st, x, cache)
        reported = reported_misses(x, challenges)
        variants = rows_mod.variants(x)
        offered = candidates(p["text"], _regions(p), variants, reported)
        build = paper_build(variants, answers)
        keys = {r.key: record_keys(r.variant, answers, build) for r in rows_mod.records(x)}
        genes = {v["gene"] for v in variants if v.get("gene")}
        rows = _miss_rows(g, x, p, offered, reported, keys, genes, now, errors)
        if rows:
            missed, paper = rows
            if fresh(missed, have_missed, _paper_key(missed), f"{where} misses"):
                out.missed.append(missed)
            if fresh(paper, have_papers, _paper_key(paper), where):
                out.papers.append(paper)

    # Validate every row before writing any, so a bad one refuses the file.
    for name, rows in ((RECORDS, out.records), (MISSED, out.missed), (PAPERS, out.papers)):
        for r in rows:
            try:
                schemas.validate(name, r)
            except ValidationError as e:
                first = e.errors()[0]
                errors.append(f"{r.get('record_key') or r['pmid']}: {'.'.join(map(str, first['loc']))}: "
                              f"{first['msg']}")
    if errors:
        raise LabelsError("refused, nothing written:\n  " + "\n  ".join(errors))
    # Data before index: records and misses first, the paper rows that say a
    # paper was read last.
    for name, rows in ((RECORDS, out.records), (MISSED, out.missed), (PAPERS, out.papers)):
        for r in rows:
            jsonl.append(st.labels_dir / name, r)
    return out


# ------------------------------------------------------------------ score


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if not n:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (c - h) / d), min(1.0, (c + h) / d)


def _abstained(g: dict) -> list[str]:
    """Questions still asked that the person abstained on; an abstention on a
    retired question (`NOT_ASKED`) excludes nothing."""
    return [f for f in g.get("abstained") or () if f not in NOT_ASKED]


def published(record: Record, challenges: dict) -> dict:
    """The record's fields as the release publishes them, each count the checked review left unsettled emptied
    (`rows.withhold`), as `release build` does."""
    challenge = rows_mod.challenge_for(record.extraction, challenges)
    out = dict(record.variant)
    rows_mod.withhold(out, rows_mod.fields_unsettled(record.key, challenge, record.variant))
    return out


def withheld(variant: dict) -> list[str]:
    """The compared counts the release publishes empty in `variant` (`published`): it claims nothing there."""
    return [k for k in COUNTS if variant.get(AS_NAMED[k]) is None]


def compare(variant: dict, g: dict) -> dict[str, bool]:
    """Field by field, whether a record, as the release publishes it (`published`), says what the person read.
    Only meaningful for an `ok` judgment, the only one with fields to compare.
    A question the person abstained on is left out: there is nothing to compare. So is a count the release
    publishes empty (`withheld`): an empty field claims nothing, so it can be neither right nor wrong."""
    out = {"variant": g["variant_ok"]}
    out.update({k: variant[AS_NAMED[k]] == g[k] for k in COUNTS if k not in withheld(variant)})
    out["same_family_as_prior_report"] = (variant.get("reported_family_before") == "yes") \
        == g["same_family_as_prior_report"]
    return {k: v for k, v in out.items() if k not in set(g.get("abstained") or ())}


def _supplement_only(r: Record, text: str, regions: list) -> bool:
    """Whether the record's variant is named only in a supplement, outside what
    the person was asked to read. Where the designation is named decides it, not
    where the quotes are: a record's quotes may include a general sentence from
    the abstract that names no variant."""
    kinds = set()
    for f in ("variant_as_written", "variant_hgvs_c", "variant_hgvs_p"):
        if name := (r.variant.get(f) or "").strip():
            kinds |= {h[2].kind if h[2] else None for h in locate_all(name, text, regions)}
    return bool(kinds) and kinds <= {"supplement"}


def record_strata(st: Settings) -> tuple[dict[str, dict], list[tuple[str, str]]]:
    """The sample's record strata, scored field by field, and every field disagreement.

    Tracked files only (the sample, the labels and the extractions), so
    `release build` can state the figure; recall, which reads the papers'
    texts, stays in `score`.
    """
    s = load_sample(st)
    records = current_records(st)
    by_key = current_verdicts(st, records)
    challenges = _challenge(st)
    moved = successors(st, records)
    strata = {}
    disagreements = []
    for name in ("published", "unpublished"):
        keys = [k for k in (moved.get(k, k) for k in s[name]) if k in by_key]
        judged = [k for k in keys if by_key[k]["judgment"] != "unresolvable"]
        ok = [k for k in judged if by_key[k]["judgment"] == "ok"]
        # A record with any abstained answer cannot be called all right or all
        # wrong, so it leaves the precision denominator; its answered fields still count.
        partial = [k for k in ok if _abstained(by_key[k])]
        whole = [k for k in judged if k not in set(partial)]
        right_n: dict[str, int] = {}
        asked_n: dict[str, int] = {}
        abstained_n: dict[str, int] = {}
        withheld_n: dict[str, int] = {}
        correct = silent = 0
        for k in ok:
            shown = published(records[k], challenges)
            cmp = compare(shown, by_key[k])
            for f in _abstained(by_key[k]):
                abstained_n[f] = abstained_n.get(f, 0) + 1
            for f in withheld(shown):
                if f not in set(by_key[k].get("abstained") or ()):
                    withheld_n[f] = withheld_n.get(f, 0) + 1
            for f, right in cmp.items():
                right_n[f] = right_n.get(f, 0) + right
                asked_n[f] = asked_n.get(f, 0) + 1
                if not right:
                    disagreements.append((k, f))
            agrees = k not in set(partial) and all(cmp.values())
            correct += agrees
            silent += agrees and any(by_key[k][f] for f in withheld(shown))
        lo, hi = wilson(correct, len(whole))
        strata[name] = {
            "queued": len(s[name]), "reviewed": len(keys), "unresolvable": len(keys) - len(judged),
            "with_abstentions": len(partial),
            "judgments": {j: sum(by_key[k]["judgment"] == j for k in keys) for j in schemas.JUDGMENTS},
            # Of those, the ones that agree only because the release claims nothing: a count the person read in the
            # paper is published empty. Said beside the figure, or leaving more empty would look like getting more right.
            "correct_but_left_empty": silent,
            "all_fields_correct": correct, "judged_whole": len(whole), "judged_whole_keys": sorted(whole),
            "precision": correct / len(whole) if whole else None,
            "interval_95": [round(lo, 3), round(hi, 3)],
            "field_correct": {f: f"{n} of {asked_n[f]}" for f, n in right_n.items()},
            "field_abstained": abstained_n,
            # Counts the release publishes empty, left out of the comparison rather than scored as the
            # extractor's number; the record stays judged on the fields the release does claim.
            "field_withheld": withheld_n,
            "papers": len({by_key[k]["pmid"] for k in keys}),
        }
    return strata, disagreements


def score(st: Settings) -> dict:
    s = load_sample(st)
    records = current_records(st)
    stale = len(record_labels(st)) - len(current_verdicts(st, records))
    strata, disagreements = record_strata(st)

    # Recall is measured against the person's own blind list: each entry either
    # matched one of Claude's records at import (`found_records`) or is a miss. So a
    # paper scores once it is marked complete, whether or not its records have
    # record labels. Distinct variants on both sides: a paper names a variant many
    # times, and neither a record nor a miss is a mention. Scope is the article:
    # a record grounded only in a supplement is left out of the reader's count.
    missed = _newest(jsonl.read(st.labels_dir / MISSED), _paper_key)
    papers = _newest(jsonl.read(st.labels_dir / PAPERS), _paper_key)
    by_pmid = {x["pmid"]: x for x in rows_mod.latest_extractions(st.extractions, st.extract_model)}
    answers = load_answers(st.normalized)
    found = miss_offered = miss_not = reported_real = reported_offered = 0
    reader_found = reader_of = supplement_only = 0
    done, waiting, changed, listed = [], [], [], []
    by_scope: dict[str, int] = {}
    moved = successors(st, records)
    cache: dict = {}
    for pmid in s["recall_pmids"]:
        sha = s["eligible"][pmid]
        # The reading was of one text and is matched to the records extracted
        # from it. A paper since re-extracted from another text, or with no
        # current extraction, is set apart: scored, its new records would all
        # read as never found.
        if (by_pmid.get(pmid) or {}).get("text_sha256") != sha:
            changed.append(pmid)
            continue
        paper, row = papers.get((pmid, sha)), missed.get((pmid, sha))
        if not (paper and paper["complete"] and row is not None and "found_records" in row):
            waiting.append(pmid)
            continue
        done.append(pmid)
        mine = [r for r in records.values() if r.pmid == pmid]
        text = _paper(st, by_pmid[pmid], cache)
        regions = _regions(text)
        scope = "full_text" if FULL_TEXT & {r.kind for r in regions} else "abstract"
        by_scope[scope] = by_scope.get(scope, 0) + 1
        got = {moved.get(k, k) for k in row["found_records"]} & {r.key for r in mine}
        # Two records of one variant (two families, say) are one variant found.
        build = paper_build(rows_mod.variants(by_pmid[pmid]), answers)
        found += len(same_variant_groups([record_keys(r.variant, answers, build) for r in mine if r.key in got]))
        for r in mine:
            if r.key not in got and _supplement_only(r, text["text"], regions):
                supplement_only += 1
                continue
            reader_of += 1
            reader_found += r.key in got
        ms = row.get("misses") or []
        genes = {r.variant.get("gene") for r in mine} - {None}
        default = next(iter(genes)) if len(genes) == 1 else None
        for group in same_variant_groups([designation_keys(m["as_written"], default) for m in ms]):
            m = ms[group[0]]
            listed.append([pmid, m["as_written"]])
            miss_offered += m["offered"]
            miss_not += not m["offered"]
            reported_real += m["reported"]
        reported_offered += row["n_reported"]
    total = found + miss_offered + miss_not
    lo, hi = wilson(found, total)
    recall = {"papers_done": len(done), "papers_waiting": len(waiting), "papers_changed": len(changed),
              "papers_by_scope": by_scope,
              "found": found, "missed_in_candidates": miss_offered, "missed_outside_candidates": miss_not,
              "recall": found / total if total else None, "interval_95": [round(lo, 3), round(hi, 3)],
              "challenge_reports_real": f"{reported_real} of {reported_offered}",
              # How many of Claude's records the person found without seeing them: a check on
              # how thoroughly the papers were read, since recall is only as good as that reading.
              "reader_found_records": f"{reader_found} of {reader_of}", "supplement_only_records": supplement_only,
              "misses": listed,
              "scope": "variants the person found in the article text Claude read (abstract, or full text "
                       "without supplements) of the sampled papers"}
    return {"records": strata, "recall": recall, "stale_verdicts": stale, "disagreements": disagreements}
