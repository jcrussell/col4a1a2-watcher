"""Coverage against review papers that tabulate variants by the paper reporting them.

    uv run col4a1a2-dev survey [--out PATH]

Three surveys list COL4A1/COL4A2 variants against the papers that reported
them. Each (variant, cited paper) pair is an outside check on the table: does
a current record of that paper name that variant, and if not, why not? See
docs/validation.md for the run of 2026-12-03 and what it found.

Offline. Reads the snapshots under data/raw/ (the surveys' own texts and
JATS), the tracked ledger, extractions and Ensembl answers, and writes one
document, `survey-audit.json`, to data/validation/survey/ (gitignored: the
pairs carry citations, never article text). Matching is the shared rule,
`normalize.designation_keys` and `normalize.record_keys`, with three
loosenings that only a survey needs: a frameshift is compared up to `fs`
(surveys write `p.R1069fs`), a survey's c. change also matches the protein
change Ensembl gave for it, and two equivalences no answer on disk supplies
are listed below with their evidence.

Each pair is classified:

  covered            a current record of the cited paper names the variant
  covered_by_hand    matched by a person, for a reason given in HAND_CHECKS
  out_of_scope       an association-study rsID, which extraction excludes by design
  text_held_missed   full text extracted, and no record names the variant
  abstract_only      the extracted text was the abstract
  title_only         the extracted text was the title alone
  not_extracted:<s>  in the ledger without a current extraction (`ledger.paper_status`)
  not_found          not in the ledger at all
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from col4a1a2 import jsonl, normalize, schemas
from col4a1a2.config import ConfigError, load_settings
from col4a1a2.extract import rows as rows_mod
from col4a1a2.ledger import fetched_texts, fold_rows, paper_status

OUT = "survey-audit.json"
XLINK = "{http://www.w3.org/1999/xlink}href"
DASHES = str.maketrans({c: "-" for c in "‐‑‒–—―−"})

SURVEYS = {
    "38392956": "Missense COL4A1/2 and cerebral aneurysm (2024): Supplementary Table S3",
    "22914737": "COL4A1/COL4A2 mutations and disease (2012): Tables 2 and 3",
    "36270382": "NESHIE and CP Genetics Resource (2022): Supplementary Table 7",
}

# Pairs a person matched, keyed on (cited PMID, survey designation as written).
HAND_CHECKS = {
    ("19840616", "p.P1530_M1531dup"):
        "Our record is the paper's own c.4582-4586dupCCCATG, an in-frame 6-nt duplication with no protein "
        "change stated; the survey gives its protein consequence. Same variant, notation only.",
    ("22333902", "p.R1069fs"):
        "Our record is c.3206delC from the abstract; 38392956 cites the same paper for c.3206delC. Ensembl "
        "3'-shifts the deletion to c.3207+1del, so no protein change exists to join on.",
}

# Equivalences no Ensembl answer on disk supplies, used for matching and for pooling.
EQUIVALENT = {
    # ATG>TTG at the start codon. 38392956 writes the c. form, 22914737 the p. form.
    ("COL4A1", "c.1A>T"): "p.Met1Leu",
    # One paper (22333902), cited for c.3206delC by 38392956 and for p.R1069fs by 22914737.
    ("COL4A2", "c.3206delC"): "p.Arg1069fs",
}
TYPOS = {"p.Prp": "p.Pro"}  # 38392956 S3 writes p.Prp654Gln


# ---------------------------------------------------------------- keys

def _fs_cut(keys: set[str]) -> set[str]:
    """Frameshift keys compared up to `fs`: `p.arg1069glyfster12` also as `p.arg1069fs`."""
    out = set(keys)
    for k in keys:
        if m := re.match(r"^(.+?:p\.[a-z]{3}\d+)(?:[a-z]{3})?fs", k):
            out.add(m.group(1) + "fs")
    return out


def c_to_p(answers: dict[str, dict]) -> dict[str, set[str]]:
    """Each coding change's key -> the keys of the protein change Ensembl gave for it."""
    out: dict[str, set[str]] = {}
    for a in answers.values():
        if a.get("status") == "ok" and a.get("kind") == "hgvs_c" and a.get("hgvs_p"):
            gene = a.get("gene")
            ps = {k for k in normalize.designation_keys(a["hgvs_p"], gene) if ":p." in k}
            for k in normalize.designation_keys(a.get("hgvs_c"), gene):
                if ":c." in k and ps:
                    out.setdefault(k, set()).update(ps)
    return out


