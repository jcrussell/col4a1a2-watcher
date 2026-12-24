"""Build the public release from tracked files alone: three tables and a static site.

    uv run col4a1a2 release build [--out _site] [--all]

Inputs are `data/curated/` and the code, nothing under `data/raw/`, so CI can
build the release from a checkout. The output is deterministic: rows are
sorted, the release version is the package's (from the git tag), and "data as
of" is the date of the newest `written_at` in the data, never the clock, so the
same commit always builds the same bytes.

By default the evidence table holds complete and partial records
(`extract.rows.completeness`). Complete: upheld by the checked adversarial
review, every quote found in the text, no flag against them and no rejection by
a person. Partial: the variant is plainly reported in the paper's own carriers,
but the review could not settle a count or the inheritance (published empty,
never 0). The extractor's self-rated confidence plays no part. `--all`
releases every current record with the status columns that explain each one; it
is for people inspecting the data, and CI never passes it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from col4a1a2 import __repository__, __version__, jsonl, normalize, schemas
from col4a1a2 import licenses as licenses_mod
from col4a1a2 import withdrawn as withdrawn_mod
from col4a1a2.config import Settings
from col4a1a2.extract import rows as rows_mod
from col4a1a2.extract.schema import PHENOTYPE_SYSTEMS, VARIANT_TYPES, phenotype_tokens
from col4a1a2.ledger import STATUS_MEANINGS, fetched_texts, fold_rows, paper_status, read_kind
from col4a1a2.publish import funnel as funnel_mod
from col4a1a2.publish import geography as geography_mod
from col4a1a2.publish import sources as sources_mod
from col4a1a2.publish import variants as variants_mod

# The day partial records joined the release (docs/measurements.md, 2026-12-14). A sample drawn before it could not
# have drawn one, however many of its records are partial now.
PARTIAL_SINCE = "2026-12-14"

LICENSE = {"name": "CC-BY-4.0", "path": "https://creativecommons.org/licenses/by/4.0/",
           "title": "Creative Commons Attribution 4.0, except the excerpt columns"}
# Columns that carry other people's words: the papers', and the laboratories' that
# submitted to ClinVar. They are quoted so each record can be checked against its
# source, and they stay under their authors' copyright: we cannot license someone
# else's sentence, so CC BY covers everything else.
EXCERPT_COLUMNS = ("evidence_quotes", "reported_classification", "clinvar_unreported")
# Every page is templates/layout.html around one page template; the nav, the
# footer, the styles and the script wrapper are written once, here and there.
TEMPLATES = Path(__file__).with_name("templates")
JS = Path(__file__).with_name("js")
CSS = Path(__file__).with_name("site.css")
DESCRIPTION = ("Published COL4A1 and COL4A2 variants and their carriers, machine-extracted from the literature "
               "with every fact tied to a paper and a verbatim quote.")
# The CSVs' columns: `clinvar`, an object in the JSON Lines, is one column per field there.
EVIDENCE_COLUMNS = list(schemas.flat_fields(schemas.EvidenceRow))
LITERATURE_COLUMNS = list(schemas.flat_fields(schemas.LiteratureRow))
VARIANT_COLUMNS = list(schemas.flat_fields(schemas.VariantRow))


def model_name(model_id: str) -> str:
    """A model id as a reader would name it: "claude-opus-5-5" is "Opus 5.5"."""
    m = re.fullmatch(r"claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?", model_id)
    if not m:
        return model_id
    family, major, minor = m.groups()
    return f"{family.capitalize()} {major}" + (f".{minor}" if minor else "")


@dataclass
class Release:
    evidence: list[dict]
    variants: list[dict]
    literature: list[dict]
    data_as_of: str
    include_all: bool
    n_extracted: int
    n_spot_checked: int
    verdicts: dict[str, int]
    # Every current record's review, released or not: (pmid, verdict, flags).
    # The funnel and `status` count what holds records back from these.
    reviews: list[dict] = field(default_factory=list)
    # What each extracted paper's text was (`ledger.read_kind`), by PMID.
    reads: dict[str, str] = field(default_factory=dict)
    funnel: dict = field(default_factory=dict)
    geography: dict = field(default_factory=dict)
    # The ClinVar bulk file the variants table's ClinVar columns come from; empty with no clinvar.jsonl.
    clinvar_release: str = ""
    # The model that extracted and reviewed every released record: only the configured model's rows are current.
    model: str = ""
    # The model that triaged the papers.
    triage_model: str = ""
    # (records matching the model on every field, those of them where the release leaves empty a count the person
    # read, records judged whole, the day the sample was drawn) in the person's sample of the records published that day (`labels.record_strata`); None with no sample.
    agreement: tuple[int, int, int, str] | None = None
    # The keys of the records that figure judged whole, to say how many of today's partial records it covers.
    sampled: frozenset[str] = frozenset()
    # Papers whose records are left out, by PMID: retracted or removed_on_request (`col4a1a2.withdrawn`).
    withdrawn: dict[str, str] = field(default_factory=dict)
    # Of the extracted papers, how many have a retraction status from Europe PMC, how many of those carry an
    # expression of concern, and the day of the last `papers retractions` run (its manifest).
    n_retraction_checked: int = 0
    n_concern: int = 0
    retractions_checked_on: str = ""

    def selection(self) -> str:
        if self.include_all:
            return (f"All {self.n_extracted} extracted records, including those the adversarial review "
                    "disputed, could not verify, or that carry a flag; see the status columns.")
        n_partial = sum(1 for e in self.evidence if e["completeness"] == "partial")
        n_identity = sum(map(rows_mod.identity_unsettled, self.evidence))
        return (f"{len(self.evidence)} of {self.n_extracted} extracted records. {len(self.evidence) - n_partial} are "
                "complete: an adversarial review upheld them, every quote was found in the paper and nothing flags "
                f"them. {n_partial} are partial: the review found nothing wrong, but could not settle every field. A "
                "count it could not settle is left empty rather than given as 0."
                + (f" In {n_identity} of them it could not settle the variant, the gene or that a person carries it, "
                   "often because the paper never names the variant; these are marked and are not in the variants "
                   "table." if n_identity else "")
                + self.withdrawn_note())

    def withdrawn_note(self) -> str:
        """Which papers' records are left out whatever their review, and how far retractions were checked."""
        extracted = len(self.reads)
        n_ret = sum(1 for w in self.withdrawn.values() if w == withdrawn_mod.RETRACTED)
        n_req = sum(1 for w in self.withdrawn.values() if w == withdrawn_mod.SUPPRESSED_FLAG)
        on = f" on {self.retractions_checked_on}" if self.retractions_checked_on else ""
        checked = (f" Retraction status was checked against Europe PMC{on} for {self.n_retraction_checked:,} of "
                   f"the {extracted:,} papers read" if self.n_retraction_checked else
                   " Retraction status has not been checked against Europe PMC")
        concern = (f" {self.n_concern:,} {'carries' if self.n_concern == 1 else 'carry'} a journal's expression of "
                   f"concern, which is recorded and does not hold {'its' if self.n_concern == 1 else 'their'} "
                   "records back." if self.n_concern else "")
        return (checked + (f"; {n_ret:,} {'is' if n_ret == 1 else 'are'} retracted, and none of "
                           f"{'its' if n_ret == 1 else 'their'} records is released" if n_ret else "") + "."
                + concern
                + (f" {n_req:,} {'paper was' if n_req == 1 else 'papers were'} removed on request." if n_req else ""))

    def unkeyed(self) -> int:
        return sum(1 for e in self.evidence if not variants_mod.group_key(e))

    def unkeyed_note(self) -> str:
        return variants_mod.unkeyed_note(self.evidence)

    def variants_note(self) -> str:
        nv, nr = len(self.variants), len(self.evidence) - self.unkeyed()
        grouped = f"{nv:,} distinct {'variant' if nv == 1 else 'variants'} from {nr:,} {'record' if nr == 1 else 'records'}."
        return " ".join(x for x in (grouped, self.unkeyed_note(), self.clinvar_note(), variants_mod.RESIDUAL_RISK) if x)

    def clinvar_note(self) -> str:
        """How many variants ClinVar knows, from which release; ClinVar's words are its own."""
        if not self.clinvar_release:
            return ""
        nv = len(self.variants)
        m = sum(1 for v in self.variants if v.get("clinvar"))
        protein = sum(1 for v in self.variants if (v.get("clinvar") or {}).get("match") == "protein")
        return (f"{m:,} of the {nv:,} have a ClinVar record (ClinVar file of {self.clinvar_release}"
                + (f"; {protein:,} matched on the protein change alone" if protein else "")
                + f"), and {nv - m:,} have none. The ClinVar column is ClinVar's own classification, shown "
                "beside the literature; this table derives none."
                + (" A protein-only match is marked: ClinVar classified a nucleotide change with that protein "
                   "change, not necessarily the paper's." if protein else ""))

    def _unsampled(self) -> str:
        """How many of this release's partial records the agreement figure judged: a sample drawn before
        partial records were published covers only those that were complete then and are partial now."""
        partial = [e["record_key"] for e in self.evidence if e["completeness"] == "partial"]
        if not partial:
            return ""
        n = sum(k in self.sampled for k in partial)
        many = f"this release's {len(partial)} partial records" if len(partial) > 1 else "this release's partial record"
        if self.agreement and self.agreement[3] < PARTIAL_SINCE:
            return (f". That sample was drawn before partial records were published, so it does not describe {many}"
                    + (f" ({n} of them {'was' if n == 1 else 'were'} in it, published as complete then)" if n else ""))
        return (f"; none of {many} {'was' if len(partial) == 1 else 'were'} among them" if not n
                else f"; {n} of {many} {'was' if n == 1 else 'were'} among them")

    def notice(self) -> str:
        n, of = self.n_spot_checked, len(self.evidence)
        checked = (f"The developer, who is not a specialist, has read {n} of these {of} "
                   f"{'record' if of == 1 else 'records'} against {'its paper' if n == 1 else 'their papers'}"
                   if n else "No person has yet read these records against their papers")
        agreed = ""
        if n and self.agreement and self.agreement[2]:
            k, silent, of_judged, drawn = self.agreement
            empty = f", though in {silent} of those it leaves empty a count the developer read" if silent else ""
            agreed = (f". Of {of_judged} {'record' if of_judged == 1 else 'records'} drawn at random on {drawn} "
                      f"from the records published that day and judged in full, {k} matched what the developer "
                      f"read on every field this release publishes{empty}{self._unsampled()}. Agreement with a "
                      "non-specialist reader is not accuracy, which")
            checked += agreed
        tail = " has not been measured" if agreed else "; accuracy has not been measured"
        return (f"Machine-extracted from published papers by a large language model (Anthropic's "
                f"{model_name(self.model)}), and reviewed by a second pass of the same model. {checked}{tail}. "
                "For research use only; not clinical advice. "
                "Every record cites its paper; check the paper before relying on it.")


