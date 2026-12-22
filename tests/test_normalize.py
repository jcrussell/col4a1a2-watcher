"""HGVS normalization against canned Ensembl answers, offline.

The canned answers reproduce what VEP said on release 116 for the shapes that
matter: a substitution, a rejected reference base, protein-only input with the
right and the wrong residue, an insertion VEP rewrites as a duplication, and
bare coordinates whose build only the reference base reveals.
"""

import json
from pathlib import Path

import pytest
from conftest import cmd_args, corpus_file, make_extraction_row, make_variant

from col4a1a2 import jsonl, normalize
from col4a1a2.http import TooManyFailures


class FakeResponse:
    def __init__(self, status, payload):
        self.status = status
        self.ok = status < 400
        self.body = json.dumps(payload).encode()

    def json(self):
        return json.loads(self.body)


def _vep(chrom, start, end, alleles, hgvsc, hgvsp, terms, tid="NM_001845.6"):
    return 200, [{"seq_region_name": chrom, "start": start, "end": end, "allele_string": alleles,
                  "colocated_variants": [{"id": "rs1", "clin_sig": ["pathogenic"]}],
                  "transcript_consequences": [{"transcript_id": tid, "hgvsc": hgvsc, "hgvsp": hgvsp,
                                               "consequence_terms": terms, "sift_score": 0.0}]}]


ANSWERS = {
    "vep/human/hgvs/NM_001845.6%3Ac.1420G%3EA": _vep("13", 110192875, 110192875, "G/A", "NM_001845.6:c.1420G>A",
                                                     "NP_001836.3:p.Gly474Arg", ["missense_variant"]),
    "vep/human/hgvs/NM_001845.6%3Ac.1420C%3EA": (400, {"error": "Unable to parse HGVS notation "
        "'NM_001845.6:c.1420C>A':  : Reference allele extracted from NM_001845.6:110192875-110192875 (G) "
        "does not match reference allele given by HGVS notation NM_001845.6:c.1420C>A (C)"}),
    "vep/human/hgvs/NM_001845.6%3Ac.4611_4612insG": _vep("13", 110161221, 110161220, "-/G", "NM_001845.6:c.4615dup",
                                                         "NP_001836.3:p.Glu1539GlyfsTer8", ["frameshift_variant"]),
    "vep/human/hgvs/NP_001836.3%3Ap.Gly474Arg": (400, {"error": "Unable to parse HGVS notation "
        "'NP_001836.3:p.Gly474Arg':  : Could not uniquely determine nucleotide change from NP_001836.3:p.Gly474Arg"}),
    "vep/human/hgvs/NP_001836.3%3Ap.Ala474Arg": (400, {"error": "Unable to parse HGVS notation "
        "'NP_001836.3:p.Ala474Arg':  : Sequence translated from reference (GGA -> G) does not match input sequence (A)"}),
    "sequence/region/human/13:110804862..110804862:1?GRCh38": (200, {"seq": "T"}),
    "sequence/region/human/13:110804862..110804862:1?GRCh37": (200, {"seq": "C"}),
    "map/human/GRCh37/13:110804862..110804862:1/GRCh38": (200, {"mappings": [
        {"mapped": {"start": 110152515, "end": 110152515}, "original": {"start": 110804862}}]}),
    "vep/human/region/13:110152515-110152515:1/T": _vep("13", 110152515, 110152515, "C/T",
                                                        "NM_001845.6:c.4756-29G>A", "", ["intron_variant"]),
    "info/software": (200, {"release": 116}),
}


class FakeClient:
    def __init__(self, answers=ANSWERS, down=False):
        self.answers = answers
        self.down = down
        self.urls: list[str] = []
        self.ttls: list = []
        self.network_requests = 0
        self.cache_hits = 0

    def get(self, url, params=None, headers=None, ttl=None, **kw):
        if self.down:
            raise TooManyFailures(f"GET {url}: HTTP 503")
        path = url.removeprefix("https://rest.ensembl.org/")
        if "coord_system_version" in (params or {}):
            path += "?" + params["coord_system_version"]
        self.urls.append(path)
        self.ttls.append(ttl)
        self.network_requests += 1
        assert "AlphaMissense" not in (params or {}) and "REVEL" not in (params or {})
        status, payload = self.answers[path]
        return FakeResponse(status, payload)


def _rec(**kw):
    v = {"gene": "COL4A1", "variant_as_written": "", "variant_hgvs_c": "", "variant_hgvs_p": "", "variant_transcript": "",
         "variant_type": "missense_glycine"}
    v.update(kw)
    return v


