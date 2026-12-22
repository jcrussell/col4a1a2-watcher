# Roadmap

## What this is for

The table the README describes is the asset. The watcher is how it stays current, and Claude reading the papers is what makes building it feasible without a human transcribing several thousand articles.

The audience is a patient foundation following these genes, clinicians and researchers classifying variants, and any future expert panel that would otherwise start from nothing.

## Status

In place:

- Rate-limited, cached HTTP client; time-sliced Europe PMC discovery, PubTator 3, ClinVar citations and NCBI sources; JATS to text; supplementary files, archives inside them and tables published as images parsed or transcribed.
- Haiku triage gate, cached by prompt version and model, with a keyword fallback for offline runs; and the body scan, which reads the full text of rejected open-access papers for a carrier variant through NCBI efetch.
- Supplementary files and figure images from the PMC Article Datasets on AWS first, Europe PMC's bundle second.
- Extraction (prompt v1), quote grounding with computed provenance, deterministic checks, adversarial review (prompt c3, a field-by-field rubric calibrated against subagent runs, naming the fields it could not settle), and the flags that hold a record back. Extraction and review go through the Message Batches API.
- Every raw Claude response archived; schema-validated files throughout; the ledger as denominator; `col4a1a2 check` in the pre-commit hook. Tests run offline.
- The open-access corpus triaged, extracted and challenged; closed-access candidates triaged on title and abstract. Numbers in `docs/measurements.md`.

- `release build`: complete and partial evidence (partial: the variant plainly stated, a count unsettled and left empty), variants with a completeness pill, and the literature table as CSV, JSON Lines and a datapackage, plus a static site, built and deployed by CI from tracked files.

- The Pipeline page: every filter with this release's counts, yields per triage branch and per read type (`data/funnel.json`, which also carries examples chosen by rule); and where the papers come from, by first author's country (`data/geography.json`).

- `variants normalize`: every extracted variant keyed on the reference transcript through Ensembl VEP, with the disagreements between a paper's coding and protein changes flagged.

- The per-variant table: records grouped on the normalized key, proband and family counts as a range from full overlap to independence, population screens and reviews counted apart, and the papers a range leaves out counted per cause (the review could not settle the count, or the paper does not state it).

- The review tooling for a person's labels (`docs/review.md`), with the labels so far in `docs/validation.md`, section 6.

- Validation outside the pipeline, in `col4a1a2-dev`: subagent comparisons and the review rubric's gate (c2, now c3), the survey coverage audit, the audit of open copies of papers not read in full (`opencopies`), and the person's labels (`docs/validation.md`).

- ClinVar's own classifications beside the variants table, from its weekly bulk file, appended to `data/curated/clinvar.jsonl` as a diff (`clinvar fetch`).

- ClinVar in the row details and the evidence table: published papers ClinVar's record of the same variant does not cite, and submissions that found no report of a variant after one was published (`gaps.py`). A page listing them was built and dropped before release (`docs/measurements.md`, 2026-12-22).

