# Methods

How a paper becomes rows in the evidence table, and why each step works as it does. The field rules are the extraction prompt itself (`src/col4a1a2/extract/prompts/v2.md`) and the field descriptions in `extract/schema.py`; the numbers quoted here are recorded with their dates in `docs/measurements.md`. What a data user needs, how to read the published tables and what to beware of, is on the site's Pipeline and Downloads pages and is not repeated here.

## Finding candidates

Three sources run for each window and the union of PMIDs is taken, with every source that found each paper recorded in the ledger's `found_by`.

The Europe PMC query requires COL4A1, COL4A2 or one of the three disease names to appear in the **title or abstract**, or the gene in Europe PMC's substance (`CHEM:`) or keyword (`KW:`) fields, which catch case reports with no abstract. An unrestricted full-text match returns roughly ten times as many papers, mostly cancer, fibrosis and omics work that lists the gene in passing. A second, narrower search reads full text: open papers that name a gene and a sequencing method (`[fulltext]`, below).

The disease names are there because the gene symbols alone have a measured blind spot: 16 papers say "Gould syndrome", PADMAL or "HANAC syndrome" and never name the gene, among them case reports and imaging series of exactly the kind this project exists for. The acronyms are matched as phrases: a bare HANAC also matches plant NAC transcription-factor papers and a 1950 laboratory method. Broad protein-name clauses are left out, since "collagen type IV alpha 1" and its variants in every field add 63 papers for one relevant hit; five narrow phrases ("collagen IV A1", "collagen type IV genes" and the like) add 33 and two relevant papers. "Retinal arteriolar tortuosity" is matched for its familial case reports. PubTator 3 contributes papers where it tagged both the gene and a variant mention, which catches clinical papers that name the gene only in the body. ClinVar contributes the papers its single-gene COL4A1 and COL4A2 records cite, which catches what no text query can: exome and panel cohorts built around another gene that list our genes only in a table.

PubTator and ClinVar return PMIDs with no open-access status and no PMCID, so each
PMID only they found is looked up in Europe PMC before the open-access filter can
judge it. **That lookup decides the size of the corpus**: it resolves about 98%
of its input, and a lookup that silently resolves a fraction would shrink the
corpus with no error. So it queries `EXT_ID` (Europe PMC has no `PMID` field),
drops the PMC-keyed duplicates that `EXT_ID` also matches, and records resolved
against requested in the manifest, warning when the ratio collapses. A PMID that
does not resolve is marked `metadata_source="pubtator_only"` (or `clinvar_only`) and recorded as
`no_metadata`, never as closed access. The papers laboratories name in their ClinVar submissions' comments are candidates too; only one a comment says reports the variant in people counts as cited (`clinvar.named_in_submissions`), since most of the others are guidelines. ClinVar's links carry no date, so its papers are windowed on
the date the lookup returns.

The query is deliberately broad, and we do not tighten it. Whatever a query excludes, we never see, so recall lost at search time is permanently unmeasurable. Filtering happens later, where the decision is recorded and auditable.

## Triage

Most candidates are irrelevant: on abstracts alone the gate kept about 9% of open-access candidates and about a third of closed-access ones, where clinical case reports are concentrated. Triage asks Haiku whether a paper is worth reading in full, and what it shows depends on what is open:

- **Open text** (`extract/passages.py`): Python finds each sentence naming COL4A1 or COL4A2, with the sentence either side and its section heading, and each matching table row with its caption and header. Haiku sees those with the title and abstract, and says whether this paper's own people carry a germline variant: yes, no or unclear. An article that names neither gene anywhere outside its references is rejected without asking.
- **No open text, or no passage to show** (the gene is only in a part we do not parse, such as an appendix): title and abstract only. The question is whether the paper plausibly reports a variant carried by a specific individual, and the prompt leans toward yes, because a false no loses the evidence.

