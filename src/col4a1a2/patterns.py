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

# A gene symbol however it is spaced or marked up. Only to doubt that a paper names neither gene.
GENE_ANY_SPACING = re.compile(r"COL\s*4\s*A\s*[12](?!\d)", re.IGNORECASE)

# Anything that looks like HGVS. Used by the figure cost gate and by supplement
# row filtering.
HGVS_LIKE = re.compile(r"\bc\.\d+|\bp\.\(?[A-Z][a-z]{2}\d+|\bp\.\(?[A-Z]\d+|\b[A-Z][a-z]{2}\d+[A-Z][a-z]{2}\b")

# A specific variant designation as it appears in a body sentence or table row:
# coding changes with a base or an indel, protein changes in three- or
# one-letter form, and glycine shorthand such as G1580R. Stricter than
# HGVS_LIKE, which a bare "c.1" or a gene name with digits would satisfy; used
# by the body scan, measured in docs/measurements.md (2026-12-14).
BODY_VARIANT = re.compile(
    r"\bc\.[-*]?\d+[+-]?\d*[ACGT_]|\bc\.\d+(?:_\d+)?(?:del|dup|ins)|\bp\.\(?(?:Gly|G)\d+"
    # Protein changes to a residue, a stop (Ter, *, X) or a frameshift. A "*" is
    # not a word character, so no \b may follow it.
    r"|\bp\.\(?[A-Z][a-z]{2}\d+(?:[A-Z][a-z]{2}|\*|X\b|fs)|\bp\.\(?[A-Z]\d+(?:[A-Z]\b|\*|fs)"
    r"|\bG\d{2,4}[A-Z]\b|\bGly\d{2,4}[A-Z][a-z]{2}\b"
    # Nonsense shorthand without "p.": R538X, R538*, Arg538Ter, Arg538*.
    r"|\b[A-Z]\d{2,4}(?:X\b|\*)|\b[A-Z][a-z]{2}\d{2,4}(?:Ter\b|X\b|\*)"
    # Genomic substitutions: g.110150367G>A, chr13:110150367G>A, chr13:g.110150367G>A. Alleles are required:
    # GWAS and methylation tables list bare chr13 positions and ranges beside the gene (measured 2026-12-15).
    r"|\bg\.\d{6,}[ACGT]>[ACGT]|\bchr13:(?:g\.)?\d{6,}\s*[ACGT]>[ACGT]")
# Where the body scan cuts text into units: sentence ends and line breaks, so a
# table row (one line in the rendered text) is one unit. Not after the
# abbreviations a sentence carries mid-way ("Fig. 2", "et al.", "e.g."), which
# would part a gene from its variant.
BODY_UNIT_SPLIT = re.compile(
    r"(?<!\bFig\.)(?<!\bFigs\.)(?<!\bal\.)(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\bvs\.)(?<!\bRef\.)(?<!\bNo\.)"
    r"(?<=[.;])\s+|\n")
# A body sentence about the gene in another setting (expression, association, animals, tumors). A rejected paper
# whose every mention of the gene is one of these has no carrier table worth opening its supplements for.
# Narrower than SNIPPET_ELSEWHERE: a kidney cohort's table names COL4A1 beside COL4A3 to COL4A5.
BODY_ELSEWHERE = re.compile(r"GWAS|genome-wide association|\brs\d|express(?!ivity)|\bmice\b|mouse|murine|tumou?r|cancer|"
                            r"carcinoma|mRNA", re.IGNORECASE)
# Case-sensitive, unlike GENE_RE: a body that writes "col4a1" means the mouse gene.
GENE_SYMBOL = re.compile(r"\bCOL4A[12]\b")