def survey_keys(pair: dict, cp: dict[str, set[str]]) -> set[str]:
    gene = pair.get("gene")
    p = pair.get("p") or ""
    for typo, fix in TYPOS.items():
        p = p.replace(typo, fix, 1)
    keys = set()
    for s in (pair.get("c"), pair.get("alt_c"), p):
        keys |= normalize.designation_keys(s, gene)
    for c in (pair.get("c"), pair.get("alt_c")):
        if c and (gene, c.split(":")[-1]) in EQUIVALENT:
            keys |= normalize.designation_keys(EQUIVALENT[(gene, c.split(":")[-1])], gene)
    if _same_numbering(pair):
        keys |= {q for k in keys if k in cp for q in cp[k]}
    keys = {k for k in keys if ":=" not in k}  # whole-text keys say nothing about a table cell
    if pair.get("rs"):
        keys.add(pair["rs"].casefold())
    return _fs_cut(keys)


def _same_numbering(pair: dict) -> bool:
    """A c. change on another transcript numbers differently, so its protein change is not ours."""
    c = pair.get("c") or ""
    transcript = c.split(":")[0] if ":" in c else ""
    ref = normalize.REFERENCE.get(pair.get("gene") or "")
    return not transcript or bool(ref and (transcript.split(".")[0] == ref.transcript.split(".")[0]
                                           or transcript in ref.same_numbering))


def record_match_keys(v: dict, answers: dict, build: str | None = None) -> set[str]:
    """What a record matches on, with ambiguous coordinates placed on `build`, the
    paper's (`normalize.paper_build`), as labels and the release place them."""
    keys = {k for k in normalize.record_keys(v, answers, build) if ":=" not in k}
    return _fs_cut(keys | {rs.casefold() for rs in re.findall(r"\brs\d{3,}\b", json.dumps(v))})


def _is_cnv_record(v: dict) -> bool:
    blob = f"{v.get('variant_type') or ''} {v.get('as_written') or ''}"
    return bool(re.search(r"cnv|copy|dup|del", blob, re.IGNORECASE)) and not (v.get("hgvs_c") or v.get("hgvs_p"))


# ---------------------------------------------------------------- the surveys' tables

def jats_refs(xml_path: Path) -> dict[str, dict]:
    """A survey's reference list, keyed by id and by printed label."""
    out = {}
    for ref in ET.parse(xml_path).getroot().iter("ref"):
        ids = {e.get("pub-id-type"): (e.text or "").strip() for e in ref.iter("pub-id")}
        for e in ref.iter("ext-link"):
            if e.get("ext-link-type") in ("pmid", "doi") and e.get(XLINK):
                ids.setdefault(e.get("ext-link-type"), e.get(XLINK).strip())
        label = (ref.findtext("label") or "").strip().rstrip(".")
        rec = {"label": label, "pmid": ids.get("pmid"), "doi": (ids.get("doi") or "").lower() or None,
               "title": ref.findtext(".//article-title") or "",
               "citation": " ".join("".join(ref.itertext()).split())[:300]}
        out[ref.get("id")] = rec
        if label:
            out[f"label:{label}"] = rec
    return out


def _labels(group: str) -> list[str]:
    if group == "Ours":
        return ["Ours"]
    out = []
    for part in group.replace("–", "-").split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            out += [str(i) for i in range(int(a), int(b) + 1)]
        elif part:
            out.append(part)
    return out


