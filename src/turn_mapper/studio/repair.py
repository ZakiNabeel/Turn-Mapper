"""Studio repairs for hand-corrected floors: letters read as walls, and graph parts left unjoined.

Both work on the metric ``floor.json`` dict, return what they changed, and only add or remove what the
validator's own rules allow, so a repaired floor validates the same way a hand-edited one does.

- ``clear_walls_inside_drawn_rooms``: plans print big room letters ("A", "B", "G") inside small offices,
  and the automatic stage reads their strokes as walls. A wall that lies wholly inside a room a person
  drew (away from its outline) is such a stroke: it is removed. Walls touching the outline stay.
- ``join_loose_parts``: a part of the graph that routes cannot reach (a wing behind a door that was linked
  on one side only, the inside of a suite with no path in it, a door reachable only through another room)
  is joined by the shortest edge from one of its door, corridor, junction or stairs nodes to a main-graph
  node that stays in the walkable area, does not cross a wall (an edge from a door node may pass through
  that door's opening) and does not run along one. Parts are taken as routing sees them: room edges are
  left out, since a route uses them only in its start and end rooms. Single nodes with no edges and no
  place on them (stray clicks) are removed.
- ``sync_place_names``: a place still showing its automatic (OCR) name takes the name a person gave its
  room; places renamed by hand keep theirs.
"""

from __future__ import annotations

import math

import networkx as nx
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union
from shapely.prepared import prep

from ..validate import DOOR_ZONE_M, walkable_geom

JOINABLE = ("door", "corridor", "junction", "transition")
WALL_CLEARANCE_M = 0.25
DOOR_EXIT_MIN_DEG = 25.0  # an edge leaves a door across it, not along the wall the door sits in


def clear_walls_inside_drawn_rooms(fd: dict, margin_m: float = 0.2) -> dict:
    """Remove walls lying wholly inside a hand-drawn room, ``margin_m`` or more from its outline (in place).
    Returns {"walls": count, "metres": length, "rooms": room ids touched}."""
    inner = []
    for r in fd.get("rooms", []):
        if (r.get("provenance") or {}).get("source") != "manual" or len(r.get("polygon") or []) < 3:
            continue
        core = Polygon(r["polygon"]).buffer(0).buffer(-margin_m)
        if not core.is_empty:
            inner.append((r["id"], prep(core)))
    if not inner:
        return {"walls": 0, "metres": 0.0, "rooms": []}
    keep, gone, rooms = [], 0.0, set()
    for w in fd["walls"]:
        seg = LineString([w["a"], w["b"]])
        hit = next((rid for rid, core in inner if core.contains(seg)), None)
        if hit is None:
            keep.append(w)
        else:
            gone += seg.length
            rooms.add(hit)
    n = len(fd["walls"]) - len(keep)
    fd["walls"] = keep
    return {"walls": n, "metres": round(gone, 2), "rooms": sorted(rooms)}


def _ctx(fd: dict, tol: float = 0.05):
    walk = walkable_geom(fd)
    walls = [
        LineString([w["a"], w["b"]]).buffer(max(w.get("thickness_m", 0.1), 0.02) * 0.35) for w in fd["walls"]
    ]
    wall_geom = unary_union(walls) if walls else None
    door_of = {d["id"]: d for d in fd.get("doors", [])}
    wall_lines = unary_union([LineString([w["a"], w["b"]]) for w in fd["walls"]]) if fd["walls"] else None
    openings = (
        unary_union([LineString([d["a"], d["b"]]).buffer(0.3) for d in door_of.values()]) if door_of else None
    )  # noqa: E501
    return walk, prep(walk.buffer(tol)), wall_geom, door_of, wall_lines, openings


