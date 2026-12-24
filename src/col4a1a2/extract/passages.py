"""Triage an open paper on the passages of its text that name COL4A1 or COL4A2.

The abstract of a cohort rarely names the genes, so a model shown only the
abstract turns the paper down and pattern scans have to rescue it. Here Python
finds the sentences and table rows that name a gene, with their context, and
the model is asked once, about those. Measured on 447 papers already extracted
and 300 rejected ones (docs/validation.md, sections 11 to 13): it skips 77% of
the papers that yield no record, and every paper with a record it answers "no"
to has a variant written beside the gene, which is why `triage.promote_on_body`
still keeps such a paper, to be extracted last.

A paper with no open text is asked about on its abstract (`triage.llm_verdict`).
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from col4a1a2.digest import sha256_text
from col4a1a2.patterns import BODY_UNIT_SPLIT, BODY_VARIANT, GENE_RE

if TYPE_CHECKING:
    from col4a1a2.extract.llm import Reply

log = logging.getLogger("col4a1a2")

# The version names the prompt and the passages together: verdicts are cached under it.
PASSAGES_PROMPT_VERSION = "p2"
MAX_TOKENS = 2000
MAX_CHARS = 8000        # of passages, the ones with a variant first
MAX_BLOCK_CHARS = 2000  # of one table or run of sentences, so no one table takes the whole allowance
MAX_UNIT_CHARS = 900    # around the gene; a wide row or an unpunctuated paragraph can run to thousands
MAX_ABSTRACT_CHARS = 3000
# Other ways to name the genes. A paper with one of these and no symbol is kept unasked.
OTHER_NAMES = re.compile(r"HANAC|collagen,? (?:type )?(?:IV|4)|type (?:IV|4) collagen|\(IV\)", re.IGNORECASE)

SYSTEM = """You check whether a paper is worth extracting for a database of people who carry COL4A1 or COL4A2 variants.

You get the paper's title, its abstract, and every passage we found in its text and supplementary tables that names COL4A1 or COL4A2, under its section heading or its table's caption and header. If the passages were cut for length, a note says so.

Answer "yes" if any passage shows that at least one person this paper reports first-hand carries a germline variant in COL4A1 or COL4A2 itself. That covers patients, their relatives (a brother mentioned in the family history counts), fetuses, controls and study participants. The variant may be of uncertain significance, may be a deletion or duplication that includes the gene, and need not be specified: "one patient had a COL4A1 mutation" and a results table counting patients per gene both count. It need not be the paper's topic or explain the disease.

Answer "no" if no passage shows such a person. That is the answer when the gene is only on a sequencing panel or a list of candidate genes; when only its expression, methylation or protein is measured; when the passages are background about the gene or its diseases; when the variants are in another gene (COL4A3, COL4A4, COL4A5 and COL4A6 are other genes), are common SNPs from an association study, are somatic mutations in tumors, or are in animals or cells; and when the people were reported by other papers this one cites, reviews or pools.

Answer "unclear" only if a passage does mention a carrier or a variant and you cannot tell whether the person is this paper's own or whether the variant is germline. Passages that mention no carrier at all are "no"."""


class PassageVerdict(BaseModel):
    own_carrier: Literal["yes", "no", "unclear"] = Field(
        description="Does a person this paper studied carry a germline COL4A1/COL4A2 variant?")
    reason: str = Field(description="One short clause naming the deciding passage")


