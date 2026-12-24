# col4a1a2

A literature watcher for the collagen IV genes **COL4A1** and **COL4A2** (Gould syndrome, HANAC, PADMAL and related phenotypes).

It finds papers, triages them on title and abstract, has Claude read each kept paper and extract per-variant carrier evidence into a structured record, verifies every quote against the source text, has a second call try to refute each record, and queues what needs a human. The goal is an open evidence table: nobody publishes an open, per-variant account of **published COL4A1/COL4A2 carriers**, with proband and family counts, de novo status, organ-system phenotypes and functional work, each fact tied to a PMID and a verbatim quote.

**Status.** The whole open-access corpus runs end to end and CI publishes the site from a tag; no accuracy figure is stated yet. See `docs/roadmap.md`.

## Setup

```bash
uv sync
export ANTHROPIC_API_KEY=...      # needed by extractions run, challenges run, and papers fetch for triage and figures
git config core.hooksPath .githooks   # runs `col4a1a2 check` and the tests before each commit
```

## Running it

A first look costs nothing and needs no key:

```bash
uv run pytest                      # offline
uv run col4a1a2 check              # every tracked file valid
uv run col4a1a2 status             # the database as tables: papers by stage, records, verdicts
uv run col4a1a2 release build      # then open _site/index.html: the site data users read
```

A run goes `papers fetch` (find, triage, download), `extractions run` and `challenges run`, `variants normalize`, `clinvar fetch` (ClinVar's bulk files, about 1.1 GB; run it monthly), `papers retractions` (asks Europe PMC which extracted papers are retracted; a few requests, run it before every release), `papers licenses` (the same, for each article's license), then `release build`. `extractions run` and `challenges run` send their backlog through the Batches API at half price and are safe to kill and re-run (`papers fetch` calls Claude one request at a time, for triage and figure transcription); `--budget-usd` caps one run, `extractions run --count-only` counts a snapshot's input tokens per paper (it needs a key), and `col4a1a2 spend` totals what has been spent. For scale, extraction has measured at about 8 cents a paper synchronously, half that through batches, and one full review of the corpus cost $14.59 (`docs/measurements.md`). Every verb and flag is in `uv run col4a1a2 --help`; tools that measure the pipeline rather than run it are in `uv run col4a1a2-dev --help`.

## Documentation

Start with `AGENTS.md`, the working rules and the decisions already made, then `docs/`. For what the published data means and its caveats, read the site, which is built with it.

## Data and licences

Our data are CC BY 4.0 except the verbatim quotes, which stay under their articles' copyright; the code is BSD-3-Clause. The release never redistributes a full text; the test fixtures include two whole articles, under CC BY. Details and every upstream source's terms: `docs/sources.md`.

**Research use only.** Records are machine-extracted; every release states how many a person has read against their papers, and accuracy has not been measured. Nothing here is clinical advice.
