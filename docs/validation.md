# Validation

How we have checked the extraction and its review against something other than themselves, what each check found, and what it decided. Each section gives the question, enough method to run it again with `col4a1a2-dev`, the result, its limits and the decision. The dated entries in [measurements](measurements.md) hold the full numbers; this page is the index to them and the argument they make together.

The tools live in `col4a1a2-dev`, not in the pipeline's CLI, because they measure the pipeline rather than run it. Their outputs go to the gitignored `data/validation/` or, for the person's labels, to `data/curated/labels/`, the only validation data that is tracked and published. A dataset and the mechanism that built it are kept or dropped together: the subagent comparison rows were dropped on 2026-12-08, and the tool that made them stayed. A tool whose question is answered is removed and its write-up kept: the code of section 10 is at the tag `backup/reference-discovery-pre-squash`.

| Check | Against | Tool | Entry in measurements |
|---|---|---|---|
| 1. Coverage audit | ClinVar, NCBI Gene, reference lists, PubTator snippets, files on disk | network audits, since folded into `papers fetch` | 2026-11-04 |
| 2. Subagent reproducibility | Claude Code subagents on the same input | `subagents export/import extractions` | 2026-11-05 |
| 3. Subagent and API reviewers | Claude Code subagents on the same records | `subagents export/import challenges` | 2026-11-05 |
| 4. The review rubric (c2, then c3) and its gate | two subagent runs per round | `subagents gate` | 2026-11-05, 2026-12-03, 2026-12-04, 2026-12-14 |
| 5. Survey coverage | three published surveys' variant tables | `survey` | 2026-12-03 |
| 6. A person's labels | one non-specialist reader | `labels` and the review page | 2026-12-05, 2026-12-08 |
| 7. Open copies of papers not read in full | Europe PMC's full-text link lists | `opencopies` | 2026-12-12 |
| 9. Other people's reviews | reference lists of two systematic reviews | one-off | 2026-12-22 |
| 10. Our papers' reference lists | the ledger, and open papers' full text | `references`, removed | 2026-12-24 |

## 1. What the API approach misses (2026-11-04)

**Question.** Does the pipeline lose papers or text before Claude ever sees them: in discovery, in triage, or in what is fetched?

**Method.** Three read-only audits of v0.2.0, each against an outside source: discovery against the papers ClinVar, NCBI Gene and our kept papers' reference lists cite; triage against PubTator's full-text search snippets; fetched content against the XML and bundles on disk. 695 requests through `PoliteClient`, no Claude calls.

**Result.** Discovery lost nothing to slicing or paging; 52 relevant in-window papers were missed for their wording, 32 of them cohorts naming our genes only in a table. Four query changes target them, including ClinVar citations as a third source, which alone added 36 relevant papers; the 52 were not re-checked one by one. No abstract was misread by triage; 20 verified false negatives were cohort screens built around another gene, and the snippet promoter catches 15 of them. Two parser bugs lost body text in 78 papers, and supplement caps, unopened ZIPs and image-only tables lost more; all were fixed.

**Limits.** Closed-access papers (214 without a PMCID) remain unread; nothing here reaches them.

**Decision.** The coverage fixes landed in `papers fetch`; the audits were one-off and are not tools.

## 2. Are subagent extractions the same as the API's? (2026-11-05)

**Question.** When API credit ran out, could Claude Code subagents answer the same prompts in its place?

**Method.** `col4a1a2-dev subagents export extractions` writes each paper's system prompt, schema and user message; subagents answer each paper in a fresh context, blind to the API's answer and forbidden to check quotes with tools; `subagents import extractions` grounds the answers and stores them under their own label. Pilot: 15 papers with current API extractions on identical text, stratified by size (seed 20261105).

**Result.** The same variant set on both sides (74/74), and every proband, family, tested and inheritance count identical (566/566). `n_total_carriers` differed in 18 of 74, each time the subagent filling it where the schema says to leave it null, and phenotype systems in 5. Field by field in measurements, 2026-11-05.

**Limits.** Both sides are the same model reading the same input, so this measures reproducibility, not accuracy.

**Decision.** Subagent answers are comparison data and never count (section 8). The 49 extraction rows they produced were dropped on 2026-12-08.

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

**Result.** Agreement on the 82 paired records went from 52 under `c1` to 79 or 80 between `c2` runs, and the API under the final `c2` passed the gate at exactly 79 (each round in measurements, 2026-11-05 to 2026-12-04). The three gate misses: the API was stricter than the rulings on two records of 22333902, and upheld a maternal inheritance (37830085) that the text does state and both runs abstained on. The full run then reviewed 633 papers through batches for $14.59, with no refusal or failure. Confident records went from 163 to 209.

**Limits.** The API review is calibrated against subagent runs, which are the same model; agreement is not accuracy. One dispute (39350129) is the rubric's fault: `c2` restates de novo without the extraction prompt's exception for untested paternity.