def _answers(*records, client=None):
    """What `variants normalize` would store for these records: asked lazily, as the command asks."""
    client = client or FakeClient()
    answers: dict = {}
    normalize.normalize_records(list(records), answers, lambda q: normalize.ask(client, q, 116))
    return answers


@pytest.mark.parametrize("raw,want", [
    ("p.(Gly474Arg)", "p.Gly474Arg"), ("p.G1229D", "p.Gly1229Asp"), ("p.(G1118D)", "p.Gly1118Asp"),
    ("NP_001836.3:p.Gly474Arg", "p.Gly474Arg"), ("p.T1537fs", "p.Thr1537fs"), ("p.R538*", "p.Arg538Ter"),
    ("", None), ("Gly474Arg", None),
])
def test_protein_changes_are_spelled_one_way(raw, want):
    assert normalize.clean_p(raw) == want


@pytest.mark.parametrize("raw,want", [
    ("c.1420G>A", "c.1420G>A"), ("NM_001845.5:c.1420G>A", "c.1420G>A"), ("c.(1420G>A)", "c.1420G>A"),
    ("c. 1420 G>A", "c.1420G>A"), ("1420G>A", None), ("", None),
])
def test_coding_changes_lose_their_transcript(raw, want):
    assert normalize.clean_c(raw) == want


def test_queries_go_to_the_reference_transcript_never_the_papers():
    """VEP serves only current versions: `.5` is a 400 and unversioned a 500."""
    for stated in ("NM_001845.5", "NM_001845", "NM_0018456.6", ""):
        q = normalize.query_for(_rec(variant_hgvs_c="c.1420G>A", variant_transcript=stated))
        assert q["notation"] == "NM_001845.6:c.1420G>A" and q["transcript_id"] == "NM_001845.6"
    q = normalize.query_for(_rec(gene="COL4A2", variant_hgvs_c="c.2267G>A"))
    assert q["notation"] == "NM_001846.4:c.2267G>A"


def test_a_substitution_keys_on_vep_and_stores_nothing_third_party():
    v = _rec(variant_hgvs_c="c.1420G>A", variant_hgvs_p="p.(Gly474Arg)", variant_transcript="NM_001845.6")
    answers = _answers(v)
    row = next(iter(answers.values()))
    assert "colocated" not in json.dumps(row) and "sift" not in json.dumps(row)
    assert row["ensembl_release"] == 116
    out = normalize.link(v, answers)
    assert out == {"variant_key": "NM_001845.6:c.1420G>A", "key_level": "coding",
                   "protein_key": "NP_001836.3:p.Gly474Arg", "grch38": "13:110192875:C/T",
                   "normalization_flags": ""}


def test_two_spellings_of_one_insertion_share_a_key():
    a = _rec(variant_hgvs_c="c.4611_4612insG", variant_hgvs_p="p.T1537fs")
    out = normalize.link(a, _answers(a))
    assert out["variant_key"] == "NM_001845.6:c.4615dup"
    assert out["grch38"] == "13:110161221-110161220:-/C", "on the forward strand; COL4A1 is read from the other"
    assert out["normalization_flags"] == ""  # a frameshift's protein is not compared


def test_a_wrong_reference_base_is_flagged_not_keyed():
    v = _rec(variant_hgvs_c="c.1420C>A")
    out = normalize.link(v, _answers(v))
    assert out["variant_key"] == "" and out["key_level"] == "none"
    assert out["normalization_flags"] == "reference-mismatch"


def test_a_protein_the_coding_change_does_not_translate_to_is_flagged():
    v = _rec(variant_hgvs_c="c.1420G>A", variant_hgvs_p="p.Gly475Arg")
    assert normalize.link(v, _answers(v))["normalization_flags"] == "c-p-mismatch"


def test_protein_only_input_is_keyed_at_protein_level_once_its_residue_checks():
    good = _rec(variant_hgvs_p="p.G474R")
    out = normalize.link(good, _answers(good))
    assert out["key_level"] == "protein" and out["variant_key"] == "NP_001836.3:p.Gly474Arg"
    bad = _rec(variant_hgvs_p="p.Ala474Arg")
    out = normalize.link(bad, _answers(bad))
    assert out["key_level"] == "none" and out["normalization_flags"] == "reference-mismatch"


