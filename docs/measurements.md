# Measurements

Numbers behind the design choices, each with the date it was taken. Re-measure before quoting any of these as current. The tools that produce them are verbs of `uv run col4a1a2-dev`. Each entry names commands and paths as they were on its date: `extract`, `publish`, `normalize`, `export-inputs`, `import-extractions` and `data/curated/gold/` are earlier names of today's `extractions run`, `release build`, `variants normalize`, `col4a1a2-dev subagents` and `data/curated/labels/`.

## Corpus size (2026-10-29, Europe PMC and NCBI)

| Quantity | Value |
|---|---|
| Papers naming COL4A1 or COL4A2 anywhere | 11,938 |
| Gene named in title or abstract, since 2015 | 1,218 |
| Of those, open-access full text | 601 |
| Gene in title or abstract, last 12 months | 210 |
| PubTator papers with gene and a variant mention | 1,795 |
| ClinVar records, both genes | 5,174 |

So the bootstrap corpus is roughly two thousand papers and the monthly increment is under twenty.

## Triage (2026-10-29 window, 20 labelled papers)

Five of the twenty genuinely report COL4A1/COL4A2 variants in named individuals. Labels are in `data/curated/labels/triage.json`. Reproduce with:

```
uv run col4a1a2-dev triage --snapshot data/raw/2026-10-29
```

| Gate | Kept | Recall | Precision |
|---|---|---|---|
| Old rule, as deployed | 20 | 1.00 | 0.25 |
| Patient words outnumber method words in abstract | 6 | 1.00 | 0.83 |
| Patient words at least equal method words | 8 | 1.00 | 0.62 |
| **Haiku on title and abstract (adopted)** | **8** | **1.00** | **0.62** |
| Gene named in the title | 3 | 0.60 | 1.00 |
| PubTator variant linked to the gene | 1 | 0.20 | 1.00 |
| Reference transcript present in body | 4 | 0.80 | 1.00 |
| Three or more HGVS strings near a gene mention | 5 | 0.40 | 0.40 |

The keyword rule's higher precision came from excluding three genuinely ambiguous papers that the model keeps on purpose: a research-network paper whose patient data is not yet published, an exome cohort that turns out to have been pre-screened negative for these genes, and a systematic review carrying only aggregate counts. None is decidable from the abstract. Recall is what matters, so the model won.

The two perfect-precision signals have recall too low to gate on, so they act as promoters. PubTator's low recall is explained by its annotating only the title and abstract for most papers.

On the full window the adopted gate keeps 8 of 47 candidates, against 20 under the old rule.

## Extraction (2026-10-29, 20 papers, Opus at high effort)

| Quantity | Value |
|---|---|
| Papers extracted | 20 of 20 |
| Papers with variant-level data | 3 |
| Variant records produced | 11 |
| Quotes matching the source text | 33 of 33 |
| Records flagged for review | 0 |
| Mean input tokens per paper | 15,093 |
| Cost, synchronous | $1.60 |
| Cost per paper | $0.080 |

Paper types assigned: 7 functional, 5 cohort, 3 other, 2 review, 2 case report, 1 case series.

Triage costs **$0.000103** per paper, so the whole gate is about 8 cents. (This document said $0.0011 for some weeks, a clean 10x, by applying Haiku 4.5 prices to a Haiku 5.5 model. Measured directly over all 742 decisions: 515,607 input and 50,427 output tokens, $0.077 in total.) Extraction of a triaged bootstrap corpus lands near $70 synchronous or half that through the Batches API.

A character-count estimate made before measuring put the mean at 10.7k tokens, about 30% low. Do not estimate tokens from characters for this corpus.

## Structured-output schema limit (2026-10-29)

The first extraction schema was rejected with `400 Schema is too complex`. It carried twelve nullable unions and two more levels of nested object. Flattening optional strings to the empty string, collapsing an inheritance list into a fixed four-count object, and inlining a nested prior-report object brought it inside the budget, accepted in four seconds. `col4a1a2-dev probe` checks a candidate against the live API; `tests/test_prompt.py` guards the shape offline.

## Citation density between papers reporting the same variant (2026-10-30)

For each recurrent variant, every paper mentioning it was retrieved and its bibliography checked against the earlier papers in the same set.

| Variant | Papers | Later-cites-earlier pairs |
|---|---|---|
| COL4A1 p.Gly773Arg | 13 | 22% |
| COL4A1 p.Gly1580Arg | 3 | 33% |
| COL4A2 p.Gly1389Arg | 2 | 0% |

Bibliographies in that set ran from 17 to 111 references. Citation links are therefore weak in both directions: absence says almost nothing, and presence makes a paper one candidate among dozens. Some of the sparsity is legitimate, since independent cohorts finding the same recurrent variant have no reason to cite each other, so this bounds the signal rather than impugning the literature.

Separately, a variant-string search over full text returns a small candidate set per variant, between one and thirteen papers here, which is what makes per-variant deduplication tractable.

## Text shape, relevant to the output format

No extracted quote or free-text field in the 2026-10-29 records contained a tab or a newline; about half contained a comma. Longest quote was 316 characters. Hence tab-separated output, with the writer still rejecting tabs and newlines rather than assuming.

## Supplements and figures, 100-paper batch (2026-10-30)

A historical window back to 2015, open access only, triaged then capped at 100 papers.

| | |
|---|---|
| Candidates triaged | 742 |
| Kept by the gate | 124 |
| Papers taken (cap) | 100 |
| Extracted without failure | 100 |
| Papers yielding variant records | 71 |
| Variant records | 177 |
| Quotes matching their source | 524 of 525 |
| Records flagged for review | 10 |
| Extraction cost | $9.30, about $0.09 per paper |

Quote provenance, computed from where each quote matched: 472 author body, 11 abstract, 39 figure transcription, 1 parsed supplement. Every one of the 39 figure-sourced records was flagged, and none claimed high confidence.

The supplement and figure stages added **39 variant records that the body text alone did not contain**, taking the batch from 138 to 177. Thirty-eight of those come from one paper, the 44-patient cohort that previously produced nothing: it went from 0 records to 38, each marked as transcribed from a figure. Its figure transcription correctly declined to say which panel was COL4A1 and which was COL4A2, since the figure does not label them; an earlier free-prose probe of the same image had guessed. Gene assignment for those records therefore comes from the body text and remains the weakest part of them.

Cost of the enrichment itself was negligible: the figure gate fired on 8 of 100 papers, producing 9 transcriptions for well under a dollar, and supplements added about 43,000 characters across the batch against 2.9 million overall.

### What limits it

The Europe PMC bundle endpoint is the bottleneck, not the parsing or the vision. It builds its ZIP per request and, measured over these runs, **succeeded for roughly one request in five**; the rest timed out or stalled mid-transfer. Consequences, all handled rather than worked around:

- Bundles are stored outside any snapshot and reused by every later run, so each run accumulates successes instead of re-attempting from scratch. The store grew from 19 to 29 bundles across two passes of the same 100 papers.
- The endpoint has its own rate bucket at 0.25/s. At the host's normal 2/s it returns HTTP 500.
- Downloads stream under a byte cap and a total wall-clock deadline, and get exactly one attempt. A per-read timeout does not catch a server that dribbles bytes, and retrying an optional enrichment let a handful of bad papers dominate the wall clock of a whole run.
- The same cohort paper yielded 38 records on a run where its bundle arrived and 0 on a run where it timed out. Nothing about the parsing changed; only the download did.

## Corpus size, corrected (2026-10-30)

> **Superseded in part.** Every open-access count below is a floor, not a
> measurement: the PubTator metadata lookup was resolving 2% of what it asked
> for, so most of the union pool was never checked for open-access status at
> all. See *The lookup that hid three quarters of the corpus* below.

Planning documents carried a "2,200-paper bootstrap" for months. That came from
the rev-5 full-text query, which was replaced by the title-or-abstract query
long before the batch ran. Measured against the live query:

| | |
|---|---|
| Papers addressed by the query | 1,468 |
| Of those, open access | 645 (603 since 2015, 42 before) |
| Candidates seen, union with PubTator, before filters | 2,850 |
| Of those, open access with a PMCID | 742 |
| Kept by the triage gate | 124 |
| Already extracted | 100 |

So the bootstrap is **roughly 30 papers and $3 from done**, not $200. The
manifest compounded the error by reporting `candidates_before_limit` as 742,
computed after the open-access filter had reassigned its own input, understating
the candidate pool roughly fourfold.

The binding constraint is wall clock, not money: the supplement endpoint runs at
0.25 requests per second and succeeds for roughly one request in five, so each
pass over the remaining papers is a 25-minute problem that no spend cap touches.

## The processing ledger (2026-10-30)

What was invisible before it existed, now recorded per candidate:

| Disposition | Candidates |
|---|---|
| Still in play | 100 |
| Cut by `--limit` | 642, of which **24 were papers the gate wanted** |
| Dropped by the open-access filter | 2,108 |
| Europe PMC hits carrying no PMID | 141 |

Two of those four rows were later found to be wrong, in opposite directions:
`--limit` is no longer a disposition at all, and most of the open-access row was
never looked up. Both are measured below.

3,396 identities over 3,396 events, 2.4 MB tracked, after two fixes: a run no
longer re-appends a row whose state is unchanged, and `rank`/`limit_at` were
removed because they describe a run rather than a paper, so every candidate row
was being rewritten whenever `--limit` changed. Before both, the file reached
11 MB over a handful of runs; a repeat run now appends zero events.

## Adversarial review, first run (2026-10-30)

Three papers, 50 records, $0.55. Not a precision estimate: `data/curated/gold/`
is still empty, so these verdicts are advisory.

| Paper | Records | Upheld | Disputed | Unverifiable | Fabricated | Grounded misses |
|---|---|---|---|---|---|---|
| 35711275 | 11 | 11 | 0 | 0 | 0 | 13 |
| 42099677 | 38 | 24 | 0 | 14 | 0 | 0 |
| 36300346 | 1 | 0 | 0 | 1 | 0 | 0 |

Three things worth recording from it. The reviewer found two real problems in
the figure-transcribed cohort that nothing else had: a variant listed under an
exon out of order, implying a transcription misread, and one COL4A2 variant
named in the text but absent from the transcription. It correctly diagnosed the
174-probands-in-174-families record as a biobank cohort rather than ascertained
families, but filed it as unverifiable rather than disputed, so the
deterministic magnitude check catches that one more decisively. And most of the
13 "missed" variants in 35711275 are common SNPs from a GWAS section that
should not be records at all, which the reviewer itself said in its notes, so
`missed_variants` needs a relevance filter before the count can be read as
recall.

## Adversarial review over the corpus (2026-10-30)

42 papers, 144 records, $3.11 in total.

| | |
|---|---|
| Upheld | 109 |
| Disputed, with a grounded refuting quote | 2 |
| Unverifiable | 33 |
| **Fabricated** (dispute attempted, quote not in the text) | **0** |
| Incomplete verdict lists | 0 |
| Grounded missed-variant reports | 115 |
| Invented missed-variant reports | 0 |

Two things this establishes and one it demolishes.

The reviewer does not invent. Across every dispute attempt the refuting quote
grounded, and not one of the 115 missed-variant strings failed to appear in the
paper. It also never returned a short verdict list for a long record set.

It finds real problems nothing else does. On the figure-transcribed cohort it
spotted a variant listed under an exon out of order, implying a transcription
misread, and noticed that the text names nine distinct COL4A2 variants where
only eight were transcribed.

**But `missed_variants` is nearly worthless as a recall signal as it stands.**
All 115 ground, and almost none should be records: they are common association
SNPs, mouse alleles, positive controls in assays, and variants cited from other
papers. The reviewer said so itself, accurately, in its per-paper notes — which
are the valuable output, not the count. Read naively the number looks like a
catastrophic recall failure and is instead an artefact of asking for every
variant designation in the text. A relevance filter is required before this can
be called recall.

Cost per paper came out at $0.07, against $0.11 estimated.

## The lookup that hid three quarters of the corpus (2026-10-31)

Europe PMC does not index a `PMID` field. `cli.py` had been looking up
PubTator-discovered PMIDs with `query=PMID:x OR PMID:y` since the first commit.

| | |
|---|---|
| Unique PMIDs sent through the old query | 2,075 |
| Resolved | **41** (2.0%) |
| `PMID:11985779` → `hitCount` | **0** |
| `EXT_ID:11985779` → `hitCount` | **1**, PMC102755, open access |
| Random 100 of the 2,034 unresolved, re-queried with `EXT_ID` | **97 resolved** |
| Of those 100: carrying a PMCID | 92 |
| Of those 100: flagged open access | 91 |
| Two 50-PMID chunks, resolved against requested | 47/50 and 50/50 |

The code beneath the lookup then built a `PaperMeta` by hand for every miss,
with `is_open_access=False` and `pmcid=None`, `--oa-only` dropped those, and the
ledger recorded them as `oa_filter` -- not open access, a claim nothing had
checked. So roughly **1,850 open-access papers with full text in PMC** sat in
the ledger labelled closed, and they are the PubTator pool: gene *and* variant
tagged, the highest-prior set in the project and the one least examined.

**Why it was silent for ten commits.** The fallback's job is to invent metadata,
and it cannot tell "absent from Europe PMC" from "asked wrong". Nothing compared
requested against resolved. That comparison, per chunk and in the manifest
(`pmid_lookup_requested`, `pmid_lookup_resolved`), is the durable fix; `EXT_ID`
is the one-line part.

`EXT_ID` also matches PMC-sourced records, one of which came back
`source=PMC, pmid=null`, so records without a PMID are dropped rather than keyed
wrongly.

## Run-scoped facts stored as paper state (2026-10-31)

`dropped_at="limit"` was a disposition. The `2026-10-30-idem` run -- a
`--limit 100` idempotence check that started at 19:01, two minutes after the
real sweep finished -- stamped it onto 739 papers that had already been triaged,
fetched, and in 36 cases extracted and challenged.

| Ledger reported | Actually |
|---|---|
| `limit` = 652 | 8 |
| `in_play` = 159 | ~803 |
| -- | 644 rows reading `stage=fetched, dropped_at=limit`, which cannot happen |

`rank` and `limit_at` had already been removed from the ledger for being
run-scoped; this was the last of the class. `--limit` now records no
disposition, the per-run count goes in the manifest as
`candidates_cut_by_limit`, and the backlog is derived instead:
`col4a1a2 ledger` reports `kept_not_extracted`, which found PMID 36360323 --
triage-kept, 63,613 characters of full text fetched, sitting in a snapshot that
was never extracted. One paper of 133, known to the ledger, read by nothing.

## What the query can and cannot see (2026-10-31)

Both genes are covered at every stage -- Europe PMC query, both PubTator
queries, NCBI gene IDs 1282 and 1284, the triage prompt, and the extraction
schema's two-member `Gene` enum -- and COL4A2 is a third of the output, not a
token presence: **65 of 206 records**, against 141 for COL4A1. Of 802 snapshot
papers, 85 name COL4A1 in the title, 33 name COL4A2 and 13 name both.

The symbol query's blind spot, measured against the live index:

| Query | Hits | Beyond the symbols | Open access |
|---|---|---|---|
| Gene symbols only | 1,469 | -- | -- |
| Disease names as phrases | 63 | **16** (15 new to us) | 3 |
| Protein names ("collagen type IV alpha 1", …) | 159 | 63 (1 new and relevant) | 12 |
| Adopted: symbols + disease names | 1,485 | 16 | 3 |

The disease-name clause earns its place on content, not count: those 16 include
a 2026 anaesthetic case report on a child with Gould syndrome, 2026 retinal
imaging in HANAC, a 2015 HANAC case, the 2019 HANAC series and the 2009 PADMAL
MRI series. The protein-name clause does not: 63 papers for one relevant hit
already held, the rest collagen-IV cell biology.

The acronyms must be phrases. A bare `HANAC` matches plant NAC
transcription-factor papers and a 1950 method for determining cell counts.

What still cannot be reached this way is a paper that names neither the symbol
nor a disease name in its title or abstract and mentions the gene only in the
body. PubTator is the mitigation, since it tags gene concepts by synonym across
the full text -- which is also why the enrichment lookup silently dropping 98%
of PubTator PMIDs mattered so much.

## The structured-output grammar ceiling is structural (2026-10-31)

Adding five fields to the draft-v2 extraction schema was rejected. Three probes with
`col4a1a2-dev probe`, each taking two to three minutes because the server compiles
the grammar before it refuses:

| Shape | Properties | anyOf | Bytes | Result |
|---|---|---|---|---|
| draft v2, as used for the first 206 records | 45 | 4 | ~7,900 | accepted |
| draft v2 + 5 fields | 50 | 5 | 9,069 | **rejected** |
| draft v2 + 5 fields, nullable replaced by a sentinel | 50 | 4 | 9,032 | **rejected** |
| as above, minus two dead fields, descriptions cut by 1,300 bytes | 48 | 4 | 7,733 | **rejected** |
| draft v3, scoped to the project's three questions | **30** | 1 | 5,190 | **accepted in 72s** |

So the ceiling is between 45 and 48 properties for this nesting, union count is
not the binding constraint, and prose descriptions barely matter. Only removing
properties helps. `tests/test_prompt.py` now bounds properties at 40.

## gnomAD is blind where this project looks (2026-10-31)

ClinVar's COL4A1 variants, as reported by the gnomAD API, against their
presence in gnomAD r4 exomes and genomes:

| ClinVar significance | Variants | Absent from gnomAD |
|---|---|---|
| Pathogenic | 144 | **134 (93%)** |
| Likely pathogenic | 248 | **220 (89%)** |
| Pathogenic/Likely pathogenic | 28 | 21 (75%) |
| Uncertain significance | 1,112 | 471 (42%) |

COL4A1 constraint: pLI 1, o/e LoF 0.18. Nine in ten pathogenic variants have
never been observed in a population reference, so allele frequency is negative
evidence only -- "too common to be causal" -- and says nothing about the
variants clinicians are actually asked about.

## How ClinVar gets its data, for these genes (2026-10-31)

60 pathogenic COL4A1/COL4A2 records via E-utilities, full provenance for 12:

| | |
|---|---|
| Variants with exactly one submission | 56 of 60 |
| Review status "criteria provided, single submitter" | 53 of 60 |
| Reviewed by an expert panel | **0** |
| `MethodType` of the 12 assertions | clinical testing 10, research 2, literature only 0 |
| PubMed citations across the 12 assertions | 25 |

Submitters are diagnostic laboratories reporting their own patients: Labcorp
(formerly Invitae), GeneDx, PreventionGenetics, and hospital laboratories in
Seattle, Cardiff, Kiel and London. ClinVar is a set of single-lab verdicts, not
a synthesis of the published evidence, and no expert panel has curated either
gene. The two datasets are disjoint in both directions: many lab-submitted
variants were never published, and published variants no lab submitted are
absent. Small sample; widen before quoting in a report.

## The expanded corpus (2026-10-31 sweep)

| | Before the lookup fix | After |
|---|---|---|
| PubTator PMIDs resolved by Europe PMC | 41 of 2,075 | 1,769 of 1,809 (97.8%) |
| Open-access candidates triaged | 811 | 2,371 |
| Kept by the gate | 133 (16.4%) | 209 (8.8%) |

The recovered PubTator population keeps at roughly 5%, a third of the Europe
PMC rate, so the lookup fix added about 76 papers worth extracting rather than
the ~300 projected from the old rate.

LOVD was evaluated and rejected; see `AGENTS.md`. No LOVD data is stored.

## First full run on prompt v1, then numbered draft v4 (2026-10-31)

All 209 open-access papers the gate kept, extracted on draft v4 and challenged on draft c2 -- released as v1 and c1, see below.

| | |
|---|---|
| Extraction | 209 papers, 0 failures, **$17.58** ($0.084/paper; the pilot's $0.153 over-sampled big papers) |
| Challenge (c1, then c2) | 209 papers, 0 failures, **$13.89** |
| Papers with records | 101; 17 reviews, 13 functional and 10 "other" correctly yield none |
| Records | 233 |
| Distinct variants (crude key, before VEP) | **219** -- COL4A1 157, COL4A2 62 |
| Variants reported in more than one paper | **12** |
| Probands | 435, of which **187 (43%) come from 5 records in studies screening at least 1,000 people** |
| `n_tested` stated | 214 of 233 |
| Inheritance | de novo 45, inherited 46, unknown 344 |
| Quotes grounded | 653 / 655 |
| Reviewer verdicts | upheld 184, disputed 6, unverifiable 43; **fabricated 0 / 233** |
| Missed-variant reports | 286 grounded, **1 invented** -- the first invention on that side |
| Deterministic findings | 2 variant_type disagreements, 2 CNV-direction flags |

The 43% is why `n_tested` exists: without it, "435 known carriers" would hide
that nearly half were found by screening a population, one variant alone
contributing 174 from UK Biobank.

All six disputes are substantive. Three share a cause in our vocabulary, not
the model: `variant_type` has `deletion_cnv` and no class for a copy-number
gain, so a 41.7 Mb duplication had nowhere to go. `derive.py` now flags a gain
typed as a deletion -- 2 of the 3, no false positives -- and the vocabulary
fix waits for the next prompt revision, since any bump re-extracts every
paper.

## The papers we can see but cannot read (2026-10-31)

The triage-only pass ran the gate over the 768 candidates that are not open
access. It kept **265 (34.5%)**, against 209 of 2,371 open-access candidates
(8.8%). **More of the relevant literature is closed than open.** Closed
clinical journals -- Neurology, Stroke, Annals of Neurology -- are where case
reports are published, so the open-access corpus is less than half of what
the watcher should be aware of. These 265 are in the ledger as triaged and
kept, so the denominator is honest; none has been extracted.

## Prompt versions squashed to v1 (2026-10-31)

Nothing had been published and every in-scope paper had been extracted on the latest draft, so the drafts were retired and their numbering reset: extraction prompt draft v4 became **v1**, challenge prompt draft c2 became **c1**. Draft numbers elsewhere in this file refer to the retired drafts, which survive in git history.

| | before | after |
|---|---|---|
| Extraction rows in `data/raw/*/extractions.jsonl` | 395 across v1-v4 | 212, all v1 |
| Challenge rows in `data/curated/challenges.jsonl` | 361 (149 c1/v2, 212 c2/v4) | 212, all c1/v1 |
| Ledger events | 11,356 | 11,356 |

The older rows could not simply be relabelled: 20 rows were already called `v1`, and resume matches on the version string, so leaving them would have made pre-gate extractions count as current. They were removed, and the 16 papers that had only an older extraction -- all with zero records, all off-topic, none in current discovery -- now read `fetched`.

Ledger events were kept, not deleted. A first attempt dropped them, and that erased 4 papers from the denominator and the gate decision on 127 more, because for those papers a backfilled challenge event was the only place the metadata and triage verdict were written down. Each retired extraction or challenge event instead lost the fields that described the retired run (`prompt_version`, record counts, grounding counts, `challenge`) and kept the rest, with its stage set to `fetched`, which remains true. After the rewrite the folded ledger matches the old one except for those 16 papers moving from extracted or challenged back to fetched.

## Provenance backfilled, responses archived from here on (2026-10-31)

Every model-derived row now records the model that served it, the model requested, the effort and when it was written, and caches key on the requested model. Before this, triage and figure rows recorded a module constant rather than the model called: the config's `triage_model`, `triage_effort`, `figure_model` and `figure_effort` were never read. No row named the wrong model, because the constants matched the config, but changing the config would have made every new row misreport.

The existing rows were backfilled once, under `COL4A1A2_ALLOW_REWRITE`, from the best evidence available:

| Table | Rows | `written_at` from | Matched |
|---|---|---|---|
| `triage.jsonl` | 3,276 | the earliest ledger event carrying the same verdict reason | 3,276 exactly |
| `figures.jsonl` | 92 | the fetch time of the earliest snapshot that used the image | 92 |
| `challenges.jsonl` | 212 | the paper's challenged ledger events, in order | 212 |
| `extractions.jsonl` (2026-10-31) | 210 | the extracted ledger event at the same text hash | 210 |

These timestamps are when the ledger recorded the result, within seconds of the call, not the call itself. `requested_model` is the recorded model in every case; `effort` is the config value each ran under (extraction high, triage low, figures low) or, for challenges, the effort they already recorded.

Raw API responses were not kept before this date. The archive under `data/responses/` starts with the next paid call.

Two resume bugs surfaced while doing it. A paper whose text grew after it was challenged (a supplement arriving) read as already extracted at the new hash, because resume consulted the merged ledger fold, where a later `fetched` event overwrites the hash but not the stage. And `extract --model X` would have skipped every paper, because no key named a model. Both are fixed and tested.

## Cache writes went unrecorded on three call sites (fixed 2026-10-31)

Triage, figure and challenge rows kept `input`, `output` and `cache_read` and dropped `cache_write`, although all three send a cached system prompt; the spend total in `cmd_challenge` dropped it too, so `--budget-usd` stopped late. Extraction always recorded all four. The challenge cost reported above ($13.89) is therefore a slight underestimate: each call writes at most one short system prompt to the cache, so the error is bounded by that prompt's size at the cache-write rate, and it cannot be corrected after the fact because no raw responses were archived before today. All four counts are recorded from now on, through one `Reply.usage_row()`.

## Extraction results tracked (2026-10-31)

The 210 extraction rows moved from `data/raw/2026-10-31/extractions.jsonl` (untracked) to `data/curated/extractions.jsonl` (tracked), each gaining a `snapshot` field naming where its source text lives; the rows are otherwise byte-identical. This lets `publish` build from the repository alone, in CI. The rows carry short cited quotes and model output, never article text.

## First normalization run, Ensembl release 116 (2026-11-01)

`normalize` over the 233 current records: 204 distinct queries (165 coding-DNA, 33 protein-only, 6 bare coordinates), all answered, in 218 requests and 11 minutes. VEP takes about 3 s per answer and the client asks serially, so the 5/s budget is never approached. A second run made no requests.

| | Records |
|---|---|
| Keyed on coding-DNA HGVS on the reference transcript | 182 |
| Keyed at protein level (protein change only, reference residue verified) | 35 |
| No key | 16: 13 structural, `p.Gly1176del` (protein-only deletions are not sent), a fusion, an unspecified "mutation", and one bare coordinate whose base is G on both builds |
| Distinct keys | 203 |

What VEP probing settled first: only the current RefSeq version resolves (`NM_001845.5` is a 400, unversioned `NM_001845` a 500), so the reference transcript is always sent and the stated one recorded; `NM_001303110.2` and `ENST00000375820` number COL4A1 as `NM_001845.6` does, and `ENST00000360467` COL4A2 as `NM_001846.4`; the protein accessions are `NP_001836.3` and `NP_001837.2`.

**The extraction is internally consistent.** Of 116 coding records whose paper also gives a protein substitution, VEP's translation agrees with the paper in all 116, and VEP rejected no coding change for a wrong reference base. The check costs nothing and stays, but on this corpus it has found nothing. Flags raised: `build-inferred-grch37` 5 (all bare coordinates from one paper), `transcript-other` 4 (`NM_001303110.2`, two typos `NM_00185` and `NM_0018456.6`, and an `ENSP` accession), `build-ambiguous` 1.

VEP rewrote 4 coding changes into canonical form: `c.4611_4612insG` to `c.4615dup`, `c.1265dupC` to `c.1265dup`, `c.1812_1815delGCCTinsCCC` to `c.1812_1815delinsCCC`, `c.3326-7dupT` to `c.3326-7dup`.

**Grouping.** On the coding-DNA key, 12 variants appear in more than one paper, the same 12 as the crude spelling key measured earlier. Grouping at protein level, which joins protein-only records to coding ones, finds 16: p.Gly888Arg and p.Gly1239Arg (three papers each), p.Pro352Leu, p.Arg1063Ter and COL4A2 p.Gly800Arg had been split by spelling. A protein-level group can join different coding changes with the same protein consequence, so a roll-up must list the coding keys under it rather than merge them.

**Revised the same day: candidates in order of precision.** A record can give more than one description of its variant, and `normalize` now tries them in order, coding change, then bare coordinates, then protein change, keying on the first that resolves and asking about the next only when one fails. Coordinates had been tried after a protein change, so 4 records carrying both were keyed on the protein when their coordinates fix the nucleotide change; 2 others have coordinates whose reference base is the same on both builds and now fall back to their protein change, with `build-ambiguous` kept as a flag. The coordinate path also gained the protein cross-check. Result over the 233 records: coding 186 (from 182), protein 31 (from 35), none 16, distinct keys 202; flags `build-inferred-grch37` 9, `build-ambiguous` 3, `transcript-other` 4. The change cost 27 requests.

## First per-variant table (2026-11-01)

Built by `publish` from the 167 confident records: 160 carry a variant key and group into **148 variants** (COL4A1 102, COL4A2 46; 130 grouped on the protein change, 18 on the coding change, mostly UTR and splice). The 7 unkeyed records are structural variants and stay in the evidence table only.

| | Variants |
|---|---|
| Reported in more than one paper | 10 |
| Proband range wider than a single number | 9 |
| More than one coding change under one protein change | 1 (p.Gly888Arg: `c.2662G>A` and `c.2662G>C`) |
| With population-screen carriers | 2 (5 carriers; the 174-carrier biobank record is not in the confident set) |
| With a paper reporting a confirmed de novo case | 25 |

Summed over variants, probands run from 150 (every possible overlap real) to 161 (papers independent). The range is narrow because few variants recur in this release, not because overlap has been resolved: most variants appear in one paper, where the range is a single number by construction. The widest are p.Gly1239Arg and p.Gly888Arg, 1 to 3 probands across three papers each.

## Abstract-only extraction of closed-access papers (2026-11-03)

The gate had kept 214 papers with no open full text. 48 have no abstract either, only a title, and were not extracted. The other 166 went through the unchanged pipeline (prompt v1, challenge c1) on title and abstract alone: a seeded sample of 40 first, then the remaining 126.

| | Sample of 40 | All 166 |
|---|---|---|
| Papers yielding records | 21 | 63 |
| Records | 24 | 75 |
| Quotes not matching the abstract | 0 | 0 |
| **Confident** (upheld, unflagged) | **14** | **46** |
| Upheld but low confidence | 8 | 23 |
| Unverifiable | 2 | 5 |
| Disputed, with a grounded quote | 0 | 1 |
| Cost, extraction and challenge | $1.16 | $4.28, about $0.026 per paper |

The sample ran high: it projected 55 to 60 confident records and the whole set gave 46, 0.28 per paper. The low-confidence records are what they should be: abstracts that say "a novel COL4A1 mutation" without naming it, and large 13q deletions or duplications.

Effect on the release: evidence rows 167 to 213, variants 148 to 180. Of the 41 variant keys the abstract records carry, 6 were already in the table from full texts.

Abstract-only is computed, not taken from the model: the release's `abstract_only` column reads the ledger's `fetched` event for the exact text extracted. The model's own `input_was_abstract_only` disagrees with it on 4 papers read in full.

The fetch that built the snapshot also found 86 open-access papers with no extraction at their current text: 51 never extracted, and 35 whose text had grown (165 supplementary files parsed, 44 figures transcribed from bundles that arrived this time). Europe PMC's full-text endpoint returned HTTP 500 on every retry for 42 articles during this fetch; one of them had aborted the first attempt, until a full text that keeps failing became a fallback to NCBI rather than an exception.

## The open-access backlog, and front matter that passed for full text (2026-11-04)

The 2026-11-03 fetch left 86 kept open-access papers with no extraction at their current text: 51 never extracted and 35 whose text had grown, mostly from parsed supplements. `extract` and `challenge` ran over the snapshot with budgets of $12 and $6. Plain `extract` also took the 48 kept papers that have a title and no abstract, which the abstract run had left out.

| | Full text | Title only |
|---|---|---|
| Papers | 86 | 48 |
| Papers yielding records | 40 | 3 |
| Records | 120 | 3 |
| Cost, extraction | $6.08 | $0.38 |

The challenge ($4.41 for all 134) upheld 113 records, disputed none and could not verify 10. It also reported 127 grounded "missed" variants, nearly all association SNPs, mouse alleles and polymorphisms the extractor was right to leave out, so that count is still not a recall figure. The meter matched `col4a1a2 spend` to the cent on both runs.

Effect on the release: evidence rows 213 to 252, variants 180 to 211. Re-extraction gives records new keys; matched on paper, gene and HGVS, 39 variants are new and one was lost: 36786861 COL4A1 c.*31G>T, upheld and grounded, now rated low confidence by the model. Other changes in re-extracted papers are mostly counts read differently (31922066 `n_tested` 18 to 179) and, in 34531397, protein changes written with one-letter codes.

**Front matter passed for full text.** For 33 papers PMC returns XML with a title and abstract and no body, 27 of them saying in a comment that the publisher does not allow the full text to be downloaded as XML. Fetch counted any XML as full text, so these were extracted under a FULL TEXT label and 7 released rows showed `abstract_only` false. Fetch now requires a body, supplement or figure (`PaperText.is_full_text`), and records a `fetched` event when a text's classification changes even if the text does not. A re-fetch at a budget of $0 corrected the 33 papers without changing any text, so no extraction was redone.

**A title is not evidence.** The three title-only records ground, because their quotes are the title, and only the model's own low confidence kept them out of the release. Fetch now records `has_abstract`, and `publish` flags `title_only` on every record from a paper with neither full text nor abstract, so none can be confident. The re-fetch wrote `has_abstract` for all 3,139 papers once: 121 have none.

Known and not fixed here: a somatic COL4A1-VEGFD fusion in myofibroma (33830670) is counted as 2 probands, and a duplication of both genes (31719132) is filed under COL4A1 alone. Both are extraction-prompt questions.

## What the API approach misses: a coverage audit (2026-11-04)

Three read-only audits of the v0.2.0 data, each against something other than our own pipeline: discovery against the papers ClinVar, NCBI Gene and our kept papers' reference lists cite; triage against PubTator's full-text search snippets, already in the HTTP cache; and fetched content against the XML and bundles on disk. 695 network requests, all through `PoliteClient`; no Claude calls.

**Discovery lost nothing to slicing or paging.** Every reference-set paper the query matches is in the ledger. Of 2,031 reference-set PMIDs, 1,603 were not: 204 predate the window (13 describe families before the gene was known, none with variants), about 1,347 are off topic (canstatin, Alport, GWAS, guidelines), and 52 in the window are relevant or likely so. All 52 are misses of wording: the gene named as a protein phrase (2), no abstract or one that never names the gene (8), the gene only in the body or a table of an exome or panel cohort (32), or a disease named without the gene (10). PubTator's search had not returned them either.

| Change | Adds | Catches |
|---|---|---|
| `CHEM:` and `KW:` gene fields | 84 candidates | case reports with no abstract |
| Five narrow protein phrases | 33 | e.g. the 2006 porencephaly and stroke paper, a 2025 exome cohort |
| Retinal arteriolar or arterial tortuosity | 68 | about 15 familial case reports |
| ClinVar single-gene records' citations, a third source | 116 not in the ledger, 36 relevant | cohorts reporting our genes in a table |

Porencephaly (+383) was left out. Of 149 `no_pmid` drops, 6 of 7 relevant preprints already had their published version in the ledger; the seventh (39743006) is matched by "collagen type IV genes". PubTator's search ignores `page_size` and serves 10 per page; `size` is honoured, which takes the COL4A1 query from 180 requests to 18.

**Triage misses what the abstract does not say.** Of 2,797 rejects, 331 were judged by hand from abstracts and snippets. No abstract was misread. 20 verified false negatives, all open access, are cohort or diagnostic screens built around another gene whose COL4A1/COL4A2 carriers appear only in the body (36035189, an HTRA1 cohort listing 3 COL4A1 and 1 COL4A2 pathogenic variants, is the clearest). Estimate for the whole reject pile: 25 to 55. `pubtator.snippet_carrier` reads the snippet and flags 71 rejects, among them 15 of the 20 (11 of the 13 with an explicit carrier).

The PubTator abstract-linked variant, which overrode the model, kept 47 papers the model rejected. All 47 yielded no variant: 35 linked only an rs number, and the rest were mouse alleles mapped to the human gene, a review and a COL4A5 paper. It no longer overrides an answer.

**Fetched content: two parser bugs.** `jats_to_text` looked for `<body>` only under the root, and NCBI efetch wraps the article in `<pmc-articleset>`, so all 24 texts from the NCBI fallback lost their bodies and were extracted from the abstract under a full-text label. It also rendered only the `<sec>` children of a body, dropping paragraphs beside them. Over the 306 stored texts, the fix changes 78 (24 wrapped, 54 with loose paragraphs), every one gaining text, and leaves 228 byte-identical; 35150448, 36 fetuses with COL4A1/COL4A2 variants, had yielded nothing.

| Gap | Papers | Confident records lost (estimated) | Fixed |
|---|---|---|---|
| Closed access, no PMCID | 214 | about 125 | no: needs publisher sites |
| efetch stub ("publisher does not allow downloading") | 27 | about 17 | no |
| NCBI wrapper and loose paragraphs | 24 + 54 | 8 to 33 | yes |
| Supplement cap reached; 362 rows naming our genes lost in 13 | 25 | 30 to 90 | yes: caps raised, and a file that still does not fit is cut to rows naming our genes |
| ZIP files inside the bundle never opened | 11 | 5 to 15 | yes |
| Tables published only as images | 13 | 5 to 30, none confident, being figure-sourced | yes, through the figure gate |
| Bundle download timed out | 7 | small | deadline raised to 180 s |

Two known limitations were stale: the 48 title-only papers had all been extracted (3 records, none confident), and no body figure is lost to TIFF, since every one has a JPG or WebP rendition.

## Extraction by Claude Code subagents while API credit ran out (2026-11-05)

Credit ran out with 34 kept papers unextracted. To keep working, `export-inputs` writes each paper's system prompt, output schema and user message (the same `user_content` the API receives), Claude Code subagents answer them, and `import-extractions` grounds the answers and stores them under `requested_model = "claude-code-subagent"`. That label makes them a comparison model like `extract --model X`. They never become current, never reach the ledger, and never enter the table. They have no usage, stop reason, archived response or effort setting, and `served_model` is what the session reported rather than what an API response named.

**Pilot.** 15 papers that already had current API extractions on identical text were stratified by size: 2 abstract-only, 2 full texts with no variants, 6 with 1-3 variants, 3 with 4-9, and 2 with 10 or more (seed 20261105). Each subagent read one paper in its own context. It never saw the API answer and was not allowed to check quotes with tools. Agreement against the API rows:

| | Agreement |
|---|---|
| `paper_type`, `has_variant_level_data` | 15/15 |
| Variant set | 74/74 on both sides; none missed and none extra. One paper gives only GRCh37 coordinates and was matched by position. |
| `variant_type` | 74/74 |
| Probands, families, tested, the four inheritance counts | 566/566 |
| `n_total_carriers` | 56/74. All 18 disagreements are the API leaving it null and the subagent inferring a number; the schema says null. |
| Phenotype systems | 69/74. In one cohort the subagent counted the cohort's entry criterion (white-matter lesions) as `small_vessel` for four carriers; in one case report the subagent left `small_vessel` off. |
| Quotes grounded | Subagents 165/165, API 161/161 |

Both sides are Opus 5.5 reading the same input, so this measures reproducibility, not accuracy. The sample also excludes the two papers the API declined mid-output. The backlog prompts therefore add one sentence, restating the schema's own rule that `n_total_carriers` is null unless stated. One subagent wrote a throwaway formatting script against instructions; it checked no quotes. The API cost of the 15 papers was about $2.30; the subagents used about 955k tokens on the Claude Code plan.

**Backlog.** `export-inputs` found 34 papers. The 27 abstract-only papers went to three subagents, nine each; each of the 7 full texts got its own subagent. Every answer validated, grounded and imported (`import-extractions`, 0 rejected). The pilot's 15 answers were imported under the same label, so the comparison can be reproduced from tracked files. (Those rows were dropped before landing on 2026-12-08, with the backlog's; the commands are now `col4a1a2-dev subagents`, and [validation](validation.md) summarizes what they showed.)

