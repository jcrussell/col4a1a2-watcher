"""Read a rejected paper's supplementary tables for a COL4A1 or COL4A2 carrier.

The body scan (`triage.body_carrier_units`) keeps a rejected paper whose text
names a variant. A cohort often names only the gene there and leaves the
variant to a supplement (37645600, 40183601 and 42614610, 2026-12-24). This
opens those supplements, for the papers `triage.wants_supplements` picks.

Only tables are downloaded, from PMC on AWS, and none are kept: a paper it
keeps is fetched whole like any other. What each scan found is stored in the
cache directory, so a paper is opened once, unless a file failed in passing.
"""

from __future__ import annotations

import datetime as dt
import logging

from col4a1a2.config import Settings
from col4a1a2.extract.cache import KeyedCache
from col4a1a2.extract.triage import carrier_units
from col4a1a2.http import PoliteClient
from col4a1a2.sources import supplements, tabular

log = logging.getLogger("col4a1a2")

# Bump when a change to the parser or the patterns could find what an earlier scan missed.
SCAN_VERSION = 1


class ScanCache(KeyedCache):
    KEY = ("pmcid", "scan_version")
    WHAT = "supplement scan"


def table_units(members) -> tuple[list[str], int, int]:
    """(rows naming a gene beside a variant, files read, table files no parser could read)."""
    units, n_read, n_unread = [], 0, 0
    for m in members:
        if m.ext in supplements.IMAGE_EXTS or (m.ext == "zip" and not m.skip_reason):
            continue
        if m.data is None or m.skip_reason:
            n_unread += 1
            continue
        try:
            sheets = tabular.parse(m.data, m.ext)
        except tabular.UnsupportedSupplement:
            n_unread += 1
            continue
        n_read += 1
        for sh in sheets:
            for row in sh.rows:
                # A cell can hold a line break or "Fig. 2; ..."; the row is still one unit.
                units += carrier_units(" ".join(" | ".join(str(c) for c in row if c not in (None, "")).split())
                                       .replace("; ", ", ").replace(". ", " "))
    return units, n_read, n_unread


def scan(client: PoliteClient, cache: ScanCache, pmcid: str, st: Settings) -> dict | None:
    """What a paper's supplements hold, or None if they could not be asked for this time."""
    held = cache.lookup((pmcid, SCAN_VERSION))
    if held is not None:
        return held
    b = supplements.fetch_s3_bundle(client, pmcid, deadline_s=st.bundle_deadline_s, tables_only=True)
    if b.skip_reason.startswith("listing"):
        log.warning("%s: supplement scan: %s", pmcid, b.skip_reason)
        return None
    supplements.expand_archives(b)
    units, n_read, n_unread = table_units(b.members)
    row = {"pmcid": pmcid, "scan_version": SCAN_VERSION, "written_at": dt.datetime.now(dt.UTC).isoformat(),
           "n_files_read": n_read, "n_files_unread": n_unread, "n_units": len(units),
           "units": [u[:300] for u in units[:5]]}
    # A file that stalled may arrive next time, so an empty answer without it is not the paper's.
    return row if b.retry and not units else cache.store(row)
