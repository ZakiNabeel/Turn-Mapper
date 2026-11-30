# TURN Map Package (`.turnmap`) — Schema v0.1 (draft)

Status: **v0.1.3 implemented** (0.1.1 added embedded-floor JSON output; 0.1.2 adds two `scale_source` values; 0.1.3 types `venue.transitions` and `floor.building_frame`; all backward compatible) in `contract/turnmap.schema.json` + `src/turn_mapper/export.py`; fixtures in `contract/fixtures/`. Not tagged yet. Items marked `VERIFY` must be reconciled with the Android app's Room entities (via the app audit, Prompt A1) before `contract-v0.1.0` is tagged.

Machine-checkable source of truth: `contract/turnmap.schema.json` (JSON Schema 2020-12). This document explains it.

---

## 1. Container — one venue, many buildings and floors

A `.turnmap` is a ZIP:

```text
venue.turnmap
├── venue.json                      # venue index, buildings, floors list, cross-floor transitions
├── floors/
│   ├── C-F1/
│   │   ├── floor.json              # geometry + graph for this floor
│   │   └── floorplan.png           # the image the app displays (pixels referenced by transform)
│   ├── B-GF/ …
│   └── A-F2/ …
└── qa/                             # optional; ignored by the app (QA report, overlays)
```

The app's v1 importer may import one floor at a time (user picks from `venue.json.floors`). Multi-floor routing uses `transitions` (typed since 0.1.3, section 3.2).

## 2. Coordinate frame

- Units: **metres**. Each floor has its own frame.
- Origin / axis direction: **VERIFY** from the app source (Prompt A1). Default proposal until verified: origin at the floor image top-left, x → right, y → down (image-aligned). The app audit must confirm or change this, and the decision is recorded as ADR-007.
- `transform.px_to_m`: 2×3 affine mapping image pixel `(u, v)` → `(x, y)` metres.
- Optional `building_frame` (written since 0.1.3): a 2×3 affine from the floor frame to a shared building frame, so
  floors of one block stack correctly. Shape and meaning in section 3.2. Absent = identity.

## 3. `venue.json`

```jsonc
{
  "schema_version": "0.1.3",
  "generator": { "name": "turn-mapper", "version": "0.3.0", "git_commit": "…", "run_id": "…",
                 "model": { "name": "classical", "checksum": null } },
  "venue": { "id": "fast-isb", "name": "FAST-NUCES Islamabad" },
  "buildings": [ { "id": "A", "name": "A Block" }, { "id": "B", "name": "B Block" }, { "id": "C", "name": "C Block" } ],
  "floors": [
    { "id": "C-F1", "building_id": "C", "level": 1, "name": "C Block – First Floor",
      "path": "floors/C-F1/floor.json",
      "source": { "file": "fast_blocks.pdf", "page": 7, "sha256": "…" },
      "validation_passed": true }
  ],
  "transitions": [
    // empty for one floor; typed since 0.1.3 (section 3.2)
    { "id": "t1", "type": "stairs", "from": {"floor_id":"C-GF","node_id":"n12"}, "to": {"floor_id":"C-F1","node_id":"n3"},
      "length_m": 6.0, "length_estimated": true, "accessible": false,
      "provenance": {"source": "auto", "confidence": 0.91}, "match_distance_m": 0.7, "shaft": "shaft1" },
    { "id": "t9", "type": "walkway", "from": {"floor_id":"A-GF","node_id":"n4"}, "to": {"floor_id":"B-GF","node_id":"n40"},
      "length_m": 25.0, "length_estimated": false, "accessible": true, "provenance": {"source": "manual", "confidence": 1.0} }
  ]
}
```

### 3.1 JSON output (default since 0.1.1)

`turn-mapper run` writes `venue.json` with every floor **embedded**: each `floors[i]` has `"floor": { …floor.json… }`
instead of `"path"`, and the floor image is a sibling file referenced by `floor.image.file` (`images/<id>.png`).
Exactly one of `path` (zipped `.turnmap`) or `floor` (plain JSON) is present. `--format turnmap|both` still writes the zip.

### 3.2 Transitions and building frames (0.1.3)

