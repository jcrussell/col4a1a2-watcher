"""Command-line interface: fetch-papers, extract, show."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import json
import logging
import os
import sys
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
from col4a1a2.extract.prompt import PaperInput
from col4a1a2.extract.triage import TRIAGE_PROMPT_VERSION, TriageCache, decide, keyword_signals, llm_verdict
from col4a1a2.http import PoliteClient, TooManyFailures
from col4a1a2.ledger import Ledger
from col4a1a2.sources import clinvar, europepmc, ncbi, pubtator
from col4a1a2.sources.europepmc import citation
from col4a1a2.sources.fulltext import TextRegion, jats_inventory, jats_to_text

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
                    strict = tabular.gene_rows_only(parsed, max_rows=st.supplements_max_rows_per_sheet)
                    if strict:
                        sheets = strict
                        text, rendered = tabular.sheets_to_text(
                            meta["label"], m.name, sheets, max_chars=char_budget)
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
    st: Settings = a.settings
    client = make_client(st)
    snap = snapshot_dir(a.snapshot, a.settings)
    email = st.contact_email

    # Time-sliced discovery. A sealed slice is never queried again, so a monthly
    # run stops re-downloading the whole historical sweep (303 cached search
    # rows, 17.4 MB) to find twenty new papers.
    dlog = DiscoveryLog(st.curated_dir / "discovery.jsonl")
    todo, sealed = plan_slices(a.date_from or "2000-01-01",
                               a.date_to or dt.date.today().isoformat(),
                               st.europepmc_query, dlog, rediscover=a.rediscover)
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
    ledger = Ledger(st.curated_dir / "ledger.jsonl")
    by_pmid: dict[str, europepmc.PaperMeta] = {}
    n_no_pmid = 0
    for m in epmc:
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
                has_pmcid=bool(m.pmcid), found_by={"europepmc"},
                dropped_at="no_pmid", snapshot=snap.name,
            )
    log.info("Europe PMC: %d results, %d with PMID", len(epmc), len(by_pmid))

    # Every source that returned each PMID, so the ledger can say "both" and
    # the marginal yield of each source can be measured.
    found: dict[str, set[str]] = {p: {"europepmc"} for p in by_pmid}
    pubtator_hits: dict[str, dict] = {}
    # Each search hit carries a sentence of full text with PubTator's
    # annotations; triage reads it, since it is the only full-text evidence
    # for a paper that has not been downloaded.
    snippets: dict[str, list[str]] = {}
    n_lookup_requested = n_lookup_resolved = 0
    if not a.skip_pubtator:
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
    clinvar_counts: dict = {}
    if st.clinvar_terms and not a.skip_clinvar:
        clinvar_pmids, clinvar_counts = clinvar.cited_pmids(client, st.clinvar_terms, email)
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
    for pmid in missing:
        if pmid in by_pmid or pmid not in (pubtator_hits.keys() | clinvar_pmids):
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

    triaged: list[tuple[europepmc.PaperMeta, list[dict], dict]] = []
    for m in metas:
        doc = annots.get(m.pmid, {})
        hints = pubtator.annotations(doc) if m.pmid in annots else []
        linked = pubtator.gene_linked_variants(doc, gene_ids) if doc else []
        tr = keyword_signals(m.title, m.abstract, hints=hints, linked=linked,
                             search_hit=m.pmid in pubtator_hits, gene_ids=gene_ids,
                             snippet_carrier=pubtator.snippet_carrier(snippets.get(m.pmid, []), gene_ids),
                             clinvar_cited=m.pmid in clinvar_pmids)
        if use_llm:
            cached = llm_verdict(acl, tcache, meter, triage_llm, m.pmid, m.title, m.abstract)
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

    triaged.sort(key=lambda x: (x[2]["keep"], x[2]["pubtator_gene_linked_variant"],
                                x[2]["pubtator_search_hit"], x[0].first_pub_date or ""), reverse=True)
    n_keep_all = sum(1 for _, _, tr in triaged if tr["keep"])
    log.info("triage: %d of %d papers kept (%s); cache hits %d, new calls %d",
             n_keep_all, len(metas), "llm" if use_llm else "keyword", tcache.hits, tcache.misses)
    if n_triage_deferred:
        log.warning("budget of $%.2f reached: %d papers left untriaged for a later run",
                    a.budget_usd, n_triage_deferred)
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
            ledger.record_triage(m.pmid, verdict)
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
    for r in rows:
        prev = ledger._state.get(r["pmid"] or "") or {}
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
    n = jsonl.write(snap / "papers.jsonl", rows)
    manifest = {
        "fetched_at": dt.datetime.now(dt.UTC).isoformat(),
        "date_from": a.date_from, "date_to": a.date_to, "limit": a.limit, "oa_only": a.oa_only,
        "europepmc_query": st.europepmc_query, "pubtator_queries": st.pubtator_queries,
        "papers": n, "full_text": n_full, "abstract_only": n - n_full - n_failed, "full_text_failed": n_failed,
        "triage_keep": sum(1 for r in rows if r["triage"]["keep"]), "triage_keep_before_limit": n_keep_all,
        "candidates_triaged": n_triaged,
        "candidates_cut_by_limit": max(0, n_triaged - a.limit) if a.limit else 0,
        "candidates_before_filters": n_candidates_before_filters,
        "europepmc_hits_without_pmid": n_no_pmid,
        # Requested against resolved: the fallback fills in metadata for every
        # miss, so a lookup that quietly resolves almost nothing is visible only
        # here. A drop in the ratio is the first sign of a break.
        "pmid_lookup_requested": n_lookup_requested,
        "pmid_lookup_resolved": n_lookup_resolved,
        **clinvar_counts,
        "clinvar_out_of_window": n_clinvar_out_of_window,
        "pubtator_export_requested": n_pubtator_requested,
        "pubtator_export_resolved": len(annots),
        # Anything that changes the assembled text changes the resume key, so
        # the manifest is where a reader finds out why papers were re-extracted.
        "text_affecting": st.text_affecting(),
        "ledger_events": ledger.appended,
        "discovery_slices": len(todo) + len(sealed),
        "discovery_slices_sealed": len(sealed),
        "supplement_files_parsed": n_sup_files,
        "figures_transcribed": n_fig_read,
        "figure_vision_calls": vision_usage["calls"],
        "figure_vision_tokens": {"input": vision_usage["input"], "output": vision_usage["output"]},
        "figure_cache_hits": fig_cache.hits if fig_cache else 0,
        "claude_spend_usd": round(meter.spent, 4),
        "budget_usd": a.budget_usd,
        "triage_deferred_by_budget": n_triage_deferred,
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


def _paper_inputs(snap: Path) -> list[PaperInput]:
    return [
        PaperInput(pmid=r["pmid"], pmcid=r.get("pmcid"), title=r.get("title", ""), text=r["text"],
                   abstract_only=r["abstract_only"], pubtator_hints=r.get("pubtator_hints", []),
                   journal=r.get("journal"), pub_date=r.get("first_pub_date"),
                   regions=[TextRegion(**d) for d in r.get("regions", [])])
        for r in jsonl.read(snap / "papers.jsonl")
        if not r.get("fulltext_failed")
        and (r.get("triage", {}).get("keep", True) or getattr(_paper_inputs, "include_all", False))
    ]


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
    _paper_inputs.include_all = a.all
    papers = _paper_inputs(snap)
    # Named papers only, for piloting a prompt or schema change against papers
    # whose previous answers and challenge verdicts are known.
    papers = select_pmids(papers, a.pmid, key=lambda p: p.pmid)
    if a.limit:
        papers = papers[: a.limit]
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
        for p in papers:
            n = count_tokens(client, p, model=model)
            total += n
            print(f"{p.pmid}\t{'abstract' if p.abstract_only else 'fulltext'}\t{n} tokens")
        print(f"TOTAL\t{len(papers)} papers\t{total} input tokens\tmean {total // max(1, len(papers))}")
        return 0

    meter = SpendMeter(st.price_for, archive, a.budget_usd)

    # Each pass runs the whole loop; with a batch, calls the archive cannot
    # answer are deferred, sent together at half price, and answered from the
    # archive on the next pass (`extract/batch.py`).
    def one_pass() -> tuple[int, int, int, int]:
        n_failed = 0
        n_ok = 0
        n_skipped = 0
        n_deferred = 0
        for p in papers:
            text_hash = sha256_text(p.text)
            if (p.pmid, text_hash) in done or (
                    is_current and not a.no_llm_cache
                    and not ledger.needs_extraction(p.pmid, text_hash, PROMPT_VERSION, model)):
                log.info("skip %s (already extracted at %s on identical text)", p.pmid, PROMPT_VERSION)
                n_skipped += 1
                continue
            if meter.over_budget():
                log.warning("budget of $%.2f reached after %d papers%s; stopping", a.budget_usd, n_ok,
                            f" (no price for {', '.join(sorted(meter.unpriced))})" if meter.unpriced else "")
                break
            log.info("extracting %s (%s)", p.pmid, "abstract" if p.abstract_only else "full text")
            try:
                with meter.metered():
                    res = extract_paper(client, p, model=model, effort=effort, text_sha256=text_hash,
                                        archive=archive, refresh=a.no_llm_cache)
            except Deferred:
                n_deferred += 1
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
                n_failed += 1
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
            n_ok += 1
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
        return n_ok, n_skipped, n_failed, n_deferred

    n_ok, n_skipped, n_failed, n_deferred = passes(Batch(st.batches_dir), client, archive, meter, one_pass)
    print(f"\n{n_ok} extracted, {n_skipped} already done, {n_failed} failed"
          f"{f', {n_deferred} left for a later run' if n_deferred else ''}, ${meter.spent:.2f} spent")
    if ledger.appended:
        log.info("ledger: %d events appended", ledger.appended)
    return 0


def _grounding_row(rep) -> dict:
    return {"total": rep.total_quotes, "grounded": rep.grounded_quotes,
            "ungrounded": rep.ungrounded, "low_confidence": rep.low_confidence_variants,
            "region_counts": rep.region_counts,
            "quote_regions": rep.quote_regions,
            "figure_sourced": rep.figure_sourced,
            "model_transcribed_only": rep.model_transcribed_only,
            "overconfident_transcribed": rep.overconfident_transcribed,
            "needs_review": rep.needs_review}


# ------------------------------------------------- extraction outside the API
#
# For when the API is unavailable: `extractions export` writes each backlog paper's
# exact prompt, schema and user message for an agent to answer by hand, and
# `extractions import` grounds those answers and stores them under their own
# `requested_model`. They are then a comparison model like `extract --model X`:
# never current, never in the ledger, never in the table. Nothing here can
# record usage, a stop reason or a replayable request, and the label says so.

def _backlog(st: Settings, snap: Path, label: str) -> list[PaperInput]:
    """Kept papers the configured model still needs, minus those already imported under `label`."""
    from col4a1a2.extract.prompt import PROMPT_VERSION

    ledger = Ledger(st.curated_dir / "ledger.jsonl")
    imported = {(r["pmid"], r["text_sha256"]) for r in jsonl.read(st.extractions)
                if rows_mod.is_current_extraction(r, label)}
    out = []
    for p in _paper_inputs(snap):
        h = sha256_text(p.text)
        if (p.pmid, h) not in imported and ledger.needs_extraction(p.pmid, h, PROMPT_VERSION, st.extract_model):
            out.append(p)
    return out


def cmd_export_inputs(a: argparse.Namespace) -> int:
    from col4a1a2.extract.llm import output_schema
    from col4a1a2.extract.prompt import system_prompt, user_content
    from col4a1a2.extract.schema import PaperExtraction

    st: Settings = a.settings
    snap = snapshot_dir(a.snapshot, st)
    papers = select_pmids(_backlog(st, snap, a.label), a.pmid, key=lambda p: p.pmid)
    if a.limit:
        papers = papers[: a.limit]
    out = Path(a.out)
    (out / "in").mkdir(parents=True, exist_ok=True)
    (out / "out").mkdir(exist_ok=True)
    (out / "system.md").write_text(system_prompt(), encoding="utf-8")
    (out / "schema.json").write_text(json.dumps(output_schema(PaperExtraction), indent=1), encoding="utf-8")
    for p in papers:
        (out / "in" / f"{p.pmid}.txt").write_text(user_content(p), encoding="utf-8")
    print(f"{len(papers)} papers written to {out}/in; answers go in {out}/out/<pmid>.json")
    return 0


def cmd_import_extractions(a: argparse.Namespace) -> int:
    from pydantic import ValidationError as PydanticValidationError

    from col4a1a2.extract.prompt import PROMPT_VERSION
    from col4a1a2.extract.schema import SCHEMA_VERSION, PaperExtraction
    from col4a1a2.extract.verify import ground

    st: Settings = a.settings
    if a.label == st.extract_model:
        print(f"--label must differ from the configured model ({st.extract_model}): imported rows "
              "carry no usage or archived response, so they cannot stand in for its results", file=sys.stderr)
        return 2
    snap = snapshot_dir(a.snapshot, st)
    papers = {p.pmid: p for p in _paper_inputs(snap)}
    done = {(r["pmid"], r["text_sha256"]) for r in jsonl.read(st.extractions)
            if rows_mod.is_current_extraction(r, a.label)}
    n_ok = n_bad = n_skipped = 0
    for path in sorted(Path(a.src).glob("*.json")):
        pmid = path.stem
        p = papers.get(pmid)
        if p is None:
            log.warning("%s: not a kept paper in %s; skipped", pmid, snap.name)
            n_bad += 1
            continue
        text_hash = sha256_text(p.text)
        if (pmid, text_hash) in done:
            n_skipped += 1
            continue
        try:
            ex = PaperExtraction.model_validate_json(path.read_text(encoding="utf-8"))
        except PydanticValidationError as e:
            log.warning("%s: %s", pmid, e)
            n_bad += 1
            continue
        if ex.pmid != pmid:
            log.warning("%s: answer names PMID %r; skipped", pmid, ex.pmid)
            n_bad += 1
            continue
        rep = ground(ex, p.text, p.regions)
        jsonl.append(st.extractions, {
            "pmid": pmid, "pmcid": p.pmcid, "model": a.served_model, "requested_model": a.label,
            "effort": None, "written_at": dt.datetime.now(dt.UTC).isoformat(), "snapshot": snap.name,
            "prompt_version": PROMPT_VERSION, "text_sha256": text_hash, "schema_version": SCHEMA_VERSION,
            "grounding": _grounding_row(rep), "extraction": json.loads(ex.model_dump_json()),
        })
        n_ok += 1
        print(f"{pmid}: {ex.paper_type.value}, variants={len(ex.variants)}, "
              f"quotes grounded {rep.grounded_quotes}/{rep.total_quotes}"
              + ("  [REVIEW]" if rep.needs_review else ""))
    print(f"\n{n_ok} imported as {a.label}, {n_skipped} already imported, {n_bad} rejected")
    return 0 if not n_bad else 1


def _challenge_backlog(st: Settings, snap: Path, of_model: str, label: str, records: str) -> list[dict]:
    """`of_model`'s current rows in `snap`, on unchanged text, that neither reviewer has seen."""
    papers = {r["pmid"]: r for r in jsonl.read(snap / "papers.jsonl")}
    held = jsonl.read(st.curated_dir / "challenges.jsonl")
    seen = [rows_mod.current_challenges(held, m) for m in (st.extract_model, label)]
    out = []
    for r in rows_mod.latest_extractions(st.extractions, of_model, snapshot=snap.name):
        p = papers.get(r["pmid"])
        n = len((r.get("extraction") or {}).get("variants") or [])
        if (p is None or p.get("text_sha256") != r["text_sha256"]
                or any(rows_mod.challenge_for(r, c) for c in seen)
                or (records == "some" and not n) or (records == "none" and n)):
            continue
        out.append({**r, "_text": p["text"]})
    return out


