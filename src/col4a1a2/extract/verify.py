"""Quote grounding: every evidence quote must appear verbatim in the source text."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field

from col4a1a2.extract.schema import PaperExtraction, VariantEvidence
from col4a1a2.sources.fulltext import TextRegion

_DASHES = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")
_QUOTES = {0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x00A0: " "}


def normalise(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    s = s.translate(_DASHES).translate(_QUOTES)
    s = re.sub(r"\s+", " ", s)
    return s.strip().casefold()


def find_span(quote: str, text_norm: str) -> tuple[int, int] | None:
    """Where a quote sits in normalised text, as (start, end), or None.

    The end is that of what matched: after the retry below, that is the quote
    without its trailing punctuation, not the quote as given.
    """
    for q in _forms(quote):
        i = text_norm.find(q)
        if i >= 0:
            return i, i + len(q)
    return None


def _forms(quote: str) -> list[str]:
    """What is searched for, in order: the normalised quote, then the quote
    without a trailing citation marker or punctuation difference."""
    q = normalise(quote)
    q2 = re.sub(r"[\s.;:,]+$", "", q)
    return [x for x in dict.fromkeys((q, q2)) if x]


def find_quote(quote: str, text_norm: str) -> int | None:
    """Offset of a quote in normalised text, or None."""
    span = find_span(quote, text_norm)
    return span[0] if span else None


def quote_in_text(quote: str, text_norm: str) -> bool:
    return find_quote(quote, text_norm) is not None


# Joins normalised regions. Not whitespace, so it survives whitespace collapsing,
# and it cannot occur inside a quote, so no quote can match across a seam.
_SEP = "\x00"


def _normalise_regions(source_text: str, regions: Sequence[TextRegion]) -> tuple[str, list[tuple[int, int, TextRegion]]]:
    """Normalise each region separately and record its bounds in the joined string."""
    parts: list[str] = []
    bounds: list[tuple[int, int, TextRegion]] = []
    pos = 0
    for r in regions:
        n = normalise(source_text[r.start : r.end])
        if parts:
            pos += len(_SEP)
        bounds.append((pos, pos + len(n), r))
        parts.append(n)
        pos += len(n)
    return _SEP.join(parts), bounds


def _normalise_mapped(raw: str) -> tuple[str, list[int]] | None:
    """`normalise(raw)` built one character at a time, with each output
    character's index in `raw`; None if the two ways of normalising disagree.

    They agree unless NFKC composes across characters, which it does for
    combining sequences. Disagreement is reported rather than patched, because
    a guessed position would put a highlight on the wrong words.
    """
    out: list[str] = []
    src: list[int] = []
    for i, ch in enumerate(raw):
        piece = unicodedata.normalize("NFKC", ch).translate(_DASHES).translate(_QUOTES)
        for c in piece:
            if re.match(r"\s", c):
                if out and out[-1] == " ":
                    continue
                out.append(" ")
                src.append(i)
            else:
                for folded in c.casefold():
                    out.append(folded)
                    src.append(i)
    # normalise() strips after collapsing; casefold never makes whitespace.
    lead = 0
    while lead < len(out) and out[lead] == " ":
        lead += 1
    trail = len(out)
    while trail > lead and out[trail - 1] == " ":
        trail -= 1
    out, src = out[lead:trail], src[lead:trail]
    built = "".join(out)
    return (built, src) if built == normalise(raw) else None


def locate(quote: str, source_text: str, regions: Sequence[TextRegion] = ()) -> tuple[int, int, TextRegion | None] | None:
    """The quote's position in the raw `source_text`, as grounding matches it.

    Grounding finds a quote in normalised text and needs only which region it
    fell in; a reviewer needs the raw characters to highlight. Same match, same
    rule (`find_span`), regions searched in order as `ground` joins them; the
    position is mapped back character by character, never searched for again.
    Returns (start, end, region), or None when the quote does not ground or
    its region cannot be mapped exactly.
    """
    spans = [(r.start, r.end, r) for r in regions] or [(0, len(source_text), None)]
    norms = [normalise(source_text[start:end]) for start, end, _ in spans]
    # Each form over every region before the next form, as `ground` does on
    # the joined text: the exact quote in a later region wins over the quote
    # without its trailing punctuation in an earlier one.
    for q in _forms(quote):
        for (start, end, region), norm in zip(spans, norms, strict=True):
            a = norm.find(q)
            if a < 0:
                continue
            mapped = _normalise_mapped(source_text[start:end])
            if mapped is None:
                return None
            _, src = mapped
            return start + src[a], start + src[a + len(q) - 1] + 1, region
    return None


def locate_all(quote: str, source_text: str, regions: Sequence[TextRegion] = ()) -> list[tuple[int, int, TextRegion | None]]:
    """Every exact occurrence of `quote`, mapped back as `locate` maps one.

    For highlighting each mention of a variant a record names, so a later
    mention is not taken for a variant nobody recorded. No trailing-punctuation
    retry: a designation either occurs or it does not.
    """
    q = normalise(quote)
    out: list[tuple[int, int, TextRegion | None]] = []
    if not q:
        return out
    for start, end, region in [(r.start, r.end, r) for r in regions] or [(0, len(source_text), None)]:
        raw = source_text[start:end]
        n = normalise(raw)
        i = n.find(q)
        if i < 0:
            continue
        mapped = _normalise_mapped(raw)
        if mapped is None:
            continue
        _, src = mapped
        while i >= 0:
            out.append((start + src[i], start + src[i + len(q) - 1] + 1, region))
            i = n.find(q, i + len(q))
    return out


def _region_at(offset: int, bounds: Sequence[tuple[int, int, TextRegion]]) -> TextRegion | None:
    for start, end, r in bounds:
        if start <= offset < end:
            return r
    return None


def named_only_in_figures(v: VariantEvidence, text_norm: str, bounds: Sequence[tuple[int, int, TextRegion]]) -> bool:
    """The variant's designations occur in the text, and every occurrence is in a figure's transcription.

    Where the quotes sit does not show this: a record can pair a designation read off a figure with a general
    sentence from the body, and nothing an author wrote then names the variant.
    """
    kinds = set()
    for name in (v.variant_as_written, v.variant_hgvs_c, v.variant_hgvs_p):
        q = normalise(name)
        i = text_norm.find(q) if q else -1
        while i >= 0:
            region = _region_at(i, bounds)
            kinds.add(region.kind if region else None)
            i = text_norm.find(q, i + len(q))
    return kinds == {"figure_transcript"}


@dataclass
class GroundingReport:
    pmid: str
    total_quotes: int = 0
    grounded_quotes: int = 0
    ungrounded: list[tuple[str, str]] = field(default_factory=list)  # (variant as_written, quote)
    # Provenance, computed from where each quote matched rather than self-reported.
    quote_regions: list[tuple[int, str, str]] = field(default_factory=list)  # (variant index, as_written, "kind:label")
    region_counts: dict[str, int] = field(default_factory=dict)              # kind -> grounded quote count
    figure_sourced: list[str] = field(default_factory=list)                   # ANY figure-transcription support, or named only there
    model_transcribed_only: list[str] = field(default_factory=list)          # ... and no other support at all

    @property
    def needs_review(self) -> bool:
        return bool(self.ungrounded) or bool(self.figure_sourced)


def ground(
    extraction: PaperExtraction,
    source_text: str,
    regions: Sequence[TextRegion] = (),
) -> GroundingReport:
    """String-match every evidence quote against the text that was sent to the model.

    With `regions`, also records which region each quote matched, so a fact taken
    from a deterministically parsed supplement can be told apart from one taken
    from a model-generated figure transcription. Without regions the whole text
    is matched as one string.

    Note that region matching is marginally stricter: a quote spanning the seam
    between two regions does not ground. That is correct, since such a quote is
    not verbatim in either source.
    """
    if regions:
        text_norm, bounds = _normalise_regions(source_text, regions)
    else:
        text_norm, bounds = normalise(source_text), []

    rep = GroundingReport(pmid=extraction.pmid)
    for idx, v in enumerate(extraction.variants):
        # Functional evidence is one sentence of the model's own prose rather
        # than a quote, so it is not grounded. Only `evidence_quotes` claims to
        # be verbatim.
        quotes = list(v.evidence_quotes)
        kinds: set[str] = set()
        for q in quotes:
            rep.total_quotes += 1
            at = find_quote(q, text_norm)
            if at is None:
                rep.ungrounded.append((v.variant_as_written, q))
                continue
            rep.grounded_quotes += 1
            region = _region_at(at, bounds)
            if region is not None:
                kinds.add(region.kind)
                tag = f"{region.kind}:{region.label}" if region.label else region.kind
                rep.quote_regions.append((idx, v.variant_as_written, tag))
                rep.region_counts[region.kind] = rep.region_counts.get(region.kind, 0) + 1
        # Only meaningful when something grounded: a variant with no grounded quote
        # at all is already a louder, different problem.
        # "Any figure support" is the flag the published provenance column wants.
        # Exclusivity is too strict to be useful on its own: a model can pair a
        # figure quote with a generic body sentence ("variants are shown in
        # Figure 4") and escape it, even when every record came from a figure.
        if "figure_transcript" in kinds or named_only_in_figures(v, text_norm, bounds):
            rep.figure_sourced.append(v.variant_as_written)
        if kinds == {"figure_transcript"}:
            rep.model_transcribed_only.append(v.variant_as_written)
    return rep
