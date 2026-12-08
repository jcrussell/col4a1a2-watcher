from pathlib import Path

from col4a1a2.sources.fulltext import jats_to_text

FIX = Path(__file__).parent / "fixtures"


def test_case_report_parses():
    pt = jats_to_text((FIX / "PMC13693400.xml").read_bytes())
    assert pt.pmcid == "PMC13693400"
    assert "COL4A1" in pt.title
    assert len(pt.abstract) > 200
    assert len(pt.body) > 5000
    assert "<" not in pt.body and "</" not in pt.abstract
    assert pt.n_tables >= 1
    assert "[TABLE]" in pt.body
    assert "References" not in pt.body.split("\n")[0]


def test_cohort_paper_parses():
    pt = jats_to_text((FIX / "PMC13148870.xml").read_bytes())
    assert pt.pmcid == "PMC13148870"
    assert len(pt.body) > 10000
    text = pt.as_prompt_text()
    assert text.startswith("TITLE:")
    assert "ABSTRACT:" in text and "BODY:" in text


def test_bibliographic_xrefs_removed():
    xml = b"""<article><front><article-meta><article-title>T</article-title></article-meta></front>
    <body><sec><title>Intro</title><p>Known fact<xref ref-type="bibr" rid="r1">1</xref>. Next.</p></sec>
    <sec><title>References</title><p>should be dropped</p></sec></body></article>"""
    pt = jats_to_text(xml)
    assert "Known fact. Next." in pt.body
    assert "should be dropped" not in pt.body


def test_front_matter_alone_is_not_a_full_text():
    """PMC serves some articles as title and abstract only, saying so in a comment."""
    xml = (b'<article><front><article-meta><title-group><article-title>A COL4A1 family</article-title>'
           b'</title-group><abstract><p>We report c.1G&gt;A.</p></abstract></article-meta></front>'
           b'<!--The publisher of this article does not allow downloading of the full text in XML form.-->'
           b'</article>')
    pt = jats_to_text(xml)
    assert pt.abstract and not pt.is_full_text
    assert jats_to_text((FIX / "PMC13693400.xml").read_bytes()).is_full_text


def test_ncbi_articleset_wrapper_keeps_the_body():
    """NCBI efetch wraps the article in <pmc-articleset>; the body is still found."""
    inner = (b'<article><front><article-meta><title-group><article-title>T</article-title></title-group>'
             b'<abstract><p>Abstract.</p></abstract></article-meta></front>'
             b'<body><sec><title>Results</title><p>The proband carried c.2263G&gt;A.</p></sec></body></article>')
    wrapped = b'<?xml version="1.0"?><pmc-articleset>' + inner + b'</pmc-articleset>'
    pt = jats_to_text(wrapped)
    assert "c.2263G>A" in pt.body and pt.is_full_text
    assert pt.body == jats_to_text(inner).body


def test_paragraphs_beside_sections_are_kept():
    xml = (b'<article><front><article-meta><article-title>T</article-title></article-meta></front>'
           b'<body><p>A loose opening paragraph naming c.1G&gt;A.</p>'
           b'<sec><title>Results</title><p>Sectioned text.</p></sec>'
           b'<p>A loose closing paragraph.</p></body></article>')
    body = jats_to_text(xml).body
    assert body.index("loose opening") < body.index("# Results") < body.index("loose closing")


def test_a_body_of_sections_renders_as_before():
    """The level-0 body section must not change any text that had no loose
    paragraphs, or every paper's hash would change and be re-extracted."""
    xml = (b'<article><front><article-meta><article-title>T</article-title></article-meta></front>'
           b'<body><sec><title>Intro</title><p>One.</p><sec><title>Sub</title><p>Two.</p></sec></sec>'
           b'<sec><title>Methods</title><p>Three.</p></sec></body></article>')
    assert jats_to_text(xml).body == "# Intro\n\nOne.\n\n## Sub\n\nTwo.\n\n# Methods\n\nThree."
