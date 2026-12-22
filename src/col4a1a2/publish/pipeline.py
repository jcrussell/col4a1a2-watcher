"""The Pipeline page: the funnel as one stacked bar, built server-side from `rel.funnel`.

No script draws the bar: its segments are divs whose width is a share of papers
found, so the page reads the same with scripts off and in a mirror. Every number
is printed; the bar only makes the drops visible. Text from the data is escaped
here and nowhere parsed.
"""

from __future__ import annotations

import json
from html import escape

from col4a1a2 import withdrawn
from col4a1a2.publish import geography
from col4a1a2.publish.funnel import VERDICT_LABELS, plural

CAPTION = ("The bar is every paper found, drawn to scale. Each darker shade is a part of the one before it: the "
           "papers the model read, and of those, the papers in the dataset.")
# The page's nouns, as a table like Downloads' "Which file do I want?". A variant is counted once however many
# papers report it; sentences that count variants say "distinct", headings and labels do not.
TERMS = (
    ("Paper", "One article."),
    ("Carrier", "A person a paper reports as having a variant."),
    ("Proband", ("The first person in a family found to carry a variant. Relatives are not counted again, and "
                 "since one family can appear in several papers, counts of probands are given as ranges.")),
    ("Record", ("One variant in one paper, with the carriers the paper reports for it and the quotes that "
                "support them.")),
    ("Variant", ("One change in COL4A1 or COL4A2, grouped by its protein change, or by its coding change when it "
                 "has none. The same variant can appear in records from many papers.")),
)
# What each held-back reason means, in plain words; a reason not listed is shown as it is.
HELD_BACK = {
    "unverifiable": "The reviewer could not confirm every field from the text.",
    "figure-sourced": "The record, or the name of its variant, rests on a machine transcription of a figure, which a person should check.",
    "title_only": "The paper had no abstract or open text, so only its title was read.",
    "disputed": "The reviewer quoted a sentence that contradicts the record.",
    "ungrounded-quote": "A supporting quote was not found word for word in the paper.",
    "not a carrier finding": ("The reviewer judged that the paper does not report this variant in a person of its own: "
                              "it is cited from elsewhere, say, or listed for a statistical test with no carrier named."),
    "duplicate": "The reviewer judged it a repeat of another record in the same paper.",
    "somatic": "The change was found in a tumor or lesion and not carried in the germline, so nobody is a carrier.",
    "person-rejected": ("A person read the paper and judged that this is not a carrier record, or repeats "
                        "another one."),
    withdrawn.RETRACTED: "Europe PMC records the paper as retracted.",
    withdrawn.SUPPRESSED_FLAG: "The paper's records were taken out on request.",
    "not reviewed": "No review has been run on it yet.",
    "dispute not grounded": ("The reviewer disputed it, but the sentence it quoted is not in the paper, so the "
                             "dispute is not believed and the record is not confirmed either."),
}
# Each held-back reason's name as a reader sees it: the verdicts' labels, and the flags'.
REASON_LABELS = {**VERDICT_LABELS, "figure-sourced": "Figure only",
                 "title_only": "Title only", "ungrounded-quote": "Quote not found", "duplicate": "Duplicate",
                 "somatic": "Somatic",
                 "person-rejected": "Rejected by a person", withdrawn.RETRACTED: "Retracted",
                 withdrawn.SUPPRESSED_FLAG: "Removed on request"}


def _pct(n: int, base: int) -> str:
    return f"{100 * n / base:.2f}".rstrip("0").rstrip(".") if base else "0"


# Each step's shade, shared by the funnel bar, its key and the map's buttons.
STEP_SWATCH = {"found": "s-found", "read": "s-read", "published": "s-in"}


