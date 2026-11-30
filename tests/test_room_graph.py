"""Navigation nodes inside rooms (contract 0.1.4, ADR-021)."""

import json

import networkx as nx
from shapely.geometry import LineString, Point, Polygon

from turn_mapper.api import load_package
from turn_mapper.positioning_export import to_venue_package
from turn_mapper.room_graph import add_room_graphs
from turn_mapper.route import VenueGraph
from turn_mapper.validate import validate_floor


def _floor(converted, v="basic"):
    res, _ = converted[v]
    pkg = load_package(str(res.package))
    fid = next(iter(pkg["floors"]))
    return res, pkg, fid, pkg["floors"][fid]


def test_rooms_get_nodes_sized_by_area_and_stay_inside(converted):
    _, _, _, fd = _floor(converted)
    room = {r["id"]: Polygon(r["polygon"]).buffer(0) for r in fd["rooms"]}
    nodes = {n["id"]: n for n in fd["graph"]["nodes"]}
    rn = [n for n in nodes.values() if n["kind"] == "room"]
    assert rn, "synthetic rooms with doors must get room nodes"
    by_room: dict[str, list] = {}
    for n in rn:
        assert room[n["room_id"]].contains(Point(n["x"], n["y"]))
        by_room.setdefault(n["room_id"], []).append(n)
    for rid, ns in by_room.items():
        assert len(ns) == max(1, min(8, round(room[rid].area / 10)))
    # every room edge stays in its room (door links may use their own door opening)
    for e in fd["graph"]["edges"]:
        if e["type"] != "room":
            continue
        a, b = nodes[e["from"]], nodes[e["to"]]
        rid = a.get("room_id") or b.get("room_id")
        seg = LineString([(a["x"], a["y"]), (b["x"], b["y"])])
        if a["kind"] == b["kind"] == "room":
            assert room[rid].buffer(0.01).contains(seg)
        else:
            assert {a["kind"], b["kind"]} == {"room", "door"}
    errs, _ = validate_floor(fd)
    assert not errs
    # each room's graph is connected and reaches a door
    g = nx.Graph((e["from"], e["to"]) for e in fd["graph"]["edges"])
    for ns in by_room.values():
        assert all(nx.has_path(g, ns[0]["id"], n["id"]) for n in ns)
        assert any(nodes[x]["kind"] == "door" for n in ns for x in nx.node_connected_component(g, n["id"]))


def test_rebuild_is_idempotent_and_keeps_manual_room_nodes(converted):
    _, _, _, fd = _floor(converted)
    fd = json.loads(json.dumps(fd))
    before = sorted((n["id"], n["x"], n["y"]) for n in fd["graph"]["nodes"])
    add_room_graphs(fd)
    assert sorted((n["id"], n["x"], n["y"]) for n in fd["graph"]["nodes"]) == before
    rid = next(n["room_id"] for n in fd["graph"]["nodes"] if n["kind"] == "room")
    for n in fd["graph"]["nodes"]:
        if n.get("room_id") == rid:
            n["provenance"] = {"source": "manual"}
    kept = {n["id"] for n in fd["graph"]["nodes"] if n.get("room_id") == rid}
    add_room_graphs(fd)
    assert {n["id"] for n in fd["graph"]["nodes"] if n.get("room_id") == rid} == kept


def test_routes_never_cut_through_rooms(converted):
    res, pkg, fid, fd = _floor(converted)
    vg = VenueGraph.from_package(str(res.package))
    room_nodes = {n["id"] for n in fd["graph"]["nodes"] if n["kind"] == "room"}
    places = vg.places()
    for a in places[:6]:
        for b in places[-6:]:
            if a.node_id == b.node_id:
                continue
            r = vg.route(a, b)
            assert r is not None
            assert not room_nodes & {x for leg in r.legs for x in leg.nodes}
    # a route to a point inside a room uses that room's nodes only
    inside = next(n for n in fd["graph"]["nodes"] if n["kind"] == "room")
    r = vg.route(places[0], f"{fid}:{inside['id']}")
    assert r is not None
    used = {x for leg in r.legs for x in leg.nodes} & room_nodes
    rooms_used = {next(n["room_id"] for n in fd["graph"]["nodes"] if n["id"] == x) for x in used}
    assert rooms_used == {inside["room_id"]}


