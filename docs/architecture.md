# Architecture

Each stage writes to disk, so any stage can be re-run without repeating the one before it. `report` is planned and drawn dashed. Model output (extractions, challenges, triage, figure transcriptions) is tracked under `data/curated/`; snapshots, which hold article text, are not.

```mermaid
flowchart LR
  subgraph sources["External sources (rate-limited)"]
    EPMC["Europe PMC<br/>search · full text · references"]
    PT["PubTator 3<br/>annotations"]
    CV["ClinVar<br/>cited papers"]
    CVB["ClinVar bulk file<br/>classifications"]
    S3["PMC on AWS<br/>supplements"]
    EUT["NCBI E-utilities<br/>full-text fallback"]
  end

  FETCH["papers fetch"]
  GATE{"triage gate<br/>Haiku, gene passages<br/>or abstract"}
  SNAP[("data/raw/&lt;date&gt;<br/>papers · full text · manifest")]
  EXTRACT["extractions run<br/>Opus, full text or abstract, batched"]
  RECS[("data/curated<br/>extractions · challenges · ledger")]
  CHALLENGE["challenges run<br/>adversarial review, batched"]
  NORM["variants normalize<br/>Ensembl VEP"]
  CVF["clinvar fetch<br/>diff per release"]
  RET["papers retractions<br/>Europe PMC, before a release"]
  PUBLISH["release build<br/>CI, tracked files only"]
  SITE[("evidence + literature<br/>CSV · JSONL · datapackage · site")]
  REPORT["report (planned)<br/>offline"]

  EPMC --> FETCH
  PT --> FETCH
  CV --> FETCH
  EUT --> FETCH
  S3 --> FETCH
  FETCH --> GATE
  GATE -- keep --> SNAP
  GATE -- skip --> SNAP
  SNAP --> EXTRACT --> RECS
  SNAP --> CHALLENGE --> RECS
  RECS --> NORM --> RECS
  CVB --> CVF --> RECS
  EPMC --> RET --> RECS
  RECS --> PUBLISH --> SITE
  RECS -.-> REPORT
```

Rejected candidates are still recorded in the snapshot and the ledger, with the reason, so a triage change can be evaluated against them later. Only kept papers have their full text stored in the snapshot.

## Stages

**`papers fetch`** searches Europe PMC (in date slices, recorded in `discovery.jsonl`) and PubTator 3 for a date window, adds the papers ClinVar's COL4A1 and COL4A2 records cite and the open papers whose full text names a gene and a sequencing method, takes the union of PMIDs, and triages the candidates: open papers not yet extracted on the passages of their full text that name a gene (read through NCBI efetch, in batches), the rest on title and abstract. It keeps a rejected open-access paper whose body names a carrier variant (the body scan); if the body names a gene with no variant beside it, it opens the paper's supplementary tables and applies the same test (the supplement scan). `--pmid` fetches named papers instead of searching, and keeps them. For the kept papers it fetches supplementary files and figure images, from the PMC Article Datasets on AWS first and Europe PMC's bundle second, parses any supplementary tables, and transcribes figures where the text looks to be missing its variants. It writes `papers.jsonl`, the raw JATS XML and bundle members per paper, and a `manifest.json` recording the queries, window, counts, request totals, rate-limiter sleep and what the supplement and figure stages cost.

**`extractions run`** sends each kept paper to Claude and stores one structured record per paper in the tracked `data/curated/extractions.jsonl`, naming the snapshot that holds its text, together with the served and requested model, effort, prompt version, schema version, token usage and a quote-grounding report. Papers already extracted at the current prompt version, requested model and text hash are skipped, so the command is safe to re-run; `--budget-usd` caps one run's spend.

**`challenges run`** asks a second model call to refute each extracted record, and verifies the reviewer's own output before storing it: a disputed verdict must cite a sentence that grounds against the paper text, or it is recorded as fabricated rather than believed.

**`clinvar fetch`** downloads ClinVar's three weekly bulk files once per release (variants, the papers each cites, and each laboratory's submission) into the untracked `data/clinvar/<release>/` and appends to the tracked `data/curated/clinvar.jsonl` each COL4A1 or COL4A2 variation that is new, changed or gone, with its citations and submissions on the same row, with a schema-checked `clinvar_manifest.json` beside the file counting rows read, rows appended and variants matched against variants requested. A row whose only news is a field the older rows lack counts as `extended`, and one where only our reading of a comment differs as `reread`, not changed. `release build` shows ClinVar's classification beside the variants table and derives none. It also sets a `clinvar` object on each evidence record (`gaps.py`) saying whether ClinVar knows that paper, which the Data page shows in a row's details.