**`venue.transitions[]`** — links between graph nodes on different floors (or buildings). Required: `id`, `type`,
`from`, `to` (`{floor_id, node_id}`, both existing nodes), `length_m` (≥ 0, the walking/riding length used for
routing). `type ∈ {stairs, lift, escalator, ramp, walkway}`. Optional:

| key | meaning |
|---|---|
| `length_estimated` | `true` while the length is a default (stairs 6 m, lift 4 m, escalator 8 m, or `multifloor.lengths` in the venue config) rather than measured |
| `accessible` | step-free use: `true` for lift/ramp/walkway, `false` for stairs/escalator; absent when unknown. A step-free route uses only links with `accessible: true` |
| `provenance` | `{source: auto\|manual\|corrected, confidence}`. `manual` = drawn in Studio or listed with exact ends under `multifloor.connections`. `auto` 0.5 = a listed connection whose ends were given only as an edge of the drawing (`FLOOR@side`): the link exists, where it meets each floor is an estimate. `auto` 0.4 = a lift stop proposed on a floor between two detected stops |
| `match_distance_m` | auto links: distance between the two nodes in the building frame (how well they line up) |
| `shaft` | links that chain through several levels (one stair core, one lift) share this id |

Auto links pair stair/lift/escalator nodes of the same type on **adjacent levels of one building** by optimal
assignment in the building frame (≤ 8 m apart). Walkways and ramps between buildings are never guessed: they come
from the venue config (`multifloor.connections`) or Studio. A connection end is `FLOOR:node`, `FLOOR:label`,
`FLOOR:x,y` (metres) or `FLOOR@left|right|top|bottom` (the corridor node nearest that edge of the drawing). Ends
that name a *building* (`A@right`) with `levels: [...]` make one connection per level. A length of 0 means the
buildings meet and the corridor simply continues.