def test_validator_rejects_bad_room_edges(converted):
    _, _, _, fd = _floor(converted)
    fd = json.loads(json.dumps(fd))
    nodes = fd["graph"]["nodes"]
    rooms = {}
    for n in nodes:
        if n["kind"] == "room":
            rooms.setdefault(n["room_id"], n)
    (ra, a), (rb, b) = list(rooms.items())[:2]
    corridor = next(n for n in nodes if n["kind"] in ("corridor", "junction"))

    def add(x, y):
        d = ((x["x"] - y["x"]) ** 2 + (x["y"] - y["y"]) ** 2) ** 0.5
        fd["graph"]["edges"].append(
            {"id": f"bad{x['id']}", "from": x["id"], "to": y["id"], "length_m": d}
            | {"type": "room", "bidirectional": True}
        )

    add(a, b)  # two different rooms
    add(a, corridor)  # a room edge must leave the room through a door node
    errs, _ = validate_floor(fd)
    codes = {e.code for e in errs}
    assert "ROOM_EDGE_BAD_ENDS" in codes


def test_positioning_export_keeps_one_door_link_per_room(converted):
    from turn_mapper.positioning_export import _id

    res, _ = converted["lshape"]
    venue = json.loads(res.package.read_text())
    pkg, _ = to_venue_package(venue)
    fds = load_package(str(res.package))["floors"]
    fid = next(iter(fds))
    fd = fds[fid]
    kind = {n["id"]: n["kind"] for n in fd["graph"]["nodes"]}
    room = {n["id"]: n.get("room_id") for n in fd["graph"]["nodes"]}
    exported_nodes = {n["id"] for n in pkg["nodes"]}
    room_ids = [_id(fid, n) for n, k in kind.items() if k == "room"]
    assert any(i in exported_nodes for i in room_ids), "room nodes are exported"
    exported = {e["id"] for e in pkg["edges"]}
    links: dict[str, int] = {}
    for e in fd["graph"]["edges"]:
        if e["type"] == "room" and {kind[e["from"]], kind[e["to"]]} == {"room", "door"}:
            rid = room[e["from"]] or room[e["to"]]
            links.setdefault(rid, 0)
            links[rid] += _id(fid, e["id"]) in exported
    assert links and all(v == 1 for v in links.values())


def test_studio_rerun_keeps_a_trusted_scale(converted):
    from turn_mapper.studio.project import keep_trusted_scale

    _, _, _, fd = _floor(converted)
    prev = json.loads(json.dumps(fd))
    prev["transform"].update({"scale_source": "measured_room_size", "scale_m_per_px": 0.06})
    new = json.loads(json.dumps(fd))
    s_new = new["transform"]["scale_m_per_px"]
    new["transform"]["scale_source"] = "door_width_prior"
    out = keep_trusted_scale(new, prev)
    assert out["transform"]["scale_source"] == "measured_room_size"
    assert abs(out["transform"]["scale_m_per_px"] - 0.06) < 1e-9
    k = 0.06 / s_new
    n0, n1 = new["graph"]["nodes"][0], out["graph"]["nodes"][0]
    assert abs(n1["x"] - n0["x"] * k) < 0.01
    # an untrusted old scale is not kept
    prev["transform"]["scale_source"] = "door_width_prior"
    assert keep_trusted_scale(new, prev)["transform"]["scale_m_per_px"] == s_new


def test_hand_drawn_door_link_is_valid(converted):
    """Studio's Add door: a door node in the wall gap, linked to the corridor; tidy makes it a door edge."""
    from turn_mapper.studio.project import tidy_floor

    _, _, _, fd = _floor(converted)
    fd = json.loads(json.dumps(fd))
    dn = next(n for n in fd["graph"]["nodes"] if n["kind"] == "door")
    for e in fd["graph"]["edges"]:
        if dn["id"] in (e["from"], e["to"]) and e["type"] == "door":
            e["type"] = "corridor"  # what Studio wrote before
    fd = tidy_floor(fd)
    assert all(e["type"] != "corridor" for e in fd["graph"]["edges"] if dn["id"] in (e["from"], e["to"]))
    errs, _ = validate_floor(fd)
    assert not errs


