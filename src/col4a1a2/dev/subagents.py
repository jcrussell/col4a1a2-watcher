"""Hand extraction or review prompts to agents outside the API, and take the answers back.

    uv run col4a1a2-dev subagents export extractions --snapshot S --out DIR
    uv run col4a1a2-dev subagents import extractions --snapshot S --from DIR/out --served-model M
    uv run col4a1a2-dev subagents export challenges  --snapshot S --out DIR [--records some]
    uv run col4a1a2-dev subagents import challenges  --snapshot S --from DIR/out --served-model M
    uv run col4a1a2-dev subagents gate --runs RUN_A/out RUN_B/out --min 79

For comparison and calibration runs (docs/validation.md): `export` writes the
exact system prompt, output schema and user message the API would receive, and
`import` validates the answers, grounds or checks them exactly as an API answer
would be, and appends them to `data/validation/<label>/`. That directory is
gitignored. These rows have no usage, no stop reason and no archived response,
and their `model` is what the session reported, so they never enter the
curated logs, the ledger or the release. The API produces every counted row.

`gate` is the check that comes before paying for a review prompt across the
corpus: the API's current reviews must match at least one subagent run's verdict
on `--min` of the calibration records, which are the records the first run
judged. It reads answers straight from the runs' directories and imports nothing.

`export` writes article text. Its `--out` must lie outside the repository or
under its gitignored `data/`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import logging
import sys
from pathlib import Path

from col4a1a2 import jsonl
from col4a1a2.config import REPO, ConfigError, Settings, load_settings
from col4a1a2.digest import sha256_text
from col4a1a2.extract import rows as rows_mod
from col4a1a2.ledger import Ledger

log = logging.getLogger(__name__)

DEFAULT_LABEL = "claude-code-subagent"
EXTRACTIONS = "comparison_extractions.jsonl"
CHALLENGES = "comparison_challenges.jsonl"


def comparison_path(st: Settings, label: str, name: str) -> Path:
    return st.validation_dir / label / name


def safe_out(out: Path) -> Path | None:
    """`out` unless it is inside the repository and outside its gitignored `data/`."""
    out = out.resolve()
    repo = REPO.resolve()
    if out.is_relative_to(repo) and not out.is_relative_to(repo / "data"):
        return None
    return out


def _backlog(st: Settings, snap: Path, label: str):
    """Kept papers the configured model still needs, minus those already imported under `label`."""
    from col4a1a2.cli import _paper_inputs
    from col4a1a2.extract.prompt import PROMPT_VERSION

    ledger = Ledger(st.curated_dir / "ledger.jsonl")
    imported = {(r["pmid"], r["text_sha256"]) for r in jsonl.read(comparison_path(st, label, EXTRACTIONS))
                if rows_mod.is_current_extraction(r, label)}
    out = []
    for p in _paper_inputs(snap):
        h = sha256_text(p.text)
        if (p.pmid, h) not in imported and ledger.needs_extraction(p.pmid, h, PROMPT_VERSION, st.extract_model):
            out.append(p)
    return out


def _extraction_rows(st: Settings, of_model: str, label: str) -> Path:
    """Where `of_model`'s extractions live: the curated log for an API model, else the comparison file."""
    curated = jsonl.read(st.extractions)
    if any(r.get("requested_model") == of_model for r in curated):
        return st.extractions
    return comparison_path(st, label, EXTRACTIONS)


def _challenge_backlog(st: Settings, snap: Path, of_model: str, label: str, records: str) -> list[dict]:
    """`of_model`'s current rows in `snap`, on unchanged text, that neither reviewer has seen."""
    papers = {r["pmid"]: r for r in jsonl.read(snap / "papers.jsonl")}
    seen = [rows_mod.current_challenges(jsonl.read(st.curated_dir / "challenges.jsonl"), st.extract_model),
            rows_mod.current_challenges(jsonl.read(comparison_path(st, label, CHALLENGES)), label)]
    out = []
    for r in rows_mod.latest_extractions(_extraction_rows(st, of_model, label), of_model, snapshot=snap.name):
        p = papers.get(r["pmid"])
        n = len((r.get("extraction") or {}).get("variants") or [])
        if (p is None or p.get("text_sha256") != r["text_sha256"]
                or any(rows_mod.challenge_for(r, c) for c in seen)
                or (records == "some" and not n) or (records == "none" and n)):
            continue
        out.append({**r, "_text": p["text"]})
    return out


