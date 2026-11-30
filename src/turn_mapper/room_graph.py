"""Navigation nodes inside rooms (contract 0.1.4, ADR-021).

The corridor graph ends at each room's door. People also move inside rooms (to a seat, a lab bench, a
counter), and the positioning app needs somewhere to put them there. This stage adds a small graph inside
every room that has a door on the graph:

- the number of nodes follows the room's size: one per ``area_per_node_m2`` (default 10 m²), at least 1
  and at most ``max_nodes`` (default 8), so a washroom gets 1, a 60 m² classroom 6 and a large hall 8;
- the nodes are spread evenly over the room (k-means on a grid of points ``clearance_m`` from the walls);
- they are joined by the non-crossing edges of a Delaunay triangulation that stay inside the room and off
  its walls (minimum spanning tree first, so the room graph is connected, then the shorter other edges);
- every door node of the room is linked to the nearest interior node it can see.

Nodes have ``kind: "room"`` and ``room_id``; edges have ``type: "room"``. They are derived data, rebuilt
from the rooms and doors every time (Studio does it on every save), so a person corrects the rooms and
doors, never these nodes. Routing uses room edges only inside the start or end room
(``route.VenueGraph``), so a route never cuts through a classroom that has two doors.

Works on the metric ``floor.json`` dict, so the pipeline, Studio and any exported package share the code.
"""

from __future__ import annotations

import math

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, unary_union
from shapely.prepared import prep

ROOM_PREFIX = "r"  # node ids: r<room_id>.<i>; edge ids: re<room_id>.<j>


def wall_union(fd: dict):
    """Wall bands exactly as the validator draws them."""
    walls = [
        LineString([w["a"], w["b"]]).buffer(max(w.get("thickness_m", 0.1), 0.02) * 0.35) for w in fd["walls"]
    ]
    return unary_union(walls) if walls else None


def door_zone(door: dict, radius: float = 0.7):
    """The door opening and a little around it: a door link may pass the wall line only here."""
    return LineString([door["a"], door["b"]]).buffer(radius)


def is_room_node(n: dict) -> bool:
    return n.get("kind") == "room"


def strip_room_graph(fd: dict, keep_manual: bool = True) -> None:
    """Remove the derived room nodes (auto) and every edge touching them."""
    g = fd["graph"]
    gone = {
        n["id"]
        for n in g["nodes"]
        if is_room_node(n) and not (keep_manual and (n.get("provenance") or {}).get("source") == "manual")
    }
    if not gone:
        return
    g["nodes"] = [n for n in g["nodes"] if n["id"] not in gone]
    g["edges"] = [e for e in g["edges"] if e["from"] not in gone and e["to"] not in gone]


def _kmeans(pts: np.ndarray, k: int, start: np.ndarray, iters: int = 25) -> np.ndarray:
    """Deterministic k-means: farthest-point initialisation from ``start``, then Lloyd iterations."""
    if len(pts) <= k:
        return pts.copy()
    first = int(np.argmin(((pts - start) ** 2).sum(1)))
    cent = [pts[first]]
    d = ((pts - cent[0]) ** 2).sum(1)
    for _ in range(1, k):
        i = int(np.argmax(d))
        cent.append(pts[i])
        d = np.minimum(d, ((pts - pts[i]) ** 2).sum(1))
    c = np.array(cent, float)
    for _ in range(iters):
        lab = np.argmin(((pts[:, None, :] - c[None, :, :]) ** 2).sum(2), axis=1)
        new = np.array([pts[lab == j].mean(0) if (lab == j).any() else c[j] for j in range(k)])
        if np.allclose(new, c, atol=1e-4):
            break
        c = new
    return c


def _grid(poly, n_target: int = 400) -> np.ndarray:
    minx, miny, maxx, maxy = poly.bounds
    step = max(math.sqrt(poly.area / n_target), 0.05)
    xs = np.arange(minx + step / 2, maxx, step)
    ys = np.arange(miny + step / 2, maxy, step)
    pp = prep(poly)
    pts = [(x, y) for y in ys for x in xs if pp.contains(Point(x, y))]
    if not pts:
        rp = poly.representative_point()
        pts = [(rp.x, rp.y)]
    return np.array(pts, float)


