"""Command-line interface: `col4a1a2 <noun> <verb>`, plus the whole-database views.

`papers fetch`, `papers affiliations`, `extractions run`, `challenges run`,
`variants normalize` and `release build` write; `status`, `spend`, `ledger` and `check` read. The
tools that measure the pipeline are `col4a1a2-dev`.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import logging
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from dataclasses import field as dc_field
from pathlib import Path

import anthropic

from col4a1a2 import __version__, jsonl, schemas
from col4a1a2.config import REPO, ConfigError, Settings, load_settings
from col4a1a2.digest import sha256_text
from col4a1a2.discovery import DiscoveryLog
from col4a1a2.discovery import plan as plan_slices
from col4a1a2.extract import rows as rows_mod
from col4a1a2.extract.batch import Batch, Deferred, passes
from col4a1a2.extract.challenge import records_digest
from col4a1a2.extract.llm import Policy, ResponseArchive, SpendMeter
from col4a1a2.extract.passages import names_no_gene, passages_verdict
from col4a1a2.extract.prompt import PaperInput
from col4a1a2.extract.schema import ROUTES
from col4a1a2.extract.triage import TRIAGE_PROMPT_VERSION, TriageCache, decide, keyword_signals, llm_verdict
from col4a1a2.http import PoliteClient, TooManyFailures
from col4a1a2.ledger import Ledger, needs_review
from col4a1a2.sources import clinvar, europepmc, ncbi, pubtator
from col4a1a2.sources.europepmc import citation
from col4a1a2.sources.fulltext import TextRegion, jats_inventory, jats_to_text, names_gene_anywhere

log = logging.getLogger("col4a1a2")


def make_client(settings: Settings) -> PoliteClient:
    return PoliteClient(
        user_agent=settings.user_agent,
        cache_path=settings.http_cache,
        rates=settings.rates,
    )


def make_anthropic(settings: Settings) -> anthropic.Anthropic:
    """The one place an Anthropic client is constructed.

    The SDK defaults to two retries with 0.5s/8s backoff. Worst case per call
    is timeout x (retries + 1), so both come from config and stay bounded.
    """
    return anthropic.Anthropic(
        max_retries=settings.anthropic_max_retries,
        timeout=settings.anthropic_timeout_s,
    )


def has_api_key() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def require_api_key() -> bool:
    """For commands that cannot run without Claude: say so and let the caller exit 2."""
    if has_api_key():
        return True
    print("ANTHROPIC_API_KEY is not set; export it and re-run.", file=sys.stderr)
    return False


def select_pmids(items: list, pmids: list[str] | None, *, key=lambda x: x["pmid"]) -> list:
    """Keep only the named papers, and say which names matched nothing.

    Piloting a prompt change against papers whose answers are known is how this
    project checks a change before paying for the corpus; a mistyped PMID that
    silently matches nothing makes the pilot look clean.
    """
    if not pmids:
        return items
    wanted = set(pmids)
    kept = [x for x in items if key(x) in wanted]
    missing = wanted - {key(x) for x in kept}
    if missing:
        print(f"not in this snapshot or not current here: {', '.join(sorted(missing))}", file=sys.stderr)
    return kept


def snapshot_dir(arg: str | None, settings: Settings) -> Path:
    d = Path(arg) if arg else settings.snapshot_root / dt.date.today().isoformat()
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- fetch-papers

@dataclass
class _Enrichment:
    """What the supplement and figure stages added to one paper."""
    supplements: list[tuple[str, str]] = dc_field(default_factory=list)
    figures: list[tuple[str, str]] = dc_field(default_factory=list)
    bundle_summary: dict = dc_field(default_factory=dict)
    supplement_meta: list[dict] = dc_field(default_factory=list)
    figure_meta: list[dict] = dc_field(default_factory=list)
    gate: dict = dc_field(default_factory=dict)
    vision_usage: dict = dc_field(default_factory=lambda: {"input": 0, "output": 0, "calls": 0})


def _enrich(
    client: PoliteClient,
    pt,
    xml: bytes,
    pmcid: str,
    dest: Path,
    *,
    st: Settings,
    want_supplements: bool,
    want_figures: bool,
    force_figures: bool,
    acl=None,
    fig_cache=None,
    fig_llm=None,
    meter: SpendMeter | None = None,
) -> _Enrichment:
    """Fetch the article's file bundle, parse its tables, and transcribe figures.

    Ordering matters: supplements are added before the figure gate is evaluated,
    so a paper whose supplementary table supplies the variants never pays for
    vision and never gains model-transcribed evidence it does not need.
    """
    from col4a1a2.sources import supplements as sup
    from col4a1a2.sources import tabular

    e = _Enrichment()
    if not (want_supplements or want_figures):
        return e

    bundle = sup.load_cached(dest)
    if bundle is None:
        bundle = sup.fetch_bundle(client, pmcid, deadline_s=st.bundle_deadline_s)
    else:
        log.info("%s: reusing %d bundle members already on disk", pmcid, len(bundle.members))
    if not bundle.ok:
        e.bundle_summary = bundle.summary()
        log.info("%s: no usable bundle (%s)", pmcid, bundle.skip_reason or f"HTTP {bundle.status}")
        return e

    figs, sups = jats_inventory(xml)
    sup.expand_archives(bundle)
    sup.classify(bundle, figs, sups)
    # Summarise after classifying, or every member still counts as unmatched.
    e.bundle_summary = bundle.summary()
    sup.write_members(bundle, dest)

    if want_supplements:
        # One budget for the whole paper, not per file: a paper with eight parsed
        # supplements would otherwise contribute eight times the cap.
        char_budget = st.supplements_max_chars_per_paper
        # Keyed by basename and by stem, because some publishers emit hrefs with
        # no extension; without the stem fallback the region would be labelled
        # "mmc1.xlsx" instead of "eTable 2", in both the prompt and the provenance.
        label_for: dict[str, str] = {}
        for s_ref in sups:
            for href in s_ref.hrefs:
                base = Path(href).name
                label = s_ref.label or s_ref.caption[:60]
                label_for.setdefault(base, label)
                label_for.setdefault(Path(base).stem, label)
        for m in bundle.by_kind("supplement"):
            outer = m.archive or m.name
            meta = {"member": m.name, "ext": m.ext, "bytes": m.size,
                    "label": label_for.get(outer) or label_for.get(Path(outer).stem, ""),
                    "sheets": [], "skip_reason": ""}
            if m.archive:
                meta["archive"] = m.archive
            if m.ext == "zip" and not m.archive:
                meta["skip_reason"] = "archive; its members are read separately"
                e.supplement_meta.append(meta)
                continue
            if m.ext not in tabular.SUPPORTED:
                meta["skip_reason"] = f"unsupported extension {m.ext!r}"
                e.supplement_meta.append(meta)
                continue
            try:
                parsed = tabular.parse(m.data, m.ext)
            except tabular.UnsupportedSupplement as exc:
                meta["skip_reason"] = str(exc)
                e.supplement_meta.append(meta)
                continue
            sheets = [sh for sh in tabular.filter_sheets(parsed, keep_all_below=st.supplements_keep_all_below_rows,
                                                         max_rows=st.supplements_max_rows_per_sheet) if sh.rows]
            if sheets:
                text, rendered = tabular.sheets_to_text(
                    meta["label"], m.name, sheets, max_chars=char_budget)
                if rendered < len(sheets):
                    # A file that does not fit is cut to the rows naming our
                    # genes before any sheet is left out; one that fits is
                    # rendered as before, so its text and hash do not change.
                    # The cut stands only if some of it fits; otherwise the
                    # sheets that did fit are kept rather than nothing.
                    strict = tabular.gene_rows_only(parsed, max_rows=st.supplements_max_rows_per_sheet)
                    if strict:
                        s_text, s_rendered = tabular.sheets_to_text(
                            meta["label"], m.name, strict, max_chars=char_budget)
                        if s_rendered:
                            sheets, text, rendered = strict, s_text, s_rendered
                            meta["gene_rows_only"] = True
                # Record only the sheets that actually reached the prompt; claiming
                # the rest would be exactly the silent truncation this guards against.
                meta["sheets"] = [sh.summary() for sh in sheets[:rendered]]
                meta["sheets_dropped_at_cap"] = len(sheets) - rendered
                if rendered:
                    e.supplements.append((meta["label"] or m.name, text))
                    char_budget -= len(text)
            e.supplement_meta.append(meta)

    if want_figures and acl is not None and fig_cache is not None:
        from col4a1a2.extract import figures as figmod

        probe = type(pt)(pmid=pt.pmid, pmcid=pt.pmcid, title=pt.title, abstract=pt.abstract,
                         body=pt.body, n_tables=pt.n_tables, supplements=list(e.supplements))
        chosen, gate = figmod.select_figures(figs, probe.as_prompt_text(), force=force_figures,
                                             max_figures=st.figures_max_per_paper)
        e.gate = gate
        for fig in chosen:
            member = next((bundle.find(h) for h in fig.graphic_hrefs if bundle.find(h)), None)
            meta = {"fig_id": fig.fig_id, "label": fig.label, "member": member.name if member else "",
                    "selected": True, "select_reason": gate.get("selected_reason", ""),
                    "transcribed": False, "skip_reason": ""}
            if member is None or member.data is None:
                meta["skip_reason"] = "no readable image member"
                e.figure_meta.append(meta)
                continue
            mt = figmod.media_type_for(member.ext)
            if mt is None:
                meta["skip_reason"] = f"unsupported image type {member.ext!r}"
                e.figure_meta.append(meta)
                continue
            digest = fig_cache.digest(member.data)
            meta["image_sha256"] = digest
            cached = fig_cache.get(digest, fig_llm.model, refresh=fig_llm.refresh)
            if cached is None and meter is not None and meter.over_budget():
                meta["skip_reason"] = "budget reached"
                e.figure_meta.append(meta)
                continue
            if cached is None:
                try:
                    with meter.metered() if meter is not None else contextlib.nullcontext():
                        tr, reply = figmod.transcribe_figure(acl, member.data, mt, fig,
                                                             image_sha256=digest,
                                                             max_tokens=st.figures_max_tokens,
                                                             **fig_llm.kwargs())
                    usage = reply.usage_row()
                    cached = fig_cache.put(pmcid=pmcid, fig=fig, image_sha256=digest,
                                           transcription=tr, usage=usage, provenance=reply.provenance())
                except Exception as exc:  # noqa: BLE001
                    # A figure is optional enrichment. Letting one bad image abort
                    # the fetch would discard every paper gathered so far, along
                    # with the rate-limited downloads and the paid vision calls.
                    meta["skip_reason"] = f"transcription failed: {type(exc).__name__}: {exc}"
                    log.warning("%s %s: %s", pmcid, fig.fig_id, exc)
                    e.figure_meta.append(meta)
                    continue
                e.vision_usage["input"] += usage["input"]
                e.vision_usage["output"] += usage["output"]
                e.vision_usage["calls"] += 1
            tr = figmod.FigureTranscription.model_validate(cached["transcription"])
            meta.update({"transcribed": True, "legible": tr.legible,
                         "contains_variant_labels": tr.contains_variant_labels,
                         "figure_prompt_version": cached.get("figure_prompt_version", "")})
            if tr.contains_variant_labels and tr.items:
                e.figures.append((figmod.transcript_label(fig, tr), figmod.transcription_to_text(fig, tr)))
            else:
                meta["skip_reason"] = "no variant labels in figure"
            e.figure_meta.append(meta)
    return e


def cmd_fetch_papers(a: argparse.Namespace) -> int:
    from col4a1a2.extract.triage import (
        body_carrier_units,
        judge_passages,
        keep_named,
        keep_prior_promotion,
        promote_on_body,
        promote_on_supplement,
        set_order,
        wants_supplements,
    )
    from col4a1a2.supplement_scan import ScanCache
    from col4a1a2.supplement_scan import scan as supplement_scan

    st: Settings = a.settings
    client = make_client(st)
    email = st.contact_email
    # `--pmid`: these papers and no search. Asked for before anything is written.
    asked_for = list(dict.fromkeys(a.pmid or []))
    named_metas = europepmc.lookup_pmids(client, asked_for) if asked_for else {}
    if unknown := [p for p in asked_for if p not in named_metas]:
        print(f"Europe PMC knows no paper with PMID {', '.join(unknown)}; nothing fetched", file=sys.stderr)
        return 2
    snap = snapshot_dir(a.snapshot, a.settings)

    # Time-sliced discovery. A sealed slice is never queried again, so a monthly
    # run stops re-downloading the whole historical sweep (303 cached search
    # rows, 17.4 MB) to find twenty new papers.
    dlog = DiscoveryLog(st.curated_dir / "discovery.jsonl")
    todo, sealed = plan_slices(a.date_from or "2000-01-01",
                               a.date_to or dt.date.today().isoformat(),
                               st.europepmc_query, dlog, rediscover=a.rediscover) if not asked_for else ([], [])
    # Every slice is still queried, so the candidate set never shrinks. What
    # sealing changes is the cache lifetime: a sealed slice's query is immutable
    # -- a closed date range against a fixed query string -- so its answer is
    # cached forever rather than expiring on the 7-day TTL that makes a monthly
    # run re-download the whole historical sweep. Only the open window pays.
    sealed_keys = {sl.key for sl in sealed}
    log.info("Europe PMC: %d slices, %d sealed (served from cache permanently)",
             len(todo) + len(sealed), len(sealed))
    epmc: list[europepmc.PaperMeta] = []
    for sl in sorted(todo + sealed, key=lambda s: s.date_from):
        is_sealed_slice = sl.key in sealed_keys
        got = europepmc.search(
            client, st.europepmc_query, date_from=sl.date_from, date_to=sl.date_to,
            page_size=st.europepmc_page_size, max_results=a.max_search,
            ttl=None if is_sealed_slice else 7 * 86400,
        )
        epmc.extend(got)
        if is_sealed_slice:
            continue
        available = None
        try:
            available = europepmc.hit_count(
                client,
                f"({st.europepmc_query}) AND FIRST_PDATE:[{sl.date_from} TO {sl.date_to}]",
            )
        except Exception as e:  # coverage reporting must never break a fetch  # noqa: BLE001
            log.debug("hit_count failed for %s: %s", sl.key, e)
        # A slice truncated by --max-search has not been covered, so recording it
        # complete would silently freeze a partial sweep.
        complete = available is None or len(got) >= available
        dlog.record(query=st.europepmc_query, sl=sl, hits_available=available,
                    hits_fetched=len(got), complete=complete)
        if available is not None and not complete:
            log.warning("slice %s: fetched %d of %d available", sl.key, len(got), available)
    # The search over full text, for a paper whose title and abstract name neither gene. Asked over the whole
    # window every time and never sealed: a paper's text can be indexed years after its date.
    fulltext: list[europepmc.PaperMeta] = []
    if st.fulltext_query and not a.skip_fulltext and not asked_for:
        fulltext = europepmc.search(client, st.fulltext_query, date_from=a.date_from or "2000-01-01",
                                    date_to=a.date_to, page_size=st.europepmc_page_size, max_results=a.max_search)
    by_search = {m.pmid for m in epmc}
    for m in fulltext:
        m.source = "fulltext"
    ledger = Ledger(st.curated_dir / "ledger.jsonl")
    by_pmid: dict[str, europepmc.PaperMeta] = {}
    n_no_pmid = 0
    for m in epmc + fulltext:
        if m.pmid:
            by_pmid.setdefault(m.pmid, m)
        else:
            # Write point 1. These get no snapshot row and no triage decision,
            # so the ledger is their only record. Identity falls back to DOI,
            # then to a title hash.
            n_no_pmid += 1
            ledger.record_candidate(
                pmid=None, doi=m.doi, title=m.title, journal=m.journal,
                first_pub_date=m.first_pub_date, is_open_access=m.is_open_access,
                has_pmcid=bool(m.pmcid), found_by={"fulltext" if m.source == "fulltext" else "europepmc"},
                dropped_at="no_pmid", snapshot=snap.name,
            )
    log.info("Europe PMC: %d results and %d by full text, %d papers with a PMID", len(epmc), len(fulltext), len(by_pmid))

    # Every source that returned each PMID, so the ledger can say "both" and
    # the marginal yield of each source can be measured.
    found: dict[str, set[str]] = {p: {"europepmc"} for p in by_pmid if p in by_search}
    for m in fulltext:
        if m.pmid:
            found.setdefault(m.pmid, set()).add("fulltext")
    for pmid, m in named_metas.items():
        m.source = "named"
        by_pmid[pmid], found[pmid] = m, {"named"}
    pubtator_hits: dict[str, dict] = {}
    # Each search hit carries a sentence of full text with PubTator's
    # annotations; triage reads it, since it is the only full-text evidence
    # for a paper that has not been downloaded.
    snippets: dict[str, list[str]] = {}
    n_lookup_requested = n_lookup_resolved = 0
    if not a.skip_pubtator and not asked_for:
        for q in st.pubtator_queries:
            res = pubtator.search(client, q, page_size=st.pubtator_page_size, max_results=a.max_search)
            for r in res:
                pmid = str(r.get("pmid") or "")
                date = (r.get("date") or "")[:10]
                if not pmid:
                    continue
                if a.date_from and date and date < a.date_from:
                    continue
                if a.date_to and date and date > a.date_to:
                    continue
                pubtator_hits.setdefault(pmid, r)
                found.setdefault(pmid, set()).add("pubtator")
                if r.get("text_hl"):
                    snippets.setdefault(pmid, []).append(r["text_hl"])
        log.info("PubTator: %d PMIDs in window", len(pubtator_hits))
    clinvar_pmids: set[str] = set()
    # Those a ClinVar record links or a laboratory says report the variant, which triage's model does not overrule.
    vouched: set[str] = set()
    clinvar_counts: dict = {}
    if st.clinvar_terms and not a.skip_clinvar and not asked_for:
        clinvar_pmids, clinvar_counts = clinvar.cited_pmids(client, st.clinvar_terms, email)
        from col4a1a2.clinvar import named_in_submissions

        named, observed = named_in_submissions(jsonl.read(st.clinvar) if st.clinvar.exists() else [])
        vouched = clinvar_pmids | observed
        clinvar_counts["clinvar_comment_pmids"] = len(named - clinvar_pmids)
        clinvar_pmids |= named
    # PMIDs only PubTator or ClinVar found: look them up in Europe PMC to get PMCID/OA/abstract.
    missing = [p for p in sorted(set(pubtator_hits) | clinvar_pmids) if p not in by_pmid]
    resolved = europepmc.lookup_pmids(client, missing)
    n_clinvar_out_of_window = 0
    for pmid, m in resolved.items():
        if pmid in by_pmid:
            continue
        if pmid not in pubtator_hits:
            # ClinVar's links carry no date, so its papers are windowed here.
            date = m.first_pub_date or ""
            if (a.date_from and date and date < a.date_from) or (a.date_to and date and date > a.date_to):
                n_clinvar_out_of_window += 1
                clinvar_pmids.discard(pmid)
                continue
        m.source = "pubtator" if pmid in pubtator_hits else "clinvar"
        by_pmid[pmid] = m
    n_clinvar_undated = 0
    for pmid in missing:
        if pmid in by_pmid or pmid not in (pubtator_hits.keys() | clinvar_pmids):
            continue
        if pmid not in pubtator_hits and (a.date_from or a.date_to):
            # A ClinVar citation Europe PMC cannot resolve has no date, so a
            # windowed run cannot place it; it would otherwise be added again
            # by every monthly run. A run with no window takes it.
            n_clinvar_undated += 1
            clinvar_pmids.discard(pmid)
            continue
        # Nothing is known about this paper beyond the finding source's own
        # row, so `is_open_access=False` here means "not retrieved".
        # `metadata_source` carries that distinction to the open-access filter
        # and the ledger, so it is never recorded as closed access on no evidence.
        r = pubtator_hits.get(pmid, {})
        by_pmid[pmid] = europepmc.PaperMeta(pmid=pmid, pmcid=None, doi=r.get("doi"), title=r.get("title", ""),
                                            journal=r.get("journal"), pub_year=None,
                                            first_pub_date=(r.get("date") or "")[:10] or None,
                                            is_open_access=False, abstract=None,
                                            source="pubtator" if r else "clinvar",
                                            metadata_source="pubtator_only" if r else "clinvar_only")
    for pmid in clinvar_pmids:
        found.setdefault(pmid, set()).add("clinvar")
    n_fulltext_only = sum(v == {"fulltext"} for v in found.values())
    n_lookup_requested, n_lookup_resolved = len(missing), len(resolved)

    metas = list(by_pmid.values())
    # Captured before the filter reassigns `metas`, so the manifest reports a
    # pre-filter number under this name.
    n_candidates_before_filters = len(metas)
    if a.oa_only:
        kept_oa = [m for m in metas if m.is_open_access and m.pmcid]
        # Write point 2. The filter runs before the triage loop, so a paper cut
        # here never gets a decision row; this is its only trace.
        # Partitioned by object identity: `m not in kept_oa` compares dataclass
        # fields down a list, which is quadratic over a pool of thousands.
        keep_ids = {id(m) for m in kept_oa}
        dropped = [m for m in metas if id(m) not in keep_ids]
        for m in dropped:
            ledger.record_candidate(
                pmid=m.pmid, doi=m.doi, title=m.title, journal=m.journal,
                first_pub_date=m.first_pub_date, is_open_access=m.is_open_access,
                has_pmcid=bool(m.pmcid), found_by=found.get(m.pmid, {m.source}), citation=citation(m),
                dropped_at=("no_metadata" if m.metadata_source != "europepmc" else "oa_filter"),
                snapshot=snap.name,
            )
        log.info("open-access filter: dropped %d of %d candidates", len(dropped), len(metas))
        metas = kept_oa

    # Triage before downloading any full text: PubTator annotations come from the
    # title/abstract export and are cheap; full texts are fetched only for kept papers.
    want_annots = [m.pmid for m in metas if m.pmid] if not a.skip_pubtator else []
    n_pubtator_requested = len(want_annots)
    annots = pubtator.export_biocjson(client, want_annots) if want_annots else {}
    gene_ids = set(st.pubtator_gene_ids)

    # The LLM gate runs on title + abstract only, before any full text is fetched.
    # Without a key (or with --no-llm-triage) we fall back to the keyword rule,
    # which measures the same recall but keeps 3x the noise (docs/measurements.md).
    use_llm = not a.no_llm_triage and has_api_key()
    if not use_llm and not a.no_llm_triage:
        log.warning("ANTHROPIC_API_KEY not set; falling back to keyword triage")
    tcache = TriageCache(st.triage_cache)
    acl = make_anthropic(st) if use_llm else None
    archive = ResponseArchive(st.responses_dir)
    triage_llm = Policy(st.triage_model, st.triage_effort, archive, refresh=a.no_llm_cache)
    # One meter for every Claude call the fetch makes, triage and figures alike.
    meter = SpendMeter(st.price_for, archive, a.budget_usd)
    n_triage_deferred = 0
    fig_llm = Policy(st.figure_model, st.figure_effort, archive, refresh=a.no_llm_cache)

    # An open paper is asked about on the passages of its text that name a gene
    # (`extract/passages.py`); one with no open text, on its abstract. A paper
    # already extracted is not asked again, and one named by PMID is kept anyway.
    scans = ScanCache(st.supplement_scans)
    open_texts: dict[str, bytes] = {}
    if use_llm and not a.no_body_scan and not asked_for:
        open_texts = ncbi.pmc_full_texts(client, sorted({
            m.pmcid for m in metas if m.pmcid and m.is_open_access and not ledger.was_extracted(m.pmid)}), email)
    n_answers: Counter = Counter()
    scanned: dict[str, dict | None] = {}

    def scan_supplements(pmcid: str) -> dict | None:
        """One attempt a run: a scan that fails before the question is not repeated after it."""
        if pmcid not in scanned:
            scanned[pmcid] = supplement_scan(client, scans, pmcid, st)
        return scanned[pmcid]

    def on_passages(m) -> dict | None:
        """The verdict on the paper's open text, {} if it has none to ask about, None if it could not be asked."""
        pt = jats_to_text(open_texts[m.pmcid]) if m.pmcid in open_texts else None
        if pt is None or not pt.body.strip():
            return {}
        text = pt.as_prompt_text()
        if names_no_gene(text):
            return {} if names_gene_anywhere(open_texts[m.pmcid]) else {"own_carrier": "no gene"}
        if not a.no_supplements and not body_carrier_units(pt.body) and wants_supplements(pt.body):
            got = scan_supplements(m.pmcid)
            if got and got.get("units"):
                text += "\n\n[TABLE] Rows of the supplementary tables\n" + "\n".join(got["units"])
        return passages_verdict(acl, tcache, meter, triage_llm, m.pmid, m.title, m.abstract, text)

    triaged: list[tuple[europepmc.PaperMeta, list[dict], dict]] = []
    for m in metas:
        doc = annots.get(m.pmid, {})
        hints = pubtator.annotations(doc) if m.pmid in annots else []
        linked = pubtator.gene_linked_variants(doc, gene_ids) if doc else []
        tr = keyword_signals(m.title, m.abstract, hints=hints, linked=linked,
                             search_hit=m.pmid in pubtator_hits, gene_ids=gene_ids,
                             snippet_carrier=pubtator.snippet_carrier(snippets.get(m.pmid, []), gene_ids),
                             clinvar_cited=m.pmid in vouched)
        if use_llm:
            verdict = on_passages(m)
            prior = ledger.state(m.pmid or "").get("triage") or {}
            if verdict == {} and prior.get("own_carrier"):
                # This run did not read the text, so an abstract does not overrule the run that did.
                verdict = {"own_carrier": prior["own_carrier"], "reason": prior.get("llm_reason") or ""}
            if verdict:
                n_answers[verdict["own_carrier"]] += 1
                judge_passages(tr, verdict)
                triaged.append((m, hints, tr))
                continue
            cached = None if verdict is None else llm_verdict(acl, tcache, meter, triage_llm, m.pmid, m.title, m.abstract)
            if cached is None:
                # No verdict rather than a guessed one; the next run with budget
                # asks. Evidence from beyond the abstract keeps a paper now; any
                # other stays untriaged in the ledger.
                n_triage_deferred += 1
                tr["deferred"] = not decide(tr)
                triaged.append((m, hints, tr))
                continue
            tr["llm_keep"] = bool(cached["read_full_text"])
            tr["llm_reason"] = cached.get("reason", "")
            tr["triage_prompt_version"] = cached.get("triage_prompt_version", TRIAGE_PROMPT_VERSION)
            decide(tr)
        else:
            tr["keep"] = tr["keyword_keep"]
        triaged.append((m, hints, tr))

    if asked_for:
        for _m, _hints, tr in triaged:
            keep_named(tr)
    triaged.sort(key=lambda x: (x[2]["keep"], x[2]["pubtator_gene_linked_variant"],
                                x[2]["pubtator_search_hit"], x[0].first_pub_date or ""), reverse=True)
    n_keep_all = sum(1 for _, _, tr in triaged if tr["keep"])
    log.info("triage: %d of %d papers kept (%s); cache hits %d, new calls %d",
             n_keep_all, len(metas), "llm" if use_llm else "keyword", tcache.hits, tcache.misses)
    if n_triage_deferred:
        log.warning("%s: %d papers left untriaged for a later run",
                    "the account cannot call Claude" if meter.blocked else f"budget of ${a.budget_usd:.2f} reached"
                    if meter.over_budget() else "calls failed", n_triage_deferred)
    if n_answers:
        log.info("asked on passages of the open text: %s", dict(sorted(n_answers.items())))
    # The body scan, before any verdict is recorded: a rejected open-access paper
    # whose body names a carrier variant is kept (`triage.promote_on_body`).
    # Through NCBI efetch, 20 articles a request: Europe PMC serves one per
    # request, at 25 to 40 seconds each on 2026-12-14, which made a scan of
    # 2,200 papers a day's work. Open access only, and responses are cached
    # with no expiry, so a later fetch with the same rejects asks nothing.
    n_body_requested = n_body_resolved = n_body_with_body = n_body_promoted = 0
    body_read: set[str] = set()
    supplement_read: set[str] = set()
    n_sup_scan = n_sup_promoted = 0
    if not a.no_body_scan:
        scan = [(m, tr) for m, _hints, tr in triaged
                if not tr.get("keep") and not tr.get("deferred") and m.pmcid and m.is_open_access]
        n_body_requested = len(scan)
        texts = {p: open_texts[p] for p in {m.pmcid for m, _ in scan} & set(open_texts)}
        if want := sorted({m.pmcid for m, _ in scan} - set(texts)):
            texts |= ncbi.pmc_full_texts(client, want, email)
        for m, tr in scan:
            if m.pmcid not in texts:
                continue
            n_body_resolved += 1
            body_read.add(m.pmid)
            body = jats_to_text(texts[m.pmcid]).body
            n_body_with_body += bool(body.strip())
            n_body_promoted += promote_on_body(tr, body_carrier_units(body))
            # A gene named with no variant: the variant may be in a supplementary table.
            if not tr["keep"] and not a.no_supplements and wants_supplements(body):
                n_sup_scan += 1
                got = scan_supplements(m.pmcid)
                if got is not None:
                    supplement_read.add(m.pmid)
                    n_sup_promoted += promote_on_supplement(tr, got["n_units"])
        log.info("body scan: %d of %d rejected open-access papers read (%d with a body), %d kept",
                 n_body_resolved, n_body_requested, n_body_with_body, n_body_promoted)
        if n_body_requested >= 20 and n_body_resolved < n_body_requested / 2:
            log.warning("body scan: only %d of %d full texts arrived; the scan saw too little to trust",
                        n_body_resolved, n_body_requested)
        log.info("supplement scan: %d of %d papers asked for, %d kept", len(supplement_read), n_sup_scan, n_sup_promoted)
        n_keep_all += n_body_promoted + n_sup_promoted
    # A promotion an earlier run recorded stands unless this run looked again at what it rests on.
    for m, _hints, tr in triaged:
        if m.pmid and not tr.get("deferred"):
            n_keep_all += keep_prior_promotion(tr, ledger.state(m.pmid).get("triage"), body_read=m.pmid in body_read,
                                               supplement_read=m.pmid in supplement_read)
    n_last = sum(set_order(tr) for _m, _hints, tr in triaged)
    triaged.sort(key=lambda x: (x[2]["keep"], x[2]["pubtator_gene_linked_variant"],
                                x[2]["pubtator_search_hit"], x[0].first_pub_date or ""), reverse=True)
    # Write point 3. Recorded for every triaged candidate, including the ones
    # `--limit` is about to discard, so each carries its title, journal, date
    # and identifier rather than a bare triage decision.
    for m, _hints, tr in triaged:
        # No disposition: a paper `--limit` did not reach this run is still in
        # play, and recording otherwise would let a later, narrower run bury
        # work already done. The per-run count goes in the manifest instead, and
        # `col4a1a2 ledger` derives the backlog from triage and stage.
        ledger.record_candidate(
            pmid=m.pmid, doi=m.doi, title=m.title, journal=m.journal,
            first_pub_date=m.first_pub_date, is_open_access=m.is_open_access,
            has_pmcid=bool(m.pmcid), found_by=found.get(m.pmid, {m.source}), citation=citation(m),
            dropped_at="", snapshot=snap.name,
        )
        if m.pmid and not tr.get("deferred"):
            verdict = {k: tr.get(k) for k in ("keep", "llm_keep", "llm_reason", "pubtator_gene_linked_variant")}
            # Only when it decided the paper, so the verdicts the promoters leave
            # alone are unchanged and not recorded again.
            if tr.get("promoted_by"):
                verdict["promoted_by"] = tr["promoted_by"]
            verdict |= {k: tr[k] for k in ("own_carrier", "extract_last") if tr.get(k)}
            ledger.record_triage(m.pmid, verdict)
    # After the candidate events: where each looked-up paper's first author
    # is, derived offline from the metadata already in hand.
    from col4a1a2 import affiliations

    aff_counts = affiliations.record(
        affiliations.AffiliationLog(st.affiliations),
        ((m.pmid, m.affiliation, m.metadata_source) for m in by_pmid.values()), what="papers fetch")
    n_already_read = 0
    if a.new_only:
        # This run's selection, so it is counted in the manifest and never recorded against a paper. Its text stays
        # in the snapshot it was extracted from, which `extractions run` reads.
        unread = [x for x in triaged if not (x[2]["keep"] and ledger.was_extracted(x[0].pmid))]
        n_already_read = len(triaged) - len(unread)
        triaged = unread
        log.info("new papers only: %d kept papers already read are not fetched again", n_already_read)
    n_triaged = len(triaged)
    if a.limit:
        triaged = triaged[: a.limit]

    want_supplements = not a.no_supplements
    want_figures = not a.no_figures and has_api_key()
    if not a.no_figures and not want_figures:
        log.warning("ANTHROPIC_API_KEY not set; skipping figure transcription")
    acl = make_anthropic(st) if want_figures else None
    fig_cache = None
    if want_figures:
        from col4a1a2.extract.figures import FigureCache
        fig_cache = FigureCache(st.figure_cache)

    rows = []
    n_full = 0
    n_sup_files = 0
    n_fig_read = 0
    vision_usage = {"input": 0, "output": 0, "calls": 0}
    for m, hints, triage in triaged:
        xml, fulltext_source, failed = None, None, []
        if m.pmcid and (triage["keep"] or a.fetch_all_texts):
            xml, fulltext_source, failed = _full_text(client, m.pmcid, email)
        if xml:
            pt = jats_to_text(xml)
            (snap / "fulltext").mkdir(exist_ok=True)
            (snap / "fulltext" / f"{m.pmcid}.xml").write_bytes(xml)
            n_tables = pt.n_tables
            enr = _Enrichment()
            if triage["keep"] and (want_supplements or want_figures):
                try:
                    enr = _enrich(
                        client, pt, xml, m.pmcid, st.bundle_store / m.pmcid,
                        st=st, want_supplements=want_supplements, want_figures=want_figures,
                        force_figures=a.figures, acl=acl, fig_cache=fig_cache,
                        fig_llm=fig_llm, meter=meter,
                    )
                except Exception as exc:  # noqa: BLE001
                    # Enrichment is optional. Letting it raise would discard every
                    # paper fetched so far, along with the rate-limited downloads
                    # and the paid vision calls already spent on them.
                    log.warning("%s: enrichment failed (%s: %s)", m.pmcid, type(exc).__name__, exc)
                    enr = _Enrichment(bundle_summary={"skip_reason": f"{type(exc).__name__}: {exc}"})
                pt.supplements = enr.supplements
                pt.figures = enr.figures
                n_sup_files += len(enr.supplements)
                n_fig_read += len(enr.figures)
                for k in ("input", "output", "calls"):
                    vision_usage[k] += enr.vision_usage[k]
            text, regions = pt.as_prompt_text(), pt.regions()
            abstract_only = not pt.is_full_text
            has_abstract = bool(pt.abstract.strip())
            n_full += not abstract_only
        else:
            text = f"TITLE: {m.title}\n\nABSTRACT:\n{m.abstract or '(no abstract available)'}"
            abstract_only, n_tables, regions = True, 0, []
            has_abstract = bool((m.abstract or "").strip())
            enr = _Enrichment()
        rows.append({
            "pmid": m.pmid, "pmcid": m.pmcid, "doi": m.doi, "title": m.title, "journal": m.journal,
            "first_pub_date": m.first_pub_date, "pub_year": m.pub_year,
            "author_string": m.author_string, "authors": m.authors, "affiliation": m.affiliation,
            "author_affiliations": m.author_affiliations, "metadata_source": m.metadata_source,
            "abstract": m.abstract,
            "citation": citation(m),
            "is_open_access": m.is_open_access, "source": m.source,
            "abstract_only": abstract_only, "has_abstract": has_abstract, "n_tables": n_tables, "n_chars": len(text), "text": text,
            "text_sha256": sha256_text(text),
            "regions": [{"kind": r.kind, "label": r.label, "start": r.start, "end": r.end} for r in regions],
            "fulltext_source": fulltext_source,
            "fulltext_failed": [] if xml else failed,
            "supplement_bundle": enr.bundle_summary,
            "supplements": enr.supplement_meta,
            "figures": enr.figure_meta,
            "figure_gate": enr.gate,
            "n_chars_supplements": sum(len(t) for _, t in enr.supplements),
            "n_chars_figures": sum(len(t) for _, t in enr.figures),
            "pubtator_hints": hints, "triage": triage,
        })
    # Data before index: the rows land in the snapshot before the ledger events
    # that point at them. Written the other way round, a run killed between
    # the two leaves the ledger recording texts no snapshot holds, and the
    # next fetch, seeing nothing changed, never records them again.
    n = jsonl.write(snap / "papers.jsonl", rows)
    for r in rows:
        prev = ledger.state(r["pmid"] or "")
        # A paper whose full text failed to arrive was not fetched; recording
        # its abstract as its text would make it look closed access.
        # A new event also when what the text is changes without the text: a
        # correction to how a text is classified must reach the release.
        changed = any(prev.get(k) != r[k] for k in ("text_sha256", "abstract_only", "has_abstract"))
        if r["pmid"] and changed and not r["fulltext_failed"]:
            ledger.record(identity=r["pmid"], stage="fetched", snapshot=snap.name,
                          text_sha256=r["text_sha256"], n_chars=r["n_chars"],
                          abstract_only=r["abstract_only"], has_abstract=r["has_abstract"],
                          fulltext_source=r.get("fulltext_source"),
                          bundle_status=(r.get("supplement_bundle") or {}).get("status"),
                          n_supplements=len([x for x in (r.get("supplements") or []) if x.get("sheets")]),
                          n_figures=len([x for x in (r.get("figures") or []) if x.get("transcribed")]))
    n_failed = sum(1 for r in rows if r["fulltext_failed"])
    if n_failed:
        log.warning("%d full texts failed to arrive; those papers are left for a later fetch", n_failed)
    log.info("ledger: %d events appended to %s", ledger.appended, ledger.path)
    manifest = {
        "fetched_at": dt.datetime.now(dt.UTC).isoformat(),
        "date_from": a.date_from, "date_to": a.date_to, "limit": a.limit, "oa_only": a.oa_only,
        "europepmc_query": st.europepmc_query, "pubtator_queries": st.pubtator_queries,
        "papers": n, "full_text": n_full, "abstract_only": n - n_full - n_failed, "full_text_failed": n_failed,
        "triage_keep": sum(1 for r in rows if r["triage"]["keep"]), "triage_keep_before_limit": n_keep_all,
        "candidates_triaged": n_triaged,
        "body_scan_requested": n_body_requested, "body_scan_resolved": n_body_resolved,
        "body_scan_with_body": n_body_with_body,
        "body_scan_promoted": n_body_promoted,
        "supplement_scan_requested": n_sup_scan, "supplement_scan_resolved": len(supplement_read),
        "supplement_scan_promoted": n_sup_promoted,
        "fulltext_query": st.fulltext_query if not a.skip_fulltext and not asked_for else "",
        "fulltext_hits": len(fulltext), "fulltext_only": n_fulltext_only,
        "passages_answers": dict(sorted(n_answers.items())), "extract_last": n_last,
        **({"named_pmids": asked_for} if asked_for else {}),
        "already_read": n_already_read,
        "candidates_cut_by_limit": max(0, n_triaged - a.limit) if a.limit else 0,
        "candidates_before_filters": n_candidates_before_filters,
        "europepmc_hits_without_pmid": n_no_pmid,
        # Requested against resolved: the fallback fills in metadata for every
        # miss, so a lookup that quietly resolves almost nothing is visible only
        # here. A drop in the ratio is the first sign of a break.
        "pmid_lookup_requested": n_lookup_requested,
        "pmid_lookup_resolved": n_lookup_resolved,
        **clinvar_counts,
        "clinvar_terms": list(st.clinvar_terms) if not a.skip_clinvar else [],
        "clinvar_out_of_window": n_clinvar_out_of_window,
        "clinvar_undated": n_clinvar_undated,
        "pubtator_export_requested": n_pubtator_requested,
        "pubtator_export_resolved": len(annots),
        # Anything that changes the assembled text changes the resume key, so
        # the manifest is where a reader finds out why papers were re-extracted.
        "text_affecting": st.text_affecting(),
        "ledger_events": ledger.appended,
        "discovery_slices": len(todo) + len(sealed),
        "discovery_slices_sealed": len(sealed),
        "supplement_files_parsed": n_sup_files,
        "supplement_bundles_by_source": dict(sorted(Counter(
            (r.get("supplement_bundle") or {}).get("source") or "europepmc" for r in rows
            if (r.get("supplement_bundle") or {}).get("status") == 200
            and not (r.get("supplement_bundle") or {}).get("skip_reason")).items())),
        "figures_transcribed": n_fig_read,
        "figure_vision_calls": vision_usage["calls"],
        "figure_vision_tokens": {"input": vision_usage["input"], "output": vision_usage["output"]},
        "figure_cache_hits": fig_cache.hits if fig_cache else 0,
        "claude_spend_usd": round(meter.spent, 4),
        "budget_usd": a.budget_usd,
        "triage_deferred_by_budget": n_triage_deferred,
        "affiliations": aff_counts,
        "network_requests": client.network_requests, "cache_hits": client.cache_hits,
        "rate_limiter_slept_s": round(client.limiter.slept_total, 1),
    }
    # One document per snapshot directory, so JSON rather than JSONL: JSONL is
    # for records that accumulate, and `jq -s . data/raw/*/manifest.json` gives
    # the cross-run table anyway. Schema-checked like everything else, and
    # indented because this is the one artefact a person reads in a diff.
    manifest["snapshot"] = snap.name
    schemas.write_document(snap / "manifest.json", manifest)
    client.close()
    print(json.dumps(manifest, indent=2))
    return 0


