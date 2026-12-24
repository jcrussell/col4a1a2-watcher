"""Supplementary-file and figure-image bundles: PMC's own copy on AWS, else Europe PMC's ZIP.

The PMC Article Datasets on AWS (`sources.pmc_s3`) come first. One listing
request names the files and their sizes, the files are static, and on
2026-12-14 they held every supplementary data file of 289 of the 290 Europe PMC
bundles on disk (the 290th paper is not on AWS at all), plus 13 the bundles
lacked; the only images missing were GIF thumbnails and inline equations. A
paper with nothing there falls back to Europe PMC's bundle: one request
returning a ZIP of supplementary files and figure renditions, built per
request, which times out, returns 5xx or exceeds the size cap for about one
paper in five. Publisher sites are never contacted.

The ZIP is untrusted third-party data whose member names we would otherwise
write straight to disk, so every member is checked for path escape and size
before it is read.
"""

from __future__ import annotations

import json
import logging
import posixpath
import zipfile
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from col4a1a2 import schemas
from col4a1a2.http import DownloadTimeout, PoliteClient, ResponseTooLarge, TooManyFailures
from col4a1a2.sources.europepmc import BASE
from col4a1a2.sources.fulltext import FigureRef, SupplementRef

log = logging.getLogger("col4a1a2")


# A bundle is not immutable: publishers deposit supplements late, and the cache
# stores any status below 500, so a 404 cached forever would be wrong.
# Bundles are streamed and never put in the HTTP cache: the bodies are large and
# the snapshot directory is the better store. Re-fetch is avoided instead by the
# marker that `write_members` leaves behind.
MARKER = ".fetched"
BUNDLE_DEADLINE_S = 180.0
BUNDLE_READ_TIMEOUT_S = 20.0
# A bundle is optional enrichment, not essential input, and this endpoint fails
# or stalls for roughly half of requests. Retrying it would let those papers
# dominate the wall clock of a whole run, so it gets exactly one attempt and the
# paper is simply recorded without supplements. Measured: two attempts at a 30s
# read timeout cost about 30s per paper on average across a 100-paper batch.
BUNDLE_ATTEMPTS = 1
# Europe PMC builds this zip per request, so it is far more expensive to serve
# than a metadata call. Measured: hammering it at the host's 2/s eventually
# returns HTTP 500. It gets its own bucket, one request every ten seconds.
BUNDLE_RATE_KEY = "europepmc:supplementaryFiles"

MAX_BUNDLE_BYTES = 25 << 20
MAX_MEMBER_BYTES = 8 << 20
MAX_TOTAL_UNCOMPRESSED = 60 << 20

DATA_EXTS = {"xlsx", "xls", "csv", "tsv", "docx", "doc", "pdf", "txt"}
IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif", "tif", "tiff"}


@dataclass
class BundleMember:
    name: str
    stem: str
    ext: str
    size: int
    data: bytes | None = None
    kind: str = "unmatched"        # figure | supplement | unmatched
    skip_reason: str = ""
    archive: str = ""              # the ZIP member this came out of; "" for a top-level member