def test_hand_drawn_door_behind_a_thick_wall_gets_an_entry_link(converted):
    """A door drawn on the room-side face of a thick wall: its link is moved or given an entry node."""
    from shapely.geometry import Point

    from turn_mapper.studio.project import relink_hand_drawn_doors, tidy_floor

    _, _, _, fd = _floor(converted)
    fd = json.loads(json.dumps(fd))
    auto_door = next(d for d in fd["doors"] if any(n.get("door_id") == d["id"] for n in fd["graph"]["nodes"]))
    a, b = Point(auto_door["a"]), Point(auto_door["b"])
    mid = Point((a.x + b.x) / 2, (a.y + b.y) / 2)
    # far corridor node: the hand-drawn link goes to a node 3+ m away, around the corner
    far = max(
        (n for n in fd["graph"]["nodes"] if n["kind"] in ("corridor", "junction")),
        key=lambda n: mid.distance(Point(n["x"], n["y"])),
    )
    fd["doors"].append({"id": "md1", "a": auto_door["a"], "b": auto_door["b"], "room_id": None})
    fd["graph"]["nodes"].append(
        {
            "id": "m1",
            "x": mid.x,
            "y": mid.y,
            "kind": "door",
            "door_id": "md1",
            "provenance": {"source": "manual"},
        }
    )
    fd["graph"]["edges"].append(
        {"id": "me1", "from": "m1", "to": far["id"], "length_m": 0.0, "type": "corridor"}
        | {"bidirectional": True, "accessible": None, "provenance": {"source": "manual"}}
    )
    fd = tidy_floor(fd)
    assert relink_hand_drawn_doors(fd) == 1
    e = next(e for e in fd["graph"]["edges"] if e["id"] == "me1")
    assert e["type"] == "door" and far["id"] not in (e["from"], e["to"])
    errs, _ = validate_floor(fd)
    assert not [x for x in errs if x.ref == "me1"]


def test_studio_add_room_gets_nodes_and_a_place(converted):
    """Add room (Studio): a hand-drawn room replaces the detected one, and with its door on the graph it gets
    inside nodes and a place named as typed."""
    from turn_mapper.studio.project import ensure_room_places, relink_hand_drawn_doors, room_add, tidy_floor

    _, _, _, fd = _floor(converted)
    fd = json.loads(json.dumps(fd))
    rid = next(n["room_id"] for n in fd["graph"]["nodes"] if n["kind"] == "room")
    room = next(r for r in fd["rooms"] if r["id"] == rid)
    fd["pois"] = [p for p in fd["pois"] if p.get("room_id") != rid]
    fd = room_add(fd, room["polygon"], "Lab 9")
    assert not any(r["id"] == rid for r in fd["rooms"])  # replaced
    new = next(r for r in fd["rooms"] if r["name"] == "Lab 9")
    fd = tidy_floor(fd)
    relink_hand_drawn_doors(fd)
    assert ensure_room_places(fd) >= 1
    add_room_graphs(fd)
    place = next(p for p in fd["pois"] if p["name"] == "Lab 9")
    assert place["room_id"] == new["id"] and not place["needs_review"]
    assert any(n.get("room_id") == new["id"] for n in fd["graph"]["nodes"])
    errs, _ = validate_floor(fd)
    assert not errs


def test_studio_walkable_over_a_room_turns_it_into_corridor(converted):
    from turn_mapper.studio.project import walkable_edit

    _, _, _, fd = _floor(converted)
    room = fd["rooms"][0]
    out = walkable_edit(fd, room["polygon"], "add")
    assert not any(r["id"] == room["id"] for r in out["rooms"])


def test_studio_lists_rooms_that_need_a_door_and_drops_stale_run_warnings(converted):
    """Check tab: one live ROOM_NEEDS_DOOR per room without a door on the graph; the automatic run's
    room/door warnings and warnings about deleted elements are not carried over."""
    from turn_mapper.studio.project import live_auto_warnings, room_door_warnings

    _, _, _, fd = _floor(converted)
    fd = json.loads(json.dumps(fd))
    rid = next(n["room_id"] for n in fd["graph"]["nodes"] if n["kind"] == "room")
    gone = {d["id"] for d in fd["doors"] if d.get("room_id") == rid}
    room = Polygon(next(r["polygon"] for r in fd["rooms"] if r["id"] == rid))
    gone |= {
        d["id"]
        for d in fd["doors"]
        if room.distance(Point((d["a"][0] + d["b"][0]) / 2, (d["a"][1] + d["b"][1]) / 2)) < 0.4
    }
    fd["doors"] = [d for d in fd["doors"] if d["id"] not in gone]
    dn = {n["id"] for n in fd["graph"]["nodes"] if n.get("door_id") in gone}
    fd["graph"]["nodes"] = [n for n in fd["graph"]["nodes"] if n["id"] not in dn]
    fd["graph"]["edges"] = [e for e in fd["graph"]["edges"] if e["from"] not in dn and e["to"] not in dn]
    stats = add_room_graphs(fd)
    assert rid in stats["rooms_without_door_ids"]
    assert len(stats["rooms_without_door_ids"]) == stats["rooms_without_door_node"]
    w = room_door_warnings(fd, stats["rooms_without_door_ids"])
    assert {x["ref"] for x in w if x["code"] == "ROOM_NEEDS_DOOR"} == set(stats["rooms_without_door_ids"])
    auto = [
        {"code": "ROOM_NO_DOOR", "ref": rid, "message": "no door detected for this room"},
        {"code": "POI_NEEDS_REVIEW", "ref": "deleted-poi", "message": "x"},
        {"code": "SCALE_ESTIMATED", "ref": None, "message": "y"},
    ]
    assert [x["code"] for x in live_auto_warnings(auto, fd)] == ["SCALE_ESTIMATED"]


