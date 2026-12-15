"""Bundle safety and member classification. No network: a fake client serves bytes."""

import io
import time
import zipfile

import pytest

from col4a1a2.http import DownloadTimeout, Response, ResponseTooLarge
from col4a1a2.sources import supplements as sup
from col4a1a2.sources.fulltext import FigureRef, SupplementRef, jats_inventory


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


class FakeClient:
    """Stands in for PoliteClient. Dependency injection is the house style here."""

    def __init__(self, body: bytes, status: int = 200, stall: bool = False, s3: dict[str, bytes] | None = None,
                 s3_fail: tuple[str, ...] = (), page: int = 1000, listing_body: bytes | None = None):
        self.body = body
        self.status = status
        self.stall = stall
        self.s3 = s3 or {}          # PMC on AWS: key -> bytes
        self.s3_fail = set(s3_fail)  # keys that answer 503
        self.page, self.listing_body = page, listing_body
        self.calls: list[str] = []
        self.stored: dict[str, bytes] = {}

    def peek(self, url, *, params=None, ttl=None):
        body = self.stored.get(str(sorted(params.items())))
        return Response(url, 200, {}, body, True, time.time()) if body is not None else None

    def store(self, url, body, *, params=None, source_url=""):
        self.stored[str(sorted(params.items()))] = body

    def get(self, url, *, params=None, ttl=None, cacheable=True):
        """A ListObjectsV2 answer over `self.s3`, `self.page` keys a page."""
        self.calls.append("LIST")
        if self.listing_body is not None:
            return Response(url, 200, {}, self.listing_body, False, time.time())
        keys = [k for k in sorted(self.s3) if k.startswith(params["prefix"])]
        start = int(params.get("continuation-token") or 0)
        chunk, more = keys[start:start + self.page], start + self.page < len(keys)
        rows = "".join(f"<Contents><Key>{k}</Key><Size>{len(self.s3[k])}</Size></Contents>" for k in chunk)
        body = (f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{rows}'
                f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>"
                + (f"<NextContinuationToken>{start + self.page}</NextContinuationToken>" if more else "")
                + "</ListBucketResult>").encode()
        return Response(url, 200, {}, body, False, time.time())

    def download(self, url, *, max_bytes, deadline_s=120.0, params=None, rate_key=None, read_timeout=None, max_attempts=None):
        self.calls.append("GET")
        key = url.split(".amazonaws.com/", 1)[1] if ".amazonaws.com/" in url else None
        if key is not None:
            if key in self.s3_fail:
                return Response(url, 503, {}, b"", False, time.time())
            return Response(url, 200, {}, self.s3[key], False, time.time())
        if self.stall:
            raise DownloadTimeout(f"GET {url}: still receiving after {deadline_s:.0f}s")
        if self.status >= 400:
            return Response(url, self.status, {}, b"", False, time.time())
        if len(self.body) > max_bytes:
            raise ResponseTooLarge(f"GET {url}: over {max_bytes} bytes")
        return Response(url, self.status, {}, self.body, False, time.time())


def test_safe_member_name_rejects_escapes():
    assert sup.safe_member_name("fig1.jpg") == "fig1.jpg"
    assert sup.safe_member_name("PMC1/fig1.jpg") == "fig1.jpg"
    for bad in ("../../etc/passwd", "/etc/passwd", "a/../../b.txt", "C:/win.ini", "", "dir/"):
        assert sup.safe_member_name(bad) is None, bad


def test_fetch_bundle_reads_members():
    body = _zip({"PMC1/f1.jpg": b"\xff\xd8jpeg", "PMC1/data.xlsx": b"xlsxbytes"})
    b = sup.fetch_bundle(FakeClient(body), "PMC1")
    assert b.ok and len(b.members) == 2
    assert {m.name for m in b.members} == {"f1.jpg", "data.xlsx"}
    assert b.find("PMC1/f1.jpg").data == b"\xff\xd8jpeg"


def test_fetch_bundle_abandons_an_oversize_body_mid_stream():
    b = sup.fetch_bundle(FakeClient(b"x" * 5000), "PMC1", max_bundle_bytes=1000, s3=False)
    assert not b.ok and "too large" in b.skip_reason
    assert b.members == []