def _interior_edges(xy: list[tuple[float, float]], ok) -> list[tuple[int, int]]:
    """Non-crossing edges among the room's nodes: Delaunay (or all pairs for < 4), visible ones only;
    minimum spanning tree first, then the remaining edges no longer than 1.5x the longest tree edge."""
    import networkx as nx

    n = len(xy)
    if n < 2:
        return []
    cand: set[tuple[int, int]] = set()
    if n >= 4:
        try:
            from scipy.spatial import Delaunay

            tri = Delaunay(np.array(xy))
            for s in tri.simplices:
                for i in range(3):
                    a, b = sorted((int(s[i]), int(s[(i + 1) % 3])))
                    cand.add((a, b))
        except Exception:  # collinear points: fall back to all pairs
            cand = {(i, j) for i in range(n) for j in range(i + 1, n)}
    else:
        cand = {(i, j) for i in range(n) for j in range(i + 1, n)}
    g = nx.Graph()
    g.add_nodes_from(range(n))
    for a, b in cand:
        if ok(xy[a], xy[b]):
            g.add_edge(a, b, w=math.dist(xy[a], xy[b]))
    tree = nx.minimum_spanning_tree(g, weight="w")
    out = {tuple(sorted(e)) for e in tree.edges()}
    longest = max((d["w"] for _, _, d in tree.edges(data=True)), default=0.0)
    for a, b, d in g.edges(data=True):
        if d["w"] <= 1.5 * longest:
            out.add(tuple(sorted((a, b))))
    return sorted(out)


def _edge(eid: str, a: dict, b: dict) -> dict:
    return {
        "id": eid,
        "from": a["id"],
        "to": b["id"],
        "length_m": round(math.dist((a["x"], a["y"]), (b["x"], b["y"])), 3),
        "type": "room",
        "bidirectional": True,
        "accessible": None,
        "provenance": {"source": "auto", "confidence": 0.6},
    }


def _entry_node(rid: str, mine: list, poly, walls, wall_p):
    """A node 0.5-1.2 m inside the room, straight in from one of its doors, that the door can reach
    without crossing a wall outside its opening. Returns (node, (door node, door)) or None."""
    body = prep(poly.buffer(-0.1))
    for dn, d in mine:
        dx, dy = d["b"][0] - d["a"][0], d["b"][1] - d["a"][1]
        L = math.hypot(dx, dy) or 1.0
        nx_, ny_ = -dy / L, dx / L
        zone = door_zone(d)
        for dist in (0.6, 0.9, 1.2, 0.4):
            for sgn in (1, -1):
                p = Point(dn["x"] + sgn * nx_ * dist, dn["y"] + sgn * ny_ * dist)
                if not body.contains(p):
                    continue
                seg = LineString([(dn["x"], dn["y"]), (p.x, p.y)])
                if wall_p is not None and seg.difference(zone).intersects(walls):
                    continue
                node = {
                    "id": f"{ROOM_PREFIX}{rid}.1",
                    "x": round(p.x, 3),
                    "y": round(p.y, 3),
                    "kind": "room",
                    "door_id": None,
                    "room_id": rid,
                    "provenance": {"source": "auto", "confidence": 0.5},
                }
                return node, (dn, d)
    return None