@dataclass
class Bundle:
    pmcid: str
    status: int = 0
    n_bytes: int = 0
    members: list[BundleMember] = field(default_factory=list)
    skip_reason: str = ""
    source: str = "europepmc"      # europepmc | pmc_s3: where the members came from

    @property
    def ok(self) -> bool:
        return self.status == 200 and not self.skip_reason

    @property
    def has_data_file(self) -> bool:
        """A readable member that is not a figure image: a table, a document, an archive."""
        return any(m.data is not None and not m.skip_reason and m.ext not in IMAGE_EXTS for m in self.members)

    @property
    def retry(self) -> bool:
        """A member failed in a way the next run might not (a stall, a 5xx, a dropped connection).

        Such a bundle is used, but not marked complete on disk, so the next run
        asks again instead of reusing it forever without the missing file.
        """
        return any(m.skip_reason.startswith(TRANSIENT) for m in self.members)

    def by_kind(self, kind: str) -> list[BundleMember]:
        return [m for m in self.members if m.kind == kind and not m.skip_reason]

    def find(self, href: str) -> BundleMember | None:
        """Match a JATS href to a member, by exact name then by stem."""
        want = posixpath.basename(href)
        stem = want.rsplit(".", 1)[0] if "." in want else want
        for m in self.members:
            if m.name == want or posixpath.basename(m.name) == want:
                return m
        for m in self.members:
            if m.stem == stem:
                return m
        return None

    def summary(self) -> dict:
        return {
            "status": self.status,
            "bytes": self.n_bytes,
            "members": len(self.members),
            "n_unmatched_members": sum(1 for m in self.members if m.kind == "unmatched"),
            "skip_reason": self.skip_reason,
            "source": self.source,
        }


# Member skip reasons that a later run may not meet (`pmc_s3.download`).
TRANSIENT = ("fetch failed", "download stalled", "HTTP 5")


def bundle_url(pmcid: str) -> str:
    return f"{BASE}/{pmcid}/supplementaryFiles"


def is_resource_fork(name: str) -> bool:
    """A macOS `__MACOSX/` entry or `._` AppleDouble file, never content."""
    norm = name.replace("\\", "/")
    return norm.startswith("__MACOSX/") or "/__MACOSX/" in norm or posixpath.basename(norm).startswith("._")


def safe_member_name(name: str) -> str | None:
    """The basename of a ZIP member, or None if the name tries to escape.

    Rejects absolute paths, drive letters, parent traversal and empty names.
    We only ever keep the basename, but a name that *attempts* escape is a
    signal worth refusing outright rather than silently sanitising.
    """
    if not name or name.endswith("/"):
        return None
    norm = name.replace("\\", "/")
    if norm.startswith("/") or ".." in norm.split("/") or (len(norm) > 1 and norm[1] == ":"):
        return None
    base = posixpath.basename(norm)
    if not base or base in {".", ".."}:
        return None
    return base


# Measured: Europe PMC answers HEAD on this endpoint with 200 and no
# Content-Length, so a size probe would cost one request per paper and tell us
# nothing. The cap is therefore enforced while streaming instead.

def fetch_bundle(
    client: PoliteClient,
    pmcid: str,
    *,
    max_bundle_bytes: int = MAX_BUNDLE_BYTES,
    deadline_s: float = BUNDLE_DEADLINE_S,
    max_member_bytes: int = MAX_MEMBER_BYTES,
    max_total_uncompressed: int = MAX_TOTAL_UNCOMPRESSED,
    s3: bool = True,
) -> Bundle:
    """The article's media from PMC on AWS, else Europe PMC's bundle.

    Never raises for an absent or unusable bundle. A bundle neither source
    could serve keeps both reasons. `s3=False` asks Europe PMC alone.
    """
    alt = None
    if s3:
        alt = fetch_s3_bundle(client, pmcid, deadline_s=deadline_s, max_member_bytes=max_member_bytes,
                              max_total_uncompressed=max_total_uncompressed)
        if alt.ok and alt.has_data_file:
            return alt
    b = _europepmc_bundle(client, pmcid, max_bundle_bytes=max_bundle_bytes, deadline_s=deadline_s,
                          max_member_bytes=max_member_bytes, max_total_uncompressed=max_total_uncompressed)
    if alt is not None and alt.ok:
        # Images only on AWS: Europe PMC is asked for the data files it may hold, and used only if it has one.
        if b.ok and b.has_data_file:
            log.info("%s: images only on PMC on AWS; Europe PMC bundle has data files and is used", pmcid)
            return b
        return alt
    if alt is not None and not b.ok:
        b.skip_reason = f"PMC on AWS: {alt.skip_reason}; Europe PMC: {b.skip_reason or f'HTTP {b.status}'}"
    elif alt is not None:
        log.info("%s: nothing usable on PMC on AWS (%s); Europe PMC bundle used", pmcid, alt.skip_reason)
    return b