# ---------------------------------------------------------------- extract

def _full_text(client: PoliteClient, pmcid: str, email: str) -> tuple[bytes | None, str | None, list[str]]:
    """JATS XML from Europe PMC, else NCBI, with where it came from and which
    sources kept failing. A failure is not an absence: a source that could not
    answer says nothing about whether the article is open."""
    # Either source's answer already on disk first. Without this, a paper whose
    # text came from NCBI because Europe PMC kept failing asked Europe PMC again
    # on every fetch, five attempts with backoff each time: on 2026-12-14 that
    # made a 70-paper window run past two hours.
    # An NCBI answer with no <body> is a publisher's front matter, which the body
    # scan caches too: it does not stand in for a text Europe PMC may still serve.
    for name, peek in (("europepmc", lambda: europepmc.full_text_xml(client, pmcid, cached_only=True)),
                       ("ncbi", lambda: ncbi.pmc_full_text_xml(client, pmcid, email, cached_only=True))):
        xml = peek()
        if xml and (name == "europepmc" or re.search(rb"<body[\s/>]", xml)):
            return xml, name, []
    failed = []
    for name, get in (("europepmc", lambda: europepmc.full_text_xml(client, pmcid)),
                      ("ncbi", lambda: ncbi.pmc_full_text_xml(client, pmcid, email))):
        try:
            xml = get()
        except TooManyFailures as e:
            log.warning("%s full text for %s kept failing (%s)", name, pmcid, e)
            failed.append(name)
            continue
        if xml:
            return xml, name, failed
    return None, None, failed


