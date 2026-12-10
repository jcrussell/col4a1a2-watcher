"""Project the vendored Natural Earth countries once, into the SVG paths the site draws.

    uv run col4a1a2-dev worldmap [--check]

Offline. Reads `vendor/world-atlas/countries-110m.json` (world-atlas 2.0.2, Natural
Earth 1:110m, vendored once and never fetched by the pipeline) and writes
`publish/geo/world-110m.json`: one SVG path per country in the Equal Earth
projection, coordinates rounded to 0.1 and -0.0 written as 0. `release build`
only reads the projected file, so a build never depends on floating-point
behavior and always produces the same bytes. `--check` re-projects and
compares with the committed file instead of writing.

Antarctica is dropped: no paper is from there, and it would take a fifth of
the height. Features with no ISO id are assigned by Natural Earth name
(`geo.UNNUMBERED`): Kosovo as XK, and N. Cyprus and Somaliland drawn with no
data. W. Sahara is drawn after Morocco, so their shared line is drawn once,
on top, wherever the two are styled differently.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

from col4a1a2 import geo, schemas

GEO_DIR = Path(__file__).resolve().parents[1] / "publish" / "geo"
# Outside the package, so the wheel ships only the projected paths. Read from a checkout.
SOURCE = Path(__file__).resolve().parents[3] / "vendor" / "world-atlas" / "countries-110m.json"
OUT = GEO_DIR / "world-110m.json"
WIDTH = 960.0
DROP = {"010"}  # Antarctica

# Equal Earth (Šavrič, Patterson and Jenny, 2018).
_A1, _A2, _A3, _A4 = 1.340264, -0.081106, 0.000893, 0.003796
_M = math.sqrt(3) / 2


def equal_earth(lon: float, lat: float) -> tuple[float, float]:
    """Unit Equal Earth coordinates, y up."""
    lam, phi = math.radians(lon), math.radians(lat)
    t = math.asin(_M * math.sin(phi))
    t2, t6 = t * t, t ** 6
    x = 2 * math.sqrt(3) * lam * math.cos(t) / (3 * (9 * _A4 * t6 * t2 + 7 * _A3 * t6 + 3 * _A2 * t2 + _A1))
    y = t * (_A1 + _A2 * t2 + t6 * (_A3 + _A4 * t2))
    return x, y


def decode_arcs(topology: dict) -> list[list[tuple[float, float]]]:
    """Quantized, delta-encoded TopoJSON arcs as absolute (lon, lat) points."""
    tr = topology.get("transform")
    out = []
    for arc in topology["arcs"]:
        x = y = 0
        pts = []
        for dx, dy, *_ in arc:
            if tr:
                x, y = x + dx, y + dy
                pts.append((x * tr["scale"][0] + tr["translate"][0], y * tr["scale"][1] + tr["translate"][1]))
            else:
                pts.append((dx, dy))
        out.append(pts)
    return out


def rings(geometry: dict, arcs: list) -> list[list[tuple[float, float]]]:
    """Every ring of a Polygon or MultiPolygon, stitched from its arcs (~i is arc i reversed)."""
    polys = ([geometry["arcs"]] if geometry["type"] == "Polygon" else
             geometry["arcs"] if geometry["type"] == "MultiPolygon" else [])
    out = []
    for poly in polys:
        for ring in poly:
            pts: list[tuple[float, float]] = []
            for i in ring:
                seg = arcs[i] if i >= 0 else arcs[~i][::-1]
                pts.extend(seg if not pts else seg[1:])
            out.append(pts)
    return out


def _clip(ring: list[tuple[float, float]], lon: float, keep_below: bool) -> list[tuple[float, float]]:
    """Sutherland-Hodgman against one meridian, in longitude and latitude."""
    out: list[tuple[float, float]] = []
    inside = (lambda p: p[0] <= lon) if keep_below else (lambda p: p[0] >= lon)
    for i, cur in enumerate(ring):
        prev = ring[i - 1]
        if inside(cur) != inside(prev):
            t = (lon - prev[0]) / (cur[0] - prev[0])
            out.append((lon, prev[1] + t * (cur[1] - prev[1])))
        if inside(cur):
            out.append(cur)
    return out


def cut_antimeridian(ring: list[tuple[float, float]]) -> list[list[tuple[float, float]]]:
    """A ring that crosses 180 degrees, as the pieces either side of it.

    TopoJSON leaves the cut to the renderer: Russia's and Fiji's rings jump from
    +180 to -180, which a straight projection draws as a line across the map.
    The ring is unwrapped to continuous longitudes, then each copy shifted by
    0 or 360 degrees is clipped to [-180, 180].
    """
    flat = [ring[0]]
    for lon, lat in ring[1:]:
        prev = flat[-1][0]
        while lon - prev > 180:
            lon -= 360
        while lon - prev < -180:
            lon += 360
        flat.append((lon, lat))
    if all(-180 <= x <= 180 for x, _ in flat):
        return [ring]
    pieces = []
    for shift in (0, 360, -360):
        moved = [(x + shift, y) for x, y in flat]
        piece = _clip(_clip(moved, 180, True), -180, False)
        if len(piece) >= 3:
            pieces.append(piece)
    return pieces


def _num(v: float) -> str:
    s = f"{v:.1f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def project(topology: dict) -> dict:
    """The projected document: a viewBox and one path per country, in a fixed order."""
    arcs = decode_arcs(topology)
    k = WIDTH / (2 * equal_earth(180, 0)[0])
    feats = []
    for g in topology["objects"]["countries"]["geometries"]:
        if g.get("id") in DROP:
            continue
        name = g["properties"]["name"]
        iso = geo.from_numeric(g["id"]) if g.get("id") else geo.UNNUMBERED.get(name)
        feats.append((iso, name, [[(x * k, -y * k) for x, y in (equal_earth(lon, lat) for lon, lat in piece)]
                                  for r in rings(g, arcs) for piece in cut_antimeridian(r)]))
    xs = [x for *_, rs in feats for r in rs for x, _ in r]
    ys = [y for *_, rs in feats for r in rs for _, y in r]
    x0, y0 = math.floor(min(xs)), math.floor(min(ys))
    countries = []
    for iso, name, rs in feats:
        parts = []
        for r in rs:
            pts, last = [], None
            for x, y in r:
                p = (_num(x - x0), _num(y - y0))
                if p != last:
                    pts.append(p)
                    last = p
            if len(pts) >= 3:
                parts.append("M" + "L".join(f"{a} {b}" for a, b in pts) + "Z")
        countries.append({"iso": iso, "name": name, "d": "".join(parts)})
    countries.sort(key=lambda c: c["name"])
    # W. Sahara after Morocco: sorted by name it already is; say so, so a rename cannot undo it.
    names = [c["name"] for c in countries]
    assert names.index("W. Sahara") > names.index("Morocco")
    return {
        "source": "world-atlas 2.0.2 countries-110m.json: Natural Earth 1:110m Admin 0 countries, public domain",
        "projection": "Equal Earth",
        "viewbox": [0, 0, math.ceil(max(xs)) - x0, math.ceil(max(ys)) - y0],
        "countries": countries,
    }


def build() -> dict:
    return project(json.loads(SOURCE.read_text(encoding="utf-8")))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    doc = build()
    if "--check" in argv:
        same = json.loads(OUT.read_text(encoding="utf-8")) == doc
        print("world-110m.json matches the vendored source" if same else "world-110m.json is stale; re-run")
        return 0 if same else 1
    schemas.write_document(OUT, doc)
    print(f"wrote {OUT} ({OUT.stat().st_size:,} bytes, {len(doc['countries'])} countries)")
    return 0
