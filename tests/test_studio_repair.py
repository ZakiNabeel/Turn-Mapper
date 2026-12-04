"""Studio Repair floor: letters read as walls in drawn rooms, unjoined graph parts, place names, and the
room-graph entry node for a room whose inside is cut off from its door."""

import json

import networkx as nx
from shapely.geometry import LineString, Point, Polygon

from turn_mapper.api import load_package
from turn_mapper.room_graph import add_room_graphs
from turn_mapper.studio.project import tidy_floor
from turn_mapper.studio.repair import (
    _components,
    clear_walls_inside_drawn_rooms,
    join_loose_parts,
    sync_place_names,
)
from turn_mapper.validate import validate_floor


def _fd(converted, v="basic"):
    res, _ = converted[v]
    pkg = load_package(str(res.package))
    return json.loads(json.dumps(next(iter(pkg["floors"].values()))))


def _room_with_nodes(fd):
    rid = next(n["room_id"] for n in fd["graph"]["nodes"] if n["kind"] == "room")
    return next(r for r in fd["rooms"] if r["id"] == rid)


def test_letters_inside_a_drawn_room_are_removed_and_its_walls_kept(converted):
    fd = _fd(converted)
    room = _room_with_nodes(fd)
    room["provenance"] = {"source": "manual"}
    poly = Polygon(room["polygon"])
    c = poly.representative_point()
    letter = {"id": "wL", "a": [c.x - 0.3, c.y], "b": [c.x + 0.3, c.y + 0.4], "thickness_m": 0.1}
    fd["walls"].append(letter)
    n_before = len(fd["walls"])
    out = clear_walls_inside_drawn_rooms(fd)
    assert out["walls"] == 1 and out["rooms"] == [room["id"]]
    assert len(fd["walls"]) == n_before - 1 and not any(w["id"] == "wL" for w in fd["walls"])
    # an automatic room keeps what is inside it (could be a pillar)
    fd2 = _fd(converted)
    fd2["walls"].append(letter)
    assert clear_walls_inside_drawn_rooms(fd2)["walls"] == 0


def test_a_door_linked_on_one_side_only_is_joined_and_stray_nodes_dropped(converted):
    fd = _fd(converted)
    nodes = {n["id"]: n for n in fd["graph"]["nodes"]}
    dn = next(n for n in fd["graph"]["nodes"] if n["kind"] == "door")
    # cut the door off the corridor: only its room edges stay
    fd["graph"]["edges"] = [
        e for e in fd["graph"]["edges"] if not (dn["id"] in (e["from"], e["to"]) and e["type"] != "room")
    ]
    c = next(n for n in fd["graph"]["nodes"] if n["kind"] == "corridor")
    stray = {"id": "stray", "x": c["x"], "y": c["y"], "kind": "junction", "door_id": None}
    fd["graph"]["nodes"].append(stray)
    assert len(_components(fd)) >= 3
    out = join_loose_parts(fd)
    assert "stray" in out["removed"] and not out["left"]
    assert any(dn["id"] in j[:2] for j in out["joined"])
    assert len(_components(fd)) == 1
    errs, _ = validate_floor(tidy_floor(fd))
    assert not errs
    # the new edge leaves the door across its wall, not along it
    e = next(e for e in fd["graph"]["edges"] if e["id"].startswith("je"))
    other = nodes[e["to"] if e["from"] == dn["id"] else e["from"]]
    assert e["type"] == "door" and Point(other["x"], other["y"]).distance(Point(dn["x"], dn["y"])) > 0


def test_places_take_the_name_given_to_their_room_unless_renamed_by_hand(converted):
    fd = _fd(converted)
    p1, p2 = [p for p in fd["pois"] if p.get("room_id")][:2]
    rooms = {r["id"]: r for r in fd["rooms"]}
    for p, name in ((p1, "Physics Lab"), (p2, "Store")):
        r = rooms[p["room_id"]]
        r.update(name=name, label=None, provenance={"source": "corrected"})
    p1["provenance"] = {"source": "auto"}
    p2.update(name="My own name", provenance={"source": "corrected"})
    changed = sync_place_names(fd)
    assert [c[0] for c in changed] == [p1["id"]]
    assert p1["name"] == "Physics Lab" and not p1["needs_review"]
    assert p2["name"] == "My own name"


def test_room_cut_off_from_its_door_by_a_wall_gets_an_entry_node(converted):
    """C-203C (FAST C-F2): the room drawn over a passage and an office, the plan's wall between them."""
    fd = _fd(converted)
    room = _room_with_nodes(fd)
    poly = Polygon(room["polygon"]).buffer(0)
    door = next(d for d in fd["doors"] if d.get("room_id") == room["id"])
    mid = Point((door["a"][0] + door["b"][0]) / 2, (door["a"][1] + door["b"][1]) / 2)
    # a wall across the room, 1.2 m in from the door, parallel to it, edge to edge
    dx, dy = door["b"][0] - door["a"][0], door["b"][1] - door["a"][1]
    L = (dx * dx + dy * dy) ** 0.5
    nx_, ny_ = -dy / L, dx / L
    if not poly.contains(Point(mid.x + nx_ * 0.6, mid.y + ny_ * 0.6)):
        nx_, ny_ = -nx_, -ny_
    cx, cy = mid.x + nx_ * 1.2, mid.y + ny_ * 1.2
    across = LineString([(cx - dx / L * 50, cy - dy / L * 50), (cx + dx / L * 50, cy + dy / L * 50)])
    (a, b) = list(across.intersection(poly).coords)[:2]  # edge to edge of the room
    fd["walls"].append({"id": "wX", "a": list(a), "b": list(b), "thickness_m": 0.15})
    stats = add_room_graphs(fd)
    mine = [n for n in fd["graph"]["nodes"] if n.get("room_id") == room["id"]]
    assert room["id"] not in stats["rooms_without_door_ids"]
    assert mine, "the room still gets a node"
    g = nx.Graph((e["from"], e["to"]) for e in fd["graph"]["edges"])
    dn = next(n for n in fd["graph"]["nodes"] if n.get("door_id") == door["id"])
    assert any(nx.has_path(g, dn["id"], n["id"]) for n in mine)


def test_straight_edges_shorten_routes_and_stay_valid(converted):
    from turn_mapper.studio.repair import add_straight_edges

    fd = _fd(converted, "lshape")
    before = len(fd["graph"]["edges"])
    out = add_straight_edges(fd)
    assert len(fd["graph"]["edges"]) == before + out["added"]
    errs, _ = validate_floor(fd)
    assert not errs
    again = add_straight_edges(fd)  # rebuilt, not stacked
    assert again["added"] == out["added"] and len(fd["graph"]["edges"]) == before + out["added"]