def test_bare_coordinates_take_the_build_their_reference_base_matches():
    v = _rec(variant_as_written="13: 110804862: C: T", variant_type="intronic")
    client = FakeClient()
    answers = _answers(v, client=client)
    row = next(iter(answers.values()))
    assert row["build_inferred"] == "GRCh37"
    assert "map/human/GRCh37/13:110804862..110804862:1/GRCh38" in client.urls
    out = normalize.link(v, answers)
    assert out["grch38"] == "13:110152515:C/T" and out["variant_key"] == "NM_001845.6:c.4756-29G>A"
    assert out["normalization_flags"] == "build-inferred-grch37"


def test_coordinates_win_over_a_protein_change_they_can_pin_down():
    """A protein change cannot say which nucleotide changed; the coordinates can."""
    q = normalize.query_for(_rec(variant_as_written="13: 110804862: C: T", variant_hgvs_p="p.Gly474Arg"))
    assert q["kind"] == "genomic"
    assert normalize.query_for(_rec(variant_as_written="13: 110804862: C: T", variant_hgvs_c="c.1420G>A"))["kind"] == "hgvs_c"


def test_a_base_both_builds_share_gives_no_key():
    answers = {**ANSWERS, "sequence/region/human/13:110866346..110866346:1?GRCh38": (200, {"seq": "G"}),
               "sequence/region/human/13:110866346..110866346:1?GRCh37": (200, {"seq": "G"})}
    v = _rec(variant_as_written="13:110866346 G/A")
    out = normalize.link(v, _answers(v, client=FakeClient(answers)))
    assert out["variant_key"] == "" and out["normalization_flags"] == "build-ambiguous"


def test_ambiguous_coordinates_fall_back_to_the_protein_change():
    answers = {**ANSWERS, "sequence/region/human/13:110866346..110866346:1?GRCh38": (200, {"seq": "G"}),
               "sequence/region/human/13:110866346..110866346:1?GRCh37": (200, {"seq": "G"})}
    v = _rec(variant_as_written="13:110866346 G/A", variant_hgvs_p="p.Gly474Arg")
    out = normalize.link(v, _answers(v, client=FakeClient(answers)))
    assert out["key_level"] == "protein" and out["variant_key"] == "NP_001836.3:p.Gly474Arg"
    assert out["normalization_flags"] == "build-ambiguous"


def test_coordinates_that_translate_to_another_protein_are_flagged():
    answers = {**ANSWERS, "vep/human/region/13:110152515-110152515:1/T": _vep(
        "13", 110152515, 110152515, "C/T", "NM_001845.6:c.4756G>A", "NP_001836.3:p.Gly1586Arg", ["missense_variant"])}
    v = _rec(variant_as_written="13: 110804862: C: T", variant_hgvs_p="p.Gly474Arg")
    out = normalize.link(v, _answers(v, client=FakeClient(answers)))
    assert out["key_level"] == "coding" and "c-p-mismatch" in out["normalization_flags"]


def test_a_transcript_with_other_numbering_is_flagged_and_a_known_equivalent_is_not():
    answers = _answers(_rec(variant_hgvs_c="c.1420G>A"))
    for stated, flagged in (("NM_001303110.2", True), ("NM_00185", True), ("ENST00000375820", False),
                            ("NM_001845.4", False), ("", False)):
        flags = normalize.link(_rec(variant_hgvs_c="c.1420G>A", variant_transcript=stated), answers)["normalization_flags"]
        assert ("transcript-other" in flags) is flagged, stated


def test_structural_variants_are_not_forced_into_hgvs():
    v = _rec(variant_as_written="Exon 30-31 2.4 kb del", variant_type="deletion_cnv")
    assert normalize.query_for(v) is None
    assert normalize.link(v, {}) == {"variant_key": "", "key_level": "none", "protein_key": "", "grch38": "",
                                     "normalization_flags": ""}


def test_an_unasked_query_reads_not_normalized():
    assert normalize.link(_rec(variant_hgvs_c="c.1420G>A"), {})["normalization_flags"] == "not-normalized"


def test_an_outage_stores_nothing_so_the_next_run_asks_again():
    q = normalize.query_for(_rec(variant_hgvs_c="c.1420G>A"))
    assert normalize.ask(FakeClient(down=True), q, 116) is None


def test_a_refresh_bypasses_the_http_cache():
    """A cached answer must never be stamped with a newer release."""
    client = FakeClient()
    normalize.ask(client, normalize.query_for(_rec(variant_hgvs_c="c.1420G>A")), 116, ttl=0)
    assert client.ttls == [0]