def fetch_s3_bundle(client: PoliteClient, pmcid: str, *, deadline_s: float = BUNDLE_DEADLINE_S,
                    max_member_bytes: int = MAX_MEMBER_BYTES,
                    max_total_uncompressed: int = MAX_TOTAL_UNCOMPRESSED, tables_only: bool = False) -> Bundle:
    """The article's media files from PMC on AWS, as a bundle. Never raises for an absent one.

    `tables_only` leaves out every file no table parser reads (images, video),
    unrequested. Such a bundle is for looking, never for `write_members`.

    The listing gives every size, so a file past the caps is recorded as
    skipped without being requested. Members are in key order, so two fetches
    assemble the same text.
    """
    from col4a1a2.sources import pmc_s3, tabular

    b = Bundle(pmcid=pmcid, source="pmc_s3")
    try:
        files = pmc_s3.media(pmc_s3.listing(client, pmcid))
    except TooManyFailures as e:
        b.skip_reason = f"listing failed: {e}"
        return b
    except pmc_s3.ListingUnreadable as e:
        b.skip_reason = f"listing unreadable: {e}"
        return b
    except pmc_s3.ListingRefused as e:
        b.skip_reason = f"listing HTTP {e.status}"
        return b
    if not files:
        b.skip_reason = "no media files"
        return b
    used = 0
    names = [safe_member_name(k.partition("/")[2]) for k, _ in sorted(files)]
    for (key, size), base in zip(sorted(files), names):
        if base is None or is_resource_fork(base):
            continue
        ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
        if tables_only and ext != "zip" and ext not in tabular.SUPPORTED:
            continue
        m = BundleMember(name=base, stem=base.rsplit(".", 1)[0] if "." in base else base, ext=ext, size=size)
        if size > max_member_bytes:
            m.skip_reason = f"member too large ({size} bytes)"
        elif used + size > max_total_uncompressed:
            m.skip_reason = "total uncompressed cap reached"
        else:
            m.data, why = pmc_s3.download(client, key, max_bytes=max_member_bytes, deadline_s=deadline_s)
            if m.data is None:
                m.skip_reason = why
            else:
                used += len(m.data)
        b.members.append(m)
    b.n_bytes = used
    if not any(m.data is not None for m in b.members):
        b.skip_reason = "no media file could be read"
        return b
    b.status = 200
    return b


def _europepmc_bundle(client: PoliteClient, pmcid: str, *, max_bundle_bytes: int, deadline_s: float,
                      max_member_bytes: int, max_total_uncompressed: int) -> Bundle:
    b = Bundle(pmcid=pmcid)
    try:
        # Streamed, not cached: these bodies are large, the snapshot directory is
        # the better store, and at least one bundle stalls mid-transfer, which
        # only a total deadline catches.
        resp = client.download(bundle_url(pmcid), max_bytes=max_bundle_bytes, deadline_s=deadline_s,
                               rate_key=BUNDLE_RATE_KEY, read_timeout=BUNDLE_READ_TIMEOUT_S,
                               max_attempts=BUNDLE_ATTEMPTS)
    except ResponseTooLarge as e:
        b.skip_reason = f"bundle too large: {e}"
        return b
    except DownloadTimeout as e:
        b.skip_reason = f"download stalled: {e}"
        return b
    except TooManyFailures as e:
        b.skip_reason = f"fetch failed: {e}"
        return b
    b.status, b.n_bytes = resp.status, len(resp.body)
    if not resp.ok:
        b.skip_reason = f"HTTP {resp.status}"
        return b
    if b.n_bytes > max_bundle_bytes:
        b.skip_reason = f"bundle too large ({b.n_bytes} bytes > {max_bundle_bytes})"
        return b

    members, _, why = _open_zip(resp.body, max_member_bytes=max_member_bytes, budget=max_total_uncompressed)
    if why:
        b.skip_reason = why
        return b
    b.members = members
    return b