def cmd_export_challenges(a: argparse.Namespace) -> int:
    from col4a1a2.extract.challenge import SYSTEM, PaperChallenge, user_content
    from col4a1a2.extract.llm import output_schema

    st: Settings = a.settings
    snap = snapshot_dir(a.snapshot, st)
    rows = select_pmids(_challenge_backlog(st, snap, a.of_model or st.extract_model, a.label, a.records), a.pmid)
    if a.limit:
        rows = rows[: a.limit]
    out = Path(a.out)
    (out / "in").mkdir(parents=True, exist_ok=True)
    (out / "out").mkdir(exist_ok=True)
    (out / "system.md").write_text(SYSTEM, encoding="utf-8")
    (out / "schema.json").write_text(json.dumps(output_schema(PaperChallenge), indent=1), encoding="utf-8")
    for r in rows:
        (out / "in" / f"{r['pmid']}.txt").write_text(
            user_content(r["pmid"], r["_text"], rows_mod.review_records(r)), encoding="utf-8")
    print(f"{len(rows)} papers written to {out}/in; answers go in {out}/out/<pmid>.json")
    return 0


def cmd_import_challenges(a: argparse.Namespace) -> int:
    from pydantic import ValidationError as PydanticValidationError

    from col4a1a2.extract.challenge import ChallengeCache, PaperChallenge, check, records_digest

    st: Settings = a.settings
    if a.label == st.extract_model:
        print(f"--label must differ from the configured model ({st.extract_model}): an imported "
              "review must never count toward what `publish` calls confident", file=sys.stderr)
        return 2
    snap = snapshot_dir(a.snapshot, st)
    rows = {r["pmid"]: r for r in _challenge_backlog(st, snap, a.of_model or st.extract_model, a.label, "any")}
    cache = ChallengeCache(st.curated_dir / "challenges.jsonl")
    n_ok = n_bad = n_incomplete = 0
    for path in sorted(Path(a.src).glob("*.json")):
        pmid = path.stem
        r = rows.get(pmid)
        if r is None:
            log.warning("%s: no unreviewed extraction in %s (already imported?); skipped", pmid, snap.name)
            continue
        try:
            ch = PaperChallenge.model_validate_json(path.read_text(encoding="utf-8"))
        except PydanticValidationError as e:
            log.warning("%s: %s", pmid, e)
            n_bad += 1
            continue
        if ch.pmid != pmid:
            log.warning("%s: answer names PMID %r; skipped", pmid, ch.pmid)
            n_bad += 1
            continue
        recs = rows_mod.review_records(r)
        # Record keys carry a content hash, so an answer about records that
        # have since changed comes back incomplete rather than misattributed.
        rep = check(ch, recs, r["_text"])
        n_incomplete += rep.incomplete
        cache.put(pmid=pmid, text_sha256=r["text_sha256"], records_digest=records_digest(recs),
                  challenge=ch, report=rep, usage=None,
                  provenance={"model": a.served_model, "requested_model": a.label, "effort": None,
                              "written_at": dt.datetime.now(dt.UTC).isoformat()})
        n_ok += 1
        print(f"{pmid}: {len(recs)} records -> upheld={len(rep.upheld)} disputed={len(rep.disputed)} "
              f"unverifiable={len(rep.unverifiable)} missed={len(rep.missed_grounded)}"
              + ("  INCOMPLETE" if rep.incomplete else "")
              + (f"  {len(rep.fabricated)} FABRICATED" if rep.fabricated else "")
              + (f"  {len(rep.missed_invented)} missed-invented" if rep.missed_invented else ""))
    print(f"\n{n_ok} imported as {a.label} ({n_incomplete} incomplete), {n_bad} rejected")
    return 0 if not n_bad else 1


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
    if a.limit:
        rows = rows[: a.limit]

    cache = ChallengeCache(st.curated_dir / "challenges.jsonl")
    client = make_anthropic(st)
    ledger = Ledger(st.curated_dir / "ledger.jsonl")
    archive = ResponseArchive(st.responses_dir)
    # The reviewer runs on the extraction model, and reviews only current rows.
    model = st.extract_model
    meter = SpendMeter(st.price_for, archive, a.budget_usd)

    def one_pass() -> tuple[int, int, int]:
        n_done = n_failed = n_deferred = 0
        for r in rows:
            pmid = r["pmid"]
            paper = papers[pmid]
            text = paper["text"]
            # The reviewer grounds against the text the records were extracted
            # from. If the paper's text has grown since, the records are stale:
            # re-extract first, then challenge what that produces.
            if paper.get("text_sha256") != r["text_sha256"]:
                log.warning("skip %s: text changed since extraction; re-extract before challenging", pmid)
                continue
            recs = rows_mod.review_records(r)
            digest = records_digest(recs)
            cached = cache.get(r["text_sha256"], digest, model, refresh=a.no_llm_cache)
            if cached is not None:
                log.info("skip %s (challenged at %s on identical text and records)", pmid,
                         cached.get("challenge_prompt_version"))
                continue
            if meter.over_budget():
                log.warning("budget of $%.2f reached after %d papers%s; stopping", a.budget_usd, n_done,
                            f" (no price for {', '.join(sorted(meter.unpriced))})" if meter.unpriced else "")
                break
            log.info("challenging %s (%d records)", pmid, len(recs))
            try:
                with meter.metered():
                    ch, reply = challenge_paper(client, pmid=pmid, source_text=text, records=recs,
                                                model=model, effort=a.effort,
                                                archive=archive, refresh=a.no_llm_cache)
            except Deferred:
                n_deferred += 1
                continue
            except (ChallengeFailed, Exception) as e:  # fails closed: never "nothing to refute"
                if isinstance(e, KeyboardInterrupt):
                    raise
                log.warning("%s: challenge failed (%s: %s)", pmid, type(e).__name__, e)
                n_failed += 1
                continue
            rep = check(ch, recs, text)
            # Data before index, as in `cmd_extract`.
            cache.put(pmid=pmid, text_sha256=r["text_sha256"], records_digest=digest,
                      challenge=ch, report=rep, usage=reply.usage_row(), provenance=reply.provenance())
            ledger.record(identity=pmid, stage="challenged", snapshot=snap.name,
                          challenge={k: rep.as_dict()[k] for k in
                                     ("n_records", "n_upheld", "n_disputed", "n_unverifiable",
                                      "n_fabricated", "incomplete")})
            n_done += 1
            flags = []
            if rep.incomplete:
                flags.append("INCOMPLETE")
            if rep.fabricated:
                flags.append(f"{len(rep.fabricated)} FABRICATED")
            print(f"{pmid}: {len(recs)} records -> upheld={len(rep.upheld)} disputed={len(rep.disputed)} "
                  f"unverifiable={len(rep.unverifiable)} missed={len(rep.missed_grounded)}"
                  f"{'  ' + ' '.join(flags) if flags else ''}  [{reply.effort}]")
        return n_done, n_failed, n_deferred

    n_done, n_failed, n_deferred = passes(Batch(st.batches_dir), client, archive, meter, one_pass)
    print(f"\n{n_done} challenged, {n_failed} failed"
          f"{f', {n_deferred} left for a later run' if n_deferred else ''}, cache hits {cache.hits}, "
          f"${meter.spent:.2f} spent")
    return 0