def test_rows_validate_and_the_newest_answer_wins(tmp_path):
    path = tmp_path / "normalized.jsonl"
    v = _rec(variant_hgvs_c="c.1420G>A")
    q = normalize.query_for(v)
    old = normalize.ask(FakeClient(), q, 115)
    new = {**normalize.ask(FakeClient(), q, 116), "written_at": "9999-01-01T00:00:00+00:00"}
    for row in (new, old):  # file order must not matter
        jsonl.append(path, row)
    assert normalize.load_answers(path)[normalize.query_key(q)]["ensembl_release"] == 116


def test_a_fallback_is_asked_only_when_the_better_query_fails():
    asked = []

    def ask_one(q):
        asked.append(q["kind"])
        return normalize.ask(FakeClient(), q, 116)

    good = _rec(variant_hgvs_c="c.1420G>A", variant_hgvs_p="p.Gly474Arg")
    answers: dict = {}
    assert normalize.normalize_records([good], answers, ask_one) == (1, 1)
    assert asked == ["hgvs_c"], "a resolving coding change costs no protein query"
    bad = _rec(variant_hgvs_c="c.1420C>A", variant_hgvs_p="p.Gly474Arg")
    normalize.normalize_records([bad], answers, ask_one)
    assert asked == ["hgvs_c", "hgvs_c", "hgvs_p"]
    assert normalize.link(bad, answers)["key_level"] == "protein"
    assert normalize.normalize_records([good, bad], answers, ask_one) == (0, 0), "nothing asked twice"


def test_coordinates_are_read_with_trailing_annotation_and_other_separators():
    """A biobank table follows the alternate base with a consequence and a sample id."""
    for written, pos, ref, alt in (
            ("13:110831671 C>T missense_variant (sample 10799, GDX)", "110831671", "C", "T"),
            ("chr13:110829231:C:T | COL4A1(Splicing Acceptor/Donor Loss) | splice_donor_variant", "110829231", "C", "T"),
            ("chr13_110155311_G_A", "110155311", "G", "A"),
            ("chr13:111082914-A-T rs201716258", "111082914", "A", "T"),
            ("13:110866346 | G/A | COL4A1*", "110866346", "G", "A"),
            ("g.chr13:110838828C>A | p.Gly601Cys", "110838828", "C", "A"),
            ("Chr13: 110,804,862 C>T", "110804862", "C", "T")):
        q = normalize.query_for(_rec(variant_as_written=written))
        assert q and q["kind"] == "genomic" and q["notation"] == f"13:{pos}:{ref}:{alt}", written


def test_one_variant_reached_by_its_coding_change_and_by_coordinates_has_one_grch38():
    """VEP answers an HGVS query on the transcript's strand, and COL4A1 is on the minus strand."""
    by_c = _rec(variant_hgvs_c="c.4756-29G>A")
    by_pos = _rec(variant_as_written="13: 110804862: C: T")
    answers = {**ANSWERS, "vep/human/hgvs/NM_001845.6%3Ac.4756-29G%3EA": _vep(
        "13", 110152515, 110152515, "G/A", "NM_001845.6:c.4756-29G>A", "", ["intron_variant"])}
    client = FakeClient(answers)
    a = normalize.link(by_c, _answers(by_c, client=client))
    b = normalize.link(by_pos, _answers(by_pos, client=client))
    assert a["variant_key"] == b["variant_key"] == "NM_001845.6:c.4756-29G>A"
    assert a["grch38"] == b["grch38"] == "13:110152515:C/T"
    plus = {"kind": "hgvs_c", "gene": "COL4A2"}
    assert normalize.forward_alleles(plus, "G/A") == "G/A", "COL4A2 is on the forward strand already"
    assert normalize.forward_alleles({"kind": "hgvs_c", "gene": "COL4A1"}, "-/GT") == "-/AC"