def _open_zip(data: bytes, *, max_member_bytes: int, budget: int,
              prefix: str = "") -> tuple[list[BundleMember], int, str]:
    """Members of one ZIP, checked for path escape and size, in name order.

    Returns the members, the uncompressed bytes they used, and a reason when
    the archive itself could not be opened.
    """
    try:
        zf = zipfile.ZipFile(BytesIO(data))
    except zipfile.BadZipFile:
        return [], 0, "not a zip archive"
    members: list[BundleMember] = []
    total = 0
    # Sorted so two fetches of the same bundle produce the same ordering, which
    # keeps the assembled prompt text deterministic.
    infos = sorted(zf.infolist(), key=lambda i: i.filename)
    bases = [safe_member_name(i.filename) for i in infos]
    # Two members in different folders can share a basename (A/S1.csv,
    # B/S1.csv). Those, and only those, keep their folders in the name, so a
    # unique basename names the member exactly as it always has.
    shared = {b for b in bases if b is not None and bases.count(b) > 1}
    for info, base in zip(infos, bases):
        if base is None:
            members.append(BundleMember(name=prefix + info.filename, stem="", ext="", size=info.file_size,
                                        skip_reason="unsafe member name"))
            continue
        if is_resource_fork(info.filename):
            # macOS archive junk: binary metadata with a data extension, which
            # would otherwise be decoded as a table and put in the prompt.
            continue
        if base in shared:
            base = info.filename.replace("\\", "/").strip("/").replace("/", "__")
        name = prefix + base
        ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
        stem = name.rsplit(".", 1)[0] if "." in base else name
        m = BundleMember(name=name, stem=stem, ext=ext, size=info.file_size)
        if info.file_size > max_member_bytes:
            m.skip_reason = f"member too large ({info.file_size} bytes)"
        elif total + info.file_size > budget:
            m.skip_reason = "total uncompressed cap reached"
        else:
            try:
                m.data = zf.read(info)
                total += len(m.data)
            except Exception as e:  # corrupt member; keep the rest of the bundle  # noqa: BLE001
                m.skip_reason = f"unreadable member: {type(e).__name__}"
        members.append(m)
    return members, total, ""


def expand_archives(bundle: Bundle, *, max_member_bytes: int = MAX_MEMBER_BYTES,
                    max_total_uncompressed: int = MAX_TOTAL_UNCOMPRESSED) -> int:
    """Open ZIP members one level deep and add what they hold, in place.

    Authors often deposit their supplementary tables as a single archive.
    Expansion runs in memory, after either a fetch or a reload from disk, so
    the archive is the one thing stored and nothing is counted twice. Nested
    members are named `<archive stem>__<basename>`, or `<archive
    stem>__<folder>__<basename>` when two share a basename, which keeps them
    apart from each other and from the bundle's own files in practice; a
    publisher's file literally named that way would still collide. They fall
    under the same per-member and total caps as the bundle itself, and macOS
    resource forks are left out. Returns how many members were added.
    """
    used = sum(len(m.data) for m in bundle.members if m.data is not None and not m.archive)
    added: list[BundleMember] = []
    for m in bundle.members:
        if m.ext != "zip" or m.data is None or m.skip_reason or m.archive:
            continue
        inner, n, why = _open_zip(m.data, max_member_bytes=max_member_bytes,
                                  budget=max(0, max_total_uncompressed - used), prefix=f"{m.stem}__")
        if why:
            m.skip_reason = f"archive: {why}"
            continue
        used += n
        for x in inner:
            x.archive = m.name
        added.extend(inner)
    bundle.members.extend(added)
    return len(added)