def _judgments(st: Settings) -> dict[str, str]:
    """A person's judgment on each record as it now stands, by record key. A
    label on a record that has since changed counts for nothing
    (`labels.current_verdicts`).

    A file in labels/ with no schema stops the release: claiming a rate from
    files nothing validates is exactly the claim the notice must not make.
    """
    from col4a1a2 import labels

    unknown = sorted(p.name for p in st.labels_dir.glob("[!.]*") if schemas.model_for(p) is None)
    if unknown:
        raise RuntimeError(f"data/curated/labels/ has files with no schema ({', '.join(unknown)}); define one "
                           "in schemas.py before publish may state a spot-check rate")
    return {k: g["judgment"] for k, g in labels.current_verdicts(st).items()}


def gather(st: Settings, *, include_all: bool = False) -> Release:
    ledger_rows = jsonl.read_tolerant(st.curated_dir / "ledger.jsonl", what="ledger")
    fold = fold_rows(ledger_rows)
    texts = fetched_texts(ledger_rows)
    extractions = rows_mod.latest_extractions(st.extractions, st.extract_model)
    challenges = rows_mod.current_challenges(
        jsonl.read_tolerant(st.curated_dir / "challenges.jsonl", what="challenges"), st.extract_model)
    answers = normalize.load_answers(st.normalized)
    from col4a1a2.affiliations import AffiliationLog

    countries = AffiliationLog(st.affiliations).current()
    judgments = _judgments(st)
    retraction_rows = jsonl.read_tolerant(st.curated_dir / withdrawn_mod.RETRACTIONS, what="retractions")
    withdrawn = withdrawn_mod.withdrawn(st.curated_dir, retraction_rows)
    license_rows = jsonl.read_tolerant(st.curated_dir / licenses_mod.LICENSES, what="licenses")
    licenses = licenses_mod.fold(license_rows)

    evidence: list[dict] = []
    verdicts: dict[str, int] = {}
    reviews: list[dict] = []
    reads: dict[str, str] = {}
    n_extracted = 0
    for r in extractions:
        meta = fold.get(r["pmid"], {})
        facts = texts.get((r["pmid"], r["text_sha256"])) or {}
        reads[r["pmid"]] = read_kind(facts)
        title_only = reads[r["pmid"]] == "title"
        challenge = rows_mod.challenge_for(r, challenges)
        verdict_by_key = {v.get("record_key"): v for v in (challenge or {}).get("challenge", {}).get("verdicts", [])}
        g = r.get("grounding") or {}
        ungrounded = {u[0] for u in g.get("ungrounded") or []}
        found = rows_mod.records(r)
        build = normalize.paper_build([x.variant for x in found], answers)
        for x in found:
            key, v = x.key, x.variant
            n_extracted += 1
            keys = normalize.link(v, answers, build)
            verdict, flags = rows_mod.record_review(key, v, g, challenge, title_only=title_only,
                                                    judgment=judgments.get(key), withdrawn=withdrawn.get(r["pmid"]))
            verdicts[verdict] = verdicts.get(verdict, 0) + 1
            reviews.append({"pmid": r["pmid"], "verdict": verdict, "flags": flags})
            grade = rows_mod.completeness(verdict, flags)
            reviews[-1]["completeness"] = grade
            if not include_all and grade is None:
                continue
            row = {f: v.get(f) for f in EVIDENCE_COLUMNS if f in v}
            # A field the review could not settle is published empty, never as the extractor's value; one that
            # says which variant this is stays as written, and is marked (`rows.identity_unsettled`).
            gaps = rows_mod.fields_unsettled(key, challenge, v)
            absent = rows_mod.withhold(row, gaps)
            if "phenotype_systems" in row:  # one written form, the variants table's: sorted, ", " between
                row["phenotype_systems"] = ", ".join(sorted(set(phenotype_tokens(row["phenotype_systems"]))))
            row.update({
                "record_key": key, "pmid": r["pmid"], "pmcid": r.get("pmcid"), "doi": meta.get("doi"),
                "paper_type": r["extraction"].get("paper_type"),
                "citation": meta.get("citation"), "year": (meta.get("first_pub_date") or "")[:4],
                "quotes_grounded": v["variant_as_written"] not in ungrounded,
                "figure_sourced": rows_mod.is_figure_sourced(v, g),
                "abstract_only": facts.get("abstract_only"),
                "article_license": (licenses.get(r["pmid"]) or {}).get("license", ""),
                "reviewer_verdict": verdict,
                "reviewer_problem": ((verdict_by_key.get(key) or {}).get("explanation")
                                     if verdict in ("disputed", rows_mod.NOT_A_CARRIER) else None),
                "completeness": grade or "held_back", "unsettled": ", ".join(gaps),
                "not_stated": ", ".join(absent),
                "review_flags": ", ".join(flags),
                "extracted_by": r.get("model"), "prompt_version": r["prompt_version"],
                "extracted_at": r["written_at"],
                **keys,
            })
            row["variant_id"] = variants_mod.group_key(row)
            evidence.append(_blank_strings(row, schemas.EvidenceRow))
    # Along the protein, as the Variants table runs; records with no variant key last.
    def along(e: dict) -> tuple:
        key = variants_mod.group_key(e)
        pos = variants_mod.protein_position(key) if key else None
        return (e["gene"], pos is None, pos or 0, e["variant_key"], e["variant_as_written"].lower(), e["pmid"], e["record_key"])
    evidence.sort(key=along)

    released: dict[str, int] = {}
    for e in evidence:
        released[e["pmid"]] = released.get(e["pmid"], 0) + 1
    extracted = {r["pmid"] for r in extractions}
    literature = [_literature_row(ident, r, extracted, released, withdrawn) for ident, r in fold.items()]
    literature.sort(key=lambda r: (r["first_pub_date"], r["identity"]), reverse=True)

    # Every input that can change a released row dates the release: a commit
    # that only adds challenges changes which records are released.
    clinvar_rows = jsonl.read_tolerant(st.curated_dir / "clinvar.jsonl", what="clinvar")
    stamps = [r.get("written_at", "") for r in ledger_rows] + [r["written_at"] for r in extractions] \
        + [c.get("written_at", "") for c in challenges.values()] + [a["written_at"] for a in answers.values()] \
        + [r["written_at"] for r in countries.values()] + [r["written_at"] for r in clinvar_rows] \
        + [r["written_at"] for r in retraction_rows] + [r["written_at"] for r in license_rows] \
        + [p["written_at"] for p in withdrawn_mod.suppressed(st.curated_dir)] \
        + [m["written_at"] for m in [withdrawn_mod.manifest(st.curated_dir)] if m]
    statuses = withdrawn_mod.fold(retraction_rows)
    agreement, sampled = _agreement(st)
    rel = Release(evidence=evidence, variants=variants_mod.roll_up(evidence), literature=literature,
                  data_as_of=max(stamps, default="")[:10], include_all=include_all, n_extracted=n_extracted,
                  n_spot_checked=sum(judgments.get(e["record_key"]) == "ok" for e in evidence), verdicts=verdicts,
                  reviews=reviews, reads=reads, model=st.extract_model, triage_model=st.triage_model,
                  agreement=agreement, sampled=sampled, withdrawn=withdrawn,
                  n_retraction_checked=sum(1 for p, r in statuses.items() if p in extracted and r["status"] != "unresolved"),
                  n_concern=sum(1 for p, r in statuses.items() if p in extracted and r["status"] == "concern"),
                  retractions_checked_on=((withdrawn_mod.manifest(st.curated_dir) or {}).get("written_at") or "")[:10])
    from col4a1a2 import clinvar, gaps

    rel.clinvar_release = clinvar.annotate(rel.variants, clinvar_rows)
    papers = {r["pmid"]: {"published": r.get("first_pub_date"), "read": reads.get(r["pmid"]),
                          "likely": (r.get("triage") or {}).get("llm_keep")} for r in fold.values() if r.get("pmid")}
    # Every extraction held, not only the current one: a later reading can miss a variant an earlier one found.
    records = []
    for r in jsonl.read_tolerant(st.extractions, what="extractions"):
        found = rows_mod.variants(r)
        build = normalize.paper_build(found, answers)
        records += [{"pmid": r["pmid"], "gene": v.get("gene"), **normalize.link(v, answers, build)} for v in found]
    gaps.annotate(rel.evidence, clinvar_rows, papers, records)
    sets = funnel_mod.paper_sets(fold, rel)
    rel.funnel = funnel_mod.build(fold, texts, rel, sets)
    rel.geography = geography_mod.build(sets, rel, countries)
    return rel


