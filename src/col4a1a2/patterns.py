"""Regexes that classify text, defined once.

These are classifiers, versioned with the code that uses them and deliberately
not config: they are immune to TOML string-literal hazards here, and a change
to one is a change in behaviour that belongs in a commit. The fetch command
and the dev triage tool share these definitions, so the tool that measures the
deployed keyword rule scores exactly that rule.

Four of them change the assembled paper text when edited (`HGVS_LIKE` and
`GENE_IN_CELL`, through supplement row filtering and the figure gate, and
`VARIANT_CAPTION` and `PEDIGREE`, through figure selection), and so change the
resume key: an edit re-extracts every affected paper at full price. The
`SNIPPET_*` pair changes which rejected papers triage keeps.
"""

from __future__ import annotations

import re

# A gene symbol as a word, for titles and abstracts.
GENE_RE = re.compile(r"\bCOL4A[12]\b", re.IGNORECASE)

# A gene symbol anywhere in a table cell, word boundary or not. Deliberately
# looser than GENE_RE and kept that way: supplement row filtering uses it, so
# tightening it would change which rows reach the prompt.
GENE_IN_CELL = re.compile(r"COL4A[12]", re.IGNORECASE)

# Anything that looks like HGVS. Used by the figure cost gate and by supplement
# row filtering.
HGVS_LIKE = re.compile(r"\bc\.\d+|\bp\.\(?[A-Z][a-z]{2}\d+|\bp\.\(?[A-Z]\d+|\b[A-Z][a-z]{2}\d+[A-Z][a-z]{2}\b")

# Clinical vocabulary for the keyword triage rule, the fallback when the model
# gate is unavailable.
CLINICAL_RE = re.compile(
    r"variant|mutation|pathogenic|de novo|heterozygous|c\.\d|p\.\(?[A-Z][a-z]{2}\d|Gould|HANAC|porencephal|"
    r"schizencephal|h(a)?emorrhag|small[- ]vessel|leukoencephalopath|PADMAL|cataract|anterior segment|"
    r"Axenfeld|tortuosity|hematuria|haematuria|nephropath|cramps|myopath|cerebral palsy|stroke|proband|famil",
    re.IGNORECASE)

# A variant written as bare genomic coordinates on chromosome 13 with no
# build, e.g. "13: 110804862: C: T" or "chr13:110804862 C>T". `variants normalize`
# infers the build from the reference base.
GENOMIC_AS_WRITTEN = re.compile(r"^(?:chr)?(13)[\s:]+(\d[\d,]*)[\s:]+([ACGT])[\s:>/]+([ACGT])$", re.IGNORECASE)

# A RefSeq or Ensembl accession with an optional version, as papers state them.
ACCESSION = re.compile(r"(N[MPRC]_\d+|ENS[TP]\d+)(?:\.(\d+))?")

# VEP's 400 for protein input. A correct reference residue still cannot be
# placed on the genome when several codons fit, which VEP reports as not
# unique; a wrong residue gets a translation mismatch. Measured on release 116.
VEP_PROTEIN_NOT_UNIQUE = re.compile(r"Could not uniquely determine nucleotide change")
VEP_REFERENCE_MISMATCH = re.compile(r"does not match (?:reference allele|input sequence)")


# PubTator search snippets (`text_hl`): a sentence of full text in which
# PubTator marks a gene or variant as `@GENE_<id>` or `@VARIANT_tmVar:...`,
# then the mention between `@@@` markers. Only search hits carry one, which is
# the one window into the full text of a paper triage rejected on its abstract.
# The mention is the sentence's own word (group 1). `snippet_carrier` keeps it
# for the exclusions: stripped with its tags, "COL4A3", "rs123" or "mice" would
# be hidden from `SNIPPET_ELSEWHERE` exactly when PubTator had recognized it.
SNIPPET_MENTION = re.compile(r"@@@(.*?)@@@")
SNIPPET_ANNOTATION = re.compile(r"@\S+")
SNIPPET_TMVAR = re.compile(r"@VARIANT_tmVar:(\S+)")
# A sentence about people: who carries the variant.
# Each word starts at a word boundary ("showcases" is not "cases") and may run
# on ("children", "harbouring").
SNIPPET_CARRIER = re.compile(
    r"\b(?:patients?|probands?|famil(y|ies)|carriers?|carrying|carried|de novo|heterozygous|(likely )?pathogenic|"
    r"novel|harbou?r|individuals?|cases?|sibling|child|fetus|fetal)", re.IGNORECASE)
# A sentence about something else: expression, association, animals, tumours,
# or the Alport genes. "Expressivity" is a word of carrier sentences, so it is
# let through. Measured over 1,640 cached snippets (2026-12-08): that changes
# no paper, while also admitting "familial" or a bare "transcript" would flag
# three background sentences and a proteomics table, and no carrier.
SNIPPET_ELSEWHERE = re.compile(
    r"express(?!ivity)|GWAS|genome-wide association|polymorphism|\bSNPs?\b|\brs\d|mice|mouse|murine|"
    r"zebrafish|\brats?\b|cell line|tumou?r|cancer|carcinoma|methylat|differentially|hub gene|"
    r"transcript|Mendelian random|COL4A[345]",
    re.IGNORECASE)

# Figure captions that make a figure worth transcribing: one about variants,
# and one showing a pedigree. They change which figures are transcribed, and
# so the assembled text and the resume key.
VARIANT_CAPTION = re.compile(r"\b(variants?|mutations?|genotypes?|HGVS|pathogenic)\b", re.IGNORECASE)
PEDIGREE = re.compile(r"\bpedigrees?\b", re.IGNORECASE)

