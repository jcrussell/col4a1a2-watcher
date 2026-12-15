"""The developer command. Offline: no verb is actually run, since several spend
money; this only checks the dispatcher and that every verb is importable."""

import importlib

from col4a1a2.dev import VERBS, main


def test_help_lists_every_verb(capsys):
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    for verb in VERBS:
        assert verb in out


def test_no_arguments_prints_usage_and_fails(capsys):
    assert main([]) == 2
    assert "usage" in capsys.readouterr().out


def test_unknown_verb_is_rejected(capsys):
    assert main(["frobnicate"]) == 2
    assert "unknown verb" in capsys.readouterr().err


def test_every_verb_exposes_main_taking_argv():
    for verb in VERBS:
        mod = importlib.import_module(f"col4a1a2.dev.{verb}")
        assert callable(mod.main), verb
        assert mod.__doc__, f"{verb} has no docstring, so --help would show nothing"


def test_probe_with_bad_arguments_prints_usage_without_calling_the_api(capsys):
    assert main(["probe"]) == 2
    assert "probe" in capsys.readouterr().out


def test_opencopies_puts_each_paper_in_its_most_accessible_class_and_counts_every_one():
    from collections import Counter

    from col4a1a2.dev.opencopies import CLASSES, classify, tally

    def links(*pairs):
        return [{"site": s, "availability": a} for s, a in pairs]

    assert classify(links(("DOI", "S"), ("Unpaywall", "OA"), ("PubMedCentral", "F"))) == "epmc_free"
    assert classify(links(("Europe_PMC", "OA"), ("Europe_PMC", "F"))) == "epmc_open"
    assert classify(links(("DOI", "S"), ("Unpaywall", "F"))) == "unpaywall_free"
    assert classify(links(("DOI", "F"))) == "other_free"
    assert classify(links(("DOI", "S"))) == "subscription"
    assert classify([]) == "no_link" and classify(None) == "not_found"

    rows = tally(["1", "2", "3", "4"], {"1": links(("Unpaywall", "OA")), "2": links(("DOI", "S")), "3": []},
                 Counter({"1": 2, "4": 1}))
    by = {r["class"]: r for r in rows}
    assert [r["class"] for r in rows] == [k for k, _ in CLASSES]
    assert sum(r["papers"] for r in rows) == 4, "asked against answered: the paper not returned is counted"
    assert by["unpaywall_open"] == {"class": "unpaywall_open", "label": by["unpaywall_open"]["label"],
                                    "papers": 1, "with_records": 1, "records": 2}
    assert by["not_found"]["papers"] == 1 and by["not_found"]["records"] == 1


def test_opencopies_help_makes_no_request(capsys):
    assert main(["opencopies", "--help"]) == 0
    assert "open copy" in capsys.readouterr().out


def test_help_on_a_verb_that_writes_or_asks_prints_usage_and_does_nothing(tmp_path, monkeypatch, capsys):
    from col4a1a2.dev import citations, fixtures, schemas

    monkeypatch.setattr(fixtures, "FIX", tmp_path / "fixtures")
    monkeypatch.setattr(schemas, "OUT", tmp_path / "schemas")
    monkeypatch.setattr(citations, "make_client", lambda *_: (_ for _ in ()).throw(AssertionError("asked")))
    for mod in (citations, fixtures, schemas):
        assert mod.main(["--help"]) == 0
        assert mod.__doc__.splitlines()[0] in capsys.readouterr().out
    assert not list(tmp_path.iterdir()), "nothing written"