def _agreement(st: Settings) -> tuple[tuple[int, int, int, str] | None, frozenset[str]]:
    """The published stratum's records matching the person on every field, how many of them leave empty a count
    the person read, those judged whole and the day of the draw; and the keys of those judged whole; (None, empty) with no sample. One rule with `col4a1a2-dev labels score`
    (`labels.record_strata`)."""
    from col4a1a2 import labels

    if not (st.labels_dir / labels.SAMPLE).exists():
        return None, frozenset()
    pub = labels.record_strata(st)[0]["published"]
    return ((pub["all_fields_correct"], pub["correct_but_left_empty"], pub["judged_whole"],
             labels.load_sample(st)["written_at"][:10]),
            frozenset(pub["judged_whole_keys"]))


def _blank_strings(row: dict, model) -> dict:
    """Plain-string columns read empty rather than null, so CSV and JSONL agree."""
    for name, f in model.model_fields.items():
        if f.annotation is str and row.get(name) is None:
            row[name] = ""
    return row


def _literature_row(ident: str, r: dict, extracted: set[str], released: dict[str, int],
                    withdrawn: dict[str, str]) -> dict:
    triage = r.get("triage") or {}
    pmid = r.get("pmid") or ""
    return _blank_strings({
        "pmid": pmid, "identity": ident, "doi": r.get("doi"), "title": r.get("title"),
        "journal": r.get("journal"), "first_pub_date": r.get("first_pub_date"),
        "citation": r.get("citation"), "open_access": r.get("is_open_access"),
        "found_by": ", ".join(sorted(r.get("found_by") or [])),
        "gate_kept": triage.get("keep") if triage else None,
        "gate_reason": triage.get("llm_reason"),
        "status": paper_status(r, extracted=pmid in extracted),
        "n_records": released.get(pmid, 0),
        "withdrawn": withdrawn.get(pmid, ""),
    }, schemas.LiteratureRow)