def test_fetch_bundle_gives_up_on_a_stalled_download():
    """A Europe PMC bundle can send ~3 MB and then never finish. Without a
    total deadline the whole run blocks on it forever."""
    b = sup.fetch_bundle(FakeClient(b"", stall=True), "PMC1", s3=False)
    assert not b.ok and "stalled" in b.skip_reason


def test_fetch_bundle_rejects_oversize_member_without_reading_it():
    body = _zip({"big.xlsx": b"x" * 5000, "ok.csv": b"a,b\n"})
    b = sup.fetch_bundle(FakeClient(body), "PMC1", max_member_bytes=1000)
    big = next(m for m in b.members if m.name == "big.xlsx")
    assert big.data is None and "too large" in big.skip_reason
    assert b.find("ok.csv").data == b"a,b\n"


def test_fetch_bundle_survives_non_zip_and_errors():
    assert sup.fetch_bundle(FakeClient(b"<html>404</html>"), "PMC1").skip_reason == \
        "PMC on AWS: no media files; Europe PMC: not a zip archive"
    b = sup.fetch_bundle(FakeClient(b"", status=404), "PMC1", s3=False)
    assert not b.ok and b.skip_reason == "HTTP 404"


def test_pmc_on_aws_comes_first_newest_version_only():
    s3 = {"PMC1.1/PMC1.1.xml": b"<article/>", "PMC1.1/old.csv": b"old",
          "PMC1.2/PMC1.2.xml": b"<article/>", "PMC1.2/PMC1.2.pdf": b"%PDF", "PMC1.2/PMC1.2.txt": b"t",
          "PMC1.2/mmc1.csv": b"a,b\n", "PMC1.2/big.xlsx": b"x" * 5000, "PMC12.1/other.csv": b"no"}
    c = FakeClient(_zip({"europepmc.csv": b"x"}), s3=s3)
    b = sup.fetch_bundle(c, "PMC1", max_member_bytes=1000)
    assert b.ok and b.source == "pmc_s3" and b.summary()["source"] == "pmc_s3"
    assert {m.name: m.data for m in b.members} == {"big.xlsx": None, "mmc1.csv": b"a,b\n"}, \
        "the newest version's media only: not the article's own renderings, not PMC12's files"
    assert "too large" in b.find("big.xlsx").skip_reason
    assert c.calls == ["LIST", "GET"], "Europe PMC is not asked, and an oversized file is never requested"


def test_a_paper_with_nothing_on_aws_takes_europe_pmcs_bundle():
    c = FakeClient(_zip({"a.csv": b"1"}))
    b = sup.fetch_bundle(c, "PMC1")
    assert b.ok and b.source == "europepmc" and [m.name for m in b.members] == ["a.csv"]
    assert c.calls == ["LIST", "GET"]


def test_images_only_on_aws_asks_europe_pmc_for_data_files():
    s3 = {"PMC1.1/f1.jpg": b"img"}
    b = sup.fetch_bundle(FakeClient(_zip({"PMC1/table.xlsx": b"x"}), s3=s3), "PMC1")
    assert b.ok and b.source == "europepmc" and [m.name for m in b.members] == ["table.xlsx"]
    b = sup.fetch_bundle(FakeClient(_zip({"PMC1/f1.jpg": b"img"}), s3=s3), "PMC1")
    assert b.ok and b.source == "pmc_s3", "Europe PMC with no data file either: AWS's images are kept"
    b = sup.fetch_bundle(FakeClient(b"", status=500, s3=s3), "PMC1")
    assert b.ok and b.source == "pmc_s3", "Europe PMC failing does not lose AWS's images"


def test_a_bundle_missing_a_file_in_passing_is_used_but_not_marked_complete(tmp_path):
    s3 = {"PMC1.1/mmc1.csv": b"a,b\n", "PMC1.1/mmc2.xlsx": b"x"}
    b = sup.fetch_bundle(FakeClient(b"", s3=s3, s3_fail=("PMC1.1/mmc2.xlsx",)), "PMC1")
    assert b.ok and b.retry and b.find("mmc1.csv").data == b"a,b\n"
    sup.write_members(b, tmp_path / "PMC1")
    assert sup.load_cached(tmp_path / "PMC1") is None, "the next run asks again"
    whole = sup.fetch_bundle(FakeClient(b"", s3=s3), "PMC1")
    assert not whole.retry
    sup.write_members(whole, tmp_path / "PMC1")
    assert sup.load_cached(tmp_path / "PMC1") is not None


