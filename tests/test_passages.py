"""Triage on gene passages (`extract/passages.py`), offline: which text is shown to the model."""

from col4a1a2.extract.passages import MAX_CHARS, names_no_gene, passages

TEXT = """# Results
We sequenced 40 patients. One had a COL4A1 change. Her brother had it too. He is well.
[TABLE] Table 2. Variants found
Case | Gene | Chr. pos | Change
7 | TSC2 | 16 | c.10A>G
8 | COL4A1 | 13 | c.2317G>A (p.Gly773Arg)
9 | COL4A2 | 13 | c.100G>A
"""


def test_a_table_is_one_passage_with_its_whole_header_and_comes_before_prose_without_a_variant():
    table, prose = passages(TEXT)
    assert table.splitlines()[:2] == ["[TABLE] Table 2. Variants found", "Case | Gene | Chr. pos | Change"]
    assert table.count("Table 2") == 1 and "p.Gly773Arg" in table and "c.100G>A" in table
    assert prose == "[Results] We sequenced 40 patients. One had a COL4A1 change. Her brother had it too."


def test_passages_are_capped_and_a_long_one_is_cut_around_the_gene():
    assert sum(map(len, passages("\n".join(f"Patient {i} has COL4A2 {'x' * 80}." for i in range(500))))) <= MAX_CHARS + 50
    (only,) = passages("a" * 5000 + " COL4A1 " + "b" * 5000)
    assert "COL4A1" in only and len(only) < 1000


def test_a_paper_naming_the_gene_another_way_is_not_dropped():
    assert names_no_gene("A TSC2 cohort.")
    assert not names_no_gene("A family with HANAC syndrome.")
    assert not names_no_gene("Col4a1 mice.")


def test_past_the_budget_an_unanswered_question_is_not_asked(tmp_path):
    import pytest

    from col4a1a2.extract.llm import Policy, ResponseArchive
    from col4a1a2.extract.passages import OverBudget, Unpaid, ask

    with pytest.raises(Unpaid):
        ask(OverBudget(), {"title": "T"}, ["COL4A1 row"], Policy("claude-haiku-5-5", "low", ResponseArchive(tmp_path)))
