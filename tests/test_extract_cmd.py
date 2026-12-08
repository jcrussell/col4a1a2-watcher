"""`cmd_extract` end to end against a fake client: resume, models, archive."""

from conftest import cmd_args, make_paper_extraction, make_paper_row, make_settings, make_snapshot

from col4a1a2 import cli, jsonl
from col4a1a2.extract.rows import latest_extractions
from col4a1a2.ledger import Ledger


def _setup(tmp_path, monkeypatch, client):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(cli, "make_anthropic", lambda _st: client)
    st = make_settings(tmp_path)
    snap = make_snapshot(st, papers=[make_paper_row("1", text="TITLE: T", triage={"keep": True})])
    return st, snap


def test_a_second_model_extracts_alongside_and_leaves_the_ledger_alone(tmp_path, monkeypatch, fake_anthropic):
    """The resume key names the model, so `--model X` does not take the
    configured model's rows as its own and skip every paper."""
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client)
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert len(client.calls) == 1, "the configured model resumes"

    assert cli.cmd_extract(cmd_args(st, snap, model="other-model")) == 0
    assert len(client.calls) == 2, "a second model must run, not skip"
    rows = jsonl.read(st.extractions)
    assert [r["requested_model"] for r in rows] == [st.extract_model, "other-model"]
    events = [e for e in Ledger(st.curated_dir / "ledger.jsonl").rows if e.get("stage") == "extracted"]
    assert [e["requested_model"] for e in events] == [st.extract_model], \
        "the ledger tracks the configured model only"


def test_no_llm_cache_calls_again_and_the_new_row_is_current(tmp_path, monkeypatch, fake_anthropic):
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client)
    cli.cmd_extract(cmd_args(st, snap))
    cli.cmd_extract(cmd_args(st, snap, no_llm_cache=True))
    assert len(client.calls) == 2
    rows = jsonl.read(st.extractions)
    current = latest_extractions(st.extractions, st.extract_model)
    assert current[0]["written_at"] == max(r["written_at"] for r in rows)
    assert len(list(st.responses_dir.glob("*/*.response.json"))) == 2


def test_an_archived_answer_is_replayed_and_not_billed(tmp_path, monkeypatch, fake_anthropic, capsys):
    """Losing the extraction row but keeping the archive costs nothing to redo."""
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client)
    cli.cmd_extract(cmd_args(st, snap))
    st.extractions.unlink()
    (st.curated_dir / "ledger.jsonl").unlink()
    capsys.readouterr()
    cli.cmd_extract(cmd_args(st, snap))
    assert len(client.calls) == 1, "replayed from the archive"
    assert "$0.00 spent" in capsys.readouterr().out


def _import_args(st, snap, src, **over):
    return cmd_args(st, snap, **{"src": str(src), "label": "claude-code-subagent",
                                 "served_model": "claude-opus-5-5", "out": None, **over})


def test_exported_inputs_are_the_backlog_and_imports_stay_out_of_the_table(tmp_path, monkeypatch, fake_anthropic):
    """An answer from outside the API is grounded and stored as a comparison
    model: it never becomes current, and the ledger never hears of it."""
    st, snap = _setup(tmp_path, monkeypatch, fake_anthropic())
    out = tmp_path / "work"
    assert cli.cmd_export_inputs(_import_args(st, snap, None, out=str(out))) == 0
    assert (out / "in" / "1.txt").read_text().startswith("PMID: 1")
    assert (out / "system.md").exists() and (out / "schema.json").exists()

    (out / "out" / "1.json").write_text(make_paper_extraction().model_dump_json())
    assert cli.cmd_import_extractions(_import_args(st, snap, out / "out")) == 0
    assert cli.cmd_import_extractions(_import_args(st, snap, out / "out")) == 0, "a re-import is a no-op"
    rows = jsonl.read(st.extractions)
    assert [(r["requested_model"], r["model"]) for r in rows] == [("claude-code-subagent", "claude-opus-5-5")]
    assert rows[0]["grounding"]["total"] == 0 and "usage" not in rows[0]
    assert latest_extractions(st.extractions, st.extract_model) == []
    assert not [e for e in Ledger(st.curated_dir / "ledger.jsonl").rows if e.get("stage") == "extracted"]

    cli.cmd_export_inputs(_import_args(st, snap, None, out=str(tmp_path / "again")))
    assert not list((tmp_path / "again" / "in").iterdir()), "an imported paper is no longer exported"


def test_an_import_naming_another_paper_or_the_configured_model_is_refused(tmp_path, monkeypatch, fake_anthropic):
    st, snap = _setup(tmp_path, monkeypatch, fake_anthropic())
    src = tmp_path / "out"
    src.mkdir()
    (src / "1.json").write_text(make_paper_extraction(pmid="2").model_dump_json())
    assert cli.cmd_import_extractions(_import_args(st, snap, src)) == 1
    assert cli.cmd_import_extractions(_import_args(st, snap, src, label=st.extract_model)) == 2
    assert not st.extractions.exists() or jsonl.read(st.extractions) == []
