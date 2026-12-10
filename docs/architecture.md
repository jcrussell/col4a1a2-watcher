# Architecture

Each stage writes to disk, so any stage can be re-run without repeating the one before it. `report` is planned and drawn dashed. Model output (extractions, challenges, triage, figure transcriptions) is tracked under `data/curated/`; snapshots, which hold article text, are not.

```mermaid
flowchart LR
  subgraph sources["External sources (rate-limited)"]
    EPMC["Europe PMC<br/>search · full text · references"]
    PT["PubTator 3<br/>annotations"]
    CV["ClinVar<br/>cited papers"]
    EUT["NCBI E-utilities<br/>full-text fallback"]
  end

  FETCH["papers fetch"]
  GATE{"triage gate<br/>Haiku, abstract only"}
  SNAP[("data/raw/&lt;date&gt;<br/>papers · full text · manifest")]
  EXTRACT["extractions run<br/>Opus, full text, batched"]
  RECS[("data/curated<br/>extractions · challenges · ledger")]
  CHALLENGE["challenges run<br/>adversarial review, batched"]
  PUBLISH["release build<br/>CI, tracked files only"]
  SITE[("evidence + literature<br/>CSV · JSONL · datapackage · site")]
  REPORT["report (planned)<br/>offline"]

  EPMC --> FETCH
  PT --> FETCH
  CV --> FETCH
  EUT --> FETCH
  FETCH --> GATE
  GATE -- keep --> SNAP
  GATE -- skip --> SNAP
  SNAP --> EXTRACT --> RECS
  SNAP --> CHALLENGE --> RECS
  RECS --> PUBLISH --> SITE
  RECS -.-> REPORT
```

Rejected candidates are still recorded in the snapshot and the ledger, with the reason, so a triage change can be evaluated against them later. Only kept papers have their full text downloaded.

## Stages

**`papers fetch`** searches Europe PMC (in date slices, recorded in `discovery.jsonl`) and PubTator 3 for a date window, adds the papers ClinVar's COL4A1 and COL4A2 records cite, takes the union of PMIDs, triages the candidates, and downloads open-access full text only for the ones that survive. For those it also fetches the article's file bundle, parses any supplementary tables, and transcribes figures where the text looks to be missing its variants. It writes `papers.jsonl`, the raw JATS XML and bundle members per paper, and a `manifest.json` recording the queries, window, counts, request totals, rate-limiter sleep and what the supplement and figure stages cost.

**`extractions run`** sends each kept paper to Claude and stores one structured record per paper in the tracked `data/curated/extractions.jsonl`, naming the snapshot that holds its text, together with the served and requested model, effort, prompt version, schema version, token usage and a quote-grounding report. Papers already extracted at the current prompt version, requested model and text hash are skipped, so the command is safe to re-run; `--budget-usd` caps one run's spend.

**`release build`** builds the release from tracked files alone, so CI can run it from a checkout: an `evidence` table (one row per paper × variant), a `variants` table (one row per variant across papers, counts as ranges; `publish/variants.py`) and a `literature` table (every paper considered and its status), each as CSV and JSON Lines, a Frictionless `datapackage.json` generated from the row models, `funnel.json` and `geography.json`, and four self-contained pages: `index.html` (what this is, a map of where the variants fall on each protein, and how it is made), `data.html` (the three tables, with the view kept in the URL so links between pages land on a row), `pipeline.html` (every filter with its counts, and a map of first-author countries; `publish/funnel.py`, `publish/geography.py`) and `downloads.html` (every file and column explained). Each is `publish/templates/layout.html` (head, nav, footer, script wrapper) around its own template, filled by one `render()`; the script lives in `publish/js/` and the styles in `publish/site.css`, inlined at build time so the pages request nothing. By default it releases only confident records: upheld by the checked review, every quote grounded, nothing flagging them for a person. `--all` releases everything with status columns, for inspection; CI never passes it. The same commit always builds the same bytes. `.github/workflows/ci.yml` runs the tests, `check` and a throwaway `release build` on every push and pull request; `.github/workflows/publish.yml` builds and deploys the site to GitHub Pages when a version tag (`v*`) is pushed.

**`report`** (planned) diffs two snapshots into a monthly Markdown and HTML summary.