def _funnel_bar(stages: list[dict]) -> str:
    """The funnel as one bar: every step nested inside the last, each a share of papers found, drawn to scale.

    The bar is drawn as side-by-side segments, innermost step first, so that
    choosing a step can fade what lies outside it. Each step is a label under
    the bar, with a tick up to where its share ends; its words are in a panel
    beside the bar, shown by pointing at or tapping the label or the segment.
    With scripts off every panel shows, so nothing is hidden for good.
    """
    base = stages[0]["base"] or 1
    label = "; ".join(f'{s["label"]} {s["n"]:,}' for s in stages)
    segs = []
    for i in reversed(range(len(stages))):
        # From the rounded edges the ticks use, so each segment ends exactly where its tick is.
        s, inner = stages[i], (stages[i + 1]["n"] if i + 1 < len(stages) else 0)
        width = f"{float(_pct(s['n'], base)) - float(_pct(inner, base)):.2f}".rstrip("0").rstrip(".")
        segs.append(f'<span class="{STEP_SWATCH.get(s["id"], "")}" data-step="{escape(s["id"])}" data-rank="{i}" '
                    f'style="width:{width}%"></span>')
    labels = []
    for i, s in enumerate(stages):
        at = 100 * s["n"] / base
        side = "end" if at > 60 else "start"  # a label near the right edge reads leftward from its tick
        labels.append(
            f'<li class="at-{side}" style="--at:{_pct(s["n"], base)}%;--row:{i}">'
            f'<button type="button" class="step-btn" data-step="{escape(s["id"])}" data-rank="{i}" '
            f'aria-controls="stage-{escape(s["id"])}" aria-expanded="false">'
            f'<i class="{STEP_SWATCH.get(s["id"], "")}"></i>'
            f'<b>{s["n"]:,}</b> {escape(s["label"])}<span class="chev" aria-hidden="true"></span></button></li>')
    return (f'<div class="funnel-fig"><div class="stack funnel-stack" role="img" aria-label="{escape(label)}">'
            f'{"".join(segs)}</div><ol class="step-labels">{"".join(labels)}</ol></div>')


def _stage(stage: dict) -> str:
    notes = "".join(f'<p class="snote">{escape(x)}</p>' for x in stage["notes"])
    swatch = f'<i class="{STEP_SWATCH.get(stage["id"], "")}"></i>'
    return (f'<div class="stage" id="stage-{escape(stage["id"])}" data-step="{escape(stage["id"])}">'
            f'<h3>{swatch}<b>{stage["n"]:,}</b> {escape(stage["label"])}</h3>'
            f'<p class="what">{escape(stage["what"])}</p>{notes}</div>')


def _breakdown(b: dict) -> str:
    rows = "".join(f'<tr><td>{escape(p["label"])}</td><td class="num">{p["n"]:,}</td></tr>' for p in b["parts"])
    notes = "".join(f'<p class="snote">{escape(x)}</p>' for x in b["notes"])
    return (f'<div class="breakdown" id="bd-{escape(b["id"])}"><h4>{escape(b["label"])}</h4>'
            f"<table><tbody>{rows}</tbody></table>{notes}</div>")


def _yields(rows: list[dict], first: str) -> str:
    body = "".join(f'<tr><td>{escape(r["label"])}</td><td class="num">{r["extracted"]:,}</td>'
                   f'<td class="num">{r["with_records"]:,}</td><td class="num">{r["with_published"]:,}</td></tr>'
                   for r in rows)
    return (f'<div class="wrap"><table class="yields"><thead><tr><th>{escape(first)}</th><th class="num">Read</th>'
            '<th class="num">With records</th><th class="num">With published records</th></tr></thead>'
            f"<tbody>{body}</tbody></table></div>")


YEARS_CAPTION = ("Papers the model read, by the year each was first published and by what there was to read. The "
                 "counts reflect what the searches found and what was open to read as well as what was published: "
                 "older papers were mostly read from an abstract.")
# What was read, deepest first, with each part's shade in the year columns.
YEAR_PARTS = (("read_full", "Read in full", "yb-full"), ("read_abstract", "Abstract only", "yb-abstract"),
              ("read_title", "Title only", "yb-title"))
YEAR_COUNTS = ("found", "read_full", "read_abstract", "read_title", "records", "records_published")
YEAR_BAR_PX = 132  # the tallest column; heights are set in pixels so no script or layout pass is needed


