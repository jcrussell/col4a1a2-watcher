"""Where the release's data comes from, said once: the Sources page, the datapackage's
`sources` and the README's sources block all render from `SOURCES`.

The public wording, shortened from `docs/sources.md`, which holds the analysis behind
it: rates, the evidence for each source's terms, and the sources deliberately not
used. A terms claim here is attributed to the source that makes it, never asserted
in our own voice beyond what that page records.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from col4a1a2.schemas import CLINVAR_CAVEAT
from col4a1a2.sources.supplements import BUNDLE_RATE_KEY


@dataclass(frozen=True)
class Source:
    key: str
    name: str
    url: str
    used_for: str
    # What may be done with it, attributed, and what of it this release passes on.
    terms: str
    # How the source asks to be cited, where it asks.
    cite: str = ""
    # A statement of the source's own that must travel with its data, verbatim.
    caveat: str = ""
    # The hosts (`config` `[rates]` keys, or the hosts of `sources/` modules' URLs) it accounts for.
    hosts: tuple[str, ...] = ()
    # Artwork the site draws, not data the release holds: credited in a short note at the page's foot, and
    # left out of the datapackage and the README, whose files hold none of it.
    drawn: bool = False


ARTICLE_TERMS = ("Each article stays under its own copyright and license, stated in its XML. The release passes "
                 "on facts and short quotes, each with its citation, never a whole article or a supplementary file.")

SOURCES: tuple[Source, ...] = (
    Source("europepmc", "Europe PMC", "https://europepmc.org",
           "Searching the literature, by title and abstract and by full text; titles, abstracts, author lists and affiliations; open-access full texts; "
           "and, where PMC on AWS has none, supplementary files and figure images.",
           ARTICLE_TERMS, hosts=("www.ebi.ac.uk", BUNDLE_RATE_KEY)),
    Source("pmc_s3", "PMC Article Datasets on AWS", "https://registry.opendata.aws/ncbi-pmc/",
           "Supplementary files and figure images, before Europe PMC's; and the supplementary tables of papers the "
           "first screen rejected whose text names a gene.",
           "Source: the National Library of Medicine (NLM); this use implies no endorsement by NLM. "
           + ARTICLE_TERMS, hosts=("pmc-oa-opendata.s3.amazonaws.com",)),
    Source("ncbi", "NCBI E-utilities and PubMed Central", "https://www.ncbi.nlm.nih.gov/books/NBK25501/",
           "Full texts from PubMed Central, including those of papers the first screen rejected, read again "
           "for a carrier variant; and the PubMed IDs that ClinVar's COL4A1 and COL4A2 records cite.",
           ARTICLE_TERMS + " From the ClinVar searches only PubMed IDs are kept.",
           hosts=("eutils.ncbi.nlm.nih.gov",)),
    Source("pubtator", "PubTator 3", "https://www.ncbi.nlm.nih.gov/research/pubtator3/",
           "Searching the literature by gene and variant, and the variant mentions it links to a gene.",
           "An NCBI resource. Only identifiers and its annotations are read. The literature table records which "
           "papers it found (found_by); none of its annotations are published.",
           hosts=("www.ncbi.nlm.nih.gov",)),
    Source("clinvar", "ClinVar", "https://www.ncbi.nlm.nih.gov/clinvar/",
           "ClinVar's own classification and review status of each variant, the papers it cites, and who submitted "
           "it and when, from its bulk files, under the release named in the variants table's notes; and the one "
           "sentence of a submission that says a variant is not in the literature. Nothing here derives a "
           "classification.",
           "NCBI's policies (read 2026-12-22): “NCBI itself places no restrictions on the use or distribution of "
           "the data contained therein”, and some submitters “may claim patent, copyright, or other intellectual "
           "property rights” in what they submitted. ClinVar asks those who distribute its data to credit it as the "
           "source. Each sentence is its submitter's, named and dated beside it. "
           "No text is taken from OMIM's or GeneReviews' submissions, whose content has its own copyright.",
           cite="ClinVar (Landrum MJ et al., PMID 29165669), with the release named in the variants table's notes, "
                "and the submitter for anything a submission says.",
           caveat=CLINVAR_CAVEAT, hosts=("ftp.ncbi.nlm.nih.gov",)),
    Source("ensembl", "Ensembl VEP", "https://www.ensembl.org",
           "Variant keys on the reference transcripts, GRCh38 positions, and GRCh37 positions mapped to GRCh38.",
           "Ensembl's disclaimer (checked 2026-11-01): “Ensembl imposes no restrictions on access to, or "
           "use of, the data provided.” No VEP plugin is used.",
           cite="as Ensembl asks: https://www.ensembl.org/info/about/publications.html",
           hosts=("rest.ensembl.org",)),
    Source("pfam", "Pfam", "https://www.ebi.ac.uk/interpro/entry/pfam/",
           "The NC1 domain drawn along each gene on the About page, as Ensembl release 116 reports them.",
           "Pfam is an EMBL-EBI resource. EMBL-EBI's terms of use (revised 2026-10-14): “EMBL-EBI itself places "
           "no additional restrictions on the use or redistribution of the data”, and it “expects attribution”. "
           "A Pfam-specific license statement has not been read. Only the NC1 domains' residue numbers are drawn.",
           drawn=True),
    Source("map", "Natural Earth and world-atlas", "https://www.naturalearthdata.com",
           "The world map on the Pipeline page.",
           "Natural Earth is public domain. The map is projected from world-atlas's copy of it, whose ISC "
           "license is kept beside the vendored file in the repository.",
           drawn=True),
)

# In `[rates]` for a source that is planned, not used (`docs/sources.md`, Planned): never on the page.
PLANNED_HOSTS = frozenset({"gnomad.broadinstitute.org"})


def hosts() -> set[str]:
    return {h for s in SOURCES for h in s.hosts}


def data_sources() -> tuple[Source, ...]:
    """The sources of the release's data, without the site's artwork."""
    return tuple(s for s in SOURCES if not s.drawn)


def datapackage_sources() -> list[dict]:
    """Frictionless `sources` entries: `title` and `path`, as the spec has them."""
    return [{"title": f"{s.name}: {s.used_for}", "path": s.url} for s in data_sources()]


def readme_block() -> list[str]:
    """The README's sources, for files held without the site: what each gives, its terms, how to cite it."""
    out = ["Sources:"]
    for s in data_sources():
        out.append(" ".join(x for x in (f"- {s.name} ({s.url}): {s.used_for}", s.terms,
                                         f"Cite: {s.cite}" if s.cite else "", s.caveat) if x))
    return out