def parse_38392956(text: str) -> list[dict]:
    """Supplementary Table S3 as parsed from its PDF (S2 is row-capped in our parse).

    Each row holds one variant unit (a c. change, optionally with its p.
    change after a comma, a lone p. change, or a CNV) and exactly one reference
    group, so units and groups are zipped in reading order: the PDF wraps cells
    onto neighbouring lines, which defeats reading it row by row.
    """
    text = text.translate(DASHES)
    start = text.index("Supplementary Table S3.")
    block = text[start:text.index("CNV, copy number variants;", start)]
    units: list[dict] = []
    groups: list[str] = []
    gene, pending, started = None, None, False
    for line in block.splitlines()[1:]:
        line = line.strip()
        started = started or line.startswith("Duplication/CNV")
        if not started or line.startswith("Neurol. Int."):
            continue
        if line in ("COL4A1", "COL4A2"):
            gene = line
            continue
        events = [(m.start(), "var", m.group(0))
                  for m in re.finditer(r"Duplication/CNV|c\.[^\s,]+(,?)|p\.[A-Za-z]{3}\d+[^\s,]*", line)]
        events += [(m.start(), "ref", m.group(1)) for m in re.finditer(r"\[([\d,\s-]+)\]", line)]
        if (m := re.search(r"\[([\d,\s-]*\d-?)\s*$", line)) and "]" not in line[m.start():]:
            events.append((m.start(), "open", m.group(1)))
        if (m := re.match(r"^(?:[^\[\]]*\s)?([\d,\s-]*\d)\]", line)) and "[" not in line[:m.end()]:
            events.append((m.start(1), "close", m.group(1)))
        if m := re.search(r"\bOurs\b", line):
            events.append((m.start(), "ref", "Ours"))
        for _, kind, val in sorted(events):
            if kind == "var" and val == "Duplication/CNV":
                units.append({"gene": None, "c": None, "p": None, "cnv": True, "as_written": val})
            elif kind == "var" and val.startswith("c."):
                units.append({"gene": gene, "c": val.rstrip(","), "p": None, "cnv": False,
                              "as_written": val.rstrip(","), "_wants_p": val.endswith(",")})
            elif kind == "var":
                if units and units[-1].get("_wants_p") and units[-1]["p"] is None:
                    units[-1]["p"] = val
                    units[-1]["as_written"] += f", {val}"
                else:
                    units.append({"gene": gene, "c": None, "p": val, "cnv": False, "as_written": val})
            elif kind == "ref":
                groups.append(val)
            elif kind == "open":
                pending = val
            elif kind == "close" and pending is not None:
                groups.append(pending + val)
                pending = None
    if len(units) != len(groups):
        raise ValueError(f"38392956: {len(units)} variant units but {len(groups)} reference groups")
    for u in units:
        u.pop("_wants_p", None)
    return [{**u, "cites": [("label", lab) for lab in _labels(g)]} for u, g in zip(units, groups)]


def _cell(td) -> str:
    return " ".join("".join(td.itertext()).split())


def parse_22914737(xml_path: Path) -> list[dict]:
    """Tables 2 and 3 (human variants), merged by variant; a reference cell may span rows."""
    by_var: dict[tuple, dict] = {}
    for tw in ET.parse(xml_path).getroot().iter("table-wrap"):
        if tw.get("id") not in ("DDS346TB2", "DDS346TB3"):
            continue
        gene, cur = None, None
        for tr in tw.find(".//tbody").iter("tr"):
            tds = tr.findall("td")
            first = _cell(tds[0]) if tds else ""
            if (re.match(r"^COL4A[12] mutations$", first) and len(tds) <= 2
                    or first.startswith("COL4A") and len([t for t in tds if _cell(t)]) == 1):
                gene = first.split()[0]
                continue
            if first.startswith(("p.", "c.")):
                cur = by_var.setdefault((gene, first.replace(" ", "")),
                                        {"gene": gene, "as_written": first, "rids": []})
                cell = tds[1]
            elif cur is not None and len(tds) == 1:
                cell = tds[0]
            else:
                continue
            for x in cell.iter("xref"):
                if x.get("ref-type") == "bibr" and x.get("rid") not in cur["rids"]:
                    cur["rids"].append(x.get("rid"))
    return [{"gene": v["gene"], "c": v["as_written"] if v["as_written"].startswith("c.") else None,
             "p": v["as_written"] if v["as_written"].startswith("p.") else None, "cnv": False,
             "as_written": v["as_written"], "cites": [("id", r) for r in v["rids"]]} for v in by_var.values()]


def _pipe_table(text: str, title: str) -> list[dict]:
    lines = text[text.index("=== SUPPLEMENTARY FILE: " + title):].splitlines()[2:]
    head = [c.strip() for c in lines[0].split("|")]
    rows = []
    for line in lines[1:]:
        if line.startswith("=== SUPPLEMENTARY FILE") or not line.strip():
            break
        rows.append(dict(zip(head, (c.strip() for c in line.split("|")))))
    return rows