# ---------------------------------------------------------------- ledger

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
        jsonl.write_table(Path(a.tsv), cols, delimiter="\t", rows=({**r, "title": str(r.get("title") or "")[:160]} for r in rows))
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


# ---------------------------------------------------------------- labels

def cmd_labels(a: argparse.Namespace) -> int:
    """A person's labels, through the review page: sample, export, import, score."""
    from col4a1a2 import labels

    st: Settings = a.settings
    try:
        if a.verb == "sample":
            s = labels.sample(st, seed=a.seed)
            print(f"{len(s['published'])} published and {len(s['unpublished'])} unpublished records queued; "
                  f"{len(s['recall_pmids'])} papers to read in full -> {st.labels_dir / labels.SAMPLE}")
        elif a.verb == "export":
            c = labels.export(st, Path(a.out) if a.out else None)
            print(f"{c.records} records and {c.papers} papers ({c.candidates} candidate strings) -> {c.path}")
            print(f"{c.quotes - c.ungrounded} of {c.quotes} quotes shown with context; {c.ungrounded} could not be "
                  f"placed in the text. {c.stale} queued items no longer current, left out.")
        elif a.verb == "import":
            got = labels.import_labels(st, Path(a.path))
            print(f"{len(got.records)} record labels, {len(got.missed)} miss lists, {len(got.papers)} papers "
                  f"appended to {st.labels_dir}; {got.unchanged} unchanged")
        else:
            res = labels.score(st)
            if a.json:
                print(json.dumps(res, indent=2))
                return 0
            for name, r in res["records"].items():
                p = "n/a" if r["precision"] is None else f"{r['precision']:.1%}"
                print(f"{name}: {r['reviewed']} of {r['queued']} reviewed across {r['papers']} papers; every field "
                      f"right in {r['all_fields_correct']} ({p}, 95% {r['interval_95'][0]:.0%}-"
                      f"{r['interval_95'][1]:.0%}); {r['unresolvable']} unresolvable; "
                      f"{r['with_abstentions']} with an abstained answer, left out of that rate")
                for fld, n in r["field_correct"].items():
                    ab = r["field_abstained"].get(fld, 0)
                    print(f"    {fld}: {n} right" + (f", {ab} abstained" if ab else ""))
                print(f"    judgments: {r['judgments']}")
            rc = res["recall"]
            p = "n/a" if rc["recall"] is None else f"{rc['recall']:.1%}"
            print(f"recall ({rc['scope']}): {rc['found']} found, {rc['missed_in_candidates']} missed inside "
                  f"candidates, {rc['missed_outside_candidates']} outside; {p}; {rc['papers_done']} papers done, "
                  f"{rc['papers_waiting']} waiting; challenge-reported misses that were real: "
                  f"{rc['challenge_reports_real']}; Claude's records the reader found unaided: "
                  f"{rc['reader_found_records']}")
            print(f"{res['stale_verdicts']} labels on records that have since changed; "
                  f"{len(res['disagreements'])} field disagreements (--json lists them)")
    except labels.LabelsError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------- show