def _table_schema(model) -> dict:
    """Frictionless Table Schema from a row model, so column docs come from the code."""
    kinds = {"str": "string", "int": "integer", "bool": "boolean", "list": "string"}
    fields = []
    for name, f in schemas.flat_fields(model).items():
        ann = str(f.annotation)
        kind = next((v for k, v in kinds.items() if ann.startswith(k) or f"<class '{k}'>" in ann), "string")
        fields.append({"name": name, "type": kind, "description": f.description or ""})
    return {"fields": fields}


def datapackage(rel: Release) -> dict:
    def nested(model) -> dict:
        """How the JSON Lines alternate differs from the CSV the schema describes."""
        objects = [n for n in model.model_fields if n not in schemas.flat_fields(model)]
        return {"notes": "In the JSON Lines file, " + "; ".join(
            f"the {n}_ columns are one object, {n}, null when they are all empty" for n in objects) + "."} if objects else {}

    def resource(name: str, model, n: int) -> dict:
        return {"name": name, "profile": "tabular-data-resource", "path": f"{name}.csv", "format": "csv",
                "mediatype": "text/csv",
                "encoding": "utf-8", "description": f"{model.__doc__.strip()} {n:,} rows. {rel.notice()}",
                "schema": _table_schema(model), **nested(model),
                "alternates": [f"{name}.jsonl"]}

    def document(name: str, model) -> dict:
        return {"name": name, "path": f"{name}.json", "format": "json", "mediatype": "application/json",
                "encoding": "utf-8", "description": f"{model.__doc__.strip()} {rel.notice()}",
                "schema": model.model_json_schema()}

    return {
        # Not "tabular-data-package": funnel.json is one JSON document, not a table.
        "profile": "data-package",
        "name": "col4a1a2-variant-evidence",
        "title": "COL4A1/COL4A2 published variant evidence",
        "version": __version__,
        "data_as_of": rel.data_as_of,
        "description": f"{rel.notice()} {rel.selection()}",
        "licenses": [{**LICENSE, "description": licence_notice()}],
        "sources": sources_mod.datapackage_sources(),
        "resources": [{**resource("evidence", schemas.EvidenceRow, len(rel.evidence)),
                       "description": f"{rel.selection()} {rel.notice()}"},
                      {**resource("variants", schemas.VariantRow, len(rel.variants)),
                       "description": f"{schemas.VariantRow.__doc__.strip()} {rel.variants_note()} {rel.notice()}"},
                      resource("literature", schemas.LiteratureRow, len(rel.literature)),
                      document("funnel", schemas.FunnelDoc), document("geography", schemas.GeographyDoc)],
    }


