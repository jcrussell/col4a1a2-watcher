# Data sources, rates and licences

Every host below is reached through `src/col4a1a2/http.py`. Rates are configured in `config/col4a1a2.toml`; anything not listed defaults to one request per second.

This page is the analysis. The public wording, on the site's Sources page, in the datapackage's `sources` and in the release's `README.txt`, comes from one list in `src/col4a1a2/publish/sources.py`, and a test fails if a rate-limited host or a host a source module requests has no entry there.

## In use

| Source | What we take | Rate | Terms |
|---|---|---|---|
| Europe PMC REST | Search results, abstracts, author lists and affiliations, open-access full text as JATS XML, reference lists, the full-text links it lists per paper (counted, never followed), metadata by PMID (`EXT_ID`, never `PMID` -- there is no such field) | 2/s | Metadata is open. Article licences vary per paper and are stated in the XML. |
| Europe PMC `supplementaryFiles` | One ZIP per paper holding supplementary files and figure image renditions, for a paper PMC on AWS has nothing for | 0.25/s | Same article licences. The ZIP is built per request, so it gets its own much slower bucket; at 2/s it returns errors. Members stay in the untracked bundle store and are never redistributed. |
| PMC Article Datasets on AWS (`pmc-oa-opendata.s3.amazonaws.com`) | Supplementary files and figure images, one file at a time, ahead of Europe PMC's bundle: one ListObjectsV2 request names the newest article version's files and their sizes, so a file past the size cap is never requested. Not the article text | 2/s | NLM's terms (README.txt, read 2026-12-14): acknowledge NLM as the source; do not imply NLM endorsement or use the PMC marks; redistribute only data licensed for it. We redistribute nothing from it: files stay in the untracked bundle store. Articles keep their own copyright statements. |
| PubTator 3 (NCBI) | Entity-aware search, BioC annotations, variant mentions linked to a gene | 2/s | Public NCBI resource. |
| NCBI E-utilities | Full-text fallback; the body scan's batched `efetch` of rejected open-access papers' full text (each article then cached under its single-article request, so a promoted paper's text is NCBI's); the PubMed IDs that single-gene COL4A1 and COL4A2 ClinVar records cite (`esearch` then `elink` `clinvar_pubmed`), as a discovery source | 2/s | Public. Requests carry a contact address, as NCBI asks. Only PMIDs are kept from these searches. |
| ClinVar bulk file (`ftp.ncbi.nlm.nih.gov/pub/clinvar/tab_delimited/variant_summary.txt.gz`) | ClinVar's classification, review status and identifiers for every GRCh38 COL4A1 and COL4A2 variation, for `clinvar fetch`: one HEAD and one download per release fetched (about 450 MB, kept untracked under `data/clinvar/<release>/`), never per-variant queries. NCBI regenerates the file weekly, usually on Mondays, and archives a copy monthly; each run downloads at most the current file, so run it monthly rather than on every fetch. The rows for our genes are tracked in `data/curated/clinvar.jsonl`, appended only when a variation changes, and the variants table shows ClinVar's classification beside the literature | 1/s | NCBI databases are in the public domain. ClinVar states that its data are not intended for direct diagnostic use or medical decision-making without review by a genetics professional. We publish ClinVar's words as ClinVar's, with the release date, and derive no classification from them. |
| Ensembl REST (`rest.ensembl.org`) | VEP consequences on the reference transcripts (coordinates, HGVS, consequence terms only), forward-strand reference bases on GRCh37 and GRCh38, and GRCh37-to-GRCh38 mapping, for `variants normalize` | 5/s; Ensembl allows 55,000/hour (15/s average) and answers 429 with `Retry-After` | "Ensembl imposes no restrictions on access to, or use of, the data provided" (disclaimer, checked 2026-11-01); some bundled data carries third-party terms. Every VEP plugin is off by default and none is requested, which keeps out AlphaMissense, REVEL, SpliceAI and ClinPred. Co-located variants and SIFT/PolyPhen in default responses stay in the HTTP cache and are never tracked. Ensembl asks to be cited. |
| Pfam (through Ensembl) | The protein domains drawn along each gene: residue numbers from Ensembl release 116's Pfam annotation, hard-coded in `publish/variants.py`; no request is made | n/a | Credited on the Sources page. Pfam's own license is **not yet verified**: on 2026-12-15 InterPro's license page served only a script shell to a plain fetch, so no statement was read. Ensembl's own row notes that some bundled data carries third-party terms, so Ensembl's terms do not cover it either; check Pfam's before claiming more. |
| Natural Earth via world-atlas 2.0.2 | The world map on the Pipeline page, vendored once in `vendor/world-atlas/` and projected by `col4a1a2-dev worldmap` | n/a | Natural Earth: public domain, per its terms of use as recorded in `vendor/world-atlas/LICENSE`. world-atlas: ISC, whose notice must appear in copies of its files; `vendor/world-atlas/LICENSE` keeps it beside the vendored file. The site draws a projection of the public-domain geometry and credits both in the map's caption and on the Sources page. |
| Anthropic API | Triage on title and abstract, figure transcription, extraction on full text, adversarial review | n/a | Outputs belong to the account holder. |

## Planned

| Source | What for | Rate |
|---|---|---|
| gnomAD GraphQL | Allele frequency, which sets the prior for whether two reports of a variant are the same family | 0.15/s |

## Deliberately not used

