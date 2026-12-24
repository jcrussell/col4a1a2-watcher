"""Row schemas for every JSON Lines file this project writes.

Why this exists. Everything downstream of a stage reads that stage's JSONL.
Without a declared schema, a writer that said `n_variant` where a reader wanted
`n_variants` would produce a file that parsed cleanly, folded cleanly, and
quietly lost the field. The ledger is the project's denominator; it cannot be
the place where a typo hides.

Three rules hold here:

- **Every file has a model, found by filename.** `MODELS` maps a basename to the
  model for one of its rows, and `jsonl.write`/`jsonl.append` look it up. A new
  JSONL file without an entry is a test failure, not a silent exception.
- **Top level is strict, upstream shapes are not.** Our own field names are
  `extra="forbid"`, so an unknown key raises. Objects whose shape belongs to
  someone else -- PubTator's annotation records, a parsed spreadsheet's sheets --
  are permissive, because tightening them would mean breaking a run whenever an
  upstream API adds a field.
- **Fields are optional by default and documented by measurement.** The ledger
  writes only what a caller knows: of 3,717 events, `identity` appears in all of
  them, `triage` in 811, `n_variants` in 144. A model that required those fields
  would reject the file it describes.

The models are deliberately not versioned. `SCHEMA_VERSION` in
`extract/schema.py` gates stored extraction results and costs money to bump;
these describe the files as they are today, and the test suite checks them
against the real ones.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from col4a1a2.extract.schema import PaperExtraction
from col4a1a2.ledger import DROPPED_AT, STAGES


class Row(BaseModel):
    """Our own rows: an unknown field is a mistake, not an extension."""

    model_config = ConfigDict(extra="forbid")


class Loose(BaseModel):
    """Shapes owned by an upstream API or a parsed document."""

    model_config = ConfigDict(extra="allow")


# ------------------------------------------------------------------ fragments

class Usage(Row):
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0


class ChallengeUsage(Usage):
    """Token usage on a challenge row; `effort` here is optional and superseded
    by the row's top-level `effort`, which every row carries.
    """

    effort: str | None = None


class TriageVerdict(Row):
    """Both forms of the triage verdict.

    `papers.jsonl` stores every field; the ledger stores the four that
    describe the decision rather than the signals behind it, and
    `promoted_by` when evidence beyond the abstract decided it. One model with
    optional fields covers both, and forbids a fifth spelling of either.
    """

    keep: bool | None = None
    keyword_keep: bool | None = None
    llm_keep: bool | None = None
    llm_reason: str | None = None
    triage_prompt_version: str | None = None
    title_abstract_mention: bool | None = None
    clinical_keyword: bool | None = None
    pubtator_gene_variant: bool | None = None
    pubtator_gene_linked_variant: bool | None = None
    pubtator_linked_hgvs: list[str] = Field(default_factory=list)
    pubtator_search_hit: bool | None = None
    pubtator_snippet_carrier: bool | None = None
    clinvar_cited: bool | None = None
    promote: bool | None = None
    # Which evidence kept a paper the model did not: pubtator_snippet, clinvar,
    # body_scan (its full text names a carrier variant), supplement_scan (a
    # supplementary table does), named (a person asked for it by PMID), or
    # pubtator_linked_variant (a paper the budget left unasked).
    promoted_by: str | None = None
    # Body sentences or table rows naming a gene beside a variant, for a
    # rejected open-access paper the body scan read.
    body_carrier_units: int | None = None
    # The same count over a rejected paper's supplementary tables, if the
    # supplement scan read them.
    supplement_carrier_units: int | None = None
    # Asked on passages of the open text: yes, no, unclear, or "no gene" when the text names neither and no one was asked.
    own_carrier: str | None = None
    # Kept, but only after the papers the passages say hold a carrier: the answer was unclear, or no with evidence beside it.
    extract_last: bool | None = None
    # The model was not asked, because the run's budget was spent.
    deferred: bool | None = None


class ChallengeSummary(Row):
    """The counts the ledger keeps from a challenge; the verdicts stay in
    `challenges.jsonl`, since the ledger carries no article text or quotes."""

    n_records: int | None = None
    n_upheld: int | None = None
    n_disputed: int | None = None
    n_unverifiable: int | None = None
    n_fabricated: int | None = None
    n_not_carrier: int | None = None  # since review prompt c4
    incomplete: bool | None = None


class SupplementBundle(Row):
    status: int = 0           # HTTP status of the bundle fetch; 0 = not attempted
    bytes: int = 0
    members: int = 0
    n_unmatched_members: int = 0
    skip_reason: str = ""
    source: str = ""          # europepmc or pmc_s3 (PMC Article Datasets on AWS); empty before 2026-12-14


class SupplementMeta(Row):
    member: str
    ext: str = ""
    bytes: int = 0
    label: str = ""
    sheets: list[Loose] = Field(default_factory=list)
    skip_reason: str = ""
    sheets_dropped_at_cap: int | None = None
    gene_rows_only: bool | None = None   # cut to rows naming our genes to fit the character cap
    archive: str | None = None           # the ZIP member this file was read from


class FigureMeta(Row):
    fig_id: str = ""
    label: str = ""
    member: str = ""
    selected: bool = False
    select_reason: str = ""
    transcribed: bool = False
    skip_reason: str = ""
    image_sha256: str = ""
    legible: bool | None = None
    contains_variant_labels: bool | None = None
    figure_prompt_version: str | None = None


class FigureGate(Row):
    n_hgvs: int | None = None
    largest_claim: int | None = None
    points_elsewhere: bool | None = None
    deficit: bool | None = None
    forced: bool | None = None
    selected_reason: str | None = None
    n_cited: int | None = None
    n_titled: int | None = None
    n_tables: int | None = None


class Region(Row):
    """Where a span of the assembled text came from, which is what lets
    grounding tell a figure transcript from the author's own words."""

    kind: str
    label: str
    start: int
    end: int


class Grounding(Row):
    total: int
    grounded: int
    ungrounded: list[Any] = Field(default_factory=list)
    low_confidence: list[Any] = Field(default_factory=list)  # until prompt v2
    region_counts: dict[str, int] = Field(default_factory=dict)
    quote_regions: list[Any] = Field(default_factory=list)
    figure_sourced: list[str] = Field(default_factory=list)
    model_transcribed_only: list[str] = Field(default_factory=list)
    overconfident_transcribed: list[str] = Field(default_factory=list)  # until prompt v2
    needs_review: bool = False


# ----------------------------------------------------------------- file rows

class LedgerEvent(Row):
    """One event about one candidate. Append-only; the fold is by `written_at`.

    No article text, no abstract, no quotes: the file is tracked and
    redistributing article content is forbidden. `Ledger.record` rejects those
    keys at runtime and `extra="forbid"` here rejects anything unforeseen.
    """

    identity: str
    ledger_version: int
    written_at: str
    identity_kind: str | None = None
    pmid: str | None = None
    doi: str | None = None
    title: str | None = None
    journal: str | None = None
    first_pub_date: str | None = None
    citation: str | None = None
    is_open_access: bool | None = None
    has_pmcid: bool | None = None
    found_by: list[str] | None = None
    # Closed vocabularies, so an excluded value such as `limit` is rejected.
    dropped_at: Literal[DROPPED_AT] | None = None
    stage: Literal[STAGES] | None = None
    snapshot: str | None = None
    triage: TriageVerdict | None = None
    challenge: ChallengeSummary | None = None
    text_sha256: str | None = None
    n_chars: int | None = None
    abstract_only: bool | None = None
    has_abstract: bool | None = None
    fulltext_source: str | None = None
    bundle_status: int | None = None
    n_supplements: int | None = None
    n_figures: int | None = None
    prompt_version: str | None = None
    requested_model: str | None = None
    n_variants: int | None = None
    n_grounded: int | None = None
    n_ungrounded: int | None = None
    n_figure_sourced: int | None = None
    needs_review: bool | None = None
    attempts: int | None = None
    last_error: str | None = None


class DiscoveryRow(Row):
    query_hash: str
    slice: str
    date_from: str
    date_to: str
    hits_available: int | None = None
    hits_fetched: int
    complete: bool
    completed_at: str