def licence_notice() -> str:
    """What CC BY covers and what it cannot: one wording for every output."""
    return ("Our data are released under CC BY 4.0. That does not cover the quotes: those from papers stay under "
            "their authors' copyright and each article's own license, and those from laboratories' submissions under "
            "the laboratories' copyright.")


def readme(rel: Release) -> str:
    """The notice for anyone holding the tables without the site."""
    return "\n".join([
        f"COL4A1/COL4A2 published variant evidence, version {__version__}, data as of {rel.data_as_of}",
        "",
        rel.notice(),
        "",
        "evidence.csv / evidence.jsonl: " + rel.selection() + " The clinvar_ columns (one object, clinvar, in the "
        "JSON Lines) say whether ClinVar's record of the variant knows the paper; a missing citation is not "
        "evidence about the variant.",
        "variants.csv / variants.jsonl: " + rel.variants_note(),
        "literature.csv / literature.jsonl: every paper considered and what became of it.",
        "funnel.json: every stage of the pipeline as counts, from the papers found to the dataset.",
        "geography.json: papers by the first author's country. " + geography_mod.ACCURACY,
        "datapackage.json describes every column.",
        "",
        "License: " + licence_notice() + " " + LICENSE["path"],
        "",
        *sources_mod.readme_block(),
        "",
    ])


