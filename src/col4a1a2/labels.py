"""A person's labels of Claude's records: the reference precision and recall are measured against.

    uv run col4a1a2 labels sample --seed N    # draw the review queues, once
    uv run col4a1a2 labels export             # the review page's data, into data/review/
    uv run col4a1a2 labels import <file>      # what the page saved, appended to data/curated/labels/
    uv run col4a1a2 labels score              # precision and recall, printed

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
- **Papers**, for recall. A stratified sample read in full, listing every
  variant no record covers. Candidates are offered from `patterns.HGVS_LIKE`
  and from the challenge's grounded missed-variant reports, and `score`
  reports misses inside and outside them separately, so the candidates' own
  pull on what gets found is measured rather than hidden.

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
from col4a1a2.extract.challenge import record_key
from col4a1a2.extract.schema import PHENOTYPE_SYSTEMS
from col4a1a2.extract.verify import locate, locate_all, normalise
from col4a1a2.patterns import HGVS_LIKE
from col4a1a2.sources.fulltext import TextRegion

SAMPLE = "sample.json"
RECORDS = "record_labels.jsonl"
MISSED = "missed_labels.jsonl"
PAPERS = "paper_labels.jsonl"
PAGE = "labels-page.json"

# What the person checks, and so what `fields_digest` covers.
# `record_key` hashes SLIM_FIELDS, which leaves out phenotype_systems.
IDENTITY = ("gene", "as_written", "hgvs_c", "hgvs_p")
COUNTS = ("n_probands", "n_families", "inh_de_novo_confirmed", "inh_inherited")
FIELDS = (*COUNTS, "phenotype_systems", "same_family_as_prior_report")  # asked only of an `ok` record
JUDGED = (*IDENTITY, *FIELDS)

RECALL_WITH = 13     # papers with records, read in full
RECALL_WITHOUT = 7   # extracted papers with no record
MIN_CANDIDATE = 5    # shorter matches ("c.1") are truncations, not designations
CONTEXT_MAX = 1200   # characters of paragraph shown around a quote
MISS_MAX = 120       # a designation, not a sentence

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
    variant: dict
    extraction: dict

    @property
    def digest(self) -> str:
        return fields_digest(self.variant)


def fields_digest(variant: dict) -> str:
    return sha256_json({k: variant.get(k) for k in JUDGED})


def current_records(st: Settings) -> dict[str, Record]:
    """Every current record by key, by the shared rule for what is current."""
    out: dict[str, Record] = {}
    for x in rows_mod.latest_extractions(st.extractions, st.extract_model):
        for i, v in enumerate(x["extraction"].get("variants") or []):
            key = record_key(x["pmid"], i, v)
            out[key] = Record(key=key, pmid=x["pmid"], variant=v, extraction=x)
    return out


def phenotypes(v: dict) -> list[str]:
    return sorted(p.strip() for p in (v.get("phenotype_systems") or "").split(",") if p.strip())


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
    """The person's verdict on each record as it now stands: same key, text,
    prompt and judged fields. A verdict on a superseded record counts for nothing."""
    records = current_records(st) if records is None else records
    out = {}
    for (key, sha, pv), g in record_labels(st).items():
        r = records.get(key)
        if r and r.extraction["text_sha256"] == sha and r.extraction["prompt_version"] == pv \
                and r.digest == g["fields_digest"]:
            out[key] = g
    return out


def checked_keys(st: Settings, records: dict[str, Record] | None = None) -> set[str]:
    return set(current_verdicts(st, records))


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
    n = {x["pmid"]: len(x["extraction"].get("variants") or []) for x in extractions}
    largest = max(n, key=lambda p: (n[p], p)) if n else None
    with_records = sorted(p for p, k in n.items() if k and p != largest)
    without = sorted(p for p, k in n.items() if not k)
    strata = {"with_records": sorted(rnd.sample(with_records, min(RECALL_WITH, len(with_records)))),
              "without_records": sorted(rnd.sample(without, min(RECALL_WITHOUT, len(without))))}
    recall = strata["with_records"] + strata["without_records"]

    published = sorted(e["record_key"] for e in gather(st).evidence)
    rnd.shuffle(published)

    def figure_sourced(r: Record) -> bool:
        return r.variant["as_written"] in ((r.extraction.get("grounding") or {}).get("figure_sourced") or [])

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
        raise LabelsError(f"no sample yet; run `col4a1a2 labels sample --seed N` first ({path})")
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
    names = sorted({v.get(f) for v in variants for f in IDENTITY[1:] if v.get(f)})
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


def context(text: str, start: int, end: int, region: TextRegion | None) -> str:
    """The paragraph holding text[start:end], within its region, cut to about
    CONTEXT_MAX characters centred on the quote when it is longer."""
    lo, hi = (region.start, region.end) if region else (0, len(text))
    a = text.rfind("\n\n", lo, start)
    a = lo if a < 0 else a + 2
    b = text.find("\n\n", end, hi)
    b = hi if b < 0 else b
    width = max(CONTEXT_MAX, end - start)
    block = a
    if b - a > width:
        a0 = min(max(a, start - (width - (end - start)) // 2), b - width)
        a, b = _snap(text, a0, start, a), _snap(text, a0 + width, end, b, back=True)
    # A row means nothing without its columns: when the cut falls inside a
    # table, keep the caption and header row, and mark the rows left out.
    if a > block and text.startswith(TABLE_MARK, block):
        head = text[block:].split("\n", 2)[:2]
        return "\n".join(head) + "\n…\n" + text[a:b].strip()
    return text[a:b].strip()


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
    candidates: int = 0


def page(st: Settings) -> tuple[dict, Exported]:
    """The review page's data. Claude's counts, inheritance and phenotypes are
    never in it: the person enters them blind."""
    from col4a1a2.publish import gather

    s = load_sample(st)
    records = current_records(st)
    # Citation, PMCID, figure-sourcing and abstract-only as the release computes them.
    evidence = {e["record_key"]: e for e in gather(st, include_all=True).evidence}
    cache: dict = {}
    out = Exported(path=Path())

    page_records = []
    queue = [("published", k) for k in s["published"]] + [("unpublished", k) for k in s["unpublished"]]
    for position, (stratum, key) in enumerate(queue):
        r, e = records.get(key), evidence.get(key)
        if r is None or e is None:
            out.stale += 1
            continue
        p = _paper(st, r.extraction, cache)
        regions = _regions(p)
        quotes = []
        for q in r.variant.get("evidence_quotes") or []:
            out.quotes += 1
            hit = locate(q, p["text"], regions)
            out.ungrounded += hit is None
            quotes.append({"quote": q, "context": context(p["text"], *hit) if hit else ""})
        pmc, pubmed = _urls(r.pmid, e.get("pmcid") or "")
        page_records.append({
            "record_key": key, "queue": stratum, "position": position, "pmid": r.pmid,
            "citation": e.get("citation") or "", "pmc_url": pmc, "pubmed_url": pubmed,
            "gene": r.variant.get("gene") or "", "as_written": r.variant.get("as_written") or "",
            "hgvs_c": r.variant.get("hgvs_c") or "", "hgvs_p": r.variant.get("hgvs_p") or "",
            "figure_sourced": bool(e.get("figure_sourced")), "abstract_only": bool(e.get("abstract_only")),
            "quotes": quotes,
        })
        out.records += 1

    challenges = _challenge(st)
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
        variants = x["extraction"].get("variants") or []
        offered = candidates(p["text"], _regions(p), variants, reported_misses(x, challenges))
        out.candidates += len(offered)
        pmc, pubmed = _urls(pmid, x.get("pmcid") or "")
        page_papers.append({
            "pmid": pmid, "citation": (by_paper.get(pmid) or {}).get("citation") or p.get("citation") or "",
            "pmc_url": pmc, "pubmed_url": pubmed,
            "stratum": "with_records" if variants else "without_records",
            "record_keys": [record_key(pmid, i, v) for i, v in enumerate(variants)],
            "candidates": offered,
        })
        out.papers += 1

    doc = {"_about": ABOUT, "generated_from": s["written_at"], "phenotype_systems": dict(PHENOTYPE_SYSTEMS),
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
    asked = set(schemas.ABSTAINABLE) if g.judgment == "ok" else {"variant"}
    abstained = set(g.abstained) & asked
    answers = {"variant": g.variant_ok, **{k: getattr(g, k) for k in FIELDS}}
    for k in sorted(asked, key=schemas.ABSTAINABLE.index):
        if k in abstained and answers[k] is not None:
            errors.append(f"{where}: `{k}` is both answered and abstained on")
        elif k not in abstained and answers[k] is None:
            need = {"variant": "say whether the variant is right", "phenotype_systems":
                    "unanswered (an empty list means none)"}.get(k, "needs a whole number" if k in COUNTS else "unanswered")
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
               now: str, errors: list[str]) -> tuple[dict, dict] | None:
    where = f"paper {g.pmid}"
    n_errors = len(errors)
    text, regions = paper["text"], _regions(paper)
    offered_n = {normalise(c) for c in offered}
    reported_n = {normalise(c) for c in reported}
    misses: dict[str, dict] = {}
    for m in g.misses:
        name = normalise(m)
        if not name or name in misses:
            continue
        if len(m) > MISS_MAX:
            errors.append(f"{where}: a miss is {len(m)} characters; give the designation, not the sentence")
            continue
        hits = locate_all(m, text, regions)
        if not hits:
            errors.append(f"{where}: {m!r} does not occur in the paper's text; copy it as the paper writes it")
            continue
        start, end, region = hits[0]
        misses[name] = {"as_written": text[start:end], "start": start, "end": end,
                        "region": (f"{region.kind}:{region.label}" if region.label else region.kind) if region else "",
                        "offered": name in offered_n, "reported": name in reported_n}
    if len(errors) > n_errors:
        return None
    sha = x["text_sha256"]
    return ({"pmid": g.pmid, "text_sha256": sha, "misses": sorted(misses.values(), key=lambda m: m["start"]),
             "n_reported": len(reported_n), "annotated_at": g.annotated_at, "written_at": now},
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
    queued = set(s["published"]) | set(s["unpublished"])
    records = current_records(st)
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
        offered = candidates(p["text"], _regions(p), x["extraction"].get("variants") or [], reported)
        rows = _miss_rows(g, x, p, offered, reported, now, errors)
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


def compare(variant: dict, g: dict) -> dict[str, bool]:
    """Field by field, whether Claude's record says what the person read.
    Only meaningful for an `ok` judgment, the only one with fields to compare.
    A question the person abstained on is left out: there is nothing to compare."""
    out = {"variant": g["variant_ok"]}
    out.update({k: variant.get(k) == g[k] for k in COUNTS})
    out["phenotype_systems"] = phenotypes(variant) == g["phenotype_systems"]
    out["same_family_as_prior_report"] = bool(variant.get("same_family_as_prior_report")) \
        == g["same_family_as_prior_report"]
    return {k: v for k, v in out.items() if k not in set(g.get("abstained") or ())}


def score(st: Settings) -> dict:
    s = load_sample(st)
    records = current_records(st)
    by_key = current_verdicts(st, records)
    stale = len(record_labels(st)) - len(by_key)

    strata = {}
    disagreements = []
    for name in ("published", "unpublished"):
        keys = [k for k in s[name] if k in by_key]
        judged = [k for k in keys if by_key[k]["judgment"] != "unresolvable"]
        ok = [k for k in judged if by_key[k]["judgment"] == "ok"]
        # A record with any abstained answer cannot be called all right or all
        # wrong, so it leaves the precision denominator; its answered fields still count.
        partial = [k for k in ok if by_key[k].get("abstained")]
        whole = [k for k in judged if k not in set(partial)]
        right_n: dict[str, int] = {}
        asked_n: dict[str, int] = {}
        abstained_n: dict[str, int] = {}
        correct = 0
        for k in ok:
            cmp = compare(records[k].variant, by_key[k])
            for f in by_key[k].get("abstained") or ():
                abstained_n[f] = abstained_n.get(f, 0) + 1
            for f, right in cmp.items():
                right_n[f] = right_n.get(f, 0) + right
                asked_n[f] = asked_n.get(f, 0) + 1
                if not right:
                    disagreements.append((k, f))
            correct += k not in set(partial) and all(cmp.values())
        lo, hi = wilson(correct, len(whole))
        strata[name] = {
            "queued": len(s[name]), "reviewed": len(keys), "unresolvable": len(keys) - len(judged),
            "with_abstentions": len(partial),
            "judgments": {j: sum(by_key[k]["judgment"] == j for k in keys) for j in schemas.JUDGMENTS},
            "all_fields_correct": correct, "precision": correct / len(whole) if whole else None,
            "interval_95": [round(lo, 3), round(hi, 3)],
            "field_correct": {f: f"{n} of {asked_n[f]}" for f, n in right_n.items()},
            "field_abstained": abstained_n,
            "papers": len({by_key[k]["pmid"] for k in keys}),
        }

    # Recall counts distinct variants on both sides: a paper names a variant
    # many times, and neither a record nor a miss is a mention.
    missed = _newest(jsonl.read(st.labels_dir / MISSED), _paper_key)
    papers = _newest(jsonl.read(st.labels_dir / PAPERS), _paper_key)
    found = miss_offered = miss_not = reported_real = reported_offered = 0
    done, waiting = [], []
    for pmid in s["recall_pmids"]:
        sha = s["eligible"][pmid]
        paper = papers.get((pmid, sha))
        mine = [r for r in records.values() if r.pmid == pmid]
        if not (paper and paper["complete"]) or any(r.key not in by_key for r in mine):
            waiting.append(pmid)
            continue
        done.append(pmid)
        confirmed = {normalise(r.variant["as_written"]) for r in mine
                     if by_key[r.key]["judgment"] == "ok" and by_key[r.key]["variant_ok"]}
        found += len(confirmed)
        row = missed.get((pmid, sha)) or {}
        distinct: dict[str, dict] = {}
        for m in row.get("misses") or []:
            distinct.setdefault(normalise(m["as_written"]), m)
        for name, m in distinct.items():
            if name in confirmed:
                continue
            miss_offered += m["offered"]
            miss_not += not m["offered"]
            reported_real += m["reported"]
        reported_offered += row.get("n_reported", 0)
    total = found + miss_offered + miss_not
    lo, hi = wilson(found, total)
    recall = {"papers_done": len(done), "papers_waiting": len(waiting), "found": found,
              "missed_in_candidates": miss_offered, "missed_outside_candidates": miss_not,
              "recall": found / total if total else None, "interval_95": [round(lo, 3), round(hi, 3)],
              "challenge_reports_real": f"{reported_real} of {reported_offered}",
              "scope": "variants in the extracted open-access text of the sampled papers"}
    return {"records": strata, "recall": recall, "stale_verdicts": stale, "disagreements": disagreements}