def _clip(unit: str) -> str:
    """The unit, or the part of a long one around the first gene symbol."""
    if len(unit) <= MAX_UNIT_CHARS:
        return unit
    m = GENE_RE.search(unit)
    start = max(0, (m.start() if m else 0) - MAX_UNIT_CHARS // 2)
    return unit[start: start + MAX_UNIT_CHARS]


def _prose_blocks(line: str) -> list[tuple[bool, str]]:
    """Runs of sentences around each gene mention in a paragraph, one either side, overlapping runs merged."""
    units = [u for u in BODY_UNIT_SPLIT.split(line) if u.strip()]
    hits = [i for i, u in enumerate(units) if GENE_RE.search(u)]
    runs: list[list[int]] = []
    for i in hits:
        lo, hi = max(0, i - 1), min(len(units) - 1, i + 1)
        if runs and lo <= runs[-1][1] + 1:
            runs[-1][1] = hi
        else:
            runs.append([lo, hi])
    return [(any(BODY_VARIANT.search(units[i]) for i in hits if lo <= i <= hi),
             " ".join(_clip(u) for u in units[lo: hi + 1])) for lo, hi in runs]


def blocks(text: str) -> list[tuple[bool, str]]:
    """Each place the text names a gene, as (does it write a variant there, the passage with its context).

    Read by line, since a table row is a line and its header may hold a period.
    A table gives its caption, its header and its matching rows once; a
    paragraph gives the sentences around each mention under its section heading.
    """
    out: list[tuple[bool, str]] = []
    heading, table, rows = "", [], []

    def close_table() -> None:
        if rows:
            body = [x for x in rows if x not in table]
            out.append((any(BODY_VARIANT.search(x) for x in body), "\n".join([*(t[:500] for t in table), *map(_clip, body)])))
        rows.clear()

    for line in (x.strip() for x in text.split("\n")):
        if not line:
            continue
        if line.startswith("[TABLE]"):
            close_table()
            table = [line]
        elif table and " | " in line:
            if len(table) < 3:  # the caption, the header and one more row: some tables have a two-row header
                table.append(line)
            if GENE_RE.search(line):
                rows.append(line)
        else:
            close_table()
            table = []
            if line.startswith(("#", "===")):
                heading = line
            elif GENE_RE.search(line):
                out += [(v, f"[{heading.strip('#= ')}] {b}" if heading else b) for v, b in _prose_blocks(line)]
    close_table()
    return out


def passages(text: str) -> list[str]:
    """The passages shown to the model: those writing a variant first, then in text order, up to `MAX_CHARS`."""
    seen, kept, size, cut = set(), [], 0, False
    for _, b in sorted(blocks(text), key=lambda x: not x[0]):  # stable: text order within each group
        if b in seen:
            continue
        seen.add(b)
        if len(b) > MAX_BLOCK_CHARS:
            b, cut = b[:MAX_BLOCK_CHARS], True
        if size + len(b) > MAX_CHARS:
            cut = True
            continue
        kept.append(b)
        size += len(b)
    return [*kept, "(Some passages were cut for length.)"] if cut else kept


class Unpaid(Exception):
    """The budget is spent and the archive holds no answer to this question."""


class OverBudget:
    """A client for a run past its budget: the archive answers first, and anything it lacks is not asked."""

    @property
    def messages(self):
        raise Unpaid


def names_no_gene(text: str) -> bool:
    return not GENE_RE.search(text) and not OTHER_NAMES.search(text)


def user_message(paper: dict, found: list[str]) -> str:
    return (f"TITLE: {paper.get('title') or ''}\n\nABSTRACT: {(paper.get('abstract') or '(none)')[:MAX_ABSTRACT_CHARS]}"
            "\n\nPASSAGES:\n\n" + "\n\n---\n\n".join(found))


def ask(client, paper: dict, found: list[str], policy) -> tuple[PassageVerdict, Reply]:
    from col4a1a2.extract.llm import call, system_block

    user = user_message(paper, found)
    reply = call(client, site="passages", max_tokens=MAX_TOKENS, system=system_block(SYSTEM),
                 messages=[{"role": "user", "content": user}], output_format=PassageVerdict, fallbacks=False,
                 request={"prompt_version": PASSAGES_PROMPT_VERSION, "input_sha256": sha256_text(user)},
                 **policy.kwargs())
    return reply.require(RuntimeError), reply


def passages_verdict(client, cache, meter, policy, pmid: str, title: str, abstract: str | None, text: str) -> dict | None:
    """The answer about one open paper: a cached row, a new one, or None if it could not be asked.

    {} when there is no passage to show, because the text names the genes only
    another way, or only in a heading or a table's caption; the caller then asks
    about the abstract. A failed call is None, so the paper waits for a later run
    rather than being kept on no evidence.
    """
    from col4a1a2.extract.llm import account_error

    paper, found = {"title": title, "abstract": abstract}, passages(text)
    if not found:
        return {}
    digest = sha256_text(user_message(paper, found))
    held = cache.lookup((pmid, PASSAGES_PROMPT_VERSION, policy.model), refresh=policy.refresh)
    if held is not None and held.get("input_sha256") == digest:
        return held
    try:
        with meter.metered():
            v, reply = ask(OverBudget() if meter.over_budget() else client, paper, found, policy)
    except Unpaid:
        return None
    except Exception as e:  # never let triage abort a fetch  # noqa: BLE001
        log.warning("triage on passages failed for %s (%s); left for a later run", pmid, type(e).__name__)
        meter.blocked = meter.blocked or account_error(e)
        return None
    return cache.store({"pmid": pmid, "triage_prompt_version": PASSAGES_PROMPT_VERSION, **reply.provenance(),
                        "read_full_text": v.own_carrier != "no", "own_carrier": v.own_carrier, "input_sha256": digest,
                        "reason": v.reason, "usage": reply.usage_row()})
