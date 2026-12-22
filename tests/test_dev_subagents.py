"""`col4a1a2-dev subagents`: prompts out, answers back as comparison rows that never count."""

from conftest import (
    cmd_args,
    make_extraction_row,
    make_paper_extraction,
    make_paper_row,
    make_settings,
    make_snapshot,
    make_variant,
)

from col4a1a2 import jsonl
from col4a1a2.config import REPO
from col4a1a2.dev import subagents
from col4a1a2.extract import rows as rows_mod
from col4a1a2.extract.challenge import PaperChallenge, RecordVerdict, Verdict
from col4a1a2.extract.rows import latest_extractions
from col4a1a2.ledger import Ledger


def _args(st, snap, **over):
    return cmd_args(st, snap, **{"label": subagents.DEFAULT_LABEL, "served_model": "claude-opus-5-5",
                                 "of_model": None, "records": "any", **over})


def test_exported_inputs_are_the_backlog_and_imports_stay_out_of_the_curated_logs(tmp_path):
    """An answer from outside the API is grounded and kept under data/validation/:
    never current, never in the curated logs, and the ledger never hears of it."""
    st = make_settings(tmp_path)
    snap = make_snapshot(st, papers=[make_paper_row("1", text="TITLE: T", triage={"keep": True})])
    out = tmp_path / "work"
    assert subagents.export_extractions(_args(st, snap), st, snap, out) == 0
    assert (out / "in" / "1.txt").read_text().startswith("PMID: 1")
    assert (out / "system.md").exists() and (out / "schema.json").exists()

    (out / "out" / "1.json").write_text(make_paper_extraction().model_dump_json())
    assert subagents.import_extractions(_args(st, snap, src=str(out / "out")), st, snap) == 0
    assert subagents.import_extractions(_args(st, snap, src=str(out / "out")), st, snap) == 0, "re-import: no-op"
    dest = subagents.comparison_path(st, subagents.DEFAULT_LABEL, subagents.EXTRACTIONS)
    rows = jsonl.read(dest)
    assert [(r["requested_model"], r["model"]) for r in rows] == [(subagents.DEFAULT_LABEL, "claude-opus-5-5")]
    assert rows[0]["grounding"]["total"] == 0 and "usage" not in rows[0]
    assert not st.extractions.exists() and latest_extractions(st.extractions, st.extract_model) == []
    assert not [e for e in Ledger(st.curated_dir / "ledger.jsonl").rows if e.get("stage") == "extracted"]

    subagents.export_extractions(_args(st, snap), st, snap, tmp_path / "again")
    assert not list((tmp_path / "again" / "in").iterdir()), "an imported paper is no longer exported"


def test_an_import_naming_another_paper_or_the_configured_model_is_refused(tmp_path):
    st = make_settings(tmp_path)
    snap = make_snapshot(st, papers=[make_paper_row("1", text="TITLE: T", triage={"keep": True})])
    src = tmp_path / "out"
    src.mkdir()
    (src / "1.json").write_text(make_paper_extraction(pmid="2").model_dump_json())
    assert subagents.import_extractions(_args(st, snap, src=str(src)), st, snap) == 1
    assert subagents.import_extractions(_args(st, snap, src=str(src), label=st.extract_model), st, snap) == 2
    assert jsonl.read(subagents.comparison_path(st, subagents.DEFAULT_LABEL, subagents.EXTRACTIONS)) == []


def test_an_imported_review_is_checked_and_never_counts_toward_confidence(tmp_path):
    """A review answered outside the API is checked like any other, kept under
    its own label outside the curated logs, and invisible to the configured model."""
    st = make_settings(tmp_path)
    ex = make_extraction_row("1", variants=[make_variant()], requested_model=st.extract_model)
    snap = make_snapshot(st, papers=[make_paper_row("1", text="The cohort had two families.")], extractions=[ex])
    out = tmp_path / "work"
    assert subagents.export_challenges(_args(st, snap), st, snap, out) == 0
    assert "RECORDS TO REVIEW (1)" in (out / "in" / "1.txt").read_text()

    key = rows_mod.review_records(jsonl.read(st.extractions)[0])[0]["record_key"]
    ch = PaperChallenge(pmid="1", verdicts=[RecordVerdict(record_key=key, verdict=Verdict.disputed,
                                                          fields_contradicted=["n_probands"], explanation="e",
                                                          refuting_quote="The cohort had three families.")])
    (out / "out" / "1.json").write_text(ch.model_dump_json())
    assert subagents.import_challenges(_args(st, snap, src=str(out / "out")), st, snap) == 0
    assert not (st.curated_dir / "challenges.jsonl").exists()
    [row] = jsonl.read(subagents.comparison_path(st, subagents.DEFAULT_LABEL, subagents.CHALLENGES))
    assert row["requested_model"] == subagents.DEFAULT_LABEL and row["usage"] is None
    assert row["report"]["n_fabricated"] == 1, "an invented refutation is counted, not believed"
    assert rows_mod.current_challenges([row], st.extract_model) == {}

    subagents.export_challenges(_args(st, snap), st, snap, tmp_path / "again")
    assert not list((tmp_path / "again" / "in").iterdir()), "a reviewed paper is no longer exported"
    assert subagents.import_challenges(_args(st, snap, src=str(out / "out"), label=st.extract_model), st, snap) == 2


def test_export_refuses_a_directory_inside_the_repository_outside_data(tmp_path):
    assert subagents.safe_out(REPO / "docs" / "prompts") is None
    assert subagents.safe_out(REPO / "data" / "cache" / "prompts") is not None
    assert subagents.safe_out(tmp_path) == tmp_path.resolve()


def test_the_gate_needs_the_minimum_and_every_record_reviewed(tmp_path):
    run_a = {"k1": "upheld", "k2": "unverifiable", "k3": "upheld"}
    run_b = {"k1": "upheld", "k2": "upheld", "k3": "upheld"}
    ok, lines = subagents.gate({"k1": "upheld", "k2": "upheld", "k3": "disputed"}, [run_a, run_b], 2)
    assert ok and "matches a subagent run on 2 of 3" in lines[1] and "k3" in lines[2]
    assert not subagents.gate({"k1": "upheld", "k2": "upheld", "k3": "disputed"}, [run_a, run_b], 3)[0]
    assert not subagents.gate({"k1": "upheld", "k2": "upheld"}, [run_a, run_b], 2)[0], "a record not reviewed fails"
    # A record neither the API nor a later run has is a miss, not an agreement on nothing.
    _, lines = subagents.gate({"k1": "upheld", "k2": "upheld"}, [run_a, {"k1": "upheld", "k2": "upheld"}], 2)
    assert "matches a subagent run on 2 of 3" in lines[1]

    run = tmp_path / "run"
    run.mkdir()
    ch = PaperChallenge(pmid="1", verdicts=[RecordVerdict(record_key="1:0:ab", verdict=Verdict.upheld, explanation="e")])
    (run / "1.json").write_text(ch.model_dump_json())
    assert subagents.run_verdicts(run) == {"1:0:ab": "upheld"}
    work = tmp_path / "work"
    (work / "out").mkdir(parents=True)
    (work / "out" / "1.json").write_text(ch.model_dump_json())
    assert subagents.run_verdicts(work) == {"1:0:ab": "upheld"}, "the directory export made, answers in out/"
