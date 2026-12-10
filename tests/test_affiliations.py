"""First-author countries: derived rows only, appended on change, never from a filled-in record."""

import json

from conftest import cmd_args, make_settings

from col4a1a2 import affiliations, cli, geo, jsonl, schemas
from col4a1a2.ledger import Ledger

A = "Dept of A, Univ of B, Testville, Spain. Electronic address: someone@example.org."


def _log(st):
    return affiliations.AffiliationLog(st.affiliations)


def test_affiliation_log_keeps_no_raw_string_and_appends_only_on_change(tmp_path):
    st = make_settings(tmp_path)
    c = affiliations.record(_log(st), [("1", A, "europepmc"), ("2", "", "europepmc"),
                                        ("3", "Dept of A, Univ of B, Testvil", "europepmc"),
                                        ("4", None, "pubtator_only")], what="t")
    assert (c["asked"], c["resolved"], c["unresolved"], c["no_affiliation"], c["not_looked_up"]) == (3, 1, 1, 1, 1)
    text = st.affiliations.read_text()
    assert "@" not in text and "Univ of B" not in text, "only the derived country and its words are tracked"
    rows = {r["pmid"]: r for r in jsonl.read(st.affiliations)}
    assert set(rows) == {"1", "2", "3"}, "a filled-in record is not looked up, never 'no affiliation'"
    assert (rows["1"]["country"], rows["1"]["matched"], rows["1"]["status"]) == ("ES", "Spain", "resolved")
    for r in rows.values():
        schemas.validate(st.affiliations, r)

    again = affiliations.record(_log(st), [("1", A, "europepmc"), ("2", "", "europepmc")], what="t")
    assert again["appended"] == 0 and again["unchanged"] == 2
    lost = affiliations.record(_log(st), [("1", "", "europepmc")], what="t")
    assert lost["appended"] == 0 and lost["kept_resolved"] == 1, "an empty record does not erase a country"
    moved = affiliations.record(_log(st), [("1", "Dept of A, Univ of B, Testville, Portugal", "europepmc")], what="t")
    assert moved["appended"] == 1 and _log(st).current()["1"]["country"] == "PT"


def test_a_new_resolver_version_appends_beside_the_old(tmp_path, monkeypatch):
    st = make_settings(tmp_path)
    monkeypatch.setattr(geo, "GEO_RESOLVER_VERSION", "1")
    affiliations.record(_log(st), [("1", A, "europepmc")], what="t")
    monkeypatch.setattr(geo, "GEO_RESOLVER_VERSION", "2")
    affiliations.record(_log(st), [("1", A, "europepmc")], what="t")
    assert sorted(r["geo_version"] for r in jsonl.read(st.affiliations)) == ["1", "2"]


def test_the_backfill_reads_the_newest_snapshot_offline(tmp_path):
    st = make_settings(tmp_path)
    led = Ledger(st.curated_dir / "ledger.jsonl")
    for pmid in ("1", "2", "3", "9"):
        led.record(identity=pmid, pmid=pmid, stage="candidate")
    old, new = st.snapshot_root / "2026-01-01", st.snapshot_root / "2026-02-01"
    old.mkdir(parents=True), new.mkdir(parents=True)
    (old / "papers.jsonl").write_text("\n".join(json.dumps(r) for r in (
        {"pmid": "1", "affiliation": "X, Testville, Italy", "pub_year": "2020"},
        {"pmid": "4", "affiliation": "X, Testville, Chile", "metadata_source": "europepmc"},
        {"pmid": "5", "affiliation": A, "pub_year": "2020"})) + "\n")
    (new / "papers.jsonl").write_text("\n".join(json.dumps(r) for r in (
        {"pmid": "1", "affiliation": A, "pub_year": "2020"},
        {"pmid": "2", "affiliation": None, "pub_year": None},                       # a fill-in, by its shape
        {"pmid": "3", "affiliation": None, "metadata_source": "europepmc"},
        {"pmid": "4", "affiliation": None, "metadata_source": "pubtator"})) + "\n" + '{"pmid": "9", "affil')
    found = affiliations.snapshot_papers(st.snapshot_root, {"1", "2", "3", "4", "9"})
    assert found == {"1": (A, "europepmc"), "2": (None, None), "3": (None, "europepmc"),
                     "4": ("X, Testville, Chile", "europepmc")}, "a later fill-in never hides Europe PMC's record"
    assert cli.cmd_affiliations(cmd_args(st)) == 0
    rows = {r["pmid"]: r for r in jsonl.read(st.affiliations)}
    assert {p: r["status"] for p, r in rows.items()} == {"1": "resolved", "3": "no_affiliation"}
    assert rows["1"]["country"] == "ES", "the newest snapshot holding a paper wins; 5 is not a ledger paper"
    assert "papers affiliations" in cli.WRITING_VERBS


def test_fetch_records_countries_and_counts_them_in_the_manifest(tmp_path, monkeypatch):
    from test_fetch_cmd import _fetch

    st, _snap, manifest, _ledger = _fetch(tmp_path, monkeypatch, date_from=None, date_to=None)
    rows = {r["pmid"]: r for r in jsonl.read(st.affiliations)}
    # 10, 20 and 30 came from Europe PMC with no affiliation; 40 was filled in.
    assert set(rows) == {"10", "20", "30"} and {r["status"] for r in rows.values()} == {"no_affiliation"}
    assert manifest["affiliations"]["not_looked_up"] == 1 and manifest["affiliations"]["asked"] == 3
