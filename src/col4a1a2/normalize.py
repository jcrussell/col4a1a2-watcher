"""HGVS normalization: one canonical key per variant, from Ensembl VEP.

    uv run col4a1a2 variants normalize [--refresh]

Papers write one variant many ways: on transcript versions VEP no longer
serves, with one-letter amino acids, as an insertion VEP calls a duplication,
or as bare coordinates on an unstated build. Grouping records by variant needs
one spelling, and this module gets it from VEP on the reference transcript.

Two halves, deliberately apart:

- `query_for` and `ask` turn a record into a request and VEP's answer into a
  row of `data/curated/normalized.jsonl`. Rows are keyed by the request, so a
  variant reported in five papers is asked once, and the file is tracked so
  `release build` builds offline.
- `link` joins a record to its row and computes the published columns. It is
  pure, so `release build` and the command's summary share it.

What normalization can tell us is also a check on the extraction. A
coding-DNA change VEP rejects because the reference base is wrong, or one
whose translation is not the protein change the paper states, is flagged:
wrong transcript, off-by-one numbering and typos all land there. Nothing is
corrected silently, and a record that cannot be resolved has no key rather
than a guessed one.

Structural variants (copy-number changes, rearrangements) are not forced into
HGVS: they have key level `none` until they get an interval model.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from col4a1a2 import jsonl
from col4a1a2.digest import sha256_json
from col4a1a2.patterns import (
    ACCESSION,
    GENOMIC_ALLELES,
    GENOMIC_BUILD,
    GENOMIC_BUILD_LABEL,
    GENOMIC_HGVS_OP,
    GENOMIC_LOCUS,
    GENOMIC_LOOSE,
    REFSEQ_BUILD,
    VEP_PROTEIN_NOT_UNIQUE,
    VEP_REFERENCE_MISMATCH,
)
from col4a1a2.sources import ensembl


@dataclass(frozen=True)
class Reference:
    transcript: str
    protein: str
    # Accessions whose coding numbering is the reference's: the unversioned
    # accession, and the Ensembl transcript VEP maps onto it. Verified on
    # release 116 (`docs/measurements.md`).
    same_numbering: frozenset[str]
    # The genome strand the transcript is read from. VEP answers an HGVS query
    # on the transcript's strand (`"strand": -1` for COL4A1, with the alleles as
    # the coding change writes them) and a genomic one on the forward strand.
    strand: int

    def numbers_like(self, accession: str) -> bool:
        """Whether a transcript or protein accession has the reference's numbering, version aside: the one rule
        for "same numbering" that matching, flagging and the dev surveys share."""
        return accession.split(".")[0] in self.same_numbering | {self.protein.split(".")[0]}


REFERENCE = {
    "COL4A1": Reference("NM_001845.6", "NP_001836.3", frozenset({"NM_001845", "ENST00000375820"}), -1),
    "COL4A2": Reference("NM_001846.4", "NP_001837.2", frozenset({"NM_001846", "ENST00000360467"}), 1),
}
_COMPLEMENT = str.maketrans("ACGT", "TGCA")


def forward_alleles(q: dict, allele_string: str) -> str:
    """VEP's `reference/alternate` on the forward strand, whichever route asked.

    An answer to an HGVS query on a minus-strand transcript carries the
    alleles of the coding strand, so one variant reached from its coding change
    and from its coordinates would otherwise publish two allele strings at one
    position. Stored answers stay as Ensembl gave them; this is applied on read.
    """
    ref = REFERENCE.get(q.get("gene", ""))
    if q["kind"] == "genomic" or ref is None or ref.strand == 1:
        return allele_string
    return "/".join(a.translate(_COMPLEMENT)[::-1] for a in allele_string.split("/"))

AA3 = {"A": "Ala", "R": "Arg", "N": "Asn", "D": "Asp", "C": "Cys", "Q": "Gln", "E": "Glu", "G": "Gly",
       "H": "His", "I": "Ile", "L": "Leu", "K": "Lys", "M": "Met", "F": "Phe", "P": "Pro", "S": "Ser",
       "T": "Thr", "W": "Trp", "Y": "Tyr", "V": "Val", "*": "Ter", "X": "Ter"}
_PREFIX = re.compile(r"^[A-Za-z]{2,4}_?\d+(?:\.\d+)?\s*:\s*")
_ONE_LETTER = re.compile(r"^p\.([ACDEFGHIKLMNPQRSTVWY*X])(\d+)(.*)$")
_SUBSTITUTION = re.compile(r"^p\.[A-Z][a-z]{2}\d+(?:[A-Z][a-z]{2}|=)$")


def clean_c(s: str | None) -> str | None:
    """Coding-DNA change without its transcript, spaces or brackets; None if not one."""
    s = _PREFIX.sub("", _IVS.sub("", s or "").strip()).replace(" ", "")
    s = re.sub(r"^c\.\((.*)\)$", r"c.\1", s)
    return s if s.startswith("c.") and len(s) > 2 else None


def clean_p(s: str | None) -> str | None:
    """Protein change in three-letter form without brackets or prefix; None if not one."""
    s = _PREFIX.sub("", (s or "").strip()).replace(" ", "")
    s = re.sub(r"^p\.\((.*)\)$", r"p.\1", s)
    if not s.startswith("p.") or len(s) <= 2:
        return None
    m = _ONE_LETTER.match(s)
    if m:
        ref, pos, rest = m.groups()
        if len(rest) == 1 and rest.upper() in AA3:
            rest = AA3[rest.upper()]
        s = f"p.{AA3[ref]}{pos}{rest}"
    return s.replace("*", "Ter")


# A person's typed designation may hold several forms ("c.3715G>A, p.G1239R",
# "c.2662G>A (p.Gly888Arg)"), a gene name, spaces inside a change ("c.3715 G > A"),
# trailing words ("het"), a bare one-letter change ("G1580R"), a change without
# its prefix ("3715G>A", "Gly1239Arg") or a dash for an HGVS range.
_PIECES = re.compile(r"[,;/]|\s*\(\s*(?=p\.)|\s+(?=[cpg]\.)")
_GENE = re.compile(r"\bCOL4A([12])\b\s*:?\s*", re.IGNORECASE)
_BARE_P = re.compile(r"^([ACDEFGHIKLMNPQRSTVWY])(\d+)([ACDEFGHIKLMNPQRSTVWY*X])$")
_WHOLE_C = re.compile(r"^c\.[*-]?\d+(?:[+-]\d+)?[ACGT]>[ACGT]$")
_GENE_AND_P = re.compile(r"^(?P<gene>(?i:COL4A[12]))[\s:_-]+(?P<ref>[ACDEFGHIKLMNPQRSTVWY])(?P<pos>\d+)"
                         r"(?P<alt>[ACDEFGHIKLMNPQRSTVWY*X])$")
_BARE_C = re.compile(r"^\d+(?:[+-]\d+)?(?:_\d+(?:[+-]\d+)?)?(?:[ACGT]>[ACGT]|del|dup|ins|inv)", re.IGNORECASE)
_BARE_P3 = re.compile(r"^(?:{})\d+".format("|".join(sorted(set(AA3.values())))))
# Protein forms that name no particular change: unknown, synonymous, start lost.
_NO_PROTEIN_CHANGE = re.compile(r"^p\.(?:\?|=|Met1\?|0\??)$", re.IGNORECASE)
_DASHES = str.maketrans({c: "-" for c in "\u2010\u2011\u2012\u2013\u2014\u2015\u2212"})
# A range ("c.4582-4586dup"), unlike an intronic offset ("c.3635-3C>T"), ends in an
# indel, so only a dash between two positions followed by one becomes HGVS's "_";
# and its second position is the larger, which an intronic indel's offset
# ("c.1340-2del") almost never is (`_range`).
# Annotations a paper puts in brackets around a c. form: an intron number,
# "c.4150+1(IVS46)G>T", or the transcript, "(NM_001845)c.4150+1G>T".
_IVS = re.compile(r"\(\s*(?:IVS\s*\d+|N[MRGCP]_\d+(?:\.\d+)?)\s*\)", re.IGNORECASE)
_RANGE = re.compile(r"(\d+)-(\d+)(?=(?:[+-]\d+)?(?:del|dup|ins|inv))", re.IGNORECASE)


def _range(m: re.Match) -> str:
    a, b = m.group(1), m.group(2)
    return f"{a}_{b}" if int(b) > int(a) else m.group(0)


def written_c(v: dict) -> str | None:
    """The coding substitution a designation is, when it is nothing else ("c.903+39(IVS16)G>C") and the record gives
    no HGVS of its own."""
    c = clean_c(v.get("variant_as_written"))
    return c if c and _WHOLE_C.match(c) and not (v.get("variant_hgvs_c") or v.get("variant_hgvs_p")) else None


def written_p(v: dict) -> str | None:
    """The protein change a designation is, when it is only the gene and a one-letter change: "COL4A1-P304L".

    None if the gene is not the record's, or if both letters could be bases (G936A).
    """
    m = _GENE_AND_P.match((v.get("variant_as_written") or "").translate(_DASHES).strip())
    if not m or m["gene"].upper() != v.get("gene") or (m["ref"] in "ACGT" and m["alt"] in "ACGT"):
        return None
    return clean_p(f"p.{m['ref']}{m['pos']}{m['alt']}")


def written_gene(s: str | None) -> str | None:
    """The gene a designation names, if it names exactly one of ours."""
    genes = {f"COL4A{m.group(1)}" for m in _GENE.finditer(unicodedata.normalize("NFKC", s or ""))}
    return genes.pop() if len(genes) == 1 else None


def designation_keys(s: str | None, gene: str | None = None) -> set[str]:
    """Every coding or protein change a written designation names, in one
    comparable form (`clean_c`, `clean_p`, casefolded), plus the whole text
    without spaces, so two spellings of the same change compare equal and an
    identical genomic position does too. Each key carries its gene: the one the
    text names, else `gene`, else "?", which matches only another "?". The
    same change in COL4A1 and COL4A2 never compares equal. A c. form and a p.
    form never match each other here; `record_keys` adds the other form from
    Ensembl's answer. Forms that name no change (`p.?`, `p.=`, `p.Met1?`) and
    a bare change whose letters could be bases (`G1580A`) are not keyed."""
    s = unicodedata.normalize("NFKC", s or "")  # full-width brackets and signs, as some papers write them
    g = (written_gene(s) or gene or "?").upper()
    s = _GENE.sub("", _IVS.sub("", s.translate(_DASHES)).strip())
    keys = {"=" + re.sub(r"\s+", "", s).casefold()} if s else set()
    for piece in _PIECES.split(s):
        piece = re.sub(r"\s*>\s*", ">", piece.strip())
        piece = re.sub(r"(?<=\d)\s+(?=[ACGTacgt]>)", "", piece)
        piece = _RANGE.sub(_range, piece.split()[0] if piece.split() else "")
        if piece.startswith("p.") and piece.count(")") > piece.count("("):
            piece = piece[:piece.rindex(")")]  # "c.X (p.Y)": the bracket closed after the split
        if m := _BARE_P.match(piece):
            if m.group(1) in "ACGT" and m.group(3) in "ACGT":
                continue  # G1580A: a protein change or an old-style base change; nobody can tell
            piece = "p." + piece
        elif _BARE_C.match(piece):
            piece = "c." + piece
        elif _BARE_P3.match(piece):
            piece = "p." + piece
        for key in (clean_c(piece), clean_p(piece)):
            if key and not _NO_PROTEIN_CHANGE.match(key):
                keys.add(key.casefold())
    return {f"{g}:{k}" for k in keys}


@cache  # matching asks the same few thousand ClinVar names once per record
def reference_keys(hgvs: str | None, gene: str, form: str) -> frozenset[str]:
    """The `designation_keys` of one form ("c" or "p") of a change written on an
    accession, if the accession has the reference's numbering
    (`Reference.same_numbering`, version aside); empty on any other transcript,
    whose positions mean something else.

    A change written without an accession ("c.3715G>A", "p.Gly1236Arg") is
    read as being on the reference transcript or protein.
    """
    tx, _, change = (hgvs or "").rpartition(":")
    ref = REFERENCE.get(gene)
    if ref is None or (tx and not ref.numbers_like(tx)):
        return frozenset()
    return frozenset({k for k in designation_keys(change, gene) if k.split(":", 1)[1].startswith(form + ".")})


def same_variant_groups(key_sets: list[set[str]]) -> list[list[int]]:
    """Indices grouped so that two whose keys overlap, directly or through a
    third, share a group: how many distinct variants a list of designations or
    records names."""
    parent = list(range(len(key_sets)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    owner: dict[str, int] = {}
    for i, ks in enumerate(key_sets):
        for k in ks:
            if k.split(":", 1)[1].startswith("="):
                continue  # identical text is evidence of a match, not of identity across records
            if k in owner:
                parent[find(i)] = find(owner[k])
            else:
                owner[k] = i
    groups: dict[int, list[int]] = {}
    for i in range(len(key_sets)):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def record_keys(v: dict, answers: dict[str, dict], build: str | None = None) -> set[str]:
    """What a record can be matched on: its own designations, and the coding and
    protein change Ensembl returned for any of its queries.

    `build` is the paper's (`paper_build`), so a record placed only on it
    matches on the keys Ensembl gave there, as `link` keys it.
    """
    gene = v.get("gene")
    out = set()
    for f in ("variant_as_written", "variant_hgvs_c", "variant_hgvs_p"):
        out |= designation_keys(v.get(f), gene)
    for q in queries_for(v, build):
        a = answers.get(query_key(q)) or {}
        if a.get("status") == "ok":
            out |= designation_keys(a.get("hgvs_c"), gene) | designation_keys(a.get("hgvs_p"), gene)
    return out


# How many of a paper's coordinates must name one build, with none naming the
# other, before that build is taken for the coordinates that cannot tell.
PAPER_BUILD_MIN = 3


def paper_build(variants: list[dict], answers: dict[str, dict]) -> str | None:
    """The build a paper writes its coordinates on, when its own records show it.

    A reference base that is the same on GRCh37 and GRCh38 cannot say which
    build a position is on, and about a quarter of positions are like that. A
    paper uses one build throughout, so when at least `PAPER_BUILD_MIN` of its
    other coordinates each match exactly one build, and all the same one, that
    is the build. Anything less (a single record, a paper whose coordinates
    disagree) gives None, and the ambiguous records stay without a key. The
    count is of distinct positions.
    """
    seen: dict[str, str] = {}  # by query, so one position written in three records counts once
    for v in variants:
        for q in queries_for(v):
            a = answers.get(query_key(q)) or {}
            if q["kind"] == "genomic" and a.get("build_inferred") in ("GRCh37", "GRCh38"):
                seen[query_key(q)] = a["build_inferred"]
    builds = set(seen.values())
    return builds.pop() if len(seen) >= PAPER_BUILD_MIN and len(builds) == 1 else None


@dataclass(frozen=True)
class Genomic:
    """A variant written as coordinates on chromosome 13, as the string gives it.

    `ref` and `alt` are as written, uppercase, "-" for none; `trim_vcf` turns
    them into the interval Ensembl is asked about. `build` is the build the
    string states, or None when the reference base must tell.
    """
    chrom: str
    pos: int
    ref: str
    alt: str
    build: str | None

    @property
    def notation(self) -> str:
        return f"{self.chrom}:{self.pos}:{self.ref}:{self.alt}"


def parse_genomic(s: str | None) -> Genomic | None:
    """The coordinates a designation writes, or None if it writes none that can be asked.

    The parts are found in turn (`patterns.GENOMIC_*`): the locus, then either
    an HGVS deletion or duplication attached to the position, or a reference
    and alternate allele after it. A build named anywhere in the string is the
    build; two different ones, or one Ensembl does not serve, give None, as do
    an interval with no alleles (a copy-number change), a genotype, and a
    deletion or duplication whose sequence is not written. The first locus that
    parses wins.
    """
    s = (s or "").translate(_DASHES)
    labels = {GENOMIC_BUILD[m.lower()] for m in GENOMIC_BUILD_LABEL.findall(s)}
    for loc in GENOMIC_LOCUS.finditer(s):
        builds = set(labels)
        if loc["nc_version"] is not None:
            builds.add(REFSEQ_BUILD.get(loc["nc_version"]))
        if None in builds or len(builds) > 1:
            return None  # a build Ensembl does not serve, or two builds
        build = builds.pop() if builds else None
        pos = int(loc["pos"].replace(",", ""))
        end = int(loc["end"]) if loc["end"] else None
        if op := GENOMIC_HGVS_OP.match(s, loc.end()):
            seq = op["seq"]
            if not seq or len(seq) != (end or pos) - pos + 1:
                return None  # the sequence is not written, or does not span the interval
            ref, alt = seq, ("-" if op["op"] == "del" else seq + seq)
        elif al := GENOMIC_ALLELES.match(s, loc.end()):
            ref, alt = ((al["ref"], al["alt"]) if al["ref"] else (al["cref"], al["calt"]) if al["cref"] else (al["sref"], al["salt"]) if al["sref"]
                        else (al["lref"].upper(), al["lalt"].upper()))
            if end is not None and len(ref) != end - pos + 1:
                continue  # an interval the reference allele does not span
        else:
            continue
        if ref == alt:
            return None  # a genotype, not a change
        return Genomic("13", pos, ref, alt, build)
    return None


def trim_vcf(pos: int, ref: str, alt: str) -> tuple[int, int, str, str]:
    """The interval and alleles Ensembl's region endpoint takes, from alleles as written.

    The bases two alleles share at either end are dropped, the end first, so
    "A>AG" becomes an insertion of G after the A and "GTTC>G" a deletion of
    TTC. Returns (start, end, ref, alt) with "-" for an empty allele; an
    insertion has `end == start - 1`, as Ensembl writes one.
    """
    ref, alt = ref.strip("-"), alt.strip("-")
    while ref and alt and ref[-1] == alt[-1]:
        ref, alt = ref[:-1], alt[:-1]
    while ref and alt and ref[0] == alt[0]:
        ref, alt, pos = ref[1:], alt[1:], pos + 1
    return pos, pos + len(ref) - 1, ref or "-", alt or "-"


def unparsed_coordinates(records: list[dict]) -> list[dict]:
    """Records whose designation looks like coordinates but gives no genomic query.

    `patterns.GENOMIC_LOOSE` is deliberately looser than the parser, so a
    spelling the parser does not read is counted rather than lost. Copy-number
    changes are left out: an interval is not a point variant.
    """
    return [v for v in records
            if v.get("variant_type") not in ("deletion_cnv", "duplication_cnv")
            and GENOMIC_LOOSE.search(v.get("variant_as_written") or "")
            and parse_genomic(v.get("variant_as_written")) is None]


def queries_for(v: dict, build: str | None = None) -> list[dict]:
    """Every request that could normalize a record, most precise first.

    A coding change, then genomic coordinates (which fix the nucleotide change
    a protein change cannot), then a protein change. `link` keys the record on
    the first that resolves, so coordinates on an ambiguous build fall back to
    the protein change the paper also gives.

    Coordinates whose designation states a build (`parse_genomic`) are asked
    on that build alone. Otherwise `build` is the paper's (`paper_build`): with
    it the coordinates are asked a second time on that build, after the plain
    query, so it is reached only when the reference bases alone could not place
    them. The plain query's dictionary is unchanged, since stored answers are
    keyed by it.
    """
    ref = REFERENCE.get(v.get("gene", ""))
    if ref is None:
        return []
    out = []
    c = clean_c(v.get("variant_hgvs_c")) or written_c(v)
    if c:
        out.append({"kind": "hgvs_c", "gene": v["gene"], "notation": f"{ref.transcript}:{c}",
                    "transcript_id": ref.transcript})
    g = parse_genomic(v.get("variant_as_written"))
    if g:
        q = {"kind": "genomic", "gene": v["gene"], "notation": g.notation, "transcript_id": ref.transcript}
        if g.build:  # the string states its build, so the coordinates are asked on it alone
            out.append({**q, "assembly": g.build, "build_stated": True})
        else:
            out.append(q)
            if build:
                out.append({**q, "assembly": build})
    p = clean_p(v.get("variant_hgvs_p")) or (None if out else written_p(v))
    if p and _SUBSTITUTION.match(p):
        out.append({"kind": "hgvs_p", "gene": v["gene"], "notation": f"{ref.protein}:{p}",
                    "transcript_id": ref.transcript})
    return out


def query_for(v: dict) -> dict | None:
    """The most precise request for a record, or None if nothing can be asked."""
    qs = queries_for(v)
    return qs[0] if qs else None


def query_key(q: dict) -> str:
    return sha256_json(q)


def _vep_on(client, chrom: str, pos: int, ref: str, alt: str, assembly: str, transcript_id: str, *,
            ttl: float | None) -> ensembl.VepAnswer | None:
    """VEP on coordinates whose reference is checked on `assembly`; None if Ensembl gave no answer to store
    (an outage, or a GRCh37 base that maps to no single GRCh38 base).

    GRCh37 coordinates are lifted base by base: the first and last base written
    must both map, the same distance apart, or the variant is not placed. VEP
    does not check the reference of a region it is given a deletion for, so the
    reference in its answer must be the bases the paper wrote, or the variant is
    rejected: a lift can land on bases that differ between the builds.
    """
    start, end, ref_t, alt_t = trim_vcf(pos, ref, alt)
    if assembly == "GRCh37":
        last = pos + len(ref) - 1
        lifted = ensembl.grch37_to_grch38(client, chrom, pos, ttl=ttl)
        lifted_last = lifted if last == pos else ensembl.grch37_to_grch38(client, chrom, last, ttl=ttl)
        if lifted is None or lifted_last is None:
            return None
        if lifted_last - lifted != last - pos:
            return ensembl.VepAnswer(status="rejected", error=f"GRCh37 {pos}-{last} does not map to GRCh38 intact")
        start, end = start + lifted - pos, end + lifted - pos
    ans = ensembl.vep_region(client, chrom, start, alt_t, transcript_id, end=end, ttl=ttl)
    if ans.status == "ok" and ans.allele_string.split("/")[0] != ref_t:
        return ensembl.VepAnswer(status="rejected", error=f"GRCh38 has {ans.allele_string.split('/')[0]} at "
                                                          f"{start}-{end}, not the {ref_t} written on {assembly}")
    return ans


def ask(client, q: dict, release: int | None, *, ttl: float | None = None) -> dict | None:
    """Ask Ensembl one query; the row to store, or None if Ensembl was unavailable.

    `ttl=0` bypasses the HTTP cache, for a refresh.
    """
    build = None
    if q["kind"] == "genomic":
        chrom, pos, r, a = q["notation"].split(":")
        pos, r = int(pos), r.strip("-")
        span = (pos, pos + len(r) - 1)  # the reference as written, anchor base included
        if not r:
            ans = ensembl.VepAnswer(status="rejected", error="no reference base written to check the build against")
        elif q.get("assembly"):
            # A build the string states, or the paper's, taken from its other records: the bases must be that build's.
            bases = ensembl.reference_bases(client, chrom, *span, q["assembly"], ttl=ttl)
            if bases is None:
                return None
            if bases != r:
                build = "neither"
                ans = ensembl.VepAnswer(status="rejected",
                                        error=f"reference {r} does not match {q['assembly']} ({bases})")
            else:
                ans = _vep_on(client, chrom, pos, r, a, q["assembly"], q["transcript_id"], ttl=ttl)
        else:
            bases = {asm: ensembl.reference_bases(client, chrom, *span, asm, ttl=ttl) for asm in ("GRCh38", "GRCh37")}
            if None in bases.values():
                return None
            matches = [asm for asm, b in bases.items() if b == r]
            if len(matches) != 1:
                build = "ambiguous" if matches else "neither"
                ans = ensembl.VepAnswer(status="rejected", error=f"reference {r} matches {build} build "
                                                                 f"(GRCh38 {bases['GRCh38']}, GRCh37 {bases['GRCh37']})")
            else:
                build = matches[0]
                ans = _vep_on(client, chrom, pos, r, a, build, q["transcript_id"], ttl=ttl)
        if ans is None:
            return None
    else:
        ans = ensembl.vep_hgvs(client, q["notation"], q["transcript_id"], ttl=ttl)
    if ans.status == "unavailable":
        return None
    return {"query_key": query_key(q), **q, "ensembl_release": release, "status": ans.status,
            "error": ans.error, "build_inferred": build, "chrom": ans.chrom, "start": ans.start,
            "end": ans.end, "allele_string": ans.allele_string, "hgvs_c": ans.hgvs_c,
            "hgvs_p": ans.hgvs_p, "consequence": ans.consequence,
            "written_at": dt.datetime.now(dt.UTC).isoformat()}


def normalize_papers(papers: list[list[dict]], answers: dict[str, dict], ask_one) -> tuple[int, int]:
    """`normalize_records` paper by paper, then once more for a paper whose build its records show.

    The second pass asks only the coordinates the first could not place.
    """
    asked = got = 0
    for variants in papers:
        n, g = normalize_records(variants, answers, ask_one)
        asked, got = asked + n, got + g
        build = paper_build(variants, answers)
        if build:
            n, g = normalize_records(variants, answers, ask_one, build=build)
            asked, got = asked + n, got + g
    return asked, got


def normalize_records(records: list[dict], answers: dict[str, dict], ask_one, *,
                      build: str | None = None) -> tuple[int, int]:
    """Ask, per record, only what its earlier candidates leave unresolved.

    `ask_one(q)` returns the stored row or None when Ensembl was unavailable;
    `answers` is updated in place. Returns (asked, answered). A record with a
    coding change that resolves never costs a protein query, so the fallback
    adds requests only where it can change a key.
    """
    asked: dict[str, dict | None] = {}
    for v in records:
        for q in queries_for(v, build):
            k = query_key(q)
            if k not in answers and k not in asked:
                asked[k] = ask_one(q)
                if asked[k] is not None:
                    answers[k] = asked[k]
            if resolve(v, q, answers.get(k))[0]:
                break
    return len(asked), sum(1 for r in asked.values() if r is not None)


def load_answers(path: Path) -> dict[str, dict]:
    """The newest answer per query key."""
    out: dict[str, dict] = {}
    for r in sorted(jsonl.read(path) if path.exists() else [], key=lambda r: r["written_at"]):
        out[r["query_key"]] = r
    return out


def _bare_p(s: str) -> str:
    return clean_p(s) or ""


def resolve(v: dict, q: dict, a: dict | None) -> tuple[dict | None, list[str]]:
    """One candidate's columns, or None if it gives no key, and the flags it raises."""
    if a is None:
        return None, ["not-normalized"]
    if a["status"] != "ok":
        if q["kind"] == "hgvs_p" and VEP_PROTEIN_NOT_UNIQUE.search(a["error"]):
            return {"variant_key": q["notation"], "key_level": "protein", "protein_key": q["notation"],
                    "grch38": ""}, []
        if a.get("build_inferred") == "ambiguous":
            return None, ["build-ambiguous"]
        return None, ["reference-mismatch" if VEP_REFERENCE_MISMATCH.search(a["error"])
                      or a.get("build_inferred") == "neither" else "vep-rejected"]
    flags = []
    protein = a["hgvs_p"] or ""
    start, end = a["start"], a["end"]
    alleles = forward_alleles(q, a["allele_string"])
    grch38 = f"{a['chrom']}:{start}:{alleles}" if start == end else f"{a['chrom']}:{start}-{end}:{alleles}"
    if q["kind"] == "hgvs_p":
        cols = {"variant_key": q["notation"], "key_level": "protein", "protein_key": q["notation"], "grch38": grch38}
    else:
        cols = {"variant_key": a["hgvs_c"], "key_level": "coding", "protein_key": protein, "grch38": grch38}
        paper_p = clean_p(v.get("variant_hgvs_p"))
        if paper_p and _SUBSTITUTION.match(paper_p) and protein and _bare_p(protein) != paper_p:
            flags.append("c-p-mismatch")
    if a.get("build_inferred") == "GRCh37":
        flags.append("build-inferred-grch37")
    if q.get("assembly") and not q.get("build_stated"):
        flags.append(f"build-from-paper-{q['assembly'].lower()}")
    return cols, flags


def link(v: dict, answers: dict[str, dict], build: str | None = None) -> dict:
    """A record's published normalization columns, from the first candidate query that resolves.

    Flags from candidates tried before it are kept: coordinates on an ambiguous
    build still say so when the protein change supplied the key, or when the
    paper's build (`build`, from `paper_build`) placed them.
    """
    out = {"variant_key": "", "key_level": "none", "protein_key": "", "grch38": "", "normalization_flags": ""}
    flags: list[str] = []
    ref = REFERENCE.get(v.get("gene", ""))
    stated = ACCESSION.search(v.get("variant_transcript") or "")
    if ref and (v.get("variant_transcript") or "").strip() and (
            not stated or not ref.numbers_like(stated.group(1))):
        flags.append("transcript-other")
    for q in queries_for(v, build):
        cols, raised = resolve(v, q, answers.get(query_key(q)))
        if q.get("assembly") and not q.get("build_stated") and cols is None and raised == ["not-normalized"]:
            continue  # the paper's build is known but not yet asked: the record is as it was
        flags += [f for f in raised if f not in flags]
        if cols:
            out.update(cols)
            break
    out["normalization_flags"] = ", ".join(flags)
    return out