def _paper(n_grch37: int, n_grch38: int = 0):
    """A paper's coordinate records and Ensembl's answers: some only GRCh37 fits, some only GRCh38, one both."""
    answers, recs = dict(ANSWERS), []
    for i in range(n_grch37 + n_grch38):
        pos, on37 = 110900000 + i, i < n_grch37
        answers[f"sequence/region/human/13:{pos}..{pos}:1?GRCh37"] = (200, {"seq": "C" if on37 else "T"})
        answers[f"sequence/region/human/13:{pos}..{pos}:1?GRCh38"] = (200, {"seq": "T" if on37 else "C"})
        answers[f"map/human/GRCh37/13:{pos}..{pos}:1/GRCh38"] = (200, {"mappings": [
            {"mapped": {"start": pos - 652347, "end": pos - 652347}, "original": {"start": pos}}]})
        at = pos - 652347 if on37 else pos
        answers[f"vep/human/region/13:{at}-{at}:1/T"] = _vep("13", at, at, "C/T", f"NM_001845.6:c.{100 + i}G>A", "",
                                                             ["missense_variant"])
        recs.append(_rec(variant_as_written=f"13:{pos} C>T"))
    answers["sequence/region/human/13:110866346..110866346:1?GRCh38"] = (200, {"seq": "G"})
    answers["sequence/region/human/13:110866346..110866346:1?GRCh37"] = (200, {"seq": "G"})
    answers["map/human/GRCh37/13:110866346..110866346:1/GRCh38"] = (200, {"mappings": [
        {"mapped": {"start": 110213999, "end": 110213999}, "original": {"start": 110866346}}]})
    answers["vep/human/region/13:110213999-110213999:1/A"] = _vep(
        "13", 110213999, 110213999, "G/A", "NM_001845.6:c.999C>T", "", ["missense_variant"])
    return recs + [_rec(variant_as_written="13:110866346 G>A")], answers


def test_a_paper_whose_other_coordinates_show_its_build_places_the_ambiguous_one():
    recs, routes = _paper(3)
    client, answers = FakeClient(routes), {}
    normalize.normalize_papers([recs], answers, lambda q: normalize.ask(client, q, 116))
    assert normalize.paper_build(recs, answers) == "GRCh37"
    out = normalize.link(recs[-1], answers, "GRCh37")
    assert out["variant_key"] == "NM_001845.6:c.999C>T" and out["grch38"] == "13:110213999:G/A"
    assert out["normalization_flags"] == "build-ambiguous, build-from-paper-grch37", "it says how it was placed"
    assert normalize.link(recs[-1], answers)["variant_key"] == "", "without the paper, the record is as it was"
    stored = [a for a in answers.values() if a.get("assembly")]
    assert len(stored) == 1 and stored[0]["assembly"] == "GRCh37" and stored[0]["status"] == "ok"
    assert all("assembly" not in normalize.query_for(r) for r in recs), "the plain query, and so its key, is unchanged"
    keys = normalize.record_keys(recs[-1], answers, "GRCh37")
    assert any("c.999c>t" in k for k in keys), "matching designations sees the key the paper's build gave"
    assert not any("c.999c>t" in k for k in normalize.record_keys(recs[-1], answers))


def test_too_few_coordinates_or_two_builds_show_no_paper_build():
    for n37, n38 in ((2, 0), (3, 1), (0, 0)):
        recs, routes = _paper(n37, n38)
        client, answers = FakeClient(routes), {}
        normalize.normalize_papers([recs], answers, lambda q, c=client: normalize.ask(c, q, 116))
        assert normalize.paper_build(recs, answers) is None, (n37, n38)
        assert not any(a.get("assembly") for a in answers.values()), "nothing is asked on a guessed build"
        assert normalize.link(recs[-1], answers)["normalization_flags"] == "build-ambiguous"
    same = [_rec(variant_as_written="13: 110804862: C: T")] * 3 + [_rec(variant_as_written="13:110866346 G>A")]
    _, routes = _paper(0)
    client, answers = FakeClient(routes), {}
    normalize.normalize_papers([same], answers, lambda q: normalize.ask(client, q, 116))
    assert normalize.paper_build(same, answers) is None, "one position written three times is one position"


def test_the_papers_build_must_still_carry_the_reference_base():
    recs, routes = _paper(3)
    wrong = _rec(variant_as_written="13:110866346 T>A")
    client, answers = FakeClient(routes), {}
    normalize.normalize_papers([recs[:-1] + [wrong]], answers, lambda q: normalize.ask(client, q, 116))
    out = normalize.link(wrong, answers, "GRCh37")
    assert out["variant_key"] == "" and out["normalization_flags"] == "reference-mismatch"


def test_a_refseq_chromosome_accession_states_its_build():
    q = normalize.query_for(_rec(variant_as_written="NC_000013.11:g.110409638C>T"))
    assert q == {"kind": "genomic", "gene": "COL4A1", "notation": "13:110409638:C:T",
                 "transcript_id": normalize.REFERENCE["COL4A1"].transcript, "assembly": "GRCh38", "build_stated": True}
    assert normalize.query_for(_rec(variant_as_written="NC_000013.10:g.110409638C>T"))["assembly"] == "GRCh37"
    assert normalize.query_for(_rec(variant_as_written="NC_000013.11:g.110174539dupT"))["notation"] == "13:110174539:T:TT"
    for not_one in ("NC_000012.12:g.110409638C>T", "NC_000013.11:g.110409638C>C"):
        assert normalize.query_for(_rec(variant_as_written=not_one)) is None, not_one