class Provenance(Row):
    """Who answered, what we asked for, how hard, and when.

    `model` is what the API reports served the request, which can differ from
    `requested_model` under server-side fallbacks. Caches and resume key on
    `requested_model`, so a fallback-served answer still counts as done for the
    run that asked for it, and a second model's rows sit alongside the first's.
    """

    model: str
    requested_model: str
    effort: str | None
    written_at: str


class TriageDecisionRow(Provenance):
    pmid: str
    triage_prompt_version: str
    read_full_text: bool
    # Asked on passages of the open text (`extract/passages.py`) rather than the abstract:
    # yes, no or unclear, and the hash of what was shown, since a text can change.
    own_carrier: str | None = None
    input_sha256: str | None = None
    reason: str
    usage: Usage


class FigureTranscriptRow(Provenance):
    pmcid: str
    fig_id: str
    label: str
    image_sha256: str
    figure_prompt_version: str
    transcription: Loose
    usage: Usage


class PaperRow(Row):
    """A snapshot's record of one paper, including the assembled text that
    extraction reads and the hash that resume keys on."""

    pmid: str
    pmcid: str | None = None
    doi: str | None = None
    title: str = ""
    journal: str | None = None
    first_pub_date: str | None = None
    pub_year: str | None = None
    author_string: str | None = None
    authors: list[str] = Field(default_factory=list)
    affiliation: str | None = None
    # Per author, in author order: the raw strings, kept in the untracked
    # snapshot only. What is tracked is the country derived from them
    # (`affiliations.jsonl`).
    author_affiliations: list[list[str]] = Field(default_factory=list)
    # "europepmc" when a Europe PMC record supplied the metadata; otherwise it
    # was filled in from the finding source and nothing below the title is
    # known. Absent in snapshots written before it was recorded.
    metadata_source: str | None = None
    abstract: str | None = None
    citation: str = ""
    is_open_access: bool = False
    source: str = ""
    abstract_only: bool = False
    # False for a title with nothing under it, whose records never publish.
    has_abstract: bool | None = None
    n_tables: int = 0
    n_chars: int = 0
    text: str = ""
    text_sha256: str = ""
    regions: list[Region] = Field(default_factory=list)
    fulltext_source: str | None = None
    # Sources that kept failing, when none delivered: the text is the abstract
    # only because of the failure, so extraction skips the paper.
    fulltext_failed: list[str] = Field(default_factory=list)
    supplement_bundle: SupplementBundle = Field(default_factory=SupplementBundle)
    supplements: list[SupplementMeta] = Field(default_factory=list)
    figures: list[FigureMeta] = Field(default_factory=list)
    figure_gate: FigureGate = Field(default_factory=FigureGate)
    n_chars_supplements: int = 0
    n_chars_figures: int = 0
    pubtator_hints: list[Loose] = Field(default_factory=list)
    triage: TriageVerdict = Field(default_factory=TriageVerdict)


class ExtractionRow(Row):
    """Either a result or a recorded failure.

    A failure row is a log, not a result, and `cmd_extract` excludes it from the
    resume set so a transient refusal is retried. Both shapes live in the same
    file, so `extraction` and `grounding` are optional and `error` is the
    discriminator.
    """

    pmid: str
    pmcid: str | None = None
    # A failure row may have no served model: the call never returned.
    model: str | None = None
    requested_model: str
    effort: str | None = None
    written_at: str
    # The snapshot whose papers.jsonl holds the text this row was extracted
    # from; `challenges run` reads it there, since the text itself is never tracked.
    snapshot: str
    prompt_version: str
    # Without it a paper cannot be told apart from the same paper whose
    # supplements have since arrived.
    text_sha256: str
    schema_version: str | None = None
    stop_reason: str | None = None
    usage: Usage | None = None
    grounding: Grounding | None = None
    # Permissive by type, strict by validator. A prompt bump that reshapes the
    # schema leaves older rows in an older shape until they are re-extracted,
    # and validating those against today's model would fail. So the current
    # prompt version is checked against `PaperExtraction` and older ones are
    # accepted as they stand.
    extraction: dict | None = None
    error: str | None = None
    detail: str | None = None

    @model_validator(mode="after")
    def _check_current_extraction(self):
        from col4a1a2.extract.prompt import PROMPT_VERSION

        if self.extraction is not None and self.prompt_version == PROMPT_VERSION:
            PaperExtraction.model_validate(self.extraction)
        return self


class ChallengeRow(Provenance):
    pmid: str
    text_sha256: str
    records_digest: str
    challenge_prompt_version: str
    extract_prompt_version: str
    usage: ChallengeUsage
    challenge: Loose | None = None
    report: Loose | None = None
    error: str | None = None
    detail: str | None = None


class ComparisonChallengeRow(ChallengeRow):
    """A review answered outside the API (`col4a1a2-dev subagents import`).

    Kept in the gitignored `data/validation/<label>/`, never in curated logs:
    it has no usage, no stop reason and no archived response, and `model` is
    what the session reported rather than what an API response named.
    """

    usage: ChallengeUsage | None = None


class ManifestRow(Row):
    """One document per snapshot directory; `jq -s` over
    `data/raw/*/manifest.json` is a table of every sweep.
    """

    snapshot: str | None = None
    fetched_at: str
    date_from: str | None = None
    date_to: str | None = None
    limit: int | None = None
    oa_only: bool = False
    europepmc_query: str = ""
    pubtator_queries: list[str] = Field(default_factory=list)
    papers: int = 0
    full_text: int = 0
    abstract_only: int = 0
    triage_keep: int = 0
    triage_keep_before_limit: int = 0
    candidates_triaged: int | None = None
    candidates_before_filters: int | None = None
    # Superseded name, accepted only so older manifests validate; nothing writes
    # it. Its values were counted after the open-access filter had narrowed its
    # own input, so they understate the pool roughly fourfold.
    candidates_before_limit: int | None = None
    candidates_cut_by_limit: int | None = None
    already_read: int | None = None  # kept papers `--new-only` left alone
    europepmc_hits_without_pmid: int | None = None
    pmid_lookup_requested: int | None = None
    clinvar_records: int | None = None
    clinvar_cited_pmids: int | None = None
    clinvar_comment_pmids: int | None = None  # named in a submission's comment and linked by no record
    clinvar_out_of_window: int | None = None
    # The ClinVar searches this run used ([] with --skip-clinvar), and the
    # cited papers a windowed run left out because no date could be found.
    clinvar_terms: list[str] | None = None
    clinvar_undated: int | None = None
    # The body scan: rejected open-access papers with a PMCID it asked for,
    # those whose full text arrived, and those it kept.
    body_scan_requested: int | None = None
    body_scan_resolved: int | None = None
    # Of those resolved, texts with a body: a publisher that withholds the
    # text lets PMC return front matter only, which resolves and says nothing.
    body_scan_with_body: int | None = None
    body_scan_promoted: int | None = None
    # The supplement scan: rejected papers whose body names a gene and no
    # variant, those whose supplements could be asked for, and those it kept.
    supplement_scan_requested: int | None = None
    supplement_scan_resolved: int | None = None
    supplement_scan_promoted: int | None = None
    # The full-text search ("" when not asked), its hits, and those no other source found.
    fulltext_query: str | None = None
    fulltext_hits: int | None = None
    fulltext_only: int | None = None
    # Open papers asked about on their passages, by answer, and the kept ones to be extracted last.
    passages_answers: dict[str, int] | None = None
    extract_last: int | None = None
    named_pmids: list[str] | None = None  # `--pmid`: the only papers this run asked for
    pubtator_export_requested: int | None = None
    pubtator_export_resolved: int | None = None
    text_affecting: dict[str, float] | None = None
    pmid_lookup_resolved: int | None = None
    ledger_events: int | None = None
    discovery_slices: int | None = None
    discovery_slices_sealed: int | None = None
    supplement_files_parsed: int | None = None
    # Usable bundles by where they came from (pmc_s3, europepmc), so a change of
    # source that changes the assembled text is visible in the manifest.
    supplement_bundles_by_source: dict[str, int] | None = None
    figures_transcribed: int | None = None
    figure_vision_calls: int | None = None
    figure_vision_tokens: dict[str, int] | None = None
    figure_cache_hits: int | None = None
    # Every Claude call the fetch paid for, triage and figures together, priced
    # per attempt; cached and replayed answers cost nothing.
    claude_spend_usd: float | None = None
    budget_usd: float | None = None
    triage_deferred_by_budget: int | None = None
    # First-author countries recorded this run: asked against resolved, and
    # the papers whose metadata no lookup supplied.
    affiliations: dict[str, int] | None = None
    full_text_failed: int | None = None
    network_requests: int = 0
    cache_hits: int = 0
    rate_limiter_slept_s: float = 0.0