A paper already extracted is not asked about its passages. A call costs a few hundredths of a cent or less. Decisions are cached by prompt version, requested model and, for passages, the text shown, so fetching a window again is free. A call that fails for want of credit leaves its paper, and those after it, for a later run.

**A doubtful paper goes last; it is not dropped.** An "unclear", or a "no" on a paper with evidence of a carrier (a variant beside the gene, PubTator or ClinVar), is kept and marked `extract_last`: `extractions run` takes it after the likely papers, so a budget reaches those first. On 251 papers with records the answer was "no" for 4 and "unclear" for 6, and this rule keeps all 10 (`docs/validation.md`, section 12).

```mermaid
flowchart TD
  CAND["Candidate paper"] --> KEY{"API key available?"}
  KEY -- no --> KW{"Keyword rule:<br/>gene + clinical term"}
  KEY -- yes --> OPEN{"Open text?"}
  OPEN -- "yes, names no gene" --> PRO
  OPEN -- "yes, names a gene" --> PASS{"Haiku, on the gene passages:<br/>does this paper's own<br/>patient carry a variant?"}
  OPEN -- no --> LLM{"Haiku, on title + abstract:<br/>variants in specific individuals?"}
  PASS -- yes --> KEEP["Keep: download full text,<br/>queue for extraction"]
  PASS -- unclear --> LAST["Keep, extract last"]
  PASS -- no --> PRO{"Other evidence:<br/>PubTator snippet shows a carrier,<br/>or ClinVar cites it + clinical term?"}
  LLM -- yes --> KEEP
  LLM -- no --> PRO
  PRO -- "yes, after passages" --> LAST
  PRO -- "yes, after abstract" --> KEEP
  PRO -- no --> SCAN{"Open access: body, or else a<br/>supplementary table, names a<br/>gene beside a variant?"}
  SCAN -- "yes, after passages" --> LAST
  SCAN -- "yes, after abstract" --> KEEP
  SCAN -- no --> SKIP["Skip: record decision<br/>and reason"]
  KW -- yes --> KEEP
  KW -- no --> SKIP
```

Refinements around the gate:

- **Evidence from beyond the abstract** overrides a negative decision. It was built when the model saw only abstracts, and missed the papers whose abstract does not mention our genes; it still decides for papers with no open text. PubTator's search returns a sentence of full text with its gene and variant annotations for each hit; `pubtator.snippet_carrier` keeps a paper when that sentence ties a human HGVS variant to COL4A1 or COL4A2, or annotates the gene beside words about patients or carriers and none about expression, association, animals, tumours or the Alport genes. Measured, it recovers 15 of 20 verified false negatives for 71 extra reads. A ClinVar citation keeps a paper when its abstract carries a clinical keyword, which separates cohorts from the guidelines submitters cite for every gene. The ledger records which promoter decided (`promoted_by`).
- **The full-text search** (`[fulltext]` in the config) adds open papers whose text names a gene and a sequencing method, which no title or abstract search finds. The model turns most of them down, and the body and supplement scans decide. It is asked over the whole window every time, since a paper's text can be indexed long after its date.
- **The supplement scan** (`supplement_scan.py`) opens the supplementary tables of a rejected open-access paper whose body names a gene, outside expression or association, with no variant beside it, and keeps the paper if a table row names both. Each paper is opened once.
- **A paper asked for by PMID** (`papers fetch --pmid`) is fetched without a search and kept whatever triage says.
- **The body scan** reads the full text of every rejected open-access paper with a PMCID and keeps one whose body (not its abstract) has a sentence or table row naming COL4A1 or COL4A2 beside a specific variant designation (`triage.body_carrier_units`, `patterns.BODY_VARIANT`). It targets the case the snippet promoter only partly covers: a cohort screen built around another gene whose COL4A1/COL4A2 carriers appear only in a results table. On the papers already read, one such unit fires on 22 of the 26 that promoters kept and that yielded records, and on 3 of the 75 promoted papers that yielded none. It reads through NCBI efetch, 20 articles a request, since Europe PMC serves one article a request and took 25 to 40 seconds each when the scan first ran. Closed papers are not scanned. Each article of a batch is cached alone, under the request that would fetch it singly, so a later fetch asks only for papers it has not read, and a paper the scan promotes is then read for extraction from that same NCBI text. A promotion stands until a later scan reads the text again: a run with `--no-body-scan`, or one whose efetch chunk failed, does not reject the paper anew (`triage.keep_prior_promotion`). The manifest counts papers asked for, texts that arrived, texts with a body and papers kept.
- A PubTator variant linked to our genes **in the abstract** used to override the model too. It no longer does: all 47 papers it kept against the model yielded no variant, being rs numbers, mouse alleles mapped to the human gene, a review and a COL4A5 paper. It still keeps a paper the budget left unasked.
- A **keyword rule** is the fallback when no API key is present, via `--no-llm-triage`.