- **The 27 abstracts:** none reports a variant in a named individual. Most are off-topic hits: guidelines, other collagens, linkage studies done before the genes were known. Three need full text to rule out: 16374828, a COL4A1 porencephaly family whose variant is named only in an earlier paper; 20805207 and 7605270, which have a title and nothing else.
- **The 7 full texts:** six have no new variant-level data (three reviews, a methods paper, a case report with no genetic testing, and a functional study). One variant comes from 40629513: COL4A2 c.4951C>T (p.Arg1651Cys) in one family, with 5/5 quotes grounded.
- **The two papers the API declined mid-output:** both were answered without a refusal. 39216230 gave no records; 40629513 is the one above.

The ledger still reports these papers as kept but not extracted, which is correct: the configured model has not extracted them. The ledger's backlog of 35 and the export of 34 differ for two reasons. Four exported papers have a ledger extraction on older, shorter text. Five ledger papers (36090564, 39305096, 36360323, 41178378, 39558648) were kept in 2026-10-30 snapshots and are absent from 2026-11-04-coverage, which is worth investigating as a discovery question.

**Challenge.** None of the 243 API extractions on the coverage snapshot had been challenged, because the fetch changed their text and a challenge is keyed on text. `export-challenges --records some` exported the 80 papers that have records (263 records). 29 subagents reviewed them, one to six papers each, packed to about 140k characters per agent, plus one for the backlog's single record. `import-challenges` ran `challenge.check` on every answer. All 81 were complete, and none was rejected.

| | Subagent reviewer, these 81 papers | API reviewer, 210 earlier papers with records |
|---|---|---|
| Records | 264 | 435 |
| Upheld | 245 (92.8%) | 370 (85.1%) |
| Disputed, quote grounded | 9 | 7 |
| Unverifiable | 10 (3.8%) | 58 (13.3%) |
| Fabricated refutations | 0 | 0 |
| Missed variants, grounded / invented | 155 / 0 | 167 / 1 |

The samples differ, so the columns are context, not a paired comparison. The subagent reviewer calls far fewer records unverifiable, which would make it the more lenient reviewer if the samples were alike. That has not been measured, and it is the reason these rows stay out of `is_confident`. Had they counted, 145 of the 263 records would be confident.

- **Disputes:** 7 of the 9 are `n_families` on carriers found by cohort screening, where the prompt's definition makes the count 0. One is an `n_tested` denominator, and one is a de novo call the paper attributes to parental mosaicism.
- **Missed variants:** 124 of the 155 come from two papers. 30413629 has a transcribed figure listing about 70 variants without per-patient data. 38392956 has supplementary tables of previously published variants. Most of the rest are previously reported variants cited for context, or common SNPs.

**Paired comparison with the API reviewer.** The subagent reviewer reran on 25 papers the API reviewer had already judged on identical text and records: 82 records. 12 papers were picked because the API had not upheld everything there; the other 13 were drawn at random from the clean pool. The verdicts stay in the scratch directory and were not imported, because these records already have an API review.

| API verdict | Subagent verdict | Records |
|---|---|---|
| upheld | upheld | 27 |
| upheld | unverifiable | 2 |
| unverifiable | unverifiable | 22 |
| unverifiable | upheld | 27 |
| disputed | disputed | 3 |
| disputed | unverifiable | 1 |

- **Overall:** agreement is 52/82, and missed variants overlap 16 of the API's 30 and the subagent's 26, with none invented.
- **Leniency:** the subagent reviewer is more lenient, but in one specific way. It never upheld a record the API disputed. It upheld 27 of the 49 the API called unverifiable, and 25 of those are in one paper, 42099677. That paper's 38 records come mostly from a transcribed figure, and the API marked every one unverifiable; the subagent upheld 25, keeping unverifiable for the 13 whose labels the transcription itself flags as low confidence.
- **Without 42099677:** the two reviewers agree on 39 of 44 records, and the disagreements run both ways (2 more lenient, 3 stricter).

So the difference is a policy on figure-sourced records, not general laxity. Since `review_flags` already flags figure-sourced records, a subagent `upheld` on one would not make it confident anyway. That is evidence, not a decision. The rows stay out of `is_confident` until someone chooses otherwise.

**The 163 papers with no records** were reviewed in a second pass: 36 subagents, up to 8 papers each, all imported and complete. For these papers the review can only report missed variants.

- **Totals:** 151 missed variants were reported, all of them found verbatim in the source (none invented), from just 12 papers.
- **Where they come from:** 134 of the 151 are from three secondary sources that re-list published variants. 35699195 is a systematic review whose supplementary tables lost their gene headings, so its 100 entries are assigned to COL4A1/COL4A2 only by inference. 36270382 is a cerebral palsy variant database with 21 entries, and 27794444 is a genotype-phenotype review with 13. The rest are common GWAS SNPs, variants cited from other papers, and two human glycine substitutions tested in zebrafish (41248836).
- **What it means for the extraction:** no paper with a newly reported patient had a variant printed in its text that the extraction missed. So on this corpus, a zero-record extraction is an empty paper, not a total miss.

The reviewers also named a gap that string-matching cannot see: variants that exist but are not in our text.
- **Variants only in figures or supplements we did not read:** 35150448 reports 36 fetuses with COL4A1/COL4A2 variants, listed only in Figure 2 and Supporting information S1. 25590979 (Table S7), 37152446 (eTable 2) and 40290421 (Table S3) are the same kind. The parsed eTable 3 of 37495379 stops before its small-vessel rows, where its 40 COL4A2 carriers would be.
- **Title-only records:** 30389176, 26967753, 33080177, 37481450, 41196254 and 42687455 are about familial retinal arteriolar tortuosity, a COL4A1 phenotype, and we hold only a title for each.

These are the next coverage work, and none of them needs the API to find.

## Three loose ends from the coverage run (2026-11-05)

- **Deep intronic offsets were derived as splice.** `derive_variant_type` called any `c.N±M` change splice, so `c.1340-458delC` contradicted the model's correct `intronic`. Now an offset of at most 10 bases is splice, 50 or more is intronic, and anything between is no opinion. A range from an intron into the exon (`c.2345-12_2346del`) is splice whatever the offset. Over the 343 current records where nomenclature decides, disagreements with the model fell from 9 to 4.
- **Five kept papers are missing from the coverage fetch:** 36090564, 39305096, 36360323, 41178378 and 39558648. Only PubTator ever found them, in runs on 2026-10-30. The coverage fetch paged both PubTator queries to the end (1,796 and 976 hits), and none of the five is in the results, or in any cached search page. PubTator's index no longer returns them for `@GENE_COL4A1/2 AND @VARIANT`. Their titles name other genes (ACTN4, KIF26A, Alport hearing loss, fetal genome sequencing), and they were kept under the earlier triage rule. The rule changed on 2026-11-04 so that an abstract-linked variant no longer overrides the model's "no". They stay in the ledger's backlog, which is honest: the backlog lists papers that were kept and never extracted.
- **20805207 is title-only for a reason.** It has a PMCID, but PMC marks it `open-access no` and returns front matter only, with no `<body>`. Abstract-only is the correct outcome, not a parser miss.

## A review rubric, calibrated with subagents (2026-11-05)

Review prompt `c1` defined the three verdicts but not how much support `upheld` needs, and upheld verdicts carried no reason. The paired comparison above traced most disagreement to that gap. Prompt `c2` adds a rubric:
- **Field by field:** the reviewer judges gene, variant, the three counts, the inheritance counts and the evidence quotes. Each is stated, contradicted or unsettled, and the record gets the worst outcome. A plausible value the text never gives is unsettled, so a figure entry is not a count of 1 by default.
- **Every verdict carries a sentence:** a new `basis` field for upheld, `problem` otherwise.
- **Three recurring cases:** de novo is confirmed only when parental testing is stated; inheritance needs the proband identified; a bad evidence quote is unsettled, never grounds for a dispute.
- **`deletion_cnv` covers gains:** the reviewer sees only the type's name, and the API had disputed three duplications as mislabelled.
- **Missed variants follow the extraction scope:** variants cited from other papers and association-study polymorphisms are left out, as the extraction prompt already requires.

The subagent brief also forbids assigning verdicts with code. One `c1` reviewer had upheld 25 records with a script that defaulted to upheld and listed exceptions.

The same 25 calibration papers (82 records, 38 figure-sourced) were reviewed in two rounds, each by two independent subagent runs. Round 1 used the rubric without the three recurring cases; round 2 is the final `c2`.

| Comparison | All | Not figure-sourced | Figure-sourced |
|---|---|---|---|
| API `c1` vs subagent `c1` | 52/82 | 39/44 | 13/38 |
| API `c1` vs subagent `c2` | 67/82 | 29/44 | 38/38 |
| Subagent `c2` round 1, run a vs run b | 78/82 | 40/44 | 38/38 |
| Subagent `c2` round 2, run a vs run b | 80/82 | 42/44 | 38/38 |

| Reviewer | Upheld | Unverifiable | Disputed | Missed variants |
|---|---|---|---|---|
| API `c1` | 29 | 49 | 4 | 30 |
| Subagent `c1` | 54 | 25 | 3 | 26 |
| Subagent `c2` round 2, run a | 20 | 62 | 0 | 0 |
| Subagent `c2` round 2, run b | 20 | 62 | 0 | 0 |

