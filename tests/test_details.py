"""The Data page's row details, run: the drop-down's own functions over rows, read back as text."""

import json
import shutil
import subprocess

import pytest

from col4a1a2 import publish

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs node")

# As much of a document as the functions touch: nodes that hold children and give back their text.
DOM = """
function Node(t) { this.t = t; this.kids = []; }
Node.prototype = {appendChild: function (n) { this.kids.push(n); return n; }, setAttribute: function () {},
  set textContent(s) { this.kids = [{t: "#", s: s}]; }};
function text(n) { return n.t === "#" ? n.s : n.kids.map(text).join(/^(div|p|li|dd|dt|h3|h4|blockquote|cite)$/.test(n.t) ? "" : " "); }
function lines(n) { return n.t === "#" ? [n.s] : /^(p|li|dt|dd|h3|h4)$/.test(n.t) ? [text(n)] : [].concat.apply([], n.kids.map(lines)); }
var document = {createElement: function (t) { return new Node(t); }, createTextNode: function (s) { return {t: "#", s: s}; }};
"""


def _between(src, a, b):
    i = src.index(a)
    return src[i:src.index(b, i)]


def _run(expr, **data):
    js = (publish.JS / "tables.js").read_text(encoding="utf-8")
    code = (DOM + (publish.JS / "common.js").read_text(encoding="utf-8")
            + "var D = " + json.dumps({"include_all": False, **data.pop("D", {})})
            + ", C = {evidence: {}, variants: {}}, G = {phenotype_systems: {}};\n"
            + _between(js, "  function details() {", "  // A pill beside")
            + _between(js, "  function inheritance(r) {", "  var evCols")
            + _between(js, "  function evMatches(", "  var drawEv")
            + _between(js, "  // A row's details, one flow", "  function vaRow(")
            + "".join(f"var {k} = {json.dumps(v)};\n" for k, v in data.items())
            + f"var out = {expr}; process.stdout.write(JSON.stringify([].concat.apply([], [].concat(out).map(lines))));")
    done = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout)


CV = {"match": "coding", "variation_ids": ["10"], "classification": "Uncertain significance", "stars": 1}


def _sub(scv, **kw):
    return {"scv": scv, "variation_id": "10", "submitter": "A Lab", "classification": "Uncertain significance",
            "evaluated": "2024-06-20", **kw}


def _rec(pmid="1", subs=(), said=(), **kw):
    r = {"pmid": pmid, "variant_key": "k", "unsettled": "", "clinvar": {
        **CV, "knows_paper": False, "reporting_papers": 0, "unchecked_papers": 0, "submissions": list(subs),
        "unreported": [{"scv": s, "variation_id": "10", "submitter": "A Lab", "evaluated": "2024-06-20",
                        "sentence": f"{s} found none.", "scope": "literature", "paper_was_out": True} for s in said]}}
    r.update(kw)
    return r


def _clinvar(cv, recs):
    return _run("clinvarSection(cv, recs)", cv=cv, recs=recs)


def test_a_variant_never_looked_up_is_not_said_to_be_missing_from_clinvar():
    assert "Not looked up" in _clinvar(None, [_rec(clinvar=None, variant_key="")])[1]
    assert _clinvar(None, [_rec(clinvar=None)])[1] == "We found no ClinVar record of this variant."


def test_two_submissions_alike_in_all_but_accession_stay_two_and_keep_their_own_sentence():
    got = _clinvar(CV, [_rec(subs=[_sub("SCV1"), _sub("SCV2")], said=["SCV2"])])
    assert "2 submissions" in got
    items = [x for x in got if "A Lab" in x]
    assert len(items) == 2 and ["SCV2 found none." in x for x in items] == [False, True]


def test_papers_on_another_nucleotide_change_are_said_to_be_left_out():
    got = _clinvar(CV, [_rec("1"), _rec("2"), _rec("3", clinvar=None)])
    assert "Cites none of the 2 papers on this nucleotide change." in got
    assert any(x.startswith("1 paper here reports another nucleotide change") for x in got)


def test_the_counts_say_why_one_is_missing_and_never_who_the_others_are():
    r = {"n_probands": 4, "n_families": None, "n_carriers": 6, "n_carriers_unaffected": None, "n_tested": 31058,
         "not_stated": "n_families, n_carriers_unaffected"}
    assert _run('el("p", {text: people(r)})', r=r) == ["4 probands, 6 carriers in all, 31,058 tested; families not stated"]
    r = {"n_probands": None, "n_families": 1, "n_carriers": 3, "n_carriers_unaffected": 2, "n_tested": 9, "not_stated": ""}
    assert _run('el("p", {text: people(r)})', r=r) == ["1 family, 3 carriers in all, 2 of them unaffected, 9 tested; probands not settled by the review"]


def test_a_held_back_record_says_so_on_its_card():
    r = _rec(citation="A. 2020.", paper_type="case_report", variant_as_written="c.1A>G", n_probands=1, n_families=1,
             n_carriers=1, n_tested=1, not_stated="", phenotype_systems="",
             phenotype_details="stroke", reviewer_verdict="disputed", completeness="held_back", review_flags="disputed",
             evidence_quotes=["q"], extracted_by="m", prompt_version="v1", extracted_at="2026-11-05T00:00:00")
    assert "disputed; held back (disputed)" in _run("paperCard(r, false, cv)", r=r, cv=CV, D={"include_all": True})
    shown = _run("paperCard(r, false, cv)", r=r, cv=CV)
    assert "ClinVar does not cite this paper" in shown and "not stated" in shown and "Review" not in shown


def test_a_rows_own_id_finds_its_records_and_not_one_in_doubt_with_the_same_key():
    recs = [{"variant_id": "NP_1:p.Gly1Arg", "protein_key": "NP_1:p.Gly1Arg", "pmid": "1"},
            {"variant_id": "", "protein_key": "NP_1:p.Gly1Arg", "pmid": "2"}]

    def found(q):
        return _run(f'el("p", {{text: recs.filter(function (r) {{ return evMatches(r, "{q}"); }}).map(function (r) {{ return r.pmid; }}).join(",")}})',
                    recs=recs, rowIds={"np_1:p.gly1arg": True})
    assert found("np_1:p.gly1arg") == ["1"], "the button's search: the row's records only"
    assert found("p.gly1arg") == ["1,2"], "a reader's own search still finds both"