def _year_rows(rows: list[dict]) -> list[dict]:
    """The page's rows: the years before the first record are one row, since none of them holds a record.

    `funnel.json` keeps every year.
    """
    first = next((i for i, r in enumerate(rows) if r["records"] and r["year"]), 0)
    if first < 2:
        return [{**r, "name": r["year"] or "Not dated"} for r in rows]
    early = {f: sum(r[f] for r in rows[:first]) for f in YEAR_COUNTS}
    return ([{**early, "name": f'{rows[0]["year"]}–{rows[first - 1]["year"]}', "span": first}]
            + [{**r, "name": r["year"] or "Not dated"} for r in rows[first:]])


def _n_read(r: dict) -> int:
    return sum(r[f] for f, _l, _c in YEAR_PARTS)


def _year_columns(shown: list[dict]) -> str:
    """One column per year, time running left to right, stacked by what was read with the deepest at the foot.

    A row that covers several years is not drawn, since its total is not on the scale of one year; the
    sentence under the chart gives it. Every fifth year is named; each column's title and the table name them all.
    """
    cols = [r for r in shown if "span" not in r]
    top = max((_n_read(r) for r in cols), default=0) or 1
    out = []
    for i, r in enumerate(cols):
        said = (f'{r["name"]}: {_n_read(r):,} read. '
                + ", ".join(f'{r[f]:,} {label.lower()}' for f, label, _c in YEAR_PARTS))
        segs = "".join(f'<span class="{cls}" style="height:{YEAR_BAR_PX * r[f] / top:.1f}px"></span>'
                       for f, _l, cls in reversed(YEAR_PARTS) if r[f])
        named = r["name"][-1:] in "05" or i in (0, len(cols) - 1) or not r["name"][:1].isdigit()
        # A named end must not sit on top of a named neighbor: the first and last give way to a year ending 0 or 5.
        if i in (0, len(cols) - 1) and r["name"][-1:] not in "05" and len(cols) > 1:
            near = cols[1 if i == 0 else -2]["name"]
            named = near[-1:] not in "05"
        out.append(f'<div class="yc" title="{escape(said)}"><b>{_n_read(r):,}</b>{segs}'
                   f'<i>{escape(r["name"]) if named else ""}</i></div>')
    label = (f'Papers read by year of publication, {cols[0]["name"]} to {cols[-1]["name"]}; '
             "the table under the chart has every number") if cols else "No papers read"
    return f'<div class="yearcols" role="img" aria-label="{escape(label)}">{"".join(out)}</div>'


def _years(rows: list[dict]) -> str:
    """Coverage by year, a section of its own: a column chart of the papers read, and every count in a table
    behind a disclosure.

    Drawn from heights alone, so it reads with scripts off.
    """
    shown = _year_rows(rows)
    key = "".join(f'<span class="k"><i class="{cls}"></i>{label}</span>' for _f, label, cls in YEAR_PARTS)
    early = next((r for r in shown if "span" in r), None)
    note = (f'<p class="snote">Not drawn: {plural(_n_read(early), "paper", "papers")} read from '
            f'{escape(early["name"])}, {early["read_full"] or "none"} in full, with no records.</p>') if early else ""
    body = []
    for r in shown:
        nums = "".join(f'<td class="num">{r[f]:,}</td>' if r[f] else '<td class="num empty">0</td>'
                       for f in YEAR_COUNTS)
        body.append(f'<tr><th scope="row">{escape(r["name"])}</th>{nums}</tr>')
    return ('<section id="years"><h2>Coverage by year</h2>'
            f'<p class="caption">{escape(YEARS_CAPTION)}</p><p class="geo-legend year-key">{key}</p>'
            f'{_year_columns(shown)}{note}'
            '<details class="year-numbers"><summary>Every year in numbers</summary>'
            '<div class="wrap"><table class="years"><thead><tr><th>Year</th>'
            '<th class="num">Found</th><th class="num">Read in full</th><th class="num">Abstract only</th>'
            '<th class="num">Title only</th><th class="num">Records</th><th class="num">Published records</th>'
            f'</tr></thead><tbody>{"".join(body)}</tbody></table></div></details></section>')