def test_one_rule_says_which_accessions_number_like_the_reference():
    from col4a1a2.dev.survey import _same_numbering

    ref = normalize.REFERENCE["COL4A1"]
    for acc in ("NM_001845.6", "NM_001845.4", "NM_001845", "ENST00000375820.9", "ENST00000375820", "NP_001836.3"):
        assert ref.numbers_like(acc), acc
    for acc in ("NM_000088.4", "ENST00000397799.1", "NM_001846.4"):
        assert not ref.numbers_like(acc), acc
    # The survey asks the same question and must get the same answer, versioned Ensembl transcripts included.
    assert _same_numbering({"gene": "COL4A1", "c": "ENST00000375820.9:c.3706G>A"})
    assert not _same_numbering({"gene": "COL4A1", "c": "NM_000088.4:c.3706G>A"})
    assert normalize.reference_keys("c.3715G>A", "COL4A1", "c"), "a bare c. change is on the reference"


# ------------------------------------------------- every coordinate spelling

FIXTURES = Path(__file__).parent / "fixtures"
# Every chr13 coordinate the papers write in `as_written`, harvested from
# `extractions.jsonl`, with its parse written by reading the string (never by
# running a parser), and the spellings the roadmap names as missed. Add a new
# spelling here, with what it says, before teaching the parser to read it.
SPELLINGS = json.loads((FIXTURES / "genomic_spellings.json").read_text())
# The genomic query dicts the code built for the corpus strings before the
# parser was rewritten. Stored answers are keyed by `sha256_json` of the dict,
# so a string that was asked must still be asked in exactly these words.
# (Synthetic strings were never asked; three of them changed on purpose, since
# the old pattern read past the build they state.)
QUERY_DICTS = json.loads((FIXTURES / "genomic_query_dicts.json").read_text())


@pytest.mark.parametrize("row", SPELLINGS, ids=lambda r: r["as_written"][:60])
def test_every_coordinate_spelling_parses_as_read(row):
    got = normalize.parse_genomic(row["as_written"])
    if "unparseable" in row:
        assert got is None, f"{row['unparseable']}: parsed as {got}"
    else:
        e = row["expect"]
        assert got is not None
        assert (got.chrom, got.pos, got.ref, got.alt, got.build) == ("13", e["pos"], e["ref"], e["alt"], e["build"])


@pytest.mark.parametrize("row", QUERY_DICTS, ids=lambda r: f"{r['gene']}-{r['paper_build']}-{r['as_written'][:40]}")
def test_a_spelling_already_asked_keeps_its_query(row):
    v = {"gene": row["gene"], "variant_as_written": row["as_written"]}
    got = [q for q in normalize.queries_for(v, row["paper_build"]) if q["kind"] == "genomic"]
    assert got == row["queries"]


def test_every_coordinate_in_the_corpus_is_in_the_fixture():
    """A spelling a future extraction brings must be added with its parse, not pass unseen."""
    from col4a1a2.extract.schema import upgrade
    from col4a1a2.patterns import GENOMIC_LOOSE

    known = {r["as_written"] for r in SPELLINGS}
    seen = {upgrade(v)["variant_as_written"].strip()
            for r in jsonl.read(corpus_file("data/curated/extractions.jsonl"))
            for v in (r.get("extraction") or {}).get("variants") or []}
    # What the detector flags, and what the parser reads whether or not the detector would have flagged it.
    found = {s for s in seen if GENOMIC_LOOSE.search(s) or normalize.parse_genomic(s)}
    assert len(found) >= 68, "the detector must keep finding what it found when the fixture was written"
    assert found <= known, sorted(found - known)
    corpus = {r["as_written"] for r in SPELLINGS if r["source"] == "corpus"}
    assert all(GENOMIC_LOOSE.search(s) for s in corpus), "the detector must fire on every corpus spelling"