- **AlphaGenome and the AlphaGenome Atlas.** Its terms forbid using outputs to train other machine-learning models and bar clinical decision-making. The regulatory site most relevant to one disease mechanism in these genes is not modelled. Nothing in scope needs it.
- **AlphaMissense.** Licensed CC BY-NC-SA 4.0, which would constrain redistribution of anything derived from it, and the current scope makes no use of a missense pathogenicity score.
- **LOVD.** The shared LOVD instance holds 553 COL4A1 and 360 COL4A2 variant records, and its terms foreclose using them: the variant list view states that "Screenscraping/webscraping (interacting with LOVD using scripts to download data) is strictly prohibited", and the database notice states that contents are the submitters' and curators' intellectual property, that "When no license is listed, no permissions are granted", and that unauthorised "use, copying, storage, or distribution" infringes copyright, citing Directive 96/9/EC on the legal protection of databases. Their robots.txt separately disallows `ClaudeBot` and `Claude-SearchBot` from `/shared/individuals`, which is where patient-level data lives. There is a sanctioned read API, but it grants no licence to store or redistribute what it returns, and the records carry no citations and no classifications anyway (`effect_concluded` is `notClassified` for every record in both genes), so there is little to gain. The only legitimate route is written permission from the curators. Nothing from it is fetched, cached or derived.
- **Repository and publisher PDFs found through Unpaywall.** Europe PMC's link lists name an open copy outside Europe PMC and PubMed Central for 35 of the 332 papers read from an abstract or title alone, 6 of which have records (measured 2026-12-12, `docs/measurements.md`). Reading them would add a host per repository, each with its own terms, 27 of the 35 copies state no license, and a PDF has no structure for the parser to keep tables and captions apart. Too little to gain for a new source class. The link lists themselves are Europe PMC metadata and are read by `col4a1a2-dev opencopies`; no link is followed.
- Hosts unreachable from the development sandbox and not needed: Zenodo, HuggingFace, DECIPHER, MGI, UCSC downloads, AlphaFold, RCSB, GTEx.

## Parsing dependencies

All permissively licensed and compatible with the project's BSD-3-Clause: `openpyxl` (MIT) for spreadsheets, `python-docx` (MIT) for Word, `pdfplumber` (MIT) for PDFs. PyMuPDF was rejected: it is AGPL-3.0 and would conflict. `pdfplumber` brings Pillow and pypdfium2, which means a scanned PDF could later be rendered to an image and read with vision without adding anything new.

Country names come from `pycountry` (LGPL-2.1-only), which packages Debian's iso-codes: ISO 3166-1 countries, ISO 3166-2 subdivisions, and their names translated into other languages. It is imported unmodified as an ordinary dependency and never vendored or redistributed, which the LGPL permits alongside BSD-3-Clause code.

## Licensing of our own output

- **Full texts and supplementary files are stored locally and never redistributed.** This is why `data/raw/`, `data/cache/` and `data/responses/` (raw model output, whose thinking can paraphrase article text) are untracked, and why test fixtures are limited to papers under a licence that permits redistribution, with attribution recorded in `tests/fixtures/README.md`. Supplement bytes carry the article's licence, vary per paper, and can hold third-party or identifiable material, so they never become a test fixture; the supplement fixtures are synthetic, generated by `col4a1a2-dev fixtures`.
- **Extracted records** carry a PMID, a prepared citation and short verbatim quotes. Attribution per row is both a licence obligation and the thing that makes the table checkable.
- **First-author countries.** `affiliations.jsonl` and `geography.json` carry a country per paper derived from Europe PMC's open metadata, with the few words that named it; never the affiliation string, which stays in the untracked snapshot. Natural Earth's geometry is public domain and world-atlas's ISC licence travels with the vendored file (`vendor/world-atlas/LICENSE`, and beside the projected paths in `src/col4a1a2/publish/geo/LICENSE`).

- **The evidence, variants and literature tables, and the tracked model output under `data/curated/`**, are released CC BY 4.0 for our own fields; the repository distributes the latter itself. The excerpt columns (`publish.EXCERPT_COLUMNS`: `evidence_quotes`, `reported_classification`) are excluded, as are the quotes inside tracked extraction and review rows: a quote stays under its article's copyright and licence, which we cannot relicense, so every output says so in its own text (`publish.licence_notice`). Titles and journal names are bibliographic metadata. Annotations obtained from other services are not redistributed with it; only identifiers and coordinates.
- **Code** is BSD-3-Clause (`LICENSE`).

What a data user reads about the licence and the research-use notice is generated with the release (`publish.licence_notice`, `Release.notice`) and printed on every page and beside every file; it is not restated here.

## Background reading

PDFs are not tracked, because at least one is not redistributable; fetch them from the DOIs.

- Cheng J, Novati G, Pan J, et al. **Accurate proteome-wide missense variant effect prediction with AlphaMissense.** Science, 2023. doi:[10.1126/science.adg7492](https://doi.org/10.1126/science.adg7492), for how a proteome-wide missense predictor is calibrated and reported. Not used, as above.
- The **AlphaGenome Atlas** preprint, for its regulatory-variant scoring approach. Not used, as above.
- Gould syndrome and the COL4A1/COL4A2 phenotype spectrum: cerebrovascular disease, HANAC, PADMAL, ocular anterior segment dysgenesis, and the wide intrafamilial variability that makes severity prediction unsupportable. Entry point: GeneReviews on COL4A1/COL4A2-related disorders.
- ClinGen Sequence Variant Interpretation working group recommendations on calibrating computational and segregation evidence, the framework any downstream use of the evidence table should follow.
- HGVS nomenclature, for variant naming in the extraction schema.