**Decision (2026-12-04).** `c2` became the review. A `c3` should take the de novo definition from the extraction prompt and could drop the `basis` field; at about $15 a full re-review, it waits on the roadmap until more than one record needs it.

**c3 (2026-12-14).** `c3` names the fields at issue in each verdict (`fields_at_issue`) and takes the extraction prompt's de novo definition, including its exception for unconfirmed parentage. `basis` was kept. A draft that dropped it upheld 29 of the 79 records `c2` could not verify on a 30-paper sample; with `basis` restored the same sample gave 29 again, so the shift is the prompt's, not the missing sentence's. 17 of the 29 are one cohort (36973604), whose carriers are named only in a supplementary variant table: `c2` held the quotes, a bare HGVS string and the cohort size, to say too little, and `c3` upholds them from the table row. The draft's rows were discarded and never stored. Against the same two subagent runs, `c3` matches at least one on all 82 gate records, where `c2` matched 79. The same agreement caveat applies. `c3` replaced `c2` as the current review on 2026-12-14, and every current record was reviewed again under it.

## 5. Survey coverage (2026-12-03)

**Question.** Measured against variant tables that other people compiled, how much of the literature does our table hold, and why is the rest missing?

**Method.** Three surveys tabulate COL4A1/COL4A2 variants against the papers reporting them: 38392956 (Supplementary Table S3), 22914737 (Tables 2 and 3) and 36270382 (Supplementary Table 7). Each (variant, cited paper) pair is matched to the current records of that paper with the shared keys (`normalize.designation_keys`, gene-aware, and Ensembl's answers), plus three loosenings only a survey needs (frameshifts compared up to `fs`, a survey's c. change matched through Ensembl's protein change, and two stated equivalences). Offline.

```
uv run col4a1a2-dev survey        # data/validation/survey/survey-audit.json
```

**Result.** 114 pairs over 71 papers, 111 in scope; every pair whose paper we read in full is covered (the table by text read is in measurements, 2026-12-03). When we hold the full text, we have the variant. Every miss is a missing text: an old, closed paper we read only as an abstract that names no variant, or one discovery never found. The papers that would recover the most pairs are the phenotype-founding papers (HANAC, porencephaly, calcification), all abstract-only here.

**Re-run on 2026-12-08.** The port to `col4a1a2-dev survey` was run on the same data as the original script and agrees with it on all 129 pairs, their categories and their text checks. Against the original table, three pairs have moved from "not extracted, in the ledger" to abstract- or title-only, because those papers have been extracted since (633 current extractions then, 663 now).

**Limits.** Two pairs were matched by hand (`HAND_CHECKS`). The surveys disagree with each other in places, and one has a typo the audit corrects. 36270382's table is row-capped in our parse.

**Decision.** Recovering more variants is a question of texts, not of extraction. The licensing question comes first for the five uncovered papers that have a PMCID but no open-access licence.

## 6. A person's labels (2026-12-05 and 2026-12-08)

**Question.** Measured against a person reading the papers, how precise are the records, and how many variants does Claude miss?

**Method.** `col4a1a2-dev labels sample --seed 42` drew both queues once and was committed straight away. `labels export` writes the review page's data, without Claude's counts, and the page in `src/col4a1a2/dev/review_page.html` is published beside it as a private artifact. `labels import` validates the file the page saves and appends rows to `data/curated/labels/`, and `labels score` derives the figures (`docs/review.md`). Recall papers are read blind: the page shows none of Claude's records for them.

**Result.** Of 50 published records labeled, 30 were labeled blind under the final questions, and every field agreed with Claude in 16 of those (64%); adjudicating the disagreements against the text left one confirmed Claude error in the 50 (a somatic variant recorded as a carrier). Of 14 recall papers read blind, 9 with full text, 12 of 12 variants were found (95% interval 76–100%). The field-by-field figures are in measurements, 2026-12-05 and 2026-12-08.

**Limits.** One non-specialist reader. The first 20 record labels were revised with a model that had seen Claude's answers, so they are not independent, and the adjudication of the rest is a model's, not a second person's. Counts and inheritance are written in field shorthand a non-specialist needed explained. Supplements were not read for recall.

**Changes since.** Matching a recall entry to a record now keys on the gene, reads unprefixed and bracketed forms, and never matches on `p.?`. Re-matching the saved labels file under the new keys gives the same 12 matches. New `missed_labels` rows keep each matched entry as typed (`found_as_written`).

**Decision.** Record labeling stopped at 50: a credible precision needs a reader of the shorthand. Recall reading, which a non-specialist can do, continues. The release's stated count of records read by a person comes only from the person's labels, and only from those judged `ok`; a record the person rejected is held back (measurements, 2026-12-11).

## 7. Open copies of the papers not read in full (2026-12-12)

**Question.** The survey audit (section 5) found that every missed variant is a missing text. How many of the papers read from an abstract or a title alone have a legitimate open copy, and whose copy is it?

**Method.** `col4a1a2-dev opencopies` asks Europe PMC which full-text links it lists for each such paper, including the repository and publisher copies Unpaywall found, and puts each paper in its most accessible class. Seven requests; no link is followed. The papers with a copy in Europe PMC or PubMed Central were then asked for again through the pipeline's own two full-text routes.

**Result.** Of 332 papers, 54 have a copy in Europe PMC or PubMed Central, 35 only elsewhere, and 243 none that Europe PMC lists. Of the 54, four give full text today; for 43 the publisher lets PubMed Central serve front matter only, and 7 have no PMCID. The 35 copies elsewhere belong to papers holding 8 records between them.

**Limits.** Europe PMC's Unpaywall links can lag Unpaywall itself, and Unpaywall misses copies. Records in a paper read from its abstract undercount what its full text would yield, so 8 records is a floor on what the 35 hold, not an estimate.

**Decision.** Repository and publisher PDFs are not read (`docs/sources.md`). The four papers the existing routes now serve were read again in full: one went from an unnamed record to four named ones, and the three that triage rejects still have none.

## 8. The rule on subagents

The API produces every row that counts. Claude Code subagents audit and calibrate it: they answered the same prompts to measure reproducibility (section 2), reviewed the same records to find where the reviewer's policy was unstated (section 3), and set the gate the API's review had to pass (section 4). Their answers are imported, if at all, under their own label into the gitignored `data/validation/`, never into the curated logs, so they never reach the ledger, a released record or the release. `col4a1a2-dev subagents import` refuses the configured model's name, and a refutation whose quote does not ground is counted as fabricated whoever wrote it.

Why: a subagent has no usage, archived response or effort setting, its served model is what the session reported, and two subagents are the same model as the API. Agreement between them measures reproducibility and finds gaps in instructions; it does not establish that either is right. That takes outside references: published surveys (section 5) and a person (section 6).

## 9. Two systematic reviews (2026-12-22)

**Question.** Do we miss papers that specialists reviewing the same disease cite?

**Method.** The most recent review, Bonaventura et al. (42508350, *Pediatric Neurology*, July 2026; 99 articles, 367 patients), publishes no reference list that Europe PMC or PubMed carries, and its data are available from the authors on request, so it was checked only on the 16 references its preview page shows, matched by title. An earlier one, Gasparini et al. (39016117, *American Journal of Medical Genetics C*, 2024; 685 individuals), has an open reference list in Europe PMC, and all 88 references with a PMID were looked up in the ledger. Four requests, no Claude calls.

**Result.** Of the 16 visible Bonaventura references, 15 concern these genes, and all 15 are in the ledger. Most were read from an abstract or a title and gave no released record. Of Gasparini's 88, 62 were read, 4 were rejected by triage (a mouse study, a common-SNP study and two reviews) and 22 are not in the ledger. By title, those 22 are guidelines, other genes, methods and general cohorts. Two of the cohorts might list a carrier in a table: 28135719, whose full text in Europe PMC does not name either gene, and 34169787, which has no full text there and was not checked further.

Bonaventura's search closed on 1 July 2024. Of the 209 papers with a released record, 49 were first published after that, with 102 records and 72 variants no earlier paper here reports.

**Limits.** 16 references are the ones a preview page chose to show, not a sample. A reference list is not a list of included studies. A paper first published near the closing date may still be in the review.

**Decision.** The full diff waits for the list of 99, which the authors have been asked for. It would mostly measure the closed-access gap (section 5). Nothing here suggests a gap in discovery.

## 10. The reference lists of the papers we read (2026-12-24)

**Question.** Discovery reads titles, abstracts and index fields. Do the papers we hold cite carrier papers it missed, and are their reference lists the way to find them?

**Method.** `col4a1a2-dev references` collects every reference list, subtracts the ledger, and keeps a cited paper whose citing sentence names our genes or whose own indexed text does; the pipeline's body scan then reads those PubMed Central serves. For comparison it runs the same scan over open papers whose full text names a gene and a sequencing method, with no reference list involved. The rule for acting on the result was fixed before the run.

**Result.** 22,551 cited papers are not in the ledger. Nine readable ones name a COL4A1 or COL4A2 variant in their own patients, three of them only in a supplement; three more name the gene alone. The comparison found 33 such papers among 843, for 58 requests instead of about 750, and only 3 of the 33 are cited by a paper we read.

**Limits.** The carrier judgements are a model's, made from the matching sentence or row. The body scan sees no supplements.

**Decision.** Reference lists are not worth a discovery source. The full-text pool is: the gap is papers whose abstract never names the gene, and it was large enough to close. Both the search and a scan of supplementary tables joined `papers fetch` the same day (`docs/measurements.md`). Of the nine papers, that fetch kept six; `--pmid` added the other three, and 32398770, the weakest, was not extracted. This corrects section 9, which saw no sign of a discovery gap.