def _paper_inputs(snap: Path, *, include_all: bool = False) -> list[PaperInput]:
    """A snapshot's papers as extraction inputs: those triage kept, or with
    `include_all` every paper whose text arrived. The ones triage doubts come
    last, so a budget or a limit is spent on the likely ones first."""
    rows = sorted(jsonl.read(snap / "papers.jsonl"), key=lambda r: bool((r.get("triage") or {}).get("extract_last")))
    return [
        PaperInput(pmid=r["pmid"], pmcid=r.get("pmcid"), title=r.get("title", ""), text=r["text"],
                   abstract_only=r["abstract_only"], pubtator_hints=r.get("pubtator_hints", []),
                   journal=r.get("journal"), pub_date=r.get("first_pub_date"),
                   regions=[TextRegion(**d) for d in r.get("regions", [])])
        for r in rows
        if not r.get("fulltext_failed")
        and (include_all or r.get("triage", {}).get("keep", True))
    ]


def _close_if_over_budget(batch: Batch, meter: SpendMeter, budget_usd: float | None) -> None:
    """Past the budget, stop calling Claude but keep replaying what is paid for.

    Stopping the loop instead would leave the answers a batch has just
    collected, and paid for, unprocessed until the next run.
    """
    if batch.closed or not meter.over_budget():
        return
    batch.closed = True
    log.warning("budget of $%.2f reached%s; from here only answers already paid for are processed",
                budget_usd, f" (no price for {', '.join(sorted(meter.unpriced))})" if meter.unpriced else "")


