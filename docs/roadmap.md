# Roadmap

## What this is for

Nobody publishes an open, per-variant table of **published COL4A1/COL4A2 carriers**: how many probands and families carry each variant, whether it arose de novo, how it segregated, which organ systems were affected, and what functional work exists, each fact tied to a PMID and a verbatim quote.

That table is the asset. The watcher is how it stays current, and Claude reading the papers is what makes building it feasible without a human transcribing several thousand articles.

The audience is a patient foundation following these genes, clinicians and researchers classifying variants, and any future expert panel that would otherwise start from nothing.

## Status

In place:

- Rate-limited, cached HTTP client; time-sliced Europe PMC discovery, PubTator 3, ClinVar citations and NCBI sources; JATS to text; supplementary files, archives inside them and tables published as images parsed or transcribed.
- Haiku triage gate, cached by prompt version and model, with a keyword fallback for offline runs.
- Extraction (prompt v1), quote grounding with computed provenance, deterministic checks, adversarial review (prompt c2, a field-by-field rubric calibrated against subagent runs), and the spot-check queue. Extraction and review go through the Message Batches API.
- Every raw Claude response archived; schema-validated files throughout; the ledger as denominator; `col4a1a2 check` in the pre-commit hook. Tests run offline.
- The open-access corpus triaged, extracted and challenged; closed-access candidates triaged on title and abstract. Numbers in `docs/measurements.md`.

- `release build`: confident evidence and the literature table as CSV, JSON Lines and a datapackage, plus a static site, built and deployed by CI from tracked files.

- The Pipeline page: every filter with this release's counts, yields per triage branch and per read type (`data/funnel.json`, which also carries examples chosen by rule); and where the papers come from, by first author's country (`data/geography.json`). The affiliation backfill waits for the current fetch to finish.

- `variants normalize`: every extracted variant keyed on the reference transcript through Ensembl VEP, with the disagreements between a paper's coding and protein changes flagged.

- The per-variant table: records grouped on the normalized key, proband and family counts as a range from full overlap to independence, population screens and reviews counted apart.

- The review tooling: `col4a1a2-dev labels` draws the sample, writes the data for a private review page, imports the labels the page saves into `data/curated/labels/` and scores them (`docs/review.md`). 50 record labels and 14 recall papers so far (`docs/validation.md`).

- Validation outside the pipeline, in `col4a1a2-dev`: subagent comparisons and the c2 gate, the survey coverage audit, and the person's labels (`docs/validation.md`).

Not yet: enough labels to state precision, the deduplication signals that would narrow the ranges, and `report`.

## Milestones

**M1. End to end on one window.** Done.

**M2. Bootstrap.** The whole back catalogue (discovery starts at 2000 by default), triaged and extracted: done for open access. Remaining: the labels and measured precision and recall. That means every published record reviewed, a census rather than a sample, plus about twenty papers read in full for recall. Thirty random papers would have held about 24 published records, clustered by paper: too few to state precision for the table.

**M3. Watcher.** ClinVar diff, `report`, `watch` as a single scheduled command, snapshot freshness keys, idempotence tests. Runs monthly after the ClinVar release. Extraction and review already go through the Batches API at half price (2026-12-03).

**M4. Publish.** Static tables and report, README carrying the measured accuracy and the known limits, outreach to the Gould Syndrome Foundation and the Gould lab with the first report.

## Known gaps

- **Closed-access papers yield title and abstract only**, and more of the relevant literature is closed than open: the gate keeps about a third of closed-access candidates against about 9% of open-access ones. Those with an abstract are extracted from it and marked `abstract_only` in the release, which gives about 0.28 confident records per paper against about 0.9 from full text; the 48 with a title only were extracted too and yield nothing confident. Measured, this is the largest gap, about 125 confident records across 214 papers, and our rules leave it closed: the text is on publisher sites. 27 more papers have a PMCID whose XML the publisher withholds.
- **Some supplements and figures stay out of reach**: supplements the publisher hosts and PMC does not, bundles the Europe PMC endpoint fails to deliver (most requests; successes are kept and reused), author-manuscript bundles that are not ZIPs, and scanned PDFs (detected and recorded, never guessed at). Figures are transcribed only for papers whose text does not already name its variants, and a figure-sourced record is never confident.
- **Discovery is bounded by wording.** Papers that name neither gene nor disease in title, abstract or index fields, and that no ClinVar record cites, are not found; the audit against reference sets estimates a few dozen in the window (`docs/measurements.md`, 2026-11-04). Triage cannot keep a paper whose abstract hides the gene unless PubTator's snippet or ClinVar vouches for it, so an estimated 25 to 55 relevant open-access papers remain rejected.
- **No stated precision yet.** One non-specialist labeled 50 records and stopped: counts and inheritance are written in field shorthand that needs a specialist reader, and the first 20 labels were revised with a model's help (`docs/validation.md`, section 6). Recall reading continues; 14 of 20 papers are done, 12 of 12 variants found.
- **Review prompt c3.** `c2` restates the de novo definition without the extraction prompt's exception for untested paternity, which disputed one correct record (39350129), and its `basis` field costs output without being used. A `c3` that takes definitions from the extraction prompt and drops `basis` means a full re-review, about $15 through batches; it waits until more than one record needs it.
- **`missed_variants` needs a relevance filter** before its count can be read as recall: common SNPs from association sections ground correctly but should never be records.
- **`variant_type` has no class for a copy-number gain**; `derive.py` flags gains typed `deletion_cnv`, and the fix waits for a prompt revision that is worth re-extracting for.
- **Deduplication reports ranges, not verdicts.** The variants table brackets overlap between papers; the signals that would narrow a range (allele frequency, author and centre overlap, resolved prior-report claims) are designed in `docs/methods.md` and not built.
- Reviews contribute pointers, never counts, by design.

## Later, optional

An ACMG evidence-gap view consuming the table: which criteria a given variant already has published support for, and what is missing. This is a consumer of the table, not a classification engine, and it only makes sense once the table exists and its accuracy is known.