# Clinical vocabulary for the keyword triage rule, the fallback when the model
# gate is unavailable.
CLINICAL_RE = re.compile(
    r"variant|mutation|pathogenic|de novo|heterozygous|c\.\d|p\.\(?[A-Z][a-z]{2}\d|Gould|HANAC|porencephal|"
    r"schizencephal|h(a)?emorrhag|small[- ]vessel|leukoencephalopath|PADMAL|cataract|anterior segment|"
    r"Axenfeld|tortuosity|hematuria|haematuria|nephropath|cramps|myopath|cerebral palsy|stroke|proband|famil",
    re.IGNORECASE)

# A variant written as genomic coordinates on chromosome 13, the parts
# `normalize.parse_genomic` reads in order. Each part is a small pattern of its
# own, so a new spelling extends one part instead of a whole-string regex:
# `tests/fixtures/genomic_spellings.json` holds every spelling the papers use,
# with its parse.
#
# The locus: "13", "chr13", "g.chr13", or a RefSeq chromosome accession that may
# name the gene ("NC_000013.11(COL4A1):"); then a bracketed build, "g.", and a
# position of at least six digits, commas allowed. An HGVS interval's end follows
# an underscore. Not preceded by a letter, digit or dot, so "13" inside a
# number, an accession or a band ("13q33") is not a locus; and a separator must
# follow the chromosome, so "g.13761700" (a position on some other sequence) and
# "chr13110804862" are not read as chromosome 13.
GENOMIC_LOCUS = re.compile(
    r"(?<![A-Za-z0-9.])(?:NC_0*13\.(?P<nc_version>\d+)(?:\([^)]*\))?|(?:g\.)?(?i:chr)?13(?=[\s:_|\[-]))"
    r"(?:\s*\[[^\]]*\])?[\s:_|-]*(?:g\.)?(?P<pos>\d{1,3}(?:,\d{3}){2,}|\d{6,})(?:[_:](?P<end>\d{6,}))?")
# The end follows "_" as HGVS writes it, or ":" as a mutation table does ("chr13:110428567:110428567:G:A").
# HGVS deletion or duplication attached to the position: "g.110174539dupT".
GENOMIC_HGVS_OP = re.compile(r"(?P<op>del|dup)(?P<seq>[ACGT]*)(?![A-Za-z0-9])")
# Alleles after the position, optionally after a "Ref/Alt:" label: a written
# reference (an anchorless insertion cannot be checked against a build), then
# the alternate. Alleles of any length, and "-" for no alternate, need a
# separator that says "this is an allele": ">", "/", ":" or "_" ("A>AG",
# "C/-", "GTTC_G", "13: 1108: C: T"). Spaces, "|" or a dash alone separate
# single uppercase bases only ("13:110866346 | G/A", "111082914-A-T"), so a
# dash or a word after a space ("G - het", "G CAG repeat") is not an allele.
# Lowercase bases need ">" or "/". The alternate may not run on into a letter,
# digit or further allele, which keeps "G/A/T" and "G>A,T" out.
GENOMIC_ALLELES = re.compile(
    r"[\s:_|,-]*(?:(?i:ref\s*/\s*alt)\s*:)?[\s:_|-]*"
    r"(?:(?P<ref>[ACGT]+)\s*[>/:_]\s*(?P<alt>[ACGT]+|-)"
    r"|(?P<cref>[ACGT]+)\s*\|\s*(?P<calt>[ACGT]+)(?=\s*(?:\||$))"
    r"|(?P<sref>[ACGT])[\s|-]+(?P<salt>[ACGT])"
    r"|(?P<lref>[acgt]+)\s*[>/]\s*(?P<lalt>[acgt]+))"
    r"(?![A-Za-z0-9>/]|\s*[,;]\s*[ACGTacgt]\b)")
# A build named anywhere in the string. hg18 and NCBI36 are named so that a
# position on them is refused rather than placed on a build it is not on.
GENOMIC_BUILD_LABEL = re.compile(r"(?i)(?<![A-Za-z0-9])(hg18|hg19|hg38|ncbi36|grch37|grch38)(?![0-9])")
GENOMIC_BUILD = {"hg18": None, "ncbi36": None, "hg19": "GRCh37", "grch37": "GRCh37", "hg38": "GRCh38",
                 "grch38": "GRCh38"}