def _segment_ok(a: dict, b: dict, ctx) -> bool:
    """The validator's rules for a corridor/door edge, no wall crossed outside a door opening, and the
    edge's middle at least ``WALL_CLEARANCE_M`` from wall lines (not along a wall), unless in a doorway."""
    walk, region, wall_geom, door_of, wall_lines, openings = ctx
    seg = LineString([(a["x"], a["y"]), (b["x"], b["y"])])
    sx, sy = b["x"] - a["x"], b["y"] - a["y"]
    for n in (a, b):
        d = door_of.get(n.get("door_id") or "") if n.get("kind") == "door" else None
        if d is None or seg.length < 1.0:  # a short hop out of the doorway may run along it
            continue
        dx, dy = d["b"][0] - d["a"][0], d["b"][1] - d["a"][1]
        cos = abs(sx * dx + sy * dy) / (math.hypot(sx, sy) * math.hypot(dx, dy) or 1.0)
        if math.degrees(math.acos(min(1.0, cos))) < DOOR_EXIT_MIN_DEG:
            return False
    zones = [
        LineString([d["a"], d["b"]]).buffer(DOOR_ZONE_M)
        for n in (a, b)
        if n.get("kind") == "door" and (d := door_of.get(n.get("door_id") or "")) is not None
    ]
    zone = unary_union(zones) if zones else None
    if not region.contains(seg) and not (zone is not None and walk.buffer(0.05).union(zone).contains(seg)):
        return False
    rest = seg.difference(zone) if zone is not None else seg
    if wall_geom is not None and not rest.is_empty and wall_geom.intersects(rest):
        return False
    mid = seg.interpolate(0.5, normalized=True)
    in_doorway = openings is not None and openings.contains(mid)
    return wall_lines is None or in_doorway or wall_lines.distance(mid) >= WALL_CLEARANCE_M


def _components(fd: dict, routing: bool = True) -> list[set[str]]:
    """Graph parts; ``routing``: as a route sees them (no room nodes or room edges)."""
    g = nx.Graph()
    g.add_nodes_from(n["id"] for n in fd["graph"]["nodes"] if not (routing and n["kind"] == "room"))
    g.add_edges_from(
        (e["from"], e["to"])
        for e in fd["graph"]["edges"]
        if not (routing and e.get("type") == "room") and e["from"] in g and e["to"] in g
    )
    return sorted(nx.connected_components(g), key=len, reverse=True)


def join_loose_parts(fd: dict, max_m: float = 12.0) -> dict:
    """Join graph parts to the main graph and drop stray single nodes (in place).
    Returns {"joined": [(from, to, metres)], "removed": [node ids], "left": [[node ids], ...]}."""
    removed: list[str] = []
    joined: list[tuple[str, str, float]] = []
    on_place = {p["node_id"] for p in fd.get("pois", [])}
    used = {e["id"] for e in fd["graph"]["edges"]}
    ctx = _ctx(fd)
    while True:
        comps = _components(fd)
        if len(comps) < 2:
            break
        nodes = {n["id"]: n for n in fd["graph"]["nodes"]}
        main = comps[0]
        # stray clicks: a lone plain node with nothing on it
        lone = [
            next(iter(c))
            for c in comps[1:]
            if len(c) == 1
            and nodes[next(iter(c))]["kind"] in ("corridor", "junction")
            and next(iter(c)) not in on_place
        ]
        if lone:
            gone = set(lone)
            fd["graph"]["nodes"] = [n for n in fd["graph"]["nodes"] if n["id"] not in gone]
            removed += lone
            continue
        targets = [nodes[i] for i in main if nodes[i]["kind"] != "room"]
        best = None
        for c in comps[1:]:
            if not any(nodes[i]["kind"] in ("door", "transition") for i in c) and len(c) < 2:
                continue
            for u in (nodes[i] for i in c if nodes[i]["kind"] in JOINABLE):
                pu = (u["x"], u["y"])
                for v in sorted(targets, key=lambda v: math.dist(pu, (v["x"], v["y"]))):
                    d = math.dist(pu, (v["x"], v["y"]))
                    if d > max_m or (best is not None and d >= best[2]):
                        break
                    if _segment_ok(u, v, ctx):
                        best = (u, v, d, c)
                        break
        if best is None:
            break
        u, v, d, c = best
        k = len(used) + 1
        while f"je{k}" in used:
            k += 1
        used.add(f"je{k}")
        fd["graph"]["edges"].append(
            {
                "id": f"je{k}",
                "from": u["id"],
                "to": v["id"],
                "length_m": round(d, 3),
                "type": "door" if "door" in (u["kind"], v["kind"]) else "corridor",
                "bidirectional": True,
                "accessible": None,
                "provenance": {"source": "auto", "confidence": 0.5},
            }
        )
        joined.append((u["id"], v["id"], round(d, 2)))
    left = [sorted(c) for c in _components(fd)[1:]]
    return {"joined": joined, "removed": removed, "left": left}


