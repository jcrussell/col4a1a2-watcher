"""ClinVar's weekly bulk file: parsed for our genes, appended as a diff, matched to the variants table."""

import gzip

from col4a1a2 import clinvar
from col4a1a2.sources import clinvar as src

HEADER = ["#AlleleID", "Type", "Name", "GeneID", "GeneSymbol", "ClinicalSignificance", "LastEvaluated", "Assembly",
          "Chromosome", "ReviewStatus", "NumberSubmitters", "VariationID", "PositionVCF", "ReferenceAlleleVCF",
          "AlternateAlleleVCF", "AColumnAddedLater"]


def _line(vid, name, gene="COL4A1", asm="GRCh38", sig="Pathogenic", review="reviewed by expert panel",
          pos="110162250", ref="C", alt="T"):
    return [f"9{vid}", "single nucleotide variant", name, "1282", gene, sig, "-", asm, "13", review, "3", vid, pos,
            ref, alt, "x"]


def _file(tmp_path, lines):
    p = tmp_path / "variant_summary.txt.gz"
    with gzip.open(p, "wt", encoding="utf-8") as f:
        for row in [HEADER, *lines]:
            f.write("\t".join(row) + "\n")
    return p


def test_gene_rows_keep_grch38_rows_of_one_of_our_genes(tmp_path):
    p = _file(tmp_path, [
        _line("2", "NM_001845.6(COL4A1):c.2263G>A (p.Gly755Arg)"),
        _line("2", "NM_001845.6(COL4A1):c.2263G>A (p.Gly755Arg)", asm="GRCh37"),
        _line("3", "GRCh38/hg38 13q34(chr13:110000000-110500000)x1", gene="COL4A1;COL4A2"),
        _line("4", "NM_000088.4(COL1A1):c.1A>G (p.Met1Val)", gene="COL1A1"),
        _line("5", "NM_001846.4(COL4A2):c.4165-1G>A", gene="COL4A2", review="no assertion criteria provided",
              ref="na", alt="na"),
    ])
    rows, n = src.gene_rows(p, ("COL4A1", "COL4A2"), "2026-12-09")
    assert n == 5 and [r["variation_id"] for r in rows] == ["2", "5"]
    a, b = rows
    assert (a["hgvs_c"], a["hgvs_p"], a["grch38"], a["stars"]) == (
        "NM_001845.6:c.2263G>A", "p.Gly755Arg", "13:110162250:C/T", 3)
    assert a["last_evaluated"] == "" and a["n_submitters"] == 3
    assert (b["hgvs_p"], b["grch38"], b["stars"]) == ("", "", 0)


def _row(vid, release="2026-11-05", **kw):
    r = {"clinvar_release": release, "variation_id": vid, "allele_id": "1", "gene": "COL4A1",
         "name": f"NM_001845.6(COL4A1):c.{vid}G>A", "variant_type": "single nucleotide variant",
         "classification": "Uncertain significance", "review_status": "criteria provided, single submitter",
         "stars": 1, "n_submitters": 1, "last_evaluated": "", "grch38": "", "hgvs_c": f"NM_001845.6:c.{vid}G>A",
         "hgvs_p": "", "present": True, "written_at": f"{release}T00:00:00+00:00"}
    r.update(kw)
    return r


def test_a_release_appends_only_what_changed_and_what_left():
    old = [_row("1"), _row("2"), _row("3")]
    new = [{k: v for k, v in r.items() if k != "written_at"} | {"clinvar_release": "2026-12-09"} for r in old[:2]]
    new[1]["classification"] = "Likely pathogenic"
    new.append({k: v for k, v in _row("4", "2026-12-09").items() if k != "written_at"})
    out, counts = clinvar.diff(old, new, "2026-12-09")
    assert counts == {"new": 1, "changed": 1, "unchanged": 1, "removed": 1}
    assert [(r["variation_id"], r["present"]) for r in out] == [("2", True), ("4", True), ("3", False)]
    current = clinvar.fold(old + out)
    assert sorted(current) == ["1", "2", "4"] and current["2"]["classification"] == "Likely pathogenic"
    again, counts = clinvar.diff(old + out, new, "2026-12-09")
    assert again == [] and counts["unchanged"] == 3, "the same release twice appends nothing"