- **Auditability:** every `c2` verdict carried its sentence. No dispute was fabricated and no missed variant invented.
- **Figure-sourced records:** all 38 are unverifiable under `c2`, as the API said, against 25 upheld under `c1`.
- **Against the API, `c2` is stricter.** 11 records the API upheld are unverifiable under `c2`, almost all in abstract-only papers that never state the family, the per-patient assignment or the variant. The API's 3 disputes on copy-number gains and its 30 missed variants (cited variants and association SNPs) were the API misapplying its own prompt's scope, and `c2` drops them.
- **What is left between the two round-2 runs:** two records, both `n_families` with no family described: a single-patient abstract (31416498) and a partly trio-tested cohort (35531120). The database's definition covers cohort screening but not a single case whose family is unmentioned. That is a gap in the extraction definitions, not in the rubric.

`c2` is not in the code yet. Bumping the prompt version makes every `c1` review stale: the confident set would be empty (514 records, all not reviewed), and `check` refuses the commit because the ledger's 474 challenged papers would have no current review. So the prompt change lands in the same commit as the re-review under it, once it is decided whether subagent reviews may count.

## Spend, reconciled against the Console (2026-12-03)

The Console's November cost export bills $38.44 for 2026-11-03 to 11-05, the only November days with spend. `col4a1a2 spend` tallies $38.45 from the response archive for the same calls. The archive and the meter agree to the cent.

| Day | Console | Archive calls |
|---|---|---|
| 2026-11-03 | $3.39 | 190 |
| 2026-11-04 | $13.20 | 801 |
| 2026-11-05 | $21.86 | 291 |

- **The other ~$61 of the ~$100 spent was in October,** before the archive existed (it starts 2026-11-03 21:40 UTC). `spend` estimates that period at $34.26 from table rows. Rows keep only the call that produced them, so retries, errored and truncated calls, probes and dev comparisons are missing. The figure is a lower bound, and `spend` now says so.
- **Every call since is archived and metered,** at the rates of the model that served it. Batch answers are billed at half price, and both the meter and the tally apply that factor (`batch_id` on the archived record).

## The c2 rubric, stress-tested across the corpus with subagents (2026-12-03)

Every paid review is archived against its exact request, so changing the rubric after the API has run means paying for the whole re-review again. Before spending, subagents reviewed all 196 papers with records outside the 25 calibration papers (432 records) under the November `c2` text. Each also logged where the rubric failed to decide a case. These rows are comparison data only: they are not imported, and they never count.

| Verdict | Records |
|---|---|
| upheld | 305 |
| unverifiable | 125 |
| disputed | 2 |
| missed variants | 4 |

- **Process checks.** Every answer was written as literal JSON, and no command generated verdicts or sentences. No reason sentence repeats anywhere among the 432 verdicts. One reviewer first filled shared sentence tails from a shell variable, then rewrote all 30 by hand.
- **Rubric gaps.** 204 gaps across 142 papers. By field: `n_families` 52, `n_tested` 29, inheritance 61 (unknown 20, de novo confirmed 16, inherited 15, other 10), variant designation 20, missed-variant scope 17, `n_probands` 16, others 9.

Decisions, folded into `c2` before the API runs it:

| Gap | Ruling |
|---|---|
| `n_families` for cohort carriers | 0 is stated for a screened carrier with no family study described; 1 is stated when the text describes the family or tests a relative (trio parents count), and for a single-patient report; otherwise unsettled. A family count alone never disputes a record. |
| Inheritance | Abstain when the paper does not say. The paper's words or the field's shorthand count as stated: trio sequencing, "absent in both parents", a PS2 code, m/p segregation codes, a named carrier parent. Silence states "unknown". |
| No real designation ("a COL4A1 mutation") | The variant field is unsettled, so the record is never confident. |
| `n_tested` | Stated if the text gives that number as a denominator, or 1 for a single-patient report. Never grounds for a dispute. |
| Missed-variant scope | Leave out gene-burden input lists, calls that failed validation, and rows cut from a truncated table. A two-gene copy-number change recorded for one gene goes in notes. |
| Gene of a cytoband deletion | Stated only if the text says the gene lies within it. |

Two fresh subagent runs reviewed the 25 calibration papers (82 records) under the final text.

| Comparison | Agree |
|---|---|
| Final run a vs run b | 79/82 |
| Final run a vs November round 2 | 79/82 |

- **The three splits:** the two records of one cytoband deletion, since fixed by the gene ruling, and one variant of uncertain significance given only as a table row.
- **Tomorrow's gate:** the API under the final `c2` must match at least one subagent run on 79 of the 82 records, or the rubric is revised before the full re-review.
- **Zero-record papers (412):** not reviewed by subagents. Their review is only the missed-variant list, whose scope ruling above came from the papers with records.

## Survey coverage audit (2026-12-03)

Three review papers tabulate COL4A1/COL4A2 variants against the papers that reported them. We used their tables as an outside reference: for each (variant, cited paper) pair, does our current extraction table have that variant for that PMID, and if not, why not? The audit ran offline from snapshot texts, the tracked ledger and the current extractions (`rows.latest_extractions` with the configured model, 633 papers). The script and its full output are in `data/cache/survey-audit/` (`audit.py`, `results.json`). Both are untracked. (Since 2026-12-08 the audit is `col4a1a2-dev survey`, matching through the shared keys; it reproduces this run pair for pair on the same data. See [validation](validation.md).)

Method:

- **Tables parsed by script.** 38392956 from Supplementary Table S3 as parsed from its PDF. We used S3 because our parse of S2 is row-capped. 22914737 from JATS Tables 2 and 3, keeping row spans. 36270382 from Supplementary Table 7, with VEP's canonical HGVSc from Supplementary Table 2 as an alternate spelling.
- **Citations resolved to PMIDs** through each survey's JATS reference list. The ledger, by DOI and then by title, was the fallback, but it was never needed.
- **Matching.** A pair counts as covered when a current record for that PMID shares a c. change, a p. change or an rsID. We normalized one- and three-letter amino acids, dropped `p.`, brackets and transcript prefixes, cut frameshifts at `fs`, and used the record's own VEP keys from `normalized.jsonl`. We also used c.→p. from VEP answers already on disk.
- **Text kind.** `abstract_only` and `has_abstract` come from the ledger's `fetched_texts` for the extracted text hash, the same facts `publish` uses. The model's notes were not used.

### Per survey

| Survey | Variants | Cited papers | Pairs | Covered | Abstract only | Title only | Kept, not read | Not in ledger | Out of scope | Unresolved refs |
|---|---|---|---|---|---|---|---|---|---|---|
| 38392956 (S3) | 53 | 53 | 57 | 29 | 15 | 10 | 1 | 2 | 0 | 4 |
| 22914737 (T2, T3) | 42 | 25 | 51 | 13 | 30 | 6 | 2 | 0 | 0 | 0 |
| 36270382 (ST7) | 21 | 7 | 21 | 10 | 0 | 0 | 0 | 8 | 3 | 0 |

- 22914737's covered count includes 2 pairs matched by hand (see below).
- "Out of scope" means association-study rsIDs. The extraction prompt excludes these by design.
- The 4 unresolved references in 38392956 have no PMID or DOI in the survey's reference list and no title match in the ledger. They are a Portuguese-language journal, a conference abstract, a Japanese-language journal and a small non-indexed journal. They are probably not in PubMed; we could not confirm that offline.

### Pooled

Pairs are deduplicated across surveys on (gene, variant, PMID). That gives 114 pairs over 71 papers. Without the 3 association SNPs, 111 pairs are in scope.

| Outcome | Pairs | Share of 111 |
|---|---|---|
| Covered (44 by notation, 1 by hand) | 45 | 41% |
| Extracted from abstract only, variant not recorded | 38 | 34% |
| Extracted from title only, variant not recorded | 15 | 14% |
| Not in ledger | 10 | 9% |
| In ledger, kept by triage, no open full text (`kept_not_read`) | 3 | 3% |
| Full text held and extracted, variant missed | 0 | 0% |

Coverage by the kind of text we extracted from:

| Text extracted | Covered | Not covered |
|---|---|---|
| Full text | 24 | 0 |
| Abstract only | 20 | 38 |
| Title only | 1 | 15 |
| No extraction (in ledger) | 0 | 3 |
| Not in ledger | 0 | 10 |

- **When we hold the full text, we find the variant.** All 24 full-text pairs are covered. Only one needed a hand match.
- **Every miss is a missing text.** Either we have no full text, or the paper was never a candidate.
- **The cited literature is old and closed.** The uncovered abstract- and title-only papers are mostly 2004–2014 case reports and family studies in subscription journals. None is open access in Europe PMC.
- **No abstract-only miss was an extraction error.** For every uncovered abstract- or title-only pair, a text search for the variant (c. form, three-letter and one-letter protein forms) finds nothing in our text. Abstracts of that era say "a novel COL4A1 mutation" without naming it. The model either recorded an unnamed variant or returned no records.
- **"Not in ledger" means discovery missed the paper, not that a filter dropped it.** There are 4 papers: an exome cerebral palsy cohort (JAMA 2021, 7 pairs), a cerebral palsy sequencing study (2019), a renal cysts letter (2018) and a nephrology Q&A (2018). The likely cause is that none names COL4A1/COL4A2 in its title or abstract, so our query and PubTator would not surface them. That is an inference; we did not check their abstracts offline.

### Hand checks (step 3)

- **19840616**, survey designation `p.P1530_M1531dup`. Before hand checks this was the only "full text held, variant missed" pair. Our record is the paper's own nonstandard `c.4582–4586dupCCCATG`, an in-frame 6-nt duplication with no protein change stated. Same variant; only the notation differs.
- **22333902**, survey designation `p.R1069fs`, abstract only. Our record is `c.3206delC`. 38392956 cites the same paper for `c.3206delC`. VEP 3′-shifts the deletion to `c.3207+1del`, so there is no protein key to join on. Same variant.
- **Survey errors and disagreements:**
  - 38392956 S3 writes `p.Prp654Gln`, a typo for Pro.
  - 22914737 lists `p.G528D` for the HANAC families. 38392956 lists `c.1583G>A, p.Gly528Glu` for the same two papers, and c.1583G>A (GGA→GAA) gives Glu. We cannot check either against our text, which is abstract only.
  - 22914737 writes the start-codon variant as `p.M1L`; 38392956 writes it as `c.1A>T`. These are the same change.
- **36270382 Supplementary Table 7 is row-capped in our parse (67 of 174 rows, gene rows kept).** The 21 COL4A1 rows and 7 papers we recovered match the feasibility count.

### Texts that would recover the most pairs

These 36 papers account for all 66 uncovered in-scope pairs. The 11 with two or more pairs account for 41.

| PMID | First author, journal, year | Pairs | Our state |
|---|---|---|---|
| 33528536 | Moreno-De-Luca, JAMA, 2021 | 7 | not in ledger |
| 22134833 | Livingston, Neuropediatrics, 2011 | 5 | abstract only |
| 18160688 | Plaisier, N Engl J Med, 2007 | 4 | abstract only |
| 19949034 | Alamowitch, Neurology, 2009 | 4 | abstract only (has PMCID, not OA) |
| 21357838 | Meuwissen, Neurology, 2011 | 4 | title only |
| 22574627 | Shah, Dev Med Child Neurol, 2012 | 4 | abstract only |
| 16107487 | Breedveld, J Med Genet, 2005 | 3 | abstract only (has PMCID, not OA) |
| 20818663 | Plaisier, Am J Med Genet A, 2010 | 3 | abstract only |
| 22209247 | Jeanne, Am J Hum Genet, 2012 | 3 | abstract only (has PMCID, not OA) |
| 15905400 | Gould, Science, 2005 | 2 | abstract only |
| 21500141 | Vermeulen, Neuropediatrics, 2011 | 2 | abstract only |

- **Five uncovered papers have a PMCID but are not open access:** 19949034, 16107487, 22209247, 31903434 and 20805207, worth 12 pairs. Any route to their text is a licensing question first (`docs/sources.md`). The fetcher is not at fault.
- **Many named variants are not in our table.** The founding papers for the HANAC (Plaisier, Alamowitch), porencephaly (Gould, Breedveld) and calcification (Livingston) phenotypes are all abstract only here. The table is weakest exactly where the disease was first described.

Machine-extracted and machine-matched, spot-checked by hand on the 2 pairs above only. For research use; not clinical advice.

## The c2 review, through the API (2026-12-04)

Every current extraction re-reviewed under `c2`, the field-by-field rubric of 2026-12-03, through the Message Batches API. The rubric's text and rulings are in the entry above.

**Calibration first.** On the 25 calibration papers (82 records), the API under c2 matched one of the two final subagent runs on 79 of 82 records, exactly the gate. Two of the three misses are the API being stricter than the rulings. For 22333902 (abstract only) it held back both records over a missing denominator and unstated inheritance, where the rulings make silence a stated unknown and n_tested decide nothing. In the third, 37830085, the API upheld a maternal inheritance the text does state (Sanger sequencing in the mother, father wild type) and both subagent runs abstained. Cost $0.57.

**The full run.** 633 papers in three batches, the 25 calibration papers replayed from the archive. 0 refused, 0 failed. Cost $14.59 ($4.18, $1.56 and $8.85 by snapshot), against a runbook estimate of $20-25.

| | before (c1) | after (c2) |
|---|---|---|
| confident records | 163 | 209 |
| confident variants | 140 | 147 |
| papers with a confident record | 103 | 116 |

c2 verdicts over the 514 current records are 267 upheld, 245 unverifiable and 2 disputed. The table grows even though c2 upholds less, because 263 records had never had a counted review: they were extracted after the credit ran out, and their only reviews were subagent comparison rows. Under c2, 156 of them are upheld. On the 251 records the API reviewed under both prompts, c1 upheld 198 and c2 upholds 111. Of the 88 that moved from upheld to unverifiable, most are abstract-only papers with no inheritance or no family statement, which is the abstention the rulings asked for.

**One dispute is the rubric's fault, not the record's.** 39350129: both parents tested negative but "paternity/maternity testing was not performed", and the extraction prompt says that is `inh_de_novo_assumed`, never confirmed. c2's de novo rule lacks that exception and disputed a record that followed the extraction prompt. The other dispute, 37237429:1 (an ACMG PS2 code read as confirmed de novo), follows the rulings. The two prompts state de novo separately; a future c3 should take the definition from the extraction prompt rather than restate it. One held-back record does not justify a ~$15 re-run on its own.

Machine-reviewed; the API review is calibrated against subagent runs, not yet against human labels. For research use; not clinical advice.

## First record labels: 50 published records (2026-12-05)

One person, not a clinical geneticist, labeled the first 50 records of the seed-42 published queue on the review page (`labels/sample.json`, `labels/record_labels.jsonl`). The questions changed during the first 20: organ systems were dropped, and inheritance and families were recast as "did the paper test the parents?" and "is it a case report, or were other relatives tested or examined?". Records 1-20 were then revised with Claude Code explaining terms and rules, having seen Claude's answers, so their labels are not independent. Records 21-50 were labeled under the final questions with no coaching.

| | records | judged ok, every question answered | every field agrees with Claude |
|---|---|---|---|
| 21-50, blind | 30 | 25 | 16 (64%) |
| 1-50, after revision | 50 | 42 | 28 (67%, 95% 52-79%) |

**Adjudication.** Claude Code read every disagreement in 21-50 against the quotes and the text. In none of the 13 records was Claude's record contradicted by the text under the rules. The label disagreements came from: a three-family record labeled as one patient; "both parents had the wild-type genotype" read as inherited; "DNMs" and a 256-trio study not read as tested parents; "variant absent in several other family members" read as inherited; "one sporadic patient" read as three; case reports and screened cohort carriers given the wrong family count; and a "de novo" deletion with no parental testing described, labeled confirmed. One more exposed a gap in the page, not an error: when one parent tested negative and the other was unavailable, no parents answer fits, and a tested parent did not count toward families.

**One confirmed Claude error in 50**, found in the first 20: 40932096 studies somatic variants in aneurysm walls, so its carrier record is not a germline carrier. The c2 review upheld it. Counting adjudicated labels, that is 46 of 47 judged records right (95% interval 89-100%). That figure rests on Claude Code's adjudication, not on independent labels.

**What this says about the method.** A non-specialist reading quotes is not a better reference than the extraction for counts and inheritance: the papers write them in field shorthand ("m" in a segregation column, "DNM", "PS2", trio studies) that the labeler needed explained, and the explanation came from a model that had seen Claude's answer. Record labeling stopped at 50. A credible published precision needs a reviewer who reads the shorthand unaided; the recall papers, which measure what Claude misses, are a better use of non-specialist time.