# A RefSeq chromosome accession's version names its build: NC_000013.10 is
# GRCh37 and NC_000013.11 is GRCh38.
REFSEQ_BUILD = {"10": "GRCh37", "11": "GRCh38"}

# Deliberately loose: a chromosome-13 marker and, within 40 characters, a
# position in the range these genes occupy (100 to 119 Mb, commas allowed), or
# one digit short of it, a typo the parser cannot place but should be counted.
# It finds strings that look like coordinates whether or not `parse_genomic`
# reads them, so `variants normalize` can count the ones it does not, and a
# test can require every such string in the corpus to be in the spellings
# fixture.
GENOMIC_LOOSE = re.compile(r"(?i)(?:chr\s*13|(?<![\d.])13[\s:_\-|q]|NC_0+13\.\d+|g\.)[^\n]{0,40}?"
                           r"(?<!\d)(?<!\d[.,])1[01]\d,?\d{3},?\d{2,3}(?!\d|[.,]\d)")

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
# A GRCh38 position as `normalize` and ClinVar both write it, for a single-base substitution only.
GRCH38_SNV = re.compile(r"\d+:\d+:[ACGT]/[ACGT]")

# What a laboratory's comment on a ClinVar submission says of the literature, read a sentence at a time
# (`sources.clinvar.unreported`, `sources.clinvar.observed`, `gaps.scope`).
# A sentence saying this variant, not another at its residue, was seen in people.
CLINVAR_OBSERVED = re.compile(r"\b(?:observed|reported|identified|described|detected|found|seen|published)\b",
                              re.IGNORECASE)
CLINVAR_ANOTHER_VARIANT = re.compile(r"\b(?:other|different|another|comparable) (?:\w+ )?"
                                     r"(?:variant|change|substitution)", re.IGNORECASE)
_NOT_BEEN = r"\b(?:not|never)\s+(?:been\s+)?(?:previously\s+)?(?:been\s+)?"
# A sentence saying the variant is not in the literature. Absence from a population database, from HGMD or from
# functional work is a different statement, and none of these match one.
CLINVAR_UNREPORTED = re.compile("|".join((
    _NOT_BEEN + r"(?:reported|published|described|identified)\b[^.;]{0,60}\bin the (?:[\w-]+ ){0,2}literature",
    _NOT_BEEN + r"(?:reported|published|described)\b[^.;]{0,60}\bas (?:a )?pathogenic",
    _NOT_BEEN + r"(?:reported|published|described)(?: previously)? in (?:affected )?(?:individuals|patients)\b"
            r"(?![^.;]*\bdatabases?\b)",
    _NOT_BEEN + r"(?:reported|published|described)(?: previously)? in association with",
    r"\bno occurrence of\b[^;]{0,120}\bin individuals affected",
)), re.IGNORECASE)
# Sentences that match and say something else: about the gene or a study, about one zygosity, or going on to report it.
CLINVAR_NOT_THE_VARIANT = re.compile(r"^(?:this|the) gene\b|\bstudies (?:have|has|were)\b|"
                                     r"\bin the (?:homo|hemi)zygous", re.IGNORECASE)
CLINVAR_BUT_REPORTED = re.compile(r"^(?!.*\bno occurrence of\b).*\b(?:has|have|was|were) (?:also )?(?:been )?"
                                  r"(?:previously )?(?:reported|published|described|observed)\b", re.IGNORECASE)
# What an unreported sentence says was not found: a report calling the variant pathogenic, or one in people with a
# related condition; any other is about the literature at large.
CLINVAR_AS_PATHOGENIC = re.compile(r"\bas (?:a )?pathogenic", re.IGNORECASE)
CLINVAR_IN_PEOPLE = re.compile(r"\bin (?:affected )?(?:individuals|patients)\b|\bin association with\b|"
                               r"-(?:related|associated)\b", re.IGNORECASE)
