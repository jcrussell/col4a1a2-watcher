# Validation

How we have checked the extraction and its review against something other than themselves, what each check found, and what it decided. Each section gives the question, enough method to run it again with `col4a1a2-dev`, the result, its limits and the decision. The dated entries in [measurements](measurements.md) hold the full numbers; this page is the index to them and the argument they make together.

The tools live in `col4a1a2-dev`, not in the pipeline's CLI, because they measure the pipeline rather than run it. Their outputs go to the gitignored `data/validation/` or, for the person's labels, to `data/curated/labels/`, the only validation data that is tracked and published. A dataset and the mechanism that built it are kept or dropped together: the subagent comparison rows were dropped before this branch landed, and the tool that made them stayed.

| Check | Against | Tool | Entry in measurements |
|---|---|---|---|
| 1. Coverage audit | ClinVar, NCBI Gene, reference lists, PubTator snippets, files on disk | network audits, since folded into `papers fetch` | 2026-11-04 |
| 2. Subagent reproducibility | Claude Code subagents on the same input | `subagents export/import extractions` | 2026-11-05 |
| 3. Subagent and API reviewers | Claude Code subagents on the same records | `subagents export/import challenges` | 2026-11-05 |
| 4. The c2 rubric and its gate | two subagent runs per round | `subagents gate` | 2026-11-05, 2026-12-03, 2026-12-04 |
| 5. Survey coverage | three published surveys' variant tables | `survey` | 2026-12-03 |
| 6. A person's labels | one non-specialist reader | `labels` and the review page | 2026-12-05, 2026-12-08 |

## 1. What the API approach misses (2026-11-04)

**Question.** Does the pipeline lose papers or text before Claude ever sees them: in discovery, in triage, or in what is fetched?

**Method.** Three read-only audits of v0.2.0, each against an outside source: discovery against the papers ClinVar, NCBI Gene and our kept papers' reference lists cite; triage against PubTator's full-text search snippets; fetched content against the XML and bundles on disk. 695 requests through `PoliteClient`, no Claude calls.

**Result.** Discovery lost nothing to slicing or paging; 52 relevant in-window papers were missed for their wording, and four query changes (including ClinVar citations as a third source) now find them. No abstract was misread by triage; 20 verified false negatives were cohort screens built around another gene, and the snippet promoter catches 15 of them. Two parser bugs lost body text in 78 papers, and supplement caps, unopened ZIPs and image-only tables lost more; all were fixed.

**Limits.** Closed-access papers (214 without a PMCID) remain unread; nothing here reaches them.

**Decision.** The coverage fixes landed in `papers fetch`; the audits were one-off and are not tools.

## 2. Are subagent extractions the same as the API's? (2026-11-05)

**Question.** When API credit ran out, could Claude Code subagents answer the same prompts in its place?

**Method.** `col4a1a2-dev subagents export extractions` writes each paper's system prompt, schema and user message; subagents answer each paper in a fresh context, blind to the API's answer and forbidden to check quotes with tools; `subagents import extractions` grounds the answers and stores them under their own label. Pilot: 15 papers with current API extractions on identical text, stratified by size (seed 20261105).

**Result.**

| | Agreement |
|---|---|
| Variant set | 74/74 on both sides |
| Probands, families, tested, inheritance counts | 566/566 |
| `n_total_carriers` | 56/74; every difference is the subagent inferring what the schema says to leave null |
| Phenotype systems | 69/74 |
| Quotes grounded | 165/165 and 161/161 |

**Limits.** Both sides are the same model reading the same input, so this measures reproducibility, not accuracy.

**Decision.** Subagent answers are comparison data and never count (section 7). The 49 extraction rows they produced were dropped before landing.

## 3. The subagent reviewer against the API reviewer (2026-11-05)

**Question.** Does a subagent review the records the way the API reviewer does?

**Method.** `subagents export challenges` and `import challenges`, which run the same `challenge.check`, so an ungrounded refutation is counted as fabricated. Unpaired: 81 papers (264 records) and 163 zero-record papers. Paired: 25 papers (82 records) the API had reviewed on identical text and records, 12 chosen because the API had not upheld everything there and 13 at random.

**Result.** No fabricated refutation and no invented missed variant on either side. Paired agreement was 52/82, and almost all of the gap was one policy: the API called every figure-sourced record unverifiable, and the subagent upheld 25 of 38. Without the one paper that held most of them, the reviewers agreed on 39 of 44, disagreeing both ways. Among the 163 zero-record papers, no paper with a newly reported patient printed a variant the extraction missed.

**Limits.** The unpaired samples differ, so their columns are context, not a comparison.

**Decision.** The disagreement was a gap in the rubric, not in either reviewer, which led to section 4.

## 4. The c2 review rubric and its gate (2026-11-05 to 2026-12-04)

**Question.** Can a rubric make the review reproducible enough to count, before paying for a full re-review under it?

**Method.** Prompt `c2` judges each field as stated, contradicted or unsettled and gives every verdict a sentence. It was calibrated on the 25 paired papers in two rounds, each by two independent subagent runs. It was then stress-tested on the other 196 papers with records (432 records), whose reviewers logged every case the rubric failed to decide; 204 gaps became six rulings. The gate, fixed before the API ran: the API under the final `c2` must match at least one of two fresh subagent runs on 79 of the 82 records.

```
uv run col4a1a2-dev subagents gate --runs <run a> <run b> --min 79
```

**Result.**

