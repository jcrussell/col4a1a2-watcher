"""The supplement scan, offline: which papers it opens, what it counts, and what it remembers."""

from conftest import make_settings

from col4a1a2 import supplement_scan as ss
from col4a1a2.extract.triage import body_carrier_units, carrier_units, gene_units, wants_supplements
from col4a1a2.sources import supplements as sup


def _member(name, text=None, skip=""):
    ext = name.rsplit(".", 1)[-1]
    return sup.BundleMember(name=name, stem=name, ext=ext, size=1, data=text.encode() if text is not None else None,
                            skip_reason=skip)


TABLE = "Case,Gene,Change\n15,COL4A1,c.3281G>A\n16,NOTCH3,p.Arg558Cys\n17,COL4A2,none\n"


def test_units_split_into_those_with_a_variant_and_those_without():
    body = "COL4A1 is a gene. One patient had COL4A1 c.2317G>A. NOTCH3 p.Arg558Cys was seen.\nCOL4A2 | p.Gly702Asp"
    assert len(carrier_units(body)) == body_carrier_units(body) == 2
    assert gene_units(body) == ["COL4A1 is a gene."]


def test_only_a_body_that_names_a_gene_outside_expression_or_association_is_worth_opening():
    assert wants_supplements("Diagnoses were made in SCN1A, COL4A1 and TSC2.")
    assert wants_supplements("Variant type | COL4A3 | COL4A1"), "a kidney cohort names the Alport genes beside ours"
    assert not wants_supplements("COL4A1 expression rose in tumors. rs9515201 lies in COL4A2.")
    assert not wants_supplements("Nothing here.")


def test_table_rows_are_counted_and_unread_files_are_too():
    units, n_read, n_unread = ss.table_units([_member("a.csv", TABLE), _member("b.doc", "x"), _member("c.png", "x"),
                                              _member("d.csv", skip="member too large (9 bytes)")])
    assert units == ["15 | COL4A1 | c.3281G>A"] and (n_read, n_unread) == (1, 2)


def test_an_answer_is_remembered_and_a_failure_is_asked_again(tmp_path, monkeypatch):
    st = make_settings(tmp_path)
    st.cache_dir.mkdir(parents=True, exist_ok=True)
    asked = []
    bundles = {"PMC1": sup.Bundle("PMC1", 200, members=[_member("a.csv", TABLE)]),
               "PMC2": sup.Bundle("PMC2", skip_reason="listing HTTP 503"),
               "PMC3": sup.Bundle("PMC3", 200, members=[_member("a.csv", skip="fetch failed: x")]),
               "PMC4": sup.Bundle("PMC4", skip_reason="no media files")}

    def fetch(_c, pmcid, *, tables_only, **_k):
        assert tables_only
        asked.append(pmcid)
        return bundles[pmcid]

    monkeypatch.setattr(sup, "fetch_s3_bundle", fetch)
    for _ in range(2):
        cache = ss.ScanCache(st.supplement_scans)
        got = {p: ss.scan(None, cache, p, st) for p in bundles}
        assert got["PMC1"]["n_units"] == 1 and got["PMC2"] is None
        assert got["PMC3"]["n_files_unread"] == 1 and got["PMC4"]["n_units"] == 0
    assert asked == ["PMC1", "PMC2", "PMC3", "PMC4", "PMC2", "PMC3"], "only the two that failed in passing"