def cmd_publish(a: argparse.Namespace) -> int:
    """Build the release from tracked files: evidence and literature tables, datapackage, site."""
    from col4a1a2 import publish

    rel = publish.gather(a.settings, include_all=a.all)
    out = Path(a.out) if a.out else REPO / "_site"
    for path in publish.write(rel, out):
        print(f"  wrote {path}")
    print(f"{len(rel.evidence)} evidence rows ({'all' if rel.include_all else 'confident'} of "
          f"{rel.n_extracted} extracted), {len(rel.literature)} papers considered, version {__version__}, "
          f"data as of {rel.data_as_of}")
    return 0


def cmd_normalize(a: argparse.Namespace) -> int:
    """Ask Ensembl VEP for one canonical key per variant; append the answers."""
    from col4a1a2 import normalize
    from col4a1a2.sources import ensembl

    st: Settings = a.settings
    records = [v for r in rows_mod.latest_extractions(st.extractions, st.extract_model)
               for v in (r["extraction"].get("variants") or [])]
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

    asked, got = normalize.normalize_records(records, answers, ask_one)
    if asked:
        print(f"Ensembl release {release[0]}: answered {got} of {asked} "
              f"({client.network_requests} requests, {client.cache_hits} from cache)")
        if got < asked * 0.5:
            log.warning("Ensembl answered only %d of %d queries; check the service before trusting the table",
                        got, asked)
    else:
        print("nothing to ask: every record's queries are answered")
    answers = normalize.load_answers(st.normalized)
    linked = [normalize.link(v, answers) for v in records]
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
        print(f"\n=== PMID {r['pmid']} ({ex['paper_type']}; {'abstract only' if ex['input_was_abstract_only'] else 'full text'}) "
              f"grounded {g['grounded']}/{g['total']}"
              f"{'  quotes: ' + prov if prov else ''}"
              f"{f'  [{figs} FIGURE-SOURCED]' if figs else ''}"
              f"{' REVIEW' if g['needs_review'] else ''}")
        for v in ex["variants"]:
            ph = v.get("phenotype_systems") or "none reported"
            inh = "; ".join(f"{k.removeprefix('inh_')}×{v[k]}" for k in
                            ("inh_de_novo_confirmed", "inh_de_novo_assumed", "inh_inherited", "inh_unknown")
                            if v.get(k)) or "unknown"
            mark = " [MODEL-TRANSCRIBED]" if v["as_written"] in (g.get("figure_sourced") or []) else ""
            print(f"  {v['gene']} {v['as_written']} ({v.get('hgvs_c') or '-'} / {v.get('hgvs_p') or '-'}) type={v['variant_type']} "
                  f"probands={v['n_probands']} families={v['n_families']}"
                  f"{'/' + str(v['n_tested']) + ' tested' if v.get('n_tested') else ''} "
                  f"inh={inh} conf={v['confidence']}{mark}")
            print(f"    {ph}")
            if v.get("notes"):
                print(f"    notes: {v['notes']}")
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
WRITING_VERBS = frozenset({"papers fetch", "extractions run", "extractions import", "challenges run",
                           "challenges import", "labels sample", "labels import", "variants normalize",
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


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpx2", "anthropic"):
        logging.getLogger(name).setLevel(logging.WARNING)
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
    pick_opt.add_argument("--limit", type=int, help="process at most this many papers")
    fresh_opt = argparse.ArgumentParser(add_help=False)
    fresh_opt.add_argument("--no-llm-cache", action="store_true", help=NO_LLM_CACHE_HELP)
    budget_opt = argparse.ArgumentParser(add_help=False)
    budget_opt.add_argument("--budget-usd", type=float,
                            help="stop once this much has been spent (may overshoot by one paper, "
                                 "since a call's cost is unknown until it returns)")

    # `col4a1a2 <noun> <verb>`: the nouns are the things the pipeline makes,
    # named after their tracked files, and the verbs are one small set used
    # the same way everywhere -- `run` calls Claude, `export` and `import` hand
    # work to something outside this process and take it back. Views over the
    # whole database stay single words.
    nouns = ap.add_subparsers(dest="noun", required=True, metavar="<noun>")

    def group(name: str, help: str):
        return nouns.add_parser(name, help=help).add_subparsers(dest="verb", required=True, metavar="<verb>")

    def verb(g, noun: str, name: str, func, parents: list, help: str):
        p = g.add_parser(name, parents=parents, help=help)
        p.set_defaults(func=func, cmd=f"{noun} {name}" if noun else name)
        return p

    label_opt = argparse.ArgumentParser(add_help=False)
    label_opt.add_argument("--label", default="claude-code-subagent",
                           help="requested_model recorded on imported rows (default %(default)s)")
    of_opt = argparse.ArgumentParser(add_help=False)
    of_opt.add_argument("--of-model", help="whose extractions to review (default: the configured model)")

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
    f.add_argument("--fetch-all-texts", action="store_true", help="download full text even for triage-rejected papers")
    f.add_argument("--no-supplements", action="store_true",
                   help="skip downloading and parsing supplementary files")
    f.add_argument("--no-figures", action="store_true",
                   help="skip reading figure images with vision")
    f.add_argument("--figures", action="store_true",
                   help="transcribe figures even for papers whose text already names variants")
    f.add_argument("--rediscover", action="store_true",
                   help="re-query every slice, including sealed ones")
    f.add_argument("--no-llm-triage", action="store_true",
                   help="use the keyword triage rule instead of the Haiku gate (offline / no API key)")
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
    ei = verb(extractions, "extractions", "export", cmd_export_inputs, [common, snap_opt, pick_opt, label_opt],
              "write the extraction backlog's prompts for answering outside the API "
              "(holds article text: keep --out out of the repository)")
    ei.add_argument("--out", required=True, help="directory to write system.md, schema.json and in/<pmid>.txt")
    ii = verb(extractions, "extractions", "import", cmd_import_extractions, [common, snap_opt, label_opt],
              "ground and store extractions answered outside the API, as a comparison model")
    ii.add_argument("--from", dest="src", required=True, help="directory of <pmid>.json PaperExtraction answers")
    ii.add_argument("--served-model", required=True, help="the model that actually answered, e.g. claude-opus-5-5")
    s = verb(extractions, "extractions", "show", cmd_show, [common, snap_opt], "print extractions in a snapshot")
    s.add_argument("--pmid", action="append", help="only this paper; repeat for several")

    challenges = group("challenges", "adversarial reviews of the extracted records (challenges.jsonl)")
    c = verb(challenges, "challenges", "run", cmd_challenge, [common, snap_opt, pick_opt, fresh_opt, budget_opt],
             "adversarially review a snapshot's extracted records with Claude")
    c.add_argument("--effort", default=None, help="override the record-count-scaled effort")
    ec = verb(challenges, "challenges", "export", cmd_export_challenges,
              [common, snap_opt, pick_opt, label_opt, of_opt],
              "write the challenge backlog's prompts for answering outside the API "
              "(holds article text: keep --out out of the repository)")
    ec.add_argument("--out", required=True, help="directory to write system.md, schema.json and in/<pmid>.txt")
    ec.add_argument("--records", choices=("any", "some", "none"), default="any",
                    help="only papers with records (some) or without (none)")
    ic = verb(challenges, "challenges", "import", cmd_import_challenges, [common, snap_opt, label_opt, of_opt],
              "check and store reviews answered outside the API, under their own label")
    ic.add_argument("--from", dest="src", required=True, help="directory of <pmid>.json PaperChallenge answers")
    ic.add_argument("--served-model", required=True, help="the model that actually answered, e.g. claude-opus-5-5")

    labels = group("labels", "a person's labels of papers and records, the reference the model is measured against")
    ls = verb(labels, "labels", "sample", cmd_labels, [common],
              "draw the records and papers to review, once, with a recorded seed")
    ls.add_argument("--seed", type=int, required=True, help="pick it before seeing any result")
    le = verb(labels, "labels", "export", cmd_labels, [common],
              "write the review page's data: records without Claude's counts, quotes with short context")
    le.add_argument("--out", metavar="PATH", help="default data/review/labels-page.json (gitignored)")
    li = verb(labels, "labels", "import", cmd_labels, [common],
              "check the labels file the review page saved and append its rows")
    li.add_argument("path", help="the labels file")
    lsc = verb(labels, "labels", "score", cmd_labels, [common], "precision and recall against the labels")
    lsc.add_argument("--json", action="store_true", help="the scores, with every disagreement, as JSON")

    variants = group("variants", "variants keyed on the reference transcript (normalized.jsonl)")
    nz = verb(variants, "variants", "normalize", cmd_normalize, [common],
              "key every extracted variant on the reference transcript with Ensembl VEP")
    nz.add_argument("--refresh", action="store_true",
                    help="ask Ensembl again, bypassing the HTTP cache, even for queries already answered; "
                         "the new answer is appended and wins")

    release = group("release", "the public tables and site")
    pb = verb(release, "release", "build", cmd_publish, [common],
              "build the public tables and site from tracked files (what CI runs)")
    pb.add_argument("--out", help="output directory (default _site/ in the repository)")
    pb.add_argument("--all", action="store_true",
                    help="release every current record, not only confident ones; for inspection, never CI")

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

    a = ap.parse_args(argv)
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