class TriageLabel(Row):
    """`borderline` is a real class, not a hedge: it marks a paper where the
    gate's decision is defensible either way, so a disagreement there is not
    counted as an error."""

    label: str                 # yes | no | borderline
    note: str = ""


class TriageLabels(Row):
    """Hand-assigned ground truth for the triage gate: one document, written
    once by a person, so JSON rather than JSONL. 20 papers, 5 yes, 14 no, 1
    borderline, assigned against the snapshot named here."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    about: str = Field(alias="_about")
    snapshot: str | None = None
    labels: dict[str, TriageLabel]


class ReviewRow(Row):
    """Legacy: one flagged record from the retired spot-check queue.

    The verb that wrote a snapshot's `review.jsonl` was replaced by `labels`,
    and nothing reads these files. The model stays so the files older snapshots hold still
    validate; it does not describe anything written today.
    """

    pmid: str
    record_key: str
    citation: str = ""
    gene: str = ""
    as_written: str = ""
    hgvs_c: str = ""
    hgvs_p: str = ""
    n_probands: int | None = None
    n_families: int | None = None
    confidence: str = ""
    flagged_because: str = ""
    verdict: str = ""
    problem: str = ""
    refuting_quote: str = ""
    proposed_n_probands: int | str = ""
    quote_1: str = ""
    CURATOR_VERDICT: str = ""
    CURATOR_NOTE: str = ""


# ------------------------------------------------------------------ labels

JUDGMENTS = ("ok", "not_a_carrier_record", "duplicate", "unresolvable")
# Questions a person may abstain on, one by one: an abstained answer is left out
# of the score rather than guessed. `variant` is the "gene and variant right?" question.
ABSTAINABLE = ("variant", "n_probands", "n_families", "inh_de_novo_confirmed", "inh_inherited",
               "phenotype_systems", "same_family_as_prior_report")
# Free text a person types into a tracked file: a comment, never a passage.
NOTE_MAX = 200


class LabelSample(Row):
    """What the person is asked to review, drawn once with a recorded seed.

    `published` is every record the release held when drawn, in a seeded random
    order, so a review stopped part way is still a random sample of it.
    `unpublished` follows: records of the recall papers first, so recall is not
    held back by the end of the queue, then figure-sourced ones, then the rest.
    `recall_pmids` are papers read in full, stratified on whether Claude found
    any record. `eligible` maps every extracted paper to the text hash it was
    drawn from.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    about: str = Field(alias="_about")
    seed: int
    published: list[str]
    unpublished: list[str]
    recall_pmids: list[str]
    recall_strata: dict[str, list[str]]
    eligible: dict[str, str]
    written_at: str


class RecordLabelRow(Row):
    """A person's reading of one record, entered without seeing Claude's values.

    Errors are not stored: `labels score` derives them by comparing these fields
    with the record. `fields_digest` hashes the record's judged fields as shown,
    since `record_key` leaves `phenotype_systems` out. The counts and phenotypes
    are required only when the judgment is `ok`: for anything else there is no
    carrier record for them to describe. A question in `abstained` was read
    and left undecided: its field is null and the score leaves it out.
    """

    pmid: str
    record_key: str
    text_sha256: str
    prompt_version: str
    fields_digest: str
    variant_ok: bool | None
    hgvs_fix: str = Field(default="", max_length=NOTE_MAX)
    n_probands: int | None = Field(default=None, ge=0)
    n_families: int | None = Field(default=None, ge=0)
    inh_de_novo_confirmed: int | None = Field(default=None, ge=0)
    inh_inherited: int | None = Field(default=None, ge=0)
    phenotype_systems: list[str] | None = None
    same_family_as_prior_report: bool | None = None
    abstained: list[Literal[ABSTAINABLE]] = []
    judgment: Literal[JUDGMENTS]
    note: str = Field(default="", max_length=NOTE_MAX)
    annotated_at: str
    written_at: str


MISS_MAX = 120  # a designation, not a sentence


class LabelMiss(Row):
    """A variant the person found that no record covers. `as_written` is the
    designation as the text writes it, never a sentence; offsets are code
    points, located by `col4a1a2-dev labels import`, never typed."""

    as_written: str = Field(max_length=MISS_MAX)
    start: int
    end: int
    region: str
    offered: bool   # one of the paper's candidate strings (variant-like text or a challenge report); not shown to the person
    reported: bool  # one the current challenge listed as missed


class MissedLabelRow(Row):
    """Every miss in one paper as of one labelling. The newest row per paper
    wins, so a miss the person removes is removed here too."""

    pmid: str
    text_sha256: str
    misses: list[LabelMiss]
    # Records of this paper the person also found, searching without seeing
    # Claude's list: how thoroughly the paper was read, beside what Claude missed.
    found_records: list[str] = []
    # What the person typed for each entry that matched a record, so the match
    # can be redone when matching improves. Absent on rows imported before
    # 2026-12-08, whose matched entries were not kept.
    found_as_written: list[str] | None = None
    n_reported: int  # distinct variants the challenge reported missed that occur in the text
    annotated_at: str
    written_at: str


class PaperLabelRow(Row):
    """Whether a recall paper was read in full. Written after its misses, so a
    paper is never marked reviewed with its misses unrecorded."""

    pmid: str
    text_sha256: str
    complete: bool
    note: str = Field(default="", max_length=NOTE_MAX)
    annotated_at: str
    written_at: str


class PageQuote(Row):
    quote: str
    context: str = Field(description="The paragraph around the quote, at most about 1200 characters; "
                                     "empty when the quote does not ground")
    table_caption: str = Field(default="", description="When the quote is a table row: the table's caption, if any")
    table_header: str = Field(default="", description="When the quote is a table row: the table's first row, "
                                                      "cells separated by ' | '; empty otherwise")
    table_row: str = Field(default="", description="When the quote is a table row: the whole source row or rows "
                                                   "it falls in, which the page lines up against the header")


class PageRecord(Row):
    """One record to label. Claude's counts, inheritance and phenotypes are
    deliberately absent: the person enters them blind."""

    record_key: str
    queue: Literal["published", "unpublished"]
    position: int = Field(description="Index in the sample's queue, published records first")
    pmid: str
    citation: str
    pmc_url: str
    pubmed_url: str
    gene: str
    as_written: str
    hgvs_c: str
    hgvs_p: str
    figure_sourced: bool
    abstract_only: bool
    quotes: list[PageQuote]


class PagePaper(Row):
    pmid: str
    citation: str
    pmc_url: str
    pubmed_url: str
    scope: Literal["abstract", "full_text"] = Field(description="What Claude read: the abstract only, or the "
                                                                "full text; misses are sought in that much")


class LabelsPage(Row):
    """The review page's data, written by `labels export` to data/review/ (never
    tracked: it holds evidence quotes with a paragraph of context each)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    about: str = Field(alias="_about")
    generated_from: str = Field(description="The sample's written_at")
    judgments: list[str]
    records: list[PageRecord]
    papers: list[PagePaper]


def _aware_iso(v: str) -> str:
    import datetime as dt

    if dt.datetime.fromisoformat(v).tzinfo is None:
        raise ValueError("needs a time zone, e.g. 2026-12-03T10:00:00Z")
    return v


# An ISO 8601 timestamp with a zone, kept as the string given; labels are
# ordered by it, and a naive time cannot be compared with an aware one.
AwareDatetimeStr = Annotated[str, AfterValidator(_aware_iso)]


class LabelsFileRecord(Row):
    """A person's entry for one record, as the review page saves it."""

    record_key: str
    judgment: Literal[JUDGMENTS]
    variant_ok: bool | None
    hgvs_fix: str = ""
    n_probands: int | None = Field(default=None, ge=0)
    n_families: int | None = Field(default=None, ge=0)
    inh_de_novo_confirmed: int | None = Field(default=None, ge=0)
    inh_inherited: int | None = Field(default=None, ge=0)
    phenotype_systems: list[str] | None = None
    same_family_as_prior_report: bool | None = None
    abstained: list[Literal[ABSTAINABLE]] = []
    note: str = ""
    annotated_at: AwareDatetimeStr