Validation sits outside the pipeline, in `col4a1a2-dev` (`docs/validation.md`). `subagents export` and `subagents import` write the same prompts the API receives for Claude Code subagents to answer, then ground and check their answers and keep them under their own label in the gitignored `data/validation/`, never in the curated logs; `subagents gate` compares the API's current review with subagent runs. `survey` matches three published surveys' variant tables against the current records. `labels` is the person's side (below).

**`challenges run`** asks a second model call to refute each extracted record, and verifies the reviewer's own output before storing it: a disputed verdict must cite a sentence that grounds against the paper text, or it is recorded as fabricated rather than believed.

`col4a1a2-dev labels sample` draws the person's review queues once, `labels export` writes the review page's data (records without Claude's counts, each quote with a paragraph of context, and nothing that shows Claude's list for a recall paper) to the gitignored `data/review/`, `labels import` checks the labels file the page saves and appends its rows to `data/curated/labels/`, and `labels score` reports precision and recall against them (`docs/review.md`). `variants normalize` asks Ensembl VEP for one canonical spelling of each extracted variant on the reference transcript and appends its answers to the tracked `data/curated/normalized.jsonl`, which `release build` joins to the records without touching the network. `papers list`, `extractions show`, `ledger` and `status` are read-only views; `ledger` reports the denominator, and `status` prints the whole database as tables (papers by stage, records and variants by gene, verdicts, and what holds records out of the confident set, with how many each reason holds back on its own), computed by `publish.gather` so it always agrees with the release. `check` validates every tracked file and is run by `.githooks/pre-commit`.

## Modules