def _embed(obj) -> str:
    """JSON safe inside a <script> element."""
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def nav(active: str) -> str:
    """The top bar, shared by every page; `active` is the page: "about", "data", "pipeline", "downloads" or
    "sources"."""
    from html import escape

    def link(href: str, label: str, key: str) -> str:
        current = ' aria-current="page"' if key == active else ""
        return f'<a href="{href}"{current}>{label}</a>'

    repo = (f'<a href="{escape(__repository__)}" rel="noopener">GitHub</a>' if __repository__ else "")
    return ('<header class="topnav"><div class="inner">'
            '<a class="brand" href="index.html"><span class="gene">COL4A1</span>/<span class="gene">COL4A2</span>'
            '<span class="rest"> variant evidence</span></a><nav aria-label="Site">'
            + link("index.html", "About", "about") + link("data.html", "Data", "data")
            + link("pipeline.html", "Pipeline", "pipeline")
            + link("downloads.html", "Downloads", "downloads") + link("sources.html", "Sources", "sources") + repo
            + '<button type="button" class="theme" id="theme-toggle" aria-label="Switch theme">'
            '<svg class="i-moon" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>'
            '<svg class="i-sun" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4.5"/>'
            '<path d="M12 1.5v2.5M12 20v2.5M1.5 12H4M20 12h2.5M4.6 4.6l1.8 1.8M17.6 17.6l1.8 1.8M4.6 19.4l1.8-1.8M17.6 6.4l1.8-1.8"/></svg>'
            "</button>"
            + "</nav></div></header>")