class LabelsFilePaper(Row):
    """A person's reading of one recall paper, as the review page saves it."""

    pmid: str
    complete: bool
    note: str = ""
    # Every COL4A1 or COL4A2 variant the person found, without seeing Claude's
    # list; `col4a1a2-dev labels import` matches each to a record or keeps it as a miss.
    found: list[str] = []
    annotated_at: AwareDatetimeStr


class LabelsFile(Row):
    """What the review page saves and `col4a1a2-dev labels import` reads. An input, not a
    file we write, so it has no entry in MODELS."""

    records: list[LabelsFileRecord] = []
    papers: list[LabelsFilePaper] = []


class ApiResponse(Row):
    """One archived Claude response, written by `extract/llm.py` before parsing.

    `batch_id` is set when the answer came through a batch (`extract/batch.py`);
    a batch refusal is archived under `<digest>-batch-refusal`, so it is paid
    for on the books but never replays as the answer to the request.
    `request` summarises the call (prompt version, input hash, pmid) in place
    of the request text, which the snapshot already holds. `response` is the
    API's message as returned, thinking included.
    """

    digest: str
    written_at: str
    site: Literal["extract", "triage", "figure", "challenge", "passages"]
    requested_model: str
    effort: str | None
    max_tokens: int
    betas: list[str]
    batch_id: str | None = None  # answered through the Message Batches API, billed at half price
    request: Loose
    response: Loose


class SupplementScanRow(Row):
    """What the supplement scan found in one paper's tables (`supplement_scan.py`); a cache, never published."""

    pmcid: str
    scan_version: int
    written_at: str
    n_files_read: int
    n_files_unread: int
    n_units: int
    units: list[str]


class SurveyPair(Row):
    """One (variant, cited paper) pair from a survey's table, and what our records make of it."""

    survey: str
    gene: str | None
    as_written: str
    c: str | None
    p: str | None
    alt_c: str | None
    rs: str | None
    cnv: bool
    ref_label: str | None
    ref_citation: str
    pmid: str
    resolved_by: str
    category: str
    text_kind: Literal["full_text", "abstract_only", "title_only", "unknown"] | None
    matched_record: str | None
    hand_check: str | None
    in_ledger: bool
    title: str | None
    found_in_extracted_text: list[str]
    pool_key: list[str]


class SurveyAudit(Row):
    """`col4a1a2-dev survey`: three surveys' variant tables against our current records.

    Written to data/validation/survey/ (gitignored). Holds designations and
    citations only; `pairs` is the evidence, the rest tallies it.
    """

    about: str
    extract_model: str
    n_current_extractions: int
    surveys: dict[str, Loose]
    pooled: Loose
    top_missing_texts: list[Loose]
    unresolved_refs: list[Loose]
    pairs: list[SurveyPair]


class BatchRequest(Row):
    """One request in a batch: what `llm.call` would have archived it under."""

    digest: str
    site: Literal["extract", "triage", "figure", "challenge", "passages"]
    requested_model: str
    effort: str | None
    max_tokens: int
    request: Loose


class BatchState(Row):
    """One batch sent through the Message Batches API, kept so a killed run resumes.

    Written to `data/cache/batches/<id>.batch.json` once the batch exists.
    `outcomes` holds every request that did not come back as an answer
    (`refused`, `errored`, `canceled`, `expired`), so a run that restarts after
    collecting still sends those synchronously instead of batching them again.
    `results_expired` marks a batch whose results were gone (29 days) when
    collected; its requests are batched again.
    """

    id: str
    created_at: str
    collected: bool
    collected_at: str | None = None
    requests: dict[str, BatchRequest]
    outcomes: dict[str, Literal["refused", "errored", "canceled", "expired"]] = {}
    results_expired: bool = False


class BatchSubmitting(Row):
    """Written just before a batch is created and removed once its state is saved.

    A marker that outlives its run means a batch may exist that no state file
    names; its requests are not batched again until a person has checked the
    Console and removed the marker (`extract/batch.py`).
    """

    created_at: str
    digests: list[str]


class BundleMarker(Row):
    """A supplementary-file bundle fetched whole: written last into its directory under data/cache/, so
    members without a marker mean an interrupted fetch (`supplements.write_members`)."""

    status: int
    bytes: int
    members: int
    # Markers written before 2026-12-12 have neither of these; they stay valid, read as Europe PMC's.
    n_unmatched_members: int = 0
    skip_reason: str | None = None
    source: str = Field(default="europepmc", description="europepmc or pmc_s3: where the bundle came from")


class ClinvarSubmission(Row):
    """One laboratory's submission on one variation. Facts of it, and at most one sentence of its comment."""

    scv: str = Field(description="Submission accession, without its version")
    submitter: str
    classification: str = Field(description="The submitter's own classification, as ClinVar words it")
    evaluated: str = Field(description="When the submitter last evaluated it, YYYY-MM-DD; empty if not given")
    review_status: str
    pmids: list[str] = Field(description="PubMed IDs the comment names")
    observed: list[str] = Field(default_factory=list, description="Of those, the ones named in a sentence saying the "
                                                                  "variant was seen in people")
    named: list[str] = Field(description="Papers the comment names by author and year, e.g. `Gould 2005`")
    unreported: str = Field(description="The sentence of the comment saying the variant is not in the literature, "
                                        "verbatim; empty if none. The submitter's words. Never kept from a submitter "
                                        "whose text has its own copyright (OMIM, GeneReviews)")


class ClinvarRow(Row):
    """One ClinVar variation in COL4A1 or COL4A2, on GRCh38, as one weekly bulk file had it.

    Appended only when the variation is new, changed or gone (`present`
    false), so the file in order is ClinVar's diff for our genes between the releases fetched
    (`col4a1a2.clinvar`). ClinVar's words, on its terms (`docs/sources.md`), except what is
    parsed out of a submission's comment (`clinvar.PARSED`), which is our reading of it.
    """

    clinvar_release: str = Field(description="Last-Modified date of the bulk file, YYYY-MM-DD")
    variation_id: str
    allele_id: str
    gene: str
    name: str = Field(description="ClinVar's name, e.g. NM_001845.6(COL4A1):c.2263G>A (p.Gly755Arg)")
    variant_type: str
    classification: str = Field(description="ClinicalSignificance, as ClinVar words it")
    review_status: str
    stars: int = Field(ge=0, le=4)
    n_submitters: int
    last_evaluated: str
    grch38: str = Field(description="chrom:pos:ref/alt in VCF form, forward strand; empty when ClinVar gives none")
    hgvs_c: str
    hgvs_p: str
    present: bool = Field(description="False on the row that records the variation leaving ClinVar's file")
    citations: list[str] | None = Field(default=None, description="Papers ClinVar links to the variation: PMID:..., "
                                                                  "PMC... or NBK...; null on a row written before "
                                                                  "they were read, never when there are none")
    submissions: list[ClinvarSubmission] | None = Field(default=None, description="Every submission on the "
                                                        "variation; null on a row written before they were read")
    written_at: str


class ClinvarManifest(Row):
    """What one `clinvar fetch` run read and wrote, beside the bulk file in data/clinvar/<release>/."""

    clinvar_release: str
    url: str
    fetched: bool = Field(description="False when the release was already on disk")
    bytes: int
    rows_read: int
    gene_rows: dict[str, int]
    companions: dict[str, str] = Field(default_factory=dict, description="The citation and submission files read "
                                                                         "with it, and the date of each")
    companion_rows: dict[str, int] = Field(default_factory=dict, description="Rows read from each of them")
    n_cited: int | None = Field(default=None, description="Of our genes' variations, those with a citation")
    n_submitted: int | None = Field(default=None, description="Of our genes' variations, those with a submission")
    appended: dict[str, int] = Field(description="new, changed, extended (a field read for the first time), "
                                                 "reread (only our reading of a comment differs), "
                                                 "unchanged and removed variations")
    variants_requested: int = Field(description="Rows of the variants table, released and held back alike")
    variants_matched: dict[str, int] = Field(description="Matched rows by how (coding, position, protein)")
    written_at: str