def test_studio_remove_wall_cuts_only_the_stretch_and_joins_both_sides(converted):
    """Remove wall (Studio): a room marked walkable next to the corridor (the C-B1 badminton court) is still
    behind its wall. The walls along the clicked stretch are cut back to it, crossing walls stay, the strip
    becomes walkable, and an edge across it is no longer blocked."""
    import math

    import pytest
    from shapely.geometry import Point

    from turn_mapper.studio.project import tidy_floor, walkable_edit, wall_remove
    from turn_mapper.validate import walkable_geom

    _, _, _, fd = _floor(converted)
    walk = walkable_geom(fd)
    rooms = {r["id"]: Polygon(r["polygon"]).buffer(0) for r in fd["rooms"]}

    def sides(w, t=0.5, off=1.0):
        L = math.dist(w["a"], w["b"])
        ux, uy = (w["b"][0] - w["a"][0]) / L, (w["b"][1] - w["a"][1]) / L
        m = (w["a"][0] + ux * L * t, w["a"][1] + uy * L * t)
        return Point(m[0] - uy * off, m[1] + ux * off), Point(m[0] + uy * off, m[1] - ux * off)

    def between(w):  # the room on the far side of a corridor wall, if any
        p, q = sides(w)
        for a, b in ((p, q), (q, p)):
            if walk.contains(a):
                return next((rid for rid, poly in rooms.items() if poly.contains(b)), None)
        return None

    w = max((x for x in fd["walls"] if between(x)), key=lambda x: math.dist(x["a"], x["b"]))
    room = next(r for r in fd["rooms"] if r["id"] == between(w))
    fd = walkable_edit(fd, room["polygon"], "add")  # "I also made it walkable"
    fd.pop("_edited", None)
    L = math.dist(w["a"], w["b"])
    ux, uy = (w["b"][0] - w["a"][0]) / L, (w["b"][1] - w["a"][1]) / L
    a = [w["a"][0] + ux * L * 0.3 - uy * 0.3, w["a"][1] + uy * L * 0.3 + ux * 0.3]  # clicked 0.3 m off
    b = [w["a"][0] + ux * L * 0.7 - uy * 0.3, w["a"][1] + uy * L * 0.7 + ux * 0.3]
    crossing = [x for x in fd["walls"] if x["id"] != w["id"]]
    out = wall_remove(fd, a, b)
    pieces = [x for x in out["walls"] if x["id"] == w["id"] or x["id"].startswith(w["id"] + ".")]
    assert len(pieces) == 2
    assert sum(math.dist(x["a"], x["b"]) for x in pieces) == pytest.approx(L * 0.6, abs=0.05)
    assert out["_wall_removed_m"] >= L * 0.4 - 0.05
    kept = {x["id"]: x for x in out["walls"]}
    for x in crossing:  # walls across the line are not notched
        if x["id"] in kept:
            assert kept[x["id"]]["a"] == x["a"] and kept[x["id"]]["b"] == x["b"]
    p, q = sides(w)
    edge = {"id": "te", "from": "t1", "to": "t2", "length_m": 2.0, "type": "corridor", "bidirectional": True}

    def errors_for(f):
        f = json.loads(json.dumps(f))
        f.pop("_wall_removed_m", None)
        for nid, pt in (("t1", p), ("t2", q)):
            f["graph"]["nodes"].append(
                {"id": nid, "x": pt.x, "y": pt.y, "kind": "junction", "door_id": None}
                | {"provenance": {"source": "manual"}}
            )
        f["graph"]["edges"].append(dict(edge, accessible=None, provenance={"source": "manual"}))
        errs, _ = validate_floor(tidy_floor(f))
        return {e.code for e in errs if e.ref == "te"}

    assert errors_for(fd)  # blocked by the wall before
    assert not errors_for(out)
    with pytest.raises(ValueError):  # nothing to remove there
        wall_remove(fd, [-50.0, -50.0], [-40.0, -50.0])
