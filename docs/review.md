# Reviewing: the labels

A person's reading of Claude's records, done on a private review page and turned into schema-checked rows in `data/curated/labels/`. It is what lets a release state how many records a person has read, and later a measured precision and recall. The design and its reasons are in [methods](methods.md#the-labels).

## The flow

1. **Draw the sample, once.** The seed is recorded, and `labels sample` refuses to draw again, because a sample redrawn after seeing results is a choice. Commit it straight away; `check` refuses any later edit to it.

   ```
   uv run col4a1a2-dev labels sample --seed <a number you pick now>
   git add data/curated/labels/sample.json && git commit -m "chore(labels): draw the review sample"
   ```

2. **Write the page's data.**

   ```
   uv run col4a1a2-dev labels export          # data/review/labels-page.json
   ```

   It holds every queued record that is still current, in the sample's order (the published records, then the unpublished), and every recall paper. For each record it gives the citation, links to PubMed and PMC, the gene and variant as Claude recorded them, and each evidence quote with the paragraph around it, at most about 1,200 characters. Claude's counts, inheritance and phenotypes are never in it. For each recall paper it gives the citation, the links and what Claude read (the abstract, or the full text), and nothing else: the paper is read blind, so its records are left off the Records tab too (their queue positions are kept, so labels already given still line up).

3. **Publish the page and label there.** `src/col4a1a2/dev/review_page.html` is published as a private claude.ai artifact, with `data/review/labels-page.json` beside it as `labels-page.json`, declaring the `db` and `downloads` capabilities. The person labels on it: each label is saved as a document in the page's own store (`record_labels/<record_key>`, `paper_labels/<pmid>`), and the page can also download every label as one labels file. Labels saved in the browser while the store was unreachable are written to it when it answers, unless it holds a newer version. The page in use is https://claude.ai/artifact/J36cschb86kFH4fVH1aX6g; republishing it to that link keeps the labels already saved. The data holds evidence quotes with short surrounding context, never whole articles, and the page stays private: it is not shared beyond the people doing the review. `data/review/` is gitignored for the same reason.

4. **Bring the labels back.** Read the page's two collections back (Claude's `ArtifactData` list) or download the file from the page, assemble `{"records": [...], "papers": [...]}`, and `labels import` takes it:

   ```
   uv run col4a1a2-dev labels import <labels file>
   uv run col4a1a2 check
   git add data/curated/labels && git commit -m "chore(labels): <n> records reviewed"
   ```

5. **Score.**

   ```
   uv run col4a1a2-dev labels score           # --json lists every disagreement
   ```

## What the person enters

**Records** (precision). Decide the judgment first:

- **`ok`**: a real carrier record. Then enter what the *paper* says, by this database's definitions: probands, families, confirmed de novo, inherited, and whether the paper says the patients were reported before. Affected relatives count once as a proband, `n_families` is left to "Abstain" for carriers found by screening, unless the paper studied their families (0 on labels given before prompt v2), and de novo means both parents were tested.
- **`not_a_carrier_record`** or **`duplicate`**: there is nothing for the counts to describe, so they are neither required nor kept. Either judgment holds the record out of the release (`rows.PERSON_REJECTS`).
- **`unresolvable`** (shown as "Abstain on this record"): the person can't judge the record at all, so the counts are left out too. The record stays as the machine review left it and is not counted as read.

In every case, say whether the gene and variant are right; when they are not, give the right designation in `hgvs_fix`. `score` then works out where Claude differs.

**How much to label.** The published queue is in random order, so any prefix is a fair sample: about 60 records puts precision within roughly ±9 points, 100 within about ±7. The held-back records after it are optional. With one patient (or while the count is still blank), the page asks whether the paper tested the parents (neither carries it / a parent carries it / no or not said) and, only if not, whether the paper is a case report about this one patient or tested or examined any other relative (the 2026-12-03 ruling: a single-patient report is 1 family, a screened carrier with no relative studied is 0); de novo confirmed, inherited and `n_families` are derived from those two answers, so no fact is asked twice. With any other count, or an abstention on it, it asks the three counts. Organ systems are no longer asked or scored (since 2026-12-05): the quotes are chosen to support the variant and the counts, so the symptoms are mostly not on the page, and the vocabulary is specialist. Labels given earlier keep their answers.

**Abstaining on one question.** Each question also offers *Abstain*: the person read it and can't decide. That is not the same as a paper that is silent, which still has a rule-given answer (0, or no inheritance stated). An abstained question is stored as null and listed in `abstained`, and `score` leaves it out instead of scoring a guess: per-field accuracy counts only answered fields and reports the abstentions beside them, and the every-field-right rate covers only records with no abstention, stating how many it left out. Abstentions fall on the harder records, so leaving them out flatters the rates a little; the counts are printed so that stays visible, and a question with many abstentions is one the page needs to explain better.

**Papers** (recall). Read what Claude read, which the page states (the abstract only when there is no open-access full text, otherwise the article with its tables; supplementary files are out of scope since 2026-12-08), and list every COL4A1 or COL4A2 variant in the paper's own patients or carriers, once each; variants the paper cites from other papers are not records and not misses. Claude's list and the candidate strings are hidden, so they cannot anchor the search. `labels import` matches each entry to the paper's records with `normalize.designation_keys` (one- or three-letter protein changes with or without `p.`, a coding change with or without `c.`, `c.X (p.Y)`, spacing, full-width characters, bracketed transcripts and intron numbers, range dashes) and the coding and protein change Ensembl returned for each record. Every key carries its gene: an entry names one, or takes the gene of the paper's records, or, in a paper with records in both genes, whichever gene's records it matches; an entry that matches records in both must name its gene. Forms that name no change (`p.?`, `p.=`, `p.Met1?`) never match, and nor does a bare change whose letters could be bases (`G1580A`). An entry matching no record is a miss and must occur in the text as written. What the person typed for each matched entry is kept (`found_as_written`), so the matching can be redone when it improves. Recall is measured against the person's own list, in distinct variants on both sides: variants found ÷ (found + missed), and a paper counts once it is marked complete, without waiting for its records' labels. `score` lists the misses for checking, and reports how many of Claude's records the person found unaided, leaving out records named only in a supplement.

## The labels file

```json
{"records": [{"record_key": "...", "judgment": "ok", "variant_ok": true, "hgvs_fix": "", "n_probands": 1, "n_families": 1,
              "inh_de_novo_confirmed": 0, "inh_inherited": 0,
              "same_family_as_prior_report": false, "note": "", "annotated_at": "<ISO 8601, with a zone>"}],
 "papers": [{"pmid": "...", "complete": true, "note": "", "found": ["c.1234G>A"], "annotated_at": "<ISO 8601, with a zone>"}]}
```

The import fills in each record's text hash, prompt version and a digest of its judged fields from the current record, so a label counts only while the record it describes is unchanged. Each miss is located in the paper's text, and its offsets, region and whether it was among the candidate strings or reported by the challenge are recorded. A paper's row is written after its misses. A file saved by the first version of the page, with `misses` in place of `found`, downloads converted.

The import checks every entry before writing anything. It refuses the whole file and says why for:

- a record not in the sample, or no longer current (re-extracted since the page was made);
- an `ok` record without its counts or prior-report answer;
- a variant marked wrong with no `hgvs_fix`;
- a note over 200 characters, or an unknown field;
- a miss that does not occur in the paper's text, which is never guessed at;
- an entry with no gene that matches records in both genes;
- an entry that appears twice;
- a label older than one already imported.

Importing the same file twice adds nothing. Change a label on the page and import again, and the newer one is appended and wins.