class RetractionRow(Row):
    """A paper's retraction status as Europe PMC records it, for a paper with extraction records.

    Appended the first time a paper is checked and whenever its status changes
    (`col4a1a2.withdrawn`); a later miss never overwrites a status Europe PMC
    gave. A paper with a row was checked, and the file in order is the history. Europe PMC's words: its publication types and
    comment-correction links, nothing of ours.
    """

    pmid: str
    status: Literal["retracted", "concern", "none", "unresolved"] = Field(
        description="retracted: a Retracted Publication, or linked to a retraction notice; concern: an expression "
                    "of concern and no retraction; none: neither; unresolved: Europe PMC returned no record")
    pub_types: list[str] = Field(description="Europe PMC's pubType list, verbatim")
    corrections: list[str] = Field(description="Europe PMC's comment-correction links, as '<type> <id or reference>'")
    written_at: str


class RetractionsManifest(Row):
    """What the last `papers retractions` run asked Europe PMC and what came back; each run rewrites it."""

    requested: int = Field(description="Extracted papers asked about")
    resolved: int = Field(description="Of those, how many Europe PMC returned a record for")
    statuses: dict[str, int] = Field(description="Current status of the papers asked about, by status")
    appended: int = Field(description="Rows this run appended to retractions.jsonl")
    network_requests: int
    cache_hits: int
    written_at: str


# A hand-written date must still sort as a date: "data as of" is the newest stamp, compared as text.
ISO_STAMP = r"^\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?$"


class SuppressedPaper(Row):
    pmid: str = Field(pattern=r"^\d+$")
    reason: str = Field(min_length=1, description="Why the paper's records were taken out, e.g. an author's or a "
                                                  "patient's request, briefly; never a person's name")
    written_at: str = Field(pattern=ISO_STAMP, description="When, as an ISO date or timestamp (YYYY-MM-DD...)")


class SuppressedDoc(Row):
    """Papers whose records the release leaves out on request: written by a person, read by `release build`."""

    papers: list[SuppressedPaper]

    @model_validator(mode="after")
    def _one_entry_per_paper(self):
        seen = [p.pmid for p in self.papers]
        dup = sorted({p for p in seen if seen.count(p) > 1})
        if dup:
            raise ValueError(f"a paper is listed more than once: {', '.join(dup)}")
        return self


class NormalizedRow(Row):
    """Ensembl's answer to one normalization query. Append-only; newest per `query_key` wins.

    Only coordinates, HGVS and consequence terms are kept. Co-located variants,
    SIFT, PolyPhen and every plugin score stay out: some carry third-party
    terms, and none is needed to key a variant.
    """

    query_key: str
    kind: Literal["hgvs_c", "hgvs_p", "genomic"]
    gene: str
    notation: str
    transcript_id: str
    # Set only on coordinates asked on one build: the build the designation states, or the one its paper's
    # other records show (`normalize.paper_build`).
    assembly: Literal["GRCh37", "GRCh38"] | None = None
    # True when `assembly` is the build the designation states, by a RefSeq chromosome accession
    # (NC_000013.11 is GRCh38) or a label ("hg19", "[GRCh38]"), not one taken from the paper's other records.
    build_stated: bool | None = None
    ensembl_release: int | None
    status: Literal["ok", "rejected"]
    error: str
    build_inferred: Literal["GRCh37", "GRCh38", "ambiguous", "neither"] | None
    chrom: str
    start: int | None
    end: int | None
    allele_string: str
    hgvs_c: str
    hgvs_p: str
    consequence: list[str]
    written_at: str


# ClinVar's own statement, which travels with its classifications wherever they are published: the column's
# description here, and the Sources page and README (`publish.sources`).
CLINVAR_CAVEAT = ("ClinVar states that its data are not intended for direct diagnostic use or medical "
                  "decision-making without review by a genetics professional, and that NIH does not independently "
                  "verify the submitted information.")


class ClinvarMatch(Row):
    """ClinVar's record of a variant: its words, beside the literature's."""

    match: Literal["coding", "position", "protein"] = Field(
        description="How the variant was matched to ClinVar: coding (the same coding change), position (the same "
                    "GRCh38 substitution), or protein (a variant known only by its protein change, matched to "
                    "every ClinVar variation with that change); empty when no ClinVar record was found, "
                    "which includes a variant that could not be normalized and so was never looked up, and a "
                    "ClinVar record spanning more than one gene, which is not read")
    variation_ids: list[str] = Field(description="ClinVar VariationIDs matched")
    classification: str = Field(description="ClinVar's own classification of the matched variations, as ClinVar "
                                            "words it; never ours. " + CLINVAR_CAVEAT)
    stars: int = Field(description="ClinVar's review status as stars (0 to 4), the best among the matched "
                                   "variations; empty when unmatched")


class ClinvarStatement(Row):
    """One laboratory's statement, in its submission to ClinVar, that it found no report of a variant."""

    scv: str = Field(description="The submission's accession, as in submissions")
    variation_id: str = Field(description="The ClinVar variation it was submitted on")
    submitter: str = Field(description="The laboratory that submitted it")
    evaluated: str = Field(description="When it last evaluated the variant, YYYY-MM-DD; empty if not given")
    sentence: str = Field(description="Its sentence, verbatim")
    scope: Literal["literature", "patients", "as_pathogenic"] = Field(
        description="What it says was not found: any report in the literature; a report in people with a related "
                    "condition; or a report calling the variant pathogenic or benign. A paper can fall outside the "
                    "last two and leave the statement true")
    paper_was_out: bool | None = Field(description="This paper was first published before that evaluation; null if "
                                                   "either date is missing, on a protein-only match, where the "
                                                   "statement may be about another nucleotide change, or when the "
                                                   "paper's change is somatic")


class ClinvarSubmitted(Row):
    """One submission on a variant, as the release shows it: who classified it, as what, and when."""

    scv: str = Field(description="Submission accession, without its version")
    variation_id: str = Field(description="The ClinVar variation it was submitted on")
    submitter: str
    classification: str = Field(description="The submitter's own classification, as ClinVar words it")
    evaluated: str = Field(description="When it was last evaluated, YYYY-MM-DD; empty if not given")


class ClinvarLink(ClinvarMatch):
    """Whether ClinVar's record of the variant knows this paper."""

    knows_paper: bool | None = Field(description="ClinVar links this paper to the variant, or a submission's comment "
                                                 "names it; false is a gap in ClinVar's citations, not evidence "
                                                 "about the variant. Empty if ClinVar's citations were not read")
    reporting_papers: int | None = Field(description="Of the papers ClinVar knows for the variant, those with an "
                                                     "extracted record of it here, current or earlier, held "
                                                     "back or not. Submissions "
                                                     "also cite guidelines and papers on other variants, which are "
                                                     "not counted")
    unchecked_papers: int | None = Field(description="Of the papers ClinVar knows for the variant, those that may "
                                                     "report it and that we cannot rule out: not read in full "
                                                     "here, or named by a submission as reporting it")
    submissions: list[ClinvarSubmitted] = Field(description="Every submission on the variant, newest evaluation "
                                                            "first: who, their classification, and when. Authors and "
                                                            "their laboratories submit their own cases, so one can "
                                                            "be of the same patient as the paper")
    unreported: list[ClinvarStatement] = Field(description="Submissions saying they found no report of the variant: "
                                                           "who, when last evaluated, their sentence, its scope, "
                                                           "and whether this paper was out by then. Most mean no "
                                                           "report in people with a related condition, which this "
                                                           "paper need not contradict. The sentences are the "
                                                           "submitters' own, not CC BY")