def _variant(**kw):
    v = {"variant_id": "NP_001836.3:p.Gly755Arg", "gene": "COL4A1", "grouped_by": "protein",
         "coding_keys": ["NM_001845.6:c.2263G>A"], "grch38": ["13:110162250:C/T"]}
    v.update(kw)
    return v


def test_a_variant_matches_on_its_coding_change_then_position_then_protein():
    rows = [_row("10", hgvs_c="NM_001845.5:c.2263G>A", classification="Pathogenic", stars=3),
            _row("11", hgvs_c="NM_001845.6:c.2264G>C", grch38="13:110162249:C/G", hgvs_p="p.Gly755Ala"),
            _row("12", hgvs_c="NM_001845.6:c.2264G>T", hgvs_p="p.Gly755Val"),
            _row("13", hgvs_c="NM_001845.6:c.2265T>A", hgvs_p="p.Gly755Val")]
    current = clinvar.fold(rows)
    how, hits = clinvar.match(_variant(), current)
    assert how == "coding" and [r["variation_id"] for r in hits] == ["10"], "a transcript version is no difference"
    how, hits = clinvar.match(_variant(coding_keys=[], grch38=["13:110162249:C/G"]), current)
    assert how == "position" and [r["variation_id"] for r in hits] == ["11"]
    how, hits = clinvar.match(_variant(variant_id="NP_001836.3:p.Gly755Val", coding_keys=[], grch38=[]), current)
    assert how == "protein" and sorted(r["variation_id"] for r in hits) == ["12", "13"]
    how, hits = clinvar.match(_variant(variant_id="NP_001836.3:p.Gly755Val", coding_keys=["NM_001845.6:c.9G>A"],
                                       grch38=[]), current)
    assert how == "" and hits == [], "a variant with its own coding change is never matched on protein alone"
    assert clinvar.match(_variant(gene="COL4A2"), current) == ("", []), "genes stay apart"


def test_annotate_adds_clinvars_words_and_its_best_stars():
    rows = [_row("10", hgvs_c="NM_001845.6:c.2263G>A", classification="Pathogenic", stars=3),
            _row("11", release="2026-12-09", hgvs_c="NM_001845.6:c.2263G>A", classification="Likely pathogenic")]
    va = [_variant(), _variant(variant_id="NP_001836.3:p.Gly1Arg", coding_keys=["NM_001845.6:c.1G>A"], grch38=[])]
    assert clinvar.annotate(va, rows) == "2026-12-09"
    assert va[0]["clinvar_variation_ids"] == ["10", "11"] and va[0]["clinvar_stars"] == 3
    assert va[0]["clinvar_classification"] == "Pathogenic; Likely pathogenic"
    assert (va[1]["clinvar_match"], va[1]["clinvar_classification"], va[1]["clinvar_stars"]) == ("", "", None)
    gone = rows + [_row("10", release="2026-12-09", present=False, written_at="2026-12-09T01:00:00+00:00")]
    clinvar.annotate(va, gone)
    assert va[0]["clinvar_variation_ids"] == ["11"], "a variation ClinVar dropped is not shown"


def _bulk_client(tmp_path, head_lm, get_lm, body=b"gz"):
    import httpx

    from col4a1a2.http import PoliteClient

    gets = []

    def answer(req):
        if req.method == "HEAD":
            return httpx.Response(200, headers={"Last-Modified": head_lm})
        gets.append(req.url)
        return httpx.Response(200, headers={"Last-Modified": get_lm}, content=body)
    c = PoliteClient("test", tmp_path / "http.sqlite")
    c._http = httpx.Client(transport=httpx.MockTransport(answer))
    return c, gets