def classify(bundle: Bundle, figures: list[FigureRef], supplements: list[SupplementRef]) -> None:
    """Label members as figure renditions or supplements, in place.

    Figure stems come from the article's own JATS, so anything matching one is a
    rendition. Everything else carrying a data extension is a supplement
    candidate, whether or not its href resolved, because some publishers emit
    extension-less hrefs. The remainder stays `unmatched` and is counted rather
    than silently dropped.
    """
    fig_stems = {
        posixpath.basename(h).rsplit(".", 1)[0] if "." in posixpath.basename(h) else posixpath.basename(h)
        for f in figures
        for h in f.graphic_hrefs
    }
    sup_stems = {
        posixpath.basename(h).rsplit(".", 1)[0] if "." in posixpath.basename(h) else posixpath.basename(h)
        for s in supplements
        for h in s.hrefs
    }
    for m in bundle.members:
        if m.skip_reason:
            continue
        if m.archive:
            # Inside an archive the article declares nothing, so anything with a
            # data extension is a supplement candidate and the rest is counted.
            if m.ext in DATA_EXTS:
                m.kind = "supplement"
            continue
        if m.stem in fig_stems:
            m.kind = "figure"
        elif m.stem in sup_stems:
            # A supplement the article declares is tracked even when we cannot
            # read it (video, archives, legacy formats), so the reason it was
            # skipped is recorded rather than the file simply vanishing.
            m.kind = "supplement"
        elif m.ext in DATA_EXTS:
            m.kind = "supplement"
        # Anything else keeps the default "unmatched" and is counted, not dropped.


def write_members(bundle: Bundle, dest: Path) -> list[Path]:
    """Persist readable members under `dest`, named by their safe basename.

    Also drops a marker so a later run can tell a completed fetch from an
    interrupted one, and skip re-downloading at the endpoint's deliberately slow
    rate.
    """
    written: list[Path] = []
    dest.mkdir(parents=True, exist_ok=True)
    # The marker is written last and removed first, so an interruption leaves
    # members-without-marker (harmless, re-fetched) rather than
    # marker-without-members (reports success, silently empty).
    (dest / MARKER).unlink(missing_ok=True)
    for m in bundle.members:
        if m.data is None or m.skip_reason or m.archive:
            continue
        p = dest / m.name
        p.write_bytes(m.data)
        written.append(p)
    if bundle.retry:
        log.info("%s: a member failed in passing; not marked complete, so the next run asks again", bundle.pmcid)
        return written
    schemas.write_document(dest / MARKER, bundle.summary())
    return written


def load_cached(dest: Path) -> Bundle | None:
    """Rebuild a bundle from a previous run's files, or None if absent.

    The endpoint is rate-limited to one request every ten seconds, so a rerun
    over 200 papers would otherwise spend half an hour re-downloading bytes
    already on disk.
    """
    marker = dest / MARKER
    if not marker.is_file():
        return None
    try:
        summary = json.loads(marker.read_text(encoding="utf-8"))
        schemas.validate(marker, summary)
    except (OSError, ValueError):  # pydantic's ValidationError is a ValueError
        return None
    # A marker beside no members would otherwise report a successful bundle with
    # nothing in it: `Bundle.ok` reads only the status, so `_enrich` would
    # proceed, rewrite the marker, and record the paper as having had its
    # supplements and figures read. That happens if a write is interrupted
    # part-way, so treat it as absent and re-fetch.
    files = [p for p in dest.iterdir() if p.is_file() and p.name != MARKER]
    if not files:
        log.warning("%s: bundle marker with no members; ignoring and re-fetching", dest.name)
        return None
    b = Bundle(pmcid=dest.name, status=int(summary.get("status") or 200),
               n_bytes=int(summary.get("bytes") or 0), source=summary.get("source") or "europepmc")
    for p in sorted(files):
        ext = p.suffix.lstrip(".").lower()
        b.members.append(BundleMember(name=p.name, stem=p.stem, ext=ext,
                                      size=p.stat().st_size, data=p.read_bytes()))
    return b