class LicenseRow(Row):
    """The license Europe PMC records for a paper with extraction records (`col4a1a2.licenses`).

    Appended the first time a paper is asked about and whenever the answer
    changes, so the newest row per PMID is its license.
    """

    pmid: str
    resolved: bool = Field(description="Europe PMC returned a record for the PMID")
    license: str = Field(description="Europe PMC's license field, verbatim; empty when it records none")
    written_at: str


class LicensesManifest(Row):
    """What the last `papers licenses` run asked Europe PMC and what came back; each run rewrites it."""

    requested: int = Field(description="Extracted papers asked about")
    resolved: int = Field(description="Of those, how many Europe PMC returned a record for")
    licenses: dict[str, int] = Field(description="Papers asked about, by current license")
    appended: int = Field(description="Rows this run appended to licenses.jsonl")
    network_requests: int
    cache_hits: int
    written_at: str


class EvidenceRow(Row):
    """One published record: a variant reported in carriers in one paper."""

    record_key: str = Field(description="Stable key: PMID, position in the paper's records, and a short content hash")
    pmid: str = Field(description="PubMed ID of the paper the record comes from")
    pmcid: str = Field(description="PubMed Central ID of the paper, if it has one; abstract_only says whether "
                                   "its full text was read")
    doi: str = Field(description="DOI of the paper, if known")
    citation: str = Field(description="Short citation: first author, journal, year, PMID, DOI")
    year: str = Field(description="Year of first publication")
    paper_type: str = Field(description="case_report, case_series, cohort, review, functional or other, as "
                                        "assigned at extraction; reviews are pointers and contribute no counts "
                                        "to the variants table")
    gene: str = Field(description="COL4A1 or COL4A2")
    variant_as_written: str = Field(description="The variant exactly as the paper writes it, or the paper's own phrase "
                                                "where it never names it (variant_as_written is then in unsettled)")
    variant_hgvs_c: str = Field(description="Coding-DNA HGVS if the paper gives it or it is unambiguous; empty if not")
    variant_hgvs_p: str = Field(description="Protein HGVS if the paper gives it; empty if not")
    variant_transcript: str = Field(description="Reference transcript the paper names; empty if none")
    variant_type: str = Field(description="missense_glycine, missense_other, splice, nonsense, frameshift, "
                                          "inframe_indel, intronic, utr, deletion_cnv (a copy-number loss or other "
                                          "rearrangement), duplication_cnv (a copy-number gain) or other; empty if "
                                          "the paper does not say enough to tell")
    variant_origin: str = Field(description="germline (the person carries it, mosaic carriers included) or somatic "
                                            "(found only in a tumor or lesion; held back); empty if not stated")
    variant_zygosity: str = Field(description="heterozygous, homozygous or compound_heterozygous (two variants of the "
                                              "same gene, one on each copy) in the probands; empty if not stated or "
                                              "if they differ")
    n_tested: int | None = Field(description="Everyone the study screened or sequenced. Like every count here, 0 "
                                             "means the paper says there were none, and empty means there is no "
                                             "count: the paper does not state it (not_stated) or the review could "
                                             "not settle it (unsettled)")
    n_families: int | None = Field(description="Kindreds with the variant in this paper; empty for most cohorts, "
                                               "which list carriers without kindreds")
    n_carriers: int | None = Field(description="Everyone in this paper who carries the variant, relatives included")
    n_carriers_unaffected: int | None = Field(description="Carriers the paper says are unaffected or asymptomatic")
    n_probands: int | None = Field(description="Unrelated index cases carrying the variant in this paper, one per family")
    n_probands_de_novo_confirmed: int | None = Field(description="Probands whose variant is de novo with both parents "
                                                                 "tested. The three routes are empty together when "
                                                                 "the paper gives none; probands in none of them "
                                                                 "are ones whose route it does not give")
    n_probands_de_novo_assumed: int | None = Field(description="Probands called de novo without parental testing "
                                                               "described")
    n_probands_inherited: int | None = Field(description="Probands who inherited the variant from a parent")
    variant_id: str = Field(description="The record's row in the variants table; empty if it has none, because the "
                                        "variant could not be normalized or the review could not settle which "
                                        "variant it is or that a person carries it")
    variant_key: str = Field(description="One spelling per variant, from Ensembl VEP: coding-DNA HGVS on the "
                                         "reference transcript (NM_001845.6, NM_001846.4), else the verified "
                                         "protein change; empty if it could not be resolved")
    key_level: str = Field(description="coding, protein (the paper gives only a protein change; its reference "
                                       "residue is verified), or none")
    protein_key: str = Field(description="Protein HGVS on the reference protein, as VEP translates it")
    grch38: str = Field(description="GRCh38 chromosome:position:reference/alternate on the forward strand, as VEP places it")
    normalization_flags: str = Field(description="Why normalization disagrees with the paper, comma-separated "
                                                 "(c-p-mismatch: VEP's translation of the coding change or "
                                                 "coordinates is not the paper's protein change): "
                                                 "reference-mismatch, c-p-mismatch, vep-rejected, transcript-other, "
                                                 "build-inferred-grch37, build-ambiguous (bare coordinates whose "
                                                 "reference base matches both builds), build-from-paper-grch37 or "
                                                 "-grch38 (such coordinates placed on the build the paper's other "
                                                 "coordinates show), not-normalized; empty if none")
    phenotype_systems: str = Field(description="Organ systems affected in at least one carrier, comma-separated: "
                                               "cerebrovascular, small_vessel, renal_hanac, ocular, muscle, epilepsy, "
                                               "developmental, cardiac, other. As extracted: the review does not "
                                               "check phenotypes")
    phenotype_details: str = Field(description="The phenotype as reported, including age at onset if stated")
    reported_classification: str = Field(description="The authors' own classification, verbatim; empty if none. "
                                                     "An excerpt under the article's copyright, not CC BY")
    reported_function: str = Field(description="One-sentence summary of functional work on the variant in this paper; "
                                               "machine-written, not a quote")
    reported_family_before: str = Field(description="yes if the paper says this family or proband was reported before, "
                                                    "so counts may overlap with that paper; no if it says they were "
                                                    "not; empty if it does not say")
    evidence_quotes: list[str] = Field(description="Verbatim sentences from the paper supporting the record; "
                                                   "joined with ' | ' in the CSV. Excerpts under the article's "
                                                   "copyright, not CC BY")
    evidence_notes: str = Field(description="The extractor's notes for a curator: how a count was reached, what is "
                                            "ambiguous, where the family was reported before. Machine-written")
    quotes_grounded: bool = Field(description="Every quote was found verbatim in the paper's text")
    figure_sourced: bool = Field(description="The record rests on a machine transcription of a figure, or its variant is "
                                             "named only there")
    abstract_only: bool | None = Field(description="The paper's full text was not available, so the record was "
                                                   "read from its title and abstract alone; empty if not recorded")
    article_license: str = Field(description="The article's license as Europe PMC records it, such as cc by or "
                                             "cc by-nc-nd: the terms of evidence_quotes and "
                                             "reported_classification, never of clinvar_unreported, which is a "
                                             "laboratory's. Empty when it records none or the paper was not "
                                             "checked, which is not permission. Check the article before reusing")
    reviewer_verdict: str = Field(description="Outcome of the adversarial review, checked against the text: upheld, "
                                              "disputed, unverifiable (nothing is wrong, but the text does not settle "
                                              "every field), not a carrier finding, dispute not grounded, or not "
                                              "reviewed")
    reviewer_problem: str = Field(description="The reviewer's explanation, if it disputed the record or judged it no "
                                              "carrier finding")
    completeness: str = Field(description="complete (upheld by the review, nothing flagged), partial (the review found "
                                          "nothing wrong, but could not settle the fields in unsettled), or "
                                          "held_back (only under --all)")
    unsettled: str = Field(description="Fields the review could not settle, comma-separated. Each is published empty, "
                                       "never 0; inheritance is the three n_probands_ routes. The exceptions are "
                                       "gene, variant_as_written and evidence_quotes, shown as extracted: a record "
                                       "with one of them here may not be this variant in a carrier, and is left "
                                       "out of the variants table. Empty for a complete record")
    not_stated: str = Field(description="Count columns published empty because the paper does not state them, "
                                        "comma-separated. Not a review finding: a complete record can have them")
    review_flags: str = Field(description="What holds the record back, comma-separated: figure-sourced, "
                                          "ungrounded-quote, disputed, not a carrier finding, duplicate, title_only, "
                                          "somatic, person-rejected, retracted or removed_on_request; "
                                          "always empty in the default release, only filled under --all")
    extracted_by: str = Field(description="The model that extracted the record")
    prompt_version: str = Field(description="Version of the extraction prompt")
    extracted_at: str = Field(description="When the record was extracted (UTC)")
    clinvar: ClinvarLink | None = Field(default=None, description="ClinVar's record of this record's variant, and "
                                                                  "whether it knows this paper; null when none was "
                                                                  "found, or when the variant could not be "
                                                                  "normalized (empty variant_key) and so was "
                                                                  "never looked up")