def test_an_unreadable_listing_falls_back_to_europe_pmc():
    c = FakeClient(_zip({"PMC1/a.csv": b"1"}), listing_body=b"<html>Service Unavailable")
    b = sup.fetch_bundle(c, "PMC1")
    assert b.ok and b.source == "europepmc"


def test_a_refused_listing_is_recorded_as_a_refusal_not_an_absence():
    class Refusing(FakeClient):
        def get(self, url, *, params=None, ttl=None, cacheable=True):
            self.calls.append("LIST")
            return Response(url, 403, {}, b"AccessDenied", False, time.time())
    c = Refusing(b"")
    b = sup.fetch_s3_bundle(c, "PMC1")
    assert b.skip_reason == "listing HTTP 403", "a 403 is a failure to ask, never 'no media files'"
    assert not c.stored, "a refusal is asked again next run, not replayed from the cache"
    b = sup.fetch_bundle(Refusing(_zip({"PMC1/a.csv": b"1"})), "PMC1")
    assert b.ok and b.source == "europepmc"


def test_a_listing_longer_than_a_page_is_followed_to_the_newest_version():
    from col4a1a2.sources import pmc_s3

    s3 = {f"PMC1.10/f{i}.jpg": b"i" for i in range(3)} | {"PMC1.10/mmc1.csv": b"new"}
    s3 |= {f"PMC1.2/f{i}.jpg": b"i" for i in range(3)} | {"PMC1.2/mmc1.csv": b"old"}
    c = FakeClient(b"", s3=s3, page=3)
    objs = pmc_s3.listing(c, "PMC1")
    assert all(k.startswith("PMC1.10/") for k, _ in objs) and len(objs) == 4
    n = c.calls.count("LIST")
    assert pmc_s3.listing(c, "PMC1") == objs and c.calls.count("LIST") == n, "a listing that parsed is cached"


def test_members_are_ordered_deterministically():
    body = _zip({"z.csv": b"1", "a.csv": b"2", "m.xlsx": b"3"})
    names = [m.name for m in sup.fetch_bundle(FakeClient(body), "PMC1").members]
    assert names == sorted(names)


def test_classify_separates_figures_from_supplements():
    body = _zip({"art-f4.jpg": b"img", "art-f4.gif": b"thumb", "etable2.xlsx": b"x", "movie.avi": b"v"})
    b = sup.fetch_bundle(FakeClient(body), "PMC1")
    figs = [FigureRef("F4", "Figure 4", "", "Genetic Variants", ["art-f4.jpg", "art-f4.gif"], True)]
    sups = [SupplementRef("S1", "eTable 2", "", ["etable2.xlsx"])]
    sup.classify(b, figs, sups)
    kinds = {m.name: m.kind for m in b.members}
    assert kinds["art-f4.jpg"] == "figure" and kinds["art-f4.gif"] == "figure"
    assert kinds["etable2.xlsx"] == "supplement"
    assert kinds["movie.avi"] == "unmatched"
    assert b.summary()["n_unmatched_members"] == 1


def test_classify_keeps_data_files_whose_href_did_not_resolve():
    """Some publishers emit extension-less hrefs, so an unresolved data file is
    still a supplement candidate rather than something to drop silently."""
    b = sup.fetch_bundle(FakeClient(_zip({"mmc1.docx": b"d"})), "PMC1")
    sup.classify(b, [], [])
    assert b.members[0].kind == "supplement"


def test_write_members_only_writes_readable_ones(tmp_path):
    body = _zip({"a.csv": b"a,b\n", "big.xlsx": b"x" * 5000})
    b = sup.fetch_bundle(FakeClient(body), "PMC1", max_member_bytes=1000)
    written = sup.write_members(b, tmp_path / "PMC1")
    assert [p.name for p in written] == ["a.csv"]
    assert (tmp_path / "PMC1" / "a.csv").read_bytes() == b"a,b\n"


def test_inventory_on_real_fixture_finds_only_the_variant_figure(fixtures):
    """The committed CC BY cohort paper: five figures, none supplementary, and
    exactly one cited from a paragraph that talks about variants."""
    figs, sups = jats_inventory((fixtures / "PMC13148870.xml").read_bytes())
    assert len(figs) == 5 and sups == []
    cited = [f.label for f in figs if f.cited_near_variant_text]
    assert cited == ["Figure 4"]
    f4 = next(f for f in figs if f.label == "Figure 4")
    assert f4.caption_title == "Genetic Variants"
    # Full-size rendition first, thumbnail last, from the content-type attribute.
    assert f4.graphic_hrefs[0].endswith(".jpg") and f4.graphic_hrefs[-1].endswith(".gif")