**`floor.building_frame`** — `{matrix, reference_floor_id, method, confidence, registered_scale, scale_corrected}`.
`matrix` is a 2×3 affine floor metres → building metres (the reference floor's frame). `method`: `reference` (this is
the reference floor, identity), `walls` (found by aligning the wall drawings of adjacent levels), `bounds`
(fallback: footprints aligned), `none`. `confidence ∈ [0,1]`. `registered_scale` is the scale the alignment found;
when a floor's scale was an estimate and it aligned with a measured floor of the same building (confidence ≥ 0.5),
the floor's geometry was rescaled by that factor (`scale_corrected: true`, `transform.scale_source:
footprint_transfer`, evidence `wall_registration` in `transform.scale_evidence`).

Routing across floors (reference implementation: `turn_mapper.route.VenueGraph`): one graph over
`(floor_id, node_id)`; floor edges weighted by `length_m / 1.3 m/s`; stairs 20 s per level, escalator 15 s per level,
lift 30 s wait + 5 s per level, walkway at walking speed, ramp at 1.1 m/s. These costs are defaults, not part of
the contract.

## 4. `floor.json`

```jsonc
{
  "floor_id": "C-F1",
  "image": { "file": "floorplan.png", "width_px": 4200, "height_px": 2800, "sha256": "…" },
  "transform": {
    "px_to_m": [[0.0125, 0, 0], [0, 0.0125, 0]],
    "scale_m_per_px": 0.0125,
    "scale_source": "operator_two_point",            // operator_two_point | ocr_dimension | cad_units | scale_bar | measured_room_size (site-measured room sizes, 0.1.2) | door_width_prior (estimate!) | door_width_calibrated (estimate: door width measured on this venue's measured floors, 0.1.2) | footprint_transfer (from another floor of the same building)
    "scale_evidence": [
      { "p1_px": [100, 400], "p2_px": [1092, 400], "distance_m": 12.4, "used_for_fit": true },
      { "p1_px": [100, 900], "p2_px": [500, 900],  "distance_m": 5.0,  "used_for_fit": false, "residual_m": 0.06 }
    ]
  },
  "bounds_m": { "min_x": 0, "min_y": 0, "max_x": 52.5, "max_y": 35.0 },

  "walkable": { "type": "MultiPolygon", "coordinates": [ … ], "provenance": { "source": "auto", "confidence": 0.82 } },

  "walls":  [ { "id": "w1", "a": [0,0], "b": [52.5,0], "thickness_m": 0.2, "provenance": { "source": "auto", "confidence": 0.95 } } ],
  "doors":  [ { "id": "d1", "a": [10.0,5.0], "b": [10.9,5.0], "room_id": "r1", "provenance": { "source": "auto", "confidence": 0.71 } } ],
  "rooms":  [ { "id": "r1", "polygon": [[8,5],[14,5],[14,12],[8,12],[8,5]], "label": "C-405", "name": "Lab 2",
                "category": "lab", "provenance": { "source": "auto", "confidence": 0.66, "ocr_confidence": 0.91 } } ],

  "graph": {
    "nodes": [
      { "id": "n1", "x": 10.4, "y": 3.5, "kind": "corridor" },           // corridor | junction | door | transition | room
      { "id": "n2", "x": 10.4, "y": 5.0, "kind": "door", "door_id": "d1" },
      { "id": "n9", "x": 2.1, "y": 9.0, "kind": "transition", "transition": "stairs" },  // stairs | lift | escalator
      { "id": "rr1.1", "x": 11.0, "y": 8.4, "kind": "room", "room_id": "r1" }            // inside a room (0.1.4)
    ],
    "edges": [
      { "id": "e1", "from": "n1", "to": "n2", "length_m": 1.5, "type": "door",   // corridor | door | stairs | lift | escalator | room
        "bidirectional": true, "accessible": null, "provenance": { "source": "auto" } },
      { "id": "rer1.1", "from": "n2", "to": "rr1.1", "length_m": 3.43, "type": "room",  // door -> inside the room (0.1.4)
        "bidirectional": true, "accessible": null, "provenance": { "source": "auto", "confidence": 0.6 } }
    ]
  },

  "pois": [ { "id": "p1", "name": "Lab 2", "label": "C-405", "node_id": "n2", "room_id": "r1",
              "category": "lab", "needs_review": false, "provenance": { "source": "auto" } },
            { "id": "p2", "name": "Stairs 1", "label": null, "node_id": "n9", "room_id": null, "category": "stairs",
              "needs_review": false, "provenance": { "source": "auto" } } ],

  "validation": { "passed": true, "forced": false, "errors": [], "warnings": [ { "code": "ROOM_NO_DOOR", "ref": "r7", "message": "…" } ] }
}
```

## 5. Rules

- IDs: strings, unique within a floor (`floor_id` + `id` unique within venue).
- `provenance.source ∈ {auto, manual, corrected}`; `confidence ∈ [0,1]`, absent for manual.
- `accessible`: on floor elements `null` unless verified (context §5.12); on transitions it follows the type (3.2).
- Edge rules: endpoints exist; `length_m` = Euclidean ±1 cm; no wall intersection except a door edge through its own door; inside walkable (5 cm tolerance).
- Room edges (0.1.4): join two nodes of one room, or a room node and a door node of that room; stay inside the room
  (5 cm), a door link may also use its door opening (0.35 m around it) and the walkable area; cross no wall outside
  the door opening. `walkable` still means circulation only; rooms are their polygons.
- Routing with room nodes (0.1.4): use `type: "room"` edges only inside the room where the route starts or ends, so
  routes never pass through a room. Room nodes are regenerated from rooms and doors; edit those, not the nodes.
- Every POI references an existing node on the same floor.
- Consumers ignore unknown optional fields; reject unknown MAJOR versions.

## 6. Mapping to the Android app (filled by Prompt A1 in the app repo)

| Package field | App entity / column | Supported? | Plan |
|---|---|---|---|
| floor image | VERIFY | | |
| transform | VERIFY (calibration) | | |
| walkable (MultiPolygon) | VERIFY (single polygon?) | | |
| walls | VERIFY | | |
| doors | VERIFY | | |
| rooms | probably none | | |
| graph nodes/edges | VERIFY | | |
| pois | VERIFY (destinations) | | |
| provenance | probably none | | |

## 7. Versioning

Semantic versioning; tag `contract-vX.Y.Z`; every change logged in `contract/CHANGELOG.md`.
