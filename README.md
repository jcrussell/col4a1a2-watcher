# col4a1a2

A literature watcher for the collagen IV genes **COL4A1** and **COL4A2** (Gould syndrome, HANAC, PADMAL and related phenotypes).

It finds papers, triages them on title and abstract, has Claude read each kept paper and extract per-variant carrier evidence into a structured record, verifies every quote against the source text, has a second call try to refute each record, and queues what needs a human. The goal is an open evidence table: nobody publishes an open, per-variant account of **published COL4A1/COL4A2 carriers**, with proband and family counts, de novo status, organ-system phenotypes and functional work, each fact tied to a PMID and a verbatim quote.

**Status.** Fetch, triage, extraction, grounding, adversarial review and the review queue run over the whole open-access corpus, and `release build` builds the evidence and literature tables and a static site from tracked files (CI deploys them). A person has labeled 50 records and read 14 recall papers blind (`docs/validation.md`); that is not yet enough to state an accuracy figure, and the monthly report does not exist yet. See `docs/roadmap.md`.

## Setup

```bash
uv sync
export ANTHROPIC_API_KEY=...      # needed by extractions run, challenges run and the triage gate
git config core.hooksPath .githooks   # runs `col4a1a2 check` and the tests before each commit
```

## Commands

```bash
# Search Europe PMC and PubTator, triage on abstracts, download kept full texts
uv run col4a1a2 papers fetch --date-from 2026-04-01 --date-to 2026-10-29 --oa-only

# Inspect a snapshot: triage flags and keep/skip per paper
uv run col4a1a2 papers list --snapshot data/raw/2026-10-31

# Count input tokens per paper without extracting
uv run col4a1a2 extractions run --snapshot data/raw/2026-10-31 --count-only

# Extract (skips papers already done at the current prompt version, model and text)
uv run col4a1a2 extractions run --snapshot data/raw/2026-10-31 --budget-usd 20

# Adversarially review the extracted records, then hand a person the review page's data (docs/review.md)
uv run col4a1a2 challenges run --snapshot data/raw/2026-10-31
uv run col4a1a2-dev labels export

# Print records
uv run col4a1a2 extractions show --snapshot data/raw/2026-10-31

# Build the release (confident records) into _site/; pushing a v* tag deploys it
uv run col4a1a2 release build

# The database as tables; the denominator; tracked data integrity
uv run col4a1a2 status
uv run col4a1a2 ledger
uv run col4a1a2 check
```

Add `--no-llm-triage` to fetch without an API key, using the keyword fallback.

```bash
uv run pytest                                              # offline, no key needed
uv run col4a1a2-dev --help     # labels, subagents, survey, triage, probe, citations, schemas, fixtures
```

## Documentation

| Page | Contents |
|---|---|
| `AGENTS.md` | Working agreements, hard constraints, and decisions already made with their reasons |
| `docs/architecture.md` | Pipeline stages, modules, data lifecycle |
| `docs/methods.md` | How a paper becomes records: search, triage, extraction, grounding, review, deduplication, output format |
| `docs/codebook.md` | Every extraction field and how to spot-check it |
| `docs/sources.md` | Data sources, rate limits, licences, and what is deliberately unused |
| `docs/measurements.md` | Measured numbers behind the design choices, with dates |
| `docs/validation.md` | Every check of the extraction and review against something other than themselves, and what it decided |
| `docs/review.md` | How a person labels records and reads recall papers on the review page |
| `docs/roadmap.md` | Status, milestones, known gaps |
| `docs/references.md` | Background reading |

## Data and licences

- Full texts and supplementary files come from Europe PMC and PubMed Central open-access articles, are stored locally only, and are never redistributed. Test fixtures are limited to CC BY articles and supplement files we generate ourselves, attributed in `tests/fixtures/README.md`.
- Extracted records carry a PMID, a prepared citation and short verbatim quotes.
- The evidence and literature tables, and the tracked model output under `data/curated/`, are released CC BY 4.0, except the verbatim quotes they carry (`evidence_quotes`, `reported_classification`, and the quotes inside tracked extraction and review rows). Those are short excerpts from the cited papers, kept so every fact can be checked against its source; they stay under the original article's copyright and licence, and CC BY does not cover them. The code is BSD-3-Clause (`LICENSE`).
- Every non-Anthropic request goes through one rate-limited, cached, serial client (`src/col4a1a2/http.py`).

**Research use only.** Records are machine-extracted and spot-checked at a stated rate. Nothing here is clinical advice.