def cmd_extract(a: argparse.Namespace) -> int:
    from pydantic import ValidationError as PydanticValidationError

    from col4a1a2.extract.client import (
        ExtractionRefused,
        ExtractionTruncated,
        count_tokens,
        extract_paper,
    )
    from col4a1a2.extract.prompt import PROMPT_VERSION
    from col4a1a2.extract.verify import ground

    if not require_api_key():
        return 2
    st: Settings = a.settings
    ledger = Ledger(st.curated_dir / "ledger.jsonl")
    # argparse defaults are None so config can win; the CLI flag still beats it.
    model = a.model or st.extract_model
    effort = a.effort or st.extract_effort
    # The ledger holds one extraction state per paper, so only the configured
    # model writes to it. A comparison run with `--model X` writes its rows to
    # the snapshot beside the current ones and leaves the ledger alone.
    is_current = model == st.extract_model
    archive = ResponseArchive(st.responses_dir)
    snap = snapshot_dir(a.snapshot, st)
    papers = _paper_inputs(snap, include_all=a.all)
    # Named papers only, for piloting a prompt or schema change against papers
    # whose previous answers and challenge verdicts are known.
    papers = select_pmids(papers, a.pmid, key=lambda p: p.pmid)
    client = make_anthropic(st)
    out_path = st.extractions
    # Resume on (prompt version, text hash), so a paper whose text has grown --
    # supplements or figure transcriptions appended -- is extracted again rather
    # than skipped.
    # Rows recording a failure are a log, not a result: including them would mark
    # a transiently refused paper done forever.
    # The requested model is part of the key, so `--model X` extracts alongside
    # the configured model's rows instead of finding them and skipping.
    done = {(r["pmid"], r["text_sha256"]) for r in jsonl.read(out_path)
            if rows_mod.is_current_extraction(r, model)}
    # Resume across snapshots, not just within one, so a paper extracted in
    # last month's snapshot is not re-extracted in this month's at full price,
    # and a large backlog can be split into affordable runs. The ledger is the cross-snapshot index, and it tracks
    # the configured model only (see `is_current` above); `needs_extraction`
    # is the single statement of the rule.
    if a.no_llm_cache:
        done = set()
    texts = {p.pmid: p.text for p in papers}
    regions_by_pmid = {p.pmid: p.regions for p in papers}

    if a.count_only:
        total = 0
        for p in papers[: a.limit] if a.limit else papers:
            n = count_tokens(client, p, model=model)
            total += n
            print(f"{p.pmid}\t{'abstract' if p.abstract_only else 'fulltext'}\t{n} tokens")
        print(f"TOTAL\t{len(papers)} papers\t{total} input tokens\tmean {total // max(1, len(papers))}")
        return 0

    meter = SpendMeter(st.price_for, archive, a.budget_usd)
    batch = Batch(st.batches_dir)
    # What became of each paper this run: "ok", "skipped", "failed" or
    # "deferred". A paper settled in one pass is not processed again in the
    # next, which would append a second failure row and count a second attempt.
    fate: dict[str, str] = {}
    # Settled before the limit is applied, so `--limit N` is the next N papers
    # that need a call: sliced first, a second run would pick the same N,
    # find them done and do nothing.
    for p in papers:
        text_hash = sha256_text(p.text)
        if (p.pmid, text_hash) in done:
            fate[p.pmid] = "skipped"
        elif is_current and not a.no_llm_cache \
                and not ledger.needs_extraction(p.pmid, text_hash, PROMPT_VERSION, model):
            # Not needed either because the ledger has the extraction or
            # because the paper has failed too often to be tried again; the
            # second is not "done" and is counted apart.
            fate[p.pmid] = "skipped" if ledger.is_extracted(p.pmid, text_hash, PROMPT_VERSION, model) else "wedged"
        if p.pmid in fate:
            log.info("skip %s (%s)", p.pmid, "failed too often on this text; not retried" if fate[p.pmid] == "wedged"
                     else f"already extracted at {PROMPT_VERSION} on identical text")
    todo = [p for p in papers if p.pmid not in fate]
    beyond = len(todo[a.limit:]) if a.limit else 0
    if a.limit:
        todo = todo[: a.limit]

    # Each pass runs the whole loop; with a batch, calls the archive cannot
    # answer are deferred, sent together at half price, and answered from the
    # archive on the next pass (`extract/batch.py`).
    def one_pass() -> None:
        for p in todo:
            if fate.get(p.pmid, "deferred") != "deferred":
                continue
            text_hash = sha256_text(p.text)
            _close_if_over_budget(batch, meter, a.budget_usd)
            log.info("extracting %s (%s)", p.pmid, "abstract" if p.abstract_only else "full text")
            try:
                with meter.metered():
                    res = extract_paper(client, p, model=model, effort=effort, text_sha256=text_hash,
                                        archive=archive, refresh=a.no_llm_cache)
            except Deferred:
                fate[p.pmid] = "deferred"
                continue
            except (ExtractionRefused, ExtractionTruncated, PydanticValidationError) as e:
                # One unusable paper must not abort the batch; record why and move on.
                log.warning("%s: %s", p.pmid, e)
                jsonl.append(out_path, {"pmid": p.pmid, "pmcid": p.pmcid, "snapshot": snap.name,
                                        "prompt_version": PROMPT_VERSION,
                                        "requested_model": model, "effort": effort,
                                        "written_at": dt.datetime.now(dt.UTC).isoformat(),
                                        "text_sha256": text_hash, "error": type(e).__name__,
                                        "detail": str(e)})
                fate[p.pmid] = "failed"
                if not is_current:
                    continue
                ledger.record(identity=p.pmid, stage="fetched", snapshot=snap.name,
                              text_sha256=text_hash, prompt_version=PROMPT_VERSION,
                              last_error=type(e).__name__,
                              requested_model=model,
                              attempts=ledger.failures(p.pmid, text_hash, PROMPT_VERSION, model) + 1)
                continue
            rep = ground(res.extraction, texts[p.pmid], regions_by_pmid.get(p.pmid, []))
            reply = res.reply
            row = {
                "pmid": p.pmid, "pmcid": p.pmcid, **reply.provenance(), "snapshot": snap.name,
                "prompt_version": res.prompt_version,
                "text_sha256": text_hash,
                "schema_version": res.schema_version, "stop_reason": reply.stop_reason,
                "usage": reply.usage_row(),
                "grounding": _grounding_row(rep),
                "extraction": json.loads(res.raw_json),
            }
            # Data before index: the result row lands before the ledger event, so
            # a crash between them leaves an unindexed result (harmless, reported
            # by `check`) and never an index entry pointing at nothing.
            jsonl.append(out_path, row)
            ex = res.extraction
            fate[p.pmid] = "ok"
            if is_current:
                ledger.record(identity=p.pmid, stage="extracted", snapshot=snap.name,
                              text_sha256=text_hash, prompt_version=res.prompt_version,
                              requested_model=reply.requested_model,
                              n_variants=len(ex.variants), n_grounded=rep.grounded_quotes,
                              n_ungrounded=len(rep.ungrounded), needs_review=rep.needs_review,
                              n_figure_sourced=len(rep.figure_sourced),
                              last_error=None, attempts=0)
            print(f"{p.pmid}: {ex.paper_type.value}, variants={len(ex.variants)}, "
                  f"quotes grounded {rep.grounded_quotes}/{rep.total_quotes}, "
                  f"tokens in={reply.usage['input']} out={reply.usage['output']} "
                  f"cache_read={reply.usage['cache_read']}"
                  + ("  [REVIEW]" if rep.needs_review else ""))

    passes(batch, client, archive, meter, one_pass)
    n = Counter(fate.values())
    # Every paper considered is in exactly one of these, so they sum to the total.
    left = n["deferred"] + beyond
    print(f"\n{len(papers)} papers: {n['ok']} extracted, {n['skipped']} already done, {n['failed']} failed"
          f"{f', {n_wedged} failed too often and not retried' if (n_wedged := n['wedged']) else ''}"
          f"{f', {left} left for a later run' if left else ''}, "
          f"${meter.spent:.2f} spent")
    if ledger.appended:
        log.info("ledger: %d events appended", ledger.appended)
    return 0