# Below this, `n_tested` describes a clinical series; at or above it, a
# population screen. 187 of 435 probands came from 5 such records in the first
# full run (`docs/measurements.md`). Here, beside the column it defines, rather
# than in the module that uses it (AGENTS.md's rule for tunables): the column's
# description states it, and `publish.variants` counts with it.
SCREEN_MIN = 1000


class VariantRow(Row):
    """One variant across every paper that reports it, with counts as a range rather than a merge."""

    variant_id: str = Field(description="The grouping key: protein HGVS on the reference protein, or coding-DNA "
                                        "HGVS on the reference transcript when there is no protein change")
    gene: str = Field(description="COL4A1 or COL4A2")
    grouped_by: str = Field(description="protein or coding: which key the records were grouped on")
    protein_position: int | None = Field(description="Residue the variant falls at: from its protein change, or "
                                                     "its coding position divided by three (splice and intronic "
                                                     "changes); empty in an untranslated region. Rows are in this "
                                                     "order")
    coding_keys: list[str] = Field(description="Every coding-DNA change in the group; several mean different "
                                               "nucleotide changes with the same protein consequence")
    grch38: list[str] = Field(description="GRCh38 positions of the coding changes, forward strand, as Ensembl VEP places them")
    variant_class: str = Field(description="Where the change falls and what it does to the protein, derived from "
                                           "variant_id: repeat_glycine (a glycine of the Gly-X-Y repeat), "
                                           "helix_missense (any other substitution in the triple-helical region), "
                                           "nc1_missense, truncating (nonsense or frameshift), splice (as reported, or at a splice site), "
                                           "utr or other. A description, not a prediction of severity")
    variant_types: list[str] = Field(description="Variant types assigned at extraction, from the papers' wording. "
                                                 "missense_glycine is any replaced glycine, in the repeat or not")
    n_records: int = Field(description="Evidence records in the group")
    n_papers: int = Field(description="Papers reporting the variant, reviews included")
    n_primary_papers: int = Field(description="Papers reporting the variant that are not reviews")
    completeness: str = Field(description="The review's grade: complete (every record complete), variant_only (no "
                                          "paper's proband count could be settled, so the counts below are empty "
                                          "of evidence), or partial (anything between, and under --all any "
                                          "variant with held-back records). A count a paper does not state leaves "
                                          "a variant complete; see n_papers_not_stated")
    n_papers_unsettled: int = Field(description="Papers, not reviews, left out of the proband range because the "
                                                "review could not settle the count, or could not settle n_tested "
                                                "where the paper may be a screen. Read the range as at least")
    n_papers_not_stated: int = Field(description="Papers, not reviews, left out of the proband range because they "
                                                 "do not state the count; a paper with records of both kinds counts "
                                                 "here and in n_papers_unsettled. Read the range as at least")
    n_papers_unsettled_families: int = Field(description="As n_papers_unsettled, for the family range")
    n_papers_not_stated_families: int = Field(description="As n_papers_not_stated, for the family range: mostly "
                                                          "cohorts listing carriers without kindreds")
    probands_min: int | None = Field(description="Fewest distinct probands in clinical reports: the largest single "
                                                 "paper's count, as if every other report re-described its "
                                                 "patients. Empty when no clinical paper gives a settled count")
    probands_max: int | None = Field(description="Most distinct probands in clinical reports: every paper "
                                                 "independent, except records a paper says were reported before. "
                                                 "Empty when no clinical paper gives a settled count")
    families_min: int | None = Field(description="As probands_min, for families")
    families_max: int | None = Field(description="As probands_max, for families")
    screened_carriers: int | None = Field(description=f"Carriers found by screening at least {SCREEN_MIN:,} people "
                                                      "(cohorts and biobanks), counted apart from clinical probands; "
                                                      "0 when no screen reports the variant, empty when screens do "
                                                      "and none of their counts was settled")
    n_screens_uncounted: int = Field(description="Screens reporting the variant whose carrier count the review "
                                                 "could not settle, left out of screened_carriers")
    papers_de_novo_confirmed: int = Field(description="Papers reporting at least one de novo case with both "
                                                      "parents tested")
    papers_de_novo_assumed: int = Field(description="Papers calling at least one case de novo without parental "
                                                    "testing described")
    papers_inherited: int = Field(description="Papers reporting at least one case inherited from a parent")
    n_papers_unsettled_inheritance: int = Field(description="Papers, reviews excluded, with a record whose "
                                                            "inheritance the review could not settle, left out of "
                                                            "papers_de_novo_confirmed, papers_de_novo_assumed and "
                                                            "papers_inherited. Read those as at least")
    records_prior_report: int = Field(description="Records whose paper says the family was reported before")
    papers_functional: int = Field(description="Papers describing functional work on the variant")
    phenotype_systems: str = Field(description="Organ systems affected in at least one carrier in any paper, "
                                               "comma-separated")
    first_year: str = Field(description="Year of the earliest report")
    last_year: str = Field(description="Year of the latest report")
    pmids: list[str] = Field(description="Every paper in the group")
    pointer_pmids: list[str] = Field(description="Reviews in the group: pointers to the literature, never counts")
    normalization_flags: str = Field(description="Normalization flags raised on any record in the group")
    clinvar: ClinvarMatch | None = Field(default=None, description="ClinVar's record of the variant; null when "
                                                                   "none was found")


class LiteratureRow(Row):
    """One paper considered by the watcher, and what became of it."""

    pmid: str = Field(description="PubMed ID; empty for a candidate identified another way")
    identity: str = Field(description="Stable identity: the PMID, else the DOI, else a title hash")
    doi: str = Field(description="DOI, if known")
    title: str = Field(description="Title as indexed")
    journal: str = Field(description="Journal")
    first_pub_date: str = Field(description="Date of first publication")
    citation: str = Field(description="Short citation")
    open_access: bool | None = Field(description="Open access as recorded at discovery (see status for whether a "
                                                 "full text was available to read)")
    found_by: str = Field(description="Every source that found the paper, comma-separated: europepmc (title or "
                                      "abstract search), pubtator (full-text gene and variant annotations), "
                                      "clinvar (cited by a COL4A1/COL4A2 ClinVar record), fulltext (Europe PMC "
                                      "full-text search), named (asked for by PubMed ID)")
    gate_kept: bool | None = Field(description="The triage gate judged the paper worth reading; empty if not triaged")
    gate_reason: str = Field(description="The gate's one-line reason, machine-written")
    status: str = Field(description="What became of the paper: extracted, kept_not_read, kept_pending, "
                                    "not_relevant, not_triaged or dropped:<reason>; each is defined with the "
                                    "release's list of statuses")
    n_records: int = Field(description="Evidence rows from this paper in this release")
    withdrawn: str = Field(default="", description="retracted (Europe PMC records the paper as retracted) or "
                                                   "removed_on_request; either way none of its records is released. "
                                                   "Empty otherwise")


class AffiliationRow(Row):
    """Where a paper's first author is, derived from the first affiliation Europe PMC gives.

    Derived, never raw: the affiliation string stays in the untracked snapshot.
    Keyed by (pmid, geo_version); the newest `written_at` per key wins.
    """

    pmid: str
    written_at: str
    geo_version: str
    country: str | None
    # The words that named the country, verbatim ("PR China", "CA"); nothing else of the string.
    matched: str
    method: Literal["alias", "us_state", "city", "none"]
    status: Literal["resolved", "unresolved", "no_affiliation"]


