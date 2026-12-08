"""Batch passes end to end against the fake client: one batch, replay, refusals, budget, resume."""

import json

from conftest import (
    cmd_args,
    make_paper_extraction,
    make_paper_row,
    make_settings,
    make_snapshot,
)

from col4a1a2 import cli, jsonl
from col4a1a2.extract.batch import BATCH_PRICE_FACTOR
from col4a1a2.extract.spend import tally


def _setup(tmp_path, monkeypatch, client, n=3):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(cli, "make_anthropic", lambda _st: client)
    st = make_settings(tmp_path)
    papers = [make_paper_row(str(i), text=f"TITLE: T{i}", triage={"keep": True}) for i in range(1, n + 1)]
    return st, make_snapshot(st, papers=papers)


def test_a_run_sends_one_batch_and_every_paper_lands(tmp_path, monkeypatch, fake_anthropic):
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client)
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert len(client.batches) == 1 and len(next(iter(client.batches.values()))) == 3
    assert all(c.get("batch") for c in client.calls), "no request went synchronously"
    assert sorted(r["pmid"] for r in jsonl.read(st.extractions)) == ["1", "2", "3"]
    sent = next(iter(client.batches.values()))[0]["params"]
    assert "fallbacks" not in sent and "betas" not in sent, "a batch request cannot carry fallbacks"

    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert len(client.batches) == 1, "a second run resumes from the ledger and sends nothing"


def test_a_refused_request_is_retried_synchronously_with_the_fallback(tmp_path, monkeypatch, fake_anthropic,
                                                                       fake_response):
    refusal = fake_response(parsed_output=None, stop_reason="refusal",
                            stop_details={"type": "refusal", "category": "bio"})
    client = fake_anthropic(refusal, default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client, n=1)
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    sync = [c for c in client.calls if not c.get("batch")]
    assert len(sync) == 1 and sync[0]["fallbacks"] == "default"
    rows = jsonl.read(st.extractions)
    assert len(rows) == 1 and not rows[0].get("error"), "the synchronous answer is the one stored"
    names = [p.name for p in st.responses_dir.rglob("*.response.json")]
    assert any("-batch-refusal." in n for n in names), "the refusal is kept, and paid for, on the books"


def test_an_errored_request_is_retried_synchronously(tmp_path, monkeypatch, fake_anthropic):
    client = fake_anthropic(default_output=make_paper_extraction(), raise_with=RuntimeError("boom"))
    st, snap = _setup(tmp_path, monkeypatch, client, n=1)

    def heal(*_a, **_k):  # the batch fails the request; the synchronous retry succeeds
        client.raise_with = None
    monkeypatch.setattr(cli, "passes", _after_first_flush(cli.passes, heal))
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert [r["pmid"] for r in jsonl.read(st.extractions)] == ["1"]
    assert [c for c in client.calls if not c.get("batch")], "the retry went synchronously"


def _after_first_flush(passes, hook):
    def wrapped(batch, client, archive, meter, body):
        flush = batch.flush

        def flush_then_hook(*a, **k):
            flush(*a, **k)
            hook()
        batch.flush = flush_then_hook
        return passes(batch, client, archive, meter, body)
    return wrapped


def test_the_budget_caps_the_batch_before_it_is_sent(tmp_path, monkeypatch, fake_anthropic, capsys):
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client)
    # Above zero, so the run collects; below one request's estimate, so nothing is sent.
    assert cli.cmd_extract(cmd_args(st, snap, budget_usd=1e-9)) == 0
    assert client.batches == {} and jsonl.read(st.extractions) == []
    assert "3 left for a later run" in capsys.readouterr().out


def test_a_killed_run_resumes_its_batch_instead_of_resubmitting(tmp_path, monkeypatch, fake_anthropic):
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client, n=2)
    real_results = client.messages.batches.results

    def die(_bid):
        raise KeyboardInterrupt
    client.messages.batches.results = die
    try:
        cli.cmd_extract(cmd_args(st, snap))
    except KeyboardInterrupt:
        pass
    assert jsonl.read(st.extractions) == [] and len(client.batches) == 1
    state = json.loads(next(st.batches_dir.glob("*.json")).read_text())
    assert not state["collected"]

    client.messages.batches.results = real_results
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert len(client.batches) == 1, "the in-flight batch was collected, not sent again"
    assert len(jsonl.read(st.extractions)) == 2


def test_batch_answers_are_tallied_at_half_price(tmp_path, monkeypatch, fake_anthropic, fake_response):
    client = fake_anthropic(fake_response(parsed_output=make_paper_extraction(), model="claude-opus-5-5"))
    st, snap = _setup(tmp_path, monkeypatch, client, n=1)
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    t = tally(st.responses_dir, st.curated_dir, st.price_for)
    archived = [r for r in t["rows"] if r["source"] == "archive"]
    price = st.price_for(archived[0]["model"])
    full = price.cost(**{k: archived[0][k] for k in ("input", "output", "cache_read", "cache_write")})
    assert full > 0 and archived[0]["usd"] == BATCH_PRICE_FACTOR * full