def test_a_release_is_downloaded_once_into_its_own_directory(tmp_path):
    lm = "Tue, 08 Dec 2026 22:04:57 GMT"
    c, gets = _bulk_client(tmp_path, lm, lm)
    assert src.summary_release(c) == "2026-12-08"
    path, release, fetched = src.fetch_variant_summary(c, tmp_path / "clinvar")
    assert (release, fetched) == ("2026-12-08", True) and path == tmp_path / "clinvar" / "2026-12-08" / path.name
    assert src.fetch_variant_summary(c, tmp_path / "clinvar")[2] is False and len(gets) == 1, \
        "a release on disk is never downloaded again"


def test_a_file_replaced_during_the_download_is_refused(tmp_path):
    import pytest

    c, _ = _bulk_client(tmp_path, "Tue, 08 Dec 2026 22:04:57 GMT", "Mon, 14 Dec 2026 22:04:57 GMT")
    with pytest.raises(RuntimeError, match="changed during the download"):
        src.fetch_variant_summary(c, tmp_path / "clinvar")
    assert not list((tmp_path / "clinvar").rglob("variant_summary*")), "never filed under the wrong release"


def _run(tmp_path, monkeypatch, lines, release="2026-12-08"):
    import argparse

    from conftest import make_settings

    from col4a1a2 import cli

    st = make_settings(tmp_path)
    bulk = tmp_path / "bulk" / release
    bulk.mkdir(parents=True, exist_ok=True)
    path = _file(bulk, lines)
    monkeypatch.setattr(src, "fetch_variant_summary", lambda client, root: (path, release, True))
    monkeypatch.setattr(src, "MIN_ROWS_READ", 2)
    monkeypatch.setattr(src, "MIN_ROWS_PER_GENE", 1)
    monkeypatch.setattr(cli, "make_client", lambda _st: None)
    return st, cli.cmd_clinvar(argparse.Namespace(settings=st, release=None)), bulk / "clinvar_manifest.json"


def test_a_gene_missing_from_the_file_stops_the_import(tmp_path, monkeypatch):
    st, rc, _ = _run(tmp_path, monkeypatch, [_line("2", "NM_001845.6(COL4A1):c.2263G>A (p.Gly755Arg)"),
                                             _line("3", "NM_001845.6(COL4A1):c.2264G>A (p.Gly755Glu)")])
    assert rc == 1 and not st.clinvar.exists(), "COL4A2 gone entirely is not a file to trust"


def test_a_second_run_of_a_release_keeps_what_the_first_appended(tmp_path, monkeypatch):
    import json

    lines = [_line("2", "NM_001845.6(COL4A1):c.2263G>A (p.Gly755Arg)"),
             _line("5", "NM_001846.4(COL4A2):c.4165-1G>A", gene="COL4A2", ref="na", alt="na")]
    st, rc, manifest = _run(tmp_path, monkeypatch, lines)
    assert rc == 0 and len(st.clinvar.read_text().splitlines()) == 2
    first = json.loads(manifest.read_text())
    assert first["appended"]["new"] == 2 and first["gene_rows"] == {"COL4A1": 1, "COL4A2": 1}
    st, rc, manifest = _run(tmp_path, monkeypatch, lines)
    assert rc == 0 and len(st.clinvar.read_text().splitlines()) == 2, "nothing appended twice"
    assert json.loads(manifest.read_text())["appended"] == first["appended"], "the first run's counts stand"