def add_room_graphs(
    fd: dict,
    area_per_node_m2: float = 10.0,
    max_nodes: int = 8,
    clearance_m: float = 0.5,
    min_room_m2: float = 1.5,
) -> dict:
    """Rebuild the graph inside every room of ``fd`` (in place). Returns counts for the report."""
    strip_room_graph(fd)
    g = fd["graph"]
    nodes = {n["id"]: n for n in g["nodes"]}
    walls = wall_union(fd)
    wall_p = prep(walls) if walls is not None and not walls.is_empty else None
    manual_rooms = {n.get("room_id") for n in g["nodes"] if is_room_node(n)}
    door_node = {n["door_id"]: n for n in g["nodes"] if n.get("kind") == "door" and n.get("door_id")}
    doors = {d["id"]: d for d in fd.get("doors", [])}
    stats = {"rooms": 0, "rooms_without_door_node": 0, "rooms_skipped": 0, "nodes": 0, "edges": 0}
    no_door: list[str] = []  # rooms a person must give a door (Studio lists them)
    eid = 0

    for room in fd.get("rooms", []):
        rid = room["id"]
        if (room.get("category") or "") in ("stairs_or_lift", "stairs", "lift") or rid in manual_rooms:
            stats["rooms_skipped"] += 1
            continue
        if len(room.get("polygon") or []) < 3:
            continue
        poly = Polygon(room["polygon"]).buffer(0)
        if poly.is_empty or poly.area < min_room_m2:
            stats["rooms_skipped"] += 1
            continue
        if poly.geom_type == "MultiPolygon":
            poly = max(poly.geoms, key=lambda p: p.area)
        # doors of this room that sit on the graph: by room_id, or touching the room's outline
        mine = []
        for did, dn in door_node.items():
            d = doors.get(did)
            if d is None:
                continue
            mid = Point((d["a"][0] + d["b"][0]) / 2, (d["a"][1] + d["b"][1]) / 2)
            if d.get("room_id") == rid or poly.distance(mid) < 0.4:
                mine.append((dn, d))
        if not mine:
            stats["rooms_without_door_node"] += 1
            no_door.append(rid)
            continue

        inner = poly.buffer(-clearance_m)
        if inner.is_empty or inner.area < 0.25:
            inner = poly.buffer(-min(0.2, clearance_m))
        if inner.is_empty:
            inner = poly
        if inner.geom_type == "MultiPolygon":
            inner = max(inner.geoms, key=lambda p: p.area)
        k = max(1, min(max_nodes, round(poly.area / area_per_node_m2)))
        first = mine[0][0]
        cent = _kmeans(_grid(inner), k, np.array([first["x"], first["y"]]))
        inner_p = prep(inner)
        xy = []
        for cx, cy in cent:
            p = Point(cx, cy)
            if not inner_p.contains(p):
                p = nearest_points(inner, p)[0]
            xy.append((round(p.x, 3), round(p.y, 3)))
        xy = list(dict.fromkeys(xy))  # drop duplicates

        body = prep(poly.buffer(-0.05))

        def ok(a, b, body=body):
            seg = LineString([a, b])
            return body.contains(seg) and not (wall_p is not None and wall_p.intersects(seg))

        ids = [f"{ROOM_PREFIX}{rid}.{i + 1}" for i in range(len(xy))]
        new_nodes = [
            {
                "id": nid,
                "x": x,
                "y": y,
                "kind": "room",
                "door_id": None,
                "room_id": rid,
                "provenance": {"source": "auto", "confidence": 0.6},
            }
            for nid, (x, y) in zip(ids, xy, strict=False)
        ]
        new_edges: list[dict] = []

        for a, b in _interior_edges(xy, ok):
            eid += 1
            new_edges.append(_edge(f"re{rid}.{eid}", new_nodes[a], new_nodes[b]))
        # keep only the part of the room graph that is connected (a concave room can split it)
        import networkx as nx

        rg = nx.Graph()
        rg.add_nodes_from(range(len(new_nodes)))
        idx = {n["id"]: i for i, n in enumerate(new_nodes)}
        rg.add_edges_from((idx[e["from"]], idx[e["to"]]) for e in new_edges)
        keep = max(nx.connected_components(rg), key=len)
        new_nodes = [n for i, n in enumerate(new_nodes) if i in keep]
        kept_ids = {n["id"] for n in new_nodes}
        new_edges = [e for e in new_edges if e["from"] in kept_ids and e["to"] in kept_ids]

        # door links: to the nearest interior node the door can see (through its own opening)
        linked = 0
        for dn, d in mine:
            zone = door_zone(d)
            link_body = prep(poly.buffer(0.05).union(zone))
            for n in sorted(new_nodes, key=lambda n: math.dist((n["x"], n["y"]), (dn["x"], dn["y"]))):
                seg = LineString([(dn["x"], dn["y"]), (n["x"], n["y"])])
                if not link_body.contains(seg):
                    continue
                if wall_p is not None and seg.difference(zone).intersects(walls):
                    continue
                eid += 1
                new_edges.append(_edge(f"re{rid}.{eid}", dn, n))
                linked += 1
                break
        if not linked:
            # a wall inside the room (a drawn partition, a passage to the door) keeps every interior node
            # from its door: put one node just inside the doorway instead, so the room can still be reached
            entry = _entry_node(rid, mine, poly, walls, wall_p)
            if entry is None:
                stats["rooms_without_door_node"] += 1
                no_door.append(rid)
                continue
            node, (dn, _d) = entry
            eid += 1
            new_nodes, new_edges = [node], [_edge(f"re{rid}.{eid}", dn, node)]
            stats["rooms_entry_only"] = stats.get("rooms_entry_only", 0) + 1
        g["nodes"] += new_nodes
        g["edges"] += new_edges
        nodes.update({n["id"]: n for n in new_nodes})
        stats["rooms"] += 1
        stats["nodes"] += len(new_nodes)
        stats["edges"] += len(new_edges)
    stats["rooms_without_door_ids"] = no_door
    return stats