DEFAULT_SET = "published"  # the map opens on it, and the funnel opens its box


def _world() -> dict:
    return json.loads(geography.WORLD.read_text(encoding="utf-8"))


def _bin(n: int, bounds: list[int]) -> int:
    """1-based class of a count, 0 for none."""
    return sum(1 for b in bounds if n >= b) if n else 0


def _bin_labels(bounds: list[int]) -> list[str]:
    out = []
    for i, b in enumerate(bounds):
        hi = bounds[i + 1] - 1 if i + 1 < len(bounds) else None
        out.append(f"{b:,}+" if hi is None else (f"{b:,}" if hi == b else f"{b:,}–{hi:,}"))
    return out


def tally(st: dict) -> str:
    """One set's denominators, in a sentence. It leads with the button's short label: the caption above the map
    already says why Found is smaller, and the set's full description is the button's title."""
    parts = [f"{st['n_resolved']:,} placed"]
    for k, what in (("n_unresolved", "not placed"), ("n_no_affiliation", "with no affiliation"),
                    ("n_not_looked_up", "not looked up")):
        if st[k]:
            parts.append(f"{st[k]:,} {what}")
    return (f"{st['label']}: {st['n_papers']:,} {'paper' if st['n_papers'] == 1 else 'papers'}, "
            + ", ".join(parts) + ".")


def _found_note(g: dict, rel) -> str:
    """Why the map's Found is smaller than the funnel's: said up front, not only after a click."""
    found = next((x for x in g["sets"] if x["set"] == "candidates"), None)
    total = len(rel.literature)
    if not found or found["n_papers"] == total:
        return ""
    return (f"The map counts {found['n_papers']:,} of the {total:,} papers found: only a paper with a PubMed ID "
            "has an affiliation to read.")


def _undrawn_note(g: dict, drawn: set[str]) -> str:
    """Countries too small for the map still count: name them, since nothing else on the page can."""
    found = next((x["counts"] for x in g["sets"] if x["set"] == "candidates"), {})
    small = sorted((c for c in found if c not in drawn), key=lambda c: (-found[c], g["names"].get(c, c)))
    if not small:
        return ""
    listed = ", ".join(f"{g['names'].get(c, c)} {found[c]:,}" for c in small)
    return f"Too small to draw at this scale, papers found: {listed}."


def _empty_note(g: dict) -> str:
    """A blank map reads as broken unless it says why."""
    if any(x["n_resolved"] for x in g["sets"]):
        return ""
    return "No affiliations have been looked up for this release yet, so the map is blank."


SWATCH = {"candidates": "s-found", "extracted": "s-read", "published": "s-in"}
# The country box's row names: short, since the box says which country and its first row is the base.
TIP_LABELS = {"candidates": "Found", "extracted": "Read by the model", "published": "In the dataset"}


def country_line(name: str, f: int, r: int, k: int) -> str:
    """One country's funnel, in words: the map's hover and tap label."""
    if not (f or r or k):
        return f"{name}: no papers placed here"
    return f"{name}: {f:,} found, {r:,} read by the model, {k:,} in the dataset"


def world_payload(rel) -> dict:
    g = rel.geography
    return {"sets": g["sets"], "default": DEFAULT_SET, "swatch": SWATCH, "tip_labels": TIP_LABELS}