@pytest.mark.parametrize("pos,ref,alt,want", [
    (100, "C", "T", (100, 100, "C", "T")),
    (100, "CG", "TA", (100, 101, "CG", "TA")),                # two bases replaced
    (100, "CA", "TA", (100, 100, "C", "T")),                  # a shared last base is dropped
    (100, "A", "AG", (101, 100, "-", "G")),                   # insertion after the anchor
    (100, "GTTC", "G", (101, 103, "TTC", "-")),               # deletion after the anchor
    (100, "C", "-", (100, 100, "C", "-")),                    # deletion with no anchor
    (100, "T", "TT", (100, 99, "-", "T")),                    # a duplication is an insertion
])
def test_alleles_are_trimmed_to_the_interval_ensembl_takes(pos, ref, alt, want):
    assert normalize.trim_vcf(pos, ref, alt) == want


INDELS = {
    # A deletion whose four written bases are GRCh37's, lifted at both ends.
    "sequence/region/human/13:110150367..110150370:1?GRCh38": (200, {"seq": "ACGT"}),
    "sequence/region/human/13:110150367..110150370:1?GRCh37": (200, {"seq": "GTTC"}),
    "map/human/GRCh37/13:110150367..110150367:1/GRCh38": (200, {"mappings": [{"mapped": {"start": 109498020,
                                                                                          "end": 109498020}}]}),
    "map/human/GRCh37/13:110150370..110150370:1/GRCh38": (200, {"mappings": [{"mapped": {"start": 109498023,
                                                                                          "end": 109498023}}]}),
    "vep/human/region/13:109498021-109498023:1/-": _vep("13", 109498021, 109498023, "TTC/-", "NM_001845.6:c.4570_4572del",
                                                        "NP_001836.3:p.Glu1524del", ["inframe_deletion"]),
    # An insertion on GRCh38, asked between two bases.
    "sequence/region/human/13:110853816..110853816:1?GRCh38": (200, {"seq": "A"}),
    "sequence/region/human/13:110853816..110853816:1?GRCh37": (200, {"seq": "C"}),
    "vep/human/region/13:110853817-110853816:1/G": _vep("13", 110853817, 110853816, "-/G", "NM_001845.6:c.1001dup",
                                                        "NP_001836.3:p.Gly335fs", ["frameshift_variant"]),
    # The stated build is the only one asked.
    "sequence/region/human/13:110828842..110828842:1?GRCh37": (200, {"seq": "C"}),
    "map/human/GRCh37/13:110828842..110828842:1/GRCh38": (200, {"mappings": [{"mapped": {"start": 110176495,
                                                                                          "end": 110176495}}]}),
    "vep/human/region/13:110176495-110176495:1/T": _vep("13", 110176495, 110176495, "C/T", "NM_001845.6:c.2987G>A",
                                                        "NP_001836.3:p.Gly996Asp", ["missense_variant"]),
}


def test_a_deletion_written_as_coordinates_is_checked_on_every_base_and_lifted_whole():
    v = _rec(variant_as_written="chr13_110150367_GTTC_G", variant_type="inframe_indel")
    client = FakeClient({**ANSWERS, **INDELS})
    out = normalize.link(v, _answers(v, client=client))
    assert "vep/human/region/13:109498021-109498023:1/-" in client.urls
    assert out["variant_key"] == "NM_001845.6:c.4570_4572del" and out["grch38"] == "13:109498021-109498023:TTC/-"
    assert out["normalization_flags"] == "build-inferred-grch37"


def test_an_insertion_written_as_coordinates_is_asked_between_two_bases():
    v = _rec(variant_as_written="13:110853816 A>AG frameshift_variant (sample 82339, GDX)", variant_type="frameshift")
    out = normalize.link(v, _answers(v, client=FakeClient({**ANSWERS, **INDELS})))
    assert out["variant_key"] == "NM_001845.6:c.1001dup" and out["grch38"] == "13:110853817-110853816:-/G"


def test_a_span_that_does_not_lift_intact_is_rejected():
    broken = {**INDELS, "map/human/GRCh37/13:110150370..110150370:1/GRCh38": (200, {"mappings": [
        {"mapped": {"start": 109498030, "end": 109498030}}]})}
    v = _rec(variant_as_written="chr13_110150367_GTTC_G", variant_type="inframe_indel")
    answers = _answers(v, client=FakeClient({**ANSWERS, **broken}))
    assert next(iter(answers.values()))["status"] == "rejected"
    assert normalize.link(v, answers)["variant_key"] == ""