## Extraction

One Opus call per paper, at high effort, with the full text converted from JATS XML. Tables are flattened to rows and kept, because variant data often lives in them. The system prompt is cached, and refusal fallbacks are enabled.

Output is a single structured record per paper. The schema is flat by necessity: structured outputs compile to a grammar with a size budget, and a richer schema is rejected outright as too complex. Optional strings use the empty string for "not stated"; `n_total_carriers` alone stays nullable, and `n_tested` uses 0 for "not stated".

The schema answers three questions and nothing else: is this paper new and relevant; what variants does it report; and how many people carry each, out of how many tested. `n_tested` is the denominator that tells a variant in 174 of half a million biobank participants from the same variant in 174 clinic patients. Fields that serve interpretation rather than these questions are deliberately absent: co-segregation counts, per-assay functional structure, and a present, absent-on-exam or not-assessed phenotype status. Measured over 206 records they were rarely filled (segregation 12%, 11% and 2% of the time; structured functional data in 16 records), and the grammar has no room for them.

Precision is preferred over recall at this stage. The prompt tells the model to record absence of information as absence rather than inferring it. `phenotype_systems` lists only systems reported as affected, so "examined and normal" and "not mentioned" are both simply absent. That is a deliberate loss: a normal renal ultrasound is real evidence, and the record cannot show it.

## Supplementary files and figures

Variant data often is not in the article body. One 44-patient cohort in the corpus reports 39 variants and names none of them in its text: they are in a figure and in supplementary tables. Reading only the body loses papers like that entirely.

Supplementary files and figure images come first from the PMC Article Datasets on AWS, NLM's own copy of every PMC article it may share for text mining: one listing request names the newest article version's files and their sizes, so a file past the size cap is never requested, and each file is then fetched on its own. On 2026-12-14 that copy held every supplementary data file of 289 of 290 Europe PMC bundles already on disk, and 13 files those bundles lacked. A paper with nothing there, or with figure images only and no data file, falls back to Europe PMC's bundle; a listing that answers with an error is recorded as that error, never as an empty listing. No publisher site is ever contacted. One request per paper to Europe PMC's `supplementaryFiles` endpoint returns a ZIP holding both the supplementary files and the figure image renditions. That endpoint builds its ZIP on demand, which makes it far more expensive to serve than a metadata call; at the host's normal rate it starts returning errors, so it has its own bucket at 0.25 requests per second. Downloads are streamed under a byte cap and a total wall-clock deadline, because some bundles send a few megabytes and then stall, which a per-read timeout cannot catch. Each bundle gets exactly one attempt per run: retrying an optional enrichment lets a few bad papers dominate a run's wall clock.

The ZIP is untrusted third-party data whose member names would otherwise be written straight to disk, so each member is checked for path escape and size before it is read. Authors often deposit their tables as a ZIP of their own; those are opened one level deep, in memory, under the same checks and caps, and only the outer archive is stored.

Members are stored outside any snapshot, keyed by PMCID, and reused by every later run. That matters more than it sounds: the endpoint succeeds for roughly one request in five, so a per-snapshot store would throw away each success and re-attempt every paper from scratch.

