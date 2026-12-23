"""A person's labels, through the review page: sample, export, import, score.

    uv run col4a1a2-dev labels sample --seed N   # once; commit sample.json straight away
    uv run col4a1a2-dev labels export            # data/review/labels-page.json (gitignored)
    uv run col4a1a2-dev labels import FILE       # appends to data/curated/labels/
    uv run col4a1a2-dev labels score [--json]

The review page itself is `review_page.html` beside this module, published as
a private artifact with the exported JSON next to it (docs/review.md). The
rules live in `col4a1a2.labels`, which `check` and `release build` also read;
this module is only the command line. `sample` and `import` write tracked
files, so they hold the same lock as the pipeline's writing verbs.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from col4a1a2.config import ConfigError, load_settings

PAGE = Path(__file__).with_name("review_page.html")
WRITING = frozenset({"sample", "import"})


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="col4a1a2-dev labels", description=__doc__.split("\n\n")[0])
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", help="path to col4a1a2.toml (default config/col4a1a2.toml)")
    verbs = ap.add_subparsers(dest="verb", required=True, metavar="<verb>")
    s = verbs.add_parser("sample", parents=[common],
                         help="draw the records and papers to review, once, with a recorded seed")
    s.add_argument("--seed", type=int, required=True, help="pick it before seeing any result")
    e = verbs.add_parser("export", parents=[common],
                         help="write the review page's data: records without Claude's counts, quotes with context")
    e.add_argument("--out", metavar="PATH", help="default data/review/labels-page.json (gitignored)")
    i = verbs.add_parser("import", parents=[common], help="check the labels file the page saved and append its rows")
    i.add_argument("path", help="the labels file")
    sc = verbs.add_parser("score", parents=[common], help="precision and recall against the labels")
    sc.add_argument("--json", action="store_true", help="the scores, with every disagreement, as JSON")
    return ap


def _print_score(res: dict) -> None:
    for name, r in res["records"].items():
        p = "n/a" if r["precision"] is None else f"{r['precision']:.1%}"
        print(f"{name}: {r['reviewed']} of {r['queued']} reviewed across {r['papers']} papers; every field "
              f"right in {r['all_fields_correct']}, {r['correct_but_left_empty']} of them with a count left empty that the person read ({p}, 95% {r['interval_95'][0]:.0%}-"
              f"{r['interval_95'][1]:.0%}); {r['unresolvable']} unresolvable; "
              f"{r['with_abstentions']} with an abstained answer, left out of that rate")
        for fld, n in r["field_correct"].items():
            ab, wh = r["field_abstained"].get(fld, 0), r["field_withheld"].get(fld, 0)
            print(f"    {fld}: {n} right" + (f", {ab} abstained" if ab else "")
                  + (f", {wh} published empty and not scored" if wh else ""))
        print(f"    judgments: {r['judgments']}")
    rc = res["recall"]
    p = "n/a" if rc["recall"] is None else f"{rc['recall']:.1%}"
    print(f"recall ({rc['scope']}): {rc['found']} found, {rc['missed_in_candidates']} missed inside "
          f"candidates, {rc['missed_outside_candidates']} outside; {p}; {rc['papers_done']} papers done, "
          f"{rc['papers_waiting']} waiting, {rc['papers_changed']} re-extracted since and left out; "
          f"challenge-reported misses that were real: "
          f"{rc['challenge_reports_real']}; Claude's records the reader found unaided: "
          f"{rc['reader_found_records']}")
    print(f"{res['stale_verdicts']} labels on records that have since changed; "
          f"{len(res['disagreements'])} field disagreements (--json lists them)")


def main(argv: list[str] | None = None) -> int:
    from col4a1a2 import labels
    from col4a1a2.cli import LockHeld, hold_lock

    a = parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        st = load_settings(a.config)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    if a.verb in WRITING:
        try:
            lock = hold_lock(st.lock_file)  # noqa: F841  (held until return)
        except LockHeld as e:
            print(str(e), file=sys.stderr)
            return 3
    try:
        if a.verb == "sample":
            s = labels.sample(st, seed=a.seed)
            print(f"{len(s['published'])} published and {len(s['unpublished'])} unpublished records queued; "
                  f"{len(s['recall_pmids'])} papers to read in full -> {st.labels_dir / labels.SAMPLE}")
        elif a.verb == "export":
            c = labels.export(st, Path(a.out) if a.out else None)
            print(f"{c.records} records and {c.papers} papers -> {c.path}; {c.hidden} records of recall papers "
                  "kept off the Records tab, so the papers stay blind")
            print(f"{c.quotes - c.ungrounded} of {c.quotes} quotes shown with context; {c.ungrounded} could not be "
                  f"placed in the text. {c.stale} queued items no longer current, left out.")
            print(f"publish {PAGE} beside it as the review page (docs/review.md)")
        elif a.verb == "import":
            got = labels.import_labels(st, Path(a.path))
            print(f"{len(got.records)} record labels, {len(got.missed)} miss lists, {len(got.papers)} papers "
                  f"appended to {st.labels_dir}; {got.unchanged} unchanged")
        else:
            res = labels.score(st)
            if a.json:
                print(json.dumps(res, indent=2))
            else:
                _print_score(res)
    except labels.LabelsError as e:
        print(str(e), file=sys.stderr)
        return 1
    return 0