def _write_prompts(out: Path, system: str, schema: dict, items: dict[str, str]) -> None:
    (out / "in").mkdir(parents=True, exist_ok=True)
    (out / "out").mkdir(exist_ok=True)
    (out / "system.md").write_text(system, encoding="utf-8")
    (out / "schema.json").write_text(json.dumps(schema, indent=1), encoding="utf-8")
    for pmid, text in items.items():
        (out / "in" / f"{pmid}.txt").write_text(text, encoding="utf-8")


def export_extractions(a: argparse.Namespace, st: Settings, snap: Path, out: Path) -> int:
    from col4a1a2.cli import select_pmids
    from col4a1a2.extract.llm import output_schema
    from col4a1a2.extract.prompt import system_prompt, user_content
    from col4a1a2.extract.schema import PaperExtraction

    papers = select_pmids(_backlog(st, snap, a.label), a.pmid, key=lambda p: p.pmid)
    if a.limit:
        papers = papers[: a.limit]
    _write_prompts(out, system_prompt(), output_schema(PaperExtraction), {p.pmid: user_content(p) for p in papers})
    print(f"{len(papers)} papers written to {out}/in; answers go in {out}/out/<pmid>.json")
    return 0


def export_challenges(a: argparse.Namespace, st: Settings, snap: Path, out: Path) -> int:
    from col4a1a2.cli import select_pmids
    from col4a1a2.extract.challenge import SYSTEM, PaperChallenge, user_content
    from col4a1a2.extract.llm import output_schema

    rows = select_pmids(_challenge_backlog(st, snap, a.of_model or st.extract_model, a.label, a.records), a.pmid)
    if a.limit:
        rows = rows[: a.limit]
    _write_prompts(out, SYSTEM, output_schema(PaperChallenge),
                   {r["pmid"]: user_content(r["pmid"], r["_text"], rows_mod.review_records(r)) for r in rows})
    print(f"{len(rows)} papers written to {out}/in; answers go in {out}/out/<pmid>.json")
    return 0


def _refuse_label(st: Settings, label: str) -> bool:
    if label != st.extract_model:
        return False
    print(f"--label must differ from the configured model ({st.extract_model}): rows answered outside "
          "the API carry no usage or archived response, so they never stand in for its results", file=sys.stderr)
    return True


def import_extractions(a: argparse.Namespace, st: Settings, snap: Path) -> int:
    from pydantic import ValidationError as PydanticValidationError

    from col4a1a2.cli import _grounding_row, _paper_inputs
    from col4a1a2.extract.prompt import PROMPT_VERSION
    from col4a1a2.extract.schema import SCHEMA_VERSION, PaperExtraction
    from col4a1a2.extract.verify import ground

    if _refuse_label(st, a.label):
        return 2
    dest = comparison_path(st, a.label, EXTRACTIONS)
    papers = {p.pmid: p for p in _paper_inputs(snap)}
    done = {(r["pmid"], r["text_sha256"]) for r in jsonl.read(dest) if rows_mod.is_current_extraction(r, a.label)}
    n_ok = n_bad = n_skipped = 0
    for path in sorted(Path(a.src).glob("*.json")):
        pmid = path.stem
        p = papers.get(pmid)
        if p is None:
            log.warning("%s: not a kept paper in %s; skipped", pmid, snap.name)
            n_bad += 1
            continue
        text_hash = sha256_text(p.text)
        if (pmid, text_hash) in done:
            n_skipped += 1
            continue
        try:
            ex = PaperExtraction.model_validate_json(path.read_text(encoding="utf-8"))
        except PydanticValidationError as e:
            log.warning("%s: %s", pmid, e)
            n_bad += 1
            continue
        if ex.pmid != pmid:
            log.warning("%s: answer names PMID %r; skipped", pmid, ex.pmid)
            n_bad += 1
            continue
        rep = ground(ex, p.text, p.regions)
        jsonl.append(dest, {
            "pmid": pmid, "pmcid": p.pmcid, "model": a.served_model, "requested_model": a.label,
            "effort": None, "written_at": dt.datetime.now(dt.UTC).isoformat(), "snapshot": snap.name,
            "prompt_version": PROMPT_VERSION, "text_sha256": text_hash, "schema_version": SCHEMA_VERSION,
            "grounding": _grounding_row(rep), "extraction": json.loads(ex.model_dump_json()),
        })
        n_ok += 1
        print(f"{pmid}: {ex.paper_type.value}, variants={len(ex.variants)}, "
              f"quotes grounded {rep.grounded_quotes}/{rep.total_quotes}"
              + ("  [REVIEW]" if rep.needs_review else ""))
    print(f"\n{n_ok} imported as {a.label} into {dest}, {n_skipped} already imported, {n_bad} rejected")
    return 0 if not n_bad else 1