_URL = re.compile(r"https://[^\s)]+[^\s).,;]")


def _linked(text: str) -> str:
    """Escaped text with its URLs as links."""
    from html import escape

    out, at = [], 0
    for m in _URL.finditer(text):
        out += [escape(text[at:m.start()]), f'<a href="{escape(m.group(0))}">{escape(m.group(0))}</a>']
        at = m.end()
    return "".join(out) + escape(text[at:])


def page_body(clinvar_release: str = "", model: str = "") -> str:
    from html import escape

    from col4a1a2.publish import model_name
    from col4a1a2.publish.downloads import section

    by = f"a large language model (Anthropic's {model_name(model)})" if model else "a large language model"
    lede = ("<p>The facts in this release are the papers': cite them from each row's <code>citation</code>, "
            "<code>pmid</code> and <code>doi</code>. The records were extracted and reviewed by "
            f"{escape(by)}. Below is every source the release draws on, what it takes from each, and on what terms. "
            "The release never redistributes a full text or a supplementary file: it passes on facts and short "
            "quotes with their citations. The release's own license is in the footer, and how to cite it is on "
            '<a href="downloads.html#citing">Downloads</a>. The full analysis of each source\'s terms is in '
            "<code>docs/sources.md</code> in the repository.</p>")
    parts = [section("about-sources", "What the release draws on", lede, "")]
    from col4a1a2 import __repository__

    ask = (f'To report an error, or to ask for a paper\'s records to be removed, <a href="{escape(__repository__)}'
           '/issues" rel="noopener">open an issue in the repository</a>. ' if __repository__ else "")
    parts.append(section("removal", "Corrections and removal", (
        "<p>Records from a paper Europe PMC lists as retracted are left out of the release, and the Literature "
        f"table says so in <code>withdrawn</code>. {ask}A paper removed on request loses all its records, and "
        "with them its quotes and its share of every count; quotes are the paper's own published words and are "
        "never edited. The paper stays listed in the Literature table, marked in <code>withdrawn</code>, so the "
        "count of papers considered still adds up.</p>"), ""))
    for s in data_sources():
        main = f"<p>{escape(s.used_for)}</p><p>{_linked(s.terms)}</p>"
        if s.key == "clinvar" and clinvar_release:
            main += f"<p>This release shows ClinVar's file of {escape(clinvar_release)}.</p>"
        if s.caveat:
            main += f'<p class="caveat">{escape(s.caveat)}</p>'
        aside = f'<p><a href="{escape(s.url)}">{escape(s.url.split("//", 1)[1].rstrip("/"))}</a></p>'
        if s.cite:
            aside += f"<p>Cite: {_linked(s.cite)}</p>"
        parts.append(section(s.key, escape(s.name), main, aside))
    drawn = "".join(f'<li id="{s.key}"><a href="{escape(s.url)}">{escape(s.name)}</a>: {escape(s.used_for)} '
                    f"{escape(s.terms)}</li>" for s in SOURCES if s.drawn)
    parts.append(f'<section id="drawn"><h2>Drawn on the site</h2><ul class="drawn">{drawn}</ul></section>')
    return "\n".join(parts)
