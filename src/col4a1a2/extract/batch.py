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
its length and from what calls at the same site, model and effort have
produced before, at half the model's rates, and requests past the cap stay
unsent and unprocessed for a later run. What a batch actually cost is charged
to the run's `SpendMeter` when its results are archived. Once the run is over
its budget the verb closes the batch: answers already archived still replay,
and nothing else is deferred or sent.

A killed run never pays twice. A marker (`<key>.submitting.json`) is written
just before a batch is created; the state (`<id>.batch.json`) once it exists,
and the marker is then removed. A marker left behind means a batch may exist
that no state names, so its requests are left unsent until a person has
checked the Console and removed it. Every run starts by collecting each batch
whose state says it is uncollected; results already archived under that batch
are not archived or charged again; requests that did not come back answered
are recorded in the state, so a restarted run sends them synchronously rather
than batching them again. Results stay available for 29 days; a batch older
than that is marked and its requests batched again. A batch is split at the
API's request-count and size limits.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from col4a1a2 import schemas
from col4a1a2.digest import sha256_text

log = logging.getLogger("col4a1a2")

# A batch's results are billed at this fraction of the model's standard rates.
BATCH_PRICE_FACTOR = 0.5
POLL_SECONDS = 30.0
# Characters per input token, for pricing a request before it is sent. The 5th
# percentile of 844 extractions (median 2.45; 3.0 let a run pass its cap by 10%
# on 2026-12-24), since tables tokenize densely. Low on
# purpose: an estimate that errs high keeps a batch inside its budget.
CHARS_PER_TOKEN = 2.0
# The API takes at most 100,000 requests or 256 MB per batch; split below both.
MAX_REQUESTS = 100_000
MAX_BYTES = 200 * 1024 * 1024
RESULTS_DAYS = 29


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
    closed: bool = False   # the run is over budget: replay archived answers, defer nothing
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
        out = archive.mean_output(p.site, p.requested_model, p.effort) or p.max_tokens / 4
        return BATCH_PRICE_FACTOR * price.cost(input=int(chars / CHARS_PER_TOKEN), output=int(out),
                                               cache_read=0, cache_write=0)

    def flush(self, client: Any, archive, meter) -> None:
        """Send what was collected, wait for it, and archive the answers."""
        todo, self.pending = self.pending, {}
        todo = {d: p for d, p in todo.items() if d not in self.answered and d not in self.tried}
        if not todo:
            return
        held = self._submitting()
        if held & set(todo):
            log.warning("%d requests are named by a batch that may have been created without its state "
                        "being saved (%s); they stay unsent until the marker is removed",
                        len(held & set(todo)), ", ".join(p.name for p in self._markers()))
        chosen, cost = [], 0.0
        for d, p in todo.items():
            if d in held:
                self.unsent.add(d)
                continue
            est = self.estimate(p, meter.price_for, archive)
            if meter.budget_usd is not None and (est is None or meter.spent + cost + est > meter.budget_usd):
                self.unsent.add(d)
                continue
            chosen.append(p)
            cost += est or 0.0
        over = len(set(todo) & self.unsent) - len(held & set(todo))
        if over:
            log.warning("budget: %d requests left unsent (estimated cost would pass $%.2f)",
                        over, meter.budget_usd)
        if not chosen:
            return
        states = []
        for part in _split(chosen):
            log.info("sending a batch of %d requests (estimated $%.2f at batch prices)", len(part),
                     sum(self.estimate(p, meter.price_for, archive) or 0.0 for p in part))
            marker = self.state_dir / f"{_key(part)}{schemas.SUBMITTING_SUFFIX}"
            schemas.write_document(marker, {"created_at": _now(), "digests": [p.digest for p in part]})
            try:
                batch = client.messages.batches.create(
                    requests=[{"custom_id": p.digest, "params": p.params} for p in part])
            except Exception as e:
                if 400 <= (getattr(e, "status_code", None) or 0) < 500:
                    marker.unlink()  # the API refused it (no credit, a bad key), so no batch exists to pay for twice
                raise
            state = {"id": batch.id, "created_at": _now(), "collected": False,
                     "requests": {p.digest: _meta(p) for p in part}}
            self._save(state)
            marker.unlink()
            self.sent += len(part)
            states.append(state)
        for state in states:
            self._wait_and_collect(client, archive, meter, state)

    def collect_all(self, client: Any, archive, meter) -> None:
        """Collect every batch an earlier run left uncollected, and learn what
        earlier batches could not answer, before the first pass."""
        for path, state in self._states():
            if not state["collected"]:
                log.info("collecting batch %s, left by an earlier run (%s)", state["id"], path.name)
                self._wait_and_collect(client, archive, meter, state)
            elif not path.name.endswith(schemas.BATCH_SUFFIX):
                self._save(state)  # a state from before the schema, under its new name
            self.tried |= set(state.get("outcomes", {}))

    def _states(self) -> list[tuple[Path, dict]]:
        if not self.state_dir.exists():
            return []
        out = []
        for path in sorted(self.state_dir.glob("*.json")):
            if path.name.endswith(schemas.SUBMITTING_SUFFIX):
                continue
            state = json.loads(path.read_text(encoding="utf-8"))
            schemas.BatchState.model_validate(state)
            out.append((path, state))
        return out

    def _markers(self) -> list[Path]:
        return sorted(self.state_dir.glob(f"*{schemas.SUBMITTING_SUFFIX}")) if self.state_dir.exists() else []

    def _submitting(self) -> set[str]:
        held: set[str] = set()
        for path in self._markers():
            held |= set(json.loads(path.read_text(encoding="utf-8"))["digests"])
        return held

    def _wait_and_collect(self, client: Any, archive, meter, state: dict) -> None:
        age = dt.datetime.now(dt.UTC) - dt.datetime.fromisoformat(state["created_at"])
        if age > dt.timedelta(days=RESULTS_DAYS):
            log.warning("batch %s is %d days old and its results are gone; its requests will be batched again",
                        state["id"], age.days)
            state.update(collected=True, collected_at=_now(), results_expired=True)
            self._save(state)
            return
        while True:
            b = client.messages.batches.retrieve(state["id"])
            if b.processing_status == "ended":
                break
            counts = getattr(b, "request_counts", None)
            log.info("batch %s: %s%s", state["id"], b.processing_status,
                     f" ({counts.succeeded} done, {counts.processing} processing)" if counts else "")
            time.sleep(self.poll_seconds)
        mark = len(archive.paid)
        outcomes = state.setdefault("outcomes", {})
        for res in client.messages.batches.results(state["id"]):
            meta = state["requests"].get(res.custom_id)
            if meta is None:
                continue
            digest = meta["digest"]
            kind = res.result.type
            if kind != "succeeded":
                log.warning("batch request %s %s; it will be sent synchronously", res.custom_id[:12], kind)
                self.failed += 1
                self.tried.add(digest)
                outcomes[digest] = kind
                continue
            raw = res.result.message.model_dump(mode="json", warnings=False)
            refused = raw.get("stop_reason") == "refusal"
            key = digest + "-batch-refusal" if refused else digest
            if refused:
                self.refused += 1
                self.tried.add(digest)
                outcomes[digest] = "refused"
            else:
                self.answered.add(digest)
            # A run killed while collecting archived some of these already:
            # neither archive nor charge them twice.
            prior = archive.get(key)
            if prior is not None and prior.get("batch_id") == state["id"]:
                continue
            archive.put({"digest": key, "written_at": _now(), "site": meta["site"],
                         "requested_model": meta["requested_model"], "effort": meta["effort"],
                         "max_tokens": meta["max_tokens"], "betas": [], "batch_id": state["id"],
                         "request": meta["request"], "response": raw})
        for attempts in archive.paid[mark:]:
            meter.charge(attempts)
        state["collected"] = True
        state["collected_at"] = _now()
        self._save(state)

    def _save(self, state: dict) -> None:
        schemas.write_document(self.state_dir / f"{state['id']}{schemas.BATCH_SUFFIX}", state)
        legacy = self.state_dir / f"{state['id']}.json"  # before the state had a schema
        if legacy.exists():
            legacy.unlink()

    def summary(self) -> str:
        return (f"batch: {self.sent} sent, {len(self.answered)} answered, {self.refused} refused, "
                f"{self.failed} failed, {len(self.unsent)} unsent over budget")


def passes(batch: Batch, client: Any, archive, meter, body) -> Any:
    """Run `body()` until a pass defers nothing new; return the last pass's result."""
    if archive.root is None:
        # An answer collected into nowhere could never be replayed: the next
        # pass would defer the same request again, and pay for it again.
        raise ValueError("a batch needs a response archive with a root")
    batch.collect_all(client, archive, meter)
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


def _split(chosen: list[Pending]) -> list[list[Pending]]:
    """Consecutive runs of requests, each under the API's count and size limits."""
    parts: list[list[Pending]] = [[]]
    size = 0
    for p in chosen:
        n = len(json.dumps({"custom_id": p.digest, "params": p.params}))
        if parts[-1] and (len(parts[-1]) >= MAX_REQUESTS or size + n > MAX_BYTES):
            parts.append([])
            size = 0
        parts[-1].append(p)
        size += n
    return parts


def _key(part: list[Pending]) -> str:
    return sha256_text("\n".join(sorted(p.digest for p in part)))[:16]


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat()
