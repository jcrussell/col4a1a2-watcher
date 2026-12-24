"""The downloads page: what each file holds, how its rows were chosen, and every column.

Built server-side, with no script: it is documentation, and it has to read
correctly wherever the files are mirrored. Column meanings come from the row
models, the same text `datapackage.json` carries; the prose here explains what
the models cannot, such as what one row stands for and what to read before
using a file.
"""

from __future__ import annotations

from collections import Counter
from html import escape
from pathlib import Path

from col4a1a2 import __repository__, __version__, schemas
from col4a1a2.ledger import STATUS_MEANINGS
from col4a1a2.normalize import REFERENCE
from col4a1a2.publish.geography import ACCURACY
from col4a1a2.publish.variants import RESIDUAL_RISK


def _size(path: Path) -> str:
    n = path.stat().st_size
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{max(1, round(n / 1000))} KB"


def _type(annotation) -> str:
    text = str(annotation)
    kind = ("list" if text.startswith("list") else "integer" if "int" in text
            else "true/false" if "bool" in text else "text")
    return kind + (", may be empty" if "None" in text else "")


def _columns(model) -> str:
    fields = schemas.flat_fields(model)
    rows = "".join(f"<tr><td>{escape(name)}</td><td>{escape(_type(f.annotation))}</td>"
                   f"<td>{escape(f.description or '')}</td></tr>" for name, f in fields.items())
    return (f'<details class="help"><summary>All {len(fields)} columns</summary>'
            f'<div class="wrap"><table class="cols"><thead><tr><th>Column</th><th>Type</th><th>Meaning</th>'
            f"</tr></thead><tbody>{rows}</tbody></table></div></details>")


def _files(data: Path, name: str) -> str:
    return ('<div class="files">'
            f'<a class="btn file" href="data/{name}.csv" download>{name}.csv <small>{_size(data / f"{name}.csv")}, '
            'for spreadsheets</small></a>'
            f'<a class="btn file" href="data/{name}.jsonl" download>{name}.jsonl '
            f'<small>{_size(data / f"{name}.jsonl")}, for programs</small></a></div>')


def _facts(items: list[tuple[str, str]]) -> str:
    return '<dl class="facts">' + "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in items) + "</dl>"