def _grounding_row(rep) -> dict:
    return {"total": rep.total_quotes, "grounded": rep.grounded_quotes,
            "ungrounded": rep.ungrounded,
            "region_counts": rep.region_counts,
            "quote_regions": rep.quote_regions,
            "figure_sourced": rep.figure_sourced,
            "model_transcribed_only": rep.model_transcribed_only,
            "needs_review": rep.needs_review}


# ---------------------------------------------------------------- challenge

def cmd_challenge(a: argparse.Namespace) -> int:
    """Adversarially review extracted records, and verify the reviewer's output."""
    import anthropic  # noqa: F401  (imported for its exceptions via make_anthropic)

    from col4a1a2.extract.challenge import ChallengeCache, ChallengeFailed, challenge_paper, check

    if not require_api_key():
        return 2
    st: Settings = a.settings
    snap = snapshot_dir(a.snapshot, st)
    papers = {r["pmid"]: r for r in jsonl.read(snap / "papers.jsonl")}
    rows = rows_mod.latest_extractions(st.extractions, st.extract_model, snapshot=snap.name)
    rows = select_pmids(rows, a.pmid)
    # Every extracted paper, including those with no records: a zero-record
    # extraction is either an empty paper or a total miss, and only
    # missed_variants distinguishes them.
    rows = [r for r in rows if r["pmid"] in papers]

    cache = ChallengeCache(st.curated_dir / "challenges.jsonl")
    client = make_anthropic(st)
    ledger = Ledger(st.curated_dir / "ledger.jsonl")
    archive = ResponseArchive(st.responses_dir)
    # The reviewer runs on the extraction model, and reviews only current rows.
    model = st.extract_model
    meter = SpendMeter(st.price_for, archive, a.budget_usd)
    batch = Batch(st.batches_dir)
    fate: dict[str, str] = {}  # as in `cmd_extract`: a paper settled in one pass stays settled
    # Settled before the limit is applied, as in `cmd_extract`, so `--limit N`
    # is the next N papers that need a review.
    for r in rows:
        pmid = r["pmid"]
        # The reviewer grounds against the text the records were extracted
        # from. If the paper's text has grown since, the records are stale:
        # re-extract first, then challenge what that produces.
        if papers[pmid].get("text_sha256") != r["text_sha256"]:
            log.warning("skip %s: text changed since extraction; re-extract before challenging", pmid)
            fate[pmid] = "stale"
            continue
        cached = cache.get(r["text_sha256"], rows_mod.records_digest_for(r), model, refresh=a.no_llm_cache)
        if cached is not None:
            log.info("skip %s (challenged at %s on identical text and records)", pmid,
                     cached.get("challenge_prompt_version"))
            fate[pmid] = "skipped"
    todo = [r for r in rows if r["pmid"] not in fate]
    beyond = len(todo[a.limit:]) if a.limit else 0
    if a.limit:
        todo = todo[: a.limit]

    def one_pass() -> None:
        for r in todo:
            pmid = r["pmid"]
            if fate.get(pmid, "deferred") != "deferred":
                continue
            text = papers[pmid]["text"]
            recs = rows_mod.review_records(r)
            digest = records_digest(recs)
            _close_if_over_budget(batch, meter, a.budget_usd)
            log.info("challenging %s (%d records)", pmid, len(recs))
            try:
                with meter.metered():
                    ch, reply = challenge_paper(client, pmid=pmid, source_text=text, records=recs,
                                                model=model, effort=a.effort,
                                                archive=archive, refresh=a.no_llm_cache)
            except Deferred:
                fate[pmid] = "deferred"
                continue
            except (ChallengeFailed, Exception) as e:  # noqa: BLE001  (fails closed: never "nothing to refute")
                log.warning("%s: challenge failed (%s: %s)", pmid, type(e).__name__, e)
                fate[pmid] = "failed"
                continue
            rep = check(ch, recs, text)
            # Data before index, as in `cmd_extract`.
            cache.put(pmid=pmid, text_sha256=r["text_sha256"], records_digest=digest,
                      challenge=ch, report=rep, usage=reply.usage_row(), provenance=reply.provenance())
            ledger.record(identity=pmid, stage="challenged", snapshot=snap.name,
                          challenge={k: rep.as_dict()[k] for k in
                                     ("n_records", "n_upheld", "n_disputed", "n_unverifiable",
                                      "n_fabricated", "n_not_carrier", "incomplete")})
            fate[pmid] = "ok"
            flags = []
            if rep.incomplete:
                flags.append("INCOMPLETE")
            if rep.fabricated:
                flags.append(f"{len(rep.fabricated)} FABRICATED")
            if rep.not_carrier:
                flags.append(f"{len(rep.not_carrier)} NOT A CARRIER")
            print(f"{pmid}: {len(recs)} records -> upheld={len(rep.upheld)} disputed={len(rep.disputed)} "
                  f"unverifiable={len(rep.unverifiable)} missed={len(rep.missed_grounded)}"
                  f"{'  ' + ' '.join(flags) if flags else ''}  [{reply.effort}]")

    passes(batch, client, archive, meter, one_pass)
    n = Counter(fate.values())
    # Every paper considered is in exactly one of these, so they sum to the total.
    left = n["deferred"] + beyond
    print(f"\n{len(rows)} papers: {n['ok']} challenged, {n['skipped']} already done, {n['failed']} failed"
          f"{f', {n_stale} with text changed since extraction' if (n_stale := n['stale']) else ''}"
          f"{f', {left} left for a later run' if left else ''}, "
          f"${meter.spent:.2f} spent")
    return 0