**Supplements are parsed deterministically**: spreadsheets, Word documents, delimited files and PDFs all render into the same `[TABLE]` plus pipe-joined-rows format the article body uses, so they look identical to the model. A PDF yielding almost no text is probably scanned; that is recorded, never guessed at, and no OCR is attempted.

Row filtering keeps this affordable. A typical gene-panel supplement holds thousands of cells across many sheets, of which a couple of rows mention COL4A1 or COL4A2; appending it whole spends thousands of input tokens to convey two useful rows. So the first few rows of every sheet are kept unconditionally, because multi-row headers are the norm, then only rows naming our genes or something variant-shaped; small sheets pass through whole, since that is cheaper than risking the filter dropping the answer. Filtering is never silent: the rendered text says how many rows were kept of how many, and the counts are recorded per sheet. A quietly truncated cohort table would make the model confidently undercount, which is a correctness failure rather than a cost one. A paper's supplements share one character budget. A file that does not fit is first cut to the rows naming COL4A1 or COL4A2, or every variant row of a sheet whose name or header names them, because the files that overflow are variant tables across hundreds of genes where nearly every row looks like a variant; a file that fits is rendered unchanged.

**Figures are transcribed to text before extraction, never passed as images to it.** Grounding matches quotes against the exact string sent to the model, and an image has no string, so a fact read straight from one could never be verified. Transcribing first keeps grounding intact and leaves the transcription on disk as an auditable artefact. The transcription itself is a structured record rather than prose, for two reasons: asked for prose, the model will *infer* which panel of a schematic belongs to which gene, which would silently misassign every variant in it, and the rendered text is what quotes are matched against, so it must not vary with the model's prose style. The figure's own caption is supplied alongside the image so the model need not guess.

Vision is gated twice. Per paper: a paper whose text already names variants gains nothing from its figures and should not have model-transcribed evidence injected into it, so transcription runs only where the text names no variant while the paper claims a cohort. Per figure within those papers: figures cited from a paragraph that discusses variants are preferred. Caption keywords alone over-select badly, because imaging captions routinely say "in a patient with a COL4A1 variant" and some publishers emit no caption title at all. On the committed fixtures these two gates together select exactly one figure from the cohort paper and none from the case report. A table published only as an image has no text for the parser to keep, so a variant-cited or variant-captioned one is offered first; and when nothing else matches, a figure whose caption prints variant nomenclature or names a pedigree is taken.

## Grounding

Every variant record carries two to five verbatim quotes. `extract/verify.py` normalises whitespace, dashes and quote marks, then string-matches each quote against the source text. Any unmatched quote flags the record, which keeps it out of the release (`extract/rows.py`). This is the main defence against fabricated detail, and it is not relaxed into fuzzy matching.

Grounding also records **which region** of the input each quote matched: author text, a parsed supplement, or a figure transcription. Provenance is therefore computed from the match rather than declared by the model, which is the only version of it worth auditing. The distinction matters because the guarantees differ. A quote matching a parsed supplement is as verifiable as one matching a body table, since the parse is deterministic. A quote matching a figure transcription proves only fidelity to the transcription, so those records are flagged, which keeps them out of the release, and go first among the unpublished records in the labels review. Each region is normalised separately, which makes matching marginally stricter at the seams: a quote spanning two regions does not ground, which is correct, since it is verbatim in neither source.

## Normalization

Papers write one variant many ways, so records are keyed before anything is grouped. `variants normalize` sends each record's coding-DNA change to Ensembl VEP on the reference transcript, NM_001845.6 for COL4A1 and NM_001846.4 for COL4A2, and keys the record on the HGVS VEP returns. The paper's own transcript is recorded, never sent: VEP serves only the current RefSeq version, so `NM_001845.5` is a 400 and an unversioned accession a 500. VEP's answer is canonical, which is the point: `c.4611_4612insG` comes back as `c.4615dup`, the same variant shifted 3′.

