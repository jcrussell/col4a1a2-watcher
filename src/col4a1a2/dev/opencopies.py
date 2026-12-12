"""Count the papers not read in full that have an open copy somewhere, by whose copy it is.

    uv run col4a1a2-dev opencopies

For every paper Claude read from its abstract or title alone, asks Europe PMC
which full-text links it lists (its own, PubMed Central's, and the repository
and publisher copies Unpaywall found) and prints how many papers fall in each
class, with how many of them already have records. It answers one question
before anything is built: how much would reading open copies beyond Europe
PMC's open-access set add? What it found is in docs/measurements.md.

Network only, through the rate-limited client: one request per 50 papers,
cached for a week. It follows no link and downloads no article. No model
calls, and it writes no file of ours: only the HTTP cache.
"""

from __future__ import annotations

import sys
from collections import Counter

# Most accessible first: a paper is counted once, in the first class any of its links fits.
CLASSES = (
    ("epmc_open", "Open license in Europe PMC"),
    ("epmc_free", "Free to read in Europe PMC or PubMed Central, no open license"),
    ("unpaywall_open", "Copy found by Unpaywall, open license"),
    ("unpaywall_free", "Copy found by Unpaywall, no license stated"),
    ("other_free", "Other free link"),
    ("subscription", "Subscription link only"),
    ("no_link", "No link listed"),
    ("not_found", "Not returned by Europe PMC"),
)
_ARCHIVES = {"Europe_PMC", "PubMedCentral"}


def classify(links: list[dict] | None) -> str:
    """One paper's class, from the links `europepmc.full_text_links` returned for it.

    Pass None for a paper Europe PMC did not return. A code other than `OA` or
    `F` (the rare `F12`, an embargoed copy) is not counted as free.
    """
    if links is None:
        return "not_found"
    have = {(u["site"], u["availability"]) for u in links}
    if any(s in _ARCHIVES and a == "OA" for s, a in have):
        return "epmc_open"
    if any(s in _ARCHIVES and a == "F" for s, a in have):
        return "epmc_free"
    if ("Unpaywall", "OA") in have:
        return "unpaywall_open"
    if ("Unpaywall", "F") in have:
        return "unpaywall_free"
    if any(a in ("OA", "F") for _s, a in have):
        return "other_free"
    return "subscription" if have else "no_link"


def tally(pmids: list[str], links: dict[str, list[dict]], records: Counter) -> list[dict]:
    """Per class: papers, papers that already have records, and those records. Every paper asked is counted."""
    by: dict[str, list[str]] = {}
    for p in pmids:
        by.setdefault(classify(links.get(p)), []).append(p)
    return [{"class": k, "label": label, "papers": len(by.get(k, [])),
             "with_records": sum(1 for p in by.get(k, []) if records[p]),
             "records": sum(records[p] for p in by.get(k, []))} for k, label in CLASSES]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        print(__doc__)
        return 0 if argv[0] in ("-h", "--help") else 2
    from col4a1a2 import publish
    from col4a1a2.cli import make_client
    from col4a1a2.config import load_settings
    from col4a1a2.sources import europepmc

    st = load_settings()
    rel = publish.gather(st, include_all=True)
    pmids = sorted(p for p, kind in rel.reads.items() if kind != "full")
    records = Counter(r["pmid"] for r in rel.reviews)
    client = make_client(st)
    links = europepmc.full_text_links(client, pmids)
    rows = tally(pmids, links, records)
    print(f"{len(pmids):,} of {len(rel.reads):,} papers read were not read in full; "
          f"Europe PMC returned {len(links):,} of them\n")
    print(f"{'papers':>7} {'with records':>13} {'records':>8}  what Europe PMC lists")
    for r in rows:
        if r["papers"]:
            print(f"{r['papers']:>7,} {r['with_records']:>13,} {r['records']:>8,}  {r['label']}")
    print(f"\nnetwork={client.network_requests} cache={client.cache_hits} slept={client.limiter.slept_total:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