**`papers retractions`** asks Europe PMC, by PMID, about every paper with extraction records, and appends to the tracked `data/curated/retractions.jsonl` each paper's status the first time it is checked and whenever it changes: retracted (a Retracted Publication, or linked to a retraction notice), an expression of concern, neither, or unresolved; a later miss never overwrites a status Europe PMC gave. Each run rewrites the schema-checked `retractions_manifest.json` beside it with papers requested against resolved, which dates the release's retraction note. `release build` holds back every record of a retracted paper, and of a paper listed in the hand-written `data/curated/suppressed.json` (removal on request), flagging each `retracted` or `removed_on_request` (`col4a1a2.withdrawn`). The literature table keeps the paper and says which, in `withdrawn`.

**`papers licenses`** asks Europe PMC the same way what license each of those papers is under, and appends each answer that is new or changed to the tracked `data/curated/licenses.jsonl`, a paper it returns no record for included; `licenses_manifest.json` counts papers asked against answered. The release publishes it as `article_license` and holds nothing back for it.

**`release build`** builds the published tables, `datapackage.json`, `funnel.json`, `geography.json` and the static site from tracked files alone, so CI can run it from a checkout, and the same commit always builds the same bytes. The site explains itself to data users; what each page and file holds is there, not here. By default it releases complete and partial records (`extract.rows.completeness`); `--all` is for inspection and CI never passes it.

**`report`** (planned) diffs two snapshots into a monthly Markdown and HTML summary.

Validation and a person's labels sit outside the pipeline, in `col4a1a2-dev`, and never write to the curated logs the release reads, except the labels under `data/curated/labels/` (`docs/validation.md`, `docs/review.md`). `variants normalize` keys each variant through Ensembl VEP into the tracked `data/curated/normalized.jsonl`, which `release build` joins without touching the network; `check` validates every tracked file.

## Data lifecycle

Bootstrap and monthly refresh run the same code; only the date window differs.

| Path | Tracked | Contents |
|---|---|---|
| `data/raw/<date>/` | no | Snapshot: paper metadata, full texts, manifest. Full texts are never redistributed. |
| `data/responses/<YYYY-MM>/` | no | Every raw Claude response, thinking included, one JSON document per call, archived before parsing. Paid for, so outside `data/cache/` and never evicted; untracked because thinking can paraphrase article text. |
| `data/cache/http.sqlite` | no | Response cache, so a repeated fetch makes no network requests. |
| `data/cache/supplement_scans.jsonl` | no | What the supplement scan found in each rejected paper's tables, so each is opened once. |
| `data/cache/bundles/<pmcid>/` | no | Supplementary files and figure images, shared across snapshots, from PMC on AWS or Europe PMC's bundle, with a schema-checked `.fetched` marker written last. Europe PMC's endpoint fails or stalls often, so a complete bundle is reused by every later run rather than re-attempted. |
| `data/clinvar/<release>/` | no | ClinVar's bulk files (about 1.1 GB) and the manifest of the `clinvar fetch` run that read them. Re-fetchable and large; the rows for our genes are in `data/curated/clinvar.jsonl`. |
| `data/review/` | no | The review page's data from `col4a1a2-dev labels export`: evidence quotes with a paragraph of context each, never whole articles. |
| `data/validation/` | no | What `col4a1a2-dev subagents import` and `survey` write: comparison rows answered outside the API, and the survey audit. Never counted. |
| `data/curated/` | yes | `labels/` (a person's labels: `triage.json`, the hand-assigned triage labels; `sample.json`, the review sample, drawn once; and the append-only `record_labels.jsonl`, `paper_labels.jsonl` and `missed_labels.jsonl`), and the append-only logs `extractions.jsonl`, `triage.jsonl`, `figures.jsonl`, `challenges.jsonl`, `discovery.jsonl`, `normalized.jsonl`, `clinvar.jsonl` (ClinVar's rows for our genes), `retractions.jsonl` (Europe PMC's retraction status of each extracted paper, on change, with `retractions_manifest.json` from the last run), `licenses.jsonl` (the license Europe PMC records for each), `affiliations.jsonl` (derived first-author countries, never the affiliation strings) and `ledger.jsonl`; and `suppressed.json`, the papers a person took out on request, with a reason. The logs use a union merge driver and are folded by `written_at`, so line order never changes the result. |
| `schemas/` | yes | JSON Schema for every artefact, exported from `schemas.py` and checked against it by the tests. |
| `_site/` | no | The release `release build` builds; CI builds its own and deploys it. |

Snapshots are dated directories and are never edited in place.