- **A record with only a protein change** is sent as protein HGVS on the reference protein. VEP cannot place it on the genome when several codons fit, but it does check the reference residue, so a correct residue gives a protein-level key and a wrong one a flag.
- **Bare coordinates with no build** are tested against the reference bases on GRCh38 and GRCh37: every base the paper writes as the reference allele, so an indel's anchor and deleted bases all count. Exactly one build must match; a GRCh37 position is then mapped to GRCh38, at both ends of a longer allele, which must stay the same distance apart. The flag `build-inferred-grch37` says the build was deduced, not stated, and `build-ambiguous` that the base is the same on both. Such a record gets a key only when at least three other positions in the same paper each match exactly one build, all the same one: its coordinates are then placed on that build and flagged `build-from-paper-grch37` (or `-grch38`) beside `build-ambiguous`. Otherwise it has no key.
- **A position on a RefSeq chromosome accession** (`NC_000013.11:g.…`) is read on the build the accession states (`.10` GRCh37, `.11` GRCh38), so no build is inferred for it. The same holds for a build named anywhere in the designation (`hg19`, `[GRCh38]`). A designation naming two builds, or one Ensembl does not serve (hg18), gets no query.
- **Every coordinate spelling in the corpus is a test case.** `normalize.parse_genomic` reads coordinates however a paper punctuates them, with alleles of any length. `tests/fixtures/genomic_spellings.json` holds each spelling the papers use, with its parse written by hand. A looser detector counts the designations that look like coordinates but give no query. `variants normalize` prints that count, and a test fails on any spelling the fixture lacks.
- **GRCh38 positions are written on the forward strand.** VEP answers a coding query on a minus-strand transcript, as COL4A1 is, with the coding strand's alleles; those are complemented on read (`normalize.forward_alleles`), so one substitution reached from its coding change and from its coordinates has one position. An indel in a repeat may not: the coordinate route keeps the paper's placement and the coding route VEP's 3′-shifted one, so the same key can carry two `grch38` strings. No variant in the corpus does today.
- **Structural variants** are not forced into HGVS. They have no key until they get an interval model.

ClinVar's classifications are matched to the variants table in order of precision (`clinvar.match`): a coding change on a transcript with the reference's numbering, compared in the form `normalize` compares any two spellings; else a single-base substitution at the same GRCh38 position; else, for a variant known only by its protein change, every ClinVar variation with that change, said so in `clinvar_match`. A change on a transcript with other numbering matches nothing.

