"""The Sources page: every source credited once, from one list, on terms the docs record."""

import json
import re
from pathlib import Path

from conftest import make_settings

from col4a1a2.publish import sources

SRC = Path(__file__).resolve().parents[1] / "src" / "col4a1a2"


def test_every_rate_limited_host_is_credited_or_planned(tmp_path):
    """A host with a rate of its own must be a credited source's, or planned.

    A host missing from `[rates]` runs at the default rate and escapes this check, so the next test also
    reads the URLs the source modules request.
    """
    st = make_settings(tmp_path)
    assert set(st.rates) == sources.hosts() | sources.PLANNED_HOSTS
    assert not sources.hosts() & sources.PLANNED_HOSTS
    assert len(sources.hosts()) == sum(len(s.hosts) for s in sources.SOURCES), "a host credited twice"


def _requested_hosts() -> set[str]:
    """The https hosts in the string literals of every module that talks to `http.PoliteClient`.

    Docstrings are skipped, so a URL mentioned in prose is not mistaken for one requested; f-string parts
    are read, so a URL built around a variable is not missed. The site's own pages (publish/) only link.
    """
    import ast

    hosts = set()
    for p in SRC.rglob("*.py"):
        text = p.read_text()
        if "publish" in p.parts or not re.search(r"PoliteClient|client\.(get|request|download)", text):
            continue
        tree = ast.parse(text)
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                hosts |= set(re.findall(r"https://([a-z0-9.-]+)", n.value))
    return hosts


def test_every_host_a_module_requests_is_credited():
    asked = _requested_hosts()
    assert {"eutils.ncbi.nlm.nih.gov", "rest.ensembl.org"} <= asked, "the scan reads the source modules"
    assert asked <= sources.hosts() | sources.PLANNED_HOSTS, asked - sources.hosts()


def test_the_page_datapackage_and_readme_render_from_one_list(tmp_path):

    from col4a1a2 import publish

    st = make_settings(tmp_path)
    rel = publish.gather(st)
    publish.write(rel, tmp_path / "s")
    pkg = json.loads((tmp_path / "s" / "data" / "datapackage.json").read_text())
    assert [x["title"].split(":")[0] for x in pkg["sources"]] == [s.name for s in sources.data_sources()]
    assert len(sources.data_sources()) < len(sources.SOURCES), "artwork is credited on the page, not as data"
    assert all(set(x) == {"title", "path"} for x in pkg["sources"]), "Frictionless sources: title and path"
    readme = (tmp_path / "s" / "data" / "README.txt").read_text()
    page = (tmp_path / "s" / "sources.html").read_text()
    for s in sources.SOURCES:
        assert (s.name in readme) != s.drawn, "the README names the data's sources and only those"
        assert f'id="{s.key}"' in page
    assert sources.CLINVAR_CAVEAT in readme and sources.CLINVAR_CAVEAT in page
    assert "Cite:" in readme and "no endorsement by NLM" in readme, "the README carries terms and citations"
    for name in ("index.html", "data.html", "pipeline.html", "downloads.html", "sources.html"):
        html = (tmp_path / "s" / name).read_text()
        assert 'href="sources.html"' in html, f"{name}: Sources in the nav"
        footer = html.split("<footer>", 1)[1].split("</footer>", 1)[0]
        assert "ClinVar" not in footer, f"{name}: the footer is our license alone"