def parse_36270382(text: str) -> list[dict]:
    """Supplementary Table 7, COL4A1/COL4A2 rows, with Ensembl's canonical HGVSc from
    Supplementary Table 2 as a second spelling. Our parse of Table 7 keeps the gene
    rows of a row-capped sheet, so a row outside the cap would be invisible here."""
    vep = {d["Variant_name"]: d.get("Ensembl canonical HGVSC") or ""
           for d in _pipe_table(text, "Supplementary Table 2Ensembl Variant Effect")}
    out: dict[tuple, dict] = {}
    for d in _pipe_table(text, "Supplementary Table 7Study Findings"):
        if d.get("Gene") not in ("COL4A1", "COL4A2"):
            continue
        name = d["Variant_name"]
        alt = vep.get(name, "")
        out.setdefault((d["Gene"], name, d["DOI"].lower()), {
            "gene": d["Gene"], "c": name if ":c." in name or name.startswith("c.") else None, "p": None,
            "cnv": False, "as_written": name, "alt_c": alt if alt not in ("", "NULL", name) else None,
            "rs": name if name.startswith("rs") else None,
            "cites": [("doi", d["DOI"].lower(), d["Papers"])]})
    return list(out.values())


# ---------------------------------------------------------------- the audit

def _norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").casefold()).strip()


def resolve(survey: str, entries: list[dict], refs: dict[str, dict], fold: dict[str, dict]
            ) -> tuple[list[dict], list[dict]]:
    """One pair per (variant, cited reference): the survey's reference list
    first, then the ledger by DOI, then by title."""
    by_doi = {s["doi"].lower(): p for p, s in fold.items() if s.get("doi")}
    by_title = {_norm_title(s["title"]): p for p, s in fold.items() if s.get("title")}
    pairs, unresolved = [], []
    for e in entries:
        for cite in e["cites"]:
            if cite[0] == "label" and cite[1] == "Ours":
                ref, pmid, how = {"label": "Ours", "citation": "this survey"}, survey, "the survey's own case"
            else:
                ref = (refs.get(f"label:{cite[1]}") if cite[0] == "label" else refs.get(cite[1]) if cite[0] == "id"
                       else next((r for r in refs.values() if r.get("doi") == cite[1]), None)
                       or {"label": None, "doi": cite[1], "citation": cite[2], "pmid": None, "title": ""})
                pmid, how = None, None
                if ref and ref.get("pmid"):
                    pmid, how = ref["pmid"], "reference list"
                elif ref and ref.get("doi") in by_doi:
                    pmid, how = by_doi[ref["doi"]], "ledger by DOI"
                elif ref and _norm_title(ref.get("title")) in by_title:
                    pmid, how = by_title[_norm_title(ref["title"])], "ledger by title"
            pair = {"survey": survey, "gene": e["gene"], "as_written": e["as_written"], "c": e.get("c"),
                    "p": e.get("p"), "alt_c": e.get("alt_c"), "rs": e.get("rs"), "cnv": e["cnv"],
                    "ref_label": (ref or {}).get("label"), "ref_citation": (ref or {}).get("citation") or "",
                    "pmid": pmid, "resolved_by": how}
            (pairs if pmid else unresolved).append(pair)
    return pairs, unresolved


def _text_patterns(keys: set[str]) -> list[re.Pattern]:
    """How a key might be printed in a text, for checking a miss against the text."""
    aa1 = {v.casefold(): k for k, v in normalize.AA3.items() if k != "X"}
    pats = []
    for k in keys:
        body = k.split(":", 1)[-1]
        if body.startswith("c."):
            core = body[2:]
            pats.append(re.compile(r"\s*".join(re.escape(ch) for ch in core.replace(">", "\0"))
                                   .replace("\0", r"(?:>|&gt;|→)"), re.IGNORECASE))
        elif m := re.match(r"^p\.([a-z]{3})(\d+)([a-z]{3}|fs|dup|del)?", body):
            a, n, b = m.groups()
            pats.append(re.compile(rf"\b{a}\s?{n}\s?{b or ''}", re.IGNORECASE))
            if a in aa1 and b in aa1:
                pats.append(re.compile(rf"\b{aa1[a]}\s?{n}\s?{aa1[b]}\b"))
            elif a in aa1 and b in ("fs", "dup", "del"):
                pats.append(re.compile(rf"\b{aa1[a]}{n}\w*{b}"))
        elif body.startswith("rs"):
            pats.append(re.compile(rf"\b{body}\b", re.IGNORECASE))
    return pats