def test_a_run_killed_part_way_through_its_appends_is_finished_by_the_next(tmp_path, monkeypatch):
    import json

    lines = [_line("2", "NM_001845.6(COL4A1):c.2263G>A (p.Gly755Arg)"),
             _line("5", "NM_001846.4(COL4A2):c.4165-1G>A", gene="COL4A2", ref="na", alt="na")]
    st, rc, manifest = _run(tmp_path, monkeypatch, lines)
    first = json.loads(manifest.read_text())
    kept = st.clinvar.read_text().splitlines()
    st.clinvar.write_text(kept[0] + "\n")  # killed after its first append
    manifest.unlink()
    st, rc, manifest = _run(tmp_path, monkeypatch, lines)
    assert rc == 0 and len(st.clinvar.read_text().splitlines()) == 2, "the missing row is appended"
    assert json.loads(manifest.read_text())["appended"] == first["appended"], "counts against the release before"


def test_an_antisense_transcript_or_unnamed_locus_beside_a_gene_is_not_a_second_gene(tmp_path):
    p = _file(tmp_path, [
        _line("6", "NM_001846.4(COL4A2):c.4099dup (p.Arg1367fs)", gene="COL4A2;COL4A2-AS1"),
        _line("7", "NM_001846.4(COL4A2):c.1702C>T (p.Arg568Cys)", gene="COL4A2-AS1;COL4A2"),
        _line("8", "NM_001846.4(COL4A2):c.4795G>A (p.Gly1599Arg)", gene="COL4A2;COL4A2-AS2"),
        _line("9", "NM_001845.6(COL4A1):c.1A>G (p.Met1Val)", gene="COL4A1;LOC126861856"),
        _line("10", "NR_000000.1(COL4A2-AS1):n.5A>G", gene="COL4A2-AS1"),
        _line("11", "GRCh38/hg38 13q34(chr13:110000000-110500000)x1", gene="COL4A1;COL4A2-AS1;COL4A2"),
        _line("12", "GRCh38/hg38 13q34(chr13:109000000-110500000)x1", gene="IRS2;COL4A1"),
    ])
    rows, _ = src.gene_rows(p, ("COL4A1", "COL4A2"), "2026-12-09")
    assert [(r["variation_id"], r["gene"]) for r in rows] == [
        ("6", "COL4A2"), ("7", "COL4A2"), ("8", "COL4A2"), ("9", "COL4A1")], \
        "one gene beside an overlapping element is that gene's; two genes, or none of ours, is neither"


def test_a_variation_with_two_grch38_rows_is_said_so(tmp_path, caplog):
    p = _file(tmp_path, [_line("2", "NM_001845.6(COL4A1):c.2263G>A (p.Gly755Arg)", sig="Pathogenic"),
                         _line("2", "NM_001845.6(COL4A1):c.2263G>A (p.Gly755Arg)", sig="Likely pathogenic")])
    rows, _ = src.gene_rows(p, ("COL4A1",), "2026-12-09")
    assert len(rows) == 1 and "more than one GRCh38 row" in caplog.text


def test_a_release_on_disk_is_read_again_without_the_network(tmp_path, monkeypatch):
    import argparse

    from conftest import make_settings

    from col4a1a2 import cli

    st = make_settings(tmp_path)
    bulk = st.clinvar_bulk_dir / "2026-12-09"
    bulk.mkdir(parents=True)
    _file(bulk, [_line("2", "NM_001845.6(COL4A1):c.2263G>A (p.Gly755Arg)"),
                 _line("6", "NM_001846.4(COL4A2):c.4099dup (p.Arg1367fs)", gene="COL4A2;COL4A2-AS1")])

    def no_network(*_a, **_k):
        raise AssertionError("--release must not ask NCBI")

    monkeypatch.setattr(src, "fetch_variant_summary", no_network)
    monkeypatch.setattr(cli, "make_client", no_network)
    monkeypatch.setattr(src, "MIN_ROWS_READ", 2)
    monkeypatch.setattr(src, "MIN_ROWS_PER_GENE", 1)
    assert cli.cmd_clinvar(argparse.Namespace(settings=st, release="2026-12-09")) == 0
    assert len(st.clinvar.read_text().splitlines()) == 2
    assert cli.cmd_clinvar(argparse.Namespace(settings=st, release="2026-12-01")) == 1, "no such release on disk"