- Retracted papers leave the release (`papers retractions`, Europe PMC's markers, recorded on change), and so do papers removed on request (`data/curated/suppressed.json`); the Sources page says where to ask.

Not yet: enough labels to state precision, the deduplication signals that would narrow the ranges, and `report`.

## Milestones

**M1. End to end on one window.** Done.

**M2. Bootstrap.** The whole back catalogue (discovery starts at 2000 by default), triaged and extracted: done for open access. Remaining: the labels and measured precision and recall, designed in `docs/methods.md` (The labels).

**M3. Watcher.** ClinVar diff (the data is in place: `clinvar.jsonl` read in order; reporting it is not built), `report`, `watch` as a single scheduled command, snapshot freshness keys, idempotence tests. Runs monthly after the ClinVar release. Extraction and review already go through the Batches API at half price (2026-12-03).

**M4. Publish.** Static tables and report, README carrying the measured accuracy and the known limits, outreach to the Gould Syndrome Foundation and the Gould lab with the first report.

## Known gaps

- **Closed-access papers yield title and abstract only**, and more of the relevant literature is closed than open: the gate keeps about a third of closed-access candidates against about 9% of open-access ones. Those with an abstract are extracted from it and marked `abstract_only` in the release, which gave about 0.28 confident records per paper against about 0.9 from full text, when the release held only fully checked records that the extractor had not rated low-confidence; those with a title only were extracted too and yield nothing. Measured then, this is the largest gap, about 125 such records across 214 papers, and our rules leave it closed: the text is on publisher sites. 27 more papers have a PMCID whose XML the publisher withholds.
- **Some supplements and figures stay out of reach**: supplements the publisher hosts and PMC does not, papers whose files are on neither PMC on AWS nor Europe PMC's bundle, and scanned PDFs (detected and recorded, never guessed at). Figures are transcribed only for papers whose text does not already name its variants, and a figure-sourced record is never released.
- **Discovery is bounded by wording.** Papers that name neither gene nor disease in title, abstract or index fields, and that no ClinVar record cites, are not found. The audit against reference sets found 52 relevant papers its query of the time missed for their wording, most of them cohorts naming our genes only in a table; four query changes target them (`docs/validation.md`, section 1), but whether each of the 52 is now found was not re-measured, and papers worded in ways no reference set covers are unmeasured. Triage cannot keep a paper whose abstract hides the gene unless PubTator's snippet or ClinVar vouches for it, so an estimated 25 to 55 relevant open-access papers were rejected. The body scan has since read every open-access reject from 2000 on and kept 18 carrier papers, all from 2013 on (`docs/measurements.md`, 2026-12-14 and 2026-12-15).
- **No stated precision yet.** Record labeling needs a specialist reader of the field's shorthand; recall reading continues (`docs/validation.md`, section 6).
- **`missed_variants` needs a relevance filter** before its count can be read as recall: common SNPs from association sections ground correctly but should never be records.
- **`variant_type` has no class for a copy-number gain**; `derive.py` flags gains typed `deletion_cnv`, and the fix waits for a prompt revision that is worth re-extracting for.
- **Deduplication reports ranges, not verdicts.** The variants table brackets overlap between papers; the signals that would narrow a range (allele frequency, author and centre overlap, resolved prior-report claims) are designed in `docs/methods.md` and not built.
- **14 papers were never triaged.** An early `--oa-only` fetch found them through PubTator and set them aside for having no open full text; no search since has returned them, so no later fetch cleared the mark. Their titles suggest little is lost (GWAS, omics, two from before 1995), but nobody has assessed them. The release lists them as `dropped:oa_filter`.
- Reviews contribute pointers, never counts, by design.
- **Article licences are not recorded.** `sources/fulltext.py` drops the JATS `<license>` element at parse time, so the release cannot say which quotes come from CC BY text and which from an abstract the publisher owns; about 90 published records come from papers that are not open access, 59 of them from the abstract alone. Next: keep the licence as an `article_license` column, quote only text whose licence permits it (abstracts under a length cap), and check publishers' text-and-data-mining reservations. Re-parsing the snapshots is local and costs no model spend, but changes each text's hash and so re-keys extraction; plan it with the next prompt change. Raised by the stress test of 2026-12-16, with renaming "complete" (a model review upheld it, which a reader can take for "verified").
- **The reviewer still sees the extractor's `confidence`.** It is retired from grading but stays in `challenge.SLIM_FIELDS`, because `record_key` and the records digest hash what the reviewer is sent, so dropping it re-keys every person's label. Before the next review prompt bump, give `record_key` its own frozen field tuple, separate from the payload, and drop `confidence` from the payload in the same re-review.
- **An AWS bundle with images only can lock out Europe PMC's data files** (`supplements.fetch_bundle`) when Europe PMC's request fails that run; and a body-scan answer holding only a publisher's front matter is cached with no expiry, so a body published later is never scanned. Both from the v0.4.0 pre-release review.
- **The completeness pill is hidden below 640 px**, and its explanation is hover text, which touch screens do not show.

- **Tumor-only variants pass review as carriers.** Three records released until 2026-12-22 were somatic changes found only in a tumor (31575382, 33830670, 38321573). They are now held back with a `somatic` flag (`rows.is_somatic`), which reads the extractor's own account of the carrier. The person's labels found one of this kind before (40932096). The extraction prompt needs a rule at its next bump; until then one worded another way passes.
- **Submissions to ClinVar name papers discovery has not seen.** `clinvar.jsonl` now holds the PMIDs that comments name, and 50 cited or named papers are not in the ledger. Most are guidelines and other genes, but Europe PMC finds our genes in the full text of 12, among them exome cohorts (36580209, 34930662, 33528536, 32799327, 31738409, 31564432). `papers fetch` reads only the papers ClinVar links, through E-utilities; adding the comments' PMIDs is a small change.
- **The diff against Bonaventura et al. 2026 waits on its list of included articles** (`docs/validation.md`, section 9).

- **A protein change written with the gene in front is not normalized** (`COL4A1-P304L`, 27166760), so it gets no key and is never looked up in ClinVar, which has it (variation 707708). 24 released records have no key, most of them copy-number changes; ClinVar's records spanning both genes are not read either.

## Later, optional

An ACMG evidence-gap view consuming the table: which criteria a given variant already has published support for, and what is missing. This is a consumer of the table, not a classification engine, and it only makes sense once the table exists and its accuracy is known.