def import_challenges(a: argparse.Namespace, st: Settings, snap: Path) -> int:
    from pydantic import ValidationError as PydanticValidationError

    from col4a1a2.extract.challenge import ChallengeCache, PaperChallenge, check, records_digest

    if _refuse_label(st, a.label):
        return 2
    rows = {r["pmid"]: r for r in _challenge_backlog(st, snap, a.of_model or st.extract_model, a.label, "any")}
    cache = ChallengeCache(comparison_path(st, a.label, CHALLENGES))
    n_ok = n_bad = n_incomplete = 0
    for path in sorted(Path(a.src).glob("*.json")):
        pmid = path.stem
        r = rows.get(pmid)
        if r is None:
            log.warning("%s: no unreviewed extraction in %s (already imported?); skipped", pmid, snap.name)
            continue
        try:
            ch = PaperChallenge.model_validate_json(path.read_text(encoding="utf-8"))
        except PydanticValidationError as e:
            log.warning("%s: %s", pmid, e)
            n_bad += 1
            continue
        if ch.pmid != pmid:
            log.warning("%s: answer names PMID %r; skipped", pmid, ch.pmid)
            n_bad += 1
            continue
        recs = rows_mod.review_records(r)
        # Record keys carry a content hash, so an answer about records that
        # have since changed comes back incomplete rather than misattributed.
        rep = check(ch, recs, r["_text"])
        n_incomplete += rep.incomplete
        cache.put(pmid=pmid, text_sha256=r["text_sha256"], records_digest=records_digest(recs),
                  challenge=ch, report=rep, usage=None,
                  provenance={"model": a.served_model, "requested_model": a.label, "effort": None,
                              "written_at": dt.datetime.now(dt.UTC).isoformat()})
        n_ok += 1
        print(f"{pmid}: {len(recs)} records -> upheld={len(rep.upheld)} disputed={len(rep.disputed)} "
              f"unverifiable={len(rep.unverifiable)} missed={len(rep.missed_grounded)}"
              + ("  INCOMPLETE" if rep.incomplete else "")
              + (f"  {len(rep.fabricated)} FABRICATED" if rep.fabricated else "")
              + (f"  {len(rep.missed_invented)} missed-invented" if rep.missed_invented else ""))
    print(f"\n{n_ok} imported as {a.label} into {cache.path} ({n_incomplete} incomplete), {n_bad} rejected")
    return 0 if not n_bad else 1


def run_verdicts(run: Path) -> dict[str, str]:
    """record_key -> verdict over every <pmid>.json answer in one run's directory,
    given as the answers themselves or as the work directory `export` made."""
    from col4a1a2.extract.challenge import PaperChallenge

    if (run / "out").is_dir():
        run = run / "out"
    out: dict[str, str] = {}
    for f in sorted(run.glob("*.json")):
        for v in PaperChallenge.model_validate_json(f.read_text(encoding="utf-8")).verdicts:
            out[v.record_key] = v.verdict.value
    return out


def api_verdicts(st: Settings) -> dict[str, str]:
    """record_key -> verdict from the configured model's current reviews."""
    out: dict[str, str] = {}
    held = rows_mod.current_challenges(jsonl.read(st.curated_dir / "challenges.jsonl"), st.extract_model)
    for r in sorted(held.values(), key=lambda r: r.get("written_at", "")):
        for v in (r.get("challenge") or {}).get("verdicts") or []:
            out[v["record_key"]] = v["verdict"]
    return out