def _geo(rel) -> str:
    g, world = rel.geography, _world()
    st = next(x for x in g["sets"] if x["set"] == DEFAULT_SET)
    by = {x["set"]: x["counts"] for x in g["sets"]}
    drawn = {c["iso"] for c in world["countries"] if c["iso"]}
    paths = []
    for c in world["countries"]:
        n = st["counts"].get(c["iso"], 0) if c["iso"] else 0
        iso = f' data-iso="{c["iso"]}" data-name="{escape(c["name"])}"' if c["iso"] else ""
        title = (country_line(c["name"], *(by.get(k, {}).get(c["iso"], 0) for k in ("candidates", "extracted", "published")))
                 if c["iso"] else f"{c['name']}: no data")
        paths.append(f'<path d="{c["d"]}"{iso} class="b{_bin(n, st["bins"])}"><title>{escape(title)}</title></path>')
    vb = " ".join(str(v) for v in world["viewbox"])
    buttons = "".join(
        f'<button type="button" class="seg-btn" data-set="{x["set"]}" aria-pressed="{str(x["set"] == DEFAULT_SET).lower()}"'
        f' title="{escape(x["what"])}"><i class="{SWATCH.get(x["set"], "")}"></i>{escape(x["label"])} '
        f'<small>{x["n_papers"]:,}</small></button>'
        for x in reversed(g["sets"]))  # little to big, left to right, as the bar runs
    legend = ('<span class="k"><i class="b0"></i>none</span>' + "".join(
        f'<span class="k"><i class="b{i + 1}"></i>{escape(lab)}</span>' for i, lab in enumerate(_bin_labels(st["bins"]))))
    return (
        '<section id="geo"><h2>Where the papers come from</h2>'
        f'<p class="caption">One country per paper. {escape(g["accuracy"])} '
        f'{escape(_found_note(g, rel))} {escape(_undrawn_note(g, drawn))} {escape(_empty_note(g))} '
        'Point at or tap a country for its counts.</p>'
        f'<div class="seg-group" role="group" aria-label="Color the map by">{buttons}</div>'
        f'<p class="geo-tally" id="geo-tally" aria-live="polite">{escape(tally(st))}</p>'
        '<figure class="world">'
        f'<svg viewBox="{vb}" role="img" aria-label="Map of papers by first author&#x27;s country; each country&#x27;s '
        f'name gives its counts">{"".join(paths)}</svg>'
        f'<figcaption><span class="geo-legend" id="geo-legend">{legend}</span>'
        f'<span class="borders">{escape(g["borders"])}</span></figcaption></figure>'
        '<div class="geo-tip" id="geo-tip" hidden></div></section>')


def body(rel) -> str:
    f = rel.funnel
    out = [('<section class="panel" id="funnel"><div class="funnel-cols"><div class="funnel-main">'
           f'<dl class="which terms">{"".join(f"<dt>{t}</dt><dd>{d}</dd>" for t, d in TERMS)}</dl><p class="caption">{escape(CAPTION)}</p>'
           '<p class="step-hint" hidden>Point at or tap a step for what it counts.</p>'
           f'{_funnel_bar(f["stages"])}</div>'
           f'<div class="funnel">{"".join(_stage(s) for s in f["stages"])}</div></div></section>')]
    pending = f["yield_pending"]
    held = "".join(f'<tr><td>{escape(REASON_LABELS.get(h["reason"], h["reason"]))}</td><td>{escape(HELD_BACK.get(h["reason"], ""))}</td>'
                   f'<td class="num">{h["records"]:,}</td><td class="num">{h["sole"]:,}</td></tr>'
                   for h in f["held_back"])
    details = [
        '<div class="breakdowns">' + "".join(_breakdown(b) for b in f["breakdowns"]) + "</div>",
        "<h3>What each way in yielded</h3>"
        '<p class="caption">Papers already read, by how triage let them in and by what there was to read.'
        + (f" These are a few short of the triage counts above: the {pending:,} kept "
           f"{'paper' if pending == 1 else 'papers'} waiting to be read "
           "are not counted." if pending else "") + "</p>"
        '<div class="yield-cols">' + _yields(f["yield_by_branch"], "Way in")
        + _yields(f["yield_by_read"], "What was read") + "</div>",
        ('<h3>What holds records back</h3><p class="caption">A record can be held back for several reasons at once; '
        '"sole reason" counts the records that clearing that one reason would release.</p>'
        '<div class="wrap"><table><thead><tr><th>Reason</th><th>Meaning</th><th class="num">Records</th>'
        f'<th class="num">Sole reason</th></tr></thead><tbody>{held}</tbody></table></div>'),
    ]
    out.append('<details class="details" id="details"><summary>The details</summary>'
               + "".join(details) + "</details>")
    out.append(_years(f["coverage_by_year"]))
    out.append("<hr>")
    out.append(_geo(rel))
    return "\n".join(out)