def _found_in(paper: dict | None, keys: set[str]) -> list[str]:
    """Which regions of the text we extracted from print the variant."""
    if not paper or not paper.get("text"):
        return []
    kinds: list[str] = []
    for pat in _text_patterns(keys):
        for m in pat.finditer(paper["text"]):
            kind = next((r["kind"] for r in paper.get("regions") or [] if r["start"] <= m.start() < r["end"]), "text")
            if kind not in kinds:
                kinds.append(kind)
    return kinds


def classify(pairs: list[dict], *, fold: dict, texts: dict, extractions: dict, answers: dict,
             papers: dict[tuple[str, str], dict]) -> None:
    """Fill in each pair's category, in place. `papers` maps (pmid, text_sha256)
    to the snapshot row, for the text a miss is checked against."""
    cp = c_to_p(answers)
    for pr in pairs:
        keys = survey_keys(pr, cp)
        state, ext = fold.get(pr["pmid"]), extractions.get(pr["pmid"])
        variants = ((ext or {}).get("extraction") or {}).get("variants") or []
        build = normalize.paper_build(variants, answers)
        hit = next((v for v in variants
                    if (_is_cnv_record(v) if pr["cnv"] else keys & record_match_keys(v, answers, build))), None)
        text_kind = None
        if ext:
            facts = texts.get((pr["pmid"], ext["text_sha256"])) or {}
            ab, has_ab = facts.get("abstract_only"), facts.get("has_abstract")
            text_kind = ("title_only" if ab and has_ab is False else "abstract_only" if ab
                         else "full_text" if ab is False else "unknown")
        hand = HAND_CHECKS.get((pr["pmid"], pr["as_written"]))
        if hit is not None:
            cat = "covered"
        elif hand:
            cat = "covered_by_hand"
        elif pr.get("rs"):
            cat = "out_of_scope"
        elif ext:
            cat = text_kind if text_kind in ("title_only", "abstract_only") else "text_held_missed"
        elif state:
            cat = f"not_extracted:{paper_status(state)}"
        else:
            cat = "not_found"
        pr.update(category=cat, text_kind=text_kind, matched_record=(hit or {}).get("as_written"),
                  hand_check=hand, in_ledger=state is not None, title=(state or {}).get("title"),
                  found_in_extracted_text=(_found_in(papers.get((pr["pmid"], ext["text_sha256"])), keys)
                                           if ext and hit is None else []),
                  pool_key=sorted(k for k in keys if ":p." in k) or sorted(keys) or [f"{pr['gene']}:cnv"])


def summarize(pairs: list[dict], unresolved: list[dict], fold: dict, n_entries: dict[str, int]) -> dict:
    """Per survey and pooled tallies; pooled pairs are deduplicated across
    surveys when they share a cited paper and a key."""
    pooled: dict[tuple, dict] = {}
    for p in pairs:
        pooled.setdefault((p["pmid"], p["pool_key"][0]), p)

    def tally(ps) -> dict[str, int]:
        return dict(sorted(collections.Counter(p["category"] for p in ps).items(), key=lambda kv: (-kv[1], kv[0])))

    surveys = {}
    for s, label in SURVEYS.items():
        ps = [p for p in pairs if p["survey"] == s]
        un = [u for u in unresolved if u["survey"] == s]
        surveys[s] = {"label": label, "n_variants": n_entries.get(s, 0),
                      "n_cited_papers": len({p["pmid"] for p in ps} | {u["ref_citation"] for u in un}),
                      "n_pairs": len(ps), "n_unresolved_refs": len(un), "categories": tally(ps)}
    by_text: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for p in pooled.values():
        if p["category"] != "out_of_scope":
            kind = p["text_kind"] or ("no extraction, in ledger" if p["in_ledger"] else "not in ledger")
            by_text[kind]["covered" if p["category"].startswith("covered") else "not covered"] += 1
    missing: dict[str, list[dict]] = collections.defaultdict(list)
    for p in pooled.values():
        if not p["category"].startswith(("covered", "out_of_scope", "text_held_missed")):
            missing[p["pmid"]].append(p)
    top = [{"pmid": pmid, "n_pairs": len(ps), "category": ps[0]["category"],
            "title": ps[0]["title"] or ps[0]["ref_citation"],
            "is_open_access": (fold.get(pmid) or {}).get("is_open_access"),
            "has_pmcid": (fold.get(pmid) or {}).get("has_pmcid"),
            "variants": sorted({p["as_written"] for p in ps})}
           for pmid, ps in sorted(missing.items(), key=lambda kv: (-len(kv[1]), kv[0]))]
    return {"surveys": surveys,
            "pooled": {"n_pairs": len(pooled), "n_papers": len({p["pmid"] for p in pooled.values()}),
                       "categories": tally(pooled.values()),
                       "coverage_by_text_kind": {k: dict(v) for k, v in sorted(by_text.items())},
                       "uncovered_with_variant_in_extracted_text": [
                           {k: p[k] for k in ("survey", "pmid", "as_written", "category", "found_in_extracted_text")}
                           for p in pooled.values() if p["found_in_extracted_text"]]},
            "top_missing_texts": top}