def test_inventory_parses_supplementary_material():
    xml = b"""<article><body><sec><p>Variants are listed in
      <xref ref-type="fig" rid="F1">Figure 1</xref>.</p>
      <fig id="F1"><label>Figure 1</label><caption><title>Variant spectrum</title></caption>
        <graphic xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="f1.jpg" content-type="image"/></fig>
      <supplementary-material id="S1"><label>eTable 2</label>
        <media xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="etable2.xlsx"/></supplementary-material>
      </sec></body></article>"""
    figs, sups = jats_inventory(xml)
    assert [f.fig_id for f in figs] == ["F1"] and figs[0].cited_near_variant_text
    assert [s.label for s in sups] == ["eTable 2"] and sups[0].hrefs == ["etable2.xlsx"]


@pytest.fixture
def fixtures():
    from pathlib import Path

    return Path(__file__).parent / "fixtures"


def test_summary_reflects_classification():
    """The unmatched count is only meaningful after classify() has run."""
    body = _zip({"f1.jpg": b"i", "movie.avi": b"v"})
    b = sup.fetch_bundle(FakeClient(body), "PMC1")
    assert b.summary()["n_unmatched_members"] == 2
    sup.classify(b, [FigureRef("F1", "Figure 1", "", "", ["f1.jpg"], True)], [])
    assert b.summary()["n_unmatched_members"] == 1


def test_cached_bundle_is_reused_instead_of_refetched(tmp_path):
    """The endpoint is throttled to one request every ten seconds, so a rerun
    must read the members a previous run left on disk."""
    body = _zip({"f1.jpg": b"img", "etable2.xlsx": b"x"})
    dest = tmp_path / "PMC1"
    first = sup.fetch_bundle(FakeClient(body), "PMC1")
    sup.write_members(first, dest)

    again = sup.load_cached(dest)
    assert again is not None and again.ok
    assert {m.name for m in again.members} == {"f1.jpg", "etable2.xlsx"}
    assert again.find("etable2.xlsx").data == b"x"
    assert sup.load_cached(tmp_path / "PMC_absent") is None


def test_marker_is_not_mistaken_for_a_member(tmp_path):
    dest = tmp_path / "PMC1"
    sup.write_members(sup.fetch_bundle(FakeClient(_zip({"a.csv": b"1"})), "PMC1"), dest)
    assert (dest / sup.MARKER).is_file()
    assert [m.name for m in sup.load_cached(dest).members] == ["a.csv"]


def test_enrich_parses_supplements_end_to_end(tmp_path, fixtures):
    """Exercises cli._enrich with a fake client, so the supplement branch is run
    offline rather than first reached in the middle of a real run."""
    import io
    import zipfile

    from col4a1a2 import cli
    from col4a1a2.sources.fulltext import jats_to_text

    xlsx = (fixtures / "supplement_variants.xlsx").read_bytes()
    jats = b"""<article><front><article-meta>
        <article-id pub-id-type="pmcid">PMC9</article-id>
        <article-title>Cohort</article-title></article-meta></front>
      <body><sec><p>Variants are listed in the supplementary table.</p>
      <supplementary-material id="S1"><label>eTable 2</label>
        <media xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="etable2.xlsx"/>
      </supplementary-material></sec></body></article>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("etable2.xlsx", xlsx)

    pt = jats_to_text(jats)
    e = cli._enrich(FakeClient(buf.getvalue()), pt, jats, "PMC9", tmp_path / "PMC9",
                    st=_settings(), want_supplements=True, want_figures=False, force_figures=False)
    assert len(e.supplements) == 1
    label, text = e.supplements[0]
    assert label == "eTable 2"
    assert "COL4A1" in text and "c.1537G>A" in text
    assert e.supplement_meta[0]["label"] == "eTable 2"
    assert e.supplement_meta[0]["sheets"], "sheet metadata must record what was rendered"


def test_enrich_reports_an_unsupported_supplement_without_raising(tmp_path):
    import io
    import zipfile

    from col4a1a2 import cli
    from col4a1a2.sources.fulltext import jats_to_text

    jats = b"""<article><front><article-meta><article-title>T</article-title></article-meta></front>
      <body><sec><p>x</p><supplementary-material id="S1"><label>Movie 1</label>
        <media xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="movie.avi"/>
      </supplementary-material></sec></body></article>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("movie.avi", b"video")
    e = cli._enrich(FakeClient(buf.getvalue()), jats_to_text(jats), jats, "PMC9", tmp_path / "PMC9",
                    st=_settings(), want_supplements=True, want_figures=False, force_figures=False)
    assert e.supplements == []
    assert "unsupported" in e.supplement_meta[0]["skip_reason"]


