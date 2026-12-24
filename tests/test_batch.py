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
from col4a1a2.digest import sha256_text
from col4a1a2.extract.batch import BATCH_PRICE_FACTOR
from col4a1a2.extract.challenge import PaperChallenge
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


def _kill_after_first_flush(monkeypatch):
    def die():
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "passes", _after_first_flush(cli.passes, die))


def _run_killed(st, snap, **over):
    try:
        cli.cmd_extract(cmd_args(st, snap, **over))
    except KeyboardInterrupt:
        pass


def test_a_failure_in_one_pass_is_recorded_once_while_other_papers_wait_on_a_batch(
        tmp_path, monkeypatch, fake_anthropic, fake_response):
    """Paper 1's archived answer is a refusal and replays in every pass; paper 2
    waits on a batch. Paper 1 fails once per run, not once per pass."""
    refusal = fake_response(parsed_output=None, stop_reason="refusal",
                            stop_details={"type": "refusal", "category": "bio"})
    client = fake_anthropic(refusal, refusal, default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client, n=2)
    assert cli.cmd_extract(cmd_args(st, snap, pmid=["1"])) == 0  # batch refuses, the synchronous retry too
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    failed = [r for r in jsonl.read(st.extractions) if r.get("error")]
    assert [r["pmid"] for r in failed] == ["1", "1"], "one failure row per run"
    ok = [r["pmid"] for r in jsonl.read(st.extractions) if not r.get("error")]
    assert ok == ["2"] and len(client.batches) == 2


def test_answers_already_paid_for_are_processed_with_a_budget_of_zero(tmp_path, monkeypatch, fake_anthropic,
                                                                      capsys):
    """A run killed after its batch was collected left answers in the archive.
    `--budget-usd 0` spends nothing and still processes every one of them."""
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client)
    _kill_after_first_flush(monkeypatch)
    _run_killed(st, snap)
    assert jsonl.read(st.extractions) == [] and len(client.batches) == 1
    monkeypatch.undo()
    _setup(tmp_path / "unused", monkeypatch, client)
    assert cli.cmd_extract(cmd_args(st, snap, budget_usd=0.0)) == 0
    assert len(jsonl.read(st.extractions)) == 3 and len(client.batches) == 1
    assert "$0.00 spent" in capsys.readouterr().out


def test_over_budget_a_closed_batch_replays_and_defers_nothing(tmp_path):
    from col4a1a2.extract import llm
    from col4a1a2.extract.batch import Batch, Deferred
    from col4a1a2.extract.schema import PaperExtraction

    archive = llm.ResponseArchive(tmp_path / "responses")
    batch = Batch(tmp_path / "batches", closed=True)
    archive.batch = batch
    kw = dict(site="extract", model="m", effort=None, max_tokens=10, system=[], request={},
              messages=[{"role": "user", "content": "x"}], output_format=PaperExtraction, fallbacks=False)
    try:
        llm.call(None, archive=archive, **kw)
        raise AssertionError("a closed batch let a call through")
    except Deferred:
        pass
    assert batch.pending == {}, "nothing is queued for a batch once the run is over budget"


def test_a_run_killed_while_collecting_neither_archives_nor_charges_twice(tmp_path, monkeypatch, fake_anthropic):
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client, n=2)
    real_results = client.messages.batches.results

    def one_then_die(bid):
        it = real_results(bid)
        yield next(it)
        raise KeyboardInterrupt
    client.messages.batches.results = one_then_die
    _run_killed(st, snap)
    assert len(list(st.responses_dir.rglob("*.response.json"))) == 1
    client.messages.batches.results = real_results
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert len(list(st.responses_dir.rglob("*.response.json"))) == 2, "the first answer was not archived again"
    assert len(jsonl.read(st.extractions)) == 2 and len(client.batches) == 1


def test_a_refusal_collected_before_a_kill_is_retried_synchronously_not_batched_again(
        tmp_path, monkeypatch, fake_anthropic, fake_response):
    refusal = fake_response(parsed_output=None, stop_reason="refusal",
                            stop_details={"type": "refusal", "category": "bio"})
    client = fake_anthropic(refusal, default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client, n=1)
    _kill_after_first_flush(monkeypatch)
    _run_killed(st, snap)
    [state] = [json.loads(p.read_text()) for p in st.batches_dir.glob("*.batch.json")]
    assert list(state["outcomes"].values()) == ["refused"]
    monkeypatch.undo()
    _setup(tmp_path / "unused", monkeypatch, client)
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert len(client.batches) == 1, "the refused request was not batched again"
    assert [c for c in client.calls if not c.get("batch")], "it went synchronously, with the fallback"
    assert [r.get("error") for r in jsonl.read(st.extractions)] == [None]


def test_a_batch_created_without_its_state_is_never_sent_again(tmp_path, monkeypatch, fake_anthropic, capsys):
    """Killed between creating a batch and saving its state: the marker stays,
    and the requests it names wait for a person rather than being paid twice."""
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client, n=2)
    real_create = client.messages.batches.create

    def create_then_die(**kw):
        real_create(**kw)
        raise KeyboardInterrupt
    client.messages.batches.create = create_then_die
    _run_killed(st, snap)
    assert len(list(st.batches_dir.glob("*.submitting.json"))) == 1
    assert not list(st.batches_dir.glob("*.batch.json"))
    client.messages.batches.create = real_create
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert len(client.batches) == 1 and jsonl.read(st.extractions) == []
    assert "2 left for a later run" in capsys.readouterr().out