def audit(st) -> dict:
    ledger_rows = jsonl.read(st.curated_dir / "ledger.jsonl")
    fold = fold_rows(ledger_rows)
    extractions = {r["pmid"]: r for r in rows_mod.latest_extractions(st.extractions, st.extract_model)}
    papers: dict[tuple[str, str], dict] = {}
    longest: dict[str, tuple[dict, Path]] = {}
    for f in sorted(st.snapshot_root.glob("*/papers.jsonl")):
        for r in jsonl.read(f):
            papers[(r["pmid"], r.get("text_sha256") or "")] = r
            if r["pmid"] not in longest or (r.get("n_chars") or 0) >= (longest[r["pmid"]][0].get("n_chars") or 0):
                longest[r["pmid"]] = (r, f.parent)
    pairs, unresolved = [], []
    n_entries: dict[str, int] = {}
    for s in SURVEYS:
        paper, _snap = longest[s]
        xml = min(st.snapshot_root.glob(f"*/fulltext/{paper['pmcid']}.xml"))
        entries = (parse_38392956(paper["text"]) if s == "38392956" else parse_22914737(xml)
                   if s == "22914737" else parse_36270382(paper["text"]))
        n_entries[s] = len(entries)  # table entries, as the survey lists them
        got, lost = resolve(s, entries, jats_refs(xml), fold)
        pairs += got
        unresolved += lost
    classify(pairs, fold=fold, texts=fetched_texts(ledger_rows), extractions=extractions,
             answers=normalize.load_answers(st.normalized), papers=papers)
    return {"about": ("Machine-matched coverage of three surveys' variant tables against our current records; "
                      "spot-checked by hand on the pairs in `hand_check` only. Citations and designations, never "
                      "article text. For research use; not clinical advice."),
            "extract_model": st.extract_model, "n_current_extractions": len(extractions),
            **summarize(pairs, unresolved, fold, n_entries),
            "unresolved_refs": [{k: u[k] for k in ("survey", "as_written", "ref_label", "ref_citation")}
                                for u in unresolved],
            "pairs": [{k: p[k] for k in schemas.SurveyPair.model_fields} for p in pairs]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="col4a1a2-dev survey", description=__doc__.split("\n\n")[0])
    ap.add_argument("--config", help="path to col4a1a2.toml (default config/col4a1a2.toml)")
    ap.add_argument("--out", help=f"default data/validation/survey/{OUT} (gitignored)")
    a = ap.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        st = load_settings(a.config)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    doc = audit(st)
    path = Path(a.out) if a.out else st.validation_dir / "survey" / OUT
    schemas.SurveyAudit.model_validate(doc)
    path.parent.mkdir(parents=True, exist_ok=True)
    schemas.write_document(path, doc)
    for s, v in doc["surveys"].items():
        print(f"{s}: {v['n_variants']} variants, {v['n_cited_papers']} papers, {v['n_pairs']} pairs, "
              f"{v['n_unresolved_refs']} unresolved; {v['categories']}")
    pool = doc["pooled"]
    print(f"pooled: {pool['n_pairs']} pairs over {pool['n_papers']} papers; {pool['categories']}")
    print(f"by text: {pool['coverage_by_text_kind']}")
    print(f"-> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