| Module | Responsibility |
|---|---|
| `http.py` | The only network client for non-Anthropic hosts. Per-host token bucket, serial requests, retry with backoff on 429 and 5xx, SQLite response cache, contact-bearing User-Agent. |
| `sources/europepmc.py` | Search with cursor pagination, paper metadata including authors and affiliation, a prepared citation line, open-access full text, and the reference list for a paper. |
| `sources/pubtator.py` | Entity-aware search, BioC annotations, variant mentions normalised to a specific gene, and the search snippet's evidence of a carrier. |
| `sources/clinvar.py` | The PubMed IDs that single-gene ClinVar records cite, through E-utilities. |
| `sources/ncbi.py` | Full-text fallback via E-utilities when Europe PMC has no XML. |
| `sources/fulltext.py` | JATS XML to plain text. Keeps table cells as rows, preserves tail text around removed inline elements, drops bibliographies and acknowledgements. Also owns the prompt layout, the labelled text regions grounding uses, the figure and supplement inventory, and the figure cost gate. |
| `sources/supplements.py` | The article's file bundle: one streamed, size- and deadline-bounded request, ZIP member safety checks, and classification into figure renditions versus supplements. |
| `sources/tabular.py` | Supplement bytes to rows. Spreadsheets, Word, delimited files and PDFs, plus the row filtering that keeps the input affordable. Pure: no network, no JATS, no model. |
| `extract/figures.py` | Reading variant labels out of figure images, as a structured transcription, cached by image content. |
| `extract/triage.py` | The cheap gate: does this abstract justify reading the paper? Haiku, cached by prompt version and requested model. |
| `extract/schema.py` | The Pydantic record. Deliberately flat; see the note in `AGENTS.md`. |
| `extract/prompt.py`, `extract/prompts/` | Versioned system prompt and the per-paper user message. |
| `extract/client.py` | The Opus extraction call: streaming, prompt caching, usage accounting. |
| `extract/cache.py` | `KeyedCache`, the shape of the three caches of model answers; the newest `written_at` per key wins. |
| `extract/rows.py` | Which extraction and challenge rows are current, and which challenge reviewed which records. |
| `extract/llm.py` | The one path every Claude call takes: sends the structured-output schema, archives the raw response before validating it, replays an identical request from the archive, and stamps provenance (served and requested model, effort, time). |
| `extract/batch.py` | Batch passes: defers what the archive cannot answer, sends it as Message Batches at half price (split at the API's limits), archives the answers under the synchronous request's digest, and retries refusals and errors synchronously with the fallback. Its state files and a submitting marker make a killed run resume without paying twice. |
| `extract/verify.py` | String-matches every quote against the source and decides whether a record needs human review. |
| `extract/derive.py` | Deterministic consistency checks and the `variant_type` cross-check. No model, no network. |
| `extract/challenge.py` | Adversarial review of records, and the verification of the reviewer's own claims. |
| `discovery.py` | Time-sliced Europe PMC search. A closed date range against a fixed query is sealed and cached forever; the query string is hashed into the slice key, so editing it re-opens every slice. |
| `config.py` | The one TOML file, resolved into a frozen `Settings` passed to every command. |
| `normalize.py` | One key per variant from Ensembl VEP on the reference transcript: the query for a record, the stored answer, and the published columns and flags (`link`). |
| `sources/ensembl.py` | Ensembl REST: VEP on HGVS or a GRCh38 position, reference bases, GRCh37 to GRCh38 mapping, the release number. |
| `patterns.py` | Classifier regexes: gene mentions, HGVS-like tokens, the clinical vocabulary of the keyword triage rule. |
| `schemas.py`, `jsonl.py` | The row and document model for every file we write, found by filename, and the JSONL reader/writer that validates against it. `col4a1a2-dev schemas` writes these models to `schemas/` as JSON Schema. |
| `digest.py` | sha256 of bytes, text and canonical JSON, used by every resume and cache key. |
| `ledger.py` | Append-only record of every candidate ever considered, folded on read. Resume reads the extraction events, never the fold. |
| `labels.py` | A person's labels: the once-only seeded sample, the review page's data, the import of what the page saves (each entry matched to a record by `normalize.designation_keys`, each miss located in the paper's text), and the scores. `check` and `release build` read it; its command line is `col4a1a2-dev labels`. |
| `dev/` | `col4a1a2-dev`: tools that measure the pipeline rather than run it. `labels` (with `review_page.html`), `subagents`, `survey`, `triage`, `probe`, `citations`, `schemas`, `fixtures` and `worldmap`; see `docs/validation.md`. |
| `geo.py`, `affiliations.py` | A country from an affiliation string, deterministically and offline, and the tracked log of derived rows (`papers affiliations` backfills it from snapshots; `papers fetch` records new papers). |
| `publish/geo/` | The Equal Earth paths `col4a1a2-dev worldmap` projects once from Natural Earth 1:110m countries (world-atlas 2.0.2, vendored outside the package in `vendor/world-atlas/`). |
| `check.py` | `col4a1a2 check`: parse and schema validity, duplicate rows, foreign keys, append-only logs and migration losses, and the links between tracked files and snapshots. Run by the pre-commit hook. |

## Data lifecycle

Bootstrap and monthly refresh run the same code; only the date window differs.

| Path | Tracked | Contents |
|---|---|---|
| `data/raw/<date>/` | no | Snapshot: paper metadata, full texts, manifest. Full texts are never redistributed. |
| `data/responses/<YYYY-MM>/` | no | Every raw Claude response, thinking included, one JSON document per call, archived before parsing. Paid for, so outside `data/cache/` and never evicted; untracked because thinking can paraphrase article text. |
| `data/cache/http.sqlite` | no | Response cache, so a repeated fetch makes no network requests. |
| `data/cache/bundles/<pmcid>/` | no | Supplementary files and figure images, shared across snapshots. The endpoint they come from fails or stalls for most requests, so a successful download is reused by every later run rather than re-attempted. |
| `data/review/` | no | The review page's data from `col4a1a2-dev labels export`: evidence quotes with a paragraph of context each, never whole articles. |
| `data/validation/` | no | What `col4a1a2-dev subagents import` and `survey` write: comparison rows answered outside the API, and the survey audit. Never counted. |
| `data/curated/` | yes | `labels/` (a person's labels: `triage.json`, the hand-assigned triage labels; `sample.json`, the review sample, drawn once; and the append-only `record_labels.jsonl`, `paper_labels.jsonl` and `missed_labels.jsonl`), and the append-only logs `extractions.jsonl`, `triage.jsonl`, `figures.jsonl`, `challenges.jsonl`, `discovery.jsonl`, `normalized.jsonl`, `affiliations.jsonl` (derived first-author countries, never the affiliation strings) and `ledger.jsonl`. The logs use a union merge driver and are folded by `written_at`, so line order never changes the result. |
| `schemas/` | yes | JSON Schema for every artefact, exported from `schemas.py` and checked against it by the tests. |
| `_site/` | no | The release `release build` builds; CI builds its own and deploys it. |

Snapshots are dated directories and are never edited in place.
