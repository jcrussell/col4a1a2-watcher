"""The vendored world map: decoded, cut at the antimeridian and projected once; the build only reads it."""

import json

import pytest

from col4a1a2 import geo, schemas
from col4a1a2.dev import worldmap


def test_topojson_decodes_and_projects():
    topo = {"type": "Topology", "transform": {"scale": [1, 1], "translate": [0, 0]},
            "arcs": [[[0, 0], [10, 0], [0, 10]], [[10, 10], [-10, 0], [0, -10]]],
            "objects": {"countries": {"type": "GeometryCollection", "geometries": [
                {"type": "Polygon", "id": "276", "properties": {"name": "Germany"}, "arcs": [[0, 1]]},
                {"type": "Polygon", "id": "504", "properties": {"name": "Morocco"}, "arcs": [[~1, ~0]]},
                {"type": "Polygon", "id": "732", "properties": {"name": "W. Sahara"}, "arcs": [[0, 1]]},
                {"type": "Polygon", "id": "010", "properties": {"name": "Antarctica"}, "arcs": [[0, 1]]}]}}}
    arcs = worldmap.decode_arcs(topo)
    assert arcs[0] == [(0, 0), (10, 0), (10, 10)], "delta-decoded"
    ring = worldmap.rings(topo["objects"]["countries"]["geometries"][0], arcs)[0]
    assert ring == [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)], "arcs stitched without repeating the joint"
    assert worldmap.equal_earth(0, 0) == (0.0, 0.0)
    x, y = worldmap.equal_earth(90, 45)
    assert worldmap.equal_earth(-90, -45) == pytest.approx((-x, -y))
    doc = worldmap.project(topo)
    assert [c["iso"] for c in doc["countries"]] == ["DE", "MA", "EH"], "Antarctica dropped; W. Sahara after Morocco"
    assert "-0 " not in json.dumps(doc) and doc["countries"][0]["d"].startswith("M")
    assert worldmap.project(topo) == doc


def test_a_ring_across_the_antimeridian_is_cut_in_two():
    pieces = worldmap.cut_antimeridian([(170, 0), (-170, 0), (-170, 10), (170, 10)])
    assert len(pieces) == 2
    assert all(-180 <= x <= 180 for p in pieces for x, _ in p)
    assert worldmap.cut_antimeridian([(0, 0), (1, 0), (1, 1)]) == [[(0, 0), (1, 0), (1, 1)]]


def test_the_committed_paths_are_the_vendored_source_projected():
    """The build reads world-110m.json; it must be what the script makes from the vendored file."""
    committed = json.loads(worldmap.OUT.read_text(encoding="utf-8"))
    schemas.validate(worldmap.OUT, committed)
    assert committed == worldmap.build()
    isos = {c["iso"] for c in committed["countries"]}
    assert {"US", "CN", "XK", "EH"} <= isos and None in isos and "AQ" not in isos
    assert all(geo.name(c) != c for c in isos - {None}), "every drawn country has an ISO name"