def room_title(r: dict) -> str:
    """The name a room's place shows: "A-110 Kitchen" (label + name), or whichever of the two is set."""
    lab, nm = (r.get("label") or "").strip(), (r.get("name") or "").strip()
    return f"{lab} {nm}" if lab and nm and lab not in nm else (nm or lab)


def sync_place_names(fd: dict) -> list[tuple[str, str, str]]:
    """Places still carrying their automatic (OCR) name take the name a person gave their room (in place).
    A place renamed by hand keeps its name. Returns [(place id, old name, new name)]."""
    rooms = {r["id"]: r for r in fd.get("rooms", [])}
    changed = []
    for p in fd.get("pois", []):
        r = rooms.get(p.get("room_id") or "")
        if r is None or (p.get("provenance") or {}).get("source") != "auto":
            continue
        if (r.get("provenance") or {}).get("source") not in ("corrected", "manual"):
            continue
        title = room_title(r)
        if title and title != p["name"]:
            changed.append((p["id"], p["name"], title))
            p["name"] = title
            p["needs_review"] = False
            p["provenance"] = {"source": "corrected", "confidence": 1.0}
    return changed


STRAIGHT_PREFIX = "st"  # edge ids of the straight shortcuts (derived: rebuilt on every export)


def add_straight_edges(fd: dict, max_m: float = 15.0, min_gain: float = 0.08) -> dict:
    """Straight shortcuts across open areas, so routes stop zigzagging through the triangle mesh.

    Between two corridor or junction nodes up to ``max_m`` apart, an edge is added when the straight line
    stays in the walkable area, crosses no wall, does not run along one (the same rules as
    ``join_loose_parts``), and is at least ``min_gain`` shorter than the best path the graph already has.
    Candidates go shortest first, each checked against the graph with the edges added so far, so a long
    shortcut that short ones already straighten is not added. Doors, stairs, lifts and rooms are not
    touched: routes still pass through doors. Earlier shortcuts are removed first (in place).
    Returns {"added": count, "metres": total length}."""
    g = fd["graph"]
    g["edges"] = [e for e in g["edges"] if not str(e["id"]).startswith(STRAIGHT_PREFIX)]
    pts = [n for n in g["nodes"] if n["kind"] in ("corridor", "junction")]
    G = nx.Graph()
    for e in g["edges"]:
        if e.get("type") != "room":
            G.add_edge(e["from"], e["to"], w=float(e.get("length_m") or 0.0))
    ctx = _ctx(fd)
    cand = []
    for i, a in enumerate(pts):
        for b in pts[i + 1 :]:
            d = math.dist((a["x"], a["y"]), (b["x"], b["y"]))
            if 0.5 < d <= max_m and not G.has_edge(a["id"], b["id"]):
                cand.append((d, a, b))
    cand.sort(key=lambda c: c[0])
    added, metres = 0, 0.0
    for d, a, b in cand:
        if a["id"] not in G or b["id"] not in G:
            continue
        try:
            via = nx.dijkstra_path_length(G, a["id"], b["id"], weight="w")
        except nx.NetworkXNoPath:
            continue
        if via <= d * (1 + min_gain) or not _segment_ok(a, b, ctx):
            continue
        added += 1
        metres += d
        G.add_edge(a["id"], b["id"], w=d)
        g["edges"].append(
            {
                "id": f"{STRAIGHT_PREFIX}{added}",
                "from": a["id"],
                "to": b["id"],
                "length_m": round(d, 3),
                "type": "corridor",
                "bidirectional": True,
                "accessible": None,
                "provenance": {"source": "auto", "confidence": 0.7},
            }
        )
    return {"added": added, "metres": round(metres, 1)}
