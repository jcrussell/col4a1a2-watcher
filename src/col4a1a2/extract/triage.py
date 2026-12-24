"""Cheap abstract-level triage: is this paper worth a full-text read?

Measured on a 20-paper snapshot (5 papers truly report COL4A1/COL4A2 variants
in named individuals):

    gate                                        kept  recall  precision
    keyword rule (gene + clinical keyword)        20    1.00     0.25
    patient words outnumber method words           6    1.00     0.83
    this module (Haiku on title + abstract)        8    1.00     0.62

Haiku keeps two or three more papers than the keyword rule, and its extra
keeps are the ambiguous clinical ones the prompt deliberately tells it to
keep: a research-network paper whose patient data is not published yet, an
exome cohort that turns out to have been pre-screened negative for these
genes, and a systematic review carrying only aggregate counts. None of those
is decidable from the abstract, and the keyword rule excluded them by luck
rather than by signal. Recall is what matters here, so we prefer the model.

Cost: $0.000103 per paper measured over 742 decisions, so about 8 cents for
the whole gate.
Decisions are cached by (pmid, prompt version, requested model) so refetching
is free and a second model's verdicts sit alongside instead of hiding behind
the first's.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from col4a1a2.digest import sha256_text
from col4a1a2.extract.cache import KeyedCache
from col4a1a2.patterns import (
    BODY_ELSEWHERE,
    BODY_UNIT_SPLIT,
    BODY_VARIANT,
    CLINICAL_RE,
    GENE_RE,
    GENE_SYMBOL,
)

if TYPE_CHECKING:
    from col4a1a2.extract.llm import Reply

TRIAGE_PROMPT_VERSION = "t1"
MAX_TRIAGE_TOKENS = 2000

log = logging.getLogger("col4a1a2")

SYSTEM = """You decide whether a paper is worth reading in full for a COL4A1/COL4A2 variant-evidence database.

Answer yes only if the paper plausibly reports one or more specific COL4A1 or COL4A2 sequence variants carried by one or more specific individuals (patients, probands, families, or fetuses). Papers about new patients, case reports, case series, diagnostic cohorts and gene-panel studies are yes, even if the abstract does not name the variant.

Answer no for: expression, transcriptomic, proteomic or single-cell studies where COL4A1/COL4A2 is only a measured or differentially expressed gene; GWAS or association studies of common SNPs near the gene; animal or cell-line studies with no human variant carriers; narrative reviews and guidelines with no new patients; papers where COL4A1/COL4A2 is only a downstream marker of a different gene's variant; and papers about variants in other genes.