def test_marker_without_members_is_not_a_successful_bundle(tmp_path):
    """A marker beside no members must not report success with zero members:
    Bundle.ok reads only the status, so enrichment would proceed and record the
    paper as having had its supplements read. Reachable by interrupting a
    write, not only by eviction."""
    dest = tmp_path / "PMC1"
    dest.mkdir()
    (dest / sup.MARKER).write_text('{"status": 200, "bytes": 1, "members": 3, "skip_reason": ""}')
    assert sup.load_cached(dest) is None


def test_members_are_written_before_the_marker(tmp_path):
    """So an interruption leaves members-without-marker, which is re-fetched,
    rather than marker-without-members, which looks like success."""
    dest = tmp_path / "PMC1"
    b = sup.fetch_bundle(FakeClient(_zip({"a.csv": b"1"})), "PMC1")
    sup.write_members(b, dest)
    marker = dest / sup.MARKER
    member = dest / "a.csv"
    assert marker.stat().st_mtime_ns >= member.stat().st_mtime_ns
    assert sup.load_cached(dest) is not None



def _settings(**over):
    from conftest import make_settings

    return make_settings(**over)


def test_enrich_honours_the_configured_supplement_cap(tmp_path):
    """The supplement caps come from config, not module constants, so editing
    the TOML changes what the code does."""
    import io
    import zipfile

    from col4a1a2 import cli
    from col4a1a2.sources.fulltext import jats_to_text

    rows = "\n".join(f"COL4A1,c.{i}G>A,proband {i}" for i in range(1, 60))
    jats = b"""<article><front><article-meta><article-title>T</article-title></article-meta></front>
      <body><sec><p>x</p><supplementary-material id="S1"><label>eTable 1</label>
        <media xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="t.csv"/>
      </supplementary-material></sec></body></article>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("t.csv", "gene,variant,who\n" + rows)
    wide = cli._enrich(FakeClient(buf.getvalue()), jats_to_text(jats), jats, "PMC9", tmp_path / "a",
                       st=_settings(), want_supplements=True, want_figures=False, force_figures=False)
    narrow = cli._enrich(FakeClient(buf.getvalue()), jats_to_text(jats), jats, "PMC9", tmp_path / "b",
                         st=_settings(supplements_max_rows_per_sheet=5),
                         want_supplements=True, want_figures=False, force_figures=False)
    assert "c.50G>A" in wide.supplements[0][1]
    assert "c.50G>A" not in narrow.supplements[0][1], "the configured row cap must apply"


_ARCHIVE_JATS = b"""<article><front><article-meta><article-title>T</article-title></article-meta></front>
  <body><sec><p>x</p><supplementary-material id="S1"><label>Additional file 1</label>
    <media xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="add1.zip"/>
  </supplementary-material></sec></body></article>"""


def test_an_archive_inside_the_bundle_is_read_and_stored_once(tmp_path):
    """Authors often deposit their tables as one ZIP. Its members are read in
    memory, labelled with the archive's label, and only the archive is stored,
    so reloading from disk and expanding again gives the same text."""
    from col4a1a2 import cli
    from col4a1a2.sources.fulltext import jats_to_text

    inner = _zip({"tables/S1.csv": b"gene,variant\nCOL4A1,c.2263G>A\n", "../evil.csv": b"x"})
    body = _zip({"add1.zip": inner})
    dest = tmp_path / "PMC9"
    e = cli._enrich(FakeClient(body), jats_to_text(_ARCHIVE_JATS), _ARCHIVE_JATS, "PMC9", dest,
                    st=_settings(), want_supplements=True, want_figures=False, force_figures=False)
    assert [lbl for lbl, _ in e.supplements] == ["Additional file 1"]
    assert "c.2263G>A" in e.supplements[0][1]
    metas = {m["member"]: m for m in e.supplement_meta}
    assert metas["add1__S1.csv"]["archive"] == "add1.zip"
    assert "archive" in metas["add1.zip"]["skip_reason"]
    assert sorted(p.name for p in dest.iterdir() if p.name != sup.MARKER) == ["add1.zip"]
    again = cli._enrich(FakeClient(b""), jats_to_text(_ARCHIVE_JATS), _ARCHIVE_JATS, "PMC9", dest,
                        st=_settings(), want_supplements=True, want_figures=False, force_figures=False)
    assert again.supplements == e.supplements


def test_archive_members_obey_the_bundle_caps():
    b = sup.Bundle(pmcid="PMC1", status=200, members=[
        sup.BundleMember(name="a.zip", stem="a", ext="zip", size=0,
                         data=_zip({"big.csv": b"x" * 5000, "small.csv": b"y"}))])
    sup.expand_archives(b, max_member_bytes=1000)
    got = {m.name: m for m in b.members}
    assert "too large" in got["a__big.csv"].skip_reason
    assert got["a__small.csv"].data == b"y" and got["a__small.csv"].archive == "a.zip"


def test_archive_resource_forks_are_skipped_and_shared_basenames_kept_apart():
    """A macOS-made ZIP carries binary `._` twins with data extensions; they are
    never content. Two folders holding the same filename must not merge."""
    b = sup.Bundle(pmcid="PMC1", status=200, members=[
        sup.BundleMember(name="a.zip", stem="a", ext="zip", size=0, data=_zip({
            "tables/S1.csv": b"x", "__MACOSX/tables/._S1.csv": b"\x00\x05\x16\x07Mac OS X",
            "tables/._S2.csv": b"\x00junk", "A/S3.csv": b"a", "B/S3.csv": b"b"}))])
    sup.expand_archives(b)
    got = {m.name: m.data for m in b.members if m.archive}
    assert got == {"a__S1.csv": b"x", "a__A__S3.csv": b"a", "a__B__S3.csv": b"b"}


def test_a_file_over_the_cap_is_cut_to_rows_naming_our_genes(tmp_path):
    """A variant table across hundreds of genes keeps nearly every row under the
    HGVS filter; when it does not fit, the rows naming COL4A1/COL4A2 go in
    instead of nothing."""
    from col4a1a2 import cli
    from col4a1a2.sources.fulltext import jats_to_text

    rows = [f"GENE{i},c.{i}G>A,proband {i}" for i in range(1, 400)]
    rows.insert(350, "COL4A2,c.4150G>A,proband X")
    jats = _ARCHIVE_JATS.replace(b"add1.zip", b"t.csv")
    body = _zip({"t.csv": ("gene,variant,who\n" + "\n".join(rows)).encode()})
    e = cli._enrich(FakeClient(body), jats_to_text(jats), jats, "PMC9", tmp_path / "a",
                    st=_settings(supplements_max_chars_per_paper=3000),
                    want_supplements=True, want_figures=False, force_figures=False)
    text = e.supplements[0][1]
    assert "gene | variant | who" in text and "COL4A2 | c.4150G>A" in text
    assert "GENE1 |" not in text and "GENE2 |" not in text, "a data row is never kept as header"
    assert e.supplement_meta[0]["gene_rows_only"] is True


def test_gene_rows_only_finds_the_header_and_a_sheet_about_our_gene():
    from col4a1a2.sources.tabular import Sheet, gene_rows_only

    other = Sheet(name="all", rows=[["gene", "variant"], ["COL4A1", "c.1G>A"], ["GENE2", "c.2G>A"],
                                    ["GENE3", "c.3G>A"]], rows_total=4)
    [kept] = gene_rows_only([other])
    assert kept.rows == [["gene", "variant"], ["COL4A1", "c.1G>A"]], \
        "a gene row right under a one-line header does not make the sheet ours"

    ours = Sheet(name="COL4A1 carriers", rows=[["Patient", "Change"], ["", "(cDNA)"], ["P1", "c.4G>A"],
                                                ["P2", "no variant"]], rows_total=4)
    [kept] = gene_rows_only([ours])
    assert kept.rows == [["Patient", "Change"], ["", "(cDNA)"], ["P1", "c.4G>A"]]
