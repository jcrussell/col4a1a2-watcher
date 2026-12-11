"""`locate`: grounding's own match, mapped back to raw characters for a highlight."""

import pytest

from col4a1a2.extract.verify import find_span, locate, locate_all, normalise
from col4a1a2.sources.fulltext import TextRegion


def _check(text, quote, regions=()):
    hit = locate(quote, text, regions)
    assert hit is not None, quote
    s, e, _ = hit
    got, want = normalise(text[s:e]), normalise(quote)
    # The raw span normalises to what matched: the quote, or the quote without
    # the trailing punctuation the retry tolerates.
    assert got == want or (want.startswith(got) and want[len(got):].strip(" .;:,") == ""), (got, want)
    return s, e


@pytest.mark.parametrize("text,quote", [
    ("The proﬁle was normal.", "The profile was normal"),            # ligature: one char becomes two
    ("Renal ultrasound   was\n normal.", "Renal ultrasound was normal"),  # NBSP and collapsed whitespace
    ("He said “de novo” twice.", 'said "de novo" twice'),        # curly quotes
    ("Die Straße war lang.", "STRASSE war"),                          # casefold expands
    ("Seen in exon 24–25 only.", "exon 24-25"),                      # dash folding
    ("Two carriers (\U0001d441 = 2) were seen.", "(\U0001d441 = 2) were"),  # astral plane
])
def test_the_raw_span_is_the_match(text, quote):
    _check(text, quote)


def test_the_trailing_punctuation_retry_ends_where_the_match_ends():
    text = "inherited from her mother; then"
    s, e = _check(text, "inherited from her mother.")
    assert text[s:e] == "inherited from her mother"
    assert find_span("inherited from her mother.", normalise(text)) == (0, len("inherited from her mother"))


def test_regions_are_searched_in_order_and_reported():
    text = "TITLE: x\n\nBODY:\n   leading spaces then the quote here\n\nTable 1 the quote here"
    body_start = text.index("BODY")
    table_start = text.index("Table 1")
    regions = [TextRegion("title", "", 0, 8), TextRegion("body", "", body_start, table_start - 2),
               TextRegion("supplement", "Table 1", table_start, len(text))]
    s, e, region = locate("the quote here", text, regions)
    assert region.kind == "body" and text[s:e] == "the quote here"
    s, e, region = locate("Table 1 the quote", text, regions)
    assert region.kind == "supplement" and text[s:e] == "Table 1 the quote"


def test_a_quote_that_does_not_ground_is_not_placed():
    assert locate("not in the text", "some other words") is None


def test_every_mention_is_found_and_mapped():
    text = "TITLE: \U0001d441 c.1G>A\n\nBODY:\nWe saw C.1G>A twice: c.1g>a."
    hits = locate_all("c.1G>A", text, [TextRegion("title", "", 0, 15), TextRegion("body", "", 17, len(text))])
    assert [text[s:e] for s, e, _ in hits] == ["c.1G>A", "C.1G>A", "c.1g>a"]
    assert [r.kind for _, _, r in hits] == ["title", "body", "body"]


def test_the_exact_quote_in_a_later_region_wins_as_it_does_in_grounding():
    """`ground` tries the exact quote over the whole text before the quote
    without its trailing punctuation; `locate` must place the same match."""
    text = "The proband carried it, and more.\nThe proband carried it."
    body, supp = TextRegion("body", "", 0, 33), TextRegion("supplement", "S1", 34, len(text))
    _, _, region = locate("The proband carried it.", text, [body, supp])
    assert region is supp
    _, _, region = locate("The proband carried it;", text, [body, supp])
    assert region is body, "no exact match anywhere, so the first region's retry"
