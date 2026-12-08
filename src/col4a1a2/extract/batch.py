"""Claude calls through the Message Batches API, at half price.

Nothing waits on these answers, so every verb that calls Claude for a whole
backlog runs in passes over the same loop, with a `Batch` attached to the
response archive:

1. A collecting pass. `llm.call` answers what the archive already holds and
   records every other request here instead of sending it, raising
   `Deferred`. The verb skips that paper for this pass and writes nothing
   for it.
2. The recorded requests go out as one batch. The run polls until it ends,
   then archives each answer under the digest the synchronous call would have
   had, so the next pass replays it from disk like any other archived answer.
3. Another pass. Papers whose answers came back are processed as usual. The
   loop ends on a pass that defers nothing new.

A batch request cannot carry `fallbacks`, so a refusal comes back as a
refusal. It is archived under its own digest, which keeps its cost on the
books but never answers the synchronous request; the digest is marked tried,
and the next pass sends that one request synchronously, with the fallback.
An errored or expired request is tried synchronously the same way.

`--budget-usd` caps a batch before it is sent: each request is priced from
its length and from what calls at the same site have produced before, at
half the model's rates, and requests past the cap stay unsent and unprocessed
for a later run. What a batch actually cost is charged to the run's
`SpendMeter` when its results are archived.

State for an in-flight batch is written to `<batches_dir>/<id>.json` before
polling starts, so a run killed while waiting does not resubmit: the next run
that collects any of the same requests finds the state file and resumes
polling that batch instead. Results stay available for 29 days.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("col4a1a2")

# A batch's results are billed at this fraction of the model's standard rates.
BATCH_PRICE_FACTOR = 0.5
POLL_SECONDS = 30.0
# Characters per input token, for pricing a request before it is sent. Low on
# purpose: an estimate that errs high keeps a batch inside its budget.
CHARS_PER_TOKEN = 3.0


class Deferred(BaseException):
    """This call is waiting on a batch; skip the paper for this pass.

    A BaseException so the verbs' error handlers, which record failures,
    never mistake it for one.
    """


@dataclass
class Pending:
    digest: str          # the synchronous request's digest, which the answer is archived under
    params: dict         # the request as the batch sends it: no betas, no fallbacks
    site: str
    requested_model: str
    effort: str | None
    max_tokens: int
    request: dict        # the summary `llm.call` archives in place of the text


@dataclass
class Batch:
    """The requests one run defers, and what became of them."""

    state_dir: Path
    poll_seconds: float = POLL_SECONDS
    pending: dict[str, Pending] = field(default_factory=dict)
    answered: set[str] = field(default_factory=set)    # archived this run: replay even under refresh
    tried: set[str] = field(default_factory=set)       # sent and not answered: call synchronously
    unsent: set[str] = field(default_factory=set)      # over budget: skip until a later run
    sent: int = 0
    refused: int = 0
    failed: int = 0

    def defer(self, p: Pending) -> None:
        self.pending.setdefault(p.digest, p)
        raise Deferred(p.digest)

    def skip(self, digest: str) -> None:
        raise Deferred(digest)

    # ------------------------------------------------------------ sending

    def estimate(self, p: Pending, price_for, archive) -> float | None:
        price = price_for(p.requested_model)
        if price is None:
            return None
        chars = len(json.dumps(p.params.get("system"))) + len(json.dumps(p.params.get("messages")))
        out = archive.mean_output(p.site, p.requested_model) or p.max_tokens / 4
        return BATCH_PRICE_FACTOR * price.cost(input=int(chars / CHARS_PER_TOKEN), output=int(out),
                                               cache_read=0, cache_write=0)

    def flush(self, client: Any, archive, meter) -> None:
        """Send what was collected, wait for it, and archive the answers."""
        todo, self.pending = self.pending, {}
        resumed = self._resume(todo)
        for state in resumed:
            self._wait_and_collect(client, archive, meter, state)
        todo = {d: p for d, p in todo.items() if d not in self.answered and d not in self.tried}
        if not todo:
            return
        chosen, cost = [], 0.0
        for d, p in todo.items():
            est = self.estimate(p, meter.price_for, archive)
            if meter.budget_usd is not None and (est is None or meter.spent + cost + est > meter.budget_usd):
                self.unsent.add(d)
                continue
            chosen.append(p)
            cost += est or 0.0
        if self.unsent:
            log.warning("budget: %d requests left unsent (estimated cost would pass $%.2f)",
                        len(self.unsent), meter.budget_usd)
        if not chosen:
            return
        log.info("sending a batch of %d requests (estimated $%.2f at batch prices)", len(chosen), cost)
        batch = client.messages.batches.create(
            requests=[{"custom_id": p.digest, "params": p.params} for p in chosen])
        state = {"id": batch.id, "created_at": _now(), "collected": False,
                 "requests": {p.digest: _meta(p) for p in chosen}}
        self._save(state)
        self.sent += len(chosen)
        self._wait_and_collect(client, archive, meter, state)

    def _resume(self, todo: dict[str, Pending]) -> list[dict]:
        out = []
        if not self.state_dir.exists():
            return out
        for path in sorted(self.state_dir.glob("*.json")):
            state = json.loads(path.read_text(encoding="utf-8"))
            if not state["collected"] and set(state["requests"]) & set(todo):
                log.info("resuming batch %s from %s", state["id"], path)
                out.append(state)
        return out

    def _wait_and_collect(self, client: Any, archive, meter, state: dict) -> None:
        while True:
            b = client.messages.batches.retrieve(state["id"])
            if b.processing_status == "ended":
                break
            counts = getattr(b, "request_counts", None)
            log.info("batch %s: %s%s", state["id"], b.processing_status,
                     f" ({counts.succeeded} done, {counts.processing} processing)" if counts else "")
            time.sleep(self.poll_seconds)
        mark = len(archive.paid)
        for res in client.messages.batches.results(state["id"]):
            meta = state["requests"].get(res.custom_id)
            if meta is None:
                continue
            kind = res.result.type
            if kind != "succeeded":
                log.warning("batch request %s %s; it will be sent synchronously", res.custom_id[:12], kind)
                self.failed += 1
                self.tried.add(meta["digest"])
                continue
            raw = res.result.message.model_dump(mode="json", warnings=False)
            refused = raw.get("stop_reason") == "refusal"
            archive.put({"digest": meta["digest"] + "-batch-refusal" if refused else meta["digest"],
                         "written_at": _now(), "site": meta["site"],
                         "requested_model": meta["requested_model"], "effort": meta["effort"],
                         "max_tokens": meta["max_tokens"], "betas": [], "batch_id": state["id"],
                         "request": meta["request"], "response": raw})
            if refused:
                self.refused += 1
                self.tried.add(meta["digest"])
            else:
                self.answered.add(meta["digest"])
        for attempts in archive.paid[mark:]:
            meter.charge(attempts)
        state["collected"] = True
        state["collected_at"] = _now()
        self._save(state)

    def _save(self, state: dict) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        path = self.state_dir / f"{state['id']}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        tmp.replace(path)

    def summary(self) -> str:
        return (f"batch: {self.sent} sent, {len(self.answered)} answered, {self.refused} refused, "
                f"{self.failed} failed, {len(self.unsent)} unsent over budget")


def passes(batch: Batch, client: Any, archive, meter, body) -> Any:
    """Run `body()` until a pass defers nothing new; return the last pass's result."""
    archive.batch = batch
    try:
        n = 0
        while True:
            n += 1
            result = body()
            if not batch.pending:
                if batch.sent:
                    log.info(batch.summary())
                return result
            log.info("pass %d deferred %d requests to a batch", n, len(batch.pending))
            batch.flush(client, archive, meter)
    finally:
        archive.batch = None


def _meta(p: Pending) -> dict:
    return {"digest": p.digest, "site": p.site, "requested_model": p.requested_model,
            "effort": p.effort, "max_tokens": p.max_tokens, "request": p.request}


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()