def test_a_state_from_before_the_schema_is_read_and_renamed(tmp_path):
    """Shaped like the seven state files the December runs left."""
    from col4a1a2 import schemas
    from col4a1a2.extract import llm
    from col4a1a2.extract.batch import Batch

    d = tmp_path / "batches"
    d.mkdir()
    req = {"digest": "ab" * 32, "site": "extract", "requested_model": "claude-opus-5-5", "effort": "high",
           "max_tokens": 64000, "request": {"prompt_version": "v1", "pmid": "1", "input_sha256": "cd" * 32}}
    legacy = {"id": "msgbatch_01", "created_at": "2026-12-04T05:42:46.431586+00:00", "collected": True,
              "requests": {req["digest"]: req}, "collected_at": "2026-12-04T06:00:00+00:00"}
    (d / "msgbatch_01.json").write_text(json.dumps(legacy, indent=1))
    batch = Batch(d)
    batch.collect_all(None, llm.ResponseArchive(tmp_path / "r"), None)
    assert [p.name for p in d.iterdir()] == ["msgbatch_01.batch.json"]
    schemas.validate(d / "msgbatch_01.batch.json", json.loads((d / "msgbatch_01.batch.json").read_text()))


def test_a_batch_past_its_results_window_is_marked_and_its_requests_batched_again(tmp_path, monkeypatch,
                                                                                    fake_anthropic):
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client, n=1)
    _kill_after_first_flush(monkeypatch)
    real_results = client.messages.batches.results

    def die(_bid):
        raise KeyboardInterrupt
    client.messages.batches.results = die
    _run_killed(st, snap)
    [path] = st.batches_dir.glob("*.batch.json")
    state = json.loads(path.read_text())
    path.write_text(json.dumps({**state, "created_at": "2026-01-01T00:00:00+00:00"}))
    monkeypatch.undo()
    _setup(tmp_path / "unused", monkeypatch, client)
    client.messages.batches.results = real_results
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert json.loads(path.read_text())["results_expired"] is True
    assert len(client.batches) == 2 and len(jsonl.read(st.extractions)) == 1


def test_a_large_batch_is_split(tmp_path, monkeypatch, fake_anthropic):
    from col4a1a2.extract import batch as batch_mod

    monkeypatch.setattr(batch_mod, "MAX_REQUESTS", 2)
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client, n=3)
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    assert sorted(len(v) for v in client.batches.values()) == [1, 2]
    assert len(jsonl.read(st.extractions)) == 3


def test_a_batch_needs_an_archive_on_disk(tmp_path):
    import pytest

    from col4a1a2.extract import llm
    from col4a1a2.extract.batch import Batch, passes

    with pytest.raises(ValueError, match="archive"):
        passes(Batch(tmp_path), None, llm.ResponseArchive(None), None, lambda: None)


def test_limit_is_the_next_papers_that_need_a_call(tmp_path, monkeypatch, fake_anthropic, capsys):
    """Sliced before the already-done skip, a second `--limit 1` picked the
    first paper again, found it done and did nothing."""
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client)
    for done in (["1"], ["1", "2"], ["1", "2", "3"], ["1", "2", "3"]):
        assert cli.cmd_extract(cmd_args(st, snap, limit=1)) == 0
        assert sorted(r["pmid"] for r in jsonl.read(st.extractions)) == done
    totals = [x for x in capsys.readouterr().out.splitlines() if x.startswith("3 papers: ")]
    # Every paper is in exactly one count, whatever the limit left out.
    assert totals[0].startswith("3 papers: 1 extracted, 0 already done, 0 failed, 2 left for a later run")
    assert totals[-1].startswith("3 papers: 0 extracted, 3 already done, 0 failed, $")


def test_limit_on_challenges_is_the_next_papers_that_need_a_review(tmp_path, monkeypatch, fake_anthropic, capsys):
    client = fake_anthropic(default_output=make_paper_extraction())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(cli, "make_anthropic", lambda _st: client)
    st = make_settings(tmp_path)
    snap = make_snapshot(st, papers=[make_paper_row(str(i), text=f"TITLE: T{i}", text_sha256=sha256_text(f"TITLE: T{i}"))
                                     for i in (1, 2, 3)])
    assert cli.cmd_extract(cmd_args(st, snap)) == 0
    client.default_output = PaperChallenge(pmid="", verdicts=[], duplicate_record_keys=[], missed_variants=[],
                                           notes="")
    challenges = st.curated_dir / "challenges.jsonl"
    for n in (1, 2, 3, 3):
        assert cli.cmd_challenge(cmd_args(st, snap, limit=1)) == 0
        assert len({r["pmid"] for r in jsonl.read(challenges)}) == n
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith(
        "3 papers: 0 challenged, 3 already done, 0 failed, $")


def test_a_batch_the_api_refuses_leaves_no_marker(tmp_path, monkeypatch, fake_anthropic):
    """No credit: the API answered, so no batch exists and the requests need no person's check."""
    client = fake_anthropic(default_output=make_paper_extraction())
    st, snap = _setup(tmp_path, monkeypatch, client, n=2)
    real_create = client.messages.batches.create

    class Refused(Exception):
        status_code = 400

    def refuse(**kw):
        raise Refused("credit balance is too low")
    client.messages.batches.create = refuse
    import pytest

    with pytest.raises(Refused):
        cli.cmd_extract(cmd_args(st, snap))
    assert not list(st.batches_dir.glob("*.submitting.json"))
    client.messages.batches.create = real_create
    assert cli.cmd_extract(cmd_args(st, snap)) == 0 and len(jsonl.read(st.extractions)) == 2