Machine-extracted; spot-checked by one non-specialist on 50 records as described above. For research use; not clinical advice.

## First recall labels: 14 papers read blind (2026-12-08)

The same non-specialist read 14 of the 20 sampled recall papers (`labels/paper_labels.jsonl`, `labels/missed_labels.jsonl`): all 9 for which we hold open-access full text, and 5 of the 11 abstract-only ones. Each was read only as far as Claude read it, the abstract or the article without its supplements, and every COL4A1 or COL4A2 variant in the paper's own patients was listed without seeing Claude's records. `labels import` matched each entry to a record by normalized designation.

| | |
|---|---|
| variants listed, matched to a Claude record | 12 |
| variants listed, no Claude record (misses) | 0 |
| recall | 12 of 12, 95% 76-100% |
| Claude's records the reader found unaided | 12 of 15 |
| Claude's records named only in a supplement (out of scope) | 6, all in 40533913 |

The three records the reader did not find name no variant ("A novel COL4A1 mutation", "a heterozygous mutation of the COL4A1 gene", a list of genes with one variant each), so there was nothing to list. The reader found every record that could be found.

**Changes along the way.** The first version of the Papers tab showed Claude's list, and the person listed the recorded variants instead of the missed ones; the tab was made blind before these labels were taken. Three variants the reader listed from 39579033's discussion cite other papers; the extraction prompt excludes cited variants, so they were removed, and the page now asks for the paper's own patients only. One apparent miss, c.4150+1(IVS46)G>T in 31416498, was a matcher bug: Claude's record wrote it with full-width brackets and the intron number. `designation_keys` now reads both.

**What this does and does not show.** No miss in 14 papers is consistent with high recall, but the interval is wide, and half the papers are short abstracts with one variant each. The full-text papers carry the information here: 9 papers, 8 variants in scope, all found. Supplements, where large cohort papers list most variants (40533913 names its six only in a spreadsheet), were not checked by a person at all.

Machine-extracted; recall measured by one non-specialist on 14 papers as described. For research use; not clinical advice.

## Subagent rows dropped before landing (2026-12-08)

The 49 extraction rows and 244 `c1` challenge rows that Claude Code subagents produced (`requested_model = "claude-code-subagent"`, 2026-11-05) are removed from `extractions.jsonl` and `challenges.jsonl` before this branch reaches main. They never counted, never reached the ledger, and their `c1` reviews were superseded by the API's `c2` review. The rule is that a dataset and the mechanism that built it are kept or dropped together: the export/import tool stays, in `col4a1a2-dev`, and writes its rows to the gitignored `data/validation/`. The numbers the rows produced stay in the entries above and in [validation](validation.md). A local tag, `backup/review-rubric-pre-squash`, keeps the rows.

## Fetch fixes before landing, measured (2026-12-08)

Snapshots are immutable, so none of these changes touches a stored text; they take effect at the next `papers fetch`, and a paper whose text they change is re-extracted and re-reviewed there. Each was measured on the local corpus before it was committed.

**Supplement header rows.** `gene_rows_only`, which cuts an oversized supplement to the rows naming our genes, kept the first three rows of every sheet as its header. A sheet whose data starts on row two therefore kept one or two rows from other genes (CCDC40, FKRP, UBE3B, PKD1, MEGF6 among them). The header is now the leading rows before the first row with a variant designation. Rebuilding the supplement text of all 157 papers with supplements from the bundle store, old code against new, changes 9: 28750028, 32901917, 34077496, 34313325, 34691145, 38126872, 39433808, 40201566 and 40236513. Eight lose other genes' rows. In 34077496, cutting a PDF table frees enough of the per-paper budget for a spreadsheet naming two COL4A1 patients (p.G1210V and c.145_150del) to fit; the current extraction already records both, from the text the November snapshot held. Re-extracting and re-reviewing the nine at their last recorded usage would cost $1.53 and $1.24 synchronously, about $1.39 through batches. The strict cut also now stands only when some of it rendered, so a file whose gene rows do not fit is no longer dropped in favor of nothing.

**Archives.** Members under `__MACOSX/` and AppleDouble `._` files are skipped, and two members sharing a basename keep their folder path in the name. No archive in the corpus has either, so no text changes.

**Derived splice calls.** A range from one intron into another (`c.1971_1990+24del` has one end in an exon; `c.100+60_100+80del` has none) was read as splice whatever its offsets. A range with an end in an exon is splice; otherwise the smaller offset decides, as for a single position. One of 695 derived variants changes: 42099677 `c.1971_1990+24del`, from no call to splice.

**Snippet promoter.** Narrowing "express" to exclude "expressivity" changes no paper's verdict across the 1,640 cached PubTator snippets. Two widenings the review proposed, "familial" and "transcript", were measured and not adopted: they flagged three background sentences and a proteomics table, and no carrier.

**ClinVar papers without a date.** A paper only ClinVar cited, for which Europe PMC returned no metadata, was taken into a windowed run whatever its date. It is now left out of windowed runs and counted (`clinvar_undated` in the manifest, with `clinvar_terms`); a run with no window still takes it.

## Batch passes, hardened (2026-12-08)

A review of the batch code (`extract/batch.py`) found one bug in the data and several that a killed or budget-capped run could hit. All are fixed with a test each:

- **A failure was recorded once per pass, not once per run.** A paper whose archived answer fails to parse replays and fails again in every pass while other papers wait on a batch. 40629513 has two failure rows five minutes apart on 2026-12-04, and its ledger attempts went from 1 to 3 in one run. Each verb now remembers what became of every paper in the run and settles it once; the end-of-run counts cover every pass rather than the last.
- **The budget stopped the loop, not the spending.** A batch's cost is charged when it is collected, so a run could pass its budget at collection and then skip the answers it had just paid for. Past the budget, a run now closes the batch: archived answers still replay and are processed, and nothing new is deferred, batched or called. `--budget-usd 0` therefore processes exactly the answers already paid for.
- **A run killed while collecting** archived some answers already and would have archived and charged them again on resume; answers already archived under the same batch are now skipped.
- **Refusals and errors survive a restart.** They are recorded in the batch state, so a run started after collection sends them synchronously, with the fallback, instead of batching them again.
- **A run killed between creating a batch and saving its state** would have sent the same requests again. A marker is written just before the batch is created and removed once its state is saved; the requests a leftover marker names stay unsent until a person has checked the Console.
- Every uncollected batch is collected at the start of a run, not only one sharing a request with it; a batch past the 29-day results window is marked and its requests batched again; a batch is split at the API's request-count and size limits; a batch with an archive that has no directory is refused; and the cost estimate keys output length on effort as well as site and model.

Batch state is now a schema-checked document, `<id>.batch.json`. The seven state files from December validate as they are and are renamed the first time a run reads them.

**Two papers have stopped being retried.** 39216230 and 40629513 each failed three times with output that ended mid-JSON (`EOF while parsing a string`), which is `max_attempts`, so `needs_extraction` no longer selects them. One of 40629513's three attempts is the duplicate above. Retrying them is a separate decision: the same prompt has produced the same failure three times.

## Release review: a person's verdict reaches the release (2026-12-11)

Until now a record label was a measurement only. The release counted every current label as a spot-check whatever it said, and `is_confident` never saw one, so 40932096:0, the somatic variant the labeler rejected (above, 2026-12-05), was published and counted among the checked.

A current `not_a_carrier_record` or `duplicate` label now flags the record `person-rejected` and holds it back (`rows.PERSON_REJECTS`); `unresolvable` neither holds a record back nor counts as a reading of it; and the notice counts only `ok` labels and says who read them.

| | before | after |
|---|---|---|
| published records | 221 | 220 |
| variants | 184 | 183 |
| counted as read by a person | 47 | 43 |

The four that left the count are the rejected record and three labeled `unresolvable` (41499643:1, 34125832:0, 31719132:17), which stay published. The notice no longer says "spot-checked": it says the developer, who is not a specialist, has read 43 of these 220 records against their papers, and that accuracy has not been measured.

Machine-extracted; read by one non-specialist as stated. For research use; not clinical advice.

## Release review: the snippet promoter reads what PubTator annotated (2026-12-11)

`pubtator.snippet_carrier` strips PubTator's tags from a snippet before looking for its words, and the pattern took the mention with them: "@GENE_COL4A3 @GENE_1285 @@@COL4A3@@@" left nothing behind. So "COL4A3", an rs number or "mice" could exclude a sentence only when PubTator had *not* recognized it. The exclusions now also read the mentions; the carrier words are still looked for in the prose alone, as the rule was measured, and each now starts at a word boundary.

Keeping the mentions for the carrier words too was tried and dropped: "@@@patients@@@" is itself a mention, so it flags 33 more papers, among them expression and prognostic-model studies.

Over the 1,654 papers with a cached snippet (1,875 snippets), the rule flags 189 where it flagged 199. Of the ten that lose the flag, three are kept by the model anyway. The other seven were promoted against the model's answer, all seven were extracted, and none yielded a record: a trabecular-meshwork RNA-seq study, an Alport nomenclature paper, a thyroid proteomics study, a basement-membrane review, a molecular-dynamics paper, an osteosarcoma study and a mouse model. No ledger state changes until the next `papers fetch`, which will file them under papers an earlier triage kept.

Also in this review, with no effect on stored data: `--limit` on `extractions run` and `challenges run` now counts papers that still need a call (it used to pick the first N and find them done); `papers fetch` writes a snapshot's rows before the ledger events that point at them; and the geography resolver reads "Republic of Georgia" as the country and no longer takes a degree before the first comma for a state. All 3,551 stored affiliations resolve as they did, so `GEO_RESOLVER_VERSION` stays at 1.

Machine-triaged; the seven papers were not re-read by a person. For research use; not clinical advice.

## After v0.3.0: what holds records back, and what open copies would add (2026-12-12)

Counted on the release built with `--all`: 527 records, 220 published, 307 held back.

**"Could not verify" is mostly not a text-access problem.** 247 records carry that verdict, and 176 of them come from papers read in full. The reviewer holds a whole record back when the text does not settle a count or an inheritance field (which carrier is the proband, whether carriers are unrelated); the variant's identity is rarely what it questions. Getting more full texts would not release most of them.

**The held-back work is clustered.** All 54 figure-sourced records are in two papers (42099677 with 38, 31719132 with 16). 45 records are upheld and held back only for low confidence, in 11 papers, and 30 of those are one biobank screen (33057194).

**Coordinates with trailing annotation.** `patterns.GENOMIC_AS_WRITTEN` was anchored at both ends, so the biobank table's "13:110831671 C>T missense_variant (sample 10799, GDX)" asked Ensembl nothing. Anchored at the start only, and accepting `_`, `-` and `|` between the parts, it matches 37 more records and loses none. It is stricter elsewhere, in ways no stored record needed: the bases must be capitals, the position at least six digits, and a further allele after the alternate ("G>A,T") stops the match. `variants normalize` asked 36 new queries in 117 requests. The 30 biobank records and the 8 others the change touches:

| | records |
|---|---|
| 33057194, gained a coding key (all 19 placed on GRCh37) | 19 |
| 33057194, reference base the same on both builds, no key | 10 |
| 33057194, an insertion, still not matched | 1 |
| Other papers, protein key replaced by a coding key | 5 |
| Other papers, base the same on both builds; key unchanged | 3 |
| Total | 38 |

All 37 are held back, so the published tables are unchanged: 220 records, 183 variants. Variants that exist only in held-back records rose from 179 to 192. **The paper's build places the ambiguous ones.** A reference base that is the same on both builds cannot say which build a position is on. `normalize.paper_build` now takes a paper's build from its own records: at least three distinct positions that each match exactly one build, all the same one, and none matching the other. Coordinates the base could not place are then asked on that build, still checked against that build's reference base, and flagged `build-from-paper-grch37` beside `build-ambiguous`. Two papers qualify, both GRCh37, and `variants normalize` asked 12 more queries (25 requests):

| | records |
|---|---|
| 33057194, gained a coding key | 10 |
| 35711275, protein key replaced by a coding key (both published) | 2 |

The two published records are a check on the rule: each paper states a protein change (`p.Val1336Leu`, `p.Pro1554Leu`), and the coding change Ensembl returns for the coordinates on GRCh37 translates to exactly that. Their variants gain a coding key and nothing else in the published tables changes. The three ambiguous records in papers with a single coordinate (29507195, 40887606, 40932096) stay as they were. 29 of the 30 biobank records now have a key, and variants that exist only in held-back records stand at 199.

**Alleles on the forward strand.** The peer review of this work found that `grch38` was on two strands. VEP answers an HGVS query on the transcript's strand, and COL4A1 is read from the minus strand, so a COL4A1 record keyed from its coding change published the coding strand's alleles (`c.3715G>A` as `13:110170574:G/A`) and one keyed from coordinates the forward strand's (`C/T`). The column is described as reference/alternate, and the forward reference base there is C. `normalize.forward_alleles` now complements the HGVS route's alleles for COL4A1 when the column is built; stored answers are as Ensembl gave them. 130 of the 220 published rows change, all COL4A1, positions unchanged; COL4A2 is on the forward strand and does not. This predates v0.3.0, so the alleles in the v0.3.0 evidence and variants tables for COL4A1 are the coding strand's.

**Phenotype systems.** 19 current records write the list as "a, b" and 186 as "a,b", and six sets of systems appear in more than one order. Every reader trimmed the tokens, the site's filter included, so nothing split wrongly. The evidence table now writes the systems sorted, with ", " between, as the variants table does.

**Open copies of the papers not read in full.** `col4a1a2-dev opencopies` asks Europe PMC which full-text links it lists for the 332 of 676 papers read from an abstract or a title alone (7 requests; it follows no link):

| What Europe PMC lists | Papers | With records | Records |
|---|---|---|---|
| Open license in Europe PMC | 1 | 1 | 1 |
| Free to read in Europe PMC or PubMed Central, no open license | 53 | 9 | 12 |
| Copy found by Unpaywall, open license | 8 | 2 | 2 |
| Copy found by Unpaywall, no license stated | 22 | 3 | 4 |
| Other free link | 5 | 1 | 2 |
| Subscription link only | 234 | 58 | 68 |
| No link listed | 3 | 1 | 1 |
| Not returned by Europe PMC | 6 | 0 | 0 |

The first two rows are copies the pipeline's own routes already ask for. Asked again today, Europe PMC `fullTextXML` and NCBI `efetch` give full text for 4 of the 54 (43146338, which has become open access, and 20031579, 32183562 and 37963192 through NCBI); for 43 the publisher lets PubMed Central serve front matter only; 7 have no PMCID, five of them GeneReviews chapters. Those four were then fetched and read again (below).

That leaves 35 papers whose only open copy is outside Europe PMC and PubMed Central, 6 of them with records (8 records). Reading them would mean fetching repository and publisher PDFs, a new source class with its own terms per host and PDF parsing on the critical path, for 35 papers. Not built; `docs/sources.md` records the decision.

**The four re-read in full.** Each was fetched again in a one-day window into its own snapshot (`2026-12-12-reread-a` to `-d`), extracted and reviewed through batches, for $0.37 in all. 43146338 is kept by triage and needed nothing special. The other three are papers the current triage rejects, read in October because an earlier rule kept them, so they needed `--fetch-all-texts` and `extractions run --all`; an ordinary fetch would not have re-read them.

| Paper | Text before | Text after | Records before | Records after |
|---|---|---|---|---|
| 43146338 | abstract, 1,746 characters | full, 45,805 | 1, unnamed ("a novel COL4A1 variant") | 4 named: 1 upheld and published, 2 could not verify, 1 disputed |
| 20031579 | abstract | full, 23,182 | 0 | 0 |
| 32183562 | abstract | full, 38,449 | 0 | 0 |
| 37963192 | abstract | full, 43,870 | 0 | 0 |

The reviewer found no missed variant in any of the four. After the re-read the release has 530 records, 221 published and 184 variants, and 348 papers read in full. The counts earlier in this entry are from before it. The three rejected papers bear the triage out: full text added nothing. So a periodic `papers fetch` is enough to pick up papers that become open, with no separate watcher for open copies. Four other triage-rejected papers published on the same days as those three had their open full texts fetched as a side effect of `--fetch-all-texts`; none was extracted.

Machine-counted from tracked files and Europe PMC's link lists; no paper was re-read by a person. For research use; not clinical advice.

## Review prompt c3: which fields could not be settled (2026-12-14)

**Why.** 248 records were held back as "could not verify", and the c2 verdict says why only in prose, which nothing downstream may parse. A keyword pass over those sentences suggested most were about a count or the inheritance, not the variant. `c3` returns `fields_at_issue`, the fields contradicted or unsettled, from a fixed list (gene, variant, evidence_quote, n_probands, n_families, n_tested, inheritance). It also takes the extraction prompt's de novo definition. The schema has 12 properties, and `col4a1a2-dev probe` accepted it.