def footer(rel: Release) -> str:
    """The foot of every page: the version and the licence."""
    from html import escape

    licence = escape(licence_notice()).replace("CC BY 4.0", f'<a href="{LICENSE["path"]}">CC BY 4.0</a>', 1)
    return (f'  <footer>\n    <p>{licence}</p>\n    <p class="version">Version {escape(__version__)}, data as of {escape(rel.data_as_of)}</p>\n'
            "  </footer>\n")


def render(page: str, rel: Release, *, title: str, heading: str, fill: dict[str, str] | None = None,
           scripts: tuple[str, ...] = (), payload: dict | None = None, main_class: str = "") -> str:
    """One page: templates/<page>.html inside the shared layout.

    Every page opens the same way, with its heading and the notice, and ends
    with the shared footer. `heading` is HTML; `fill` replaces the page's own
    placeholders. Page scripts are plain files
    under js/, concatenated inside one function scope with the payload as `D`.
    The payload goes in last, so no placeholder inside extracted text is ever
    substituted.
    """
    from html import escape

    body = (TEMPLATES / f"{page}.html").read_text(encoding="utf-8")
    for key, value in (fill or {}).items():
        body = body.replace(f"@@{key}@@", value)
    script = ""
    if scripts:
        script = ('<script type="application/json" id="data-json">@@DATA@@</script>\n<script>\n(function () {\n'
                  '  "use strict";\n  var D = JSON.parse(document.getElementById("data-json").textContent);\n'
                  + "".join((JS / f"{n}.js").read_text(encoding="utf-8") for n in scripts) + "})();\n</script>\n")
    html = ((TEMPLATES / "layout.html").read_text(encoding="utf-8")
            .replace("@@TITLE@@", escape(title)).replace("@@DESCRIPTION@@", escape(DESCRIPTION))
            .replace("@@CSS@@", CSS.read_text(encoding="utf-8")).replace("@@NAV@@", nav(page))
            .replace(' class="@@CLASS@@"', f' class="{main_class}"' if main_class else "")
            .replace("@@HEADING@@", heading).replace("@@NOTICE@@", escape(rel.notice()))
            .replace("@@FOOTER@@", footer(rel)).replace("@@SCRIPT@@", script).replace("@@MAIN@@", body))
    return html.replace("@@DATA@@", _embed(payload)) if scripts else html


def summary(rel: Release) -> str:
    """The About page's count, of the variants the map draws and the papers they come from."""
    nv, npapers = len(rel.variants), len({p for v in rel.variants for p in v["pmids"]})
    others = len({e["pmid"] for e in rel.evidence}) - npapers
    waiting = sum(1 for r in rel.literature if r["status"] in ("kept_not_read", "kept_pending"))
    return (f"{nv:,} distinct {'variant' if nv == 1 else 'variants'} from {npapers:,} {'paper' if npapers == 1 else 'papers'}, "
            f"out of {len(rel.literature):,} papers considered."
            + (f" {others:,} more {'paper has' if others == 1 else 'papers have'} only records that cannot be "
               "grouped by variant." if others > 0 else "")
            + (f" {waiting:,} more judged relevant {'is' if waiting == 1 else 'are'} waiting to be read."
               if waiting else ""))


def home(rel: Release) -> str:
    """The About page: what this is, the protein map, and where to go next."""
    from html import escape

    keep = ("variant_id", "gene", "protein_position", "n_papers", "probands_min", "probands_max", "variant_class")
    payload = {"variants": [{k: v[k] for k in keep} for v in rel.variants], "proteins": variants_mod.PROTEINS}
    return render("about", rel, title="COL4A1/COL4A2 variant evidence",
                  heading='<span class="gene">COL4A1</span> and <span class="gene">COL4A2</span> variants in the '
                          'published literature', fill={"SUMMARY": escape(summary(rel))},
                  scripts=("common", "map"), payload=payload)