def _list(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>"


def section(id_: str, heading: str, main: str, aside: str, after: str = "") -> str:
    """One section: the explanation at the reading measure, with the parts to scan or act on
    (counts, files, the release citation) beside it on a wide screen; `after` spans both
    columns. Code goes in `main`, since a line of it would not fit the aside."""
    return (f'<section class="split" id="{id_}"><h2>{heading}</h2><div class="split-main">{main}</div>'
            f'<aside class="split-aside">{aside}</aside>{after}</section>')


def body(rel, data: Path) -> str:
    """The page's content; `data` is the written data directory, for file sizes."""
    tx = " / ".join(r.transcript for r in REFERENCE.values())
    np_ = " / ".join(r.protein for r in REFERENCE.values())
    status_counts = Counter(r["status"] for r in rel.literature)
    multi = sum(1 for v in rel.variants if v["n_papers"] > 1)
    parts = []

    parts.append(section(
        "which", "Which file do I want?",
        '<dl class="which">'
        '<dt><a href="#variants">variants</a></dt><dd>How much has been published about a variant? Start here.</dd>'
        '<dt><a href="#evidence">evidence</a></dt><dd>What exactly did a paper say?</dd>'
        '<dt><a href="#literature">literature</a></dt><dd>Which papers were looked at, read or not?</dd></dl>',
        '<p>Each comes as CSV and as JSON Lines with the same rows; see <a href="#formats">formats</a>.</p>'))

    parts.append(section(
        "variants", "variants: one row per variant",
        f"<p>Records are normalized with Ensembl VEP and grouped by protein change ({escape(np_)}), or by coding "
        f"change ({escape(tx)}) when there is none. <code>coding_keys</code> lists every nucleotide change in a "
        f"group.</p>"
        "<p>The same family is often reported more than once and papers carry "
        "no patient identifiers, so no count of people can be exact. "
        f"{escape(RESIDUAL_RISK)}</p>"
        "<h3>Read before using</h3>"
        + _list([x for x in (
                 escape(rel.unkeyed_note()),
                 "Reviews are listed in <code>pointer_pmids</code> and add no proband or family counts.",
                 ("A range leaves out every paper without a count, so read it as at least. There are two reasons, "
                  "counted apart: the review could not settle the count (<code>n_papers_unsettled</code>, "
                  "<code>n_papers_unsettled_families</code>, and <code>n_screens_uncounted</code> for "
                  "<code>screened_carriers</code>), or the paper does not state it "
                  "(<code>n_papers_not_stated</code>, <code>n_papers_not_stated_families</code>; mostly cohorts "
                  "that list carriers without kindreds). A range with no count at all is empty, never 0. "
                  "Likewise the inheritance columns (<code>papers_de_novo_confirmed</code>, "
                  "<code>papers_de_novo_assumed</code>, <code>papers_inherited</code>) leave out every paper "
                  "whose inheritance the review could not settle (<code>n_papers_unsettled_inheritance</code>): "
                  "read them as at least, not as papers reporting no such case."),
                 ("<code>completeness</code> is the review's grade. It is <code>partial</code> where some paper's "
                  "count could not be settled, and <code>variant_only</code> where no paper's proband count could "
                  "be settled: the variant is reported, nothing more. A count the paper does not state leaves a "
                  "variant <code>complete</code>, since the review upheld everything the paper says. In the "
                  "evidence file, <code>unsettled</code> and <code>not_stated</code> name the empty columns of "
                  "each kind."),
                 ("To join the evidence file, match <code>variant_id</code> in both. It is empty in an evidence row "
                  "that has no row here.")) if x]),
        _facts([("Rows", f"{len(rel.variants)}, {multi} reported in more than one paper"), ("Key", "variant_id")])
        + _files(data, "variants"),
        _columns(schemas.VariantRow)))

    parts.append(section(
        "evidence", "evidence: one row per variant per paper",
        "<p>What one paper says about one variant, with the sentences that say it; how each record was read and "
        'reviewed is on the <a href="pipeline.html">Pipeline</a> page. '
        f"Which records it holds: {escape(rel.selection())}</p>"
        "<h3>Read before using</h3>"
        + _list([("The review is a second pass of the same model, not a person. Every quote is checked to appear word for "
                  "word in the paper, which catches an invented quote but not a real sentence applied to the "
                  "wrong patient."),
                 ("<code>completeness</code> is <code>partial</code> where the review could not settle a field, "
                  "which <code>unsettled</code> names and which is left empty, never 0"
                  + (". Every row is here, with its counts, whatever the review found; <code>reviewer_verdict</code> "
                     "and <code>review_flags</code> say which were not checked." if rel.include_all else
                     ". Every number given was judged stated by the review in the text that was read: the full "
                     "text where it was open, otherwise the abstract.")),
                 ("A row whose <code>unsettled</code> names <code>gene</code>, <code>variant_as_written</code> or "
                  "<code>evidence_quotes</code> is weaker evidence: the paper may never name the variant, or the "
                  "review could not settle that a person carries it. It has no <code>variant_id</code> and no "
                  "ClinVar columns. Leave these rows out to count carriers."),
                 ("An empty count or field means the paper does not say, or the review could not settle it. A 0 means "
                  "the paper says there were none."),
                 "<code>figure_sourced</code> marks a record read from a machine transcription of a figure.",
                 ("<code>abstract_only</code> marks a record read from the title and abstract alone, because "
                  "PubMed Central has no full text for the paper or its publisher withholds it; its counts and "
                  "phenotypes are what the abstract states. "
                  + ("Records read from a title alone are flagged <code>title_only</code>." if rel.include_all
                     else "A paper with a title and no abstract releases nothing.")),
                 ("<code>reported_family_before</code> yes means the paper says these patients were published "
                  "before, so their counts may repeat another row's."),
                 ("<code>article_license</code> is the article's license as Europe PMC records it. It covers the "
                  "paper's quotes, not <code>clinvar_unreported</code>, a laboratory's sentence. An empty value is "
                  "not permission: some articles are free to read and permit no reuse."),
                 ("The <code>clinvar_</code> columns say whether ClinVar has the variant and knows this paper. "
                  "Filter on <code>clinvar_knows_paper</code> false for papers it does not cite, which is a missing "
                  "citation, not evidence about the variant.")]),
        _facts([("Rows", f"{len(rel.evidence)}, from {len({e['pmid'] for e in rel.evidence})} papers"),
                ("Key", "record_key")])
        + _files(data, "evidence"),
        _columns(schemas.EvidenceRow)))

    earlier = next(p["n"] for bd in rel.funnel["breakdowns"] if bd["id"] == "extraction"
                   for p in bd["parts"] if p["id"] == "earlier_rule")
    status_items = [f"<code>{escape(s)}</code> ({status_counts.get(s, 0):,}): {escape(m)}"
                    for s, m in STATUS_MEANINGS.items()]
    parts.append(section(
        "literature", "literature: every paper considered",
        "<p>Every paper found, read or not, so a missing variant can be told apart from an unread paper. Relevant "
        "papers waiting to be read are <code>kept_not_read</code> or <code>kept_pending</code>.</p>"
        "<h3>Read before using</h3>"
        + _list([x for x in (
            ("Kept papers with a full text in PubMed Central are read in full; the rest from the abstract, or from "
             "the title when there is none. A variant missing here may still be published."),
            (f"<code>extracted</code> includes {earlier:,} {'paper' if earlier == 1 else 'papers'} today's "
             "triage judges not relevant but an earlier version kept, so <code>not_relevant</code> here is "
             "that many fewer than triage's count on the <a href=\"pipeline.html\">Pipeline</a> page.")
            if earlier else "") if x])
        + "<h3>Statuses</h3>" + _list(status_items),
        _facts([("Rows", f"{len(rel.literature):,}"), ("Key", "identity: the PMID, else the DOI, else a title hash")])
        + _files(data, "literature"),
        _columns(schemas.LiteratureRow)))

    parts.append(section(
        "formats", "Formats",
        "<pre>import pandas as pd\n"
        "variants = pd.read_json(\"variants.jsonl\", lines=True)\n"
        "evidence = pd.read_csv(\"evidence.csv\")</pre>"
        "<pre>variants &lt;- jsonlite::stream_in(file(\"variants.jsonl\"))\n"
        "evidence &lt;- read.csv(\"evidence.csv\")</pre>",
        _list(["<strong>CSV</strong> opens in any spreadsheet. List columns are joined with <code> | </code>.",
               ("<strong>JSON Lines</strong> is one JSON object per line, for programs; lists stay lists, and the "
                "<code>clinvar_</code> columns are one object, <code>clinvar</code>, null when ClinVar has no record."),
               ('<a href="data/datapackage.json"><strong>datapackage.json</strong></a> describes every file, '
                'column and type as a <a href="https://specs.frictionlessdata.io/data-package/">Frictionless Data '
                "Package</a>."),
               ('<a href="data/README.txt"><strong>README.txt</strong></a> carries the notice, license and sources with the '
                "files."),
               ('<a href="data/funnel.json"><strong>funnel.json</strong></a> is every stage of the pipeline as '
                'counts, the numbers on the <a href="pipeline.html">Pipeline</a> page.'),
               ('<a href="data/geography.json"><strong>geography.json</strong></a> counts papers by the first '
                f"author's country. {escape(ACCURACY)}")])))

    repo = f' (<a href="{escape(__repository__)}">GitHub</a>)' if __repository__ else ""
    parts.append(section(
        "citing", "Citing",
        "<p>The facts are the papers': cite them from each row's <code>citation</code>, <code>pmid</code> and "
        "<code>doi</code>.</p>"
        '<p>How to cite the sources the release draws on, ClinVar and Ensembl among them, is on the '
        '<a href="sources.html">Sources</a> page.</p>',
        "<p>Cite this release as \u201cCOL4A1/COL4A2 published variant evidence, version "
        f"{escape(__version__)}\u201d{repo}.</p>"))
    return "\n".join(parts)