**Calibration.** On a 30-paper sample, c3 against c2: 43 records upheld by both, 50 unverifiable under both, 29 moved from unverifiable to upheld, and 5 from upheld to unverifiable. On the 82 gate records (`docs/validation.md`, section 4), c3 matches at least one of the two subagent runs on all 82, where c2 matched 79. A first sample with `basis` dropped was discarded and never stored; it cost $1.94.

**Full run.** Through batches, 812 reviews: no refusals, no failures, no fabricated disputes, and no invented missed variants. 2 disputes grounded and 9 missed variants grounded. Two single-record papers (40208338, 38630472) came back with two verdicts for one record and are marked incomplete; neither record is confident. One non-upheld verdict named no field, and that record fails closed. No upheld verdict named a field.

| | c2 | c3 |
|---|---|---|
| Published (confident) records | 221 | 218 |
| Published variants | 184 | 179 |
| Unverifiable | 248 | 224 |
| Attested records (new `attestations` table) | — | 214, in 95 papers |
| Attested variant keys / not in the variants table | — | 181 / 155 |

14 records left the confident set and 11 joined it. All 14 that left are attested, unsettled only on n_families (8), n_tested (3) or inheritance (3), so no variant left the release. Among attested records, 73 are upheld and held back only for low confidence, and 141 are unverifiable on counts alone. 74 of the 95 attested papers have no confident record.

**A bug it found.** `challenges run --snapshot X` reviewed each paper's newest extraction *within* X, so a paper re-extracted into a later snapshot was reviewed again in its superseded form. 136 of the 812 reviews are of superseded rows, about $5 at batch prices. They are stored, keyed to the text and records they reviewed, and never attach to a current record. `rows.latest_extractions` now picks the newest row first and filters by snapshot after. `extractions show` and `col4a1a2-dev subagents` had the same filter order.

**Spend.** $18.82 for the samples, the gate and the full run, from the response archive.

Machine-reviewed by a second Claude pass; no attested record has been read by a person. For research use; not clinical advice.

## Body scan of rejected open-access papers (2026-12-14)

**Why.** Triage reads the title and abstract, so a paper whose abstract never names COL4A1 or COL4A2 is dropped even when its tables list a carrier. The 2026-11-04 audit put this class at an estimated 25–55 relevant open-access papers. The body scan fetches the full text of every open-access paper triage rejected and keeps it when at least one sentence or table row names COL4A1 or COL4A2 (case-sensitive) beside a variant designation (`patterns.BODY_VARIANT`). It is deterministic and costs nothing in Claude calls.

**How it was run.** Four date windows, each its own snapshot, because a single unwindowed fetch did not finish inside the two-hour limit on a background command:

| Snapshot | Window | Rejects scanned | Texts resolved | Promoted |
|---|---|---|---|---|
| 2026-12-14-a | 2023–2026 | 816 | 816 | 11 |
| 2026-12-14-b | 2019–2022 | 859 | 859 | 13 |
| 2026-12-14-c1 | 2016–2018 | 257 | 257 | 9 |
| 2026-12-14-c2 | 2013–2015 | 137 | 137 | 3 |
| all | | 2,069 | 2,069 | 36 |

Papers before 2013 were not scanned: the first attempt at the 1900–2018 window promoted nothing before 2013 before it was stopped, and the open-access share there is small. Full texts come from NCBI efetch, 20 per request. Europe PMC served them at 25–40 s each, which made the scan impractical. A text already on disk from either source is used first (`cli._full_text`, `PoliteClient.peek`), so the c1 window needed 20 network requests.

**Precision is measured by extraction, not here.** A promotion means a sentence names the gene beside something variant-shaped. That also matches gene-panel tables and variants in other genes that sit beside a COL4A gene mention. Reading the promoted sentences suggested that roughly 40% are carriers of their own. Extraction of the promoted papers settles it, and the result is recorded in the entry that follows.

Machine-counted from the snapshot manifests; no promoted paper has been read by a person. For research use; not clinical advice.

## Complete and partial records replace the attestations table (2026-12-14)

**Decision.** The developer chose to release partial records by default rather than in a separate attestations table. A record is partial when its variant is plainly stated in the paper's own carriers but the review could not settle a count or the inheritance (those fields are published empty, never 0), or when the review upheld it and only the extractor's own low confidence holds it back (its counts are published, flagged `low-confidence`). Low confidence means the extractor's self-rating that its counts are right, so an upheld record carrying it keeps its counts. Which fields are unsettled comes from the c3 review's `fields_at_issue` and is never asked of the extractor, which is at its grammar budget.

| | before | after |
|---|---|---|
| Released records | 218 | 432 (218 complete, 214 partial) |
| Papers with a released record | 120 | 194 |
| Variants | 179 | 334 (153 complete, 159 partial, 22 variant only) |

Of the 214 partial records, 73 are upheld with low confidence and keep their counts. 141 leave fields empty: n_families 52, n_probands 30, inheritance 26, n_tested 23, and two fields at once 10. A variant's proband and family ranges skip the papers it cannot count. `n_papers_uncounted` says how many were skipped and the site shows the range as "at least". A variant with no settled proband count in any paper is `variant_only`.

Machine-reviewed by a second Claude pass; the developer, who is not a specialist, has read 43 of the 432 released records against their papers. For research use; not clinical advice.

## What the body scan and PMC on AWS added (2026-12-14)

**Body scan.** All 36 promoted papers were extracted and reviewed. 18 reported at least one carrier: a precision of 50% by paper, against the rough 40% guessed from the matching sentences. The other 18 named the gene beside someone else's variant, mostly in gene-panel tables. The 24 records were 15 upheld and 9 unverifiable, none disputed. 23 are released (12 complete, 11 partial), from 18 papers none of which had been in the release.