def downloads_page(rel: Release, data: Path) -> str:
    from col4a1a2.publish.downloads import body

    return render("downloads", rel, title="Downloads: COL4A1/COL4A2 variant evidence", heading="Downloads",
                  fill={"BODY": body(rel, data)}, main_class="doc")


def sources_page(rel: Release) -> str:
    """The Sources page: every upstream source, what is taken from it and on what terms (`publish.sources`)."""
    from col4a1a2.publish.sources import page_body

    return render("sources", rel, title="Sources: COL4A1/COL4A2 variant evidence", heading="Sources",
                  fill={"BODY": page_body(rel.clinvar_release, rel.model)}, main_class="doc")


def pipeline_page(rel: Release) -> str:
    """The Pipeline page: every filter with its counts (`rel.funnel`)."""
    from col4a1a2.publish.pipeline import body, world_payload

    return render("pipeline", rel, title="Pipeline: COL4A1/COL4A2 variant evidence",
                  heading="From papers found to the dataset", fill={"BODY": body(rel)}, main_class="pipeline",
                  scripts=("common", "funnel", "world"), payload=world_payload(rel))


def site(rel: Release) -> str:
    """The Data page: the three tables."""
    keep = ("pmid", "title", "journal", "first_pub_date", "status", "gate_reason", "n_records", "withdrawn")
    payload = {
        "include_all": rel.include_all, "n_extracted": rel.n_extracted, "verdicts": rel.verdicts,
        "evidence": rel.evidence,
        "variants": rel.variants, "variants_note": rel.variants_note(),
        # Hover text and column guides come from the row models and vocabularies,
        # the same descriptions datapackage.json carries, so the page cannot drift.
        "columns": {name: {f: info.description or "" for f, info in schemas.flat_fields(model).items()}
                    for name, model in (("variants", schemas.VariantRow), ("evidence", schemas.EvidenceRow),
                                        ("literature", schemas.LiteratureRow))},
        "glossary": {"phenotype_systems": PHENOTYPE_SYSTEMS, "variant_types": VARIANT_TYPES,
                     "variant_class": variants_mod.VARIANT_CLASSES},
        "statuses": STATUS_MEANINGS,
        "literature": [{k: r[k] for k in keep} for r in rel.literature],
    }
    lede = ("One row per variant per paper, with the review's verdict." if rel.include_all
            else "One row per variant per paper that passed review, complete or partial.")
    return render("data", rel, title="Data: COL4A1/COL4A2 variant evidence", heading="Data",
                  fill={"EVIDENCE_LEDE": lede}, scripts=("common", "tables"),
                  payload=payload)


def write(rel: Release, out: Path) -> list[Path]:
    data = out / "data"
    data.mkdir(parents=True, exist_ok=True)
    written = []
    for name, rows, cols in (("evidence", rel.evidence, EVIDENCE_COLUMNS),
                             ("variants", rel.variants, VARIANT_COLUMNS),
                             ("literature", rel.literature, LITERATURE_COLUMNS)):
        jsonl.write(data / f"{name}.jsonl", rows)
        jsonl.write_table(data / f"{name}.csv", cols, rows)
        written += [data / f"{name}.jsonl", data / f"{name}.csv"]
    schemas.write_document(data / "funnel.json", rel.funnel)
    schemas.write_document(data / "geography.json", rel.geography)
    schemas.write_document(data / "datapackage.json", datapackage(rel))
    # The tables cannot carry the notice themselves without breaking every CSV
    # parser, so it travels beside them in the same directory.
    jsonl.replace_atomically(data / "README.txt", readme(rel))
    jsonl.replace_atomically(out / "index.html", home(rel))
    jsonl.replace_atomically(out / "data.html", site(rel))
    jsonl.replace_atomically(out / "pipeline.html", pipeline_page(rel))
    # After the data files, whose sizes it states.
    jsonl.replace_atomically(out / "downloads.html", downloads_page(rel, data))
    jsonl.replace_atomically(out / "sources.html", sources_page(rel))
    return written + [data / "funnel.json", data / "geography.json", data / "datapackage.json", data / "README.txt",
                      out / "index.html", out / "data.html", out / "pipeline.html", out / "downloads.html",
                      out / "sources.html"]