class FunnelPart(Row):
    """One labelled count: a part of a stage, or a line of a breakdown."""

    id: str
    label: str
    n: int
    note: str = ""


class FunnelExample(Row):
    """One paper chosen by a fixed rule to show a branch, and what came of it."""

    identity: str
    pmid: str = ""
    title: str
    citation: str = ""
    branch: str
    # The triage model's own reason, verbatim. Never parsed or categorized.
    model_said: str | None = None
    outcome: str


class FunnelStage(Row):
    """One step of the main funnel, in papers; `parts` add up to `n`.
    `base` is what its bar is measured against (papers found)."""

    id: str
    label: str
    what: str
    unit: Literal["papers"]
    n: int
    base: int
    parts: list[FunnelPart]
    notes: list[str]


class FunnelBreakdown(Row):
    """A finer count behind the funnel, shown in the details: labelled counts, not a partition."""

    id: str
    label: str
    parts: list[FunnelPart]
    notes: list[str]


class FunnelYield(Row):
    """Of the extracted papers that came one way in, how many yielded records."""

    id: str
    label: str
    extracted: int
    with_records: int
    with_published: int


class FunnelYear(Row):
    """One publication year's papers and records. `year` is empty for papers with no publication date.

    The papers nest as the funnel's steps do: `read_full`, `read_abstract` and
    `read_title` are parts of `read`, which is part of `found`, and
    `papers_published` is the read papers with a published record.
    """

    year: str
    found: int
    read: int
    read_full: int
    read_abstract: int
    read_title: int
    papers_published: int
    records: int
    records_published: int


class HeldBack(Row):
    """Why records stay out of the release. A record can have several reasons;
    `sole` is how many have only this one."""

    reason: str
    records: int
    sole: int


class FunnelDoc(Row):
    """The pipeline as counts: every stage a paper or a record passes, from tracked files alone."""

    version: str
    data_as_of: str
    notice: str
    stages: list[FunnelStage]
    breakdowns: list[FunnelBreakdown]
    yield_by_branch: list[FunnelYield]
    # Kept papers not yet extracted, which the yield tables do not count.
    yield_pending: int
    yield_by_read: list[FunnelYield]
    held_back: list[HeldBack]
    coverage_by_year: list[FunnelYear]
    examples: list[FunnelExample]


class GeoSet(Row):
    """One set of papers by first-author country. `n_asked` = resolved + unresolved + no affiliation."""

    set: Literal["published", "extracted", "candidates"]
    label: str
    what: str
    n_papers: int
    n_asked: int
    n_resolved: int
    n_unresolved: int
    n_no_affiliation: int
    n_not_looked_up: int
    bins: list[int]  # lower bounds of the map's classes
    counts: dict[str, int]  # ISO alpha-2 -> papers


class GeographyDoc(Row):
    """Where the papers come from: first-author countries, machine-assigned and not hand-checked."""

    version: str
    data_as_of: str
    notice: str
    accuracy: str
    borders: str
    geo_version: str
    unit: str
    names: dict[str, str]
    sets: list[GeoSet]


class WorldCountry(Row):
    iso: str | None  # ISO alpha-2, or None for a feature drawn with no data
    name: str  # Natural Earth's name
    d: str  # SVG path data, projected


class WorldMap(Row):
    """Country outlines projected once at vendoring time (`col4a1a2-dev worldmap`); the build only reads them."""

    source: str
    projection: str
    viewbox: list[float]
    countries: list[WorldCountry]


class DataPackage(Loose):
    """A Frictionless Data Package descriptor for a release."""


# Files named `<digest>.<stamp>.response.json`, one per call, matched by suffix.
RESPONSE_SUFFIX = ".response.json"
# `<batch id>.batch.json` and `<key>.submitting.json` under data/cache/batches/.
BATCH_SUFFIX = ".batch.json"
SUBMITTING_SUFFIX = ".submitting.json"

# Basename -> model. For a `.jsonl` file the model describes one row and
# `jsonl.write`/`jsonl.append` consult this on every write; for a `.json` file
# it describes the whole document and `write_document` does. Adding a file
# without adding it here is caught by the test suite.
#
# Which format a file gets is not a style choice: records that accumulate over
# runs are JSONL, because appending is safe under interleaving and a fold makes
# the file order-independent, while a single document written once per directory
# -- the snapshot manifest, the hand-assigned triage labels -- is JSON, which
# diffs legibly and loses nothing, since `jq -s` assembles the cross-run table.
MODELS: dict[str, type[BaseModel]] = {
    "ledger.jsonl": LedgerEvent,
    "discovery.jsonl": DiscoveryRow,
    "triage.jsonl": TriageDecisionRow,
    "figures.jsonl": FigureTranscriptRow,
    "challenges.jsonl": ChallengeRow,
    "comparison_challenges.jsonl": ComparisonChallengeRow,
    "comparison_extractions.jsonl": ExtractionRow,
    "papers.jsonl": PaperRow,
    "extractions.jsonl": ExtractionRow,
    "review.jsonl": ReviewRow,
    "manifest.json": ManifestRow,
    "normalized.jsonl": NormalizedRow,
    "clinvar.jsonl": ClinvarRow,
    "clinvar_manifest.json": ClinvarManifest,
    "retractions.jsonl": RetractionRow,
    "retractions_manifest.json": RetractionsManifest,
    "suppressed.json": SuppressedDoc,
    "licenses.jsonl": LicenseRow,
    "licenses_manifest.json": LicensesManifest,
    "evidence.jsonl": EvidenceRow,
    "variants.jsonl": VariantRow,
    "literature.jsonl": LiteratureRow,
    "datapackage.json": DataPackage,
    "funnel.json": FunnelDoc,
    "geography.json": GeographyDoc,
    "affiliations.jsonl": AffiliationRow,
    "world-110m.json": WorldMap,
    "triage.json": TriageLabels,
    "sample.json": LabelSample,
    "record_labels.jsonl": RecordLabelRow,
    "missed_labels.jsonl": MissedLabelRow,
    "paper_labels.jsonl": PaperLabelRow,
    "labels-page.json": LabelsPage,
    "survey-audit.json": SurveyAudit,
    "supplement_scans.jsonl": SupplementScanRow,
}

# Files matched by suffix rather than name, one per call or per batch.
SUFFIX_MODELS: dict[str, type[BaseModel]] = {
    RESPONSE_SUFFIX: ApiResponse,
    BATCH_SUFFIX: BatchState,
    SUBMITTING_SUFFIX: BatchSubmitting,
    ".fetched": BundleMarker,
}


def flat_fields(model: type[BaseModel]) -> dict[str, Any]:
    """A row model's columns as the CSV has them: a nested object becomes one column per field, prefixed with its
    name (`clinvar.stars` is `clinvar_stars`), as `jsonl.flat` flattens the rows."""
    from typing import get_args

    out: dict[str, Any] = {}
    for name, f in model.model_fields.items():
        nested = next((t for t in (f.annotation, *get_args(f.annotation))
                       if isinstance(t, type) and issubclass(t, BaseModel)), None)
        out.update({f"{name}_{k}": v for k, v in nested.model_fields.items()} if nested else {name: f})
    return out


def model_for(path) -> type[BaseModel] | None:
    from pathlib import Path

    name = Path(path).name
    for suffix, model in SUFFIX_MODELS.items():
        if name.endswith(suffix):
            return model
    return MODELS.get(name)


def validate(path, row) -> None:
    """Raise if `row` does not conform to the schema for `path`'s file."""
    model = model_for(path)
    if model is None:
        return
    model.model_validate(row)


def write_document(path, obj) -> None:
    """Validate and write a whole-document JSON file, indented.

    The JSONL writers in `jsonl.py` cover files of records; this covers the two
    files that are one document each.
    """
    import json
    from pathlib import Path

    from col4a1a2.jsonl import replace_atomically

    validate(path, obj)
    replace_atomically(Path(path), json.dumps(obj, indent=2, ensure_ascii=False) + "\n")