# ---------------------------------------------------------------- ledger

def cmd_affiliations(a: argparse.Namespace) -> int:
    """Backfill first-author countries for ledger PMIDs from the snapshots, offline."""
    from col4a1a2 import affiliations
    from col4a1a2.ledger import fold_rows

    st: Settings = a.settings
    pmids = {r["pmid"] for r in fold_rows(jsonl.read_tolerant(st.curated_dir / "ledger.jsonl", what="ledger")).values()
             if r.get("pmid")}
    found = affiliations.snapshot_papers(st.snapshot_root, pmids)
    counts = affiliations.record(affiliations.AffiliationLog(st.affiliations),
                                 ((p, *found[p]) for p in sorted(found)), what="papers affiliations")
    counts["ledger_pmids"] = len(pmids)
    counts["not_in_a_snapshot"] = len(pmids - set(found))
    print(json.dumps(counts, indent=2))
    return 0


def cmd_ledger(a: argparse.Namespace) -> int:
    """Report the denominator: everything we have ever considered."""
    st: Settings = a.settings
    ledger = Ledger(st.curated_dir / "ledger.jsonl")
    if not ledger.rows:
        print(f"no ledger yet at {ledger.path}")
        return 0
    s = ledger.summary()
    print(f"{s['identities']} candidates over {s['events']} events  ({ledger.path})")
    print(f"  kept by the gate: {s['kept_by_gate']}   with records: {s['with_records']}"
          f"   needing review: {s['needs_review']}   wedged: {s['wedged']}")
    print(f"  kept but not extracted: {s['kept_not_extracted']}"
          "   (the gate wanted these and no extraction exists at their current text)")
    print("  by stage:       " + ", ".join(f"{k}={v}" for k, v in sorted(s["by_stage"].items())))
    print("  by disposition: " + ", ".join(f"{k}={v}" for k, v in sorted(s["by_disposition"].items())))
    if a.tsv:
        cols = ["identity", "identity_kind", "pmid", "stage", "dropped_at",
                "is_open_access", "has_pmcid", "n_variants", "needs_review", "attempts",
                "last_error", "first_pub_date", "journal", "title"]
        rows = sorted(ledger.fold().values(), key=lambda x: (x.get("stage") or "", x.get("identity")))
        # needs_review as the count above reads it (`ledger.needs_review`), not the stored flag.
        jsonl.write_table(Path(a.tsv), cols, delimiter="\t", rows=(
            {**r, "needs_review": needs_review(r), "title": str(r.get("title") or "")[:160]} for r in rows))
        print(f"  wrote {a.tsv}")
    return 0


def cmd_status(a: argparse.Namespace) -> int:
    """The database at a glance, as tables."""
    from col4a1a2 import status

    ts = status.tables(a.settings)
    if a.json:
        print(json.dumps({k: [dict(zip(head, r)) for r in rows] for k, (head, rows) in ts.items()}, indent=2))
        return 0
    print(status.render(ts))
    return 0


def cmd_spend(a: argparse.Namespace) -> int:
    """Total Claude's cost over the response archive and the older table rows."""
    from col4a1a2.extract.spend import tally

    st: Settings = a.settings
    t = tally(st.responses_dir, st.curated_dir, st.price_for)
    if a.json:
        print(json.dumps(t, indent=2))
        return 0
    print(f"{'source':8} {'site':10} {'model':18} {'calls':>6} {'input':>11} {'output':>10} "
          f"{'cache read':>11} {'cache write':>11} {'USD':>9}")
    for r in t["rows"]:
        print(f"{r['source']:8} {r['site']:10} {r['model']:18} {r['calls']:>6} {r['input']:>11,} "
              f"{r['output']:>10,} {r['cache_read']:>11,} {r['cache_write']:>11,} {r['usd']:>9.2f}")
    # Rows hold only the call that produced them, so before the archive began
    # retries, errors and dev measurements are missing: a lower bound. Checked
    # against the Console for 2026-11-03 to 11-05, the archive matched to the cent.
    print(f"total at least ${t['total_usd']:.2f}: the archive's ${t['total_usd'] - t['estimated_usd']:.2f} is "
          f"exact, and the ${t['estimated_usd']:.2f} before it began ({t['archive_starts'] or 'no archive yet'}) "
          "is a lower bound from table rows, which miss retries, errors and dev calls")
    if t["unpriced"]:
        print(f"no price configured for {', '.join(t['unpriced'])}; their calls are not in the total")
    return 0


# ---------------------------------------------------------------- show

def cmd_publish(a: argparse.Namespace) -> int:
    """Build the release from tracked files: evidence and literature tables, datapackage, site."""
    from col4a1a2 import publish

    rel = publish.gather(a.settings, include_all=a.all)
    out = Path(a.out) if a.out else REPO / "_site"
    for path in publish.write(rel, out):
        print(f"  wrote {path}")
    print(f"{len(rel.evidence)} evidence rows ({'all' if rel.include_all else 'complete or partial'} of "
          f"{rel.n_extracted} extracted), {len(rel.literature)} papers considered, version {__version__}, "
          f"data as of {rel.data_as_of}")
    return 0


def cmd_normalize(a: argparse.Namespace) -> int:
    """Ask Ensembl VEP for one canonical key per variant; append the answers."""
    from col4a1a2 import normalize
    from col4a1a2.sources import ensembl

    st: Settings = a.settings
    papers = [rows_mod.variants(r)
              for r in rows_mod.latest_extractions(st.extractions, st.extract_model)]
    records = [v for variants in papers for v in variants]
    stored = normalize.load_answers(st.normalized)
    # A refresh starts from no answers, so every query a record needs is asked afresh.
    answers = {} if a.refresh else dict(stored)
    print(f"{len(records)} records ({sum(1 for v in records if not normalize.queries_for(v))} have nothing to ask)")
    client = make_client(st)
    release: list[int | None] = []

    def ask_one(q: dict) -> dict | None:
        if not release:
            release.append(ensembl.release(client))
        row = normalize.ask(client, q, release[0], ttl=0 if a.refresh else None)
        if row is not None:
            jsonl.append(st.normalized, row)
        return row

    asked, got = normalize.normalize_papers(papers, answers, ask_one)
    if asked:
        print(f"Ensembl release {release[0]}: answered {got} of {asked} "
              f"({client.network_requests} requests, {client.cache_hits} from cache)")
        if got < asked * 0.5:
            log.warning("Ensembl answered only %d of %d queries; check the service before trusting the table",
                        got, asked)
    else:
        print("nothing to ask: every record's queries are answered")
    answers = normalize.load_answers(st.normalized)
    linked = [normalize.link(v, answers, build)
              for variants in papers for build in [normalize.paper_build(variants, answers)] for v in variants]
    levels: dict[str, int] = {}
    flags: dict[str, int] = {}
    for n in linked:
        levels[n["key_level"]] = levels.get(n["key_level"], 0) + 1
        for f in filter(None, n["normalization_flags"].split(", ")):
            flags[f] = flags.get(f, 0) + 1
    keys = {n["variant_key"] for n in linked if n["variant_key"]}
    print("key level: " + ", ".join(f"{k}={v}" for k, v in sorted(levels.items())))
    print(f"distinct variant keys: {len(keys)}")
    print("flags: " + (", ".join(f"{k}={v}" for k, v in sorted(flags.items())) or "none"))
    # Coordinates the parser does not read, counted so that a new spelling is seen rather than lost.
    unparsed = normalize.unparsed_coordinates(records)
    unkeyed = [v for v, n in zip(records, linked) if not n["variant_key"] and any(v is u for u in unparsed)]
    print(f"coordinates no query covers: {len(unparsed)} ({len(unkeyed)} with no key from anything else)")
    if unkeyed:
        log.warning("%d records write coordinates that no query covers and have no other key, e.g. %r",
                    len(unkeyed), unkeyed[0].get("variant_as_written"))
    return 0