def gate(api: dict[str, str], runs: list[dict[str, str]], minimum: int) -> tuple[bool, list[str]]:
    """Whether the API matches some run on at least `minimum` of the first run's records, and the report."""
    keys = sorted(runs[0])
    missing = [k for k in keys if k not in api]
    # A record the API never reviewed matches nothing, even a run that lacks it too.
    misses = [k for k in keys if k not in api or api[k] not in {r.get(k) for r in runs}]
    match = len(keys) - len(misses)
    lines = [f"API reviewed {len(keys) - len(missing)} of {len(keys)} calibration records",
             f"matches a subagent run on {match} of {len(keys)} (gate: >= {minimum})"]
    lines += [f"  {k}: API {api.get(k)}, runs {' / '.join(str(r.get(k)) for r in runs)}" for k in misses]
    return match >= minimum and not missing, lines


# Sub-verbs that write, and so hold the pipeline's lock.
WRITING = frozenset({"import"})


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="col4a1a2-dev subagents", description=__doc__.split("\n\n")[0])
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("kind", choices=("extractions", "challenges"))
    common.add_argument("--config", help="path to col4a1a2.toml (default config/col4a1a2.toml)")
    common.add_argument("--snapshot", required=True, help="snapshot directory, e.g. data/raw/2026-11-04-coverage")
    common.add_argument("--label", default=DEFAULT_LABEL,
                        help="requested_model recorded on imported rows (default %(default)s)")
    common.add_argument("--of-model", help="challenges: whose extractions to review (default: the configured model)")
    verbs = ap.add_subparsers(dest="verb", required=True, metavar="<verb>")
    ex = verbs.add_parser("export", parents=[common], help="write prompts for answering outside the API")
    ex.add_argument("--out", required=True,
                    help="directory for system.md, schema.json and in/<pmid>.txt (holds article text)")
    ex.add_argument("--pmid", action="append", help="only this paper; repeat for several")
    ex.add_argument("--limit", type=int, help="at most this many papers")
    ex.add_argument("--records", choices=("any", "some", "none"), default="any",
                    help="challenges: only papers with records (some) or without (none)")
    im = verbs.add_parser("import", parents=[common], help="check answers and append them as comparison rows")
    im.add_argument("--from", dest="src", required=True, help="directory of <pmid>.json answers")
    im.add_argument("--served-model", required=True, help="the model that actually answered, e.g. claude-opus-5-5")
    g = verbs.add_parser("gate", help="does the API's current review agree with the subagent runs?")
    g.add_argument("--config", help="path to col4a1a2.toml (default config/col4a1a2.toml)")
    g.add_argument("--runs", nargs="+", required=True, type=Path,
                   help="answer directories of the subagent runs; the first defines the calibration records")
    g.add_argument("--min", type=int, required=True, help="records that must match, decided before the run")
    return ap


def main(argv: list[str] | None = None) -> int:
    from col4a1a2.cli import LockHeld, hold_lock, snapshot_dir

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    a = parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        st = load_settings(a.config)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    if a.verb == "gate":
        ok, lines = gate(api_verdicts(st), [run_verdicts(r) for r in a.runs], a.min)
        print("\n".join(lines))
        return 0 if ok else 1
    snap = snapshot_dir(a.snapshot, st)
    if a.verb == "export":
        out = safe_out(Path(a.out))
        if out is None:
            print(f"--out {a.out} is inside the repository: the prompts hold article text, which is never "
                  "tracked; write them outside it or under its gitignored data/", file=sys.stderr)
            return 2
        return (export_extractions if a.kind == "extractions" else export_challenges)(a, st, snap, out)
    assert a.verb in WRITING
    try:
        lock = hold_lock(st.lock_file)  # noqa: F841  (held until return)
    except LockHeld as e:
        print(str(e), file=sys.stderr)
        return 3
    return (import_extractions if a.kind == "extractions" else import_challenges)(a, st, snap)