| Comparison | Agree |
|---|---|
| API `c1` vs subagent `c1` | 52/82 |
| Subagent `c2`, round 2, run a vs run b | 80/82 |
| Final `c2`, run a vs run b | 79/82 |
| API under final `c2` vs either run (the gate) | 79/82 |

The three gate misses: the API was stricter than the rulings on two records of 22333902, and upheld a maternal inheritance (37830085) that the text does state and both runs abstained on. The full run then reviewed 633 papers through batches for $14.59, with no refusal or failure. Confident records went from 163 to 209.

**Limits.** The API review is calibrated against subagent runs, which are the same model; agreement is not accuracy. One dispute (39350129) is the rubric's fault: `c2` restates de novo without the extraction prompt's exception for untested paternity.

**Decision.** `c2` is the current review. A `c3` should take the de novo definition from the extraction prompt and could drop the `basis` field; at about $15 a full re-review, it waits on the roadmap until more than one record needs it.

## 5. Survey coverage (2026-12-03)

**Question.** Measured against variant tables that other people compiled, how much of the literature does our table hold, and why is the rest missing?

**Method.** Three surveys tabulate COL4A1/COL4A2 variants against the papers reporting them: 38392956 (Supplementary Table S3), 22914737 (Tables 2 and 3) and 36270382 (Supplementary Table 7). Each (variant, cited paper) pair is matched to the current records of that paper with the shared keys (`normalize.designation_keys`, gene-aware, and Ensembl's answers), plus three loosenings only a survey needs (frameshifts compared up to `fs`, a survey's c. change matched through Ensembl's protein change, and two stated equivalences). Offline.

```
uv run col4a1a2-dev survey        # data/validation/survey/survey-audit.json
```

**Result.** 114 pairs over 71 papers, 111 in scope.

| Text we extracted from | Covered | Not covered |
|---|---|---|
| Full text | 24 | 0 |
| Abstract only | 20 | 38 |
| Title only | 1 | 15 |
| Not extracted, in the ledger | 0 | 3 |
| Not in the ledger | 0 | 10 |

When we hold the full text, we have the variant. Every miss is a missing text: an old, closed paper we read only as an abstract that names no variant, or one discovery never found. The papers that would recover the most pairs are the phenotype-founding papers (HANAC, porencephaly, calcification), all abstract-only here.

**Re-run on 2026-12-08.** The port to `col4a1a2-dev survey` was run on the same data as the original script and agrees with it on all 129 pairs, their categories and their text checks. Against the table above, three pairs have moved from "not extracted, in the ledger" to abstract- or title-only, because those papers have been extracted since (633 current extractions then, 663 now).

**Limits.** Two pairs were matched by hand (`HAND_CHECKS`). The surveys disagree with each other in places, and one has a typo the audit corrects. 36270382's table is row-capped in our parse.

**Decision.** Recovering more variants is a question of texts, not of extraction. The licensing question comes first for the five uncovered papers that have a PMCID but no open-access licence.

## 6. A person's labels (2026-12-05 and 2026-12-08)

**Question.** Measured against a person reading the papers, how precise are the records, and how many variants does Claude miss?

**Method.** `col4a1a2-dev labels sample --seed 42` drew both queues once and was committed straight away. `labels export` writes the review page's data, without Claude's counts, and the page in `src/col4a1a2/dev/review_page.html` is published beside it as a private artifact. `labels import` validates the file the page saves and appends rows to `data/curated/labels/`, and `labels score` derives the figures (`docs/review.md`). Recall papers are read blind: the page shows none of Claude's records for them.

**Result.**

| | |
|---|---|
| Record labels | 50 published records. 30 labeled blind under the final questions: every field agrees with Claude in 16 (64%). After adjudicating the disagreements against the text, one confirmed Claude error in 50 (a somatic variant recorded as a carrier) |
| Recall labels | 14 papers read blind, 9 with full text: 12 of 12 variants found, 95% interval 76-100%; the reader found 12 of the 15 records unaided, and the 3 others name no variant |

**Limits.** One non-specialist reader. The first 20 record labels were revised with a model that had seen Claude's answers, so they are not independent, and the adjudication of the rest is a model's, not a second person's. Counts and inheritance are written in field shorthand a non-specialist needed explained. Supplements were not read for recall.

**Changes since.** Matching a recall entry to a record now keys on the gene, reads unprefixed and bracketed forms, and never matches on `p.?`. Re-matching the saved labels file under the new keys gives the same 12 matches. New `missed_labels` rows keep each matched entry as typed (`found_as_written`).

**Decision.** Record labeling stopped at 50: a credible precision needs a reader of the shorthand. Recall reading, which a non-specialist can do, continues. The release's stated spot-check rate counts only the person's labels.

## 7. The rule on subagents

The API produces every row that counts. Claude Code subagents audit and calibrate it: they answered the same prompts to measure reproducibility (section 2), reviewed the same records to find where the reviewer's policy was unstated (section 3), and set the gate the API's review had to pass (section 4). Their answers are imported, if at all, under their own label into the gitignored `data/validation/`, never into the curated logs, so they never reach the ledger, a confident record or the release. `col4a1a2-dev subagents import` refuses the configured model's name, and a refutation whose quote does not ground is counted as fabricated whoever wrote it.

Why: a subagent has no usage, archived response or effort setting, its served model is what the session reported, and two subagents are the same model as the API. Agreement between them measures reproducibility and finds gaps in instructions; it does not establish that either is right. That takes outside references: published surveys (section 5) and a person (section 6).

Machine-extracted and machine-reviewed, spot-checked by one non-specialist as described in section 6. For research use; not clinical advice.