def cmd_clinvar(a: argparse.Namespace) -> int:
    """Fetch ClinVar's weekly bulk file once per release; append what changed for our genes."""
    from col4a1a2 import clinvar as cv
    from col4a1a2 import publish
    from col4a1a2.normalize import REFERENCE
    from col4a1a2.sources import clinvar as src

    st: Settings = a.settings
    if a.release:
        # A release already on disk, read again without asking NCBI: after a change to how the file is read.
        path, release, fetched = st.clinvar_bulk_dir / a.release / "variant_summary.txt.gz", a.release, False
        if not path.is_file():
            log.error("no ClinVar file for release %s at %s", a.release, path)
            return 1
    else:
        client = make_client(st)
        path, release, fetched = src.fetch_variant_summary(client, st.clinvar_bulk_dir)
        src.fetch_companions(client, path.parent, release)
    old = jsonl.read(st.clinvar) if st.clinvar.exists() else []
    newest = max((r["clinvar_release"] for r in old), default="")
    if newest > release:
        log.error("clinvar.jsonl already holds release %s, newer than %s; nothing appended", newest, release)
        return 1
    rows, n_read = src.gene_rows(path, tuple(sorted(REFERENCE)), release)
    by_gene = {g: n for g, n in sorted(Counter(r["gene"] for r in rows).items())}
    # Every gene asked for, so a gene that vanished from the file counts as 0 rather than going unseen.
    if n_read < src.MIN_ROWS_READ or min(by_gene.get(g, 0) for g in REFERENCE) < src.MIN_ROWS_PER_GENE:
        # The file has ~9 million rows and our genes thousands: far fewer means a truncated or changed file.
        log.error("ClinVar %s: %d rows read, %s for our genes; too few to trust, nothing appended",
                  release, n_read, by_gene)
        return 1
    companions = src.companion_dates(path.parent)
    if stale := src.stale_companions(path.parent, release):
        # Read together they would file one week's citations under another week's release.
        log.error("ClinVar's %s, and its summary %s: not one release, nothing appended; run again when NCBI has "
                  "written them all", ", ".join(f"{n} is dated {d}" for n, d in stale.items()), release)
        return 1
    companion_rows: dict[str, int] = {}
    n_submitted = n_cited = None
    if len(companions) == len(src.COMPANIONS):
        ids = {r["variation_id"] for r in rows}
        cited, companion_rows[src.CITATIONS] = src.citations(path.parent / src.CITATIONS, ids)
        submitted, companion_rows[src.SUBMISSIONS] = src.submissions(path.parent / src.SUBMISSIONS, ids)
        n_submitted, n_cited = len(submitted), len(cited)
        if (min(companion_rows.values()) < src.MIN_ROWS_READ or n_submitted < len(ids) * src.MIN_SUBMITTED_SHARE
                or n_cited < len(ids) * src.MIN_CITED_SHARE):
            log.error("ClinVar %s: %s rows read, submissions for %d and citations for %d of %d variations; too few to "
                      "trust, nothing appended", release, companion_rows, n_submitted, n_cited, len(ids))
            return 1
        for r in rows:
            r["citations"] = cited.get(r["variation_id"], [])
            r["submissions"] = submitted.get(r["variation_id"], [])
    elif any(r.get("submissions") is not None for r in old):
        # Appending rows without them would read as ClinVar having withdrawn every one.
        log.error("release %s has no %s on disk, and clinvar.jsonl already holds them; nothing appended",
                  release, " or ".join(n for n in src.COMPANIONS if n not in companions))
        return 1
    manifest = path.parent / "clinvar_manifest.json"
    # The diff always runs: a row an earlier run of this release appended folds as unchanged, so a run killed
    # part-way through its appends is finished by the next. The counts are the release's against the ones
    # before it, so they read the same whichever run appended the rows.
    appended, _ = cv.diff(old, rows, release)
    _, counts = cv.diff([r for r in old if r["clinvar_release"] < release], rows, release)
    if newest == release and manifest.is_file():
        earlier = json.loads(manifest.read_text())
        schemas.validate(manifest, earlier)
        fetched = fetched or bool(earlier.get("fetched"))
    for r in appended:
        jsonl.append(st.clinvar, r)
    # Requested against resolved: every variants-table row, held back or not.
    rel = publish.gather(st, include_all=True)
    cv.annotate(rel.variants, old + appended)
    matched = dict(sorted(Counter(v["clinvar"]["match"] for v in rel.variants if v["clinvar"]).items()))
    schemas.write_document(manifest, {
        "clinvar_release": release, "url": src.VARIANT_SUMMARY, "fetched": fetched, "bytes": path.stat().st_size,
        "rows_read": n_read, "gene_rows": by_gene, "companions": companions,
        "companion_rows": companion_rows, "n_submitted": n_submitted, "n_cited": n_cited,
        "appended": counts, "variants_requested": len(rel.variants),
        "variants_matched": matched, "written_at": dt.datetime.now(dt.UTC).isoformat()})
    print(f"ClinVar {release}: {n_read:,} rows read, {len(rows):,} for our genes ({by_gene})")
    print("appended: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    print(f"variants table: {sum(matched.values())} of {len(rel.variants)} rows matched ({matched})")
    if len(rel.variants) >= src.MATCH_CHECK_MIN and sum(matched.values()) < len(rel.variants) * src.MIN_MATCHED_SHARE:
        log.warning("fewer than a fifth of our variants matched ClinVar; check the join before trusting it")
    return 0


def cmd_retractions(a: argparse.Namespace) -> int:
    """Ask Europe PMC whether any paper with extraction records is retracted; append what is new or changed."""
    from col4a1a2 import withdrawn

    st: Settings = a.settings
    pmids = sorted({r["pmid"] for r in rows_mod.latest_extractions(st.extractions, st.extract_model)},
                   key=lambda p: (len(p), p))
    path = st.curated_dir / withdrawn.RETRACTIONS
    old = jsonl.read(path) if path.exists() else []
    client = make_client(st)
    # An hour, not the search default of a week: run before a release, this must ask again, yet a run killed
    # part-way still replays the chunks it already has.
    found = europepmc.lookup_pmids(client, pmids, ttl=3600)
    appended = withdrawn.changes(old, pmids, found)
    for r in appended:
        jsonl.append(path, r)
    now = withdrawn.fold(old + appended)
    counts = Counter(now[p]["status"] for p in pmids)
    # Data before index: the rows, then the manifest that dates them.
    schemas.write_document(st.curated_dir / withdrawn.MANIFEST, {
        "requested": len(pmids), "resolved": len(found), "statuses": dict(sorted(counts.items())),
        "appended": len(appended), "network_requests": client.network_requests, "cache_hits": client.cache_hits,
        "written_at": dt.datetime.now(dt.UTC).isoformat()})
    print(f"Europe PMC: {len(found)} of {len(pmids)} papers extracted resolved "
          f"({client.network_requests} requests, {client.cache_hits} from cache)")
    print("status: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) + f"; {len(appended)} rows appended")
    for p in pmids:
        if now[p]["status"] in (withdrawn.RETRACTED, "concern"):
            print(f"  {now[p]['status']:9} PMID {p}: {'; '.join(now[p]['corrections']) or ', '.join(now[p]['pub_types'])}")
    if pmids and len(found) < len(pmids) * europepmc.MIN_RESOLUTION:
        log.warning("Europe PMC resolved only %d of %d PMIDs; check the lookup before trusting the statuses",
                    len(found), len(pmids))
    return 0


def cmd_licenses(a: argparse.Namespace) -> int:
    """Ask Europe PMC what license each paper with extraction records is under; append what is new or changed."""
    from col4a1a2 import licenses

    st: Settings = a.settings
    pmids = sorted({r["pmid"] for r in rows_mod.latest_extractions(st.extractions, st.extract_model)},
                   key=lambda p: (len(p), p))
    path = st.curated_dir / licenses.LICENSES
    old = jsonl.read(path) if path.exists() else []
    client = make_client(st)
    found = europepmc.lookup_pmids(client, pmids, ttl=3600)
    appended = licenses.changes(old, pmids, found)
    for r in appended:
        jsonl.append(path, r)
    now = licenses.fold(old + appended)
    counts = Counter(now[p]["license"] or ("none recorded" if now[p]["resolved"] else "unresolved") for p in pmids)
    # Data before index: the rows, then the manifest.
    schemas.write_document(st.curated_dir / licenses.MANIFEST, {
        "requested": len(pmids), "resolved": len(found), "licenses": dict(sorted(counts.items())),
        "appended": len(appended), "network_requests": client.network_requests, "cache_hits": client.cache_hits,
        "written_at": dt.datetime.now(dt.UTC).isoformat()})
    print(f"Europe PMC: {len(found)} of {len(pmids)} papers extracted resolved "
          f"({client.network_requests} requests, {client.cache_hits} from cache)")
    print("license: " + ", ".join(f"{k} {v}" for k, v in counts.most_common()) + f"; {len(appended)} rows appended")
    if pmids and len(found) < len(pmids) * europepmc.MIN_RESOLUTION:
        log.warning("Europe PMC resolved only %d of %d PMIDs; check the lookup before trusting the licenses",
                    len(found), len(pmids))
    return 0


def cmd_check(a: argparse.Namespace) -> int:
    from col4a1a2 import check

    return check.run(a.settings, repo=REPO, as_json=a.json)


def cmd_show(a: argparse.Namespace) -> int:
    snap = snapshot_dir(a.snapshot, a.settings)
    rows = rows_mod.latest_extractions(a.settings.extractions, a.settings.extract_model, snapshot=snap.name)
    rows = select_pmids(rows, a.pmid)
    for r in rows:
        ex = r["extraction"]
        g = r["grounding"]
        prov = ", ".join(f"{k}={v}" for k, v in sorted((g.get("region_counts") or {}).items()))
        figs = len(g.get("figure_sourced") or [])
        print(f"\n=== PMID {r['pmid']} ({ex['paper_type']}; prompt {r['prompt_version']}) "
              f"grounded {g['grounded']}/{g['total']}"
              f"{'  quotes: ' + prov if prov else ''}"
              f"{f'  [{figs} FIGURE-SOURCED]' if figs else ''}"
              # Not the stored flag: rows before 2026-12-14 folded low confidence into it.
              f"{' REVIEW' if g.get('ungrounded') or g.get('figure_sourced') else ''}")
        for v in rows_mod.variants(r):
            ph = v.get("phenotype_systems") or "none reported"
            inh = "; ".join(f"{k.removeprefix('n_probands_')}×{v[k]}" for k in ROUTES if v.get(k)) or "not stated"

            def n(k: str, v: dict = v) -> str:
                return "-" if v[k] is None else str(v[k])
            mark = " [MODEL-TRANSCRIBED]" if v["variant_as_written"] in (g.get("figure_sourced") or []) else ""
            print(f"  {v['gene']} {v['variant_as_written']} ({v['variant_hgvs_c'] or '-'} / {v['variant_hgvs_p'] or '-'}) "
                  f"type={v['variant_type'] or '-'} origin={v['variant_origin'] or '-'} "
                  f"zygosity={v['variant_zygosity'] or '-'} probands={n('n_probands')} families={n('n_families')} "
                  f"carriers={n('n_carriers')} unaffected={n('n_carriers_unaffected')} tested={n('n_tested')} "
                  f"inh={inh}{mark}")
            print(f"    {ph}")
            if v.get("evidence_notes"):
                print(f"    notes: {v['evidence_notes']}")
        if ex.get("extraction_notes"):
            print(f"  paper notes: {ex['extraction_notes']}")
    return 0


# ---------------------------------------------------------------- list

def cmd_list(a: argparse.Namespace) -> int:
    snap = snapshot_dir(a.snapshot, a.settings)
    for r in jsonl.read(snap / "papers.jsonl"):
        tr = r.get("triage", {})
        flags = "".join(["T" if tr.get("title_abstract_mention") else "-", "C" if tr.get("clinical_keyword") else "-",
                         "P" if tr.get("pubtator_gene_variant") else "-", "S" if tr.get("pubtator_search_hit") else "-",
                         "V" if tr.get("pubtator_gene_linked_variant") else "-",
                         "L" if tr.get("llm_keep") else ("-" if "llm_keep" in tr else "?")])
        print(f"{r['pmid']:>9} {r.get('pmcid') or '-':>12} {r.get('first_pub_date') or '':>10} "
              f"{'FT' if not r['abstract_only'] else 'AB'} {flags} {'keep' if tr.get('keep') else 'skip'}  {r['title'][:78]}")
    return 0


# ---------------------------------------------------------------- main

# Verbs that write. They take `Settings.lock_file` so two runs never interleave
# appends or race on a resume decision, and so `release build` never reads a log
# another run is halfway through appending; read-only verbs skip it.
WRITING_VERBS = frozenset({"papers fetch", "papers affiliations", "extractions run", "challenges run",
                           "variants normalize", "clinvar fetch", "papers retractions", "papers licenses",
                           "release build"})


class LockHeld(RuntimeError):
    pass


def hold_lock(path: Path):
    """Take an exclusive, non-blocking lock and write our PID into the file.

    The OS drops the lock when the process dies, however it dies, so there is
    no stale-lock cleanup. Returns the open file, which must stay referenced
    for as long as the lock is needed.
    """
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    f = path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.seek(0)
        holder = f.read().strip() or "unknown"
        f.close()
        raise LockHeld(f"another col4a1a2 run (pid {holder}) is writing to {path.parent}; "
                       "wait for it to finish") from None
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    return f


# Named for the LLM so nobody reads it as "ignore the HTTP cache": that would
# re-download every article, which `http.py` exists to prevent.
NO_LLM_CACHE_HELP = ("call Claude even when an answer is cached or archived; the new answer "
                     "is appended and becomes the current row (costs money)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="col4a1a2", description="COL4A1/COL4A2 literature watcher")
    # Carried by every subcommand via parents=[common]. Deliberately NOT also on
    # the top-level parser: two parsers writing one dest means the later write
    # silently wins. The consequence is that these flags go *after* the
    # subcommand -- `col4a1a2 extractions run --config X`, not `col4a1a2 --config X extractions run`.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="path to col4a1a2.toml (default config/col4a1a2.toml)")
    common.add_argument("--cache-dir", help="override the cache directory from config")
    # Options shared by several verbs, defined once so their meaning, type and
    # help text cannot drift apart between verbs.
    snap_opt = argparse.ArgumentParser(add_help=False)
    snap_opt.add_argument("--snapshot", help="snapshot directory (default: the configured snapshot root/<today>)")
    pick_opt = argparse.ArgumentParser(add_help=False)
    pick_opt.add_argument("--pmid", action="append", help="only this paper; repeat for several")
    pick_opt.add_argument("--limit", type=int, help="process at most this many papers that still need it")
    fresh_opt = argparse.ArgumentParser(add_help=False)
    fresh_opt.add_argument("--no-llm-cache", action="store_true", help=NO_LLM_CACHE_HELP)
    budget_opt = argparse.ArgumentParser(add_help=False)
    budget_opt.add_argument("--budget-usd", type=float,
                            help="stop calling Claude once this much has been spent (a synchronous call "
                                 "may overshoot by one paper, since its cost is unknown until it returns; "
                                 "a batch is capped on an estimate before it is sent). Answers already "
                                 "paid for are still processed; 0 processes only those")

    # `col4a1a2 <noun> <verb>`: the nouns are the things the pipeline makes,
    # named after their tracked files, and the verbs are one small set used
    # the same way everywhere -- `run` calls Claude, `list` and `show` print.
    # Views over the whole database stay single words. Tools that measure the
    # pipeline rather than run it, the labels among them, are `col4a1a2-dev`.
    nouns = ap.add_subparsers(dest="noun", required=True, metavar="<noun>")

    def group(name: str, help: str):
        return nouns.add_parser(name, help=help).add_subparsers(dest="verb", required=True, metavar="<verb>")

    def verb(g, noun: str, name: str, func, parents: list, help: str):
        p = g.add_parser(name, parents=parents, help=help)
        p.set_defaults(func=func, cmd=f"{noun} {name}" if noun else name)
        return p

    papers = group("papers", "find candidate papers and fetch their texts into a snapshot")
    f = verb(papers, "papers", "fetch", cmd_fetch_papers, [common, snap_opt, fresh_opt, budget_opt],
             "search Europe PMC + PubTator, triage, and fetch texts into a snapshot")
    f.add_argument("--date-from", help="YYYY-MM-DD")
    f.add_argument("--date-to", help="YYYY-MM-DD")
    f.add_argument("--limit", type=int, help="keep only the N most recent papers")
    f.add_argument("--max-search", type=int, help="cap search results per query (dev)")
    f.add_argument("--oa-only", action="store_true", help="keep only open-access papers with a PMCID")
    f.add_argument("--skip-pubtator", action="store_true")
    f.add_argument("--skip-clinvar", action="store_true", help="do not add the papers ClinVar records cite")
    f.add_argument("--skip-fulltext", action="store_true", help="do not add papers found by the full-text search")
    f.add_argument("--pmid", action="append",
                   help="fetch this paper alone, with no search, and keep it whatever triage says; repeat for several")
    f.add_argument("--fetch-all-texts", action="store_true", help="download full text even for triage-rejected papers")
    f.add_argument("--no-body-scan", action="store_true",
                   help="do not read the full text of rejected open-access papers for a carrier variant")
    f.add_argument("--no-supplements", action="store_true",
                   help="skip downloading and parsing supplementary files")
    f.add_argument("--no-figures", action="store_true",
                   help="skip reading figure images with vision")
    f.add_argument("--figures", action="store_true",
                   help="transcribe figures even for papers whose text already names variants")
    f.add_argument("--new-only", action="store_true",
                   help="fetch no text for a paper already extracted, under any prompt version; its earlier text stands")
    f.add_argument("--rediscover", action="store_true",
                   help="re-query every slice, including sealed ones")
    f.add_argument("--no-llm-triage", action="store_true",
                   help="use the keyword triage rule instead of the Haiku gate (offline / no API key)")
    verb(papers, "papers", "affiliations", cmd_affiliations, [common],
         "record each paper's first-author country from the snapshots already fetched (offline)")
    verb(papers, "papers", "retractions", cmd_retractions, [common],
         "ask Europe PMC which extracted papers are retracted (retractions.jsonl); run before a release")
    verb(papers, "papers", "licenses", cmd_licenses, [common],
         "ask Europe PMC what license each extracted paper is under (licenses.jsonl); run before a release")
    verb(papers, "papers", "list", cmd_list, [common, snap_opt],
         "list papers in a snapshot with triage flags (T=gene in title/abstract, C=clinical keyword, "
         "P=PubTator gene+variant, S=PubTator search hit)")

    extractions = group("extractions", "variant records extracted from each paper (extractions.jsonl)")
    e = verb(extractions, "extractions", "run", cmd_extract, [common, snap_opt, pick_opt, fresh_opt, budget_opt],
             "extract variant records from a snapshot's papers with Claude")
    e.add_argument("--model", default=None, help="default from config")
    e.add_argument("--effort", default=None,
                   help="low|medium|high|xhigh|max (default from config)")
    e.add_argument("--count-only", action="store_true", help="only count input tokens per paper")
    e.add_argument("--all", action="store_true", help="include papers the triage step rejected")
    s = verb(extractions, "extractions", "show", cmd_show, [common, snap_opt], "print extractions in a snapshot")
    s.add_argument("--pmid", action="append", help="only this paper; repeat for several")

    challenges = group("challenges", "adversarial reviews of the extracted records (challenges.jsonl)")
    c = verb(challenges, "challenges", "run", cmd_challenge, [common, snap_opt, pick_opt, fresh_opt, budget_opt],
             "adversarially review a snapshot's extracted records with Claude")
    c.add_argument("--effort", default=None, help="override the record-count-scaled effort")
    variants = group("variants", "variants keyed on the reference transcript (normalized.jsonl)")
    nz = verb(variants, "variants", "normalize", cmd_normalize, [common],
              "key every extracted variant on the reference transcript with Ensembl VEP")
    nz.add_argument("--refresh", action="store_true",
                    help="ask Ensembl again, bypassing the HTTP cache, even for queries already answered; "
                         "the new answer is appended and wins")

    clinvar = group("clinvar", "ClinVar's own classifications of our genes' variants (clinvar.jsonl)")
    cf = verb(clinvar, "clinvar", "fetch", cmd_clinvar, [common],
              "fetch ClinVar's weekly bulk files and append what changed for COL4A1 and COL4A2")
    cf.add_argument("--release", help="read again the file of this release (YYYY-MM-DD) already on disk, "
                                      "without the network")

    release = group("release", "the public tables and site")
    pb = verb(release, "release", "build", cmd_publish, [common],
              "build the public tables and site from tracked files (what CI runs)")
    pb.add_argument("--out", help="output directory (default _site/ in the repository)")
    pb.add_argument("--all", action="store_true",
                    help="release every current record, not only complete and partial ones; for inspection, never CI")

    stt = verb(nouns, "", "status", cmd_status, [common],
               "the database at a glance, as tables: papers, records, verdicts, "
               "what holds records back (tracked files only)")
    stt.add_argument("--json", action="store_true", help="each table as a list of rows")
    sp = verb(nouns, "", "spend", cmd_spend, [common],
              "what Claude has cost, from the response archive and older table rows (local only)")
    sp.add_argument("--json", action="store_true", help="the tally as JSON")
    g = verb(nouns, "", "ledger", cmd_ledger, [common], "summarize every candidate ever considered")
    g.add_argument("--tsv", help="also write the folded ledger to this TSV")
    k = verb(nouns, "", "check", cmd_check, [common],
             "verify keys, foreign keys and append-only logs (run by the pre-commit hook)")
    k.add_argument("--json", action="store_true", help="one finding per line as JSON")
    return ap


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpx2", "anthropic"):
        logging.getLogger(name).setLevel(logging.WARNING)
    a = build_parser().parse_args(argv)
    try:
        a.settings = load_settings(a.config, cache_dir=a.cache_dir)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    if a.cmd in WRITING_VERBS:
        try:
            lock = hold_lock(a.settings.lock_file)  # noqa: F841  (held until return)
        except LockHeld as e:
            print(str(e), file=sys.stderr)
            return 3
    return a.func(a)


if __name__ == "__main__":
    sys.exit(main())