**PMC on AWS.** Of the 104 extracted full-text papers with no supplement bundle, 79 have nothing on AWS either (Europe PMC's "not a zip archive" mostly meant no supplements), 7 have only images, and 18 have data files. Three of those 18 hold only files past the 8 MB cap. Five more were found only by PubTator, whose search no longer returns them in a one-day window, so the windowed re-fetch used for re-reads cannot reach them; they wait for a way to re-fetch a paper by PMID. The remaining 10 were re-fetched into snapshots 2026-12-14-s3-01 to -15, with supplements from AWS (6 to 33 files each), and re-extracted. Only one gained a record: 38321573, one partial record. The rest are cohort, sequencing-method and population studies whose supplements list no COL4A1 or COL4A2 carrier.

| | after the completeness change | now |
|---|---|---|
| Records extracted | 530 | 554 |
| Released records | 432 (218 complete, 214 partial) | 455 (230 complete, 225 partial) |
| Papers with a released record | 194 | 212 |
| Variants | 334 | 347 (157 complete, 168 partial, 22 variant only) |

**Spend.** Extraction $1.70 for the 37 papers kept in the body-scan windows and $0.91 for the 10 re-reads; review $1.97 through batches. With the c3 review, this session spent about $23.40.

Machine-extracted and machine-reviewed; no new record has been read by a person. For research use; not clinical advice.

## The extractor's confidence retired from grading (2026-12-14)

**Decision.** The developer chose to retire the extractor's self-rated `confidence` from the release. It made a `low-confidence` flag, and an upheld record carrying it was published as partial with its counts. So partial meant two things: fields the review could not settle, and the extractor's own doubt about fields the review had judged stated. The review is the checkable signal, so now only it decides. An upheld record with nothing else against it is complete whatever the extractor's rating, and partial means exactly the fields in `unsettled`, published empty. The `confidence` column is gone from the evidence table. The field stays in the extraction schema and in `extractions.jsonl`, unread, until a prompt bump that is needed for another reason, because removing it would mean re-extracting every paper. `needs_review` no longer counts low confidence either; ledger events written before today keep their old value. This supersedes the low-confidence half of the decision in "Complete and partial records replace the attestations table" above.

| | before | after |
|---|---|---|
| Released records | 455 (230 complete, 225 partial) | 455 (306 complete, 149 partial) |
| Papers with a complete record | 128 | 145 |
| Variants | 347 (157 complete, 168 partial, 22 variant only) | 347 (215 complete, 110 partial, 22 variant only) |

The 76 records that changed were upheld field by field by the c3 review, so no number published is newer or less checked than before. 30 of them are the biobank screen 33057194, whose carriers the variants table already counts as screened. 33 unverifiable records that also carried low confidence stay partial, on their unsettled fields alone. No log was rewritten and no prompt version changed.

**Not yet retired: the reviewer still sees it.** `confidence` is among the fields sent to the c3 review (`challenge.SLIM_FIELDS`), so the reviewer, now the only judge, can be anchored by the extractor's self-rating. Those fields also hash into `record_key`, so dropping it would re-key every record, make every stored review and every person's label stale, and need a challenge prompt bump and a full re-review (the c3 review cost $18.82 in all, samples and gate included). It waits for the next challenge bump that is needed for another reason, together with a label migration.

Machine-reviewed by a second Claude pass; the developer, who is not a specialist, has read 43 of the 455 released records against their papers. For research use; not clinical advice.

## Review of the work since v0.3.0 (2026-12-15)

Three independent reviews read the diff from v0.3.0. Tests and `check` passed, and the release counts matched this file (455 records: 306 complete, 149 partial). They found the following, all fixed with tests.

**Unsettled counts published as 0 in the variants table.** Evidence rows published an unsettled count empty, but the per-variant ranges did not. When every clinical record of a variant had `n_families` unsettled, the range came out (0, 0): 46 variants showed "0 families". The 22 `variant_only` rows exported 0 probands, because the fields could not be empty. A screen whose carrier count was unsettled was summed as 0 (8 variants, 31 records). The range fields and `screened_carriers` are now nullable. Each range counts the papers it leaves out (`n_papers_uncounted` for probands, new `n_papers_uncounted_families`, new `n_screens_uncounted`), and a range with nothing settled is empty. A record with an unsettled `n_tested` in a paper that could be a screen (anything but a case report or series) counts in neither range, so a biobank's carriers cannot become clinical probands.

The same check found a second source of false zeros. The extraction schema has no empty value for a count, so 117 records (113 in cohorts) give 0 families beside one or more probands. A proband is a family, so that 0 means "not stated". It is now left out of the family range like an unsettled count, as is a 0 beside an unsettled proband count. Variants with an empty family range: 138 of 348. Variants whose family range leaves a paper out: 163. Proband ranges are unchanged, apart from being empty for 19 `variant_only` rows. The other 3 `variant_only` rows have no clinical record, so their 0 is true.

**A self-contradicting review failed open.** When the reviewer judged a record twice with different verdicts, the first verdict counted. An upheld verdict naming fields at issue was graded complete, so the named counts were published. Both now fail closed: twice and different is `not reviewed`, and upheld with fields is `unverifiable` on those fields. Neither case occurs in the stored reviews; two papers carry junk duplicate keys that match no record.

**"Needing review" overstated.** `status` read `needs_review` as stored, and events before 2026-12-14 included low confidence in it: it said 67 papers, where 4 have an ungrounded quote or a figure-sourced record. It is now read from the counts.

**Body scan.** A promotion was lost on any later run that did not read the paper's text (`--no-body-scan`, or a failed efetch chunk), and recorded again on the next run that did. Promotions now stand unless a scan reads the text. efetch answers were cached per chunk and keyed on its members, so one new reject made a monthly run fetch about 2,000 texts again. Each article is now stored under its single-article request, and an error answered with HTTP 200 is not cached. The 244 chunk entries already cached were split into 2,163 article entries and deleted, which shrank the HTTP cache from 1.35 GB to 0.90 GB. The manifest also counts resolved texts with a body (`body_scan_with_body`). `BODY_VARIANT` missed `p.R538*`, `R538X`, `Arg538Ter`, frameshifts and genomic substitutions, and units were cut at "Fig." and "et al.". Over the 2,245 texts already scanned, the widened pattern matches one more paper (a GWAS LD proxy, not a carrier) and loses none. A first version that matched bare chr13 positions picked up four GWAS and methylation tables and was narrowed to require alleles. Re-scanning 2013–2026 would promote nothing new, so it was not run.

**Supplements.** A bundle with a file that failed in passing was marked complete on disk and reused forever without it; it is now asked for again on the next run. An AWS bundle of images only kept Europe PMC from being asked for data files. A listing that was not XML raised past the fallback, and a listing longer than one page was not followed. The manifest counts usable bundles by source.

**Normalization.** A coordinate written on a RefSeq chromosome accession (`NC_000013.11:g.110409638C>T`) names its build, but nothing asked Ensembl about it. It is now asked on that build, with no inferred-build flag. One record (34281442) gains a coding key, `NM_001846.4:c.181-15096C>T`, and the variants table gains a row (348). Label matching ignored the paper's build; it now uses it, as `link` does.

**Left as they are.** Two papers (39216230, 40629513) are wedged: each has a newer text whose extraction failed three times. Every failure is the model restarting its JSON partway through a string (`…zebrafish col{"pmid": "",…`), not a schema rejection. The release uses each paper's earlier extraction.

Machine-checked; no record was re-read by a person. For research use; not clinical advice.

## Body scan before 2013, and ClinVar beside the variants table (2026-12-15)

**Body scan, 2000–2012.** Two windowed snapshots, run with the widened pattern. Discovery and triage came entirely from cache: no new Claude calls, $0.

| Snapshot | Window | Papers | Rejects scanned | With a body | Promoted |
|---|---|---|---|---|---|
| 2026-12-15-a | 2010–2012 | 156 | 64 | 64 | 0 |
| 2026-12-15-b | 2000–2009 | 161 | 35 | 35 | 0 |

The scan has now covered every open-access reject from 2000 on, and found nothing before 2013. Combined with the offline re-scan above, the body scan is finished for the back catalog: it found 18 carrier papers, all from 2013 on. The roadmap's estimate of 25–55 relevant rejected open-access papers should now be read as at most about 7–37 beyond those 18. Neither run wrote a triage event. The one ledger event is paper 20031579, a triage reject, recorded once more with its abstract. The release reads its text kind from the text hash, so it is still read in full from its 12-12 extraction.

**ClinVar.** `variants clinvar` read ClinVar's bulk file of 2026-12-09 (459 MB, one download, 9,357,555 rows): 4,995 GRCh38 variations in our genes (COL4A1 3,047, COL4A2 1,948), all appended as new. Of the 399 variant rows built from every current record, 254 match: 243 by coding change, 10 by GRCh38 substitution, 1 by protein change alone. In the default release, 223 of 348 variants match (212 coding, 9 position, 2 protein) and 125 have no ClinVar record.

| ClinVar's classification of released variants | Variants |
|---|---|
| Uncertain significance | 69 |
| Conflicting classifications | 49 |
| Pathogenic | 38 |
| Likely pathogenic | 27 |
| Pathogenic/Likely pathogenic | 16 |
| Benign/Likely benign, Likely benign, Benign | 23 |

Five matches were checked against ClinVar's own records through E-utilities `esummary`, a separate route from the bulk file (variations 1497859, 374994, 420899, 2581754, 689504). The variant, classification and review status agree for all five. ClinVar's web pages answered automated requests with a bot check, so they were not used.

Machine-matched; the classifications are ClinVar's and none is ours. For research use; not clinical advice.

## Counts the paper does not state (2026-12-15)

The extraction schema has no empty value for most counts, so a count a paper does not give comes back as 0. The variants table already read 0 families beside a proband count as "not stated" (ad58de9), but the evidence table still published those zeros, so the two tables disagreed. Every count column of the 455 released records was checked for the same pattern:

| Column | Zeros that mean "not stated" | Rule |
|---|---|---|
| `n_families` | 141 (110 beside probands, 31 beside an unsettled proband count) | 0 beside a proband count that is not 0 |
| `n_tested` | 28 | every 0: the extraction schema defines 0 as not stated |
| `n_probands` | none: no record has 0 | — |
| `n_total_carriers` | none: it already has an empty value | — |
| `inh_*` | none: they always sum to `n_probands`, and `inh_unknown` holds the "not reported" probands | — |

One rule now sits in `extract/rows.not_stated`. The evidence table publishes those cells empty and names them in a new `not_stated` column, beside `unsettled`, the review's own gaps. In the variants table, `n_papers_uncounted` and `n_papers_uncounted_families` become a pair per range: `n_papers_unsettled*`, the review's gaps, and `n_papers_not_stated*`, the paper's. The completeness pill stays the review's grade. 121 complete records, and 76 complete variants (68 of them with no family range at all), leave a count unstated, and they stay complete. No range, pill or screen count changed: 216 complete, 110 partial and 22 variant-only, as before. A paper that does not state `n_tested` is still read as clinical rather than as a possible screen. No tracked log was rewritten.

Machine-checked; no record was re-read by a person. For research use; not clinical advice.

## No clinical paper is not a count of 0 (2026-12-15)

The release-readiness review found 38 variants whose proband and family ranges were published as 0–0, though no clinical paper had counted anyone. `_range` read "no clinical record" as a true (0, 0), which contradicted the field's own description ("Empty when no clinical paper gives a settled count"). The 38 were:

| Why no clinical record | Variants |
|---|---|
| Found only in screens of at least 1,000 people | 31 |
| Found only in screens whose carrier count the review could not settle (all PMID 36300346, `variant_only`) | 5 |
| Cited only by a review (p.Gly1411Arg) | 1 |
| Its one paper may be a screen: `n_tested` unsettled outside a case report (p.Gly702Asp, PMID 24001601, a functional study stating 1 proband) | 1 |

Those ranges are now empty. On the Data page an empty range shows "No clinical paper reports this variant" where nothing was left out. Screen counts, pills and every other range are unchanged, and no tracked log was rewritten.

Machine-checked; no record was re-read by a person. For research use; not clinical advice.

## Audit: empty counts read as 0 or as "none" (2026-12-16)

The pre-release review of v0.3.0..HEAD found that an unsettled inheritance counted as "no case" in the variants table. It was the third bug of this kind in a week, after `n_papers_uncounted` (2026-12-15) and "no clinical paper is 0–0" (2026-12-15), so every reader of a column the release can publish empty was audited: `n_probands`, `n_total_carriers`, `n_families`, `n_tested` and the four `inh_*` (`rows.UNSETTLED_COLUMNS`, `rows.not_stated`), across `publish/` (Python, JS, templates), `labels.py`, `status.py`, `dev/survey.py` and `extract/`.

Two bugs were found:

| Where | What it did | Effect on the data |
|---|---|---|
| `publish/variants._papers` | Counted papers with a case of each kind by truth, so an empty inheritance read as "none" | 28 variants have a paper whose inheritance the review could not settle. 24 of them showed 0 de novo and 0 inherited papers, as if none were reported. Those columns now leave such papers out, a new `n_papers_unsettled_inheritance` counts them, and the Data page shows "≥" |
| `labels.compare` (the notice's agreement figure) | Scored the extractor's raw counts, including counts the release publishes empty | 10 `n_families` the release publishes as not stated were scored as the extractor's 0, and one was counted as a disagreement. Each record is now read as the release publishes it (`rows.withhold`, shared with `release build`). A field published empty claims nothing, so it is left out (`field_withheld`) and the record is judged on the fields it does claim. The figure goes from 27 to 28 of 41 |

The notice also said the sample was drawn "from the records published that day" without saying what that leaves out. On 2026-12-04 only complete records were published. 1 of today's 149 partial records is among the 41 judged (it was complete then), and the notice now states that count, from the data.

Everything else that reads those columns already handled an empty count: the proband and family ranges, the screen split, the variant pill, `screened_carriers`, the map, the evidence table's cells and sort, and the CSV export. Funnel, pipeline, status and geography count records, never count fields. `derive.py` reads raw extraction values, which are never empty apart from `n_total_carriers`, and it guards that one.

To stop a fourth bug of this kind, aggregation now has one home: `rows.settled` and `rows.gaps`, which `_range`, `_left_out` and `_papers` call. `tests/test_variants.py::test_no_aggregate_reads_an_empty_count_as_zero` empties each such column in turn, as unsettled and as not stated, for clinical and screen records. It requires every int aggregate of a variant row to keep its value, become empty, or raise a paired left-out counter. A new aggregate fails the test until it is classified. Run against the old `_papers`, the test fails.

No tracked log was rewritten. Machine-checked; no record was re-read by a person. For research use; not clinical advice.

## ClinVar rows filed with an overlapping element (2026-12-16)

`clinvar fetch` kept a row only if its GeneSymbol was exactly COL4A1 or COL4A2. That was meant to drop rows naming both genes, but it also dropped ordinary variants that ClinVar files with an antisense transcript or unnamed locus listed beside the gene. In the 2026-12-09 file there were 31 GRCh38 rows of that kind: `COL4A2;COL4A2-AS1` (18), `COL4A2;COL4A2-AS2` (11), `COL4A2-AS1;COL4A2` (1) and `COL4A1;LOC126861856` (1), among them a Likely pathogenic COL4A2 c.4099dup. A row is now its gene's when, setting such elements aside, it names exactly one of our genes (`sources.clinvar.gene_of`). A row naming two genes still counts for neither.

`clinvar fetch --release 2026-12-09` re-read the file already on disk, without the network, and appended the 31 rows. Two released variants gained a ClinVar record, NP_001837.2:p.Thr1313ArgfsTer38 (Likely benign) and NP_001837.2:p.Gly1329Arg (Uncertain significance). The variants table now has 225 of 348 matched and 123 with none, up from 223 and down from 125. If a later file had added such an element to a variant already on file, the old filter would also have recorded the variant as having left ClinVar.

A VariationID with more than one GRCh38 row is now logged; the 2026-12-09 file has none. Machine-checked; no record was re-read by a person. For research use; not clinical advice.

## Coordinates: one parser, any allele length, misses counted (2026-12-22)

The roadmap listed spellings of genomic coordinates that got no Ensembl query, silently: `chr13:g.`, lowercase bases, a gene after the RefSeq accession, coordinate indels, and a build written after the coordinate, which was read past and guessed instead. Each earlier fix had widened one of two anchored regexes, and the ask path placed single-base substitutions only, so an indel could not be asked even when it was matched.

`tests/fixtures/genomic_spellings.json` now holds every distinct chr13 coordinate written in `as_written` across `extractions.jsonl`: 68 strings, every model and prompt version. It also holds 39 synthetic ones: the roadmap's spellings, older builds, the negatives the old tests guarded, and the strings the peer review used to break the first draft. The parse of each was written by reading the string, before the parser existed, and the peer review re-read every one independently. `normalize.parse_genomic` reads the locus, then an HGVS `del`/`dup` or a reference and alternate allele of any length, and takes a build named anywhere in the string as stated. `ask` checks every written reference base against the build, and lifts a GRCh37 span at both ends. All 61 genomic answers already stored keep their query keys; a fixture of the old query dicts guards that. The three synthetic strings whose dicts changed state a build the old pattern ignored.

`variants normalize` asked 2 new queries (8 requests, Ensembl release 116), and both resolved:

| Record | Build | Key |
|---|---|---|
| 40533913 `chr13_110150367_GTTC_G` | GRCh38, inferred from 4 bases | `NM_001845.6:c.5003_5005del`, p.Arg1668del. The paper's own table gives "1668-1669 RT/T" |
| 33057194 `13:110853816 A>AG` | GRCh37, inferred | `NM_001845.6:c.1052dup`, p.Pro352SerfsTer38; ClinVar: Likely pathogenic |

Key levels over the 554 current records went from coding 449, protein 44, none 61 to coding 451, protein 44, none 59. The release went from 348 to 350 variants, with 7 records in a form normalization does not read, down from 9. No other row changed.

The summary now prints `coordinates no query covers`: 3 records, and 1 of them has no key from anything else. That one is an Alu insertion whose sequence is named rather than written. The other two are keyed from their coding or protein change: a position with no alleles, and `chr13: 11018625`, a position one digit short. `tests/test_normalize.py::test_every_coordinate_in_the_corpus_is_in_the_fixture` fails when an extraction brings a spelling the fixture does not hold, whether the detector or the parser finds it.

A peer review of the draft found two ways a string could get a wrong key. A dash or word after a space was read as an allele: `G - het` became a deletion, which passes the reference check because G is the true base. And `g.13761700` on another sequence was read as chromosome 13. Neither occurs in the corpus. Now an allele longer than one base, or `-`, needs `>`, `/`, `:` or `_`, and a separator must follow the chromosome. The review also found that VEP does not check the reference of a deletion it is asked to place after a GRCh37 lift. An answer whose GRCh38 bases differ from the written ones is now rejected; none of the 48 stored genomic answers is.

Machine-checked; no record was re-read by a person. For research use; not clinical advice.

## Papers ClinVar does not cite (2026-12-22)

`clinvar fetch` now reads two more of ClinVar's bulk files, its citations (5,179,154 rows) and its submissions (6,907,064). For the release of 2026-12-15 it appended 5,029 rows: 3 new variations, 28 changed and 4,998 `extended`, whose only news is the two fields. 3,890 of the 5,029 variations have a citation. They carry 8,605 submissions, and 1,992 of those say in their comment that no report was found. Most of those are qualified: not reported in people with a related condition, or not published as pathogenic or benign.

Each released record was matched to ClinVar on its own keys. Of 451 records outside reviews, 296 match, on 226 variations. For 186 of them, on 161 variations, ClinVar neither links the paper nor names it in a comment. Each of the last three columns is counted from the third, not from the column before it:

| ClinVar's classification | Variations matched | With a paper it does not cite | We found no report among the papers it cites | A submission found no report | Same, in the literature or in patients, with that paper out by then |
|---|---|---|---|---|---|
| Uncertain or conflicting | 119 | 83 | 56 | 56 | 24 |
| Pathogenic or likely pathogenic | 82 | 56 | 26 | 11 | 4 |
| Other | 25 | 22 | 22 | 1 | 1 |

A page listing these was built and dropped before release, since a row's details on the Data page show the same; its code is in the history (`gaps.lists`, cccb19b), and the counts here are its. Its lists held 30 records (29 variations, 17 papers) where a submission found no report and the paper was out (6 of them where a submission says not in the literature at all, 24 where it says only not in people with a related condition), 88 uncertain or conflicting, and 27 pathogenic with no report found among the papers cited. The first list leaves out matches on the protein change alone and statements that only say "as pathogenic or benign".

**Two rules that failed.** The plan was to count a cited paper as a case report if triage kept it (`gate_kept`). The ACMG guideline (25741868) itself is `gate_kept`: a ClinVar citation vouches for a paper against the model's rejection. A cited paper now counts only if it has an extracted record of the variant. The first version of that rule then took a missing record as proof. An adversarial review by a subagent, which read the submissions' full comments, found variation 1503423 (p.Pro416Ala): a laboratory says 31719132 reports it, an extraction of 2026-11-04 found it, and the one of 2026-11-05, which is current, did not. Every extraction we hold now counts, and a paper a submission says reports the variant is left unchecked, never ruled out.

**What else the review changed.** The first list was headed "Described as unreported", which most of the sentences do not say; each statement now carries its scope. 38321573, a change found only in a tumor, was kept off the page. A fetch in which fewer than half of our variations have a citation is refused, since a changed id format would otherwise read as ClinVar citing nothing. Papers named as `Tan_2019` or `Kiss2019` are read. A comment parsed differently counts as `reread`, not as ClinVar changing.

**Checked.** Ten gaps, five of them from the first list, were compared with ClinVar's own records through E-utilities `efetch`, a separate route from the bulk files. In all ten the variant and classification agree, the paper's PMID appears nowhere in the record, and each quoted sentence is there word for word. The review looked for each gap's PMID, PMCID and first author in the full comments and found none. Whether each paper reports the same variant in a relevant patient has not been read by a person.

**A second review** by a subagent, of the row details on the Data page, found that "No record of this variant" was shown for the 24 released records that have no variant key and so were never looked up; ClinVar has at least one of them (27166760 p.Pro304Leu, variation 707708). The page now says which were not looked up, and otherwise that we found none. Submissions alike in laboratory, classification and date had been shown as one (26 records); they are now told apart by accession. PMIDs listed after a paper named by author and year are read, which reread one variation. None of the counts above changed.

**The 30 rows, read against their papers.** Three subagents each read a third of the rows in the papers' extracted text, without our records' summaries; their verdicts are comparison data in the gitignored `data/review/`, not a person's reading. All 30 papers report the same variant and none reports it as somatic. 11 rows plainly contradict a laboratory's sentence, 6 of them the unqualified kind; the rest are arguable or leave it true. They would drop 4: two carriers from a population sample (34691145 COL4A2 p.Arg431Ter and p.Gly503GlnfsTer66), one whose sentence is about porencephaly (36973604 COL4A2 p.Asp583Gly), and one child who also has a de novo HK1 change (33057194 COL4A1 p.Ala1072Val, confirmed in the paper's full table). All testing in 38539105 was done by Invitae, whose successor's sentences 4 of the rows quote, and 29770612 is evidence against its variant. That page's first list was therefore split by what the sentence says. The 6 records of the new first list are the 6 the subagents marked as contradicting PreventionGenetics; the 24 are labeled a weaker gap.

**Somatic changes leave the release.** `rows.is_somatic` flags a record whose own account of its carrier says the change is somatic. It holds on 4 of the 554 current records: 40932096, which the person had already rejected, and 31575382, 33830670 and 38321573, which were released. The release went from 455 records to 452, and from 350 variants to 349.

Machine-matched. A missing citation is not evidence about a variant. For research use; not clinical advice.

**A designation that is only the gene and a protein change** (`COL4A1-P304L`, 27166760) is now asked, when nothing else in the record can be: one query, which resolved to p.Pro304Leu and matches ClinVar's variation 707708. `COL4A1-G936A` in the same paper is not, since both letters could be bases. The release went from 349 variants to 350.

## Prompt v2 and review c4: the trial (2026-12-22)

84 papers: the 58 of the 2026-12-16 trial, whose rows came from a different draft and are not used, the four somatic papers, the homozygous and mosaic families, papers with unaffected carriers, nine that v1 said had variants and gave no record, and ten whose records were held back only because the reviewer abstained. $4.59 to extract, $3.37 to review, $0.57 for the seeded test, through the Batches API. The draft was not changed afterwards, so the rows count toward the full run. The limits were written down before the run.

| Limit | Result |
|---|---|
| All known somatic papers come back somatic, and no germline or mosaic carrier does | 4 of 4 (31575382, 33830670, 38321573, 40932096), and one more, 29662108, a tumor proteomics paper. No false one found in 243 records |
| The review catches at least 16 of 20 records corrupted on purpose | 17, each with a quote that is in the text. Two gene swaps were on copy-number changes spanning both genes, so the swapped record was true. One inflated count was called unsettled, which empties it. None of 37 untouched records beside them was disputed |
| At most 5% of the counts that became empty were stated in the paper | None of 49. 43 are 42099677, whose variants are named only in a figure and which says three pairs of carriers are siblings without saying which; the others are carriers whose number or relatedness the paper does not give |

**Against v1.** 217 of v1's 226 records match a v2 record. Of the nine that do not, seven are the same variant in other words, which nothing keys (two of them, in 30413629, now carry the body's phrase instead of a label read off a figure), and two are 37977146, a cell-line study of patients published before. No proband count changed value, one family count did, and the inheritance of one proband (24628545) moved from de novo to inherited under the new rule for a parent's mosaicism. 26 records are new: the papers that never name their variant, and the second gene of copy-number changes that span both. Ungrounded quotes: none.

**What the review now does.** 129 upheld, 111 with something unsettled, 2 no carrier finding (34313325, a burden-test input; 29662108), 1 disputed. Nothing is held back for an abstention. 65 records are held back: 55 rest on a figure, 5 are somatic, 3 were read from a title, one is disputed and one is no carrier finding. 43 records have a gene, variant or quote in doubt: 25 were read from an abstract or a title, most of which name no variant, and 13 from a figure.

**Labels.** 42 of the 50 record labels follow their record to v2.

**Limits.** The trial was chosen for hard cases, so its rates do not describe the corpus. The seeded errors are plain ones; a subtle one is likelier to pass. The emptied counts were checked against the text by Claude Code, not by a person. For research use; not clinical advice.

**Cost of the rest.** Extraction cost 1.06 times what v1 cost on the same papers, and the review 1.22 times c3. For the other 629 papers that is about $18 and $16, or $34, before any paper whose text a new fetch changes.

## Every paper under prompt v2 and review c5 (2026-12-22)

The 629 papers still on v1 were extracted again from the text v1 had read, and 19 new ones were fetched and read. $18.49 to extract and $15.43 to review, through the Batches API, no failures; $42.93 with the trial and the $0.48 of c5, below. No paper already read was fetched again: over 620 refetches of kept papers on 2026-12-14 and 15 one text had changed, from full text to abstract.

| | v1, c3 | v2, c5 |
|---|---|---|
| Papers read | 713 | 732 |
| Records | 554 | 685 |
| Released | 452 | 600 |
| of them complete / partial | 304 / 148 | 320 / 280 |
| of them with the variant, gene or carrier in doubt | held back | 132 |
| Distinct variants | 350 | 362 |

**The evidence table grew mostly by papers that never name their variant.** 122 of the 132 records in doubt have an unsettled variant; 99 of the 132 were read from an abstract. v1 made a record for some such papers and none for others. They have no `variant_id`. Without them 468 records are released, 16 more than under v1. No record matched to one that v1 released is held back.

**Counts agree.** Of 444 records released both times, 420 have the same proband count, 15 are now empty, 9 that were empty have one, and none has another number. Two probands moved from de novo to inherited under the rule for a parent's mosaicism, and `n_tested` differs in 5. Eight copy-number changes are now typed as gains. 32 released records count unaffected carriers, 6 are homozygous and 2 compound heterozygous. 5 records are somatic and held back.

**Lost.** 21 v1 records have no v2 record that matches by name or key, 8 of them released. All but two are the same variant worded differently; the two are 37977146, a cell-line study of patients published before.

**6 variants left the variants table and 18 joined it.** The 6 have quotes that do not show the variant in the carrier, and stay in the evidence table with a mark. 10 of the 18 come from the new papers.

**Review c5: a burden-test table can report carriers.** c4 called a variant no carrier finding when the paper names it "only as input to a gene-burden or association test". That held back 33 records in four papers that do say who carries the variant, or that their cases do: 36973604 lists the stroke patients by sample ID (`STR-184`), 35982159 autism trios and 34313325 relatives of cancer patients by theirs, and 39082428 lists the variants found in its cases. c5 asks whether the paper says that its own participants carry the variant. The change can only turn that one verdict into another, so a c4 review without it stands (`challenge.still_stands`) and only the five papers that had it were reviewed again, for $0.48. 29662108, which scores variants taken from another dataset, is still no carrier finding. The seeded test above was run on c4 and not repeated.

**Two spellings** the re-extraction brought got no key and now do: alleles in table cells of their own (`13 | 110853816 | A | AG`), and a designation that is only a coding change (`c.903+39(IVS16)G>C`).

Machine-checked; no person has read the new records. For research use; not clinical advice.

## Reference lists as a discovery source, and a better one beside them (2026-12-24)

Do the papers we read cite carrier papers we never found? `col4a1a2-dev references` read the reference lists of the 732 papers read (438 from stored full texts, 275 of 338 asked of Europe PMC), subtracted the ledger, and kept a cited paper if a sentence citing it names our genes beside a clinical word, or if Europe PMC finds a gene symbol in its record or indexed text. About 830 requests, no Claude API calls.

| | |
|---|---|
| Distinct papers cited | 23,222 |
| Not in the ledger | 22,551 |
| Candidates: by citing sentence / by gene search / either | 355 / 254 / 566 |
| Candidates whose body PubMed Central serves | 278 of 410 asked |
| Bodies naming a gene / naming it beside a variant | 143 / 7 |

**What reading them found.** Claude Code read the sentences and table rows, not a person. 88 open candidates with a clinical title were also checked for supplementary tables, a one-off that is not in the tool.

- **9 papers name the variant in their own patients.** In the text: 28252636, 30266093, 38444904, 29582070 (two patients), 36564356 (pathology of COL4A1 `c.*32G>A`). Only in a supplement: 37645600 (two), 40183601 (two), 42614610 (a VUS). 32398770 lists COL4A1 among one patient's rare variants and is the weakest.
- **3 name the gene as a patient's diagnosis and no variant**: 25735936, 27959697, 31957018.
- **4 closed papers look strong from the citing sentence**: 25666757, 28574861 (COL4A2 `c.3896G>A`), 33475165, 37776659. The first and last have a copy outside PubMed Central. Of the 218 candidates with a citing sentence whose body we could not read, 41 do.
- At least 3 of these variants may be patients we already have: Gly764Asp, Gly960Val and `c.*32G>A` are released from other papers.

**The rule set before the run** was 10 or more readable papers for a new source, 3 to 9 for adding them once. It did not say whether a paper that names only the gene counts, and the answer turns on that: 9 without them, 12 with. An extraction record needs a variant, so 9 is the number used.

**Control.** Of 317 papers with a released record, 193 are cited by another paper we read; the citing-sentence rule flags 120 of the 193 (62%). These are papers we already found, so the rate for the ones we miss is probably lower.

**The comparison did better.** Europe PMC's full-text index holds 9,139 open papers naming either gene. 1,603 with a PMID also name exome, genome, panel, targeted or Sanger sequencing. 843 of those are not in the ledger. The body scan that `papers fetch` already runs on rejected papers was run on all 843, in 58 requests:

| | Papers |
|---|---|
| Body names a variant beside a gene | 45 |
| Own patients or relatives, by the matching row | 33 |
| Uncertain (association, burden or review context) | 5: 36641423, 38808331, 39399103, 40869941, 41393855 |
| Not a carrier paper (tumours, reviews, a variant of another gene) | 7: 29970176, 32854191, 37745687, 38002998, 39066986, 40908116, 42279281 |

Only 3 of the 33 are cited by a paper we read, so reference lists would have missed 30. 38 of the 45 are from 2023 on: new papers have had little time to be cited. The 33 include variants of uncertain significance.

**Limits.** The body scan reads no supplements, and three of the nine papers above carry the variant only there, so 45 is a floor. The other 7,500 or so open papers naming a gene were not scanned. 232 cited papers with a DOI and no PMID were not searched, and 872 references had neither. Machine-read; no person has checked these papers. For research use; not clinical advice.

## The full-text search and the supplement scan, run (2026-12-24)

The pool measured above became a discovery source (`[fulltext]` in the config), rejected papers' supplementary tables are now scanned after their bodies, and `papers fetch --pmid` keeps a paper asked for by number.

**Before building.** The supplement scan was piloted on 100 of 533 eligible papers. It had to find the three supplement-only papers known from the reference lists and at least two more; it found those three, three more carrier papers (43096744, 43219471, 43156548) and one tumor table (39215000). Dropping the sequencing words from the search was tried too: 5,881 of the 5,901 further open papers were read and 11 matched, about 3 of them own carriers by the matching row. The narrow query stayed.

**The fetch**, over the whole window (2000 on):

| | |
|---|---|
| Papers the full-text search returned / no other source did | 1,672 / 844 |
| New triage calls | 841, $0.08 |
| Rejected open papers whose body was read / kept | 2,982 / 70 |
| Of those, supplements asked for / kept | 1,845 / 23 |
| Kept papers not already read | 96, 88 found by the full-text search alone |

The body and supplement counts include papers earlier runs had kept. The supplement scan took about 100 minutes of rate-limited requests; each paper is opened once, so a later run opens only new ones. The first run reached a two-hour limit after its ledger events and before its snapshot was written; a second run finished the snapshot from the caches, with no Claude spend.

**Extraction.** 53 papers: 49 of the 96, picked by Claude Code because a matching row or sentence showed a COL4A1 or COL4A2 variant in what looked like the paper's own patients, and 4 of 5 fetched by PMID (40653787, 37264783, 36564356, 29582070; not 32398770).

| | |
|---|---|
| Papers with a record | 52 of 53 |
| Records | 80 (70 COL4A1, 10 COL4A2) |
| Quotes grounded | all |
| Distinct variants / not in any earlier record | 72 / 41 |

The variant counts leave out two records whose paper names no specific variant. The paper without a record, 42684449, cites its COL4A1 variant from an earlier study. 41202470 writes seven variants as GRCh38 coordinates with a protein change; Ensembl gives the same protein change for all seven.

**None of the 80 is released**: the review was not run, to stay inside the month's budget, and a record no review has upheld is held back. Many are variants of uncertain significance, and some patients may be ones an earlier paper already reported.

**Left unextracted: 47 of the 96**, and 32398770. Mostly somatic variants in tumors, reviews, and panels that list a gene with no variant in a patient. A few may hold a carrier: 38808331, 39399103, 42135206, 29895856.

**Cost.** $3.98: triage $0.08, figure transcription $0.42, extraction $3.48 (about $0.066 a paper, against $0.052 before; these papers are longer). The 49-paper batch was capped at $2.95 and cost $3.25. The estimate assumed 3 characters a token, called low on purpose; over 844 earlier extractions of more than 10,000 characters the median is 2.45 and the 5th percentile 2.04. It now assumes 2.

No person has checked these papers. For research use; not clinical advice.

## A Haiku check on gene passages before extraction (2026-12-24)

Asked whether a paper's own people carry a germline variant, from the passages naming a gene, Haiku said no to 4 of 251 papers with records (3 of them somatic only) and, with the 21 papers that never name a gene, would skip 131 of 196 without. It missed the rule set beforehand: 3 lost in the held-out half, where 1 was allowed. $0.12. Nothing in the pipeline changed. Details in `docs/validation.md`, section 11.

## Gene passages shown at triage (2026-12-24)

With whole tables, section headings and a sentence either side, "unclear" answers fell from 47 to 21 of the same papers, and to 14 of all 447 with a reworded prompt. 151 of 196 papers without records would be skipped; 4 of 251 with records got a "no", 2 of them germline, where 1 was allowed. Of 300 rejected open papers 13 got a "yes", and 6 of those report a human carrier the pipeline now misses. $0.18. Nothing in the pipeline changed. Details in `docs/validation.md`, section 12.

## Whole paragraphs instead of sentences at triage (2026-12-24, unfinished)

Showing Haiku the whole paragraph, with firmer wording, did no better than a sentence either side: 7 "no" answers on 251 papers with records against 4, and 146 of 196 papers without records skipped against 151. The account ran out of credit before the rejected papers were finished. $0.18. Details in `docs/validation.md`, section 13.

## Gene passages built into triage, and rehearsed (2026-12-24)

`papers fetch` now asks about an open paper on the passages of its text that name a gene (`p2`, the sentence version), and marks a doubtful keep to be extracted last. No Claude call was made: a full fetch on a copy of the curated data, with a dummy key and no budget, replayed the answers the experiments had paid for.

| | |
|---|---|
| Answered from the archive: yes / unclear / no | 13 / 5 / 281 |
| Rejected unasked, naming neither gene outside the references | 169 |
| Left for a paid run | 2,276 |
| Earlier keeps it turned into rejections | 0 |

Building and rehearsing it turned up four faults, now fixed. The rehearsal found that 31 papers were about to be rejected as naming no gene when they name one in an appendix, a table footnote or a figure caption that our parser leaves out; they are asked about on the abstract instead. A paper naming a gene only in a table's caption or a heading would have waited for a paid run for ever. With no credit, the abstract question kept every paper it failed on; it now leaves them for later. And a batch the API refused left a marker that held its requests back until a person cleared it.

The curated data did not change.

## Variant classes, licenses and the papers with no variant row (2026-12-24)

Prompted by an outside review of the v0.5.0 landing page. No Claude calls.

**The map's key was wrong for 23 variants.** It drew every `missense_glycine` as breaking the Gly-X-Y repeat. 9 of those 146 are not at a repeat glycine: five sit in NC1, two in a natural interruption, two before the helix. And 14 changes at a repeat glycine had no extracted type, so they were drawn as "any other change". The class now comes from the variant's key and the repeat as read off the reference proteins (444 glycines in COL4A1, 429 in COL4A2). An adversarial review by a subagent found the first version of that table starting ten runs a triplet late, after one-residue interruptions; it now matches the sequence in a test.

| Class | Variants |
|---|---|
| Repeat glycine | 151 |
| Other substitution in the helix | 94 |
| NC1 substitution | 35 |
| Splice | 27 |
| Truncating | 21 |
| UTR | 6 |
| Other | 28 |

**Published papers with no variant row**: 119 of 317. In 103 the text we read does not settle which variant it is, 9 report copy-number changes, 5 use a notation we could not place, and in 2 the carrier is unsettled. 84 of the 119 were read from an abstract or title alone.

**Licenses.** Europe PMC returned 779 of the 785 papers with an extraction. Of the 600 released records, 248 come from CC BY articles, 1 from CC0, 138 from CC BY-NC variants, and 213 from articles with no license recorded. Europe PMC's answer is published as it gives it. Where the article's stored XML links a Creative Commons license, the two agree. Two that state theirs in words do not: 41089465 says CC BY where Europe PMC says cc by-nc, and 39215698, which is in the release, says only that text mining and fair use are allowed where Europe PMC says cc by-nc-nd.

**The agreement figure.** 3 of 280 partial records were in the sample of 38 because it was drawn on 2026-12-04, before partial records were (the code landed on 2026-12-14, and v0.4.0 first published them). The notice now says so.

## Prompt caching, measured (2026-12-24)

Anthropic suggested our caching was poor. Measured over all 7,464 archived responses since 2026-11-03. No Claude calls, and nothing changed as a result.

**The shared prefix is cached.** Every call site marks its system prompt (`llm.system_block`). 7,407 requests (99.2%) read it from the cache and the other 57 wrote it; in each of the 12 batches of 100 or more, at least 99% read it. But only 31% of input tokens are cache reads, because the rest is almost all paper text, which differs in every request. That is probably what the suggestion saw.

| Spend | USD |
|---|---|
| Uncached input, mostly paper text | 96.09 |
| Output | 39.41 |
| Cache reads | 2.20 |
| Cache writes | 0.48 |

These sum to $138.18; `col4a1a2 spend` gives $138.42 because it also counts attempts a fallback replaced.

**Little is left to gain.** A longer TTL or pre-warming could save at most the $0.48 of writes. The one large repeat is a paper's text, read by the extraction and again by its review. Reading it twice costs, in units of the standard input price:

| Route | Cost |
|---|---|
| Two batch requests, no caching (today) | 1.00 |
| Batch, 1-hour cache, the second read a hit | 1.025 |
| Synchronous, 5-minute cache | 1.30 |
| Batch, 5-minute cache, the second read a hit | 0.65 |

The last cannot be relied on: the review needs the extraction's answer, so it goes in a later batch, normally more than five minutes on. Sharing would also need one system prompt, schema and effort for both calls, since a change to `output_config.format` or to effort invalidates the cached text.

**A caching change is not free to try.** `cache_control` is part of the request digest (`llm.request_digest`), so changing it stops every archived answer from replaying.

## Triage on gene passages, run on the corpus (2027-01-02)

The passage question of 2026-12-24 asked about every open paper, with a new search over the whole window, then extraction and review. The 53 papers extracted on 2026-12-24 were reviewed first.

**Triage.**

| | |
|---|---|
| Passage answers: yes / unclear / no / names no gene | 79 / 62 / 2,439 / 169 |
| Papers kept and not already read | 155 |
| Of those, kept on 2026-12-24 and set aside then | 32 of 47 |
| Left untriaged | 0 |

"Yes" was 3% of answers, under the 10% set beforehand as the point to stop, and all six carrier papers known from the sample were kept. The run reached its $2 cap in figure transcription, so figures of 14 papers were not read; a figure-sourced record is never released.

**Extraction and review.** All 155 kept papers, and three asked for by PMID because an earlier reading found a patient in them (32398770, 27959697, 31957018).

| | 53 of 2026-12-24 | 155 from triage | 3 by PMID |
|---|---|---|---|
| Papers with a record | 52 | 67 | 3 |
| Records | 80 | 98 | 3 |
| Upheld / unverifiable / disputed / not a carrier finding | 50 / 29 / 1 / 0 | 40 / 54 / 0 / 4 | 0 / 3 / 0 / 0 |
| Papers released | 52 | 54 | 3 |
| Records released: complete / partial | 50 / 29 | 35 / 46 | 0 / 3 |
| Variants no earlier paper gave | 41 | 20 | 0 |

No judgement was fabricated. Of the 54 released papers from triage, 45 had answered "yes" (of 79) and 8 "unclear" (of 62). 7 are among the 47 set aside on 2026-12-24 and 47 are kept by this triage alone, against the 20 to 110 the sample predicted. Most partial records name the gene and not the variant, as cohort tables often do, so the gain in variants is smaller than the gain in papers.

**The release would hold** 763 records from 426 papers, from 600 and 317, and 423 variants.

**One spelling added.** 38943082 writes `chr13:start:end:ref:alt`, which the parser did not read; its five COL4A2 variants would have had no row.

**Cost.** $20.96: the December papers' review $2.91, triage and figures $2.01, extraction $8.55, review $7.48. One extraction batch waited over two hours with no request done, then finished.

Claude Code read the new records' quotes before the review; no person has checked these papers. For research use; not clinical advice.