If the abstract is ambiguous but the paper is clinical and about these genes, answer yes: a false yes costs one full-text read, a false no loses the evidence permanently."""


class TriageDecision(BaseModel):
    read_full_text: bool = Field(
        description="True if the paper plausibly reports COL4A1/COL4A2 variants in specific individuals"
    )
    reason: str = Field(description="One short clause naming the deciding feature of the abstract")


class TriageCache(KeyedCache):
    """Decisions keyed by (pmid, prompt version, requested model)."""

    KEY = ("pmid", "triage_prompt_version", "requested_model")
    WHAT = "triage cache"

    def get(self, pmid: str, requested_model: str, *, refresh: bool = False) -> dict | None:
        return self.lookup((pmid, TRIAGE_PROMPT_VERSION, requested_model), refresh=refresh)

    def put(self, pmid: str, decision: TriageDecision, usage: dict, provenance: dict) -> dict:
        return self.store({
            "pmid": pmid,
            "triage_prompt_version": TRIAGE_PROMPT_VERSION,
            **provenance,
            "read_full_text": decision.read_full_text,
            "reason": decision.reason,
            "usage": usage,
        })


class TriageFailed(RuntimeError):
    pass


def triage_paper(client, title: str, abstract: str | None, *, model: str, effort: str,
                 archive=None, refresh: bool = False) -> tuple[TriageDecision, Reply]:
    """One call on title + abstract. Raises on API failure; caller decides.

    Returns the decision and the reply, whose usage and provenance every cached
    row carries.
    """
    from col4a1a2.extract.llm import call, system_block

    user = f"TITLE: {title or ''}\n\nABSTRACT: {abstract or '(no abstract available)'}"
    reply = call(
        client, site="triage", model=model, effort=effort, max_tokens=MAX_TRIAGE_TOKENS,
        system=system_block(SYSTEM), messages=[{"role": "user", "content": user}],
        output_format=TriageDecision, fallbacks=False, archive=archive, refresh=refresh,
        request={"prompt_version": TRIAGE_PROMPT_VERSION, "input_sha256": sha256_text(user)},
    )
    return reply.require(TriageFailed), reply


def llm_verdict(client, cache: TriageCache, meter, policy, pmid: str, title: str,
                abstract: str | None) -> dict | None:
    """The model's verdict on one paper, or None when the budget forbids asking.

    A cached verdict costs nothing and is returned whatever the budget. A call
    that fails keeps the paper, because recall is what the gate is for.
    """
    cached = cache.get(pmid, policy.model, refresh=policy.refresh)
    if cached is not None:
        return cached
    if meter.over_budget():
        return None
    try:
        with meter.metered():
            decision, reply = triage_paper(client, title, abstract, **policy.kwargs())
        # Data before index: the verdict is cached before the ledger records it.
        return cache.put(pmid, decision, reply.usage_row(), reply.provenance())
    except Exception as e:  # never let triage abort a fetch  # noqa: BLE001
        from col4a1a2.extract.llm import account_error

        if account_error(e):  # not this paper's failure: keeping it, and every paper after it, would be on no evidence
            meter.blocked = True
            log.warning("triage stopped at %s: the account cannot call Claude (%s)", pmid, str(e)[:200])
            return None
        log.warning("triage failed for %s (%s); keeping paper", pmid, type(e).__name__)
        return {"read_full_text": True, "reason": f"triage error: {type(e).__name__}",
                "triage_prompt_version": TRIAGE_PROMPT_VERSION}


def keyword_signals(title: str, abstract: str | None, *, hints: list[dict], linked: list[dict],
                    search_hit: bool, gene_ids: set[str], snippet_carrier: bool = False,
                    clinvar_cited: bool = False) -> dict:
    """The keyword triage signals and the rule built from them.

    The rule is the fallback when the model gate is unavailable, and the
    signals are recorded for every paper either way, so the dev triage tool can
    score the rule that is actually deployed.

    `promote` is the evidence from beyond the abstract that keeps a paper
    whatever the model says, because the model sees only the abstract:
    a PubTator full-text snippet showing a carrier (`pubtator.snippet_carrier`),
    or a ClinVar COL4A1/COL4A2 record citing the paper with a clinical keyword in
    its abstract. Measured on the ClinVar-cited papers discovery had missed, the
    keyword kept all 36 relevant ones and 42 of the rest, which are mostly
    guidelines and tool papers that submitters cite for every gene.
    """
    ta = f"{title} {abstract or ''}"
    tr = {
        "title_abstract_mention": bool(GENE_RE.search(ta)),
        "clinical_keyword": bool(CLINICAL_RE.search(ta)),
        "pubtator_gene_variant": any(h["type"] == "Gene" and str(h.get("identifier")) in gene_ids for h in hints)
                                 and any(h["type"] in ("Variant", "Mutation") for h in hints),
        "pubtator_gene_linked_variant": bool(linked),
        "pubtator_linked_hgvs": [v["hgvs"] for v in linked if v.get("hgvs")],
        "pubtator_search_hit": search_hit,
        "pubtator_snippet_carrier": snippet_carrier,
        "clinvar_cited": clinvar_cited,
    }
    tr["promote"] = snippet_carrier or (clinvar_cited and tr["clinical_keyword"])
    tr["keyword_keep"] = (tr["pubtator_search_hit"] or tr["pubtator_gene_variant"] or tr["promote"]
                          or (tr["title_abstract_mention"] and tr["clinical_keyword"]))
    return tr


# Body units naming a gene and a variant together before the body scan keeps
# a paper the model rejected. One, measured: it fires on 22 of 26 papers that
# promoters kept and that yielded records, and on 3 of 75 promoted papers that
# yielded none (docs/measurements.md, 2026-12-14).
BODY_SCAN_MIN = 1


def carrier_units(text: str) -> list[str]:
    """Sentences or table rows that name COL4A1 or COL4A2 beside a specific variant designation."""
    return [u for u in BODY_UNIT_SPLIT.split(text) if GENE_SYMBOL.search(u) and BODY_VARIANT.search(u)]


def gene_units(text: str) -> list[str]:
    """Those that name a gene with no variant beside it: "one patient had a COL4A1 mutation" is among them."""
    return [u for u in BODY_UNIT_SPLIT.split(text) if GENE_SYMBOL.search(u) and not BODY_VARIANT.search(u)]


def wants_supplements(body: str) -> bool:
    """Is a rejected paper's supplement worth reading: does its body name a gene outside expression or association?

    A cohort's main text often lists the genes found and leaves the variants to
    a supplementary table (37645600, 40183601), which the body scan cannot see.
    """
    return any(not BODY_ELSEWHERE.search(u) for u in gene_units(body))


def body_carrier_units(body: str) -> int:
    """How many of an article body's sentences or table rows name a gene beside a variant.

    Triage reads the abstract, so a cohort screen built around another gene,
    whose COL4A1/COL4A2 carriers appear only in a results table, is rejected.
    This reads the body for that case. The body alone: the abstract has had its
    say, and a variant there would have been seen.
    """
    return len(carrier_units(body))


def promote_on_body(tr: dict, n_units: int, *, minimum: int = BODY_SCAN_MIN) -> bool:
    """Keep a rejected paper whose body names a carrier variant, in place."""
    tr["body_carrier_units"] = n_units
    if tr.get("keep") or n_units < minimum:
        return False
    tr["keep"] = tr["promote"] = True
    tr["promoted_by"] = "body_scan"
    return True


def promote_on_supplement(tr: dict, n_units: int) -> bool:
    """Keep a rejected paper whose supplementary tables name a carrier variant, in place."""
    tr["supplement_carrier_units"] = n_units
    if tr.get("keep") or not n_units:
        return False
    tr["keep"] = tr["promote"] = True
    tr["promoted_by"] = "supplement_scan"
    return True


def judge_passages(tr: dict, verdict: dict) -> bool:
    """Keep or not from an answer on the open text's passages, in place.

    "Unclear" is kept, since papers with records are among them. The promoters
    from beyond the text (PubTator, ClinVar) still count, and the scans that
    follow keep a "no" with a variant written beside the gene.
    """
    tr["own_carrier"], tr["triage_prompt_version"] = verdict["own_carrier"], verdict.get("triage_prompt_version")
    if verdict["own_carrier"] == "no gene":  # settled without the model, so nothing is recorded as its answer
        tr["keep"] = bool(tr["promote"])
        if tr["keep"]:
            tr["promoted_by"] = "pubtator_snippet" if tr["pubtator_snippet_carrier"] else "clinvar"
        return tr["keep"]
    tr["llm_keep"], tr["llm_reason"] = verdict["own_carrier"] != "no", verdict.get("reason", "")
    return decide(tr)


def set_order(tr: dict) -> bool:
    """Mark a kept paper whose passages did not say "yes" to be extracted last, in place; a named one never is."""
    last = bool(tr.get("keep")) and tr.get("own_carrier") not in (None, "yes") and tr.get("promoted_by") != "named"
    if last:
        tr["extract_last"] = True
    return last


def keep_named(tr: dict) -> None:
    """Keep a paper a person asked for by PMID, whatever the model said, in place."""
    tr.pop("deferred", None)
    if not tr.get("keep"):
        tr["keep"] = tr["promote"] = True
        tr["promoted_by"] = "named"


def keep_prior_promotion(tr: dict, prior: dict | None, *, body_read: bool, supplement_read: bool) -> bool:
    """Carry a promotion forward when this run did not look again at what it rested on, in place.

    Triage is rebuilt every run and promoted only if that run's scan reads the
    text, so a run with `--no-body-scan`, or one whose efetch chunk failed,
    would record the paper as rejected again: a run's selection would become
    the paper's fate. Only a scan that reads the text may decide otherwise,
    and nothing a run reads undoes a person's request for the paper.
    """
    by = (prior or {}).get("promoted_by")
    stands = {"body_scan": not body_read, "supplement_scan": not supplement_read, "named": True}
    if tr.get("keep") or not stands.get(by):
        return False
    tr["keep"] = tr["promote"] = True
    tr["promoted_by"] = by
    return True


def decide(tr: dict) -> bool:
    """Keep or not, from the model's answer and the promoters, in place.

    A PubTator variant mention linked to our genes in the abstract no longer
    overrides a negative answer: measured, all 47 papers it kept against the
    model yielded no variant; 35 linked only an rs number and the rest were
    mouse alleles mapped to the human gene, a review and a COL4A5 paper. It
    still keeps a paper the budget left unasked, when written as HGVS.
    """
    if tr.get("deferred") or tr.get("llm_keep") is None:
        tr["keep"] = bool(tr["pubtator_linked_hgvs"]) or tr["promote"]
    else:
        tr["keep"] = tr["llm_keep"] or tr["promote"]
    if tr["keep"] and not tr.get("llm_keep"):
        tr["promoted_by"] = ("pubtator_snippet" if tr["pubtator_snippet_carrier"]
                             else "clinvar" if tr["promote"] else "pubtator_linked_variant")
    return tr["keep"]