Normalization doubles as a check on extraction, and its flags say where a paper and VEP disagree: `reference-mismatch` (the reference base or residue is not the one stated), `c-p-mismatch` (VEP's translation of the coding change is not the protein change the paper gives, compared for substitutions only), `transcript-other` (the paper names a transcript whose numbering is not known to match the reference, a typo included) and `vep-rejected`. A matching reference base alone is weak evidence that the right transcript was used, since a random base matches a quarter of the time; the coding-protein agreement is the stronger test. Nothing is corrected: a record VEP rejects has no key, never a guessed one. The flags are published beside the record and do not affect which records are released.

## Deduplication

The same family can be reported in several papers, and papers carry no patient identifiers. Left alone this inflates proband counts, and the error runs one direction only: toward overstating how much evidence a variant has.

The problem is bounded. The variant string is itself the join key, and Europe PMC indexes full text, so asking which papers mention a given variant returns a handful rather than a corpus. This is a per-variant question over a few papers, not corpus-wide record linkage.

Signals available without patient identifiers:

1. **Rarity sets the prior.** A private variant appearing twice probably means one family; a recurrent variant genuinely appears in independent families. Allele frequency would come from gnomAD, which is planned and not yet fetched (`docs/sources.md`).
2. **Author and centre overlap**, from the author list and first-author affiliation already stored with each paper.
3. **Explicit statements**, which the schema captures, resolved against the paper's actual reference list.
4. **Clinical fingerprint**, useful for confirmation but too fuzzy to lead.

Citation links are weak in both directions and should not be relied on as a general instrument. Measured across papers reporting the same recurrent variant, only about a fifth of later-earlier pairs cite each other, and bibliographies run to over a hundred entries, so a citation is one of dozens. Absence of a citation says almost nothing. Its one reliable use is narrow: resolving which paper an explicit prior-report claim refers to.

Two design rules follow:

- **Count probands only from primary reports.** Reviews and meta-analyses cite their sources exhaustively and are the papers most likely to recycle published patients, so they serve as pointers and contribute no counts.
- **Represent the uncertainty rather than resolving it.** Publish one row per variant per paper, which needs no dedup decision and is always correct, plus a roll-up that reports a range: fewest distinct probands assuming every possible overlap is real, most assuming all are independent, with the contributing PMIDs. The width of that range is itself the signal. Nothing merges silently, and any dedup verdict carries its reasoning.

The roll-up is built (`publish/variants.py`, whose docstring gives its counting rules) and published with the range and its residual risk stated beside it. A range leaves out every paper without a count, and says why, per cause: the review could not settle the count (`n_papers_unsettled`), or the paper does not state it (`n_papers_not_stated`). The extraction schema has no empty value for most counts, so a count a paper does not give comes back as 0; two columns read that way and are published empty, named in the evidence row's `not_stated` (`rows.not_stated`): `n_tested` whenever it is 0, and `n_families` at 0 beside a proband count that is not 0, since a proband is a family. Neither is a review finding, so neither affects a record's completeness. The signals above, rarity, author overlap and resolved prior-report claims, are not used yet; they would narrow the range, never replace it.

## Output format

Working files are JSON Lines, one object per record, carrying full provenance: model, prompt and schema versions, token usage and the grounding report.

Published tables are CSV, with JSON Lines beside each, and a `datapackage.json` descriptor that names, types and defines every column, so the table is machine-readable rather than merely parseable. About half the extracted quotes contain commas, so the CSV writer quotes; cell whitespace, newlines included, is collapsed so every row is one line.

Every row carries both a prepared one-line citation and the structured identifiers it was built from.

## Where the papers come from

One country per paper, from the first author's first affiliation as Europe PMC gives it. Only the first author: older PubMed records carry no other author's affiliation, so counting every author would weigh recent papers more. `geo.resolve` is deterministic and offline: it reads the part before any `;`, drops parentheticals (authors' initials, whose commas would cut the address short), and if that part names a country before an ", and" joining a second institution, counts that one. Institutions joined by a bare comma cannot be told from the parts of one address, so there the country written last is counted. It scans comma segments right to left and tries only each segment's trailing words against name tables, never the whole string. The tables come from ISO 3166 via `pycountry`: every country's name, common and official names, uninverted ("Republic of Korea", not ISO's "Korea, Republic of"), with and without a leading "the", and in thirteen European languages ("Deutschland", "Maroc"), a spelling two countries share being dropped; the UK's four nations and Canada's and Australia's provinces and states; the fifty US states and DC with their postal codes. A short hand list adds what ISO does not ("USA", "PR China", "Holland", "Kosovo") and a few cities, and translated names that are also a city, a person or a word (Granada, Salvador, Maurice, "Island" for Iceland) are left out. A bare two-letter code is only a US state. Georgia is the US state unless the segment before it is a Georgian city in the table (Tbilisi, Batumi, Kutaisi), so a Georgian address naming another city is counted as the US. "Republic of China" is Taiwan, but China after any spelling of "People's". "Hong Kong SAR, China" counts as Hong Kong, by what the text says.

Only the derived row is tracked (`data/curated/affiliations.jsonl`: country, the words that named it, how, and whether it resolved), keyed by PMID and `GEO_RESOLVER_VERSION`; the raw strings stay in the untracked snapshot. A paper whose metadata was filled in because the Europe PMC lookup missed is "not looked up", never "no affiliation". Strings that are truncated or name no country stay unresolved and are counted, never guessed; `papers affiliations` and `papers fetch` print asked against resolved and warn below 85%. The map uses Natural Earth 1:110m (via world-atlas 2.0.2, vendored and projected once to Equal Earth by `col4a1a2-dev worldmap`).

## Peer review of what the model derives

Three artefacts here are model-derived: triage decisions, figure transcriptions
and extraction records. Grounding already protects the last of those against
fabricated detail, but it answers only "does this sentence appear in the text",
not "does this sentence support the claim".

So `col4a1a2 challenges run` runs one call per extracted paper that tries to refute
each record, and the reviewer's own output is verified before any of it is
stored. A disputed verdict must cite the contradicting sentence verbatim, and
that sentence goes through the same grounding machinery as an evidence quote.
An ungrounded refutation is recorded as **fabricated** rather than stored as a
verdict.

Be precise about what that buys. It catches a reviewer inventing a
contradiction. It does not catch one quoting a real sentence that does not
actually refute the claim, which is the likeliest over-refutation mode for
count disputes. The number is therefore a fabrication rate and is named that.
Precision for extraction and review comes only from a person's labels (below);
the release states how many of its records a person has checked and claims no
accuracy beyond that.

Two deliberate omissions. The reviewer is not asked how confident it is, since
a self-report about a judgement is worth less than the grounded quote beside it.
And it never runs as a second turn of the extraction conversation, which would
let the paper text be read from cache and cut input cost by nearly half, because
the model would then be reviewing its own prior output. A fresh conversation
presenting the records as another analyst's work is far likelier to refute.

`missed_variants` is the most valuable thing it produces, because grounding
those strings makes extraction *recall* computable: a variant designation
present verbatim in the text with no record is a real miss, and one absent from
the text is an invention. It is also why papers that yielded no records are
reviewed rather than skipped. One caveat: in a paper with a genome-wide
association section, most "missed" variants are common SNPs that should not be
records at all, so the count needs a relevance filter before it can be read as
recall.

The review prompt and its version (`CHALLENGE_PROMPT_VERSION`) are in `extract/challenge.py`.

The release holds two grades of record (`extract.rows.completeness`), both in the default release and marked in the `completeness` column.

A record is **complete** when the review upheld it, every quote grounded, and nothing flags it: not resting only on a figure transcription, not a duplicate, not read from a title alone, and not rejected by a person who read the paper (`extract.rows.is_complete`).

A record is **partial** when the review found nothing wrong with it but could not settle every field. **Only something incorrect holds a record back, never an abstention.** The reviewer lists the fields the text contradicts apart from the ones it merely does not settle (`fields_contradicted`, `fields_unsettled`, review prompt c5):

- A contradiction, with a quote that is in the text, holds the record back. So does one whose quote is not in the text, since that review cannot be believed, and a verdict that disagrees with its own two lists. `n_tested`, `n_families` and a poor quote never contradict a record on their own.
- "Not a carrier finding" holds it back: the paper cites the variant from elsewhere, or never says that anyone of its own carries it, as when it is only listed as input to a statistical test.
- An unsettled count, inheritance, origin or zygosity is published empty, never 0, and named in `unsettled`. The variants table leaves it out of its ranges and says so.
- An unsettled gene, variant or evidence quote (`rows.identity_unsettled`) is published as extracted, with a mark. Many such papers never name the variant ("a novel COL4A1 mutation"). The record stays out of the variants table and is not compared with ClinVar.
- A field the extractor left empty is never a fault.

**Empty and 0 are different things everywhere.** The extraction schema has one way to abstain, an empty field, and it means that the paper does not say (`extract/schema.py`). `not_stated` names the counts left empty that way, and `unsettled` the ones the review emptied. Rows from prompt v1 used 0 for some of this; `schema.upgrade` reads them in the current shape, and a record's key is always computed from the row as stored.

Nothing the reviewer says is applied to `extractions.jsonl`, which is never rewritten. A person's check
is the labels, below.

## Deterministic checks

`extract/derive.py` holds what can be computed rather than asked for, and the
module is honest about its yield. The consistency checks -- inheritance sums,
families against probands and tested, carriers against probands, phenotype
vocabulary, a prior-report flag without a reason, a copy-number gain typed as a
deletion -- rarely fire (a handful of findings over the whole corpus; `docs/measurements.md`). Deriving `variant_type` from nomenclature is *worse* than the model
where no protein change is printed, so it is a cross-check on the unambiguous
subset and the model's value is still what gets published; predicate order
matters, because a glycine-first rule would misclassify records where
`p.(Gly423Trpfs*19)` is a frameshift and `p.(Gly2=)` is synonymous.

One check guards the costliest counting error. `n_families <= n_probands` holds
for a population biobank's carriers recorded as as many distinct families, so a
separate check flags families equal to probands at implausible magnitude, and
`many_families_from_a_cohort` flags a large family count out of a screen of
thousands. The extraction prompt's rule (families are left empty for screened carriers) keeps
both quiet on the current corpus.

## The labels

A person's verdicts, made on a private review page and imported by `col4a1a2-dev labels` into `data/curated/labels/`; the workflow is in [review](review.md). The design follows from the corpus: about two thirds of the extracted papers hold no record and a few hold dozens, so a random sample of papers would put few published records in front of a person, clustered by paper. So precision and recall come from two queues with different units.

**Precision, by record.** Every published record, in an order shuffled with a recorded seed, then the unpublished ones, with figure-sourced records first. The published queue is a census once finished, and a simple random sample of the published table at any point before that. `labels score` reports the proportion with every field right, with a Wilson 95% interval, and the papers the reviewed records come from. Records from one paper are not independent, so read the interval as optimistic when a few papers dominate. The unpublished records are scored separately. They show what holding records back removes and are never pooled with the published ones.

**Truth first, errors derived.** The review page shows each record's designation and Claude's quotes, each with its paragraph of context, but not Claude's counts, inheritance or phenotypes, and the person enters what the paper says ([review](review.md#what-the-person-enters) lists the questions). `score` compares the answers with the record field by field. Errors are never entered by hand, because a person checking Claude's answer tends to agree with it, and because "wrong counts" and "wrong variant" are not exclusive. `unresolvable` records leave the denominator and are counted beside it.

**Recall, by paper.** About twenty papers, each read as Claude read it: the full text where it is open, the abstract otherwise. Thirteen are drawn from papers with records, leaving out the largest so one paper cannot dominate, and seven from extracted papers with none. The person lists every variant the paper names in its own patients, blind to Claude's list, and the import matches each entry to a record or keeps it as a miss (`normalize.designation_keys`, gene-aware). `score` computes found / (found + missed) in distinct variants, so two records of one variant are one variant found. A paper counts once it is marked complete. The figure is recall within the text Claude was given, a full text or an abstract, excluding supplements, which the reader does not read. What that text leaves out, and papers kept but never extracted, are outside it; the ledger counts them.

Candidate strings come from `patterns.HGVS_LIKE` and from the challenge's `missed_variants` that occur in the text. They were offered on the page at first and are hidden since 2026-12-08, because they point at Claude's answer. The import still records whether each miss is among them, and `score` splits misses into those inside a candidate and those outside.

**Verdicts are tied to the record as reviewed.** A record label carries the record's key, its text hash, its prompt version, and a digest of the judged fields. That digest is needed because `record_key` does not cover `phenotype_systems`. Re-extracting a paper re-keys its records, since a key also hashes the quotes and the notes. A verdict then follows its record if the text is the same, exactly one new record is the same variant of the same gene, and every field the person was asked about has the same answer (`labels.successors`). Otherwise it stops counting (`labels.current_verdicts`), `check` warns, and nothing is deleted. A quote's context comes from grounding's own match, mapped back to raw characters (`verify.locate`). A miss is located the same way, as code-point offsets in the paper's text; a miss that does not occur there refuses the import. Nothing is placed by guessing.