def test_a_stated_build_is_asked_alone_and_never_inferred():
    v = _rec(variant_as_written="Chr13 [GRCh37]: g.110828842C>T; NM_001845.4:c.2987G>A; p.(Gly996Asp) and Exon 36")
    q = [q for q in normalize.queries_for(v) if q["kind"] == "genomic"]
    assert q == [{"kind": "genomic", "gene": "COL4A1", "notation": "13:110828842:C:T", "transcript_id": "NM_001845.6",
                  "assembly": "GRCh37", "build_stated": True}]
    assert [x for x in normalize.queries_for(v, "GRCh38") if x["kind"] == "genomic"] == q, \
        "the paper's build does not override the one the string states"
    client = FakeClient({**ANSWERS, **INDELS})
    row = normalize.ask(client, q[0], 116)
    assert row["status"] == "ok" and row["build_inferred"] is None
    assert not any(u.endswith("?GRCh38") for u in client.urls)


def test_coordinates_no_query_covers_are_counted():
    recs = [_rec(variant_as_written="NM_001845: c.G4442A, p.R1481Q (chr13: 110814597, rs376607450)"),
            _rec(variant_as_written="AluYa5 insertion in the 3′UTR of COL4A1 (insertion at position chr13:110149065 (hg38))"),
            _rec(variant_as_written="chr13:110449679‐110462186", variant_type="deletion_cnv"),
            _rec(variant_as_written="13:110853816 A>AG frameshift_variant (sample 82339, GDX)"),
            _rec(variant_hgvs_c="c.1420G>A")]
    assert normalize.unparsed_coordinates(recs) == recs[:2]


def test_the_summary_counts_coordinates_no_query_covers(settings, capsys, caplog):
    unread = make_variant(variant_as_written="NM_001845: c.G4442A (chr13: 110814597, rs376607450)", variant_hgvs_c="", variant_hgvs_p="")
    jsonl.write(settings.extractions, [make_extraction_row("1", [unread])])
    from col4a1a2.cli import cmd_normalize

    assert cmd_normalize(cmd_args(settings, refresh=False)) == 0
    assert "coordinates no query covers: 1 (1 with no key from anything else)" in capsys.readouterr().out
    assert "no query covers" in caplog.text


def test_a_lifted_variant_whose_grch38_bases_differ_is_rejected():
    """The written bases were checked on GRCh37; a deletion VEP places on GRCh38 is not checked by VEP."""
    moved = {**INDELS, "vep/human/region/13:109498021-109498023:1/-": _vep(
        "13", 109498021, 109498023, "TTA/-", "NM_001845.6:c.4570_4572del", "NP_001836.3:p.Glu1524del",
        ["inframe_deletion"])}
    v = _rec(variant_as_written="chr13_110150367_GTTC_G", variant_type="inframe_indel")
    answers = _answers(v, client=FakeClient({**ANSWERS, **moved}))
    row = next(iter(answers.values()))
    assert row["status"] == "rejected" and "GRCh38" in row["error"]
    assert normalize.link(v, answers)["variant_key"] == ""


def test_a_designation_that_is_the_gene_and_a_protein_change_is_asked():
    def asked(written, gene="COL4A1", **kw):
        return [q["notation"] for q in normalize.queries_for({"gene": gene, "variant_as_written": written, **kw})]

    assert asked("COL4A1-P304L") == asked("COL4A1 P304L") == [f"{normalize.REFERENCE['COL4A1'].protein}:p.Pro304Leu"]
    assert asked("COL4A2-P304L") == [], "another gene's change"
    assert asked("COL4A1-G936A") == [], "both letters could be bases"
    assert asked("COL4A1-P304L", variant_hgvs_p="p.Gly755Arg") == [f"{normalize.REFERENCE['COL4A1'].protein}:p.Gly755Arg"]


def test_a_designation_that_is_only_a_coding_change_is_asked():
    def asked(written, **kw):
        return [q["notation"] for q in normalize.queries_for({"gene": "COL4A1", "variant_as_written": written, **kw})]

    tx = normalize.REFERENCE["COL4A1"].transcript
    assert asked("c.903+39(IVS16)G>C") == [f"{tx}:c.903+39G>C"]
    assert asked("c.903+39(IVS16)G>C", variant_hgvs_p="p.Gly1Arg") == [f"{normalize.REFERENCE['COL4A1'].protein}:p.Gly1Arg"], \
        "the record's own HGVS is what it means"
    assert asked("a c.903+39G>C change") == asked("c.903_910del") == []


def test_alleles_in_table_cells_of_their_own_may_be_any_length():
    g = normalize.parse_genomic("13 | 110853816 | A | AG | frameshift_variant | COL4A1")
    assert (g.pos, g.ref, g.alt) == (110853816, "A", "AG")
    assert normalize.parse_genomic("13:110853816 | A CAG repeat") is None
